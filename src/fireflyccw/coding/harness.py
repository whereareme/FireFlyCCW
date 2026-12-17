"""Deep Agents harness pieces specific to coding mode."""

from __future__ import annotations

from pathlib import Path

from deepagents import FilesystemPermission
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT

from fireflyccw.coding.tools import is_link
from fireflyccw.context import ContextMeter


CODE_DEFAULT_RUBRIC = (
    "implement/debug 验收标准：已读取并检查所有修改文件，修改后对相关文件运行 code_diagnostics；"
    "已运行相关测试或检查，未运行的项目必须明确说明；不得编造文件、行号、输出或测试结果，"
    "不得引入与任务无关的修改。"
)

SENSITIVE_WRITE_PATTERNS = [
    "/.env",
    "/.env.*",
    "/**/.env",
    "/**/.env.*",
    "/.git/**",
    "/**/*.pem",
    "/**/*.key",
]

CODE_FILESYSTEM_TOOLS = [
    "ls",
    "read_file",
    "write_file",
    "edit_file",
    "delete",
    "glob",
]


def build_code_permissions(
    *, readonly: bool, protect_sensitive: bool = True
) -> list[FilesystemPermission] | None:
    if readonly:
        return [FilesystemPermission(["write"], ["/**"], mode="deny")]
    if protect_sensitive:
        return [
            FilesystemPermission(
                ["write"], list(SENSITIVE_WRITE_PATTERNS), mode="deny"
            )
        ]
    return None


def build_code_filesystem_middleware(backend: BackendProtocol) -> FilesystemMiddleware:
    return FilesystemMiddleware(backend=backend, tools=list(CODE_FILESYSTEM_TOOLS))


def _is_real_file(path: Path, *, max_bytes: int | None = None) -> bool:
    try:
        if is_link(path) or not path.is_file():
            return False
        return max_bytes is None or path.stat().st_size <= max_bytes
    except OSError:
        return False


def _is_real_dir(path: Path) -> bool:
    try:
        return not is_link(path) and path.is_dir()
    except OSError:
        return False


def discover_workspace_memory_sources(workspace_root: Path) -> list[str]:
    root = Path(workspace_root)
    sources = [
        f"/{name}"
        for name in ("AGENTS.md", "CLAUDE.md")
        if _is_real_file(root / name, max_bytes=131072)
    ]
    # This file lives under .fireflycw, which is ignored by Git and excluded
    # from packaged updates. It is an optional local project guide for the
    # assistant and must never be required for repository operation.
    local_guide = root / ".fireflycw" / "PROJECT_GUIDE.md"
    if _is_real_file(local_guide, max_bytes=131072):
        sources.append("/.fireflycw/PROJECT_GUIDE.md")
    return sources


def discover_local_project_guide(workspace_root: Path) -> list[str]:
    """Return only the ignored, workspace-local guide for every project turn.

    AGENTS.md and CLAUDE.md remain opt-in through the code preference. The
    local FireFlyCCW guide is an app-owned navigation map and is safe to load
    by default when a project supplies it.
    """
    root = Path(workspace_root)
    if _is_real_file(root / ".fireflycw" / "PROJECT_GUIDE.md", max_bytes=131072):
        return ["/.fireflycw/PROJECT_GUIDE.md"]
    return []


def _contains_skill_file(directory: Path) -> bool:
    if _is_real_file(directory / "SKILL.md"):
        return True
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    return any(
        _is_real_dir(entry) and _is_real_file(entry / "SKILL.md")
        for entry in entries
    )


def discover_workspace_skill_sources(workspace_root: Path) -> list[str]:
    root = Path(workspace_root)
    sources = []
    for relative in (".firefly/skills", ".agents/skills"):
        current = root
        valid = True
        for part in Path(relative).parts:
            current = current / part
            if not _is_real_dir(current):
                valid = False
                break
        if valid and _contains_skill_file(current):
            sources.append(f"/{relative}/")
    return sources


def build_code_subagents(
    *,
    files: Path,
    readonly: bool,
    enable_shell: bool,
    summarization,
    on_usage,
    skills,
    repo_tools,
    analysis_tools_readonly,
    shell_tools,
) -> list[dict]:
    del files
    sub_mw = [summarization]
    if on_usage is not None:
        sub_mw.append(ContextMeter(on_usage=on_usage))
    readonly_permissions = [FilesystemPermission(["write"], ["/**"], mode="deny")]
    return [
        {
            "name": "explorer",
            "description": "只读探索代码仓库并提炼与当前任务直接相关的发现。",
            "system_prompt": (
                "你是代码仓库探索专家。只读理解结构、调用关系和实现，"
                "返回简洁结论，并给出准确的仓库相对文件路径与行号；不要修改文件，"
                "不要输出无关目录或冗长过程。"
            ),
            "tools": [*repo_tools, *analysis_tools_readonly],
            "middleware": list(sub_mw),
            "permissions": readonly_permissions,
        },
        {
            "name": "reviewer",
            "description": "独立审查代码或差异，寻找缺陷、回归、边界条件与安全问题。",
            "system_prompt": (
                "你是独立代码审查专家。检查给定差异或实现中的 bug、回归、"
                "边界条件和安全问题，按严重程度返回简洁发现，并给出准确文件路径与行号；"
                "只读，不修改文件。"
            ),
            "tools": [*repo_tools, *analysis_tools_readonly],
            "middleware": list(sub_mw),
            "permissions": readonly_permissions,
        },
        {
            "name": "verifier",
            "description": "运行针对性诊断或测试并定位根因，简洁汇报验证结果。",
            "system_prompt": (
                "你是验证与故障排查专家。优先运行相关 code_diagnostics、测试或检查，"
                "定位失败根因并简洁汇报实际结果；不要编造输出，不要刷屏，不修改文件。"
            ),
            "tools": [
                *repo_tools,
                *analysis_tools_readonly,
                *(shell_tools if (enable_shell and not readonly) else ()),
            ],
            "middleware": list(sub_mw),
            "permissions": readonly_permissions,
        },
        {
            **GENERAL_PURPOSE_SUBAGENT,
            "middleware": list(sub_mw),
            "skills": skills,
        },
    ]
