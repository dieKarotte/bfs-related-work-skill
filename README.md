<div align="center">

# bfs-related-work

**Stop writing related-work sections from memory.**

Crawl the citation graph instead, and get a corpus whose coverage a reviewer can audit.

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Zero dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)](requirements.txt)

[Quickstart](#quickstart) · [How it works](#how-it-works) · [Docs](docs/) · [Pitfalls](docs/pitfalls.md)

</div>

---

## The problem

A related-work section assembled from memory has an unknowable coverage gap.
Neither you nor your reviewer can tell whether a missing paper was judged
irrelevant or simply never seen. Worse, the usual fixes make it look solved
without solving it: a keyword search returns what matches your existing
vocabulary, and an LLM returns papers that may not exist.

This tool takes a different position. **Start from seed papers, walk the
citation graph, and write down every decision.** Coverage stops being a claim
and becomes a file you can hand to a reviewer.

## What you get

```
review/
├── data/papers.db          the citation graph
├── papers/arxiv/<id>/      cached LaTeX source of every paper it read
├── paper_list.csv          the corpus, with a reason on every row
├── paper_list.md           the same, grouped into sections, readable
└── references.bib          built only from API-verified metadata
```

Every arXiv id in that bibliography was confirmed to exist. Every excluded
paper has a written reason. No entry was produced from recall.

## Quickstart

No install, no dependencies.

```bash
git clone https://github.com/dieKarotte/bfs-related-work-skill
cd bfs-related-work-skill

export BFS_RELATED_WORK_WORKSPACE=./review
mkdir -p review/configs
cp configs/{seeds,keywords,scope}.example.yaml review/configs/
cd review/configs && for f in *.example.yaml; do mv "$f" "${f/.example/}"; done && cd -

# edit review/configs/seeds.yaml + keywords.yaml for your area, then:
python -m bfs_related_work --max-depth 2 --max-papers-total 30
```

The shipped examples describe parameter-efficient fine-tuning, so the pipeline
runs end to end before you have written anything. Here is that run, verbatim:

```console
$ python -m bfs_related_work --max-depth 2 --max-papers-total 30
[paper] done 2106.09685 category=core       expand=True  outbound=25 queue=57
[paper] done 1902.00751 category=core       expand=True  outbound=25 queue=79
[paper] done 1810.04805 category=uncertain  expand=False outbound=25 queue=96
...
Finished run checkpoint: processed=30 queue=142

$ python pipeline/curate.py
visited papers: 30
  include      7
  borderline  21
  exclude      2

$ python pipeline/refresh_metadata.py && python pipeline/normalize_list.py
titles corrected: 1
  from: ": Efficient Finetuning of Quantized LLMs"
  to:   "QLoRA: Efficient Finetuning of Quantized LLMs"
```

That last correction is the whole point of the verification stage. A LaTeX
macro ate the paper's own name, and the crawl had no way to know. The arXiv API
did.

## How it works

Seven stages. Each writes files and a report; each re-runs alone, so a mistake
at stage 5 costs one command, not a re-crawl.

```
seeds.yaml ──► 1 crawl ──► 2 curate ──► 3 verify ──► 4 rescue ──► 5 normalize ──► 6 bib ──► 7 check
              citation    scope        arXiv API    DOI          apply           .bib     against
              graph       rules        metadata     phantoms     verified                 manuscript
```

| Stage | Command | What it does |
|---|---|---|
| 1 | `python -m bfs_related_work` | BFS over arXiv LaTeX sources; resolves and scores every citation |
| 2 | `pipeline/curate.py` | applies scope rules, records a reason per paper, flags undecidable ones |
| 3 | `pipeline/refresh_metadata.py` | re-fetches title/authors/year from the arXiv API |
| 4 | `pipeline/rescue_doi_phantoms.py` | recovers papers whose "arXiv id" was a misparsed DOI |
| 5 | `pipeline/normalize_list.py` | rewrites the list with verified values |
| 6 | `pipeline/build_bib.py` | emits `references.bib` from verified metadata only |
| 7 | `pipeline/check_claims.py` | gate: every `\cite` resolves, every id verified, coverage reported |

Full detail in [`docs/workflow.md`](docs/workflow.md).

## Why not just...

| Approach | What it misses |
|---|---|
| **Keyword search** | returns what matches the vocabulary you already have, which is exactly the blind spot you are trying to find |
| **Ask an LLM** | plausible titles, plausible ids, no guarantee the paper exists |
| **Semantic Scholar / Connected Papers** | good discovery, but no scope rules, no audit trail, and no bibliography you can defend line by line |
| **Reading by hand** | correct, and does not scale past a hundred papers |

This tool is the boring option: slower than a search box, and the result is
something you can put in a paper.

## Design decisions worth knowing

**Conservative resolution.** Citations resolve strongest-evidence-first: direct
arXiv id → conservative title search → optional DOI/OpenAlex/Semantic Scholar →
manual overrides. Ambiguous title matches are recorded but never expanded,
because one wrong match pollutes every level beneath it.

**Publisher DOIs look exactly like arXiv ids.** The tail of
`10.1109/CVPR.2009.5206848` parses as `2009.52068` — well-formed, and belonging
to no paper. Unhandled, every citation to a non-arXiv paper becomes a
*fabricated* arXiv reference with a plausible id and a correct title. Non-arXiv
DOIs are masked before extraction, and stage 4 recovers any that slipped
through by reparsing their stored BibTeX into proper published references
rather than dropping them.

**Inferred venues are marked, not hidden.** A venue mined from a free-text
arXiv comment gets an inline `CITATION_CHECK_NEEDED` marker in the `.bib`.
"Submitted to ICASSP 2026" is never read as an acceptance.

**Nothing about a research area is hardcoded.** Every term the classifier
matches comes from your `keywords.yaml`. Hyphenation is handled, so
`Prefix-Tuning`, `prefix tuning`, and `prefixtuning` are one term.

More, with reproductions, in [`docs/pitfalls.md`](docs/pitfalls.md) — arguably
the most useful file here, since each entry cost someone real debugging time.

## Install as a skill

`SKILL.md` makes the pipeline available in natural language, so you can ask for
a survey instead of remembering seven commands. Install it under the skill's
own name — the repository carries a `-skill` suffix, the skill itself does not:

```bash
git clone https://github.com/dieKarotte/bfs-related-work-skill \
          ~/.claude/skills/bfs-related-work
```

Use `.claude/skills/bfs-related-work` instead to scope it to one project. Then:
*"survey the work on speculative decoding"*, or *"check my related-work
coverage against the corpus"*.

This is optional. Everything above works as a plain CLI.

## Configuration

Two files matter; the rest have working defaults.

**`seeds.yaml`** — 5 to 30 papers spanning the area's *distinct threads*, not
its most-cited ones. Include at least one recent paper: citation graphs point
backward, so your newest seed sets the frontier the crawl can reach.

**`keywords.yaml`** — `strong` / `medium` / `negative` term lists. The
`negative` list is the one people skip and then regret; without it a crawl on
almost any ML topic drifts into generic architecture work within two levels,
because those papers are cited by everything.

Calibrate before committing to a long run: crawl 50 papers, read
`data/papers.csv`, fix the vocabulary, then `--rebuild`. Tuning keywords is far
cheaper than curating a bad corpus by hand.

Every field is documented in [`docs/configuration.md`](docs/configuration.md).

## Limitations

Stated plainly, because a coverage tool that hides its own gaps is worse than
none.

- **arXiv-centric.** Work published only in journals, in venues without a
  preprint culture, or before that culture took hold is under-sampled.
- **Inherits the field's biases.** Highly cited work is reached from many
  directions; isolated contributions may be missed entirely.
- **Makes coverage auditable, not complete.** Worth saying in any paper that
  uses it.
- **Needs LaTeX sources.** Papers without a source package fall back to
  extracted PDF text, which parses citations less reliably.
- **Local PDF seeding (`--import-local-papers`) is lightly tested.** Treat it
  as experimental.

## Etiquette

The crawler talks to the arXiv API, and optionally OpenAlex and Semantic
Scholar. Defaults honour arXiv's requested 3-second interval. Please keep it
that way, and set a contact address in `BFS_RELATED_WORK_USER_AGENT` before any
large run.

## Contributing

Issues and pull requests welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md).
The most valuable contribution is usually a failure mode you hit in a real
review, with a reproducible example.

```bash
python -m unittest discover -s tests -t .   # 26 offline tests, no network
```

## License

MIT. See [LICENSE](LICENSE).
