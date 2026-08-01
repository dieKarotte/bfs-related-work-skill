from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from .config import resolve_workspace
from .utils import append_json_list, slugify, write_json


class PaperStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = root or resolve_workspace()

    def arxiv_dir(self, arxiv_id: str) -> Path:
        path = self.root / "papers" / "arxiv" / arxiv_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def external_dir(self, title: str) -> Path:
        path = self.root / "papers" / "external" / slugify(title)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_metadata(self, paper_dir: Path, metadata: Dict[str, Any]) -> None:
        write_json(paper_dir / "metadata.json", metadata)

    def write_analysis(self, paper_dir: Path, analysis: Dict[str, Any]) -> None:
        write_json(paper_dir / "analysis.json", analysis)

    def write_benchmarks(self, paper_dir: Path, benchmarks: Dict[str, Any]) -> None:
        write_json(paper_dir / "benchmarks.json", benchmarks)

    def write_relevance(self, paper_dir: Path, relevance: Dict[str, Any]) -> None:
        write_json(paper_dir / "relevance.json", relevance)

    def write_outbound_refs(self, paper_dir: Path, refs: Any) -> None:
        write_json(paper_dir / "outbound_refs.json", refs)

    def append_inbound_mention(self, paper_dir: Path, mention: Dict[str, Any]) -> None:
        append_json_list(
            paper_dir / "inbound_mentions.json",
            mention,
            ["source_paper_id", "raw_citation", "resolution_method"],
        )

    def append_resolution_attempt(self, paper_dir: Path, attempt: Dict[str, Any]) -> None:
        append_json_list(
            paper_dir / "resolution_attempts.json",
            attempt,
            ["source_paper_id", "parsed_title", "method", "candidate_arxiv_id"],
        )

    def write_note(self, paper_dir: Path, content: str) -> None:
        (paper_dir / "note.md").write_text(content, encoding="utf-8")
