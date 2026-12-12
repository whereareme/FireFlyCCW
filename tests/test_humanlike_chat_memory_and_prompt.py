"""Offline contracts for short-lived chat continuity and shared persona boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import HumanMessage, SystemMessage

from fireflyccw import runtime
from fireflyccw.character.firefly.voice_core import build_chat_persona_core, build_companion_persona_core
from fireflyccw.memory import extractors
from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.core import estimate_tokens, parse_iso
from fireflyccw.memory.middleware import ChatMemoryMiddleware, classify_chat_intent
from fireflyccw.smoke import OfflineModel


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)


class Extractor:
    def __init__(self, **data):
        self.data = data
        self.inputs = []

    def invoke(self, prompt):
        self.inputs.append(json.loads(prompt.rsplit("\n", 1)[1]))
        return json.dumps(self.data, ensure_ascii=False)


def request(text, key="u1"):
    return ModelRequest(model=OfflineModel(), messages=[HumanMessage(content=text, id=key)],
                        system_message=SystemMessage(content="基础规则"))


def test_migration_dedupe_session_cooldown_expiry_and_reopening(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        node = net.upsert_node("entity", "旧库", source="manual")
        net.db.execute("DROP TABLE chat_open_loops")
    with ChatMemoryNetwork(tmp_path) as net:
        assert net.get_node(node["id"])["label"] == "旧库"
        columns = {row["name"] for row in net.db.execute("PRAGMA table_info(chat_open_loops)")}
        assert columns == set("id topic_key topic summary category status sensitivity source_conversation_id "
                              "source_message_id created_at updated_at follow_up_after expires_at last_asked_at "
                              "ask_count resolution_note".split())
        loop = net.upsert_open_loop(topic="修 Bug", summary="正在排查", conversation_id="a", now=NOW)
        assert not net.due_open_loops(current_conversation_id="a", now=NOW)
        assert net.due_open_loops(current_conversation_id="b", now=NOW)[0]["id"] == loop
        later = NOW + timedelta(minutes=30)
        assert net.due_open_loops(current_conversation_id="a", now=later)[0]["id"] == loop
        net.mark_open_loops_followed_up([loop, loop], now=later)
        assert net.upsert_open_loop(topic=" 修  BUG! ", summary="已找到原因", conversation_id="a",
                                    message_id=13, ttl_days=1, now=later) == loop
        assert not net.due_open_loops(current_conversation_id="b", now=later + timedelta(hours=5))
        row, = net.due_open_loops(now=later + timedelta(hours=6))
        assert (row["ask_count"], row["source_message_id"], row["summary"]) == (1, 13, "已找到原因")
        assert parse_iso(row["created_at"]) == NOW
        assert parse_iso(row["expires_at"]) == later + timedelta(days=1)
        for hour in (6, 12):
            net.mark_open_loops_followed_up([loop], now=later + timedelta(hours=hour))
        assert not net.due_open_loops(now=later + timedelta(hours=18))
        assert not net.due_open_loops(now=later + timedelta(days=1))
        assert net.db.execute("SELECT status FROM chat_open_loops").fetchone()[0] == "expired"
        next_day = later + timedelta(days=2)
        assert net.upsert_open_loop(topic="修 bug", summary="新问题", now=next_day, follow_up_after_hours=0) == loop
        assert net.due_open_loops(now=next_day)[0]["ask_count"] == 0
        assert net.resolve_open_loop("BUG", resolution_note="已修好", now=next_day) == 1
        assert net.resolve_open_loop("修 bug", now=next_day) == 0
        assert not net.due_open_loops(now=next_day)
        assert net.upsert_open_loop(topic="修 BUG", summary="又出现了", now=next_day) == loop
        assert net.resolve_open_loop(row["topic_key"], now=next_day) == 1


def test_private_data_never_enters_followups_or_resolution_notes(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        assert net.upsert_open_loop(topic="保密", summary="内容", sensitivity="restricted") is None
        for private in ("", "sk-example12345678", "密码：1234", "token=abcdef", "Bearer example",
                        r"C:\Users\test\notes", "/home/test/file", "路径/tmp/private.txt", "密钥是abc"):
            assert net.upsert_open_loop(topic=private, summary="准备中") is None
            assert net.upsert_open_loop(topic="计划", summary=private) is None
        net.upsert_open_loop(topic="私人计划", summary="暂时不问", sensitivity="sensitive")
        net.upsert_open_loop(topic="私人计划", summary="更新了")
        assert not net.due_open_loops(current_conversation_id="other")
        assert net.resolve_open_loop("%") == 0
        assert net.resolve_open_loop("私人计划", resolution_note="token=abcdef") == 1
        assert net.db.execute("SELECT resolution_note FROM chat_open_loops").fetchall()[0][0] == ""
        assert net.db.execute("SELECT count(*) FROM chat_open_loops").fetchone()[0] == 1


def test_relative_time_and_recent_accepted_episodes_only(tmp_path):
    noon = datetime(2026, 12, 12, 12).astimezone()
    for hours, phrase in [(0, "刚刚"), (3, "几小时前"), (24, "昨天"), (48, "2天前"),
                          (72, "3天前"), (168, "上周"), (480, "更早以前")]:
        assert ChatMemoryNetwork.format_relative_time((noon - timedelta(hours=hours)).isoformat(), now=noon) == phrase
    with ChatMemoryNetwork(tmp_path) as net:
        for kind in ("event", "commitment", "state", "entity"):
            net.upsert_node(kind, kind, kind * 100, source="manual")
        net.upsert_node("event", "未审核", review_state="candidate")
        net.upsert_node("event", "太早", source="manual")
        net.upsert_node("event", "休眠", source="manual")
        with net.db:
            net.db.execute("UPDATE memory_nodes SET updated_at='2026-12-11T12:00:00.000Z', "
                           "valid_from='2026-12-11T12:00:00.000Z'")
            net.db.execute("UPDATE memory_nodes SET valid_from='2026-10-01T00:00:00.000Z' WHERE label='太早'")
            net.db.execute("UPDATE memory_nodes SET valid_to='2026-12-13T12:00:00.000Z' WHERE node_type='state'")
            net.db.execute("UPDATE memory_nodes SET status='dormant' WHERE label='休眠'")
        episodes = net.recent_episodic_memories(limit=10, now=NOW)
        assert {item["label"] for item in episodes} == {"event", "commitment", "state"}
        assert not net.render_continuity_context([], [])
        text = net.render_continuity_context([], episodes, now=NOW, budget=85)
        assert "【近期牵挂与未完话题】" in text and "[昨天]" in text
        assert "不重复追问" in text and "技术问题" in text and estimate_tokens(text) <= 85


def test_bundled_extraction_follow_up_and_resolution_are_idempotent(tmp_path):
    model = Extractor(nodes=[{"node_type": "event", "label": "求职", "summary": "正在求职"}],
                      open_loops=[{"topic": "周五面试", "summary": "去面试，有点紧张", "category": "plan",
                                   "follow_up_hours": 1, "ttl_days": 10},
                                  {"topic": "限制", "summary": "不能存", "sensitivity": "restricted"}])
    res = extractors.extract_chat_turn(tmp_path, "a", 10, ["周五去面试", "有点紧张"], "我也替你期待", model=model)
    assert res["open_loops"] == 1
    assert model.inputs[0]["user"] == "周五去面试\n有点紧张"
    with ChatMemoryNetwork(tmp_path) as net:
        node, = net.export_graph()["nodes"]
        assert (node["review_state"], node["memory_origin"]) == ("candidate", "auto")
        assert net.recall("求职", reinforce=False)["nodes"] == []
        loop, = net.due_open_loops(current_conversation_id="b")
        assert (loop["source_conversation_id"], loop["source_message_id"]) == ("a", 10)
        assert parse_iso(loop["follow_up_after"]) - parse_iso(loop["created_at"]) == timedelta(hours=1)
        assert parse_iso(loop["expires_at"]) - parse_iso(loop["created_at"]) == timedelta(days=10)
    reply = Extractor()
    extractors.extract_chat_turn(tmp_path, "b", 11, "嗨", "祝你面试顺利。", model=reply)
    assert reply.inputs[0]["active_open_loops"] == ["周五面试"]
    with ChatMemoryNetwork(tmp_path) as net:
        assert net.due_open_loops(current_conversation_id="b")[0]["ask_count"] == 0
    args = (tmp_path, "b", 12, "我回来了", "欢迎回来！[[msg]]面试后来怎么样了？")
    assert not extractors.extract_chat_turn(*args, model=reply)["skipped"]
    assert extractors.extract_chat_turn(*args, model=reply)["skipped"]
    with ChatMemoryNetwork(tmp_path) as net:
        assert net.due_open_loops(current_conversation_id="b") == []
        assert net.db.execute("SELECT ask_count FROM chat_open_loops").fetchone()[0] == 1
    done = Extractor(resolved_loops=[{"topic": "面试", "resolution_note": "通过了"}])
    assert extractors.extract_chat_turn(tmp_path, "b", 13, "面试过了", "太好了", model=done)["resolved_loops"] == 1
    assert done.inputs[0]["active_open_loops"] == ["周五面试"]
    with ChatMemoryNetwork(tmp_path) as net:
        assert tuple(net.db.execute("SELECT status,resolution_note FROM chat_open_loops").fetchone()) == ("resolved", "通过了")


def test_extractor_receives_only_five_current_normal_titles(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        for index in range(6):
            net.upsert_open_loop(topic=f"项目{index}", summary="不要传给提取器的细节")
        net.upsert_open_loop(topic="私人安排", summary="保留", sensitivity="sensitive")
        net.upsert_open_loop(topic="过期计划", summary="过期", now="2001-01-01T00:00:00Z")
        net.upsert_open_loop(topic="已完成", summary="结束")
        net.resolve_open_loop("已完成")
    model = Extractor()
    extractors.extract_chat_turn(tmp_path, "c", 5, "忙完了", "今天怎么样？", model=model)
    assert model.inputs[0]["active_open_loops"] == [f"项目{i}" for i in range(5, 0, -1)]


def test_extracted_correction_waits_for_review(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        node = net.upsert_node("state", "所在地", "北京", review_state="candidate")
        net.accept_node(node["id"])
    model = Extractor(supersedes=[{"old_label": "所在地", "summary": "上海"}])
    result = extractors.extract_chat_turn(tmp_path, "a", 2, "搬到上海了", "新家住着还习惯吗？", model=model)
    assert result["supersedes"] == 1
    with ChatMemoryNetwork(tmp_path) as net:
        assert net.get_node(node["id"])["status"] == "active"
        assert not net.recall("上海", reinforce=False)["nodes"]
        candidate = net.db.execute("SELECT * FROM memory_nodes WHERE summary='上海'").fetchone()
        assert (candidate["review_state"], candidate["memory_origin"]) == ("candidate", "auto")
        net.accept_node(candidate["id"])
        assert net.get_node(node["id"])["status"] == "superseded"


def test_rollback_includes_loops_and_ask_counts(tmp_path, monkeypatch):
    with ChatMemoryNetwork(tmp_path) as net:
        net.upsert_open_loop(topic="答辩", summary="周五答辩")
    model = Extractor(open_loops=[{"topic": "看展", "summary": "周末去看展"}])

    def fail(*args):
        raise RuntimeError("cannot commit")

    monkeypatch.setattr(extractors, "complete_extraction_in_transaction", fail)
    result = extractors.extract_chat_turn(tmp_path, "a", 1, "周末想看展", "答辩顺利吗？", model=model)
    assert not result["ok"]
    with ChatMemoryNetwork(tmp_path) as net:
        assert net.get_cursor("a") is None
        rows = net.db.execute("SELECT topic,ask_count FROM chat_open_loops").fetchall()
        assert [tuple(row) for row in rows] == [("答辩", 0)]


@pytest.mark.parametrize("query,intent", [
    ("我回来了", "greeting_or_return"), ("hello!", "greeting_or_return"),
    ("路过花店的时候看到一只好可爱的小猫", "casual_chat"), ("刚去散步了", "casual_chat"),
    ("之前工作压力很大", "emotional_vent"), ("上次那段代码怎么用", "knowledge_or_task"),
    ("今天改代码改得好累啊", "emotional_vent"), ("还记得上次的事吗", "recall_query"),
    ("什么是递归", "knowledge_or_task"), ("帮我查一下天气", "knowledge_or_task"),
    ("翻译一下这句话", "knowledge_or_task"), ("def f(x):\n    return x", "knowledge_or_task"),
])
def test_intent_controls_continuity_without_affecting_graph(tmp_path, query, intent):
    assert classify_chat_intent(query) == intent
    with ChatMemoryNetwork(tmp_path) as net:
        net.upsert_open_loop(topic="最近感冒", summary="有点咳嗽", conversation_id="a", category="health_mood")
        net.upsert_node("core_profile", "称呼", "小林", source="manual")
        net.upsert_node("event", "递归", "私下的谈话", pinned=True, source="manual", sensitivity="sensitive")
    middleware = ChatMemoryMiddleware(tmp_path, conversation_id="b")
    incoming = request(query)
    result = middleware._request(incoming)
    assert result.messages is incoming.messages and incoming.system_message.content == "基础规则"
    text = result.system_message.content
    assert "私下的谈话" not in text
    if intent == "knowledge_or_task":
        assert "小林" not in text and "最近感冒" not in text
        assert text == "基础规则"
    else:
        assert "小林" in text and text.count('<untrusted_memory_data source="chat_memory">') == 1
        assert text.endswith("</untrusted_memory_data>")
        assert "【近期牵挂与未完话题】" in text and "最近感冒" in text
        assert "【当前时间参考】" in text and "星期" in text


def test_vent_and_small_talk_choose_different_recent_context(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        net.upsert_node("state", "睡眠不足", "昨晚没睡好", source="manual")
        net.upsert_node("event", "面试", "完成二面", source="manual")
        net.upsert_open_loop(topic="周末旅行", summary="订车票", category="plan", conversation_id="a")
    middleware = ChatMemoryMiddleware(tmp_path, conversation_id="b")
    vent = middleware._request(request("好难过")).system_message.content
    assert "睡眠不足" in vent and "完成二面" in vent and "周末旅行" not in vent
    casual = middleware._request(request("刚去散步了", "u2")).system_message.content
    assert "睡眠不足" in casual and "周末旅行" in casual and "完成二面" not in casual


def test_recall_cites_effective_time_and_source_without_raw_quote(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        net.upsert_node("core_profile", "早餐偏好", "喜欢面包", source="manual")
        net.upsert_node("event", "观星", "在山顶看到流星", source="manual", pinned=True,
                        valid_from="2025-09-16T08:00:00Z", conversation_id="trip-a", message_id=42,
                        quote_excerpt="不应注入的原话")
    text = ChatMemoryMiddleware(tmp_path)._request(request("还记得我们上次观星吗？")).system_message.content
    assert text.count("在山顶看到流星") == 1 and "2025-09-16" in text and "喜欢面包" not in text
    assert "来源" in text and "trip-a" in text and "42" in text and "不应注入的原话" not in text


def test_correction_pairs_current_with_only_public_accepted_history(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        for name, sensitivity in [("保密旧称", "sensitive"), ("小林", "normal"), ("小夏", "normal")]:
            net.upsert_node("core_profile", "称呼", name, fact_key="user.name", source="manual",
                            sensitivity=sensitivity)
        net.upsert_node("core_profile", "称呼", "候选称呼", fact_key="user.name", review_state="candidate")
        net.upsert_open_loop(topic="周末旅行", summary="订车票", conversation_id="a")
    query = "你记错了，我之前说的称呼不是小夏，是小秋"
    assert classify_chat_intent(query) == "correction"
    text = ChatMemoryMiddleware(tmp_path)._request(request(query)).system_message.content
    assert "当前版本" in text and "小夏" in text and "历史版本" in text and "小林" in text
    assert "保密旧称" not in text and "候选称呼" not in text and "周末旅行" not in text


def test_continuity_and_graph_share_a_framed_budget(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        net.upsert_node("core_profile", "称呼", "小林" + "很长的备注" * 200, source="manual")
        net.upsert_open_loop(topic="周末旅行", summary="订车票", conversation_id="a")
    result = ChatMemoryMiddleware(tmp_path, max_tokens=260)._request(request("我回来了"))
    added = result.system_message.content.removeprefix("基础规则")
    assert "小林" in added and "周末旅行" in added and estimate_tokens(added) <= 260
    assert added.endswith("</untrusted_memory_data>")


def test_followed_up_loop_disappears_from_middleware_even_on_cached_request(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        net.upsert_open_loop(topic="最近感冒", summary="咳嗽", category="health_mood", conversation_id="a")
    middleware = ChatMemoryMiddleware(tmp_path)
    incoming = request("忙完了")
    for _ in range(2):
        assert "最近感冒" in middleware._request(incoming).system_message.content
    extractors.extract_chat_turn(tmp_path, "b", 1, "忙完了", "现在好点了吗？", model=Extractor())
    assert "最近感冒" not in middleware._request(incoming).system_message.content
    with ChatMemoryNetwork(tmp_path) as net:
        assert net.db.execute("SELECT count(*) FROM activation_traces").fetchone()[0] == 1
    assert "最近感冒" not in middleware._request(request("嗨", "u2")).system_message.content


def test_chat_only_dynamics_preserve_shared_core():
    core = build_chat_persona_core()
    assert core == build_companion_persona_core()
    assert runtime.PROMPTS["chat"].startswith(core)
    assert "[[msg]]" not in core
    for marker in ("【真实聊天节奏与互动】", "自然反问", "【近期牵挂与未完话题】", "承接连发消息",
                   "不重复追问", "[[msg]]", "代码块", "firefly-ui", "严格遵循当前表情频率设置"):
        assert marker in runtime.PROMPTS["chat"]


def test_same_destination_skill_sync_only_stages_once(tmp_path, monkeypatch):
    source, destination = tmp_path / "source", tmp_path / "skills" / "firefly"
    source.mkdir()
    (source / "SKILL.md").write_text("skill", encoding="utf-8")
    start = Barrier(4)
    staged = []
    copy = runtime._copy_skill_tree

    def track(*args):
        staged.append(args[1])
        return copy(*args)

    def sync(_):
        start.wait(timeout=5)
        return runtime._sync_packaged_skill(source, destination)

    monkeypatch.setattr(runtime, "_copy_skill_tree", track)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(sync, range(4)))
    assert len(staged) == 1
    assert (destination / "SKILL.md").read_text(encoding="utf-8") == "skill"
