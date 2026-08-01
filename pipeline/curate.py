#!/usr/bin/env python3
"""Stage 2 - turn the crawled corpus into a curated, sectioned paper list.

The crawl is deliberately over-inclusive: breadth-first expansion is how you
avoid missing work, and the cost is that plenty of what it finds is background,
tooling, or off-topic. This stage applies the scope rules in
``configs/scope.yaml`` and writes a paper list with a written reason attached
to every inclusion and exclusion.

The point of recording reasons is that a reader can audit coverage. "Not in the
list" then means "excluded for reason X", not "we never saw it".

Papers the rules cannot decide are marked ``borderline`` and written to a
separate file for a human (or an LLM pass) to adjudicate; supply the verdicts
back with ``--verdicts`` and re-run.

Usage:
    python pipeline/curate.py
    python pipeline/curate.py --verdicts my_verdicts.csv
"""

from __future__ import annotations

import argparse
import csv
import glob
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.utils import load_yamlish  # noqa: E402
from _common import add_workspace_arg, paths, require, workspace_from_args  # noqa: E402

COLUMNS = ["arxiv_id", "title", "year", "depth", "section", "tier", "primary_area",
           "status", "reason", "summary"]


def clean_title(title: str) -> str:
    """Light cleanup only. Authoritative titles come from refresh_metadata.py."""
    text = re.sub(r"\\\\|\\newline", " ", title or "")
    text = re.sub(r"[{}$]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def year_from_id(arxiv_id: str) -> int:
    """Offline year fallback: the id encodes YYMM."""
    match = re.match(r"^(\d{2})(\d{2})\.", arxiv_id or "")
    if not match:
        return 0
    yy = int(match.group(1))
    return 2000 + yy if yy < 90 else 1900 + yy


def load_scope(path: Path) -> Dict:
    scope = load_yamlish(path)
    return {
        "include_areas": set(scope.get("include_areas") or []),
        "exclude_areas": set(scope.get("exclude_areas") or []),
        "borderline_areas": set(scope.get("borderline_areas") or []),
        "core_tiers": set(scope.get("core_tiers") or ["core"]),
        "adjacent_tiers": set(scope.get("adjacent_tiers") or ["adjacent"]),
        "strong_relations": set(scope.get("strong_relations") or []),
        "section_map": {e["area"]: e["section"] for e in (scope.get("section_map") or [])
                        if isinstance(e, dict) and "area" in e and "section" in e},
        "section_titles": {e["section"]: e.get("title", e["section"])
                           for e in (scope.get("sections") or [])
                           if isinstance(e, dict) and "section" in e},
        "protected_ids": [str(i) for i in (scope.get("protected_ids") or [])],
        "manual_exclude": {str(e["id"]): e.get("reason", "manual")
                           for e in (scope.get("manual_exclude") or [])
                           if isinstance(e, dict) and "id" in e},
        "min_relevance": float(scope.get("min_relevance_score", 0.0)),
    }


def decide(arxiv_id: str, tier: Optional[str], area: Optional[str],
           relation: Optional[str], score: float, scope: Dict) -> Tuple[str, str]:
    """Return (status, reason). Status is include / exclude / borderline."""
    if arxiv_id in scope["manual_exclude"]:
        return "exclude", scope["manual_exclude"][arxiv_id]
    if area in scope["exclude_areas"]:
        return "exclude", f"out_of_scope_area:{area}"
    if tier in scope["core_tiers"]:
        if area in scope["include_areas"]:
            return "include", f"core+{area}"
        if area in scope["borderline_areas"]:
            return "borderline", f"core_but_{area}_needs_scope_check"
        return "borderline", f"core_unmapped_area:{area or 'none'}"
    if tier in scope["adjacent_tiers"]:
        if relation in scope["strong_relations"]:
            return "include", f"adjacent+{relation}"
        return "borderline", f"adjacent_weak_relation:{relation or 'none'}"
    if score and score >= scope["min_relevance"]:
        return "borderline", f"unclassified_but_scored:{score:g}"
    return "exclude", f"unclassified_tier:{tier or 'none'}"


def section_for(area: Optional[str], scope: Dict) -> str:
    return scope["section_map"].get(area or "", "unassigned")


def load_verdicts(patterns: List[str]) -> Dict[str, Dict[str, str]]:
    """Read adjudicated borderline decisions.

    Draft files are skipped: "*_draft.csv" also matches a verdicts glob and,
    sorting after the final file, would overwrite good verdicts with stale ones.
    """
    verdicts: Dict[str, Dict[str, str]] = {}
    for pattern in patterns:
        for path in sorted(glob.glob(pattern)):
            if path.endswith("_draft.csv"):
                print(f"  skipping draft verdicts: {Path(path).name}")
                continue
            with open(path, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    if row.get("arxiv_id"):
                        verdicts[row["arxiv_id"].strip()] = row
            print(f"  read verdicts: {Path(path).name}")
    return verdicts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_workspace_arg(parser)
    parser.add_argument("--scope", default=None, help="scope rules YAML")
    parser.add_argument("--verdicts", action="append", default=None,
                        help="CSV of adjudicated borderline rows (arxiv_id,verdict,section,reason). Repeatable; globs allowed.")
    args = parser.parse_args()

    workspace = workspace_from_args(args)
    p = paths(workspace)
    require(p["db"], "python -m bfs_related_work")

    scope_path = Path(args.scope) if args.scope else workspace / "configs" / "scope.yaml"
    if not scope_path.exists():
        scope_path = Path(__file__).resolve().parent.parent / "configs" / "scope.example.yaml"
    print(f"scope rules: {scope_path}")
    scope = load_scope(scope_path)

    connection = sqlite3.connect(p["db"])
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT arxiv_id, title, depth_first_seen, relevance_category, relevance_score, "
        "       relevance_reason "
        "FROM papers WHERE id_type='arxiv' AND visited=1"
    ).fetchall()
    connection.close()

    # Optional per-paper classification produced by an LLM pass. Absent is fine:
    # the crawler's own relevance category is used instead.
    labels = {}
    labels_path = p["data"] / "paper_labels.json"
    if labels_path.exists():
        from _common import read_json
        labels = read_json(labels_path, {})

    records: List[Dict[str, str]] = []
    for row in rows:
        arxiv_id = row["arxiv_id"]
        label = labels.get(arxiv_id, {})
        tier = label.get("tier") or row["relevance_category"]
        area = label.get("primary_area") or row["relevance_category"]
        relation = label.get("relation")
        score = float(row["relevance_score"] or 0.0)
        status, reason = decide(arxiv_id, tier, area, relation, score, scope)
        records.append({
            "arxiv_id": arxiv_id,
            "title": clean_title(row["title"]),
            "year": str(year_from_id(arxiv_id)),
            "depth": str(row["depth_first_seen"]),
            "section": section_for(area, scope) if status != "exclude" else "",
            "tier": tier or "",
            "primary_area": area or "",
            "status": status,
            "reason": reason,
            "summary": (label.get("summary") or "")[:300],
        })

    verdicts = load_verdicts(args.verdicts) if args.verdicts else {}
    if verdicts:
        for record in records:
            verdict = verdicts.get(record["arxiv_id"])
            if not verdict or record["status"] != "borderline":
                continue
            decision = (verdict.get("verdict") or "").strip().lower()
            if decision == "include":
                record["status"] = "include"
                record["section"] = (verdict.get("section") or "").strip() or record["section"] or "unassigned"
                record["reason"] = "adjudicated: " + (verdict.get("reason") or "include")
            elif decision == "exclude":
                record["status"] = "exclude"
                record["reason"] = "adjudicated: " + (verdict.get("reason") or "exclude")

    counts = Counter(r["status"] for r in records)
    included = [r for r in records if r["status"] == "include"]
    borderline = [r for r in records if r["status"] == "borderline"]

    p["data"].mkdir(parents=True, exist_ok=True)
    for target, subset in ((p["candidates"], records),
                           (p["data"] / "borderline.csv", borderline)):
        with open(target, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(subset)

    included.sort(key=lambda r: (r["section"], -int(r["year"] or 0), r["arxiv_id"]))
    with open(p["paper_list"], "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(included)

    by_section: Dict[str, List[Dict[str, str]]] = {}
    for record in included:
        by_section.setdefault(record["section"], []).append(record)
    lines = ["# Curated paper list", "",
             f"{len(included)} papers included from {len(records)} crawled and visited.", ""]
    for section in sorted(by_section):
        title = scope["section_titles"].get(section, section)
        lines.append(f"\n## {title} ({len(by_section[section])})\n")
        for record in by_section[section]:
            note = f" - {record['summary']}" if record["summary"] else ""
            lines.append(f"- `{record['arxiv_id']}` ({record['year']}) **{record['title']}**{note}")
    p["paper_list_md"].write_text("\n".join(lines), encoding="utf-8")

    print(f"\nvisited papers: {len(records)}")
    for status in ("include", "borderline", "exclude"):
        print(f"  {status:11s} {counts.get(status, 0)}")
    print("\nby section:")
    for section, subset in sorted(by_section.items()):
        print(f"  {section:28s} {len(subset)}")

    missing_protected = [i for i in scope["protected_ids"]
                         if i not in {r['arxiv_id'] for r in included}]
    if missing_protected:
        print(f"\nPROTECTED IDS MISSING ({len(missing_protected)}) - fix scope rules or seeds:")
        for arxiv_id in missing_protected:
            print(f"  {arxiv_id}")

    print(f"\nwrote {p['paper_list']}")
    print(f"wrote {p['paper_list_md']}")
    print(f"wrote {p['candidates']}")
    if borderline:
        print(f"wrote {p['data'] / 'borderline.csv'}  ({len(borderline)} need adjudication)")
        print("  adjudicate, then re-run with --verdicts <file.csv>")
    return 1 if missing_protected else 0


if __name__ == "__main__":
    raise SystemExit(main())
