"""Read-only repository tools and shared, dependency-free file filters."""

import fnmatch
import os
import re
import shutil
import stat
import subprocess
from functools import lru_cache
from pathlib import Path, PureWindowsPath

IGNORED_DIRS = {
    ".git", ".fireflycw", "node_modules", "__pycache__", ".venv", "venv", ".uv-cache",
    "dist", "build", "target", ".next", ".nuxt", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".idea", ".vscode", "coverage", "htmlcov", ".tox", ".eggs",
}
BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".tar",
    ".gz", ".7z", ".exe", ".dll", ".so", ".pyd", ".pyc", ".whl", ".sqlite",
    ".sqlite3", ".db", ".mp3", ".mp4", ".woff", ".woff2", ".ttf", ".otf",
    ".docx", ".xlsx", ".pptx",
}
SEARCH_MAX_FILE_BYTES = 1024 * 1024
MAX_SCAN_ENTRIES = 10_000


def is_link(path: Path) -> bool:
    metadata = path.lstat()
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def resolve_path(workspace_root: Path, path: str | Path = "") -> Path:
    """Resolve an in-workspace path, rejecting links, junctions and traversal."""
    root = Path(workspace_root).absolute()
    if is_link(root):
        raise ValueError("工作区不能是符号链接或 reparse point。")
    root = root.resolve(strict=True)
    raw = str(path).replace("\\", "/")
    target = Path(raw)
    if not target.is_absolute() and PureWindowsPath(raw).drive:
        raise ValueError("路径必须位于工作区内。")
    target = target if target.is_absolute() else root / target
    try:
        parts = target.relative_to(root).parts
    except ValueError:
        raise ValueError("路径必须位于工作区内。") from None
    current = root
    for part in parts:
        if (part == ".." or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                or re.search(r'[<>:"|?*\x00-\x1f]', part)):
            raise ValueError("路径包含无效名称或父目录跳转。")
        current /= part
        try:
            if is_link(current):
                raise ValueError("不允许访问符号链接或 reparse point。")
        except FileNotFoundError:
            pass
    resolved = current.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("路径必须位于工作区内。")
    return resolved


def match_glob(relative: str, pattern: str) -> bool:
    """Match slash-separated globs; ** spans directories, * does not."""
    if "/" not in pattern:
        return fnmatch.fnmatchcase(relative.rsplit("/", 1)[-1], pattern)
    parts, patterns = relative.split("/"), pattern.split("/")

    @lru_cache(None)
    def match(i, j):
        if j == len(patterns):
            return i == len(parts)
        if patterns[j] == "**":
            return match(i, j + 1) or (i < len(parts) and match(i + 1, j))
        return i < len(parts) and fnmatch.fnmatchcase(parts[i], patterns[j]) and match(i + 1, j + 1)

    return match(0, 0)


class IgnoreRules:
    """Root .gitignore rules, plus directories never useful to repository tools."""

    def __init__(self, root: Path, *, internal_skills: bool | None = None):
        self.root = Path(root)
        self.internal_skills = (
            ".fireflycw" in self.root.parts if internal_skills is None else internal_skills
        )
        self.rules = []
        self._included_dirs = set()
        try:
            source = resolve_path(self.root, ".gitignore")
            with source.open("rb") as stream:
                text = stream.read(SEARCH_MAX_FILE_BYTES).decode("utf-8-sig")
        except (OSError, ValueError):
            return
        # shortcut: root rules only, use a full gitignore engine if nested rule parity is needed.
        for line in text.splitlines():
            line = line.rstrip()
            if not line or line.startswith("#"):
                continue
            negate = line.startswith("!")
            if negate:
                line = line[1:]
            if line.startswith(("\\#", "\\!")):
                line = line[1:]
            anchored, directory = line.startswith("/"), line.endswith("/")
            pattern = line.strip("/")
            if pattern:
                self.rules.append((pattern, negate, anchored, directory))

    def __call__(self, relative: str, is_dir: bool = False) -> bool:
        parts = relative.replace("\\", "/").strip("/").split("/")
        for index in range(1, len(parts) + 1):
            directory = index < len(parts) or is_dir
            name = parts[index - 1]
            if directory and (
                name.lower() in IGNORED_DIRS or (self.internal_skills and name == "skills")
            ):
                return True
            if name.lower().endswith(".firefly-review-tmp"):
                return True
            candidate, ignored = "/".join(parts[:index]), False
            if directory and candidate in self._included_dirs:
                continue
            for pattern, negate, anchored, dir_only in self.rules:
                if dir_only and not directory:
                    continue
                matches = (fnmatch.fnmatchcase(candidate, pattern) if anchored and "/" not in pattern
                           else match_glob(candidate, pattern))
                if matches:
                    ignored = not negate
            if ignored:
                return True
            if directory:
                self._included_dirs.add(candidate)
        return False


def is_binary(path: Path, data: bytes | None = None) -> bool:
    if path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    if data is None:
        with path.open("rb") as stream:
            data = stream.read(8192)
    return b"\x00" in data[:8192]


def read_text_file(path: Path, max_bytes: int) -> str:
    """Bounded UTF-8/GB18030 read without document/Office conversion."""
    if path.stat().st_size > max_bytes or is_binary(path):
        raise ValueError("文件是二进制或超过文本大小限制。")
    with path.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes or b"\x00" in data:
        raise ValueError("文件是二进制或超过文本大小限制。")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别文本编码，请使用 UTF-8 或 GB18030。")


def _walk(root, start, ignores, *, max_depth=None):
    """Yield (path, directory, depth); return whether enumeration was truncated."""
    pending, visited, truncated = [(start, 0)], 0, False
    while pending:
        directory, depth = pending.pop()
        try:
            directory = resolve_path(root, directory)
            prefix = directory.relative_to(root).as_posix()
            prefix = "" if prefix == "." else prefix + "/"
            with os.scandir(directory) as scan:
                children = []
                for entry in scan:
                    visited += 1
                    if visited > MAX_SCAN_ENTRIES:
                        break
                    path = Path(entry.path)
                    if entry.is_symlink() or is_link(path):
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                    if not is_dir and not entry.is_file(follow_symlinks=False):
                        continue
                    if not ignores(prefix + entry.name, is_dir):
                        children.append((path, is_dir))
            dirs = []
            for path, is_dir in sorted(children, key=lambda item: (not item[1], item[0].name.lower())):
                yield path, is_dir, depth
                if is_dir:
                    if max_depth is None or depth + 1 < max_depth:
                        dirs.append((path, depth + 1))
                    else:
                        truncated = True
            if visited > MAX_SCAN_ENTRIES:
                return True
            pending.extend(reversed(dirs))
        except (OSError, ValueError):
            truncated = True
    return truncated


def _run(args, root, timeout):
    return subprocess.run(
        args, cwd=root, capture_output=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
    )


def coding_tools(workspace_root: Path) -> list:
    """Bind read-only LangChain tools to one repository."""
    from langchain_core.tools import tool

    root = resolve_path(workspace_root)

    def git(args, timeout=10):
        executable = shutil.which("git")
        if not executable:
            return "未安装 Git。"
        try:
            check = _run([executable, "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root),
                          "rev-parse", "--is-inside-work-tree"], root, timeout)
            if check.returncode or check.stdout.strip() != "true":
                return "工作区不是 Git 仓库。"
            result = _run([executable, "--no-pager", "--no-optional-locks", "--literal-pathspecs",
                           "-c", "core.quotePath=false", "-c", "core.fsmonitor=false", *args], root, timeout)
            return (result.stdout if not result.returncode else result.stderr).strip() or "无变更。"
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"Git 查询失败：{error}"

    def git_path(path):
        target = resolve_path(root, path)
        return target.relative_to(root).as_posix()

    @tool
    def repo_overview(max_depth: int = 3, max_entries: int = 200) -> str:
        """概览仓库技术栈、关键配置、忽略构建产物的目录树和 Git 状态。"""
        max_depth, max_entries = max(1, min(max_depth, 10)), max(1, min(max_entries, 1000))
        ignores = IgnoreRules(root)
        configs = {
            "pyproject.toml": "Python", "requirements.txt": "Python", "setup.py": "Python",
            "package.json": "JavaScript/TypeScript", "tsconfig.json": "TypeScript",
            "Cargo.toml": "Rust", "go.mod": "Go", "Makefile": "Make",
            "CMakeLists.txt": "C/C++", "pom.xml": "Java/Maven", "build.gradle": "Gradle",
            "Dockerfile": "Docker", "README.md": "说明", "AGENTS.md": "Agent 规范",
            "CLAUDE.md": "Agent 规范",
        }
        found = []
        for name, stack in configs.items():
            try:
                if not ignores(name) and resolve_path(root, name).is_file():
                    found.append(f"{name} ({stack})")
            except (OSError, ValueError):
                continue
        lines = ["关键文件：" + (", ".join(found) or "未检测到"), "目录树："]
        walk = _walk(root, root, ignores, max_depth=max_depth)
        truncated = False
        for index in range(max_entries + 1):
            try:
                path, is_dir, depth = next(walk)
            except StopIteration as result:
                truncated |= bool(result.value)
                break
            if index == max_entries:
                truncated = True
                break
            lines.append("  " * depth + path.relative_to(root).as_posix() + ("/" if is_dir else ""))
        if truncated:
            lines.append("目录树已截断（深度、条目或扫描上限）。")
        if (root / ".git").exists() and shutil.which("git"):
            lines.append("分支：" + git(["branch", "--show-current"], 5))
            status = git(["status", "--short", "--", "."], 5).splitlines()
            lines.extend(["Git 状态：", *status[:30]])
            if len(status) > 30:
                lines.append("Git 状态已截断至 30 行。")
        return "\n".join(lines)

    @tool
    def code_search(query: str, path: str = "", glob_pattern: str = "", regex: bool = False,
                    case_sensitive: bool = False, max_results: int = 50) -> str:
        """搜索仓库文本，支持子路径、glob 和正则；跳过忽略目录、二进制和超过 1MB 的文件。"""
        try:
            start = resolve_path(root, path)
            ignores = IgnoreRules(root)
            if start != root and ignores(start.relative_to(root).as_posix(), start.is_dir()):
                return "路径已被忽略。"
            if not start.exists():
                return "搜索路径不存在。"
            if not query or "\n" in query or "\r" in query:
                return "请输入非空的单行搜索表达式。"
            pattern = re.compile(query if regex else re.escape(query), 0 if case_sensitive else re.I)
            limit = max(1, min(max_results, 1000))
            candidates = (_walk(root, start, ignores) if start.is_dir()
                          else iter([(start, False, 0)]))
            hits, files, truncated = [], [], False
            while True:
                try:
                    candidate, is_dir, _ = next(candidates)
                except StopIteration as result:
                    truncated = bool(result.value)
                    break
                relative = candidate.relative_to(root).as_posix()
                if is_dir or (glob_pattern and not match_glob(relative, glob_pattern)):
                    continue
                try:
                    candidate = resolve_path(root, candidate)
                    if candidate.stat().st_size <= SEARCH_MAX_FILE_BYTES and not is_binary(candidate):
                        files.append(candidate)
                except (OSError, ValueError):
                    continue
            executable = shutil.which("rg")
            if executable:
                for offset in range(0, len(files), 32):
                    args = [executable, "--no-config", "--no-heading", "--line-number", "--color", "never",
                            "--with-filename", "--no-ignore", "--hidden", "--max-filesize", "1M",
                            "--max-count", str(limit + 1)]
                    if not regex:
                        args.append("--fixed-strings")
                    if not case_sensitive:
                        args.append("--ignore-case")
                    args += ["--", query, *[str(p) for p in files[offset:offset + 32]]]
                    result = _run(args, root, 15)
                    if result.returncode not in (0, 1):
                        return "搜索失败：" + result.stderr[:1000]
                    for line in result.stdout.splitlines():
                        # rg emits the absolute whitelisted filename; present a repository-relative path.
                        prefix = str(root) + os.sep
                        if line.startswith(prefix):
                            line = line[len(prefix):]
                        filename, separator, match = line.partition(":")
                        line = filename.replace("\\", "/") + separator + match
                        hits.append(line[:240] + ("…" if len(line) > 240 else ""))
                        if len(hits) > limit:
                            break
                    if len(hits) > limit:
                        break
            else:
                for candidate in files:
                    try:
                        text = read_text_file(resolve_path(root, candidate), SEARCH_MAX_FILE_BYTES)
                    except (OSError, ValueError):
                        continue
                    for number, line in enumerate(text.splitlines(), 1):
                        if pattern.search(line):
                            hits.append(f"{candidate.relative_to(root).as_posix()}:{number}:"
                                        + line[:240] + ("…" if len(line) > 240 else ""))
                            if len(hits) > limit:
                                break
                    if len(hits) > limit:
                        break
            output = "\n".join(hits[:limit]) or "未找到匹配。"
            if len(hits) > limit or truncated:
                output += "\n结果已截断，请缩小搜索范围。"
            return output
        except (OSError, ValueError, re.error, subprocess.TimeoutExpired) as error:
            return f"搜索失败：{error}"

    @tool
    def git_status() -> str:
        """读取当前仓库的简短 Git 状态，不修改索引或文件。"""
        return git(["status", "--short", "--branch", "--", "."])

    @tool
    def git_diff(path: str = "", staged: bool = False, max_chars: int = 24000) -> str:
        """读取暂存或未暂存差异，可限定仓库内路径并限制输出长度。"""
        try:
            args = ["diff", "--no-ext-diff", "--no-textconv", "--no-color"]
            if staged:
                args.append("--cached")
            result = git([*args, "--", git_path(path)])
            limit = max(1, min(max_chars, 200000))
            return result[:limit] + ("\n差异已截断。" if len(result) > limit else "")
        except (OSError, ValueError) as error:
            return f"Git 路径无效：{error}"

    @tool
    def git_log(limit: int = 15, path: str = "") -> str:
        """读取最近的简短提交日志，可限定仓库内路径。"""
        try:
            return git(["log", "--oneline", "--no-color", "--no-show-signature", f"-{max(1, min(limit, 100))}",
                        "--", git_path(path)])
        except (OSError, ValueError) as error:
            return f"Git 路径无效：{error}"

    return [repo_overview, code_search, git_status, git_diff, git_log]
