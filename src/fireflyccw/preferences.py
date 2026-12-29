"""Application preferences, separate from model-provider credentials."""

import json
import os
import re
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QSettings, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from fireflyccw.api_profiles import DATA_ROOT
from fireflyccw.autostart import (
    get_autostart_enabled,
    is_autostart_supported,
    set_autostart_enabled,
)
from fireflyccw.character.firefly.voice_core import (
    CHAT_EXPRESSION_FREQUENCIES,
    DEFAULT_CHAT_EXPRESSION_FREQUENCY,
    normalize_chat_expression_frequency,
)
from fireflyccw.storage_cache import (
    ALLOWED_CACHE_LIMITS_MB,
    _is_link,
    _iter_cache_dirs,
    _safe_directory,
    clean_figures,
    clear_paper_cache,
    delete_figure_item,
    delete_paper_cache_item,
    format_bytes,
    list_figures,
    list_paper_cache,
    prune_paper_cache,
    resolve_paper_cache_target,
    storage_stats,
)
from fireflyccw import updater


RENDERING_MODES = ("auto", "compatible", "d3d11_compatible", "hardware")
DEFAULT_RENDERING_MODE = "auto"
DEFAULT_FONT_SIZE = 15
MIN_FONT_SIZE = 12
MAX_FONT_SIZE = 22
DEFAULT_SCREEN_INTERVAL = 90
MIN_SCREEN_INTERVAL = 20
MAX_SCREEN_INTERVAL = 1800
SCREEN_COMPANION_MODES = {"smart", "interval", "manual"}
SCREEN_COMPANION_STYLES = {"canon", "lively", "quiet", "warm"}
SCREEN_COMPANION_MEMORY_MODES = {"off", "replies_only", "replies_and_habits"}
DEFAULT_SCREEN_MEMORY_MODE = "replies_and_habits"
DEFAULT_SCREEN_STYLE = "canon"
DEFAULT_BUBBLE_DURATION = 11
MIN_BUBBLE_DURATION = 4
MAX_BUBBLE_DURATION = 60
DEFAULT_RANDOM_INTERVAL_MIN = 120
DEFAULT_RANDOM_INTERVAL_MAX = 600
LIVE_WATCH_PACES = {"quiet", "normal", "lively"}
DEFAULT_LIVE_WATCH_PACE = "normal"
DEFAULT_LIVE_WATCH_ALLOW_FULLSCREEN = True
DEFAULT_LIVE_WATCH_MAX_FRAMES = 4
MIN_LIVE_WATCH_MAX_FRAMES = 2
MAX_LIVE_WATCH_MAX_FRAMES = 6
DEFAULT_LIVE_WATCH_BUFFER_SECONDS = 45
MIN_LIVE_WATCH_BUFFER_SECONDS = 15
MAX_LIVE_WATCH_BUFFER_SECONDS = 120
DEFAULT_OVERLAY_CLICK_THROUGH = False
DEFAULT_OVERLAY_OPACITY = 100
MIN_OVERLAY_OPACITY = 25
MAX_OVERLAY_OPACITY = 100
DEFAULT_OVERLAY_TOGGLE_HOTKEY = ""
DEFAULT_MOUSE_FOLLOW_RANGE = 0
MIN_MOUSE_FOLLOW_RANGE = 0
MAX_MOUSE_FOLLOW_RANGE = 1500
MOUSE_FOLLOW_FULLSCREEN = -1
DEFAULT_GAME_FPS = 10
MIN_GAME_FPS = 10
MAX_GAME_FPS = 120


def normalize_game_fps(value) -> int | None:
    """Zero disables the Live2D ticker cap. QSettings may return a string."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value.strip()):
        value = int(value)
    if type(value) is int and (value == 0 or MIN_GAME_FPS <= value <= MAX_GAME_FPS):
        return value
    return None


def read_saved_rendering_mode(root: Path = DATA_ROOT) -> str:
    """Read the top-level QSettings key before QApplication initializes WebEngine."""
    try:
        with (Path(root) / "preferences.ini").open(encoding="utf-8-sig") as ini:
            general = True
            for line in ini:
                line = line.strip()
                if line.startswith("["):
                    general = line.lower() == "[general]"
                    continue
                key, _, value = line.partition("=")
                if general and key.strip() == "rendering_mode":
                    mode = value.strip()
                    return mode if mode in RENDERING_MODES else DEFAULT_RENDERING_MODE
    except (OSError, UnicodeError):
        pass
    return DEFAULT_RENDERING_MODE


def normalize_mouse_follow_range(value) -> int | None:
    """Validate avatar mouse follow range: 0 = window only, 1..1500 = px margin, -1 = fullscreen."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw == "-1":
            number = -1
        elif raw.isdigit():
            number = int(raw)
        else:
            return None
    else:
        return None
    if number == MOUSE_FOLLOW_FULLSCREEN or MIN_MOUSE_FOLLOW_RANGE <= number <= MAX_MOUSE_FOLLOW_RANGE:
        return number
    return None

_HOTKEY_MODIFIER_BITS = {
    "ctrl": ("Ctrl", 0x0002),
    "control": ("Ctrl", 0x0002),
    "alt": ("Alt", 0x0001),
    "shift": ("Shift", 0x0004),
}
_HOTKEY_MODIFIER_ORDER = ("Ctrl", "Alt", "Shift")
_HOTKEY_SPECIAL_VK = {
    **{f"f{n}": (f"F{n}", 0x6F + n) for n in range(1, 13)},
    "insert": ("Insert", 0x2D),
    "delete": ("Delete", 0x2E),
    "home": ("Home", 0x24),
    "end": ("End", 0x23),
    "pageup": ("PageUp", 0x21),
    "pagedown": ("PageDown", 0x22),
    "pause": ("Pause", 0x13),
    "scrolllock": ("ScrollLock", 0x91),
    "`": ("`", 0xC0),
    "backquote": ("`", 0xC0),
    "-": ("-", 0xBD),
    "minus": ("-", 0xBD),
    "=": ("=", 0xBB),
    "equal": ("=", 0xBB),
    "[": ("[", 0xDB),
    "bracketleft": ("[", 0xDB),
    "]": ("]", 0xDD),
    "bracketright": ("]", 0xDD),
    ";": (";", 0xBA),
    "semicolon": (";", 0xBA),
    "'": ("'", 0xDE),
    "quote": ("'", 0xDE),
    ",": (",", 0xBC),
    "comma": (",", 0xBC),
    ".": (".", 0xBE),
    "period": (".", 0xBE),
    "/": ("/", 0xBF),
    "slash": ("/", 0xBF),
}
_HOTKEY_SOLO_ALLOWED_KEYS = frozenset({*(f"F{n}" for n in range(1, 13)), "Pause", "ScrollLock"})
_HOTKEY_RESERVED_COMBOS = frozenset({"Alt+F4", "Ctrl+Alt+Delete"})


def parse_overlay_hotkey(value) -> tuple[str, int, int]:
    """Validate and normalize a global hotkey spec into (canonical, win32_mods, win32_vk)."""
    if value is None:
        return ("", 0, 0)
    if not isinstance(value, str):
        raise ValueError("快捷键格式无效。")
    raw = value.strip()
    if not raw:
        return ("", 0, 0)
    parts = [part.strip() for part in raw.split("+")]
    if any(not part for part in parts) or len(parts) > 4:
        raise ValueError("快捷键格式无效，请使用如 Ctrl+Shift+L 或 F9。")
    modifiers: set[str] = set()
    mod_bits = 0
    main_key = ""
    main_vk = 0
    for part in parts:
        lower = part.lower()
        if lower in _HOTKEY_MODIFIER_BITS:
            label, bit = _HOTKEY_MODIFIER_BITS[lower]
            modifiers.add(label)
            mod_bits |= bit
            continue
        if main_key:
            raise ValueError("快捷键只能包含一个主键。")
        if len(part) == 1 and "a" <= lower <= "z":
            main_key = lower.upper()
            main_vk = ord(main_key)
        elif len(part) == 1 and "0" <= part <= "9":
            main_key = part
            main_vk = ord(part)
        elif lower in _HOTKEY_SPECIAL_VK:
            main_key, main_vk = _HOTKEY_SPECIAL_VK[lower]
        else:
            raise ValueError(f"不支持的快捷键按键：{part}。")
    if not main_key:
        raise ValueError("快捷键缺少主键（例如 Ctrl+Shift+L）。")
    if main_key not in _HOTKEY_SOLO_ALLOWED_KEYS and not (modifiers & {"Ctrl", "Alt"}):
        raise ValueError("普通按键需配合 Ctrl 或 Alt 使用，或直接使用 F1–F12 功能键。")
    ordered_mods = [name for name in _HOTKEY_MODIFIER_ORDER if name in modifiers]
    canonical = "+".join((*ordered_mods, main_key))
    if canonical in _HOTKEY_RESERVED_COMBOS:
        raise ValueError(f"不能使用系统保留快捷键（{canonical}）。")
    return (canonical, mod_bits, main_vk)


CODE_DEFAULT_MODES = {"implement", "plan", "debug", "review"}
CODE_SETTING_DEFAULTS = {
    "code_default_mode": "implement",
    "code_permission_mode": "request_review",
    "code_default_web_search": False,
    "code_protect_sensitive_files": True,
    "code_subagents_enabled": True,
    "code_rubric_enabled": False,
    "code_load_agents_md": False,
    "code_discover_workspace_skills": True,
}
COLOR_PRESETS = {
    "firefly": {"dark": {"accent": "#5ce5c2", "code": "#f0b27a"}, "light": {"accent": "#148468", "code": "#b84a27"}},
    "ocean": {"dark": {"accent": "#72c7ff", "code": "#8bd5ff"}, "light": {"accent": "#1769aa", "code": "#1667a8"}},
    "violet": {"dark": {"accent": "#b8a2ff", "code": "#d2b8ff"}, "light": {"accent": "#7450b5", "code": "#7048aa"}},
    "rose": {"dark": {"accent": "#ff9fbe", "code": "#ffb0c6"}, "light": {"accent": "#c34b72", "code": "#b63f68"}},
    "amber": {"dark": {"accent": "#f4c56d", "code": "#f3b36d"}, "light": {"accent": "#a96e12", "code": "#a45d1b"}},
    "emerald": {"dark": {"accent": "#69e1a8", "code": "#82dcb0"}, "light": {"accent": "#168458", "code": "#18794e"}},
}
COLOR_PRESET_NAMES = set(COLOR_PRESETS) | {"custom"}
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
FIREFLY_THEMES = {
    "classic": {
        "dark": {"accent": "#5ce5c2", "code": "#f0b27a"},
        "light": {"accent": "#148468", "code": "#b84a27"},
    },
    "spring": {
        "dark": {"accent": "#f2a2bc", "code": "#7ce4ca"},
        "light": {"accent": "#c8557c", "code": "#1b8a6f"},
    },
    "afterflare": {
        "dark": {"accent": "#6ee7f8", "code": "#f6d27a"},
        "light": {"accent": "#1977b8", "code": "#b57d1f"},
    },
    "sam": {
        "dark": {"accent": "#48f5b8", "code": "#ff9c4a"},
        "light": {"accent": "#0c8c69", "code": "#c95b16"},
    },
}
DEFAULT_FIREFLY_THEME = "classic"
FIREFLY_THEME_NAMES = set(FIREFLY_THEMES)


def _parse_font_size(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        size = value
    elif isinstance(value, str) and value.strip().isdigit():
        size = int(value.strip())
    else:
        return None
    return size if MIN_FONT_SIZE <= size <= MAX_FONT_SIZE else None


def _parse_bool(value, default=True):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        value = value.strip().lower()
        if value in {"true", "false"}:
            return value == "true"
    return default


def _parse_color(value):
    if value == "":
        return ""
    if not isinstance(value, str) or not COLOR_RE.fullmatch(value):
        return None
    return value.lower()


def _parse_color_preset(value):
    return value if isinstance(value, str) and value in COLOR_PRESET_NAMES else None


def _parse_firefly_theme(value):
    return value if isinstance(value, str) and value in FIREFLY_THEME_NAMES else None


def _active_palette(prefs):
    theme = prefs.get("theme", "dark")
    preset = prefs.get("color_preset", "firefly")
    firefly_theme = _parse_firefly_theme(prefs.get("firefly_theme")) or DEFAULT_FIREFLY_THEME
    if preset == "firefly":
        base = FIREFLY_THEMES[firefly_theme][theme]
    else:
        base = COLOR_PRESETS.get(preset, FIREFLY_THEMES[firefly_theme])[theme]
    return {
        "accent": prefs.get("custom_accent") or base["accent"],
        "code": prefs.get("custom_code") or base["code"],
        "bg": prefs.get("custom_bg", ""),
        "firefly_theme": firefly_theme,
    }


def _parse_cache_limit(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if value in ALLOWED_CACHE_LIMITS_MB else None


def _parse_screen_interval(value):
    if isinstance(value, bool):
        return None
    try:
        sec = int(value)
    except (TypeError, ValueError):
        return None
    return sec if MIN_SCREEN_INTERVAL <= sec <= MAX_SCREEN_INTERVAL else None


def _parse_strict_int(value, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if minimum <= value <= maximum else None


def _parse_persisted_int(value, minimum, maximum):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        return None
    return number if minimum <= number <= maximum else None


def _parse_code_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    return None


class _UpdateWorker(QThread):
    progressed = Signal(str)
    completed = Signal(str)

    def __init__(self, *, operation, data_root, feed_url=None, manifest=None, parent=None):
        super().__init__(parent)
        self.operation = operation
        self.data_root = data_root
        self.feed_url = feed_url
        self.manifest = manifest

    def _progress(self, stage, percent, message):
        self.progressed.emit(json.dumps({
            "stage": stage,
            "progress_percent": percent,
            "message": message,
        }, ensure_ascii=False))

    def run(self):
        try:
            if self.operation == "check":
                result = updater.check_for_updates(feed_url=self.feed_url)
            else:
                result = updater.apply_hot_update(
                    self.manifest,
                    data_root=self.data_root,
                    progress=self._progress,
                )
            result["operation"] = self.operation
            self.completed.emit(json.dumps(result, ensure_ascii=False))
        except Exception as error:
            self.completed.emit(json.dumps({
                "ok": False,
                "operation": self.operation,
                "message": str(error)[:500] or "更新操作失败。",
            }, ensure_ascii=False))


class PreferencesBridge(QObject):
    changed = Signal(str)
    avatarSizeChanged = Signal(int, int)
    themeChanged = Signal(str)
    paletteChanged = Signal(str)
    screenCompanionChanged = Signal(str)
    liveWatchChanged = Signal(str)
    remindersRequested = Signal()
    updateProgress = Signal(str)
    updateCompleted = Signal(str)

    def __init__(self, parent, *, root, desktop=None):
        super().__init__(parent)
        self.root = root
        self.desktop = desktop
        self.settings = QSettings(str(root / "preferences.ini"), QSettings.Format.IniFormat)
        self._update_worker = None
        self._update_manifest = None
        self._update_installing = False

    def _live_watch_state(self, *, pace=None, allow_fullscreen=None):
        if not isinstance(pace, str) or pace not in LIVE_WATCH_PACES:
            pace = self.settings.value("live_watch_pace", DEFAULT_LIVE_WATCH_PACE)
            if not isinstance(pace, str) or pace not in LIVE_WATCH_PACES:
                pace = DEFAULT_LIVE_WATCH_PACE
        if allow_fullscreen is None:
            allow_fullscreen = _parse_bool(
                self.settings.value(
                    "live_watch_allow_fullscreen",
                    DEFAULT_LIVE_WATCH_ALLOW_FULLSCREEN,
                ),
                default=DEFAULT_LIVE_WATCH_ALLOW_FULLSCREEN,
            )
        fallback = {
            "active": False,
            "bar_visible": getattr(self.desktop, "live_watch_bar_visible", True),
            "paused": False,
            "pace": pace,
            "scope": "screen",
            "locked_hwnd": 0,
            "locked_title": "",
            "locked_process": "",
            "buffered_frames": 0,
            "span_seconds": 0.0,
            "privacy_paused": False,
            "game_compatibility": False,
            "capture_unavailable": False,
            "window_missing": False,
            "storyline_count": 0,
            "allow_fullscreen": allow_fullscreen,
        }
        getter = getattr(self.desktop, "live_watch_state", None)
        if not callable(getter):
            return fallback
        try:
            state = getter()
        except Exception:
            return fallback
        if not isinstance(state, dict):
            return fallback
        resolved = dict(fallback)
        for key in fallback:
            if key in state:
                resolved[key] = state[key]
        if not isinstance(resolved["pace"], str) or resolved["pace"] not in LIVE_WATCH_PACES:
            resolved["pace"] = pace
        if not isinstance(resolved["scope"], str) or resolved["scope"] not in {"screen", "window"}:
            resolved["scope"] = "screen"
        if isinstance(resolved["locked_hwnd"], bool) or not isinstance(resolved["locked_hwnd"], int) or resolved["locked_hwnd"] < 0:
            resolved["locked_hwnd"] = 0
        if not isinstance(resolved["allow_fullscreen"], bool):
            resolved["allow_fullscreen"] = allow_fullscreen
        return resolved

    def current(self, *, include_storage: bool = True, include_autostart: bool = True):
        start_mode = self.settings.value("start_mode", "chat")
        if not isinstance(start_mode, str) or start_mode not in {"chat", "code"}:
            start_mode = "chat"
        rendering_mode = self.settings.value("rendering_mode", DEFAULT_RENDERING_MODE)
        if rendering_mode not in RENDERING_MODES:
            rendering_mode = DEFAULT_RENDERING_MODE
        chat_expression_frequency = normalize_chat_expression_frequency(
            self.settings.value("chat_expression_frequency", DEFAULT_CHAT_EXPRESSION_FREQUENCY)
        )
        code_default_mode = self.settings.value("code_default_mode", CODE_SETTING_DEFAULTS["code_default_mode"])
        if code_default_mode not in CODE_DEFAULT_MODES:
            code_default_mode = CODE_SETTING_DEFAULTS["code_default_mode"]
        code_permission_mode = self.settings.value("code_permission_mode", CODE_SETTING_DEFAULTS["code_permission_mode"])
        if code_permission_mode not in {"request_review", "turbo"}:
            code_permission_mode = CODE_SETTING_DEFAULTS["code_permission_mode"]
        code_settings = {
            name: _parse_code_bool(self.settings.value(name, default))
            for name, default in CODE_SETTING_DEFAULTS.items()
            if isinstance(default, bool)
        }
        for name, default in CODE_SETTING_DEFAULTS.items():
            if isinstance(default, bool) and code_settings[name] is None:
                code_settings[name] = default
        theme = self.settings.value("theme", "dark")
        if theme not in {"dark", "light"}:
            theme = "dark"
        firefly_theme = _parse_firefly_theme(
            self.settings.value("firefly_theme", DEFAULT_FIREFLY_THEME)
        ) or DEFAULT_FIREFLY_THEME
        font_size = _parse_font_size(self.settings.value("font_size", DEFAULT_FONT_SIZE))
        if font_size is None:
            font_size = DEFAULT_FONT_SIZE
        auto_clean_cache = _parse_bool(self.settings.value("auto_clean_cache", True))
        paper_cache_limit_mb = _parse_cache_limit(self.settings.value("paper_cache_limit_mb", 500))
        if paper_cache_limit_mb is None:
            paper_cache_limit_mb = 500
        color_preset = _parse_color_preset(self.settings.value("color_preset", "firefly")) or "firefly"
        custom_accent = _parse_color(self.settings.value("custom_accent", ""))
        custom_code = _parse_color(self.settings.value("custom_code", ""))
        custom_bg = _parse_color(self.settings.value("custom_bg", ""))
        screen_enabled = _parse_bool(self.settings.value("screen_companion_enabled", False), default=False)
        screen_mode = self.settings.value("screen_companion_mode", "smart")
        if screen_mode not in SCREEN_COMPANION_MODES:
            screen_mode = "smart"
        screen_memory_mode = self.settings.value(
            "screen_companion_memory_mode", DEFAULT_SCREEN_MEMORY_MODE,
        )
        if not isinstance(screen_memory_mode, str) or screen_memory_mode not in SCREEN_COMPANION_MEMORY_MODES:
            screen_memory_mode = DEFAULT_SCREEN_MEMORY_MODE
        screen_interval = _parse_screen_interval(self.settings.value("screen_companion_interval", DEFAULT_SCREEN_INTERVAL))
        if screen_interval is None:
            screen_interval = DEFAULT_SCREEN_INTERVAL
        screen_style = self.settings.value("screen_companion_style", DEFAULT_SCREEN_STYLE)
        if not isinstance(screen_style, str) or screen_style not in SCREEN_COMPANION_STYLES:
            screen_style = DEFAULT_SCREEN_STYLE
        bubble_duration = _parse_persisted_int(
            self.settings.value("screen_companion_bubble_duration", DEFAULT_BUBBLE_DURATION),
            MIN_BUBBLE_DURATION, MAX_BUBBLE_DURATION,
        )
        if bubble_duration is None:
            bubble_duration = DEFAULT_BUBBLE_DURATION
        random_interval = _parse_bool(
            self.settings.value("screen_companion_random_interval", False), default=False,
        )
        interval_min = _parse_persisted_int(
            self.settings.value("screen_companion_interval_min", DEFAULT_RANDOM_INTERVAL_MIN),
            MIN_SCREEN_INTERVAL, MAX_SCREEN_INTERVAL,
        ) or DEFAULT_RANDOM_INTERVAL_MIN
        interval_max = _parse_persisted_int(
            self.settings.value("screen_companion_interval_max", DEFAULT_RANDOM_INTERVAL_MAX),
            MIN_SCREEN_INTERVAL, MAX_SCREEN_INTERVAL,
        ) or DEFAULT_RANDOM_INTERVAL_MAX
        if interval_min > interval_max:
            interval_max = interval_min
        screen_skip_fullscreen = _parse_bool(self.settings.value("screen_companion_skip_fullscreen", True), default=True)
        screen_ignore = str(self.settings.value("screen_companion_ignore", "") or "").strip()[:500]
        live_watch_pace = self.settings.value("live_watch_pace", DEFAULT_LIVE_WATCH_PACE)
        if not isinstance(live_watch_pace, str) or live_watch_pace not in LIVE_WATCH_PACES:
            live_watch_pace = DEFAULT_LIVE_WATCH_PACE
        live_watch_allow_fullscreen = _parse_bool(
            self.settings.value(
                "live_watch_allow_fullscreen",
                DEFAULT_LIVE_WATCH_ALLOW_FULLSCREEN,
            ),
            default=DEFAULT_LIVE_WATCH_ALLOW_FULLSCREEN,
        )
        live_watch_max_frames = _parse_persisted_int(
            self.settings.value("live_watch_max_frames", DEFAULT_LIVE_WATCH_MAX_FRAMES),
            MIN_LIVE_WATCH_MAX_FRAMES, MAX_LIVE_WATCH_MAX_FRAMES,
        )
        if live_watch_max_frames is None:
            live_watch_max_frames = DEFAULT_LIVE_WATCH_MAX_FRAMES
        live_watch_buffer_seconds = _parse_persisted_int(
            self.settings.value(
                "live_watch_buffer_seconds",
                DEFAULT_LIVE_WATCH_BUFFER_SECONDS,
            ),
            MIN_LIVE_WATCH_BUFFER_SECONDS, MAX_LIVE_WATCH_BUFFER_SECONDS,
        )
        if live_watch_buffer_seconds is None:
            live_watch_buffer_seconds = DEFAULT_LIVE_WATCH_BUFFER_SECONDS
        overlay_click_through = _parse_bool(
            self.settings.value("overlay_click_through", DEFAULT_OVERLAY_CLICK_THROUGH),
            default=DEFAULT_OVERLAY_CLICK_THROUGH,
        )
        overlay_opacity = _parse_persisted_int(
            self.settings.value("overlay_opacity", DEFAULT_OVERLAY_OPACITY),
            MIN_OVERLAY_OPACITY, MAX_OVERLAY_OPACITY,
        )
        if overlay_opacity is None:
            overlay_opacity = DEFAULT_OVERLAY_OPACITY
        raw_overlay_hotkey = self.settings.value(
            "overlay_toggle_hotkey", DEFAULT_OVERLAY_TOGGLE_HOTKEY,
        )
        try:
            overlay_toggle_hotkey, _, _ = parse_overlay_hotkey(raw_overlay_hotkey)
        except ValueError:
            overlay_toggle_hotkey = DEFAULT_OVERLAY_TOGGLE_HOTKEY
        if include_autostart:
            try:
                autostart_supported = is_autostart_supported()
                launch_at_startup = get_autostart_enabled()
            except OSError:
                autostart_supported = is_autostart_supported()
                launch_at_startup = False
        else:
            autostart_supported = False
            launch_at_startup = False
        update_feed_url = str(
            self.settings.value("update_feed_url", "")
            or os.environ.get("FIREFLY_UPDATE_URL")
            or ""
        ).strip()
        width_getter = getattr(self.desktop, "width", None)
        try:
            avatar_width = width_getter() if callable(width_getter) else 430
        except Exception:
            avatar_width = 430
        followup_mode = self.settings.value("followup_mode", "steer")
        if followup_mode not in ("queue", "steer"):
            followup_mode = "steer"
        return {
            "start_mode": start_mode,
            "rendering_mode": rendering_mode,
            "chat_expression_frequency": chat_expression_frequency,
            "code_default_mode": code_default_mode,
            "code_permission_mode": code_permission_mode,
            **code_settings,
            "send_key": self.settings.value("send_key", "enter"),
            "followup_mode": followup_mode,
            "theme": theme,
            "firefly_theme": firefly_theme,
            "font_size": font_size,
            "desktop_available": self.desktop is not None,
            "avatar_width": avatar_width,
            "avatar_min_width": getattr(self.desktop, "avatar_min_width", 240),
            "avatar_on_top": getattr(self.desktop, "always_on_top", True) if self.desktop else True,
            "avatar_game_fps": getattr(self.desktop, "game_fps", DEFAULT_GAME_FPS),
            "avatar_manual_game_mode": getattr(self.desktop, "manual_game_mode", False),
            "avatar_mirror_mode": getattr(self.desktop, "mirror_mode", "auto") if self.desktop else "auto",
            "avatar_mouse_follow_range": (
                normalize_mouse_follow_range(getattr(self.desktop, "mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE))
                if self.desktop is not None and hasattr(self.desktop, "mouse_follow_range")
                else DEFAULT_MOUSE_FOLLOW_RANGE
            ) if (
                self.desktop is not None
                and hasattr(self.desktop, "mouse_follow_range")
                and normalize_mouse_follow_range(getattr(self.desktop, "mouse_follow_range", DEFAULT_MOUSE_FOLLOW_RANGE)) is not None
            ) else DEFAULT_MOUSE_FOLLOW_RANGE,
            "overlay_click_through": (
                bool(getattr(self.desktop, "overlay_click_through", overlay_click_through))
                if self.desktop is not None and hasattr(self.desktop, "overlay_click_through")
                else overlay_click_through
            ),
            "overlay_opacity": (
                int(getattr(self.desktop, "overlay_opacity", overlay_opacity))
                if self.desktop is not None and hasattr(self.desktop, "overlay_opacity")
                else overlay_opacity
            ),
            "overlay_toggle_hotkey": (
                str(getattr(self.desktop, "overlay_toggle_hotkey", overlay_toggle_hotkey))
                if self.desktop is not None and hasattr(self.desktop, "overlay_toggle_hotkey")
                else overlay_toggle_hotkey
            ),
            "screen_companion_enabled": screen_enabled,
            "screen_companion_mode": screen_mode,
            "screen_companion_memory_mode": screen_memory_mode,
            "screen_companion_interval": screen_interval,
            "screen_companion_style": screen_style,
            "screen_companion_bubble_duration": bubble_duration,
            "screen_companion_random_interval": random_interval,
            "screen_companion_interval_min": interval_min,
            "screen_companion_interval_max": interval_max,
            "screen_companion_skip_fullscreen": screen_skip_fullscreen,
            "screen_companion_ignore": screen_ignore,
            "live_watch_pace": live_watch_pace,
            "live_watch_allow_fullscreen": live_watch_allow_fullscreen,
            "live_watch_max_frames": live_watch_max_frames,
            "live_watch_buffer_seconds": live_watch_buffer_seconds,
            "live_watch_state": self._live_watch_state(
                pace=live_watch_pace,
                allow_fullscreen=live_watch_allow_fullscreen,
            ),
            "data_path": str(self.root.resolve()),
            "auto_clean_cache": auto_clean_cache,
            "paper_cache_limit_mb": paper_cache_limit_mb,
            "color_preset": color_preset,
            "custom_accent": custom_accent or "",
            "custom_code": custom_code or "",
            "custom_bg": custom_bg or "",
            "autostart_supported": autostart_supported,
            "launch_at_startup": launch_at_startup,
            "app_version": updater.display_version(updater.current_app_version()),
            "update_feed_url": update_feed_url,
            "skipped_update_version": str(self.settings.value("skipped_update_version", "") or "").strip(),
            "auto_update_check": not bool(os.environ.get("PYTEST_CURRENT_TEST")),
            "storage": storage_stats(self.root) if include_storage else {},
        }

    @Slot(result=str)
    def snapshot(self):
        return json.dumps(self.current(), ensure_ascii=False)

    @Slot(str, str, result=str)
    def setValue(self, name, value):
        if name == "font_size":
            parsed = _parse_font_size(value)
            if parsed is None:
                return self.result(False, f"字体大小应在 {MIN_FONT_SIZE}–{MAX_FONT_SIZE} 像素之间。")
            stored = parsed
        elif name == "paper_cache_limit_mb":
            parsed = _parse_cache_limit(value)
            if parsed is None:
                return self.result(False, "在线文献缓存上限无效。")
            stored = parsed
        elif name == "color_preset":
            stored = _parse_color_preset(value)
            if stored is None:
                return self.result(False, "配色预设无效。")
        elif name == "firefly_theme":
            stored = _parse_firefly_theme(value)
            if stored is None:
                return self.result(False, "流萤形态主题无效。")
        elif name == "rendering_mode":
            if not isinstance(value, str) or value not in RENDERING_MODES:
                return self.result(False, "渲染模式无效，请选择自动、兼容、D3D11 兼容或硬件模式。")
            stored = value
        elif name == "code_default_mode":
            if not isinstance(value, str) or value not in CODE_DEFAULT_MODES:
                return self.result(False, "编程默认模式无效。")
            stored = value
        elif name == "code_permission_mode":
            if not isinstance(value, str) or value not in {"request_review", "turbo"}:
                return self.result(False, "设置值无效。")
            stored = value
        elif name in {
            "code_default_web_search", "code_protect_sensitive_files",
            "code_subagents_enabled", "code_rubric_enabled",
            "code_load_agents_md", "code_discover_workspace_skills",
        }:
            stored = _parse_code_bool(value)
            if stored is None:
                return self.result(False, "设置值无效。")
        else:
            allowed = {
                "start_mode": {"chat", "code"},
                "chat_expression_frequency": set(CHAT_EXPRESSION_FREQUENCIES),
                "send_key": {"enter", "ctrl_enter"},
                "followup_mode": {"queue", "steer"},
                "theme": {"dark", "light"},
            }
            if (name not in allowed or not isinstance(value, str)
                    or value not in allowed[name]):
                return self.result(False, "设置值无效。")
            stored = value
        old = self.settings.value(name)
        self.settings.setValue(name, stored)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            if old is None:
                self.settings.remove(name)
            else:
                self.settings.setValue(name, old)
            return self.result(False, "设置未能保存，请检查本地目录是否可写。")
        if name == "theme":
            self.themeChanged.emit(stored)
        if name == "paper_cache_limit_mb" and _parse_bool(self.settings.value("auto_clean_cache", True)):
            try:
                prune_paper_cache(self.root)
            except Exception:
                pass
        current = self.current()
        snapshot = json.dumps(current, ensure_ascii=False)
        if name in {"color_preset", "firefly_theme"}:
            self.paletteChanged.emit(json.dumps(_active_palette(current), ensure_ascii=False))
        self.changed.emit(snapshot)
        message = {
            "start_mode": "已保存。下次启动生效。",
            "rendering_mode": "渲染模式已保存，重启应用后生效。",
        }.get(name, "已保存并生效。")
        return self.result(True, message, preferences=current)

    @Slot(str, str, result=str)
    def save(self, name, value):
        return self.setValue(name, value)

    @Slot(str, result=str)
    def setCodeSettings(self, payload_json: str):
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            return self.result(False, "编程模式设置无效。")
        if not isinstance(payload, dict):
            return self.result(False, "编程模式设置无效。")
        current = self.current()
        updates = {}
        for name, default in CODE_SETTING_DEFAULTS.items():
            if name not in payload:
                updates[name] = current[name]
                continue
            value = payload[name]
            if name == "code_default_mode":
                if not isinstance(value, str) or value not in CODE_DEFAULT_MODES:
                    return self.result(False, "编程默认模式无效。")
                updates[name] = value
            elif name == "code_permission_mode":
                if not isinstance(value, str) or value not in {"request_review", "turbo"}:
                    return self.result(False, "设置值无效。")
                updates[name] = value
            else:
                parsed = _parse_code_bool(value)
                if parsed is None:
                    return self.result(False, "设置值无效。")
                updates[name] = parsed
        old = {key: self.settings.value(key) for key in updates}
        for key, value in updates.items():
            self.settings.setValue(key, value)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            for key, value in old.items():
                if value is None:
                    self.settings.remove(key)
                else:
                    self.settings.setValue(key, value)
            self.settings.sync()
            return self.result(False, "设置未能保存，请检查本地目录是否可写。")
        snap = self.current()
        self.changed.emit(json.dumps(snap, ensure_ascii=False))
        return self.result(True, "编程模式设置已保存并生效。", preferences=snap)

    @Slot(str, result=str)
    def setThemeColors(self, payload_json: str):
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            return self.result(False, "配色数据无效。")
        if not isinstance(payload, dict):
            return self.result(False, "配色数据无效。")
        current = self.current()
        values = {key: payload.get(key, current[key]) for key in ("color_preset", "custom_accent", "custom_code", "custom_bg")}
        firefly_theme = current["firefly_theme"]
        if "firefly_theme" in payload:
            firefly_theme = _parse_firefly_theme(payload["firefly_theme"])
            if firefly_theme is None:
                return self.result(False, "配色值无效。")
        preset = _parse_color_preset(values["color_preset"])
        colors = {key: _parse_color(values[key]) for key in ("custom_accent", "custom_code", "custom_bg")}
        if preset is None or any(value is None for value in colors.values()):
            return self.result(False, "配色值无效。")
        updates = {"firefly_theme": firefly_theme, "color_preset": preset, **colors}
        if all(current[key] == value for key, value in updates.items()):
            return self.result(True, "配色已保存并生效。", preferences=current)
        old = {key: self.settings.value(key) for key in updates}
        for key, value in updates.items():
            self.settings.setValue(key, value)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            for key, value in old.items():
                if value is None:
                    self.settings.remove(key)
                else:
                    self.settings.setValue(key, value)
            self.settings.sync()
            return self.result(False, "设置未能保存，请检查本地目录是否可写。")
        current = self.current()
        snapshot = json.dumps(current, ensure_ascii=False)
        self.paletteChanged.emit(json.dumps(_active_palette(current), ensure_ascii=False))
        self.changed.emit(snapshot)
        return self.result(True, "配色已保存并生效。", preferences=current)

    @Slot(result=str)
    def resetThemeColors(self):
        result = json.loads(self.setThemeColors(json.dumps({
            "color_preset": "firefly",
            "custom_accent": "",
            "custom_code": "",
            "custom_bg": "",
        })))
        result["message"] = "已恢复默认配色。"
        return json.dumps(result, ensure_ascii=False)

    @Slot(bool, result=str)
    def setAutoCleanCache(self, enabled):
        old = self.settings.value("auto_clean_cache")
        self.settings.setValue("auto_clean_cache", bool(enabled))
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            if old is None:
                self.settings.remove("auto_clean_cache")
            else:
                self.settings.setValue("auto_clean_cache", old)
            return self.result(False, "设置未能保存，请检查本地目录是否可写。")
        if enabled:
            try:
                prune_paper_cache(self.root)
                clean_figures(self.root, unreferenced_only=True)
            except Exception:
                pass
        self.changed.emit(self.snapshot())
        return self.result(True, "已保存并生效。")

    @Slot(bool, result=str)
    def setLaunchAtStartup(self, enabled):
        ok, message = set_autostart_enabled(bool(enabled))
        if ok:
            self.changed.emit(self.snapshot())
        return self.result(ok, message)

    def _update_busy(self):
        return self._update_worker is not None and self._update_worker.isRunning()

    def is_update_in_progress(self):
        return self._update_busy()

    def _start_update(self, operation, *, manifest=None):
        if self._update_busy():
            return self.result(False, "更新操作正在进行中，请稍候。")
        self._update_installing = operation == "apply"
        self._update_worker = _UpdateWorker(
            operation=operation,
            data_root=self.root,
            feed_url=self.current().get("update_feed_url") or None,
            manifest=manifest,
            parent=self,
        )
        self._update_worker.progressed.connect(
            self._emit_update_progress,
            Qt.ConnectionType.QueuedConnection,
        )
        self._update_worker.completed.connect(
            self._finish_update,
            Qt.ConnectionType.QueuedConnection,
        )
        self._update_worker.finished.connect(
            self._clear_update_worker,
            Qt.ConnectionType.QueuedConnection,
        )
        self._update_worker.start()
        return self.result(True, "正在检查更新。" if operation == "check" else "正在准备热更新。")

    @Slot(result=str)
    def checkForUpdates(self):
        return self._start_update("check")

    @Slot(str, result=str)
    def applyHotUpdate(self, manifest_json=""):
        manifest = self._update_manifest
        if not isinstance(manifest, dict):
            return self.result(False, "请先点击检查更新后再执行热更新。")
        return self._start_update("apply", manifest=manifest)

    @Slot(str, result=str)
    def setUpdateFeedUrl(self, value):
        value = str(value or "").strip()
        if value:
            try:
                value = updater.validate_update_url(value)
            except updater.UpdateError as error:
                return self.result(False, str(error))
        old = self.settings.value("update_feed_url")
        if value:
            self.settings.setValue("update_feed_url", value)
        else:
            self.settings.remove("update_feed_url")
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            if old is None:
                self.settings.remove("update_feed_url")
            else:
                self.settings.setValue("update_feed_url", old)
            return self.result(False, "更新源设置保存失败。")
        self.changed.emit(self.snapshot())
        return self.result(True, "更新源已保存。" if value else "已恢复默认更新源。")

    @Slot(str, result=str)
    def skipUpdateVersion(self, version):
        cleaned = str(version or "").strip().lstrip("vV")
        if cleaned:
            self.settings.setValue("skipped_update_version", cleaned)
        else:
            self.settings.remove("skipped_update_version")
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            return self.result(False, "保存忽略版本失败。")
        self.changed.emit(self.snapshot())
        return self.result(True, "已忽略本次更新提示。" if cleaned else "已恢复更新提示。")

    @Slot(str, result=str)
    def openUpdateRelease(self, url):
        try:
            url = updater.validate_update_url(url)
        except updater.UpdateError as error:
            return self.result(False, str(error))
        opened = QDesktopServices.openUrl(QUrl(url))
        return self.result(opened, "已打开发布页。" if opened else "无法打开发布页。")

    @Slot(result=str)
    def restartApplication(self):
        parent = self.parent()
        busy = bool(
            parent is not None
            and (
                getattr(getattr(parent, "bridge", None), "has_active_runs", False)
                or bool(getattr(getattr(parent, "bridge", None), "busy_id", None))
                or getattr(getattr(parent, "settings", None), "worker", None)
                or getattr(getattr(parent, "settings", None), "quota_worker", None)
            )
        )
        if self.is_update_in_progress() or busy:
            return self.result(False, "当前有更新或请求正在进行，请等待完成后再重启。")
        if self.desktop is not None:
            QTimer.singleShot(0, self.desktop.restart)
        else:
            if parent is None:
                return self.result(False, "当前窗口无法重启。")
            parent.restart_requested = True

            def close_parent():
                if not parent.close():
                    parent.restart_requested = False

            QTimer.singleShot(0, close_parent)
        return self.result(True, "正在重启 FireFlyCCW。")

    @Slot(str)
    def _emit_update_progress(self, raw):
        self.updateProgress.emit(raw)

    @Slot(str)
    def _finish_update(self, raw):
        try:
            result = json.loads(raw)
        except (TypeError, ValueError):
            result = {"ok": False, "message": "更新操作返回数据无效。"}
        try:
            if result.get("operation") == "check" and result.get("ok"):
                self._update_manifest = result.get("manifest")
        finally:
            self._update_installing = False
        self.updateCompleted.emit(json.dumps(result, ensure_ascii=False))
        self.changed.emit(self.snapshot())

    @Slot()
    def _clear_update_worker(self):
        worker = self.sender()
        if worker is None:
            return
        if self._update_worker is worker:
            self._update_worker = None
        worker.deleteLater()

    def shutdown_updater(self):
        worker = self._update_worker
        if worker is None:
            self._update_installing = False
            return
        for signal, slot in (
            (worker.progressed, self._emit_update_progress),
            (worker.completed, self._finish_update),
            (worker.finished, self._clear_update_worker),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        worker.requestInterruption()
        worker.quit()
        still_running = worker.isRunning() and not worker.wait(5000)
        if self._update_worker is worker:
            self._update_worker = None
        if still_running:
            # Never destroy a still-running QThread; detach from parent and delete once finished.
            app = QCoreApplication.instance()
            if app is not None:
                worker.setParent(app)
            else:
                worker.setParent(None)
            worker.finished.connect(worker.deleteLater)
        else:
            worker.deleteLater()
        self._update_installing = False

    @Slot(result=str)
    def clearPaperCache(self):
        result = clear_paper_cache(self.root)
        self.changed.emit(self.snapshot())
        if not result["deleted_files"]:
            message = "当前没有在线文献缓存需要清理。"
        else:
            message = f"已清理 {result['deleted_papers']} 篇在线文献缓存，释放 {format_bytes(result['freed_bytes'])}。"
        return self.result(True, message)

    @Slot(bool, result=str)
    def clearFigures(self, unreferenced_only=True):
        try:
            result = clean_figures(self.root, unreferenced_only=bool(unreferenced_only))
        except OSError as error:
            return self.result(False, str(error))
        self.changed.emit(self.snapshot())
        if not result["deleted_files"]:
            message = "当前没有论文配图缓存需要清理。"
        elif unreferenced_only:
            message = f"已清理 {result['deleted_files']} 张未引用配图，释放 {format_bytes(result['freed_bytes'])}。"
        else:
            message = f"已清空 {result['deleted_files']} 张论文配图缓存，释放 {format_bytes(result['freed_bytes'])}。"
        return self.result(True, message)

    @Slot(result=str)
    def listPaperCache(self):
        return json.dumps({"ok": True, "items": list_paper_cache(self.root)}, ensure_ascii=False)

    @Slot(str, str, result=str)
    def openPaperCacheItem(self, project_id, digest):
        target = resolve_paper_cache_target(self.root, project_id, digest)
        if target is None:
            return self.result(False, "找不到对应的在线文献缓存。")
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        return self.result(opened, "已打开缓存文件。" if opened else "无法打开缓存文件。")

    @Slot(str, str, result=str)
    def deletePaperCacheItem(self, project_id, digest):
        try:
            result = delete_paper_cache_item(self.root, project_id, digest)
        except ValueError as error:
            return self.result(False, str(error))
        self.changed.emit(self.snapshot())
        if result["deleted_files"]:
            message = f"已删除 {result['deleted_files']} 个缓存文件，释放 {format_bytes(result['freed_bytes'])}。"
        else:
            message = "对应的在线文献缓存不存在。"
        return self.result(True, message)

    @Slot(result=str)
    def openPaperCacheFolder(self):
        candidates = list(_iter_cache_dirs(self.root))
        writing = self.root / "writing"
        if len(candidates) == 1:
            target = candidates[0]
        else:
            if not writing.exists() and _safe_directory(self.root):
                try:
                    writing.mkdir()
                except OSError:
                    pass
            target = writing if _safe_directory(writing) else self.root
        if not _safe_directory(target):
            return self.result(False, "缓存目录不存在或路径不安全。")
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.absolute())))
        return self.result(opened, "已打开文献缓存目录。" if opened else "无法打开文献缓存目录。")

    @Slot(result=str)
    def openFiguresFolder(self):
        target = self.root / "figures"
        if not _safe_directory(self.root):
            return self.result(False, "数据目录不存在或路径不安全。")
        if target.exists() and _is_link(target):
            target = self.root
        elif not target.exists():
            try:
                target.mkdir()
            except OSError:
                target = self.root
        if not _safe_directory(target):
            target = self.root
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.absolute())))
        return self.result(opened, "已打开论文配图目录。" if opened else "无法打开论文配图目录。")

    @Slot(result=str)
    def listFigures(self):
        return json.dumps({"ok": True, "items": list_figures(self.root)}, ensure_ascii=False)

    @Slot(str, result=str)
    def deleteFigureItem(self, figure_id):
        try:
            result = delete_figure_item(self.root, figure_id)
        except ValueError as error:
            return self.result(False, str(error))
        self.changed.emit(self.snapshot())
        if result["deleted_files"]:
            message = f"已删除配图缓存，释放 {format_bytes(result['freed_bytes'])}。"
        else:
            message = "对应的配图缓存不存在。"
        return self.result(True, message)

    @Slot(int, result=str)
    def resizeAvatar(self, width):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动。")
        minimum = getattr(self.desktop, "avatar_min_width", 240)
        if not minimum <= width <= 900:
            return self.result(False, f"角色宽度应在 {minimum}–900 像素之间。")
        self.desktop.set_width(width)
        return self.desktop_result()

    @Slot(bool, result=str)
    def setAvatarOnTop(self, enabled):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动。")
        self.desktop.set_always_on_top(enabled)
        return self.desktop_result()

    @Slot(str, result=str)
    def setAvatarMirrorMode(self, mode):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动。")
        normalized = str(mode or "").strip()
        if normalized not in {"auto", "normal", "mirrored"}:
            return self.result(False, "角色朝向模式无效。")
        self.desktop.set_mirror_mode(normalized)
        return self.desktop_result()

    @Slot(bool, result=str)
    def setAvatarManualGameMode(self, enabled):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动。")
        self.desktop.set_manual_game_mode(enabled)
        return self.desktop_result()

    @Slot(int, result=str)
    def setAvatarGameFps(self, value):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动。")
        fps = normalize_game_fps(value)
        if fps is None:
            return self.result(False, f"游戏时角色帧率应为 {MIN_GAME_FPS}–{MAX_GAME_FPS} FPS，或 0（不限帧）。")
        self.desktop.set_game_fps(fps)
        return self.desktop_result()

    @Slot(int, result=str)
    def setAvatarMouseFollowRange(self, value):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动。")
        normalized = normalize_mouse_follow_range(value)
        if normalized is None:
            return self.result(
                False,
                f"鼠标跟随范围应为 {MIN_MOUSE_FOLLOW_RANGE}–{MAX_MOUSE_FOLLOW_RANGE} 像素，或 -1（全屏跟随）。",
            )
        self.desktop.set_mouse_follow_range(normalized)
        return self.desktop_result()

    @Slot(result=str)
    def resetAvatarPosition(self):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动。")
        self.desktop.reset_position()
        return self.desktop_result()

    @Slot(str, result=str)
    def setScreenCompanion(self, payload_json: str):
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            return self.result(False, "屏幕陪伴设置无效。")
        if not isinstance(payload, dict):
            return self.result(False, "屏幕陪伴设置无效。")
        current = self.current()
        enabled = _parse_bool(
            payload.get("enabled", current["screen_companion_enabled"]),
            default=current["screen_companion_enabled"],
        )
        mode = str(payload.get("mode", current["screen_companion_mode"]) or "smart").strip()
        if mode not in SCREEN_COMPANION_MODES:
            return self.result(False, "互动触发方式无效。")
        memory_mode = payload.get("memory_mode", current["screen_companion_memory_mode"])
        if not isinstance(memory_mode, str) or memory_mode not in SCREEN_COMPANION_MEMORY_MODES:
            return self.result(False, "陪伴记忆写入模式无效。")
        interval = _parse_screen_interval(payload.get("interval", current["screen_companion_interval"]))
        if interval is None:
            return self.result(False, f"互动间隔应在 {MIN_SCREEN_INTERVAL}–{MAX_SCREEN_INTERVAL} 秒之间。")
        style = payload.get("style", current["screen_companion_style"])
        if not isinstance(style, str) or style not in SCREEN_COMPANION_STYLES:
            return self.result(False, "回复风格无效。")
        bubble_duration = _parse_strict_int(
            payload.get("bubble_duration", current["screen_companion_bubble_duration"]),
            MIN_BUBBLE_DURATION, MAX_BUBBLE_DURATION,
        )
        if bubble_duration is None:
            return self.result(False, f"气泡停留时间应为 {MIN_BUBBLE_DURATION}–{MAX_BUBBLE_DURATION} 秒的整数。")
        random_interval = _parse_bool(
            payload.get("random_interval", current["screen_companion_random_interval"]),
            default=current["screen_companion_random_interval"],
        )
        interval_min = _parse_strict_int(
            payload.get("interval_min", current["screen_companion_interval_min"]),
            MIN_SCREEN_INTERVAL, MAX_SCREEN_INTERVAL,
        )
        if interval_min is None:
            return self.result(False, f"随机互动间隔的最短时间应为 {MIN_SCREEN_INTERVAL}–{MAX_SCREEN_INTERVAL} 秒的整数。")
        interval_max = _parse_strict_int(
            payload.get("interval_max", current["screen_companion_interval_max"]),
            MIN_SCREEN_INTERVAL, MAX_SCREEN_INTERVAL,
        )
        if interval_max is None:
            return self.result(False, f"随机互动间隔的最长时间应为 {MIN_SCREEN_INTERVAL}–{MAX_SCREEN_INTERVAL} 秒的整数。")
        if interval_min > interval_max:
            return self.result(False, "随机互动间隔的最短时间不能大于最长时间。")
        skip_fullscreen = _parse_bool(
            payload.get("skip_fullscreen", current["screen_companion_skip_fullscreen"]),
            default=current["screen_companion_skip_fullscreen"],
        )
        ignore = payload.get("ignore", current["screen_companion_ignore"])
        if not isinstance(ignore, str) or len(ignore) > 500 or any(ord(c) < 32 and c not in "\t\n\r" for c in ignore):
            return self.result(False, "隐私屏蔽关键词格式无效。")
        ignore = ignore.strip()
        live_watch_pace = payload.get("live_watch_pace", current["live_watch_pace"])
        if not isinstance(live_watch_pace, str) or live_watch_pace not in LIVE_WATCH_PACES:
            return self.result(False, "实时陪看节奏无效。")
        live_watch_allow_fullscreen = payload.get(
            "live_watch_allow_fullscreen",
            current["live_watch_allow_fullscreen"],
        )
        if not isinstance(live_watch_allow_fullscreen, bool):
            return self.result(False, "实时陪看全屏设置无效。")
        live_watch_max_frames = _parse_strict_int(
            payload.get("live_watch_max_frames", current["live_watch_max_frames"]),
            MIN_LIVE_WATCH_MAX_FRAMES, MAX_LIVE_WATCH_MAX_FRAMES,
        )
        if live_watch_max_frames is None:
            return self.result(False, f"每次发送关键帧数应为 {MIN_LIVE_WATCH_MAX_FRAMES}–{MAX_LIVE_WATCH_MAX_FRAMES} 的整数。")
        live_watch_buffer_seconds = _parse_strict_int(
            payload.get("live_watch_buffer_seconds", current["live_watch_buffer_seconds"]),
            MIN_LIVE_WATCH_BUFFER_SECONDS, MAX_LIVE_WATCH_BUFFER_SECONDS,
        )
        if live_watch_buffer_seconds is None:
            return self.result(False, f"本地画面回溯时长应为 {MIN_LIVE_WATCH_BUFFER_SECONDS}–{MAX_LIVE_WATCH_BUFFER_SECONDS} 秒的整数。")
        updates = {
            "screen_companion_enabled": enabled,
            "screen_companion_mode": mode,
            "screen_companion_memory_mode": memory_mode,
            "screen_companion_interval": interval,
            "screen_companion_style": style,
            "screen_companion_bubble_duration": bubble_duration,
            "screen_companion_random_interval": random_interval,
            "screen_companion_interval_min": interval_min,
            "screen_companion_interval_max": interval_max,
            "screen_companion_skip_fullscreen": skip_fullscreen,
            "screen_companion_ignore": ignore,
            "live_watch_pace": live_watch_pace,
            "live_watch_allow_fullscreen": live_watch_allow_fullscreen,
            "live_watch_max_frames": live_watch_max_frames,
            "live_watch_buffer_seconds": live_watch_buffer_seconds,
        }
        old = {key: self.settings.value(key) for key in updates}
        for key, value in updates.items():
            self.settings.setValue(key, value)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            for key, value in old.items():
                if value is None:
                    self.settings.remove(key)
                else:
                    self.settings.setValue(key, value)
            return self.result(False, "设置未能保存，请检查本地目录是否可写。")
        current = self.current()
        snap = json.dumps(current, ensure_ascii=False)
        self.screenCompanionChanged.emit(snap)
        self.changed.emit(snap)
        return self.result(True, "屏幕陪伴设置已保存并生效。", preferences=current)

    def notify_live_watch_changed(self, state: dict | None = None):
        resolved_state = self._live_watch_state() if state is None else self._live_watch_state(
            pace=state.get("pace") if isinstance(state, dict) else None,
            allow_fullscreen=state.get("allow_fullscreen") if isinstance(state, dict) else None,
        )
        if isinstance(state, dict):
            resolved_state.update({key: value for key, value in state.items() if key in resolved_state})
        payload = json.dumps(resolved_state, ensure_ascii=False)
        self.liveWatchChanged.emit(payload)
        self.changed.emit(self.snapshot())

    @Slot(str, result=str)
    def setOverlaySettings(self, payload_json: str):
        try:
            payload = json.loads(payload_json)
        except (TypeError, ValueError):
            return self.result(False, "浮层防误触设置无效。")
        if not isinstance(payload, dict):
            return self.result(False, "浮层防误触设置无效。")
        current = self.current()
        if "click_through" in payload:
            click_through = _parse_code_bool(payload["click_through"])
            if click_through is None:
                return self.result(False, "穿透锁定开关无效。")
        else:
            click_through = bool(current["overlay_click_through"])
        if "opacity" in payload:
            opacity = _parse_strict_int(payload["opacity"], MIN_OVERLAY_OPACITY, MAX_OVERLAY_OPACITY)
            if opacity is None:
                return self.result(
                    False,
                    f"浮层透明度应为 {MIN_OVERLAY_OPACITY}–{MAX_OVERLAY_OPACITY}% 之间的整数。",
                )
        else:
            opacity = int(current["overlay_opacity"])
        hotkey_changed = "hotkey" in payload
        if hotkey_changed:
            try:
                hotkey, _, _ = parse_overlay_hotkey(payload["hotkey"])
            except ValueError as error:
                return self.result(False, str(error))
        else:
            hotkey = str(current["overlay_toggle_hotkey"])

        if hotkey_changed and self.desktop is not None:
            setter = getattr(self.desktop, "set_overlay_hotkey", None)
            if callable(setter):
                ok, err = setter(hotkey, persist=False)
                if not ok:
                    return self.result(False, err or "全局快捷键注册失败，可能已被其他程序占用。")

        updates = {
            "overlay_click_through": click_through,
            "overlay_opacity": opacity,
            "overlay_toggle_hotkey": hotkey,
        }
        old = {key: self.settings.value(key) for key in updates}
        for key, value in updates.items():
            self.settings.setValue(key, value)
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            for key, value in old.items():
                if value is None:
                    self.settings.remove(key)
                else:
                    self.settings.setValue(key, value)
            self.settings.sync()
            if hotkey_changed and self.desktop is not None:
                setter = getattr(self.desktop, "set_overlay_hotkey", None)
                if callable(setter):
                    setter(str(current["overlay_toggle_hotkey"]), persist=False)
            return self.result(False, "设置未能保存，请检查本地目录是否可写。")

        if self.desktop is not None:
            set_ct = getattr(self.desktop, "set_overlay_click_through", None)
            if callable(set_ct):
                set_ct(click_through, persist=False)
            set_op = getattr(self.desktop, "set_overlay_opacity", None)
            if callable(set_op):
                set_op(opacity, persist=False)

        snap_dict = self.current()
        snap = json.dumps(snap_dict, ensure_ascii=False)
        self.changed.emit(snap)
        if hotkey_changed:
            msg = (
                f"已保存，全局穿透快捷键：{hotkey}。"
                if hotkey else "已清除全局穿透快捷键。"
            )
        else:
            msg = "浮层设置已保存并生效。"
        return self.result(True, msg, preferences=snap_dict)

    def sync_overlay_from_desktop(self, *, click_through: bool | None = None, opacity: int | None = None):
        changed = False
        if click_through is not None:
            self.settings.setValue("overlay_click_through", bool(click_through))
            changed = True
        if opacity is not None:
            clamped = max(MIN_OVERLAY_OPACITY, min(MAX_OVERLAY_OPACITY, int(opacity)))
            self.settings.setValue("overlay_opacity", clamped)
            changed = True
        if changed:
            self.settings.sync()
            self.changed.emit(self.snapshot())

    @Slot(str, result=str)
    def startLiveWatch(self, payload_json: str = "{}"):
        starter = getattr(self.desktop, "start_live_watch", None)
        if self.desktop is None or not callable(starter):
            return self.result(False, "桌面角色尚未启动，请启动桌面应用后开启实时陪看。")
        try:
            payload = json.loads(payload_json or "{}")
        except (TypeError, ValueError):
            return self.result(False, "实时陪看设置无效。")
        if not isinstance(payload, dict):
            return self.result(False, "实时陪看设置无效。")
        pace = payload.get("pace")
        if pace is not None and (not isinstance(pace, str) or pace not in LIVE_WATCH_PACES):
            return self.result(False, "实时陪看节奏无效。")
        scope = payload.get("scope", "screen")
        if not isinstance(scope, str) or scope not in {"screen", "window"}:
            return self.result(False, "实时陪看目标无效。")
        locked_hwnd = payload.get("locked_hwnd", 0)
        if isinstance(locked_hwnd, bool) or not isinstance(locked_hwnd, int) or locked_hwnd < 0:
            return self.result(False, "锁定窗口句柄无效。")
        allow_fullscreen = payload.get("allow_fullscreen")
        if allow_fullscreen is not None and not isinstance(allow_fullscreen, bool):
            return self.result(False, "实时陪看全屏设置无效。")
        try:
            started = bool(starter(
                pace=pace,
                scope=scope,
                locked_hwnd=locked_hwnd,
                locked_title=payload.get("locked_title", "") if isinstance(payload.get("locked_title", ""), str) else "",
                locked_process=payload.get("locked_process", "") if isinstance(payload.get("locked_process", ""), str) else "",
                allow_fullscreen=allow_fullscreen,
            ))
        except Exception:
            started = False
        if started:
            self.notify_live_watch_changed()
            return self.result(True, "已开启实时陪看，流萤会持续留意画面前后变化。")
        return self.result(False, "未能开启实时陪看（请先配置支持看图的模型，或检查锁定窗口是否有效）。")

    @Slot(result=str)
    def stopLiveWatch(self):
        stopper = getattr(self.desktop, "stop_live_watch", None)
        if self.desktop is None or not callable(stopper):
            return self.result(False, "桌面角色尚未启动。")
        try:
            stopper()
        except Exception:
            return self.result(False, "未能结束实时陪看。")
        self.notify_live_watch_changed()
        return self.result(True, "已结束实时陪看。")

    @Slot(result=str)
    def toggleLiveWatch(self):
        toggler = getattr(self.desktop, "toggle_live_watch", None)
        if self.desktop is None or not callable(toggler):
            return self.result(False, "桌面角色尚未启动。")
        try:
            active = bool(toggler())
        except Exception:
            return self.result(False, "实时陪看切换失败。")
        self.notify_live_watch_changed()
        return self.result(True, "已开启实时陪看，流萤会持续留意画面前后变化。" if active else "已结束实时陪看。")

    @Slot(bool, result=str)
    def setLiveWatchBarVisible(self, visible: bool):
        setter = getattr(self.desktop, "set_live_watch_bar_visible", None)
        if not callable(setter):
            return self.result(False, "桌面角色尚未启动。")
        setter(visible)
        return self.result(True, "已显示陪看提示条。" if visible else "已隐藏陪看提示条。")

    @Slot()
    def openReminders(self):
        self.remindersRequested.emit()

    @Slot(bool, result=str)
    def setLiveWatchPaused(self, paused: bool):
        setter = getattr(self.desktop, "set_live_watch_paused", None)
        if self.desktop is None or not callable(setter):
            return self.result(False, "桌面角色尚未启动。")
        try:
            setter(bool(paused))
        except Exception:
            return self.result(False, "实时陪看暂停状态切换失败。")
        self.notify_live_watch_changed()
        return self.result(True, "已暂停实时陪看。" if paused else "已继续实时陪看。")

    @Slot(result=str)
    def listWatchableWindows(self):
        lister = getattr(self.desktop, "list_watchable_windows", None)
        if self.desktop is None or not callable(lister):
            return json.dumps({"ok": False, "windows": [], "message": "桌面角色尚未启动。"}, ensure_ascii=False)
        try:
            windows = lister()
        except Exception:
            windows = []
        if not isinstance(windows, list):
            windows = []
        return json.dumps({"ok": True, "windows": windows}, ensure_ascii=False)

    @Slot(result=str)
    def liveWatchState(self):
        return json.dumps({"ok": True, "state": self._live_watch_state()}, ensure_ascii=False)

    @Slot(result=str)
    def triggerScreenCompanionNow(self):
        if self.desktop is None:
            return self.result(False, "桌面角色尚未启动，请启动桌面应用后体验。")
        started = bool(self.desktop.trigger_screen_companion_now())
        if started:
            return self.result(True, "流萤正在看你的屏幕，马上在桌面气泡里回复你…")
        return self.result(False, "当前未能触发看屏互动（可能正在处理或命中隐私窗口）。")

    def desktop_result(self):
        if self.desktop.settings.status() != QSettings.Status.NoError:
            return self.result(False, "当前已生效，但未能保存桌面角色设置。")
        self.changed.emit(self.snapshot())
        return self.result(True, "已保存并生效。")

    @Slot(result=str)
    def openDataFolder(self):
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root.resolve())))
        return self.result(opened, "已打开数据目录。" if opened else "无法打开数据目录。")

    def result(self, ok, message, *, preferences=None):
        return json.dumps({
            "ok": ok,
            "message": message,
            "preferences": self.current() if preferences is None else preferences,
        }, ensure_ascii=False)
