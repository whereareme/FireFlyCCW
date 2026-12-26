"""Tests for WebEngine memory bounds, hidden-window freeze, and screenshot release."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWidgets import QApplication, QWidget

from fireflyccw.chibi_life import ChibiLife
from fireflyccw.conversation.window import ConversationWindow
from fireflyccw.desktop import (
    FireflySpeechBubble,
    Live2DWindow,
    _BubbleCanvas,
    _apply_click_through_win32,
    _configure_webengine_memory,
    _configure_webengine_profile,
)
from fireflyccw.screen_companion import DesktopInteractionSession
from fireflyccw.smoke import OfflineModel


def _app():
    if QApplication.instance() is None:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    return QApplication.instance() or QApplication([])


def test_webengine_memory_flags_and_profile_bounds():
    _app()
    with patch.dict(os.environ, {"QTWEBENGINE_CHROMIUM_FLAGS": "--custom-flag"}, clear=False):
        os.environ.pop("QSG_RHI_BACKEND", None)
        os.environ.pop("QT_QUICK_BACKEND", None)
        merged = _configure_webengine_memory(hybrid_gpu=False, has_hardware_gpu=True)
        assert "--custom-flag" in merged
        assert "--js-flags=--max-old-space-size=192" in merged
        assert "--disable-extensions" in merged
        assert "--disable-background-networking" in merged
        assert "--disable-component-update" in merged
        assert "--disable-direct-composition" not in merged
        assert merged.split().count("--disable-gpu-compositing") == int(os.name == "nt")
        assert os.environ.get("QSG_RHI_BACKEND") == ("opengl" if os.name == "nt" else None)
        assert _configure_webengine_memory(hybrid_gpu=False, has_hardware_gpu=True) == merged

    existing = '--js-flags="--max-old-space-size=256  --expose-gc" --disable-extensions'
    with patch.dict(os.environ, {"QTWEBENGINE_CHROMIUM_FLAGS": existing}):
        os.environ.pop("QSG_RHI_BACKEND", None)
        os.environ.pop("QT_QUICK_BACKEND", None)
        merged = _configure_webengine_memory(rendering_mode="hardware")
        assert merged.startswith(existing)
        assert merged.count("--js-flags") == 1
        assert merged.count("--disable-extensions") == 1
        assert "--disable-gpu-compositing" not in merged
        assert "--disable-direct-composition" not in merged
        assert "QSG_RHI_BACKEND" not in os.environ
        assert _configure_webengine_memory(rendering_mode="hardware") == merged

    _configure_webengine_profile()
    profile = QWebEngineProfile.defaultProfile()
    assert profile.httpCacheType() == QWebEngineProfile.HttpCacheType.MemoryHttpCache
    assert profile.httpCacheMaximumSize() == 8 * 1024 * 1024
    assert profile.persistentCookiesPolicy() == QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
    assert profile.isSpellCheckEnabled() is False


def test_bubble_hide_releases_cached_screenshot_when_idle():
    app = _app()

    class _Owner(QWidget):
        always_on_top = True
        screen_companion = SimpleNamespace(
            bubble_engaged=False,
            session=DesktopInteractionSession(jpeg_bytes=b"fake-jpeg-bytes"),
        )

        def current_theme(self):
            return "dark"

        def current_accent(self):
            return "#5ce5c2"

    owner = _Owner()
    bubble = FireflySpeechBubble(owner)
    try:
        bubble.show_message("测试消息", interactive=True)
        app.processEvents()
        assert owner.screen_companion.session.jpeg_bytes == b"fake-jpeg-bytes"
        bubble.hide()
        app.processEvents()
        assert owner.screen_companion.session.jpeg_bytes == b""
    finally:
        bubble.close()
        owner.close()


def test_conversation_window_freezes_when_hidden_and_wakes_on_show(tmp_path):
    app = _app()
    window = ConversationWindow(
        root=Path(tmp_path) / "data",
        model_factory=lambda _mode: OfflineModel(),
        settings_path=Path(tmp_path) / ".env",
        settings_environ={},
    )
    try:
        window.show()
        app.processEvents()
        # Visible window must not freeze.
        window._freeze_if_hidden()
        assert window.view.page().lifecycleState() == QWebEnginePage.LifecycleState.Active

        # Hidden window with active request must not freeze.
        window.hide()
        app.processEvents()
        window.bridge.busy_id = "conv-1"
        window._freeze_if_hidden()
        assert window.view.page().lifecycleState() == QWebEnginePage.LifecycleState.Active

        # Hidden idle window freezes cleanly and wakes immediately on reveal.
        window.bridge.busy_id = None
        with patch.object(QWebEngineProfile, "clearHttpCache") as clear_cache:
            window._freeze_if_hidden()
            clear_cache.assert_not_called()  # Live2D still loads menu assets on this profile.
        assert window.view.page().lifecycleState() == QWebEnginePage.LifecycleState.Frozen

        window.reveal()
        app.processEvents()
        assert window.view.page().lifecycleState() == QWebEnginePage.LifecycleState.Active
    finally:
        window.shutdown()
        window.close()


def test_native_live2d_drag_clears_click_state_and_schedules_position_save():
    class _Handle:
        def __init__(self):
            self.calls = 0

        def startSystemMove(self):
            self.calls += 1
            return True

    handle = _Handle()
    tap_timer = Mock()
    position_timer = Mock()
    owner = SimpleNamespace(
        tap_timer=tap_timer,
        _position_save_timer=position_timer,
        press_position=QPoint(10, 10),
        window_position=QPoint(100, 100),
        dragged=True,
        pending_tap=(4, 5),
        windowHandle=lambda: handle,
    )
    owner._clear_drag_state = Live2DWindow._clear_drag_state.__get__(owner)

    assert Live2DWindow._start_system_move(owner)
    assert handle.calls == 1
    tap_timer.stop.assert_called_once()
    position_timer.start.assert_called_once()
    assert owner.press_position is None
    assert owner.window_position is None
    assert owner.dragged is False
    assert owner.pending_tap is None


def test_live2d_position_persistence_writes_latest_position():
    settings = Mock()
    owner = SimpleNamespace(
        check=False,
        settings=settings,
        pos=lambda: QPoint(321, 654),
    )

    Live2DWindow._persist_position(owner)

    settings.setValue.assert_called_once_with("position", QPoint(321, 654))
    settings.sync.assert_called_once()


def test_live2d_drag_fallback_still_moves_when_system_move_is_unavailable():
    moved = []

    class _Event:
        def button(self):
            return Qt.MouseButton.LeftButton

        def globalPosition(self):
            return QPointF(16, 18)

        def buttons(self):
            return Qt.MouseButton.LeftButton

        def position(self):
            return QPointF(16, 18)

    owner = SimpleNamespace(
        press_position=QPoint(10, 10),
        window_position=QPoint(100, 100),
        dragged=False,
        pending_tap=None,
        tap_timer=Mock(),
        _start_system_move=lambda: False,
        move=lambda position: moved.append(position),
    )

    Live2DWindow.mouseMoveEvent(owner, _Event())
    assert moved == [QPoint(106, 108)]
    assert owner.dragged is True


def test_bubble_reposition_does_not_remeasure_during_same_direction_move():
    app = _app()

    class _Owner(QWidget):
        always_on_top = True

        def current_theme(self):
            return "dark"

        def current_accent(self):
            return "#5ce5c2"

    owner = _Owner()
    owner.resize(300, 210)
    owner.move(400, 300)
    bubble = FireflySpeechBubble(owner)
    try:
        bubble.show_message("测试消息", interactive=True)
        app.processEvents()
        with patch.object(bubble, "adjustSize", wraps=bubble.adjustSize) as adjust_size, patch.object(
            bubble, "_fit_height", wraps=bubble._fit_height
        ) as fit_height:
            owner.move(410, 310)
            bubble.reposition()
            adjust_size.assert_not_called()
            fit_height.assert_not_called()
    finally:
        bubble.close()
        owner.close()


def test_bubble_canvas_set_tail_skips_noop_repaints():
    _app()
    canvas = _BubbleCanvas()
    with patch.object(canvas, "update") as update_mock:
        canvas.set_tail("bottom", 120.0)
        assert update_mock.call_count == 1
        # Same direction and sub-pixel anchor delta must NOT trigger repaint.
        canvas.set_tail("bottom", 120.2)
        canvas.set_tail("bottom", 119.7)
        assert update_mock.call_count == 1
        # Anchor delta >= 0.5px or direction change triggers repaint.
        canvas.set_tail("bottom", 121.0)
        assert update_mock.call_count == 2
        canvas.set_tail("left", 121.0)
        assert update_mock.call_count == 3


class _FakeTimer:
    def __init__(self):
        self.active = False
        self.starts: list[int | None] = []
        self.stops = 0

    def isActive(self):
        return self.active

    def start(self, interval=None):
        self.active = True
        self.starts.append(interval)

    def stop(self):
        self.active = False
        self.stops += 1


def _bind_live2d_methods(owner, *names):
    for name in names:
        setattr(owner, name, getattr(Live2DWindow, name).__get__(owner))
    return owner


def test_live2d_focus_throttles_burst_and_suppresses_during_drag():
    commands = []
    focus_timer = _FakeTimer()
    owner = SimpleNamespace(
        ready=True,
        press_position=None,
        window_position=None,
        dragged=False,
        _system_move_active=False,
        _system_move_pending=False,
        _drag_optimizing=False,
        _focus_timer=focus_timer,
        _pending_focus=None,
        _last_focus_at=0.0,
        _FOCUS_THROTTLE_MS=Live2DWindow._FOCUS_THROTTLE_MS,
        command=lambda method, *args: commands.append((method, args)),
    )
    _bind_live2d_methods(
        owner,
        "_is_drag_in_progress",
        "_cancel_pending_focus",
        "_schedule_focus",
        "_flush_pending_focus",
    )

    def _hover(x, y):
        return QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(x, y),
            QPointF(x, y),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )

    # Leading event fires immediately; burst within 33ms coalesces to latest coordinate.
    with patch("fireflyccw.desktop.time.monotonic", side_effect=[10.0, 10.002, 10.005, 10.010, 10.040]):
        Live2DWindow.mouseMoveEvent(owner, _hover(10, 20))
        Live2DWindow.mouseMoveEvent(owner, _hover(30, 40))
        Live2DWindow.mouseMoveEvent(owner, _hover(50, 60))
        Live2DWindow.mouseMoveEvent(owner, _hover(70, 80))
        assert commands == [("focus", (10.0, 20.0))]
        assert owner._pending_focus == (70.0, 80.0)
        assert focus_timer.active is True

        # Flush emits only the latest coalesced coordinate.
        focus_timer.active = False
        owner._flush_pending_focus()
        assert commands == [("focus", (10.0, 20.0)), ("focus", (70.0, 80.0))]

    # Focus is suppressed while system move is pending/active or while dragging.
    owner._system_move_pending = True
    with patch("fireflyccw.desktop.time.monotonic", return_value=20.0):
        Live2DWindow.mouseMoveEvent(owner, _hover(90, 95))
    assert len(commands) == 2

    # Pending focus is cancelled on cancel/drag start.
    owner._system_move_pending = False
    owner._pending_focus = (12.0, 34.0)
    focus_timer.active = True
    owner._cancel_pending_focus()
    assert owner._pending_focus is None
    assert focus_timer.active is False


def test_live2d_drag_fallback_coalesces_high_frequency_moves_and_restores_updates():
    _app()
    moved = []
    commands = []
    view = Mock()
    drag_timer = _FakeTimer()
    bubble_timer = _FakeTimer()
    position_timer = _FakeTimer()
    focus_timer = _FakeTimer()
    guard_timer = _FakeTimer()
    tap_timer = _FakeTimer()
    owner = SimpleNamespace(
        ready=True,
        check=False,
        view=view,
        speech_bubble=None,
        press_position=QPoint(10, 10),
        window_position=QPoint(100, 100),
        dragged=False,
        pending_tap=None,
        tap_timer=tap_timer,
        _focus_timer=focus_timer,
        _pending_focus=(1.0, 2.0),
        _drag_move_timer=drag_timer,
        _pending_drag_pos=None,
        _last_drag_move_at=0.0,
        _bubble_reposition_timer=bubble_timer,
        _last_bubble_reposition_at=0.0,
        _position_save_timer=position_timer,
        _system_move_active=False,
        _system_move_pending=False,
        _system_move_guard_timer=guard_timer,
        _drag_optimizing=False,
        _DRAG_MOVE_COALESCE_MS=Live2DWindow._DRAG_MOVE_COALESCE_MS,
        _BUBBLE_REPOSITION_MS=Live2DWindow._BUBBLE_REPOSITION_MS,
        _start_system_move=lambda: False,
        move=lambda pos: moved.append(pos),
        command=lambda method, *args: commands.append((method, args)),
        isVisible=lambda: True,
    )
    _bind_live2d_methods(
        owner,
        "_is_drag_in_progress",
        "_cancel_pending_focus",
        "_clear_system_move_pending",
        "_begin_drag_optimization",
        "_end_drag_optimization",
        "_schedule_drag_move",
        "_flush_pending_drag_move",
        "_schedule_bubble_reposition",
    )

    def _drag_ev(gx, gy):
        return QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(10, 10),
            QPointF(gx, gy),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )

    with patch("fireflyccw.desktop.time.monotonic", side_effect=[10.0, 10.001, 10.002, 10.003, 10.004]):
        Live2DWindow.mouseMoveEvent(owner, _drag_ev(20, 20))
        Live2DWindow.mouseMoveEvent(owner, _drag_ev(30, 25))
        Live2DWindow.mouseMoveEvent(owner, _drag_ev(45, 35))
        assert owner.dragged is True
        assert owner._drag_optimizing is True
        view.setUpdatesEnabled.assert_called_once_with(False)
        assert commands == [("setPaused", (True,))]
        # First move applies immediately; rapid follow-up moves coalesce on timer.
        assert moved == [QPoint(110, 110)]
        assert owner._pending_drag_pos == QPoint(135, 125)
        assert drag_timer.active is True

        # Releasing mouse flushes final pending coordinate and restores view updates & animation.
        owner._flush_pending_drag_move()
        owner._end_drag_optimization()

    assert moved == [QPoint(110, 110), QPoint(135, 125)]
    assert owner._drag_optimizing is False
    assert view.setUpdatesEnabled.call_args_list[-1].args == (True,)
    view.update.assert_called_once()
    assert commands == [("setPaused", (True,)), ("setPaused", (False,))]


def test_chibi_drag_keeps_rendering_while_moving():
    _app()
    events = []
    moved = []
    view = Mock()
    view.setUpdatesEnabled.side_effect = lambda enabled: events.append(("updates", enabled))
    owner = SimpleNamespace(
        ready=True,
        check=False,
        form="chibi",
        width=lambda: 240,
        height=lambda: 168,
        view=view,
        speech_bubble=None,
        press_position=QPoint(10, 10),
        window_position=QPoint(100, 100),
        dragged=False,
        pending_tap=None,
        tap_timer=_FakeTimer(),
        _focus_timer=_FakeTimer(),
        _pending_focus=None,
        _drag_move_timer=_FakeTimer(),
        _pending_drag_pos=None,
        _last_drag_move_at=0.0,
        _bubble_reposition_timer=_FakeTimer(),
        _last_bubble_reposition_at=0.0,
        _position_save_timer=_FakeTimer(),
        _system_move_active=False,
        _system_move_pending=False,
        _system_move_guard_timer=_FakeTimer(),
        _drag_optimizing=False,
        _CHIBI_DRAG_MOVE_COALESCE_MS=Live2DWindow._CHIBI_DRAG_MOVE_COALESCE_MS,
        _BUBBLE_REPOSITION_MS=Live2DWindow._BUBBLE_REPOSITION_MS,
        _schedule_mood_reset=Mock(),
        _hit_mask_motion_timer=_FakeTimer(),
        _schedule_hit_mask_refresh=Mock(),
        command=lambda method, *args: events.append(("command", method, args)),
        _move_chibi_window=lambda pos: moved.append(pos),
        move=lambda pos: events.append(("qt_move", pos)),
        isVisible=lambda: True,
        screen=lambda: _FakeScreen(),
    )
    _bind_live2d_methods(
        owner,
        "set_mood",
        "_sync_hit_mask_motion_timer",
        "_is_drag_in_progress",
        "_cancel_pending_focus",
        "_clear_system_move_pending",
        "_begin_drag_optimization",
        "_end_drag_optimization",
        "_move_drag_window",
        "_schedule_drag_move",
        "_flush_pending_drag_move",
        "_schedule_bubble_reposition",
    )

    class _FakeScreen:
        def availableGeometry(self):
            return QRect(0, 0, 1920, 1080)

    event = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(10, 10),
        QPointF(30, 30),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    owner._hit_mask_motion_timer.start()
    with patch("fireflyccw.desktop.QApplication.screenAt", return_value=None), \
            patch("fireflyccw.desktop.time.monotonic", return_value=10.0):
        Live2DWindow.mouseMoveEvent(owner, event)
        owner._schedule_drag_move(QPoint(121, 121))
        owner._schedule_drag_move(QPoint(122, 122))

    assert owner.dragged is True
    assert owner._drag_optimizing is False
    assert events == [("command", "setMood", ("lift",))]
    view.update.assert_not_called()
    assert not owner._hit_mask_motion_timer.isActive()
    owner._schedule_hit_mask_refresh.assert_not_called()
    assert owner._drag_move_timer.starts == [16]
    assert owner._pending_drag_pos == QPoint(122, 122)
    assert moved == [QPoint(120, 120)]


def test_chibi_release_schedules_one_settled_mask():
    _app()

    class _Window(Live2DWindow):
        def __init__(self):
            QWidget.__init__(self)
            self.form = "chibi"
            self.ready = True
            self.dragged = True
            self.press_position = QPoint(30, 30)
            self.current_mood = "lift"
            self.life = SimpleNamespace(mode="", task="", postpone=Mock())
            self.command = Mock()
            self._schedule_mood_reset = Mock()
            self._sync_hit_click_through = Mock()
            self._hit_mask_refresh_timer = _FakeTimer()

    window = _Window()
    event = QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(10, 10), QPointF(30, 30),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )
    window.mouseReleaseEvent(event)
    assert not window.dragged
    assert window.current_mood == "idle"
    assert window._hit_mask_refresh_timer.starts == [150]
    assert window._hit_mask_force_refresh


def test_chibi_window_move_skips_redraw_on_windows():
    if sys.platform != "win32":
        return
    set_pos = Mock(return_value=1)
    owner = SimpleNamespace(
        winId=lambda: 4242,
        move=Mock(),
    )
    _bind_live2d_methods(owner, "_move_chibi_window", "_logical_to_native_pos")
    fake_ctypes = SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(SetWindowPos=set_pos)))
    with patch("fireflyccw.desktop.ctypes", fake_ctypes), patch.object(QApplication, "instance", return_value=None):
        owner._move_chibi_window(QPoint(321, 123))
    args = set_pos.call_args.args
    assert args[0] == 4242
    assert args[2:6] == (321, 123, 0, 0)
    assert args[6] & 0x0008  # SWP_NOREDRAW
    owner.move.assert_not_called()


def test_chibi_move_scales_monitor_offsets_and_uses_qt_for_dpi_change():
    _app()
    screen = SimpleNamespace(geometry=lambda: QRect(-1920, 240, 1280, 720), devicePixelRatio=lambda: 1.5)
    owner = SimpleNamespace(
        winId=lambda: 4242, move=Mock(), screen=lambda: screen, width=lambda: 240, height=lambda: 168,
    )
    _bind_live2d_methods(owner, "_move_chibi_window", "_logical_to_native_pos")
    set_pos = Mock(return_value=1)
    fake_ctypes = SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(SetWindowPos=set_pos)))
    with patch("fireflyccw.desktop.sys.platform", "win32"), patch("fireflyccw.desktop.ctypes", fake_ctypes), \
            patch.object(QApplication, "screenAt", return_value=screen) as screen_at:
        owner._move_chibi_window(QPoint(-1720, 320))
        screen_at.assert_called_once_with(QPoint(-1600, 404))
        set_pos.assert_called_once_with(4242, 0, -1620, 360, 0, 0, 0x001D)
        owner.move.assert_not_called()

        screen_at.return_value = SimpleNamespace(devicePixelRatio=lambda: 1.0, geometry=lambda: QRect(0, 0, 1920, 1080))
        owner._move_chibi_window(QPoint(-60, 320))
        assert screen_at.call_args.args == (QPoint(60, 404),)
        assert set_pos.call_count == 1
        owner.move.assert_called_once_with(QPoint(-60, 320))


def test_click_through_frame_change_suppresses_redraw():
    user32 = SimpleNamespace(GetWindowLongW=Mock(return_value=0), SetWindowLongW=Mock(), SetWindowPos=Mock())
    fake_ctypes = SimpleNamespace(windll=SimpleNamespace(user32=user32))
    with patch("fireflyccw.desktop.sys.platform", "win32"), patch("fireflyccw.desktop.ctypes", fake_ctypes):
        _apply_click_through_win32(SimpleNamespace(winId=lambda: 4242), True)
    flags = user32.SetWindowPos.call_args.args[-1]
    assert flags & 0x0020  # SWP_FRAMECHANGED
    assert flags & 0x0008  # SWP_NOREDRAW


def test_chibi_life_places_window_through_shared_mover():
    moved = []
    owner = SimpleNamespace(
        _move_chibi_window=lambda pos: moved.append(pos),
        move=Mock(),
    )
    life = SimpleNamespace(owner=owner, _placed_target=None, _previous_placed=None)
    ChibiLife._place(life, QPointF(34.6, 78.2))
    assert moved == [QPoint(35, 78)]
    assert life._placed_target == QPoint(35, 78)
    owner.move.assert_not_called()


def test_chibi_travel_defers_repaint_mask_and_focus_until_stopped():
    owner = SimpleNamespace(
        form="chibi", ready=True, isVisible=lambda: True, view=Mock(), command=Mock(),
        _schedule_mood_reset=Mock(), _hit_mask_motion_timer=_FakeTimer(),
        _hit_mask_refresh_timer=_FakeTimer(), _cursor_global_pos=Mock(), mouse_follow_range=1,
    )
    _bind_live2d_methods(
        owner, "set_mood", "_is_drag_in_progress", "_sync_hit_mask_motion_timer",
        "_request_hit_mask", "_schedule_hit_mask_refresh", "_poll_global_mouse_focus",
    )
    life = owner.life = SimpleNamespace(
        owner=owner, mode="follow", timer=_FakeTimer(), _peek_flipped=False, postpone=Mock(),
    )
    life.stop = ChibiLife.stop.__get__(life)
    owner._hit_mask_motion_timer.start()
    for mood in ("walkLeft", "runRight"):
        owner.set_mood(mood)
        owner.command.assert_called_with("setMood", mood)
        assert not owner._hit_mask_motion_timer.isActive()
        owner._request_hit_mask(force=True)
        owner._poll_global_mouse_focus()
    owner.view.update.assert_not_called()
    owner.view.page.assert_not_called()
    owner._cursor_global_pos.assert_not_called()
    assert owner._hit_mask_force_refresh
    assert not owner._hit_mask_refresh_timer.isActive()

    owner.set_mood("idle")
    assert life.mode == ""
    owner.view.update.assert_called_once()
    assert owner._hit_mask_refresh_timer.starts == [150]
    owner._request_hit_mask()
    assert "getHitMask(true)" in owner.view.page.return_value.runJavaScript.call_args.args[0]
    assert not owner._hit_mask_force_refresh

    life.mode = "peek"
    life.stop()
    life.stop()
    assert owner._hit_mask_refresh_timer.starts == [150, 150]


def test_live2d_move_event_throttles_bubble_reposition():
    bubble = Mock()
    bubble.isVisible.return_value = True
    bar = Mock()
    bar.isVisible.return_value = True
    bubble_timer = _FakeTimer()
    owner = SimpleNamespace(
        speech_bubble=bubble,
        live_watch_bar=bar,
        _bubble_reposition_timer=bubble_timer,
        _last_bubble_reposition_at=0.0,
        _BUBBLE_REPOSITION_MS=Live2DWindow._BUBBLE_REPOSITION_MS,
    )
    _bind_live2d_methods(owner, "_schedule_bubble_reposition", "_flush_bubble_reposition", "_reposition_live_watch_bar")

    with patch("fireflyccw.desktop.time.monotonic", side_effect=[5.0, 5.002, 5.004, 5.006, 5.020, 5.021]):
        owner._schedule_bubble_reposition(immediate=False)
        owner._schedule_bubble_reposition(immediate=False)
        owner._schedule_bubble_reposition(immediate=False)
        owner._schedule_bubble_reposition(immediate=False)
        assert bubble.reposition.call_count == 1
        assert bar.reposition.call_count == 1
        assert bubble_timer.active is True

        bubble_timer.active = False
        owner._flush_bubble_reposition()
        assert bubble.reposition.call_count == 2
        assert bar.reposition.call_count == 2

        owner._schedule_bubble_reposition(immediate=True)
        assert bubble.reposition.call_count == 3
        assert bar.reposition.call_count == 3

    bubble.isVisible.return_value = False
    with patch("fireflyccw.desktop.time.monotonic", side_effect=[5.023, 5.040]):
        owner._schedule_bubble_reposition()
        assert bubble_timer.active and bar.reposition.call_count == 3
        owner._flush_bubble_reposition()
        assert bar.reposition.call_count == 4
        assert bubble.reposition.call_count == 3


def test_live2d_native_sizemove_pauses_and_resumes_view_updates():
    if sys.platform != "win32":
        return
    import ctypes.wintypes

    _app()
    commands = []
    view = Mock()
    bubble = Mock()
    bubble.isVisible.return_value = True
    position_timer = _FakeTimer()
    focus_timer = _FakeTimer()
    guard_timer = _FakeTimer()
    bubble_timer = _FakeTimer()

    class _DummyWindow(Live2DWindow):
        def __init__(self):
            QWidget.__init__(self)
            self.ready = True
            self.check = False
            self.view = view
            self.speech_bubble = bubble
            self._focus_timer = focus_timer
            self._pending_focus = (4.0, 5.0)
            self._position_save_timer = position_timer
            self._bubble_reposition_timer = bubble_timer
            self._last_bubble_reposition_at = 0.0
            self._system_move_active = False
            self._system_move_pending = True
            self._system_move_guard_timer = guard_timer
            self._drag_optimizing = False
            self._drag_move_timer = _FakeTimer()
            self.tap_timer = _FakeTimer()
            self.press_position = None
            self.window_position = None
            self.dragged = False
            self.pending_tap = None

        def command(self, method, *args):
            commands.append((method, args))

        def closeEvent(self, event):
            QWidget.closeEvent(self, event)

    win = _DummyWindow()
    try:
        win.show()
        bubble.reposition.reset_mock()
        hwnd = int(win.winId())
        user32 = ctypes.windll.user32
        user32.SendMessageW(hwnd, Live2DWindow._WM_ENTERSIZEMOVE, 0, 0)
        assert win._system_move_active is True
        assert win._system_move_pending is False
        assert win._drag_optimizing is True
        assert win._pending_focus is None
        view.setUpdatesEnabled.assert_called_with(False)
        assert commands == [("setPaused", (True,))]

        user32.SendMessageW(hwnd, Live2DWindow._WM_EXITSIZEMOVE, 0, 0)
        assert win._system_move_active is False
        assert win._drag_optimizing is False
        view.setUpdatesEnabled.assert_called_with(True)
        view.update.assert_called_once()
        bubble.reposition.assert_called_once()
        assert commands == [("setPaused", (True,)), ("setPaused", (False,))]
    finally:
        win.close()


def test_live2d_mood_sync_discards_stale_callbacks_after_set_mood():
    callbacks = []
    menu = Mock()
    page = SimpleNamespace(runJavaScript=lambda _script, cb: callbacks.append(cb))
    reset_timer = _FakeTimer()
    owner = SimpleNamespace(
        ready=True,
        current_mood="idle",
        desktop_menu=menu,
        view=SimpleNamespace(page=lambda: page),
        _mood_reset_timer=reset_timer,
        _mood_sync_generation=0,
        command=Mock(),
        _schedule_mood_reset=Mock(),
    )
    _bind_live2d_methods(owner, "set_mood", "request_mood_sync", "_sync_menu_mood")

    # Poll starts while mood is idle (generation 0).
    owner.request_mood_sync()
    assert len(callbacks) == 1
    stale_cb = callbacks[0]

    # User picks happy before stale poll callback arrives (generation 1).
    owner.set_mood("happy")
    assert owner.current_mood == "happy"
    assert owner._mood_sync_generation == 1
    menu.sync_mood.assert_called_once_with("happy")

    # Stale callback from generation 0 arrives with "idle" -> MUST be ignored.
    stale_cb("idle")
    assert owner.current_mood == "happy"
    assert menu.sync_mood.call_count == 1

    # Fresh poll at generation 1 arrives -> accepted.
    owner.request_mood_sync()
    callbacks[1]("sad")
    assert owner.current_mood == "sad"
    assert menu.sync_mood.call_args_list[-1].args == ("sad",)
