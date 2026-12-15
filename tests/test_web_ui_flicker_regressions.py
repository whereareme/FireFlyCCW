import re
from pathlib import Path


WEB = Path(__file__).parents[1] / "src" / "fireflyccw" / "conversation" / "web"


def test_webengine_surfaces_do_not_use_backdrop_filter():
    stylesheets = sorted(WEB.glob("*.css"))
    assert WEB / "themes.css" in stylesheets
    for path in stylesheets:
        source = path.read_text(encoding="utf-8").lower()
        # The same substring also catches the -webkit- prefixed property.
        assert "backdrop-filter" not in source, path.name


def test_open_dialog_pauses_background_loops():
    css = (WEB / "themes.css").read_text(encoding="utf-8")
    rule = re.search(r"([^{}]+)\{\s*animation-play-state: paused !important;", css)
    assert rule
    selectors = [line for line in rule[1].splitlines() if "body:has(dialog[open])" in line]
    for target in (
        ".topbar::after", "#composer::before", "#send svg", ".history-run-indicator",
        ".companion-status-dot", ".chat-typing-dots", ".thinking-indicator", ".ff-loading",
        ".live-message :is(.message-avatar, .message-avatar-emblem)",
    ):
        assert any(target in selector for selector in selectors), target


def test_settings_dialog_and_backdrop_skip_entrance_animation():
    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert re.search(
        r"#settings-dialog\[open\],\s*#settings-dialog\[open\]::backdrop\s*\{"
        r"[^{}]*animation: none !important;",
        css,
    )


def test_general_rendering_mode_select_syncs_with_preferences():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    general = html.split('id="general-settings"', 1)[1].split('class="settings-panel"', 2)[1]
    assert '<label for="rendering-mode-select">界面渲染模式</label>' in general
    select = general.split('<select id="rendering-mode-select">', 1)[1].split("</select>", 1)[0]
    assert re.findall(r'<option value="([^"]+)">', select) == ["auto", "compatible", "hardware"]

    source = (WEB / "app.js").read_text(encoding="utf-8")
    assert '$("rendering-mode-select").value = preferencesState.rendering_mode || "auto";' in source
    assert (
        '$("rendering-mode-select").onchange = () => '
        'preferencesBridge.setValue("rendering_mode", $("rendering-mode-select").value, preferenceResult);'
    ) in source


def test_preferences_guard_visual_theme_and_font_reapplication():
    source = (WEB / "app.js").read_text(encoding="utf-8")

    assert "let appliedPreferencesSnapshot = \"\";" in source
    assert "const themeChanged = snapshot !== appliedPreferencesSnapshot;" in source
    assert "if (themeChanged) {" in source
    assert "applyThemePalette(preferencesState);" in source
    assert "applyFontSize(preferencesState.font_size ?? 15);" in source
    assert "applyVisualPreferences(preferencesState);" in source
    preview = source.split("function selectFireflyTheme(themeId) {", 1)[1].split("\n}", 1)[0]
    assert preview.index("applyVisualPreferences(next);") < preview.index("saveThemeColors(next);")
    assert "preferencesState = next" not in preview
    assert "applyFireflyTheme(" not in preview and "applyThemePalette(" not in preview
