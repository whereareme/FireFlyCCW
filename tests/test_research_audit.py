import json
import threading
from unittest.mock import Mock

import pytest
from docx import Document

from fireflyccw.writing import research_audit as audit


def _run(items, rows, draft="土壤碳降低了 23%。"):
    model = Mock()
    model.invoke.return_value = json.dumps({"claims": rows}, ensure_ascii=False)
    return audit.generate(model, None, items, draft, threading.Event(), None)


def test_audit_verifies_claim_page_quote_and_percent(monkeypatch):
    quote = "Soil carbon decreased by 23% at the field site."
    reader = Mock(return_value=["Introduction", quote])
    close = Mock()
    monkeypatch.setattr(audit.pdf_layout, "extract_pdf_page_texts", reader)
    monkeypatch.setattr(audit.pdf_layout, "close_thread_pdf_documents", close)
    item = {"title": "Field study", "primary_attachment_id": "b", "attachments": [
        {"id": "a", "file_path": "extra.pdf"}, {"id": "b", "file_path": "paper.pdf", "filename": "paper.pdf"},
    ]}
    row = {"claim": "土壤碳降低了 23%", "verdict": "支持", "risk": "低",
           "evidence": [{"source": 1, "page": 2, "quote": quote}]}
    report = _run([item], [row, {**row, "claim": "新增的错误论点"}])
    assert "1. 支持" in report and "文献 1 · 第 2 页" in report and quote in report
    assert "新增的错误论点" not in report and reader.call_args.args == ("paper.pdf",)
    close.assert_called_once()
    row["evidence"][0]["page"] = 1
    report = _run([item], [row])
    assert "无法判断" in report and quote not in report
    row["evidence"][0]["page"] = 2
    report = _run([item], [{**row, "claim": "降低了 32%"}], "降低了 32%。")
    assert "无法判断" in report and "未直接出现 32%" in report


def test_audit_abstract_only_docx_and_cancellation(tmp_path):
    quote = "Soil carbon declined by 23%."
    path = tmp_path / "paper.docx"
    doc = Document()
    doc.add_paragraph(quote)
    doc.save(path)
    items = [{"title": "A", "abstract": quote}, {"title": "B", "attachments": [{"file_path": str(path)}]}]
    report = _run(items, [{"claim": "土壤碳降低了 23%", "verdict": "部分支持", "evidence": [
        {"source": 1, "page": 0, "quote": quote}, {"source": 2, "page": 1, "quote": quote},
        {"source": 1, "page": 5, "quote": quote}, {"source": 2, "page": 1, "quote": "Fabricated excerpt."},
    ]}])
    assert "文献 1 · 仅摘要" in report and "文献 2 · 第 1 页" in report and "Word 阅读器分页" in report
    assert "Fabricated" not in report and "第 5 页" not in report
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(audit.LibraryAiError, match="取消"):
        audit.generate(Mock(), None, items, "一个论点", cancel, None)


def test_audit_recalculates_only_values_grounded_in_verified_quote():
    evidence = [(1, 2, "The fraction declined from 20% to 15%.")]
    comparison = {"baseline": "20", "observed": "15", "unit": "%"}
    result = audit._delta(comparison, evidence)
    assert "-5 个百分点" in result and "-25.00%" in result
    assert not audit._delta({**comparison, "observed": "5"}, evidence)
