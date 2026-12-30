from __future__ import annotations

import json
import base64
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget
from langchain_core.messages import AIMessage

from fireflyccw import live_watch as lw
from fireflyccw.conversation.window import ConversationBridge
from fireflyccw.desktop import FireflyDesktopMenu, FireflyLiveWatchBar, FireflySpeechBubble
from fireflyccw.preferences import PreferencesBridge
from fireflyccw.screen_companion import (
    DesktopInteractionSession,
    ForegroundInfo,
    ScreenCompanionController,
    _CompanionWorker,
    _LIVE_WATCH_PROMPT_ADDON,
    analyze_screen_with_model,
    parse_companion_reply,
    reply_in_bubble_with_model,
)
from fireflyccw.memory.chat_network import ChatMemoryNetwork


def jpeg(color: str, size=(160, 90)) -> bytes:
    image = QImage(*size, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return lw._encode_jpeg(image, 80)


def frames():
    return [
        {"jpeg_bytes": jpeg("red"), "label": "更早", "captured_at": 1, "window_title": "Elden Ring", "process_name": "eldenring.exe"},
        {"jpeg_bytes": jpeg("green"), "label": "中间", "captured_at": 2, "window_title": "Elden Ring", "process_name": "eldenring.exe"},
        {"jpeg_bytes": jpeg("blue"), "label": "当前", "captured_at": 3, "window_title": "Elden Ring", "process_name": "eldenring.exe"},
    ]


class ClientError(Exception):
    status_code = 400


class StubModel:
    def __init__(self, *, reject_multi=False, reply=None, name="openai:integration"):
        self.model_name = name
        self.reject_multi = reject_multi
        self.reply = reply or '{"should_speak":true,"message":"看到了","mood":"smile","topic":"战局"}'
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        if self.reject_multi and any(
            isinstance(getattr(message, "content", None), list)
            and sum(p.get("type") == "image_url" for p in message.content) > 1
            for message in messages
        ):
            raise ClientError("unsupported multi image")
        return AIMessage(content=self.reply)


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_temporal_analysis_and_storyboard_fallback(self):
        fg = ForegroundInfo("Elden Ring", "eldenring.exe")
        model = StubModel(reject_multi=True, reply='{"should_speak":false,"message":"","topic":"战局","observation":"Boss 抬手","event_summary":"角色进入第二阶段"}')
        metrics = {}
        with patch("fireflyccw.runtime.screen_companion_model_key", return_value=("openai", "", "integration", "", "system", "")):
            result = analyze_screen_with_model(
                frames()[-1]["jpeg_bytes"], fg, model=model, frame_sequence=frames(),
                storyline_context="前一轮：Boss 出现", live_watch=True,
                trigger_reason="scene_cut", locked_window_label="Elden Ring", metrics=metrics,
            )
        self.assertFalse(result["should_speak"])
        self.assertEqual(result["event_summary"], "角色进入第二阶段")
        self.assertEqual(result["observation"], "Boss 抬手")
        self.assertEqual(result["topic"], "战局")
        first = model.calls[0][-1].content
        prompt = first[0]["text"]
        self.assertIn(_LIVE_WATCH_PROMPT_ADDON, prompt)
        for text in ("storyline_context", "live_watch_trigger", "locked_window", "[关键帧 1/3", "[关键帧 2/3", "[关键帧 3/3"):
            self.assertIn(text, "\n".join(str(x) for x in first if x.get("type") == "text"))
        self.assertEqual(sum(p.get("type") == "image_url" for p in first), 3)
        self.assertEqual(metrics["fallback_used"], True)
        fallback = model.calls[-1][-1].content
        self.assertEqual(sum(p.get("type") == "image_url" for p in fallback), 1)
        decoded = QImage(); self.assertTrue(decoded.loadFromData(base64.b64decode(fallback[-1]["image_url"]["url"].split(",", 1)[1]), "JPEG"))

    def test_live_watch_reads_memory_but_never_writes_it(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            network = ChatMemoryNetwork(root)
            now = "2026-12-09T00:00:00+00:00"
            network.db.execute(
                """
                INSERT INTO memory_nodes
                (node_type,label,summary,epistemic_type,strength,activation,decay_rate,pinned,status,
                 valid_from,last_activated_at,last_decayed_at,created_at,updated_at,fingerprint)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    "entity", "喜欢的游戏", "用户最喜欢玩艾尔登法环，主玩太刀流", "explicit",
                    1.0, 1.0, 0.0, 1, "active", now, now, now, now, now, "integration-memory",
                ),
            )
            network.db.commit()
            network.close()

            model = StubModel()
            worker = _CompanionWorker(
                jpeg("red"), ForegroundInfo("Elden Ring", "eldenring.exe"),
                model_factory=lambda: model, manual=False, recent_remarks=[],
                data_root=root, live_watch=True, locked_window_label="Elden Ring",
                storyline_context="刚才进入了 Boss 第二阶段：用户换成太刀继续进攻。",
            )
            worker.run()
            prompt_text = "\n".join(
                part["text"]
                for message in model.calls[0]
                if isinstance(message.content, list)
                for part in message.content
                if part.get("type") == "text"
            )
            self.assertIn("艾尔登法环", prompt_text)
            self.assertIn("太刀流", prompt_text)

            controller = ScreenCompanionController(data_root=root, model_factory=lambda: StubModel())
            controller.memory_mode = "replies_and_habits"
            queued = []
            controller._enqueue_memory_task = queued.append
            controller.live_watch_active = True
            controller._on_worker_result(
                {"should_speak": True, "message": "这一下好帅", "topic": "战斗", "event_summary": "Boss 进入第二阶段"},
                False,
            )
            controller._on_worker_result(
                {"should_speak": False, "message": "", "topic": "战斗", "event_summary": "战斗继续"},
                False,
            )
            self.assertEqual(queued, [])

            controller.session = DesktopInteractionSession(
                live_watch=True,
                turns=[{"role": "user", "content": "这招帅不帅"}],
            )
            controller._reply_pending = True
            controller._on_bubble_result({"message": "帅得很", "mood": "smile"}, False)
            controller.stop_live_watch()
            self.assertEqual(queued, [])

            normal = ScreenCompanionController(data_root=root, model_factory=lambda: StubModel())
            normal.memory_mode = "replies_and_habits"
            normal_queue = []
            normal._enqueue_memory_task = normal_queue.append
            normal._on_worker_result({"should_speak": False, "message": "", "topic": "工作"}, False)
            normal.session = DesktopInteractionSession(turns=[{"role": "user", "content": "你好"}])
            normal._reply_pending = True
            normal._on_bubble_result({"message": "你好呀", "mood": "smile"}, False)
            self.assertEqual([task[0] for task in normal_queue], ["habit", "reply"])

            with sqlite3.connect(root / "memory" / "chat_network.sqlite") as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0], 1)
            self.assertFalse((root / "memory" / "companion_habits.json").exists())
            controller.stop()
            normal.stop()

    def test_bubble_temporal_fallback_precedes_strip_images(self):
        model_key_name = f"bubble-integration-{uuid.uuid4().hex}"
        model = StubModel(reject_multi=True, name=model_key_name)
        session = DesktopInteractionSession(topic="战局", storyline_context="Boss 进入第二阶段", jpeg_bytes=frames()[-1]["jpeg_bytes"], frame_jpegs=frames(), turns=[{"role":"user","content":"刚才发生了什么"}])
        metrics = {}
        with patch("fireflyccw.runtime.screen_companion_model_key", return_value=("openai", "", model_key_name, "", "system", "")):
            result = reply_in_bubble_with_model(session, model=model, frame_sequence=frames(), storyline_context=session.storyline_context, metrics=metrics, search_enabled=False)
        self.assertEqual(result["message"], "看到了")
        self.assertTrue(metrics["fallback_used"])
        second = next(call for call in model.calls if any(
            isinstance(m.content, list) and sum(p.get("type") == "image_url" for p in m.content) == 1
            for m in call
        ))
        last = model.calls[-1]
        second_content = next(m.content for m in second if isinstance(m.content, list))
        self.assertEqual(sum(p.get("type") == "image_url" for p in second_content), 1)
        self.assertIn("storyline_context", str(second_content))
        self.assertTrue(any(isinstance(m.content, str) and "storyline_context" in m.content for m in last))

    def test_controller_sampling_privacy_fullscreen_and_locking(self):
        info = lw.WindowCandidate(12345, "Elden Ring", "eldenring.exe", is_fullscreen=True)
        current = [ForegroundInfo("Elden Ring", "eldenring.exe", is_fullscreen=True)]
        captured = []
        image = QImage(160, 90, QImage.Format.Format_RGB32); image.fill(QColor("red"))
        controller = ScreenCompanionController(
            model_factory=lambda: StubModel(), foreground_provider=lambda: current[0],
            screen_provider=lambda: None,
            window_info_provider=lambda hwnd: info if hwnd == 12345 else None,
            window_capture_provider=lambda hwnd, screen: captured.append(hwnd) or image,
        )
        self.assertTrue(controller.start_live_watch(scope="window", locked_hwnd=12345, allow_fullscreen=True))
        controller._on_live_sample_tick(); self.assertGreater(controller._live_buffer.frame_count(), 0); self.assertEqual(captured, [12345])
        info = SimpleNamespace(title="Elden Ring", process_name="eldenring.exe", is_fullscreen=True, is_minimized=True)
        controller._on_live_sample_tick(); self.assertTrue(controller.live_watch_state()["window_missing"])
        info = None; controller._on_live_sample_tick(); controller._on_live_sample_tick(); self.assertFalse(controller.live_watch_active)

        fullscreen = ScreenCompanionController(model_factory=lambda: StubModel(), foreground_provider=lambda: ForegroundInfo("Game", "game.exe", is_fullscreen=True), screen_provider=lambda: SimpleNamespace(grabWindow=lambda _: SimpleNamespace(isNull=lambda: False, toImage=lambda: image)))
        fullscreen.start_live_watch(scope="screen", allow_fullscreen=False); fullscreen._on_live_sample_tick(); self.assertEqual(fullscreen._live_buffer.frame_count(), 0)

        silent = StubModel(reply='{"should_speak":false,"message":"","event_summary":"角色进入第二阶段"}')
        img_b = QImage(160, 90, QImage.Format.Format_RGB32); img_b.fill(QColor("green"))
        seq_imgs = [image, img_b]
        seq_idx = [0]
        def _next_img(_wid):
            chosen = seq_imgs[min(seq_idx[0], len(seq_imgs) - 1)]
            seq_idx[0] += 1
            return SimpleNamespace(isNull=lambda: False, toImage=lambda c=chosen: c)
        c = ScreenCompanionController(model_factory=lambda: silent, foreground_provider=lambda: ForegroundInfo("Game", "game.exe"), screen_provider=lambda: SimpleNamespace(grabWindow=_next_img))
        emitted = []; c.interactionReady.connect(lambda *args: emitted.append(args)); c.start_live_watch(); c._on_live_sample_tick(); c._on_live_sample_tick();
        for _ in range(30): self.app.processEvents(); time.sleep(.01)
        self.assertFalse(emitted); self.assertIn("角色进入第二阶段", c._storyline.format_timeline()); self.assertEqual(c.live_watch_state()["storyline_count"], 1)
        # Silent check uses reduced backoff (less than full cooldown from now)
        self.assertGreater(c._live_last_reaction_at, 0.0)
        self.assertLess(c._live_last_reaction_at, time.monotonic() - 2.0)
        self.assertTrue(c.toggle_live_watch() is False)

    def test_live_watch_gamepad_idle_override_and_black_frame_skip(self):
        from fireflyccw.screen_companion import _build_companion_prompt

        red = QImage(160, 90, QImage.Format.Format_RGB32); red.fill(QColor(35, 45, 70))
        blue = QImage(160, 90, QImage.Format.Format_RGB32); blue.fill(QColor(220, 230, 130))
        black = QImage(160, 90, QImage.Format.Format_RGB32); black.fill(QColor(0, 0, 0))
        current_img = [red]
        model = StubModel(reply='{"should_speak":true,"message":"这个 Boss 二阶段好快！","mood":"watch","topic":"打游戏","event_summary":"进入二阶段"}')
        # Simulates gamepad / elevated game where GetLastInputInfo reports idle_seconds=600
        fg = ForegroundInfo("Elden Ring", "eldenring.exe", is_fullscreen=True, idle_seconds=600.0)
        c = ScreenCompanionController(
            model_factory=lambda: model,
            foreground_provider=lambda: fg,
            screen_provider=lambda: SimpleNamespace(
                grabWindow=lambda _w: SimpleNamespace(isNull=lambda: False, toImage=lambda: current_img[0])
            ),
        )
        emitted = []
        c.interactionReady.connect(lambda *args: emitted.append(args))
        self.assertTrue(c.start_live_watch(scope="screen", allow_fullscreen=True))
        # First baseline frame (red)
        c._on_live_sample_tick()
        self.assertEqual(c._live_buffer.frame_count(), 1)
        self.assertEqual(len(model.calls), 0)  # Must not fire prematurely on 1 cold frame

        # Black DX exclusive-fullscreen frame is ignored without corrupting state
        current_img[0] = black
        c._on_live_sample_tick()
        self.assertEqual(c._live_buffer.frame_count(), 1)
        self.assertEqual(len(model.calls), 0)

        # Next real changing frame (blue) overrides idle_seconds=600 and triggers cleanly
        current_img[0] = blue
        c._on_live_sample_tick()
        for _ in range(30):
            self.app.processEvents()
            time.sleep(0.01)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(len(emitted), 1)
        self.assertIn("Boss", emitted[0][0])

        # Verify initial-watch prompt includes proactive greeting instruction
        prompt = _build_companion_prompt(fg, manual=False, live_watch=True, trigger_reason="刚开启一起看")
        self.assertIn("刚和用户一起开启", prompt)
        c.stop()

    def test_screen_privacy_buffer_eviction(self):
        fg = [ForegroundInfo("Editor", "code.exe")]
        image = QImage(160, 90, QImage.Format.Format_RGB32); image.fill(QColor("white"))
        c = ScreenCompanionController(model_factory=lambda: StubModel(), foreground_provider=lambda: fg[0], screen_provider=lambda: SimpleNamespace(grabWindow=lambda _: SimpleNamespace(isNull=lambda: False, toImage=lambda: image)))
        c.start_live_watch(); c._on_live_sample_tick(); self.assertGreater(c._live_buffer.frame_count(), 0)
        fg[0] = ForegroundInfo("1Password - Vault", "1Password.exe"); c._on_live_sample_tick(); self.assertEqual(c._live_buffer.frame_count(), 0); self.assertTrue(c.live_watch_state()["privacy_paused"])
        fg[0] = ForegroundInfo("Editor", "code.exe"); c._on_live_sample_tick(); self.assertFalse(c.live_watch_state()["privacy_paused"])

    def test_ask_about_recent_cold_start(self):
        model = StubModel()
        c = ScreenCompanionController(model_factory=lambda: model)
        c.live_watch_active = True; c._live_buffer.push(lw.BufferedFrame(1, "", jpeg("red"), b"x", "Editor", "code.exe"), min_diff=0)
        got = []; c.bubbleReplyReady.connect(got.append)
        with patch.object(c, "send_bubble_reply", wraps=c.send_bubble_reply):
            self.assertTrue(c.ask_about_recent("刚才发生了什么？"))
        for _ in range(50): self.app.processEvents(); time.sleep(.01)
        self.assertTrue(got or model.calls)

    def test_desktop_live_watch_widgets(self):
        class Owner(QWidget):
            always_on_top = False; current_mood = "idle"; speech_bubble = None; conversation_window = None; ready = True
            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"
            def list_watchable_windows(self): return []
            def unlock_live_watch_window(self): pass
            def lock_live_watch_window(self, *args): pass
            def start_live_watch(self): pass
            def toggle_live_watch(self): pass
            def stop_live_watch(self): pass
        owner = Owner(); bar = FireflyLiveWatchBar(owner)
        bar.update_state({"active": True, "scope": "screen", "buffered_frames": 3, "span_seconds": 12, "pace": "normal"}); self.assertEqual(bar.status_label.text(), "陪看中 · 全屏"); self.assertEqual(bar.buffer_label.text(), "3帧·12s")
        bar._state["pace"] = "normal"; bar._cycle_pace()
        bar.update_state({"active": True, "scope": "window", "locked_title": "Bilibili", "pace": "normal"}); self.assertIn("Bilibili", bar.status_label.text()); bar.update_state({"active": True, "privacy_paused": True}); self.assertEqual(bar.status_label.text(), "隐私回避中"); bar.update_state({"active": False}); self.assertFalse(bar.isVisible())
        bubble = FireflySpeechBubble(owner)
        with patch.object(bubble, "_focus_reply_input") as focus:
            bubble.open_live_ask(locked_label="Bilibili")
        self.assertTrue(focus.called); self.assertTrue(bubble.live_badge.isVisible()); self.assertTrue(bubble.quick_replies.isVisible()); self.assertTrue(bubble.reply_input.isEnabled())
        bubble.owner.screen_companion = SimpleNamespace(session=DesktopInteractionSession(jpeg_bytes=b"x", frame_jpegs=[{"jpeg_bytes": b"x"}])); bubble.hide(); self.assertEqual(bubble.owner.screen_companion.session.jpeg_bytes, b"")
        menu = FireflyDesktopMenu(owner)
        self.assertEqual(menu.live_watch_btn.text(), "实时陪看")
        self.assertEqual(menu.lock_window_btn.text(), "锁窗陪看")
        for button in (menu.live_watch_btn, menu.lock_window_btn, menu.companion_btn, menu.bar_btn):
            self.assertEqual(button.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonIconOnly)
            self.assertFalse(button.icon().isNull())
            self.assertIn(button.text(), button.toolTip())
        menu.sync_live_watch(True)
        self.assertTrue(menu.live_watch_btn.property("active"))
        self.assertIn("结束陪看", menu.live_watch_btn.toolTip())

    def test_preferences_and_conversation_context(self):
        class Desktop:
            def __init__(self): self.calls=[]; self.active=False
            def start_live_watch(self, **kwargs): self.calls.append(("start", kwargs)); self.active=True; return True
            def stop_live_watch(self): self.calls.append(("stop", {})); self.active=False
            def toggle_live_watch(self): self.active=not self.active; return self.active
            def set_live_watch_paused(self, value): self.calls.append(("pause", value))
            def list_watchable_windows(self): return [{"hwnd": 1}]
            def live_watch_state(self): return {"active": self.active, "pace": "lively", "allow_fullscreen": False}
        with tempfile.TemporaryDirectory() as td:
            desktop = Desktop(); bridge = PreferencesBridge(None, root=Path(td), desktop=desktop); signals=[]; bridge.liveWatchChanged.connect(signals.append)
            payload = json.loads(bridge.setScreenCompanion(json.dumps({"live_watch_pace":"lively","live_watch_allow_fullscreen":False,"live_watch_max_frames":6,"live_watch_buffer_seconds":120})))
            self.assertTrue(payload["ok"]); self.assertEqual(payload["preferences"]["live_watch_pace"], "lively")
            self.assertFalse(json.loads(bridge.setScreenCompanion(json.dumps({"live_watch_max_frames":1}))) ["ok"])
            self.assertTrue(json.loads(bridge.startLiveWatch(json.dumps({"pace":"lively","scope":"screen"}))) ["ok"])
            self.assertTrue(json.loads(bridge.stopLiveWatch())["ok"]); self.assertTrue(json.loads(bridge.toggleLiveWatch())["ok"]); self.assertTrue(json.loads(bridge.setLiveWatchPaused(True))["ok"])
            self.assertEqual(json.loads(bridge.listWatchableWindows())["windows"], [{"hwnd":1}]); self.assertFalse(json.loads(bridge.liveWatchState())["state"]["allow_fullscreen"]); self.assertTrue(signals)

            conv = ConversationBridge(None, root=Path(td), model_factory=lambda: StubModel()); conv.continue_from_desktop_companion("你好", storyline_context="时间线内容")
            key = conv.active["chat"]; self.assertEqual(conv._desktop_contexts[key]["storyline_context"], "时间线内容")
            conv.memory_queue.stop(); conv.translate_queue.stop(); conv.store.close()

    def test_window_capture_harvests_slow_readback_and_caches_static_frames(self):
        from fireflyccw.window_capture import WindowCapture

        frame_img = QImage(160, 90, QImage.Format.Format_RGB32)
        frame_img.fill(QColor(80, 160, 220))
        wc = WindowCapture()
        self.addCleanup(wc.close)

        calls = []

        def slow_read(hwnd):
            calls.append(hwnd)
            if len(calls) == 1:
                time.sleep(0.14)
                wc._last_hwnd = hwnd
                wc._last_image = frame_img
                return frame_img
            # Subsequent static ticks with no new WGC surface reuse cached frame.
            return wc._last_image if wc._last_hwnd == hwnd else QImage()

        wc._read = slow_read
        first = wc.sample(42)
        self.assertTrue(first.isNull())  # Still reading in background
        time.sleep(0.18)
        second = wc.sample(42)
        self.assertFalse(second.isNull())
        self.assertEqual((second.width(), second.height()), (160, 90))
        third = wc.sample(42)
        self.assertFalse(third.isNull())

    def test_sample_locked_window_falls_back_to_wgc_and_window_only_when_unavailable(self):
        import fireflyccw.screen_companion as sc_mod

        valid_img = QImage(160, 90, QImage.Format.Format_RGB32)
        valid_img.fill(QColor(90, 140, 200))
        ctrl = ScreenCompanionController(model_factory=lambda: StubModel())
        self.addCleanup(ctrl.stop)
        ctrl.live_watch_locked_process = "chrome.exe"

        class _FakeWGC:
            def __init__(self, *, unavailable=False, img=None):
                self.unavailable = unavailable
                self._img = img if img is not None else QImage()
                self.sampled = []
                self.closed = False

            def sample(self, hwnd):
                self.sampled.append(hwnd)
                return self._img

            def close(self):
                self.closed = True

        # Non-game GPU/unfocused window: PrintWindow returns null -> switches to WGC.
        wgc = _FakeWGC(img=valid_img)
        with (
            patch.object(sc_mod.sys, "platform", "win32"),
            patch.object(sc_mod, "capture_window_image", return_value=QImage()),
            patch.object(sc_mod, "WindowCapture", return_value=wgc),
        ):
            img = ctrl._sample_locked_window(123, None)
        self.assertFalse(img.isNull())
        self.assertEqual(wgc.sampled, [123])

        # Game compatibility mode with unavailable WGC (e.g. missing winrt):
        # falls back to capture_window_image(hwnd, None) — never passes desktop screen.
        ctrl._close_window_capture()
        ctrl.game_compatibility = True
        unavail_wgc = _FakeWGC(unavailable=True)
        seen_screens = []
        with (
            patch.object(sc_mod.sys, "platform", "win32"),
            patch.object(
                sc_mod,
                "capture_window_image",
                side_effect=lambda hwnd, scr=None: seen_screens.append((hwnd, scr)) or valid_img,
            ),
            patch.object(sc_mod, "WindowCapture", return_value=unavail_wgc),
        ):
            img2 = ctrl._sample_locked_window(456, object())
        self.assertFalse(img2.isNull())
        self.assertEqual(seen_screens, [(456, None)])

    def test_live_watch_generic_400_retries_without_reasoning_effort_and_surfaces_errors(self):
        from fireflyccw import runtime

        class _Generic400Model:
            model_name = "custom-relay-vision"
            def __init__(self):
                self.calls = []
            def invoke(self, messages):
                self.calls.append(messages)
                raise ClientError("Bad Request: extra parameter not allowed")

        first = _Generic400Model()
        second = StubModel(reply='{"should_speak":true,"message":"画面切过去啦","mood":"watch","topic":"测试","event_summary":"切屏"}')
        models = iter((first, second))
        results = []
        worker = _CompanionWorker(
            jpeg("red"),
            ForegroundInfo("Bilibili", "chrome.exe"),
            model_factory=lambda: next(models),
            manual=False,
            recent_remarks=[],
            live_watch=True,
        )
        worker.finishedResult.connect(lambda res, _m: results.append(res))
        key = ("openai", "https://relay.invalid/v1", "custom-relay-vision", "h", "system", "")
        with (
            patch.object(runtime, "screen_companion_model_key", return_value=key),
            patch.object(
                runtime,
                "screen_companion_capabilities",
                return_value={"reasoning_effort": True, "detail": False, "multi_image": False, "vision": True},
            ),
            patch.object(runtime, "mark_screen_companion_capability") as mark,
        ):
            worker.run()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["message"], "画面切过去啦")
        mark.assert_any_call(key, "reasoning_effort", False)

        # Live watch error surfacing: VISION_UNSUPPORTED stops live watch with notice;
        # repeated non-vision errors emit a one-time notice instead of silent failure.
        ctrl = ScreenCompanionController(model_factory=lambda: StubModel())
        self.addCleanup(ctrl.stop)
        notices = []
        ctrl.notice.connect(notices.append)
        ctrl.live_watch_active = True
        ctrl._on_worker_failed("VISION_UNSUPPORTED:当前模型不支持视觉输入", False)
        self.assertFalse(ctrl.live_watch_active)
        self.assertTrue(any("不支持视觉输入" in msg for msg in notices))

        notices.clear()
        ctrl.live_watch_active = True
        ctrl._on_worker_failed("BadRequestError", False)
        self.assertEqual(notices, [])
        ctrl._on_worker_failed("BadRequestError", False)
        self.assertEqual(len(notices), 1)
        self.assertIn("BadRequestError", notices[0])
        ctrl._on_worker_failed("BadRequestError", False)
        self.assertEqual(len(notices), 1)  # Throttled to once per error streak


if __name__ == "__main__":
    unittest.main()
