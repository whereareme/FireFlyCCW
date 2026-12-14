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
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from fireflyccw import thinking
from fireflyccw.api_profiles import ApiProfiles
from fireflyccw.conversation import window
from fireflyccw.conversation.store import ConversationStore
from fireflyccw.smoke import OfflineModel
from fireflyccw.writing import (
    journal_metrics, library_ai, library_bridge, library_connectors as connectors, literature, pdf_layout,
)
from fireflyccw.writing.journal_metrics import (
    BUILTIN_JOURNALS, clean_scientific_markup, extract_author_roles, lookup_journal_metrics, parse_metrics_from_text,
)
from fireflyccw.writing.library_store import open_library_store
from fireflyccw.writing.library_tools import library_tools
from tests.test_code_ui import ConsolePage
from tests.test_memory_bridge_and_ui import Page
from tests.test_paper_fulltext import make_pdf


WEB = Path(window.__file__).parent / "web"
DOI = "10.1234/soil.42"
TITLE = "Permafrost & carbon <flux>"
TRANSLATION = "多年冻土碳通量"
CAS = "中科院 环境科学与生态学3区"
METRICS = {"impact_factor": "3.7", "jcr_quartile": "SCI Q2", "cas_partition": CAS}
KEY = "offlineZoteroTestKey42"
CUSTOM = {"mode": "custom", "profile_id": "local", "model": "translator", "overwrite_zotero_zh": False}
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
CONTROL = "The controls showed no change."
LAYOUT_ZH = {
    "heading": "方法", "paragraph": "采样记录", "table": "表 1. 各站点碳含量",
    "figure_caption": "图 1. 月碳通量", "figure_label": "土壤碳",
}
FIGURE_ZH = "图 1 展示了逐月碳通量。"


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


def layout_pdf(second_size=(612, 792), *, extra_paragraphs=0):
    """Positioned Type 1 text, independent of installed fonts."""
    pages = [
        [(40, 22, HEADER), (40, 65, "Methods"), (40, 90, SAMPLE), (40, 104, WEIGH),
         (40, 146, TABLE), (40, 160, "North 12 mg    South 15 mg"),
         (340, 78, LABEL), (340, 116, CAPTION), (340, 176, CONTROL)],
        [(40, 65, "Results"), (40, 90, PAGE_TWO), (40, 126, CONTROL),
         (340, 78, "Discussion"), (340, 116, "The ice melted."), (340, 152, "The soil dried.")],
    ]
    # Space independent paragraphs below the two columns to force multiple layout requests.
    pages[0].extend((40, 205 + 29 * i, f"Additional soil observation {i}.") for i in range(extra_paragraphs))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for lines, (width, height) in zip(pages, [(612, 792), second_size], strict=True):
        stream = "".join(f"BT /F1 10 Tf {x} {height-y} Td ({text}) Tj ET\n" for x, y, text in lines).encode("ascii")
        objects.extend([
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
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


def add_layout_pdf(store, *, extra_paragraphs=0):
    path = store.library_dir / "soil.pdf"
    path.write_bytes(layout_pdf(extra_paragraphs=extra_paragraphs))
    item = store.add_item("Soil study")
    return store.add_attachment(item["id"], str(path), copy_file=False)


def layout_reply(messages):
    # Deliberately return IDs out of order to exercise placement by ID.
    rows = json.loads(messages[-1].content)
    return json.dumps({"blocks": [{"id": r["id"], "translation": LAYOUT_ZH[r["kind"]]}
                                  for r in reversed(rows)]})


def response(data, *, total=None):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    stream = io.BytesIO(body)
    stream.headers = {} if total is None else {"Total-Results": str(total)}
    return stream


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
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        # Local reads otherwise consult the real desktop profile for linked-file paths.
        self.enterContext(patch.object(connectors, "_zotero_profiles", return_value=()))
        self.enterContext(patch.object(library_bridge, "detect_all_managers", return_value={}))
        for module in (journal_metrics, connectors, literature):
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


class LiteratureLibraryStoreTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.store = self.enterContext(open_library_store(self.root))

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
        for bad in ([], {"mode": "other"}, {"profile_id": 12}, {"model": "a\nb"}, {"overwrite_zotero_zh": 1}):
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


class PdfLayoutTests(QtLibraryTest):
    def setUp(self):
        super().setUp()
        self.path = self.root / "columns.pdf"
        self.path.write_bytes(layout_pdf())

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
        self.assertRegex(page["source_hash"], r"^v2:[0-9a-f]{24}$")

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
        self.model.invoke.assert_called_once()
        events.clear()
        resumed = library_ai.batch_translate_pdf_pages(*args, on_progress=events.append)
        self.assertFields(resumed, cancelled=False, translated=1, failed=0, cached=1, total=2, translated_pages=[1, 2])
        self.assertEqual(events, [
            dict(done=1, page_number=1, total=2, cached=1, translated=0, failed=0),
            dict(done=2, page_number=2, total=2, cached=1, translated=1, failed=0),
        ])
        self.assertEqual(self.model.invoke.call_count, 2)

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
        for action, instruction in [("translate", "精确翻译"), ("explain", "解释选文"), ("summary", "概括选文")]:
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


class LibraryBridgeAndToolsTests(QtLibraryTest):
    def setUp(self):
        super().setUp()
        projects = ConversationStore(self.root)
        self.addCleanup(projects.close)
        self.owner = SimpleNamespace(root=self.root, mode="writing", active_project=None, store=projects)
        self.open = Mock(return_value=True)
        self.reveal = Mock(return_value=True)
        self.bridge = library_bridge.LibraryBridge(self.owner, open_path=self.open, reveal_path=self.reveal)
        self.addCleanup(self.bridge.stop_tasks)
        self.events = []
        self.bridge.changed.connect(self.events.append)
        self.progress = []
        self.bridge.aiProgress.connect(lambda raw: self.progress.append(json.loads(raw)))

    def finish_task(self, raw, kind, status="done"):
        task_id = self.success(raw)["task_id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            QTest.qWait(10)
            for event in self.progress:
                if event["task_id"] == task_id and event["status"] not in ("progress", "delta", "partial"):
                    self.assertFields(event, kind=kind, status=status)
                    return event
        self.fail(f"No terminal aiProgress for {task_id}: {self.progress}")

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
        workspace.mkdir()
        project = bridge.store.create_project(name="论文", mode="writing", workspace_path=workspace)
        bridge.active_projects["writing"] = project["id"]
        bridge.switchMode("writing")
        bridge.newConversation()
        self.window.show()
        self.wait("window.fireflyUIState?.mode === 'writing' && !$('writing-library-toggle').hidden")
        self.wait("document.querySelector('aside.sidebar #writing-sidebar-switch #writing-library-toggle')"
                  "?.getClientRects().length > 0")
        self.js("""window.cspViolations = [];
            document.addEventListener('securitypolicyviolation',
                e => window.cspViolations.push(e.violatedDirective));""")

    def close_window(self):
        errors = self.page.console_errors
        violations = self.js("JSON.stringify(window.cspViolations || [])")
        self.window.shutdown()
        self.window.close()
        self.window.deleteLater()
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

    def prepare_reader(self, *, extra_paragraphs=0):
        self.start_window()
        bridge = self.window.bridge
        profiles = model_profiles(fast=True)
        self.enterContext(patch.dict(bridge.api_profiles.data, profiles.data))
        self.enterContext(patch.dict(bridge.api_profiles.data["selections"], writing=profiles._model_selection("writing")))
        self.model = Mock(model_name="writer")
        self.enterContext(patch.object(bridge, "model_factory", return_value=self.model))
        with open_library_store(self.window.bridge.root) as store:
            self.attachment = add_layout_pdf(store, extra_paragraphs=extra_paragraphs)
        self.click("#writing-library-toggle")
        self.click("#library-rows .lib-title .lib-arrow")

    def assert_vector_page(self, number=1, panes=1):
        selector = f'.lib-pdf-slot[data-page="{number}"] > .lib-pdf-stage > canvas.lib-pdf-canvas'
        # Resizing retains the previous buffer until the new render is complete.
        self.wait(f"document.querySelectorAll({selector!r}).length === {panes} && "
                  f"[...document.querySelectorAll({selector!r})].every(n => " + """{
            const box = n.getBoundingClientRect();
            const scale = Math.min(Math.max(Math.min(devicePixelRatio, 3), box.width < 1100 ? 2 : 1.5),
                                   4096 / Math.max(box.width, box.height));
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

    def open_reader(self, *, extra_paragraphs=0):
        self.prepare_reader(extra_paragraphs=extra_paragraphs)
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
        release.set()
        self.wait("""$('library-pdf-pages').textContent === '已译 1/2' && !$('library-pdf-translate').disabled &&
            $('library-pdf-translation-status').textContent === '' && document.querySelectorAll('.lib-pdf-trans-block').length === 7""")
        self.assertEqual([e["status"] for e in events], ["partial", "partial", "done"])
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
        self.wait("""$('library-selection-popover').querySelector('.lib-answer > div')?.textContent === '土壤' &&
                     $('library-pdf-results').querySelector('.lib-answer')?.textContent === '土壤'""")
        prompt = self.model.stream.call_args.args[0][-1].content
        self.assertIn(f"<context>\n{HEADER} Methods {SAMPLE} {WEIGH}", prompt)
        self.assertIn("</context>\n<selection>\nsoil samples\n</selection>", prompt)
        release.set()
        self.wait("""$('library-selection-popover').querySelector('.lib-answer > div p')?.textContent === '土壤样品' &&
                     $('library-pdf-results').querySelector('.lib-answer p')?.textContent === '土壤样品'""")
        self.model.stream.assert_called_once()
        self.model.invoke.assert_not_called()
        resolve.assert_not_called()
        self.assertEqual(self.js("window.getSelection().toString()"), "soil samples")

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
        self.assertTrue(self.js("""(() => {
            const [left, right] = document.querySelectorAll('.lib-pdf-pane');
            return [...right.querySelectorAll('.lib-pdf-trans-block')].every(block => {
                const page = block.closest('.lib-pdf-slot').dataset.page;
                const original = left.querySelector(`.lib-pdf-slot[data-page="${page}"] [data-block="${block.dataset.block}"]`);
                return block.offsetWidth && block.offsetHeight &&
                    ['offsetTop','offsetLeft','offsetWidth','offsetHeight'].every(k => block[k] === original[k]);
            });
        })()"""))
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

    def test_reader_selection_context_figures_and_qa_evidence(self):
        self.open_reader()
        self.model.invoke.side_effect = ["土壤样品", "土壤样品指采集的土壤。", FIGURE_ZH, "排放下降 23% [第2页]"]
        self.select_pdf_text("soil samples")
        self.click('#library-selection-popover [title="上下文翻译"]')
        self.wait("!$('library-pdf-side').hidden && $('library-pdf-results').textContent.includes('已结合上下文') && "
                  "$('library-pdf-results').textContent.includes('土壤样品')")
        prompt = self.model.invoke.call_args.args[0][-1].content
        self.assertIn(f"<context>\n{HEADER} Methods {SAMPLE} {WEIGH}", prompt)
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
        self.assertEqual(self.values("#library-qa-messages .lib-answer p"), ["排放下降 23% [第2页]"])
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
