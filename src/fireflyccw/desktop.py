"""Small Live2D desktop host, independent of Agent and memory execution."""

from __future__ import annotations

import gc
import html
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

if sys.platform == "win32":
    import ctypes.wintypes
else:
    ctypes = None

COMPANION_VOICE_SYNC_TIMEOUT_MS = 3500

_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_SHOWWINDOW = 0x0040
_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000
_OVERLAY_HOTKEY_ID = 0x4646


def _configure_win32_fn(fn, argtypes, restype) -> None:
    if hasattr(fn, "argtypes"):
        try:
            fn.argtypes = argtypes
            fn.restype = restype
        except (TypeError, AttributeError):
            pass


def _clamp_overlay_opacity(value, default: int = 100) -> int:
    try:
        if isinstance(value, bool):
            return default
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(MIN_OVERLAY_OPACITY, min(MAX_OVERLAY_OPACITY, parsed))


def _apply_click_through_win32(widget, enabled: bool) -> None:
    """Toggle Win32 WS_EX_TRANSPARENT so mouse events pass through to games underneath."""
    if sys.platform != "win32" or ctypes is None or widget is None:
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        get_long = user32.GetWindowLongW
        set_long = user32.SetWindowLongW
        set_pos = user32.SetWindowPos
        wintypes = getattr(ctypes, "wintypes", None)
        if wintypes is not None:
            _configure_win32_fn(get_long, [wintypes.HWND, ctypes.c_int], ctypes.c_long)
            _configure_win32_fn(set_long, [wintypes.HWND, ctypes.c_int, ctypes.c_long], ctypes.c_long)
            _configure_win32_fn(
                set_pos,
                [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT],
                wintypes.BOOL,
            )
        style = int(get_long(hwnd, _GWL_EXSTYLE))
        if enabled:
            next_style = style | _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_NOACTIVATE
        else:
            next_style = style & ~_WS_EX_TRANSPARENT
        if next_style != style:
            set_long(hwnd, _GWL_EXSTYLE, next_style)
            set_pos(
                hwnd,
                0,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
            )
    except Exception:
        pass


def _register_global_hotkey_win32(hwnd: int, hotkey_id: int, modifiers: int, vk: int) -> bool:
    if sys.platform != "win32" or ctypes is None or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        register_fn = user32.RegisterHotKey
        wintypes = getattr(ctypes, "wintypes", None)
        if wintypes is not None:
            _configure_win32_fn(
                register_fn,
                [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT],
                wintypes.BOOL,
            )
        return bool(register_fn(hwnd, hotkey_id, modifiers | _MOD_NOREPEAT, vk))
    except Exception:
        return False


def _unregister_global_hotkey_win32(hwnd: int, hotkey_id: int) -> bool:
    if sys.platform != "win32" or ctypes is None or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        unregister_fn = user32.UnregisterHotKey
        wintypes = getattr(ctypes, "wintypes", None)
        if wintypes is not None:
            _configure_win32_fn(unregister_fn, [wintypes.HWND, ctypes.c_int], wintypes.BOOL)
        return bool(unregister_fn(hwnd, hotkey_id))
    except Exception:
        return False


def _raise_topmost_noactivate(widget) -> None:
    """Re-assert Win32 HWND_TOPMOST without activating or stealing focus from games."""
    if sys.platform != "win32" or ctypes is None or widget is None:
        return
    if getattr(getattr(widget, "owner", widget), "game_compatibility", False):
        return  # Use the normal Qt topmost hint without repeated native raises.
    try:
        if not widget.isVisible():
            return
        hwnd = int(widget.winId())
        if hwnd:
            # HWND_TOPMOST = -1; SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_SHOWWINDOW
            ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)
    except Exception:
        pass

from PySide6.QtCore import (
    QCoreApplication,
    QEasingCurve,
    QEvent,
    QLockFile,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSettings,
    QThreadPool,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QMenu,
    QWidget,
)
from shiboken6 import isValid

from fireflyccw.game_guard import GameCompatibility
from fireflyccw.live2d.hit_mask import HitMask, should_window_click_through
from fireflyccw.live2d.server import AssetServer
from fireflyccw.preferences import (
    DEFAULT_GAME_FPS,
    DEFAULT_MOUSE_FOLLOW_RANGE,
    DEFAULT_OVERLAY_OPACITY,
    DEFAULT_FIREFLY_THEME,
    DEFAULT_RENDERING_MODE,
    FIREFLY_THEME_NAMES,
    FIREFLY_THEMES,
    MAX_OVERLAY_OPACITY,
    MIN_OVERLAY_OPACITY,
    MOUSE_FOLLOW_FULLSCREEN,
    RENDERING_MODES,
    _active_palette,
    normalize_game_fps,
    normalize_mouse_follow_range,
    parse_overlay_hotkey,
    read_saved_rendering_mode,
)
from fireflyccw.runtime import DATA_ROOT, PROJECT_ROOT, make_screen_companion_model
from fireflyccw.screen_companion import ScreenCompanionController, get_foreground_context, needs_low_load
from fireflyccw.usage import TokenUsageStore

logger = logging.getLogger(__name__)


def _is_qt_alive(obj) -> bool:
    return obj is not None and (not isinstance(obj, QWidget) or isValid(obj))


def _packaged_bundle_root(executable: str | Path | None = None) -> Path | None:
    executable_path = Path(executable or sys.executable).resolve()
    for candidate in (executable_path.parent.parent.parent, executable_path.parent.parent):
        if (candidate / "app").is_dir() and (
            (candidate / "FireFlyCCW.exe").is_file()
            or (candidate / "start-fireflyccw.cmd").is_file()
            or (candidate / "app" / "runtime-launcher.cmd").is_file()
        ):
            return candidate
    return None


def _restart_command(*, executable: str | Path | None = None, platform: str | None = None) -> list[str]:
    current_platform = sys.platform if platform is None else platform
    bundle_root = _packaged_bundle_root(executable)
    if current_platform == "win32" and bundle_root is not None:
        if (bundle_root / "app" / "pending-wheel.txt").is_file():
            if (bundle_root / "FireFlyCCW.exe").is_file():
                return [str(bundle_root / "FireFlyCCW.exe")]
            if (bundle_root / "start-fireflyccw.cmd").is_file():
                return ["cmd.exe", "/c", str(bundle_root / "start-fireflyccw.cmd")]
    return [str(executable or sys.executable), "-m", "fireflyccw.cli", "desktop"]


ASSETS_DIR = Path(__file__).resolve().parent / "conversation" / "web" / "assets"
AVATAR_PNG = ASSETS_DIR / "firefly_avatar.png"
THEME_AVATAR_PATHS = {
    "classic": AVATAR_PNG,
    "spring": ASSETS_DIR / "themes" / "spring_avatar.png",
    "afterflare": ASSETS_DIR / "themes" / "afterflare_avatar.png",
    "sam": ASSETS_DIR / "themes" / "sam_avatar.png",
}


def resolve_theme_avatar_path(firefly_theme: str = "classic") -> Path:
    candidate = THEME_AVATAR_PATHS.get(firefly_theme, AVATAR_PNG)
    return candidate if candidate.is_file() else AVATAR_PNG
MOOD_ITEMS = [
    ("默认", "idle"),
    ("开心", "happy"),
    ("思考", "thinking"),
    ("难受", "sad"),
    ("生气", "angry"),
    ("鄙夷", "disdain"),
    ("哭泣", "cry"),
    ("流汗", "sweat"),
    ("呆愣", "blank"),
    ("猫耳", "cat"),
    ("墨镜", "sunglasses"),
]
ACTION_ITEMS = [
    ("点燃星海", "ignite"),
    ("笑一笑", "smile"),
    ("一起看", "watch"),
    ("很可爱", "cute"),
]
SKIN_LABELS = {
    "classic": "筑梦萤火", "winter": "冬日晴雪", "pajamas": "居家睡衣",
    "holiday": "双旦星愿", "spring": "锦绣新春", "maid": "茶会女仆", "jk": "春日手信",
}
PERSISTENT_MOODS = frozenset({"idle", "thinking", "sunglasses"})
ACTION_RESET_MS = {
    "ignite": 3200,
    "smile": 11000,
    "watch": 12200,
    "cute": 11000,
}
DEFAULT_MOOD_RESET_MS = 7200

MENU_THEMES = {
    "dark": {
        "card": "#101622",
        "border": "rgba(226, 240, 248, 0.15)",
        "divider": "rgba(226, 240, 248, 0.08)",
        "ink": "#f1f5f4",
        "ink_secondary": "#b7c4ce",
        "muted": "#92a29f",
        "surface": "#161f2e",
        "hover": "#1d283a",
        "active_bg": "rgba(92, 229, 194, 0.14)",
        "active_border": "rgba(92, 229, 194, 0.36)",
        "accent": "#5ce5c2",
        "primary_bg": "rgba(92, 229, 194, 0.13)",
        "primary_hover": "rgba(92, 229, 194, 0.22)",
        "primary_top": "#77efd0",
        "primary_bottom": "#4fd5b4",
        "primary_hover_top": "#8af4d8",
        "primary_hover_bottom": "#5be1bf",
        "primary_fg": "#071c16",
        "tray": "rgba(255, 255, 255, 0.032)",
        "tray_border": "rgba(226, 240, 248, 0.06)",
        "danger": "#eb7c73",
        "danger_hover": "rgba(235, 124, 115, 0.12)",
        "ring": "#5ce5c2",
        "shadow": QColor(5, 10, 12, 165),
    },
    "light": {
        "card": "#f9f7f2",
        "border": "rgba(23, 29, 27, 0.14)",
        "divider": "rgba(23, 29, 27, 0.075)",
        "ink": "#171d1b",
        "ink_secondary": "#414d49",
        "muted": "#68756d",
        "surface": "#f2eee6",
        "hover": "#ebe6db",
        "active_bg": "rgba(20, 132, 104, 0.10)",
        "active_border": "rgba(20, 132, 104, 0.28)",
        "accent": "#148468",
        "primary_bg": "rgba(20, 132, 104, 0.10)",
        "primary_hover": "rgba(20, 132, 104, 0.18)",
        "primary_top": "#27a982",
        "primary_bottom": "#0f765e",
        "primary_hover_top": "#35bd94",
        "primary_hover_bottom": "#16866c",
        "primary_fg": "#ffffff",
        "tray": "rgba(23, 29, 27, 0.035)",
        "tray_border": "rgba(23, 29, 27, 0.06)",
        "danger": "#b83f37",
        "danger_hover": "rgba(184, 63, 55, 0.09)",
        "ring": "#148468",
        "shadow": QColor(23, 29, 27, 48),
    },
}


def _rgba(hex_color: str, alpha: float) -> str:
    color = QColor(hex_color)
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha:.2f})"


def _accent_foreground(accent: str) -> str:
    color = QColor(accent)

    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    luminance = 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())
    dark_contrast = (luminance + 0.05) / 0.05
    light_contrast = 1.05 / (luminance + 0.05)
    return "#071c16" if dark_contrast >= light_contrast else "#ffffff"


_FIREFLY_MENU_TONES = {
    "classic": {
        "dark": ("#101622", "#161f2e"),
        "light": ("#f9f7f2", "#f2eee6"),
    },
    "spring": {
        "dark": ("#211b2a", "#2b2235"),
        "light": ("#fff7f1", "#f7e9df"),
    },
    "afterflare": {
        "dark": ("#151b35", "#1d2646"),
        "light": ("#f2f8fc", "#e7f1f7"),
    },
    "sam": {
        "dark": ("#11191c", "#1b2529"),
        "light": ("#f5f7f6", "#e8eeeb"),
    },
}


def resolve_menu_theme(theme: str, *, accent: str = "", firefly_theme: str = "") -> dict:
    resolved = dict(MENU_THEMES["light" if theme == "light" else "dark"])
    firefly_theme = firefly_theme if firefly_theme in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME
    mode = "light" if theme == "light" else "dark"
    card, surface = _FIREFLY_MENU_TONES[firefly_theme][mode]
    resolved.update({
        "card": card,
        "surface": surface,
        "accent": FIREFLY_THEMES[firefly_theme][mode]["accent"],
        "ring": FIREFLY_THEMES[firefly_theme][mode]["accent"],
    })
    if not isinstance(accent, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        return resolved
    color = QColor(accent)
    hover = color.lighter(118 if theme == "light" else 125).name()
    resolved.update({
        "accent": accent.lower(),
        "ring": accent.lower(),
        "active_bg": _rgba(accent, 0.10 if theme == "light" else 0.14),
        "active_border": _rgba(accent, 0.28 if theme == "light" else 0.36),
        "primary_bg": _rgba(accent, 0.10 if theme == "light" else 0.13),
        "primary_hover": _rgba(hover, 0.18 if theme == "light" else 0.22),
        "primary_top": color.lighter(112).name(),
        "primary_bottom": color.darker(106).name(),
        "primary_hover_top": color.lighter(124).name(),
        "primary_hover_bottom": color.darker(100).name(),
        "primary_fg": _accent_foreground(accent),
    })
    return resolved


def _rounded_avatar_pixmap(size: int, ring_color: str, firefly_theme: str = "classic") -> QPixmap:
    dpr = 2
    px = size * dpr
    canvas = QPixmap(px, px)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    margin = 2 * dpr
    inner = QRect(margin, margin, px - margin * 2, px - margin * 2)
    clip = QPainterPath()
    clip.addEllipse(inner)
    avatar_path = resolve_theme_avatar_path(firefly_theme)
    if avatar_path.is_file():
        src = QPixmap(str(avatar_path))
        if not src.isNull():
            painter.save()
            painter.setClipPath(clip)
            scaled = src.scaled(
                inner.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = (scaled.width() - inner.width()) // 2
            sy = (scaled.height() - inner.height()) // 2
            painter.drawPixmap(inner.topLeft(), scaled, QRect(sx, sy, inner.width(), inner.height()))
            painter.restore()
    pen = QPen(QColor(ring_color))
    pen.setWidthF(1.6 * dpr)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(inner)
    painter.end()
    canvas.setDevicePixelRatio(dpr)
    return canvas


class _DesktopMenuCanvas(QWidget):
    """Paint the desktop menu's glass card, leaving the controls to Qt."""

    def set_theme(self, theme: str, accent: str, firefly_theme: str = DEFAULT_FIREFLY_THEME):
        self.theme_name = "light" if theme == "light" else "dark"
        self.accent = QColor(accent)
        self.firefly_theme = firefly_theme if firefly_theme in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME
        self.update()

    def __init__(self, parent=None, *, theme: str = "dark", accent: str = "#5ce5c2",
                 firefly_theme: str = DEFAULT_FIREFLY_THEME):
        super().__init__(parent)
        self.theme_name = theme if theme in {"dark", "light"} else "dark"
        self.accent = QColor(accent)
        self.firefly_theme = firefly_theme if firefly_theme in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, event):
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        if rect.width() <= 0 or rect.height() <= 0:
            return
        path = QPainterPath()
        path.addRoundedRect(rect, 16.0, 16.0)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = self.theme_name == "dark"
        gradient = QLinearGradient(0, 0, 0, self.height())
        card, surface = _FIREFLY_MENU_TONES[self.firefly_theme]["dark" if dark else "light"]
        top = QColor(card)
        bottom = QColor(surface)
        top.setAlpha(242 if dark else 248)
        bottom.setAlpha(246 if dark else 250)
        gradient.setColorAt(0, top)
        gradient.setColorAt(1, bottom)
        painter.fillPath(path, gradient)
        glow = QRadialGradient(18, 12, max(72.0, self.width() * 0.62))
        glow_color = QColor(self.accent)
        glow_color.setAlpha(28 if dark else 18)
        glow.setColorAt(0, glow_color)
        glow.setColorAt(1, QColor(0, 0, 0, 0))
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(self.rect(), glow)
        painter.restore()
        border = QColor(self.accent)
        border.setAlpha(102 if dark else 82)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.setPen(QPen(QColor(255, 255, 255, 34 if dark else 105), 1.0))
        painter.drawLine(QPointF(17, 1.5), QPointF(self.width() - 17, 1.5))
        painter.end()


class _LiveWatchBarCanvas(QWidget):
    def __init__(self, parent=None, *, theme="dark", accent="#5ce5c2",
                 firefly_theme=DEFAULT_FIREFLY_THEME):
        super().__init__(parent)
        self.theme_name = theme
        self.accent = QColor(accent)
        self.firefly_theme = firefly_theme if firefly_theme in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_theme(self, theme: str, accent: str, firefly_theme: str = DEFAULT_FIREFLY_THEME):
        self.theme_name = theme if theme in {"dark", "light"} else "dark"
        self.accent = QColor(accent)
        self.firefly_theme = firefly_theme if firefly_theme in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME
        self.update()

    def paintEvent(self, event):
        dark = self.theme_name != "light"
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        path = QPainterPath()
        path.addRoundedRect(rect, 14, 14)
        gradient = QLinearGradient(0, 0, 0, self.height())
        card, surface = _FIREFLY_MENU_TONES[self.firefly_theme]["dark" if dark else "light"]
        top = QColor(card)
        bottom = QColor(surface)
        top.setAlpha(244 if dark else 248)
        bottom.setAlpha(248 if dark else 250)
        gradient.setColorAt(0, top)
        gradient.setColorAt(1, bottom)
        painter.fillPath(path, gradient)
        glow = QRadialGradient(24, 8, max(70.0, self.width() * 0.7))
        glow_color = QColor(self.accent)
        glow_color.setAlpha(30 if dark else 18)
        glow.setColorAt(0, glow_color)
        glow.setColorAt(1, QColor(0, 0, 0, 0))
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(self.rect(), glow)
        painter.restore()
        border = QColor(self.accent)
        border.setAlpha(105 if dark else 80)
        painter.setPen(QPen(border, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.setPen(QPen(QColor(255, 255, 255, 34 if dark else 105), 1))
        painter.drawLine(QPointF(15, 1.5), QPointF(self.width() - 15, 1.5))
        painter.end()


def _owner_firefly_theme(owner) -> str:
    getter = getattr(owner, "current_firefly_theme", None)
    try:
        value = getter() if callable(getter) else DEFAULT_FIREFLY_THEME
    except Exception:
        return DEFAULT_FIREFLY_THEME
    return value if isinstance(value, str) and value in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME


class _ThemedDesktopWidget(QWidget):
    def __init__(self, owner: Live2DWindow, *, parent=None):
        super().__init__(parent)
        self.owner = owner
        self._theme_source = None

    def _resolve_firefly_theme(self, value=""):
        return value if value in FIREFLY_THEME_NAMES else _owner_firefly_theme(self.owner)

    def _bind_theme_signals(self):
        prefs = getattr(getattr(self.owner, "conversation_window", None), "preferences", None)
        if prefs is self._theme_source:
            return
        self._unbind_theme_signals()
        if prefs is not None and isValid(prefs):
            # Qt disconnects bound slots when the receiving widget is destroyed.
            prefs.themeChanged.connect(self.refresh_theme)
            prefs.paletteChanged.connect(self.refresh_theme)
            self._theme_source = prefs

    def _unbind_theme_signals(self):
        prefs = self._theme_source
        self._theme_source = None
        if prefs is not None and isValid(prefs):
            prefs.themeChanged.disconnect(self.refresh_theme)
            prefs.paletteChanged.disconnect(self.refresh_theme)

    @Slot()
    def refresh_theme(self):
        if not isValid(self):
            return
        self.apply_theme(
            self.owner.current_theme(),
            self.owner.current_accent(),
            self._resolve_firefly_theme(),
        )


class FireflyLiveWatchBar(_ThemedDesktopWidget):
    pause_toggled = Signal(bool)
    pace_cycled = Signal(str)
    ask_requested = Signal()
    stop_requested = Signal()

    def __init__(self, owner: "Live2DWindow", theme="dark", accent="", firefly_theme=""):
        super().__init__(owner)
        self.theme_name = theme if theme in {"dark", "light"} else "dark"
        self.accent = accent
        self.firefly_theme = self._resolve_firefly_theme(firefly_theme)
        self._state = {}
        self._click_through = bool(getattr(owner, "overlay_click_through", False))
        self._opacity = _clamp_overlay_opacity(getattr(owner, "overlay_opacity", DEFAULT_OVERLAY_OPACITY))
        self.setObjectName("liveWatchBar")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._apply_window_flags(bool(getattr(owner, "always_on_top", True)))
        outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 5, 8, 5)
        outer.setSpacing(5)
        t = resolve_menu_theme(self.theme_name, accent=self.accent, firefly_theme=self.firefly_theme)
        self.card = _LiveWatchBarCanvas(
            self,
            theme=self.theme_name,
            accent=t["accent"],
            firefly_theme=self.firefly_theme,
        )
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(t["shadow"])
        self.card.setGraphicsEffect(shadow)
        self.shadow = shadow
        layout = QHBoxLayout(self.card)
        layout.setContentsMargins(10, 4, 8, 4)
        layout.setSpacing(5)
        self.dot = QLabel(self.card)
        self.dot.setFixedSize(8, 8)
        self.status_label = QLabel(self.card)
        self.status_label.setObjectName("liveWatchStatus")
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.buffer_label = QLabel(self.card)
        self.buffer_label.setObjectName("liveWatchBuffer")
        self.lock_label = QLabel("穿透", self.card)
        self.lock_label.setObjectName("liveWatchLockBadge")
        self.lock_label.setVisible(self._click_through)
        self.pause_btn = self._button("", "暂停")
        self.pace_btn = self._button("", "正常")
        self.target_btn = self._button("", "全屏")
        self.ask_btn = self._button("问", "追问流萤刚才屏幕发生了什么")
        self.stop_btn = self._button("×", "结束实时陪看")
        self.pause_btn.clicked.connect(lambda: self.pause_toggled.emit(not bool(self._state.get("paused"))))
        self.pace_btn.clicked.connect(self._cycle_pace)
        self.target_btn.clicked.connect(self._show_target_menu)
        self.ask_btn.clicked.connect(self.ask_requested)
        self.stop_btn.clicked.connect(self.stop_requested)
        for widget in (self.dot, self.status_label, self.buffer_label, self.lock_label, self.pause_btn,
                       self.pace_btn, self.target_btn, self.ask_btn, self.stop_btn):
            layout.addWidget(widget)
        outer.addWidget(self.card)
        self.setMinimumHeight(34)
        self.setMaximumHeight(40)
        self.setMinimumWidth(250)
        self.setMaximumWidth(360)
        self.setStyleSheet(self._stylesheet(t))
        self.setWindowOpacity(self._opacity / 100.0)
        self._bind_theme_signals()

    def _button(self, text, tooltip):
        button = QPushButton(text, self.card)
        button.setObjectName("liveWatchButton")
        button.setToolTip(tooltip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(24)
        return button

    def _stylesheet(self, t):
        return f"""
            #liveWatchBar {{ font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; }}
            #liveWatchStatus {{ color: {t["ink"]}; font-size: 11px; font-weight: 600; }}
            #liveWatchBuffer {{ color: {t["muted"]}; background: {t["active_bg"]}; border: 1px solid {t["divider"]}; border-radius: 7px; padding: 1px 4px; font-size: 9px; }}
            #liveWatchLockBadge {{ color: {t["accent"]}; background: {t["active_bg"]}; border: 1px solid {t["active_border"]}; border-radius: 7px; padding: 1px 5px; font-size: 9px; font-weight: 600; }}
            #liveWatchButton {{ color: {t["ink_secondary"]}; background: {t["surface"]}; border: 1px solid transparent; border-radius: 7px; padding: 1px 5px; font-size: 10px; }}
            #liveWatchButton:hover {{ color: {t["ink"]}; background: {t["hover"]}; border-color: {t["active_border"]}; }}
        """

    def apply_theme(self, theme: str, accent: str = "", firefly_theme: str = ""):
        self.theme_name = "light" if theme == "light" else "dark"
        self.accent = accent
        self.firefly_theme = self._resolve_firefly_theme(firefly_theme)
        t = resolve_menu_theme(
            self.theme_name,
            accent=self.accent,
            firefly_theme=self.firefly_theme,
        )
        self.card.set_theme(self.theme_name, t["accent"], self.firefly_theme)
        self.shadow.setColor(t["shadow"])
        self.setStyleSheet(self._stylesheet(t))
        self._bind_theme_signals()

    def _apply_window_flags(self, on_top: bool):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        was_visible = self.isVisible()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self._click_through)
        if flags != self.windowFlags():
            self.setWindowFlags(flags)
            if was_visible:
                self.show()
        self.setWindowOpacity(self._opacity / 100.0)
        if self.isVisible():
            _apply_click_through_win32(self, self._click_through)
            if on_top:
                _raise_topmost_noactivate(self)

    def set_always_on_top(self, on_top: bool):
        self._apply_window_flags(bool(on_top))

    def set_click_through(self, enabled: bool):
        self._click_through = bool(enabled)
        self.lock_label.setVisible(self._click_through)
        self._apply_window_flags(bool(getattr(self.owner, "always_on_top", True)))
        if self.isVisible():
            self.adjustSize()
            self.reposition()

    def set_overlay_opacity(self, opacity: int):
        self._opacity = _clamp_overlay_opacity(opacity)
        self.setWindowOpacity(self._opacity / 100.0)

    def _cycle_pace(self):
        pace = self._state.get("pace", "normal")
        self.pace_cycled.emit({"quiet": "normal", "normal": "lively", "lively": "quiet"}.get(pace, "normal"))

    def _menu_stylesheet(self, t):
        return f"""
            QMenu {{ background: {t["card"]}; color: {t["ink"]}; border: 1px solid {t["active_border"]}; border-radius: 10px; padding: 4px; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-size: 11.5px; }}
            QMenu::item {{ padding: 5px 12px; border-radius: 6px; }}
            QMenu::item:selected {{ background: {t["hover"]}; color: {t["ink"]}; }}
            QMenu::item:disabled {{ color: {t["muted"]}; }}
            QMenu::separator {{ height: 1px; background: {t["divider"]}; margin: 4px 8px; }}
        """

    def _show_target_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_stylesheet(resolve_menu_theme(
            self.theme_name,
            accent=self.accent,
            firefly_theme=self.firefly_theme,
        )))
        state = self._state
        action = menu.addAction("全屏陪看（自动跟随）")
        action.setCheckable(True)
        action.setChecked(state.get("scope", "screen") == "screen")
        action.triggered.connect(lambda: self.owner.unlock_live_watch_window())
        menu.addSeparator()
        windows = self.owner.list_watchable_windows()
        if not windows:
            disabled = menu.addAction("未检测到可锁定窗口")
            disabled.setEnabled(False)
        for item in windows:
            action = menu.addAction(item.get("display_label") or item.get("title") or "未命名窗口")
            action.setCheckable(True)
            action.setChecked(int(item.get("hwnd", 0)) == int(state.get("locked_hwnd", 0) or 0))
            action.triggered.connect(
                lambda _checked=False, item=item: self.owner.lock_live_watch_window(
                    int(item.get("hwnd", 0)), item.get("title", ""), item.get("process_name", "")
                )
            )
        menu.exec(self.mapToGlobal(self.target_btn.geometry().bottomLeft()))

    def update_state(self, state: dict):
        self._state = dict(state or {})
        if not self._state.get("active"):
            self.hide()
            return
        paused = bool(self._state.get("paused") or self._state.get("privacy_paused")
                      or self._state.get("window_missing"))
        status = "隐私回避中" if self._state.get("privacy_paused") else (
            "窗口已最小化" if self._state.get("window_missing") else (
                "已暂停" if self._state.get("paused") else "陪看中"
            )
        )
        if self._state.get("capture_unavailable") and not paused:
            status = "暂未收到有效画面"
            paused = True
        if not paused:
            if self._state.get("scope", "screen") == "screen":
                target_label = "全屏"
                full_target = "整个屏幕"
            else:
                full_target = str(self._state.get("locked_title") or self._state.get("locked_process") or "锁窗")
                target_label = full_target[:12] + ("…" if len(full_target) > 12 else "")
            status += f" · {target_label}"
            self.status_label.setToolTip(f"实时陪看中：{full_target}")
        else:
            self.status_label.setToolTip(status)
        self.status_label.setText(status)
        self.dot.setStyleSheet(f"background: {'#f4c56d' if paused else resolve_menu_theme(self.theme_name, accent=self.accent, firefly_theme=self.firefly_theme)['accent']}; border-radius: 4px;")
        frames = int(self._state.get("buffered_frames", 0) or 0)
        span = int(round(float(self._state.get("span_seconds", 0) or 0)))
        self.buffer_label.setText(f"{frames}帧·{span}s")
        self.buffer_label.setVisible(frames > 0)
        self.lock_label.setVisible(self._click_through)
        self.pause_btn.setText("继续" if self._state.get("paused") else "暂停")
        self.pace_btn.setText({"quiet": "安静", "normal": "正常", "lively": "活泼"}.get(self._state.get("pace"), "正常"))
        self.target_btn.setText("全屏" if self._state.get("scope", "screen") == "screen" else "锁窗")
        self.adjustSize()
        self.reposition()
        self.setWindowOpacity(self._opacity / 100.0)
        self.show()
        _apply_click_through_win32(self, self._click_through)
        if getattr(self.owner, "always_on_top", False):
            _raise_topmost_noactivate(self)

    def reposition(self):
        screen = QApplication.screenAt(self.owner.frameGeometry().center()) or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        owner_geo = self.owner.frameGeometry()
        x = owner_geo.center().x() - self.width() // 2
        y = owner_geo.bottom() + 6
        if y + self.height() > geo.bottom():
            y = owner_geo.top() - self.height() - 6
        self.move(max(geo.left(), min(x, geo.right() - self.width() + 1)),
                  max(geo.top(), min(y, geo.bottom() - self.height() + 1)))


class _OutfitMenu(_DesktopMenuCanvas):
    """Use the desktop card's palette and painting for the second level."""

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Left):
            self.close()
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.focusNextPrevChild(key == Qt.Key.Key_Down)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and isinstance(self.focusWidget(), QPushButton):
            self.focusWidget().click()
        else:
            super().keyPressEvent(event)


class FireflyDesktopMenu(_ThemedDesktopWidget):
    """Floating themed quick-action card for the Live2D desktop companion."""

    _CARD_WIDTH = 228
    _OUTER_MARGINS = (14, 14, 14, 18)

    def __init__(self, owner: Live2DWindow, theme: str = "dark", accent: str = "", firefly_theme: str = ""):
        super().__init__(owner, parent=owner)
        self.theme_name = "light" if theme == "light" else "dark"
        self.accent = accent
        self.firefly_theme = self._resolve_firefly_theme(firefly_theme)
        self.mood_buttons: dict[str, QPushButton] = {}
        self.mirror_buttons: dict[str, QPushButton] = {}
        self.skin_buttons: dict[str, QPushButton] = {}
        self._active_mood = getattr(owner, "current_mood", "idle")
        self.sync_timer = QTimer(self)
        self.sync_timer.setInterval(350)
        self.sync_timer.timeout.connect(self._poll_mood)
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
        # Qt explicitly brings a Popup to the foreground on Windows when the
        # app is inactive, even with WindowDoesNotAcceptFocus.
        self._dismiss_timer = None
        if sys.platform == "win32" and not getattr(owner, "game_compatibility", False) and QApplication.focusWindow() is None:
            flags |= Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
            if owner.always_on_top:
                flags |= Qt.WindowType.WindowStaysOnTopHint
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self._dismiss_timer = QTimer(self)
            self._dismiss_timer.setInterval(20)
            self._dismiss_timer.timeout.connect(self._check_dismiss)
        else:
            flags |= Qt.WindowType.Popup
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._build_ui()

    def _build_ui(self):
        t = resolve_menu_theme(
            self.theme_name,
            accent=self.accent,
            firefly_theme=self.firefly_theme,
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*self._OUTER_MARGINS)
        outer.setSpacing(0)

        card = _DesktopMenuCanvas(
            self,
            theme=self.theme_name,
            accent=t["accent"],
            firefly_theme=self.firefly_theme,
        )
        card.setObjectName("desktopMenuCanvas")
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 6)
        shadow.setColor(t["shadow"])
        card.setGraphicsEffect(shadow)
        self.shadow = shadow
        self.card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(1, 0, 1, 0)
        header.setSpacing(6)
        avatar = QLabel(card)
        avatar.setFixedSize(22, 22)
        avatar.setPixmap(_rounded_avatar_pixmap(22, t["ring"], self.firefly_theme))
        self.avatar = avatar
        header.addWidget(avatar)
        name = QLabel("流萤", card)
        name.setObjectName("menuTitle")
        header.addWidget(name)
        badge = QLabel("CCW", card)
        badge.setObjectName("menuBadge")
        header.addWidget(badge)
        header.addStretch(1)
        self.status_label = QLabel(self._mood_label(self._active_mood), card)
        self.status_label.setObjectName("menuStatus")
        header.addWidget(self.status_label)
        layout.addLayout(header)

        primary_row = QHBoxLayout()
        primary_row.setSpacing(6)
        self.primary_btn = QPushButton("打开对话", card)
        self.primary_btn.setObjectName("menuPrimaryBtn")
        self.primary_btn.setFixedHeight(32)
        self.primary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary_btn.clicked.connect(self._open_conversation)
        primary_row.addWidget(self.primary_btn, 3)
        self.browser_btn = QPushButton("内置浏览器", card)
        self.browser_btn.setObjectName("menuSmallBtn")
        self.browser_btn.setFixedHeight(32)
        self.browser_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browser_btn.clicked.connect(self._open_browser)
        primary_row.addWidget(self.browser_btn, 2)
        layout.addLayout(primary_row)

        companion_row = QHBoxLayout()
        companion_row.setContentsMargins(0, 0, 0, 0)
        companion_row.setSpacing(6)
        look_btn = QPushButton("看看屏幕", card)
        look_btn.setObjectName("menuSmallBtn")
        look_btn.setFixedHeight(28)
        look_btn.setToolTip("让流萤看一眼当前屏幕并搭话")
        look_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        look_btn.clicked.connect(self._look_screen_now)
        companion_on = getattr(self.owner, "is_screen_companion_active", lambda: False)()
        self.companion_btn = QPushButton("屏幕陪伴", card)
        self.companion_btn.setObjectName("menuChip")
        self.companion_btn.setFixedHeight(28)
        self.companion_btn.setProperty("active", companion_on)
        self.companion_btn.setToolTip("开启或暂停自动屏幕陪伴互动")
        self.companion_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.companion_btn.clicked.connect(self._toggle_screen_companion)
        companion_row.addWidget(look_btn, 1)
        companion_row.addWidget(self.companion_btn, 1)
        layout.addLayout(companion_row)

        live_watch_row = QHBoxLayout()
        live_watch_row.setContentsMargins(0, 0, 0, 0)
        live_watch_row.setSpacing(6)
        self.live_watch_btn = QPushButton("实时陪看", card)
        self.live_watch_btn.setObjectName("menuChip")
        self.live_watch_btn.setFixedHeight(28)
        self.live_watch_btn.setToolTip("开启或结束多帧实时陪看（理解画面前后变化）")
        self.live_watch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.live_watch_btn.clicked.connect(self._toggle_live_watch)
        self.lock_window_btn = QPushButton("锁窗陪看", card)
        self.lock_window_btn.setObjectName("menuSmallBtn")
        self.lock_window_btn.setFixedHeight(28)
        self.lock_window_btn.setToolTip("锁定单个游戏/视频/IDE窗口实时陪看，自动隔离其他隐私窗口")
        self.lock_window_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lock_window_btn.clicked.connect(lambda: self._show_window_picker(self.lock_window_btn))
        live_watch_row.addWidget(self.live_watch_btn, 1)
        live_watch_row.addWidget(self.lock_window_btn, 1)
        layout.addLayout(live_watch_row)

        for title, items, columns in (("表情", MOOD_ITEMS, 4), ("动作", ACTION_ITEMS, 2)):
            section_layout = QVBoxLayout()
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.setSpacing(4)
            section = QLabel(title, card)
            section.setObjectName("menuSectionLabel")
            section_layout.addWidget(section)
            section_layout.addWidget(self._chip_tray(card, items, columns))
            layout.addLayout(section_layout)

        skin_row = QHBoxLayout()
        skin_title = QLabel("服装", card)
        skin_title.setObjectName("menuControlLabel")
        skin_row.addWidget(skin_title)
        skin_row.addStretch(1)
        self.skin_btn = QPushButton(card)
        self.skin_btn.setObjectName("menuSkinBtn")
        self.skin_btn.setFixedSize(116, 26)
        self.skin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.skin_btn.clicked.connect(self._show_skin_menu)
        self.skin_arrow = QLabel(self.skin_btn)
        self.skin_arrow.setObjectName("menuSkinArrow")
        self.skin_arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.skin_arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        skin_row.addWidget(self.skin_btn)
        layout.addLayout(skin_row)

        self.skin_menu = _OutfitMenu(self, theme=self.theme_name, accent=t["accent"], firefly_theme=self.firefly_theme)
        # Match the parent's non-activating tool mode when a game has focus.
        self.skin_menu.setWindowFlags(self.windowFlags())
        if self._dismiss_timer is not None:
            self.skin_menu.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.skin_menu.setObjectName("outfitMenu")
        self.skin_menu.setFixedWidth(132)
        skin_rows = QVBoxLayout(self.skin_menu)
        skin_rows.setContentsMargins(8, 8, 8, 8)
        skin_rows.setSpacing(2)
        for key, label in SKIN_LABELS.items():
            button = QPushButton(label, self.skin_menu)
            button.setObjectName("menuChip")
            button.setFixedHeight(28)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, skin=key: self._choose_skin(skin))
            self.skin_buttons[key] = button
            skin_rows.addWidget(button)
        self.sync_skin()

        scale_row = QHBoxLayout()
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(6)
        size_title = QLabel("大小", card)
        size_title.setObjectName("menuControlLabel")
        scale_row.addWidget(size_title)
        scale_row.addStretch(1)
        stepper = QFrame(card)
        stepper.setObjectName("menuStepper")
        stepper.setFixedHeight(26)
        stepper.setFixedWidth(116)
        stepper_layout = QHBoxLayout(stepper)
        stepper_layout.setContentsMargins(2, 2, 2, 2)
        stepper_layout.setSpacing(0)
        shrink_btn = QPushButton("−", stepper)
        shrink_btn.setObjectName("menuStepperBtn")
        shrink_btn.setFixedSize(28, 22)
        shrink_btn.setToolTip("缩小")
        shrink_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        shrink_btn.clicked.connect(lambda: self._scale_by(1 / 1.15))
        self.size_label = QLabel(f"{self.owner.width()}px", stepper)
        self.size_label.setObjectName("menuSizeLabel")
        self.size_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grow_btn = QPushButton("+", stepper)
        grow_btn.setObjectName("menuStepperBtn")
        grow_btn.setFixedSize(28, 22)
        grow_btn.setToolTip("放大")
        grow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        grow_btn.clicked.connect(lambda: self._scale_by(1.15))
        stepper_layout.addWidget(shrink_btn)
        stepper_layout.addWidget(self.size_label, 1)
        stepper_layout.addWidget(grow_btn)
        scale_row.addWidget(stepper)
        layout.addLayout(scale_row)

        opacity_row = QHBoxLayout()
        opacity_row.setContentsMargins(0, 0, 0, 0)
        opacity_row.setSpacing(6)
        opacity_title = QLabel("气泡透明", card)
        opacity_title.setObjectName("menuControlLabel")
        opacity_row.addWidget(opacity_title)
        opacity_row.addStretch(1)
        opacity_stepper = QFrame(card)
        opacity_stepper.setObjectName("menuStepper")
        opacity_stepper.setFixedHeight(26)
        opacity_stepper.setFixedWidth(116)
        opacity_layout = QHBoxLayout(opacity_stepper)
        opacity_layout.setContentsMargins(2, 2, 2, 2)
        opacity_layout.setSpacing(0)
        opacity_down_btn = QPushButton("−", opacity_stepper)
        opacity_down_btn.setObjectName("menuStepperBtn")
        opacity_down_btn.setFixedSize(28, 22)
        opacity_down_btn.setToolTip("降低气泡与陪看浮条不透明度")
        opacity_down_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        opacity_down_btn.clicked.connect(lambda: self._step_opacity(-10))
        current_opacity = _clamp_overlay_opacity(getattr(self.owner, "overlay_opacity", DEFAULT_OVERLAY_OPACITY))
        self.opacity_label = QLabel(f"{current_opacity}%", opacity_stepper)
        self.opacity_label.setObjectName("menuSizeLabel")
        self.opacity_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        opacity_up_btn = QPushButton("+", opacity_stepper)
        opacity_up_btn.setObjectName("menuStepperBtn")
        opacity_up_btn.setFixedSize(28, 22)
        opacity_up_btn.setToolTip("提高气泡与陪看浮条不透明度")
        opacity_up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        opacity_up_btn.clicked.connect(lambda: self._step_opacity(10))
        opacity_layout.addWidget(opacity_down_btn)
        opacity_layout.addWidget(self.opacity_label, 1)
        opacity_layout.addWidget(opacity_up_btn)
        opacity_row.addWidget(opacity_stepper)
        layout.addLayout(opacity_row)

        theme_row = QHBoxLayout()
        theme_row.setContentsMargins(0, 0, 0, 0)
        theme_row.setSpacing(6)
        theme_title = QLabel("主题", card)
        theme_title.setObjectName("menuControlLabel")
        theme_row.addWidget(theme_title)
        theme_row.addStretch(1)
        theme_switch = QFrame(card)
        theme_switch.setObjectName("menuStepper")
        theme_switch.setFixedHeight(26)
        theme_switch.setFixedWidth(116)
        theme_layout = QHBoxLayout(theme_switch)
        theme_layout.setContentsMargins(2, 2, 2, 2)
        theme_layout.setSpacing(2)
        self.dark_theme_btn = QPushButton("深色", theme_switch)
        self.dark_theme_btn.setObjectName("menuThemeBtn")
        self.dark_theme_btn.setFixedHeight(20)
        self.dark_theme_btn.setProperty("active", self.theme_name == "dark")
        self.dark_theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dark_theme_btn.clicked.connect(lambda: self._set_theme("dark"))
        self.light_theme_btn = QPushButton("明亮", theme_switch)
        self.light_theme_btn.setObjectName("menuThemeBtn")
        self.light_theme_btn.setFixedHeight(20)
        self.light_theme_btn.setProperty("active", self.theme_name == "light")
        self.light_theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.light_theme_btn.clicked.connect(lambda: self._set_theme("light"))
        theme_layout.addWidget(self.dark_theme_btn, 1)
        theme_layout.addWidget(self.light_theme_btn, 1)
        theme_row.addWidget(theme_switch)
        layout.addLayout(theme_row)

        mirror_row = QHBoxLayout()
        mirror_row.setContentsMargins(0, 0, 0, 0)
        mirror_row.setSpacing(6)
        mirror_title = QLabel("朝向", card)
        mirror_title.setObjectName("menuControlLabel")
        mirror_row.addWidget(mirror_title)
        mirror_row.addStretch(1)
        mirror_switch = QFrame(card)
        mirror_switch.setObjectName("menuStepper")
        mirror_switch.setFixedHeight(26)
        mirror_switch.setFixedWidth(136)
        mirror_layout = QHBoxLayout(mirror_switch)
        mirror_layout.setContentsMargins(2, 2, 2, 2)
        mirror_layout.setSpacing(2)
        active_mirror_mode = getattr(self.owner, "mirror_mode", "auto")
        for label, mode, tip in (
            ("自动", "auto", "根据屏幕左右区域自动镜像"),
            ("默认", "normal", "固定保持默认朝向"),
            ("镜像", "mirrored", "手动固定为水平镜像"),
        ):
            btn = QPushButton(label, mirror_switch)
            btn.setObjectName("menuThemeBtn")
            btn.setFixedHeight(20)
            btn.setProperty("active", active_mirror_mode == mode)
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, value=mode: self._set_mirror_mode(value))
            self.mirror_buttons[mode] = btn
            mirror_layout.addWidget(btn, 1)
        mirror_row.addWidget(mirror_switch)
        layout.addLayout(mirror_row)

        quick_row = QHBoxLayout()
        quick_row.setContentsMargins(0, 0, 0, 0)
        quick_row.setSpacing(6)
        self.top_btn = QPushButton("置顶", card)
        self.top_btn.setObjectName("menuChip")
        self.top_btn.setFixedHeight(26)
        self.top_btn.setProperty("active", bool(self.owner.always_on_top))
        self.top_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.top_btn.clicked.connect(self._toggle_on_top)
        click_through_on = bool(getattr(self.owner, "overlay_click_through", False))
        self.click_through_btn = QPushButton("穿透", card)
        self.click_through_btn.setObjectName("menuChip")
        self.click_through_btn.setFixedHeight(26)
        self.click_through_btn.setProperty("active", click_through_on)
        self.click_through_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.click_through_btn.clicked.connect(self._toggle_click_through)
        self._update_click_through_tooltip(getattr(self.owner, "overlay_toggle_hotkey", ""))
        voice_on = getattr(self.owner, "is_voice_enabled", lambda: False)()
        self.voice_btn = QPushButton("语音", card)
        self.voice_btn.setObjectName("menuChip")
        self.voice_btn.setFixedHeight(26)
        self.voice_btn.setProperty("active", bool(voice_on))
        self.voice_btn.setToolTip("开启或静音流萤语音播报")
        self.voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.voice_btn.clicked.connect(self._toggle_voice)
        reset_btn = QPushButton("归位", card)
        reset_btn.setObjectName("menuSmallBtn")
        reset_btn.setFixedHeight(26)
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.clicked.connect(self._reset_position)
        quick_row.addWidget(self.top_btn, 1)
        quick_row.addWidget(self.click_through_btn, 1)
        quick_row.addWidget(self.voice_btn, 1)
        quick_row.addWidget(reset_btn, 1)
        layout.addLayout(quick_row)

        layout.addWidget(self._divider(card))
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(6)
        restart_btn = QPushButton("重启", card)
        restart_btn.setObjectName("menuFooterBtn")
        restart_btn.setFixedHeight(26)
        restart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        restart_btn.clicked.connect(self._restart)
        quit_btn = QPushButton("退出", card)
        quit_btn.setObjectName("menuDangerBtn")
        quit_btn.setFixedHeight(26)
        quit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        quit_btn.clicked.connect(self._quit)
        footer.addWidget(restart_btn, 1)
        footer.addWidget(quit_btn, 1)
        layout.addLayout(footer)

        outer.addWidget(card)
        self.setStyleSheet(self._stylesheet(t))
        self.setFixedWidth(self._CARD_WIDTH + self._OUTER_MARGINS[0] + self._OUTER_MARGINS[2])
        self.adjustSize()
        self._bind_theme_signals()

    def _chip_tray(self, parent, items, columns):
        tray = QFrame(parent)
        tray.setObjectName("menuTray")
        tray_layout = QVBoxLayout(tray)
        tray_layout.setContentsMargins(6, 6, 6, 6)
        tray_layout.setSpacing(3)
        for start in range(0, len(items), columns):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(3)
            for label, mood in items[start:start + columns]:
                btn = QPushButton(label, tray)
                btn.setObjectName("menuChip")
                btn.setFixedHeight(26)
                btn.setProperty("active", mood == self.owner.current_mood)
                btn.setEnabled(self.owner.ready)
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _checked=False, value=mood: self._pick_mood(value))
                self.mood_buttons[mood] = btn
                row.addWidget(btn, 1)
            tray_layout.addLayout(row)
        return tray

    @staticmethod
    def _mood_label(mood: str) -> str:
        return {mood: label for label, mood in MOOD_ITEMS + ACTION_ITEMS}.get(mood, "")

    @staticmethod
    def _divider(parent) -> QFrame:
        line = QFrame(parent)
        line.setObjectName("menuDivider")
        line.setFixedHeight(1)
        return line

    @staticmethod
    def _stylesheet(t: dict) -> str:
        return f"""
            #desktopMenuCanvas, #outfitMenu {{
                font-family: "Microsoft YaHei UI", "Segoe UI Variable Text", "Segoe UI", sans-serif;
            }}
            #menuTitle {{ color: {t["ink"]}; font-size: 13px; font-weight: 600; }}
            #menuBadge {{ color: {t["muted"]}; background: {t["active_bg"]}; border-radius: 5px; padding: 2px 5px; font-size: 9px; font-weight: 600; }}
            #menuStatus {{ color: {t["muted"]}; font-size: 10px; font-weight: 500; }}
            #menuPrimaryBtn {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {t["primary_top"]}, stop:1 {t["primary_bottom"]}); color: {t["primary_fg"]}; border: 1px solid {t["primary_bottom"]}; border-radius: 10px; padding: 4px 8px; font-size: 12.5px; font-weight: 700; }}
            #menuPrimaryBtn:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {t["primary_hover_top"]}, stop:1 {t["primary_hover_bottom"]}); }}
            #menuTray {{ background: {t["tray"]}; border: 1px solid {t["tray_border"]}; border-radius: 11px; }}
            #menuSectionLabel, #menuControlLabel {{ color: {t["muted"]}; font-size: 10.5px; font-weight: 600; }}
            #menuChip, #menuSmallBtn, #menuFooterBtn, #menuDangerBtn {{ background: {t["surface"]}; color: {t["ink_secondary"]}; border: 1px solid transparent; border-radius: 8px; padding: 3px 5px; font-size: 11.5px; font-weight: 500; }}
            #menuChip:hover:enabled, #menuSmallBtn:hover, #menuFooterBtn:hover {{ background: {t["hover"]}; color: {t["ink"]}; }}
            #menuChip:disabled {{ color: {t["muted"]}; }}
            #menuChip[active="true"] {{ background: {t["active_bg"]}; border-color: {t["active_border"]}; color: {t["accent"]}; font-weight: 600; }}
            #menuStepper, #menuSkinBtn {{ background: {t["surface"]}; border: 1px solid {t["divider"]}; border-radius: 8px; }}
            #menuSkinBtn {{ color: {t["ink_secondary"]}; font-size: 11.5px; font-weight: 500; }}
            #menuSkinBtn:hover, #menuSkinBtn:pressed {{ background: {t["hover"]}; border-color: {t["active_border"]}; }}
            #menuSkinArrow {{ color: {t["accent"]}; font-size: 17px; font-weight: 600; background: transparent; }}
            #outfitMenu > #menuChip:focus {{ border-color: {t["active_border"]}; }}
            #menuStepperBtn {{ background: transparent; color: {t["ink_secondary"]}; border: none; border-radius: 6px; font-size: 14px; font-weight: 600; }}
            #menuStepperBtn:hover {{ background: {t["hover"]}; color: {t["ink"]}; }}
            #menuThemeBtn {{ background: transparent; color: {t["ink_secondary"]}; border: 1px solid transparent; border-radius: 6px; padding: 0 4px; font-size: 11px; font-weight: 500; }}
            #menuThemeBtn:hover {{ background: {t["hover"]}; color: {t["ink"]}; }}
            #menuThemeBtn[active="true"] {{ background: {t["active_bg"]}; border-color: {t["active_border"]}; color: {t["accent"]}; font-weight: 600; }}
            #menuSizeLabel {{ color: {t["ink_secondary"]}; font-size: 11px; font-weight: 500; }}
            #menuDivider {{ background: {t["divider"]}; border: none; }}
            #menuFooterBtn, #menuDangerBtn {{ background: transparent; border: none; color: {t["muted"]}; }}
            #menuFooterBtn:hover {{ background: {t["surface"]}; color: {t["ink"]}; }}
            #menuDangerBtn {{ color: {t["danger"]}; }}
            #menuDangerBtn:hover {{ background: {t["danger_hover"]}; color: {t["danger"]}; }}
        """

    def _refresh_style(self, widget: QWidget):
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _open_conversation(self):
        self.close()
        self.owner.conversation_requested.emit()

    def _open_browser(self):
        browser = getattr(getattr(self.owner, "conversation_window", None), "browser", None)
        if browser is None:
            self._open_conversation()
            return
        self.close()
        browser.show_window()

    def _poll_mood(self):
        if hasattr(self.owner, "request_mood_sync"):
            self.owner.request_mood_sync()
        ready = bool(getattr(self.owner, "ready", False))
        for btn in self.mood_buttons.values():
            if btn.isEnabled() != ready:
                btn.setEnabled(ready)

    def sync_mood(self, mood: str):
        if not isinstance(mood, str) or not mood:
            return
        self._active_mood = mood
        self.status_label.setText(self._mood_label(mood))
        for key, btn in self.mood_buttons.items():
            desired = key == mood
            if bool(btn.property("active")) != desired and not btn.isDown():
                btn.setProperty("active", desired)
                self._refresh_style(btn)

    def _pick_mood(self, mood: str):
        self.owner.set_mood(mood)
        self.sync_mood(mood)

    def _scale_by(self, factor: float):
        self.owner.scale(factor)
        self.size_label.setText(f"{self.owner.width()}px")

    def _update_click_through_tooltip(self, hotkey: str = ""):
        suffix = f"（快捷键：{hotkey}）" if hotkey else ""
        self.click_through_btn.setToolTip(
            f"锁定气泡对话框与陪看浮条为鼠标穿透，游戏不挡视角{suffix}"
        )

    def _step_opacity(self, delta: int):
        current = _clamp_overlay_opacity(getattr(self.owner, "overlay_opacity", DEFAULT_OVERLAY_OPACITY))
        if delta > 0 and current == MIN_OVERLAY_OPACITY:
            target = min(MAX_OVERLAY_OPACITY, 30)
        else:
            target = _clamp_overlay_opacity(current + delta)
        setter = getattr(self.owner, "set_overlay_opacity", None)
        applied = setter(target) if callable(setter) else target
        self.opacity_label.setText(f"{_clamp_overlay_opacity(applied)}%")

    def _toggle_click_through(self):
        toggler = getattr(self.owner, "toggle_overlay_click_through", None)
        if callable(toggler):
            enabled = bool(toggler())
        else:
            enabled = not bool(getattr(self.owner, "overlay_click_through", False))
            setter = getattr(self.owner, "set_overlay_click_through", None)
            if callable(setter):
                enabled = bool(setter(enabled))
        self.sync_overlay_state(
            enabled,
            getattr(self.owner, "overlay_opacity", DEFAULT_OVERLAY_OPACITY),
            getattr(self.owner, "overlay_toggle_hotkey", ""),
        )

    def sync_overlay_state(self, click_through: bool, opacity: int, hotkey: str = ""):
        self.click_through_btn.setProperty("active", bool(click_through))
        self._refresh_style(self.click_through_btn)
        self.opacity_label.setText(f"{_clamp_overlay_opacity(opacity)}%")
        self._update_click_through_tooltip(str(hotkey or ""))

    def apply_theme(self, theme: str, accent: str = "", firefly_theme: str = ""):
        self.theme_name = "light" if theme == "light" else "dark"
        self.accent = accent
        self.firefly_theme = self._resolve_firefly_theme(firefly_theme)
        t = resolve_menu_theme(
            self.theme_name,
            accent=self.accent,
            firefly_theme=self.firefly_theme,
        )
        self.card.set_theme(self.theme_name, t["accent"], self.firefly_theme)
        self.skin_menu.set_theme(self.theme_name, t["accent"], self.firefly_theme)
        self.shadow.setColor(t["shadow"])
        self.avatar.setPixmap(_rounded_avatar_pixmap(22, t["ring"], self.firefly_theme))
        self.dark_theme_btn.setProperty("active", self.theme_name == "dark")
        self.light_theme_btn.setProperty("active", self.theme_name == "light")
        self.setStyleSheet(self._stylesheet(t))
        self._refresh_style(self.dark_theme_btn)
        self._refresh_style(self.light_theme_btn)
        for btn in self.mirror_buttons.values():
            self._refresh_style(btn)
        self.card.update()
        self._bind_theme_signals()

    def _set_theme(self, theme: str):
        target = "light" if theme == "light" else "dark"
        if hasattr(self.owner, "set_theme"):
            applied = self.owner.set_theme(target)
            target = "light" if applied == "light" else "dark"
        accent = self.owner.current_accent() if hasattr(self.owner, "current_accent") else self.accent
        self.apply_theme(
            target,
            accent=accent,
            firefly_theme=self._resolve_firefly_theme(),
        )

    def sync_mirror_mode(self, mode: str):
        target = mode if mode in {"auto", "normal", "mirrored"} else "auto"
        for key, btn in self.mirror_buttons.items():
            btn.setProperty("active", key == target)
            self._refresh_style(btn)

    def sync_skin(self):
        current = getattr(self.owner, "skin", "classic")
        self.skin_btn.setText(SKIN_LABELS.get(current, SKIN_LABELS["classic"]))
        self.skin_btn.setAccessibleName(f"服装，当前为{self.skin_btn.text()}")
        available = getattr(self.owner, "state", {}).get("availableSkins", ["classic"])
        for key, button in self.skin_buttons.items():
            button.setProperty("active", key == current)
            button.setEnabled(self.owner.ready and key in available)
            button.setToolTip("" if key in available else f"{SKIN_LABELS[key]}资源未就绪")
            self._refresh_style(button)

    def _position_skin_menu(self):
        menu = self.skin_menu
        menu.adjustSize()
        anchor = self.skin_btn.mapToGlobal(self.skin_btn.rect().center())
        screen = (QApplication.screenAt(anchor) or self.screen()).availableGeometry()
        origin = self.card.mapToGlobal(QPoint(0, 0))
        left = origin.x() - menu.width() - 5
        right = origin.x() + self.card.width() + 5
        # Open away from the model where space permits.
        open_left = left >= screen.left() and (
            right + menu.width() > screen.right() + 1 or anchor.x() < self.owner.frameGeometry().center().x()
        )
        x = left if open_left else right
        self.skin_arrow.setText("‹" if open_left else "›")
        self.skin_arrow.setGeometry(4 if open_left else 94, 0, 18, 25)
        current = self.skin_buttons.get(getattr(self.owner, "skin", "classic"), self.skin_buttons["classic"])
        y = anchor.y() - current.geometry().center().y()
        menu.move(max(screen.left(), min(x, screen.right() - menu.width() + 1)),
                  max(screen.top(), min(y, screen.bottom() - menu.height() + 1)))
        return current

    def _show_skin_menu(self):
        if self.skin_menu.isVisible():
            self.skin_menu.close()
            return
        self.sync_skin()
        current = self._position_skin_menu()
        self.skin_menu.show()
        current.setFocus()

    def _choose_skin(self, skin):
        self.skin_menu.close()
        self.owner.set_skin(skin)

    def _set_mirror_mode(self, mode: str):
        if hasattr(self.owner, "set_mirror_mode"):
            applied = self.owner.set_mirror_mode(mode)
            self.sync_mirror_mode(applied)

    def _toggle_on_top(self):
        enabled = not self.owner.always_on_top
        self.owner.set_always_on_top(enabled)
        self.top_btn.setProperty("active", enabled)
        self._refresh_style(self.top_btn)

    def _look_screen_now(self):
        owner = self.owner
        self.close()
        QTimer.singleShot(40, owner.trigger_screen_companion_now)

    def _toggle_screen_companion(self):
        enabled = self.owner.toggle_screen_companion()
        self.companion_btn.setProperty("active", enabled)
        self._refresh_style(self.companion_btn)

    def _toggle_live_watch(self):
        active = bool(self.owner.toggle_live_watch())
        self.sync_live_watch(active)
        if active:
            self.close()

    def sync_live_watch(self, active: bool):
        self.live_watch_btn.setProperty("active", bool(active))
        self._refresh_style(self.live_watch_btn)

    def _toggle_voice(self):
        toggle = getattr(self.owner, "toggle_voice_enabled", None)
        if callable(toggle):
            self.sync_voice(toggle())

    def sync_voice(self, enabled: bool):
        self.voice_btn.setProperty("active", bool(enabled))
        self._refresh_style(self.voice_btn)

    def _show_window_picker(self, button):
        menu = QMenu(self)
        t = resolve_menu_theme(
            self.theme_name,
            accent=self.accent,
            firefly_theme=self.firefly_theme,
        )
        menu.setStyleSheet(f"""
            QMenu {{ background: {t["card"]}; color: {t["ink"]}; border: 1px solid {t["active_border"]}; border-radius: 10px; padding: 4px; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-size: 11.5px; }}
            QMenu::item {{ padding: 5px 12px; border-radius: 6px; }}
            QMenu::item:selected {{ background: {t["hover"]}; color: {t["ink"]}; }}
            QMenu::item:disabled {{ color: {t["muted"]}; }}
        """)
        windows = self.owner.list_watchable_windows()
        if not windows:
            action = menu.addAction("未检测到可锁定窗口")
            action.setEnabled(False)
        for item in windows:
            action = menu.addAction(item.get("display_label") or item.get("title") or "未命名窗口")
            action.triggered.connect(
                lambda _checked=False, item=item: (
                    self.owner.lock_live_watch_window(
                        int(item.get("hwnd", 0)), item.get("title", ""), item.get("process_name", "")
                    ),
                    self.close(),
                )
            )
        menu.exec(button.mapToGlobal(QPoint(0, button.height())))

    def _reset_position(self):
        self.owner.reset_position()
        self.close()

    def _restart(self):
        owner = self.owner
        self.close()
        QTimer.singleShot(0, owner.restart)

    def _quit(self):
        owner = self.owner
        self.close()
        QTimer.singleShot(0, owner.close)

    def popup_at(self, global_pos: QPoint):
        self.adjustSize()
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        w, h = self.width(), self.height()
        owner_geo = self.owner.frameGeometry()
        gap = 6
        min_x, max_x = geo.left(), max(geo.left(), geo.right() - w + 1)
        min_y, max_y = geo.top(), max(geo.top(), geo.bottom() - h + 1)
        outer_left, _, outer_right, _ = self._OUTER_MARGINS
        right_x = owner_geo.right() - outer_left + gap
        left_x = owner_geo.left() - w + outer_right - gap
        if min_x <= right_x <= max_x:
            x = right_x
        elif min_x <= left_x <= max_x:
            x = left_x
        else:
            x = global_pos.x() - w // 2
        y = max(owner_geo.top(), global_pos.y() - 24)
        self.move(max(min_x, min(x, max_x)), max(min_y, min(y, max_y)))
        self.show()
        if self._dismiss_timer is None:
            self.activateWindow()
        self.sync_timer.start()

    @staticmethod
    def _dismiss_keys():
        # A background tool window doesn't receive clicks outside it or Esc.
        pressed = ctypes.windll.user32.GetAsyncKeyState
        return {vk for vk in (0x01, 0x02, 0x04, 0x1B) if pressed(vk) & 0x8000}

    def _check_dismiss(self):
        keys = self._dismiss_keys()
        newly_pressed = keys - self._held_keys
        self._held_keys = keys
        if newly_pressed and QApplication.activePopupWidget() is None:
            if self.skin_menu.isVisible():
                if 0x1B in newly_pressed:
                    self.skin_menu.close()
                    return
                if self.skin_menu.frameGeometry().contains(QCursor.pos()) or self.skin_btn.underMouse():
                    return
                self.skin_menu.close()
            if 0x1B in newly_pressed or not self.frameGeometry().contains(QCursor.pos()):
                self.close()

    def showEvent(self, event):
        self._position_skin_menu()
        if self._dismiss_timer is not None:
            self._held_keys = self._dismiss_keys()  # Ignore the opening right-click.
            self._dismiss_timer.start()
        self._bind_theme_signals()
        super().showEvent(event)

    def hideEvent(self, event):
        if self._dismiss_timer is not None:
            self._dismiss_timer.stop()
        self.skin_menu.close()
        self.sync_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        self.sync_timer.stop()
        self._unbind_theme_signals()
        super().closeEvent(event)


class _BubbleCanvas(QWidget):
    """Paint the bubble and its directional tail as one antialiased path."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tail_direction = "bottom"
        self.tail_anchor = 0.5
        self.theme_name = "dark"
        self.firefly_theme = DEFAULT_FIREFLY_THEME
        self.accent = QColor("#5ce5c2")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def set_theme(self, theme: str, accent: str, firefly_theme: str = DEFAULT_FIREFLY_THEME):
        self.theme_name = theme if theme in {"dark", "light"} else "dark"
        self.accent = QColor(accent)
        self.firefly_theme = firefly_theme if firefly_theme in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME
        self.update()

    def set_tail(self, direction: str, anchor: float):
        normalized = direction if direction in {"bottom", "left", "right"} else "bottom"
        anchor_value = float(anchor)
        if normalized == self.tail_direction and abs(anchor_value - self.tail_anchor) < 0.5:
            return
        self.tail_direction = normalized
        self.tail_anchor = anchor_value
        self.update()

    @staticmethod
    def _clamp(value: float, low: float, high: float) -> float:
        return max(low, min(value, high))

    def _path(self) -> QPainterPath:
        width, height = float(self.width()), float(self.height())
        radius, tail_width, tail_height = 16.0, 14.0, 8.0
        left, top, right, bottom = 2.0, 2.0, width - 2.0, height - 2.0
        if right <= left or bottom <= top:
            return QPainterPath()
        radius = min(radius, (right - left) / 2, (bottom - top) / 2)
        if self.tail_direction == "bottom":
            body_left, body_right, body_bottom = left, right, bottom - tail_height
            anchor = self._clamp(self.tail_anchor, body_left + radius + tail_width / 2, body_right - radius - tail_width / 2)
            path = QPainterPath()
            path.moveTo(body_left + radius, top)
            path.lineTo(body_right - radius, top)
            path.cubicTo(body_right - 0.45 * radius, top, body_right, top + 0.45 * radius, body_right, top + radius)
            path.lineTo(body_right, body_bottom - radius)
            path.cubicTo(body_right, body_bottom - 0.45 * radius, body_right - 0.45 * radius, body_bottom, body_right - radius, body_bottom)
            path.lineTo(anchor + tail_width / 2, body_bottom)
            path.cubicTo(anchor + tail_width / 2 - 1, body_bottom + 1.5, anchor + 3, bottom - 1.5, anchor, bottom)
            path.cubicTo(anchor - 3, bottom - 1.5, anchor - tail_width / 2 + 1, body_bottom + 1.5, anchor - tail_width / 2, body_bottom)
            path.lineTo(body_left + radius, body_bottom)
            path.cubicTo(body_left + 0.45 * radius, body_bottom, body_left, body_bottom - 0.45 * radius, body_left, body_bottom - radius)
            path.lineTo(body_left, top + radius)
            path.cubicTo(body_left, top + 0.45 * radius, body_left + 0.45 * radius, top, body_left + radius, top)
            path.closeSubpath()
            return path

        body_left = left + tail_height if self.tail_direction == "left" else left
        body_right = right - tail_height if self.tail_direction == "right" else right
        anchor = self._clamp(self.tail_anchor, top + radius + tail_width / 2, bottom - radius - tail_width / 2)
        path = QPainterPath()
        path.moveTo(body_left + radius, top)
        path.lineTo(body_right - radius, top)
        path.cubicTo(body_right - 0.45 * radius, top, body_right, top + 0.45 * radius, body_right, top + radius)
        if self.tail_direction == "right":
            path.lineTo(body_right, anchor - tail_width / 2)
            path.cubicTo(body_right + 1.5, anchor - tail_width / 2 + 1, right - 1.5, anchor - 3, right, anchor)
            path.cubicTo(right - 1.5, anchor + 3, body_right + 1.5, anchor + tail_width / 2 - 1, body_right, anchor + tail_width / 2)
        path.lineTo(body_right, bottom - radius)
        path.cubicTo(body_right, bottom - 0.45 * radius, body_right - 0.45 * radius, bottom, body_right - radius, bottom)
        path.lineTo(body_left + radius, bottom)
        path.cubicTo(body_left + 0.45 * radius, bottom, body_left, bottom - 0.45 * radius, body_left, bottom - radius)
        if self.tail_direction == "left":
            path.lineTo(body_left, anchor + tail_width / 2)
            path.cubicTo(body_left - 1.5, anchor + tail_width / 2 - 1, left + 1.5, anchor + 3, left, anchor)
            path.cubicTo(left + 1.5, anchor - 3, body_left - 1.5, anchor - tail_width / 2 + 1, body_left, anchor - tail_width / 2)
        path.lineTo(body_left, top + radius)
        path.cubicTo(body_left, top + 0.45 * radius, body_left + 0.45 * radius, top, body_left + radius, top)
        path.closeSubpath()
        return path

    def paintEvent(self, event):
        path = self._path()
        if path.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = self.theme_name == "dark"
        tones = _FIREFLY_MENU_TONES.get(self.firefly_theme, _FIREFLY_MENU_TONES[DEFAULT_FIREFLY_THEME])
        card, surface = tones[self.theme_name]
        top_color = QColor(card)
        bottom_color = QColor(surface)
        top_color.setAlpha(240 if dark else 246)
        bottom_color.setAlpha(244 if dark else 248)
        gradient = QLinearGradient(0, 0, 0, self.height())
        gradient.setColorAt(0, top_color)
        gradient.setColorAt(1, bottom_color)
        painter.fillPath(path, gradient)

        glow = QRadialGradient(12, 8, max(48, self.width() * 0.7))
        glow_color = QColor(self.accent)
        glow_color.setAlpha(28 if dark else 20)
        glow.setColorAt(0, glow_color)
        glow.setColorAt(1, QColor(0, 0, 0, 0))
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(self.rect(), glow)
        painter.restore()

        border = QColor(self.accent)
        border.setAlpha(92 if dark else 72)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.setPen(QPen(QColor(255, 255, 255, 32 if dark else 86), 1.0))
        width, height = float(self.width()), float(self.height())
        radius = min(16.0, (width - 4.0) / 2, (height - 4.0) / 2)
        body_left = 2.0 + (8.0 if self.tail_direction == "left" else 0.0)
        body_right = width - 2.0 - (8.0 if self.tail_direction == "right" else 0.0)
        painter.drawLine(QPointF(body_left + radius, 2.5), QPointF(body_right - radius, 2.5))
        painter.end()


class FireflySpeechBubble(_ThemedDesktopWidget):
    """Non-activating floating speech bubble anchored beside the desktop companion."""

    reply_requested = Signal(str, str)
    quick_reply_submitted = Signal(str)
    engaged_changed = Signal(bool)
    snooze_requested = Signal(int)

    _OUTER_MARGINS = (18, 18, 18, 22)
    _TAIL_HEIGHT = 8

    def __init__(self, owner: Live2DWindow):
        super().__init__(owner)
        self._message = ""
        self._topic = ""
        self._interactive = True
        self._quick_replies = []
        self._waiting = False
        self._pending_user_text = ""
        self._editing = False
        self._engaged = False
        self._hovered = False
        self._voice_holding = False
        self._click_through = bool(getattr(owner, "overlay_click_through", False))
        self._opacity = _clamp_overlay_opacity(getattr(owner, "overlay_opacity", DEFAULT_OVERLAY_OPACITY))
        self._duration_ms = 10000
        self._fade_animation = None
        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self.hide)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._apply_window_flags(owner.always_on_top)
        self.setMouseTracking(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(*self._OUTER_MARGINS)
        outer.setSpacing(0)

        self.card = _BubbleCanvas(self)
        self.card.setObjectName("speechBubbleCard")
        self.shadow = QGraphicsDropShadowEffect(self.card)
        self.shadow.setBlurRadius(22)
        self.shadow.setOffset(0, 6)
        self.card.setGraphicsEffect(self.shadow)

        layout = QVBoxLayout(self.card)
        layout.setSpacing(8)
        self._card_layout = layout
        self._set_card_margins("bottom")

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.dot = QLabel(self.card)
        self.dot.setObjectName("bubbleAvatar")
        self.dot.setFixedSize(20, 20)
        self.title = QLabel("流萤", self.card)
        self.title.setObjectName("bubbleTitle")
        self.live_badge = QLabel("LIVE", self.card)
        self.live_badge.setObjectName("bubbleLiveBadge")
        self.live_badge.setVisible(False)
        self.topic_label = QLabel("", self.card)
        self.topic_label.setObjectName("bubbleTopic")
        self.topic_label.setVisible(False)
        self.lock_badge = QLabel("穿透", self.card)
        self.lock_badge.setObjectName("bubbleLockBadge")
        self.lock_badge.setVisible(self._click_through)
        self.close_btn = QPushButton("×", self.card)
        self.close_btn.setObjectName("bubbleClose")
        self.close_btn.setFixedSize(22, 22)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("关闭")
        self.close_btn.clicked.connect(self.hide)
        head.addWidget(self.dot)
        head.addWidget(self.title)
        head.addWidget(self.live_badge)
        head.addWidget(self.topic_label)
        head.addWidget(self.lock_badge)
        head.addStretch(1)
        head.addWidget(self.close_btn)
        layout.addLayout(head)

        self.body = QLabel("", self.card)
        self.body.setObjectName("bubbleBody")
        self.body.setTextFormat(Qt.TextFormat.RichText)
        self.body.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.body.setWordWrap(True)
        layout.addWidget(self.body)

        self.quick_replies = QWidget(self.card)
        self.quick_reply_layout = QGridLayout(self.quick_replies)
        self.quick_reply_layout.setContentsMargins(0, 0, 0, 0)
        self.quick_reply_layout.setHorizontalSpacing(5)
        self.quick_reply_layout.setVerticalSpacing(5)
        self.quick_replies.setVisible(False)
        layout.addWidget(self.quick_replies)

        self.reply_row = QWidget(self.card)
        reply_layout = QHBoxLayout(self.reply_row)
        reply_layout.setContentsMargins(0, 0, 0, 0)
        reply_layout.setSpacing(5)
        self.reply_input = QLineEdit(self.reply_row)
        self.reply_input.setObjectName("bubbleReplyInput")
        self.reply_input.setPlaceholderText("说一句…")
        self.reply_input.setFixedHeight(26)
        self.reply_input.installEventFilter(self)
        self.reply_input.returnPressed.connect(self._submit_input)
        self.send_reply_btn = QPushButton("发", self.reply_row)
        self.send_reply_btn.setObjectName("bubbleReplySend")
        self.send_reply_btn.setFixedSize(28, 26)
        self.send_reply_btn.clicked.connect(self._submit_input)
        reply_layout.addWidget(self.reply_input, 1)
        reply_layout.addWidget(self.send_reply_btn)
        self.reply_row.setVisible(False)
        layout.addWidget(self.reply_row)

        self.footer_divider = QFrame(self.card)
        self.footer_divider.setObjectName("bubbleDivider")
        self.footer_divider.setFixedHeight(1)
        layout.addWidget(self.footer_divider)

        self.footer = QWidget(self.card)
        foot_layout = QHBoxLayout(self.footer)
        foot_layout.setContentsMargins(0, 0, 0, 0)
        foot_layout.setSpacing(6)
        self.reply_btn = QPushButton("接着聊 →", self.footer)
        self.reply_btn.setObjectName("bubblePrimary")
        self.reply_btn.setFixedHeight(26)
        self.reply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reply_btn.clicked.connect(self._on_reply)
        self.snooze_btn = QPushButton("静音 1h", self.footer)
        self.snooze_btn.setObjectName("bubbleGhost")
        self.snooze_btn.setFixedHeight(26)
        self.snooze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_btn.setToolTip("接下来 1 小时暂停自动看屏互动")
        self.snooze_btn.clicked.connect(self._on_snooze)
        foot_layout.addWidget(self.reply_btn)
        foot_layout.addStretch(1)
        foot_layout.addWidget(self.snooze_btn)
        layout.addWidget(self.footer)

        outer.addWidget(self.card)
        self._bind_theme_signals()

    def _set_card_margins(self, direction: str):
        tail = self._TAIL_HEIGHT
        left = 15 + (tail if direction == "left" else 0)
        right = 15 + (tail if direction == "right" else 0)
        bottom = 12 + (tail if direction == "bottom" else 0)
        self._card_layout.setContentsMargins(left, 12, right, bottom)
        self.card.set_tail(direction, self.card.tail_anchor)

    def _sync_interactive_controls(self):
        show_controls = bool(self._interactive and not self._click_through)
        self.lock_badge.setVisible(self._click_through)
        self.close_btn.setVisible(not self._click_through)
        self.footer.setVisible(show_controls)
        self.footer_divider.setVisible(show_controls)
        self.reply_row.setVisible(show_controls)
        self.quick_replies.setVisible(bool(show_controls and self._quick_replies))

    def _apply_window_flags(self, on_top: bool, accepts_focus: bool = False):
        effective_focus = bool(accepts_focus and not self._click_through)
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
        )
        if not effective_focus:
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus
        if on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self._click_through)
        if flags != self.windowFlags():
            was_visible = self.isVisible()
            self.setWindowFlags(flags)
            if was_visible:
                self.show()
        if self.isVisible():
            _apply_click_through_win32(self, self._click_through)
            if on_top:
                _raise_topmost_noactivate(self)

    def set_always_on_top(self, on_top: bool):
        self._apply_window_flags(on_top, accepts_focus=self._editing)

    def set_click_through(self, enabled: bool):
        next_state = bool(enabled)
        self._click_through = next_state
        if next_state:
            self._hovered = False
            if self._editing:
                self._editing = False
                self.clearFocus()
            if (
                self.isVisible()
                and not self._waiting
                and not self._voice_holding
                and not self._dismiss_timer.isActive()
            ):
                self._dismiss_timer.start(self._duration_ms)
        self._sync_interactive_controls()
        self._apply_window_flags(
            bool(getattr(self.owner, "always_on_top", True)),
            accepts_focus=(self._editing and not self._click_through),
        )
        if self.isVisible():
            self.setWindowOpacity(self._opacity / 100.0)
            self._fit_height()
            self.reposition()

    def set_overlay_opacity(self, opacity: int):
        self._opacity = _clamp_overlay_opacity(opacity)
        target = self._opacity / 100.0
        if self._fade_animation is not None:
            self._fade_animation.stop()
        self.setWindowOpacity(target)

    def apply_theme(self, theme: str, accent: str = "", firefly_theme: str = ""):
        resolved_form = self._resolve_firefly_theme(firefly_theme)
        t = resolve_menu_theme(theme, accent=accent, firefly_theme=resolved_form)
        self._bind_theme_signals()
        self.shadow.setColor(QColor(4, 10, 18, 105) if theme != "light" else QColor(18, 28, 24, 38))
        self.card.set_theme(theme, t["accent"], resolved_form)
        self.dot.setPixmap(_rounded_avatar_pixmap(20, t["ring"], resolved_form))
        self.setStyleSheet(f"""
            #speechBubbleCard {{ background: transparent; border: none; font-family: "Microsoft YaHei UI", "Segoe UI Variable Text", "Segoe UI", sans-serif; }}
            #bubbleAvatar {{ background: transparent; }}
            #bubbleTitle {{ color: {t["ink"]}; font-size: 12.5px; font-weight: 600; }}
            #bubbleLiveBadge {{ color: {t["accent"]}; background: {_rgba(t["accent"], 0.10)}; border: 1px solid {_rgba(t["accent"], 0.25)}; border-radius: 7px; padding: 1px 5px; font-size: 9.5px; font-weight: 700; }}
            #bubbleLockBadge {{ color: {t["accent"]}; background: {_rgba(t["accent"], 0.12)}; border: 1px solid {_rgba(t["accent"], 0.30)}; border-radius: 7px; padding: 1px 5px; font-size: 9.5px; font-weight: 600; }}
            #bubbleTopic {{ color: {t["ink_secondary"]}; background: {_rgba(t["accent"], 0.07 if theme != "light" else 0.06)}; border: 1px solid {_rgba(t["accent"], 0.20 if theme != "light" else 0.16)}; border-radius: 9px; padding: 2px 8px; font-size: 10.5px; }}
            #bubbleClose {{ color: {t["muted"]}; background: transparent; border: none; border-radius: 11px; font-size: 15px; padding: 0; }}
            #bubbleClose:hover {{ color: {t["ink"]}; background: {t["hover"]}; }}
            #bubbleBody {{ color: {t["ink"]}; font-size: 13.5px; }}
            #bubbleDivider {{ background: {t["divider"]}; border: none; }}
            #bubblePrimary {{ background: {t["primary_bg"]}; color: {t["accent"]}; border: 1px solid {t["active_border"]}; border-radius: 13px; padding: 0 12px; font-size: 11px; font-weight: 600; }}
            #bubblePrimary:hover {{ background: {t["primary_hover"]}; }}
            #bubbleGhost {{ background: transparent; color: {t["muted"]}; border: 1px solid transparent; border-radius: 13px; padding: 0 10px; font-size: 11px; }}
            #bubbleGhost:hover {{ color: {t["ink"]}; background: {t["hover"]}; border-color: {t["active_border"]}; }}
            #bubbleReplyInput {{ color: {t["ink"]}; background: {_rgba(t["accent"], 0.06)}; border: 1px solid {t["active_border"]}; border-radius: 12px; padding: 0 9px; font-size: 11px; }}
            #bubbleReplySend {{ color: {t["accent"]}; background: {t["primary_bg"]}; border: 1px solid {t["active_border"]}; border-radius: 12px; font-size: 11px; font-weight: 600; }}
            #bubbleQuickReply {{ color: {t["ink_secondary"]}; background: {_rgba(t["accent"], 0.07)}; border: 1px solid {_rgba(t["accent"], 0.22)}; border-radius: 11px; padding: 3px 7px; font-size: 10.5px; }}
            #bubbleQuickReply:hover {{ color: {t["ink"]}; background: {t["hover"]}; }}
        """)
        self.card.update()

    def _message_width(self, message: str) -> int:
        font = self.body.font()
        font.setPixelSize(14)
        metrics = QFontMetrics(font)
        longest = max((metrics.horizontalAdvance(line) for line in message.splitlines() or [""]), default=0)
        return max(216, min(292, longest + 48))

    def _set_topic(self, topic: str, width: int):
        clean_topic = topic.strip()
        if not clean_topic:
            self.topic_label.clear()
            self.topic_label.setVisible(False)
            return
        metrics = QFontMetrics(self.topic_label.font())
        available = max(42, width - 94)
        self.topic_label.setText(metrics.elidedText(clean_topic, Qt.TextElideMode.ElideRight, available))
        self.topic_label.setVisible(True)

    def show_message(self, message: str, *, topic: str = "", interactive: bool = True,
                     duration_ms: int = 10000, quick_replies: list[str] | None = None,
                     user_echo: str = "", live_watch: bool = False):
        was_visible = self.isVisible()
        if self._fade_animation is not None:
            self._fade_animation.stop()
        self._message = message
        self._topic = topic
        self.set_live_badge(live_watch)
        self._interactive = interactive
        self._duration_ms = max(2000, int(duration_ms))
        self._set_engaged(interactive)
        self._quick_replies = list(dict.fromkeys(
            item.strip()[:16] for item in (quick_replies or []) if isinstance(item, str) and item.strip()
        ))[:3]
        self._waiting = False
        self.refresh_theme()
        safe_message = html.escape(message).replace("\n", "<br/>")
        echo = f'<div style="color: #92a29f; font-size: 11px;">你：{html.escape(user_echo)}</div>' if user_echo else ""
        self.body.setText(echo + f'<div style="line-height: 138%;">{safe_message}</div>')
        width = self._message_width(message)
        self._set_topic(topic, width)
        self._sync_interactive_controls()
        self.card.setMinimumWidth(width)
        self.card.setMaximumWidth(width)
        self.setFixedWidth(width + self._OUTER_MARGINS[0] + self._OUTER_MARGINS[2])
        self._render_quick_replies(width)
        self._fit_height()
        self.reposition()
        target_opacity = self._opacity / 100.0
        if was_visible:
            self.setWindowOpacity(target_opacity)
            self.show()
        else:
            self.setWindowOpacity(0.0)
            self.show()
            self._fade_animation = QPropertyAnimation(self, b"windowOpacity", self)
            self._fade_animation.setDuration(160)
            self._fade_animation.setStartValue(0.0)
            self._fade_animation.setEndValue(target_opacity)
            self._fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._fade_animation.start()
        _apply_click_through_win32(self, self._click_through)
        if getattr(self.owner, "always_on_top", False):
            _raise_topmost_noactivate(self)
        if self._voice_holding:
            self._dismiss_timer.stop()
        else:
            self._dismiss_timer.start(self._duration_ms)

    def set_live_badge(self, visible: bool, label: str = "LIVE"):
        self.live_badge.setText(label)
        self.live_badge.setVisible(bool(visible))

    def open_live_ask(self, *, locked_label: str = ""):
        self.show_message(
            self._message or "我在看着呢，想聊刚才哪一幕？",
            topic=locked_label, interactive=True, duration_ms=60000,
            quick_replies=["刚才发生了什么", "刚才那下怎么样", "帮我总结一下"],
            live_watch=True,
        )
        self.reply_input.setPlaceholderText("问问流萤刚才发生了什么…")
        self._begin_editing(activate=True)

    def _render_quick_replies(self, card_width: int | None = None):
        while self.quick_reply_layout.count():
            item = self.quick_reply_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)
                widget.deleteLater()
        self.quick_replies.setVisible(bool(self._interactive and not self._click_through and self._quick_replies))
        target_width = card_width if card_width is not None else self.card.width()
        margins = self._card_layout.contentsMargins()
        horizontal_padding = max(32, margins.left() + margins.right() + 2)
        content_width = max(160, target_width - horizontal_padding)
        rows: list[list[str]] = []
        metrics = QFontMetrics(self.reply_input.font())
        for index, text in enumerate(self._quick_replies):
            if (
                rows
                and len(rows[-1]) == 1
                and metrics.horizontalAdvance(rows[-1][0]) + metrics.horizontalAdvance(text) + 24
                <= content_width
            ):
                rows[-1].append(text)
            else:
                rows.append([text])
        for row, texts in enumerate(rows):
            cell_width = (
                (content_width - 5) // 2
                if len(texts) == 2 else content_width
            )
            column_span = 2 if len(texts) == 1 else 1
            for column, text in enumerate(texts):
                button = QPushButton(text, self.quick_replies)
                button.setObjectName("bubbleQuickReply")
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                button.setMinimumWidth(0)
                button.setFixedWidth(cell_width)
                button.setMinimumHeight(25)
                button.setText(metrics.elidedText(text, Qt.TextElideMode.ElideRight, cell_width - 14))
                button.setToolTip(text)
                button.clicked.connect(lambda _checked=False, value=text: self._submit_reply(value))
                self.quick_reply_layout.addWidget(button, row, column, 1, column_span)

    def _begin_editing(self, *, activate: bool = True):
        if self._click_through:
            return
        if not self._editing:
            self._editing = True
            self._apply_window_flags(self.owner.always_on_top, accepts_focus=True)
        self._set_engaged(True)
        self._dismiss_timer.stop()
        self.show()
        if activate:
            self.activateWindow()
            self._focus_reply_input()

    def _focus_reply_input(self):
        if self.isVisible() and self._editing:
            self.activateWindow()
            self.reply_input.setFocus(Qt.FocusReason.MouseFocusReason)

    def _restore_non_activating(self):
        self._editing = False
        self._apply_window_flags(self.owner.always_on_top, accepts_focus=False)
        self._set_engaged(self._hovered or self._waiting)
        if self.isVisible() and not self._waiting and not self._hovered and not self._voice_holding:
            self._dismiss_timer.start(self._duration_ms)

    def _submit_input(self):
        self._submit_reply(self.reply_input.text())
        self.reply_input.clear()

    def _submit_reply(self, text: str):
        text = " ".join(str(text or "").split()).strip()
        if not text or self._waiting or not self._interactive:
            return
        self._waiting = True
        self._pending_user_text = text
        self._dismiss_timer.stop()
        self._quick_replies = []
        self.quick_replies.setVisible(False)
        self.body.setText(f'<div style="color: #92a29f; font-size: 11px;">你：{html.escape(text)}</div><div style="line-height: 138%;">流萤正在想……</div>')
        self._set_engaged(True)
        self._fit_height()
        self.reposition()
        self.quick_reply_submitted.emit(text)

    def set_waiting_status(self, status: str):
        if not self._waiting or not status:
            return
        echo = (
            f'<div style="color: #92a29f; font-size: 11px;">你：{html.escape(self._pending_user_text)}</div>'
            if self._pending_user_text else ""
        )
        self.body.setText(echo + f'<div style="line-height: 138%;">流萤{html.escape(status)}</div>')
        self._fit_height()
        self.reposition()

    def set_waiting(self, waiting: bool):
        self._waiting = bool(waiting)
        self.reply_input.setEnabled(not self._waiting)
        self.send_reply_btn.setEnabled(not self._waiting)
        if self._waiting:
            self._dismiss_timer.stop()
            self._quick_replies = []
            self.quick_replies.setVisible(False)
            self._set_engaged(True)
            self._fit_height()
            self.reposition()

    def update_reply(self, message: str, *, mood: str = "", quick_replies: list[str] | None = None,
                     user_echo: str = ""):
        self._message = message
        self._waiting = False
        self._quick_replies = list(quick_replies or [])[:3]
        echo = f'<div style="color: #92a29f; font-size: 11px;">你：{html.escape(user_echo)}</div>' if user_echo else ""
        self.body.setText(echo + f'<div style="line-height: 138%;">{html.escape(message).replace(chr(10), "<br/>")}</div>')
        self.reply_input.setEnabled(True)
        self.send_reply_btn.setEnabled(True)
        if mood and hasattr(self.owner, "set_mood"):
            self.owner.set_mood(mood)
        width = self._message_width(message)
        self._set_topic(self._topic, width)
        self.card.setMinimumWidth(width)
        self.card.setMaximumWidth(width)
        self.setFixedWidth(width + self._OUTER_MARGINS[0] + self._OUTER_MARGINS[2])
        self._render_quick_replies(width)
        self._restore_non_activating()
        self._fit_height()
        self.reposition()

    def set_status(self, status: str, user_echo: str = ""):
        if not self._message:
            return
        echo = f'<div style="color: #92a29f; font-size: 11px;">你：{html.escape(user_echo)}</div>' if user_echo else ""
        self.body.setText(
            echo + f'<div style="line-height: 138%;">{html.escape(self._message).replace(chr(10), "<br/>")}</div>'
            f'<div style="color: #92a29f; font-size: 10px; margin-top: 4px;">{html.escape(status)}</div>'
        )
        self.reply_input.setEnabled(True)
        self.send_reply_btn.setEnabled(True)
        self._waiting = False
        self._set_engaged(True)
        self._fit_height()
        self.reposition()

    def _fit_height(self):
        card_width = self.card.maximumWidth()
        if card_width <= 0 or card_width > 10000:
            card_width = max(216, self.card.width())
        margins = self._card_layout.contentsMargins()
        body_width = max(120, card_width - margins.left() - margins.right())
        # Reset prior height bounds before measuring; QLabel.heightForWidth() clamps to minimumHeight().
        self.body.setMinimumHeight(0)
        self.body.setMaximumHeight(16777215)
        self.body.ensurePolished()
        self.body.setFixedWidth(body_width)
        self.body.updateGeometry()
        body_height = self.body.heightForWidth(body_width)
        if body_height > 0:
            self.body.setMinimumHeight(body_height)
            self.body.setMaximumHeight(body_height)
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)
        self._card_layout.invalidate()
        self._card_layout.activate()
        outer_layout = self.layout()
        if outer_layout is not None:
            outer_layout.invalidate()
            outer_layout.activate()
            total_w = card_width + self._OUTER_MARGINS[0] + self._OUTER_MARGINS[2]
            total_h = outer_layout.heightForWidth(total_w)
            if total_h <= 0:
                total_h = outer_layout.sizeHint().height()
            if total_h > 0:
                self.setFixedSize(total_w, total_h)
                return
        self.adjustSize()

    def _set_engaged(self, engaged: bool):
        engaged = bool(engaged)
        if engaged == self._engaged:
            return
        self._engaged = engaged
        self.engaged_changed.emit(engaged)
        companion = getattr(self.owner, "screen_companion", None)
        if companion is not None:
            companion.bubble_engaged = engaged

    def reposition(self):
        if not self.owner:
            return
        self._bind_theme_signals()
        owner_geo = self.owner.frameGeometry()
        screen = QApplication.screenAt(owner_geo.center()) or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        w, h = self.width(), self.height()
        outer_left, outer_top, outer_right, outer_bottom = self._OUTER_MARGINS
        head_ratio = 0.54 if getattr(self.owner, "mirrored", False) else 0.46
        head_x = owner_geo.left() + int(owner_geo.width() * head_ratio)
        head_y = owner_geo.top() + int(owner_geo.height() * 0.24)
        x = owner_geo.center().x() - w // 2
        y = owner_geo.top() - h + outer_bottom + min(24, int(owner_geo.height() * 0.09))
        direction = "bottom"
        if y < geo.top() + 4:
            left_x = owner_geo.left() - w + outer_right + 8
            if left_x >= geo.left() + 4:
                direction = "right"
                x = left_x
            else:
                direction = "left"
                x = owner_geo.right() - outer_left - 8
            y = head_y - int(h * 0.32)
        prev_direction = self.card.tail_direction
        if direction != prev_direction:
            self._set_card_margins(direction)
            if self._interactive and self._quick_replies:
                self._render_quick_replies(self.card.maximumWidth())
            self._fit_height()
            w, h = self.width(), self.height()
            if direction == "bottom":
                x = owner_geo.center().x() - w // 2
            elif direction == "right":
                x = owner_geo.left() - w + outer_right + 8
            else:
                x = owner_geo.right() - outer_left - 8
            y = head_y - int(h * 0.32) if direction != "bottom" else (
                owner_geo.top() - h + outer_bottom + min(24, int(owner_geo.height() * 0.09))
            )
        if direction == "bottom":
            x = owner_geo.center().x() - w // 2
        x = max(geo.left() - outer_left + 4, min(x, geo.right() - w + outer_right - 4))
        y = max(geo.top() - outer_top + 4, min(y, geo.bottom() - h + outer_bottom - 4))
        if direction == "bottom":
            self.card.set_tail(direction, head_x - (x + outer_left))
        else:
            self.card.set_tail(direction, head_y - (y + outer_top))
        target = QPoint(x, y)
        if self.pos() != target:
            self.move(target)

    def enterEvent(self, event):
        self._hovered = True
        self._set_engaged(True)
        self._dismiss_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        if (
            self.isVisible() and not self._waiting
            and not self._editing and not self.reply_input.hasFocus()
        ):
            self._set_engaged(False)
            if not self._voice_holding:
                self._dismiss_timer.start(self._duration_ms)
        super().leaveEvent(event)

    def set_voice_hold(self, holding: bool):
        next_holding = bool(holding)
        if next_holding == self._voice_holding:
            return
        self._voice_holding = next_holding
        if next_holding:
            self._dismiss_timer.stop()
        elif (
            self.isVisible()
            and not self._waiting
            and not self._hovered
            and not self._editing
            and not self.reply_input.hasFocus()
        ):
            tail_ms = max(4000, min(self._duration_ms, 8000))
            self._dismiss_timer.start(tail_ms)

    def _on_reply(self):
        msg, topic = self._message, self._topic
        self.hide()
        self.reply_requested.emit(msg, topic)

    def _on_snooze(self):
        self.hide()
        self.snooze_requested.emit(60)

    def eventFilter(self, watched, event):
        if watched is self.reply_input and event.type() == QEvent.Type.MouseButtonPress:
            self._begin_editing()
            self._focus_reply_input()
        if watched is self.reply_input and event.type() == QEvent.Type.FocusIn:
            self._begin_editing(activate=False)
        if watched is self.reply_input and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.reply_input.clear()
                self._restore_non_activating()
                self.clearFocus()
                return True
        return super().eventFilter(watched, event)

    def closeEvent(self, event):
        self._dismiss_timer.stop()
        if self._fade_animation is not None:
            self._fade_animation.stop()
        self._set_engaged(False)
        super().closeEvent(event)

    def hideEvent(self, event):
        self._hovered = False
        self._set_engaged(False)
        self._restore_non_activating()
        if not self._waiting:
            companion = getattr(self.owner, "screen_companion", None)
            session = getattr(companion, "session", None)
            if session is not None:
                session.jpeg_bytes = b""
                if hasattr(session, "frame_jpegs"):
                    session.frame_jpegs = []
        super().hideEvent(event)


class Live2DPage(QWebEnginePage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False,
        )

    def javaScriptConsoleMessage(self, level, message, line, source):
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            print(f"Live2D JavaScript: {message} ({source}:{line})", flush=True)


class Live2DWindow(QWidget):
    conversation_requested = Signal()

    _WM_ENTERSIZEMOVE = 0x0231
    _WM_EXITSIZEMOVE = 0x0232
    _OVERLAY_HOTKEY_ID = _OVERLAY_HOTKEY_ID
    _FOCUS_THROTTLE_MS = 33
    _GLOBAL_FOCUS_POLL_MS = 50
    _DRAG_MOVE_COALESCE_MS = 8
    _BUBBLE_REPOSITION_MS = 16
    _SYSTEM_MOVE_GUARD_MS = 120
    _HEALTH_CHECK_DELAY_MS = 1200
    _RECOVERY_WINDOW_S = 60.0
    _MAX_RECOVERIES_PER_WINDOW = 3
    _HIT_TEST_FAST_MS = 16
    _HIT_TEST_IDLE_MS = 80
    _HIT_TEST_LOW_LOAD_MS = 120
    _HIT_TEST_NEAR_MARGIN = 48
    _HIT_MASK_MOTION_REFRESH_MS = 500
    _FULL_MOTION_MOODS = frozenset({"ignite", "smile", "watch", "cute"})

    def __init__(self, url: str, *, check: bool = False, screenshot: Path | None = None, data_root: Path = DATA_ROOT):
        super().__init__()
        self._url = url
        self.check = check
        self.screenshot = screenshot
        self.ready = False
        self._recovering = False
        self._hit_mask: HitMask | None = None
        self._hit_mask_generation = 0
        self._pet_click_through = False
        self._hit_mask_force_refresh = False
        self._hit_mask_refresh_timer = QTimer(self)
        self._hit_mask_refresh_timer.setSingleShot(True)
        self._hit_mask_refresh_timer.timeout.connect(self._request_hit_mask)
        self._hit_mask_motion_timer = QTimer(self)
        self._hit_mask_motion_timer.setInterval(self._HIT_MASK_MOTION_REFRESH_MS)
        self._hit_mask_motion_timer.timeout.connect(lambda: self._request_hit_mask(force=True))
        self._hit_test_timer = QTimer(self)
        self._hit_test_timer.setInterval(self._HIT_TEST_IDLE_MS)
        self._hit_test_timer.timeout.connect(self._poll_hit_region)
        self._recovery_timestamps: list[float] = []
        self._health_check_seq = 0
        self._health_check_mood = ""
        self._health_check_frames: int | None = None
        self._health_check_timer = QTimer(self)
        self._health_check_timer.setSingleShot(True)
        self._health_check_timer.setInterval(self._HEALTH_CHECK_DELAY_MS)
        self._health_check_timer.timeout.connect(self._verify_frame_progress)
        self.verifying = False
        self.press_position = None
        self.window_position = None
        self.dragged = False
        self.pending_tap = None
        self.tap_timer = QTimer(self)
        self.tap_timer.setSingleShot(True)
        self.tap_timer.timeout.connect(self._fire_pending_tap)
        self._position_save_timer = QTimer(self)
        self._position_save_timer.setSingleShot(True)
        self._position_save_timer.setInterval(150)
        self._position_save_timer.timeout.connect(self._persist_position)
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.setInterval(self._FOCUS_THROTTLE_MS)
        self._focus_timer.timeout.connect(self._flush_pending_focus)
        self._pending_focus: tuple[float, float] | None = None
        self._last_focus_at = 0.0
        self._low_load = False
        self._game_hwnd = 0
        self._display_changed = False
        self._foreground_timer = QTimer(self, interval=1000)
        self._foreground_timer.timeout.connect(self._sync_game_overlay)
        self._overlay_retry = QTimer(self, interval=1600, singleShot=True)
        self._overlay_retry.timeout.connect(self._restore_game_overlay)
        self._global_focus_timer = QTimer(self)
        self._global_focus_timer.setInterval(self._GLOBAL_FOCUS_POLL_MS)
        self._global_focus_timer.timeout.connect(self._poll_global_mouse_focus)
        self._global_focus_active = False
        self._last_polled_cursor_pos: QPoint | None = None
        self._last_polled_window_geo: QRect | None = None
        self._drag_move_timer = QTimer(self)
        self._drag_move_timer.setSingleShot(True)
        self._drag_move_timer.setInterval(self._DRAG_MOVE_COALESCE_MS)
        self._drag_move_timer.timeout.connect(self._flush_pending_drag_move)
        self._pending_drag_pos: QPoint | None = None
        self._last_drag_move_at = 0.0
        self._bubble_reposition_timer = QTimer(self)
        self._bubble_reposition_timer.setSingleShot(True)
        self._bubble_reposition_timer.setInterval(self._BUBBLE_REPOSITION_MS)
        self._bubble_reposition_timer.timeout.connect(self._flush_bubble_reposition)
        self._last_bubble_reposition_at = 0.0
        self._system_move_active = False
        self._system_move_pending = False
        self._system_move_guard_timer = QTimer(self)
        self._system_move_guard_timer.setSingleShot(True)
        self._system_move_guard_timer.setInterval(self._SYSTEM_MOVE_GUARD_MS)
        self._system_move_guard_timer.timeout.connect(self._clear_system_move_pending)
        self._drag_optimizing = False
        self._mood_sync_generation = 0
        self.state = {}
        self.current_mood = "idle"
        self._mood_reset_timer = QTimer(self)
        self._mood_reset_timer.setSingleShot(True)
        self._mood_reset_timer.timeout.connect(self._reset_temporary_mood)
        self.data_root = data_root
        self.conversation_window = None
        self.desktop_menu = None
        self.speech_bubble: FireflySpeechBubble | None = None
        self.live_watch_bar: FireflyLiveWatchBar | None = None
        self._notifying_live_watch = False
        self._was_live_watch_active = False
        self._bubble_present_seq = 0
        self._voice_sync_timer: QTimer | None = None
        self._reply_present_seq = 0
        self._reply_voice_sync_timer: QTimer | None = None
        self.screen_companion: ScreenCompanionController | None = None
        self.companion_bubble_duration_ms = 11000
        self.restart_requested = False
        self.settings = QSettings(str(data_root / "desktop.ini"), QSettings.Format.IniFormat)
        self._game_detector = GameCompatibility(data_root)
        self.manual_game_mode = not check and self.settings.value("manual_game_mode", False, type=bool)
        self.game_compatibility = False
        saved_skin = "classic" if check else self.settings.value("skin", "classic")
        self.skin = saved_skin if saved_skin in SKIN_LABELS else "classic"
        self.always_on_top = True if check else self.settings.value("always_on_top", True, type=bool)
        saved_fps = normalize_game_fps(self.settings.value("game_fps"))
        self.game_fps = DEFAULT_GAME_FPS if check or saved_fps is None else saved_fps
        saved_mirror_mode = str(self.settings.value("mirror_mode", "auto") or "auto").strip()
        self.mirror_mode = "normal" if check else (
            saved_mirror_mode if saved_mirror_mode in {"auto", "normal", "mirrored"} else "auto"
        )
        self.mirrored = False
        saved_follow_range = normalize_mouse_follow_range(
            self.settings.value("mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE),
        )
        self.mouse_follow_range = DEFAULT_MOUSE_FOLLOW_RANGE if check else (
            saved_follow_range if saved_follow_range is not None else DEFAULT_MOUSE_FOLLOW_RANGE
        )
        self.overlay_click_through = False
        self.overlay_opacity = DEFAULT_OVERLAY_OPACITY
        self.overlay_toggle_hotkey = ""
        self._registered_hotkey_hwnd = 0
        self._registered_hotkey_spec = ""
        if not check:
            prefs_ini = QSettings(str(data_root / "preferences.ini"), QSettings.Format.IniFormat)
            raw_ct = prefs_ini.value("overlay_click_through", False)
            if isinstance(raw_ct, bool):
                self.overlay_click_through = raw_ct
            elif isinstance(raw_ct, str):
                self.overlay_click_through = raw_ct.strip().lower() == "true"
            self.overlay_opacity = _clamp_overlay_opacity(
                prefs_ini.value("overlay_opacity", DEFAULT_OVERLAY_OPACITY),
            )
            try:
                self.overlay_toggle_hotkey, _, _ = parse_overlay_hotkey(
                    prefs_ini.value("overlay_toggle_hotkey", ""),
                )
            except ValueError:
                self.overlay_toggle_hotkey = ""
        self.setWindowTitle("FireFlyCCW · 流萤")
        # Keep mouse interaction without taking the foreground from a fullscreen game.
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if self.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setToolTip("单击互动 · 双击对话 · 左键拖动 · 滚轮缩放 · 右键菜单")
        width = 430 if check else int(self.settings.value("width", 430))
        self.resize(max(240, min(900, width)), round(max(240, min(900, width)) * 0.7))
        screen = QApplication.primaryScreen().availableGeometry()
        default_position = QPoint(screen.right() - self.width() - 35, screen.bottom() - self.height() - 35)
        position = default_position if check else self.settings.value("position", default_position)
        self.move(position if isinstance(position, QPoint) else default_position)
        if not any(s.availableGeometry().intersects(self.geometry()) for s in QApplication.screens()):
            self.move(default_position)
        self.mirrored = self._should_mirror_for_screen(use_hysteresis=False)

        self.view = QWebEngineView(self)
        self.view.setStyleSheet("background: transparent;")
        self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.view.setAutoFillBackground(False)
        page = Live2DPage(self.view)
        page.setBackgroundColor(QColor(0, 0, 0, 0))
        self.view.setPage(page)
        page.renderProcessTerminated.connect(self._on_render_process_terminated)
        self.view.loadFinished.connect(self.loaded)
        self.view.setGeometry(self.rect())
        self.poll = QTimer(self)
        self.poll.setInterval(250)
        self.poll.timeout.connect(self.read_state)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(lambda: self.failed("Live2D 加载超过 60 秒"))
        self.deadline.start(60000)
        self.view.load(QUrl(url))
        if not check:
            self.screen_companion = ScreenCompanionController(
                self,
                screen_provider=self._companion_screen,
                model_factory=self._companion_model,
                on_usage=self._record_companion_usage,
                on_metrics=self._record_companion_metrics,
                data_root=self.data_root,
            )
            self.screen_companion.memoryUpdated.connect(self._on_companion_memory_updated)
            self.screen_companion.interactionReady.connect(self._on_companion_interaction)
            self.screen_companion.loadingRequested.connect(self._on_companion_loading)
            self.screen_companion.notice.connect(self._on_companion_notice)
            self.screen_companion.bubbleReplyReady.connect(self._on_bubble_reply_ready)
            self.screen_companion.bubbleReplyStarted.connect(self._on_bubble_reply_started)
            self.screen_companion.bubbleReplyStatus.connect(self._on_bubble_reply_status)
            self.screen_companion.bubbleReplyFailed.connect(self._on_bubble_reply_failed)
            if hasattr(self.screen_companion, "liveWatchStateChanged"):
                self.screen_companion.liveWatchStateChanged.connect(self._on_live_watch_state_changed)
            self._sync_game_compatibility()
            if sys.platform == "win32":
                self._foreground_timer.start()

    def _on_companion_memory_updated(self, _kind: str):
        conv = self.conversation_window
        bridge = getattr(conv, "bridge", None) if conv is not None else None
        signal = getattr(bridge, "memoryUpdated", None)
        if signal is not None:
            try:
                signal.emit("chat")
            except RuntimeError:
                pass

    def loaded(self, success: bool):
        if success:
            self.poll.start()
        else:
            self.failed("Live2D 页面加载失败")

    def _set_pet_click_through(self, enabled: bool) -> bool:
        next_state = bool(enabled)
        if next_state == bool(getattr(self, "_pet_click_through", False)):
            return next_state
        self._pet_click_through = next_state
        _apply_click_through_win32(self, next_state)
        return next_state

    def _is_desktop_menu_open(self) -> bool:
        menu = getattr(self, "desktop_menu", None)
        if not _is_qt_alive(menu):
            return False
        try:
            return bool(menu.isVisible())
        except (AttributeError, RuntimeError, TypeError):
            return False

    def _is_local_point_on_pet(self, x: float, y: float) -> bool:
        mask = getattr(self, "_hit_mask", None)
        if getattr(self, "check", False) or not getattr(self, "ready", False) or mask is None:
            return True
        if not hasattr(self, "width") or not hasattr(self, "height"):
            return True
        return mask.contains(
            x, y, float(self.width()), float(self.height()), mirrored=bool(getattr(self, "mirrored", False)),
        )

    def _sync_hit_click_through(self, global_pos: QPoint | None = None) -> bool:
        if not hasattr(self, "width") or not hasattr(self, "height"):
            return Live2DWindow._set_pet_click_through(self, False)
        pos = global_pos if global_pos is not None else self._cursor_global_pos()
        cursor_inside = self.frameGeometry().contains(pos)
        local = self.mapFromGlobal(pos) if cursor_inside else QPoint(-1, -1)
        is_dragging = getattr(self, "_is_drag_in_progress", None)
        menu_open = getattr(self, "_is_desktop_menu_open", None)
        want_ct = should_window_click_through(
            mask=getattr(self, "_hit_mask", None),
            cursor_inside=cursor_inside,
            local_x=float(local.x()),
            local_y=float(local.y()),
            width=float(self.width()),
            height=float(self.height()),
            mirrored=bool(getattr(self, "mirrored", False)),
            ready=bool(getattr(self, "ready", False)),
            dragging=bool(getattr(self, "press_position", None) is not None or (is_dragging and is_dragging())),
            menu_open=menu_open() if menu_open else Live2DWindow._is_desktop_menu_open(self),
            check_mode=bool(getattr(self, "check", False)),
            enabled=True,
        )
        self._set_pet_click_through(want_ct)
        return want_ct

    def _poll_hit_region(self) -> None:
        if getattr(self, "check", False) or not self.isVisible():
            return
        pos = self._cursor_global_pos()
        self._sync_hit_click_through(pos)
        margin = Live2DWindow._HIT_TEST_NEAR_MARGIN
        near_rect = self.frameGeometry().adjusted(-margin, -margin, margin, margin)
        low_load = getattr(self, "_low_load", False)
        if near_rect.contains(pos):
            target = 33 if low_load else Live2DWindow._HIT_TEST_FAST_MS
        else:
            target = Live2DWindow._HIT_TEST_LOW_LOAD_MS if low_load else Live2DWindow._HIT_TEST_IDLE_MS
        timer = getattr(self, "_hit_test_timer", None)
        if timer is not None and timer.interval() != target:
            timer.setInterval(target)

    def _sync_hit_test_timer(self) -> None:
        timer = getattr(self, "_hit_test_timer", None)
        if timer is None:
            return
        if (
            not getattr(self, "check", False)
            and getattr(self, "ready", False)
            and getattr(self, "_hit_mask", None) is not None
            and self.isVisible()
        ):
            if not timer.isActive():
                timer.start()
        else:
            timer.stop()
            self._set_pet_click_through(False)

    def _stop_hit_testing(self) -> None:
        # Invalidate WebEngine callbacks still queued for the previous window state.
        self._hit_mask_generation = getattr(self, "_hit_mask_generation", 0) + 1
        self._hit_mask_force_refresh = False
        for name in ("_hit_test_timer", "_hit_mask_refresh_timer", "_hit_mask_motion_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
        set_click_through = getattr(self, "_set_pet_click_through", None)
        if set_click_through is not None:
            set_click_through(False)

    def _schedule_hit_mask_refresh(self, delay_ms: int = 150, *, force: bool = False) -> None:
        if getattr(self, "check", False) or not getattr(self, "ready", False):
            return
        self._hit_mask_force_refresh = bool(getattr(self, "_hit_mask_force_refresh", False) or force)
        timer = getattr(self, "_hit_mask_refresh_timer", None)
        if timer is not None:
            timer.start(max(0, int(delay_ms)))

    def _request_hit_mask(self, *, force: bool | None = None) -> None:
        is_dragging = getattr(self, "_is_drag_in_progress", None)
        if (
            getattr(self, "check", False)
            or not getattr(self, "ready", False)
            or getattr(self, "_recovering", False)
            or (is_dragging and is_dragging())
            or not self.isVisible()
        ):
            return
        use_force = getattr(self, "_hit_mask_force_refresh", False) if force is None else bool(force)
        self._hit_mask_force_refresh = False
        generation = getattr(self, "_hit_mask_generation", 0)

        def accept_current(raw):
            if _is_qt_alive(self) and generation == getattr(self, "_hit_mask_generation", 0):
                self._accept_hit_mask(raw)

        flag = "true" if use_force else "false"
        self.view.page().runJavaScript(
            "(() => { const api = window.fireAgentLive2D; "
            f"const m = api && typeof api.getHitMask === 'function' ? api.getHitMask({flag}) : null; "
            "return m ? JSON.stringify(m) : ''; })()",
            accept_current,
        )

    def _accept_hit_mask(self, raw) -> bool:
        mask = HitMask.from_payload(raw)
        if mask is None:
            return False
        self._hit_mask = mask
        sync_timer = getattr(self, "_sync_hit_test_timer", None)
        if sync_timer is not None:
            sync_timer()
        sync_hit = getattr(self, "_sync_hit_click_through", None)
        if sync_hit is not None:
            sync_hit()
        return True

    def _sync_hit_mask_motion_timer(self, mood: str) -> None:
        timer = getattr(self, "_hit_mask_motion_timer", None)
        if timer is None:
            return
        if (
            mood in Live2DWindow._FULL_MOTION_MOODS
            and getattr(self, "ready", False)
            and not getattr(self, "check", False)
            and self.isVisible()
        ):
            if not timer.isActive():
                timer.start()
        else:
            timer.stop()

    def _refresh_mood_hit_mask(self, mood: str) -> None:
        schedule = getattr(self, "_schedule_hit_mask_refresh", None)
        if schedule is not None:
            schedule(300, force=True)
        sync_motion = getattr(self, "_sync_hit_mask_motion_timer", None)
        if sync_motion is not None:
            sync_motion(mood)

    def failed(self, message: str):
        self.ready = False
        self._recovering = False
        self._hit_mask = None
        Live2DWindow._stop_hit_testing(self)
        self.poll.stop()
        self.deadline.stop()
        health_timer = getattr(self, "_health_check_timer", None)
        if health_timer is not None:
            health_timer.stop()
        print(message, flush=True)
        self.setToolTip(message)
        if self.check:
            QApplication.instance().exit(1)

    def _on_render_process_terminated(self, *_args):
        self._recover_renderer("WebEngine 渲染进程退出", pending_mood=getattr(self, "current_mood", "idle"))

    def _recover_renderer(self, reason: str, *, pending_mood: str | None = None) -> bool:
        self._hit_mask = None
        Live2DWindow._stop_hit_testing(self)
        if getattr(self, "check", False):
            self.failed(reason)
            return False
        target_mood = pending_mood or getattr(self, "_pending_mood", None) or getattr(self, "current_mood", "idle")
        if getattr(self, "_recovering", False):
            self._pending_mood = target_mood
            return True
        now = time.monotonic()
        window_s = getattr(self, "_RECOVERY_WINDOW_S", 60.0)
        max_retries = getattr(self, "_MAX_RECOVERIES_PER_WINDOW", 3)
        history = [ts for ts in getattr(self, "_recovery_timestamps", []) if now - ts < window_s]
        if len(history) >= max_retries:
            self._recovery_timestamps = history
            self.failed(f"{reason}（已达自动恢复上限）")
            return False
        history.append(now)
        self._recovery_timestamps = history
        logger.warning("Recovering Live2D renderer: %s", reason)
        self._recovering = True
        self.ready = False
        self._pending_mood = target_mood
        self.state = {}
        self._drag_optimizing = False
        self._system_move_active = False
        self._system_move_pending = False
        health_timer = getattr(self, "_health_check_timer", None)
        if health_timer is not None:
            health_timer.stop()
        view = getattr(self, "view", None)
        if view is not None and hasattr(view, "setUpdatesEnabled"):
            view.setUpdatesEnabled(True)
        deadline = getattr(self, "deadline", None)
        if deadline is not None:
            deadline.start(60000)
        poll = getattr(self, "poll", None)
        if poll is not None:
            poll.start()
        url = getattr(self, "_url", "")
        if view is not None and url and hasattr(view, "load"):
            view.load(QUrl(url))
        return True

    def _probe_renderer_health(self, mood: str) -> None:
        if getattr(self, "check", False) or getattr(self, "_recovering", False):
            return
        view = getattr(self, "view", None)
        page = view.page() if view is not None and callable(getattr(view, "page", None)) else None
        run_js = getattr(page, "runJavaScript", None) if page is not None else None
        if not callable(run_js):
            return
        seq = getattr(self, "_health_check_seq", 0) + 1
        self._health_check_seq = seq
        self._health_check_mood = mood
        self._health_check_frames = None
        health_timer = getattr(self, "_health_check_timer", None)
        if health_timer is not None:
            health_timer.stop()
        run_js(
            "(() => { const api = window.fireAgentLive2D; "
            "return api && typeof api.health === 'function' ? JSON.stringify(api.health()) : ''; })()",
            lambda raw, expected=seq, target=mood: self._on_health_probe(raw, seq=expected, mood=target),
        )

    def _on_health_probe(self, raw, *, seq: int, mood: str) -> None:
        if seq != getattr(self, "_health_check_seq", 0) or getattr(self, "_recovering", False) or getattr(self, "check", False):
            return
        if not isinstance(raw, str) or not raw:
            self._recover_renderer("Live2D 渲染脚本无响应", pending_mood=mood)
            return
        try:
            health = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            self._recover_renderer("Live2D 健康检查数据异常", pending_mood=mood)
            return
        if not isinstance(health, dict) or not health.get("ready") or health.get("disposed") or health.get("contextLost") or health.get("error"):
            reason = str(health.get("error") or "Live2D 渲染上下文异常") if isinstance(health, dict) else "Live2D 渲染状态异常"
            self._recover_renderer(reason, pending_mood=mood)
            return
        if health.get("hidden"):
            return
        if health.get("paused") and not self._is_drag_in_progress():
            self.command("setPaused", False)
            self.command("setMood", mood)
        self._health_check_frames = int(health.get("frames", 0))
        health_timer = getattr(self, "_health_check_timer", None)
        if health_timer is not None and self.isVisible() and not self._is_drag_in_progress():
            health_timer.start()

    def _verify_frame_progress(self) -> None:
        if (
            not getattr(self, "ready", False)
            or getattr(self, "_recovering", False)
            or getattr(self, "check", False)
            or not self.isVisible()
            or self._is_drag_in_progress()
        ):
            return
        before = getattr(self, "_health_check_frames", None)
        if before is None:
            return
        view = getattr(self, "view", None)
        page = view.page() if view is not None and callable(getattr(view, "page", None)) else None
        run_js = getattr(page, "runJavaScript", None) if page is not None else None
        if not callable(run_js):
            return
        seq = getattr(self, "_health_check_seq", 0)
        mood = getattr(self, "_health_check_mood", "") or getattr(self, "current_mood", "idle")
        run_js(
            "(() => { const api = window.fireAgentLive2D; "
            "return api && typeof api.health === 'function' ? JSON.stringify(api.health()) : ''; })()",
            lambda raw, expected=seq, prev=before, target=mood: self._on_frame_progress(
                raw, seq=expected, before=prev, mood=target,
            ),
        )

    def _on_frame_progress(self, raw, *, seq: int, before: int, mood: str) -> None:
        if seq != getattr(self, "_health_check_seq", 0) or getattr(self, "_recovering", False) or getattr(self, "check", False):
            return
        if not self.isVisible() or self._is_drag_in_progress():
            return
        if not isinstance(raw, str) or not raw:
            self._recover_renderer("Live2D 渲染帧检测无响应", pending_mood=mood)
            return
        try:
            health = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            self._recover_renderer("Live2D 渲染帧检测异常", pending_mood=mood)
            return
        if (
            not isinstance(health, dict)
            or not health.get("ready")
            or health.get("disposed")
            or health.get("contextLost")
            or health.get("error")
            or (not health.get("hidden") and int(health.get("frames", 0)) <= before)
        ):
            self._recover_renderer("Live2D 渲染帧停滞", pending_mood=mood)

    def command(self, method: str, *args):
        if self.ready:
            arguments = ", ".join(json.dumps(value, ensure_ascii=True) for value in args)
            self.view.page().runJavaScript(f"window.fireAgentLive2D.{method}({arguments})")

    def _fire_pending_tap(self):
        if self.pending_tap is None:
            return
        x, y = self.pending_tap
        self.pending_tap = None
        self.tap(x, y)

    def tap(self, x: float, y: float):
        if not self.ready:
            return
        arguments = ", ".join(json.dumps(value, ensure_ascii=True) for value in (x, y))
        self.view.page().runJavaScript(
            f"window.fireAgentLive2D.tap({arguments})",
            self._accept_tap,
        )

    def _schedule_mood_reset(self, mood: str):
        if mood in PERSISTENT_MOODS:
            self._mood_reset_timer.stop()
        else:
            self._mood_reset_timer.start(ACTION_RESET_MS.get(mood, DEFAULT_MOOD_RESET_MS))

    def _reset_temporary_mood(self):
        if self.current_mood in PERSISTENT_MOODS:
            return
        self._mood_sync_generation = getattr(self, "_mood_sync_generation", 0) + 1
        self.current_mood = "idle"
        if self.desktop_menu is not None:
            try:
                self.desktop_menu.sync_mood("idle")
            except RuntimeError:
                pass
        if self.ready:
            self.view.page().runJavaScript(
                'if (window.fireAgentLive2DState?.lastMood !== "idle") window.fireAgentLive2D?.setMood?.("idle");'
            )
        Live2DWindow._refresh_mood_hit_mask(self, "idle")

    def _accept_tap(self, mood):
        if isinstance(mood, str) and mood:
            self._mood_sync_generation = getattr(self, "_mood_sync_generation", 0) + 1
            self.current_mood = mood
            self._schedule_mood_reset(mood)
            if self.desktop_menu is not None:
                try:
                    self.desktop_menu.sync_mood(mood)
                except RuntimeError:
                    pass
            Live2DWindow._refresh_mood_hit_mask(self, mood)

    def set_mood(self, mood: str):
        self._mood_sync_generation = getattr(self, "_mood_sync_generation", 0) + 1
        self.current_mood = mood
        self._schedule_mood_reset(mood)
        if getattr(self, "_drag_optimizing", False) and not getattr(self, "_system_move_active", False):
            end_opt = getattr(self, "_end_drag_optimization", None)
            if end_opt is not None:
                end_opt()
        view = getattr(self, "view", None)
        if (view is not None and hasattr(view, "updatesEnabled")
                and not view.updatesEnabled() and not getattr(self, "_system_move_active", False)
                and hasattr(view, "setUpdatesEnabled")):
            view.setUpdatesEnabled(True)
        if not getattr(self, "ready", False):
            self._pending_mood = mood
            poll = getattr(self, "poll", None)
            if (
                not getattr(self, "check", False)
                and not getattr(self, "_recovering", False)
                and getattr(self, "_url", "")
                and (poll is None or not poll.isActive())
            ):
                self._recover_renderer("Live2D 未就绪", pending_mood=mood)
        self.command("setMood", mood)
        if getattr(self, "ready", False) and not getattr(self, "check", False):
            probe = getattr(self, "_probe_renderer_health", None)
            if callable(probe):
                probe(mood)
        if view is not None and callable(getattr(view, "update", None)):
            view.update()
        menu = getattr(self, "desktop_menu", None)
        if menu is not None:
            try:
                menu.sync_mood(mood)
            except RuntimeError:
                pass
        Live2DWindow._refresh_mood_hit_mask(self, mood)

    def set_lip_sync_level(self, level: float):
        self.command("setLipSyncLevel", level)

    def apply_voice_lip_sync(self, level: float):
        if not getattr(self, "ready", False) or not self.isVisible() or getattr(self, "_render_paused", False):
            return
        self.set_lip_sync_level(level)

    def is_voice_enabled(self) -> bool:
        conv = getattr(self, "conversation_window", None)
        vc = getattr(conv, "voice_controller", None)
        return bool(vc is not None and vc.is_enabled())

    def toggle_voice_enabled(self) -> bool:
        conv = getattr(self, "conversation_window", None)
        vc = getattr(conv, "voice_controller", None)
        if vc is None:
            return False
        return bool(vc.toggle_enabled())

    def _speak_companion(
        self,
        message: str,
        *,
        mood: str = "",
        source_id: str = "companion",
        on_ready=None,
    ) -> bool:
        conv = getattr(self, "conversation_window", None)
        vc = getattr(conv, "voice_controller", None)
        if vc is not None and message:
            return bool(vc.speak_companion(message, mood=mood, source_id=source_id, on_ready=on_ready))
        return False

    def on_voice_state_changed(self, raw: str):
        try:
            state = json.loads(raw) if isinstance(raw, str) else {}
        except ValueError:
            return
        if not isinstance(state, dict):
            return
        source_id = str(state.get("source_id") or "")
        is_companion = source_id.startswith("companion")
        is_loading_prompt = source_id == "companion:loading"
        holding = bool(state.get("active")) and is_companion
        speaking_now = bool(state.get("speaking")) and is_companion and not is_loading_prompt
        was_speaking = bool(getattr(self, "_companion_voice_speaking", False))
        self._companion_voice_speaking = speaking_now

        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None and hasattr(bubble, "set_voice_hold"):
            bubble.set_voice_hold(holding)

        companion = getattr(self, "screen_companion", None)
        if companion is not None:
            if hasattr(companion, "set_voice_busy"):
                companion.set_voice_busy(holding and not is_loading_prompt)
            if speaking_now and not was_speaking and hasattr(companion, "mark_voice_playback_started"):
                companion.mark_voice_playback_started()

    def read_state(self):
        self.view.page().runJavaScript("JSON.stringify(window.fireAgentLive2DState || {})", self.accept_state)

    def accept_state(self, raw):
        if not isinstance(raw, str):
            return
        try:
            state = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            logger.debug("Ignoring invalid Live2D state JSON")
            return
        if not isinstance(state, dict):
            logger.debug("Ignoring non-object Live2D state")
            return
        self.state = state
        if self.state.get("error"):
            self.failed(self.state["error"])
            return
        # A game can occlude the window before Chromium draws its first frame.
        if not self.state.get("ready") or (self.state.get("frames", 0) < 3 and not self.game_compatibility):
            return
        if not self.ready:
            self.ready = True
            self._recovering = False
            if getattr(self, "_low_load", False):
                self.command("setLowLoad", True, self.game_fps)
            pending = getattr(self, "_pending_mood", None)
            self._pending_mood = None
            self._update_auto_mirror(force_sync=True, use_hysteresis=False)
            if self.skin != "classic":
                if self.skin in self.state.get("availableSkins", []):
                    self.command("setSkin", self.skin)
                else:
                    logger.warning("%s未能加载，当前使用%s", SKIN_LABELS[self.skin], SKIN_LABELS["classic"])
                    self.skin = "classic"
            if self.desktop_menu is not None:
                self.desktop_menu.sync_skin()
            sync_follow = getattr(self, "_sync_global_focus_timer", None)
            if sync_follow is not None:
                sync_follow()
            if pending:
                self.set_mood(pending)
            print(f"Live2D ready: {self.state.get('modelName')}", flush=True)
            schedule = getattr(self, "_schedule_hit_mask_refresh", None)
            if not self.check and schedule is not None:
                schedule(0, force=True)
                generation = getattr(self, "_hit_mask_generation", 0)

                def refresh_after_settle():
                    if _is_qt_alive(self) and self.ready and generation == getattr(self, "_hit_mask_generation", 0):
                        schedule(0, force=True)

                QTimer.singleShot(450, refresh_after_settle)
        if self.check:
            if not self.verifying:
                self.verifying = True
                self.command("setMood", "happy")
                self.command("focus", self.width() / 2, self.height() / 2)
                self.set_lip_sync_level(0.65)
                QTimer.singleShot(1800, self.finish_check)
        else:
            self.poll.stop()
            self.deadline.stop()

    def finish_check(self):
        self.poll.stop()
        self.deadline.stop()
        passed = (
            self.state.get("webgl") and self.state.get("frames", 0) > 5
            and self.state.get("expressionApplied") and self.state.get("lastMood") == "happy"
            and self.state.get("mouth", 0) > 0.4 and self.state.get("lastFocus")
            and not self.state.get("error")
        )
        if passed and self.screenshot:
            self.screenshot.parent.mkdir(parents=True, exist_ok=True)
            passed = self.view.grab().save(str(self.screenshot))
        print(json.dumps(self.state, ensure_ascii=True), flush=True)
        print("PASS: Live2D WebGL / expression / focus / lip sync" if passed else "FAIL: Live2D render check", flush=True)
        QApplication.instance().exit(0 if passed else 1)

    def resizeEvent(self, event):
        if hasattr(self, "view"):
            self.view.setGeometry(self.rect())
        update_mirror = getattr(self, "_update_auto_mirror", None)
        if update_mirror is not None:
            update_mirror()
        self._schedule_bubble_reposition(immediate=True)
        reposition_bar = getattr(self, "_reposition_live_watch_bar", None)
        if reposition_bar is not None:
            reposition_bar()
        if getattr(self, "ready", False):
            self._schedule_hit_mask_refresh(150, force=True)
        super().resizeEvent(event)

    def moveEvent(self, event):
        update_mirror = getattr(self, "_update_auto_mirror", None)
        if update_mirror is not None:
            update_mirror()
        self._schedule_bubble_reposition(immediate=False)
        self._reposition_live_watch_bar()
        if not self.check and self.isVisible():
            self._position_save_timer.start()
        super().moveEvent(event)

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32" and ctypes is not None and bytes(eventType) == b"windows_generic_MSG":
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
            except (TypeError, ValueError, OSError):
                msg = None
            if msg is not None:
                if msg.message == 0x007E:  # WM_DISPLAYCHANGE, e.g. a game switching resolution
                    self._display_changed = True
                if msg.message == _WM_HOTKEY and int(msg.wParam) == self._OVERLAY_HOTKEY_ID:
                    QTimer.singleShot(0, lambda: self.toggle_overlay_click_through(notify_toast=True))
                    return True, 0
                if msg.message == self._WM_ENTERSIZEMOVE:
                    self._system_move_active = True
                    self._clear_system_move_pending()
                    self._begin_drag_optimization()
                elif msg.message == self._WM_EXITSIZEMOVE:
                    self._system_move_active = False
                    self._end_drag_optimization()
        return super().nativeEvent(eventType, message)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_hit_test_timer()
        if getattr(self, "ready", False) and not getattr(self, "check", False):
            self._sync_hit_mask_motion_timer(getattr(self, "current_mood", "idle"))
            if getattr(self, "_hit_mask", None) is None:
                self._schedule_hit_mask_refresh(0, force=True)
            else:
                self._sync_hit_click_through()
        if not getattr(self, "check", False) and getattr(self, "overlay_toggle_hotkey", ""):
            self._sync_overlay_hotkey_registration()
        sync_follow = getattr(self, "_sync_global_focus_timer", None)
        if sync_follow is not None:
            sync_follow()

    def set_game_fps(self, fps: int):
        self.game_fps = fps
        self.settings.setValue("game_fps", fps)
        self.settings.sync()
        if self._low_load:
            self.command("setLowLoad", True, fps)

    def set_manual_game_mode(self, enabled: bool):
        self.manual_game_mode = enabled
        self.settings.setValue("manual_game_mode", enabled)
        self.settings.sync()
        self._sync_game_overlay()

    def _sync_game_compatibility(self):
        active = self.manual_game_mode or self._game_detector.detected()
        if active == self.game_compatibility:
            return
        self.game_compatibility = active
        self._overlay_retry.stop()
        self._game_hwnd = 0
        self._display_changed = True
        if self.desktop_menu is not None:
            self.desktop_menu.close()
        self.screen_companion.set_game_compatibility(active)

    def _set_game_load(self, reduced: bool):
        self._low_load = reduced
        self.command("setLowLoad", reduced, self.game_fps)
        self._cancel_pending_focus()
        self._global_focus_timer.setInterval(150 if reduced else self._GLOBAL_FOCUS_POLL_MS)
        if self.conversation_window is not None:
            self.conversation_window._set_page_class("game-in-foreground", reduced)

    def _sync_game_overlay(self):
        self._sync_game_compatibility()
        if sys.platform != "win32":
            self._set_game_load(False)
            return
        if not self.isVisible() or self.isMinimized() or self._is_drag_in_progress():
            return
        hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if not hwnd:
            return
        reduced = needs_low_load(get_foreground_context())
        switched = reduced != self._low_load
        if switched:
            self._set_game_load(reduced)
        if switched or self._display_changed or (reduced and hwnd != self._game_hwnd):
            self._game_hwnd = hwnd if reduced else 0
            self._display_changed = False
            self._overlay_retry.stop()
            self._restore_game_overlay()
            if reduced and not self.game_compatibility:
                # A game can recreate its swap chain just after taking the foreground.
                self._overlay_retry.start()

    def _restore_game_overlay(self):
        if not self.isVisible() or self.isMinimized() or self._is_drag_in_progress():
            return
        if self._game_hwnd and self._game_hwnd != ctypes.windll.user32.GetForegroundWindow():
            return
        # A resolution or monitor change can leave the avatar outside the desktop.
        if not any(s.geometry().contains(self.frameGeometry().center()) for s in QApplication.screens()):
            area = QApplication.primaryScreen().availableGeometry()
            self.move(max(area.left(), area.right() - self.width() - 35),
                      max(area.top(), area.bottom() - self.height() - 35))
        if self.always_on_top and not self.game_compatibility:
            for widget in (self, self.speech_bubble, self.live_watch_bar):
                _raise_topmost_noactivate(widget)
        if self.ready:
            self.view.update()
            if not self._low_load:
                self.command("resumeVisible")
                self._probe_renderer_health(self.current_mood)

    def _is_drag_in_progress(self) -> bool:
        return bool(
            getattr(self, "dragged", False)
            or getattr(self, "_system_move_active", False)
            or getattr(self, "_system_move_pending", False)
            or getattr(self, "_drag_optimizing", False)
        )

    def _cancel_pending_focus(self):
        self._pending_focus = None
        timer = getattr(self, "_focus_timer", None)
        if timer is not None:
            timer.stop()

    def _schedule_focus(self, x: float, y: float):
        if not getattr(self, "ready", False) or self._is_drag_in_progress():
            return
        now = time.monotonic()
        elapsed_ms = (now - getattr(self, "_last_focus_at", 0.0)) * 1000.0
        timer = getattr(self, "_focus_timer", None)
        if timer is None or (not timer.isActive() and elapsed_ms >= self._FOCUS_THROTTLE_MS):
            self._pending_focus = None
            self._last_focus_at = now
            self.command("focus", x, y)
            return
        self._pending_focus = (x, y)
        if not timer.isActive():
            remaining = max(1, int(round(self._FOCUS_THROTTLE_MS - elapsed_ms)))
            timer.start(remaining)

    def _flush_pending_focus(self):
        coords = getattr(self, "_pending_focus", None)
        self._pending_focus = None
        if coords is None or not getattr(self, "ready", False) or self._is_drag_in_progress():
            return
        self._last_focus_at = time.monotonic()
        self.command("focus", coords[0], coords[1])

    def _cursor_global_pos(self) -> QPoint:
        return QCursor.pos()

    def _is_cursor_in_follow_range(self, global_pos: QPoint) -> bool:
        follow_range = getattr(self, "mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE)
        if follow_range == MOUSE_FOLLOW_FULLSCREEN:
            return True
        geo = self.frameGeometry()
        if follow_range <= 0:
            return geo.contains(global_pos)
        dx = max(geo.left() - global_pos.x(), 0, global_pos.x() - geo.right())
        dy = max(geo.top() - global_pos.y(), 0, global_pos.y() - geo.bottom())
        return (dx * dx + dy * dy) <= (follow_range * follow_range)

    def _sync_global_focus_timer(self) -> None:
        timer = getattr(self, "_global_focus_timer", None)
        if timer is None:
            return
        should_run = (
            not getattr(self, "check", False)
            and getattr(self, "mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE) != 0
            and getattr(self, "ready", False)
            and self.isVisible()
        )
        if should_run:
            if not timer.isActive():
                timer.start()
        else:
            timer.stop()
            self._last_polled_cursor_pos = None
            self._last_polled_window_geo = None

    def _poll_global_mouse_focus(self) -> None:
        if (
            getattr(self, "mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE) == 0
            or not getattr(self, "ready", False)
            or not self.isVisible()
            or self._is_drag_in_progress()
        ):
            return
        pos = self._cursor_global_pos()
        geo = self.frameGeometry()
        if pos == getattr(self, "_last_polled_cursor_pos", None) and geo == getattr(self, "_last_polled_window_geo", None):
            return
        self._last_polled_cursor_pos = QPoint(pos)
        self._last_polled_window_geo = QRect(geo)
        if self._is_cursor_in_follow_range(pos):
            local = self.mapFromGlobal(pos)
            self._global_focus_active = True
            self._schedule_focus(float(local.x()), float(local.y()))
        elif getattr(self, "_global_focus_active", False):
            self._global_focus_active = False
            self._cancel_pending_focus()
            self.command("resetFocus")

    def set_mouse_follow_range(self, value: int) -> int:
        normalized = normalize_mouse_follow_range(value)
        if normalized is None:
            normalized = DEFAULT_MOUSE_FOLLOW_RANGE
        self.mouse_follow_range = normalized
        self._last_polled_cursor_pos = None
        self._last_polled_window_geo = None
        self._sync_global_focus_timer()
        if normalized == 0:
            if (
                getattr(self, "_global_focus_active", False)
                and not self.frameGeometry().contains(self._cursor_global_pos())
            ):
                self._global_focus_active = False
                self._cancel_pending_focus()
                if getattr(self, "ready", False):
                    self.command("resetFocus")
        else:
            self._poll_global_mouse_focus()
        if not getattr(self, "check", False):
            self.settings.setValue("mouse_follow_range", normalized)
            self.settings.sync()
        return normalized

    def _clear_system_move_pending(self):
        self._system_move_pending = False
        timer = getattr(self, "_system_move_guard_timer", None)
        if timer is not None:
            timer.stop()

    def _begin_drag_optimization(self):
        self._cancel_pending_focus()
        if getattr(self, "_drag_optimizing", False):
            return
        self._drag_optimizing = True
        view = getattr(self, "view", None)
        if view is not None:
            view.setUpdatesEnabled(False)
        if getattr(self, "ready", False):
            self.command("setPaused", True)

    def _end_drag_optimization(self):
        self._clear_system_move_pending()
        was_optimizing = getattr(self, "_drag_optimizing", False)
        self._drag_optimizing = False
        if not was_optimizing:
            return
        view = getattr(self, "view", None)
        if view is not None:
            view.setUpdatesEnabled(True)
            view.update()
        if getattr(self, "ready", False):
            self.command("setPaused", False)
        update_mirror = getattr(self, "_update_auto_mirror", None)
        if update_mirror is not None:
            update_mirror()
        self._schedule_bubble_reposition(immediate=True)
        if not getattr(self, "check", False) and self.isVisible():
            timer = getattr(self, "_position_save_timer", None)
            if timer is not None:
                timer.start()
            sync_hit = getattr(self, "_sync_hit_click_through", None)
            if sync_hit is not None:
                sync_hit()
            if getattr(self, "_hit_mask_force_refresh", False):
                self._schedule_hit_mask_refresh(0, force=True)

    def _schedule_drag_move(self, target: QPoint):
        now = time.monotonic()
        elapsed_ms = (now - getattr(self, "_last_drag_move_at", 0.0)) * 1000.0
        timer = getattr(self, "_drag_move_timer", None)
        if timer is None or (not timer.isActive() and elapsed_ms >= self._DRAG_MOVE_COALESCE_MS):
            self._pending_drag_pos = None
            self._last_drag_move_at = now
            self.move(target)
            return
        self._pending_drag_pos = target
        if not timer.isActive():
            remaining = max(1, int(round(self._DRAG_MOVE_COALESCE_MS - elapsed_ms)))
            timer.start(remaining)

    def _flush_pending_drag_move(self):
        timer = getattr(self, "_drag_move_timer", None)
        if timer is not None:
            timer.stop()
        target = getattr(self, "_pending_drag_pos", None)
        self._pending_drag_pos = None
        if target is None:
            return
        self._last_drag_move_at = time.monotonic()
        self.move(target)

    def _schedule_bubble_reposition(self, *, immediate: bool = False):
        bubble = getattr(self, "speech_bubble", None)
        timer = getattr(self, "_bubble_reposition_timer", None)
        if bubble is None or not bubble.isVisible():
            if timer is not None:
                timer.stop()
            return
        now = time.monotonic()
        elapsed_ms = (now - getattr(self, "_last_bubble_reposition_at", 0.0)) * 1000.0
        if immediate or timer is None or (not timer.isActive() and elapsed_ms >= self._BUBBLE_REPOSITION_MS):
            if timer is not None:
                timer.stop()
            self._last_bubble_reposition_at = now
            bubble.reposition()
            return
        if not timer.isActive():
            remaining = max(1, int(round(self._BUBBLE_REPOSITION_MS - elapsed_ms)))
            timer.start(remaining)

    def _flush_bubble_reposition(self):
        bubble = getattr(self, "speech_bubble", None)
        if bubble is None or not bubble.isVisible():
            return
        self._last_bubble_reposition_at = time.monotonic()
        bubble.reposition()
        reposition_bar = getattr(self, "_reposition_live_watch_bar", None)
        if reposition_bar is not None:
            reposition_bar()

    def _reposition_live_watch_bar(self):
        bar = getattr(self, "live_watch_bar", None)
        if bar is not None and bar.isVisible():
            bar.reposition()

    def _clear_drag_state(self):
        self.tap_timer.stop()
        drag_timer = getattr(self, "_drag_move_timer", None)
        if drag_timer is not None:
            drag_timer.stop()
        self._pending_drag_pos = None
        cancel_focus = getattr(self, "_cancel_pending_focus", None)
        if cancel_focus is not None:
            cancel_focus()
        self.press_position = None
        self.window_position = None
        self.dragged = False
        self.pending_tap = None

    def _start_system_move(self) -> bool:
        handle = self.windowHandle()
        if handle is None or not hasattr(handle, "startSystemMove"):
            return False
        try:
            started = bool(handle.startSystemMove())
        except RuntimeError:
            started = False
        if started:
            self._clear_drag_state()
            self._system_move_pending = True
            guard_timer = getattr(self, "_system_move_guard_timer", None)
            if guard_timer is not None:
                guard_timer.start()
            self._position_save_timer.start()
        return started

    def _persist_position(self):
        if self.check:
            return
        self.settings.setValue("position", self.pos())
        self.settings.sync()

    def _ignore_transparent_event(self, event) -> bool:
        hit_test = getattr(self, "_is_local_point_on_pet", None)
        if hit_test is None or not hasattr(event, "position"):
            return False
        point = event.position()
        if hit_test(point.x(), point.y()):
            return False
        event.ignore()
        self._sync_hit_click_through()
        return True

    def mousePressEvent(self, event):
        button = event.button()
        if button not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return
        if Live2DWindow._ignore_transparent_event(self, event):
            return
        if button == Qt.MouseButton.LeftButton:
            self._cancel_pending_focus()
            if not getattr(self, "_system_move_active", False):
                self._end_drag_optimization()
            set_click_through = getattr(self, "_set_pet_click_through", None)
            if set_click_through is not None:
                set_click_through(False)
            self.tap_timer.stop()
            self.pending_tap = None
            self.dragged = False
            self.press_position = event.globalPosition().toPoint()
            self.window_position = self.pos()
        else:
            self._cancel_pending_focus()
            self.tap_timer.stop()
            self.pending_tap = None
            if (getattr(self, "_drag_optimizing", False)
                    or getattr(self, "_system_move_active", False)
                    or getattr(self, "_system_move_pending", False)):
                self._system_move_active = False
                self._end_drag_optimization()
            self.show_menu(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event):
        buttons = event.buttons()
        if self.press_position is not None and buttons & Qt.MouseButton.LeftButton:
            current = event.globalPosition().toPoint()
            delta = current - self.press_position
            if not self.dragged and delta.x() * delta.x() + delta.y() * delta.y() >= 36:
                self.dragged = True
                if self._start_system_move():
                    return
                begin_opt = getattr(self, "_begin_drag_optimization", None)
                if begin_opt is not None:
                    begin_opt()
            if self.dragged:
                target = self.window_position + delta
                schedule_move = getattr(self, "_schedule_drag_move", None)
                if schedule_move is not None:
                    schedule_move(target)
                else:
                    self.move(target)
        elif not (buttons & Qt.MouseButton.LeftButton):
            is_dragging = getattr(self, "_is_drag_in_progress", None)
            if is_dragging is not None and is_dragging():
                return
            schedule_focus = getattr(self, "_schedule_focus", None)
            self._global_focus_active = True
            if hasattr(event, "globalPosition"):
                self._last_polled_cursor_pos = event.globalPosition().toPoint()
                frame_geo = getattr(self, "frameGeometry", None)
                if callable(frame_geo):
                    self._last_polled_window_geo = frame_geo()
            if schedule_focus is not None:
                schedule_focus(event.position().x(), event.position().y())
            else:
                self.command("focus", event.position().x(), event.position().y())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.dragged:
                flush_move = getattr(self, "_flush_pending_drag_move", None)
                if flush_move is not None:
                    flush_move()
            if self.press_position is not None and not self.dragged:
                self.pending_tap = (event.position().x(), event.position().y())
                interval = max(220, min(280, QApplication.doubleClickInterval()))
                self.tap_timer.start(interval)
            self.press_position = None
            self.window_position = None
            self.dragged = False
            if not getattr(self, "_system_move_active", False):
                end_opt = getattr(self, "_end_drag_optimization", None)
                if end_opt is not None:
                    end_opt()
            sync_hit = getattr(self, "_sync_hit_click_through", None)
            if callable(sync_hit):
                sync_hit()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if Live2DWindow._ignore_transparent_event(self, event):
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._clear_drag_state()
            if not getattr(self, "_system_move_active", False):
                self._end_drag_optimization()
            self.conversation_requested.emit()
            event.accept()

    def leaveEvent(self, event):
        if getattr(self, "mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE) != 0:
            self._last_polled_cursor_pos = None
            poll = getattr(self, "_poll_global_mouse_focus", None)
            if poll is not None:
                poll()
            super().leaveEvent(event)
            return
        self._cancel_pending_focus()
        self._global_focus_active = False
        if not self._is_drag_in_progress():
            self.command("resetFocus")
        super().leaveEvent(event)

    def hideEvent(self, event):
        if hasattr(self, "_overlay_retry"):
            self._overlay_retry.stop()
            self._game_hwnd = 0
        timer = getattr(self, "_global_focus_timer", None)
        if timer is not None:
            timer.stop()
        self._global_focus_active = False
        self._last_polled_cursor_pos = None
        self._last_polled_window_geo = None
        self._system_move_active = False
        self._clear_drag_state()
        self._end_drag_optimization()
        Live2DWindow._stop_hit_testing(self)
        super().hideEvent(event)

    def wheelEvent(self, event):
        if Live2DWindow._ignore_transparent_event(self, event):
            return
        self.scale(1.08 if event.angleDelta().y() > 0 else 1 / 1.08)

    def scale(self, factor: float):
        width = max(240, min(900, round(self.width() * factor)))
        self.set_width(width)

    def set_width(self, width: int):
        self.resize(width, round(width * 0.7))
        self._reposition_live_watch_bar()
        if not self.check:
            self.settings.setValue("width", width)
            self.settings.sync()

    def _should_mirror_for_screen(self, *, use_hysteresis: bool = True) -> bool:
        if getattr(self, "check", False):
            return False
        mode = getattr(self, "mirror_mode", "auto")
        if mode == "mirrored":
            return True
        if mode == "normal":
            return False
        app = QApplication.instance()
        if app is None:
            return bool(getattr(self, "mirrored", False))
        center = self.frameGeometry().center()
        screen = QApplication.screenAt(center) or QApplication.primaryScreen()
        if screen is None:
            return bool(getattr(self, "mirrored", False))
        geo = screen.availableGeometry()
        if geo.width() <= 0:
            return bool(getattr(self, "mirrored", False))
        midpoint = geo.left() + geo.width() / 2.0
        if not use_hysteresis:
            return center.x() >= midpoint
        hysteresis = min(40.0, max(16.0, geo.width() * 0.03))
        if getattr(self, "mirrored", False):
            return center.x() >= midpoint - hysteresis
        return center.x() >= midpoint + hysteresis

    def _update_auto_mirror(self, *, force_sync: bool = False, use_hysteresis: bool = True) -> bool:
        target = self._should_mirror_for_screen(use_hysteresis=use_hysteresis)
        changed = target != bool(getattr(self, "mirrored", False))
        self.mirrored = target
        if (changed or force_sync) and getattr(self, "ready", False):
            self.command("setMirrored", self.mirrored)
        if changed:
            self._schedule_bubble_reposition(immediate=True)
            sync_hit = getattr(self, "_sync_hit_click_through", None)
            if sync_hit is not None:
                sync_hit()
        return self.mirrored

    def set_skin(self, skin: str):
        if not self.ready or skin not in SKIN_LABELS:
            return
        if skin not in self.state.get("availableSkins", ["classic"]):
            return
        self.command("setSkin", skin)
        self.skin = skin
        schedule = getattr(self, "_schedule_hit_mask_refresh", None)
        if schedule is not None:
            schedule(250, force=True)
        if self.desktop_menu is not None:
            self.desktop_menu.sync_skin()
        if not self.check:
            self.settings.setValue("skin", skin)
            self.settings.sync()

    def set_mirror_mode(self, mode: str) -> str:
        target = str(mode or "auto").strip()
        if target not in {"auto", "normal", "mirrored"}:
            target = "auto"
        self.mirror_mode = target
        self._update_auto_mirror(use_hysteresis=False)
        if self.desktop_menu is not None:
            try:
                self.desktop_menu.sync_mirror_mode(self.mirror_mode)
            except RuntimeError:
                pass
        if not self.check:
            self.settings.setValue("mirror_mode", self.mirror_mode)
            self.settings.sync()
        return self.mirror_mode

    def set_always_on_top(self, enabled: bool):
        visible = self.isVisible()
        self.always_on_top = enabled
        self._unregister_overlay_hotkey()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        # Changing window flags can recreate the HWND without WS_EX_TRANSPARENT.
        self._pet_click_through = False
        if visible:
            self.show()
        if getattr(self, "overlay_toggle_hotkey", ""):
            self._sync_overlay_hotkey_registration()
        if self.speech_bubble is not None:
            self.speech_bubble.set_always_on_top(enabled)
        if self.live_watch_bar is not None:
            self.live_watch_bar.set_always_on_top(enabled)
        self.settings.setValue("always_on_top", enabled)
        self.settings.sync()

    def _persist_overlay_settings(self, *, click_through=None, opacity=None, hotkey=None):
        if getattr(self, "check", False):
            return
        conv = getattr(self, "conversation_window", None)
        prefs_bridge = getattr(conv, "preferences", None) if conv is not None else None
        if prefs_bridge is not None and hasattr(prefs_bridge, "sync_overlay_from_desktop") and hotkey is None:
            prefs_bridge.sync_overlay_from_desktop(click_through=click_through, opacity=opacity)
            return
        prefs = QSettings(str(self.data_root / "preferences.ini"), QSettings.Format.IniFormat)
        if click_through is not None:
            prefs.setValue("overlay_click_through", bool(click_through))
        if opacity is not None:
            prefs.setValue("overlay_opacity", _clamp_overlay_opacity(opacity))
        if hotkey is not None:
            prefs.setValue("overlay_toggle_hotkey", str(hotkey))
        prefs.sync()

    def _sync_overlay_menu(self):
        menu = getattr(self, "desktop_menu", None)
        if menu is not None and hasattr(menu, "sync_overlay_state"):
            try:
                menu.sync_overlay_state(
                    bool(getattr(self, "overlay_click_through", False)),
                    _clamp_overlay_opacity(getattr(self, "overlay_opacity", DEFAULT_OVERLAY_OPACITY)),
                    str(getattr(self, "overlay_toggle_hotkey", "")),
                )
            except RuntimeError:
                pass

    def set_overlay_click_through(
        self, enabled: bool, *, persist: bool = True, notify_toast: bool = False,
    ) -> bool:
        next_state = bool(enabled)
        self.overlay_click_through = next_state
        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None and hasattr(bubble, "set_click_through"):
            bubble.set_click_through(next_state)
        bar = getattr(self, "live_watch_bar", None)
        if bar is not None and hasattr(bar, "set_click_through"):
            bar.set_click_through(next_state)
        self._sync_overlay_menu()
        if persist:
            self._persist_overlay_settings(click_through=next_state)
        if notify_toast:
            bubble_visible = bool(bubble is not None and bubble.isVisible())
            if not bubble_visible:
                toast = (
                    "已锁定气泡穿透，打游戏不会挡住鼠标啦"
                    if next_state else "已解除气泡穿透，现在可以正常点击气泡"
                )
                self.show_speech_bubble(
                    toast,
                    interactive=False,
                    duration_ms=1800,
                    speak=False,
                    sync_with_voice=False,
                )
        return next_state

    def toggle_overlay_click_through(self, *, notify_toast: bool = False) -> bool:
        return self.set_overlay_click_through(
            not bool(getattr(self, "overlay_click_through", False)),
            persist=True,
            notify_toast=notify_toast,
        )

    def set_overlay_opacity(self, opacity: int, *, persist: bool = True) -> int:
        clamped = _clamp_overlay_opacity(opacity)
        self.overlay_opacity = clamped
        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None and hasattr(bubble, "set_overlay_opacity"):
            bubble.set_overlay_opacity(clamped)
        bar = getattr(self, "live_watch_bar", None)
        if bar is not None and hasattr(bar, "set_overlay_opacity"):
            bar.set_overlay_opacity(clamped)
        self._sync_overlay_menu()
        if persist:
            self._persist_overlay_settings(opacity=clamped)
        return clamped

    def _unregister_overlay_hotkey(self) -> None:
        hwnd = int(getattr(self, "_registered_hotkey_hwnd", 0) or 0)
        if hwnd:
            _unregister_global_hotkey_win32(hwnd, self._OVERLAY_HOTKEY_ID)
        self._registered_hotkey_hwnd = 0
        self._registered_hotkey_spec = ""

    def _sync_overlay_hotkey_registration(self) -> tuple[bool, str]:
        spec = str(getattr(self, "overlay_toggle_hotkey", "") or "")
        if not spec:
            self._unregister_overlay_hotkey()
            return True, ""
        try:
            canonical, mod_bits, vk = parse_overlay_hotkey(spec)
        except ValueError as error:
            return False, str(error)
        if sys.platform != "win32":
            self._registered_hotkey_spec = canonical
            return True, ""
        hwnd = int(self.winId())
        if not hwnd:
            return False, "窗口尚未就绪，无法注册全局快捷键。"
        if self._registered_hotkey_hwnd == hwnd and self._registered_hotkey_spec == canonical:
            return True, ""
        old_hwnd = int(getattr(self, "_registered_hotkey_hwnd", 0) or 0)
        old_spec = str(getattr(self, "_registered_hotkey_spec", "") or "")
        if old_hwnd:
            _unregister_global_hotkey_win32(old_hwnd, self._OVERLAY_HOTKEY_ID)
            self._registered_hotkey_hwnd = 0
            self._registered_hotkey_spec = ""
        if _register_global_hotkey_win32(hwnd, self._OVERLAY_HOTKEY_ID, mod_bits, vk):
            self._registered_hotkey_hwnd = hwnd
            self._registered_hotkey_spec = canonical
            return True, ""
        if old_spec:
            try:
                prev_canonical, prev_mods, prev_vk = parse_overlay_hotkey(old_spec)
                if _register_global_hotkey_win32(hwnd, self._OVERLAY_HOTKEY_ID, prev_mods, prev_vk):
                    self._registered_hotkey_hwnd = hwnd
                    self._registered_hotkey_spec = prev_canonical
            except ValueError:
                pass
        return False, f"全局快捷键 {canonical} 注册失败，可能已被其他程序占用，请更换组合键。"

    def set_overlay_hotkey(self, spec: str, *, persist: bool = True) -> tuple[bool, str]:
        try:
            canonical, _, _ = parse_overlay_hotkey(spec)
        except ValueError as error:
            return False, str(error)
        previous = str(getattr(self, "overlay_toggle_hotkey", "") or "")
        self.overlay_toggle_hotkey = canonical
        ok, err = self._sync_overlay_hotkey_registration()
        if not ok:
            self.overlay_toggle_hotkey = previous
            return False, err
        self._sync_overlay_menu()
        if persist:
            self._persist_overlay_settings(hotkey=canonical)
        return True, ""

    def _companion_screen(self):
        return QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()

    def _companion_model(self):
        conv = self.conversation_window
        if conv is not None and hasattr(conv, "settings"):
            settings = conv.settings.profiles.model_settings("companion")
            return make_screen_companion_model(settings=settings, timeout=120)
        return make_screen_companion_model(timeout=120)

    def _record_companion_usage(self, **kwargs):
        conv = self.conversation_window
        usage = getattr(conv, "usage", None) if conv is not None else None
        root = self.data_root
        usage_store = getattr(usage, "store", None)
        usage_path = getattr(usage_store, "path", None)
        if usage_path:
            root = Path(usage_path).parent
        TokenUsageStore(root).record_safe(
            mode="chat",
            source=kwargs.get("source", "desktop_companion"),
            model=kwargs.get("model", "") or "未知模型",
            provider=kwargs.get("provider", ""),
            input_tokens=kwargs.get("input_tokens", 0),
            output_tokens=kwargs.get("output_tokens", 0),
            total_tokens=kwargs.get("total_tokens", 0),
            estimated=kwargs.get("estimated", False),
        )
        if usage is not None:
            try:
                notify = getattr(usage, "notify_from_worker", None)
                if callable(notify):
                    notify()
                else:
                    signal = getattr(usage, "updated", None)
                    if signal is not None:
                        signal.emit()
            except Exception:
                logger.warning("Failed to refresh Token usage view", exc_info=True)

    def _record_companion_metrics(self, metrics: dict):
        logger.info(
            "screen companion timing capture_ms=%.1f encode_ms=%.1f llm_ms=%.1f "
            "total_ms=%.1f jpeg_bytes=%d model=%s fallback_used=%s",
            float(metrics.get("capture_ms", 0)),
            float(metrics.get("encode_ms", 0)),
            float(metrics.get("llm_ms", 0)),
            float(metrics.get("total_ms", 0)),
            int(metrics.get("jpeg_bytes", 0)),
            str(metrics.get("model", ""))[:120],
            bool(metrics.get("fallback_used", False)),
        )

    def configure_screen_companion(self, prefs: dict):
        if not isinstance(prefs, dict):
            return
        try:
            bubble_duration = int(prefs.get("screen_companion_bubble_duration", 11))
        except (TypeError, ValueError):
            bubble_duration = 11
        self.companion_bubble_duration_ms = max(4000, min(60000, bubble_duration * 1000))
        if "overlay_click_through" in prefs and hasattr(self, "set_overlay_click_through"):
            self.set_overlay_click_through(bool(prefs.get("overlay_click_through", False)), persist=False)
        if "overlay_opacity" in prefs and hasattr(self, "set_overlay_opacity"):
            self.set_overlay_opacity(prefs.get("overlay_opacity", DEFAULT_OVERLAY_OPACITY), persist=False)
        if "overlay_toggle_hotkey" in prefs and hasattr(self, "set_overlay_hotkey"):
            self.set_overlay_hotkey(str(prefs.get("overlay_toggle_hotkey", "") or ""), persist=False)
        if self.screen_companion is None:
            return
        config = dict(
            enabled=bool(prefs.get("screen_companion_enabled", False)),
            mode=str(prefs.get("screen_companion_mode", "smart")),
            interval_seconds=int(prefs.get("screen_companion_interval", 90)),
            random_interval=bool(prefs.get("screen_companion_random_interval", False)),
            interval_min=int(prefs.get("screen_companion_interval_min", 120)),
            interval_max=int(prefs.get("screen_companion_interval_max", 600)),
            style=str(prefs.get("screen_companion_style", "canon")),
            skip_fullscreen=bool(prefs.get("screen_companion_skip_fullscreen", True)),
            ignore_keywords=str(prefs.get("screen_companion_ignore", "")),
            memory_mode=str(prefs.get("screen_companion_memory_mode", "replies_and_habits")),
            live_watch_pace=str(prefs.get("live_watch_pace", "normal")),
            live_watch_allow_fullscreen=bool(prefs.get("live_watch_allow_fullscreen", True)),
            live_watch_max_frames=int(prefs.get("live_watch_max_frames", 4)),
            live_watch_buffer_seconds=int(prefs.get("live_watch_buffer_seconds", 45)),
        )
        try:
            self.screen_companion.configure(**config)
        except TypeError:
            for key in ("live_watch_pace", "live_watch_allow_fullscreen",
                        "live_watch_max_frames", "live_watch_buffer_seconds"):
                config.pop(key, None)
            self.screen_companion.configure(**config)

    def live_watch_state(self) -> dict:
        companion = self.screen_companion
        getter = getattr(companion, "live_watch_state", None)
        return getter() if callable(getter) else {}

    def is_live_watch_active(self) -> bool:
        companion = self.screen_companion
        getter = getattr(companion, "is_live_watch_active", None)
        return bool(getter()) if callable(getter) else False

    def start_live_watch(self, *, pace=None, scope=None, locked_hwnd: int = 0,
                         locked_title: str = "", locked_process: str = "",
                         allow_fullscreen=None) -> bool:
        method = getattr(self.screen_companion, "start_live_watch", None)
        return bool(method(pace=pace, scope=scope, locked_hwnd=locked_hwnd,
                           locked_title=locked_title, locked_process=locked_process,
                           allow_fullscreen=allow_fullscreen)) if callable(method) else False

    def stop_live_watch(self) -> bool:
        method = getattr(self.screen_companion, "stop_live_watch", None)
        return bool(method()) if callable(method) else False

    def toggle_live_watch(self) -> bool:
        method = getattr(self.screen_companion, "toggle_live_watch", None)
        return bool(method()) if callable(method) else False

    def set_live_watch_paused(self, paused: bool) -> bool:
        method = getattr(self.screen_companion, "set_live_watch_paused", None)
        return bool(method(bool(paused))) if callable(method) else False

    def set_live_watch_pace(self, pace: str) -> str:
        method = getattr(self.screen_companion, "set_live_watch_pace", None)
        return str(method(pace)) if callable(method) else pace

    def lock_live_watch_window(self, hwnd: int, title: str = "", process_name: str = "") -> bool:
        method = getattr(self.screen_companion, "lock_live_watch_window", None)
        return bool(method(hwnd, title, process_name)) if callable(method) else False

    def unlock_live_watch_window(self) -> bool:
        method = getattr(self.screen_companion, "unlock_live_watch_window", None)
        return bool(method()) if callable(method) else False

    def list_watchable_windows(self) -> list[dict]:
        method = getattr(self.screen_companion, "list_watchable_windows", None)
        return method() if callable(method) else []

    def ask_live_watch_recent(self, user_text: str = "") -> bool:
        method = getattr(self.screen_companion, "ask_about_recent", None)
        return bool(method(user_text or "刚才发生了什么？")) if callable(method) else False

    def _on_live_watch_state_changed(self, state: dict):
        state = state if isinstance(state, dict) else {}
        is_active = bool(state.get("active"))
        was_active = bool(getattr(self, "_was_live_watch_active", False))
        self._was_live_watch_active = is_active
        if is_active:
            if self.live_watch_bar is None:
                self.live_watch_bar = FireflyLiveWatchBar(
                    self,
                    self.current_theme(),
                    self.current_accent(),
                    _owner_firefly_theme(self),
                )
                self.live_watch_bar.pause_toggled.connect(self.set_live_watch_paused)
                self.live_watch_bar.pace_cycled.connect(self.set_live_watch_pace)
                self.live_watch_bar.ask_requested.connect(self._open_live_watch_ask)
                self.live_watch_bar.stop_requested.connect(self.stop_live_watch)
            self.live_watch_bar.update_state(state)
        elif self.live_watch_bar is not None:
            self.live_watch_bar.update_state(state)
        if self.desktop_menu is not None:
            self.desktop_menu.sync_live_watch(is_active)
        if is_active and not was_active:
            if state.get("scope") == "window":
                label = str(state.get("locked_title") or state.get("locked_process") or "目标窗口").strip()[:20]
                toast = f"已锁定「{label}」，我们一起看吧～"
            else:
                toast = "一起看已开启，切回游戏或画面我就会实时陪你～"
            self.show_speech_bubble(
                toast,
                mood="watch",
                interactive=False,
                duration_ms=2600,
                live_watch=True,
                speak=False,
                sync_with_voice=False,
            )
        if self.conversation_window is not None and not self._notifying_live_watch:
            prefs = getattr(self.conversation_window, "preferences", None)
            notify = getattr(prefs, "notify_live_watch_changed", None)
            if callable(notify):
                self._notifying_live_watch = True
                try:
                    notify(state)
                finally:
                    self._notifying_live_watch = False

    def is_screen_companion_active(self) -> bool:
        return bool(
            self.screen_companion is not None
            and self.screen_companion.enabled
            and self.screen_companion.mode != "manual"
            and not self.screen_companion.is_snoozed()
        )

    def trigger_screen_companion_now(self) -> bool:
        if self.screen_companion is None:
            return False
        if self.ready:
            self.set_mood("watch")
        return self.screen_companion.trigger_now()

    def toggle_screen_companion(self) -> bool:
        if self.screen_companion is None:
            return False
        next_enabled = not self.is_screen_companion_active()
        conv = self.conversation_window
        if conv is not None and hasattr(conv, "preferences"):
            if next_enabled and self.screen_companion.is_snoozed():
                self.screen_companion._snooze_until = 0.0
            conv.preferences.setScreenCompanion(json.dumps({
                "enabled": next_enabled,
                "mode": "smart" if (next_enabled and self.screen_companion.mode == "manual") else self.screen_companion.mode,
            }))
        else:
            self.screen_companion.configure(
                enabled=next_enabled,
                mode="smart" if (next_enabled and self.screen_companion.mode == "manual") else self.screen_companion.mode,
                interval_seconds=self.screen_companion.interval_seconds,
                random_interval=self.screen_companion.random_interval,
                interval_min=self.screen_companion.interval_min,
                interval_max=self.screen_companion.interval_max,
                style=self.screen_companion.style,
                skip_fullscreen=self.screen_companion.skip_fullscreen,
                ignore_keywords=self.screen_companion.ignore_keywords,
            )
        return self.is_screen_companion_active()

    def snooze_screen_companion(self, minutes: int = 60):
        if self.screen_companion is not None:
            self.screen_companion.snooze(minutes)
        self.show_speech_bubble(
            f"好的，接下来 {minutes} 分钟我先安静待着，不打扰你啦。",
            mood="smile",
            interactive=False,
            duration_ms=3200,
        )

    def show_speech_bubble(self, message: str, *, mood: str = "", topic: str = "",
                           interactive: bool = True, duration_ms: int = 10000,
                           quick_replies: list[str] | None = None, user_echo: str = "",
                           live_watch: bool | None = None, speak: bool = True,
                           sync_with_voice: bool = True, voice_source_id: str = "companion"):
        seq = getattr(self, "_bubble_present_seq", 0) + 1
        self._bubble_present_seq = seq
        prev_timer = getattr(self, "_voice_sync_timer", None)
        if prev_timer is not None:
            prev_timer.stop()
            prev_timer.deleteLater()
            self._voice_sync_timer = None
        presented = False

        def _present():
            if mood and self.ready:
                self.set_mood(mood)
            if self.speech_bubble is None:
                self.speech_bubble = FireflySpeechBubble(self)
                self.speech_bubble.reply_requested.connect(self._continue_in_chat)
                self.speech_bubble.quick_reply_submitted.connect(self._send_bubble_reply)
                self.speech_bubble.snooze_requested.connect(self.snooze_screen_companion)
            show_live = self.is_live_watch_active() if live_watch is None else bool(live_watch)
            self.speech_bubble.show_message(
                message, topic=topic, interactive=interactive, duration_ms=duration_ms,
                quick_replies=quick_replies, user_echo=user_echo, live_watch=show_live,
            )

        def _present_once():
            nonlocal presented
            if presented or seq != getattr(self, "_bubble_present_seq", 0):
                return
            presented = True
            timer = getattr(self, "_voice_sync_timer", None)
            if timer is not None:
                timer.stop()
            _present()

        if speak and sync_with_voice:
            if self._speak_companion(message, mood=mood, source_id=voice_source_id, on_ready=_present_once):
                if not presented and seq == getattr(self, "_bubble_present_seq", 0):
                    timer = QTimer(self)
                    timer.setSingleShot(True)
                    timer.timeout.connect(_present_once)
                    self._voice_sync_timer = timer
                    timer.start(max(50, int(COMPANION_VOICE_SYNC_TIMEOUT_MS)))
                return
        _present_once()
        if speak and not sync_with_voice:
            self._speak_companion(message, mood=mood, source_id=voice_source_id)

    def _open_live_watch_ask(self):
        if self.speech_bubble is None:
            self.speech_bubble = FireflySpeechBubble(self)
            self.speech_bubble.reply_requested.connect(self._continue_in_chat)
            self.speech_bubble.quick_reply_submitted.connect(self._send_bubble_reply)
            self.speech_bubble.snooze_requested.connect(self.snooze_screen_companion)
        state = self.live_watch_state()
        locked_label = ""
        if isinstance(state, dict) and state.get("scope") == "window":
            locked_label = str(state.get("locked_title") or state.get("locked_process") or "")
        self.speech_bubble.open_live_ask(locked_label=locked_label)

    def _on_companion_interaction(self, message: str, mood: str, topic: str):
        quick_replies = (
            self.screen_companion.session.quick_replies
            if self.screen_companion is not None else []
        )
        self.show_speech_bubble(
            message, mood=mood, topic=topic, interactive=True,
            duration_ms=self.companion_bubble_duration_ms,
            quick_replies=quick_replies,
        )

    def _on_bubble_reply_ready(self, result: dict):
        if self.speech_bubble is not None and self.speech_bubble.isVisible():
            msg = str(result.get("message") or "")
            mood = str(result.get("mood") or "")
            quick_replies = result.get("quick_replies") or []
            user_echo = result.get("user_echo", "")
            seq = getattr(self, "_reply_present_seq", 0) + 1
            self._reply_present_seq = seq
            prev_timer = getattr(self, "_reply_voice_sync_timer", None)
            if prev_timer is not None:
                prev_timer.stop()
                prev_timer.deleteLater()
                self._reply_voice_sync_timer = None
            applied = False

            def _apply_reply():
                nonlocal applied
                if applied or seq != getattr(self, "_reply_present_seq", 0):
                    return
                applied = True
                timer = getattr(self, "_reply_voice_sync_timer", None)
                if timer is not None:
                    timer.stop()
                if self.speech_bubble is not None and self.speech_bubble.isVisible():
                    self.speech_bubble.update_reply(
                        msg, mood=mood,
                        quick_replies=quick_replies,
                        user_echo=user_echo,
                    )

            if self._speak_companion(msg, mood=mood, on_ready=_apply_reply):
                if not applied and seq == getattr(self, "_reply_present_seq", 0):
                    timer = QTimer(self)
                    timer.setSingleShot(True)
                    timer.timeout.connect(_apply_reply)
                    self._reply_voice_sync_timer = timer
                    timer.start(max(50, int(COMPANION_VOICE_SYNC_TIMEOUT_MS)))
                return
            _apply_reply()

    def _send_bubble_reply(self, text: str):
        if self.is_live_watch_active() and self.ask_live_watch_recent(text):
            if self.speech_bubble is not None:
                self.speech_bubble.set_waiting(True)
            return
        if self.screen_companion is None or not self.screen_companion.send_bubble_reply(text):
            if self.speech_bubble is not None:
                self.speech_bubble.set_waiting(False)
                self.speech_bubble.update_reply("我还在整理刚才的话，你再等我一下，好吗？")
        elif self.speech_bubble is not None:
            self.speech_bubble.set_waiting(True)

    def _on_bubble_reply_started(self, _text: str):
        if self.ready:
            self.set_mood("thinking")

    def _on_bubble_reply_status(self, status: str):
        if self.ready:
            self.set_mood("watch")
        if self.speech_bubble is not None and self.speech_bubble.isVisible():
            self.speech_bubble.set_waiting_status(status)

    def _on_bubble_reply_failed(self, message: str, user_text: str):
        if self.speech_bubble is not None:
            controller = self.screen_companion
            session_replies = getattr(getattr(controller, "session", None), "quick_replies", None)
            previous = getattr(controller, "_last_bubble_message", "") or self.speech_bubble._message
            quick_replies = (
                getattr(controller, "_last_bubble_quick_replies", None)
                or session_replies
                or self.speech_bubble._quick_replies
            )
            self.speech_bubble.update_reply(
                previous, mood="thinking", quick_replies=quick_replies, user_echo=user_text,
            )
            self.speech_bubble.reply_input.setText(user_text)
            self.speech_bubble.set_status(message, user_echo=user_text)

    def _on_companion_loading(self):
        self.show_speech_bubble(
            "我先瞄一眼屏幕…",
            mood="watch",
            interactive=False,
            duration_ms=30000,
            voice_source_id="companion:loading",
        )

    def _on_companion_notice(self, message: str):
        self.show_speech_bubble(message, mood="thinking", interactive=False, duration_ms=4200, speak=False)

    def _continue_in_chat(self, message: str, topic: str):
        conv = self.conversation_window
        if conv is not None and hasattr(conv, "bridge"):
            session = self.screen_companion.session if self.screen_companion is not None else None
            kwargs = dict(
                observation=getattr(session, "observation", ""),
                window_title=getattr(session, "window_title", ""),
                turns=getattr(session, "turns", None),
            )
            storyline_context = getattr(session, "storyline_context", "")
            if storyline_context:
                kwargs["storyline_context"] = storyline_context
            try:
                conv.bridge.continue_from_desktop_companion(message, topic, **kwargs)
            except TypeError:
                kwargs.pop("storyline_context", None)
                conv.bridge.continue_from_desktop_companion(message, topic, **kwargs)
            conv.reveal()
        else:
            self.conversation_requested.emit()

    def reset_position(self):
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.right() - self.width() - 35, screen.bottom() - self.height() - 35)
        self._update_auto_mirror(use_hysteresis=False)
        self._reposition_live_watch_bar()
        self.settings.setValue("position", self.pos())
        self.settings.sync()

    def current_theme(self) -> str:
        if self.conversation_window and hasattr(self.conversation_window, "preferences"):
            return self.conversation_window.preferences.current().get("theme", "dark")
        prefs = QSettings(str(self.data_root / "preferences.ini"), QSettings.Format.IniFormat)
        theme = prefs.value("theme", "dark")
        return theme if theme in {"dark", "light"} else "dark"

    def current_firefly_theme(self) -> str:
        if self.conversation_window and hasattr(self.conversation_window, "preferences"):
            try:
                value = self.conversation_window.preferences.current().get(
                    "firefly_theme",
                    DEFAULT_FIREFLY_THEME,
                )
            except Exception:
                value = DEFAULT_FIREFLY_THEME
        else:
            prefs = QSettings(str(self.data_root / "preferences.ini"), QSettings.Format.IniFormat)
            value = prefs.value("firefly_theme", DEFAULT_FIREFLY_THEME)
        return value if value in FIREFLY_THEME_NAMES else DEFAULT_FIREFLY_THEME

    def set_theme(self, theme: str) -> str:
        target = "light" if theme == "light" else "dark"
        conv = self.conversation_window
        if conv is not None and hasattr(conv, "preferences"):
            conv.preferences.setValue("theme", target)
        else:
            prefs = QSettings(str(self.data_root / "preferences.ini"), QSettings.Format.IniFormat)
            prefs.setValue("theme", target)
            prefs.sync()
            if self.speech_bubble is not None:
                self.speech_bubble.refresh_theme()
            if self.live_watch_bar is not None:
                self.live_watch_bar.refresh_theme()
        return self.current_theme()

    def current_accent(self) -> str:
        if self.conversation_window and hasattr(self.conversation_window, "preferences"):
            prefs = self.conversation_window.preferences.current()
        else:
            settings = QSettings(str(self.data_root / "preferences.ini"), QSettings.Format.IniFormat)
            theme = self.current_theme()
            preset = settings.value("color_preset", "firefly")
            custom = settings.value("custom_accent", "")
            firefly_theme = settings.value("firefly_theme", DEFAULT_FIREFLY_THEME)
            prefs = {
                "theme": theme,
                "color_preset": preset,
                "custom_accent": custom,
                "firefly_theme": firefly_theme,
            }
        return _active_palette(prefs)["accent"]

    def request_mood_sync(self):
        if self.ready and self.desktop_menu is not None:
            generation = getattr(self, "_mood_sync_generation", 0)
            self.view.page().runJavaScript(
                "window.fireAgentLive2DState?.lastMood || ''",
                lambda mood, expected=generation: self._sync_menu_mood(mood, generation=expected),
            )

    def _sync_menu_mood(self, mood, *, generation: int | None = None):
        if generation is not None and generation != getattr(self, "_mood_sync_generation", 0):
            return
        if not isinstance(mood, str) or not mood:
            return
        self.current_mood = mood
        if mood in PERSISTENT_MOODS:
            self._mood_reset_timer.stop()
        elif not self._mood_reset_timer.isActive():
            self._schedule_mood_reset(mood)
        menu = self.desktop_menu
        if menu is not None:
            try:
                menu.sync_mood(mood)
            except RuntimeError:
                pass

    def show_menu(self, position: QPoint):
        if self.desktop_menu is not None:
            try:
                self.desktop_menu.close()
            except RuntimeError:
                pass
            self.desktop_menu = None
        menu = FireflyDesktopMenu(
            self,
            theme=self.current_theme(),
            accent=self.current_accent(),
            firefly_theme=_owner_firefly_theme(self),
        )
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def _menu_destroyed(*_):
            if _is_qt_alive(self) and self.desktop_menu is menu:
                self.desktop_menu = None
                sync_hit = getattr(self, "_sync_hit_click_through", None)
                if sync_hit is not None and self.isVisible():
                    sync_hit()

        menu.destroyed.connect(_menu_destroyed)
        self.desktop_menu = menu
        menu.sync_live_watch(self.is_live_watch_active())
        menu.sync_voice(self.is_voice_enabled())
        menu.sync_overlay_state(
            bool(getattr(self, "overlay_click_through", False)),
            _clamp_overlay_opacity(getattr(self, "overlay_opacity", DEFAULT_OVERLAY_OPACITY)),
            str(getattr(self, "overlay_toggle_hotkey", "")),
        )
        menu.popup_at(position)
        set_click_through = getattr(self, "_set_pet_click_through", None)
        if set_click_through is not None:
            set_click_through(False)
        if not getattr(self, "_system_move_active", False):
            view = getattr(self, "view", None)
            if view is not None and hasattr(view, "updatesEnabled") and not view.updatesEnabled():
                view.setUpdatesEnabled(True)
            if getattr(self, "ready", False) and not self._is_drag_in_progress():
                self.command("setPaused", False)
        self.request_mood_sync()

    def restart(self):
        self.restart_requested = True
        if not self.close():
            self.restart_requested = False

    def closeEvent(self, event):
        if self.conversation_window and (
            getattr(self.conversation_window.bridge, "has_active_runs", False)
            or bool(getattr(self.conversation_window.bridge, "busy_id", None))
            or self.conversation_window.settings.worker
            or getattr(self.conversation_window.settings, "quota_worker", None)
            or (
                getattr(self.conversation_window, "preferences", None) is not None
                and self.conversation_window.preferences.is_update_in_progress()
            )
        ):
            bridge = self.conversation_window.bridge
            action = "重启" if self.restart_requested else "退出"
            updating = (
                getattr(self.conversation_window, "preferences", None) is not None
                and self.conversation_window.preferences.is_update_in_progress()
            )
            bridge.notice = (
                f"当前正在检查或安装更新，请等待完成后{action}。"
                if updating else
                f"当前模型请求仍在进行，请等待完成后{action}。关闭对话窗口可暂时隐藏。"
            )
            bridge.publish()
            self.conversation_window.reveal()
            event.ignore()
            return
        if not self.check:
            self._foreground_timer.stop()
            self._unregister_overlay_hotkey()
            if self.screen_companion is not None:
                self.screen_companion.stop()
            if self.speech_bubble is not None:
                self.speech_bubble.close()
                self.speech_bubble = None
            if self.live_watch_bar is not None:
                self.live_watch_bar.close()
                self.live_watch_bar = None
            self.poll.stop()
            self.deadline.stop()
            health_timer = getattr(self, "_health_check_timer", None)
            if health_timer is not None:
                health_timer.stop()
            self._system_move_active = False
            self._clear_drag_state()
            self._end_drag_optimization()
            self._bubble_reposition_timer.stop()
            self._position_save_timer.stop()
            if getattr(self, "_global_focus_timer", None) is not None:
                self._global_focus_timer.stop()
            self._persist_position()
            self.settings.setValue("width", self.width())
            self.settings.setValue("mirror_mode", self.mirror_mode)
            self.settings.setValue("mouse_follow_range", getattr(self, "mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE))
            self.settings.sync()
        Live2DWindow._stop_hit_testing(self)
        # The browser and conversation windows normally ignore close requests
        # to keep background tasks alive. This is an explicit desktop exit.
        QApplication.instance().exit(0)
        event.accept()


_WEBENGINE_MEMORY_FLAGS = (
    "--js-flags=--max-old-space-size=384",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-component-update",
)
_RENDER_ENV_KEYS = ("QTWEBENGINE_CHROMIUM_FLAGS", "QSG_RHI_BACKEND", "QT_QUICK_BACKEND")
_GPU_COMPOSITING_OVERRIDES = frozenset({
    "--disable-gpu-compositing",
    "--enable-gpu-compositing",
    "--disable-gpu",
})
_DIRECT_COMPOSITION_OVERRIDES = frozenset({
    "--disable-direct-composition",
    "--enable-direct-composition",
})


def _enumerate_hardware_gpus_windows() -> set[tuple[int, int]] | None:
    """Return distinct hardware GPU models, or None if DXGI enumeration is unavailable."""
    if os.name != "nt":
        return None
    try:
        from uuid import UUID

        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]

        class DXGI_ADAPTER_DESC1(ctypes.Structure):
            _fields_ = [
                ("Description", ctypes.c_wchar * 128),
                ("VendorId", ctypes.c_uint32),
                ("DeviceId", ctypes.c_uint32),
                ("SubSysId", ctypes.c_uint32),
                ("Revision", ctypes.c_uint32),
                ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", LUID),
                ("Flags", ctypes.c_uint32),
            ]

        iid = UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le
        create_factory = ctypes.WinDLL("dxgi.dll").CreateDXGIFactory1
        create_factory.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        create_factory.restype = ctypes.c_uint32
        # ctypes COM prototypes take a vtable slot and supply the implicit 'this' pointer.
        release = ctypes.WINFUNCTYPE(ctypes.c_uint32)(2, "Release")
        enum_adapters = ctypes.WINFUNCTYPE(
            ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)
        )(12, "EnumAdapters1")
        get_desc = ctypes.WINFUNCTYPE(
            ctypes.c_uint32, ctypes.POINTER(DXGI_ADAPTER_DESC1)
        )(10, "GetDesc1")

        factory = ctypes.c_void_p()
        if create_factory(iid, ctypes.byref(factory)) != 0 or not factory:
            return None
        try:
            hardware_devices = set()
            index = 0
            while True:
                adapter = ctypes.c_void_p()
                status = enum_adapters(factory, index, ctypes.byref(adapter))
                if status == 0x887A0002:  # DXGI_ERROR_NOT_FOUND
                    break
                if status != 0 or not adapter:
                    return None
                try:
                    desc = DXGI_ADAPTER_DESC1()
                    if get_desc(adapter, ctypes.byref(desc)) != 0:
                        return None
                    # DXGI can expose the same GPU under multiple adapter LUIDs.
                    if not (desc.Flags & 0x2) and desc.VendorId not in (0, 0x1414):
                        hardware_devices.add((desc.VendorId, desc.DeviceId))
                finally:
                    release(adapter)
                index += 1
            return hardware_devices
        finally:
            release(factory)
    except Exception:
        logger.debug("DXGI adapter detection failed", exc_info=True)
        return None


def _detect_hybrid_gpu_windows() -> bool:
    gpus = _enumerate_hardware_gpus_windows()
    return bool(gpus and len(gpus) >= 2)


def _has_hardware_gpu_windows() -> bool:
    gpus = _enumerate_hardware_gpus_windows()
    return bool(gpus)


def _configure_webengine_memory(
    *,
    rendering_mode: str = "auto",
    hybrid_gpu: bool | None = None,
    has_hardware_gpu: bool | None = None,
) -> str:
    """Configure Chromium before QApplication, keeping hardware compositing and WebGL fast by default."""
    mode = rendering_mode if rendering_mode in RENDERING_MODES else DEFAULT_RENDERING_MODE
    existing = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "").strip()
    switches = {token.strip('"').partition("=")[0] for token in existing.split()}
    flags = _WEBENGINE_MEMORY_FLAGS
    if os.name == "nt":
        # Default "auto" keeps GPU compositing enabled (fast 60fps scrolling/PDF) while disabling
        # DirectComposition to prevent Windows swap-chain flicker. Only explicit compatibility modes
        # fall back to software compositing.
        if mode == "auto" and switches.isdisjoint(_DIRECT_COMPOSITION_OVERRIDES):
            flags += ("--disable-direct-composition",)
        if mode in ("compatible", "d3d11_compatible") and switches.isdisjoint(
            _GPU_COMPOSITING_OVERRIDES
        ):
            flags += ("--disable-gpu-compositing",)
        if (
            mode == "compatible"
            and not os.environ.get("QSG_RHI_BACKEND", "").strip()
            and not os.environ.get("QT_QUICK_BACKEND", "").strip()
        ):
            os.environ["QSG_RHI_BACKEND"] = "opengl"
    additions = [flag for flag in flags if flag.partition("=")[0] not in switches]
    merged = " ".join([existing, *additions]).strip()
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = merged
    return merged


def _restore_render_env(env: dict[str, str], original: dict[str, str | None]) -> dict[str, str]:
    """Restore caller overrides and drop startup-only flags from the restart environment."""
    for key, value in original.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def _configure_webengine_profile() -> None:
    """Keep default WebEngine cache small and disable unused browser dictionaries."""
    profile = QWebEngineProfile.defaultProfile()
    profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
    profile.setHttpCacheMaximumSize(8 * 1024 * 1024)
    profile.setPersistentCookiesPolicy(
        QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
    )
    profile.setSpellCheckEnabled(False)


def _activate_desktop(lock: QLockFile) -> bool:
    info = lock.getLockInfo()
    if not info or not info[0]:
        return False
    client = QLocalSocket()
    client.connectToServer(f"FireFlyCCW-desktop-{info[0]}")
    if not client.waitForConnected(1000):
        return False
    return (client.bytesAvailable() or client.waitForReadyRead(3000)) and client.read(1) == b"1"


def _listen_for_activation(window, conv):
    listener = QLocalServer()
    listener.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def activate():
        client = listener.nextPendingConnection()
        if client is None:
            return
        if window is not None:
            window.showNormal()
            window.raise_()
        conv.reveal()
        client.disconnected.connect(client.deleteLater)
        client.write(b"1")
        client.disconnectFromServer()

    listener.newConnection.connect(activate)
    if not listener.listen(f"FireFlyCCW-desktop-{QCoreApplication.applicationPid()}"):
        logger.warning("Desktop activation unavailable: %s", listener.errorString())
    return listener


def run_desktop(*, check: bool = False, screenshot: Path | None = None) -> int:
    data_root = DATA_ROOT
    data_root.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(data_root / ("live2d-check.lock" if check else "desktop.lock")))
    if not lock.tryLock(0):
        if not check and _activate_desktop(lock):
            return 0
        raise ValueError("FireFlyCCW Live2D 已在运行。")
    original_render_env = {k: os.environ.get(k) for k in _RENDER_ENV_KEYS}
    rendering_mode = read_saved_rendering_mode(data_root)
    _configure_webengine_memory(rendering_mode=rendering_mode)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication([])
    _configure_webengine_profile()
    app.setApplicationName("FireFlyCCW")
    icon_path = Path(__file__).resolve().parent / "conversation" / "web" / "assets" / "firefly_avatar.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    server = None
    server_started = False
    live2d_enabled = True
    try:
        server = AssetServer()
        server.start()
        server_started = True
    except (ValueError, OSError):
        if check:
            lock.unlock()
            raise
        logger.warning("Live2D unavailable; starting conversation window standalone", exc_info=True)
        live2d_enabled = False
    restart_requested = False
    activation = None
    window = None
    conv = None
    result = 1
    try:
        if live2d_enabled:
            try:
                window = Live2DWindow(server.url, check=check, screenshot=screenshot, data_root=data_root)
            except (ValueError, OSError):
                if check:
                    raise
                logger.warning(
                    "Live2D startup failed; starting conversation window standalone",
                    exc_info=True,
                )
                live2d_enabled = False
                window = None
        conv = None
        if not check or not live2d_enabled:
            from fireflyccw.conversation.window import ConversationWindow

            conv = ConversationWindow(root=data_root, desktop=window)
            conv._standalone_desktop = not live2d_enabled
            if window is not None:
                window.conversation_window = conv
                window.conversation_requested.connect(conv.reveal)
                conv.bridge.mood.connect(window.set_mood)
                conv.voice_controller.lipSyncLevelChanged.connect(window.apply_voice_lip_sync)
                conv.voice_controller.stateChanged.connect(window.on_voice_state_changed)
                conv.preferences.screenCompanionChanged.connect(
                    lambda raw: window.configure_screen_companion(json.loads(raw))
                )
                window.configure_screen_companion(conv.preferences.current())
            conv.show()
        if window is not None:
            window.show()
        if not check:
            activation = _listen_for_activation(window, conv)
        result = app.exec()
        restart_requested = bool(
            (window and window.restart_requested)
            or (conv and getattr(conv, "restart_requested", False))
        )
    finally:
        if activation is not None:
            activation.close()
            activation.deleteLater()
        if conv is not None:
            conv.shutdown()
            conv.close()
            conv.deleteLater()
        if window is not None:
            window.conversation_window = None
            try:
                window._foreground_timer.stop()
                if window.screen_companion is not None:
                    window.screen_companion.stop()
                if window.speech_bubble is not None:
                    window.speech_bubble.close()
                if window.live_watch_bar is not None:
                    window.live_watch_bar.close()
                window.poll.stop()
                window.deadline.stop()
                if getattr(window, "_health_check_timer", None) is not None:
                    window._health_check_timer.stop()
                window.tap_timer.stop()
                window._focus_timer.stop()
                if getattr(window, "_global_focus_timer", None) is not None:
                    window._global_focus_timer.stop()
                window._drag_move_timer.stop()
                window._bubble_reposition_timer.stop()
                window._system_move_guard_timer.stop()
                window._position_save_timer.stop()
                window.view.stop()
                window.view.setUrl(QUrl("about:blank"))
            except RuntimeError:
                pass
            window.close()
            window.deleteLater()
        QThreadPool.globalInstance().waitForDone(3000)
        for _ in range(2):
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
        del conv, window
        gc.collect()
        if server is not None:
            if server_started:
                server.close()
            else:
                server.httpd.server_close()
        lock.unlock()
    # Release the database, asset server and single-instance lock before relaunching.
    if restart_requested and not check:
        environment = _restore_render_env(os.environ.copy(), original_render_env)
        if "FIREFLY_DATA_DIR" in os.environ:
            environment["FIREFLY_DATA_DIR"] = str(Path(os.environ["FIREFLY_DATA_DIR"]).expanduser().resolve())
        restart_command = _restart_command()
        bundle_root = _packaged_bundle_root()
        subprocess.Popen(
            restart_command,
            cwd=str(bundle_root if (restart_command[0].lower() == "cmd.exe" or restart_command[0].lower().endswith("fireflyccw.exe")) and bundle_root else PROJECT_ROOT),
            env=environment,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    return result
