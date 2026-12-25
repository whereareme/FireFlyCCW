"""Provider reasoning, incremental think tags and bounded, non-content tool traces."""

import json
import re
import time

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage

MAX_REASONING = 120_000
MAX_STEPS = 128
TRUNCATED = "\n…（内容过长，已截断）"
TOOL_REPLY_FALLBACK = "最后一条工具指令没有执行，未能生成完整答复。"


def is_tool_markup(text: str, *, streaming=False) -> bool:
    """Detect bare provider calls, including prefixes split across streamed tokens."""
    prefix = text.lstrip()[:10].replace("｜", "|").upper()
    return bool(prefix) and any(
        prefix.startswith(marker) or (streaming and marker.startswith(prefix))
        for marker in ("<||DSML||", "<|DSML|")
    )


def clipped(value, limit):
    if not isinstance(value, str):
        return ""
    return value if len(value) <= limit else value[:limit - len(TRUNCATED)] + TRUNCATED


_SENTENCE_END = ".。!?！？"
# Skip fences and inline code (even unfinished streams) before matching bold text.
_REASONING_MARKUP = re.compile(
    r"^ {0,3}(?P<fence>(?P<marker>`|~)(?P=marker){2,})[^\n]*\n"
    r".*?(?:^ {0,3}(?P=fence)(?P=marker)*[ \t]*\r?$|\Z)"
    r"|(?P<ticks>`+).*?(?:(?<!`)(?P=ticks)(?!`)|\Z)"
    r"|(?P<bold>(?<!\\)\*\*(?!\s)(?:[^*`\r\n]|`[^`\r\n]*`)+(?<!\s)\*\*)",
    re.MULTILINE | re.DOTALL,
)


def normalize_reasoning_text(text: str) -> str:
    """Separate colliding summary headings without guessing at ordinary token boundaries."""
    if "**" not in text or ("****" not in text and not any(c + "**" in text for c in _SENTENCE_END)):
        return text
    parts = []
    start, previous_end = 0, -1
    for match in _REASONING_MARKUP.finditer(text):
        if not match["bold"]:
            continue
        pos = match.start()
        initial = text[pos + 2]
        after_sentence = (
            pos > 0 and text[pos - 1] in _SENTENCE_END
            and (initial.isupper() or re.match(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", initial))
        )
        if pos == previous_end or after_sentence:
            parts.append(text[start:pos])
            start = pos
        previous_end = match.end()
    if not parts:
        return text
    parts.append(text[start:])
    return "\n\n".join(parts)


def _bounded_reasoning(value):
    raw = clipped(value, MAX_REASONING)
    return clipped(normalize_reasoning_text(raw), MAX_REASONING)


def _append_reasoning(existing: str, incoming: str) -> str:
    # Only a new asterisk can complete a heading. Avoid rescanning on every token.
    if "*" not in incoming:
        return clipped(existing + incoming, MAX_REASONING)
    return _bounded_reasoning(existing + incoming)


def provider_reasoning(data):
    return normalize_reasoning_text(_raw_provider_reasoning(data))


def _raw_provider_reasoning(data):
    """Only accept public text fields, never encrypted reasoning or signatures."""
    if not isinstance(data, dict):
        return ""

    def text(value):
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return "".join(part for item in value if (part := text(item)))
        if not isinstance(value, dict):
            return ""
        summary = value.get("summary")
        if isinstance(summary, list):
            result = "".join(
                text(item.get("text"))
                for item in summary
                if isinstance(item, dict)
            )
            if result:
                return result
        for key in ("thinking", "reasoning", "text"):
            result = text(value.get(key))
            if result:
                return result
        return ""

    for key in ("reasoning_content", "reasoning"):
        value = data.get(key)
        if isinstance(value, (str, dict, list)) and (result := text(value)):
            return result
    return ""


def message_parts(message, *, text_separator=""):
    """Return (reasoning, text) without reading tool payloads or opaque blocks."""
    reasoning, text = _raw_message_parts(message, text_separator=text_separator)
    return normalize_reasoning_text(reasoning), text


def _raw_message_parts(message, *, text_separator=""):
    content = message.content
    if isinstance(content, str):
        return _raw_provider_reasoning(message.additional_kwargs), content
    reasoning, text = [], []
    for block in content:
        if isinstance(block, str):
            text.append(block)
        elif isinstance(block, dict):
            kind = block.get("type")
            if kind in {"text", "output_text"} and isinstance(block.get("text"), str):
                text.append(block["text"])
            elif kind in {"thinking", "reasoning"}:
                value = block.get("thinking") or block.get("reasoning") or block.get("text")
                if isinstance(value, str):
                    reasoning.append(value)
                else:
                    for summary in block.get("summary", []) or []:
                        if isinstance(summary, dict) and isinstance(summary.get("text"), str):
                            reasoning.append(summary["text"])
    # Some adapters expose the same reasoning in both normalized blocks and kwargs.
    return "".join(reasoning) or _raw_provider_reasoning(message.additional_kwargs), text_separator.join(text)


class ThinkParser:
    """Hold only a possible tag suffix; unfinished thoughts never become replies."""

    def __init__(self):
        self.pending = ""
        self.depth = 0

    def feed(self, text):
        self.pending += text
        reasoning, content = [], []
        while self.pending:
            match = re.search(r"</?think>", self.pending, re.IGNORECASE)
            destination = reasoning if self.depth else content
            if match:
                destination.append(self.pending[:match.start()])
                if match.group().lower() == "<think>":
                    self.depth += 1
                else:
                    self.depth = max(0, self.depth - 1)
                self.pending = self.pending[match.end():]
                continue
            lower = self.pending.lower()
            keep = max(
                (size for tag in ("<think>", "</think>") for size in range(1, len(tag))
                 if lower.endswith(tag[:size])),
                default=0,
            )
            destination.append(self.pending[:-keep] if keep else self.pending)
            self.pending = self.pending[-keep:] if keep else ""
            break
        return "".join(reasoning), "".join(content)

    def finish(self):
        pending, self.pending = self.pending, ""
        if self.depth:
            # A dangling closing-tag prefix is markup, not reasoning text.
            return ("" if "</think>".startswith(pending.lower()) else pending), ""
        return "", pending


def split_thinking(text):
    parser = ThinkParser()
    reasoning, content = parser.feed(text)
    tail_reasoning, tail_content = parser.finish()
    return reasoning + tail_reasoning, content + tail_content


def needs_chinese_translation(text: str) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    text = re.sub(r"(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[ \t]*$|\Z)", "", text)
    text = re.sub(r"(`+).*?\1", "", text, flags=re.S)
    text = re.sub(r"(?:https?://|www\.)\S+", "", text, flags=re.I)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return latin >= 24 and cjk / max(1, latin + cjk) < 0.25


def translate_reasoning_to_chinese(model, reasoning: str, *, on_usage=None) -> str | None:
    if not needs_chinese_translation(reasoning) or type(model).__name__ == "OfflineModel":
        return None
    prompt = (
        "请仅将下方 <reasoning> 标签内的英文内容准确、自然地翻译为简体中文。"
        "保留专有名词、论文术语、英文缩写、工具名与文件路径，保持原有分段结构；"
        "只输出简体中文译文，不要输出标签、解释或任何其他内容。\n\n"
        f"<reasoning>\n{reasoning}\n</reasoning>"
    )
    try:
        response = model.invoke([HumanMessage(content=prompt)])
        usage = getattr(response, "usage_metadata", None)
        if usage and on_usage:
            try:
                on_usage(source="thinking_translate", **{
                    key: usage.get(key, 0)
                    for key in ("input_tokens", "output_tokens", "total_tokens")
                })
            except Exception:
                pass
        _, text = message_parts(response)
        _, translated = split_thinking(text)
        translated = re.sub(r"^\s*<reasoning>\s*|\s*</reasoning>\s*$", "", translated.strip(), flags=re.I).strip()
        if not translated or needs_chinese_translation(translated):
            return None
        return clipped(translated, MAX_REASONING) or None
    except Exception:
        return None


_LABELS = {
    "add_reminder": "添加任务提醒",
    "get_weather": "查询天气", "web_search": "联网搜索", "write_todos": "更新任务规划",
    "fetch_web_page": "读取网页正文", "download_web_file": "下载网络文件",
    "search_web_images": "搜索网络图片", "fetch_web_image": "下载网络图片",
    "show_workspace_image": "展示本地图片",
    "inspect_document": "读取文档", "revise_document": "修改文档", "draft_document": "撰写文档",
    "search_literature": "检索文献", "verify_citation": "核验引文",
    "search_literature_library": "检索文献库", "get_library_item": "查看文献详情",
    "get_research_report": "读取项目科研报告",
    "add_library_item": "保存文献到文献库", "read_library_pdf": "精读文献库 PDF",
    "fetch_paper_fulltext": "读取在线全文", "read_local_pdf": "精读本地 PDF",
    "view_pdf_page": "查看论文图表", "generate_image": "绘制图像",
    "browser_video": "操作视频", "browser_snapshot": "读取网页", "browser_screenshot": "截取网页",
    "browser_click": "点击网页元素", "browser_open": "打开网页", "browser_close": "关闭浏览器页面",
    "ls": "查看文件列表", "read_file": "读取文件", "write_file": "写入文件",
    "move_file": "移动文件", "copy_file": "复制文件",
    "project_overview": "查看项目结构", "repo_overview": "概览仓库结构",
    "code_search": "搜索代码", "code_outline": "查看代码大纲",
    "find_symbols": "查找符号定义", "code_diagnostics": "代码语法体检",
    "git_status": "查看 Git 状态", "git_diff": "查看 Git 差异", "git_log": "查看 Git 提交",
    "git_show": "查看提交详情", "git_blame": "查看代码归属",
    "run_command": "执行终端命令",
    "start_background_command": "启动后台命令", "check_background_command": "查看后台输出",
    "stop_background_command": "停止后台命令", "list_background_commands": "查看后台任务",
    "save_code_memory": "保存工程记忆", "query_code_memory": "查询工程记忆",
    "list_code_memory": "查看工程记忆",
    "edit_file": "编辑文件", "glob": "查找文件", "grep": "搜索文件", "delete": "删除文件",
    "task": "执行子任务",
}


def safe_detail(value):
    if not isinstance(value, str):
        return ""
    # Whitelisted fields can still contain pasted credentials, URLs or binary data.
    value = re.sub(r"data:[^\s]+|https?://[^\s]+", "[链接已隐藏]", value, flags=re.I)
    value = re.sub(r"\bBearer\s+\S+|\bsk-[A-Za-z0-9_-]+", "[已隐藏]", value, flags=re.I)
    value = re.sub(
        r"""(?i)(?:api[_ -]?key|access[_ -]?token|token|password|secret|密钥|密码)\s*["']?\s*[:=：]\s*["']?[^\s,;，；]+""",
        "[已隐藏]", value,
    )
    value = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[邮箱已隐藏]", value)
    value = re.sub(r"[A-Za-z0-9+/_=-]{40,}", "[长数据已隐藏]", value)
    return clipped(" ".join(value.split()), 180)


def tool_step(call):
    name = call.get("name", "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    detail = ""
    if name == "browser_video":
        detail = {"open": "打开视频页", "play": "播放", "pause": "暂停", "next": "下一条",
                  "search": "搜索抖音视频", "open_result": "播放搜索结果", "watch": "继续观看视频",
                  "previous": "上一条", "snapshot": "查看当前视频", "like": "点赞并核对状态",
                  "comments": "查看视频评论", "comment": "发布视频评论" if args.get("submit") else "填写评论草稿",
                  "share": "分享视频" if args.get("submit") else "查看分享对象",
                  "share_status": "核对分享回执",
                  "share_reason": "单独补发分享理由",
                  "group_read": "读取抖音群消息", "group_send": "发送抖音群消息",
                  "group_reply": "引用回复抖音群消息", "contact_read": "读取抖音私聊",
                  "contact_send": "发送抖音私信", "contact_reply": "引用回复抖音私信",
                  "publish": "提交抖音作品" if args.get("submit") else "上传并填写视频作品",
                  "screenshot": "截取画面", "takeover": "等待接管"}.get(safe_detail(args.get("action")), "")
    elif name == "get_weather":
        detail = safe_detail(args.get("location"))
    elif name in {"web_search", "search_literature", "search_web_images", "find_symbols"}:
        detail = safe_detail(args.get("query"))
    elif name == "fetch_web_page":
        detail = safe_detail(args.get("url"))
    elif name == "download_web_file":
        detail = safe_detail(args.get("save_path") or args.get("url"))
    elif name == "fetch_web_image":
        detail = safe_detail(args.get("caption") or args.get("save_path") or args.get("url"))
    elif name == "show_workspace_image":
        detail = safe_detail(args.get("caption") or args.get("file_path"))
    elif name in {"code_outline", "code_diagnostics", "git_blame"}:
        detail = safe_detail(args.get("path") or "/")
    elif name == "git_show":
        ref = safe_detail(args.get("ref") or "HEAD")
        path = safe_detail(args.get("path"))
        detail = f"{ref} · {path}".strip(" ·")
    elif name in {"move_file", "copy_file"}:
        src = safe_detail(args.get("source"))
        dst = safe_detail(args.get("destination"))
        detail = f"{src} → {dst}".strip(" →")
    elif name == "start_background_command":
        detail = safe_detail(args.get("command"))
    elif name in {"check_background_command", "stop_background_command"}:
        detail = safe_detail(args.get("task_id"))
    elif name == "verify_citation":
        detail = safe_detail(args.get("doi") or args.get("title"))
    elif name == "fetch_paper_fulltext":
        detail = safe_detail(args.get("arxiv_id") or args.get("doi") or args.get("keyword"))
    elif name == "view_pdf_page":
        detail = safe_detail(args.get("file_path") or args.get("arxiv_id") or args.get("doi"))
        if type(args.get("page")) is int:
            detail = f"{detail} · 第 {args['page']} 页".strip(" ·")
    elif name == "generate_image":
        detail = safe_detail(args.get("caption") or args.get("prompt"))
    elif name == "read_local_pdf":
        detail = safe_detail(args.get("file_path"))
        if isinstance(args.get("keyword"), str) and args["keyword"].strip():
            detail = f"{detail} · {safe_detail(args['keyword'])}".strip(" ·")
    elif name in {"project_overview", "repo_overview"}:
        detail = safe_detail(args.get("path") or "/")
    elif name == "code_search":
        detail = safe_detail(args.get("query") or args.get("pattern"))
        if isinstance(args.get("path"), str) and args["path"].strip():
            detail = f"{detail} · {safe_detail(args['path'])}".strip(" ·")
    elif name in {"git_diff", "git_log"}:
        detail = safe_detail(args.get("path"))
    elif name == "run_command":
        detail = safe_detail(args.get("command"))
    elif name in {"save_code_memory", "query_code_memory"}:
        detail = safe_detail(args.get("title") or args.get("key") or args.get("query"))
    elif name in {"glob", "grep"}:
        pattern = safe_detail(args.get("pattern"))
        path = safe_detail(args.get("file_path") or args.get("path"))
        detail = f"{pattern} · {path}".strip(" ·") if pattern and path else (pattern or path)
    elif name in {"inspect_document", "revise_document", "draft_document", "ls",
                  "read_file", "write_file", "edit_file"}:
        detail = safe_detail(args.get("file_path") or args.get("path"))
        for key, label in (("edits", "处编辑"), ("blocks", "个段落")):
            if isinstance(args.get(key), list):
                detail = f"{detail} · {len(args[key])} {label}".strip(" ·")
    elif name == "delete":
        detail = safe_detail(args.get("path") or args.get("file_path"))
    elif name == "write_todos" and isinstance(args.get("todos"), list):
        detail = f"共 {len(args['todos'])} 项任务"
    elif name == "task":
        subagent = safe_detail(args.get("subagent_type"))
        description = safe_detail(args.get("description"))
        detail = " · ".join(part for part in (subagent, description) if part)
    return {
        "id": clipped(call.get("id"), 160), "tool": safe_detail(name),
        "label": ("悬停查看菜单" if name == "browser_click" and args.get("hover")
                  else "查看网页画面" if name == "browser_snapshot" and args.get("visual")
                  else _LABELS.get(name, "执行工具")), "detail": detail,
        "status": "running", "result": "",
    }


def tool_result(message, tool=""):
    """Summarize outcome only; file bodies and provider error bodies stay private."""
    if message.artifact == {"skipped_for_steering": True}:
        return "skipped", "收到插话，未执行"
    failed = message.status == "error"
    if not failed and (tool or message.name) in ("browser_video", "browser_click"):
        content = message.content
        if isinstance(content, list) and content and isinstance(content[0], dict):
            content = content[0].get("text")
        if isinstance(content, str) and content.startswith("已观看 "):
            summary = content.partition("\n")[0]
            return ("error" if "卡顿" in summary else "done"), safe_detail(summary)
    if isinstance(message.content, str):
        if (tool or message.name or "").startswith("browser_"):
            if message.content.startswith(("浏览器操作失败", "浏览器工具出错", "浏览器已拦截")):
                return "error", "操作未完成"
            if message.content.startswith("点赞结果未确认"):
                return "error", "点赞未确认"
            if message.content.startswith("该视频已赞"):
                return "skipped", "已赞，未重复点击"
            if message.content.startswith("作品已上传并填好文案"):
                return "done", "作品已准备，尚未发布"
            if message.content.startswith("创作者中心已确认提交作品"):
                return "done", "已提交作品"
            if message.content.startswith("作品提交结果未确认"):
                return "error", "作品提交未确认"
            if message.content.startswith(("已在目标群确认发出", "已在目标会话确认发出", "已在目标会话确认补发")):
                return "done", message.content.rstrip("。")
            if message.content.startswith(("群消息发送未确认", "群消息未发送", "会话消息发送未确认", "会话消息未发送")):
                return "error", "消息未确认"
            if message.content.startswith(("群消息已尝试发送", "会话消息已尝试发送")):
                return "skipped", "未重复发送"
            if message.content.startswith("已确认视频分享成功。"):
                if message.content == "已确认视频分享成功。":
                    return "done", "视频已分享"
                if "确认发出分享理由。" in message.content:
                    return "done", "视频与理由已发送"
                return "error", "视频已分享，理由未确认"
            if message.content.startswith(("视频分享结果未确认", "页面提示视频分享失败")):
                if "确认发出分享理由。" in message.content:
                    return "done", "点评已发送，卡片编号未核实"
                return "error", "视频分享未确认"
            if message.content.startswith("分享理由发送结果未确认"):
                return "error", "理由发送未确认"
            if message.content.startswith("分享理由已尝试发送"):
                return "skipped", "未重复发送理由"
            if message.content.startswith(("该视频已向同一对象", "此前已确认分享成功")):
                return "skipped", "未重复分享"
            if message.content.startswith("分享进度（只读）"):
                return "done", safe_detail(message.content.partition("。")[0])
            if message.content.startswith("评论发送结果未确认"):
                return "error", "评论发送未确认"
            if message.content.startswith("页面提示评论发送失败"):
                return "error", "评论发送失败"
            if message.content.startswith("同一视频的相同评论"):
                return "skipped", "未重复发送"
            if message.content.startswith("评论草稿已填入"):
                return "done", "草稿未发送"
            if message.content.startswith("已确认当前视频评论发布成功"):
                return "done", "评论已发布"
        if (tool or message.name) == "run_command":
            first_line = message.content.partition("\n")[0].strip()
            if first_line.startswith("命令已拒绝"):
                return "skipped", "已拒绝"
            if first_line.startswith("命令已取消") or first_line == "状态：cancelled":
                return "skipped", "已取消"
            if first_line == "状态：timeout":
                return "error", "已超时"
            if first_line == "状态：failed":
                return "error", "命令失败"
        if message.content.lstrip().lower().startswith(("error:", "error ", "错误：")):
            failed = True
        if len(message.content) < 65_536:
            try:
                value = json.loads(message.content)
            except ValueError:
                value = None
            if isinstance(value, dict):
                failed |= bool(value.get("error")) or any(
                    value.get(key) is False for key in ("ok", "success", "saved")
                )
    return ("error", "执行失败") if failed else ("done", "已完成")


def _bounded_todos(value):
    if not isinstance(value, list):
        return []
    return [
        {"content": safe_detail(item["content"]), "status": item["status"]}
        for item in value[:MAX_STEPS]
        if isinstance(item, dict) and isinstance(item.get("content"), str)
        and item.get("status") in ("pending", "in_progress", "completed")
    ]


def bounded_thinking(value):
    if not isinstance(value, dict):
        return None
    steps = []
    source_steps = value.get("steps")
    for step in (source_steps if isinstance(source_steps, list) else [])[:MAX_STEPS]:
        if not isinstance(step, dict):
            continue
        steps.append({
            **{key: clipped(step.get(key), limit) for key, limit in
               (("id", 160), ("tool", 80), ("label", 80), ("detail", 180), ("result", 180))},
            **({"subgraph": True, "agent_label": safe_detail(step.get("agent_label"))}
               if step.get("subgraph") else {}),
            "status": step.get("status") if step.get("status") in {"running", "done", "skipped", "error"} else "error",
        })
    todos = _bounded_todos(value.get("todos"))
    reasoning = _bounded_reasoning(value.get("reasoning"))
    if not reasoning.strip() and not steps and not todos:
        return None
    duration = value.get("duration_ms", 0)
    duration = min(duration, 86_400_000) if isinstance(duration, (int, float)) and duration >= 0 else 0
    return {"reasoning": reasoning, "steps": steps, "duration_ms": int(duration),
            **({"todos": todos} if todos else {})}


class ThinkingStream:
    """One request's main-agent stream; model updates reconcile streamed chunks."""

    def __init__(self):
        self.started = time.monotonic()
        self.reasoning_before = ""
        self.reasoning = ""
        self.content = ""
        self.steps = {}
        self.turn_id = None
        self.parser = ThinkParser()
        self.has_tools = False
        self.completed_turns = set()
        self._hold_video_reply = False
        self.todos: list[dict] = []
        self.rubric: dict | None = None
        self._namespace_labels: dict[str, str] = {}
        self._task_labels: dict[str, str] = {}

    def _turn(self, key):
        if key == self.turn_id:
            return
        self._flush()
        self.reasoning_before = clipped(
            self.reasoning_before + self.reasoning + ("\n\n" if self.reasoning else ""), MAX_REASONING,
        )
        self.reasoning, self.content = "", ""
        self.turn_id, self.has_tools = key, False
        self.parser = ThinkParser()

    def _flush(self):
        reasoning, content = self.parser.finish()
        self.reasoning = _append_reasoning(self.reasoning, reasoning)
        if not self.has_tools:
            self.content += content

    def _namespace_key(self, namespace):
        return "/".join(str(part) for part in namespace)

    def _step_key(self, call_key, namespace):
        return call_key if not namespace else f"{self._namespace_key(namespace)}::{call_key}"

    def _subgraph_label(self, namespace):
        key = self._namespace_key(namespace)
        if key in self._namespace_labels:
            return self._namespace_labels[key]
        for task_id, label in self._task_labels.items():
            if task_id in key:
                self._namespace_labels[key] = label
                return label
        for step in reversed(list(self.steps.values())):
            if step.get("tool") == "task" and step.get("status") == "running" and not step.get("subgraph"):
                label = self._task_labels.get(step.get("id", ""))
                if label:
                    self._namespace_labels[key] = label
                    return label
        return "子代理"

    def _extract_state(self, update):
        if not isinstance(update, dict):
            return
        todos = update.get("todos")
        if isinstance(todos, list):
            self.todos = _bounded_todos(todos)
        status = update.get("_rubric_status")
        iterations = update.get("_rubric_iterations")
        if status is not None or iterations is not None:
            self.rubric = {
                **(self.rubric or {}),
                **({"status": status} if isinstance(status, str) else {}),
                **({"iterations": iterations} if isinstance(iterations, int) else {}),
            }

    def _record_tool_calls(self, message, *, namespace=(), call_prefix=None):
        immediate = False
        for index, call in enumerate(message.tool_calls):
            if not isinstance(call, dict):
                continue
            call_key = call.get("id") or f"{call_prefix or message.id or 'model'}-tool-{index}"
            step_key = self._step_key(call_key, namespace)
            if step_key in self.steps or len(self.steps) >= MAX_STEPS:
                continue
            call = {**call, "id": step_key}
            step = tool_step(call)
            step["subgraph"] = bool(namespace)
            step["agent_label"] = self._subgraph_label(namespace) if namespace else ""
            self.steps[step_key] = step
            if call.get("name") == "task" and not namespace:
                args = call.get("args") if isinstance(call.get("args"), dict) else {}
                self._task_labels[str(call_key)] = (
                    safe_detail(args.get("subagent_type")) or "子代理"
                )
            if not namespace and call.get("name") == "write_todos":
                args = call.get("args") if isinstance(call.get("args"), dict) else {}
                if isinstance(args.get("todos"), list):
                    self._extract_state({"todos": args["todos"]})
            immediate = True
        return immediate

    def consume(self, kind, data, *, namespace=()):
        """Return True for tool boundaries that must bypass token throttling."""
        immediate = False
        is_subgraph = bool(namespace)
        if kind == "messages":
            message, metadata = data
            metadata = metadata if isinstance(metadata, dict) else {}
            if not isinstance(message, AIMessageChunk) or metadata.get("langgraph_node") != "model":
                return False
            if is_subgraph:
                return False
            key = message.id or f"model-{metadata.get('langgraph_step')}"
            if key in self.completed_turns:
                return False
            self._turn(key)
            reasoning, text = _raw_message_parts(message)
            tagged, plain = self.parser.feed(text)
            self.reasoning = _append_reasoning(self.reasoning, reasoning + tagged)
            if message.tool_call_chunks or message.tool_calls:
                self.has_tools = True
                self.content = ""
            if not self.has_tools:
                self.content += plain
        elif kind == "updates":
            if not is_subgraph:
                self._extract_state(data)
            for node, update in data.items():
                if not isinstance(update, dict):
                    continue
                if not is_subgraph:
                    self._extract_state(update)
                messages = update.get("messages") or []
                if isinstance(messages, (AIMessage, ToolMessage)):
                    messages = [messages]
                for message in messages:
                    if node == "model" and isinstance(message, AIMessage):
                        if is_subgraph:
                            immediate |= self._record_tool_calls(message, namespace=namespace)
                            continue
                        active_key = self.turn_id
                        reconcile = active_key is not None and active_key not in self.completed_turns
                        key = active_key if reconcile else (message.id or active_key or "model")
                        if key in self.completed_turns:
                            continue
                        if not reconcile:
                            self._turn(key)
                        reasoning, text = _raw_message_parts(message)
                        tagged, plain = split_thinking(text)
                        self.reasoning = _bounded_reasoning(reasoning + tagged)
                        self.has_tools = bool(message.tool_calls)
                        self.content = "" if self.has_tools else plain
                        self.parser = ThinkParser()
                        self.completed_turns.add(key)
                        if reconcile:
                            self.completed_turns.add(active_key)
                            if message.id:
                                self.completed_turns.add(message.id)
                        immediate |= self._record_tool_calls(message, call_prefix=key)
                    elif isinstance(message, ToolMessage):
                        if not is_subgraph and message.name == "browser_video":
                            from fireflyccw.video_receipt import share_notice
                            notice = share_notice(message.content)
                            if notice is not None:
                                self._hold_video_reply = bool(notice)
                        step_key = self._step_key(message.tool_call_id, namespace)
                        if step_key not in self.steps and not namespace:
                            step_key = message.tool_call_id
                        if step_key not in self.steps:
                            continue
                        step = self.steps[step_key]
                        step["status"], step["result"] = tool_result(message, step["tool"])
                        immediate = True
        return immediate

    def finish(self, *, failed=False):
        self._flush()
        if is_tool_markup(self.content):
            self.content = TOOL_REPLY_FALLBACK
        for step in self.steps.values():
            if step["status"] == "running":
                step.update(status="error", result="请求中断" if failed else "未收到工具结果")

    def snapshot(self):
        wait_for_receipt = self._hold_video_reply and self.turn_id not in self.completed_turns
        return {
            "reasoning": _bounded_reasoning(self.reasoning_before + self.reasoning),
            "steps": [dict(step) for step in self.steps.values()],
            "content": "" if wait_for_receipt or is_tool_markup(self.content, streaming=True) else self.content,
            "duration_ms": round((time.monotonic() - self.started) * 1000),
            "todos": list(self.todos),
            **({"rubric": dict(self.rubric)} if self.rubric is not None else {}),
        }
