"""Geometry-aware PDF page extraction for the literature reader.

The implementation deliberately uses QtPdf's own text and rendering pipeline so
that the coordinates used by the transparent text layer are coordinates from
the same PDF renderer as the page image.
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
import stat
from collections import OrderedDict
from itertools import groupby
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QModelIndex, QPointF, QSize, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPdf import QPdfBookmarkModel, QPdfDocument


MAX_PDF_BYTES = 35_000_000
_CACHE_LIMIT = 48
_DEFAULT_IMAGE_WIDTH = 2000
_PAGE_CACHE: OrderedDict[tuple, dict] = OrderedDict()


class PdfLayoutError(ValueError):
    """用户可直接看到的、不会泄露本地细节的 PDF 布局错误。"""


def _pdf_source(file_path: str | Path) -> tuple[Path, tuple]:
    path = Path(file_path).absolute()
    try:
        info = path.stat()
    except OSError as exc:
        raise PdfLayoutError("PDF 文件不存在。") from exc
    if not stat.S_ISREG(info.st_mode):
        raise PdfLayoutError("PDF 文件不存在。")
    if info.st_size > MAX_PDF_BYTES:
        raise PdfLayoutError("PDF 超过 35 MB，请拆分后读取。")
    return path, (path, info.st_mtime_ns, info.st_size)


def _load_document(path: Path) -> QPdfDocument:
    try:
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise PdfLayoutError("文件不是有效的 PDF。")
    except OSError as exc:
        raise PdfLayoutError("PDF 文件无法读取。") from exc
    doc = QPdfDocument()
    try:
        error = doc.load(str(path))
        if error != QPdfDocument.Error.None_ or doc.status() != QPdfDocument.Status.Ready:
            raise PdfLayoutError("PDF 无法读取（可能损坏或加密）。")
        if doc.pageCount() <= 0:
            raise PdfLayoutError("PDF 没有可读取的页面。")
        return doc
    except PdfLayoutError:
        doc.close()
        raise
    except Exception as exc:
        doc.close()
        raise PdfLayoutError("PDF 无法读取（可能损坏或加密）。") from exc


def _round(value: float) -> float:
    return round(max(0.0, min(1.0, float(value))), 5)


def _page_size(doc: QPdfDocument, page_index: int) -> tuple[float, float]:
    size = doc.pagePointSize(page_index)
    width, height = float(size.width()), float(size.height())
    if not (0 < width < math.inf and 0 < height < math.inf):
        raise PdfLayoutError("PDF 页面尺寸无效。")
    return width, height


def get_pdf_page_sizes(file_path: str | Path) -> list[dict]:
    path, _ = _pdf_source(file_path)
    doc = _load_document(path)
    try:
        pages = []
        for index in range(doc.pageCount()):
            width, height = _page_size(doc, index)
            pages.append({"page": index + 1, "width": width, "height": height})
        return pages
    finally:
        doc.close()


def _selection_boxes(selection):
    return [rect for polygon in selection.bounds()
            if not polygon.isEmpty() and not (rect := polygon.boundingRect()).isEmpty()]


def _union(rects, page_width: float, page_height: float) -> tuple[float, float, float, float]:
    left = min(float(rect.x()) for rect in rects)
    top = min(float(rect.y()) for rect in rects)
    right = max(float(rect.right()) for rect in rects)
    bottom = max(float(rect.bottom()) for rect in rects)
    x, y = _round(left / page_width), _round(top / page_height)
    return x, y, _round(_round(right / page_width) - x), _round(_round(bottom / page_height) - y)


def _selection_rects(selection, page_width: float, page_height: float) -> list[dict]:
    rows = []
    for box in sorted(_selection_boxes(selection), key=lambda r: r.y()):
        if rows:
            prev = rows[-1][-1]
            if abs(box.y() - prev.y()) < 0.45 * max(box.height(), prev.height()):
                rows[-1].append(box)
                continue
        rows.append([box])

    rects = []
    for row in rows:
        # Within a row, small inter-word gaps are fine; leave the column gutter clear.
        runs = []
        for box in sorted(row, key=lambda r: r.x()):
            if runs:
                prev = runs[-1]
                gap_limit = min(page_width * 0.025, 1.5 * max(box.height(), prev.height()))
                if box.left() - prev.right() <= gap_limit:
                    runs[-1] = prev.united(box)
                    continue
            runs.append(box)
        for run in runs:
            x, y, w, h = _union([run], page_width, page_height)
            if w > 0 and h > 0:
                rects.append({"x": x, "y": y, "w": w, "h": h})
    return rects


def resolve_pdf_point_selection(file_path: str | Path, page_number: int, x1: float, y1: float,
                                x2: float, y2: float) -> dict:
    if type(page_number) is not int or page_number < 1:
        raise PdfLayoutError("页码必须为大于等于 1 的整数。")
    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        raise PdfLayoutError("选区坐标无效。")
    path, source = _pdf_source(file_path)
    doc = _load_document(path)
    try:
        if page_number > doc.pageCount():
            raise PdfLayoutError(f"页码超过总页数（共 {doc.pageCount()} 页）。")
        index = page_number - 1
        width, height = _page_size(doc, index)

        def point(x, y):
            return QPointF(min(1.0, max(0.0, x)) * width, min(1.0, max(0.0, y)) * height)

        selection = doc.getSelection(index, point(x1, y1), point(x2, y2))
        text = selection.text().strip()
        start, end = selection.startIndex(), selection.endIndex()
        context = ""
        if text:
            # A drag normally targets an already displayed page. Avoid asking
            # PDFium to walk its full text a second time just for context.
            cached = (_PAGE_CACHE.get((source, page_number, True, _DEFAULT_IMAGE_WIDTH))
                      or _PAGE_CACHE.get((source, page_number, False, _DEFAULT_IMAGE_WIDTH)))
            raw_text = cached["raw_text"] if cached else doc.getAllText(index).text()
            context = extract_selection_context(raw_text, text, start_idx=start, end_idx=end, window_chars=240)
        return {"text": text, "rects": _selection_rects(selection, width, height),
                "start_idx": start, "end_idx": end, "context_text": context}
    finally:
        doc.close()


def _clean_line(text: str) -> str:
    return " ".join((text or "").replace("\x00", "").split()).strip()


def _line_selection(doc, page_index: int, start: int, length: int):
    try:
        return doc.getSelectionAtIndex(page_index, start, length)
    except Exception:
        return None


def _extract_lines(doc: QPdfDocument, page_index: int, raw_text: str,
                   page_width: float, page_height: float) -> list[dict]:
    lines = []
    offset = 0
    for raw_segment in raw_text.splitlines(keepends=True):
        content = raw_segment.rstrip("\r\n")
        start = offset
        end = start + len(content)
        offset += len(raw_segment)
        text = _clean_line(content)
        if not text:
            continue
        selection = _line_selection(doc, page_index, start, len(content))
        if selection is None:
            continue
        try:
            bounds = _selection_boxes(selection)
        except Exception:
            bounds = []
        if not bounds:
            continue
        x, y, w, h = _union(bounds, page_width, page_height)
        lines.append({
            "id": f"l{len(lines)}",
            "text": text,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "start_idx": start,
            "end_idx": end,
            "_page_x": x * page_width,
            "_page_y": y * page_height,
            "_page_w": w * page_width,
            "_page_h": h * page_height,
        })
    return lines


_CAPTION_RE = re.compile(r"^(?:Figure|Fig\.?|Scheme|Extended\s+Data\s+Fig\.?)\s+\d+", re.I)
_TABLE_RE = re.compile(r"^Table\s+\d+", re.I)
_HEADING_RE = re.compile(
    r"^(?:Abstract|Introduction|Background|Methods?\b|Materials and Methods|Results?\b|"
    r"Discussion|Conclusion|Conclusions|References|Acknowledg(?:e)?ments?\b|"
    r"Key Points\b|Supporting Information\b|Correspondence to\b|Citation\b|"
    r"Author Contributions\b|"
    r"\d+(?:\.\d+)*[.)]?\s+[A-Za-z\u3400-\u9fff])",
    re.I,
)
_PURE_NUMBER_RE = re.compile(r"^[\W\d_]+$")
_PANEL_RE = re.compile(r"^(?:\(?[a-zA-Z]\)?|[a-zA-Z]\)|\([a-zA-Z]\)|R[²2]\s*=\s*[\d.]+)$")


def _is_header_footer(line: dict) -> bool:
    return line["y"] < 0.055 or line["y"] + line["h"] > 0.945


def _looks_like_figure_label(text: str) -> bool:
    if (len(text) > 70 or len(text.split()) > 10 or _PURE_NUMBER_RE.fullmatch(text)
            or text.startswith(("•", "-", "–", "—"))):
        return False
    if _PANEL_RE.fullmatch(text.strip()) or re.fullmatch(r"[\d.,%+\-–—=/() ]+", text):
        return False
    if re.search(r"(?:https?://|doi\.org/|@\w+|\b\d{4}\b)", text, re.I):
        return False
    if re.search(r"\d", text) and ("," in text or re.search(r"\b\d+\b", text)):
        return False
    if not text[:1].isupper() and not re.match(r"[\u3400-\u9fff]", text):
        return False
    if re.search(r"[.!?。！？]$", text):
        return False
    return bool(re.search(r"[A-Za-z\u3400-\u9fff]", text))


def _line_kind(line: dict, page_height: float, typical_height: float = 0.0) -> tuple[str, bool]:
    text = line["text"]
    if _is_header_footer(line):
        return "header_footer", False
    if _CAPTION_RE.match(text):
        return "figure_caption", True
    if _TABLE_RE.match(text):
        return "table", True
    if _HEADING_RE.match(text) or (
        typical_height > 0 and line["h"] >= typical_height * 1.55 and len(text) <= 140
    ):
        return "heading", True
    if _looks_like_figure_label(text) and len(text) < 90:
        return "figure_label", True
    if not re.search(r"[A-Za-z\u3400-\u9fff]", text):
        return "paragraph", False
    if re.search(r"(?:doi\.org/|https?://|^\d{4}[,.; ]*$)", text, re.I):
        return "paragraph", False
    return "paragraph", True


def _column_groups(lines: list[dict]) -> list[list[dict]]:
    ordered = sorted(lines, key=lambda line: (line["y"], line["x"]))

    def spans_gutter(line):
        return line["x"] < 0.49 and line["x"] + line["w"] > 0.51

    # A spanning title or caption ends both columns above it. Start a fresh
    # left-to-right reading band below, keeping the original PDF text offsets.
    groups = []
    two_columns = False
    for spanning, band in groupby(ordered, spans_gutter):
        if spanning:
            groups.append(list(band))
            continue
        left, right = [], []
        for line in band:
            column = left if line["x"] + line["w"] / 2 < 0.5 else right
            column.append(line)
        if left and right:
            two_columns = True
        groups.extend(column for column in (left, right) if column)
    # Keep wrapped paragraphs intact on single-column pages.
    return groups if two_columns else [ordered]


def _join_lines(lines: list[dict]) -> str:
    text = ""
    for line in lines:
        piece = line["text"]
        if not text:
            text = piece
        elif re.search(r"[A-Za-z][\-‐‑\u00ad]$", text) and re.match(r"[a-z]", piece):
            text = text[:-1] + piece
        else:
            text += ("" if re.search(r"[\u3400-\u9fff]$", text) else " ") + piece
    return _clean_line(text)


def _make_block(lines: list[dict], page_width: float, page_height: float, block_id: str,
                typical_height: float = 0.0) -> dict:
    kind, translatable = _line_kind(lines[0], page_height, typical_height)
    # A caption/table marker applies to the following soft-wrapped lines.
    if len(lines) > 1 and kind in {"figure_caption", "table"}:
        translatable = True
    left = min(line["_page_x"] for line in lines)
    top = min(line["_page_y"] for line in lines)
    right = max(line["_page_x"] + line["_page_w"] for line in lines)
    bottom = max(line["_page_y"] + line["_page_h"] for line in lines)
    avg_h = sum(line["_page_h"] for line in lines) / len(lines)
    width = max(line["_page_w"] for line in lines)
    first_left = lines[0]["_page_x"]
    last_right = lines[-1]["_page_x"] + lines[-1]["_page_w"]
    center = (left + right) / 2
    align = "center" if abs(((first_left + last_right) / 2) - center) < max(3.0, width * 0.05) else "left"
    if kind == "table" and len(lines) == 1 and len(re.split(r"\s{2,}|\t", lines[0]["text"])) > 1:
        align = "justify"
    return {
        "id": block_id,
        "kind": kind,
        "text": _join_lines(lines),
        "x": _round(left / page_width),
        "y": _round(top / page_height),
        "w": _round((right - left) / page_width),
        "h": _round((bottom - top) / page_height),
        "font_size_norm": _round(avg_h / page_height),
        "align": align,
        "line_rects": [{"x": line["x"], "y": line["y"], "w": line["w"], "h": line["h"]} for line in lines],
        "start_idx": lines[0]["start_idx"],
        "end_idx": lines[-1]["end_idx"],
        "translatable": translatable,
    }


def _cluster_blocks(groups: list[list[dict]], page_width: float, page_height: float) -> list[dict]:
    heights = sorted(line["_page_h"] for group in groups for line in group if line["_page_h"] > 0)
    typical_height_norm = (heights[len(heights) // 2] / page_height) if heights else 0.0
    blocks: list[dict] = []
    for group in groups:
        current: list[dict] = []
        for line in group:
            kind, _ = _line_kind(line, page_height, typical_height_norm)
            if not current:
                current = [line]
                continue
            previous = current[-1]
            gap = line["_page_y"] - (previous["_page_y"] + previous["_page_h"])
            same_column = abs(line["_page_x"] - previous["_page_x"]) <= max(14.0, page_width * 0.055)
            row_gap = abs((line["_page_y"] + line["_page_h"] / 2)
                          - (previous["_page_y"] + previous["_page_h"] / 2))
            horizontal_gap = line["_page_x"] - (previous["_page_x"] + previous["_page_w"])
            same_row = (
                row_gap <= 0.45 * min(line["_page_h"], previous["_page_h"])
                and -2.0 <= horizontal_gap <= max(18.0, page_width * 0.025)
                and line["_page_x"] + line["_page_w"] - previous["_page_x"] <= page_width * 0.86
            )
            current_kind = _line_kind(current[0], page_height, typical_height_norm)[0]
            wrapped_caption = current_kind in {"figure_caption", "table"} and kind == "paragraph"
            if (gap > max(previous["_page_h"] * 1.85, page_height * 0.014)
                    or (not same_column and not same_row)
                    or (kind in {"heading", "figure_label"} and not same_row)
                    or (current_kind in {"heading", "figure_label"} and not same_row)
                    or (current_kind not in {"figure_caption", "table"} and kind != current_kind)
                    or (current_kind in {"figure_caption", "table"} and not wrapped_caption
                        and kind != current_kind)):
                blocks.append(_make_block(current, page_width, page_height, f"b{len(blocks)}",
                                          typical_height_norm))
                current = [line]
            else:
                current.append(line)
        if current:
            blocks.append(_make_block(current, page_width, page_height, f"b{len(blocks)}",
                                      typical_height_norm))
    # Spatial order is more useful than Qt's sometimes unusual text stream
    # order (figures can be emitted after the surrounding paragraph).
    blocks.sort(key=lambda item: (item["y"], item["x"]))
    for i, block in enumerate(blocks):
        block["id"] = f"b{i}"
    return blocks


def _render_page_image(doc: QPdfDocument, page_index: int, page_width: float, page_height: float,
                       max_image_width: int = _DEFAULT_IMAGE_WIDTH) -> str:
    render_w = min(max_image_width, max(1, round(page_width * 3.2)))
    render_h = max(1, round(render_w * page_height / page_width))
    image = doc.render(page_index, QSize(render_w, render_h))
    if image.isNull():
        raise PdfLayoutError("PDF 页面渲染失败。")
    # QtPdf renders transparent black outside the ink. Composite before dropping alpha.
    if image.hasAlphaChannel():
        paper = QImage(image.size(), QImage.Format.Format_RGB32)
        paper.fill(Qt.GlobalColor.white)
        with QPainter(paper) as painter:
            painter.drawImage(0, 0, image)
        image = paper

    # Preserve fine strokes on small previews rendered at 72 dpi or less.
    preview = render_w <= page_width and render_w * render_h < 1_000_000
    formats = (("PNG", -1), ("JPEG", 95)) if preview else (("JPEG", 95), ("PNG", -1))
    for fmt, quality in formats:
        buffer = QBuffer()
        try:
            if buffer.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(buffer, fmt, quality):
                encoded = base64.b64encode(buffer.data()).decode("ascii")
                return f"data:image/{fmt.lower()};base64,{encoded}"
        except (RuntimeError, ValueError, TypeError):
            continue
        finally:
            buffer.close()
    raise PdfLayoutError("PDF 图像无法编码。")


def extract_pdf_page_layout(file_path: str | Path, page_number: int, *,
                            include_image: bool = True, max_image_width: int = _DEFAULT_IMAGE_WIDTH) -> dict:
    path, source = _pdf_source(file_path)
    if type(page_number) is not int or page_number < 1:
        raise PdfLayoutError("页码必须为大于等于 1 的整数。")
    if type(include_image) is not bool:
        raise PdfLayoutError("include_image 必须为布尔值。")
    if type(max_image_width) is not int or max_image_width < 1:
        raise PdfLayoutError("图像宽度必须为正整数。")
    key = (source, page_number, include_image, max_image_width)
    cached = _PAGE_CACHE.get(key)
    if cached is not None:
        _PAGE_CACHE.move_to_end(key)
        return cached
    other_key = (source, page_number, not include_image, max_image_width)
    other = _PAGE_CACHE.get(other_key)
    if other is not None and not include_image:
        _PAGE_CACHE.move_to_end(other_key)
        return {**other, "image_data_url": ""}
    doc = _load_document(path)
    try:
        page_count = doc.pageCount()
        if page_number > page_count:
            raise PdfLayoutError(f"页码超过总页数（共 {page_count} 页）。")
        page_index = page_number - 1
        page_width, page_height = _page_size(doc, page_index)
        if other is not None:
            result = other.copy()
        else:
            raw_text = doc.getAllText(page_index).text()
            lines = _extract_lines(doc, page_index, raw_text, page_width, page_height)
            groups = _column_groups(lines)
            blocks = _cluster_blocks(groups, page_width, page_height)
            result = {
                "page_number": page_number,
                "page_count": page_count,
                "page_width": page_width,
                "page_height": page_height,
                "raw_text": raw_text,
                "source_hash": "v2:" + hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:24],
                "paragraphs": [block["text"] for block in blocks if block["text"]],
                "lines": [{k: v for k, v in line.items() if not k.startswith("_")}
                          for group in groups for line in group],
                "blocks": blocks,
                "image_data_url": "",
            }
        if include_image:
            result["image_data_url"] = _render_page_image(doc, page_index, page_width, page_height, max_image_width)
    finally:
        doc.close()
    _PAGE_CACHE[key] = result
    _PAGE_CACHE.move_to_end(key)
    while len(_PAGE_CACHE) > _CACHE_LIMIT:
        _PAGE_CACHE.popitem(last=False)
    return result


def extract_pdf_outline(file_path: str | Path) -> list[dict]:
    try:
        path, _ = _pdf_source(file_path)
        doc = _load_document(path)
    except PdfLayoutError:
        return []
    try:
        model = QPdfBookmarkModel()
        model.setDocument(doc)
        result = []

        def visit(parent: QModelIndex, fallback_level: int = 0):
            for row in range(model.rowCount(parent)):
                index = model.index(row, 0, parent)
                title = model.data(index, model.Role.Title)
                page = model.data(index, model.Role.Page)
                level = model.data(index, model.Role.Level)
                if title:
                    result.append({
                        "title": str(title),
                        "page": int(page) + 1 if isinstance(page, (int, float)) else 1,
                        "level": int(level) if isinstance(level, (int, float)) else fallback_level,
                    })
                visit(index, fallback_level + 1)

        visit(QModelIndex())
        return result
    except Exception:
        return []
    finally:
        doc.close()


def extract_selection_context(raw_text: str, selected_text: str, *, start_idx: int = -1,
                              end_idx: int = -1, window_chars: int = 600) -> str:
    if not isinstance(raw_text, str) or not isinstance(selected_text, str) or not selected_text.strip():
        return ""
    if type(window_chars) is not int or window_chars < 1:
        raise PdfLayoutError("上下文窗口必须为正整数。")
    # The text layer supplies offsets in Qt's original stream, before CRLF folding.
    indexed = type(start_idx) is int and type(end_idx) is int and 0 <= start_idx <= end_idx <= len(raw_text)
    if indexed:
        start = start_idx - raw_text.count("\r\n", 0, start_idx)
        end = end_idx - raw_text.count("\r\n", 0, end_idx)
    raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    selected_text = selected_text.strip()
    if not indexed:
        needle = selected_text.replace("\r\n", "\n").strip()
        start = raw_text.find(needle)
        if start < 0:
            compact = re.sub(r"\s+", " ", needle)
            pattern = r"\s+".join(re.escape(part) for part in compact.split(" ") if part)
            match = re.search(pattern, raw_text)
            if not match:
                return ""
            start = match.start()
            end = match.end()
        else:
            end = start + len(needle)
    left = max(0, start - window_chars)
    right = min(len(raw_text), end + window_chars)
    paragraph_start = raw_text.rfind("\n\n", left, start)
    if paragraph_start >= 0:
        left = paragraph_start + 2
    paragraph_end = raw_text.find("\n\n", end, right)
    if paragraph_end >= 0:
        right = paragraph_end
    for separator in (". ", "。"):
        boundary = raw_text.rfind(separator, left, start)
        if boundary >= 0:
            left = boundary + len(separator)
    sentence_right_candidates = [value for value in (
        raw_text.find(". ", end, right), raw_text.find("。", end, right),
        raw_text.find("！", end, right), raw_text.find("？", end, right),
    ) if value >= 0]
    if sentence_right_candidates:
        right = min(right, min(sentence_right_candidates) + 1)
    return _clean_line(raw_text[left:right])


__all__ = [
    "PdfLayoutError", "extract_pdf_page_layout", "extract_pdf_outline",
    "extract_selection_context", "get_pdf_page_sizes", "resolve_pdf_point_selection",
]
