"""Read user-selected manuscripts in a worker with stable page or paragraph anchors."""

from __future__ import annotations

import re
from pathlib import Path

from fireflyccw.review.documents import decode

from . import pdf_layout
from .library_ai import LibraryAiError
from .word_reader import WordReaderError, parse_docx_document


MAX_MANUSCRIPT_CHARS = 120_000
_TOO_LONG = "稿件连同定位标记超过 120000 字，请按章节拆分后分别分析。"


def _parts(path, suffix):
    if suffix == ".pdf":
        try:
            pages = pdf_layout.extract_pdf_page_texts(path)
        finally:
            pdf_layout.close_thread_pdf_documents()
        return ((f"PDF 第 {n} 页", page) for n, page in enumerate(pages, 1))
    if suffix == ".docx":
        pages = parse_docx_document(path)["pages"]
        return ((f"Word 阅读器第 {n} 页", page["text"]) for n, page in enumerate(pages, 1))
    with path.open("rb") as stream:
        # Even four-byte UTF-8 / GB18030 text cannot fit beyond this bound.
        data = stream.read(MAX_MANUSCRIPT_CHARS * 4 + 4)
    if len(data) > MAX_MANUSCRIPT_CHARS * 4 + 3:
        raise LibraryAiError(_TOO_LONG)
    try:
        text, _ = decode(data)
    except ValueError as exc:
        raise LibraryAiError(str(exc)) from exc
    if len(text) > MAX_MANUSCRIPT_CHARS:
        raise LibraryAiError(_TOO_LONG)
    paragraphs = re.split(r"(?:\r?\n[ \t]*){2,}", text.strip())
    return ((f"第 {n} 段", paragraph) for n, paragraph in enumerate(paragraphs, 1))


def read_manuscript(path: Path) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in {".pdf", ".docx", ".md", ".txt", ".tex"}:
        raise LibraryAiError("请选择 PDF、DOCX、MD、TXT 或 TEX 格式的稿件。")
    try:
        if not path.is_file():
            raise LibraryAiError("未找到所选稿件，请重新选择文件。")
        parts = _parts(path, suffix)
    except LibraryAiError:
        raise
    except (pdf_layout.PdfLayoutError, WordReaderError) as exc:
        raise LibraryAiError(str(exc)) from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise LibraryAiError("无法读取稿件，请检查文件内容及访问权限。") from exc

    blocks, size = [], 0
    for label, content in parts:
        if not content.strip():
            continue
        block = f"[{label}]\n{content.strip()}"
        size += len(block) + (2 if blocks else 0)
        if size > MAX_MANUSCRIPT_CHARS:
            raise LibraryAiError(_TOO_LONG)
        blocks.append(block)
    if not blocks:
        if suffix == ".pdf":
            raise LibraryAiError("PDF 未提取到正文，扫描件请先进行 OCR 识别。")
        raise LibraryAiError("稿件中没有可读取的正文，请检查文件内容。")
    return "\n\n".join(blocks)
