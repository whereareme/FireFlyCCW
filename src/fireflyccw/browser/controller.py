"""GUI-thread browser ownership and synchronous, cancellable agent operations."""

from __future__ import annotations

from collections import deque
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
import base64
import json
from math import ceil, floor
from pathlib import Path
import random
import shutil
import threading
import time
from uuid import uuid4

from PySide6.QtCore import (
    QBuffer, QByteArray, QEvent, QEventLoop, QIODevice, QObject, QRect, Qt, QThread, QTimer, QUrl, Signal, Slot,
)
from PySide6.QtGui import QFocusEvent, QInputMethodEvent, QKeyEvent
from PySide6.QtWidgets import QApplication, QFileDialog
from shiboken6 import isValid

from . import video_audio
from .dom_scripts import (
    build_click_ref_js, build_scroll_js, build_snapshot_js, build_type_ref_js, build_video_comment_js,
    build_hover_ref_js, build_video_like_js,
)
from .security import BrowserSecurityError, validate_browser_url
from .video import MediaView, VideoRuntime
from .video_publish import UPLOAD_URL, VIDEO_SUFFIXES, creator_script
from .video_search import build_open_result_js, build_search_js
from .video_share import ShareHistory, group_script, plain_review, share_script
from .video_watch import FOCUS_DETAIL_JS, merge_ranges, observe, playback_script
from .window import BrowserTabRecord, FireflyBrowserWindow, media_url


class BrowserActionError(RuntimeError):
    """An interrupted or unsuccessful browser operation."""


class _ActionRejected(BrowserActionError):
    """The page explicitly reported that an action was not performed."""


class _BrowserTimeout(BrowserActionError):
    def __init__(self):
        super().__init__("浏览器操作超时。")


class BrowserController(QObject):
    stateChanged = Signal(str)
    _invokeRequested = Signal(object)
    translationFinished = Signal(object)

    def __init__(self, *, root: Path, preferences=None, parent=None, douyin_profile=None):
        super().__init__(parent)
        self._media_idle = QTimer(self, singleShot=True, interval=60_000, timerType=Qt.TimerType.PreciseTimer)
        self._media_idle.timeout.connect(self._release_idle_media)
        self._douyin_profile = douyin_profile
        self._root = Path(root)
        self.video_runtime = VideoRuntime(self._root, self)
        app = QApplication.instance()
        if app is not None and self.thread() != app.thread():
            self.moveToThread(app.thread())
        self._preferences = preferences
        self._window: FireflyBrowserWindow | None = None
        self._ai_download_folder = ""
        self._browser_turns = set()
        self._ai_busy = False
        self._current_action = ""
        self._awaiting_takeover = False
        self._user_takeover = False
        self._takeover_reason = ""
        self._return_to_background = False
        self._active_ai_tab_id = ""
        self._comment_attempts = {}
        self._shares = ShareHistory(self._root)
        self._group_attempts = {}
        self._video_drafts = {}
        self._last_viewed = None
        self._recent_videos = deque(maxlen=32)
        self._idle_videos = deque(maxlen=32)
        self._viewed_ranges = {}
        self._ai_cancelled = False
        self._shutting_down = False
        self._lock = threading.RLock()
        self._ai_op_lock = threading.Lock()
        self._translation_jobs: set[threading.Thread] = set()
        self.translationFinished.connect(self._deliver_translation)
        self._ai_on_main = False
        self._takeover_resume_event = threading.Event()
        self._takeover_resume_event.set()
        self._invokeRequested.connect(self._invoke, Qt.ConnectionType.QueuedConnection)
        for name in ("themeChanged", "paletteChanged"):
            signal = getattr(preferences, name, None)
            if signal is not None:
                signal.connect(self._apply_theme)

    def _prefs(self) -> dict:
        if isinstance(self._preferences, dict):
            return dict(self._preferences)
        current = getattr(self._preferences, "current", None)
        return current() if callable(current) else {}

    def _deliver_translation(self, payload):
        callback, result = payload
        try:
            callback(result)
        except Exception:
            pass

    def translate_text(self, text: str | list[str], callback, *, context: str = "", title: str = "", action: str = "translate") -> bool:
        """Translate browser text using the same writing model configured by the app."""
        if not isinstance(text, list):
            text = str(text or "").strip()
        if not text:
            return False
        owner = self.parent()
        bridge = getattr(owner, "bridge", None)
        profiles = getattr(owner, "settings", None)
        profiles = getattr(profiles, "profiles", None)
        factory = getattr(bridge, "model_factory", None)
        if owner is None or profiles is None or not callable(factory):
            callback({"ok": False, "error": "翻译模型未就绪。"})
            return False
        def work():
            try:
                from types import SimpleNamespace
                from fireflyccw.writing.library_ai import (
                    resolve_library_model, translate_text_selection, translate_web_paragraphs,
                )
                model_owner = SimpleNamespace(api_profiles=profiles, model_factory=factory)
                model, label = resolve_library_model(model_owner, fast_translate=True, max_tokens=2048)
                if isinstance(text, list):
                    blocks = translate_web_paragraphs(model, text, title)
                    payload = {"ok": True, "blocks": blocks, "model": label}
                else:
                    result = translate_text_selection(model, text, action=action, context_text=context,
                                                      paper_title=title)
                    payload = {"ok": True, "text": result, "model": label}
            except Exception as error:
                payload = {"ok": False, "error": str(error) or "翻译失败。"}
            with self._lock:
                self._translation_jobs.discard(threading.current_thread())
            if isValid(self) and not self._shutting_down:
                self.translationFinished.emit((callback, payload))
        thread = threading.Thread(target=work, name="firefly-browser-translation", daemon=True)
        with self._lock:
            self._translation_jobs.add(thread)
        thread.start()
        return True

    @Slot()
    def _apply_theme(self):
        prefs = self._prefs()
        if self._window is not None:
            self._window.apply_theme(prefs)

    def set_ai_download_folder(self, folder: str) -> None:
        self._ai_download_folder = folder
        if self._window:
            self._window.media_engine.set_download_folder(folder)

    def ensure_window(self) -> FireflyBrowserWindow:
        if not QThread.isMainThread() or not isinstance(QApplication.instance(), QApplication):
            raise BrowserActionError("浏览器窗口需要在 Qt 图形主线程中创建。")
        if self._shutting_down:
            raise BrowserActionError("浏览器已关闭。")
        if self._window is None:
            window = FireflyBrowserWindow(data_root=self._root, prefs=self._prefs(), parent=None,
                                          douyin_profile=self._douyin_profile, video_runtime=self.video_runtime)
            window._browser_controller = self
            window.media_engine.set_download_folder(self._ai_download_folder)
            window.takeoverRequested.connect(self.request_takeover_from_user)
            window.resumeAiRequested.connect(self.resume_from_user)
            window.cancelAiRequested.connect(self.cancel_ai_from_user)
            window.stateChanged.connect(self._emit_state)
            destroyed = getattr(window, "destroyed", None)
            if destroyed is not None:
                destroyed.connect(lambda *_args, closed=window: self._window_destroyed(closed))
            self._window = window
            self._refresh_banner()
        return self._window

    def _window_destroyed(self, window):
        if self._window is window:
            self._window = None

    def show_window(self) -> None:
        window = self.ensure_window()
        if self._active_ai_tab_id and (self._awaiting_takeover or not window.is_user_visible()):
            window.activate_tab(self._active_ai_tab_id)
        window.reveal()

    def open_url(self, url: str | QUrl, *, new_tab: bool = True, allow_localhost: bool = True) -> bool:
        try:
            safe_url = validate_browser_url(
                url.toString() if isinstance(url, QUrl) else url, allow_localhost=allow_localhost
            )
        except ValueError:
            return False
        self.ensure_window().open_user_url(safe_url, new_tab=new_tab)
        return True

    def assistant_context(self, *, cancel_event=None) -> dict:
        """Read the shared AI tab on Qt without opening a window or waking a task tab."""
        def read():
            state = self.snapshot_state()
            window = self._window
            tab = window and window.get_tab(self._active_ai_tab_id)
            if tab and not tab.is_task:
                state.update(activeTabId=tab.tab_id, activeTitle=tab.title, activeUrl=tab.url)
            elif window and window.active_tab() and window.active_tab().is_task:
                state.update(activeTabId="", activeTitle="", activeUrl="")
            state["activeUrl"] = QUrl(state["activeUrl"]).host()
            state["activeTitle"] = state["activeTitle"][:140]
            return state
        return self._call_main(read, timeout=5, cancel_event=cancel_event)

    def snapshot_state(self) -> dict:
        window = self._window
        active = window.active_tab() if window is not None else None
        visible = bool(window and (window.is_user_visible() if hasattr(window, "is_user_visible") else window.isVisible()))
        with self._lock:
            return {
                "initialized": window is not None,
                "visible": visible,
                "aiBusy": self._ai_busy,
                "awaitingTakeover": self._awaiting_takeover,
                "userTakeover": self._user_takeover,
                "takeoverReason": self._takeover_reason,
                "currentAction": self._current_action,
                "tabCount": len(window.list_tabs()) if window else 0,
                "activeTabId": active.tab_id if active else "",
                "activeUrl": active.url if active else "",
                "activeTitle": active.title if active else "",
            }

    @Slot()
    def _emit_state(self):
        self._update_media_idle()
        self.stateChanged.emit(json.dumps(self.snapshot_state(), ensure_ascii=False))

    def use_browser_turn(self, turn):
        # A model may spend minutes thinking between two tools on the same page.
        with self._lock:
            if turn in self._browser_turns:
                return
            self._browser_turns.add(turn)
        self._post_main(self._media_idle.stop)

    def finish_browser_turn(self, turn):
        with self._lock:
            if turn not in self._browser_turns:
                return
            self._browser_turns.remove(turn)
        self._post_main(self._update_media_idle)

    def _set_media_draft(self, tid, pending):
        def update():
            tab = self._window and self._window.get_tab(tid)
            if tab:
                tab.has_media_draft = pending
        self._post_main(update)

    def _idle_media_tabs(self):
        window = self._window
        if not window or window.is_user_visible():
            return []
        with self._lock:
            if (self._shutting_down or self._browser_turns or self._ai_busy
                    or self._user_takeover or self._awaiting_takeover):
                return []
        return [t.tab_id for t in window.list_tabs()
                if t.media and t.owner == "ai" and not t.is_task and not t.has_media_draft]

    def _update_media_idle(self):
        if not self._idle_media_tabs():
            self._media_idle.stop()
        elif not self._media_idle.isActive():
            # Autoplay can keep changing the title or URL without any user activity.
            self._media_idle.start()

    def _release_idle_media(self):
        for tid in self._idle_media_tabs():
            tab = self._window.get_tab(tid)
            if tab and QUrl(tab.url).host() == "www.douyin.com":
                self._idle_videos.extend((video, tab.media_storage)
                                         for source, video in self._recent_videos if source == tid)
            if self._active_ai_tab_id == tid:
                self._active_ai_tab_id = ""
            self._window.close_tab(tid)

    def _refresh_banner(self):
        window = self._window
        if window is not None:
            with self._lock:
                if self._user_takeover:
                    mode, text = "takeover", "你已接管浏览器，操作完成后点击「交回 AI 继续」"
                elif self._awaiting_takeover:
                    mode = "takeover"
                    text = f"需要你接管：{self._takeover_reason}（完成后请点击「交回 AI 继续」）"
                elif self._ai_busy and not self._ai_cancelled:
                    mode, text = "ai_working", f"AI 正在{self._current_action}"
                else:
                    mode, text = "idle", ""
            window.set_banner_state(mode, text)
            visible = window.is_user_visible() if hasattr(window, "is_user_visible") else window.isVisible()
            if mode == "idle" and not visible:
                has_profile_tabs = any(getattr(t, "profile_key", "") for t in window.list_tabs())
                if not has_profile_tabs:
                    if hasattr(window, "exit_silent_mode"):
                        window.exit_silent_mode()
                    window.schedule_idle_freeze()
        self._emit_state()

    def request_takeover_from_user(self) -> None:
        window = self.ensure_window()
        with self._lock:
            self._user_takeover = True
            self._takeover_resume_event.clear()
        if self._active_ai_tab_id:
            window.activate_tab(self._active_ai_tab_id)
        window.reveal()
        self._refresh_banner()

    def _end_takeover(self):
        self._user_takeover = self._awaiting_takeover = False
        self._takeover_reason = ""
        self._return_to_background = False
        self._takeover_resume_event.set()

    def resume_from_user(self) -> None:
        if self._return_to_background and self._window:
            self._window.hide()
        with self._lock:
            self._end_takeover()
        self._refresh_banner()

    def cancel_ai_from_user(self) -> None:
        with self._lock:
            self._ai_cancelled = True
            self._end_takeover()
        self._refresh_banner()

    def clear_data(self) -> None:
        self._recent_videos.clear()
        self._idle_videos.clear()
        self._viewed_ranges.clear()
        self._last_viewed = None
        self._shares.path.unlink(missing_ok=True)
        if self._window is not None:
            self._window.clear_browsing_data()
        else:
            profile = self._root.resolve() / "browser-profile"
            for name in ("cache", "storage"):
                directory = profile / name
                if directory.is_dir() and directory.resolve() == directory:
                    shutil.rmtree(directory)

    def shutdown(self) -> None:
        self._media_idle.stop()
        with self._lock:
            if self._shutting_down:
                return
            self._shutting_down = self._ai_cancelled = True
            self._end_takeover()
            self._ai_busy = False
            self._current_action = self._active_ai_tab_id = ""
        for name in ("themeChanged", "paletteChanged"):
            signal = getattr(self._preferences, name, None)
            if signal is not None:
                with suppress(RuntimeError, TypeError):
                    signal.disconnect(self._apply_theme)
        window, self._window = self._window, None
        try:
            from fireflyccw.browser.video_audio import unload_asr_engine
            unload_asr_engine()
        except Exception:
            pass
        if window is not None:
            window.shutdown()
            window.deleteLater()
        self._emit_state()

    @Slot(object)
    def _invoke(self, fn):
        fn()

    def _post_main(self, fn):
        if QThread.isMainThread():
            fn()
        else:
            self._invokeRequested.emit(fn)

    def _check_cancelled(self, cancel_event, *, ai=True):
        with self._lock:
            if self._shutting_down:
                raise BrowserActionError("浏览器已关闭。")
            if ai and self._ai_cancelled:
                raise BrowserActionError("用户已中止 AI 浏览器操作。")
        if cancel_event is not None and cancel_event.is_set():
            raise BrowserActionError("浏览器操作已取消。")

    @staticmethod
    def _qt_pause(delay):
        # Synchronous GUI callers must still service callbacks and takeover buttons.
        if QApplication.instance() is None:
            raise BrowserActionError("浏览器需要 Qt 事件循环。")
        loop = QEventLoop()
        QTimer.singleShot(max(1, round(delay * 1000)), loop.quit)
        loop.exec()

    def _wait_event(self, event, cancel_event, *, timeout=None, interval=0.05, ai=True):
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            self._check_cancelled(cancel_event, ai=ai)
            if event.is_set():
                return
            delay = interval
            if deadline is not None:
                delay = min(delay, deadline - time.monotonic())
                if delay <= 0:
                    raise _BrowserTimeout()
            if QThread.isMainThread():
                self._qt_pause(delay)
            else:
                event.wait(delay)

    def _call_main(self, fn, *, timeout, cancel_event, ai=True):
        self._check_cancelled(cancel_event, ai=ai)
        if QThread.isMainThread():
            return fn()
        return self._call_main_async(lambda resolve, reject: resolve(fn()), timeout=timeout,
                                     cancel_event=cancel_event, ai=ai)

    def _call_main_async(self, starter, *, timeout, cancel_event, ai=True):
        """Run starter on Qt. Its optional cleanup callback also runs there, even on cancellation."""
        self._check_cancelled(cancel_event, ai=ai)
        done = threading.Event()
        result = error = cleanup = guard = None
        deadline = time.monotonic() + timeout

        def finish(value=None, exc=None):
            nonlocal result, error
            if not done.is_set():
                result, error = value, exc
                done.set()

        def reject(exc):
            finish(exc=exc if isinstance(exc, Exception) else BrowserActionError(str(exc)))

        def start():
            nonlocal cleanup, guard
            if done.is_set():
                return  # Queued invocation outlived its caller.
            try:
                self._check_cancelled(cancel_event, ai=ai)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _BrowserTimeout()
                guard = QTimer(self)
                guard.setSingleShot(True)
                guard.timeout.connect(lambda: reject(_BrowserTimeout()))
                guard.start(max(1, round(remaining * 1000)))
                cleanup = starter(finish, reject)
            except Exception as exc:
                reject(exc)

        def dispose():
            if guard is not None and isValid(guard):
                guard.stop()
                guard.deleteLater()
            if callable(cleanup):
                cleanup()

        self._post_main(start)
        try:
            self._wait_event(done, cancel_event, timeout=deadline - time.monotonic(), ai=ai)
            if error is not None:
                raise error
            return result
        finally:
            done.set()
            self._post_main(dispose)

    # Explicit tab operations are independent of the AI lock, takeover and cancellation state.
    def open_profile_tab(self, *, profile_key: str, storage_root: Path, badge: str = "", owner: str = "ai",
                         url: str = "", activate: bool | None = None, show_window: bool = False,
                         media: bool = False, cancel_event=None, timeout: float = 15.0) -> str:
        def create():
            window = self.ensure_window()
            rec = window.create_tab(owner=owner, url=url, activate=show_window if activate is None else activate,
                                    load_start_page=False,
                                    profile_key=profile_key, storage_root=Path(storage_root), badge=badge, media=media)
            if show_window:
                window.reveal()
            return rec.tab_id

        return self._call_main(create, timeout=timeout, cancel_event=cancel_event, ai=False)

    def request_profile_preview(self, tab_id, callback):
        """Return a small JPEG over the existing channel without activating the task tab."""
        rec = self._window.get_tab(tab_id) if self._window else None
        if not rec or rec.closed or not rec.profile_key or not rec.media:
            callback(None)
            return
        rec.view.request_preview(callback)

    def background_profile_tab(self, tab_id):
        def background():
            window = self._window
            rec = window.get_tab(tab_id) if window else None
            if rec and rec.profile_key and window.active_tab() is rec:
                window.hide()
                window.stateChanged.emit()
        self._call_main(background, timeout=5, cancel_event=None, ai=False)

    def close_tab(self, tab_id: str, *, cancel_event=None, timeout: float = 10.0) -> bool:
        def close():
            return self._window is not None and self._window.close_tab(tab_id)

        if self._window is None or self._shutting_down:
            return False
        return self._call_main(close, timeout=timeout, cancel_event=cancel_event, ai=False)

    def bring_tab_to_front(self, tab_id: str, *, reveal: bool = True, cancel_event=None,
                           timeout: float = 10.0) -> bool:
        def activate():
            window = self._window
            if window is None or not window.activate_tab(tab_id):
                return False
            if reveal:
                window.reveal()
            return True

        if self._window is None or self._shutting_down:
            return False
        return self._call_main(activate, timeout=timeout, cancel_event=cancel_event, ai=False)

    def get_tab_info(self, tab_id: str, *, cancel_event=None, timeout: float = 10.0) -> dict:
        closed = {"tab_id": tab_id, "closed": True, "url": "", "title": "", "loading": False}
        if self._window is None or self._shutting_down:
            return closed

        def read():
            rec = self._window.get_tab(tab_id) if self._window is not None else None
            if rec is None or rec.closed:
                return closed
            return {"tab_id": rec.tab_id, "closed": False, "url": rec.url, "title": rec.title,
                    "loading": rec.loading, "owner": rec.owner}

        try:
            return self._call_main(read, timeout=timeout, cancel_event=cancel_event, ai=False)
        except BrowserActionError:
            if self._shutting_down:
                return closed
            raise

    def _live_tab(self, tab_id: str) -> BrowserTabRecord:
        window = self._window
        rec = window.get_tab(tab_id) if window is not None else None
        if rec is None or rec.closed:
            raise BrowserActionError("标签页已关闭。")
        window.wake_tab(rec)
        return rec

    def _await_tab(self, tab_id, begin, *, timeout, cancel_event):
        """Start on Qt and watch for closure even if the renderer never calls back."""
        deadline = time.monotonic() + timeout

        def start(resolve, reject):
            rec = self._live_tab(tab_id)
            timer = QTimer(self)
            poll = None

            def complete(value):
                if not isValid(timer):
                    return
                timer.stop()
                if rec.closed:
                    reject(BrowserActionError("标签页已关闭。"))
                else:
                    resolve(value)

            def tick():
                try:
                    self._check_cancelled(cancel_event, ai=False)
                    if rec.closed:
                        raise BrowserActionError("标签页已关闭。")
                    if time.monotonic() >= deadline:
                        raise _BrowserTimeout()
                    if poll is not None:
                        poll()
                except Exception as exc:
                    timer.stop()
                    reject(exc)

            with ExitStack() as cleanup:
                cleanup.callback(timer.deleteLater)
                cleanup.callback(timer.stop)
                timer.timeout.connect(tick)
                timer.start(25)
                poll = begin(rec, complete, reject, cleanup)
                return cleanup.pop_all().close

        return self._call_main_async(start, timeout=timeout, cancel_event=cancel_event, ai=False)

    def navigate_tab(self, tab_id: str, url: str, *, wait_until: str = "commit", timeout: float = 30.0,
                     cancel_event=None) -> dict:
        safe = validate_browser_url(url, allow_localhost=True)
        previous_url = None

        def begin(rec, resolve, reject, cleanup):
            nonlocal previous_url
            previous_url = rec.url
            settle = QTimer(self)
            settle.setSingleShot(True)
            settle.timeout.connect(lambda: resolve(self._info(rec)))
            cleanup.callback(settle.deleteLater)
            cleanup.callback(settle.stop)

            def started():
                if wait_until == "commit" and not rec.media:
                    settle.start(150)

            def changed(qurl):
                if wait_until == "commit" and qurl.toString() not in ("", "about:blank"):
                    resolve({**self._info(rec), "url": qurl.toString()})

            def finished(ok):
                if not ok and (rec.media or wait_until != "commit") and not rec.closed:
                    reject(BrowserActionError("网页加载失败，请检查网址或网络连接。"))
                    return
                resolve(self._info(rec))

            def disconnect(signal, slot):
                if isValid(rec.view):
                    with suppress(RuntimeError, TypeError):
                        signal.disconnect(slot)

            view = rec.view
            for signal, slot in ((view.urlChanged, changed), (view.loadStarted, started), (view.loadFinished, finished)):
                signal.connect(slot)
                cleanup.callback(disconnect, signal, slot)
            view.setUrl(QUrl(safe))
            if rec.loading and not settle.isActive():
                started()

        try:
            return self._await_tab(tab_id, begin, timeout=timeout, cancel_event=cancel_event)
        except _BrowserTimeout:
            if previous_url is None or wait_until == "commit":
                raise
            info = self.get_tab_info(tab_id, cancel_event=cancel_event, timeout=min(1.0, timeout))
            if info["closed"]:
                raise BrowserActionError("标签页已关闭。")
            current = info["url"]
            if (not current.startswith(("http://", "https://"))
                    or (current == previous_url and QUrl(current) != QUrl(safe))):
                raise
            return {"ok": True, "tab_id": tab_id, "url": current, "title": info["title"], "partial": True}

    @staticmethod
    def _js_value(raw):
        try:
            result = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError as exc:
            raise BrowserActionError("网页脚本返回了无效的 JSON。") from exc
        if not isinstance(result, dict) or "ok" not in result:
            raise BrowserActionError("未能读取网页脚本结果。")
        if not result["ok"]:
            raise BrowserActionError(result.get("error") or "网页脚本执行失败。")
        return result.get("value")

    def eval_tab_js(self, tab_id: str, script: str, *, timeout: float = 10.0, cancel_event=None):
        """Evaluate a synchronous JavaScript expression and return its JSON value."""
        source = f"""(() => {{
            try {{
                const __r = ({script.strip().removesuffix(';')}
                );
                return JSON.stringify({{ok:true, value:__r === undefined ? null : __r}});
            }} catch (__e) {{
                return JSON.stringify({{ok:false, error:String(__e && __e.message ? __e.message : __e)}});
            }}
        }})()"""

        def begin(rec, resolve, reject, cleanup):
            rec.page.runJavaScript(source, resolve)

        return self._js_value(self._await_tab(tab_id, begin, timeout=timeout, cancel_event=cancel_event))

    def eval_tab_js_async(self, tab_id: str, async_body: str, *, timeout: float = 10.0, cancel_event=None):
        """Run an async function body (e.g. 'return await Promise.resolve(42)') in this tab."""
        token = json.dumps(uuid4().hex)
        # Hold the entry itself so a late Promise cannot recreate a cancelled token.
        source = f"""(() => {{
            const store = window.__ffAsync ??= Object.create(null);
            const entry = store[{token}] = {{done:false}};
            (async () => {{
                {async_body}
            }})().then(
                value => Object.assign(entry, {{done:true, ok:true, value:value ?? null}}),
                err => Object.assign(entry, {{done:true, ok:false, error:String(err?.message ?? err)}})
            );
        }})()"""
        read = f"""(() => {{
            const entry = window.__ffAsync?.[{token}];
            if (!entry) return JSON.stringify({{ok:false, error:'网页脚本上下文已失效。'}});
            if (!entry.done) return null;
            delete window.__ffAsync[{token}];
            try {{ return JSON.stringify(entry); }}
            catch (err) {{ return JSON.stringify({{ok:false, error:String(err)}}); }}
        }})()"""

        def begin(rec, resolve, reject, cleanup):
            pending = finished = False

            def received(value):
                nonlocal pending, finished
                pending = False
                if value is not None and value != "":
                    finished = True
                    resolve(value)

            def poll():
                nonlocal pending
                if not pending and not finished:
                    pending = True
                    rec.page.runJavaScript(read, received)

            def discard():
                if not finished and not rec.closed and isValid(rec.page):
                    rec.page.runJavaScript(f"delete window.__ffAsync?.[{token}]")

            cleanup.callback(discard)
            rec.page.runJavaScript(source)
            return poll

        return self._js_value(self._await_tab(tab_id, begin, timeout=timeout, cancel_event=cancel_event))

    def set_tab_upload_files(self, tab_id: str, files: list[str], *, cancel_event=None, timeout: float = 10.0) -> None:
        paths = [str(Path(f)) for f in files]
        self._call_main(lambda: self._live_tab(tab_id).page.set_pending_upload_files(paths),
                        timeout=timeout, cancel_event=cancel_event, ai=False)

    def send_tab_text(self, tab_id: str, text: str, *, cancel_event=None, timeout: float = 10.0) -> None:
        def send(rec, resolve, reject, cleanup):
            if rec.media:
                rec.view.send("text", text, lambda ok: resolve(None) if ok else reject("输入文字失败。"))
                return
            target = rec.view.focusProxy() or rec.view
            target.setFocus()
            if target.hasFocus():
                event = QInputMethodEvent("", [])
                event.setCommitString(text)
                if QApplication.sendEvent(target, event) and event.isAccepted():
                    resolve(None)
                    return
            rec.page.runJavaScript(f"document.execCommand('insertText', false, {json.dumps(text)})")
            resolve(None)

        self._await_tab(tab_id, send, timeout=timeout, cancel_event=cancel_event)

    def send_tab_key(self, tab_id: str, key: str, *, cancel_event=None, timeout: float = 10.0) -> None:
        modifiers = {"control": Qt.KeyboardModifier.ControlModifier, "ctrl": Qt.KeyboardModifier.ControlModifier,
                     "alt": Qt.KeyboardModifier.AltModifier, "shift": Qt.KeyboardModifier.ShiftModifier,
                     "meta": Qt.KeyboardModifier.MetaModifier}
        keys = {"enter": Qt.Key.Key_Return, "return": Qt.Key.Key_Return, "escape": Qt.Key.Key_Escape,
                "tab": Qt.Key.Key_Tab, "backspace": Qt.Key.Key_Backspace, "delete": Qt.Key.Key_Delete,
                "arrowup": Qt.Key.Key_Up, "arrowdown": Qt.Key.Key_Down, "arrowleft": Qt.Key.Key_Left,
                "arrowright": Qt.Key.Key_Right, "home": Qt.Key.Key_Home, "end": Qt.Key.Key_End,
                "space": Qt.Key.Key_Space}
        *prefix, name = key.lower().split("+")
        flags = Qt.KeyboardModifier.NoModifier
        try:
            for part in prefix:
                flags |= modifiers[part]
            code = Qt.Key(ord(name.upper())) if len(name) == 1 and name.isascii() else keys[name]
        except KeyError as exc:
            raise BrowserActionError(f"不支持的按键：{key}") from exc
        text = {"enter": "\r", "return": "\r", "space": " ", "tab": "\t"}.get(name, name if len(name) == 1 else "")

        def begin(rec, resolve, reject, cleanup):
            if rec.media:
                rec.view.send("key", key, lambda ok: resolve(None) if ok else reject("按键操作失败。"))
                return
            def send():
                target = rec.view.focusProxy() or rec.view
                target.setFocus()
                temporary_focus = not target.hasFocus()
                if temporary_focus:
                    QApplication.sendEvent(target, QFocusEvent(QEvent.Type.FocusIn))
                try:
                    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                        QApplication.sendEvent(target, QKeyEvent(kind, code, flags, text))
                finally:
                    if temporary_focus and not rec.closed and not target.hasFocus():
                        QApplication.sendEvent(target, QFocusEvent(QEvent.Type.FocusOut))
                resolve(None)

            def restore():
                if not rec.closed and not rec.view.isVisible():
                    rec.page.setVisible(False)

            if rec.page.isVisible():
                send()
                return None
            # Chromium drops keys while hidden. Give the renderer a turn without showing the window.
            rec.page.setVisible(True)
            cleanup.callback(restore)
            return send

        self._await_tab(tab_id, begin, timeout=timeout, cancel_event=cancel_event)

    def screenshot_tab_rect(self, tab_id: str, rect: dict | None = None, *, fmt: str = "JPEG", quality: int = 85,
                            cancel_event=None, timeout: float = 15.0) -> bytes:
        def capture(rec, resolve, reject, cleanup):
            if not rec.media:
                resolve(grab())
                return
            area = {k: round(rect[k]) for k in ("x", "y", "width", "height")} if rect else None
            if area and min(area["width"], area["height"]) < 1:
                raise BrowserActionError("网页截图区域为空。")
            rec.view.capture(lambda data: resolve(data) if data else reject("网页截图失败。"),
                             rect=area, fmt=fmt.upper(), quality=quality)

        def grab():
            pixmap = self._live_tab(tab_id).view.grab()
            if rect is not None:
                ratio = pixmap.devicePixelRatio()
                x, y, width, height = (float(rect[k]) * ratio for k in ("x", "y", "width", "height"))
                area = QRect(floor(x), floor(y), ceil(x + width) - floor(x), ceil(y + height) - floor(y))
                area = area.intersected(pixmap.rect())
                if width <= 0 or height <= 0 or area.isEmpty():
                    raise BrowserActionError("网页截图区域为空。")
                pixmap = pixmap.copy(area)
            data = QByteArray()
            buffer = QBuffer(data)
            if (fmt.upper() not in ("JPEG", "PNG") or pixmap.isNull()
                    or not buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                    or not pixmap.save(buffer, fmt.upper(), quality)):
                raise BrowserActionError("无法编码网页截图。")
            buffer.close()
            return bytes(data)

        return self._await_tab(tab_id, capture, timeout=timeout, cancel_event=cancel_event)

    def _wait_if_taken_over(self, cancel_event):
        self._check_cancelled(cancel_event)
        if self._user_takeover:
            self._post_main(self._refresh_banner)
            self._wait_event(self._takeover_resume_event, cancel_event, interval=0.1)

    @contextmanager
    def _operation(self, action, cancel_event):
        # Never block the event dispatcher behind an agent waiting for a queued GUI call.
        on_main = QThread.isMainThread()
        while not self._ai_op_lock.acquire(timeout=0 if on_main else 0.05):
            self._check_cancelled(cancel_event)
            if on_main:
                if self._ai_on_main:
                    raise BrowserActionError("请等待当前浏览器操作完成。")
                self._qt_pause(0.05)
        try:
            with self._lock:
                self._ai_on_main = on_main
                self._ai_busy, self._current_action = True, action
            self._post_main(self._refresh_banner)
            self._wait_if_taken_over(cancel_event)
            yield
            self._check_cancelled(cancel_event)
        except (BrowserActionError, BrowserSecurityError):
            raise
        except Exception as exc:
            raise BrowserActionError(f"浏览器操作失败：{exc}") from exc
        finally:
            with self._lock:
                self._ai_on_main = False
                self._ai_busy, self._current_action = False, ""
                if self._awaiting_takeover:
                    self._end_takeover()
                if not self._shutting_down:
                    self._ai_cancelled = False
            self._ai_op_lock.release()
            self._post_main(self._refresh_banner)

    @staticmethod
    def _ensure_ai_viewport(window: FireflyBrowserWindow) -> None:
        visible = window.is_user_visible() if hasattr(window, "is_user_visible") else window.isVisible()
        if not visible and hasattr(window, "ensure_silent_ready"):
            window.ensure_silent_ready()

    def _target(self, tab_id: str) -> BrowserTabRecord:
        window = self.ensure_window()
        rec = window.get_tab(tab_id or self._active_ai_tab_id)
        if rec is None and not tab_id:
            rec = next((t for t in window.list_tabs() if t.owner == "ai" and not t.profile_key), None)
            if rec is None:
                active = window.active_tab()
                if active and not active.profile_key:
                    rec = active
        if rec is None:
            raise BrowserActionError("未找到标签页，请先调用 browser_open 或 browser_tabs。")
        if rec.media and isinstance(rec.view, MediaView) and rec.tab_id not in rec.view.engine.views:
            raise BrowserActionError(self.video_runtime.unavailable() or "请先在视频标签页中点击「打开视频」。")
        if not rec.media:
            self._ensure_ai_viewport(window)
        window.wake_tab(rec)
        self._active_ai_tab_id = rec.tab_id
        return rec

    @staticmethod
    def _info(rec):
        return {"ok": True, "tab_id": rec.tab_id, "url": rec.url, "title": rec.title}

    def _run_js(self, tab_id, js, *, timeout, cancel_event, click_target=False, hover_target=False):
        self._wait_if_taken_over(cancel_event)

        def start(resolve, reject):
            rec = self._target(tab_id)
            script = js.strip().removesuffix(';')
            if click_target or hover_target:
                if rec.media and rec.media_storage != self._window.media_account(rec.url)[0]:
                    raise _ActionRejected("抖音账号已切换，请重新打开目标页面后再操作。")
                if rec.media and hasattr(rec.view, "send"):
                    rec.view.send("hoverTarget" if hover_target else "clickTarget", script,
                                  lambda value: resolve((rec.tab_id, value)))
                    return
                script = """((r, hover) => {
                    if (r.ok && r.point) {
                        const {x,y} = r.point;
                        const el = document.elementFromPoint(x,y);
                        const opts = {bubbles:true,cancelable:true,view:window,clientX:x,clientY:y};
                        if (hover) {
                            el.dispatchEvent(new MouseEvent('mouseover',opts));
                            el.dispatchEvent(new MouseEvent('mouseenter',{...opts,bubbles:false}));
                            return r;
                        }
                        if (r.selected) {
                            el.dispatchEvent(new MouseEvent('mousedown',{...opts,buttons:1}));
                            el.dispatchEvent(new MouseEvent('mouseup',opts));
                        }
                        if (el.isConnected) el.dispatchEvent(new MouseEvent('click',opts));
                    }
                    return r;
                })(""" + script + ", " + json.dumps(hover_target) + ")"
            # Serialize explicitly: PySide may return an empty QVariant for JS objects.
            source = f"JSON.stringify({script})"
            rec.page.runJavaScript(source, lambda value: resolve((rec.tab_id, value)))

        tid, value = self._call_main_async(start, timeout=timeout, cancel_event=cancel_event)
        if isinstance(value, str) and value:
            value = json.loads(value)
        if not isinstance(value, dict):
            raise BrowserActionError("未能读取网页，请等待加载完成后重试。")
        if value.get("ok") is False:
            raise _ActionRejected(value.get("error") or "网页操作失败。")
        return tid, value

    def _snapshot(self, tab_id, *, timeout, cancel_event, max_chars=4000, max_elements=60,
                  check_verification=True):
        js = build_snapshot_js(max_chars=max_chars, max_elements=max_elements)
        tid, data = self._run_js(tab_id, js, timeout=timeout, cancel_event=cancel_event)
        if check_verification and data.get("verification") is True:
            self._wait_for_verification(tid, "网页需要人工验证", cancel_event=cancel_event, timeout=600)
            tid, data = self._run_js(tid, js, timeout=timeout, cancel_event=cancel_event)
        return {
            "ok": True, "tab_id": tid, "url": data.get("url", ""),
            "title": data.get("title", ""), "snapshot": data,
        }

    def _settle(self, tab_id, delay_ms, *, timeout, cancel_event, navigate=None):
        """Watch navigation before triggering it; for DOM actions allow a short no-load path."""
        def start(resolve, reject):
            rec = self._target(tab_id)
            timer = QTimer(self)
            timer.setSingleShot(True)

            def finished(ok):
                if not ok:
                    reject(BrowserActionError("网页加载失败，请检查网址或网络连接。"))
                    return
                timer.start(350)

            def elapsed():
                if not rec.loading:
                    resolve(True)

            def cleanup():
                if isValid(timer):
                    timer.stop()
                    timer.deleteLater()
                if isValid(rec.view):
                    with suppress(RuntimeError, TypeError):
                        rec.view.loadFinished.disconnect(finished)

            timer.timeout.connect(elapsed)
            rec.view.loadFinished.connect(finished)
            try:
                if navigate is None:
                    timer.start(delay_ms)
                else:
                    navigate(rec.view)
            except Exception:
                cleanup()
                raise
            return cleanup

        self._call_main_async(start, timeout=timeout, cancel_event=cancel_event)

    def _player_snapshot(self, tid, cancel_event):
        opts = dict(timeout=10, cancel_event=cancel_event)
        result = self._snapshot(tid, **opts)
        if result.get("url", "").startswith("https://www.douyin.com/video/"):
            _, focus = self._run_js(tid, FOCUS_DETAIL_JS, hover_target=True, **opts)
            if focus.get("point"):
                self._settle(tid, 500, **opts)
                return self._snapshot(tid, **opts)
        return result

    def _watch_video(self, result, cancel_event, *, seconds=0, frames=True, watch_all=False, identify_music=False):
        data = result["snapshot"]
        video_id = (data.get("feed") or {}).get("video_id")
        if not video_id or not data.get("video"):
            if seconds:
                raise BrowserActionError("当前没有可继续观看的抖音视频。")
            return result
        tid = result["tab_id"]
        opts = dict(timeout=8, cancel_event=cancel_event)

        want_audio = identify_music or video_audio.available()
        listening = False
        listen_attempts = 0
        audio_chunks = 0
        music_ranges = []

        def read(resume):
            nonlocal last_drain, listening, listen_attempts
            if listening and time.monotonic() - last_drain >= 18:
                collect("drain")
                last_drain = time.monotonic()
            state = self._run_js(tid, playback_script(video_id, resume), **opts)[1]
            if (want_audio and not listening and listen_attempts < 6
                    and state.get("playing") and not state.get("seeking")):
                listen_attempts += 1
                if audio("listen") is True:
                    listening = True
                    last_drain = time.monotonic()
            return state

        def audio(action):
            try:
                script = playback_script(video_id, audio=action)
                return self._run_js(tid, script, **opts)[1].get("audio")
            except BrowserActionError:
                self._check_cancelled(cancel_event)
                return None

        def capture(rect):
            self._wait_if_taken_over(cancel_event)
            try:
                return self.screenshot_tab_rect(tid, rect, quality=72, **opts)
            except BrowserActionError:
                self._check_cancelled(cancel_event)
                return b""

        speech, samples = [], []

        def check():
            self._check_cancelled(cancel_event)

        def collect(mode):
            nonlocal audio_chunks
            chunk = audio(mode)
            if isinstance(chunk, dict) and chunk.get("pcm"):
                audio_chunks += 1
                speech.extend(video_audio.transcribe([chunk], check, music_ranges=music_ranges))
                if identify_music and len(samples) < 3:
                    samples.append(chunk)

        duration = min(30, max(1, seconds)) if seconds else random.uniform(1.25, 1.75)
        if watch_all:
            initial = self._run_js(tid, playback_script(video_id, rewind=True), **opts)[1]
            duration = initial.get("duration")
            if not duration or duration <= 0:
                raise BrowserActionError("没有读到视频长度，暂时不能完整观看。")
        elif identify_music:
            duration = max(duration, 12)
        if want_audio and not watch_all:
            listen_attempts += 1
            listening = audio("listen") is True
        last_drain = time.monotonic()
        try:
            playback = observe(duration, read, lambda ms: self._settle(tid, ms, **opts), capture if frames else None,
                               **({"to_end": True} if watch_all else {}))
        finally:
            if listening:
                collect("finish")
        updated = self._snapshot(tid, **opts)
        if (updated["snapshot"].get("feed") or {}).get("video_id") != video_id:
            raise BrowserActionError("观看期间已换片，请刷新当前视频。")
        if playback["watched"] > 0:
            if speech:
                playback["speech"] = speech
                playback["audio_status"] = "speech"
            elif audio_chunks > 0:
                if music_ranges:
                    playback["music_ranges"] = music_ranges
                    playback["audio_status"] = "music_only"
                else:
                    playback["audio_status"] = "no_speech"
            elif want_audio:
                playback["audio_status"] = "capture_failed"
            else:
                playback["audio_status"] = "asr_unavailable"
            if music_ranges and "music_ranges" not in playback:
                playback["music_ranges"] = music_ranges
        if identify_music:
            playback["music"] = video_audio.identify_music(samples, check)
        key = (tid, video_id)
        segments = merge_ranges([*self._viewed_ranges.get(key, ()), *playback.pop("ranges", ())])
        if playback["watched"] > 0:
            if not self._recent_videos or self._recent_videos[-1] != key:
                self._recent_videos.append(key)
            self._viewed_ranges[key] = segments[-128:]
            if len(self._viewed_ranges) > 32:
                self._viewed_ranges.pop(next(iter(self._viewed_ranges)))
        self._last_viewed = (tid, video_id, bool(seconds and playback["watched"] and not playback["stalled"]))
        if duration := playback.get("duration"):
            covered = sum(end - start for start, end in segments)
            playback["covered"] = round(min(covered, duration), 2)
            playback["complete"] = covered >= duration - min(0.25, duration * 0.02)
        return {**updated, "playback": playback}

    def _wait_for_feed(self, tid, cancel_event, *, previous="", liked_id="", expected="", frames=True, opening=False):
        """Wait through a slide animation or a pending like without extra model calls."""
        delays = (600, 500, 700, 900, 1100) if liked_id else (250, 350, 500, 700, 900, 1100)
        if opening or previous:
            delays += (1200, 1500, 1800, 2200)
        for delay in delays:
            self._settle(tid, delay, timeout=10, cancel_event=cancel_event)
            result = self._snapshot(tid, timeout=10, cancel_event=cancel_event)
            data = result["snapshot"]
            feed = data.get("feed") or {}
            current = feed.get("video_id")
            if liked_id:
                if current == liked_id and feed.get("liked") is True:
                    result["like_status"] = "confirmed"
                    return result
                if current and current != liked_id:
                    break
            elif (current and current != previous and (not expected or current == expected)
                  and (data.get("video") or {}).get("readyState", 0) >= 2):
                return self._watch_video(result, cancel_event, frames=frames)
        if liked_id:
            result["like_status"] = "unconfirmed"
        elif expected and current != expected:
            raise BrowserActionError(f"未进入指定视频 {expected}，不能对其他视频互动。")
        elif previous and (not current or current == previous):
            raise BrowserActionError("未确认播放器切换到另一条视频，不计入观看数量。")
        elif current:
            raise BrowserActionError(f"已定位视频 {current}，但播放器尚未就绪。用 watch 继续等待，暂不计入已观看。")
        return result

    def _video_account(self, tid, cancel_event):
        def current():
            tab = self._target(tid)
            if tab.media_storage != self._window.media_account(tab.url)[0]:
                raise BrowserActionError("抖音账号已切换，请重新打开这条视频后再操作。")
            return tab.media_storage
        return self._call_main(current, timeout=5, cancel_event=cancel_event)

    def _search_video(self, query, show_window, cancel_event):
        if not query:
            raise BrowserActionError("请用 text 提供抖音搜索关键词。")

        def existing():
            tab = self._window and self._window.get_tab(self._active_ai_tab_id)
            if (tab and tab.media and not tab.is_task and QUrl(tab.url).host() == "www.douyin.com"
                    and QUrl(tab.url).path().rstrip("/") != "/chat" and not tab.has_media_draft
                    and "502" not in tab.title and tab.media_storage == self._window.media_account(tab.url)[0]):
                return tab.tab_id

        opts = dict(timeout=10, cancel_event=cancel_event)
        tid = self._call_main(existing, **opts)
        if not tid:
            tid = self.ai_open("https://www.douyin.com/", media=True, show_window=show_window,
                               cancel_event=cancel_event, timeout=60)["tab_id"]
        with self._operation("搜索抖音视频", cancel_event):
            self._snapshot(tid, **opts)
            for delay in (0, 350, 750, 1200):
                if delay:
                    self._settle(tid, delay, **opts)
                try:
                    self._run_js(tid, build_search_js(query), **opts)
                    break
                except _ActionRejected:
                    if delay == 1200:
                        raise
            for delay in (450, 550, 800, 1000, 1300, 1600, 2000):
                self._settle(tid, delay, **opts)
                result = self._snapshot(tid, **opts)
                if result["snapshot"].get("search_results") and QUrl(result["url"]).path().rstrip("/").endswith("/" + query):
                    return result
            raise BrowserActionError("抖音未加载该关键词的视频卡片，请检查页面或接管验证，不要重开搜索链接。")

    def _open_search_result(self, tid, ref, cancel_event, *, frames=True):
        tid, hit = self._run_js(tid, build_open_result_js(ref), timeout=10, cancel_event=cancel_event)
        result = self._wait_for_feed(tid, cancel_event, expected=hit.get("video_id", ""), frames=frames, opening=True)
        if not result["snapshot"].get("feed"):
            raise BrowserActionError("搜索视频尚未打开，请刷新当前页快照，不要重新加载搜索网址。")
        return result

    def _video_comments(self, tid, video_id, *, text, submit, cancel_event):
        opts = dict(timeout=10, cancel_event=cancel_event)

        def read(*, loading=False):
            result = self._snapshot(tid, **opts)
            panel = result["snapshot"].get("comments") or {}
            if loading and not panel:
                return result, panel
            if not panel.get("video_id") or (video_id and panel["video_id"] != video_id):
                raise BrowserActionError("请回到指定的抖音视频，使用最新快照中的 video_id。")
            return result, panel

        # Wait for the slide and its controls to settle. Never toggle an open panel.
        for delay in (0, 300, 550, 900, 1200):
            if delay:
                self._settle(tid, delay, **opts)
            result, panel = read(loading=True)
            if not panel:
                continue
            video_id = panel["video_id"]
            if panel["open"]:
                break
            feed = result["snapshot"].get("feed") or {}
            if not feed or (feed.get("controls", {}).get("comments") or {}).get("ref"):
                self._run_js(tid, build_video_comment_js(video_id, "", "open"), **opts)
                break
        else:
            raise BrowserActionError("当前视频没有可用的评论入口，可能被弹窗遮挡。")
        for delay in (250, 400, 650, 1000, 1200):
            ready = (panel["can_write"] or panel["login_required"]) and (text is not None or panel["items"])
            if ready:
                break
            self._settle(tid, delay, **opts)
            result, panel = read()
        if not panel["open"]:
            raise BrowserActionError("评论区没有打开，请检查视频是否允许评论。")
        if text is None:
            return result
        if panel["login_required"]:
            self._wait_for_verification(tid, "请登录抖音后交回，继续填写视频评论", cancel_event=cancel_event, timeout=600)
            result, panel = read()
        key = (video_id, text, self._video_account(tid, cancel_event))
        if key in self._comment_attempts:
            return {**result, "comment_status": "duplicate"}
        if panel.get("collapsed"):
            self._run_js(tid, build_video_comment_js(video_id, "", "expand"), **opts)
            for delay in (150, 250, 450, 800, 1200):
                self._settle(tid, delay, **opts)
                result, panel = read()
                if panel["can_write"] and not panel.get("collapsed"):
                    break
            else:
                raise BrowserActionError("评论入口已点击，但独立评论框没有就绪。请接管检查，未发送。")
        if not panel["can_write"]:
            raise BrowserActionError("未找到独立评论框，可能正在回复他人或尚未登录。未发送。")

        self._run_js(tid, build_video_comment_js(video_id, text, "write"), **opts)
        self._set_media_draft(tid, True)
        self._settle(tid, 350, **opts)
        if not submit:
            self._run_js(tid, build_video_comment_js(video_id, text, "check"), **opts)
            return {**self._snapshot(tid, **opts), "comment_status": "draft"}

        # A timeout after clicking is ambiguous. Keep the reservation across model retries.
        self._comment_attempts[key] = None
        if len(self._comment_attempts) > 128:
            self._comment_attempts.pop(next(iter(self._comment_attempts)))
        try:
            self._run_js(tid, build_video_comment_js(video_id, text, "send"), click_target=True, **opts)
            for delay in (300, 550, 900, 1300, 1800):
                self._settle(tid, delay, **opts)
                result, current = read()
                notice = current.get("notice") or ""
                if notice and notice != panel.get("notice"):
                    if "成功" not in notice:
                        return {**result, "comment_status": "failed"}
                    if not current["has_draft"]:
                        self._set_media_draft(tid, False)
                        return {**result, "comment_status": "confirmed"}
                if any(row["mine"] and row["text"] == text for row in current["items"]):
                    self._set_media_draft(tid, False)
                    return {**result, "comment_status": "confirmed"}
        except _ActionRejected:
            del self._comment_attempts[key]
            raise
        except BrowserActionError as exc:
            raise BrowserActionError(f"{exc} 评论发送结果未确认，不要重复提交。") from exc
        return {**result, "comment_status": "unconfirmed"}

    @contextmanager
    def _share_tab(self, tid, cancel_event):
        """Use a temporary tab on the player's account, retaining the feed."""
        opts = dict(timeout=10, cancel_event=cancel_event)

        def create():
            window = self.ensure_window()
            previous = self._active_ai_tab_id
            source = self._target(tid) if tid else None
            storage, badge = ((source.media_storage, source.badge) if source else
                              window.media_account("https://www.douyin.com/chat"))
            chat = window.create_tab(
                owner="ai", media=True, activate=False, load_start_page=False,
                storage_root=storage, badge=badge,
            ).tab_id
            return chat, tid or previous

        chat, restore = self._call_main(create, **opts)

        def cleanup():
            if self._window:
                self._window.close_tab(chat)
                if self._active_ai_tab_id == chat:
                    self._active_ai_tab_id = restore if self._window.get_tab(restore) else ""

        try:
            yield chat
        finally:
            self._call_main(cleanup, timeout=5, cancel_event=None, ai=False)

    @contextmanager
    def _share_chat(self, tid, recipient, text, cancel_event, *, required=False, group_only=False,
                    contact_only=False, reply_to=""):
        opts = dict(timeout=10, cancel_event=cancel_event)

        def run(stage, previous=()):
            script = group_script(recipient, text, stage, previous, allow_contact=not group_only,
                                  contact_only=contact_only, reply_to=reply_to)
            return self._run_js(chat, script, click_target=stage in ("select", "results", "reply", "send"), **opts)[1]

        def select_chat():
            url = QUrl("https://www.douyin.com/chat?isPopup=1")
            self._settle(chat, 350, navigate=lambda view: view.setUrl(url), timeout=25, cancel_event=cancel_event)
            self._snapshot(chat, **opts)
            stage = "select"
            pending = "聊天页面尚未就绪"
            for attempt in range(28):
                state = run(stage)
                if state.get("ready"):
                    if not state.get("anchor"):
                        self._settle(chat, 400, **opts)
                        state = run("wait")
                    if state.get("ready"):
                        return chat, run, state["anchor"]
                pending = state.get("pending", pending)
                if state.get("selected"):
                    stage = "wait"
                elif state.get("searched"):
                    stage = "results"
                elif stage == "select" and attempt >= 4:
                    stage = "search"
                elif stage == "wait" and attempt == 12:
                    stage = "search"
                self._settle(chat, 400, **opts)
            if required:
                self._wait_for_verification(chat, f"{pending}，请在聊天页打开「{recipient}」后交回",
                                            cancel_event=cancel_event, timeout=600)
                for _ in range(6):
                    state = run("wait")
                    if state.get("ready"):
                        return chat, run, state["anchor"]
                    self._settle(chat, 400, **opts)
                raise BrowserActionError(f"「{recipient}」{state.get('pending', pending)}，未发送。")

        with self._share_tab(tid, cancel_event) as chat:
            if required:
                group = select_chat()
            else:
                group = None
                try:
                    group = select_chat()
                except _ActionRejected:
                    raise
                except BrowserActionError:
                    self._check_cancelled(cancel_event)
            yield group

    def _share_cover(self, tid, video_id, cancel_event):
        if not video_id.isascii() or not video_id.isdecimal():
            return ""
        with self._share_tab(tid, cancel_event) as detail:
            url = QUrl("https://www.douyin.com/video/" + video_id)
            self._settle(detail, 500, navigate=lambda view: view.setUrl(url), timeout=25, cancel_event=cancel_event)
            for delay in (0, 500, 1000):
                if delay:
                    self._settle(detail, delay, timeout=5, cancel_event=cancel_event)
                with suppress(_ActionRejected):
                    state = self._run_js(detail, share_script(video_id, "", "cover"), timeout=5,
                                         cancel_event=cancel_event)[1]
                    if state.get("cover"):
                        return state["cover"]
        return ""

    def _send_group(self, group, cancel_event, attempts, key, *, before_send=None, receipt=None):
        chat, run, _ = group
        opts = dict(timeout=10, cancel_event=cancel_event)
        if key in attempts:
            return "duplicate"
        if not run("write").get("ready"):
            raise BrowserActionError("会话输入框未就绪，未发送。")
        self._settle(chat, 350, **opts)
        if before_send:
            before_send()
        attempts[key] = None
        if len(attempts) > 128:
            attempts.pop(next(iter(attempts)))
        try:
            sent = run("send")
            if not sent.get("ready"):
                raise _ActionRejected("会话输入框已变化，未发送。")
        except _ActionRejected:
            attempts.pop(key, None)
            raise
        except BrowserActionError:
            return "unconfirmed"
        try:
            for delay in (350, 500, 850, 1200, 1800, 2500, 3000, 3500):
                self._settle(chat, delay, **opts)
                check = run("verify", sent)
                if check.get("confirmed"):
                    if receipt is not None:
                        receipt["message_id"] = check.get("messageId", "")
                    return "confirmed"
        except BrowserActionError:
            self._check_cancelled(cancel_event)
        return "unconfirmed"

    def _chat_action(self, action, recipient, text, ref, submit, cancel_event, frames):
        scope, verb = action.split("_")
        direct = scope == "contact"
        if not recipient or (verb != "read" and (not text or not submit)):
            raise BrowserActionError("需要完整会话名称，发送或回复还需正文和 submit=true。")
        if (verb == "reply" and not ref) or (ref and (verb == "send" or not ref.isascii() or not ref.isdecimal())):
            raise BrowserActionError("请先读取该会话，引用回复用 reply 操作并传入原消息的字符串编号 ref。")
        reply_to = ref if verb == "reply" else ""
        with self._share_chat("", recipient, "" if verb == "read" else text, cancel_event,
                              group_only=not direct, contact_only=direct, reply_to=reply_to) as group:
            if not group:
                raise BrowserActionError(f"未能核对指定{'好友' if direct else '群聊'}「{recipient}」，请检查完整名称和类型。")
            chat, run, _ = group
            account = self._video_account(chat, cancel_event)
            result = {"scope": scope, "recipient": recipient, "action": verb}
            if ref or verb == "read":
                # Reopen at the latest message, then fetch older pages up to the exact cursor.
                stalled = 0
                for attempt in range(20):
                    data = run("read", {"before": ref})
                    rows = data.get("rows", [])
                    if (not ref and (rows or attempt)) or (ref and data.get("found") and (rows or reply_to)):
                        break
                    if attempt == 19 or stalled >= 3:
                        if not data.get("found"):
                            raise BrowserActionError("原消息不在当前加载的记录内，请重新读取会话。")
                        break
                    if ref:
                        stalled = 0 if run("older").get("moved") else stalled + 1
                    self._settle(chat, 350 if ref and not stalled else 800, timeout=5, cancel_event=cancel_event)
            if verb != "read":
                key = (scope, recipient, text, account, reply_to)
                if key in self._group_attempts:
                    return dict(result, group_status="duplicate")
                if reply_to:
                    run("locate")
                    self._settle(chat, 400, timeout=5, cancel_event=cancel_event)
                    if not run("reply").get("selected"):
                        raise BrowserActionError("回复入口被遮挡，未发消息。")
                    self._settle(chat, 400, timeout=5, cancel_event=cancel_event)
                status = self._send_group(group, cancel_event, self._group_attempts, key, receipt=result)
                return dict(result, group_status=status)
            images = []
            for row in reversed(rows):
                rect = row.pop("rect", None)
                if frames and rect and len(images) < 2:
                    with suppress(BrowserActionError):
                        raw = self.screenshot_tab_rect(chat, rect, cancel_event=cancel_event)
                        images.append((row["id"], base64.b64encode(raw).decode("ascii")))
            return dict(result, group_status="read", rows=rows, images=images)

    def _share_stage(self, label):
        with self._lock:
            self._current_action = label
        self._post_main(self._refresh_banner)

    def _share_status(self, video_id, recipient, mode, cancel_event):
        account = self._call_main(lambda: self.ensure_window().media_account("https://www.douyin.com/")[0],
                                  timeout=5, cancel_event=cancel_event)
        row = self._shares.latest(account, video_id, recipient, "" if mode == "auto" else mode)
        check_card = row and row["mode"] == "card" and row["stage"] == "unconfirmed"
        check_reason = row and row.get("reason_stage") == "unconfirmed" and row.get("reason")
        if (check_card or check_reason) and row.get("anchor"):
            # Late receipts only count after the original group checkpoint. Never write from this path.
            key = (row["video_id"], row["recipient"], account, "card")
            with self._share_chat("", row["recipient"], row["reason"] if check_reason else "", cancel_event) as group:
                if group and self._video_account(group[0], cancel_event) == account:
                    receipt = dict(anchor=row["anchor"], videoId=row["video_id"], cover=row.get("cover", ""),
                                   cardMessageId=row.get("card_message_id", ""))
                    if check_card and receipt["cardMessageId"] and not receipt["cover"]:
                        with suppress(BrowserActionError):
                            receipt["cover"] = self._share_cover(group[0], row["video_id"], cancel_event)
                        self._check_cancelled(cancel_event)
                    if check_card and group[1]("video", receipt).get("confirmed"):
                        row = self._shares.save(key, "confirmed", cover=receipt["cover"])
                    if check_reason and group[1]("verify", dict(anchor=row["anchor"], ids=[])).get("confirmed"):
                        row = self._shares.save(key, row["stage"], reason_stage="confirmed")
        record = {k: row[k] for k in ("video_id", "recipient", "mode", "stage", "updated")} if row else {}
        if row and row["mode"] == "card":
            if row.get("card_message_id") and row["stage"] == "unconfirmed":
                record["new_card"] = True
            record["reason_stage"] = row.get("reason_stage", "unknown")
            if row.get("reason") and row.get("reason_stage") == "pending":
                record["reason"] = row["reason"]
        return {"share_record": record}

    def _send_reason(self, group, key, stage, text, cancel_event):
        _, recipient, account, _ = key
        self._share_stage("核对并发送分享理由")

        def save(status):
            self._shares.save(key, stage, reason=text, reason_stage=status)

        # Reserve before pressing send. A lost receipt must not trigger a second message.
        try:
            status = self._send_group(group, cancel_event, self._group_attempts, (recipient, text, account),
                                      before_send=lambda: save("unconfirmed"))
        except _ActionRejected:
            save("pending")
            raise
        save("confirmed" if status == "confirmed" else "unconfirmed")
        return status

    def _share_reason(self, video_id, recipient, text, user_received, cancel_event):
        if not video_id or not recipient:
            raise BrowserActionError("请用 share_status 核对原视频编号和收件人全名。")
        account = self._call_main(lambda: self.ensure_window().media_account("https://www.douyin.com/")[0],
                                  timeout=5, cancel_event=cancel_event)
        row = self._shares.latest(account, video_id, recipient, "card")
        if not row or row["stage"] not in ("confirmed", "unconfirmed", "already"):
            raise BrowserActionError("当前账号未找到对应的视频卡片分享记录。")
        if row.get("reason_stage") in ("confirmed", "unconfirmed"):
            return {"share_status": "duplicate", "reason_only": True}
        if row["stage"] != "confirmed" and not user_received:
            raise BrowserActionError("尚未核实卡片送达。请先查询 share_status，或由用户确认已收到视频。")
        text = plain_review(text or row.get("reason", ""))
        if not text:
            raise BrowserActionError("这条旧记录没有保存理由，请提供推荐理由正文。")
        key = (video_id, recipient, account, "card")
        with self._share_chat("", recipient, text, cancel_event, required=True) as group:
            if self._video_account(group[0], cancel_event) != account:
                raise BrowserActionError("抖音账号已切换，理由未发。")
            if group[1]("existing").get("exists"):
                if row.get("anchor") and group[1]("verify", dict(anchor=row["anchor"], ids=[])).get("confirmed"):
                    self._shares.save(key, row["stage"], reason_stage="confirmed")
                return {"share_status": "duplicate", "reason_only": True}
            status = self._send_reason(group, key, row["stage"], text, cancel_event)
            return {"share_status": status, "reason_only": True}

    def _video_share(self, tid, video_id, recipient, text, submit, cancel_event, share_mode, card_only=False):
        if not video_id.isascii() or not video_id.isdecimal() or (submit and not recipient):
            raise BrowserActionError("请指定当前 video_id，发送时还需 recipient 完整名称。")
        opts = dict(timeout=10, cancel_event=cancel_event)
        login_prompted = False

        def run(stage, name=recipient):
            nonlocal login_prompted
            script = share_script(video_id, name, stage)
            while True:
                state = self._run_js(tid, script, click_target=stage == "send", hover_target=stage == "hover", **opts)[1]
                if not state.get("login_required"):
                    return state
                # The login gate returns no target, so no click has occurred in this stage.
                if login_prompted:
                    raise _ActionRejected("抖音仍要求登录，已停止分享。")
                login_prompted = True
                try:
                    self._wait_for_verification(tid, "请登录当前抖音账号后交回，继续核对分享",
                                                cancel_event=cancel_event, timeout=600)
                    self._video_account(tid, cancel_event)
                    if stage == "send":
                        # The login surface returned no point. Restore the picker before the first click.
                        prepare_picker()
                except BrowserActionError as exc:
                    raise _ActionRejected(str(exc)) from exc

        def wait_for_rows():
            for delay in (300, 450, 650, 900, 1200):
                self._settle(tid, delay, **opts)
                state = run("read")
                if state.get("names") and (not recipient or state.get("count")):
                    break
            return state

        def prepare_picker():
            for delay in (0, 250, 450, 800, 1200):
                if delay:
                    self._settle(tid, delay, **opts)
                state = run("hover")
                if not state.get("pending"):
                    break
            else:
                raise BrowserActionError(f"{state['pending']}，未点击分享。不要猜按钮编号或重复提交。")
            self._settle(tid, 450, **opts)
            if "names" not in run("read"):
                run("open")
            state = wait_for_rows()
            if "names" not in state:
                self._snapshot(tid, **opts)
                raise BrowserActionError("未识别分享面板，请检查登录或弹窗，未发送。")
            if state.get("query") and state.get("query") != recipient:
                run("search", "")
                state = wait_for_rows()
            if recipient and state.get("searchable") and not state.get("count"):
                run("search")
                state = wait_for_rows()
            return state

        account = self._video_account(tid, cancel_event)
        link = share_mode == "link"
        key = (video_id, recipient, account, "link" if link else "card")
        previous = self._shares.latest(account, video_id, recipient, key[3]) if submit else None
        other = self._shares.latest(account, video_id, recipient, "card" if link else "link") if submit else None
        if previous and previous["stage"] in ("confirmed", "unconfirmed", "already"):
            return {"share_status": "duplicate", "previous": previous["stage"]}
        if other and other["stage"] in ("confirmed", "unconfirmed", "already"):
            # Only an explicit card request can follow a confirmed link. Never
            # switch formats to retry a send whose acknowledgement was lost.
            if share_mode != "card" or other["stage"] != "confirmed":
                return {"share_status": "duplicate"}
            card_only = True
        if card_only and not link:
            text = ""
        elif text:
            text = plain_review(text)
            if not text and submit:
                raise BrowserActionError("点评需要有具体文字，尚未点击分享。")
        self._share_stage("核对分享视频和抖音账号")
        initial = self._snapshot(tid, **opts)
        if initial["snapshot"].get("verification"):
            raise BrowserActionError("抖音仍在等待登录或验证，未分享。")
        if submit and (initial["snapshot"].get("feed") or {}).get("video_id") != video_id:
            url = f"https://www.douyin.com/video/{video_id}"
            # Only resume an already identified target in an agent-owned video tab.
            known = previous or other or (tid, video_id) in self._recent_videos

            def can_restore():
                tab = self._target(tid)
                return tab.owner == "ai" and tab.media and not tab.is_task and QUrl(tab.url).host() == "www.douyin.com"

            if not known or not self._call_main(can_restore, timeout=5, cancel_event=cancel_event):
                raise BrowserActionError(f"视频已切换，未发送。用 open 打开 {url} 并核对 video_id，不按标题重搜。")
            self._share_stage("按原编号重新打开要分享的视频")
            self._settle(tid, 350, navigate=lambda view: view.setUrl(QUrl(url)), timeout=25, cancel_event=cancel_event)
            for delay in (250, 500, 800, 1300, 2100, 3000):
                self._settle(tid, delay, **opts)
                data = self._snapshot(tid, **opts)["snapshot"]
                if not data.get("verification") and (data.get("feed") or {}).get("video_id") == video_id:
                    break
            else:
                raise BrowserActionError(f"未能重新核对原视频 {video_id}，未发送。")
        if self._video_account(tid, cancel_event) != account:
            raise BrowserActionError("抖音账号已变化，未分享。")
        if submit:
            self._shares.save(key, "locating", anchor="", cover="", card_message_id="",
                              reason=text if not link else "", reason_stage="pending" if text and not link else "none")
            self._share_stage("查找分享对象")
        if submit and link:
            message = (text + " " if text else "") + f"https://www.douyin.com/video/{video_id}"
            with self._share_chat(tid, recipient, message, cancel_event, required=True) as group:
                # Recheck the player after loading chat. Never send a second copy via the picker.
                run("read")
                try:
                    status = self._send_group(group, cancel_event, self._group_attempts, key,
                                              before_send=lambda: self._shares.save(key, "unconfirmed"))
                except _ActionRejected:
                    self._shares.save(key, "locating")
                    raise
                if status != "duplicate":
                    self._shares.save(key, status)
                return {"share_status": status, "link": True, "with_reason": bool(text)}
        state = prepare_picker()
        if not submit:
            return {"share_status": "preview", "targets": state.get("names", [])}
        if state.get("count") != 1:
            raise BrowserActionError("未找到唯一同名的分享对象，请核对完整名称。未发送。")
        if state.get("shared"):
            self._shares.save(key, "already")
            return {"share_status": "duplicate"}
        self._share_stage("核对收件人和分享面板")
        with ExitStack() as chats:
            group = chats.enter_context(self._share_chat(tid, recipient, text, cancel_event))
            if not group and (text or not card_only):
                raise BrowserActionError(f"无法核对「{recipient}」的会话和点评输入框，卡片与点评均未发送。")
            # Loading a conversation can dismiss the hover panel.
            if "names" not in run("read"):
                prepare_picker()
            is_group = True
            if group and group[1]:
                # Ignore messages that arrived while reopening the share picker.
                latest = group[1]("wait")
                if not latest.get("ready"):
                    raise _ActionRejected("目标会话尚未就绪，未提交分享。")
                is_group = latest.get("isGroup", is_group)
                if text and latest.get("hasDraft"):
                    raise _ActionRejected("目标会话输入框已有草稿，卡片与点评均未发送。")
                group = (group[0], group[1], latest.get("anchor", ""))
            if not text and not card_only and is_group:
                raise BrowserActionError("尚未点击分享。请用同一视频编号和群名重新调用 share，text 写一句结合视频内容的群聊点评。只有用户明确只发卡片时才用 card_only=true。")
            self._share_stage("发送原生卡片并等待回执")
            result = self._submit_share(tid, key, run, group, cancel_event)
            # Background chat tabs can miss the live event. Re-open only the
            # conversation, keeping the original pre-click anchor and account.
            receipt = result.pop("recheck", None)
            if receipt:
                self._share_stage("重新读取目标会话的卡片回执")
                self._check_cancelled(cancel_event)
                with suppress(BrowserActionError):
                    fresh = chats.enter_context(self._share_chat(tid, recipient, text, cancel_event))
                    if fresh and self._video_account(fresh[0], cancel_event) == account:
                        for delay in (0, 500, 1000):
                            if delay:
                                self._settle(fresh[0], delay, **opts)
                            evidence = fresh[1]("video", receipt)
                            if evidence.get("confirmed") or evidence.get("newCard"):
                                group = (fresh[0], fresh[1], receipt["anchor"])
                                result = self._card_result(evidence)
                                break
                            if evidence.get("count"):
                                break
                self._check_cancelled(cancel_event)
            if result.get("new_card") and result.get("card_message_id") and group and group[2]:
                # Feed slides often have no poster. Read the exact video's detail
                # before giving up on an otherwise identifiable outgoing card.
                with suppress(BrowserActionError):
                    cover = self._share_cover(group[0], video_id, cancel_event)
                    if cover:
                        evidence = group[1]("video", dict(anchor=group[2], videoId=video_id, cover=cover,
                                                          cardMessageId=result["card_message_id"]))
                        if evidence.get("confirmed"):
                            result = self._card_result(evidence)
            if result["share_status"] != "unconfirmed" or result.get("card_message_id"):
                self._shares.save(key, result["share_status"], card_message_id=result.get("card_message_id"))
            # The picker often closes before a toast is visible. A fresh card
            # without a public ID is usable only here, never as proof of delivery.
            if text and (result["share_status"] == "confirmed" or result.get("new_card")):
                try:
                    self._check_cancelled(cancel_event)
                    if self._video_account(group[0], cancel_event) != account:
                        raise BrowserActionError("抖音账号已变化，未发点评。")
                    if group[1]("existing").get("exists"):
                        if group[2] and group[1]("verify", dict(anchor=group[2], ids=[])).get("confirmed"):
                            self._shares.save(key, result["share_status"], reason_stage="confirmed")
                            status = "confirmed"
                        else:
                            status = "duplicate"
                    else:
                        status = self._send_reason(group, key, result["share_status"], text, cancel_event)
                    result["reason_result"] = {
                        "confirmed": "已在目标会话确认发出分享理由。",
                        "duplicate": "发现相同点评，本次未重复发送。",
                        "unconfirmed": "点评已尝试发送，回执未确认，不要重发。",
                    }[status]
                except BrowserActionError as exc:
                    result["reason_result"] = f"点评未确认。{exc} 请查分享进度，勿重发卡片。"
            return result

    @staticmethod
    def _card_result(evidence):
        if evidence.get("confirmed"):
            return {"share_status": "confirmed", "card_message_id": evidence.get("cardMessageId", "")}
        return {"share_status": "unconfirmed", "new_card": True,
                "card_message_id": evidence.get("cardMessageId", "")}

    def _submit_share(self, tid, key, run, group, cancel_event):
        # Do not retry a click whose acknowledgement may have been lost.
        _, read_chat, anchor = group or (None, None, "")
        self._shares.save(key, "unconfirmed", anchor=anchor)
        try:
            before = run("send")
        except _ActionRejected:
            self._shares.save(key, "locating")
            raise
        except BrowserActionError:
            return {"share_status": "unconfirmed"}
        receipt = dict(anchor=anchor, videoId=key[0], cover=before.get("cover", ""))
        if anchor and receipt["cover"]:
            self._shares.save(key, "unconfirmed", anchor=anchor, cover=receipt["cover"])
        evidence = {}
        try:
            for delay in (200, 400, 600, 900, 1200, 1600, 2000, 2600):
                self._settle(tid, delay, timeout=10, cancel_event=cancel_event)
                try:
                    state = run("read")
                except _ActionRejected:
                    # The player can advance before the chat receives the card.
                    if not read_chat or not anchor:
                        break
                    state = {}
                notice = state.get("notice")
                if notice and notice != before.get("notice"):
                    return {"share_status": "failed" if "失败" in notice else "confirmed"}
                if state.get("shared"):
                    return {"share_status": "confirmed"}
                if read_chat and anchor:
                    try:
                        current = read_chat("video", receipt)
                        if current.get("confirmed"):
                            return self._card_result(current)
                        if (current.get("newCard") and before.get("point") and current.get("cardMessageId")
                                and current["cardMessageId"] == evidence.get("cardMessageId")):
                            return self._card_result(current)
                        evidence = current
                    except BrowserActionError:
                        read_chat = None  # The picker can still acknowledge the share.
        except BrowserActionError:
            self._check_cancelled(cancel_event)
        if anchor and before.get("point"):
            if evidence.get("newCard"):
                return self._card_result(evidence)
            if not evidence.get("count"):
                return {"share_status": "unconfirmed", "recheck": receipt}
        return {"share_status": "unconfirmed"}

    def _publish_video(self, file, title, caption, ref, submit, show_window, cancel_event):
        opts = dict(timeout=10, cancel_event=cancel_event)
        if submit:
            if not ref or ref not in self._video_drafts:
                raise BrowserActionError("需要先上传并填写作品，传回该草稿的 ref 才能发布。")
            tid, title, caption, account = self._video_drafts[ref]
        else:
            if not title:
                raise BrowserActionError("请提供作品标题 title。")
            if not file:
                file = self._call_main(lambda: QFileDialog.getOpenFileName(
                    self.parent(), "选择要上传到抖音的视频", "", "视频 (*.mp4 *.mov *.m4v *.webm)"
                )[0], timeout=600, cancel_event=cancel_event)
            if not file or Path(file).suffix.lower() not in VIDEO_SUFFIXES or not Path(file).is_file():
                raise BrowserActionError("未选择有效的视频文件，未上传。")
            tid = self.ai_open(UPLOAD_URL, media=True, new_tab=True, show_window=show_window,
                               timeout=60, cancel_event=cancel_event)["tab_id"]
            self._set_media_draft(tid, True)
            account = self._video_account(tid, cancel_event)
            ref = uuid4().hex

        def run(stage):
            state = self._run_js(tid, creator_script(stage, title, caption, ref),
                                 click_target=stage == "publish", **opts)[1]
            if state.get("failure"):
                raise BrowserActionError("创作者页面提示：" + state["failure"])
            return state

        with self._operation("发布抖音作品" if submit else "准备抖音作品", cancel_event):
            if self._video_account(tid, cancel_event) != account:
                raise BrowserActionError("发布账号已变更，未提交。")
            if submit:
                if not run("check").get("ready"):
                    raise BrowserActionError("作品尚未就绪，请接管检查上传进度、封面和发布设置。")
                # Consume the handle before clicking. An interrupted response must never cause a second post.
                self._video_drafts.pop(ref)
                try:
                    if not run("publish").get("point"):
                        raise _ActionRejected("发布按钮尚未就绪，未提交。")
                except _ActionRejected:
                    self._video_drafts[ref] = (tid, title, caption, account)
                    raise
                except BrowserActionError:
                    return {"publish_status": "unconfirmed"}
                try:
                    for delay in (150, 250, 400, 600, 800, 1000, 1500, 2000, 2500):
                        self._settle(tid, delay, **opts)
                        if run("verify").get("confirmed"):
                            self._set_media_draft(tid, False)
                            return {"publish_status": "confirmed"}
                except BrowserActionError:
                    self._check_cancelled(cancel_event)
                return {"publish_status": "unconfirmed"}

            prompted = False
            for _ in range(24):
                state = run("upload")
                if state.get("ready"):
                    break
                if state.get("login") and not prompted:
                    prompted = True
                    self._wait_for_verification(tid, "请登录抖音创作者中心后交回", cancel_event=cancel_event, timeout=600)
                self._settle(tid, 500, **opts)
            else:
                raise BrowserActionError("没有找到唯一的视频上传入口，请接管检查创作者中心。未上传。")
            self._video_account(tid, cancel_event)

            def upload(rec, resolve, reject, cleanup):
                rec.view.send("creatorFile", str(file), resolve)

            if not self._await_tab(tid, upload, **opts):
                raise BrowserActionError("未能选择视频，请检查创作者页面。")
            filled = False
            for _ in range(120):
                self._settle(tid, 1000, **opts)
                state = run("check" if filled else "fill")
                if filled and state.get("ready"):
                    self._video_drafts[ref] = (tid, title, caption, account)
                    if len(self._video_drafts) > 16:
                        self._video_drafts.pop(next(iter(self._video_drafts)))
                    return {"publish_status": "draft", "ref": ref, "tab_id": tid}
                filled = filled or state.get("filled", False)
            raise BrowserActionError("上传或编辑尚未完成，请接管检查创作者页面。未点击发布。")

    def ai_video(self, action: str, *, url="", ref="", text="", submit=False, show_window=False, video_id="", recipient="",
                 file=None, title="",
                 seconds=5, frames=True, share_mode="auto", user_received=False, card_only=False,
                 watch_all=False, identify_music=False,
                 allow_localhost=False, figures_dir=None, cancel_event=None):
        if action == "share_reason":
            if not submit:
                raise BrowserActionError("单独补发分享理由需要 submit=true。")
            with self._operation("补发分享理由", cancel_event):
                return self._share_reason(video_id, recipient.strip(), text.strip(), user_received, cancel_event)
        if action == "share_status":
            with self._operation("核对分享记录", cancel_event):
                return self._share_status(video_id, recipient.strip(), share_mode, cancel_event)
        if action == "publish":
            if reason := self.video_runtime.unavailable():
                raise BrowserActionError(reason)
            return self._publish_video(file, title.strip(), text.strip(), ref, submit, show_window, cancel_event)
        if action in ("group_read", "group_send", "group_reply", "contact_read", "contact_send", "contact_reply"):
            with self._operation("操作抖音会话", cancel_event):
                return self._chat_action(action, recipient.strip(), text.strip(), ref.strip(), submit, cancel_event, frames)
        if action == "open" and url and QUrl(url).host() == "www.douyin.com":
            path = QUrl(url).path().removeprefix("/root")
            if path.startswith("/search/") and "modal_id=" not in QUrl(url).query():
                action, text = "search", path.removeprefix("/search/").rstrip("/")
        if action == "search":
            return self._search_video(text.strip(), show_window, cancel_event)
        if action == "open":
            result = self.ai_open(url or "https://www.douyin.com/?recommend=1", show_window=show_window,
                                  allow_localhost=allow_localhost, cancel_event=cancel_event,
                                  media=True, timeout=90)
            data = result["snapshot"]
            tid = result["tab_id"]
            with self._operation("等待抖音推荐加载", cancel_event):
                if url and QUrl(url).host() == "www.douyin.com":
                    path = QUrl(url).path().strip("/").split("/")
                    if len(path) == 2 and path[0] == "video" and path[1].isdecimal():
                        return self._wait_for_feed(tid, cancel_event, expected=path[1], frames=frames, opening=True)
                if data.get("feed") and (data.get("video") or {}).get("readyState", 0) >= 2:
                    return self._watch_video(result, cancel_event, frames=frames)
                if url:
                    return result
                # A first visit can redirect the recommendation URL to the featured grid.
                self._run_js(tid, """(() => {
                    if (location.hostname === 'www.douyin.com' && location.pathname === '/jingxuan') {
                        const link = [...document.querySelectorAll('a[href]')].find(a =>
                            a.innerText.trim() === '推荐' && a.origin === location.origin && a.offsetWidth);
                        link?.click();
                    }
                    return {ok:true};
                })()""", timeout=10, cancel_event=cancel_event)
                return self._wait_for_feed(tid, cancel_event, frames=frames)

        def select():
            if action in ("close", "like", "comments", "comment", "share", "watch", "open_result"):
                window = self._window
                rec = window and (window.get_tab(self._active_ai_tab_id) or window.active_tab())
                # The user may answer a recipient question after the 60 s idle
                # timeout. Never reuse the assistant's group listener as a player.
                if (action == "share" and window and video_id.isascii() and video_id.isdecimal()
                        and (not rec or not rec.media or rec.is_task or QUrl(rec.url).path().rstrip("/") == "/chat")
                        and (video_id, window.media_account("https://www.douyin.com/")[0]) in self._idle_videos):
                    return ""
                if not rec or not rec.media or rec.is_task:
                    if action in ("watch", "open_result"):
                        raise BrowserActionError("请先切到对应的抖音视频标签页。")
                    if action == "share":
                        raise BrowserActionError("请先切到要分享的抖音视频标签页。")
                    if action in ("comments", "comment"):
                        raise BrowserActionError("请先切到要评论的抖音视频标签页。")
                    if action == "like":
                        raise BrowserActionError("请先切到要点赞的抖音推荐页。")
                    raise BrowserActionError("当前目标不是可关闭的视频页。请用 browser_close 关闭网页或浏览器。")
                return rec.tab_id
            window = self.ensure_window()
            for rec in (window.get_tab(self._active_ai_tab_id), window.active_tab(), *reversed(window.list_tabs())):
                if rec is not None and rec.media and not rec.is_task and (not rec.profile_key or rec.owner == "user"):
                    if action in ("next", "previous"):
                        url = QUrl(rec.url)
                        if (url.host() != "www.douyin.com" or url.path().rstrip("/") == "/chat"
                                or rec.media_storage != window.media_account(rec.url)[0]):
                            continue
                    return rec.tab_id
            if action == "next":
                return ""
            raise BrowserActionError("请先打开视频标签页。")

        if action in ("watch", "open_result"):
            # Select and use the tab under the same lock as background listeners.
            with self._operation("操作视频标签页", cancel_event):
                tid = self._call_main(select, timeout=5, cancel_event=cancel_event)
                if action == "open_result":
                    return self._open_search_result(tid, ref, cancel_event, frames=frames)
                current = self._player_snapshot(tid, cancel_event)
                if video_id and (current["snapshot"].get("feed") or {}).get("video_id") != video_id:
                    raise BrowserActionError("当前视频已变化，请核对视频编号。")
                return self._watch_video(current, cancel_event, seconds=max(1, seconds), frames=frames,
                                         watch_all=watch_all, identify_music=identify_music)

        tid = self._call_main(select, timeout=5, cancel_event=cancel_event)
        if not tid and action == "share":
            result = self.ai_open(f"https://www.douyin.com/video/{video_id}", new_tab=True, media=True,
                                  cancel_event=cancel_event, timeout=45)
            tid = result["tab_id"]
            with self._operation("恢复刚才选择的视频", cancel_event):
                if (video_id, self._video_account(tid, cancel_event)) not in self._idle_videos:
                    raise BrowserActionError("抖音账号已变化，未分享。")
                self._wait_for_feed(tid, cancel_event, expected=video_id, frames=False, opening=True)
        if not tid and action == "next":
            return self.ai_video("open", show_window=show_window, frames=frames, cancel_event=cancel_event,
                                 allow_localhost=allow_localhost)
        args = dict(tab_id=tid, cancel_event=cancel_event)
        if action == "close":
            return self.ai_close(**args)
        if action == "takeover":
            return self.ai_request_takeover("请完成登录或验证", **args)
        if action == "screenshot":
            return self.ai_screenshot(figures_dir=figures_dir, **args)
        if action == "click":
            return self.ai_click(ref, **args)
        if action == "type":
            return self.ai_type(ref, text, submit=submit, **args)
        if action in {"scroll_down", "scroll_up"}:
            return self.ai_scroll(action.removeprefix("scroll_"), **args)
        with self._operation("操作视频标签页", cancel_event):
            if (action == "like" or (action in ("comment", "share") and submit)) and (
                    self._last_viewed == (tid, video_id, False)):
                current = self._snapshot(tid, timeout=10, cancel_event=cancel_event)
                if (current["snapshot"].get("feed") or {}).get("video_id") != video_id:
                    if action != "share":
                        raise BrowserActionError("当前视频已切换，未互动。")
                elif not (current["snapshot"].get("video") or {}).get("paused"):
                    self._watch_video(current, cancel_event, seconds=random.uniform(3, 5), frames=False)
            if action == "share":
                return self._video_share(tid, video_id, recipient.strip(), text.strip(), submit, cancel_event, share_mode, card_only)
            if action in ("comments", "comment"):
                if action == "comment" and (not video_id or not text.strip()):
                    raise BrowserActionError("发表评论需要指定当前视频的 video_id 和评论正文 text。")
                return self._video_comments(tid, video_id, text=text.strip() if action == "comment" else None,
                                            submit=submit, cancel_event=cancel_event)
            if action == "like":
                if not video_id or not video_id.isascii() or not video_id.isdecimal():
                    raise BrowserActionError("请使用当前推荐视频快照中的 video_id。")
                self._video_account(tid, cancel_event)
                _, detail = self._run_js(tid, build_video_like_js(video_id), click_target=True,
                                         timeout=10, cancel_event=cancel_event)
                if detail.get("already"):
                    result = self._snapshot(tid, timeout=10, cancel_event=cancel_event)
                    return {**result, "like_status": "already"}
                return self._wait_for_feed(tid, cancel_event, liked_id=video_id)
            if action != "snapshot":
                previous = ""
                switch_ref = None
                if action in ("next", "previous"):
                    before = self._player_snapshot(tid, cancel_event)
                    feed = before["snapshot"].get("feed") or {}
                    previous = feed.get("video_id", "")
                    switch = feed.get("controls", {}).get(action)
                    if switch:
                        switch_ref = switch.get("ref")
                        if not switch_ref:
                            raise BrowserActionError("切换按钮被遮挡或暂不可用。")
                if switch_ref:
                    self._run_js(tid, build_click_ref_js(switch_ref), timeout=5, cancel_event=cancel_event)
                else:
                    self._call_main(lambda: self._target(tid).view.send(action), timeout=5, cancel_event=cancel_event)
                if previous:
                    return self._wait_for_feed(tid, cancel_event, previous=previous, frames=frames)
                self._settle(tid, 550, timeout=15, cancel_event=cancel_event)
            result = self._snapshot(tid, timeout=15, cancel_event=cancel_event)
            data = result["snapshot"]
            current = (data.get("feed") or {}).get("video_id")
            if (action in ("snapshot", "next", "previous", "play") and current and
                    (data.get("video") or {}).get("paused") is False and
                    (not self._last_viewed or self._last_viewed[:2] != (tid, current))):
                return self._watch_video(result, cancel_event, frames=frames)
            return result

    def ai_open(self, url: str, *, new_tab: bool = False, show_window: bool = False,
                allow_localhost: bool = False, cancel_event=None, timeout: float = 25.0, media: bool = False) -> dict:
        with self._operation("打开网页", cancel_event):
            if media or media_url(url):
                if reason := self.video_runtime.unavailable():
                    raise BrowserActionError(reason)
            safe = validate_browser_url(url, allow_localhost=allow_localhost, resolve_dns=True)

            def prepare():
                window = self.ensure_window()
                preferred = window.get_tab(self._active_ai_tab_id)
                if media or media_url(safe):
                    storage, badge = window.media_account(safe)
                    if (preferred and preferred.media and not preferred.profile_key and preferred.owner == "ai"
                            and not preferred.has_media_draft
                            and QUrl(preferred.url).host() != "creator.douyin.com"
                            and not new_tab and preferred.media_storage == storage):
                        tab = preferred
                        if show_window:
                            window.activate_tab(tab.tab_id)
                    else:
                        tab = window.create_tab(owner="ai", activate=show_window, media=True, load_start_page=False,
                                                storage_root=storage, badge=badge)
                else:
                    self._ensure_ai_viewport(window)
                    tab = window.ensure_ai_tab(
                        preferred_tab_id=preferred.tab_id if preferred and preferred.owner == "ai" else "",
                        new_tab=new_tab, activate=show_window,
                    )
                self._active_ai_tab_id = tab.tab_id
                if show_window:
                    window.reveal()
                return tab.tab_id, tab.url

            tid, previous_url = self._call_main(prepare, timeout=timeout, cancel_event=cancel_event)
            self._wait_if_taken_over(cancel_event)
            partial = False
            try:
                self._settle(tid, 350, navigate=lambda view: view.setUrl(QUrl(safe)),
                             timeout=timeout, cancel_event=cancel_event)
            except _BrowserTimeout:
                # A slow subresource can keep loadFinished pending long after first paint.
                partial = True
            result = self._snapshot(tid, timeout=5 if partial else timeout, cancel_event=cancel_event,
                                    max_chars=8000, max_elements=80)
            if partial:
                data = result["snapshot"]
                current = QUrl(result["url"])
                stale = current == QUrl(previous_url) and current != QUrl(safe)
                if stale or current.scheme() not in ("http", "https") or not (data.get("text") or data.get("elements")):
                    raise _BrowserTimeout()
            return result

    def ai_snapshot(self, *, max_chars: int = 8000, max_elements: int = 80, tab_id: str = "", visual=False,
                    cancel_event=None, timeout: float = 15.0) -> dict:
        with self._operation("读取网页", cancel_event):
            result = self._snapshot(tab_id, timeout=timeout, cancel_event=cancel_event,
                                    max_chars=max_chars, max_elements=max_elements)
            data = {**result["snapshot"], "ok": True, "tab_id": result["tab_id"]}
            if visual and not data.get("verification"):
                image = self.screenshot_tab_rect(result["tab_id"], quality=72, cancel_event=cancel_event, timeout=timeout)
                data["visual"] = base64.b64encode(image).decode("ascii")
            return data

    def ai_hover(self, ref, *, tab_id="", cancel_event=None, timeout=15):
        with self._operation("悬停查看网页菜单", cancel_event):
            tid, _ = self._run_js(tab_id, build_hover_ref_js(ref), hover_target=True,
                                  timeout=timeout, cancel_event=cancel_event)
            self._settle(tid, 500, timeout=timeout, cancel_event=cancel_event)
            return self._snapshot(tid, timeout=timeout, cancel_event=cancel_event)

    def _interact(self, tab_id, js, key, delay_ms, *, timeout, cancel_event):
        opts = dict(timeout=timeout, cancel_event=cancel_event)
        track_tabs = key in ("clicked", "typed")
        if track_tabs:
            existing = self._call_main(lambda: {t.tab_id for t in self.ensure_window().list_tabs()}, **opts)
        tid, detail = self._run_js(tab_id, js, **opts)
        if delay_ms:
            self._settle(tid, delay_ms, **opts)
        result = self._snapshot(tid, **opts)
        if track_tabs:
            def opened():
                return [self._info(t) for t in self._window.list_tabs()
                        if t.tab_id not in existing and t.opener_tab_id == tid and not t.is_task]
            result["opened_tabs"] = self._call_main(opened, **opts)
        result[key] = detail
        return result

    def ai_click(self, ref: str, *, tab_id: str = "", cancel_event=None, timeout: float = 15.0) -> dict:
        with self._operation("点击网页元素", cancel_event):
            if ref.startswith("s"):
                return self._open_search_result(tab_id, ref, cancel_event)
            return self._interact(tab_id, build_click_ref_js(ref), "clicked", 450,
                                  timeout=timeout, cancel_event=cancel_event)

    def ai_type(self, ref: str, text: str, *, clear: bool = True, submit: bool = False,
                tab_id: str = "", cancel_event=None, timeout: float = 15.0) -> dict:
        with self._operation("填写网页", cancel_event):
            js = build_type_ref_js(ref, text, clear=clear, submit=submit)
            return self._interact(tab_id, js, "typed", 600 if submit else 200, timeout=timeout, cancel_event=cancel_event)

    def ai_scroll(self, direction: str = "down", amount: int = 600, *, tab_id: str = "",
                  cancel_event=None, timeout: float = 15.0) -> dict:
        with self._operation("滚动网页", cancel_event):
            return self._interact(tab_id, build_scroll_js(direction, amount), "scroll", 150,
                                  timeout=timeout, cancel_event=cancel_event)

    def ai_back(self, *, tab_id: str = "", cancel_event=None, timeout: float = 15.0) -> dict:
        with self._operation("返回上一页", cancel_event):
            def back():
                rec = self._target(tab_id)
                history = rec.view.history()
                if not history.canGoBack():
                    raise BrowserActionError("当前标签页没有上一页。若刚打开了新标签页，请切换回原标签页。")
                if rec.media:
                    rec.view.back()
                    return rec.tab_id, None
                # Toolbar back can skip pushState entries created by scripted clicks.
                index = history.currentItemIndex()
                history.goToItem(history.backItem())
                return rec.tab_id, index

            tid, index = self._call_main(back, timeout=timeout, cancel_event=cancel_event)
            self._settle(tid, 450, timeout=timeout, cancel_event=cancel_event)
            if index is not None:
                current = self._call_main(lambda: self._target(tid).view.history().currentItemIndex(),
                                          timeout=timeout, cancel_event=cancel_event)
                if current >= index:
                    raise BrowserActionError("未确认已返回上一页，请读取当前快照核对。")
            return self._snapshot(tid, timeout=timeout, cancel_event=cancel_event)

    def ai_tabs(self, *, cancel_event=None, timeout: float = 10.0) -> dict:
        def collect():
            window = self._window
            if window is None:
                return {"ok": True, "visible": False, "active_tab_id": "", "ai_tab_id": "", "tabs": []}
            active = window.active_tab()
            tabs = [
                {"tab_id": t.tab_id, "owner": t.owner, "title": t.title, "url": t.url,
                 "loading": t.loading, "active": t is active, "media": t.media, "task": t.is_task}
                for t in window.list_tabs()
            ]
            ai_id = self._active_ai_tab_id if window.get_tab(self._active_ai_tab_id) else ""
            return {"ok": True, "visible": window.is_user_visible(), "active_tab_id": active.tab_id if active else "",
                    "ai_tab_id": ai_id, "tabs": tabs}

        with self._operation("查看标签页", cancel_event):
            return self._call_main(collect, timeout=timeout, cancel_event=cancel_event)

    def close_from_user(self, *, cancel_event=None) -> str:
        """A direct user command can end a pending handoff without waiting for AI to resume."""
        self._check_cancelled(cancel_event, ai=False)
        with self._lock:
            if self._user_takeover or self._awaiting_takeover:
                self._ai_cancelled = self._ai_busy
                self._end_takeover()
        return self.ai_close(cancel_event=cancel_event)["message"]

    def ai_close(self, tab_id: str = "", *, cancel_event=None, timeout: float = 10.0) -> dict:
        """Close one exact tab, or the shared browser while keeping independent tasks alive."""
        def close():
            window = self._window
            tabs = window.list_tabs() if window else []
            if tab_id != "":
                target = window.get_tab(tab_id) if window else None
                if target is None:
                    raise BrowserActionError("未找到指定标签页，请用 browser_tabs 查看现有标签页。")
                if target.is_task:
                    raise BrowserActionError("这是独立任务标签页，请在智能助理中停止对应任务。")
                targets = [target]
            else:
                targets = [t for t in tabs if not t.is_task]

            # Hide first so closing the last visible tab cannot create a new home tab.
            hide = not tab_id or len(tabs) == 1
            was_visible = bool(window and window.is_user_visible())
            if was_visible and hide:
                window.hide()
            for tab in targets:
                window.close_tab(tab.tab_id)
            remaining = window.list_tabs() if window else []
            remaining_ids = {t.tab_id for t in remaining}
            if self._active_ai_tab_id not in remaining_ids:
                self._active_ai_tab_id = ""
            if window and hide:
                if any(t.is_task and not t.media for t in remaining):
                    window.ensure_silent_ready()
                elif all(t.media for t in remaining):
                    window.exit_silent_mode()
            visible = bool(window and window.is_user_visible())
            tasks = sum(t.is_task for t in remaining)
            closed = [t.tab_id for t in targets if t.tab_id not in remaining_ids]
            incomplete = len(closed) != len(targets) or (not tab_id and len(remaining) != tasks)
            if incomplete or (hide and visible):
                status = "仍可见" if visible else "不可见"
                raise BrowserActionError(f"关闭未完成，窗口{status}，剩余 {len(remaining)} 个标签页。")
            if tab_id:
                message = f"已关闭标签页 {tab_id}。" + ("浏览器窗口已关闭。" if hide else "")
            elif closed:
                message = f"已关闭内置浏览器窗口和 {len(closed)} 个标签页。"
            elif was_visible:
                message = "已关闭内置浏览器窗口。"
            else:
                message = "内置浏览器窗口当前未打开。"
            if tasks:
                message += f"已保留 {tasks} 个后台任务标签页。"
            return {"ok": True, "message": message, "closed_tab_ids": closed, "visible": visible,
                    "remaining_count": len(remaining), "task_count": tasks}

        with self._operation("关闭标签页" if tab_id else "关闭浏览器", cancel_event):
            return self._call_main(close, timeout=timeout, cancel_event=cancel_event)

    def ai_switch_tab(self, tab_id: str, *, show_window: bool = False, cancel_event=None,
                      timeout: float = 10.0) -> dict:
        def switch():
            if not tab_id:
                raise BrowserActionError("请指定标签页编号。")
            rec = self._target(tab_id)
            if show_window:
                window = self.ensure_window()
                window.activate_tab(tab_id)
                window.reveal()
            return self._info(rec)

        with self._operation("切换标签页", cancel_event):
            info = self._call_main(switch, timeout=timeout, cancel_event=cancel_event)
            if not info["url"]:
                return info
            return self._snapshot(tab_id, timeout=timeout, cancel_event=cancel_event)

    def ai_screenshot(self, *, figures_dir: Path | None = None, tab_id: str = "",
                      cancel_event=None, timeout: float = 15.0) -> dict:
        def grab(resolve, reject):
            rec = self._target(tab_id)
            view = rec.view
            directory = Path(figures_dir) if figures_dir else self._root / "figures"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"browser-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.png"
            if rec.media:
                def save(data):
                    try:
                        if not data:
                            raise BrowserActionError("无法保存网页截图。")
                        path.write_bytes(data)
                        resolve({**self._info(rec), "path": str(path)})
                    except Exception as exc:
                        reject(exc)
                view.capture(save)
                return
            if not view.isVisible():
                view.resize(max(800, view.width()), max(600, view.height()))
            pixmap = view.grab()
            if pixmap.isNull() or not pixmap.save(str(path), "PNG"):
                raise BrowserActionError("无法保存网页截图。")
            resolve({**self._info(rec), "path": str(path)})

        with self._operation("截取网页", cancel_event):
            return self._call_main_async(grab, timeout=timeout, cancel_event=cancel_event)

    def _wait_for_verification(self, tab_id, reason, *, cancel_event, timeout):
        def request():
            window = self.ensure_window()
            rec = self._target(tab_id)
            visible = window.is_user_visible() if hasattr(window, "is_user_visible") else window.isVisible()
            with self._lock:
                self._awaiting_takeover = True
                self._return_to_background = not visible
                self._takeover_reason = reason
                self._takeover_resume_event.clear()
            if visible:
                window.activate_tab(rec.tab_id)
                window.reveal()
            self._refresh_banner()
            return rec.tab_id

        tid = self._call_main(request, timeout=timeout, cancel_event=cancel_event)
        self._wait_event(self._takeover_resume_event, cancel_event, timeout=timeout, interval=0.1)
        return tid

    def ai_request_takeover(self, reason: str, *, tab_id: str = "", cancel_event=None,
                            timeout: float = 600.0) -> dict:
        with self._operation("等待你接管浏览器", cancel_event):
            tid = self._wait_for_verification(tab_id, reason, cancel_event=cancel_event, timeout=timeout)
            result = self._snapshot(tid, timeout=15, cancel_event=cancel_event, max_chars=8000, max_elements=80,
                                    check_verification=False)
            return {**result, "resumed": True}


class BrowserBridge(QObject):
    """QWebChannel facade registered as ``browser``."""

    changed = Signal(str)
    previewReady = Signal(int, str, str)
    videoRuntimeChanged = Signal(str)

    def __init__(self, controller: BrowserController, parent=None):
        super().__init__(parent)
        self._controller = controller
        controller.stateChanged.connect(self.changed)
        controller.video_runtime.changed.connect(self._video_status)

    def _video_status(self):
        self.videoRuntimeChanged.emit(self.videoRuntimeState())

    @Slot(result=str)
    def videoRuntimeState(self):
        return json.dumps(self._controller.video_runtime.state(), ensure_ascii=False)

    @Slot()
    def installVideoRuntime(self):
        self._controller.video_runtime.install()

    @Slot()
    def importVideoRuntime(self):
        self._controller.video_runtime.import_archive(QApplication.activeWindow())

    @Slot()
    def uninstallVideoRuntime(self):
        window = self._controller._window
        engine = window.media_engine if window else None
        self._controller.video_runtime.uninstall(bool(engine and (engine.views or engine.process)))

    @Slot(bool)
    def setVideoEnabled(self, enabled):
        self._controller.video_runtime.set_enabled(enabled)

    @Slot(result=str)
    def state(self) -> str:
        return json.dumps(self._controller.snapshot_state(), ensure_ascii=False)

    @Slot(int)
    def requestPreview(self, request_id):
        controller = self._controller
        window = controller._window
        rec = None
        if window:
            if not window.is_user_visible() or controller._awaiting_takeover:
                rec = window.get_tab(controller._active_ai_tab_id)
            rec = rec or window.active_tab()
        if not rec or rec.closed:
            self.previewReady.emit(request_id, "", "")
            return

        def deliver(jpeg):
            if isValid(self):
                self.previewReady.emit(request_id, jpeg if jpeg and not rec.closed else "", rec.title)

        if rec.media:
            rec.view.request_preview(deliver)
            return

        def grab():
            if rec.closed or not isValid(rec.view) or not isValid(window):
                deliver(None)
                return
            pixmap = rec.view.grab().scaledToWidth(640, Qt.TransformationMode.SmoothTransformation)
            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            ok = not pixmap.isNull() and pixmap.save(buffer, "JPEG", 78)
            buffer.close()
            if not controller._ai_busy and not any(tab.profile_key and not tab.media for tab in window.list_tabs()):
                window.exit_silent_mode()
            deliver(bytes(data.toBase64()).decode("ascii") if ok else None)

        window.wake_tab(rec)
        window.ensure_silent_ready()
        if not window.is_user_visible():
            window.activate_tab(rec.tab_id)
        window.schedule_idle_freeze()
        QTimer.singleShot(200, self, grab)

    def _perform(self, action, *args):
        try:
            ok = action(*args) is not False
            result = {"ok": ok, **self._controller.snapshot_state()}
            if not ok:
                result["error"] = "网页地址无效或已被拦截。"
        except (BrowserActionError, BrowserSecurityError, OSError) as exc:
            result = {"ok": False, "error": str(exc)}
        return json.dumps(result, ensure_ascii=False)

    @Slot(result=str)
    def openWindow(self) -> str:
        return self._perform(self._controller.show_window)

    @Slot(str, result=str)
    def openUrl(self, url: str) -> str:
        return self._perform(self._controller.open_url, url)

    @Slot(result=str)
    def takeOver(self) -> str:
        return self._perform(self._controller.request_takeover_from_user)

    @Slot(result=str)
    def resumeAi(self) -> str:
        return self._perform(self._controller.resume_from_user)

    @Slot(result=str)
    def cancelAi(self) -> str:
        return self._perform(self._controller.cancel_ai_from_user)

    @Slot(result=str)
    def clearData(self) -> str:
        return self._perform(self._controller.clear_data)
