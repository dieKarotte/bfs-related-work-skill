from __future__ import annotations

import time
import ssl
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional

from .utils import normalize_arxiv_id, normalize_title
from .config import USER_AGENT


ATOM = "{http://www.w3.org/2005/Atom}"


class ArxivApiError(Exception):
    pass


class ArxivClient:
    def __init__(self, min_interval: float = 3.0, timeout: float = 10) -> None:
        self.min_interval = min_interval
        self.timeout = timeout
        self.last_request_at: Optional[float] = None

    def _throttle(self) -> None:
        if self.last_request_at is None:
            return
        elapsed = time.monotonic() - self.last_request_at
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)

    def _query(self, params: Dict[str, str]) -> List[ET.Element]:
        self._throttle()
        url = "http://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        self.last_request_at = time.monotonic()
        try:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as response:
                    body = response.read()
            except Exception:
                context = ssl._create_unverified_context()
                with urllib.request.urlopen(req, timeout=self.timeout, context=context) as response:
                    body = response.read()
            root = ET.fromstring(body)
        except Exception as exc:
            raise ArxivApiError(str(exc)) from exc
        if root.tag != f"{ATOM}feed":
            raise ArxivApiError("arXiv returned a non-Atom response")
        return root.findall(f"{ATOM}entry")

    @staticmethod
    def _entry_to_dict(entry: ET.Element) -> Dict[str, Any]:
        def text(name: str) -> str:
            node = entry.find(f"{ATOM}{name}")
            return " ".join((node.text or "").split()) if node is not None else ""

        entry_id = text("id")
        arxiv_id = normalize_arxiv_id(entry_id)
        published = text("published")
        authors = []
        for author in entry.findall(f"{ATOM}author"):
            name = author.find(f"{ATOM}name")
            if name is not None and name.text:
                authors.append(" ".join(name.text.split()))
        pdf = ""
        for link in entry.findall(f"{ATOM}link"):
            if link.get("title") == "pdf" or link.get("type") == "application/pdf":
                pdf = link.get("href", "")
        return {
            "arxiv_id": arxiv_id,
            "title": text("title"),
            "summary": text("summary"),
            "authors": authors,
            "year": int(published[:4]) if published[:4].isdigit() else None,
            "published": published[:10],
            "links": {
                "arxiv_abs": f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else entry_id,
                "arxiv_pdf": pdf or (f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else ""),
                "arxiv_source": f"https://arxiv.org/e-print/{arxiv_id}" if arxiv_id else "",
            },
        }

    def id_lookup(self, arxiv_id: str) -> Optional[Dict[str, Any]]:
        entries = self._query({"id_list": normalize_arxiv_id(arxiv_id)})
        return self._entry_to_dict(entries[0]) if entries else None

    def title_search(self, title: str, max_results: int = 5) -> List[Dict[str, Any]]:
        entries = self._query({"search_query": f'ti:"{title}"', "max_results": str(max_results)})
        return [self._entry_to_dict(entry) for entry in entries]


def title_similarity(a: str, b: str) -> float:
    na = normalize_title(a)
    nb = normalize_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()
