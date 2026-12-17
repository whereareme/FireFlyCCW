"""Incremental, project-scoped literature monitoring.

Topic history is kept in the local library, independently for each project.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from difflib import SequenceMatcher

from fireflyccw.memory.core import transaction, utc_now

from .literature import LITERATURE_CANCELLED, execute_literature_search, _doi

_MAX_HISTORY = 300
_MAX_RESULTS = 10
_ALIASES = {
    "冻土": "permafrost", "多年冻土": "permafrost", "冻土退化": "permafrost degradation",
    "多年冻土退化": "permafrost degradation", "季节冻土": "seasonally frozen ground",
    "热融滑塌": "retrogressive thaw slump", "热融": "thermokarst", "热融湖": "thermokarst lake",
    "土壤碳通量": "soil carbon flux", "土壤有机碳": "soil organic carbon",
    "土壤碳": "soil carbon", "碳通量": "carbon flux", "通量": "flux", "碳库": "carbon stock",
    "稳定性": "stability", "矿化": "mineralization", "土壤呼吸": "soil respiration",
    "甲烷": "methane", "二氧化碳": "carbon dioxide", "青藏高原": "Tibetan Plateau",
    "微生物": "microbial", "过程": "processes", "群落": "community", "冻融": "freeze thaw",
    "活动层深度": "active layer thickness", "活动层": "active layer",
}
_TERMS = re.compile("|".join(map(re.escape, sorted(_ALIASES, key=len, reverse=True))))


def _text(value) -> str:
    return " ".join(str(value or "").split())


def _topic_key(topic: str) -> str:
    """Return the stable key used for persistence and duplicate scans."""
    return _text(topic).casefold()


def _topic_query(topic: str) -> str:
    display = _text(topic)
    if not display:
        raise ValueError("监测主题不能为空。")
    return _text(_TERMS.sub(lambda m: " " + _ALIASES[m[0]] + " ", display))


def _topic_table(store):
    store.db.execute("""CREATE TABLE IF NOT EXISTS research_monitor_topics(
        project_id TEXT NOT NULL, topic_key TEXT NOT NULL, display TEXT NOT NULL,
        ids_json TEXT NOT NULL, PRIMARY KEY(project_id,topic_key)
    )""")


def _record_scan(store, project_id, key, topic, papers):
    _topic_table(store)
    with transaction(store.db):
        row = store.db.execute(
            "SELECT display, ids_json FROM research_monitor_topics WHERE project_id=? AND topic_key=?",
            (project_id, key)).fetchone()
        history = dict.fromkeys(json.loads(row[1]) if row else [])
        if row:
            topic = row[0]
        for paper in papers:
            paper_id = paper["stable_id"]
            paper["is_new"] = paper_id not in history
            history.pop(paper_id, None)
            history[paper_id] = None
        store.db.execute("INSERT OR REPLACE INTO research_monitor_topics VALUES (?,?,?,?)",
                         (project_id, key, topic, json.dumps(list(history)[-_MAX_HISTORY:])))
    return topic


def _stable_id(paper: dict) -> str:
    doi = _doi(paper.get("doi", ""))
    if doi:
        return "doi:" + doi.casefold()
    arxiv = _text(paper.get("arxiv_id", ""))
    if arxiv:
        return "arxiv:" + arxiv.casefold()
    title = re.sub(r"[^\w\u3400-\u9fff]+", "", _text(paper.get("title", "")).casefold())
    return "title:" + title if title else "url:" + _text(paper.get("url", "")).casefold()


def _paper_record(paper: dict) -> dict:
    result = dict(paper)
    result["title"] = _text(result.get("title"))
    result["venue"] = _text(result.get("venue") or result.get("journal"))
    result["doi"] = _doi(result.get("doi", ""))
    result["url"] = _text(result.get("url")) or ("https://doi.org/" + result["doi"] if result["doi"] else "")
    result["abstract"] = _text(result.get("abstract"))
    authors = result.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]
    result["authors"] = [str(x).strip() for x in authors if str(x).strip()]
    try:
        result["year"] = int(result["year"]) if result.get("year") is not None else None
    except (TypeError, ValueError):
        result["year"] = None
    result["stable_id"] = _stable_id(result)
    return result


def _tokens(value) -> set[str]:
    return {x for x in re.findall(r"[a-z0-9]{3,}|[\u3400-\u9fff]{2,}", _text(value).casefold())}


def _overlap(paper: dict, topic: str, existing: list[dict]) -> dict:
    content = " ".join((paper.get("title", ""), paper.get("abstract", "")))
    target = _tokens(" ".join((topic, _topic_query(topic))))
    words = _tokens(content)
    topic_hit = len(target & words)
    best = 0.0
    for old in existing:
        old_content = " ".join((old.get("title", ""), old.get("abstract", "")))
        best = max(best, SequenceMatcher(None, _text(paper.get("title")), _text(old.get("title")), autojunk=False).ratio())
        old_words = _tokens(old_content)
        if old_words and words:
            best = max(best, len(old_words & words) / max(1, min(len(old_words), len(words))))
    score = min(5, (2 if topic_hit >= 2 else 1 if topic_hit else 0) + (3 if best >= .78 else 2 if best >= .48 else 0))
    return {"score": score, "topic_hits": topic_hit, "project_similarity": round(best, 2)}


def _cancelled(cancel) -> bool:
    return bool(cancel is not None and hasattr(cancel, "is_set") and cancel.is_set())


def _date_window(options: dict) -> tuple[date, date]:
    end = date.today()
    raw_days = options.get("days", 30)
    try:
        days = min(3650, max(1, int(raw_days)))
    except (TypeError, ValueError):
        days = 30
    start = end - timedelta(days=days)
    for key in ("date_from", "date_to"):
        value = options.get(key)
        if value:
            try:
                parsed = date.fromisoformat(str(value))
                if key == "date_from":
                    start = parsed
                else:
                    end = parsed
            except ValueError:
                pass
    if start > end:
        raise ValueError("监测起始日期不能晚于结束日期。")
    return start, end


def scan(store, project_id: str, topic: str, settings=None, cancel=None) -> dict:
    """Scan one project topic and return dated incremental findings.

    ``settings`` accepts a ``LiteratureSettings`` instance or an effective
    config dictionary. Optional monitor values are ``days``, ``date_from``,
    ``date_to``, ``limit`` and ``source``. Returned papers always include
    ``title``, ``doi`` and ``url`` plus ``is_new`` and ``overlap``.
    """
    project_id = _text(project_id)
    if not project_id:
        raise ValueError("研究动态追踪需要项目 ID。")
    display_topic = _text(topic)
    key = _topic_key(display_topic)
    query = _topic_query(display_topic)
    options = settings.effective_config() if hasattr(settings, "effective_config") else settings or {}
    start, end = _date_window(options)
    limit = min(_MAX_RESULTS, max(1, int(options.get("monitor_limit", options.get("limit", 10)))))
    source = options.get("monitor_source") or options.get("source")
    if source == "auto":
        source = None
    if _cancelled(cancel):
        return {"cancelled": True, "topic": display_topic, "papers": [], "markdown": "监测已取消。"}
    token = LITERATURE_CANCELLED.set(cancel) if cancel is not None else None
    try:
        result = execute_literature_search(query, year_from=start.year, year_to=end.year,
                                           publication_window=(start, end), limit=limit, source=source,
                                           sort="date", config=options)
    except OSError:
        result = {"ok": False, "results": [], "message": "文献服务暂时不可用。"}
    finally:
        if token is not None:
            LITERATURE_CANCELLED.reset(token)
    if _cancelled(cancel):
        return {"cancelled": True, "topic": display_topic, "papers": [], "markdown": "监测已取消。"}
    existing = store.list_items(project_id=project_id, limit=500)
    papers, seen = [], set()
    for value in result.get("results", [])[:limit]:
        if not isinstance(value, dict):
            continue
        paper = _paper_record(value)
        if not paper["title"] or not (paper["doi"] or paper["url"]) or paper["stable_id"] in seen:
            continue
        paper["overlap"] = _overlap(paper, display_topic, existing)
        papers.append(paper)
        seen.add(paper["stable_id"])
    if _cancelled(cancel):
        return {"cancelled": True, "topic": display_topic, "papers": [], "markdown": "监测已取消。"}
    display_topic = _record_scan(store, project_id, key, display_topic, papers)
    new = [p for p in papers if p["is_new"]]
    status = result.get("message", "")
    source = result.get("source") or "、".join(a["source"] for a in result.get("attempts", []))
    markdown = _markdown(display_topic, start, end, query, papers, new, status, source, len(existing))
    return {"topic": display_topic, "topic_key": key, "query": query, "date_from": start.isoformat(),
            "date_to": end.isoformat(), "scanned_at": utc_now(), "source": source,
            "papers": papers, "new_papers": new, "markdown": markdown, "message": status}


def _markdown(topic, start, end, query, papers, new, status, source, baseline) -> str:
    coverage = ("按 OpenAlex 收录的出版日期筛选，按日期倒序排列。" if source == "openalex"
                else "其他来源按出版年份筛选，可能包含该时段以外的论文。")
    lines = [f"## 研究动态追踪 · {topic}", "",
             f"检索词为 {query}。检索来源为 {source or '未连接'}。", "",
             f"目标时段为 {start} 至 {end}。{coverage}", ""]
    if not papers:
        lines.extend([status or "没有可加入文库的题录。", "", "空结果无法排除已有相关研究。"])
        return "\n".join(lines)
    comparison = (f"比较检索词命中情况及与项目内 {baseline} 篇文献的题名、摘要相似度。" if baseline
                  else "项目暂无可比文献，相关度仅依据检索词命中情况，最高 2 分。")
    lines.extend([f"去重后有 {len(papers)} 篇候选，其中 {len(new)} 篇未出现在本主题最近的 {_MAX_HISTORY} 条记录中。",
                  "", comparison + "分值仅供筛选，不能判断创新性。", ""])
    for index, paper in enumerate(papers, 1):
        title, score = paper["title"], paper["overlap"]["score"]
        label = "新发现" if paper["is_new"] else "已见"
        published = paper.get("publication_date") or paper["year"] or "年份未知"
        lines.extend([f"**{index}. {title}**", "",
                      f"{label} · {published} · 相关度 {score}/{5 if baseline else 2} · [文献链接]({paper['url']})", ""])
    return "\n".join(lines)


def list_topics(store, project_id: str) -> list[str]:
    _topic_table(store)
    return [row[0] for row in store.db.execute(
        "SELECT display FROM research_monitor_topics WHERE project_id=? ORDER BY rowid DESC",
        (_text(project_id),))]


def add_paper(store, project_id: str, paper: dict) -> dict:
    if not isinstance(paper, dict):
        raise ValueError("文献数据必须是对象。")
    normalized = _paper_record(paper)
    if not normalized["title"]:
        raise ValueError("文献标题不能为空。")
    if not normalized["doi"] and not normalized["url"]:
        raise ValueError("文献至少需要 DOI 或原文链接。")
    doi = normalized["doi"]
    title_key = re.sub(r"[^\w\u3400-\u9fff]+", "", normalized["title"].casefold())
    # DOI is authoritative. Without one, title matching is deliberately strict.
    row = None
    if doi:
        row = store.db.execute("SELECT id FROM items WHERE lower(doi)=lower(?) AND trashed=0 LIMIT 1", (doi,)).fetchone()
    if row is None:
        for candidate in store.db.execute("SELECT id,title,doi FROM items WHERE trashed=0"):
            if doi and candidate[2]:
                continue
            if re.sub(r"[^\w\u3400-\u9fff]+", "", _text(candidate[1]).casefold()) == title_key:
                row = candidate
                break
    if row is not None:
        item = store.get_item(row[0])
        return {"item": item, "added": False, "reason": "duplicate"}
    item = store.add_item(title=normalized["title"], authors=normalized.get("authors", []),
                          first_author=(normalized.get("authors") or [""])[0],
                          journal=normalized.get("venue", ""), year=normalized.get("year"),
                          doi=doi, url=normalized.get("url", ""), abstract=normalized.get("abstract", ""),
                          item_type="preprint" if normalized.get("work_type") == "preprint" else "journalArticle",
                          project_id=_text(project_id), auto_enrich_metrics=False)
    return {"item": item, "added": True, "reason": "new"}


__all__ = ["scan", "list_topics", "add_paper"]
