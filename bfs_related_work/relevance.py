"""Domain-neutral relevance classification.

Every term this module matches comes from ``keywords.yaml``. Nothing about any
particular research area is baked in, which is what lets the same crawler serve
a review of parameter-efficient fine-tuning and one of protein structure
prediction without touching the code.

The classifier answers one question: given a paper's title and abstract, how
much evidence is there that it belongs to the area described by the keyword
lists? It deliberately produces a coarse category rather than a fine one. A
crawler needs to decide *whether to expand*, and finer judgments are better
made later by a human or an LLM pass over the cached sources, when the whole
corpus is visible.

Categories, in descending confidence:

``core``        both a strong term and a supporting term matched
``strong``      a strong term matched
``supporting``  only medium terms matched, enough of them to be meaningful
``weak``        a little evidence, below the expansion threshold
``off_topic``   negative terms dominate
``uncertain``   nothing matched either way
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple

# Scores are on the same scale as --min-relevance-score, so the default of 2.0
# expands "supporting" and better while holding back "weak" and "off_topic".
SCORES = {
    "core": 5.0,
    "strong": 4.0,
    "supporting": 2.5,
    "weak": 1.0,
    "uncertain": 0.5,
    "off_topic": 0.0,
}

#: Medium-term hits needed before a paper counts as "supporting" on its own.
SUPPORTING_MIN_HITS = 2


def _text(analysis: Dict[str, Any]) -> str:
    return " ".join(
        str(analysis.get(field, "") or "") for field in ("title", "abstract")
    ).lower()


#: Separators that papers use interchangeably inside a term. "Prefix-Tuning",
#: "prefix tuning", and "prefixtuning" are the same term to a reader and must
#: be the same term here; requiring an exact match silently missed the majority
#: of hyphenated titles.
_SEPARATOR = r"[\s\-‐-―_/]*"


def term_pattern(term: str) -> str:
    """Regex for one configured term, tolerant of how it is punctuated."""
    parts = [re.escape(p) for p in re.split(r"[\s\-‐-―_/]+", term.lower()) if p]
    if not parts:
        return r"(?!x)x"  # never matches
    # Word boundaries stop "doa" from matching inside "doable".
    return rf"(?<![a-z0-9]){_SEPARATOR.join(parts)}(?![a-z0-9])"


def _contains(text: str, term: str) -> bool:
    return re.search(term_pattern(term), text) is not None


def _hits(text: str, terms: Sequence[str]) -> List[str]:
    return [term for term in terms if _contains(text, term)]


def _categorize(strong: List[str], medium: List[str],
                negative: List[str]) -> Tuple[str, str]:
    """Return (category, human-readable reason)."""
    if negative and not strong:
        return "off_topic", (
            f"negative terms matched ({', '.join(negative[:3])}) with no strong-term evidence"
        )
    if strong and medium:
        return "core", (
            f"strong terms ({', '.join(strong[:3])}) plus supporting terms "
            f"({', '.join(medium[:3])})"
        )
    if strong:
        return "strong", f"strong terms matched ({', '.join(strong[:3])})"
    if len(medium) >= SUPPORTING_MIN_HITS:
        return "supporting", (
            f"{len(medium)} supporting terms and no strong term ({', '.join(medium[:3])})"
        )
    if medium:
        return "weak", f"one supporting term only ({medium[0]})"
    return "uncertain", "no configured term matched the title or abstract"


def _confidence(strong: List[str], medium: List[str], negative: List[str]) -> float:
    """Rough confidence, used for reporting rather than for gating."""
    evidence = len(strong) * 2 + len(medium)
    if negative:
        evidence -= len(negative)
    if evidence >= 6:
        return 0.95
    if evidence >= 4:
        return 0.85
    if evidence >= 2:
        return 0.65
    return 0.35


def _evidence(analysis: Dict[str, Any]) -> Dict[str, Any]:
    """Structured fields the source analyzer extracted, carried through for reports."""
    return {
        "tasks": analysis.get("tasks") or [],
        "input_formats": analysis.get("input_formats") or [],
        "output_formats": analysis.get("output_formats") or [],
        "datasets": [d.get("name") for d in (analysis.get("datasets") or [])
                     if isinstance(d, dict)],
        "metrics": [m.get("name") for m in (analysis.get("metrics") or [])
                    if isinstance(m, dict)],
    }


def classify_relevance(analysis: Dict[str, Any], keyword_score: float,
                       keywords: Dict[str, Sequence[str]] | None = None) -> Dict[str, Any]:
    """Classify one analyzed paper against the configured vocabulary.

    ``keywords`` is the parsed ``keywords.yaml``. It is optional only so that
    older callers keep working; without it every paper is "uncertain", which
    surfaces the misconfiguration instead of silently accepting everything.
    """
    keywords = keywords or {}
    text = _text(analysis)
    strong = _hits(text, keywords.get("strong") or [])
    medium = _hits(text, keywords.get("medium") or [])
    negative = _hits(text, keywords.get("negative") or [])

    category, reason = _categorize(strong, medium, negative)
    # The caller's keyword_score reflects citation context as well as the
    # abstract, so let it lift a paper the abstract alone under-rates.
    score = max(SCORES[category], keyword_score if category != "off_topic" else 0.0)

    return {
        "paper": {
            "arxiv_id": analysis.get("arxiv_id"),
            "title": analysis.get("title"),
        },
        "category": category,
        "score": score,
        "keyword_score": keyword_score,
        "confidence": _confidence(strong, medium, negative),
        "matched_terms": {"strong": strong, "medium": medium, "negative": negative},
        "reason": reason,
        "evidence": _evidence(analysis),
    }
