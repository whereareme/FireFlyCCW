"""Real Deep Agents + Qt WebChannel checks; all files live in temporary directories."""

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from pydantic import Field
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.store import ConversationStore
from fireflyccw.conversation.window import ConversationBridge, ConversationWindow, RequestWorker
from fireflyccw.smoke import OfflineModel


class StreamingModel(OfflineModel):
    gate: Any = Field(default=None, exclude=True)
    answer_gate: Any = Field(default=None, exclude=True)
    fail: bool = False
    chunk_count: int = 0

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        def emit(content="", **extra):
            self.chunk_count += 1
            time.sleep(0.003)
            return ChatGenerationChunk(message=AIMessageChunk(content=content, **extra))

        last = messages[-1]
        if isinstance(last, ToolMessage) and last.name == "write_file":
            for text in ("<th", "ink>核对结果", "</thi", "nk>"):
                yield emit(text)
            for char in "最终答复":
                yield emit(char)
            if self.answer_gate is not None and not self.answer_gate.wait(15):
                raise TimeoutError("test answer gate")
            for char in "：文件已写入。":
                yield emit(char)
            return
        if isinstance(last, ToolMessage) and last.name == "write_todos":
            yield emit("正在准备文件，这是过渡语句。")
            call = {"name": "write_file", "args": json.dumps({
                "file_path": "/thinking-test.txt", "content": "PRIVATE-FILE-CONTENT",
            }), "id": "write-file", "index": 0}
        else:
            for char in "先核对用户要求，再检查资料。" * 5:
                yield emit(additional_kwargs={"reasoning_content": char})
            if self.gate is not None and not self.gate.wait(15):
                raise TimeoutError("test gate")
            if self.fail:
                raise RuntimeError("PRIVATE-PROVIDER-ERROR sk-never-display")
            for char in "确认后开始处理。" * 5:
                yield emit(additional_kwargs={"reasoning_content": char})
            call = {"name": "write_todos", "args": json.dumps({"todos": [
                {"content": "PRIVATE-PLAN", "status": "in_progress"},
            ]}), "id": "plan", "index": 0}
        yield emit(tool_call_chunks=[call])


class QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="firefly-thinking-test-")
        self.root = Path(self.temporary.name)
        self.gate, self.answer_gate = Event(), Event()
        self.window = None
        self.owner = QObject()
        self.bridge = None

    def until(self, predicate, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        self.fail("Timed out waiting for test state")

    def tearDown(self):
        self.gate.set()
        self.answer_gate.set()
        if self.bridge and self.bridge.worker is not None:
            self.bridge.cancelRequest()
            self.bridge.worker.wait(5000)
        if self.window:
            self.window.shutdown()
            self.window.hide()
            self.window.deleteLater()
        elif self.bridge:
            self.bridge.stop_memory()
            self.bridge.store.close()
        self.owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.temporary.cleanup()

    def make_bridge(self, model):
        self.bridge = ConversationBridge(self.owner, root=self.root, model_factory=lambda mode: model)
        return self.bridge

    def test_start_snapshot_and_mood_precede_worker_start(self):
        model = OfflineModel()
        bridge = self.make_bridge(model)
        events = []
        bridge.changed.connect(lambda raw: events.append("changed"))
        bridge.mood.connect(lambda value: events.append(f"mood:{value}"))
        real_start = RequestWorker.start

        def start(worker):
            events.append("start")
            self.assertLess(events.index("mood:thinking"), events.index("start"))
            self.assertLess(events.index("changed"), events.index("start"))
            return real_start(worker)

        with patch.object(RequestWorker, "start", new=start):
            bridge.send("启动顺序")
        self.until(lambda: bridge.worker is None)

    def js(self, code):
        loop, results = QEventLoop(), []
        self.window.view.page().runJavaScript(code, lambda value: (results.append(value), loop.quit()))
        QTimer.singleShot(3000, loop.quit)
        loop.exec()
        self.assertTrue(results, "WebEngine JavaScript callback timed out")
        return results[0]

    def test_stream_throttling_isolation_persistence_and_offline_fallback(self):
        model = StreamingModel(gate=self.gate)
        bridge = self.make_bridge(model)
        pushes, changes, moods = [], [], []
        bridge.streamUpdated.connect(lambda raw: pushes.append((time.monotonic(), json.loads(raw))))
        bridge.changed.connect(lambda raw: changes.append(json.loads(raw)))
        bridge.mood.connect(moods.append)
        with patch.object(bridge, "payload", wraps=bridge.payload) as payload:
            bridge.send("开始")
            key, message_id = bridge.busy_id, bridge.busy_message_id
            self.until(lambda: bridge.live and len(bridge.live["reasoning"]) > 20)
            before = payload.call_count
            self.until(lambda: len(bridge.live["reasoning"]) > 50)
            self.assertEqual(payload.call_count, before, "Token pushes must not rebuild snapshots")
            bridge.newConversation()
            other_chat = bridge.active["chat"]
            self.assertIsNone(bridge.payload()["live"])
            bridge.switchMode("writing")
            bridge.newConversation()
            self.assertIsNone(bridge.payload()["live"])
            bridge.selectConversation(key)
            self.assertEqual(bridge.payload()["live"]["message_id"], message_id)
            self.gate.set()
            self.until(lambda: bridge.worker is None)
        self.assertGreater(len(pushes), 5)
        self.assertLess(len(pushes), model.chunk_count // 2)
        self.assertLess(len(changes), 12)
        self.assertTrue(all(p["conversation_id"] == key and p["message_id"] == message_id for _, p in pushes))
        self.assertTrue(any(any(s["status"] == "running" for s in p["steps"]) for _, p in pushes))
        # Apart from tool-boundary/final pushes, token updates respect the 70ms interval.
        for index in range(1, len(pushes) - 1):
            previous, current = pushes[index - 1], pushes[index]
            if previous[1]["steps"] == current[1]["steps"]:
                self.assertGreaterEqual(current[0] - previous[0], 0.045)
        self.assertIsNone(bridge.live)
        self.assertEqual(moods, ["thinking", "happy"])
        value = bridge.store.messages(key)[-1]
        self.assertEqual(value["content"], "最终答复：文件已写入。")
        self.assertEqual([s["status"] for s in value["thinking"]["steps"]], ["done", "done"])
        self.assertEqual(value["thinking"]["reasoning"].count("先核对用户要求"), 5)
        self.assertIn("核对结果", value["thinking"]["reasoning"])
        self.assertGreater(value["thinking"]["duration_ms"], 0)
        self.assertNotIn("PRIVATE-", json.dumps(value))
        self.assertEqual(bridge.store.messages(other_chat), [])
        restored = ConversationStore(self.root)
        try:
            self.assertEqual(restored.messages(key)[-1], value)
        finally:
            restored.close()
        bridge.model_factory = lambda mode: OfflineModel()
        bridge.selectConversation(other_chat)
        bridge.send("非流式模型")
        self.until(lambda: bridge.worker is None)
        fallback = bridge.store.messages(other_chat)[-1]
        self.assertEqual(fallback["content"], "offline-ok")
        self.assertEqual(fallback["thinking"]["steps"][0]["tool"], "write_file")

    def test_failure_trace_and_retry(self):
        bridge = self.make_bridge(StreamingModel(fail=True))
        bridge.send("失败后重试")
        key, message_id = bridge.busy_id, bridge.busy_message_id
        self.until(lambda: bridge.worker is None)
        messages = bridge.store.messages(key)
        self.assertEqual(messages[0]["status"], "failed")
        self.assertEqual(messages[-1]["role"], "error")
        self.assertIn("先核对", messages[-1]["thinking"]["reasoning"])
        self.assertNotIn("PRIVATE", messages[-1]["content"])
        self.assertIsNone(bridge.live)
        bridge.model_factory = lambda mode: StreamingModel()
        bridge.retry(message_id)
        self.until(lambda: bridge.worker is None)
        messages = bridge.store.messages(key)
        self.assertEqual(len([m for m in messages if m["role"] == "user"]), 1)
        self.assertEqual(messages[0]["status"], "sent")
        self.assertEqual(messages[-1]["content"], "最终答复：文件已写入。")
        self.assertEqual(messages[-1]["thinking"]["reasoning"].count("先核对用户要求"), 5)
        self.assertIsNone(bridge.live)

    def test_writing_review_finishes_after_switch_and_compose_stays_separate(self):
        model = StreamingModel(gate=self.gate)
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: model,
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = bridge = self.window.bridge
        bridge.switchMode("writing")
        bridge.send("写作")
        key = bridge.busy_id
        project = bridge.active_project
        self.until(lambda: bridge.live and len(bridge.live["reasoning"]) > 20)
        bridge.switchMode("chat")
        self.gate.set()
        self.until(lambda: bridge.worker is None)
        self.assertNotIn(project, self.window.review.active_runs)
        value = self.window.review.store(project).payload()
        self.assertEqual(value["run"]["change_count"], 1)
        bridge.selectConversation(key)
        count = len(bridge.store.messages(key))
        with patch("fireflyccw.conversation.window.compact_context", return_value=None):
            bridge.send("/compose")
            self.assertIsNone(bridge.live)
            self.until(lambda: bridge.worker is None)
        self.assertEqual(len(bridge.store.messages(key)), count)
        self.assertIn("没有足够", bridge.notice)

    def test_real_webengine_live_and_history_cards(self):
        model = StreamingModel(gate=self.gate, answer_gate=self.answer_gate)
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: model,
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = bridge = self.window.bridge
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))
        self.js("document.getElementById('input').value='真实页面验证';"
                "document.getElementById('composer').requestSubmit()")
        self.until(lambda: self.js("document.querySelector('.thinking-live .thinking-reasoning')?.textContent.length > 20"))
        self.assertFalse(self.js("document.querySelector('.thinking-live').open"))
        self.assertFalse(self.window.view.grab().isNull())
        self.js("document.querySelector('.thinking-live summary').click();"
                "window.retainedUserMessage=document.querySelector('.message.user')")
        self.until(lambda: self.js("document.querySelector('.thinking-live').open"))
        self.assertGreater(self.js("document.querySelector('.thinking-live .thinking-body').offsetHeight"), 0)
        self.gate.set()
        self.until(lambda: self.js("document.querySelector('.live-message .message-text')?.textContent.includes('最终答复')"))
        self.assertTrue(self.js("document.querySelector('.thinking-live').open"))
        self.assertTrue(self.js("window.retainedUserMessage === document.querySelector('.message.user')"))
        self.assertEqual(self.js("document.querySelectorAll('.thinking-live .thinking-step.done').length"), 2)
        bridge.publish()
        self.until(lambda: self.js("document.querySelector('.thinking-live').open"))
        self.js("document.querySelector('.thinking-live summary').click()")
        self.until(lambda: self.js("!document.querySelector('.thinking-live').open"))
        self.answer_gate.set()
        self.until(lambda: bridge.worker is None)
        self.until(lambda: self.js("document.querySelectorAll('.thinking-live').length === 0"
                                  " && document.querySelectorAll('.message.assistant .thinking-card').length === 1"))
        self.assertFalse(self.js("document.querySelector('.message.assistant .thinking-card').open"))
        self.assertIn("2 步", self.js("document.querySelector('.thinking-card summary').textContent"))
        self.js("document.querySelector('.thinking-card summary').click()")
        self.until(lambda: self.js("document.querySelector('.thinking-card').open"))
        self.assertIn("先核对", self.js("document.querySelector('.thinking-reasoning').textContent"))
        self.assertIn("核对结果", self.js("document.querySelector('.thinking-reasoning').textContent"))
        self.assertGreater(self.js("document.querySelector('.thinking-reasoning').offsetHeight"), 0)
        self.assertIn("写入文件", self.js("document.querySelector('.thinking-steps').textContent"))
        bridge.publish()
        self.until(lambda: self.js("document.querySelector('.thinking-card').open"))
        self.assertEqual(self.js("document.querySelector('.message.assistant .message-text').textContent"),
                         "最终答复：文件已写入。")
        key = bridge.active["chat"]
        bridge.store.append(key, "assistant", "<b>旧消息仍按文本显示</b>")
        bridge.publish()
        self.until(lambda: self.js("document.querySelectorAll('.message.assistant').length === 2"))
        self.assertEqual(self.js("document.querySelectorAll('.thinking-card').length"), 1)
        self.assertEqual(self.js("document.querySelectorAll('.message-text b').length"), 0)

    def test_webengine_hides_empty_body_and_stops_live_timer(self):
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = bridge = self.window.bridge
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))
        key = bridge.store.create("chat")
        bridge.active["chat"] = key
        bridge.busy_id, bridge.busy_message_id = key, 7
        bridge.live = {
            "conversation_id": key, "message_id": 7, "mode": "chat",
            "reasoning": "", "steps": [], "content": "", "duration_ms": 0,
        }
        bridge.publish()
        self.until(lambda: self.js("document.querySelector('.thinking-live') !== null"))
        self.assertTrue(self.js("document.querySelector('.thinking-live .thinking-body').hidden"))
        self.assertIsNotNone(self.js("liveTimer"))

        value = {**bridge.live, "content": "正文"}
        bridge.live = value
        bridge.publish()
        self.until(lambda: self.js("document.querySelector('.live-message .message-text').textContent === '正文'"))
        self.assertTrue(self.js("document.querySelector('.thinking-live .thinking-body').hidden"))

        value = {**value, "reasoning": "正在核对"}
        bridge.live = value
        bridge.publish()
        self.until(lambda: self.js("document.querySelector('.thinking-live .thinking-reasoning').textContent === '正在核对'"))
        self.assertFalse(self.js("document.querySelector('.thinking-live .thinking-body').hidden"))

        bridge.live = None
        bridge.publish()
        self.until(lambda: self.js("document.querySelector('.thinking-live') === null"))
        self.assertFalse(self.js("liveTimer !== null"))

    def test_webengine_defers_hidden_stream_render_until_visible(self):
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = bridge = self.window.bridge
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))
        key = bridge.store.create("chat")
        bridge.active["chat"] = key
        bridge.busy_id, bridge.busy_message_id = key, 7
        bridge.live = {
            "conversation_id": key, "message_id": 7, "mode": "chat",
            "reasoning": "", "steps": [], "content": "", "duration_ms": 0,
        }
        bridge.publish()
        self.until(lambda: self.js("document.querySelector('.thinking-live') !== null"))
        self.window.hide()
        self.until(lambda: self.js("document.hidden"))

        value = {**bridge.live, "content": "隐藏期间的最新正文"}
        bridge.live = value
        bridge.streamUpdated.emit(json.dumps(value, ensure_ascii=False))
        self.until(lambda: self.js("window.fireflyUIState.live.content === '隐藏期间的最新正文'"))
        self.assertEqual(self.js("document.querySelector('.live-message .message-text').textContent"), "")

        latest = {**value, "content": "恢复后只显示最后一条"}
        bridge.live = latest
        bridge.streamUpdated.emit(json.dumps(latest, ensure_ascii=False))
        self.window.show()
        self.until(lambda: self.js("document.querySelector('.live-message .message-text').textContent === '恢复后只显示最后一条'"))

    def test_keyed_history_skips_markdown_and_preserves_nodes_and_controls(self):
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = self.window.bridge
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))
        result = json.loads(self.js("""JSON.stringify((() => { try { return (() => {
          const s = {...window.fireflyUIState, active: "keyed-test", mode: "chat",
            busy: null, live: null, messages: [
              {id: 1, role: "user", status: "sending", content: "question", attachments: []},
              {id: 2, role: "assistant", status: "sent", content: "**answer**", attachments: [],
               thinking: {reasoning: "reason", steps: [], duration_ms: 10}},
            ]};
          const publish = () => render(JSON.stringify(s));
          publish();
          const list = document.getElementById("messages");
          const user = list.children[0], answer = list.children[1];
          const observer = new MutationObserver(() => {});
          observer.observe(list, {childList: true});
          const original = window.fireflyMarkdown.render;
          let calls = 0;
          window.fireflyMarkdown.render = (...args) => {calls++; return original(...args);};
          const checks = {};
          try {
            answer.querySelector("details").open = true;
            expandedThinking.add("keyed-test:2");
            publish(); publish();
            checks.unchanged = calls === 0 && list.children[0] === user && list.children[1] === answer;
            checks.noDetach = observer.takeRecords().length === 0;
            checks.thinking = answer.querySelector("details").open;
            s.messages.push({id: 3, role: "assistant", status: "sent", content: "new"});
            publish();
            checks.append = calls === 1 && list.children[1] === answer && list.children.length === 3;
            s.messages[0].status = "failed";
            publish();
            const failed = list.children[0];
            checks.status = failed !== user && !!failed.querySelector(".message-retry")
              && list.children[1] === answer;
            s.busy = s.active;
            s.live = {conversation_id: s.active, message_id: 1, mode: "chat",
              content: "", reasoning: "live", steps: [], duration_ms: 1};
            publish();
            const live = list.lastChild;
            checks.retryBusy = failed.querySelector("button").disabled && list.children[0] === failed;
            s.messages.push({id: 4, role: "user", status: "sent", content: "another"});
            publish();
            checks.liveLast = list.lastChild === live && live.classList.contains("live-message")
              && list.children[1] === answer;
            s.live = null; s.busy = null; publish();
            checks.retryIdle = !failed.querySelector("button").disabled && !live.isConnected;
            const beforeChange = calls;
            s.messages[1].content = "changed"; publish();
            checks.content = list.children[1] !== answer && calls === beforeChange + 1
              && list.children[1].querySelector("details").open;
            let changed = list.children[1];
            s.messages[1].thinking = {...s.messages[1].thinking, reasoning: "updated"}; publish();
            checks.thinkingSignature = list.children[1].querySelector(".thinking-reasoning").textContent === "updated";
            changed = list.children[1];
            s.messages[1].review = {run_id: "r", files: [{path: "draft.md"}]}; publish();
            checks.reviewSignature = list.children[1] !== changed
              && !!list.children[1].querySelector(".inline-review-card");
            changed = list.children[1];
            s.messages[1].attachments = [{id: "a", name: "a.txt", mime: "text/plain", size: 2}];
            publish();
            checks.attachmentSignature = list.children[1] !== changed
              && !!list.children[1].querySelector(".message-attachments");
            changed = list.children[1];
            s.messages[1].role = "error"; publish();
            checks.roleSignature = list.children[1] !== changed && list.children[1].classList.contains("error");
            s.messages.reverse(); publish();
            checks.order = list.firstChild.textContent.includes("another") && list.lastChild === failed;
            s.messages = s.messages.filter(m => m.id !== 1); publish();
            checks.remove = !failed.isConnected && renderedMessages.size === 3;
            changed = list.firstChild; s.active = "other"; publish();
            checks.switch = list.firstChild !== changed && !changed.isConnected;
            changed = list.firstChild; s.mode = "writing"; publish();
            checks.mode = list.firstChild !== changed;
            s.messages = []; publish();
            checks.clear = list.children.length === 0 && renderedMessages.size === 0;
          } finally {
            observer.disconnect();
            window.fireflyMarkdown.render = original;
          }
          return checks;
        })(); } catch (error) { return {error: String(error)}; } })())"""))
        self.assertIsInstance(result, dict)
        self.assertNotIn("error", result, result)
        self.assertEqual(len(result), 18, result)
        self.assertTrue(all(result.values()), result)

    def test_theme_toggle_and_persistence(self):
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = self.window.bridge
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))
        self.assertEqual(self.js("document.documentElement.dataset.theme"), "dark")
        self.js("document.getElementById('theme-toggle').click()")
        self.until(lambda: self.js("document.documentElement.dataset.theme === 'light'"))
        self.assertEqual(self.window.preferences.current()["theme"], "light")
        self.js("document.getElementById('theme-toggle').click()")
        self.until(lambda: self.js("document.documentElement.dataset.theme === 'dark'"))
        self.assertEqual(self.window.preferences.current()["theme"], "dark")

    def test_font_size_preference_and_live_scaling(self):
        from fireflyccw.preferences import PreferencesBridge

        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = self.window.bridge
        key = self.bridge.store.create("chat")
        self.bridge.active["chat"] = key
        self.bridge.store.append(key, "assistant", "测试字体缩放的正文内容。")
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState) && Boolean(document.querySelector('.message.assistant .message-text'))"))

        self.assertEqual(self.window.preferences.current()["font_size"], 15)
        self.assertEqual(self.js("document.getElementById('font-size').value"), "15")
        self.assertEqual(self.js("document.getElementById('font-size-value').textContent"), "15 px")
        self.assertTrue(self.js("document.getElementById('font-size-reset').hidden"))
        self.assertEqual(self.js("getComputedStyle(document.querySelector('.message.assistant .message-text')).fontSize"), "15.5px")

        # Adjust font size to 19 px via UI slider
        self.js("""
            const slider = document.getElementById('font-size');
            slider.value = '19';
            slider.dispatchEvent(new Event('input'));
            slider.dispatchEvent(new Event('change'));
        """)
        self.until(lambda: self.window.preferences.current()["font_size"] == 19)
        self.assertEqual(self.js("document.getElementById('font-size-value').textContent"), "19 px")
        self.assertFalse(self.js("document.getElementById('font-size-reset').hidden"))
        self.assertEqual(self.js("getComputedStyle(document.querySelector('.message.assistant .message-text')).fontSize"), "19.5px")

        # Reject invalid values without altering saved preference
        for bad in ("8", "40", "abc", "15.5"):
            res = json.loads(self.window.preferences.setValue("font_size", bad))
            self.assertFalse(res["ok"])
            self.assertEqual(res["preferences"]["font_size"], 19)

        # Persists across a fresh PreferencesBridge instance
        reloaded = PreferencesBridge(self.window, root=self.root)
        self.assertEqual(reloaded.current()["font_size"], 19)

        # Reset button restores default 15 px
        self.js("document.getElementById('font-size-reset').click()")
        self.until(lambda: self.window.preferences.current()["font_size"] == 15)
        self.assertTrue(self.js("document.getElementById('font-size-reset').hidden"))
        self.assertEqual(self.js("getComputedStyle(document.querySelector('.message.assistant .message-text')).fontSize"), "15.5px")

    def test_firefly_surfaces_presence_and_writing_emblems(self):
        web = Path(__file__).parents[1] / "src/fireflyccw/conversation/web"
        self.assertEqual(sum((web / name).read_text(encoding="utf-8").count("assets/firefly_avatar.png")
                             for name in ("index.html", "app.js", "style.css")), 2)
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: StreamingModel(gate=self.gate),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = bridge = self.window.bridge
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState && window.fireflyAvatarParticles)"))
        self.assertEqual(self.js("document.querySelectorAll('#companion-card img, .settings-brand img').length"), 0)
        self.assertEqual(self.js("document.querySelectorAll('.settings-brand svg').length"), 1)
        self.assertEqual(self.js("document.getElementById('companion-card').dataset.state"), "idle")
        self.assertEqual(self.js("document.getElementById('companion-badge').textContent"), "陪伴中")
        self.assertEqual(self.js("document.getElementById('companion-message').textContent"), "微光常在")
        self.assertLessEqual(self.js("document.getElementById('companion-card').offsetHeight"), 42)
        self.assertEqual(self.js("getComputedStyle(document.querySelector('.welcome-avatar')).display"), "block")

        self.js("document.getElementById('companion-card').click()")
        self.until(lambda: self.js("document.getElementById('settings-dialog').open"))
        self.assertFalse(self.js("document.getElementById('avatar-settings').hidden"))
        self.assertEqual(self.js("document.getElementById('settings-title').textContent"), "桌面角色")
        self.assertEqual(self.js("document.querySelector('[data-settings-section=\"avatar\"]').getAttribute('aria-current')"), "page")
        self.js("document.getElementById('settings-dialog').close()")

        for mode in ("chat", "writing"):
            self.js(f"document.getElementById('{mode}-tab').click()")
            self.until(lambda: self.js(f"document.body.dataset.appMode === '{mode}'"))
            self.assertEqual(self.js("document.getElementById('companion-card').dataset.state"),
                             "writing" if mode == "writing" else "idle")
            if mode == "writing":
                self.assertEqual(self.js("document.getElementById('companion-badge').textContent"), "伴写中")
                self.assertEqual(self.js("document.getElementById('companion-message').textContent"), "暖灯候你")
                self.assertEqual(self.js("getComputedStyle(document.querySelector('.welcome-avatar')).display"), "none")
                self.assertEqual(self.js("getComputedStyle(document.querySelector('.welcome-emblem')).display"), "flex")
                self.assertGreater(self.js("document.getElementById('welcome-particles').getBoundingClientRect().width"), 0)
            bridge.newConversation()
            bridge.store.append(bridge.active[mode], "assistant", "配色与字体检查。")
            bridge.publish()
            self.until(lambda: self.js("Boolean(document.querySelector('.message.assistant .message-text'))"))
            self.assertEqual(self.js("document.querySelectorAll('.message-label img').length"), int(mode == "chat"))
            self.assertEqual(self.js("document.querySelectorAll('.message-avatar-emblem svg').length"), int(mode == "writing"))
            for theme, bg, accent, gold, surface in (
                ("dark", "#0b0f17", "#5ce5c2", "#f0c474", "#161f2e"),
                ("light", "#f9f7f2", "#148468", "#b57922", "#ffffff"),
            ):
                if self.js("document.documentElement.dataset.theme") != theme:
                    self.js("document.getElementById('theme-toggle').click()")
                self.until(lambda: self.js(f"document.documentElement.dataset.theme === '{theme}'"))
                self.assertEqual(self.js("getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()"), bg)
                self.assertEqual(self.window.view.page().backgroundColor().name(), bg)
                self.assertEqual(self.js("getComputedStyle(document.body).getPropertyValue('--accent').trim()"),
                                 gold if mode == "writing" else accent)
                self.assertEqual(self.js("getComputedStyle(document.body).getPropertyValue('--surface').trim()"), surface)
                self.assertIn("linear-gradient", self.js("getComputedStyle(document.querySelector('.sidebar')).backgroundImage"))
                self.assertIn("radial-gradient", self.js("getComputedStyle(document.querySelector('main'), '::after').backgroundImage"))
                self.assertNotEqual(self.js("getComputedStyle(document.querySelector('.mode-switch'), '::before').boxShadow"), "none")
                for size in (19, 15):
                    self.window.preferences.setValue("font_size", str(size))
                    self.until(lambda: self.js(f"document.documentElement.dataset.fontSize === '{size}'"))
                    self.assertEqual(self.js("getComputedStyle(document.querySelector('.message.assistant .message-text')).fontSize"),
                                     f"{size}.5px")

        bridge.send("检查伴写忙碌状态")
        self.until(lambda: self.js("document.getElementById('companion-card').dataset.state === 'busy'"))
        self.assertEqual(self.js("document.getElementById('companion-message').textContent"), "梳理文稿…")
        self.until(lambda: self.js("Boolean(document.querySelector('.live-message .message-avatar-emblem'))"))
        self.assertEqual(self.js("document.querySelectorAll('.live-message img.message-avatar').length"), 0)
        bridge.switchMode("chat")
        self.until(lambda: self.js("document.getElementById('companion-message').textContent === '认真思索…'"))
        self.assertEqual(self.js("document.getElementById('companion-badge').textContent"), "陪伴中")
        self.js("updateCompanionPresence({...state, compacting: true})")
        self.assertEqual(self.js("document.getElementById('companion-card').dataset.state"), "compacting")
        self.assertEqual(self.js("document.getElementById('companion-message').textContent"), "整理记忆…")
        self.gate.set()
        self.until(lambda: bridge.worker is None)
        self.until(lambda: self.js("document.getElementById('companion-card').dataset.state === 'idle'"))
        bridge.switchMode("writing")
        self.until(lambda: self.js("document.getElementById('companion-card').dataset.state === 'writing'"))
        self.assertEqual(self.js("document.querySelectorAll('.message.assistant img').length"), 0)

    def test_welcome_particles_pause_resume_and_reduced_motion(self):
        from PySide6.QtWebEngineCore import QWebEngineScript

        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = self.window.bridge
        script = QWebEngineScript()
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        # Control the OS motion preference without changing production hooks.
        script.setSourceCode("""
            const nativeMatchMedia = window.matchMedia.bind(window);
            window.testMotion = new EventTarget();
            testMotion.matches = false;
            window.matchMedia = query => query === '(prefers-reduced-motion: reduce)'
                ? testMotion : nativeMatchMedia(query);
        """)
        self.window.view.page().scripts().insert(script)
        self.window.view.reload()
        self.window.show()
        self.until(lambda: self.js("Boolean(window.testMotion && window.fireflyAvatarParticles?.isRunning())"))
        for mode in ("chat", "writing"):
            self.bridge.switchMode(mode)
            self.until(lambda: self.js(f"window.fireflyAvatarParticles.stats().mode === '{mode}'"))
            for theme in ("dark", "light"):
                self.window.preferences.setValue("theme", theme)
                self.until(lambda: self.js(f"window.fireflyAvatarParticles.stats().theme === '{theme}'"))
                self.assertTrue(self.js("window.fireflyAvatarParticles.isRunning()"))
                self.js("for (let i=0; i<30; i++) window.fireflyAvatarParticles.burst()")
                self.assertLessEqual(self.js("window.fireflyAvatarParticles.stats().bursts"), 90)
                self.assertLessEqual(self.js("window.fireflyAvatarParticles.stats().ripples"), 5)
                self.js("testMotion.matches=true; testMotion.dispatchEvent(Object.assign(new Event('change'), {matches:true}))")
                self.assertFalse(self.js("window.fireflyAvatarParticles.isRunning()"))
                self.js("window.fireflyAvatarParticles.burst(); document.querySelector('.welcome-mark').click()")
                self.assertEqual(self.js("window.fireflyAvatarParticles.stats().bursts"), 0)
                self.assertEqual(self.js("window.fireflyAvatarParticles.stats().ripples"), 0)
                self.assertFalse(self.js("document.querySelector('.welcome-mark').classList.contains('bursting')"))
                self.js("testMotion.matches=false; testMotion.dispatchEvent(Object.assign(new Event('change'), {matches:false}))")
                self.until(lambda: self.js("window.fireflyAvatarParticles.isRunning()"))

        for hide, show in (
            ("document.querySelector('main').classList.remove('empty')", "document.querySelector('main').classList.add('empty')"),
            ("document.getElementById('review-workspace').hidden=false", "document.getElementById('review-workspace').hidden=true"),
            ("document.body.classList.add('reviewing')", "document.body.classList.remove('reviewing')"),
            ("window.dispatchEvent(new Event('pagehide'))", "window.dispatchEvent(new Event('pageshow'))"),
        ):
            self.js("window.fireflyAvatarParticles.burst();" + hide)
            self.until(lambda: self.js("!window.fireflyAvatarParticles.isRunning()"))
            self.assertEqual(self.js("window.fireflyAvatarParticles.stats().bursts"), 0)
            self.js(show)
            self.until(lambda: self.js("window.fireflyAvatarParticles.isRunning()"))
        self.window.hide()
        self.until(lambda: self.js("document.hidden && !window.fireflyAvatarParticles.isRunning()"))
        self.window.show()
        self.until(lambda: self.js("window.fireflyAvatarParticles.isRunning()"))
        self.assertFalse(self.window.view.grab().isNull())

    def test_ambient_butterflies_and_particles_lifecycle(self):
        from PySide6.QtWebEngineCore import QWebEngineScript

        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: StreamingModel(gate=self.gate),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = self.window.bridge
        script = QWebEngineScript()
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setSourceCode("""
            const originalMatchMedia = window.matchMedia.bind(window);
            window.testMotion = new EventTarget();
            testMotion.matches = false;
            window.matchMedia = query => query === '(prefers-reduced-motion: reduce)'
                ? testMotion : originalMatchMedia(query);
            window.cspViolations = [];
            document.addEventListener('securitypolicyviolation', event =>
                cspViolations.push(event.violatedDirective));
        """)
        self.window.view.page().scripts().insert(script)
        self.window.view.reload()
        self.window.show()
        self.until(lambda: self.js("Boolean(window.testMotion && window.fireflyUIState && window.fireflyAmbientEffects?.isRunning())"))
        stats = lambda: json.loads(self.js("JSON.stringify(window.fireflyAmbientEffects.stats())"))
        self.assertEqual(self.js("document.querySelectorAll('#ambient-stage-canvas').length"), 1)
        self.assertEqual(self.js("document.querySelector('main').firstElementChild.id"), "ambient-stage-canvas")
        self.assertEqual(self.js("getComputedStyle(document.getElementById('ambient-stage-canvas')).pointerEvents"), "none")
        self.assertTrue(self.js("""(() => {
            const send = document.getElementById('send'), r = send.getBoundingClientRect();
            return document.elementFromPoint(r.left + r.width/2, r.top + r.height/2)?.closest('#send') === send;
        })()"""))

        for mode, butterflies, fireflies in (("chat", 3, 22), ("writing", 2, 12)):
            self.bridge.switchMode(mode)
            for theme in ("dark", "light"):
                self.window.preferences.setValue("theme", theme)
                self.until(lambda: stats()["mode"] == mode and stats()["theme"] == theme
                           and stats()["butterflies"] == butterflies)
                value = stats()
                self.assertTrue(value["running"])
                self.assertEqual(value["fireflies"], fireflies)
                self.assertLessEqual(value["dpr"], 1.75)
                self.assertLessEqual(value["pixels"], 3_000_000)
                self.assertGreater(value["width"], 0)
                self.assertGreater(value["height"], 0)
                self.assertTrue(self.js("window.fireflyAvatarParticles.isRunning()"))
                self.assertEqual(self.js("window.fireflyAvatarParticles.stats().butterflies"),
                                 1 if mode == "writing" else 2)
                self.js("window.fireflyAvatarParticles.burst()")
                self.assertGreater(self.js("window.fireflyAvatarParticles.stats().butterflyBoost"), 0)
                self.js("for (let i=0; i<40; i++) window.fireflyAmbientEffects.burstFrom(document.getElementById('send'))")
                value = stats()
                self.assertGreater(value["sparks"], 0)
                self.assertLessEqual(value["sparks"], 48)
                self.assertEqual(value["transientButterflies"], 3)

        before = stats()["bursts"]
        self.js("""window.fireflyAmbientEffects.burstFrom(null);
            window.fireflyAmbientEffects.burstFrom({x:NaN,y:0});
            window.fireflyAmbientEffects.burstFrom({x:-100,y:-100});""")
        self.assertEqual(stats()["bursts"], before)
        self.js("""(() => {
            const r = document.getElementById('send').getBoundingClientRect();
            window.fireflyAmbientEffects.burstFrom({x:r.left+r.width/2,y:r.top+r.height/2});
        })()""")
        self.assertEqual(stats()["bursts"], before + 1)
        self.window.resize(980, 700)
        self.until(lambda: stats()["width"] == self.js("document.querySelector('main').clientWidth"))
        self.assertEqual(self.js("document.getElementById('ambient-stage-canvas').width"),
                         round(stats()["width"] * stats()["dpr"]))

        for pause, resume in (
            ("testMotion.matches=true; testMotion.dispatchEvent(Object.assign(new Event('change'), {matches:true}))",
             "testMotion.matches=false; testMotion.dispatchEvent(Object.assign(new Event('change'), {matches:false}))"),
            ("document.body.classList.add('reviewing')", "document.body.classList.remove('reviewing')"),
            ("document.getElementById('review-workspace').hidden=false", "document.getElementById('review-workspace').hidden=true"),
            ("document.getElementById('settings-dialog').showModal()", "document.getElementById('settings-dialog').close()"),
            ("window.dispatchEvent(new Event('pagehide'))", "window.dispatchEvent(new Event('pageshow'))"),
        ):
            self.js("window.fireflyAmbientEffects.burstFrom(document.getElementById('send'));" + pause)
            self.until(lambda: not stats()["running"])
            self.assertFalse(self.js("window.fireflyAvatarParticles.isRunning()"))
            self.js("window.fireflyAmbientEffects.burstFrom(document.getElementById('send'))")
            self.assertEqual(stats()["sparks"], 0)
            self.assertEqual(stats()["transientButterflies"], 0)
            frames = stats()["frames"]
            self.js("window.pausedAt=performance.now()")
            self.until(lambda: self.js("performance.now()-window.pausedAt > 80"))
            self.assertEqual(stats()["frames"], frames)
            self.js(resume)
            self.until(lambda: stats()["running"] and stats()["frames"] > frames)
            self.assertTrue(self.js("window.fireflyAvatarParticles.isRunning()"))

        self.js("window.fireflyAmbientEffects.burstFrom(document.getElementById('send'))")
        self.window.hide()
        self.until(lambda: self.js("document.hidden") and not stats()["running"])
        self.assertEqual(stats()["sparks"], 0)
        self.assertEqual(stats()["transientButterflies"], 0)
        self.window.show()
        self.until(lambda: stats()["running"])

        # Start in an idle populated chat so the send burst must restart the ambient loop.
        self.bridge.switchMode("chat")
        self.until(lambda: stats()["mode"] == "chat")
        self.bridge.newConversation()
        self.bridge.store.append(self.bridge.active["chat"], "assistant", "已有消息")
        self.bridge.publish()
        self.until(lambda: self.js("!document.querySelector('main').classList.contains('empty')"))
        self.until(lambda: not stats()["running"])
        self.assertFalse(self.js("window.fireflyAvatarParticles.isRunning()"))
        before = stats()["bursts"]
        self.js("document.getElementById('input').value=''; document.getElementById('composer').requestSubmit()")
        self.assertEqual(stats()["bursts"], before)
        self.js("document.getElementById('input').value='验证发送光蝶'; document.getElementById('composer').requestSubmit()")
        self.until(lambda: stats()["bursts"] == before + 1)
        self.assertTrue(stats()["running"])
        self.assertGreater(stats()["transientButterflies"], 0)
        self.assertFalse(self.js("window.fireflyAvatarParticles.isRunning()"))
        self.js("document.getElementById('input').value='忙碌时不重复触发'; document.getElementById('composer').requestSubmit()")
        self.assertEqual(stats()["bursts"], before + 1)
        self.gate.set()
        self.until(lambda: self.bridge.worker is None)
        self.until(lambda: self.js("!window.fireflyAmbientEffects.isRunning()"), seconds=8)
        self.assertEqual(stats()["sparks"], 0)
        self.assertEqual(stats()["transientButterflies"], 0)
        self.assertFalse(self.js("window.fireflyAvatarParticles.isRunning()"))
        self.assertEqual(self.js("JSON.stringify(window.cspViolations)"), "[]")

    def test_left_turn_navigator_dots_jump_scroll_and_hide(self):
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = bridge = self.window.bridge
        self.window.resize(1100, 680)
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))

        # Hidden on empty conversation
        self.assertTrue(self.js("document.getElementById('turn-nav').hidden"))
        self.assertFalse(self.js("document.querySelector('.chat-column').classList.contains('has-turn-nav')"))

        # Populate 4 multi-paragraph turns so #messages scrolls
        key = bridge.store.create("chat")
        bridge.active["chat"] = key
        filler = "\n\n".join(f"第 {i} 段详细分析内容，用于撑开消息流滚动高度。" for i in range(1, 14))
        for idx in range(1, 5):
            bridge.store.append(key, "user", f"第 {idx} 轮提问：关于实验设计与数据分析")
            bridge.store.append(key, "assistant", f"第 {idx} 轮答复：\n\n{filler}")
        bridge.publish()

        self.until(lambda: self.js("document.querySelectorAll('.turn-nav-dot').length === 4"))
        self.assertFalse(self.js("document.getElementById('turn-nav').hidden"))
        self.assertTrue(self.js("document.querySelector('.chat-column').classList.contains('has-turn-nav')"))
        self.assertTrue(self.js("document.getElementById('turn-nav-popover').hidden"))
        self.assertGreater(self.js("document.getElementById('messages').scrollHeight"), self.js("document.getElementById('messages').clientHeight"))

        # At bottom, the last dot is active
        self.until(lambda: self.js("document.querySelectorAll('.turn-nav-dot')[3].classList.contains('active')"))

        # Hovering the second dot shows only its preview card.
        self.js("document.querySelectorAll('.turn-nav-dot')[1].dispatchEvent(new MouseEvent('mouseenter'))")
        self.until(lambda: self.js("!document.getElementById('turn-nav-popover').hidden"))
        self.assertIn("第 2 轮提问", self.js("document.getElementById('turn-nav-title').textContent"))
        self.assertIn("第 2 轮答复", self.js("document.getElementById('turn-nav-excerpt').textContent"))
        self.assertEqual(self.js("document.getElementById('turn-nav-count').textContent"), "2 / 4")
        self.assertRegex(self.js("document.getElementById('turn-nav-time').textContent"), r"^\d{2}:\d{2}$")

        # Clicking the first dot scrolls to top, marks first dot active, and flashes target message.
        self.js("document.querySelectorAll('.turn-nav-dot')[0].click()")
        self.until(lambda: self.js("document.getElementById('messages').scrollTop < 120"))
        self.assertTrue(self.js("document.querySelectorAll('.turn-nav-dot')[0].classList.contains('active')"))
        self.assertTrue(self.js("document.querySelectorAll('.message.user')[0].classList.contains('turn-highlight')"))

        # Clicking the preview card scrolls to the hovered third turn.
        self.js("document.querySelectorAll('.turn-nav-dot')[2].dispatchEvent(new MouseEvent('mouseenter')); document.getElementById('turn-nav-popover').click()")
        self.until(lambda: self.js(
            "Math.abs(document.getElementById('messages').scrollTop - Math.max(0, document.querySelectorAll('.message.user')[2].offsetTop - 20)) < 40"
        ))
        self.assertTrue(self.js("document.querySelectorAll('.turn-nav-dot')[2].classList.contains('active')"))

        # Manual scroll to bottom updates active dot to the last turn after lock expires
        self.js("const m = document.getElementById('messages'); m.scrollTop = m.scrollHeight;")
        self.until(lambda: self.js("window.turnNavUI.refreshActive(); document.querySelectorAll('.turn-nav-dot')[3].classList.contains('active')"))

        # Switching to a new empty conversation hides the navigator
        bridge.newConversation()
        self.until(lambda: self.js("document.getElementById('turn-nav').hidden"))
        self.assertFalse(self.js("document.querySelector('.chat-column').classList.contains('has-turn-nav')"))

    def test_sidebar_resizer_bounds_and_no_active_vertical_bar(self):
        self.window = ConversationWindow(
            root=self.root, model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env", settings_environ={},
        )
        self.bridge = bridge = self.window.bridge
        self.window.resize(1200, 720)
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))
        self.js("try { localStorage.removeItem('fireflyccw.sidebarWidth'); } catch (_) {}")

        # Create a chat turn so .history-item.active exists
        key = bridge.store.create("chat")
        bridge.active["chat"] = key
        bridge.store.append(key, "user", "测试无竖线选中态与侧栏拖动")
        bridge.publish()
        self.until(lambda: self.js("Boolean(document.querySelector('.history-item.active'))"))

        # Selected history & settings items have no ::before vertical bar
        self.assertEqual(self.js("getComputedStyle(document.querySelector('.history-item.active'), '::before').content"), "none")
        self.assertEqual(self.js("getComputedStyle(document.querySelector('.settings-sidebar nav button[aria-current=\"page\"]'), '::before').content"), "none")

        # Drag resizer to 330 px
        self.js("""{
            const r = document.getElementById('sidebar-resizer');
            r.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, button: 0, clientX: 252}));
            window.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, clientX: 330}));
            window.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, clientX: 330}));
        }""")
        self.until(lambda: self.js("Math.round(document.querySelector('.sidebar').getBoundingClientRect().width) === 330"))
        self.assertEqual(self.js("document.getElementById('sidebar-resizer').getAttribute('aria-valuenow')"), "330")
        self.assertEqual(self.js("localStorage.getItem('fireflyccw.sidebarWidth')"), "330")

        # Clamped to min 210 px and max 480 px
        self.js("""{
            const r = document.getElementById('sidebar-resizer');
            r.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, button: 0, clientX: 330}));
            window.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, clientX: 90}));
            window.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, clientX: 90}));
        }""")
        self.until(lambda: self.js("Math.round(document.querySelector('.sidebar').getBoundingClientRect().width) === 210"))

        self.js("""{
            const r = document.getElementById('sidebar-resizer');
            r.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, button: 0, clientX: 200}));
            window.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, clientX: 800}));
            window.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, clientX: 800}));
        }""")
        self.until(lambda: self.js("Math.round(document.querySelector('.sidebar').getBoundingClientRect().width) === 480"))

        # Double-click resets to default 252 px
        self.js("document.getElementById('sidebar-resizer').dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))")
        self.until(lambda: self.js("Math.round(document.querySelector('.sidebar').getBoundingClientRect().width) === 252"))

        # Collapse hides resizer
        self.js("document.getElementById('collapse').click()")
        self.until(lambda: self.js("getComputedStyle(document.getElementById('sidebar-resizer')).display === 'none'"))
        self.js("document.getElementById('expand').click()")
        self.until(lambda: self.js("getComputedStyle(document.getElementById('sidebar-resizer')).display !== 'none'"))


if __name__ == "__main__":
    unittest.main()
