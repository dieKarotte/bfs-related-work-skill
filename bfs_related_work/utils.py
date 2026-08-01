from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional


NEW_ARXIV_RE = re.compile(r"(?i)(?:arxiv:)?((?:0[7-9]|[12][0-9])(?:0[1-9]|1[0-2])\.\d{4,5})(?:v\d+)?")
OLD_ARXIV_RE = re.compile(
    r"(?i)(?:arxiv:)?((?:astro-ph|cond-mat|cs|econ|eess|gr-qc|hep-ex|hep-lat|hep-ph|hep-th|math|math-ph|nlin|nucl-ex|nucl-th|physics|q-bio|q-fin|quant-ph|stat)(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?"
)

# Publisher DOI suffixes look exactly like new-style arXiv ids: the tail of
# ``10.1109/TASL.2009.2023644`` matches NEW_ARXIV_RE as "2009.20236".  Every such
# false positive silently became a phantom paper, so non-arXiv DOIs are blanked
# out before any id search.  arXiv's own DOI prefix (10.48550/arXiv.XXXX.XXXXX)
# is deliberately kept — there the embedded id is the real one.
NON_ARXIV_DOI_RE = re.compile(r"(?i)\b10\.(?!48550/)\d{3,9}/\S+")


def _mask_foreign_dois(text: str) -> str:
    """Replace non-arXiv DOIs with spaces so their digits can't be read as ids."""
    return NON_ARXIV_DOI_RE.sub(" ", text)


def normalize_arxiv_id(value: Optional[str]) -> str:
    if not value:
        return ""
    text = str(value).strip().replace("arXiv:", "").replace("arxiv:", "")
    text = text.split("?")[0].rstrip("/")
    for marker in ("/abs/", "/pdf/", "/e-print/", "/src/"):
        if marker in text:
            text = text.split(marker, 1)[1]
            break
    if text.endswith(".pdf"):
        text = text[:-4]
    new_match = NEW_ARXIV_RE.search(text)
    if new_match:
        return new_match.group(1)
    old_match = OLD_ARXIV_RE.search(text)
    if old_match:
        return old_match.group(1)
    return re.sub(r"v\d+$", "", text)


def extract_arxiv_id(text: Optional[str]) -> str:
    if not text:
        return ""
    text = _mask_foreign_dois(str(text))
    new_match = NEW_ARXIV_RE.search(text)
    if new_match:
        return normalize_arxiv_id(new_match.group(1))
    old_match = OLD_ARXIV_RE.search(text)
    if old_match:
        return normalize_arxiv_id(old_match.group(1))
    return ""


def slugify(text: str, max_len: int = 90) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", text.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug[:max_len].strip("-") or "untitled")


def normalize_title(title: Optional[str]) -> str:
    if not title:
        return ""
    text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?(?:\{([^{}]*)\})?", r"\1", title)
    text = re.sub(r"[{}$]", " ", text)
    text = re.sub(r"[^A-Za-z0-9]+", " ", text).lower()
    return " ".join(text.split())


def is_generic_title(title: Optional[str]) -> bool:
    norm = normalize_title(title)
    if not norm:
        return True
    tokens = norm.split()
    return len(tokens) < 4 or norm in {"introduction", "conclusion", "overview", "experiments"}


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=False)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def append_json_list(path: Path, item: Dict[str, Any], unique_keys: List[str]) -> None:
    current = read_json(path, [])
    if not isinstance(current, list):
        current = []
    signature = tuple(item.get(k) for k in unique_keys)
    for existing in current:
        if tuple(existing.get(k) for k in unique_keys) == signature:
            existing.update(item)
            write_json(path, current)
            return
    current.append(item)
    write_json(path, current)


def read_text_loose(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_scalar(value: str) -> Any:
    value = value.strip()
    if value in {"[]", ""}:
        return [] if value == "[]" else ""
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
    try:
        if "." in value:
            return float(value)
        return int(value)
    except ValueError:
        return value


def load_yamlish(path: Path) -> Dict[str, Any]:
    """Small YAML subset parser, with PyYAML support when available."""
    try:
        import yaml  # type: ignore

        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        pass

    lines = path.read_text(encoding="utf-8").splitlines()
    root: Dict[str, Any] = {}
    key = ""
    current_list: Optional[List[Any]] = None
    current_dict: Optional[Dict[str, Any]] = None
    for raw in lines:
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not raw.startswith(" "):
            k, _, v = line.partition(":")
            key = k.strip()
            if v.strip():
                root[key] = _parse_scalar(v)
                current_list = None
            else:
                root[key] = []
                current_list = root[key]
            current_dict = None
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            value = stripped[2:]
            if ":" in value:
                k, _, v = value.partition(":")
                current_dict = {k.strip(): _parse_scalar(v)}
                assert current_list is not None
                current_list.append(current_dict)
            else:
                assert current_list is not None
                current_list.append(_parse_scalar(value))
            continue
        if current_dict is not None and ":" in stripped:
            k, _, v = stripped.partition(":")
            current_dict[k.strip()] = _parse_scalar(v)
        elif key and isinstance(root.get(key), list):
            root[key].append(_parse_scalar(stripped))
    return root
