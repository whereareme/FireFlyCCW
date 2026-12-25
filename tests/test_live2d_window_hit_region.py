"""Exercise Live2D window hit testing without starting WebEngine or changing native windows."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from fireflyccw.desktop import Live2DWindow
from fireflyccw.live2d.hit_mask import HitMask, encode_mask_bits


# Use an asymmetric silhouette so mirroring changes the result at the same cursor position.
FRAME = QRect(100, 100, 400, 280)
PET = QPoint(195, 235)
CORNER = QPoint(105, 105)
OUTSIDE = QPoint(0, 0)


def _payload(cells=None):
    if cells is None:
        cells = {(x, y) for x in range(3, 7) for y in range(3, 11)}
    return {
        "cols": 20, "rows": 14, "stageWidth": 800, "stageHeight": 560,
        "bits": encode_mask_bits(20, 14, cells), "opaqueRatio": len(cells) / 280, "version": 1,
    }


class _Timer:
    def __init__(self, interval=0):
        self.ms = interval
        self.active = False
        self.setInterval = Mock(side_effect=self._set_interval)

    def _set_interval(self, ms):
        self.ms = ms

    def interval(self):
        return self.ms

    def start(self, ms=None):
        if ms is not None:
            self.ms = ms
        self.active = True

    def stop(self):
        self.active = False

    def isActive(self):
        return self.active


@pytest.fixture
def native():
    with patch("fireflyccw.desktop._apply_click_through_win32") as apply:
        yield apply


@pytest.fixture
def window(native):
    win = SimpleNamespace(
        ready=True, check=False, mirrored=False, desktop_menu=None, press_position=None,
        _hit_mask=None, _pet_click_through=False, overlay_click_through=False,
        _hit_test_timer=_Timer(80), _hit_mask_refresh_timer=_Timer(), _hit_mask_motion_timer=_Timer(500),
        width=FRAME.width, height=FRAME.height, frameGeometry=lambda: FRAME, pos=FRAME.topLeft,
        mapFromGlobal=lambda point: point - FRAME.topLeft(), isVisible=Mock(return_value=True),
        _cursor_global_pos=Mock(return_value=PET), command=Mock(), view=Mock(),
        tap_timer=_Timer(), poll=_Timer(), deadline=_Timer(), setToolTip=Mock(),
        _cancel_pending_focus=Mock(), _end_drag_optimization=Mock(), _clear_drag_state=Mock(),
        show_menu=Mock(), conversation_requested=Mock(), scale=Mock(),
    )
    for name in (
        "_set_pet_click_through", "_is_desktop_menu_open", "_is_local_point_on_pet",
        "_sync_hit_click_through", "_poll_hit_region", "_sync_hit_test_timer",
        "_schedule_hit_mask_refresh", "_request_hit_mask", "_accept_hit_mask",
        "_sync_hit_mask_motion_timer", "_is_drag_in_progress", "_sync_overlay_menu",
    ):
        setattr(win, name, getattr(Live2DWindow, name).__get__(win))
    assert win._accept_hit_mask(json.dumps(_payload()))
    assert isinstance(win._hit_mask, HitMask)
    assert win._hit_test_timer.isActive()
    native.assert_not_called()
    return win


def test_bad_payload_preserves_last_valid_silhouette(window):
    previous = window._hit_mask
    for raw in (None, "{", {"cols": 8, "rows": 8, "bits": "bad"}, _payload(set()), _payload({(3, 3)})):
        assert not window._accept_hit_mask(raw)
        assert window._hit_mask is previous
        assert window._hit_test_timer.isActive()


def test_native_style_only_changes_on_transitions(window, native):
    assert not window._sync_hit_click_through(PET)
    assert window._sync_hit_click_through(CORNER)
    assert window._sync_hit_click_through(CORNER)
    assert window._sync_hit_click_through(OUTSIDE)
    assert not window._sync_hit_click_through(PET)
    assert window._sync_hit_click_through(OUTSIDE)
    assert native.call_args_list == [call(window, True), call(window, False), call(window, True)]


def test_always_on_top_reapplies_click_through_when_shown(window, native):
    window._cursor_global_pos.return_value = CORNER
    assert window._sync_hit_click_through()
    native.reset_mock()
    window._unregister_overlay_hotkey = Mock()
    window.setWindowFlag = Mock()
    window.speech_bubble = window.live_watch_bar = None
    window.settings = Mock()

    def show():
        window.setWindowFlag.assert_called_once_with(Qt.WindowType.WindowStaysOnTopHint, True)
        assert not window._pet_click_through
        window._sync_hit_click_through()

    window.show = show
    Live2DWindow.set_always_on_top(window, True)
    native.assert_called_once_with(window, True)
    assert window._pet_click_through


def test_mirror_updates_hit_region_without_requesting_another_mask(window, native):
    window._should_mirror_for_screen = Mock(return_value=True)
    window._schedule_bubble_reposition = Mock()
    assert not window._sync_hit_click_through()
    assert Live2DWindow._update_auto_mirror(window)
    native.assert_called_once_with(window, True)
    assert not window._sync_hit_click_through(QPoint(405, PET.y()))
    window.view.page.assert_not_called()


@pytest.mark.parametrize("override", [
    {"press_position": QPoint(0, 0)}, {"dragged": True}, {"_system_move_active": True},
    {"desktop_menu": SimpleNamespace(isVisible=lambda: True)},
    {"ready": False}, {"_hit_mask": None}, {"check": True},
])
def test_interaction_and_fallback_states_restore_input(window, native, override):
    assert window._sync_hit_click_through(CORNER)
    vars(window).update(override)
    assert not window._sync_hit_click_through(CORNER)
    assert not window._sync_hit_click_through(OUTSIDE)
    assert native.call_args_list == [call(window, True), call(window, False)]
    if not window.ready or window.check or window._hit_mask is None:
        assert window._is_local_point_on_pet(5, 5)


@pytest.mark.parametrize("handler, button", [
    (Live2DWindow.mousePressEvent, Qt.MouseButton.LeftButton),
    (Live2DWindow.mousePressEvent, Qt.MouseButton.RightButton),
    (Live2DWindow.mouseDoubleClickEvent, Qt.MouseButton.LeftButton),
    (Live2DWindow.wheelEvent, Qt.MouseButton.NoButton),
])
def test_events_only_act_on_silhouette(window, handler, button):
    def dispatch(point):
        window._cursor_global_pos.return_value = point
        event = Mock()
        event.button.return_value = button
        event.position.return_value = QPointF(point - FRAME.topLeft())
        event.globalPosition.return_value = QPointF(point)
        event.angleDelta.return_value = QPoint(0, 120)
        handler(window, event)
        return event

    dispatch(CORNER).ignore.assert_called_once()
    assert window._pet_click_through
    assert window.press_position is None
    window.show_menu.assert_not_called()
    window.conversation_requested.emit.assert_not_called()
    window.scale.assert_not_called()

    event = dispatch(PET)
    event.ignore.assert_not_called()
    if handler is Live2DWindow.wheelEvent:
        window.scale.assert_called_once_with(1.08)
    elif handler is Live2DWindow.mouseDoubleClickEvent:
        event.accept.assert_called_once()
        window.conversation_requested.emit.assert_called_once()
    elif button == Qt.MouseButton.RightButton:
        window.show_menu.assert_called_once_with(PET)
    else:
        assert window.press_position == PET
        assert not window._pet_click_through


def test_poll_intervals_follow_distance_and_load(window):
    timer = window._hit_test_timer
    for point, low_load, expected in [
        (PET, False, 16), (QPoint(52, 100), False, 16), (QPoint(51, 100), False, 80),
        (OUTSIDE, True, 120), (QPoint(52, 100), True, 33), (PET, True, 33),
    ]:
        window._cursor_global_pos.return_value = point
        window._low_load = low_load
        window._poll_hit_region()
        assert timer.interval() == expected
    assert timer.setInterval.call_args_list == [call(16), call(80), call(120), call(33)]


def test_refresh_coalesces_force_and_accepts_callback_on_stub(window):
    window._schedule_hit_mask_refresh(150, force=True)
    window._schedule_hit_mask_refresh(300)
    assert window._hit_mask_refresh_timer.interval() == 300
    run_js = window.view.page().runJavaScript
    window._request_hit_mask()
    script, callback = run_js.call_args.args
    assert "api.getHitMask(true)" in script
    assert not window._hit_mask_force_refresh
    window._cursor_global_pos.return_value = CORNER
    with patch("fireflyccw.desktop.isValid") as is_valid:
        callback(json.dumps(_payload()))
    is_valid.assert_not_called()
    assert window._pet_click_through


def test_mood_refresh_forces_resampling_after_settle(window):
    Live2DWindow._refresh_mood_hit_mask(window, "smile")
    assert window._hit_mask_refresh_timer.interval() == 300
    window._request_hit_mask()
    assert "api.getHitMask(true)" in window.view.page().runJavaScript.call_args.args[0]
    assert window._hit_mask_motion_timer.isActive()
    Live2DWindow._refresh_mood_hit_mask(window, "idle")
    assert not window._hit_mask_motion_timer.isActive()


def test_motion_timer_forces_fresh_masks_and_ignores_callbacks_after_widget_deletion(tmp_path):
    _app = QApplication.instance() or QApplication([])
    with patch("fireflyccw.desktop.QWebEngineView"), patch("fireflyccw.desktop.Live2DPage"):
        pet = Live2DWindow("about:blank", check=True, data_root=tmp_path)
    try:
        pet.check = False
        pet.ready = True
        pet.isVisible = Mock(return_value=True)
        accept = pet._accept_hit_mask = Mock()
        run_js = pet.view.page().runJavaScript
        pet._sync_hit_mask_motion_timer("smile")
        timer = pet._hit_mask_motion_timer
        assert timer.isActive() and timer.interval() == 500
        timer.timeout.emit()
        timer.timeout.emit()
        first, second = run_js.call_args_list
        assert "api.getHitMask(true)" in first.args[0]
        assert "api.getHitMask(true)" in second.args[0]
        first.args[1]("current")
        accept.assert_called_once_with("current")
    finally:
        delete(pet)
    second.args[1]("late")
    accept.assert_called_once_with("current")


def test_ready_requests_initial_and_settled_masks_only_once(window):
    window.ready = False
    window.skin = "classic"
    window._update_auto_mirror = Mock()
    window._schedule_hit_mask_refresh = Mock()
    with patch("fireflyccw.desktop.QTimer.singleShot") as single_shot:
        for _ in range(2):
            Live2DWindow.accept_state(window, '{"ready": true, "frames": 3}')
    window._schedule_hit_mask_refresh.assert_called_once_with(0, force=True)
    single_shot.assert_called_once()
    delay, refresh = single_shot.call_args.args
    assert delay == 450
    refresh()
    assert window._schedule_hit_mask_refresh.call_args_list == [call(0, force=True)] * 2


def test_hidden_window_stops_polling_and_invalidates_pending_mask(window):
    window._sync_hit_click_through(CORNER)
    window._request_hit_mask()
    callback = window.view.page().runJavaScript.call_args.args[1]
    previous = window._hit_mask
    window.isVisible.return_value = False
    Live2DWindow._stop_hit_testing(window)
    callback(json.dumps(_payload()))
    assert window._hit_mask is previous
    assert not window._pet_click_through
    assert not window._hit_test_timer.isActive()
    window.isVisible.return_value = True
    window._sync_hit_test_timer()
    assert window._hit_test_timer.isActive()


@pytest.mark.parametrize("action", [Live2DWindow.failed, Live2DWindow._recover_renderer])
def test_renderer_reset_disables_click_through_and_discards_late_callbacks(window, native, action):
    window._sync_hit_mask_motion_timer("watch")
    window._schedule_hit_mask_refresh(250, force=True)
    window._request_hit_mask()
    callback = window.view.page().runJavaScript.call_args.args[1]
    assert window._sync_hit_click_through(CORNER)
    action(window, "broken")
    callback(json.dumps(_payload()))
    assert window._hit_mask is None
    assert not window._pet_click_through
    native.assert_called_with(window, False)
    assert not window._hit_test_timer.isActive()
    assert not window._hit_mask_refresh_timer.isActive()
    assert not window._hit_mask_motion_timer.isActive()


def test_overlay_click_through_is_independent_from_pet_click_through(window, native):
    window.speech_bubble = Mock()
    window.live_watch_bar = Mock()
    window._sync_hit_click_through(CORNER)
    assert not window.overlay_click_through
    Live2DWindow.set_overlay_click_through(window, True, persist=False)
    window._sync_hit_click_through(PET)
    assert window.overlay_click_through
    assert not window._pet_click_through
    window.speech_bubble.set_click_through.assert_called_once_with(True)
    window.live_watch_bar.set_click_through.assert_called_once_with(True)
    assert native.call_args_list == [call(window, True), call(window, False)]


def test_hidden_cursor_in_fps_game_forces_click_through_and_blocks_context_menu(window, native):
    with patch("fireflyccw.desktop._is_system_cursor_hidden_win32", return_value=True):
        assert window._sync_hit_click_through(PET)
        assert window._pet_click_through
        right_click = SimpleNamespace(
            button=lambda: Qt.MouseButton.RightButton,
            position=lambda: QPointF(PET - FRAME.topLeft()),
            globalPosition=lambda: QPointF(PET),
            ignore=Mock(),
        )
        Live2DWindow.mousePressEvent(window, right_click)
        right_click.ignore.assert_called_once()
        window.show_menu.assert_not_called()

        wheel = SimpleNamespace(
            position=lambda: QPointF(PET - FRAME.topLeft()),
            angleDelta=lambda: QPoint(0, 120),
            ignore=Mock(),
        )
        Live2DWindow.wheelEvent(window, wheel)
        wheel.ignore.assert_called_once()
        window.scale.assert_not_called()

        # Defense in depth: show_menu itself refuses to open while cursor is hidden.
        window.desktop_menu = None
        Live2DWindow.show_menu(window, PET)
        assert window.desktop_menu is None

    # Once the player shows the cursor again (Esc/Tab/menu), the pet becomes interactive.
    with patch("fireflyccw.desktop._is_system_cursor_hidden_win32", return_value=False):
        assert not window._sync_hit_click_through(PET)
        assert not window._pet_click_through
    assert native.call_args_list == [call(window, True), call(window, False)]
