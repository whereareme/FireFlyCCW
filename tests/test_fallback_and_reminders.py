"""Tests for automatic fallback model support and task reminder fixes/UI upgrades."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ConfigDict
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

from fireflyccw.api_profiles import ApiProfiles
from fireflyccw.conversation.window import ConversationWindow, RequestWorker
from fireflyccw.reminders import Reminder, ReminderDialog, _load
from fireflyccw.runtime import resolve_fallback_model
from fireflyccw.settings import SettingsBridge
from fireflyccw.smoke import OfflineModel


def _qt_app():
    if QApplication.instance() is None:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication.instance() or QApplication([])
    return app


class _FailingChatModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    model_name: str = "primary-broken"
    profile: dict = {"max_input_tokens": 128000}

    @property
    def _llm_type(self) -> str:
        return "failing-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise RuntimeError("503 Service Unavailable: upstream overloaded")


class _SucceedingChatModel(BaseChatModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    model_name: str = "fallback-healthy"
    reply_text: str = "兜底模型已经顺利接管回复啦。"
    profile: dict = {"max_input_tokens": 128000}

    @property
    def _llm_type(self) -> str:
        return "succeeding-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.reply_text))])


class FallbackModelTests(unittest.TestCase):
    def test_api_profiles_and_settings_bridge_manage_fallback_selection(self):
        app = _qt_app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = SettingsBridge(None, path=root / ".env", environ={})
            try:
                saved = json.loads(bridge.save(json.dumps({
                    "name": "主接口",
                    "provider": "openai",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test-1234567890",
                    "models": [{"id": "primary-a"}, {"id": "backup-b"}],
                    "selections": {
                        "chat": {"model": "primary-a"},
                        "writing": {"model": "primary-a"},
                        "code": {"model": "primary-a"},
                    },
                })))
                self.assertTrue(saved["ok"], saved)
                pid = saved["profile_id"]

                # Selecting the exact same model as chat yields None when excluding chat.
                res_same = json.loads(bridge.selectModel("fallback", pid, "primary-a"))
                self.assertTrue(res_same["ok"], res_same)
                self.assertIsNone(bridge.profiles.fallback_model_settings(exclude_mode="chat"))

                # Selecting a distinct model exposes fallback settings and label.
                res_diff = json.loads(bridge.selectModel("fallback", pid, "backup-b"))
                self.assertTrue(res_diff["ok"], res_diff)
                fb_settings = bridge.profiles.fallback_model_settings(exclude_mode="chat")
                self.assertIsNotNone(fb_settings)
                self.assertEqual(fb_settings["FIREFLY_MODEL"], "backup-b")
                self.assertEqual(bridge.profiles.fallback_label(), "主接口 · backup-b")
                self.assertEqual(bridge.profiles.snapshot()["selections"]["fallback"]["model"], "backup-b")

                # Clearing fallback removes it cleanly.
                cleared = json.loads(bridge.clearModel("fallback"))
                self.assertTrue(cleared["ok"], cleared)
                self.assertIsNone(bridge.profiles.fallback_selection())
                self.assertIsNone(bridge.profiles.fallback_model_settings(exclude_mode="chat"))
            finally:
                bridge.shutdown()
                app.processEvents()

    def test_resolve_fallback_model_skips_same_model_and_builds_distinct(self):
        with tempfile.TemporaryDirectory() as tmp:
            profiles = ApiProfiles(Path(tmp) / "api-settings.json", environ={})
            profiles.commit({
                "version": 3,
                "profiles": [{
                    "id": "p1",
                    "name": "测试服务",
                    "values": {
                        "FIREFLY_PROVIDER": "openai",
                        "OPENAI_BASE_URL": "https://api.example.com/v1",
                        "OPENAI_API_KEY": "sk-test-123456",
                        "FIREFLY_OPENAI_SYSTEM_ROLE": "system",
                    },
                    "models": [{"id": "primary-broken"}, {"id": "fallback-healthy"}],
                    "fetched_at": None,
                }],
                "selections": {
                    "chat": {"profile_id": "p1", "model": "primary-broken"},
                    "writing": {"profile_id": "p1", "model": "primary-broken"},
                    "fallback": {"profile_id": "p1", "model": "fallback-healthy"},
                },
            })
            built = resolve_fallback_model(
                "chat",
                profiles=profiles,
                primary_model=_FailingChatModel(model_name="primary-broken"),
                model_factory=lambda mode, settings=None, **kw: _SucceedingChatModel(model_name=settings["FIREFLY_MODEL"]),
            )
            self.assertIsNotNone(built)
            fb_model, fb_label, fb_ctx = built
            self.assertEqual(fb_model.model_name, "fallback-healthy")
            self.assertEqual(fb_label, "测试服务 · fallback-healthy")
            self.assertGreater(fb_ctx, 0)

            # Same model name must not fall back to itself.
            same = resolve_fallback_model(
                "chat",
                profiles=profiles,
                primary_model=_SucceedingChatModel(model_name="fallback-healthy"),
                model_factory=lambda mode, settings=None, **kw: _SucceedingChatModel(model_name=settings["FIREFLY_MODEL"]),
            )
            self.assertIsNone(same)

    def test_request_worker_automatically_switches_to_fallback_on_primary_failure(self):
        app = _qt_app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conv = {"id": "conv-fb-1", "mode": "chat", "title": "测试"}
            fb_notices: list[tuple[str, str]] = []
            worker = RequestWorker(
                conv,
                "你好呀",
                _FailingChatModel(),
                root,
                None,
                message_id=1,
                attachments=[],
                fallback_resolver=lambda failed: (_SucceedingChatModel(), "备用通道 · fallback-healthy", 128000),
            )
            worker.fallbackActivated.connect(lambda cid, msg: fb_notices.append((cid, msg)))
            reply, error = worker._request(None)
            app.processEvents()
            self.assertEqual(error, "")
            self.assertIn("兜底模型已经顺利接管", reply)
            self.assertEqual(len(fb_notices), 1)
            self.assertEqual(fb_notices[0][0], "conv-fb-1")
            self.assertIn("备用通道 · fallback-healthy", fb_notices[0][1])

            # Cancelled request must NOT invoke fallback.
            fallback_called = []
            cancelled_worker = RequestWorker(
                conv,
                "取消吧",
                _FailingChatModel(),
                root,
                None,
                message_id=2,
                attachments=[],
                fallback_resolver=lambda failed: (fallback_called.append(True), (_SucceedingChatModel(), "备用", 128000))[1],
            )
            cancelled_worker.cancel_event.set()
            _, cancel_error = cancelled_worker._request(None)
            self.assertEqual(cancel_error, "请求已取消。")
            self.assertEqual(fallback_called, [])

    def test_settings_web_ui_fallback_model_card_and_clear(self):
        app = _qt_app()
        app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory(prefix="firefly-fb-ui-") as tmp:
            root = Path(tmp)
            window = ConversationWindow(
                root=root / "data",
                model_factory=lambda mode: OfflineModel(),
                settings_path=root / ".env",
                settings_environ={},
            )
            try:
                def js(code):
                    box = []
                    loop = QEventLoop()
                    window.view.page().runJavaScript(code, lambda value: (box.append(value), loop.quit()))
                    QTimer.singleShot(5000, loop.quit)
                    loop.exec()
                    self.assertTrue(box, "WebEngine JS timed out")
                    return box[0]

                def until(pred, seconds=15):
                    deadline = time.monotonic() + seconds
                    while time.monotonic() < deadline:
                        app.processEvents()
                        if pred():
                            return
                        loop = QEventLoop()
                        QTimer.singleShot(25, loop.quit)
                        loop.exec()
                    self.fail("Timed out waiting for WebEngine state")

                window.show()
                until(lambda: js("Boolean(window.fireflyUIState)"))
                saved = json.loads(window.settings.save(json.dumps({
                    "name": "测试商",
                    "provider": "openai",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-test-12345678",
                    "models": [{"id": "m-main"}, {"id": "m-backup"}],
                    "selections": {"chat": {"model": "m-main"}, "code": {"model": "m-main"}},
                })))
                self.assertTrue(saved["ok"], saved)
                pid = saved["profile_id"]
                window.settings.selectModel("fallback", pid, "m-backup")

                js("openSettings('models')")
                until(lambda: js("$('settings-dialog').open && !$('provider-home').hidden"))
                until(lambda: js("document.querySelector('[data-route-mode=\"fallback\"] .model-route-model')?.textContent === 'm-backup'"))
                self.assertFalse(js("$('route-fallback-clear').hidden"))

                js("$('route-fallback-clear').click()")
                until(lambda: js("document.querySelector('[data-route-mode=\"fallback\"] .model-route-model')?.textContent === '未配置（关闭）'"))
                self.assertTrue(js("$('route-fallback-clear').hidden"))
                self.assertIsNone(window.settings.profiles.fallback_selection())
            finally:
                window.shutdown()
                window.hide()
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()


class ReminderDialogTests(unittest.TestCase):
    def test_closing_reminder_dialog_never_quits_application(self):
        app = _qt_app()
        prev_quit_setting = app.quitOnLastWindowClosed()
        app.setQuitOnLastWindowClosed(True)
        last_closed_fired = []
        conn = app.lastWindowClosed.connect(lambda: last_closed_fired.append(True))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                dialog = ReminderDialog(Path(tmp))
                try:
                    self.assertFalse(dialog.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose))
                    self.assertFalse(dialog.notice.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose))

                    # 1. Closing via close() (window X button)
                    dialog.reveal()
                    app.processEvents()
                    self.assertTrue(dialog.isVisible())
                    dialog.close()
                    app.processEvents()
                    self.assertFalse(dialog.isVisible())
                    self.assertEqual(last_closed_fired, [])

                    # 2. Closing via reject() (Escape key)
                    dialog.reveal()
                    app.processEvents()
                    dialog.reject()
                    app.processEvents()
                    self.assertFalse(dialog.isVisible())
                    self.assertEqual(last_closed_fired, [])

                    # 3. Closing via the 关闭 button
                    dialog.reveal()
                    app.processEvents()
                    dialog.close_btn.click()
                    app.processEvents()
                    self.assertFalse(dialog.isVisible())
                    self.assertEqual(last_closed_fired, [])
                finally:
                    dialog.shutdown()
                    app.processEvents()
        finally:
            try:
                app.lastWindowClosed.disconnect(conn)
            except Exception:
                pass
            app.setQuitOnLastWindowClosed(prev_quit_setting)

    def test_reminder_repeat_modes_edit_pause_snooze_and_legacy_load(self):
        app = _qt_app()
        # Verify weekdays & weekly next_due math
        friday = datetime(2026, 12, 25, 9, 0)  # Friday
        wk = Reminder("早会", friday, repeat="weekdays")
        self.assertEqual(wk.next_due(datetime(2026, 12, 25, 9, 5)), datetime(2026, 12, 28, 9, 0))  # Monday
        weekly = Reminder("周报", friday, repeat="weekly")
        self.assertEqual(weekly.next_due(datetime(2026, 12, 25, 9, 5)), datetime(2027, 1, 1, 9, 0))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Legacy reminders.json format (only message/due/daily) loads seamlessly
            future = (datetime.now() + timedelta(hours=2)).replace(second=0, microsecond=0)
            (root / "reminders.json").write_text(
                json.dumps([{"message": "旧格式提醒", "due": future.isoformat(), "daily": True}], ensure_ascii=False),
                encoding="utf-8",
            )
            loaded = _load(root / "reminders.json")
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].repeat, "daily")
            self.assertTrue(loaded[0].enabled)

            dialog = ReminderDialog(root)
            try:
                dialog.apply_theme({"theme": "light", "firefly_theme": "spring"})
                dialog.apply_theme({"theme": "dark", "firefly_theme": "classic"})

                # Edit existing item
                dialog.tasks.setCurrentRow(0)
                dialog._start_edit()
                self.assertEqual(dialog.message.text(), "旧格式提醒")
                dialog.message.setText("已修改的提醒")
                dialog.repeat_combo.setCurrentIndex(dialog.repeat_combo.findData("weekdays"))
                dialog._add()
                self.assertEqual(dialog.items[0].message, "已修改的提醒")
                self.assertEqual(dialog.items[0].repeat, "weekdays")
                self.assertFalse(dialog.items[0].daily)

                # Pause & verify paused reminder does not trigger notice even when due
                dialog.tasks.setCurrentRow(0)
                dialog._toggle_selected()
                self.assertFalse(dialog.items[0].enabled)
                self.assertEqual(dialog.toggle_btn.text(), "启用")

                # Re-enable and snooze +10 min
                dialog._toggle_selected()
                self.assertTrue(dialog.items[0].enabled)
                before_due = dialog.items[0].due
                dialog._snooze_selected(10)
                self.assertGreaterEqual(dialog.items[0].due, before_due + timedelta(minutes=10))

                # Trigger a due reminder and test floating toast +5 min snooze
                past = (datetime.now() - timedelta(minutes=1)).replace(second=0, microsecond=0)
                self.assertTrue(dialog._save([Reminder("该喝水啦", past, repeat="once", enabled=True)]))
                self.assertTrue(dialog.notice.isVisible())
                self.assertEqual(dialog.shown_count, 1)
                dialog._snooze_due(5)
                self.assertFalse(dialog.notice.isVisible())
                self.assertGreater(dialog.items[0].due, datetime.now())

                # Quick preset updates datetime to future
                dialog.preset_buttons[0].click()  # +5分钟
                self.assertGreater(dialog.when.dateTime().toPython(), datetime.now())
            finally:
                dialog.shutdown()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
