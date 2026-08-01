from __future__ import annotations

import re
import gzip
import io
import json
import shutil
import ssl
import subprocess
import tarfile
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .citation_extractor import (
    clean_latex,
    collect_citation_contexts,
    merge_refs,
    parse_bbl_file,
    parse_bibtex_file,
)
from .utils import extract_arxiv_id, read_text_loose
from .config import EXTERNAL_FETCH_SCRIPT, USER_AGENT
from .utils import write_json


# Optional external fetcher, tried only if the built-in download fails.
# Configure with $BFS_RELATED_WORK_FETCH_SCRIPT; unset means "built-in only".
FETCH_SCRIPT = EXTERNAL_FETCH_SCRIPT


def fetch_source(arxiv_id: str, paper_dir: Path, force: bool = False, timeout: float = 30) -> Dict[str, Any]:
    source_root = paper_dir / "source"
    existing = list(source_root.rglob("*.tex")) if source_root.exists() else []
    if existing and not force:
        return {"status": "ok", "source_root": str(source_root), "cached": True}
    if force and source_root.exists():
        shutil.rmtree(source_root)
    result = direct_fetch_source(arxiv_id, source_root, timeout=timeout)
    if result.get("status") == "ok":
        write_fetch_result(paper_dir, result)
        return result
    if FETCH_SCRIPT is None or not FETCH_SCRIPT.exists():
        write_fetch_result(paper_dir, result)
        return result
    source_root.mkdir(parents=True, exist_ok=True)
    cmd = ["python3", str(FETCH_SCRIPT), "--arxiv-id", arxiv_id, "--output-dir", str(source_root)]
    try:
        proc = subprocess.run(cmd, cwd=str(paper_dir), text=True, capture_output=True, timeout=max(timeout, 30))
    except Exception as exc:
        result = {"status": "skill_failed", "error": str(exc), "cmd": cmd}
        fallback = direct_fetch_source(arxiv_id, source_root, timeout=timeout)
        result["fallback"] = fallback
        if fallback.get("status") == "ok":
            result = fallback
        write_fetch_result(paper_dir, result)
        return result
    if proc.returncode != 0:
        result = {"status": "source_unavailable", "stdout": proc.stdout, "stderr": proc.stderr, "returncode": proc.returncode, "cmd": cmd}
        fallback = direct_fetch_source(arxiv_id, source_root, timeout=timeout)
        result["fallback"] = fallback
        if fallback.get("status") == "ok":
            result = fallback
        write_fetch_result(paper_dir, result)
        return result
    if not list(source_root.rglob("*.tex")):
        fallback = direct_fetch_source(arxiv_id, source_root)
        result = {"status": "ok", "source_root": str(source_root), "stdout": proc.stdout, "stderr": proc.stderr, "cmd": cmd, "fallback": fallback}
        if fallback.get("status") == "ok":
            result = fallback
        elif not list(source_root.rglob("*.tex")):
            result["status"] = "source_unavailable"
        write_fetch_result(paper_dir, result)
        return result
    result = {"status": "ok", "source_root": str(source_root), "stdout": proc.stdout, "stderr": proc.stderr, "cmd": cmd}
    write_fetch_result(paper_dir, result)
    return result


def write_fetch_result(paper_dir: Path, result: Dict[str, Any]) -> None:
    write_json(paper_dir / "fetch_result.json", result)
    log_path = paper_dir.parents[2] / "logs" / "fetch.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"paper_dir": str(paper_dir), **result}, ensure_ascii=False) + "\n")


def direct_fetch_source(arxiv_id: str, source_root: Path, timeout: float = 30) -> Dict[str, Any]:
    source_root.mkdir(parents=True, exist_ok=True)
    out_dir = source_root / arxiv_id / "source"
    if out_dir.exists() and list(out_dir.rglob("*.tex")):
        return {"status": "ok", "source_root": str(source_root), "direct_cached": True}
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    url = f"https://arxiv.org/e-print/{arxiv_id}"
    archive_path = source_root / arxiv_id / "source.tar.gz"
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        ssl_fallback = False
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = response.read()
        except Exception:
            ssl_fallback = True
            context = ssl._create_unverified_context()
            with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
                data = response.read()
        archive_path.write_bytes(data)
    except Exception as exc:
        return {"status": "source_unavailable", "source_root": str(source_root), "direct_error": str(exc), "url": url}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
            safe_members = []
            base = out_dir.resolve()
            for member in tar.getmembers():
                target = (out_dir / member.name).resolve()
                if str(target).startswith(str(base)) and not member.issym() and not member.islnk():
                    safe_members.append(member)
            tar.extractall(out_dir, members=safe_members)
    except tarfile.TarError:
        try:
            raw = gzip.decompress(data)
            (out_dir / "source.tex").write_bytes(raw)
        except Exception:
            (out_dir / "source.bin").write_bytes(data)
    tex_count = len(list(out_dir.rglob("*.tex")))
    return {"status": "ok" if tex_count else "source_unavailable", "source_root": str(source_root), "direct_fetch": True, "url": url, "tex_count": tex_count, "archive_path": str(archive_path), "ssl_unverified_fallback": ssl_fallback}


def find_source_tree(paper_dir: Path) -> Path:
    source_root = paper_dir / "source"
    candidates = [p for p in source_root.rglob("*.tex")] if source_root.exists() else []
    if not candidates:
        return source_root
    parents = []
    for tex in candidates:
        if tex.parent not in parents:
            parents.append(tex.parent)
    return min(parents, key=lambda p: len(p.parts))


def analyze_paper_source(arxiv_id: str, paper_dir: Path, fetch_status: str = "ok") -> Dict[str, Any]:
    source_tree = find_source_tree(paper_dir)
    tex_files = sorted(source_tree.rglob("*.tex")) if source_tree.exists() else []
    bib_files = sorted(source_tree.rglob("*.bib")) if source_tree.exists() else []
    bbl_files = sorted(source_tree.rglob("*.bbl")) if source_tree.exists() else []
    all_tex = "\n\n".join(read_text_loose(path) for path in tex_files[:80])

    title = extract_latex_command(all_tex, "title")
    authors = split_authors(extract_latex_command(all_tex, "author"))
    abstract = extract_environment(all_tex, "abstract")
    year = extract_year(all_tex)
    equations = extract_equations(all_tex)
    datasets = extract_named_items(all_tex, DATASET_HINTS, "dataset")
    metrics = extract_named_items(all_tex, METRIC_HINTS, "metric")
    limitations = extract_limitations(all_tex)
    tasks = extract_tasks(all_tex)
    input_formats = extract_formats(all_tex, INPUT_FORMATS)
    output_formats = extract_formats(all_tex, OUTPUT_FORMATS)

    contexts = collect_citation_contexts(tex_files)
    refs: List[Dict[str, Any]] = []
    for path in bib_files:
        refs.extend(parse_bibtex_file(path))
    for path in bbl_files:
        refs.extend(parse_bbl_file(path))
    refs = merge_refs(refs)
    for ref in refs:
        ctx = contexts.get(ref.get("citation_key", ""), {})
        ref["context"] = ctx.get("context", ref.get("context", ""))
        ref["section"] = ctx.get("section", ref.get("section", ""))
        ref["cited_in_source"] = bool(ctx)
        if not ref.get("arxiv_id"):
            ref["arxiv_id"] = extract_arxiv_id(" ".join(str(ref.get(k, "")) for k in ["raw_citation", "url", "doi"]))
    refs = [ref for ref in refs if ref.get("cited_in_source")]

    status = fetch_status
    if fetch_status == "ok" and not tex_files and not bib_files and not bbl_files:
        status = "source_unavailable"

    return {
        "arxiv_id": arxiv_id,
        "title": title,
        "authors": authors,
        "year": year,
        "abstract": clean_latex(abstract),
        "method_equations": equations,
        "related_work_citations": refs,
        "datasets": datasets,
        "metrics": metrics,
        "limitations": limitations,
        "tasks": tasks,
        "input_formats": input_formats,
        "output_formats": output_formats,
        "summary_for_survey": build_summary(title, tasks, input_formats, output_formats, datasets, metrics),
        "source_status": status,
        "source_file_layout": {
            "source_tree": str(source_tree),
            "tex_files": [str(p.relative_to(source_tree)) for p in tex_files[:100]] if source_tree.exists() else [],
            "bib_files": [str(p.relative_to(source_tree)) for p in bib_files[:100]] if source_tree.exists() else [],
            "bbl_files": [str(p.relative_to(source_tree)) for p in bbl_files[:100]] if source_tree.exists() else [],
        },
        "parse_notes": "" if status == "ok" else "arXiv source unavailable or unreadable",
    }


def extract_latex_command(text: str, name: str) -> str:
    match = re.search(r"\\%s(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}" % re.escape(name), text, re.S)
    return clean_latex(match.group(1)) if match else ""


def extract_environment(text: str, name: str) -> str:
    match = re.search(r"\\begin\{%s\}(.*?)\\end\{%s\}" % (re.escape(name), re.escape(name)), text, re.S)
    return match.group(1) if match else ""


def split_authors(text: str) -> List[str]:
    text = clean_latex(text)
    if not text:
        return []
    parts = re.split(r"\s+and\s+|\\\\|,?\s*\\and\s*", text)
    return [p.strip() for p in parts if p.strip()]


def extract_year(text: str) -> Optional[int]:
    for pattern in [r"\\date\{[^{}]*?((?:19|20)\d{2})", r"\b((?:19|20)\d{2})\b"]:
        match = re.search(pattern, text)
        if match:
            return int(match.group(1))
    return None


def extract_equations(text: str) -> List[Dict[str, str]]:
    equations = []
    for env in ["equation", "align", "gather", "multline"]:
        for match in re.finditer(r"\\begin\{%s\*?\}(.*?)\\end\{%s\*?\}" % (env, env), text, re.S):
            equations.append({"equation_tex": match.group(1).strip(), "context": nearby_text(text, match.start()), "section": nearby_section(text, match.start())})
    for match in re.finditer(r"\\\[(.*?)\\\]", text, re.S):
        equations.append({"equation_tex": match.group(1).strip(), "context": nearby_text(text, match.start()), "section": nearby_section(text, match.start())})
    return equations[:30]


def nearby_text(text: str, pos: int, window: int = 260) -> str:
    return clean_latex(text[max(0, pos - window) : min(len(text), pos + window)])


def nearby_section(text: str, pos: int) -> str:
    section = ""
    for match in re.finditer(r"\\section\*?\{([^{}]+)\}", text[:pos]):
        section = clean_latex(match.group(1))
    return section


# Hints for pulling structured fields out of a paper's source. These are
# deliberately generic; override them for your area by setting dataset_hints,
# metric_hints, input_formats, or output_formats in keywords.yaml.
DATASET_HINTS = [
    "ImageNet", "COCO", "GLUE", "SuperGLUE", "SQuAD", "WikiText", "C4",
    "The Pile", "LAION", "CIFAR", "MNIST", "LibriSpeech", "AudioSet",
    "Common Crawl", "OpenWebText", "MMLU", "HumanEval", "GSM8K",
]
METRIC_HINTS = [
    "accuracy", "F1", "F-score", "precision", "recall", "BLEU", "ROUGE",
    "perplexity", "mAP", "AUC", "RMSE", "MAE", "FID", "IS", "MOS",
    "pass@1", "exact match", "win rate",
]
INPUT_FORMATS = [
    "text", "image", "video", "audio", "speech", "tabular", "graph",
    "point cloud", "multimodal", "time series",
]
OUTPUT_FORMATS = [
    "classification", "regression", "generation", "caption", "embedding",
    "segmentation", "detection", "ranking", "answer",
]


def extract_named_items(text: str, hints: List[str], kind: str) -> List[Dict[str, str]]:
    items = []
    lowered = text.lower()
    seen = set()
    for hint in hints:
        if hint.lower() in lowered and hint.lower() not in seen:
            pos = lowered.find(hint.lower())
            seen.add(hint.lower())
            if kind == "metric":
                items.append({"name": hint, "definition": "", "task": "", "evidence": nearby_text(text, pos)})
            else:
                items.append({"name": hint, "usage": "unclear", "description": nearby_text(text, pos)})
    return items


def extract_limitations(text: str) -> List[Dict[str, str]]:
    out = []
    for match in re.finditer(r"\\section\*?\{([^{}]*(?:limitation|discussion|conclusion)[^{}]*)\}(.*?)(?=\\section|\Z)", text, re.I | re.S):
        body = clean_latex(match.group(2))[:1200]
        if body:
            out.append({"limitation": body[:400], "evidence": body, "section": clean_latex(match.group(1))})
    return out[:5]


def extract_tasks(text: str) -> List[str]:
    tasks = []
    # Generic task vocabulary. Replace with your area's tasks by setting
    # task_hints in keywords.yaml.
    candidates = {
        "classification": ["classification", "classifier"],
        "generation": ["text generation", "image generation", "generative model"],
        "question answering": ["question answering", "QA benchmark"],
        "retrieval": ["retrieval", "retrieval-augmented"],
        "fine-tuning": ["fine-tuning", "finetuning", "instruction tuning"],
        "representation learning": ["representation learning", "self-supervised"],
        "benchmarking": ["benchmark", "evaluation suite"],
    }
    low = text.lower()
    for task, needles in candidates.items():
        if any(n in low for n in needles):
            tasks.append(task)
    return tasks


def extract_formats(text: str, hints: List[str]) -> List[str]:
    low = text.lower()
    return [hint for hint in hints if hint.lower() in low]


def build_summary(title: str, tasks: List[str], input_formats: List[str], output_formats: List[str], datasets: List[Dict[str, str]], metrics: List[Dict[str, str]]) -> str:
    return "; ".join(
        part
        for part in [
            title,
            "tasks=" + ", ".join(tasks) if tasks else "",
            "inputs=" + ", ".join(input_formats) if input_formats else "",
            "outputs=" + ", ".join(output_formats) if output_formats else "",
            "datasets=" + ", ".join(d["name"] for d in datasets) if datasets else "",
            "metrics=" + ", ".join(m["name"] for m in metrics) if metrics else "",
        ]
        if part
    )


def build_note(analysis: Dict[str, Any]) -> str:
    lines = [
        f"# {analysis.get('title') or analysis.get('arxiv_id')}",
        "",
        f"- arXiv ID: {analysis.get('arxiv_id')}",
        f"- Source status: {analysis.get('source_status')}",
        f"- Tasks: {', '.join(analysis.get('tasks') or []) or 'unclear'}",
        f"- Input formats: {', '.join(analysis.get('input_formats') or []) or 'unclear'}",
        f"- Output formats: {', '.join(analysis.get('output_formats') or []) or 'unclear'}",
        "",
        "## Abstract",
        analysis.get("abstract") or "",
        "",
        "## Datasets",
    ]
    for dataset in analysis.get("datasets") or []:
        lines.append(f"- {dataset.get('name')}: {dataset.get('usage', 'unclear')}")
    lines.append("")
    lines.append("## Metrics")
    for metric in analysis.get("metrics") or []:
        lines.append(f"- {metric.get('name')}")
    lines.append("")
    lines.append("## Related Work Citations")
    for ref in (analysis.get("related_work_citations") or [])[:80]:
        lines.append(f"- {ref.get('title') or ref.get('citation_key') or 'Untitled'}")
    return "\n".join(lines).rstrip() + "\n"
