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
