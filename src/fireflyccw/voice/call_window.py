"""Dedicated floating QWebEngineView window for real-time voice calls with Firefly."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QVBoxLayout, QWidget

from fireflyccw.voice.call import VoiceCallController

_AVATAR_ICO = Path(__file__).resolve().parent.parent / "conversation" / "web" / "assets" / "firefly_avatar.ico"


class _CallPage(QWebEnginePage):
    """Restrict microphone permission auto-grant strictly to our local call origin."""

    def __init__(self, expected_origin_getter, parent=None):
        super().__init__(parent)
        self._expected_origin_getter = expected_origin_getter
        settings = self.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, False)
        if hasattr(self, "permissionRequested"):
            self.permissionRequested.connect(self._on_qt68_permission_requested)
        else:
            self.featurePermissionRequested.connect(self._on_permission_requested)

    def _on_qt68_permission_requested(self, permission) -> None:
        expected = self._expected_origin_getter()
        origin = permission.origin().toString().rstrip("/")
        if expected and origin == expected and "MediaAudioCapture" in str(permission.permissionType()):
            permission.grant()
        else:
            permission.deny()

    def _on_permission_requested(self, security_origin: QUrl, feature: QWebEnginePage.Feature) -> None:
        expected = self._expected_origin_getter()
        origin = security_origin.toString().rstrip("/")
        if expected and origin == expected and feature == QWebEnginePage.Feature.MediaAudioCapture:
            self.setFeaturePermission(
                security_origin,
                feature,
                QWebEnginePage.PermissionPolicy.PermissionGrantedByUser,
            )
            return
        self.setFeaturePermission(
            security_origin,
            feature,
            QWebEnginePage.PermissionPolicy.PermissionDeniedByUser,
        )

    def acceptNavigationRequest(self, url: QUrl, nav_type, is_main_frame: bool) -> bool:
        if not is_main_frame:
            return False
        expected = self._expected_origin_getter()
        parsed = urlsplit(url.toString())
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
        return bool(expected and origin == expected)


class VoiceCallWindow(QWidget):
    """Standalone, pinnable Voice Call window hosting the WebRTC-AEC3 Call UI."""

    def __init__(self, controller: VoiceCallController, parent: QWidget | None = None):
        super().__init__(parent, Qt.WindowType.Window)
        self.controller = controller
        self._pinned = True
        self.setWindowTitle("流萤 · 语音通话")
        if _AVATAR_ICO.is_file():
            self.setWindowIcon(QIcon(str(_AVATAR_ICO)))
        self.resize(420, 650)
        self.setMinimumSize(360, 520)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._pinned)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.view = QWebEngineView(self)
        self.page = _CallPage(lambda: self.controller.origin, self.view)
        self.page.setBackgroundColor(QColor("#0d131a"))
        self.view.setPage(self.page)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        layout.addWidget(self.view)

        self.controller.hangupRequested.connect(self.end_and_close)
        self.controller.pinChanged.connect(self.set_pinned)

    def set_pinned(self, pinned: bool) -> None:
        pinned = bool(pinned)
        if pinned == self._pinned:
            return
        self._pinned = pinned
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._pinned)
        if was_visible:
            self.show()
            self.raise_()

    def open_call(self) -> None:
        url = self.controller.start_call()
        if self.view.url().toString() != url:
            self.view.load(QUrl(url))
        self.show()
        self.raise_()
        self.activateWindow()

    def end_and_close(self) -> None:
        self.controller.end_call()
        self.view.setUrl(QUrl("about:blank"))
        self.hide()

    def closeEvent(self, event) -> None:
        self.controller.end_call()
        self.view.setUrl(QUrl("about:blank"))
        event.accept()
