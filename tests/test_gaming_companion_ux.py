from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, QTimer, Qt
from PySide6.QtWidgets import QApplication, QWidget

import fireflyccw.desktop as desktop_mod
from fireflyccw.desktop import (
    FireflyDesktopMenu,
    FireflyLiveWatchBar,
    FireflySpeechBubble,
    Live2DWindow,
    _apply_click_through_win32,
    _raise_topmost_noactivate,
)
from fireflyccw.preferences import (
    PreferencesBridge,
    normalize_mouse_follow_range,
    parse_overlay_hotkey,
)


class _StubDesktopOwner(QWidget):
    always_on_top = True
    current_mood = "idle"
    ready = True

    def __init__(self):
        super().__init__()
        self.speech_bubble = None
        self.live_watch_bar = None
        self.desktop_menu = None
        self.conversation_window = None
        self.screen_companion = None
        self._notifying_live_watch = False
        self._was_live_watch_active = False
        self._bubble_present_seq = 0
        self._voice_sync_timer = None
        self._reply_present_seq = 0
        self._reply_voice_sync_timer = None
        self.live_active = False
        self.shown_bubbles: list[dict] = []
        self.mood_calls: list[str] = []
        self.speak_calls: list[dict] = []
        self.speak_returns = True

    def current_theme(self):
        return "dark"

    def current_accent(self):
        return "#5ce5c2"

    def is_live_watch_active(self):
        return self.live_active

    def toggle_live_watch(self):
        self.live_active = not self.live_active
        return self.live_active

    def set_live_watch_paused(self, _paused: bool):
        pass

    def set_live_watch_pace(self, _pace: str):
        pass

    def _open_live_watch_ask(self):
        pass

    def stop_live_watch(self):
        self.live_active = False

    def set_mood(self, mood: str):
        self.mood_calls.append(mood)

    def _continue_in_chat(self, *_args):
        pass

    def _send_bubble_reply(self, *_args):
        pass

    def snooze_screen_companion(self, *_args):
        pass

    def _speak_companion(self, message: str, *, mood: str = "", source_id: str = "companion", on_ready=None) -> bool:
        self.speak_calls.append({"message": message, "mood": mood, "source_id": source_id, "on_ready": on_ready})
        return self.speak_returns

    def show_speech_bubble(self, message: str, **kwargs):
        self.shown_bubbles.append({"message": message, **kwargs})


class _FakeBubble(QWidget):
    def __init__(self):
        super().__init__()
        self.messages: list[dict] = []
        self.replies: list[dict] = []

    def show_message(self, message: str, **kwargs):
        self.messages.append({"message": message, **kwargs})

    def update_reply(self, message: str, **kwargs):
        self.replies.append({"message": message, **kwargs})


class GamingCompanionUXTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _wait_ms(self, ms: int):
        deadline = time.monotonic() + ms / 1000.0
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)

    @unittest.skipUnless(desktop_mod.sys.platform == "win32", "Windows window activation")
    def test_live2d_and_background_menu_accept_clicks_without_activation(self):
        if self.app.platformName() != "windows":
            self.skipTest("Requires native Windows widgets")
        import ctypes

        with tempfile.TemporaryDirectory() as root, patch.object(desktop_mod.QWebEngineView, "load"):
            pet = Live2DWindow("about:blank", check=True, data_root=Path(root))
            self.addCleanup(pet.deleteLater)
            with patch.object(QApplication, "focusWindow", return_value=None):
                menu = FireflyDesktopMenu(pet)
            self.assertEqual(menu.windowType(), Qt.WindowType.Tool)
            for widget in (pet, menu):
                hwnd = int(widget.winId())
                # WM_MOUSEACTIVATE for a client-area click must return MA_NOACTIVATE.
                result = ctypes.windll.user32.SendMessageW(hwnd, 0x0021, hwnd, 0x02010001)
                self.assertEqual(result, 3)
                self.assertFalse(widget.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))

            with patch.object(menu, "_dismiss_keys", side_effect=[{2}, {2}, set(), {0x1B}]):
                menu.show()
                menu._check_dismiss()
                self.assertTrue(menu.isVisible())
                menu._check_dismiss()
                menu._check_dismiss()
                self.assertFalse(menu.isVisible())

    def test_desktop_menu_toggle_live_watch_closes_only_when_activating(self):
        owner = _StubDesktopOwner()
        menu = FireflyDesktopMenu(owner)
        menu.show()
        self.app.processEvents()
        self.assertTrue(menu.isVisible())

        # Turning ON closes menu so foreground returns to user's game immediately
        menu._toggle_live_watch()
        self.app.processEvents()
        self.assertTrue(owner.live_active)
        self.assertFalse(menu.isVisible())

        # Turning OFF keeps menu visible for further toggles
        menu.show()
        self.app.processEvents()
        menu._toggle_live_watch()
        self.app.processEvents()
        self.assertFalse(owner.live_active)
        self.assertTrue(menu.isVisible())
        menu.close()
        owner.close()

    def test_live_watch_state_changed_shows_non_blocking_startup_toast_once(self):
        owner = _StubDesktopOwner()
        Live2DWindow._on_live_watch_state_changed(
            owner,
            {"active": True, "scope": "screen", "buffered_frames": 0, "span_seconds": 0, "pace": "normal"},
        )
        self.assertEqual(len(owner.shown_bubbles), 1)
        toast = owner.shown_bubbles[0]
        self.assertIn("一起看已开启", toast["message"])
        self.assertFalse(toast["interactive"])
        self.assertFalse(toast["speak"])
        self.assertFalse(toast["sync_with_voice"])

        # Subsequent frame buffer updates while still active must NOT re-show toast
        Live2DWindow._on_live_watch_state_changed(
            owner,
            {"active": True, "scope": "screen", "buffered_frames": 3, "span_seconds": 5, "pace": "normal"},
        )
        self.assertEqual(len(owner.shown_bubbles), 1)

        # Stopping and locking a specific window shows locked-window startup toast once
        Live2DWindow._on_live_watch_state_changed(owner, {"active": False})
        Live2DWindow._on_live_watch_state_changed(
            owner,
            {"active": True, "scope": "window", "locked_title": "Elden Ring", "pace": "normal"},
        )
        self.assertEqual(len(owner.shown_bubbles), 2)
        self.assertIn("Elden Ring", owner.shown_bubbles[1]["message"])
        if owner.live_watch_bar is not None:
            owner.live_watch_bar.close()
        owner.close()

    def test_show_speech_bubble_voice_sync_timeout_fallback_and_no_double_show(self):
        owner = _StubDesktopOwner()
        bubble = _FakeBubble()
        owner.speech_bubble = bubble

        with patch.object(desktop_mod, "COMPANION_VOICE_SYNC_TIMEOUT_MS", 60):
            # Case 1: TTS stalls under game GPU load -> fallback timer shows bubble
            Live2DWindow.show_speech_bubble(owner, "这波操作帅呀！", mood="smile", sync_with_voice=True)
            self.assertEqual(len(bubble.messages), 0)
            self._wait_ms(120)
            self.assertEqual(len(bubble.messages), 1)
            self.assertEqual(bubble.messages[0]["message"], "这波操作帅呀！")

            # Late on_ready callback must NOT double-show
            late_cb = owner.speak_calls[-1]["on_ready"]
            late_cb()
            self.assertEqual(len(bubble.messages), 1)

            # Case 2: Fast on_ready fires before timeout -> shows once, timer ignored
            Live2DWindow.show_speech_bubble(owner, "Boss 要放大招了！", mood="watch", sync_with_voice=True)
            fast_cb = owner.speak_calls[-1]["on_ready"]
            fast_cb()
            self.assertEqual(len(bubble.messages), 2)
            self._wait_ms(100)
            self.assertEqual(len(bubble.messages), 2)

            # Case 3: Newer bubble supersedes older pending callback
            Live2DWindow.show_speech_bubble(owner, "旧消息", mood="idle", sync_with_voice=True)
            stale_cb = owner.speak_calls[-1]["on_ready"]
            Live2DWindow.show_speech_bubble(owner, "新消息", mood="smile", sync_with_voice=True)
            stale_cb()
            self.assertEqual(len(bubble.messages), 2)
            owner.speak_calls[-1]["on_ready"]()
            self.assertEqual(len(bubble.messages), 3)
            self.assertEqual(bubble.messages[-1]["message"], "新消息")

        bubble.close()
        owner.close()

    def test_bubble_reply_ready_voice_sync_timeout_fallback(self):
        owner = _StubDesktopOwner()
        bubble = _FakeBubble()
        bubble.show()
        self.app.processEvents()
        owner.speech_bubble = bubble

        with patch.object(desktop_mod, "COMPANION_VOICE_SYNC_TIMEOUT_MS", 60):
            Live2DWindow._on_bubble_reply_ready(
                owner,
                {"message": "刚才那下翻滚躲得很极限！", "mood": "smile", "quick_replies": ["再来一把"], "user_echo": "刚才怎么样"},
            )
            self.assertEqual(len(bubble.replies), 0)
            self._wait_ms(120)
            self.assertEqual(len(bubble.replies), 1)
            self.assertEqual(bubble.replies[0]["message"], "刚才那下翻滚躲得很极限！")
            # Late on_ready is ignored
            owner.speak_calls[-1]["on_ready"]()
            self.assertEqual(len(bubble.replies), 1)

        bubble.close()
        owner.close()

    def test_raise_topmost_noactivate_uses_swp_noactivate(self):
        calls = []
        fake_user32 = SimpleNamespace(SetWindowPos=lambda *args: calls.append(args) or 1)
        fake_ctypes = SimpleNamespace(windll=SimpleNamespace(user32=fake_user32))
        fake_widget = SimpleNamespace(isVisible=lambda: True, winId=lambda: 123456)

        with patch.object(desktop_mod.sys, "platform", "win32"), patch.object(desktop_mod, "ctypes", fake_ctypes):
            _raise_topmost_noactivate(fake_widget)

        self.assertEqual(len(calls), 1)
        hwnd, insert_after, _x, _y, _cx, _cy, flags = calls[0]
        self.assertEqual(hwnd, 123456)
        self.assertEqual(insert_after, -1)  # HWND_TOPMOST
        self.assertTrue(flags & 0x0010)  # SWP_NOACTIVATE

        # Non-Windows is a safe no-op
        with patch.object(desktop_mod.sys, "platform", "linux"):
            _raise_topmost_noactivate(fake_widget)
        self.assertEqual(len(calls), 1)

    def test_parse_overlay_hotkey_validation_and_normalization(self):
        self.assertEqual(parse_overlay_hotkey(""), ("", 0, 0))
        self.assertEqual(parse_overlay_hotkey("   "), ("", 0, 0))
        self.assertEqual(parse_overlay_hotkey("shift + ctrl + l"), ("Ctrl+Shift+L", 0x0002 | 0x0004, ord("L")))
        self.assertEqual(parse_overlay_hotkey("f9"), ("F9", 0, 0x78))
        self.assertEqual(parse_overlay_hotkey("alt+`"), ("Alt+`", 0x0001, 0xC0))
        self.assertEqual(parse_overlay_hotkey("ctrl+alt+9"), ("Ctrl+Alt+9", 0x0002 | 0x0001, ord("9")))

        for bad in ("l", "Shift+L", "Alt+F4", "Ctrl+Alt+Delete", "Ctrl+A+B", "Ctrl+UnknownKey", "Ctrl+"):
            with self.assertRaises(ValueError, msg=f"expected rejection for {bad}"):
                parse_overlay_hotkey(bad)

    def test_apply_click_through_win32_toggles_ws_ex_transparent(self):
        state = {"style": 0x00080000}
        set_long_calls = []
        set_pos_calls = []
        fake_user32 = SimpleNamespace(
            GetWindowLongW=lambda hwnd, idx: state["style"],
            SetWindowLongW=lambda hwnd, idx, val: (
                set_long_calls.append((hwnd, idx, val)),
                state.__setitem__("style", val),
            )[0],
            SetWindowPos=lambda *args: set_pos_calls.append(args) or 1,
        )
        fake_ctypes = SimpleNamespace(windll=SimpleNamespace(user32=fake_user32))
        fake_widget = SimpleNamespace(winId=lambda: 778899)

        with patch.object(desktop_mod.sys, "platform", "win32"), patch.object(desktop_mod, "ctypes", fake_ctypes):
            _apply_click_through_win32(fake_widget, True)
            self.assertTrue(state["style"] & desktop_mod._WS_EX_TRANSPARENT)
            self.assertTrue(state["style"] & desktop_mod._WS_EX_LAYERED)
            self.assertTrue(state["style"] & desktop_mod._WS_EX_NOACTIVATE)
            self.assertEqual(len(set_long_calls), 1)
            self.assertEqual(len(set_pos_calls), 1)
            self.assertTrue(set_pos_calls[0][-1] & desktop_mod._SWP_FRAMECHANGED)

            _apply_click_through_win32(fake_widget, False)
            self.assertFalse(state["style"] & desktop_mod._WS_EX_TRANSPARENT)
            self.assertTrue(state["style"] & desktop_mod._WS_EX_LAYERED)
            self.assertEqual(len(set_long_calls), 2)
            self.assertEqual(len(set_pos_calls), 2)

        with patch.object(desktop_mod.sys, "platform", "linux"):
            _apply_click_through_win32(fake_widget, True)
        self.assertEqual(len(set_long_calls), 2)

    def test_bubble_and_live_watch_bar_click_through_and_opacity(self):
        owner = _StubDesktopOwner()
        owner.overlay_click_through = False
        owner.overlay_opacity = 70
        owner.resize(300, 210)
        owner.move(400, 300)

        bubble = FireflySpeechBubble(owner)
        bar = FireflyLiveWatchBar(owner)
        self.addCleanup(bubble.close)
        self.addCleanup(bar.close)
        self.addCleanup(owner.close)

        with patch.object(desktop_mod, "_apply_click_through_win32") as win32_mock:
            bubble.show_message("Boss 抬手了！", interactive=True, quick_replies=["躲开了"])
            bar.update_state({"active": True, "scope": "screen", "buffered_frames": 2, "span_seconds": 4, "pace": "normal"})
            self.app.processEvents()

            self.assertAlmostEqual(bar.windowOpacity(), 0.7, places=2)
            self.assertFalse(bool(bubble.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            self.assertFalse(bool(bar.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            self.assertFalse(bubble.lock_badge.isVisible())
            self.assertTrue(bubble.reply_row.isVisible())
            self.assertTrue(bubble.footer.isVisible())

            # Enable click-through on both overlays; Live2D owner remains unaffected
            bubble.set_click_through(True)
            bar.set_click_through(True)
            self.app.processEvents()

            self.assertTrue(bool(bubble.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            self.assertTrue(bubble.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            self.assertTrue(bubble.lock_badge.isVisible())
            self.assertFalse(bubble.close_btn.isVisible())
            self.assertFalse(bubble.reply_row.isVisible())
            self.assertFalse(bubble.footer.isVisible())
            self.assertFalse(bubble.quick_replies.isVisible())
            self.assertTrue(bool(bar.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            self.assertTrue(bar.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            self.assertTrue(bar.lock_label.isVisible())
            self.assertFalse(bool(owner.windowFlags() & Qt.WindowType.WindowTransparentForInput))

            # Editing is blocked while locked in click-through mode
            bubble._begin_editing(activate=True)
            self.assertFalse(bubble._editing)

            # Toggling always_on_top preserves click-through on the live-watch bar
            bar.set_always_on_top(False)
            self.assertTrue(bool(bar.windowFlags() & Qt.WindowType.WindowTransparentForInput))

            # Opacity updates independently of click-through
            bubble.set_overlay_opacity(45)
            bar.set_overlay_opacity(45)
            self.assertAlmostEqual(bubble.windowOpacity(), 0.45, places=2)
            self.assertAlmostEqual(bar.windowOpacity(), 0.45, places=2)
            bubble.show_message("更新消息保留透明度", interactive=True)
            self.assertAlmostEqual(bubble.windowOpacity(), 0.45, places=2)

            # Unlocking click-through restores interactive bubble controls
            bubble.set_click_through(False)
            bar.set_click_through(False)
            self.app.processEvents()
            self.assertFalse(bool(bubble.windowFlags() & Qt.WindowType.WindowTransparentForInput))
            self.assertFalse(bubble.lock_badge.isVisible())
            self.assertTrue(bubble.close_btn.isVisible())
            self.assertTrue(bubble.reply_row.isVisible())
            self.assertTrue(bubble.footer.isVisible())
            self.assertFalse(bar.lock_label.isVisible())
            self.assertTrue(win32_mock.called)

    def test_desktop_menu_controls_overlay_click_through_and_opacity(self):
        owner = _StubDesktopOwner()
        owner.overlay_click_through = False
        owner.overlay_opacity = 100
        owner.overlay_toggle_hotkey = "Ctrl+Shift+L"

        def _toggle_ct():
            owner.overlay_click_through = not owner.overlay_click_through
            return owner.overlay_click_through

        def _set_op(val):
            owner.overlay_opacity = max(25, min(100, int(val)))
            return owner.overlay_opacity

        owner.toggle_overlay_click_through = _toggle_ct
        owner.set_overlay_opacity = _set_op

        menu = FireflyDesktopMenu(owner)
        self.addCleanup(menu.close)
        self.addCleanup(owner.close)

        self.assertEqual(menu.opacity_label.text(), "100%")
        self.assertFalse(bool(menu.click_through_btn.property("active")))
        self.assertIn("Ctrl+Shift+L", menu.click_through_btn.toolTip())

        menu._toggle_click_through()
        self.assertTrue(owner.overlay_click_through)
        self.assertTrue(bool(menu.click_through_btn.property("active")))

        menu._step_opacity(-10)
        self.assertEqual(owner.overlay_opacity, 90)
        self.assertEqual(menu.opacity_label.text(), "90%")

        menu._step_opacity(-100)
        self.assertEqual(owner.overlay_opacity, 25)
        self.assertEqual(menu.opacity_label.text(), "25%")

        menu._step_opacity(10)
        self.assertEqual(owner.overlay_opacity, 30)
        self.assertEqual(menu.opacity_label.text(), "30%")

    def test_preferences_bridge_overlay_settings_and_hotkey_conflict(self):
        class _DesktopStub:
            def __init__(self, *, reject_hotkey: bool = False):
                self.overlay_click_through = False
                self.overlay_opacity = 100
                self.overlay_toggle_hotkey = ""
                self.reject_hotkey = reject_hotkey
                self.calls = []

            def set_overlay_click_through(self, enabled, *, persist=True):
                self.overlay_click_through = bool(enabled)
                self.calls.append(("ct", enabled, persist))

            def set_overlay_opacity(self, opacity, *, persist=True):
                self.overlay_opacity = int(opacity)
                self.calls.append(("op", opacity, persist))

            def set_overlay_hotkey(self, spec, *, persist=True):
                self.calls.append(("hk", spec, persist))
                if self.reject_hotkey and spec:
                    return False, "已被占用"
                self.overlay_toggle_hotkey = spec
                return True, ""

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            desktop = _DesktopStub()
            bridge = PreferencesBridge(None, root=root, desktop=desktop)
            res = json.loads(bridge.setOverlaySettings(json.dumps({
                "click_through": True,
                "opacity": 60,
                "hotkey": "ctrl+shift+l",
            })))
            self.assertTrue(res["ok"])
            self.assertTrue(res["preferences"]["overlay_click_through"])
            self.assertEqual(res["preferences"]["overlay_opacity"], 60)
            self.assertEqual(res["preferences"]["overlay_toggle_hotkey"], "Ctrl+Shift+L")
            self.assertTrue(desktop.overlay_click_through)
            self.assertEqual(desktop.overlay_opacity, 60)
            self.assertEqual(desktop.overlay_toggle_hotkey, "Ctrl+Shift+L")

            # Invalid opacity & reserved hotkey rejected
            self.assertFalse(json.loads(bridge.setOverlaySettings(json.dumps({"opacity": 10})))["ok"])
            self.assertFalse(json.loads(bridge.setOverlaySettings(json.dumps({"hotkey": "Alt+F4"})))["ok"])

            # Hotkey registration failure does not overwrite persisted hotkey
            desktop.reject_hotkey = True
            busy = json.loads(bridge.setOverlaySettings(json.dumps({"hotkey": "Alt+F9"})))
            self.assertFalse(busy["ok"])
            self.assertEqual(bridge.current()["overlay_toggle_hotkey"], "Ctrl+Shift+L")

            # Desktop sync updates preferences.ini and emits changed
            emitted = []
            bridge.changed.connect(emitted.append)
            bridge.sync_overlay_from_desktop(click_through=False, opacity=80)
            self.assertTrue(emitted)

            # Values persist across bridge recreation
            bridge2 = PreferencesBridge(None, root=root, desktop=None)
            snap = bridge2.current()
            self.assertFalse(snap["overlay_click_through"])
            self.assertEqual(snap["overlay_opacity"], 80)
            self.assertEqual(snap["overlay_toggle_hotkey"], "Ctrl+Shift+L")

    def test_live2d_overlay_hotkey_registration_rollback_and_toast(self):
        owner = _StubDesktopOwner()
        owner.check = False
        owner.data_root = Path(tempfile.mkdtemp())
        owner.overlay_click_through = False
        owner.overlay_opacity = 100
        owner.overlay_toggle_hotkey = ""
        owner._registered_hotkey_hwnd = 0
        owner._registered_hotkey_spec = ""
        owner._OVERLAY_HOTKEY_ID = desktop_mod._OVERLAY_HOTKEY_ID
        owner._sync_overlay_menu = lambda: None
        owner._persist_overlay_settings = lambda **kwargs: None
        owner._unregister_overlay_hotkey = lambda: Live2DWindow._unregister_overlay_hotkey(owner)
        owner._sync_overlay_hotkey_registration = lambda: Live2DWindow._sync_overlay_hotkey_registration(owner)
        owner.set_overlay_click_through = (
            lambda enabled, **kwargs: Live2DWindow.set_overlay_click_through(owner, enabled, **kwargs)
        )
        owner.toggle_overlay_click_through = (
            lambda **kwargs: Live2DWindow.toggle_overlay_click_through(owner, **kwargs)
        )
        self.addCleanup(owner.close)

        registered = []
        unregistered = []

        def _fake_reg(hwnd, hid, mods, vk):
            if vk == ord("X"):
                return False
            registered.append((hwnd, hid, mods, vk))
            return True

        def _fake_unreg(hwnd, hid):
            unregistered.append((hwnd, hid))
            return True

        with (
            patch.object(desktop_mod.sys, "platform", "win32"),
            patch.object(desktop_mod, "_register_global_hotkey_win32", side_effect=_fake_reg),
            patch.object(desktop_mod, "_unregister_global_hotkey_win32", side_effect=_fake_unreg),
        ):
            ok, err = Live2DWindow.set_overlay_hotkey(owner, "Ctrl+Shift+L", persist=False)
            self.assertTrue(ok, err)
            self.assertEqual(owner.overlay_toggle_hotkey, "Ctrl+Shift+L")
            self.assertEqual(len(registered), 1)
            self.assertEqual(registered[0][2], 0x0002 | 0x0004)
            self.assertEqual(registered[0][3], ord("L"))

            # Switching to an occupied hotkey fails and restores Ctrl+Shift+L
            ok2, err2 = Live2DWindow.set_overlay_hotkey(owner, "Ctrl+Shift+X", persist=False)
            self.assertFalse(ok2)
            self.assertIn("Ctrl+Shift+X", err2)
            self.assertEqual(owner.overlay_toggle_hotkey, "Ctrl+Shift+L")
            self.assertEqual(owner._registered_hotkey_spec, "Ctrl+Shift+L")

            # Toggling via hotkey when bubble is hidden shows a brief non-interactive toast
            Live2DWindow.toggle_overlay_click_through(owner, notify_toast=True)
            self.assertTrue(owner.overlay_click_through)
            self.assertEqual(len(owner.shown_bubbles), 1)
            self.assertIn("已锁定气泡穿透", owner.shown_bubbles[0]["message"])
            self.assertFalse(owner.shown_bubbles[0]["interactive"])

            # Clearing hotkey unregisters cleanly
            ok3, _ = Live2DWindow.set_overlay_hotkey(owner, "", persist=False)
            self.assertTrue(ok3)
            self.assertEqual(owner._registered_hotkey_spec, "")
            self.assertTrue(unregistered)

    def test_web_ui_overlay_settings_contract(self):
        web_dir = Path(desktop_mod.__file__).resolve().parent / "conversation" / "web"
        index_html = (web_dir / "index.html").read_text(encoding="utf-8")
        app_js = (web_dir / "app.js").read_text(encoding="utf-8")
        for element_id in (
            "avatar-overlay-click-through",
            "avatar-overlay-opacity",
            "avatar-overlay-opacity-value",
            "avatar-overlay-hotkey",
            "avatar-overlay-hotkey-clear",
            "avatar-mouse-follow-range",
            "avatar-mouse-follow-range-value",
        ):
            self.assertIn(element_id, index_html)
            self.assertIn(element_id, app_js)
        self.assertIn("setOverlaySettings", app_js)
        self.assertIn("setAvatarMouseFollowRange", app_js)

    def test_normalize_mouse_follow_range_and_preferences_bridge(self):
        self.assertEqual(normalize_mouse_follow_range(0), 0)
        self.assertEqual(normalize_mouse_follow_range(350), 350)
        self.assertEqual(normalize_mouse_follow_range(1500), 1500)
        self.assertEqual(normalize_mouse_follow_range(-1), -1)
        self.assertEqual(normalize_mouse_follow_range("-1"), -1)
        self.assertEqual(normalize_mouse_follow_range("450"), 450)
        for bad in (True, False, -2, 1501, "abc", None):
            self.assertIsNone(normalize_mouse_follow_range(bad), f"expected None for {bad!r}")

        class _DesktopStub:
            def __init__(self, ini_path: Path):
                self.mouse_follow_range = 0
                self.settings = QSettings(str(ini_path), QSettings.Format.IniFormat)

            def set_mouse_follow_range(self, value: int):
                self.mouse_follow_range = value
                self.settings.setValue("mouse_follow_range", value)
                self.settings.sync()
                return value

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            desktop = _DesktopStub(root / "desktop.ini")
            bridge = PreferencesBridge(None, root=root, desktop=desktop)
            self.assertEqual(bridge.current()["avatar_mouse_follow_range"], 0)

            ok_custom = json.loads(bridge.setAvatarMouseFollowRange(400))
            self.assertTrue(ok_custom["ok"])
            self.assertEqual(ok_custom["preferences"]["avatar_mouse_follow_range"], 400)
            self.assertEqual(desktop.mouse_follow_range, 400)

            ok_full = json.loads(bridge.setAvatarMouseFollowRange(-1))
            self.assertTrue(ok_full["ok"])
            self.assertEqual(ok_full["preferences"]["avatar_mouse_follow_range"], -1)
            self.assertEqual(desktop.mouse_follow_range, -1)

            bad_res = json.loads(bridge.setAvatarMouseFollowRange(2000))
            self.assertFalse(bad_res["ok"])
            self.assertEqual(desktop.mouse_follow_range, -1)

    def test_live2d_mouse_follow_range_tracks_extended_and_fullscreen_cursor(self):
        class _FakeLive2D(Live2DWindow):
            def __init__(self):
                QWidget.__init__(self)

            def moveEvent(self, event):
                QWidget.moveEvent(self, event)

            def resizeEvent(self, event):
                QWidget.resizeEvent(self, event)

            def hideEvent(self, event):
                if getattr(self, "_global_focus_timer", None) is not None:
                    self._global_focus_timer.stop()
                QWidget.hideEvent(self, event)

            def closeEvent(self, event):
                if getattr(self, "_global_focus_timer", None) is not None:
                    self._global_focus_timer.stop()
                event.accept()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            win = _FakeLive2D()
            win.setGeometry(400, 300, 200, 140)
            win.show()
            self.app.processEvents()
            self.addCleanup(win.close)

            commands = []
            cursor_pos = [QPoint(500, 370)]
            win.check = False
            win.ready = True
            win.mouse_follow_range = 0
            win.settings = QSettings(str(root / "desktop.ini"), QSettings.Format.IniFormat)
            win._FOCUS_THROTTLE_MS = 0
            win._focus_timer = QTimer(win)
            win._focus_timer.setSingleShot(True)
            win._pending_focus = None
            win._last_focus_at = 0.0
            win._global_focus_timer = QTimer(win)
            win._global_focus_timer.setInterval(50)
            win._global_focus_active = False
            win._last_polled_cursor_pos = None
            win._last_polled_window_geo = None
            win.command = lambda method, *args: commands.append((method, args))
            win._is_drag_in_progress = lambda: False
            win._cursor_global_pos = lambda: cursor_pos[0]

            # Default range 0: global timer stays off; leaveEvent resets focus
            win._sync_global_focus_timer()
            self.assertFalse(win._global_focus_timer.isActive())
            win.leaveEvent(QEvent(QEvent.Type.Leave))
            self.assertEqual(commands[-1], ("resetFocus", ()))

            # Extended range +300px: timer starts and tracks cursor 200px left of window
            commands.clear()
            cursor_pos[0] = QPoint(200, 370)  # 200px left of left edge (400)
            applied = win.set_mouse_follow_range(300)
            self.assertEqual(applied, 300)
            self.assertTrue(win._global_focus_timer.isActive())
            self.assertEqual(commands[-1][0], "focus")
            self.assertLess(commands[-1][1][0], 0)  # negative local x to the left of widget

            # Repeating poll with stationary cursor does not spam JS calls
            before = len(commands)
            win._poll_global_mouse_focus()
            self.assertEqual(len(commands), before)

            # leaveEvent must NOT reset focus when extended range covers the cursor
            win.leaveEvent(QEvent(QEvent.Type.Leave))
            self.assertNotEqual(commands[-1][0], "resetFocus")

            # Moving cursor outside +300px margin resets focus once
            cursor_pos[0] = QPoint(20, 370)  # 380px left of left edge
            win._poll_global_mouse_focus()
            self.assertEqual(commands[-1], ("resetFocus", ()))
            before_after_reset = len(commands)
            cursor_pos[0] = QPoint(10, 370)
            win._poll_global_mouse_focus()
            self.assertEqual(len(commands), before_after_reset)

            # Fullscreen (-1) follows cursor arbitrarily far away
            win.set_mouse_follow_range(-1)
            cursor_pos[0] = QPoint(3500, 1800)
            win._poll_global_mouse_focus()
            self.assertEqual(commands[-1][0], "focus")

            # Returning to default 0 stops timer and resets focus when cursor is outside
            win.set_mouse_follow_range(0)
            self.assertFalse(win._global_focus_timer.isActive())
            self.assertEqual(commands[-1], ("resetFocus", ()))
            self.assertEqual(int(win.settings.value("mouse_follow_range")), 0)


if __name__ == "__main__":
    unittest.main()
