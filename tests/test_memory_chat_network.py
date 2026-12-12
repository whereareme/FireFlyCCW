from datetime import timedelta
from unittest.mock import patch

import pytest

from fireflyccw.memory.chat_network import ChatMemoryNetwork, REFERENCE_NOTICE
from fireflyccw.memory.core import build_fts_query, estimate_tokens, parse_iso
from fireflyccw.memory.writing_ledger import open_writing_ledger


@pytest.fixture
def network(tmp_path):
    store = ChatMemoryNetwork(tmp_path)
    yield store
    store.close()


def test_physical_database_isolation(tmp_path, network):
    ledger = open_writing_ledger(tmp_path, "paper")
    try:
        assert network.path == tmp_path / "memory" / "chat_network.sqlite"
        assert ledger.path == tmp_path / "writing" / "paper" / "writing_memory.sqlite"
        network.upsert_node("event", "聊天专用")
        ledger.upsert_section("s1", title="项目甲")
        assert network.recall("项目甲")["nodes"] == []
        assert not ledger.db.execute(
            "SELECT name FROM sqlite_master WHERE name='memory_nodes'"
        ).fetchall()
        assert len(network.db.execute("PRAGMA database_list").fetchall()) == 1
        assert len(ledger.db.execute("PRAGMA database_list").fetchall()) == 1
    finally:
        ledger.close()


@pytest.mark.parametrize("query,expected", [
    ("夜", '("夜")'),
    ("熬夜", '("熬夜")'),
    ("写论文", '("写论文")'),
    ("GPT4 120", '("gpt4") OR ("120")'),
    ("!!!", ""),
    ("哈哈哈哈", '("哈哈")'),
])
def test_fts_query_short_and_exact_terms(query, expected):
    assert build_fts_query(query) == expected


def test_long_chinese_query_uses_bounded_unique_bigrams():
    query = build_fts_query("最近熬夜写论文")
    assert query == '("最近" OR "近熬" OR "熬夜" OR "夜写" OR "写论" OR "论文")'
    long_query = build_fts_query("".join(chr(0x4E00 + i) for i in range(100)))
    assert long_query.count('"') == 48
    assert " AND " not in long_query


def test_chinese_long_sentence_recall_and_bm25(network):
    sleep = network.upsert_node("state", "作息", "最近经常熬夜")
    paper = network.upsert_node("event", "投稿", "准备论文投稿")
    result = network.recall("最近熬夜写论文", hops=0, reinforce=False)
    assert {n["id"] for n in result["nodes"]} == {sleep["id"], paper["id"]}
    assert result["trace"]["seed_ids"][0] == sleep["id"]
    network.upsert_node("entity", "GPT4", "120")
    assert network.recall("GPT", reinforce=False)["nodes"] == []
    assert network.recall("12", reinforce=False)["nodes"] == []
    assert len(network.recall("GPT4", reinforce=False)["nodes"]) == 1


def make_chain(network):
    nodes = [network.upsert_node("event", label) for label in ("熬夜", "疲惫", "休息")]
    edges = [
        network.upsert_edge(nodes[0]["id"], nodes[1]["id"], "导致"),
        network.upsert_edge(nodes[1]["id"], nodes[2]["id"], "需要"),
    ]
    return nodes, edges


@pytest.mark.parametrize("hops,count", [(0, 1), (1, 2), (2, 3)])
def test_spreading_activation(network, hops, count):
    nodes, edges = make_chain(network)
    result = network.recall("熬夜", hops=hops, reinforce=False)
    assert [n["id"] for n in result["nodes"]] == [n["id"] for n in nodes[:count]]
    assert result["trace"]["traversed_edges"] == [e["id"] for e in edges[:hops]]
    scores = [n["score"] for n in result["nodes"]]
    assert scores == sorted(scores, reverse=True)


def test_seed_edges_are_returned_and_coactivation_reinforced(network):
    nodes, edges = make_chain(network)
    result = network.recall("熬夜 疲惫", hops=0)
    assert result["trace"]["traversed_edges"] == []
    assert [edge["id"] for edge in result["edges"]] == [edges[0]["id"]]
    assert result["edges"][0]["weight"] == pytest.approx(edges[0]["weight"] + 0.01)
    assert result["edges"][0]["co_activation_count"] == 1
    again = network.recall("熬夜 疲惫", hops=0)
    assert again["edges"][0]["co_activation_count"] == 2
    network.delete_edge(edges[0]["id"])
    assert network.recall("熬夜 疲惫", hops=0)["edges"] == []


def test_soft_deleted_edge_reactivation_uses_new_valid_from(network):
    source = network.upsert_node("event", "源")
    target = network.upsert_node("event", "目标")
    with patch("fireflyccw.memory.chat_network.utc_now", return_value="2026-12-01T00:00:00Z"):
        edge = network.upsert_edge(source["id"], target["id"], "关联")
    network.delete_edge(edge["id"])
    with patch("fireflyccw.memory.chat_network.utc_now", return_value="2026-12-02T00:00:00Z"):
        reactivated = network.upsert_edge(source["id"], target["id"], "关联")
    assert reactivated["status"] == "active"
    assert reactivated["valid_from"] == "2026-12-02T00:00:00.000Z"


def test_node_text_and_alias_limits(network):
    with pytest.raises(ValueError):
        network.upsert_node("event", "x" * 121)
    with pytest.raises(ValueError):
        network.upsert_node("event", "x", "y" * 2001)
    with pytest.raises(ValueError):
        network.upsert_node("event", "x", aliases=["a"] * 21)
    with pytest.raises(ValueError):
        network.upsert_node("event", "x", aliases=["a" * 121])


def test_trace_keeps_traversal_outside_selected_nodes(network):
    nodes, edges = make_chain(network)
    result = network.recall("熬夜", top_k=1, hops=2)
    assert [n["id"] for n in result["nodes"]] == [nodes[0]["id"]]
    assert result["edges"] == []
    assert result["trace"]["traversed_edges"] == [e["id"] for e in edges]
    assert network.export_graph()["last_trace"] == result["trace"]


def test_supersede_bitemporal_history_and_edges(network):
    old = network.upsert_node("core_profile", "居住地", "北京", valid_from="2020-01-01T00:00:00Z")
    other = network.upsert_node("entity", "学校")
    edge = network.upsert_edge(old["id"], other["id"], "靠近")
    new = network.supersede_node(old["id"], summary="上海", valid_from="2021-01-01T00:00:00Z")
    history = network.get_node(old["id"])
    assert history["status"] == "superseded"
    assert history["valid_to"] == new["valid_from"]
    assert history["created_at"] == old["created_at"]
    assert new["supersedes_id"] == old["id"]
    assert parse_iso(new["created_at"]) > parse_iso(new["valid_from"])
    closed = dict(network.db.execute("SELECT * FROM memory_edges WHERE id=?", (edge["id"],)).fetchone())
    assert closed["status"] == "deleted"
    assert closed["valid_to"] == new["valid_from"]
    assert network.recall("北京", reinforce=False)["nodes"] == []
    assert network.recall("上海", reinforce=False)["nodes"][0]["id"] == new["id"]
    with pytest.raises(ValueError):
        network.supersede_node(new["id"], summary="广州", valid_from="2019-01-01T00:00:00Z")
    assert network.get_node(new["id"])["status"] == "active"
    assert network.recall("广州", reinforce=False)["nodes"] == []


def test_pinned_conflict_and_decay_immunity(network):
    old = network.upsert_node("core_profile", "偏好", "喜欢茶", pinned=True)
    conflict = network.supersede_node(old["id"], summary="喜欢咖啡")
    assert conflict["status"] == "conflict"
    assert conflict["conflict_with"] == old["id"]
    assert network.get_node(old["id"]) == old
    repeated = network.upsert_node("core_profile", "偏好", "喜欢咖啡")
    assert repeated["id"] == conflict["id"]
    assert network.recall("咖啡", reinforce=False)["nodes"] == []
    network.apply_decay(parse_iso(old["created_at"]) + timedelta(days=1000))
    assert network.get_node(old["id"]) == old
    assert network.export_graph()["stats"]["by_status"]["conflict"] == 1


@pytest.mark.parametrize("wake", ["manual", "recall"])
def test_dormancy_and_waking(network, wake):
    node = network.upsert_node("state", "临时心情", "疲惫")
    future = parse_iso(node["last_decayed_at"]) + timedelta(days=30)
    assert network.apply_decay(future)["dormant"] == [node["id"]]
    dormant = network.get_node(node["id"])
    assert dormant["status"] == "dormant"
    assert network.apply_decay(future)["changed"] == []
    assert network.export_graph()["nodes"] == []
    assert network.export_graph(include_dormant=True)["nodes"][0]["id"] == node["id"]
    preview = network.recall("疲惫", reinforce=False)
    assert preview["nodes"][0]["status"] == "dormant"
    assert network.get_node(node["id"]) == dormant
    assert network.export_graph()["last_trace"] is None
    if wake == "manual":
        network.wake_node(node["id"])
    else:
        network.recall("疲惫")
    assert network.get_node(node["id"])["status"] == "active"


def test_deletion_suppresses_automatic_regeneration(network):
    nodes, edges = make_chain(network)
    network.delete_node(nodes[0]["id"])
    assert network.upsert_node("event", "熬夜") is None
    assert network.recall("熬夜", reinforce=False)["nodes"] == []
    graph = network.export_graph()
    assert graph["stats"]["suppressions"] == 1
    assert edges[0]["id"] not in [e["id"] for e in graph["edges"]]
    with pytest.raises(ValueError):
        network.wake_node(nodes[0]["id"])
    replacement = network.upsert_node("event", "熬夜", source="manual")
    assert replacement["id"] != nodes[0]["id"]
    assert network.export_graph()["stats"]["suppressions"] == 0


def test_render_groups_relations_and_budget(network):
    nodes, edges = make_chain(network)
    network.pin_node(nodes[0]["id"])
    network.upsert_node("core_profile", "称呼", "小林", pinned=True)
    result = network.recall("熬夜")
    context = network.render_context(result)
    for title in ("常驻记忆", "关联记忆", "关联关系"):
        assert context.count(f"【{title}】") == 1
    assert context.count("[明确] 熬夜：") == 1
    assert "熬夜 --[导致]--> 疲惫" in context
    assert "疲惫 --[需要]--> 休息" in context
    for budget in (estimate_tokens(REFERENCE_NOTICE), 70, 1600):
        text = network.render_context(result, max_tokens=budget)
        assert estimate_tokens(text) <= budget
        assert text.endswith(REFERENCE_NOTICE)
    with pytest.raises(ValueError):
        network.render_context(result, max_tokens=1)


def test_activation_traces_sources_and_export(network):
    nodes, edges = make_chain(network)
    network.upsert_node("event", "熬夜", conversation_id="c1", message_id=3, quote_excerpt="昨晚熬夜")
    assert network.list_sources(nodes[0]["id"])[0]["message_id"] == "3"
    network.set_cursor("c1", 3)
    assert network.get_cursor("c1") == "3"
    preview = network.recall("熬夜", reinforce=False)
    assert preview["trace"]["id"] is None
    assert network.get_node(nodes[1]["id"])["activation"] == nodes[1]["activation"]
    result = network.recall("熬夜", conversation_id="c1")
    graph = network.export_graph()
    assert graph["last_trace"] == result["trace"]
    assert graph["last_trace"]["conversation_id"] == "c1"
    assert graph["stats"] == {"nodes": 3, "edges": 2, "by_status": {"active": 3}, "suppressions": 0}
    assert all(e["co_activation_count"] == 1 for e in graph["edges"])


def test_activation_trace_cap_and_required_indexes(network):
    node = network.upsert_node("event", "追踪")
    for index in range(205):
        network.recall("追踪", conversation_id=f"c{index}")
    assert network.db.execute("SELECT count(*) AS n FROM activation_traces").fetchone()["n"] == 200
    indexes = {
        row["name"] for row in network.db.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        )
    }
    assert {"node_status_pinned_type", "node_status_decayed", "edge_source"} <= indexes
