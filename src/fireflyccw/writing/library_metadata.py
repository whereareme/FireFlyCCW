"""Fill gaps from a paper's front matter, optionally consulting the existing DOI lookup."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

from . import pdf_layout
from .library_attachments import attachment_kind
from .library_connectors import ConnectorError, _clean_doi, lookup_reference_metadata


_HEADINGS = re.compile(
    r"(?im)^[ \t]*(?:\d{1,3}[ \t]+)?(?:[1I]\s*[.|、]?\s*)?"
    r"(?:(?P<abstract>a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|摘\s*要|summary)"
    r"|(?P<keys>key[ \t-]*words?|关\s*键\s*[词字])"
    r"|(?P<body>introduction|plain language summary|highlights|引言|前言|绪论|references|参考文献|©|"
    r"available under a CC|powered by editorial manager®?|(?:bio|med)Rxiv preprint|"
    r"received|corresponding author|copyright|"
    r"how to cite|article history|doi|https?://doi\.org))"
    r"(?=[\s:：.。/-]|$)[ \t]*[:：.。-]?[ \t]*"
)
_DOI_MARKER = re.compile(r"(?i)(?:\bdoi\s*[:：/]?\s*|doi\.org/)(10\.\d{4,9}/[^\s<>\"，。；]+)")
_ONLINE = ("abstract", "doi", "journal", "year", "authors", "volume", "issue", "pages", "issn", "url")


def _strip_line_numbers(text):
    lines = text.splitlines()
    labels = [re.match(r"^[ \t]*(\d{1,4})(?:[ \t]+|$)", line) for line in lines]
    start = 0
    while start < len(lines):
        end = start + 1
        if labels[start]:
            while end < len(lines) and labels[end] and int(labels[end][1]) == int(labels[end - 1][1]) + 1:
                end += 1
            if end - start >= 3:
                for i in range(start, end):
                    lines[i] = lines[i][labels[i].end():]
        start = end
    return "\n".join(lines)


def front_matter(pages: list[str]) -> dict:
    """Extract only labelled metadata. Never turn a free-standing paragraph into an abstract."""
    if not pages:
        return {}
    text = unicodedata.normalize("NFKC", "\n".join(pages)).replace("\r", "").replace("\xad", "")
    text = text.replace("\ufffe", "")  # QtPdf's discretionary line-break marker
    text = re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", _strip_line_numbers(text))
    matches = list(_HEADINGS.finditer(text))
    fields = {}
    for index, match in enumerate(matches):
        if match.lastgroup == "body":
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        section = text[match.end():end].strip()
        if match.lastgroup == "abstract" and "abstract" not in fields:
            # Very long, unterminated blocks usually contain the introduction as well.
            value = " ".join(section.split())
            if 30 <= len(value) <= 5000 and (index + 1 < len(matches) or value.endswith((".", "。"))):
                fields["abstract"] = value
        elif match.lastgroup == "keys" and len(section) <= 450:
            words = [word.strip(" \t•·") for word in re.split(r"[,;；，\n|•·]", section)]
            tags = list(dict.fromkeys(word for word in words if word))
            if 1 <= len(tags) <= 18 and all(len(word) <= 70 for word in tags):
                fields["tags"] = tags
    # Only trust a unique labelled identifier on page one, never a DOI in the bibliography.
    first = re.split(r"(?im)^\s*(?:references|参考文献)\s*$", pages[0])[0]
    dois = {_clean_doi(token).casefold() for token in _DOI_MARKER.findall(first)}
    if len(dois) == 1:
        fields["doi"] = dois.pop()
    return fields


def _lead_abstract(blocks):
    """Match an unlabelled synopsis above the two-column article body."""
    paragraphs = [b for b in blocks if b["kind"] == "paragraph" and len(b["text"]) > 250]
    if len(paragraphs) < 3:
        return ""
    lead, left, right = paragraphs[:3]
    if (lead["w"] > .5 and lead["y"] + lead["h"] <= min(left["y"], right["y"])
            and left["x"] < .25 and right["x"] > .45 and abs(left["y"] - right["y"]) < .04
            and lead["font_size_norm"] > 1.08 * max(left["font_size_norm"], right["font_size_norm"])
            and 400 <= len(lead["text"]) <= 4000 and lead["text"].endswith(".")):
        return lead["text"]
    return ""


def main_pdf(item):
    primary = item.get("primary_attachment_id")
    return next((file for file in item["attachments"] if (not primary or file["id"] == primary)
                 and attachment_kind(file) == "pdf"), None)


def fill_missing(store, item, cancel, *, online=False, settings=None):
    updates, origins = {}, {}
    lookup_failed = False
    file = main_pdf(item)
    if file and any(not item.get(key) for key in ("abstract", "doi", "tags")):
        try:
            pages = pdf_layout.extract_pdf_page_texts(file["file_path"], max_pages=2, cancel_event=cancel)
            local = front_matter(pages)
        except (pdf_layout.PdfLayoutError, OSError, RuntimeError):
            local = {}
        # Avoid merging front matter from a different paper attached by mistake.
        if not (item.get("doi") and local.get("doi") and _clean_doi(item["doi"]).casefold() != local["doi"]):
            if (not item.get("abstract") and not local.get("abstract") and not cancel.is_set()
                    and local.get("doi", "").startswith("10.1038/")
                    and re.match(r"Article\s+https?://doi\.org/", pages[0], re.I)):
                try:
                    layout = pdf_layout.extract_pdf_page_layout(file["file_path"], 1, include_image=False,
                                                                cancel_event=cancel)
                    if synopsis := _lead_abstract(layout["blocks"]):
                        updates["abstract"] = synopsis
                        origins["abstract"] = "PDF 版式识别"
                except (pdf_layout.PdfLayoutError, OSError, RuntimeError):
                    pass
            for key, value in local.items():
                if not item.get(key):
                    updates[key] = value
                    origins[key] = "PDF"

    doi = _clean_doi(item.get("doi") or updates.get("doi") or "")
    missing = [key for key in _ONLINE if not item.get(key) and not updates.get(key)]
    if online and not cancel.is_set() and missing and (doi or item.get("title")):
        try:
            result = lookup_reference_metadata(doi or item["title"], literature_settings=settings,
                                               allow_online_metrics=False, timeout=6)
        except ConnectorError:
            lookup_failed = True
        else:
            match = (_clean_doi(result.get("doi")).casefold() == doi.casefold() if doi else
                     re.sub(r"\W", "", result["title"].casefold()) == re.sub(r"\W", "", item["title"].casefold()))
            if match:
                for key in missing:
                    if result.get(key):
                        updates[key] = result[key]
                        origins[key] = "在线检索"
            else:
                lookup_failed = True
    changed = store.fill_item_metadata(item, updates, origins) if updates and not cancel.is_set() else []
    return changed, lookup_failed


def enrich_items(store, ids, cancel, progress, *, online=False, settings=None):
    totals = Counter()
    updated = failed = 0
    try:
        for index, item_id in enumerate(ids, 1):
            if cancel.is_set():
                break
            item = store.get_item(item_id)
            if item and not item["trashed"]:
                changes, lookup_failed = fill_missing(store, item, cancel, online=online, settings=settings)
                updated += bool(changes)
                failed += lookup_failed
                totals.update(changes)
            if index % 10 == 0 or index == len(ids):
                progress({"done": index, "updated": updated})
    finally:
        pdf_layout.close_thread_pdf_documents()
    return {"updated": updated, "fields": dict(totals), "lookup_failed": failed}
