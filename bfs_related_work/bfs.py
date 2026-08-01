from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .database import Database
from .export import export_all
from .local_paper_seeds import resolve_local_pdf_seeds
from .paper_store import PaperStore
from .queue_manager import QueueManager
from .relevance import classify_relevance
from .resolver import ResolutionResult, Resolver
from .scorer import rank_refs, score_analysis
from .source_reader import analyze_paper_source, build_note, fetch_source
from .config import resolve_workspace
from .utils import load_yamlish, normalize_arxiv_id, slugify, write_json

try:
    from tqdm.auto import tqdm
except Exception:  # pragma: no cover - exercised when tqdm is not installed.
    tqdm = None


class SimpleProgress:
    def __init__(self, total: Optional[int], desc: str, enabled: bool = True, mininterval: float = 1.0) -> None:
        self.total = total
        self.desc = desc
        self.enabled = enabled
        self.count = 0
        self.last_print = 0.0
        if self.enabled:
            total_text = str(total) if total is not None else "?"
            print(f"{desc}: 0/{total_text}", flush=True)

    def update(self, n: int = 1) -> None:
        self.count += n
        now = time.monotonic()
        if self.enabled and (now - self.last_print >= 1.0 or (self.total is not None and self.count >= self.total)):
            self.last_print = now
            total_text = str(self.total) if self.total is not None else "?"
            print(f"{self.desc}: {self.count}/{total_text}", flush=True)

    def set_postfix(self, *args: Any, **kwargs: Any) -> None:
        return None

    def close(self) -> None:
        return None


class BfsRunner:
    def __init__(
        self,
        seeds_path: Path,
        keywords_path: Path,
        resolver_path: Path,
        manual_resolutions_path: Path,
        db_path: Path,
        max_depth: int = 3,
        max_papers_total: int = 500,
        max_refs_per_paper: int = 30,
        min_relevance_score: float = 2.0,
        resume: bool = True,
        force_reanalyze: Optional[str] = None,
        no_openalex: bool = False,
        no_semantic_scholar: bool = False,
        fresh_rebuild: bool = False,
        workers: int = 1,
        export_every: int = 10,
        progress: bool = True,
        fetch_timeout: float = 30,
        local_papers_dirs: Optional[List[Path]] = None,
        import_local_papers: bool = False,
        local_seed_min_confidence: float = 0.80,
        import_local_pdf_references: bool = False,
        local_pdf_max_refs: int = 80,
        workspace: Optional[Path] = None,
    ) -> None:
        self.root = workspace or resolve_workspace()
        self.seeds = load_yamlish(seeds_path).get("seeds", [])
        self.keywords = load_yamlish(keywords_path)
        self.resolver_config = load_yamlish(resolver_path)
        if no_openalex:
            self.resolver_config["enable_openalex_fallback"] = False
        if no_semantic_scholar:
            self.resolver_config["enable_semantic_scholar_fallback"] = False
        self.manual = load_yamlish(manual_resolutions_path) if manual_resolutions_path.exists() else {}
        self.db = Database(db_path)
        self.store = PaperStore(self.root)
        self.queue = QueueManager(self.root / "data" / "queue.jsonl")
        self.resolver = Resolver(self.resolver_config, self.manual)
        self.max_depth = max_depth
        self.max_papers_total = max_papers_total
        self.max_refs_per_paper = max_refs_per_paper
        self.min_relevance_score = min_relevance_score
        self.resume = resume
        self.force_reanalyze = normalize_arxiv_id(force_reanalyze) if force_reanalyze else None
        self._reexpanded: set = set()
        self.fresh_rebuild = fresh_rebuild
        self.workers = max(1, int(workers))
        self.export_every = max(0, int(export_every))
        self.progress = progress
        self.fetch_timeout = fetch_timeout
        self.local_papers_dirs = local_papers_dirs or []
        self.import_local_papers = import_local_papers
        self.local_seed_min_confidence = local_seed_min_confidence
        self.import_local_pdf_references = import_local_pdf_references
        self.local_pdf_max_refs = max(0, int(local_pdf_max_refs))
        self._resolver_local = threading.local()

    def close(self) -> None:
        self.db.close()

    def run(self) -> None:
        if self.fresh_rebuild:
            self._fresh_rebuild()
        self.queue.initialize(self.seeds, resume=self.resume)
        if self.import_local_papers:
            self.import_local_pdf_seeds()
        if self.force_reanalyze:
            depth = self.db.get_depth(self.force_reanalyze)
            self.queue.push_front({"arxiv_id": self.force_reanalyze, "depth": depth if depth is not None else 0, "source": "force_reanalyze"})
            self.queue.save()
        self._repair_unvisited_queue()
        processed_this_run = 0
        paper_limit: Optional[int] = self.max_papers_total if self.max_papers_total > 0 else None
        limit_text = str(paper_limit) if paper_limit is not None else "unlimited"
        self._log(
            f"Starting BFS: queue={len(self.queue)} max_depth={self.max_depth} "
            f"max_papers_this_run={limit_text} workers={self.workers} export_every={self.export_every}"
        )
        paper_bar = self._make_progress(total=paper_limit, desc="papers")
        try:
            while len(self.queue):
                if paper_limit is not None and processed_this_run >= paper_limit:
                    self._log(f"Stopping because max_papers_total={paper_limit} was reached; queue remains {len(self.queue)}")
                    break
                item = self.queue.pop()
                if not item:
                    break
                arxiv_id = normalize_arxiv_id(item["arxiv_id"])
                depth = int(item.get("depth", 0))
                if depth > self.max_depth:
                    continue
                paper_bar.set_postfix(queue=len(self.queue), depth=depth, paper=arxiv_id)
                if self.db.is_visited(arxiv_id) and self.force_reanalyze != arxiv_id:
                    self.reexpand_cached_paper(arxiv_id, depth)
                    continue
                self.process_paper(arxiv_id, depth, item.get("source", "unknown"), item.get("title", ""))
                processed_this_run += 1
                paper_bar.update(1)
                self.queue.save()
                if self.export_every and processed_this_run % self.export_every == 0:
                    self._log(f"Exporting checkpoint after {processed_this_run} processed papers; queue={len(self.queue)}")
                    export_all(self.db, self.root / "data")
        finally:
            paper_bar.close()
        export_all(self.db, self.root / "data")
        self._log(f"Finished run checkpoint: processed={processed_this_run} queue={len(self.queue)}")

    def _fresh_rebuild(self) -> None:
        self.db.close()
        for path in [
            self.root / "data" / "papers.db",
            self.root / "data" / "queue.jsonl",
            self.root / "data" / "papers.csv",
            self.root / "data" / "edges.csv",
            self.root / "data" / "mentions.csv",
            self.root / "data" / "skipped_refs.csv",
            self.root / "data" / "external_refs.csv",
            self.root / "data" / "resolution_attempts.csv",
            self.root / "data" / "survey_notes.md",
            self.root / "data" / "graph_summary.md",
        ]:
            path.unlink(missing_ok=True)
        self.db = Database(self.root / "data" / "papers.db")

    def _repair_unvisited_queue(self) -> None:
        repaired = 0
        for row in self.db.unvisited_arxiv(self.max_depth):
            self.queue.push(
                {
                    "arxiv_id": row["paper_id"],
                    "depth": row["depth_first_seen"],
                    "source": row["first_seen_from"] or "repair_unvisited",
                    "title": row["title"] or "",
                }
            )
            repaired += 1
        if repaired:
            self.queue.save()
            self._log(f"Repaired queue with {repaired} unvisited arXiv papers at depth <= {self.max_depth}")

    def import_local_pdf_seeds(self) -> Dict[str, Any]:
        pdf_bar_holder: Dict[str, Any] = {"bar": None}

        def progress(event: str, payload: Dict[str, Any]) -> None:
            if event == "scan_complete":
                total = int(payload.get("total_files") or 0)
                self._log(
                    f"Scanning local PDFs: files={total} dirs={', '.join(str(path) for path in payload.get('pdf_dirs', []))} "
                    f"references={'on' if self.import_local_pdf_references else 'off'} max_refs={self.local_pdf_max_refs or 'all'} workers={self.workers}"
                )
                pdf_bar_holder["bar"] = self._make_progress(total=total, desc="local pdfs")
                return
            if event == "done_pdf":
                record = payload.get("record", {}) or {}
                status = record.get("status", "unknown")
                arxiv_id = record.get("arxiv_id", "")
                ref_count = record.get("pdf_reference_count")
                scanned = record.get("pdf_references_scanned")
                resolved_refs = len(record.get("resolved_reference_seeds") or [])
                detail = f" status={status}"
                if arxiv_id:
                    detail += f" arxiv={arxiv_id}"
                if ref_count is not None:
                    detail += f" refs={scanned}/{ref_count} resolved_ref_seeds={resolved_refs}"
                self._log(f"[local-pdf] {Path(payload.get('path', '')).name}{detail}")
                bar = pdf_bar_holder.get("bar")
                if bar is not None:
                    bar.update(1)

        report = resolve_local_pdf_seeds(
            self.local_papers_dirs,
            self.resolver,
            manual=self.manual,
            min_confidence=self.local_seed_min_confidence,
            include_references=self.import_local_pdf_references,
            max_refs_per_pdf=self.local_pdf_max_refs,
            workers=self.workers,
            resolver_factory=lambda: Resolver(dict(self.resolver_config), self.manual),
            progress_callback=progress if self.progress else None,
        )
        if pdf_bar_holder.get("bar") is not None:
            pdf_bar_holder["bar"].close()
        added = 0
        skipped_visited = 0
        added_refs = 0
        for record in report.get("records", []):
            arxiv_id = normalize_arxiv_id(record.get("arxiv_id"))
            if record.get("status") != "resolved_arxiv" or not arxiv_id:
                arxiv_id = ""
            if arxiv_id and self.db.is_visited(arxiv_id):
                skipped_visited += 1
            elif arxiv_id:
                before = len(self.queue)
                self.queue.push(
                    {
                        "arxiv_id": arxiv_id,
                        "depth": 0,
                        "source": "local_pdf_seed",
                        "title": record.get("title", ""),
                        "local_pdf": record.get("path", ""),
                    }
                )
                if len(self.queue) > before:
                    added += 1

            for ref in record.get("resolved_reference_seeds", []) or []:
                ref_id = normalize_arxiv_id(ref.get("arxiv_id"))
                if not ref_id or self.db.is_visited(ref_id):
                    continue
                before = len(self.queue)
                self.queue.push(
                    {
                        "arxiv_id": ref_id,
                        "depth": 0,
                        "source": f"local_pdf_ref:{Path(record.get('path', '')).name}",
                        "title": ref.get("title", ""),
                        "local_pdf": record.get("path", ""),
                    }
                )
                if len(self.queue) > before:
                    added_refs += 1
        self.queue.save()
        report_path = self.root / "data" / "local_pdf_seed_import.json"
        write_json(report_path, report)
        self._log(
            f"Imported local PDF seeds: files={report.get('total_files', 0)} "
            f"resolved_unique={report.get('resolved_unique_arxiv', 0)} added_to_queue={added} "
            f"reference_seeds_added={added_refs} already_visited={skipped_visited} report={report_path}"
        )
        return report

    def reexpand_cached_paper(self, arxiv_id: str, depth: int) -> None:
        if depth >= self.max_depth:
            return
        key = (arxiv_id, depth)
        if key in self._reexpanded:
            return
        self._reexpanded.add(key)
        outbound_path = self.store.arxiv_dir(arxiv_id) / "outbound_refs.json"
        if not outbound_path.exists():
            return
        try:
            import json

            refs = json.loads(outbound_path.read_text(encoding="utf-8"))
        except Exception:
            return
        for ref in refs:
            target = ref.get("resolved_arxiv_id")
            if not target:
                continue
            if self.db.is_visited(target):
                continue
            target_depth = depth + 1
            if target_depth <= self.max_depth:
                self.queue.push({"arxiv_id": target, "depth": target_depth, "source": arxiv_id, "title": ref.get("title", "")})

    def process_paper(self, arxiv_id: str, depth: int, source: str, seed_title: str = "") -> None:
        paper_dir = self.store.arxiv_dir(arxiv_id)
        self._log(f"[paper] start {arxiv_id} depth={depth} source={source}")
        fetch = fetch_source(arxiv_id, paper_dir, force=self.force_reanalyze == arxiv_id, timeout=self.fetch_timeout)
        self._log(f"[paper] fetched {arxiv_id} status={fetch.get('status')} cached={fetch.get('cached') or fetch.get('direct_cached')}")
        analysis = analyze_paper_source(arxiv_id, paper_dir, fetch.get("status", "ok"))
        self._log(f"[paper] analyzed {arxiv_id} refs={len(analysis.get('related_work_citations', []))}")
        if seed_title and not analysis.get("title"):
            analysis["title"] = seed_title
        relevance = score_analysis(analysis, self.keywords)
        relevance_report = classify_relevance(analysis, relevance, self.keywords)
        is_seed = depth == 0
        expand_allowed = bool(is_seed or self._category_can_expand(relevance_report, relevance))
        metadata = self._metadata(arxiv_id, analysis, depth, source, relevance, expand_allowed, paper_dir, relevance_report)
        self.store.write_metadata(paper_dir, metadata)
        self.store.write_analysis(paper_dir, analysis)
        self.store.write_benchmarks(paper_dir, self._benchmarks_doc(analysis))
        self.store.write_relevance(paper_dir, relevance_report)
        self.store.write_note(paper_dir, build_note(analysis))
        with self.db.transaction():
            self.db.upsert_paper(metadata_to_row(metadata, paper_dir))
            self._save_facts(arxiv_id, analysis)

        ranked_refs = rank_refs(analysis.get("related_work_citations", []), self.keywords)
        refs = ranked_refs if self.max_refs_per_paper <= 0 else ranked_refs[: self.max_refs_per_paper]
        outbound: List[Dict[str, Any]] = []
        if expand_allowed:
            outbound = self._handle_refs(arxiv_id, depth, refs)
        else:
            for ref in refs:
                ref = dict(ref)
                ref["expand_decision"] = "save_only"
                ref["reason"] = "low_relevance_source_not_expanded"
                outbound.append(ref)
        self.store.write_outbound_refs(paper_dir, outbound)
        analysis["expanded_outbound_refs"] = outbound
        self.store.write_analysis(paper_dir, analysis)
        metadata["visited"] = True
        self.store.write_metadata(paper_dir, metadata)
        with self.db.transaction():
            self.db.upsert_paper(metadata_to_row(metadata, paper_dir, visited=True))
        self._log(
            f"[paper] done {arxiv_id} category={relevance_report.get('category')} "
            f"expand={expand_allowed} outbound={len(outbound)} queue={len(self.queue)}"
        )

    def _handle_refs(self, source_arxiv_id: str, source_depth: int, refs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not refs:
            return []
        if self.workers <= 1 or len(refs) == 1:
            resolved: List[Tuple[Dict[str, Any], ResolutionResult]] = []
            ref_bar = self._make_progress(total=len(refs), desc=f"refs {source_arxiv_id}", leave=False)
            try:
                for ref in refs:
                    _, result = self._resolve_ref(source_arxiv_id, ref, self.resolver)
                    resolved.append((ref, result))
                    ref_bar.update(1)
            finally:
                ref_bar.close()
            with self.db.transaction():
                outbound = [self._persist_ref_result(source_arxiv_id, source_depth, ref, result) for ref, result in resolved]
            return outbound

        resolved: List[Optional[Tuple[Dict[str, Any], ResolutionResult]]] = [None] * len(refs)
        max_workers = min(self.workers, len(refs))
        ref_bar = self._make_progress(total=len(refs), desc=f"refs {source_arxiv_id}", leave=False)
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="resolver") as pool:
            futures = {pool.submit(self._resolve_ref_for_worker, source_arxiv_id, idx, ref): (idx, ref) for idx, ref in enumerate(refs)}
            try:
                for future in as_completed(futures):
                    idx, ref = futures[future]
                    try:
                        _, result = future.result()
                    except Exception as exc:
                        result = self._resolver_exception_result(ref, exc)
                    resolved[idx] = (ref, result)
                    ref_bar.update(1)
            finally:
                ref_bar.close()
        with self.db.transaction():
            return [
                self._persist_ref_result(source_arxiv_id, source_depth, ref, result)
                for item in resolved
                if item is not None
                for ref, result in [item]
            ]

    def _resolve_ref_for_worker(self, source_arxiv_id: str, idx: int, ref: Dict[str, Any]) -> Tuple[int, ResolutionResult]:
        return self._resolve_ref(source_arxiv_id, ref, self._thread_resolver(), idx)

    def _resolve_ref(self, source_arxiv_id: str, ref: Dict[str, Any], resolver: Resolver, idx: int = 0) -> Tuple[int, ResolutionResult]:
        try:
            return idx, resolver.resolve(ref, source_arxiv_id)
        except Exception as exc:
            return idx, self._resolver_exception_result(ref, exc)

    def _thread_resolver(self) -> Resolver:
        resolver = getattr(self._resolver_local, "resolver", None)
        if resolver is None:
            resolver = Resolver(dict(self.resolver_config), self.manual)
            self._resolver_local.resolver = resolver
        return resolver

    @staticmethod
    def _resolver_exception_result(ref: Dict[str, Any], exc: Exception) -> ResolutionResult:
        result = ResolutionResult(
            status="unresolved",
            title=ref.get("title", ""),
            year=ref.get("year"),
            method="resolver_exception",
            confidence=0.0,
            reason=str(exc),
            evidence={"exception": str(exc)},
        )
        result.attempts.append(
            {
                "source_paper_id": "",
                "raw_citation": ref.get("raw_citation", ""),
                "parsed_title": ref.get("title", ""),
                "parsed_authors": ref.get("authors", []),
                "parsed_year": ref.get("year"),
                "parsed_venue": ref.get("venue", ""),
                "parsed_doi": ref.get("doi", ""),
                "candidate_arxiv_id": "",
                "candidate_title": "",
                "candidate_year": None,
                "method": "resolver_exception",
                "status": "exception",
                "confidence": 0.0,
                "evidence": {"exception": str(exc)},
            }
        )
        return result

    def _persist_ref_result(self, source_arxiv_id: str, source_depth: int, ref: Dict[str, Any], result: ResolutionResult) -> Dict[str, Any]:
        source_dir = self.store.arxiv_dir(source_arxiv_id)
        for attempt in result.attempts:
            attempt = dict(attempt)
            attempt["source_paper_id"] = attempt.get("source_paper_id") or source_arxiv_id
            self.db.insert_resolution_attempt(attempt)
            self.store.append_resolution_attempt(source_dir, attempt)

        out = dict(ref)
        out.update(
            {
                "resolved_arxiv_id": result.arxiv_id,
                "resolution_status": result.status,
                "resolution_method": result.method,
                "resolution_confidence": result.confidence,
                "resolution_reason": result.reason,
            }
        )
        if result.status == "resolved_arxiv" and result.arxiv_id:
            target_depth = source_depth + 1
            target_dir = self.store.arxiv_dir(result.arxiv_id)
            mention = self._mention(source_arxiv_id, result.arxiv_id, "arxiv", source_depth, target_depth, ref, result)
            self.store.append_inbound_mention(target_dir, mention)
            self.db.insert_mention(mention)
            self.db.insert_edge(
                {
                    "src_paper_id": source_arxiv_id,
                    "dst_paper_id": result.arxiv_id,
                    "relation": mention["relation"],
                    "resolution_method": result.method,
                    "confidence": result.confidence,
                }
            )
            self.db.upsert_paper(
                {
                    "paper_id": result.arxiv_id,
                    "id_type": "arxiv",
                    "arxiv_id": result.arxiv_id,
                    "slug": result.arxiv_id,
                    "title": result.title or ref.get("title", ""),
                    "authors": ref.get("authors", []),
                    "year": result.year or ref.get("year"),
                    "venue": "arXiv",
                    "doi": ref.get("doi", ""),
                    "depth_first_seen": target_depth,
                    "first_seen_from": source_arxiv_id,
                    "source_status": "pending",
                    "relevance_score": None,
                    "visited": False,
                    "expand_allowed": False,
                    "paper_dir": str(target_dir),
                    "metadata_path": str(target_dir / "metadata.json"),
                    "analysis_path": str(target_dir / "analysis.json"),
                    "note_path": str(target_dir / "note.md"),
                }
            )
            if target_depth <= self.max_depth and not self.db.is_visited(result.arxiv_id):
                self.queue.push({"arxiv_id": result.arxiv_id, "depth": target_depth, "source": source_arxiv_id, "title": result.title or ref.get("title", "")})
            out["expand_decision"] = "enqueue" if target_depth <= self.max_depth else "save_only"
        else:
            title = ref.get("title") or ref.get("raw_citation") or "untitled"
            external_dir = self.store.external_dir(title)
            external_id = slugify(title)
            mention = self._mention(source_arxiv_id, external_id, "external", source_depth, None, ref, result)
            self.store.append_inbound_mention(external_dir, mention)
            for attempt in result.attempts:
                self.store.append_resolution_attempt(external_dir, attempt)
            self.store.write_metadata(
                external_dir,
                {
                    "paper_id": external_id,
                    "id_type": "external",
                    "title": title,
                    "authors": ref.get("authors", []),
                    "year": ref.get("year"),
                    "venue": ref.get("venue", ""),
                    "doi": ref.get("doi", ""),
                    "reason_not_arxiv": result.status,
                },
            )
            self.store.write_note(external_dir, f"# {title}\n\n- Mentioned by: {source_arxiv_id}\n- Resolution status: {result.status}\n")
            self.db.upsert_external_ref(
                {
                    "external_id": external_id,
                    "title": title,
                    "authors": ref.get("authors", []),
                    "year": ref.get("year"),
                    "venue": ref.get("venue", ""),
                    "doi": ref.get("doi", ""),
                    "paper_dir": str(external_dir),
                    "reason_not_arxiv": result.status,
                }
            )
            self.db.insert_mention(mention)
            self.db.insert_skipped_ref(source_arxiv_id, ref.get("raw_citation", ""), title, result.status)
            out["expand_decision"] = "skip"
        return out

    def _make_progress(self, total: Optional[int], desc: str, leave: bool = True) -> Any:
        if not self.progress:
            return SimpleProgress(total, desc, enabled=False)
        if tqdm is not None:
            return tqdm(total=total, desc=desc, leave=leave, file=sys.stderr, dynamic_ncols=True)
        return SimpleProgress(total, desc, enabled=True)

    def _log(self, message: str) -> None:
        if self.progress and tqdm is not None:
            tqdm.write(message, file=sys.stderr)
        else:
            print(message, flush=True)

    def _metadata(
        self,
        arxiv_id: str,
        analysis: Dict[str, Any],
        depth: int,
        source: str,
        relevance: float,
        expand_allowed: bool,
        paper_dir: Path,
        relevance_report: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "paper_id": arxiv_id,
            "id_type": "arxiv",
            "arxiv_id": arxiv_id,
            "title": analysis.get("title") or arxiv_id,
            "authors": analysis.get("authors", []),
            "year": analysis.get("year"),
            "venue": "arXiv",
            "links": {
                "arxiv_abs": f"https://arxiv.org/abs/{arxiv_id}",
                "arxiv_pdf": f"https://arxiv.org/pdf/{arxiv_id}",
                "arxiv_source": f"https://arxiv.org/e-print/{arxiv_id}",
                "doi": None,
            },
            "depth_first_seen": depth,
            "first_seen_from": source,
            "source_status": analysis.get("source_status"),
            "relevance_score": relevance,
            "relevance_category": relevance_report.get("category"),
            "relevance_confidence": relevance_report.get("confidence"),
            "relevance_reason": relevance_report.get("reason"),
            "visited": False,
            "expand_allowed": expand_allowed,
            "paper_dir": str(paper_dir),
        }

    def _category_can_expand(self, relevance_report: Dict[str, Any], keyword_score: float) -> bool:
        category = relevance_report.get("category")
        # Papers with direct evidence expand on the normal threshold.
        if category in {"core", "strong"}:
            return (
                relevance_report.get("score", 0.0) >= self.min_relevance_score
                or keyword_score >= self.min_relevance_score
            )
        # Papers with only supporting evidence expand on a stricter bar. This
        # is the main brake on drift: without it a crawl reaches generic
        # method papers within two levels, because everything cites them.
        if category == "supporting":
            return keyword_score >= max(self.min_relevance_score, 4.0)
        return False

    @staticmethod
    def _benchmarks_doc(analysis: Dict[str, Any]) -> Dict[str, Any]:
        benches = []
        metrics = analysis.get("metrics", []) or []
        for dataset in analysis.get("datasets", []) or []:
            benches.append(
                {
                    "dataset": dataset.get("name"),
                    "dataset_link": None,
                    "task": ", ".join(analysis.get("tasks", []) or []),
                    "metrics": [{"name": metric.get("name"), "direction": "unknown", "meaning": metric.get("definition", "")} for metric in metrics],
                    "protocol": "",
                    "compared_methods": [],
                    "evidence": dataset.get("description", ""),
                    "assets": [],
                    "notes": "",
                }
            )
        return {"paper": {"id": analysis.get("arxiv_id"), "title": analysis.get("title")}, "benchmarks": benches, "eval_scripts": [], "related_work_edges": []}

    @staticmethod
    def _mention(source_id: str, target_id: str, target_type: str, source_depth: int, target_depth: Optional[int], ref: Dict[str, Any], result: Any) -> Dict[str, Any]:
        return {
            "source_paper_id": source_id,
            "target_paper_id": target_id,
            "target_id_type": target_type,
            "source_depth": source_depth,
            "target_depth": target_depth,
            "raw_citation": ref.get("raw_citation", ""),
            "citation_key": ref.get("citation_key", ""),
            "context": ref.get("context", ""),
            "section": ref.get("section", ""),
            "relation": infer_relation(ref),
            "resolution_method": result.method,
            "confidence": result.confidence,
        }

    def _save_facts(self, arxiv_id: str, analysis: Dict[str, Any]) -> None:
        self.db.insert_facts(arxiv_id, "method_equation", analysis.get("method_equations", []))
        self.db.insert_facts(arxiv_id, "dataset", analysis.get("datasets", []))
        self.db.insert_facts(arxiv_id, "metric", analysis.get("metrics", []))
        self.db.insert_facts(arxiv_id, "limitation", analysis.get("limitations", []))
        self.db.insert_facts(arxiv_id, "task", analysis.get("tasks", []))
        self.db.insert_facts(arxiv_id, "input_format", analysis.get("input_formats", []))
        self.db.insert_facts(arxiv_id, "output_format", analysis.get("output_formats", []))
        if analysis.get("summary_for_survey"):
            self.db.insert_facts(arxiv_id, "survey_summary", [analysis["summary_for_survey"]])


def infer_relation(ref: Dict[str, Any]) -> str:
    text = " ".join(str(ref.get(k, "")) for k in ["context", "raw_citation", "title"]).lower()
    if "baseline" in text:
        return "baseline"
    if "compare" in text or "outperform" in text:
        return "compares_with"
    if "dataset" in text or "benchmark" in text:
        return "dataset_source"
    if "method" in text or "approach" in text:
        return "method_source"
    return "cites"


def metadata_to_row(metadata: Dict[str, Any], paper_dir: Path, visited: Optional[bool] = None) -> Dict[str, Any]:
    return {
        "paper_id": metadata["paper_id"],
        "id_type": metadata["id_type"],
        "arxiv_id": metadata.get("arxiv_id"),
        "slug": metadata.get("arxiv_id") or slugify(metadata.get("title", "")),
        "title": metadata.get("title"),
        "authors": metadata.get("authors", []),
        "year": metadata.get("year"),
        "venue": metadata.get("venue"),
        "doi": metadata.get("links", {}).get("doi"),
        "depth_first_seen": metadata.get("depth_first_seen"),
        "first_seen_from": metadata.get("first_seen_from"),
        "source_status": metadata.get("source_status"),
        "relevance_score": metadata.get("relevance_score"),
        "relevance_category": metadata.get("relevance_category"),
        "relevance_confidence": metadata.get("relevance_confidence"),
        "relevance_reason": metadata.get("relevance_reason"),
        "visited": metadata.get("visited") if visited is None else visited,
        "expand_allowed": metadata.get("expand_allowed"),
        "paper_dir": str(paper_dir),
        "metadata_path": str(paper_dir / "metadata.json"),
        "analysis_path": str(paper_dir / "analysis.json"),
        "note_path": str(paper_dir / "note.md"),
    }
