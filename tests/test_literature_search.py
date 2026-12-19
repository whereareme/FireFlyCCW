"""Literature providers, writing integration and UI; no live HTTP requests."""

import io
import json
import threading
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlsplit

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

from fireflyccw.settings import SettingsBridge, SettingsWorker
from fireflyccw.writing.literature_settings import DEFAULTS, LITERATURE_SETTINGS_PATH, LiteratureSettings
from fireflyccw.writing.literature import (
    BOUNDARY, LITERATURE_CANCELLED, MAX_LITERATURE_OUTPUT, execute_citation_verify,
    execute_literature_search, format_bibtex, format_gbt7714, format_ieee,
    literature_tools, lookup_crossref, reconstruct_abstract, search_arxiv,
    search_openalex, search_semantic_scholar,
)

ROOT = Path(__file__).resolve().parents[1]
SECRET = "sk-literature-secret+/123"
ENV_SECRET = "sk-env-literature-private"
TITLE = "Model predictive control for autonomous vehicles"
DOI = "10.1109/TAC.2024.123"


def response(value):
    return io.BytesIO(json.dumps(value).encode("utf-8"))


def config(**values):
    return LiteratureSettings.updated(DEFAULTS, values)


def oa(**values):
    return {
        "id": "https://openalex.org/W1", "title": TITLE, "doi": f"https://doi.org/{DOI}",
        "publication_year": 2024, "type": "article", "cited_by_count": 42,
        "authorships": [{"author": {"display_name": "Alice Smith"}}, {"author": {"display_name": "Bob Jones"}}],
        "primary_location": {"source": {"display_name": "IEEE TAC"}, "pdf_url": "https://example.org/paper.pdf"},
        "open_access": {"oa_url": "https://example.org/oa.pdf"},
        "biblio": {"volume": "69", "issue": "2", "first_page": "100", "last_page": "110"},
        "abstract_inverted_index": {"control": [2], "We": [0], "study": [1]},
        **values,
    }


def cr(**values):
    return {
        "DOI": DOI, "title": [TITLE], "type": "journal-article",
        "author": [{"given": "Alice", "family": "Smith"}, {"given": "Bob", "family": "Jones"}],
        "published-print": {"date-parts": [[2024, 1]]}, "container-title": ["IEEE TAC"],
        "volume": "69", "issue": "2", "page": "100-110",
        "URL": f"https://doi.org/{DOI}", "is-referenced-by-count": 42, **values,
    }


def atom(year=2024, identifier="2401.12345v2"):
    return f'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry><id>https://arxiv.org/abs/{identifier}</id><title> Model predictive
      control </title><published>{year}-01-03T00:00:00Z</published>
      <summary> We study control. </summary><author><name>Alice Smith</name></author>
      <link title="pdf" type="application/pdf" href="https://arxiv.org/pdf/{identifier}"/>
      <arxiv:doi>{DOI}</arxiv:doi></entry></feed>'''.encode("utf-8")


class LiteratureSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / ".fireflycw" / "literature-settings.json"
        self.settings = LiteratureSettings(self.path, {})

    def test_defaults_and_path(self):
        self.assertEqual(LITERATURE_SETTINGS_PATH, ROOT / ".fireflycw/literature-settings.json")
        self.assertEqual(self.settings.effective_config(), DEFAULTS)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.settings.snapshot(), {
            "enabled": True, "source": "auto",
            "openalex": {"has_key": False, "key_source": "none"},
            "semantic_scholar": {"has_key": False, "key_source": "none"},
            "crossref": {"mailto": "", "mailto_source": "none"},
            "easyscholar": {"has_key": False, "key_source": "none", "auto_lookup": True},
        })

    def test_env_fallback_and_source_only_before_file_exists(self):
        env = {"FIREFLY_LITERATURE_SOURCE": "  SEMANTIC_SCHOLAR ",
               "OPENALEX_API_KEY": f" {ENV_SECRET} ", "SEMANTIC_SCHOLAR_API_KEY": ENV_SECRET,
               "CROSSREF_MAILTO": " reader@example.org "}
        store = LiteratureSettings(self.path, env)
        self.assertEqual(store.data["source"], "semantic_scholar")
        for provider in ("openalex", "semantic_scholar"):
            self.assertEqual(store.effective_config()[provider]["api_key"], ENV_SECRET)
            self.assertEqual(store.snapshot()[provider]["key_source"], "env")
        self.assertEqual(store.snapshot()["crossref"], {"mailto": "reader@example.org", "mailto_source": "env"})
        self.assertNotIn(ENV_SECRET, json.dumps(store.snapshot()))
        store.save({"source": "arxiv", "openalex": {"api_key": SECRET}})
        restored = LiteratureSettings(self.path, env)
        self.assertEqual(restored.snapshot()["source"], "arxiv")
        self.assertEqual(restored.snapshot()["openalex"]["key_source"], "saved")
        self.assertNotIn(SECRET, json.dumps(restored.snapshot()))
        self.assertNotIn(ENV_SECRET, self.path.read_text(encoding="utf-8"))

    def test_invalid_env_email_ignored_and_invalid_source_defaults(self):
        for value in ("broken", "bad\n@example.org", 1, None):
            store = LiteratureSettings(self.path, {"CROSSREF_MAILTO": value, "FIREFLY_LITERATURE_SOURCE": "unknown"})
            self.assertEqual(store.snapshot()["crossref"]["mailto"], "")
            self.assertEqual(store.data["source"], "auto")

    def test_preserve_blank_omitted_clear_keys_and_unsaved_overrides(self):
        for provider in ("openalex", "semantic_scholar"):
            self.settings.save({provider: {"api_key": f" {SECRET} "}})
            self.settings.save({provider: {"api_key": "   "}})
            self.settings.save({provider: {}})
            self.settings.save({})
            self.assertEqual(self.settings.data[provider]["api_key"], SECRET)
            before = self.path.read_bytes()
            effective = self.settings.effective_config({provider: {"api_key": ENV_SECRET}, "enabled": False})
            self.assertEqual(effective[provider]["api_key"], ENV_SECRET)
            self.assertFalse(effective["enabled"])
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(self.settings.data[provider]["api_key"], SECRET)
            self.settings.save({provider: {"clear_key": True, "api_key": ENV_SECRET}})
            self.assertEqual(self.settings.data[provider]["api_key"], "")

    def test_clear_saved_key_reveals_env_fallback(self):
        self.settings.environ = {"OPENALEX_API_KEY": ENV_SECRET}
        self.settings.save({"openalex": {"api_key": SECRET}})
        self.settings.save({"openalex": {"clear_key": True}})
        self.assertEqual(self.settings.effective_config()["openalex"]["api_key"], ENV_SECRET)
        self.assertEqual(self.settings.snapshot()["openalex"]["key_source"], "env")

    def test_atomic_save_failure_retains_file_and_memory(self):
        self.settings.save({"source": "arxiv"})
        original = self.path.read_bytes()
        with patch("fireflyccw.writing.literature_settings.os.replace", side_effect=OSError("unwritable")) as replace:
            with self.assertRaises(OSError):
                self.settings.save({"source": "openalex"})
            temporary, destination = replace.call_args.args
            self.assertEqual(Path(temporary).parent, self.path.parent)
            self.assertEqual(destination, self.path)
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(self.settings.data["source"], "arxiv")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_concurrent_instances_preserve_disjoint_updates(self):
        first = LiteratureSettings(self.path, {})
        second = LiteratureSettings(self.path, {})
        first_saved = threading.Event()
        errors = []

        def save_first():
            try:
                first.save({"source": "arxiv"})
            except Exception as error:
                errors.append(error)
            finally:
                first_saved.set()

        def save_second():
            try:
                if not first_saved.wait(5):
                    raise AssertionError("first save did not finish")
                second.save({"crossref": {"mailto": "reader@example.org"}})
            except Exception as error:
                errors.append(error)

        workers = [
            threading.Thread(target=save_first),
            threading.Thread(target=save_second),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(errors, [])
        restored = LiteratureSettings(self.path, {})
        self.assertEqual(restored.data["source"], "arxiv")
        self.assertEqual(restored.data["crossref"]["mailto"], "reader@example.org")

    def test_email_validation_and_clear(self):
        self.settings.save({"crossref": {"mailto": " user@example.org "}})
        self.assertEqual(self.settings.snapshot()["crossref"], {"mailto": "user@example.org", "mailto_source": "saved"})
        for value in (None, 1, "a@b", "a b@example.org", "a@@b.org", "a\n@example.org", "a"*315+"@b.org"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.settings.save({"crossref": {"mailto": value}})
        self.settings.save({"crossref": {"mailto": ""}})
        self.assertEqual(self.settings.snapshot()["crossref"]["mailto_source"], "none")

    def test_strict_validation_and_sanitized_errors(self):
        invalid = [None, [], {"version": True}, {"version": 2}, {"enabled": 1}, {"enabled": "true"},
                   {"source": []}, {"source": "OPENALEX"}, {"crossref": []},
                   {"openalex": None}, {"semantic_scholar": "bad"}]
        for provider in ("openalex", "semantic_scholar"):
            invalid += [{provider: {"api_key": value}} for value in (1, None, SECRET+"\n", "x"*8193)]
            invalid += [{provider: {"clear_key": value}} for value in (1, None, "true")]
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(ValueError) as error:
                self.settings.save(payload)
            self.assertNotIn(SECRET, str(error.exception))
        self.assertFalse(self.path.exists())
        self.path.parent.mkdir()
        self.path.write_text('{"openalex": {"api_key": 123}}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "本地文献配置"):
            LiteratureSettings(self.path, {})


class LiteratureProviderTests(unittest.TestCase):
    def setUp(self):
        self.patcher = patch("fireflyccw.writing.literature.urlopen")
        self.urlopen = self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def params(self):
        request = self.urlopen.call_args.args[0]
        return request, parse_qs(urlsplit(request.full_url).query)

    def test_reconstruct_abstract(self):
        self.assertEqual(reconstruct_abstract({"control": [2, 4], "We": [0], "study": [1], "and": [3]}),
                         "We study control and control")
        self.assertEqual(reconstruct_abstract(None), "")
        self.assertEqual(reconstruct_abstract({"bad": "text", "valid": [1, -1, "2"]}), "valid")

    def test_openalex_schema_filters_sort_limit_and_key(self):
        work = oa()
        work["primary_location"]["source"]["issn_l"] = "0018-9286"
        self.urlopen.return_value = response({"results": [work]})
        paper = search_openalex("control", api_key=SECRET, year_from=2020, year_to=2025, limit=30, sort="cited_by")[0]
        request, params = self.params()
        self.assertEqual(params["per-page"], ["25"])
        self.assertEqual(params["api_key"], [SECRET])
        self.assertEqual(params["filter"], ["from_publication_date:2020-01-01,to_publication_date:2025-12-31"])
        self.assertNotIn("sort", params)
        self.assertIn("abstract_inverted_index", params["select"][0])
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(request.get_header("User-agent"), "FireFlyCCW/0.1 (academic literature search)")
        self.assertEqual(paper, {
            "title": TITLE, "authors": ["Alice Smith", "Bob Jones"], "year": 2024, "venue": "IEEE TAC",
            "volume": "69", "issue": "2", "pages": "100-110", "work_type": "journal", "doi": DOI, "issn": "0018-9286",
            "arxiv_id": "", "cited_by": 42, "url": "https://openalex.org/W1", "pdf_url": "https://example.org/oa.pdf",
            "abstract": "We study control", "tldr": "", "source": "openalex",
        })

    def test_journal_scope_filters_and_balances_without_relaxing_to_other_sources(self):
        def work(number, issn):
            return oa(doi=f"10.1234/{number}", title=f"Paper {number}",
                      primary_location={"source": {"display_name": "Venue", "issn": [issn]}})

        self.urlopen.return_value = response({"results": [
            work(1, "0016-7061"), work(2, "0016-7061"), work(3, "9999-0000"), work(4, "0341-8162"),
        ]})
        query = '(thermokarst OR "thaw slump") AND carbon'
        with patch("fireflyccw.writing.journal_metrics_db.lookup_local_journal", return_value=None):
            result = execute_literature_search(query, config=config(), limit=2, year_from=2019,
                                               journals=["0016-7061", "0341-8162"], title_abstract=True)
        self.assertEqual([p["doi"] for p in result["results"]], ["10.1234/1", "10.1234/4"])
        self.assertEqual(self.params()[1]["filter"], [
            f"title_and_abstract.search:{query},primary_location.source.issn:0016-7061|0341-8162,from_publication_date:2019-01-01"])
        self.urlopen.assert_called_once()
        self.urlopen.reset_mock()
        self.urlopen.return_value = response({"results": []})
        with patch("fireflyccw.writing.journal_metrics_db.lookup_local_journal", return_value=None):
            empty = execute_literature_search(query, config=config(), journals=["Unknown Journal"])
        self.assertIn("未能确定期刊", empty["message"])
        self.assertFalse(empty["results"])
        self.urlopen.assert_called_once()
        self.assertIn("/sources?", self.params()[0].full_url)

    def test_combined_search_merges_dois_and_survives_rate_limits(self):
        second = {"data": [
            {"title": TITLE, "externalIds": {"DOI": DOI.lower()}, "abstract": "Additional abstract"},
            {"title": "Another paper", "externalIds": {"DOI": "10.1234/another"}},
        ]}
        self.urlopen.side_effect = [response({"results": [oa(abstract_inverted_index={})]}), response(second)]
        result = execute_literature_search("control", config=config(source="combined"))
        self.assertEqual([p["doi"] for p in result["results"]], [DOI, "10.1234/another"])
        self.assertEqual(result["results"][0]["abstract"], "Additional abstract")
        self.urlopen.side_effect = [response({"results": [oa()]}), HTTPError("s2", 429, SECRET, {}, None)]
        result = execute_literature_search("control", config=config(), source="combined")
        self.assertTrue(result["ok"])
        self.assertIn("限流", result["message"])
        self.assertNotIn(SECRET, str(result))

    def test_openalex_types_keyless_date_and_pdf_fallback(self):
        for typ, expected in (("article", "journal"), ("review", "journal"),
                              ("proceedings-article", "conference"), ("conference-paper", "conference"),
                              ("preprint", "preprint"), ("book", "other")):
            self.urlopen.return_value = response({"results": [oa(type=typ, open_access=None)]})
            paper = search_openalex("control", sort="date", limit=0)[0]
            self.assertEqual(paper["work_type"], expected)
            self.assertEqual(paper["pdf_url"], "https://example.org/paper.pdf")
            _, params = self.params()
            self.assertNotIn("api_key", params)
            self.assertNotIn("sort", params)
            self.assertEqual(params["per-page"], ["15"])
        self.urlopen.return_value = response({"results": [oa(primary_location={
            "source": {"display_name": "arXiv"}, "landing_page_url": "https://arxiv.org/abs/cs/0123456",
        }, abstract_inverted_index={"x"*800: [0]})]})
        paper = search_openalex("control")[0]
        self.assertEqual(paper["work_type"], "preprint")
        self.assertEqual(paper["arxiv_id"], "cs/0123456")
        self.assertEqual(len(paper["abstract"]), 700)
        self.assertNotIn("sort", self.params()[1])

    def test_openalex_local_reranking_stable_missing_values_pool_and_single_request(self):
        for sort, field, values in (
            ("cited_by", "cited_by_count", [None, 0, 20, 20, 5]),
            ("date", "publication_year", [None, 2020, 2025, 2025, 2021]),
        ):
            candidates = [oa(title=title, **{field: value}) for title, value in zip("ABCDE", values)]
            for limit, pool in ((0, 15), (2, 15), (5, 20), (10, 25), (30, 25)):
                with self.subTest(sort=sort, limit=limit):
                    self.urlopen.reset_mock()
                    self.urlopen.return_value = response({"results": candidates})
                    papers = search_openalex("model predictive control", sort=sort, limit=limit)
                    self.urlopen.assert_called_once()
                    params = self.params()[1]
                    self.assertNotIn("sort", params)
                    self.assertEqual(params["per-page"], [str(pool)])
                    self.assertEqual(params["search"], ["model predictive control"])
                    self.assertEqual([p["title"] for p in papers], list("CDEBA")[:max(1, min(10, limit))])

    def test_openalex_relevance_preserves_order_and_requested_pool_size(self):
        self.urlopen.return_value = response({"results": [
            oa(title="Most relevant", cited_by_count=0, publication_year=2020),
            oa(title="Next relevant", cited_by_count=100, publication_year=2025),
            oa(title="Third relevant", cited_by_count=200, publication_year=2026),
        ]})
        papers = search_openalex("control", limit=2)
        self.urlopen.assert_called_once()
        self.assertEqual(self.params()[1]["per-page"], ["2"])
        self.assertNotIn("sort", self.params()[1])
        self.assertEqual([p["title"] for p in papers], ["Most relevant", "Next relevant"])

    def test_error_redaction_at_http_and_executor_boundaries(self):
        for error in (HTTPError(f"https://api.openalex.org/works?api_key={SECRET}", 401, SECRET, {}, None),
                      HTTPError("secret-url", 429, SECRET, {}, None), URLError(SECRET), RuntimeError(SECRET),
                      TimeoutError(SECRET)):
            self.urlopen.side_effect = error
            with self.assertRaises(ValueError) as caught:
                search_openalex("control", api_key=SECRET)
            self.assertNotIn(SECRET, str(caught.exception))
            self.assertNotIn("api_key=", str(caught.exception))
            result = execute_literature_search("control", config=config(source="openalex", openalex={"api_key": SECRET}))
            self.assertFalse(result["ok"])
            self.assertNotIn(SECRET, json.dumps(result))
            self.assertNotIn("secret-url", json.dumps(result))

    def test_semantic_headers_fields_year_and_normalization(self):
        self.urlopen.return_value = response({"data": [{
            "title": TITLE, "authors": [{"name": "Alice Smith"}], "year": 2024, "venue": "ACC",
            "publicationTypes": ["Conference"], "citationCount": 12,
            "externalIds": {"DOI": f"doi:{DOI}", "ArXiv": "2401.12345"},
            "openAccessPdf": {"url": "https://example.org/pdf"}, "url": "https://www.semanticscholar.org/paper/123",
            "abstract": "  Evidence.  ", "tldr": {"text": "Summary"},
        }]})
        paper = search_semantic_scholar("MPC", api_key=SECRET, year_from=2020)[0]
        request, params = self.params()
        self.assertEqual(request.get_header("X-api-key"), SECRET)
        self.assertEqual(params["year"], ["2020-"])
        self.assertEqual(paper["doi"], DOI)
        self.assertEqual(paper["arxiv_id"], "2401.12345")
        self.assertEqual(paper["tldr"], "Summary")
        self.assertEqual(paper["work_type"], "conference")
        self.assertEqual(paper["abstract"], "Evidence.")
        self.assertEqual(paper["cited_by"], 12)
        self.assertIn("externalIds", params["fields"][0])
        self.urlopen.return_value = response({"data": [{"title": TITLE, "abstract": None, "tldr": None}]})
        paper = search_semantic_scholar("MPC", year_to=2025, limit=99)[0]
        request, params = self.params()
        self.assertIsNone(request.get_header("X-api-key"))
        self.assertEqual(params["year"], ["-2025"])
        self.assertEqual(params["limit"], ["10"])
        self.assertEqual(paper["abstract"], "")
        self.assertEqual(paper["work_type"], "other")

    def test_arxiv_xml_namespaces_ids_pdf_year_filter_and_sort(self):
        self.urlopen.return_value = io.BytesIO(atom(identifier="cs/0123456v2"))
        paper = search_arxiv("control", year_from=2020, year_to=2025, limit=3, sort="date")[0]
        self.assertEqual(paper["title"], "Model predictive control")
        self.assertEqual(paper["authors"], ["Alice Smith"])
        self.assertEqual(paper["doi"], DOI)
        self.assertEqual(paper["arxiv_id"], "cs/0123456v2")
        self.assertEqual(paper["pdf_url"], "https://arxiv.org/pdf/cs/0123456v2")
        self.assertEqual(paper["work_type"], "preprint")
        self.assertEqual(paper["venue"], "arXiv")
        params = self.params()[1]
        self.assertEqual(params["max_results"], ["6"])
        self.assertEqual(params["sortBy"], ["submittedDate"])
        self.assertEqual(params["search_query"], ["all:control"])
        self.urlopen.return_value = io.BytesIO(atom(year=2019))
        self.assertEqual(search_arxiv("control", year_from=2020), [])
        self.urlopen.return_value = io.BytesIO(atom(year=2026))
        self.assertEqual(search_arxiv("control", year_to=2025), [])
        self.urlopen.return_value = io.BytesIO(atom())
        search_arxiv("control", limit=2)
        self.assertEqual(self.params()[1]["max_results"], ["2"])

    def test_crossref_doi_prefixes_mailto_and_year_precedence(self):
        for prefix in ("https://doi.org/", "http://dx.doi.org/", "doi:", ""):
            self.urlopen.return_value = response({"message": cr()})
            paper = lookup_crossref(doi=prefix+DOI, mailto="reader@example.org")
            request, params = self.params()
            self.assertIn("/works/"+quote(DOI, safe=""), request.full_url)
            self.assertEqual(params["mailto"], ["reader@example.org"])
            self.assertEqual(request.get_header("User-agent"), "FireFlyCCW/0.1 (mailto:reader@example.org)")
            self.assertEqual(paper["doi"], DOI)
            self.assertEqual(paper["year"], 2024)
            self.assertEqual(paper["pages"], "100-110")
        self.urlopen.return_value = response({"message": {"items": [cr(**{
            "published-print": {"date-parts": [[]]}, "published-online": {"date-parts": [[2023]]},
            "type": "proceedings-article",
        })]}})
        paper = lookup_crossref(title=TITLE, author="Smith")[0]
        _, params = self.params()
        self.assertEqual(params["query.title"], [TITLE])
        self.assertEqual(params["query.author"], ["Smith"])
        self.assertEqual(params["rows"], ["5"])
        self.assertEqual(paper["year"], 2023)
        self.assertEqual(paper["work_type"], "conference")

    def test_verify_exact_doi_and_best_title_candidate(self):
        self.urlopen.return_value = response({"message": cr()})
        result = execute_citation_verify(doi=DOI.lower(), config=config())
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "verified")
        self.assertEqual(set(result["citations"]), {"gbt7714", "ieee", "bibtex"})
        self.urlopen.return_value = response({"message": {"items": [cr(title=["An unrelated topic"]), cr(title=[TITLE.upper()])]}})
        result = execute_citation_verify(title=TITLE, year=2025, config=config())
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["paper"]["title"], TITLE.upper())

    def test_verify_partial_unverified_year_mismatch_and_missing_year(self):
        cases = [
            ("Model predictive control for robotic systems", 2024, "partial"),
            (TITLE, 2010, "partial"),
            (TITLE, None, "partial"),
        ]
        for title, candidate_year, status in cases:
            item = cr(title=[title], **{"published-print": {"date-parts": [[candidate_year]]}})
            self.urlopen.return_value = response({"message": {"items": [item]}})
            result = execute_citation_verify(title=TITLE, year=2024, config=config())
            self.assertEqual(result["status"], status)
            self.assertIn("核对", result["message"])
        self.urlopen.side_effect = [
            response({"message": {"items": [cr(title=["Quantum chemistry"])]}}),
            response({"results": [oa(title="Marine biology")]}),
        ]
        result = execute_citation_verify(title=TITLE, config=config())
        self.assertEqual(result["status"], "unverified")
        self.assertFalse(result["ok"])
        self.assertEqual(result["citations"], {})

    def test_verify_openalex_doi_fallback_uses_saved_key_and_safe_url(self):
        self.urlopen.side_effect = [
            HTTPError("crossref", 404, SECRET, {}, None), response(oa(type="preprint")),
        ]
        result = execute_citation_verify(doi=DOI, config=config(openalex={"api_key": SECRET}))
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["is_preprint"])
        self.assertIn("[Preprint]", result["message"])
        request, params = self.params()
        self.assertTrue(request.full_url.startswith("https://api.openalex.org/works/https://doi.org/"+quote(DOI, safe="")))
        self.assertEqual(params["api_key"], [SECRET])
        self.assertEqual([a["source"] for a in result["attempts"]], ["crossref", "openalex"])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_verify_title_fallback_empty_and_failure_status(self):
        self.urlopen.side_effect = [response({"message": {"items": []}}), response({"results": [oa()]})]
        result = execute_citation_verify(title=TITLE, config=config())
        self.assertEqual(result["status"], "verified")
        self.urlopen.side_effect = [response({"message": {"items": []}}), response({"results": []})]
        self.assertEqual(execute_citation_verify(title=TITLE, config=config())["status"], "unverified")
        self.urlopen.side_effect = URLError(SECRET)
        result = execute_citation_verify(doi=DOI, config=config(openalex={"api_key": SECRET}))
        self.assertEqual(result["status"], "error")
        self.assertNotIn(SECRET, json.dumps(result))

    def test_citation_formats_journal_conference_preprint_and_escaping(self):
        self.urlopen.return_value = response({"message": cr()})
        paper = lookup_crossref(doi=DOI)
        self.assertIn("[J]", format_gbt7714(paper))
        self.assertIn("69(2): 100-110", format_gbt7714(paper))
        ieee = format_ieee(paper)
        self.assertIn('A. Smith and B. Jones, "', ieee)
        self.assertIn("vol. 69, no. 2, pp. 100-110, 2024", ieee)
        bib = format_bibtex(paper)
        self.assertTrue(bib.startswith("@article{Smith2024Model,"))
        self.assertIn("number = {2}", bib)
        paper["authors"] += ["Carol Chen", "Daniel Lee"]
        self.assertIn("et al. " + TITLE, format_gbt7714(paper))
        self.assertNotIn("..", format_gbt7714(paper))
        paper["work_type"] = "conference"
        self.assertIn("[C]", format_gbt7714(paper))
        self.assertTrue(format_bibtex(paper).startswith("@inproceedings{"))
        paper.update(work_type="preprint", arxiv_id="2401.12345", title="A {test} & 50%_#")
        self.assertIn("[EB/OL]", format_gbt7714(paper))
        self.assertIn("[Preprint]", format_ieee(paper))
        bib = format_bibtex(paper)
        self.assertTrue(bib.startswith("@misc{"))
        self.assertIn(r"\{test\} \& 50\%\_\#", bib)
        self.assertIn("eprint = {2401.12345}", bib)

    def test_ieee_author_punctuation_for_one_two_and_multiple_authors(self):
        authors = ["Alice Smith", "Bob Jones", "Carol Lee", "Daniel Chen"]
        for count, expected in (
            (1, "A. Smith"),
            (2, "A. Smith and B. Jones"),
            (3, "A. Smith, B. Jones, and C. Lee"),
            (4, "A. Smith, B. Jones, C. Lee, and D. Chen"),
        ):
            with self.subTest(count=count):
                paper = {"authors": authors[:count], "title": TITLE, "venue": "IEEE TAC"}
                self.assertTrue(format_ieee(paper).startswith(f'{expected}, "{TITLE},"'))

    def test_auto_fallback_chain_empty_results_and_disabled_zero_calls(self):
        self.urlopen.side_effect = [URLError(SECRET), HTTPError("s2", 429, SECRET, {}, None), io.BytesIO(atom())]
        result = execute_literature_search("control", config=config())
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "arxiv")
        self.assertEqual([a["source"] for a in result["attempts"]], ["openalex", "semantic_scholar", "arxiv"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.urlopen.reset_mock(side_effect=True)
        for execute, kwargs in ((execute_literature_search, {"query": "x"}), (execute_citation_verify, {"doi": DOI})):
            result = execute(config=config(enabled=False), **kwargs)
            self.assertFalse(result["ok"])
            self.assertIn("已在写作模式设置中关闭", result["message"])
        self.urlopen.assert_not_called()
        self.urlopen.side_effect = [response({"results": []}), response({"data": []}), io.BytesIO(atom())]
        self.assertEqual(execute_literature_search("x", config=config())["source"], "arxiv")

    def test_validation_does_not_make_requests_or_echo_secrets(self):
        for kwargs in ({"query": ""}, {"query": "x"*501}, {"query": 42}, {"limit": True}, {"limit": 11},
                       {"sort": []}, {"sort": SECRET}, {"year_from": True}, {"year_to": 2101},
                       {"year_from": 2025, "year_to": 2020}, {"source": SECRET}):
            result = execute_literature_search(**{"query": "control", **kwargs}, config=config())
            self.assertFalse(result["ok"])
            self.assertNotIn(SECRET, json.dumps(result))
        for kwargs in ({}, {"doi": None}, {"doi": "bad"}, {"title": TITLE, "year": True},
                       {"title": TITLE, "author": []}, {"title": SECRET+"\n"}):
            result = execute_citation_verify(**kwargs, config=config())
            self.assertEqual(result["status"], "error")
            self.assertNotIn(SECRET, json.dumps(result))
        self.urlopen.assert_not_called()

    def test_tools_guard_preprint_output_truncation_and_configured_source(self):
        tools = literature_tools(config(source="arxiv"))
        self.assertEqual([t.name for t in tools], ["search_literature", "verify_citation", "fetch_paper_fulltext"])
        self.urlopen.return_value = io.BytesIO(atom())
        text = tools[0].invoke({"query": "control"})
        self.assertTrue(text.startswith(BOUNDARY))
        self.assertIn("[Preprint]", text[len(BOUNDARY):])
        self.assertIn("export.arxiv.org", self.urlopen.call_args.args[0].full_url)
        self.urlopen.return_value = response({"message": cr()})
        self.assertTrue(tools[1].invoke({"doi": DOI}).startswith(BOUNDARY))
        self.urlopen.return_value = response({"results": [
            oa(title=f"Paper {i}", doi=f"10.1234/paper{i}", abstract_inverted_index={"x"*700: [0]}) for i in range(10)
        ]})
        text = literature_tools(config())[0].invoke({"query": "control", "limit": 10})
        self.assertLessEqual(len(text), MAX_LITERATURE_OUTPUT)
        self.assertEqual(text.count("[DOI]("), 10)
        self.assertTrue(text.startswith(BOUNDARY))
        self.assertTrue(text.endswith("（输出已截断，请缩小检索范围或逐条核验。）"))
        self.urlopen.side_effect = RuntimeError(SECRET)
        self.assertTrue(tools[0].invoke({"query": "control"}).startswith(BOUNDARY))

    def test_reflected_secrets_redacted_from_successful_results(self):
        self.urlopen.return_value = response({"results": [oa(
            title=SECRET, id="https://example.org?api_key="+quote(SECRET, safe=""),
        )]})
        result = execute_literature_search("control", config=config(openalex={"api_key": SECRET}))
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(quote(SECRET, safe=""), json.dumps(result))

    def test_context_cancel_prevents_requests_and_fallback(self):
        event = threading.Event()
        token = LITERATURE_CANCELLED.set(event)
        self.addCleanup(LITERATURE_CANCELLED.reset, token)
        event.set()
        self.assertFalse(execute_literature_search("x", config=config())["ok"])
        self.assertFalse(execute_citation_verify(doi=DOI, config=config())["ok"])
        self.urlopen.assert_not_called()
        event.clear()

        def cancel(*args, **kwargs):
            event.set()
            raise URLError(SECRET)
        self.urlopen.side_effect = cancel
        self.assertFalse(execute_literature_search("x", config=config())["ok"])
        self.assertEqual(self.urlopen.call_count, 1)


class LiteratureBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bridge = SettingsBridge(None, path=self.root / ".env", environ={})
        self.completed = []
        self.bridge.completed.connect(lambda raw: self.completed.append(json.loads(raw)))

    def wait_worker(self):
        loop = QEventLoop()
        self.bridge.worker.finished.connect(loop.quit)
        QTimer.singleShot(3000, loop.quit)
        self.app.processEvents()
        if self.bridge.worker is not None:
            loop.exec()
        self.app.processEvents()
        self.assertIsNone(self.bridge.worker)
        return self.completed[-1]

    def test_snapshot_save_signal_path_and_redaction(self):
        saved = Mock()
        self.bridge.saved.connect(saved)
        result = json.loads(self.bridge.saveLiterature(json.dumps({"openalex": {"api_key": SECRET}})))
        self.assertTrue(result["ok"])
        saved.assert_called_once()
        self.assertIn("literature", result["settings"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(SECRET, self.bridge.snapshot())
        path = self.root / ".fireflycw/literature-settings.json"
        self.assertEqual(self.bridge.literature_settings.path, path)
        self.assertEqual(LiteratureSettings(path, {}).data["openalex"]["api_key"], SECRET)

    def test_invalid_saves_requests_and_busy(self):
        for raw in ("{", "[]", "null", '{"enabled": 1}', json.dumps({"openalex": {"api_key": SECRET+"\n"}})):
            self.assertFalse(json.loads(self.bridge.saveLiterature(raw))["ok"])
            self.bridge.request("literature_test", raw)
            self.assertFalse(self.completed[-1]["ok"])
            self.assertIsNone(self.bridge.worker)
            self.assertNotIn(SECRET, json.dumps(self.completed[-1]))
        with patch.object(self.bridge.literature_settings, "save", side_effect=OSError(SECRET)):
            self.assertNotIn(SECRET, self.bridge.saveLiterature("{}"))
        self.bridge.worker = Mock()
        self.assertFalse(json.loads(self.bridge.saveLiterature("{}"))["ok"])
        worker = self.bridge.worker
        self.bridge.request("literature_test", "{}")
        self.assertIs(worker, self.bridge.worker)
        self.bridge.worker = None

    def test_async_test_unsaved_overrides_and_no_persistence(self):
        self.bridge.literature_settings.save({"enabled": False})
        before = self.bridge.literature_settings.path.read_bytes()
        owner = threading.get_ident()
        threads, busy = [], []
        self.bridge.busyChanged.connect(busy.append)

        def fetch(request, **kwargs):
            threads.append(threading.get_ident())
            params = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(params["api_key"], [SECRET])
            self.assertEqual(params["search"], ["unsaved query"])
            return response({"results": [oa()]})

        with patch("fireflyccw.writing.literature.urlopen", side_effect=fetch):
            self.bridge.request("literature_test", json.dumps({
                "enabled": True, "source": "openalex", "query": "unsaved query",
                "openalex": {"api_key": SECRET},
            }))
            self.assertEqual(self.bridge.worker.deadlines["literature_test"], 20)
            result = self.wait_worker()
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "openalex")
        self.assertEqual(busy, [True, False])
        self.assertTrue(threads and all(t != owner for t in threads))
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn("results", result)
        self.assertEqual(self.bridge.literature_settings.path.read_bytes(), before)
        self.assertFalse(result["settings"]["literature"]["enabled"])

    def test_default_query_and_error_redaction(self):
        self.bridge.literature_settings.save({"source": "openalex", "openalex": {"api_key": SECRET}})
        with patch("fireflyccw.writing.literature.urlopen", side_effect=HTTPError(
            "https://example.org?api_key="+SECRET, 401, SECRET, {}, None,
        )) as fetch:
            self.bridge.request("literature_test", "{}")
            result = self.wait_worker()
        self.assertEqual(parse_qs(urlsplit(fetch.call_args.args[0].full_url).query)["search"], ["model predictive control"])
        self.assertFalse(result["ok"])
        self.assertIn("认证", result["attempts"][0]["message"])
        self.assertNotIn(SECRET, json.dumps(result))

    def test_cancellation_and_deadline_do_not_wait_or_fallback(self):
        for cancel in (True, False):
            started, release, exited = threading.Event(), threading.Event(), threading.Event()
            calls = []

            def fetch(request, **kwargs):
                calls.append(request.full_url)
                started.set()
                try:
                    release.wait(3)
                    raise URLError(SECRET)
                finally:
                    exited.set()

            with patch("fireflyccw.writing.literature.urlopen", side_effect=fetch), patch.dict(
                SettingsWorker.deadlines, {"literature_test": 2 if cancel else .1},
            ):
                try:
                    self.bridge.request("literature_test", json.dumps({"openalex": {"api_key": SECRET}}))
                    self.assertTrue(started.wait(1))
                    if cancel:
                        self.bridge.cancelRequest()
                    start = time.monotonic()
                    result = self.wait_worker()
                    self.assertLess(time.monotonic() - start, 1.5)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result.get("cancelled", False), cancel)
                    self.assertNotIn(SECRET, json.dumps(result))
                finally:
                    release.set()
                    self.assertTrue(exited.wait(1))
            self.assertEqual(len(calls), 1)
        self.assertFalse(self.bridge.literature_settings.path.exists())


class LiteratureIntegrationTests(unittest.TestCase):
    def test_writing_completes_only_retrieved_dois_before_saving_reply(self):
        from langchain_core.messages import AIMessage, HumanMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        from fireflyccw.runtime import open_agent
        from fireflyccw.smoke import OfflineModel
        from fireflyccw.writing.literature import _paper

        class SearchModel(OfflineModel):
            def _generate(self, messages, **kwargs):
                if isinstance(messages[-1], HumanMessage) and messages[-1].content == "search":
                    reply = AIMessage(content="", tool_calls=[{
                        "name": "search_literature", "args": {"query": "soil"}, "id": "search",
                    }])
                elif isinstance(messages[-1], HumanMessage):
                    reply = AIMessage(content=DOI)
                else:
                    reply = AIMessage(content=(
                        f"- DOI: {DOI}（综述）\n"
                        "- [DOI](https://doi.org/10.1234/b)（IF 7.9，农林科学1区 Top）\n"
                        "- 10.1234/preprint\n- 10.1234/b-extra"
                    ))
                return ChatResult(generations=[ChatGeneration(message=reply)])

        examples = [(DOI.lower(), "journal"), ("10.1234/b", "journal"), ("10.1234/preprint", "preprint")]
        papers = [_paper(doi=doi, work_type=kind, impact_factor="7.9", jcr_quartile="SCI Q1",
                         cas_partition="中科院 农林科学1区 Top") for doi, kind in examples]
        with TemporaryDirectory() as root, patch(
            "fireflyccw.writing.literature.execute_literature_search",
            return_value={"ok": True, "message": "", "results": papers},
        ), open_agent("writing", project="test", model=SearchModel(), data_root=Path(root),
                      memory_enabled=False) as (agent, cfg):
            agent.invoke({"messages": [HumanMessage(content="search")]}, cfg)
            answer = agent.get_state(cfg).values["messages"][-1].content
            badge = "（IF 7.9，SCI Q1，中科院 农林科学1区 Top）"
            self.assertEqual(answer, f"- DOI: {DOI}{badge}（综述）\n"
                             f"- [DOI](https://doi.org/10.1234/b){badge}\n"
                             "- 10.1234/preprint\n- 10.1234/b-extra")
            followup = agent.invoke({"messages": [HumanMessage(content="echo")]}, cfg)
            self.assertEqual(followup["messages"][-1].content, DOI)

    def test_runtime_writing_binds_tools_and_prompt(self):
        from fireflyccw.runtime import PROMPTS, open_agent
        from fireflyccw.smoke import OfflineModel

        self.assertNotIn("尚未接入真实文献搜索", PROMPTS["writing"])
        with TemporaryDirectory() as root, patch("fireflyccw.runtime.create_deep_agent") as create:
            settings = LiteratureSettings(Path(root) / "literature.json", {})
            settings.save({"enabled": False})
            with open_agent("writing", project="test", model=OfflineModel(), data_root=Path(root),
                            literature_settings=settings):
                names = [t.name for t in create.call_args.kwargs["tools"]]
                self.assertIn("search_literature", names)
                self.assertIn("verify_citation", names)
                search = next(t for t in create.call_args.kwargs["tools"] if t.name == "search_literature")
                with patch("fireflyccw.writing.literature.urlopen") as fetch:
                    self.assertIn("关闭", search.invoke({"query": "control"}))
                    fetch.assert_not_called()

    def test_window_settings_forwarding(self):
        source = (ROOT / "src/fireflyccw/conversation/window.py").read_text(encoding="utf-8")
        self.assertIn("self.bridge.literature_settings = self.settings.literature_settings", source)
        self.assertEqual(source.count("literature_settings=self.literature_settings,"), 1)

    def test_ui_ids_controls_guide_order_hooks_and_css(self):
        class Elements(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = {}

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if "id" in attrs:
                    self.ids.setdefault(attrs["id"], []).append((tag, attrs))

        base = ROOT / "src/fireflyccw/conversation/web"
        html = (base / "index.html").read_text(encoding="utf-8")
        parser = Elements()
        parser.feed(html)
        ids = ["writing-settings", "literature-enabled", "literature-source", "literature-crossref-mailto",
               "test-literature", "cancel-literature", "save-literature", "literature-status",
               *[f"literature-{p}-{suffix}" for p in ("openalex", "s2") for suffix in ("badge", "key", "toggle", "clear")]]
        for identifier in ids:
            self.assertEqual(len(parser.ids.get(identifier, [])), 1, identifier)
        self.assertEqual(parser.ids["literature-enabled"][0][1]["role"], "switch")
        for provider in ("openalex", "s2"):
            attrs = parser.ids[f"literature-{provider}-key"][0][1]
            self.assertEqual(attrs["type"], "password")
            self.assertEqual(attrs["autocomplete"], "new-password")
            badge = parser.ids[f"literature-{provider}-badge"][0][1]
            self.assertEqual(badge["class"], "provider-tag search-key-badge")
            title = "OpenAlex" if provider == "openalex" else "Semantic Scholar"
            self.assertIn(
                f'<div class="field-heading"><h3>{title}</h3><span id="literature-{provider}-badge"',
                html,
            )
        self.assertEqual(parser.ids["literature-status"][0][1]["aria-live"], "polite")
        writing = html.split('<section id="writing-settings"')[1].split("</section>")[0]
        self.assertIn('<option value="combined">联合检索', writing)
        self.assertNotIn("writing-guide", writing)
        self.assertIn("均为选填，不填也可免 Key 使用", writing)
        script = (base / "app.js").read_text(encoding="utf-8")
        for hook in ("settingsState.literature", "settingsBridge.saveLiterature(",
                     'settingsBridge.request("literature_test",', 'result.operation === "literature_test"',
                     "resetLiteratureKeys()", "literatureClearKeys", "renderLiteratureSettings()",
                     'literatureStatus("");', ".value.trim()", '#writing-settings input'):
            self.assertIn(hook, script)
        self.assertRegex(script, r'preferences-status"\)\.hidden = \[[^\]]*"writing"[^\]]*\]\.includes\(section\)')
        css = (base / "style.css").read_text(encoding="utf-8")
        for selector in ('#writing-settings input[role="switch"]', "#writing-settings :disabled",
                         "#literature-status"):
            self.assertIn(selector, css)


if __name__ == "__main__":
    unittest.main()
