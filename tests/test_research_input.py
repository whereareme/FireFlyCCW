from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from docx import Document

from fireflyccw.writing import research_input as reader
from fireflyccw.writing.library_ai import LibraryAiError


@pytest.mark.parametrize("suffix, encoding", [("MD", "utf-8-sig"), ("tex", "utf-8"), ("txt", "gb18030")])
def test_text_locations(tmp_path, suffix, encoding):
    path = tmp_path / ("draft." + suffix)
    path.write_bytes("第一段\r\n续行\r\n\r\n第二段".encode(encoding))
    assert reader.read_manuscript(path) == "[第 1 段]\n第一段\r\n续行\n\n[第 2 段]\n第二段"


def test_word_reader_pages(tmp_path):
    path = tmp_path / "draft.docx"
    doc = Document()
    doc.add_paragraph("正文")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "表格"
    doc.save(path)
    result = reader.read_manuscript(path)
    assert result.startswith("[Word 阅读器第 1 页]\n正文") and "表格" in result


def test_pdf_worker_cleanup_and_page_numbers(tmp_path, monkeypatch):
    path = tmp_path / "draft.pdf"
    path.touch()
    cleanup = Mock()
    monkeypatch.setattr(reader.pdf_layout, "close_thread_pdf_documents", cleanup)
    monkeypatch.setattr(reader.pdf_layout, "extract_pdf_page_texts",
                        Mock(side_effect=[["", "材料"], reader.pdf_layout.PdfLayoutError("无法读取 PDF")]))
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(reader.read_manuscript, path).result() == "[PDF 第 2 页]\n材料"
        with pytest.raises(LibraryAiError, match="无法读取"):
            pool.submit(reader.read_manuscript, path).result()
    assert cleanup.call_count == 2


def test_no_truncation_or_empty_input(tmp_path):
    path = tmp_path / "draft.md"
    path.write_text("甲" * (120000 - len("[第 1 段]\n")), encoding="utf-8")
    assert len(reader.read_manuscript(path)) == 120000
    for text, message in (("甲" * 120000, "120000"), (" \n", "正文")):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(LibraryAiError, match=message):
            reader.read_manuscript(path)
