"""Regression tests for chat-memory extraction idempotency and atomicity."""
from __future__ import annotations

import sqlite3

from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.extractors import extract_chat_turn
from fireflyccw.memory.extraction_events import ensure_extraction_events


class FakeExtractor:
    def __init__(self, response: str):
        self.response = response
        self.calls = 0

    def invoke(self, _payload: str) -> str:
        self.calls += 1
        return self.response


def _nodes(network):
    return network.db.execute(
        "SELECT label FROM memory_nodes WHERE status IN ('active','dormant','conflict') ORDER BY id"
    ).fetchall()


def test_same_turn_is_extracted_once_and_cursor_is_not_replayed(tmp_path):
    model = FakeExtractor(
        '{"nodes":[{"node_type":"core_profile","label":"称呼",'
        '"summary":"用户称呼是小林","epistemic_type":"explicit"}],'
        '"edges":[],"supersedes":[]}'
    )

    first = extract_chat_turn(tmp_path, "conversation-1", 7, "我叫小林", "记住了", model=model)
    second = extract_chat_turn(tmp_path, "conversation-1", 7, "我叫小林", "记住了", model=model)

    assert first == {"skipped": False, "nodes": 1, "edges": 0, "supersedes": 0}
    assert second["skipped"] is True
    assert second["reason"] == "committed"
    assert model.calls == 1

    with ChatMemoryNetwork(tmp_path) as network:
        assert network.get_cursor("conversation-1") == "7"
        assert [row["label"] for row in _nodes(network)] == ["称呼"]
        event = network.db.execute(
            "SELECT status, message_id, input_hash FROM memory_extraction_events"
        ).fetchone()
        assert event["status"] == "committed"
        assert event["message_id"] == "7"
        assert event["input_hash"]


def test_failed_write_rolls_back_nodes_edges_and_cursor(tmp_path, monkeypatch):
    model = FakeExtractor(
        '{"nodes":['
        '{"node_type":"event","label":"A","summary":"a"},'
        '{"node_type":"event","label":"B","summary":"b"}],'
        '"edges":[{"source_label":"A","target_label":"B","relation":"关联"}],'
        '"supersedes":[]}'
    )
    original = ChatMemoryNetwork._upsert_node
    calls = {"count": 0}

    def fail_on_second(network, *args, **kwargs):
        calls["count"] += 1
        result = original(network, *args, **kwargs)
        if calls["count"] == 2:
            raise RuntimeError("injected extraction failure")
        return result

    monkeypatch.setattr(ChatMemoryNetwork, "_upsert_node", fail_on_second)
    failed = extract_chat_turn(tmp_path, "conversation-2", 8, "记录这件事", "好的", model=model)
    assert failed["ok"] is False

    with ChatMemoryNetwork(tmp_path) as network:
        assert network.get_cursor("conversation-2") is None
        assert _nodes(network) == []
        assert network.db.execute("SELECT count(*) FROM memory_edges").fetchone()[0] == 0
        event = network.db.execute(
            "SELECT status, error FROM memory_extraction_events"
        ).fetchone()
        assert event["status"] == "failed"
        assert "injected extraction failure" in event["error"]


def test_existing_event_table_is_migrated(tmp_path):
    db_path = tmp_path / "memory" / "chat_network.sqlite"
    db_path.parent.mkdir(parents=True)
    with sqlite3.connect(db_path) as db:
        db.execute("""
            CREATE TABLE memory_extraction_events (
                id INTEGER PRIMARY KEY,
                conversation_id TEXT,
                message_id TEXT,
                input_hash TEXT,
                status TEXT
            )
        """)
        db.execute(
            "INSERT INTO memory_extraction_events(conversation_id,message_id,input_hash,status) "
            "VALUES ('legacy','1','hash','committed')"
        )

    with ChatMemoryNetwork(tmp_path) as network:
        ensure_extraction_events(network.db)
        columns = {
            row[1] for row in network.db.execute("PRAGMA table_info(memory_extraction_events)")
        }
        assert {"claim_token", "lease_until", "started_at", "completed_at", "failed_at", "result_json"} <= columns
        index_names = {
            row["name"] for row in network.db.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='memory_extraction_events'"
            )
        }
        assert "extraction_event_key" in index_names
