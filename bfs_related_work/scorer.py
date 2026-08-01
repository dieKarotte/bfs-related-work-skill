from __future__ import annotations

import json
import re
from typing import Any, Dict

#: Venue-neutral cues that a citation is a resource or a direct comparison.
#: Override per project with a "reference_boost" list in keywords.yaml.
DEFAULT_REFERENCE_BOOST = ["dataset", "benchmark", "baseline", "evaluation",
                           "corpus", "toolkit", "compare"]


def score_analysis(analysis: Dict[str, Any], keywords: Dict[str, Any]) -> float:
    text = " ".join(
        [
            str(analysis.get("title", "")),
            str(analysis.get("abstract", "")),
            " ".join(analysis.get("tasks", []) or []),
            " ".join(analysis.get("input_formats", []) or []),
            " ".join(analysis.get("output_formats", []) or []),
            json.dumps(analysis.get("datasets", []), ensure_ascii=False),
            json.dumps(analysis.get("metrics", []), ensure_ascii=False),
            str(analysis.get("summary_for_survey", "")),
        ]
    ).lower()
    score = 0.0
    for kw in keywords.get("strong", []) or []:
        score += 3.0 * count_term(text, str(kw))
    for kw in keywords.get("medium", []) or []:
        score += 1.0 * count_term(text, str(kw))
    for kw in keywords.get("negative", []) or []:
        score -= 2.0 * count_term(text, str(kw))
    return score


def rank_refs(refs, keywords):
    def ref_score(ref):
        text = " ".join(str(ref.get(k, "")) for k in ["title", "raw_citation", "context"]).lower()
        score = 0.0
        if ref.get("arxiv_id"):
            score += 5.0
        for kw in keywords.get("strong", []) or []:
            if count_term(text, str(kw)):
                score += 3.0
        for kw in keywords.get("medium", []) or []:
            if count_term(text, str(kw)):
                score += 1.0
        if ref.get("year") and int(ref["year"]) >= 2020:
            score += 1.0
        # A citation that names a resource or a comparison is usually load
        # bearing, so nudge it up. Terms come from the config, never hardcoded.
        for kw in keywords.get("reference_boost", []) or DEFAULT_REFERENCE_BOOST:
            if count_term(text, str(kw)):
                score += 1.0
                break
        return score

    return sorted(refs, key=ref_score, reverse=True)


def count_term(text: str, term: str) -> int:
    """Count occurrences, tolerant of hyphenation ("Prefix-Tuning" == "prefix tuning")."""
    from .relevance import term_pattern

    return len(re.findall(term_pattern(term), text))
