"""Fill gaps from a paper's front matter, optionally consulting the existing DOI lookup."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from pathlib import PureWindowsPath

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
_ONLINE = ("title", "abstract", "doi", "journal", "year", "authors", "volume", "issue", "pages", "issn", "url")

_PLACEHOLDER_PATTERNS = (
    re.compile(r"^<[^<>]+\.(?:pdf|docx?)>$", re.I),
    re.compile(r"^[^/\\]+\.(?:pdf|docx?)$", re.I),
    re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi\s*[:：]\s*)?10\.\d{4,9}/\S+$", re.I),
    re.compile(r"^(?:arxiv\s*:\s*)?(?:\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?$", re.I),
    re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I),
)
_MANUSCRIPT_COVER = re.compile(
    r"(?im)^\s*(?:--\s*manuscript\s+draft\s*--|manuscript\s+(?:number|id)\s*[:：]|"
    r"powered\s+by\s+editorial\s+manager|scholarone\s+manuscripts)",
)
_PREPRINT_SERVERS = re.compile(
    r"(?i)\b(bioRxiv|medRxiv|EGUsphere|ESS Open Archive|EarthArXiv|Research Square|"
    r"Authorea|Preprints\.org|ChemRxiv|PsyArXiv|SocArXiv|SSRN)\b"
)
_BOILERPLATE_LINE = re.compile(
    r"(?i)^(?:\d{1,4}|page\s+\d+(?:\s+of\s+\d+)?|https?://\S+|doi\s*[:：].*|"
    r"available\s+under\s+a\s+cc.*|\(which\s+was\s+not\s+certified.*|"
    r"(?:bio|med)rxiv\s+preprint.*|powered\s+by\s+editorial\s+manager.*|"
    r"running\s+(?:title|head)\s*[:：].*|article\s+type\s*[:：].*|"
    r"manuscript\s+(?:number|id)\s*[:：].*|--\s*manuscript\s+draft\s*--|"
    r"highlights?|graphical\s+abstract|for\s+peer\s+review.*|"
    r"confidential.*review.*|preprint\s+submitted\s+to.*|"
    r"(?:research\s+)?article|original\s+(?:research|article|paper)|review\s+article|"
    r"short\s+communication|letter|brief\s+communication|editorial|commentary|"
    r"research\s+paper|full\s+length\s+article|manuscript)$"
)
_AFFILIATION_KEYWORD = re.compile(
    r"(?i)\b(?:university|institute|department|laboratory|school|college|center|centre|"
    r"academy|station|hospital|faculty|ministry|bureau|museum|division|survey|china|"
    r"canada|usa|united states|germany|france|japan|uk|australia|email|e-mail|orcid|"
    r"http|www\.|corresponding|address|tel\b|fax\b|abstract|keywords?|introduction|"
    r"manuscript|research|journal|grant|funding|copyright|license)\b"
)
_AFFILIATION_LINE = re.compile(
    r"(?i)^(?:[a-z]|\d{1,2})\s*(?:[.)]|\s+\d{1,2})?\s+"
    r"(?:state|key|school|department|institute|university|college|center|centre|"
    r"laboratory|geological|metrology|faculty|national|chinese|division|program|"
    r"academy|hospital|museum|ministry|bureau|research|northwest|northeast|southwest|"
    r"southeast|qinghai|beijing|wuhan|lanzhou|shanghai|nanjing|chesapeake|environmental)"
)


def is_placeholder_title(title: str, item: dict | None = None) -> bool:
    """Return True when a title is an auto-generated filename, DOI, or empty placeholder."""
    text = (title or "").strip()
    if not text or text == "无标题文献":
        return True
    if any(pattern.fullmatch(text) for pattern in _PLACEHOLDER_PATTERNS):
        return True
    if item:
        doi = _clean_doi(item.get("doi") or "")
        if doi and _clean_doi(text).casefold() == doi.casefold() and len(text) <= len(doi) + 25:
            return True
        low = text.casefold()
        for att in item.get("attachments") or ():
            raw_name = att.get("filename") or att.get("file_path") or ""
            if not raw_name:
                continue
            name = PureWindowsPath(str(raw_name)).name
            stem = PureWindowsPath(name).stem
            if low in {name.casefold(), f"<{name}>".casefold()}:
                return True
            if stem and low == stem.casefold():
                # Keep real multi-word titles that happen to equal the PDF stem.
                cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
                words = text.split()
                if cjk < 6 and (len(words) <= 2 or re.fullmatch(r"[A-Za-z0-9._-]+", text)):
                    return True
    return False


_SUBSUP_CHARS = frozenset("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")


def _normalize_text_preserve_subsup(text: str) -> str:
    """Normalize PDF compatibility glyphs while preserving chemical subscripts/superscripts like CO₂/N₂O."""
    parts = []
    buf = []
    for ch in text:
        if ch in _SUBSUP_CHARS:
            if buf:
                parts.append(unicodedata.normalize("NFKC", "".join(buf)))
                buf.clear()
            parts.append(ch)
        else:
            buf.append(ch)
    if buf:
        parts.append(unicodedata.normalize("NFKC", "".join(buf)))
    return "".join(parts)


def _normalize_page(page: str, *, preserve_subsup: bool = False) -> str:
    raw = (page or "").replace("\r", "").replace("\xad", "").replace("\ufffe", "").replace("\u200b", "").replace("\ufeff", "")
    text = _normalize_text_preserve_subsup(raw) if preserve_subsup else unicodedata.normalize("NFKC", raw)
    return re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", _strip_line_numbers(text))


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


def _clean_inline_line_numbers(text: str) -> str:
    """Remove Word/LaTeX margin line numbers glued into wrapped title/author lines."""
    lines = []
    for raw in text.splitlines():
        line = re.sub(r"^\s*\d{1,3}\s+(?=\S)", "", raw).strip()
        if line:
            lines.append(line)
    return " ".join(lines)


def _valid_title(text: str) -> bool:
    text = " ".join((text or "").split()).strip()
    if not 12 <= len(text) <= 320:
        return False
    if is_placeholder_title(text) or _BOILERPLATE_LINE.match(text):
        return False
    if _HEADINGS.match(text):
        return False
    # Reject email/affiliation lines or long multi-sentence paragraphs.
    if "@" in text or text.count(". ") >= 2:
        return False
    return bool(re.search(r"[A-Za-z\u4e00-\u9fff]{3}", text))


def _extract_editorial_cover(page1: str) -> dict:
    """Parse Editorial Manager / ScholarOne manuscript cover sheets."""
    if not _MANUSCRIPT_COVER.search(page1):
        return {}
    result: dict = {"item_type": "manuscript"}
    ms_match = re.search(r"(?im)^\s*Manuscript\s+(?:Number|ID)\s*[:：]\s*([A-Za-z0-9_./-]+)", page1)
    art_match = re.search(r"(?im)^\s*Article\s+Type\s*[:：]\s*([^\n]+)", page1)
    extra_parts = []
    if ms_match:
        extra_parts.append(f"Manuscript Number: {ms_match[1].strip()}")
    if art_match:
        extra_parts.append(f"Article Type: {' '.join(art_match[1].split())}")
    if extra_parts:
        result["extra"] = " · ".join(extra_parts)

    marker = re.search(
        r"(?im)^\s*(?:--\s*Manuscript\s+Draft\s*--|Manuscript\s+(?:Number|ID)\s*[:：]|Article\s+Type\s*[:：])",
        page1,
    )
    if marker:
        head_lines = [line.strip() for line in page1[:marker.start()].splitlines() if line.strip()]
        head_lines = [line for line in head_lines if not re.fullmatch(r"\d{1,4}", line)]
        if len(head_lines) >= 2:
            first = head_lines[0]
            rest = " ".join(head_lines[1:])
            # Editorial Manager cover sheets place the journal name on line 1 and the title directly below.
            if (2 <= len(first) <= 90 and not first.endswith(".")
                    and len(first.split()) <= 10 and _valid_title(rest)):
                result["journal"] = first
                result["title"] = rest
            else:
                combined = " ".join(head_lines)
                if _valid_title(combined):
                    result["title"] = combined
        elif len(head_lines) == 1 and _valid_title(head_lines[0]):
            result["title"] = head_lines[0]
    if "title" not in result:
        if m := re.search(r"(?im)^\s*(?:Manuscript\s+)?Title\s*[:：]\s*(.+?)(?=\n\s*(?:Authors?|Manuscript|Article|Keywords?|Abstract)\b|\n\n|$)", page1, re.S):
            candidate = " ".join(m[1].split())
            if _valid_title(candidate):
                result["title"] = candidate
    return result


def _extract_preprint_info(page1: str) -> dict:
    """Detect preprint server banners (bioRxiv, medRxiv, arXiv, EGUsphere, etc.)."""
    result: dict = {}
    if m := re.search(
        r"(?i)\b(bioRxiv|medRxiv)\s+preprint\s+doi\s*:\s*(?:https?://doi\.org/)?(10\.\d{4,9}/[^\s;]+)"
        r"(?:[^\n]*?posted\s+[A-Za-z]+\s+\d{1,2},?\s+(\d{4}))?",
        page1,
    ):
        result["item_type"] = "preprint"
        result["journal"] = m[1]
        if m[2]:
            result["doi"] = _clean_doi(m[2]).casefold()
        if m[3]:
            result["year"] = int(m[3])
        return result
    if m := re.search(r"(?i)\barXiv\s*:\s*(\d{4}\.\d{4,5}(?:v\d+)?)\s*(?:\[[^\]]+\])?(?:\s+\d{1,2}\s+[A-Za-z]{3,9}\s+(\d{4}))?", page1):
        result["item_type"] = "preprint"
        result["journal"] = "arXiv"
        if m[2]:
            result["year"] = int(m[2])
        return result
    if m := re.search(r"(?im)^\s*Preprint\s+submitted\s+to\s+([A-Za-z][^\n.;]{1,80})", page1):
        result["item_type"] = "preprint"
        result["journal"] = " ".join(m[1].split())
        return result
    if m := re.search(r"(?im)^\s*(?:Manuscript\s+)?(?:Submitted\s+to|Under\s+review\s+(?:at|in))\s+([A-Za-z][^\n.;]{1,80})", page1):
        result["item_type"] = "manuscript"
        result["journal"] = " ".join(m[1].split())
        return result
    if m := _PREPRINT_SERVERS.search(page1):
        if re.search(r"(?i)\b(?:preprint|posted|not\s+certified\s+by\s+peer\s+review|in\s+review|doi)\b", page1):
            result["item_type"] = "preprint"
            result["journal"] = m[1]
    return result


def _detect_affiliation_letters(page_text: str) -> set[str]:
    raw_letters: set[str] = set()
    for line in page_text.splitlines():
        stripped = line.strip()
        if m := re.match(r"^([a-z])(?:\s*\.\s*|\s+\d{1,3}\s+)(.+)$", stripped):
            if _AFFILIATION_KEYWORD.search(m[2]) or _AFFILIATION_LINE.match(stripped):
                raw_letters.add(m[1])
    # Keep only the contiguous sequence starting at 'a' (a, b, c, ...) to prevent stray matches.
    letters: set[str] = set()
    for code in range(ord("a"), ord("m")):
        ch = chr(code)
        if ch in raw_letters:
            letters.add(ch)
        elif letters:
            break
    return letters


def _looks_like_person(name: str) -> bool:
    name = " ".join(name.split()).strip(" ,.;:()[]")
    if not 2 <= len(name) <= 50:
        return False
    if any(ch in name for ch in "@/:;=<>[]{}()"):
        return False
    if _AFFILIATION_KEYWORD.search(name):
        return False
    if re.fullmatch(r"[\u4e00-\u9fff·]{2,6}", name):
        return True
    words = [w for w in re.split(r"[\s-]+", name) if w]
    if not 2 <= len(words) <= 5:
        return False
    # Person names start with uppercase letters (allowing initials like L. or particles like van/de).
    particles = {"van", "von", "de", "del", "della", "da", "di", "la", "le", "el", "al", "bin", "ibn"}
    return all(w[0].isupper() or w.lower() in particles for w in words if w[0].isalpha())


def _parse_authors_block(block: str, page_text: str) -> tuple[list[str], str]:
    """Parse an author block with PDF-flattened superscripts like 'Hualiang Zhua, b, Xianwei Zhanga*'."""
    if not block or not block.strip():
        return [], ""
    aff_letters = _detect_affiliation_letters(page_text)
    cleaned = re.sub(r"\s*\n\s*", " ", block)
    # Remove stray Word line numbers sitting before commas or end of block.
    cleaned = re.sub(r"(?<=\S)\s+\d{1,3}(?=\s*(?:,|$))", "", cleaned)
    cleaned = re.sub(r"^\s*\d{1,3}\s+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;.")
    if not cleaned:
        return [], ""

    # Mark tokens whose affiliation suffix was already stripped with \x01 so we never strip a letter twice.
    list_has_letter_affs = False

    def _replace_multi_aff(match: re.Match) -> str:
        nonlocal list_has_letter_affs
        list_has_letter_affs = True
        star = "*" if re.search(r"[*†✉]", match[0]) else ""
        return "\x01" + star

    cleaned = re.sub(
        r"(?<=[a-z])([a-z](?:\s*,\s*[a-z])+(?:\s*,?\s*[*†✉])?)(?=\s*(?:,|and\b|&|$))",
        _replace_multi_aff,
        cleaned,
    )
    # Handle single affiliation letter with corresponding marker like 'Xianwei Zhanga*'.
    def _replace_star_aff(match: re.Match) -> str:
        nonlocal list_has_letter_affs
        letter = match[1]
        if letter in aff_letters or list_has_letter_affs:
            list_has_letter_affs = True
            return "\x01*"
        return match[0]

    cleaned = re.sub(r"(?<=[a-z])([a-z])\s*[*†✉](?=\s*(?:,|and\b|&|$))", _replace_star_aff, cleaned)
    # Remove numeric superscripts like '1,2,*'.
    cleaned = re.sub(r"(?<=[A-Za-z\u4e00-\u9fff])\s*\d+(?:\s*,\s*\d+)*(?=\s*(?:[*†✉]|,|and\b|&|$))", "\x01", cleaned)

    raw_tokens = re.split(r"\s*(?:,|;|\band\b|&)\s*", cleaned)
    if not list_has_letter_affs and aff_letters:
        # Check if almost all tokens end with a known affiliation letter attached after a lowercase letter.
        hits = sum(
            1 for tok in raw_tokens
            if "\x01" not in tok and (s := tok.strip(" *†✉")) and len(s) >= 4 and s[-1] in aff_letters and s[-2].islower()
        )
        if len(raw_tokens) >= 2 and hits >= max(2, int(len(raw_tokens) * 0.7)):
            list_has_letter_affs = True

    authors: list[str] = []
    corresponding = ""
    for raw in raw_tokens:
        token = raw.strip()
        if not token:
            continue
        already_stripped = "\x01" in token
        is_corr = bool(re.search(r"[*†✉]", token))
        token = re.sub(r"[\x01*†✉]+", "", token).strip()
        # Strip numeric superscripts left at the end.
        token = re.sub(r"\s*\d+(?:\s*,\s*\d+)*$", "", token).strip()
        # Strip a single trailing affiliation letter only if this token hasn't already been stripped.
        if (not already_stripped and list_has_letter_affs and aff_letters
                and len(token) >= 4 and token[-1] in aff_letters and token[-2].islower()):
            candidate = token[:-1].strip()
            if _looks_like_person(candidate):
                token = candidate
        if _looks_like_person(token):
            if token not in authors:
                authors.append(token)
            if is_corr and not corresponding:
                corresponding = token
    return authors, corresponding


def _extract_corresponding_author(pages: list[str], authors: list[str]) -> str:
    for page in pages:
        for match in re.finditer(
            r"(?im)^[ \t]*(?:\d{1,3}[ \t]+)?[*†✉]?\s*(?:Corresponding\s+Authors?|通讯作者)\s*[:：]\s*([^\n]+)",
            page,
        ):
            raw = match[1].strip()
            raw = re.split(r"\s*(?:;|E-?mail\s*[:：]|\(|\[)", raw, maxsplit=1, flags=re.I)[0]
            raw = re.sub(r",?\s*(?:Ph\.?\s*D\.?|M\.?\s*D\.?|Prof(?:essor)?\.?|Dr\.?|Associate\s+Professor|Assistant\s+Professor)\b.*", "", raw, flags=re.I)
            candidate = raw.strip(" ,.;:*†✉")
            if authors:
                for author in authors:
                    if author.casefold() in candidate.casefold() or candidate.casefold() == author.casefold():
                        return author
            if _looks_like_person(candidate):
                return candidate
    return ""


def _looks_like_author_line(line: str, known_authors: tuple[str, ...] = ()) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 220:
        return False
    if re.match(r"(?i)^authors?\s*[:：]", stripped):
        return True
    if stripped.startswith(","):
        return True
    if known_authors:
        for author in known_authors[:3]:
            surname = author.split(",")[0].strip() if "," in author else author.split()[-1]
            if len(surname) >= 3 and re.search(rf"\b{re.escape(surname)}", stripped, re.I):
                return True
    # Comma-separated capitalized names or trailing superscript markers like 'a,b' / '1,2' / '*'.
    if re.search(r"[A-Z][a-z]+[a-z](?:\s*,\s*[a-z])+(?:\s*,?\s*[*†✉])?", stripped):
        return True
    if re.search(r"[A-Z][a-z]+(?:\d+(?:,\d+)*|[*†✉])", stripped):
        return True
    parts = [p.strip(" *†✉0123456789") for p in stripped.split(",") if p.strip()]
    if len(parts) >= 2 and all(_looks_like_person(p) for p in parts[:3]):
        return True
    return False


def _extract_title_page_fields(pages: list[str], *, known_title: str = "",
                               known_authors: tuple[str, ...] = ()) -> dict:
    """Extract title and authors from manuscript/preprint title pages (pages 1-3)."""
    result: dict = {}
    norm_known = re.sub(r"\W+", "", known_title.casefold()) if known_title else ""

    for page_index, page in enumerate(pages):
        lines = [line.strip() for line in page.splitlines()]
        # 1. Explicit 'Title:' / 'Authors:' labels (common on manuscript title pages).
        if not known_title and "title" not in result:
            if m := re.search(
                r"(?im)^[ \t]*(?:\d{1,3}[ \t]+)?(?:Title|标题|题目)\s*[:：]\s*(.+?)"
                r"(?=\n[ \t]*(?:\d{1,3}[ \t]+)?(?:Authors?|Running|Keywords?|Abstract|摘要|作者|\*Corresponding)\b|\n\n|\Z)",
                page, re.S,
            ):
                candidate = _clean_inline_line_numbers(m[1])
                if _valid_title(candidate):
                    result["title"] = candidate
                    known_title = candidate
                    norm_known = re.sub(r"\W+", "", known_title.casefold())

        if "authors" not in result and not known_authors:
            if m := re.search(
                r"(?im)^[ \t]*(?:\d{1,3}[ \t]+)?Authors?\s*[:：]\s*(.+?)"
                r"(?=\n[ \t]*(?:\d{1,3}[ \t]+)?(?:\*?\s*Corresponding|All\s+Author|Affiliations?|Abstract|Keywords?|[a-z]\.\s+[A-Z]|\d+\.\s+[A-Z])|\n\n|\Z)",
                page, re.S,
            ):
                authors, corr = _parse_authors_block(m[1], page)
                if authors:
                    result["authors"] = authors
                    if corr:
                        result["corresponding_author"] = corr

        # 2. Unlabelled title + author block on page 1 (preprints / line-numbered manuscripts)
        #    or on a subsequent title page that repeats the cover-sheet title.
        non_empty = [line for line in lines if line]
        if not non_empty:
            continue
        if page_index == 0 and not _MANUSCRIPT_COVER.search(page) and not known_title and "title" not in result:
            title_lines: list[str] = []
            author_start = -1
            for idx, line in enumerate(non_empty):
                if _HEADINGS.match(line) or _AFFILIATION_LINE.match(line):
                    break
                if _BOILERPLATE_LINE.match(line):
                    if title_lines:
                        break
                    continue
                if title_lines and _looks_like_author_line(line, known_authors):
                    author_start = idx
                    break
                # Stop before a line that looks like a single author with trailing affiliation letter right after title.
                if (title_lines and idx + 1 < len(non_empty) and non_empty[idx + 1].startswith(",")
                        and len(line.split()) <= 4 and line[0].isupper()):
                    author_start = idx
                    break
                title_lines.append(line)
                if len(title_lines) >= 4:
                    break
            candidate = _clean_inline_line_numbers("\n".join(title_lines))
            if _valid_title(candidate):
                result["title"] = candidate
                known_title = candidate
                norm_known = re.sub(r"\W+", "", known_title.casefold())
                if author_start != -1 and "authors" not in result and not known_authors:
                    author_lines = []
                    for line in non_empty[author_start:]:
                        if _HEADINGS.match(line) or _AFFILIATION_LINE.match(line) or _BOILERPLATE_LINE.match(line):
                            break
                        if re.match(r"(?i)^(?:\d{1,3}\s+)?(?:[a-z]\s+\d+\s+[A-Z]|[*†✉]?\s*Corresponding|All\s+Author)", line):
                            break
                        author_lines.append(line)
                        if len(author_lines) >= 12:
                            break
                    authors, corr = _parse_authors_block("\n".join(author_lines), page)
                    if authors:
                        result["authors"] = authors
                        if corr:
                            result["corresponding_author"] = corr

        elif page_index > 0 and norm_known and "authors" not in result and not known_authors:
            # Check if this page starts by repeating the cover-sheet title (Editorial Manager Title Page).
            head_joined = ""
            end_idx = -1
            for idx, line in enumerate(non_empty[:6]):
                if re.fullmatch(r"\d{1,4}", line):
                    continue
                head_joined = (head_joined + " " + re.sub(r"^\d{1,3}\s+", "", line)).strip()
                norm_head = re.sub(r"\W+", "", head_joined.casefold())
                if norm_head == norm_known or (len(norm_known) >= 25 and norm_known in norm_head):
                    end_idx = idx + 1
                    break
            if end_idx != -1:
                author_lines = []
                for line in non_empty[end_idx:]:
                    if _HEADINGS.match(line) or _AFFILIATION_LINE.match(line):
                        break
                    if re.match(r"(?i)^(?:\d{1,3}\s+)?(?:[a-z]\s+\d+\s+[A-Z]|[a-z]\.\s+[A-Z]|[*†✉]?\s*Corresponding|All\s+Author)", line):
                        break
                    author_lines.append(line)
                    if len(author_lines) >= 10:
                        break
                authors, corr = _parse_authors_block("\n".join(author_lines), page)
                if authors:
                    result["authors"] = authors
                    if corr:
                        result["corresponding_author"] = corr

    if "corresponding_author" not in result:
        corr = _extract_corresponding_author(pages, result.get("authors") or list(known_authors))
        if corr:
            result["corresponding_author"] = corr
    return result


def front_matter(pages: list[str], *, extract_header: bool = False,
                 known_authors: tuple[str, ...] = ()) -> dict:
    """Extract labelled metadata from front matter, plus manuscript/preprint headers when requested."""
    if not pages:
        return {}
    normalized = [_normalize_page(page) for page in pages]
    text = "\n".join(normalized)
    matches = list(_HEADINGS.finditer(text))
    fields: dict = {}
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

    if extract_header:
        preserved = [_normalize_page(page, preserve_subsup=True) for page in pages]
        cover = _extract_editorial_cover(preserved[0])
        preprint = _extract_preprint_info(preserved[0]) if not cover else {}
        header = {**preprint, **cover}
        page_fields = _extract_title_page_fields(
            preserved,
            known_title=header.get("title", ""),
            known_authors=known_authors,
        )
        for key, value in {**header, **page_fields}.items():
            if value and key not in fields:
                fields[key] = value
    return fields


def _layout_title(blocks: list[dict]) -> str:
    """Fallback title extraction from page-1 layout blocks when text heuristics find none."""
    candidates = []
    for block in blocks:
        if block.get("kind") not in ("heading", "paragraph"):
            continue
        if block.get("y", 1.0) > 0.45:
            continue
        text = _clean_inline_line_numbers(unicodedata.normalize("NFKC", block.get("text") or ""))
        if not _valid_title(text) or _looks_like_author_line(text):
            continue
        candidates.append((block.get("font_size_norm", 0.0), -block.get("y", 1.0), text))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][2]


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


def needs_local_metadata(item: dict) -> bool:
    """Return True if an item with a local PDF is missing key metadata or has a placeholder title."""
    if not item or item.get("trashed") or not main_pdf(item):
        return False
    if is_placeholder_title(item.get("title", ""), item):
        return True
    return any(not item.get(key) for key in ("abstract", "doi", "tags", "journal", "authors"))


def fill_missing(store, item, cancel, *, online=False, settings=None):
    updates, origins = {}, {}
    lookup_failed = False
    file = main_pdf(item)
    placeholder_title = is_placeholder_title(item.get("title", ""), item)
    needs_pdf = (
        placeholder_title
        or any(not item.get(key) for key in ("abstract", "doi", "tags", "journal", "authors", "corresponding_author"))
        or (item.get("item_type") in ("", "journalArticle") and not item.get("doi"))
    )
    if file and needs_pdf:
        try:
            pages = pdf_layout.extract_pdf_page_texts(file["file_path"], max_pages=3, cancel_event=cancel)
            local = front_matter(
                pages,
                extract_header=True,
                known_authors=tuple(item.get("authors") or ()),
            )
        except (pdf_layout.PdfLayoutError, OSError, RuntimeError):
            pages, local = [], {}
        # Avoid merging front matter from a different paper attached by mistake.
        if not (item.get("doi") and local.get("doi") and _clean_doi(item["doi"]).casefold() != local["doi"]):
            if (not item.get("abstract") and not local.get("abstract") and not cancel.is_set()
                    and pages and local.get("doi", "").startswith("10.1038/")
                    and re.match(r"Article\s+https?://doi\.org/", pages[0], re.I)):
                try:
                    layout = pdf_layout.extract_pdf_page_layout(file["file_path"], 1, include_image=False,
                                                                cancel_event=cancel)
                    if synopsis := _lead_abstract(layout["blocks"]):
                        updates["abstract"] = synopsis
                        origins["abstract"] = "PDF 版式识别"
                except (pdf_layout.PdfLayoutError, OSError, RuntimeError):
                    pass
            if placeholder_title and not local.get("title") and pages and not cancel.is_set():
                try:
                    layout = pdf_layout.extract_pdf_page_layout(file["file_path"], 1, include_image=False,
                                                                cancel_event=cancel)
                    if title := _layout_title(layout["blocks"]):
                        local["title"] = title
                        origins["title"] = "PDF 版式识别"
                except (pdf_layout.PdfLayoutError, OSError, RuntimeError):
                    pass
            for key, value in local.items():
                if not value:
                    continue
                if key == "title":
                    if placeholder_title and not is_placeholder_title(value, item):
                        updates["title"] = value
                        origins.setdefault("title", "PDF")
                elif key == "item_type":
                    if item.get("item_type") in ("", "journalArticle") and value in ("manuscript", "preprint"):
                        updates["item_type"] = value
                        origins["item_type"] = "PDF"
                elif not item.get(key):
                    updates[key] = value
                    origins[key] = "PDF"

    doi = _clean_doi(item.get("doi") or updates.get("doi") or "")
    effective_title = updates.get("title") or ("" if placeholder_title else item.get("title", ""))
    missing = [
        key for key in _ONLINE
        if ((placeholder_title if key == "title" else not item.get(key)) and not updates.get(key))
    ]
    if online and not cancel.is_set() and missing and (doi or effective_title):
        try:
            result = lookup_reference_metadata(doi or effective_title, literature_settings=settings,
                                               allow_online_metrics=False, timeout=6)
        except ConnectorError:
            lookup_failed = True
        else:
            match = (_clean_doi(result.get("doi")).casefold() == doi.casefold() if doi else
                     re.sub(r"\W", "", result["title"].casefold()) == re.sub(r"\W", "", effective_title.casefold()))
            if match:
                for key in missing:
                    if result.get(key):
                        if key == "title" and is_placeholder_title(result[key], item):
                            continue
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
