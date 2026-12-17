"""Agent tools for the per-project literature reading store."""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path
from typing import Literal

from langchain_core.tools import tool

from fireflyccw.memory.writing_ledger import open_writing_ledger

from .reading_store import open_reading_store

logger = logging.getLogger(__name__)


def _validated(tools):
    for item in tools:
        item.handle_validation_error = lambda error: {"ok": False, "error": str(error)}
    return tools


def _run(factory, operation):
    try:
        with closing(factory()) as store:
            return {"ok": True, **operation(store)}
    except Exception as error:
        logger.exception("Reading tool failed")
        return {"ok": False, "error": str(error)}


def reading_tools(data_root: Path, project_id: str, *, on_change=None) -> list:
    factory = lambda: open_reading_store(data_root, project_id)

    @tool
    def save_domain_map(
        topic: str, overview: str = "", subproblems: list | None = None,
        glossary: list | None = None, evolution: list | None = None,
        experiment_norms: list | None = None, frontier_summary: str = "",
        reading_roadmap: list | None = None,
    ) -> dict:
        """保存或更新当前写作项目的领域地图；只写入本轮已经核实的内容。"""
        result = _run(factory, lambda store: {
            "domain_map": store.upsert_domain_map(
                topic, overview=overview, subproblems=subproblems, glossary=glossary,
                evolution=evolution, experiment_norms=experiment_norms,
                frontier_summary=frontier_summary, reading_roadmap=reading_roadmap,
            ),
        })
        if result.get("ok") and on_change:
            on_change("reading")
        return result

    @tool
    def save_paper_note(
        paper_key: str, title: str = "", authors: str = "", year: int | None = None,
        venue: str = "", doi: str = "", source_path: str = "",
        species: Literal["method", "mechanism", "hybrid", "survey"] = "method",
        reading_stage: Literal["triaged", "deconstructed", "critiqued"] = "deconstructed",
        position_in_field: str = "", problem_solved: str = "", author_insight: str = "",
        method_mechanics: str = "", experiment_setup: str = "", achieved_level: str = "",
        limitations_and_takeaways: str = "", critique: dict | None = None,
        evidence_anchors: list | None = None, linked_section_key: str = "",
    ) -> dict:
        """增量保存单篇论文卡片；重复保存只覆盖本次非空字段。"""
        result = _run(factory, lambda store: {
            "paper_note": store.upsert_paper_note(
                paper_key, title=title, authors=authors, year=year, venue=venue, doi=doi,
                source_path=source_path, species=species, reading_stage=reading_stage,
                position_in_field=position_in_field, problem_solved=problem_solved,
                author_insight=author_insight, method_mechanics=method_mechanics,
                experiment_setup=experiment_setup, achieved_level=achieved_level,
                limitations_and_takeaways=limitations_and_takeaways, critique=critique,
                evidence_anchors=evidence_anchors, linked_section_key=linked_section_key,
            ),
        })
        if result.get("ok") and on_change:
            on_change("reading")
        return result

    @tool
    def query_reading_notes(
        query: str = "", species: str = "", stage: str = "",
        section_key: str = "", limit: int = 8,
    ) -> dict:
        """检索当前项目的领域地图和文献卡片。查询已读状态、汇总已读文献请用 search_literature_library。"""
        return _run(factory, lambda store: store.search_notes(
            query, species=species, stage=stage, section_key=section_key, limit=limit,
        ))

    @tool
    def promote_note_to_writing_memory(
        paper_key: str, target_type: Literal["term", "fact", "claim", "gap"],
        payload: dict | None = None,
    ) -> dict:
        """把文献卡中已核实的一项推送到当前项目写作记忆。"""
        payload = payload or {}

        def promote(store):
            note = store.get_paper_note(paper_key)
            if note is None:
                raise ValueError("指定 paper_key 的文献卡不存在。")
            with closing(open_writing_ledger(data_root, project_id)) as ledger:
                if target_type == "term":
                    item = ledger.upsert_term(
                        payload.get("canonical_term") or note["title"],
                        symbol=payload.get("symbol", ""),
                        definition=payload.get("definition") or note["author_insight"] or note["problem_solved"],
                        first_section=payload.get("first_section", ""),
                    )
                elif target_type == "fact":
                    item = ledger.upsert_locked_fact(
                        payload.get("fact_key") or paper_key,
                        payload.get("value_text") or note["achieved_level"] or note["experiment_setup"] or note["title"],
                        unit_or_scope=payload.get("unit_or_scope", ""),
                        source_section=payload.get("source_section", ""),
                    )
                elif target_type == "claim":
                    item = ledger.add_claim(
                        payload.get("claim_text") or note["problem_solved"] or note["author_insight"] or note["title"],
                        epistemic_type=payload.get("epistemic_type", "paper_evidence"),
                        qualifiers=payload.get("qualifiers", ""),
                        source_section=payload.get("source_section", ""),
                    )
                else:
                    item = ledger.add_open_gap(
                        payload.get("section_key") or note["linked_section_key"] or "",
                        payload.get("gap_type", "argument"),
                        payload.get("description") or note["limitations_and_takeaways"] or note["problem_solved"] or note["title"],
                        source_ref=paper_key,
                    )
            return {"paper_note": note, "target_type": target_type, "item": item}

        result = _run(factory, promote)
        if result.get("ok") and on_change:
            on_change("writing")
        return result

    return _validated([
        save_domain_map, save_paper_note, query_reading_notes, promote_note_to_writing_memory,
    ])
