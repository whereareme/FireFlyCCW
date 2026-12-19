"""Novel skills, project persistence, tools and Qt/request integration; no live LLM."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import unittest
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication
from shiboken6 import delete

from fireflyccw.conversation.window import (
    ConversationBridge, NOVEL_MODES, READING_MODES, RequestWorker, WRITING_TRACKS,
    novel_mode_directive, reading_mode_directive,
)
from fireflyccw.runtime import PROMPTS, open_agent
from fireflyccw.smoke import OfflineModel
from fireflyccw.writing.literature import literature_tools
from fireflyccw.writing.literature_settings import LiteratureSettings
from fireflyccw.writing.novel_bridge import NovelBridge
from fireflyccw.writing.novel_store import (
    MAX_JSON_BYTES, MAX_LIST_ITEMS, MAX_TEXT_LENGTH, open_novel_store,
)
from fireflyccw.writing.novel_tools import novel_tools
from tests.test_memory_bridge_and_ui import Page

ROOT = Path(__file__).resolve().parents[1]
ACADEMIC = ROOT / "src/fireflyccw/writing/academic"
SAVE_TOOLS = {"save_story_bible", "save_character", "save_plot_thread", "save_chapter_card"}


class NovelSkillTests(unittest.TestCase):
    def test_skill_documents_and_mode_contracts(self):
        self.assertEqual(READING_MODES, {"", "map", "deconstruct", "critique", "figure", "polish"})
        self.assertEqual(WRITING_TRACKS, {"academic", "novel"})
        self.assertEqual(NOVEL_MODES, {"draft", "outline", "bible", "polish"})
        required = {
            "novel-writing.md": [
                "文学/叙事思维", "不主动调用学术文献检索", "Show, don't tell", "知情边界",
                "遮住人名", "防吃书", "query_novel_bible", "draft_document", "inspect_document",
                "revise_document", "diff", "嘴角勾起一抹不易察觉的弧度", "空气仿佛凝固",
                "心中涌起一股难以言喻的情绪", "时间仿佛静止", "不仅……更……", "机械三段排比",
            ],
            "novel-mode-draft.md": [
                "query_novel_bible", "五感", "潜台词", "悬念", "余韵",
                "save_character", "save_plot_thread", "save_chapter_card",
            ],
            "novel-mode-outline.md": [
                "Beats", "信息差", "章末钩子", "2–3", "真正不同方向", "情绪张力",
                "伏笔成本", "角色弧光", "save_chapter_card", "save_plot_thread",
            ],
            "novel-mode-bible.md": [
                "题材", "视角人称", "文风", "核心卖点", "世界观铁律", "避雷禁区", "核心欲望",
                "阴影", "口癖", "当前状态", "知情边界", "势力", "时间线",
                "save_story_bible", "save_character", "save_plot_thread",
            ],
            "novel-mode-polish.md": [
                "翻译腔", "抽象情绪", "机械排比", "微表情", "视角漂移", "对话像说明书",
                "作者原有风格", "剧情事实", "前后对照", "inspect_document", "revise_document",
            ],
        }
        skill = (ACADEMIC / "SKILL.md").read_text(encoding="utf-8")
        for filename, phrases in required.items():
            with self.subTest(filename=filename):
                text = (ACADEMIC / "references" / filename).read_text(encoding="utf-8")
                self.assertIn(f"references/{filename}", skill)
                self.assertNotIn("```mermaid", text.lower())
                for phrase in phrases:
                    self.assertIn(phrase, text)
        self.assertIn("/skills/academic-writing/references/novel-writing.md", PROMPTS["writing"])
        self.assertNotIn("novel-writing.md", PROMPTS["chat"])
        self.assertIn("literature-reading.md", PROMPTS["writing"])
        for mode in NOVEL_MODES:
            text = novel_mode_directive(mode)
            self.assertIn("/skills/academic-writing/references/novel-writing.md", text)
            self.assertIn(f"/skills/academic-writing/references/novel-mode-{mode}.md", text)
            self.assertIn("覆盖学术腔", text)
            self.assertIn("不主动调用学术文献搜索", text)
            self.assertIn("不要输出 raw mermaid", text)
            self.assertNotIn("```mermaid", text)
        self.assertEqual(novel_mode_directive(""), "")
        self.assertEqual(novel_mode_directive("map"), "")


class IsolatedTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="firefly-novel-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)


class NovelStoreTests(IsolatedTest):
    def test_physical_isolation_wal_close_and_reopen(self):
        with open_novel_store(self.root, "proj-a") as a, open_novel_store(self.root, "proj-b") as b:
            self.assertEqual(a.path, self.root / "writing/proj-a/novel_bible.sqlite")
            self.assertNotEqual(a.path, b.path)
            self.assertEqual(a.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(a.get_story_bible(), {})
            a.upsert_story_bible(title="雾港", premise="寻找失踪的邮差")
            a.upsert_character("hero", name="阿岚")
            self.assertEqual(b.export_state()["characters"], [])
            self.assertEqual(b.search_bible("雾港")["story_bible"], {})
        self.assertIsNone(a.db)
        a.close()
        with open_novel_store(self.root, "proj-a") as a:
            self.assertEqual(a.get_story_bible()["title"], "雾港")
            self.assertEqual(a.list_characters()[0]["name"], "阿岚")
        for project in ("../escape", "a/b", "CON", "", "a.b"):
            with self.subTest(project=project), self.assertRaises(ValueError):
                open_novel_store(self.root, project)

    def test_story_and_character_incremental_merge(self):
        with open_novel_store(self.root, "story") as store:
            bible = store.upsert_story_bible(
                title="雾港", genre="悬疑", pov="第三人称限知", tone_style="克制",
                premise="失踪邮差", world_rules="雾中不能辨认人脸", style_taboos="禁用全知剧透",
            )
            updated = store.upsert_story_bible(title=" ", world_rules="", premise="失踪邮差的来信")
            self.assertEqual(updated["id"], 1)
            self.assertEqual(updated["world_rules"], bible["world_rules"])
            self.assertEqual(updated["title"], "雾港")
            self.assertEqual(store.db.execute("SELECT count(*) FROM story_bible").fetchone()[0], 1)
            char = store.upsert_character(
                "Hero:岚/A-01", name="阿岚", role="邮差", personality="怕水却逞强",
                speech_style="句短，避谈父亲", motivation="找到父亲", current_state="左臂受伤",
                knowledge_boundary="只知父亲失踪，不知他与钟楼的关系",
                relationships={"father": "失踪", "friend": "同伴"},
            )
            updated = store.upsert_character(
                char["char_key"], name="", speech_style=" ", knowledge_boundary=None,
                current_state="", relationships={"friend": "已决裂", "father": ""},
            )
            for field in ("id", "created_at", "name", "speech_style", "knowledge_boundary", "current_state"):
                self.assertEqual(updated[field], char[field])
            self.assertEqual(updated["relationships"], {"father": "失踪", "friend": "已决裂"})
            self.assertEqual(len(store.list_characters()), 1)
            self.assertTrue(store.delete_character(char["char_key"]))
            self.assertFalse(store.delete_character(char["char_key"]))
            self.assertEqual(store.search_bible("左臂受伤")["characters"], [])

    def test_plot_lifecycle_filters_and_unresolved_statistics(self):
        with open_novel_store(self.root, "story") as store:
            thread = store.upsert_plot_thread(title="缺齿钥匙", setup_chapter="ch01", detail="钟楼入口")
            tid = thread["id"]
            self.assertEqual((thread["thread_type"], thread["status"]), ("foreshadowing", "open"))
            store.upsert_plot_thread(title="阿岚学会信任", thread_type="arc")
            store.upsert_plot_thread(title="旧历十七日", thread_type="timeline")
            self.assertEqual(store.export_state()["stats"]["open_foreshadowing"], 1)
            self.assertEqual(store.set_plot_thread_status(tid, "progressed")["status"], "progressed")
            self.assertEqual(store.export_state()["stats"]["open_foreshadowing"], 1)
            updated = store.upsert_plot_thread(thread_id=tid, payoff_chapter="ch08")
            self.assertEqual(updated["status"], "progressed")
            self.assertEqual(updated["setup_chapter"], "ch01")
            self.assertEqual(updated["detail"], "钟楼入口")
            self.assertEqual(len(store.list_plot_threads(thread_type="foreshadowing", status="progressed")), 1)
            self.assertEqual(store.set_plot_thread_status(tid, "resolved")["status"], "resolved")
            self.assertEqual(store.export_state()["stats"]["open_foreshadowing"], 0)
            self.assertEqual(store.search_bible("resolved", kind="plot_threads")["plot_threads"][0]["id"], tid)
            self.assertEqual(store.search_bible("progressed", kind="plot_threads")["plot_threads"], [])
            self.assertIsNone(store.set_plot_thread_status(9999, "open"))
            self.assertTrue(store.delete_plot_thread(tid))
            self.assertFalse(store.delete_plot_thread(tid))
            self.assertEqual(store.search_bible("缺齿钥匙")["plot_threads"], [])
            self.assertEqual(store.export_state()["stats"]["threads"], 2)

    def test_chapter_merge_order_status_and_delete(self):
        with open_novel_store(self.root, "story") as store:
            later = store.upsert_chapter_card("Ch:二/02", title="钟楼", order_index=2, status="drafted",
                                              beats=[{"action": "夺回信件", "knowledge": "得知父亲在城里"}],
                                              summary="拿回信件", hook="钟楼响了", pov_character="阿岚",
                                              goal_conflict="送信与隐瞒", doc_path="/documents/ch02.md")
            store.upsert_chapter_card("Ch:一/01", title="雾港", order_index=1)
            updated = store.upsert_chapter_card(later["chapter_key"], summary="", beats=[], status="polished")
            for field in ("title", "order_index", "beats", "summary", "hook", "pov_character", "doc_path"):
                self.assertEqual(updated[field], later[field])
            self.assertEqual(updated["status"], "polished")
            self.assertEqual([x["chapter_key"] for x in store.list_chapter_cards()], ["Ch:一/01", "Ch:二/02"])
            store.upsert_chapter_card(later["chapter_key"], order_index=0)
            self.assertEqual(store.list_chapter_cards()[0]["chapter_key"], later["chapter_key"])
            self.assertEqual(store.export_state()["stats"]["chapters"], 2)
            self.assertTrue(store.delete_chapter_card(later["chapter_key"]))
            self.assertFalse(store.delete_chapter_card(later["chapter_key"]))
            self.assertEqual(store.search_bible("夺回信件")["chapter_cards"], [])

    def test_chinese_fts_safe_or_queries_verbatim_keys_and_reindex(self):
        with open_novel_store(self.root, "story") as store:
            key = 'Hero:Li/A-01"中文'
            store.upsert_story_bible(world_rules="黑雾中不能辨认陌生人的脸")
            store.upsert_character(key, name="小李", knowledge_boundary="知道钟楼密道但不知道钥匙下落",
                                   speech_style="obsoletevoice")
            thread = store.upsert_plot_thread(title="密道中的铜钥匙")
            store.upsert_chapter_card("Chapter:2/A", title="钟楼", summary="进入地下密道")
            for query in ("钟楼密道", '钟楼密道: "???missing" (x) * - NEAR', "不存在的词 钟楼密道"):
                self.assertEqual(store.search_bible(query)["characters"][0]["char_key"], key)
            self.assertEqual(store.search_bible("铜钥匙", kind="plot_thread")["plot_threads"][0]["id"], thread["id"])
            self.assertTrue(store.search_bible("陌生人的脸")["story_bible"])
            self.assertTrue(store.search_bible("地下密道", kind="chapter_cards")["chapter_cards"])
            for query in ('" : * - ()', '"; DROP TABLE characters; --', "x' OR 1=1"):
                store.search_bible(query)
            self.assertEqual(len(store.list_characters()), 1)
            self.assertFalse(any(store.search_bible('":*()').values()))
            store.upsert_character(key, speech_style="newvoice")
            self.assertEqual(store.search_bible("obsoletevoice")["characters"], [])
            self.assertEqual(store.search_bible("newvoice")["characters"][0]["char_key"], key)
            indexed = store.db.execute("SELECT item_key FROM novel_fts WHERE kind='characters'").fetchall()
            self.assertEqual([row[0] for row in indexed], [key])
            self.assertEqual(len(store.search_bible("", kind="characters", limit=1)["characters"]), 1)
            self.assertEqual(store.search_bible("", kind="characters")["plot_threads"], [])
            self.assertEqual(store.search_bible("", limit=100)["chapter_cards"][0]["title"], "钟楼")

    def test_validation_and_atomic_index_updates(self):
        with open_novel_store(self.root, "story") as store:
            invalid = [
                lambda: store.upsert_character(""),
                lambda: store.upsert_character("a"),
                lambda: store.upsert_character("a", name="甲", relationships="乙"),
                lambda: store.upsert_story_bible(title=[]),
                lambda: store.upsert_plot_thread(title="a", thread_type="bad"),
                lambda: store.upsert_plot_thread(title="a", status="bad"),
                lambda: store.upsert_plot_thread(thread_id=999, title="a"),
                lambda: store.set_plot_thread_status(1, ""),
                lambda: store.set_plot_thread_status(-1, "open"),
                lambda: store.upsert_chapter_card("a"),
                lambda: store.upsert_chapter_card("a", title="甲", status="bad"),
                lambda: store.upsert_chapter_card("a", title="甲", beats={}),
                lambda: store.upsert_chapter_card("a", title="甲", order_index=1.5),
                lambda: store.search_bible("a", kind="bad"),
                lambda: store.search_bible("a", limit="bad"),
            ]
            for operation in invalid:
                with self.subTest(operation=operation), self.assertRaises(ValueError):
                    operation()
            store.upsert_character("a", name="甲", speech_style="originalvoice")
            with patch("fireflyccw.writing.novel_store.tokenize_for_fts", side_effect=ValueError("index failed")):
                with self.assertRaises(ValueError):
                    store.upsert_character("a", speech_style="replacement")
            self.assertEqual(store.list_characters()[0]["speech_style"], "originalvoice")
            self.assertEqual(len(store.search_bible("originalvoice")["characters"]), 1)

    def test_store_limits_keys_strings_lists_and_json_payloads(self):
        with open_novel_store(self.root, "limits") as store:
            with self.assertRaises(ValueError):
                store.upsert_character("x" * 201, name="name")
            with self.assertRaises(ValueError):
                store.upsert_character("key", name="x" * (MAX_TEXT_LENGTH + 1))
            with self.assertRaises(ValueError):
                store.upsert_chapter_card("chapter", title="title", beats=list(range(MAX_LIST_ITEMS + 1)))
            with self.assertRaises(ValueError):
                store.upsert_character(
                    "json", name="name",
                    relationships={str(index): "x" * 600 for index in range(MAX_LIST_ITEMS)},
                )


class NovelToolTests(IsolatedTest):
    def test_five_tools_incremental_calls_notifications_and_error_results(self):
        events = []
        tools = {t.name: t for t in novel_tools(self.root, "story", on_change=events.append)}
        self.assertEqual(set(tools), SAVE_TOOLS | {"query_novel_bible"})
        for name, payload in [
            ("save_story_bible", {"title": "雾港", "world_rules": "看不到脸"}),
            ("save_character", {"char_key": "a", "name": "阿岚", "knowledge_boundary": "不知道秘密", "speech_style": "短句"}),
            ("save_plot_thread", {"title": "铜钥匙"}),
            ("save_chapter_card", {"chapter_key": "ch01", "title": "来信"}),
        ]:
            with self.subTest(name=name):
                self.assertTrue(tools[name].invoke(payload)["ok"])
        self.assertEqual(events, ["novel"] * 4)
        merged = tools["save_character"].invoke({"char_key": "a", "current_state": "受伤"})["character"]
        self.assertEqual(merged["knowledge_boundary"], "不知道秘密")
        self.assertEqual(merged["speech_style"], "短句")
        result = tools["query_novel_bible"].invoke({"query": "秘密"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["characters"][0]["name"], "阿岚")
        self.assertEqual(events, ["novel"] * 5)
        # Each call must release its connection, including failures.
        stores = []

        def factory(*args):
            store = open_novel_store(*args)
            stores.append(store)
            return store

        with patch("fireflyccw.writing.novel_tools.open_novel_store", side_effect=factory):
            self.assertTrue(tools["query_novel_bible"].invoke({})["ok"])
            with self.assertLogs("fireflyccw.writing.novel_tools", level="ERROR"):
                bad = tools["save_plot_thread"].invoke({"title": "x", "status": "invalid"})
            self.assertFalse(bad["ok"])
            self.assertIn("error", bad)
        self.assertTrue(all(s.db is None for s in stores))
        self.assertFalse(tools["save_character"].invoke({})["ok"])
        self.assertFalse(tools["save_chapter_card"].invoke({"chapter_key": "x", "beats": "invalid"})["ok"])
        self.assertEqual(events, ["novel"] * 5)

    def test_runtime_mounts_tools_and_skills_only_in_writing(self):
        settings = LiteratureSettings(self.root / "literature.json", {})
        self.assertEqual([t.name for t in literature_tools(settings, cache_dir=self.root / "cache")],
                         ["search_literature", "verify_citation", "fetch_paper_fulltext"])
        for mode in ("writing", "chat"):
            with self.subTest(mode=mode), patch("fireflyccw.runtime.create_deep_agent") as create:
                with open_agent(mode, project="story" if mode == "writing" else None,
                                model=OfflineModel(), data_root=self.root,
                                literature_settings=settings, memory_enabled=False):
                    names = {t.name for t in create.call_args.kwargs["tools"]}
                    if mode == "writing":
                        self.assertTrue(SAVE_TOOLS | {"query_novel_bible"} <= names)
                        path = self.root / "writing/story/files/skills/academic-writing/references"
                        self.assertTrue((path / "novel-writing.md").is_file())
                        for novel_mode in NOVEL_MODES:
                            self.assertTrue((path / f"novel-mode-{novel_mode}.md").is_file())
                    else:
                        self.assertFalse(SAVE_TOOLS & names)


class NovelBridgeAndWorkerTests(IsolatedTest):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.owner = ConversationBridge(None, root=self.root)
        self.addCleanup(self.owner.store.close)
        self.addCleanup(self.owner.stop_memory)
        self.owner.switchMode("writing")
        self.owner.newConversation()
        self.cid = self.owner.active["writing"]
        self.pid = self.owner.active_project
        self.bridge = NovelBridge(self.owner)

    def test_slots_project_context_errors_and_crud(self):
        state = json.loads(self.bridge.novelState())
        self.assertEqual(state["project_id"], self.pid)
        self.assertEqual(state["state"]["stats"], {"characters": 0, "open_foreshadowing": 0, "threads": 0, "chapters": 0})
        signals = []
        self.bridge.changed.connect(signals.append)
        for method, payload, field in [
            (self.bridge.saveStoryBible, {"title": "雾港"}, "story_bible"),
            (self.bridge.saveCharacter, {"char_key": "a", "name": "阿岚"}, "character"),
            (self.bridge.savePlotThread, {"title": "铜钥匙"}, "plot_thread"),
            (self.bridge.saveChapterCard, {"chapter_key": "one", "title": "来信"}, "chapter_card"),
        ]:
            result = json.loads(method(json.dumps(payload)))
            self.assertTrue(result["ok"], result)
            self.assertIn(field, result)
        self.assertEqual(signals, ["novel"] * 4)
        tid = json.loads(self.bridge.novelState())["state"]["plot_threads"][0]["id"]
        self.assertEqual(json.loads(self.bridge.setPlotThreadStatus(tid, "resolved"))["plot_thread"]["status"], "resolved")
        for method, key in [(self.bridge.deleteCharacter, "a"), (self.bridge.deletePlotThread, tid),
                            (self.bridge.deleteChapterCard, "one")]:
            self.assertTrue(json.loads(method(key))["deleted"])
            self.assertFalse(json.loads(method(key))["deleted"])
        for payload in ("{", "[]", "null", '{"unexpected":1}', '{"char_key":"a"}'):
            self.assertFalse(json.loads(self.bridge.saveCharacter(payload))["ok"])
        self.assertFalse(json.loads(self.bridge.setPlotThreadStatus(tid, "invalid"))["ok"])
        project = self.owner.store.create_project(name="另一个项目")
        self.owner.newProjectConversation(project["id"])
        self.assertEqual(json.loads(self.bridge.novelState())["state"]["story_bible"], {})
        self.owner.switchMode("chat")
        self.assertIsNone(json.loads(self.bridge.novelState())["state"])
        self.assertFalse(json.loads(self.bridge.saveStoryBible('{"title":"x"}'))["ok"])

    def test_worker_notifications_are_queued_on_main_thread_and_deleted_objects_are_safe(self):
        emitted, errors = [], []
        main_thread = threading.get_ident()
        self.bridge.changed.connect(lambda kind: emitted.append((kind, threading.get_ident())))

        def notify():
            try:
                self.bridge._notify_from_worker("novel")
                self.bridge.notify_updated("novel")
            except Exception as error:
                errors.append(error)

        worker = threading.Thread(target=notify)
        worker.start()
        worker.join()
        self.assertEqual(errors, [])
        self.assertEqual(emitted, [])
        QCoreApplication.processEvents()
        self.assertEqual(emitted, [("novel", main_thread)] * 2)
        delete(self.bridge)
        self.bridge._notify_from_worker("novel")
        self.bridge.notify_updated()
        QCoreApplication.processEvents()
        self.assertEqual(len(emitted), 2)

    def test_old_task_does_not_lock_new_writing_requests(self):
        self.owner.store.save_workflow(self.cid, {"track": "novel", "novel": "outline", "reading": "figure"})
        self.owner.newConversation()
        self.owner.selectConversation(self.cid)
        workflow = self.owner._request_workflow()
        self.assertEqual(workflow["writing_track"], "novel")
        self.assertEqual((workflow["novel_mode"], workflow["reading_mode"]), ("", ""))
        self.owner.newProjectConversation(self.pid)
        self.assertEqual(self.owner.writing_track, "novel")
        self.owner.newConversation()
        self.assertEqual(self.owner.writing_track, "novel")
        self.owner.switchMode("chat")
        self.owner.newProjectConversation(self.pid)
        self.assertEqual(self.owner.writing_track, "novel")
        self.owner.setWritingTrack("academic")
        self.assertEqual(json.loads(self.owner.store.get(self.owner.active["writing"])["workflow_json"]),
                         {"track": "academic"})
        self.owner.switchMode("chat")
        self.owner.newProjectConversation(self.pid)
        self.assertEqual(self.owner.writing_track, "academic")

    def test_track_setters_publish_and_release_previous_task(self):
        published = []
        self.owner.changed.connect(published.append)
        self.assertEqual(self.owner.payload()["writing_track"], "academic")
        self.assertEqual(self.owner.payload()["novel_mode"], "")
        self.owner.setReadingMode("critique")
        for mode in NOVEL_MODES:
            self.owner.setNovelMode(mode)
            payload = json.loads(published[-1])
            self.assertEqual(payload["novel_mode"], mode)
            self.assertEqual(payload["writing_track"], "novel")
        self.owner.setWritingTrack("academic")
        self.assertEqual(self.owner.reading_mode, "")
        self.assertEqual(self.owner.novel_mode, "")
        self.assertEqual(self.owner.payload()["writing_track"], "academic")
        before = len(published)
        for bad in ("", "invalid", "map"):
            self.owner.setWritingTrack(bad)
            self.owner.setNovelMode(bad)
        self.assertEqual(len(published), before)
        self.owner.setWritingTrack("novel")
        self.assertEqual(self.owner.writing_track, "novel")

    def run_worker(self, *, message="继续写下一章", writing_track="novel", novel_mode="draft",
                   reading_mode="map", compose=False, conversation=None, tool_names=()):
        captured = {}

        class FakeAgent:
            def stream(self, payload, config, stream_mode=None):
                captured["content"] = payload["messages"][0].content
                for index, name in enumerate(tool_names):
                    call_id = str(index)
                    yield "updates", {"model": {"messages": [AIMessage(
                        id=f"model-{index}", content="", tool_calls=[{"id": call_id, "name": name, "args": {}}],
                    )]}}
                    yield "updates", {"tools": {"messages": [
                        ToolMessage(content='{"ok":true}', tool_call_id=call_id),
                    ]}}
                yield "updates", {"model": {"messages": [AIMessage(content="正文")]}}

        @contextmanager
        def agent(*args, **kwargs):
            captured["track"] = kwargs["writing_track"]
            yield FakeAgent(), {}

        message_id = self.owner.store.submit(self.cid, message)
        worker = RequestWorker(
            conversation or self.owner.store.get(self.cid), message, object(), self.root, None,
            message_id=message_id, attachments=[], writing_track=writing_track,
            novel_mode=novel_mode, reading_mode=reading_mode, compose=compose,
        )
        events = []
        worker.novelUpdated.connect(events.append)
        with patch("fireflyccw.conversation.window.open_agent", agent):
            _, error = worker._request("")
        self.assertEqual(error, "")
        self.assertEqual(self.owner.store.messages(self.cid)[-1]["content"], message)
        self.assertEqual(worker.message, message)
        if worker.conversation["mode"] == "writing":
            self.assertEqual(captured["track"], writing_track)
        return captured["content"], events

    def test_request_injection_all_modes_and_academic_switch_without_polluting_messages(self):
        for mode in NOVEL_MODES:
            self.owner.setNovelMode(mode)
            content, _ = self.run_worker(writing_track=self.owner.writing_track, novel_mode=self.owner.novel_mode)
            self.assertEqual(content, "继续写下一章" + novel_mode_directive(mode))
            self.assertNotIn("reading-mode-map.md", content)
        self.owner.setWritingTrack("academic")
        content, _ = self.run_worker(writing_track=self.owner.writing_track)
        self.assertEqual(content, "继续写下一章" + reading_mode_directive("map"))
        self.assertNotIn("novel-writing.md", content)
        for overrides in (
            {"writing_track": "academic", "reading_mode": ""},
            {"compose": True},
            {"conversation": {"id": "chat", "mode": "chat"}},
        ):
            content, _ = self.run_worker(**overrides)
            self.assertEqual(content, "继续写下一章")

    def test_multimodal_content_and_completed_tool_notifications(self):
        blocks = [{"type": "text", "text": "继续写下一章"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]
        with patch("fireflyccw.conversation.window.message_content", return_value=list(blocks)):
            content, events = self.run_worker(tool_names=sorted(SAVE_TOOLS))
        self.assertEqual(content[:2], blocks)
        self.assertEqual(content[-1], {"type": "text", "text": novel_mode_directive("draft")})
        self.assertEqual(events, ["novel"])
        for name in SAVE_TOOLS:
            _, events = self.run_worker(tool_names=[name])
            self.assertEqual(events, ["novel"])
        _, events = self.run_worker(tool_names=["query_novel_bible", "save_domain_map"])
        self.assertEqual(events, [])

    def test_start_request_passes_selected_track_and_forwards_notification(self):
        self.owner.setNovelMode("outline")
        message_id = self.owner.store.submit(self.cid, "推演")
        forwarded = []
        self.owner.novelUpdated.connect(forwarded.append)
        with patch.object(RequestWorker, "start"):
            self.owner.start_request(self.cid, message_id, "推演", OfflineModel())
        worker = self.owner.worker
        self.assertEqual(worker.writing_track, "novel")
        self.assertEqual(worker.novel_mode, "outline")
        worker.novelUpdated.emit("novel")
        QCoreApplication.processEvents()
        self.assertEqual(forwarded, ["novel"])
        self.owner.setWritingTrack("academic")
        self.assertEqual(self.owner.payload()["running_writing_track"], "novel")
        self.assertTrue(self.owner.sendDuringRun(self.cid, "核对图表并修改结果段", True))
        queued = self.owner._runs[self.cid].queued_followups
        self.assertEqual(queued[0]["workflow"]["writing_track"], "academic")


class NovelUIContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.web = ROOT / "src/fireflyccw/conversation/web"
        cls.html = (cls.web / "index.html").read_text(encoding="utf-8")
        cls.page = Page(cls.html)
        cls.ids = {attrs["id"]: (tag, attrs, parents)
                   for tag, attrs, parents in cls.page.elements if "id" in attrs}

    def test_assets_csp_unique_ids_modes_and_sidebar(self):
        counts = Counter(attrs["id"] for _, attrs, _ in self.page.elements if "id" in attrs)
        self.assertTrue(all(count == 1 for count in counts.values()))
        for tag, attrs, _ in self.page.elements:
            self.assertNotIn("style", attrs)
            self.assertFalse(any(key.startswith("on") for key in attrs))
            self.assertNotEqual(tag, "style")
            if tag == "script":
                self.assertTrue(attrs.get("src"))
                self.assertFalse(attrs["src"].startswith(("http:", "https:", "//")))
        policies = [a["content"] for t, a, _ in self.page.elements
                    if t == "meta" and a.get("http-equiv") == "Content-Security-Policy"]
        self.assertEqual(policies, ["default-src 'self' qrc:; script-src 'self' qrc:; "
                                    "style-src 'self'; img-src 'self' data:; connect-src 'none'"])
        self.assertIn(('link', 'novel.css'), [(t, a.get("href")) for t, a, _ in self.page.elements])
        scripts = [a["src"] for t, a, _ in self.page.elements if t == "script"]
        self.assertLess(scripts.index("novel.js"), scripts.index("app.js"))
        for group, attribute, expected in [
            ("writing-track-switch", "data-writing-track", ["academic", "novel"]),
        ]:
            controls = [(a, parents) for _, a, parents in self.page.elements if attribute in a]
            self.assertEqual([a[attribute] for a, _ in controls], expected)
            self.assertEqual(self.ids[group][1]["role"], "radiogroup")
            for index, (attrs, parents) in enumerate(controls):
                self.assertIn(group, [a.get("id") for _, a in parents])
                self.assertEqual(attrs["role"], "radio")
                self.assertEqual(attrs["aria-checked"], str(index == 0).lower())
                self.assertEqual(attrs["tabindex"], "0" if index == 0 else "-1")
        self.assertNotIn("novel-mode-group", self.ids)
        self.assertNotIn("academic-mode-group", self.ids)
        for key in ("explorer-toggle", "writing-reading-toggle", "writing-novel-toggle",
                    "writing-memory-toggle", "review-open"):
            self.assertIn("writing-rail", [a.get("id") for _, a in self.ids[key][2]])
            self.assertIn("hidden", self.ids[key][1])
            self.assertEqual(self.ids[key][1]["aria-expanded"], "false")
        self.assertIn("writing-sidebar-body", [a.get("class") for _, a in self.ids["writing-novel-panel"][2]])
        self.assertIn("hidden", self.ids["writing-novel-close"][1])
        self.assertEqual(self.ids["writing-novel-status"][1]["role"], "status")
        js = (self.web / "novel.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn(".onclick", js)
        css = (self.web / "novel.css").read_text(encoding="utf-8")
        self.assertIn(".writing-right-sidebar #writing-novel-close { display: none; }", css)
        self.assertIn(".writing-rail-tabs > button[hidden] { display: none; }", css)
        self.assertNotIn("@import", css)
        app = (self.web / "app.js").read_text(encoding="utf-8")
        self.assertIn("window.FireflyNovel?.init(channel.objects.novel, bridge)", app)
        self.assertIn("window.FireflyNovel?.context(state)", app.split("function render(raw)", 1)[1])

    @unittest.skipUnless(shutil.which("node"), "Node is needed for the browser-free DOM check")
    def test_four_panels_modes_crud_forms_empty_and_stale_callbacks(self):
        # Reconstruct real parentage, including unnamed details and form controls.
        positions = {id(attrs): index for index, (_, attrs, _) in enumerate(self.page.elements)}
        markup = [(tag, attrs, positions[id(parents[-1][1])] if parents else None)
                  for tag, attrs, parents in self.page.elements]
        script = "const markup = " + json.dumps(markup, ensure_ascii=False) + ";\n" + r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
let focused, inputEvents = 0;
class Element {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attributes = {...attrs}; this.children = []; this._text = "";
    this.hidden = "hidden" in attrs; this.disabled = false; this.open = false;
    this.value = attrs.value || ""; this.type = attrs.type || ""; this.name = attrs.name || "";
    this.className = attrs.class || ""; this.listeners = {}; this.dataset = {};
    for (const [key, value] of Object.entries(attrs)) if (key.startsWith("data-"))
      this.dataset[key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = value;
    this.classList = {
      contains: name => this.className.split(/\s+/).includes(name),
      add: name => { if (!this.classList.contains(name)) this.className += ` ${name}`; },
      remove: name => { this.className = this.className.split(/\s+/).filter(x => x !== name).join(" "); },
      toggle: (name, force) => {
        const active = force === undefined ? !this.classList.contains(name) : force;
        active ? this.classList.add(name) : this.classList.remove(name); return active;
      }
    };
  }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(""); }
  set textContent(value) { this._text = String(value ?? ""); this.children = []; }
  set innerHTML(_) { throw Error("HTML injection forbidden"); }
  get elements() { return Object.fromEntries(this.querySelectorAll("[name]").map(el => [el.name, el])); }
  append(...children) { children.forEach(c => { c.parentElement = this; this.children.push(c); }); }
  replaceChildren(...children) { this.textContent = ""; this.append(...children); }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  addEventListener(name, handler) { (this.listeners[name] ||= []).push(handler); }
  dispatchEvent(event) {
    event.target ||= this;
    (this.listeners[event.type] || []).forEach(fn => fn(event));
    this[`on${event.type}`]?.(event);
  }
  click() { if (!this.disabled) this.dispatchEvent({type: "click"}); }
  focus() { focused = this; }
  reset() { Object.values(this.elements).forEach(el => el.value = el.attributes.value || (el.tag === "select" ? el.children[0]?.value || "" : "")); }
  closest(selector) { for (let el = this; el; el = el.parentElement) if (matches(el, selector)) return el; return null; }
  querySelectorAll(selector) {
    return this.children.flatMap(c => [...(matches(c, selector) ? [c] : []), ...c.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}
function matches(el, selector) {
  if (selector.startsWith(".")) return el.classList.contains(selector.slice(1));
  const attr = selector.match(/^(\w+)?\[([^=\]]+)(?:="([^"]*)")?\]$/);
  if (attr) return (!attr[1] || el.tag === attr[1]) && attr[2] in el.attributes
    && (attr[3] === undefined || el.attributes[attr[2]] === attr[3]);
  return el.tag === selector;
}
const initial = [], ids = {};
for (const [tag, attrs, parent] of markup) {
  const el = new Element(tag, attrs);
  if (attrs.id) ids[attrs.id] = el;
  if (parent !== null) initial[parent].append(el);
  initial.push(el);
}
initial.filter(el => el.tag === "form").forEach(el => el.reset());
const $ = id => ids[id] || null;
const document = {
  body: initial.find(el => el.tag === "body"), getElementById: $,
  createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag),
  querySelectorAll: selector => initial.filter(el => matches(el, selector)),
  querySelector: selector => initial.find(el => matches(el, selector)) || null,
};
const window = {addEventListener() {}}, calls = [], reads = [], modes = [], tracks = [];
let state = {mode: "writing", active_project: "one", reading_mode: "critique", writing_track: "academic",
  novel_mode: "draft", workspace: {custom: false}};
const bridge = {setReadingMode() {}, setWritingTrack: value => tracks.push(value), setNovelMode: value => modes.push(value)};
const sandbox = {document, window, $, bridge, state, clearTimeout, setTimeout,
  Event: class {constructor(type) { this.type = type; }},
  FormData: class {constructor(form) { this.values = Object.entries(form.elements).map(([name, el]) => [name, el.value]); }
    [Symbol.iterator]() { return this.values[Symbol.iterator](); }}
};
vm.createContext(sandbox);
for (const file of ["workspace.js", "memory.js", "reading.js", "novel.js"])
  vm.runInContext(fs.readFileSync(`${process.argv[2]}/${file}`, "utf8"), sandbox);
const app = fs.readFileSync(`${process.argv[2]}/app.js`, "utf8");
vm.runInContext(app.slice(app.indexOf("function renderReadingMode()"), app.indexOf("function render(raw)")), sandbox);
sandbox.bindReadingModes();
$("input").addEventListener("input", () => inputEvents++);
let changed, deferMutation = false, mutationCallback, failMutation = false;
const novel = {changed: {connect: cb => changed = cb}, novelState: cb => reads.push(cb)};
for (const [method, field] of [["saveCharacter", "character"], ["savePlotThread", "plot_thread"],
  ["setPlotThreadStatus", "plot_thread"], ["saveChapterCard", "chapter_card"], ["saveStoryBible", "story_bible"],
  ["deleteCharacter", "deleted"], ["deletePlotThread", "deleted"], ["deleteChapterCard", "deleted"]]) {
  novel[method] = (...args) => {
    const cb = args.pop(); calls.push([method, ...args]);
    if (deferMutation) { mutationCallback = cb; return; }
    cb(JSON.stringify(failMutation ? {ok: false, error: "保存失败"} : {ok: true, project_id: state.active_project, [field]: field === "deleted" ? true : {}}));
  };
}
window.workspaceUI.bind(bridge, null);
window.FireflyMemory.init({changed: {connect() {}}, writingState: cb => cb(JSON.stringify({
  ok: true, project_id: state.active_project, state: {charter: {}, open_gaps: []}, history: []
}))}, bridge);
window.FireflyReading.init({changed: {connect() {}}, readingState: cb => cb(JSON.stringify({
  ok: true, project_id: state.active_project, state: {paper_notes: [], domain_maps: []}
}))}, bridge);
const api = window.FireflyNovel, pane = window.FireflyWritingPane;
api.init(novel, bridge);
function context(next) {
  state = next; sandbox.state = next; document.body.dataset.appMode = next.mode;
  window.workspaceUI.context(next); window.FireflyMemory.context(next);
  window.FireflyReading.context(next); api.context(next); sandbox.renderReadingMode();
}
const attack = '<img src=x onerror="alert(1)">';
const data = {ok: true, project_id: "one", project_name: attack, state: {
  characters: [{char_key: "a", name: attack, role: "主角", personality: "沉默", speech_style: "短句",
    current_state: "受伤", knowledge_boundary: "不知道钥匙下落"}],
  plot_threads: [{id: 3, thread_type: "foreshadowing", title: "铜钥匙", status: "open", setup_chapter: "一", payoff_chapter: "三", detail: attack}],
  chapter_cards: [{chapter_key: "ch01", order_index: 1, title: "雾港", pov_character: "阿岚",
    status: "planned", goal_conflict: "送信与隐瞒", hook: "钟楼响了"}],
  story_bible: {title: "雾港", genre: "悬疑", pov: "第三人称", tone_style: "克制", premise: attack,
    world_rules: "黑雾中看不到脸", style_taboos: "禁止读心"}
}};
const blank = {ok: true, project_id: "one", project_name: "空项目",
  state: {characters: [], plot_threads: [], chapter_cards: [], story_bible: {}}};
const reply = value => { while (reads.length) reads.shift()(JSON.stringify(value)); };
const findButton = (root, text) => root.querySelectorAll("button").find(el => el.textContent === text);
const card = kind => $(`writing-novel-${kind}-list`).querySelector(".novel-card");
const choose = track => document.querySelector(`[data-writing-track="${track}"]`).click();
const panels = ["workspace-explorer", "writing-reading-panel", "writing-novel-panel", "writing-memory-panel"];
const toggles = ["explorer-toggle", "writing-reading-toggle", "writing-novel-toggle", "writing-memory-toggle"];
const opens = [() => window.workspaceUI.setOpen(true, true), () => window.FireflyReading.setReadingOpen(true),
  () => api.setNovelOpen(true), () => window.FireflyMemory.setWritingOpen(true)];
function only(index) {
  panels.forEach((id, i) => assert.equal($(id).hidden, i !== index, id));
  toggles.forEach((id, i) => {
    assert.equal($(id).attributes["aria-expanded"], String(i === index), id);
    assert.equal($(id).classList.contains("active"), i === index, id);
  });
  assert.equal($("writing-right-sidebar").hidden, index < 0);
  assert.equal($("writing-pane-toggle").attributes["aria-expanded"], String(index >= 0));
}
context(state); reply(data); only(-1);
assert.equal($("writing-novel-toggle").hidden, true);
assert.equal($("reading-mode-bar").hidden, false);
assert.ok($("input").placeholder.includes("修改文稿"));
opens[1](); only(1); choose("novel"); reply(data); only(2);
assert.equal(tracks.at(-1), "novel");
assert.equal($("writing-reading-toggle").hidden, true);
assert.equal($("writing-novel-toggle").hidden, false);
assert.ok($("input").placeholder.includes("续写"));
choose("academic"); only(1);
assert.equal($("writing-reading-toggle").hidden, false);
assert.equal($("writing-novel-toggle").hidden, true);
for (const from of [0, 1, 2, 3]) for (const to of [0, 1, 2, 3]) {
  choose(from === 1 ? "academic" : "novel"); opens[from](); reply(data); only(from);
  choose(to === 1 ? "academic" : "novel"); opens[to](); reply(data); only(to);
  pane.close(); only(-1); pane.openLastTab(); reply(data); only(to);
}
choose("academic"); opens[1](); pane.close(); choose("novel"); only(-1); pane.openLastTab(); reply(data); only(2);
pane.close(); choose("academic"); pane.openLastTab(); only(1);
document.querySelector('[data-writing-track="academic"]').dispatchEvent({type: "keydown", key: "ArrowRight", preventDefault() {}});
assert.equal(focused.dataset.writingTrack, "novel");
assert.equal(state.writing_track, "novel");
assert.ok($("input").placeholder.includes("续写"));
assert.equal(document.querySelectorAll("[data-writing-track]").filter(el => el.attributes["aria-checked"] === "true").length, 1);
document.querySelector('[data-writing-track="novel"]').dispatchEvent({type: "keydown", key: "Home", preventDefault() {}});
assert.equal(state.writing_track, "academic"); assert.equal(state.reading_mode, "critique");
choose("novel"); reply(data);
assert.equal($("writing-novel-project").textContent, attack);
assert.equal(card("character").querySelector("h3").textContent, attack);
assert.equal(card("character").querySelectorAll("img").length, 0);
for (const text of ["主角", "沉默", "短句", "受伤", "不知道钥匙下落"]) assert.ok(card("character").textContent.includes(text));
assert.ok(card("character").querySelector(".novel-knowledge"));
assert.equal($("writing-novel-badge").textContent, "3");
findButton(card("character"), "写TA戏份").click();
assert.equal(modes.length, 0); assert.equal(focused, $("input"));
assert.ok($("input").value.includes("char_key: a")); assert.ok($("input").value.includes("不知道钥匙下落"));
findButton(card("chapter"), "按纲续写").click();
assert.ok($("input").value.includes("chapter_key: ch01")); assert.ok($("input").value.includes("钟楼响了"));
assert.equal(inputEvents, 2);
document.querySelector('[data-novel-tab="plot"]').click();
assert.equal($("writing-novel-characters").hidden, true); assert.equal($("writing-novel-plot").hidden, false);
for (const [status, label, next] of [["open", "推进", "progressed"], ["progressed", "标记回收", "resolved"], ["resolved", "重开", "open"]]) {
  api.refresh(); reply({...data, state: {...data.state, plot_threads: [{...data.state.plot_threads[0], status}]}});
  assert.equal(card("thread").classList.contains("novel-unresolved"), status !== "resolved");
  findButton(card("thread"), label).click();
  assert.deepEqual(calls.at(-1), ["setPlotThreadStatus", 3, next]); reply(data);
}
const submit = form => form.dispatchEvent({type: "submit", preventDefault() {}});
for (const [kind, method, values] of [
  ["char", "saveCharacter", {char_key: "b", name: "乙", knowledge_boundary: "不知道秘密"}],
  ["thread", "savePlotThread", {title: "新线索", thread_type: "timeline", detail: attack}],
  ["chapter", "saveChapterCard", {chapter_key: "ch02", title: "来信", order_index: "2", status: "planned"}],
]) {
  const form = $(`writing-novel-${kind}-form`);
  form.closest("details").open = true;
  Object.entries(values).forEach(([key, value]) => form.elements[key].value = value);
  submit(form);
  assert.equal(calls.at(-1)[0], method);
  const payload = JSON.parse(calls.at(-1)[1]);
  for (const [key, value] of Object.entries(values)) assert.equal(payload[key], key === "order_index" ? 2 : value);
  assert.equal(form.closest("details").open, false); reply(data);
}
document.querySelector('[data-novel-tab="plot"]').dispatchEvent({type: "keydown", key: "End", preventDefault() {}});
assert.equal(focused.dataset.novelTab, "bible"); assert.equal($("writing-novel-bible").hidden, false);
const bibleForm = $("writing-novel-bible-form");
$("writing-novel-bible-edit").click();
assert.equal(bibleForm.hidden, false); assert.equal(bibleForm.elements.premise.value, attack);
bibleForm.elements.genre.value = "奇幻"; changed("novel"); reply(data);
assert.equal(bibleForm.elements.genre.value, "奇幻"); // Refresh must not overwrite unsaved edits.
submit(bibleForm); assert.equal(calls.at(-1)[0], "saveStoryBible");
assert.equal(JSON.parse(calls.at(-1)[1]).genre, "奇幻"); assert.equal(bibleForm.hidden, true); reply(data);
$("writing-novel-bible-edit").click(); bibleForm.elements.genre.value = "未保存";
$("writing-novel-bible-cancel").click(); $("writing-novel-bible-edit").click();
assert.equal(bibleForm.elements.genre.value, "悬疑");
failMutation = true; submit(bibleForm);
assert.equal(bibleForm.hidden, false); assert.equal($("writing-novel-status").textContent, "保存失败");
assert.equal(bibleForm.querySelector('button[type="submit"]').disabled, false);
failMutation = false;
for (const [kind, method, key] of [["character", "deleteCharacter", "a"], ["thread", "deletePlotThread", 3], ["chapter", "deleteChapterCard", "ch01"]]) {
  card(kind).querySelector(".novel-delete").click();
  assert.deepEqual(calls.at(-1), [method, key]); reply(data);
}
api.refresh(); reply(blank);
for (const kind of ["character", "thread", "chapter"]) assert.equal(card(kind), null);
assert.equal($("writing-novel-badge").hidden, true); assert.equal($("writing-novel-badge").textContent, "");
assert.equal($("writing-novel-bible-summary").textContent.includes(attack), false);
$("input").value = "保留草稿";
findButton($("writing-novel-character-list"), "建立故事总纲").click();
assert.ok($("input").value.startsWith("保留草稿") && $("input").value.includes("故事总纲"));
findButton($("writing-novel-chapter-list"), "推演第一章大纲").click();
assert.ok($("input").value.includes("推演第一章")); assert.equal(focused, $("input"));
api.refresh(); const older = reads.shift(); api.refresh(); reply(data); older(JSON.stringify(blank));
assert.ok(card("character"));
api.refresh(); const wrongProject = reads.shift();
wrongProject(JSON.stringify({...blank, project_id: "wrong"})); assert.ok(card("character"));
const oldCard = card("character"), oldThread = card("thread");
deferMutation = true;
const advance = findButton(oldThread, "推进"), before = calls.length;
advance.click(); advance.click(); assert.equal(calls.length, before + 1); assert.equal(advance.disabled, true);
const staleMutation = mutationCallback;
$("writing-novel-bible-edit").click();
submit(bibleForm); const staleSave = mutationCallback;
api.refresh(); const staleRead = reads.shift();
context({...state, active_project: "two"});
assert.equal(card("character"), null); assert.equal(bibleForm.hidden, true);
assert.equal(bibleForm.elements.genre.value, "");
assert.equal(bibleForm.querySelector('button[type="submit"]').disabled, false);
reply({...blank, project_id: "two", project_name: "项目乙"});
$("writing-novel-bible-edit").click(); bibleForm.elements.genre.value = "项目乙未保存";
staleRead(JSON.stringify(data)); staleMutation(JSON.stringify({ok: false, error: "旧错误"}));
staleSave(JSON.stringify({ok: true, project_id: "one", story_bible: {}}));
assert.equal($("writing-novel-project").textContent, "项目乙");
assert.equal($("writing-novel-status").textContent, "");
assert.equal(bibleForm.hidden, false); assert.equal(bibleForm.elements.genre.value, "项目乙未保存");
const beforeStale = calls.length, beforeInput = $("input").value;
oldCard.querySelector(".novel-delete").click(); findButton(oldCard, "写TA戏份").click(); advance.click();
assert.equal(calls.length, beforeStale); assert.equal($("input").value, beforeInput);
api.refresh(); reads.shift()("{");
assert.equal($("writing-novel-status").dataset.error, "true");
assert.ok($("writing-novel-status").textContent.includes("无法读取小说数据"));
novel.novelState = () => { throw Error("连接断开"); }; api.refresh();
assert.equal($("writing-novel-status").textContent, "连接断开");
novel.novelState = undefined; api.refresh();
assert.ok($("writing-novel-status").textContent.includes("桥接不可用"));
novel.novelState = cb => reads.push(cb);
api.refresh(); const staleChat = reads.shift();
context({mode: "chat", active_project: null}); staleChat(JSON.stringify(data)); only(-1);
assert.equal($("reading-mode-bar").hidden, true); assert.equal($("writing-pane-toggle").hidden, true);
assert.equal($("input").placeholder, "和流萤说点什么…"); assert.equal(card("character"), null);
toggles.forEach(id => assert.equal($(id).hidden, true));
context({mode: "writing", writing_track: "novel", active_project: null});
assert.equal(reads.length, 0); submit($("writing-novel-char-form"));
assert.equal($("writing-novel-status").textContent, "请先选择写作项目。");
console.log("Novel UI contracts passed");
"""
        result = subprocess.run([shutil.which("node"), "-", str(self.web)], input=script,
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
