import sqlite3
from datetime import timedelta
from unittest.mock import patch

import pytest

from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.core import parse_iso


def test_pin_review_and_edit_keep_their_own_provenance(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        original = net.upsert_node(
            "core_profile", "口味", "微辣", fact_key="user.taste", epistemic_type="inferred",
            conversation_id="c", message_id=7, extraction_source="chat", extractor_version="v2",
        )
        pinned = net.pin_node(original["id"])
        assert {k for k in original if original[k] != pinned[k]} <= {"updated_at", "pinned"}
        assert pinned["pinned"] and pinned["confirmed_at"] is None
        assert not net.recall("微辣", reinforce=False)["nodes"]
        approved = net.accept_node(original["id"])
        assert approved["confirmed_at"] and approved["memory_origin"] == "auto"
        assert net.edit_node(original["id"], pinned=False)["confirmed_at"] == approved["confirmed_at"]
        source, = net.list_sources(original["id"])
        assert (source["extraction_source"], source["extractor_version"]) == ("chat", "v2")
        node, = net.export_graph()["nodes"]
        assert (node["source_conversation_id"], node["source_message_id"]) == ("c", "7")
        edited = net.edit_node(original["id"], summary="不辣", fact_key="user.spice")
        old, = net.list_history(edited["id"])
        assert edited["supersedes_id"] == old["id"] == original["id"]
        assert (old["summary"], old["valid_to"], old["extractor_version"]) == ("微辣", edited["valid_from"], "v2")
        assert old["status"] == "superseded" and edited["memory_origin"] == "manual"


def test_conflict_review_follows_current_fact_across_types(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        key = "user.address"
        base = net.upsert_node("core_profile", "住址", "甲地", source="manual", fact_key=key)
        a, b = [net.upsert_node("state", "居住地", value, fact_key=key) for value in ("乙地", "丙地")]
        assert a["conflict_with"] == b["conflict_with"] == base["id"]
        first = net.accept_node(b["id"])
        other = net.upsert_node("entity", "学校")
        net.upsert_edge(first["id"], other["id"], "附近")
        current = net.accept_node(a["id"])
        assert current["supersedes_id"] == first["id"]
        assert net.get_node(first["id"])["valid_to"] == current["valid_from"]
        assert {n["id"] for n in net.list_history(current["id"])} == {base["id"], first["id"]}
        graph = net.export_graph(True)
        assert not graph["edges"] and not graph["conflicts"]
        assert [n["id"] for n in graph["nodes"] if n["fact_key"] == key] == [a["id"]]


def test_rejection_and_user_deletion_survive_reopen(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        bad = net.upsert_node("event", "出行", "飞机", fact_key="trip")
        net.reject_node(bad["id"])
        habit = net.upsert_node("state", "运动", "慢跑", fact_key="sport", review_state="accepted",
                                extraction_source="companion_observation", extractor_version="v1")
        assert not habit["confirmed_at"]
        target = net.upsert_node("entity", "公园")
        edge = net.upsert_edge(habit["id"], target["id"], "地点")
        net.delete_node(habit["id"])
    with ChatMemoryNetwork(tmp_path) as net:
        for key in ("trip", "sport"):
            assert net.upsert_node("event", "换标签", "换说法", fact_key=key) is None
        deleted, = net.export_graph()["deleted"]
        assert deleted["id"] == habit["id"] and deleted["deleted_at"]
        with pytest.raises(ValueError):
            net.restore_node(bad["id"])
        restored = net.restore_node(habit["id"])
        assert restored["valid_to"] == habit["valid_to"]
        assert parse_iso(restored["valid_to"]) - parse_iso(restored["valid_from"]) == timedelta(days=7)
        assert net.export_graph()["edges"][0]["id"] == edge["id"]
        assert net.export_graph()["stats"]["suppressions"] == 1
        net.delete_node(habit["id"])
        new = net.upsert_node("event", "运动", "游泳", fact_key="sport", source="manual")
        assert net.restore_node(habit["id"])["status"] == "conflict"
        assert net.get_node(new["id"])["status"] == "active"


def test_legacy_migration_is_atomic_and_repeatable(tmp_path):
    path = tmp_path / "memory" / "chat_network.sqlite"
    path.parent.mkdir()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE memory_suppressions(fingerprint TEXT PRIMARY KEY,label TEXT,reason TEXT,created_at TEXT)")
        db.execute("INSERT INTO memory_suppressions VALUES ('fp','旧值','user_deleted','2020-01-01')")
    with patch.object(ChatMemoryNetwork, "_migrate_lifecycle", side_effect=RuntimeError), pytest.raises(RuntimeError):
        ChatMemoryNetwork(tmp_path)
    with db:
        assert len(db.execute("PRAGMA table_info(memory_suppressions)").fetchall()) == 4
        assert not db.execute("PRAGMA table_info(chat_memory_options)").fetchall()
    db.close()
    for _ in range(2):
        with ChatMemoryNetwork(tmp_path) as net:
            assert net.export_graph()["stats"]["suppressions"] == 1
            assert not net.db.execute("SELECT * FROM chat_memory_options").fetchall()


def test_upgrade_repairs_duplicate_currents_and_does_not_refresh_old_states(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        old = net.upsert_node("state", "旧状态", "疲惫", source="manual", valid_from="2020-01-01")
        new = net.upsert_node("core_profile", "新记录", "运动", source="manual", valid_from="2021-01-01")
        gone = net.upsert_node("event", "出游", fact_key="travel")
        with net.db:
            net.db.execute("DROP INDEX node_current_fact")
            net.db.execute("UPDATE memory_nodes SET valid_to=NULL, fact_key=? WHERE id=?",
                           (new["fact_key"], old["id"]))
            net.db.execute("UPDATE memory_nodes SET review_state='rejected' WHERE id=?", (gone["id"],))
    for _ in range(2):
        with ChatMemoryNetwork(tmp_path) as net:
            previous, = net.list_history(new["id"])
            assert previous["valid_to"] == "2020-01-08T00:00:00.000Z"
            assert net.upsert_node("event", "行程", "换个说法", fact_key="travel") is None
            assert [n["id"] for n in net.export_graph(True)["nodes"]] == [new["id"]]


def test_time_and_review_apply_to_seeds_neighbors_and_pins(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        active = net.upsert_node("event", "露营", "河边", source="manual")
        for name, fields in (
            ("过去", {"valid_from": "2001-01-01T00:00:00Z"}),
            ("未来", {"valid_from": "2099-01-01T00:00:00Z"}),
            ("未确认", {"source": "auto"}),
            ("私密", {"sensitivity": "sensitive"}),
        ):
            other = net.upsert_node("state", name, "露营" + name, pinned=True, **fields)
            net.upsert_edge(active["id"], other["id"], "相关")
        for intent in ("search", "casual_chat", "recall_query"):
            result = net.recall("露营", intent=intent, reinforce=False)
            assert [n["id"] for n in result["nodes"]] == [active["id"]]
            assert not result["pinned"] and not result["edges"] and not result["trace"]["traversed_edges"]
        assert [n["id"] for n in net.recent_episodic_memories()] == [active["id"]]


def test_repeated_preference_needs_confirmation_and_independent_days(tmp_path):
    with ChatMemoryNetwork(tmp_path) as net:
        for day in (1, 2, 3):
            with patch("fireflyccw.memory.chat_network.utc_now", return_value=f"2025-01-0{day}T12:00:00.000Z"):
                item = net.upsert_node("relationship", "沟通习惯", "先讲结论", source="auto",
                                       conversation_id="c", message_id=day, fact_key="response.style")
                if day == 1:
                    net.accept_node(item["id"])
                current, = net.recall("你好", intent="casual_chat", reinforce=False)["pinned"]
                assert bool(current.get("stable_preference")) == (day == 3)
        net.delete_node(item["id"])
        assert not net.recall("你好", intent="casual_chat", reinforce=False)["pinned"]
