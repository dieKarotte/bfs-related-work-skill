# Contributing

Bug reports and pull requests are welcome. This is a research tool, so the most
valuable contributions are usually the least glamorous: a failure mode you hit
in a real review, with a concrete example.

## Getting started

```bash
git clone https://github.com/dieKarotte/bfs-related-work-skill
cd bfs-related-work-skill
python -m unittest discover -s tests -t .
```

No install step and no dependencies. If that command fails on a clean checkout,
that is itself a bug worth reporting.

## Ground rules

**The core stays standard library only.** `tqdm` and `PyYAML` are optional and
must degrade gracefully when missing. A literature tool that is painful to
install does not get used.

**No research area belongs in the code.** Every domain term comes from
`configs/keywords.yaml`. A hardcoded field-specific term in `bfs_related_work/`
is a bug, not a feature. This was violated in an early version and the
classifier had to be rewritten.

**Correctness over recall.** Wrong output is worse than missing output, because
a fabricated citation survives proofreading. When a heuristic is uncertain,
record the uncertainty rather than guessing: mark the row, write the reason,
let a human decide.

**Respect the services.** Defaults honour arXiv's requested 3-second interval.
Pull requests that raise throughput by lowering it will not be merged.

## Reporting a bug

Useful reports include the command, the workspace state (which stages had run),
and what you expected. For resolution bugs, the single most useful thing is the
raw citation text: `python -m bfs_related_work --dry-run-resolver "<title>"`
reproduces most of them in one line.

## Adding a failure mode

If you find a new way the pipeline can silently produce something wrong, that
belongs in `docs/pitfalls.md` with a reproducible example, not only in a code
comment. The pitfalls document is arguably the most valuable file here: each
entry cost someone real debugging time.

## Tests

Tests are offline and must stay that way, so CI never depends on arXiv being
up. If you fix a parsing or extraction bug, add a case to
`tests/test_offline.py` that fails before your change.

The areas where a silent bug is most expensive, and therefore most worth
testing: identifier extraction, config parsing, and relevance classification.

## Style

Match what is there. Comments explain why a decision was made, especially when
the obvious approach is wrong: those comments are the record of what already
went wrong once.
