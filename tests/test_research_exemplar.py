import json
import threading
from unittest.mock import Mock

import pytest
from docx import Document

from fireflyccw.writing import research_exemplar as exemplar
from fireflyccw.writing.library_ai import LibraryAiError


PASSAGE = ("We monitored soil temperature at three depths across a thaw gradient. "
           "Measurements were collected daily to distinguish seasonal variation from site effects.")


def _item(path):
    return {"title": "Test study", "primary_attachment_id": "main", "attachments": [
        {"id": "other", "filename": "supplement.pdf", "file_path": "absent.pdf"},
        {"id": "main", "filename": path.name, "file_path": str(path)},
    ]}


def _model():
    entry = {"observation": "用动词引出观测层位。", "advice": "说明观测频率。",
             "quote": "We monitored soil temperature at three depths", "page": 1}
    return Mock(invoke=Mock(return_value=json.dumps({
        "methods": entry, "story": dict(entry, page=2, observation="错误页码"),
        "evidence": dict(entry, quote="an invented observation", observation="伪造证据"),
    })))


def test_docx_primary_and_verified_quotes(tmp_path):
    path = tmp_path / "main.docx"
    doc = Document()
    doc.add_paragraph(PASSAGE)
    doc.save(path)
    report = exemplar.generate(_model(), None, [_item(path)], "方法", threading.Event(), None)
    assert report.count("\n## ") == 8
    assert "Word 阅读器分页" in report and "观测层位" in report and "第 1 页" in report
    assert "错误页码" not in report and "伪造证据" not in report


def test_pdf_cleanup_and_no_title_fallback(tmp_path, monkeypatch):
    path = tmp_path / "main.pdf"
    path.touch()
    cleanup, model = Mock(), _model()
    monkeypatch.setattr(exemplar.pdf_layout, "close_thread_pdf_documents", cleanup)
    monkeypatch.setattr(exemplar.pdf_layout, "extract_pdf_page_texts", Mock(return_value=["Test study"] * 20))
    with pytest.raises(LibraryAiError, match="连续正文"):
        exemplar.generate(model, None, [_item(path)], "", threading.Event(), None)
    cleanup.assert_called_once()
    model.invoke.assert_not_called()
    monkeypatch.setattr(exemplar.pdf_layout, "extract_pdf_page_texts", Mock(return_value=[PASSAGE]))
    report = exemplar.generate(model, None, [_item(path)], "", threading.Event(), None)
    assert "PDF 文件页" in report and "观测层位" in report
    assert cleanup.call_count == 2
