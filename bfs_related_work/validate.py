from __future__ import annotations

import json
from pathlib import Path
from typing import List

from .database import Database


def validate_outputs(db: Database) -> List[str]:
    errors: List[str] = []
    papers = db.rows("papers")
    edges = db.rows("edges")
    mentions = db.rows("mentions")

    mention_pairs = {(m["source_paper_id"], m["target_paper_id"]) for m in mentions}
    for paper in papers:
        paper_dir = Path(paper["paper_dir"] or "")
        if not paper_dir.exists():
            errors.append(f"missing paper_dir for {paper['paper_id']}: {paper_dir}")
            continue
        if paper["id_type"] == "arxiv":
            for name in ["metadata.json", "analysis.json", "benchmarks.json", "note.md", "outbound_refs.json"]:
                if paper["visited"] and not (paper_dir / name).exists():
                    errors.append(f"missing {name} for visited arxiv paper {paper['paper_id']}")
        if paper["id_type"] == "external":
            for name in ["metadata.json", "inbound_mentions.json", "note.md"]:
                if not (paper_dir / name).exists():
                    errors.append(f"missing {name} for external paper {paper['paper_id']}")

    for edge in edges:
        pair = (edge["src_paper_id"], edge["dst_paper_id"])
        if pair not in mention_pairs:
            errors.append(f"edge without mention: {edge['src_paper_id']} -> {edge['dst_paper_id']}")

    for mention in mentions:
        if mention["target_id_type"] == "arxiv":
            target_dir = None
            for paper in papers:
                if paper["paper_id"] == mention["target_paper_id"]:
                    target_dir = Path(paper["paper_dir"])
                    break
            if target_dir is None or not (target_dir / "inbound_mentions.json").exists():
                errors.append(f"arxiv mention target missing inbound file: {mention['target_paper_id']}")
            elif not _inbound_contains(target_dir / "inbound_mentions.json", mention["source_paper_id"], mention["target_paper_id"]):
                errors.append(f"inbound file missing source mention: {mention['source_paper_id']} -> {mention['target_paper_id']}")

    return errors


def _inbound_contains(path: Path, source_id: str, target_id: str) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return any(item.get("source_paper_id") == source_id and item.get("target_paper_id") == target_id for item in data if isinstance(item, dict))

