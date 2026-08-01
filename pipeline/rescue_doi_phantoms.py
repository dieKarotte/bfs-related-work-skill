#!/usr/bin/env python3
"""Stage 4 - recover papers whose "arXiv id" was really a publisher DOI.

A modern arXiv id looks like ``YYMM.NNNNN``. So does the tail of an IEEE DOI:
``10.1109/TASL.2009.2023644`` contains ``2009.2023644``, which a naive
extractor happily reads as the well-formed id ``2009.20236``. That id belongs
to no paper. Every such phantom is a citation to a real, correctly cited work
that would silently become a fabricated arXiv reference.

The underlying papers are not lost: the crawler stored their complete BibTeX in
``resolution_attempts.raw_citation``. This script reparses that BibTeX into
proper non-arXiv reference records keyed by DOI, so the work is cited correctly
instead of dropped.

Detection is computed, not hardcoded: every stored candidate id is re-tested
against the *fixed* extractor, and any id that only a DOI misparse could have
produced is flagged. That keeps the script correct when the crawl is re-run.

Usage:
    python pipeline/rescue_doi_phantoms.py
"""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.citation_extractor import ENTRY_RE, FIELD_RE, clean_latex  # noqa: E402
from bfs_related_work.utils import NEW_ARXIV_RE, extract_arxiv_id, normalize_arxiv_id  # noqa: E402
from _common import (  # noqa: E402
    add_workspace_arg, paths, read_json, require, workspace_from_args, write_json,
)

DOI_RE = re.compile(r"(?i)\bdoi\s*=\s*[{\"]?\s*(10\.\d{3,9}/[^\s,}\"]+)")

# BibTeX fields worth carrying into the bibliography, in output order.
BIB_FIELDS = ["author", "title", "booktitle", "journal", "publisher", "address",
              "volume", "number", "pages", "year", "month", "doi", "url", "note"]

PUBLISHED_TYPES = {"article", "inproceedings", "incollection", "book",
                   "phdthesis", "mastersthesis", "techreport"}


def parse_entry(raw: str) -> Optional[Dict[str, Any]]:
    """Parse one raw BibTeX entry string into type/key/fields."""
    match = ENTRY_RE.search(raw.strip() + "\n@")
    if not match:
        return None
    fields: Dict[str, str] = {}
    for field, value in FIELD_RE.findall(match.group(3)):
        cleaned = clean_latex(value)
        if cleaned:
            fields[field.lower()] = cleaned
    if not fields.get("title"):
        return None
    return {"entry_type": match.group(1).lower(), "citation_key": match.group(2).strip(),
            "fields": fields}


def richness(entry: Dict[str, Any]) -> tuple:
    """Prefer the fullest BibTeX record when several papers cite the same work."""
    fields = entry["fields"]
    return (len(fields), sum(len(v) for v in fields.values()))


def collect_phantoms(connection: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    """Find candidate ids that only a DOI misparse could have produced."""
    phantoms: Dict[str, Dict[str, Any]] = {}
    rows = connection.execute(
        "SELECT source_paper_id, raw_citation, parsed_doi, candidate_arxiv_id "
        "FROM resolution_attempts "
        "WHERE candidate_arxiv_id IS NOT NULL AND candidate_arxiv_id != ''"
    ).fetchall()

    for source, raw, parsed_doi, candidate in rows:
        candidate = normalize_arxiv_id(candidate or "")
        if not candidate:
            continue
        dois = {parsed_doi.strip()} if parsed_doi else set()
        dois.update(DOI_RE.findall(raw or ""))
        # arXiv's own DOI prefix legitimately contains the real id.
        dois = {d for d in dois if d and not d.lower().startswith("10.48550")}

        culprit = next(
            (d for d in dois
             if NEW_ARXIV_RE.search(d)
             and normalize_arxiv_id(NEW_ARXIV_RE.search(d).group(1)) == candidate),
            None,
        )
        # If the fixed extractor still finds this id, a genuine eprint field
        # exists elsewhere in the citation and it is not a phantom.
        if not culprit or extract_arxiv_id(raw or "") == candidate:
            continue

        entry = parse_entry(raw or "")
        if not entry:
            continue
        entry.update({"doi": culprit, "phantom_arxiv_id": candidate, "cited_by": [source]})
        previous = phantoms.get(candidate)
        if previous is None:
            phantoms[candidate] = entry
        else:
            merged = sorted(set(previous["cited_by"]) | {source})
            best = max((previous, entry), key=richness)
            best["cited_by"] = merged
            phantoms[candidate] = best
    return phantoms


def to_record(entry: Dict[str, Any], row: Dict[str, str]) -> Dict[str, Any]:
    fields = entry["fields"]
    entry_type = entry["entry_type"]
    if entry_type not in PUBLISHED_TYPES:
        entry_type = "inproceedings" if fields.get("booktitle") else "article"
    authors = [a.strip() for a in re.split(r"\s+and\s+", fields.get("author", "")) if a.strip()]
    return {
        "citation_key": entry["citation_key"],
        "entry_type": entry_type,
        "doi": entry["doi"],
        "title": fields.get("title", ""),
        "authors": authors,
        "year": int(fields["year"]) if fields.get("year", "").isdigit() else None,
        "venue": fields.get("booktitle") or fields.get("journal") or fields.get("publisher") or "",
        "fields": {k: fields[k] for k in BIB_FIELDS if k in fields},
        "phantom_arxiv_id": entry["phantom_arxiv_id"],
        "cited_by": entry["cited_by"],
        # Survey bookkeeping inherited from the row this record replaces.
        "section": row.get("section", ""),
        "tier": row.get("tier", ""),
        "primary_area": row.get("primary_area", ""),
        "summary": row.get("summary", ""),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_workspace_arg(parser)
    args = parser.parse_args()

    workspace = workspace_from_args(args)
    p = paths(workspace)
    require(p["db"], "python -m bfs_related_work")
    require(p["metadata"], "python pipeline/refresh_metadata.py")

    listed: Dict[str, Dict[str, str]] = {}
    if p["paper_list"].exists():
        with open(p["paper_list"], newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                listed[normalize_arxiv_id(row["arxiv_id"].strip())] = row

    resolved = set(read_json(p["metadata"], {}))

    connection = sqlite3.connect(p["db"])
    phantoms = collect_phantoms(connection)
    connection.close()

    in_list = {k: v for k, v in phantoms.items() if not listed or k in listed}
    collisions = sorted(k for k in in_list if k in resolved)
    if collisions:
        print("NOTE: these ids look DOI-derived but also resolve on arXiv; keeping them:")
        for key in collisions:
            print(f"  {key}")

    records: List[Dict[str, Any]] = []
    for arxiv_id in sorted(in_list):
        if arxiv_id in resolved:
            continue  # a real arXiv paper always wins over a heuristic
        records.append(to_record(in_list[arxiv_id], listed.get(arxiv_id, {})))

    unresolved = sorted(i for i in listed if i not in resolved) if listed else []
    rescued = {r["phantom_arxiv_id"] for r in records}
    orphans = [i for i in unresolved if i not in rescued]

    write_json(p["external_refs"], records)
    write_json(p["phantom_ids"], {
        "drop_from_paper_list": sorted(rescued),
        "rescued_as_external": len(records),
        "unresolved_without_bibtex": orphans,
    })

    print(f"paper list rows:          {len(listed)}")
    print(f"unresolvable on arXiv:    {len(unresolved)}")
    print(f"rescued as external refs: {len(records)}")
    print(f"still unaccounted for:    {len(orphans)}"
          + (f"  {', '.join(orphans)}" if orphans else ""))
    print(f"\nwrote {p['external_refs']}")
    print(f"wrote {p['phantom_ids']}")
    for record in records:
        who = record["authors"][0].split(",")[0] if record["authors"] else "?"
        print(f"  [{record['entry_type']:14s}] {record['year']} {who:18s} {record['title'][:58]}")
    if orphans:
        print("\nOrphans have no recoverable BibTeX. Inspect them by hand before citing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
