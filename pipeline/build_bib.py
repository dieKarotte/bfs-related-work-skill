#!/usr/bin/env python3
"""Stage 6 - generate references.bib from verified metadata only.

Two sources feed the bibliography, and both have already been validated:

* ``data/arxiv_metadata.json``  - papers confirmed to exist on the arXiv API
* ``data/external_refs.json``   - non-arXiv papers with publisher BibTeX

Venue handling is the part worth care. Citing a NeurIPS paper as "arXiv
preprint" is the kind of thing reviewers notice. ``journal_ref`` is
authoritative when present; a registered DOI names its venue in the suffix and
is publisher-supplied, so it comes next; the free-text arXiv ``comment`` is
mined last and only when it claims acceptance, since "Submitted to ICASSP 2026"
is not an acceptance. Venues inferred from a comment are emitted with an inline
``CITATION_CHECK_NEEDED`` marker so nothing unverified is laundered into the
bibliography silently.

Usage:
    python pipeline/build_bib.py
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.utils import load_yamlish, normalize_arxiv_id  # noqa: E402
from _common import (  # noqa: E402
    add_workspace_arg, paths, read_json, require, workspace_from_args, write_json,
)

# Conference and journal names that show up in journal_ref or arXiv comments.
VENUE_ALIASES: List[Tuple[str, str, str]] = [
    (r"\bICASSP\b", "Proc. IEEE Int. Conf. Acoust., Speech, Signal Process. (ICASSP)", "inproceedings"),
    (r"\bINTERSPEECH\b|\bInterspeech\b", "Proc. Interspeech", "inproceedings"),
    (r"\bWASPAA\b", "Proc. IEEE Workshop Appl. Signal Process. Audio Acoust. (WASPAA)", "inproceedings"),
    (r"\bEUSIPCO\b", "Proc. European Signal Processing Conference (EUSIPCO)", "inproceedings"),
    (r"\bDCASE\b", "Proc. Detection and Classification of Acoustic Scenes and Events (DCASE)", "inproceedings"),
    (r"\bNeurIPS\b|\bNIPS\b|Neural Information Processing Systems", "Advances in Neural Information Processing Systems (NeurIPS)", "inproceedings"),
    (r"\bICLR\b|International Conference on Learning Representations", "Proc. International Conference on Learning Representations (ICLR)", "inproceedings"),
    (r"\bICML\b|International Conference on Machine Learning", "Proc. International Conference on Machine Learning (ICML)", "inproceedings"),
    (r"\bCVPR\b|Computer Vision and Pattern Recognition", "Proc. IEEE/CVF Conference on Computer Vision and Pattern Recognition (CVPR)", "inproceedings"),
    (r"\bICCV\b", "Proc. IEEE/CVF International Conference on Computer Vision (ICCV)", "inproceedings"),
    (r"\bECCV\b", "Proc. European Conference on Computer Vision (ECCV)", "inproceedings"),
    (r"\bAAAI\b", "Proc. AAAI Conference on Artificial Intelligence", "inproceedings"),
    (r"\bIJCAI\b", "Proc. International Joint Conference on Artificial Intelligence (IJCAI)", "inproceedings"),
    (r"\bEMNLP\b", "Proc. Conference on Empirical Methods in Natural Language Processing (EMNLP)", "inproceedings"),
    (r"\bNAACL\b", "Proc. Conference of the North American Chapter of the ACL (NAACL)", "inproceedings"),
    (r"\bACL\b(?!\s*Anthology)", "Proc. Annual Meeting of the Association for Computational Linguistics (ACL)", "inproceedings"),
    (r"\bACM\s?MM\b|ACM Multimedia|\bACMMM\b", "Proc. ACM International Conference on Multimedia (ACM MM)", "inproceedings"),
    (r"\bSIGGRAPH\b", "ACM SIGGRAPH", "inproceedings"),
    (r"\bIROS\b", "Proc. IEEE/RSJ International Conference on Intelligent Robots and Systems (IROS)", "inproceedings"),
    (r"\bICRA\b", "Proc. IEEE International Conference on Robotics and Automation (ICRA)", "inproceedings"),
    (r"\bWACV\b", "Proc. IEEE/CVF Winter Conference on Applications of Computer Vision (WACV)", "inproceedings"),
    (r"\bKDD\b", "Proc. ACM SIGKDD Conference on Knowledge Discovery and Data Mining (KDD)", "inproceedings"),
    (r"\bTASLP\b|IEEE/ACM Transactions on Audio", "IEEE/ACM Trans. Audio, Speech, Language Process.", "article"),
    (r"IEEE Transactions on Multimedia|\bTMM\b", "IEEE Trans. Multimedia", "article"),
    (r"IEEE Signal Processing Letters", "IEEE Signal Process. Lett.", "article"),
    (r"Journal of the Acoustical Society|\bJASA\b", "J. Acoust. Soc. Am.", "article"),
    (r"IEEE Transactions on Pattern Analysis|\bTPAMI\b", "IEEE Trans. Pattern Anal. Mach. Intell.", "article"),
    (r"\bTMLR\b|Transactions on Machine Learning Research", "Transactions on Machine Learning Research (TMLR)", "article"),
    (r"\bJMLR\b|Journal of Machine Learning Research", "Journal of Machine Learning Research (JMLR)", "article"),
    (r"\bTACL\b", "Transactions of the Association for Computational Linguistics (TACL)", "article"),
]

# A DOI suffix names its venue and is publisher-supplied, so it outranks the
# free-text comment and needs no CITATION_CHECK marker.
DOI_VENUES: List[Tuple[str, str, str]] = [
    (r"(?i)10\.1109/JSTSP", "IEEE J. Sel. Topics Signal Process.", "article"),
    (r"(?i)10\.1109/TASLP?\.", "IEEE/ACM Trans. Audio, Speech, Language Process.", "article"),
    (r"(?i)10\.1109/TMM\.", "IEEE Trans. Multimedia", "article"),
    (r"(?i)10\.1109/LSP\.", "IEEE Signal Process. Lett.", "article"),
    (r"(?i)10\.1109/TPAMI", "IEEE Trans. Pattern Anal. Mach. Intell.", "article"),
    (r"(?i)10\.1109/WASPAA", "Proc. IEEE Workshop Appl. Signal Process. Audio Acoust. (WASPAA)", "inproceedings"),
    (r"(?i)10\.1109/ICASSP", "Proc. IEEE Int. Conf. Acoust., Speech, Signal Process. (ICASSP)", "inproceedings"),
    (r"(?i)10\.23919/Eusipco", "Proc. European Signal Processing Conference (EUSIPCO)", "inproceedings"),
    (r"(?i)10\.21437/Interspeech", "Proc. Interspeech", "inproceedings"),
    (r"(?i)10\.33682/", "Proc. Detection and Classification of Acoustic Scenes and Events (DCASE) Workshop", "inproceedings"),
    (r"(?i)10\.1109/CVPR", "Proc. IEEE/CVF Conference on Computer Vision and Pattern Recognition (CVPR)", "inproceedings"),
    (r"(?i)10\.1109/ICCV", "Proc. IEEE/CVF International Conference on Computer Vision (ICCV)", "inproceedings"),
    (r"(?i)10\.1109/IROS", "Proc. IEEE/RSJ International Conference on Intelligent Robots and Systems (IROS)", "inproceedings"),
    (r"(?i)10\.18653/", "Proc. Association for Computational Linguistics", "inproceedings"),
    (r"(?i)10\.1145/", "Proc. ACM Conference", "inproceedings"),
]

ZENODO_RE = re.compile(r"(?i)10\.5281/zenodo")
ACCEPTED_RE = re.compile(r"(?i)\b(accepted|acceptance|published|to appear|camera[- ]ready|"
                         r"presented at|proceedings of|in press|appears in)\b")
NOT_ACCEPTED_RE = re.compile(r"(?i)\b(submitted|under review|in submission|preprint only|rejected)\b")

ESCAPES = {"&": r"\&", "%": r"\%", "#": r"\#", "_": r"\_"}
ACRONYM_RE = re.compile(r"(?<![\\{A-Za-z])([0-9]*[A-Z][A-Z0-9+\-]{1,}[A-Za-z0-9+\-]*)(?![}A-Za-z])")
STOPWORDS = {"a", "an", "the", "on", "of", "for", "in", "to", "and", "with", "via",
             "is", "are", "towards", "toward", "using", "from", "at", "by"}


def escape_latex(text: str) -> str:
    """Escape BibTeX specials while leaving existing math and commands alone."""
    out: List[str] = []
    index, in_math = 0, False
    while index < len(text):
        char = text[index]
        if char == "$":
            in_math = not in_math
            out.append(char)
        elif char == "\\":
            match = re.match(r"\\[A-Za-z]+|\\.", text[index:])
            out.append(match.group(0))
            index += len(match.group(0))
            continue
        elif in_math:
            out.append(char)
        else:
            out.append(ESCAPES.get(char, char))
        index += 1
    return "".join(out)


def protect_case(title: str) -> str:
    """Brace acronyms so BibTeX styles cannot lowercase LLM, GPU, BERT."""
    return ACRONYM_RE.sub(lambda m: "{" + m.group(1) + "}", title)


def ascii_slug(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^a-z]", "", normalized.encode("ascii", "ignore").decode().lower())


def make_key(authors: List[str], year: Optional[int], title: str) -> str:
    """firstauthor + year + first content word, e.g. lee2025deepasa."""
    surname = ""
    if authors:
        first = authors[0]
        surname = ascii_slug(first.split(",")[0] if "," in first else first.split()[-1])
    word = ""
    for token in re.findall(r"[A-Za-z][A-Za-z0-9]*", title):
        if token.lower() not in STOPWORDS and len(token) > 2:
            word = ascii_slug(token)
            break
    return f"{surname or 'anon'}{year or 'nd'}{word or 'ref'}"


def detect_venue(journal_ref: str, comment: str, doi: str = "") -> Tuple[str, str, str]:
    """Return (venue, entry_type, provenance), most trusted source first."""
    if journal_ref:
        for pattern, canonical, entry_type in VENUE_ALIASES:
            if re.search(pattern, journal_ref):
                return canonical, entry_type, "journal_ref"
        cleaned = re.sub(r"\s+", " ", journal_ref).strip().rstrip(".")
        if cleaned:
            kind = "article" if re.search(r"(?i)\b(journal|trans|vol\.|letters)\b", cleaned) else "inproceedings"
            return cleaned, kind, "journal_ref"

    if doi:
        if ZENODO_RE.search(doi):
            return "", "techreport", "zenodo"
        for pattern, canonical, entry_type in DOI_VENUES:
            if re.search(pattern, doi):
                return canonical, entry_type, "doi"

    if comment and not NOT_ACCEPTED_RE.search(comment) and ACCEPTED_RE.search(comment):
        for pattern, canonical, entry_type in VENUE_ALIASES:
            if re.search(pattern, comment):
                return canonical, entry_type, "comment"
    return "", "misc", ""


def field_lines(pairs: List[Tuple[str, str]]) -> str:
    width = max((len(k) for k, v in pairs if v), default=1)
    return ",\n".join(f"  {k.ljust(width)} = {{{v}}}" for k, v in pairs if v)


def build_arxiv_entry(record: dict, key: str) -> Tuple[str, Optional[str]]:
    title = protect_case(escape_latex(record["title"]))
    authors = " and ".join(escape_latex(a) for a in record["authors"]) or "Anonymous"
    venue, entry_type, provenance = detect_venue(
        record.get("journal_ref", ""), record.get("comment", ""), record.get("doi", "")
    )
    pairs = [("title", title), ("author", authors),
             ("year", str(record["year"]) if record.get("year") else "")]
    if entry_type == "inproceedings":
        pairs.append(("booktitle", escape_latex(venue)))
    elif entry_type == "article" and venue:
        pairs.append(("journal", escape_latex(venue)))
    elif entry_type == "techreport":
        pairs.append(("institution", "Zenodo"))
    if record.get("doi"):
        pairs.append(("doi", record["doi"]))
    pairs += [("eprint", record["arxiv_id"]), ("archivePrefix", "arXiv"),
              ("primaryClass", record.get("primary_category", ""))]
    if entry_type == "misc":
        pairs.insert(3, ("howpublished", f"arXiv:{record['arxiv_id']}"))

    header, warning = "", None
    if provenance == "comment":
        header = (f"% CITATION_CHECK_NEEDED: venue inferred from arXiv comment "
                  f"({record['comment'][:90]!r}) -- confirm before camera-ready\n")
        warning = f"{record['arxiv_id']} -> {venue}"
    return f"{header}@{entry_type}{{{key},\n{field_lines(pairs)}\n}}\n", warning


def build_external_entry(record: dict, key: str) -> str:
    fields = record.get("fields", {})
    pairs = [("title", protect_case(escape_latex(record["title"])))]
    if record.get("authors"):
        pairs.append(("author", " and ".join(escape_latex(a) for a in record["authors"])))
    for name in ("booktitle", "journal", "volume", "number", "pages", "publisher", "address"):
        if fields.get(name):
            pairs.append((name, escape_latex(fields[name])))
    pairs.append(("year", str(record["year"]) if record.get("year") else ""))
    pairs.append(("doi", record.get("doi", "")))
    return f"@{record['entry_type']}{{{key},\n{field_lines(pairs)}\n}}\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    add_workspace_arg(parser)
    parser.add_argument("--scope", default=None, help="scope YAML, for protected_ids")
    args = parser.parse_args()

    workspace = workspace_from_args(args)
    p = paths(workspace)
    require(p["paper_list"], "python pipeline/curate.py")
    require(p["metadata"], "python pipeline/refresh_metadata.py")

    metadata: Dict[str, dict] = read_json(p["metadata"], {})
    external: List[dict] = read_json(p["external_refs"], [])
    with open(p["paper_list"], newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    scope_path = Path(args.scope) if args.scope else workspace / "configs" / "scope.yaml"
    protected = []
    if scope_path.exists():
        protected = [str(i) for i in (load_yamlish(scope_path).get("protected_ids") or [])]

    sections: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    keys: Dict[str, str] = {}
    used: Counter = Counter()
    warnings: List[str] = []
    types: Counter = Counter()

    def unique(base: str) -> str:
        used[base] += 1
        return base if used[base] == 1 else f"{base}{chr(ord('a') + used[base] - 2)}"

    missing_metadata = []
    for row in rows:
        arxiv_id = normalize_arxiv_id(row["arxiv_id"])
        record = metadata.get(arxiv_id)
        if not record:
            missing_metadata.append(arxiv_id)
            continue
        key = unique(make_key(record["authors"], record.get("year"), record["title"]))
        keys[arxiv_id] = key
        entry, warning = build_arxiv_entry(record, key)
        if warning:
            warnings.append(warning)
        types[entry.split("@", 1)[1].split("{", 1)[0]] += 1
        sections[row.get("section", "unassigned")].append((key, entry))

    for record in external:
        key = unique(make_key(record.get("authors", []), record.get("year"), record["title"]))
        keys[f"doi:{record['doi']}"] = key
        types[record["entry_type"]] += 1
        sections[record.get("section") or "unassigned"].append((key, build_external_entry(record, key)))

    total = sum(len(v) for v in sections.values())
    lines = [
        "% references.bib",
        "%",
        f"% {total} entries, generated by pipeline/build_bib.py. Do not hand-edit:",
        "% regenerate from data/arxiv_metadata.json and data/external_refs.json.",
        "%",
        "% Every arXiv id here was confirmed to resolve on the live arXiv API. Ids that",
        "% existed only because a publisher DOI was misread are carried as published",
        "% references instead. Entries tagged CITATION_CHECK_NEEDED have a venue",
        "% inferred from a free-text arXiv comment and must be confirmed.",
        "",
    ]
    for section in sorted(sections):
        entries = sorted(sections[section], key=lambda kv: kv[0])
        lines += [f"% {'=' * 72}", f"% {section} ({len(entries)} entries)", f"% {'=' * 72}\n"]
        lines += [entry for _, entry in entries]
    p["bib"].write_text("\n".join(lines), encoding="utf-8")

    protected_missing = [i for i in protected if i not in keys]
    duplicates = [k for k, n in used.items() if n > 1]

    write_json(p["citation_keys"], dict(sorted(keys.items())))
    write_json(p["data"] / "references_report.json", {
        "total_entries": total,
        "arxiv_entries": len(rows) - len(missing_metadata),
        "external_entries": len(external),
        "entry_types": dict(types),
        "citation_check_needed": warnings,
        "missing_metadata": missing_metadata,
        "protected_ids_missing": protected_missing,
        "keys_disambiguated": duplicates,
    })

    print(f"entries written:       {total}")
    print(f"  from arXiv:          {len(rows) - len(missing_metadata)}")
    print(f"  from publishers:     {len(external)}")
    print(f"entry types:           {dict(types)}")
    print(f"venue inferred:        {len(warnings)}  (tagged CITATION_CHECK_NEEDED in the .bib)")
    print(f"keys needing a suffix: {len(duplicates)}")
    print(f"missing metadata:      {len(missing_metadata)}")
    if protected:
        print(f"protected ids missing: {protected_missing or 'none'}")
    print(f"\nwrote {p['bib']}")
    print(f"wrote {p['citation_keys']}")
    return 1 if (protected_missing or missing_metadata) else 0


if __name__ == "__main__":
    raise SystemExit(main())
