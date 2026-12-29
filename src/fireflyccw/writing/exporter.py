"""Markdown export for writing projects."""

from __future__ import annotations

import base64
import html
import mimetypes
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Literal

from fireflyccw.review.documents import MAX_BYTES, decode

try:
    from markdown_it import MarkdownIt
except ImportError:  # pragma: no cover - dependency is declared in pyproject.toml
    MarkdownIt = None


PRESETS = ("academic", "novel", "modern")
ENGINES = ("auto", "builtin", "pandoc")
FORMATS = ("docx", "pdf")
_FRONTMATTER = re.compile(r"\A(?:\ufeff)?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_FORMULA = re.compile(r"\$\$[\s\S]+?\$\$|\$(?!\s)[^$\n]+?\$")
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def _cn_number(value: str) -> int | None:
    if not value or not all(char in _CN_DIGITS or char in _CN_UNITS for char in value):
        return None
    total = section = number = 0
    for char in value:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        else:
            unit = _CN_UNITS[char]
            if unit >= 10000:
                section = (section + number) * unit
                total += section
                section = number = 0
            else:
                section += (number or 1) * unit
                number = 0
    return total + section + number


def _natural_key(path: Path):
    text = path.stem.lower()
    chapter = re.search(r"(?:第\s*)?([零〇一二两三四五六七八九十百千万]+|[0-9]+)\s*章", text)
    if chapter:
        raw = chapter.group(1)
        number = int(raw) if raw.isdigit() else _cn_number(raw)
        return (1, number if number is not None else 999999, _natural_parts(text))
    special = next((0 for name in ("序章", "楔子", "前言", "序言") if name in text), None)
    if special is not None:
        return (0, 0, _natural_parts(text))
    return (2, 0, _natural_parts(text))


def _natural_parts(text: str):
    return tuple((0, int(part)) if part.isdigit() else (1, part)
                 for part in re.split(r"(\d+)", text) if part)


def _path_natural_key(path: Path, root: Path):
    return tuple(_natural_key(Path(part)) for part in path.relative_to(root).parts)


def _safe_relative(root: Path, value: str | Path) -> Path:
    raw = str(value)
    if "\x00" in raw or "\\" in raw or ":" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise ValueError("请使用当前项目内的 POSIX 路径，不能包含 ..、反斜杠或盘符。")
    path = root / raw.lstrip("/")
    _assert_no_reparse_within_root(root, path)
    path = path.resolve()
    if not path.is_relative_to(root):
        raise ValueError("导出源必须位于当前项目目录内。")
    return path


def _is_link_or_reparse(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _assert_no_reparse_within_root(root: Path, target: Path):
    root = Path(root).resolve()
    target = Path(target)
    try:
        relative = target.relative_to(root)
    except ValueError:
        raise ValueError("路径必须位于当前项目目录内。") from None
    if _is_link_or_reparse(root):
        raise ValueError("路径不能经过符号链接或 Windows 重解析点。")
    current = root
    for part in relative.parts:
        current /= part
        if current.exists() and _is_link_or_reparse(current):
            raise ValueError("路径不能经过符号链接或 Windows 重解析点。")
    try:
        if not target.resolve().is_relative_to(root):
            raise ValueError("路径必须位于当前项目目录内。")
    except OSError:
        raise ValueError("路径无法安全解析。") from None


def _read_markdown(path: Path) -> tuple[str, dict[str, str]]:
    text, _ = decode(path.read_bytes())
    match = _FRONTMATTER.match(text)
    metadata: dict[str, str] = {}
    if match:
        for line in match.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip() in {"title", "author", "subtitle"}:
                metadata[key.strip()] = value.strip().strip("\"'")
        text = text[match.end():]
    return text, metadata


def collect_sources(files_root: Path, source_path: str = "/") -> list[Path]:
    root = Path(files_root).resolve()
    source = _safe_relative(root, source_path)
    _assert_no_reparse_within_root(root, source)
    if not source.exists():
        raise ValueError("导出源不存在。")
    if source.is_file():
        if _is_link_or_reparse(source):
            raise ValueError("导出源不能是符号链接或 Windows 重解析点。")
        if source.suffix.lower() not in {".md", ".markdown"}:
            raise ValueError("导出源必须是 Markdown 文件或文件夹。")
        if source.stat().st_size > MAX_BYTES:
            raise ValueError("Markdown 文件超过 50 MB，无法导出。")
        return [source] if not _is_link_or_reparse(source) else []
    if not source.is_dir():
        raise ValueError("导出源必须是 Markdown 文件或文件夹。")
    found: list[Path] = []
    for current, dirs, files in os.walk(source, topdown=True, followlinks=False):
        current_path = Path(current)
        dirs[:] = sorted(
            name for name in dirs
            if not name.startswith(".") and name not in {"skills", "exports"}
            and not _is_link_or_reparse(current_path / name)
            and (current_path / name).resolve().is_relative_to(root)
        )
        for name in files:
            path = current_path / name
            if (name.startswith(".") or _is_link_or_reparse(path)
                    or not path.resolve().is_relative_to(root)
                    or path.suffix.lower() not in {".md", ".markdown"}):
                continue
            try:
                if path.stat().st_size <= MAX_BYTES:
                    found.append(path)
            except OSError:
                continue
    if not found:
        raise ValueError("指定目录中没有可导出的 Markdown 文件。")
    return sorted(found, key=lambda path: _path_natural_key(path, root))


def _markdown() -> "MarkdownIt":
    if MarkdownIt is None:
        raise ValueError("缺少 markdown-it-py，请重新安装项目依赖。")
    return MarkdownIt("gfm-like", {"html": False, "linkify": False}).enable("table").enable("strikethrough")


def _resolve_image_path(root: Path, figures_dir: Path | None, src: str, *,
                        base_dir: Path | None = None) -> Path | None:
    root = root.resolve()
    base_dir = (base_dir or root).resolve()
    if src.startswith("firefly-figure://"):
        name = src.removeprefix("firefly-figure://")
        if not re.fullmatch(r"[0-9a-f]{32}\.png", name):
            return None
        candidate = figures_dir / name if figures_dir else None
        if not candidate:
            return None
        try:
            _assert_no_reparse_within_root(figures_dir.resolve(), candidate)
        except ValueError:
            return None
        path = candidate.resolve()
        if not path.is_file() or not path.is_relative_to(figures_dir.resolve()):
            return None
    else:
        if re.match(r"^[a-z]+://", src, re.I):
            return None
        candidate = root / src.lstrip("/") if src.startswith("/") else base_dir / src
        try:
            _assert_no_reparse_within_root(root, candidate)
        except ValueError:
            return None
        path = candidate.resolve()
        if not path.is_file() or not path.is_relative_to(root):
            return None
    return path


def _resolve_image(root: Path, figures_dir: Path | None, src: str, *,
                   base_dir: Path | None = None) -> tuple[bytes, str] | None:
    path = _resolve_image_path(root, figures_dir, src, base_dir=base_dir)
    if path is None:
        return None
    try:
        return path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    except OSError:
        return None


def _missing_image_label(src: str, alt: str | None = None) -> str:
    return alt or ("生成图片" if src.startswith("firefly-figure://") else src) or "未命名图片"


def _inline_runs(paragraph, text: str, *, code_font: str = "Consolas",
                 root: Path | None = None, base_dir: Path | None = None,
                 figures_dir: Path | None = None, east_asia: str = "SimSun",
                 ascii_font: str = "Times New Roman", color: str | None = None,
                 force_bold: bool = False):
    from docx.shared import Inches, Pt
    from docx.shared import RGBColor

    tokens = _markdown().parseInline(text, {})[0].children or []
    bold = italic = strike = code = False
    for token in tokens:
        if token.type == "text":
            run = paragraph.add_run(token.content)
            run.bold, run.italic = force_bold or bold, italic
            run.font.strike = strike
            _set_east_asia(run, east_asia, ascii_font)
            if color:
                run.font.color.rgb = RGBColor.from_string(color)
        elif token.type == "image":
            image = _resolve_image(root, figures_dir, token.attrGet("src") or "", base_dir=base_dir) if root else None
            if image:
                from io import BytesIO
                try:
                    run = paragraph.add_run()
                    _set_east_asia(run, east_asia, ascii_font)
                    run.add_picture(BytesIO(image[0]), width=Inches(5.8))
                except Exception:
                    paragraph.add_run(f"[图片缺失：{_missing_image_label(token.attrGet('src') or '', token.attrGet('alt'))}]")
            else:
                run = paragraph.add_run(f"[图片缺失：{_missing_image_label(token.attrGet('src') or '', token.attrGet('alt'))}]")
                _set_east_asia(run, east_asia, ascii_font)
        elif token.type in {"softbreak", "hardbreak"}:
            run = paragraph.add_run()
            run.add_break()
        elif token.type in {"strong_open", "em_open", "s_open", "code_inline"}:
            if token.type == "code_inline":
                run = paragraph.add_run(token.content)
                run.font.name = code_font
                run.font.size = Pt(9)
                _set_east_asia(run, east_asia, code_font)
                continue
            if token.type == "strong_open":
                bold = True
            elif token.type == "em_open":
                italic = True
            else:
                strike = True
        elif token.type in {"strong_close", "em_close", "s_close"}:
            if token.type == "strong_close":
                bold = False
            elif token.type == "em_close":
                italic = False
            else:
                strike = False
    return paragraph


def _set_east_asia(run, name: str, ascii_name: str | None = None):
    run.font.name = ascii_name or name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.rFonts
    if rfonts is None:
        from docx.oxml import OxmlElement
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    qn = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    rfonts.set(qn + "eastAsia", name)
    rfonts.set(qn + "ascii", ascii_name or name)
    rfonts.set(qn + "hAnsi", ascii_name or name)


def _set_style_font(style, east_asia: str, ascii_name: str):
    style.font.name = ascii_name
    rpr = style._element.get_or_add_rPr()
    rfonts = rpr.rFonts
    if rfonts is None:
        from docx.oxml import OxmlElement
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    qn = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    rfonts.set(qn + "eastAsia", east_asia)
    rfonts.set(qn + "ascii", ascii_name)
    rfonts.set(qn + "hAnsi", ascii_name)


def _shade(paragraph, fill="f3f4f6"):
    from docx.oxml import OxmlElement
    ppr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}fill", fill)
    ppr.append(shd)


def _left_border(paragraph, color="9ca3af", size="12"):
    from docx.oxml import OxmlElement
    ppr = paragraph._p.get_or_add_pPr()
    borders = ppr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pBdr")
    if borders is None:
        borders = OxmlElement("w:pBdr")
        ppr.append(borders)
    left = OxmlElement("w:left")
    left.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "single")
    left.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}sz", size)
    left.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}space", "6")
    left.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}color", color)
    borders.append(left)


def _table_borders(table, academic: bool):
    from docx.oxml import OxmlElement
    tbl_pr = table._tbl.tblPr
    borders = tbl_pr.first_child_found_in("w:tblBorders")
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        tbl_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = borders.find(f"{{http://schemas.openxmlformats.org/wordprocessingml/2006/main}}{edge}")
        if element is None:
            element = OxmlElement(f"w:{edge}")
            borders.append(element)
        element.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val",
                    "single" if edge in {"top", "bottom"} and academic else ("single" if not academic else "nil"))
        element.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}sz",
                    "8" if academic else "4")
        element.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}color",
                    "000000" if academic else "B7B7B7")
    if academic and table.rows:
        for cell in table.rows[0].cells:
            tc_pr = cell._tc.get_or_add_tcPr()
            cell_borders = tc_pr.first_child_found_in("w:tcBorders")
            if cell_borders is None:
                cell_borders = OxmlElement("w:tcBorders")
                tc_pr.append(cell_borders)
            bottom = OxmlElement("w:bottom")
            bottom.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "single")
            bottom.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}sz", "6")
            bottom.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}color", "000000")
            cell_borders.append(bottom)


def _render_docx(markdowns: list[tuple[Path, str, dict[str, str]]], output: Path, *,
                 root: Path, figures_dir: Path | None, preset: str, title: str | None,
                 author: str | None, page_break: bool):
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.shared import Cm, Inches, Pt

    document = Document()
    section = document.sections[0]
    section.top_margin = Cm(2.2 if preset != "novel" else 2.5)
    section.bottom_margin = Cm(2.2 if preset != "novel" else 2.5)
    section.left_margin = Cm(2.4 if preset == "academic" else 2.6)
    section.right_margin = Cm(2.4 if preset == "academic" else 2.6)
    normal = document.styles["Normal"]
    body_east_asia = "SimSun" if preset != "modern" else "Microsoft YaHei"
    body_ascii = "Times New Roman" if preset != "modern" else "Aptos"
    heading_east_asia = "SimHei" if preset != "modern" else "Microsoft YaHei"
    _set_style_font(normal, body_east_asia, body_ascii)
    normal.font.size = Pt(11 if preset == "academic" else 12)
    normal.paragraph_format.line_spacing = 1.5 if preset == "academic" else (1.7 if preset == "novel" else 1.35)
    for level in range(1, 7):
        _set_style_font(document.styles[f"Heading {level}"], heading_east_asia, body_ascii)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = OxmlElement("w:fldSimple")
    field.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}instr", "PAGE")
    footer._p.append(field)
    if title and len(markdowns) > 1:
        cover = document.add_paragraph()
        cover.alignment = WD_ALIGN_PARAGRAPH.CENTER
        cover.paragraph_format.space_before = Cm(7)
        run = cover.add_run(title)
        run.bold = True
        run.font.size = Pt(26)
        _set_east_asia(run, heading_east_asia, body_ascii)
        if author:
            author_p = document.add_paragraph()
            author_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            author_run = author_p.add_run(author)
            author_run.font.size = Pt(13)
            _set_east_asia(author_run, body_east_asia, body_ascii)
        document.add_page_break()

    md = _markdown()
    list_stack = []
    blockquote_depth = 0
    for index, (path, source, metadata) in enumerate(markdowns):
        if index and page_break:
            document.add_page_break()
        tokens = md.parse(source)
        i = 0
        has_h1 = any(t.type == "heading_open" and t.tag == "h1" for t in tokens)
        if len(markdowns) > 1 and not has_h1:
            heading = document.add_heading(metadata.get("title") or path.stem, 1)
            heading.alignment = WD_ALIGN_PARAGRAPH.CENTER if preset == "novel" else WD_ALIGN_PARAGRAPH.LEFT
        while i < len(tokens):
            token = tokens[i]
            if token.type == "heading_open":
                level = int(token.tag[1])
                p = document.add_paragraph(style=f"Heading {min(level, 9)}")
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER if preset == "novel" and level == 1 else WD_ALIGN_PARAGRAPH.LEFT
                _inline_runs(p, tokens[i + 1].content, root=root, base_dir=path.parent,
                             figures_dir=figures_dir, east_asia=heading_east_asia,
                             ascii_font=body_ascii)
                i += 3
                continue
            if token.type == "paragraph_open":
                style = None
                if list_stack:
                    style = "List Number" if list_stack[-1] == "ordered" else "List Bullet"
                p = document.add_paragraph(style=style)
                inline = tokens[i + 1]
                children = inline.children or []
                is_pure_image = bool(children) and all(child.type == "image" for child in children)
                if blockquote_depth:
                    p.paragraph_format.left_indent = Cm(0.8)
                    _shade(p, "eef1f4")
                    _left_border(p)
                elif preset in {"academic", "novel"} and not list_stack and not is_pure_image:
                    p.paragraph_format.first_line_indent = Cm(0.74)
                _inline_runs(p, inline.content, root=root, base_dir=path.parent,
                             figures_dir=figures_dir, east_asia=body_east_asia,
                             ascii_font=body_ascii, color="59636e" if blockquote_depth else None)
                i += 3
                continue
            if token.type == "inline":
                i += 1
                continue
            if token.type == "fence":
                p = document.add_paragraph()
                _shade(p)
                run = p.add_run(token.content.rstrip("\n"))
                _set_east_asia(run, body_east_asia, "Consolas")
                run.font.size = Pt(9)
                i += 1
                continue
            if token.type == "code_block":
                p = document.add_paragraph()
                _shade(p)
                run = p.add_run(token.content.rstrip("\n"))
                _set_east_asia(run, body_east_asia, "Consolas")
                run.font.size = Pt(9)
                i += 1
                continue
            if token.type == "blockquote_open":
                blockquote_depth += 1
                i += 1
                continue
            if token.type == "blockquote_close":
                blockquote_depth = max(0, blockquote_depth - 1)
                i += 1
                continue
            if token.type in {"bullet_list_open", "ordered_list_open"}:
                list_stack.append("ordered" if token.type == "ordered_list_open" else "bullet")
                i += 1
                continue
            if token.type in {"bullet_list_close", "ordered_list_close"}:
                if list_stack:
                    list_stack.pop()
                i += 1
                continue
            if token.type == "list_item_close":
                i += 1
                continue
            if token.type == "hr":
                p = document.add_paragraph("────────────────")
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                i += 1
                continue
            if token.type == "table_open":
                rows, row, header_row = [], [], False
                i += 1
                while i < len(tokens) and tokens[i].type != "table_close":
                    if tokens[i].type == "tr_open":
                        row = []
                        header_row = False
                    elif tokens[i].type in {"th_open", "td_open"}:
                        is_header = tokens[i].type == "th_open"
                        row.append((tokens[i + 1].content, is_header))
                        header_row = header_row or is_header
                        i += 2
                    elif tokens[i].type == "tr_close":
                        rows.append(row)
                    i += 1
                if rows:
                    table = document.add_table(rows=len(rows), cols=max(map(len, rows)))
                    if preset != "academic":
                        table.style = "Table Grid"
                    _table_borders(table, preset == "academic")
                    for r, values in enumerate(rows):
                        for c, (value, is_header) in enumerate(values):
                            _inline_runs(table.cell(r, c).paragraphs[0], value, root=root, base_dir=path.parent,
                                         figures_dir=figures_dir, east_asia=body_east_asia,
                                         ascii_font=body_ascii, force_bold=is_header)
                i += 1
                continue
            if token.type == "image":
                image = _resolve_image(root, figures_dir, token.attrGet("src") or "", base_dir=path.parent)
                if image:
                    from io import BytesIO
                    p = document.add_paragraph()
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    try:
                        run = p.add_run()
                        _set_east_asia(run, body_east_asia, body_ascii)
                        run.add_picture(BytesIO(image[0]), width=Inches(5.8))
                    except Exception:
                        document.add_paragraph(
                            f"[图片缺失：{_missing_image_label(token.attrGet('src') or '', token.attrGet('alt'))}]"
                        )
                    if token.attrGet("alt"):
                        caption = document.add_paragraph(token.attrGet("alt"))
                        caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        _set_east_asia(caption.runs[0], body_east_asia, body_ascii)
                else:
                    document.add_paragraph(
                        f"[图片缺失：{_missing_image_label(token.attrGet('src') or '', token.attrGet('alt'))}]"
                    )
                i += 1
                continue
            i += 1
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".export-", suffix=output.suffix, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        document.save(temporary)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def _html(markdowns, *, root: Path, figures_dir: Path | None, preset: str, title: str | None, author: str | None, page_break: bool):
    body = []
    if title and len(markdowns) > 1:
        body.append(f'<section class="cover"><h1>{html.escape(title)}</h1><p>{html.escape(author or "")}</p></section>')
    md = _markdown()
    for index, (path, source, metadata) in enumerate(markdowns):
        if index and page_break:
            body.append('<div class="chapter-break"></div>')
        if len(markdowns) > 1 and not re.search(r"(?m)^\s*#\s+", source):
            body.append(f'<h1 class="chapter-title">{html.escape(metadata.get("title") or path.stem)}</h1>')
        def render_image(tokens, index, options, env):
            token = tokens[index]
            src = token.attrGet("src") or ""
            alt = token.attrGet("alt") or ""
            image = _resolve_image(root, figures_dir, src, base_dir=path.parent)
            if not image:
                return f'<span class="missing-image">[图片缺失：{html.escape(_missing_image_label(src, alt))}]</span>'
            encoded = base64.b64encode(image[0]).decode("ascii")
            return f'<img src="data:{image[1]};base64,{encoded}" alt="{html.escape(alt)}">'
        md.renderer.rules["image"] = render_image
        rendered = md.render(source)
        body.append(rendered)
    font = "'Noto Serif CJK SC', SimSun, serif" if preset != "modern" else "Aptos, Arial, sans-serif"
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 20mm 18mm; }}
body {{ font-family: {font}; font-size: 11pt; line-height: {1.65 if preset == "novel" else 1.5}; color: #111; }}
h1, h2, h3, h4, h5, h6 {{ break-after: avoid; }}
pre, table, blockquote {{ break-inside: avoid; }}
pre {{ background: #f3f4f6; padding: 8px; white-space: pre-wrap; font-family: Consolas, monospace; }}
blockquote {{ border-left: 3px solid #aaa; margin: 1em 0; padding-left: 1em; color: #555; }}
table {{ border-collapse: collapse; width: 100%; }} th, td {{ border: 1px solid #bbb; padding: 4px; }}
img {{ max-width: 100%; max-height: 220mm; }} .chapter-break {{ break-before: page; }}
.cover {{ break-after: page; text-align: center; padding-top: 70mm; }} .cover h1 {{ font-size: 26pt; }}
.chapter-title {{ text-align: {"center" if preset == "novel" else "left"}; }}
</style></head><body>{''.join(body)}</body></html>"""


from PySide6.QtCore import QObject, Qt, Signal, Slot


class _PdfDispatcher(QObject):
    request = Signal(object)

    def __init__(self):
        super().__init__()
        self.request.connect(self._render, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _render(self, job):
        from PySide6.QtCore import QMarginsF, QTimer, QUrl
        from PySide6.QtGui import QPageLayout, QPageSize
        from PySide6.QtWebEngineCore import QWebEnginePage

        page = QWebEnginePage()
        job["page"] = page
        done = False

        def cleanup():
            nonlocal done
            if done:
                return
            done = True
            timer.stop()
            job["page"] = None
            page.deleteLater()

        def finish(ok):
            if done:
                return
            if not ok:
                job["error"] = "PDF HTML 加载失败。"
                job["event"].set()
                cleanup()
                return
            layout = QPageLayout(QPageSize(QPageSize.PageSizeId.A4),
                                 QPageLayout.Orientation.Portrait, QMarginsF(0, 0, 0, 0))
            page.printToPdf(lambda data: (
                None if done else (job.update(data=bytes(data)), job["event"].set(), cleanup())
            ), layout)

        timer = QTimer(page)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: (
            None if done else (job.setdefault("error", "PDF 渲染超时，请缩小文稿后重试。"), job["event"].set(), cleanup())
        ))
        timer.start(int(max(1.0, float(job.get("timeout", 45.0))) * 1000))
        page.loadFinished.connect(finish)
        page.setHtml(job["html"], QUrl.fromLocalFile(str(job["base"])))


_PDF_DISPATCHER = None
_PDF_DISPATCHER_LOCK = threading.Lock()


def _get_pdf_dispatcher(app):
    global _PDF_DISPATCHER
    with _PDF_DISPATCHER_LOCK:
        if _PDF_DISPATCHER is None:
            _PDF_DISPATCHER = _PdfDispatcher()
        if _PDF_DISPATCHER.thread() != app.thread():
            _PDF_DISPATCHER.moveToThread(app.thread())
        return _PDF_DISPATCHER


def _print_page(html_text: str, base: Path, timeout: float) -> bytes:
    from PySide6.QtCore import QEventLoop, QMarginsF, QTimer, QUrl
    from PySide6.QtGui import QPageLayout, QPageSize
    from PySide6.QtWebEngineCore import QWebEnginePage

    page = QWebEnginePage()
    loop = QEventLoop()
    result: dict[str, object] = {}
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)

    def finish(ok):
        if not ok:
            result["error"] = "PDF HTML 加载失败。"
            loop.quit()
            return
        layout = QPageLayout(QPageSize(QPageSize.PageSizeId.A4),
                             QPageLayout.Orientation.Portrait, QMarginsF(0, 0, 0, 0))
        page.printToPdf(lambda data: (result.update(data=bytes(data)), loop.quit()), layout)

    page.loadFinished.connect(finish)
    page.setHtml(html_text, QUrl.fromLocalFile(str(base)))
    timer.start(int(timeout * 1000))
    loop.exec()
    page.deleteLater()
    if timer.isActive():
        timer.stop()
    if result.get("error"):
        raise ValueError(str(result["error"]))
    if not result.get("data"):
        raise ValueError("PDF 渲染超时，请缩小文稿后重试。")
    return result["data"]


def _render_pdf(html_text: str, base: Path, timeout: float = 45.0) -> bytes:
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        raise ValueError("PDF 导出需要已启动的 Qt GUI 应用。")
    if threading.current_thread() is threading.main_thread():
        return _print_page(html_text, base, timeout)
    event = threading.Event()
    job = {"html": html_text, "base": base, "event": event, "timeout": timeout}
    _get_pdf_dispatcher(app).request.emit(job)
    if not event.wait(timeout):
        raise ValueError("PDF 渲染超时，请缩小文稿后重试。")
    if not event.is_set():
        raise ValueError("PDF 渲染超时，请缩小文稿后重试。")
    if job.get("error"):
        raise ValueError(job["error"])
    return job.get("data", b"")


def export_document(files_root: Path, source_path: str = "/", *, output_format: Literal["docx", "pdf"] = "docx",
                    preset: Literal["academic", "novel", "modern"] = "academic",
                    engine: Literal["auto", "builtin", "pandoc"] = "auto",
                    title: str | None = None, author: str | None = None,
                    page_break_between_chapters: bool | None = None, output_path: str | Path | None = None,
                    figures_dir: Path | None = None) -> dict:
    if output_format not in FORMATS or preset not in PRESETS or engine not in ENGINES:
        raise ValueError("导出格式、排版预设或引擎参数无效。")
    if output_format == "pdf" and engine == "pandoc":
        raise ValueError("PDF 导出暂不支持 Pandoc 引擎，请使用 auto 或 builtin 引擎。")
    root = Path(files_root).resolve()
    sources = collect_sources(root, source_path)
    markdowns = []
    for path in sources:
        source, metadata = _read_markdown(path)
        markdowns.append((path, source, metadata))
    title = title or next((meta.get("title") for _, _, meta in markdowns if meta.get("title")), None)
    author = author or next((meta.get("author") for _, _, meta in markdowns if meta.get("author")), None)
    page_break = bool(page_break_between_chapters) if page_break_between_chapters is not None else preset == "novel"
    pandoc_available = shutil.which("pandoc") is not None
    engine_used = "builtin"
    fallback_reason = ""
    automatic_output = output_path is None
    if automatic_output:
        safe_name = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", title or (sources[0].stem if len(sources) == 1 else "文稿")).strip("-") or "export"
        output = root / "exports" / f"{safe_name}.{output_format}"
        _assert_no_reparse_within_root(root, root / "exports")
    else:
        requested = Path(output_path).expanduser()
        output = _safe_relative(root, requested) if not requested.is_absolute() else requested.resolve()
    if output.suffix.lower() != f".{output_format}":
        output = output.with_suffix(f".{output_format}")
    if automatic_output:
        base = output
        counter = 2
        while output.exists():
            output = base.with_name(f"{base.stem}_{counter}{base.suffix}")
            counter += 1
    if output_format == "docx" and (engine == "pandoc" or (engine == "auto" and pandoc_available and any(_FORMULA.search(text) for _, text, _ in markdowns))):
        if not pandoc_available:
            if engine == "pandoc":
                raise ValueError("本机未安装 Pandoc，无法使用 Pandoc 引擎。")
            fallback_reason = "检测到公式，但本机未安装 Pandoc，已改用内置引擎。"
        else:
            executable = shutil.which("pandoc")
            output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="firefly-pandoc-") as folder:
                source = Path(folder) / "source.md"
                chunks = []
                for chapter_index, (chapter_path, text, metadata) in enumerate(markdowns):
                    def replace_pandoc_image(match):
                        image_path = _resolve_image(root, figures_dir, match.group(2), base_dir=chapter_path.parent)
                        return match.group(0) if not image_path else match.group(0).replace(
                            match.group(2),
                            str((_resolve_image_path(root, figures_dir, match.group(2),
                                                     base_dir=chapter_path.parent) or match.group(2))).replace("\\", "/"),
                        )
                    chunk = _IMAGE.sub(replace_pandoc_image, text)
                    if len(markdowns) > 1 and not re.search(r"(?m)^\s*#\s+", text):
                        chunk = f"# {metadata.get('title') or chapter_path.stem}\n\n{chunk}"
                    if chapter_index and page_break:
                        chunks.append("\\newpage\n\n")
                    chunks.append(chunk)
                source.write_text("\n\n".join(chunks), encoding="utf-8")
                with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".export-pandoc-",
                                                 suffix=".docx", delete=False) as temp:
                    temporary = Path(temp.name)
                temporary.unlink(missing_ok=True)
                try:
                    command = [
                        executable, str(source), "-o", str(temporary),
                        "--from=gfm+tex_math_dollars", "--standalone",
                    ]
                    if title:
                        command.extend(["--metadata", f"title={title}"])
                    if author:
                        command.extend(["--metadata", f"author={author}"])
                    result = subprocess.run(
                        command,
                        check=True, capture_output=True, text=True, timeout=45, cwd=root,
                    )
                    if getattr(result, "returncode", 0):
                        raise subprocess.CalledProcessError(result.returncode, executable, result.stderr)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(temporary, output)
                    engine_used = "pandoc"
                except (OSError, subprocess.SubprocessError) as error:
                    temporary.unlink(missing_ok=True)
                    if engine == "pandoc":
                        raise ValueError(f"Pandoc 导出失败：{str(error)[:240]}") from error
                    fallback_reason = f"Pandoc 导出失败，已回退内置引擎：{str(error)[:200]}"
                except Exception as error:
                    temporary.unlink(missing_ok=True)
                    if engine == "pandoc":
                        raise ValueError(f"Pandoc 导出失败：{str(error)[:240]}") from error
                    fallback_reason = f"Pandoc 导出失败，已回退内置引擎：{str(error)[:200]}"
    if engine_used == "builtin":
        if output_format == "docx":
            _render_docx(markdowns, output, root=root, figures_dir=figures_dir, preset=preset,
                         title=title, author=author, page_break=page_break)
        else:
            data = _render_pdf(_html(markdowns, root=root, figures_dir=figures_dir, preset=preset,
                                      title=title, author=author, page_break=page_break), root)
            output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".export-", suffix=".pdf", delete=False) as temp:
                temp.write(data)
                temporary = Path(temp.name)
            try:
                os.replace(temporary, output)
            finally:
                temporary.unlink(missing_ok=True)
    virtual = "/" + output.relative_to(root).as_posix() if output.is_relative_to(root) else str(output)
    return {
        "ok": True, "output_path": virtual, "host_path": str(output), "format": output_format,
        "preset": preset, "requested_engine": engine, "engine_used": engine_used,
        "pandoc_available": pandoc_available,
        "source_count": len(sources), "sources": ["/" + p.relative_to(root).as_posix() for p in sources],
        "fallback_reason": fallback_reason, "bytes": output.stat().st_size,
        "note": "已完成导出；PDF 使用离线 HTML 渲染。" if output_format == "pdf" else "已完成导出。",
    }


def export_tools(files_root: Path, figures_dir: Path | None = None) -> list:
    from langchain_core.tools import tool

    root = Path(files_root).resolve()

    @tool
    def export_document(source_path: str = "/", output_format: str = "docx", preset: str = "academic",
                        engine: str = "auto", title: str = "", author: str = "",
                        page_break_between_chapters: bool | None = None, output_path: str = "") -> dict:
        """将项目内 Markdown 文件或文件夹导出为 Word 或 PDF；支持小说、学术和现代排版预设。"""
        if output_path:
            if "\\" in output_path or ":" in output_path or ".." in output_path.split("/"):
                return {"ok": False, "error": "输出路径必须是当前项目内的虚拟路径。"}
            requested_output = _safe_relative(root, output_path)
        else:
            requested_output = None
        try:
            return globals()["export_document"](root, source_path, output_format=output_format, preset=preset,
                                   engine=engine, title=title or None, author=author or None,
                                   page_break_between_chapters=page_break_between_chapters,
                                   output_path=requested_output, figures_dir=figures_dir)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            return {"ok": False, "error": str(error)}

    export_document.handle_validation_error = lambda error: {"ok": False, "error": str(error)}
    return [export_document]
