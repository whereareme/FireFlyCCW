"""Native OpenAI Codex CLI (app-server) bridge for FireFlyCCW.

Reuses the user's local ``codex login`` credentials directly through the official
``codex app-server --stdio`` JSON-RPC 2.0 server—no reverse proxy or API key
required. FireFlyCCW LangChain tools are exposed natively via ``dynamicTools``
and executed in-process when Codex sends ``item/tool/call`` requests.
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Iterator
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool as langchain_tool
from pydantic import BaseModel, ConfigDict, Field

from fireflyccw.antigravity_acp import (
    _DATA_URI_RE,
    _discover_skills,
    _emit_usage,
    _format_history_context,
    _is_path_under,
    _parse_structured_response,
    _plain_text,
    _sanitize_schema_for_mcp,
    _tool_input_schema,
    _tool_output_to_mcp_content,
)

logger = logging.getLogger(__name__)

CODEX_PROVIDER = "codex"
CODEX_DEFAULT_COMMAND = "codex"
CODEX_LOCAL_KEY_MARKER = "local-codex-login"
CODEX_DOWNLOAD_URL = "https://developers.openai.com/codex/cli"
CODEX_INSTALL_COMMAND_WIN = "npm install -g @openai/codex"
CODEX_INSTALL_COMMAND_POSIX = "npm install -g @openai/codex"
CODEX_LOGIN_COMMAND = "codex login"


class CodexError(RuntimeError):
    """User-facing error raised by the local OpenAI Codex CLI (app-server) bridge."""


def _creation_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def codex_install_command() -> str:
    return CODEX_INSTALL_COMMAND_WIN if os.name == "nt" else CODEX_INSTALL_COMMAND_POSIX


def resolve_codex_command(configured: str = "") -> list[str]:
    """Locate the local ``codex`` executable without invoking a shell."""
    raw = str(configured or "").strip()
    if raw and raw.lower() != CODEX_DEFAULT_COMMAND:
        if any(ch in raw for ch in ("\n", "\r", "\0")):
            raise CodexError("Codex CLI 路径包含无效字符。")
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return [str(candidate)]
        found = shutil.which(raw)
        if found:
            return [found]
        raise CodexError(
            f"找不到指定的 Codex CLI 可执行文件：{raw}。"
            f"请确认路径正确，或前往 {CODEX_DOWNLOAD_URL} 下载安装后重试。"
        )
    found = shutil.which("codex")
    if found:
        return [found]
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        app_data = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        for candidate in (
            Path(local_app_data) / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe",
            Path(local_app_data) / "OpenAI" / "Codex" / "bin" / "codex.exe",
            Path(local_app_data) / "codex" / "bin" / "codex.exe",
            Path(app_data) / "npm" / "codex.cmd",
            Path.home() / ".cargo" / "bin" / "codex.exe",
        ):
            if candidate.is_file():
                return [str(candidate)]
    raise CodexError(
        f"未检测到本机 Codex CLI（codex）。请先运行 `{codex_install_command()}` 或前往 {CODEX_DOWNLOAD_URL} 安装，"
        f"安装后在终端执行 `{CODEX_LOGIN_COMMAND}` 登录即可使用。"
    )


def codex_cli_status(configured: str = "") -> dict[str, Any]:
    """Inspect local Codex CLI installation state for the Settings UI guide."""
    install_cmd = codex_install_command()
    try:
        resolved = resolve_codex_command(configured)
        exe = resolved[0]
        return {
            "provider": CODEX_PROVIDER,
            "display_name": "Codex CLI (codex)",
            "installed": True,
            "resolved_path": exe,
            "download_url": CODEX_DOWNLOAD_URL,
            "install_command": install_cmd,
            "login_command": CODEX_LOGIN_COMMAND,
            "message": f"已检测到本机 Codex CLI：{exe}",
        }
    except CodexError as exc:
        return {
            "provider": CODEX_PROVIDER,
            "display_name": "Codex CLI (codex)",
            "installed": False,
            "resolved_path": "",
            "download_url": CODEX_DOWNLOAD_URL,
            "install_command": install_cmd,
            "login_command": CODEX_LOGIN_COMMAND,
            "message": str(exc),
        }


def _infer_context_window(model_id: str) -> int:
    lower = (model_id or "").lower()
    if any(token in lower for token in ("gpt-6", "gpt-5", "codex")):
        return 400_000
    if any(token in lower for token in ("o3", "o4", "gpt-4.1")):
        return 200_000
    return 200_000


def _translate_codex_error(error: Any) -> str:
    if isinstance(error, dict):
        message = str(error.get("message") or error.get("additionalDetails") or error.get("data") or error)
    else:
        message = str(error or "")
    lower = message.lower()
    if any(word in lower for word in ("auth", "login", "unauthenticated", "unauthorized", "sign in", "credential")):
        return "Codex CLI 尚未登录或凭据已过期，请先在终端运行 `codex login` 登录后重试。"
    if any(word in lower for word in ("quota", "rate limit", "usage limit", "too many requests", "429")):
        return f"Codex 账号额度不足或触发限流：{message}"
    if "model" in lower and any(word in lower for word in ("not found", "unknown", "invalid", "unavailable")):
        return f"当前账号不可用此 Codex 模型，请刷新模型列表后重新选择：{message}"
    return f"Codex CLI 调用失败：{message or '未知错误'}"


def _langchain_content_to_codex_inputs(content: Any) -> list[dict[str, Any]]:
    """Convert LangChain string or multimodal content blocks into Codex UserInput items."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    items: list[dict[str, Any]] = []
    if isinstance(content, list):
        for part in content:
            if isinstance(part, str):
                if part:
                    items.append({"type": "text", "text": part})
                continue
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind in ("text", "output_text", "input_text") and isinstance(part.get("text"), str):
                if part["text"]:
                    items.append({"type": "text", "text": part["text"]})
            elif kind == "image_url":
                image_url = part.get("image_url")
                url = image_url.get("url") if isinstance(image_url, dict) else image_url
                if isinstance(url, str) and url.strip():
                    clean = url.strip()
                    if clean.startswith(("data:", "http://", "https://")):
                        items.append({"type": "image", "url": clean})
                    elif Path(clean).is_file():
                        items.append({"type": "localImage", "path": clean})
            elif kind == "image":
                if isinstance(part.get("url"), str) and part["url"].strip():
                    items.append({"type": "image", "url": part["url"].strip()})
                elif isinstance(part.get("data"), str) and part.get("mimeType"):
                    items.append({
                        "type": "image",
                        "url": f"data:{part['mimeType']};base64,{part['data']}",
                    })
                elif isinstance(part.get("base64"), str):
                    mime = str(part.get("mime_type") or "image/png")
                    items.append({"type": "image", "url": f"data:{mime};base64,{part['base64']}"})
                elif isinstance(part.get("path"), str) and Path(part["path"]).is_file():
                    items.append({"type": "localImage", "path": part["path"]})
    if not items:
        text = str(content)
        if text:
            items.append({"type": "text", "text": text})
    return items


def _messages_to_codex_prompt_and_system(messages: list[BaseMessage]) -> tuple[str, list[dict[str, Any]]]:
    """Split LangChain messages into (system_text, codex_user_inputs)."""
    system_parts: list[str] = []
    turns: list[BaseMessage] = []
    for msg in messages:
        if isinstance(msg, SystemMessage):
            text = _plain_text(msg.content).strip()
            if text:
                system_parts.append(text)
        else:
            turns.append(msg)

    inputs: list[dict[str, Any]] = []
    if len(turns) == 1 and isinstance(turns[0], HumanMessage):
        inputs = _langchain_content_to_codex_inputs(turns[0].content)
    else:
        for msg in turns:
            role = (
                "用户" if isinstance(msg, HumanMessage)
                else "助手" if isinstance(msg, AIMessage)
                else "工具" if isinstance(msg, ToolMessage)
                else str(getattr(msg, "type", "消息"))
            )
            msg_inputs = _langchain_content_to_codex_inputs(msg.content)
            if not msg_inputs:
                continue
            first = msg_inputs[0]
            if first.get("type") == "text":
                inputs.append({"type": "text", "text": f"[{role}]\n{first['text']}"})
                inputs.extend(msg_inputs[1:])
            else:
                inputs.append({"type": "text", "text": f"[{role}]"})
                inputs.extend(msg_inputs)
    if not inputs:
        inputs = [{"type": "text", "text": "你好"}]
    return "\n\n".join(system_parts), inputs


def _mcp_blocks_to_codex_tool_items(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert MCP-style content blocks into Codex DynamicToolCallOutputContentItem items."""
    items: list[dict[str, Any]] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            items.append({"type": "inputText", "text": str(block.get("text") or "")})
        elif kind == "image" and isinstance(block.get("data"), str):
            mime = str(block.get("mimeType") or "image/png")
            items.append({"type": "inputImage", "imageUrl": f"data:{mime};base64,{block['data']}"})
    if not items:
        items.append({"type": "inputText", "text": ""})
    return items


class _DynamicToolRegistry:
    """In-process registry executing FireFlyCCW LangChain tools for Codex ``item/tool/call``."""

    def __init__(
        self,
        tools: list[Any],
        *,
        cancel_event: threading.Event | None = None,
        callbacks: list[Any] | None = None,
        max_tool_calls: int | None = None,
        on_return_direct: Callable[[dict[str, Any]], None] | None = None,
    ):
        self._tools: dict[str, Any] = {}
        self._specs: list[dict[str, Any]] = []
        self._return_direct_tools: set[str] = set()
        for item in tools or []:
            name = getattr(item, "name", "")
            if not name or name in self._tools:
                continue
            self._tools[name] = item
            if bool(getattr(item, "return_direct", False)):
                self._return_direct_tools.add(name)
            self._specs.append({
                "type": "function",
                "name": name,
                "description": (getattr(item, "description", "") or name).strip(),
                "inputSchema": _sanitize_schema_for_mcp(_tool_input_schema(item)),
            })
        self._cancel_event = cancel_event
        self._callbacks = list(callbacks or [])
        self._max_tool_calls = int(max_tool_calls) if max_tool_calls and int(max_tool_calls) > 0 else None
        self._on_return_direct = on_return_direct
        self._call_count = 0
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = {}
        self._ordered_ids: list[str] = []

    @property
    def specs(self) -> list[dict[str, Any]]:
        return list(self._specs)

    @property
    def tool_names(self) -> set[str]:
        return set(self._tools)

    @property
    def has_return_direct(self) -> bool:
        return bool(self._return_direct_tools)

    def pop_record(self, call_id: str, tool_name: str = "") -> dict[str, Any] | None:
        with self._lock:
            if call_id and call_id in self._records:
                rec = self._records.pop(call_id)
                if call_id in self._ordered_ids:
                    self._ordered_ids.remove(call_id)
                return rec
            if tool_name:
                for cid in list(self._ordered_ids):
                    rec = self._records.get(cid)
                    if rec and rec.get("name") == tool_name:
                        self._ordered_ids.remove(cid)
                        return self._records.pop(cid)
            return None

    def drain_unconsumed_records(self) -> list[dict[str, Any]]:
        with self._lock:
            out = [self._records.pop(cid) for cid in self._ordered_ids if cid in self._records]
            self._ordered_ids.clear()
            self._records.clear()
            return out

    def _notify_callbacks(self, method: str, *args: Any, **kwargs: Any) -> None:
        for cb in self._callbacks:
            fn = getattr(cb, method, None)
            if callable(fn):
                try:
                    fn(*args, **kwargs)
                except Exception:
                    logger.debug("Callback %s failed during Codex tool execution", method, exc_info=True)

    def execute(self, params: dict[str, Any]) -> dict[str, Any]:
        call_id = str(params.get("callId") or f"call-{uuid4().hex[:10]}")
        name = str(params.get("tool") or "").strip()
        raw_args = params.get("arguments")
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args)
                args = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                args = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}

        tool_obj = self._tools.get(name)
        if tool_obj is None:
            return {
                "success": False,
                "contentItems": [{"type": "inputText", "text": f"未知工具：{name}"}],
            }
        if self._cancel_event is not None and self._cancel_event.is_set():
            return {
                "success": False,
                "contentItems": [{"type": "inputText", "text": "操作已取消。"}],
            }
        with self._lock:
            if self._max_tool_calls is not None and self._call_count >= self._max_tool_calls:
                limit_text = (
                    f"本轮工具调用次数已达到上限（{self._max_tool_calls} 次）。"
                    "请不要再调用工具，直接基于已有结果整理最终回答。"
                )
                return {
                    "success": False,
                    "contentItems": [{"type": "inputText", "text": limit_text}],
                }
            self._call_count += 1

        run_id = uuid4()
        self._notify_callbacks(
            "on_tool_start",
            {"name": name},
            json.dumps(args, ensure_ascii=False, default=str),
            run_id=run_id,
            inputs=args,
        )
        try:
            output = tool_obj.invoke(args)
            mcp_blocks, raw_content, is_error, artifact = _tool_output_to_mcp_content(output)
            status = "error" if is_error else "success"
            if is_error:
                self._notify_callbacks("on_tool_error", RuntimeError(_plain_text(raw_content)), run_id=run_id)
            else:
                self._notify_callbacks("on_tool_end", output, run_id=run_id, name=name)
        except Exception as exc:
            err_text = f"工具 {name} 执行失败：{exc}"
            mcp_blocks = [{"type": "text", "text": err_text}]
            raw_content = err_text
            is_error = True
            status = "error"
            artifact = None
            self._notify_callbacks("on_tool_error", exc, run_id=run_id)

        record = {
            "call_id": call_id,
            "name": name,
            "args": dict(args),
            "content": raw_content,
            "status": status,
            "artifact": artifact,
            "return_direct": name in self._return_direct_tools and not is_error,
        }
        with self._lock:
            self._records[call_id] = record
            self._ordered_ids.append(call_id)
        if record["return_direct"] and callable(self._on_return_direct):
            try:
                self._on_return_direct(record)
            except Exception:
                logger.debug("Codex return_direct callback failed", exc_info=True)
        return {
            "success": not is_error,
            "contentItems": _mcp_blocks_to_codex_tool_items(mcp_blocks),
        }


class CodexAppServerClient:
    """Line-delimited JSON-RPC 2.0 stdio client for ``codex app-server --stdio``."""

    def __init__(
        self,
        command: str = "",
        *,
        timeout: float = 180.0,
        cancel_event: threading.Event | None = None,
    ):
        self.command = command
        self.timeout = float(timeout)
        self.cancel_event = cancel_event
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 0
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._pending_lock = threading.Lock()
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_lines: list[str] = []
        self._closed = False
        self._initialized = False
        self._turn_lock = threading.Lock()
        self._on_notification: Callable[[str, dict[str, Any]], None] | None = None
        self._on_server_request: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None
        self._active_turn_done: threading.Event | None = None
        self._active_turn_thread_id: str = ""
        self._active_turn_id: str = ""
        self._active_turn_result: dict[str, Any] = {}
        self._active_turn_error: BaseException | None = None

    def is_alive(self) -> bool:
        return (
            not self._closed
            and self._initialized
            and self._proc is not None
            and self._proc.poll() is None
        )

    def start(self) -> dict[str, Any]:
        if self._proc is not None and self._initialized:
            return {}
        exe = resolve_codex_command(self.command)
        argv = [*exe, "app-server", "--stdio"]
        env = dict(os.environ)
        env.setdefault("NO_COLOR", "1")
        try:
            self._proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                creationflags=_creation_flags(),
            )
        except OSError as exc:
            raise CodexError(f"无法启动 Codex CLI（codex app-server）：{exc}") from exc

        self._closed = False
        self._reader_thread = threading.Thread(
            target=self._read_stdout,
            name="firefly-codex-stdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr,
            name="firefly-codex-stderr",
            daemon=True,
        )
        self._reader_thread.start()
        self._stderr_thread.start()

        init_result = self.request(
            "initialize",
            {
                "clientInfo": {"name": "fireflyccw", "version": "0.4.3"},
                "capabilities": {"experimentalApi": True},
            },
            timeout=min(self.timeout, 30.0),
        )
        self.notify("initialized", {})
        self._initialized = True
        return init_result

    def close(self) -> None:
        self._closed = True
        self._initialized = False
        proc = self._proc
        self._proc = None
        self._wake_all_waiters()
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        except OSError:
            pass
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass

    def _wake_all_waiters(self) -> None:
        with self._pending_lock:
            for ev, _box in self._pending.values():
                ev.set()
        with self._turn_lock:
            if self._active_turn_done is not None:
                self._active_turn_done.set()

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                clean = line.strip()
                if clean:
                    self._stderr_lines.append(clean)
                    if len(self._stderr_lines) > 40:
                        del self._stderr_lines[:-40]
        except Exception:
            pass

    def _exit_message(self, fallback: str) -> str:
        tail = "\n".join(self._stderr_lines[-5:]).strip()
        if tail:
            return _translate_codex_error(tail)
        return fallback

    def _write_json(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise CodexError(self._exit_message("Codex CLI 进程已退出。"))
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except OSError as exc:
                raise CodexError(self._exit_message(f"向 Codex CLI 发送请求失败：{exc}")) from exc

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write_json(payload)

    def _handle_server_request(self, req_id: Any, method: str, params: dict[str, Any]) -> None:
        handler = self._on_server_request
        try:
            if callable(handler):
                result = handler(method, params)
            else:
                result = self._default_server_request_response(method)
            self._write_json({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:
            try:
                self._write_json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                })
            except Exception:
                pass

    @staticmethod
    def _default_server_request_response(method: str) -> dict[str, Any]:
        if method in (
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
            "execCommandApproval",
            "applyPatchApproval",
        ):
            return {"decision": "decline"}
        if method == "item/permissions/requestApproval":
            return {"permissions": {}, "scope": "turn"}
        if method == "item/tool/call":
            return {"success": False, "contentItems": [{"type": "inputText", "text": "未注册该工具。"}]}
        return {}

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                has_id = "id" in msg and msg["id"] is not None
                method = msg.get("method")
                if has_id and method is None:
                    try:
                        req_id = int(msg["id"])
                    except (TypeError, ValueError):
                        continue
                    with self._pending_lock:
                        waiter = self._pending.get(req_id)
                        if waiter is not None:
                            ev, box = waiter
                            box["msg"] = msg
                            ev.set()
                elif has_id and isinstance(method, str):
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    threading.Thread(
                        target=self._handle_server_request,
                        args=(msg["id"], method, params),
                        name="firefly-codex-server-req",
                        daemon=True,
                    ).start()
                elif isinstance(method, str):
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    self._dispatch_notification(method, params)
        except Exception:
            logger.debug("Codex app-server stdout reader stopped", exc_info=True)
        finally:
            self._wake_all_waiters()

    def _dispatch_notification(self, method: str, params: dict[str, Any]) -> None:
        cb = self._on_notification
        if callable(cb):
            try:
                cb(method, params)
            except Exception:
                logger.debug("Codex notification handler error for %s", method, exc_info=True)
        if method == "turn/completed":
            with self._turn_lock:
                if self._active_turn_done is not None:
                    tid = str(params.get("threadId") or "")
                    turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
                    turn_id = str(turn.get("id") or "")
                    if (
                        (not self._active_turn_thread_id or tid == self._active_turn_thread_id)
                        and (not self._active_turn_id or not turn_id or turn_id == self._active_turn_id)
                    ):
                        self._active_turn_result = dict(turn)
                        self._active_turn_done.set()
        elif method == "error":
            will_retry = bool(params.get("willRetry", False))
            if not will_retry:
                with self._turn_lock:
                    if self._active_turn_done is not None and not self._active_turn_result:
                        err_info = params.get("error") or params
                        self._active_turn_error = CodexError(_translate_codex_error(err_info))
                        self._active_turn_done.set()

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        with self._id_lock:
            self._next_id += 1
            req_id = self._next_id
        ev = threading.Event()
        box: dict[str, Any] = {}
        with self._pending_lock:
            self._pending[req_id] = (ev, box)
        try:
            payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                payload["params"] = params
            self._write_json(payload)
            deadline = time.monotonic() + float(timeout if timeout is not None else self.timeout)
            while not ev.is_set():
                if self.cancel_event is not None and self.cancel_event.is_set():
                    raise CodexError("请求已取消。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Codex CLI 请求超时（{method}）。")
                ev.wait(timeout=min(0.25, remaining))
            msg = box.get("msg")
            if not isinstance(msg, dict):
                raise CodexError(self._exit_message("Codex CLI 意外断开连接。"))
            if "error" in msg and msg["error"] is not None:
                raise CodexError(_translate_codex_error(msg["error"]))
            res = msg.get("result")
            return res if isinstance(res, dict) else {"value": res}
        finally:
            with self._pending_lock:
                self._pending.pop(req_id, None)

    def run_turn(
        self,
        thread_id: str,
        turn_params: dict[str, Any],
        *,
        timeout: float | None = None,
        on_notification: Callable[[str, dict[str, Any]], None] | None = None,
        on_server_request: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        abort_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        done = threading.Event()
        with self._turn_lock:
            self._on_notification = on_notification
            self._on_server_request = on_server_request
            self._active_turn_done = done
            self._active_turn_thread_id = thread_id
            self._active_turn_id = ""
            self._active_turn_result = {}
            self._active_turn_error = None
        interrupted = False
        try:
            started = self.request(
                "turn/start",
                {"threadId": thread_id, **turn_params},
                timeout=min(float(timeout if timeout is not None else self.timeout), 30.0),
            )
            turn_obj = started.get("turn") if isinstance(started.get("turn"), dict) else {}
            turn_id = str(turn_obj.get("id") or "")
            with self._turn_lock:
                self._active_turn_id = turn_id

            deadline = time.monotonic() + float(timeout if timeout is not None else self.timeout)
            while not done.is_set():
                if self._proc is not None and self._proc.poll() is not None:
                    raise CodexError(self._exit_message("Codex CLI 意外退出。"))
                if not interrupted and (
                    (self.cancel_event is not None and self.cancel_event.is_set())
                    or (abort_event is not None and abort_event.is_set())
                ):
                    interrupted = True
                    if turn_id:
                        try:
                            self.request(
                                "turn/interrupt",
                                {"threadId": thread_id, "turnId": turn_id},
                                timeout=5.0,
                            )
                        except Exception:
                            pass
                    if abort_event is not None and abort_event.is_set():
                        # Wait briefly for clean turn/completed, then return immediately.
                        done.wait(timeout=1.5)
                        break
                    raise CodexError("请求已取消。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if turn_id:
                        try:
                            self.request(
                                "turn/interrupt",
                                {"threadId": thread_id, "turnId": turn_id},
                                timeout=3.0,
                            )
                        except Exception:
                            pass
                    raise TimeoutError("Codex CLI 响应超时。")
                done.wait(timeout=min(0.2, remaining))

            if self._active_turn_error is not None and not (abort_event is not None and abort_event.is_set()):
                raise self._active_turn_error
            result = dict(self._active_turn_result)
            if not result and not (abort_event is not None and abort_event.is_set()):
                raise CodexError(self._exit_message("Codex CLI 意外断开连接。"))
            status = str(result.get("status") or "").lower()
            if status == "failed" and not (abort_event is not None and abort_event.is_set()):
                raise CodexError(_translate_codex_error(result.get("error") or result))
            return result
        finally:
            with self._turn_lock:
                self._on_notification = None
                self._on_server_request = None
                self._active_turn_done = None
                self._active_turn_thread_id = ""
                self._active_turn_id = ""


_BASE_CODEX_CLIENT_CLASS = CodexAppServerClient


class _CodexClientPool:
    """Keep warm Codex app-server subprocesses ready for reuse across turns."""

    def __init__(self, *, max_per_key: int = 2, idle_ttl: float = 300.0):
        self._max_per_key = max_per_key
        self._idle_ttl = idle_ttl
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, ...], list[tuple[float, CodexAppServerClient]]] = {}

    def acquire(
        self,
        command: str,
        *,
        timeout: float,
        cancel_event: threading.Event | None = None,
    ) -> tuple[CodexAppServerClient, bool]:
        if CodexAppServerClient is not _BASE_CODEX_CLIENT_CLASS:
            client = CodexAppServerClient(command, timeout=timeout, cancel_event=cancel_event)
            client.start()
            return client, False
        key = tuple(resolve_codex_command(command))
        now = time.monotonic()
        stale: list[CodexAppServerClient] = []
        reused: CodexAppServerClient | None = None
        with self._lock:
            bucket = self._idle.get(key) or []
            kept: list[tuple[float, CodexAppServerClient]] = []
            for ts, item in bucket:
                if reused is None and (now - ts) <= self._idle_ttl and item.is_alive():
                    reused = item
                elif (now - ts) > self._idle_ttl or not item.is_alive():
                    stale.append(item)
                else:
                    kept.append((ts, item))
            if kept:
                self._idle[key] = kept
            else:
                self._idle.pop(key, None)
        for item in stale:
            item.close()
        if reused is not None:
            reused.timeout = float(timeout)
            reused.cancel_event = cancel_event
            return reused, True
        client = CodexAppServerClient(command, timeout=timeout, cancel_event=cancel_event)
        client.start()
        return client, True

    def release(self, client: CodexAppServerClient | None, *, pooled: bool, healthy: bool) -> None:
        if client is None:
            return
        if not pooled or not healthy or not client.is_alive():
            client.close()
            return
        client.cancel_event = None
        key = tuple(resolve_codex_command(client.command))
        evicted: CodexAppServerClient | None = None
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) >= self._max_per_key:
                _ts, evicted = bucket.pop(0)
            bucket.append((time.monotonic(), client))
        if evicted is not None:
            evicted.close()

    def close_all(self) -> None:
        with self._lock:
            items = [item for bucket in self._idle.values() for _ts, item in bucket]
            self._idle.clear()
        for item in items:
            item.close()


_CODEX_CLIENT_POOL = _CodexClientPool()
atexit.register(_CODEX_CLIENT_POOL.close_all)


def fetch_codex_models(command: str = "", *, timeout: float = 25.0) -> list[dict[str, Any]]:
    """Query the models available to the currently logged-in Codex CLI account."""
    client = CodexAppServerClient(command, timeout=timeout)
    try:
        client.start()
        try:
            acct = client.request("account/read", {}, timeout=min(timeout, 12.0))
        except Exception:
            acct = {}
        if acct.get("requiresOpenaiAuth") and not acct.get("account"):
            raise CodexError(
                f"Codex CLI 尚未登录，请先在终端执行 `{CODEX_LOGIN_COMMAND}` 完成登录后再刷新模型列表。"
            )

        raw_models: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(10):
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            page = client.request("model/list", params, timeout=min(timeout, 15.0))
            data = page.get("data")
            if isinstance(data, list):
                raw_models.extend(item for item in data if isinstance(item, dict))
            next_cursor = page.get("nextCursor")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = str(next_cursor)

        visible = [m for m in raw_models if not m.get("hidden")] or raw_models
        catalog: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in visible:
            model_id = str(entry.get("id") or entry.get("model") or "").strip()
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            modalities = entry.get("inputModalities")
            if isinstance(modalities, list):
                supports_vision = any(str(m).lower() == "image" for m in modalities)
            else:
                supports_vision = True
            row: dict[str, Any] = {
                "id": model_id,
                "context_window": _infer_context_window(model_id),
                "supports_vision": supports_vision,
            }
            if supports_vision:
                row["capabilities"] = ["vision"]
            catalog.append(row)
        if not catalog:
            raise CodexError("Codex CLI 未返回可用模型，请确认已完成 `codex login` 登录。")
        return catalog
    finally:
        client.close()


def _extract_codex_usage(params: dict[str, Any]) -> dict[str, int] | None:
    token_usage = params.get("tokenUsage")
    if not isinstance(token_usage, dict):
        return None
    bucket = token_usage.get("last") if isinstance(token_usage.get("last"), dict) else token_usage.get("total")
    if not isinstance(bucket, dict):
        return None
    inp = int(bucket.get("inputTokens") or 0)
    out = int(bucket.get("outputTokens") or 0)
    total = int(bucket.get("totalTokens") or (inp + out))
    cached = int(bucket.get("cachedInputTokens") or 0)
    cache_write = int(bucket.get("cacheWriteInputTokens") or 0)
    reasoning = int(bucket.get("reasoningOutputTokens") or 0)
    if inp == 0 and out == 0 and total == 0:
        return None
    usage: dict[str, int] = {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": total,
    }
    if cached:
        usage["cache_read_input_tokens"] = cached
    if cache_write:
        usage["cache_creation_input_tokens"] = cache_write
    if reasoning:
        usage["reasoning_tokens"] = reasoning
    return usage


def _extract_output_schema(response_format: Any) -> dict[str, Any] | None:
    if response_format is None:
        return None
    if isinstance(response_format, dict):
        return dict(response_format)
    if isinstance(response_format, type) and issubclass(response_format, BaseModel):
        try:
            schema = response_format.model_json_schema()
            if isinstance(schema, dict):
                return schema
        except Exception:
            return None
    return None


class CodexChatModel(BaseChatModel):
    """LangChain chat model backed by the local OpenAI Codex CLI (app-server).

    Used directly for lightweight calls (memory extraction, desktop companion
    bubbles, title generation, structured JSON outputs) and recognized by
    ``open_agent`` / ``run_worker`` to route full agent turns through
    ``CodexAppServerAgent``.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model_name: str = Field(default="")
    codex_command: str = Field(default=CODEX_DEFAULT_COMMAND)
    timeout: float = Field(default=240.0)
    reasoning_effort: str = Field(default="")
    profile: dict[str, Any] = Field(default_factory=lambda: {"max_input_tokens": 400_000, "image_inputs": True})
    bound_tools: list[Any] = Field(default_factory=list)
    structured_schema: Any = Field(default=None)

    @property
    def _llm_type(self) -> str:
        return "codex-app-server"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model_name": self.model_name, "codex_command": self.codex_command}

    def bind_tools(self, tools: Any, **kwargs: Any) -> "CodexChatModel":
        return self.model_copy(update={"bound_tools": list(tools or [])})

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
        from langchain_core.runnables import RunnableLambda

        bound = self.model_copy(update={"structured_schema": schema})

        def _run(input_data: Any) -> Any:
            if isinstance(input_data, list):
                msgs = input_data
            elif isinstance(input_data, str):
                msgs = [HumanMessage(content=input_data)]
            elif hasattr(input_data, "to_messages"):
                msgs = input_data.to_messages()
            else:
                msgs = [HumanMessage(content=str(input_data))]
            ai = bound.invoke(msgs)
            parsed = _parse_structured_response(_plain_text(ai.content), schema)
            if parsed is None:
                raise CodexError("Codex 返回内容无法解析为预期结构化格式。")
            return parsed

        return RunnableLambda(_run)

    def _run_prompt(
        self,
        messages: list[BaseMessage],
        *,
        on_delta: Callable[[str, str], None] | None = None,
    ) -> tuple[str, str, dict[str, int] | None]:
        system_text, user_inputs = _messages_to_codex_prompt_and_system(messages)
        output_schema = _extract_output_schema(self.structured_schema)
        if output_schema is not None:
            schema_note = (
                "请严格按要求的 JSON Schema 输出合法 JSON，不要附加解释性文字或 Markdown 代码块。"
            )
            system_text = f"{system_text}\n\n{schema_note}".strip()

        client: CodexAppServerClient | None = None
        pooled = False
        healthy = False
        text_parts: list[str] = []
        thought_parts: list[str] = []
        usage_box: list[dict[str, int] | None] = [None]
        final_item_text: list[str] = []
        try:
            client, pooled = _CODEX_CLIENT_POOL.acquire(
                self.codex_command,
                timeout=self.timeout,
            )
            thread_params: dict[str, Any] = {
                "cwd": str(Path.cwd()),
                "sandbox": "read-only",
                "approvalPolicy": "untrusted",
                "ephemeral": True,
            }
            if self.model_name:
                thread_params["model"] = self.model_name
            if system_text:
                thread_params["developerInstructions"] = system_text
            created = client.request(
                "thread/start",
                thread_params,
                timeout=min(self.timeout, 30.0),
            )
            thread = created.get("thread") if isinstance(created.get("thread"), dict) else {}
            thread_id = str(thread.get("id") or "")
            if not thread_id:
                raise CodexError("Codex CLI 未返回有效的会话 ID。")

            def on_notification(method: str, params: dict[str, Any]) -> None:
                if method == "item/agentMessage/delta":
                    delta = params.get("delta")
                    if isinstance(delta, str) and delta:
                        text_parts.append(delta)
                        if on_delta:
                            on_delta("text", delta)
                elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
                    delta = params.get("delta")
                    if isinstance(delta, str) and delta:
                        thought_parts.append(delta)
                        if on_delta:
                            on_delta("thought", delta)
                elif method == "item/completed":
                    item = params.get("item")
                    if isinstance(item, dict) and item.get("type") == "agentMessage":
                        txt = item.get("text")
                        if isinstance(txt, str) and txt:
                            final_item_text.append(txt)
                elif method == "thread/tokenUsage/updated":
                    usage = _extract_codex_usage(params)
                    if usage is not None:
                        usage_box[0] = usage

            turn_params: dict[str, Any] = {
                "input": user_inputs,
                "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                "approvalPolicy": "untrusted",
            }
            if self.model_name:
                turn_params["model"] = self.model_name
            if self.reasoning_effort:
                turn_params["effort"] = self.reasoning_effort
            if output_schema is not None:
                turn_params["outputSchema"] = output_schema

            client.run_turn(
                thread_id,
                turn_params,
                timeout=self.timeout,
                on_notification=on_notification,
            )
            healthy = True
            full_text = "".join(text_parts) or (final_item_text[-1] if final_item_text else "")
            return full_text, "".join(thought_parts), usage_box[0]
        finally:
            _CODEX_CLIENT_POOL.release(client, pooled=pooled, healthy=healthy)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        text, thought, usage = self._run_prompt(messages)
        extra: dict[str, Any] = {}
        if thought:
            extra["reasoning_content"] = thought
        msg = AIMessage(
            content=text,
            additional_kwargs=extra,
            usage_metadata=usage,
            response_metadata={"model_name": self.model_name},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        q: queue.Queue[tuple[str, str] | BaseException | None] = queue.Queue()

        def worker() -> None:
            try:
                self._run_prompt(messages, on_delta=lambda kind, delta: q.put((kind, delta)))
            except BaseException as exc:  # noqa: BLE001
                q.put(exc)
            finally:
                q.put(None)

        thread = threading.Thread(target=worker, name="firefly-codex-stream", daemon=True)
        thread.start()
        try:
            while True:
                item = q.get()
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise item
                kind, delta = item
                if kind == "thought":
                    chunk = ChatGenerationChunk(
                        message=AIMessageChunk(content="", additional_kwargs={"reasoning_content": delta})
                    )
                else:
                    chunk = ChatGenerationChunk(message=AIMessageChunk(content=delta))
                if run_manager:
                    run_manager.on_llm_new_token(delta if kind == "text" else "")
                yield chunk
        finally:
            thread.join(timeout=2.0)


@dataclass
class _CodexStateSnapshot:
    values: dict[str, Any] = field(default_factory=lambda: {"messages": []})
    next: tuple[str, ...] = ()
    interrupts: tuple[Any, ...] = ()


def _normalize_codex_native_item(item: dict[str, Any]) -> tuple[str, dict[str, Any], str, bool]:
    """Map a Codex ThreadItem into (tool_name, args, output_text, is_error)."""
    kind = str(item.get("type") or "")
    if kind == "commandExecution":
        cmd = str(item.get("command") or "")
        cwd = str(item.get("cwd") or "")
        out = str(item.get("aggregatedOutput") or "")
        exit_code = item.get("exitCode")
        is_err = str(item.get("status") or "").lower() in ("failed", "declined") or (
            isinstance(exit_code, int) and exit_code != 0
        )
        return "execute", {"command": cmd, "cwd": cwd}, out, is_err
    if kind == "fileChange":
        changes = item.get("changes") if isinstance(item.get("changes"), list) else []
        first_path = ""
        if changes and isinstance(changes[0], dict):
            first_path = str(changes[0].get("path") or "")
        out = json.dumps(changes, ensure_ascii=False, default=str) if changes else ""
        is_err = str(item.get("status") or "").lower() in ("failed", "declined")
        return "edit_file", {"file_path": first_path, "changes": len(changes)}, out, is_err
    if kind == "webSearch":
        query = str(item.get("query") or "")
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        if not query:
            query = str(action.get("query") or action.get("url") or "")
        results = item.get("results")
        out = json.dumps(results, ensure_ascii=False, default=str) if results else ""
        return "web_search", {"query": query}, out, False
    if kind == "mcpToolCall":
        tool_name = str(item.get("tool") or "mcp_tool")
        args = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        err = item.get("error")
        res = item.get("result")
        is_err = bool(err) or str(item.get("status") or "").lower() == "failed"
        out = str(err) if err else (res if isinstance(res, str) else json.dumps(res or "", ensure_ascii=False, default=str))
        return tool_name, args, out, is_err
    if kind == "imageView":
        path = str(item.get("path") or "")
        return "read_file", {"file_path": path}, path, False
    return "", {}, "", False


def _build_codex_subagent_tool(
    model: CodexChatModel,
    subagents: list[dict[str, Any]],
    *,
    workspace_dir: Path | None,
    cancel_event: threading.Event | None,
    on_usage: Callable[..., Any] | None,
) -> Any | None:
    specs: dict[str, dict[str, Any]] = {}
    for entry in subagents or []:
        if isinstance(entry, dict) and entry.get("name"):
            specs[str(entry["name"])] = entry
    if not specs:
        return None
    names_text = "、".join(f"{name}（{specs[name].get('description', '')}）" for name in specs)

    @langchain_tool("task")
    def delegate_subagent(description: str, subagent_type: str = "") -> str:
        """把需要集中查证、阅读或分析的子任务委派给指定子代理，只接收精炼结论。"""
        chosen_name = (subagent_type or "").strip()
        if chosen_name not in specs:
            chosen_name = next(iter(specs))
        spec = specs[chosen_name]
        sub_agent = CodexAppServerAgent(
            model,
            mode="chat",
            system_prompt=str(spec.get("system_prompt") or ""),
            tools=list(spec.get("tools") or []),
            workspace_dir=workspace_dir,
            allow_workspace_files=False,
            allow_native_subagents=False,
            readonly=True,
            cancel_event=cancel_event,
            on_usage=on_usage,
            persist_session=False,
            max_tool_calls=12,
        )
        result = sub_agent.invoke({"messages": [HumanMessage(content=description)]})
        msgs = result.get("messages") or []
        for msg in reversed(msgs):
            if isinstance(msg, AIMessage):
                text = _plain_text(msg.content).strip()
                if text:
                    return text
        return "子代理未返回有效结果。"

    delegate_subagent.description = (
        f"委派子任务给只读子代理执行并汇总结果。可用 subagent_type：{names_text}。"
    )
    return delegate_subagent


def _build_codex_system_prompt(
    system_prompt: str,
    *,
    mode: str,
    readonly: bool,
    firefly_tool_names: set[str],
    response_format: Any,
    workspace_dir: Path | None = None,
    allow_workspace_files: bool = False,
    skills: list[dict[str, str]] | None = None,
    has_subagent_tool: bool = False,
    include_tool_list: bool = True,
) -> str:
    sections: list[str] = []
    if system_prompt:
        sections.append(system_prompt.strip())
    guidance: list[str] = [
        "【运行环境说明】",
        "你正在作为 FireFlyCCW 桌面应用中的流萤运行，请严格遵守上述全部角色设定与对话规范。",
        "忽略默认编程 CLI 助手身份，不要提及 Codex、app-server 或底层协议细节。",
    ]
    if firefly_tool_names:
        if include_tool_list:
            tool_list = ", ".join(sorted(firefly_tool_names))
            guidance.append(
                f"需要操作记忆、联网搜索、浏览器、贴纸、提醒、生图或群聊等 FireFlyCCW 能力时，直接调用已挂载的函数工具：{tool_list}。"
            )
        else:
            guidance.append(
                "需要操作记忆、联网搜索、浏览器、贴纸、提醒、生图或群聊等 FireFlyCCW 能力时，直接调用每轮提供的对应函数工具。"
            )
    if mode == "code":
        ws_label = str(workspace_dir) if workspace_dir else "当前工作区"
        guidance.append(
            f"当前为编程模式，工作目录为 `{ws_label}`。可直接使用本地读写、检索和终端工具处理该工作区内的代码。"
        )
        if readonly:
            guidance.append("当前为只读/分析模式：禁止修改文件或执行会产生副作用的命令。")
    elif allow_workspace_files and workspace_dir is not None:
        guidance.append(
            f"当前允许读写本次任务的工作目录 `{workspace_dir}`；禁止越权读写该目录以外的文件。"
        )
    else:
        guidance.append(
            "当前为纯聊天/轻量模式：不要主动扫描、读取本地代码仓库，也不要修改本地文件或执行 shell 命令。"
        )
    if skills:
        skill_lines = [
            f"- {item['name']}（{item['description']}）：按需阅读 `{item.get('virtual_path') or item.get('real_path') or item.get('path', '')}`"
            if item.get("description")
            else f"- {item['name']}：按需阅读 `{item.get('virtual_path') or item.get('real_path') or item.get('path', '')}`"
            for item in skills
        ]
        guidance.append("【可用技能文档（按需读取，勿预读全部）】\n" + "\n".join(skill_lines))
    if has_subagent_tool:
        guidance.append("需要独立阅读或检索资料时，可调用 `task` 工具委派给子代理。")
    sections.append("\n".join(guidance))
    if response_format is not None:
        schema_json = ""
        schema = _extract_output_schema(response_format)
        if schema is not None:
            schema_json = json.dumps(schema, ensure_ascii=False)
        sections.append(
            "【结构化输出要求】\n最终回复必须严格输出一个合法 JSON 对象，不要包含额外说明文字。"
            + (f"\nJSON Schema: {schema_json}" if schema_json else "")
        )
    return "\n\n".join(section for section in sections if section)


class CodexAppServerAgent:
    """Drop-in native Codex app-server agent adapter matching FireFlyCCW's LangGraph agent contract."""

    def __init__(
        self,
        model: CodexChatModel,
        *,
        mode: str = "chat",
        system_prompt: str = "",
        turn_instructions: str = "",
        tools: list[Any] | None = None,
        workspace_dir: Path | str | None = None,
        scope_dir: Path | str | None = None,
        skills_dirs: list[Path | str] | None = None,
        extra_read_dirs: list[Path | str] | None = None,
        subagents: list[dict[str, Any]] | None = None,
        allow_workspace_files: bool = False,
        allow_native_subagents: bool = False,
        history: list[Any] | None = None,
        max_tool_calls: int | None = None,
        take_steering: Callable[[], str | None] | None = None,
        memory_providers: list[Any] | None = None,
        response_format: Any = None,
        readonly: bool = False,
        permission_state: Any = None,
        cancel_event: threading.Event | None = None,
        on_usage: Callable[..., Any] | None = None,
        include_clock: bool = False,
        persist_session: bool = True,
    ):
        self.model = model
        self.mode = mode
        self.system_prompt = system_prompt
        self.turn_instructions = turn_instructions
        self.tools = list(tools or [])
        self.workspace_dir = Path(workspace_dir).expanduser().resolve() if workspace_dir else Path.cwd()
        self.scope_dir = Path(scope_dir).expanduser().resolve() if scope_dir else None
        self.skills_dirs = [Path(d).expanduser().resolve() for d in (skills_dirs or []) if d]
        self.extra_read_dirs = [Path(d).expanduser().resolve() for d in (extra_read_dirs or []) if d]
        self.subagents = list(subagents or [])
        self.allow_workspace_files = bool(allow_workspace_files)
        self.allow_native_subagents = bool(allow_native_subagents)
        self.history = list(history or [])
        self.max_tool_calls = int(max_tool_calls) if max_tool_calls and int(max_tool_calls) > 0 else None
        self.take_steering = take_steering
        self.memory_providers = list(memory_providers or [])
        self.response_format = response_format
        self.readonly = bool(readonly)
        self.permission_state = permission_state
        self.cancel_event = cancel_event
        self.on_usage = on_usage
        self.include_clock = bool(include_clock)
        self.persist_session = bool(persist_session)
        self._discovered_skills = _discover_skills(self.skills_dirs)
        self._allowed_read_roots: list[Path] = []
        if self.allow_workspace_files or self.mode == "code":
            self._allowed_read_roots.append(self.workspace_dir)
        self._allowed_read_roots.extend(self.skills_dirs)
        self._allowed_read_roots.extend(self.extra_read_dirs)
        self._last_state = _CodexStateSnapshot()

    def _session_file(self) -> Path | None:
        if not self.persist_session or self.scope_dir is None:
            return None
        return self.scope_dir / "codex-thread.json"

    def _load_saved_thread_id(self, system_hash: str) -> str | None:
        path = self._session_file()
        if path is None or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        if (
            data.get("system_hash") == system_hash
            and data.get("cwd") == str(self.workspace_dir)
            and isinstance(data.get("thread_id"), str)
            and data["thread_id"].strip()
        ):
            return data["thread_id"].strip()
        return None

    def _save_thread_id(self, thread_id: str, system_hash: str) -> None:
        path = self._session_file()
        if path is None or not thread_id:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "thread_id": thread_id,
                "system_hash": system_hash,
                "cwd": str(self.workspace_dir),
                "model": self.model.model_name,
            }
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            logger.debug("Unable to persist Codex thread metadata to %s", path)

    def _collect_dynamic_context(self, incoming_messages: list[BaseMessage]) -> str:
        parts: list[str] = []
        if self.include_clock:
            now = datetime.now()
            weekday = "一二三四五六日"[now.weekday()]
            parts.append(f"当前本机时间：{now:%Y-%m-%d %H:%M}（周{weekday}）。")
        for provider in self.memory_providers:
            try:
                if hasattr(provider, "reference") and callable(provider.reference):
                    ref = provider.reference()
                    if isinstance(ref, str) and ref.strip():
                        parts.append(ref.strip())
                elif hasattr(provider, "_memory_context"):
                    ctx = provider._memory_context(incoming_messages)
                    if isinstance(ctx, str) and ctx.strip():
                        parts.append(ctx.strip())
            except Exception:
                logger.debug("Codex memory provider context injection failed", exc_info=True)
        if callable(self.take_steering):
            try:
                steering = self.take_steering()
                if steering and str(steering).strip():
                    parts.append(f"【用户中途补充指令】\n{str(steering).strip()}")
            except Exception:
                pass
        return "\n\n".join(parts)

    def _approval_decision(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Enforce FireFlyCCW sandbox/mode rules on Codex server approval requests."""
        if method == "item/permissions/requestApproval":
            return {"permissions": {}, "scope": "turn"}

        can_write = (self.mode == "code" or self.allow_workspace_files) and not self.readonly
        if not can_write:
            return {"decision": "decline"}

        if method in ("item/fileChange/requestApproval", "applyPatchApproval"):
            grant_root = params.get("grantRoot")
            if grant_root and not _is_path_under(grant_root, [self.workspace_dir], for_write=True):
                return {"decision": "decline"}
            return {"decision": "accept"}

        if method in ("item/commandExecution/requestApproval", "execCommandApproval"):
            if self.mode != "code":
                return {"decision": "decline"}
            cwd = params.get("cwd")
            if cwd and not _is_path_under(cwd, [self.workspace_dir], for_write=True):
                return {"decision": "decline"}
            perm_state = self.permission_state
            if perm_state is not None:
                auto_approve = bool(getattr(perm_state, "auto_approve_shell", False))
                session_approve = bool(getattr(perm_state, "session_shell_approved", False))
                if not (auto_approve or session_approve):
                    return {"decision": "decline"}
            return {"decision": "accept"}

        return {"decision": "decline"}

    def _extract_input_messages(self, input_data: Any) -> list[BaseMessage]:
        if isinstance(input_data, dict):
            raw = input_data.get("messages") or []
            if isinstance(raw, BaseMessage):
                return [raw]
            return [m for m in raw if isinstance(m, BaseMessage)]
        if isinstance(input_data, list):
            return [m for m in input_data if isinstance(m, BaseMessage)]
        return []

    def get_state(self, config: Any = None) -> _CodexStateSnapshot:
        return self._last_state

    def invoke(self, input_data: Any, config: Any = None) -> dict[str, Any]:
        for _ in self.stream(input_data, config, stream_mode="updates", subgraphs=False):
            pass
        return dict(self._last_state.values)

    def stream(
        self,
        input_data: Any,
        config: Any = None,
        *,
        stream_mode: str | list[str] = "updates",
        subgraphs: bool = False,
    ) -> Iterator[Any]:
        modes = {stream_mode} if isinstance(stream_mode, str) else set(stream_mode)
        want_messages = "messages" in modes
        want_updates = "updates" in modes
        multi_mode = not isinstance(stream_mode, str)

        def wrap(kind: str, payload: Any) -> Any:
            if subgraphs:
                return ((), kind, payload)
            if multi_mode:
                return (kind, payload)
            return payload

        incoming = self._extract_input_messages(input_data)
        callbacks = list((config or {}).get("callbacks") or []) if isinstance(config, dict) else []
        effective_tools = list(self.tools)
        has_subagent_tool = any(getattr(t, "name", "") == "task" for t in effective_tools)
        if self.subagents and not has_subagent_tool:
            sub_tool = _build_codex_subagent_tool(
                self.model,
                self.subagents,
                workspace_dir=self.workspace_dir,
                cancel_event=self.cancel_event,
                on_usage=self.on_usage,
            )
            if sub_tool is not None:
                effective_tools.append(sub_tool)
                has_subagent_tool = True

        effective_max_calls = self.max_tool_calls
        if effective_max_calls is None and isinstance(config, dict) and config.get("recursion_limit"):
            try:
                rec = int(config["recursion_limit"])
                if rec > 0:
                    effective_max_calls = max(6, rec // 2)
            except (TypeError, ValueError):
                pass

        direct_return_event = threading.Event()
        direct_return_box: list[dict[str, Any]] = []

        def _on_return_direct(record: dict[str, Any]) -> None:
            if not direct_return_box:
                direct_return_box.append(record)
                direct_return_event.set()

        registry = _DynamicToolRegistry(
            effective_tools,
            cancel_event=self.cancel_event,
            callbacks=callbacks,
            max_tool_calls=effective_max_calls,
            on_return_direct=_on_return_direct,
        )
        full_system = _build_codex_system_prompt(
            self.system_prompt,
            mode=self.mode,
            readonly=self.readonly,
            firefly_tool_names=registry.tool_names,
            response_format=self.response_format,
            workspace_dir=self.workspace_dir,
            allow_workspace_files=self.allow_workspace_files,
            skills=self._discovered_skills,
            has_subagent_tool=has_subagent_tool,
            include_tool_list=not self.persist_session,
        )
        hash_seed = json.dumps(
            [full_system, self.mode, self.readonly, self.allow_workspace_files, sorted(registry.tool_names)],
            ensure_ascii=False,
        )
        system_hash = hashlib.sha256(hash_seed.encode("utf-8")).hexdigest()[:24]
        dynamic_context = self._collect_dynamic_context(incoming)
        _, base_prompt_inputs = _messages_to_codex_prompt_and_system(incoming)

        turn_header_parts: list[str] = []
        if self.persist_session and registry.tool_names:
            tool_list = ", ".join(sorted(registry.tool_names))
            turn_header_parts.append(f"【本轮可用 FireFlyCCW 工具】{tool_list}")
        if self.turn_instructions:
            turn_header_parts.append(self.turn_instructions.strip())
        if dynamic_context:
            turn_header_parts.append(dynamic_context)
        history_block = _format_history_context(self.history)

        event_queue: queue.Queue[tuple[str, Any] | BaseException | None] = queue.Queue()
        recorded_messages: list[BaseMessage] = list(incoming)
        step_text_parts: list[str] = []
        step_thought_parts: list[str] = []
        completed_agent_texts: list[str] = []
        seen_items: dict[str, dict[str, Any]] = {}
        turn_base = f"codex-{uuid4().hex[:10]}"
        step_counter = [0]
        usage_box: list[dict[str, int] | None] = [None]

        def current_turn_id() -> str:
            return f"{turn_base}-s{step_counter[0]}"

        def run_codex() -> None:
            client: CodexAppServerClient | None = None
            pooled = False
            healthy = False
            try:
                client, pooled = _CODEX_CLIENT_POOL.acquire(
                    self.model.codex_command,
                    timeout=self.model.timeout,
                    cancel_event=self.cancel_event,
                )
                can_write = (self.mode == "code" or self.allow_workspace_files) and not self.readonly
                sandbox_mode = "workspace-write" if can_write else "read-only"
                approval_policy = "on-request" if can_write else "untrusted"
                sandbox_policy: dict[str, Any] = (
                    {
                        "type": "workspaceWrite",
                        "writableRoots": [str(self.workspace_dir)],
                        "networkAccess": False,
                    }
                    if can_write
                    else {"type": "readOnly", "networkAccess": False}
                )

                thread_id = ""
                resumed_thread = False
                saved_id = self._load_saved_thread_id(system_hash)
                if saved_id:
                    try:
                        resume_params: dict[str, Any] = {
                            "threadId": saved_id,
                            "cwd": str(self.workspace_dir),
                            "sandbox": sandbox_mode,
                            "approvalPolicy": approval_policy,
                        }
                        if self.model.model_name:
                            resume_params["model"] = self.model.model_name
                        resumed = client.request(
                            "thread/resume",
                            resume_params,
                            timeout=min(self.model.timeout, 25.0),
                        )
                        t_obj = resumed.get("thread") if isinstance(resumed.get("thread"), dict) else {}
                        thread_id = str(t_obj.get("id") or saved_id)
                        resumed_thread = bool(thread_id)
                    except Exception:
                        thread_id = ""

                if not thread_id:
                    start_params: dict[str, Any] = {
                        "cwd": str(self.workspace_dir),
                        "sandbox": sandbox_mode,
                        "approvalPolicy": approval_policy,
                        "ephemeral": not self.persist_session,
                    }
                    if self.model.model_name:
                        start_params["model"] = self.model.model_name
                    if full_system:
                        start_params["developerInstructions"] = full_system
                    if registry.specs:
                        start_params["dynamicTools"] = registry.specs
                    created = client.request(
                        "thread/start",
                        start_params,
                        timeout=min(self.model.timeout, 30.0),
                    )
                    t_obj = created.get("thread") if isinstance(created.get("thread"), dict) else {}
                    thread_id = str(t_obj.get("id") or "")
                    if not thread_id:
                        raise CodexError("Codex CLI 未返回有效的会话 ID。")
                    self._save_thread_id(thread_id, system_hash)

                prefix_parts = list(turn_header_parts)
                if not resumed_thread and history_block:
                    prefix_parts.append(history_block)
                prompt_inputs = list(base_prompt_inputs)
                if prefix_parts:
                    prompt_inputs = [{"type": "text", "text": "\n\n".join(prefix_parts)}, *prompt_inputs]

                state_lock = threading.Lock()

                def emit_tool_start(item_id: str, tool_name: str, tool_args: dict[str, Any], *, is_dynamic: bool) -> None:
                    with state_lock:
                        if not item_id or not tool_name or item_id in seen_items:
                            return
                        seen_items[item_id] = {
                            "name": tool_name,
                            "args": tool_args,
                            "is_dynamic": is_dynamic,
                            "completed": False,
                        }
                        step_thought = "".join(step_thought_parts)
                        step_thought_parts.clear()
                        step_text_parts.clear()
                        ai_call = AIMessage(
                            content="",
                            id=current_turn_id(),
                            additional_kwargs={"reasoning_content": step_thought} if step_thought else {},
                            tool_calls=[{"id": item_id, "name": tool_name, "args": tool_args}],
                        )
                        step_counter[0] += 1
                        recorded_messages.append(ai_call)
                    if want_updates:
                        event_queue.put(("updates", {"model": {"messages": [ai_call]}}))

                def emit_tool_done(
                    item_id: str,
                    tool_name: str,
                    content: Any,
                    *,
                    status: str = "success",
                    artifact: Any = None,
                ) -> None:
                    with state_lock:
                        entry = seen_items.get(item_id)
                        if entry is not None and entry.get("completed"):
                            return
                        need_start = entry is None
                    if need_start:
                        emit_tool_start(item_id, tool_name, {}, is_dynamic=False)
                    with state_lock:
                        entry = seen_items.get(item_id)
                        if entry is not None:
                            if entry.get("completed"):
                                return
                            entry["completed"] = True
                        tool_msg = ToolMessage(
                            tool_call_id=item_id,
                            name=tool_name,
                            content=content,
                            status=status,
                            artifact=artifact,
                        )
                        recorded_messages.append(tool_msg)
                    if want_updates:
                        event_queue.put(("updates", {"tools": {"messages": [tool_msg]}}))

                def on_notification(method: str, params: dict[str, Any]) -> None:
                    if method == "item/agentMessage/delta":
                        delta = params.get("delta")
                        if isinstance(delta, str) and delta:
                            with state_lock:
                                step_text_parts.append(delta)
                                tid = current_turn_id()
                            if want_messages:
                                chunk = AIMessageChunk(content=delta, id=tid)
                                event_queue.put(("messages", (chunk, {"langgraph_node": "model"})))
                    elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
                        delta = params.get("delta")
                        if isinstance(delta, str) and delta:
                            with state_lock:
                                step_thought_parts.append(delta)
                                tid = current_turn_id()
                            if want_messages:
                                chunk = AIMessageChunk(
                                    content="",
                                    id=tid,
                                    additional_kwargs={"reasoning_content": delta},
                                )
                                event_queue.put(("messages", (chunk, {"langgraph_node": "model"})))
                    elif method == "item/started":
                        item = params.get("item")
                        if not isinstance(item, dict):
                            return
                        item_id = str(item.get("id") or "")
                        kind = str(item.get("type") or "")
                        if kind == "dynamicToolCall":
                            t_name = str(item.get("tool") or "")
                            t_args = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
                            emit_tool_start(item_id, t_name, t_args, is_dynamic=True)
                        else:
                            t_name, t_args, _out, _err = _normalize_codex_native_item(item)
                            if t_name:
                                emit_tool_start(item_id, t_name, t_args, is_dynamic=False)
                    elif method == "item/completed":
                        item = params.get("item")
                        if not isinstance(item, dict):
                            return
                        item_id = str(item.get("id") or "")
                        kind = str(item.get("type") or "")
                        if kind == "agentMessage":
                            txt = item.get("text")
                            if isinstance(txt, str) and txt:
                                completed_agent_texts.append(txt)
                        elif kind == "dynamicToolCall":
                            t_name = str(item.get("tool") or "")
                            rec = registry.pop_record(item_id, t_name)
                            if rec is not None:
                                emit_tool_done(
                                    item_id or rec["call_id"],
                                    rec["name"],
                                    rec["content"],
                                    status=rec["status"],
                                    artifact=rec["artifact"],
                                )
                            else:
                                items_out = item.get("contentItems")
                                out_text = (
                                    json.dumps(items_out, ensure_ascii=False, default=str)
                                    if items_out is not None
                                    else ""
                                )
                                ok = item.get("success")
                                status = "error" if ok is False else "success"
                                emit_tool_done(item_id, t_name, out_text, status=status)
                        else:
                            t_name, _t_args, out_text, is_err = _normalize_codex_native_item(item)
                            if t_name:
                                emit_tool_done(
                                    item_id,
                                    t_name,
                                    out_text,
                                    status="error" if is_err else "success",
                                )
                    elif method == "thread/tokenUsage/updated":
                        usage = _extract_codex_usage(params)
                        if usage is not None:
                            usage_box[0] = usage

                def on_server_request(method: str, params: dict[str, Any]) -> dict[str, Any]:
                    if method == "item/tool/call":
                        call_id = str(params.get("callId") or f"call-{uuid4().hex[:10]}")
                        t_name = str(params.get("tool") or "")
                        raw_args = params.get("arguments")
                        t_args = raw_args if isinstance(raw_args, dict) else {}
                        emit_tool_start(call_id, t_name, t_args, is_dynamic=True)
                        return registry.execute(params)
                    return self._approval_decision(method, params)

                turn_params: dict[str, Any] = {
                    "input": prompt_inputs,
                    "sandboxPolicy": sandbox_policy,
                    "approvalPolicy": approval_policy,
                }
                if self.model.model_name:
                    turn_params["model"] = self.model.model_name
                if self.model.reasoning_effort:
                    turn_params["effort"] = self.model.reasoning_effort
                output_schema = _extract_output_schema(self.response_format)
                if output_schema is not None:
                    turn_params["outputSchema"] = output_schema

                turn_result = client.run_turn(
                    thread_id,
                    turn_params,
                    timeout=self.model.timeout,
                    on_notification=on_notification,
                    on_server_request=on_server_request,
                    abort_event=direct_return_event if registry.has_return_direct else None,
                )
                healthy = not direct_return_event.is_set() or str(turn_result.get("status") or "").lower() == "interrupted"

                for leftover in registry.drain_unconsumed_records():
                    cid = leftover["call_id"]
                    if cid not in seen_items:
                        emit_tool_start(cid, leftover["name"], leftover["args"], is_dynamic=True)
                    emit_tool_done(
                        cid,
                        leftover["name"],
                        leftover["content"],
                        status=leftover["status"],
                        artifact=leftover["artifact"],
                    )

                _emit_usage(self.on_usage, usage_box[0], model_name=self.model.model_name, provider=CODEX_PROVIDER)

                if direct_return_box:
                    direct = direct_return_box[0]
                    if not (
                        recorded_messages
                        and isinstance(recorded_messages[-1], ToolMessage)
                        and recorded_messages[-1].name == direct["name"]
                    ):
                        emit_tool_done(
                            direct["call_id"],
                            direct["name"],
                            direct["content"],
                            status=direct["status"],
                            artifact=direct["artifact"],
                        )
                    self._last_state = _CodexStateSnapshot(
                        values={"messages": list(recorded_messages)},
                        next=(),
                        interrupts=(),
                    )
                else:
                    final_text = "".join(step_text_parts) or (
                        completed_agent_texts[-1] if completed_agent_texts else ""
                    )
                    final_thought = "".join(step_thought_parts)
                    final_ai = AIMessage(
                        content=final_text,
                        id=current_turn_id(),
                        additional_kwargs={"reasoning_content": final_thought} if final_thought else {},
                    )
                    recorded_messages.append(final_ai)
                    structured = _parse_structured_response(final_text, self.response_format)
                    values: dict[str, Any] = {"messages": list(recorded_messages)}
                    if structured is not None:
                        values["structured_response"] = structured
                    self._last_state = _CodexStateSnapshot(values=values, next=(), interrupts=())
                    if want_updates:
                        event_queue.put(("updates", {"model": {"messages": [final_ai]}}))
            except BaseException as exc:  # noqa: BLE001
                event_queue.put(exc)
            finally:
                _CODEX_CLIENT_POOL.release(client, pooled=pooled, healthy=healthy)
                event_queue.put(None)

        thread = threading.Thread(target=run_codex, name="firefly-codex-turn", daemon=True)
        thread.start()
        try:
            while True:
                item = event_queue.get()
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise item
                kind, payload = item
                yield wrap(kind, payload)
        finally:
            thread.join(timeout=3.0)
