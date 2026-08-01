# Workflow

Seven stages. Each reads files, writes files, and prints a report. Each can be
run alone, so a mistake at stage 5 costs one command, not a re-crawl.

Everything lives in one workspace directory:

```
review/
  configs/          your seeds.yaml, keywords.yaml, scope.yaml, ...
  data/             database, exports, verified metadata, stage reports
  papers/
    arxiv/<id>/     cached source, metadata.json, analysis.json, note.md
    external/<slug>/  non-arXiv references
  logs/
  paper_list.csv    the curated corpus
  paper_list.md     the same list, grouped by section, human-readable
  references.bib    generated bibliography
```

Set the workspace once:

```bash
export BFS_RELATED_WORK_WORKSPACE=./review
```

or pass `--workspace ./review` to every command.

---

## Stage 1: crawl

```bash
python -m bfs_related_work --max-depth 3
```

Pops a paper from the queue, fetches its arXiv source (falling back to
extracted PDF text), parses its bibliography and inline citation contexts,
resolves each reference to an arXiv id, scores it, and enqueues the ones above
`--min-relevance-score`. Repeats until the depth or paper budget is reached.

**Reads:** `configs/seeds.yaml`, `configs/keywords.yaml`,
`configs/resolver.yaml`, `configs/manual_resolutions.yaml`

**Writes:** `data/papers.db`, `data/papers.csv`, `data/edges.csv`,
`data/mentions.csv`, `data/skipped_refs.csv`, `data/resolution_attempts.csv`,
`data/survey_notes.md`, `data/graph_summary.md`, `papers/arxiv/<id>/...`

**Useful flags**

| Flag | Effect |
|---|---|
| `--max-depth N` | citation levels to expand. 3 is usually enough; 4 quadruples runtime |
| `--max-papers-total N` | stop after N papers. `0` runs until the queue empties |
| `--max-refs-per-paper N` | resolve only the top N ranked references per paper |
| `--min-relevance-score X` | expansion threshold. Raise it if the crawl drifts |
| `--workers N` | parallel reference resolution within each paper |
| `--rebuild` | delete database and exports, keep cached sources, start over |
| `--resume` / `--no-resume` | resume is the default; the queue persists |
| `--no-openalex` `--no-semantic-scholar` | arXiv only; faster and fewer dependencies |
| `--import-local-papers` | seed from a directory of local PDFs |
| `--dry-run-resolver "Some Title"` | resolve one citation and exit, for debugging |

**Calibrate before committing.** Run with `--max-papers-total 50 --max-depth 2`,
read `data/papers.csv`, and fix `keywords.yaml` until the ranking looks right.
Then `--rebuild` and run for real. Tuning the vocabulary is far cheaper than
curating a bad corpus by hand.

---

## Stage 2: curate

```bash
python pipeline/curate.py
python pipeline/curate.py --verdicts my_verdicts.csv    # after adjudication
```

Applies `scope.yaml` to every visited paper and records a reason for each
decision. Papers the rules cannot decide become `borderline` and are written
out for adjudication; supply verdicts back with `--verdicts` and re-run.

Verdict CSV format: `arxiv_id,verdict,section,reason` where `verdict` is
`include` or `exclude`.

**Writes:** `paper_list.csv`, `paper_list.md`, `data/candidates.csv`,
`data/borderline.csv`

Exits non-zero if a `protected_ids` paper did not survive, which is how a scope
tweak is prevented from silently deleting a load-bearing citation.

---

## Stage 3: refresh metadata

```bash
python pipeline/refresh_metadata.py
```

Re-fetches title, authors, year, abstract, DOI, `journal_ref`, and comment for
every id from the arXiv Atom API. Batched 50 ids per call with a 3-second
interval; falls back to one-at-a-time on any batch failure.

**Writes:** `data/arxiv_metadata.json`, `data/arxiv_metadata_missing.json`

Ids that do not resolve are reported, not dropped. They are usually a symptom
rather than a transient failure, which stage 4 addresses.

---

## Stage 4: rescue DOI phantoms

```bash
python pipeline/rescue_doi_phantoms.py
```

Finds ids that only a misparsed publisher DOI could have produced, and converts
them into proper non-arXiv references by reparsing the BibTeX the crawler
stored. See [pitfalls.md](pitfalls.md) for why this exists.

**Writes:** `data/external_refs.json`, `data/phantom_ids.json`

Anything still unresolved after this has no recoverable BibTeX and is listed in
`unresolved_without_bibtex`. Inspect those by hand before citing them.

---

## Stage 5: normalize

```bash
python pipeline/normalize_list.py --dry-run   # report only
python pipeline/normalize_list.py
```

Rewrites `paper_list.csv` with verified titles and years, and removes rows for
ids that never resolved (they live on in `external_refs.json`). Backs up the
original to `paper_list.raw.csv` on first run.

**Writes:** `paper_list.csv`, `paper_list.raw.csv`,
`data/normalization_report.json`

---

## Stage 6: build bibliography

```bash
python pipeline/build_bib.py
```

Emits `references.bib` from verified metadata only, grouped by section.
Citation keys are `firstauthor + year + firstcontentword`, disambiguated with a
letter suffix when they collide.

Venue precedence: `journal_ref` (authoritative) → DOI suffix
(publisher-supplied) → arXiv comment (free text, only when it claims
acceptance). Comment-derived venues get an inline `CITATION_CHECK_NEEDED`
marker.

**Writes:** `references.bib`, `data/citation_keys.json`,
`data/references_report.json`

---

## Stage 7: check claims

```bash
python pipeline/check_claims.py --tex paper/main.tex
python pipeline/check_claims.py --tex-dir paper/
```

Four hard invariants: every `\cite` key resolves, every paper-list id was
API-verified, protected papers are present, bibliography keys are unique.
Exits non-zero on any failure.

Also reports corpus coverage per section and counts evidence markers
(`\citecheck`, `\evidenceneeded`, `\missingcluster`) in the manuscript. Coverage
is reported, not enforced: a paper legitimately cites a subset of its corpus,
and the useful signal is the shape of the gap.

---

## Optional: audit features

```bash
python pipeline/audit_features.py --spec configs/features.yaml
python pipeline/audit_features.py --spec configs/features.yaml --context multi_round
```

For comparison tables. Searches each compared paper's cached source for the
features you specify and reports counts, then context. Use it before writing
"no prior work does X".

A count is evidence of mention, not of capability. Always read the context: a
paper describing someone else's multi-turn system is not itself multi-turn.

---

## Typical loop

The first pass is linear. After that, most work is a loop over stages 2, 5, 6,
and 7 as the scope sharpens:

```
adjust scope.yaml -> curate -> normalize -> build_bib -> check_claims
```

Re-crawling is only needed when seeds or keywords change.
