"""Tests unitarios para buscador_taller (sin llamadas reales a la red)."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

from openalex_logger import OpenAlexLogger, count_non_empty_abstracts
from openalex_search import OpenAlexSearcher
from query_utils import (
    analyze_and_normalize_query,
    build_zip_index_markdown,
    convert_to_bibtex,
    convert_to_markdown,
    extract_not_terms,
    merge_and_deduplicate_results,
)
from semantic_scholar_search import SemanticScholarSearcher


class TestQueryUtils(unittest.TestCase):
    def test_commas_outside_quotes_become_or(self):
        res = analyze_and_normalize_query('peronismo, "historia, memoria", justicialismo')
        self.assertEqual(res["normalized"], 'peronismo OR "historia, memoria" OR justicialismo')
        self.assertTrue(res["changed"])

    def test_stuck_boolean_operators_get_spaced(self):
        res = analyze_and_normalize_query("antiperonismoANDactivismo")
        self.assertEqual(res["normalized"], "antiperonismo AND activismo")

    def test_lowercase_boolean_operators_uppercased(self):
        res = analyze_and_normalize_query('peronismo and argentina or "conosur" not militar')
        self.assertEqual(res["normalized"], 'peronismo AND argentina OR "conosur" NOT militar')

    def test_adn_typo_warns_without_mutating(self):
        res = analyze_and_normalize_query('"Construcción estatal" ADN "siglo XIX"')
        self.assertTrue(any("ADN" in w for w in res["warnings"]))
        self.assertIn("ADN", res["normalized"])

    def test_unbalanced_quotes_and_parens_warn(self):
        res = analyze_and_normalize_query('("historia digital" AND (argentina')
        self.assertEqual(len(res["warnings"]), 1)
        res2 = analyze_and_normalize_query('"historia digital AND argentina')
        self.assertEqual(len(res2["warnings"]), 1)
        res_ok = analyze_and_normalize_query('("historia digital" OR "humanidades digitales") AND argentina')
        self.assertEqual(res_ok["warnings"], [])

    def test_extract_not_terms_removes_excluded_from_positive(self):
        pos, excl = extract_not_terms('(peronismo OR justicialismo) AND argentina NOT militar NOT ("guerra fría" OR golpe)')
        self.assertNotIn("militar", pos.lower())
        self.assertIn("militar", excl)
        self.assertIn("guerra fría", excl)
        self.assertIn("golpe", excl)


class TestMergeAndExporters(unittest.TestCase):
    def test_deterministic_merge_prefers_openalex_and_enriches_pdf(self):
        oa = [
            {
                "title": "Historia del peronismo",
                "author": "Juan Pérez",
                "publication": "Anuario",
                "year": 2022,
                "citations": 10,
                "doi": "10.1234/abc",
                "openalex_id": "https://openalex.org/W1",
                "open_access": False,
                "abstract": "",
                "oa_pdf_url": "",
                "oa_pdf_urls": [],
                "language": "es",
                "work_type": "article",
                "source": "OpenAlex",
            },
            {
                "title": "Solo OpenAlex",
                "author": "Ana Gómez",
                "publication": "Revista",
                "year": 2024,
                "citations": 50,
                "doi": "",
                "openalex_id": "https://openalex.org/W2",
                "open_access": True,
                "abstract": "Resumen real",
                "oa_pdf_url": "https://repo.org/w2.pdf",
                "oa_pdf_urls": ["https://repo.org/w2.pdf"],
                "language": "es",
                "work_type": "book",
                "source": "OpenAlex",
            },
        ]
        s2 = [
            {
                "title": "Historia del peronismo",
                "author": "J. Pérez",
                "publication": "Anuario",
                "year": 2022,
                "citations": 12,
                "doi": "10.1234/ABC",
                "openalex_id": "s2paper1",
                "open_access": True,
                "abstract": "Abstract recuperado de S2",
                "oa_pdf_url": "https://s2.org/abc.pdf",
                "oa_pdf_urls": ["https://s2.org/abc.pdf"],
                "language": "",
                "work_type": "article",
                "source": "Semantic Scholar",
            }
        ]
        merged = merge_and_deduplicate_results(oa, s2, sort_by="cited_by_count:desc", max_results=2)
        self.assertEqual(len(merged), 2)
        # Ordenado por citas: W2 (50) primero, W1 (10) segundo
        self.assertEqual(merged[0]["openalex_id"], "https://openalex.org/W2")
        self.assertEqual(merged[1]["openalex_id"], "https://openalex.org/W1")
        # W1 enriquecido con PDF y abstract de S2
        self.assertEqual(merged[1]["oa_pdf_url"], "https://s2.org/abc.pdf")
        self.assertEqual(merged[1]["abstract"], "Abstract recuperado de S2")
        self.assertIn("Semantic Scholar", merged[1]["source"])

    def test_max_results_strictly_enforced(self):
        oa = [{"title": f"OA {i}", "year": 2020, "citations": i, "doi": f"10.1/{i}", "source": "OpenAlex"} for i in range(10)]
        s2 = [{"title": f"S2 {i}", "year": 2021, "citations": i, "doi": f"10.2/{i}", "source": "Semantic Scholar"} for i in range(10)]
        merged = merge_and_deduplicate_results(oa, s2, max_results=10)
        self.assertEqual(len(merged), 10)

    def test_bibtex_and_markdown_export(self):
        df = pd.DataFrame([
            {
                "title": "Peronismo y cultura {política}",
                "author": "María López; Carlos Ruiz",
                "publication": "Revista de Historia",
                "year": 2023,
                "citations": 15,
                "doi": "10.5555/hist.1",
                "openalex_id": "https://openalex.org/W123",
                "open_access": True,
                "oa_pdf_url": "https://rev.org/1.pdf",
                "language": "es",
                "work_type": "book-chapter",
                "source": "OpenAlex",
                "abstract": "Texto del resumen.",
                "search_query": "peronismo",
            }
        ])
        md = convert_to_markdown(df)
        self.assertIn("## 1. Peronismo y cultura {política}", md)
        self.assertIn("https://doi.org/10.5555/hist.1", md)
        self.assertIn("Texto del resumen.", md)

        bib = convert_to_bibtex(df)
        self.assertIn("@incollection{lopez2023_001,", bib)
        self.assertIn("author = {María López and Carlos Ruiz}", bib)
        self.assertIn("booktitle = {Revista de Historia}", bib)

    def test_zip_index_markdown(self):
        log = [
            {"index": 1, "status": "downloaded", "filename": "001-Lopez-Peronismo.pdf", "year": "2023", "author": "López", "title": "Peronismo", "method": "oa_direct", "doi": "10.1/a"},
            {"index": 2, "status": "no_pdf", "title": "Cerrado", "doi": "10.1/b"},
        ]
        md = build_zip_index_markdown(log, query_label="peronismo")
        self.assertIn("001-Lopez-Peronismo.pdf", md)
        self.assertIn("oa_direct", md)
        self.assertIn("Cerrado", md)


class TestOpenAlexAndSemanticScholar(unittest.TestCase):
    def test_openalex_build_params_respects_all_filters(self):
        s = OpenAlexSearcher(mailto="test@example.com", api_key="secret")
        p = s._build_params(
            query='peronismo AND argentina',
            max_results=50,
            search_type="title_abstract",
            open_access_filter="open_access_only",
            year_from=2010,
            year_to=2025,
            sort_by="cited_by_count:desc",
            languages=["es", "pt"],
            work_types=["article", "book"],
        )
        self.assertEqual(p["sort"], "cited_by_count:desc")
        self.assertNotIn("search", p)
        self.assertIn("title_and_abstract.search:peronismo AND argentina", p["filter"])
        self.assertIn("is_oa:true", p["filter"])
        self.assertIn("publication_year:2010-2025", p["filter"])
        self.assertIn("language:es|pt", p["filter"])
        self.assertIn("type:article|book", p["filter"])
        self.assertIn("mailto:test@example.com", s.session.headers["User-Agent"])

    def test_openalex_title_only_and_general_params(self):
        s = OpenAlexSearcher()
        p_title = s._build_params(query="dante", search_type="title_only")
        self.assertIn("title.search:dante", p_title["filter"])
        p_gen = s._build_params(query="dante", search_type="general")
        self.assertEqual(p_gen["search"], "dante")

    def test_semantic_scholar_not_filtering(self):
        s2 = SemanticScholarSearcher()
        plain, excl = s2._parse_query("peronismo NOT militar")
        self.assertEqual(plain, "peronismo")
        self.assertEqual(excl, ["militar"])
        self.assertTrue(s2._matches_exclusions({"title": "Golpe militar", "abstract": ""}, excl))
        self.assertFalse(s2._matches_exclusions({"title": "Peronismo obrero", "abstract": "sindicatos"}, excl))

    def test_oa_first_pdf_download_without_doi(self):
        s = OpenAlexSearcher()
        fake_resp = MagicMock()
        fake_resp.ok = True
        fake_resp.url = "https://repo.conicet.gov.ar/paper.pdf"
        fake_resp.headers = {"content-type": "application/pdf"}
        fake_resp.content = b"%PDF-1.4 mock content"
        fake_resp.iter_content.return_value = [b"%PDF-1.4 mock content"]

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(s, "_try_get_pdf", return_value=(True, fake_resp.url, fake_resp)) as mock_get:
                stats = s.download_pdfs_from_items(
                    items=[
                        {
                            "index": 1,
                            "doi": "",
                            "title": "Historia sin DOI en repositorio",
                            "author": "Laura Méndez",
                            "year": "2024",
                            "oa_pdf_url": "https://repo.conicet.gov.ar/paper.pdf",
                            "oa_pdf_urls": ["https://repo.conicet.gov.ar/paper.pdf"],
                        }
                    ],
                    output_dir=tmpdir,
                    max_workers=1,
                )
                self.assertEqual(stats["downloaded"], 1)
                self.assertEqual(stats["methods"], {"oa_direct": 1})
                self.assertTrue(os.path.exists(stats["log"][0]["file_path"]))
                self.assertGreaterEqual(mock_get.call_count, 1)


class TestLoggerAccuracy(unittest.TestCase):
    def test_non_empty_abstract_count_ignores_empty_strings(self):
        df = pd.DataFrame({
            "abstract": ["Resumen válido", "", "   ", None],
            "open_access": [True, False, True, False],
            "citations": [10, 0, 2, 0],
        })
        self.assertEqual(count_non_empty_abstracts(df), 1)
        logger = OpenAlexLogger(enabled=False)
        row = logger.build_row("test", {"search_type": "title_abstract"}, df, session_id="abc123")
        self.assertEqual(len(row), 18)
        self.assertEqual(row[9], 4)   # total_found
        self.assertEqual(row[10], 1)  # with_abstract (REAL, not 3 or 4!)
        self.assertEqual(row[11], 2)  # open_access_count

    def test_logger_handles_zero_results(self):
        logger = OpenAlexLogger(enabled=False)
        row = logger.build_row("query sin nada", {"search_type": "title_only"}, pd.DataFrame(), session_id="abc123")
        self.assertEqual(len(row), 18)
        self.assertEqual(row[9], 0)
        self.assertEqual(row[10], 0)
        self.assertEqual(row[12], 0.0)


if __name__ == "__main__":
    unittest.main()
