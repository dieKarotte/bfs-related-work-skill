#!/usr/bin/env python3
"""Stage 7 - consistency gate between manuscript, bibliography, and corpus.

Runs before you send a draft anywhere. Four hard invariants:

1. every ``\\cite`` key in every .tex resolves to an entry in the bibliography
2. every id in the paper list was verified against the arXiv API
3. protected ids from the scope rules are present in the bibliography
4. bibliography keys are unique

Corpus coverage is reported but not enforced: a paper legitimately cites a
subset of its corpus, and the useful signal is the shape of the gap, not a
threshold. If a section shows 9 cited out of 62, that is worth knowing before a
reviewer computes it for you.

Usage:
    python pipeline/check_claims.py --tex paper/main.tex
    python pipeline/check_claims.py --tex-dir paper/
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, List, Set

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.utils import load_yamlish, normalize_arxiv_id  # noqa: E402
from _common import add_workspace_arg, paths, read_json, require, workspace_from_args  # noqa: E402

CITE_RE = re.compile(r"\\(?:cite|citet|citep|citealp|citeauthor|citeyear|autocite|parencite|textcite)"
                     r"\*?(?:\[[^\]]*\]){0,2}\{([^{}]+)\}")
BIBKEY_RE = re.compile(r"^@[A-Za-z]+\s*\{\s*([^,\s]+)\s*,", re.MULTILINE)
MARKER_RE = re.compile(r"\\(citecheck|evidenceneeded|missingcluster)\b")


def cited_keys(tex_files: List[Path]) -> Dict[Path, Set[str]]:
    found: Dict[Path, Set[str]] = {}
    for path in tex_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        keys = {k.strip() for group in CITE_RE.findall(text)
                for k in group.split(",") if k.strip()}
        if keys:
            found[path] = keys
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_workspace_arg(parser)
    parser.add_argument("--tex", action="append", default=None, help="a .tex file; repeatable")
    parser.add_argument("--tex-dir", default=None, help="directory of .tex files")
    parser.add_argument("--bib", default=None, help="bibliography; defaults to the generated one")
    parser.add_argument("--scope", default=None, help="scope YAML, for protected_ids")
    args = parser.parse_args()

    workspace = workspace_from_args(args)
    p = paths(workspace)
    bib_path = Path(args.bib) if args.bib else p["bib"]
    require(bib_path, "python pipeline/build_bib.py")

    tex_files: List[Path] = []
    if args.tex:
        tex_files += [Path(t) for t in args.tex]
    if args.tex_dir:
        tex_files += sorted(Path(args.tex_dir).glob("*.tex"))
    if not tex_files:
        tex_files = sorted(workspace.glob("*.tex"))

    bib_text = bib_path.read_text(encoding="utf-8")
    bib_keys_list = BIBKEY_RE.findall(bib_text)
    bib_keys = set(bib_keys_list)
    id_to_key: Dict[str, str] = read_json(p["citation_keys"], {})
    metadata = read_json(p["metadata"], {})

    rows: List[Dict[str, str]] = []
    if p["paper_list"].exists():
        with open(p["paper_list"], newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))

    protected: List[str] = []
    scope_path = Path(args.scope) if args.scope else workspace / "configs" / "scope.yaml"
    if scope_path.exists():
        protected = [str(i) for i in (load_yamlish(scope_path).get("protected_ids") or [])]

    failures: List[str] = []
    print(f"bibliography: {len(bib_keys)} entries in {bib_path.name}")
    print(f"manuscripts:  {len(tex_files)} .tex file(s)\n")

    print("[1] citation keys resolve against the bibliography")
    per_file = cited_keys(tex_files)
    all_cited: Set[str] = set()
    if not per_file:
        print("    no .tex files with citations found (skipping)")
    for path, keys in sorted(per_file.items(), key=lambda kv: str(kv[0])):
        missing = sorted(k for k in keys if k not in bib_keys)
        all_cited |= keys
        print(f"    {path.name:44s} {len(keys):4d} keys  "
              f"{'OK' if not missing else f'{len(missing)} UNRESOLVED'}")
        for key in missing[:12]:
            print(f"        missing: {key}")
        if len(missing) > 12:
            print(f"        ... {len(missing) - 12} more")
        if missing:
            failures.append(f"{path.name}: {len(missing)} unresolved citation keys")

    print("\n[2] every paper-list id verified against the arXiv API")
    unverified = [r["arxiv_id"] for r in rows
                  if normalize_arxiv_id(r["arxiv_id"]) not in metadata]
    print(f"    {len(rows) - len(unverified)}/{len(rows)} verified")
    for arxiv_id in unverified[:10]:
        print(f"        UNVERIFIED: {arxiv_id}")
    if unverified:
        failures.append(f"{len(unverified)} unverified ids in paper_list.csv")

    print("\n[3] protected papers present in the bibliography")
    if protected:
        missing_protected = [i for i in protected if i not in id_to_key]
        print(f"    {len(protected) - len(missing_protected)}/{len(protected)} present")
        for arxiv_id in missing_protected:
            print(f"        MISSING: {arxiv_id}")
        if missing_protected:
            failures.append(f"{len(missing_protected)} protected papers missing")
    else:
        print("    none configured (set protected_ids in scope.yaml)")

    print("\n[4] bibliography keys are unique")
    duplicates = [k for k, n in Counter(bib_keys_list).items() if n > 1]
    print(f"    {len(bib_keys_list)} entries, {len(duplicates)} duplicate key(s)")
    for key in duplicates:
        print(f"        DUPLICATE: {key}")
    if duplicates:
        failures.append(f"{len(duplicates)} duplicate bibliography keys")

    print("\n[5] corpus coverage and evidence markers (reported, not enforced)")
    key_to_id = {v: k for k, v in id_to_key.items()}
    cited_ids = {key_to_id[k] for k in all_cited if k in key_to_id}
    by_section = Counter(r.get("section", "") for r in rows)
    cited_by_section = Counter(r.get("section", "") for r in rows if r["arxiv_id"] in cited_ids)
    if rows:
        print(f"    corpus papers cited: {len(cited_ids)}/{len(rows)} "
              f"({100 * len(cited_ids) / len(rows):.0f}%)")
        for section in sorted(by_section):
            print(f"      {section:28s} {cited_by_section[section]:4d}/{by_section[section]:4d}")

    markers: Counter = Counter()
    for path in tex_files:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            # Macro definitions are not claims; only uses count.
            if line.lstrip().startswith(("\\newcommand", "\\renewcommand", "%")):
                continue
            for marker in MARKER_RE.findall(line):
                markers[marker] += 1
    print("    evidence markers: " +
          (", ".join(f"{k}={v}" for k, v in sorted(markers.items())) if markers else "none"))
    # Count real markers only. The file header explains the convention and
    # would otherwise inflate the count by one.
    inferred = len([line for line in bib_text.splitlines()
                    if line.startswith("% CITATION_CHECK_NEEDED:")])
    print(f"    bibliography entries with an inferred venue: {inferred}")

    print("\n" + "=" * 60)
    if failures:
        print(f"FAILED ({len(failures)} issue(s)):")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("PASSED: manuscript, bibliography, and corpus are consistent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
