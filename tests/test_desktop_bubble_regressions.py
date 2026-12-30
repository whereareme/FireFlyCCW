"""Exercise real Qt desktop popups without starting the Live2D web renderer."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QTimer, SIGNAL
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from fireflyccw.desktop import (
    FireflyDesktopMenu,
    FireflyLiveWatchBar,
    FireflySpeechBubble,
    Live2DWindow,
    _BubbleCanvas,
)
from fireflyccw.preferences import DEFAULT_FIREFLY_THEME, FIREFLY_THEMES, PreferencesBridge


class _Owner(QWidget):
    always_on_top = False
    ready = False
    current_mood = "idle"
    screen_companion = None
    speech_bubble = live_watch_bar = desktop_menu = None
    _notifying_live_watch = False

    current_theme = Live2DWindow.current_theme
    current_accent = Live2DWindow.current_accent
    current_firefly_theme = Live2DWindow.current_firefly_theme
    set_theme = Live2DWindow.set_theme
    is_voice_enabled = Live2DWindow.is_voice_enabled
    is_live_watch_active = Live2DWindow.is_live_watch_active
    set_live_watch_paused = Live2DWindow.set_live_watch_paused
    set_live_watch_pace = Live2DWindow.set_live_watch_pace
    stop_live_watch = Live2DWindow.stop_live_watch
    _open_live_watch_ask = Live2DWindow._open_live_watch_ask
    _continue_in_chat = Live2DWindow._continue_in_chat
    _send_bubble_reply = Live2DWindow._send_bubble_reply
    snooze_screen_companion = Live2DWindow.snooze_screen_companion
    request_mood_sync = Live2DWindow.request_mood_sync
    set_mood = Live2DWindow.set_mood
    _schedule_mood_reset = Live2DWindow._schedule_mood_reset
    show_speech_bubble = Live2DWindow.show_speech_bubble


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def owner(app, tmp_path, monkeypatch):
    # Exceptions raised by Qt slots and paint events don't propagate out of emit()/grab().
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda typ, exc, tb: errors.append(exc))
    widget = _Owner()
    widget.conversation_window = SimpleNamespace(preferences=PreferencesBridge(widget, root=tmp_path))
    yield widget
    for popup in (widget.speech_bubble, widget.live_watch_bar, widget.desktop_menu, widget):
        if popup is not None and isValid(popup):
            popup.close()
            popup.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not errors


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("form", ["classic", "spring", "afterflare", "sam"])
def test_show_message_paints_every_theme(owner, mode, form):
    prefs = owner.conversation_window.preferences
    prefs.setValue("theme", mode)
    prefs.setValue("firefly_theme", form)
    bubble = owner.speech_bubble = FireflySpeechBubble(owner)
    bubble.show_message("Hello from the desktop")

    assert bubble.isVisible()
    assert "Hello from the desktop" in bubble.body.text()
    assert bubble.card.theme_name == mode
    assert bubble.card.firefly_theme == form
    assert bubble.card.accent.name() == FIREFLY_THEMES[form][mode]["accent"].lower()
    assert not bubble.grab().isNull()


def test_bubble_canvas_defaults_and_invalid_theme_paint_like_classic(owner):
    canvas = _BubbleCanvas(owner)
    canvas.resize(220, 100)
    assert canvas.firefly_theme == DEFAULT_FIREFLY_THEME
    classic = canvas.grab().toImage()
    canvas.set_theme("dark", "#5ce5c2", "spring")
    assert canvas.grab().toImage() != classic
    canvas.set_theme("dark", "#5ce5c2", "unknown")
    assert canvas.firefly_theme == DEFAULT_FIREFLY_THEME
    assert canvas.grab().toImage() == classic
    canvas.set_theme("light", "#5ce5c2")
    assert canvas.firefly_theme == DEFAULT_FIREFLY_THEME


def test_voice_disabled_presents_bubble_and_leaves_thinking_immediately(owner):
    owner.ready = True
    owner.command = Mock()
    owner._speak_companion = Mock(return_value=False)
    owner._mood_reset_timer = QTimer(owner)
    owner.set_mood("thinking")
    assert not owner._mood_reset_timer.isActive()

    owner.show_speech_bubble("Ready", mood="happy")

    owner._speak_companion.assert_called_once()
    assert getattr(owner, "_voice_sync_timer", None) is None
    assert owner.speech_bubble.isVisible()
    assert "Ready" in owner.speech_bubble.body.text()
    assert owner.current_mood == "happy"
    owner.command.assert_called_with("setMood", "happy")
    assert owner._mood_reset_timer.isActive()
    owner.ready = False
    Live2DWindow._reset_temporary_mood(owner)
    assert owner.current_mood == "idle"


def _theme_receivers(prefs):
    return (
        prefs.receivers(SIGNAL("themeChanged(QString)")),
        prefs.receivers(SIGNAL("paletteChanged(QString)")),
    )


def test_menu_refreshes_from_preferences_and_disconnects_before_deletion(owner):
    prefs = owner.conversation_window.preferences
    Live2DWindow.show_menu(owner, QPoint(40, 40))
    menu = owner.desktop_menu
    assert menu.isVisible()
    prefs.setValue("theme", "light")
    assert menu.card.theme_name == "light"
    assert menu.light_theme_btn.property("active")
    prefs.setValue("firefly_theme", "afterflare")
    assert menu.firefly_theme == menu.card.firefly_theme == "afterflare"
    assert menu.card.accent.name() == owner.current_accent().lower()
    assert _theme_receivers(prefs) == (1, 1)

    menu.close()
    assert _theme_receivers(prefs) == (0, 0)
    prefs.setValue("theme", "dark")
    assert menu.card.theme_name == "light"
    QCoreApplication.sendPostedEvents(menu, QEvent.Type.DeferredDelete)
    assert not isValid(menu)
    assert owner.desktop_menu is None
    prefs.themeChanged.emit("dark")
    prefs.paletteChanged.emit("{}")


@pytest.mark.parametrize("widget_type", [FireflyDesktopMenu, FireflySpeechBubble, FireflyLiveWatchBar])
def test_deleting_without_close_drops_theme_slots(owner, widget_type):
    prefs = owner.conversation_window.preferences
    popup = widget_type(owner)
    prefs.setValue("firefly_theme", "sam")
    assert popup.card.firefly_theme == "sam"
    assert _theme_receivers(prefs) == (1, 1)
    popup.deleteLater()
    QCoreApplication.sendPostedEvents(popup, QEvent.Type.DeferredDelete)
    assert not isValid(popup)
    assert _theme_receivers(prefs) == (0, 0)
    prefs.themeChanged.emit("light")
    prefs.paletteChanged.emit("{}")


def test_menu_open_and_toggle_without_form_getter(owner, monkeypatch):
    monkeypatch.delattr(_Owner, "current_firefly_theme")
    Live2DWindow.show_menu(owner, QPoint(40, 40))
    menu = owner.desktop_menu
    assert menu.card.firefly_theme == DEFAULT_FIREFLY_THEME
    menu._set_theme("light")
    assert menu.card.theme_name == "light"
    assert menu.card.firefly_theme == DEFAULT_FIREFLY_THEME


@pytest.mark.parametrize("has_getter", [True, False])
def test_live_watch_start_and_refresh_with_optional_form_getter(owner, monkeypatch, has_getter):
    if not has_getter:
        monkeypatch.delattr(_Owner, "current_firefly_theme")
    prefs = owner.conversation_window.preferences
    prefs.setValue("firefly_theme", "spring")
    Live2DWindow._on_live_watch_state_changed(owner, {"active": True, "scope": "screen"})
    bar = owner.live_watch_bar
    assert bar.isVisible()
    assert bar.card.firefly_theme == ("spring" if has_getter else DEFAULT_FIREFLY_THEME)
    assert owner.speech_bubble.isVisible()
    assert owner.speech_bubble.card.firefly_theme == bar.card.firefly_theme

    prefs.settings.setValue("theme", "light")
    prefs.settings.setValue("firefly_theme", "sam")
    bar.refresh_theme()
    assert bar.card.theme_name == "light"
    assert bar.card.firefly_theme == ("sam" if has_getter else DEFAULT_FIREFLY_THEME)
    Live2DWindow._on_live_watch_state_changed(owner, {"active": False})
    assert not bar.isVisible()


def test_speech_bubble_survives_fade_animation_completion_and_reuse(owner):
    import time

    bubble = FireflySpeechBubble(owner)
    bubble.show_message("一起看已开启", interactive=False, duration_ms=2600, live_watch=True)
    # Wait past the 160ms fade-in duration and flush DeferredDelete so any
    # DeleteWhenStopped animation would have destroyed its C++ QObject.
    deadline = time.monotonic() + 0.25
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()

    first_anim = bubble._fade_animation
    assert first_anim is not None and isValid(first_anim)

    # Subsequent bubble updates, opacity changes, live-ask, hide->reshow, and close must not raise RuntimeError.
    bubble.show_message("第二条陪看气泡", interactive=True, duration_ms=5000, live_watch=True)
    assert bubble.isVisible()
    bubble.set_overlay_opacity(85)
    bubble.hide()
    QCoreApplication.processEvents()
    bubble.open_live_ask(locked_label="Chrome")
    assert bubble.isVisible()
    assert bubble._fade_animation is first_anim
    bubble.close()
