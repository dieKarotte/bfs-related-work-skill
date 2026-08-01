---
name: bfs-related-work
description: Build an auditable related-work corpus for a research area by breadth-first crawling the citation graph over arXiv LaTeX sources, then curating, verifying, and turning it into a bibliography and survey draft. Use when the user asks to survey a field, find all related work, build a related-work section, check citation coverage, or assemble a literature corpus from seed papers.
---

# BFS Related Work

Turn a handful of seed papers into a defensible map of a research area.

The premise: a related-work section assembled from memory has an unknowable
coverage gap. A reader cannot tell whether a missing paper was judged
irrelevant or never seen. This skill replaces recall with a crawl whose every
decision is recorded, so coverage becomes something you can audit and hand to a
reviewer.

## When to use this

Use it when the user wants to know what exists in an area: writing a survey or
related-work section, positioning a new method, checking whether a contribution
is novel, or auditing an existing draft's citations.

Do not use it to fetch one known paper, or when the user already has a
reference list and only wants it formatted.

## The shape of the work

Seven stages. Each writes files and a report; each can be re-run alone. Run
them in order the first time, then loop over the middle stages as the scope
sharpens.

```
1  crawl            python -m bfs_related_work --workspace ./review
2  curate           python pipeline/curate.py
3  refresh metadata python pipeline/refresh_metadata.py
4  rescue phantoms  python pipeline/rescue_doi_phantoms.py
5  normalize list   python pipeline/normalize_list.py
6  build bib        python pipeline/build_bib.py
7  check claims     python pipeline/check_claims.py --tex paper/main.tex
```

Everything lands in one workspace directory, so several reviews coexist. Set it
per command with `--workspace`, or once with
`export BFS_RELATED_WORK_WORKSPACE=./review`.

## Running it

### Stage 1: crawl

Before crawling, write two configs. They matter more than any flag.

- **`seeds.yaml`** — 5 to 30 papers spanning the area's distinct threads, not
  its most-cited ones. Include at least one recent paper: citation graphs point
  backward, so the newest seed sets the frontier. Include the user's own new
  work if it exists; its reference list is the most precise statement of what
  they consider related.
- **`keywords.yaml`** — `strong` / `medium` / `negative` term lists. The
  `negative` list is the one people skip and regret; without it a crawl on
  almost any ML topic drifts into generic architecture work within two levels,
  because those papers are cited by everything.

Then calibrate before committing to a long run:

```bash
python -m bfs_related_work --workspace ./review \
  --max-papers-total 50 --max-depth 2 --no-progress
```

Read `review/data/papers.csv`. If the top of the ranking looks wrong, fix
`keywords.yaml` and re-run with `--rebuild`; do not fix it downstream. When the
ranking looks right, raise `--max-depth` to 3 or 4 and drop
`--max-papers-total`. Depth 3 is usually enough; depth 4 roughly quadruples
runtime for a long tail.

The crawl is resumable and caches every paper's source, so interrupting it is
safe and re-running is cheap.

### Stages 2-6: curate and verify

`curate.py` applies `scope.yaml` and writes `paper_list.csv` with a reason on
every row, plus `borderline.csv` for cases the rules cannot decide. Adjudicate
those by hand or with an LLM pass, then re-run with `--verdicts`.

The next three stages exist because crawled metadata is not citable. Titles
carry LaTeX macro residue and superseded v1 names; author lists collapse;
years drift. `refresh_metadata.py` re-fetches everything from the arXiv API,
`rescue_doi_phantoms.py` handles the failure mode described below, and
`normalize_list.py` applies the verified values.

`build_bib.py` then emits `references.bib` from verified metadata only.

### Stage 7: check

`check_claims.py` enforces four invariants: every `\cite` key resolves, every
id was API-verified, protected papers survive, and bibliography keys are
unique. It also reports corpus coverage per section, which is the number a
reviewer can compute themselves.

## Two failure modes worth knowing

**Publisher DOIs look exactly like arXiv ids.** The tail of
`10.1109/CVPR.2009.5206848` parses as the well-formed id `2009.52068`, which
belongs to no paper. Left alone, every citation to a non-arXiv paper becomes a
fabricated arXiv reference. The crawler masks non-arXiv DOIs before extracting
ids, and stage 4 recovers any that slipped through by reparsing the stored
BibTeX into proper published references. Never delete an id that fails to
resolve without checking this first: those are real, correctly cited papers.

**Crawled metadata is not citable.** Titles scraped from LaTeX come out as
`~figures/logo.png MMAU: ...` or `Titlelabel1`. Always run stage 3 before
building a bibliography, and treat the arXiv API as ground truth over anything
the crawler inferred.

## Guidance when driving this for a user

Report coverage honestly. If the corpus has 400 papers and the draft cites 74,
say so; that gap is exactly what a reviewer will notice, and it is fixable
before submission rather than after.

Keep negative claims evidence-backed. When a draft says "no prior work does X",
use `audit_features.py` to search each compared paper's cached source and read
the hits in context. A paper that mentions multi-turn dialogue while describing
someone else's system is not itself multi-turn. Mark a cell `unclear` when the
source is silent rather than `no`.

Prefer fixing the configs over patching outputs. A wrong `keywords.yaml`
produces a wrong corpus, and every downstream correction is a workaround.

## Reference

- `docs/workflow.md` — what each stage reads and writes
- `docs/pitfalls.md` — failure modes and how each is handled
- `docs/configuration.md` — every config file, field by field
- `configs/*.example.yaml` — working examples to copy
