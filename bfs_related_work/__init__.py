"""Breadth-first citation-graph crawler for building auditable related-work corpora.

Given a handful of seed papers, the crawler walks the citation graph over arXiv
LaTeX sources, scores each discovered paper for topical relevance, and records
every decision so the resulting corpus can be audited rather than trusted.

Typical use is through the command line::

    python -m bfs_related_work --workspace ./my_review --max-depth 3

See ``docs/workflow.md`` for the full pipeline.
"""

__version__ = "1.0.0"

__all__ = ["__version__"]
