"""Core engine for real-time, single-window desktop watching."""

from __future__ import annotations

import ctypes
from collections import deque
from dataclasses import dataclass
from datetime import datetime
import os
import sys
import time

from PySide6.QtCore import QBuffer, QIODevice, QRect, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen, QScreen

from fireflyccw.game_guard import process_name_for_pid


LIVE_WATCH_PACES = ("quiet", "normal", "lively")
DEFAULT_LIVE_WATCH_PACE = "normal"
LIVE_WATCH_SCOPES = ("screen", "window")
DEFAULT_LIVE_WATCH_SCOPE = "screen"
DEFAULT_LIVE_WATCH_MAX_FRAMES = 4
MIN_LIVE_WATCH_MAX_FRAMES = 2
MAX_LIVE_WATCH_MAX_FRAMES = 6
DEFAULT_LIVE_WATCH_BUFFER_SECONDS = 45
MIN_LIVE_WATCH_BUFFER_SECONDS = 15
MAX_LIVE_WATCH_BUFFER_SECONDS = 120
LIVE_WATCH_FRAME_WIDTH = 1280
LIVE_WATCH_LATEST_WIDTH = 1600
LIVE_WATCH_FRAME_QUALITY = 78
LIVE_WATCH_BUFFER_MAX_FRAMES = 20
LIVE_WATCH_BUFFER_MAX_BYTES = 4 * 1024 * 1024
LIVE_WATCH_STORYLINE_MAX_ENTRIES = 12
LIVE_WATCH_STORYLINE_MAX_AGE_SECONDS = 1200.0


@dataclass(frozen=True)
class LiveWatchPaceConfig:
    pace: str
    label: str
    sample_interval_ms: int
    min_speak_cooldown: float
    heartbeat_seconds: float
    scene_change_threshold: float
    tile_change_threshold: float
    burst_threshold: float
    settle_seconds: float
    default_max_frames: int


LIVE_WATCH_PACE_CONFIGS = {
    "quiet": LiveWatchPaceConfig(
        "quiet", "安静", 2000, 28.0, 60.0, 0.14, 0.24, 0.10, 4.0, 4
    ),
    "normal": LiveWatchPaceConfig(
        "normal", "正常", 1500, 16.0, 36.0, 0.10, 0.18, 0.07, 3.5, 4
    ),
    "lively": LiveWatchPaceConfig(
        "lively", "活泼", 1000, 9.0, 22.0, 0.07, 0.14, 0.05, 2.5, 5
    ),
}


def get_pace_config(pace: str) -> LiveWatchPaceConfig:
    return LIVE_WATCH_PACE_CONFIGS.get(str(pace or "").strip().lower(), LIVE_WATCH_PACE_CONFIGS["normal"])


@dataclass(frozen=True)
class WindowCandidate:
    hwnd: int
    title: str
    process_name: str
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    is_fullscreen: bool = False
    is_minimized: bool = False
    is_self: bool = False

    def to_dict(self) -> dict:
        title = self.title.strip()
        process = self.process_name.strip()
        display_label = f"{title[:42]} ({process})" if process else title
        return {
            "hwnd": self.hwnd,
            "title": title,
            "process_name": process,
            "display_label": display_label,
            "is_fullscreen": self.is_fullscreen,
            "is_minimized": self.is_minimized,
        }


class _Rect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", _Rect),
        ("rcWork", _Rect),
        ("dwFlags", ctypes.c_ulong),
    ]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BitmapInfo(ctypes.Structure):
    _fields_ = [("bmiHeader", _BitmapInfoHeader), ("bmiColors", ctypes.c_uint32 * 1)]


def _monitor_rect_for_window(user32: object, hwnd: int) -> tuple[int, int, int, int] | None:
    try:
        monitor = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        if not monitor:
            return None
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            r = info.rcMonitor
            if r.right > r.left and r.bottom > r.top:
                return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        return None
    return None


_WIN32_CONFIGURED = False


def _configure_win32_types(
    user32: object,
    gdi32: object | None = None,
    dwmapi: object | None = None,
) -> None:
    global _WIN32_CONFIGURED
    if _WIN32_CONFIGURED or sys.platform != "win32":
        return
    try:
        from ctypes import wintypes

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL
        if dwmapi is None:
            dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        if gdi32 is None:
            gdi32 = ctypes.windll.gdi32
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        _WIN32_CONFIGURED = True
    except Exception:
        pass


def _win32() -> tuple[object, object] | None:
    if sys.platform != "win32":
        return None
    try:
        user32, dwmapi = ctypes.windll.user32, ctypes.windll.dwmapi
        _configure_win32_types(user32, dwmapi=dwmapi)
        return user32, dwmapi
    except (AttributeError, OSError):
        return None


def screen_for_window(hwnd: int, fallback=None):
    """Return the QScreen containing *hwnd* on multi-monitor Windows setups."""
    if sys.platform != "win32" or int(hwnd or 0) <= 0:
        return fallback
    if fallback is not None and not isinstance(fallback, QScreen):
        return fallback
    screens = QGuiApplication.screens()
    if len(screens) <= 1:
        return fallback or (screens[0] if screens else None)
    api = _win32()
    if api is None:
        return fallback
    user32, _dwmapi = api
    mon = _monitor_rect_for_window(user32, int(hwnd))
    if mon is None:
        return fallback
    mon_rect = QRect(mon[0], mon[1], mon[2] - mon[0], mon[3] - mon[1])
    best_screen = None
    best_overlap = 0
    for candidate in screens:
        geo = candidate.geometry()
        dpr = max(0.25, float(candidate.devicePixelRatio() or 1.0))
        phys = QRect(
            geo.x(),
            geo.y(),
            max(1, round(geo.width() * dpr)),
            max(1, round(geo.height() * dpr)),
        )
        inter = mon_rect.intersected(phys)
        if not inter.isEmpty():
            overlap = inter.width() * inter.height()
            if overlap > best_overlap:
                best_overlap = overlap
                best_screen = candidate
    return best_screen or fallback


def _window_title(user32: object, hwnd: int) -> str:
    try:
        length = int(user32.GetWindowTextLengthW(hwnd))
        buf = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(hwnd, buf, len(buf))
        return buf.value.strip()
    except Exception:
        return ""


def _window_class(user32: object, hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, len(buf))
        return buf.value.strip()
    except Exception:
        return ""


def _window_rect(user32: object, dwmapi: object, hwnd: int) -> tuple[int, int, int, int]:
    rect = _Rect()
    try:
        if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    try:
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        pass
    return (0, 0, 0, 0)


def _is_fullscreen(user32: object, hwnd: int, rect: tuple[int, int, int, int]) -> bool:
    try:
        monitor = user32.MonitorFromWindow(hwnd, 2)
        if not monitor:
            return False
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return False
        mon = info.rcMonitor
        width = rect[2] - rect[0]
        height = rect[3] - rect[1]
        mon_width = mon.right - mon.left
        mon_height = mon.bottom - mon.top
        return (
            mon_width > 0
            and mon_height > 0
            and rect[0] <= mon.left + 2
            and rect[1] <= mon.top + 2
            and width >= mon_width - 4
            and height >= mon_height - 4
        )
    except Exception:
        return False


def get_window_info(hwnd: int) -> WindowCandidate | None:
    if int(hwnd or 0) <= 0:
        return None
    api = _win32()
    if api is None:
        return None
    user32, dwmapi = api
    try:
        if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return None
        title = _window_title(user32, hwnd)
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process_name = process_name_for_pid(pid.value)
        rect = _window_rect(user32, dwmapi, hwnd)
        return WindowCandidate(
            hwnd=int(hwnd),
            title=title,
            process_name=process_name,
            rect=rect,
            is_fullscreen=_is_fullscreen(user32, hwnd, rect),
            is_minimized=bool(user32.IsIconic(hwnd)),
            is_self=pid.value == os.getpid(),
        )
    except Exception:
        return None


def _is_cloaked(dwmapi: object, hwnd: int) -> bool:
    try:
        cloaked = ctypes.c_uint(0)
        result = dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        return result == 0 and bool(cloaked.value)
    except Exception:
        return False


def _is_sensitive(title: str, process_name: str, ignore_keywords: str = "") -> bool:
    try:
        from fireflyccw.screen_companion import is_sensitive_window

        return bool(is_sensitive_window(title, process_name, ignore_keywords))
    except Exception:
        return False


def list_watchable_windows(ignore_keywords: str = "") -> list[WindowCandidate]:
    api = _win32()
    if api is None:
        return []
    user32, dwmapi = api
    found: dict[int, WindowCandidate] = {}
    try:
        callback_type = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

        def visit(raw_hwnd, _lparam):
            hwnd = int(raw_hwnd or 0)
            candidate = get_window_info(hwnd)
            if candidate is None or candidate.is_self or candidate.is_minimized:
                return True
            left, top, right, bottom = candidate.rect
            if not candidate.title or right - left < 120 or bottom - top < 80:
                return True
            process = candidate.process_name.casefold()
            class_name = _window_class(user32, hwnd)
            if process in {"searchhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe"}:
                return True
            if process == "explorer.exe" and (not candidate.title or class_name in {"Progman", "Shell_TrayWnd"}):
                return True
            if _is_cloaked(dwmapi, hwnd):
                return True
            exstyle = int(user32.GetWindowLongW(hwnd, -20) or 0)
            if exstyle & 0x00000080 and not exstyle & 0x00040000:  # WS_EX_TOOLWINDOW, WS_EX_APPWINDOW
                return True
            if _is_sensitive(candidate.title, candidate.process_name, ignore_keywords):
                return True
            found[hwnd] = candidate
            return True

        callback = callback_type(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(visit)
        user32.EnumWindows(callback, 0)
        foreground = int(user32.GetForegroundWindow() or 0)
    except Exception:
        return []
    return sorted(
        found.values(),
        key=lambda item: (
            0 if item.hwnd == foreground else 1,
            -max(0, item.rect[2] - item.rect[0]) * max(0, item.rect[3] - item.rect[1]),
            item.title.casefold(),
        ),
    )[:30]


def _image_is_black(image: QImage) -> bool:
    if image.isNull() or image.width() <= 0 or image.height() <= 0:
        return True
    w, h = image.width(), image.height()
    xs = sorted({max(0, min(w - 1, int(w * frac))) for frac in (0.1, 0.3, 0.5, 0.7, 0.9)})
    ys = sorted({max(0, min(h - 1, int(h * frac))) for frac in (0.1, 0.3, 0.5, 0.7, 0.9)})
    for y in ys:
        for x in xs:
            color = image.pixelColor(x, y)
            if max(color.red(), color.green(), color.blue()) > 3:
                return False
    return True


is_black_frame = _image_is_black


def _crop_screen_to_rect(
    screen: object,
    rect: tuple[int, int, int, int],
    *,
    monitor_rect: tuple[int, int, int, int] | None = None,
) -> QImage:
    try:
        pixmap = screen.grabWindow(0)
        image = pixmap.toImage()
        if image.isNull():
            return QImage()
        if monitor_rect is not None and monitor_rect[2] > monitor_rect[0] and monitor_rect[3] > monitor_rect[1]:
            mx = image.width() / max(1, monitor_rect[2] - monitor_rect[0])
            my = image.height() / max(1, monitor_rect[3] - monitor_rect[1])
            left = round((rect[0] - monitor_rect[0]) * mx)
            top = round((rect[1] - monitor_rect[1]) * my)
            right = round((rect[2] - monitor_rect[0]) * mx)
            bottom = round((rect[3] - monitor_rect[1]) * my)
        else:
            geometry = screen.geometry()
            scale_x = image.width() / max(1, geometry.width())
            scale_y = image.height() / max(1, geometry.height())
            origin_x = round(geometry.x() * scale_x)
            origin_y = round(geometry.y() * scale_y)
            left = round(rect[0] - origin_x)
            top = round(rect[1] - origin_y)
            right = round(rect[2] - origin_x)
            bottom = round(rect[3] - origin_y)
        left = max(0, min(image.width(), left))
        top = max(0, min(image.height(), top))
        right = max(left, min(image.width(), right))
        bottom = max(top, min(image.height(), bottom))
        if right <= left or bottom <= top:
            return QImage()
        return image.copy(QRect(left, top, right - left, bottom - top))
    except Exception:
        return QImage()


def capture_window_image(hwnd: int, screen=None) -> QImage:
    if int(hwnd or 0) <= 0:
        return QImage()
    api = _win32()
    if api is None:
        return QImage()
    user32, _dwmapi = api
    info = get_window_info(hwnd)
    if info is None or info.is_minimized:
        return QImage()
    left, top, right, bottom = info.rect
    width, height = right - left, bottom - top
    image = QImage()
    hwnd_dc = mem_dc = bitmap = old_bitmap = None
    try:
        if width > 0 and height > 0:
            hwnd_dc = user32.GetDC(hwnd)
            if hwnd_dc:
                mem_dc = ctypes.windll.gdi32.CreateCompatibleDC(hwnd_dc)
                bmi = _BitmapInfo()
                bmi.bmiHeader.biSize = ctypes.sizeof(_BitmapInfoHeader)
                bmi.bmiHeader.biWidth = width
                bmi.bmiHeader.biHeight = -height
                bmi.bmiHeader.biPlanes = 1
                bmi.bmiHeader.biBitCount = 32
                bmi.bmiHeader.biCompression = 0
                bits = ctypes.c_void_p()
                if mem_dc:
                    bitmap = ctypes.windll.gdi32.CreateDIBSection(
                        hwnd_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0
                    )
                    if bitmap and bits.value:
                        old_bitmap = ctypes.windll.gdi32.SelectObject(mem_dc, bitmap)
                        for flag in (2, 0):
                            if user32.PrintWindow(hwnd, mem_dc, flag):
                                raw = ctypes.string_at(bits.value, width * height * 4)
                                image = QImage(
                                    raw, width, height, width * 4, QImage.Format.Format_ARGB32
                                ).copy()
                                if not _image_is_black(image):
                                    break
                                image = QImage()
    except Exception:
        image = QImage()
    finally:
        try:
            if mem_dc and old_bitmap:
                ctypes.windll.gdi32.SelectObject(mem_dc, old_bitmap)
            if bitmap:
                ctypes.windll.gdi32.DeleteObject(bitmap)
            if mem_dc:
                ctypes.windll.gdi32.DeleteDC(mem_dc)
            if hwnd_dc:
                user32.ReleaseDC(hwnd, hwnd_dc)
        except Exception:
            pass
    if not image.isNull():
        return image
    try:
        if user32.GetForegroundWindow() != hwnd or screen is None:
            return QImage()
    except Exception:
        return QImage()
    monitor_rect = _monitor_rect_for_window(user32, hwnd)
    target_screen = screen_for_window(hwnd, screen)
    cropped = _crop_screen_to_rect(target_screen, info.rect, monitor_rect=monitor_rect)
    if _image_is_black(cropped):
        return QImage()
    return cropped


def compute_grid_fingerprint(image: QImage) -> bytes:
    if image.isNull():
        return b""
    tiny = image.scaled(
        16, 16, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation
    ).convertToFormat(QImage.Format.Format_Grayscale8)
    result = bytearray()
    for y in range(16):
        result.extend(bytes(tiny.constScanLine(y))[:16])
    return bytes(result)


@dataclass(frozen=True)
class FrameDiff:
    global_diff: float
    max_tile_diff: float
    changed_tiles: int
    score: float


def diff_fingerprints(previous: bytes, current: bytes, *, tile_threshold: float = 0.14) -> FrameDiff:
    if len(previous) != 256 or len(current) != 256:
        return FrameDiff(1.0, 1.0, 16, 1.0)
    diffs = [abs(a - b) / 255.0 for a, b in zip(previous, current)]
    global_diff = sum(diffs) / 256.0
    tile_diffs = [
        sum(diffs[y * 16 + x] for y in range(ty * 4, ty * 4 + 4) for x in range(tx * 4, tx * 4 + 4)) / 16.0
        for ty in range(4)
        for tx in range(4)
    ]
    max_tile = max(tile_diffs, default=0.0)
    changed = sum(tile >= tile_threshold for tile in tile_diffs)
    return FrameDiff(global_diff, max_tile, changed, min(1.0, max(global_diff, max_tile * 0.65)))


@dataclass
class BufferedFrame:
    captured_at: float
    wall_time: str
    jpeg_bytes: bytes
    fingerprint: bytes
    window_title: str = ""
    process_name: str = ""
    change_score: float = 0.0
    max_tile_diff: float = 0.0
    window_switched: bool = False
    is_locked_window: bool = False


class VisualRingBuffer:
    def __init__(
        self,
        *,
        max_frames: int = LIVE_WATCH_BUFFER_MAX_FRAMES,
        window_seconds: float = DEFAULT_LIVE_WATCH_BUFFER_SECONDS,
        max_bytes: int = LIVE_WATCH_BUFFER_MAX_BYTES,
    ):
        self.configure(max_frames=max_frames, window_seconds=window_seconds, max_bytes=max_bytes)
        self._frames: deque[BufferedFrame] = deque()
        self._total_bytes = 0

    def configure(self, *, max_frames: int | None = None, window_seconds: float | None = None, max_bytes: int | None = None):
        if max_frames is not None:
            self.max_frames = max(1, int(max_frames))
        if window_seconds is not None:
            self.window_seconds = max(0.0, float(window_seconds))
        if max_bytes is not None:
            self.max_bytes = max(1, int(max_bytes))
        if hasattr(self, "_frames"):
            self._enforce_limits()

    def _prune(self, cutoff: float) -> None:
        while self._frames and self._frames[0].captured_at < cutoff:
            self._total_bytes -= len(self._frames.popleft().jpeg_bytes)

    def _enforce_limits(self) -> None:
        while len(self._frames) > self.max_frames or (
            self._total_bytes > self.max_bytes and len(self._frames) > 1
        ):
            self._total_bytes -= len(self._frames.popleft().jpeg_bytes)

    def push(self, frame: BufferedFrame, *, min_diff: float = 0.025, force_interval: float = 8.0) -> bool:
        self._prune(frame.captured_at - self.window_seconds)
        last = self._frames[-1] if self._frames else None
        if (
            last is not None
            and not frame.window_switched
            and frame.change_score < min_diff
            and frame.captured_at - last.captured_at < force_interval
        ):
            return False
        self._frames.append(frame)
        self._total_bytes += len(frame.jpeg_bytes)
        self._enforce_limits()
        return True

    def clear(self) -> None:
        self._frames.clear()
        self._total_bytes = 0

    def latest(self) -> BufferedFrame | None:
        return self._frames[-1] if self._frames else None

    def frames(self) -> list[BufferedFrame]:
        return list(self._frames)

    def frame_count(self) -> int:
        return len(self._frames)

    def total_bytes(self) -> int:
        return self._total_bytes

    def span_seconds(self, now: float | None = None) -> float:
        if not self._frames:
            return 0.0
        reference = self._frames[-1].captured_at if now is None else now
        return max(0.0, reference - self._frames[0].captured_at)

    def select_keyframes(
        self,
        max_frames: int = DEFAULT_LIVE_WATCH_MAX_FRAMES,
        *,
        now: float | None = None,
        include_latest: bool = True,
    ) -> list[BufferedFrame]:
        if max_frames <= 0:
            return []
        reference = self._frames[-1].captured_at if now is None and self._frames else now
        if reference is not None:
            self._prune(reference - self.window_seconds)
        frames = list(self._frames)
        if len(frames) <= max_frames:
            return frames
        target = min(max_frames, len(frames))
        chosen = {0}
        if include_latest and target > 1:
            chosen.add(len(frames) - 1)
        needed = target - len(chosen)
        if needed > 0:
            candidates = [idx for idx in range(1, len(frames) - 1) if idx not in chosen]
            start = frames[0].captured_at
            end = frames[-1].captured_at
            span = max(1e-9, end - start)
            for bucket in range(needed):
                low = start + span * bucket / needed
                high = start + span * (bucket + 1) / needed
                bucket_items = [
                    idx for idx in candidates
                    if (low <= frames[idx].captured_at < high) or (
                        bucket == needed - 1 and frames[idx].captured_at <= high
                    )
                ]
                if not bucket_items:
                    continue
                selected = max(
                    bucket_items,
                    key=lambda idx: (
                        frames[idx].change_score + (0.25 if frames[idx].window_switched else 0.0),
                        frames[idx].captured_at,
                    ),
                )
                chosen.add(selected)
                candidates.remove(selected)
            for idx in sorted(candidates, key=lambda item: frames[item].change_score, reverse=True):
                if len(chosen) >= target:
                    break
                chosen.add(idx)
        return [frames[idx] for idx in sorted(chosen)][:target]

    def recent_motion_summary(
        self,
        now: float | None = None,
        *,
        since: float = 0.0,
        burst_threshold: float = 0.07,
        settle_seconds: float = 3.5,
    ) -> dict:
        reference = (self._frames[-1].captured_at if self._frames else time.monotonic()) if now is None else now
        self._prune(reference - self.window_seconds)
        after = [frame for frame in self._frames if frame.captured_at > since]
        recent = [frame for frame in after if reference - 12.0 <= frame.captured_at <= reference]
        peak_change = max((frame.change_score for frame in after), default=0.0)
        peak_tile = max((frame.max_tile_diff for frame in after), default=0.0)
        latest = after[-1] if after else None
        low_cutoff = burst_threshold * 0.5
        settled = bool(
            latest is not None
            and (
                reference - latest.captured_at >= settle_seconds
                or (len(after) >= 2 and after[-1].change_score < low_cutoff and after[-2].change_score < low_cutoff)
            )
        )
        changed = [frame for frame in after if frame.change_score > 0.0]
        return {
            "frames_since": len(after),
            "peak_change": peak_change,
            "peak_tile_diff": peak_tile,
            "recent_burst": (
                sum(frame.change_score >= low_cutoff for frame in recent) >= 2
                or peak_change >= burst_threshold
            ),
            "settled": settled,
            "window_switches": sum(frame.window_switched for frame in after),
            "seconds_since_last_change": (
                max(0.0, reference - changed[-1].captured_at) if changed else 0.0
            ),
        }


def format_relative_label(captured_at: float, reference_now: float) -> str:
    elapsed = max(0.0, reference_now - captured_at)
    if elapsed < 2.0:
        return "当前"
    seconds = int(round(elapsed))
    if seconds < 60:
        return f"{seconds}秒前"
    return f"{seconds // 60}分{seconds % 60}秒前"


def _encode_jpeg(image: QImage, quality: int) -> bytes:
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        return b""
    try:
        return bytes(buffer.data()) if image.save(buffer, "JPEG", quality) else b""
    finally:
        buffer.close()


def compose_storyboard_jpeg(
    frames: list[BufferedFrame],
    *,
    now: float | None = None,
    cell_width: int = 800,
    quality: int = 82,
) -> bytes:
    if not frames:
        return b""
    if len(frames) == 1:
        return frames[0].jpeg_bytes
    decoded = []
    for frame in frames:
        image = QImage()
        image.loadFromData(frame.jpeg_bytes, "JPEG")
        if not image.isNull():
            decoded.append((frame, image))
    if not decoded:
        return b""
    if len(decoded) == 1:
        return decoded[0][0].jpeg_bytes
    count = len(decoded)
    cols = 2 if count <= 4 else 3
    rows = 1 if count == 2 else 2
    cell_height = max(1, round(cell_width * 9 / 16))
    header_height = 32
    canvas = QImage(cols * cell_width, rows * (cell_height + header_height), QImage.Format.Format_RGB32)
    canvas.fill(QColor("#0f141e"))
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    font = QFont()
    font.setPixelSize(14)
    painter.setFont(font)
    reference = max(frame.captured_at for frame, _ in decoded) if now is None else now
    for index, (frame, image) in enumerate(decoded):
        row, col = divmod(index, cols)
        x = col * cell_width
        y = row * (cell_height + header_height)
        painter.fillRect(QRect(x, y, cell_width, header_height), QColor("#202a38"))
        process = frame.process_name or frame.window_title or "未知窗口"
        label = f"#{index + 1} · {format_relative_label(frame.captured_at, reference)} · {process}"
        label = painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, cell_width - 24)
        painter.setPen(QColor("#d9e2ef"))
        painter.drawText(QRect(x + 12, y, cell_width - 24, header_height), Qt.AlignmentFlag.AlignVCenter, label)
        scaled = image.scaled(
            cell_width - 12, cell_height - 12, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        target = QRect(
            x + (cell_width - scaled.width()) // 2,
            y + header_height + (cell_height - scaled.height()) // 2,
            scaled.width(),
            scaled.height(),
        )
        painter.drawImage(target, scaled)
        if index == len(decoded) - 1:
            painter.setPen(QPen(QColor("#5ce5c2"), 3))
            painter.drawRect(QRect(x + 1, y + header_height + 1, cell_width - 3, cell_height - 3))
    painter.end()
    return _encode_jpeg(canvas, quality)


@dataclass(frozen=True)
class StorylineEntry:
    wall_time: str
    recorded_at: float
    window_title: str
    process_name: str
    topic: str
    event_summary: str
    spoke: bool = False


class StorylineTracker:
    def __init__(
        self,
        *,
        max_entries: int = LIVE_WATCH_STORYLINE_MAX_ENTRIES,
        max_age_seconds: float = LIVE_WATCH_STORYLINE_MAX_AGE_SECONDS,
    ):
        self.max_entries = max(1, int(max_entries))
        self.max_age_seconds = max(0.0, float(max_age_seconds))
        self._entries: deque[StorylineEntry] = deque()

    def _prune(self, now: float) -> None:
        while self._entries and now - self._entries[0].recorded_at > self.max_age_seconds:
            self._entries.popleft()
        while len(self._entries) > self.max_entries:
            self._entries.popleft()

    def append(
        self,
        *,
        event_summary: str,
        topic: str = "",
        window_title: str = "",
        process_name: str = "",
        spoke: bool = False,
        now: float | None = None,
        wall_time: str = "",
    ) -> bool:
        recorded_at = time.monotonic() if now is None else float(now)
        self._prune(recorded_at)
        summary = " ".join(str(event_summary or "").split())[:120]
        if not summary or (self._entries and self._entries[-1].event_summary == summary):
            return False
        entry = StorylineEntry(
            wall_time=wall_time or datetime.now().strftime("%H:%M:%S"),
            recorded_at=recorded_at,
            window_title=str(window_title or "").strip(),
            process_name=str(process_name or "").strip(),
            topic=" ".join(str(topic or "").split()),
            event_summary=summary,
            spoke=bool(spoke),
        )
        self._entries.append(entry)
        self._prune(recorded_at)
        return True

    def purge_sensitive(self, extra_keywords: str = "") -> None:
        self._entries = deque(
            entry for entry in self._entries
            if not _is_sensitive(
                f"{entry.window_title} {entry.event_summary} {entry.topic}",
                entry.process_name,
                extra_keywords,
            )
        )

    def clear(self) -> None:
        self._entries.clear()

    def entries(self, now: float | None = None) -> list[StorylineEntry]:
        self._prune(time.monotonic() if now is None else float(now))
        return list(self._entries)

    def format_timeline(
        self,
        *,
        max_entries: int = 8,
        max_chars: int = 750,
        now: float | None = None,
    ) -> str:
        if max_entries <= 0 or max_chars <= 0:
            return ""
        entries = self.entries(now)[-max_entries:]
        lines = [
            f"- [{entry.wall_time}] ({entry.process_name or entry.window_title or '未知窗口'}) {entry.event_summary}"
            for entry in entries
        ]
        while len(lines) > 1 and len("\n".join(lines)) > max_chars:
            lines.pop(0)
        result = "\n".join(lines)
        return result[:max_chars]


@dataclass(frozen=True)
class TriggerDecision:
    should_trigger: bool
    reason: str = ""
    reason_label: str = ""


class LiveWatchTriggerPolicy:
    def evaluate(
        self,
        *,
        pace: str,
        now: float,
        last_reaction_at: float,
        buffer: VisualRingBuffer,
        latest_diff: FrameDiff,
        window_switched: bool,
        user_idle_seconds: float,
        away_idle_seconds: float = 300.0,
    ) -> TriggerDecision:
        if user_idle_seconds >= away_idle_seconds or buffer.frame_count() == 0:
            return TriggerDecision(False)
        config = get_pace_config(pace)
        elapsed = now - last_reaction_at if last_reaction_at > 0 else float("inf")
        if last_reaction_at > 0 and elapsed < config.min_speak_cooldown:
            return TriggerDecision(False)
        frames = buffer.frames()
        if last_reaction_at <= 0 and len(frames) < 2:
            return TriggerDecision(False)
        if window_switched:
            return TriggerDecision(True, "window_switch", "切换了窗口")
        if latest_diff.score >= config.scene_change_threshold or latest_diff.max_tile_diff >= config.tile_change_threshold:
            return TriggerDecision(True, "scene_cut", "画面明显变化")
        motion = buffer.recent_motion_summary(
            now,
            since=last_reaction_at,
            burst_threshold=config.burst_threshold,
            settle_seconds=config.settle_seconds,
        )
        if motion["recent_burst"] and motion["settled"]:
            return TriggerDecision(True, "activity_settled", "刚才一段操作告一段落")
        first_frame = frames[0] if frames else None
        if (
            last_reaction_at <= 0
            and len(frames) >= 2
            and first_frame is not None
            and now - first_frame.captured_at >= 3.0
        ):
            return TriggerDecision(True, "initial_watch", "刚开启一起看")
        if elapsed >= config.heartbeat_seconds and motion["frames_since"] >= 1 and motion["peak_change"] >= 0.03:
            return TriggerDecision(True, "heartbeat", "持续陪看观察")
        return TriggerDecision(False)
