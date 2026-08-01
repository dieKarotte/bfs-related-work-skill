# Configuration

Six config files. Only `seeds.yaml` and `keywords.yaml` are needed to start;
the rest have working defaults.

Configs are read from `<workspace>/configs/<name>.yaml`, falling back to the
shipped `configs/<name>.example.yaml`. Copy an example, edit it, and it takes
precedence.

> The bundled parser understands a YAML subset: nested maps one level deep,
> lists of scalars, and lists of single-level maps. Install `PyYAML` for full
> YAML. Keep configs simple and either works.

---

## seeds.yaml

Where the crawl starts. This has more effect on the result than any flag.

```yaml
seeds:
  - alias: LoRA
    title: "LoRA: Low-Rank Adaptation of Large Language Models"
    arxiv_id: "2106.09685"
```

`arxiv_id` is authoritative; `title` and `alias` appear in logs.

**Choosing seeds**

- 5 to 30. Fewer and you inherit one lineage's blind spots; many more and you
  are curating by hand anyway.
- Cover *distinct threads*, not the most-cited papers. Two surveys of the same
  subfield add little; one survey plus one contrarian workshop paper adds a lot.
- Include at least one recent paper. Citation graphs point backward, so the
  newest seed sets the frontier the crawl can reach.
- Include your own new work if you have it. Its reference list is the most
  precise statement of what you consider related.

You can also seed from local PDFs with `--import-local-papers`; filenames
containing arXiv ids resolve directly, others by title search.

---

## keywords.yaml

The relevance vocabulary. Drives both the expansion score and the category.

```yaml
strong:    [low-rank adaptation, lora, adapter tuning]
medium:    [fine-tuning, transfer learning, trainable parameters]
negative:  [protein folding, medical imaging, autonomous driving]
```

| List | Meaning | Weight |
|---|---|---|
| `strong` | good evidence the paper is in scope | +3 per occurrence |
| `medium` | supporting signal; several together matter | +1 per occurrence |
| `negative` | evidence the paper is *out* of scope | −2 per occurrence |

Optional keys:

| Key | Purpose |
|---|---|
| `reference_boost` | terms suggesting a citation is a resource or comparison |

**The negative list is the one people skip and regret.** Without it, a crawl on
almost any ML topic drifts into generic architecture and optimization work
within two levels, because those papers are cited by everything.

Terms match case-insensitively on word boundaries, so `doa` will not match
`doable`. Prefer distinctive multi-word phrases over single generic words.

**Tuning loop.** Run with `--max-papers-total 50`, read `data/papers.csv`, and
move terms between lists until both ends of the ranking look right. Then
`--rebuild`.

Resulting categories, in descending confidence: `core` (strong + medium),
`strong`, `supporting` (several medium), `weak`, `uncertain`, `off_topic`.
`core` and `strong` expand at the normal threshold; `supporting` expands only
on stronger evidence; the rest do not expand.

---

## scope.yaml

Inclusion rules for `curate.py`. See `configs/scope.example.yaml` for a fully
commented version.

| Field | Purpose |
|---|---|
| `include_areas` | areas included when the tier is core |
| `exclude_areas` | out of scope regardless of tier |
| `borderline_areas` | routed to `borderline.csv` for adjudication |
| `core_tiers` | tiers included on topic alone |
| `adjacent_tiers` | tiers needing a strong relation to be included |
| `strong_relations` | relations that justify including an adjacent paper |
| `min_relevance_score` | below this, unclassified papers are dropped |
| `section_map` | area → section |
| `sections` | section → human-readable title |
| `protected_ids` | papers that must survive; the stage fails if one is dropped |
| `manual_exclude` | drop specific papers with a stated reason |

**Two modes.** Without `data/paper_labels.json`, tier and area both come from
the crawler's category, and the example config is set up for that. With a
labels file — typically from an LLM pass over cached sources — those values
win, and that is where a finer taxonomy belongs, because by then the whole
corpus is visible.

`protected_ids` is the guardrail worth using. It makes it impossible to tighten
scope and silently lose a citation your argument depends on.

---

## resolver.yaml

How citations become arXiv ids.

| Field | Default | Meaning |
|---|---|---|
| `title_similarity_accept` | 0.90 | accept a title match at or above this |
| `title_similarity_review` | 0.70 | record between review and accept, do not expand |
| `max_arxiv_candidates` | 5 | candidates to consider per title search |
| `arxiv_request_interval_seconds` | 3.0 | arXiv's requested minimum. Please keep it |
| `arxiv_timeout_seconds` | 12.0 | per-request timeout |
| `verify_direct_arxiv_id` | false | re-check ids extracted directly from BibTeX |
| `enable_arxiv_title_search` | true | title search when no id is present |
| `enable_doi_lookup` | false | DOI resolution |
| `enable_openalex_fallback` | true | OpenAlex when arXiv fails |
| `enable_semantic_scholar_fallback` | true | Semantic Scholar when both fail |
| `accept_generic_title` | false | allow matches on short or generic titles |
| `ambiguous_matches_expand` | false | expand papers whose match was ambiguous |

Leave the last two `false`. One wrong match pollutes every level below it, and
a crawl cannot recover from that without a rebuild.

---

## manual_resolutions.yaml

Hand-resolved citations the resolver could not place. Find candidates in
`data/skipped_refs.csv`.

```yaml
resolutions:
  - title: Attention Is All You Need
    arxiv_id: "1706.03762"
```

Matching is on the normalized title, so punctuation and case differences are
fine.

---

## features.yaml

Feature patterns for comparison tables, used by `audit_features.py`.

```yaml
papers:
  - id: "2106.09685"
    name: LoRA
features:
  - name: quantization
    pattern: "(?i)\\b(quantiz|4-bit|int8)"
```

Patterns are Python regex applied to each paper's cached source. Write them
specific enough to mean something: `\bmulti-turn\b` is useful, `\btraining\b`
is not.

---

## Environment variables

| Variable | Purpose |
|---|---|
| `BFS_RELATED_WORK_WORKSPACE` | default workspace, instead of `--workspace` |
| `BFS_RELATED_WORK_USER_AGENT` | User-Agent for outbound requests. Set a contact address for large runs |
| `BFS_RELATED_WORK_FETCH_SCRIPT` | optional external fetcher, tried only if the built-in source download fails. Must accept `--arxiv-id` and `--output-dir` |
