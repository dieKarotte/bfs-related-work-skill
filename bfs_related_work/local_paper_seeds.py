from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .resolver import Resolver
from .utils import extract_arxiv_id, normalize_arxiv_id, normalize_title


def resolve_local_pdf_seeds(
    pdf_dirs: List[Path],
    resolver: Resolver,
    manual: Optional[Dict[str, Any]] = None,
    min_confidence: float = 0.80,
    include_references: bool = False,
    max_refs_per_pdf: int = 80,
    workers: int = 1,
    resolver_factory: Optional[Callable[[], Resolver]] = None,
    progress_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    seen_files: set[str] = set()
    manual_map = _manual_local_pdf_map(manual or {})
    pdf_paths: List[Path] = []
    for pdf_dir in pdf_dirs:
        if not pdf_dir.exists():
            records.append({"path": str(pdf_dir), "status": "missing_directory"})
            continue
        for pdf_path in sorted(pdf_dir.glob("*.pdf")):
            resolved_path = str(pdf_path.resolve())
            if resolved_path in seen_files:
                continue
            seen_files.add(resolved_path)
            pdf_paths.append(pdf_path)

    if progress_callback:
        progress_callback("scan_complete", {"total_files": len(pdf_paths), "pdf_dirs": [str(path) for path in pdf_dirs]})

    def one(pdf_path: Path) -> Dict[str, Any]:
        if progress_callback:
            progress_callback("start_pdf", {"path": str(pdf_path)})
        local_resolver = resolver_factory() if resolver_factory is not None else resolver
        record = resolve_local_pdf_seed(
            pdf_path,
            local_resolver,
            manual_map=manual_map,
            min_confidence=min_confidence,
            include_references=include_references,
            max_refs_per_pdf=max_refs_per_pdf,
        )
        if progress_callback:
            progress_callback("done_pdf", {"path": str(pdf_path), "record": record})
        return record

    max_workers = max(1, int(workers))
    if max_workers <= 1 or len(pdf_paths) <= 1:
        records.extend(one(pdf_path) for pdf_path in pdf_paths)
    else:
        ordered: List[Optional[Dict[str, Any]]] = [None] * len(pdf_paths)
        with ThreadPoolExecutor(max_workers=min(max_workers, len(pdf_paths)), thread_name_prefix="local-pdf") as pool:
            futures = {pool.submit(one, pdf_path): idx for idx, pdf_path in enumerate(pdf_paths)}
            for future in as_completed(futures):
                idx = futures[future]
                try:
                    ordered[idx] = future.result()
                except Exception as exc:
                    pdf_path = pdf_paths[idx]
                    ordered[idx] = {"path": str(pdf_path), "status": "exception", "error": str(exc)}
                    if progress_callback:
                        progress_callback("done_pdf", {"path": str(pdf_path), "record": ordered[idx]})
        records.extend(record for record in ordered if record is not None)

    queued_ids = []
    queued_seen = set()
    for record in records:
        arxiv_id = record.get("arxiv_id")
        if record.get("status") == "resolved_arxiv" and arxiv_id and arxiv_id not in queued_seen:
            queued_ids.append(arxiv_id)
            queued_seen.add(arxiv_id)
        for ref in record.get("resolved_reference_seeds", []) or []:
            ref_id = ref.get("arxiv_id")
            if ref_id and ref_id not in queued_seen:
                queued_ids.append(ref_id)
                queued_seen.add(ref_id)

    return {
        "pdf_dirs": [str(path) for path in pdf_dirs],
        "total_files": len([record for record in records if record.get("status") != "missing_directory"]),
        "resolved_unique_arxiv": len(queued_ids),
        "queued_arxiv_ids": queued_ids,
        "records": records,
    }


def resolve_local_pdf_seed(
    pdf_path: Path,
    resolver: Resolver,
    manual_map: Optional[Dict[str, Dict[str, Any]]] = None,
    min_confidence: float = 0.80,
    include_references: bool = False,
    max_refs_per_pdf: int = 80,
) -> Dict[str, Any]:
    manual = (manual_map or {}).get(pdf_path.name.lower())
    if manual:
        record = {
            "path": str(pdf_path),
            "status": "resolved_arxiv",
            "arxiv_id": normalize_arxiv_id(manual.get("arxiv_id")),
            "method": "manual_local_pdf_seed",
            "confidence": float(manual.get("confidence", 1.0)),
            "title": manual.get("title", ""),
            "title_candidates": [],
            "note": manual.get("note", ""),
        }
        if include_references:
            record.update(resolve_local_pdf_references(pdf_path, resolver, max_refs=max_refs_per_pdf))
        return record

    direct_id = extract_arxiv_id(pdf_path.name)
    if direct_id:
        record = {
            "path": str(pdf_path),
            "status": "resolved_arxiv",
            "arxiv_id": normalize_arxiv_id(direct_id),
            "method": "filename_arxiv_id",
            "confidence": 1.0,
            "title": "",
            "title_candidates": [],
        }
        if include_references:
            record.update(resolve_local_pdf_references(pdf_path, resolver, max_refs=max_refs_per_pdf))
        return record

    title_candidates = local_pdf_title_candidates(pdf_path)
    attempts: List[Dict[str, Any]] = []
    best: Optional[Dict[str, Any]] = None
    for title in title_candidates:
        result = resolver.resolve({"title": title, "raw_citation": title}, "local_pdf_seed")
        attempt = {
            "title": title,
            "status": result.status,
            "arxiv_id": result.arxiv_id,
            "resolved_title": result.title,
            "method": result.method,
            "confidence": result.confidence,
            "reason": result.reason,
        }
        attempts.append(attempt)
        if result.status == "resolved_arxiv" and result.arxiv_id:
            if best is None or float(result.confidence) > float(best.get("confidence", 0.0)):
                best = attempt
            if float(result.confidence) >= min_confidence:
                break

    if best and float(best.get("confidence", 0.0)) >= min_confidence:
        record = {
            "path": str(pdf_path),
            "status": "resolved_arxiv",
            "arxiv_id": normalize_arxiv_id(best.get("arxiv_id")),
            "method": best.get("method"),
            "confidence": best.get("confidence"),
            "title": best.get("resolved_title") or best.get("title"),
            "title_candidates": title_candidates,
            "attempts": attempts,
        }
        if include_references:
            record.update(resolve_local_pdf_references(pdf_path, resolver, max_refs=max_refs_per_pdf))
        return record

    record = {
        "path": str(pdf_path),
        "status": "unresolved",
        "arxiv_id": "",
        "method": "title_search",
        "confidence": best.get("confidence") if best else 0.0,
        "title": best.get("resolved_title") if best else "",
        "title_candidates": title_candidates,
        "attempts": attempts,
        "reason": "no_arxiv_title_match_above_threshold",
    }
    if include_references:
        record.update(resolve_local_pdf_references(pdf_path, resolver, max_refs=max_refs_per_pdf))
    return record


def resolve_local_pdf_references(pdf_path: Path, resolver: Resolver, max_refs: int = 80) -> Dict[str, Any]:
    text = _extract_pdf_text(pdf_path, max_pages=80)
    refs = parse_pdf_references(text)
    resolved: List[Dict[str, Any]] = []
    attempts: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    scan_refs = refs if max_refs <= 0 else refs[:max_refs]
    for ref in scan_refs:
        result = resolver.resolve(ref, f"local_pdf_ref:{pdf_path.name}")
        attempt = {
            "raw_citation": ref.get("raw_citation", ""),
            "title": ref.get("title", ""),
            "status": result.status,
            "arxiv_id": result.arxiv_id,
            "resolved_title": result.title,
            "method": result.method,
            "confidence": result.confidence,
            "reason": result.reason,
        }
        attempts.append(attempt)
        arxiv_id = normalize_arxiv_id(result.arxiv_id)
        if result.status == "resolved_arxiv" and arxiv_id and arxiv_id not in seen_ids:
            seen_ids.add(arxiv_id)
            resolved.append(
                {
                    "arxiv_id": arxiv_id,
                    "title": result.title or ref.get("title", ""),
                    "method": result.method,
                    "confidence": result.confidence,
                    "raw_citation": ref.get("raw_citation", ""),
                }
            )
    return {
        "pdf_reference_count": len(refs),
        "pdf_references_scanned": len(scan_refs),
        "resolved_reference_seeds": resolved,
        "reference_resolution_attempts": attempts,
    }


def parse_pdf_references(text: str) -> List[Dict[str, Any]]:
    section = _references_section(text)
    if not section:
        return []
    entries = _split_reference_entries(section)
    refs = []
    for idx, raw in enumerate(entries):
        raw = _clean_reference(raw)
        if len(raw) < 20:
            continue
        arxiv_id = extract_arxiv_id(raw)
        title = _guess_reference_title(raw)
        year = _guess_reference_year(raw)
        refs.append(
            {
                "citation_key": f"pdfref{idx + 1}",
                "raw_citation": raw,
                "title": title,
                "authors": [],
                "year": year,
                "venue": "",
                "doi": _guess_reference_doi(raw),
                "url": _guess_reference_url(raw),
                "arxiv_id": arxiv_id,
                "context": "",
                "section": "References",
                "confidence": 0.0,
            }
        )
    return refs


def local_pdf_title_candidates(pdf_path: Path) -> List[str]:
    candidates: List[str] = []
    text = _extract_pdf_text(pdf_path, max_pages=2)
    candidates.extend(_metadata_title_candidates(pdf_path))
    candidates.extend(_text_title_candidates(text))
    candidates.extend(_filename_title_candidates(pdf_path))
    return _dedupe_titles(candidates)


def _metadata_title_candidates(pdf_path: Path) -> List[str]:
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(pdf_path))
        title = getattr(reader.metadata, "title", "") if reader.metadata else ""
        return [_clean_title(title)] if title else []
    except Exception:
        return []


def _extract_pdf_text(pdf_path: Path, max_pages: int = 2) -> str:
    text = _extract_pdf_text_pypdf(pdf_path, max_pages=max_pages)
    if text.strip():
        return text
    text = _extract_pdf_text_pdfplumber(pdf_path, max_pages=max_pages)
    if text.strip():
        return text
    return _extract_pdf_text_pdftotext(pdf_path, max_pages=max_pages)


def _extract_pdf_text_pypdf(pdf_path: Path, max_pages: int) -> str:
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(pdf_path))
        chunks = []
        for page in reader.pages[:max_pages]:
            chunks.append(page.extract_text() or "")
        return "\n".join(chunks)
    except Exception:
        return ""


def _extract_pdf_text_pdfplumber(pdf_path: Path, max_pages: int) -> str:
    try:
        import pdfplumber  # type: ignore

        chunks = []
        with pdfplumber.open(str(pdf_path)) as pdf:
            for page in pdf.pages[:max_pages]:
                chunks.append(page.extract_text() or "")
        return "\n".join(chunks)
    except Exception:
        return ""


def _extract_pdf_text_pdftotext(pdf_path: Path, max_pages: int) -> str:
    if not shutil.which("pdftotext"):
        return ""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "paper.txt"
        cmd = ["pdftotext", "-f", "1", "-l", str(max_pages), str(pdf_path), str(out)]
        try:
            subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            return out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
        except Exception:
            return ""


def _text_title_candidates(text: str) -> List[str]:
    if not text.strip():
        return []
    raw_lines = [_clean_title(line) for line in text.splitlines()]
    lines = [line for line in raw_lines if _looks_like_title_line(line)]
    if not lines:
        return []
    head = lines[:18]
    candidates: List[str] = []
    for width in (1, 2, 3):
        for start in range(0, min(10, len(head))):
            phrase = _clean_title(" ".join(head[start : start + width]))
            if _looks_like_title(phrase):
                candidates.append(phrase)
    return candidates


def _filename_title_candidates(pdf_path: Path) -> List[str]:
    stem = re.sub(r"\s*\(\d+\)\s*$", "", pdf_path.stem)
    stem = re.sub(r"(?i)\bv\d+\b", "", stem)
    stem = re.sub(r"[_-]+", " ", stem)
    stem = _clean_title(stem)
    if not stem or extract_arxiv_id(stem):
        return []

    candidates = [stem]
    tokens = stem.split()
    for i, token in enumerate(tokens):
        if i > 0 and re.search(r"[A-Z]{2,}|[A-Za-z]+Bench\b", token):
            candidates.append(" ".join(tokens[i:]))
            break
    if len(tokens) > 4:
        candidates.append(" ".join(tokens[1:]))
        candidates.append(" ".join(tokens[2:]))
    return candidates


def _dedupe_titles(titles: List[str]) -> List[str]:
    seen = set()
    out = []
    for title in titles:
        title = _clean_title(title)
        key = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
        if not key or key in seen or not _looks_like_title(title):
            continue
        seen.add(key)
        out.append(title)
    return out[:20]


def _clean_title(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = re.sub(r"^\W+|\W+$", "", text)
    return text


def _looks_like_title_line(line: str) -> bool:
    if not line:
        return False
    lower = line.lower()
    if lower in {"abstract", "introduction", "references"}:
        return False
    if any(marker in lower for marker in ["arxiv:", "http://", "https://", "www.", "@" , "proceedings of"]):
        return False
    if re.match(r"^\d+$", line):
        return False
    return 8 <= len(line) <= 180


def _looks_like_title(title: str) -> bool:
    tokens = re.findall(r"[A-Za-z0-9]+", title)
    if len(tokens) < 3 or len(tokens) > 30:
        return False
    lower = title.lower()
    if lower.startswith(("abstract ", "introduction ", "references ")):
        return False
    return True


def _manual_local_pdf_map(manual: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for item in manual.get("local_pdf_seeds", []) or []:
        filename = str(item.get("filename", "")).strip()
        if filename and item.get("arxiv_id"):
            out[filename.lower()] = dict(item)
    return out


def _references_section(text: str) -> str:
    if not text.strip():
        return ""
    matches = list(re.finditer(r"(?im)^\s*(references|bibliography)\s*$", text))
    if not matches:
        matches = list(re.finditer(r"(?im)^\s*(appendix|appendices)\b", text))
    if not matches:
        return ""
    start = matches[-1].end()
    section = text[start:]
    stop = re.search(r"(?im)^\s*(acknowledg(e)?ments|supplementary material)\s*$", section)
    if stop and stop.start() > 1000:
        section = section[: stop.start()]
    return section[:120000]


def _split_reference_entries(section: str) -> List[str]:
    section = re.sub(r"\r", "\n", section)
    section = re.sub(r"-\n(?=[a-z])", "", section)
    section = re.sub(r"\n(?=[a-z,.;:)])", " ", section)
    section = re.sub(r"\s+(?=\[\d{1,3}\]\s+)", "\n", section)
    section = re.sub(r"\s+(?=\d{1,3}\.\s+)", "\n", section)
    patterns = [
        r"(?m)(?:^|\n)\s*\[(\d{1,3})\]\s+",
        r"(?m)(?:^|\n)\s*(\d{1,3})\.\s+",
    ]
    for pattern in patterns:
        matches = list(re.finditer(pattern, section))
        if len(matches) >= 2:
            entries = []
            for idx, match in enumerate(matches):
                end = matches[idx + 1].start() if idx + 1 < len(matches) else len(section)
                entries.append(section[match.end() : end])
            return entries

    blocks = re.split(r"\n\s*\n+", section)
    if len(blocks) >= 3:
        return blocks
    lines = [line.strip() for line in section.splitlines() if line.strip()]
    entries = []
    current: List[str] = []
    for line in lines:
        starts_new = bool(re.match(r"^[A-Z][A-Za-z'`-]+,\s+[A-Z]", line)) and bool(re.search(r"\b(19|20)\d{2}\b", line))
        if starts_new and current:
            entries.append(" ".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        entries.append(" ".join(current))
    return entries


def _clean_reference(raw: str) -> str:
    raw = re.sub(r"\s+", " ", raw).strip()
    raw = re.sub(r"^\[\d{1,3}\]\s*", "", raw)
    raw = re.sub(r"^\d{1,3}\.\s*", "", raw)
    return raw


def _guess_reference_title(raw: str) -> str:
    quoted = re.search(r"[\"“](.+?)[\"”]", raw)
    if quoted and _looks_like_title(quoted.group(1)):
        return _clean_title(quoted.group(1))

    parts = [p.strip() for p in re.split(r"\.\s+", raw) if p.strip()]
    candidates = []
    for part in parts[1:5]:
        part = re.sub(r"\b(arXiv|doi|http|https)\b.*$", "", part, flags=re.I).strip()
        if _looks_like_title(part) and not re.search(r"\b(Proceedings|Conference|Journal|Transactions|ICASSP|NeurIPS|ICLR|ACL|IEEE|ACM)\b", part):
            candidates.append(part)
    if candidates:
        return _clean_title(max(candidates, key=len))
    return ""


def _guess_reference_year(raw: str) -> Optional[int]:
    matches = re.findall(r"\b(19|20)\d{2}\b", raw)
    if not matches:
        return None
    full = re.search(r"\b((?:19|20)\d{2})\b", raw)
    return int(full.group(1)) if full else None


def _guess_reference_doi(raw: str) -> str:
    match = re.search(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b", raw)
    return match.group(0).rstrip(".,)") if match else ""


def _guess_reference_url(raw: str) -> str:
    match = re.search(r"https?://\S+", raw)
    return match.group(0).rstrip(".,)") if match else ""
