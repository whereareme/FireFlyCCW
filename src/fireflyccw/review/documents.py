"""Lossless text sources and OfficeCLI paragraph addressing for Word copies."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path

FORMATS = {".md", ".markdown", ".txt", ".tex", ".latex", ".docx", ".pdf"}
MAX_BYTES = 50 * 1024 * 1024
MAX_TEXT = 200000
MAX_DOCX_ENTRIES = 1000
MAX_DOCX_UNCOMPRESSED = 100 * 1024 * 1024
MAX_DOCX_XML_BYTES = 20 * 1024 * 1024
MAX_DOCX_COMPRESSION_RATIO = 100


def office(*args):
    executable = shutil.which("officecli")
    if not executable:
        candidate = Path.home() / "AppData/Local/OfficeCLI/officecli.exe"
        if candidate.is_file():
            executable = str(candidate)
    if not executable:
        raise ValueError("DOCX 审阅需要安装 OfficeCLI；文本、Markdown 和 LaTeX 可直接使用。")
    try:
        result = subprocess.run(
            [executable, *map(str, args), "--json"], capture_output=True,
            encoding="utf-8-sig", errors="replace", timeout=60,
            env={**os.environ, "OFFICECLI_NO_AUTO_RESIDENT": "1"},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Word 文档处理超时，请缩小文档后重试。") from None
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise ValueError("OfficeCLI 未返回有效结果，无法处理此 Word 文档。") from None
    if result.returncode or not value.get("success"):
        raise ValueError("Word 文档处理失败：" + str(value.get("error") or value.get("message") or "文件结构不支持")[:300])
    return value


def decode(data):
    for encoding in (("utf-8-sig",) if data.startswith(b"\xef\xbb\xbf") else ("utf-8", "gb18030")):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("无法识别文本编码，请另存为 UTF-8 后导入。")
    if "\x00" in text:
        raise ValueError("文件不是支持的纯文本。")
    return text, encoding


def parse(data, suffix, *, allow_empty=False):
    if suffix not in FORMATS or len(data) > MAX_BYTES:
        raise ValueError("请选择不超过 50 MB 的 Markdown、TXT、LaTeX 或 DOCX。")
    if suffix == ".docx":
        return parse_docx(data, allow_empty=allow_empty)
    if suffix == ".pdf":
        return parse_pdf(data, allow_empty=allow_empty)
    text, encoding = decode(data)
    if len(text) > MAX_TEXT:
        raise ValueError("文本超过 200000 字符，请按章节拆分。")
    units, heading = [], ""
    cursor, current_line = 0, 1
    # Keep exact source ranges, including internal CRLF, instead of normalizing.
    for match in re.finditer(r"\S[\s\S]*?(?=(?:\r?\n)[ \t]*(?:\r?\n)|\Z)", text):
        value = match.group()
        is_heading = bool(re.match(r"#{1,6}\s|\\(?:sub)*section\*?\{", value))
        if is_heading:
            heading = value.splitlines()[0]
        current_line += text.count("\n", cursor, match.start())
        end_line = current_line + value.count("\n")
        units.append({
            "id": f"u{len(units)+1}", "kind": "heading" if is_heading else "paragraph",
            "text": value, "start": match.start(), "end": match.end(),
            "location": f"第 {current_line}–{end_line} 行" if current_line != end_line else f"第 {current_line} 行",
            "heading": heading,
        })
        cursor, current_line = match.end(), end_line
    if not units and not allow_empty:
        raise ValueError("文档没有可审阅的文字。")
    return {"units": units, "encoding": encoding, "note": ""}


def parse_pdf(data, *, allow_empty=False):
    from tempfile import TemporaryDirectory
    from fireflyccw.qt_pdf import pdf_document

    QPdfDocument = pdf_document()

    if not data.startswith(b"%PDF-"):
        raise ValueError("PDF \u65e0\u6cd5\u8bfb\u53d6\uff0c\u53ef\u80fd\u5df2\u635f\u574f\u6216\u53d7\u5bc6\u7801\u4fdd\u62a4\u3002")
    with TemporaryDirectory(prefix="firefly-review-pdf-") as folder:
        path = Path(folder) / "document.pdf"
        path.write_bytes(data)
        document = QPdfDocument()
        try:
            error = document.load(str(path))
            if error != QPdfDocument.Error.None_ or document.status() != QPdfDocument.Status.Ready:
                raise ValueError("PDF \u65e0\u6cd5\u8bfb\u53d6\uff0c\u53ef\u80fd\u5df2\u635f\u574f\u6216\u53d7\u5bc6\u7801\u4fdd\u62a4\u3002")
            if document.pageCount() <= 0:
                raise ValueError("PDF \u65e0\u6cd5\u8bfb\u53d6\uff0c\u53ef\u80fd\u5df2\u635f\u574f\u6216\u53d7\u5bc6\u7801\u4fdd\u62a4\u3002")
            units = []
            for index in range(document.pageCount()):
                text = document.getAllText(index).text().strip()
                if text:
                    units.append({
                        "id": f"u{index + 1}", "kind": "paragraph", "text": text,
                        "location": f"\u7b2c {index + 1} \u9875",
                    })
        finally:
            document.close()
            del document
    if not units and not allow_empty:
        raise ValueError("PDF \u6ca1\u6709\u53ef\u63d0\u53d6\u7684\u6587\u5b57\u3002")
    if sum(len(unit["text"]) for unit in units) > MAX_TEXT:
        raise ValueError("PDF \u6b63\u6587\u8d85\u8fc7 200000 \u5b57\u7b26\uff0c\u8bf7\u6309\u7ae0\u8282\u62c6\u5206\u3002")
    return {"units": units, "encoding": None, "note": "PDF \u6309\u9875\u63d0\u53d6\u6587\u5b57\uff1b\u626b\u63cf\u9875\u8bf7\u76f4\u63a5\u4e0a\u4f20\u7ed9\u6a21\u578b\u8fdb\u884c\u56fe\u7247\u8bc6\u522b\u3002"}


def _validate_docx_zip(archive):
    infos = archive.infolist()
    if len(infos) > MAX_DOCX_ENTRIES:
        raise ValueError("DOCX 解压内容过大，请按章节拆分。")
    total = 0
    for info in infos:
        total += info.file_size
        if info.file_size > MAX_DOCX_UNCOMPRESSED:
            raise ValueError("DOCX 解压内容过大，请按章节拆分。")
        if info.filename == "word/document.xml" and info.file_size > MAX_DOCX_XML_BYTES:
            raise ValueError("DOCX 解压内容过大，请按章节拆分。")
        if info.file_size > 1024 * 1024 and (
            info.compress_size <= 0
            or info.file_size / info.compress_size > MAX_DOCX_COMPRESSION_RATIO
        ):
            raise ValueError("DOCX 解压内容过大，请按章节拆分。")
    if total > MAX_DOCX_UNCOMPRESSED:
        raise ValueError("DOCX 解压内容过大，请按章节拆分。")
    compressed = sum(info.compress_size for info in infos)
    if total > 5 * 1024 * 1024 and (
        compressed <= 0 or total / compressed > MAX_DOCX_COMPRESSION_RATIO
    ):
        raise ValueError("DOCX 解压内容过大，请按章节拆分。")
    return infos

def parse_docx(data, *, allow_empty=False):
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            _validate_docx_zip(archive)
            if "word/document.xml" not in archive.namelist():
                raise ValueError("\u6587\u4ef6\u4e0d\u662f\u6709\u6548\u7684 DOCX\u3002")
    except zipfile.BadZipFile:
        raise ValueError("文件不是有效的 DOCX。") from None
    with tempfile.TemporaryDirectory(prefix="firefly-review-") as folder:
        path = Path(folder) / "document.docx"
        path.write_bytes(data)
        nodes = office("query", path, "paragraph")["data"]["results"]
    units, heading = [], ""
    for node in nodes:
        address, text = node["path"], node.get("text") or ""
        if not address.startswith("/body/") or not text.strip():
            continue
        style = node.get("format", {}).get("styleId", node.get("style", ""))
        is_heading = bool(re.search(r"heading|标题", style, re.I))
        if is_heading:
            heading = text
        units.append({
            "id": f"u{len(units)+1}", "kind": "heading" if is_heading else "paragraph",
            "text": text, "path": address, "heading": heading,
            "format": node.get("format", {}),
            "location": (f"表格 · {address}" if "/tc[" in address else f"段落 {len(units)+1} · {address}"),
        })
    if not units and not allow_empty:
        raise ValueError("DOCX 没有可审阅的正文段落或表格文字。")
    if sum(len(u["text"]) for u in units) > MAX_TEXT:
        raise ValueError("Word 正文超过 200000 字符，请按章节拆分。")
    return {
        "units": units,
        "note": "结构化正文视图，包含正文与表格段落；不复现 Word 分页。页眉、页脚、图片和公式不作为文字审阅对象。",
    }


def extract_docx_text(data, *, allow_empty=False):
    """Extract readable DOCX body text without requiring OfficeCLI."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            _validate_docx_zip(archive)
            info = archive.getinfo("word/document.xml")
            with archive.open(info) as stream:
                document = stream.read(MAX_DOCX_XML_BYTES + 1)
            if len(document) > MAX_DOCX_XML_BYTES:
                raise ValueError("DOCX \u89e3\u538b\u5185\u5bb9\u8fc7\u5927\uff0c\u8bf7\u6309\u7ae0\u8282\u62c6\u5206\u3002")
    except (KeyError, zipfile.BadZipFile):
        raise ValueError("\u6587\u4ef6\u4e0d\u662f\u6709\u6548\u7684 DOCX\u3002") from None
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(document)
    except ET.ParseError:
        raise ValueError("Word \u6587\u6863\u6b63\u6587\u7ed3\u6784\u65e0\u6cd5\u8bfb\u53d6\u3002") from None
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs = []
    for paragraph in root.findall(".//w:body//w:p", ns):
        parts = []
        for node in paragraph.iter():
            if node.tag == f"{{{ns['w']}}}t":
                parts.append(node.text or "")
            elif node.tag == f"{{{ns['w']}}}tab":
                parts.append("\t")
            elif node.tag == f"{{{ns['w']}}}br":
                parts.append("\n")
        text = "".join(parts).strip()
        if text:
            paragraphs.append(text)
    result = "\n\n".join(paragraphs)
    if not paragraphs and not allow_empty:
        raise ValueError("Word \u6587\u6863\u6ca1\u6709\u53ef\u53d1\u9001\u7684\u6b63\u6587\u6587\u5b57\u3002")
    if len(result) > MAX_TEXT:
        raise ValueError("Word \u6b63\u6587\u8d85\u8fc7 200000 \u5b57\u7b26\uff0c\u8bf7\u6309\u7ae0\u8282\u62c6\u5206\u3002")
    return result

def locate(units, issue, same_version):
    quote = issue["quote"]
    if same_version:
        candidates = [u for u in units if u["id"] == issue["unit_id"]]
    else:
        # Cross-version fallback is allowed only for a globally unique quote.
        candidates = [u for u in units if quote in u["text"]]
    if len(candidates) != 1 or candidates[0]["text"].count(quote) != 1:
        return None
    return candidates[0]


def replace(data, suffix, parsed, unit, quote, replacement):
    if unit["text"].count(quote) != 1:
        raise ValueError("原文片段无法唯一定位，请重新审阅。")
    if suffix != ".docx":
        text, encoding = decode(data)
        offset = unit["start"] + unit["text"].index(quote)
        return (text[:offset] + replacement + text[offset + len(quote):]).encode(encoding)
    if any(c in replacement for c in "\r\n\v"):
        raise ValueError("DOCX 首版仅支持段落内文字替换，跨段落修改请在 Word 中处理。")
    with tempfile.TemporaryDirectory(prefix="firefly-review-edit-") as folder:
        path = Path(folder) / "document.docx"
        path.write_bytes(data)
        receipt = office("set", path, unit["path"], "--prop", f"find={quote}", "--prop", f"replace={replacement}")
        if receipt.get("matched") != 1:
            raise ValueError("Word 原文匹配数量异常，未保存修改。")
        output = path.read_bytes()
    updated = parse_docx(output)
    expected = [u["text"].replace(quote, replacement, 1) if u["id"] == unit["id"] else u["text"] for u in parsed["units"]]
    expected = [text for text in expected if text.strip()]
    if [u["text"] for u in updated["units"]] != expected:
        raise ValueError("Word 修改后的正文与预期不符，未保存修改。")
    return output
