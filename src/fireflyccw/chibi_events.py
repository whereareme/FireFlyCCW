"""Map conversation and playback events to the casual Q outfit's animation names."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence


# Use ThinkingStream's tool IDs. Labels are localized and details can contain
# user data. The desktop only needs the selected animation, never a trace.
_TOOLS = {
    "search": {
        "web_search", "search_literature", "search_literature_library", "search_web_images",
        "verify_citation", "code_search", "find_symbols", "glob", "grep", "search_chat_memory",
        "query_code_memory", "get_weather",
    },
    "book": {
        "fetch_web_page", "read_library_pdf", "read_local_pdf", "view_pdf_page",
        "fetch_paper_fulltext", "inspect_document", "get_research_report", "get_library_item",
        "get_writing_memory", "list_code_memory", "browser_snapshot",
    },
    "write": {
        "draft_document", "revise_document", "save_domain_map", "save_paper_note",
        "save_story_bible", "save_character", "save_plot_thread", "save_chapter_card",
        "save_code_memory", "save_chat_memory", "promote_note_to_writing_memory",
    },
    "download": {"download_web_file", "fetch_web_image"},
    "draw": {"generate_image"},
    "watch": {"show_workspace_image", "browser_screenshot", "browser_video"},
    "fix": {"code_diagnostics"},
    "code": {
        "run_command", "start_background_command", "check_background_command",
        "stop_background_command", "code_outline", "git_diff", "git_blame", "git_show",
        "git_log", "git_status", "repo_overview",
    },
}
_POSE_BY_TOOL = {tool: pose for pose, tools in _TOOLS.items() for tool in tools}
_REPAIR = re.compile(r"修复|修错|排错|报错|调试|排查|修一下|\b(?:bug|debug|fix)\b", re.I)


def task_pose(
    mode: str,
    *,
    steps: Sequence[Mapping] = (),
    user_text: str = "",
    reading_mode: str = "",
    error: str = "",
    cancelled: bool = False,
    completed: bool = False,
    chat_mood: str = "",
) -> str:
    """Choose one pose for a request start, live snapshot, or terminal result."""
    if cancelled or error == "请求已取消。":
        return "idle"
    if error:
        return "down"
    if completed:
        return (chat_mood or "happy") if mode == "chat" else "proud"

    # A completed parallel call must not hide another tool still in flight.
    # Keep the last tool pose through the following stream of text tokens.
    step = next((s for s in reversed(steps) if s.get("status") == "running"),
                steps[-1] if steps else {})
    if step.get("status") == "error":
        return "fix" if mode == "code" else "confused"
    tool = step.get("tool")
    if tool in _POSE_BY_TOOL:
        return _POSE_BY_TOOL[tool]
    if mode == "code":
        return "fix" if _REPAIR.search(user_text) else "code"
    if tool in {"write_file", "edit_file"} or reading_mode == "polish":
        return "write"
    if tool == "read_file" or reading_mode:
        return "book"
    return "write" if mode == "writing" else "thinking"


def memory_pose(result: Mapping | None) -> str | None:
    """An extractor can finish successfully without committing any memory."""
    if not result or result.get("skipped") or result.get("ok") is False:
        return None
    fields = ("nodes", "edges", "supersedes", "open_loops", "resolved_loops", "synced_files", "new_alerts")
    changed = any(result.get(key) for key in fields)
    return "write" if changed or any(result.get("extracted_counts", {}).values()) else None


def voice_pose(state: Mapping, current_mood: str) -> str | None:
    """Only start a speaking pose from rest. Existing expressions keep lip sync."""
    if not state.get("speaking") or state.get("source_id") == "companion:loading":
        return None
    return "smile" if current_mood in {"idle", "thinking"} else None
