"""Qt WebChannel access to the shared literature library."""

from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path, PureWindowsPath
from types import FunctionType
from uuid import uuid4

from PySide6.QtCore import Q_ARG, QMetaObject, QObject, QThread, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from shiboken6 import isValid

from fireflyccw.coding.tools import resolve_path
from fireflyccw.memory.core import string_list
from fireflyccw.review.store import ReviewStore
from fireflyccw.thinking import safe_detail

from . import pdf_layout
from .journal_metrics import METRIC_FIELDS, lookup_journal_metrics
from .library_ai import (
    LibraryAiError, answer_library_question, batch_translate_items, batch_translate_pdf_pages,
    extract_paper_context_for_qa, inspect_pdf_attachment, list_available_models, resolve_library_model,
    translate_figure_in_page_image, translate_item_metadata, translate_pdf_layout_blocks, translate_text_selection,
)
from .library_connectors import (
    ConnectorError, detect_all_managers, format_citation, import_reference_file,
    lookup_reference_metadata, push_item_to_zotero_web_api, sync_source_into_store,
)
from .library_store import ITEM_FIELDS, _public_config, open_library_store
from .literature_settings import validate_key
from .pdf_layout import (
    PdfLayoutError, extract_pdf_outline, extract_pdf_page_layout, extract_selection_context,
    get_pdf_page_sizes, resolve_pdf_point_selection,
)

MAX_PDF_BINARY_BYTES = 50 * 1024 * 1024

_ANNOTATION_LABELS = {"yellow": "黄", "green": "绿", "blue": "蓝", "pink": "粉", "purple": "紫"}
_PICKERS = {
    "endnote_local": ("选择 EndNote 文库文件", "EndNote 文库 (*.enl *.eni);;所有文件 (*)"),
    "endnote_xml": ("选择 EndNote XML 文件", "EndNote XML (*.xml);;所有文件 (*)"),
    "import_file": ("导入文献文件", "文献与 PDF (*.bib *.ris *.enw *.xml *.json *.pdf *.enl *.sqlite);;所有文件 (*)"),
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


def _pdf_attachment(store, attachment_id):
    _require_pdf_thread()
    entry = _attachment(store, attachment_id, local_only=True)
    if Path(entry["file_path"]).suffix.lower() != ".pdf" and entry["mime_type"] != "application/pdf":
        raise _LibraryError("请选择本地 PDF 附件。")
    return entry


def _cached_translation(store, attachment_id, layout):
    cached = store.get_pdf_translation(attachment_id, layout["page_number"], source_hash=layout["source_hash"])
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

    def __init__(self, owner, parent=None, *, file_picker=None, folder_picker=None,
                 open_path=None, reveal_path=None):
        super().__init__(parent)
        self.owner = owner
        self._tasks_lock = threading.Lock()
        self._tasks: dict[str, tuple[threading.Thread, threading.Event]] = {}
        self._stopping = False
        self.file_picker = file_picker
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
                if kind in ("translate_pdf_page", "batch_translate_pdf"):
                    task_model = _LayoutTaskModel(model, cancel)
                else:
                    task_model = model if kind == "batch_translate" else _TaskModel(model, cancel)
                with (nullcontext() if kind == "translate_selection" else open_library_store(root)) as store:
                    result = operation(store, task_model, cancel, progress)
                status = "cancelled" if cancel.is_set() or result.get("cancelled") else "done"
                self._post_progress({**base, "status": status, **result})
            except Exception as exc:
                if cancel.is_set():
                    self._post_progress({**base, "status": "cancelled"})
                else:
                    message = _public_error(exc) if isinstance(exc, LibraryAiError) else "文献 AI 操作失败，请稍后重试。"
                    self._post_progress({**base, "status": "error", "error": message})
            finally:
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
        except (_LibraryError, ConnectorError, LibraryAiError, PdfLayoutError) as error:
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
    def libraryState(self, filter_json: str = ""):
        def state(store):
            filters = _payload(filter_json)
            project_id = self._project_id()
            project = self.owner.store.get_project(project_id) if project_id else {}
            return {
                "project_id": project_id, "project_name": project.get("name", project_id),
                **store.export_state(
                    view=filters.get("view", "all"), collection_id=filters.get("collection_id", ""),
                    source_id=filters.get("source_id", ""), query=filters.get("query", ""),
                    limit=int(filters.get("limit", 300)),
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

    @Slot(str, str, result=str)
    def translateItem(self, item_id: str, options_json: str = ""):
        def start(store):
            options = _payload(options_json)
            item = store.get_item(item_id)
            if not item:
                raise _LibraryError("文献不存在。")
            model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), fast_translate=True)

            def translate(db, task_model, cancel, _progress):
                updates = translate_item_metadata(
                    task_model, item, translate_title=bool(options.get("translate_title", True)),
                    translate_abstract=bool(options.get("translate_abstract", True)),
                    generate_summary=bool(options.get("generate_summary", False)),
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
            att = _pdf_attachment(store, attachment_id)
            path = Path(att["file_path"])
            sizes = _read_viewer_pdf(get_pdf_page_sizes, path)
            item = store.get_item(att["item_id"])
            return {
                "attachment": att, "item_id": att["item_id"], "item_title": item["title"] if item else "",
                "item_title_zh": item["title_zh"] if item else "",
                "page_sizes": sizes, "page_count": len(sizes), "filename": path.name, "size_bytes": path.stat().st_size,
                "outline": _read_viewer_pdf(extract_pdf_outline, path),
                "annotation_count": store.count_pdf_annotations(attachment_id),
                "translated_pages": store.list_translated_pages(attachment_id),
            }

        return self._run(info)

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
            return {
                "attachment_id": attachment_id, **view, "width": view["page_width"], "height": view["page_height"],
                "translation": _cached_translation(store, attachment_id, view),
                "translated_pages": store.list_translated_pages(attachment_id),
                "annotations": store.list_pdf_annotations(attachment_id, page_number=number),
            }

        return self._run(page)

    @Slot(str, int, bool, result=str)
    def translatePdfPage(self, attachment_id: str, page_number: int, force: bool = False):
        def start(store):
            att = _pdf_attachment(store, attachment_id)
            number = int(page_number)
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
            model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), fast_translate=True)

            def translate(db, task_model, _cancel, progress):
                result = translate_pdf_layout_blocks(
                    task_model, db, att, layout, force=bool(force), model_label=label, on_usage=self._usage_callback(label),
                    on_partial=lambda blocks: progress({"status": "partial", "blocks": blocks}),
                )
                return {**result, "translated_pages": db.list_translated_pages(attachment_id)}

            return self._start_task("translate_pdf_page", model, label, translate, **context)

        return self._run(start)

    @Slot(str, int, int, bool, result=str)
    def batchTranslatePdfPages(self, attachment_id: str, start_page: int = 1, end_page: int = 0, force: bool = False):
        def start(store):
            att = _pdf_attachment(store, attachment_id)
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
            model, label = resolve_library_model(self.owner, ai_settings=store.get_ai_settings(), fast_translate=True)

            def translate(db, task_model, cancel, progress):
                def report(stats):
                    progress({**stats, "translated_pages": db.list_translated_pages(attachment_id)})

                result = batch_translate_pdf_pages(
                    task_model, db, att, layout_pages, force=bool(force), model_label=label,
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
    def translateSelection(self, payload_json: str):
        def start(store):
            data = _payload(payload_json)
            text = data.get("text", "")
            action = data.get("action", "translate")
            if not isinstance(text, str) or not text.strip():
                raise _LibraryError("请先选择需要处理的文本。")
            if action not in ("translate", "explain", "summary"):
                raise _LibraryError("不支持的选文操作。")
            paper_title = data.get("paper_title", "")
            context_text = (data.get("context_text") or "").strip()
            attachment_id = data.get("attachment_id")
            if "context_text" not in data and attachment_id and (number := int(data.get("page_number") or 0)) >= 1:
                att = _pdf_attachment(store, attachment_id)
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
                    on_usage=self._usage_callback(label), on_delta=on_delta,
                )
                return {"result_text": result, "context_used": bool(context_text)}

            task = self._start_task("translate_selection", model, label, translate, action=action, source_text=text)
            return {"task_id": task["task_id"]}

        return self._run(start)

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
                record = store.add_pdf_annotation(
                    data["attachment_id"], int(data["page_number"]), data["quote_text"],
                    item_id=data.get("item_id", ""), note=data.get("note", ""), color=data.get("color", "yellow"),
                    rects=data.get("rects"), start_idx=int(data.get("start_idx", -1)),
                    end_idx=int(data.get("end_idx", -1)),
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
                if note := record["note"].strip():
                    parts.append("- 批注：" + "\n  ".join(note.splitlines()))
            return {"markdown": "\n\n".join(parts) + "\n", "count": len(records)}

        return self._run(export)

    @Slot(str, result=str)
    def askLibraryPapers(self, payload_json: str):
        def start(store):
            data = _payload(payload_json)
            ids = data.get("item_ids")
            question = data.get("question")
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 8
                    or not all(isinstance(key, str) and key.strip() for key in ids)):
                raise _LibraryError("请选择 1 至 8 篇文献。")
            if not isinstance(question, str) or not question.strip():
                raise _LibraryError("请输入文献问题。")
            question = question.strip()
            ids = list(dict.fromkeys(string_list(ids)))
            model, label = resolve_library_model(
                self.owner, ai_settings=store.get_ai_settings(), force_writing=bool(data.get("use_writing_model", True)),
            )
            # Match answer_library_question's evidence budget, but read Qt PDFs here.
            _require_pdf_thread()
            budget = min(18000, 28000 // len(ids))
            contexts = {}
            for key in ids:
                item = store.get_item(key)
                if not item:
                    raise _LibraryError("所选文献不存在，请刷新文献库后重试。")
                contexts[key] = extract_paper_context_for_qa(item, question, max_chars=budget)

            def prepared(item, question, *, max_chars):
                return contexts[item["id"]].copy()

            answer = _with_prepared_pdf(answer_library_question, extract_paper_context_for_qa=prepared)

            def ask(db, task_model, _cancel, _progress):
                return answer(
                    task_model, db, ids, question, history=data.get("history"),
                    model_label=label, on_usage=self._usage_callback(label),
                )

            return self._start_task("ask_papers", model, label, ask, item_ids=ids)

        return self._run(start)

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
                    sync = _sync_source(store, source_id)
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
                    counts = _sync_source(store, key)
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
            return {"item": item}

        return self._run(save, mutation=True)

    @Slot(str, str, result=str)
    def lookupAndAdd(self, query_or_doi: str, collection_id: str = ""):
        def lookup(store):
            data = lookup_reference_metadata(
                query_or_doi, literature_settings=getattr(self.owner, "literature_settings", None),
            )
            return {"item": store.add_item(
                **data, collection_ids=[collection_id] if collection_id else None, project_id=self._project_id(),
            )}

        return self._run(lookup, mutation=True)

    @Slot(str, str, result=str)
    def importFile(self, file_path: str = "", collection_id: str = ""):
        def load(store):
            chosen = file_path or self._pick("import_file")
            if not chosen:
                return {"cancelled": True, "added": 0, "items": []}
            snapshot = import_reference_file(chosen)
            copy_pdf = Path(chosen).suffix.lower() == ".pdf"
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
                        item["id"], path, copy_file=copy_pdf and attachment.get("link_mode") != "external_url",
                        title=attachment.get("title", ""), mime_type=attachment.get("mime_type", ""),
                        link_mode=attachment.get("link_mode", ""), external_key=attachment.get("external_key", ""),
                    ))
                added.append(item)
            return {"cancelled": False, "added": len(added), "items": added}

        return self._run(load, mutation=True)

    @Slot(str, result=str)
    def markOpened(self, item_id: str):
        return self._run(lambda store: {"item": store.mark_opened(item_id)}, mutation=True)

    @Slot(str, result=str)
    def trashItem(self, item_id: str):
        return self._run(lambda store: {"trashed": store.trash_item(item_id)}, mutation=True)

    @Slot(str, result=str)
    def restoreItem(self, item_id: str):
        return self._run(lambda store: {"restored": store.restore_item(item_id)}, mutation=True)

    @Slot(str, result=str)
    def deleteItem(self, item_id: str):
        return self._run(lambda store: {"deleted": store.delete_item_permanently(item_id)}, mutation=True)

    @Slot(result=str)
    def emptyTrash(self):
        return self._run(lambda store: {"deleted_count": store.empty_trash()}, mutation=True)

    @Slot(str, str, bool, result=str)
    def addAttachment(self, item_id: str, file_path: str = "", copy_file: bool = True):
        def add(store):
            chosen = file_path or self._pick("attachment")
            if not chosen:
                return {"cancelled": True, "attachment": None}
            return {"cancelled": False, "attachment": store.add_attachment(item_id, chosen, copy_file=bool(copy_file))}

        return self._run(add, mutation=True)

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
                    allow_online=bool(allow_online),
                )
                changes = {key: metrics[key] for key in fields if metrics.get(key) and metrics[key] != item[key]}
                if changes:
                    item = store.update_item(item["id"], **changes)
                    count += 1
                if item_id:
                    updated_item = item
            return {"updated": count, "item": updated_item}

        return self._run(refresh, mutation=True)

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
