"""Offline tests. No network, no cached corpus, safe to run anywhere.

These cover the parts where a silent bug is expensive: id extraction (a wrong
id becomes a fabricated citation), config parsing (a misread config produces a
wrong corpus), and relevance classification (which decides what gets crawled).
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bfs_related_work.citation_extractor import parse_bibtex_file
from bfs_related_work.config import config_path, resolve_workspace
from bfs_related_work.database import Database
from bfs_related_work.paper_store import PaperStore
from bfs_related_work.queue_manager import QueueManager
from bfs_related_work.relevance import classify_relevance
from bfs_related_work.scorer import score_analysis
from bfs_related_work.source_reader import analyze_paper_source
from bfs_related_work.utils import (
    extract_arxiv_id,
    is_generic_title,
    load_yamlish,
    normalize_arxiv_id,
    normalize_title,
)

CONFIGS = Path(__file__).resolve().parent.parent / "configs"


class ArxivIdTests(unittest.TestCase):
    def test_normalization(self) -> None:
        self.assertEqual(normalize_arxiv_id("arXiv:2402.01591v2"), "2402.01591")
        self.assertEqual(normalize_arxiv_id("https://arxiv.org/abs/2010.15306"), "2010.15306")
        self.assertEqual(normalize_arxiv_id("https://arxiv.org/pdf/1807.00129.pdf"), "1807.00129")
        self.assertEqual(extract_arxiv_id("see arXiv:1807.00129 for details"), "1807.00129")

    def test_publisher_doi_is_not_read_as_an_arxiv_id(self) -> None:
        # The tail of an IEEE DOI matches the new-style arXiv pattern:
        # 10.1109/TASL.2009.2023644 -> "2009.20236", an id no paper owns.
        # Unhandled, every citation to a non-arXiv paper becomes a fabricated
        # arXiv reference.
        self.assertEqual(extract_arxiv_id("doi = {10.1109/TASL.2009.2023644}"), "")
        self.assertEqual(extract_arxiv_id("10.1109/ICASSP.2007.366631"), "")
        self.assertEqual(extract_arxiv_id("10.1109/ICDSP.2009.5201259"), "")

    def test_arxiv_own_doi_prefix_still_yields_an_id(self) -> None:
        # 10.48550 is arXiv's own prefix; there the embedded id is the real one.
        self.assertEqual(extract_arxiv_id("10.48550/arXiv.2506.00934"), "2506.00934")
        self.assertEqual(extract_arxiv_id("10.48550/ARXIV.2101.02919"), "2101.02919")

    def test_genuine_eprint_beats_a_publisher_doi(self) -> None:
        self.assertEqual(
            extract_arxiv_id("doi={10.1109/TASL.2010.2042128}, eprint={2010.20421}"),
            "2010.20421",
        )

    def test_old_style_ids(self) -> None:
        self.assertEqual(extract_arxiv_id("cs.SD/0701001"), "cs.SD/0701001")


class TitleTests(unittest.TestCase):
    def test_normalize_strips_latex(self) -> None:
        self.assertEqual(
            normalize_title(r"\textbf{Deep} Learning for $x^2$ Audio"),
            "deep learning for x 2 audio",
        )

    def test_generic_title_detection(self) -> None:
        self.assertTrue(is_generic_title("Introduction"))
        self.assertTrue(is_generic_title(""))
        self.assertFalse(is_generic_title("Low-Rank Adaptation of Large Language Models"))


class ConfigTests(unittest.TestCase):
    def test_bundled_examples_parse(self) -> None:
        for name in ("seeds", "keywords", "scope", "resolver",
                     "manual_resolutions", "features"):
            with self.subTest(config=name):
                data = load_yamlish(CONFIGS / f"{name}.example.yaml")
                self.assertIsInstance(data, dict)
                self.assertTrue(data, f"{name}.example.yaml parsed empty")

    def test_seeds_shape(self) -> None:
        data = load_yamlish(CONFIGS / "seeds.example.yaml")
        self.assertIn("seeds", data)
        self.assertGreaterEqual(len(data["seeds"]), 3)
        for seed in data["seeds"]:
            self.assertIn("arxiv_id", seed)
            self.assertEqual(normalize_arxiv_id(seed["arxiv_id"]), seed["arxiv_id"])

    def test_keyword_lists_present(self) -> None:
        data = load_yamlish(CONFIGS / "keywords.example.yaml")
        for key in ("strong", "medium", "negative"):
            self.assertTrue(data.get(key), f"{key} list is empty")

    def test_workspace_resolution_prefers_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(resolve_workspace(td), Path(td).resolve())

    def test_config_path_falls_back_to_bundled_example(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            found = config_path(Path(td), "seeds.yaml")
            self.assertTrue(found.exists(), "no config found for an empty workspace")


class RelevanceTests(unittest.TestCase):
    KEYWORDS = {
        "strong": ["low-rank adaptation", "lora"],
        "medium": ["fine-tuning", "large language model"],
        "negative": ["protein folding"],
    }

    def classify(self, title: str, abstract: str = "", score: float = 0.0):
        return classify_relevance(
            {"title": title, "abstract": abstract}, score, self.KEYWORDS
        )

    def test_strong_plus_medium_is_core(self) -> None:
        result = self.classify("LoRA for large language model fine-tuning")
        self.assertEqual(result["category"], "core")

    def test_strong_alone(self) -> None:
        self.assertEqual(self.classify("Low-Rank Adaptation revisited")["category"], "strong")

    def test_several_medium_terms_are_supporting(self) -> None:
        result = self.classify("Fine-tuning a large language model")
        self.assertEqual(result["category"], "supporting")

    def test_negative_terms_mark_off_topic(self) -> None:
        result = self.classify("Protein folding with deep networks")
        self.assertEqual(result["category"], "off_topic")
        self.assertEqual(result["score"], 0.0)

    def test_strong_evidence_overrides_a_negative_term(self) -> None:
        # A paper applying LoRA to protein folding is still in scope for a
        # LoRA review; only unopposed negatives should exclude.
        result = self.classify("LoRA for protein folding models")
        self.assertNotEqual(result["category"], "off_topic")

    def test_no_match_is_uncertain(self) -> None:
        self.assertEqual(self.classify("A study of ancient pottery")["category"], "uncertain")

    def test_missing_keywords_does_not_silently_accept(self) -> None:
        result = classify_relevance({"title": "LoRA"}, 0.0, None)
        self.assertEqual(result["category"], "uncertain")

    def test_word_boundaries_are_respected(self) -> None:
        # "lora" must not match inside "florid".
        self.assertEqual(self.classify("A florid account of nothing")["category"], "uncertain")

    def test_hyphenation_variants_match(self) -> None:
        # Titles hyphenate freely. Requiring an exact match missed most of
        # them: "Prefix-Tuning" did not match the term "prefix tuning", so a
        # seed paper was classified as barely relevant to its own topic.
        keywords = {"strong": ["prefix tuning", "low-rank adaptation"],
                    "medium": ["fine-tuning"], "negative": []}
        for title in ("Prefix-Tuning: Optimizing Continuous Prompts",
                      "prefix tuning for generation",
                      "PrefixTuning revisited"):
            with self.subTest(title=title):
                result = classify_relevance({"title": title, "abstract": ""}, 0.0, keywords)
                self.assertIn(result["category"], {"core", "strong"})
        # Separator flexibility must not erase word boundaries.
        spurious = classify_relevance(
            {"title": "a low rank method", "abstract": ""}, 0.0, keywords
        )
        self.assertEqual(spurious["category"], "uncertain")

    def test_finetuning_spelling_variants(self) -> None:
        keywords = {"strong": [], "medium": ["fine-tuning"], "negative": []}
        for title in ("fine-tuning", "fine tuning", "finetuning"):
            with self.subTest(title=title):
                result = classify_relevance({"title": title, "abstract": ""}, 0.0, keywords)
                self.assertNotEqual(result["category"], "uncertain")

    def test_scorer_weights(self) -> None:
        analysis = {"title": "LoRA", "abstract": "fine-tuning"}
        self.assertGreater(score_analysis(analysis, self.KEYWORDS), 0.0)
        off = {"title": "protein folding", "abstract": ""}
        self.assertLess(score_analysis(off, self.KEYWORDS), 0.0)


class SourceParsingTests(unittest.TestCase):
    def test_bibtex_parsing_and_source_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paper_dir = Path(td)
            source = paper_dir / "source" / "pkg"
            source.mkdir(parents=True)
            (source / "main.tex").write_text(
                r"""
                \title{A Test Paper on Adapters}
                \author{Alice Smith and Bob Chen}
                \begin{abstract}We study fine-tuning with adapters on GLUE.\end{abstract}
                \section{Related Work}
                We compare against prior work~\cite{lora2021}.
                \section{Limitations}
                The study is limited to English benchmarks.
                """,
                encoding="utf-8",
            )
            (source / "refs.bib").write_text(
                """
                @article{lora2021,
                  title = {LoRA: Low-Rank Adaptation of Large Language Models},
                  author = {Hu, Edward and Shen, Yelong},
                  year = {2021},
                  eprint = {2106.09685},
                  archivePrefix = {arXiv}
                }
                @inproceedings{ieee2010,
                  title = {A Published Paper With No arXiv Version},
                  author = {Someone, A.},
                  booktitle = {Proc. Something},
                  year = {2010},
                  doi = {10.1109/TASL.2010.2042128}
                }
                """,
                encoding="utf-8",
            )

            refs = parse_bibtex_file(source / "refs.bib")
            by_key = {r["citation_key"]: r for r in refs}
            self.assertEqual(by_key["lora2021"]["arxiv_id"], "2106.09685")
            # The DOI-only entry must not acquire a phantom id.
            self.assertEqual(by_key["ieee2010"]["arxiv_id"], "")

            analysis = analyze_paper_source("2106.09685", paper_dir)
            self.assertIn("adapters", (analysis.get("title") or "").lower())
            self.assertIn("fine-tuning", (analysis.get("abstract") or "").lower())
            self.assertEqual(analysis.get("arxiv_id"), "2106.09685")
            # GLUE is in the generic dataset hints, so extraction should find it.
            self.assertIn("GLUE", [d.get("name") for d in analysis.get("datasets") or []])


class StorageTests(unittest.TestCase):
    def test_queue_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            queue = QueueManager(Path(td) / "queue.jsonl")
            queue.initialize([{"arxiv_id": "2106.09685", "alias": "LoRA"}], resume=False)
            item = queue.pop()
            self.assertIsNotNone(item)
            self.assertEqual(item.get("arxiv_id"), "2106.09685")

    def test_database_and_store_layout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            database = Database(root / "papers.db")
            database.close()
            self.assertTrue((root / "papers.db").exists())

            store = PaperStore(root)
            paper_dir = store.arxiv_dir("2106.09685")
            self.assertTrue(paper_dir.is_dir())
            self.assertEqual(paper_dir.parent.name, "arxiv")


if __name__ == "__main__":
    unittest.main()
