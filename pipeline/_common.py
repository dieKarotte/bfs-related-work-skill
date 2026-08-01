"""Shared helpers for the post-crawl pipeline stages.

Each stage is a standalone script so it can be run, inspected, and re-run
independently. They agree on three things only: where the workspace is, where
the crawl's outputs live inside it, and that every stage writes a report next
to its output so its decisions can be audited later.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

# Make the sibling package importable when these scripts are run directly
# (python pipeline/foo.py) rather than installed.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.config import data_dir, ensure_workspace  # noqa: E402


def add_workspace_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workspace",
        default=None,
        help="Crawl workspace. Defaults to $BFS_RELATED_WORK_WORKSPACE or ./bfs_workspace.",
    )


def workspace_from_args(args: argparse.Namespace) -> Path:
    return ensure_workspace(getattr(args, "workspace", None))


def paths(workspace: Path) -> Dict[str, Path]:
    """Canonical locations every stage reads from or writes to."""
    data = data_dir(workspace)
    return {
        "workspace": workspace,
        "data": data,
        "papers": workspace / "papers",
        "db": data / "papers.db",
        "metadata": data / "arxiv_metadata.json",
        "metadata_missing": data / "arxiv_metadata_missing.json",
        "external_refs": data / "external_refs.json",
        "phantom_ids": data / "phantom_ids.json",
        "candidates": data / "candidates.csv",
        "paper_list": workspace / "paper_list.csv",
        "paper_list_raw": workspace / "paper_list.raw.csv",
        "paper_list_md": workspace / "paper_list.md",
        "bib": workspace / "references.bib",
        "citation_keys": data / "citation_keys.json",
    }


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False),
        encoding="utf-8",
    )


def require(path: Path, produced_by: str) -> Path:
    """Fail with an actionable message instead of a stack trace."""
    if not path.exists():
        raise SystemExit(
            f"missing input: {path}\n"
            f"  run this first: {produced_by}"
        )
    return path


def print_table(rows: Iterable[Iterable[Any]], headers: List[str]) -> None:
    rows = [[str(c) for c in r] for r in rows]
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) if rows else len(headers[i])
              for i in range(len(headers))]
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print(line)
    print("-" * len(line))
    for r in rows:
        print("  ".join(r[i].ljust(widths[i]) for i in range(len(headers))))
