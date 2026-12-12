from pathlib import Path

import pytest

from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.tools import chat_memory_tools
from fireflyccw.memory.extractors import extract_chat_turn


def test_fact_policy_columns_and_candidate_is_not_recalled(tmp_path):
    with ChatMemoryNetwork(tmp_path) as network:
        node = network.upsert_node(
            "state",
            "当前所在地",
            "用户可能在上海",
            fact_key="user.location.current",
            epistemic_type="inferred",
            confidence=0.42,
            sensitivity="sensitive",
        )
        assert node["fact_key"] == "user.location.current"
        assert node["confidence"] == pytest.approx(0.42)
        assert node["sensitivity"] == "sensitive"
        assert node["review_state"] == "candidate"
        assert network.recall("上海", reinforce=False)["nodes"] == []

        accepted = network.accept_node(node["id"])
        assert accepted["review_state"] == "accepted"
        assert network.recall("上海", reinforce=False)["nodes"][0]["id"] == node["id"]


def test_auto_candidate_cannot_overwrite_manual_fact(tmp_path):
    with ChatMemoryNetwork(tmp_path) as network:
        manual = network.upsert_node(
            "state", "当前所在地", "用户明确住在北京", source="manual",
            fact_key="user.location.current", sensitivity="normal",
        )
        candidate = network.upsert_node(
            "state", "当前所在地", "模型猜测用户在上海", source="auto",
            fact_key="user.location.current", epistemic_type="inferred", confidence=0.3,
        )
        assert network.get_node(manual["id"])["summary"] == "用户明确住在北京"
        assert candidate["review_state"] == "candidate"
        assert candidate["conflict_with"] == manual["id"]
        assert candidate["status"] == "conflict"
        assert network.recall("上海", reinforce=False)["nodes"] == []
        assert network.recall("北京", reinforce=False)["nodes"][0]["id"] == manual["id"]


def test_same_fact_key_creates_temporal_version_and_closes_old(tmp_path):
    with ChatMemoryNetwork(tmp_path) as network:
        old = network.upsert_node(
            "core_profile", "当前所在地", "北京", source="manual",
            fact_key="user.location.current", valid_from="2024-01-01T00:00:00Z",
        )
        new = network.upsert_node(
            "core_profile", "当前所在地", "上海", source="manual",
            fact_key="user.location.current", valid_from="2025-01-01T00:00:00Z",
        )
        assert new["supersedes_id"] == old["id"]
        assert network.get_node(old["id"])["status"] == "superseded"
        assert network.get_node(old["id"])["valid_to"] == new["valid_from"]
        assert network.recall("北京", reinforce=False)["nodes"] == []
        assert network.recall("上海", reinforce=False)["nodes"][0]["id"] == new["id"]
        with pytest.raises(ValueError):
            network.upsert_node(
                "core_profile", "当前所在地", "广州", source="manual",
                fact_key="user.location.current", valid_from="2023-01-01T00:00:00Z",
            )


def test_manual_chat_memory_tool_uses_explicit_source_and_policy_fields(tmp_path):
    tool = next(item for item in chat_memory_tools(tmp_path, "conversation")
                if item.name == "save_chat_memory")
    result = tool.invoke({
        "node_type": "core_profile",
        "label": "称呼",
        "summary": "用户希望被称为开拓者",
        "fact_key": "user.identity.preferred_name",
        "confidence": 1.0,
        "sensitivity": "normal",
    })
    assert result["ok"] is True
    assert result["node"]["review_state"] == "accepted"
    assert result["node"]["memory_origin"] == "manual"
    assert result["node"]["fact_key"] == "user.identity.preferred_name"


def test_legacy_database_gets_new_columns_without_losing_rows(tmp_path):
    import sqlite3

    db_path = tmp_path / "memory" / "chat_network.sqlite"
    db_path.parent.mkdir(parents=True)
    db = sqlite3.connect(db_path)
    db.execute(
        """CREATE TABLE memory_nodes (
            id INTEGER PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '', aliases_json TEXT NOT NULL DEFAULT '[]',
            epistemic_type TEXT NOT NULL, strength REAL NOT NULL, activation REAL NOT NULL,
            decay_rate REAL NOT NULL, pinned INTEGER NOT NULL, status TEXT NOT NULL,
            supersedes_id INTEGER, valid_from TEXT NOT NULL, valid_to TEXT,
            last_activated_at TEXT NOT NULL, last_decayed_at TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, fingerprint TEXT NOT NULL
        )"""
    )
    db.execute(
        "INSERT INTO memory_nodes "
        "(node_type,label,summary,epistemic_type,strength,activation,decay_rate,pinned,status,"
        "valid_from,last_activated_at,last_decayed_at,created_at,updated_at,fingerprint) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("event", "旧记录", "旧摘要", "explicit", 0.5, 0.5, 0.1, 0, "active",
         "2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z",
         "2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z", "legacy-fingerprint"),
    )
    db.commit()
    db.close()

    with ChatMemoryNetwork(tmp_path) as network:
        columns = {row["name"] for row in network.db.execute("PRAGMA table_info(memory_nodes)")}
        assert {"fact_key", "confidence", "sensitivity", "review_state", "memory_origin"} <= columns
        row = network.db.execute("SELECT * FROM memory_nodes WHERE label='旧记录'").fetchone()
        assert row is not None
        assert row["review_state"] == "accepted"
        assert row["fact_key"] == "legacy:legacy-fingerprint"
        assert row["memory_origin"] == "legacy"



class _ExtractionModel:
    def __init__(self, payload):
        self.payload = payload

    def invoke(self, _prompt):
        import json
        return json.dumps(self.payload, ensure_ascii=False)


def test_chat_extractor_writes_candidates_and_accepting_conflict_replaces_old_fact(tmp_path):
    with ChatMemoryNetwork(tmp_path) as network:
        manual = network.upsert_node(
            "state", "当前所在地", "用户明确住在北京", source="manual",
            fact_key="user.location.current",
        )
    result = extract_chat_turn(
        tmp_path, "conversation", 1, "我现在搬到上海了", "我记住了",
        model=_ExtractionModel({
            "nodes": [{
                "node_type": "state", "label": "当前所在地",
                "summary": "用户现在在上海", "epistemic_type": "explicit",
                "fact_key": "user.location.current",
            }]
        }),
    )
    assert result["nodes"] == 1
    with ChatMemoryNetwork(tmp_path) as network:
        candidate = network.db.execute(
            "SELECT * FROM memory_nodes WHERE summary='用户现在在上海'"
        ).fetchone()
        assert candidate["review_state"] == "candidate"
        assert candidate["status"] == "conflict"
        accepted = network.accept_node(candidate["id"])
        assert accepted["status"] == "active"
        assert network.get_node(manual["id"])["status"] == "superseded"
        assert network.recall("上海", reinforce=False)["nodes"][0]["id"] == candidate["id"]
        assert network.recall("北京", reinforce=False)["nodes"] == []
