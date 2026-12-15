"""Offline Word reader. Logical pages and block IDs follow document order."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QImageReader


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
LEGACY_DOC_ERROR = "旧版二进制 .doc 暂不支持内置阅读，请点击外部打开或在 Word 中另存为 .docx。"
_CAPTION = re.compile(
    r"^(?:(?:Supplementary\s+)?(?:Fig(?:ure)?\.?|Table)(?![a-z])|[图表])"
    r"(?:\s*[SA]?\d+(?:[.-]\d+)*[a-z]?)?", re.I,
)
_TABLE_LABEL = re.compile(r"^(?:(?:Supplementary\s+)?Table|表)", re.I)
_NATIVE = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".gif": "gif"}
_VML_IMAGE = "{urn:schemas-microsoft-com:vml}imagedata"


class WordReaderError(ValueError):
    """Reader errors suitable for display in the library."""


def is_docx_path(path: str | Path, mime_type: str = "") -> bool:
    return (Path(path).suffix.lower() == ".docx"
            or (mime_type or "").partition(";")[0].strip().lower() == DOCX_MIME)


def _encode_image(raw: bytes) -> tuple[bytes, str, int, int]:
    image = QImage.fromData(raw)
    if image.isNull():
        raise WordReaderError("无法解码 Word 内嵌图片。")
    if image.width() > 1600:
        image = image.scaledToWidth(1600, Qt.TransformationMode.SmoothTransformation)
    fmt = "png" if image.hasAlphaChannel() else "jpeg"
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, fmt.upper(), -1 if fmt == "png" else 88):
        raise WordReaderError("无法转换 Word 内嵌图片。")
    return bytes(buffer.data()), f"image/{fmt}", image.width(), image.height()


def _image_data(part) -> dict:
    raw = part.blob
    fmt = _NATIVE.get(Path(str(part.partname)).suffix.lower())
    width = height = 0
    if fmt and len(raw) <= 1_200_000:
        # Read only the header when the browser can display the original bytes.
        buffer = QBuffer()
        buffer.setData(raw)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        size = QImageReader(buffer).size()
        width, height = size.width(), size.height()
    if 0 < width <= 1800 and height > 0:
        mime = f"image/{fmt}"
    else:
        raw, mime, width, height = _encode_image(raw)
    return {"width": width, "height": height,
            "data_url": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")}


def _paragraph_block(p: Paragraph) -> dict | None:
    runs = []
    # Include hyperlinks and field results as well as direct paragraph runs.
    for node in p._p.xpath(".//w:r[not(ancestor::w:del)]"):
        run = Run(node, p)
        text = run.text
        if not text:
            continue
        style = {"bold": bool(run.bold), "italic": bool(run.italic),
                 "sup": bool(run.font.superscript), "sub": bool(run.font.subscript)}
        if runs and all(runs[-1][k] == v for k, v in style.items()):
            runs[-1]["text"] += text
        else:
            runs.append({"text": text, **style})
    text = "".join(r["text"] for r in runs)
    if not text.strip():
        return None
    style = p.style
    name = (style.name or "").lower() if style else ""
    alignment = p.alignment
    if alignment is None and style:
        alignment = style.paragraph_format.alignment
    align = {WD_ALIGN_PARAGRAPH.CENTER: "center", WD_ALIGN_PARAGRAPH.RIGHT: "right"}.get(alignment, "left")
    block = {"text": text, "runs": runs, "align": align}
    heading = re.fullmatch(r"heading\s*([1-4])", name)
    if heading or name in ("title", "subtitle"):
        level = int(heading[1]) if heading else (2 if name == "subtitle" else 1)
        return {**block, "kind": "heading", "level": level}
    if name == "caption" or _CAPTION.match(text.lstrip()):
        return {**block, "kind": "caption"}
    if "list" in name or p._p.xpath("./w:pPr/w:numPr"):
        return {**block, "kind": "list_item"}
    return {**block, "kind": "paragraph"}


def _table_block(table: Table) -> dict:
    rows = []
    for row in table.rows:
        cells = []
        previous = None
        for cell in row.cells:
            # gridSpan repeats the same XML cell. Equal text alone is not a merge.
            if cell._tc is not previous:
                cells.append(" ".join(cell.text.split()))
                previous = cell._tc
        rows.append(cells)
    header = table._tbl.xpath("./w:tr[1]/w:trPr/w:tblHeader")
    if header:
        has_header = header[0].get(qn("w:val"), "1") not in ("0", "false", "off")
    else:
        has_header = bool(table._tbl.xpath('./w:tblPr/w:tblLook[@w:firstRow="1" or @w:firstRow="true"]'))
    return {"kind": "table", "rows": rows, "has_header": has_header,
            "text": "\n".join(" | ".join(row) for row in rows)}


def _document_blocks(doc) -> list[dict]:
    blocks = []
    images = {}
    figure_count = 0
    for node in doc.element.body:
        if node.tag == qn("w:p"):
            block = _paragraph_block(Paragraph(node, doc))
        elif node.tag == qn("w:tbl"):
            block = _table_block(Table(node, doc))
        else:
            continue
        if block:
            blocks.append(block)
        # A VML fallback can be a second representation of the same drawing.
        for drawing in node.iter(qn("a:blip"), _VML_IMAGE):
            if drawing.tag == _VML_IMAGE and drawing.xpath(
                'ancestor::*[local-name()="AlternateContent"]//*[local-name()="blip"]'
            ):
                continue
            rid = drawing.get(qn("r:embed")) or drawing.get(qn("r:id"))
            part = doc.part.related_parts.get(rid)
            if part is None:
                continue
            if rid not in images:
                try:
                    images[rid] = _image_data(part)
                except WordReaderError:
                    # Unsupported drawings should not hide the rest of a paper.
                    continue
            figure_count += 1
            blocks.append({"kind": "image", "figure_id": f"fig{figure_count}",
                           "label": f"图 {figure_count}", "caption": "", **images[rid]})
    for i, block in enumerate(blocks, 1):
        block["id"] = f"w{i}"
    return blocks


def _reading_groups(blocks):
    """Keep captions with their object, preferring a following figure caption."""
    pairs = set()
    used = set()
    for i, block in enumerate(blocks):
        if block["kind"] != "image":
            continue
        for j in (i + 1, i - 1):
            if j in used or not 0 <= j < len(blocks) or blocks[j]["kind"] != "caption":
                continue
            caption = blocks[j]["text"].strip()
            if _TABLE_LABEL.match(caption):
                continue
            block["caption"] = caption
            if prefix := _CAPTION.match(caption):
                block["label"] = prefix[0]
            pairs.add(min(i, j))
            used.add(j)
            break
    i = 0
    while i < len(blocks):
        paired = i in pairs or (i not in used and blocks[i]["kind"] == "caption"
                                and i + 1 < len(blocks) and blocks[i + 1]["kind"] == "table")
        length = 2 if paired else 1
        yield blocks[i:i + length]
        i += length


def _paginate(blocks: list[dict]) -> list[dict]:
    pages = []
    current = []
    size = 0
    for group in _reading_groups(blocks):
        # Account for the visual space of a drawing without counting base64 text.
        cost = sum(650 if b["kind"] == "image" else len(b["text"]) + 2 for b in group)
        if current and (size + cost > 2700 or len(current) + len(group) > 16):
            pages.append(current)
            current, size = [], 0
        current.extend(group)
        size += cost
    if current or not pages:
        pages.append(current)
    result = []
    for number, page in enumerate(pages, 1):
        # Do not duplicate large data URLs in the figure index sent over QWebChannel.
        figures = [{k: v for k, v in b.items() if k != "data_url"} for b in page if b["kind"] == "image"]
        digest = hashlib.sha256(json.dumps(page, ensure_ascii=False, sort_keys=True,
                                           separators=(",", ":")).encode()).hexdigest()
        result.append({"page_number": number, "page_count": len(pages), "blocks": page, "figures": figures,
                       "source_hash": "docx1:" + digest,
                       "text": "\n\n".join(b["text"] for b in page if b.get("text")).strip()})
    return result


@lru_cache(maxsize=8)
def _parse_cached(path: str, mtime_ns: int, size: int) -> dict:
    try:
        doc = Document(path)
        blocks = _document_blocks(doc)
    except (BadZipFile, PackageNotFoundError, KeyError, ValueError, SyntaxError) as exc:
        raise WordReaderError("无法读取 Word 文档，请检查文件是否损坏、加密或不是有效的 .docx。") from exc
    pages = _paginate(blocks)
    outline = [{"title": b["text"].strip(), "level": b["level"], "page": page["page_number"]}
               for page in pages for b in page["blocks"] if b["kind"] == "heading"]
    return {"page_count": len(pages), "size_bytes": size, "outline": outline, "doc_type": "docx",
            "pages": pages, "blocks": blocks, "full_text": "\n\n".join(p["text"] for p in pages)}


def parse_docx_document(file_path: str | Path) -> dict:
    """Return the shared read-only document snapshot for this file revision."""
    path = Path(file_path).expanduser().resolve()
    if path.suffix.lower() == ".doc":
        raise WordReaderError(LEGACY_DOC_ERROR)
    stat = path.stat()
    return _parse_cached(str(path), stat.st_mtime_ns, stat.st_size)


def inspect_docx_attachment(file_path: str | Path) -> dict:
    doc = parse_docx_document(file_path)
    return {key: doc[key] for key in ("page_count", "size_bytes", "outline", "doc_type")}


def _page(doc, page_number):
    if type(page_number) is not int or not 1 <= page_number <= doc["page_count"]:
        raise WordReaderError(f"请选择有效的 Word 页码（共 {doc['page_count']} 页）。")
    return doc["pages"][page_number - 1]


def get_docx_page(file_path: str | Path, page_number: int) -> dict:
    return _page(parse_docx_document(file_path), page_number)


def extract_docx_figure_bytes(file_path: str | Path, figure_id: str) -> tuple[bytes, str]:
    for block in parse_docx_document(file_path)["blocks"]:
        if block["kind"] == "image" and block["figure_id"] == figure_id:
            header, data = block["data_url"].split(",", 1)
            raw = base64.b64decode(data)
            mime = header[5:].split(";")[0]
            if mime in ("image/png", "image/jpeg"):
                return raw, mime
            return _encode_image(raw)[:2]
    raise WordReaderError("未找到指定的 Word 插图，请重新加载页面。")


def docx_page_edges(pages: list[dict], number: int) -> dict:
    return {"prev_tail": pages[number - 2]["text"][-320:] if number > 1 else "",
            "next_head": pages[number]["text"][:320] if number < len(pages) else ""}


def extract_docx_context(file_path: str | Path, page_number: int, selected_text: str) -> str:
    doc = parse_docx_document(file_path)
    page = _page(doc, page_number)
    edges = docx_page_edges(doc["pages"], page_number)
    text = " ".join(page["text"].split())
    selection = " ".join(selected_text.split())
    start = text.find(selection)
    if start < 0:
        return ""
    left = (edges["prev_tail"] + " " + text[:start])[-240:]
    right = (text[start + len(selection):] + " " + edges["next_head"])[:240]
    return (left + selection + right).strip()
