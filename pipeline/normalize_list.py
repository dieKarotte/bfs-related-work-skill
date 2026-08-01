#!/usr/bin/env python3
"""Stage 5 - rewrite the paper list using the verified arXiv metadata.

After this runs, ``paper_list.csv`` contains only ids that the arXiv API
actually resolved, with authoritative titles and years. Papers that turned out
not to be arXiv papers are not deleted: they live in ``data/external_refs.json``
with their bookkeeping intact, so the bibliography can be built from the union
without a single unverified citation.

The pre-normalization list is preserved at ``paper_list.raw.csv`` and the full
diff at ``data/normalization_report.json``, so any correction can be inspected.

Usage:
    python pipeline/normalize_list.py
    python pipeline/normalize_list.py --dry-run
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.arxiv_api import title_similarity  # noqa: E402
from bfs_related_work.utils import is_generic_title, load_yamlish, normalize_arxiv_id  # noqa: E402
from _common import (  # noqa: E402
    add_workspace_arg, paths, read_json, require, workspace_from_args, write_json,
)


def render_markdown(rows: List[Dict[str, str]], external: List[dict],
                    section_titles: Dict[str, str]) -> str:
    """Regenerate paper_list.md from the corrected rows.

    curate.py writes this file first, from crawled titles. Without this the
    Markdown keeps the broken versions ("`: Efficient Finetuning of Quantized
    LLMs`") while the CSV and bibliography carry the verified ones, and the
    file people actually read is the wrong one.
    """
    grouped: Dict[str, List[tuple]] = {}
    for row in rows:
        grouped.setdefault(row.get("section", ""), []).append(
            (row.get("year", ""), row["arxiv_id"], row.get("title", ""),
             row.get("summary", ""), False)
        )
    for record in external:
        grouped.setdefault(record.get("section", ""), []).append(
            (str(record.get("year") or ""), record.get("doi", ""),
             record.get("title", ""), record.get("summary", ""), True)
        )

    total = len(rows) + len(external)
    # This stage sees the curated list, not the crawl, so it reports only what
    # it can verify: how many papers are in the list and where they came from.
    lines = ["# Curated paper list", "",
             f"{total} papers ({len(rows)} on arXiv, {len(external)} published elsewhere).",
             "Titles and years verified against the arXiv API.", ""]
    for section in sorted(grouped):
        entries = sorted(grouped[section], key=lambda e: (-int(e[0] or 0), e[1]))
        lines.append(f"\n## {section_titles.get(section, section)} ({len(entries)})\n")
        for year, ident, title, summary, is_external in entries:
            label = f"DOI {ident}" if is_external else ident
            note = f" - {summary}" if summary else ""
            lines.append(f"- `{label}` ({year}) **{title}**{note}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_workspace_arg(parser)
    parser.add_argument("--dry-run", action="store_true", help="report without writing")
    args = parser.parse_args()

    workspace = workspace_from_args(args)
    p = paths(workspace)
    require(p["paper_list"], "python pipeline/curate.py")
    require(p["metadata"], "python pipeline/refresh_metadata.py")

    metadata: Dict[str, dict] = read_json(p["metadata"], {})
    external: List[dict] = read_json(p["external_refs"], [])
    moved = {r["phantom_arxiv_id"] for r in external}

    with open(p["paper_list"], newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        columns = reader.fieldnames or []
        rows = list(reader)

    kept: List[Dict[str, str]] = []
    retitled, reyeared, dropped, suspect = [], [], [], []

    for row in rows:
        arxiv_id = normalize_arxiv_id(row["arxiv_id"].strip())
        record = metadata.get(arxiv_id)
        if not record:
            dropped.append({"arxiv_id": arxiv_id, "title": row.get("title", ""),
                            "moved_to_external": arxiv_id in moved})
            continue

        old_title, new_title = row.get("title", ""), record["title"]
        old_year, new_year = row.get("year", ""), str(record.get("year") or "")
        if old_title != new_title:
            retitled.append({"arxiv_id": arxiv_id, "from": old_title, "to": new_title,
                             "similarity": round(title_similarity(old_title, new_title), 3)})
        if old_year != new_year:
            reyeared.append({"arxiv_id": arxiv_id, "from": old_year, "to": new_year})
        if is_generic_title(new_title):
            suspect.append({"arxiv_id": arxiv_id, "title": new_title})

        row["arxiv_id"], row["title"], row["year"] = arxiv_id, new_title, new_year
        kept.append({c: row.get(c, "") for c in columns})

    kept.sort(key=lambda r: (r.get("section", ""), -int(r.get("year") or 0), r["arxiv_id"]))

    print(f"input rows:            {len(rows)}")
    print(f"kept (arXiv-verified): {len(kept)}")
    print(f"removed:               {len(dropped)} "
          f"({sum(1 for d in dropped if d['moved_to_external'])} moved to external_refs.json)")
    print(f"titles corrected:      {len(retitled)}")
    print(f"years corrected:       {len(reyeared)}")
    print(f"suspect titles left:   {len(suspect)}")

    external_sections = Counter(r.get("section", "") for r in external)
    print("\nsection distribution (arXiv + external):")
    for section, count in sorted(Counter(r.get("section", "") for r in kept).items()):
        extra = external_sections.get(section, 0)
        print(f"  {section:28s} {count:4d}" + (f" (+{extra} external)" if extra else ""))
    print(f"  {'TOTAL':28s} {len(kept):4d} (+{len(external)} external) = {len(kept) + len(external)}")

    if reyeared:
        print("\nyear corrections:")
        for item in reyeared[:12]:
            print(f"  {item['arxiv_id']}: {item['from'] or '<empty>'} -> {item['to']}")
        if len(reyeared) > 12:
            print(f"  ... {len(reyeared) - 12} more")
    if suspect:
        print("\nsuspect titles (short titles trip the heuristic; usually fine):")
        for item in suspect:
            print(f"  {item['arxiv_id']}: {item['title']}")

    if args.dry_run:
        print("\n[dry run] nothing written")
        return 0

    if not p["paper_list_raw"].exists():
        shutil.copy2(p["paper_list"], p["paper_list_raw"])
        print(f"\nbacked up original -> {p['paper_list_raw']}")

    with open(p["paper_list"], "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(kept)

    # Regenerate the Markdown so it cannot drift from the corrected CSV.
    scope_path = workspace / "configs" / "scope.yaml"
    section_titles: Dict[str, str] = {}
    if scope_path.exists():
        section_titles = {e["section"]: e.get("title", e["section"])
                          for e in (load_yamlish(scope_path).get("sections") or [])
                          if isinstance(e, dict) and "section" in e}
    p["paper_list_md"].write_text(
        render_markdown(kept, external, section_titles), encoding="utf-8"
    )

    write_json(p["data"] / "normalization_report.json", {
        "input_rows": len(rows), "kept": len(kept), "removed": dropped,
        "titles_corrected": retitled, "years_corrected": reyeared,
        "suspect_titles": suspect,
    })
    print(f"wrote {p['paper_list']}")
    print(f"wrote {p['paper_list_md']}")
    print(f"wrote {p['data'] / 'normalization_report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
