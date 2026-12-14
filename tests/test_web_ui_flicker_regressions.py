from pathlib import Path


WEB = Path(__file__).parents[1] / "src" / "fireflyccw" / "conversation" / "web"


def test_webengine_surfaces_do_not_use_backdrop_filter():
    stylesheets = sorted(WEB.glob("*.css"))
    assert WEB / "themes.css" in stylesheets
    for path in stylesheets:
        source = path.read_text(encoding="utf-8").lower()
        # The same substring also catches the -webkit- prefixed property.
        assert "backdrop-filter" not in source, path.name


def test_preferences_guard_visual_theme_and_font_reapplication():
    source = (WEB / "app.js").read_text(encoding="utf-8")

    assert "let appliedPreferencesSnapshot = \"\";" in source
    assert "const themeChanged = snapshot !== appliedPreferencesSnapshot;" in source
    assert "if (themeChanged) {" in source
    assert "applyThemePalette(preferencesState);" in source
    assert "applyFontSize(preferencesState.font_size ?? 15);" in source
