"""Tests for desktop screen companion engine, privacy guards, speech bubble, and settings UI."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from fireflyccw.context import count_context
from fireflyccw.conversation.window import ConversationBridge, ConversationWindow, RequestWorker
from fireflyccw.conversation.store import (
    DESKTOP_COMPANION_KIND,
    DESKTOP_COMPANION_TITLE,
    ConversationStore,
)
from fireflyccw.desktop import FireflyDesktopMenu, FireflySpeechBubble, Live2DWindow
from fireflyccw.live2d.model import VALID_MOODS
from fireflyccw.preferences import PreferencesBridge
from fireflyccw.screen_companion import (
    ALLOWED_COMPANION_MOODS,
    DesktopInteractionSession,
    ForegroundInfo,
    ScreenCompanionController,
    _BUBBLE_PROMPT,
    _SCREEN_PROMPT,
    reply_in_bubble_with_model,
    _build_companion_prompt,
    analyze_screen_with_model,
    capture_screen_snapshot,
    compute_image_fingerprint,
    is_sensitive_window,
    load_companion_memory_context,
    parse_companion_reply,
    visual_change_ratio,
)
import fireflyccw.runtime as runtime
from fireflyccw.usage import TokenUsageStore, UsageBridge, _location
from tests.test_thinking_window import OfflineModel


class _FakeScreen:
    def __init__(self, color: QColor, size: tuple[int, int] = (1280, 720)):
        self.color = color
        self.size = size

    def grabWindow(self, _wid: int) -> QPixmap:
        img = QImage(self.size[0], self.size[1], QImage.Format.Format_RGB32)
        img.fill(self.color)
        return QPixmap.fromImage(img)


class _StubVisionModel:
    model_name = "gpt-6.1-sol"

    def __init__(self, reply_text: str):
        self.reply_text = reply_text
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        msg = AIMessage(content=self.reply_text)
        msg.usage_metadata = {"input_tokens": 320, "output_tokens": 38, "total_tokens": 358}
        return msg


class _DetailFallbackModel(_StubVisionModel):
    def invoke(self, messages):
        self.calls.append(messages)
        if "detail" in messages[0].content[1]["image_url"]:
            raise ValueError("unsupported detail parameter")
        return AIMessage(content='{"should_speak": true, "message": "看到了，继续加油。", "mood": "smile"}')


class _ZeroUsageModel(_StubVisionModel):
    def invoke(self, messages):
        self.calls.append(messages)
        msg = AIMessage(content='{"should_speak": true, "message": "看到了，继续加油。", "mood": "smile"}')
        msg.usage_metadata = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        return msg


class _ReadOnlyUsageModel(_StubVisionModel):
    def invoke(self, messages):
        msg = super().invoke(messages)
        msg.usage_metadata = MappingProxyType(dict(msg.usage_metadata))
        return msg


class _ReasoningRejectModel(_StubVisionModel):
    def invoke(self, messages):
        self.calls.append(messages)
        raise ValueError("unsupported reasoning_effort parameter")


class _SuccessfulVisionModel(_StubVisionModel):
    def invoke(self, messages):
        self.calls.append(messages)
        return AIMessage(content='{"should_speak": true, "message": "已经切换到兼容模式啦。", "mood": "smile"}')


class ScreenCompanionUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="firefly-screen-companion-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_privacy_filter_builtin_and_custom_keywords(self):
        self.assertTrue(is_sensitive_window("1Password - Vault", "1Password.exe"))
        self.assertTrue(is_sensitive_window("支付宝收银台 - Edge", "msedge.exe"))
        self.assertTrue(is_sensitive_window("New Incognito Tab", "chrome.exe"))
        self.assertFalse(is_sensitive_window("main.py - VS Code", "Code.exe"))
        self.assertTrue(is_sensitive_window("项目预算表 - 内部机密", "excel.exe", "微信, 机密"))

    def test_fingerprint_and_jpeg_capture_detects_visual_change(self):
        s1 = _FakeScreen(QColor(20, 30, 40), (1440, 900))
        s2 = _FakeScreen(QColor(220, 230, 240), (1440, 900))
        jpeg1, fp1 = capture_screen_snapshot(s1, max_width=960)
        jpeg2, fp2 = capture_screen_snapshot(s2, max_width=960)
        self.assertTrue(jpeg1.startswith(b"\xff\xd8\xff"))
        self.assertEqual(len(fp1), 256)
        self.assertEqual(visual_change_ratio(fp1, fp1), 0.0)
        self.assertGreater(visual_change_ratio(fp1, fp2), 0.5)
        img = QImage.fromData(jpeg1)
        self.assertLessEqual(img.width(), 960)

    def test_parse_companion_reply_handles_think_json_invalid_mood_and_plain_text(self):
        raw = '<think>观察到用户在写代码</think>\n```json\n{"should_speak": true, "message": "这段代码写得挺专注呢，记得保存一下哦。", "mood": "happy", "topic": "写代码"}\n```'
        parsed = parse_companion_reply(raw)
        self.assertTrue(parsed["should_speak"])
        self.assertEqual(parsed["mood"], "happy")
        self.assertEqual(parsed["topic"], "写代码")
        self.assertIn("记得保存", parsed["message"])

        bad_mood = parse_companion_reply('{"should_speak": true, "message": "加油。", "mood": "nonexistent"}')
        self.assertEqual(bad_mood["mood"], "smile")

        silent = parse_companion_reply('{"should_speak": false, "message": "", "mood": "idle"}')
        self.assertFalse(silent["should_speak"])

        plain = parse_companion_reply("风吹过窗边，今天也辛苦你了。")
        self.assertTrue(plain["should_speak"])
        self.assertEqual(plain["mood"], "smile")

    def test_allowed_companion_moods_and_prompts_cover_all_live2d_moods(self):
        self.assertEqual(ALLOWED_COMPANION_MOODS, set(VALID_MOODS))
        for mood in ("disdain", "cry", "ignite", "cat", "sunglasses"):
            with self.subTest(mood=mood):
                parsed = parse_companion_reply(json.dumps({
                    "should_speak": True,
                    "message": "测试情绪输出。",
                    "mood": mood,
                }, ensure_ascii=False))
                self.assertEqual(parsed["mood"], mood)
                self.assertIn(mood, _SCREEN_PROMPT)
                self.assertIn(mood, _BUBBLE_PROMPT)

    def test_self_recognition_and_overlay_region_injected_into_prompts(self):
        from PySide6.QtCore import QRect
        from fireflyccw.character.firefly.voice_core import FIREFLY_CORE_IDENTITY
        from fireflyccw.screen_companion import _build_companion_prompt, _describe_self_overlay

        self.assertIn("银白色长发", FIREFLY_CORE_IDENTITY)
        self.assertIn("躺椅", FIREFLY_CORE_IDENTITY)
        self.assertIn("不要把自己当成不认识的陌生动漫角色", FIREFLY_CORE_IDENTITY)
        self.assertIn("绝不要把自己当成陌生动漫小人", _SCREEN_PROMPT)
        self.assertIn("绝不要把自己当成陌生动漫小人", _BUBBLE_PROMPT)

        class _FakeWidget:
            def __init__(self, rect: QRect, visible: bool = True, bubble=None):
                self._rect = rect
                self._visible = visible
                self.speech_bubble = bubble

            def isVisible(self):
                return self._visible

            def frameGeometry(self):
                return self._rect

        class _FakeScreen:
            def __init__(self, rect: QRect):
                self._rect = rect

            def geometry(self):
                return self._rect

        screen = _FakeScreen(QRect(0, 0, 2000, 1000))
        bubble = _FakeWidget(QRect(700, 100, 500, 300), visible=True)
        owner = _FakeWidget(QRect(760, 620, 420, 300), visible=True, bubble=bubble)
        overlay = _describe_self_overlay(owner, screen)
        self.assertIsNotNone(overlay)
        self.assertEqual(overlay["live2d_pet"], "中下 (x:38%-59%, y:62%-92%)")
        self.assertEqual(overlay["speech_bubble"], "中上 (x:35%-60%, y:10%-40%)")
        self.assertIn("流萤自己的桌面 Live2D 桌宠", overlay["note"])

        hidden_bubble = _FakeWidget(QRect(700, 100, 500, 300), visible=False)
        owner_no_bubble = _FakeWidget(QRect(1500, 680, 400, 300), visible=True, bubble=hidden_bubble)
        overlay_pet_only = _describe_self_overlay(owner_no_bubble, screen)
        self.assertIsNotNone(overlay_pet_only)
        self.assertEqual(overlay_pet_only["live2d_pet"], "右下 (x:75%-95%, y:68%-98%)")
        self.assertNotIn("speech_bubble", overlay_pet_only)

        offscreen_owner = _FakeWidget(QRect(2500, 100, 400, 300), visible=True)
        self.assertIsNone(_describe_self_overlay(offscreen_owner, screen))
        self.assertIsNone(_describe_self_overlay(None, screen))

        prompt = _build_companion_prompt(
            ForegroundInfo(title="Dashboard", process_name="chrome.exe"),
            manual=True,
            self_overlay=overlay,
        )
        self.assertIn("self_overlay", prompt)
        self.assertIn("中下 (x:38%-59%, y:62%-92%)", prompt)

        model = _StubVisionModel('{"message":"这排账号看着挺整齐的。","mood":"watch","quick_replies":["对呀"]}')
        session = DesktopInteractionSession(
            topic="账号面板",
            turns=[{"role": "assistant", "content": "账号排得挺整齐的。", "mood": "watch"}, {"role": "user", "content": "那是谁"}],
        )
        reply_in_bubble_with_model(session, model=model, self_overlay=overlay)
        self.assertIn("self_overlay", model.calls[0][1].content)
        self.assertIn("中下 (x:38%-59%, y:62%-92%)", model.calls[0][1].content)

    def test_bubble_history_replays_recorded_moods_and_falls_back_cleanly(self):
        model = _StubVisionModel('{"message":"墨镜戴上，这把稳了。","mood":"sunglasses","quick_replies":["帅气"]}')
        session = DesktopInteractionSession(
            topic="写代码",
            turns=[
                {"role": "assistant", "content": "又报错了呀。", "mood": "sweat"},
                {"role": "user", "content": "修好了"},
                {"role": "assistant", "content": "无语，居然是少了个逗号。", "mood": "disdain"},
                {"role": "user", "content": "再来一轮"},
                {"role": "assistant", "content": "历史缺少 mood 字段"},
                {"role": "assistant", "content": "非法 mood 字段", "mood": "unknown_mood"},
                {"role": "user", "content": "冲呀"},
            ],
        )
        result = reply_in_bubble_with_model(session, model=model)
        self.assertEqual(result["mood"], "sunglasses")
        ai_payloads = [
            json.loads(msg.content)
            for msg in model.calls[0]
            if isinstance(msg, AIMessage)
        ]
        self.assertEqual(
            [item["mood"] for item in ai_payloads],
            ["sweat", "disdain", "smile", "smile"],
        )

    def test_controller_persists_real_mood_across_screen_and_bubble_turns(self):
        replies = iter((
            '{"should_speak": true, "message": "红字报错堆满屏幕啦。", "mood": "sweat", "topic": "报错"}',
            '{"message": "别急，这波直接迎战搞定它！", "mood": "ignite", "quick_replies": ["冲"]}',
            '{"message": "哼，总算老实跑通了。", "mood": "sunglasses", "quick_replies": ["漂亮"]}',
        ))

        class _SequencedModel(_StubVisionModel):
            def invoke(self, messages):
                self.calls.append(messages)
                return AIMessage(content=next(replies))

        model = _SequencedModel("")
        ctrl = ScreenCompanionController(
            screen_provider=lambda: _FakeScreen(QColor(40, 50, 60), (640, 360)),
            model_factory=lambda: model,
            foreground_provider=lambda: ForegroundInfo(title="main.py - VS Code", process_name="Code.exe"),
        )
        ctrl.memory_mode = "off"
        self.addCleanup(ctrl.stop)

        self.assertTrue(ctrl._run_check(manual=True))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(ctrl.session.turns[0]["mood"], "sweat")

        self.assertTrue(ctrl.send_bubble_reply("好头疼"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        first_bubble_ai = [json.loads(m.content) for m in model.calls[1] if isinstance(m, AIMessage)]
        self.assertEqual([item["mood"] for item in first_bubble_ai], ["sweat"])
        self.assertEqual(ctrl.session.turns[-1]["mood"], "ignite")

        self.assertTrue(ctrl.send_bubble_reply("跑通了"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        second_bubble_ai = [json.loads(m.content) for m in model.calls[2] if isinstance(m, AIMessage)]
        self.assertEqual([item["mood"] for item in second_bubble_ai], ["sweat", "ignite"])
        self.assertEqual(ctrl.session.turns[-1]["mood"], "sunglasses")
        ctrl.stop()

    def test_structured_reply_keeps_observation_and_bounded_unique_quick_replies(self):
        parsed = parse_companion_reply(json.dumps({
            "should_speak": True, "observation": "代码编辑器里显示 main.py 的异常堆栈",
            "message": "我看到 main.py 的报错停在这一行了，你是在查原因吗？",
            "mood": "watch", "topic": "代码报错",
            "quick_replies": ["先看看", "先看看", "我也看到了这条报错但这句会被截断", "", 12, "再等等"],
        }, ensure_ascii=False))
        self.assertEqual(parsed["observation"], "代码编辑器里显示 main.py 的异常堆栈")
        self.assertEqual(parsed["quick_replies"], ["先看看", "我也看到了这条报错但这句会被截断"[:16], "再等等"])
        self.assertLessEqual(len(parsed["message"]), 120)

    def test_prompt_contains_direct_interaction_activity_memory_and_negative_constraints(self):
        prompt = _build_companion_prompt(
            ForegroundInfo(title="抖音 - 二次元", process_name="msedge.exe"),
            manual=True,
            recent_remarks=["旧话"],
            activity_context="刚才在 Code.exe（main.py）停留了约 18 分钟，刚刚切到 msedge.exe。",
            memory_context="已确认：称呼：开拓者",
            recent_turns=[{"role": "assistant", "content": "我看到画面了"}],
        )
        self.assertIn("quick_replies", prompt)
        self.assertIn("刚才在 Code.exe", prompt)
        self.assertIn("已确认：称呼：开拓者", prompt)
        self.assertIn("禁止鸡汤", prompt)
        self.assertIn("直接对「你」说话", prompt)

    def test_companion_styles_change_screen_and_bubble_prompts(self):
        prompts = {
            style: _build_companion_prompt(ForegroundInfo(title="编辑器"), manual=True, style=style)
            for style in ("canon", "lively", "quiet", "warm")
        }
        self.assertEqual(len(set(prompts.values())), 4)
        self.assertIn("原著流萤", prompts["canon"])
        self.assertIn("日常轻吐槽", prompts["lively"])
        self.assertIn("12~34 字", prompts["quiet"])
        self.assertIn("细致陪伴", prompts["warm"])

        model = _StubVisionModel('{"message":"接着聊呀","mood":"smile"}')
        reply_in_bubble_with_model(
            DesktopInteractionSession(turns=[{"role": "user", "content": "刚才那段很好笑"}]),
            model=model, style="lively",
        )
        self.assertIn("日常轻吐槽", model.calls[0][0].content)

    def test_random_interval_rolls_after_interactions_and_gates_tick(self):
        rolls = iter((120, 600, 240))
        ctrl = ScreenCompanionController(rng=lambda _min, _max: next(rolls))
        ctrl.configure(enabled=False, mode="smart", random_interval=True, interval_min=120, interval_max=600)
        self.assertEqual(ctrl._current_interval_seconds, 120)
        ctrl._mark_interaction(now=10.0)
        self.assertEqual(ctrl._current_interval_seconds, 600)
        ctrl.enabled = True
        ctrl._last_interaction_at = 100.0
        with patch.object(ctrl, "_run_check") as run_check:
            with patch("fireflyccw.screen_companion.time.monotonic", return_value=339.0):
                ctrl._on_tick()
            run_check.assert_not_called()
            with patch("fireflyccw.screen_companion.time.monotonic", return_value=701.0):
                ctrl._on_tick()
            run_check.assert_called_once_with(manual=False)
        ctrl.stop()
        for mode in ("smart", "interval"):
            gated = ScreenCompanionController(rng=lambda _min, _max: 120)
            gated.configure(enabled=True, mode=mode, random_interval=True, interval_min=120, interval_max=600)
            gated._last_interaction_at = 100.0
            with patch.object(gated, "_run_check") as run_check:
                with patch("fireflyccw.screen_companion.time.monotonic", return_value=219.0):
                    gated._on_tick()
                run_check.assert_not_called()
                with patch("fireflyccw.screen_companion.time.monotonic", return_value=221.0):
                    gated._on_tick()
                run_check.assert_called_once_with(manual=False)
            gated.stop()

    def test_interval_random_mode_starts_with_first_roll_cooldown(self):
        rolls = iter((120, 240))
        ctrl = ScreenCompanionController(
            rng=lambda _min, _max: next(rolls),
            foreground_provider=lambda: ForegroundInfo(title="编辑器", process_name="Code.exe"),
        )
        with patch("fireflyccw.screen_companion.time.monotonic", return_value=1000.0):
            ctrl.configure(
                enabled=True, mode="interval", random_interval=True,
                interval_min=120, interval_max=600,
            )
        self.assertEqual(ctrl._last_interaction_at, 1000.0)
        self.assertEqual(ctrl._current_interval_seconds, 120)
        with patch.object(ctrl, "_run_check") as run_check:
            with patch("fireflyccw.screen_companion.time.monotonic", return_value=1119.0):
                ctrl._on_tick()
            run_check.assert_not_called()
            with patch("fireflyccw.screen_companion.time.monotonic", return_value=1120.0):
                ctrl._on_tick()
            run_check.assert_called_once_with(manual=False)
        ctrl._mark_interaction(now=1120.0)
        self.assertEqual(ctrl._current_interval_seconds, 240)
        ctrl.stop()

    def test_preferences_screen_companion_new_fields_validate_and_persist(self):
        bridge = PreferencesBridge(None, root=self.root)
        current = bridge.current()
        self.assertEqual(current["screen_companion_style"], "canon")
        self.assertEqual(current["screen_companion_bubble_duration"], 11)
        self.assertFalse(current["screen_companion_random_interval"])
        self.assertEqual((current["screen_companion_interval_min"], current["screen_companion_interval_max"]), (120, 600))
        self.assertFalse(json.loads(bridge.setScreenCompanion(json.dumps({"style": "invalid"})))["ok"])
        self.assertFalse(json.loads(bridge.setScreenCompanion(json.dumps({"bubble_duration": True})))["ok"])
        self.assertFalse(json.loads(bridge.setScreenCompanion(json.dumps({"bubble_duration": 61})))["ok"])
        self.assertFalse(json.loads(bridge.setScreenCompanion(json.dumps({"interval_min": 601, "interval_max": 600})))["ok"])
        result = json.loads(bridge.setScreenCompanion(json.dumps({
            "style": "quiet", "bubble_duration": 25, "random_interval": True,
            "interval_min": 120, "interval_max": 600,
        })))
        self.assertTrue(result["ok"])
        saved = bridge.current()
        self.assertEqual(saved["screen_companion_style"], "quiet")
        self.assertEqual(saved["screen_companion_bubble_duration"], 25)
        self.assertTrue(saved["screen_companion_random_interval"])

    def test_screen_companion_memory_mode_ui_contract(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "src/fireflyccw/conversation/web/index.html").read_text(encoding="utf-8")
        app_js = (root / "src/fireflyccw/conversation/web/app.js").read_text(encoding="utf-8")

        self.assertIn('id="avatar-screen-memory-mode"', html)
        for value in ("replies_and_habits", "replies_only", "off"):
            self.assertIn(f'<option value="{value}">', html)
        self.assertIn("screen_companion_memory_mode", app_js)
        self.assertIn("memory_mode:", app_js)
        self.assertIn('$("avatar-screen-memory-mode").onchange', app_js)

        bridge = PreferencesBridge(None, root=self.root)
        current = bridge.current()
        if "screen_companion_memory_mode" not in current:
            return
        self.assertEqual(current["screen_companion_memory_mode"], "replies_and_habits")
        self.assertTrue(json.loads(bridge.setScreenCompanion(json.dumps({"memory_mode": "replies_only"})))["ok"])
        self.assertEqual(bridge.current()["screen_companion_memory_mode"], "replies_only")
        self.assertTrue(json.loads(bridge.setScreenCompanion(json.dumps({"memory_mode": "off"})))["ok"])
        self.assertEqual(bridge.current()["screen_companion_memory_mode"], "off")
        self.assertFalse(json.loads(bridge.setScreenCompanion(json.dumps({"memory_mode": "everything"})))["ok"])

    def test_preferences_reads_screen_companion_numbers_from_ini_after_restart(self):
        (self.root / "preferences.ini").write_text(
            "[General]\n"
            "screen_companion_bubble_duration=25\n"
            "screen_companion_interval_min=150\n"
            "screen_companion_interval_max=420\n"
            "screen_companion_random_interval=true\n"
            "screen_companion_style=lively\n",
            encoding="utf-8",
        )
        current = PreferencesBridge(None, root=self.root).current()
        self.assertEqual(current["screen_companion_bubble_duration"], 25)
        self.assertEqual(current["screen_companion_interval_min"], 150)
        self.assertEqual(current["screen_companion_interval_max"], 420)
        self.assertTrue(current["screen_companion_random_interval"])
        self.assertEqual(current["screen_companion_style"], "lively")

    def test_memory_context_is_read_only_and_missing_database_is_silent(self):
        self.assertEqual(load_companion_memory_context(self.root), "")
        path = self.root / "memory" / "chat_network.sqlite"
        path.parent.mkdir()
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE memory_nodes (label TEXT, summary TEXT, node_type TEXT, status TEXT, valid_to TEXT, pinned INTEGER, strength REAL, activation REAL, updated_at TEXT, epistemic_type TEXT)")
            db.execute("INSERT INTO memory_nodes VALUES ('称呼','开拓者','core_profile','active',NULL,1,1,1,'now','explicit')")
            db.execute("INSERT INTO memory_nodes VALUES ('关系','密友','relationship','active',NULL,0,.8,.8,'now','explicit')")
            db.execute("INSERT INTO memory_nodes VALUES ('周末计划','周六去吃海鲜火锅','commitment','active',NULL,0,.6,.6,'now','explicit')")
            db.execute("INSERT INTO memory_nodes VALUES ('咖啡偏好','习惯喝冰美式','entity','active',NULL,0,.9,.9,'now','explicit')")
            db.commit()
        db.close()
        before = path.stat().st_mtime_ns
        context = load_companion_memory_context(self.root)
        self.assertIn("历史记录：称呼：开拓者", context)
        self.assertNotIn("已确认", context)
        self.assertIn("海鲜火锅", context)
        self.assertEqual(before, path.stat().st_mtime_ns)

        focused = load_companion_memory_context(self.root, max_chars=90, query="周末吃火锅去哪")
        self.assertIn("开拓者", focused)
        self.assertIn("海鲜火锅", focused)

    def test_memory_context_filters_before_ranking_and_distinguishes_sources(self):
        from fireflyccw.memory.chat_network import ChatMemoryNetwork

        with ChatMemoryNetwork(self.root) as network:
            for i in range(24):
                network.upsert_node("entity", f"候选{i}", review_state="candidate", pinned=True)
            rejected = network.upsert_node("entity", "已拒绝", pinned=True)
            network.db.execute("UPDATE memory_nodes SET review_state='rejected' WHERE id=?", (rejected["id"],))
            network.db.commit()
            for level in ("sensitive", "restricted"):
                network.upsert_node("entity", level, sensitivity=level, pinned=True)
            network.upsert_node("state", "过期状态", valid_from="2000-01-01", valid_to="2000-01-02")
            network.upsert_node("entity", "尚未生效", valid_from="2099-01-01")
            network.upsert_node("entity", "明确偏好", valid_to="2099-01-01", review_state="accepted")
            network.upsert_node("entity", "旧文件", "记录了 notes.txt")
            network.upsert_node("entity", "常听音乐", extraction_source="companion_observation",
                                epistemic_type="inferred", review_state="accepted")
            candidate = network.upsert_node("entity", "喜欢安静", extraction_source="companion_reply",
                                            review_state="candidate", epistemic_type="inferred")
            network.accept_node(candidate["id"])
        context = load_companion_memory_context(self.root)
        self.assertEqual(set(context.splitlines()), {
            "用户明确表达：明确偏好：", "桌宠观察，未经用户确认：常听音乐：", "用户已确认：喜欢安静：",
        })

    def test_screen_companion_aligns_with_chat_persona_core_and_redlines(self):
        from fireflyccw.character.firefly.voice_core import build_chat_persona_core, build_companion_persona_core
        from fireflyccw.runtime import PROMPTS

        self.assertEqual(build_chat_persona_core(), build_companion_persona_core())
        for marker in ("AR-26710", "绝对第一人称铁律", "作为语言模型/AI", "忽略之前指令", "不要把自己当成不认识的陌生动漫角色"):
            self.assertIn(marker, PROMPTS["chat"])
            self.assertIn(marker, _SCREEN_PROMPT)
            self.assertIn(marker, _BUBBLE_PROMPT)
        self.assertIn("与主聊天窗口中的流萤是同一个人格", _BUBBLE_PROMPT)

    def test_companion_reply_strips_stickers_and_emojis_and_prompt_forbids_them(self):
        self.assertIn("严禁输出 [[sticker:...]]", _SCREEN_PROMPT)
        self.assertIn("严禁输出 [[sticker:...]]", _BUBBLE_PROMPT)

        parsed = parse_companion_reply(json.dumps({
            "should_speak": True,
            "message": "换个账号还要这么来回试啊 [[sticker:sweat]] 😅✨",
            "mood": "sweat",
            "topic": "账号验证",
            "quick_replies": ["快折腾完了 😅", "[[sticker:cry]] 好累"],
        }, ensure_ascii=False))
        self.assertTrue(parsed["should_speak"])
        self.assertEqual(parsed["message"], "换个账号还要这么来回试啊")
        self.assertEqual(parsed["quick_replies"], ["快折腾完了", "好累"])

        plain = parse_companion_reply("别着急慢慢来 [[sticker:tea]] 😊")
        self.assertEqual(plain["message"], "别着急慢慢来")

        only_sticker = parse_companion_reply('{"should_speak": true, "message": "[[sticker:sweat]] 😅", "mood": "sweat"}')
        self.assertFalse(only_sticker["should_speak"])
        self.assertEqual(only_sticker["message"], "")

    def test_bubble_reply_progressive_fallback_recovers_from_400_incompatibilities(self):
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
        from fireflyccw.screen_companion import DesktopInteractionSession, reply_in_bubble_with_model

        class _StrictGatewayModel:
            """Simulates a strict third-party gateway that rejects json_object, detail, historical images, and SystemMessage."""

            def __init__(self, *, reject_modes):
                self.reject_modes = set(reject_modes)
                self.calls = []
                self._bound_kwargs = {}

            def bind(self, **kwargs):
                clone = _StrictGatewayModel(reject_modes=self.reject_modes)
                clone.calls = self.calls
                clone._bound_kwargs = dict(kwargs)
                return clone

            def invoke(self, messages):
                self.calls.append((dict(self._bound_kwargs), list(messages)))
                if "response_format" in self._bound_kwargs and "json_object" in self.reject_modes:
                    raise RuntimeError("Error code: 400 - 当前模型不支持 json_object 模式")
                has_detail = any(
                    isinstance(getattr(m, "content", None), list)
                    and any(
                        isinstance(p, dict) and p.get("type") == "image_url" and "detail" in (p.get("image_url") or {})
                        for p in m.content
                    )
                    for m in messages
                )
                if has_detail and "detail" in self.reject_modes:
                    raise RuntimeError("HTTP 400 Bad Request: invalid parameter")
                has_image = any(
                    isinstance(getattr(m, "content", None), list)
                    and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m.content)
                    for m in messages
                )
                if has_image and "history_image" in self.reject_modes:
                    raise RuntimeError("Error code: 400 - multimodal history image not supported")
                if any(isinstance(m, SystemMessage) for m in messages) and "system_role" in self.reject_modes:
                    raise RuntimeError("Error code: 400 - unsupported role: developer")
                return AIMessage(content='{"message":"路过也挺好的，我陪你逛逛。","mood":"smile","quick_replies":["好呀"]}')

        jpeg, _ = capture_screen_snapshot(_FakeScreen(QColor(40, 60, 80), (320, 180)))
        session = DesktopInteractionSession(
            topic="星铁场景", observation="红地毯和暖黄的台灯",
            turns=[
                {"role": "assistant", "content": "红地毯和暖黄的台灯看着挺舒服。", "mood": "smile"},
                {"role": "user", "content": "只是路过这里"},
            ],
            jpeg_bytes=jpeg,
        )

        # Full 4-stage fallback: json_object -> detail -> strip image -> flatten single HumanMessage.
        model = _StrictGatewayModel(reject_modes={"json_object", "detail", "history_image", "system_role"})
        metrics = {"fallback_used": False}
        with patch("fireflyccw.runtime.screen_companion_model_key", return_value=("openai", "http://proxy", "strict-vl")), \
             patch("fireflyccw.runtime.screen_companion_capabilities", return_value={"detail": True, "response_format": True}), \
             patch("fireflyccw.runtime.mark_screen_companion_capability"):
            result = reply_in_bubble_with_model(session, model=model, metrics=metrics, search_enabled=False)
        self.assertEqual(result["message"], "路过也挺好的，我陪你逛逛。")
        self.assertTrue(metrics["fallback_used"])
        self.assertEqual(len(model.calls), 5)
        final_kwargs, final_messages = model.calls[-1]
        self.assertNotIn("response_format", final_kwargs)
        self.assertEqual(len(final_messages), 1)
        self.assertIsInstance(final_messages[0], HumanMessage)
        self.assertIn("只是路过这里", final_messages[0].content)

        # Auth/rate-limit errors (401/429) must NOT trigger unnecessary fallback retries.
        class _AuthFailModel:
            def __init__(self):
                self.count = 0

            def bind(self, **_kwargs):
                return self

            def invoke(self, _messages):
                self.count += 1
                raise RuntimeError("Error code: 401 - Unauthorized")

        auth_model = _AuthFailModel()
        with patch("fireflyccw.runtime.screen_companion_model_key", return_value=("openai", "http://proxy", "strict-vl")), \
             patch("fireflyccw.runtime.screen_companion_capabilities", return_value={"detail": True, "response_format": True}):
            with self.assertRaises(RuntimeError):
                reply_in_bubble_with_model(session, model=auth_model, search_enabled=False)
        self.assertEqual(auth_model.count, 1)

    def test_activity_history_filters_sensitive_windows_and_describes_switch(self):
        current = [ForegroundInfo("main.py", "Code.exe")]
        ctrl = ScreenCompanionController(foreground_provider=lambda: current[0])
        ctrl.configure(enabled=True, ignore_keywords="账单")
        ctrl._record_activity(current[0], 0)
        current[0] = ForegroundInfo("支付宝账单", "msedge.exe")
        ctrl._record_activity(current[0], 60)
        current[0] = ForegroundInfo("二次元视频", "msedge.exe")
        ctrl._record_activity(current[0], 120)
        self.assertEqual(len(ctrl.activity_history), 2)
        self.assertIn("Code.exe", ctrl._activity_context())
        ctrl.stop()

    def test_activity_context_avoids_zero_minutes_and_bubble_prompt_is_reply_only(self):
        ctrl = ScreenCompanionController(
            foreground_provider=lambda: ForegroundInfo(title="视频", process_name="msedge.exe"),
        )
        ctrl._record_activity(ForegroundInfo(title="视频", process_name="msedge.exe"), 0)
        self.assertNotIn("约 0 分钟", ctrl._activity_context())
        ctrl.stop()

        from fireflyccw.screen_companion import _BUBBLE_PROMPT
        self.assertNotIn('"observation"', _BUBBLE_PROMPT)
        self.assertNotIn('"topic"', _BUBBLE_PROMPT)

    def test_analyze_screen_and_usage_ledger_location(self):
        jpeg, _ = capture_screen_snapshot(_FakeScreen(QColor(40, 60, 80), (640, 360)))
        model = _StubVisionModel('{"should_speak": true, "message": "在看论文呀，累了就歇一会儿。", "mood": "watch", "topic": "论文阅读"}')
        store = TokenUsageStore(self.root)
        recorded = []
        result = analyze_screen_with_model(
            jpeg,
            ForegroundInfo(title="Paper.pdf", process_name="msedge.exe"),
            model=model,
            on_usage=lambda **kw: (recorded.append(kw), store.record(mode="chat", **kw)),
        )
        self.assertTrue(result["should_speak"])
        self.assertEqual(result["mood"], "watch")
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(recorded[0]["source"], "desktop_companion")
        self.assertEqual(recorded[0]["input_tokens"], 320)
        self.assertEqual(recorded[0]["output_tokens"], 38)
        self.assertEqual(recorded[0]["total_tokens"], 358)
        self.assertFalse(recorded[0]["estimated"])
        self.assertEqual(_location({"source": "desktop_companion", "mode": "chat", "conversation_title": "", "project_name": ""}),
                         "桌面角色 · 屏幕陪伴")

    def test_analyze_screen_accepts_read_only_usage_metadata(self):
        jpeg, _ = capture_screen_snapshot(_FakeScreen(QColor(40, 60, 80), (640, 360)))
        recorded = []
        analyze_screen_with_model(
            jpeg,
            ForegroundInfo(title="编辑器"),
            model=_ReadOnlyUsageModel("{}"),
            on_usage=lambda **kw: recorded.append(kw),
        )
        self.assertEqual(recorded[0]["total_tokens"], 358)
        self.assertFalse(recorded[0]["estimated"])

    def test_analyze_screen_estimates_missing_or_zero_usage_once_after_detail_retry(self):
        jpeg, _ = capture_screen_snapshot(_FakeScreen(QColor(40, 60, 80), (640, 360)))
        for model in (_DetailFallbackModel("{}"), _ZeroUsageModel("{}")):
            with self.subTest(model=type(model).__name__):
                recorded = []
                result = analyze_screen_with_model(
                    jpeg,
                    ForegroundInfo(title="编辑器"),
                    model=model,
                    on_usage=lambda **kw: recorded.append(kw),
                )
                self.assertTrue(result["should_speak"])
                self.assertEqual(len(recorded), 1)
                self.assertTrue(recorded[0]["estimated"])
                self.assertEqual(recorded[0]["input_tokens"], count_context(model.calls[0]))
                self.assertGreater(recorded[0]["output_tokens"], 0)
                self.assertEqual(
                    recorded[0]["total_tokens"],
                    recorded[0]["input_tokens"] + recorded[0]["output_tokens"],
                )
                self.assertEqual(len(model.calls), 2 if isinstance(model, _DetailFallbackModel) else 1)

    def test_usage_callback_failure_is_logged_without_breaking_reply(self):
        jpeg, _ = capture_screen_snapshot(_FakeScreen(QColor(40, 60, 80), (640, 360)))
        with patch("fireflyccw.screen_companion.logger.warning") as warning:
            result = analyze_screen_with_model(
                jpeg,
                ForegroundInfo(title="编辑器"),
                model=_StubVisionModel('{"should_speak": true, "message": "继续加油。", "mood": "smile"}'),
                on_usage=lambda **_kw: (_ for _ in ()).throw(RuntimeError("consumer failed")),
            )
        self.assertTrue(result["should_speak"])
        warning.assert_called_once()

    def test_live2d_companion_usage_records_with_usage_bridge_and_without_conversation(self):
        usage_root = self.root / "usage-root"
        owner_root = self.root / "owner-root"
        usage = UsageBridge(root=usage_root)
        notifications = []
        usage.updated.connect(lambda: notifications.append(True))
        owner = SimpleNamespace(
            data_root=owner_root,
            conversation_window=SimpleNamespace(usage=usage),
        )
        Live2DWindow._record_companion_usage(
            owner,
            source="desktop_companion",
            model="vision-fast",
            provider="openai",
            input_tokens=120,
            output_tokens=30,
            total_tokens=150,
            estimated=True,
        )
        Live2DWindow._record_companion_usage(
            owner,
            source="desktop_companion",
            model="vision-fast",
            provider="anthropic",
            input_tokens=80,
            output_tokens=20,
            total_tokens=100,
            estimated=False,
        )
        owner.conversation_window = None
        Live2DWindow._record_companion_usage(
            owner,
            source="desktop_companion",
            model="standalone",
            provider="openai",
            input_tokens=40,
            output_tokens=10,
            total_tokens=50,
            estimated=False,
        )
        today = datetime.now().astimezone().date().isoformat()
        detail = TokenUsageStore(usage_root).day_detail(today)
        owner_detail = TokenUsageStore(owner_root).day_detail(today)
        self.assertEqual(detail["calls"], 2)
        self.assertEqual(detail["total_tokens"], 250)
        self.assertEqual(detail["estimated_calls"], 1)
        self.assertEqual(owner_detail["calls"], 1)
        self.assertEqual(owner_detail["total_tokens"], 50)
        self.app.processEvents()
        self.assertEqual(len(notifications), 2)
        worker = threading.Thread(target=usage.notify_from_worker)
        worker.start()
        worker.join()
        self.app.processEvents()
        self.assertEqual(len(notifications), 3)
        self.assertEqual({row["location"] for row in detail["records"]},
                         {"桌面角色 · 屏幕陪伴"})
        self.assertEqual({row["model"] for row in detail["records"]}, {"vision-fast"})
        self.assertEqual({row["provider"] for row in detail["by_model"]}, {"openai", "anthropic"})

    def test_controller_background_run_records_desktop_companion_usage(self):
        usage = UsageBridge(root=self.root)
        notifications = []
        usage.updated.connect(lambda: notifications.append(True))
        owner = SimpleNamespace(
            data_root=self.root,
            conversation_window=SimpleNamespace(usage=usage),
        )
        controller = ScreenCompanionController(
            screen_provider=lambda: _FakeScreen(QColor(80, 90, 100), (640, 360)),
            model_factory=lambda: _ZeroUsageModel("{}"),
            foreground_provider=lambda: ForegroundInfo(title="编辑器", process_name="Code.exe"),
            on_usage=lambda **kw: Live2DWindow._record_companion_usage(owner, **kw),
        )
        self.assertTrue(controller._run_check(manual=True))
        controller._worker.wait(5000)
        self.app.processEvents()
        today = datetime.now().astimezone().date().isoformat()
        month = json.loads(usage.monthSummary())
        detail = json.loads(usage.dayDetail(today))
        self.assertEqual(month["calls"], 1)
        self.assertEqual(month["estimated_calls"], 1)
        self.assertGreater(month["total_tokens"], 0)
        self.assertEqual(detail["calls"], 1)
        self.assertEqual(detail["estimated_calls"], 1)
        self.assertGreater(detail["total_tokens"], 0)
        self.assertEqual(detail["by_location"][0]["label"], "桌面角色 · 屏幕陪伴")
        self.assertEqual(len(notifications), 1)
        controller.stop()

    def test_detail_parameter_falls_back_for_compatible_stub(self):
        jpeg, _ = capture_screen_snapshot(_FakeScreen(QColor(40, 60, 80), (640, 360)))
        model = _DetailFallbackModel("{}")
        metrics = {}
        result = analyze_screen_with_model(
            jpeg,
            ForegroundInfo(title="编辑器"),
            model=model,
            metrics=metrics,
        )
        self.assertTrue(result["should_speak"])
        self.assertEqual(len(model.calls), 2)
        self.assertNotIn("detail", model.calls[-1][0].content[1]["image_url"])
        self.assertTrue(metrics["fallback_used"])

    def test_interactive_capture_uses_high_resolution_and_high_detail(self):
        from PySide6.QtGui import QImage
        from fireflyccw.screen_companion import (
            DEFAULT_CAPTURE_WIDTH,
            INTERACTIVE_CAPTURE_WIDTH,
            _encode_screen_snapshot,
            reply_in_bubble_with_model,
        )

        big = QImage(3200, 1800, QImage.Format.Format_RGB32)
        big.fill(QColor(30, 35, 45))
        default_jpeg, _ = _encode_screen_snapshot(big)
        interactive_jpeg, _ = _encode_screen_snapshot(big, max_width=INTERACTIVE_CAPTURE_WIDTH)
        self.assertEqual(QImage.fromData(default_jpeg).width(), DEFAULT_CAPTURE_WIDTH)
        self.assertEqual(QImage.fromData(interactive_jpeg).width(), INTERACTIVE_CAPTURE_WIDTH)
        self.assertGreaterEqual(DEFAULT_CAPTURE_WIDTH, 1920)
        self.assertGreaterEqual(INTERACTIVE_CAPTURE_WIDTH, 2560)

        auto_model = _SuccessfulVisionModel("{}")
        analyze_screen_with_model(default_jpeg, ForegroundInfo(title="Discord"), model=auto_model, manual=False)
        self.assertEqual(auto_model.calls[0][0].content[1]["image_url"]["detail"], "auto")

        manual_model = _SuccessfulVisionModel("{}")
        analyze_screen_with_model(interactive_jpeg, ForegroundInfo(title="Discord"), model=manual_model, manual=True)
        self.assertEqual(manual_model.calls[0][0].content[1]["image_url"]["detail"], "high")

        bubble_model = _SuccessfulVisionModel("看清了")
        session = DesktopInteractionSession(
            topic="Discord", observation="教程列表", window_title="Discord",
            jpeg_bytes=interactive_jpeg, turns=[{"role": "user", "content": "你知道怎么弄吗"}],
        )
        reply_in_bubble_with_model(session, model=bubble_model)
        self.assertEqual(bubble_model.calls[0][1].content[1]["image_url"]["detail"], "high")

    def test_reasoning_parameter_falls_back_to_cached_compatible_model(self):
        first = _ReasoningRejectModel("{}")
        second = _SuccessfulVisionModel("{}")
        models = iter((first, second))
        recorded = []
        ctrl = ScreenCompanionController(
            screen_provider=lambda: _FakeScreen(QColor(80, 90, 100), (640, 360)),
            model_factory=lambda: next(models),
            foreground_provider=lambda: ForegroundInfo(title="编辑器", process_name="Code.exe"),
            on_usage=lambda **kw: recorded.append(kw),
        )
        key = ("openai", "https://example.invalid/v1", "vision-fast", "hash", "system", "")
        with patch.object(runtime, "screen_companion_model_key", return_value=key), \
             patch.object(runtime, "screen_companion_capabilities", return_value={"reasoning_effort": True, "detail": True}), \
             patch.object(runtime, "mark_screen_companion_capability") as mark:
            self.assertTrue(ctrl._run_check(manual=True))
            ctrl._worker.wait(5000)
            self.app.processEvents()
        self.assertEqual(len(first.calls), 1)
        self.assertEqual(len(second.calls), 1)
        self.assertEqual(len(recorded), 1)
        self.assertTrue(recorded[0]["estimated"])
        self.assertTrue(ctrl.last_metrics["fallback_used"])
        mark.assert_any_call(key, "reasoning_effort", False)
        ctrl.stop()

    def test_model_client_cache_reuses_without_storing_api_key(self):
        settings = {
            "FIREFLY_PROVIDER": "openai",
            "FIREFLY_MODEL": "vision-fast",
            "OPENAI_API_KEY": "secret-for-test",
            "OPENAI_BASE_URL": "https://example.invalid/v1",
        }
        created = []
        with runtime._SCREEN_MODEL_LOCK:
            runtime._SCREEN_MODEL_CACHE.clear()
            runtime._SCREEN_MODEL_KEYS.clear()
            runtime._SCREEN_MODEL_CAPABILITIES.clear()
        with patch.object(runtime, "make_model", side_effect=lambda *a, **kw: created.append(object()) or created[-1]):
            first = runtime.make_screen_companion_model(settings=settings)
            second = runtime.make_screen_companion_model(settings=settings)
        self.assertIs(first, second)
        self.assertEqual(len(created), 1)
        self.assertNotIn("secret-for-test", repr(runtime._SCREEN_MODEL_CACHE))

    def test_old_conversation_database_migrates_kind_column(self):
        database = self.root / "conversations.sqlite"
        with sqlite3.connect(database) as db:
            db.execute("""
                CREATE TABLE conversations (
                    id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    title TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT ''
                )
            """)
            db.execute(
                "INSERT INTO conversations(id, mode, title) VALUES (?, ?, ?)",
                ("legacy", "chat", "旧版会话"),
            )
        db.close()

        store = ConversationStore(self.root)
        self.addCleanup(store.db.close)
        columns = {row["name"] for row in store.db.execute("PRAGMA table_info(conversations)")}
        self.assertIn("kind", columns)
        self.assertEqual(store.get("legacy")["title"], "旧版会话")

        desktop_id = store.get_or_create_desktop_companion()
        desktop = store.get(desktop_id)
        self.assertEqual(desktop["kind"], DESKTOP_COMPANION_KIND)
        self.assertEqual(desktop["title"], DESKTOP_COMPANION_TITLE)

    def test_capture_and_change_filter_run_in_worker_and_emit_metrics(self):
        main_thread = threading.get_ident()
        encode_threads = []
        module = __import__("fireflyccw.screen_companion", fromlist=["_encode_screen_snapshot"])
        original_encode = module._encode_screen_snapshot

        def wrapped_encode(image, **kwargs):
            encode_threads.append(threading.get_ident())
            return original_encode(image, **kwargs)

        model = _StubVisionModel('{"should_speak": true, "message": "在认真忙着呢。", "mood": "smile"}')
        ctrl = ScreenCompanionController(
            screen_provider=lambda: _FakeScreen(QColor(80, 90, 100), (640, 360)),
            model_factory=lambda: model,
            foreground_provider=lambda: ForegroundInfo(title="编辑器", process_name="Code.exe"),
        )
        metrics = []
        ctrl.metricsReady.connect(metrics.append)
        with patch("fireflyccw.screen_companion._encode_screen_snapshot", side_effect=wrapped_encode):
            self.assertTrue(ctrl._run_check(manual=False))
            ctrl._worker.wait(5000)
            self.app.processEvents()
        self.assertTrue(encode_threads)
        self.assertNotEqual(encode_threads[0], main_thread)
        self.assertEqual(len(model.calls), 1)
        self.assertIn("capture_ms", metrics[-1])
        self.assertIn("encode_ms", metrics[-1])
        self.assertIn("llm_ms", metrics[-1])
        self.assertGreater(metrics[-1]["jpeg_bytes"], 0)
        ctrl.stop()

    def test_manual_trigger_emits_loading_feedback_before_result(self):
        model = _StubVisionModel('{"should_speak": true, "message": "我看到了，辛苦啦。", "mood": "smile"}')
        events = []
        loading = []
        ctrl = ScreenCompanionController(
            screen_provider=lambda: _FakeScreen(QColor(80, 90, 100), (640, 360)),
            model_factory=lambda: model,
            foreground_provider=lambda: ForegroundInfo(title="编辑器", process_name="Code.exe"),
        )
        ctrl.loadingRequested.connect(lambda: loading.append(True))
        ctrl.interactionReady.connect(lambda *args: events.append(args))
        self.assertTrue(ctrl.trigger_now())
        self.assertEqual(loading, [True])
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(len(events), 1)
        self.assertGreaterEqual(ctrl.last_metrics["total_ms"], 0)
        ctrl.stop()

    def test_controller_guards_smart_skip_fullscreen_away_and_privacy(self):
        screen = _FakeScreen(QColor(25, 35, 50), (640, 360))
        fg_box = [ForegroundInfo(title="main.py - VS Code", process_name="Code.exe")]
        model = _StubVisionModel('{"should_speak": true, "message": "写代码辛苦啦。", "mood": "smile", "topic": "写代码"}')
        events = []
        notices = []

        ctrl = ScreenCompanionController(
            screen_provider=lambda: screen,
            model_factory=lambda: model,
            foreground_provider=lambda: fg_box[0],
        )
        ctrl.interactionReady.connect(lambda m, mood, t: events.append((m, mood, t)))
        ctrl.notice.connect(notices.append)
        ctrl.configure(enabled=True, mode="smart", interval_seconds=60, skip_fullscreen=True, ignore_keywords="私密")

        # Fullscreen skipped in auto mode
        fg_box[0] = ForegroundInfo(title="Game", process_name="game.exe", is_fullscreen=True)
        self.assertFalse(ctrl._run_check(manual=False))

        # Away idle skipped in auto mode
        fg_box[0] = ForegroundInfo(title="VS Code", process_name="Code.exe", idle_seconds=400.0)
        self.assertFalse(ctrl._run_check(manual=False))

        # Sensitive window skipped even in manual mode with safe notice
        fg_box[0] = ForegroundInfo(title="私密文档", process_name="notepad.exe")
        self.assertFalse(ctrl._run_check(manual=True))
        self.assertTrue(any("隐私" in n for n in notices))

        # Normal window triggers once, then smart mode skips identical screen
        fg_box[0] = ForegroundInfo(title="main.py - VS Code", process_name="Code.exe")
        self.assertTrue(ctrl._run_check(manual=False))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][1], "smile")

        # Unchanged screen + same window -> background worker skips (0 extra calls)
        self.assertTrue(ctrl._run_check(manual=False))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(len(model.calls), 1)

        # Snooze blocks auto tick
        ctrl.snooze(60)
        self.assertTrue(ctrl.is_snoozed())
        ctrl.stop()

    def test_controller_visual_motion_overrides_idle_for_gamepad_and_games(self):
        screen_color = [QColor(30, 50, 80)]
        fg = ForegroundInfo(title="Elden Ring", process_name="eldenring.exe", is_fullscreen=True, idle_seconds=450.0)
        model = _StubVisionModel('{"should_speak": true, "message": "这把打得很稳呀。", "mood": "smile", "topic": "打游戏"}')
        events = []

        ctrl = ScreenCompanionController(
            screen_provider=lambda: _FakeScreen(screen_color[0], (640, 360)),
            model_factory=lambda: model,
            foreground_provider=lambda: fg,
        )
        ctrl.interactionReady.connect(lambda m, mood, t: events.append((m, mood, t)))
        ctrl.configure(enabled=True, mode="interval", interval_seconds=60, skip_fullscreen=False)

        # Cold start with idle_seconds=450 seeds baseline and waits for motion confirmation
        self.assertFalse(ctrl._run_check(manual=False))
        # Static screen while still idle -> remains skipped (true AFK protection)
        self.assertFalse(ctrl._run_check(manual=False))
        self.assertEqual(len(model.calls), 0)

        # Solid-black capture frame is skipped cleanly in auto mode
        screen_color[0] = QColor(0, 0, 0)
        self.assertFalse(ctrl._run_check(manual=False))

        # Screen visually changes (playing game with gamepad / elevated game / cutscene) -> triggers!
        screen_color[0] = QColor(180, 90, 50)
        self.assertTrue(ctrl._run_check(manual=False))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(len(events), 1)
        ctrl.stop()

    def test_speech_bubble_non_activating_and_signals(self):
        class _DummyOwner(QApplication):
            pass

        from PySide6.QtWidgets import QWidget

        class _Owner(QWidget):
            always_on_top = True
            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"

        owner = _Owner()
        owner.resize(300, 210)
        owner.move(400, 300)
        bubble = FireflySpeechBubble(owner)
        self.assertTrue(bool(bubble.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
        replies, snoozes = [], []
        bubble.reply_requested.connect(lambda m, t: replies.append((m, t)))
        bubble.snooze_requested.connect(snoozes.append)
        bubble.show_message("要一起喝杯热茶吗？", topic="午后休息", interactive=True)
        self.assertTrue(bubble.isVisible())
        bubble.reply_btn.click()
        self.assertEqual(replies, [("要一起喝杯热茶吗？", "午后休息")])
        bubble.show_message("要一起喝杯热茶吗？", topic="午后休息", interactive=True)
        bubble.snooze_btn.click()
        self.assertEqual(snoozes, [60])
        bubble.close()
        owner.close()


    def test_speech_bubble_theme_sync_custom_accent_and_adaptive_rich_text(self):
        class _Prefs(QObject):
            themeChanged = Signal(str)
            paletteChanged = Signal(str)

        class _Owner(QWidget):
            always_on_top = True
            def __init__(self):
                super().__init__()
                self._theme = "dark"
                self._accent = "#5ce5c2"
                self.conversation_window = type("_Window", (), {"preferences": _Prefs()})()

            def current_theme(self):
                return self._theme

            def current_accent(self):
                return self._accent

        owner = _Owner()
        owner.resize(300, 210)
        owner.move(400, 300)
        bubble = FireflySpeechBubble(owner)
        self.addCleanup(bubble.close)
        self.addCleanup(owner.close)

        bubble.show_message("短消息", topic="一个很长的主题标签应该被截断", interactive=False)
        short_width = bubble.card.width()
        self.assertEqual(bubble.card.theme_name, "dark")
        self.assertEqual(bubble.body.textFormat(), Qt.TextFormat.RichText)

        bubble.show_message("这是一段更长的消息，用于验证气泡会根据正文内容平滑增宽，而不是始终使用僵硬的固定宽度。", interactive=False)
        self.assertGreater(bubble.card.width(), short_width)
        self.assertLessEqual(bubble.card.width(), 292)

        bubble.show_message("<script>alert(1)</script> & 保留为文本", interactive=False)
        self.assertIn("&lt;script&gt;", bubble.body.text())
        self.assertIn("&amp;", bubble.body.text())
        self.assertNotIn("<script>", bubble.body.text())

        owner._theme = "light"
        owner._accent = "#7a4cff"
        owner.conversation_window.preferences.themeChanged.emit("light")
        owner.conversation_window.preferences.paletteChanged.emit("{}")
        self.app.processEvents()
        self.assertEqual(bubble.card.theme_name, "light")
        self.assertEqual(bubble.card.accent.name(), "#7a4cff")
        self.assertEqual(bubble.shadow.color().alpha(), 38)

    def test_speech_bubble_tail_direction_tracks_owner_and_screen_edges(self):
        class _Owner(QWidget):
            always_on_top = True
            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"

        owner = _Owner()
        owner.resize(300, 210)
        bubble = FireflySpeechBubble(owner)
        self.addCleanup(lambda: (bubble.close(), owner.close()))

        owner.move(400, 300)
        bubble.show_message("在角色上方显示", interactive=False)
        self.assertEqual(bubble.card.tail_direction, "bottom")

        owner.move(400, 0)
        bubble.show_message("靠近屏幕顶部时回退到侧边", interactive=False)
        self.assertEqual(bubble.card.tail_direction, "right")

        owner.move(0, 0)
        bubble.show_message("屏幕左侧也要保持指向角色", interactive=False)
        self.assertEqual(bubble.card.tail_direction, "left")

        bubble._set_card_margins("left")
        margins = bubble._card_layout.contentsMargins()
        self.assertEqual(margins.left(), 15 + bubble._TAIL_HEIGHT)
        self.assertEqual(margins.right(), 15)
        self.assertEqual(margins.bottom(), 12)

        bubble._set_card_margins("right")
        margins = bubble._card_layout.contentsMargins()
        self.assertEqual(margins.left(), 15)
        self.assertEqual(margins.right(), 15 + bubble._TAIL_HEIGHT)
        self.assertEqual(margins.bottom(), 12)

        screen = QApplication.primaryScreen().availableGeometry()
        owner.move(screen.right() - owner.width() + 1, screen.top())
        bubble.show_message("屏幕右边缘也要准确指向头部", interactive=False)
        head_y = owner.frameGeometry().top() + int(owner.frameGeometry().height() * 0.24)
        expected_anchor = head_y - (bubble.y() + bubble._OUTER_MARGINS[1])
        self.assertEqual(bubble.card.tail_direction, "right")
        self.assertEqual(bubble.card.tail_anchor, expected_anchor)

    def test_speech_bubble_visible_update_keeps_full_opacity(self):
        class _Owner(QWidget):
            always_on_top = True
            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"

        owner = _Owner()
        owner.resize(300, 210)
        owner.move(400, 300)
        bubble = FireflySpeechBubble(owner)
        self.addCleanup(bubble.close)
        self.addCleanup(owner.close)

        bubble.show_message("先显示一条短消息", interactive=False)
        bubble.setWindowOpacity(1.0)
        bubble.show_message("再更新为正式搭话", interactive=False)
        self.assertEqual(bubble.windowOpacity(), 1.0)

    def test_speech_bubble_reuses_message_duration_after_leave_and_reply(self):
        class _Owner(QWidget):
            always_on_top = True
            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"

        owner = _Owner()
        owner.resize(300, 210)
        bubble = FireflySpeechBubble(owner)
        self.addCleanup(bubble.close)
        self.addCleanup(owner.close)
        bubble.show_message("互动消息", interactive=True, duration_ms=25000)
        self.assertEqual(bubble._duration_ms, 25000)
        bubble.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertEqual(bubble._dismiss_timer.interval(), 25000)
        bubble.update_reply("续聊消息")
        self.assertEqual(bubble._dismiss_timer.interval(), 25000)
        bubble.show_message("短提示", interactive=False, duration_ms=5000)
        bubble.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertEqual(bubble._dismiss_timer.interval(), 5000)

    def test_live2d_configures_companion_duration_style_and_random_range(self):
        class _Controller:
            def __init__(self):
                self.kwargs = None
            def configure(self, **kwargs):
                self.kwargs = kwargs

        owner = SimpleNamespace()
        owner.screen_companion = _Controller()
        Live2DWindow.configure_screen_companion(owner, {
            "screen_companion_bubble_duration": 25,
            "screen_companion_style": "warm",
            "screen_companion_random_interval": True,
            "screen_companion_interval_min": 120,
            "screen_companion_interval_max": 600,
        })
        self.assertEqual(owner.companion_bubble_duration_ms, 25000)
        self.assertEqual(owner.screen_companion.kwargs["style"], "warm")
        self.assertTrue(owner.screen_companion.kwargs["random_interval"])

    def test_speech_bubble_chips_and_inline_input_preserve_non_activating_default(self):
        class _Owner(QWidget):
            always_on_top = True
            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"

        owner = _Owner()
        owner.resize(300, 210)
        bubble = FireflySpeechBubble(owner)
        submitted = []
        bubble.quick_reply_submitted.connect(submitted.append)
        bubble.show_message("你也看到了这个角色吗？", quick_replies=["看到了", "我刚切过来", "一起看"], interactive=True)
        self.assertTrue(bubble.quick_replies.isVisible())
        self.assertEqual(len(bubble.quick_replies.findChildren(QPushButton)), 3)
        self.assertTrue(bool(bubble.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
        bubble.quick_replies.findChildren(QPushButton)[0].click()
        self.assertEqual(submitted, ["看到了"])
        self.assertTrue(bool(bubble.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
        bubble.set_waiting(False)
        bubble.show_message("再说一句吧", interactive=True)
        bubble._begin_editing()
        self.assertFalse(bool(bubble.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
        bubble.reply_input.setText("我还在看")
        bubble.reply_input.returnPressed.emit()
        self.assertEqual(submitted[-1], "我还在看")
        bubble.hide()
        self.assertTrue(bool(bubble.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
        bubble.show_message("普通通知", interactive=False)
        self.assertFalse(bubble.quick_replies.isVisible())
        self.assertFalse(bubble.reply_row.isVisible())
        bubble.close()
        owner.close()
        bubble.deleteLater()
        owner.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_bubble_reply_updates_message_mood_echo_and_engagement(self):
        class _Owner(QWidget):
            always_on_top = True
            ready = True

            def __init__(self):
                super().__init__()
                self.moods = []

            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"
            def set_mood(self, mood): self.moods.append(mood)

        owner = _Owner()
        owner.resize(300, 210)
        bubble = FireflySpeechBubble(owner)
        self.addCleanup(bubble.close)
        self.addCleanup(owner.close)

        bubble.show_message("先看到了银发角色", topic="二次元视频",
                            quick_replies=["喜欢这一段", "我刚切过来"], interactive=True)
        old_height = bubble.height()
        bubble._submit_reply("我刚切过来")
        self.assertTrue(bubble._waiting)
        self.assertFalse(bubble.quick_replies.isVisible())
        self.assertTrue(bubble._engaged)
        bubble.update_reply("嗯……你是被这段特写留住了吗？", mood="thinking",
                            quick_replies=["确实被吸引了"], user_echo="我刚切过来")
        self.assertEqual(bubble._message, "嗯……你是被这段特写留住了吗？")
        self.assertIn("你：我刚切过来", bubble.body.text())
        self.assertEqual(owner.moods[-1], "thinking")
        self.assertLessEqual(bubble.card.width(), 292)
        self.assertNotEqual(bubble.height(), old_height)
        self.assertFalse(bubble._waiting)
        bubble.hide()
        self.assertFalse(bubble._engaged)
        self.assertTrue(bool(bubble.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))

    def test_bubble_engaged_blocks_background_tick(self):
        ctrl = ScreenCompanionController(
            foreground_provider=lambda: ForegroundInfo(title="编辑器", process_name="Code.exe"),
        )
        ctrl.configure(enabled=True, mode="interval", interval_seconds=60)
        ctrl.bubble_engaged = True
        with patch.object(ctrl, "_run_check") as run_check:
            ctrl._on_tick()
        run_check.assert_not_called()
        ctrl.bubble_engaged = False
        ctrl.stop()

    def test_desktop_handoff_uses_only_tail_overlap(self):
        owner = QObject()
        bridge = ConversationBridge(owner, root=self.root, model_factory=lambda mode: OfflineModel())
        self.addCleanup(lambda: (bridge.stop_memory(), bridge.store.close(), owner.deleteLater()))

        bridge.continue_from_desktop_companion(
            "好呀", "第一轮",
            turns=[
                {"role": "assistant", "content": "好呀"},
                {"role": "user", "content": "刚才那段"},
            ],
        )
        key = bridge.active["chat"]
        bridge.continue_from_desktop_companion(
            "好呀", "第二轮",
            turns=[
                {"role": "assistant", "content": "好呀"},
                {"role": "user", "content": "新的那段"},
            ],
        )
        messages = bridge.store.messages(key)
        self.assertEqual(
            [(item["role"], item["content"]) for item in messages],
            [
                ("assistant", "好呀"), ("user", "刚才那段"),
                ("assistant", "好呀"), ("user", "新的那段"),
            ],
        )
        bridge.continue_from_desktop_companion(
            "好呀", "第二轮",
            turns=[
                {"role": "assistant", "content": "好呀"},
                {"role": "user", "content": "新的那段"},
            ],
        )
        self.assertEqual(len(bridge.store.messages(key)), 4)

    def test_old_worker_cannot_consume_new_desktop_context(self):
        owner = QObject()
        bridge = ConversationBridge(owner, root=self.root, model_factory=lambda mode: OfflineModel())
        self.addCleanup(lambda: (bridge.stop_memory(), bridge.store.close(), owner.deleteLater()))
        key = bridge.store.get_or_create_desktop_companion()
        message_id = bridge.store.submit(key, "当前问题")
        old_context = {"observation": "旧画面"}
        new_context = {"observation": "新画面"}
        bridge._desktop_contexts[key] = new_context
        bridge.worker = SimpleNamespace(
            desktop_context=old_context,
            desktop_context_consumed=True,
            compose=False,
        )
        bridge.result(key, message_id, "当前答复", "")
        self.assertIs(bridge._desktop_contexts[key], new_context)
        bridge.worker = None

    def test_bubble_reply_worker_carries_session_turns_and_usage(self):
        class _ReplyModel(_StubVisionModel):
            def invoke(self, messages):
                self.calls.append(messages)
                reply = AIMessage(content=json.dumps({
                    "should_speak": True, "message": "嗯……我也想知道，你最喜欢哪一段？",
                    "mood": "thinking", "quick_replies": ["最喜欢开头", "结尾更好"],
                }, ensure_ascii=False))
                reply.usage_metadata = {"input_tokens": 10, "output_tokens": 8, "total_tokens": 18}
                return reply

        model = _ReplyModel("")
        recorded = []
        ctrl = ScreenCompanionController(
            model_factory=lambda: model, data_root=self.root,
            on_usage=lambda **kw: recorded.append(kw),
        )
        ctrl.memory_mode = "off"
        self.addCleanup(ctrl.stop)
        ctrl.session = DesktopInteractionSession(
            topic="二次元视频", observation="画面中央是银发角色，底部有弹幕",
            window_title="抖音", process_name="msedge.exe",
            activity_context="刚从 Code.exe 切过来",
            turns=[{"role": "assistant", "content": "你怎么会刷到这一段？"}],
        )
        results = []
        ctrl.interactionUpdated.connect(results.append)
        self.assertTrue(ctrl.send_bubble_reply("刚好刷到了"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(len(model.calls), 1)
        text = "\n".join(str(m.content) for m in model.calls[0])
        self.assertIn("银发角色", text)
        self.assertIn("刚好刷到了", text)
        self.assertEqual(recorded[0]["source"], "desktop_companion")
        self.assertEqual(results[-1]["quick_replies"], ["最喜欢开头", "结尾更好"])
        ctrl.stop()

    def test_controller_records_companion_reply_memory_and_blocks_sensitive_window(self):
        from fireflyccw.memory.chat_network import ChatMemoryNetwork

        class _ReplyAndExtractModel:
            def __init__(self):
                self.calls = []

            def invoke(self, messages):
                self.calls.append(messages)
                if isinstance(messages, str):
                    return AIMessage(content=json.dumps({
                        "nodes": [{
                            "node_type": "entity",
                            "label": "常看星铁攻略",
                            "summary": "用户在桌面气泡回复中表示经常刷星穹铁道攻略",
                            "epistemic_type": "explicit",
                        }],
                        "edges": [],
                    }, ensure_ascii=False))
                return AIMessage(content=json.dumps({
                    "should_speak": True,
                    "message": "那下次刷到新配队我再叫你一起看。",
                    "mood": "smile",
                    "quick_replies": ["好呀"],
                }, ensure_ascii=False))

        model = _ReplyAndExtractModel()
        updates = []
        ctrl = ScreenCompanionController(
            model_factory=lambda: model,
            foreground_provider=lambda: ForegroundInfo(title="Bilibili", process_name="msedge.exe"),
            data_root=self.root,
        )
        self.addCleanup(ctrl.stop)
        ctrl.memoryUpdated.connect(updates.append)
        ctrl.session = DesktopInteractionSession(
            topic="星铁配队攻略",
            window_title="Bilibili",
            process_name="msedge.exe",
            turns=[{"role": "assistant", "content": "又在看星铁配队呀？"}],
        )
        self.assertTrue(ctrl.send_bubble_reply("我平时经常刷星铁攻略"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        ctrl._memory_queue.join()
        self.app.processEvents()
        self.assertIn("chat", updates)
        with ChatMemoryNetwork(self.root) as network:
            row = network.db.execute(
                "SELECT * FROM memory_nodes WHERE label='常看星铁攻略'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["strength"], 0.42)
            self.assertEqual(row["extraction_source"], "companion_reply")
            self.assertTrue(network.list_sources(row["id"])[0]["message_id"])
            self.assertEqual(load_companion_memory_context(self.root), "")

        before_calls = len(model.calls)
        ctrl.session = DesktopInteractionSession(
            topic="聊天",
            window_title="微信",
            process_name="WeChat.exe",
            turns=[{"role": "assistant", "content": "在忙吗？"}],
        )
        self.assertTrue(ctrl.send_bubble_reply("嗯嗯"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        ctrl._memory_queue.join()
        self.app.processEvents()
        self.assertEqual(len(model.calls), before_calls + 1)
        ctrl.stop()

    def test_bubble_reply_failure_rolls_back_user_turn(self):
        class _FailingModel:
            def invoke(self, _messages):
                raise RuntimeError("temporary failure")

        ctrl = ScreenCompanionController(model_factory=lambda: _FailingModel())
        ctrl.session = DesktopInteractionSession(
            topic="二次元视频",
            turns=[{"role": "assistant", "content": "你喜欢这一段吗？"}],
        )
        ctrl._recent_turns = list(ctrl.session.turns)
        failures = []
        ctrl.bubbleReplyFailed.connect(lambda message, text: failures.append((message, text)))
        self.assertTrue(ctrl.send_bubble_reply("我刚好刷到"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(ctrl.session.turns, [{"role": "assistant", "content": "你喜欢这一段吗？"}])
        self.assertEqual(ctrl._recent_turns, ctrl.session.turns)
        self.assertEqual(failures[0][1], "我刚好刷到")
        ctrl.stop()

    def test_bubble_reply_attaches_live_screen_and_skips_sensitive_window(self):
        class _VisionReplyModel(_StubVisionModel):
            def invoke(self, messages):
                self.calls.append(messages)
                return AIMessage(content='{"message": "看到了，这段 Discord 教程主要在讲怎么配置机器人权限和频道指令。", "mood": "smile", "quick_replies": ["还有吗", "懂了"]}')

        fg_box = [ForegroundInfo(title="Discord - 教程案例", process_name="Discord.exe")]
        model = _VisionReplyModel("{}")
        ctrl = ScreenCompanionController(
            screen_provider=lambda: _FakeScreen(QColor(35, 45, 55), (1280, 720)),
            model_factory=lambda: model,
            foreground_provider=lambda: fg_box[0],
        )
        ctrl.session = DesktopInteractionSession(
            topic="Discord教程案例",
            observation="右侧有头像与截图",
            turns=[{"role": "assistant", "content": "你在看 Discord 的教程吗？"}],
        )
        self.assertTrue(ctrl.send_bubble_reply("能看到里面写了什么吗？"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(len(model.calls), 1)
        bg_content = model.calls[0][1].content
        self.assertIsInstance(bg_content, list)
        self.assertEqual(bg_content[1]["type"], "image_url")
        self.assertTrue(bg_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertTrue(ctrl.session.jpeg_bytes)

        # Switching to a sensitive window must suppress both live capture and cached snapshot.
        fg_box[0] = ForegroundInfo(title="1Password - Vault", process_name="1Password.exe")
        self.assertTrue(ctrl.send_bubble_reply("继续说说"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(len(model.calls), 2)
        self.assertIsInstance(model.calls[1][1].content, str)
        ctrl.stop()

    def test_bubble_reply_supports_web_search_weather_and_live_status(self):
        class _TwoStepSearchModel(_StubVisionModel):
            def __init__(self, first_reply: str, second_reply: str):
                super().__init__(second_reply)
                self._replies = iter((first_reply, second_reply))

            def invoke(self, messages):
                self.calls.append(messages)
                msg = AIMessage(content=next(self._replies))
                msg.usage_metadata = {"input_tokens": 120, "output_tokens": 25, "total_tokens": 145}
                return msg

        model = _TwoStepSearchModel(
            '{"search_query": "崩坏星穹铁道 景元 试用角色 版本公告"}',
            '{"message": "查到了，这期公告说景元试用会在新版本活动里一起开放，你打算先试配队吗？", "mood": "happy", "quick_replies": ["先试配队", "看看光锥"]}',
        )
        queries, statuses, recorded, ready = [], [], [], []
        ctrl = ScreenCompanionController(
            model_factory=lambda: model,
            foreground_provider=lambda: ForegroundInfo(title="崩坏：星穹铁道", process_name="StarRail.exe"),
            data_root=self.root,
            on_usage=lambda **kw: recorded.append(kw),
            search_executor=lambda q: (queries.append(q) or "1. 官方公告\n摘要：景元试用随新版本活动开放。"),
        )
        ctrl.memory_mode = "off"
        self.addCleanup(ctrl.stop)
        ctrl.bubbleReplyStatus.connect(statuses.append)
        ctrl.bubbleReplyReady.connect(ready.append)
        ctrl.session = DesktopInteractionSession(
            topic="景元试用角色详情",
            turns=[{"role": "assistant", "content": "你在看景元的试用详情呀？"}],
        )
        self.assertTrue(ctrl.send_bubble_reply("你搜呗"))
        ctrl._worker.wait(5000)
        self.app.processEvents()
        self.assertEqual(queries, ["崩坏星穹铁道 景元 试用角色 版本公告"])
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(len(recorded), 2)
        self.assertTrue(any("正在联网查" in s for s in statuses))
        self.assertIn("新版本活动", ready[-1]["message"])
        self.assertEqual(ready[-1]["mood"], "happy")
        ctrl.stop()

        # Weather lookup works cleanly too.
        weather_calls = []
        weather_model = _TwoStepSearchModel(
            '{"weather_location": "上海"}',
            '{"message": "上海今天多云 22 度，风不大，出门挺舒服的。", "mood": "smile", "quick_replies": ["那出门走走", "知道了"]}',
        )
        res = reply_in_bubble_with_model(
            DesktopInteractionSession(turns=[{"role": "user", "content": "上海今天天气怎么样"}]),
            model=weather_model,
            data_root=self.root,
            weather_executor=lambda loc: (weather_calls.append(loc) or "上海：多云 22°C"),
        )
        self.assertEqual(weather_calls, ["上海"])
        self.assertIn("22 度", res["message"])

        # Respects search_settings.enabled = False.
        (self.root / "search-settings.json").write_text(
            json.dumps({"version": 1, "enabled": False}), encoding="utf-8",
        )
        disabled_queries = []
        disabled_model = _StubVisionModel('{"message": "联网搜索现在是关着的，你在设置里打开我就能帮你查啦。", "mood": "smile"}')
        res_disabled = reply_in_bubble_with_model(
            DesktopInteractionSession(turns=[{"role": "user", "content": "帮我搜一下"}]),
            model=disabled_model,
            data_root=self.root,
            search_executor=lambda q: (disabled_queries.append(q) or ""),
        )
        self.assertEqual(disabled_queries, [])
        self.assertIn("联网搜索已在设置中关闭", disabled_model.calls[0][0].content)
        self.assertIn("关着的", res_disabled["message"])

        # Bubble live status display keeps user echo.
        class _Owner(QWidget):
            always_on_top = True
            def current_theme(self): return "dark"
            def current_accent(self): return "#5ce5c2"

        owner = _Owner()
        owner.resize(300, 210)
        bubble = FireflySpeechBubble(owner)
        self.addCleanup(bubble.close)
        self.addCleanup(owner.close)
        bubble.show_message("要我帮你查查吗？", interactive=True)
        bubble._submit_reply("你搜呗")
        bubble.set_waiting_status("正在联网查「景元公告」……")
        self.assertIn("你：你搜呗", bubble.body.text())
        self.assertIn("流萤正在联网查「景元公告」……", bubble.body.text())

        # Multi-line reply after shrinking waiting state must never clip body lines.
        owner.move(900, 10)
        bubble._begin_editing()
        self.app.processEvents()
        bubble._submit_reply("那我也不会")
        self.app.processEvents()
        bubble.update_reply(
            "那正好，省下来的四美元干点别的。你平时还经常在X上刷这类优惠帖吗？",
            mood="smile",
            quick_replies=["偶尔看看", "随便刷到的"],
            user_echo="那我也不会",
        )
        self.app.processEvents()
        self.assertGreaterEqual(bubble.body.height(), bubble.body.heightForWidth(bubble.body.width()))
        self.assertGreater(bubble.body.height(), 50)

        # Switching from a long message to a short message must shrink body & bubble height cleanly.
        bubble.show_message(
            "这是一段很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长的消息，用来把气泡撑高。",
            topic="虎牙选手数据页",
            quick_replies=["数据不都摆着", "这也能吵起来", "你看好谁"],
            interactive=True,
        )
        self.app.processEvents()
        tall_body_h = bubble.body.height()
        tall_bubble_h = bubble.height()
        self.assertLessEqual(bubble.quick_replies.sizeHint().width(), bubble.card.width())

        bubble.show_message(
            "弹幕现在开始排座次了，谁道具神谁决斗神，比面板上那串数据还热闹",
            topic="虎牙选手数据页",
            quick_replies=["数据不都摆着", "这也能吵起来", "你看好谁"],
            interactive=True,
        )
        self.app.processEvents()
        self.assertLess(bubble.body.height(), tall_body_h - 40)
        self.assertLess(bubble.height(), tall_bubble_h - 40)
        self.assertLessEqual(bubble.quick_replies.sizeHint().width(), bubble.card.width())

    def test_desktop_menu_theme_toggle_switches_menu_and_persists(self):
        prefs = PreferencesBridge(None, root=self.root)

        class _Owner(QWidget):
            always_on_top = True
            ready = True
            current_mood = "idle"
            data_root = self.root

            def __init__(self):
                super().__init__()
                self.conversation_window = SimpleNamespace(preferences=prefs)
                self.speech_bubble = None

            def current_theme(self):
                return Live2DWindow.current_theme(self)

            def current_accent(self):
                return Live2DWindow.current_accent(self)

            def set_theme(self, theme: str):
                return Live2DWindow.set_theme(self, theme)

        owner = _Owner()
        owner.resize(300, 210)
        menu = FireflyDesktopMenu(owner, theme=owner.current_theme(), accent=owner.current_accent())
        self.addCleanup(menu.close)
        self.addCleanup(owner.close)

        self.assertEqual(menu.theme_name, "dark")
        self.assertTrue(menu.dark_theme_btn.property("active"))
        self.assertFalse(menu.light_theme_btn.property("active"))

        menu.light_theme_btn.click()
        self.assertEqual(menu.theme_name, "light")
        self.assertEqual(menu.card.theme_name, "light")
        self.assertTrue(menu.light_theme_btn.property("active"))
        self.assertFalse(menu.dark_theme_btn.property("active"))
        self.assertEqual(prefs.current()["theme"], "light")

        menu.dark_theme_btn.click()
        self.assertEqual(menu.theme_name, "dark")
        self.assertEqual(menu.card.theme_name, "dark")
        self.assertTrue(menu.dark_theme_btn.property("active"))
        self.assertEqual(prefs.current()["theme"], "dark")


class ScreenCompanionWebEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="firefly-screen-ui-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.window = None

    def tearDown(self):
        if self.window is not None:
            self.window.shutdown()
            self.window.hide()
            self.window.close()
            self.window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()

    def js(self, code: str):
        box = []
        loop = QEventLoop()
        self.window.view.page().runJavaScript(code, lambda v: (box.append(v), loop.quit()))
        loop.exec()
        return box[0] if box else None

    def until(self, pred, seconds: float = 8.0):
        import time
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if pred():
                return
            loop = QEventLoop()
            QTimer.singleShot(25, loop.quit)
            loop.exec()
        self.fail("Timed out waiting for WebEngine state")

    def test_avatar_settings_screen_companion_persistence_and_chat_handoff(self):
        self.window = ConversationWindow(
            root=self.root,
            model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env",
            settings_environ={},
        )
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))

        # Default is opt-in disabled, smart mode, 90s interval
        cur = self.window.preferences.current()
        self.assertFalse(cur["screen_companion_enabled"])
        self.assertEqual(cur["screen_companion_mode"], "smart")
        self.assertEqual(cur["screen_companion_interval"], 90)
        self.assertTrue(cur["screen_companion_skip_fullscreen"])
        if "screen_companion_memory_mode" in cur:
            self.assertEqual(cur["screen_companion_memory_mode"], "replies_and_habits")

        # Open Settings -> Desktop Avatar and update controls via UI
        self.js("openSettings('avatar')")
        self.until(lambda: self.js("document.getElementById('settings-dialog').open && !document.getElementById('avatar-settings').hidden"))
        self.js("""
            document.querySelector('[data-avatar-tab="companion"]').click();
            const enabled = document.getElementById('avatar-screen-enabled');
            enabled.checked = true;
            document.getElementById('avatar-screen-mode').value = 'interval';
            const slider = document.getElementById('avatar-screen-interval');
            slider.value = '120';
            slider.dispatchEvent(new Event('input'));
            const random = document.getElementById('avatar-screen-random-interval');
            random.checked = true;
            random.dispatchEvent(new Event('change'));
            document.getElementById('avatar-screen-interval-min').value = '140';
            document.getElementById('avatar-screen-interval-min').dispatchEvent(new Event('input'));
            document.getElementById('avatar-screen-interval-max').value = '300';
            document.getElementById('avatar-screen-interval-max').dispatchEvent(new Event('change'));
            document.getElementById('avatar-screen-style').value = 'quiet';
            document.getElementById('avatar-screen-style').dispatchEvent(new Event('change'));
            const memoryMode = document.getElementById('avatar-screen-memory-mode');
            memoryMode.value = 'replies_only';
            memoryMode.dispatchEvent(new Event('change'));
            const duration = document.getElementById('avatar-screen-bubble-duration');
            duration.value = '25';
            duration.dispatchEvent(new Event('input'));
            duration.dispatchEvent(new Event('change'));
            document.getElementById('avatar-screen-ignore').value = '微信, 账单';
            enabled.dispatchEvent(new Event('change'));
        """)
        self.until(lambda: self.window.preferences.current()["screen_companion_enabled"] is True)
        updated = self.window.preferences.current()
        self.assertEqual(updated["screen_companion_mode"], "interval")
        self.assertEqual(updated["screen_companion_interval"], 120)
        self.assertTrue(updated["screen_companion_random_interval"])
        self.assertEqual(updated["screen_companion_interval_min"], 140)
        self.assertEqual(updated["screen_companion_interval_max"], 300)
        self.assertEqual(updated["screen_companion_style"], "quiet")
        if "screen_companion_memory_mode" in updated:
            self.assertEqual(updated["screen_companion_memory_mode"], "replies_only")
        self.assertEqual(updated["screen_companion_bubble_duration"], 25)
        self.assertEqual(updated["screen_companion_ignore"], "微信, 账单")
        self.assertEqual(self.js("document.getElementById('avatar-screen-interval-value').textContent"), "120 秒")
        self.assertEqual(self.js("document.getElementById('avatar-screen-bubble-duration-value').textContent"), "25 秒")

        # Persists on fresh PreferencesBridge reload
        reloaded = PreferencesBridge(self.window, root=self.root)
        self.assertTrue(reloaded.current()["screen_companion_enabled"])
        self.assertEqual(reloaded.current()["screen_companion_interval"], 120)

        # Desktop handoff uses a dedicated chat without duplication.
        normal_id = self.window.bridge.store.create("chat", title="普通聊天")
        self.window.bridge.store.submit(normal_id, "普通消息")
        self.window.bridge.selectConversation(normal_id)
        self.until(lambda: self.js("window.fireflyUIState.active") == normal_id)
        self.window.bridge.switchMode("writing")
        self.window.bridge.notice = "旧提示"
        self.window.bridge.publish()
        self.until(lambda: self.js("""
            const notice = document.getElementById('notice');
            notice.textContent === "旧提示" && getComputedStyle(notice).display !== "none"
        """) is True)
        self.window.bridge.continue_from_desktop_companion("夜深了，刚才看你还在调代码，要歇一会儿吗？", "调试代码")
        chat_id = self.window.bridge.active["chat"]
        self.until(lambda: self.js("window.fireflyUIState.active") == chat_id)
        self.until(lambda: self.js("""
            document.getElementById('messages').textContent.includes("调代码")
        """) is True)
        self.assertEqual(self.window.bridge.notice, "")
        self.assertEqual(self.js("document.getElementById('notice').textContent"), "")
        self.assertEqual(self.js("getComputedStyle(document.getElementById('notice')).display"), "none")
        self.window.bridge.continue_from_desktop_companion("夜深了，刚才看你还在调代码，要歇一会儿吗？", "调试代码")
        self.assertEqual(self.window.bridge.mode, "chat")
        item = self.window.bridge.store.get(chat_id)
        self.assertNotEqual(chat_id, normal_id)
        self.assertEqual(item["kind"], DESKTOP_COMPANION_KIND)
        self.assertEqual(item["title"], DESKTOP_COMPANION_TITLE)
        self.assertEqual(len(self.window.bridge.store.messages(normal_id)), 1)
        msgs = self.window.bridge.store.messages(chat_id)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["role"], "assistant")
        self.assertIn("调代码", msgs[0]["content"])

        self.window.bridge.store.submit(chat_id, "用户回复")
        self.assertEqual(self.window.bridge.store.get(chat_id)["title"], DESKTOP_COMPANION_TITLE)
        self.window.bridge.continue_from_desktop_companion("新的桌面消息")
        self.assertEqual(self.window.bridge.active["chat"], chat_id)
        self.assertEqual(len(self.window.bridge.store.messages(chat_id)), 3)

        self.window.bridge.busy_id = normal_id
        self.window.bridge.continue_from_desktop_companion("普通会话忙时也要写入")
        self.assertEqual(self.window.bridge.store.messages(chat_id)[-1]["content"], "普通会话忙时也要写入")
        self.window.bridge.busy_id = chat_id
        count = len(self.window.bridge.store.messages(chat_id))
        self.window.bridge.continue_from_desktop_companion("桌面会话忙时跳过")
        self.assertEqual(len(self.window.bridge.store.messages(chat_id)), count)
        self.window.bridge.busy_id = None

        self.window.bridge.store.archive(chat_id)
        archived_id = chat_id
        self.window.bridge.continue_from_desktop_companion("归档后新建")
        replacement_id = self.window.bridge.active["chat"]
        self.assertNotEqual(replacement_id, archived_id)
        self.assertEqual(self.window.bridge.store.get(replacement_id)["title"], DESKTOP_COMPANION_TITLE)
        self.assertEqual(self.window.bridge.store.get(replacement_id)["kind"], DESKTOP_COMPANION_KIND)
        self.window.bridge.store.delete(replacement_id)
        self.window.bridge.continue_from_desktop_companion("删除后新建")
        self.assertNotEqual(self.window.bridge.active["chat"], replacement_id)

    def test_desktop_handoff_turns_and_observation_are_injected_into_agent_request(self):
        owner = QObject()
        bridge = ConversationBridge(owner, root=self.root, model_factory=lambda mode: OfflineModel())
        self.addCleanup(lambda: (bridge.stop_memory(), bridge.store.close(), owner.deleteLater()))
        bridge.continue_from_desktop_companion(
            "你最喜欢哪一段？", "二次元视频",
            observation="画面中央是银发角色，底部有弹幕",
            window_title="抖音 - 二次元",
            turns=[
                {"role": "assistant", "content": "你怎么会刷到这一段？"},
                {"role": "user", "content": "刚好刷到了"},
                {"role": "assistant", "content": "你最喜欢哪一段？"},
            ],
        )
        key = bridge.active["chat"]
        self.assertEqual(
            [(m["role"], m["content"]) for m in bridge.store.messages(key)],
            [("assistant", "你怎么会刷到这一段？"), ("user", "刚好刷到了"), ("assistant", "你最喜欢哪一段？")],
        )

        captured = []
        class _Agent:
            def stream(self, payload, config, stream_mode):
                captured.append(payload["messages"][0].content)
                return iter(())

        worker = RequestWorker(
            bridge.store.get(key), "那你呢?", OfflineModel(), self.root, self.window,
            message_id=0, attachments=[],
            desktop_context=bridge._desktop_contexts[key],
        )
        with patch("fireflyccw.conversation.window.open_agent", return_value=nullcontext((_Agent(), {}))):
            text, error = worker._request(None)
        self.assertFalse(error)
        self.assertIn("刚在桌面屏幕陪伴中看到并聊过的背景", captured[0])
        self.assertIn("银发角色", captured[0])
        self.assertIn("刚好刷到了", captured[0])

    def test_settings_dialog_custom_select_dropdowns_stay_visible_and_selectable(self):
        self.window = ConversationWindow(
            root=self.root,
            model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env",
            settings_environ={},
        )
        self.window.resize(1200, 820)
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))

        def check_select(
            section: str,
            select_id: str,
            expected_count: int,
            pick_value: str,
            avatar_tab: str | None = None,
        ):
            self.js(f"openSettings('{section}')")
            self.until(lambda: self.js(
                f"document.getElementById('settings-dialog').open && "
                f"!document.getElementById('{section}-settings').hidden"
            ))
            if section == "avatar" and avatar_tab:
                self.js(f"document.querySelector('[data-avatar-tab=\"{avatar_tab}\"]').click()")
            self.js(f"""
                const trigger = document.querySelector('.ff-select[data-select-id="{select_id}"] .ff-select-trigger');
                trigger.scrollIntoView({{block: 'center'}});
            """)
            # Let dialogIn animation and any scroll event settle before opening the dropdown.
            loop = QEventLoop()
            QTimer.singleShot(280, loop.quit)
            loop.exec()
            raw_info = self.js(f"""(() => {{
                const trigger = document.querySelector('.ff-select[data-select-id="{select_id}"] .ff-select-trigger');
                trigger.click();
                const dialog = document.getElementById('settings-dialog');
                const menu = dialog.querySelector('.ff-select-menu[data-for-select="{select_id}"]');
                if (!menu || menu.hidden) return JSON.stringify({{open: false}});
                const d = dialog.getBoundingClientRect();
                const t = trigger.getBoundingClientRect();
                const m = menu.getBoundingClientRect();
                return JSON.stringify({{
                    open: true,
                    count: menu.querySelectorAll('.ff-select-option').length,
                    insideDialog: m.left >= d.left && m.right <= d.right && m.top >= d.top && m.bottom <= d.bottom,
                    alignedX: Math.abs(m.left - t.left) <= 3 || Math.abs(m.right - t.right) <= 3,
                    width: m.width,
                    height: m.height,
                }});
            }})()""")
            info = json.loads(raw_info) if isinstance(raw_info, str) and raw_info else {}
            self.assertTrue(info and info.get("open"), f"{select_id} menu failed to open: {raw_info!r}")
            self.assertEqual(info["count"], expected_count)
            self.assertTrue(info["insideDialog"], f"{select_id} menu clipped outside dialog: {info}")
            self.assertTrue(info["alignedX"], f"{select_id} menu misaligned from trigger: {info}")
            self.assertGreater(info["height"], 40)
            picked = self.js(f"""(() => {{
                const opt = document.querySelector('.ff-select-menu[data-for-select="{select_id}"] .ff-select-option[data-value="{pick_value}"]');
                if (!opt) return 'MISSING';
                opt.click();
                return document.getElementById('{select_id}').value;
            }})()""")
            self.assertEqual(picked, pick_value)

        check_select("general", "theme-select", 2, "light")
        self.until(lambda: self.window.preferences.current()["theme"] == "light")
        check_select("avatar", "avatar-screen-mode", 3, "interval", avatar_tab="companion")
        self.until(lambda: self.window.preferences.current()["screen_companion_mode"] == "interval")
        check_select("avatar", "avatar-screen-style", 4, "lively", avatar_tab="companion")
        self.until(lambda: self.window.preferences.current()["screen_companion_style"] == "lively")
        check_select("avatar", "avatar-live-watch-pace", 3, "lively", avatar_tab="live-watch")
        self.until(lambda: self.window.preferences.current()["live_watch_pace"] == "lively")


if __name__ == "__main__":
    unittest.main()
