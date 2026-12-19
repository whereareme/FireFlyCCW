"""Qt WebChannel access to the shared literature library."""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import sys
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from types import FunctionType
from uuid import uuid4

from PySide6.QtCore import Q_ARG, QIODevice, QMetaObject, QObject, QSaveFile, QThread, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from shiboken6 import isValid

from fireflyccw.coding.tools import resolve_path
from fireflyccw.memory.core import string_list
from fireflyccw.review.store import ReviewStore
from fireflyccw.thinking import safe_detail

from . import pdf_layout
from .library_attachments import duplicate_report
from .journal_metrics import METRIC_FIELDS, lookup_journal_metrics
from .journal_metrics_db import (
    get_metrics_db_status, get_partition_scheme, import_metrics_file, set_partition_scheme, sync_online_metrics,
)
from .library_ai import (
    LibraryAiError, answer_library_question, answer_pdf_figure_question, batch_translate_items, batch_translate_pdf_pages,
    cached_layout_translation, inspect_pdf_attachment, list_available_models, parse_reader_question, prepare_library_qa_contexts,
    resolve_library_model, scan_abbreviations, translate_docx_page, translate_glossary_terms,
    translate_figure_in_page_image, translate_item_metadata, translate_pdf_layout_blocks, translate_text_selection,
)
from .library_connectors import (
    ConnectorError, detect_all_managers, find_endnote_executable, format_citation, format_endnote_enw,
    import_reference_file, local_source_signature, lookup_reference_metadata, push_item_to_zotero_web_api,
    push_items_to_endnote, sync_source_into_store,
)
from .library_metadata import enrich_items, is_placeholder_title, main_pdf
from .library_store import (
    ITEM_FIELDS, LIBRARY_DIR_NAME, LiteratureLibraryStore, _public_config, list_enabled_local_sources, open_library_store,
)
from .literature_settings import validate_key
from .reading_cards import SECTIONS, card_excerpts, export_card, generate_card, load_card, save_card
from . import research
from .research_input import MAX_MANUSCRIPT_CHARS, read_manuscript
from .pdf_layout import (
    PdfLayoutError, extract_cross_page_context, extract_pdf_abbreviations, extract_pdf_outline,
    extract_pdf_page_layout, extract_selection_context, get_pdf_page_sizes, render_pdf_region,
    resolve_pdf_point_selection,
)
from .word_reader import (
    DOCX_MIME, LEGACY_DOC_ERROR, WordReaderError, docx_page_edges, extract_docx_context,
    extract_docx_figure_bytes, get_docx_page, inspect_docx_attachment, is_docx_path, parse_docx_document,
)

MAX_PDF_BINARY_BYTES = 50 * 1024 * 1024

_ANNOTATION_LABELS = {"yellow": "黄", "green": "绿", "blue": "蓝", "pink": "粉", "purple": "紫"}
_PICKERS = {
    "endnote_local": ("选择 EndNote 文库文件", "EndNote 文库 (*.enl *.eni);;所有文件 (*)"),
    "endnote_xml": ("选择 EndNote XML 文件", "EndNote XML (*.xml);;所有文件 (*)"),
    "import_file": ("导入文献文件", "文献与附件 (*.bib *.ris *.enw *.xml *.json *.pdf *.docx *.enl *.sqlite);;所有文件 (*)"),
    "attachment": ("选择文献附件", "常用文献附件 (*.pdf *.docx *.doc *.xlsx *.csv *.png *.jpg *.md *.txt);;所有文件 (*)"),
}
_ADD_FIELDS = (set(ITEM_FIELDS) - {"is_read", "last_opened_at", "trashed", "trashed_at"}) | {"auto_enrich_metrics"}


class _LibraryError(ValueError):
    """A user-facing message with no raw exception data."""


def _public_error(error):
    message = str(error)
    if "traceback" in message.lower():
        return "文献操作失败，请稍后重试。"
    return safe_detail(message)


def open_library_path(target: str) -> bool:
    url = QUrl(target) if target.startswith(("http://", "https://")) else QUrl.fromLocalFile(target)
    return QDesktopServices.openUrl(url)


def _payload(raw):
    data = json.loads(raw or "{}")
    if not isinstance(data, dict):
        raise _LibraryError("文献参数必须为 JSON 对象。")
    return data


def _sync_source(store, source_id):
    try:
        source = store.get_source(source_id)
        if source and source["source_type"] in ("endnote_local", "zotero_local"):
            # A write during the snapshot must still be visible to the next poll.
            sig = local_source_signature(source["source_type"], source["location"])
            return sync_source_into_store(store, source_id, source_signature=sig)
        return sync_source_into_store(store, source_id)
    except ConnectorError as error:
        message = _public_error(_public_config(str(error), store.get_source_secret(source_id)))
    except Exception:
        message = "文献来源同步失败，请检查来源配置和文库状态。"
    raise _LibraryError(message) from None


def _attachment(store, attachment_id, *, local_only=False):
    entry = store.get_attachment(attachment_id)
    if not entry:
        raise _LibraryError("文献附件不存在。")
    if entry["link_mode"] == "external_url":
        if local_only:
            raise _LibraryError("此操作需要本地附件，不能使用网络链接。")
    elif not Path(entry["file_path"]).is_file():
        raise _LibraryError("找不到本地附件文件。")
    return entry


def _require_pdf_thread():
    if not QThread.isMainThread():
        raise _LibraryError("请在主线程读取 PDF。")


def _attachment_type(entry):
    path = Path(entry.get("file_path") or entry.get("filename") or "")
    mime = entry.get("mime_type") or ""
    if is_docx_path(path, mime):
        return "docx"
    if path.suffix.lower() == ".pdf" or mime.lower() == "application/pdf":
        return "pdf"
    return ""


def _readable_attachment(store, attachment_id):
    entry = _attachment(store, attachment_id, local_only=True)
    kind = _attachment_type(entry)
    if Path(entry["file_path"]).suffix.lower() == ".doc":
        raise WordReaderError(LEGACY_DOC_ERROR)
    if not kind:
        raise _LibraryError("请选择本地 PDF 或 Word (.docx) 附件。")
    if kind == "pdf":
        _require_pdf_thread()
    return {**entry, "doc_type": kind}


def _pdf_attachment(store, attachment_id):
    _require_pdf_thread()
    return _local_pdf_attachment(store, attachment_id)


def _local_pdf_attachment(store, attachment_id):
    entry = _attachment(store, attachment_id, local_only=True)
    if _attachment_type(entry) != "pdf":
        raise _LibraryError("请选择本地 PDF 附件。")
    return entry


def _sibling(entry, attachment_id):
    kind = _attachment_type(entry)
    return {
        "id": entry["id"], "filename": entry.get("filename") or Path(entry.get("file_path") or "").name,
        "mime_type": entry.get("mime_type") or "", "is_current": entry["id"] == attachment_id,
        **({"translation_of": entry["translation_of"], "title": entry["title"]} if entry.get("translation_of") else {}),
        "is_pdf": kind == "pdf", "is_docx": kind == "docx", "is_readable": bool(kind),
    }


def _cached_translation(store, attachment_id, layout):
    translate_figures = bool(store.get_ai_settings().get("translate_figure_labels", False))
    effective_hash = str(layout["source_hash"]) + (":fig" if translate_figures else "")
    cached = cached_layout_translation(store, attachment_id, layout, effective_hash)
    blocks = cached.get("blocks") if cached else None
    return cached if isinstance(blocks, list) else None


def _cached_layout(store, attachment_id, layout):
    cached = _cached_translation(store, attachment_id, layout)
    blocks = cached.get("blocks") if cached else None
    if cached and blocks and all(
        isinstance(block, dict) and {"x", "y", "w", "h"} <= block.keys() for block in blocks
    ):
        return cached
    return None


def _with_prepared_pdf(operation, **readers):
    # Bind PDF readers privately, never patch globals shared with other tasks.
    bound = FunctionType(operation.__code__, {**operation.__globals__, **readers},
                         operation.__name__, operation.__defaults__, operation.__closure__)
    bound.__kwdefaults__ = operation.__kwdefaults__
    return bound


def _read_viewer_pdf(reader, file_path, *args, **kwargs):
    # The shared 35 MB limit would reject large PDFs before the per-page fallback.
    # Allow the current file size only for viewer calls, leaving AI readers unchanged.
    size = Path(file_path).stat().st_size
    if size > pdf_layout.MAX_PDF_BYTES:
        source = _with_prepared_pdf(pdf_layout._pdf_source, MAX_PDF_BYTES=size)
        reader = _with_prepared_pdf(reader, _pdf_source=source)
    return reader(file_path, *args, **kwargs)


def _pdf_page_fields(store, attachment_id, view):
    return {
        "width": view["page_width"], "height": view["page_height"],
        "translation": _cached_translation(store, attachment_id, view),
        "translated_pages": store.list_translated_pages(attachment_id),
        "annotations": store.list_pdf_annotations(attachment_id, page_number=view["page_number"]),
    }


def _pdf_page(store, attachment_id, view):
    return {"attachment_id": attachment_id, **view, **_pdf_page_fields(store, attachment_id, view)}


class _PdfCacheReader(LiteratureLibraryStore):
    """GUI-only read connection. Never migrate, write or wait for a SQLite lock."""

    def __init__(self, root):
        self.root = root
        self.library_dir = Path(root).absolute() / LIBRARY_DIR_NAME
        self.ai_settings_path = self.library_dir / "ai-settings.json"
        path = self.library_dir / "library.sqlite"
        self.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("SELECT 1 FROM attachments LIMIT 0")
        except sqlite3.Error:
            self.close()
            raise

    def response(self, request_id, attachment_id, page_number, include_image):
        att = self.get_attachment(attachment_id)
        if not att or att["link_mode"] == "external_url" or _attachment_type(att) != "pdf":
            return None
        cached = pdf_layout.cached_pdf_page_layout(att["file_path"], page_number, include_image=include_image)
        if cached is None:
            return None
        fields = {"attachment_id": attachment_id, **_pdf_page_fields(self, attachment_id, cached.layout)}
        # _encode_image emits only an ASCII data URI and base64. Copy it once,
        # without re-escaping megabytes or widening the string for non-ASCII text.
        return "".join(('{"ok":true,"cached":true,"request_id":', json.dumps(request_id),
                        ',"page":{', cached.json_fields, ",", json.dumps(fields, allow_nan=False)[1:-1],
                        ',"image_data_url":"', cached.layout["image_data_url"], '"}}'))


@dataclass
class _PdfRequest:
    bridge: LibraryBridge
    root: Path
    request_id: str
    attachment_id: str
    page_number: int
    include_image: bool
    cancel: threading.Event = field(default_factory=threading.Event)

    def payload(self, **result):
        return {"request_id": self.request_id, "attachment_id": self.attachment_id,
                "page_number": self.page_number, **result}

    def read(self):
        try:
            with open_library_store(self.root) as store:
                att = _local_pdf_attachment(store, self.attachment_id)
                view = _read_viewer_pdf(
                    extract_pdf_page_layout, att["file_path"], self.page_number,
                    include_image=self.include_image, cancel_event=self.cancel,
                )
                return self.payload(ok=True, page=_pdf_page(store, self.attachment_id, view))
        except (_LibraryError, PdfLayoutError) as exc:
            error = _public_error(exc)
        except sqlite3.Error:
            error = "无法读写文献库，请检查文献库状态。"
        except Exception:
            error = "无法读取 PDF 页面。"
        return self.payload(ok=False, error=error)


class _PdfPageQueue:
    """One PDFium worker across windows. Only the drain job enters the executor."""

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = OrderedDict()
        self.cancelled = deque()
        self.executor = None
        self.running = False

    def _start(self):
        if self.executor is None:
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="library-pdf")
        if not self.running:
            self.executor.submit(self._drain)
            self.running = True

    def prepare(self):
        # Pay the OS thread startup cost before the first scroll event.
        with self.lock:
            if self.executor is None:
                self._start()

    def submit(self, request):
        key = (request.bridge, request.attachment_id, request.page_number)
        with self.lock:
            if request.bridge._stopping:
                raise _LibraryError("文献库正在关闭。")
            dropped = self.pending.pop(key, None)
            self.pending[key] = request
            if len(self.pending) > 6:
                _, dropped = self.pending.popitem(last=False)
            if dropped:
                dropped.cancel.set()
                self.cancelled.append((dropped.bridge, dropped.payload(ok=False, cancelled=True)))
            self._start()

    def _drain(self):
        while True:
            with self.lock:
                if self.cancelled:
                    bridge, payload = self.cancelled.popleft()
                    request = None
                elif self.pending:
                    key = next(reversed(self.pending))
                    request = self.pending[key]
                else:
                    self.running = False
                    return
            if request is None:
                bridge._post_pdf_page_ready(payload)
                continue
            payload = request.read()
            with self.lock:
                if request.cancel.is_set():
                    continue
                # A newer page arrived mid-extraction. Its result goes first;
                # this page is now a cheap layout hit if it is still needed.
                if key != next(reversed(self.pending)):
                    continue
                del self.pending[key]
            request.bridge._post_pdf_page_ready(payload)

    def cancel_layout(self, bridge, attachment_id):
        # The vector reader already has the page image. Let a scroll interrupt
        # expensive PDFium line/figure extraction, never the fallback image path.
        with self.lock:
            for key, request in list(self.pending.items()):
                if (request.bridge is bridge and request.attachment_id == attachment_id
                        and not request.include_image and request.request_id.startswith("layout-")):
                    self.pending.pop(key)
                    request.cancel.set()
                    self.cancelled.append((bridge, request.payload(ok=False, cancelled=True)))

    def stop(self, bridge, deadline):
        with self.lock:
            for key in list(self.pending):
                if key[0] is bridge:
                    self.pending.pop(key).cancel.set()
            if self.pending or self.executor is None:
                return
            executor, self.executor = self.executor, None
            cleanup = executor.submit(pdf_layout.close_thread_pdf_documents)
        try:
            cleanup.result(timeout=max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            pass  # The worker will still run cleanup after the current Qt call.
        finally:
            executor.shutdown(wait=cleanup.done())


_PDF_PAGES = _PdfPageQueue()


class _TaskModel:
    """Discard a late provider response before an AI helper can persist it."""

    def __init__(self, model, cancel_event):
        self._library_client = model
        self.cancel_event = cancel_event

    def _check_cancelled(self):
        if self.cancel_event.is_set():
            raise LibraryAiError("任务已取消。")

    def invoke(self, messages):
        self._check_cancelled()
        response = self._library_client.invoke(messages)
        self._check_cancelled()
        return response

    def stream(self, messages):
        self._check_cancelled()
        for chunk in self._library_client.stream(messages):
            self._check_cancelled()
            yield chunk
        self._check_cancelled()


class _LayoutTaskModel(_TaskModel):
    """Accept legacy index replies only when they match the requested block IDs exactly."""

    def invoke(self, messages):
        response = super().invoke(messages)
        content = getattr(response, "content", response)
        if not isinstance(content, str) or '"index"' not in content:
            return response
        try:
            reply = json.loads(content)
            rows = reply["blocks"]
            requested = json.loads(messages[-1].content)
            if (not isinstance(rows, list) or not all(isinstance(row, dict) and "id" not in row for row in rows)
                    or [f"b{row['index']}" for row in rows] != [block["id"] for block in requested]):
                return response
        except (ValueError, KeyError, TypeError):
            return response
        for row in rows:
            row["id"] = f"b{row['index']}"
        text = json.dumps(reply, ensure_ascii=False)
        return response.model_copy(update={"content": text}) if hasattr(response, "model_copy") else text


def _copy_reference(workspace, entry):
    directory = resolve_path(workspace, "references")
    directory.mkdir(exist_ok=True)
    source = Path(entry["file_path"])
    name = ReviewStore._safe_name(entry["filename"] or source.name)
    if PureWindowsPath(name).is_reserved():
        name = "_" + name
    target = directory / name
    index = 1
    while True:
        try:
            output = target.open("xb")
            break
        except FileExistsError:
            index += 1
            target = directory / f"{Path(name).stem}-{index}{Path(name).suffix}"
    try:
        with output, source.open("rb") as original:
            shutil.copyfileobj(original, output)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target.relative_to(directory.parent).as_posix()


class LibraryBridge(QObject):
    changed = Signal(str)
    aiProgress = Signal(str)
    pdfPageReady = Signal(str)

    def __init__(self, owner, parent=None, *, file_picker=None, folder_picker=None,
                 open_path=None, reveal_path=None, metrics_file_picker=None, metrics_opener=None,
                 endnote_launcher=None, card_file_picker=None, attachment_file_picker=None):
        super().__init__(parent)
        self.owner = owner
        self._tasks_lock = threading.Lock()
        self._tasks: dict[str, tuple[threading.Thread, threading.Event]] = {}
        self._stopping = False
        self._pdf_reader = None
        _PDF_PAGES.prepare()
        self._metrics_sync_active = False
        self._research_scans = set()
        self._auto_enriched_ids = set()
        self._metrics_opener = metrics_opener
        self._endnote_launcher = endnote_launcher
        self.metrics_file_picker = metrics_file_picker
        self.file_picker = file_picker
        self.attachment_file_picker = attachment_file_picker
        self.card_file_picker = card_file_picker
        self.folder_picker = folder_picker
        self.open_path = open_path or open_library_path
        self.reveal_path = reveal_path or (
            lambda target: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(target).parent)))
        )

    @Slot(str)
    def notify_updated(self, kind="library"):
        if self._stopping or not isValid(self):
            return
        if QThread.currentThread() != self.thread():
            QMetaObject.invokeMethod(
                self, "notify_updated", Qt.ConnectionType.QueuedConnection, Q_ARG(str, kind),
            )
            return
        self.changed.emit("library")

    @Slot(str)
    def _emit_ai_progress(self, payload_json: str):
        if not self._stopping and isValid(self):
            self.aiProgress.emit(payload_json)

    def _post_progress(self, payload):
        # Queue cache hits too, so the caller can register the task ID first.
        if self._stopping or not isValid(self):
            return
        payload_json = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        try:
            QMetaObject.invokeMethod(
                self, "_emit_ai_progress", Qt.ConnectionType.QueuedConnection, Q_ARG(str, payload_json),
            )
        except RuntimeError:
            pass  # The parent window was destroyed after isValid().

    @Slot(str)
    def _emit_pdf_page_ready(self, payload_json: str):
        if not self._stopping and isValid(self):
            if self._pdf_reader is None:
                self._open_pdf_reader()
            self.pdfPageReady.emit(payload_json)

    def _open_pdf_reader(self):
        root = self.owner.root
        if self._pdf_reader is not None and self._pdf_reader.root != root:
            self._pdf_reader.close()
            self._pdf_reader = None
        if self._pdf_reader is None:
            try:
                self._pdf_reader = _PdfCacheReader(root)
            except (OSError, sqlite3.Error):
                return None
        return self._pdf_reader

    def _post_pdf_page_ready(self, payload):
        if self._stopping or not isValid(self):
            return
        try:
            payload_json = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            payload.pop("page", None)
            payload_json = json.dumps({**payload, "ok": False, "error": "PDF 页面数据无效。"}, ensure_ascii=False)
        try:
            QMetaObject.invokeMethod(
                self, "_emit_pdf_page_ready", Qt.ConnectionType.QueuedConnection, Q_ARG(str, payload_json),
            )
        except RuntimeError:
            pass  # Window closed before the queued delivery.

    def _usage_callback(self, model_label):
        def record(**usage):
            try:
                bridge = getattr(self.owner, "usage_bridge", None)
                if bridge is None or self._stopping:
                    return
                ledger = getattr(bridge, "store", bridge)
                write = getattr(ledger, "record_safe", None) or getattr(ledger, "record", None)
                if write:
                    write(mode="writing", model=model_label, **usage)
                    notify = getattr(bridge, "notify_from_worker", None)
                    if notify:
                        notify()
            except Exception:
                pass

        return record

    def _start_task(self, kind, model, model_label, operation, **context):
        task_id = uuid4().hex
        cancel = threading.Event()
        root = self.owner.root
        base = {"task_id": task_id, "kind": kind, "model_label": model_label, **context}

        def progress(stats):
            if not cancel.is_set():
                self._post_progress({**base, "status": "progress", **stats})
                if stats.get("status") not in ("delta", "partial"):
                    self.notify_updated("library")

        def run():
            try:
                if kind in ("translate_pdf_page", "batch_translate_pdf") and context.get("doc_type") != "docx":
                    task_model = _LayoutTaskModel(model, cancel)
                else:
                    task_model = model if kind == "batch_translate" else _TaskModel(model, cancel)
                needs_store = kind not in ("translate_selection", "ask_pdf_figure", "reading_card")
                with (open_library_store(root) if needs_store else nullcontext()) as store:
                    result = operation(store, task_model, cancel, progress)
                status = "cancelled" if cancel.is_set() or result.get("cancelled") else "done"
                self._post_progress({**base, "status": status, **result})
            except Exception as exc:
                if cancel.is_set():
                    self._post_progress({**base, "status": "cancelled"})
                else:
                    message = (_public_error(exc) if isinstance(exc, (LibraryAiError, PdfLayoutError, WordReaderError))
                               else "文献 AI 操作失败，请稍后重试。")
                    self._post_progress({**base, "status": "error", "error": message})
            finally:
                if kind in ("translate_pdf_page", "batch_translate_pdf"):
                    self.notify_updated("library")
                with self._tasks_lock:
                    self._tasks.pop(task_id, None)

        thread = threading.Thread(target=run, name=f"library-{kind}", daemon=True)
        with self._tasks_lock:
            if self._stopping:
                raise _LibraryError("文献库正在关闭。")
            self._tasks[task_id] = thread, cancel
            try:
                thread.start()
            except Exception:
                self._tasks.pop(task_id)
                raise
        return {"task_id": task_id, "model_label": model_label}

    def stop_tasks(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        with self._tasks_lock:
            self._stopping = True
            tasks = list(self._tasks.values())
            for _, cancel in tasks:
                cancel.set()
        _PDF_PAGES.stop(self, deadline)
        if self._pdf_reader is not None:
            self._pdf_reader.close()
            self._pdf_reader = None
        pdf_layout.close_thread_pdf_documents()
        for thread, _ in tasks:
            if thread is not threading.current_thread():
                thread.join(max(0.0, deadline - time.monotonic()))

    def _project_id(self):
        if getattr(self.owner, "mode", None) == "writing":
            return getattr(self.owner, "active_project", None) or ""
        return ""

    def _run(self, operation, *, mutation=False, use_store=True):
        try:
            context = open_library_store(self.owner.root) if use_store else nullcontext()
            with context as store:
                result = operation(store)
            if mutation and not result.get("cancelled"):
                self.notify_updated("library")
            return json.dumps({"ok": True, **result}, ensure_ascii=False, allow_nan=False)
        except json.JSONDecodeError:
            message = "JSON 格式无效。"
        except (_LibraryError, ConnectorError, LibraryAiError, PdfLayoutError, WordReaderError) as error:
            message = _public_error(error)
        except (ValueError, TypeError):
            message = "文献参数无效，请检查必填字段和数据格式。"
        except sqlite3.Error:
            message = "无法读写文献库，请检查文献库状态。"
        except OSError:
            message = "无法访问文件，请检查路径和权限。"
        except Exception:
            message = "文献操作失败，请检查参数或来源配置。"
        return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

    def _pick(self, kind):
        start = str(Path.home())
        if kind == "zotero_local":
            chosen = self.folder_picker and self.folder_picker("选择 Zotero 数据目录（包含 zotero.sqlite）", start)
        elif kind in _PICKERS:
            title, flt = _PICKERS[kind]
            chosen = self.file_picker and self.file_picker(title, start, flt)
        else:
            raise _LibraryError("不支持的文献路径类型。")
        return str(chosen or "")

    @Slot(str, result=str)
    def matchingLibraryIds(self, filter_json: str):
        def match(store):
            filters = _payload(filter_json)
            allowed = ("view", "collection_id", "source_id", "query", "year_from", "year_to",
                       "quartile", "read_status", "attachment", "item_type")
            return {"ids": store.matching_item_ids(**{k: filters[k] for k in allowed if k in filters})}
        return self._run(match)

    @Slot(str, result=str)
    def libraryState(self, filter_json: str = ""):
        def state(store):
            filters = _payload(filter_json)
            project_id = self._project_id()
            project = self.owner.store.get_project(project_id) if project_id else {}
            return {
                "project_id": project_id, "project_name": project.get("name", project_id),
                "translation_save_failures": store.sync_translation_attachments(),
                **store.export_state(
                    view=filters.get("view", "all"), collection_id=filters.get("collection_id", ""),
                    source_id=filters.get("source_id", ""), query=filters.get("query", ""),
                    limit=int(filters.get("limit", 300)), offset=int(filters.get("offset", 0)),
                    **{key: filters[key] for key in ("year_from", "year_to", "quartile", "read_status",
                                                      "attachment", "item_type", "sort") if key in filters},
                ),
            }

        return self._run(state)

    @Slot(result=str)
    def getAiConfig(self):
        def config(store):
            profiles = getattr(self.owner, "api_profiles", None)
            info = list_available_models(profiles)
            settings = store.get_ai_settings()
            if callable(getattr(profiles, "fast_translation_settings", None)):
                settings.setdefault("prefer_fast_model", True)
            return {
                "settings": settings, "writing_default": info["writing_default"],
                "fast_default": info["fast_default"], "models": info["models"],
            }

        return self._run(config)

    @Slot(str, result=str)
    def setAiConfig(self, payload_json: str):
        return self._run(lambda store: {"settings": store.save_ai_settings(_payload(payload_json))})

    @Slot(result=str)
    def getReaderTabs(self):
        return self._run(lambda store: store.get_reader_tabs())

    @Slot(str, result=str)
    def saveReaderTabs(self, payload_json: str):
        return self._run(lambda store: store.save_reader_tabs(_payload(payload_json)))

    def _enrich_metadata(self, ids, *, online=False):
        settings = getattr(self.owner, "literature_settings", None)

        def enrich(db, _model, cancel, progress):
            return enrich_items(db, ids, cancel, progress, online=online, settings=settings)

        return self._start_task("enrich_metadata", None, "", enrich, total=len(ids))

    @Slot(str, bool, result=str)
    def enrichMetadata(self, item_ids_json: str, online: bool = False):
        def start(_store):
            ids = list(dict.fromkeys(string_list(json.loads(item_ids_json))))
            if not ids:
                raise _LibraryError("请选择要补全的文献。")
            return self._enrich_metadata(ids, online=online)

        return self._run(start, use_store=False)

    @Slot(result=str)
    def enrichIncompleteItems(self):
        """Auto-identify placeholder-titled manuscripts/preprints that have a local PDF, once per session."""
        def start(store):
            candidates = []
            for item in store.list_items(view="all", limit=500):
                if item["id"] in self._auto_enriched_ids:
                    continue
                if main_pdf(item) and is_placeholder_title(item.get("title", ""), item):
                    candidates.append(item["id"])
            if not candidates:
                return {"started": False, "count": 0}
            self._auto_enriched_ids.update(candidates)
            task = self._enrich_metadata(candidates, online=False)
            return {**task, "started": True, "count": len(candidates)}

        return self._run(start)

    @Slot(str, str, result=str)
    def translateItem(self, item_id: str, options_json: str = ""):
        def start(store):
            options = _payload(options_json)
            item = store.get_item(item_id)
            if not item:
                raise _LibraryError("文献不存在。")
            model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), fast_translate=True)

            def translate(db, task_model, cancel, _progress):
                summary = bool(options.get("generate_summary", False))
                paper = item
                if (summary and not item.get("abstract")) or (is_placeholder_title(item.get("title", ""), item) and main_pdf(item)):
                    enrich_items(db, [item_id], cancel, _progress)
                    paper = db.get_item(item_id)
                    if summary and (not paper or not paper.get("abstract")):
                        raise LibraryAiError("缺少原文摘要，未生成速览。请先补全元数据或手动填写摘要。")
                updates = translate_item_metadata(
                    task_model, paper, translate_title=bool(options.get("translate_title", True))
                    and not (summary and paper["title_zh"]),
                    translate_abstract=bool(options.get("translate_abstract", True)),
                    generate_summary=summary,
                    on_usage=self._usage_callback(label),
                )
                if cancel.is_set():
                    return {}
                if not updates:
                    raise LibraryAiError("未获得有效译文或摘要，请检查所选字段后重试。")
                if updates.get("title_zh"):
                    updates["title_zh_source"] = "ai"
                updated = db.update_item(item_id, **updates)
                self.notify_updated("library")
                return {"item": updated}

            return self._start_task("translate_item", model, label, translate, item_id=item_id)

        return self._run(start)

    @Slot(str, str, result=str)
    def batchTranslateItems(self, item_ids_json: str = "[]", options_json: str = ""):
        def start(store):
            ids = json.loads(item_ids_json or "[]")
            options = _payload(options_json)
            if ids == []:
                items = store.list_items(
                    view=options.get("view", "all"), collection_id=options.get("collection_id", ""),
                    source_id=options.get("source_id", ""), query=options.get("query", ""),
                    limit=int(options.get("limit", 500)),
                )
            else:
                items = [item for key in dict.fromkeys(string_list(ids)) if (item := store.get_item(key))]
            settings = store.get_ai_settings()
            model, label = resolve_library_model(self.owner, ai_settings=settings, fast_translate=True)

            def translate(db, task_model, cancel, progress):
                return batch_translate_items(
                    task_model, db, items, overwrite_existing=bool(options.get("overwrite_existing", False)),
                    overwrite_zotero=bool(options.get("overwrite_zotero", settings["overwrite_zotero_zh"])),
                    translate_abstract=bool(options.get("translate_abstract", False)),
                    cancel_event=cancel, on_progress=progress, on_usage=self._usage_callback(label),
                )

            task = self._start_task("batch_translate", model, label, translate, total=len(items))
            return {**task, "total": len(items)}

        return self._run(start)

    @Slot(str, result=str)
    def cancelAiTask(self, task_id: str = ""):
        with self._tasks_lock:
            cancelled = False
            for key, (_, cancel) in self._tasks.items():
                if not task_id or key == task_id:
                    cancel.set()
                    cancelled = True
        return json.dumps({"ok": True, "cancelled": cancelled})

    @Slot(str, result=str)
    def getPdfInfo(self, attachment_id: str):
        def info(store):
            att = _readable_attachment(store, attachment_id)
            path = Path(att["file_path"])
            if att["doc_type"] == "docx":
                details = {"page_sizes": [], **inspect_docx_attachment(path)}
            else:
                sizes = _read_viewer_pdf(get_pdf_page_sizes, path)
                details = {"doc_type": "pdf", "page_sizes": sizes, "page_count": len(sizes),
                           "size_bytes": path.stat().st_size, "outline": _read_viewer_pdf(extract_pdf_outline, path)}
            item = store.get_item(att["item_id"])
            attachments = item["attachments"] if item else store.list_attachments(att["item_id"])
            siblings = [_sibling(a, attachment_id) for a in attachments]
            return {
                "attachment": att, "item_id": att["item_id"], "item_title": item["title"] if item else "",
                "item_title_zh": item["title_zh"] if item else "", "is_read": bool(item and item.get("is_read")),
                "sibling_attachments": siblings, "siblings": siblings, "filename": path.name, **details,
                "annotation_count": store.count_pdf_annotations(attachment_id),
                "glossary": store.list_glossary(att["item_id"]),
                "translated_pages": store.list_translated_pages(attachment_id),
            }

        return self._run(info)

    @Slot(str, int, result=str)
    def getWordPage(self, attachment_id: str, page_number: int):
        def page(store):
            att = _readable_attachment(store, attachment_id)
            if att["doc_type"] != "docx":
                raise _LibraryError("请选择本地 Word (.docx) 附件。")
            view = get_docx_page(att["file_path"], page_number)
            return {
                "attachment_id": attachment_id, "doc_type": "docx", **view,
                "translation": _cached_translation(store, attachment_id, view),
                "translated_pages": store.list_translated_pages(attachment_id),
            }

        return self._run(page)

    @Slot(str, result=str)
    def getPdfBinary(self, attachment_id: str):
        def binary(store):
            att = _pdf_attachment(store, attachment_id)
            path = Path(att["file_path"])
            if ".." in path.parts or path.resolve(strict=True) != path.absolute():
                raise _LibraryError("PDF 附件路径无效。")
            if att["link_mode"] == "managed" and path.parent != store._managed_dir(att["item_id"]):
                raise _LibraryError("托管 PDF 附件路径无效。")
            size = path.stat().st_size
            if size > MAX_PDF_BINARY_BYTES:
                raise _LibraryError("PDF 文件超过 50 MB，已自动回退为按页渲染模式。")
            with path.open("rb") as stream:
                if not stream.peek(5).startswith(b"%PDF-"):
                    raise _LibraryError("文件不是有效的 PDF。")
                raw = stream.read(size + 1)
            if len(raw) != size:
                raise _LibraryError("PDF 文件在读取时发生变化，请重试。")
            return {
                "attachment_id": attachment_id, "filename": path.name, "size_bytes": len(raw),
                "base64": base64.b64encode(raw).decode("ascii"),
            }

        return self._run(binary)

    @Slot(str, int, float, float, float, float, result=str)
    def resolvePdfSelection(self, attachment_id: str, page_number: int, x1: float, y1: float,
                            x2: float, y2: float):
        def resolve(store):
            att = _pdf_attachment(store, attachment_id)
            return _read_viewer_pdf(
                resolve_pdf_point_selection, att["file_path"], int(page_number),
                float(x1), float(y1), float(x2), float(y2),
            )

        return self._run(resolve)

    @Slot(str, int, bool, result=str)
    def getPdfPage(self, attachment_id: str, page_number: int, include_image: bool = True):
        def page(store):
            att = _pdf_attachment(store, attachment_id)
            number = int(page_number)
            view = _read_viewer_pdf(extract_pdf_page_layout, att["file_path"], number, include_image=bool(include_image))
            return _pdf_page(store, attachment_id, view)

        return self._run(page)

    @Slot(str)
    def cancelPdfLayout(self, attachment_id: str):
        _PDF_PAGES.cancel_layout(self, attachment_id)

    @Slot(str, str, int, bool, result=str)
    def requestPdfPage(self, request_id: str, attachment_id: str, page_number: int, include_image: bool = False):
        root = self.owner.root
        if not self._stopping and pdf_layout.has_cached_pdf_page(page_number, include_image):
            try:
                store = self._open_pdf_reader()
                if store is not None:
                    hit = store.response(request_id, attachment_id, page_number, include_image)
                    if hit is not None:
                        return hit
            except (sqlite3.Error, OSError, ValueError, TypeError):
                pass  # Let the worker retry busy reads and report any errors.
        try:
            _PDF_PAGES.submit(_PdfRequest(self, root, request_id, attachment_id, page_number, include_image))
        except _LibraryError as exc:
            return json.dumps({"ok": False, "request_id": request_id, "error": str(exc)}, ensure_ascii=False)
        return json.dumps({"ok": True, "request_id": request_id, "queued": True}, ensure_ascii=False)

    @Slot(str, int, float, float, float, float, result=str)
    def renderPdfRegion(self, attachment_id: str, page_number: int, x: float, y: float, w: float, h: float):
        def render(store):
            att = _pdf_attachment(store, attachment_id)
            return _read_viewer_pdf(
                render_pdf_region, att["file_path"], int(page_number), float(x), float(y), float(w), float(h),
            )

        return self._run(render)

    @Slot(str, int, str, str, result=str)
    def askPdfFigure(self, attachment_id: str, page_number: int, figure_json: str, question: str):
        def start(store):
            figure = _payload(figure_json)
            att = _readable_attachment(store, attachment_id)
            number = int(page_number)
            label, caption = figure.get("label", ""), figure.get("caption", "")
            if not isinstance(label, str) or not isinstance(caption, str):
                raise _LibraryError("图表标签和图注必须为文本。")
            if att["doc_type"] == "docx":
                page = get_docx_page(att["file_path"], number)
                figure_id = figure.get("figure_id")
                drawing = next((f for f in page["figures"] if f["figure_id"] == figure_id), None)
                if not drawing:
                    raise _LibraryError("本页未找到指定的 Word 插图。")
                label = drawing["label"] or label
                caption = drawing["caption"] or caption
            else:
                if not all(type(figure.get(k)) in (int, float) for k in "xywh"):
                    raise _LibraryError("PDF 裁剪区域无效。")
                coords = tuple(float(figure[k]) for k in "xywh")
            item = store.get_item(att["item_id"])
            paper_title = item["title"] if item else ""
            ai_settings = store.get_ai_settings()
            use_web_search = figure.get("use_web_search")
            if not isinstance(use_web_search, bool):
                use_web_search = ai_settings.get("qa_web_search", True)
            search_settings = getattr(self.owner, "search_settings", None)
            model, model_label = resolve_library_model(self.owner, ai_settings=ai_settings, task_kind="qa")

            def ask(_db, task_model, cancel, _progress):
                if att["doc_type"] == "docx":
                    raw, mime = extract_docx_figure_bytes(att["file_path"], figure_id)
                    image = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
                    page_context = page["text"]
                    location = {"figure_id": figure_id}
                else:
                    crop = render_pdf_region(att["file_path"], number, *coords)
                    if cancel.is_set():
                        return {"cancelled": True}
                    layout = extract_pdf_page_layout(att["file_path"], number, include_image=False)
                    image = crop["image_data_url"]
                    page_context = layout["raw_text"]
                    location = {"rect": {k: crop[k] for k in "xywh"}}
                result = answer_pdf_figure_question(
                    task_model, image_data_url=image, question=question,
                    label=label, caption=caption, page_number=number, page_context=page_context[:5000],
                    paper_title=paper_title, use_web_search=use_web_search, search_settings=search_settings,
                    cancel_event=cancel, on_usage=self._usage_callback(model_label),
                )
                return {**result, "image_data_url": image, **location}

            return self._start_task("ask_pdf_figure", model, model_label, ask,
                                    attachment_id=attachment_id, page_number=number, doc_type=att["doc_type"])

        return self._run(start)

    @Slot(str, str, int, result=str)
    def saveTranslationAttachment(self, attachment_id: str, mode: str, page_count: int):
        def save(store):
            file = store.save_translation_attachment(attachment_id, mode, page_count)
            if not file:
                raise _LibraryError("找不到译文对应的原文附件。")
            return {"attachment": file}

        return self._run(save, mutation=True)

    def _start_docx_translation(self, store, att, first, last, force, *, batch):
        attachment_id = att["id"]
        pages = parse_docx_document(att["file_path"])["pages"]
        if batch and last <= 0:
            last = len(pages)
        if not 1 <= first <= last <= len(pages):
            raise _LibraryError(f"请选择有效的 Word 页码范围（共 {len(pages)} 页）。")
        kind = "batch_translate_pdf" if batch else "translate_pdf_page"
        context = {"attachment_id": attachment_id, "doc_type": "docx", "page_count": len(pages)}
        if batch:
            context.update(total=last - first + 1, start_page=first, end_page=last)
        else:
            context["page_number"] = first
            if not force and (cached := _cached_translation(store, attachment_id, pages[first - 1])):
                result = {**context, "task_id": uuid4().hex, "cached": True, "blocks": cached["blocks"],
                          "translated_text": cached["translated_text"], "model_label": cached["model_label"],
                          "source_hash": cached["source_hash"],
                          "translated_pages": store.list_translated_pages(attachment_id)}
                self._post_progress({**result, "ok": True, "kind": kind, "status": "done"})
                return result

        item = store.get_item(att["item_id"])
        title = item["title"] if item else ""
        glossary = store.list_glossary(att["item_id"])
        model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), fast_translate=True)
        usage = self._usage_callback(label)

        def translate(db, task_model, cancel, progress):
            def partial(event):
                if event["done"] < event["total"]:
                    db.save_translation_draft(attachment_id, first, len(pages), event["blocks"])
                progress(event)

            def request(number):
                return translate_docx_page(
                    task_model, pages[number - 1], paper_title=title, glossary=glossary,
                    **docx_page_edges(pages, number), cancel_event=cancel, on_usage=usage,
                    on_progress=None if batch else partial,
                )

            def save(number, result):
                if not cancel.is_set():
                    db.save_pdf_translation(attachment_id, number, model_label=label, page_count=len(pages), **result)

            if not batch:
                result = request(first)
                save(first, result)
                return {**result, "ok": True, "cached": False,
                        "translated_pages": db.list_translated_pages(attachment_id)}

            # Only model calls run in parallel. The task thread owns the SQLite connection.
            stats = {"translated": 0, "cached": 0, "failed": 0}

            def report(number, key):
                stats[key] += 1
                progress({**stats, "done": sum(stats.values()), "page_number": number,
                          "translated_pages": db.list_translated_pages(attachment_id)})

            with ThreadPoolExecutor(max_workers=min(4, context["total"])) as pool:
                pending = {}
                for number in range(first, last + 1):
                    if cancel.is_set():
                        break
                    if not force and _cached_translation(db, attachment_id, pages[number - 1]):
                        report(number, "cached")
                    else:
                        pending[pool.submit(request, number)] = number
                for future in as_completed(pending):
                    if cancel.is_set():
                        for task in pending:
                            task.cancel()
                        break
                    number = pending[future]
                    try:
                        save(number, future.result())
                    except Exception:
                        report(number, "failed")
                    else:
                        report(number, "translated")
            return {**stats, "cancelled": cancel.is_set(), "translated_pages": db.list_translated_pages(attachment_id)}

        return {**context, **self._start_task(kind, model, label, translate, **context)}

    @Slot(str, int, bool, result=str)
    def translatePdfPage(self, attachment_id: str, page_number: int, force: bool = False):
        def start(store):
            att = _readable_attachment(store, attachment_id)
            number = int(page_number)
            if att["doc_type"] == "docx":
                return self._start_docx_translation(store, att, number, number, force, batch=False)
            layout = extract_pdf_page_layout(att["file_path"], number, include_image=False)
            context = {"attachment_id": attachment_id, "page_number": number, "page_count": layout["page_count"]}
            if not force and (cached := _cached_layout(store, attachment_id, layout)):
                task_id = uuid4().hex
                self._post_progress({
                    **context, "task_id": task_id, "kind": "translate_pdf_page", "status": "done",
                    "cached": True, "blocks": cached["blocks"], "translated_text": cached["translated_text"],
                    "translated_pages": store.list_translated_pages(attachment_id),
                    "model_label": cached.get("model_label", ""),
                })
                return {"task_id": task_id, "cached": True}
            cross_page_context = extract_cross_page_context(att["file_path"], number)
            glossary = store.list_glossary(att["item_id"])
            ai_settings = store.get_ai_settings()
            translate_figures = bool(ai_settings.get("translate_figure_labels", False))
            model, label = resolve_library_model(self.owner, ai_settings=ai_settings, fast_translate=True)

            def translate(db, task_model, _cancel, progress):
                result = translate_pdf_layout_blocks(
                    task_model, db, att, layout, force=bool(force), model_label=label, on_usage=self._usage_callback(label),
                    cross_page_context=cross_page_context, glossary=glossary,
                    translate_figure_labels=translate_figures,
                    on_partial=lambda blocks: progress({"status": "partial", "blocks": blocks}),
                )
                return {**result, "translated_pages": db.list_translated_pages(attachment_id)}

            return self._start_task("translate_pdf_page", model, label, translate, **context)

        return self._run(start)

    @Slot(str, int, int, bool, result=str)
    def batchTranslatePdfPages(self, attachment_id: str, start_page: int = 1, end_page: int = 0, force: bool = False):
        def start(store):
            att = _readable_attachment(store, attachment_id)
            if att["doc_type"] == "docx":
                return self._start_docx_translation(store, att, int(start_page), int(end_page), force, batch=True)
            page_count = inspect_pdf_attachment(att["file_path"])["page_count"]
            first, last = int(start_page), int(end_page)
            if last <= 0:
                last = min(page_count, first + 19)
            if not 1 <= first <= last <= page_count:
                raise _LibraryError(f"请选择有效的 PDF 页码范围（共 {page_count} 页）。")
            last = min(last, first + 29)
            layout_pages = [
                extract_pdf_page_layout(att["file_path"], number, include_image=False)
                for number in range(first, last + 1)
            ]
            cross_page_map = {
                number: extract_cross_page_context(att["file_path"], number)
                for number in range(first, last + 1)
            }
            glossary = store.list_glossary(att["item_id"])
            ai_settings = store.get_ai_settings()
            translate_figures = bool(ai_settings.get("translate_figure_labels", False))
            model, label = resolve_library_model(self.owner, ai_settings=ai_settings, fast_translate=True)

            def translate(db, task_model, cancel, progress):
                def report(stats):
                    progress({**stats, "translated_pages": db.list_translated_pages(attachment_id)})

                result = batch_translate_pdf_pages(
                    task_model, db, att, layout_pages, force=bool(force), model_label=label,
                    cross_page_map=cross_page_map, glossary=glossary,
                    translate_figure_labels=translate_figures,
                    cancel_event=cancel, on_progress=report, on_usage=self._usage_callback(label),
                )
                return {**result, "translated_pages": db.list_translated_pages(attachment_id)}

            task = self._start_task("batch_translate_pdf", model, label, translate,
                                    attachment_id=attachment_id, total=len(layout_pages))
            return {**task, "total": len(layout_pages), "start_page": first, "end_page": last}

        return self._run(start)

    @Slot(str, int, result=str)
    def translatePageFigures(self, attachment_id: str, page_number: int):
        def start(store):
            att = _pdf_attachment(store, attachment_id)
            number = int(page_number)
            layout = extract_pdf_page_layout(att["file_path"], number, include_image=True)
            image = layout["image_data_url"]
            caption = "\n".join(block["text"] for block in layout["blocks"]
                                if block["kind"] in ("figure_caption", "table"))
            item = store.get_item(att["item_id"])
            paper_title = item["title"] if item else ""
            model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), force_writing=True)

            def translate(_db, task_model, _cancel, _progress):
                result = translate_figure_in_page_image(
                    task_model, image, page_number=number, paper_title=paper_title, caption=caption,
                    on_usage=self._usage_callback(label),
                )
                return {"result_text": result}

            return self._start_task("translate_figures", model, label, translate,
                                    attachment_id=attachment_id, page_number=number, result_text="")

        return self._run(start)

    @Slot(str, result=str)
    def translatePdfSelection(self, payload_json: str):
        return self.translateSelection(payload_json)

    @Slot(str, result=str)
    def translateSelection(self, payload_json: str):
        def start(store):
            data = _payload(payload_json)
            text = data.get("text", "")
            action = data.get("action", "translate")
            if not isinstance(text, str) or not text.strip():
                raise _LibraryError("请先选择需要处理的文本。")
            if action not in ("translate", "explain", "summary", "term"):
                raise _LibraryError("不支持的选文操作。")
            paper_title = data.get("paper_title", "")
            context_text = (data.get("context_text") or "").strip()
            attachment_id = data.get("attachment_id")
            att = _readable_attachment(store, attachment_id) if attachment_id else None
            glossary = store.list_glossary(att["item_id"]) if att else []
            if att and att["doc_type"] == "docx":
                number = int(data.get("page_number") or 1)
                context_text = extract_docx_context(att["file_path"], number, text) or context_text
                if not paper_title:
                    paper_title = (store.get_item(att["item_id"]) or {}).get("title", "")
            elif "context_text" not in data and att and (number := int(data.get("page_number") or 0)) >= 1:
                layout = extract_pdf_page_layout(att["file_path"], number, include_image=False)
                context_text = extract_selection_context(
                    layout["raw_text"], text, start_idx=int(data.get("start_idx", -1)),
                    end_idx=int(data.get("end_idx", -1)), window_chars=240,
                )
            model, label = resolve_library_model(
                self.owner, ai_settings=store.get_ai_settings(), fast_translate=True, max_tokens=768,
            )

            def translate(_db, task_model, _cancel, progress):
                last_sent = None

                def on_delta(partial):
                    nonlocal last_sent
                    now = time.monotonic()
                    if last_sent is None or now - last_sent >= 0.060:
                        last_sent = now
                        progress({"status": "delta", "result_text": partial})

                result = translate_text_selection(
                    task_model, text, action=action, paper_title=paper_title, context_text=context_text,
                    glossary=glossary, on_usage=self._usage_callback(label), on_delta=on_delta,
                )
                return {"result_text": result, "context_used": bool(context_text)}

            task = self._start_task("translate_selection", model, label, translate, action=action, source_text=text)
            return {"task_id": task["task_id"]}

        return self._run(start)

    @Slot(str, result=str)
    def listPdfGlossary(self, item_id: str):
        return self._run(lambda store: {"terms": store.list_glossary(item_id)})

    @Slot(str, result=str)
    def savePdfGlossaryTerm(self, payload_json: str):
        def save(store):
            data = _payload(payload_json)
            item_id = data.get("item_id")
            attachment_id = data.get("attachment_id", "")
            if not item_id and attachment_id:
                att = store.get_attachment(attachment_id)
                if not att:
                    raise _LibraryError("文献附件不存在。")
                item_id = att["item_id"]
            term = store.upsert_glossary_term(
                item_id, data.get("abbr", ""), attachment_id=attachment_id, full_en=data.get("full_en", ""),
                meaning_zh=data.get("meaning_zh", ""), note=data.get("note", ""), page_number=data.get("page_number"),
            )
            return {"term": term, "terms": store.list_glossary(term["item_id"])}

        return self._run(save, mutation=True)

    @Slot(str, result=str)
    def deletePdfGlossaryTerm(self, term_id: str):
        def delete(store):
            term = store.get_glossary_term(term_id)
            deleted = store.delete_glossary_term(term_id)
            return {"deleted": deleted, "terms": store.list_glossary(term["item_id"]) if term else []}

        return self._run(delete, mutation=True)

    @Slot(str, result=str)
    def translatePdfGlossary(self, payload_json: str):
        def start(store):
            data = _payload(payload_json)
            att = _readable_attachment(store, data.get("attachment_id"))
            item_id = att["item_id"]
            rows = data.get("terms")
            if not isinstance(rows, list) or not 1 <= len(rows) <= 20:
                raise _LibraryError("每批请选择 1 至 20 个缩写。")
            existing = store.list_glossary(item_id)
            seen = {t["abbr"].translate(pdf_layout._PDF_DASHES).casefold() for t in existing}
            pending = []
            for row in rows:
                if not isinstance(row, dict):
                    raise _LibraryError("缩写格式无效。")
                abbr, full, page = row.get("abbr"), row.get("full_en"), row.get("page_number")
                if (not isinstance(abbr, str) or not 1 <= len(abbr.strip()) <= 40
                        or not isinstance(full, str) or not 1 <= len(full.strip()) <= 500
                        or type(page) is not int or page < 1):
                    raise _LibraryError("缩写、英文全称或页码无效，请重新扫描。")
                abbr = abbr.strip().translate(pdf_layout._PDF_DASHES)
                if abbr.casefold() not in seen:
                    seen.add(abbr.casefold())
                    pending.append({"abbr": abbr, "full_en": full.strip(), "page_number": page})
            if not pending:
                return {"terms": existing, "added": 0, "failed": 0}
            title = store.get_item(item_id)["title"]
            model, label = resolve_library_model(
                self.owner, ai_settings=store.get_ai_settings(), fast_translate=True, max_tokens=2048,
            )

            def translate(db, task_model, cancel, _progress):
                translated = translate_glossary_terms(task_model, pending, title, self._usage_callback(label))
                if cancel.is_set():
                    return {"cancelled": True}
                added = db.add_glossary_translations(item_id, att["id"], translated) if translated else 0
                if added:
                    self.notify_updated("library")
                return {"terms": db.list_glossary(item_id), "added": added, "failed": len(pending) - len(translated)}

            return self._start_task("translate_glossary", model, label, translate, attachment_id=att["id"])
        return self._run(start)

    @Slot(str, result=str)
    def scanPdfAbbreviations(self, attachment_id: str):
        def scan(store):
            att = _readable_attachment(store, attachment_id)
            if att["doc_type"] == "docx":
                candidates = scan_abbreviations(att["file_path"], att["mime_type"])
            else:
                candidates = _read_viewer_pdf(extract_pdf_abbreviations, att["file_path"])
            return {"candidates": candidates, "existing": store.list_glossary(att["item_id"])}

        return self._run(scan)

    @Slot(str, int, result=str)
    def listPdfAnnotations(self, attachment_id: str, page_number: int = 0):
        def annotations(store):
            number = int(page_number)
            records = store.list_pdf_annotations(attachment_id, page_number=number if number > 0 else None)
            return {"attachment_id": attachment_id, "annotations": records}

        return self._run(annotations)

    @Slot(str, result=str)
    def savePdfAnnotation(self, payload_json: str):
        def save(store):
            data = _payload(payload_json)
            if (data.get("id") or "").strip():
                record = store.update_pdf_annotation(data["id"], note=data.get("note"), color=data.get("color"))
            else:
                if "translation" in data:
                    path = _pdf_attachment(store, data["attachment_id"])["file_path"]
                    layout = _read_viewer_pdf(extract_pdf_page_layout, path, int(data["page_number"]), include_image=False)
                    data.update(_read_viewer_pdf(pdf_layout.resolve_translated_selection,
                                                 path, layout, data["translation"]["ranges"]))
                record = store.add_pdf_annotation(
                    data["attachment_id"], int(data["page_number"]), data["quote_text"],
                    item_id=data.get("item_id", ""), note=data.get("note", ""), color=data.get("color", "yellow"),
                    rects=data.get("rects"), start_idx=int(data.get("start_idx", -1)),
                    end_idx=int(data.get("end_idx", -1)), translation=data.get("translation"),
                )
            return {"annotation": record}

        return self._run(save, mutation=True)

    @Slot(str, result=str)
    def deletePdfAnnotation(self, annotation_id: str):
        return self._run(lambda store: {"deleted": store.delete_pdf_annotation(annotation_id)}, mutation=True)

    @Slot(str, result=str)
    def exportPdfAnnotations(self, attachment_id: str):
        def export(store):
            att = store.get_attachment(attachment_id)
            if not att:
                raise _LibraryError("文献附件不存在。")
            item = store.get_item(att["item_id"])
            records = store.list_pdf_annotations(attachment_id)
            parts = ["# " + (item["title"] if item else att["title"])]
            if item and item["title_zh"]:
                parts.append(item["title_zh"])
            page = None
            for record in records:  # The store sorts by page, then creation time.
                if record["page_number"] != page:
                    page = record["page_number"]
                    parts.append(f"## 第 {page} 页")
                color = _ANNOTATION_LABELS[record["color"]]
                quote = "\n".join("> " + line for line in record["quote_text"].splitlines())
                parts.append(f"{quote} [{color}]")
                if translation := record.get("translation"):
                    parts.append("> 译文：" + "\n> ".join(translation["quote"].splitlines()))
                if note := record["note"].strip():
                    parts.append("- 批注：" + "\n  ".join(note.splitlines()))
            return {"markdown": "\n\n".join(parts) + "\n", "count": len(records)}

        return self._run(export)

    @Slot(str, result=str)
    @Slot(str, str, str, result=str)
    def askLibraryPapers(self, item_ids_json: str, question: str = "", extra_context: str = ""):
        def start(store):
            # The original web client sends one JSON object, including conversation history.
            raw = json.loads(item_ids_json)
            data = raw if isinstance(raw, dict) else {"item_ids": raw, "question": question}
            ids = data.get("item_ids")
            query = data.get("question")
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 8
                    or not all(isinstance(key, str) and key.strip() for key in ids)):
                raise _LibraryError("请选择 1 至 8 篇文献。")
            if not isinstance(query, str) or not query.strip():
                raise _LibraryError("请输入文献问题。")
            query = query.strip()
            ids = list(dict.fromkeys(string_list(ids)))
            extra = data.get("extra_context", extra_context)
            if isinstance(extra, str) and extra.lstrip().startswith("{"):
                try:
                    extra = json.loads(extra)
                except json.JSONDecodeError:
                    pass  # A plain-text excerpt can also start with a brace.
            if isinstance(extra, dict):
                data = {**data, **extra}
                extra = ""
            context_text = data.get("context", data.get("context_text", extra))
            if not isinstance(context_text, str):
                context_text = ""
            _, page, _ = parse_reader_question(query)
            focus_page = data.get("focus_page")
            if type(focus_page) is not int or focus_page < 1:
                focus_page = page
            ai_settings = store.get_ai_settings()
            use_web_search = data.get("use_web_search")
            if not isinstance(use_web_search, bool):
                use_web_search = ai_settings.get("qa_web_search", True)
            search_settings = getattr(self.owner, "search_settings", None)
            model, label = resolve_library_model(self.owner, ai_settings=ai_settings, task_kind="qa")
            _require_pdf_thread()
            contexts = prepare_library_qa_contexts(
                model, store, ids, query, focus_page=focus_page, attachment_id=data.get("attachment_id"),
                context_text=context_text,
            )

            def ask(db, task_model, cancel, _progress):
                return answer_library_question(
                    task_model, db, ids, query, history=data.get("history"), prepared_contexts=contexts,
                    context_text=context_text, focus_page=focus_page, use_web_search=use_web_search,
                    search_settings=search_settings, cancel_event=cancel,
                    model_label=label, on_usage=self._usage_callback(label),
                )

            return self._start_task("ask_papers", model, label, ask, item_ids=ids)

        return self._run(start)

    def _research_project(self, data):
        project = self._project_id()
        if not project or project != data.get("project"):
            raise _LibraryError("请先选择当前学术写作项目。")
        return project

    @Slot(str, result=str)
    def researchAttachment(self, attachment_id: str):
        return self._run(lambda store: {"file": _readable_attachment(store, attachment_id)})

    @Slot(str, result=str)
    def researchReports(self, payload_json: str):
        def manage(store):
            data = _payload(payload_json)
            project = self._research_project(data)
            result = research.manage(store, project, data)
            if data.get("action") == "state":
                result["project_name"] = (self.owner.store.get_project(project) or {}).get("name", "")
            if data.get("action") == "add":
                self.notify_updated("library")
            return result
        return self._run(manage)

    @Slot(str, result=str)
    def readResearchDraft(self, project_id: str):
        def pick(_):
            self._research_project({"project": project_id})
            folder = self.owner.store.project_workspace_dir(project_id)
            folder = folder or Path(self.owner.root) / "writing" / project_id / "files"
            chosen = self.file_picker and self.file_picker(
                "选择待分析稿件", str(folder), "稿件 (*.docx *.pdf *.md *.tex *.txt)")
            if not chosen:
                return {"cancelled": True}
            path = Path(chosen)

            def read(_db, _model, _cancel, _progress):
                return {"text": read_manuscript(path), "filename": path.name}
            return self._start_task("research_input", None, "", read)
        return self._run(pick, use_store=False)

    @Slot(str, result=str)
    def runResearch(self, payload_json: str):
        def start(store):
            data = _payload(payload_json)
            project = self._research_project(data)
            kind, text = data.get("kind"), data.get("text", "")
            if kind not in research.MODES or not isinstance(text, str) or len(text) > MAX_MANUSCRIPT_CHARS:
                raise _LibraryError("请选择分析任务，稿件最多 12 万字符。")
            data["text"] = text.strip()
            settings = getattr(self.owner, "literature_settings", None)
            scanning = kind == "monitor"
            if scanning:
                data["text"] = " ".join(text.split())
                if not 1 <= len(data["text"]) <= 220:
                    raise _LibraryError("请输入 1 至 220 字符的公开检索词。")
                model, label = None, "文献检索"
            else:
                model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), task_kind="qa")
            key = (project, data["text"].casefold()) if scanning else None
            if scanning:
                with self._tasks_lock:
                    if key in self._research_scans:
                        raise _LibraryError("此主题正在更新。")
                    self._research_scans.add(key)

            def work(db, task_model, cancel, _progress):
                try:
                    return research.run(db, project, data, task_model, label, settings, cancel,
                                        self._usage_callback(label))
                finally:
                    if scanning:
                        with self._tasks_lock:
                            self._research_scans.discard(key)
            try:
                return self._start_task("research", model, label, work, project_id=project)
            except Exception:
                if scanning:
                    with self._tasks_lock:
                        self._research_scans.discard(key)
                raise
        return self._run(start)

    @Slot(str, result=str)
    def getReadingCard(self, item_id: str):
        return self._run(lambda store: {"card": load_card(store, item_id), "labels": SECTIONS})

    @Slot(str, str, result=str)
    def saveReadingCard(self, item_id: str, payload_json: str):
        return self._run(lambda store: {"card": save_card(store, item_id, _payload(payload_json))})

    @Slot(str, str, result=str)
    def generateReadingCard(self, item_id: str, attachment_id: str):
        def start(store):
            att = _readable_attachment(store, attachment_id)
            if att["item_id"] != item_id:
                raise _LibraryError("附件与所选文献不匹配。")
            model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), task_kind="qa")
            path = Path(att["file_path"])

            def generate(_db, task_model, cancel, _progress):
                if att["doc_type"] == "pdf":
                    try:
                        pages = pdf_layout.extract_pdf_page_texts(path, cancel_event=cancel)
                    finally:
                        pdf_layout.close_thread_pdf_documents()
                else:
                    pages = [page["text"] for page in parse_docx_document(path)["pages"]]
                if cancel.is_set():
                    return {"cancelled": True}
                excerpts = card_excerpts(model, pages)
                partial = any(text.strip() and excerpts.get(i, "").partition("\n")[2] != text.strip()
                              for i, text in enumerate(pages, 1))
                sections = generate_card(task_model, att, excerpts, on_usage=self._usage_callback(label))
                return {"sections": sections, "partial": partial, "page_count": len(excerpts)}

            return self._start_task("reading_card", model, label, generate, item_id=item_id)

        return self._run(start)

    @Slot(str, str, result=str)
    def exportReadingCard(self, item_id: str, fmt: str):
        def export(store):
            item = store.get_item(item_id)
            card = load_card(store, item_id)
            if not item or not card["sections"]:
                raise _LibraryError("请先保存精读笔记。")
            if not self.card_file_picker or fmt not in ("md", "docx"):
                raise _LibraryError("请从桌面端选择 Markdown 或 Word 格式导出。")
            flt = "Markdown (*.md)" if fmt == "md" else "Word 文档 (*.docx)"
            name = "".join(c for c in item["title"] if c.isalnum() or c in " -_")[:60]
            chosen = self.card_file_picker(f"精读笔记-{name}.{fmt}", flt)
            if not chosen:
                return {"cancelled": True}
            target = Path(chosen)
            if target.suffix.lower() != "." + fmt:
                raise _LibraryError(f"文件名请以 .{fmt} 结尾。")
            export_card(target, item, card["sections"])
            return {"filename": target.name}

        return self._run(export)

    @Slot(str, result=str)
    def listQaHistory(self, item_id: str = ""):
        return self._run(lambda store: {"records": store.list_qa_records(item_id=item_id, limit=40)})

    @Slot(str, result=str)
    def deleteQaHistory(self, qa_id: str):
        return self._run(lambda store: {"deleted": store.delete_qa_record(qa_id)})

    @Slot(result=str)
    def detectManagers(self):
        return self._run(lambda _: {"detected": detect_all_managers()}, use_store=False)

    @Slot(str, result=str)
    def browseManagerPath(self, kind: str):
        def browse(_):
            chosen = self._pick(kind)
            return {"path": chosen, "cancelled": not bool(chosen)}

        return self._run(browse, use_store=False)

    def _sync_and_enrich(self, store, source_id):
        # Enrich newly linked PDFs as well as existing items from this source with placeholder titles.
        watermark = store.db.execute("SELECT COALESCE(MAX(rowid),0) FROM attachments").fetchone()[0]
        counts = _sync_source(store, source_id)
        ids = [row[0] for row in store.db.execute(
            """SELECT DISTINCT item_id FROM attachments
               WHERE rowid>? AND source_id=? AND link_mode!='external_url'
               AND (mime_type='application/pdf' OR lower(file_path) LIKE '%.pdf')""",
            (watermark, source_id),
        )]
        seen = set(ids)
        for item in store.list_items(source_id=source_id, limit=500):
            if item["id"] not in seen and main_pdf(item) and is_placeholder_title(item.get("title", ""), item):
                ids.append(item["id"])
                seen.add(item["id"])
        if ids:
            self._enrich_metadata(ids)
        return counts

    @Slot(str, result=str)
    def connectSource(self, payload_json: str):
        def connect(store):
            data = _payload(payload_json)
            key = validate_key(data.get("api_key", ""))
            source = store.upsert_source(
                data.get("source_type", ""), _public_config(data.get("name", ""), key),
                _public_config(data.get("location", ""), key), source_id=data.get("source_id", ""),
                config=_public_config(data.get("config", {}), key),
                enabled=bool(data.get("enabled", True)), auto_sync=bool(data.get("auto_sync", False)),
            )
            source_id = source["id"]
            if key:
                store.set_source_secret(source_id, key)
            sync = None
            if data.get("sync_now", True):
                try:
                    sync = self._sync_and_enrich(store, source_id)
                except _LibraryError as error:
                    # The source and its failed sync status are already persisted.
                    return {"ok": False, "error": str(error), "source": store.get_source(source_id), "sync": None}
            return {"source": store.get_source(source_id), "sync": sync}

        return self._run(connect, mutation=True)

    @Slot(str, result=str)
    def syncSource(self, source_id: str = ""):
        def sync(store):
            ids = [source_id] if source_id else [s["id"] for s in store.list_sources() if s["enabled"]]
            summary = dict.fromkeys(("added", "updated", "collections", "attachments"), 0)
            results = []
            for key in ids:
                try:
                    counts = self._sync_and_enrich(store, key)
                except _LibraryError as error:
                    results.append({"source_id": key, "ok": False, "error": str(error)})
                    continue
                for field in summary:
                    summary[field] += counts.get(field, 0)
                results.append({"source_id": key, "ok": True, **counts})
            result = {"summary": summary, "results": results}
            failures = [row["error"] for row in results if not row["ok"]]
            if failures:
                result.update(ok=False, error="；".join(dict.fromkeys(failures)))
            return result

        return self._run(sync, mutation=True)

    @Slot(bool, result=str)
    def syncStaleSources(self, force: bool = False):
        def sync(_):
            stale = []
            for source in list_enabled_local_sources(self.owner.root):
                sig = local_source_signature(source["source_type"], source["location"])
                if sig and (force or sig != source["config"].get("last_source_signature", "")):
                    stale.append(source["id"])

            synced, errors = [], []
            summary = dict.fromkeys(("sources", "added", "updated", "attachments"), 0)
            if stale:
                with open_library_store(self.owner.root) as store:
                    for key in stale:
                        try:
                            counts = self._sync_and_enrich(store, key)
                        except _LibraryError as error:
                            errors.append({"source_id": key, "error": str(error)})
                            continue
                        synced.append({"source_id": key, **counts})
                        for field in ("added", "updated", "attachments"):
                            summary[field] += counts.get(field, 0)
                summary["sources"] = len(synced)
                self.notify_updated("library")
            return {"synced": synced, "changed": bool(synced), "summary": summary, "errors": errors}

        return self._run(sync, use_store=False)

    @Slot(str, bool, result=str)
    def removeSource(self, source_id: str, remove_items: bool = False):
        return self._run(lambda store: {
            "deleted": store.delete_source(source_id, remove_items=bool(remove_items)),
        }, mutation=True)

    @Slot(str, str, result=str)
    def createCollection(self, name: str, parent_id: str = ""):
        return self._run(lambda store: {
            "collection": store.create_collection(name, parent_id=parent_id),
        }, mutation=True)

    @Slot(str, str, result=str)
    def renameCollection(self, collection_id: str, name: str):
        return self._run(lambda store: {
            "collection": store.rename_collection(collection_id, name),
        }, mutation=True)

    @Slot(str, result=str)
    def deleteCollection(self, collection_id: str):
        return self._run(lambda store: {"deleted": store.delete_collection(collection_id)}, mutation=True)

    @Slot(str, result=str)
    def setItemCollections(self, payload_json: str):
        def update(store):
            data = _payload(payload_json)
            ids = data.get("item_ids")
            if ids is None:
                ids = [data.get("item_id", "")]
            ids = string_list(ids)
            collection_ids = data.get("collection_ids") or []
            if not isinstance(collection_ids, list) or any(not isinstance(value, str) for value in collection_ids):
                raise _LibraryError("分类 ID 必须为字符串列表。")
            items = []
            for item_id in ids:
                items.extend(store.set_item_collections(item_id, collection_ids))
            return {"updated": len(items), "items": items,
                    "endnote_pending": store.export_state()["counts"].get("endnote_pending", 0)}

        return self._run(update, mutation=True)

    @Slot(str, result=str)
    def getEndNoteSyncQueue(self, source_id: str = ""):
        def queue(store):
            rows = store.list_outbox(source_id=source_id)
            counts = {action: sum(row["action"] == action for row in rows) for action in ("add", "move", "trash")}
            exe = find_endnote_executable()
            return {
                "endnote_available": bool(exe),
                "endnote_exe": str(exe) if exe else "",
                "pending": rows,
                "counts": {**counts, "total": len(rows)},
            }

        return self._run(queue)

    @Slot(str, result=str)
    def pushToEndNote(self, payload_json: str = ""):
        def push(store):
            data = _payload(payload_json)
            source_id = data.get("source_id", "")
            pending = store.list_outbox(source_id=source_id)
            item_ids = string_list(data.get("item_ids") or [])
            wanted_ids = set(item_ids)
            wanted_outbox = set(string_list(data.get("outbox_ids") or []))
            selected = [
                row for row in pending if row["action"] == "add"
                and (not wanted_ids and not wanted_outbox
                     or row["item_id"] in wanted_ids or row["id"] in wanted_outbox)
            ]
            if item_ids:
                items = [store.get_item(item_id) for item_id in item_ids]
                items = [item for item in items if item and not item.get("trashed")]
            else:
                items = [store.get_item(row["item_id"]) for row in selected if row["item_id"]]
                items = [item for item in items if item]
            if not items:
                raise _LibraryError("没有待推送到 EndNote 的新增文献。")
            result = push_items_to_endnote(
                items, out_dir=Path(self.owner.root) / LIBRARY_DIR_NAME,
                launcher=self._endnote_launcher, group_label=data.get("group_label", ""),
            )
            if selected:
                store.mark_outbox_status([row["id"] for row in selected], "sent")
            return {
                **result,
                "message": f"已通过 EndNote 官方 .enw 通道发送 {result['pushed']} 篇文献，EndNote 将自动导入。",
            }

        return self._run(push, mutation=True)

    @Slot(str, result=str)
    def exportEndNoteSyncGuide(self, source_id: str = ""):
        def export(store):
            rows = store.list_outbox(source_id=source_id)
            lines = ["EndNote 同步核对清单", ""]
            additions = []
            for row in rows:
                year = row.get("year") or "年份未知"
                title = row.get("title") or row.get("detail", {}).get("title") or "无标题文献"
                if row["action"] == "add":
                    lines.append(f"[新增] {title}（{year}）")
                    if row.get("item_id") and (item := store.get_item(row["item_id"])):
                        additions.append(item)
                elif row["action"] == "move":
                    target = "、".join(row.get("detail", {}).get("target_collection_names") or []) or "未分组"
                    lines.append(f"[改分组] {title}（{year}）→ {target}")
                else:
                    lines.append(f"[删除] {title}（{year}）→ EndNote 待核对删除/回收站状态")
            enw_path = ""
            if additions:
                result = push_items_to_endnote(
                    additions, out_dir=Path(self.owner.root) / LIBRARY_DIR_NAME,
                    launcher=lambda _exe, _path: True, group_label="",
                )
                enw_path = result["enw_path"]
            return {"text": "\n".join(lines), "enw_path": enw_path, "count": len(rows)}

        return self._run(export)

    @Slot(str, result=str)
    def saveItem(self, payload_json: str):
        def save(store):
            data = _payload(payload_json)
            item_id = data.get("id")
            allowed = ITEM_FIELDS if item_id else _ADD_FIELDS
            fields = {key: data[key] for key in allowed if key in data}
            if "collection_ids" in data:
                fields["collection_ids"] = data["collection_ids"]
            if item_id:
                return {"item": store.update_item(item_id, **fields)}
            if not fields.get("title"):
                raise _LibraryError("请填写文献标题。")
            fields.setdefault("project_id", self._project_id())
            source_id = data.get("push_to_source_id")
            if source_id:
                fields.pop("source_id", None)
                fields.pop("external_key", None)
            item = store.add_item(**fields)
            if source_id:
                source = store.get_source(source_id)
                if not source or source["source_type"] != "zotero_web":
                    return {"ok": False, "error": "文献已保存到本地，请选择 Zotero 云端来源。", "item": item}
                config = source["config"]
                user_id = (config.get("user_id") or config.get("library_id")
                           or config.get("group_id") or source["location"])
                try:
                    pushed = push_item_to_zotero_web_api(
                        user_id, store.get_source_secret(source_id), item,
                        library_type=config.get("library_type") or "users",
                    )
                    item = store.update_item(item["id"], source_id=source_id, external_key=pushed["external_key"])
                except Exception:
                    return {"ok": False, "item": item,
                            "error": "文献已保存到本地，写回 Zotero 失败，请检查网络、文库 ID 和密钥写入权限。"}
            if data.get("push_to_endnote") or store._endnote_sources_for_item(item["id"]) or (
                    item.get("source_id") and (source := store.get_source(item["source_id"]))
                    and source["source_type"] == "endnote_local"):
                queued = store.record_endnote_add(item["id"])
                if data.get("push_to_endnote") and not queued:
                    endnote_sources = [source for source in store.list_sources()
                                       if source["source_type"] == "endnote_local"]
                    if endnote_sources:
                        source = endnote_sources[0]
                        queued = [store.record_outbox(
                            source["id"], "add", item_id=item["id"],
                            external_key=item.get("external_key", ""),
                            detail={"title": item.get("title", ""), "year": item.get("year"),
                                    "doi": item.get("doi", "")},
                        )]
                if data.get("push_to_endnote"):
                    pushed = push_items_to_endnote(
                        [item], out_dir=Path(self.owner.root) / LIBRARY_DIR_NAME,
                        launcher=self._endnote_launcher, group_label=data.get("group_label", ""),
                    )
                    if queued:
                        store.mark_outbox_status([row["id"] for row in queued], "sent")
                    return {"item": item, **pushed,
                            "message": f"已通过 EndNote 官方 .enw 通道发送 {pushed['pushed']} 篇文献，EndNote 将自动导入。"}
            return {"item": item}

        return self._run(save, mutation=True)

    @Slot(str, str, result=str)
    def lookupAndAdd(self, query_or_doi: str, collection_id: str = ""):
        def lookup(store):
            data = lookup_reference_metadata(
                query_or_doi, literature_settings=getattr(self.owner, "literature_settings", None),
            )
            item = store.add_item(
                **data, collection_ids=[collection_id] if collection_id else None, project_id=self._project_id(),
            )
            queued = store.record_endnote_add(item["id"])
            return {"item": item, "endnote_pending": len(queued)}

        return self._run(lookup, mutation=True)

    @Slot(str, str, result=str)
    def importFile(self, file_path: str = "", collection_id: str = ""):
        def load(store):
            chosen = file_path or self._pick("import_file")
            if not chosen:
                return {"cancelled": True, "added": 0, "items": []}
            path = Path(chosen).expanduser()
            if path.suffix.lower() == ".doc":
                raise WordReaderError(LEGACY_DOC_ERROR)
            if is_docx_path(path):
                if not path.is_file():
                    raise _LibraryError("找不到要导入的 Word 文件。")
                snapshot = {"items": [{"title": path.stem, "attachments": [
                    {"file_path": str(path.resolve()), "mime_type": DOCX_MIME},
                ]}]}
            else:
                snapshot = import_reference_file(chosen)
            copy_file = path.suffix.lower() in (".pdf", ".docx")
            added = []
            for entry in snapshot["items"]:
                fields = {key: entry[key] for key in _ADD_FIELDS if key in entry}
                fields["project_id"] = self._project_id()
                item = store.add_item(
                    **fields, collection_ids=[collection_id] if collection_id else None,
                )
                for attachment in entry.get("attachments", []):
                    path = attachment.get("file_path") or attachment.get("url")
                    if not path:
                        continue
                    item["attachments"].append(store.add_attachment(
                        item["id"], path, copy_file=copy_file and attachment.get("link_mode") != "external_url",
                        title=attachment.get("title", ""), mime_type=attachment.get("mime_type", ""),
                        link_mode=attachment.get("link_mode", ""), external_key=attachment.get("external_key", ""),
                    ))
                added.append(item)
                store.record_endnote_add(item["id"])
            ids = [item["id"] for item in added if main_pdf(item)]
            if ids:
                self._enrich_metadata(ids)
            return {"cancelled": False, "added": len(added), "items": added}

        return self._run(load, mutation=True)

    @Slot(str, result=str)
    def markOpened(self, item_id: str):
        return self._run(lambda store: {"item": store.mark_opened(item_id)}, mutation=True)

    @Slot(str, result=str)
    def recordOpened(self, item_id: str):
        return self._run(lambda store: {"item": store.record_opened(item_id)}, mutation=True)

    @Slot(str, bool, result=str)
    def setItemsRead(self, item_ids_json: str, is_read: bool):
        def update(store):
            raw = item_ids_json.strip()
            ids = json.loads(raw) if raw.startswith(("[", '"')) else raw
            result = store.set_read_status(ids, bool(is_read))
            return {"updated": result["updated"], "is_read": result["is_read"], "item": result.get("item")}

        return self._run(update, mutation=True)

    @Slot(str, result=str)
    def trashItem(self, item_id: str):
        return self._run(lambda store: {"trashed": store.trash_item(item_id)}, mutation=True)

    @Slot(str, result=str)
    def restoreItem(self, item_id: str):
        return self._run(lambda store: {"restored": store.restore_item(item_id)}, mutation=True)

    @Slot(str, result=str)
    def deleteItem(self, item_id: str):
        return self._run(lambda store: {"deleted": store.delete_item_permanently(item_id)}, mutation=True)

    @Slot(str, result=str)
    def dismissEndNoteQueue(self, outbox_id: str = ""):
        return self._run(lambda store: {
            "dismissed": store.mark_outbox_status(outbox_id, "dismissed"),
        }, mutation=True)

    @Slot(result=str)
    def emptyTrash(self):
        return self._run(lambda store: {"deleted_count": store.empty_trash()}, mutation=True)

    @Slot(str, str, bool, result=str)
    def addAttachment(self, item_id: str, file_path: str = "", copy_file: bool = True):
        def add(store):
            chosen = file_path or self._pick("attachment")
            if not chosen:
                return {"cancelled": True, "attachment": None}
            attachment = store.add_attachment(item_id, chosen, copy_file=bool(copy_file))
            if main_pdf({"attachments": [attachment]}):
                self._enrich_metadata([item_id])
            return {"cancelled": False, "attachment": attachment}

        return self._run(add, mutation=True)

    @Slot(str, result=str)
    def checkPaperDuplicates(self, item_id: str):
        def check(store, _model, cancel, _progress):
            return duplicate_report(store, item_id, cancel)

        return self._run(lambda _: self._start_task("paper_duplicates", None, "", check, item_id=item_id),
                         use_store=False)

    @Slot(str, str, result=str)
    def setPrimaryAttachment(self, item_id: str, attachment_id: str):
        return self._run(lambda store: {
            "item": store.set_primary_attachment(item_id, attachment_id),
        }, mutation=True)

    @Slot(str, result=str)
    def openAttachment(self, attachment_id: str):
        def launch(store):
            entry = _attachment(store, attachment_id)
            if not self.open_path(entry["file_path"]):
                raise _LibraryError("无法打开文献附件，请检查默认应用。")
            store.mark_opened(entry["item_id"])
            return {"opened": True}

        return self._run(launch, mutation=True)

    @Slot(str, result=str)
    def revealAttachment(self, attachment_id: str):
        def reveal(store):
            entry = _attachment(store, attachment_id, local_only=True)
            if not self.reveal_path(entry["file_path"]):
                raise _LibraryError("无法定位文献附件。")
            return {"revealed": True}

        return self._run(reveal)

    @Slot(str, result=str)
    def saveAttachmentAs(self, attachment_id: str):
        def save(store):
            entry = _attachment(store, attachment_id, local_only=True)
            source = Path(entry["file_path"])
            if not self.attachment_file_picker:
                raise _LibraryError("无法打开附件保存窗口。")
            ext = source.suffix[1:]
            filters = "所有文件 (*)"
            if ext.isalnum():
                filters = f"{ext.upper()} 文件 (*.{ext});;{filters}"
            chosen = self.attachment_file_picker(source.name, filters)
            if not chosen:
                return {"cancelled": True}
            target = Path(chosen)
            if target.exists() and target.samefile(source):
                raise _LibraryError("请选择与原附件不同的文件名或位置。")
            output = QSaveFile(str(target))
            with source.open("rb") as original:
                if not output.open(QIODevice.OpenModeFlag.WriteOnly):
                    raise _LibraryError("无法写入目标文件，请检查保存位置。")
                while chunk := original.read(1024 * 1024):
                    if output.write(chunk) != len(chunk):
                        raise _LibraryError("附件保存失败，请检查磁盘空间。")
            if not output.commit():
                raise _LibraryError("无法保存附件，请检查文件是否被占用。")
            return {"path": str(target)}

        return self._run(save)

    @Slot(str, result=str)
    def deleteAttachment(self, attachment_id: str):
        return self._run(lambda store: {
            "deleted": store.delete_attachment(attachment_id, delete_managed_file=True),
        }, mutation=True)

    @Slot(str, bool, result=str)
    def refreshJournalMetrics(self, item_id: str = "", allow_online: bool = False):
        def refresh(store):
            # Updating metrics changes the list order, so take a snapshot before writing.
            items = [store.get_item(item_id)] if item_id else store.list_items(limit=sys.maxsize)
            count = 0
            updated_item = None
            for item in items:
                if not item:
                    raise _LibraryError("文献不存在。")
                fields = [key for key in METRIC_FIELDS if item_id or not item[key]]
                if not fields:
                    continue
                metrics = lookup_journal_metrics(
                    item["journal"], issn=item["issn"], extra=item["extra"], tags=item["tags"],
                    allow_online=bool(allow_online), data_root=self.owner.root,
                )
                changes = {key: metrics[key] for key in fields if metrics.get(key) and metrics[key] != item[key]}
                if changes:
                    item = store.update_item(item["id"], **changes)
                    count += 1
                if item_id:
                    updated_item = item
            return {"updated": count, "item": updated_item}

        return self._run(refresh, mutation=True)

    @Slot(result=str)
    def getJournalMetricsStatus(self):
        return self._run(lambda _: {
            **get_metrics_db_status(self.owner.root), "syncing": bool(self._metrics_sync_active),
        }, use_store=False)

    def _refresh_metrics(self, root, *, scheme=None, fields=METRIC_FIELDS, allow_online=False):
        scheme = scheme or get_partition_scheme(root)
        updates = {}
        with open_library_store(root) as store:
            items = store.list_items(limit=sys.maxsize)
            for item in items:
                metrics = lookup_journal_metrics(
                    item["journal"], issn=item["issn"], extra=item["extra"], tags=item["tags"],
                    allow_online=allow_online, data_root=root, partition_scheme=scheme, prefer_local_db=True,
                )
                changes = {k: metrics[k] for k in fields if metrics.get(k) and metrics[k] != item[k]}
                if changes:
                    updates[item["id"]] = changes
            count = store.update_item_metrics(updates) if updates else 0
        return count, len(items)

    @Slot(str, bool, result=str)
    def setJournalPartitionScheme(self, scheme: str, refresh_existing: bool = True):
        def change(_):
            root = self.owner.root
            set_partition_scheme(scheme, root)
            count = 0
            if refresh_existing:
                count, _ = self._refresh_metrics(root, scheme=scheme, fields=("cas_partition",))
                if count:
                    self.notify_updated("library")
            return {"partition_scheme": scheme, "updated_items": count, "status": get_metrics_db_status(root)}

        return self._run(change, use_store=False)

    def _pick_metrics_files(self):
        title, flt = "导入期刊分区 / JCR 文件", "CSV/JSON 文件 (*.csv *.json);;所有文件 (*)"
        if self.metrics_file_picker:
            return self.metrics_file_picker(title, "", flt)
        if self.file_picker and self.parent() is None:
            return self.file_picker(title, "", flt)
        from PySide6.QtWidgets import QApplication, QFileDialog, QWidget
        if not isinstance(QApplication.instance(), QApplication):
            return []
        parent = self.parent() if isinstance(self.parent(), QWidget) else None
        return QFileDialog.getOpenFileNames(parent, title, "", flt)[0]

    @Slot(str, result=str)
    def importJournalMetricsFiles(self, paths_json: str = ""):
        def load(_):
            raw = paths_json.strip()
            if raw:
                paths = json.loads(raw) if raw.startswith(("[", '"')) else raw
            else:
                paths = self._pick_metrics_files()
            if isinstance(paths, tuple) and paths and isinstance(paths[0], list):
                paths = paths[0]
            if isinstance(paths, (str, Path)):
                paths = [paths] if paths else []
            if not paths:
                return {"cancelled": True}
            if not isinstance(paths, (tuple, list)) or not all(isinstance(p, (str, Path)) for p in paths):
                raise _LibraryError("请选择 CSV 或 JSON 期刊指标文件。")
            root = self.owner.root
            try:
                results = [import_metrics_file(p, data_root=root) for p in paths]
            except ValueError as error:
                raise _LibraryError(str(error)) from error
            return {"imported": results, "status": get_metrics_db_status(root)}

        return self._run(load, use_store=False)

    @Slot(bool, result=str)
    def syncOnlineJournalMetrics(self, refresh_existing: bool = True):
        root = self.owner.root
        task_id = uuid4().hex
        cancel = threading.Event()
        base = {"task_id": task_id, "kind": "metrics_sync", "updated_items": 0, "metrics_status": None}

        def progress(event):
            if cancel.is_set():
                raise InterruptedError("期刊同步已停止。")
            self._post_progress({**base, **event, "status": "running", "percent": int(event["percent"] * .95)})

        def run():
            try:
                base["metrics_status"] = get_metrics_db_status(root)
                result = sync_online_metrics(data_root=root, on_progress=progress, opener=self._metrics_opener)
                base["metrics_status"] = result["status"]
                count = 0
                if refresh_existing and not cancel.is_set():
                    self._post_progress({**base, "status": "running", "percent": 96,
                                         "message": "正在刷新文献期刊指标。"})
                    count, _ = self._refresh_metrics(root)
                    self.notify_updated("library")
                message = "期刊指标库同步完成。" + "；".join(result["warnings"])
                final = {**base, "status": "done", "percent": 100, "message": message, "updated_items": count,
                         "synced": result["synced"], "warnings": result["warnings"]}
            except Exception as exc:
                message = _public_error(exc) or "期刊指标库同步失败。"
                final = {**base, "status": "error", "percent": 100, "message": message, "error": message}
            finally:
                with self._tasks_lock:
                    self._metrics_sync_active = False
                    self._tasks.pop(task_id, None)
            self._post_progress(final)

        def start(_):
            thread = threading.Thread(target=run, name="library-metrics-sync", daemon=True)
            with self._tasks_lock:
                if self._stopping:
                    raise _LibraryError("文献库正在关闭。")
                if self._metrics_sync_active:
                    raise _LibraryError("期刊指标库正在同步中，请稍候。")
                self._metrics_sync_active = True
                self._tasks[task_id] = thread, cancel
                try:
                    thread.start()
                except Exception:
                    self._metrics_sync_active = False
                    self._tasks.pop(task_id, None)
                    raise
            return {"task_id": task_id, "started": True}

        return self._run(start, use_store=False)

    @Slot(bool, result=str)
    def refreshAllJournalMetrics(self, allow_online: bool = False):
        def refresh(_):
            root = self.owner.root
            count, total = self._refresh_metrics(root, allow_online=bool(allow_online))
            if count:
                self.notify_updated("library")
            return {"updated": count, "total": total, "status": get_metrics_db_status(root)}

        return self._run(refresh, use_store=False)

    @Slot(str, str, result=str)
    def exportCitations(self, item_ids_json: str, fmt: str = "bibtex"):
        def export(store):
            ids = string_list(json.loads(item_ids_json))
            parts = [format_citation(item, fmt=fmt) for key in ids if (item := store.get_item(key))]
            return {"text": "\n\n".join(parts), "count": len(parts)}

        return self._run(export)

    @Slot(str, result=str)
    def copyAttachmentToProject(self, attachment_id: str):
        def copy(store):
            project_id = self._project_id()
            if not project_id:
                raise _LibraryError("请先选择写作项目。")
            project = self.owner.store.get_project(project_id)
            if project.get("mode", "writing") != "writing":
                raise _LibraryError("请选择写作项目。")
            entry = _attachment(store, attachment_id, local_only=True)
            workspace = self.owner.store.project_workspace_dir(project_id)
            if workspace is None:
                workspace = resolve_path(self.owner.root, f"writing/{project_id}/files")
                workspace.mkdir(parents=True, exist_ok=True)
            relative = _copy_reference(workspace, entry)
            return {"relative_path": relative, "project_id": project_id}

        return self._run(copy)
