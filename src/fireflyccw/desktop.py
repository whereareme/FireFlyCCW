"""Small Live2D desktop host, independent of Agent and memory execution."""

from __future__ import annotations

import faulthandler
import gc
import html
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import traceback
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
_CURSOR_SHOWING = 0x00000001

if sys.platform == "win32" and ctypes is not None:
    class _CURSORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.wintypes.DWORD),
            ("flags", ctypes.wintypes.DWORD),
            ("hCursor", ctypes.wintypes.HANDLE),
            ("ptScreenPos", ctypes.wintypes.POINT),
        ]
else:
    _CURSORINFO = None


def _is_system_cursor_hidden_win32() -> bool:
    """Return True on Windows when the OS cursor is hidden or point-locked (e.g., FPS mouselook)."""
    if sys.platform != "win32" or ctypes is None or _CURSORINFO is None:
        return False
    try:
        user32 = ctypes.windll.user32
        info = _CURSORINFO()
        info.cbSize = ctypes.sizeof(_CURSORINFO)
        if user32.GetCursorInfo(ctypes.byref(info)):
            if (int(info.flags) & _CURSOR_SHOWING) == 0 or not info.hCursor:
                return True
        clip = ctypes.wintypes.RECT()
        if user32.GetClipCursor(ctypes.byref(clip)):
            clip_w = int(clip.right) - int(clip.left)
            clip_h = int(clip.bottom) - int(clip.top)
            if 0 < clip_w <= 4 and 0 < clip_h <= 4:
                return True
        return False
    except Exception:
        return False


def _fast_preferences_for(owner) -> dict | None:
    conv = getattr(owner, "conversation_window", None)
    if conv is not None and hasattr(conv, "preferences"):
        prefs_bridge = conv.preferences
        try:
            return prefs_bridge.current(include_storage=False, include_autostart=False)
        except TypeError:
            return prefs_bridge.current()
    return None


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
    QSize,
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
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QTransform,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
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
from fireflyccw.chibi_events import voice_pose
from fireflyccw.chibi_life import ChibiLife, DOCKS, OUTFITS, STRIDES, TRAVEL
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
CHIBI_PAGES = {
    "作息": [("动作间隔", "period"), ("移动范围", "limit"), ("自动漫步", "roam"), ("自动换装", "auto_change")],
    "交流": [("收包裹", "download"), ("画画", "draw"), ("倾听", "hear"), ("说话", "talk")],
    "心情": [("期待", "expect"), ("得意", "proud"), ("疑惑", "confused"), ("紧张", "nervous"), ("失落", "down"), ("感动", "touched"), ("喜欢", "love"), ("认真", "serious"), ("害羞", "shy"), ("惊讶", "surprise"), ("受惊", "startled")],
    "工具": [("敲键盘", "code"), ("手柄", "game"), ("放大镜", "search"), ("扳手", "fix")],
    "日常": [("看手机", "phone"), ("蛋糕卷", "cake"), ("翻书", "book"), ("写字", "write")],
    "休息": [("抱枕", "pillow"), ("入睡", "sleep"), ("醒来", "wakeUp")],
    "停靠": [("趴窗口", "perch"), ("探头", "peek"), ("倚靠", "lean"), ("坐任务栏", "taskbar"), ("安静", "quiet"), ("移动", "movement")],
    "移动": [("左走", "walkLeft"), ("右走", "walkRight"), ("向上走", "walkUp"), ("向下走", "walkDown"),
             ("左跑", "runLeft"), ("右跑", "runRight"), ("向上跑", "runUp"), ("向下跑", "runDown"),
             ("斜向走", "walkDiagonal"), ("弧线走", "walkArc"), ("波浪跑", "runWave"), ("绕圈跑", "runLoop"),
             ("追鼠标", "follow"), ("追萤火", "chase")],
    "互动": [("摸头", "pet"), ("戳脸", "poke"), ("挥手", "wave"), ("撒娇", "cling")],
    "生活": [("坐下晃腿", "sit"), ("伸懒腰", "stretch"), ("打哈欠", "yawn"), ("整理头发", "hair"), ("放空", "daydream"), ("打瞌睡", "doze")],
}
CHIBI_LABELS = {key: label for items in CHIBI_PAGES.values() for label, key in items}
CHIBI_ROUTINE_TIPS = {
    "period": "空闲时按此间隔随机选一个动作。互动或任务会推迟下一次动作。",
    "limit": "限制单次移动的横向和纵向距离，按屏幕可用区域计算。",
    "roam": "07:00 到 23:00，空闲时随机选择漫步或原地动作。需要开启移动。",
    "auto_change": "空闲时，23:00 起换上猫耳睡衣，07:00 起换回手选服装。",
}
FORM_LABELS = {"live2d": "Live2D", "chibi": "Q版"}
SKIN_LABELS = {
    "classic": "筑梦萤火", "winter": "冬日晴雪", "pajamas": "居家睡衣",
    "holiday": "双旦星愿", "spring": "锦绣新春", "maid": "茶会女仆", "jk": "春日手信",
}
PERSISTENT_MOODS = frozenset({"idle", "thinking", "sunglasses", "sit", "sleep", "lift", *STRIDES, *DOCKS})
ACTION_RESET_MS = {
    "ignite": 3200,
    "smile": 11000,
    "watch": 12200,
    "cute": 11000,
}
DEFAULT_MOOD_RESET_MS = 7200
# The Q版 player returns to idle on its own. Allow for a queued transition
# and the longest clip before the native menu's fallback timer fires.
CHIBI_MOOD_RESET_MS = 9500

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
        self.hide_btn = self._button("−", "隐藏提示条，陪看继续。右键桌宠可恢复")
        self.hide_btn.setAccessibleName("隐藏陪看提示条")
        self.stop_btn = self._button("×", "结束实时陪看")
        self.pause_btn.clicked.connect(lambda: self.pause_toggled.emit(not bool(self._state.get("paused"))))
        self.pace_btn.clicked.connect(self._cycle_pace)
        self.target_btn.clicked.connect(self._show_target_menu)
        self.ask_btn.clicked.connect(self.ask_requested)
        self.hide_btn.clicked.connect(lambda: self.owner.set_live_watch_bar_visible(False))
        self.stop_btn.clicked.connect(self.stop_requested)
        for widget in (self.dot, self.status_label, self.buffer_label, self.lock_label, self.pause_btn,
                       self.pace_btn, self.target_btn, self.ask_btn, self.hide_btn, self.stop_btn):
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
        if not self._state.get("active") or not getattr(self.owner, "live_watch_bar_visible", True):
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
        owner_geometry = getattr(self.owner, "_visual_geometry", None)
        owner_geo = owner_geometry() if callable(owner_geometry) else self.owner.frameGeometry()
        screen = QApplication.screenAt(owner_geo.center()) or QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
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

    _CARD_WIDTH = 232
    _OUTER_MARGINS = (14, 14, 14, 18)
    _ICONS = {
        "chat": "M8 18H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-6l-5 4z M8 9h8 M8 13h5",
        "screen": "M5 4h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V6q0-2 2-2z M12 17v4 M8 21h8",
        "bell": "M5 10a7 7 0 0 1 14 0v3l2 4H3l2-4z M10 20q2 2 4 0",
        "pin": "M14 3l7 7-2 1-5 4-1 4-8-8 4-1 4-5z M9 15l-6 6",
        "pointer": "M4 4l16 6-7 3-3 7z M15 15l6 6",
        "sound": "M3 9h4l5-4v14l-5-4H3z M16 9q3 3 0 6 M19 6q6 6 0 12",
        "phone": "M6 4h3l1 4-2 2q2 4 6 6l2-2 4 1v3q0 2-2 2Q6 20 4 6q0-2 2-2z",
        "center": "M12 5a7 7 0 1 0 .01 0z M12 2v5 M12 17v5 M2 12h5 M17 12h5",
        "watch": "M2 12Q12-4 22 12 12 28 2 12z M12 9a3 3 0 1 0 .01 0z",
        "window": "M9 18H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v2 M2 8h10 M14 14v-2a3 3 0 0 1 6 0v2 M12 14h10v7H12z M17 17v1",
        "companion": "M21 12v4q0 2-2 2H5q-2 0-2-2V6q0-2 2-2h7 M12 18v3 M8 21h8 M18 2q.5 4.5 5 5-4.5.5-5 5-.5-4.5-5-5 4.5-.5 5-5z",
        "bar": "M5 7h14q2 0 2 2v6q0 2-2 2H5q-2 0-2-2V9q0-2 2-2z M7 12h5 M17 12h.1",
        "restart": "M3 4v6h6 M3.5 10a8.7 8.7 0 1 1 .5 6",
        "quit": "M12 2v10 M6.4 5.7a8.7 8.7 0 1 0 11.2 0",
    }

    def _update_icons(self, theme):
        for button, name in self.icon_buttons.items():
            color = theme["primary_fg"] if button is self.primary_btn else theme["ink_secondary"]
            if name == "quit":
                color = theme["danger"]
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
                   f'<path d="{self._ICONS[name]}" fill="none" stroke="{color}" stroke-width="1.8" '
                   'stroke-linecap="round" stroke-linejoin="round"/></svg>')
            pixmap = QPixmap(button.iconSize() * 2)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            side = pixmap.height()
            QSvgRenderer(svg.encode()).render(painter, QRectF(0, 0, side, side))
            painter.end()
            pixmap.setDevicePixelRatio(2)
            button.setIcon(QIcon(pixmap))

    def __init__(self, owner: Live2DWindow, theme: str = "dark", accent: str = "", firefly_theme: str = ""):
        super().__init__(owner, parent=owner)
        self.theme_name = "light" if theme == "light" else "dark"
        self.accent = accent
        self.firefly_theme = self._resolve_firefly_theme(firefly_theme)
        self._opens_up = False
        self.mood_buttons: dict[str, QPushButton] = {}
        self.routine_buttons: dict[str, QPushButton] = {}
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
        shell = QVBoxLayout(card)
        shell.setContentsMargins(8, 11, 8, 8)
        shell.setSpacing(7)
        self.scroll = QScrollArea(card)
        self.scroll.setObjectName("menuScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(0)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        shell.addWidget(self.scroll, 1)
        self.content = QWidget()
        self.scroll.setWidget(self.content)
        self.scroll.viewport().setAutoFillBackground(False)
        self.content.setAutoFillBackground(False)
        layout = QVBoxLayout(self.content)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(9)
        self.icon_buttons = {}

        header = QHBoxLayout()
        header.setContentsMargins(1, 0, 1, 0)
        header.setSpacing(6)
        avatar = QLabel(card)
        avatar.setFixedSize(30, 30)
        avatar.setPixmap(_rounded_avatar_pixmap(avatar.width(), t["ring"], self.firefly_theme))
        self.avatar = avatar
        header.addWidget(avatar)
        name = QLabel("流萤", card)
        name.setObjectName("menuTitle")
        header.addWidget(name)
        self.status_label = QLabel(self._mood_label(self._active_mood), card)
        self.status_label.setObjectName("menuStatus")
        header.addWidget(self.status_label)
        header.addStretch(1)

        def shortcut(label, icon, callback, *, style, height, tool=False):
            button = QToolButton(self.content) if tool else QPushButton(self.content)
            if tool:
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
                button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setText(label)
            button.setObjectName(style)
            button.setFixedHeight(height)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setIconSize(QSize(18, 18) if tool else QSize(20, 16))
            button.clicked.connect(callback)
            self.icon_buttons[button] = icon
            return button

        header.addWidget(shortcut("任务提醒", "bell", self._open_reminders, style="menuReminder", height=30))
        layout.addLayout(header)

        primary = QHBoxLayout()
        primary.setSpacing(8)
        self.primary_btn = shortcut("打开对话", "chat", self._open_conversation, style="menuPrimaryBtn", height=40)
        look = shortcut("看看屏幕", "screen", self._look_screen_now, style="menuLook", height=40)
        look.setToolTip("让流萤看一眼当前屏幕并搭话")
        primary.addWidget(self.primary_btn, 6)
        primary.addWidget(look, 5)
        layout.addLayout(primary)

        quick = QHBoxLayout()
        quick.setSpacing(5)

        def quick_button(label, icon, callback):
            button = shortcut(label, icon, callback, style="menuQuick", height=50, tool=True)
            quick.addWidget(button, 1)
            return button

        self.top_btn = quick_button("置顶", "pin", self._toggle_on_top)
        self.click_through_btn = quick_button("穿透", "pointer", self._toggle_click_through)
        self.voice_btn = quick_button("语音", "sound", self._toggle_voice)
        self.call_btn = quick_button("通话", "phone", self._open_voice_call)
        quick_button("归位", "center", self._reset_position)
        self.top_btn.setProperty("active", bool(self.owner.always_on_top))
        self.click_through_btn.setProperty("active", bool(getattr(self.owner, "overlay_click_through", False)))
        self._update_click_through_tooltip(getattr(self.owner, "overlay_toggle_hotkey", ""))
        self.voice_btn.setProperty("active", bool(getattr(self.owner, "is_voice_enabled", lambda: False)()))
        self.voice_btn.setToolTip("开启或静音流萤语音播报")
        conv = getattr(self.owner, "conversation_window", None)
        call_ctrl = getattr(conv, "voice_call_controller", None)
        self.call_btn.setProperty("active", bool(getattr(call_ctrl, "active", False)))
        self.call_btn.setToolTip("和流萤实时语音通话")
        layout.addLayout(quick)

        watch = QFrame(self.content)
        watch.setObjectName("menuWatch")
        watch.setAccessibleName("屏幕陪伴")
        watch_row = QHBoxLayout(watch)
        watch_row.setContentsMargins(3, 3, 3, 3)
        watch_row.setSpacing(3)
        self._hovered_watch = None

        def watch_button(label, icon, callback):
            button = shortcut(label, icon, callback, style="menuWatchBtn", height=38, tool=True)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setIconSize(QSize(20, 20))
            button.installEventFilter(self)
            watch_row.addWidget(button, 1)
            return button

        self.live_watch_btn = watch_button("实时陪看", "watch", self._toggle_live_watch)
        self.lock_window_btn = watch_button("锁窗陪看", "window", lambda: self._show_window_picker(self.lock_window_btn))
        self.lock_window_btn.setToolTip("锁窗陪看 · 选择要陪看的窗口")
        self.companion_btn = watch_button("屏幕陪伴", "companion", self._toggle_screen_companion)
        self._sync_screen_companion(getattr(self.owner, "is_screen_companion_active", lambda: False)())
        self.bar_btn = watch_button("提示条", "bar", self._toggle_watch_bar)
        self.sync_live_watch(getattr(self.owner, "is_live_watch_active", lambda: False)())
        layout.addWidget(watch)
        # Swap the divider for an inline description without moving any buttons.
        hint_slot = QFrame(self.content)
        hint_slot.setFixedHeight(25)
        hint_layout = QGridLayout(hint_slot)
        hint_layout.setContentsMargins(0, 0, 0, 0)
        hint_layout.addWidget(self._divider(hint_slot), 0, 0)
        self.watch_hint = QLabel(hint_slot)
        self.watch_hint.setObjectName("menuWatchHint")
        self.watch_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.watch_hint.setFixedHeight(hint_slot.height())
        self.watch_hint.hide()
        hint_layout.addWidget(self.watch_hint, 0, 0)
        layout.addWidget(hint_slot)

        form_row = QHBoxLayout()
        form_row.setSpacing(6)
        switch = QFrame(card)
        switch.setObjectName("menuStepper")
        switch.setFixedHeight(36)
        choices = QHBoxLayout(switch)
        choices.setContentsMargins(2, 2, 2, 2)
        choices.setSpacing(2)
        self.form_buttons = {}
        for key, label in FORM_LABELS.items():
            button = QPushButton(label, switch)
            button.setObjectName("menuThemeBtn")
            button.setFixedHeight(28)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f"切换到{label}形态")
            button.clicked.connect(lambda _checked=False, value=key: self.owner.set_form(value))
            choices.addWidget(button, 1)
            self.form_buttons[key] = button
        form_row.addWidget(switch, 1)
        self.skin_btn = QPushButton(card)
        self.skin_btn.setObjectName("menuSkinBtn")
        self.skin_btn.setFixedHeight(36)
        self.skin_btn.setToolTip("选择服装")
        self.skin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.skin_btn.clicked.connect(self._show_skin_menu)
        self.skin_arrow = QLabel(self.skin_btn)
        self.skin_arrow.setObjectName("menuSkinArrow")
        self.skin_arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.skin_arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        form_row.addWidget(self.skin_btn, 1)
        layout.addLayout(form_row)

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
        self.outfit_buttons = {}
        for labels, buttons in ((SKIN_LABELS, self.skin_buttons), (OUTFITS, self.outfit_buttons)):
            for key, label in labels.items():
                button = QPushButton(label, self.skin_menu)
                button.setObjectName("menuChip")
                button.setFixedHeight(32)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _checked=False, skin=key: self._choose_skin(skin))
                buttons[key] = button
                skin_rows.addWidget(button)

        tabs = QFrame(self.content)
        tabs.setObjectName("menuTabs")
        tabs.setAccessibleName("桌宠功能")
        navigation = QHBoxLayout(tabs)
        navigation.setContentsMargins(2, 2, 2, 2)
        navigation.setSpacing(2)
        layout.addWidget(tabs)
        self.panels = {}
        self.tabs = {}
        for title in ("动作", "表情", "设置"):
            tab = QPushButton(title, tabs)
            tab.setObjectName("menuTab")
            tab.setCheckable(True)
            tab.setAutoExclusive(True)
            tab.setFixedHeight(32)
            tab.setCursor(Qt.CursorShape.PointingHandCursor)
            tab.clicked.connect(lambda _checked=False, name=title: self._show_panel(name))
            navigation.addWidget(tab, 1)
            self.tabs[title] = tab
            panel = QWidget(self.content)
            rows = QVBoxLayout(panel)
            rows.setContentsMargins(0, 2, 0, 2)
            rows.setSpacing(6)
            self.panels[title] = panel
            layout.addWidget(panel)
            panel.hide()
        settings = self.panels["设置"].layout()

        for title, items, columns in (("表情", MOOD_ITEMS, 4), ("动作", ACTION_ITEMS, 2)):
            panel = self.panels[title]
            section_layout = panel.layout()
            tray = self._chip_tray(panel, items, columns)
            if items is ACTION_ITEMS:
                self.action_layout = section_layout
                self.action_trays = {"动作": tray}
                self.action_picker = QFrame(panel)
                self.action_picker.setObjectName("menuCategories")
                self.action_picker.setAccessibleName("Q版动作分类")
                self.category_buttons = {}
                groups = QGridLayout(self.action_picker)
                groups.setContentsMargins(3, 3, 3, 3)
                groups.setSpacing(2)
                for i, key in enumerate(["动作", *reversed(CHIBI_PAGES)]):
                    button = QPushButton("常用" if key == "动作" else key, self.action_picker)
                    button.setObjectName("menuCategory")
                    button.setCheckable(True)
                    button.setAutoExclusive(True)
                    button.setFixedHeight(28)
                    button.setCursor(Qt.CursorShape.PointingHandCursor)
                    button.clicked.connect(lambda _checked=False, page=key: self._show_actions(page))
                    self.category_buttons[key] = button
                    # The first category spans two cells, leaving ten equal shortcuts.
                    cell = i + 1 if i else 0
                    groups.addWidget(button, cell // 4, cell % 4, 1, 2 if i == 0 else 1)
                for column in range(4):
                    groups.setColumnStretch(column, 1)
                section_layout.addWidget(self.action_picker)
            section_layout.addWidget(tray)

        scale_row = QHBoxLayout()
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(6)
        size_title = QLabel("大小", card)
        size_title.setObjectName("menuControlLabel")
        scale_row.addWidget(size_title)
        scale_row.addStretch(1)
        stepper = QFrame(card)
        stepper.setObjectName("menuStepper")
        stepper.setFixedHeight(32)
        stepper.setFixedWidth(142)
        stepper_layout = QHBoxLayout(stepper)
        stepper_layout.setContentsMargins(2, 2, 2, 2)
        stepper_layout.setSpacing(0)
        shrink_btn = QPushButton("−", stepper)
        shrink_btn.setObjectName("menuStepperBtn")
        shrink_btn.setFixedSize(32, 26)
        shrink_btn.setToolTip("缩小")
        shrink_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        shrink_btn.clicked.connect(lambda: self._scale_by(1 / 1.15))
        self.size_label = QLabel(f"{self.owner.width()}px", stepper)
        self.size_label.setObjectName("menuSizeLabel")
        self.size_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grow_btn = QPushButton("+", stepper)
        grow_btn.setObjectName("menuStepperBtn")
        grow_btn.setFixedSize(32, 26)
        grow_btn.setToolTip("放大")
        grow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        grow_btn.clicked.connect(lambda: self._scale_by(1.15))
        stepper_layout.addWidget(shrink_btn)
        stepper_layout.addWidget(self.size_label, 1)
        stepper_layout.addWidget(grow_btn)
        scale_row.addWidget(stepper)
        settings.addLayout(scale_row)

        opacity_row = QHBoxLayout()
        opacity_row.setContentsMargins(0, 0, 0, 0)
        opacity_row.setSpacing(6)
        opacity_title = QLabel("气泡透明", card)
        opacity_title.setObjectName("menuControlLabel")
        opacity_row.addWidget(opacity_title)
        opacity_row.addStretch(1)
        opacity_stepper = QFrame(card)
        opacity_stepper.setObjectName("menuStepper")
        opacity_stepper.setFixedHeight(32)
        opacity_stepper.setFixedWidth(142)
        opacity_layout = QHBoxLayout(opacity_stepper)
        opacity_layout.setContentsMargins(2, 2, 2, 2)
        opacity_layout.setSpacing(0)
        opacity_down_btn = QPushButton("−", opacity_stepper)
        opacity_down_btn.setObjectName("menuStepperBtn")
        opacity_down_btn.setFixedSize(32, 26)
        opacity_down_btn.setToolTip("降低气泡与陪看浮条不透明度")
        opacity_down_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        opacity_down_btn.clicked.connect(lambda: self._step_opacity(-10))
        current_opacity = _clamp_overlay_opacity(getattr(self.owner, "overlay_opacity", DEFAULT_OVERLAY_OPACITY))
        self.opacity_label = QLabel(f"{current_opacity}%", opacity_stepper)
        self.opacity_label.setObjectName("menuSizeLabel")
        self.opacity_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        opacity_up_btn = QPushButton("+", opacity_stepper)
        opacity_up_btn.setObjectName("menuStepperBtn")
        opacity_up_btn.setFixedSize(32, 26)
        opacity_up_btn.setToolTip("提高气泡与陪看浮条不透明度")
        opacity_up_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        opacity_up_btn.clicked.connect(lambda: self._step_opacity(10))
        opacity_layout.addWidget(opacity_down_btn)
        opacity_layout.addWidget(self.opacity_label, 1)
        opacity_layout.addWidget(opacity_up_btn)
        opacity_row.addWidget(opacity_stepper)
        settings.addLayout(opacity_row)

        theme_row = QHBoxLayout()
        theme_row.setContentsMargins(0, 0, 0, 0)
        theme_row.setSpacing(6)
        theme_title = QLabel("主题", card)
        theme_title.setObjectName("menuControlLabel")
        theme_row.addWidget(theme_title)
        theme_row.addStretch(1)
        theme_switch = QFrame(card)
        theme_switch.setObjectName("menuStepper")
        theme_switch.setFixedHeight(32)
        theme_switch.setFixedWidth(142)
        theme_layout = QHBoxLayout(theme_switch)
        theme_layout.setContentsMargins(2, 2, 2, 2)
        theme_layout.setSpacing(2)
        self.dark_theme_btn = QPushButton("深色", theme_switch)
        self.dark_theme_btn.setObjectName("menuThemeBtn")
        self.dark_theme_btn.setFixedHeight(26)
        self.dark_theme_btn.setProperty("active", self.theme_name == "dark")
        self.dark_theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dark_theme_btn.clicked.connect(lambda: self._set_theme("dark"))
        self.light_theme_btn = QPushButton("明亮", theme_switch)
        self.light_theme_btn.setObjectName("menuThemeBtn")
        self.light_theme_btn.setFixedHeight(26)
        self.light_theme_btn.setProperty("active", self.theme_name == "light")
        self.light_theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.light_theme_btn.clicked.connect(lambda: self._set_theme("light"))
        theme_layout.addWidget(self.dark_theme_btn, 1)
        theme_layout.addWidget(self.light_theme_btn, 1)
        theme_row.addWidget(theme_switch)
        settings.addLayout(theme_row)

        mirror_row = QHBoxLayout()
        mirror_row.setContentsMargins(0, 0, 0, 0)
        mirror_row.setSpacing(6)
        mirror_title = QLabel("朝向", card)
        mirror_title.setObjectName("menuControlLabel")
        mirror_row.addWidget(mirror_title)
        mirror_row.addStretch(1)
        mirror_switch = QFrame(card)
        mirror_switch.setObjectName("menuStepper")
        mirror_switch.setFixedHeight(32)
        mirror_switch.setFixedWidth(142)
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
            btn.setFixedHeight(26)
            btn.setProperty("active", active_mirror_mode == mode)
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, value=mode: self._set_mirror_mode(value))
            self.mirror_buttons[mode] = btn
            mirror_layout.addWidget(btn, 1)
        mirror_row.addWidget(mirror_switch)
        settings.addLayout(mirror_row)

        # Keep both commands outside the scrolling, reversible menu content.
        shell.addWidget(self._divider(card))
        footer = QHBoxLayout()
        footer.setContentsMargins(4, 0, 4, 0)
        footer.setSpacing(6)
        for label, icon, callback, style in (
            ("重启", "restart", self._restart, "menuFooterBtn"),
            ("退出", "quit", self._quit, "menuDangerBtn"),
        ):
            button = shortcut(f"{label}应用", icon, callback, style=style, height=34, tool=True)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setIconSize(QSize(20, 20))
            button.setAccessibleName(label)
            button.setToolTip(f"{label} FireFlyCCW")
            button.installEventFilter(self)
            footer.addWidget(button, 1)
        shell.addLayout(footer)

        outer.addWidget(card)
        self.setStyleSheet(self._stylesheet(t))
        self._update_icons(t)
        self.sync_skin()
        self._show_panel("表情" if self.action_picker.isHidden() else "动作")
        self._bind_theme_signals()

    def _show_panel(self, title):
        self.skin_menu.hide()
        for name, panel in self.panels.items():
            panel.setVisible(name == title)
        self.tabs[title].setChecked(True)
        self._fit_menu(self.screen())

    def _fit_menu(self, screen):
        area = screen.availableGeometry()
        left, top, right, bottom = self._OUTER_MARGINS
        self.content.layout().setSpacing(6 if area.height() < 620 else 9)
        self.content.layout().activate()
        # The scroll area has an Ignored size policy. The shell hint accounts
        # for the non-scrolling footer, spacing and padding only.
        shell = self.card.layout()
        self._footer_height = shell.sizeHint().height() - shell.contentsMargins().top()
        height = self.content.layout().sizeHint().height() + shell.sizeHint().height() + top + bottom
        height = min(area.height(), height)
        y = self.y() + self.height() - height if self._opens_up else self.y()
        self.setFixedSize(min(area.width(), self._CARD_WIDTH + left + right), height)
        if self.isVisible():
            self.move(max(area.left(), min(self.x(), area.right() + 1 - self.width())),
                      max(area.top(), min(y, area.bottom() + 1 - height)))

    def _show_actions(self, page):
        if page not in self.action_trays:
            items = CHIBI_PAGES[page]
            columns = min(3, (len(items) + 1) // 2)
            tray = self._chip_tray(self.panels["动作"], items, columns)
            if page == "作息":
                for name, tip in CHIBI_ROUTINE_TIPS.items():
                    self.mood_buttons[name].setToolTip(tip)
                for name, label in (
                    ("quiet", "作息已暂停，点击关闭安静模式"),
                    ("movement", "漫步已暂停，点击开启移动"),
                ):
                    button = self._action_button(tray, label, name)
                    button.setProperty("active", True)
                    tray.layout().addWidget(button)
                    self.routine_buttons[name] = button
            self.action_layout.addWidget(tray)
            self.action_trays[page] = tray
        for key, tray in self.action_trays.items():
            tray.setVisible(key == page)
        self.category_buttons[page].setChecked(True)
        if not self.action_picker.isHidden():
            self.owner.chibi_page = page
        self._sync_life()
        self.sync_mood(self.owner.current_mood)
        self.action_trays[page].layout().activate()
        self.action_layout.activate()
        self.panels["动作"].updateGeometry()
        self._fit_menu(self.screen())

    def _sync_life(self):
        life = getattr(self.owner, "life", None)
        if life is None:
            return
        for name, label in life.options().items():
            if name in self.mood_buttons:
                self.mood_buttons[name].setText(f"{CHIBI_LABELS[name]}  {label}")
        for name, button in self.routine_buttons.items():
            blocked = life.quiet if name == "quiet" else life.roam and not life.movement
            button.setVisible(blocked)
            button.setEnabled(self.owner.ready)
        for name, label in (("quiet", "安静"), ("movement", "移动")):
            if name in self.mood_buttons:
                self.mood_buttons[name].setText(label + ("开" if getattr(life, name) else "关"))
        for name in DOCKS | TRAVEL:
            if name in self.mood_buttons:
                self.mood_buttons[name].setEnabled(self.owner.ready and life.movement)

    def _action_button(self, tray, label, mood):
        button = QPushButton(label, tray)
        button.setObjectName("menuChip")
        button.setFixedHeight(32)
        button.setEnabled(self.owner.ready)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda: self._pick_mood(mood))
        return button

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
                btn = self._action_button(tray, label, mood)
                btn.setProperty("active", mood == self.owner.current_mood)
                self.mood_buttons[mood] = btn
                row.addWidget(btn, 1)
            tray_layout.addLayout(row)
        return tray

    @staticmethod
    def _mood_label(mood: str) -> str:
        return {mood: label for label, mood in MOOD_ITEMS + ACTION_ITEMS}.get(mood, CHIBI_LABELS.get(mood, ""))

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
            #menuTitle {{ color: {t["ink"]}; font-size: 15px; font-weight: 600; }}
            #menuStatus {{ color: {t["muted"]}; font-size: 11px; }}
            #menuReminder {{ color: {t["ink_secondary"]}; background: transparent; border: none; border-radius: 7px; padding: 0 5px; font-size: 12px; }}
            #menuLook {{ color: {t["ink"]}; background: {t["active_bg"]}; border: 1px solid {t["active_border"]}; border-radius: 10px; font-size: 13px; font-weight: 600; }}
            #menuQuick {{ background: transparent; color: {t["ink_secondary"]}; border: 1px solid transparent; border-radius: 9px; font-size: 12px; }}
            #menuWatch, #menuTray {{ background: {t["tray"]}; border: 1px solid {t["tray_border"]}; border-radius: 11px; }}
            #menuPrimaryBtn {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {t["primary_top"]}, stop:1 {t["primary_bottom"]}); color: {t["primary_fg"]}; border: 1px solid {t["primary_bottom"]}; border-radius: 10px; padding: 4px 8px; font-size: 14px; font-weight: 600; }}
            #menuPrimaryBtn:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {t["primary_hover_top"]}, stop:1 {t["primary_hover_bottom"]}); }}
            #menuScroll {{ background: transparent; border: none; }}
            #menuScroll QScrollBar:vertical {{ background: transparent; width: 4px; }}
            #menuScroll QScrollBar::handle:vertical {{ background: {t["active_border"]}; min-height: 32px; border-radius: 3px; }}
            #menuScroll QScrollBar::handle:vertical:hover {{ background: {t["accent"]}; }}
            #menuScroll QScrollBar::add-line:vertical, #menuScroll QScrollBar::sub-line:vertical {{ height: 0; }}
            #menuScroll QScrollBar::add-page:vertical, #menuScroll QScrollBar::sub-page:vertical {{ background: transparent; }}
            #menuTabs {{ background: {t["tray"]}; border-radius: 10px; }}
            #menuTab {{ color: {t["ink_secondary"]}; background: transparent; border: 1px solid transparent; border-radius: 8px; font-size: 13px; }}
            #menuTab:hover {{ color: {t["ink"]}; background: {t["hover"]}; }}
            #menuTab:checked {{ color: {t["ink"]}; background: {t["card"]}; border-color: {t["divider"]}; font-weight: 600; }}
            #menuCategories {{ background: transparent; }}
            #menuCategory {{ color: {t["ink"]}; background: transparent; border: none; border-radius: 7px; padding: 0; font-size: 12px; }}
            #menuCategory:hover {{ color: {t["ink"]}; background: {t["hover"]}; }}
            #menuCategory:checked {{ color: {_accent_foreground(t["accent"])}; background: {t["accent"]}; font-weight: 600; }}
            #menuControlLabel {{ color: {t["ink_secondary"]}; font-size: 12px; font-weight: 600; }}
            #menuChip {{ background: {t["surface"]}; color: {t["ink"]}; border: 1px solid transparent; border-radius: 8px; padding: 3px 5px; font-size: 13px; font-weight: 500; }}
            #menuTray #menuChip {{ font-size: 12px; padding: 2px 3px; }}
            #menuWatchBtn {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 0; }}
            #menuWatchHint {{ background: {t["surface"]}; color: {t["ink"]}; border-radius: 7px; font-size: 12px; }}
            #menuChip:hover:enabled, #menuWatchBtn:hover, #menuReminder:hover, #menuQuick:hover {{ background: {t["active_bg"]}; color: {t["ink"]}; }}
            #menuLook:hover, #menuQuick:hover, #menuWatchBtn:hover {{ border-color: {t["active_border"]}; }}
            #menuLook:hover {{ background: {t["primary_hover"]}; }}
            #menuChip:disabled {{ color: {t["muted"]}; }}
            #menuQuick[active="true"], #menuWatchBtn[active="true"], #menuChip[active="true"] {{ background: {t["active_bg"]}; border-color: {t["active_border"]}; color: {t["accent"]}; font-weight: 600; }}
            #menuStepper, #menuSkinBtn {{ background: {t["surface"]}; border: 1px solid {t["divider"]}; border-radius: 8px; }}
            #menuSkinBtn {{ color: {t["ink_secondary"]}; font-size: 13px; font-weight: 500; }}
            #menuSkinBtn:hover, #menuSkinBtn:pressed {{ background: {t["hover"]}; border-color: {t["active_border"]}; }}
            #menuSkinArrow {{ color: {t["accent"]}; font-size: 17px; font-weight: 600; background: transparent; }}
            #outfitMenu > #menuChip:focus {{ border-color: {t["active_border"]}; }}
            #menuStepperBtn {{ background: transparent; color: {t["ink_secondary"]}; border: none; border-radius: 6px; font-size: 14px; font-weight: 600; }}
            #menuStepperBtn:hover {{ background: {t["hover"]}; color: {t["ink"]}; }}
            #menuThemeBtn {{ background: transparent; color: {t["ink_secondary"]}; border: 1px solid transparent; border-radius: 6px; padding: 0 2px; font-size: 12px; font-weight: 500; }}
            #menuThemeBtn:hover {{ background: {t["hover"]}; color: {t["ink"]}; }}
            #menuThemeBtn[active="true"] {{ background: {t["active_bg"]}; border-color: {t["active_border"]}; color: {t["accent"]}; font-weight: 600; }}
            #menuSizeLabel {{ color: {t["ink_secondary"]}; font-size: 12px; font-weight: 500; }}
            #menuDivider {{ background: {t["divider"]}; border: none; }}
            #menuFooterBtn, #menuDangerBtn {{ background: transparent; color: {t["ink"]}; font-size: 12px; border: none; border-radius: 8px; padding: 0; }}
            #menuFooterBtn:hover, #menuDangerBtn:hover {{ padding-left: 11px; }}
            #menuFooterBtn:hover {{ background: {t["active_bg"]}; }}
            #menuDangerBtn {{ color: {t["danger"]}; }}
            #menuDangerBtn:hover {{ background: {t["danger_hover"]}; }}
        """

    def eventFilter(self, watched, event):
        if watched.objectName() == "menuWatchBtn":
            if event.type() == QEvent.Type.Enter:
                self._hovered_watch = watched
                self.watch_hint.setText(watched.toolTip())
                self.watch_hint.show()
            elif event.type() == QEvent.Type.ToolTip:
                return True
            elif self._hovered_watch is watched:
                if event.type() == QEvent.Type.ToolTipChange:
                    self.watch_hint.setText(watched.toolTip())
                elif event.type() in (QEvent.Type.Leave, QEvent.Type.Hide):
                    self._hovered_watch = None
                    self.watch_hint.hide()
        elif event.type() == QEvent.Type.Enter:
            watched.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        elif event.type() in (QEvent.Type.Leave, QEvent.Type.Hide):
            watched.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        return super().eventFilter(watched, event)

    def _refresh_style(self, widget: QWidget):
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _open_conversation(self):
        self.close()
        self.owner.conversation_requested.emit()

    def _open_voice_call(self):
        conv = getattr(self.owner, "conversation_window", None)
        self.close()
        if conv is not None and hasattr(conv, "open_voice_call"):
            conv.open_voice_call()

    def _open_reminders(self):
        reminders = self.owner.conversation_window.reminders
        self.close()
        reminders.reveal()

    def _poll_mood(self):
        if hasattr(self.owner, "request_mood_sync"):
            self.owner.request_mood_sync()
        ready = bool(getattr(self.owner, "ready", False))
        for btn in self.mood_buttons.values():
            if btn.isEnabled() != ready:
                btn.setEnabled(ready)
        self._sync_life()

    def sync_mood(self, mood: str):
        if not isinstance(mood, str) or not mood:
            return
        # The renderer only sees the current facing, not the whole route.
        route = getattr(getattr(self.owner, "life", None), "mode", "")
        if mood in STRIDES and route in TRAVEL:
            mood = route
        self._active_mood = mood
        self.status_label.setText(self._mood_label(mood))
        for key, btn in self.mood_buttons.items():
            desired = key == mood
            if bool(btn.property("active")) != desired and not btn.isDown():
                btn.setProperty("active", desired)
                self._refresh_style(btn)

    def _pick_mood(self, mood: str):
        if getattr(self.owner, "form", "") == "chibi" and self.owner.life.choose(mood):
            if self.owner.chibi_page == "作息" and mood in {"quiet", "movement", "roam"}:
                self._show_actions("作息")
            else:
                self._sync_life()
            return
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
        self.avatar.setPixmap(_rounded_avatar_pixmap(self.avatar.width(), t["ring"], self.firefly_theme))
        self.dark_theme_btn.setProperty("active", self.theme_name == "dark")
        self.light_theme_btn.setProperty("active", self.theme_name == "light")
        self.setStyleSheet(self._stylesheet(t))
        self._update_icons(t)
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
        form = getattr(self.owner, "form", "live2d")
        state = getattr(self.owner, "state", {})
        for key, button in self.form_buttons.items():
            button.setProperty("active", key == form)
            button.setEnabled(self.owner.ready and key in state.get("availableForms", ["live2d"]))
            self._refresh_style(button)
        chibi = form == "chibi"
        self.size_label.setText(f"{self.owner.width()}px")
        self.action_picker.setVisible(chibi)
        self._show_actions(getattr(self.owner, "chibi_page", "动作") if chibi else "动作")
        current = self.owner.life.outfit if chibi else getattr(self.owner, "skin", "classic")
        labels = OUTFITS if chibi else SKIN_LABELS
        self.skin_btn.setText(labels[current])
        self.skin_btn.setAccessibleName(f"{FORM_LABELS[form]}服装，当前为{labels[current]}")
        self.current_skin_button = (self.outfit_buttons if chibi else self.skin_buttons)[current]
        for buttons, visible in ((self.skin_buttons, not chibi), (self.outfit_buttons, chibi)):
            for key, button in buttons.items():
                button.setVisible(visible)
                if visible:
                    loaded = chibi or key in state.get("availableSkins", ["classic"])
                    button.setProperty("active", key == current)
                    button.setEnabled(self.owner.ready and loaded)
                    button.setToolTip("" if loaded else f"{labels[key]}资源未就绪")
                    self._refresh_style(button)
        if self.isVisible():
            self._position_skin_menu()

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
        self.skin_arrow.setGeometry(4 if open_left else self.skin_btn.width() - 22, 0, 18, self.skin_btn.height())
        current = self.current_skin_button
        y = anchor.y() - current.geometry().center().y()
        menu.move(max(screen.left(), min(x, screen.right() - menu.width() + 1)),
                  max(screen.top(), min(y, screen.bottom() - menu.height() + 1)))

    def _show_skin_menu(self):
        if self.skin_menu.isVisible():
            self.skin_menu.close()
            return
        self.sync_skin()
        self.skin_menu.show()
        self.current_skin_button.setFocus()

    def _choose_skin(self, skin):
        self.skin_menu.close()
        if getattr(self.owner, "form", "live2d") == "chibi":
            self.owner.set_chibi_outfit(skin)
        else:
            self.owner.set_skin(skin)
        self.sync_skin()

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
        self._sync_screen_companion(self.owner.toggle_screen_companion())

    def _sync_screen_companion(self, enabled: bool):
        self.companion_btn.setProperty("active", bool(enabled))
        self.companion_btn.setToolTip("屏幕陪伴 · 暂停自动互动" if enabled else "屏幕陪伴 · 开启自动互动")
        self._refresh_style(self.companion_btn)

    def _toggle_live_watch(self):
        active = bool(self.owner.toggle_live_watch())
        self.sync_live_watch(active)
        if active:
            self.close()

    def sync_live_watch(self, active: bool):
        self.live_watch_btn.setProperty("active", bool(active))
        self.live_watch_btn.setText("结束陪看" if active else "实时陪看")
        self.live_watch_btn.setToolTip("结束陪看 · 停止实时陪看" if active else "实时陪看 · 连续观察屏幕变化")
        self._refresh_style(self.live_watch_btn)
        visible = getattr(self.owner, "live_watch_bar_visible", True)
        self.bar_btn.setText("隐藏提示条" if visible else "显示提示条")
        self.bar_btn.setToolTip(f"{self.bar_btn.text()} · 不影响实时陪看")
        self.bar_btn.setProperty("active", bool(active and visible))
        self._refresh_style(self.bar_btn)

    def _toggle_watch_bar(self):
        self.owner.set_live_watch_bar_visible(not self.owner.live_watch_bar_visible)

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
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        geo = screen.availableGeometry()
        self._opens_up = global_pos.y() > geo.center().y()
        # Expand the trays away from the pointer, keeping their tabs stationary.
        direction = QVBoxLayout.Direction.BottomToTop if self._opens_up else QVBoxLayout.Direction.TopToBottom
        self.content.layout().setDirection(direction)
        self.action_layout.setDirection(direction)
        self._fit_menu(screen)
        w, h = self.width(), self.height()
        owner_geometry = getattr(self.owner, "_visual_geometry", None)
        owner_geo = owner_geometry() if callable(owner_geometry) else self.owner.frameGeometry()
        gap = 6
        min_x, max_x = geo.left(), max(geo.left(), geo.right() - w + 1)
        min_y, max_y = geo.top(), max(geo.top(), geo.bottom() - h + 1)
        outer_left, top, outer_right, bottom = self._OUTER_MARGINS
        right_x = owner_geo.right() - outer_left + gap
        left_x = owner_geo.left() - w + outer_right - gap
        if min_x <= right_x <= max_x:
            x = right_x
        elif min_x <= left_x <= max_x:
            x = left_x
        else:
            x = global_pos.x() - w // 2
        # Align the primary row with the pointer and grow away from it.
        inset = self.avatar.height() + self.content.layout().spacing() + self.primary_btn.height() // 2
        offset = (h - bottom - self._footer_height - inset if self._opens_up
                  else top + self.card.layout().contentsMargins().top() + inset)
        y = global_pos.y() - offset
        self.move(max(min_x, min(x, max_x)), max(min_y, min(y, max_y)))
        self.show()
        scroll = self.scroll.verticalScrollBar()
        scroll.setValue(scroll.maximum() if self._opens_up else 0)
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
        normalized = direction if direction in {"bottom", "top", "left", "right"} else "bottom"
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
        if self.tail_direction in {"bottom", "top"}:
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
            if self.tail_direction == "top":
                return QTransform(1, 0, 0, -1, 0, height).map(path)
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
        if self.tail_direction != "top":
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
        self.body_scroll = QScrollArea(self.card)
        self.body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body_scroll.setWidget(self.body)
        self.body_scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.body_scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(self.body_scroll)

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
        top = 12 + (tail if direction == "top" else 0)
        bottom = 12 + (tail if direction == "bottom" else 0)
        self._card_layout.setContentsMargins(left, top, right, bottom)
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

    def _stop_fade_animation(self):
        anim = getattr(self, "_fade_animation", None)
        if anim is None:
            return
        if _is_qt_alive(anim):
            anim.stop()
        else:
            self._fade_animation = None

    def set_overlay_opacity(self, opacity: int):
        self._opacity = _clamp_overlay_opacity(opacity)
        target = self._opacity / 100.0
        self._stop_fade_animation()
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
        self._stop_fade_animation()
        self._message = message
        self._topic = topic
        self.body_scroll.verticalScrollBar().setValue(0)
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
            anim = getattr(self, "_fade_animation", None)
            if anim is None or not _is_qt_alive(anim):
                anim = QPropertyAnimation(self, b"windowOpacity", self)
                anim.setDuration(160)
                anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                self._fade_animation = anim
            anim.stop()
            anim.setStartValue(0.0)
            anim.setEndValue(target_opacity)
            anim.start()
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
                # A new child of an already visible widget is otherwise shown
                # on the next event loop turn, after the bubble was positioned.
                button.show()
        self.quick_reply_layout.activate()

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
        self.body_scroll.verticalScrollBar().setValue(0)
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
        self.body_scroll.setFixedHeight(max(1, body_height))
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
                # Scroll only the text so input and quick replies stay accessible
                # on high-DPI screens, even when the message fills the work area.
                screen = QApplication.screenAt(self.owner.frameGeometry().center()) or QApplication.primaryScreen()
                self._work_height = screen.availableGeometry().height()
                limit = self._work_height - 8 + self._OUTER_MARGINS[1] + self._OUTER_MARGINS[3]
                if total_h > limit:
                    text_width = body_width - self.body_scroll.verticalScrollBar().sizeHint().width()
                    self.body.setMaximumHeight(16777215)
                    self.body.setFixedWidth(text_width)
                    self.body.setFixedHeight(self.body.heightForWidth(text_width))
                    self.body_scroll.setFixedHeight(max(24, body_height - (total_h - limit)))
                    total_h = limit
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
        owner_geometry = getattr(self.owner, "_visual_geometry", None)
        owner_geo = owner_geometry() if callable(owner_geometry) else self.owner.frameGeometry()
        screen = QApplication.screenAt(owner_geo.center()) or QApplication.primaryScreen()
        if getattr(self, "_work_height", None) != screen.availableGeometry().height():
            self._fit_height()
        geo = screen.availableGeometry().adjusted(4, 4, -4, -4)
        outer_left, outer_top, outer_right, outer_bottom = self._OUTER_MARGINS
        chibi = getattr(self.owner, "form", None) == "chibi"
        head_ratio = 0.5 if chibi else (0.54 if getattr(self.owner, "mirrored", False) else 0.46)
        head_x = owner_geo.left() + int(owner_geo.width() * head_ratio)
        head_y = owner_geo.top() + int(owner_geo.height() * 0.24)
        # Position the visible card, not its transparent shadow. Q-version
        # outfits fill the top of the window, including ears and raised hands.
        gap = 8 if chibi else -min(24, int(owner_geo.height() * 0.09))
        above = owner_geo.top() - gap
        below = owner_geo.bottom() + 1 + 8
        left = owner_geo.left() - 8
        right = owner_geo.right() + 1 + 8
        width = self.width() - outer_left - outer_right
        height = self.height() - outer_top - outer_bottom
        if self.card.tail_direction in {"left", "right"}:
            height += self._TAIL_HEIGHT
        if above - height >= geo.top():
            direction = "bottom"
        elif left - width >= geo.left():
            direction = "right"
        elif right + width <= geo.right() + 1:
            direction = "left"
        elif below + height <= geo.bottom() + 1:
            direction = "top"
        else:
            # Use the wider side when only the transparent stage margins fit.
            direction = "right" if left - geo.left() >= geo.right() - right else "left"
        if direction != self.card.tail_direction:
            self._set_card_margins(direction)
            if self._interactive and self._quick_replies:
                self._render_quick_replies(self.card.maximumWidth())
            self._fit_height()
        height = self.height() - outer_top - outer_bottom
        vertical = direction in {"bottom", "top"}
        if vertical:
            x = owner_geo.center().x() - width // 2
            y = above - height if direction == "bottom" else below
        else:
            x = left - width if direction == "right" else right
            y = head_y - int(height * 0.32)
        x = max(geo.left(), min(x, geo.right() + 1 - width))
        y = max(geo.top(), min(y, geo.bottom() + 1 - height))
        self.card.set_tail(direction, head_x - x if vertical else head_y - y)
        target = QPoint(x - outer_left, y - outer_top)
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
        self._stop_fade_animation()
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


class _ChibiMotionOverlay(QWidget):
    """Pure raster surface used while the WebEngine avatar stays stationary."""

    def __init__(self, owner: "Live2DWindow"):
        super().__init__(None)
        self.owner = owner
        self._frame: QImage | None = None
        self._mode = ""
        self._click_through = False
        self._press_pos: QPoint | None = None
        self._win_pos: QPoint | None = None
        self._dragged = False
        self._press_time = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.set_interaction_mode("")
        self.set_always_on_top(bool(getattr(owner, "always_on_top", True)))

    def set_frame(self, image: QImage):
        self._frame = image
        self.update()

    def paintEvent(self, event):
        if self._frame is None or self._frame.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(self.rect(), self._frame)

    def set_always_on_top(self, enabled: bool):
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if enabled:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if self._click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        visible = self.isVisible()
        if flags != self.windowFlags():
            self.setWindowFlags(flags)
            if visible:
                self.show()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self._click_through)
        if self.isVisible():
            _apply_click_through_win32(self, self._click_through)

    def set_interaction_mode(self, mode: str):
        self._mode = mode if mode in {"drag", "travel"} else ""
        self._click_through = self._mode == "drag"
        visible = self.isVisible()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, self._click_through)
        has_flag = bool(self.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        if has_flag != self._click_through:
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, self._click_through)
            if visible:
                self.show()
        _apply_click_through_win32(self, self._click_through)

    def is_local_point_opaque(self, x: float, y: float) -> bool:
        frame = self._frame
        if frame is None or frame.isNull():
            return True
        width, height = self.width(), self.height()
        if width <= 0 or height <= 0:
            return True
        fx = float(x) * frame.width() / width
        fy = float(y) * frame.height() / height
        ix, iy = round(fx), round(fy)
        for yy in range(max(0, iy - 1), min(frame.height(), iy + 2)):
            for xx in range(max(0, ix - 1), min(frame.width(), ix + 2)):
                if frame.pixelColor(xx, yy).alpha() >= 20:
                    return True
        return False

    def _event_is_opaque(self, event) -> bool:
        if self._mode != "travel" or self._dragged:
            return True
        pos = event.position()
        if self.is_local_point_opaque(pos.x(), pos.y()):
            return True
        event.ignore()
        return False

    def _stop_travel_for_interaction(self):
        pause = getattr(self.owner, "_pause_travel_for_overlay_interaction", None)
        if callable(pause):
            pause()
        else:
            life = getattr(self.owner, "life", None)
            stop = getattr(life, "stop", None)
            if callable(stop):
                stop(end_motion_surface=False)

    def mousePressEvent(self, event):
        if not self._event_is_opaque(event):
            return
        if self._mode != "travel":
            event.ignore()
            return
        life = getattr(self.owner, "life", None)
        if getattr(life, "mode", "") not in TRAVEL:
            event.ignore()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._stop_travel_for_interaction()
            self._press_pos = event.globalPosition().toPoint()
            self._win_pos = QPoint(self.pos())
            self._dragged = False
            self._press_time = time.monotonic()
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._stop_travel_for_interaction()
            end = getattr(self.owner, "_end_chibi_motion_surface", None)
            if callable(end):
                end(self.pos(), immediate=True)
            menu = getattr(self.owner, "show_menu", None)
            if callable(menu):
                menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event):
        if self._mode != "travel" or self._press_pos is None:
            event.ignore()
            return
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            event.ignore()
            return
        current = event.globalPosition().toPoint()
        delta = current - self._press_pos
        if not self._dragged and delta.x() * delta.x() + delta.y() * delta.y() >= 36:
            self._dragged = True
            set_mood = getattr(self.owner, "set_mood", None)
            if callable(set_mood):
                set_mood("lift")
        if self._dragged and self._win_pos is not None:
            target = self._win_pos + delta
            screen = QApplication.screenAt(current) or self.owner.screen()
            area = screen.availableGeometry()
            half = self.width() // 2
            margin = min(self.height() // 3, area.width() // 2)
            target.setX(max(area.left() + margin - half, min(area.right() - margin - half, target.x())))
            target.setY(max(area.top(), min(area.bottom() + 1 - self.height(), target.y())))
            self.move(target)
            schedule = getattr(self.owner, "_schedule_bubble_reposition", None)
            if callable(schedule):
                schedule(immediate=False)
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._mode != "travel" or event.button() != Qt.MouseButton.LeftButton or self._press_pos is None:
            event.ignore()
            return
        if not self._dragged and not self._event_is_opaque(event):
            return
        end = getattr(self.owner, "_end_chibi_motion_surface", None)
        target = QPoint(self.pos())
        if callable(end):
            end(target)
        if self._dragged:
            set_mood = getattr(self.owner, "set_mood", None)
            life = getattr(self.owner, "life", None)
            if callable(set_mood):
                set_mood(getattr(life, "task", "") or "idle")
            command = getattr(self.owner, "command", None)
            if callable(command):
                command("holdTask", getattr(life, "task", ""))
        else:
            tap = getattr(self.owner, "tap", None)
            if callable(tap):
                pos = event.position()
                tap(pos.x(), pos.y(), time.monotonic() - self._press_time >= 0.48)
        self._press_pos = None
        self._win_pos = None
        self._dragged = False
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if not self._event_is_opaque(event) or event.button() != Qt.MouseButton.LeftButton:
            return
        self._stop_travel_for_interaction()
        end = getattr(self.owner, "_end_chibi_motion_surface", None)
        if callable(end):
            end(self.pos(), immediate=True)
        signal = getattr(self.owner, "conversation_requested", None)
        if signal is not None:
            signal.emit()
        event.accept()

    def wheelEvent(self, event):
        if not self._event_is_opaque(event):
            return
        self._stop_travel_for_interaction()
        end = getattr(self.owner, "_end_chibi_motion_surface", None)
        if callable(end):
            end(self.pos(), immediate=True)
        scale = getattr(self.owner, "scale", None)
        if callable(scale):
            scale(1.08 if event.angleDelta().y() > 0 else 1 / 1.08)
        event.accept()

    def moveEvent(self, event):
        schedule = getattr(self.owner, "_schedule_bubble_reposition", None)
        if callable(schedule):
            schedule(immediate=False)
        super().moveEvent(event)


class Live2DWindow(QWidget):
    conversation_requested = Signal()
    _chibi_frame_received = Signal(int, int, int, bytes)

    _WM_ENTERSIZEMOVE = 0x0231
    _WM_EXITSIZEMOVE = 0x0232
    _OVERLAY_HOTKEY_ID = _OVERLAY_HOTKEY_ID
    _FOCUS_THROTTLE_MS = 33
    _GLOBAL_FOCUS_POLL_MS = 50
    _DRAG_MOVE_COALESCE_MS = 8
    _CHIBI_DRAG_MOVE_COALESCE_MS = 16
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

    def __init__(self, url: str, *, check: bool = False, screenshot: Path | None = None,
                 data_root: Path = DATA_ROOT, asset_server=None):
        super().__init__()
        self._url = url
        self._asset_server = asset_server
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
        self._width_save_timer = QTimer(self)
        self._width_save_timer.setSingleShot(True)
        self._width_save_timer.setInterval(250)
        self._width_save_timer.timeout.connect(self._persist_width)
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
        self._chibi_motion_overlay: _ChibiMotionOverlay | None = None
        self._chibi_motion_active = False
        self._chibi_motion_mode = ""
        self._chibi_stream_id = 0
        self._chibi_stream_seq = 0
        self._chibi_motion_final_pos: QPoint | None = None
        self._chibi_motion_settle_timer = QTimer(self)
        self._chibi_motion_settle_timer.setSingleShot(True)
        self._chibi_motion_settle_timer.setInterval(60)
        self._chibi_motion_settle_timer.timeout.connect(self._finish_chibi_motion_handoff)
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
        self.live_watch_bar_visible = self.settings.value("live_watch_bar_visible", True, type=bool)
        self.life = ChibiLife(self)
        self._game_detector = GameCompatibility(data_root)
        self.manual_game_mode = not check and self.settings.value("manual_game_mode", False, type=bool)
        self.game_compatibility = False
        saved_skin = "classic" if check else self.settings.value("skin", "classic")
        # Old desktop.ini stored the Q form as a Live2D skin.
        saved_form = "live2d" if check else self.settings.value("form", "live2d")
        if saved_skin == "chibi":
            saved_form, saved_skin = "chibi", "classic"
            self.settings.setValue("form", saved_form)
            self.settings.setValue("skin", saved_skin)
            self.settings.sync()
        self.form = saved_form if saved_form in FORM_LABELS else "live2d"
        self.chibi_page = "动作"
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
        self._chibi_frame_received.connect(self._apply_chibi_stream_frame)
        set_frame_handler = getattr(asset_server, "set_chibi_frame_handler", None)
        if callable(set_frame_handler):
            try:
                set_frame_handler(self._on_chibi_frame_from_server)
            except (AttributeError, RuntimeError, TypeError):
                pass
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
        self._form_widths = {
            "live2d": max(240, min(900, width)),
            "chibi": max(120, min(900, width if check else int(self.settings.value("chibi/width", width)))),
        }
        width = self._form_widths[self.form]
        self.resize(width, round(width * 0.7))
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
        self.view.load(self._renderer_url(url))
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

    def _on_chibi_frame_from_server(self, stream_id: int, width: int, height: int, data: bytes):
        if stream_id == getattr(self, "_chibi_stream_id", 0):
            self._chibi_frame_received.emit(stream_id, width, height, data)

    def _chibi_motion_overlay_available(self) -> bool:
        return getattr(self, "_asset_server", None) is not None and not getattr(self, "check", False)

    def _is_chibi_motion_overlay_active(self) -> bool:
        return bool(getattr(self, "_chibi_motion_active", False))

    def _chibi_visual_pos(self) -> QPoint:
        overlay = getattr(self, "_chibi_motion_overlay", None)
        if Live2DWindow._is_chibi_motion_overlay_active(self) and overlay is not None:
            return QPoint(overlay.pos())
        return QPoint(self.pos())

    def _visual_geometry(self) -> QRect:
        overlay = getattr(self, "_chibi_motion_overlay", None)
        if self._is_chibi_motion_overlay_active() and overlay is not None and overlay.isVisible():
            return overlay.frameGeometry()
        return self.frameGeometry()

    def _chibi_stream_pixel_size(self) -> tuple[int, int]:
        try:
            dpr = float(self.devicePixelRatioF() or 1.0)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            dpr = 1.0
        w = max(1, round(self.width() * dpr))
        h = max(1, round(self.height() * dpr))
        long_edge = max(w, h)
        if long_edge > 640:
            scale = 640 / long_edge
            w = max(1, round(w * scale))
            h = max(1, round(h * scale))
        return w, h

    def _begin_chibi_motion_surface(self, mode: str) -> bool:
        if (getattr(self, "form", "") != "chibi" or not getattr(self, "ready", False)
                or not self._chibi_motion_overlay_available()):
            return False
        timer = getattr(self, "_chibi_motion_settle_timer", None)
        if timer is not None:
            timer.stop()
        overlay = getattr(self, "_chibi_motion_overlay", None)
        if self._is_chibi_motion_overlay_active() and overlay is not None:
            self._chibi_motion_mode = mode
            overlay.set_interaction_mode(mode)
            return True
        if overlay is None:
            overlay = _ChibiMotionOverlay(self)
            self._chibi_motion_overlay = overlay
        overlay.set_always_on_top(bool(getattr(self, "always_on_top", True)))
        overlay.setGeometry(self.geometry())
        overlay.set_interaction_mode(mode)
        try:
            frame = self.view.grab().toImage()
            if frame is not None and not frame.isNull():
                overlay.set_frame(frame)
        except (AttributeError, RuntimeError, TypeError):
            pass
        overlay.show()
        overlay.repaint()
        self._chibi_stream_seq = max(0, int(getattr(self, "_chibi_stream_seq", 0))) + 1
        self._chibi_stream_id = self._chibi_stream_seq
        pw, ph = self._chibi_stream_pixel_size()
        self.command("setChibiFrameStream", self._chibi_stream_id, pw, ph)
        self._chibi_motion_active = True
        self._chibi_motion_mode = mode
        for name in ("_hit_test_timer", "_hit_mask_motion_timer", "_health_check_timer"):
            motion_timer = getattr(self, name, None)
            if motion_timer is not None:
                motion_timer.stop()
        if mode == "travel":
            self._set_pet_click_through(True)
        self.setWindowOpacity(0.0)
        return True

    def _apply_chibi_stream_frame(self, stream_id: int, width: int, height: int, data: bytes):
        overlay = getattr(self, "_chibi_motion_overlay", None)
        if (not self._is_chibi_motion_overlay_active() or stream_id != getattr(self, "_chibi_stream_id", 0)
                or overlay is None or width <= 0 or height <= 0 or len(data) != width * height * 4):
            return
        image = QImage(data, width, height, width * 4, QImage.Format.Format_RGBA8888).copy()
        overlay.set_frame(image)

    def _pause_travel_for_overlay_interaction(self):
        life = getattr(self, "life", None)
        stop = getattr(life, "stop", None)
        if callable(stop):
            stop(end_motion_surface=False)

    def _end_chibi_motion_surface(self, final_pos: QPoint | None = None, *, immediate: bool = False) -> None:
        timer = getattr(self, "_chibi_motion_settle_timer", None)
        if not self._is_chibi_motion_overlay_active() and (timer is None or not timer.isActive()):
            return
        overlay = getattr(self, "_chibi_motion_overlay", None)
        target = QPoint(final_pos) if final_pos is not None else (
            QPoint(overlay.pos()) if overlay is not None else QPoint(self.pos())
        )
        self._chibi_stream_id = 0
        self.command("setChibiFrameStream", 0, 0, 0)
        self._chibi_motion_active = False
        self._chibi_motion_mode = ""
        self._chibi_motion_final_pos = target
        self.setWindowOpacity(0.0)
        if self.pos() != target:
            self.move(target)
        if immediate:
            self._finish_chibi_motion_handoff()
        elif timer is not None:
            timer.start(60)

    def _finish_chibi_motion_handoff(self):
        if self._is_chibi_motion_overlay_active():
            return
        timer = getattr(self, "_chibi_motion_settle_timer", None)
        if timer is not None:
            timer.stop()
        self.setWindowOpacity(1.0)
        overlay = getattr(self, "_chibi_motion_overlay", None)
        if overlay is not None:
            overlay.hide()
            if hasattr(overlay, "_frame"):
                overlay._frame = None
        sync_timer = getattr(self, "_sync_hit_test_timer", None)
        if callable(sync_timer):
            sync_timer()
        sync_click = getattr(self, "_sync_hit_click_through", None)
        if callable(sync_click):
            sync_click()
        sync_motion = getattr(self, "_sync_hit_mask_motion_timer", None)
        if callable(sync_motion):
            sync_motion(getattr(self, "current_mood", "idle"))
        refresh = getattr(self, "_schedule_hit_mask_refresh", None)
        if callable(refresh):
            refresh(150, force=True)
        self._schedule_bubble_reposition(immediate=True)
        if getattr(self, "isVisible", lambda: False)() and not getattr(self, "check", False):
            timer = getattr(self, "_position_save_timer", None)
            if timer is not None:
                timer.start()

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
        is_dragging = getattr(self, "_is_drag_in_progress", None)
        dragging = bool(getattr(self, "press_position", None) is not None or (is_dragging and is_dragging()))
        menu_open_fn = getattr(self, "_is_desktop_menu_open", None)
        menu_open = menu_open_fn() if menu_open_fn else Live2DWindow._is_desktop_menu_open(self)
        check_mode = bool(getattr(self, "check", False))
        # In FPS/3D games where the OS cursor is hidden for mouselook, make the
        # entire pet window click-through so right-click/ADS never triggers the pet menu.
        if not check_mode and not dragging and not menu_open and _is_system_cursor_hidden_win32():
            self._set_pet_click_through(True)
            return True
        pos = global_pos if global_pos is not None else self._cursor_global_pos()
        cursor_inside = self.frameGeometry().contains(pos)
        local = self.mapFromGlobal(pos) if cursor_inside else QPoint(-1, -1)
        want_ct = should_window_click_through(
            mask=getattr(self, "_hit_mask", None),
            cursor_inside=cursor_inside,
            local_x=float(local.x()),
            local_y=float(local.y()),
            width=float(self.width()),
            height=float(self.height()),
            mirrored=bool(getattr(self, "mirrored", False)),
            ready=bool(getattr(self, "ready", False)),
            dragging=dragging,
            menu_open=menu_open,
            check_mode=check_mode,
            enabled=True,
        )
        self._set_pet_click_through(want_ct)
        return want_ct

    def _poll_hit_region(self) -> None:
        if (getattr(self, "check", False) or not self.isVisible()
                or Live2DWindow._is_chibi_moving(self)
                or Live2DWindow._is_chibi_motion_overlay_active(self)):
            return
        pos = self._cursor_global_pos()
        self._sync_hit_click_through(pos)
        margin = Live2DWindow._HIT_TEST_NEAR_MARGIN
        near_rect = self.frameGeometry().adjusted(-margin, -margin, margin, margin)
        low_load = getattr(self, "_low_load", False)
        # The resting chibi leans sideways. Only resample its outline while
        # the pointer is close enough to interact with it.
        if (getattr(self, "form", "") == "chibi" and self.current_mood == "idle"
                and not Live2DWindow._defer_chibi_refresh(self, "idle")):
            near = near_rect.contains(pos)
            if near != self._hit_mask_motion_timer.isActive():
                if near:
                    refresh = getattr(self, "_hit_mask_refresh_timer", None)
                    if refresh is None or not refresh.isActive():
                        self._request_hit_mask(force=True)
                    self._hit_mask_motion_timer.start()
                else:
                    self._hit_mask_motion_timer.stop()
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
        if Live2DWindow._is_chibi_moving(self) or (
            getattr(self, "form", "") == "chibi" and getattr(self, "current_mood", "") == "lift"
        ):
            if force:
                self._hit_mask_force_refresh = True
            return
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
        if Live2DWindow._defer_chibi_refresh(self, mood):
            timer.stop()
            return
        if (
            (mood in Live2DWindow._FULL_MOTION_MOODS
             or (getattr(self, "form", "") == "chibi" and mood != "idle"))
            and getattr(self, "ready", False)
            and not getattr(self, "check", False)
            and self.isVisible()
        ):
            if not timer.isActive():
                timer.start()
        else:
            timer.stop()

    def _refresh_mood_hit_mask(self, mood: str, *, schedule_refresh: bool = True) -> None:
        schedule = getattr(self, "_schedule_hit_mask_refresh", None)
        if schedule_refresh and schedule is not None:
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

    def _renderer_url(self, url):
        target = QUrl(url)
        if getattr(self, "form", None) == "chibi":
            target.setFragment(f"chibi/{self.life.outfit}")
        return target

    def _on_render_process_terminated(self, *_args):
        self._recover_renderer("WebEngine 渲染进程退出", pending_mood=getattr(self, "current_mood", "idle"))

    def _recover_renderer(self, reason: str, *, pending_mood: str | None = None) -> bool:
        if Live2DWindow._is_chibi_motion_overlay_active(self):
            self._end_chibi_motion_surface(immediate=True)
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
            view.load(Live2DWindow._renderer_url(self, url))
        return True

    def _probe_renderer_health(self, mood: str) -> None:
        if (getattr(self, "check", False) or getattr(self, "_recovering", False)
                or Live2DWindow._is_chibi_moving(self)
                or Live2DWindow._is_chibi_motion_overlay_active(self)):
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
        if (seq != getattr(self, "_health_check_seq", 0) or getattr(self, "_recovering", False)
                or getattr(self, "check", False) or Live2DWindow._is_chibi_moving(self)
                or Live2DWindow._is_chibi_motion_overlay_active(self)):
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
            or Live2DWindow._is_chibi_moving(self)
            or Live2DWindow._is_chibi_motion_overlay_active(self)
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
        if (seq != getattr(self, "_health_check_seq", 0) or getattr(self, "_recovering", False)
                or getattr(self, "check", False) or Live2DWindow._is_chibi_moving(self)
                or Live2DWindow._is_chibi_motion_overlay_active(self)):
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
        args = self.pending_tap
        self.pending_tap = None
        self.tap(*args)

    def tap(self, x: float, y: float, held: bool = False):
        if not self.ready:
            return
        arguments = ", ".join(json.dumps(value, ensure_ascii=True) for value in (x, y, held))
        self.view.page().runJavaScript(
            f"window.fireAgentLive2D.tap({arguments})",
            self._accept_tap,
        )

    def _schedule_mood_reset(self, mood: str):
        if mood in PERSISTENT_MOODS or mood == getattr(getattr(self, "life", None), "task", ""):
            self._mood_reset_timer.stop()
        elif getattr(self, "form", "") == "chibi":
            self._mood_reset_timer.start(CHIBI_MOOD_RESET_MS)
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
            if getattr(self, "life", None) is not None:
                self.life.stop()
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
        life = getattr(self, "life", None)
        stopped_motion = False
        if life:
            life.postpone()
        if life and life.mode and mood not in STRIDES and mood not in DOCKS | {"sit"}:
            stopped_motion = life.mode in TRAVEL or life.mode in DOCKS
            life.stop()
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
        defer_refresh = Live2DWindow._defer_chibi_refresh(self, mood)
        if not defer_refresh and view is not None and callable(getattr(view, "update", None)):
            view.update()
        menu = getattr(self, "desktop_menu", None)
        if menu is not None:
            try:
                menu.sync_mood(mood)
            except RuntimeError:
                pass
        # ChibiLife.stop() and drag release schedule their own settling pass.
        Live2DWindow._refresh_mood_hit_mask(self, mood, schedule_refresh=not (defer_refresh or stopped_motion))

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

    def on_chibi_task(self, mood: str, active: bool):
        if self.form != "chibi":
            return
        self.life.task = mood if active else ""
        if self.current_mood == "lift":
            return
        self.set_mood(mood)
        self.command("holdTask", self.life.task)

    def on_voice_state_changed(self, raw: str):
        try:
            state = json.loads(raw) if isinstance(raw, str) else {}
        except ValueError:
            return
        if not isinstance(state, dict):
            return
        if getattr(self, "form", "") == "chibi":
            self.life.speaking = bool(state.get("speaking"))
            self.command("setVoice", self.life.speaking)
            if voice_pose(state, self.current_mood):
                self.set_mood("talk")
                self.command("holdTask", "talk")
                self._mood_reset_timer.stop()
            elif self.current_mood == "talk" and not state.get("speaking"):
                self.set_mood(self.life.task or "idle")
                self.command("holdTask", self.life.task)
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
            forms = self.state.get("availableForms", ["live2d"])
            form = getattr(self, "form", "live2d")
            if form not in forms:
                self.form = form = forms[0]
                if hasattr(self, "_form_widths") and hasattr(self, "set_width"):
                    self.set_width(self._form_widths[form])
            if not state.get("loadingLive2D") and self.skin not in state.get("availableSkins", ["classic"]):
                self.skin = "classic"
            self.command("setForm", form)
            if form == "chibi":
                self.life.configure()
            elif self.skin != "classic":
                self.command("setSkin", self.skin)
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
            self.deadline.stop()
            if state.get("loadingLive2D") or state.get("loadingChibi"):
                # The Q form is already usable. Refresh the switch once Cubism is ready.
                self.poll.setInterval(750)
            else:
                self.poll.stop()
                if self.desktop_menu is not None:
                    self.desktop_menu.sync_skin()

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
        if getattr(self, "ready", False):
            self._schedule_hit_mask_refresh(150, force=True)
        super().resizeEvent(event)

    def moveEvent(self, event):
        update_mirror = getattr(self, "_update_auto_mirror", None)
        if update_mirror is not None:
            update_mirror()
        self._schedule_bubble_reposition(immediate=False)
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
        context = get_foreground_context()
        reduced = needs_low_load(context)
        if getattr(self, "form", "") == "chibi":
            playing = context.process_name.casefold() in self._game_detector.games
            if (playing and not getattr(self, "_playing_game", False)
                    and self.current_mood == "idle" and not self.life.quiet):
                self.set_mood("game")
            self._playing_game = playing
        switched = reduced != self._low_load
        if switched:
            self._set_game_load(reduced)
        if reduced or switched:
            sync_hit = getattr(self, "_sync_hit_click_through", None)
            if callable(sync_hit):
                sync_hit()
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
        visual_geo = self._visual_geometry()
        if not any(s.geometry().contains(visual_geo.center()) for s in QApplication.screens()):
            area = QApplication.primaryScreen().availableGeometry()
            target = QPoint(max(area.left(), area.right() - self.width() - 35),
                            max(area.top(), area.bottom() - self.height() - 35))
            if self._is_chibi_motion_overlay_active() and self._chibi_motion_overlay is not None:
                self._chibi_motion_overlay.move(target)
            else:
                self.move(target)
        if self.always_on_top and not self.game_compatibility:
            widgets = (
                self._chibi_motion_overlay if self._is_chibi_motion_overlay_active() else self,
                self.speech_bubble,
                self.live_watch_bar,
            )
            for widget in widgets:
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

    def _is_chibi_moving(self) -> bool:
        return (getattr(self, "form", "") == "chibi"
                and getattr(getattr(self, "life", None), "mode", "") in TRAVEL)

    def _defer_chibi_refresh(self, mood: str) -> bool:
        return getattr(self, "form", "") == "chibi" and (
            mood in STRIDES or mood == "lift" or Live2DWindow._is_chibi_moving(self)
            or Live2DWindow._is_drag_in_progress(self)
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
            or Live2DWindow._is_chibi_moving(self)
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

    def _move_chibi_window(self, target: QPoint) -> None:
        target = QPoint(target)
        overlay = getattr(self, "_chibi_motion_overlay", None)
        if Live2DWindow._is_chibi_motion_overlay_active(self) and overlay is not None:
            overlay.move(target)
        else:
            self.move(target)

    def _move_drag_window(self, target: QPoint) -> None:
        if getattr(self, "form", "") == "chibi":
            self._move_chibi_window(target)
        else:
            self.move(target)

    def _schedule_drag_move(self, target: QPoint):
        now = time.monotonic()
        elapsed_ms = (now - getattr(self, "_last_drag_move_at", 0.0)) * 1000.0
        timer = getattr(self, "_drag_move_timer", None)
        move = getattr(self, "_move_drag_window", None)
        if move is None:
            move = self.move
        interval = (self._CHIBI_DRAG_MOVE_COALESCE_MS if getattr(self, "form", "") == "chibi"
                    else self._DRAG_MOVE_COALESCE_MS)
        if timer is None or (not timer.isActive() and elapsed_ms >= interval):
            self._pending_drag_pos = None
            self._last_drag_move_at = now
            move(target)
            return
        self._pending_drag_pos = target
        if not timer.isActive():
            remaining = max(1, int(round(interval - elapsed_ms)))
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
        move = getattr(self, "_move_drag_window", None)
        if move is None:
            move = self.move
        move(target)

    def _schedule_bubble_reposition(self, *, immediate: bool = False):
        bubble = getattr(self, "speech_bubble", None)
        bar = getattr(self, "live_watch_bar", None)
        timer = getattr(self, "_bubble_reposition_timer", None)
        if (bubble is None or not bubble.isVisible()) and (bar is None or not bar.isVisible()):
            if timer is not None:
                timer.stop()
            return
        now = time.monotonic()
        elapsed_ms = (now - getattr(self, "_last_bubble_reposition_at", 0.0)) * 1000.0
        if immediate or timer is None or (not timer.isActive() and elapsed_ms >= self._BUBBLE_REPOSITION_MS):
            if timer is not None:
                timer.stop()
            self._flush_bubble_reposition(now)
            return
        if not timer.isActive():
            remaining = max(1, int(round(self._BUBBLE_REPOSITION_MS - elapsed_ms)))
            timer.start(remaining)

    def _flush_bubble_reposition(self, now: float | None = None):
        self._last_bubble_reposition_at = time.monotonic() if now is None else now
        bubble = getattr(self, "speech_bubble", None)
        if bubble is not None and bubble.isVisible():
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
        if not getattr(self, "check", False) and _is_system_cursor_hidden_win32():
            event.ignore()
            set_ct = getattr(self, "_set_pet_click_through", None)
            if callable(set_ct):
                set_ct(True)
            return True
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
        settle_timer = getattr(self, "_chibi_motion_settle_timer", None)
        if settle_timer is not None and settle_timer.isActive():
            self._finish_chibi_motion_handoff()
        if Live2DWindow._ignore_transparent_event(self, event):
            return
        if button == Qt.MouseButton.LeftButton:
            if getattr(getattr(self, "life", None), "mode", "") not in DOCKS | {""}:
                self.set_mood("idle")
            self._cancel_pending_focus()
            if not getattr(self, "_system_move_active", False):
                self._end_drag_optimization()
            set_click_through = getattr(self, "_set_pet_click_through", None)
            if set_click_through is not None:
                set_click_through(False)
            self.tap_timer.stop()
            self.pending_tap = None
            self.dragged = False
            self._press_time = time.monotonic()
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
                if getattr(self, "form", "") == "chibi":
                    self.set_mood("lift")
                    begin_surface = getattr(self, "_begin_chibi_motion_surface", None)
                    started_overlay = bool(begin_surface("drag")) if callable(begin_surface) else False
                    if not started_overlay:
                        begin_opt = getattr(self, "_begin_drag_optimization", None)
                        if begin_opt is not None:
                            begin_opt()
                else:
                    if self._start_system_move():
                        return
                    begin_opt = getattr(self, "_begin_drag_optimization", None)
                    if begin_opt is not None:
                        begin_opt()
            if self.dragged:
                target = self.window_position + delta
                if getattr(self, "form", "") == "chibi":
                    screen = QApplication.screenAt(current) or self.screen()
                    area = screen.availableGeometry()
                    half = self.width() // 2
                    margin = min(self.height() // 3, area.width() // 2)
                    target.setX(max(area.left()+margin-half, min(area.right()-margin-half, target.x())))
                    target.setY(max(area.top(), min(area.bottom()+1-self.height(), target.y())))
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
            chibi_drag = self.dragged and getattr(self, "form", "") == "chibi"
            final_pos = None
            if self.dragged:
                flush_move = getattr(self, "_flush_pending_drag_move", None)
                if flush_move is not None:
                    flush_move()
                if chibi_drag:
                    final_pos = self._chibi_visual_pos()
                if getattr(self, "current_mood", "") == "lift":
                    self.set_mood(self.life.task or "idle")
                    self.command("holdTask", self.life.task)
            if self.press_position is not None and not self.dragged:
                held = time.monotonic() - getattr(self, "_press_time", time.monotonic()) >= 0.48
                self.pending_tap = (event.position().x(), event.position().y(), held)
                interval = max(220, min(280, QApplication.doubleClickInterval()))
                self.tap_timer.start(0 if held and getattr(self, "form", "") == "chibi" else interval)
            self.press_position = None
            self.window_position = None
            self.dragged = False
            if chibi_drag:
                if self._is_chibi_motion_overlay_active():
                    self._end_chibi_motion_surface(final_pos)
                else:
                    self._sync_hit_mask_motion_timer(self.current_mood)
                    self._schedule_hit_mask_refresh(150, force=True)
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
        settle_timer = getattr(self, "_chibi_motion_settle_timer", None)
        if self._is_chibi_motion_overlay_active() or (settle_timer is not None and settle_timer.isActive()):
            self._end_chibi_motion_surface(immediate=True)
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
        if getattr(self, "current_mood", "") == "lift":
            self.set_mood("idle")
        self._clear_drag_state()
        self._end_drag_optimization()
        Live2DWindow._stop_hit_testing(self)
        super().hideEvent(event)

    def wheelEvent(self, event):
        if Live2DWindow._ignore_transparent_event(self, event):
            return
        self.scale(1.08 if event.angleDelta().y() > 0 else 1 / 1.08)

    def scale(self, factor: float):
        self.set_width(round(self.width() * factor))

    @property
    def avatar_min_width(self):
        return 120 if self.form == "chibi" else 240

    @property
    def _width_key(self):
        return "chibi/width" if self.form == "chibi" else "width"

    def set_width(self, width: int):
        width = max(self.avatar_min_width, min(900, width))
        self._form_widths[self.form] = width
        # Keep the feet in place when changing size near a screen edge.
        anchor = self.geometry().bottomLeft() + QPoint(self.width() // 2, 0)
        self.resize(width, round(width * 0.7))
        area = (QApplication.screenAt(anchor) or self.screen()).availableGeometry()
        self.move(max(area.left(), min(anchor.x() - width // 2, area.right() + 1 - width)),
                  max(area.top(), min(anchor.y() + 1 - self.height(), area.bottom() + 1 - self.height())))
        self._reposition_live_watch_bar()
        if self.desktop_menu is not None:
            self.desktop_menu.size_label.setText(f"{width}px")
        prefs = getattr(self.conversation_window, "preferences", None)
        if prefs is not None:
            prefs.avatarSizeChanged.emit(width, self.avatar_min_width)
        if not self.check:
            self.settings.setValue(self._width_key, width)
            timer = getattr(self, "_width_save_timer", None)
            if timer is not None:
                timer.start()
            else:
                self.settings.sync()

    def _persist_width(self):
        if not self.check:
            self.settings.setValue(self._width_key, self.width())
            self.settings.sync()

    def _should_mirror_for_screen(self, *, use_hysteresis: bool = True) -> bool:
        if getattr(self, "check", False):
            return False
        mode = getattr(self, "mirror_mode", "auto")
        if mode == "mirrored":
            return True
        if mode == "normal" or getattr(self, "form", "") == "chibi":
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

    def _appearance_changed(self):
        self._sync_hit_mask_motion_timer(self.current_mood)
        self._schedule_hit_mask_refresh(250, force=True)
        if self.desktop_menu is not None:
            self.desktop_menu.sync_skin()

    def set_form(self, form: str):
        if not self.ready or form == self.form or form not in FORM_LABELS:
            return
        if form not in self.state.get("availableForms", ["live2d"]):
            return
        self._clear_drag_state()
        if self._is_chibi_motion_overlay_active() or self._chibi_motion_settle_timer.isActive():
            self._end_chibi_motion_surface(immediate=True)
        if self.form == "chibi":
            self.life.deactivate()
        self._form_widths[self.form] = self.width()
        self.form = form
        self.set_width(self._form_widths[form])
        self.command("setForm", form)
        self._update_auto_mirror()
        self.set_mood("idle")
        if form == "chibi":
            self.life.configure()
        else:
            self.command("setSkin", self.skin)
        self._appearance_changed()
        if not self.check:
            self.settings.setValue("form", form)
            self.settings.sync()

    def set_chibi_outfit(self, outfit: str):
        if not self.ready or self.form != "chibi" or outfit not in OUTFITS:
            return
        self.life.set_outfit(outfit)
        self._appearance_changed()

    def set_skin(self, skin: str):
        if not self.ready or self.form != "live2d" or skin not in SKIN_LABELS:
            return
        if skin not in self.state.get("availableSkins", ["classic"]):
            return
        self.command("setSkin", skin)
        self.skin = skin
        self._appearance_changed()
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
        overlay = getattr(self, "_chibi_motion_overlay", None)
        if overlay is not None:
            overlay.set_always_on_top(bool(enabled))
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

    def set_live_watch_bar_visible(self, visible: bool):
        self.live_watch_bar_visible = visible
        self.settings.setValue("live_watch_bar_visible", visible)
        self.settings.sync()
        if self.live_watch_bar is not None:
            self.live_watch_bar.update_state(self.live_watch_state())
        if self.desktop_menu is not None:
            self.desktop_menu.sync_live_watch(self.is_live_watch_active())
        if self.conversation_window is not None:
            self.conversation_window.preferences.notify_live_watch_changed()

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

    def show_task_reminder(self, messages: list[str]) -> bool:
        bubble = self.speech_bubble
        if bubble is not None and bubble.isVisible() and (bubble._editing or bubble._waiting):
            return False
        text = "到时间啦，记得" + messages[0]
        if len(messages) > 1:
            text += f"。还有 {len(messages) - 1} 项提醒，记得一起看看。"
        self.show_speech_bubble(
            text, topic="任务提醒", interactive=False, duration_ms=12000, live_watch=False,
            sync_with_voice=False, voice_source_id="companion:reminder",
        )
        return True

    def show_speech_bubble(self, message: str, *, mood: str = "", topic: str = "",
                           interactive: bool = True, duration_ms: int = 10000,
                           quick_replies: list[str] | None = None, user_echo: str = "",
                           live_watch: bool | None = None, speak: bool = True,
                           sync_with_voice: bool = True, voice_source_id: str = "companion"):
        seq = getattr(self, "_bubble_present_seq", 0) + 1
        self._bubble_present_seq = seq
        prev_timer = getattr(self, "_voice_sync_timer", None)
        if prev_timer is not None:
            if _is_qt_alive(prev_timer):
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
                if _is_qt_alive(prev_timer):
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
        fast = _fast_preferences_for(self)
        if fast is not None:
            return fast.get("theme", "dark")
        prefs = QSettings(str(self.data_root / "preferences.ini"), QSettings.Format.IniFormat)
        theme = prefs.value("theme", "dark")
        return theme if theme in {"dark", "light"} else "dark"

    def current_firefly_theme(self) -> str:
        fast = _fast_preferences_for(self)
        if fast is not None:
            value = fast.get("firefly_theme", DEFAULT_FIREFLY_THEME)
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
        fast = _fast_preferences_for(self)
        if fast is not None:
            prefs = fast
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
        life = getattr(self, "life", None)
        if mood in PERSISTENT_MOODS or (life and (mood == life.task or mood == "talk" and life.speaking)):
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
        if not getattr(self, "check", False) and _is_system_cursor_hidden_win32():
            set_ct = getattr(self, "_set_pet_click_through", None)
            if callable(set_ct):
                set_ct(True)
            return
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
                self.speech_bubble.deleteLater()
                self.speech_bubble = None
            if self.live_watch_bar is not None:
                self.live_watch_bar.close()
                self.live_watch_bar.deleteLater()
                self.live_watch_bar = None
            overlay = getattr(self, "_chibi_motion_overlay", None)
            if overlay is not None:
                overlay.hide()
                if hasattr(overlay, "_frame"):
                    overlay._frame = None
                overlay.deleteLater()
                self._chibi_motion_overlay = None
            self.poll.stop()
            self.deadline.stop()
            for timer_name in (
                "_health_check_timer", "_mood_reset_timer", "_overlay_retry",
                "_chibi_motion_settle_timer", "_width_save_timer",
            ):
                t = getattr(self, timer_name, None)
                if t is not None:
                    t.stop()
            self._system_move_active = False
            self._clear_drag_state()
            self._end_drag_optimization()
            self._bubble_reposition_timer.stop()
            self._position_save_timer.stop()
            if getattr(self, "_global_focus_timer", None) is not None:
                self._global_focus_timer.stop()
            self._persist_position()
            self.settings.setValue(self._width_key, self.width())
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


def _wait_for_restart_parent(data_root: Path, timeout_s: float = 15.0) -> bool:
    """Wait until the previous FireFlyCCW process has exited during an in-app restart."""
    marker = data_root / "restart-wait.pid"
    try:
        raw = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    if not raw:
        return False
    try:
        pid = int(raw)
    except ValueError:
        return False
    current_pid = int(QCoreApplication.applicationPid()) if hasattr(QCoreApplication, "applicationPid") else 0
    if pid <= 0 or (current_pid and pid == current_pid):
        return True
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            if handle:
                try:
                    kernel32.WaitForSingleObject(handle, int(max(0.5, timeout_s) * 1000))
                finally:
                    kernel32.CloseHandle(handle)
        except OSError:
            time.sleep(0.5)
    else:
        kill = getattr(os, "kill", None)
        deadline = time.monotonic() + max(0.5, timeout_s)
        while callable(kill) and time.monotonic() < deadline:
            try:
                kill(pid, 0)
            except OSError:
                break
            time.sleep(0.1)
    return True


def _spawn_restart_process(restart_command: list[str], *, cwd: Path, env: dict[str, str], data_root: Path) -> None:
    """Spawn the replacement FireFlyCCW process detached with dedicated restart logging."""
    getpid = getattr(os, "getpid", None)
    pid = getpid() if callable(getpid) else int(QCoreApplication.applicationPid())
    if pid:
        try:
            (data_root / "restart-wait.pid").write_text(str(pid), encoding="utf-8")
        except OSError:
            pass
    try:
        log_dir = data_root / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "restart.log"
        # Cap restart.log so Chromium/ANGLE GPU spam can never fill the disk.
        mode = "w" if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024 else "a"
        with log_path.open(mode, encoding="utf-8") as log_handle:
            log_handle.write(f"\n=== FireFlyCCW Restart ({time.strftime('%Y-%m-%d %H:%M:%S')}) from PID {pid} ===\n")
            log_handle.flush()
    except OSError:
        pass
    # Do not bind the child's stdout/stderr to restart.log: QtWebEngine's GPU process
    # inherits the file descriptor and can spam tens of GBs on D3D11 device-lost loops.
    # Python crashes are already captured by desktop-error.log / launcher.log.
    stdout_target = subprocess.DEVNULL
    try:
        if sys.platform == "win32":
            base_flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
            for flags in ([base_flags | breakaway, base_flags] if breakaway else [base_flags]):
                try:
                    subprocess.Popen(
                        restart_command,
                        cwd=str(cwd),
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=stdout_target,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        creationflags=flags,
                    )
                    return
                except OSError:
                    if flags == base_flags:
                        raise
        else:
            subprocess.Popen(
                restart_command,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=stdout_target,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
    finally:
        pass


def _install_desktop_crash_logging(data_root: Path):
    """Capture native faulthandler crashes and uncaught Python/thread tracebacks under pythonw."""
    log_handle = None
    prev_sys_hook = sys.excepthook
    prev_thread_hook = getattr(threading, "excepthook", None)
    write_lock = threading.Lock()
    try:
        log_dir = data_root / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "desktop-error.log"
        mode = "w" if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024 else "a"
        log_handle = log_path.open(mode, encoding="utf-8", errors="replace")
        faulthandler.enable(file=log_handle, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        if log_handle is not None:
            try:
                log_handle.close()
            except OSError:
                pass
            log_handle = None
        return lambda: None

    _secret_patterns = (
        re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"),
        re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"),
        re.compile(r"(?i)((?:api[_-]?key|token|authorization)\s*[=:]\s*['\"]?)([^'\"\s,;]+)"),
    )

    def _append_trace(kind: str, exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            return
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        body = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        for pattern in _secret_patterns:
            body = pattern.sub(r"\1[REDACTED]" if pattern.groups >= 1 else "[REDACTED]", body)
        with write_lock:
            if log_handle is None or log_handle.closed:
                return
            try:
                log_handle.write(f"\n=== FireFlyCCW Uncaught {kind} ({stamp}) ===\n{body}")
                log_handle.flush()
            except OSError:
                pass

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        _append_trace("Exception", exc_type, exc_value, exc_tb)
        if prev_sys_hook is not None:
            try:
                prev_sys_hook(exc_type, exc_value, exc_tb)
            except Exception:
                pass

    def _thread_hook(args) -> None:
        thread_name = getattr(getattr(args, "thread", None), "name", "thread")
        _append_trace(f"Thread[{thread_name}]", args.exc_type, args.exc_value, args.exc_traceback)
        if prev_thread_hook is not None:
            try:
                prev_thread_hook(args)
            except Exception:
                pass

    sys.excepthook = _sys_hook
    if prev_thread_hook is not None:
        threading.excepthook = _thread_hook

    def _cleanup() -> None:
        nonlocal log_handle
        if sys.excepthook is _sys_hook:
            sys.excepthook = prev_sys_hook
        if prev_thread_hook is not None and getattr(threading, "excepthook", None) is _thread_hook:
            threading.excepthook = prev_thread_hook
        try:
            faulthandler.disable()
        except Exception:
            pass
        with write_lock:
            handle, log_handle = log_handle, None
            if handle is not None and not handle.closed:
                try:
                    handle.close()
                except OSError:
                    pass

    return _cleanup


def run_desktop(*, check: bool = False, screenshot: Path | None = None) -> int:
    data_root = DATA_ROOT
    data_root.mkdir(parents=True, exist_ok=True)
    waited_for_restart = _wait_for_restart_parent(data_root) if not check else False
    lock = QLockFile(str(data_root / ("live2d-check.lock" if check else "desktop.lock")))
    if not lock.tryLock(3000 if waited_for_restart else 0):
        if not check and _activate_desktop(lock):
            return 0
        raise ValueError("FireFlyCCW Live2D 已在运行。")
    cleanup_crash_logging = _install_desktop_crash_logging(data_root) if not check else (lambda: None)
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
            cleanup_crash_logging()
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
                window = Live2DWindow(
                    server.url, check=check, screenshot=screenshot, data_root=data_root,
                    asset_server=server,
                )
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
                conv.bridge.mood.connect(
                    lambda mood: window.set_mood(mood) if window.form != "chibi" else None
                )
                conv.bridge.chibiMood.connect(
                    lambda mood: window.on_chibi_task(mood, bool(conv.bridge._chibi_task))
                )
                conv.bridge.chibiMemory.connect(
                    lambda mood: window.set_mood(mood) if window.form == "chibi"
                    and window.current_mood == "idle" and not window.life.task else None
                )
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
                if getattr(window, "_chibi_motion_overlay", None) is not None:
                    window._chibi_motion_overlay.close()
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
            clear_handler = getattr(server, "set_chibi_frame_handler", None)
            if callable(clear_handler):
                try:
                    clear_handler(None)
                except (AttributeError, RuntimeError, TypeError):
                    pass
            if server_started:
                server.close()
            else:
                server.httpd.server_close()
        lock.unlock()
        cleanup_crash_logging()
    # Release the database, asset server and single-instance lock before relaunching.
    if restart_requested and not check:
        environment = _restore_render_env(os.environ.copy(), original_render_env)
        if "FIREFLY_DATA_DIR" in os.environ:
            environment["FIREFLY_DATA_DIR"] = str(Path(os.environ["FIREFLY_DATA_DIR"]).expanduser().resolve())
        restart_command = _restart_command()
        bundle_root = _packaged_bundle_root()
        target_cwd = (
            bundle_root
            if (restart_command[0].lower() == "cmd.exe" or restart_command[0].lower().endswith("fireflyccw.exe"))
            and bundle_root
            else PROJECT_ROOT
        )
        _spawn_restart_process(restart_command, cwd=target_cwd, env=environment, data_root=data_root)
    return result
