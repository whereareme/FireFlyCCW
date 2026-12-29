"""Qt bridge for real file-change snapshots made by writing agents."""

import json
import os
import sqlite3
import subprocess
import threading
import time
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QThreadPool, QTimer, Qt, QUrl, Signal, Slot
from shiboken6 import isValid
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog

from .documents import FORMATS
from fireflyccw.conversation.store import PROJECT_MODES
from fireflyccw.writing.exporter import PRESETS, _safe_relative, collect_sources, export_document
from fireflyccw.writing.compliance import audit_academic_compliance
from .store import ReviewStore

SNAPSHOT_NOTICE = "目录可编辑文件超过快照上限，部分大文件/超额文件未纳入本次变更审视，但不影响继续写作。"
MAX_EXPORT_PATHS = 256


def summarize_review(run):
    if not run or not run["change_count"]:
        return None
    return {
        "run_id": run["id"],
        "change_count": run["change_count"],
        "added_lines": run["added_lines"],
        "deleted_lines": run["deleted_lines"],
        "files": [{**{key: change[key] for key in ("path", "kind", "added_lines", "deleted_lines")},
                   "status": change.get("status", "pending")}
                  for change in run["changes"]],
    }


class ReviewBridge(QObject):
    changed = Signal()
    gitDiffReady = Signal(str)
    exportFinished = Signal(str)
    auditFinished = Signal(str)
    _previewReady = Signal(str, object, object)
    _gitDiffLoaded = Signal(str, str)
    _exportReady = Signal(str)

    def __init__(self, owner, parent):
        super().__init__(parent)
        self.owner = owner
        self.selection = {}
        self.notices = {}
        self.active_runs = {}
        self.selected_runs = {}
        self._stores = {}
        self._pending_counts = {}
        self._preview_files = {}
        self._preview_loading = {}
        self._git_diff_cache = {}
        self._git_diff_loading = set()
        self._previewReady.connect(self._preview_ready, Qt.ConnectionType.QueuedConnection)
        self._gitDiffLoaded.connect(self._git_diff_ready, Qt.ConnectionType.QueuedConnection)
        self._exportReady.connect(self._emit_export, Qt.ConnectionType.QueuedConnection)
        self._export_paths = OrderedDict()
        self._export_paths_lock = threading.Lock()
        self._last_project = None
        self._shutting_down = False
        self._generation = 0
        self._polling = False
        self.import_picker = lambda: QFileDialog.getOpenFileNames(
            parent, "导入项目文件" if self.owner.mode == "code" else "导入写作项目文档", "",
            "源码文件 (*)" if self.owner.mode == "code" else "文档 (*.md *.markdown *.txt *.tex *.latex *.docx)"
        )[0]
        # The legacy Python helpers expose this timer; application requests use worker signals.
        self.timer = QTimer(self)
        self.timer.setInterval(1500)

    def _is_project_busy(self, project):
        check = getattr(self.owner, "is_project_busy", None)
        if callable(check):
            return check(project)
        return bool(getattr(self.owner, "busy_id", None))

    def project(self, create=False):
        if self.owner.mode not in PROJECT_MODES:
            raise ValueError("变更审视仅在写作或编程模式中使用。")
        key = self.owner.active_project
        if not key and create:
            self.owner.newConversation()
            key = self.owner.active_project
        if not key:
            raise ValueError("请先创建项目。")
        self.owner.store.get_project(key)
        return key

    def store(self, project):
        project_mode = self.owner.store.get_project(project).get("mode") or "writing"
        workspace = self.owner.store.project_workspace_dir(project)
        store = self._stores.get(project)
        effective = workspace or (self.owner.root / project_mode / project / "files").resolve()
        if store is None or store.files_root != effective or store.mode != project_mode:
            self._preview_files.pop(store, None)
            self._pending_counts.pop(project, None)
            store = self._stores[project] = ReviewStore(
                self.owner.root, project, files_root=workspace, mode=project_mode)
        return store

    def academic_project(self):
        project = self.project()
        if self.store(project).mode != "writing":
            raise ValueError("学术体检与文稿导出仅在写作模式中使用。")
        return project

    def forget_project(self, project):
        self._preview_files.pop(self._stores.get(project), None)
        for cache in (
            self._stores, self.selection, self.notices, self.selected_runs,
            self._pending_counts, self._git_diff_cache,
        ):
            cache.pop(project, None)
        if project == self._last_project or project == getattr(self.owner, "active_project", None):
            self._last_project = None
            with self._export_paths_lock:
                self._export_paths.clear()

    def _record_export_path(self, path):
        with self._export_paths_lock:
            self._export_paths[path] = None
            self._export_paths.move_to_end(path)
            while len(self._export_paths) > MAX_EXPORT_PATHS:
                self._export_paths.popitem(last=False)

    def shutdown(self):
        self._shutting_down = True
        self._generation += 1
        self.timer.stop()
        self._preview_loading.clear()
        self._git_diff_loading.clear()
        self._git_diff_cache.clear()
        self._preview_files.clear()

    def _invalidate_preview(self, store):
        self._preview_files.pop(store, None)
        if store in self._preview_loading:
            self._preview_loading[store] = True

    def _load_preview_files(self, project, store):
        if self._shutting_down:
            return
        if store in self._preview_loading:
            return
        self._preview_loading[store] = False
        generation = self._generation

        def load():
            try:
                result = store.preview_files()
            except (ValueError, OSError):
                result = ([], False)
            try:
                if not self._shutting_down and generation == self._generation and isValid(self):
                    try:
                        self._previewReady.emit(project, store, result)
                    except RuntimeError:
                        pass
            except RuntimeError:
                # The window was destroyed before the directory read completed.
                pass

        QThreadPool.globalInstance().start(load)

    @Slot(str, object, object)
    def _preview_ready(self, project, store, result):
        if self._shutting_down:
            return
        invalidated = self._preview_loading.pop(store, False)
        if self._stores.get(project) is store:
            if not invalidated:
                self._preview_files[store] = result
            if project == self.owner.active_project:
                try:
                    self.changed.emit()
                except RuntimeError:
                    pass

    def _payload(self):
        project = self.project()
        run_id = self.selected_runs.get(project) or self.active_runs.get(project)
        store = self.store(project)
        if store.mode == "writing" and store not in self._preview_files:
            self._load_preview_files(project, store)
        files, truncated = self._preview_files.get(store, ([], False))
        value = {"run": store.run_payload(run_id) if run_id else store.latest_run(),
                 "runs": store.runs(), "files": files, "files_truncated": truncated}
        value.update(project=project, busy=self._is_project_busy(project), notice=self.notices.get(project, ""),
                     active_run=self.active_runs.get(project),
                     selected_path=self.selection.get(project, ""))
        return value

    @Slot(result=str)
    def snapshot(self):
        try:
            return json.dumps(self._payload(), ensure_ascii=False)
        except (ValueError, OSError, sqlite3.Error) as error:
            return json.dumps({"error": str(error)}, ensure_ascii=False)

    @Slot(result=str)
    def gitDiffSnapshot(self):
        try:
            project = self.project()
            return json.dumps(self.store(project).git_working_tree_diff(), ensure_ascii=False)
        except (ValueError, OSError) as error:
            return json.dumps({
                "ok": False,
                "is_git": False,
                "branch": "",
                "files": [],
                "notice": str(error),
            }, ensure_ascii=False)

    @Slot(bool)
    def requestGitDiff(self, force=False):
        if self._shutting_down:
            return
        try:
            project = self.project()
            now = time.monotonic()
            cached = self._git_diff_cache.get(project)
            if not force and cached and now - cached[0] < 0.8:
                try:
                    self.gitDiffReady.emit(cached[1])
                except RuntimeError:
                    pass
                return
            if force:
                self._git_diff_cache.pop(project, None)
            if project in self._git_diff_loading:
                return
            store = self.store(project)
            self._git_diff_loading.add(project)
            generation = self._generation
        except (ValueError, OSError):
            return

        def load():
            try:
                payload = json.dumps(store.git_working_tree_diff(), ensure_ascii=False)
            except (ValueError, OSError) as error:
                payload = json.dumps({
                    "ok": False, "is_git": False, "branch": "", "files": [], "notice": str(error),
                }, ensure_ascii=False)
            try:
                if not self._shutting_down and generation == self._generation and isValid(self):
                    try:
                        self._gitDiffLoaded.emit(project, payload)
                    except RuntimeError:
                        pass
            except RuntimeError:
                pass

        QThreadPool.globalInstance().start(load)

    @Slot(str, str)
    def _git_diff_ready(self, project, payload):
        if self._shutting_down:
            return
        self._git_diff_loading.discard(project)
        self._git_diff_cache[project] = (time.monotonic(), payload)
        if project == self.owner.active_project:
            try:
                self.gitDiffReady.emit(payload)
            except RuntimeError:
                pass

    @Slot()
    def open(self):
        project = self.project(create=True)
        try:
            store = self.store(project)
            if self.owner.mode == "writing":
                self._invalidate_preview(store)
            # Opening review must not import unsent drafts into a running request.
            if not self._is_project_busy(project) and self.owner.mode == "writing":
                key = self.owner.active["writing"]
                attachments = [a for a in self.owner.store.attachments(key) if a["message_id"] is not None] if key else []
                imported = self.prepare_attachments(project, attachments)
                if imported:
                    self.notices[project] = f"项目中有 {len(imported)} 份已发送的文档副本。"
                    self._invalidate_preview(store)
        except (ValueError, OSError) as error:
            self.notices[project] = str(error)
        if self.owner.mode in PROJECT_MODES:
            self.changed.emit()

    def prepare_attachments(self, project, attachments):
        store = self.store(project)
        if store.mode != "writing":
            return []
        documents = []
        for item in attachments:
            suffix = Path(item["name"]).suffix.lower()
            if suffix == ".pdf" or suffix not in FORMATS:
                continue
            folder = (self.owner.store.attachments_root / item["conversation_id"]).resolve()
            source = (folder / item["stored_name"]).resolve()
            if source.parent != folder:
                raise ValueError("附件路径无效。")
            relative = store.import_file(source, item["name"], source_id=item["id"])
            documents.append({"name": item["name"], "path": "/" + relative})
        return documents

    @Slot()
    def openFolder(self):
        try:
            project = self.project()
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store(project).files_root))):
                raise ValueError("系统未能打开项目文件夹。")
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
            self.changed.emit()

    @Slot()
    def importFiles(self):
        if self._is_project_busy(self.owner.active_project):
            return
        try:
            project = self.project(create=True)
            files = self.import_picker()
            imported = 0
            errors = []
            store = self.store(project)
            for path in files:
                try:
                    store.import_file(path)
                    imported += 1
                except (ValueError, OSError) as error:
                    errors.append(f"{Path(path).name}：{error}")
            self._invalidate_preview(store)
            self.notices[project] = f"已载入 {imported} 份文档。" + ("\n" + "\n".join(errors) if errors else "")
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
        self.changed.emit()

    @Slot(str)
    def selectRun(self, run_id):
        try:
            project = self.project()
            if run_id:
                if self.store(project).run_payload(run_id) is None:
                    raise ValueError("变更审视记录不存在。")
                self.selected_runs[project] = run_id
            else:
                self.selected_runs.pop(project, None)
            self._pending_counts.pop(project, None)
            self.changed.emit()
            self.owner.publish()
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
            self.changed.emit()

    @Slot(str, str, result=str)
    def openFile(self, run_id, path):
        try:
            project = self.project()
            store = self.store(project)
            if run_id:
                if store.run_payload(run_id) is None:
                    raise ValueError("变更审视记录不存在。")
                self.selected_runs[project] = run_id
            if path:
                self.selection[project] = path
            self._pending_counts.pop(project, None)
            if hasattr(self, "_pending_cache"):
                self._pending_cache.pop(project, None)
            self.open()
            self.owner.publish()
            return json.dumps(self._payload(), ensure_ascii=False)
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
            self.changed.emit()
            return json.dumps({"error": str(error)}, ensure_ascii=False)

    def _selected_run(self, project, store=None):
        return (self.selected_runs.get(project) or self.active_runs.get(project)
                or (store or self.store(project)).latest_run_id())

    def _review_edited(self, project, *, files=False):
        self._pending_counts.pop(project, None)
        if files and project in self._stores:
            self._invalidate_preview(self._stores[project])
        self.changed.emit()
        self.owner.publish()

    @Slot(str)
    def acceptFile(self, path):
        if self._is_project_busy(self.owner.active_project):
            return
        self._set_file(path, "accepted")

    @Slot(str)
    def rejectFile(self, path):
        if self._is_project_busy(self.owner.active_project):
            return
        try:
            project = self.project()
            run_id = self._selected_run(project)
            if not run_id:
                raise ValueError("没有可审视的变更。")
            self.store(project).reject_file(run_id, path)
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
        self._review_edited(self.owner.active_project, files=True)

    def _set_file(self, path, status):
        if self._is_project_busy(self.owner.active_project):
            return
        try:
            project = self.project()
            run_id = self._selected_run(project)
            if not run_id:
                raise ValueError("没有可审视的变更。")
            self.store(project).set_file_status(run_id, path, status)
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
        self._review_edited(self.owner.active_project)

    @Slot(str, int)
    def acceptHunk(self, path, index):
        if self._is_project_busy(self.owner.active_project):
            return
        self._set_hunk(path, index, "accepted")

    @Slot(str, int)
    def rejectHunk(self, path, index):
        if self._is_project_busy(self.owner.active_project):
            return
        try:
            project = self.project()
            run_id = self._selected_run(project)
            if not run_id:
                raise ValueError("没有可审视的变更。")
            self.store(project).reject_hunk(run_id, path, index)
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
        self._review_edited(self.owner.active_project, files=True)

    def _set_hunk(self, path, index, status):
        if self._is_project_busy(self.owner.active_project):
            return
        try:
            project = self.project()
            run_id = self._selected_run(project)
            if not run_id:
                raise ValueError("没有可审视的变更。")
            store = self.store(project)
            row = store._change_row(run_id, path)
            value = json.loads(row["diff_json"] or "{}")
            if not isinstance(index, int) or index < 0 or index >= len(value.get("hunks", [])):
                raise ValueError("无效的变更块。")
            value["hunks"][index]["status"] = status
            if all(hunk.get("status") != "pending" for hunk in value["hunks"]):
                value["status"] = status
            with store.connect() as db:
                db.execute("UPDATE review_files SET diff_json=? WHERE run_id=? AND path=?",
                           (json.dumps(value, ensure_ascii=False), run_id, path))
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
        self._review_edited(self.owner.active_project)

    @Slot()
    def acceptAll(self):
        if self._is_project_busy(self.owner.active_project):
            return
        self._set_all("accepted")

    @Slot()
    def rejectAll(self):
        if self._is_project_busy(self.owner.active_project):
            return
        try:
            project = self.project()
            run_id = self._selected_run(project)
            if not run_id:
                raise ValueError("没有可审视的变更。")
            store = self.store(project)
            store.reject_all_files(run_id)
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
        self._review_edited(self.owner.active_project, files=True)

    def _set_all(self, status):
        if self._is_project_busy(self.owner.active_project):
            return
        try:
            project = self.project()
            run_id = self._selected_run(project)
            if not run_id:
                raise ValueError("没有可审视的变更。")
            store = self.store(project)
            store.set_all_status(run_id, status)
        except (ValueError, OSError) as error:
            self.notices[self.owner.active_project] = str(error)
        self._review_edited(self.owner.active_project)

    @Slot(str, result=str)
    def readFilePreview(self, path):
        try:
            project = self.project()
            store = self.store(project)
            result = store.read_file_preview(path)
            result["editable"] = store.can_edit(Path(path).suffix.lower(), (store.files_root / path).stat().st_size)
            return json.dumps(result, ensure_ascii=False)
        except (ValueError, OSError) as error:
            return json.dumps({"error": str(error)}, ensure_ascii=False)

    @Slot(str, str, result=str)
    def readEditor(self, project, path):
        try:
            if project != self.project():
                raise ValueError("当前项目已切换，请重新打开文件。")
            result = self.store(project).read_editor(path)
            return json.dumps({"ok": True, **result}, ensure_ascii=False)
        except (ValueError, OSError, sqlite3.Error) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)

    @Slot(str, str, str, str, result=str)
    def compareEditor(self, project, path, revision, draft):
        try:
            if project != self.project():
                raise ValueError("当前项目已切换，请重新打开文件。")
            result = self.store(project).compare_editor(path, revision, draft)
            return json.dumps({"ok": True, **result}, ensure_ascii=False)
        except (ValueError, OSError, sqlite3.Error) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)

    @Slot(str, str, str, str, result=str)
    def saveEditor(self, project, path, version, content):
        try:
            if project != self.project():
                raise ValueError("当前项目已切换，请重新打开文件。")
            if self._is_project_busy(project):
                raise ValueError("项目任务正在执行，请在完成后保存。")
            store = self.store(project)
            result = store.save_editor(path, version, content)
            self._invalidate_preview(store)
            self._git_diff_cache.pop(project, None)
            self.changed.emit()
            return json.dumps({"ok": True, **result}, ensure_ascii=False)
        except (ValueError, OSError, sqlite3.Error) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)

    def _tree_response(self, relative=None):
        try:
            project = self.project()
            workspace = self.owner.store.project_workspace_dir(project)
            store = self.store(project)
            run_id = self._selected_run(project, store)
            if relative is None:
                entries = store.list_tree()
                truncated = store.tree_truncated
            else:
                parent = store.normalize_directory(relative)
                entries, truncated = store.list_dir(parent)
            response = {
                "ok": True,
                "project": project,
                "root_path": str(store.files_root),
                "root_name": store.files_root.name,
                "is_custom": workspace is not None,
                "entries": entries,
                "truncated": truncated,
                "change_map": store.change_map(run_id) if run_id else {},
            }
            if relative is not None:
                response["parent"] = parent
        except (ValueError, OSError, sqlite3.Error) as error:
            response = {"ok": False, "error": str(error), "entries": []}
            if relative is not None:
                response["parent"] = relative
        return json.dumps(response, ensure_ascii=False)

    @Slot(str, result=str)
    def listDirectory(self, relative=""):
        return self._tree_response(relative)

    @Slot(result=str)
    def workspaceTree(self):
        return self._tree_response()

    @Slot(str, result=str)
    def createFolder(self, relative_path):
        if self._is_project_busy(self.owner.active_project):
            return json.dumps({"ok": False, "error": "当前请求正在进行中，完成后再试。"}, ensure_ascii=False)
        try:
            project = self.project(create=True)
            store = self.store(project)
            created = store.create_folder(relative_path)
            self._invalidate_preview(store)
            self.changed.emit()
            return json.dumps({"ok": True, "path": created, "project": project}, ensure_ascii=False)
        except (ValueError, OSError) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)

    @Slot(str, result=str)
    def createFile(self, relative_path):
        if self._is_project_busy(self.owner.active_project):
            return json.dumps({"ok": False, "error": "当前请求正在进行中，完成后再试。"}, ensure_ascii=False)
        try:
            project = self.project(create=True)
            store = self.store(project)
            created = store.create_file(relative_path)
            self._invalidate_preview(store)
            self.changed.emit()
            return json.dumps({"ok": True, "path": created, "project": project}, ensure_ascii=False)
        except (ValueError, OSError) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)

    @Slot(str, str, bool)
    def request_started(self, project, run_id, truncated):
        self.active_runs[project] = run_id
        self.selected_runs[project] = run_id
        self._pending_counts[project] = 0
        label = "编程" if self.store(project).mode == "code" else "写作"
        self.notices[project] = f"正在记录{label} Agent 的文件修改…" + ("\n" + SNAPSHOT_NOTICE if truncated else "")
        self.changed.emit()
        if self.owner.active_project == project:
            self.owner.publish()

    @Slot(str, str, bool)
    def request_progressed(self, project, run_id, truncated):
        if self.active_runs.get(project) != run_id:
            return
        if truncated and SNAPSHOT_NOTICE not in self.notices.get(project, ""):
            self.notices[project] += "\n" + SNAPSHOT_NOTICE
        self._pending_counts.pop(project, None)
        self._invalidate_preview(self._stores[project])
        self.changed.emit()
        if self.owner.active_project == project:
            self.owner.publish()

    def request_finished(self, project, run_id, summary, truncated, error):
        if self.active_runs.get(project) != run_id:
            return
        self.active_runs.pop(project)
        if not error:
            self.selected_runs[project] = run_id
        self._pending_counts.pop(project, None)
        self._invalidate_preview(self._stores[project])
        count = summary["change_count"] if summary else 0
        label = "编程" if self.store(project).mode == "code" else "写作"
        self.notices[project] = error or f"本次{label}请求已完成，记录 {count} 个文件的实际变更。"
        if truncated:
            self.notices[project] += "\n" + SNAPSHOT_NOTICE
        self.changed.emit()

    def pending_count(self, project) -> int:
        if project not in self._pending_counts:
            try:
                store = self.store(project)
                run_id = self._selected_run(project, store)
                self._pending_counts[project] = store.pending_count(run_id) if run_id else 0
            except (ValueError, OSError, sqlite3.Error):
                return 0
        return self._pending_counts[project]

    def begin_request(self, project):
        store = self.store(project)
        self.request_started(project, store.begin_run("编程请求" if store.mode == "code" else "写作请求"),
                             store.snapshot_truncated)
        self.timer.start()

    def finish_request(self, project):
        run_id = self.active_runs.get(project)
        if not run_id:
            return None
        store = self.store(project)
        summary, review_error = None, ""
        try:
            summary = summarize_review(store.finish_run(run_id))
        except (ValueError, OSError, sqlite3.Error) as error:
            review_error = str(error)
        self.request_finished(project, run_id, summary, store.snapshot_truncated, review_error)
        if not self.active_runs:
            self.timer.stop()
        return summary

    # Explicit synchronous compatibility hook, deliberately not wired to the Qt timer.
    def _poll(self):
        if self._polling or not self.active_runs:
            return
        self._polling = True
        try:
            for project, run_id in list(self.active_runs.items()):
                previous_notice = self.notices.get(project, "")
                changed = False
                try:
                    store = self.store(project)
                    store.scan_run(run_id)
                    changed = store.last_scan_changed
                    if store.snapshot_truncated and SNAPSHOT_NOTICE not in previous_notice:
                        self.notices[project] = previous_notice + "\n" + SNAPSHOT_NOTICE
                except (ValueError, OSError) as error:
                    self.notices[project] = str(error)
                if changed or self.notices.get(project, "") != previous_notice:
                    self._pending_counts.pop(project, None)
                    self.changed.emit()
        finally:
            self._polling = False

    def context_changed(self):
        project = getattr(self.owner, "active_project", None)
        if project != self._last_project:
            self._last_project = project
            with self._export_paths_lock:
                self._export_paths.clear()
        if not self._shutting_down:
            try:
                self.changed.emit()
            except RuntimeError:
                pass

    @Slot(str)
    def runAcademicAudit(self, target_path="/"):
        if self._shutting_down:
            return
        try:
            project = self.academic_project()
            root = self.store(project).files_root
        except (ValueError, OSError) as error:
            try:
                self.auditFinished.emit(json.dumps({"ok": False, "error": str(error), "issues": [], "summary": {}}, ensure_ascii=False))
            except RuntimeError:
                pass
            return
        generation = self._generation
        def run():
            try:
                result = audit_academic_compliance(root, target_path)
            except (ValueError, OSError) as error:
                result = {"ok": False, "error": str(error), "target_path": target_path, "issues": [], "summary": {}}
            try:
                if not self._shutting_down and generation == self._generation and isValid(self):
                    try:
                        self.auditFinished.emit(json.dumps(result, ensure_ascii=False))
                    except RuntimeError:
                        pass
            except RuntimeError:
                pass
        QThreadPool.globalInstance().start(run)

    @Slot(result=str)
    def exportCapabilities(self):
        import shutil
        if self.owner.mode != "writing":
            return json.dumps({"ok": False, "error": "文稿导出仅在写作模式中使用。"}, ensure_ascii=False)
        return json.dumps({
            "pandoc_available": shutil.which("pandoc") is not None,
            "presets": list(PRESETS),
            "default_dir": "exports",
        }, ensure_ascii=False)

    @Slot(str, result=str)
    def previewExportTargets(self, source_path="/"):
        try:
            project = self.academic_project()
            store = self.store(project)
            root = store.files_root
            sources = collect_sources(root, source_path)
            return json.dumps({
                "ok": True,
                "source_path": source_path,
                "source_count": len(sources),
                "sources": ["/" + path.relative_to(root).as_posix() for path in sources],
            }, ensure_ascii=False)
        except (ValueError, OSError) as error:
            return json.dumps({"ok": False, "error": str(error), "sources": []}, ensure_ascii=False)

    def _emit_export(self, raw):
        if self._shutting_down:
            return
        try:
            self.exportFinished.emit(raw)
        except RuntimeError:
            pass

    @Slot(str)
    def startExport(self, payload_json):
        try:
            payload = json.loads(payload_json)
            if not isinstance(payload, dict):
                raise ValueError("payload 必须为 JSON 对象。")
            project = self.academic_project()
            root = self.store(project).files_root
            output_path = payload.get("output_path") or None
            if output_path and not Path(output_path).is_absolute():
                output_path = _safe_relative(root, output_path)
            elif output_path:
                output_path = Path(output_path).expanduser().resolve()
            if output_path is not None and output_path.suffix.lower() not in {".docx", ".pdf"}:
                raise ValueError("导出目标必须是 .docx 或 .pdf。")
        except (ValueError, OSError, json.JSONDecodeError) as error:
            try:
                self._exportReady.emit(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
            except RuntimeError:
                pass
            return
        generation = self._generation

        def run():
            try:
                result = export_document(
                    root, payload.get("source_path", "/"),
                    output_format=payload.get("output_format", "docx"),
                    preset=payload.get("preset", "academic"),
                    engine=payload.get("engine", "auto"),
                    title=payload.get("title") or None,
                    author=payload.get("author") or None,
                    page_break_between_chapters=payload.get("page_break_between_chapters"),
                    output_path=output_path,
                    figures_dir=self.owner.root / "figures",
                )
                result["path"] = result.get("output_path")
                self._record_export_path(Path(result["host_path"]).resolve())
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                result = {"ok": False, "error": str(error)}
            except Exception:
                result = {"ok": False, "error": "导出失败，请检查文稿、输出路径或本机导出引擎。"}
            if not self._shutting_down and generation == self._generation and isValid(self):
                try:
                    self._exportReady.emit(json.dumps(result, ensure_ascii=False))
                except RuntimeError:
                    pass

        QThreadPool.globalInstance().start(run)

    @Slot(str, str, result=str)
    def pickExportDestination(self, default_name, fmt):
        if self.owner.mode != "writing":
            return ""
        suffix = ".pdf" if fmt == "pdf" else ".docx"
        name = default_name if str(default_name).lower().endswith(suffix) else f"{default_name}{suffix}"
        path, _ = QFileDialog.getSaveFileName(self.parent(), "保存导出文稿", name,
                                               f"{'PDF' if fmt == 'pdf' else 'Word'} (*{suffix})")
        return path

    def _export_path(self, host_path):
        path = Path(host_path).expanduser().resolve()
        project = self.project()
        root = self.store(project).files_root.resolve()
        with self._export_paths_lock:
            known = path in self._export_paths
        if not known and not path.is_relative_to(root):
            raise ValueError("只能打开当前项目或本次会话导出的文件。")
        if not path.exists():
            raise ValueError("导出文件不存在。")
        return path

    @Slot(str, result=str)
    def openExportFile(self, host_path):
        try:
            path = self._export_path(host_path)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise ValueError("系统未能打开导出文件。")
            return json.dumps({"ok": True}, ensure_ascii=False)
        except (ValueError, OSError) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)

    @Slot(str, result=str)
    def revealExportFile(self, host_path):
        try:
            path = self._export_path(host_path)
            if os.name == "nt":
                QProcess.startDetached("explorer.exe", ["/select,", str(path)])
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
                raise ValueError("系统未能打开导出目录。")
            return json.dumps({"ok": True}, ensure_ascii=False)
        except (ValueError, OSError) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)
