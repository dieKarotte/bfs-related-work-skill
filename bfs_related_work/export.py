from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

from .database import Database
from .utils import read_json


def _write_csv(path: Path, rows: Iterable[dict]) -> None:
    rows = list(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def export_all(db: Database, data_dir: Path) -> None:
    for table in ["papers", "mentions", "edges", "skipped_refs", "external_refs", "resolution_attempts"]:
        converted = []
        for row in db.rows(table):
            converted.append({key: row[key] for key in row.keys()})
        _write_csv(data_dir / f"{table}.csv", converted)
    write_survey_notes(db, data_dir / "survey_notes.md")
    write_graph_summary(db, data_dir / "graph_summary.md")


def write_survey_notes(db: Database, path: Path) -> None:
    papers = db.rows("papers")
    mentions = db.rows("mentions")
    by_target = defaultdict(list)
    for mention in mentions:
        by_target[mention["target_paper_id"]].append(mention)

    # Grouping is a convenience for skimming the crawl, not a taxonomy: the
    # real sectioning happens in pipeline/curate.py against scope.yaml.
    groups = [
        ("Datasets and Benchmarks", ["dataset", "benchmark", "corpus"]),
        ("Evaluation and Metrics", ["metric", "evaluation", "accuracy", "error"]),
        ("Surveys and Overviews", ["survey", "overview", "review", "tutorial"]),
        ("Reported Limitations", ["limitation"]),
    ]
    assigned = set()
    lines = ["# Survey Notes", ""]
    for group, needles in groups:
        lines.append(f"## {group}")
        wrote = False
        for paper in papers:
            haystack = " ".join(str(paper[k] or "") for k in ["title", "source_status"]).lower()
            analysis_path = paper["analysis_path"]
            if analysis_path:
                analysis = read_json(Path(analysis_path), {})
                haystack += " " + json.dumps(analysis, ensure_ascii=False).lower()
            if any(needle in haystack for needle in needles):
                assigned.add(paper["paper_id"])
                lines.extend(_paper_note_lines(paper, by_target.get(paper["paper_id"], [])))
                wrote = True
        if not wrote:
            lines.append("- No papers assigned yet.")
        lines.append("")

    lines.append("## Other Papers")
    for paper in papers:
        if paper["paper_id"] not in assigned:
            lines.extend(_paper_note_lines(paper, by_target.get(paper["paper_id"], [])))
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _paper_note_lines(paper, mentions) -> list:
    title = paper["title"] or paper["paper_id"]
    lines = [
        f"- **{title}** ({paper['paper_id']})",
        f"  - Type: {paper['id_type']}; depth: {paper['depth_first_seen']}; score: {paper['relevance_score']}",
        f"  - Folder: `{paper['paper_dir']}`",
    ]
    if mentions:
        srcs = ", ".join(sorted({m["source_paper_id"] for m in mentions if m["source_paper_id"]}))
        lines.append(f"  - Mentioned by: {srcs}")
    else:
        lines.append("  - Mentioned by: seed or not recorded")
    return lines


def write_graph_summary(db: Database, path: Path) -> None:
    papers = db.rows("papers")
    mentions = db.rows("mentions")
    skipped = db.rows("skipped_refs")
    depth_counts = Counter(str(p["depth_first_seen"]) for p in papers)
    mention_counts = Counter(m["target_paper_id"] for m in mentions)
    lines = ["# BFS Graph Summary", "", "## Depth Counts"]
    for depth, count in sorted(depth_counts.items()):
        lines.append(f"- Depth {depth}: {count}")
    lines.append("")
    lines.append("## Top Mentioned Papers")
    for paper_id, count in mention_counts.most_common(20):
        lines.append(f"- {paper_id}: {count}")
    lines.append("")
    lines.append("## Unresolved / Skipped References")
    lines.append(f"- Total skipped refs: {len(skipped)}")
    by_reason = Counter(row["reason"] for row in skipped)
    for reason, count in by_reason.most_common():
        lines.append(f"- {reason}: {count}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

