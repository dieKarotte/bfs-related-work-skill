#!/usr/bin/env python3
"""Stage 3 - replace crawled metadata with authoritative arXiv metadata.

The crawler harvests titles, authors, and years from LaTeX sources, which is
good enough for relevance scoring and far too noisy for a bibliography. Titles
carry macro residue (``\\\\``, stray ``%`` comments, ``~figures/logo.png``
prefixes) and superseded v1 names; author lists collapse into one string or
vanish; years drift. The arXiv Atom API is ground truth for all three, so this
pulls it once and caches the result.

Two details of the API matter and are easy to get wrong:

* results come back in arbitrary order, so entries must be matched by parsing
  the id out of each entry rather than by position;
* ids carry a version suffix (``2509.17247v3``) that must be normalized away.

Unresolved ids are reported separately rather than dropped, because an id that
does not resolve is usually a symptom (see ``rescue_doi_phantoms.py``), not a
transient failure.

Usage:
    python pipeline/refresh_metadata.py
    python pipeline/refresh_metadata.py --batch-size 25 --sleep 5
"""

from __future__ import annotations

import argparse
import csv
import ssl
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.config import USER_AGENT  # noqa: E402
from bfs_related_work.utils import normalize_arxiv_id  # noqa: E402
from _common import add_workspace_arg, paths, require, workspace_from_args, write_json  # noqa: E402

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"
API = "http://export.arxiv.org/api/query"


def fetch(params: Dict[str, str], timeout: float = 30.0) -> List[ET.Element]:
    """GET the Atom API, retrying once without SSL verification."""
    url = API + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except Exception:
        context = ssl._create_unverified_context()
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            body = response.read()
    root = ET.fromstring(body)
    if root.tag != f"{ATOM}feed":
        raise RuntimeError("arXiv returned a non-Atom response")
    return root.findall(f"{ATOM}entry")


def entry_to_dict(entry: ET.Element) -> Optional[Dict]:
    def text(name: str) -> str:
        node = entry.find(f"{ATOM}{name}")
        return " ".join((node.text or "").split()) if node is not None else ""

    raw_id = text("id")
    # arXiv signals a bad id_list by returning one entry pointing at its error doc.
    if "api/errors" in raw_id:
        return None
    arxiv_id = normalize_arxiv_id(raw_id)
    if not arxiv_id:
        return None

    authors = []
    for author in entry.findall(f"{ATOM}author"):
        name = author.find(f"{ATOM}name")
        if name is not None and name.text:
            authors.append(" ".join(name.text.split()))

    published, updated = text("published"), text("updated")
    primary = entry.find(f"{ARXIV_NS}primary_category")
    doi_node = entry.find(f"{ARXIV_NS}doi")
    comment_node = entry.find(f"{ARXIV_NS}comment")
    journal_node = entry.find(f"{ARXIV_NS}journal_ref")

    return {
        "arxiv_id": arxiv_id,
        "version": raw_id.rsplit("/", 1)[-1],
        "title": text("title"),
        "abstract": text("summary"),
        "authors": authors,
        "year": int(published[:4]) if published[:4].isdigit() else None,
        "published": published[:10],
        "updated": updated[:10],
        "categories": [c.get("term", "") for c in entry.findall(f"{ATOM}category") if c.get("term")],
        "primary_category": primary.get("term", "") if primary is not None else "",
        "doi": (doi_node.text or "").strip() if doi_node is not None else "",
        "journal_ref": " ".join((journal_node.text or "").split()) if journal_node is not None else "",
        "comment": " ".join((comment_node.text or "").split()) if comment_node is not None else "",
    }


def load_ids(paper_list: Path) -> List[str]:
    ids: List[str] = []
    seen = set()
    with open(paper_list, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            arxiv_id = normalize_arxiv_id(row["arxiv_id"].strip())
            if arxiv_id and arxiv_id not in seen:
                seen.add(arxiv_id)
                ids.append(arxiv_id)
    return ids


def harvest(ids: List[str], batch_size: int, sleep: float) -> Dict[str, Dict]:
    """Batch by id_list; on any batch failure fall back to one id at a time."""
    out: Dict[str, Dict] = {}
    batches = [ids[i : i + batch_size] for i in range(0, len(ids), batch_size)]
    for number, batch in enumerate(batches, 1):
        params = {"id_list": ",".join(batch), "max_results": str(len(batch))}
        try:
            records = [r for r in (entry_to_dict(e) for e in fetch(params)) if r]
        except Exception as exc:
            print(f"  batch {number}/{len(batches)} failed ({exc}); retrying per id", flush=True)
            records = []
            for arxiv_id in batch:
                time.sleep(sleep)
                try:
                    single = fetch({"id_list": arxiv_id, "max_results": "1"})
                    record = entry_to_dict(single[0]) if single else None
                    if record:
                        records.append(record)
                except Exception as inner:
                    print(f"    {arxiv_id}: {inner}", flush=True)
        for record in records:
            out[record["arxiv_id"]] = record
        print(f"  batch {number}/{len(batches)}: {len({r['arxiv_id'] for r in records})}/{len(batch)} "
              f"resolved ({len(out)}/{len(ids)} total)", flush=True)
        if number < len(batches):
            time.sleep(sleep)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_workspace_arg(parser)
    parser.add_argument("--batch-size", type=int, default=50,
                        help="ids per API call; 50 is well within arXiv's limits")
    parser.add_argument("--sleep", type=float, default=3.0,
                        help="seconds between API calls (arXiv asks for >=3)")
    parser.add_argument("--input", default=None,
                        help="CSV with an arxiv_id column. Defaults to the crawl's paper list.")
    args = parser.parse_args()

    workspace = workspace_from_args(args)
    p = paths(workspace)
    source = Path(args.input) if args.input else p["paper_list"]
    if not source.exists():
        source = p["candidates"]
    require(source, "python -m bfs_related_work  (then pipeline/curate.py)")

    ids = load_ids(source)
    print(f"{source.name}: {len(ids)} unique arXiv ids")

    metadata = harvest(ids, args.batch_size, args.sleep)
    missing = [i for i in ids if i not in metadata]

    write_json(p["metadata"], dict(sorted(metadata.items())))
    write_json(p["metadata_missing"], {"missing_ids": missing, "count": len(missing)})

    print(f"\nresolved {len(metadata)}/{len(ids)}; missing {len(missing)}")
    if missing:
        print("missing ids:", ", ".join(missing))
        print("\nIds that never resolve are usually misparsed publisher DOIs.")
        print("Run: python pipeline/rescue_doi_phantoms.py")
    print(f"wrote {p['metadata']}")
    print(f"wrote {p['metadata_missing']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
