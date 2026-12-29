"""On-demand Windows video engine. One private connection per browser process."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
from zipfile import ZipFile

from PySide6.QtCore import QEventLoop, QObject, QProcess, QProcessEnvironment, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QWindow
from PySide6.QtNetwork import QHostAddress, QTcpServer
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
from shiboken6 import isValid

from fireflyccw import updater

if os.name == "nt":
    from ctypes.wintypes import HWND

    _user32 = ctypes.WinDLL("user32")
    _user32.GetForegroundWindow.restype = HWND
    _user32.GetFocus.restype = HWND
    _user32.IsChild.argtypes = (HWND, HWND)
    _user32.SetFocus.argtypes = (HWND,)
    _user32.SetFocus.restype = HWND

_VERSION = "44.7.0"
_ARCHIVE = f"electron-v{_VERSION}-win32-x64.zip"
_MIRROR_URL = f"https://npmmirror.com/mirrors/electron/{_VERSION}/{_ARCHIVE}"
_SHA256 = "eee30dc8fa1f5ea95490e59f44e46ea68dd24c6e93d22facf70fe5c2d4c2665c"


def runtime_exe():
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        return None
    return Path(os.environ["LOCALAPPDATA"]) / "FireFlyCCW" / "video" / _VERSION / "electron.exe"


def _runtime_archive(folder, progress, offline):
    if offline is not None:
        return offline
    cache = Path(os.environ["LOCALAPPDATA"]) / "electron/Cache"
    for cached in cache.glob("*/" + _ARCHIVE):
        try:
            if updater.sha256_file(cached) == _SHA256:
                return cached
        except OSError:
            continue
    try:
        return updater._download(
            f"https://github.com/electron/electron/releases/download/v{_VERSION}/{_ARCHIVE}",
            folder / _ARCHIVE, sha256=_SHA256, stage="downloading", timeout=15,
            mirrors=(
                _MIRROR_URL,
                f"https://mirrors.huaweicloud.com/electron/{_VERSION}/{_ARCHIVE}",
            ),
            progress=lambda stage, percent, text: progress(text.replace(_ARCHIVE, "视频内核")),
        )
    except updater.UpdateError as exc:
        reason = "下载文件校验失败" if "SHA-256" in str(exc) else "多个下载源均未成功"
        raise RuntimeError(f"{reason}，可重试或离线导入 {_ARCHIVE}。") from exc


def _install_runtime(progress, offline=None):
    exe = runtime_exe()
    if not exe:
        raise RuntimeError("视频内核当前仅适配 Windows x64。")
    target, base = exe.parent, exe.parent.parent
    if exe.is_file():
        return exe
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as folder:
        stage = Path(folder) / "engine"
        archive = _runtime_archive(Path(folder), progress, offline)
        progress("正在校验安装包…")
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != _SHA256:
                raise RuntimeError(f"文件校验失败，请使用完整的 {_ARCHIVE}。")
            progress("正在解压视频内核…")
            with ZipFile(stream) as package:
                for name in package.namelist():
                    if name.startswith("locales/") and name not in {
                        "locales/en-US.pak", "locales/zh-CN.pak", "locales/zh-TW.pak"
                    }:
                        continue
                    package.extract(name, stage)
        try:
            stage.rename(target)
        except FileExistsError:
            if not exe.is_file():
                raise
    return exe


class VideoRuntime(QObject):
    """Only an explicit GUI action may start an installation."""

    changed = Signal()
    _progress = Signal(str)
    _finished = Signal(str)

    def __init__(self, root, parent):
        super().__init__(parent)
        self.settings = QSettings(str(root / "preferences.ini"), QSettings.Format.IniFormat)
        self.enabled = self.settings.value("video_enabled", True, type=bool)
        self.installing = False
        self.removing = False
        self.message = ""
        self._progress.connect(self._status)
        self._finished.connect(self._done)

    def state(self):
        exe = runtime_exe()
        return dict(supported=bool(exe), installed=bool(exe and exe.is_file()), enabled=self.enabled,
                    installing=self.installing, removing=self.removing, message=self.message,
                    archive=_ARCHIVE, url=_MIRROR_URL)

    def unavailable(self):
        state = self.state()
        if not state["supported"]:
            return "视频内核当前仅适配 Windows x64。"
        if self.installing:
            return "视频内核正在卸载，请稍后重试。" if self.removing else "视频内核正在安装，请稍后重试。"
        if not self.enabled or not state["installed"]:
            action = "启用" if state["installed"] else "安装"
            return f"视频内核未{action}，请在「设置 → 常规 → 组件管理」中{action}后重试。"
        return ""

    def _status(self, text):
        self.message = text
        self.changed.emit()

    def _done(self, error):
        self.installing = self.removing = False
        self._status(error)

    def set_enabled(self, enabled):
        if self.installing:
            return
        self.settings.setValue("video_enabled", enabled)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self._status("无法保存视频内核设置。")
            return
        self.enabled = enabled
        self._status("")

    def uninstall(self, in_use):
        exe = runtime_exe()
        if self.installing or not exe or not exe.is_file():
            return
        if in_use:
            self._status("请先关闭所有视频标签页，再卸载视频内核。")
            return
        self.installing = self.removing = True
        self._status("正在卸载视频内核…")

        def remove():
            try:
                # Only the private versioned runtime, never the browser profile or download cache.
                target = exe.parent
                expected = Path(os.environ["LOCALAPPDATA"]).resolve() / "FireFlyCCW/video" / _VERSION
                if (target.resolve() != expected or (target / "version").read_text().strip() != _VERSION):
                    raise ValueError("视频内核目录或版本不匹配。")
                with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
                    target.rename(Path(scratch) / "engine")
                message = "视频内核已卸载，浏览器数据已保留。"
            except (ValueError, OSError) as exc:
                message = f"卸载失败，请关闭视频后重试。{exc}"
            try:
                self._finished.emit(message)
            except RuntimeError:
                pass

        threading.Thread(target=remove, daemon=True, name="video-remove").start()

    def import_archive(self, parent):
        if self.installing or self.state()["installed"]:
            return False
        file, _ = QFileDialog.getOpenFileName(
            parent, f"选择视频内核 {_ARCHIVE}", "", "Electron 压缩包 (*.zip)"
        )
        if not file:
            return False
        self.install(Path(file))
        return True

    def install(self, offline=None):
        if self.installing or not runtime_exe():
            return
        if not self.enabled:
            self.set_enabled(True)
            if not self.enabled:
                return
        if self.state()["installed"]:
            self._status("")
            return
        self.installing = True
        self._status("正在准备安装包…")
        threading.Thread(target=self._worker, args=(offline,), daemon=True, name="video-install").start()

    def _worker(self, offline):
        try:
            if offline is None:
                _install_runtime(self._progress.emit)
            else:
                _install_runtime(self._progress.emit, offline)
            message = ""
        except Exception as exc:
            message = f"安装失败，请重试。{exc}"
        try:
            self._finished.emit(message)
        except RuntimeError:
            pass  # The application closed during the download.


class MediaEngine(QObject):
    """A single on-demand renderer process shared by media tabs in the Qt window."""

    IDLE_SHUTDOWN_MS = 90_000

    def __init__(self, root, parent, runtime=None):
        super().__init__(parent)
        self.runtime = runtime or VideoRuntime(root, self)
        self.profile = (root / "video-profile").resolve()
        self.download_folder = ""
        self.views = {}
        self.process = None
        self.channel = None
        self.server = QTcpServer(self)
        self.server.newConnection.connect(self._accept)
        self.deadline = QTimer(self, singleShot=True)
        self.deadline.timeout.connect(lambda: self._fail("视频内核启动超时。"))
        self.idle_timer = QTimer(self, singleShot=True)
        self.idle_timer.timeout.connect(self._idle_shutdown)

    def set_download_folder(self, folder):
        self.download_folder = folder
        self.send("", "downloadFolder", folder)

    def add(self, view):
        self.idle_timer.stop()
        if self.runtime.unavailable():
            return
        self.views[view.tab] = view
        if self.channel:
            view.start()
        elif not self.process:
            self._launch(runtime_exe())

    def _launch(self, exe):
        if not self.views:
            return
        if not self.server.listen(QHostAddress.SpecialAddress.LocalHost, 0):
            self._fail(self.server.errorString())
            return
        self.token = secrets.token_hex(32)
        env = QProcessEnvironment()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "SYSTEMROOT", "WINDIR",
                    "TEMP", "TMP", "PATH", "COMSPEC", "PROGRAMDATA", "USERNAME"):
            if key in os.environ:
                env.insert(key, os.environ[key])
        env.insert("FF_VIDEO_TOKEN", self.token)
        proc = self.process = QProcess(self)
        proc.setWorkingDirectory(str(exe.parent))
        proc.setProcessEnvironment(env)
        proc.setStandardOutputFile(QProcess.nullDevice())
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.finished.connect(
            lambda: self._fail("视频内核已退出，请刷新重试。")
            if isValid(self) and proc is self.process else None
        )
        self.deadline.start(15000)
        proc.start(str(exe), [str(Path(__file__).with_name("video.cjs").resolve()),
                             str(self.server.serverPort()), str(self.profile)])

    def _accept(self):
        channel = self.server.nextPendingConnection()
        def disconnected():
            if isValid(self) and self.channel is channel:
                self.channel = None
            if isValid(channel):
                try:
                    channel.deleteLater()
                except RuntimeError:
                    pass
        channel.disconnected.connect(disconnected)
        channel.readyRead.connect(lambda: self._receive(channel) if isValid(self) and isValid(channel) else None)

    def _receive(self, channel):
        while channel.canReadLine():
            try:
                msg = json.loads(bytes(channel.readLine()))
            except ValueError:
                channel.abort()
                return
            if not isinstance(msg, dict):
                channel.abort()
                return
            if channel is not self.channel:
                if self.channel or msg.get("token") != self.token:
                    channel.abort()
                    return
                self.channel = channel
                self.send("", "downloadFolder", self.download_folder)
                self.server.close()
                self.deadline.stop()
                for view in self.views.values():
                    view.start()
                continue
            view = self.views.get(msg.get("tab"))
            if view is not None:
                view.receive(msg)

    def send(self, tab, action, value=None, request=None):
        if self.channel:
            packet = dict(tab=tab, action=action, value=value, id=request)
            self.channel.write((json.dumps(packet) + "\n").encode())

    def remove(self, tab):
        self.views.pop(tab, None)
        self.send(tab, "close")
        if not self.views:
            self.idle_timer.start(self.IDLE_SHUTDOWN_MS)

    def _idle_shutdown(self):
        if not self.views:
            self.shutdown()

    def _fail(self, message):
        self.shutdown()
        for view in list(self.views.values()):
            view.fail(message)

    def shutdown(self):
        for timer in (getattr(self, "idle_timer", None), getattr(self, "deadline", None)):
            if timer is not None and isValid(timer):
                try:
                    timer.stop()
                except RuntimeError:
                    pass
        server = getattr(self, "server", None)
        if server is not None and isValid(server):
            try:
                server.close()
            except RuntimeError:
                pass
        channel, self.channel = getattr(self, "channel", None), None
        if channel is not None and isValid(channel):
            try:
                packet = dict(tab="", action="shutdown", value=None, id=None)
                channel.write((json.dumps(packet) + "\n").encode())
                channel.flush()
            except RuntimeError:
                pass
            try:
                channel.readyRead.disconnect()
            except (RuntimeError, TypeError):
                pass
            try:
                channel.disconnected.disconnect()
            except (RuntimeError, TypeError):
                pass
            try:
                channel.close()
                channel.deleteLater()
            except RuntimeError:
                pass
        proc, self.process = getattr(self, "process", None), None
        if proc is not None and isValid(proc):
            try:
                proc.finished.disconnect()
            except (RuntimeError, TypeError):
                pass
            # Closing a native child HWND requires its Qt parent to dispatch messages.
            loop = QEventLoop()
            timer = QTimer(loop, singleShot=True)
            timer.timeout.connect(loop.quit)
            proc.finished.connect(loop.quit)
            timer.start(2500)
            if proc.state() != QProcess.ProcessState.NotRunning:
                loop.exec()
            if isValid(proc) and proc.state() != QProcess.ProcessState.NotRunning:
                proc.kill()
                proc.waitForFinished(500)
            if isValid(proc):
                proc.deleteLater()


class MediaView(QWidget):
    """Expose the browser tab operations on an embedded Chromium child window."""

    titleChanged = Signal(str)
    urlChanged = Signal(QUrl)
    loadStarted = Signal()
    loadProgress = Signal(int)
    loadFinished = Signal(bool)
    navigationChanged = Signal()
    popup = Signal(str)
    shortcut = Signal(str)

    def __init__(self, engine, tab, parent, storage_root=None, *, automated=False):
        super().__init__(parent)
        self.engine, self.tab = engine, tab
        self.storage = str(Path(storage_root).resolve()) if storage_root else None
        self.automated = automated
        self.started = False
        self.container = None
        self.hwnd = None
        self.target = ""
        self.state = {}
        self.callbacks = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel("正在加载视频内核…")
        self.label.setObjectName("mediaStatus")
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        layout.addWidget(self.label, 1, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        self.options = QWidget()
        buttons = QHBoxLayout(self.options)
        self.install_button = QPushButton("安装并打开")
        self.install_button.setObjectName("mediaInstall")
        self.external_button = QPushButton("用系统浏览器打开")
        self.external_button.setObjectName("mediaExternal")
        buttons.addWidget(self.install_button)
        self.offline_button = QPushButton("离线导入")
        self.offline_button.setToolTip(f"选择 {_ARCHIVE}，无需解压")
        self.offline_button.clicked.connect(self._import_and_open)
        buttons.addWidget(self.offline_button)
        buttons.addWidget(self.external_button)
        layout.addWidget(self.options, 1, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.install_button.clicked.connect(self._install_and_open)
        self.external_button.clicked.connect(self._open_external)
        self.waiting_for_install = False
        engine.runtime.changed.connect(self._runtime_changed)
        self._runtime_changed()

    def _open_external(self):
        url = QUrl(self.target)
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)

    def _install_and_open(self):
        self.waiting_for_install = True
        self.engine.runtime.install()

    def _import_and_open(self):
        self.waiting_for_install = self.engine.runtime.import_archive(self)

    def _runtime_changed(self):
        if self.tab in self.engine.views:
            return
        runtime = self.engine.runtime
        state = runtime.state()
        reason = runtime.unavailable()
        if not reason and (not self.target or self.waiting_for_install):
            self.options.hide()
            self.label.setText("正在加载视频内核…")
            self.engine.add(self)
            return
        self.options.show()
        self.install_button.setVisible(state["supported"])
        self.install_button.setEnabled(not runtime.installing)
        self.offline_button.setVisible(state["supported"] and not state["installed"])
        self.offline_button.setEnabled(not runtime.installing)
        action = "打开视频" if runtime.enabled else "启用并打开"
        if not state["installed"]:
            action = "安装并打开" if runtime.enabled else "启用并安装"
        self.install_button.setText(action)
        text = runtime.message or reason or "视频内核已就绪。"
        if runtime.installing:
            self.install_button.setText("卸载中…" if runtime.removing else "安装中…")
        elif runtime.message:
            self.waiting_for_install = False
        if state["supported"] and not state["installed"] and not runtime.installing:
            text = (runtime.message or "此页面需要可选的视频内核。") + "\n下载约 151 MiB，安装后占用约 321 MiB。"
        self.label.setText(text)
        self.titleChanged.emit("视频内核")

    def start(self):
        self.engine.send(self.tab, "create", dict(storage=self.storage, automated=self.automated))
        self.started = True
        self._show_page()
        if self.target:
            self.send("open", self.target)

    def _show_page(self):
        # An offscreen Qt viewport for another tab must not mount this page.
        if self.started and self.isVisible() and self.window().is_user_visible():
            self.send("attached" if self.container else "mount")

    def receive(self, msg):
        if "hwnd" in msg:
            window = QWindow.fromWinId(msg["hwnd"])
            if not window:
                self.fail("无法嵌入视频页面。")
                return
            self.hwnd = msg["hwnd"]
            self.container = QWidget.createWindowContainer(window, self)
            self.layout().addWidget(self.container)
            self.label.hide()
            self._show_page()
        elif msg.get("focus"):
            self.set_keyboard_focus(True)
        elif "state" in msg:
            old, self.state = self.state, msg["state"]
            self.target = self.state["url"] or self.target
            if self.state["url"] != old.get("url"):
                self.urlChanged.emit(QUrl(self.state["url"]))
            if self.state["title"] != old.get("title"):
                self.titleChanged.emit(self.state["title"] or "视频")
            self.navigationChanged.emit()
        elif msg.get("id"):
            callback = self.callbacks.pop(msg["id"], None)
            if callback:
                callback(msg.get("result"))
        elif "started" in msg:
            self.loadStarted.emit()
        elif "finished" in msg:
            self.loadFinished.emit(msg["finished"])
        elif "popup" in msg:
            self.popup.emit(msg["popup"])
        elif "shortcut" in msg:
            self.shortcut.emit(msg["shortcut"])

    def set_keyboard_focus(self, focused: bool) -> None:
        if not self.hwnd or (focused and not self.isVisible()):
            return
        # Qt may recreate the top-level HWND when switching tabs. Ignore late
        # notifications from hidden windows or a child that has been detached.
        parent = int(self.window().winId())
        if _user32.GetForegroundWindow() != parent or not _user32.IsChild(parent, self.hwnd):
            return
        if focused != (_user32.GetFocus() == self.hwnd):
            _user32.SetFocus(self.hwnd if focused else parent)

    def hideEvent(self, event):
        self.set_keyboard_focus(False)
        if self.automated and self.container:
            self.send("background")
        super().hideEvent(event)

    def fail(self, message):
        self.started = False
        self.hwnd = None
        if self.container:
            self.container.hide()
            self.container.deleteLater()
            self.container = None
        self.callbacks.clear()
        self.label.setText(message)
        self.label.show()
        self.loadFinished.emit(False)

    def showEvent(self, event):
        super().showEvent(event)
        self._show_page()

    def send(self, action, value=None, callback=None, *, timeout_ms=None):
        request = None
        if callback:
            if getattr(self.engine, "channel", None) is None:
                QTimer.singleShot(0, self, lambda: callback(None))
                return
            request = secrets.token_hex(8)
            self.callbacks[request] = callback
            effective_timeout = timeout_ms if timeout_ms is not None else 60_000
            if effective_timeout:
                def expire():
                    pending = self.callbacks.pop(request, None)
                    if pending:
                        pending(None)
                QTimer.singleShot(effective_timeout, self, expire)
        self.engine.send(self.tab, action, value, request)

    def setUrl(self, url):
        self.target = url.toString()
        if self.started:
            self.send("open", self.target)
        elif self.tab not in self.engine.views:
            self.urlChanged.emit(url)
            self._runtime_changed()
        else:
            self.loadStarted.emit()

    def runJavaScript(self, script, callback=None):
        self.send("script", script, callback)

    def capture(self, callback, **options):
        self.send("capture", options, callback=lambda data: callback(base64.b64decode(data or "")))

    def request_preview(self, callback):
        if not self.started:
            callback(None)
            return
        self.send("capture", dict(preview=True, fmt="JPEG", quality=78), callback, timeout_ms=3000)

    def history(self):
        return self

    def canGoBack(self):
        return self.state.get("back", False)

    def canGoForward(self):
        return self.state.get("forward", False)

    def back(self):
        self.send("back")

    def forward(self):
        self.send("forward")

    def reload(self):
        if self.started:
            self.send("reload")
        elif self.tab not in self.engine.views:
            self._runtime_changed()
        else:
            self.loadStarted.emit()
            self.engine.add(self)

    def stop(self):
        self.send("stop")

    def dispose(self):
        self.hide()
        self.callbacks.clear()
        self.engine.runtime.changed.disconnect(self._runtime_changed)
        if self.tab in self.engine.views:
            self.engine.remove(self.tab)
        self.deleteLater()
