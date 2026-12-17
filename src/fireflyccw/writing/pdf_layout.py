"""Geometry-aware PDF page extraction for the literature reader.

The implementation deliberately uses QtPdf's own text and rendering pipeline so
that the coordinates used by the transparent text layer are coordinates from
the same PDF renderer as the page image.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import stat
from bisect import bisect_right
from collections import OrderedDict
from concurrent.futures import CancelledError
from contextlib import contextmanager
from itertools import groupby
from pathlib import Path
from statistics import median
from threading import Lock, RLock, local
from typing import TYPE_CHECKING, NamedTuple

from PySide6.QtCore import QBuffer, QFile, QIODevice, QModelIndex, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QImage, QPainter
from fireflyccw.qt_pdf import pdf_document

if TYPE_CHECKING:
    from PySide6.QtPdf import QPdfDocument


MAX_PDF_BYTES = 35_000_000
_CACHE_LIMIT = 48
_DEFAULT_IMAGE_WIDTH = 2000


class _CachedPage(NamedTuple):
    layout: dict
    json_fields: str  # Immutable layout only, without duplicating the base64 image.


_PAGE_CACHE: OrderedDict[tuple, _CachedPage] = OrderedDict()
_PAGE_CACHE_LOCK = Lock()
_PDF_LOCK = RLock()
_DOCUMENTS = local()


class PdfLayoutError(ValueError):
    """用户可直接看到的、不会泄露本地细节的 PDF 布局错误。"""


def _pdf_source(file_path: str | Path, *, viewer=False) -> tuple[Path, tuple]:
    path = Path(file_path).absolute()
    try:
        info = path.stat()
    except OSError as exc:
        raise PdfLayoutError("PDF 文件不存在。") from exc
    if not stat.S_ISREG(info.st_mode):
        raise PdfLayoutError("PDF 文件不存在。")
    if info.st_size > MAX_PDF_BYTES and not viewer:
        raise PdfLayoutError("PDF 超过 35 MB，请拆分后读取。")
    return path, (path, info.st_mtime_ns, info.st_size)


def close_thread_pdf_documents() -> None:
    """Release Qt objects on the thread that created them."""
    pool = getattr(_DOCUMENTS, "pool", None)
    if not pool:
        return
    with _PDF_LOCK:
        while pool:
            pool.popitem()[1].close()


def _load_document(path: Path, source: tuple) -> QPdfDocument:
    QPdfDocument = pdf_document(PdfLayoutError)
    if not hasattr(_DOCUMENTS, "pool"):
        _DOCUMENTS.pool = OrderedDict()
    pool = _DOCUMENTS.pool
    for key in tuple(pool):
        if key[0] == path and key != source:
            pool.pop(key).close()
    doc = pool.pop(source, None)
    if doc is not None:
        try:
            if doc.status() == QPdfDocument.Status.Ready:
                stream = doc.findChild(QFile)
                if stream is not None and not stream.open(QIODevice.OpenModeFlag.ReadOnly):
                    raise PdfLayoutError("PDF 文件无法读取。")
                pool[source] = doc
                return doc
        except Exception:
            doc.close()
            raise
        doc.close()

    try:
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise PdfLayoutError("文件不是有效的 PDF。")
            # A cached QFile pins managed attachments on Windows, even after
            # QPdfDocument.close(). Keep a bounded snapshot owned by the doc.
            # Oversized viewer-only PDFs retain the streaming path instead.
            data = None
            if source[2] <= MAX_PDF_BYTES:
                stream.seek(0)
                data = stream.read(source[2])
    except OSError as exc:
        raise PdfLayoutError("PDF 文件无法读取。") from exc
    doc = QPdfDocument()
    try:
        if data is None:
            # Keep the seekable device alive with the document, but release
            # the OS handle between reads so even large files can be replaced.
            device = QFile(str(path), doc)
        else:
            device = QBuffer(doc)
            device.setData(data)
        if not device.open(QIODevice.OpenModeFlag.ReadOnly):
            raise PdfLayoutError("PDF 文件无法读取。")
        doc.load(device)
        if doc.error() != QPdfDocument.Error.None_ or doc.status() != QPdfDocument.Status.Ready:
            raise PdfLayoutError("PDF 无法读取（可能损坏或加密）。")
        if doc.pageCount() <= 0:
            raise PdfLayoutError("PDF 没有可读取的页面。")
        pool[source] = doc
        if len(pool) > 2:
            pool.popitem(last=False)[1].close()
        return doc
    except PdfLayoutError:
        doc.close()
        raise
    except Exception as exc:
        doc.close()
        raise PdfLayoutError("PDF 无法读取（可能损坏或加密）。") from exc


@contextmanager
def _pdf_document(path, source):
    # Serialize QtPdf operations, never cache lookups or request submission.
    with _PDF_LOCK:
        doc = _load_document(path, source)
        try:
            yield doc
        except BaseException:
            _DOCUMENTS.pool.pop(source, None)
            doc.close()
            raise
        finally:
            stream = doc.findChild(QFile)
            if stream is not None:
                stream.close()


def _round(value: float) -> float:
    return round(max(0.0, min(1.0, float(value))), 5)


def _page_size(doc: QPdfDocument, page_index: int) -> tuple[float, float]:
    size = doc.pagePointSize(page_index)
    width, height = float(size.width()), float(size.height())
    if not (0 < width < math.inf and 0 < height < math.inf):
        raise PdfLayoutError("PDF 页面尺寸无效。")
    return width, height


def extract_pdf_page_texts(file_path: str | Path, *, max_pages=None, cancel_event=None) -> list[str]:
    """Read pages under the viewer lock. Workers must close their thread's cache on exit."""
    path, source = _pdf_source(file_path)
    with _pdf_document(path, source) as doc:
        count = doc.pageCount()
    pages = []
    for index in range(count if max_pages is None else min(count, max_pages)):
        if cancel_event is not None and cancel_event.is_set():
            break
        # Release the QtPdf lock between pages so reader navigation can interleave.
        with _pdf_document(path, source) as doc:
            pages.append(doc.getAllText(index).text().strip())
    return pages


def get_pdf_page_sizes(file_path: str | Path) -> list[dict]:
    path, source = _pdf_source(file_path)
    with _pdf_document(path, source) as doc:
        pages = []
        for index in range(doc.pageCount()):
            width, height = _page_size(doc, index)
            pages.append({"page": index + 1, "width": width, "height": height})
        return pages


def _selection_boxes(selection):
    rects = []
    for polygon in selection.bounds():
        if polygon.isEmpty():
            continue
        rect = polygon.boundingRect()
        if rect.width() <= 0 and rect.height() <= 0:
            continue
        # Preserve thin horizontal strokes (e.g. en-dash / minus table cells) whose
        # PDF bounding rect reports zero height and would otherwise fail isEmpty().
        if rect.height() <= 0:
            rect = QRectF(rect.x(), rect.y() - 0.5, rect.width(), 1.0)
        elif rect.width() <= 0:
            rect = QRectF(rect.x() - 0.5, rect.y(), 1.0, rect.height())
        rects.append(rect)
    return rects


def _row_geometry(rects, page_width: float, page_height: float):
    boxes = iter(rects)
    first = next(boxes)
    left, top, right, bottom = first.getCoords()
    # Both gutter rules in _split_row require at least this much whitespace.
    # If every box joins the preceding span, even out of order, no sort is needed.
    gap = page_width * 0.032
    may_split = False
    for box in boxes:
        x0, y0, x1, y1 = box.getCoords()
        if x0 - right > gap or left - x1 > gap:
            may_split = True
        if x0 < left:
            left = x0
        if y0 < top:
            top = y0
        if x1 > right:
            right = x1
        if y1 > bottom:
            bottom = y1
    x, y = _round(left / page_width), _round(top / page_height)
    return x, y, _round(_round(right / page_width) - x), _round(_round(bottom / page_height) - y), may_split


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
            x, y, w, h, _ = _row_geometry([run], page_width, page_height)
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
    with _pdf_document(path, source) as doc:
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
            with _PAGE_CACHE_LOCK:
                cached = (_PAGE_CACHE.get((source, page_number, True, _DEFAULT_IMAGE_WIDTH))
                          or _PAGE_CACHE.get((source, page_number, False, _DEFAULT_IMAGE_WIDTH)))
            raw_text = cached.layout["raw_text"] if cached else doc.getAllText(index).text()
            context = extract_selection_context(raw_text, text, start_idx=start, end_idx=end, window_chars=240)
        return {"text": text, "rects": _selection_rects(selection, width, height),
                "start_idx": start, "end_idx": end, "context_text": context}


def _clean_line(text: str) -> str:
    # QtPdf can mark a discretionary hyphen inside a multi-row selection with U+FFFE.
    return " ".join((text or "").replace("\x00", "").replace("\ufffe", "").split()).strip()


def _line_selection(doc, page_index: int, start: int, length: int):
    try:
        return doc.getSelectionAtIndex(page_index, start, length)
    except Exception:
        return None


def _split_row(doc, page_index: int, start: int, content: str, bounds: list,
               page_width: float, cancel_event=None) -> list[tuple[int, int, list]]:
    """Map horizontal gaps back to contiguous ranges in Qt's text stream."""
    # Mixed horizontal/vertical boxes (e.g. rotated table headers) or multi-row
    # selections cannot be split by 1D x-cuts alone.
    thicknesses = [min(box.width(), box.height()) for box in bounds if box.width() > 0 and box.height() > 0]
    min_thick = max(thicknesses) if thicknesses else 8.0
    has_vertical = any(box.height() > box.width() * 2.5 and box.width() < page_width * 0.04 for box in bounds)
    multi_y = max(box.bottom() for box in bounds) - min(box.top() for box in bounds) > max(2.8 * min_thick, 16.0)
    if has_vertical or multi_y:
        mixed = _split_mixed_row(doc, page_index, start, content, min_thick, page_width, cancel_event)
        if mixed:
            return mixed
    ordered = sorted(bounds, key=lambda box: box.left())
    right = ordered[0].right()
    left = ordered[0].left()
    margin_limit = max(3 * min(ordered[0].width(), ordered[0].height()), page_width * 0.032)
    threshold = max(3 * min_thick, page_width * 0.032)
    cuts = []
    for box in ordered[1:]:
        # The small type in a line-number column can be much shorter than
        # the adjacent text. Measure that gutter against the margin ink.
        limit = threshold
        if right < page_width * 0.14 and right - left < page_width * 0.045:
            limit = margin_limit
        edge = box.left()
        if edge - right > limit:
            cuts.append((edge + right) / 2)
        right = max(right, box.right())
    if not cuts:
        return []

    # Keep a numbered display equation together with its right-hand tag.
    if left > page_width * 0.14 and re.search(r"=.*\s\(\d+[a-z]?\)\s*$", content):
        return []

    def boxes_at(lo, hi):
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError
        selection = _line_selection(doc, page_index, start + lo, hi - lo)
        return _selection_boxes(selection) if selection is not None else []

    # Most manuscript rows need just one short lookup. Reuse the remaining
    # boxes only after confirming the first token really is the leftmost ink.
    number = re.match(r"(\d{1,4})\s+(?=\S)", content)
    if (number and len(cuts) == 1 and bounds[0] == ordered[0] and ordered[1].left() > cuts[0]
            and boxes_at(0, number.end(1)) == [bounds[0]]):
        return [(0, number.end(1), bounds[:1]), (number.end(), len(content.rstrip()), bounds[1:])]

    # PDF stream order can jump back to the margin in the middle of an
    # author list. Bisect only spans crossing a cut, even without whitespace.
    parts = []

    def visit(lo, hi, boxes):
        if not boxes:
            return not _clean_line(content[lo:hi])
        col = bisect_right(cuts, min(b.left() for b in boxes))
        if hi - lo > 1 and col < len(cuts) and max(b.right() for b in boxes) > cuts[col]:
            mid = (lo + hi) // 2
            # Prefer whole words, so short cells do not need glyph lookups.
            space = content.rfind(" ", lo + 1, mid + 1)
            if space > lo:
                mid = space
            return visit(lo, mid, boxes_at(lo, mid)) and visit(mid, hi, boxes_at(mid, hi))
        if parts and parts[-1][0] == col:
            parts[-1][2] = hi
            parts[-1][3].extend(boxes)
        else:
            parts.append([col, lo, hi, boxes])
        return True

    # A failed sub-selection must never silently discard part of the text.
    try:
        if not visit(0, len(content), bounds):
            return []
    finally:
        del visit  # Break the recursive closure holding the thread-affine document.
    ranges = []
    for _, lo, hi, boxes in parts:
        piece = content[lo:hi]
        if piece.strip():
            ranges.append((lo + len(piece) - len(piece.lstrip()), lo + len(piece.rstrip()), boxes))
    return ranges


def _split_mixed_row(doc, page_index: int, start: int, content: str, min_thick: float,
                     page_width: float, cancel_event=None) -> list[tuple[int, int, list]]:
    """Split a multi-orientation or multi-row selection into independent table cells."""
    tokens = list(re.finditer(r"\S+", content))
    if len(tokens) < 2:
        return []
    h_gap = max(2.2 * min_thick, page_width * 0.018)
    cells = []
    cur_lo = cur_hi = None
    cur_boxes = []
    prev = None
    for match in tokens:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError
        lo, hi = match.span()
        sel = _line_selection(doc, page_index, start + lo, hi - lo)
        boxes = _selection_boxes(sel) if sel is not None else []
        if not boxes:
            return []
        left = min(b.left() for b in boxes)
        right = max(b.right() for b in boxes)
        top = min(b.top() for b in boxes)
        bottom = max(b.bottom() for b in boxes)
        bw, bh = right - left, bottom - top
        vert = bh > bw * 1.8 and bw < page_width * 0.035
        new_cell = False
        if prev is not None:
            p_left, p_right, p_top, p_bottom, p_w, p_h, p_vert = prev
            if vert != p_vert:
                new_cell = True
            elif vert:
                same_col = abs((left + right) / 2 - (p_left + p_right) / 2) <= max(1.8 * max(bw, p_w), 8.0)
                v_limit = max(3.0 * max(bw, p_w), 18.0)
                if not same_col or top > p_bottom + v_limit or bottom < p_top - v_limit:
                    new_cell = True
            else:
                same_y = abs((top + bottom) / 2 - (p_top + p_bottom) / 2) <= max(1.2 * max(bh, p_h), 6.0)
                if not same_y or left - p_right > h_gap or left < p_left - 2.0:
                    new_cell = True
        if new_cell and cur_lo is not None:
            cells.append((cur_lo, cur_hi, cur_boxes))
            cur_lo, cur_hi, cur_boxes = lo, hi, list(boxes)
        else:
            if cur_lo is None:
                cur_lo = lo
            cur_hi = hi
            cur_boxes.extend(boxes)
        prev = (left, right, top, bottom, bw, bh, vert)
    if cur_lo is not None:
        cells.append((cur_lo, cur_hi, cur_boxes))
    return cells if len(cells) >= 2 else []


def _split_sparse_row(doc, page_index: int, start: int, content: str, box_h: float,
                      page_width: float, cancel_event=None) -> list[tuple[int, int, list]]:
    """Split a single wide QtPdf selection box whose words hide wide table column voids."""
    tokens = list(re.finditer(r"\S+", content))
    if len(tokens) < 2:
        return []
    gap_limit = max(4.5 * box_h, page_width * 0.045)
    cells = []
    cur_lo = cur_hi = None
    cur_boxes = []
    prev_right = None
    for match in tokens:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError
        lo, hi = match.span()
        sel = _line_selection(doc, page_index, start + lo, hi - lo)
        boxes = _selection_boxes(sel) if sel is not None else []
        if not boxes:
            return []
        left = min(b.left() for b in boxes)
        right = max(b.right() for b in boxes)
        if prev_right is not None and left - prev_right > gap_limit:
            cells.append((cur_lo, cur_hi, cur_boxes))
            cur_lo, cur_hi, cur_boxes = lo, hi, list(boxes)
        else:
            if cur_lo is None:
                cur_lo = lo
            cur_hi = hi
            cur_boxes.extend(boxes)
        prev_right = right
    if cur_lo is not None:
        cells.append((cur_lo, cur_hi, cur_boxes))
    return cells if len(cells) >= 2 else []


_SUPERSCRIPT_CANDIDATE_RE = re.compile(
    r"(?:(?<![\d.])(?:(?<=[A-Za-z)\]}%’”\"'.,;:])|(?<=\s))|^)"
    r"([-–−]?\d+(?:\s*[,–—-]\s*\d+)*)"
    r"(?=$|[\s.,;:)\]’”\"'†‡*])"
)


_SUB_DIGITS = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def _annotate_superscripts(doc, page_index: int, start: int, content: str, bounds: list,
                           cancel_event=None) -> str | None:
    """Wrap geometrically raised superscripts in <sup>...</sup> and convert lowered chemical/math subscripts."""
    if len(bounds) < 2 or not content or not any(ch.isdigit() for ch in content):
        return None
    h_boxes = [b for b in bounds if b.height() >= 3.5 and b.width() > 0]
    if not h_boxes:
        return None
    ref_h = max(b.height() for b in h_boxes)
    main_boxes = [b for b in h_boxes if b.height() >= 0.72 * ref_h]
    if not main_boxes:
        return None
    main_bot = median(b.bottom() for b in main_boxes)
    main_top = median(b.top() for b in main_boxes)
    has_raised = any(
        1.5 <= b.height() <= 0.85 * ref_h
        and b.bottom() <= main_bot - max(1.5, 0.22 * ref_h)
        and b.top() <= main_top + 0.30 * ref_h
        for b in bounds
    )
    has_lowered = any(
        1.5 <= b.height() <= 0.85 * ref_h
        and b.top() >= main_top + max(1.8, 0.25 * ref_h)
        for b in bounds
    )
    if not has_raised and not has_lowered:
        return None

    hits = []
    for match in _SUPERSCRIPT_CANDIDATE_RE.finditer(content):
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError
        lo, hi = match.span(1)
        if lo == 0 and hi < len(content) and not content[hi].isspace():
            continue
        msel = _line_selection(doc, page_index, start + lo, hi - lo)
        mboxes = _selection_boxes(msel) if msel is not None else []
        if not mboxes:
            continue
        m_top = min(b.top() for b in mboxes)
        m_bot = max(b.bottom() for b in mboxes)
        m_h = m_bot - m_top
        if m_h > 0.85 * ref_h or m_h >= ref_h - 0.5:
            continue
        idx = lo - 1
        while idx >= 0 and (content[idx].isspace() or content[idx] in ".,;:'\"’”"
                            or any(a <= idx < b for a, b, _ in hits)):
            idx -= 1
        if idx < 0:
            idx = hi
            while idx < len(content) and (content[idx].isspace() or content[idx] in ".,;:'\"’”"):
                idx += 1
            if idx >= len(content):
                continue
        psel = _line_selection(doc, page_index, start + idx, 1)
        pboxes = _selection_boxes(psel) if psel is not None else []
        if not pboxes:
            continue
        p_top = min(b.top() for b in pboxes)
        p_bot = max(b.bottom() for b in pboxes)
        p_h = p_bot - p_top
        is_desc = content[idx] in "gjpqy()[]"
        min_lift = max(2.6, 0.36 * p_h) if is_desc else max(1.5, 0.25 * p_h)
        token = match.group(1)
        if has_raised and m_bot <= p_bot - min_lift and m_top <= p_top + max(0.8, 0.15 * p_h):
            hits.append((lo, hi, f"<sup>{token}</sup>"))
        elif (has_lowered and lo > 0 and content[lo - 1].isalpha()
              and re.fullmatch(r"\d{1,3}", token)
              and m_top >= p_top + max(2.0, 0.32 * p_h) and m_bot >= p_bot + 0.4):
            hits.append((lo, hi, token.translate(_SUB_DIGITS)))
    if not hits:
        return None
    parts = []
    pos = 0
    for lo, hi, replacement in hits:
        parts.append(content[pos:lo])
        parts.append(replacement)
        pos = hi
    parts.append(content[pos:])
    return _clean_line("".join(parts))


def _extract_lines(doc: QPdfDocument, page_index: int, raw_text: str,
                   page_width: float, page_height: float, cancel_event=None) -> list[dict]:
    lines = []
    offset = 0
    pdf_drift = 0
    # QtPdf / PDFium emits U+FFFE for every discretionary line-break hyphen
    # without a newline, which can merge body lines across columns or into
    # footers. Split every U+FFFE while keeping exact PDF character offsets.
    if "\ufffe" in raw_text:
        segments = re.findall(r"[^\r\n\ufffe]*(?:\r\n|\r|\n|\ufffe)|[^\r\n\ufffe]+", raw_text)
    else:
        segments = raw_text.splitlines(keepends=True)
    for raw_segment in segments:
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError
        hyphen_break = raw_segment.endswith("\ufffe")
        content = raw_segment.rstrip("\r\n\ufffe")
        start = offset
        offset += len(raw_segment)
        text = _clean_line(content)
        if not text:
            continue
        # Include the trailing U+FFFE glyph so the line box also covers the printed hyphen.
        sel_len = len(content) + (1 if hyphen_break else 0)
        sel_start = max(0, start + pdf_drift)
        selection = _line_selection(doc, page_index, sel_start, sel_len)
        if selection is None and hyphen_break:
            sel_len = len(content)
            selection = _line_selection(doc, page_index, sel_start, sel_len)
        if selection is None:
            continue
        # QtPdf's internal PDFium text buffer can drift by +/-1+ chars from getAllText()
        # around certain math symbols/ligatures, clipping the last glyph on every later line.
        probe = content[:min(len(content), 16)]
        text_fn = getattr(selection, "text", None)
        if len(probe) >= 3 and callable(text_fn):
            sel_text = text_fn()
            if isinstance(sel_text, str) and not sel_text.startswith(probe):
                win_start = max(0, sel_start - 8)
                win_sel = _line_selection(doc, page_index, win_start, sel_len + 20)
                win_text_fn = getattr(win_sel, "text", None) if win_sel is not None else None
                if callable(win_text_fn):
                    pos = win_text_fn().find(probe)
                    if pos >= 0:
                        sel_start = win_start + pos
                        pdf_drift = sel_start - start
                        reselected = _line_selection(doc, page_index, sel_start, sel_len)
                        if reselected is not None:
                            selection = reselected
        try:
            bounds = _selection_boxes(selection)
        except Exception:
            bounds = []
        if not bounds:
            continue
        # QtPdf/PDFium can attach a 0/1pt discretionary hyphen glyph from the end of
        # the preceding line onto the selection right after U+FFFE. Drop any tiny
        # floating dash strictly above the main line so it never overlaps the row above.
        if len(bounds) >= 2:
            main = [b for b in bounds if b.height() >= 3.5]
            if main:
                main_top = min(b.top() for b in main)
                cleaned_bounds = [
                    b for b in bounds
                    if not (b.height() <= 2.0 and b.width() <= 8.0 and b.bottom() <= main_top - 1.5)
                ]
                if cleaned_bounds:
                    bounds = cleaned_bounds
        x, y, w, h, may_split = _row_geometry(bounds, page_width, page_height)
        row = {"text": text, "x": x, "y": y, "w": w, "h": h}
        if hyphen_break:
            row["_hyphen_break"] = True
        parts = None
        if may_split and not _is_header_footer(row):
            parts = _split_row(doc, page_index, sel_start, content, bounds, page_width, cancel_event)
        elif (len(bounds) == 1 and w >= 0.22 and len(content) >= 10
              and not _is_header_footer(row)
              and bounds[0].width() > len(content) * max(bounds[0].height() * 0.68, 4.5)):
            parts = _split_sparse_row(
                doc, page_index, sel_start, content, bounds[0].height(), page_width, cancel_event,
            )
        if not parts:
            row["id"] = f"l{len(lines)}"
            if sel_start != start:
                row["pdf_drift"] = sel_start - start
            row["start_idx"], row["end_idx"] = start, start + len(content)
            if not _is_header_footer(row):
                tagged = _annotate_superscripts(doc, page_index, sel_start, content, bounds, cancel_event)
                if tagged:
                    row["_tagged"] = tagged
            lines.append(row)
            continue
        for idx, (lo, hi, boxes) in enumerate(parts):
            x, y, w, h, _ = _row_geometry(boxes, page_width, page_height)
            entry = {
                "id": f"l{len(lines)}", "text": _clean_line(content[lo:hi]),
                "x": x, "y": y, "w": w, "h": h,
                "start_idx": start + lo, "end_idx": start + hi, "_split": True,
            }
            if sel_start != start:
                entry["pdf_drift"] = sel_start - start
            if hyphen_break and idx == len(parts) - 1:
                entry["_hyphen_break"] = True
            if not _is_header_footer(entry):
                tagged = _annotate_superscripts(doc, page_index, sel_start + lo, content[lo:hi], boxes, cancel_event)
                if tagged:
                    entry["_tagged"] = tagged
            lines.append(entry)
    return lines


_CAPTION_RE = re.compile(r"^(?:Extended\s+Data\s+Fig\.?|Figure|Fig\.?|Scheme)\s+[A-Za-z]?\d+[A-Za-z]?\b", re.I)
_TABLE_RE = re.compile(r"^Table\s+[A-Za-z]?\d+[A-Za-z]?\b(?!\s*[)\],;])", re.I)
_SECTION_NUMBER_RE = re.compile(r"^(?:(?:\d+|[A-Z])(?:\.\d+)+\.?|\d+[.)])(?=\s|$)")
_HEADING_RE = re.compile(_SECTION_NUMBER_RE.pattern + r"\s+\d*[A-Z\u3400-\u9fff]")
_SECTION_RE = re.compile(
    r"(?:Abstract|Plain Language Summary|Introduction|Background|Methods?|Materials and Methods|"
    r"Results?(?: and Discussion)?|Discussion|Conclusions?|References|Acknowledg(?:e)?ments?|"
    r"Key Points|Supporting Information|Correspondence to|Citation|"
    r"Author Contributions|Research Article)\b\s*[:：]?", re.I,
)
_RUN_IN_RE = re.compile(r"^(?:Abstract|Plain Language Summary|Key Points)\b", re.I)
_HEADER_RE = re.compile(
    r"10\.\d{4,9}/|^.{0,30}\bJournal of\b|^Page \d+\b|(?:^|\s)\d+\s+of\s+\d+\s*$|"
    r"^(?:\d+\s+)?(?:(?-i:[A-Z])[\w.'’‐-]*\s+){1,4}et al\.\s*(?:$|[|/–—]|\d+\s*$)", re.I,
)
_CONTACT_RE = re.compile(r"(?:(?:doi:\s*)?10\.\d{4,9}/\S+|(?:https?://|www\.)\S+|\S+@\S+\.\S+)", re.I)
_REFERENCE_RE = re.compile(
    r"^(?:[A-Z][\w'’‐-]+, [A-Z]\..*|[A-Z]{2,}(?:[\s,&/-]+[A-Z][A-Za-z&.-]*)*) \((?:19|20)\d{2}[a-z]?\)\."
)
_WRAPPED_URL_RE = re.compile(r"https?://(?:\S*[./‐-])?$")
_BULLET_RE = re.compile(r"^(?:[•‣●\uf0b7◦▪▫▸▹◆◇]|[-–—]\s)")
_NUMBERED_ITEM_RE = re.compile(r"^\d{1,2}[.)]\s+[A-Z\u3400-\u9fff]")
_FIELD_RE = re.compile(
    r"^(?i:Title|Authors?|Author \d+|\*?Corresponding Author|All Author's Institution|"
    r"E-mail(?: and ORCID of the authors)?|ORCID|Tel|Contact Address|Keywords)\s*[:：]|^[a-z]\.\s+[A-Z]"
)
_PURE_NUMBER_RE = re.compile(r"^[\W\d_]+$")
_PANEL_RE = re.compile(r"^(?:\(?[a-zA-Z]\)?|[a-zA-Z]\)|\([a-zA-Z]\)|R[²2]\s*=\s*[\d.]+)$")


def _is_header_footer(line: dict, next_y: float | None = None) -> bool:
    x, y, w, h = (line[k] for k in "xywh")
    # Full lines of running prose can reach into the margin in compact journals.
    if (h > 0 and (y < .085 or y + h > .945) and .015 < y < .985 and w > .20
            and len(re.findall(r"\b[a-z]{3,}\b", line["text"])) >= 5
            and not _HEADER_RE.search(line["text"])):
        return False
    if y < 0.055 or y + h > 0.945 or (w < 0.03 and h > 0.20 and (x < 0.04 or x + w > 0.96)):
        return True
    if y >= 0.085:
        return False
    # A short journal masthead can use a larger display face than the article title.
    masthead = w < .30 and x < .20 and len(line["text"].split()) <= 4 and line["text"].islower()
    return bool(_HEADER_RE.search(line["text"]) or (
        y < 0.075 and (h < 0.022 or masthead) and next_y is not None and next_y - y - h > 0.018
        and not _SECTION_RE.fullmatch(line["text"]) and not _HEADING_RE.match(line["text"])
    ))


def _gutters(lines: list[dict]) -> list[tuple[float, float]]:
    """Project line intervals, ranking clear cuts before cuts obscured by a title/caption."""
    narrow = [line for line in lines if line["w"] < 0.72]
    starts = sorted(line["x"] for line in narrow)
    ends = sorted(line["x"] + line["w"] for line in narrow)
    candidates = []
    for count, left in enumerate(ends, 1):
        if count < 2 or left < 0.08 or (count < len(ends) and ends[count] == left):
            continue
        # Of the intervals that have started, all but `count` span this cut.
        started = bisect_right(starts, left)
        if len(starts) - started < 2:
            break
        right = starts[started]
        if right <= 0.94 and right - left >= 0.015 - 1e-9:
            candidates.append((started - count, left - right, left, right))
    return [(left, right) for _, _, left, right in sorted(candidates)]


def _mark_table_rows(left: list[dict], right: list[dict]) -> None:
    # Baselines alone are not enough: a journal sidebar can line up with
    # every row of the main text. Require repeated labels, split cells, or numbered table rows.
    labels = [a for a in left if a.get("_split") or a["text"].endswith((":", "："))]
    if len(labels) >= 2 and len(labels) * 2 >= len(left):
        rows = [(a, b) for a in labels for b in right if _same_row(a, b)]
        if len(rows) >= 2:
            for a, b in rows:
                a["_cell_start"] = b["_cell_start"] = True
            return
    numbered = [a for a in left if _NUMBERED_ITEM_RE.match(a["text"])]
    if len(numbered) >= 3:
        rows = [(a, b) for a in numbered for b in right if _same_row(a, b)]
        if len(rows) >= 3:
            for a, b in rows:
                a["_cell_start"] = b["_cell_start"] = True


def _cut_columns(ordered: list[dict], depth: int = 0) -> list[list[dict]]:
    if depth >= 7 or len(ordered) < 4:
        return [ordered] if ordered else []
    for left_edge, right_edge in _gutters(ordered):
        def spans(line):
            return line["w"] >= 0.72 or (line["x"] < right_edge and line["x"] + line["w"] > left_edge)

        groups, pending = [], []
        for spanning, band in groupby(ordered, spans):
            rows = list(band)
            if not spanning:
                left = [line for line in rows if line["x"] < right_edge]
                right = [line for line in rows if line["x"] >= right_edge]
                # A real gutter needs two coexisting flows, not just a few
                # short lines above an indented equation or a signature.
                if (len(left) >= 2 and len(right) >= 2
                        and not _same_row(left[0], left[-1]) and not _same_row(right[0], right[-1])
                        and left[0]["y"] < right[-1]["y"] + right[-1]["h"]
                        and right[0]["y"] < left[-1]["y"] + left[-1]["h"]):
                    _mark_table_rows(left, right)
                    # Keep short title/caption continuations above the first
                    # paired row with their spanning lead, outside the cells.
                    prefix = next((i for i, row in enumerate(rows) if row.get("_cell_start")), 0)
                    # A short tail of a spanning paragraph can sit above both columns.
                    if (not prefix and pending and len(left) >= 3 and rows[0] is left[0]
                            and left[0]["text"][:1].islower()
                            and abs(left[0]["x"] - pending[-1]["x"]) < .015
                            and _gap(pending[-1], left[0]) < .006
                            and _gap(left[0], left[1]) > .018 and _gap(left[0], right[0]) > .018):
                        prefix = 1
                    if prefix:
                        pending.extend(rows[:prefix])
                        left = [line for line in rows[prefix:] if line["x"] < right_edge]
                        right = [line for line in rows[prefix:] if line["x"] >= right_edge]
                        for line in pending:
                            line["_full_width"] = True
                    if pending:
                        groups.extend(_cut_columns(pending, depth + 1) if len(pending) < len(ordered) else [pending])
                        pending = []
                    groups.extend(_cut_columns(left, depth + 1))
                    groups.extend(_cut_columns(right, depth + 1))
                    continue
            pending.extend(rows)
        if groups:
            if pending:
                groups.extend(_cut_columns(pending, depth + 1) if len(pending) < len(ordered) else [pending])
            return groups
    return [ordered]


def _split_bands(ordered: list[dict]) -> list[list[dict]]:
    """Split vertically separated layout regions (e.g. figures, full-width captions, and two-column prose)."""
    if len(ordered) < 4:
        return [ordered] if ordered else []
    bands: list[list[dict]] = []
    current: list[dict] = [ordered[0]]
    max_bottom = ordered[0]["y"] + ordered[0]["h"]
    band_is_caption = False
    for idx in range(1, len(ordered)):
        line = ordered[idx]
        gap = line["y"] - max_bottom
        is_caption = bool((_CAPTION_RE.match(line["text"]) or _TABLE_RE.match(line["text"]))
                          and not re.match(
                              r"^(?:Extended\s+Data\s+Fig\.?|Figure|Fig\.?|Scheme)\s+[A-Za-z]?\d+[A-Za-z]?\s+"
                              r"(?:in|of|and|to|for|with|shows?|illustrates?|presents?|compares?)\b",
                              line["text"], re.I,
                          ))
        spanning_caption = is_caption and (
            line["w"] >= 0.50
            or any(_same_row(line, other) and other["x"] >= 0.48 for other in ordered[idx + 1:idx + 4])
        )
        if gap >= 0.038 or (spanning_caption and gap >= 0.008) or (band_is_caption and gap >= 0.018):
            bands.append(current)
            current = [line]
            max_bottom = line["y"] + line["h"]
            band_is_caption = spanning_caption
        else:
            current.append(line)
            bottom = line["y"] + line["h"]
            if bottom > max_bottom:
                max_bottom = bottom
    bands.append(current)
    return bands


def _column_groups(lines: list[dict]) -> list[list[dict]]:
    ordered = sorted(lines, key=lambda line: (line["y"], line["x"]))
    numbers = [line for line in ordered if line["x"] + line["w"] < 0.14 and line["w"] < 0.045
               and re.fullmatch(r"\d{1,4}", line["text"])]
    # On a landscape table sheet, the only numbered lines may be the
    # caption and the blank line below the table. Require both clues.
    table_margin = (len(numbers) in (2, 3) and all(a["x"] + a["w"] < 0.08 for a in numbers)
                    and any(_TABLE_RE.match(a["text"]) and _same_row(numbers[0], a) for a in ordered))
    if len(numbers) >= 4 or table_margin:
        steps = sum(1 <= int(b["text"]) - int(a["text"]) <= 5 for a, b in zip(numbers, numbers[1:]))
        if steps >= 0.75 * (len(numbers) - 1):
            for line in numbers:
                line["_kind"] = "header_footer"
    headers, body, footers = [], [], []
    for i, line in enumerate(ordered):
        next_y = ordered[i + 1]["y"] if i + 1 < len(ordered) else None
        if line.get("_kind") == "header_footer" or _is_header_footer(line, next_y):
            margin = headers if line["y"] < 0.085 else footers
            margin.append([{**line, "_kind": "header_footer"}])
        else:
            body.append(line)
    groups = list(headers)
    for band in _split_bands(body):
        groups.extend(_cut_columns(band))
    groups.extend(footers)
    return groups


def _same_row(a: dict, b: dict) -> bool:
    height = min(a["h"], b["h"])
    overlap = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    centers = (a["y"] + a["h"] / 2) - (b["y"] + b["h"] / 2)
    return abs(centers) <= 0.45 * height or overlap >= 0.5 * height


def _is_vertical_line(line: dict) -> bool:
    return (line["w"] < 0.035 and line["h"] >= 0.035
            and line["h"] > line["w"] * 2.5 and len(line["text"]) >= 3)


def _merge_fragments(group: list[dict], page_width: float, *, max_gap_pt: float | None = None) -> list[dict]:
    """Join superscripts and icon-separated runs only inside an established column."""
    merged = []
    limit = (max_gap_pt / page_width) if max_gap_pt is not None else max(9.0 / page_width, 0.014)
    start = 0
    while start < len(group):
        if _is_vertical_line(group[start]):
            merged.append(group[start])
            start += 1
            continue
        end = start + 1
        while end < len(group) and not _is_vertical_line(group[end]) and _same_row(group[start], group[end]):
            end += 1
        # A raised marker can precede both of its neighbours in y order.
        row = sorted(group[start:end], key=lambda item: item["x"])
        start = end
        merged.append(row[0])
        for b in row[1:]:
            a = merged[-1]
            gap = b["x"] - a["x"] - a["w"]
            inline_frac = (-12.0 / page_width <= gap < -2.0 / page_width
                           and b["x"] + b["w"] > a["x"] + a["w"] + 0.04
                           and b["x"] > a["x"] + 0.04)
            if (not ((-2.0 / page_width <= gap <= limit) or inline_frac)
                    or (b.get("_split") and gap >= 0.014)
                    or (a["w"] > 0.20 and b["w"] > 0.15 and gap > 0.008)):
                merged.append(b)
                continue
            top = min(a["y"], b["y"])
            separator = ("/" if inline_frac else
                         "" if b["text"].startswith((",", ".", ";", ":", ")", "]")) else " ")
            entry = {
                **a, "text": a["text"] + separator + b["text"], "y": top,
                "w": _round(max(a["w"], b["x"] + b["w"] - a["x"])),
                "h": _round(max(a["y"] + a["h"], b["y"] + b["h"]) - top),
                "start_idx": min(a["start_idx"], b["start_idx"]),
                "end_idx": max(a["end_idx"], b["end_idx"]),
            }
            if a.get("_tagged") or b.get("_tagged"):
                b_tag = b.get("_tagged", b["text"])
                tag_sep = ("/" if inline_frac else
                           "" if (separator == "" or (b_tag.startswith("<sup>") and gap <= 2.5 / page_width)) else " ")
                entry["_tagged"] = a.get("_tagged", a["text"]) + tag_sep + b_tag
            merged[-1] = entry
    return merged


def _author_list(text: str) -> bool:
    # PDFium can flatten superscript affiliation lists into "Smitha,b,c, Jonesd".
    text = re.sub(r"(?<=[a-z])(?:,[a-z])+(?=, | and | & |$)", "", text)
    # Require evidence beyond title case: affiliation markers, initials, or a list.
    if not re.search(r"[a-z]\s*[\d¹²³⁰⁴-⁹]|(?:^| )[A-Z]\.|, ", text):
        return False
    names = re.sub(r"(?<=[a-z])\s*[\d¹²³⁰⁴-⁹]+(?:,\s*\d+)*(?:,?[*†‡])?", "", text)
    parts = re.split(r"\s*(?:,\s*(?:and\s+)?| & | and )\s*", names.strip(" ,"))
    return all(re.fullmatch(r"(?:[A-Z][a-zA-Z.'‐-]* ){1,3}[A-Z][a-zA-Z'‐-]+", name)
               for name in parts)


def _looks_like_figure_label(text: str) -> bool:
    if (len(text) > 70 or len(text.split()) > 10 or _PURE_NUMBER_RE.fullmatch(text)
            or _BULLET_RE.match(text) or _author_list(text)):
        return False
    if _PANEL_RE.fullmatch(text.strip()) or re.fullmatch(r"[\d.,%+\-–—=/() ]+", text):
        return False
    if re.search(r"(?:https?://|doi\.org/|10\.\d{4,9}/|@\w+|\b\d{4}\b|^(?:Received|Accepted)\b)", text, re.I):
        return False
    if re.match(r"^(?:View|Submit|Download|Access)\s+.*\b(?:articles?|material|data|journal|PDF|full text)\b", text, re.I):
        return False
    if re.search(r"\d", text) and ("," in text or re.search(r"\b\d+\b", text)):
        return False
    if not text[:1].isupper() and not re.match(r"[\u3400-\u9fff]", text):
        return False
    if re.search(r"[.,;:!?。，；：！？]$", text):
        return False
    return bool(re.search(r"[A-Za-z\u3400-\u9fff]", text))


def _looks_like_body_text(text: str) -> bool:
    return bool(len(text) > 120 or re.search(r"[.。!?！？]\s+\S", text)
                or _RUN_IN_RE.match(text)
                or (len(text) > 38 and _SECTION_RE.match(text) and len(re.findall(r"\b[a-z]{2,}\b", text)) >= 3))


_TRAILING_STOPWORD_RE = re.compile(
    r"\b(?:the|a|an|of|to|in|on|at|for|with|from|by|and|or|as|that|which|is|are|was|were|be|been|has|have|had)\s*$",
    re.I,
)


def _is_unnumbered_subheading(line: dict, prev: dict | None, following: dict | None,
                              col_bounds: tuple[float, float], gap_limit: float) -> bool:
    """Detect Nature/Science-style unnumbered flush-left subheadings above a prose paragraph."""
    if following is None or _is_vertical_line(line) or _is_vertical_line(following):
        return False
    prev_ok = prev is None or _gap(prev, line) > gap_limit or prev.get("_kind") == "heading"
    if not prev_ok:
        return False
    gap_below = _gap(line, following)
    if _same_row(line, following) or not (-0.002 <= gap_below <= gap_limit):
        return False
    col_left, col_right = col_bounds
    col_w = col_right - col_left
    if col_w < 0.25 or line["x"] > col_left + 0.015 or abs(line["x"] - following["x"]) > 0.015:
        return False
    text = line["text"]
    if (not (3 <= len(text) <= 95) or _looks_like_body_text(text) or _author_list(text)
            or not re.match(r"^[A-Z\u3400-\u9fff]", text)
            or text.endswith((".", "?", "!", ",", ";", ":", "。", "？", "！", "，", "；", "：", "-", "–", "—"))
            or text.count("(") != text.count(")")
            or re.search(r"[=±]|https?://|\b(?:19|20)\d{2}\b|^\d+\s+[a-z]", text)
            or _TRAILING_STOPWORD_RE.search(text)):
        return False
    next_text = following["text"].strip()
    if not next_text or (following["w"] < col_w * 0.60 and len(next_text) < 28):
        return False
    first_word = next_text.split()[0]
    if not re.match(r"^[A-Z0-9\u3400-\u9fff]", first_word):
        return False
    remaining = col_right - (line["x"] + line["w"])
    avg_char = line["w"] / max(len(text), 1)
    word_w = (len(first_word) + 1) * avg_char
    return line["w"] < col_w * 0.91 and remaining > max(word_w * 1.15, 0.032)


def _line_kind(line: dict, typical: float, *, starts_flow: bool, ends_flow: bool, large_pair: bool,
               prev: dict | None = None, following: dict | None = None,
               col_bounds: tuple[float, float] = (0.0, 1.0), gap_limit: float = 0.012) -> str:
    text = line["text"]
    if line.get("_cell_start") or _is_vertical_line(line):
        return "paragraph"
    if (_CAPTION_RE.match(text)
            and not re.match(
                r"^(?:Extended\s+Data\s+Fig\.?|Figure|Fig\.?|Scheme)\s+[A-Za-z]?\d+[A-Za-z]?\s+"
                r"(?:in|of|and|to|for|with|shows?|illustrates?|presents?|compares?)\b",
                text, re.I,
            )):
        return "figure_caption"
    if _TABLE_RE.match(text):
        return "table"
    if _BULLET_RE.match(text) or _CONTACT_RE.fullmatch(text):
        return "paragraph"
    if len(text) <= 140 and not text.endswith((",", ";", "，", "；")):
        # A section number's trailing dot is not a sentence boundary.
        # Unclosed parentheses or embedded citations belong to numbered table/list items, not headings.
        if ((_HEADING_RE.match(text) and text.count("(") <= text.count(")")
             and not re.search(r"\([^)]*(?:19|20)\d{2}", text)
             and not re.match(r"^\d+[.)]\s+[A-Z][\w'’‐-]+,\s+[A-Z]\.", text))
                or _SECTION_RE.fullmatch(text)):
            return "heading"
        if _looks_like_body_text(text):
            return "paragraph"
        if ((large_pair or (starts_flow and 1.45 * typical <= line["h"] <= 2.2 * typical))
                and not _author_list(text) and not re.match(r"^(?:\d+\s+[a-z]|[a-z(\[])", text)):
            return "heading"
        if _is_unnumbered_subheading(line, prev, following, col_bounds, gap_limit):
            return "heading"
    if starts_flow and ends_flow and _looks_like_figure_label(text):
        return "figure_label"
    return "paragraph"


def _join_lines(lines: list[dict], *, tagged: bool = False) -> str:
    text = ""
    prev_hyphen = False
    for line in lines:
        piece = line.get("_tagged", line["text"]) if tagged else line["text"]
        if not text:
            text = piece
        elif " " not in piece and _WRAPPED_URL_RE.search(text):
            text += piece
        elif prev_hyphen and re.search(r"[A-Za-z]$", text) and re.match(r"[A-Za-z]", piece):
            text += ("-" if piece[0].isupper() else "") + piece
        elif re.search(r"[A-Za-z][\-‐‑]$", text) and re.match(r"[A-Z]", piece):
            text += piece
        elif re.search(r"[A-Za-z][\-‐‑\u00ad]$", text) and re.match(r"[a-z]", piece):
            text = text[:-1] + piece
        elif piece.startswith((",", ".", ";", ":", ")", "]")):
            text += piece
        elif tagged and piece.startswith("<sup>") and re.search(r"[A-Za-z)\]}%]$", text):
            text += piece
        else:
            text += ("" if re.search(r"[\u3400-\u9fff]$", text) else " ") + piece
        prev_hyphen = bool(line.get("_hyphen_break"))
    if prev_hyphen and re.search(r"[A-Za-z]$", text):
        text += "-"
    return _clean_line(text)


_EQUATION_TAG_RE = re.compile(r"^[\(\[ð]\s*\d+[a-z]?\s*[\)\]Þ]$")
_MATH_OP_RE = re.compile(r"[=×÷±≈≠≤≥∑∏∫∂√∝∞→↔]")
_MATH_FUNCS = frozenset({
    "sin", "cos", "tan", "cot", "sec", "csc", "log", "ln", "exp", "min", "max",
    "lim", "sum", "avg", "var", "cov", "std", "err", "abs", "mod", "det", "arg",
    "dim", "sup", "inf", "sqrt", "mean", "med", "sgn", "erf", "diag", "rank", "prob",
})


def _has_prose_word(text: str) -> bool:
    if re.search(r"[\u3400-\u9fff]", text):
        return True
    words = re.findall(r"[A-Za-z]+", text)
    if any(len(w) >= 4 and not w.isupper() and w.lower() not in _MATH_FUNCS for w in words):
        return True
    lower3 = [w for w in words if len(w) >= 3 and w.islower() and w not in _MATH_FUNCS]
    return len(lower3) >= 2


def _is_math_equation_block(block: dict) -> bool:
    if block.get("kind") in {"header_footer", "figure_caption", "table"}:
        return False
    text = block["text"].strip()
    if not text or len(text) > 140 or _has_prose_word(text):
        return False
    if _EQUATION_TAG_RE.fullmatch(text):
        return True
    if _MATH_OP_RE.search(text):
        return True
    return bool(block["w"] < 0.35 and re.search(r"(?:^|\s)[A-Za-zα-ωΑ-Ω]\w{0,3}\s*[/+\-−]\s*[A-Za-z0-9α-ωΑ-Ω]", text))


def _mark_equation_blocks(blocks: list[dict]) -> None:
    """Keep display math formulas and their fraction/tag fragments untranslated."""
    anchors = []
    for block in blocks:
        if _is_math_equation_block(block):
            block["translatable"] = False
            if block["kind"] == "heading":
                block["kind"] = "paragraph"
            if _MATH_OP_RE.search(block["text"]) or _EQUATION_TAG_RE.fullmatch(block["text"].strip()):
                anchors.append(block)
    if not anchors:
        return
    for block in blocks:
        if not block.get("translatable") or block["kind"] in {"header_footer", "figure_caption", "table"}:
            continue
        if block["w"] >= 0.25 or _has_prose_word(block["text"]):
            continue
        cx = block["x"] + block["w"] / 2
        top, bot = block["y"], block["y"] + block["h"]
        for eq in anchors:
            eq_cx = eq["x"] + eq["w"] / 2
            if abs(cx - eq_cx) <= 0.35 and top <= eq["y"] + eq["h"] + 0.025 and bot >= eq["y"] - 0.025:
                block["translatable"] = False
                if block["kind"] == "heading":
                    block["kind"] = "paragraph"
                break


def _translatable(kind: str, text: str, after_citation: bool) -> bool:
    if kind == "header_footer":
        return False
    if _PANEL_RE.fullmatch(text.strip()):
        return False
    if kind != "paragraph":
        return True
    if _PURE_NUMBER_RE.fullmatch(text) or _CONTACT_RE.fullmatch(text) or _author_list(text):
        return False
    if after_citation or text.lower().startswith("citation:"):
        return not re.search(r"\b[A-Z][a-z'‐-]+,\s*[A-Z]\..*\b(?:19|20)\d{2}\b", text)
    return True


def _make_block(lines: list[dict], typical: float, after_citation: bool,
                col_bounds: tuple[float, float], page_width: float, single_column: bool) -> dict:
    kind = lines[0]["_kind"]
    text = _join_lines(lines)
    left = min(line["x"] for line in lines)
    top = min(line["y"] for line in lines)
    right = max(line["x"] + line["w"] for line in lines)
    bottom = max(line["y"] + line["h"] for line in lines)
    heights = [line["h"] for line in lines if 0.5 * typical <= line["h"] <= 2.2 * typical]
    font_size = median(heights) if heights else typical
    if kind == "paragraph":
        font_size = min(typical * 1.22, max(typical * 0.72, font_size))
    align = "left"
    if kind == "heading" and not _SECTION_NUMBER_RE.match(text):
        col_left, col_right = col_bounds
        center = (left + right) / 2
        # A long first row may fill the column; compare the row centers then.
        indented = (left > col_left + max(18.0 / page_width, 0.04)
                    and right - left < 0.78 * (col_right - col_left))
        centered_rows = len(lines) > 1 and any(abs(line["x"] - left) > 0.035 for line in lines) and all(
            _centered_title_pair(a, b, page_width) for a, b in zip(lines, lines[1:])
        )
        if ((indented or centered_rows)
                and (abs(center - (col_left + col_right) / 2) <= 0.035
                     or (single_column and abs(center - 0.5) <= 0.035))):
            align = "center"
    if (len(lines) == 1 and (single_column or lines[0].get("_full_width"))
            and kind in {"heading", "paragraph"} and not _SECTION_NUMBER_RE.match(text)
            and right - left < 0.45 and abs((left + right) / 2 - 0.5) <= 0.035):
        align = "center"
    if kind == "figure_label":
        align = "center"
    if kind == "table" and len(lines) == 1 and len(re.split(r"\s{2,}|\t", lines[0]["text"])) > 1:
        align = "justify"
    vertical = all(_is_vertical_line(line) for line in lines) and (right - left) < 0.035
    block = {
        "kind": kind,
        "text": text,
        "x": left,
        "y": top,
        "w": _round(right - left),
        "h": _round(bottom - top),
        "font_size_norm": _round(font_size),
        "align": align,
        "line_rects": [{"x": line["x"], "y": line["y"], "w": line["w"], "h": line["h"]} for line in lines],
        "start_idx": min(line["start_idx"] for line in lines),
        "end_idx": max(line["end_idx"] for line in lines),
        "translatable": _translatable(kind, text, after_citation),
    }
    if vertical:
        block["vertical"] = True
    if any(line.get("_tagged") for line in lines):
        tagged_text = _join_lines(lines, tagged=True)
        if tagged_text != text:
            block["tagged_text"] = tagged_text
    return block


def _gap(a: dict, b: dict) -> float:
    return b["y"] - a["y"] - a["h"]


def _centered_title_pair(a: dict, b: dict, page_width: float) -> bool:
    # x/w and y/h are normalized by page width and height respectively.
    center_delta = (a["x"] + a["w"] / 2) - (b["x"] + b["w"] / 2)
    return (abs(center_delta) <= max(20.0 / page_width, 0.045)
            and abs(a["h"] - b["h"]) <= 0.28 * a["h"]
            and not _same_row(a, b) and _gap(a, b) <= max(1.45 * a["h"], 0.018))


def _title_pair(a: dict, b: dict, typical: float, page_width: float) -> bool:
    if _is_vertical_line(a) or _is_vertical_line(b) or _looks_like_body_text(a["text"]) or _looks_like_body_text(b["text"]):
        return False
    if _author_list(b["text"]) or _HEADING_RE.match(b["text"]) or _SECTION_RE.fullmatch(b["text"]):
        return False
    height = min(a["h"], b["h"])
    indent = abs(a["x"] - b["x"])
    # On sparse cover sheets the title itself can dominate the median height.
    cover = a["y"] < 0.35 and height >= 0.0155 and indent > 0.035
    # Justified body rows also share a midpoint, even with a raised first line.
    inset = indent > 0.025 or (min(a["x"], b["x"]) > 0.14 and max(a["w"], b["w"]) < 0.70)
    if (height >= 1.35 * typical or cover) and inset and _centered_title_pair(a, b, page_width):
        return True
    # A short final row may lack descenders. A printed hyphen and a tight
    # baseline step provide stronger evidence than its ink height.
    wrapped = (a["y"] < .35 and a["h"] >= max(.0155, 1.35 * typical)
               and _gap(a, b) <= .45 * a["h"]
               and (a.get("_hyphen_break") or a["text"].endswith(("-", "‐", "‑"))
                    or (height >= 1.35 * typical and
                        (b["text"][:1].islower() or _TRAILING_STOPWORD_RE.search(a["text"])))))
    return ((height >= 1.45 * typical or wrapped) and indent <= 0.025
            and abs(a["h"] - b["h"]) <= 0.28 * a["h"]
            and not _same_row(a, b) and _gap(a, b) <= a["h"] * 0.85)


def _loose_gap(body: list[dict], pairs: list[bool], col_bounds: tuple[float, float] = (0.0, 1.0)) -> float | None:
    """Estimate leading from repeated, aligned body rows within one column."""
    if len(body) < 5 or col_bounds[1] - col_bounds[0] < 0.20:
        return None
    eligible = [not (pairs[i] or pairs[i + 1] or line.get("_cell_start")
                     or _HEADING_RE.match(line["text"]) or _SECTION_RE.fullmatch(line["text"])
                     or _CAPTION_RE.match(line["text"]) or _TABLE_RE.match(line["text"]))
                for i, line in enumerate(body)]
    # Equally spaced standalone sentences are not evidence of wrapping.
    gaps = [_gap(a, b) for i, (a, b) in enumerate(zip(body, body[1:]))
            if eligible[i] and eligible[i + 1] and abs(a["x"] - b["x"]) <= 0.015 and _gap(a, b) >= 0
            and not (_SENTENCE_END_RE.search(a["text"]) and _SENTENCE_END_RE.search(b["text"]))]
    if len(gaps) >= 4:
        spacing = median(gaps)
        if 0.013 <= spacing <= 0.038:
            stable = sum(0.75 * spacing <= gap <= 1.25 * spacing for gap in gaps)
            if stable >= 4 and stable * 2 >= len(gaps):
                return spacing * 1.28
    return None


def _has_horizontal_rule(ink, left: float, right: float, top: float, bottom: float) -> bool:
    if ink is None or bottom - top < 0.004:
        return False
    height, width = ink.shape
    # Stay strictly inside the vertical gap so anti-aliased text baselines never trigger.
    y0 = max(0, math.ceil(top * height))
    y1 = min(height, math.floor(bottom * height))
    x0 = max(0, int(left * width))
    x1 = min(width, math.ceil(right * width))
    if y1 <= y0 or x1 - x0 < 8:
        return False
    band = ink[y0:y1, x0:x1]
    return bool(band.mean(axis=1).max() >= 0.85)


def _continues(current: list[dict], line: dict, typical: float, gap_limit: float, after_citation: bool,
               col_bounds: tuple[float, float], *, loose: bool = False, ink=None) -> bool:
    first, prev = current[0], current[-1]
    kind = first["_kind"]
    if line.get("_cell_start") or _is_vertical_line(prev) or _is_vertical_line(line):
        return False
    if kind == "heading":
        return line["_kind"] == "heading" and line["_title_continuation"]
    if kind not in {"paragraph", "figure_caption", "table"} or line["_kind"] != "paragraph":
        return False
    if kind == "paragraph" and _author_list(first["text"]) and not _author_list(line["text"]):
        return False
    if _gap(prev, line) > gap_limit or _same_row(prev, line):
        return False
    left, right = col_bounds
    if _has_horizontal_rule(ink, min(prev["x"], line["x"]), max(prev["x"] + prev["w"], line["x"] + line["w"]),
                            prev["y"] + prev["h"], line["y"]):
        return False
    col_w = max(right - left, 0.01)
    indent_step = max(0.011, 0.9 * typical)
    prev_ended = bool(_SENTENCE_END_RE.search(prev["text"]))
    prev_initial = bool(re.search(r"\b[A-Z]\.$", prev["text"]))
    prev_short = prev["x"] + prev["w"] < right - max(0.12 * col_w, 0.05)
    if loose:
        # Indenting starts a paragraph; returning to the margin after its
        # first line does not, even if the indent exceeds the normal tolerance.
        if line["x"] > left + max(0.015, indent_step) and abs(line["x"] - prev["x"]) > indent_step:
            return False
        if prev["x"] + prev["w"] < right - max(0.12 * col_w, 0.08) and prev_ended:
            return False
        if _FIELD_RE.match(line["text"]):
            return False
    else:
        # Standard academic single-spaced paragraphs often have zero extra vertical
        # gap and mark new paragraphs solely via first-line indentation (e.g. 10pt
        # LaTeX \parindent). Guard against splitting hanging-indent continuations.
        if (kind == "paragraph" and line["x"] >= left + indent_step
                and line["x"] - prev["x"] >= indent_step
                and ((prev_ended and not (len(current) == 1 and prev_initial)) or prev_short)):
            return False
        # Stepping back left to the column margin after a completed hanging-indent
        # entry (reference or bullet item) starts a new block.
        if (kind == "paragraph" and prev["x"] - line["x"] >= indent_step and prev_ended
                and ((len(current) >= 2 and prev["x"] > first["x"] + indent_step * 0.7)
                     or _BULLET_RE.match(first["text"]))):
            return False
        # A wide first-line indent can exceed 3.5% of the sheet. Only allow
        # the return to a stable margin when the first row fills the column.
        indented = (kind == "paragraph" and first["w"] >= .75 * col_w
                    and first["x"] + first["w"] >= right - .025
                    and 0 < first["x"] - line["x"] <= min(.06, .14 * col_w)
                    and abs(line["x"] - left) <= .008
                    and (len(current) > 1 or not prev_ended))
        if abs(first["x"] - line["x"]) > 0.035 and not indented:
            return False
    if _BULLET_RE.match(line["text"]) or _NUMBERED_ITEM_RE.match(line["text"]) or _RUN_IN_RE.match(line["text"]):
        return False
    if (kind == "paragraph" and not after_citation
            and (prev_ended or prev_short)
            and _REFERENCE_RE.match(line["text"])):
        return False
    if _CONTACT_RE.fullmatch(prev["text"]):
        return False
    if (not after_citation and _CONTACT_RE.fullmatch(line["text"])
            and not _WRAPPED_URL_RE.search(prev["text"])):
        return False
    # Qt can return two or more physical rows in one selection. Its bounds
    # still give a valid gap, but its height is not evidence of a font change.
    a, b = (h if h <= 1.65 * typical else typical for h in (prev["h"], line["h"]))
    return max(a, b) <= max(min(a, b), typical * 0.72) * 1.65


def _cluster_blocks(groups: list[list[dict]], page_width: float = 612.0, *, ink=None) -> list[dict]:
    # _column_groups isolates running headers, footers and vertical watermarks.
    bodies = [[line for line in group if line.get("_kind") not in {"header_footer", "watermark"}]
              for group in groups]
    single_column = sum(bool(body) for body in bodies) == 1
    prose_heights = [line["h"] for body in bodies for line in body
                     if line["h"] > 0 and line["w"] >= 0.25 and not _is_vertical_line(line)]
    heights = [line["h"] for body in bodies for line in body if line["h"] > 0 and not _is_vertical_line(line)]
    if len(prose_heights) >= 10 and len(prose_heights) * 2 < len(heights):
        typical = median(prose_heights)
    else:
        typical = median(heights) if heights else 0.01
    # Use the page's normal ink height, not a preceding superscript/glued
    # selection. At 788 pt this keeps 3–5 pt wraps apart from 10 pt breaks.
    normal_gap = max(typical * 1.15, 0.0115)
    blocks: list[dict] = []
    flows = 0
    for group, body in zip(groups, bodies):
        first_block = len(blocks)
        col_bounds = (min((line["x"] for line in body), default=0.0),
                      max((line["x"] + line["w"] for line in body), default=1.0))
        pairs = [False] + [_title_pair(a, b, typical, page_width) for a, b in zip(group, group[1:])] + [False]
        loose_gap = _loose_gap(body, pairs, col_bounds)
        gap_limit = max(normal_gap, loose_gap or 0.0)
        for i, line in enumerate(group):
            if line.get("_kind") == "header_footer":
                continue
            prev = group[i - 1] if i else None
            following = group[i + 1] if i + 1 < len(group) else None
            line["_title_continuation"] = pairs[i]
            line["_kind"] = _line_kind(
                line, typical, starts_flow=prev is None or _gap(prev, line) > gap_limit,
                ends_flow=following is None or _gap(line, following) > gap_limit, large_pair=pairs[i] or pairs[i + 1],
                prev=prev, following=following, col_bounds=col_bounds, gap_limit=gap_limit,
            )
            # Only the first line of a sentence-case title needs a capital.
            if (pairs[i] and prev["_kind"] == "heading" and line["_kind"] == "paragraph"
                    and not line.get("_cell_start") and not _BULLET_RE.match(line["text"])):
                line["_kind"] = "heading"

        current = []
        after_citation = False
        for line in group:
            if current and not _continues(current, line, typical, gap_limit, after_citation,
                                          col_bounds, loose=bool(loose_gap), ink=ink):
                blocks.append(_make_block(current, typical, after_citation, col_bounds, page_width, single_column))
                after_citation = blocks[-1]["text"].lower().rstrip(":") == "citation"
                current = []
            current.append(line)
        if current:
            blocks.append(_make_block(current, typical, after_citation, col_bounds, page_width, single_column))
        if sum(len(b["line_rects"]) for b in blocks[first_block:] if b["kind"] == "paragraph") >= 2:
            flows += 1
    # Preserve column reading order for parallel text flows. On a sparse
    # page, place floating annotations in spatial order among the text.
    if flows < 2:
        blocks.sort(key=lambda item: (item["y"], item["x"]))
    for i, block in enumerate(blocks):
        block["id"] = f"b{i}"
    _mark_equation_blocks(blocks)
    # If a two-column figure caption continues into the adjacent right column at the
    # same top baseline, keep both halves styled identically as figure_caption.
    for left_cap in blocks:
        if left_cap["kind"] != "figure_caption" or left_cap["x"] + left_cap["w"] > 0.52:
            continue
        for right_cap in blocks:
            if (right_cap is not left_cap and right_cap["kind"] == "paragraph"
                    and right_cap["x"] >= 0.48 and abs(right_cap["y"] - left_cap["y"]) <= 0.008
                    and right_cap["y"] + right_cap["h"] <= left_cap["y"] + left_cap["h"] + 0.025):
                right_cap["kind"] = "figure_caption"
    return blocks


def _render_on_white(doc: QPdfDocument, page_index: int, page_width: float, page_height: float,
                     render_w: int) -> QImage:
    render_h = max(1, round(render_w * page_height / page_width))
    if render_w * render_h > 50_000_000:
        raise PdfLayoutError("PDF 页面过大，无法渲染。")
    image = doc.render(page_index, QSize(render_w, render_h))
    if image.isNull():
        raise PdfLayoutError("PDF 页面渲染失败。")
    # QtPdf renders transparent black outside the ink. Composite before dropping alpha.
    if image.hasAlphaChannel():
        paper = QImage(image.size(), QImage.Format.Format_RGB32)
        paper.fill(Qt.GlobalColor.white)
        with QPainter(paper) as painter:
            painter.drawImage(0, 0, image)
        return paper
    return image


def _encode_image(image: QImage, *, png_first: bool, png_limit: int | None = None) -> str:
    formats = (("PNG", -1), ("JPEG", 95)) if png_first else (("JPEG", 95), ("PNG", -1))
    for fmt, quality in formats:
        buffer = QBuffer()
        try:
            if buffer.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(buffer, fmt, quality):
                if fmt == "PNG" and png_limit is not None and buffer.size() > png_limit:
                    continue
                encoded = base64.b64encode(buffer.data()).decode("ascii")
                return f"data:image/{fmt.lower()};base64,{encoded}"
        except (RuntimeError, ValueError, TypeError):
            continue
        finally:
            buffer.close()
    raise PdfLayoutError("PDF 图像无法编码。")


def _render_page_image(doc: QPdfDocument, page_index: int, page_width: float, page_height: float,
                       max_image_width: int = _DEFAULT_IMAGE_WIDTH) -> str:
    render_w = min(max_image_width, max(1, round(page_width * 3.2)))
    image = _render_on_white(doc, page_index, page_width, page_height, render_w)
    # Preserve fine strokes on small previews rendered at 72 dpi or less.
    return _encode_image(image, png_first=render_w <= page_width and render_w * image.height() < 1_000_000)


def render_pdf_region(file_path: str | Path, page_number: int, x: float, y: float, w: float, h: float,
                      *, max_width: int = 2200) -> dict:
    if type(page_number) is not int or page_number < 1:
        raise PdfLayoutError("页码必须为大于等于 1 的整数。")
    if type(max_width) is not int or max_width < 1:
        raise PdfLayoutError("图像宽度必须为正整数。")
    if (not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y, w, h))
            or not (0 <= x < 1 and 0 <= y < 1 and w > 0.01 and h > 0.01)):
        raise PdfLayoutError("PDF 裁剪区域无效。")
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    path, source = _pdf_source(file_path)
    with _pdf_document(path, source) as doc:
        if page_number > doc.pageCount():
            raise PdfLayoutError(f"页码超过总页数（共 {doc.pageCount()} 页）。")
        index = page_number - 1
        page_width, page_height = _page_size(doc, index)
        render_w = min(4400, max(1400, round(max_width / max(w, 0.18))))
        image = _render_on_white(doc, index, page_width, page_height, render_w)
    # Round outwards so a thin axis or tick on the requested edge survives.
    left, top = math.floor(x * image.width()), math.floor(y * image.height())
    right, bottom = math.ceil((x + w) * image.width()), math.ceil((y + h) * image.height())
    cropped = image.copy(QRect(left, top, right - left, bottom - top))
    del image
    return {
        "page_number": page_number, "x": x, "y": y, "w": w, "h": h,
        "width": cropped.width(), "height": cropped.height(),
        "image_data_url": _encode_image(cropped, png_first=True, png_limit=2_500_000),
    }


def _figure_ink_bounds(ink, left: float, top: float, right: float, bottom: float) -> dict | None:
    """Project all panels together, including disconnected legends and axis labels."""
    import numpy as np

    height, width = ink.shape
    x0, y0 = round(left * width), round(top * height)
    area = ink[y0:round(bottom * height), x0:round(right * width)]
    rows = np.flatnonzero(area.sum(axis=1) > 1)
    if len(rows) < 3:
        return None
    # Discard an isolated 1–2 px page rule, never the top edge of a connected plot.
    if (y0 + rows[0]) / height < 0.14 and area[rows[0]].sum() > 0.75 * area.shape[1]:
        rule_end = 2 if rows[1] == rows[0] + 1 and area[rows[1]].sum() > 0.75 * area.shape[1] else 1
        if rows[rule_end] - rows[rule_end - 1] > 2:
            rows = rows[rule_end:]
    cols = np.flatnonzero(area[rows].sum(axis=0) > 1)
    if not len(cols):
        return None
    x = max(left, (x0 + int(cols[0])) / width - 0.006)
    y = max(0.0, (y0 + int(rows[0])) / height - 0.006)
    end_x = min(right, (x0 + int(cols[-1]) + 1) / width + 0.006)
    end_y = min(bottom, (y0 + int(rows[-1]) + 1) / height + 0.006)
    if end_x - x < 0.08 or end_y - y < 0.04:
        return None
    return {"x": _round(x), "y": _round(y), "w": _round(end_x - x), "h": _round(end_y - y)}


def _page_ink(doc, page_index, page_width, page_height):
    import numpy as np

    preview = _render_on_white(doc, page_index, page_width, page_height, 420)
    preview = preview.convertToFormat(QImage.Format.Format_RGBX8888)
    pixels = np.frombuffer(preview.constBits(), dtype=np.uint8).reshape(preview.height(), preview.width(), 4)
    return (pixels[:, :, 0] < 245) | (pixels[:, :, 1] < 245) | (pixels[:, :, 2] < 245)


def _detect_figure_regions(doc, page_index, blocks, page_width, page_height, *, ink=None) -> list[dict]:
    captions = [b for b in blocks if b["kind"] in {"figure_caption", "table"}
                and (_CAPTION_RE.match(b["text"]) or _TABLE_RE.match(b["text"]))]
    if not captions:
        return []
    if ink is None:
        ink = _page_ink(doc, page_index, page_width, page_height)

    # A vertical download watermark is also classified as header_footer.
    margins = [b for b in blocks if b["kind"] == "header_footer" and b["h"] < 0.1]
    header = max((b["y"] + b["h"] + 0.022 for b in margins if b["y"] < 0.1), default=0.022)
    footer = min((b["y"] - 0.01 for b in margins if b["y"] > 0.85), default=0.99)
    # Short non-sentence labels (axis titles, panel legends) live inside figures and
    # must not block figure-bound detection from reaching the full graphic above/below.
    def _is_prose_barrier(b: dict) -> bool:
        if b["kind"] in {"header_footer", "figure_label"} or b.get("vertical"):
            return False
        if b["kind"] in {"figure_caption", "table", "heading"}:
            return True
        text = b["text"].strip()
        if _FIGURE_CODE_RE.fullmatch(text) and not re.search(r"[a-z]{3,}", text):
            return False
        if len(b.get("line_rects") or ()) == 1 and not _SENTENCE_END_RE.search(text) and not _looks_like_body_text(text):
            return False
        if b["w"] < 0.25 and not _SENTENCE_END_RE.search(text) and not _looks_like_body_text(text):
            return False
        return True

    body = [b for b in blocks if _is_prose_barrier(b)]
    figures = []
    for block in captions:
        table = block["kind"] == "table"
        left, right = 0.035, 0.955
        has_right_cont = any(
            b is not block and b["kind"] == "figure_caption"
            and b["x"] >= 0.48 and abs(b["y"] - block["y"]) <= 0.008
            for b in blocks
        )
        if block["w"] < 0.48 and not has_right_cont:
            if block["x"] + block["w"] <= 0.5:
                right = 0.5
            elif block["x"] >= 0.5:
                left = 0.5
        neighbors = [b for b in body if b is not block and b["x"] < right and b["x"] + b["w"] > left]
        y, end = block["y"], block["y"] + block["h"]
        above = max((b["y"] + b["h"] + 0.008 for b in neighbors if b["y"] + b["h"] <= y),
                    default=header)
        below = min((b["y"] - 0.006 for b in neighbors if b["y"] >= end and not (table and b["kind"] == "table")),
                    default=footer)
        bands = [(y, below)] if table else [(above, y - 0.004), (end + 0.004, below)]
        for top, bottom in bands:
            if bottom - top < 0.028:
                continue
            rect = _figure_ink_bounds(ink, left, top, right, bottom)
            if not rect:
                continue
            # A spanning figure can have a short caption and a white gutter
            # between panels. Never extend into an adjacent text flow.
            near_gutter = ((right == 0.5 and rect["x"] + rect["w"] >= 0.465)
                           or (left == 0.5 and rect["x"] <= 0.535))
            if near_gutter and not any(
                b is not block and (b["x"] >= right or b["x"] + b["w"] <= left)
                and ((b["y"] < bottom and b["y"] + b["h"] > top) or _same_row(block, b)) for b in body
            ):
                rect = _figure_ink_bounds(ink, 0.035, top, 0.955, bottom) or rect
            match = (_TABLE_RE if table else _CAPTION_RE).match(block["text"])
            figures.append({
                "id": f"fig{len(figures)}", "kind": "table" if table else "figure",
                "label": match[0] if match else "", "caption": block["text"],
                "caption_block_id": block["id"], **rect,
            })
            break
    return figures


def has_cached_pdf_page(page_number, include_image):
    """Cheap negative check before opening a library connection on the GUI thread."""
    with _PAGE_CACHE_LOCK:
        return any(n == page_number and (image or not include_image) and width == _DEFAULT_IMAGE_WIDTH
                   for _, n, image, width in _PAGE_CACHE)


def _cached_page(source, page_number, include_image, max_image_width):
    key = (source, page_number, include_image, max_image_width)
    with _PAGE_CACHE_LOCK:
        cached = _PAGE_CACHE.get(key)
        if cached is not None:
            _PAGE_CACHE.move_to_end(key)
            return cached
        if not include_image:
            image_key = (source, page_number, True, max_image_width)
            cached = _PAGE_CACHE.get(image_key)
            if cached is not None:
                _PAGE_CACHE.move_to_end(image_key)
                return _CachedPage({**cached.layout, "image_data_url": ""}, cached.json_fields)
    return None


def cached_pdf_page_layout(file_path, page_number, *, include_image=False):
    _, source = _pdf_source(file_path, viewer=True)
    return _cached_page(source, page_number, include_image, _DEFAULT_IMAGE_WIDTH)


_FIGURE_CODE_RE = re.compile(
    r"^(?:(?:\([a-zA-Z]\)|[A-Z0-9/%±()\-–—.,*]+|n\.?s\.?|n\s*=\s*\d+|GOF\s*=\s*[\d.]+)\s*)+$"
)


def _refine_figure_blocks(blocks: list[dict], figures: list[dict]) -> None:
    """Keep text inside figure graphics compact (figure_label) and leave pure chart codes untranslated."""
    figure_boxes = [f for f in figures if f.get("kind") == "figure"]
    if not figure_boxes:
        return
    caption_ids = {f.get("caption_block_id") for f in figures}
    for block in blocks:
        if block["id"] in caption_ids or block["kind"] in {"figure_caption", "table", "header_footer"}:
            continue
        cx = block["x"] + block["w"] / 2
        cy = block["y"] + block["h"] / 2
        inside = any(
            f["x"] - 0.005 <= cx <= f["x"] + f["w"] + 0.005
            and f["y"] - 0.005 <= cy <= f["y"] + f["h"] + 0.005
            for f in figure_boxes
        )
        if not inside:
            continue
        text = block["text"].strip()
        block["in_figure"] = True
        if not block.get("vertical"):
            block["kind"] = "figure_label"
            block["align"] = "center"
        # Skip short chart codes, site abbreviations, panel markers, and statistical badges.
        if (_FIGURE_CODE_RE.fullmatch(text) and not re.search(r"[a-z]{3,}", text)) or len(text) <= 2:
            block["translatable"] = False


def extract_pdf_page_layout(file_path: str | Path, page_number: int, *,
                            include_image: bool = True, max_image_width: int = _DEFAULT_IMAGE_WIDTH,
                            cancel_event=None) -> dict:
    path, source = _pdf_source(file_path)
    if type(page_number) is not int or page_number < 1:
        raise PdfLayoutError("页码必须为大于等于 1 的整数。")
    if type(include_image) is not bool:
        raise PdfLayoutError("include_image 必须为布尔值。")
    if type(max_image_width) is not int or max_image_width < 1:
        raise PdfLayoutError("图像宽度必须为正整数。")
    cached = _cached_page(source, page_number, include_image, max_image_width)
    if cached is not None:
        return cached.layout
    with _pdf_document(path, source) as doc:
        # A concurrent synchronous reader may have populated the cache.
        cached = _cached_page(source, page_number, include_image, max_image_width)
        if cached is not None:
            return cached.layout
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError
        page_count = doc.pageCount()
        if page_number > page_count:
            raise PdfLayoutError(f"页码超过总页数（共 {page_count} 页）。")
        page_index = page_number - 1
        page_width, page_height = _page_size(doc, page_index)
        text_page = _cached_page(source, page_number, False, max_image_width) if include_image else None
        if text_page is None:
            raw_text = doc.getAllText(page_index).text()
            lines = _extract_lines(doc, page_index, raw_text, page_width, page_height, cancel_event)
            # Rejoin tight same-row superscript/punctuation breaks (<= 4pt, far narrower than
            # any column gutter) before column cutting so split lines never straddle a column cut.
            lines = _merge_fragments(sorted(lines, key=lambda l: (l["y"], l["x"])), page_width, max_gap_pt=4.0)
            groups = [_merge_fragments(group, page_width) for group in _column_groups(lines)]
            has_table = len(groups) >= 4 or any(_TABLE_RE.match(line["text"]) for line in lines)
            ink = _page_ink(doc, page_index, page_width, page_height) if has_table else None
            blocks = _cluster_blocks(groups, page_width, ink=ink)
            lines = [line for group in groups for line in group]
            for line in lines:
                for flag in ("_kind", "_split", "_cell_start", "_title_continuation", "_full_width", "_tagged"):
                    line.pop(flag, None)
            figures = _detect_figure_regions(doc, page_index, blocks, page_width, page_height, ink=ink)
            _refine_figure_blocks(blocks, figures)
            result = {
                "page_number": page_number,
                "page_count": page_count,
                "page_width": page_width,
                "page_height": page_height,
                "raw_text": raw_text,
                "source_hash": "v18:" + hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:24],
                "paragraphs": [block["text"] for block in blocks if block["text"]],
                "lines": lines,
                "blocks": blocks,
                "figures": figures,
            }
            json_fields = json.dumps(result, separators=(",", ":"), allow_nan=False)[1:-1]
            result["image_data_url"] = ""
        else:
            result = text_page.layout.copy()
            json_fields = text_page.json_fields
        if cancel_event is not None and cancel_event.is_set():
            raise CancelledError
        if include_image:
            result["image_data_url"] = _render_page_image(doc, page_index, page_width, page_height, max_image_width)
        key = (source, page_number, include_image, max_image_width)
        with _PAGE_CACHE_LOCK:
            _PAGE_CACHE[key] = _CachedPage(result, json_fields)
            _PAGE_CACHE.move_to_end(key)
            while len(_PAGE_CACHE) > _CACHE_LIMIT:
                _PAGE_CACHE.popitem(last=False)
    return result


_CONTINUATION_RE = re.compile(
    r"^[a-z,;)，；）]|^(?i:and|or|but|nor|yet|so|while|whereas|which|that|because|although)\b"
)
_SENTENCE_END_RE = re.compile(r"""[.!?。！？:：][”’"')\]）]*$""")


def _context_excerpt(text: str, *, tail: bool) -> str:
    if len(text) <= 320:
        return text
    window = text[-320:] if tail else text[:320]
    # Prefer a sentence boundary in the outer 100 characters, then a word break.
    for pattern in (r"(?<=[.!?])\s+|(?<=[。！？])", r"\s+"):
        breaks = list(re.finditer(pattern, window))
        if tail and breaks and breaks[0].end() <= 100:
            return window[breaks[0].end():]
        if not tail and breaks and breaks[-1].start() >= 220:
            return window[:breaks[-1].start()]
    return window.strip()


def extract_cross_page_context(file_path: str | Path, page_number: int) -> dict:
    """Read only the paragraph edges of this page and its immediate neighbours."""
    def paragraphs(page):
        return [b for b in page["blocks"] if b["kind"] == "paragraph"
                and b.get("translatable") and b["text"].strip()]

    def connected(left, right):
        return not _SENTENCE_END_RE.search(left.rstrip()) or _CONTINUATION_RE.match(right.lstrip())

    page = extract_pdf_page_layout(file_path, page_number, include_image=False)
    body = paragraphs(page)
    result = {"prev_page_tail": "", "next_page_head": "", "first_block_id": "", "last_block_id": ""}
    if not body:
        return result
    if page_number > 1:
        prev = paragraphs(extract_pdf_page_layout(file_path, page_number - 1, include_image=False))
        if prev and connected(prev[-1]["text"], body[0]["text"]):
            result["prev_page_tail"] = _context_excerpt(prev[-1]["text"].strip(), tail=True)
            result["first_block_id"] = body[0]["id"]
    if page_number < page["page_count"]:
        following = paragraphs(extract_pdf_page_layout(file_path, page_number + 1, include_image=False))
        if following and connected(body[-1]["text"], following[0]["text"]):
            result["next_page_head"] = _context_excerpt(following[0]["text"].strip(), tail=False)
            result["last_block_id"] = body[-1]["id"]
    return result


_ABBR_RE = re.compile(r"\(([A-Za-z0-9][A-Za-z0-9:/ -]{0,10}[A-Za-z0-9])\)")
_REFERENCES_HEADING = re.compile(r"^(?:\d+\.?\s+)?(?:references|bibliography|literature cited)\s*$", re.I | re.M)
_TERM_BOUNDARY = re.compile(
    r"[^\w,/ -]|(?<!\d),|,(?!\d)|"
    r"(?<![\w-])(?:a|an|the|in|on|at|by|as|from|with|into|through|using|including|"
    r"is|are|was|were|be|been|has|have|had|used|measured|showed|called|defined|termed|"
    r"or|but|which|that|we|this|these|their|our)(?![\w-])", re.I,
)
_PDF_DASHES = str.maketrans({c: "-" for c in "‐‑‒–−"})


def _abbreviation_definition(prefix: str, abbr: str) -> str:
    # Keep digit commas in enzyme names (β-1,4-glucosidase), not list commas.
    phrase = _TERM_BOUNDARY.split(prefix)[-1].strip()
    if not re.search(r"[a-zA-Z]{3}", phrase) or re.search(r"\d{4}|\bet al\b", phrase, re.I):
        return ""
    words = phrase.split()[-7:]

    # Match backwards, requiring the first letter at a word boundary. Internal
    # letters matter for e.g. phosphoLipid and hyphenated geographical names.
    key = re.sub(r"[^A-Z]", "", abbr).lower()
    if len(key) >= 2:
        remaining = key
        for i in range(len(words) - 1, -1, -1):
            word = words[i].lower().replace("β", "b").replace("α", "a")
            for j in range(len(word) - 1, -1, -1):
                if word[j] != remaining[-1]:
                    continue
                if len(remaining) > 1:
                    remaining = remaining[:-1]
                elif j == 0 and word not in {"of", "for", "and", "to"}:
                    return " ".join(words[i:])

    # Non-initialisms include single enzyme names (phosphatase / AP),
    # chemical formulas and qualified carbon fractions (O-alkyl C).
    words = re.split(r"\b(?:of|for|and|to)\s+", phrase, flags=re.I)[-1].split()
    if not words or not re.search(r"[a-zA-Z]{3}", " ".join(words[-2:])):
        return ""
    if len(words) == 1 or "-" in words[-1]:
        return words[-1]
    if len(words) == 2 or re.search(r"[\d/-]", abbr):
        return " ".join(words[-2:])
    return ""


def extract_pdf_abbreviations(file_path: str | Path, max_pages: int = 30) -> list[dict]:
    """Scan the PDF text stream once, without rendering or constructing page layouts."""
    if type(max_pages) is not int or max_pages < 1:
        return []
    path, source = _pdf_source(file_path)
    candidates = []
    seen = set()
    with _pdf_document(path, source) as doc:
        for index in range(min(doc.pageCount(), max_pages)):
            text = doc.getAllText(index).text().translate(_PDF_DASHES)
            references = _REFERENCES_HEADING.search(text)
            if references:
                text = text[:references.start()]
            text = _clean_line(re.sub(r"-\s*[\r\n]+\s*", "-", text))
            for match in _ABBR_RE.finditer(text):
                abbr = match[1]
                if (abbr.casefold() in seen or re.search(r"\d{4}", abbr)
                        or (len(re.findall(r"[A-Z]", abbr)) < 2
                            and not re.search(r"[A-Za-z]\d|\d[A-Z]|[A-Za-z][/-][A-Za-z]", abbr))
                        or (" " in abbr and not re.fullmatch(r"[A-Z]-[A-Za-z]+ [A-Z]", abbr))):
                    continue
                full = _abbreviation_definition(text[max(0, match.start() - 240):match.start()], abbr)
                if not full or full.casefold() == abbr.casefold():
                    continue
                seen.add(abbr.casefold())
                candidates.append({"abbr": abbr, "full_en": full, "page_number": index + 1})
                if len(candidates) == 60:
                    return candidates
            if references:
                break
    return candidates


def extract_pdf_outline(file_path: str | Path) -> list[dict]:
    try:
        path, source = _pdf_source(file_path)
        with _pdf_document(path, source) as doc:
            return _document_outline(doc)
    except Exception:
        return []


def _document_outline(doc):
    from PySide6.QtPdf import QPdfBookmarkModel

    model = QPdfBookmarkModel()
    model.setDocument(doc)
    result = []
    try:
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
    finally:
        del visit
        model.setDocument(None)


def _sentence_spans(text: str):
    spans, start, depth = [], 0, 0
    for i, char in enumerate(text):
        if char in "（([【":
            depth += 1
        elif char in "）)]】":
            depth = max(0, depth - 1)
        if depth or char not in ".!?。！？":
            continue
        if char == "." and i + 1 < len(text) and (
            not text[i + 1].isspace()
            or re.search(r"\b(?:et al|figs?|eqs?|refs?|no|[a-z]|e\.g|i\.e)$", text[max(0, i - 8):i], re.I)
        ):
            continue
        spans.append((start, i + 1))
        start = i + 1
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


def _aligned_quote(source, full, start, text):
    if re.search("[A-Za-z0-9]", text):
        hits = list(re.finditer(r"(?<![A-Za-z0-9])" + re.escape(text) + r"(?![A-Za-z0-9])", source))
        if len(hits) == 1 and full.count(text) == 1:
            return *hits[0].span(), "exact"
    en, zh = _sentence_spans(source), _sentence_spans(full)
    selected = [i for i, (a, b) in enumerate(zh) if a < start + len(text) and b > start]
    if selected and len(en) == len(zh):
        return en[selected[0]][0], en[selected[-1]][1], "sentence"
    return 0, len(source), "block"


def resolve_translated_selection(file_path, layout, ranges):
    """Map displayed text to PDF glyphs, keeping Chinese offsets for future reflow."""
    path, source = _pdf_source(file_path)
    blocks = {b["id"]: b for b in layout["blocks"]}
    lines = {tuple(line[k] for k in "xywh"): line for line in layout["lines"]}
    quotes, anchors, rects, offsets = [], [], [], []
    raw = layout["raw_text"]
    if not isinstance(ranges, list) or not ranges or len(ranges) > len(blocks):
        raise PdfLayoutError("请选择本页的译文。")
    with _pdf_document(path, source) as doc:
        for part in ranges:
            block = blocks.get(part["id"])
            full, text, start = part["full"], part["text"], part["start"]
            if (not block or block["text"] != part["source"] or not text.strip()
                    or type(start) is not int or start < 0 or not full.startswith(text, start)):
                raise PdfLayoutError("译文位置已变化，请重新划选。")
            a, b, level = _aligned_quote(block["text"], full, start, text)
            quote = block["text"][a:b].strip()
            # _join_lines removes discretionary hyphens and folds whitespace.
            # Retain the index of every other glyph in Qt's original stream.
            def glyphs(value):
                return re.finditer(r"[^\s\-‐‑\u00ad\ufffe\x00]", value)

            rows = [lines.get(tuple(rect[k] for k in "xywh")) for rect in block["line_rects"]]
            chars = [(m.group(), row, row["start_idx"] + m.start()) for row in rows if row
                     for m in glyphs(raw[row["start_idx"]:row["end_idx"]])]
            left = sum(1 for _ in glyphs(block["text"][:a]))
            right = left + sum(1 for _ in glyphs(quote))
            if left == right or "".join(c[0] for c in chars[left:right]) != "".join(m.group() for m in glyphs(quote)):
                # Merged formulas and out-of-order superscripts can have no contiguous text stream.
                if not block["line_rects"]:
                    raise PdfLayoutError("无法定位对应的英文原文，请在原文侧标记。")
                quote, level = block["text"], "block"
                rects.extend(block["line_rects"])
                offsets.extend((block["start_idx"], block["end_idx"]))
                right = left
            for row, group in groupby(chars[left:right], key=lambda c: c[1]):
                indices = [c[2] for c in group]
                first, last = indices[0], indices[-1] + 1
                offsets.extend((first, last))
                boxes = []
                if first > row["start_idx"] or last < row["end_idx"]:
                    sel = _line_selection(doc, layout["page_number"] - 1, first + row.get("pdf_drift", 0), last - first)
                    if sel and sel.text() == raw[first:last]:
                        boxes = _selection_rects(sel, layout["page_width"], layout["page_height"])
                rects.extend(boxes or [{k: row[k] for k in "xywh"}])
            quotes.append(quote)
            anchors.append({"id": block["id"], "source": block["text"], "start": start, "text": text,
                            "alignment": level})
    return {"quote_text": "\n".join(quotes), "rects": rects, "start_idx": min(offsets), "end_idx": max(offsets),
            "translation": {"quote": "\n".join(a["text"] for a in anchors), "ranges": anchors}}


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
    "PdfLayoutError", "extract_pdf_page_layout", "extract_pdf_outline", "close_thread_pdf_documents",
    "extract_cross_page_context", "extract_pdf_abbreviations",
    "extract_selection_context", "get_pdf_page_sizes", "resolve_pdf_point_selection",
]
