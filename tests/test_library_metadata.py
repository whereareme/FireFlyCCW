import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtWidgets import QApplication

from fireflyccw.writing import library_ai, library_metadata
from fireflyccw.writing.library_bridge import LibraryBridge
from fireflyccw.writing.library_store import open_library_store
from tests.test_paper_fulltext import make_pdf


def test_unlabelled_abstract_requires_distinct_lead_and_two_columns():
    lead = dict(kind="paragraph", text="Study findings. " * 30 + "End.", x=.36, y=.3, w=.55, h=.25,
                font_size_norm=.013)
    body = dict(lead, y=.6, w=.43, font_size_norm=.01)
    blocks = [lead, dict(body, x=.06), dict(body, x=.51)]
    assert library_metadata._lead_abstract(blocks) == lead["text"]
    lead["font_size_norm"] = .01
    assert not library_metadata._lead_abstract(blocks)


def test_numbered_abstract_excludes_keywords_footer_and_references():
    fields = library_metadata.front_matter([
        "https://doi.org/10.1000/test.\n11 ABSTRACT\n12 Local per\ufffemafrost observations\n"
        "13 support this conclusion.\n14 \n15 \navailable under a CC-BY 4.0 International license.\n",
        "Keywords: moisture; soil\n1. Introduction\nText\nReferences\nDOI: 10.1111/other",
    ])
    assert fields == {"abstract": "Local permafrost observations support this conclusion.",
                      "tags": ["moisture", "soil"], "doi": "10.1000/test"}
    model = Mock()
    assert library_ai.translate_item_metadata(
        model, {"title": "No abstract"}, translate_title=False, generate_summary=True) == {}
    model.invoke.assert_not_called()


def test_metadata_resync_keeps_filled_fields_and_manual_edits(tmp_path, monkeypatch):
    with open_library_store(tmp_path) as store:
        key = store.upsert_source("endnote_local", "Files")["id"]
        records = [{"external_key": "1", "title": "Test study", "abstract": "", "doi": "10.1000/test"}]
        store.sync_external_snapshot(key, collections=[], items=records)
        item = store.list_items()[0]

        def lookup(*args, **kwargs):
            store.update_item(item["id"], journal="Manual journal")
            return {"doi": "10.1000/test", "journal": "Online journal", "abstract": "Study abstract"}

        monkeypatch.setattr(library_metadata, "lookup_reference_metadata", lookup)
        changed, failed = library_metadata.fill_missing(store, item, threading.Event(), online=True)
        assert changed == ["abstract"] and not failed
        store.sync_external_snapshot(key, collections=[], items=records)
        result = store.get_item(item["id"])
        assert result["journal"] == "Manual journal"
        assert result["abstract"] == "Study abstract"
        assert result["metadata_sources"] == {"abstract": "在线检索"}
        store.update_item(item["id"], abstract="Edited")
        store.sync_external_snapshot(key, collections=[], items=records)
        assert store.get_item(item["id"])["abstract"] == "Edited"


def test_import_enriches_pdf_in_background_and_manual_repeat_is_idempotent(tmp_path):
    app = QApplication.instance() or QApplication([])
    bridge = LibraryBridge(SimpleNamespace(root=tmp_path))
    events = []
    bridge.aiProgress.connect(lambda raw: events.append(json.loads(raw)))
    pdf = tmp_path / "study.pdf"
    abstract = "Our field study documents local changes in soil moisture."
    pdf.write_bytes(make_pdf("Abstract: " + abstract, "Keywords: water; soil"))

    def finish():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            if events and events[-1]["status"] in ("done", "error"):
                return events.pop()
            time.sleep(.01)
        raise AssertionError(events)

    try:
        item = json.loads(bridge.importFile(str(pdf), ""))["items"][0]
        assert finish()["updated"] == 1
        with open_library_store(tmp_path) as store:
            updated = store.get_item(item["id"])
            assert updated["abstract"] == abstract and updated["tags"] == ["water", "soil"]
            assert updated["metadata_sources"] == {"abstract": "PDF", "tags": "PDF"}
        bridge.enrichMetadata(json.dumps([item["id"]]), False)
        assert finish()["updated"] == 0
    finally:
        bridge.stop_tasks()


def test_manuscript_draft_extracts_title_journal_authors_and_survives_resync(tmp_path):
    page1 = (
        "Catena\n"
        "Retrogressive thaw slumps increase the frequency of high N₂O\n"
        "emission events in alpine permafrost soils on the Tibetan Plateau\n"
        "\u200b\n"
        "--Manuscript Draft--\n"
        "Manuscript Number: CATENA43901\n"
        "Article Type: Research Paper\n"
        "Keywords: Retrogressive thaw slump; Permafrost; Nitrous oxide\n"
        "Abstract: Retrogressive thaw slumps redistribute soil and vegetation across permafrost hillslopes.\n"
        "Powered by Editorial Manager® and ProduXion Manager® from Aries Systems Corporation"
    )
    page2 = "Highlights\n• Thaw slumps increase local high N₂O events."
    page3 = (
        "1\n"
        "1 Retrogressive thaw slumps increase the frequency of high N₂O\n"
        "2 emission events in alpine permafrost soils on the Tibetan Plateau\n"
        "Ziteng Fua,b, Xinyu Mena,c, Qingbai Wua,b,c, Guanli Jianga,b,c,d,* 4\n"
        "a 5 State Key Laboratory of Cryospheric Science, Chinese Academy of Sciences, China\n"
        "b University of Chinese Academy of Sciences, China\n"
        "c National Observation Station, China\n"
        "d Field Research Station, China\n"
    )
    fields = library_metadata.front_matter([page1, page2, page3], extract_header=True)
    assert fields["title"] == (
        "Retrogressive thaw slumps increase the frequency of high N₂O "
        "emission events in alpine permafrost soils on the Tibetan Plateau"
    )
    assert fields["journal"] == "Catena"
    assert fields["item_type"] == "manuscript"
    assert fields["authors"] == ["Ziteng Fu", "Xinyu Men", "Qingbai Wu", "Guanli Jiang"]
    assert fields["corresponding_author"] == "Guanli Jiang"
    assert "CATENA43901" in fields["extra"]
    assert fields["tags"] == ["Retrogressive thaw slump", "Permafrost", "Nitrous oxide"]

    pdf_page1 = (
        "Catena\n"
        "Retrogressive thaw slumps increase the frequency of high N2O\n"
        "emission events in alpine permafrost soils on the Tibetan Plateau\n"
        "--Manuscript Draft--\n"
        "Manuscript Number: CATENA43901\n"
        "Article Type: Research Paper\n"
        "Keywords: Retrogressive thaw slump; Permafrost; Nitrous oxide\n"
        "Abstract: Retrogressive thaw slumps redistribute soil and vegetation across permafrost hillslopes.\n"
        "Powered by Editorial Manager and ProduXion Manager from Aries Systems Corporation"
    )
    pdf_page2 = "Highlights\n- Thaw slumps increase local high N2O events."
    pdf_page3 = page3.replace("N₂O", "N2O")
    pdf = tmp_path / "CATENA43901.pdf"
    pdf.write_bytes(make_pdf(pdf_page1, pdf_page2, pdf_page3))
    with open_library_store(tmp_path) as store:
        source_id = store.upsert_source("endnote_local", "EndNote")["id"]
        snapshot = [{
            "external_key": "ms-1", "title": "<CATENA43901.pdf>", "title_zh": "<CATENA43901.pdf>",
            "attachments": [{"file_path": str(pdf), "filename": "CATENA43901.pdf", "mime_type": "application/pdf"}],
        }]
        store.sync_external_snapshot(source_id, collections=[], items=snapshot)
        item = store.list_items()[0]
        changed, failed = library_metadata.fill_missing(store, item, threading.Event(), online=False)
        assert not failed
        assert {"title", "journal", "authors", "item_type", "abstract", "tags"} <= set(changed)
        enriched = store.get_item(item["id"])
        assert enriched["title"].startswith("Retrogressive thaw slumps increase")
        assert enriched["title_zh"] == ""  # placeholder title_zh cleared
        assert enriched["journal"] == "Catena"
        assert enriched["item_type"] == "manuscript"
        assert enriched["first_author"] == "Ziteng Fu"
        assert enriched["corresponding_author"] == "Guanli Jiang"

        # Re-syncing EndNote with the old placeholder title must not revert enriched fields.
        store.sync_external_snapshot(source_id, collections=[], items=snapshot)
        after_sync = store.get_item(item["id"])
        assert after_sync["title"] == enriched["title"]
        assert after_sync["item_type"] == "manuscript"
        assert after_sync["journal"] == "Catena"
        assert store.list_items(item_type="in_review")[0]["id"] == item["id"]


def test_preprint_doi_title_and_auto_enrich_incomplete(tmp_path):
    app = QApplication.instance() or QApplication([])
    page1 = (
        "1\n"
        "1 Immediate methane and carbon dioxide release from exposed permafrost\n"
        "2 at an active retrogressive thaw slump in the Canadian Arctic\n"
        "Lexi Joycea\n, Laura L. Laphamb\n"
        "a 5 School of Environmental Sciences, University of Guelph, Canada\n"
        "b 6 Chesapeake Biological Laboratory, USA\n"
        "11 Abstract\n"
        "12 The Arctic is warming rapidly, causing permafrost thaw and greenhouse gas release.\n"
        "bioRxiv preprint doi: https://doi.org/10.64898/2026.06.17.732964; this version posted June 19, 2026.\n"
    )
    pdf = tmp_path / "preprint.pdf"
    pdf.write_bytes(make_pdf(page1))
    with open_library_store(tmp_path) as store:
        item = store.add_item(
            "10.64898/2026.06.17.732964",
            title_zh="加拿大北极地区活动热融滑塌处裸露多年冻土的甲烷和二氧化碳即时释放",
            authors=["Joyce, Lexi", "Lapham, Laura L."],
            doi="10.64898/2026.06.17.732964",
        )
        store.add_attachment(item["id"], str(pdf), copy_file=False, mime_type="application/pdf")

    bridge = LibraryBridge(SimpleNamespace(root=tmp_path))
    events = []
    bridge.aiProgress.connect(lambda raw: events.append(json.loads(raw)))
    try:
        ack = json.loads(bridge.enrichIncompleteItems())
        assert ack["ok"] and ack["started"] and ack["count"] == 1
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            if events and events[-1]["status"] in ("done", "error"):
                break
            time.sleep(.01)
        assert events and events[-1]["status"] == "done" and events[-1]["updated"] == 1
        with open_library_store(tmp_path) as store:
            updated = store.get_item(item["id"])
            assert updated["title"] == (
                "Immediate methane and carbon dioxide release from exposed permafrost "
                "at an active retrogressive thaw slump in the Canadian Arctic"
            )
            assert updated["title_zh"].startswith("加拿大北极地区")  # valid title_zh preserved
            assert updated["journal"] == "bioRxiv"
            assert updated["item_type"] == "preprint"
            assert updated["year"] == 2026
            assert updated["authors"] == ["Joyce, Lexi", "Lapham, Laura L."]
        # Second call in same session skips already-processed items.
        again = json.loads(bridge.enrichIncompleteItems())
        assert again["ok"] and not again["started"]
    finally:
        bridge.stop_tasks()
