from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from .bfs import BfsRunner
from .config import config_path, data_dir, ensure_workspace, resolve_workspace
from .database import Database
from .export import export_all
from .resolver import Resolver
from .utils import load_yamlish
from .validate import validate_outputs


def main() -> None:
    # --workspace is resolved before the rest of the parser so every other
    # default can hang off it.
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--workspace", default=None)
    known, _ = pre.parse_known_args()
    # Resolve only: --help must not create directories as a side effect.
    root = resolve_workspace(known.workspace)

    parser = argparse.ArgumentParser(
        description="Breadth-first citation-graph crawl over arXiv LaTeX sources.",
        parents=[pre],
    )
    parser.add_argument("--seeds", default=str(config_path(root, "seeds.yaml")))
    parser.add_argument("--keywords", default=str(config_path(root, "keywords.yaml")))
    parser.add_argument("--resolver", default=str(config_path(root, "resolver.yaml")))
    parser.add_argument("--manual-resolutions", default=str(config_path(root, "manual_resolutions.yaml")))
    parser.add_argument("--db", default=str(data_dir(root) / "papers.db"))
    parser.add_argument("--max-depth", type=int, default=3)
    parser.add_argument("--max-papers-total", type=int, default=500, help="Maximum papers to process in this run. Use 0 to run until the queue is empty.")
    parser.add_argument("--max-refs-per-paper", type=int, default=200, help="References to resolve per paper after ranking. Use 0 for all extracted citations.")
    parser.add_argument("--min-relevance-score", type=float, default=2.0)
    parser.add_argument("--resume", action="store_true", default=True)
    parser.add_argument("--no-resume", dest="resume", action="store_false")
    parser.add_argument("--export", action="store_true")
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--reset-queue", action="store_true")
    parser.add_argument("--rebuild", action="store_true", help="Delete generated DB/export state and rebuild from seeds. Cached paper source folders are kept.")
    parser.add_argument("--force-reanalyze")
    parser.add_argument("--dry-run-resolver", help="Resolve one title/citation and exit")
    parser.add_argument("--no-openalex", action="store_true")
    parser.add_argument("--no-semantic-scholar", action="store_true")
    parser.add_argument("--workers", type=int, default=4, help="Parallel workers for resolving references within each paper.")
    parser.add_argument("--export-every", type=int, default=10, help="Export CSV/Markdown checkpoint every N processed papers. Use 0 for final export only.")
    parser.add_argument("--network-timeout", type=float, default=12.0, help="Timeout in seconds for arXiv/title-search metadata requests.")
    parser.add_argument("--fetch-timeout", type=float, default=30.0, help="Timeout in seconds for arXiv source package fetches.")
    parser.add_argument("--arxiv-interval", type=float, default=None, help="Minimum interval between arXiv API requests per worker.")
    parser.add_argument(
        "--import-local-papers",
        action="store_true",
        help="Scan local PDF directories and append resolved papers as depth-0 seeds before BFS.",
    )
    parser.add_argument(
        "--import-local-papers-only",
        action="store_true",
        help="Only scan local PDFs, append resolved depth-0 seeds, write the import report, and exit.",
    )
    parser.add_argument(
        "--local-papers-dir",
        action="append",
        default=None,
        help="Directory of local PDFs to import as seeds. Repeatable. Defaults to <workspace>/papers.",
    )
    parser.add_argument(
        "--local-seed-min-confidence",
        type=float,
        default=0.80,
        help="Minimum title-resolution confidence for non-arXiv-named local PDFs.",
    )
    parser.add_argument(
        "--import-local-pdf-references",
        action="store_true",
        help="Also mine references/appendix bibliography from local PDFs and append resolved arXiv references as depth-0 seeds.",
    )
    parser.add_argument(
        "--local-pdf-max-refs",
        type=int,
        default=0,
        help="Maximum parsed references to resolve per local PDF when --import-local-pdf-references is used. Use 0 for all.",
    )
    parser.add_argument("--progress", action="store_true", default=True)
    parser.add_argument("--no-progress", dest="progress", action="store_false")
    args = parser.parse_args()

    ensure_workspace(str(root))

    if args.reset_queue:
        queue = data_dir(root) / "queue.jsonl"
        queue.unlink(missing_ok=True)

    if args.export:
        db = Database(Path(args.db))
        export_all(db, data_dir(root))
        db.close()
        return

    if args.validate:
        db = Database(Path(args.db))
        errors = validate_outputs(db)
        db.close()
        if errors:
            for error in errors:
                print(f"ERROR: {error}")
            raise SystemExit(1)
        print("Validation passed.")
        return

    if args.dry_run_resolver:
        config = load_yamlish(Path(args.resolver))
        if args.no_openalex:
            config["enable_openalex_fallback"] = False
        if args.no_semantic_scholar:
            config["enable_semantic_scholar_fallback"] = False
        config["network_timeout_seconds"] = args.network_timeout
        config["arxiv_timeout_seconds"] = args.network_timeout
        if args.arxiv_interval is not None:
            config["arxiv_request_interval_seconds"] = args.arxiv_interval
        manual = load_yamlish(Path(args.manual_resolutions)) if Path(args.manual_resolutions).exists() else {}
        resolver = Resolver(config, manual)
        result = resolver.resolve({"title": args.dry_run_resolver, "raw_citation": args.dry_run_resolver}, "dry-run")
        print(result)
        return

    runner = BfsRunner(
        seeds_path=Path(args.seeds),
        keywords_path=Path(args.keywords),
        resolver_path=Path(args.resolver),
        manual_resolutions_path=Path(args.manual_resolutions),
        db_path=Path(args.db),
        max_depth=args.max_depth,
        max_papers_total=args.max_papers_total,
        max_refs_per_paper=args.max_refs_per_paper,
        min_relevance_score=args.min_relevance_score,
        resume=args.resume,
        force_reanalyze=args.force_reanalyze,
        no_openalex=args.no_openalex,
        no_semantic_scholar=args.no_semantic_scholar,
        fresh_rebuild=args.rebuild,
        workers=args.workers,
        export_every=args.export_every,
        progress=args.progress,
        fetch_timeout=args.fetch_timeout,
        local_papers_dirs=[Path(path) for path in (args.local_papers_dir or [root / "papers"])],
        import_local_papers=args.import_local_papers,
        local_seed_min_confidence=args.local_seed_min_confidence,
        import_local_pdf_references=args.import_local_pdf_references,
        local_pdf_max_refs=args.local_pdf_max_refs,
        workspace=root,
    )
    runner.resolver_config["network_timeout_seconds"] = args.network_timeout
    runner.resolver_config["arxiv_timeout_seconds"] = args.network_timeout
    if args.arxiv_interval is not None:
        runner.resolver_config["arxiv_request_interval_seconds"] = args.arxiv_interval
    runner.resolver = Resolver(runner.resolver_config, runner.manual)
    try:
        if args.import_local_papers_only:
            runner.queue.initialize(runner.seeds, resume=runner.resume)
            runner.import_local_pdf_seeds()
            return
        runner.run()
    finally:
        runner.close()


if __name__ == "__main__":
    main()
