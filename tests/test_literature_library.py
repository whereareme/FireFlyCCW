"""Offline coverage of the shared literature library, connectors and writing UI."""

from __future__ import annotations

import base64
import io
import json
import os
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from docx import Document
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QPoint, QTimer, Qt, QUrl
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fireflyccw import thinking
from fireflyccw.api_profiles import ApiProfiles
from fireflyccw.conversation import window
from fireflyccw.conversation.store import ConversationStore
from fireflyccw.settings import SettingsBridge
from fireflyccw.smoke import OfflineModel
from fireflyccw.writing import (
    journal_metrics, journal_metrics_db, library_ai, library_bridge, library_connectors as connectors, literature,
    pdf_layout,
)
from fireflyccw.writing.journal_metrics import (
    BUILTIN_JOURNALS, clean_scientific_markup, extract_author_roles, lookup_journal_metrics, parse_metrics_from_text,
)
from fireflyccw.writing.library_store import open_library_store
from fireflyccw.writing.library_tools import library_tools
from fireflyccw.writing.literature_settings import LiteratureSettings
from fireflyccw.writing.word_reader import parse_docx_document
from tests.test_code_ui import ConsolePage
from tests.test_memory_bridge_and_ui import Page
from tests.test_paper_fulltext import make_pdf


WEB = Path(window.__file__).parent / "web"
DOI = "10.1234/soil.42"
NATURE_DOI = "10.1038/s41467-025-66869-4"
JGR_DOI = "10.1029/2024jg008162"
TITLE = "Permafrost & carbon <flux>"
TRANSLATION = "多年冻土碳通量"
CAS = "中科院 环境科学与生态学3区"
METRICS = {"impact_factor": "3.7", "jcr_quartile": "SCI Q2", "cas_partition": CAS}
# Small, synthetic rows with distinct values from the built-in journal table.
LOCAL_CAS = "中科院 综合性期刊2区"
XR = "新锐 综合性期刊1区 Top"
SHOW_JCR = {
    "JCR2025-UTF8.csv": (
        "Journal,ISSN,EISSN,Web of Science,2024 IF,2025 IF,JIF Quartile,JIF Quartile\n"
        "Nature Communications,1234-567X,2041-1723,SCIE,12.3,16.7,Q2,Q1\n"
        "Marsh Reports,2345-6789,,ESCI,1.2,2.6,Q1,\n"
    ),
    "FQBJCR2025-UTF8.csv": (
        "Journal,刊名,ISSN/EISSN,大类中文名,大类分区,Top期刊\n"
        "Nature Communications Journal,自然通讯,1234-567X/2041-1723,综合性期刊,2,否\n"
    ),
    "XR2026-UTF8.csv": (
        "Journal,ISSN/EISSN,大类中文名,大类新锐分区,Top期刊\n"
        "Nature Communications,1234-567X/2041-1723,综合性期刊,1,是\n"
    ),
}
ES_KEY = "offline+EasyScholar/key="
ES_RANKS = {"sciif": "16.7", "sci": "Q1", "sciUp": "综合性期刊2区", "xinRui": "综合性期刊1区", "xinRuiTop": "是"}
KEY = "offlineZoteroTestKey42"
CUSTOM = {
    "mode": "custom", "profile_id": "local", "model": "translator", "overwrite_zotero_zh": False,
    "qa_mode": "inherit_writing", "qa_profile_id": "", "qa_model": "", "qa_web_search": True,
}
WEB_SOURCE = {"title": "Methane flux", "url": "https://example.org/flux", "summary": "Seasonal observations."}
PAGE_ONE = "Methods: We collected soil samples from ten sites."
PAGE_TWO = "Results: Methane emissions decreased by 23 percent."
PAGE_ZH = "方法：我们从十个地点采集了土壤样品。"
PAGE_REPLY = json.dumps({"blocks": [{"index": 0, "translation": PAGE_ZH}]})
HEADER = "Soil Science Journal"
SAMPLE = "We collected soil samples from ten sites."
# PDF points for "soil samples" in the 10 pt Helvetica line at (40, 90).
SAMPLE_POINTS = (101 / 612, 86 / 792, 155 / 612, 86 / 792)
WEIGH = "Each sample was weighed twice."
TABLE = "Table 1. Carbon by site"
CAPTION = "Figure 1. Carbon flux by month."
LABEL = "Soil carbon"
# PDF.js moves all runs in the top 10% of the page ahead of the body, including LABEL at y=78.
PDFJS_CONTEXT_START = f"<context>\n{HEADER} Methods {LABEL} {SAMPLE} {WEIGH}"
CONTROL = "The controls showed no change."
LAYOUT_ZH = {
    "heading": "方法", "paragraph": "采样记录", "table": "表 1. 各站点碳含量",
    "figure_caption": "图 1. 月碳通量", "figure_label": "土壤碳",
}
FIGURE_ZH = "图 1 展示了逐月碳通量。"
SOC = {"abbr": "SOC", "full_en": "soil organic carbon", "page_number": 1}
DOC = {"abbr": "DOC", "full_en": "dissolved organic carbon", "page_number": 2}
WORD_TEXT = "We measured soil organic carbon (SOC)."
WORD_ZH = "我们测量了土壤有机碳（SOC）。"
WORD_ROWS = [["Site", "Carbon"], ["North", "12 mg"]]
WORD_ROWS_ZH = [["站点", "碳含量"], ["北侧", "12 mg"]]
SPLIT_SENTENCE = (
    "We measured soil organic carbon (SOC), not XSOC or SOC2, across all plots and found that",
    "the SOC tracked dissolved organic carbon (DOC) in spring.",
)


def model_profiles(*, fast=False):
    profile = {
        "id": "local", "name": "离线档案", "values": {"FIREFLY_API_KEY": KEY},
        "models": [{"id": "writer", "context_window": 32000},
                   {"id": "translator", "context_window": 32000, "supports_vision": False}],
    }
    if fast:
        profile["models"].append({"id": "offline-flash", "context_window": 16000})
    return SimpleNamespace(
        data={"profiles": [profile]}, profile=lambda key: profile if key == "local" else None,
        _model_selection=lambda mode: {"profile_id": "local", "model": "writer"} if mode == "writing" else None,
    )


def add_pdf(store, title="CO<sub>2</sub> flux", filename="soil.pdf", pages=(PAGE_ONE, PAGE_TWO)):
    path = store.library_dir / filename
    path.write_bytes(make_pdf(*pages))
    item_id = store.add_item(title, abstract="Soil carbon study.")["id"]
    attachment = store.add_attachment(item_id, str(path), copy_file=False)
    return item_id, attachment


def add_docx(store, tmp_path):
    doc = Document()
    doc.add_heading("Methods", level=1)
    doc.add_paragraph(WORD_TEXT)
    table = doc.add_table(rows=2, cols=2)
    for row, values in zip(table.rows, WORD_ROWS, strict=True):
        for cell, text in zip(row.cells, values, strict=True):
            cell.text = text
    for fmt, width, color in (("png", 96, "blue"), ("tiff", 128, "green")):
        image = QImage(width, 64, QImage.Format.Format_RGB32)
        image.fill(color)
        path = tmp_path / f"plot.{fmt}"
        assert image.save(str(path)), fmt
        doc.add_picture(str(path))
    path = tmp_path / "study.docx"
    doc.save(path)
    item = store.add_item("Soil study")
    return store.add_attachment(item["id"], str(path), copy_file=False)


def word_reply(messages):
    translations = {"heading": "方法", "paragraph": WORD_ZH}
    blocks = []
    for row in json.loads(messages[-1].content):
        if row["kind"] == "table":
            blocks.append({"id": row["id"], "rows_zh": WORD_ROWS_ZH})
        else:
            blocks.append({"id": row["id"], "translation": translations[row["kind"]]})
    return json.dumps({"blocks": blocks})


def layout_pdf(second_size=(612, 792), *, extra_paragraphs=0, references=False, figure=False):
    """Positioned Type 1 text, independent of installed fonts."""
    pages = [
        [(40, 22, HEADER), (40, 65, "Methods"), (40, 90, SAMPLE), (40, 104, WEIGH),
         (40, 146, TABLE), (40, 160, "North 12 mg    South 15 mg"),
         (340, 78, LABEL), (340, 116, CAPTION), (340, 176, CONTROL)],
        [(40, 65, "Results"), (40, 90, PAGE_TWO), (40, 126, CONTROL),
         (340, 78, "Discussion"), (340, 116, "The ice melted."), (340, 152, "The soil dried.")],
    ]
    if figure:
        pages[0] = [(40, 22, HEADER), (40, 65, "Methods"), (40, 90, SAMPLE), (40, 290, CAPTION)]
    # Space independent paragraphs below the two columns to force multiple layout requests.
    pages[0].extend((40, 205 + 29 * i, f"Additional soil observation {i}.") for i in range(extra_paragraphs))
    if references:
        # Emit the header last. Only the first citation has a PDF link annotation.
        header = pages[0].pop(0)
        pages[0].extend([(40, 210, "[1]"), (40, 240, "[2]"), header])
        pages[1].extend([(40, 220, "References"), (40, 245, "[1] Field data."), (40, 280, "[2] Soil survey.")])
    return positioned_pdf(pages, second_size, references=references, figure=figure)


def positioned_pdf(pages, second_size=(612, 792), *, references=False, figure=False):
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for lines, (width, height) in zip(pages, [(612, 792), second_size], strict=True):
        stream = "".join(f"BT /F1 10 Tf {x} {height-y} Td ({text}) Tj ET\n" for x, y, text in lines).encode("ascii")
        if figure and lines is pages[0]:
            # Vector plot at (68, 124)–(280, 264) in top-left page points.
            stream += (b"q 2 w 68 528 212 140 re S 0.2 g "
                       b"88 528 36 60 re f 156 528 36 110 re f 224 528 36 85 re f Q\n")
        annotations = ""
        if references and lines is pages[0]:
            stream += b"BT /F1 10 Tf 0 1 -1 0 15 300 Tm (VERTICAL WATERMARK) Tj ET\n"
            annotations = ("/Annots [<< /Type /Annot /Subtype /Link /Rect [39 580 54 592] "
                           "/Border [0 0 0] /Dest [6 0 R /XYZ 40 547 null] >>] ")
        objects.extend([
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] {annotations}"
             f"/Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)+2} 0 R >>").encode(),
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"endstream",
        ])
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    size = len(objects) + 1
    data.extend(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def add_layout_pdf(store, *, extra_paragraphs=0, figure=False):
    path = store.library_dir / "soil.pdf"
    path.write_bytes(layout_pdf(extra_paragraphs=extra_paragraphs, figure=figure))
    item = store.add_item("Soil study")
    return store.add_attachment(item["id"], str(path), copy_file=False)


def layout_reply(messages, translations=LAYOUT_ZH):
    # Deliberately return IDs out of order to exercise placement by ID.
    rows = json.loads(messages[-1].content)
    return json.dumps({"blocks": [{"id": r["id"], "translation": translations[r["kind"]]}
                                  for r in reversed(rows)]})


def response(data, *, total=None):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    stream = io.BytesIO(body)
    stream.headers = {} if total is None else {"Total-Results": str(total)}
    return stream


def easyscholar_response(ranks=ES_RANKS):
    return response({"code": 200, "data": {"officialRank": {"all": ranks}}})


def metrics_files(tmp_path):
    paths = []
    for name, csv in SHOW_JCR.items():
        path = tmp_path / name
        path.write_text(csv, encoding="utf-8-sig")
        paths.append(str(path))
    return paths


def create_zotero(db, root):
    """Leave committed data in WAL, with the caller still owning the desktop connection."""
    db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA wal_autocheckpoint=0;
        BEGIN;
        CREATE TABLE collections(collectionID INTEGER PRIMARY KEY, collectionName TEXT,
                                 parentCollectionID INTEGER, key TEXT);
        CREATE TABLE items(itemID INTEGER PRIMARY KEY, itemTypeID INTEGER, key TEXT);
        CREATE TABLE itemTypes(itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
        CREATE TABLE deletedItems(itemID INTEGER PRIMARY KEY);
        CREATE TABLE fields(fieldID INTEGER PRIMARY KEY, fieldName TEXT);
        CREATE TABLE itemData(itemID INTEGER, fieldID INTEGER, valueID INTEGER);
        CREATE TABLE itemDataValues(valueID INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE creators(creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT, fieldMode INTEGER);
        CREATE TABLE itemCreators(itemID INTEGER, creatorID INTEGER, creatorTypeID INTEGER, orderIndex INTEGER);
        CREATE TABLE creatorTypes(creatorTypeID INTEGER PRIMARY KEY, creatorType TEXT);
        CREATE TABLE collectionItems(collectionID INTEGER, itemID INTEGER, orderIndex INTEGER);
        CREATE TABLE tags(tagID INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE itemTags(itemID INTEGER, tagID INTEGER, type INTEGER);
        CREATE TABLE itemAttachments(itemID INTEGER PRIMARY KEY, parentItemID INTEGER, path TEXT,
                                     contentType TEXT, linkMode INTEGER);
        CREATE TABLE itemNotes(itemID INTEGER PRIMARY KEY, parentItemID INTEGER, note TEXT);
        INSERT INTO collections VALUES (1,'土壤',NULL,'ROOT'), (2,'冻土',1,'FROST');
        INSERT INTO itemTypes VALUES (1,'journalArticle'), (2,'attachment'), (3,'note');
        INSERT INTO items VALUES (1,1,'PAPER'), (2,2,'PDFKEY'), (3,3,'NOTE'), (4,1,'OLD'), (5,2,'REMOVED');
        INSERT INTO deletedItems VALUES (4), (5);
        INSERT INTO collectionItems VALUES (2,1,0);
        INSERT INTO creators VALUES (1,'Yi','Li',0), (2,'Mei','Wang',0), (3,'','Editorial Board',1);
        INSERT INTO creatorTypes VALUES (1,'author'), (2,'editor');
        INSERT INTO itemCreators VALUES (1,2,1,2), (1,3,2,0), (1,1,1,1);
        INSERT INTO itemAttachments VALUES (2,1,'storage:paper.pdf','application/pdf',0),
                                           (5,1,'storage:deleted.pdf','application/pdf',0);
        INSERT INTO itemNotes VALUES (3,1,'<p>Carbon &amp; ice</p>');
        INSERT INTO fields VALUES (1,'title'), (2,'publicationTitle'), (3,'extra'), (4,'DOI'), (5,'date');
        INSERT INTO itemData VALUES (1,1,1), (1,2,2), (1,3,3), (1,4,4), (1,5,5), (4,1,6);
        INSERT INTO tags VALUES (1,'IF 3.7'), (2,'SCI Q2'), (3,'中科院 环境科学与生态学3区');
        INSERT INTO itemTags VALUES (1,1,0), (1,2,0), (1,3,0);
    """)
    db.executemany("INSERT INTO itemDataValues VALUES (?,?)", enumerate([
        TITLE, "Biogeosciences", f"titleTranslation: {TRANSLATION}\ncorrespondingAuthor: Mei Wang",
        DOI, "2024-03-05", "Discarded",
    ], 1))
    db.commit()
    pdf = root / "storage" / "PDFKEY" / "paper.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4\nZotero original\n%%EOF")
    return pdf


class OfflineTest(unittest.TestCase):
    @pytest.fixture
    def library_tmp_path(self, tmp_path):
        self.root = tmp_path

    def setUp(self):
        if not hasattr(self, "root"):
            self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        # Local reads otherwise consult the real desktop profile for linked-file paths.
        self.enterContext(patch.object(connectors, "_zotero_profiles", return_value=()))
        self.enterContext(patch.object(library_bridge, "detect_all_managers", return_value={}))
        self.search = self.enterContext(patch("fireflyccw.web_search.execute_search", return_value={"results": []}))
        # Even implicit OpenAlex cache writes must stay inside this test's temporary directory.
        self.enterContext(patch.object(journal_metrics_db, "default_data_root", return_value=self.root))
        for module in (journal_metrics, journal_metrics_db, connectors, literature):
            blocked = self.enterContext(patch.object(module, "urlopen", side_effect=AssertionError("Unexpected HTTP")))
            self.addCleanup(blocked.assert_not_called)

    def zotero(self):
        root = self.root / "Zotero"
        root.mkdir()
        db = self.enterContext(closing(sqlite3.connect(root / "zotero.sqlite")))
        return root, db, create_zotero(db, root)

    def assertFields(self, record, **expected):
        self.assertEqual({key: record[key] for key in expected}, expected)

    def success(self, raw):
        result = json.loads(raw)
        self.assertTrue(result["ok"], result)
        return result


class JournalMetricsTests(OfflineTest):
    def test_metrics_csv_and_json_merge_by_issn_and_alias(self):
        paths = metrics_files(self.root)
        xr = self.root / "journal_xr_2026.csv"
        xr.write_text("journal,issn,eissn,category,journal_ranking,top\n"
                      "Marsh Reports,2345-6789,,地球科学,3,0\n", encoding="utf-8")
        custom = self.root / "custom.json"
        custom.write_text(json.dumps({
            "Marsh Reports": {"aliases": ["沼泽学报"], "cas_2025": CAS},
        }), encoding="utf-8")
        for path, kind, rows in zip([*paths, xr, custom], ["jcr", "cas_2025", "xr_2026", "xr_2026", "cas_2025"],
                                    [2, 1, 1, 1, 1], strict=True):
            with self.subTest(file=Path(path).name):
                self.assertFields(journal_metrics_db.import_metrics_file(path, data_root=self.root),
                                  kind=kind, rows=rows)
        status = journal_metrics_db.get_metrics_db_status(self.root)
        self.assertFields(status, total_journals=2, jcr_count=2, cas_2025_count=2, xr_2026_count=2,
                          jcr_label="JCR 2026 (2025年度数据)", partition_scheme="cas_2025")
        for journal, issn in [("", "1234567x"), ("", "2041-1723"), ("Nat Commun", ""), ("自然通讯", "")]:
            with self.subTest(journal=journal, issn=issn):
                self.assertFields(lookup_journal_metrics(journal, issn=issn, data_root=self.root),
                                  source="local_db", impact_factor="16.7", jcr_quartile="SCI Q1",
                                  cas_partition=LOCAL_CAS)
        self.assertFields(journal_metrics_db.lookup_local_journal("沼泽学报", data_root=self.root),
                          impact_factor="2.6", jcr_quartile="ESCI Q1", cas_2025=CAS, xr_2026="新锐 地球科学3区")

    def test_partition_scheme_round_trip_without_builtin_cas_in_xr(self):
        for path in metrics_files(self.root):
            journal_metrics_db.import_metrics_file(path, data_root=self.root)
        for scheme, partition in [("cas_2025", LOCAL_CAS), ("xr_2026", XR), ("cas_2025", LOCAL_CAS)]:
            with self.subTest(scheme=scheme):
                journal_metrics_db.set_partition_scheme(scheme, self.root)
                self.assertEqual(journal_metrics_db.get_partition_scheme(self.root), scheme)
                self.assertFields(lookup_journal_metrics("Nat Commun", data_root=self.root),
                                  impact_factor="16.7", jcr_quartile="SCI Q1", cas_partition=partition,
                                  source="local_db")
                # Nature has built-in CAS data but no imported XR row.
                fallback = lookup_journal_metrics("Nature", data_root=self.root)
                self.assertFields(fallback, source="builtin", cas_partition=(
                    "" if scheme == "xr_2026" else BUILTIN_JOURNALS["Nature"]["cas_partition"]))

    def test_search_enriches_journal_metrics_and_doi_links_offline(self):
        journals = (
            ("Nature Communications", NATURE_DOI, "18.1", "SCI Q1", "中科院 综合性期刊1区 Top"),
            ("Ecological Indicators", "10.1234/eco", "8.7", "SCI Q1", "中科院 环境科学与生态学1区 Top"),
            ("Permafrost and Periglacial Processes", "10.1234/ppp", "4.2", "SCI Q1", "中科院 地球科学3区"),
            ("Journal of Geophysical Research: Biogeosciences", JGR_DOI, "3.7", "SCI Q2", CAS),
        )
        papers = [literature._paper(title=TITLE, venue=venue, doi=doi, work_type="journal")
                  for venue, doi, *_ in journals]
        papers.append(literature._paper(title=TITLE, venue="Nature Communications", work_type="preprint"))
        with patch.object(literature, "search_openalex", return_value=papers):
            result = literature.execute_literature_search("permafrost", source="openalex", config={})
        self.assertTrue(result["ok"], result)
        text = literature._tool_text(result)
        for paper, (venue, doi, factor, quartile, partition) in zip(result["results"][:-1], journals, strict=True):
            with self.subTest(venue=venue):
                self.assertFields(paper, venue=venue, impact_factor=factor, jcr_quartile=quartile,
                                  cas_partition=partition)
                self.assertIn(f"[DOI](https://doi.org/{doi})\n期刊指标：IF {factor} | {quartile} | {partition}", text)
        preprint = result["results"][-1]
        self.assertEqual(preprint["work_type"], "preprint")
        self.assertFalse(any(preprint.get(field) for field in METRICS))
        self.assertEqual(text.count("期刊指标："), len(journals))

    def test_citation_verify_enriches_journals_but_skips_preprints(self):
        for kind in ("journal", "preprint"):
            paper = literature._paper(title=TITLE, venue="Journal of Geophysical Research: Biogeosciences",
                                      doi=JGR_DOI, work_type=kind)
            with self.subTest(kind=kind), patch.object(literature, "lookup_crossref", return_value=paper):
                result = literature.execute_citation_verify(doi=JGR_DOI, config={})
                self.assertFields(result, ok=True, status="verified", is_preprint=kind == "preprint")
                text = literature._tool_text(result)
                self.assertIn(f"[DOI](https://doi.org/{JGR_DOI})", text)
                if kind == "journal":
                    self.assertFields(result["paper"], **METRICS)
                    self.assertIn(f"期刊指标：IF 3.7 | SCI Q2 | {CAS}", text)
                else:
                    self.assertFalse(any(result["paper"].get(field) for field in METRICS))
                    self.assertNotIn("期刊指标：", text)

    def test_scientific_markup_and_truncated_zotero_tags(self):
        for raw, clean in [
            ("CO<sub>2</sub>", "CO₂"),
            ("NH<sub>4</sub><sup>+</sup>", "NH₄⁺"),
            ("<sub>CO2<", "CO2"),
            ("<i>Escherichia coli</i>", "Escherichia coli"),
            ("A &amp; B &lt; 5 &#37; CO&lt;sub&gt;2&lt;/sub&gt;", "A & B < 5 % CO₂"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(clean_scientific_markup(raw), clean)

    def test_builtin_coverage_and_aliases(self):
        self.assertGreaterEqual(len(BUILTIN_JOURNALS), 260)
        for alias, title in {
            "Food Research International": "Food Research International",
            "Trends in Food Science & Technology": "Trends in Food Science & Technology",
            "iMeta": "iMeta", "Microorganisms": "Microorganisms",
            "Journal of Advanced Research": "Journal of Advanced Research",
            "Computational and Structural Biotechnology Journal": "Computational and Structural Biotechnology Journal",
            "EST": "Environmental Science & Technology",
            "Environ. Sci. Technol.": "Environmental Science & Technology",
            "SBB": "Soil Biology and Biochemistry",
            "GCB": "Global Change Biology",
            "TGRS": "IEEE Transactions on Geoscience and Remote Sensing",
            "PPP": "Permafrost and Periglacial Processes",
            "Compost Sci Util": "Compost Science & Utilization",
            "JMLR": "Journal of Machine Learning Research",
            "Nature": "Nature", "Science": "Science",
            "Biogeosciences": "Biogeosciences", "The Cryosphere": "The Cryosphere",
        }.items():
            with self.subTest(alias=alias):
                metrics = lookup_journal_metrics(alias)
                self.assertEqual(metrics, dict(BUILTIN_JOURNALS[title], source="builtin"))
                self.assertGreater(float(metrics["impact_factor"]), 0)
                self.assertRegex(metrics["jcr_quartile"], r"^SCI Q[1-4]$")
                self.assertRegex(metrics["cas_partition"], r"^中科院 .+[1-4]区")

    def test_plugin_extra_tags_and_translation_are_independent(self):
        extra = f"titleTranslation: {TRANSLATION} IF 99 Q4\r\ncorrespondingAuthor: Mei Wang"
        for text, tags in [
            (extra, ["IF 3.7", "SCI Q2", CAS]),
            (extra + "\nIF: 3.7 | SCI Q2 | " + CAS, []),
            (extra + "\n影响因子：３．７", ["SCI Q2", CAS]),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_metrics_from_text(text, tags), {
                    **METRICS, "title_zh": TRANSLATION + " IF 99 Q4", "corresponding_author": "Mei Wang",
                })
        self.assertFields(parse_metrics_from_text("CAS Q1 Top"), jcr_quartile="", cas_partition="中科院 1区 Top")

    def test_metric_precedence_is_per_field(self):
        custom = {"Environmental Science & Technology": {"impact_factor": "7.1", "jcr_quartile": "SCI Q3"}}
        builtin = BUILTIN_JOURNALS["Environmental Science & Technology"]
        with patch.object(journal_metrics, "urlopen") as http:
            self.assertEqual(lookup_journal_metrics("EST", allow_online=True), dict(builtin, source="builtin"))
            self.assertEqual(lookup_journal_metrics("EST", custom_overrides=custom, allow_online=True),
                             dict(builtin, impact_factor="7.1", jcr_quartile="SCI Q3", source="custom"))
            self.assertEqual(lookup_journal_metrics("EST", extra="IF 3.7", tags=["SCI Q2", CAS],
                                                    custom_overrides=custom, allow_online=True),
                             dict(METRICS, source="zotero"))
            self.assertEqual(lookup_journal_metrics("Unknown")["impact_factor"], "")
            http.assert_not_called()

    def test_openalex_matches_exact_title_or_issn_and_degrades_on_timeout(self):
        results = [{"display_name": name, "summary_stats": {"2yr_mean_citedness": value}}
                   for name, value in [("Ice Letters", 99), ("Ice", 4.76)]]
        with patch.object(journal_metrics, "urlopen", side_effect=[
            response({"results": results}), response({"results": results[1:]}), TimeoutError(),
        ]) as http:
            self.assertFields(lookup_journal_metrics("Ice", allow_online=True, tags=["SCI Q2"]),
                              impact_factor="4.8", jcr_quartile="SCI Q2", source="openalex")
            self.assertEqual(lookup_journal_metrics("", issn="1234567X", allow_online=True)["impact_factor"], "4.8")
            self.assertIn("filter=issn%3A1234-567X", http.call_args.args[0])
            self.assertFields(lookup_journal_metrics("Ice", allow_online=True, timeout=2, tags=[CAS]),
                              impact_factor="", cas_partition=CAS, source="zotero")
            self.assertEqual(http.call_args.kwargs["timeout"], 2)

    def test_author_markers_and_explicit_precedence(self):
        for names in (["Yi Li", "Mei Wang*"], "Yi Li; Mei Wang (Corresponding author)", "Yi Li；Mei Wang（通讯作者）"):
            with self.subTest(names=names):
                self.assertEqual(extract_author_roles(names), {
                    "authors": ["Yi Li", "Mei Wang"], "first_author": "Yi Li", "corresponding_author": "Mei Wang",
                })
        self.assertFields(extract_author_roles(["A*", "B"], extra="correspondingAuthor: B"),
                          first_author="A", corresponding_author="B")
        self.assertFields(extract_author_roles(["A", "B*"], first_author="B", corresponding_author="A"),
                          first_author="B", corresponding_author="A")


class EasyScholarTests(OfflineTest):
    def test_easyscholar_settings_reopen_keep_clear_and_env_fallback(self):
        path = self.root / "literature-settings.json"
        env = {"EASYSCHOLAR_SECRET_KEY": "offline-env-secret"}

        def check(source, secret, auto):
            settings = LiteratureSettings(path, env)
            self.assertFields(settings.effective_config()["easyscholar"], secret_key=secret, auto_lookup=auto)
            public = settings.snapshot()
            self.assertEqual(public["easyscholar"],
                             {"key_source": source, "has_key": bool(secret), "auto_lookup": auto})
            for value in (ES_KEY, "offline-env-secret", "secret_key"):
                self.assertNotIn(value, json.dumps(public))
            return settings

        settings = check("env", "offline-env-secret", True)
        settings.save({"easyscholar": {"secret_key": ES_KEY, "auto_lookup": False}})
        settings = check("saved", ES_KEY, False)
        opener = Mock()
        lookup_journal_metrics("Marsh Reports", data_root=self.root, allow_easyscholar=True,
                               easyscholar_opener=opener)
        opener.assert_not_called()
        settings.save({"easyscholar": {"secret_key": "", "auto_lookup": True}})
        settings = check("saved", ES_KEY, True)
        settings.save({"easyscholar": {"clear_key": True}})
        check("env", "offline-env-secret", True)
        env.clear()
        check("none", "", True)

    def test_easyscholar_dict_and_list_ranks(self):
        entries = [
            {"name": "影响因子", "value": 16.7}, {"code": "ESCI", "rank": "Q1"},
            {"name": "中科院分区", "rank": "综合性期刊2区"}, {"name": "新锐分区", "rank": "综合性期刊1区 Top"},
        ]
        for ranks, quartile in [(ES_RANKS, "SCI Q1"), (entries, "ESCI Q1")]:
            with self.subTest(quartile=quartile):
                opener = Mock(return_value=easyscholar_response(ranks))
                result = journal_metrics.query_easyscholar("Marsh & Ice", ES_KEY, opener=opener)
                self.assertFields(result, source="easyscholar", impact_factor="16.7", jcr_quartile=quartile,
                                  cas_2025=LOCAL_CAS, cas_partition=LOCAL_CAS, xr_2026=XR)
                self.assertEqual(parse_qs(urlsplit(opener.call_args.args[0]).query),
                                 {"publicationName": ["Marsh & Ice"], "secretKey": [ES_KEY]})

    def test_easyscholar_errors_redact_raw_and_encoded_key(self):
        encoded = quote(ES_KEY, safe="")
        detail = f"rejected {ES_KEY} / ?secretKey={encoded}"
        for reply, message in [(response({"code": 401, "msg": detail}), "密钥"),
                               (HTTPError(detail, 429, detail, {}, None), "额度"),
                               (OSError(detail), "无法连接")]:
            with self.subTest(message=message):
                with self.assertRaisesRegex(journal_metrics.EasyScholarError, message) as err:
                    journal_metrics.query_easyscholar("Nature", ES_KEY, opener=Mock(side_effect=[reply]))
                self.assertNotIn(ES_KEY, str(err.exception))
                self.assertNotIn(encoded, str(err.exception))

    def test_easyscholar_caches_both_partitions_in_sqlite(self):
        opener = Mock(return_value=easyscholar_response())
        options = dict(data_root=self.root, allow_easyscholar=True, easyscholar_key=ES_KEY, easyscholar_opener=opener)
        first = lookup_journal_metrics("Marsh Reports", **options)
        self.assertFields(first, source="easyscholar", impact_factor="16.7", jcr_quartile="SCI Q1",
                          cas_partition=LOCAL_CAS)
        opener.assert_called_once()
        path = self.root / "library" / "journal_metrics.db"
        self.assertTrue(path.is_file())
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT title, cas_2025, xr_2026 FROM journals").fetchall(),
                             [("Marsh Reports", LOCAL_CAS, XR)])
        self.assertEqual(lookup_journal_metrics("Marsh Reports", **options), dict(first, source="local_db"))
        self.assertEqual(lookup_journal_metrics("Marsh Reports", partition_scheme="xr_2026", **options),
                         dict(first, source="local_db", cas_partition=XR))
        opener.assert_called_once()


class LiteratureLibraryStoreTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.store = self.enterContext(open_library_store(self.root))

    def test_pdf_glossary_upsert_scope_persistence_and_delete(self):
        store = self.store
        item, att = add_pdf(store)
        other, _ = add_pdf(store, "Control", "control.pdf")
        term = store.upsert_glossary_term(item, "soc", meaning_zh="有机碳")
        updated = store.upsert_glossary_term(item, **SOC, attachment_id=att["id"],
                                             meaning_zh="土壤有机碳", note="表层")
        self.assertFields(updated, id=term["id"], item_id=item, attachment_id=att["id"],
                          **SOC, meaning_zh="土壤有机碳", note="表层")
        with self.assertRaises(ValueError):
            store.upsert_glossary_term(other, **DOC, attachment_id=att["id"])
        with self.assertRaises(ValueError):
            store.upsert_glossary_term(item, "DOC")
        independent = store.upsert_glossary_term(other, **SOC)
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.list_glossary(item), [updated])
            self.assertEqual(reopened.get_glossary_term(term["id"]), updated)
            self.assertTrue(reopened.delete_glossary_term(term["id"]))
            self.assertFalse(reopened.delete_glossary_term(term["id"]))
        self.assertIsNone(store.get_glossary_term(term["id"]))
        self.assertEqual(store.list_glossary(item), [])
        self.assertEqual(store.list_glossary(other), [independent])

    def test_legacy_migration_preserves_snapshot_and_indexes_translated_fields(self):
        store = self.store
        source = store.upsert_source("zotero_local", "Desktop")["id"]
        store.sync_external_snapshot(source, collections=[], items=[
            dict(external_key="A", title=TITLE, title_zh="导入译名", authors=["Yi Li"], doi=DOI),
            dict(external_key="B", title="Ice", title_zh="旧译"),
        ])
        ids = {item["external_key"]: item["id"] for item in store.list_items()}
        folder = store.create_collection("历史分类")
        store.update_item(ids["B"], title_zh="手工改译", notes="历史笔记", collection_ids=[folder["id"]])
        before = {key: store.get_item(value) for key, value in ids.items()}
        # Recreate the first-generation schema with nonempty FTS and sync hashes.
        store.db.executescript("""
            DROP TRIGGER attachments_delete_translations;
            DROP TABLE pdf_translations;
            DROP TABLE library_qa_history;
            ALTER TABLE items DROP COLUMN abstract_zh;
            ALTER TABLE items DROP COLUMN ai_summary;
            ALTER TABLE items DROP COLUMN title_zh_source;
            DELETE FROM items_fts WHERE item_id=(SELECT id FROM items WHERE external_key='A');
        """)
        store.close()
        with open_library_store(self.root) as migrated:
            for key, origin in [("A", "external"), ("B", "manual")]:
                self.assertEqual(migrated.get_item(ids[key]), dict(before[key], title_zh_source=origin))
            self.assertEqual(migrated.list_qa_records(), [])
            self.assertEqual(migrated.list_translated_pages("missing"), [])
            updated = migrated.update_item(ids["B"], abstract_zh="冰川消融", ai_summary="径流变化")
            # Check MATCH directly as search_items also has a LIKE fallback.
            for term, key in [("permafrost", "A"), ("消融", "B"), ("径流", "B")]:
                hits = migrated.db.execute("SELECT item_id FROM items_fts WHERE items_fts MATCH ?", (term,))
                self.assertEqual([row[0] for row in hits], [ids[key]])
        with open_library_store(self.root) as reopened:
            for term in ("消融", "径流"):
                self.assertEqual(reopened.search_items(term), [updated])

    def test_pdf_cache_hash_replacement_page_order_and_attachment_cleanup(self):
        store = self.store
        _, attachment = add_pdf(store)
        aid = attachment["id"]
        blocks = [{"index": 0, "source": PAGE_ONE, "translation": PAGE_ZH}]
        store.save_pdf_translation(aid, 2, source_hash="other", source_text=PAGE_TWO, translated_text="结果")
        store.save_pdf_translation(aid, 1, source_hash="old", source_text="old", translated_text="旧译")
        saved = store.save_pdf_translation(aid, 1, source_hash="new", source_text=PAGE_ONE,
                                           translated_text=PAGE_ZH, blocks=blocks, model_label="translator")
        self.assertIsNone(store.get_pdf_translation(aid, 1, source_hash="old"))
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.list_translated_pages(aid), [1, 2])
            self.assertEqual(reopened.get_pdf_translation(aid, 1), saved)
            self.assertFields(saved, source_hash="new", source_text=PAGE_ONE, translated_text=PAGE_ZH,
                              blocks=blocks, model_label="translator")
            self.assertTrue(reopened.delete_attachment(aid))
        self.assertEqual(store.list_translated_pages(aid), [])
        self.assertIsNone(store.get_pdf_translation(aid, 1))

    def test_pdf_annotation_edits_page_filter_and_delete(self):
        item, attachment = add_pdf(self.store)
        aid = attachment["id"]
        rects = [dict(x=.1, y=.3, w=.6, h=.02), dict(x=.1, y=.33, w=.2, h=.02)]
        second = self.store.add_pdf_annotation(aid, 2, PAGE_TWO, color="purple")
        first = self.store.add_pdf_annotation(aid, 1, PAGE_ONE, rects=rects, start_idx=0, end_idx=len(PAGE_ONE))
        self.assertFields(first, item_id=item, attachment_id=aid, page_number=1, quote_text=PAGE_ONE,
                          color="yellow", note="", rects=rects, start_idx=0, end_idx=len(PAGE_ONE))
        edited = self.store.update_pdf_annotation(first["id"], note="比较采样点")
        self.assertFields(edited, note="比较采样点", color="yellow")
        changed = self.store.update_pdf_annotation(first["id"], color="green")
        self.assertFields(changed, id=first["id"], note="比较采样点", color="green", rects=rects)
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.count_pdf_annotations(aid), 2)
            self.assertEqual(reopened.list_pdf_annotations(aid), [changed, second])
            self.assertEqual(reopened.list_pdf_annotations(aid, page_number=2), [second])
            self.assertTrue(reopened.delete_pdf_annotation(first["id"]))
            self.assertFalse(reopened.delete_pdf_annotation(first["id"]))
        self.assertEqual(self.store.count_pdf_annotations(aid), 1)
        self.assertEqual(self.store.list_pdf_annotations(aid, page_number=1), [])

    def test_pdf_annotation_invalid_color_and_out_of_page_rects(self):
        _, attachment = add_pdf(self.store)
        aid = attachment["id"]
        rect = dict(x=.1, y=.2, w=.4, h=.05)
        saved = self.store.add_pdf_annotation(aid, 1, PAGE_ONE, rects=[rect])
        with self.assertRaisesRegex(ValueError, "颜色"):
            self.store.add_pdf_annotation(aid, 1, PAGE_ONE, color="red")
        with self.assertRaisesRegex(ValueError, "颜色"):
            self.store.update_pdf_annotation(saved["id"], color="red")
        for invalid in [dict(x=-.1), dict(h=1.1), dict(w=float("nan")), dict(x=.8), dict(y=.99)]:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "坐标"):
                self.store.add_pdf_annotation(aid, 1, PAGE_ONE, rects=[rect, rect | invalid])
        self.assertEqual(self.store.list_pdf_annotations(aid), [saved])

    def test_pdf_annotations_follow_attachment_and_permanent_item_deletion(self):
        item, first = add_pdf(self.store)
        second = self.store.add_attachment(item, first["file_path"], copy_file=True)
        for att in (first, second):
            self.store.add_pdf_annotation(att["id"], 1, PAGE_ONE)
            self.store.add_pdf_annotation(att["id"], 2, PAGE_TWO)
        self.assertTrue(self.store.delete_attachment(first["id"]))
        self.assertEqual(self.store.count_pdf_annotations(first["id"]), 0)
        self.assertTrue(self.store.trash_item(item))
        self.assertEqual(self.store.count_pdf_annotations(second["id"]), 2)
        self.assertTrue(self.store.delete_item_permanently(item))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM pdf_annotations").fetchone()[0], 0)

    def test_qa_history_exact_membership_and_deletion(self):
        store = self.store
        sources = [{"item_id": "A", "pages_used": [2]}]
        single = store.add_qa_record(["AB"], "摘要？", "简述")
        pair = store.add_qa_record(["A", "AB"], "比较？", "对比", sources=sources, model_label="writer")
        self.assertFields(pair, item_ids=["A", "AB"], sources=sources, model_label="writer", answer="对比")
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.list_qa_records(item_id="A"), [pair])
            self.assertEqual(reopened.list_qa_records(item_id="AB"), [pair, single])
            self.assertEqual(reopened.list_qa_records(limit=1), [pair])
            self.assertTrue(reopened.delete_qa_record(pair["id"]))
            self.assertFalse(reopened.delete_qa_record(pair["id"]))
        self.assertEqual(store.list_qa_records(), [single])

    def test_ai_settings_validation_partial_update_and_reopen(self):
        store = self.store
        self.assertFields(store.get_ai_settings(), mode="inherit_writing", overwrite_zotero_zh=True)
        store.save_ai_settings({"mode": "custom", "profile_id": " local ", "model": "translator", "api_key": KEY})
        self.assertEqual(store.save_ai_settings({"overwrite_zotero_zh": False}), CUSTOM)
        for bad in ([], {"mode": "other"}, {"profile_id": 12}, {"model": "a\nb"}, {"overwrite_zotero_zh": 1},
                    {"qa_mode": "other"}, {"qa_mode": "custom", "qa_model": ""}, {"qa_web_search": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                store.save_ai_settings(bad)
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.get_ai_settings(), CUSTOM)
            self.assertNotIn(KEY, reopened.ai_settings_path.read_text(encoding="utf-8"))

    def test_add_enrich_edit_and_reopen(self):
        item = self.store.add_item(TITLE, authors=["Yi Li", "Mei Wang*"], journal="Nature")
        self.assertFields(item, title=TITLE, title_zh="", authors=["Yi Li", "Mei Wang"], first_author="Yi Li",
                          corresponding_author="Mei Wang", **BUILTIN_JOURNALS["Nature"])
        edited = self.store.update_item(item["id"], title_zh=TRANSLATION, year=2024, notes="样品 A")
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.get_item(item["id"]), edited)
        self.assertFields(edited, title=TITLE, title_zh=TRANSLATION, year=2024, notes="样品 A")
        with self.assertRaises(ValueError):
            self.store.update_item(item["id"], title="  ")
        self.assertEqual(self.store.get_item(item["id"]), edited)

    def test_collection_tree_counts_and_atomic_membership(self):
        store = self.store
        parent = store.create_collection("土壤")["id"]
        child = store.create_collection("冻土", parent_id=parent)["id"]
        first = store.add_item("A", collection_ids=[parent, child, child])["id"]
        second = store.add_item("B")["id"]
        store.set_item_collections(second, [child])
        store.rename_collection(child, "高原冻土")
        folders = {c["id"]: c for c in store.list_collections()}
        self.assertFields(folders[child], parent_id=parent, name="高原冻土", item_count=2)
        self.assertEqual(folders[parent]["item_count"], 1)
        self.assertCountEqual([x["id"] for x in store.list_items(collection_id=child)], [first, second])
        with self.assertRaises(ValueError):
            store.set_item_collections(first, [parent, "missing"])
        self.assertCountEqual(store.get_item(first)["collection_ids"], [parent, child])
        store.trash_item(second)
        self.assertTrue(store.delete_collection(parent))
        folder, = store.list_collections()
        self.assertFields(folder, id=child, parent_id=None, item_count=1)
        self.assertTrue(store.delete_collection(child))
        self.assertEqual(store.get_item(first)["collection_ids"], [])
        self.assertEqual(store.list_items(view="unfiled")[0]["id"], first)

    def test_fts_bilingual_fields_doi_filters_and_reindex(self):
        store = self.store
        paper = store.add_item(TITLE, title_zh=TRANSLATION, first_author="Zhang", corresponding_author="Johnson",
                               journal="Biogeosciences", doi=DOI, **METRICS)
        store.add_item("Unrelated", doi="10.1234/soil.43")
        for query in ("冻土", "PERMAFROST", "Zhang", "Johnson", "Biogeosciences", DOI.upper(), "Q2", "生态学"):
            with self.subTest(query=query):
                self.assertEqual([x["id"] for x in store.search_items(query)], [paper["id"]])
        self.assertEqual(store.search_items(journal="geo", quartile="3区"), [paper])
        self.assertEqual(store.search_items(quartile="Q4"), [])
        # Substring fallback cannot match these terms across different fields.
        self.assertEqual(store.search_items("Johnson 冻土"), [paper])
        store.update_item(paper["id"], title_zh="堆肥动力学")
        self.assertFalse(store.search_items("冻土"))
        self.assertEqual(store.search_items("堆肥")[0]["id"], paper["id"])

    def test_list_combined_filters_numeric_order_and_match_count(self):
        store = self.store
        first = store.add_item("Soil A", year=2023, impact_factor="9.9", jcr_quartile="SCI Q2")
        second = store.add_item("Soil B", year=2025, impact_factor="10.5", jcr_quartile="SCI Q2")
        other = store.add_item("Soil C", year=2024, jcr_quartile="SCI Q2")
        store.set_read_status([other["id"]], True)
        options = dict(query="soil", year_from=2023, year_to=2025, read_status="unread", quartile="Q2",
                       attachment="none", sort="if_desc", limit=1)
        page = store.export_state(**options)
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["items"], [second])
        self.assertEqual(store.export_state(**options, offset=1)["items"], [first])
        self.assertEqual(store.export_state(**options, offset=2)["total"], 2)
        self.assertEqual(store.list_items(sort="year_asc", year_to=2023), [first])
        self.assertEqual([i["title"] for i in store.list_items(sort="if_asc")], ["Soil A", "Soil B", "Soil C"])

    def test_recent_trash_restore_permanent_delete_and_empty(self):
        store = self.store
        folder = store.create_collection("Papers")["id"]
        first = store.add_item("First", collection_ids=[folder])["id"]
        other = store.add_item("Second")["id"]
        self.assertEqual(store.export_state()["counts"], {"all": 2, "recent": 0, "unfiled": 1, "trash": 0})
        self.assertEqual([i["id"] for i in store.list_items(view="unfiled")], [other])
        with patch("fireflyccw.writing.library_store.utc_now", side_effect=["2025-01-01", "2025-01-02"]):
            store.mark_opened(other)
            self.assertTrue(store.mark_opened(first)["is_read"])
        self.assertEqual([i["id"] for i in store.list_items(view="recent")], [first, other])
        store.trash_item(first)
        self.assertEqual(store.export_state()["counts"], {"all": 1, "recent": 1, "unfiled": 1, "trash": 1})
        self.assertEqual(store.list_items(view="trash")[0]["id"], first)
        self.assertEqual(store.search_items("First"), [])
        self.assertTrue(store.restore_item(first))
        self.assertFields(store.search_items("First")[0], trashed=False, trashed_at="", collection_ids=[folder])
        store.trash_item(first)
        self.assertTrue(store.delete_item_permanently(first))
        self.assertIsNone(store.get_item(first))
        store.trash_item(other)
        store.add_item("Keep")
        self.assertEqual(store.empty_trash(), 1)
        self.assertIsNone(store.get_item(other))
        self.assertEqual([i["title"] for i in store.list_items()], ["Keep"])
        self.assertEqual(store.empty_trash(), 0)

    def test_managed_collisions_cleanup_and_linked_originals(self):
        store = self.store
        item = store.add_item("Copies")["id"]
        originals, copies = [], []
        for manager in ("Zotero", "EndNote"):
            pdf = self.root / manager / "样本..v1.pdf"
            pdf.parent.mkdir()
            pdf.write_bytes(manager.encode())
            originals.append(pdf)
            entry = store.add_attachment(item, str(pdf), copy_file=True)
            target = Path(entry["file_path"])
            self.assertFields(entry, link_mode="managed", filename=target.name, size_bytes=len(manager))
            self.assertEqual(target.parent, store.attachments_dir / item)
            self.assertNotIn("..", target.name)
            copies.append(target)
            linked = store.add_attachment(item, str(pdf), copy_file=False)
            self.assertEqual(linked["link_mode"], "linked")
            if manager == "Zotero":
                self.assertTrue(store.delete_attachment(linked["id"]))
                self.assertTrue(pdf.exists())
        self.assertNotEqual(*copies)
        self.assertEqual([p.read_bytes() for p in copies], [b"Zotero", b"EndNote"])
        self.assertTrue(store.delete_attachment(entry["id"]))
        self.assertFalse(copies[1].exists())
        store.trash_item(item)
        self.assertTrue(copies[0].exists())
        store.empty_trash()
        self.assertFalse(copies[0].exists())
        self.assertEqual([p.read_bytes() for p in originals], [b"Zotero", b"EndNote"])

    def test_snapshot_idempotence_local_edits_and_changed_external_values(self):
        store = self.store
        source = store.upsert_source("zotero_local", "Desktop")["id"]
        pdf = self.root / "paper.pdf"
        pdf.write_bytes(b"original")
        folders = [{"external_key": "C", "name": "Child", "parent_external_key": "P"},
                   {"external_key": "P", "name": "Parent"}]
        entry = dict(external_key="X", title=TITLE, title_zh="旧译", corresponding_author="Yi Li",
                     collection_external_keys=["C"], journal="Nature", **METRICS,
                     attachments=[{"external_key": "F", "file_path": str(pdf)}])

        def sync():
            return store.sync_external_snapshot(source, collections=folders, items=[entry], remove_missing=True)

        self.assertFields(sync(), added=1, updated=0, attachments=1)
        item, = store.list_items()
        self.assertFields(item, title_zh="旧译", title_zh_source="external")
        entry["title_zh"] = "更新的导入译名"
        sync()
        self.assertFields(store.get_item(item["id"]), title_zh=entry["title_zh"], title_zh_source="external")
        child, parent = store.list_collections()
        self.assertEqual(child["parent_id"], parent["id"])
        manual = dict(title_zh=TRANSLATION, corresponding_author="Mei Wang", impact_factor="9.3",
                      jcr_quartile="SCI Q1", cas_partition="中科院 地球科学1区")
        local = store.create_collection("Personal")["id"]
        store.update_item(item["id"], **manual, collection_ids=[child["id"], local])
        managed = store.add_attachment(item["id"], str(pdf))
        store.mark_opened(item["id"])
        for _ in range(2):
            self.assertFields(sync(), added=0, updated=1, total_items=1)
            saved, = store.list_items()
            self.assertFields(saved, id=item["id"], is_read=True, **manual)
            self.assertCountEqual(saved["collection_ids"], [local, child["id"]])
            self.assertEqual(saved["attachments"], [*item["attachments"], managed])
        entry.update(title_zh="外部新译", impact_factor="4.8", attachments=[])
        sync()
        saved = store.get_item(item["id"])
        self.assertFields(saved, **dict(manual, impact_factor="4.8"), title_zh_source="manual", attachments=[managed])
        store.update_item(item["id"], title_zh="模型精译", title_zh_source="ai")
        entry.update(title_zh="再次导入的劣译", impact_factor="5.2")
        sync()
        self.assertFields(store.get_item(item["id"]), title_zh="模型精译", title_zh_source="ai", impact_factor="5.2")
        self.assertEqual(Path(managed["file_path"]).read_bytes(), b"original")
        self.assertTrue(pdf.exists())

    def test_duplicate_external_key_rolls_back_whole_snapshot(self):
        source = self.store.upsert_source("zotero_local", "Desktop")["id"]
        entry = {"external_key": "X", "title": TITLE}
        with self.assertRaisesRegex(ValueError, "重复"):
            self.store.sync_external_snapshot(source, collections=[{"external_key": "C", "name": "New"}],
                                              items=[entry, entry])
        self.assertEqual(self.store.list_items(), [])
        self.assertEqual(self.store.list_collections(), [])
        self.assertEqual(self.store.search_items("Permafrost"), [])

    def test_secrets_are_separate_from_public_state(self):
        store = self.store
        source = store.upsert_source("zotero_web", "Cloud", config={
            "user_id": "123", "api_key": KEY, "options": [{"Zotero-API-Key": KEY, "token": KEY}],
        })
        sid = source["id"]
        self.assertFalse(source["has_api_key"])
        self.assertNotIn(KEY, json.dumps(source))
        store.set_source_secret(sid, KEY)
        self.assertEqual(json.loads((store.library_dir / "secrets.json").read_text("utf-8")), {sid: KEY})
        store.update_source_sync_status(sid, status="error", error=f"denied: {KEY}")
        store.upsert_source("zotero_web", f"Cloud {KEY}", f"https://example.test/?key={KEY}", source_id=sid)
        self.assertTrue(store.list_sources()[0]["has_api_key"])
        self.assertEqual(store.export_state()["sources"], store.list_sources())
        self.assertNotIn(KEY, json.dumps(store.export_state()))
        self.assertNotIn(KEY, "\n".join(store.db.iterdump()))
        store.delete_source(sid)
        self.assertEqual(store.get_source_secret(sid), "")

    def test_key_bound_after_source_creation_is_redacted_in_joined_item_names(self):
        sid = self.store.upsert_source("zotero_web", f"My Zotero {KEY}")["id"]
        self.store.add_item("Paper", source_id=sid)
        self.store.set_source_secret(sid, KEY)
        state = self.store.export_state()
        self.assertNotIn(KEY, json.dumps(state))
        self.assertEqual(state["items"][0]["source_name"], state["sources"][0]["name"])
        self.assertNotIn(KEY, "\n".join(self.store.db.iterdump()))


def myisam_form(columns, nullable=()):
    """Minimal MySQL 5.x descriptors for INT and MEDIUMTEXT/MEDIUMBLOB columns."""
    names = b"\xff" + b"\xff".join(name.encode() for name in columns) + b"\xff\0"
    form = 4096
    frm = bytearray(form + 288 + 17 * len(columns))
    frm[:8] = b"\xfe\x01\x0a\x09\x03\x00\x00\x10"
    frm[64:67] = b"//\0"
    struct.pack_into("<I", frm, 67, form)
    struct.pack_into("<H", frm, form + 258, len(columns))
    struct.pack_into("<H", frm, form + 268, len(names))
    struct.pack_into("<H", frm, form + 282, len(nullable))
    for index, name in enumerate(columns):
        pos = form + 288 + 17 * index
        integer = name in ("id", "code", "subcode")
        struct.pack_into("<H", frm, pos + 3, 11 if integer else 65535)
        struct.pack_into("<H", frm, pos + 8, 0x8000 if name in nullable else 0)
        frm[pos + 13] = 3 if integer else 250
    return frm + names


def create_myisam_library(library):
    library.touch()
    data = library.with_suffix(".Data")
    rdb = data / "rdb"
    rdb.mkdir(parents=True)
    pdf = data / "PDF" / "42" / "paper.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(make_pdf(PAGE_ONE))
    columns = ["id", "translated_title", "author", "title", "secondary_title",
               "electronic_resource_number", "link_to_pdf", "keywords", "abstract"]
    (rdb / "refs.frm").write_bytes(myisam_form(columns, nullable=columns[1:]))

    def medium(text):
        raw = text.encode("utf-8") if isinstance(text, str) else text
        return len(raw).to_bytes(3, "little") + raw

    def complete(row):
        return struct.pack(">BH", 1, len(row)) + row

    def record(ident, title):
        # Two pack bytes (empty abstract, bit 8), then SQL NULL bit 0 for
        # translated_title. Its physical payload must still be consumed.
        return b"\x00\x01\x01" + struct.pack("<I", ident) + b"".join(map(medium, [
            "ignored", "Li, Yi\rWang, Mei*", title, "Food Research International",
            "doi:" + DOI, "internal-pdf://42/paper.pdf", "IF 3.7\rSCI Q2\r" + CAS,
        ]))

    # A complete row and a split row whose absolute link skips a deleted block.
    single = record(43, "Companion paper")
    first = complete(single)
    deleted = b"\x00\x00\x00\x20" + b"\xff" * 28
    row = record(42, TITLE)
    cut = row.index(TITLE.encode()) + 4
    link = len(first) + 13 + cut + len(deleted)
    head = struct.pack(">BHHQ", 5, len(row), cut, link) + row[:cut]
    tail = struct.pack(">BH", 7, len(row) - cut) + row[cut:]
    (rdb / "refs.MYD").write_bytes(first + head + deleted + tail + complete(record(0x80FF, "High byte")))

    # Put value before code and the list before its spec. X9 mixes a big-endian
    # version marker with a little-endian count and IDs containing non-UTF-8 bytes.
    (rdb / "misc.frm").write_bytes(myisam_form(["value", "code", "subcode"]))
    group_set = "<groupset><ids><id>set</id><name>土壤</name></ids><members><member>g</member></members></groupset>"
    group = "<group><ids><id>g</id><name>采样</name></ids></group>"
    members = struct.pack(">I", 2) + struct.pack("<III", 2, 42, 0x80FF)
    (rdb / "misc.MYD").write_bytes(b"".join(
        complete(b"\x00" + medium(value) + struct.pack("<II", code, subcode))
        for code, subcode, value in [(16, 1, members), (17, 9, group_set), (15, 1, group)]
    ))
    return pdf


class LibraryConnectorsTests(OfflineTest):
    def test_endnote_myisam_direct_discovery_deleted_and_chained_records(self):
        library = self.root / "Legacy.enl"
        pdf = create_myisam_library(library)
        found, = connectors.detect_endnote_libraries(extra_roots=[self.root])
        self.assertFields(found, engine="myisam", path=str(library), has_pdf_dir=True,
                          db_path=str(library.with_suffix(".Data") / "rdb" / "refs.MYD"))
        single, paper, high = connectors.read_endnote_local(found["path"])["items"]
        self.assertFields(high, external_key=str(0x80FF), title="High byte")
        self.assertFields(single, external_key="43", title="Companion paper")
        self.assertFields(paper, external_key="42", title=TITLE, title_zh="", abstract="",
                          authors=["Li, Yi", "Wang, Mei"], first_author="Li, Yi", corresponding_author="Wang, Mei",
                          journal="Food Research International", doi=DOI, **METRICS)
        attachment, = paper["attachments"]
        self.assertFields(attachment, file_path=str(pdf), link_mode="linked", mime_type="application/pdf")

    def test_endnote_x9_binary_group_members_and_parent_survive_sync(self):
        library = self.root / "Groups.enl"
        create_myisam_library(library)
        snapshot = connectors.read_endnote_local(library)
        groups = {g["external_key"]: g for g in snapshot["collections"]}
        self.assertFields(groups["set"], name="土壤", parent_external_key=None)
        self.assertFields(groups["g"], name="采样", parent_external_key="set")
        self.assertEqual({i["external_key"]: i["collection_external_keys"] for i in snapshot["items"]},
                         {"43": [], "42": ["g"], str(0x80FF): ["g"]})
        with open_library_store(self.root) as store:
            sid = store.upsert_source("endnote_local", "X9", str(library))["id"]
            self.assertFields(connectors.sync_source_into_store(store, sid), added=3, collections=2)
            saved = {g["external_key"]: g for g in store.list_collections(sid)}
            self.assertFields(saved["set"], parent_id=None, item_count=0)
            self.assertFields(saved["g"], parent_id=saved["set"]["id"], item_count=2)
            self.assertCountEqual([i["external_key"] for i in store.list_items(collection_id=saved["g"]["id"])],
                                  ["42", str(0x80FF)])

    def test_endnote_registry_recent_library_precedes_home_scan(self):
        recent = self.root / "Recent.enl"
        home = self.root / "profile"
        scanned = home / "Documents" / "Scanned.enl"
        scanned.parent.mkdir(parents=True)
        for path in (recent, scanned):
            create_myisam_library(path)
        registry = MagicMock()

        def open_key(hive, key):
            if hive != registry.HKEY_CURRENT_USER or key != r"Software\ISI ResearchSoft\EndNote\Recent Libraries":
                raise FileNotFoundError
            return registry.handle

        registry.OpenKey.side_effect = open_key
        registry.QueryInfoKey.return_value = (0, 1, 0)
        registry.EnumValue.return_value = ("Library1", f'"{recent}"', 1)
        windows = SimpleNamespace(name="nt", path=os.path, listdrives=lambda: [])
        with patch.dict("sys.modules", winreg=registry), patch.object(connectors, "os", windows), \
                patch.object(Path, "home", return_value=home):
            found = connectors.detect_endnote_libraries()
        registry.EnumValue.assert_called_once_with(registry.handle.__enter__.return_value, 0)
        self.assertEqual([f["path"] for f in found], [str(recent), str(scanned)])
        self.assertEqual(found[0]["engine"], "myisam")

    def test_zotero_live_wal_snapshot_and_sync(self):
        root, desktop, pdf = self.zotero()
        self.assertGreater((root / "zotero.sqlite-wal").stat().st_size, 32)
        # An active writer must neither block us nor expose its uncommitted edit.
        desktop.execute("UPDATE itemDataValues SET value='Uncommitted' WHERE valueID=1")
        snapshot = connectors.read_zotero_local(root)
        self.assertCountEqual(snapshot["collections"], [
            {"external_key": "ROOT", "parent_external_key": None, "name": "土壤"},
            {"external_key": "FROST", "parent_external_key": "ROOT", "name": "冻土"},
        ])
        items = {i["external_key"]: i for i in snapshot["items"]}
        self.assertEqual(set(items), {"PAPER", "OLD"})
        self.assertFields(items["OLD"], trashed=True, title="Discarded")
        paper = items["PAPER"]
        self.assertFields(paper, title=TITLE, title_zh=TRANSLATION, journal="Biogeosciences", year=2024,
                          doi=DOI, authors=["Yi Li", "Mei Wang"], first_author="Yi Li", corresponding_author="Mei Wang",
                          notes="Carbon & ice", trashed=False, collection_external_keys=["FROST"], **METRICS)
        self.assertCountEqual(paper["tags"], ["IF 3.7", "SCI Q2", CAS])
        attachment, = paper["attachments"]
        self.assertFields(attachment, file_path=str(pdf), link_mode="linked", mime_type="application/pdf")
        with open_library_store(self.root) as store:
            sid = store.upsert_source("zotero_local", "Zotero", str(root))["id"]
            self.assertFields(connectors.sync_source_into_store(store, sid), added=2, total_items=1, attachments=1)
            self.assertFields(store.get_source(sid), last_sync_status="ok", item_count=1)
            folders = {c["external_key"]: c for c in store.list_collections(sid)}
            self.assertFields(folders["FROST"], parent_id=folders["ROOT"]["id"], item_count=1)
            saved, = store.list_items(collection_id=folders["FROST"]["id"])
            self.assertFields(saved, title=TITLE, title_zh=TRANSLATION, source_id=sid, **METRICS)
            self.assertEqual(store.list_items(view="trash")[0]["external_key"], "OLD")
            self.assertTrue(store.delete_attachment(saved["attachments"][0]["id"]))
            self.assertIn(b"Zotero original", pdf.read_bytes())
        self.assertTrue(desktop.in_transaction)
        self.assertEqual(desktop.execute("SELECT value FROM itemDataValues WHERE valueID=1").fetchone()[0],
                         "Uncommitted")

    def test_zotero_local_and_cloud_api_pagination_and_children(self):
        pdf = self.root / "sample.pdf"
        pdf.write_bytes(b"local")
        for local in (True, False):
            with self.subTest(local=local):
                base = "http://127.0.0.1:23119/api/users/0" if local else "https://api.zotero.org/groups/42"
                pages = [
                    response([{"key": "C", "data": {"name": "Ice"}}], total=1),
                    response([{"key": "A", "data": {
                        "title": TITLE, "collections": ["C"], "extra": f"titleTranslation: {TRANSLATION}",
                        "creators": [{"firstName": "Mei", "lastName": "Wang"}], "tags": [{"tag": "IF 3.7"}],
                    }, "meta": {"numChildren": 2}}], total=2),
                    response([{"key": "B", "data": {"title": "Second"}, "meta": {"numChildren": 0}}], total=2),
                    response([{"key": "N", "data": {"itemType": "note", "note": "<p>Note</p>"}},
                              {"key": "F", "data": {"itemType": "attachment", "filename": pdf.name,
                                                   "linkMode": "imported_file"}}]),
                ]
                if local:
                    pages.append(response(pdf.as_uri().encode()))
                with patch.object(connectors, "urlopen", side_effect=pages) as http:
                    snapshot = (connectors.read_zotero_local_api() if local else
                                connectors.read_zotero_web_api("42", KEY, library_type="groups"))
                requests = [call.args[0] for call in http.call_args_list]
                self.assertEqual(len(requests), len(pages))
                for request in requests:
                    self.assertTrue(request.full_url.startswith(base + "/"))
                    self.assertNotIn(KEY, request.full_url)
                    self.assertEqual(request.get_header("Zotero-api-key"), None if local else KEY)
                self.assertEqual([parse_qs(urlsplit(r.full_url).query)["start"] for r in requests[1:3]],
                                 [["0"], ["1"]])
                self.assertIn("/items/A/children?", requests[3].full_url)
                self.assertFields(snapshot["collections"][0], external_key="C", name="Ice")
                a, b = snapshot["items"]
                self.assertFields(a, title=TITLE, title_zh=TRANSLATION, collection_external_keys=["C"],
                                  first_author="Mei Wang", impact_factor="3.7", notes="Note")
                self.assertEqual(b["title"], "Second")
                file, = a["attachments"]
                if local:
                    self.assertEqual(Path(file["file_path"]), pdf)
                    self.assertEqual(file["link_mode"], "linked")
                else:
                    self.assertFields(file, file_path=base + "/items/F/file", link_mode="external_url")

    def test_zotero_push_payload_and_authentication_failures(self):
        item = {"title": TITLE, "authors": ["Yi Li", "Wang, Mei"], "doi": DOI, "year": 2024, "journal": "EST"}
        with patch.object(connectors, "urlopen", return_value=response({"successful": {"0": {"key": "NEW"}}})) as http:
            self.assertEqual(connectors.push_item_to_zotero_web_api("42", KEY, item), {"external_key": "NEW"})
        request = http.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://api.zotero.org/users/42/items")
        self.assertEqual(request.get_header("Zotero-api-key"), KEY)
        record, = json.loads(request.data)
        self.assertFields(record, DOI=DOI, date="2024", publicationTitle="EST", title=TITLE, creators=[
            {"creatorType": "author", "firstName": "Yi", "lastName": "Li"},
            {"creatorType": "author", "firstName": "Mei", "lastName": "Wang"},
        ])
        for code, operation, args in [(401, connectors.read_zotero_web_api, ()),
                                      (403, connectors.push_item_to_zotero_web_api, (item,))]:
            error = HTTPError(f"https://example.test/?key={KEY}", code, KEY, {}, None)
            with self.subTest(code=code), patch.object(connectors, "urlopen", side_effect=error):
                with self.assertRaisesRegex(connectors.ConnectorError, "拒绝") as failed:
                    operation("42", KEY, *args)
                self.assertNotIn(KEY, str(failed.exception))
                self.assertIsNone(failed.exception.__context__)

    def test_endnote_local_groups_internal_pdf_and_sync(self):
        library = self.root / "Research.enl"
        library.touch()
        data = library.with_suffix(".Data")
        pdf = data / "PDF" / "12345" / "demo.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"EndNote original")
        (data / "sdb").mkdir()
        with closing(sqlite3.connect(data / "sdb" / "sdb.eni")) as desktop:
            desktop.executescript("""
                CREATE TABLE refs(id INTEGER PRIMARY KEY, title TEXT, translated_title TEXT, author TEXT,
                                  secondary_title TEXT, year TEXT, electronic_resource_number TEXT, trash_state INTEGER);
                CREATE TABLE groups(group_id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE group_refs(group_id INTEGER, refs_id INTEGER);
                CREATE TABLE file_res(refs_id INTEGER, file_path TEXT);
                INSERT INTO groups VALUES (7,'堆肥研究');
                INSERT INTO group_refs VALUES (7,12345);
                INSERT INTO file_res VALUES (12345,'internal-pdf://12345/demo.pdf');
                INSERT INTO file_res VALUES (12345,'internal-pdf://../stray.pdf');
                INSERT INTO refs VALUES (12345,'Compost','堆肥','Li, Yi;Wang, Mei*','Waste Management',
                                         '2023','doi:10.1234/soil.42',0);
            """)
        snapshot = connectors.read_endnote_local(library)
        group, = snapshot["collections"]
        self.assertFields(group, external_key="7", name="堆肥研究")
        paper, = snapshot["items"]
        self.assertFields(paper, title="Compost", title_zh="堆肥", first_author="Li, Yi",
                          corresponding_author="Wang, Mei", journal="Waste Management", year=2023, doi=DOI,
                          collection_external_keys=["7"])
        attachment, = paper["attachments"]
        self.assertFields(attachment, file_path=str(pdf), link_mode="linked")
        with open_library_store(self.root) as store:
            sid = store.upsert_source("endnote_local", "Research", str(library))["id"]
            self.assertFields(connectors.sync_source_into_store(store, sid), added=1, attachments=1, collections=1)
            folder, = store.list_collections(sid)
            saved, = store.list_items(collection_id=folder["id"])
            self.assertFields(saved, title_zh="堆肥", external_key="12345", **BUILTIN_JOURNALS["Waste Management"])
            self.assertEqual(saved["attachments"][0]["file_path"], str(pdf))
            store.delete_source(sid, remove_items=True)
            self.assertFalse(store.list_items())
            self.assertEqual(pdf.read_bytes(), b"EndNote original")

    def test_import_text_formats(self):
        xml = """<xml><records><record><rec-number>42</rec-number>
            <titles><title><style>Carbon</style> cycle</title><translated-title>碳循环</translated-title>
            <secondary-title>Nature</secondary-title></titles>
            <contributors><authors><author>Yi Li</author></authors></contributors>
            <dates><year>2024</year></dates><electronic-resource-num>10.1234/soil.42</electronic-resource-num>
            </record></records></xml>"""
        bib = """@string{venue = "Nature"}
            @article{li, title={Carbon cycle}, title_zh={碳循环}, journal=venue,
                     author={Yi Li and {Soil and Ice Group}}, year=2024, doi={10.1234/soil.42}}"""
        ris = ("TY  - JOUR\nTI  - Carbon cycle\nTT  - 碳循环\nAU  - Yi Li\nJO  - Nature\nPY  - 2024/01/01\n"
               "SP  - 12\nEP  - 19\nDO  - https://doi.org/10.1234/soil.42\nER  -\n")
        enw = "%0 Journal Article\n%T Carbon cycle\n%H 碳循环\n%A Yi Li\n%J Nature\n%D 2024\n%R doi:10.1234/soil.42"
        csl = json.dumps([{"title": "Carbon cycle", "translated-title": "碳循环", "container-title": ["Nature"],
                           "author": [{"given": "Yi", "family": "Li"}], "issued": {"date-parts": [[2024, 3]]},
                           "DOI": DOI, "type": "article-journal"}])
        for ext, parser, text in [
            ("xml", connectors.parse_endnote_xml, xml), ("bib", connectors.parse_bibtex, bib),
            ("ris", connectors.parse_ris, ris), ("enw", connectors.parse_enw, enw),
            ("json", connectors.parse_csl_json, csl),
        ]:
            with self.subTest(ext=ext):
                path = self.root / f"records.{ext}"
                path.write_text(text, encoding="utf-16" if ext == "enw" else "utf-8-sig")
                snapshot = parser(text)
                self.assertEqual(connectors.import_reference_file(path), snapshot)
                paper, = snapshot["items"]
                self.assertFields(paper, title="Carbon cycle", title_zh="碳循环", doi=DOI, year=2024,
                                  journal="Nature", first_author="Yi Li", **BUILTIN_JOURNALS["Nature"])
        self.assertEqual(connectors.parse_bibtex(bib)["items"][0]["authors"], ["Yi Li", "Soil and Ice Group"])
        self.assertEqual(connectors.parse_ris(ris)["items"][0]["pages"], "12-19")
        with self.assertRaises(connectors.ConnectorError):
            connectors.parse_bibtex("@article{broken, title={unfinished")

    def test_pdf_metadata_and_link(self):
        pdf = self.root / "download.pdf"
        pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<< /Title (Frozen soil) /Author (Yi Li) >>\nendobj\n%%EOF")
        paper, = connectors.import_reference_file(pdf)["items"]
        self.assertFields(paper, title="Frozen soil", first_author="Yi Li")
        file, = paper["attachments"]
        self.assertFields(file, file_path=str(pdf), filename=pdf.name, mime_type="application/pdf", link_mode="linked")

    def test_doi_and_title_preserve_openalex_roles_and_merge_crossref(self):
        title = "Carbon cycle in frozen soil"
        work = {
            "title": title, "doi": "https://doi.org/" + DOI, "type": "article",
            "authorships": [
                {"author_position": "first", "author": {"display_name": "Yi Li"}},
                {"author_position": "middle", "author": {"display_name": "Mei Wang"}, "is_corresponding": True},
                {"author_position": "last", "author": {"display_name": "Alex Doe"}},
            ],
            "primary_location": {"source": {"display_name": "The Cryosphere", "issn_l": "1234-567X"}},
        }
        crossref = {"title": [title], "DOI": DOI, "volume": "17", "page": "5-9", "issued": {"date-parts": [[2024]]}}
        for query in ("https://doi.org/" + DOI, title):
            with self.subTest(query=query):
                by_title = query == title
                pages = [
                    response({"results": [work]} if by_title else work),
                    response({"message": {"items": [crossref]} if by_title else crossref}),
                ]
                with patch.object(literature, "urlopen", side_effect=pages) as http:
                    paper = connectors.lookup_reference_metadata(query, literature_settings={})
                self.assertEqual([urlsplit(c.args[0].full_url).hostname for c in http.call_args_list],
                                 ["api.openalex.org", "api.crossref.org"])
                self.assertFields(paper, title=title, doi=DOI, first_author="Yi Li", corresponding_author="Mei Wang",
                                  journal="The Cryosphere", issn="1234-567X", year=2024, volume="17", pages="5-9",
                                  **BUILTIN_JOURNALS["The Cryosphere"])

    def test_arxiv_exact_id_after_unrelated_search_hit(self):
        feed = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
            <id>https://arxiv.org/abs/2401.12345v2</id><title>Ice model</title>
            <author><name>Yi Li</name></author><published>2024-01-12</published></entry></feed>"""
        with patch.object(literature, "urlopen", side_effect=[
            response(feed.replace(b"12345", b"54321")), response(feed),
        ]) as http:
            paper = connectors.lookup_reference_metadata("arXiv:2401.12345", literature_settings={},
                                                         allow_online_metrics=False)
        self.assertIn("id_list=2401.12345", http.call_args.args[0].full_url)
        self.assertFields(paper, first_author="Yi Li", title="Ice model", item_type="preprint", journal="arXiv",
                          external_key="2401.12345v2", year=2024)

    def test_citations(self):
        paper = dict(title="Ice & carbon", authors=["Yi Li", "Mei Wang"], year=2024, journal="Nature",
                     volume="10", issue="2", pages="3-9", doi=DOI)
        bib = connectors.format_citation(paper, "bibtex")
        self.assertTrue(bib.startswith("@article{"))
        self.assertIn(r"title = {Ice \& carbon}", bib)
        self.assertFields(connectors.parse_bibtex(bib)["items"][0], **paper)
        self.assertEqual(connectors.format_citation(paper, "gbt7714"),
                         f"Yi Li, Mei Wang. Ice & carbon[J]. Nature, 2024, 10(2): 3-9. DOI: {DOI}.")
        self.assertEqual(connectors.format_citation(paper, "apa"),
                         f"Li, Y., & Wang, M. (2024). Ice & carbon. Nature, 10(2), 3–9. https://doi.org/{DOI}")


class QtLibraryTest(OfflineTest):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def assertNativeSelection(self, hit, raw, text):
        self.assertEqual(hit["text"], text)
        self.assertEqual(raw[hit["start_idx"]:hit["end_idx"]], text)
        self.assertIn(SAMPLE, hit["context_text"])
        self.assertNotIn(CAPTION, hit["context_text"])
        self.assertTrue(hit["rects"])
        for rect in hit["rects"]:
            self.assertTrue(0 <= rect["x"] < rect["x"] + rect["w"] <= 1, rect)
            self.assertTrue(0 <= rect["y"] < rect["y"] + rect["h"] <= 1, rect)


class ExternalLinkTests(QtLibraryTest):
    def test_bridge_external_url_validation_and_browser_failure(self):
        opened = []
        bridge = window.ConversationBridge(None, root=self.root, open_external_url=opened.append)
        self.addCleanup(bridge.store.close)
        self.addCleanup(bridge.stop_memory)
        urls = [f"https://doi.org/{NATURE_DOI}", "http://example.com/a?b=1"]
        for url in urls:
            self.assertEqual(self.success(bridge.openExternalUrl(url))["url"], url)
        self.assertEqual(opened, [QUrl(url) for url in urls])
        opened.clear()
        for url in ("javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/html,hi", "qrc:/foo",
                    "https://example.org/a\nb", "http://example.org/%0D%0A", "https:///missing", "http://"):
            with self.subTest(url=url):
                self.assertIs(json.loads(bridge.openExternalUrl(url))["ok"], False)
                self.assertEqual(opened, [])
        bridge.open_external_url = Mock(return_value=False)
        failure = json.loads(bridge.openExternalUrl(urls[0]))
        bridge.open_external_url.assert_called_once_with(QUrl(urls[0]))
        self.assertIs(failure["ok"], False)
        self.assertIn("未能打开浏览器", failure["error"])

    def test_local_page_navigation_and_single_use_popup(self):
        opened = []
        page = window.LocalPage(open_external_url=opened.append)
        self.addCleanup(page.deleteLater)
        clicked = page.NavigationType.NavigationTypeLinkClicked
        other = page.NavigationType.NavigationTypeOther
        url = QUrl(f"https://doi.org/{NATURE_DOI}")
        self.assertTrue(page.acceptNavigationRequest(QUrl.fromLocalFile(str(WEB / "index.html")), other, True))
        for blocked in (QUrl.fromLocalFile(str(self.root / "index.html")), QUrl.fromLocalFile(str(WEB / "app.js")),
                        QUrl("javascript:alert(1)"), QUrl("qrc:/foo"), QUrl("https://example.org/%0a")):
            self.assertFalse(page.acceptNavigationRequest(blocked, clicked, True))
        self.assertFalse(page.acceptNavigationRequest(url, other, True))
        self.assertEqual(opened, [])
        self.assertFalse(page.acceptNavigationRequest(url, clicked, True))
        self.assertEqual(opened, [url])
        opened.clear()
        popup = page.createWindow(page.WebWindowType.WebBrowserTab)
        self.assertIn(popup, page._external_pages)
        self.assertFalse(popup.acceptNavigationRequest(url, other, True))
        self.assertFalse(popup.acceptNavigationRequest(url, other, True))
        self.assertEqual(opened, [url])
        self.assertFalse(page._external_pages)


class PdfLayoutTests(QtLibraryTest):
    def setUp(self):
        super().setUp()
        self.path = self.root / "columns.pdf"
        self.path.write_bytes(layout_pdf())

    def test_cross_page_context_only_connects_unfinished_sentences(self):
        self.path.write_bytes(make_pdf(*SPLIT_SENTENCE, CONTROL))
        tail, head = SPLIT_SENTENCE
        first, second = [pdf_layout.extract_pdf_page_layout(self.path, n, include_image=False)["blocks"][0]
                         for n in (1, 2)]
        empty = dict(prev_page_tail="", next_page_head="", first_block_id="", last_block_id="")
        self.assertEqual(pdf_layout.extract_cross_page_context(self.path, 1),
                         dict(empty, next_page_head=head, last_block_id=first["id"]))
        self.assertEqual(pdf_layout.extract_cross_page_context(self.path, 2),
                         dict(empty, prev_page_tail=tail, first_block_id=second["id"]))
        self.assertEqual(pdf_layout.extract_cross_page_context(self.path, 3), empty)

    def test_pdf_abbreviation_scan_deduplicates_and_stops_at_references(self):
        self.path.write_bytes(make_pdf(*SPLIT_SENTENCE, "Soil organic carbon (SOC) in samples (2024).",
                                       "References", "Total nitrogen (TN)."))
        self.assertEqual(pdf_layout.extract_pdf_abbreviations(self.path, max_pages=1), [SOC])
        self.assertEqual(pdf_layout.extract_pdf_abbreviations(self.path), [SOC, DOC])

    def test_caption_detects_vector_plot_and_crops_high_resolution_ink(self):
        self.path.write_bytes(layout_pdf(figure=True))
        page = pdf_layout.extract_pdf_page_layout(self.path, 1, include_image=False)
        plot, = page["figures"]
        caption = next(b for b in page["blocks"] if b["text"] == CAPTION)
        self.assertFields(plot, kind="figure", label="Figure 1", caption=CAPTION, caption_block_id=caption["id"])
        x, y, w, h = (plot[k] for k in "xywh")
        for edge, expected in zip((612*x, 792*y, 612*(x+w), 792*(y+h)), (68, 124, 280, 264), strict=True):
            self.assertAlmostEqual(edge, expected, delta=8)
        self.assertEqual(pdf_layout.extract_pdf_page_layout(self.path, 2, include_image=False)["figures"], [])
        crop = pdf_layout.render_pdf_region(self.path, 1, x, y, w, h)
        header, payload = crop["image_data_url"].split(",", 1)
        self.assertIn(header, ("data:image/png;base64", "data:image/jpeg;base64"))
        image = QImage.fromData(base64.b64decode(payload, validate=True))
        self.assertFields(crop, page_number=1, width=image.width(), height=image.height())
        self.assertGreater(image.width(), 1200)
        self.assertAlmostEqual(image.height(), image.width() * (792 * h) / (612 * w), delta=2)
        self.assertLess(image.pixelColor(image.width() // 2, image.height() // 2).red(), 100)
        for coords in ((-1, y, w, h), (x, 1, w, h), (x, y, 0, h), (x, y, w, float("nan"))):
            with self.subTest(coords=coords), self.assertRaisesRegex(pdf_layout.PdfLayoutError, "裁剪区域无效"):
                pdf_layout.render_pdf_region(self.path, 1, *coords)

    def test_all_page_sizes_and_default_high_resolution_jpeg(self):
        self.path.write_bytes(layout_pdf(second_size=(792, 612)))
        self.assertEqual(pdf_layout.get_pdf_page_sizes(self.path), [
            {"page": 1, "width": 612, "height": 792}, {"page": 2, "width": 792, "height": 612},
        ])
        save = QImage.save
        encodings = []

        def record_save(image, device, fmt, quality):
            encodings.append((fmt, quality))
            return save(image, device, fmt, quality)

        with patch.object(QImage, "save", record_save):
            page = pdf_layout.extract_pdf_page_layout(self.path, 1)
        self.assertEqual(encodings, [("JPEG", 95)])
        prefix, encoded = page["image_data_url"].split(",", 1)
        self.assertEqual(prefix, "data:image/jpeg;base64")
        image = QImage.fromData(base64.b64decode(encoded, validate=True), "JPEG")
        self.assertGreater(image.width(), 1400)
        self.assertEqual(image.height(), round(image.width() * 792 / 612))

    def test_native_word_phrase_and_sentence_selection(self):
        raw = pdf_layout.extract_pdf_page_layout(self.path, 1, include_image=False)["raw_text"]
        for text, left, right in [("soil", 101, 115), ("soil samples", 101, 155), (SAMPLE, 40, 221)]:
            with self.subTest(text=text):
                hit = pdf_layout.resolve_pdf_point_selection(self.path, 1, left / 612, 86 / 792, right / 612, 86 / 792)
                self.assertNativeSelection(hit, raw, text)
                rect, = hit["rects"]
                self.assertAlmostEqual(rect["x"] * 612, left, delta=2)
                self.assertAlmostEqual((rect["x"] + rect["w"]) * 612, right, delta=2)

    def test_citations_and_numeric_ranges_at_column_top_are_body_text(self):
        for text in ("2011; Mu et al., 2020b). In thaw slump-affected areas, the organic-rich",
                     "The samples were treated following Mu et al.",
                     "precipitation was 400 mm (Wu et al., 2022). The sampling sites covered",
                     "the latitude range of 34.22 to 34.99 N, the longitude range of 92.44 to"):
            self.assertFalse(pdf_layout._is_header_footer(dict(x=.06, y=.069, w=.42, h=.01, text=text), .082))
        self.assertTrue(pdf_layout._is_header_footer(dict(x=.06, y=.069, w=.9, h=.01,
                                                         text="Remote Sens. 2023, 15, 1628 3 of 19")))
        self.assertFalse(pdf_layout._TABLE_RE.match("Table S1). The vegetation types were characterized"))
        self.assertTrue(pdf_layout._TABLE_RE.match("Table S1. Sampling sites"))

    def test_two_columns_geometry_block_types_png_and_outline(self):
        page = pdf_layout.extract_pdf_page_layout(self.path, 1, max_image_width=612)
        self.assertFields(page, page_number=1, page_count=2, page_width=612, page_height=792)
        prefix, encoded = page["image_data_url"].split(",", 1)
        self.assertEqual(prefix, "data:image/png;base64")
        image = QImage.fromData(base64.b64decode(encoded, validate=True), "PNG")
        self.assertEqual((image.width(), image.height()), (612, 792))
        self.assertEqual(pdf_layout.extract_pdf_outline(self.path), [])
        lines = page["lines"]
        self.assertEqual([line["text"] for line in lines], [
            HEADER, "Methods", SAMPLE, WEIGH, TABLE, "North 12 mg South 15 mg", LABEL, CAPTION, CONTROL,
        ])
        for line in lines:
            self.assertEqual(page["raw_text"][line["start_idx"]:line["end_idx"]], line["text"])
        blocks = page["blocks"]
        self.assertEqual([(b["kind"], b["text"]) for b in blocks], [
            ("header_footer", HEADER), ("heading", "Methods"), ("figure_label", LABEL),
            ("paragraph", SAMPLE + " " + WEIGH), ("figure_caption", CAPTION),
            ("table", TABLE + " North 12 mg South 15 mg"), ("paragraph", CONTROL),
        ])
        self.assertEqual(len({b["id"] for b in blocks}), len(blocks))
        for rect in lines + blocks:
            self.assertTrue(0 <= rect["x"] < rect["x"] + rect["w"] <= 1, rect)
            self.assertTrue(0 <= rect["y"] < rect["y"] + rect["h"] <= 1, rect)
        for block, indices in zip(blocks, [[0], [1], [6], [2, 3], [7], [4, 5], [8]], strict=True):
            self.assertIs(block["translatable"], block["kind"] != "header_footer")
            self.assertTrue(0 < block["font_size_norm"] <= block["h"])
            self.assertEqual(block["line_rects"], [
                {k: lines[i][k] for k in ("x", "y", "w", "h")} for i in indices
            ])
            if indices[0] < 6:
                self.assertLess(block["x"] + block["w"], .5)
            else:
                self.assertGreater(block["x"], .5)
        second = pdf_layout.extract_pdf_page_layout(self.path, 2, include_image=False)
        self.assertFields(second, page_number=2, page_count=2, image_data_url="")
        self.assertIn(PAGE_TWO, second["paragraphs"])
        self.assertNotEqual(page["source_hash"], second["source_hash"])
        self.assertRegex(page["source_hash"], r"^v18:[0-9a-f]{24}$")

    def layout_blocks(self, rows):
        # Fix the ink bounds independently of QtPdf's font metrics and line splitting.
        lines = []
        offset = 0
        for x, y, w, h, text in rows:
            lines.append(dict(x=x, y=y, w=w, h=h, text=text, start_idx=offset, end_idx=offset + len(text)))
            offset += len(text) + 1
        groups = [pdf_layout._merge_fragments(group, 612) for group in pdf_layout._column_groups(lines)]
        return pdf_layout._cluster_blocks(groups)

    def test_cover_table_preserves_rows_merges_abstract_and_centers_banner(self):
        blocks = self.layout_blocks([
            (.415, .129, .170, .014, "--Manuscript Draft--"),
            (.075, .163, .165, .011, "Manuscript Number:"),
            (.359, .163, .120, .011, "CATENA44666"),
            (.075, .186, .110, .011, "Article Type:"),
            (.359, .186, .135, .011, "Research Paper"),
            (.075, .209, .095, .011, "Keywords:"),
            (.359, .209, .540, .011, "Hillslope thermokarst; Retrogressive thaw slump;"),
            (.359, .222, .262, .011, "Elemental profile; Qinghai-Tibet Plateau"),
            (.075, .245, .085, .011, "Abstract:"),
            (.358, .245, .539, .011, "Retrogressive thaw slumps expose permafrost soil"),
            (.358, .259, .565, .011, "along alpine hillslopes across the plateau."),
        ])
        by_text = {block["text"]: block for block in blocks}
        self.assertEqual(by_text["--Manuscript Draft--"]["align"], "center")
        self.assertIn("Manuscript Number:", by_text)
        self.assertIn("CATENA44666", by_text)
        self.assertIn("Article Type:", by_text)
        self.assertIn("Research Paper", by_text)
        self.assertIn("Hillslope thermokarst; Retrogressive thaw slump; Elemental profile; Qinghai-Tibet Plateau", by_text)
        self.assertIn("Abstract:", by_text)
        self.assertIn(
            "Retrogressive thaw slumps expose permafrost soil along alpine hillslopes across the plateau.",
            by_text,
        )

    def test_double_spaced_manuscript_isolates_line_numbers_and_merges_paragraphs(self):
        blocks = self.layout_blocks([
            (.080, .100, .022, .011, "306"),
            (.152, .100, .695, .011, "Total nitrogen displayed a depth pattern similar to carbon"),
            (.080, .137, .022, .011, "307"),
            (.152, .137, .695, .011, "across all disturbed profiles in the study region and"),
            (.080, .174, .022, .011, "308"),
            (.152, .174, .320, .011, "remained lower than controls."),
            (.080, .211, .022, .011, "309"),
            (.152, .211, .695, .011, "In contrast, inorganic carbon showed minimal difference"),
            (.080, .248, .022, .011, "310"),
            (.152, .248, .510, .011, "between disturbed and undisturbed soils."),
        ])
        translatable = [block for block in blocks if block["translatable"]]
        self.assertEqual(len(translatable), 2)
        self.assertTrue(translatable[0]["text"].startswith("Total nitrogen"))
        self.assertTrue(translatable[0]["text"].endswith("lower than controls."))
        self.assertTrue(translatable[1]["text"].startswith("In contrast"))
        self.assertTrue(translatable[1]["text"].endswith("undisturbed soils."))
        self.assertFalse(any("306" in block["text"] or "309" in block["text"] for block in translatable))

    def test_discretionary_hyphen_splits_body_from_footer_and_rejoins_words(self):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QPolygonF

        raw = (
            "RTS initiation alters hydrology,\n"
            "and vegetation cover adds substantial sed\ufffe"
            "iment, carbon, and nutrient fluxes to downstream environ\ufffe"
            "Published by Copernicus Publications."
        )
        boxes_by_text = {
            "RTS initiation alters hydrology,": QPolygonF(QRectF(310, 700, 240, 10)),
            "and vegetation cover adds substantial sed": QPolygonF(QRectF(310, 712, 240, 10)),
            "iment, carbon, and nutrient fluxes to downstream environ": QPolygonF(QRectF(310, 724, 240, 10)),
            "Published by Copernicus Publications.": QPolygonF(QRectF(48, 760, 360, 10)),
        }

        class FakeSelection:
            def __init__(self, rect):
                self._rect = rect

            def bounds(self):
                return [self._rect]

        class FakeDoc:
            def getSelectionAtIndex(self, page_index, start, length):
                piece = raw[start : start + length]
                return FakeSelection(boxes_by_text[piece])

        lines = pdf_layout._extract_lines(FakeDoc(), 0, raw, 600.0, 800.0)
        self.assertEqual(len(lines), 4)
        blocks = pdf_layout._cluster_blocks(pdf_layout._column_groups(lines))
        translatable = [b for b in blocks if b["translatable"]]
        footers = [b for b in blocks if b["kind"] == "header_footer"]
        self.assertEqual(len(translatable), 1)
        self.assertEqual(
            translatable[0]["text"],
            "RTS initiation alters hydrology, and vegetation cover adds substantial sediment, "
            "carbon, and nutrient fluxes to downstream environ-",
        )
        self.assertEqual([b["text"] for b in footers], ["Published by Copernicus Publications."])

    def test_single_spaced_indented_paragraphs_and_hanging_references_split_cleanly(self):
        blocks = self.layout_blocks([
            (.079, .084, .403, .011, "vealed any correlations between RTS position in"),
            (.079, .099, .403, .011, "the terrain and its size or activity so far (Bernhard"),
            (.079, .114, .090, .011, "et al., 2022)."),
            (.096, .130, .386, .011, "RTSs were found across a wide range of slopes,"),
            (.079, .145, .403, .011, "including on gentle terrain slopes of < 5 degrees."),
            (.079, .160, .072, .011, "son, 2000)."),
            (.096, .175, .386, .011, "RTSs occur on a great variety of slope aspects."),
            (.079, .190, .403, .011, "While some studies reported prevailing orientations,"),
            (.079, .205, .040, .011, "1969)."),
        ])
        self.assertEqual(len(blocks), 3)
        self.assertTrue(blocks[0]["text"].startswith("vealed any correlations"))
        self.assertTrue(blocks[1]["text"].startswith("RTSs were found"))
        self.assertTrue(blocks[2]["text"].startswith("RTSs occur"))
        self.assertGreater(blocks[1]["line_rects"][0]["x"] - blocks[1]["x"], 0.015)

        refs = self.layout_blocks([
            (.079, .084, .403, .011, "Huang, L., Lantz, T. C., Fraser, R. H., Willis, M."),
            (.096, .098, .386, .011, "J., and Schaefer, K.: Accuracy of Deep Learning,"),
            (.096, .112, .200, .011, "Remote Sens., 2020."),
            (.079, .126, .403, .011, "Grom, J. and Pollard, W.: High Arctic retrogressive"),
            (.096, .140, .310, .011, "thaw slump dynamics, 545-550, 2008."),
        ])
        self.assertEqual(len(refs), 2)
        self.assertTrue(refs[0]["text"].startswith("Huang, L.") and refs[0]["text"].endswith("2020."))
        self.assertTrue(refs[1]["text"].startswith("Grom, J.") and refs[1]["text"].endswith("2008."))

        prose = self.layout_blocks([
            (.516, .700, .404, .011, "The last publication in which rapid solifluction was"),
            (.516, .715, .404, .011, "mentioned in connection with the formation of"),
            (.516, .730, .155, .011, "RTS was by Yershov (1998)."),
        ])
        self.assertEqual(len(prose), 1)
        self.assertTrue(prose[0]["text"].endswith("formation of RTS was by Yershov (1998)."))

    def test_four_column_numbered_table_keeps_columns_and_rows_distinct(self):
        blocks = self.layout_blocks([
            (.099, .138, .102, .009, "Most common term"),
            (.344, .138, .101, .009, "Other related terms"),
            (.590, .138, .060, .009, "Description"),
            (.835, .138, .062, .009, "Presence in"),
            (.835, .150, .050, .009, "stabilized RTSs"),
            (.099, .200, .227, .009, "1. Headwall (Kerfoot, 1969; Egginton,"),
            (.099, .212, .180, .009, "1976; Burn and Friele, 1989)"),
            (.359, .201, .207, .009, "– Backwall (Lamothe and St-Onge,"),
            (.373, .213, .140, .009, "1961; Worsley, 1999)"),
            (.590, .200, .228, .009, "A steep retreating wall consisting of"),
            (.590, .212, .190, .009, "ablating ice at the back of the RTS"),
            (.835, .202, .008, .006, "−"),
            (.099, .240, .227, .009, "2. Slump floor (Mackay, 1966;"),
            (.099, .252, .160, .009, "Lewkowicz, 1987a)"),
            (.590, .240, .223, .009, "The low angle to horizontal area of"),
            (.590, .252, .120, .009, "the hollow's bottom"),
            (.835, .242, .008, .006, "+"),
            (.099, .275, .227, .009, "3. Mudflow (Lamothe and St-Onge, 1961;"),
            (.099, .287, .190, .009, "Egginton, 1976; Lewkowicz, 1987a)"),
            (.359, .276, .200, .009, "– Earthflow/mudflow (Leibman et al.,"),
            (.373, .288, .030, .009, "2014)"),
            (.590, .275, .227, .009, "The meltwater stream that carries"),
            (.590, .287, .180, .009, "thawed viscous sediment downslope"),
            (.835, .277, .008, .006, "−"),
        ])
        texts = [b["text"] for b in blocks]
        self.assertIn("1. Headwall (Kerfoot, 1969; Egginton, 1976; Burn and Friele, 1989)", texts)
        self.assertIn("– Backwall (Lamothe and St-Onge, 1961; Worsley, 1999)", texts)
        self.assertIn("2. Slump floor (Mackay, 1966; Lewkowicz, 1987a)", texts)
        self.assertIn("3. Mudflow (Lamothe and St-Onge, 1961; Egginton, 1976; Lewkowicz, 1987a)", texts)
        self.assertIn("– Earthflow/mudflow (Leibman et al., 2014)", texts)
        self.assertIn("A steep retreating wall consisting of ablating ice at the back of the RTS", texts)
        self.assertIn("The low angle to horizontal area of the hollow's bottom", texts)
        self.assertIn("The meltwater stream that carries thawed viscous sediment downslope", texts)
        self.assertFalse(any("Headwall" in t and "Backwall" in t for t in texts))
        self.assertFalse(any("Slump floor" in t and "Mudflow" in t for t in texts))

    def test_raised_first_line_of_justified_body_does_not_start_a_title_pair(self):
        for height, first in [
            (.014, "Abstract Permafrost soils store large amounts of carbon"),
            (.013, "Plain Language Summary Frozen soils store carbon"),
            (.014, "Soils in the north store 10¹⁵ grams of carbon"),
        ]:
            with self.subTest(first=first):
                parts = [first, "that can be released as temperatures rise", "and the ground thaws."]
                block, = self.layout_blocks([
                    (.28, .100, .66, height, parts[0]),
                    (.28, .118, .66, .010, parts[1]),
                    (.28, .134, .42, .010, parts[2]),
                ])
                self.assertFields(block, kind="paragraph", text=" ".join(parts))
                self.assertEqual(len(block["line_rects"]), 3)

    def test_sentence_case_cover_title_keeps_hyphen_and_excludes_authors(self):
        rows = [
            (.154, .206, .514, .0216, "Spatiotemporal dynamics and driving"),
            (.154, .232, .676, .0216, "mechanisms of net ecosystem productivity in the"),
            (.154, .257, .676, .0216, "retrogressive thaw slump regions of the Qinghai-"),
            (.153, .282, .214, .0168, "Tibetan Plateau"),
            (.154, .319, .646, .0144, "Hongzhe Lia,b,c, Yi Hea,b,c and Qing Zhud"),
        ]
        rows.extend((.154, .342 + .014 * i, .65, .011, "Faculty of Earth Sciences") for i in range(6))
        title, authors, affiliation = self.layout_blocks(rows)
        self.assertFields(title, kind="heading", align="left", text=(
            "Spatiotemporal dynamics and driving mechanisms of net ecosystem productivity in the "
            "retrogressive thaw slump regions of the Qinghai-Tibetan Plateau"))
        self.assertEqual(len(title["line_rects"]), 4)
        self.assertFields(authors, text=rows[4][-1], translatable=False)
        self.assertTrue(affiliation["translatable"])

    def test_cover_title_and_wide_first_line_indents_reuse_split_translations(self):
        rows = [
            (.06048, .14135, .8265, .02138, "Digital Mapping of Soil Organic Carbon Using UAV Images"),
            (.06048, .16392, .73243, .02138, "and Soil Properties in a Thermo-Erosion Gully on the"),
            (.0588, .18649, .21502, .01544, "Tibetan Plateau"),
            (.06048, .22093, .41829, .01307, "Mengkai Ding 1,2 , Xiaoyan Li 1,2,* and Zongyi Jin 1"),
            (.28054, .63429, .11255, .00950, "1. Introduction"),
            (.31582, .65329, .62324, .01188, "Soil has a crucial influence on"),
            (.28054, .66755, .66020, .01069, "the regional and global carbon cycle."),
            (.31582, .68299, .62324, .01188, "Digital soil mapping is widely employed"),
            (.27886, .69843, .66020, .01069, "due to its efficiency and accuracy."),
        ]
        rows.extend((.28, .76 + .015 * i, .64, .01069, "We measured soil carbon.") for i in range(6))
        blocks = self.layout_blocks(rows)
        title, authors, heading, first, second = blocks[:5]
        self.assertFields(title, kind="heading", text=" ".join(r[-1] for r in rows[:3]))
        self.assertFalse(authors["translatable"])
        self.assertEqual([len(b["line_rects"]) for b in (title, first, second)], [3, 2, 2])
        self.assertFields(heading, kind="heading", text="1. Introduction")
        old = library_ai._layout_output(blocks)
        for i, split, head, tail in [(4, 7, "制图", "效率高"), (3, 5, "土壤影响", "碳循环"),
                                     (0, 1, "制图——", "青藏高原")]:
            entry = old[i]
            old[i:i+1] = [
                dict(entry, source=entry["source"].removesuffix(rows[split+1][-1]).strip(),
                     line_rects=entry["line_rects"][:-1], translation=head),
                dict(entry, source=rows[split+1][-1], kind="paragraph",
                     line_rects=entry["line_rects"][-1:], translation=tail),
            ]
        store = Mock()
        store.get_pdf_translation.side_effect = [None, {"blocks": old}]
        store.get_attachment.return_value = {"item_id": "item"}
        store.get_item.return_value = {"title": title["text"], "title_zh": "青藏高原土壤有机碳制图"}
        result = library_ai.cached_layout_translation(store, "pdf", {"page_number": 1, "blocks": blocks}, "v18:test")
        self.assertEqual([result["blocks"][i]["translation"] for i in (0, 3, 4)],
                         ["青藏高原土壤有机碳制图", "土壤影响碳循环", "制图效率高"])

    def test_centered_two_line_cover_title_merges_across_different_indents(self):
        # The gap exceeds the normal left-aligned heading threshold; both rows center on x=.5.
        title, = self.layout_blocks([
            (.12, .100, .76, .024, "Soil Organic Carbon Across"),
            (.27, .150, .46, .024, "Arctic Landscapes"),
        ])
        self.assertFields(title, kind="heading", align="center", translatable=True,
                          text="Soil Organic Carbon Across Arctic Landscapes", x=.12, w=.76, h=.074)
        self.assertEqual([line["x"] for line in title["line_rects"]], [.12, .27])

    def test_asymmetric_sidebar_does_not_split_multiline_title_or_abstract(self):
        sidebar = [
            "We sampled frozen soils", "at three northern sites", "during the spring thaw",
            "and measured carbon", "release under controlled", "conditions throughout",
            "the incubation period.",
        ]
        title = ["Abrupt Permafrost Thaw Accelerates", "Carbon Release From Arctic Soils"]
        abstract = [
            "Abstract Abrupt permafrost thaw accelerates carbon release from frozen soils.",
            "We compared emissions from intact and thawed soil cores collected",
            "across a range of sites and found that warming increased carbon losses.",
        ]
        # The sidebar interleaves both right-column blocks in vertical order.
        rows = [(.05, .106 + i * .016, .19, .010, text) for i, text in enumerate(sidebar)]
        rows.extend([
            (.28, .100, .66, .019, title[0]),
            (.28, .126, .56, .019, title[1]),
            (.28, .166, .66, .010, abstract[0]),
            (.28, .182, .66, .016, abstract[1]),  # One tall selection must not inflate the body font.
            (.28, .204, .62, .010, abstract[2]),
        ])
        blocks = self.layout_blocks(sorted(rows, key=lambda row: row[1]))
        self.assertEqual(len(blocks), 3)
        for block, kind, pieces, x, width in [
            (blocks[0], "paragraph", sidebar, .05, .19),
            (blocks[1], "heading", title, .28, .66),
            (blocks[2], "paragraph", abstract, .28, .66),
        ]:
            self.assertFields(block, kind=kind, text=" ".join(pieces), x=x, w=width, align="left")
            self.assertEqual(len(block["line_rects"]), len(pieces))
        self.assertEqual(blocks[2]["font_size_norm"], .010)

    def test_numbered_heading_flush_with_asymmetric_main_column_stays_left(self):
        title = "3.1. Soil Carbon Release After Thaw"
        # The heading's midpoint is exactly page centre, but its left edge is
        # flush with the main column (.278 to .949), beside a narrow sidebar.
        blocks = self.layout_blocks([
            (.050, .100, .190, .010, "Samples were taken"),
            (.050, .116, .190, .010, "from three sites."),
            (.278, .100, .444, .012, title),
            (.278, .130, .671, .010, SAMPLE),
            (.278, .146, .671, .010, WEIGH),
            (.514, .180, .199, .012, "Discussion"),
        ])
        heading, centered = [b for b in blocks if b["kind"] == "heading"]
        self.assertFields(heading, text=title, x=.278, align="left")
        self.assertFields(centered, text="Discussion", align="center")

    def test_numeric_phrases_and_run_in_abstract_stay_in_the_paragraph(self):
        blocks = self.layout_blocks([
            (.28, .100, .22, .010, "2. Methods"),
            (.28, .130, .66, .016, "12 years (middle) and 24 years (late) after thaw"),
            (.28, .152, .66, .010, "we collected soil cores and incubated them for"),
            (.28, .168, .66, .010, "189 days. The incubation showed greater carbon loss"),
            (.28, .184, .42, .010, "in the freshly thawed samples."),
            (.28, .220, .66, .016, "Abstract Abrupt permafrost thaw accelerates"),
            (.28, .242, .50, .010, "carbon release from frozen soils."),
        ])
        self.assertEqual([(b["kind"], b["text"]) for b in blocks], [
            ("heading", "2. Methods"),
            ("paragraph", "12 years (middle) and 24 years (late) after thaw we collected soil cores "
                          "and incubated them for 189 days. The incubation showed greater carbon loss "
                          "in the freshly thawed samples."),
            ("paragraph", "Abstract Abrupt permafrost thaw accelerates carbon release from frozen soils."),
        ])

    def test_lru_hit_refreshes_recency_and_separates_render_options(self):
        with patch.object(pdf_layout, "_PAGE_CACHE", pdf_layout._PAGE_CACHE.copy()) as cache, \
                patch.object(pdf_layout, "_CACHE_LIMIT", 2), \
                patch.object(pdf_layout, "_load_document", wraps=pdf_layout._load_document) as load:
            cache.clear()
            first = pdf_layout.extract_pdf_page_layout(self.path, 1, include_image=False)
            pdf_layout.extract_pdf_page_layout(self.path, 2, include_image=False)
            self.assertEqual(pdf_layout.extract_pdf_page_layout(self.path, 1, include_image=False), first)
            self.assertEqual(load.call_count, 2)
            image = pdf_layout.extract_pdf_page_layout(self.path, 1)
            self.assertEqual(image["source_hash"], first["source_hash"])
            self.assertTrue(image["image_data_url"])
            pdf_layout.extract_pdf_page_layout(self.path, 1, include_image=False)
            self.assertEqual(load.call_count, 3)
            pdf_layout.extract_pdf_page_layout(self.path, 2, include_image=False)
            self.assertEqual(load.call_count, 4)

    def test_context_matches_text_or_exact_raw_offsets_in_repeated_paragraphs(self):
        context = pdf_layout.extract_selection_context
        raw = "First soil samples were dry.\r\n\r\nSecond soil\r\nsamples were wet.\r\n\r\nAppendix."
        self.assertEqual(context(raw, "soil samples"), "First soil samples were dry.")
        start = raw.index("soil\r\n")
        end = start + len("soil\r\nsamples")
        self.assertEqual(context(raw, "soil samples", start_idx=start, end_idx=end),
                         "Second soil samples were wet.")
        self.assertEqual(context(raw, "soil samples", start_idx=start, end_idx=end, window_chars=3),
                         "nd soil samples we")
        self.assertEqual(context(raw, "Second soil samples"), "Second soil samples were wet.")
        self.assertEqual(context(raw, "missing"), "")

    def test_table_vertical_columns_band_split_and_horizontal_rule_breaks(self):
        import numpy as np

        # Multi-column ruled table with rotated vertical columns above 2-column prose.
        rows = [
            (.079, .084, .695, .010, "Table 2. Comparison of processes and terminology."),
            (.094, .113, .108, .009, "Main physical process"),
            (.232, .113, .062, .007, "Process term"),
            (.563, .113, .094, .009, "Resulting landform"),
            (.225, .129, .009, .095, "North American literature"),
            (.272, .129, .009, .065, "Russian literature"),
            (.398, .131, .124, .006, "North American literature"),
            (.717, .131, .084, .006, "Russian literature"),
            (.225, .242, .010, .118, "Thermokarst (in wide definition)"),
            (.272, .242, .010, .149, "Thermodenudation (in narrow definition)"),
            (.094, .243, .081, .008, "Mass wasting on"),
            (.094, .255, .087, .008, "seasonal ice at base"),
            (.094, .293, .081, .008, "Mass wasting on"),
            (.094, .304, .092, .008, "massive ground ice"),
            (.319, .243, .118, .008, "Active layer detachment"),
            (.319, .255, .057, .008, "(ALD) slide"),
            (.469, .243, .107, .008, "Shallow, relatively dry"),
            (.469, .293, .076, .008, "Deep, saturated"),
            (.618, .243, .112, .008, "Cryogenic translational"),
            (.618, .255, .044, .007, "landslide"),
            (.618, .293, .099, .008, "Cryogenic earthflow"),
            (.769, .243, .132, .008, "Can trigger massive ground"),
            (.769, .255, .059, .008, "ice exposure"),
            (.769, .293, .120, .008, "Initial stage of formation"),
            # Two-column body text below the table (separated by vertical band gap >= 0.038).
            (.079, .753, .403, .011, "The definitions of thermocirque are based on morphology"),
            (.079, .767, .403, .011, "Fig. 1 in Swanson and Nolan, 2018), while its mudflow"),
            (.079, .781, .320, .011, "reaches the neighboring water body."),
            (.516, .753, .253, .011, "4.4 RTS definition in the Glossary"),
            (.516, .785, .405, .011, "Recent mapping studies across permafrost regions"),
            (.516, .799, .380, .011, "show wide variability in landform morphology."),
        ]
        lines = [
            {"id": f"l{i}", "text": text, "x": x, "y": y, "w": w, "h": h, "start_idx": i * 20, "end_idx": i * 20 + len(text)}
            for i, (x, y, w, h, text) in enumerate(rows)
        ]
        # Synthetic ink bitmap with a horizontal table rule strictly between y=0.263 and y=0.293
        # and a baseline bleed right at y=0.251 (must NOT falsely split wrapped lines).
        ink = np.zeros((500, 400), dtype=bool)
        ink[140:142, 30:370] = True  # y=0.280..0.284 -> splits Col 1 row 1 vs row 2
        ink[125, 35:80] = True       # y=0.250 (inside line 1 y=0.243..0.251) -> must NOT split row 1
        groups = [pdf_layout._merge_fragments(g, 595.0) for g in pdf_layout._column_groups(lines)]
        blocks = pdf_layout._cluster_blocks(groups, 595.0, ink=ink)
        texts = [b["text"] for b in blocks]

        self.assertIn("Main physical process", texts)
        self.assertIn("Process term", texts)
        self.assertIn("Mass wasting on seasonal ice at base", texts)
        self.assertIn("Mass wasting on massive ground ice", texts)
        self.assertIn("Active layer detachment (ALD) slide", texts)
        self.assertIn("Shallow, relatively dry", texts)
        self.assertIn("Deep, saturated", texts)
        verticals = [b for b in blocks if b.get("vertical")]
        self.assertEqual([b["text"] for b in verticals], [
            "North American literature",
            "Thermokarst (in wide definition)",
            "Russian literature",
            "Thermodenudation (in narrow definition)",
        ])
        self.assertTrue(all(b["kind"] == "paragraph" for b in verticals))
        # Mid-sentence "Fig. 1 in Swanson..." stays inside the body paragraph, not a figure_caption.
        body_match = [b for b in blocks if "Fig. 1 in Swanson" in b["text"]]
        self.assertEqual(len(body_match), 1)
        self.assertEqual(body_match[0]["kind"], "paragraph")
        self.assertIn("The definitions of thermocirque", body_match[0]["text"])

    def test_selection_boxes_preserves_zero_height_dash_glyphs(self):
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPolygonF

        dash_poly = QPolygonF([QPointF(279.0, 273.0), QPointF(283.0, 273.0), QPointF(283.0, 273.0)])
        word_poly = QPolygonF([QPointF(368.0, 270.0), QPointF(409.0, 270.0), QPointF(409.0, 276.0), QPointF(368.0, 276.0)])
        selection = SimpleNamespace(bounds=lambda: [dash_poly, word_poly])
        boxes = pdf_layout._selection_boxes(selection)
        self.assertEqual(len(boxes), 2)
        self.assertAlmostEqual(boxes[0].left(), 279.0)
        self.assertGreater(boxes[0].height(), 0.0)
        self.assertAlmostEqual(boxes[1].left(), 368.0)

    def test_annotate_superscripts_tags_raised_citations_and_ignores_normal_or_subscript_numbers(self):
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QPolygonF

        def poly(x, y, w, h):
            return QPolygonF([QPointF(x, y), QPointF(x + w, y), QPointF(x + w, y + h), QPointF(x, y + h)])

        content = "CO2 flux in land area1 and meters2–4 with Fig. S21 and datasets2,8,9."
        # Map character ranges to synthetic PDF glyph boxes:
        # "2" in CO2 is lowered subscript; "1", "2–4", "2,8,9" are raised smaller superscripts; "21" is normal height.
        boxes_by_text = {
            "2": [poly(52, 556, 3, 4)],         # subscript in CO2 (y=556..560 > host 553..559)
            "O": [poly(46, 553, 6, 6)],
            "a": [poly(120, 554, 5, 5)],
            "1": [poly(126, 552, 3, 4)],        # raised superscript (bot=556 vs 559)
            "s": [poly(170, 554, 5, 5)],
            "2–4": [poly(176, 552, 8, 4)],      # raised range
            "S": [poly(220, 553, 5, 6)],
            "21": [poly(225, 553, 7, 6)],       # normal inline number (same height & baseline as S)
            "2,8,9": [poly(280, 552, 11, 4)],   # raised comma list
        }
        line_bounds = [
            QRectF(40, 553, 240, 8),
            QRectF(52, 556, 3, 4),
            QRectF(126, 552, 3, 4),
            QRectF(176, 552, 8, 4),
            QRectF(280, 552, 11, 4),
        ]

        class FakeDoc:
            def getSelectionAtIndex(self, page_index, start, length):
                sub = content[start:start + length]
                if sub in boxes_by_text:
                    return SimpleNamespace(bounds=lambda: boxes_by_text[sub])
                return SimpleNamespace(bounds=lambda: [poly(100, 553, 6, 6)])

        tagged = pdf_layout._annotate_superscripts(FakeDoc(), 0, 0, content, line_bounds)
        self.assertEqual(
            tagged,
            "CO₂ flux in land area<sup>1</sup> and meters<sup>2–4</sup> with Fig. S21 and datasets<sup>2,8,9</sup>.",
        )

    def test_unnumbered_subheading_splits_from_following_paragraph_and_keeps_numbered_references_paragraph(self):
        blocks = self.layout_blocks([
            (.067, .240, .427, .010, "Similar patterns were observed for total carbon stocks across all sites."),
            (.067, .254, .320, .010, "These differences were not statistically significant."),
            (.067, .282, .336, .010, "Alterations in CO2 and CH4 fluxes induced by RTS"),
            (.067, .296, .427, .010, "RTS also markedly altered CO2 flux dynamics in alpine grasslands."),
            (.067, .310, .425, .010, "Measurements using static closed-chamber methods revealed clear patterns."),
            (.067, .340, .091, .011, "References"),
            (.067, .356, .427, .010, "1. Obu, J. et al. Northern Hemisphere permafrost map based on TTOP"),
            (.067, .370, .280, .010, "modelling. Earth Sci. Rev. 193, 299–316 (2019)."),
        ])
        self.assertEqual([(b["kind"], b["text"]) for b in blocks], [
            ("paragraph", "Similar patterns were observed for total carbon stocks across all sites. "
                          "These differences were not statistically significant."),
            ("heading", "Alterations in CO2 and CH4 fluxes induced by RTS"),
            ("paragraph", "RTS also markedly altered CO2 flux dynamics in alpine grasslands. "
                          "Measurements using static closed-chamber methods revealed clear patterns."),
            ("heading", "References"),
            ("paragraph", "1. Obu, J. et al. Northern Hemisphere permafrost map based on TTOP "
                          "modelling. Earth Sci. Rev. 193, 299–316 (2019)."),
        ])
        # Narrow trailing punctuation (e.g. ";" after a superscript) must never trigger vertical-line splitting.
        self.assertFalse(pdf_layout._is_vertical_line({"x": .492, "y": .539, "w": .0017, "h": .0063, "text": ";"}))
        self.assertTrue(pdf_layout._is_vertical_line(
            {"x": .225, "y": .129, "w": .0084, "h": .0955, "text": "North American literature"}
        ))

    def test_layout_translation_preserves_and_restores_superscript_citations(self):
        cleaned = library_ai._clean_layout_translation(
            "陆地面积<sup>1</sup>，储量约为 1035 ± 150 Pg<sup>2–4</sup>，影响 CO<sub>2</sub> 排放<sup>12,17,18</sup>。"
        )
        self.assertEqual(
            cleaned,
            "陆地面积<sup>1</sup>，储量约为 1035 ± 150 Pg<sup>2–4</sup>，影响 CO₂ 排放<sup>12,17,18</sup>。",
        )
        source = "land area<sup>1</sup>, meters<sup>2–4</sup>, heterogeneity<sup>10,11</sup>, alone<sup>14,18,19</sup>."
        dropped = "陆地面积1，储量 1035 ± 150 Pg2–4，基质异质性10,11以及高达40%14,18,19。"
        self.assertEqual(
            library_ai._restore_dropped_superscripts(source, dropped),
            "陆地面积<sup>1</sup>，储量 1035 ± 150 Pg<sup>2–4</sup>，基质异质性<sup>10,11</sup>以及高达40%<sup>14,18,19</sup>。",
        )

    def test_translate_figure_labels_defaults_off_and_toggles_cleanly(self):
        with open_library_store(self.root) as store:
            self.assertFalse(store.get_ai_settings().get("translate_figure_labels", False))
            with self.assertRaises(ValueError):
                store.save_ai_settings({"translate_figure_labels": "yes"})
            saved = store.save_ai_settings({"translate_figure_labels": True})
            self.assertTrue(saved.get("translate_figure_labels"))
            _, att = add_pdf(store)
            layout = {
                "page_number": 1, "page_count": 2, "source_hash": "v12:" + "a" * 24, "raw_text": "Fig. 1. Caption.",
                "blocks": [
                    {"id": "b0", "kind": "figure_label", "in_figure": True, "translatable": True,
                     "text": "Active layer", "x": .2, "y": .1, "w": .2, "h": .02, "line_rects": []},
                    {"id": "b1", "kind": "figure_caption", "translatable": True,
                     "text": "Fig. 1. Permafrost schematic.", "x": .1, "y": .5, "w": .8, "h": .03, "line_rects": []},
                ],
            }
            seen = []

            def fake_invoke(messages):
                rows = json.loads(messages[-1].content)
                seen.append([r["id"] for r in rows])
                return json.dumps({"blocks": [{"id": r["id"], "translation": "译:" + r["text"]} for r in rows]})

            model = Mock()
            model.invoke.side_effect = fake_invoke
            res_default = library_ai.translate_pdf_layout_blocks(
                model, store, att, layout, translate_figure_labels=False,
            )
            self.assertEqual(seen[-1], ["b1"])
            self.assertEqual(res_default["blocks"][0]["translation"], "")
            self.assertEqual(res_default["blocks"][1]["translation"], "译:Fig. 1. Permafrost schematic.")
            cached_default = library_ai.translate_pdf_layout_blocks(
                model, store, att, layout, translate_figure_labels=False,
            )
            self.assertTrue(cached_default["cached"])
            self.assertEqual(len(seen), 1)
            res_with_fig = library_ai.translate_pdf_layout_blocks(
                model, store, att, layout, translate_figure_labels=True,
            )
            self.assertFalse(res_with_fig["cached"])
            self.assertEqual(seen[-1], ["b0", "b1"])
            self.assertEqual(res_with_fig["blocks"][0]["translation"], "译:Active layer")
            store.save_ai_settings({"translate_figure_labels": False})
            self.assertFalse(store.get_ai_settings().get("translate_figure_labels", False))

    def test_display_math_equations_and_fraction_fragments_are_not_translatable(self):
        blocks = self.layout_blocks([
            (.067, .359, .429, .010, "Gas fluxes were calculated according to an established equation:"),
            (.202, .401, .053, .016, "F = ρ × V"),
            (.245, .401, .074, .021, "A × P × T0"),
            (.272, .415, .015, .010, "P0"),
            (.309, .400, .049, .022, "T × dCt"),
            (.341, .413, .015, .009, "dt"),
            (.480, .407, .014, .010, "ð1Þ"),
            (.067, .440, .427, .011, "Where F is gas flux and P and T are average pressure and temperature."),
        ])
        prose = {
            "Gas fluxes were calculated according to an established equation:",
            "Where F is gas flux and P and T are average pressure and temperature.",
        }
        eq_blocks = [b for b in blocks if b["text"] not in prose]
        self.assertGreaterEqual(len(eq_blocks), 4)
        for block in eq_blocks:
            self.assertFalse(block["translatable"], block["text"])
            self.assertNotEqual(block["kind"], "heading", block["text"])
        by_text = {b["text"]: b for b in blocks}
        for sentence in prose:
            self.assertTrue(by_text[sentence]["translatable"])


class LibraryAiTests(QtLibraryTest):
    def setUp(self):
        super().setUp()
        self.store = self.enterContext(open_library_store(self.root))
        self.model = Mock()

    def test_fast_translation_routing_and_legacy_preference(self):
        self.store.ai_settings_path.write_text(
            json.dumps({"mode": "inherit_writing", "overwrite_zotero_zh": False}), encoding="utf-8")
        with open_library_store(self.root) as reopened:
            legacy = reopened.get_ai_settings()
        self.assertFields(legacy, prefer_fast_model=True, overwrite_zotero_zh=False)

        profiles = ApiProfiles(self.root / "api-settings.json", environ={})
        local = model_profiles(fast=True)
        profiles.data.update(local.data)
        profiles.data["selections"]["writing"] = local._model_selection("writing")
        for settings, force, expected in (
            (legacy, False, "offline-flash"),
            (dict(legacy, prefer_fast_model=False), False, "writer"),
            (legacy, True, "writer"),
            (dict(CUSTOM, prefer_fast_model=True), False, "translator"),
        ):
            with self.subTest(settings=settings, force=force):
                factory = Mock(return_value=self.model)
                owner = SimpleNamespace(api_profiles=profiles, model_factory=factory)
                with patch.object(profiles, "fast_translation_settings", wraps=profiles.fast_translation_settings) as fast:
                    resolved = library_ai.resolve_library_model(
                        owner, ai_settings=settings, fast_translate=True, force_writing=force)
                if expected == "offline-flash":
                    fast.assert_called_once_with("writing")
                else:
                    fast.assert_not_called()
                self.assertEqual(resolved, (self.model, expected))
                factory.assert_called_once()
                self.assertEqual(factory.call_args.args, ("writing",))
                self.assertFields(factory.call_args.kwargs["settings"], FIREFLY_MODEL=expected, FIREFLY_API_KEY=KEY)

    def test_fast_translation_low_reasoning_and_legacy_factories(self):
        factory = Mock(return_value=self.model)
        owner = SimpleNamespace(api_profiles=model_profiles(), model_factory=factory)
        self.assertEqual(library_ai.resolve_library_model(owner, fast_translate=True), (self.model, "writer"))
        factory.assert_called_once_with("writing", reasoning_effort="low", max_tokens=2048)

        def tokens_only(mode, *, max_tokens):
            self.assertEqual((mode, max_tokens), ("writing", 768))
            return self.model

        owner.model_factory = tokens_only
        self.assertEqual(library_ai.resolve_library_model(owner, fast_translate=True, max_tokens=768),
                         (self.model, "writer"))

        def legacy(mode, *, settings):
            self.assertEqual((mode, settings["FIREFLY_MODEL"]), ("writing", "translator"))
            return self.model

        owner.model_factory = legacy
        self.assertEqual(library_ai.resolve_library_model(owner, ai_settings=CUSTOM, fast_translate=True),
                         (self.model, "translator"))

    def test_model_catalog_inheritance_custom_and_invalid_fallback(self):
        profiles = model_profiles()
        info = library_ai.list_available_models(profiles)
        self.assertNotIn(KEY, json.dumps(info))
        self.assertNotIn("API_KEY", json.dumps(info))
        self.assertFields(info["writing_default"], profile_id="local", model="writer")
        self.assertEqual([row["model"] for row in info["models"]], ["writer", "translator"])
        self.assertFields(info["models"][1], label="离线档案 · translator", supports_vision=False)
        factory = Mock(return_value=self.model)
        owner = SimpleNamespace(api_profiles=profiles, model_factory=factory)
        for options in ({}, {"ai_settings": dict(CUSTOM, model="removed")},
                        {"ai_settings": dict(CUSTOM, profile_id="missing")},
                        {"ai_settings": CUSTOM, "force_writing": True}):
            with self.subTest(options=options):
                self.assertEqual(library_ai.resolve_library_model(owner, **options), (self.model, "writer"))
                factory.assert_called_once_with("writing")
                factory.reset_mock()
        self.assertEqual(library_ai.resolve_library_model(owner, ai_settings=CUSTOM), (self.model, "translator"))
        factory.assert_called_once_with("writing", settings={
            "FIREFLY_API_KEY": KEY, "FIREFLY_MODEL": "translator",
            "FIREFLY_CONTEXT_WINDOW": "32000", "FIREFLY_SUPPORTS_VISION": "false",
        })
        factory.return_value = OfflineModel()
        with self.assertRaisesRegex(library_ai.LibraryAiError, "尚未配置.*API"):
            library_ai.resolve_library_model(owner)

    def test_metadata_structured_reply_and_title_only_fallback(self):
        item = {"title": "CO<sub>2</sub> flux", "abstract": "<jats:p>Field study</jats:p>"}
        self.model.invoke.side_effect = [
            '```json\n{"title_zh":"CO<sub>2</sub> 通量","abstract_zh":"野外研究",'
            '"ai_summary":"实测通量","notes":"不要保存"}\n```',
            TRANSLATION, '{"title_zh":"残缺', "无结构正文",
        ]
        self.assertEqual(library_ai.translate_item_metadata(self.model, item, generate_summary=True), {
            "title_zh": "CO₂ 通量", "abstract_zh": "野外研究", "ai_summary": "实测通量",
        })
        prompt = self.model.invoke.call_args.args[0][-1].content
        self.assertEqual(json.loads(prompt.splitlines()[-1]), {"title": "CO₂ flux", "abstract": "Field study"})
        self.assertEqual(library_ai.translate_item_metadata(self.model, item, translate_abstract=False),
                         {"title_zh": TRANSLATION})
        self.assertEqual(library_ai.translate_item_metadata(self.model, item, translate_abstract=False), {})
        self.assertEqual(library_ai.translate_item_metadata(self.model, item), {})

    def test_batch_title_provenance_progress_and_grouping(self):
        store = self.store
        source = store.upsert_source("zotero_local", "Zotero")["id"]
        store.sync_external_snapshot(source, collections=[], items=[
            dict(external_key="X", title="External paper", title_zh="旧译"),
        ])
        external, = store.list_items()
        skipped = library_ai.batch_translate_items(self.model, store, [external], overwrite_zotero=False)
        self.assertFields(skipped, skipped=1, translated=0)
        self.model.invoke.assert_not_called()
        pending = [external, store.add_item("Second paper"), store.add_item("Third paper")]
        protected = [store.add_item(f"{kind} paper", title_zh=kind + "译名", title_zh_source=kind)
                     for kind in ("ai", "manual")]
        batches, events = [], []

        def reply(messages):
            rows = json.loads(messages[-1].content.splitlines()[-1])
            batches.append([row["id"] for row in rows])
            return json.dumps({"translations": [{"id": row["id"], "title_zh": "翻译 " + row["title"]}
                                                for row in reversed(rows)]})

        self.model.invoke.side_effect = reply
        stats = library_ai.batch_translate_items(self.model, store, pending + protected,
                                                 batch_size=2, on_progress=events.append)
        ids = [item["id"] for item in pending]
        self.assertEqual(batches, [ids[:2], ids[2:]])
        self.assertFields(stats, translated=3, skipped=2, total=5, failed=0, cancelled=False, updated_ids=ids)
        self.assertEqual([event["done"] for event in events], [3, 4, 5])
        self.assertEqual([event["current_title"] for event in events], [item["title"] for item in pending])
        for item in pending:
            self.assertFields(store.get_item(item["id"]), title_zh="翻译 " + item["title"], title_zh_source="ai")
        for item in protected:
            self.assertEqual(store.get_item(item["id"]), item)

    def test_batch_cancel_after_first_commit_skips_remaining_rows_and_next_batch(self):
        items = [self.store.add_item(f"Study {n}") for n in range(3)]
        cancel = threading.Event()
        self.model.invoke.return_value = json.dumps({"translations": [
            {"id": item["id"], "title_zh": TRANSLATION} for item in items[:2]
        ]})
        stats = library_ai.batch_translate_items(self.model, self.store, items, batch_size=2, cancel_event=cancel,
                                                 on_progress=lambda event: cancel.set())
        self.assertFields(stats, cancelled=True, translated=1, failed=0, updated_ids=[items[0]["id"]])
        self.model.invoke.assert_called_once()
        self.assertEqual([self.store.get_item(i["id"])["title_zh"] for i in items], [TRANSLATION, "", ""])

    def test_pdf_page_text_png_cache_hit_and_forced_refresh(self):
        _, attachment = add_pdf(self.store)
        path = Path(attachment["file_path"])
        self.assertFields(library_ai.inspect_pdf_attachment(path), page_count=2, filename="soil.pdf",
                          size_bytes=path.stat().st_size)
        image = library_ai.extract_pdf_page_view(path, 2, max_image_width=400)
        self.assertFields(image, page_number=2, page_count=2, paragraphs=[PAGE_TWO])
        prefix, encoded = image["image_data_url"].split(",", 1)
        self.assertEqual(prefix, "data:image/png;base64")
        png = QImage.fromData(base64.b64decode(encoded, validate=True), "PNG")
        self.assertEqual((png.width(), png.height()), (400, 200))
        text = library_ai.extract_pdf_page_view(path, 1, include_image=False)
        self.assertFields(text, paragraphs=[PAGE_ONE], image_data_url="")
        self.assertNotEqual(text["source_hash"], image["source_hash"])
        with self.assertRaisesRegex(library_ai.LibraryAiError, "总页数"):
            library_ai.extract_pdf_page_view(path, 3)
        self.model.invoke.side_effect = [PAGE_REPLY, '{"blocks":[{"index":0,"translation":"重译"}]}']
        first = library_ai.translate_pdf_page(self.model, self.store, attachment, 1, model_label="writer")
        self.assertFields(first, cached=False, source_hash=text["source_hash"], translated_text=PAGE_ZH,
                          blocks=[{"index": 0, "source": PAGE_ONE, "translation": PAGE_ZH}])
        cached = library_ai.translate_pdf_page(self.model, self.store, attachment, 1)
        self.assertEqual(cached, dict(first, cached=True))
        self.model.invoke.assert_called_once()
        forced = library_ai.translate_pdf_page(self.model, self.store, attachment, 1, force=True)
        self.assertFields(forced, cached=False, translated_text="重译")
        self.assertEqual(self.model.invoke.call_count, 2)
        self.assertEqual(self.store.get_pdf_translation(attachment["id"], 1)["translated_text"], "重译")

    def test_untranslated_body_is_retried_and_never_saved_as_complete(self):
        text = "The sampling sites covered the latitude range of the study area."
        _, att = add_pdf(self.store, pages=(text,))
        page = pdf_layout.extract_pdf_page_layout(att["file_path"], 1, include_image=False)
        args = self.model, self.store, att, page
        echoed = json.dumps({"blocks": [{"id": page["blocks"][0]["id"], "translation": text}]})
        self.model.invoke.side_effect = [echoed, '{"blocks":[]}']
        with self.assertRaisesRegex(library_ai.LibraryAiError, "漏译"):
            library_ai.translate_pdf_layout_blocks(*args)
        self.assertIsNone(self.store.get_pdf_translation(att["id"], 1))
        self.model.invoke.side_effect = [echoed, json.dumps({"blocks": [
            {"id": page["blocks"][0]["id"], "translation": "采样点覆盖研究区的纬度范围。"}]})]
        self.assertEqual(library_ai.translate_pdf_layout_blocks(*args)["translated_text"], "采样点覆盖研究区的纬度范围。")

    def test_layout_translation_by_kind_preserves_geometry_across_cache_and_force(self):
        att = add_layout_pdf(self.store)
        page = pdf_layout.extract_pdf_page_layout(att["file_path"], 1, include_image=False)
        self.model.invoke.side_effect = layout_reply
        args = self.model, self.store, att, page
        result = library_ai.translate_pdf_layout_blocks(*args, model_label="translator")
        self.assertFields(result, cached=False, source_hash=page["source_hash"])
        system, user = self.model.invoke.call_args.args[0]
        rows = json.loads(user.content)
        self.assertEqual({r["kind"] for r in rows}, set(LAYOUT_ZH))
        self.assertEqual(rows, [{k: b[k] for k in ("id", "kind", "text")}
                                for b in page["blocks"] if b["kind"] != "header_footer"])
        for kind in LAYOUT_ZH:
            self.assertIn(kind + "：", system.content)
        self.assertNotIn(HEADER, result["translated_text"])
        with open_library_store(self.root) as reopened:
            saved = reopened.get_pdf_translation(att["id"], 1)
            self.assertFields(saved, blocks=result["blocks"], source_hash=page["source_hash"],
                              source_text=page["raw_text"], model_label="translator")
            keys = ("id", "kind", "x", "y", "w", "h", "font_size_norm", "align", "line_rects", "translatable")
            for src, dst in zip(page["blocks"], saved["blocks"], strict=True):
                self.assertFields(dst, source=src["text"], translation=LAYOUT_ZH.get(src["kind"], ""),
                                  **{k: src[k] for k in keys})
            cached = library_ai.translate_pdf_layout_blocks(self.model, reopened, att, page)
        self.assertEqual(cached, dict(result, cached=True))
        self.model.invoke.assert_called_once()
        self.model.invoke.side_effect = None
        self.model.invoke.return_value = json.dumps({"blocks": [{"id": r["id"], "translation": "重译"} for r in rows]})
        forced = library_ai.translate_pdf_layout_blocks(*args, force=True)
        self.assertFalse(forced["cached"])
        self.assertEqual(self.model.invoke.call_count, 2)
        self.assertEqual(self.store.get_pdf_translation(att["id"], 1)["translated_text"].split(), ["重译"] * len(rows))

    def test_single_and_batch_layout_prompts_separate_context_and_glossary_from_source(self):
        item, att = add_pdf(self.store, pages=SPLIT_SENTENCE)
        path = att["file_path"]
        pages = [pdf_layout.extract_pdf_page_layout(path, n, include_image=False) for n in (1, 2)]
        contexts = {n: pdf_layout.extract_cross_page_context(path, n) for n in (1, 2)}
        glossary = [self.store.upsert_glossary_term(item, **SOC, meaning_zh="土壤有机碳")]
        self.model.invoke.side_effect = layout_reply
        single = library_ai.translate_pdf_layout_blocks(
            self.model, self.store, att, pages[1], cross_page_context=contexts[2], glossary=glossary)
        self.assertEqual(single["translated_text"], LAYOUT_ZH["paragraph"])
        batch = library_ai.batch_translate_pdf_pages(
            self.model, self.store, att, pages, force=True, cross_page_map=contexts, glossary=glossary)
        self.assertFields(batch, translated=2, failed=0, translated_pages=[1, 2])
        for call, number in zip(self.model.invoke.call_args_list, (2, 1, 2), strict=True):
            system, reference, source = call.args[0]
            self.assertIn("跨页断句", system.content)
            self.assertIn("缩写术语表", system.content)
            self.assertIn("下一页开头" if number == 1 else "上一页末尾", reference.content)
            self.assertIn(SPLIT_SENTENCE[2 - number], reference.content)
            self.assertIn("SOC = soil organic carbon（土壤有机碳）", reference.content)
            self.assertEqual([row["text"] for row in json.loads(source.content)], [SPLIT_SENTENCE[number - 1]])

    def test_parallel_layout_chunks_preserve_split_paragraph_and_block_order(self):
        att = add_layout_pdf(self.store)
        page = pdf_layout.extract_pdf_page_layout(att["file_path"], 1, include_image=False)
        paragraph = next(b for b in page["blocks"] if b["kind"] == "paragraph")
        # Four chunks share the same ID; collecting by completion would scramble them.
        blocks = [dict(paragraph, id="long", text="".join(c * 1200 for c in "ABCD")),
                  dict(paragraph, id="last", text="End")]
        later_finished = threading.Event()

        def reply(messages):
            row, = json.loads(messages[-1].content)
            letter = row["text"][0]
            if letter == "A" and not later_finished.wait(5):
                raise AssertionError("Second group never ran concurrently")
            if letter == "B":
                later_finished.set()
            return json.dumps({"blocks": [{"id": row["id"], "translation": "译" + letter}]})

        self.model.invoke.side_effect = reply
        result = library_ai.translate_pdf_layout_blocks(self.model, self.store, att, dict(page, blocks=blocks))
        self.assertEqual(self.model.invoke.call_count, 5)
        self.assertEqual([(b["id"], b["translation"]) for b in result["blocks"]],
                         [("long", "译A 译B 译C 译D"), ("last", "译E")])
        self.assertEqual(result["translated_text"], "译A 译B 译C 译D\n\n译E")

    def test_batch_pdf_cancellation_after_commit_and_resume_with_progress(self):
        att = add_layout_pdf(self.store)
        pages = [pdf_layout.extract_pdf_page_layout(att["file_path"], n, include_image=False) for n in (1, 2)]
        self.model.invoke.side_effect = layout_reply
        cancel = threading.Event()
        events = []

        def stop(event):
            events.append(event)
            cancel.set()

        args = self.model, self.store, att, pages
        stopped = library_ai.batch_translate_pdf_pages(*args, cancel_event=cancel, on_progress=stop)
        self.assertFields(stopped, cancelled=True, translated=1, failed=0, cached=0, total=2, translated_pages=[1])
        self.assertEqual(events, [dict(done=1, page_number=1, total=2, cached=0, translated=1, failed=0)])
        self.assertEqual(self.store.list_translated_pages(att["id"]), [1])
        original, copy = self.store.list_attachments(att["item_id"])
        self.assertFields(copy, translation_of=original["id"], link_mode="managed", mime_type="text/html")
        path = Path(copy["file_path"])
        self.assertIn(LAYOUT_ZH["paragraph"], path.read_text(encoding="utf-8"))
        self.assertIn("已译 1/2 页", copy["title"])
        self.model.invoke.assert_called_once()
        events.clear()
        resumed = library_ai.batch_translate_pdf_pages(*args, on_progress=events.append)
        self.assertFields(resumed, cancelled=False, translated=1, failed=0, cached=1, total=2, translated_pages=[1, 2])
        self.assertEqual(events, [
            dict(done=1, page_number=1, total=2, cached=1, translated=0, failed=0),
            dict(done=2, page_number=2, total=2, cached=1, translated=1, failed=0),
        ])
        self.assertEqual(self.model.invoke.call_count, 2)
        _, updated = self.store.list_attachments(att["item_id"])
        self.assertFields(updated, id=copy["id"], file_path=str(path))
        self.assertIn("已译 2/2 页", updated["title"])
        self.assertIn('id="p2"', path.read_text(encoding="utf-8"))

    def test_vision_message_and_text_only_model_error(self):
        att = add_layout_pdf(self.store)
        image = pdf_layout.extract_pdf_page_layout(att["file_path"], 1, max_image_width=306)["image_data_url"]
        self.model.invoke.side_effect = [FIGURE_ZH, ValueError("Model does not support image_url"), "仅支持文本"]
        result = library_ai.translate_figure_in_page_image(self.model, image, page_number=1,
                                                            paper_title="Soil study", caption=CAPTION)
        self.assertEqual(result, FIGURE_ZH)
        prompt, picture = self.model.invoke.call_args.args[0][-1].content
        self.assertEqual(prompt["type"], "text")
        for clue in ("第 1 页", "Soil study", CAPTION, "表头"):
            self.assertIn(clue, prompt["text"])
        self.assertEqual(picture, {"type": "image_url", "image_url": {"url": image}})
        for case in ("provider error", "text refusal"):
            with self.subTest(case=case), self.assertRaisesRegex(library_ai.LibraryAiError, "不支持图片识别.*支持视觉"):
                library_ai.translate_figure_in_page_image(self.model, image, page_number=1)

    def test_figure_question_optional_web_sources_and_offline_fallback(self):
        att = add_layout_pdf(self.store, figure=True)
        image = pdf_layout.render_pdf_region(att["file_path"], 1, .1, .15, .37, .2)["image_data_url"]
        self.model.invoke.return_value = FIGURE_ZH
        self.search.side_effect = [{"results": [WEB_SOURCE]}, TimeoutError("offline")]
        for enabled, found in ((False, False), (True, True), (True, False)):
            with self.subTest(enabled=enabled, found=found):
                result = library_ai.answer_pdf_figure_question(
                    self.model, image_data_url=image, question="如何理解回归结果？", label="Figure 1",
                    caption=CAPTION, page_context=SAMPLE, use_web_search=enabled)
                self.assertFields(result, answer=FIGURE_ZH, used_web_search=found,
                                  web_sources=[WEB_SOURCE] if found else [],
                                  search_note="已结合联网检索补充" if found else "")
                text, picture = self.model.invoke.call_args.args[0][-1].content
                self.assertEqual(picture, {"type": "image_url", "image_url": {"url": image}})
                self.assertIn("图注：" + CAPTION, text["text"])
                self.assertIn("本页上下文：" + SAMPLE, text["text"])
                self.assertEqual(WEB_SOURCE["url"] in text["text"], found)
        self.assertEqual(self.search.call_count, 2)

    def test_stream_selection_filters_split_think_tags_and_bounds_lru_at_128(self):
        cache = self.enterContext(patch.object(library_ai, "_SELECTION_CACHE", OrderedDict()))
        self.model.stream.return_value = ["<thi", "nk>hidden</th", "ink>土壤", "样品"]
        deltas = []

        def translate(text):
            return library_ai.translate_text_selection(self.model, text, context_text=SAMPLE, on_delta=deltas.append)

        self.assertEqual(translate("soil samples"), "土壤样品")
        self.assertEqual(deltas, ["土壤", "土壤样品"])
        for i in range(127):
            translate(f"sample {i}")
        self.assertEqual(len(cache), 128)
        self.assertEqual(translate("soil samples"), "土壤样品")
        self.assertEqual(self.model.stream.call_count, 128)
        translate("overflow")
        self.assertEqual(len(cache), 128)
        translate("soil samples")  # Refreshed just before overflow.
        self.assertEqual(self.model.stream.call_count, 129)
        translate("sample 0")
        self.assertEqual(self.model.stream.call_count, 130)
        self.model.invoke.assert_not_called()

    def test_selection_action_prompts_and_cleanup(self):
        self.model.invoke.return_value = "CO<sub>2</sub> 通量"
        for action, instruction in [("translate", "精确翻译"), ("explain", "解释选文"), ("summary", "概括选文"), ("term", "中文专业译名")]:
            with self.subTest(action=action):
                answer = library_ai.translate_text_selection(self.model, " flux ", action=action, paper_title=TITLE)
                self.assertEqual(answer, "CO₂ 通量")
                prompt, data = self.model.invoke.call_args.args[0][-1].content.splitlines()
                self.assertIn(instruction, prompt)
                self.assertEqual(json.loads(data), {"paper_title": TITLE, "text": "flux"})
                library_ai.translate_text_selection(self.model, " flux ", action=action, context_text=CAPTION)
                prompt = self.model.invoke.call_args.args[0][-1].content
                self.assertIn(instruction, prompt)
                self.assertIn(f"<context>\n{CAPTION}\n</context>\n<selection>\nflux\n</selection>", prompt)

    def test_custom_qa_model_is_independent_of_translation_and_writing(self):
        settings = self.store.save_ai_settings(dict(CUSTOM, qa_mode="custom", qa_profile_id="local",
                                                    qa_model="offline-flash", qa_web_search=False))
        owner = SimpleNamespace(api_profiles=model_profiles(fast=True), model_factory=Mock(return_value=self.model))
        for task, expected in (("translate", "translator"), ("qa", "offline-flash")):
            with self.subTest(task=task):
                resolved = library_ai.resolve_library_model(owner, ai_settings=settings, task_kind=task)
                self.assertEqual(resolved, (self.model, expected))
                self.assertEqual(owner.model_factory.call_args.kwargs["settings"]["FIREFLY_MODEL"], expected)
        self.assertEqual(self.store.save_ai_settings({"qa_mode": "inherit_writing"}), dict(CUSTOM, qa_web_search=False))

    def test_qa_keeps_full_focus_page_with_and_without_web_evidence(self):
        item, _ = add_pdf(self.store)
        self.model.profile = {"max_input_tokens": 2048}
        self.model.invoke.return_value = "本页结论 [第2页]"
        long_page = "First observation. " + PAGE_TWO * 100 + " Final observation."
        search = Mock(side_effect=[
            {"results": [WEB_SOURCE, WEB_SOURCE, dict(WEB_SOURCE, url="javascript:void(0)")]},
            TimeoutError("offline"),
        ])
        with patch.object(library_ai, "extract_pdf_pages", return_value=[PAGE_ONE, long_page, CONTROL]):
            for found in (True, False):
                result = library_ai.answer_library_question(
                    self.model, self.store, [item], "What is methane?", focus_page=2,
                    use_web_search=True, search_fn=search)
                system, user = self.model.invoke.call_args.args[0]
                self.assertIn("本文依据", system.content)
                self.assertIn("概念解析与拓展", system.content)
                payload = json.loads(user.content)
                self.assertEqual(payload["当前阅读页"], 2)
                self.assertIn("[第 2 页]\n" + long_page, payload["文献资料"][0]["资料"])
                self.assertFields(result, answer="本页结论 [第2页]", used_web_search=found,
                                  web_sources=[WEB_SOURCE] if found else [],
                                  search_note="已结合联网检索补充" if found else "")
                if found:
                    self.assertEqual(payload["【联网检索参考资料】"], [WEB_SOURCE])
                else:
                    self.assertNotIn("【联网检索参考资料】", payload)
        self.assertEqual(search.call_count, 2)
        self.assertIn("methane", search.call_args.args[0])

    def test_qa_pdf_evidence_comparison_abstract_fallback_and_history(self):
        store = self.store
        first, _ = add_pdf(store)
        second, _ = add_pdf(store, "Control study", "control.pdf", ("Control plots showed no change.",))
        third = store.add_item("Review", abstract="Only seasonal data.")["id"]
        context = library_ai.extract_paper_context_for_qa(store.get_item(first), "Methane?")
        self.assertFields(context, used_pdf=True, pdf_filename="soil.pdf", total_pages=2, pages_used=[1, 2])
        self.assertIn("[第 2 页]\n" + PAGE_TWO, context["context_text"])
        self.model.invoke.side_effect = ["下降 23% [第2页]", "实验组与对照组有差异。", "仅有季节性数据（摘要）。"]
        single = library_ai.answer_library_question(self.model, store, [first], "Methane?", model_label="writer")
        self.assertEqual(single["answer"], "下降 23% [第2页]")
        self.assertFields(single["sources"][0], item_id=first, used_pdf=True, pages_used=[1, 2])
        self.assertNotIn("context_text", single["sources"][0])
        self.assertEqual(json.loads(self.model.invoke.call_args.args[0][1].content)["文献资料"][0]["资料"],
                         context["context_text"])
        pair = library_ai.answer_library_question(self.model, store, [first, second], "比较排放变化")
        system, user = self.model.invoke.call_args.args[0]
        self.assertIn("横向对比", system.content)
        evidence = json.loads(user.content)["文献资料"]
        self.assertEqual([row["文献编号"] for row in evidence], [1, 2])
        self.assertIn(PAGE_TWO, evidence[0]["资料"])
        self.assertIn("[第 1 页]\nControl plots", evidence[1]["资料"])
        self.assertEqual([s["pages_used"] for s in pair["sources"]], [[1, 2], [1]])
        fallback = library_ai.answer_library_question(self.model, store, [third], "有哪些数据？")
        self.assertFields(fallback["sources"][0], used_pdf=False, pages_used=[], total_pages=0)
        entry, = json.loads(self.model.invoke.call_args.args[0][1].content)["文献资料"]
        self.assertFalse(entry["包含PDF摘录"])
        self.assertIn("摘要：Only seasonal data.", entry["资料"])
        self.assertNotIn("[第", entry["资料"])
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.list_qa_records(), [fallback["qa"], pair["qa"], single["qa"]])
            self.assertFields(single["qa"], sources=single["sources"], answer=single["answer"], model_label="writer")


class EasyScholarSettingsBridgeTests(QtLibraryTest):
    def test_easyscholar_test_missing_key_success_and_failure_never_save(self):
        bridge = SettingsBridge(None, path=self.root / ".env", environ={})
        self.addCleanup(bridge.shutdown)
        completed = []
        bridge.completed.connect(completed.append)

        def request(key, ok):
            bridge.request("easyscholar_test", json.dumps({"easyscholar": {"secret_key": key}}))
            deadline = time.monotonic() + 3
            while not completed and time.monotonic() < deadline:
                time.sleep(.01)
                self.app.processEvents()
            self.assertEqual(len(completed), 1)
            raw = completed.pop()
            self.assertNotIn(ES_KEY, raw)
            self.assertNotIn(quote(ES_KEY, safe=""), raw)
            self.assertFalse(bridge.literature_settings.path.exists())
            self.assertFalse(bridge.literature_settings.snapshot()["easyscholar"]["has_key"])
            result = json.loads(raw)
            self.assertFields(result, operation="easyscholar_test", ok=ok)
            return result["message"]

        with patch.object(journal_metrics, "urlopen", side_effect=[
            easyscholar_response(), response({"code": 403, "msg": f"invalid secretKey={ES_KEY}"}),
        ]) as opener:
            self.assertIn("请先填写 EasyScholar SecretKey", request("", False))
            opener.assert_not_called()
            self.assertEqual(request(ES_KEY, True), f"EasyScholar 连接正常：Nature -> IF 16.7 | SCI Q1 | {LOCAL_CAS}")
            self.assertIn("密钥无效", request(ES_KEY, False))
            self.assertEqual(opener.call_count, 2)
            for call in opener.call_args_list:
                self.assertEqual(parse_qs(urlsplit(call.args[0]).query),
                                 {"publicationName": ["Nature"], "secretKey": [ES_KEY]})


class LibraryBridgeAndToolsTests(QtLibraryTest):
    def setUp(self):
        super().setUp()
        projects = ConversationStore(self.root)
        self.addCleanup(projects.close)
        self.owner = SimpleNamespace(root=self.root, mode="writing", active_project=None, store=projects)
        self.open = Mock(return_value=True)
        self.reveal = Mock(return_value=True)
        self.metrics_opener = Mock(side_effect=AssertionError("Unexpected metrics download"))
        self.bridge = library_bridge.LibraryBridge(self.owner, open_path=self.open, reveal_path=self.reveal,
                                                   metrics_opener=self.metrics_opener)
        self.addCleanup(self.bridge.stop_tasks)
        self.events = []
        self.bridge.changed.connect(self.events.append)
        self.progress = []
        self.bridge.aiProgress.connect(lambda raw: self.progress.append(json.loads(raw)))

    def finish_task(self, raw, kind, status="done"):
        task_id = self.success(raw)["task_id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            # Give Python download/SQLite workers the GIL between queued Qt signals.
            time.sleep(.01)
            self.app.processEvents()
            for event in self.progress:
                if event["task_id"] == task_id and event["status"] not in ("progress", "delta", "partial", "running"):
                    self.assertFields(event, kind=kind, status=status)
                    return event
        self.fail(f"No terminal aiProgress for {task_id}: {self.progress}")

    def test_metrics_status_import_refresh_and_switch_existing_items(self):
        bridge = self.bridge
        self.assertFields(self.success(bridge.getJournalMetricsStatus()), partition_scheme="cas_2025",
                          total_journals=0, syncing=False)
        with open_library_store(self.root) as store:
            paper = store.add_item(TITLE, journal="Nat Commun", auto_enrich_metrics=False)
        result = self.success(bridge.importJournalMetricsFiles(json.dumps(metrics_files(self.root))))
        self.assertEqual([entry["kind"] for entry in result["imported"]], ["jcr", "cas_2025", "xr_2026"])
        self.assertFields(result["status"], total_journals=2, jcr_count=2, cas_2025_count=1, xr_2026_count=1)
        self.assertFields(self.success(bridge.refreshAllJournalMetrics(False)), updated=1, total=1)
        with open_library_store(self.root) as store:
            self.assertFields(store.get_item(paper["id"]), impact_factor="16.7", jcr_quartile="SCI Q1",
                              cas_partition=LOCAL_CAS)
        changed = self.success(bridge.setJournalPartitionScheme("xr_2026", True))
        self.assertFields(changed, partition_scheme="xr_2026", updated_items=1)
        self.assertFields(self.success(bridge.getJournalMetricsStatus()), partition_scheme="xr_2026")
        with open_library_store(self.root) as store:
            self.assertFields(store.get_item(paper["id"]), impact_factor="16.7", jcr_quartile="SCI Q1",
                              cas_partition=XR)
        self.assertFields(self.success(bridge.refreshAllJournalMetrics(False)), updated=0, total=1)
        self.metrics_opener.assert_not_called()

    def test_metrics_sync_progress_and_full_library_refresh(self):
        with open_library_store(self.root) as store:
            first = store.add_item(TITLE, journal="Nat Commun")
            second = store.add_item("Peat", journal="Marsh Reports")

        def download(url, *, timeout):
            name = urlsplit(url).path.rsplit("/", 1)[-1]
            return response(SHOW_JCR[name].encode("utf-8"))

        self.metrics_opener.side_effect = download
        done = self.finish_task(self.bridge.syncOnlineJournalMetrics(True), "metrics_sync")
        self.assertEqual(self.metrics_opener.call_count, 3)
        self.assertFields(done, percent=100, synced=["jcr", "cas_2025", "xr_2026"], warnings=[], updated_items=2)
        self.assertFields(done["metrics_status"], jcr_count=2, cas_2025_count=1, xr_2026_count=1)
        running = [e for e in self.progress if e["task_id"] == done["task_id"] and e["status"] == "running"]
        self.assertTrue(set(done["synced"]).issubset({e.get("stage") for e in running}))
        percentages = [e["percent"] for e in running]
        self.assertEqual(percentages, sorted(percentages))
        self.assertLess(percentages[-1], 100)
        self.assertFields(self.success(self.bridge.getJournalMetricsStatus()), total_journals=2, syncing=False)
        self.assertIn("library", self.events)
        with open_library_store(self.root) as store:
            self.assertFields(store.get_item(first["id"]), impact_factor="16.7", jcr_quartile="SCI Q1",
                              cas_partition=LOCAL_CAS)
            self.assertFields(store.get_item(second["id"]), impact_factor="2.6", jcr_quartile="ESCI Q1")

    def test_pdf_glossary_scan_save_list_and_delete_slots(self):
        with open_library_store(self.root) as store:
            item, att = add_pdf(store, pages=SPLIT_SENTENCE)
        scan = self.success(self.bridge.scanPdfAbbreviations(att["id"]))
        self.assertFields(scan, candidates=[SOC, DOC], existing=[])
        payload = dict(scan["candidates"][1], attachment_id=att["id"], meaning_zh="溶解有机碳")
        saved = self.success(self.bridge.savePdfGlossaryTerm(json.dumps(payload)))
        term = saved["term"]
        self.assertFields(term, **payload, item_id=item)
        self.assertEqual(saved["terms"], [term])
        self.assertEqual(self.success(self.bridge.listPdfGlossary(item))["terms"], [term])
        self.assertEqual(self.success(self.bridge.scanPdfAbbreviations(att["id"]))["existing"], [term])
        self.assertFields(self.success(self.bridge.deletePdfGlossaryTerm(term["id"])), deleted=True, terms=[])
        self.assertEqual(self.success(self.bridge.listPdfGlossary(item))["terms"], [])

    @pytest.mark.usefixtures("library_tmp_path")
    def test_docx_reader_translation_figures_glossary_and_saved_tab(self):
        bridge = self.bridge
        model = Mock(model_name="writer")
        self.owner.model_factory = Mock(return_value=model)
        self.owner.api_profiles = model_profiles()
        with open_library_store(self.root) as store:
            att = add_docx(store, self.root)
            tabs_path = store.library_dir / "reader-tabs.json"
        aid = att["id"]
        doc = parse_docx_document(att["file_path"])
        self.assertFields(doc, doc_type="docx", page_count=1, outline=[{"title": "Methods", "level": 1, "page": 1}])
        heading, paragraph, table, png, tiff = doc["blocks"]
        self.assertFields(heading, kind="heading", text="Methods")
        self.assertFields(paragraph, kind="paragraph", text=WORD_TEXT)
        self.assertFields(table, kind="table", rows=WORD_ROWS)
        for image, width in ((png, 96), (tiff, 128)):
            self.assertFields(image, kind="image", width=width, height=64)
            self.assertRegex(image["data_url"], r"^data:image/(png|jpeg);base64,")

        info = self.success(bridge.getPdfInfo(aid))
        self.assertFields(info, doc_type="docx", filename="study.docx", page_count=1, outline=doc["outline"])
        page = self.success(bridge.getWordPage(aid, 1))
        self.assertFields(page, doc_type="docx", blocks=doc["blocks"], translation=None)
        self.assertFields(self.success(bridge.scanPdfAbbreviations(aid)), candidates=[SOC])

        model.invoke.side_effect = word_reply
        done = self.finish_task(bridge.translatePdfPage(aid, 1, False), "translate_pdf_page")
        self.assertFields(done, cached=False, source_hash=page["source_hash"], translated_pages=[1])
        translated = self.success(bridge.getWordPage(aid, 1))["translation"]
        self.assertEqual(translated["blocks"], done["blocks"])
        title_zh, text_zh, table_zh = translated["blocks"]
        self.assertFields(title_zh, id=heading["id"], translation="方法")
        self.assertFields(text_zh, id=paragraph["id"], translation=WORD_ZH)
        self.assertFields(table_zh, id=table["id"], rows_zh=WORD_ROWS_ZH)

        model.invoke.side_effect = None
        model.invoke.return_value = FIGURE_ZH
        figure = json.dumps({"figure_id": tiff["figure_id"], "use_web_search": False})
        answer = self.finish_task(bridge.askPdfFigure(aid, 1, figure, "解释第二张图"), "ask_pdf_figure")
        self.assertFields(answer, answer=FIGURE_ZH, figure_id=tiff["figure_id"], image_data_url=tiff["data_url"])
        _, picture = model.invoke.call_args.args[0][-1].content
        self.assertEqual(picture["image_url"]["url"], tiff["data_url"])
        self.search.assert_not_called()

        tab = dict(attachment_id=aid, page=1, mode="bilingual", zoom=1.25, scroll_top=.375)
        payload = dict(tabs=[tab], active_id=aid, reader_open=True)
        saved = self.success(bridge.saveReaderTabs(json.dumps(payload)))
        disk = json.loads(tabs_path.read_text(encoding="utf-8"))
        self.assertFields(disk, active_id=aid, reader_open=True)
        persisted, = disk["tabs"]
        self.assertFields(persisted, **tab, item_id=att["item_id"], file_name="study.docx", file_path=att["file_path"])
        self.assertEqual(saved, dict(ok=True, **disk))
        self.assertEqual(self.success(bridge.getReaderTabs()), saved)

    @pytest.mark.usefixtures("library_tmp_path")
    def test_legacy_doc_suggests_saving_as_docx(self):
        path = self.root / "legacy.doc"
        path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        with open_library_store(self.root) as store:
            item = store.add_item("Legacy")
            att = store.add_attachment(item["id"], str(path), copy_file=False)
        result = json.loads(self.bridge.getPdfInfo(att["id"]))
        self.assertFalse(result["ok"])
        self.assertRegex(result["error"], r"旧版.*\.doc\b.*另存为\s*\.docx")

    def test_reader_tabs_persist_deduplicate_and_drop_invalid_attachments(self):
        with open_library_store(self.root) as store:
            item, main = add_pdf(store)
            _, extra = add_pdf(store, "Control", "control.pdf")
            _, deleted = add_pdf(store, "Supplement", "supplement.pdf")
            first = dict(attachment_id=main["id"], page=2, mode="bilingual", zoom=1.25, scroll_top=.125)
            tabs = [first, dict(attachment_id=extra["id"]), dict(first, page=1), dict(attachment_id=deleted["id"])]
            saved = store.save_reader_tabs(dict(tabs=tabs, active_id=main["id"], reader_open=True))
            self.assertEqual([t["attachment_id"] for t in saved["tabs"]], [main["id"], extra["id"], deleted["id"]])
            self.assertFields(saved["tabs"][0], **first, item_id=item, file_name="soil.pdf", file_path=main["file_path"])
            self.assertEqual(json.loads(store.reader_tabs_path.read_text(encoding="utf-8")), saved)

        self.assertEqual(self.success(self.bridge.getReaderTabs()), dict(ok=True, **saved))
        payload = dict(tabs=tabs, active_id=extra["id"], reader_open=False)
        updated = dict(saved, active_id=extra["id"], reader_open=False)
        self.assertEqual(self.success(self.bridge.saveReaderTabs(json.dumps(payload))), dict(ok=True, **updated))
        self.assertEqual(self.events, [])
        with open_library_store(self.root) as reopened:
            self.assertEqual(reopened.get_reader_tabs(), updated)
            self.assertTrue(reopened.delete_attachment(deleted["id"]))
            self.assertEqual(reopened.get_reader_tabs()["tabs"], saved["tabs"][:2])
            self.assertTrue(reopened.trash_item(item))
        self.assertEqual(self.success(self.bridge.getReaderTabs())["tabs"], saved["tabs"][1:2])
        Path(extra["file_path"]).unlink()
        self.assertFields(self.success(self.bridge.getReaderTabs()), tabs=[], active_id="", reader_open=False)

    def test_pdf_info_lists_only_siblings_and_marks_current_pdf(self):
        with open_library_store(self.root) as store:
            item, main = add_pdf(store)
            supplement = store.library_dir / "supplement.pdf"
            supplement.write_bytes(make_pdf(CONTROL))
            extra = store.add_attachment(item, str(supplement), copy_file=False)
            notes = store.library_dir / "notes.txt"
            notes.write_text(CONTROL, encoding="utf-8")
            text = store.add_attachment(item, str(notes), copy_file=False)
            add_pdf(store, "Another study", "other.pdf")
        info = self.success(self.bridge.getPdfInfo(extra["id"]))
        self.assertCountEqual(
            [(a["id"], a["filename"], a["is_pdf"], a["is_current"]) for a in info["sibling_attachments"]],
            [(main["id"], "soil.pdf", True, False), (extra["id"], "supplement.pdf", True, True),
             (text["id"], "notes.txt", False, False)],
        )

    def test_pdf_binary_round_trip_and_rejected_attachments(self):
        with open_library_store(self.root) as store:
            attachment = add_layout_pdf(store)
        aid = attachment["id"]
        path = Path(attachment["file_path"])
        original = path.read_bytes()
        binary = self.success(self.bridge.getPdfBinary(aid))
        self.assertFields(binary, attachment_id=aid, filename=path.name, size_bytes=len(original))
        self.assertEqual(base64.b64decode(binary["base64"], validate=True), original)
        with patch.object(pdf_layout, "_render_page_image") as render:
            page = self.success(self.bridge.getPdfPage(aid, 1, False))
        render.assert_not_called()
        self.assertEqual(page["image_data_url"], "")
        self.assertIn(SAMPLE, page["raw_text"])

        def rejected(attachment_id, reason):
            result = json.loads(self.bridge.getPdfBinary(attachment_id))
            self.assertIs(result["ok"], False)
            self.assertIn(reason, result["error"])
            self.assertNotIn("base64", result)

        rejected("missing-attachment", "附件不存在")
        path.write_bytes(b"not a PDF\n" + original)
        rejected(aid, "不是有效的 PDF")
        with path.open("wb") as stream:
            stream.write(original)
            stream.truncate(50 * 1024 * 1024 + 1)
        rejected(aid, "超过 50 MB")

    def test_async_pdf_page_requests_are_cached_lifo_and_bounded(self):
        with open_library_store(self.root) as store:
            path = store.library_dir / "queued.pdf"
            path.write_bytes(make_pdf(*[f"Page {index}." for index in range(1, 10)]))
            item = store.add_item("Queued pages")
            attachment = store.add_attachment(item["id"], str(path), copy_file=False)
        aid = attachment["id"]

        ready = []
        self.bridge.pdfPageReady.connect(lambda raw: ready.append(json.loads(raw)))
        first = self.success(self.bridge.requestPdfPage("first", aid, 1, False))
        self.assertTrue(first["queued"])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(row["request_id"] == "first" for row in ready):
            self.app.processEvents()
            time.sleep(.01)
        delivered = next(row for row in ready if row["request_id"] == "first")
        expected = self.success(self.bridge.getPdfPage(aid, 1, False))
        self.assertEqual(delivered["page"], {key: expected[key] for key in expected if key != "ok"})
        cached = self.success(self.bridge.requestPdfPage("cached", aid, 1, False))
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["page"], delivered["page"])

        started = threading.Event()
        release = threading.Event()
        original_reader = library_bridge.extract_pdf_page_layout
        calls = 0

        def slow_reader(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                self.assertTrue(release.wait(5))
            return original_reader(*args, **kwargs)

        ready.clear()
        with patch.object(library_bridge, "extract_pdf_page_layout", side_effect=slow_reader):
            self.assertTrue(self.success(
                self.bridge.requestPdfPage("burst-1", aid, 2, False)
            )["queued"])
            self.assertTrue(started.wait(5))
            for number in range(2, 9):
                self.assertTrue(self.success(
                    self.bridge.requestPdfPage(f"burst-{number}", aid, number + 1, False)
                )["queued"])
            release.set()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and len(ready) < 8:
                self.app.processEvents()
                time.sleep(.01)

        self.assertEqual({row["request_id"] for row in ready},
                         {f"burst-{number}" for number in range(1, 9)})
        cancelled = [row["request_id"] for row in ready if row.get("cancelled")]
        self.assertCountEqual(cancelled, ["burst-1", "burst-2"])
        successful = [row["request_id"] for row in ready if row.get("ok")]
        self.assertEqual(successful, [f"burst-{number}" for number in range(8, 2, -1)])
        self.bridge.stop_tasks()
        self.assertFalse(any(thread.name.startswith("library-pdf") for thread in threading.enumerate()))

    def test_four_way_pdf_translation_emits_cumulative_partials_then_caches_done(self):
        with open_library_store(self.root) as store:
            aid = add_layout_pdf(store, extra_paragraphs=19)["id"]
        page = self.success(self.bridge.getPdfPage(aid, 1, False))
        ids = [b["id"] for b in page["blocks"] if b["translatable"]]
        self.assertEqual(len(ids), 25)
        # The first four requests must all be running before any can finish.
        ready = threading.Barrier(4, timeout=3)

        def reply(messages):
            rows = json.loads(messages[-1].content)
            if rows[0]["id"] != ids[-1]:
                ready.wait()
            return json.dumps({"blocks": [{"id": row["id"], "translation": "译" + row["id"]} for row in rows]})

        model = Mock(model_name="writer")
        model.invoke.side_effect = reply
        self.owner.model_factory = Mock(return_value=model)
        with patch.object(library_ai, "ThreadPoolExecutor", wraps=library_ai.ThreadPoolExecutor) as pool:
            done = self.finish_task(self.bridge.translatePdfPage(aid, 1, False), "translate_pdf_page")
        pool.assert_called_once_with(max_workers=4)
        chunks = [[row["id"] for row in json.loads(call.args[0][-1].content)] for call in model.invoke.call_args_list]
        self.assertCountEqual(chunks, [ids[i:i + 6] for i in range(0, len(ids), 6)])
        events = [e for e in self.progress if e["task_id"] == done["task_id"]]
        self.assertEqual([e["status"] for e in events], ["partial"] * 5 + ["done"])
        self.assertFields(done, cached=False, translated_pages=[1], source_hash=page["source_hash"])
        translated = [b for b in done["blocks"] if b["translation"]]
        self.assertEqual([(b["id"], b["translation"]) for b in translated], [(i, "译" + i) for i in ids])
        self.assertEqual(done["translated_text"], "\n\n".join("译" + i for i in ids))
        seen = set()
        for event in events[:-1]:
            self.assertFields(event, kind="translate_pdf_page", attachment_id=aid, page_number=1)
            current = {b["id"] for b in event["blocks"]}
            self.assertLess(seen, current)
            self.assertIn([i for i in ids if i in current - seen], chunks)
            self.assertEqual(event["blocks"], [b for b in translated if b["id"] in current])
            seen = current
        self.assertEqual(seen, set(ids))
        with open_library_store(self.root) as reopened:
            saved = reopened.get_pdf_translation(aid, 1)
            self.assertFields(saved, blocks=done["blocks"], translated_text=done["translated_text"],
                              source_hash=done["source_hash"], model_label=done["model_label"])
        hit = self.finish_task(self.bridge.translatePdfPage(aid, 1, False), "translate_pdf_page")
        self.assertFields(hit, cached=True, blocks=done["blocks"], translated_text=done["translated_text"])
        self.assertEqual([e for e in self.progress if e["task_id"] == hit["task_id"]], [hit])
        self.assertEqual(model.invoke.call_count, 5)

    def test_ai_slots_config_translation_progress_pdf_selection_and_qa(self):
        bridge = self.bridge
        model = Mock()
        self.owner.api_profiles = model_profiles()
        self.owner.model_factory = Mock(return_value=model)
        config = self.success(bridge.getAiConfig())
        self.assertNotIn(KEY, json.dumps(config))
        self.assertFields(config["settings"], mode="inherit_writing")
        self.assertEqual(self.success(bridge.setAiConfig(json.dumps(CUSTOM)))["settings"], CUSTOM)
        self.assertEqual(self.success(bridge.getAiConfig())["settings"], CUSTOM)
        with open_library_store(self.root) as store:
            item, attachment = add_pdf(store)
            other = store.add_item("Another paper")["id"]
        aid = attachment["id"]
        model.invoke.side_effect = [
            '{"title_zh":"碳通量","abstract_zh":"土壤碳研究","ai_summary":"速览"}',
            json.dumps({"translations": [{"id": other, "title_zh": "另一篇论文"}]}),
            PAGE_REPLY, "土壤样品", "下降 23% [第2页]",
        ]
        translated = self.finish_task(bridge.translateItem(item, '{"generate_summary":true}'), "translate_item")
        self.assertEqual(translated["model_label"], "translator")
        self.assertFields(translated["item"], id=item, title_zh="碳通量", title_zh_source="ai",
                          abstract_zh="土壤碳研究", ai_summary="速览")
        batch = self.finish_task(bridge.batchTranslateItems(json.dumps([item, other]), "{}"), "batch_translate")
        self.assertFields(batch, translated=1, skipped=1, updated_ids=[other])
        progress, done = [e for e in self.progress if e["task_id"] == batch["task_id"]]
        self.assertFields(progress, status="progress", done=2, total=2, current_title="Another paper")
        self.assertEqual(done, batch)
        self.assertFields(self.success(bridge.getPdfInfo(aid)), item_id=item, page_count=2, translated_pages=[])
        page = self.success(bridge.getPdfPage(aid, 1, False))
        self.assertFields(page, paragraphs=[PAGE_ONE], translation=None, image_data_url="")
        result = self.finish_task(bridge.translatePdfPage(aid, 1, False), "translate_pdf_page")
        self.assertFields(result, cached=False, translated_pages=[1], translated_text=PAGE_ZH)
        hit = self.finish_task(bridge.translatePdfPage(aid, 1, False), "translate_pdf_page")
        self.assertFields(hit, cached=True, translated_pages=[1], translated_text=PAGE_ZH)
        self.assertEqual(model.invoke.call_count, 3)
        page = self.success(bridge.getPdfPage(aid, 1, True))
        self.assertTrue(page["image_data_url"].startswith("data:image/jpeg;base64,"))
        self.assertFields(page["translation"], translated_text=PAGE_ZH, source_hash=page["source_hash"])
        selection = bridge.translateSelection('{"text":"soil samples","action":"explain"}')
        self.assertFields(self.finish_task(selection, "translate_selection"), action="explain",
                          source_text="soil samples", result_text="土壤样品", model_label="translator")
        question = bridge.askLibraryPapers(json.dumps({"item_ids": [item], "question": "排放变化？"}))
        answer = self.finish_task(question, "ask_papers")
        self.assertFields(answer, model_label="writer", answer="下降 23% [第2页]")
        self.owner.model_factory.assert_called_with("writing")
        self.assertFields(answer["sources"][0], item_id=item, pages_used=[1, 2], used_pdf=True)
        record, = self.success(bridge.listQaHistory(item))["records"]
        self.assertEqual(record, answer["qa"])
        self.assertTrue(self.success(bridge.deleteQaHistory(record["id"]))["deleted"])
        self.assertEqual(self.success(bridge.listQaHistory(item))["records"], [])
        self.assertIn("library", self.events)

    def test_native_selection_stream_reuses_frontend_context_without_layout(self):
        with open_library_store(self.root) as store:
            aid = add_layout_pdf(store)["id"]
        info = self.success(self.bridge.getPdfInfo(aid))
        self.assertEqual(info["page_sizes"], [{"page": n, "width": 612, "height": 792} for n in (1, 2)])
        raw = self.success(self.bridge.getPdfPage(aid, 1, False))["raw_text"]
        hit = self.success(self.bridge.resolvePdfSelection(aid, 1, *SAMPLE_POINTS))
        self.assertNativeSelection(hit, raw, "soil samples")
        model = Mock(model_name="writer")
        model.stream.return_value = ["<think>hidden</think>", "土壤", "样品"]
        self.owner.model_factory = Mock(return_value=model)
        payload = json.dumps(dict(attachment_id=aid, page_number=1, text=hit["text"], context_text=hit["context_text"]))
        with patch.object(library_bridge, "extract_pdf_page_layout") as extract:
            done = self.finish_task(self.bridge.translateSelection(payload), "translate_selection")
            extract.assert_not_called()
        self.owner.model_factory.assert_called_once_with("writing", reasoning_effort="low", max_tokens=768)
        self.assertFields(done, context_used=True, result_text="土壤样品", source_text=hit["text"])
        self.assertIn(f"<context>\n{hit['context_text']}\n</context>", model.stream.call_args.args[0][-1].content)
        events = [e for e in self.progress if e["task_id"] == done["task_id"]]
        self.assertFields(events[0], status="delta", result_text="土壤")
        self.assertTrue(all(e["status"] == "delta" for e in events[:-1]))
        self.assertEqual(events[-1], done)
        model.invoke.assert_not_called()

    def test_pdf_layout_cache_batch_selection_context_and_figure_slots(self):
        bridge = self.bridge
        model = Mock(model_name="writer")
        self.owner.model_factory = Mock(return_value=model)
        self.owner.api_profiles = model_profiles()
        with open_library_store(self.root) as store:
            aid = add_layout_pdf(store)["id"]
        page = self.success(bridge.getPdfPage(aid, 1, True))
        self.assertFields(page, annotations=[], translation=None, page_number=1, page_count=2)
        self.assertIn(SAMPLE, [line["text"] for line in page["lines"]])
        self.assertIn(CAPTION, [block["text"] for block in page["blocks"]])
        model.invoke.side_effect = layout_reply
        first = self.finish_task(bridge.translatePdfPage(aid, 1, False), "translate_pdf_page")
        self.assertFields(first, cached=False, source_hash=page["source_hash"], translated_pages=[1])
        hit = self.finish_task(bridge.translatePdfPage(aid, 1, False), "translate_pdf_page")
        self.assertFields(hit, cached=True, blocks=first["blocks"], translated_pages=[1])
        model.invoke.assert_called_once()
        for src, cached in zip(page["blocks"], hit["blocks"], strict=True):
            self.assertFields(cached, id=src["id"], line_rects=src["line_rects"],
                              translation=LAYOUT_ZH.get(src["kind"], ""))
        batch = self.finish_task(bridge.batchTranslatePdfPages(aid, 1, 2, False), "batch_translate_pdf")
        self.assertFields(batch, total=2, translated=1, cached=1, failed=0, translated_pages=[1, 2])
        progress = [e for e in self.progress if e["task_id"] == batch["task_id"] and e["status"] == "progress"]
        self.assertEqual([(e["done"], e["page_number"], e["translated_pages"]) for e in progress],
                         [(1, 1, [1]), (2, 2, [1, 2])])
        self.assertEqual(model.invoke.call_count, 2)
        model.invoke.side_effect = ["土壤样品", FIGURE_ZH]
        selection = bridge.translateSelection(json.dumps(dict(attachment_id=aid, page_number=1, text="soil samples")))
        result = self.finish_task(selection, "translate_selection")
        self.assertFields(result, context_used=True, source_text="soil samples", result_text="土壤样品")
        prompt = model.invoke.call_args.args[0][-1].content
        self.assertIn(f"<context>\n{HEADER} Methods {SAMPLE} {WEIGH}", prompt)
        self.assertIn("<selection>\nsoil samples\n</selection>", prompt)
        figures = self.finish_task(bridge.translatePageFigures(aid, 1), "translate_figures")
        self.assertFields(figures, attachment_id=aid, page_number=1, result_text=FIGURE_ZH)
        text, image = model.invoke.call_args.args[0][-1].content
        self.assertIn(CAPTION, text["text"])
        self.assertIn(TABLE, text["text"])
        self.assertEqual(image["image_url"]["url"], page["image_data_url"])

    def test_render_and_ask_pdf_figure_send_same_crop_and_emit_done(self):
        model = Mock(model_name="writer")
        model.invoke.return_value = FIGURE_ZH
        self.owner.model_factory = Mock(return_value=model)
        self.owner.api_profiles = model_profiles()
        with open_library_store(self.root) as store:
            aid = add_layout_pdf(store, figure=True)["id"]
        page = self.success(self.bridge.getPdfPage(aid, 1, False))
        plot, = page["figures"]
        rect = {k: plot[k] for k in "xywh"}
        crop = self.success(self.bridge.renderPdfRegion(aid, 1, *rect.values()))
        self.assertGreater(crop["width"], 1200)
        self.assertFalse(json.loads(self.bridge.renderPdfRegion(aid, 1, 0, 0, -1, .1))["ok"])
        self.assertFalse(json.loads(self.bridge.askPdfFigure(aid, 1, "{}", "读图"))["ok"])
        self.search.return_value = {"results": [WEB_SOURCE]}
        raw = self.bridge.askPdfFigure(aid, 1, json.dumps(dict(plot, use_web_search=True)), "解释回归结果")
        done = self.finish_task(raw, "ask_pdf_figure")
        self.assertFields(done, attachment_id=aid, page_number=1, rect=rect, caption=CAPTION, answer=FIGURE_ZH,
                          image_data_url=crop["image_data_url"], used_web_search=True, web_sources=[WEB_SOURCE])
        text, picture = model.invoke.call_args.args[0][-1].content
        self.assertEqual(picture, {"type": "image_url", "image_url": {"url": crop["image_data_url"]}})
        for clue in ("解释回归结果", "Soil study", "图注：" + CAPTION, "本页上下文：" + page["raw_text"], WEB_SOURCE["url"]):
            self.assertIn(clue, text["text"])

    def test_pdf_annotation_slots_page_scope_and_markdown(self):
        bridge = self.bridge
        with open_library_store(self.root) as store:
            aid = add_layout_pdf(store)["id"]
        self.assertFields(self.success(bridge.getPdfInfo(aid)), outline=[], annotation_count=0)

        def save(**data):
            return self.success(bridge.savePdfAnnotation(json.dumps(data)))["annotation"]

        second = save(attachment_id=aid, page_number=2, quote_text=PAGE_TWO, color="purple")
        first = save(attachment_id=aid, page_number=1, quote_text=SAMPLE + "\n" + WEIGH)
        edited = save(id=first["id"], note="采样方法\n重复称量", color="blue")
        self.assertFields(edited, id=first["id"], color="blue", note="采样方法\n重复称量")
        self.assertFields(self.success(bridge.getPdfInfo(aid)), outline=[], annotation_count=2)
        self.assertEqual(self.success(bridge.listPdfAnnotations(aid, 0))["annotations"], [edited, second])
        self.assertEqual(self.success(bridge.listPdfAnnotations(aid, 1))["annotations"], [edited])
        self.assertEqual(self.success(bridge.getPdfPage(aid, 2, False))["annotations"], [second])
        export = self.success(bridge.exportPdfAnnotations(aid))
        self.assertFields(export, count=2, markdown=(
            f"# Soil study\n\n## 第 1 页\n\n> {SAMPLE}\n> {WEIGH} [蓝]\n\n- 批注：采样方法\n  重复称量\n\n"
            f"## 第 2 页\n\n> {PAGE_TWO} [紫]\n"
        ))
        self.assertTrue(self.success(bridge.deletePdfAnnotation(edited["id"]))["deleted"])
        self.assertEqual(self.success(bridge.getPdfInfo(aid))["annotation_count"], 1)
        self.assertEqual(self.success(bridge.listPdfAnnotations(aid, 0))["annotations"], [second])

    def test_cancel_and_shutdown_discard_late_response_and_join_workers(self):
        bridge = self.bridge
        started = threading.Event()

        def delayed_reply(messages):
            # Wait for the actual worker's cancellation event, not a timing guess.
            with bridge._tasks_lock:
                cancel = next(cancel for worker, cancel in bridge._tasks.values()
                              if worker is threading.current_thread())
            started.set()
            cancel.wait(5)
            return '{"title_zh":"过期响应"}'

        self.owner.model_factory = Mock(return_value=SimpleNamespace(invoke=delayed_reply, model_name="slow"))
        item = self.success(bridge.saveItem('{"title":"Delayed paper"}'))["item"]["id"]
        raw = bridge.translateItem(item, "{}")
        task_id = self.success(raw)["task_id"]
        self.assertTrue(started.wait(3))
        self.assertTrue(self.success(bridge.cancelAiTask(task_id))["cancelled"])
        self.finish_task(raw, "translate_item", "cancelled")
        started.clear()
        second = self.success(bridge.translateItem(item, "{}"))["task_id"]
        self.assertTrue(started.wait(3))
        worker, cancel = bridge._tasks[second]
        bridge.stop_tasks()
        self.assertTrue(cancel.is_set())
        self.assertFalse(worker.is_alive())
        self.assertFalse(bridge._tasks)
        self.app.processEvents()
        self.assertEqual([e["task_id"] for e in self.progress], [task_id])
        self.assertEqual(self.success(bridge.libraryState())["items"][0]["title_zh"], "")

    def test_without_project_save_lookup_refresh_and_export(self):
        bridge = self.bridge
        self.assertFields(self.success(bridge.libraryState()), project_id="", items=[])
        self.assertFalse(json.loads(bridge.saveItem("{}"))["ok"])
        self.assertEqual(self.events, [])
        saved = self.success(bridge.saveItem(json.dumps({
            "title": TITLE, "journal": "Nature", "auto_enrich_metrics": False,
        })))["item"]
        self.assertFields(saved, project_id="", impact_factor="")
        self.success(bridge.saveItem(json.dumps({"id": saved["id"], "title_zh": TRANSLATION})))
        result = self.success(bridge.refreshJournalMetrics(saved["id"], False))
        self.assertEqual(result["updated"], 1)
        self.assertFields(result["item"], title_zh=TRANSLATION, **BUILTIN_JOURNALS["Nature"])
        folder = self.success(bridge.createCollection("冻土", ""))["collection"]
        metadata = dict(title="Ice model", doi=DOI, authors=["Yi Li"], journal="EST")
        with patch.object(library_bridge, "lookup_reference_metadata", return_value=metadata) as lookup:
            added = self.success(bridge.lookupAndAdd(DOI, folder["id"]))["item"]
        lookup.assert_called_once_with(DOI, literature_settings=None)
        self.assertFields(added, project_id="", collection_ids=[folder["id"]], first_author="Yi Li")
        self.assertEqual(self.success(bridge.libraryState())["counts"]["all"], 2)
        exported = self.success(bridge.exportCitations(json.dumps([saved["id"], added["id"]]), "gbt7714"))
        self.assertEqual(exported["count"], 2)
        self.assertIn(TITLE + "[J]", exported["text"])
        self.assertIn("DOI: " + DOI, exported["text"])
        self.assertEqual(self.events, ["library"] * 5)

    @pytest.mark.usefixtures("library_tmp_path")
    def test_sync_stale_sources_detects_delayed_endnote_groups_and_zotero_wal(self):
        zotero, db, _ = self.zotero()
        library = self.root / "Research.enl"
        library.touch()
        database = library.with_suffix(".Data") / "sdb" / "sdb.eni"
        database.parent.mkdir(parents=True)
        with closing(sqlite3.connect(database)) as endnote:
            endnote.executescript("""
                CREATE TABLE refs(id INTEGER PRIMARY KEY, title TEXT);
                CREATE TABLE groups(group_id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE group_refs(group_id INTEGER, refs_id INTEGER);
                INSERT INTO refs VALUES (1, 'Compost');
                INSERT INTO groups VALUES (7, '堆肥研究');
                INSERT INTO group_refs VALUES (7, 1);
            """)
        with open_library_store(self.root) as store:
            eid = store.upsert_source("endnote_local", "Research", str(library))["id"]
            zid = store.upsert_source("zotero_local", "Zotero", str(zotero))["id"]

        def poll():
            result = self.success(self.bridge.syncStaleSources(False))
            self.assertEqual(result["errors"], [])
            return result

        end_sig = connectors.local_source_signature("endnote_local", str(library))
        zot_sig = connectors.local_source_signature("zotero_local", str(zotero))
        first = poll()
        self.assertTrue(first["changed"])
        # The Zotero fixture also contains one trashed paper, absent from the default view.
        self.assertFields(first["summary"], sources=2, added=3)
        with open_library_store(self.root) as store:
            self.assertEqual(store.get_source(eid)["config"]["last_source_signature"], end_sig)
            self.assertEqual(store.get_source(zid)["config"]["last_source_signature"], zot_sig)
            self.assertCountEqual([c["name"] for c in store.list_collections()], ["堆肥研究", "土壤", "冻土"])
            self.assertCountEqual([i["title"] for i in store.list_items()], ["Compost", TITLE])
        self.assertFields(poll(), changed=False, synced=[])

        # EndNote flushes only the sidecar. Advance its mtime even on coarse filesystems.
        before = database.stat()
        with closing(sqlite3.connect(database)) as endnote:
            endnote.executescript("INSERT INTO groups VALUES (8, '延迟分组'); INSERT INTO group_refs VALUES (8, 1);")
        os.utime(database, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        self.assertNotEqual(connectors.local_source_signature("endnote_local", str(library)), end_sig)
        delayed = poll()
        self.assertTrue(delayed["changed"])
        synced, = delayed["synced"]
        self.assertFields(synced, source_id=eid, added=0, updated=1, collections=2)
        with open_library_store(self.root) as store:
            groups = {c["name"]: c["id"] for c in store.list_collections(eid)}
            paper, = store.list_items(collection_id=groups["延迟分组"])
            self.assertFields(paper, title="Compost")
            self.assertCountEqual(paper["collection_ids"], [groups["堆肥研究"], groups["延迟分组"]])

        db.execute("UPDATE collections SET collectionName='冻土观测' WHERE key='FROST'")
        db.commit()
        self.assertNotEqual(connectors.local_source_signature("zotero_local", str(zotero)), zot_sig)
        synced, = poll()["synced"]
        self.assertFields(synced, source_id=zid, added=0, updated=2)
        with open_library_store(self.root) as store:
            self.assertIn("冻土观测", [c["name"] for c in store.list_collections(zid)])
        self.assertFields(poll(), changed=False, synced=[])

    @pytest.mark.usefixtures("library_tmp_path")
    def test_read_flags_filters_and_counts_survive_open_and_external_sync(self):
        bridge = self.bridge
        external = dict(external_key="paper", title="Imported", is_read=False)
        with open_library_store(self.root) as store:
            sid = store.upsert_source("zotero_local", "Zotero", str(self.root))["id"]
            store.sync_external_snapshot(sid, collections=[], items=[external])
            imported, = store.list_items()
            local = store.add_item("Local")["id"]
        aid = imported["id"]

        def check_views(unread, read):
            for view, expected in (("unread", unread), ("read", read)):
                state = self.success(bridge.libraryState(json.dumps({"view": view})))
                self.assertFields(state["counts"], unread=len(unread), read=len(read))
                self.assertCountEqual([i["id"] for i in state["items"]], expected)
                for item in state["items"]:
                    self.assertIs(item["is_read"], view == "read")

        check_views([aid, local], [])
        self.assertFalse(imported["last_opened_at"])
        opened = self.success(bridge.recordOpened(aid))["item"]
        self.assertTrue(opened["last_opened_at"])
        self.assertIs(opened["is_read"], False)
        marked = self.success(bridge.setItemsRead(aid, True))
        self.assertFields(marked["item"], id=aid, is_read=True, last_opened_at=opened["last_opened_at"])
        self.assertIs(self.success(bridge.recordOpened(aid))["item"]["is_read"], True)
        check_views([local], [aid])
        with open_library_store(self.root) as store:
            store.sync_external_snapshot(sid, collections=[], items=[dict(external, title="Revised")])
            self.assertFields(store.get_item(aid), title="Revised", is_read=True)
        self.assertFields(self.success(bridge.setItemsRead(aid, False)), updated=1, is_read=False)
        check_views([aid, local], [])
        ids = json.dumps([aid, local])
        self.assertFields(self.success(bridge.setItemsRead(ids, True)), updated=2, is_read=True)
        check_views([], [aid, local])
        self.assertFields(self.success(bridge.setItemsRead(ids, False)), updated=2, is_read=False)
        check_views([aid, local], [])

    def test_source_lifecycle_and_failed_sync_status(self):
        path = self.root / "import.ris"
        path.write_text("TY  - JOUR\nID  - 42\nTI  - Imported\nER  -\n", encoding="utf-8")
        bridge = self.bridge
        connected = self.success(bridge.connectSource(json.dumps({
            "source_type": "file_import", "name": "RIS", "location": str(path), "sync_now": False,
        })))
        sid = connected["source"]["id"]
        self.assertIsNone(connected["sync"])
        self.assertFields(self.success(bridge.syncSource(sid))["summary"], added=1, updated=0)
        self.assertFields(self.success(bridge.syncSource(""))["summary"], added=0, updated=1)
        item, = self.success(bridge.libraryState())["items"]
        self.assertFields(item, title="Imported", source_id=sid)
        self.assertTrue(self.success(bridge.removeSource(sid, False))["deleted"])
        state = self.success(bridge.libraryState())
        self.assertEqual(state["sources"], [])
        self.assertFields(state["items"][0], id=item["id"], source_id=None)
        error = HTTPError("https://example.test", 403, KEY, {}, None)
        with patch.object(connectors, "urlopen", side_effect=error):
            failed = json.loads(bridge.connectSource(json.dumps({
                "name": "Cloud", "source_type": "zotero_web", "api_key": KEY, "location": "42",
            })))
        self.assertFalse(failed["ok"])
        self.assertFields(failed["source"], has_api_key=True, last_sync_status="error")
        self.assertNotIn(KEY, json.dumps(failed))
        self.assertNotIn(KEY, bridge.libraryState())
        self.assertEqual(self.events, ["library"] * 5)

    def test_endnote_bidirectional_sync_queue_and_push_are_offline(self):
        bridge = self.bridge
        with open_library_store(self.root) as store:
            source = store.upsert_source("endnote_local", "Offline EndNote", str(self.root / "Offline.enl"))
            source_id = source["id"]
            remote = store.sync_external_snapshot(
                source_id,
                collections=[
                    {"external_key": "remote-a", "name": "Remote A"},
                    {"external_key": "remote-b", "name": "Remote B"},
                ],
                items=[
                    {"external_key": "move", "title": "Move me", "year": 2024,
                     "collection_external_keys": ["remote-a"]},
                    {"external_key": "trash", "title": "Trash me", "year": 2023,
                     "collection_external_keys": ["remote-a"]},
                ],
            )
            self.assertEqual(remote["added"], 2)
            by_key = {item["external_key"]: item for item in store.list_items()}
            move, trash = by_key["move"], by_key["trash"]
            remote_b = next(c for c in store.list_collections(source_id) if c["name"] == "Remote B")

        self.assertFields(self.success(bridge.setItemCollections(json.dumps({
            "item_id": move["id"], "collection_ids": [remote_b["id"]],
        }))), updated=1)
        self.assertFields(self.success(bridge.trashItem(trash["id"])), trashed=True)
        with open_library_store(self.root) as store:
            local_snapshot = store.sync_external_snapshot(
                source_id,
                collections=[
                    {"external_key": "remote-a", "name": "Remote A"},
                    {"external_key": "remote-b", "name": "Remote B"},
                ],
                items=[
                    {"external_key": "move", "title": "Move me", "year": 2024,
                     "collection_external_keys": ["remote-a"]},
                    {"external_key": "trash", "title": "Trash me", "year": 2023,
                     "collection_external_keys": ["remote-a"]},
                ],
            )
            self.assertEqual(store.get_item(move["id"])["collection_ids"], [remote_b["id"]])
            self.assertTrue(store.get_item(trash["id"])["trashed"])
            self.assertCountEqual([row["action"] for row in store.list_outbox(source_id=source_id)],
                                  ["move", "trash"])
            self.assertEqual(local_snapshot["updated"], 2)

            changed = store.sync_external_snapshot(
                source_id,
                collections=[
                    {"external_key": "remote-a", "name": "Remote A"},
                    {"external_key": "remote-b", "name": "Remote B"},
                ],
                items=[
                    {"external_key": "move", "title": "Move me", "year": 2024,
                     "collection_external_keys": ["remote-b"]},
                    {"external_key": "trash", "title": "Trash me", "year": 2023,
                     "collection_external_keys": ["remote-a"], "trashed": True},
                ],
            )
            self.assertEqual(changed["updated"], 2)
            move_after = store.get_item(move["id"])
            trash_after = store.get_item(trash["id"])
            remote_b = next(c for c in store.list_collections(source_id) if c["name"] == "Remote B")
            self.assertEqual(move_after["collection_ids"], [remote_b["id"]])
            self.assertTrue(trash_after["trashed"])
            self.assertEqual(store.list_outbox(source_id=source_id), [])
            sent = store.list_outbox(source_id=source_id, status="sent")
            self.assertCountEqual([row["action"] for row in sent], ["move", "trash"])

            attachment = self.root / "local.pdf"
            attachment.write_bytes(b"%PDF-1.4\n%%EOF")
            formatted = connectors.format_endnote_enw([{
                "item_type": "journal_article", "title": "Complete record", "authors": ["Ada Lovelace"],
                "journal": "Nature", "year": 2024, "doi": DOI,
                "attachments": [{"file_path": str(attachment)}],
            }], group_label="Imported")
            for line in ("%0 Journal Article", "%T Complete record", "%A Ada Lovelace",
                         "%J Nature", "%D 2024", f"%R {DOI}", f"%> {attachment}"):
                self.assertIn(line, formatted)

            new_item = store.add_item("Push me", authors=["Grace Hopper"], journal="Nature", year=2025,
                                      doi="10.1234/push", source_id=source_id, external_key="new")
            queued = store.record_endnote_add(new_item["id"])
            self.assertEqual(len(queued), 1)

        launcher = Mock(return_value=True)
        bridge._endnote_launcher = launcher
        pushed = self.success(bridge.pushToEndNote(json.dumps({"source_id": source_id})))
        self.assertEqual(pushed["pushed"], 1)
        launcher.assert_called_once()
        enw_path = Path(pushed["enw_path"])
        self.assertTrue(enw_path.is_file())
        self.assertIn("%T Push me", enw_path.read_text(encoding="utf-8"))
        self.assertEqual(self.success(bridge.getEndNoteSyncQueue(source_id))["counts"]["total"], 0)

        with open_library_store(self.root) as store:
            move_row = store.record_outbox(
                source_id, "move", item_id=move["id"], external_key="move",
                detail={"target_collection_names": ["Remote B"]},
            )
        guide = self.success(bridge.exportEndNoteSyncGuide(source_id))
        self.assertIn("Move me", guide["text"])
        self.assertEqual(guide["count"], 1)
        self.assertEqual(self.success(bridge.dismissEndNoteQueue(move_row["id"]))["dismissed"], 1)
        self.assertEqual(self.success(bridge.getEndNoteSyncQueue(source_id))["counts"]["total"], 0)

        saved = self.success(bridge.saveItem(json.dumps({
            "title": "Saved and pushed", "authors": ["Katherine Johnson"], "journal": "Science",
            "year": 2026, "push_to_endnote": True,
        })))
        self.assertEqual(saved["pushed"], 1)
        self.assertEqual(launcher.call_count, 2)
        self.assertEqual(self.success(bridge.getEndNoteSyncQueue(source_id))["counts"]["total"], 0)

    def test_import_open_reveal_copy_to_project_and_delete(self):
        bridge = self.bridge
        pdf = self.root / "article.pdf"
        pdf.write_bytes(b"%PDF-1.4\n%%EOF")
        self.assertTrue(self.success(bridge.importFile("", ""))["cancelled"])
        self.assertFalse(self.events)
        imported = self.success(bridge.importFile(str(pdf), ""))
        self.assertEqual(imported["added"], 1)
        paper, = imported["items"]
        self.assertEqual(paper["title"], "article")
        managed, = paper["attachments"]
        self.assertEqual(managed["link_mode"], "managed")
        linked = self.success(bridge.addAttachment(paper["id"], str(pdf), False))["attachment"]
        self.assertTrue(self.success(bridge.openAttachment(linked["id"]))["opened"])
        self.assertTrue(self.success(bridge.revealAttachment(linked["id"]))["revealed"])
        self.open.assert_called_once_with(str(pdf))
        self.reveal.assert_called_once_with(str(pdf))
        recent, = self.success(bridge.libraryState('{"view":"recent"}'))["items"]
        self.assertFields(recent, id=paper["id"], is_read=True)
        failed = json.loads(bridge.copyAttachmentToProject(linked["id"]))
        self.assertFalse(failed["ok"])
        self.assertIn("写作项目", failed["error"])

        workspace = self.root / "workspace"
        references = workspace / "references"
        references.mkdir(parents=True)
        existing = references / pdf.name
        existing.write_bytes(b"keep")
        project = self.owner.store.create_project(name="论文", workspace_path=workspace, mode="writing")
        self.owner.active_project = project["id"]
        copied = self.success(bridge.copyAttachmentToProject(linked["id"]))
        target = (workspace / copied["relative_path"]).resolve()
        self.assertEqual(copied["project_id"], project["id"])
        self.assertEqual(target.parent, references)
        self.assertEqual(existing.read_bytes(), b"keep")
        self.assertEqual(target.read_bytes(), pdf.read_bytes())
        for entry in (linked, managed):
            self.assertTrue(self.success(bridge.deleteAttachment(entry["id"]))["deleted"])
        self.assertFalse(Path(managed["file_path"]).exists())
        self.assertTrue(pdf.exists())
        self.assertFalse(json.loads(bridge.openAttachment(linked["id"]))["ok"])
        self.assertEqual(self.events, ["library"] * 5)

    def test_read_summary_uses_read_view_and_page_two_without_replaying_old_turn(self):
        from langchain_core.messages import AIMessage, HumanMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        from fireflyccw.runtime import open_agent

        with open_library_store(self.root) as store:
            item_id, att = add_pdf(store, title="Permafrost thaw")
            store.update_item(item_id, abstract="")
            store.save_pdf_translation(att["id"], 2, source_hash="test", source_text="",
                                       translated_text="摘要\n" + "热融滑塌改变高寒草地生态系统碳收支。" * 3)
            store.add_pdf_annotation(att["id"], 2, "Carbon balance", note="关注演化阶段")
            trash = store.add_item("Trashed")["id"]
            store.set_read_status([item_id, trash], True)
            store.trash_item(trash)
            store.add_item("Unread")
        search = next(t for t in library_tools(self.root) if t.name == "search_literature_library")
        self.assertEqual(search.invoke({"read_status": "unread"})["total"], 1)
        self.assertEqual(search.invoke({"limit": 1})["next_offset"], 1)
        calls = []

        class SummaryModel(OfflineModel):
            def _generate(self, messages, **kwargs):
                calls.append(messages)
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="已读一篇"))])

        conversation = {"id": "retry", "mode": "writing", "project_id": "alpha"}
        prompt = "帮我总结已阅读的文献"
        with open_agent("writing", data_root=self.root, project="alpha", session="retry",
                        memory_enabled=False, model=SummaryModel()) as (agent, config):
            agent.update_state(config, {"messages": [
                HumanMessage(id="ui-7", content=prompt), AIMessage(content="旧输出" * 15000),
                HumanMessage(id="ui-8", content="另一个问题"), AIMessage(content="之后的答复"),
            ]})
        worker = window.RequestWorker(conversation, prompt, SummaryModel(), self.root, None,
                                      message_id=7, attachments=[], is_retry=True, context_window=32000)
        self.assertEqual(worker._request(None), ("已读一篇", ""))
        messages, = calls
        self.assertNotIn("旧输出", str(messages))
        result = json.loads(messages[-1].text.split("文献库资料\n")[1])
        self.assertEqual(result["total"], 1)
        row, = result["items"]
        self.assertFields(row, id=item_id, source="PDF 第2页摘要译文")
        self.assertIn("热融滑塌", row["excerpt"])
        self.assertIn("关注演化阶段", row["reading_notes"])

    def test_followup_after_long_pdf_turn_includes_steering_and_retries_only_text(self):
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        from fireflyccw.runtime import open_agent

        calls = []

        class ExplainModel(OfflineModel):
            def _generate(self, messages, **kwargs):
                calls.append(messages)
                text = "<think>...</think>" if len(calls) == 1 else "两处解释"
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])

        model = ExplainModel()
        with open_agent("writing", data_root=self.root, project="alpha", session="terms",
                        memory_enabled=False, model=model) as (agent, config):
            agent.update_state(config, {"messages": [
                HumanMessage(content="总结整批文献"),
                AIMessage(content="继续逐页读取", tool_calls=[
                    {"id": str(i), "name": "read_library_pdf", "args": {}} for i in range(4)
                ]),
                *(ToolMessage(tool_call_id=str(i), name="read_library_pdf", content="原始页内容" * 4000)
                  for i in range(4)),
                AIMessage(content="摘要\n" + "背景。" * 3000 + "\n在滑塌底板采样\n用 Bootstrap 估计区间"),
                HumanMessage(content="前一个问题"), AIMessage(content=""),
            ]})
        worker = window.RequestWorker({"id": "terms", "mode": "writing", "project_id": "alpha"},
                                      "Bootstrap 是啥", model, self.root, None,
                                      message_id=8, attachments=[], context_window=32000)
        worker.steer(9, "滑塌底板是哪个位置", [])
        self.assertEqual(worker._request(None), ("两处解释", ""))
        self.assertEqual(len(calls), 2)
        self.assertFalse(model.bound_tools)
        for messages in calls:
            self.assertEqual(len(messages), 2)
            for text in ("在滑塌底板采样", "用 Bootstrap 估计区间", "Bootstrap 是啥", "滑塌底板是哪个位置"):
                self.assertIn(text, messages[-1].text)
            self.assertNotIn("总结整批文献", messages[-1].text)
            self.assertNotIn("原始页内容", messages[-1].text)

        lookup = window.RequestWorker(worker.conversation, "查原文核对 Bootstrap 是什么，标注页码", model,
                                      self.root, None, message_id=10, attachments=[], context_window=500000)
        self.assertEqual(lookup._request(None), ("两处解释", ""))
        self.assertIn("read_library_pdf", model.bound_tools)
        self.assertIn("标注页码", calls[-1][-1].text)
        self.assertFalse(any(isinstance(m, ToolMessage) or getattr(m, "tool_calls", None) for m in calls[-1]))

    def test_empty_writing_answer_is_retryable_without_replaying_the_tool(self):
        from langchain_core.messages import AIMessage, ToolMessage
        from langchain_core.outputs import ChatGeneration, ChatResult

        calls = []

        class EmptyModel(OfflineModel):
            def _generate(self, messages, **kwargs):
                calls.append(messages)
                tools = [] if len(calls) > 1 else [{"name": "query_reading_notes", "args": {}, "id": "a"}]
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=tools))])

        worker = window.RequestWorker({"id": "empty", "mode": "writing", "project_id": "alpha"},
                                      "查询项目笔记", EmptyModel(), self.root, None, message_id=1, attachments=[])
        text, error = worker._request(None)
        self.assertFalse(text)
        self.assertIn("点击重试", error)
        self.assertEqual(len(calls), 3)
        self.assertIsInstance(calls[-1][-1], ToolMessage)
        self.assertEqual(calls[-1][-1].id, calls[-2][-1].id)

    def test_writing_repeated_lookup_leaves_room_for_final_answer(self):
        from langchain_core.messages import AIMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        from fireflyccw.runtime import open_agent

        class RepeatLookup(OfflineModel):
            def _generate(self, messages, **kwargs):
                if "本轮写作工具操作已结束" in messages[0].text:
                    reply = AIMessage(content="已根据现有材料整理")
                else:
                    reply = AIMessage(content="", tool_calls=[{
                        "name": "query_reading_notes", "args": {}, "id": str(len(messages)),
                    }])
                return ChatResult(generations=[ChatGeneration(message=reply)])

        with open_agent("writing", data_root=self.root, project="alpha", model=RepeatLookup(),
                        memory_enabled=False, take_steering=lambda: []) as (agent, config):
            result = agent.invoke({"messages": [{"role": "user", "content": "整理项目笔记"}]},
                                  {**config, "recursion_limit": 42})
        self.assertGreater(len(result["messages"]), 3)
        self.assertEqual(result["messages"][-1].content, "已根据现有材料整理")

    def test_agent_tools_share_records_across_projects_and_notify_only_on_writes(self):
        tools = {tool.name: tool for tool in library_tools(self.root, "alpha", on_change=self.events.append)}
        labels = {"search_literature_library": "检索文献库", "get_library_item": "查看文献详情",
                  "add_library_item": "保存文献到文献库", "read_library_pdf": "精读文献库 PDF"}
        self.assertEqual(set(tools), set(labels))
        self.assertFields(thinking._LABELS, **labels)
        added = tools["add_library_item"].invoke({
            "title": TITLE, "title_zh": TRANSLATION, "authors": ["Yi Li", "Mei Wang*"], "journal": "Nature",
            "notes": "实验笔记", "abstract": "Abstract",
        })
        self.assertTrue(added["ok"], added)
        item = added["item"]
        self.assertFields(item, project_id="alpha", first_author="Yi Li", corresponding_author="Mei Wang")
        other = {tool.name: tool for tool in library_tools(self.root, "beta", on_change=self.events.append)}
        summary, = other["search_literature_library"].invoke({
            "query": "冻土", "journal": "Nature", "quartile": "Q1", "limit": 1,
        })["items"]
        self.assertFields(summary, id=item["id"], title_zh=TRANSLATION, **BUILTIN_JOURNALS["Nature"])
        self.assertNotIn("notes", summary)
        self.assertEqual(other["get_library_item"].invoke({"item_id": item["id"]})["item"], item)
        self.assertFalse(other["get_library_item"].invoke({"item_id": "absent"})["ok"])
        self.assertFalse(tools["add_library_item"].invoke({"title": " "})["ok"])
        self.assertEqual(self.events, ["library"])

    def test_library_search_and_detail_include_doi_url_and_journal_metrics(self):
        with open_library_store(self.root) as store:
            item = store.add_item(TITLE, journal="Journal of Geophysical Research: Biogeosciences", doi=JGR_DOI)
        tools = {tool.name: tool for tool in library_tools(self.root)}
        summary, = tools["search_literature_library"].invoke({"query": "Permafrost"})["items"]
        detail = tools["get_library_item"].invoke({"item_id": item["id"]})
        for record in (summary, detail["item"]):
            self.assertFields(record, id=item["id"], doi_url=f"https://doi.org/{JGR_DOI}", **METRICS)
        for record in (summary, detail):
            self.assertEqual(record["journal_metrics"], f"IF 3.7 | SCI Q2 | {CAS}")

    def test_read_library_pdf_pagination_keyword_and_attachment_ownership(self):
        with open_library_store(self.root) as store:
            item, attachment = add_pdf(store)
            other, foreign = add_pdf(store, "Other", "other.pdf", ("Private control data from another study.",))
        read = next(t.invoke for t in library_tools(self.root) if t.name == "read_library_pdf")
        first = read({"item_id": item, "attachment_id": attachment["id"], "page_start": 1, "page_end": 1})
        self.assertFields(first, ok=True, filename="soil.pdf", total_pages=2, returned_pages=[1], next_page=2,
                          content="[第 1 页]\n" + PAGE_ONE)
        second = read({"item_id": item, "page_start": first["next_page"]})
        self.assertFields(second, ok=True, returned_pages=[2], next_page=None, content="[第 2 页]\n" + PAGE_TWO)
        match = read({"item_id": item, "keyword": "METHANE"})
        self.assertFields(match, ok=True, matched_pages=[2], returned_pages=[2], content=second["content"])
        for owner, aid in [(item, foreign["id"]), (other, attachment["id"]), (item, "missing")]:
            with self.subTest(owner=owner, aid=aid):
                rejected = read({"item_id": owner, "attachment_id": aid})
                self.assertFalse(rejected["ok"])
                self.assertIn("不属于该文献", rejected["error"])
                self.assertNotIn("content", rejected)


class LibraryWebUITests(QtLibraryTest):
    @classmethod
    def setUpClass(cls):
        # Match the project's offscreen export tests on headless Windows runners.
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" and "QTWEBENGINE_CHROMIUM_FLAGS" not in os.environ:
            cls.enterClassContext(patch.dict(os.environ, {"QTWEBENGINE_CHROMIUM_FLAGS": "--no-sandbox --disable-gpu"}))
        super().setUpClass()

    def test_external_assets_csp_and_text_only_rendering(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        page = Page(html)
        policies = [a["content"] for tag, a, _ in page.elements
                    if tag == "meta" and a.get("http-equiv", "").lower() == "content-security-policy"]
        self.assertEqual(policies, ["default-src 'self' qrc:; script-src 'self' qrc:; "
                                    "style-src 'self'; img-src 'self' data:; connect-src 'none'"])
        scripts = []
        for tag, attrs, _ in page.elements:
            self.assertNotEqual(tag, "style")
            self.assertNotIn("style", attrs)
            self.assertFalse(any(key.startswith("on") for key in attrs))
            if tag == "script":
                self.assertTrue(attrs.get("src"))
                self.assertFalse(attrs["src"].startswith(("http:", "https:", "//")))
                scripts.append(attrs["src"])
        self.assertLess(scripts.index("library.js"), scripts.index("app.js"))
        styles = [a.get("href") for t, a, _ in page.elements if t == "link" and a.get("rel") == "stylesheet"]
        self.assertLess(styles.index("style.css"), styles.index("library.css"))
        parents, = [p for tag, a, p in page.elements if a.get("id") == "writing-library-toggle"]
        self.assertTrue(any(tag == "aside" and "sidebar" in a.get("class", "").split() for tag, a in parents))
        self.assertEqual(parents[-1][1]["id"], "writing-sidebar-switch")
        self.assertNotIn("writing-rail", [a.get("id") for tag, a in parents])
        js = (WEB / "library.js").read_text(encoding="utf-8")
        css = "\n".join((WEB / name).read_text(encoding="utf-8") for name in ("library.css", "style.css"))
        self.assertIn("textContent", js)
        self.assertNotRegex(js, r"innerHTML|outerHTML|insertAdjacentHTML|\.on\w+\s*=|\.style\b|setAttribute\(['\"]style")
        self.assertNotRegex(js + css, r"\bstyle\s*=|\.style\.")
        self.assertNotRegex(js, r"""\b(?:eval|Function|XMLHttpRequest|WebSocket)\s*\(|setAttribute\(\s*['"]on""")
        self.assertNotRegex(css, r"@import|url\(\s*['\"]?(?:https?:|//)")
        self.assertNotRegex(html + js + css, r"\bfetch\s*\(")

    def start_window(self):
        with patch.object(window, "LocalPage", ConsolePage), patch.object(window, "entry_points", return_value=()):
            self.window = window.ConversationWindow(
                root=self.root / "data", model_factory=lambda mode: OfflineModel(),
                settings_path=self.root / ".env", settings_environ={},
            )
        self.addCleanup(self.close_window)
        self.page = self.window.view.page()
        self.window.resize(1540, 930)
        bridge = self.window.bridge
        workspace = self.root / "writing"
        workspace.mkdir(exist_ok=True)
        project = bridge.store.create_project(name="论文", mode="writing", workspace_path=workspace)
        bridge.active_projects["writing"] = project["id"]
        bridge.switchMode("writing")
        bridge.newConversation()
        self.window.show()
        self.wait_for_writing_ui()

    def wait_for_writing_ui(self):
        self.wait("window.fireflyUIState?.mode === 'writing' && !$('writing-library-toggle').hidden")
        self.wait("document.querySelector('aside.sidebar #writing-sidebar-switch #writing-library-toggle')"
                  "?.getClientRects().length > 0")
        self.js("""window.cspViolations = [];
            document.addEventListener('securitypolicyviolation',
                e => window.cspViolations.push(e.violatedDirective));""")

    def close_window(self):
        if self.window is None:
            return
        errors = self.page.console_errors
        violations = self.js("JSON.stringify(window.cspViolations || [])")
        self.window.shutdown()
        self.window.close()
        self.window.deleteLater()
        self.window = None
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(errors, [])
        self.assertEqual(violations, "[]")

    def js(self, code):
        values = []
        loop = QEventLoop()
        timeout = QTimer(loop)
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(5000)
        self.page.runJavaScript(code, lambda value: (values.append(value), loop.quit()))
        loop.exec()
        self.assertTrue(values, f"JavaScript timed out: {code}")
        return values[0]

    def wait(self, expression):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.js(f"Boolean({expression})"):
                return
            if self.page.console_errors:
                self.fail(str(self.page.console_errors))
            QTest.qWait(25)
        status = self.js("document.getElementById('library-pdf-status')?.textContent || "
                         "document.getElementById('writing-library-status')?.textContent")
        self.fail(f"Timed out waiting for {expression}; library status: {status}")

    def click(self, selector):
        node = f"document.querySelector({selector!r})"
        self.wait(f"{node}?.getClientRects().length && !{node}.disabled")
        self.js(f"{node}.click()")

    def values(self, selector, expression="n.textContent"):
        # PySide's runJavaScript callback only reliably transports scalar values.
        return json.loads(self.js(f"JSON.stringify(Array.from(document.querySelectorAll({selector!r}), "
                                  f"n => {expression}))"))

    def reader_point(self, selector, x=.5, y=.5):
        left, top, width, height = self.values(selector, """(() => {
            const r = n.getBoundingClientRect();
            return [r.left, r.top, r.width, r.height];
        })()""")[0]
        return QPoint(round(left + x * width), round(top + y * height))

    def render_metric_sample(self, source):
        self.js(f"""(() => {{
            const root = document.createElement('div');
            root.id = 'metric-sample';
            document.body.append(root);
            fireflyMarkdown.render(root, {json.dumps(source)});
        }})()""")

    def test_markdown_table_short_center_divider(self):
        self.start_window()
        self.render_metric_sample("| 序号 | 文献 |\n| :-: | :--- |\n| 1 | 作者 |")
        self.assertEqual(self.values("#metric-sample th.md-align-center"), ["序号"])
        self.assertEqual(self.values("#metric-sample tbody td"), ["1", "作者"])

    def test_markdown_metric_badges_and_code_exclusions(self):
        self.start_window()
        source = ("(IF: 3.7, SCI Q2)\n\n[IF 18.1 | SCI Q1 | 中科院 综合性期刊1区 Top]\n\n"
                  "if (x > 0)\n\n```\nIF 18.1 SCI Q1\n```")
        self.render_metric_sample(source)
        group = "#metric-sample .md-metric-group"
        badge = group + " > .md-metric-badge"
        self.assertEqual(self.values(group, "n.childElementCount"), [2, 3])
        self.assertEqual(self.values(badge + ".is-if"), ["IF 3.7", "IF 18.1"])
        self.assertEqual(self.values(badge + ".is-jcr"), ["SCI Q2", "SCI Q1"])
        self.assertEqual(self.values(badge + ".is-cas.is-top"), ["中科院 综合性期刊1区 Top"])
        self.assertEqual(self.values(group, "n.parentElement.textContent === n.textContent"), [True, True])
        colors = self.values(badge, "getComputedStyle(n).backgroundColor")
        self.assertEqual(len(set(colors)), 3)
        self.assertNotIn("rgba(0, 0, 0, 0)", colors)
        self.assertIn("if (x > 0)", self.values("#metric-sample p"))
        self.assertEqual(self.values("#metric-sample pre code", "n.textContent.trim()"), ["IF 18.1 SCI Q1"])
        self.assertEqual(len(self.values("#metric-sample .md-metric-badge")), 5)

    def test_markdown_xr_esci_group_and_code_exclusions(self):
        self.start_window()
        group = f"（ESCI Q1 | {XR}）"
        inline = f'label = "{group}"'
        self.render_metric_sample(f"{group}\n\n`{inline}`\n\n```\n{group}\n```")
        badge = "#metric-sample .md-metric-group > .md-metric-badge"
        self.assertEqual(self.values(badge + ".is-cas.is-xr.is-top"), [XR])
        self.assertEqual(self.values(badge + ".is-jcr"), ["ESCI Q1"])
        self.assertEqual(self.values("#metric-sample .md-metric-group", "n.parentElement.textContent"),
                         ["ESCI Q1" + XR])
        self.assertEqual(self.values("#metric-sample code.md-inline-code"), [inline])
        self.assertEqual(self.values("#metric-sample pre code", "n.textContent.trim()"), [group])
        self.assertEqual(self.values("#metric-sample code .md-metric-badge"), [])

    def test_library_metrics_dialog_refresh_switch_and_xr_pill(self):
        self.start_window()
        self.success(self.window.library.importJournalMetricsFiles(json.dumps(metrics_files(self.root))))
        with open_library_store(self.window.bridge.root) as store:
            store.add_item(TITLE, journal="Nat Commun", auto_enrich_metrics=False)
        self.click("#writing-library-toggle")
        self.wait("document.querySelector('#library-rows .lib-paper')")
        pills = "#library-rows .lib-journal .lib-pills"
        self.assertEqual(self.values(pills + " span"), [])
        self.click("#library-tools summary")
        self.click("#library-metrics-btn")
        self.wait("$('library-metrics-dialog').open && $('library-metrics-jcr').textContent === '2 种'")
        self.assertEqual(self.values("#library-metrics-summary dd")[:3], ["2 种", "1 种", "1 种"])
        self.assertIn("2026", self.js("$('library-metrics-jcr').title"))
        checked = '#library-metrics-dialog [data-metrics-scheme][aria-checked="true"]'
        self.assertEqual(self.values(checked, "n.dataset.metricsScheme"), ["cas_2025"])
        self.click("#library-metrics-refresh-btn")
        self.wait("$('library-metrics-status').textContent.includes('已更新 1 篇文献')")
        self.wait("document.querySelector('#library-rows .lib-pill-cas')")
        self.assertEqual(self.values(pills + " span"), ["IF 16.7", "SCI Q1", LOCAL_CAS])
        for scheme, pill, label in [("xr_2026", "xr", XR), ("cas_2025", "cas", LOCAL_CAS)]:
            self.click(f'[data-metrics-scheme="{scheme}"]')
            self.wait(f"document.querySelector('{pills} .lib-pill-{pill}')?.textContent === {label!r}")
            self.assertEqual(self.values(checked, "n.dataset.metricsScheme"), [scheme])
            self.assertEqual(self.values(pills + " span"), ["IF 16.7", "SCI Q1", label])
        self.click("#library-metrics-dialog [data-lib-close]")
        self.wait("!$('library-metrics-dialog').open")

    def start_link_window(self, *, qa=False):
        # Keep the OS opener unreachable even if the page stops delegating to the bridge.
        desktop = self.enterContext(patch.object(window.QDesktopServices, "openUrl", return_value=False))
        self.addCleanup(desktop.assert_not_called)
        if qa:
            self.start_reader_window()
        else:
            self.start_window()
        self.opened = []
        self.window.bridge.open_external_url = self.opened.append
        self.index_url = QUrl.fromLocalFile(str(WEB / "index.html"))
        self.assertEqual(self.page.url(), self.index_url)
        navigations = []
        self.page.urlChanged.connect(navigations.append)
        self.addCleanup(self.assertEqual, navigations, [])
        self.js("window.addEventListener('click', e => window.linkPrevented = e.defaultPrevented)")

    def click_external(self, selector, url, *, fallback=False):
        self.click(selector)
        deadline = time.monotonic() + 3
        while not self.opened and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertEqual(self.opened, [QUrl(url)], selector)
        self.opened.clear()
        self.assertIs(self.js("window.linkPrevented"), not fallback)
        self.assertEqual(self.page.url(), self.index_url)
        self.assertFalse(self.page._external_pages)

    def test_writing_settings_easyscholar_guide_toggle_test_and_save(self):
        self.start_link_window()
        self.click("#config")
        self.click('[data-settings-section="writing"]')
        self.wait("!$('writing-settings').hidden")
        self.assertNotIn("writing-guide", self.js("$('writing-settings').outerHTML"))
        self.click("#writing-settings #literature-easyscholar-card > summary")
        self.wait("$('literature-easyscholar-card').open")
        self.click("#easyscholar-guide > summary")
        self.wait("$('easyscholar-guide').open")
        self.assertIn("EASYSCHOLAR_SECRET_KEY", self.js("$('easyscholar-guide').textContent"))
        self.click_external("#easyscholar-guide a", "https://www.easyscholar.cc/")
        self.assertEqual(self.js("$('literature-easyscholar-key').type"), "password")
        self.js(f"""$('literature-easyscholar-key').value = {ES_KEY!r};
            $('literature-easyscholar-key').dispatchEvent(new Event('input', {{bubbles: true}}));""")
        for kind, pressed in [("text", "true"), ("password", "false")]:
            self.click("#literature-easyscholar-toggle")
            self.assertEqual(self.js("$('literature-easyscholar-key').type"), kind)
            self.assertEqual(self.js("$('literature-easyscholar-toggle').ariaPressed"), pressed)
        self.assertTrue(self.js("$('literature-easyscholar-auto').checked"))
        self.click("#literature-easyscholar-auto")
        self.assertFalse(self.js("$('literature-easyscholar-auto').checked"))
        with patch.object(journal_metrics, "urlopen", return_value=easyscholar_response()) as opener:
            self.click("#test-easyscholar")
            self.wait("$('literature-status').textContent.includes('Nature -> IF 16.7 | SCI Q1') && "
                      "!$('test-easyscholar').disabled")
            opener.assert_called_once()
        path = self.window.settings.literature_settings.path
        self.assertFalse(path.exists())
        self.click("#save-literature")
        self.wait("$('literature-easyscholar-badge').textContent === '已保存'")
        self.assertEqual(self.js("$('literature-easyscholar-key').value"), "")
        self.assertFields(LiteratureSettings(path, {}).effective_config()["easyscholar"],
                          secret_key=ES_KEY, auto_lookup=False)

    def test_reply_link_context_menu_uses_system_browser(self):
        self.start_link_window()
        bridge = self.window.bridge
        doi = "10.1016/j.geoderma.2023.116443"
        url = "https://example.org/paper?id=1#results"
        bridge.store.append(bridge.active["writing"], "assistant", f"DOI: {doi}\n\n[查看论文]({url})")
        bridge.publish()
        for href in (f"https://doi.org/{doi}", url):
            selector = f'#messages .message.assistant a[href="{href}"]'
            self.wait(f"document.querySelector('{selector}')?.getClientRects().length")
            with patch.object(window.QDesktopServices, "openUrl", return_value=True) as desktop:
                QTest.mouseClick(self.window.view.focusProxy(), Qt.MouseButton.RightButton,
                                 pos=self.reader_point(selector))
                self.wait("document.querySelector('.firefly-context-menu-item')")
                self.assertEqual(self.values(".firefly-context-menu-item"), ["在外部浏览器打开"])
                desktop.assert_not_called()
                self.click(".firefly-context-menu-item")
                self.wait("document.querySelector('.firefly-context-menu').hidden")
                desktop.assert_called_once_with(QUrl(href))
                self.assertEqual(self.opened, [])

    def test_three_mode_message_links_browser_failure_and_qt_fallback(self):
        self.start_link_window()
        bridge = self.window.bridge
        message = "#messages .message.assistant"
        nature, jgr = f"https://doi.org/{NATURE_DOI}", f"https://doi.org/{JGR_DOI}"
        for mode in ("chat", "writing", "code"):
            with self.subTest(mode=mode):
                bridge.switchMode(mode)
                bridge.newConversation()
                url = f"https://example.org/{mode}"
                content = f"[{NATURE_DOI}]({url}) {WEB_SOURCE['url']} DOI: {NATURE_DOI} `{JGR_DOI}`"
                bridge.store.append(bridge.active[mode], "assistant", content)
                bridge.publish()
                self.wait(f"document.body.dataset.appMode === '{mode}' && "
                          f"""document.querySelector('{message} a[href="{url}"]')""")
                links = [url, WEB_SOURCE["url"], nature, jgr]
                self.assertEqual(self.values(message + " a.md-link", "n.href"), links)
                self.assertEqual(self.values(message + " a.md-doi-link", "n.href"), [nature, jgr])
                self.assertEqual(self.values(message + " a a"), [])
                for href in links:
                    self.click_external(f'{message} a[href="{href}"]', href)

        link = f'{message} a.md-doi-link[target="_blank"][href="{nature}"]'
        with patch.object(bridge, "open_external_url", return_value=False) as failed:
            self.click(link)
            self.wait("$('notice').textContent.includes('未能打开浏览器') && $('notice').getClientRects().length")
            failed.assert_called_once_with(QUrl(nature))
        self.assertTrue(self.js("delete bridge.openExternalUrl && typeof bridge.openExternalUrl === 'undefined'"))
        self.click_external(link, nature, fallback=True)

    def test_library_detail_and_qa_doi_and_source_links(self):
        self.start_link_window(qa=True)
        bridge = self.window.bridge
        article = "https://example.org/article"
        with open_library_store(bridge.root) as store:
            store.add_item(TITLE, journal="Nature Communications", doi=NATURE_DOI, url=article, abstract=SAMPLE)
        self.enterContext(patch.object(bridge.search_settings, "effective_config", return_value={"enabled": True}))
        self.search.return_value = {"ok": True, "results": [WEB_SOURCE]}
        self.model.invoke.return_value = f"参考 `{JGR_DOI}`"
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-paper")
        self.click_external("#library-info a.md-doi-link", f"https://doi.org/{NATURE_DOI}")
        self.click_external("#library-info a.lib-source-link:not(.md-doi-link)", article)
        self.click("#library-qa-tab")
        self.wait("!$('library-qa-pane').hidden && !$('library-qa-submit').disabled")
        self.js(f"$('library-qa-question').value = '请解释 DOI: {NATURE_DOI}'")
        self.click("#library-qa-submit")
        qa = "#library-qa-messages"
        self.wait(f"document.querySelector('{qa} .lib-web-sources')")
        self.click_external(qa + " .lib-question a.md-doi-link", f"https://doi.org/{NATURE_DOI}")
        self.click_external(qa + " .lib-answer a.md-doi-link", f"https://doi.org/{JGR_DOI}")
        self.click(qa + " .lib-web-sources > summary")
        self.click(qa + " .lib-web-sources details > summary")
        self.click_external(qa + " .lib-source-url a.lib-source-link", WEB_SOURCE["url"])

    def test_scientific_dom_multiselect_and_save_custom_translation_model(self):
        self.start_window()
        bridge = self.window.bridge
        with open_library_store(bridge.root) as store:
            store.add_item("CO<sub>2</sub> flux")
            store.add_item("NH<sub>4</sub><sup>+</sup> uptake")
        self.enterContext(patch.dict(bridge.api_profiles.data, model_profiles().data))
        self.click("#writing-library-toggle")
        self.wait("$('library-rows').children.length === 2")
        self.assertCountEqual(self.values("#library-rows .lib-paper sub"), ["2", "4"])
        self.assertEqual(self.values("#library-rows .lib-paper sup"), ["+"])
        self.assertCountEqual(self.values("#library-rows .lib-paper"), ["CO2 flux", "NH4+ uptake"])
        for index in (1, 2):
            self.click(f"#library-rows tr:nth-child({index}) .lib-select-check")
        self.wait("!$('library-selection-bar').hidden && $('library-selection-count').textContent === '已选 2 篇'")
        self.assertTrue(self.js("$('library-select-all').checked"))
        self.click("#library-tools summary")
        self.click("#library-ai-model-btn")
        self.wait("$('library-ai-dialog').open && $('library-batch-settings').hidden")
        self.assertTrue(self.js("$('library-ai-form').elements.prefer_fast_model.checked && "
                                "!$('library-ai-form').elements.prefer_fast_model.disabled"))
        self.js("""(() => {
            const fields = $('library-ai-form').elements;
            fields.mode.value = 'custom';
            fields.mode.dispatchEvent(new Event('change', {bubbles:true}));
            fields.model.selectedIndex = 1;
        })()""")
        self.wait("!$('library-model-choice').hidden && $('library-ai-form').elements.prefer_fast_model.disabled")
        self.click('#library-ai-form [name="zotero"]')
        self.click('#library-ai-form [type="submit"]')
        self.wait("!$('library-ai-dialog').open && $('library-ai-model-btn').textContent.includes('translator')")
        with open_library_store(bridge.root) as reopened:
            self.assertEqual(reopened.get_ai_settings(), dict(CUSTOM, prefer_fast_model=True))
        self.assertEqual(self.values("#library-pdf-model-btn span"), ["translator"])
        self.click("#library-selection-clear")
        self.wait("$('library-selection-bar').hidden")

    def start_reader_window(self):
        self.start_window()
        bridge = self.window.bridge
        profiles = model_profiles(fast=True)
        self.enterContext(patch.dict(bridge.api_profiles.data, profiles.data))
        self.enterContext(patch.dict(bridge.api_profiles.data["selections"], writing=profiles._model_selection("writing")))
        self.model = Mock(model_name="writer")
        self.enterContext(patch.object(bridge, "model_factory", return_value=self.model))

    def prepare_reader(self, *, extra_paragraphs=0, figure=False):
        self.start_reader_window()
        with open_library_store(self.window.bridge.root) as store:
            self.attachment = add_layout_pdf(store, extra_paragraphs=extra_paragraphs, figure=figure)
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-title .lib-arrow")

    def assert_vector_page(self, number=1, panes=1):
        selector = f'.lib-pdf-slot[data-page="{number}"] > .lib-pdf-stage > canvas.lib-pdf-canvas'
        # Resizing retains the previous buffer until the new render is complete.
        self.wait(f"document.querySelectorAll({selector!r}).length === {panes} && "
                  f"[...document.querySelectorAll({selector!r})].every(n => " + """{
            const box = n.getBoundingClientRect();
            const scale = Math.min(Math.max(Math.min(devicePixelRatio, 2), box.width < 900 ? 1.5 : 1.25),
                                   2.0, 2400 / Math.max(box.width, box.height));
            return box.width > 0 && Math.abs(n.width - box.width * scale) <= 1 &&
                Math.abs(n.height - box.height * scale) <= 1 && Math.abs(box.width / box.height - 612 / 792) < .001;
        })""")
        # Both fixture pages have black Helvetica text at y=90 pt on white paper.
        self.assertEqual(self.values(selector, """(() => {
            const unit = n.width / 612;
            const pixels = n.getContext('2d').getImageData(35*unit, 78*unit, 245*unit, 18*unit).data;
            let ink = 0, white = 0;
            for (let i = 0; i < pixels.length; i += 4) {
                if (pixels[i+3] !== 255) continue;
                if (pixels[i] < 128) ++ink;
                if (pixels[i] === 255) ++white;
            }
            return ink > 30 && white > ink;
        })()"""), [True] * panes)
        self.assertEqual(self.values(".lib-pdf-page-img, .lib-pdf-line"), [])

    def open_reader(self, *, extra_paragraphs=0, figure=False):
        self.prepare_reader(extra_paragraphs=extra_paragraphs, figure=figure)
        self.click("#library-rows .lib-attachment .lib-read")
        self.wait("document.querySelector('#writing-library-panel #library-reader-view')?.clientWidth > 0 && "
                  "$('library-list-view').hidden && $('library-pdf-count').textContent === '2' && "
                  "!$('library-pdf-translate').disabled && $('library-pdf-model-btn').clientWidth > 0 && "
                  "$('library-pdf-model-btn').textContent.includes('offline-flash')")
        self.assert_vector_page()
        self.assertTrue(self.js("""(() => {
            const layer = document.querySelector('.lib-pdf-slot[data-page="1"] .textLayer.lib-pdf-text');
            return window.FireflyPdfJs.version === '4.10.38' && layer?.parentElement.textTask instanceof FireflyPdfJs.TextLayer &&
                layer.lastElementChild.matches('.endOfContent') && getComputedStyle(layer).userSelect === 'text' &&
                layer.querySelector('span').getBoundingClientRect().width > 0;
        })()"""))
        self.assertEqual(self.values('[data-pdf-mode][aria-pressed="true"]'), ["原文"])
        self.assertEqual(self.values(".lib-pdf-pane > .lib-pdf-slot[data-page]", "n.dataset.page"), ["1", "2"])
        self.assertIn(SAMPLE, self.values('.lib-pdf-slot[data-page="1"] .textLayer.lib-pdf-text span'))
        self.assertEqual(self.values(".lib-pdf-trans-block"), [])

    def select_pdf_text(self, text, *, fallback=False):
        selector = ".lib-pdf-line" if fallback else ".textLayer.lib-pdf-text span"
        self.assertTrue(self.js(f"""(() => {{
            const term = {text!r};
            const slot = document.querySelector(`.lib-pdf-slot[data-page="${{$('library-pdf-page').value}}"]`);
            const line = [...slot.querySelectorAll({selector!r})].find(n => n.textContent.includes(term));
            if (!line) return false;
            const node = line.firstChild, start = node.data.indexOf(term);
            window.getSelection().setBaseAndExtent(node, start, node, start + term.length);
            line.dispatchEvent(new KeyboardEvent('keyup', {{key: 'Shift', bubbles: true}}));
            return window.getSelection().toString() === term;
        }})()"""), text)
        self.wait("!$('library-selection-popover').hidden && "
                  "$('library-selection-popover').querySelectorAll('.lib-swatch').length === 5")
        self.assertEqual(self.js("window.getSelection().toString()"), text)

    def assert_reader_tab(self, filename, page, mode, text):
        layer = f'.lib-pdf-slot[data-page="{page}"] .textLayer'
        self.wait(f"""!$('library-reader-view').hidden && $('library-list-view').hidden &&
            $('library-pdf-filename').textContent === {filename!r} &&
            $('library-pdf-page').value === '{page}' &&
            document.querySelector('[data-pdf-mode="{mode}"][aria-pressed="true"]') &&
            document.querySelector({layer!r})?.textContent.includes({text!r})""")
        active = '#library-pdf-tabs .lib-tab-select[aria-current="true"]'
        self.assertEqual(self.values(active, "n.title"), [filename])

    @pytest.mark.usefixtures("library_tmp_path")
    def test_combined_filters_columns_and_paging(self):
        self.start_window()
        with open_library_store(self.window.bridge.root) as store:
            for i in range(201):
                store.add_item(f"Paper {i}", year=1800 + i, auto_enrich_metrics=False)
        self.click("#writing-library-toggle")
        self.click("#library-select-all")
        self.click("#library-enrich-matches")
        self.wait("$('library-metadata-dialog').open && $('library-metadata-title').textContent.includes('201')")
        self.click("#library-metadata-close")
        self.click("#library-selection-clear")
        self.click("#library-more")
        self.wait("document.querySelectorAll('#library-rows .lib-item').length === 201")
        self.click("#library-filter-toggle")
        self.js("""$('library-filters').elements.year_from.value = '1999';
                   $('library-filters').elements.sort.value = 'year_asc'""")
        self.click('#library-filters [type="submit"]')
        self.wait("document.querySelectorAll('#library-rows .lib-item').length === 2")
        self.assertEqual(self.values("#library-rows .lib-paper"), ["Paper 199", "Paper 200"])
        self.click("#library-columns-toggle")
        self.click('#library-columns [value="year"]')
        self.click('.lib-table [data-sort="year"]')
        self.wait("document.querySelector('#library-rows .lib-paper').textContent === 'Paper 200'")
        self.click('#library-columns [value="year"]')
        self.click("#library-filters-reset")
        self.wait("document.querySelectorAll('#library-rows .lib-item').length === 200")

    def test_research_library_to_writing(self):
        from fireflyccw.writing import research, research_monitor

        self.start_reader_window()
        root, project = self.window.bridge.root, self.window.bridge.active_project
        with open_library_store(root) as store:
            add_pdf(store, pages=(PAGE_ONE, PAGE_TWO, PAGE_ONE))

        def submit():
            self.click("#research-submit")
            self.wait("!$('research-submit').disabled")
            self.assertFalse(self.js("$('research-result').hidden"), self.js("$('research-status').textContent"))

        self.model.invoke.return_value = json.dumps({
            "story": {"observation": "先说明采样设计", "advice": "明确空间重复", "page": 1, "quote": PAGE_ONE}})
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-paper")
        self.click("#library-tools summary")
        self.click("#library-research")
        submit()
        self.click("#research-actions .lib-primary")
        self.wait("$('research-actions').textContent.includes('取消默认范文')")
        tool = research.research_tool(root, project)
        self.assertIn(PAGE_ONE, tool.invoke({"default_exemplar": True})["markdown"])
        self.assertEqual(research.research_tool(root, "other").invoke({"default_exemplar": True}), {"exemplar": None})

        self.click("[data-research=audit]")
        self.js("$('research-text').value='Methane decreased.'")
        self.model.invoke.return_value = json.dumps({"claims": [
            {"claim": "Methane decreased.", "verdict": "支持", "risk": "低",
             "evidence": [{"source": 1, "page": 2, "quote": PAGE_TWO}]}]})
        submit()
        self.assertIn(PAGE_TWO, self.js("$('research-report').textContent"))
        self.click("#research-papers button")
        self.wait("!$('library-reader-view').hidden && $('library-pdf-page').value === '2'")
        self.click("#writing-projects-tab")
        self.click("#writing-research")
        self.click("[data-research=review]")
        draft = Path(root) / "draft.txt"
        draft.write_text("冻土区甲烷排放变化。", encoding="utf-8")
        self.window.library.file_picker = lambda *args: str(draft)
        self.click("#research-import")
        self.wait("$('research-text').value.includes('甲烷')")
        self.model.invoke.return_value = "## 统计评审\n\n检查重复观测。"
        submit()
        self.assertIn("检查重复观测", self.js("$('research-report').textContent"))
        self.click("[data-research=idea]")
        self.js("$('research-text').value='比较滑塌不同阶段'")
        self.model.invoke.side_effect = ["比较碳库", "需排除侵蚀搬运"]
        submit()
        self.assertIn("需排除侵蚀搬运", self.js("$('research-report').textContent"))

        self.click("[data-research=monitor]")
        self.click("#research-topics button")
        with patch.object(research_monitor, "execute_literature_search", return_value={
                "ok": True, "source": "openalex", "results": [
                    {"title": "Thaw slumps", "doi": "10.1234/slump", "year": 2026}]}):
            submit()
        self.click("#research-actions .lib-primary")
        self.wait("$('research-actions').textContent.includes('停止每日更新')")
        self.assertIn("热融滑塌", tool.invoke({})["watches"])
        self.click("#research-actions .lib-primary")
        self.wait("$('research-actions').textContent.includes('每天自动更新')")
        self.assertFalse(tool.invoke({})["watches"])
        self.click("#research-papers button")
        self.wait("$('research-status').textContent.includes('已加入文库')")
        self.click("#research-close")
        self.click("#writing-research")
        self.wait("$('research-history').childElementCount === 5")
        self.click("#research-history button")
        self.wait("$('research-actions').textContent.includes('取消默认范文')")
        self.click("#research-actions button:nth-child(2)")
        self.wait("$('input').value.includes('get_research_report')")
        self.assertEqual(len(tool.invoke({})["reports"]), 5)

    def test_card_preview_evidence_save_and_export(self):
        self.start_reader_window()
        with open_library_store(self.window.bridge.root) as store:
            item_id, att = add_pdf(store)
        self.model.invoke.return_value = json.dumps({
            "results": {"text": "排放量下降 23%", "evidence": [
                {"page": 2, "quote": PAGE_TWO}, {"page": 1, "quote": PAGE_TWO},
                {"page": 9, "quote": "unsupported text"},
            ]},
            "personal": {"text": "do not use"},
        })
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-paper")
        self.click("#library-card-tab")
        self.wait("document.querySelectorAll('#library-card-pane textarea').length === 8")
        self.js("""const personalNote = $('library-card-pane').querySelector('textarea:last-of-type');
                   const note = $('library-card-pane').querySelector('[aria-label="我的思考"]');
                   note.value = '继续跟进'; note.dispatchEvent(new Event('input'))""")
        self.click('#library-card-pane button[title="AI 生成草稿"]')
        self.click('#library-card-pane button[title="填入空白栏"]')
        self.assertEqual(len(self.values("#library-card-pane summary")), 1)
        self.click("#library-card-pane .lib-primary")
        self.wait("document.querySelector('#library-card-pane .lib-card-actions span').textContent === '已保存'")
        bridge = self.window.library
        saved = self.success(bridge.getReadingCard(item_id))["card"]
        self.assertEqual(saved["sections"]["personal"]["text"], "继续跟进")
        with open_library_store(self.window.bridge.root) as store:
            self.assertEqual([r["id"] for r in store.search_items("继续跟进")], [item_id])
        detail = next(tool for tool in library_tools(self.window.bridge.root) if tool.name == "get_library_item")
        self.assertEqual(detail.invoke({"item_id": item_id})["item"]["reading_card"]["我的思考"]["text"], "继续跟进")
        evidence, = saved["sections"]["results"]["evidence"]
        self.assertFields(evidence, page=2, quote=PAGE_TWO, attachment_id=att["id"])
        self.assertFalse(json.loads(bridge.saveReadingCard(item_id, '{"revision":0,"sections":{}}'))["ok"])
        for fmt in ("md", "docx"):
            path = self.root / f"card.{fmt}"
            bridge.card_file_picker = lambda *args: str(path)
            self.success(bridge.exportReadingCard(item_id, fmt))
            text = path.read_text(encoding="utf8") if fmt == "md" else " ".join(p.text for p in Document(path).paragraphs)
            self.assertIn(PAGE_TWO, text)
            self.assertIn("继续跟进", text)
        self.click("#library-card-pane summary")
        self.click('#library-card-pane button[title="定位原文"]')
        self.wait("!$('library-reader-view').hidden && Number($('library-pdf-page').value) === 2")
        self.click("#library-pdf-back")
        self.wait("!$('library-card-pane').hidden")

    def test_read_controls_sync_rows_details_batch_reader_and_sidebar(self):
        self.start_reader_window()
        with open_library_store(self.window.bridge.root) as store:
            item, _ = add_pdf(store, title="Soil study")
            other = store.add_item("Control")["id"]
        row = f'#library-rows tr[data-id="{item}"]'
        unread = '#library-views [title="未读文献"]'
        read = '#library-views [title="已读文献"]'

        def check_read(is_read, other_read=False, *, in_reader=False):
            count = int(is_read) + int(other_read)
            self.wait(f"""document.querySelector('{unread} .lib-count')?.textContent === '{2-count}' &&
                          document.querySelector('{read} .lib-count')?.textContent === '{count}'""")
            for key, expected in ((item, is_read), (other, other_read)):
                toggle = f'#library-rows [data-read-toggle="{key}"]'
                self.assertEqual(self.values(toggle, "n.ariaPressed"), [str(expected).lower()])
            self.assertEqual(self.js("$('library-read-toggle').ariaPressed"), str(is_read).lower())
            if in_reader:
                self.assertEqual(self.js("$('library-pdf-read-toggle').ariaPressed"), str(is_read).lower())

        self.click("#writing-library-toggle")
        self.click(f'#library-rows tr[data-id="{other}"]')
        self.click(row)
        self.wait(f"document.querySelector('{row}.is-selected') && "
                  "document.querySelector('#library-info strong')?.textContent === 'Soil study'")
        check_read(False)
        self.click(row + " .lib-read-toggle")
        check_read(True)
        self.click("#library-read-toggle")
        check_read(False)
        self.click("#library-select-all")
        self.click("#library-selection-read")
        check_read(True, True)
        self.click("#library-selection-unread")
        check_read(False)
        self.click("#library-selection-clear")
        self.click(row + " .lib-arrow")
        self.click("#library-rows .lib-attachment .lib-read")
        self.wait("!$('library-reader-view').hidden && !$('library-pdf-translate').disabled")
        check_read(False, in_reader=True)
        self.click("#library-pdf-read-toggle")
        check_read(True, in_reader=True)
        self.click("#library-pdf-back")
        self.click(read)
        self.wait(f"document.querySelector('{read}').ariaCurrent === 'true'")
        self.assertEqual(self.values("#library-rows .lib-paper"), ["Soil study"])
        self.click(unread)
        self.wait(f"document.querySelector('{unread}').ariaCurrent === 'true'")
        self.assertEqual(self.values("#library-rows .lib-paper"), ["Control"])

    @pytest.mark.usefixtures("library_tmp_path")
    def test_selection_translation_clears_pending_card_and_popover(self):
        self.open_reader()
        release = threading.Event()
        self.addCleanup(release.set)

        def stream(messages):
            yield "土壤"
            if release.wait(15):
                yield "样品"

        self.model.stream.side_effect = stream
        self.select_pdf_text("soil samples")
        button = '#library-selection-popover [title="上下文翻译"]'
        self.click(button)
        card = "#library-pdf-results article"
        popup = "#library-selection-popover"
        self.wait(f"""document.querySelector('{card} .lib-answer p')?.textContent === '土壤' &&
                      document.querySelector('{popup} .lib-answer .lib-md p')?.textContent === '土壤'""")
        release.set()
        self.wait(f"""!document.querySelector('{button}').disabled && !$('library-selection-popover').hidden &&
                      !$('library-pdf-side').hidden""")
        for selector in (card, popup):
            text, = self.values(selector)
            self.assertIn("已结合上下文翻译", text)
            self.assertIn("土壤样品", text)
            self.assertNotIn("正在分析", text)

    @pytest.mark.usefixtures("library_tmp_path")
    def test_docx_reader_renders_images_tables_modes_and_lightbox(self):
        self.start_reader_window()
        self.model.invoke.side_effect = word_reply
        with open_library_store(self.window.bridge.root) as store:
            add_docx(store, self.root)
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-title .lib-arrow")
        self.click("#library-rows .lib-attachment .lib-read")

        def check_mode(mode, paragraphs, tables):
            self.wait(f"""document.querySelector('[data-pdf-mode="{mode}"][aria-pressed="true"]') &&
                document.querySelectorAll('.lib-word-img').length === 2 &&
                [...document.querySelectorAll('.lib-word-img')].every(img =>
                    img.complete && img.naturalWidth > 0 && img.clientWidth > 0)""")
            self.assertEqual(self.values(".lib-word-img", "n.naturalWidth"), [96, 128])
            self.assertEqual(self.values("p.lib-word-text"), paragraphs)
            rows = "Array.from(n.rows, r => Array.from(r.cells, c => c.textContent))"
            self.assertEqual(self.values(".lib-word-table", rows), tables)

        check_mode("original", [WORD_TEXT], [WORD_ROWS])
        self.assertEqual(self.values("h1.lib-word-text"), ["Methods"])
        self.click("#library-pdf-translate")
        self.wait("$('library-pdf-pages').textContent === '已译 1/1' && !$('library-pdf-translate').disabled")
        check_mode("bilingual", [WORD_TEXT, WORD_ZH], [WORD_ROWS, WORD_ROWS_ZH])
        self.click('[data-pdf-mode="translated"]')
        check_mode("translated", [WORD_ZH], [WORD_ROWS_ZH])
        self.assertEqual(self.values("h1.lib-word-text"), ["方法"])
        self.click('[data-pdf-mode="original"]')
        check_mode("original", [WORD_TEXT], [WORD_ROWS])
        self.click('[data-pdf-mode="bilingual"]')
        check_mode("bilingual", [WORD_TEXT, WORD_ZH], [WORD_ROWS, WORD_ROWS_ZH])
        self.click(".lib-word-figure:last-of-type .lib-word-img")
        self.wait("""$('library-figure-dialog').open && !$('library-figure-img').hidden &&
                     $('library-figure-img').complete && $('library-figure-img').naturalWidth === 128""")
        self.click("#library-figure-close")
        self.wait("!$('library-figure-dialog').open")

    def test_reader_tabs_lazy_restore_across_window_restarts(self):
        self.start_reader_window()
        self.model.invoke.side_effect = layout_reply
        with open_library_store(self.window.bridge.root) as store:
            main = add_layout_pdf(store)
            other, control = add_pdf(store, "Control study", "control.pdf", (CONTROL,))

        self.click("#writing-library-toggle")
        self.click(f'#library-rows [data-id="{main["item_id"]}"] .lib-arrow')
        self.click('#library-rows .lib-file-name[aria-label="打开 soil.pdf"]')
        self.assert_reader_tab("soil.pdf", 1, "original", SAMPLE)
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelector('.lib-pdf-trans-block') && !$('library-pdf-translate').disabled")
        self.click("#library-pdf-zoom")
        self.js("""document.querySelector('.lib-pdf-pane').scrollTop =
            document.querySelector('.lib-pdf-slot[data-page="2"]').offsetTop + 75""")
        self.assert_reader_tab("soil.pdf", 2, "bilingual", PAGE_TWO)
        self.click("#library-pdf-back")
        # A stale per-file bookmark must not supply the restored page, mode or scroll offset.
        self.js(f"""localStorage.setItem('fireflyccw.pdfPosition.{main["id"]}', '{{"number":1,"mode":"original"}}')""")
        self.click(f'#library-rows [data-id="{other}"] .lib-arrow')
        self.click('#library-rows .lib-file-name[aria-label="打开 control.pdf"]')
        self.assert_reader_tab("control.pdf", 1, "original", CONTROL)
        self.click("#library-pdf-zoom")
        self.click("#library-pdf-plus")
        self.js("document.querySelector('.lib-pdf-pane').scrollTop = 64")
        QTest.qWait(550)  # Allow the same-page scroll debounce to commit without a tab switch.

        self.close_window()
        self.start_window()
        with patch.object(self.window.library, "getPdfBinary", wraps=self.window.library.getPdfBinary) as binary:
            self.assertTrue(self.js("$('writing-library-panel').hidden && !$('library-pdf-tabs').childElementCount"))
            self.click("#writing-library-toggle")
            self.assert_reader_tab("control.pdf", 1, "original", CONTROL)
            self.assertEqual(self.js("$('library-pdf-zoom').textContent"), "115%")
            self.assertEqual(self.values(".lib-pdf-pane", "n.scrollTop"), [64])
            self.assertEqual(self.values("#library-pdf-tabs .lib-tab-select", "n.title"), ["soil.pdf", "control.pdf"])
            binary.assert_called_once_with(control["id"])
            self.click('#library-pdf-tabs [title="soil.pdf"]')
            self.assert_reader_tab("soil.pdf", 2, "bilingual", PAGE_TWO)
            self.assertEqual([args[0] for args, _ in binary.call_args_list], [control["id"], main["id"]])
            self.assertEqual(self.js("$('library-pdf-zoom').textContent"), "100%")
            self.assertEqual(self.values(".lib-pdf-pane", """n.scrollTop -
                n.querySelector('.lib-pdf-slot[data-page="2"]').offsetTop"""), [75, 75])
        self.click("#library-pdf-back")

        self.close_window()
        self.start_window()
        with patch.object(self.window.library, "getPdfBinary", wraps=self.window.library.getPdfBinary) as binary:
            self.click("#writing-library-toggle")
            self.wait("""$('library-reader-view').hidden && !$('library-list-view').hidden &&
                !$('library-resume-reader-btn').hidden && $('library-resume-reader-btn').textContent === '返回阅读 (2)'""")
            binary.assert_not_called()
            self.click("#library-resume-reader-btn")
            self.assert_reader_tab("soil.pdf", 2, "bilingual", PAGE_TWO)
            binary.assert_called_once_with(main["id"])

    def test_reader_tabs_sibling_switch_and_resume_restore_page_and_mode(self):
        self.start_reader_window()
        self.model.invoke.side_effect = layout_reply
        with open_library_store(self.window.bridge.root) as store:
            main = add_layout_pdf(store)
            path = store.library_dir / "supplement.pdf"
            path.write_bytes(make_pdf("Supplementary measurements."))
            store.add_attachment(main["item_id"], str(path), copy_file=False)
            other, _ = add_pdf(store, "Control study", "control.pdf", (CONTROL,))

        self.click("#writing-library-toggle")
        self.click(f'#library-rows [data-id="{main["item_id"]}"] .lib-arrow')
        self.click('#library-rows .lib-file-name[aria-label="打开 soil.pdf"]')
        self.assert_reader_tab("soil.pdf", 1, "original", SAMPLE)
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelector('.lib-pdf-trans-block') && !$('library-pdf-translate').disabled")
        self.js("""document.querySelector('.lib-pdf-pane').scrollTop =
            document.querySelector('.lib-pdf-slot[data-page="2"]').offsetTop""")
        self.assert_reader_tab("soil.pdf", 2, "bilingual", PAGE_TWO)
        self.click("#library-pdf-attachments-btn")
        self.assertEqual(self.values('#library-pdf-attachments-menu [aria-current="true"]', "n.title"), ["soil.pdf"])
        self.click('#library-pdf-attachments-menu [title="supplement.pdf"]')
        self.assert_reader_tab("supplement.pdf", 1, "original", "Supplementary measurements.")
        self.click("#library-pdf-back")
        self.click(f'#library-rows [data-id="{other}"] .lib-arrow')
        self.click('#library-rows .lib-file-name[aria-label="打开 control.pdf"]')
        self.assert_reader_tab("control.pdf", 1, "original", CONTROL)
        self.assertCountEqual(self.values("#library-pdf-tabs .lib-tab-select", "n.title"),
                              ["soil.pdf", "supplement.pdf", "control.pdf"])
        self.click('#library-pdf-tabs [title="soil.pdf"]')
        self.assert_reader_tab("soil.pdf", 2, "bilingual", PAGE_TWO)
        self.assert_vector_page(2, panes=2)
        self.click("#library-pdf-back")
        self.wait("$('library-reader-view').hidden && !$('library-list-view').hidden")
        self.click("#library-resume-reader-btn")
        self.assert_reader_tab("soil.pdf", 2, "bilingual", PAGE_TWO)
        self.click('#library-pdf-tabs [title="supplement.pdf"]')
        self.assert_reader_tab("supplement.pdf", 1, "original", "Supplementary measurements.")

    def test_inspector_and_reader_resizers_clamp_persist_reset_and_refit_canvas(self):
        self.prepare_reader()
        inspector, assistant = "library-inspector", "library-pdf-side"
        keys = {inspector: "fireflyccw.libraryInspectorWidth", assistant: "fireflyccw.pdfSideWidth"}
        for key in keys.values():
            previous = self.js(f"JSON.stringify(localStorage.getItem('{key}'))")
            self.addCleanup(self.js, f"localStorage.removeItem('{key}')" if previous == "null" else
                            f"localStorage.setItem('{key}', {previous})")

        def reset(side):
            self.js(f"$('{side}-resizer').dispatchEvent(new MouseEvent('dblclick', {{bubbles: true}}))")
            self.assertTrue(self.js(f"localStorage.getItem('{keys[side]}') === null"))
            return self.js(f"$('{side}').offsetWidth")

        def drag(side, target, expected):
            self.assertTrue(self.js(f"""(() => {{
                const panel = $({side!r}), handle = $('{side}-resizer');
                const box = handle.getBoundingClientRect();
                const x = Math.round(box.left + box.width / 2), y = box.top + box.height / 2;
                if (Math.abs(x - panel.getBoundingClientRect().left) > 2 ||
                    document.elementFromPoint(x, y) !== handle) return false;
                const end = x + panel.offsetWidth - {target};
                const send = (node, type, clientX) => node.dispatchEvent(new PointerEvent(type,
                    {{pointerId: 7, clientX, clientY: y, button: 0, bubbles: true}}));
                send(handle, 'pointerdown', x);
                send(window, 'pointermove', end);
                const during = panel.offsetWidth;
                send(window, 'pointerup', end);
                return during === {expected} && !document.body.classList.contains('lib-resizing-panel');
            }})()"""), (side, target))
            self.assertEqual(self.js(f"$('{side}').offsetWidth"), expected)
            self.assertEqual(self.js(f"localStorage.getItem('{keys[side]}')"), str(expected))

        def resize_panel(side, maximum, saved):
            self.wait(f"$('{side}-resizer').offsetHeight > 0")
            drag(side, 100, 260)
            drag(side, 900, maximum)
            drag(side, saved, saved)

        def show_reader():
            self.click("#library-rows .lib-attachment .lib-read")
            self.assert_vector_page()
            self.click("#library-pdf-side-toggle")
            self.wait("!$('library-pdf-side').hidden")

        def fitted_width():
            canvas = """document.querySelector('.lib-pdf-slot[data-page="1"] canvas')"""
            self.wait(f"{canvas}?.clientWidth === document.querySelector('.lib-pdf-pane').clientWidth - 24")
            self.assert_vector_page()
            return self.js(f"{canvas}.clientWidth")

        inspector_default = reset(inspector)
        self.assertTrue(260 < inspector_default < 470)
        resize_panel(inspector, 640, 470)
        show_reader()
        assistant_default = reset(assistant)
        self.assertTrue(260 < assistant_default < 510)
        before = fitted_width()
        resize_panel(assistant, 680, 510)
        after = fitted_width()
        self.assertLess(after, before)

        # Reload the actual document so a retained in-memory width cannot pass.
        self.assertEqual(self.js("JSON.stringify(window.cspViolations)"), "[]")
        self.window.view.reload()
        self.wait("!window.cspViolations && window.fireflyUIState?.mode === 'writing'")
        self.wait_for_writing_ui()
        self.click("#writing-library-toggle")
        self.assert_vector_page()
        self.click("#library-pdf-back")
        self.click("#library-rows .lib-title .lib-arrow")
        self.wait("$('library-inspector').offsetWidth === 470")
        self.assertEqual(reset(inspector), inspector_default)
        show_reader()
        self.wait("$('library-pdf-side').offsetWidth === 510")
        self.assertEqual(fitted_width(), after)
        self.assertEqual(reset(assistant), assistant_default)
        self.assertEqual(fitted_width(), before)

    def choose_paper(self, theme):
        self.click("#library-pdf-paper-theme")
        self.click(f'#library-pdf-paper-menu [data-paper-theme="{theme}"]')
        self.assertTrue(self.js("""$('library-pdf-paper-menu').hidden &&
            $('library-pdf-paper-theme').getAttribute('aria-expanded') === 'false'"""))
        self.assertEqual(self.values('#library-pdf-paper-menu [aria-checked="true"]', "n.dataset.paperTheme"), [theme])
        self.assertEqual(self.js("$('library-reader-view').dataset.paperTheme"), theme)
        self.assertEqual(self.js("localStorage.getItem('fireflyccw.pdfPaperTheme')"), theme)

    def test_dark_reader_and_independent_night_paper(self):
        self.open_reader()
        self.model.invoke.side_effect = lambda messages: layout_reply(messages, dict(LAYOUT_ZH, paragraph="摘要：采样记录"))
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelector('.lib-pdf-runin') && document.querySelector('.lib-pdf-paper')")
        self.js("document.documentElement.dataset.theme = 'dark'")
        toggle = "#library-pdf-paper-theme"
        menu = "#library-pdf-paper-menu"
        self.assertEqual(self.values(toggle, "[n.ariaHasPopup, n.ariaExpanded, n.getAttribute('aria-controls')]"),
                         [["menu", "false", menu[1:]]])
        self.click(toggle)
        self.assertEqual(self.values(menu + ' [role="menuitemradio"]', "n.dataset.paperTheme"),
                         ["white", "sepia", "green", "gray", "night"])
        self.assertTrue(self.js("$('library-pdf-paper-theme').ariaExpanded === 'true'"))
        self.click(toggle)
        self.assertTrue(self.js("$('library-pdf-paper-menu').hidden"))
        self.click(toggle)
        self.click("#library-pdf-title")
        self.assertTrue(self.js("$('library-pdf-paper-menu').hidden"))
        self.click(toggle)
        QTest.keyClick(self.window.view.focusProxy(), Qt.Key.Key_Escape)
        self.wait("$('library-pdf-paper-menu').hidden && !$('library-reader-view').hidden")
        dark = r"""(() => {
            const rgb = getComputedStyle(n).backgroundColor.match(/\d+/g).map(Number);
            return rgb.length === 3 && Math.max(...rgb) < 96;
        })()"""
        chrome = "#library-reader-view, #library-pdf-body, .lib-pdf-pane"
        for theme, label, colors in [
            ("sepia", "暖羊皮纸", "f6eedc 2a2319 4b2f16 6c4119"),
            ("green", "护眼绿", "e6f0e4 17261a 123e24 1b5e36"),
            ("gray", "柔雾灰", "e9edf2 1a202c 162c46 1f4b78"),
            ("night", "暗夜", "171c26 dce4ee 8cc8ff 7cc4ff"),
            ("white", "亮白", "ffffff 151b26 0f294a 0f4c81"),
        ]:
            with self.subTest(theme=theme):
                self.choose_paper(theme)
                bg, ink, heading, runin = [f"rgb{tuple(bytes.fromhex(c))}" for c in colors.split()]
                self.assertEqual(self.values(toggle), ["纸面: " + label])
                self.assertEqual(self.values(toggle + ", " + menu + ' [aria-checked="true"]',
                                             "getComputedStyle(n, '::before').backgroundColor"), [bg, bg])
                self.assertEqual(self.values(chrome, dark), [True] * 4)
                self.assertEqual(self.js("$('library-reader-view').classList.contains('lib-night-paper')"),
                                 theme == "night")
                for selector in (".lib-pdf-slot", ".lib-pdf-frame", ".lib-pdf-paper",
                                 ".lib-pdf-trans-block:not(.lib-masked)"):
                    self.assertEqual(set(self.values(selector, "getComputedStyle(n).backgroundColor")), {bg}, selector)
                for selector, color in ((".lib-pdf-trans-block[data-kind=paragraph]", ink),
                                        (".lib-pdf-trans-block[data-kind=heading]", heading),
                                        (".lib-pdf-runin", runin)):
                    self.assertEqual(set(self.values(selector, "getComputedStyle(n).color")), {color})
                effect = "invert(0.88) hue-rotate(180deg) contrast(0.96)" if theme == "night" else "none"
                self.assertEqual(set(self.values(".lib-pdf-canvas", "getComputedStyle(n).mixBlendMode")), {"normal"})
                if theme in ("sepia", "green", "gray"):
                    expected = tuple(bytes.fromhex(colors.split()[0]))
                    pixel_ready = " && ".join(
                        f"Math.abs(pixel[{index}] - {value}) <= 2" for index, value in enumerate(expected)
                    )
                    self.wait(f"""(() => {{
                        const canvas = document.querySelector('.lib-pdf-canvas');
                        if (!canvas || canvas.width < 5 || canvas.height < 5) return false;
                        const pixel = canvas.getContext('2d').getImageData(4, 4, 1, 1).data;
                        return {pixel_ready};
                    }})()""")
                    pixel = json.loads(self.js("""(() => {
                        const canvas = document.querySelector('.lib-pdf-canvas');
                        return JSON.stringify(Array.from(canvas.getContext('2d').getImageData(4, 4, 1, 1).data.slice(0, 3)));
                    })()"""))
                    for actual, target in zip(pixel, expected, strict=True):
                        self.assertLessEqual(abs(actual - target), 2, (theme, pixel, expected))
                self.assertEqual(set(self.values(".lib-pdf-canvas", "getComputedStyle(n).filter")), {effect})

        self.choose_paper("green")
        self.assertEqual(self.js("JSON.stringify(window.cspViolations)"), "[]")
        self.window.view.reload()
        self.wait("!window.cspViolations && window.fireflyUIState?.mode === 'writing'")
        self.wait_for_writing_ui()
        self.assertEqual(self.values(toggle), ["纸面: 护眼绿"])
        self.assertEqual(self.js("$('library-reader-view').dataset.paperTheme"), "green")
        self.js("localStorage.removeItem('fireflyccw.pdfPaperTheme')")

    def test_reader_glossary_one_click_translation_and_retry(self):
        self.start_reader_window()
        root = self.window.bridge.root
        with open_library_store(root) as store:
            item, att = add_pdf(store, pages=(*SPLIT_SENTENCE, "Gross primary productivity (GPP)."))
            original = store.upsert_glossary_term(item, "GPP", meaning_zh="总初级生产力", note="手工备注")
        self.model.invoke.side_effect = [
            json.dumps({"DOC": "untranslated", "SOC": "土壤有机碳", "GPP": "覆盖", "XYZ": "额外项"}),
            json.dumps({"DOC": "溶解有机碳"}),
        ]
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-title .lib-arrow")
        self.click("#library-rows .lib-attachment .lib-read")
        self.wait("document.querySelector('.textLayer.lib-pdf-text span')?.textContent.includes('SOC')")
        self.click("#library-pdf-side-toggle")
        self.click('[data-reader-tab="glossary"]')
        self.click("#library-glossary-batch")
        self.wait("$('library-glossary-status').textContent.includes('可重试')")
        self.assertEqual(self.model.invoke.call_count, 1)
        payload = json.loads(self.model.invoke.call_args.args[0][-1].content.splitlines()[-1])
        self.assertEqual(payload["terms"], {t["abbr"]: t["full_en"] for t in (SOC, DOC)})
        self.assertEqual(self.values("#library-glossary-candidates strong"), ["DOC"])
        self.wait("document.querySelector('.lib-pdf-abbr-mark')")
        self.click('#library-glossary-candidates [aria-label="标记并翻译 DOC"]')
        self.wait("$('library-glossary-list').textContent.includes('溶解有机碳')")
        self.wait("$('library-glossary-batch').disabled && !$('library-glossary-scan').disabled")
        self.click("#library-glossary-scan")
        self.wait("!$('library-glossary-scan').disabled")
        self.assertEqual(self.values("#library-glossary-candidates strong"), [])
        self.assertEqual(self.model.invoke.call_count, 2)
        with open_library_store(root) as store:
            doc, gpp, soc = store.list_glossary(item)
            self.assertEqual(gpp, original)
            self.assertFields(doc, **DOC, attachment_id=att["id"], meaning_zh="溶解有机碳")
            self.assertFields(soc, **SOC, attachment_id=att["id"], meaning_zh="土壤有机碳")

    def test_reader_glossary_selection_bilingual_hover_scan_edit_jump_and_delete(self):
        self.start_reader_window()
        with open_library_store(self.window.bridge.root) as store:
            path = store.library_dir / "carbon.pdf"
            path.write_bytes(positioned_pdf([[(40, 100, text)] for text in SPLIT_SENTENCE]))
            item = store.add_item("Soil carbon")["id"]
            store.add_attachment(item, str(path), copy_file=False)

        def translate(messages):
            text = json.loads(messages[-1].content)[0]["text"]
            zh = "测量SOC，排除XSOC与SOC2。" if text == SPLIT_SENTENCE[0] else "春季SOC与DOC相关。"
            return layout_reply(messages, {"paragraph": zh})

        self.model.invoke.side_effect = translate
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-title .lib-arrow")
        self.click("#library-rows .lib-attachment .lib-read")
        self.wait("document.querySelector('.textLayer.lib-pdf-text span')?.textContent.includes('SOC')")
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelector('.lib-pdf-trans-block')?.textContent.includes('XSOC')")
        self.select_pdf_text("SOC")
        card = "#library-selection-popover"
        self.click(card + ' [data-action="glossary"]')
        self.assertEqual(self.values(card + " .lib-glossary-form input", "n.value"),
                         ["SOC", SOC["full_en"], "", ""])
        self.js("""$('library-selection-popover').querySelector('[name=meaning_zh]').value = '土壤有机碳'""")
        self.click(card + " .lib-glossary-form [type=submit]")
        original = ".lib-pdf-abbr-mark"
        translated = "abbr.lib-abbr-hit"
        first = '.lib-pdf-slot[data-page="1"] '
        self.wait("$('library-selection-popover').hidden && document.querySelector('abbr.lib-abbr-hit')")
        # Neither XSOC nor SOC2 is a standalone occurrence in either pane.
        self.assertEqual(self.values(first + original, "n.dataset.abbr"), ["SOC"])
        self.assertEqual(self.values(first + translated), ["SOC"])
        target = self.window.view.focusProxy()
        for selector in (original, translated):
            QTest.mouseMove(target, self.reader_point(first + selector))
            self.wait("!$('library-abbr-tooltip').hidden")
            self.assertEqual(self.values("#library-abbr-tooltip .lib-term-en"), [SOC["full_en"]])
            self.assertEqual(self.values("#library-abbr-tooltip .lib-term-zh"), ["土壤有机碳"])
            QTest.mouseMove(target, self.reader_point("#library-pdf-title"))
            self.wait("$('library-abbr-tooltip').hidden")

        self.click("#library-pdf-side-toggle")
        self.click('[data-reader-tab="glossary"]')
        self.click("#library-glossary-scan")
        self.wait("$('library-glossary-suggestions').open")
        self.assertEqual(self.values("#library-glossary-candidates strong"), ["DOC"])
        self.click("#library-glossary-candidates button")
        editor = "#library-glossary-editor"
        self.assertEqual(self.values(editor + " input", "n.value"), ["DOC", DOC["full_en"], "", ""])
        self.click(editor + " [type=submit]")
        terms = "#library-glossary-list"
        self.wait("$('library-glossary-list').querySelectorAll('article').length === 2")
        self.assertEqual(self.values(terms + " strong"), ["DOC", "SOC"])
        self.assertEqual(self.values("#library-glossary-candidates strong"), [])
        self.js("""$('library-glossary-filter').value = 'DISSOLVED';
                   $('library-glossary-filter').dispatchEvent(new Event('input'))""")
        self.assertEqual(self.values(terms + " strong"), ["DOC"])
        self.click(terms + " .lib-definition-page + button")
        self.js("""$('library-glossary-editor').querySelector('[name=meaning_zh]').value = '溶解有机碳'""")
        self.click(editor + " [type=submit]")
        self.wait("$('library-glossary-list').textContent.includes('溶解有机碳')")
        self.assertEqual(self.js("$('library-glossary-filter').value"), "")
        self.click(terms + " .lib-definition-page")
        self.wait("$('library-pdf-page').value === '2'")
        self.click("#library-pdf-translate")
        second = '.lib-pdf-slot[data-page="2"] '
        self.wait(f"document.querySelectorAll({(second + translated)!r}).length === 2")
        reference = self.model.invoke.call_args.args[0][-2].content
        self.assertIn(SPLIT_SENTENCE[0], reference)
        self.assertIn("SOC = soil organic carbon（土壤有机碳）", reference)
        self.assertIn("DOC = dissolved organic carbon（溶解有机碳）", reference)
        self.assertEqual(self.values(second + original, "n.dataset.abbr"), ["SOC", "DOC"])
        self.assertEqual(self.values(second + translated), ["SOC", "DOC"])
        self.click(terms + " .lib-danger")
        self.wait("$('library-glossary-list').querySelectorAll('article').length === 1")
        self.assertEqual(self.values(second + original, "n.dataset.abbr"), ["SOC"])
        self.assertEqual(self.values(second + translated), ["SOC"])
        self.click(terms + " .lib-danger")
        self.wait("!document.querySelector('#library-glossary-list article, .lib-pdf-abbr-mark, abbr.lib-abbr-hit')")
        self.assertEqual(self.success(self.window.library.listPdfGlossary(item))["terms"], [])

    def test_reader_qa_models_web_toggle_safe_markdown_and_page_jump(self):
        self.open_reader()
        bridge = self.window.bridge
        self.enterContext(patch.object(bridge.search_settings, "effective_config", return_value={"enabled": True}))
        self.search.return_value = {"ok": True, "results": [WEB_SOURCE]}
        self.model.invoke.side_effect = [
            "仅本地资料",
            "### 本文依据\n- **排放下降** [第2页]\n### 概念解析与拓展\n"
            "1. *通量* `flux` CO₂ m²\n\n<img src=x onerror=window.injected=true>",
        ]
        self.click("#library-pdf-side-toggle")
        self.click('[data-reader-tab="qa"]')
        self.click("#library-qa-model-btn")
        self.wait("$('library-ai-dialog').open && $('library-ai-form').elements.qa_web_search.checked")
        self.js("""(() => {
            const fields = $('library-ai-form').elements;
            for (const [prefix, model] of [['', 'translator'], ['qa_', 'offline-flash']]) {
                const mode = fields[prefix + 'mode'], select = fields[prefix + 'model'];
                mode.value = 'custom';
                mode.dispatchEvent(new Event('change', {bubbles: true}));
                select.selectedIndex = [...select.options].findIndex(o => o.text.endsWith(model));
            }
        })()""")
        self.wait("!$('library-model-choice').hidden && !$('library-qa-model-choice').hidden")
        self.click('#library-ai-form [name="qa_web_search"]')
        self.click('#library-ai-form [type="submit"]')
        self.wait("""!$('library-ai-dialog').open && $('library-pdf-model-btn').textContent === 'translator' &&
            $('library-qa-model-btn').textContent.includes('offline-flash') &&
            $('library-qa-web-toggle').getAttribute('aria-pressed') === 'false'""")
        self.js("$('library-qa-question').value = '研究对象？'")
        self.click("#library-qa-submit")
        self.wait("$('library-qa-messages').textContent.includes('仅本地资料')")
        self.search.assert_not_called()
        self.click("#library-qa-web-toggle")
        self.wait("$('library-qa-web-toggle').getAttribute('aria-pressed') === 'true'")
        self.js("$('library-qa-question').value = '解释甲烷通量'")
        self.click("#library-qa-submit")
        self.wait("document.querySelector('#library-qa-messages .lib-web-sources')")
        self.search.assert_called_once()
        self.assertEqual(bridge.model_factory.call_args.kwargs["settings"]["FIREFLY_MODEL"], "offline-flash")
        self.assertEqual(json.loads(self.model.invoke.call_args.args[0][-1].content)["当前阅读页"], 1)
        with open_library_store(bridge.root) as store:
            self.assertFields(store.get_ai_settings(), mode="custom", model="translator", qa_mode="custom",
                              qa_profile_id="local", qa_model="offline-flash", qa_web_search=True)
        answer = "#library-qa-messages .lib-answer "
        self.assertEqual(self.values(answer + "h3"), ["本文依据", "概念解析与拓展"])
        for selector, text in (("ul li strong", "排放下降"), ("ol li em", "通量"), ("code", "flux"),
                               ("sub", "2"), ("sup", "2"), ("button.lib-page-chip", "第2页"),
                               (".lib-source-url", WEB_SOURCE["url"]),
                               (".lib-web-sources details p:last-child", WEB_SOURCE["summary"])):
            self.assertEqual(self.values(answer + selector), [text])
        self.assertEqual(self.values(answer + "img"), [])
        self.assertIn("<img src=x onerror=window.injected=true>", self.values(answer + "p"))
        self.click(answer + "button.lib-page-chip")
        self.wait("$('library-pdf-page').value === '2'")
        self.assert_vector_page(2)

    def test_reader_qa_scientific_math_trailing_space_emphasis_and_page_chip(self):
        self.open_reader()
        self.model.invoke.return_value = (
            r"在 $10^\circ\text{C}$ 下测定 $\text{CO}_2\text{–C}$ 和 $\text{SOC:TN}$。"
            "参见 *先验概念模型 (a priori) * [第2页]"
        )
        self.click("#library-pdf-side-toggle")
        self.click('[data-reader-tab="qa"]')
        self.js("$('library-qa-question').value = '解释实验条件和指标。'")
        self.click("#library-qa-submit")
        answer = "#library-qa-messages .lib-answer > p"
        self.wait(f"document.querySelector({answer!r})?.textContent.includes('先验概念模型')")
        text, = self.values(answer)
        self.assertNotRegex(text, r"[$*]|\\(?:text|circ)")
        self.assertEqual(self.values(answer + " .md-math"), ["10°C", "CO2–C", "SOC:TN"])
        self.assertEqual(self.values(answer + " .md-math sub"), ["2"])
        self.assertEqual(self.values(answer + " em"), ["先验概念模型 (a priori)"])
        self.assertEqual(self.values(answer + " button.lib-page-chip",
                                     "[n.textContent, n.dataset.jumpPage, n.disabled]"), [["第2页", "2", False]])

    def test_reader_figure_lightbox_vision_sync_and_drag_crop(self):
        self.open_reader(figure=True)
        self.wait("document.querySelector('.lib-pdf-figure-hotspot')?.clientWidth > 0")
        self.assertEqual(self.values(".lib-pdf-figure-hotspot", "getComputedStyle(n).pointerEvents"), ["none"])
        self.choose_paper("night")
        self.click(".lib-pdf-figure-actions button")
        ready = "$('library-figure-dialog').open && !$('library-figure-canvas').hidden"
        self.wait(ready)
        self.assertTrue(self.js("""$('library-figure-invert').ariaPressed === 'true' &&
            getComputedStyle($('library-figure-canvas')).filter.includes('invert')"""))
        self.click("#library-figure-close")
        self.wait("!$('library-figure-dialog').open && $('library-figure-canvas').hidden")
        self.choose_paper("sepia")
        self.select_pdf_text("soil samples")
        target = self.window.view.focusProxy()
        QTest.keyClick(target, Qt.Key.Key_Escape)
        self.wait("$('library-selection-popover').hidden")
        self.js("getSelection().removeAllRanges()")
        center = self.reader_point(".lib-pdf-figure-hotspot")
        QTest.mouseMove(target, center)
        self.wait("document.querySelector('.lib-pdf-figure-hotspot.is-hovered')")
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=center)
        self.wait(ready)
        self.assertTrue(self.js("""$('library-figure-invert').ariaPressed === 'false' &&
            getComputedStyle($('library-figure-stage')).backgroundColor === 'rgb(246, 238, 220)' &&
            getComputedStyle($('library-figure-canvas')).mixBlendMode === 'multiply'"""))
        self.assertEqual(self.values("#library-figure-caption p"), [CAPTION])
        self.assertTrue(self.js("""(() => {
            const c = $('library-figure-canvas');
            return c.width > 800 && c.height > 500 &&
                c.getContext('2d').getImageData(c.width / 2, c.height / 2, 1, 1).data[0] < 100;
        })()"""))
        self.click("#library-figure-actual")
        self.click("#library-figure-plus")
        self.assertEqual(self.values("#library-figure-zoom-label"), ["125%"])
        self.click("#library-figure-invert")
        self.assertTrue(self.js("getComputedStyle($('library-figure-canvas')).filter.includes('invert')"))
        self.assertEqual(self.values("#library-figure-canvas", "getComputedStyle(n).mixBlendMode"), ["normal"])
        self.assertEqual(self.js("$('library-reader-view').dataset.paperTheme"), "sepia")
        self.model.invoke.return_value = r"回归 $R^2=0.58$，指标 $\text{CO}_2\text{–C}$ [第1页]"
        self.click("#library-figure-web-toggle")
        self.js("$('library-figure-question').value = '如何理解回归结果？'")
        self.click("#library-figure-send")
        self.wait("!$('library-figure-sync').disabled")
        self.search.assert_not_called()
        self.assertEqual(self.model.invoke.call_args.args[0][-1].content[1]["type"], "image_url")
        self.click("#library-figure-sync")
        self.wait("document.querySelector('#library-pdf-results .lib-figure-thumb')?.naturalWidth > 0")
        self.assertTrue(self.js("$('library-figure-sync').disabled && !$('library-pdf-side').hidden"))
        self.assertIn("如何理解回归结果？", self.js("$('library-pdf-results').textContent"))
        for answer in ("#library-figure-messages .lib-answer", "#library-pdf-results .lib-answer"):
            self.assertEqual(self.values(answer + " .md-math"), ["R2=0.58", "CO2–C"])
            self.assertEqual(self.values(answer + " .md-math sup"), ["2"])
            self.assertEqual(self.values(answer + " .md-math sub"), ["2"])
            self.assertEqual(self.values(answer + " .lib-page-chip", "n.dataset.jumpPage"), ["1"])

        self.click("#library-figure-close")
        self.wait("!$('library-figure-dialog').open && $('library-figure-canvas').hidden")
        self.choose_paper("white")
        self.click("#library-pdf-crop-btn")
        self.wait("$('library-pdf-body').classList.contains('is-crop-mode')")
        stage = '.lib-pdf-stage[data-page="1"]'
        start, end = self.reader_point(stage, .1, .15), self.reader_point(stage, .48, .35)
        QTest.mousePress(target, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(target, end)
        self.wait("document.querySelector('.lib-pdf-crop-box')?.clientWidth > 50")
        QTest.mouseRelease(target, Qt.MouseButton.LeftButton, pos=end)
        self.wait(ready)
        self.assertTrue(self.js("""$('library-figure-title').textContent.includes('框选区域') &&
            $('library-figure-caption').hidden && !document.querySelector('.lib-pdf-crop-box') &&
            !$('library-pdf-body').classList.contains('is-crop-mode') &&
            $('library-pdf-crop-btn').getAttribute('aria-pressed') === 'false'"""))
        self.assertAlmostEqual(self.js("$('library-figure-canvas').width"), .38 * 612 * 4, delta=8)
        self.click("#library-figure-close")

    def test_reader_selection_sentinel_watermark_and_both_citation_paths(self):
        self.start_window()
        with open_library_store(self.window.bridge.root) as store:
            path = store.library_dir / "references.pdf"
            path.write_bytes(layout_pdf(references=True))
            store.add_attachment(store.add_item("References")["id"], str(path), copy_file=False)
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-arrow")
        self.click("#library-rows .lib-read")
        self.assert_vector_page()
        layer = '.lib-pdf-slot[data-page="1"] .textLayer'
        runs = self.values(layer + " span")
        self.assertLess(runs.index(HEADER), runs.index(SAMPLE))
        self.assertNotIn("WATERMARK", "".join(runs))
        self.js(f"""window.layer1 = document.querySelector({layer!r});
            window.run = text => [...layer1.querySelectorAll('span')].find(n => n.textContent === text);
            getSelection().setBaseAndExtent(run({SAMPLE!r}).firstChild, 0, run({SAMPLE!r}).firstChild, 2)""")
        self.wait(f"run({SAMPLE!r}).nextSibling.matches('.endOfContent') && layer1.matches('.selecting')")
        self.js(f"getSelection().extend(run({WEIGH!r}).firstChild, 4)")
        self.wait(f"run({WEIGH!r}).nextSibling.matches('.endOfContent')")
        self.assertEqual(self.js("getSelection().toString().replace(/\\s+/g, ' ')"), SAMPLE + " Each")
        self.js("getSelection().removeAllRanges()")
        self.wait("!layer1.matches('.selecting') && layer1.lastChild.matches('.endOfContent')")

        self.js("document.querySelector('.lib-pdf-pane').scrollTop = 100")
        for citation in ("[1]", "[2]"):
            with self.subTest(citation=citation):
                if citation == "[1]":
                    self.click('.lib-pdf-link[data-target-page="2"]')
                else:
                    self.js("""(() => {
                        const span = run('[2]'), box = span.getBoundingClientRect();
                        span.dispatchEvent(new MouseEvent('click', {bubbles: true,
                            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2}));
                    })()""")
                self.wait("$('library-pdf-page').value === '2' && !$('library-pdf-jump-back').hidden")
                self.click("#library-pdf-jump-back")
                self.wait("""$('library-pdf-page').value === '1' && $('library-pdf-jump-back').hidden &&
                    document.querySelector('.lib-pdf-pane').scrollTop === 100""")

    def test_reader_pdf_binary_failure_falls_back_to_page_image_and_selectable_lines(self):
        self.prepare_reader()
        with patch.object(self.window.library, "getPdfBinary", return_value='{"ok":false}') as binary:
            self.click("#library-rows .lib-attachment .lib-read")
            self.wait("""document.querySelector('.lib-pdf-slot[data-page="1"] > .lib-pdf-frame > img.lib-pdf-page-img')
                      ?.naturalWidth > 1400 && document.querySelector('.lib-pdf-line')?.getBoundingClientRect().width > 0""")
        aid = self.attachment["id"]
        binary.assert_called_once_with(aid)
        self.assertEqual(self.values("canvas.lib-pdf-canvas, .textLayer.lib-pdf-text"), [])
        page = self.success(self.window.library.getPdfPage(aid, 1, True))
        self.assertEqual(self.values('.lib-pdf-slot[data-page="1"] img.lib-pdf-page-img', "n.src"),
                         [page["image_data_url"]])
        for theme in ("sepia", "green", "gray"):
            self.choose_paper(theme)
            self.assertEqual(set(self.values(".lib-pdf-page-img", "getComputedStyle(n).mixBlendMode")), {"multiply"})
            self.assertEqual(set(self.values(".lib-pdf-page-img", "getComputedStyle(n).filter")), {"none"})
        self.choose_paper("night")
        self.assertEqual(set(self.values(".lib-pdf-page-img", "getComputedStyle(n).filter.includes('invert')")), {True})
        self.choose_paper("white")
        self.assertIn(SAMPLE, self.values('.lib-pdf-slot[data-page="1"] .lib-pdf-line'))
        self.select_pdf_text("soil samples", fallback=True)
        self.click('#library-selection-popover .lib-swatch[data-color="yellow"]')
        self.wait("document.querySelector('.lib-pdf-mark[data-color=yellow]')")
        mark, = self.success(self.window.library.listPdfAnnotations(aid, 1))["annotations"]
        self.assertEqual(page["raw_text"][mark["start_idx"]:mark["end_idx"]], "soil samples")
        self.assertEqual(self.js("$('library-pdf-status').textContent"), "")

    def test_reader_partial_translation_visible_before_done_and_model_switch(self):
        self.open_reader(extra_paragraphs=1)
        release = threading.Event()
        self.addCleanup(release.set)
        events = []
        self.window.library.aiProgress.connect(lambda raw: events.append(json.loads(raw)))

        def reply(messages):
            rows = json.loads(messages[-1].content)
            if len(rows) == 1 and not release.wait(20):
                raise AssertionError("Final batch was never released")
            return layout_reply(messages)

        self.model.invoke.side_effect = reply
        self.click("#library-pdf-translate")
        self.wait("""$('library-pdf-translation-status').textContent.includes('已译 6/7 块') &&
            $('library-pdf-translate').disabled && document.querySelectorAll('.lib-pdf-trans-block').length === 6""")
        self.assert_vector_page(panes=2)
        self.assertEqual(self.values('[data-pdf-mode][aria-pressed="true"]'), ["双语"])
        self.assertEqual([e["status"] for e in events], ["partial"])
        self.assertFields(events[0], kind="translate_pdf_page", model_label="offline-flash", page_number=1,
                          attachment_id=self.attachment["id"])
        selector = '.lib-pdf-pane:last-child .lib-pdf-slot[data-page="1"] .lib-pdf-trans-block'
        self.assertEqual(self.values(selector, "[n.dataset.block, n.textContent, n.offsetWidth > 0 && n.offsetHeight > 0]"),
                         [[b["id"], LAYOUT_ZH[b["kind"]], True] for b in events[0]["blocks"]])
        self.assertEqual(self.values(".lib-pdf-pane:first-child .lib-pdf-trans-block"), [])
        with open_library_store(self.window.bridge.root) as store:
            self.assertIsNone(store.get_pdf_translation(self.attachment["id"], 1))
            _, draft = store.list_attachments(self.attachment["item_id"])
            self.assertIn("部分译文", draft["title"])
            self.assertIn(LAYOUT_ZH["paragraph"], Path(draft["file_path"]).read_text(encoding="utf-8"))
        release.set()
        self.wait("""$('library-pdf-pages').textContent === '已译 1/2' && !$('library-pdf-translate').disabled &&
            $('library-pdf-translation-status').textContent === '' && document.querySelectorAll('.lib-pdf-trans-block').length === 7""")
        self.assertEqual([e["status"] for e in events], ["partial", "partial", "done"])
        with open_library_store(self.window.bridge.root) as store:
            _, updated = store.list_attachments(self.attachment["item_id"])
            self.assertEqual(updated["id"], draft["id"])
            self.assertNotIn("部分译文", updated["title"])
        self.assertEqual(self.values(selector, "[n.dataset.block, n.textContent]"),
                         [[b["id"], b["translation"]] for b in events[-1]["blocks"] if b["translatable"]])
        self.assertEqual(self.model.invoke.call_count, 2)

        self.click("#library-pdf-model-btn")
        self.wait("$('library-ai-dialog').open && $('library-ai-form').elements.prefer_fast_model.checked && "
                  "$('library-fast-model-hint').textContent.includes('offline-flash')")
        self.click('#library-ai-form [name="prefer_fast_model"]')
        self.click('#library-ai-form [type="submit"]')
        self.wait("!$('library-ai-dialog').open && $('library-pdf-model-btn').textContent === 'writer'")
        with open_library_store(self.window.bridge.root) as reopened:
            self.assertFields(reopened.get_ai_settings(), mode="inherit_writing", prefer_fast_model=False)

    def test_continuous_pages_sync_both_directions_and_redraw_hidpi_canvases(self):
        self.open_reader()
        self.model.invoke.side_effect = layout_reply
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelector('.lib-pdf-trans-block')")
        self.assertEqual(self.values(".lib-pdf-pane",
                                     "Array.from(n.querySelectorAll(':scope > .lib-pdf-slot'), s => s.dataset.page)"),
                         [["1", "2"], ["1", "2"]])
        self.js("""(() => {
            const left = document.querySelector('.lib-pdf-pane');
            left.scrollTop = left.querySelector('.lib-pdf-slot[data-page="2"]').offsetTop;
        })()""")
        self.wait("""(() => {
            const [left, right] = document.querySelectorAll('.lib-pdf-pane');
            return $('library-pdf-page').value === '2' && left.scrollTop > 0 && left.scrollTop === right.scrollTop;
        })()""")
        self.assert_vector_page(2, panes=2)
        self.assertIn(PAGE_TWO, self.values('.lib-pdf-slot[data-page="2"] .textLayer.lib-pdf-text span'))
        self.js("document.querySelectorAll('.lib-pdf-pane')[1].scrollTop = 0")
        self.wait("$('library-pdf-page').value === '1' && "
                  "[...document.querySelectorAll('.lib-pdf-pane')].every(pane => pane.scrollTop === 0)")
        self.assert_vector_page(panes=2)
        self.js("""window.beforeZoom = [...document.querySelectorAll('.lib-pdf-slot[data-page="1"] canvas')]
            .map(canvas => ({canvas, stage: canvas.parentElement, width: canvas.clientWidth})); void 0""")
        self.click("#library-pdf-plus")
        self.wait("""beforeZoom.every(({canvas, stage, width}) => !canvas.isConnected && !canvas.width && !canvas.height &&
            stage.querySelector('canvas.lib-pdf-canvas')?.clientWidth > width)""")
        self.assert_vector_page(panes=2)

    def test_native_drag_defers_popover_and_streams_to_card_and_sidebar(self):
        self.open_reader()
        release = threading.Event()
        self.addCleanup(release.set)

        def stream(messages):
            yield "<think>hidden</think>土壤"
            if release.wait(15):
                yield "样品"

        self.model.stream.side_effect = stream
        resolve = self.enterContext(patch.object(self.window.library, "resolvePdfSelection",
                                                 wraps=self.window.library.resolvePdfSelection))
        # Synthetic mouse events don't extend a Chromium selection. Move its actual
        # focus through the PDF.js text node between the down and up events.
        self.assertTrue(self.js("""(() => {
            const layer = document.querySelector('.lib-pdf-slot[data-page="1"] .textLayer.lib-pdf-text');
            const term = 'soil samples';
            const span = [...layer.querySelectorAll('span')].find(n => n.textContent.includes(term));
            const node = span.firstChild, start = node.data.indexOf(term);
            const range = new Range();
            range.setStart(node, start);
            range.setEnd(node, start + term.length);
            const box = range.getBoundingClientRect();
            window.dragPoint = (type, fraction) => {
                const clientX = box.left + box.width * fraction, clientY = box.top + box.height / 2;
                span.dispatchEvent(new MouseEvent(type,
                    {clientX, clientY, bubbles: true, button: 0, buttons: type === 'mouseup' ? 0 : 1}));
            };
            window.popupFlashes = [];
            window.popupObserver = new MutationObserver(records => {
                for (const r of records) if (!r.target.hidden || r.oldValue === null) popupFlashes.push(r.target.id);
            });
            for (const id of ['library-selection-popover', 'library-pdf-preview'])
                popupObserver.observe($(id), {attributeFilter: ['hidden'], attributeOldValue: true});
            dragPoint('mousedown', 0);
            window.getSelection().setBaseAndExtent(node, start, node, start + 4);
            dragPoint('mousemove', .3);
            requestAnimationFrame(() => {
                window.getSelection().extend(node, range.endOffset);
                dragPoint('mousemove', 1);
                requestAnimationFrame(() => { window.dragReady = true; });
            });
            return box.width > 0 && box.height > 0 && layer.matches('.selecting') &&
                layer.querySelector('.endOfContent').offsetTop === 0 &&
                window.getSelection().toString() === 'soil';
        })()"""))
        self.wait("window.dragReady")
        resolve.assert_not_called()
        self.assertEqual(self.js("JSON.stringify(popupFlashes)"), "[]")
        self.assertTrue(self.js("$('library-selection-popover').hidden && $('library-pdf-preview').hidden"))
        self.assertTrue(self.js("""(() => {
            popupObserver.disconnect();
            const sel = window.getSelection(), range = sel.getRangeAt(0);
            dragPoint('mouseup', 1);
            return !$('library-selection-popover').hidden && !document.querySelector('.textLayer.selecting') &&
                !sel.isCollapsed && sel.toString() === 'soil samples' && sel.getRangeAt(0) === range;
        })()"""))
        self.assertEqual(self.values(".lib-pdf-live-selection"), [])
        self.assertEqual(self.values("#library-selection-popover .lib-swatch", "n.dataset.color"),
                         ["yellow", "green", "blue", "pink", "purple"])
        resolve.assert_not_called()

        self.click('#library-selection-popover [title="上下文翻译"]')
        self.wait("""$('library-selection-popover').querySelector('.lib-answer .lib-md > p')?.textContent === '土壤' &&
                     $('library-pdf-results').querySelector('.lib-answer > p')?.textContent === '土壤'""")
        prompt = self.model.stream.call_args.args[0][-1].content
        self.assertIn(PDFJS_CONTEXT_START, prompt)
        self.assertIn("</context>\n<selection>\nsoil samples\n</selection>", prompt)
        release.set()
        self.wait("""$('library-selection-popover').querySelector('.lib-answer .lib-md > p')?.textContent === '土壤样品' &&
                     $('library-pdf-results').querySelector('.lib-answer > p')?.textContent === '土壤样品'""")
        self.model.stream.assert_called_once()
        self.model.invoke.assert_not_called()
        resolve.assert_not_called()
        self.assertEqual(self.js("window.getSelection().toString()"), "soil samples")

    def assert_bilingual_geometry(self):
        # Compare unscaled paper pixels, not screen coordinates in different panes.
        page = '.lib-pdf-slot[data-page="1"]'
        left = f".lib-pdf-pane:first-child {page} .lib-pdf-block"
        right = f".lib-pdf-pane:last-child {page}"
        original = dict(self.values(left, "[n.dataset.block, [n.offsetLeft, n.offsetTop, n.offsetWidth, n.offsetHeight]]"))
        translated = self.values(right + " .lib-pdf-trans-block", """({
            id: n.dataset.block, kind: n.dataset.kind, text: n.textContent,
            box: [n.offsetLeft, n.offsetTop, n.offsetWidth, n.offsetHeight],
            paper: [n.offsetParent.clientWidth, n.offsetParent.clientHeight],
            overflow: n.scrollHeight - n.clientHeight, line: parseFloat(getComputedStyle(n).lineHeight),
            align: getComputedStyle(n).textAlign, last: getComputedStyle(n).textAlignLast
        })""")
        self.assertTrue(translated)
        for block in translated:
            with self.subTest(block=block["id"], text=block["text"]):
                ox, oy, ow, oh = original[block["id"]]
                x, y, w, h = block["box"]
                self.assertGreater(min(ow, oh), 0)
                self.assertEqual(x, ox)
                self.assertGreaterEqual(h, oh)
                self.assertLessEqual(block["overflow"], 1)
                align = "center" if block["kind"] == "figure_label" else "left"
                self.assertEqual((block["align"], block["last"]), (align, align))
                if block["kind"] != "heading":
                    self.assertEqual((y, w), (oy, ow))
                    self.assertLessEqual(h, min(oh * 1.12, oh + 14) + 1)
                    continue
                # Keep the original ink covered and allow only nearby whitespace
                # for a single line and its padding. Offsets round to integers.
                width, height = block["paper"]
                line = block["line"]
                self.assertTrue(0 <= y <= oy and oy - y <= line + 1)
                self.assertTrue(oy + oh - 1 <= y + h <= height)
                self.assertLessEqual(h, oh + 2 * line + 1)
                self.assertTrue(ow <= w <= max(ow, (len(block["text"]) + 1) * line) + 1)
                self.assertLessEqual(x + w, width)
        # Include untranslated neighbors such as the running header.
        self.assert_no_overlay_overlap(right + " [data-block]")

    def test_reader_bilingual_geometry_translated_overlay_and_cached_return(self):
        self.open_reader()
        self.model.invoke.side_effect = layout_reply
        self.js("""window.originalImage = document.querySelector('.lib-pdf-slot[data-page="1"] canvas').toDataURL();
                   void 0""")
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelectorAll('.lib-pdf-trans-block').length === 6")
        self.assertEqual(self.values('[data-pdf-mode][aria-pressed="true"]'), ["双语"])
        self.assert_vector_page(panes=2)
        self.assertEqual(self.values(".lib-pdf-pane", "!!n.querySelector('.textLayer.lib-pdf-text span')"), [True, False])
        self.assertTrue(self.js("""(() => {
            const [left, right] = [...document.querySelectorAll('.lib-pdf-pane')].map(p => p.getBoundingClientRect());
            return left.width > 0 && right.width > 0 && left.right <= right.left && left.top === right.top;
        })()"""))
        self.assertEqual(self.values(".lib-pdf-pane:first-child .lib-pdf-trans-block"), [])
        self.assertEqual(self.values(".lib-pdf-pane:last-child .lib-pdf-trans-block", "[n.dataset.kind, n.textContent]"),
                         [[kind, LAYOUT_ZH[kind]] for kind in
                          ("heading", "figure_label", "paragraph", "figure_caption", "table", "paragraph")])
        self.assert_bilingual_geometry()
        self.click('[data-pdf-mode="translated"]')
        self.wait("document.querySelectorAll('.lib-pdf-pane').length === 1")
        self.assert_vector_page()
        self.assertEqual(self.values('[data-pdf-mode][aria-pressed="true"]'), ["仅译文"])
        self.assertEqual(self.values(".textLayer, .lib-pdf-text-layer"), [])
        self.assertEqual(self.values('.lib-pdf-slot[data-page="1"] canvas.lib-pdf-canvas',
                                     "n.toDataURL() === window.originalImage"), [True])
        self.assertEqual(self.values('.lib-pdf-trans-block[data-kind="table"]'), [LAYOUT_ZH["table"]])
        self.assertEqual(self.values(".lib-pdf-trans-block[data-kind=figure_caption]"), [LAYOUT_ZH["figure_caption"]])
        self.click('[data-pdf-mode="original"]')
        self.assert_vector_page()
        self.assertIn(SAMPLE, self.values('.lib-pdf-slot[data-page="1"] .textLayer span'))
        self.assertEqual(self.values(".lib-pdf-trans-block"), [])
        self.click("#library-pdf-next")
        self.wait("$('library-pdf-page').value === '2' && !$('library-pdf-prev').disabled")
        self.click("#library-pdf-prev")
        self.wait("$('library-pdf-page').value === '1' && document.querySelector('.lib-pdf-pane').scrollTop === 0 && "
                  "$('library-pdf-translate').textContent === '重翻本页' && $('library-pdf-pages').textContent === '已译 1/2'")
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelectorAll('.lib-pdf-trans-block').length === 6")
        self.model.invoke.assert_called_once()
        self.click("#library-pdf-back")
        self.wait("document.querySelectorAll('#library-rows .lib-attachment').length === 2 && "
                  "$('library-rows').textContent.includes('已译 1/2 页')")
        self.click("#library-rows .lib-attachment:last-child .lib-read")
        self.wait("!$('library-pdf-range').hidden && $('library-pdf-range').elements.first.value === '2' && "
                  "$('library-pdf-page').value === '2' && !$('library-pdf-range').elements.force.checked")
        self.model.invoke.assert_called_once()
        self.click('#library-pdf-range [type="submit"]')
        self.wait("$('library-pdf-pages').textContent.startsWith('已译 2/2') && "
                  "$('library-rows').textContent.includes('已译 2/2 页')")
        self.assertEqual(self.model.invoke.call_count, 2)
        self.assertEqual(len(self.values("#library-rows .lib-attachment")), 2)

    def test_bilingual_preview_cross_gap_scroll_and_return_to_block(self):
        self.open_reader()
        self.enterContext(patch.dict(LAYOUT_ZH, paragraph=PAGE_ZH * 50))
        self.model.invoke.side_effect = layout_reply
        self.click('[data-pdf-mode="bilingual"]')
        block = ".lib-pdf-trans-block[data-kind=paragraph]"
        self.wait(f"document.querySelector({block!r})?.clientHeight > 0")
        self.assert_vector_page(panes=2)
        target = self.window.view.focusProxy()
        origin = self.reader_point(block)
        # Hovering links the pair without popping up the blue preview bubble.
        QTest.mouseMove(target, origin)
        self.wait("document.querySelectorAll('.lib-pdf-overlay-layer .is-linked').length === 2")
        QTest.qWait(120)
        self.assertTrue(self.js("$('library-pdf-preview').hidden"))
        # Clicking opens and pins the scrollable preview bubble.
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=origin)
        self.wait("!$('library-pdf-preview').hidden && $('library-pdf-preview').classList.contains('is-pinned')")
        self.assertTrue(self.js("""(() => {
            const p = $('library-pdf-preview'), css = getComputedStyle(p);
            return p.classList.contains('is-pinned') && css.pointerEvents === 'auto' &&
                css.userSelect === 'text' && css.overscrollBehaviorY === 'contain' && p.scrollHeight > p.clientHeight;
        })()"""))
        preview = "#library-pdf-preview"
        top = self.reader_point(preview, y=0)
        bottom = self.reader_point(block, y=1)
        self.assertIn(top.y() - bottom.y(), range(3, 6))
        gap = QPoint(origin.x(), bottom.y() + 2)
        center = self.reader_point(preview)
        QTest.mouseMove(target, gap)
        QTest.mouseMove(target, center)
        QTest.qWait(120)
        self.assertTrue(self.js("""!$('library-pdf-preview').hidden &&
            document.querySelectorAll('.lib-pdf-overlay-layer .is-linked').length === 2"""))
        panes = self.values(".lib-pdf-pane", "n.scrollTop")
        self.js("""window.previewWheelLeaks = 0;
            document.addEventListener('wheel', () => ++window.previewWheelLeaks)""")

        def wheel(delta):
            # A DOM WheelEvent alone cannot trigger Chromium's default scrolling.
            event = QWheelEvent(center, target.mapToGlobal(center), QPoint(), QPoint(0, delta),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(target, event)

        wheel(-120)
        self.wait("$('library-pdf-preview').scrollTop > 0")
        self.assertEqual(self.values(".lib-pdf-pane", "n.scrollTop"), panes)
        wheel(120)
        self.wait("$('library-pdf-preview').scrollTop === 0")
        self.assertEqual(self.js("window.previewWheelLeaks"), 0)
        self.assertEqual(self.values(".lib-pdf-pane", "n.scrollTop"), panes)
        # Clicking the same block again toggles the bubble closed.
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=origin)
        self.wait("$('library-pdf-preview').hidden && !$('library-pdf-preview').classList.contains('is-pinned')")
        # Clicking again re-opens it, and Escape dismisses it cleanly.
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=origin)
        self.wait("!$('library-pdf-preview').hidden && $('library-pdf-preview').classList.contains('is-pinned')")
        QTest.keyClick(target, Qt.Key.Key_Escape)
        self.wait("$('library-pdf-preview').hidden && !$('library-pdf-preview').classList.contains('is-pinned')")

    def test_reader_cached_compact_numbered_heading_expands_without_clipping(self):
        self.prepare_reader()
        # Seed both caches: the renderer reads alignment from the source layout
        # and translated text by block ID from the stored translation.
        self.enterContext(patch.object(pdf_layout, "_PAGE_CACHE", OrderedDict()))
        page = pdf_layout.extract_pdf_page_layout(self.attachment["file_path"], 1, include_image=False)
        heading, = [b for b in page["blocks"] if b["kind"] == "heading"]
        below = next(b for b in page["blocks"] if b["text"].startswith(SAMPLE))
        heading.update(text="3. Results", align="center", w=.033, h=.006, y=below["y"] - .016)
        heading["line_rects"] = [{k: heading[k] for k in "xywh"}]
        blocks = [dict(b, translation="3. 结果" if b is heading else LAYOUT_ZH[b["kind"]])
                  for b in page["blocks"] if b["translatable"]]
        with open_library_store(self.window.bridge.root) as store:
            store.save_pdf_translation(
                self.attachment["id"], 1, source_hash=page["source_hash"], source_text=page["raw_text"],
                translated_text="\n".join(b["translation"] for b in blocks), blocks=blocks,
            )
        self.click("#library-rows .lib-attachment .lib-read")
        self.wait("$('library-pdf-translate').textContent === '重翻本页'")
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelectorAll('.lib-pdf-trans-block').length === 6")
        self.assert_vector_page(panes=2)
        self.assert_bilingual_geometry()
        selector = '.lib-pdf-trans-block[data-kind="heading"]'
        self.assertEqual(self.values(selector), ["3. 结果"])
        self.assertEqual(self.values(selector, """(() => {
            const source = document.querySelector(`.lib-pdf-pane:first-child [data-page="1"] [data-block="${n.dataset.block}"]`);
            const range = new Range();
            range.selectNodeContents(n);
            return n.offsetWidth > source.offsetWidth && n.offsetHeight > source.offsetHeight &&
                n.scrollWidth <= n.clientWidth + 1 && range.getClientRects().length === 1;
        })()"""), [True])
        self.model.invoke.assert_not_called()

    def test_bilingual_overlay_run_in_subscript_alignment_and_no_overlap(self):
        self.open_reader(extra_paragraphs=2)
        abstract = "摘要：多年冻土骤融加速了土壤碳释放。我们在十个地点采集土样，测定了不同培养条件下的 CO₂ 排放量。"

        def reply(messages):
            rows = json.loads(messages[-1].content)
            return json.dumps({"blocks": [
                {"id": row["id"],
                 "translation": abstract if row["text"].startswith(SAMPLE) else LAYOUT_ZH[row["kind"]]}
                for row in rows
            ]})

        self.model.invoke.side_effect = reply
        self.click('[data-pdf-mode="bilingual"]')
        selector = '.lib-pdf-pane:last-child .lib-pdf-slot[data-page="1"] .lib-pdf-trans-block'
        self.wait(f"document.querySelectorAll({selector!r}).length === 8 && !$('library-pdf-translate').disabled")
        paragraphs = selector + '[data-kind="paragraph"]'
        alignments = self.values(paragraphs, "getComputedStyle(n).textAlign")
        self.assertEqual(len(alignments), 4)
        for align in alignments:
            self.assertIn(align, ("left", "justify"))
        self.assertEqual(self.values(paragraphs + " strong.lib-pdf-runin"), ["摘要："])
        self.assertEqual(self.values(paragraphs + " sub", "[n.previousSibling.textContent.slice(-2), n.textContent]"),
                         [["CO", "2"]])
        self.assertIn(abstract.replace("₂", "2"), self.values(paragraphs))
        self.assertEqual(self.values(paragraphs, "n.scrollHeight <= n.clientHeight + 2"), [True] * 4)

        self.assert_no_overlay_overlap(selector)

    def assert_no_overlay_overlap(self, selector):
        # Parallel columns can share a y range. Compare every pair sharing horizontal space.
        boxes = self.values(selector, """(() => {
            const {left, right, top, bottom} = n.getBoundingClientRect();
            return [n.dataset.block, left, right, top, bottom];
        })()""")
        for i, (block, left, right, top, bottom) in enumerate(boxes):
            self.assertLess(left, right, block)
            self.assertLess(top, bottom, block)
            for other, x1, x2, y1, y2 in boxes[:i]:
                if max(left, x1) < min(right, x2):
                    self.assertLessEqual(min(bottom, y2), max(top, y1), (block, other))

    def test_reader_selection_context_figures_and_qa_evidence(self):
        self.open_reader()
        self.model.invoke.side_effect = ["土壤样品", "土壤样品指采集的土壤。", FIGURE_ZH, "排放下降 23% [第2页]"]
        self.select_pdf_text("soil samples")
        self.click('#library-selection-popover [title="上下文翻译"]')
        self.wait("!$('library-pdf-side').hidden && $('library-pdf-results').textContent.includes('已结合上下文') && "
                  "$('library-pdf-results').textContent.includes('土壤样品')")
        prompt = self.model.invoke.call_args.args[0][-1].content
        self.assertIn(PDFJS_CONTEXT_START, prompt)
        self.assertIn("<selection>\nsoil samples\n</selection>", prompt)
        self.click('#library-selection-popover [title="语境解释"]')
        self.wait("$('library-pdf-results').textContent.includes('土壤样品指采集的土壤')")
        self.assertIn("解释选文", self.model.invoke.call_args.args[0][-1].content)
        self.click("#library-pdf-figures")
        self.wait(f"$('library-pdf-results').textContent.includes({FIGURE_ZH!r})")
        text, image = self.model.invoke.call_args.args[0][-1].content
        self.assertIn(CAPTION, text["text"])
        self.assertIn(TABLE, text["text"])
        page = self.success(self.window.library.getPdfPage(self.attachment["id"], 1, True))
        self.assertTrue(page["image_data_url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(image["image_url"]["url"], page["image_data_url"])
        self.assert_vector_page()
        self.click("#library-pdf-back")
        self.wait("$('library-reader-view').hidden && !$('library-list-view').hidden")
        self.click("#library-rows .lib-paper")
        self.click("#library-qa-tab")
        self.wait("!$('library-qa-pane').hidden && !$('library-qa-submit').disabled")
        self.js("$('library-qa-question').value = '甲烷排放变化？'")
        self.click("#library-qa-submit")
        self.wait("document.querySelector('#library-qa-messages .lib-evidence .lib-type')")
        self.assertEqual(self.values("#library-qa-messages .lib-answer p"), ["排放下降 23% 第2页"])
        self.assertEqual(self.values("#library-qa-messages .lib-answer button.lib-page-chip"), ["第2页"])
        self.assertEqual(self.values("#library-qa-messages .lib-evidence .lib-type"), ["soil.pdf · 第 1, 2 页"])
        self.assertEqual(self.model.invoke.call_count, 4)

    def edit_highlight(self, color):
        # The ink is pointer-transparent. Dispatch at its center through the reader's actual hit test.
        self.js(f"""(() => {{
            const bar = document.querySelector('.lib-pdf-mark[data-color="{color}"]');
            const box = bar.getBoundingClientRect();
            const clientX = box.left + box.width / 2, clientY = box.top + box.height / 2;
            document.elementFromPoint(clientX, clientY).dispatchEvent(
                new MouseEvent('click', {{bubbles: true, clientX, clientY}}));
        }})()""")
        self.wait("!$('library-selection-popover').hidden && $('library-selection-popover').querySelector('textarea')")

    def test_translated_selection_marks_original_sentence_and_reflows(self):
        self.start_reader_window()
        source = "Frozen soils store carbon. Thaw releases carbon (Mu et al., 2020)."
        zh = "冻土储存碳。融化会释放碳（Mu et al., 2020）。"
        with open_library_store(self.window.bridge.root) as store:
            _, att = add_pdf(store, pages=(source,))
            layout = pdf_layout.extract_pdf_page_layout(att["file_path"], 1, include_image=False)
            store.save_pdf_translation(att["id"], 1, source_hash=layout["source_hash"],
                                       source_text=layout["raw_text"], translated_text=zh,
                                       blocks=[dict(layout["blocks"][0], translation=zh)])
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-title .lib-arrow")
        self.click("#library-rows .lib-attachment .lib-read")
        self.wait("$('library-pdf-translate').textContent === '重翻本页'")
        self.click('[data-pdf-mode="bilingual"]')
        self.wait("document.querySelector('.lib-pdf-trans-block')")
        self.js("""(() => {
            const n = document.querySelector('.lib-pdf-trans-block'), t = n.firstChild;
            n.dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
            getSelection().setBaseAndExtent(t, 6, t, 12);
            n.dispatchEvent(new MouseEvent('mouseup', {bubbles:true}));
        })()""")
        self.click('#library-selection-popover .lib-swatch[data-color="yellow"]')
        self.wait("document.querySelectorAll('.lib-pdf-pane .lib-pdf-mark').length === 2")
        with open_library_store(self.window.bridge.root) as store:
            mark, = store.list_pdf_annotations(att["id"])
        self.assertEqual(mark["quote_text"], source.split(". ", 1)[1])
        self.assertEqual(mark["translation"]["quote"], "融化会释放碳")
        self.assertGreater(mark["rects"][0]["x"], layout["blocks"][0]["x"])
        self.click('[data-pdf-mode="translated"]')
        self.wait("document.querySelectorAll('.lib-pdf-pane .lib-pdf-mark').length === 1")
        self.assertEqual(self.values(".lib-pdf-mark", "n.dataset.annotation"), [mark["id"]])

    def test_reader_five_highlights_edit_recolor_delete_jump_and_export(self):
        self.open_reader()
        clipboard = self.enterContext(patch.object(self.window.bridge, "clipboard_writer", return_value=True))
        quotes = dict(yellow=SAMPLE, green=WEIGH, blue=LABEL, pink=CAPTION, purple=CONTROL)
        ranges = {}
        for color, quote in quotes.items():
            self.select_pdf_text(quote)
            ranges[color] = json.loads(self.js("""(() => {
                const range = getSelection().getRangeAt(0), r = range.getBoundingClientRect();
                const p = range.startContainer.parentElement.closest('.lib-pdf-stage').getBoundingClientRect();
                return JSON.stringify([(r.x-p.x)/p.width, (r.y-p.y)/p.height, r.width/p.width, r.height/p.height]);
            })()"""))
            self.click(f'#library-selection-popover .lib-swatch[data-color="{color}"]')
            self.wait(f"$('library-selection-popover').hidden && document.querySelector('.lib-pdf-mark[data-color={color}]')")
        self.assertCountEqual(self.values(".lib-pdf-mark", "n.dataset.color"), quotes.keys())
        self.assertEqual(len(set(self.values(".lib-pdf-mark", "getComputedStyle(n).backgroundColor"))), 5)
        # Inspect composited pixels, not the unblended white PDF.js backing buffer.
        blank = self.reader_point(".lib-pdf-canvas", .45, .05)
        rects = self.values(".lib-pdf-mark", """(() => {
            const r = n.getBoundingClientRect();
            return [n.dataset.color, r.left + 4, r.right - 4, r.top + r.height / 2];
        })()""")
        for theme, paper in (("sepia", "#f6eedc"), ("green", "#e6f0e4"), ("gray", "#e9edf2")):
            self.choose_paper(theme)
            self.assertEqual(self.values(".lib-pdf-mark", "getComputedStyle(n).mixBlendMode"), ["multiply"] * 5)
            deadline = time.monotonic() + 5
            while True:
                QTest.qWait(50)
                image = self.window.view.grab().toImage()
                scale = image.devicePixelRatio()
                bg = image.pixelColor(blank * scale)
                if bg.name() == paper or time.monotonic() >= deadline:
                    break
            self.assertEqual(bg.name(), paper)
            colors = set()
            for color, left, right, y in rects:
                # The brightest pixel between glyphs gives the unobscured highlighter color.
                rgb = max(image.pixelColor(x, round(y * scale)).getRgb()[:3]
                          for x in range(round(left * scale), round(right * scale)))
                self.assertGreater(max(b - c for b, c in zip(bg.getRgb(), rgb)), 50, (theme, color, rgb))
                colors.add(rgb)
            self.assertEqual(len(colors), 5)
        self.choose_paper("white")
        aid = self.attachment["id"]
        marks = self.success(self.window.library.listPdfAnnotations(aid, 1))["annotations"]
        self.assertEqual({m["color"]: m["quote_text"] for m in marks}, quotes)
        # TextLayer and Qt extract different text orders. The native range's
        # normalized rectangle is the PDF.js anchor, not a Qt raw-text offset.
        for mark in marks:
            rect, = mark["rects"]
            for key, expected in zip(("x", "y", "w", "h"), ranges[mark["color"]], strict=True):
                self.assertAlmostEqual(rect[key], expected, delta=.0001)
        self.edit_highlight("yellow")
        self.js("$('library-selection-popover').querySelector('textarea').value = '核对采样地点'")
        self.click("#library-selection-popover .lib-primary")
        self.wait("document.querySelector('.lib-pdf-mark.has-note[data-color=yellow]')")
        self.edit_highlight("yellow")
        self.assertEqual(self.values("#library-selection-popover textarea", "n.value"), ["核对采样地点"])
        self.click("#library-selection-popover .lib-swatch[data-color=blue]")
        self.wait("document.querySelector('.lib-pdf-mark.has-note[data-color=blue]')")
        self.edit_highlight("pink")
        self.click("#library-selection-popover .lib-danger")
        self.wait("document.querySelectorAll('.lib-pdf-mark').length === 4")
        self.click("#library-pdf-next")
        self.wait("""$('library-pdf-page').value === '2' &&
                  document.querySelector('.lib-pdf-slot[data-page="2"] .textLayer.lib-pdf-text span')?.getBoundingClientRect().top <
                  document.querySelector('.lib-pdf-pane').getBoundingClientRect().bottom - 100""")
        self.select_pdf_text(PAGE_TWO)
        self.click("#library-selection-popover .lib-swatch[data-color=green]")
        self.wait("""document.querySelector('.lib-pdf-slot[data-page="2"] .lib-pdf-mark[data-color=green]')""")
        self.click("#library-pdf-side-toggle")
        self.click('[data-reader-tab="notes"]')
        self.wait("document.querySelectorAll('.lib-note-entry').length === 5")
        self.assertEqual(self.values(".lib-note-entry strong"), ["核对采样地点"])
        self.click(".lib-note-entry:has(strong)")
        self.wait("$('library-pdf-page').value === '1' && document.querySelector('.lib-pdf-mark.has-note.is-flashing')")
        self.click("#library-notes-export")
        self.wait("$('library-pdf-status').textContent.includes('已复制 5 条标注')")
        clipboard.assert_called_once()
        markdown = clipboard.call_args.args[0]
        first, second = markdown.split("## 第 2 页")
        self.assertIn("## 第 1 页", first)
        self.assertIn(f"> {SAMPLE} [蓝]\n\n- 批注：核对采样地点", first)
        self.assertNotIn(CAPTION, markdown)
        self.assertIn(f"> {PAGE_TWO} [绿]", second)

    def test_left_sidebar_library_workspace_and_project_mode_restoration(self):
        self.start_window()
        with open_library_store(self.window.bridge.root) as store:
            store.create_collection("土壤")
            store.upsert_source("zotero_local", "Zotero 试验库")
            store.upsert_source("endnote_local", "EndNote 试验库")
        self.assertFalse(self.js("!!$('writing-rail').querySelector('#writing-library-toggle')"))
        projects = ("$('library-sidebar-pane').hidden && $('writing-library-panel').hidden && "
                    "$('history').clientWidth > 0 && document.querySelector('.chat-column').clientWidth > 0")
        self.wait(projects)
        self.click("#writing-library-toggle")
        library = ("$('writing-library-toggle').ariaPressed === 'true' && "
                   "document.querySelector('aside.sidebar #library-sidebar-pane #library-tree').clientWidth > 0 && "
                   "$('writing-library-panel').clientWidth > 0 && !$('history').clientWidth && "
                   "!document.querySelector('.chat-column').clientWidth && !$('writing-right-sidebar').clientWidth")
        self.wait(library)
        self.wait("document.querySelectorAll('#library-sources .lib-tree-entry').length === 2")
        self.assertEqual(self.js("$('writing-library-panel').offsetWidth"),
                         self.js("document.querySelector('.workspace-body').clientWidth"))
        self.assertIn("我的文库", self.values("#library-views .lib-tree-entry", "n.title"))
        self.assertEqual(self.values("#library-folders .lib-tree-entry", "n.title"), ["土壤"])
        self.assertCountEqual(self.values("#library-sources .lib-tree-entry", "n.title"),
                              ["Zotero 试验库", "EndNote 试验库"])
        self.click("#writing-projects-tab")
        self.wait(projects)
        self.assertEqual(self.js("$('writing-projects-tab').ariaPressed"), "true")
        self.click("#writing-library-toggle")
        self.wait(library)
        self.window.bridge.setWritingTrack("novel")
        self.wait("window.fireflyUIState.writing_track === 'novel' && $('writing-sidebar-switch').hidden && " + projects)
        self.window.bridge.setWritingTrack("academic")
        self.click("#writing-library-toggle")
        self.wait(library)
        self.window.bridge.switchMode("code")
        self.wait("document.body.dataset.appMode === 'code' && $('writing-sidebar-switch').hidden && " + projects)

    def test_endnote_sync_dialog_batch_actions_and_add_push_are_offline(self):
        self.start_window()
        launcher = Mock(return_value=True)
        self.window.library._endnote_launcher = launcher
        with open_library_store(self.window.bridge.root) as store:
            source = store.upsert_source(
                "endnote_local", "EndNote 离线库", str(self.root / "Offline.enl"),
            )
            source_id = source["id"]
            local_group = store.create_collection("本地分组")
            add_item = store.add_item(
                "新增条目", authors=["Ada Lovelace"], source_id=source_id, external_key="add",
            )
            move_item = store.add_item(
                "改分组条目", source_id=source_id, external_key="move",
            )
            trash_item = store.add_item(
                "删除条目", source_id=source_id, external_key="trash",
            )
            store.record_endnote_add(add_item["id"])
            store.set_item_collections(move_item["id"], [local_group["id"]])
            store.trash_item(trash_item["id"])

        self.click("#writing-library-toggle")
        self.wait("document.querySelector('.lib-endnote-pending-btn')")
        self.assertEqual(self.values(".lib-endnote-pending-btn", "n.textContent"), ["待同步到 EndNote (3)"])
        self.click(".lib-endnote-pending-btn")
        self.wait("$('library-endnote-sync-dialog').open")
        self.wait("document.querySelectorAll('#library-endnote-queue-list .lib-endnote-entry').length === 3")
        self.assertEqual(self.values("#library-endnote-queue-list .lib-endnote-entry h3"),
                         ["删除条目", "改分组条目", "新增条目"])
        self.assertEqual(self.values("#library-endnote-queue-list .lib-endnote-badge"),
                         ["删除", "改分组", "新增"])

        self.click("#library-endnote-push-all")
        self.wait("document.querySelectorAll('#library-endnote-queue-list .lib-endnote-entry').length === 2")
        self.assertEqual(launcher.call_count, 1)
        self.assertTrue(Path(launcher.call_args.args[1]).is_file())

        self.js("""window.copiedEndnoteGuide = "";
            Object.defineProperty(navigator, "clipboard", {
                configurable: true, value: {writeText: async value => { window.copiedEndnoteGuide = value; }}
            });""")
        self.click("#library-endnote-export-guide")
        self.wait("window.copiedEndnoteGuide.includes('改分组条目')")
        self.click("#library-endnote-queue-list .lib-endnote-entry .lib-danger")
        self.wait("document.querySelectorAll('#library-endnote-queue-list .lib-endnote-entry').length === 1")

        self.click("#library-endnote-sync-dialog [data-lib-close]")
        self.wait("!$('library-endnote-sync-dialog').open")
        self.click("#library-select-all")
        self.wait("!$('library-selection-bar').hidden")
        self.assertTrue(self.js("!$('library-selection-move').hidden"))
        self.assertTrue(self.js("!$('library-selection-push-endnote').hidden"))
        self.click("#library-selection-move")
        self.wait("$('library-collection-dialog').open")
        self.assertTrue(self.js("Boolean(document.querySelector('#library-collection-choices input'))"))
        self.click("#library-collection-dialog [data-lib-close]")
        self.click("#library-selection-push-endnote")
        self.wait("!$('library-selection-push-endnote').disabled")
        self.assertGreaterEqual(launcher.call_count, 2)

        self.click("#writing-library-add")
        self.wait("!$('library-add-push-endnote-wrap').hidden")
        self.click("#library-add-push-endnote")
        self.assertTrue(self.js("$('library-add-push-endnote').checked"))
        self.click("#library-add-dialog [data-lib-close]")
        self.assertEqual(self.js("JSON.stringify(window.cspViolations)"), "[]")

    def test_webchannel_zotero_rows_and_attachments(self):
        self.start_window()
        self.click("#writing-library-toggle")
        self.wait("!$('library-empty').hidden && $('library-empty').textContent.includes('还没有文献')")
        root, _, pdf = self.zotero()
        # Connect after opening: the real changed signal must refresh the live panel.
        result = self.success(self.window.library.connectSource(json.dumps({
            "source_type": "zotero_local", "name": "Zotero 试验库", "location": str(root),
        })))
        self.assertEqual(result["sync"]["total_items"], 1)
        self.wait("$('writing-library-badge').textContent === '1' && $('library-rows').children.length === 1")
        self.wait("$('library-tree').clientWidth > 0")
        self.assertEqual(self.values("#library-sources .lib-tree-entry", "n.title"), ["Zotero 试验库", "土壤", "冻土"])
        self.click('#library-sources [title="冻土"]')
        self.wait("$('writing-library-count').textContent === '冻土 · 1 篇'")
        self.assertEqual(self.js("document.querySelector('.lib-paper').textContent"), TITLE)
        self.assertFalse(self.js("Boolean($('library-rows').querySelector('flux'))"))
        self.assertEqual(self.js("document.querySelector('.lib-zh').textContent"), TRANSLATION)
        self.assertEqual(self.values(".lib-authors span"), ["一作 Yi Li", "通讯 * Mei Wang"])
        self.assertIn("Biogeosciences", self.js("document.querySelector('.lib-journal').textContent"))
        self.assertEqual(self.values(".lib-journal .lib-pills span"), ["IF 3.7", "SCI Q2", CAS])
        colors = self.values(".lib-journal .lib-pills span", "getComputedStyle(n).backgroundColor")
        self.assertEqual(len(set(colors)), 3)
        self.assertNotIn("rgba(0, 0, 0, 0)", colors)
        self.click("#library-rows .lib-title .lib-arrow")
        self.wait("document.querySelector('.lib-item + .lib-attachment .lib-file-name')?.textContent.includes('paper.pdf')")
        self.assertEqual(Path(self.js("document.querySelector('.lib-attachment .lib-file-name').title")), pdf)
        target = self.root / "另存的论文.pdf"
        original = pdf.read_bytes()
        with patch.object(window.QFileDialog, "getSaveFileName", return_value=(str(target), "")) as picker:
            QTest.mouseClick(self.window.view.focusProxy(), Qt.MouseButton.RightButton,
                             pos=self.reader_point(".lib-attachment .lib-file-name"))
            self.wait("document.querySelector('.firefly-context-menu-item')")
            self.assertEqual(self.values(".firefly-context-menu-item"), ["另存为…"])
            self.click(".firefly-context-menu-item")
            self.wait("$('writing-library-status').textContent.includes('另存的论文.pdf')")
            self.assertEqual(picker.call_args.args[2], "paper.pdf")
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(pdf.read_bytes(), original)
        self.click("#library-rows .lib-title .lib-arrow")
        self.wait("!document.querySelector('.lib-attachment')")

    def test_manual_entry_add_edit_translation_trash_and_restore(self):
        self.start_window()
        self.click("#writing-library-toggle")
        self.click("#writing-library-add")
        self.js("$('library-manual').elements.title.value = 'Frozen soil'")
        self.click('#library-manual [type="submit"]')
        self.wait("!$('library-add-dialog').open && document.querySelector('.lib-paper')?.textContent === 'Frozen soil'")
        self.click("#library-rows .lib-zh button")
        self.wait("!$('library-inspector').hidden")
        for value in ("冻土", "冻土演变"):
            self.js(f"""(() => {{
                const input = $('library-edit-form').elements.title_zh;
                input.value = {value!r};
                input.dispatchEvent(new Event('input', {{bubbles: true}}));
            }})()""")
            self.click('#library-edit-form [type="submit"]')
            self.wait(f"document.querySelector('.lib-zh')?.textContent === {value!r}")
            paper, = self.success(self.window.library.libraryState())["items"]
            self.assertFields(paper, title="Frozen soil", title_zh=value)
        self.click('#library-rows [aria-label="移入回收站"]')
        self.wait("!$('library-rows').childElementCount && $('writing-library-badge').hidden")
        self.click('#library-views [title="回收站"]')
        self.wait("document.querySelector('.lib-zh')?.textContent === '冻土演变'")
        self.click('#library-rows [aria-label="恢复"]')
        self.wait("$('library-empty').textContent === '回收站为空' && !$('library-empty').hidden")
        self.click('#library-views [title="我的文库"]')
        self.wait("document.querySelector('.lib-paper')?.textContent === 'Frozen soil'")
        self.assertEqual(self.success(self.window.library.libraryState())["counts"]["trash"], 0)
