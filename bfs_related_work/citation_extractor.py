from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .utils import extract_arxiv_id, read_text_loose


FIELD_RE = re.compile(r"(?is)\b([A-Za-z][A-Za-z0-9_-]*)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|[^,\n]+)")
# The lookahead allows leading whitespace before the next @: .bib files
# extracted from arXiv sources are often indented, and requiring @ at
# column 0 silently merged every indented entry into the first one.
ENTRY_RE = re.compile(r"(?is)@([A-Za-z]+)\s*\{\s*([^,]+)\s*,(.*?)(?=\n\s*@[A-Za-z]+\s*\{|\Z)")
CITE_RE = re.compile(r"\\(?:cite|citet|citep|citealp|autocite|parencite|textcite)\*?(?:\[[^\]]*\]){0,2}\{([^{}]+)\}")


def clean_latex(value: Optional[str]) -> str:
    if not value:
        return ""
    text = value.strip().strip(",")
    if (text.startswith("{") and text.endswith("}")) or (text.startswith('"') and text.endswith('"')):
        text = text[1:-1]
    text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?(?:\{([^{}]*)\})?", r"\1", text)
    text = re.sub(r"[{}$]", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def parse_bibtex_file(path: Path) -> List[Dict[str, Any]]:
    text = read_text_loose(path)
    refs = []
    for match in ENTRY_RE.finditer(text + "\n@"):
        entry_type, key, body = match.group(1), match.group(2).strip(), match.group(3)
        fields = {}
        for field, raw_value in FIELD_RE.findall(body):
            fields[field.lower()] = clean_latex(raw_value)
        title = fields.get("title", "")
        if not title:
            continue
        year = fields.get("year", "")
        authors = []
        if fields.get("author"):
            authors = [a.strip() for a in re.split(r"\s+and\s+", fields["author"]) if a.strip()]
        arxiv_id = fields.get("eprint", "") if "arxiv" in fields.get("archiveprefix", "").lower() else ""
        arxiv_id = arxiv_id or extract_arxiv_id(" ".join(fields.values()))
        refs.append(
            {
                "citation_key": key,
                "entry_type": entry_type,
                "raw_citation": match.group(0).strip().rstrip("@").strip(),
                "title": title,
                "authors": authors,
                "year": int(year) if str(year).isdigit() else None,
                "venue": fields.get("booktitle") or fields.get("journal") or fields.get("publisher") or "",
                "doi": fields.get("doi", ""),
                "url": fields.get("url", ""),
                "arxiv_id": arxiv_id,
                "context": "",
                "section": "",
                "confidence": 0.0,
            }
        )
    return refs


def parse_bbl_file(path: Path) -> List[Dict[str, Any]]:
    text = read_text_loose(path)
    refs = []
    for match in re.finditer(r"(?is)\\bibitem(?:\[[^\]]*\])?\{([^{}]+)\}(.*?)(?=\\bibitem|\Z)", text):
        key = match.group(1).strip()
        body = clean_latex(match.group(2))
        title = ""
        quoted = re.search(r"``([^`]+)''|\"([^\"]+)\"", body)
        if quoted:
            title = quoted.group(1) or quoted.group(2)
        arxiv_id = extract_arxiv_id(body)
        year_match = re.search(r"\b(19|20)\d{2}\b", body)
        refs.append(
            {
                "citation_key": key,
                "entry_type": "bbl",
                "raw_citation": body,
                "title": title,
                "authors": [],
                "year": int(year_match.group(0)) if year_match else None,
                "venue": "",
                "doi": "",
                "url": "",
                "arxiv_id": arxiv_id,
                "context": "",
                "section": "",
                "confidence": 0.0,
            }
        )
    return refs


def collect_citation_contexts(tex_files: List[Path], window: int = 360) -> Dict[str, Dict[str, str]]:
    contexts: Dict[str, Dict[str, str]] = {}
    for path in tex_files:
        text = read_text_loose(path)
        sections = [(m.start(), clean_latex(m.group(1))) for m in re.finditer(r"\\section\*?\{([^{}]+)\}", text)]
        for match in CITE_RE.finditer(text):
            start = max(match.start() - window, 0)
            end = min(match.end() + window, len(text))
            context = clean_latex(text[start:end])
            section = ""
            for pos, name in sections:
                if pos <= match.start():
                    section = name
                else:
                    break
            for key in [k.strip() for k in match.group(1).split(",") if k.strip()]:
                contexts.setdefault(key, {"context": context, "section": section})
    return contexts


def merge_refs(refs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_key: Dict[str, Dict[str, Any]] = {}
    ordered = []
    for ref in refs:
        key = ref.get("citation_key") or ref.get("title")
        if not key:
            continue
        if key not in by_key:
            by_key[key] = ref
            ordered.append(ref)
        else:
            existing = by_key[key]
            for k, v in ref.items():
                if not existing.get(k) and v:
                    existing[k] = v
    return ordered
