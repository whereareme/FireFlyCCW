"""M3 bridge round trips and UI contracts, without opening a browser."""

import ast
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.store import ConversationStore
from fireflyccw.memory.bridge import MemoryBridge
from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.core import MemoryJobQueue
from fireflyccw.memory.tools import writing_memory_tools
from fireflyccw.memory.writing_ledger import open_writing_ledger


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src/fireflyccw/conversation/web"


class MemoryBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = ConversationStore(self.root)
        self.addCleanup(self.store.close)
        self.project = self.store.create_project(name="论文甲")
        self.other_project = self.store.create_project(name="论文乙")
        self.owner = SimpleNamespace(root=self.root, store=self.store, mode="chat", active_project=None)
        self.bridge = MemoryBridge(self.owner)
        self.changes = []
        self.bridge.changed.connect(self.changes.append)

    def call(self, method, *args):
        result = json.loads(getattr(self.bridge, method)(*args))
        self.assertTrue(result["ok"], result)
        return result

    def save(self, method, **payload):
        return self.call(method, json.dumps(payload, ensure_ascii=False))

    def writing(self):
        self.owner.mode = "writing"
        self.owner.active_project = self.project["id"]

    def test_chat_create_edit_recall_sources_edges_and_suppression(self):
        first = self.save("chatSaveNode", node_type="event", label="爬山",
                          summary="周末爬山", aliases=["登山"])["node"]
        edited = self.save("chatSaveNode", id=first["id"], summary="周六爬山",
                           aliases=["登山", "远足"])["node"]
        self.assertNotEqual(edited["id"], first["id"])
        self.assertEqual(edited["supersedes_id"], first["id"])
        previous, = self.call("chatNodeSources", edited["id"])["history"]
        self.assertEqual((previous["summary"], previous["valid_to"]), ("周末爬山", edited["valid_from"]))
        self.assertEqual(edited["summary"], "周六爬山")
        self.assertEqual(edited["aliases"], ["登山", "远足"])
        second = self.save("chatSaveNode", node_type="entity", label="山峰", summary="目的地")["node"]
        edge = self.call("chatSaveEdge", edited["id"], second["id"], "前往", 0.8)["edge"]
        self.assertEqual((edge["source_id"], edge["target_id"], edge["relation"]),
                         (edited["id"], second["id"], "前往"))
        with ChatMemoryNetwork(self.root) as network:
            network.upsert_node("event", "爬山", "周六爬山", node_id=edited["id"],
                                conversation_id="conversation", message_id=7, quote_excerpt="周六去爬山")
        sources = self.call("chatNodeSources", edited["id"])["sources"]
        self.assertEqual(len(sources), 1)
        self.assertEqual((sources[0]["conversation_id"], sources[0]["message_id"],
                          sources[0]["quote_excerpt"]), ("conversation", "7", "周六去爬山"))
        before = self.call("chatGraph", True)["graph"]
        preview = self.call("chatPreviewRecall", "爬山")["preview"]
        self.assertIn(edited["id"], [item["id"] for item in preview["nodes"]])
        self.assertIn(edge["id"], preview["trace"]["traversed_edges"])
        self.assertEqual(self.call("chatGraph", True)["graph"], before)
        self.assertEqual(self.call("chatTogglePin", edited["id"], True)["node"]["pinned"], 1)
        self.assertEqual(self.call("chatTogglePin", edited["id"], False)["node"]["pinned"], 0)
        self.call("chatDeleteEdge", edge["id"])
        self.assertEqual(self.call("chatGraph", False)["graph"]["edges"], [])
        self.call("chatSaveEdge", edited["id"], second["id"], "前往", 0.8)
        self.call("chatDeleteNode", edited["id"], True)
        graph = self.call("chatGraph", True)["graph"]
        self.assertNotIn(edited["id"], [item["id"] for item in graph["nodes"]])
        self.assertEqual(graph["edges"], [])
        self.assertEqual(graph["stats"]["suppressions"], 1)
        with ChatMemoryNetwork(self.root) as network:
            self.assertEqual(network.get_node(edited["id"])["status"], "deleted")
            self.assertIsNone(network.upsert_node("event", "爬山", "周六爬山", source="auto"))
        self.assertEqual([item["id"] for item in graph["deleted"]], [edited["id"]])
        restored = self.call("chatRestoreNode", edited["id"])["node"]
        self.assertEqual((restored["status"], restored["summary"]), ("active", "周六爬山"))
        self.assertEqual(self.call("chatGraph", True)["graph"]["deleted"], [])
        self.assertTrue(self.changes)
        self.assertEqual(set(self.changes), {"chat"})

    def test_chat_auto_switch_persists_and_cancels_inflight_extraction(self):
        from fireflyccw.memory.extractors import extract_chat_turn

        def toggle_while_extracting(_prompt):
            self.call("chatSetAutoMemory", False)
            self.call("chatSetAutoMemory", True)
            return '{"nodes":[{"node_type":"event","label":"不应写入"}]}'

        model = Mock()
        model.invoke.side_effect = toggle_while_extracting
        self.assertTrue(self.call("chatGraph", False)["graph"]["auto_memory_enabled"])
        self.call("chatSetAutoMemory", False)
        self.assertFalse(self.call("chatGraph", False)["graph"]["auto_memory_enabled"])
        self.assertEqual(extract_chat_turn(self.root, "a", 1, "未启用", "好的", model=model)["reason"], "disabled")
        model.invoke.assert_not_called()
        self.call("chatSetAutoMemory", True)
        self.assertEqual(extract_chat_turn(self.root, "a", 2, "处理中", "好的", model=model)["reason"], "disabled")
        self.assertFalse(self.call("chatGraph", False)["graph"]["nodes"])
        self.assertTrue(extract_chat_turn(self.root, "a", 1, "未启用", "好的", model=model)["skipped"])
        model.invoke.assert_called_once()

    def test_chat_decay_wake_conflicts_and_last_trace(self):
        pinned = self.save("chatSaveNode", node_type="core_profile", label="偏好",
                           summary="喜欢安静", pinned=True)["node"]
        transient = self.save("chatSaveNode", node_type="state", label="疲惫",
                              summary="需要休息", strength=0.2)["node"]
        with ChatMemoryNetwork(self.root) as network:
            conflict = network.upsert_node("core_profile", "偏好", "喜欢热闹", aliases=["社交"],
                                           conversation_id="last-turn", message_id=3, quote_excerpt="有时也喜欢热闹")
            network.recall("疲惫", conversation_id="last-turn")
            with network.db:
                network.db.execute("UPDATE memory_nodes SET last_decayed_at='2000-01-01T00:00:00Z'")
        result = self.call("chatRunDecay")
        self.assertIn(transient["id"], result["result"]["dormant"])
        graph = self.call("chatGraph", False)["graph"]
        self.assertEqual([item["id"] for item in graph["nodes"]], [pinned["id"]])
        self.assertEqual(graph["conflicts"][0]["id"], conflict["id"])
        self.assertEqual(graph["conflicts"][0]["aliases"], ["社交"])
        self.assertNotIn("aliases_json", graph["conflicts"][0])
        self.assertEqual(graph["last_trace"]["conversation_id"], "last-turn")
        self.assertIn(transient["id"], graph["last_trace"]["seed_ids"])
        self.assertEqual(len(self.call("chatGraph", True)["graph"]["nodes"]), 2)
        self.assertEqual(self.call("chatWakeNode", transient["id"])["node"]["status"], "active")
        corrected = self.save("chatSaveNode", id=conflict["id"], summary="有时喜欢热闹", review_state="accepted")["node"]
        details = self.call("chatNodeSources", corrected["id"])
        self.assertEqual([item["id"] for item in details["history"]], [pinned["id"]])
        self.assertTrue(details["sources"][0]["before_edit"])
        self.assertEqual(details["sources"][0]["quote_excerpt"], "有时也喜欢热闹")

    def test_locked_charter_rejects_agent_but_user_can_revise_with_history(self):
        self.writing()
        locked = self.save("writingUpdateCharter", core_thesis="研究睡眠", scope_in=["睡眠"],
                           scope_out=["占星"], locked_rules=["不得编造"], locked=True, reason="用户确认")
        self.assertTrue(locked["result"]["locked"])
        self.assertEqual(len(locked["history"]), 1)
        tools = {tool.name: tool for tool in writing_memory_tools(self.root, self.project["id"])}
        rejected = tools["update_writing_charter"].invoke({"core_thesis": "擅自改方向"})
        self.assertFalse(rejected["ok"])
        self.assertTrue(rejected["locked"])
        revised = self.save("writingUpdateCharter", core_thesis="研究睡眠质量", reason="用户修订")
        self.assertTrue(revised["result"]["locked"])
        self.assertEqual(revised["state"]["charter"]["core_thesis"], "研究睡眠质量")
        self.assertEqual(len(revised["history"]), 2)
        self.assertEqual(revised["history"][-1]["actor"], "user")
        self.assertEqual(revised["history"][-1]["reason"], "用户修订")
        self.assertEqual(revised["history"][-1]["charter"], revised["result"])
        self.assertEqual(self.call("writingState")["history"], revised["history"])
        self.assertEqual(set(self.changes), {"writing"})

    def test_writing_registers_audit_and_resolve_alert(self):
        self.writing()
        section = self.save("writingUpsertSection", section_key="methods", title="方法",
                            required_points=["样本量", "招募"], written_summary="描述招募流程",
                            doc_path="draft.md", status="drafting")["result"]
        self.assertEqual(section["required_points"], ["样本量", "招募"])
        self.assertEqual(section["written_summary"], "描述招募流程")
        self.assertEqual(section["doc_path"], "draft.md")
        updated = self.save("writingUpsertSection", section_key="methods", title="新方法",
                            required_points=["样本量"], status="done")
        self.assertEqual(len(updated["state"]["sections"]), 1)
        self.assertEqual(updated["result"]["status"], "done")
        gap = self.save("writingAddGap", section_key="methods", gap_type="citation",
                        description="补充来源")["result"]
        resolved_gap = self.call("writingResolveGap", gap["id"])
        self.assertEqual(resolved_gap["result"]["status"], "resolved")
        self.assertTrue(resolved_gap["result"]["resolved_at"])
        self.assertEqual(resolved_gap["state"]["open_gaps"], [resolved_gap["result"]])
        term = self.save("writingUpsertTerm", canonical_term="睡眠质量", aliases_forbidden=["旧称"],
                         definition="量表得分", locked=True)["result"]
        self.assertEqual(term["aliases_forbidden"], ["旧称"])
        revised_term = self.save("writingUpsertTerm", canonical_term="睡眠质量", locked=True,
                                 definition="用户修订定义", aliases_forbidden=["旧称"])["result"]
        self.assertEqual(revised_term["id"], term["id"])
        self.assertEqual(revised_term["definition"], "用户修订定义")
        fact = self.save("writingUpsertFact", fact_key="样本量", value_text="100", numeric_value=100)["result"]
        revised_fact = self.save("writingUpsertFact", fact_key="样本量", value_text="120",
                                 numeric_value=120)["result"]
        self.assertEqual(revised_fact["id"], fact["id"])
        decision = self.save("writingAddDecision", summary="删除旧假设", rationale="缺少证据",
                             affected_sections=["methods"], forbidden_regression="熬夜有益")["result"]
        self.assertEqual(decision["affected_sections"], ["methods"])
        claim = self.save("writingAddClaim", claim_text="睡眠影响表现", epistemic_type="working_hypothesis")
        self.assertEqual(claim["state"]["claims"][0]["claim_text"], "睡眠影响表现")
        audit = self.call("writingAuditText", "旧称。样本量为130。熬夜有益。", "methods")
        self.assertEqual({item["category"] for item in audit["result"]},
                         {"glossary", "metric_conflict", "regression"})
        alert = next(item for item in audit["result"] if item["category"] == "metric_conflict")
        self.assertEqual(alert["section_key"], "methods")
        self.assertEqual(alert["evidence"]["expected"], "120")
        acknowledged = self.call("writingResolveAlert", alert["id"], "acknowledged")["result"]
        self.assertEqual(acknowledged["status"], "acknowledged")
        self.assertIsNone(acknowledged["resolved_at"])
        stamp = "2026-12-01T12:34:56.789Z"
        with patch("fireflyccw.memory.bridge.utc_now", return_value=stamp):
            resolved = self.call("writingResolveAlert", alert["id"], "resolved")["result"]
        self.assertEqual(resolved["resolved_at"], stamp)
        self.assertEqual(resolved["evidence"], alert["evidence"])
        self.assertNotIn("evidence_json", resolved)
        with open_writing_ledger(self.root, self.project["id"]) as ledger:
            row = ledger.db.execute("SELECT * FROM consistency_alerts WHERE id=?", (alert["id"],)).fetchone()
            self.assertEqual(row["status"], "resolved")
            self.assertEqual(row["resolved_at"], stamp)
        self.assertEqual(self.call("writingAuditText", "样本量为120。", "methods")["result"], [])

    def test_project_switch_isolation_and_empty_context(self):
        self.assertIsNone(self.call("writingState")["state"])
        self.writing()
        self.save("writingUpdateCharter", core_thesis="论文甲")
        self.save("writingUpsertSection", section_key="intro", title="甲引言")
        first = self.call("writingState")
        self.assertEqual(first["project_name"], "论文甲")
        self.owner.active_project = self.other_project["id"]
        second = self.call("writingState")
        self.assertEqual(second["project_name"], "论文乙")
        self.assertEqual(second["history"], [])
        self.assertEqual(second["state"]["sections"], [])
        self.assertEqual(second["state"]["charter"]["core_thesis"], "")
        self.save("writingUpdateCharter", core_thesis="论文乙")
        self.owner.active_project = self.project["id"]
        self.assertEqual(self.call("writingState"), first)
        self.owner.mode = "chat"
        self.assertIsNone(self.save("writingUpdateCharter", core_thesis="不应写入")["state"])
        self.owner.mode = "writing"
        self.assertEqual(self.call("writingState"), first)
        self.owner.active_project = None
        self.assertEqual(self.call("writingState")["history"], [])

    def test_bridge_errors_and_notifications(self):
        self.writing()
        for method, args in [
            ("chatSaveNode", ("{",)), ("chatSaveNode", ("[]",)),
            ("chatSaveNode", (json.dumps({"id": 999, "summary": "不存在"}),)),
            ("chatSaveEdge", (1, 1, "无效", 0.5)),
            ("chatDeleteEdge", (999,)), ("writingUpdateCharter", ("{",)),
            ("writingResolveGap", (999,)), ("writingResolveAlert", (999, "resolved")),
            ("writingResolveAlert", (999, "invalid")),
        ]:
            with self.subTest(method=method, args=args):
                result = json.loads(getattr(self.bridge, method)(*args))
                self.assertFalse(result["ok"])
                self.assertTrue(result["error"])
        self.assertEqual(self.changes, [])
        self.bridge.notify_updated("writing:project")
        self.bridge.context_changed()
        self.assertEqual(self.changes, ["writing", "context"])

    def test_backfill_queues_with_thread_owned_store_and_signals_after_close(self):
        self.writing()
        writing = self.store.create("writing", project_id=self.project["id"])
        chat = self.store.create("chat")
        for key in (writing, chat):
            self.store.append(key, "user", "待提炼")
            self.store.append(key, "assistant", "收到")
        self.owner.model_factory = Mock(return_value=Mock(invoke=Mock(return_value="{}")))
        notifications = []
        emit_threads = []
        self.bridge.changed.connect(
            lambda kind: (notifications.append(kind), emit_threads.append(get_ident())),
            Qt.ConnectionType.DirectConnection,
        )
        main_thread = get_ident()
        for method, kind in (("writingBackfill", "writing"), ("chatBackfill", "chat")):
            with self.subTest(method=method):
                self.owner.active_project = self.project["id"]
                self.owner.memory_queue = Mock()
                opened = []

                def open_store(root):
                    store = ConversationStore(root)
                    opened.append((store, get_ident()))
                    close = store.close

                    def close_store():
                        try:
                            self.assertEqual(store.db.execute("PRAGMA query_only").fetchone()[0], 1)
                        finally:
                            close()
                        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                            store.db.execute("SELECT 1")

                    store.close = close_store
                    return store

                with patch("fireflyccw.memory.bridge.ConversationStore", side_effect=open_store):
                    result = self.call(method)
                    self.assertTrue(result["queued"])
                    self.assertIn("已开始在后台", result["message"])
                    self.owner.model_factory.assert_called_with(kind)
                    self.owner.memory_queue.submit.assert_called_once()
                    self.assertEqual(opened, [])
                    self.assertEqual(notifications, [])
                    # Switching the UI after enqueue must not redirect the queued project.
                    self.owner.active_project = self.other_project["id"]
                    job = self.owner.memory_queue.submit.call_args
                    errors = []
                    queue = MemoryJobQueue(on_error=errors.append)
                    self.addCleanup(queue.stop)
                    queue.submit(*job.args, **job.kwargs)
                    self.assertTrue(queue.stop(timeout=10, cancel_pending=False))
                self.assertEqual(errors, [])
                self.assertEqual(notifications, [])
                QCoreApplication.processEvents()
                self.assertEqual(notifications, [kind])
                self.assertEqual(emit_threads, [main_thread])
                notifications.clear()
                emit_threads.clear()
                self.assertEqual(len(opened), 1)
                store, thread = opened[0]
                self.assertIsNot(store, self.store)
                self.assertNotEqual(thread, main_thread)
        with open_writing_ledger(self.root, self.project["id"]) as ledger:
            self.assertIsNotNone(ledger.get_cursor(f"conv:{writing}"))
        self.assertFalse((self.root / "writing" / self.other_project["id"] / "writing_memory.sqlite").exists())
        with ChatMemoryNetwork(self.root) as network:
            self.assertIsNotNone(network.get_cursor(chat))

    def test_backfill_errors_do_not_queue(self):
        self.owner.memory_queue = Mock()
        self.owner.model_factory = Mock(return_value=None)
        result = json.loads(self.bridge.writingBackfill())
        self.assertFalse(result["ok"])
        self.assertIn("请先新建或选择一个写作项目", result["error"])
        self.owner.model_factory.assert_not_called()
        self.writing()
        for method in ("writingBackfill", "chatBackfill"):
            for failure in (None, ValueError("missing key")):
                with self.subTest(method=method, failure=failure):
                    self.owner.model_factory.side_effect = failure
                    result = json.loads(getattr(self.bridge, method)())
                    self.assertFalse(result["ok"])
                    self.assertIn("设置 → API 与模型", result["error"])
        self.owner.memory_queue.submit.assert_not_called()
        self.assertEqual(self.changes, [])
        self.owner.model_factory = Mock(return_value=Mock(invoke=Mock(return_value="{}")))
        self.owner.memory_queue.submit.side_effect = RuntimeError("记忆任务队列已停止接收任务。")
        self.assertIn("已停止", json.loads(self.bridge.chatBackfill())["error"])

    def test_backfill_closes_store_on_failure(self):
        self.owner.model_factory = Mock(return_value=Mock(invoke=Mock(return_value="{}")))
        self.owner.memory_queue = Mock()
        self.call("chatBackfill")
        job = self.owner.memory_queue.submit.call_args
        with patch("fireflyccw.memory.bridge.backfill_chat_history", side_effect=ValueError("提炼失败")) as extract:
            with self.assertRaisesRegex(ValueError, "提炼失败"):
                job.args[0]()
        store = extract.call_args.args[1]
        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
            store.db.execute("SELECT 1")
        self.assertEqual(self.changes, [])

    def test_memory_job_queue_default_stop_cancels_pending_and_reports_errors(self):
        started = __import__("threading").Event()
        release = __import__("threading").Event()
        completed = []
        errors = []
        queue = MemoryJobQueue(on_error=errors.append)
        queue.submit(lambda: (started.set(), release.wait(5)))
        queue.submit(lambda: completed.append("cancelled"))
        queue.submit(lambda: (_ for _ in ()).throw(RuntimeError("job failed")))
        self.assertTrue(started.wait(2))
        release.set()
        self.assertTrue(queue.stop(timeout=5))
        self.assertEqual(completed, [])
        self.assertEqual(errors, [])
        queue = MemoryJobQueue(on_error=errors.append)
        queue.submit(lambda: (_ for _ in ()).throw(RuntimeError("job failed")))
        self.assertTrue(queue.stop(timeout=5, cancel_pending=False))
        self.assertEqual([str(error) for error in errors], ["job failed"])

    def test_writing_bridge_rejects_non_object_json_payloads(self):
        self.writing()
        methods = (
            "writingUpdateCharter", "writingUpsertSection", "writingAddGap",
            "writingUpsertTerm", "writingAddClaim", "writingUpsertFact", "writingAddDecision",
        )
        for method in methods:
            for payload in ("[]", "null"):
                with self.subTest(method=method, payload=payload):
                    result = json.loads(getattr(self.bridge, method)(payload))
                    self.assertFalse(result["ok"])
                    self.assertTrue(result["error"])
        self.assertEqual(self.changes, [])

    def test_backfill_failure_reports_status_without_change_signal(self):
        self.owner.model_factory = Mock(return_value=Mock(invoke=Mock(return_value="{}")))
        self.owner.memory_queue = Mock()
        self.call("chatBackfill")
        job = self.owner.memory_queue.submit.call_args
        statuses = []
        self.bridge.statusMessage.connect(lambda kind, message: statuses.append((kind, message)))
        with patch(
            "fireflyccw.memory.bridge.backfill_chat_history",
            return_value={"ok": False, "error": "模型返回无效 JSON", "turns_processed": 0},
        ):
            job.args[0]()
        QCoreApplication.processEvents()
        self.assertEqual(self.changes, [])
        self.assertTrue(statuses)
        self.assertIn("历史提炼失败", statuses[-1][1])

    def test_chat_backfill_resets_empty_cursors_uses_fast_model_and_emits_status(self):
        chat = self.store.create("chat")
        msg_id = self.store.append(chat, "user", "生命为何而存在")
        self.store.append(chat, "assistant", "去感受属于自己的光。")
        with ChatMemoryNetwork(self.root) as network:
            network.set_cursor(chat, msg_id)
        fast_calls = []
        fast_model = Mock(invoke=Mock(return_value=json.dumps({
            "nodes": [{"node_type": "state", "label": "生命意义思考", "summary": "探讨生命为何而存在"}],
            "edges": [], "supersedes": [],
        }, ensure_ascii=False)))

        def factory(mode, **kwargs):
            fast_calls.append((mode, kwargs.get("settings", {}).get("FIREFLY_MODEL") if kwargs.get("settings") else None))
            return fast_model

        self.owner.api_profiles = SimpleNamespace(
            fast_translation_settings=lambda mode: {"FIREFLY_MODEL": "deepseek-v4.1-flash"},
        )
        self.owner.model_factory = factory
        self.owner.memory_queue = Mock()
        statuses = []
        self.bridge.statusMessage.connect(lambda kind, msg: statuses.append((kind, msg)))
        self.call("chatBackfill")
        self.assertEqual(fast_calls[0], ("chat", "deepseek-v4.1-flash"))
        job = self.owner.memory_queue.submit.call_args
        queue = MemoryJobQueue()
        self.addCleanup(queue.stop)
        queue.submit(*job.args, **job.kwargs)
        self.assertTrue(queue.stop(timeout=10, cancel_pending=False))
        QCoreApplication.processEvents()
        with ChatMemoryNetwork(self.root) as network:
            self.assertEqual(len(network.export_graph(include_dormant=True)["nodes"]), 1)
        self.assertTrue(statuses)
        self.assertEqual(statuses[-1][0], "chat")
        self.assertIn("新增 1 个节点", statuses[-1][1])


class Page(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, text):
        super().__init__()
        self.stack, self.elements = [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.elements.append((tag, attrs, tuple(self.stack)))
        if tag not in self.VOID:
            self.stack.append((tag, attrs))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


class MemoryUIContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.page = Page(cls.html)
        cls.js = (WEB / "memory.js").read_text(encoding="utf-8")
        cls.app = (WEB / "app.js").read_text(encoding="utf-8")
        cls.ids = {attrs["id"]: (tag, attrs, parents)
                   for tag, attrs, parents in cls.page.elements if "id" in attrs}

    def test_unique_ids_strict_csp_and_external_assets(self):
        counts = Counter(attrs["id"] for _, attrs, _ in self.page.elements if "id" in attrs)
        self.assertEqual([key for key, count in counts.items() if count != 1], [])
        policies = [attrs["content"] for tag, attrs, _ in self.page.elements
                    if tag == "meta" and attrs.get("http-equiv", "").lower() == "content-security-policy"]
        self.assertEqual(policies, ["default-src 'self' qrc:; script-src 'self' qrc:; "
                                    "style-src 'self'; img-src 'self' data:; connect-src 'none'"])
        for tag, attrs, _ in self.page.elements:
            self.assertNotIn("onclick", attrs)
            self.assertNotIn("style", attrs)
            self.assertNotEqual(tag, "style")
            if tag == "script":
                self.assertTrue(attrs.get("src"))
        self.assertTrue(any(tag == "link" and attrs.get("href") == "memory.css"
                            and attrs.get("rel") == "stylesheet" for tag, attrs, _ in self.page.elements))
        scripts = [attrs["src"] for tag, attrs, _ in self.page.elements if tag == "script"]
        self.assertLess(scripts.index("memory.js"), scripts.index("app.js"))
        self.assertTrue((WEB / "memory.css").is_file())

    def test_chat_controls_and_inspector_are_inside_chat_settings(self):
        controls = [
            "chat-memory-canvas", "chat-memory-inspector", "chat-memory-edit", "chat-memory-paths",
            "chat-memory-status", "chat-memory-query", "chat-memory-recall", "chat-memory-type",
            "chat-memory-dormant", "chat-memory-pin", "chat-memory-wake", "chat-memory-delete",
            "chat-memory-sources", "chat-memory-edges", "chat-memory-node-form", "chat-memory-edge-form",
            "chat-memory-backfill",
        ]
        for key in controls:
            with self.subTest(control=key):
                self.assertIn(key, self.ids)
                parents = self.ids[key][2]
                self.assertIn("chat-settings", [attrs.get("id") for _, attrs in parents])
        self.assertTrue(any("inspector-actions" in attrs.get("class", "").split()
                            for _, attrs in self.ids["chat-memory-edit"][2]))
        self.assertIn('selected && openNodeForm(selected)', self.js)
        self.assertIn('$("chat-memory-paths").onchange', self.js)

    def test_writing_tabs_status_and_settings_sections(self):
        self.assertIn("writing-memory-toggle", self.ids)
        self.assertIn("writing-memory-panel", self.ids)
        tabs = []
        for _, attrs, parents in self.page.elements:
            if "data-memory-tab" in attrs:
                tabs.append(attrs["data-memory-tab"])
                self.assertEqual(attrs["role"], "tab")
                self.assertIn("writing-memory-panel", [parent.get("id") for _, parent in parents])
        self.assertCountEqual(tabs, ["charter", "outline", "consistency", "alerts"])
        for tab in tabs:
            self.assertEqual(self.ids[f"writing-memory-{tab}"][1]["data-memory-panel"], tab)
        for kind in ("chat", "writing"):
            attrs = self.ids[f"{kind}-memory-status"][1]
            self.assertEqual(attrs["role"], "status")
            self.assertEqual(attrs["aria-live"], "polite")
        sections = [attrs["data-settings-section"] for _, attrs, _ in self.page.elements
                    if "data-settings-section" in attrs]
        self.assertEqual(sections, ["general", "models", "search", "usage", "chat", "writing", "code", "avatar", "voice", "storage"])
        for section in sections:
            target = "provider-home" if section == "models" else f"{section}-settings"
            self.assertIn(target, self.ids.keys())

    def test_javascript_fix_contracts_and_initial_snapshot_context(self):
        self.assertNotIn('fillStyle = "var(--ink)"', self.js)
        self.assertIn('const theme = getComputedStyle(document.documentElement)', self.js)
        self.assertIn('const colorOf = name => theme.getPropertyValue(name).trim()', self.js)
        self.assertIn('const ink = colorOf("--ink")', self.js)
        self.assertIn('ctx.fillText(edge.relation', self.js)
        self.assertIn('function applyActivePaths()', self.js)
        self.assertIn('graph.last_trace', self.js)
        for field in ("seed_ids", "activated_nodes", "traversed_edges", "required_points",
                      "written_summary", "doc_path", "needs_verify"):
            self.assertIn(field, self.js)
        self.assertIn('call("writingAuditText", [data.text || "", data.section_key || ""]', self.js)
        self.assertNotIn('simple("writing-audit-form"', self.js)
        self.assertIn('event.target.reset()', self.js)
        self.assertIn('result.error', self.js)
        self.assertIn('$("writing-memory-toggle").hidden = value?.mode !== "writing"', self.js)
        self.assertIn('chat?.active_project !== value?.active_project', self.js)
        render = self.app.split("function render(raw)", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn("window.FireflyMemory?.context(state)", render)
        self.assertIn("bridge.snapshot(render)", self.app)
        self.assertIn("window.FireflyMemory?.init(channel.objects.memory, bridge)", self.app)

    def test_activity_rail_and_collapsed_provider_and_archive_drawers(self):
        for key in ("explorer-toggle", "review-open", "writing-memory-toggle"):
            parents = self.ids[key][2]
            self.assertIn("writing-rail", [attrs.get("id") for _, attrs in parents])
            self.assertNotIn("topbar", [attrs.get("class") for _, attrs in parents])
            self.assertEqual(self.ids[key][1]["aria-expanded"], "false")
        self.assertNotIn("archived-toggle", self.ids)
        for mode in ("chat", "writing", "code"):
            tag, attrs, parents = self.ids[f"{mode}-archived-drawer"]
            self.assertEqual(tag, "details")
            self.assertNotIn("open", attrs)
            self.assertIn(f"{mode}-settings", [a.get("id") for _, a in parents])
            for suffix in ("count", "list"):
                self.assertIn(f"{mode}-archived-drawer",
                              [a.get("id") for _, a in self.ids[f"{mode}-archived-{suffix}"][2]])
        for key in ("literature-openalex", "literature-s2", "literature-crossref",
                    "search-keenable", "search-tavily"):
            parents = self.ids[f"{key}-badge"][2]
            drawers = [attrs for tag, attrs in parents
                       if tag == "details" and "provider-drawer" in attrs.get("class", "").split()]
            self.assertEqual(len(drawers), 1, key)
            self.assertNotIn("open", drawers[0])
            self.assertIn("provider-card", drawers[0]["class"].split())
            self.assertIn("summary", [tag for tag, _ in parents])
            control = f"{key}-mailto" if key.endswith("crossref") else f"{key}-key"
            self.assertIn("provider-drawer-body", [a.get("class") for _, a in self.ids[control][2]])
        css = (WEB / "style.css").read_text(encoding="utf-8")
        self.assertNotIn("transition: all", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)

    def test_archived_list_is_mode_scoped_and_does_not_change_selection(self):
        from fireflyccw.conversation.window import ConversationBridge

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = ConversationStore(Path(temp.name))
        self.addCleanup(store.close)
        project = store.create_project(name="论文甲")
        writing = store.create("writing", project_id=project["id"])
        chat = store.create("chat")
        store.create("writing", project_id=project["id"])
        store.create("chat")
        owner = SimpleNamespace(store=store, mode="chat", show_archived=False,
                                active={"chat": chat, "writing": writing})
        before = dict(owner.active)
        for key in (chat, writing):
            store.archive(key)
        for mode, key in (("chat", chat), ("writing", writing)):
            result = json.loads(ConversationBridge.archivedList(owner, mode))
            self.assertTrue(result["ok"])
            self.assertEqual(result["mode"], mode)
            self.assertEqual([item["id"] for item in result["items"]], [key])
            if mode == "writing":
                self.assertEqual(result["items"][0]["project_name"], "论文甲")
        with patch.object(store, "get_project", side_effect=ValueError("项目不存在")):
            result = json.loads(ConversationBridge.archivedList(owner, "writing"))
            self.assertEqual(result["items"][0]["project_name"], "未关联项目")
        self.assertFalse(json.loads(ConversationBridge.archivedList(owner, "invalid"))["ok"])
        store.restore(writing)
        store.delete(chat)
        for mode in ("chat", "writing"):
            self.assertEqual(json.loads(ConversationBridge.archivedList(owner, mode))["items"], [])
        self.assertEqual(owner.active, before)
        self.assertEqual(owner.mode, "chat")
        self.assertFalse(owner.show_archived)

    def test_charter_summary_controls_and_collapsed_form(self):
        self.assertIn("hidden", self.ids["writing-charter-form"][1])
        self.assertNotIn("hidden", self.ids["writing-charter-summary"][1])
        for key in ("writing-charter-summary", "writing-charter-edit-toggle",
                    "writing-charter-cancel", "writing-memory-backfill"):
            self.assertIn("writing-memory-charter", [attrs.get("id") for _, attrs in self.ids[key][2]])
        self.assertLess(self.html.index('id="writing-charter-summary"'),
                        self.html.index('id="writing-charter-form"'))
        self.assertIn('call("writingBackfill"', self.js)
        self.assertIn('call("chatBackfill"', self.js)
        self.assertIn('result.message || "操作成功。"', self.js)
        branch = self.js.split("if (!state) {", 1)[1].split("\n    const charter", 1)[0]
        for key in ("writing-charter-summary", "writing-charter-history", "writing-sections",
                    "writing-gaps", "writing-terms", "writing-facts", "writing-claims",
                    "writing-decisions", "writing-alerts"):
            self.assertIn(f'"{key}"', branch)
        self.assertIn("replaceChildren()", branch)
        self.assertIn('$("writing-charter-form").reset()', branch)
        self.assertIn("setCharterEditing(false)", branch)
        self.assertIn('$("writing-charter-form").hidden = !editing', self.js)
        self.assertIn("请先新建或选择一个写作项目。", branch)
        css = (WEB / "memory.css").read_text(encoding="utf-8")
        for selector in (".memory-charter-summary", ".memory-charter-row",
                         ".memory-charter-chip", ".memory-charter-actions"):
            self.assertIn(selector, css)

    @unittest.skipUnless(shutil.which("node"), "Node is needed for the browser-free DOM check")
    def test_charter_render_edit_cancel_save_empty_and_stale_callbacks(self):
        script = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
class Element {
  constructor() {
    this.children = []; this.textContent = ""; this.hidden = false;
    this.dataset = {}; this.attributes = {}; this.disabled = false;
    this.classList = {toggle() {}};
    this.elements = new Proxy({}, {get: (fields, key) => fields[key] ||= {value: "", type: "text"}});
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; this.textContent = ""; }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener() {}
  querySelectorAll() { return []; }
  reset() { Object.values(this.elements).forEach(field => field.value = ""); }
}
const elements = {};
const $ = id => elements[id] ||= new Element();
const document = {getElementById: $, createElement: () => new Element(), querySelectorAll: () => []};
const window = {addEventListener() {}};
const FormData = class {
  constructor(form) { this.form = form; }
  forEach(fn) { Object.entries(this.form.elements).forEach(([key, field]) => fn(field.value, key)); }
};
const sandbox = {document, window, FormData, clearTimeout, MutationObserver: class { observe() {} }};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), sandbox);
const api = window.FireflyMemory, reads = [], calls = [];
const memory = {
  changed: {connect() {}},
  writingState: callback => reads.push(callback),
  writingUpdateCharter: (payload, callback) => { calls.push(JSON.parse(payload)); callback('{"ok":true}'); },
  writingBackfill: callback => callback('{"ok":true,"queued":true,"message":"后台写作"}'),
  chatBackfill: callback => callback('{"ok":true,"queued":true,"message":"后台聊天"}')
};
const controls = ["writing-charter-lock-toggle", "writing-charter-edit-toggle", "writing-memory-backfill"];
const lists = ["writing-charter-summary", "writing-charter-history", "writing-sections", "writing-gaps",
  "writing-terms", "writing-facts", "writing-claims", "writing-decisions", "writing-alerts"];
const fields = ["core_thesis", "doc_type", "scope_in", "scope_out", "audience_tone", "locked_rules"];
const form = $("writing-charter-form"); form.hidden = true;
fields.forEach(key => form.elements[key]);
const reply = result => reads.shift()(JSON.stringify({ok: true, ...result}));
const text = element => [element.textContent, ...element.children.map(text)].join(" ");
const state = {charter: {core_thesis: "<script>作为文本</script>", doc_type: "论文",
  scope_in: ["纳入"], scope_out: ["排除"], audience_tone: "学术", locked_rules: ["规则"], locked: true},
  sections: [{section_key: "intro", title: "引言"}], open_gaps: [{description: "缺数据", status: "open"}],
  glossary: [{canonical_term: "术语"}], locked_facts: [{fact_key: "样本", value_text: "10"}],
  claims: [{claim_text: "主张"}], decisions: [{summary: "决策"}],
  alerts: [{status: "open", severity: "high", message: "告警"}]};
const result = {project_id: "one", project_name: "项目一", state, history: [{actor: "user"}]};
api.init(memory, null);
api.context({mode: "writing", active_project: "one"});
reply(result);
assert.equal(form.hidden, true);
controls.forEach(id => assert.equal($(id).disabled, false));
for (const label of ["核心论题", "文稿类型", "纳入范围", "排除范围（禁止跑偏）", "读者与语气", "硬约束规则"])
  assert.ok(text($("writing-charter-summary")).includes(label));
assert.ok(text($("writing-charter-summary")).includes("<script>作为文本</script>"));
$("writing-charter-edit-toggle").onclick();
assert.equal(form.hidden, false);
assert.equal($("writing-charter-edit-toggle").attributes["aria-expanded"], "true");
form.elements.core_thesis.value = "未保存";
api.refreshWriting(); reply(result);
assert.equal(form.elements.core_thesis.value, "未保存");
$("writing-charter-cancel").onclick();
assert.equal(form.hidden, true);
assert.equal(form.elements.core_thesis.value, state.charter.core_thesis);
$("writing-charter-edit-toggle").onclick();
form.elements.core_thesis.value = "保存主题";
form.onsubmit({preventDefault() {}, target: form});
assert.equal(form.hidden, true);
assert.equal(calls[0].core_thesis, "保存主题");
assert.equal(calls[0].locked, true);
reply(result);
$("writing-memory-backfill").onclick(); assert.equal($("writing-memory-status").textContent, "后台写作");
$("chat-memory-backfill").onclick(); assert.equal($("chat-memory-status").textContent, "后台聊天");
$("writing-charter-edit-toggle").onclick();
api.refreshWriting();
const stale = reads.shift();
api.context({mode: "writing", active_project: null});
lists.forEach(id => assert.equal($(id).children.length, 0, id));
fields.forEach(key => assert.equal(form.elements[key].value, "", key));
controls.forEach(id => assert.equal($(id).disabled, true, id));
assert.equal(form.hidden, true);
assert.equal($("writing-charter-edit-toggle").attributes["aria-expanded"], "false");
assert.equal($("writing-charter-lock").textContent, "请先新建或选择一个写作项目。");
reply({project_id: "", state: null});
stale(JSON.stringify({ok: true, ...result}));
lists.forEach(id => assert.equal($(id).children.length, 0, id));
api.context({mode: "writing", active_project: "two"});
reply({project_id: "two", state: {charter: {}}, history: []});
assert.equal(form.hidden, true);
assert.ok(text($("writing-charter-summary")).includes("无需手动填写"));
assert.ok(!text($("writing-charter-summary")).includes("保存主题"));
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), sandbox);
const workspace = window.workspaceUI;
workspace.context({mode: "writing", active_project: "two",
  workspace: {custom: false, name: "Long project name", path: "D:/Long project name"}});
        workspace.setOpen(true, true);
        assert.equal($("workspace-explorer").hidden, false);
        assert.equal($("writing-memory-panel").hidden, true);
        assert.equal($("writing-right-sidebar").hidden, false);
        assert.equal($("writing-pane-toggle").hidden, false);
        assert.equal($("writing-pane-toggle").attributes["aria-expanded"], "true");
        assert.equal($("explorer-toggle-label").textContent, "文件");
        assert.ok($("explorer-toggle").title.includes("D:/Long project name"));
        api.setWritingOpen(true);
        assert.equal($("workspace-explorer").hidden, true);
        assert.equal($("explorer-toggle").attributes["aria-expanded"], "false");
        assert.equal($("writing-memory-panel").hidden, false);
        assert.equal($("writing-right-sidebar").hidden, false);
        workspace.setOpen(true, true);
        assert.equal($("workspace-explorer").hidden, false);
        assert.equal($("writing-memory-panel").hidden, true);
        assert.equal($("writing-memory-toggle").attributes["aria-expanded"], "false");
        workspace.setOpen(false, true);
        assert.equal($("workspace-explorer").hidden, true);
        assert.equal($("writing-right-sidebar").hidden, true);
        assert.equal($("writing-pane-toggle").attributes["aria-expanded"], "false");
        workspace.context({mode: "chat"});
        api.context({mode: "chat"});
assert.equal($("explorer-toggle").hidden, true);
assert.equal($("writing-memory-toggle").hidden, true);
assert.equal($("workspace-explorer").hidden, true);
assert.equal($("writing-memory-panel").hidden, true);
"""
        result = subprocess.run([shutil.which("node"), "-e", script,
                                 str(WEB / "memory.js"), str(WEB / "workspace.js")],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_delete_archived_batch_isolates_mode_skips_active_and_publishes_once(self):
        from fireflyccw.conversation.window import ConversationBridge

        with tempfile.TemporaryDirectory() as tmp:
            bridge = ConversationBridge(None, root=Path(tmp))
            try:
                c_arch1 = bridge.store.create("chat", title="归档聊1")
                c_arch2 = bridge.store.create("chat", title="归档聊2")
                c_active = bridge.store.create("chat", title="活跃聊")
                c_busy = bridge.store.create("chat", title="忙碌归档聊")
                w_arch = bridge.store.create("writing", title="归档写")
                for cid in (c_arch1, c_arch2, c_busy, w_arch):
                    bridge.store.archive(cid)
                bridge.busy_id = c_busy
                published = []
                bridge.changed.connect(published.append)

                raw_res = bridge.deleteArchivedBatch(json.dumps({
                    "mode": "chat",
                    "ids": [c_arch1, c_arch2, c_arch1, c_active, c_busy, w_arch, "missing"],
                }))
                res = json.loads(raw_res)
                self.assertTrue(res["ok"])
                self.assertEqual(res["deleted"], [c_arch1, c_arch2])
                self.assertEqual(res["skipped"], [c_active, c_busy, w_arch, "missing"])
                self.assertEqual(res["errors"], [])
                self.assertEqual(len(published), 1)
                self.assertEqual([i["id"] for i in bridge.store.list(mode="chat", archived=True)], [c_busy])
                self.assertEqual([i["id"] for i in bridge.store.list(mode="chat", archived=False)], [c_active])
                self.assertEqual([i["id"] for i in bridge.store.list(mode="writing", archived=True)], [w_arch])
                self.assertFalse(json.loads(bridge.deleteArchivedBatch("{"))["ok"])
                self.assertFalse(json.loads(bridge.deleteArchivedBatch('{"ids":"bad"}'))["ok"])
            finally:
                bridge.stop_memory()
                bridge.store.db.close()

    @unittest.skipUnless(shutil.which("node"), "Node is needed for the browser-free DOM check")
    def test_archive_render_icons_actions_and_stale_callbacks(self):
        script = r"""
const assert = require("node:assert/strict"), vm = require("node:vm"), fs = require("node:fs");
class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.textContent = ""; this.dataset = {}; this.attributes = {};
    this.className = ""; this.hidden = false; this.disabled = false; this.checked = false; this.indeterminate = false;
    this.classList = {
      add: name => { if (!this.className.split(" ").includes(name)) this.className = `${this.className} ${name}`.trim(); },
      toggle: (name, force) => {
        const parts = new Set(this.className.split(" ").filter(Boolean));
        if (force === undefined ? !parts.has(name) : force) parts.add(name);
        else parts.delete(name);
        this.className = [...parts].join(" ");
      }
    };
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(key, value) { this.attributes[key] = value; }
  querySelector(selector) { return this.children.find(child => child.tag === selector) || null; }
}
const elements = {}, $ = id => elements[id] ||= new Element("div");
for (const mode of ["chat", "writing"]) {
  const btn = $(`${mode}-archived-delete-selected`);
  btn.append(new Element("span"));
}
const document = {createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag)};
const requests = [], actions = [], batchCalls = [], state = {busy: null};
const bridge = {
  archivedList: (mode, cb) => requests.push({mode, cb}),
  restore: id => actions.push(["restore", id]), archive: id => actions.push(["archive", id]),
  delete: id => actions.push(["delete", id]),
  deleteArchivedBatch: (payload, cb) => {
    const parsed = JSON.parse(payload);
    batchCalls.push(parsed);
    cb(JSON.stringify({ok: true, deleted: parsed.ids, skipped: [], errors: []}));
  }
};
const window = {fireflyUI: {confirm: () => ({then: callback => callback(true)})}};
const source = fs.readFileSync(process.argv[1], "utf8");
const sandbox = {document, window, $, state, bridge};
const actionStart = source.indexOf("function conversationAction(");
const renderStart = source.indexOf("function renderHistory(");
const parseJsonStart = source.indexOf("function parseBridgeJson(");
if (parseJsonStart >= 0) {
  vm.runInNewContext(source.slice(parseJsonStart, actionStart), sandbox);
} else {
  const parsePayloadStart = source.indexOf("const parseBridgePayload =");
  if (parsePayloadStart >= 0) {
    vm.runInNewContext(source.slice(parsePayloadStart, source.indexOf("let bridge", parsePayloadStart)), sandbox);
  }
}
vm.runInNewContext(source.slice(actionStart, renderStart), sandbox);
const reply = (request, items) => request.cb(JSON.stringify({ok: true, mode: request.mode, items}));
const item1 = {id: "one", title: "<img onerror=alert(1)>", project_name: "项目甲"};
const item2 = {id: "two", title: "第二篇草稿", project_name: "项目甲"};
const item3 = {id: "three", title: "第三篇草稿", project_name: "项目乙"};
sandbox.refreshArchived("writing");
const old = requests.shift();
sandbox.refreshArchived("writing");
reply(requests.shift(), [item1, item2, item3]);
reply(old, []);
assert.equal($("writing-archived-count").textContent, "3");
assert.equal($("writing-archived-toolbar").hidden, false);
assert.equal($("writing-archived-delete-selected").disabled, true);
const row = $("writing-archived-list").children[0];
assert.equal(row.dataset.conversationId, "one");
const [checkbox, identity, actionGroup] = row.children;
assert.equal(checkbox.tag, "input");
assert.equal(checkbox.type, "checkbox");
assert.equal(identity.children[0].textContent, item1.title);
assert.equal(identity.children[1].textContent, "项目甲");
const [restore, remove] = actionGroup.children;
for (const [button, label] of [[restore, "恢复"], [remove, "删除"]]) {
  assert.equal(button.textContent, "");
  assert.equal(button.title, label);
  assert.equal(button.attributes["aria-label"], label);
  assert.equal(button.children[0].tag, "svg");
}
assert.ok(remove.className.includes("danger"));
// Single select -> indeterminate state -> Shift range select -> batch delete
checkbox.checked = true; checkbox.onchange({shiftKey: false});
assert.equal($("writing-archived-select-all").indeterminate, true);
assert.equal($("writing-archived-selection-label").textContent, "已选 1 / 3 项");
assert.equal($("writing-archived-delete-selected").disabled, false);
assert.equal($("writing-archived-delete-selected").querySelector("span").textContent, "删除所选 (1)");
assert.ok(row.className.includes("selected"));
const thirdCheckbox = $("writing-archived-list").children[2].children[0];
thirdCheckbox.checked = true; thirdCheckbox.onclick({shiftKey: true}); thirdCheckbox.onchange({});
assert.equal($("writing-archived-select-all").checked, true);
assert.equal($("writing-archived-select-all").indeterminate, false);
assert.equal($("writing-archived-selection-label").textContent, "已选 3 / 3 项");
$("writing-archived-clear").onclick();
assert.equal($("writing-archived-delete-selected").disabled, true);
$("writing-archived-select-all").onchange({target: {checked: true}});
$("writing-archived-delete-selected").onclick();
assert.deepEqual(batchCalls, [{ids: ["one", "two", "three"], mode: "writing"}]);
reply(requests.shift(), []);
assert.equal($("writing-archived-toolbar").hidden, true);
assert.equal($("writing-archived-count").textContent, "0");
// Single-row actions & busy guard
const event = {stopPropagation() {}};
state.busy = "busy"; restore.onclick(event); assert.equal(actions.length, 0);
state.busy = null; restore.onclick(event); remove.onclick(event);
assert.deepEqual(actions, [["restore", "one"], ["delete", "one"]]);
const rename = sandbox.conversationActions(item1, false).children[0];
assert.equal(rename.attributes["aria-label"], "重命名");
const archive = sandbox.conversationActions(item1, false).children[1];
assert.equal(archive.attributes["aria-label"], "归档");
archive.onclick(event); assert.deepEqual(actions[2], ["archive", "one"]);
sandbox.refreshArchived("chat"); reply(requests.shift(), []);
assert.equal($("chat-archived-count").textContent, "0");
assert.equal($("chat-archived-toolbar").hidden, true);
assert.ok($("chat-archived-list").children[0].textContent.includes("暂无已归档的聊天会话"));
sandbox.refreshArchived("writing"); requests.shift().cb("{");
assert.equal($("writing-archived-count").textContent, "—");
assert.ok($("writing-archived-list").children[0].textContent.includes("读取失败"));
"""
        result = subprocess.run([shutil.which("node"), "-e", script, str(WEB / "app.js")],
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_window_channel_registration_and_update_signal(self):
        source = (WEB.parent / "window.py").read_text(encoding="utf-8")
        ast.parse(source)
        self.assertIn('self.memory = MemoryBridge(self.bridge, self)', source)
        self.assertIn('self.channel.registerObject("memory", self.memory)', source)
        self.assertIn('memoryUpdated = Signal(str)', source)
        self.assertIn('self.bridge.memoryUpdated.connect(self.memory.notify_updated, Qt.ConnectionType.QueuedConnection)', source)


if __name__ == "__main__":
    unittest.main()
