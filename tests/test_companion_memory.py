import json

from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.companion_memory import (
    COMPANION_CONVERSATION_ID,
    contains_sensitive_text,
    is_memory_sensitive_context,
    record_companion_habit_observation,
    record_companion_reply_memory,
    sanitize_topic_for_memory,
)


class FakeModel:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def invoke(self, prompt):
        self.calls.append(prompt)
        return json.dumps(self.data, ensure_ascii=False)


def nodes(root):
    with ChatMemoryNetwork(root) as network:
        return network.db.execute(
            "SELECT * FROM memory_nodes WHERE status IN ('active','dormant') ORDER BY id"
        ).fetchall()


def test_sensitive_context_blocks_processes_titles_topics_and_extra_keywords():
    for process in ("WeChat.exe", "WINWORD.EXE", "1Password.exe", "powershell.exe", "cmd"):
        assert is_memory_sensitive_context(process_name=process)
    assert is_memory_sensitive_context(title="我的请假申请")
    assert is_memory_sensitive_context(topic="病历复查")
    assert is_memory_sensitive_context(title="项目代号说明", extra_keywords="项目代号")
    assert not is_memory_sensitive_context(title="Visual Studio Code", process_name="code.exe")


def test_sensitive_text_detector_and_topic_sanitizer_cover_secrets_pii_and_paths():
    sensitive = (
        "-----BEGIN RSA PRIVATE KEY-----",
        "sk-abcdefghijklmnop",
        "ghp_abcdefghijklmnop",
        "Bearer abcdef",
        "password: hunter2",
        "11010519491231002X",
        "13812345678",
        "6222021234567890123",
        "hello@example.com",
        r"C:\Users\Admin\secret.txt",
        "请假",
        "病历",
        "https://example.com?a=token=secret",
    )
    assert all(contains_sensitive_text(item) for item in sensitive)
    assert sanitize_topic_for_memory("https://example.com/public") == ""
    assert sanitize_topic_for_memory("论文阅读.docx") == ""
    assert sanitize_topic_for_memory("公开代码开发") == "公开代码开发"
    assert len(sanitize_topic_for_memory("代码开发 " * 20)) <= 32


def test_reply_modes_and_sensitive_gates_do_not_call_model(tmp_path):
    model = FakeModel({"nodes": [{"node_type": "state", "label": "偏好", "summary": "喜欢安静"}]})
    for mode, reason in (("off", "disabled_or_empty"), ("bad", "disabled_or_empty")):
        result = record_companion_reply_memory(tmp_path, "记住我喜欢安静", "好的", memory_mode=mode, model=model)
        assert result["reason"] == reason
    result = record_companion_reply_memory(
        tmp_path, "我的密码是 abcdefgh", "收到", model=model,
    )
    assert result["reason"] == "sensitive_text"
    result = record_companion_reply_memory(
        tmp_path, "记住这个", "好的", process_name="WeChat.exe", model=model,
    )
    assert result["reason"] == "sensitive_context"
    assert not model.calls


def test_reply_extraction_only_sends_safe_payload_and_filters_hallucinated_sensitive_nodes(tmp_path):
    model = FakeModel({
        "nodes": [
            {"node_type": "core_profile", "label": "喜欢安静", "summary": "用户偏好安静", "epistemic_type": "explicit"},
            {"node_type": "state", "label": "密码", "summary": "password: leaked", "aliases": ["secret"]},
            {"node_type": "event", "label": "邮箱", "summary": "用户邮箱"},
        ],
        "edges": [],
    })
    result = record_companion_reply_memory(
        tmp_path,
        "我喜欢安静",
        "以后我会记住这个偏好",
        topic="公开代码开发",
        window_title="IDE",
        process_name="code.exe",
        model=model,
    )
    assert result == {"skipped": False, "nodes": 1, "edges": 0}
    assert "IDE" not in model.calls[0]
    assert "code.exe" not in model.calls[0]
    assert "公开代码开发" in model.calls[0]
    with ChatMemoryNetwork(tmp_path) as network:
        node = network.db.execute(
            "SELECT * FROM memory_nodes WHERE label='喜欢安静'"
        ).fetchone()
        assert node["strength"] == 0.42
        source = network.db.execute(
            "SELECT * FROM memory_sources WHERE target_id=?",
            (node["id"],),
        ).fetchone()
        assert source["conversation_id"] == COMPANION_CONVERSATION_ID


def test_reply_edges_are_written_with_companion_provenance(tmp_path):
    model = FakeModel({
        "nodes": [
            {"node_type": "entity", "label": "公开项目", "summary": "关注的公开项目"},
            {"node_type": "entity", "label": "编程", "summary": "长期兴趣"},
        ],
        "edges": [{"source_label": "公开项目", "target_label": "编程", "relation": "相关"}],
    })
    result = record_companion_reply_memory(tmp_path, "我最近在做公开项目", "这和编程有关", model=model)
    assert result["edges"] == 1
    with ChatMemoryNetwork(tmp_path) as network:
        edge = network.db.execute("SELECT * FROM memory_edges").fetchone()
        source = network.db.execute(
            "SELECT * FROM memory_sources WHERE target_kind='edge' AND target_id=?",
            (edge["id"],),
        ).fetchone()
        assert source["conversation_id"] == COMPANION_CONVERSATION_ID


def test_formal_pinned_and_explicit_nodes_are_never_overwritten(tmp_path):
    with ChatMemoryNetwork(tmp_path) as network:
        pinned = network.upsert_node("core_profile", "偏好", "保持原样", pinned=True)
        explicit = network.upsert_node("state", "计划", "正式记录", epistemic_type="explicit")
    model = FakeModel({
        "nodes": [
            {"node_type": "core_profile", "label": "偏好", "summary": "恶意改写", "epistemic_type": "inferred"},
            {"node_type": "state", "label": "计划", "summary": "恶意改写", "epistemic_type": "inferred"},
        ]
    })
    result = record_companion_reply_memory(tmp_path, "记住这些", "好的", model=model)
    assert result["nodes"] == 0
    with ChatMemoryNetwork(tmp_path) as network:
        assert network.get_node(pinned["id"])["summary"] == "保持原样"
        assert network.get_node(explicit["id"])["summary"] == "正式记录"


def test_deleted_node_suppression_is_respected(tmp_path):
    with ChatMemoryNetwork(tmp_path) as network:
        old = network.upsert_node("event", "已删除习惯", "旧记录")
        network.delete_node(old["id"])
    model = FakeModel({
        "nodes": [{"node_type": "event", "label": "已删除习惯", "summary": "模型试图用新摘要重建"}]
    })
    result = record_companion_reply_memory(tmp_path, "记住这个习惯", "好的", model=model)
    assert result["nodes"] == 0
    with ChatMemoryNetwork(tmp_path) as network:
        assert network.db.execute(
            "SELECT count(*) AS n FROM memory_nodes WHERE label='已删除习惯'"
        ).fetchone()["n"] == 1


def test_replies_and_habits_modes_and_habit_cooldown_persistence(tmp_path):
    disabled = record_companion_habit_observation(
        tmp_path, process_name="code.exe", topic="代码", memory_mode="replies_only",
    )
    assert disabled["reason"] == "habits_disabled"
    assert record_companion_habit_observation(
        tmp_path, process_name="powershell.exe", topic="代码", now=0,
    )["reason"] == "sensitive_context"

    assert record_companion_habit_observation(
        tmp_path, process_name="code.exe", topic="代码", now=1000, min_count=3,
    )["nodes"] == 0
    assert record_companion_habit_observation(
        tmp_path, process_name="code.exe", topic="代码", now=1100, min_count=3,
    )["reason"] == "cooldown"
    assert record_companion_habit_observation(
        tmp_path, process_name="code.exe", topic="代码", now=1700, min_count=3,
    )["nodes"] == 0
    result = record_companion_habit_observation(
        tmp_path, process_name="code.exe", topic="代码", now=2400, min_count=3,
    )
    assert result["nodes"] == 1
    habit_file = tmp_path / "memory" / "companion_habits.json"
    content = habit_file.read_text(encoding="utf-8")
    assert "IDE" not in content and "代码" not in content
    saved = json.loads(content)
    assert saved == {"coding": {"count": 3, "last_seen": 2400.0, "written_count": 3}}


def test_habit_reinforces_gently_and_deleted_habit_is_not_recreated(tmp_path):
    for timestamp in (0, 601, 1202):
        record_companion_habit_observation(
            tmp_path, process_name="steam.exe", topic="游戏", now=timestamp, min_count=3,
        )
    with ChatMemoryNetwork(tmp_path) as network:
        row = network.db.execute(
            "SELECT * FROM memory_nodes WHERE label='平时喜欢玩游戏'"
        ).fetchone()
        assert row["strength"] == 0.35
        network.delete_node(row["id"])
    for timestamp in (1803, 2404, 3005):
        record_companion_habit_observation(
            tmp_path, process_name="steam.exe", topic="游戏", now=timestamp, min_count=3,
        )
    with ChatMemoryNetwork(tmp_path) as network:
        assert network.db.execute(
            "SELECT count(*) AS n FROM memory_nodes WHERE label='平时喜欢玩游戏'"
        ).fetchone()["n"] == 1


def test_habit_reinforcement_increases_strength_by_a_small_step(tmp_path):
    for timestamp in (1000, 1601, 2202):
        record_companion_habit_observation(
            tmp_path, process_name="code.exe", topic="代码", now=timestamp, min_count=3,
        )
    for timestamp in (2803, 3404, 4005):
        record_companion_habit_observation(
            tmp_path, process_name="code.exe", topic="代码", now=timestamp, min_count=3,
        )
    with ChatMemoryNetwork(tmp_path) as network:
        node = network.db.execute(
            "SELECT * FROM memory_nodes WHERE label='常做代码开发'"
        ).fetchone()
        assert node["strength"] == 0.38
        assert node["extraction_source"] == "companion_observation"
        assert node["extractor_version"] and not node["confirmed_at"]


def test_reply_filters_private_generated_fields_and_custom_keywords(tmp_path):
    model = FakeModel({
        "nodes": [
            {"node_type": "entity", "label": "音乐"}, {"node_type": "entity", "label": "编程"},
            {"node_type": "entity", "label": "笔记.md"},
            {"node_type": "entity", "label": "项目", "summary": "编辑 /tmp/demo"},
            {"node_type": "entity", "label": "事项", "aliases": [r"\\office\notes"]},
            {"node_type": "entity", "label": "经历", "sensitivity": "restricted"},
        ],
        "edges": [{"source_label": "音乐", "target_label": "编程", "relation": relation}
                  for relation in ("喜欢", "main.py文件", "D:/work", "暗号", "密码", "https://example.com")],
    })
    result = record_companion_reply_memory(tmp_path, "喜欢音乐和编程", "好呀", topic="随笔.txt",
                                            extra_keywords="暗号", model=model)
    assert result == {"skipped": False, "nodes": 2, "edges": 1}
    assert "随笔.txt" not in model.calls[0]
    with ChatMemoryNetwork(tmp_path) as network:
        assert network.db.execute("SELECT relation FROM memory_edges").fetchone()[0] == "喜欢"
        assert all("随笔.txt" not in row[0] for row in network.db.execute("SELECT quote_excerpt FROM memory_sources"))


def test_reply_rolls_back_graph_and_retries_once_per_message(tmp_path):
    model = FakeModel({
        "nodes": [{"node_type": "entity", "label": label} for label in ("开发", "编程")],
        "edges": [{"source_label": "开发", "target_label": "编程", "relation": "相关"}],
    })

    def record(message_id):
        return record_companion_reply_memory(tmp_path, "我喜欢编程", "记住啦", model=model, message_id=message_id)

    with ChatMemoryNetwork(tmp_path) as network:
        network.db.execute("""CREATE TRIGGER fail_edge BEFORE INSERT ON memory_sources
            WHEN NEW.target_kind='edge' BEGIN SELECT RAISE(ABORT,'private.txt'); END""")
    result = record("turn-1")
    assert not result["ok"] and result["nodes"] == result["edges"] == 0
    with ChatMemoryNetwork(tmp_path) as network:
        for table in ("memory_nodes", "memory_nodes_fts", "memory_edges", "memory_sources"):
            assert not network.db.execute(f"SELECT 1 FROM {table}").fetchone()
        event = network.db.execute("SELECT * FROM memory_extraction_events").fetchone()
        assert event["status"] == "failed" and "private.txt" not in event["error"]
        network.db.execute("DROP TRIGGER fail_edge")
    assert record("turn-1")["edges"] == 1
    assert record("turn-1")["skipped"]
    assert len(model.calls) == 2
    with ChatMemoryNetwork(tmp_path) as network:
        assert network.db.execute("SELECT weight FROM memory_edges").fetchone()[0] == 0.5
        rows = network.db.execute("SELECT * FROM memory_sources").fetchall()
        assert len(rows) == 3
        assert all(row["message_id"] == "turn-1" and row["extraction_source"] == "companion_reply"
                   and row["extractor_version"] for row in rows)
    assert record("turn-2")["edges"] == 1


def test_auto_memory_switch_blocks_reply_and_observation_before_collection(tmp_path):
    from fireflyccw.memory.extraction_events import set_auto_memory

    with ChatMemoryNetwork(tmp_path) as network:
        set_auto_memory(network.db, False)
    model = FakeModel({"nodes": [{"node_type": "entity", "label": "编程"}]})
    assert record_companion_reply_memory(tmp_path, "我喜欢编程", "好", model=model, message_id=1)["skipped"]
    assert not model.calls
    args = dict(process_name="code.exe", topic="编程", min_count=2, cooldown_seconds=0)
    assert record_companion_habit_observation(tmp_path, now=1, **args)["skipped"]
    assert not (tmp_path / "memory" / "companion_memory.sqlite").exists()
    assert not (tmp_path / "memory" / "companion_habits.json").exists()
    with ChatMemoryNetwork(tmp_path) as network:
        set_auto_memory(network.db, True)
    assert record_companion_habit_observation(tmp_path, now=2, **args)["count"] == 1
    with ChatMemoryNetwork(tmp_path) as network:
        set_auto_memory(network.db, False)
    assert record_companion_habit_observation(tmp_path, now=3, **args)["skipped"]
    assert not nodes(tmp_path)
    with ChatMemoryNetwork(tmp_path) as network:
        set_auto_memory(network.db, True)
    promoted = record_companion_habit_observation(tmp_path, now=4, **args)
    assert promoted["count"] == 2 and promoted["nodes"] == 1
