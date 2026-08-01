from __future__ import annotations

import json
import re
import ssl
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .arxiv_api import ArxivApiError, ArxivClient, title_similarity
from .utils import extract_arxiv_id, is_generic_title, normalize_arxiv_id, normalize_title
from .config import USER_AGENT


@dataclass
class ResolutionResult:
    status: str
    arxiv_id: str = ""
    title: str = ""
    year: Optional[int] = None
    method: str = ""
    confidence: float = 0.0
    reason: str = ""
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    evidence: Dict[str, Any] = field(default_factory=dict)


class Resolver:
    def __init__(self, config: Dict[str, Any], manual_resolutions: Optional[Dict[str, Any]] = None) -> None:
        self.config = config
        self.manual = manual_resolutions or {}
        self.network_timeout = float(config.get("network_timeout_seconds", 12))
        self.arxiv = ArxivClient(
            float(config.get("arxiv_request_interval_seconds", 3.0)),
            timeout=float(config.get("arxiv_timeout_seconds", self.network_timeout)),
        )

    def resolve(self, ref: Dict[str, Any], source_paper_id: str = "") -> ResolutionResult:
        attempts: List[Dict[str, Any]] = []
        title = ref.get("title") or ""
        year = ref.get("year")

        manual = self._manual_lookup(ref)
        if manual:
            result = ResolutionResult(
                status="resolved_arxiv",
                arxiv_id=normalize_arxiv_id(manual["arxiv_id"]),
                title=title,
                year=year,
                method="manual_resolution",
                confidence=float(manual.get("confidence", 1.0)),
                evidence={"manual": manual},
            )
            result.attempts.append(self._attempt(source_paper_id, ref, "manual_resolution", "resolved", result))
            return result

        direct_id = normalize_arxiv_id(ref.get("arxiv_id") or extract_arxiv_id(" ".join(str(ref.get(k, "")) for k in ["raw_citation", "url", "doi"])))
        if direct_id:
            if not self.config.get("verify_direct_arxiv_id", False):
                result = ResolutionResult(
                    status="resolved_arxiv",
                    arxiv_id=direct_id,
                    title=ref.get("title", ""),
                    year=ref.get("year"),
                    method="direct_arxiv_id",
                    confidence=1.0,
                    evidence={"direct_id_present": True, "verification_skipped": True},
                )
                result.attempts.append(self._attempt(source_paper_id, ref, "direct_arxiv_id", "resolved", result))
                return result
            result = self._verify_direct_id(direct_id, ref, source_paper_id)
            attempts.extend(result.attempts)
            if result.status == "resolved_arxiv":
                return result

        doi = ref.get("doi") or ""
        if doi and self.config.get("enable_doi_lookup", True):
            doi_result = self._doi_lookup(doi, ref, source_paper_id)
            attempts.extend(doi_result.attempts)
            if doi_result.status == "resolved_arxiv":
                return doi_result
            if not title and doi_result.title:
                title = doi_result.title
                ref = dict(ref)
                ref["title"] = title
                ref["year"] = doi_result.year or ref.get("year")

        if title and self.config.get("enable_arxiv_title_search", True):
            title_result = self._arxiv_title_search(ref, source_paper_id)
            attempts.extend(title_result.attempts)
            if title_result.status in {"resolved_arxiv", "ambiguous"}:
                return title_result

        if title and self.config.get("enable_openalex_fallback", False):
            oa_result = self._openalex_search(ref, source_paper_id)
            attempts.extend(oa_result.attempts)
            if oa_result.status == "resolved_arxiv":
                return oa_result

        if title and self.config.get("enable_semantic_scholar_fallback", False):
            s2_result = self._semantic_scholar_search(ref, source_paper_id)
            attempts.extend(s2_result.attempts)
            if s2_result.status == "resolved_arxiv":
                return s2_result

        result = ResolutionResult(
            status="external_only" if title else "unresolved",
            title=title,
            year=year,
            method="unresolved",
            confidence=0.0,
            reason="no_arxiv_match",
            attempts=attempts,
        )
        result.attempts.append(self._attempt(source_paper_id, ref, "final", result.status, result))
        return result

    def _manual_lookup(self, ref: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        resolutions = self.manual.get("resolutions", [])
        title_norm = normalize_title(ref.get("title", ""))
        for item in resolutions or []:
            if normalize_title(item.get("title", "")) == title_norm or item.get("raw_citation") == ref.get("raw_citation"):
                return item
        return None

    def _verify_direct_id(self, arxiv_id: str, ref: Dict[str, Any], source_paper_id: str) -> ResolutionResult:
        try:
            candidate = self.arxiv.id_lookup(arxiv_id)
        except ArxivApiError as exc:
            result = ResolutionResult(
                status="resolved_arxiv",
                arxiv_id=arxiv_id,
                title=ref.get("title", ""),
                year=ref.get("year"),
                method="direct_arxiv_id_unverified",
                confidence=0.85,
                reason=f"arxiv_api_unavailable_but_direct_id_present: {exc}",
                evidence={"api_error": str(exc), "direct_id_present": True},
            )
            result.attempts.append(self._attempt(source_paper_id, ref, "direct_arxiv_id_unverified", "resolved", result))
            return result
        if not candidate:
            result = ResolutionResult(status="unresolved", arxiv_id=arxiv_id, method="direct_arxiv_id", reason="arxiv_id_not_found")
            result.attempts.append(self._attempt(source_paper_id, ref, "direct_arxiv_id", "not_found", result))
            return result
        ref_title = ref.get("title") or candidate.get("title", "")
        sim = title_similarity(ref_title, candidate.get("title", ""))
        if ref.get("title") and sim < float(self.config.get("title_similarity_review", 0.70)):
            result = ResolutionResult(
                status="ambiguous",
                arxiv_id=arxiv_id,
                title=candidate.get("title", ""),
                year=candidate.get("year"),
                method="direct_arxiv_id",
                confidence=sim,
                reason="direct_id_title_mismatch",
                evidence={"candidate": candidate},
            )
            result.attempts.append(self._attempt(source_paper_id, ref, "direct_arxiv_id", "ambiguous", result))
            return result
        result = ResolutionResult(
            status="resolved_arxiv",
            arxiv_id=arxiv_id,
            title=candidate.get("title", ""),
            year=candidate.get("year"),
            method="direct_arxiv_id",
            confidence=max(sim, 0.95 if not ref.get("title") else sim),
            evidence={"candidate": candidate},
        )
        result.attempts.append(self._attempt(source_paper_id, ref, "direct_arxiv_id", "resolved", result))
        return result

    def _arxiv_title_search(self, ref: Dict[str, Any], source_paper_id: str) -> ResolutionResult:
        title = ref.get("title") or ""
        if is_generic_title(title) and not self.config.get("accept_generic_title", False):
            result = ResolutionResult(status="external_only", title=title, method="arxiv_title_search", reason="generic_title")
            result.attempts.append(self._attempt(source_paper_id, ref, "arxiv_title_search", "generic_title", result))
            return result
        try:
            candidates = self.arxiv.title_search(title, int(self.config.get("max_arxiv_candidates", 5)))
        except ArxivApiError as exc:
            result = ResolutionResult(status="unresolved", title=title, method="arxiv_title_search", reason=str(exc))
            result.attempts.append(self._attempt(source_paper_id, ref, "arxiv_title_search", "api_unavailable", result))
            return result
        accept = float(self.config.get("title_similarity_accept", 0.90))
        review = float(self.config.get("title_similarity_review", 0.70))
        scored = []
        for candidate in candidates:
            sim = title_similarity(title, candidate.get("title", ""))
            first_author_ok = self._first_author_matches(ref.get("authors") or [], candidate.get("authors") or [])
            year_ok = self._year_matches(ref.get("year"), candidate.get("year"))
            exact = normalize_title(title) == normalize_title(candidate.get("title", ""))
            score = sim + (0.04 if first_author_ok else 0.0) + (0.03 if year_ok else 0.0)
            scored.append((score, sim, first_author_ok, year_ok, exact, candidate))
        scored.sort(key=lambda x: x[0], reverse=True)
        if not scored:
            result = ResolutionResult(status="external_only", title=title, method="arxiv_title_search", reason="no_candidates")
            result.attempts.append(self._attempt(source_paper_id, ref, "arxiv_title_search", "no_candidates", result))
            return result
        score, sim, first_author_ok, year_ok, exact, candidate = scored[0]
        if exact or (sim >= accept and (first_author_ok or not ref.get("authors")) and year_ok):
            result = ResolutionResult(
                status="resolved_arxiv",
                arxiv_id=candidate.get("arxiv_id", ""),
                title=candidate.get("title", ""),
                year=candidate.get("year"),
                method="arxiv_title_search",
                confidence=min(score, 1.0),
                evidence={"candidate": candidate, "similarity": sim, "exact_title": exact, "year_ok": year_ok, "first_author_ok": first_author_ok},
            )
            result.attempts.append(self._attempt(source_paper_id, ref, "arxiv_title_search", "resolved", result))
            return result
        if sim >= review:
            result = ResolutionResult(
                status="ambiguous",
                arxiv_id=candidate.get("arxiv_id", ""),
                title=candidate.get("title", ""),
                year=candidate.get("year"),
                method="arxiv_title_search",
                confidence=sim,
                reason="below_accept_threshold",
                evidence={"candidate": candidate, "similarity": sim},
            )
            result.attempts.append(self._attempt(source_paper_id, ref, "arxiv_title_search", "ambiguous", result))
            return result
        result = ResolutionResult(status="external_only", title=title, method="arxiv_title_search", confidence=sim, reason="low_similarity")
        result.attempts.append(self._attempt(source_paper_id, ref, "arxiv_title_search", "not_found", result))
        return result

    def _doi_lookup(self, doi: str, ref: Dict[str, Any], source_paper_id: str) -> ResolutionResult:
        doi_clean = doi.strip().replace("https://doi.org/", "")
        url = "https://api.crossref.org/works/" + urllib.parse.quote(doi_clean)
        result = self._json_get(url, self.network_timeout)
        arxiv_id = extract_arxiv_id(json.dumps(result, ensure_ascii=False)) if result else ""
        title = ""
        year = None
        if result and result.get("message"):
            msg = result["message"]
            title = " ".join(msg.get("title", [])[:1])
            issued = msg.get("issued", {}).get("date-parts", [])
            if issued and issued[0]:
                year = issued[0][0]
        if arxiv_id:
            verified = self._verify_direct_id(arxiv_id, dict(ref, title=ref.get("title") or title, year=ref.get("year") or year), source_paper_id)
            verified.method = "doi_then_arxiv"
            return verified
        rr = ResolutionResult(status="unresolved", title=title, year=year, method="doi_lookup", reason="no_arxiv_relation", evidence={"crossref": result or {}})
        rr.attempts.append(self._attempt(source_paper_id, ref, "doi_lookup", "metadata_only", rr))
        return rr

    def _openalex_search(self, ref: Dict[str, Any], source_paper_id: str) -> ResolutionResult:
        title = ref.get("title") or ""
        url = "https://api.openalex.org/works?per-page=5&search=" + urllib.parse.quote(title)
        data = self._json_get(url, self.network_timeout)
        arxiv_id = extract_arxiv_id(json.dumps(data, ensure_ascii=False)) if data else ""
        if arxiv_id:
            verified = self._verify_direct_id(arxiv_id, ref, source_paper_id)
            verified.method = "openalex_then_arxiv"
            return verified
        rr = ResolutionResult(status="unresolved", title=title, method="openalex_search", reason="no_arxiv_relation", evidence={"openalex": data or {}})
        rr.attempts.append(self._attempt(source_paper_id, ref, "openalex_search", "metadata_only", rr))
        return rr

    def _semantic_scholar_search(self, ref: Dict[str, Any], source_paper_id: str) -> ResolutionResult:
        title = ref.get("title") or ""
        fields = "title,year,authors,externalIds,url,openAccessPdf"
        url = "https://api.semanticscholar.org/graph/v1/paper/search?limit=5&fields=" + fields + "&query=" + urllib.parse.quote(title)
        data = self._json_get(url, self.network_timeout)
        arxiv_id = extract_arxiv_id(json.dumps(data, ensure_ascii=False)) if data else ""
        if arxiv_id:
            verified = self._verify_direct_id(arxiv_id, ref, source_paper_id)
            verified.method = "semantic_scholar_then_arxiv"
            return verified
        rr = ResolutionResult(status="unresolved", title=title, method="semantic_scholar_search", reason="no_arxiv_relation", evidence={"semantic_scholar": data or {}})
        rr.attempts.append(self._attempt(source_paper_id, ref, "semantic_scholar_search", "metadata_only", rr))
        return rr

    @staticmethod
    def _json_get(url: str, timeout: float = 12) -> Optional[Dict[str, Any]]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except Exception:
                context = ssl._create_unverified_context()
                with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
                    return json.loads(response.read().decode("utf-8"))
        except Exception:
            return None

    @staticmethod
    def _first_author_matches(ref_authors: List[str], cand_authors: List[str]) -> bool:
        if not ref_authors or not cand_authors:
            return False
        def last(name: str) -> str:
            parts = re.sub(r"[^A-Za-z ]", " ", name).lower().split()
            return parts[-1] if parts else ""
        return bool(last(ref_authors[0]) and last(ref_authors[0]) == last(cand_authors[0]))

    @staticmethod
    def _year_matches(ref_year: Any, cand_year: Any) -> bool:
        if not ref_year or not cand_year:
            return True
        try:
            return abs(int(ref_year) - int(cand_year)) <= 1
        except Exception:
            return True

    @staticmethod
    def _attempt(source_paper_id: str, ref: Dict[str, Any], method: str, status: str, result: ResolutionResult) -> Dict[str, Any]:
        return {
            "source_paper_id": source_paper_id,
            "raw_citation": ref.get("raw_citation", ""),
            "parsed_title": ref.get("title", "") or result.title,
            "parsed_authors": ref.get("authors", []),
            "parsed_year": ref.get("year") or result.year,
            "parsed_venue": ref.get("venue", ""),
            "parsed_doi": ref.get("doi", ""),
            "candidate_arxiv_id": result.arxiv_id,
            "candidate_title": result.title,
            "candidate_year": result.year,
            "method": method,
            "status": status,
            "confidence": result.confidence,
            "evidence": result.evidence or {"reason": result.reason},
        }
