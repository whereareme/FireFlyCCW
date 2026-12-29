"""Mode-scoped agent tools; every invocation owns its SQLite connection."""

import logging
from contextlib import closing
from pathlib import Path
from typing import Literal

from langchain_core.tools import tool

from .chat_network import ChatMemoryNetwork
from .code_ledger import CODE_MEMORY_KINDS, GuardrailLockedError, open_code_ledger
from .core import transaction
from .middleware import render_writing_brief
from .writing_ledger import CharterLockedError, open_writing_ledger

logger = logging.getLogger(__name__)


def _run(factory, operation):
    try:
        with closing(factory()) as store:
            return {"ok": True, **operation(store)}
    except CharterLockedError as error:
        return {"ok": False, "locked": True, "error": str(error)}
    except Exception as error:
        logger.exception("Memory tool failed")
        return {"ok": False, "error": str(error)}


def _validated(tools):
    # @tool derives a Pydantic schema from each signature, including Literal constraints.
    for item in tools:
        item.handle_validation_error = lambda error: {"ok": False, "error": str(error)}
    return tools


def chat_memory_tools(data_root: Path, conversation_id: str) -> list:
    factory = lambda: ChatMemoryNetwork(data_root)

    @tool
    def search_chat_memory(query: str, include_dormant: bool = False) -> dict:
        """只读检索长期聊天记忆及关联边；需要追溯休眠记忆时启用 include_dormant。"""
        def search(network):
            result = network.recall(query, conversation_id=conversation_id, reinforce=False, intent="search")
            if not include_dormant:
                result["nodes"] = [node for node in result["nodes"] if node["status"] == "active"]
            ids = {node["id"] for node in result["nodes"] + result["pinned"]}
            result["edges"] = [edge for edge in result["edges"]
                               if edge["source_id"] in ids and edge["target_id"] in ids]
            return result
        if not (data_root / "memory" / "chat_network.sqlite").exists():
            return {"ok": True, "nodes": [], "edges": [], "pinned": []}
        return _run(lambda: ChatMemoryNetwork(data_root, read_only=True), search)

    @tool
    def save_chat_memory(
        node_type: str, label: str, summary: str,
        relation_to_label: str = "", relation: str = "",
        fact_key: str = "", confidence: float | None = None,
        sensitivity: Literal["normal", "sensitive", "restricted"] = "normal",
        valid_from: str = "",
    ) -> dict:
        """仅在用户明确要求记住某事时保存。

        这是用户确认入口，写入走 manual 来源并进入 accepted 状态；
        自动提取必须使用独立的 auto 来源，不能借此接口静默覆盖已有明确事实。
        node_type: core_profile / relationship / entity / event / commitment / state。
        fact_key 用于把同一事实的不同时间版本串起来。
        """
        def save(network):
            with transaction(network.db):
                node = network.upsert_node(
                    node_type, label, summary, source="manual", conversation_id=conversation_id,
                    fact_key=fact_key or None, confidence=confidence, sensitivity=sensitivity,
                    valid_from=valid_from or None,
                )
                edge = None
                if node and node["status"] in {"active", "dormant"} and relation_to_label and relation:
                    target = network.db.execute(
                        "SELECT id FROM memory_nodes WHERE label=? COLLATE NOCASE "
                        "AND status IN ('active','dormant') AND review_state='accepted' ORDER BY id DESC LIMIT 1", (relation_to_label,),
                    ).fetchone()
                    if target and target["id"] != node["id"]:
                        edge = network.upsert_edge(
                            node["id"], target["id"], relation, conversation_id=conversation_id,
                        )
                return {"node": node, "edge": edge, "suppressed": node is None}
        return _run(factory, save)

    return _validated([search_chat_memory, save_chat_memory])


def writing_memory_tools(data_root: Path, project_id: str) -> list:
    factory = lambda: open_writing_ledger(data_root, project_id)

    @tool
    def get_writing_memory(query: str = "", active_section: str = "") -> dict:
        """查询当前项目控制简报、未关闭待补项和未解决告警。"""
        return _run(factory, lambda ledger: {
            "brief": render_writing_brief(ledger, query, active_section=active_section),
            "open_gaps": ledger.list_open_gaps(),
            "alerts": [a for a in ledger.list_alerts() if a["status"] != "resolved"],
        })

    @tool
    def update_writing_charter(
        core_thesis: str | None = None, doc_type: str | None = None,
        scope_in: list[str] | None = None, scope_out: list[str] | None = None,
        audience_tone: str | None = None, locked_rules: list[str] | None = None,
        reason: str = "",
    ) -> dict:
        """更新未锁定方向锚；locked=true 表示用户已锁定，不得擅自修改或解锁。"""
        fields = {key: value for key, value in {
            "core_thesis": core_thesis, "doc_type": doc_type, "scope_in": scope_in,
            "scope_out": scope_out, "audience_tone": audience_tone, "locked_rules": locked_rules,
        }.items() if value is not None}
        return _run(factory, lambda ledger: {
            "charter": ledger.update_charter(actor="agent", reason=reason, **fields),
        })

    @tool
    def update_writing_outline(
        section_key: str, title: str = "", order_index: int = 0,
        required_points: list[str] | None = None, planned_evidence: list[str] | None = None,
        status: Literal["planned", "drafting", "drafted", "needs_revision", "done"] = "planned",
        written_summary: str = "", doc_path: str = "", doc_hash: str = "",
    ) -> dict:
        """登记章节蓝图与真实已写摘要；文档路径使用项目内相对路径，哈希须来自实际文件。"""
        return _run(factory, lambda ledger: {"section": ledger.upsert_section(
            section_key, title=title, order_index=order_index, required_points=required_points,
            planned_evidence=planned_evidence, status=status, written_summary=written_summary,
            doc_path=doc_path.lstrip("/"), doc_hash=doc_hash,
        )})

    @tool
    def manage_writing_gap(
        action: Literal["add", "resolve"], section_key: str = "",
        gap_type: Literal["data", "citation", "method", "argument", "formatting"] = "data",
        description: str = "", source_ref: str = "", gap_id: int | None = None,
    ) -> dict:
        """新增待补项或按 gap_id 关闭已解决项；缺失数据与引用不得伪造成已完成。"""
        def manage(ledger):
            if action == "resolve":
                if gap_id is None:
                    raise ValueError("关闭待补项需要 gap_id。")
                return {"gap": ledger.resolve_open_gap(gap_id)}
            return {"gap": ledger.add_open_gap(section_key, gap_type, description, source_ref=source_ref)}
        return _run(factory, manage)

    @tool
    def register_writing_consistency(
        kind: Literal["term", "claim", "fact", "decision"],
        canonical_term: str = "", symbol: str = "", aliases_forbidden: list[str] | None = None,
        definition: str = "", first_section: str = "", locked: bool = False,
        claim_text: str = "",
        epistemic_type: Literal["user_requirement", "paper_evidence", "working_hypothesis", "missing_gap"] = "working_hypothesis",
        qualifiers: str = "", source_section: str = "", verified_in_section: str = "",
        doc_path: str = "", doc_hash: str = "",
        fact_key: str = "", value_text: str = "", numeric_value: float | None = None,
        unit_or_scope: str = "", summary: str = "", rationale: str = "",
        affected_sections: list[str] | None = None, forbidden_regression: str = "",
    ) -> dict:
        """按 kind 登记术语、主张、锁定事实或修改决策；术语使用 agent 身份并尊重用户硬锁。

        term 使用 canonical_term 等术语字段；claim 使用 claim_text 等证据字段；
        fact 使用 fact_key/value_text 等数值字段；decision 使用 summary 等决策字段。
        """
        def register(ledger):
            if kind == "term":
                item = ledger.upsert_term(
                    canonical_term, symbol=symbol, aliases_forbidden=aliases_forbidden,
                    definition=definition, first_section=first_section, locked=locked, actor="agent",
                )
            elif kind == "claim":
                item = ledger.add_claim(
                    claim_text, epistemic_type=epistemic_type, qualifiers=qualifiers,
                    source_section=source_section, verified_in_section=verified_in_section,
                    doc_path=doc_path.lstrip("/"), doc_hash=doc_hash,
                )
            elif kind == "fact":
                item = ledger.upsert_locked_fact(
                    fact_key, value_text, numeric_value=numeric_value, unit_or_scope=unit_or_scope,
                    source_section=source_section, doc_path=doc_path.lstrip("/"), doc_hash=doc_hash,
                )
            else:
                item = ledger.record_revision_decision(
                    summary, rationale=rationale, affected_sections=affected_sections,
                    forbidden_regression=forbidden_regression,
                )
            return {"kind": kind, "item": item}
        return _run(factory, register)

    @tool
    def audit_writing_draft(text: str, doc_path: str = "", section_key: str = "") -> dict:
        """对草稿运行确定性术语、数值、方向漂移与回退巡检，返回实际告警。"""
        return _run(factory, lambda ledger: {
            "alerts": ledger.audit_text(text, doc_path=doc_path.lstrip("/"), section_key=section_key),
        })

    return _validated([
        get_writing_memory, update_writing_charter, update_writing_outline,
        manage_writing_gap, register_writing_consistency, audit_writing_draft,
    ])


def code_memory_tools(data_root: Path, project: str) -> list:
    """Bind the four kinds of engineering memory to one code project."""
    factory = lambda: __import__(
        "fireflyccw.memory.code_ledger", fromlist=["open_code_ledger"]
    ).open_code_ledger(data_root, project)

    def result(payload) -> str:
        import json
        return json.dumps(payload, ensure_ascii=False)

    @tool
    def save_code_memory(kind: str, title: str, content: str) -> str:
        """保存或更新当前代码项目的 command、convention、guardrail 或 pitfall 记忆。"""
        try:
            with closing(factory()) as ledger:
                return result({"ok": True, "entry": ledger.upsert_entry(
                    kind, title, content, actor="agent",
                )})
        except GuardrailLockedError as error:
            return result({"ok": False, "locked": True, "error": str(error),
                           "message": "该条目已被用户锁定，Agent 无权修改。"})
        except Exception as error:
            logger.exception("Code memory tool failed")
            return result({"ok": False, "error": str(error)})

    @tool
    def query_code_memory(query: str = "", kind: str = "") -> str:
        """检索或列出当前代码项目的工程记忆。"""
        try:
            with closing(factory()) as ledger:
                entries = (ledger.search_entries(query, kind=kind or None)
                           if query.strip() else ledger.list_entries(kind=kind or None))
                return result({"ok": True, "entries": entries})
        except Exception as error:
            logger.exception("Code memory tool failed")
            return result({"ok": False, "error": str(error)})

    @tool
    def list_code_memory(kind: str = "") -> str:
        """按 command、convention、guardrail、pitfall 分组列出全部工程记忆。"""
        try:
            with closing(factory()) as ledger:
                entries = ledger.list_entries(kind=kind or None)
                grouped = {name: [] for name in CODE_MEMORY_KINDS}
                for entry in entries:
                    grouped[entry["kind"]].append(entry)
                return result({"ok": True, "entries": grouped})
        except Exception as error:
            logger.exception("Code memory tool failed")
            return result({"ok": False, "error": str(error)})

    return _validated([save_code_memory, query_code_memory, list_code_memory])


