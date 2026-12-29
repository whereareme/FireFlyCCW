"""Project-scoped file snapshots and concrete writing/source change reviews."""

import base64
import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from io import BytesIO
from itertools import islice
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from fireflyccw.coding.tools import BINARY_EXTENSIONS, IgnoreRules, is_binary, read_text_file, resolve_path

from .documents import FORMATS, decode, extract_docx_text, parse, parse_docx

PREVIEWABLE = set(FORMATS)
TRACKED = {".md", ".markdown", ".txt", ".tex", ".latex", ".docx"}
TEXT_DOCUMENTS = TRACKED - {".docx"}
MAX_FILE_BYTES = 50 * 1024 * 1024
CODE_MAX_FILE_BYTES = 2 * 1024 * 1024
CODE_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".svg"}
CODE_MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_SNAPSHOT_TOTAL_BYTES = 100 * 1024 * 1024
MAX_SNAPSHOT_FILES = 1500
MAX_STORED_FINISHED_RUNS = 30
MAX_TEXT_STATS_CACHE = 10_000
IGNORED_DIRS = {".git", ".fireflycw", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode", "skills"}
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
MAX_TREE_ENTRIES = 500
MAX_DIR_ENTRIES = 400
MAX_SCAN_ENTRIES = 10_000
_HIDDEN_OR_LINK = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT


def _excluded_name(name):
    return name.startswith(".") or name.lower().endswith(".firefly-review-tmp") or name.lower() in IGNORED_DIRS


def _scandir(directory, remaining, extensions=None, *, ignore=None):
    children = []
    visited = 0
    truncated = False
    try:
        metadata = Path(directory).lstat()
        if not stat.S_ISDIR(metadata.st_mode) or _is_link(metadata):
            return children, visited, True
        with os.scandir(directory) as scan:
            for entry in scan:
                if visited == remaining:
                    return children, visited, True
                visited += 1
                if ignore is None and _excluded_name(entry.name):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    if ignore is not None and ignore(entry.path, is_dir):
                        continue
                    suffix = "" if is_dir else Path(entry.name).suffix.lower()
                    if not is_dir and ((extensions is not None and suffix not in extensions)
                                       or not entry.is_file(follow_symlinks=False)):
                        continue
                    metadata = entry.stat(follow_symlinks=False) if os.name == "nt" else None
                    attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT if ignore is not None else _HIDDEN_OR_LINK
                    if entry.is_symlink() or (metadata is not None and _file_attributes(metadata) & attributes):
                        continue
                except OSError:
                    truncated = True
                    continue
                children.append((entry, is_dir, suffix, metadata))
    except OSError:
        truncated = True
    return children, visited, truncated


def _tree_entry(child, parent, depth):
    entry, is_dir, suffix, metadata = child
    if not is_dir and metadata is None:
        metadata = entry.stat(follow_symlinks=False)
    return {
        "path": f"{parent}/{entry.name}" if parent else entry.name,
        "name": entry.name,
        "parent": parent,
        "depth": depth,
        "kind": "dir" if is_dir else "file",
        "supported": suffix in PREVIEWABLE,
        "suffix": suffix,
        "size": 0 if is_dir else metadata.st_size,
    }


def _tree_order(child):
    entry, is_dir, _, _ = child
    return not is_dir, entry.name.lower()


def _file_attributes(metadata):
    return getattr(metadata, "st_file_attributes", 0)


def _is_link(metadata):
    return stat.S_ISLNK(metadata.st_mode) or bool(_file_attributes(metadata) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _capture_truncation(entries, truncated):
    truncated[0] = bool((yield from entries))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _line_diff(before, after):
    if not before and after:
        lines = after.splitlines()
        return [{
            "kind": "added",
            "before_start": 1,
            "before_end": 0,
            "after_start": 1,
            "after_end": len(lines),
            "before": "",
            "after": after,
            "status": "pending",
        }]
    if before and not after:
        lines = before.splitlines()
        return [{
            "kind": "deleted",
            "before_start": 1,
            "before_end": len(lines),
            "after_start": 1,
            "after_end": 0,
            "before": before,
            "after": "",
            "status": "pending",
        }]
    old = before.splitlines()
    new = after.splitlines()
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    hunks = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        old_text = "\n".join(old[i1:i2])
        new_text = "\n".join(new[j1:j2])
        if i2 > i1 and j2 > j1:
            kind = "modified"
        elif j2 > j1:
            kind = "added"
        else:
            kind = "deleted"
        hunks.append({
            "kind": kind,
            "before_start": i1 + 1,
            "before_end": i2,
            "after_start": j1 + 1,
            "after_end": j2,
            "before": old_text,
            "after": new_text,
            "status": "pending",
        })
    return hunks


def _decode_code_bytes(data):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别文本编码，请使用 UTF-8 或 GB18030。")


def _segments(before, after):
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    return [
        {"kind": tag, "before": before[i1:i2], "after": after[j1:j2]}
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]


def _text_changes(hunks):
    changes = []
    for hunk in hunks:
        old = hunk["before"].strip()
        new = hunk["after"].strip()
        if hunk["kind"] == "added":
            changes.append({"kind": "added", "before": "", "after": new,
                            "location": f"第 {hunk['after_start']}–{hunk['after_end'] or hunk['after_start']} 行"})
        elif hunk["kind"] == "deleted":
            changes.append({"kind": "deleted", "before": old, "after": "",
                            "location": f"第 {hunk['before_start']}–{hunk['before_end']} 行"})
        else:
            changes.append({"kind": "modified", "before": old, "after": new,
                            "location": f"第 {hunk['before_start']}–{hunk['before_end']} 行 → 第 {hunk['after_start']}–{hunk['after_end']} 行"})
    return changes


def _docx_profile(data):
    """Return text and a compact paragraph-format profile without rendering Word."""
    with zipfile.ZipFile(BytesIO(data)) as archive:
        document = archive.read("word/document.xml")
    import xml.etree.ElementTree as ET
    root = ET.fromstring(document)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs = []
    for index, paragraph in enumerate(root.findall(".//w:p", ns), 1):
        text = "".join(node.text or "" for node in paragraph.findall(".//w:t", ns))
        ppr = paragraph.find("w:pPr", ns)
        runs = paragraph.findall("w:r", ns)
        props = {}
        if ppr is not None:
            for tag in ("pStyle", "jc", "spacing", "ind", "keepNext", "keepLines", "pageBreakBefore"):
                child = ppr.find(f"w:{tag}", ns)
                if child is not None:
                    props[tag] = tuple(sorted(child.attrib.items()))
        run_props = []
        for run in runs:
            rpr = run.find("w:rPr", ns)
            if rpr is None:
                run_props.append(())
                continue
            selected = {}
            for tag in ("rFonts", "sz", "szCs", "b", "i", "u", "color", "highlight", "vertAlign"):
                child = rpr.find(f"w:{tag}", ns)
                if child is not None:
                    selected[tag] = tuple(sorted(child.attrib.items()))
            run_props.append(tuple(sorted(selected.items())))
        stable_id = paragraph.get("{http://schemas.microsoft.com/office/word/2010/wordml}paraId")
        paragraphs.append({"index": index, "text": text, "key": stable_id or text,
                           "props": (tuple(sorted(props.items())), tuple(dict.fromkeys(run_props)))})
    return paragraphs


def _docx_sections(data):
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(BytesIO(data)) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    sections = []
    for section in root.findall(".//w:sectPr", ns):
        props = {}
        for key in ("pgSz", "pgMar", "cols"):
            node = section.find("w:" + key, ns)
            if node is not None:
                props[key] = tuple(sorted(node.attrib.items()))
        sections.append(tuple(sorted(props.items())))
    return sections


def _docx_style_digest(data):
    with zipfile.ZipFile(BytesIO(data)) as archive:
        styles = archive.read("word/styles.xml") if "word/styles.xml" in archive.namelist() else b""
    return _sha(styles)


def _docx_changes(before, after):
    old_units = parse_docx(before, allow_empty=True)["units"] if before else []
    new_units = parse_docx(after, allow_empty=True)["units"] if after else []
    old_text = "\n".join(unit["text"] for unit in old_units)
    new_text = "\n".join(unit["text"] for unit in new_units)
    def unit_for_line(units, line):
        cursor = 1
        for unit in units:
            end = cursor + unit["text"].count("\n")
            if cursor <= line <= end:
                return unit
            cursor = end + 1
        return None
    hunks = _line_diff(old_text, new_text)
    changes = _text_changes(hunks)
    for change, hunk in zip(changes, hunks):
        has_before = hunk["before_end"] >= hunk["before_start"]
        index = (hunk["before_start"] - 1) if has_before else (hunk["after_start"] - 1)
        unit = unit_for_line(old_units if has_before else new_units, index + 1)
        if unit is not None:
            change["location"] = unit["location"]
    try:
        old_profile = _docx_profile(before) if before else []
        new_profile = _docx_profile(after) if after else []
    except (KeyError, ValueError, zipfile.BadZipFile):
        old_profile, new_profile = [], []
    format_changes = []
    pairs = []
    matcher = difflib.SequenceMatcher(a=[p["key"] for p in old_profile],
                                     b=[p["key"] for p in new_profile], autojunk=False)
    for tag, i, end_i, j, end_j in matcher.get_opcodes():
        if tag == "equal" or (tag == "replace" and end_i - i == end_j - j):
            pairs.extend(zip(old_profile[i:end_i], new_profile[j:end_j]))
    for old_item, new_item in pairs:
        if old_item["props"] == new_item["props"]:
            continue
        format_changes.append({
            "location": f"DOCX 第 {new_item['index']} 个段落",
            "before": _format_label(old_item["props"]),
            "after": _format_label(new_item["props"]),
        })
    if before and after:
        for index, (old_section, new_section) in enumerate(zip(_docx_sections(before), _docx_sections(after)), 1):
            if old_section != new_section:
                format_changes.append({
                    "location": f"DOCX 第 {index} 节页面设置",
                    "before": _format_label((old_section, ())),
                    "after": _format_label((new_section, ())),
                })
    if before and after and _docx_style_digest(before) != _docx_style_digest(after):
        format_changes.append({
            "location": "DOCX 全局样式定义",
            "before": "原样式表",
            "after": "样式表已调整（可能影响标题、正文或其他套用样式的段落）",
        })
    return changes, format_changes, old_text, new_text, hunks


def _format_label(props):
    pprops, runs = props
    labels = []
    names = {"pStyle": "段落样式", "jc": "对齐", "rFonts": "字体", "sz": "字号",
             "szCs": "复杂文字字号", "b": "加粗", "i": "斜体", "u": "下划线",
             "color": "颜色", "highlight": "高亮", "vertAlign": "上下标",
             "keepNext": "与下段同页", "keepLines": "段内不分页", "pageBreakBefore": "段前分页",
             "pgSz": "纸张", "pgMar": "页边距", "cols": "分栏", "spacing": "间距", "ind": "缩进"}
    attributes = {"before": "段前", "after": "段后", "line": "行距", "firstLine": "首行",
                  "hanging": "悬挂", "left": "左", "right": "右", "top": "上", "bottom": "下",
                  "header": "页眉", "footer": "页脚", "w": "宽", "h": "高", "num": "栏数",
                  "ascii": "西文", "hAnsi": "西文扩展", "eastAsia": "中文", "cs": "复杂文字",
                  "val": "", "orient": "方向", "space": "栏间距", "gutter": "装订线"}
    for key, value in [*pprops, *(pair for run in runs for pair in run)]:
        values = {attr.rsplit("}", 1)[-1]: text for attr, text in value}
        parts = []
        for attr, text in values.items():
            if attr == "lineRule":
                continue
            if key in {"sz", "szCs"} and text.isdigit():
                text = f"{int(text) / 2:g} pt"
            elif key in {"pgSz", "pgMar", "cols"} and attr in {"w", "h", "top", "bottom", "left", "right", "header", "footer", "space", "gutter"} and text.lstrip("-").isdigit():
                text = f"{int(text) / 1440 * 2.54:.2f} cm"
            elif key in {"spacing", "ind"} and text.lstrip("-").isdigit():
                if attr == "line" and values.get("lineRule", "auto") == "auto":
                    text = f"{int(text) / 240:g} 倍"
                elif attr in {"line", "before", "after", "firstLine", "hanging", "left", "right"}:
                    text = f"{int(text) / 20:g} pt"
            if key == "jc":
                text = {"both": "两端对齐", "center": "居中", "left": "左对齐", "right": "右对齐"}.get(text, text)
            parts.append(f"{attributes.get(attr, attr)} {text}".strip())
        labels.append(f"{names.get(key, key)}：{', '.join(parts) if parts else '开启'}")
    return "；".join(dict.fromkeys(labels)) or "沿用样式默认格式"


class ReviewStore:
    def __init__(self, root, project, *, files_root: Path | None = None, mode="writing"):
        self.mode = mode if mode in {"writing", "code"} else "writing"
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", project):
            raise ValueError("无效的写作项目。")
        parent = (Path(root) / self.mode).resolve()
        self.folder = (parent / project).resolve()
        if self.folder.parent != parent:
            raise ValueError("无效的项目目录。")
        self.folder.mkdir(parents=True, exist_ok=True)
        supplied_root = Path(files_root).expanduser().absolute() if files_root is not None else None
        if self.mode == "code" and supplied_root is not None:
            resolve_path(supplied_root)
        self.files_root = supplied_root.resolve() if supplied_root is not None else (self.folder / "files").resolve()
        if files_root is None:
            self.files_root.mkdir(parents=True, exist_ok=True)
        # Keep the existing plural filename for writing projects.
        self.path = self.folder / ("review.sqlite" if self.mode == "code" else "reviews.sqlite")
        self._internal_skills = files_root is None or ".fireflycw" in self.files_root.parts
        self._text_file_stats = {}
        self._file_stats = {}
        self.tree_truncated = False
        self.snapshot_truncated = False
        self.last_scan_changed = False
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL").fetchone()
            db.executescript("""
                CREATE TABLE IF NOT EXISTS review_runs (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    finished_at TEXT,
                    label TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS review_files (
                    run_id TEXT NOT NULL,
                    path TEXT NOT NULL,
                    before_data BLOB,
                    after_data BLOB,
                    before_hash TEXT,
                    after_hash TEXT,
                    before_size INTEGER,
                    after_size INTEGER,
                    change_type TEXT NOT NULL DEFAULT 'unchanged',
                    diff_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (run_id, path)
                );
                CREATE INDEX IF NOT EXISTS review_runs_latest ON review_runs(started_at DESC);
                CREATE INDEX IF NOT EXISTS review_files_run_change ON review_files(run_id, change_type, path);
                CREATE TABLE IF NOT EXISTS attachment_imports (
                    source_id TEXT PRIMARY KEY, path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS editor_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target TEXT NOT NULL,
                    saved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    content TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS editor_history_target ON editor_history(target, id);
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(review_runs)")}
            if "baseline_truncated" not in columns:
                db.execute("ALTER TABLE review_runs ADD COLUMN baseline_truncated INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=NORMAL")
        try:
            with db:
                yield db
        finally:
            db.close()

    def normalize_directory(self, relative: str) -> str:
        if not isinstance(relative, str):
            raise ValueError("项目文件夹路径无效。")
        if self.mode == "code":
            if Path(relative).is_absolute() or PureWindowsPath(relative).drive:
                raise ValueError("项目文件夹路径无效。")
            path = resolve_path(self.files_root, relative)
            normalized = path.relative_to(self.files_root).as_posix()
            if normalized != "." and self._ignore_rules()(normalized, path.is_dir()):
                raise ValueError("项目文件路径已被忽略。")
            return "" if normalized == "." else normalized
        raw = relative.replace("\\", "/")
        parts = [part for part in raw.split("/") if part]
        if raw.startswith("/") or any(
            _excluded_name(part) or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
            or re.search(r'[<>:"|?*\x00-\x1f]', part)
            for part in parts
        ):
            raise ValueError("项目文件夹路径无效。")
        return "/".join(parts)

    def _directory_path(self, relative):
        if self.mode == "code":
            directory = resolve_path(self.files_root, relative)
            if not directory.is_dir():
                raise FileNotFoundError("项目文件夹不存在。")
            return directory
        directory = self.files_root
        if directory.resolve(strict=True) != directory:
            raise ValueError("项目文件夹路径无效。")
        for part in [""] + (relative.split("/") if relative else []):
            directory /= part
            metadata = directory.lstat()
            if not stat.S_ISDIR(metadata.st_mode) or _is_link(metadata) or (
                part and _file_attributes(metadata) & stat.FILE_ATTRIBUTE_HIDDEN
            ):
                raise ValueError("项目文件夹路径无效。")
        return directory

    def _ignore_rules(self):
        return IgnoreRules(self.files_root, internal_skills=self._internal_skills)

    def git_working_tree_diff(self) -> dict:
        executable = shutil.which("git")
        empty = {"ok": True, "is_git": False, "branch": "", "files": []}
        if not executable:
            return {**empty, "notice": "未安装 Git。"}

        def run(args, *, text=False, cwd=None, input=None):
            try:
                return subprocess.run(
                    [executable, *args],
                    cwd=cwd or self.files_root,
                    capture_output=True,
                    input=input,
                    text=text,
                    encoding="utf-8" if text else None,
                    errors="replace" if text else None,
                    timeout=8,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
                )
            except subprocess.TimeoutExpired as error:
                raise OSError("Git 查询超时。") from error

        repo_info = run(
            ["rev-parse", "--is-inside-work-tree", "--show-toplevel", "--abbrev-ref", "HEAD"],
            text=True,
            cwd=self.files_root,
        )
        info = repo_info.stdout.splitlines()
        if len(info) < 2 or info[0].strip() != "true":
            return {**empty, "notice": "当前目录不是 Git 仓库。"}

        repo_root = Path(info[1].strip()).resolve()
        branch = info[2].strip() if len(info) > 2 and info[2].strip() else "HEAD"
        files_root = self.files_root.resolve()
        try:
            repo_prefix = files_root.relative_to(repo_root)
        except ValueError:
            raise OSError("Git 仓库根目录与工作区不一致。") from None

        status = run(
            ["-c", "core.quotePath=false", "status", "--porcelain=v1", "-uall", "--", "."],
            cwd=files_root,
            text=True,
        )
        if status.returncode:
            raise OSError(status.stderr.strip() or "Git 工作区状态读取失败。")

        entries = []
        for line in status.stdout.splitlines():
            if len(line) < 4:
                continue
            state, raw_path = line[:2], line[3:]
            old_path = None
            if " -> " in raw_path and ("R" in state or "C" in state):
                old_path, raw_path = raw_path.split(" -> ", 1)
            repo_relative = raw_path.strip().strip('"').replace("\\", "/")
            old_repo_relative = old_path.strip().strip('"').replace("\\", "/") if old_path else None
            if not repo_relative or len(entries) >= 100:
                continue
            prefix = repo_prefix.as_posix().rstrip("/")
            if prefix and prefix != ".":
                if repo_relative == prefix or not repo_relative.startswith(prefix + "/"):
                    continue
                relative = repo_relative[len(prefix) + 1:]
                old_relative = (
                    old_repo_relative[len(prefix) + 1:]
                    if old_repo_relative and old_repo_relative.startswith(prefix + "/")
                    else None
                )
            else:
                relative = repo_relative
                old_relative = old_repo_relative
            try:
                target = resolve_path(files_root, relative)
                if old_relative:
                    resolve_path(files_root, old_relative)
            except (OSError, ValueError):
                continue
            entries.append((state, relative, old_relative, target))

        # One Git process serves every HEAD blob. Starting git.exe once matters on Windows.
        blob_requests = [(repo_prefix / Path(old_relative or relative)).as_posix()
                         for _, relative, old_relative, _ in entries]
        before_blobs = {}
        if blob_requests:
            batch = run(
                ["cat-file", "--batch"],
                cwd=repo_root,
                input=("".join(f"HEAD:{path}\n" for path in blob_requests)).encode("utf-8"),
            )
            if batch.returncode:
                raise OSError(batch.stderr.decode("utf-8", "replace").strip() or "Git 文件读取失败。")
            data = batch.stdout
            offset = 0
            for path in blob_requests:
                header_end = data.find(b"\n", offset)
                if header_end < 0:
                    break
                header = data[offset:header_end].split()
                offset = header_end + 1
                if len(header) < 3 or header[1] == b"missing":
                    before_blobs[path] = b""
                    continue
                try:
                    size = int(header[2])
                except ValueError:
                    before_blobs[path] = b""
                    continue
                before_blobs[path] = data[offset:offset + size]
                offset += size + 1

        files = []
        for state, relative, old_relative, target in entries:
            before_path = old_relative or relative
            git_path = (repo_prefix / Path(before_path)).as_posix()
            try:
                before_data = before_blobs.get(git_path, b"")
                if len(before_data) > CODE_MAX_FILE_BYTES or is_binary(Path(before_path), before_data):
                    continue
                before = _decode_code_bytes(before_data) if before_data else ""

                if target.is_file():
                    if target.stat().st_size > CODE_MAX_FILE_BYTES:
                        continue
                    after_data = target.read_bytes()
                    if is_binary(target, after_data):
                        continue
                    after = _decode_code_bytes(after_data)
                else:
                    after = ""
            except (OSError, ValueError):
                continue

            hunks = _line_diff(before, after)
            added_lines = sum(len(hunk["after"].splitlines()) for hunk in hunks)
            deleted_lines = sum(len(hunk["before"].splitlines()) for hunk in hunks)
            kind = "added" if not before and after else "deleted" if before and not after else "modified"
            large_single_side = max(len(before), len(after)) > 40 * 1024 and (
                (not before and bool(after)) or (bool(before) and not after)
            )
            change = {
                "path": relative,
                "kind": kind,
                "before": "" if large_single_side else before,
                "after": "" if large_single_side else after,
                "hunks": hunks,
                "added_lines": added_lines,
                "deleted_lines": deleted_lines,
            }
            if old_relative:
                change["old_path"] = old_relative
            files.append(change)
        return {
            "ok": True,
            "is_git": True,
            "branch": branch,
            "files": files,
            "notice": "" if files else "Git 工作区当前没有未提交的源码变更。",
        }

    def _scan_directory(self, directory, remaining, extensions=None, *, ignores=None):
        if self.mode == "writing":
            return _scandir(directory, remaining, extensions)
        ignores = ignores if ignores is not None else self._ignore_rules()
        return _scandir(directory, remaining, ignore=lambda path, is_dir: ignores(
            Path(path).relative_to(self.files_root).as_posix(), is_dir
        ))

    def _code_supported(self, path, metadata):
        if metadata.st_size > CODE_MAX_FILE_BYTES or path.suffix.lower() in BINARY_EXTENSIONS:
            return False
        stamp = (metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_size)
        cached = self._text_file_stats.get(path)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        try:
            read_text_file(resolve_path(self.files_root, path), CODE_MAX_FILE_BYTES)
            supported = True
        except (ValueError, OSError):
            supported = False
        self._text_file_stats[path] = (stamp, supported)
        return supported

    def _code_image_supported(self, path, metadata):
        return path.suffix.lower() in CODE_IMAGE_EXTENSIONS and metadata.st_size <= CODE_MAX_IMAGE_BYTES

    def _workspace_entry(self, child, parent, depth):
        result = _tree_entry(child, parent, depth)
        if self.mode == "code" and result["kind"] == "file":
            entry, _, _, metadata = child
            path = Path(entry.path)
            metadata = metadata or entry.stat(follow_symlinks=False)
            if self._code_image_supported(path, metadata):
                result["supported"] = True
            else:
                result["supported"] = self._code_supported(path, metadata)
        if result["kind"] == "file":
            result["editable"] = result["supported"] and self.can_edit(result["suffix"], result["size"])
        return result

    def list_dir(self, relative=""):
        parent = self.normalize_directory(relative)
        try:
            directory = self._directory_path(parent)
        except FileNotFoundError:
            if not parent:
                return [], False
            raise
        children, _, truncated = self._scan_directory(directory, MAX_SCAN_ENTRIES)
        truncated |= len(children) > MAX_DIR_ENTRIES
        depth = parent.count("/") + 1 if parent else 0
        entries = []
        for child in sorted(children, key=_tree_order)[:MAX_DIR_ENTRIES]:
            try:
                entries.append(self._workspace_entry(child, parent, depth))
            except OSError:
                truncated = True
        return entries, truncated

    def _iter_file_entries(self, extensions=PREVIEWABLE, *, include_code_images=False):
        incomplete = False
        ignores = self._ignore_rules() if self.mode == "code" else None
        if self.mode == "code" and include_code_images:
            extensions = None
        try:
            pending = [(self._directory_path(""), "")]
        except (OSError, ValueError):
            return True
        remaining = MAX_SCAN_ENTRIES
        while pending:
            if not remaining:
                return True
            directory, parent = pending.pop()
            children, visited, truncated = self._scan_directory(directory, remaining, extensions, ignores=ignores)
            remaining -= visited
            incomplete |= truncated
            dirs = []
            for entry, is_dir, _, metadata in sorted(children, key=lambda child: child[0].name):
                relative = f"{parent}/{entry.name}" if parent else entry.name
                path = Path(entry.path)
                if is_dir:
                    dirs.append((path, relative))
                    continue
                if metadata is None:
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                    except OSError:
                        incomplete = True
                        continue
                if self.mode == "code":
                    supported = self._code_supported(path, metadata)
                    if include_code_images:
                        supported = self._code_image_supported(path, metadata) or supported
                    if not supported:
                        continue
                yield relative, path, metadata.st_size, metadata.st_mtime_ns
            pending.extend(reversed(dirs))
        return incomplete

    def _snapshot_entries(self):
        entries = {}
        total = 0
        truncated = [False]
        for relative, path, size, mtime in _capture_truncation(self._iter_file_entries(TRACKED), truncated):
            if size > (CODE_MAX_FILE_BYTES if self.mode == "code" else MAX_FILE_BYTES):
                self.snapshot_truncated = True
                continue
            if total + size > MAX_SNAPSHOT_TOTAL_BYTES or len(entries) >= MAX_SNAPSHOT_FILES:
                self.snapshot_truncated = True
                break
            total += size
            entries[relative] = (path, size, mtime)
        self.snapshot_truncated |= truncated[0]
        return entries, truncated[0]

    def _iter_files(self):
        total = 0
        entries, _ = self._snapshot_entries()
        for relative, (path, _, _) in entries.items():
            data = self._read_snapshot_file(path, total)
            if data is not None:
                total += len(data)
                yield relative, data

    def _read_snapshot_file(self, path, total):
        limit = CODE_MAX_FILE_BYTES if self.mode == "code" else MAX_FILE_BYTES
        if self.mode == "code":
            path = resolve_path(self.files_root, path)
        with path.open("rb") as source:
            data = source.read(min(limit, MAX_SNAPSHOT_TOTAL_BYTES - total) + 1)
        if len(data) > limit or total + len(data) > MAX_SNAPSHOT_TOTAL_BYTES:
            self.snapshot_truncated = True
            return None
        if self.mode == "code":
            try:
                if is_binary(path, data):
                    return None
                decode(data)
            except ValueError:
                return None
        return data

    def _snapshot_path_stat(self, relative):
        if self.mode == "code":
            path = resolve_path(self.files_root, relative)
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode):
                raise ValueError("项目文件路径无效。")
            return path, metadata
        path = self.files_root
        for part in relative.split("/"):
            path /= part
            metadata = path.lstat()
            if _is_link(metadata) or _file_attributes(metadata) & stat.FILE_ATTRIBUTE_HIDDEN:
                raise ValueError("项目文件路径无效。")
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("项目文件路径无效。")
        return path, metadata

    def _snapshot_path_missing(self, relative):
        try:
            self._snapshot_path_stat(relative)
        except (FileNotFoundError, NotADirectoryError):
            return True
        except (OSError, ValueError):
            pass
        return False

    def _tracked_snapshot_path(self, relative):
        relative = self.normalize_directory(relative)
        if not relative or (self.mode == "writing" and Path(relative).suffix.lower() not in TRACKED):
            raise ValueError("项目文件路径无效。")
        root = self._directory_path("")
        try:
            return self._snapshot_path_stat(relative)
        except (FileNotFoundError, NotADirectoryError):
            return root / relative, None

    def list_tree(self):
        self.tree_truncated = False
        try:
            root = self._directory_path("")
        except FileNotFoundError:
            return []
        entries = []
        remaining = MAX_SCAN_ENTRIES
        ignores = self._ignore_rules() if self.mode == "code" else None

        def children(directory, parent, depth):
            nonlocal remaining
            if not remaining:
                self.tree_truncated = True
                return iter(())
            batch, visited, truncated = self._scan_directory(directory, remaining, ignores=ignores)
            remaining -= visited
            self.tree_truncated |= truncated
            return ((child, parent, depth) for child in sorted(batch, key=_tree_order))

        pending = [children(root, "", 0)]
        while pending:
            item = next(pending[-1], None)
            if item is None:
                pending.pop()
                continue
            child, parent, depth = item
            try:
                entry = self._workspace_entry(child, parent, depth)
            except OSError:
                self.tree_truncated = True
                continue
            if len(entries) == MAX_TREE_ENTRIES:
                self.tree_truncated = True
                break
            entries.append(entry)
            if entry["kind"] == "dir":
                pending.append(children(child[0].path, entry["path"], depth + 1))
        return entries

    def _validate_new_relative(self, relative: str) -> Path:
        if self.mode == "code":
            normalized = self.normalize_directory(relative)
            if not normalized:
                raise ValueError("名称不能为空。")
            return resolve_path(self.files_root, normalized)
        raw = str(relative or "").strip().replace("\\", "/").strip("/")
        if not raw or ":" in raw:
            raise ValueError("请输入有效的相对名称，例如 outline.md 或 chapters/intro.md。")
        parts = [part.strip() for part in raw.split("/") if part.strip()]
        if not parts:
            raise ValueError("名称不能为空。")
        for part in parts:
            if part in {".", ".."} or part.startswith(".") or part in IGNORED_DIRS:
                raise ValueError(f"名称“{part}”不可用。")
            if re.search(r'[<>:"|?*\x00-\x1f]', part):
                raise ValueError(f"名称“{part}”包含非法字符。")
            stem = part.split(".", 1)[0].lower()
            if stem in WINDOWS_RESERVED:
                raise ValueError(f"名称“{part}”为系统保留名称。")
        root = self.files_root.resolve()
        target = (root / "/".join(parts)).resolve()
        if target == root or not target.is_relative_to(root):
            raise ValueError("路径必须位于当前项目文件夹内。")
        return target

    def create_folder(self, relative: str) -> str:
        target = self._validate_new_relative(relative)
        if target.exists() and not target.is_dir():
            raise ValueError("同名文件已存在，无法创建文件夹。")
        target.mkdir(parents=True, exist_ok=True)
        return target.relative_to(self.files_root.resolve()).as_posix()

    def create_file(self, relative: str, content: str = "") -> str:
        target = self._validate_new_relative(relative)
        if target.exists():
            raise ValueError("同名文件或文件夹已存在。")
        suffix = target.suffix.lower()
        if self.mode == "code":
            if suffix in BINARY_EXTENSIONS or "\x00" in content or len(content.encode("utf-8")) > CODE_MAX_FILE_BYTES:
                raise ValueError("新建源码必须是不超过 2 MB 的纯文本文件。")
        elif suffix not in TRACKED:
            raise ValueError("新建文档支持 .md、.txt、.tex、.docx 格式。")
        target.parent.mkdir(parents=True, exist_ok=True)
        if self.mode == "writing" and suffix == ".docx":
            from .documents import office
            office("create", target)
        else:
            target.write_text(content, encoding="utf-8")
        return target.relative_to(self.files_root.resolve()).as_posix()

    def current_files(self):
        return {relative: data for relative, data in self._iter_files()}

    @staticmethod
    def _safe_name(name):
        name = Path(name).name
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ")
        return name[:160] or "document.txt"

    def import_file(self, path, name=None, *, source_id=None):
        if source_id is not None:
            with self.connect() as db:
                saved = db.execute("SELECT path FROM attachment_imports WHERE source_id=?", (source_id,)).fetchone()
            if saved:
                target = self.files_root / saved["path"]
                if not target.is_file():
                    raise ValueError("该附件的项目副本已删除，请重新添加附件。")
                return saved["path"]
        source = Path(path)
        if not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("文件不存在或超过 50 MB。")
        filename = self._safe_name(name or source.name)
        target_dir = self.files_root / "documents"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        data = source.read_bytes()
        if not (target.exists() and target.read_bytes() == data):
            stem, suffix = target.stem, target.suffix
            index = 2
            while target.exists():
                target = target_dir / f"{stem}-{index}{suffix}"
                index += 1
            target.write_bytes(data)
        relative = target.relative_to(self.files_root).as_posix()
        if source_id is not None:
            with self.connect() as db:
                db.execute("INSERT INTO attachment_imports(source_id,path) VALUES (?,?)", (source_id, relative))
        return relative

    def begin_run(self, label="写作请求"):
        run_id = uuid4().hex
        self.snapshot_truncated = False
        entries, _ = self._snapshot_entries()
        stats = {}
        total = 0
        with self.connect() as db:
            db.execute("INSERT INTO review_runs(id,status,label) VALUES (?,?,?)", (run_id, "active", label))
            for relative, (path, size, mtime) in entries.items():
                data = self._read_snapshot_file(path, total)
                if data is None:
                    continue
                total += len(data)
                db.execute("""INSERT INTO review_files(run_id,path,before_data,before_hash,before_size)
                              VALUES (?,?,?,?,?)""", (run_id, relative, data, _sha(data), len(data)))
                stats[(run_id, relative)] = (mtime, size)
            db.execute("UPDATE review_runs SET baseline_truncated=? WHERE id=?",
                       (int(self.snapshot_truncated), run_id))
        self._file_stats.update(stats)
        return run_id

    def _change(self, path, before, after):
        if before == after:
            return "unchanged", {}
        suffix = Path(path).suffix.lower()
        if before is None:
            kind, old_text, new_text = "added", "", self._text(after, suffix)
            format_changes = []
        elif after is None:
            kind, old_text, new_text = "deleted", self._text(before, suffix), ""
            format_changes = []
        elif self.mode == "writing" and suffix == ".docx":
            kind = "modified"
            text_changes, format_changes, old_text, new_text, hunks = _docx_changes(before, after)
        else:
            kind = "modified"
            old_text, new_text = self._text(before, suffix), self._text(after, suffix)
            format_changes = []
        if self.mode == "code" or suffix != ".docx" or before is None or after is None:
            hunks = _line_diff(old_text, new_text)
            text_changes = _text_changes(hunks)
        old_lines, new_lines = old_text.splitlines(), new_text.splitlines()
        for hunk in hunks:
            hunk["before_context"] = old_lines[max(0, hunk["before_start"] - 4):hunk["before_start"] - 1]
            hunk["after_context"] = new_lines[max(0, hunk["after_start"] - 4):hunk["after_start"] - 1]
            hunk["segments"] = (
                _segments(hunk["before"], hunk["after"])
                if len(hunk["before"]) + len(hunk["after"]) <= 4000 else []
            )
            hunk["hunk_rejectable"] = self.mode == "code" or suffix in {".md", ".markdown", ".txt", ".tex", ".latex"}
        if self.mode == "writing" and suffix == ".docx":
            for hunk in hunks:
                hunk["hunk_rejectable"] = False
        changed = text_changes or format_changes or kind in {"added", "deleted"} or self.mode == "code"
        if not changed:
            kind = "unchanged"
        return kind, {
            "path": path, "kind": kind, "hunks": hunks,
            "sentence_changes": text_changes, "format_changes": format_changes,
            "before_text": old_text, "after_text": new_text,
            "before_hash": _sha(before) if before is not None else None,
            "after_hash": _sha(after) if after is not None else None,
            "status": "pending",
            "summary": self._summary(kind, text_changes, format_changes),
        }

    def _text(self, data, suffix):
        if not data:
            return ""
        if self.mode == "writing" and suffix == ".docx":
            return "\n".join(unit["text"] for unit in parse_docx(data, allow_empty=True)["units"])
        return decode(data)[0]

    @staticmethod
    def _summary(kind, text_changes, format_changes):
        added = sum(1 for item in text_changes if item["kind"] in {"added", "modified"} and item["after"])
        deleted = sum(1 for item in text_changes if item["kind"] in {"deleted", "modified"} and item["before"])
        parts = []
        if kind == "added":
            parts.append("新增文件")
        elif kind == "deleted":
            parts.append("删除文件")
        elif added or deleted:
            parts.append(f"文本变更 {added} 处增加、{deleted} 处删除")
        if format_changes:
            parts.append(f"排版/格式变更 {len(format_changes)} 处")
        return "；".join(parts) or "文件内容无变化"

    def scan_run(self, run_id, *, include_payload=True, only_path=None):
        self.last_scan_changed = False
        incomplete = False
        if only_path is None:
            current, incomplete = self._snapshot_entries()
        else:
            target, metadata = self._tracked_snapshot_path(only_path)
            only_path = target.relative_to(self.files_root).as_posix()
            current = {only_path: (target, metadata.st_size, metadata.st_mtime_ns)} if metadata else {}
        stats = {}
        total = 0
        mutated = False
        with self.connect() as db:
            run = db.execute("SELECT * FROM review_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise ValueError("变更审视记录不存在。")
            self.snapshot_truncated |= bool(run["baseline_truncated"])
            query = "SELECT path,before_hash,after_hash,change_type FROM review_files WHERE run_id=?"
            params = (run_id,)
            if only_path is not None:
                query += " AND path=?"
                params += (only_path,)
            baseline = {row["path"]: row for row in db.execute(query, params)
                if self.mode == "code" or Path(row["path"]).suffix.lower() in TRACKED}
            if only_path is not None and only_path not in baseline:
                raise ValueError("文件不在当前审视记录中。")
            paths = sorted(set(baseline) | set(current))
            file_count = len(baseline)
            for path in paths:
                row = baseline.get(path)
                entry = current.get(path)
                # Without a complete baseline, an unknown file may predate the run; never offer to delete it as "added".
                if row is None and run["baseline_truncated"]:
                    continue
                # A file omitted by the budget is not a deletion.
                if entry is None and only_path is None and (
                    incomplete or not self._snapshot_path_missing(path)
                ):
                    self.snapshot_truncated = True
                    continue
                if row is None and file_count >= MAX_SNAPSHOT_FILES:
                    self.snapshot_truncated = True
                    continue
                limit = CODE_MAX_FILE_BYTES if self.mode == "code" else MAX_FILE_BYTES
                if entry and (entry[1] > limit or total + entry[1] > MAX_SNAPSHOT_TOTAL_BYTES):
                    self.snapshot_truncated = True
                    continue
                stamp = (entry[2], entry[1]) if entry else None
                cache_key = (run_id, path)
                if only_path is None and row and cache_key in self._file_stats and self._file_stats[cache_key] == stamp:
                    total += entry[1] if entry else 0
                    continue
                after = None
                if entry:
                    after = self._read_snapshot_file(entry[0], total)
                    if after is None:
                        continue
                    total += len(after)
                stats[cache_key] = stamp
                after_hash = _sha(after) if after is not None else None
                if row:
                    previous_hash = row["after_hash"] if (
                        row["change_type"] == "deleted" or row["after_hash"] is not None
                    ) else row["before_hash"]
                    if after_hash == previous_hash:
                        continue
                    before = db.execute(
                        "SELECT before_data FROM review_files WHERE run_id=? AND path=?", (run_id, path)
                    ).fetchone()["before_data"]
                    if (
                        before is None
                        and row["change_type"] == "unchanged"
                        and row["before_hash"] is not None
                        and run["status"] == "finished"
                    ):
                        # Baseline blob for unchanged files was pruned after finish_run().
                        continue
                else:
                    before = None
                kind, diff = self._change(path, before, after)
                values = (after, after_hash,
                          len(after) if after is not None else None, kind,
                          json.dumps(diff, ensure_ascii=False), run_id, path)
                if row is None:
                    db.execute("""INSERT INTO review_files
                                 (after_data,after_hash,after_size,change_type,diff_json,run_id,path)
                                 VALUES (?,?,?,?,?,?,?)""", values)
                    file_count += 1
                else:
                    db.execute("""UPDATE review_files SET after_data=?,after_hash=?,after_size=?,change_type=?,diff_json=?
                                  WHERE run_id=? AND path=?""", values)
                mutated = True
        self._file_stats.update(stats)
        self.last_scan_changed = mutated
        return self.run_payload(run_id) if include_payload else None

    def finish_run(self, run_id):
        try:
            self.scan_run(run_id, include_payload=False)
        finally:
            try:
                with self.connect() as db:
                    db.execute("UPDATE review_runs SET status='finished', finished_at=CURRENT_TIMESTAMP WHERE id=?",
                               (run_id,))
                    # Release baseline BLOBs for files that never changed in this finished run,
                    # keeping lightweight hashes/metadata intact while preventing multi-GB bloat.
                    db.execute(
                        "UPDATE review_files SET before_data=NULL WHERE run_id=? AND change_type='unchanged'",
                        (run_id,),
                    )
                    old_runs = [
                        row[0] for row in db.execute(
                            "SELECT id FROM review_runs WHERE status='finished' "
                            "ORDER BY started_at DESC, rowid DESC LIMIT -1 OFFSET ?",
                            (MAX_STORED_FINISHED_RUNS,),
                        ).fetchall()
                    ]
                    if old_runs:
                        placeholders = ",".join("?" for _ in old_runs)
                        db.execute(f"DELETE FROM review_files WHERE run_id IN ({placeholders})", old_runs)
                        db.execute(f"DELETE FROM review_runs WHERE id IN ({placeholders})", old_runs)
            finally:
                self._file_stats = {key: value for key, value in self._file_stats.items() if key[0] != run_id}
                if len(self._text_file_stats) > MAX_TEXT_STATS_CACHE:
                    self._text_file_stats.clear()
        return self.run_payload(run_id)

    def runs(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM review_runs ORDER BY started_at DESC, rowid DESC LIMIT 30")]

    def pending_count(self, run_id):
        with self.connect() as db:
            return db.execute("""
                SELECT COUNT(*) FROM review_files
                WHERE run_id=? AND change_type!='unchanged'
                  AND CASE WHEN json_array_length(diff_json, '$.hunks') > 0 THEN EXISTS (
                      SELECT 1 FROM json_each(diff_json, '$.hunks')
                      WHERE COALESCE(value -> '$.status', '"pending"') = '"pending"'
                  ) ELSE COALESCE(diff_json -> '$.status', '"pending"') = '"pending"' END
            """, (run_id,)).fetchone()[0]

    def change_map(self, run_id):
        with self.connect() as db:
            return {
                row["path"]: {"kind": row["change_type"], "status": row["review_status"], "run_id": run_id}
                for row in db.execute("""
                    SELECT path, change_type, CASE WHEN json_type(diff_json, '$.status') IS NULL THEN 'pending'
                        ELSE json_extract(diff_json, '$.status') END AS review_status
                    FROM review_files WHERE run_id=? AND change_type!='unchanged' ORDER BY path
                """, (run_id,))
            }

    def run_payload(self, run_id):
        with self.connect() as db:
            run = db.execute("SELECT * FROM review_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                return None
            rows = db.execute("SELECT path,change_type,diff_json FROM review_files INDEXED BY review_files_run_change WHERE run_id=? AND change_type!='unchanged' ORDER BY path", (run_id,)).fetchall()
        changes = []
        for row in rows:
            value = json.loads(row["diff_json"] or "{}")
            hunks = value.get("hunks", [])
            file_added = sum(len(hunk.get("after", "").splitlines()) for hunk in hunks)
            file_deleted = sum(len(hunk.get("before", "").splitlines()) for hunk in hunks)
            value.update({
                "id": f"{run_id}:{row['path']}", "path": row["path"], "kind": row["change_type"],
                "added_lines": file_added, "deleted_lines": file_deleted,
            })
            changes.append(value)
        pending_files = sum(
            1 for change in changes
            if (
                any(hunk.get("status", "pending") == "pending" for hunk in change.get("hunks", []))
                if change.get("hunks")
                else change.get("status", "pending") == "pending"
            )
        )
        pending_hunks = sum(
            1 for change in changes for hunk in change.get("hunks", [])
            if hunk.get("status", "pending") == "pending"
        )
        added_lines = sum(change["added_lines"] for change in changes)
        deleted_lines = sum(change["deleted_lines"] for change in changes)
        return {"id": run_id, "status": run["status"], "started_at": run["started_at"],
                "finished_at": run["finished_at"], "label": run["label"], "changes": changes,
                "change_count": len(changes), "added_lines": added_lines,
                "deleted_lines": deleted_lines, "pending_files": pending_files,
                "pending_hunks": pending_hunks}

    def _path(self, relative):
        if self.mode == "code":
            normalized = self.normalize_directory(relative)
            if not normalized:
                raise ValueError("项目文件路径无效。")
            return resolve_path(self.files_root, normalized)
        root = self.files_root.resolve()
        path = (root / relative).resolve()
        if path == root or not path.is_relative_to(root):
            raise ValueError("项目文件路径无效。")
        if path.relative_to(root).parts[0] == "skills":
            raise ValueError("项目文件路径无效。")
        return path

    def _atomic_write(self, path, data, *, expected_stat=None):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", delete=False, dir=path.parent,
                prefix=f".{path.name}.", suffix=".firefly-review-tmp",
            ) as stream:
                temporary = Path(stream.name)
                if self.mode == "code":
                    resolve_path(self.files_root, path)
                    resolve_path(self.files_root, temporary)
                stream.write(data)
            if expected_stat is not None:
                current = path.lstat()
                if (not os.path.samestat(current, expected_stat)
                        or current.st_mtime_ns != expected_stat.st_mtime_ns
                        or current.st_size != expected_stat.st_size):
                    raise ValueError("文件已在别处修改，请重新载入。")
                if os.name != "nt":
                    temporary.chmod(stat.S_IMODE(current.st_mode))
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _change_row(self, run_id, path):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM review_files WHERE run_id=? AND path=?", (run_id, path)
            ).fetchone()
        if row is None:
            raise ValueError("文件不在当前审视记录中。")
        return row

    def set_file_status(self, run_id, path, status):
        row = self._change_row(run_id, path)
        value = json.loads(row["diff_json"] or "{}")
        value["status"] = status
        for hunk in value.get("hunks", []):
            hunk["status"] = status
        with self.connect() as db:
            db.execute("UPDATE review_files SET diff_json=? WHERE run_id=? AND path=?",
                       (json.dumps(value, ensure_ascii=False), run_id, path))
        return self.run_payload(run_id)

    def set_all_status(self, run_id, status):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT path,diff_json FROM review_files WHERE run_id=? AND change_type!='unchanged' ORDER BY path",
                (run_id,),
            ).fetchall()
            for row in rows:
                value = json.loads(row["diff_json"] or "{}")
                value["status"] = status
                for hunk in value.get("hunks", []):
                    hunk["status"] = status
                db.execute("UPDATE review_files SET diff_json=? WHERE run_id=? AND path=?",
                           (json.dumps(value, ensure_ascii=False), run_id, row["path"]))
        return self.run_payload(run_id)

    def _check_restore_target(self, row):
        target, metadata = self._tracked_snapshot_path(row["path"])
        change_type = row["change_type"]
        expected_hash = row["after_hash"]
        error = "文件在审阅期间已被外部修改，已取消覆盖，请重新扫描审阅。"
        if change_type == "deleted":
            if metadata is not None:
                raise ValueError(error)
        elif expected_hash is not None:
            if metadata is None or _sha(target.read_bytes()) != expected_hash:
                raise ValueError(error)
        return target, metadata

    def _restore_file(self, row):
        target, metadata = self._check_restore_target(row)
        before = bytes(row["before_data"]) if row["before_data"] is not None else None
        if before is None:
            if metadata is not None:
                target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            self._atomic_write(target, before)

    def reject_file(self, run_id, path):
        self._restore_file(self._change_row(run_id, path))
        return self.scan_run(run_id, only_path=path)

    def reject_all_files(self, run_id):
        with self.connect() as db:
            rows = db.execute(
                "SELECT path,before_data,after_hash,change_type FROM review_files "
                "WHERE run_id=? AND change_type!='unchanged' ORDER BY path",
                (run_id,),
            ).fetchall()
        if not rows:
            return self.run_payload(run_id)
        for row in rows:
            self._check_restore_target(row)
        try:
            for row in rows:
                self._restore_file(row)
                # A restored file can have the cached size and timestamp.
                self._file_stats.pop((run_id, row["path"]), None)
        except (ValueError, OSError) as error:
            # Reconcile successful restores even if a later file could not be written.
            try:
                self.scan_run(run_id, include_payload=False)
            except (ValueError, OSError, sqlite3.Error) as scan_error:
                raise error from scan_error
            raise
        return self.scan_run(run_id)

    def reject_hunk(self, run_id, path, index):
        row = self._change_row(run_id, path)
        value = json.loads(row["diff_json"] or "{}")
        hunks = value.get("hunks", [])
        if not isinstance(index, int) or index < 0 or index >= len(hunks):
            raise ValueError("无效的变更块。")
        hunk = hunks[index]
        if not hunk.get("hunk_rejectable", False):
            raise ValueError("DOCX 格式/段落级变更请使用“拒绝此文件”整份恢复。")
        target, metadata = self._tracked_snapshot_path(path)
        if metadata is None:
            raise ValueError("当前文件不存在，无法拒绝此变更块。")
        data = target.read_bytes()
        if row["after_hash"] is not None and _sha(data) != row["after_hash"]:
            raise ValueError("文件在审阅期间已被外部修改，已取消覆盖，请重新扫描审阅。")
        text, encoding = decode(data)
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = text.splitlines(keepends=True)
        start = max(0, hunk["after_start"] - 1)
        end = hunk["after_end"]
        before_raw = bytes(row["before_data"]) if row["before_data"] is not None else None
        if before_raw is not None:
            before_text, _ = decode(before_raw)
            before_lines = before_text.splitlines(keepends=True)
            b_start = max(0, hunk["before_start"] - 1)
            b_end = hunk["before_end"]
            replacement = []
            newline = "\r\n" if "\r\n" in text else "\n"
            for line in before_lines[b_start:b_end]:
                replacement.append(line.rstrip("\r\n") + newline if line.endswith(("\r\n", "\n", "\r")) else line)
        else:
            before_items = hunk["before"].splitlines()
            replacement = [item + newline for item in before_items]
        if replacement and end < len(lines) and not replacement[-1].endswith(("\n", "\r")):
            replacement[-1] += newline
        if replacement and start > 0 and not lines[start - 1].endswith(("\n", "\r")):
            lines[start - 1] += newline
        lines[start:end] = replacement
        self._atomic_write(target, "".join(lines).encode(encoding))
        return self.scan_run(run_id, only_path=path)

    def can_edit(self, suffix, size):
        if size > CODE_MAX_FILE_BYTES:
            return False
        if self.mode == "writing":
            return suffix in TEXT_DOCUMENTS
        return suffix not in BINARY_EXTENSIONS and suffix not in CODE_IMAGE_EXTENSIONS

    @staticmethod
    def _editor_version(target, data):
        # Include the resolved filename: rebinding a project must invalidate old buffers.
        return _sha(os.fsencode(target) + b"\0" + data)

    def _editor_source(self, path):
        target, metadata = self._tracked_snapshot_path(path)
        if metadata is None:
            raise ValueError("文件已移动或删除。")
        if not self.can_edit(target.suffix.lower(), metadata.st_size):
            raise ValueError("仅支持编辑不超过 2 MB 的纯文本。")
        with target.open("rb") as stream:
            data = stream.read(CODE_MAX_FILE_BYTES + 1)
        if len(data) > CODE_MAX_FILE_BYTES:
            raise ValueError("仅支持编辑不超过 2 MB 的文本。")
        text, encoding = decode(data)
        return target, metadata, self._editor_version(target, data), text, encoding

    def read_editor(self, path):
        _, _, version, text, encoding = self._editor_source(path)
        return {"version": version, "content": text, "encoding": encoding}

    def compare_editor(self, path, revision, draft):
        target, _, version, disk, encoding = self._editor_source(path)
        if len(draft) > CODE_MAX_FILE_BYTES:
            raise ValueError("草稿过大，暂时无法对照。")
        identity = os.path.normcase(str(target))
        with self.connect() as db:
            history = [dict(row) for row in db.execute(
                "SELECT id, datetime(saved_at, 'localtime') AS saved_at FROM editor_history "
                "WHERE target=? ORDER BY id DESC", (identity,))]
            if revision:
                row = db.execute("SELECT content FROM editor_history WHERE target=? AND id=?",
                                 (identity, revision)).fetchone()
                if row is None:
                    raise ValueError("此版本已过期，请重新打开版本对照。")
                before = row["content"]
            else:
                before = disk
        before = before.replace("\r\n", "\n").replace("\r", "\n")
        # Keep the synchronous WebChannel call bounded even for generated or repetitive files.
        blocks = None
        if len(before) + len(draft) <= 400_000 and before.count("\n") + draft.count("\n") <= 6000:
            blocks = difflib.SequenceMatcher(None, before.split("\n"), draft.split("\n")).get_opcodes()
        return {"history": history, "content": before, "blocks": blocks,
                "disk_version": version, "disk_encoding": encoding}

    def save_editor(self, path, version, content):
        target, metadata, current, original, encoding = self._editor_source(path)
        if current != version:
            raise ValueError("磁盘文件已修改，草稿仍在。请打开「对照」核对两个版本。")
        if "\x00" in content or len(content) > CODE_MAX_FILE_BYTES:
            raise ValueError("仅支持保存不超过 2 MB 的纯文本。")
        # A browser textarea normalizes all line endings to LF.
        endings = re.findall(r"\r\n?|\n", original)
        newline = endings[0] if endings else "\n"
        content = content.replace("\r\n", "\n").replace("\r", "\n")
        if len(set(endings)) > 1:
            remaining = iter(endings)
            content = re.sub("\n", lambda _: next(remaining, newline), content)
        else:
            content = content.replace("\n", newline)
        data = content.encode(encoding)
        if len(data) > CODE_MAX_FILE_BYTES:
            raise ValueError("保存后的文件不能超过 2 MB。")
        if content != original:
            identity = os.path.normcase(str(target))
            with self.connect() as db:
                db.execute("INSERT INTO editor_history(target, content) VALUES (?,?)", (identity, original))
                db.execute("""DELETE FROM editor_history WHERE target=? AND id NOT IN (
                    SELECT id FROM editor_history WHERE target=? ORDER BY id DESC LIMIT 10
                )""", (identity, identity))
                self._atomic_write(target, data, expected_stat=metadata)
        return {"version": self._editor_version(target, data) if content != original else current}

    def read_file_preview(self, path):
        target = self._path(path)
        if not target.is_file():
            raise ValueError("项目文件不存在。")
        if self.mode == "code":
            suffix = target.suffix.lower()
            if suffix in CODE_IMAGE_EXTENSIONS:
                if target.stat().st_size > CODE_MAX_IMAGE_BYTES:
                    raise ValueError("预览图片不能超过 25 MB。")
                raw = target.read_bytes()
                from fireflyccw.web_media import WebMediaError, image_bytes_to_png

                try:
                    png_bytes, meta = image_bytes_to_png(raw)
                except WebMediaError as error:
                    raise ValueError(str(error)) from error
                svg_text = raw.decode("utf-8-sig", errors="replace") if suffix == ".svg" else ""
                return {
                    "path": path,
                    "kind": "image",
                    "data_url": f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}",
                    "format": meta["format"],
                    "width": meta["width"],
                    "height": meta["height"],
                    "bytes": len(raw),
                    "truncated": len(svg_text) > 200000,
                    "content": svg_text[:200000],
                }
            text = read_text_file(target, CODE_MAX_FILE_BYTES)
            return {"path": path, "content": text[:200000], "truncated": len(text) > 200000}
        suffix = target.suffix.lower()
        if suffix not in PREVIEWABLE:
            raise ValueError("该文件格式不支持预览。")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("预览文件不能超过 50 MB。")
        data = target.read_bytes()
        if suffix == ".docx":
            text = extract_docx_text(data, allow_empty=True)
        elif suffix == ".pdf":
            text = "\n\n".join(unit["text"] for unit in parse(data, suffix, allow_empty=True)["units"])
        else:
            text = decode(data)[0]
        return {"path": path, "content": text[:200000], "truncated": len(text) > 200000}

    def preview_document(self, relative):
        return self.read_file_preview(relative)

    def latest_run_id(self):
        with self.connect() as db:
            row = db.execute("SELECT id FROM review_runs ORDER BY started_at DESC, rowid DESC LIMIT 1").fetchone()
        return row["id"] if row else None

    def latest_run(self):
        run_id = self.latest_run_id()
        return self.run_payload(run_id) if run_id else None

    def preview_files(self):
        truncated = [False]
        entries = list(islice(
            _capture_truncation(
                self._iter_file_entries(include_code_images=(self.mode == "code")), truncated
            ),
            MAX_TREE_ENTRIES + 1,
        ))
        files = [{"path": relative, "suffix": path.suffix.lower(), "size": size}
                 for relative, path, size, _ in sorted(entries[:MAX_TREE_ENTRIES])]
        if self.mode == "code":
            for item in files:
                item["supported"] = True
                if item["suffix"] in CODE_IMAGE_EXTENSIONS:
                    item["kind"] = "image"
        return files, truncated[0] or len(entries) > MAX_TREE_ENTRIES

    def payload(self, run_id=None):
        selected = self.run_payload(run_id) if run_id else self.latest_run()
        files, truncated = self.preview_files()
        return {"run": selected, "runs": self.runs(), "files": files, "files_truncated": truncated}
