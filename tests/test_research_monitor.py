from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fireflyccw.writing import research_monitor
from fireflyccw.writing.library_store import LiteratureLibraryStore


def _store(tmp):
    return LiteratureLibraryStore(Path(tmp) / "literature_library")


def test_scan_expands_topic_persists_incremental_state_and_deduplicates():
    with TemporaryDirectory() as tmp:
        store = _store(tmp)
        calls = []
        result = {"ok": True, "source": "openalex", "message": "ok", "results": [
            {"title": "Permafrost soil carbon flux", "doi": "10.1000/ABC", "url": "https://doi.org/10.1000/ABC", "year": 2025, "abstract": "carbon"},
        ]}
        with patch.object(research_monitor, "execute_literature_search", side_effect=lambda query, **kwargs: (calls.append((query, kwargs)) or result)):
            first = research_monitor.scan(store, "project-a", " 冻土 ", {"days": 14}, None)
            second = research_monitor.scan(store, "project-a", "冻土", {"days": 14}, None)
        assert "permafrost" in calls[0][0]
        assert first["papers"][0]["is_new"] is True
        assert second["papers"][0]["is_new"] is False
        assert research_monitor.list_topics(store, "project-a") == ["冻土"]
        assert first["date_from"] <= first["date_to"]
        store.close()


def test_add_paper_deduplicates_doi_and_title_without_download():
    with TemporaryDirectory() as tmp:
        store = _store(tmp)
        paper = {"title": "Thermokarst carbon", "doi": "10.1000/x", "url": "https://doi.org/10.1000/x", "year": 2024}
        assert research_monitor.add_paper(store, "project-a", paper)["added"]
        assert not research_monitor.add_paper(store, "project-a", {**paper, "title": "Thermokarst carbon copy"})["added"]
        assert not research_monitor.add_paper(store, "project-a", {**paper, "doi": "", "url": "https://example.test/paper"})["added"]
        assert store.list_items(project_id="project-a")[0]["doi"] == "10.1000/x"
        store.close()


def test_scan_offline_failure_returns_dated_markdown_without_fabricated_papers():
    with TemporaryDirectory() as tmp:
        store = _store(tmp)
        with patch.object(research_monitor, "execute_literature_search", side_effect=OSError("offline")):
            result = research_monitor.scan(store, "project-a", "土壤碳通量", {}, None)
        assert result["papers"] == []
        assert result["date_from"] in result["markdown"]
        assert "空结果" in result["markdown"] or "不可用" in result["markdown"]
        store.close()
