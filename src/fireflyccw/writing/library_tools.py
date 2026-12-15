"""Writing Agent tools for the shared literature library."""

from __future__ import annotations

import logging
from pathlib import Path

from langchain_core.tools import tool

from .fulltext import FULLTEXT_GUARD, FulltextError, extract_pdf_pages, slice_pages
from .library_store import open_library_store
from .literature import _doi_url, _enrich_metrics, _metrics_text

logger = logging.getLogger(__name__)

_SUMMARY_FIELDS = (
    "id", "title", "title_zh", "first_author", "corresponding_author", "authors",
    "journal", "year", "doi", "doi_url", "impact_factor", "jcr_quartile", "cas_partition",
)


def _library_item(item):
    item = _enrich_metrics(item)
    if doi_url := _doi_url(item.get("doi")):
        return {**item, "doi_url": doi_url}
    return item


def _summary(item):
    item = _library_item(item)
    return {
        **{field: item[field] for field in _SUMMARY_FIELDS if field in item},
        "journal_metrics": _metrics_text(item),
        "attachments": [
            {"filename": entry["filename"], "file_path": entry["file_path"]}
            for entry in item["attachments"]
        ],
    }


def library_tools(data_root: Path, project_id: str = "", *, on_change=None) -> list:
    def run(operation, *, changed=False):
        try:
            with open_library_store(data_root) as store:
                result = {"ok": True, **operation(store)}
        except ValueError as error:
            return {"ok": False, "error": str(error)}
        except Exception:
            logger.exception("Library tool failed")
            return {"ok": False, "error": "无法操作文献库，请检查文献库状态。"}
        if changed and on_change:
            on_change("library")
        return result

    @tool
    def search_literature_library(
        query: str = "", journal: str = "", quartile: str = "", limit: int = 10,
    ) -> dict:
        """检索跨项目共享的本地文献库，含手动添加和 Zotero、EndNote 同步的文献。可按期刊和分区筛选。列出文献时请附上已有的期刊指标和 DOI 链接。"""
        return run(lambda store: {"items": [
            _summary(item) for item in store.search_items(
                query, journal=journal, quartile=quartile, limit=limit,
            )
        ]})

    @tool
    def get_library_item(item_id: str) -> dict:
        """按文献 ID 查看完整元数据、摘要、笔记及附件路径，供核对引文或定位 PDF 使用。"""
        def get(store):
            item = store.get_item(item_id)
            if item is None:
                raise ValueError("文献不存在。")
            item = _library_item(item)
            return {"item": item, "journal_metrics": _metrics_text(item)}

        return run(get)

    @tool
    def add_library_item(
        title: str, title_zh: str = "", authors: list[str] | str | None = None,
        first_author: str = "", corresponding_author: str = "", journal: str = "",
        year: int | None = None, doi: str = "", impact_factor: str = "",
        jcr_quartile: str = "", cas_partition: str = "", abstract: str = "", notes: str = "",
    ) -> dict:
        """将已核实的文献加入共享文献库，关联当前写作项目，自动补全可识别的作者角色和期刊指标。"""
        return run(lambda store: {"item": store.add_item(
            title, title_zh=title_zh, authors=authors, first_author=first_author,
            corresponding_author=corresponding_author, journal=journal, year=year, doi=doi,
            impact_factor=impact_factor, jcr_quartile=jcr_quartile, cas_partition=cas_partition,
            abstract=abstract, notes=notes, project_id=project_id,
        )}, changed=True)

    @tool
    def read_library_pdf(
        item_id: str, page_start: int = 1, page_end: int | None = None,
        keyword: str = "", attachment_id: str = "",
    ) -> dict:
        """按文献 ID 直接精读文献库（含 Zotero、EndNote）本地 PDF，无需复制到项目。可指定附件 ID，默认选首个可读 PDF。页码从 1 开始，默认 4 页、最多 10 页；keyword 在全文定位摘录。"""
        def read(store):
            item = store.get_item(item_id)
            if not item:
                raise ValueError("文献不存在。")
            attachments = item["attachments"]
            if attachment_id:
                attachments = [att for att in attachments if att["id"] == attachment_id]
                if not attachments:
                    raise ValueError("附件不存在或不属于该文献。")
            error = "该文献没有可读取的本地 PDF 附件。"
            for att in attachments:
                path = Path(att["file_path"])
                if att["link_mode"] == "external_url" or path.suffix.lower() != ".pdf":
                    continue
                try:
                    pages = extract_pdf_pages(path)
                except FulltextError as exc:
                    error = str(exc)
                    continue
                except (OSError, RuntimeError):
                    error = "无法读取 PDF，请检查文件及访问权限。"
                    continue
                sliced = slice_pages(pages, page_start=page_start, page_end=page_end, keyword=keyword)
                return {
                    "item_id": item_id, "title": item["title"], "filename": att["filename"],
                    "guard": FULLTEXT_GUARD, **sliced,
                }
            raise ValueError(error)

        return run(read)

    tools = [search_literature_library, get_library_item, add_library_item, read_library_pdf]
    for item in tools:
        item.handle_validation_error = lambda error: {"ok": False, "error": str(error)}
    return tools
