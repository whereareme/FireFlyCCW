from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = REPO_ROOT / "src" / "fireflyccw" / "conversation" / "web"

THEMES = ("classic", "spring", "afterflare", "sam")
ASSETS = ("classic_card.webp", "spring_card.webp", "spring_avatar.png", "afterflare_card.webp", "afterflare_avatar.png", "sam_card.webp", "sam_avatar.png")
STAGE_ASSETS = tuple(
    f"{theme}_bg_{mode}.webp"
    for theme in THEMES
    for mode in ("dark", "light")
)


def _is_valid_image_bytes(name: str, data: bytes) -> bool:
    if name.endswith(".webp"):
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return data[:8] == b"\x89PNG\r\n\x1a\n"


def test_theme_assets_are_non_empty_images():
    root = WEB_ROOT / "assets" / "themes"
    for name in ASSETS:
        data = (root / name).read_bytes()
        assert _is_valid_image_bytes(name, data)
        assert len(data) > 0


def test_stage_background_assets_are_2k_images():
    from PySide6.QtGui import QImage

    root = WEB_ROOT / "assets" / "themes"
    for name in STAGE_ASSETS:
        path = root / name
        data = path.read_bytes()
        assert _is_valid_image_bytes(name, data)
        image = QImage(str(path))
        assert not image.isNull()
        assert image.width() >= 1920
        assert image.height() >= 1000


def test_index_has_theme_gallery_switcher_and_csp_safe_markup():
    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    assert '<html lang="zh-CN" data-theme="dark" data-firefly-theme="classic">' in html
    assert html.index('href="style.css"') < html.index('href="themes.css"') < html.index('href="code.css"')
    assert 'id="brand-subtitle"' in html
    assert 'class="welcome-stage-art"' in html
    assert html.index('class="welcome-stage-art"') < html.index('<aside class="sidebar">')
    assert 'id="firefly-theme-popover"' in html
    sidebar_end = html.index('</aside>')
    popover_pos = html.index('id="firefly-theme-popover"')
    assert popover_pos > sidebar_end
    assert not re.search(r'<(?:[^>]+\s)?style\s*=', html, flags=re.I)
    for theme in THEMES:
        assert html.count(f'data-theme-choice="{theme}"') == 2
    assert html.count('class="firefly-theme-card"') == 4
    assert html.count('class="theme-popover-item"') == 4
    for element_id in ("reset-theme-colors", "custom-accent-color", "custom-code-color", "custom-bg-color", "clear-custom-bg", "theme-preview"):
        assert f'id="{element_id}"' in html


def test_themes_css_defines_all_four_modes_without_external_urls():
    css = (WEB_ROOT / "themes.css").read_text(encoding="utf-8")
    assert not re.search(r"https?://", css)
    for theme in THEMES:
        assert f'data-firefly-theme="{theme}"' in css
    assert 'html[data-theme="dark"]' in css and 'html[data-theme="light"]' in css


def test_themes_css_uses_all_stage_assets_and_styles_active_chat_globally():
    css = (WEB_ROOT / "themes.css").read_text(encoding="utf-8")
    for name in STAGE_ASSETS:
        assert name in css
    assert ".welcome-stage-art::after" in css
    assert "position: fixed;" in css
    assert ":has(> main:not(.empty)) > .welcome-stage-art" in css
    chrome = [
        f'html[data-theme="{mode}"][data-firefly-theme] {panel}'
        for mode in ("dark", "light")
        for panel in (".sidebar", ".topbar")
    ]
    for selector in (
        *chrome,
        "#composer",
        ".message.user",
        ".message.assistant .message-bubble",
        "#firefly-theme-popover",
        ".voice-play-btn",
    ):
        fill = re.search(
            re.escape(selector) + r"\s*\{[^{}]*background(?:-color)?:[^;{}]*"
            r"color-mix\(in srgb, var\(--[\w-]+\) (\d+)%, transparent\)",
            css,
        )
        assert fill and 74 <= int(fill[1]) < 100, selector
    assert re.search(r"body\.window-dragging[^{}]*\{[^{}]*animation-play-state: paused !important;", css)
    assert re.search(r"body\.window-dragging[^{}]*\{[^{}]*transition-duration: 0ms !important;", css)
    assert "1px dashed" not in css
    for selector in (
        ".turn-nav-dot",
        ".thinking-card",
        ".voice-play-btn",
        "#emoji-popover",
        "#settings-dialog",
        ".history-item.active",
        ".message-author-name::after",
    ):
        assert selector in css


def test_theme_controller_and_sticker_sync_contract():
    app = (WEB_ROOT / "app.js").read_text(encoding="utf-8")
    emoji = (WEB_ROOT / "emoji-picker.js").read_text(encoding="utf-8")
    assert "FIREFLY_THEME_META" in app
    assert "normalizeFireflyTheme" in app and "currentFireflyMeta" in app
    assert "applyFireflyTheme" in app and "firefly:theme-changed" in app
    assert "#messages .message-avatar" in app
    assert "firefly_theme: preferencesState.firefly_theme" in app
    assert "THEME_STICKER_CATEGORY" in emoji
    assert 'spring: "stickers_jk"' in emoji
    assert 'afterflare: "stickers_moguang"' in emoji
    assert 'sam: "stickers_sam"' in emoji
    assert 'window.addEventListener("firefly:theme-changed"' in emoji
    assert "syncThemeStickerCategory" in emoji
    assert "????" not in (WEB_ROOT / "index.html").read_text(encoding="utf-8")


def test_all_wave_two_javascript_files_parse():
    for name in ("ambient-effects.js", "avatar-particles.js", "emoji-picker.js", "app.js"):
        result = subprocess.run(["node", "--check", str(WEB_ROOT / name)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
