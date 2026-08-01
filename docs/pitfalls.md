# Pitfalls

Failure modes this tool hit in practice, why each is dangerous, and how it is
handled. Most were found only because something downstream refused to compile
or a verification pass disagreed with the crawl.

---

## Publisher DOIs parse as arXiv ids

**The failure.** A modern arXiv id is `YYMM.NNNNN`. So is the tail of an IEEE
DOI. `10.1109/CVPR.2009.5206848` contains `2009.5206848`, which a naive
extractor reads as the well-formed id `2009.52068`. That id belongs to no
paper.

The result is worse than a missing citation. Every citation to a non-arXiv
paper becomes a *fabricated* arXiv reference: plausible id, plausible year,
correct title carried over from the BibTeX, and no paper behind it. Nothing in
the crawl notices, because the id is syntactically valid.

The transformation is deterministic, so you can reproduce it for any
IEEE-style DOI:

| DOI | Phantom id |
|---|---|
| `10.1109/CVPR.2009.5206848` | `2009.52068` |
| `10.1109/ICRA.2011.5980382` | `2011.59803` |
| `10.1109/TKDE.2012.2251234` | `2012.22512` |

**It only bites for a specific decade, which is why it is easy to miss.** An
arXiv id is `YYMM`, so the month field must be `01`-`12`. A DOI year of `2009`
reads as year 20, month 09 and matches; `2016` would need month 16 and does
not. The collision therefore fires only for DOIs dated **2001 through 2012** —
old, foundational, heavily cited work. A crawl of a young subfield may show no
symptoms at all until it reaches back far enough, and then a batch of phantoms
appears at once.

```console
$ 10.1109/CVPR.2009.4567890  ->  2009.45678   # matches, phantom
$ 10.1109/CVPR.2013.4567890  ->  (no match)   # month 13 is impossible
```

**The handling.** `utils.extract_arxiv_id` masks non-arXiv DOIs before
searching for ids. arXiv's own prefix `10.48550/arXiv.XXXX.XXXXX` is kept,
because there the embedded id is the real one. A regression test covers both
directions.

For corpora crawled before the fix, `pipeline/rescue_doi_phantoms.py` detects
phantoms by re-testing every stored candidate id against the fixed extractor
and recovers the underlying paper from the BibTeX the crawler stored.

**The lesson.** These are real, correctly cited papers. Deleting an unresolvable
id loses a citation the author got right; converting it to a DOI-keyed
reference keeps it. Never drop an id that fails to resolve without checking why.

---

## Crawled metadata is not citable

**The failure.** Titles harvested from LaTeX sources come out like this:

```
Titlelabel1
~figures/meerkat_bg_removed.png: Audio-Visual Large Language Model
% SALSA: Spatial Cue-Augmented\-Spectrogram Features%
Deep Multimodal Clustering\copyright 2019 IEEE. Personal use of this material...
```

Author lists collapse into one string or vanish. Years drift, because the
extractor takes whatever number appears near the title. A v1 title persists
long after the paper is renamed for publication.

**The handling.** Stage 3 re-fetches everything from the arXiv Atom API and
treats it as ground truth. In one 396-paper corpus this corrected 123 titles.

Two API details matter and are easy to get wrong:

- **Results come back in arbitrary order.** Match entries by parsing the id out
  of each one, never by position in the response.
- **Ids carry a version suffix.** `2509.17247v3` must be normalized to
  `2509.17247` or it will not match your list.

A third: an invalid `id_list` makes arXiv return a single entry pointing at its
error document rather than an HTTP error. Filter on `api/errors` in the entry id.

---

## Title mismatch is usually a rename, not a wrong id

After stage 3, comparing crawled titles against API titles surfaces
disagreements. Most are benign:

- LaTeX residue (the crawled title was junk)
- v1 → published rename (`LiveLocalizer` → `SpeechCompass`)
- subtitle dropped or added

A genuinely wrong id mapping is rare. Check similarity, but read the pairs
before deleting anything. The API title is authoritative; the disagreement
usually tells you the crawl was right about *which* paper and wrong about its
name.

---

## Glob patterns shadow final files with drafts

**The failure.** A verdicts loader globbing `verdicts_*.csv` also matches
`verdicts_ac_draft.csv`. Sorted, `_ac_draft` comes *after* `_ac`, so a stale
draft silently overwrites the final verdict for every id they share.

**The handling.** `curate.py` skips `*_draft.csv` explicitly and prints which
files it read. Drafts stay on disk for provenance.

**The lesson.** When a loader globs, log what it loaded. A silent overwrite of
adjudicated decisions is nearly impossible to spot downstream.

---

## Free-text venue claims are not acceptances

**The failure.** The arXiv `comment` field is where venue information usually
lives, and it is free text. Mining it naively turns

```
Submitted to ICASSP 2026
```

into `@inproceedings{..., booktitle={Proc. ICASSP}}`. The bibliography now
claims a paper was published where it was only submitted.

**The handling.** `build_bib.py` orders venue sources by trustworthiness:
`journal_ref` (authoritative) → DOI suffix (publisher-supplied) → comment
(free text). A comment is used only when it matches an acceptance pattern and
does not match a submission pattern. Comment-derived venues get an inline
`CITATION_CHECK_NEEDED` marker in the `.bib`.

A registered DOI also settles cases the comment gets wrong. One paper's comment
said "Submitted to EUSIPCO 2020" while its DOI showed it had been published
there.

---

## Counts are evidence of mention, not of capability

**The failure.** Building a comparison table by grepping compared papers for
feature keywords. Four papers "mention multi-turn dialogue", so four cells get
`yes`. Reading the hits shows something else:

- one describes *another system's* multi-turn ability in related work
- one names it as **future work**
- one cites a multi-turn model as a baseline

None of them is multi-turn.

**The handling.** `audit_features.py` prints counts first and context on demand,
and says so in its own output. The rule that follows: never mark a paper as
lacking a capability without checking its source, and use `unclear` when the
source is silent rather than `no`.

---

## An LLM summary is not a metadata source

Per-paper LLM summaries are useful for classification and useless for
bibliography. They routinely lack a title field entirely, and when they have
one it is reconstructed rather than quoted. Use them for tier and area labels;
use the API for anything that will be cited.

---

## Coverage claims invite arithmetic

If a paper says it synthesizes a 396-paper corpus and its bibliography has 342
entries, a reviewer can and will compute the difference. State both numbers and
explain the gap, or make them match.

`check_claims.py` reports coverage per section for exactly this reason. A
section at 9 of 62 is worth knowing before submission rather than after.
