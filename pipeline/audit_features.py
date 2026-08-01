#!/usr/bin/env python3
"""Optional stage - evidence pass for comparison tables.

A comparison table makes negative claims about other people's work ("no prior
benchmark does X"). Those need evidence, not recall. This searches each compared
paper's own cached source for the features you name in a YAML spec and reports
hit counts with context, so every cell in the table can be traced to a source.

Counts are a starting point, not a verdict. A hit inside a related-work sentence
does not mean the paper has the feature; a paper describing someone else's
multi-turn model is not itself multi-turn. Read the context before filling a
cell, and never mark a paper as lacking a capability without checking.

Spec format (see configs/features.example.yaml)::

    papers:
      - id: 2402.01591
        name: BAT
    features:
      - name: multi_round
        pattern: "(?i)\\b(multi-?turn|multi-?round|follow-?up question)"

Usage:
    python pipeline/audit_features.py --spec configs/features.yaml
    python pipeline/audit_features.py --spec configs/features.yaml --context multi_round
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.utils import load_yamlish  # noqa: E402
from _common import add_workspace_arg, paths, workspace_from_args  # noqa: E402


def source_text(papers_dir: Path, arxiv_id: str) -> str:
    directory = papers_dir / "arxiv" / arxiv_id
    if not directory.exists():
        return ""
    chunks: List[str] = []
    for pattern in ("*.tex", "*.txt", "*.md"):
        for path in directory.rglob(pattern):
            try:
                chunks.append(path.read_text(errors="replace"))
            except OSError:
                pass
    return "\n".join(chunks)


def load_spec(path: Path) -> Tuple[List[Tuple[str, str]], Dict[str, str]]:
    spec = load_yamlish(path)
    papers = [(str(e["id"]), e.get("name", str(e["id"])))
              for e in (spec.get("papers") or []) if isinstance(e, dict) and "id" in e]
    features = {e["name"]: e["pattern"] for e in (spec.get("features") or [])
                if isinstance(e, dict) and "name" in e and "pattern" in e}
    return papers, features


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_workspace_arg(parser)
    parser.add_argument("--spec", required=True, help="YAML listing papers and feature patterns")
    parser.add_argument("--context", default=None, help="print surrounding text for this feature")
    parser.add_argument("--width", type=int, default=150, help="context characters each side")
    args = parser.parse_args()

    workspace = workspace_from_args(args)
    p = paths(workspace)
    papers, features = load_spec(Path(args.spec))
    if not papers or not features:
        raise SystemExit("spec must define both 'papers' and 'features'")

    texts = {arxiv_id: source_text(p["papers"], arxiv_id) for arxiv_id, _ in papers}
    missing = [i for i, t in texts.items() if not t.strip()]

    if args.context:
        if args.context not in features:
            raise SystemExit(f"unknown feature {args.context!r}; known: {', '.join(features)}")
        pattern = features[args.context]
        print(f"=== context for '{args.context}' ===\n")
        for arxiv_id, name in papers:
            text = texts[arxiv_id]
            hits = list(re.finditer(pattern, text))
            if not hits:
                continue
            print(f"--- {name} ({arxiv_id}): {len(hits)} hit(s)")
            seen = set()
            for match in hits:
                start = max(0, match.start() - args.width)
                end = min(len(text), match.end() + args.width)
                snippet = " ".join(text[start:end].split())
                if snippet[:60] in seen:
                    continue
                seen.add(snippet[:60])
                print(f"    ...{snippet}...")
            print()
        return 0

    header = f"{'paper':24s} " + " ".join(f"{k[:12]:>13s}" for k in features)
    print(header)
    print("-" * len(header))
    for arxiv_id, name in papers:
        text = texts[arxiv_id]
        if not text.strip():
            print(f"{name:24s} <no cached source>")
            continue
        counts = " ".join(f"{len(re.findall(pattern, text)):>13d}" for pattern in features.values())
        print(f"{name:24s} {counts}")

    print(f"\nsources read: {len(papers) - len(missing)}/{len(papers)}")
    if missing:
        print(f"no cached source for: {', '.join(missing)}")
        print("  the crawl only caches papers it visited; add them as seeds and re-run")
    print("\nA count is evidence of mention, not of capability. Re-run with "
          "--context <feature> and read the hits before filling a table cell.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
