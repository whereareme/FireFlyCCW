"""Independent lightweight QtWebEngine browser window with AI takeover UX."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import sys

from PySide6.QtCore import (
    QEvent, QPoint, QPointF, QPropertyAnimation, QRectF, QSignalBlocker, QSize, Qt, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QAction, QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPainterPath,
    QPen, QPixmap, QShortcut,
)
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineProfileBuilder,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from fireflyccw.browser.security import BrowserSecurityError, normalize_user_input_to_url
from .translation import PAGE_BLOCKS_JS, TranslationPanel, page_batches
from .video import MediaEngine, MediaView

logger = logging.getLogger(__name__)

_QTWEBENGINE_UA_RE = re.compile(r"\s*QtWebEngine/[^\s]+")
_START_PAGE_URL = "about:blank"


def media_url(url: str) -> bool:
    if sys.platform != "win32":
        return False
    host = QUrl(url).host().lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in
               ("douyin.com", "bilibili.com", "b23.tv", "kuaishou.com", "youtube.com", "youtu.be"))

_START_HTML_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>新标签页</title>
<style id="firefly-theme">__THEME__</style>
<style>
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; color: var(--fg); position: relative;
    font: 14px "Segoe UI", "Microsoft YaHei UI", sans-serif;
    display: grid; grid-template-rows: 1fr auto; text-align: center;
    background:
      radial-gradient(ellipse at 28% 0%, var(--glow), transparent 56%),
      radial-gradient(ellipse at 95% 60%, var(--iris), transparent 58%),
      radial-gradient(ellipse at 4% 100%, var(--glow), transparent 44%), var(--bg);
  }
  .horizon { position: absolute; bottom: 0; width: 100%; height: 34%; pointer-events: none; }
  main { position: relative; place-self: center; width: min(720px, 94vw); padding: 36px 0; }
  .badge, a, footer, footer span, form, button { display: flex; align-items: center; justify-content: center; }
  .badge { width: fit-content; margin: auto; gap: 7px; padding: 6px 14px; color: var(--accent);
    background: var(--tint); border: 1px solid var(--ring); border-radius: 20px; font-size: 13px; font-weight: 600; }
  h1 { font-size: clamp(30px, 4vw, 42px); letter-spacing: .04em; line-height: 1.35;
    margin: 18px 0 32px; font-weight: 600; text-indent: .4em; }
  h1 span { color: var(--accent); }
  form { margin: auto; width: min(640px, 100%); border: 1px solid var(--border);
    padding: 8px 9px 8px 21px; gap: 14px; border-radius: 34px; background: var(--surface);
    color: var(--muted); box-shadow: 0 12px 38px var(--shade), 0 2px 5px var(--shade);
    transition: border-color .18s, box-shadow .18s; }
  form:focus-within { border-color: var(--accent); box-shadow: 0 0 0 4px var(--tint), 0 12px 38px var(--shade); }
  input { flex: 1; min-width: 0; background: none; color: var(--fg); border: 0; outline: none;
    font: inherit; font-size: 16px; caret-color: var(--accent); }
  input::placeholder { color: var(--muted); }
  button { cursor: pointer; color: var(--ink); background: var(--accent); border-radius: 50%;
    width: 42px; height: 42px; border: none; transition: transform .18s; }
  button:hover { transform: scale(1.06); }
  svg { width: 20px; height: 20px; stroke: currentColor; stroke-width: 1.8;
    fill: none; stroke-linejoin: round; stroke-linecap: round; }
  nav { display: flex; flex-wrap: wrap; justify-content: center; gap: 10px; margin-top: 24px; }
  a { padding: 9px 10px; gap: 6px; text-decoration: none; font-size: 13px; font-weight: 500;
    color: var(--fg); border: 1px solid var(--border); background: var(--glass); border-radius: 28px;
    transition: transform .18s, background .18s, border-color .18s, box-shadow .18s; }
  a svg { width: 16px; height: 16px; color: var(--accent); }
  a:hover, a:focus-visible { transform: translateY(-3px); border-color: var(--ring);
    background: var(--surface); box-shadow: 0 6px 14px var(--shade); }
  footer { position: relative; color: var(--muted); gap: 10px; padding: 0 0 30px; font-size: 12px; }
  footer span { gap: 6px; padding: 5px 10px; border-radius: 16px; background: var(--glass); }
  footer svg { width: 14px; height: 14px; }
  @media (max-width: 700px) {
    nav { gap: 7px; } a { padding: 8px 10px; gap: 5px; }
  }
  @media (max-height: 450px) {
    main { padding: 14px 0; } h1 { margin: 8px 0 16px; } nav { margin-top: 14px; }
    footer { padding-bottom: 10px; }
  }
</style>
</head>
<body>
  <svg class="horizon" viewBox="0 0 1200 220" preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <linearGradient id="fade" x2="0" y2="1">
        <stop stop-color="var(--accent)" stop-opacity=".09"/>
        <stop offset="1" stop-color="var(--accent)" stop-opacity="0"/>
      </linearGradient>
    </defs>
    <g fill="url(#fade)" stroke="var(--accent)" stroke-opacity=".14" stroke-width="1">
      <path d="M-10 36Q280 174 650 130T1210 12V230H-10Z"/>
      <path d="M-10 115C370 -40 740 290 1210 74V230H-10Z"/>
    </g>
  </svg>
  <main>
    <div class="badge">✦ FireFly 轻量浏览器</div>
    <h1>今天想探索什么<span>？</span></h1>
    <form role="search" action="https://www.bing.com/search">
      <svg viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="7.5"/><path d="m16 16 5 5"/></svg>
      <input name="q" aria-label="搜索或输入网址" placeholder="搜索或输入网址" autocomplete="off" required>
      <button aria-label="前往"><svg viewBox="0 0 24 24"><path d="M4 12h16m-7-7 7 7-7 7"/></svg></button>
    </form>
    <nav aria-label="快捷访问">
      <a href="https://www.bing.com/"><svg viewBox="0 0 24 24"><path d="M6 3v15l4 3 10-7-9-4 2 4-3 2V5Z"/></svg>Bing</a>
      <a href="https://github.com/"><svg viewBox="0 0 24 24"><path d="M9 21v-4C3 16 2 10 5 7l-.2-4 4 2q3-1 6 0l4-2-.2 4C22 10 21 16 15 17v4M9 19c-5 2-4-3-7-3"/></svg>GitHub</a>
      <a href="https://arxiv.org/"><svg viewBox="0 0 24 24"><path d="M5 3l14 18M5 21 19 3M3 6l5 6-5 6"/></svg>arXiv</a>
      <a href="https://scholar.google.com/"><svg viewBox="0 0 24 24"><path d="m2 9 10-5 10 5-10 5ZM6 11v6q6 5 12 0v-6m4-2v7"/></svg>Google Scholar</a>
      <a href="https://www.cnki.net/"><svg viewBox="0 0 24 24"><path d="M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14"/></svg>知网</a>
      <a href="https://www.bilibili.com/"><svg viewBox="0 0 24 24"><rect x="2" y="6" width="20" height="14" rx="4"/><path d="m7 2 4 4m6-4-4 4m-5 5v4m8-4v4"/></svg>Bilibili</a>
      <a href="https://www.douyin.com/?recommend=1"><svg viewBox="0 0 24 24"><path d="M14 3v13a5 5 0 1 1-5-5M14 3q1 6 7 6"/></svg>抖音</a>
    </nav>
  </main>
  <footer>
    <span>✦ AI 独立标签</span> ·
    <span><svg viewBox="0 0 24 24"><path d="M3 8h17l-4-4M21 16H4l4 4"/></svg>一键人机接管</span> ·
    <span><svg viewBox="0 0 24 24"><rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4v3"/></svg>本地独立登录态</span>
  </footer>
  <script>
    document.querySelector('form').addEventListener('submit', event => {
      event.preventDefault();
      const text = event.target.elements.q.value.trim();
      if (!text) return;
      let target = 'https://www.bing.com/search?q=' + encodeURIComponent(text);
      if (/^https?:\/\//i.test(text)) target = text;
      else if (/^(localhost|127\.0\.0\.1)([:/?#]|$)/i.test(text)) target = 'http://' + text;
      else if (/^[^\s/:?#]+\.[^\s/:?#]+(:\d+)?([/?#]\S*)?$/.test(text)) target = 'https://' + text;
      window.location.href = target;
    });
  </script>
</body>
</html>
"""


def _clean_user_agent(raw_ua: str) -> str:
    cleaned = _QTWEBENGINE_UA_RE.sub("", str(raw_ua or "")).strip()
    return cleaned or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
    )


# bg, elevated, surface, foreground, muted, accent, secondary glow
_BROWSER_THEMES = {
    "classic": {
        "dark": ("#0b0f17", "#101622", "#161f2e", "#f1f5f4", "#92a29f", "#5ce5c2", "#9aa7ef"),
        "light": ("#f9f7f2", "#f2eee6", "#ffffff", "#171d1b", "#68756d", "#148468", "#d899b9"),
    },
    "spring": {
        "dark": ("#12151b", "#181d24", "#1f252e", "#f5f1ee", "#9ca3a1", "#f2a2bc", "#92e6bd"),
        "light": ("#f6faf4", "#edf4ea", "#fffdf9", "#20262a", "#6e7b79", "#c8557c", "#75c696"),
    },
    "afterflare": {
        "dark": ("#080d1a", "#0e162a", "#14203b", "#edf7ff", "#8196b2", "#6ee7f8", "#8285ff"),
        "light": ("#f2f7fc", "#e7f0f9", "#ffffff", "#132033", "#657994", "#1977b8", "#8f9cf6"),
    },
    "sam": {
        "dark": ("#090b0f", "#10141c", "#161c26", "#edf3f7", "#82909d", "#48f5b8", "#589cdf"),
        "light": ("#f1f4f8", "#e6ebf1", "#fafcfe", "#151c24", "#617080", "#137e5e", "#76a6d7"),
    },
}


def _browser_palette(prefs: dict | None) -> dict[str, str]:
    from fireflyccw.preferences import _active_palette

    prefs = prefs or {}
    dark = prefs.get("theme") != "light"
    name = prefs.get("firefly_theme", "classic")
    theme = _BROWSER_THEMES.get(name, _BROWSER_THEMES["classic"])
    bg, elevated, surface, fg, muted, accent, iris = theme["dark" if dark else "light"]
    palette = _active_palette({**prefs, "theme": "dark" if dark else "light"})
    custom = QColor(palette["accent"])
    if custom.isValid():
        accent = custom.name()

    def blend(base: str, tint: str, amount: float) -> str:
        rgb = zip(QColor(base).getRgb()[:3], QColor(tint).getRgb()[:3])
        return QColor(*(round(a + (b - a) * amount) for a, b in rgb)).name()

    background = QColor(palette["bg"])
    if background.isValid():
        bg = background.name()
        tint = "#ffffff" if dark else "#000000"
        elevated = blend(bg, tint, .08 if dark else .04)
        surface = blend(bg, tint, .14 if dark else .10)

    r, g, b, _ = QColor(accent).getRgb()
    return {
        "theme": name if name in _BROWSER_THEMES else "classic",
        "dark": "1" if dark else "0",
        "bg": bg, "bg_elevated": elevated, "surface": surface, "fg": fg, "muted": muted,
        "accent": accent, "iris": iris,
        "ink": "#081825" if (r * 299 + g * 587 + b * 114) > 150000 else "#ffffff",
        "surface_alt": blend(surface, elevated, .65),
        "border": blend(surface, fg, .12),
        "hover": blend(elevated, fg, .08),
        "disabled": blend(surface, muted, .58),
        "accent_bg": blend(surface, accent, .15 if dark else .10),
        "accent_hover": blend(accent, fg, .13),
        "amber_bg": blend(surface, "#f8b544", .14),
        "amber_fg": "#ffd18c" if dark else "#854c0b",
    }


def _icon_pixmap(name: str, color: str, size: int) -> QPixmap:
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 24, size / 24)
        pen = QPen(QColor(color), 2 if size <= 14 else 1.85)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        def line(*points: tuple[float, float]) -> None:
            path = QPainterPath(QPointF(*points[0]))
            for point in points[1:]:
                path.lineTo(*point)
            painter.drawPath(path)

        if name in ("back", "forward"):
            if name == "forward":
                painter.translate(24, 0)
                painter.scale(-1, 1)
            line((20, 12), (4, 12))
            line((11, 5), (4, 12), (11, 19))
        elif name == "reload":
            painter.drawArc(QRectF(3.5, 3.5, 17, 17), 45 * 16, 289 * 16)
            line((19, 2.5), (19, 7.5), (14, 7.5))
        elif name in ("close", "stop"):
            line((6, 6), (18, 18))
            line((18, 6), (6, 18))
        elif name == "plus":
            line((12, 4), (12, 20))
            line((4, 12), (20, 12))
        elif name in ("play", "next", "previous"):
            if name == "previous":
                painter.translate(24, 0)
                painter.scale(-1, 1)
            line((6, 5), (17, 12), (6, 19), (6, 5))
            if name != "play":
                line((19, 5), (19, 19))
        elif name == "pause":
            line((8, 5), (8, 19))
            line((16, 5), (16, 19))
        elif name == "pin":
            painter.translate(12, 12)
            painter.rotate(40)
            painter.translate(-12, -12)
            line((6, 3), (18, 3))
            line((8, 3), (8, 10), (5, 13), (5, 14), (19, 14), (19, 13), (16, 10), (16, 3))
            line((12, 14), (12, 22))
        elif name == "external":
            line((10, 5), (4, 5), (4, 20), (19, 20), (19, 14))
            line((14, 4), (20, 4), (20, 10))
            line((20, 4), (10, 14))
        elif name == "more":
            painter.setBrush(QColor(color))
            painter.setPen(Qt.PenStyle.NoPen)
            for x in (4.5, 12, 19.5):
                painter.drawEllipse(QPointF(x, 12), 1.9, 1.9)
        elif name == "lock":
            painter.drawRoundedRect(QRectF(5, 10, 14, 11), 2, 2)
            painter.drawArc(QRectF(8, 3, 8, 9), 0, 180 * 16)
            for x in (8, 16):
                line((x, 7.5), (x, 10))
            line((12, 14), (12, 17))
        elif name == "globe":
            painter.drawEllipse(QRectF(2.5, 2.5, 19, 19))
            painter.drawEllipse(QRectF(8, 2.5, 8, 19))
            line((3, 12), (21, 12))
        elif name == "sparkle":
            path = QPainterPath(QPointF(12, 0))
            for x, y in ((24, 12), (12, 24), (0, 12), (12, 0)):
                path.quadTo(12, 12, x, y)
            painter.fillPath(path, QColor(color))
    return pixmap


class _TabBar(QTabBar):
    def tabSizeHint(self, index: int) -> QSize:
        size = super().tabSizeHint(index)
        return QSize(max(170, min(220, size.width())), 34)

    def minimumTabSizeHint(self, index: int) -> QSize:
        return QSize(110, 34)


class _AddressEdit(QLineEdit):
    _select_on_release = False

    def focusInEvent(self, event) -> None:
        self._select_on_release = event.reason() == Qt.FocusReason.MouseFocusReason
        super().focusInEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if self._select_on_release and event.button() == Qt.MouseButton.LeftButton and not self.hasSelectedText():
            self.selectAll()
        self._select_on_release = False


@dataclass
class BrowserTabRecord:
    tab_id: str
    owner: str  # "user" | "ai"
    view: QWebEngineView | MediaView
    page: "_BrowserPage | MediaView"
    title: str = "新标签页"
    url: str = ""
    loading: bool = False
    profile_key: str = ""
    badge: str = ""
    closed: bool = False
    media: bool = False
    has_media_draft: bool = False
    opener_tab_id: str = ""

    @property
    def is_task(self) -> bool:
        return bool(self.profile_key and self.owner == "ai")

    @property
    def media_storage(self) -> Path | None:
        storage = getattr(self.view, "storage", None) if self.media else None
        return Path(storage) if storage else None


class _BrowserPage(QWebEnginePage):
    """QWebEnginePage that keeps popups inside the same lightweight browser window."""

    def __init__(self, profile: QWebEngineProfile, owner_window: "FireflyBrowserWindow", tab_owner: str, parent=None):
        super().__init__(profile, parent)
        self._owner_window = owner_window
        self._tab_owner = tab_owner
        self._pending_files: list[str] | None = None
        settings = self.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)

    def acceptNavigationRequest(self, url: QUrl, kind, is_main_frame: bool) -> bool:
        scheme = (url.scheme() or "").lower()
        if is_main_frame and scheme in ("http", "https") and media_url(url.toString()):
            opener = next((r for r in self._owner_window.list_tabs() if r.page is self), None)
            if opener and not opener.profile_key and opener.owner == "user":
                QTimer.singleShot(0, self._owner_window, lambda: self._owner_window.open_media(url.toString()))
                return False
        if scheme in ("http", "https", "about"):
            return True
        if not is_main_frame and scheme in ("blob", "data"):
            return True
        if scheme == "data" and is_main_frame and url.toString().startswith("data:text/html"):
            return True
        return False

    def set_pending_upload_files(self, files: list[str] | None) -> None:
        self._pending_files = list(files) if files is not None else None

    def chooseFiles(self, mode, oldFiles, acceptedMimeTypes):
        if self._pending_files is not None:
            files, self._pending_files = self._pending_files, None
            return files
        return super().chooseFiles(mode, oldFiles, acceptedMimeTypes)

    def createWindow(self, kind):
        opener = next((tab for tab in self._owner_window.list_tabs() if tab.page is self), None)
        if opener is None or opener.closed:
            return None
        record = self._owner_window.create_tab(
            owner=self._tab_owner,
            opener_tab_id=opener.tab_id,
            activate=(self._tab_owner == "user"),
            load_start_page=False,
            profile_key=opener.profile_key,
            storage_root=Path(self.profile().persistentStoragePath()).parent if opener.profile_key else None,
            badge=opener.badge,
        )
        return record.page


class FireflyBrowserWindow(QMainWindow):
    """Independent, lightweight multi-tab Chromium browser window."""

    takeoverRequested = Signal()
    resumeAiRequested = Signal()
    cancelAiRequested = Signal()
    clearDataRequested = Signal()
    stateChanged = Signal()

    def __init__(self, *, data_root: Path, prefs: dict | None = None, parent=None, douyin_profile=None,
                 video_runtime=None):
        super().__init__(parent)
        self._douyin_profile = douyin_profile
        self._data_root = Path(data_root)
        self._prefs = dict(prefs or {})
        self._palette = _browser_palette(self._prefs)
        self._dwm_titlebar: tuple[int, bool] | None = None
        self._shutting_down = False
        self._silent_shown = False
        self._always_on_top = False
        self._tab_seq = 0
        self._tabs: dict[str, BrowserTabRecord] = {}
        self._progress: dict[str, int] = {}
        self._banner_mode = "idle"  # "idle" | "ai_working" | "takeover"
        self._banner_text = ""
        self._translation_request = 0
        self._translation_retry = None
        self._selection_request = 0

        self.setWindowTitle("FireFly 浏览器")
        self.resize(1120, 740)
        self.setMinimumSize(640, 440)
        icon_path = Path(__file__).resolve().parent.parent / "conversation" / "web" / "assets" / "firefly_avatar.ico"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))

        self._profile = self._create_profile()
        self.media_engine = MediaEngine(self._data_root, self, video_runtime)
        self._extra_profiles: dict[str, QWebEngineProfile] = {}
        self._profile_roots: dict[str, Path] = {}
        self._build_ui()
        self.apply_theme(self._prefs)

        self._freeze_timer = QTimer(self)
        self._freeze_timer.setSingleShot(True)
        self._freeze_timer.timeout.connect(self._freeze_idle_tabs)

    @staticmethod
    def _configure_storage(profile: QWebEngineProfile | QWebEngineProfileBuilder, profile_root: Path) -> None:
        storage_dir = profile_root / "storage"
        cache_dir = profile_root / "cache"
        storage_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        profile.setPersistentStoragePath(str(storage_dir))
        profile.setCachePath(str(cache_dir))
        profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.DiskHttpCache)
        profile.setHttpCacheMaximumSize(64 * 1024 * 1024)
        profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies)

    def _configure_profile(self, profile: QWebEngineProfile) -> None:
        profile.setSpellCheckEnabled(False)
        profile.setHttpUserAgent(_clean_user_agent(profile.httpUserAgent()))
        profile.downloadRequested.connect(self._handle_download)

    def _create_profile(self) -> QWebEngineProfile:
        profile_root = self._data_root / "browser-profile"
        builder = QWebEngineProfileBuilder()
        self._configure_storage(builder, profile_root)
        profile = builder.createProfile("firefly-browser", self)
        if profile is None:
            raise RuntimeError(f"无法打开浏览器配置目录：{profile_root / 'storage'}")
        self._configure_profile(profile)
        return profile

    def get_or_create_profile(self, profile_key: str, storage_root: Path) -> QWebEngineProfile:
        if not profile_key:
            return self._profile
        profile = self._extra_profiles.get(profile_key)
        if profile is not None and isValid(profile):
            return profile
        root = Path(storage_root)
        profile = QWebEngineProfile(profile_key, self)
        self._configure_storage(profile, root)
        self._configure_profile(profile)
        self._extra_profiles[profile_key] = profile
        self._profile_roots[profile_key] = root
        return profile

    def _handle_download(self, item) -> None:
        folder = self.media_engine.download_folder
        managed = folder and any(tab.page is item.page() and tab.owner == "ai" for tab in self._tabs.values())
        downloads_dir = Path(folder) if managed else Path.home() / "Downloads"
        if managed and (not downloads_dir.is_dir() or downloads_dir.resolve() != downloads_dir):
            item.cancel()
            self._show_toast("下载文件夹已不可用，请重新选择。")
            return
        if not downloads_dir.is_dir():
            downloads_dir = self._data_root / "browser-downloads"
            downloads_dir.mkdir(parents=True, exist_ok=True)
        try:
            item.setDownloadDirectory(str(downloads_dir))
            if managed:
                name = Path(item.downloadFileName()).name
                if not name or ":" in name or Path(name).is_reserved():
                    name = "下载文件"
                candidate = downloads_dir / name
                index = 1
                while candidate.exists() or candidate.is_symlink():
                    candidate = downloads_dir / f"{Path(name).stem} ({index}){Path(name).suffix}"
                    index += 1
                item.setDownloadFileName(candidate.name)
            item.accept()
            name = item.downloadFileName() or "文件"
            self._show_toast(f"正在下载：{name} → {downloads_dir}")
        except Exception:
            logger.debug("Browser download request failed", exc_info=True)

    def _build_ui(self) -> None:
        root = QWidget(self)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.setCentralWidget(root)
        strip = QFrame(root)
        strip.setObjectName("browserTabStrip")
        strip.setFixedHeight(40)
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(10, 6, 10, 0)
        strip_layout.setSpacing(4)
        self.tabs = _TabBar(strip)
        self.tabs.setDocumentMode(True)
        self.tabs.setDrawBase(False)
        self.tabs.setTabsClosable(False)
        self.tabs.setMovable(True)
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setIconSize(QSize(16, 16))
        self.tabs.currentChanged.connect(self._on_current_tab_changed)
        self.tabs.tabMoved.connect(lambda: self.stateChanged.emit())
        strip_layout.addWidget(self.tabs)
        self.new_tab_btn = self._tool_button(strip, "新建标签页 (Ctrl+T)", self._new_tab, 28)
        self.new_tab_btn.setObjectName("browserNewTabBtn")
        strip_layout.addWidget(self.new_tab_btn)
        strip_layout.addStretch()
        layout.addWidget(strip)

        nav = QFrame(root)
        nav.setObjectName("browserNavBar")
        nav.setFixedHeight(46)
        nav_layout = QHBoxLayout(nav)
        nav_layout.setContentsMargins(10, 5, 10, 5)
        nav_layout.setSpacing(4)
        self.back_btn = self._tool_button(nav, "后退 (Alt+Left)", self._go_back)
        self.forward_btn = self._tool_button(nav, "前进 (Alt+Right)", self._go_forward)
        self.reload_btn = self._tool_button(nav, "刷新 (Ctrl+R)", self._reload_or_stop)
        nav_layout.addWidget(self.back_btn)
        nav_layout.addWidget(self.forward_btn)
        nav_layout.addWidget(self.reload_btn)
        nav_layout.addSpacing(4)

        self.omnibox = QFrame(nav)
        self.omnibox.setObjectName("browserOmnibox")
        self.omnibox.setFixedHeight(34)
        box = QHBoxLayout(self.omnibox)
        box.setContentsMargins(12, 0, 6, 0)
        box.setSpacing(8)
        self._site_icon = QLabel(self.omnibox)
        self._site_icon.setFixedSize(16, 16)
        self.url_edit = _AddressEdit(self.omnibox)
        self.url_edit.setObjectName("browserUrlInput")
        self.url_edit.setPlaceholderText("搜索或输入网址")
        self.url_edit.returnPressed.connect(self._navigate_from_bar)
        self.url_edit.installEventFilter(self)
        self._clear_btn = self._tool_button(self.omnibox, "清空地址栏", self.url_edit.clear, 20)
        self._clear_btn.hide()
        self.url_edit.textChanged.connect(self._sync_address_edit)
        box.addWidget(self._site_icon)
        box.addWidget(self.url_edit, 1)
        box.addWidget(self._clear_btn)
        nav_layout.addWidget(self.omnibox, 1)
        nav_layout.addSpacing(4)

        self.media_buttons = {}
        for key, label in (("previous", "上一条"), ("play", "播放"), ("next", "下一条")):
            button = self._tool_button(nav, label, lambda _, k=key: self._media_control(k))
            self.media_buttons[key] = button
            nav_layout.addWidget(button)

        self.pin_btn = self._tool_button(nav, "窗口置顶")
        self.pin_btn.setCheckable(True)
        self.pin_btn.toggled.connect(self.set_always_on_top)
        self.external_btn = self._tool_button(nav, "在系统默认浏览器中打开", self._open_current_in_system_browser)
        self.more_btn = self._tool_button(nav, "浏览器选项")
        self.more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.more_btn)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        act_new = QAction("新建标签页\tCtrl+T", menu)
        act_new.triggered.connect(self._new_tab)
        act_clear = QAction("清理缓存与 Cookie（重置登录态）", menu)
        act_clear.triggered.connect(self._confirm_clear_data)
        menu.addAction(act_new)
        if sys.platform == "win32":
            menu.addAction("用视频内核打开当前页", self._open_video)
            menu.addAction("打开抖音推荐", lambda: self.open_media("https://www.douyin.com/?recommend=1"))
        menu.addSeparator()
        menu.addAction(act_clear)
        self.more_btn.setMenu(menu)
        self.translate_btn = self._tool_button(nav, "翻译当前页面，再次点击关闭", self._toggle_translation, 46)
        self.translate_btn.setFixedHeight(30)
        self.translate_btn.setText("译")
        self.translate_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.translate_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.translate_menu = QMenu(self.translate_btn)
        self.translate_menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        translate_selection = QAction("翻译选中文本", self.translate_menu)
        translate_selection.triggered.connect(self._translate_selection)
        translate_page = QAction("一键翻译当前页面", self.translate_menu)
        translate_page.triggered.connect(self._translate_page)
        restore_page = QAction("关闭翻译，恢复原文", self.translate_menu)
        restore_page.triggered.connect(self._restore_translation)
        self.translate_menu.addAction(translate_selection)
        self.translate_menu.addAction(translate_page)
        self.translate_menu.addAction(restore_page)
        self.translate_btn.setMenu(self.translate_menu)
        nav_layout.addWidget(self.pin_btn)
        nav_layout.addWidget(self.external_btn)
        nav_layout.addWidget(self.translate_btn)
        nav_layout.addWidget(self.more_btn)
        layout.addWidget(nav)

        self.progress = QProgressBar(root)
        self.progress.setFixedHeight(2)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        policy = self.progress.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.progress.setSizePolicy(policy)
        self.progress.hide()
        self._progress_animation = QPropertyAnimation(self.progress, b"value", self)
        self._progress_animation.setDuration(125)
        layout.addWidget(self.progress)

        self.banner = QFrame(root)
        self.banner.setObjectName("browserTakeoverBanner")
        self.banner.hide()
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(14, 8, 14, 8)
        banner_layout.setSpacing(8)
        self.banner_label = QLabel(self.banner)
        self.banner_label.setTextFormat(Qt.TextFormat.PlainText)
        self.banner_label.setWordWrap(True)
        banner_layout.addWidget(self.banner_label, 1)
        self.takeover_btn = QPushButton("我来接管", self.banner)
        self.resume_btn = QPushButton("交回 AI 继续", self.banner)
        self.cancel_ai_btn = QPushButton("中止操作", self.banner)
        for button, signal in ((self.takeover_btn, self.takeoverRequested),
                               (self.resume_btn, self.resumeAiRequested),
                               (self.cancel_ai_btn, self.cancelAiRequested)):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(28)
            button.clicked.connect(signal.emit)
            banner_layout.addWidget(button)
        self.cancel_ai_btn.setObjectName("browserBannerSecondaryBtn")
        layout.addWidget(self.banner)

        self.stack = QStackedWidget(root)
        self.stack.setFrameShape(QFrame.Shape.NoFrame)
        content = QHBoxLayout()
        content.setSpacing(0)
        content.addWidget(self.stack, 1)
        self.translation_panel = TranslationPanel(root)
        self.translation_panel.dismissed.connect(self._restore_translation)
        self.translation_panel.retry.connect(self._retry_translation)
        content.addWidget(self.translation_panel)
        layout.addLayout(content, 1)
        self.toast = QLabel(root)
        self.toast.setObjectName("browserToast")
        self.toast.setTextFormat(Qt.TextFormat.PlainText)
        self.toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.toast.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)

        self._dismiss_shortcut = QShortcut(QKeySequence("Esc"), self, self._dismiss_translation)
        self._dismiss_shortcut.setEnabled(False)

        self.selection_panel = QFrame(root)
        self.selection_panel.setObjectName("browserSelectionPanel")
        self.selection_panel.hide()
        selection_layout = QVBoxLayout(self.selection_panel)
        selection_layout.setContentsMargins(9, 7, 9, 7)
        selection_layout.setSpacing(5)
        selection_buttons = QHBoxLayout()
        for label, action in (("翻译", "translate"), ("上下文翻译", "context"), ("语境解释", "explain")):
            button = QPushButton(label, self.selection_panel)
            button.setProperty("browserSelectionAction", action)
            button.clicked.connect(lambda _=False, a=action: self._translate_selected_action(a))
            selection_buttons.addWidget(button)
        self.close_selection = self._tool_button(self.selection_panel, "关闭划词工具 (Esc)", self._hide_selection, 22)
        selection_buttons.addWidget(self.close_selection)
        selection_layout.addLayout(selection_buttons)
        self._browser_selection: dict = {}

        for key, callback in (
            ("Ctrl+T", self._new_tab), ("Ctrl+W", lambda: self._close_tab_at(self.tabs.currentIndex())),
            ("Ctrl+L", self._focus_address), ("Alt+D", self._focus_address),
            ("Ctrl+Shift+T", self._translate_selection),
            ("F5", self._reload), ("Ctrl+R", self._reload),
            ("Alt+Left", self._go_back), ("Alt+Right", self._go_forward),
        ):
            QShortcut(QKeySequence(key), self, callback)

    @staticmethod
    def _tool_button(parent: QWidget, tooltip: str, callback=None, size: int = 30) -> QToolButton:
        button = QToolButton(parent)
        button.setObjectName("browserToolBtn")
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.setFixedSize(size, size)
        button.setIconSize(QSize(14, 14) if size == 20 else QSize(18, 18))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if callback is not None:
            button.clicked.connect(callback)
        return button

    def _new_tab(self) -> None:
        self.create_tab(owner="user")
        self._focus_address()

    def _focus_address(self) -> None:
        self._release_page_keyboard()
        self.url_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.url_edit.selectAll()

    def _release_page_keyboard(self) -> None:
        rec = self.active_tab()
        if rec and rec.media:
            rec.view.set_keyboard_focus(False)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.url_edit and event.type() == QEvent.Type.MouseButtonPress:
            self._release_page_keyboard()
        if watched is self.url_edit and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.omnibox.setProperty("focused", event.type() == QEvent.Type.FocusIn)
            self.omnibox.style().polish(self.omnibox)
            self.omnibox.update()
            self._sync_address_edit()
        return super().eventFilter(watched, event)

    def _sync_address_edit(self) -> None:
        self._clear_btn.setVisible(self.url_edit.hasFocus() and bool(self.url_edit.text()))

    def _open_video(self):
        tab = self.active_tab()
        if tab and tab.url.startswith(("https://", "http://")):
            self.open_media(tab.url)
        else:
            self._show_toast("请先打开一个网页。")

    def _media_control(self, key):
        rec = self.active_tab()
        if rec and rec.media:
            if key == "play" and rec.view.state.get("playing"):
                key = "pause"
            rec.view.send(key)

    def _show_toast(self, text: str) -> None:
        self.toast.setText(text)
        self._position_toast()
        self.toast.raise_()
        self.toast.show()
        self._toast_timer.start(3500)

    def _position_toast(self) -> None:
        root = self.centralWidget()
        self.toast.setMaximumWidth(root.width() - 32)
        self.toast.adjustSize()
        self.toast.move(16, root.height() - self.toast.height() - 16)

    def _toggle_translation(self):
        if self.translation_panel.isHidden():
            self._translate_page()
        else:
            self._restore_translation()

    def _hide_selection(self):
        self._selection_request += 1
        self._browser_selection = {}
        self.selection_panel.hide()
        self._dismiss_shortcut.setEnabled(not self.translation_panel.isHidden())

    def _dismiss_translation(self):
        if not self.selection_panel.isHidden():
            self._hide_selection()
        else:
            self._restore_translation()

    def _restore_translation(self):
        self._translation_request += 1
        self._translation_retry = None
        self.translation_panel.hide()
        self._hide_selection()

    def _begin_translation(self, title, status):
        self._restore_translation()
        self.translation_panel.setFixedWidth(max(284, min(500, self.width() * 2 // 5)))
        self.translation_panel.begin(title, status)
        self._dismiss_shortcut.setEnabled(True)
        return self._translation_request

    def _current_translation(self, rec, request):
        return (isValid(self) and not self._shutting_down and not rec.closed
                and request == self._translation_request and self.active_tab() is rec)

    def _retry_translation(self):
        if retry := self._translation_retry:
            self.translation_panel.retry_button.hide()
            retry()


    def _position_selection_panel(self, rec, rect: dict) -> None:
        if rec is None:
            return
        root = self.centralWidget()
        self.selection_panel.adjustSize()
        view_pos = rec.view.mapTo(root, QPoint(int(rect.get("left", 0)), int(rect.get("top", 0))))
        x = max(8, min(root.width() - self.selection_panel.width() - 8,
                       view_pos.x() + int(rect.get("width", 0) / 2) - self.selection_panel.width() // 2))
        y = view_pos.y() - self.selection_panel.height() - 8
        if y < 8:
            y = view_pos.y() + int(rect.get("height", 0)) + 8
        self.selection_panel.move(x, max(8, min(root.height() - self.selection_panel.height() - 8, y)))
        self.selection_panel.raise_()

    @staticmethod
    def _selection_js() -> str:
        return """(() => {
          const s = window.getSelection(), text = s?.toString().trim() || '';
          if (!text || !s.rangeCount) return '{}';
          const range = s.getRangeAt(0), r = range.getBoundingClientRect();
          const el = range.startContainer.parentElement?.closest('p,li,td,section,article,div');
          const body = el?.innerText || '', start = Math.max(0, body.indexOf(text) - 260);
          return JSON.stringify({text,context:body.slice(start,start+text.length+520),title:document.title,
              left:r.left,top:r.top,width:r.width,height:r.height});
        })()"""

    def _browser_selection_changed(self, tab_id: str) -> None:
        rec = self._tabs.get(tab_id)
        if rec is None or rec.media or rec is not self.active_tab():
            return
        self._selection_request += 1
        request = self._selection_request
        rec.page.runJavaScript(self._selection_js(), lambda raw: self._on_browser_selection(rec, raw, request))

    def _on_browser_selection(self, rec, raw, request, *, translate=False) -> None:
        if (not isValid(self) or self._shutting_down or rec.closed or rec is not self.active_tab()
                or request != self._selection_request):
            return
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            data = None
        if not isinstance(data, dict) or not data.get("text"):
            self._hide_selection()
            if translate:
                self._show_toast("请先在网页中选中一段文字。")
            return
        self._browser_selection = data
        if translate:
            self._translate_selected_action("context")
            return
        self.selection_panel.show()
        self._dismiss_shortcut.setEnabled(True)
        self._position_selection_panel(rec, data)

    def _translate_selected_action(self, action: str) -> None:
        data = self._browser_selection
        rec = self.active_tab()
        text = str(data.get("text", "")).strip()
        if not text or rec is None:
            return
        if len(text) > 8000:
            self._show_toast("选文超过 8000 字，请缩短选区或使用整页翻译。")
            return
        title = {"context": "上下文翻译", "explain": "语境解释"}.get(action, "选文翻译")
        request = self._begin_translation(title, "正在处理选文…")
        self._translate_batches(rec, request, [text], data.get("title", ""),
                                context=data.get("context", "") if action != "translate" else "",
                                action="explain" if action == "explain" else "translate")

    def _translate_selection(self) -> None:
        rec = self.active_tab()
        if rec is None or rec.media:
            self._show_toast("当前视频页暂不支持划词翻译，请在网页标签中使用。")
            return
        self._selection_request += 1
        request = self._selection_request
        rec.page.runJavaScript(self._selection_js(),
                               lambda raw: self._on_browser_selection(rec, raw, request, translate=True))

    def _translate_page(self) -> None:
        rec = self.active_tab()
        if rec is None or rec.media:
            self._show_toast("当前视频页暂不支持整页翻译，请在网页标签中使用。")
            return
        request = self._begin_translation("网页翻译", "正在提取正文…")
        rec.page.runJavaScript(PAGE_BLOCKS_JS, lambda raw: self._on_page_for_translation(rec, request, raw))

    def _on_page_for_translation(self, rec, request, raw) -> None:
        if not self._current_translation(rec, request):
            return
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            data = None
        if not isinstance(data, dict) or not data.get("items"):
            self.translation_panel.status.setText("没有找到可翻译的正文。可以选中网页文字后再翻译。")
            self._translation_retry = self._translate_page
            self.translation_panel.retry_button.show()
            return
        batches = list(page_batches(data["items"]))
        self.translation_panel.headings.update(data.get("headings", ()))
        self._translate_batches(rec, request, batches, data.get("title", ""))

    def _translate_batches(self, rec, request, batches, title, *, context="", action="translate"):
        panel = self.translation_panel
        page = isinstance(batches[0], list)
        total = sum(map(len, batches)) if page else 1
        index = completed = 0

        def send():
            if not self._current_translation(rec, request):
                return
            panel.status.setText(f"正在翻译 · {completed} / {total} 段" if page else "正在处理选文…")
            controller = getattr(self, "_browser_controller", None)
            if controller is None:
                receive({"error": "翻译模型未就绪。"})
                return
            controller.translate_text(batches[index], receive, title=title, context=context, action=action)

        def receive(result):
            nonlocal index, completed
            if not self._current_translation(rec, request):
                return
            result = result if isinstance(result, dict) else {}
            blocks = result.get("blocks") if page else [{"source": batches[index], "translation": result.get("text")}]
            if not result.get("ok") or not blocks or not all(b.get("translation") for b in blocks):
                panel.status.setText(result.get("error") or "没有收到完整译文，请重试。")
                self._translation_retry = send
                panel.retry_button.show()
                return
            panel.append_blocks(blocks)
            completed += len(batches[index]) if page else 1
            index += 1
            if index < len(batches):
                QTimer.singleShot(0, send)
            else:
                self._translation_retry = None
                panel.status.setText(f"翻译完成 · 共 {total} 段" if page else "处理完成")

        send()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.toast.isVisible():
            self._position_toast()
        if not self.translation_panel.isHidden():
            self.translation_panel.setFixedWidth(max(284, min(500, self.width() * 2 // 5)))


    def _render_icons(self) -> None:
        p = self._palette
        self._icons = {}
        for name in ("back", "forward", "reload", "stop", "plus", "pin", "external", "more"):
            icon = QIcon(_icon_pixmap(name, p["fg"], 18))
            if name in ("back", "forward", "external", "reload"):
                icon.addPixmap(_icon_pixmap(name, p["disabled"], 18), QIcon.Mode.Disabled)
            self._icons[name] = icon
        self._icons["pin"].addPixmap(_icon_pixmap("pin", p["accent"], 18), QIcon.Mode.Normal, QIcon.State.On)
        self._icons["close"] = QIcon(_icon_pixmap("close", p["muted"], 14))
        self._icons["close"].addPixmap(_icon_pixmap("close", p["fg"], 14), QIcon.Mode.Active)
        self.close_selection.setIcon(self._icons["close"])
        self.translation_panel.close_button.setIcon(self._icons["close"])
        self.translation_panel.close_button.setIconSize(QSize(14, 14))
        self._icons["globe"] = QIcon(_icon_pixmap("globe", p["muted"], 16))
        self._icons["lock"] = QIcon(_icon_pixmap("lock", p["muted"], 16))
        self._icons["sparkle"] = QIcon(_icon_pixmap("sparkle", p["accent"], 16))
        for name in ("previous", "play", "pause", "next"):
            self._icons[name] = QIcon(_icon_pixmap(name, p["accent"], 18))
        self.back_btn.setIcon(self._icons["back"])
        self.forward_btn.setIcon(self._icons["forward"])
        self.new_tab_btn.setIcon(self._icons["plus"])
        self.pin_btn.setIcon(self._icons["pin"])
        self.external_btn.setIcon(self._icons["external"])
        self.more_btn.setIcon(self._icons["more"])
        self._clear_btn.setIcon(self._icons["close"])
        for index, rec in enumerate(self.list_tabs()):
            self.tabs.setTabIcon(index, self._icons["sparkle" if rec.owner == "ai" else "globe"])
            self.tabs.tabButton(index, QTabBar.ButtonPosition.RightSide).setIcon(self._icons["close"])
        self._sync_nav_buttons()

    def apply_theme(self, prefs: dict | None = None) -> None:
        if isinstance(prefs, dict):
            self._prefs = dict(prefs)
        p = _browser_palette(self._prefs)
        self._palette = p
        self.setStyleSheet(
            f"""
            QMainWindow {{ background: {p['bg']}; color: {p['fg']}; }}
            QTabBar, QLineEdit, QLabel, QPushButton, QMenu, QToolTip {{
                font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 13px;
            }}
            #browserTabStrip {{ background: {p['bg_elevated']}; border: none; }}
            QTabBar {{ background: transparent; border: none; }}
            QTabBar::tab {{
                background: transparent; color: {p['muted']}; border: none;
                border-top-left-radius: 10px; border-top-right-radius: 10px;
                padding: 0 9px 0 12px; margin-right: 2px;
                min-width: 110px; max-width: 220px;
            }}
            QTabBar::tab:!selected:hover {{ background: {p['hover']}; color: {p['fg']}; }}
            QTabBar::tab:selected {{ background: {p['surface']}; color: {p['fg']}; }}
            QTabBar::scroller {{ width: 48px; }}
            QTabBar::tear {{ width: 0; border: none; image: none; }}
            QTabBar QToolButton {{ background: {p['bg_elevated']}; color: {p['fg']}; border: none; }}
            QTabBar QToolButton:hover {{ background: {p['hover']}; }}
            #browserNavBar {{ background: {p['surface']}; border-bottom: 1px solid {p['border']}; }}
            #mediaStatus {{ color: {p['fg']}; font-size: 15px; padding: 14px; }}
            #mediaInstall, #mediaExternal {{
                padding: 9px 18px; border-radius: 14px; background: {p['surface']};
                color: {p['fg']}; border: 1px solid {p['border']};
            }}
            #mediaInstall {{ background: {p['accent']}; color: {p['ink']}; }}
            #mediaInstall:hover {{ background: {p['accent_hover']}; }}
            #mediaExternal:hover {{ background: {p['hover']}; }}
            #browserToolBtn, #browserNewTabBtn, #browserCloseBtn {{
                background: transparent; color: {p['fg']}; padding: 0; border: none; border-radius: 15px;
            }}
            #browserNewTabBtn {{ border-radius: 14px; }}
            #browserCloseBtn, #browserOmnibox #browserToolBtn {{ border-radius: 10px; }}
            #browserToolBtn:enabled:hover, #browserNewTabBtn:hover {{
                background: {p['hover']};
            }}
            #browserCloseBtn:hover {{ background: {p['border']}; }}
            #browserTranslationPanel {{
                background: {p['surface']}; color: {p['fg']}; border-left: 1px solid {p['border']};
            }}
            #browserTranslationTitle {{ color: {p['accent']}; font-size: 14px; font-weight: 600; }}
            #browserTranslationText {{ color: {p['fg']}; background: {p['surface']}; border: none;
                border-top: 1px solid {p['border']}; padding-top: 6px; font-family: "Microsoft YaHei UI"; }}
            #browserTranslationStatus {{ color: {p['muted']}; padding: 4px; }}
            #browserTranslationPanel QPushButton {{
                background: transparent; border: none; color: {p['fg']}; padding: 5px 6px; border-radius: 6px;
            }}
            #browserTranslationPanel QPushButton:hover {{ background: {p['hover']}; }}
            #browserTranslationPanel QPushButton:checked {{ background: {p['accent_bg']}; color: {p['accent']}; }}
            #browserTranslationPanel QPushButton:disabled {{ color: {p['disabled']}; }}
            #browserSelectionPanel {{
                background: {p['surface']}; color: {p['fg']}; border: 1px solid {p['border']};
                border-radius: 12px; min-width: 300px; max-width: 560px;
            }}
            #browserSelectionPanel QPushButton {{
                background: transparent; color: {p['fg']}; border: none; border-radius: 12px;
                padding: 4px 8px;
            }}
            #browserSelectionPanel QPushButton:hover {{ background: {p['hover']}; }}
            #browserSelectionPanel QPushButton[browserSelectionAction="translate"] {{ color: {p['accent']}; }}
            #browserToolBtn:checked, #browserToolBtn:pressed, #browserNewTabBtn:pressed,
            #browserCloseBtn:pressed {{ background: {p['accent_bg']}; }}
            QToolButton::menu-indicator {{ image: none; width: 0px; }}
            #browserOmnibox {{ background: {p['surface_alt']}; border: 1px solid {p['border']}; border-radius: 17px; }}
            #browserOmnibox[focused="true"] {{ background: {p['surface']}; border-color: {p['accent']}; }}
            #browserUrlInput {{
                background: transparent; color: {p['fg']}; border: none; padding: 0;
                selection-background-color: {p['accent']}; selection-color: {p['ink']};
                placeholder-text-color: {p['muted']};
            }}
            QProgressBar {{ background: transparent; border: none; }}
            QProgressBar::chunk {{ background: {p['accent']}; }}
            #browserTakeoverBanner QPushButton {{
                background: {p['accent']}; color: {p['ink']}; border: none;
                border-radius: 14px; padding: 0 14px; font-weight: 600;
            }}
            #browserTakeoverBanner QPushButton:hover {{ background: {p['accent_hover']}; }}
            #browserTakeoverBanner #browserBannerSecondaryBtn {{
                background: transparent; color: {p['fg']}; border: 1px solid {p['border']}; font-weight: 400;
            }}
            #browserTakeoverBanner #browserBannerSecondaryBtn:hover {{ background: {p['hover']}; }}
            QMenu, QToolTip, #browserToast {{
                background: {p['surface']}; color: {p['fg']}; border: 1px solid {p['border']};
                border-radius: 12px; padding: 5px;
            }}
            QMenu::item {{ padding: 8px 14px; border-radius: 8px; }}
            QMenu::item:selected {{ background: {p['accent_bg']}; }}
            QMenu::separator {{ height: 1px; margin: 4px 8px; background: {p['border']}; }}
            #browserToast {{ padding: 8px 16px; border-radius: 17px; }}
            """
        )
        self._render_icons()
        self._refresh_banner_style()
        self._apply_win32_titlebar(p["dark"] == "1")
        for rec in self._tabs.values():
            if rec.media:
                continue
            rec.page.setBackgroundColor(QColor(p["bg"]))
            if not rec.url and not rec.loading:
                self._refresh_start_page(rec)

    def _apply_win32_titlebar(self, dark: bool) -> None:
        if sys.platform != "win32" or not self.isVisible():
            return
        try:
            hwnd = int(self.winId())
            if self._dwm_titlebar == (hwnd, dark):
                return
            wintypes = getattr(ctypes, "wintypes", None)
            handle = wintypes.HWND(hwnd) if wintypes is not None else ctypes.c_void_p(hwnd)
            value = ctypes.c_int(1 if dark else 0)
            dwmapi = ctypes.windll.dwmapi
            for attr in (20, 19):
                if dwmapi.DwmSetWindowAttribute(handle, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                    self._dwm_titlebar = (hwnd, dark)
                    break
        except Exception:
            pass

    def _refresh_banner_style(self) -> None:
        p = self._palette
        takeover = self._banner_mode == "takeover"
        bg = p["amber_bg" if takeover else "accent_bg"]
        fg = p["amber_fg" if takeover else "fg"]
        edge = p["amber_fg" if takeover else "accent"]
        self.banner.setStyleSheet(
            f"#browserTakeoverBanner {{ background: {bg}; border-left: 3px solid {edge}; "
            f"border-bottom: 1px solid {p['border']}; }}"
            f"QLabel {{ color: {fg}; font-weight: 500; }}"
        )

    def set_banner_state(self, mode: str, text: str = "") -> None:
        """Update collaboration banner: 'idle' | 'ai_working' | 'takeover'."""
        self._banner_mode = mode if mode in {"idle", "ai_working", "takeover"} else "idle"
        self._banner_text = text
        if self._banner_mode == "idle":
            self.banner.setVisible(False)
            return
        self.banner_label.setText(text)
        self.takeover_btn.setVisible(self._banner_mode == "ai_working")
        self.resume_btn.setVisible(self._banner_mode == "takeover")
        self.cancel_ai_btn.setVisible(True)
        self._refresh_banner_style()
        self.banner.setVisible(True)

    def set_always_on_top(self, enabled: bool) -> None:
        flag = bool(enabled)
        with QSignalBlocker(self.pin_btn):
            self.pin_btn.setChecked(flag)
        if self._always_on_top == flag:
            return
        self._always_on_top = flag
        was_visible = self.is_user_visible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, flag)
        if was_visible:
            self.show()
            self.raise_()
        elif self._silent_shown:
            self.show()

    def _start_page_css(self) -> str:
        p = self._palette
        dark = p["dark"] == "1"
        return f""":root {{
            --bg: {p['bg']}; --surface: {p['surface']}; --border: {p['border']};
            --fg: {p['fg']}; --muted: {p['muted']}; --accent: {p['accent']}; --ink: {p['ink']};
            --glass: {p['surface']}99; --tint: {p['accent']}16; --ring: {p['accent']}42;
            --glow: {p['accent']}{'20' if dark else '18'}; --iris: {p['iris']}25;
            --shade: {'#00000030' if dark else '#2138600d'};
        }}"""

    def _start_page_html(self) -> str:
        return _START_HTML_TEMPLATE.replace("__THEME__", self._start_page_css())

    def _refresh_start_page(self, rec: BrowserTabRecord) -> None:
        # Keep form input, history and scroll position intact when switching themes.
        if rec.page.url().toString() == _START_PAGE_URL:
            rec.page.runJavaScript(
                "{ const style = document.getElementById('firefly-theme');"
                f"if (style) style.textContent = {json.dumps(self._start_page_css())}; }}"
            )

    def media_account(self, url: str) -> tuple[Path | None, str]:
        host = QUrl(url).host().lower().rstrip(".")
        if self._douyin_profile and (host == "douyin.com" or host.endswith(".douyin.com")):
            root, badge = self._douyin_profile()
            return (Path(root).resolve() if root else None), badge
        return None, ""

    def create_tab(
        self,
        *,
        owner: str = "user",
        url: str = "",
        activate: bool = True,
        load_start_page: bool = True,
        profile_key: str = "",
        storage_root: Path | None = None,
        badge: str = "",
        media: bool = False,
        opener_tab_id: str = "",
    ) -> BrowserTabRecord:
        if media and (owner == "ai" or profile_key):
            if reason := self.media_engine.runtime.unavailable():
                raise RuntimeError(reason)
        if media and profile_key:
            if not storage_root:
                raise ValueError("账号标签页缺少数据目录。")
            profile = None
        elif profile_key and storage_root is not None:
            profile = self.get_or_create_profile(profile_key, storage_root)
        else:
            profile = self._extra_profiles.get(profile_key) or self._profile
        self._tab_seq += 1
        tab_id = f"t{self._tab_seq}"
        if media:
            # An ordinary tab shares the account's storage without becoming a managed task tab.
            if url and storage_root is None:
                storage_root, badge = self.media_account(url)
            view = page = MediaView(self.media_engine, tab_id, self.stack, storage_root, automated=owner == "ai")
            view.navigationChanged.connect(self._sync_nav_buttons)
            view.popup.connect(lambda target: self.create_tab(url=target, owner=owner, media=True, opener_tab_id=tab_id,
                                                             activate=owner == "user"))
            view.shortcut.connect(lambda key: self._media_shortcut(tab_id, key))
        else:
            view = QWebEngineView(self.stack)
            page = _BrowserPage(profile, self, owner, view)
            page.setBackgroundColor(QColor(self._palette["bg"]))
            view.setPage(page)

        record = BrowserTabRecord(
            tab_id=tab_id,
            opener_tab_id=opener_tab_id,
            owner="ai" if owner == "ai" else "user",
            view=view,
            page=page,
            media=media,
            title="正在加载…" if media else "新标签页",
            profile_key=profile_key if profile is not self._profile else "",
            badge=badge,
        )
        self._tabs[tab_id] = record
        self.stack.addWidget(view)
        if not self.isVisible() and record.owner == "ai" and not media:
            self.ensure_silent_ready()
        # The first addTab emits currentChanged before we can attach the stable ID.
        with QSignalBlocker(self.tabs):
            icon = self._icons["sparkle" if record.owner == "ai" else "globe"]
            index = self.tabs.addTab(icon, self._format_tab_label(record))
            self.tabs.setTabData(index, tab_id)
            close_btn = self._tool_button(
                self.tabs, "关闭标签页", lambda: self._close_tab_at(self._tab_index(tab_id)), 20
            )
            close_btn.setAutoRaise(True)
            close_btn.setObjectName("browserCloseBtn")
            close_btn.setIcon(self._icons["close"])
            self.tabs.setTabButton(index, QTabBar.ButtonPosition.RightSide, close_btn)

        view.titleChanged.connect(lambda title, tid=tab_id: self._on_tab_title(tid, title))
        view.urlChanged.connect(lambda qurl, tid=tab_id: self._on_tab_url(tid, qurl))
        view.loadStarted.connect(lambda tid=tab_id: self._on_tab_load_started(tid))
        view.loadProgress.connect(lambda value, tid=tab_id: self._on_tab_progress(tid, value))
        view.loadFinished.connect(lambda ok, tid=tab_id: self._on_tab_load_finished(tid, ok))
        if not media:
            page.selectionChanged.connect(lambda tid=tab_id: self._browser_selection_changed(tid))

        if self.tabs.count() == 1:
            self._on_current_tab_changed(index)
        elif activate:
            self.tabs.setCurrentIndex(index)
        if url:
            view.setUrl(QUrl(url))
        elif load_start_page and not media:
            view.setHtml(self._start_page_html(), QUrl(_START_PAGE_URL))
        self.stateChanged.emit()
        return record

    def open_media(self, url):
        if not self._shutting_down:
            return self.create_tab(url=url, media=True)

    def _media_shortcut(self, tab_id, key):
        current = self.active_tab()
        if current is None or current.tab_id != tab_id:
            return
        if key == "t":
            self._new_tab()
        elif key == "w":
            self.close_tab(tab_id)
        elif key == "l":
            self._focus_address()

    def _tab_index(self, tab_id: str) -> int:
        return next((i for i in range(self.tabs.count()) if self.tabs.tabData(i) == tab_id), -1)

    def get_tab(self, tab_id: str) -> BrowserTabRecord | None:
        return self._tabs.get(tab_id)

    def active_tab(self) -> BrowserTabRecord | None:
        return self._tabs.get(self.tabs.tabData(self.tabs.currentIndex()))

    def list_tabs(self) -> list[BrowserTabRecord]:
        return [self._tabs[self.tabs.tabData(i)] for i in range(self.tabs.count())]

    def activate_tab(self, tab_id: str) -> bool:
        idx = self._tab_index(tab_id)
        if idx < 0:
            return False
        self.tabs.setCurrentIndex(idx)
        rec = self._tabs.get(tab_id)
        if rec is not None:
            self.wake_tab(rec)
        return True

    def ensure_ai_tab(self, *, preferred_tab_id: str = "", new_tab: bool = False, activate: bool = False) -> BrowserTabRecord:
        if not new_tab and preferred_tab_id and preferred_tab_id in self._tabs:
            rec = self._tabs[preferred_tab_id]
            if not rec.profile_key and not rec.media:
                self.wake_tab(rec)
                if activate:
                    self.activate_tab(rec.tab_id)
                return rec
        if not new_tab:
            for rec in self.list_tabs():
                if rec.owner == "ai" and not rec.profile_key and not rec.media:
                    self.wake_tab(rec)
                    if activate:
                        self.activate_tab(rec.tab_id)
                    return rec
        should_activate = activate or self.tabs.count() == 0
        rec = self.create_tab(owner="ai", activate=should_activate, load_start_page=False)
        self.wake_tab(rec)
        return rec

    def open_user_url(self, url: str, *, new_tab: bool = True) -> BrowserTabRecord:
        if media_url(url):
            rec = self.open_media(url)
            self.reveal()
            return rec
        active = self.active_tab()
        if (active is not None and active.owner == "user" and not active.profile_key
                and (not active.media or active.view.started)
                and (not new_tab or not active.url or active.url == _START_PAGE_URL)):
            self.wake_tab(active)
            active.view.setUrl(QUrl(url))
            self.reveal()
            return active
        rec = self.create_tab(owner="user", url=url, activate=True, load_start_page=False)
        self.reveal()
        return rec

    def wake_tab(self, record: BrowserTabRecord) -> None:
        if record.media:
            return
        if isValid(record.page):
            try:
                if record.page.lifecycleState() != QWebEnginePage.LifecycleState.Active:
                    record.page.setLifecycleState(QWebEnginePage.LifecycleState.Active)
            except Exception:
                pass

    def wake_all_tabs(self) -> None:
        self._freeze_timer.stop()
        for rec in self._tabs.values():
            self.wake_tab(rec)

    def is_user_visible(self) -> bool:
        return bool(self.isVisible() and not self._silent_shown)

    def ensure_silent_ready(self) -> None:
        """Materialize a full-size offscreen Chromium viewport without showing a window on screen."""
        if self._shutting_down or self.isVisible():
            return
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self._silent_shown = True
        self.show()

    def exit_silent_mode(self) -> None:
        if self._silent_shown and not self.is_user_visible():
            self._silent_shown = False
            self.hide()
            self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
            self.schedule_idle_freeze(delay_ms=3000)
            self.stateChanged.emit()

    def schedule_idle_freeze(self, delay_ms: int = 5000) -> None:
        if not self.is_user_visible():
            self._freeze_timer.start(delay_ms)

    def _freeze_idle_tabs(self) -> None:
        if self.is_user_visible() or self._banner_mode != "idle":
            return
        for rec in self._tabs.values():
            if rec.profile_key or rec.media:
                continue
            if isValid(rec.page) and not rec.loading:
                try:
                    if rec.page.lifecycleState() == QWebEnginePage.LifecycleState.Active:
                        rec.page.setLifecycleState(QWebEnginePage.LifecycleState.Frozen)
                except Exception:
                    pass

    def reveal(self) -> None:
        self._freeze_timer.stop()
        if self.tabs.count() == 0:
            self.create_tab(owner="user", activate=True)
        self.wake_all_tabs()
        if self._silent_shown:
            self._silent_shown = False
            self.hide()
            self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        self._apply_win32_titlebar(self._palette["dark"] == "1")
        self.stateChanged.emit()

    def _sync_title(self, rec: BrowserTabRecord | None) -> None:
        title = f"{rec.title} — FireFly 浏览器" if rec and rec.url else "FireFly 浏览器"
        self.setWindowTitle(title)

    @staticmethod
    def _format_tab_label(record: BrowserTabRecord) -> str:
        label = f"[{record.badge}] {record.title}" if record.badge else record.title
        return label.replace("&", "&&")

    def _on_tab_title(self, tab_id: str, title: str) -> None:
        rec = self._tabs.get(tab_id)
        if rec is None:
            return
        rec.title = title.strip() or "新标签页"
        idx = self._tab_index(tab_id)
        self.tabs.setTabText(idx, self._format_tab_label(rec))
        self.tabs.setTabToolTip(idx, f"{rec.title}\n{rec.url}".strip())
        if self.active_tab() is rec:
            self._sync_title(rec)
        self.stateChanged.emit()

    def _on_tab_url(self, tab_id: str, qurl: QUrl) -> None:
        rec = self._tabs.get(tab_id)
        if rec is None:
            return
        url_str = qurl.toString()
        if self.active_tab() is rec and rec.url and rec.url.partition("#")[0] != url_str.partition("#")[0]:
            self._restore_translation()
        rec.url = "" if url_str == _START_PAGE_URL else url_str
        if self.active_tab() is rec:
            if not self.url_edit.hasFocus() or not self.url_edit.isModified():
                self.url_edit.setText(rec.url)
                self.url_edit.setCursorPosition(0)
            self._sync_title(rec)
            self._sync_nav_buttons()
        self.stateChanged.emit()

    def _on_tab_load_started(self, tab_id: str) -> None:
        rec = self._tabs.get(tab_id)
        if rec is None:
            return
        if self.active_tab() is rec:
            self._restore_translation()
        rec.loading = True
        self._progress[tab_id] = 2
        if self.active_tab() is rec:
            self._sync_nav_buttons()

    def _on_tab_progress(self, tab_id: str, value: int) -> None:
        rec = self._tabs.get(tab_id)
        if rec is None or not rec.loading:
            return
        self._progress[tab_id] = max(2, value)
        if self.active_tab() is rec:
            self._progress_animation.stop()
            self._progress_animation.setStartValue(self.progress.value())
            self._progress_animation.setEndValue(self._progress[tab_id])
            self._progress_animation.start()

    def _on_tab_load_finished(self, tab_id: str, ok: bool) -> None:
        rec = self._tabs.get(tab_id)
        if rec is None:
            return
        rec.loading = False
        self._progress.pop(tab_id, None)
        if ok and not rec.url and not rec.media:
            self._refresh_start_page(rec)
        if self.active_tab() is rec:
            self._sync_nav_buttons()

    def _on_current_tab_changed(self, _index: int) -> None:
        if self._shutting_down:
            return
        self._restore_translation()
        rec = self.active_tab()
        if rec is not None:
            self.wake_tab(rec)
            old = self.stack.currentWidget()
            if old is not rec.view and isinstance(old, MediaView):
                old.set_keyboard_focus(False)
            self.stack.setCurrentWidget(rec.view)
        self.url_edit.setText(rec.url if rec else "")
        self.url_edit.setCursorPosition(0)
        self._sync_title(rec)
        self._sync_nav_buttons()
        self.stateChanged.emit()

    def _sync_nav_buttons(self) -> None:
        rec = self.active_tab()
        state = rec.view.state if rec and rec.media else {}
        for key, button in self.media_buttons.items():
            button.setVisible(bool(state.get("media")))
            icon = "pause" if key == "play" and state.get("playing") else key
            button.setIcon(self._icons[icon])
            if key == "play":
                button.setToolTip("暂停" if icon == "pause" else "播放")
                button.setAccessibleName(button.toolTip())
        history = rec.view.history() if rec and isValid(rec.view) else None
        self.back_btn.setEnabled(bool(history and history.canGoBack()))
        self.forward_btn.setEnabled(bool(history and history.canGoForward()))
        self.external_btn.setEnabled(bool(rec and rec.url.startswith(("http://", "https://"))))
        site = "lock" if rec and rec.url.startswith("https://") else "globe"
        self._site_icon.setPixmap(self._icons[site].pixmap(16, 16))
        loading = bool(rec and rec.loading)
        self.reload_btn.setEnabled(rec is not None)
        self.reload_btn.setIcon(self._icons["stop" if loading else "reload"])
        self.reload_btn.setToolTip("停止加载" if loading else "刷新 (Ctrl+R)")
        self._progress_animation.stop()
        self.progress.setValue(self._progress.get(rec.tab_id, 0) if rec else 0)
        self.progress.setVisible(loading)

    def _go_back(self) -> None:
        rec = self.active_tab()
        if rec is not None and isValid(rec.view):
            rec.view.back()

    def _go_forward(self) -> None:
        rec = self.active_tab()
        if rec is not None and isValid(rec.view):
            rec.view.forward()

    def _reload(self) -> None:
        rec = self.active_tab()
        if rec and isValid(rec.view):
            rec.view.reload()

    def _reload_or_stop(self) -> None:
        rec = self.active_tab()
        if rec and rec.loading and isValid(rec.view):
            rec.view.stop()
        else:
            self._reload()

    def _navigate_from_bar(self) -> None:
        raw = self.url_edit.text().strip()
        if not raw:
            return
        try:
            url = normalize_user_input_to_url(raw)
        except BrowserSecurityError as exc:
            self._show_toast(str(exc))
            return
        rec = self.active_tab()
        if media_url(url) and (not rec or not rec.media or rec.media_storage != self.media_account(url)[0]):
            self.open_media(url)
        elif rec is None or (rec.media and not rec.view.started and not media_url(url)):
            rec = self.create_tab(owner="user", url=url, activate=True, load_start_page=False)
        else:
            self.wake_tab(rec)
            rec.view.setUrl(QUrl(url))
        self.url_edit.clearFocus()

    def _open_current_in_system_browser(self) -> None:
        rec = self.active_tab()
        if rec is not None and rec.url.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(rec.url))

    def _confirm_clear_data(self) -> None:
        reply = QMessageBox.question(
            self,
            "清理浏览器数据",
            "将清除内置浏览器的 Cookie、登录态和缓存，确定继续吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.clear_browsing_data()
            self.clearDataRequested.emit()

    def clear_browsing_data(self) -> None:
        try:
            self.media_engine.send("", "clear")
            self._profile.clearHttpCache()
            self._profile.cookieStore().deleteAllCookies()
            self._show_toast("已清理内置浏览器缓存与 Cookie。")
        except Exception:
            logger.debug("Failed to clear browser data", exc_info=True)

    def close_tab(self, tab_id: str) -> bool:
        index = self._tab_index(tab_id)
        if index < 0:
            return False
        self._close_tab_at(index)
        return True

    def _close_tab_at(self, index: int) -> None:
        rec = self._tabs.pop(self.tabs.tabData(index), None)
        if rec is None:
            return
        rec.closed = True
        self._progress.pop(rec.tab_id, None)
        self.tabs.removeTab(index)
        self.stack.removeWidget(rec.view)
        self._dispose_tab(rec)
        if self.tabs.count() == 0 and not self._shutting_down and self.is_user_visible():
            self.create_tab(owner="user", activate=True)
        self.stateChanged.emit()

    @staticmethod
    def _dispose_tab(record: BrowserTabRecord) -> None:
        record.closed = True
        if record.media:
            record.view.dispose()
            return
        try:
            if isValid(record.view):
                record.view.stop()
            if isValid(record.page):
                record.page.deleteLater()
            if isValid(record.view):
                record.view.deleteLater()
        except Exception:
            pass

    def closeEvent(self, event) -> None:
        if self._shutting_down:
            event.accept()
            return
        self._restore_translation()
        self.hide()
        for rec in list(self._tabs.values()):
            if rec.media and rec.owner == "user":
                self.close_tab(rec.tab_id)
        if any(not rec.media and (rec.profile_key or self._banner_mode != "idle") for rec in self._tabs.values()):
            self.ensure_silent_ready()
        else:
            self.schedule_idle_freeze(3000)
        self.stateChanged.emit()
        event.ignore()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._silent_shown:
            self._freeze_timer.stop()
            self._apply_win32_titlebar(self._palette["dark"] == "1")
        self.stateChanged.emit()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.schedule_idle_freeze()

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self._freeze_timer.stop()
        for rec in list(self._tabs.values()):
            self._dispose_tab(rec)
        self._tabs.clear()
        media_engine = getattr(self, "media_engine", None)
        if media_engine is not None:
            try:
                media_engine.shutdown()
            except Exception:
                logger.debug("Failed to shut down media engine", exc_info=True)
        self._extra_profiles.clear()
        self._profile_roots.clear()
        self._progress.clear()
        self._progress_animation.stop()
        self._toast_timer.stop()
        while self.tabs.count() > 0:
            self.tabs.removeTab(0)
        try:
            self.hide()
            self.close()
        except Exception:
            pass
