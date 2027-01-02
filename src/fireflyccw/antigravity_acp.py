"""Native Google Antigravity CLI (ACP) bridge and in-process MCP tool server.

Reuses the user's local ``agy login`` credentials directly through the official
``agy acp`` JSON-RPC stdio server—no reverse proxy or API key required.
"""

from __future__ import annotations

import atexit
import base64
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import http.server
import json
import logging
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import socketserver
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

logger = logging.getLogger(__name__)

ANTIGRAVITY_PROVIDER = "antigravity"
ANTIGRAVITY_DEFAULT_COMMAND = "agy"
ANTIGRAVITY_LOCAL_KEY_MARKER = "local-agy-login"
ANTIGRAVITY_IMAGE_MODEL_ID = "nano-banana-2"
ANTIGRAVITY_DOWNLOAD_URL = "https://antigravity.google/download"
ANTIGRAVITY_INSTALL_COMMAND_WIN = "irm https://antigravity.google/cli/install.ps1 | iex"
ANTIGRAVITY_INSTALL_COMMAND_POSIX = "curl -fsSL https://antigravity.google/cli/install.sh | bash"
ANTIGRAVITY_LOGIN_COMMAND = "agy login"
_MCP_SERVER_NAME = "firefly"
_DATA_URI_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.IGNORECASE | re.DOTALL)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_IMAGE_PATH_RE = re.compile(
    r"(?:file:///|[A-Za-z]:[\\/]|/)[^\s\"'`<>()\[\]]+\.(?:png|jpe?g|webp)",
    re.IGNORECASE,
)


class AntigravityError(RuntimeError):
    """User-facing error raised by the local Antigravity CLI (ACP) bridge."""


def _creation_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def antigravity_install_command() -> str:
    return ANTIGRAVITY_INSTALL_COMMAND_WIN if os.name == "nt" else ANTIGRAVITY_INSTALL_COMMAND_POSIX


def resolve_agy_command(configured: str = "") -> list[str]:
    """Locate the local ``agy`` executable without invoking a shell."""
    raw = str(configured or "").strip()
    if raw and raw.lower() != ANTIGRAVITY_DEFAULT_COMMAND:
        if any(ch in raw for ch in ("\n", "\r", "\0")):
            raise AntigravityError("Antigravity CLI 路径包含无效字符。")
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return [str(candidate)]
        found = shutil.which(raw)
        if found:
            return [found]
        raise AntigravityError(
            f"找不到指定的 Antigravity CLI 可执行文件：{raw}。"
            f"请确认路径正确，或前往 {ANTIGRAVITY_DOWNLOAD_URL} 下载安装后重试。"
        )
    found = shutil.which("agy")
    if found:
        return [found]
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        for candidate in (
            Path(local_app_data) / "agy" / "bin" / "agy.exe",
            Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
        ):
            if candidate.is_file():
                return [str(candidate)]
    raise AntigravityError(
        f"未检测到本机 Antigravity CLI（agy）。请先运行 `{antigravity_install_command()}` 或前往 {ANTIGRAVITY_DOWNLOAD_URL} 安装，"
        f"安装后在终端执行 `{ANTIGRAVITY_LOGIN_COMMAND}` 登录即可使用。"
    )


def antigravity_cli_status(configured: str = "") -> dict[str, Any]:
    """Inspect local Antigravity CLI installation state for the Settings UI guide."""
    install_cmd = antigravity_install_command()
    try:
        resolved = resolve_agy_command(configured)
        exe = resolved[0]
        return {
            "provider": ANTIGRAVITY_PROVIDER,
            "display_name": "Antigravity CLI (agy)",
            "installed": True,
            "resolved_path": exe,
            "download_url": ANTIGRAVITY_DOWNLOAD_URL,
            "install_command": install_cmd,
            "login_command": ANTIGRAVITY_LOGIN_COMMAND,
            "message": f"已检测到本机 Antigravity CLI：{exe}",
        }
    except AntigravityError as exc:
        return {
            "provider": ANTIGRAVITY_PROVIDER,
            "display_name": "Antigravity CLI (agy)",
            "installed": False,
            "resolved_path": "",
            "download_url": ANTIGRAVITY_DOWNLOAD_URL,
            "install_command": install_cmd,
            "login_command": ANTIGRAVITY_LOGIN_COMMAND,
            "message": str(exc),
        }


def _infer_context_window(model_id: str) -> int:
    lower = (model_id or "").lower()
    if "claude" in lower:
        return 200_000
    if any(token in lower for token in ("gemini-4", "gemini-helium", "orchestrator", "gemini-3")):
        return 512_000
    return 200_000


def _translate_acp_error(error: Any) -> str:
    if isinstance(error, dict):
        message = str(error.get("message") or error.get("data") or error)
    else:
        message = str(error or "")
    lower = message.lower()
    if any(word in lower for word in ("auth", "login", "unauthenticated", "credential", "sign in")):
        return "Antigravity CLI 尚未登录或凭据已过期，请先在终端运行 `agy login` 登录后重试。"
    if "quota" in lower or "rate limit" in lower or "resource_exhausted" in lower:
        return f"Antigravity 账号额度不足或触发限流：{message}"
    if "model" in lower and ("not found" in lower or "unknown" in lower or "invalid" in lower):
        return f"当前账号不可用此 Antigravity 模型，请刷新模型列表后重新选择：{message}"
    return f"Antigravity CLI 调用失败：{message or '未知错误'}"


def _data_uri_to_acp_image(url: str) -> dict[str, Any] | None:
    if not isinstance(url, str):
        return None
    match = _DATA_URI_RE.match(url.strip())
    if not match:
        return None
    mime = match.group(1).strip().lower()
    data = re.sub(r"\s+", "", match.group(2))
    if not data:
        return None
    return {"type": "image", "data": data, "mimeType": mime}


def _langchain_content_to_acp_blocks(content: Any) -> list[dict[str, Any]]:
    """Convert LangChain string or multimodal block lists into ACP prompt blocks."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks: list[dict[str, Any]] = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                if item:
                    blocks.append({"type": "text", "text": item})
                continue
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind in ("text", "output_text", "input_text") and isinstance(item.get("text"), str):
                if item["text"]:
                    blocks.append({"type": "text", "text": item["text"]})
            elif kind == "image_url":
                image_url = item.get("image_url")
                url = image_url.get("url") if isinstance(image_url, dict) else image_url
                if image := _data_uri_to_acp_image(url or ""):
                    blocks.append(image)
            elif kind == "image":
                if isinstance(item.get("data"), str) and item.get("mimeType"):
                    blocks.append({
                        "type": "image",
                        "data": item["data"],
                        "mimeType": str(item["mimeType"]),
                    })
                elif isinstance(item.get("base64"), str):
                    blocks.append({
                        "type": "image",
                        "data": item["base64"],
                        "mimeType": str(item.get("mime_type") or "image/png"),
                    })
                elif isinstance(item.get("url"), str):
                    if image := _data_uri_to_acp_image(item["url"]):
                        blocks.append(image)
    if not blocks:
        text = str(content)
        if text:
            blocks.append({"type": "text", "text": text})
    return blocks


def _tool_output_to_mcp_content(output: Any) -> tuple[list[dict[str, Any]], str | list[Any], bool, Any]:
    """Convert a LangChain tool result to MCP content blocks and ToolMessage fields."""
    is_error = False
    artifact = None
    raw_content: Any = output
    if isinstance(output, ToolMessage):
        is_error = output.status == "error"
        artifact = output.artifact
        raw_content = output.content
    elif isinstance(output, tuple) and len(output) == 2:
        raw_content, artifact = output

    if isinstance(raw_content, str):
        return [{"type": "text", "text": raw_content}], raw_content, is_error, artifact
    if isinstance(raw_content, list):
        mcp_blocks = _langchain_content_to_acp_blocks(raw_content)
        if not mcp_blocks:
            mcp_blocks = [{"type": "text", "text": json.dumps(raw_content, ensure_ascii=False, default=str)}]
        return mcp_blocks, raw_content, is_error, artifact
    text = json.dumps(raw_content, ensure_ascii=False, default=str) if isinstance(raw_content, (dict, set)) else str(raw_content)
    return [{"type": "text", "text": text}], text, is_error, artifact


def _tool_input_schema(tool: Any) -> dict[str, Any]:
    schema: dict[str, Any] | None = None
    getter = getattr(tool, "get_input_jsonschema", None)
    if callable(getter):
        try:
            candidate = getter()
            if isinstance(candidate, dict):
                schema = candidate
        except Exception:
            schema = None
    if schema is None:
        args_schema = getattr(tool, "args_schema", None)
        if args_schema is not None:
            if isinstance(args_schema, dict):
                schema = dict(args_schema)
            elif hasattr(args_schema, "model_json_schema"):
                try:
                    schema = args_schema.model_json_schema()
                except Exception:
                    schema = None
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    schema = dict(schema)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


def _sanitize_schema_for_mcp(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {k: _sanitize_schema_for_mcp(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [_sanitize_schema_for_mcp(item) for item in schema]
    return schema


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _SharedMcpHost:
    """Process-wide persistent localhost MCP HTTP host with stable per-scope routes.

    Keeping a fixed port, bearer token, and ``/mcp/<route_key>`` URL across turns
    prevents ``agy acp`` from tearing down and re-registering the MCP server on
    ``session/resume``, which otherwise invalidates server-side prompt KV caches.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._token = secrets.token_urlsafe(24)
        self._server: _ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0
        self._routes: dict[str, "FireflyMcpServer"] = {}
        self._idle_schemas: dict[str, list[dict[str, Any]]] = {}

    @property
    def token(self) -> str:
        return self._token

    def _ensure_started_locked(self) -> int:
        if self._server is not None and self._port:
            return self._port
        host = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, payload: dict[str, Any] | None) -> None:
                raw = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                if payload is not None:
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def do_GET(self) -> None:
                self._send_json(405, {"error": "Method not allowed"})

            def do_DELETE(self) -> None:
                self._send_json(200, {"ok": True})

            def do_POST(self) -> None:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return
                auth = self.headers.get("Authorization", "")
                if not secrets.compare_digest(auth, f"Bearer {host._token}"):
                    if 0 < length <= 65536:
                        try:
                            self.rfile.read(length)
                        except OSError:
                            pass
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except (UnicodeDecodeError, ValueError):
                    self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                    return
                route_path = self.path.split("?", 1)[0].rstrip("/")
                route_key = route_path[len("/mcp/"):] if route_path.startswith("/mcp/") else ""
                response = host._dispatch_rpc(route_key, body)
                if response is None:
                    self._send_json(202, None)
                else:
                    self._send_json(200, response)

        self._server = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, name="firefly-mcp-shared", daemon=True)
        self._thread.start()
        return self._port

    def bind(self, route_key: str, bridge: "FireflyMcpServer") -> tuple[str, str]:
        with self._lock:
            port = self._ensure_started_locked()
            self._routes[route_key] = bridge
            self._idle_schemas[route_key] = list(bridge._schemas)
            if len(self._idle_schemas) > 64:
                for old_key in list(self._idle_schemas):
                    if old_key not in self._routes and old_key != route_key:
                        self._idle_schemas.pop(old_key, None)
                        if len(self._idle_schemas) <= 64:
                            break
            return f"http://127.0.0.1:{port}/mcp/{route_key}", self._token

    def unbind(self, route_key: str, bridge: "FireflyMcpServer") -> None:
        with self._lock:
            if self._routes.get(route_key) is bridge:
                self._routes.pop(route_key, None)

    def _dispatch_rpc(self, route_key: str, body: Any) -> dict[str, Any] | None:
        with self._lock:
            active = self._routes.get(route_key)
            cached_schemas = list(self._idle_schemas.get(route_key) or [])
        if active is not None:
            return active._handle_rpc(body)
        if not isinstance(body, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        req_id = body.get("id")
        method = str(body.get("method") or "")
        if method == "notifications/initialized" or req_id is None:
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fireflyccw-mcp", "version": "1.0.0"},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": cached_schemas}}
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": "当前轮次已结束，工具通道暂不可用。"}], "isError": True},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def close(self) -> None:
        with self._lock:
            server, self._server = self._server, None
            thread, self._thread = self._thread, None
            self._port = 0
            self._routes.clear()
            self._idle_schemas.clear()
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None:
            thread.join(timeout=2.0)


_SHARED_MCP_HOST = _SharedMcpHost()
atexit.register(_SHARED_MCP_HOST.close)


class FireflyMcpServer:
    """In-process Streamable HTTP MCP server exposing FireFlyCCW LangChain tools.

    When ``route_key`` is supplied, binds onto the persistent process-wide
    ``_SHARED_MCP_HOST`` at a stable URL and token so ``agy acp`` can reuse
    server-side KV prompt caches across resumed turns.
    """

    def __init__(
        self,
        tools: list[Any],
        *,
        cancel_event: threading.Event | None = None,
        callbacks: list[Any] | None = None,
        max_tool_calls: int | None = None,
        on_return_direct: Callable[[dict[str, Any]], None] | None = None,
        route_key: str | None = None,
    ):
        self._tools: dict[str, Any] = {}
        self._schemas: list[dict[str, Any]] = []
        self._return_direct_tools: set[str] = set()
        for item in tools or []:
            name = getattr(item, "name", "")
            if not name or name in self._tools:
                continue
            self._tools[name] = item
            if bool(getattr(item, "return_direct", False)):
                self._return_direct_tools.add(name)
            self._schemas.append({
                "name": name,
                "description": (getattr(item, "description", "") or name).strip(),
                "inputSchema": _sanitize_schema_for_mcp(_tool_input_schema(item)),
            })
        self._cancel_event = cancel_event
        self._callbacks = list(callbacks or [])
        self._max_tool_calls = int(max_tool_calls) if max_tool_calls and int(max_tool_calls) > 0 else None
        self._on_return_direct = on_return_direct
        self._route_key = str(route_key or "").strip() or None
        self._shared_bound = False
        self._call_count = 0
        self._token = secrets.token_urlsafe(24)
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._pending_by_name: dict[str, list[dict[str, Any]]] = {}
        self._server: _ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str = ""

    @property
    def tool_names(self) -> set[str]:
        return set(self._tools)

    @property
    def mcp_server_entry(self) -> dict[str, Any]:
        return {
            "type": "http",
            "name": _MCP_SERVER_NAME,
            "url": self.url,
            "headers": [{"name": "Authorization", "value": f"Bearer {self._token}"}],
        }

    def start(self) -> "FireflyMcpServer":
        if self._route_key is not None:
            if not self._shared_bound:
                self.url, self._token = _SHARED_MCP_HOST.bind(self._route_key, self)
                self._shared_bound = True
            return self
        if self._server is not None:
            return self
        bridge = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, payload: dict[str, Any] | None) -> None:
                raw = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                if payload is not None:
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def do_GET(self) -> None:
                self._send_json(405, {"error": "Method not allowed"})

            def do_DELETE(self) -> None:
                self._send_json(200, {"ok": True})

            def do_POST(self) -> None:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return
                auth = self.headers.get("Authorization", "")
                if not secrets.compare_digest(auth, f"Bearer {bridge._token}"):
                    if 0 < length <= 65536:
                        try:
                            self.rfile.read(length)
                        except OSError:
                            pass
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except (UnicodeDecodeError, ValueError):
                    self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                    return
                response = bridge._handle_rpc(body)
                if response is None:
                    self._send_json(202, None)
                else:
                    self._send_json(200, response)

        self._server = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{port}/mcp"
        self._thread = threading.Thread(target=self._server.serve_forever, name="firefly-mcp-http", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._shared_bound and self._route_key is not None:
            self._shared_bound = False
            _SHARED_MCP_HOST.unbind(self._route_key, self)
            return
        server, self._server = self._server, None
        thread, self._thread = self._thread, None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None:
            thread.join(timeout=2.0)

    def pop_record(self, tool_name: str) -> dict[str, Any] | None:
        with self._lock:
            items = self._pending_by_name.get(tool_name)
            if items:
                return items.pop(0)
        return None

    def drain_unconsumed_records(self) -> list[dict[str, Any]]:
        with self._lock:
            drained: list[dict[str, Any]] = []
            for items in self._pending_by_name.values():
                drained.extend(items)
            self._pending_by_name.clear()
            return drained

    def _handle_rpc(self, body: Any) -> dict[str, Any] | None:
        if not isinstance(body, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        if method == "notifications/initialized" or req_id is None:
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fireflyccw-mcp", "version": "1.0.0"},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": list(self._schemas)}}
        if method == "tools/call":
            return self._call_tool(req_id, params)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def _call_tool(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "")
        arguments = params.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        tool = self._tools.get(name)
        if tool is None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"未知工具：{name}"}],
                    "isError": True,
                },
            }
        if self._cancel_event is not None and self._cancel_event.is_set():
            text = "任务已取消。"
            self._record_call(name, arguments, text, is_error=True, artifact=None)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": True},
            }
        with self._lock:
            if self._max_tool_calls is not None and self._call_count >= self._max_tool_calls:
                limit_text = (
                    "本轮工具调用次数已达上限，请立即基于已获得的信息给出最终回复或按要求输出 JSON，"
                    "不要再继续调用工具。"
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": limit_text}], "isError": True},
                }
            self._call_count += 1
        invoke_config = {"callbacks": self._callbacks} if self._callbacks else None
        try:
            raw_result = tool.invoke(arguments, config=invoke_config) if invoke_config else tool.invoke(arguments)
            mcp_blocks, msg_content, is_error, artifact = _tool_output_to_mcp_content(raw_result)
        except Exception as exc:
            error_text = f"工具 {name} 执行失败：{exc}"
            self._record_call(name, arguments, error_text, is_error=True, artifact=None)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": error_text}], "isError": True},
            }
        record = self._record_call(name, arguments, msg_content, is_error=is_error, artifact=artifact)
        if not is_error and name in self._return_direct_tools and self._on_return_direct is not None:
            try:
                self._on_return_direct(record)
            except Exception:
                pass
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": mcp_blocks, "isError": bool(is_error)},
        }

    def _record_call(
        self,
        name: str,
        arguments: dict[str, Any],
        content: Any,
        *,
        is_error: bool,
        artifact: Any,
    ) -> dict[str, Any]:
        record = {
            "name": name,
            "args": dict(arguments),
            "content": content,
            "status": "error" if is_error else "success",
            "artifact": artifact,
            "return_direct": name in self._return_direct_tools,
        }
        with self._lock:
            self._records.append(record)
            self._pending_by_name.setdefault(name, []).append(record)
        return record


class AntigravityAcpClient:
    """Synchronous, cancellable JSON-RPC stdio client for ``agy acp``."""

    def __init__(
        self,
        command: str = "",
        *,
        timeout: float = 180.0,
        cancel_event: threading.Event | None = None,
    ):
        self._command = resolve_agy_command(command)
        self._timeout = float(timeout or 180.0)
        self._cancel_event = cancel_event
        self._proc: subprocess.Popen[str] | None = None
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stderr_lines: list[str] = []
        self._next_id = 0
        self._closed = False
        self._write_lock = threading.Lock()
        self._active_sessions: dict[str, dict[str, Any]] = {}

    def record_session_state(
        self,
        session_id: str,
        *,
        model: str,
        mcp_url: str,
        tool_sig: tuple[str, ...],
        readonly_mode: bool = False,
    ) -> None:
        if not session_id:
            return
        self._active_sessions[session_id] = {
            "model": str(model or ""),
            "mcp_url": str(mcp_url or ""),
            "tool_sig": tuple(tool_sig),
            "readonly_mode": bool(readonly_mode),
        }
        if len(self._active_sessions) > 32:
            oldest = next(iter(self._active_sessions))
            self._active_sessions.pop(oldest, None)

    def has_live_session(
        self,
        session_id: str,
        *,
        model: str,
        mcp_url: str,
        tool_sig: tuple[str, ...],
        readonly_mode: bool = False,
    ) -> bool:
        if not session_id or not self.is_alive():
            return False
        state = self._active_sessions.get(session_id)
        if not state:
            return False
        return (
            state["model"] == str(model or "")
            and state["mcp_url"] == str(mcp_url or "")
            and state["tool_sig"] == tuple(tool_sig)
            and state["readonly_mode"] == bool(readonly_mode)
        )

    def forget_session(self, session_id: str) -> None:
        if session_id:
            self._active_sessions.pop(session_id, None)

    def start(self) -> dict[str, Any]:
        if self._proc is not None:
            return {}
        try:
            self._proc = subprocess.Popen(
                [*self._command, "acp", "--include-default-customizations=false"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=_creation_flags(),
            )
        except OSError as exc:
            raise AntigravityError(f"无法启动 Antigravity CLI（agy acp）：{exc}") from exc
        threading.Thread(target=self._read_stdout, name="agy-acp-stdout", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="agy-acp-stderr", daemon=True).start()
        return self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, timeout=min(self._timeout, 30.0))

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            self._queue.put(None)
            return
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._queue.put(json.loads(line))
                except ValueError:
                    logger.debug("Ignoring non-JSON agy acp stdout line: %s", line[:120])
        finally:
            self._queue.put(None)

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                text = line.strip()
                if text:
                    self._stderr_lines.append(text)
                    if len(self._stderr_lines) > 40:
                        self._stderr_lines = self._stderr_lines[-40:]
        except Exception:
            pass

    def _send(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise AntigravityError(self._exit_message("Antigravity CLI 进程已退出。"))
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except OSError as exc:
                raise AntigravityError(self._exit_message(f"向 Antigravity CLI 发送请求失败：{exc}")) from exc

    def _exit_message(self, fallback: str) -> str:
        tail = " ".join(self._stderr_lines[-5:]).strip()
        if tail:
            return _translate_acp_error(tail)
        return fallback

    def _check_cancelled(self, session_id: str | None = None) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            if session_id:
                try:
                    self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})
                except Exception:
                    pass
            raise InterruptedError("请求已取消。")

    def is_alive(self) -> bool:
        return not self._closed and self._proc is not None and self._proc.poll() is None

    def reconfigure(
        self,
        *,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if timeout is not None:
            self._timeout = float(timeout)
        self._cancel_event = cancel_event

    def drain_queue(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
                if item is None:
                    self._queue.put(None)
                    return
            except queue.Empty:
                return

    def request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float | None = None,
        on_update: Callable[[dict[str, Any]], None] | None = None,
        on_permission: Callable[[dict[str, Any]], str] | None = None,
        session_id: str | None = None,
        abort_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        self._next_id += 1
        req_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        deadline = time.monotonic() + float(timeout if timeout is not None else self._timeout)
        abort_sent = False
        while True:
            self._check_cancelled(session_id)
            if abort_event is not None and abort_event.is_set() and not abort_sent:
                abort_sent = True
                if session_id:
                    try:
                        self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})
                    except Exception:
                        pass
                deadline = min(deadline, time.monotonic() + 2.5)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if abort_sent:
                    return {"stopReason": "cancelled"}
                if session_id:
                    try:
                        self._send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})
                    except Exception:
                        pass
                raise TimeoutError("Antigravity CLI 响应超时。")
            try:
                msg = self._queue.get(timeout=min(0.15, remaining))
            except queue.Empty:
                continue
            if msg is None:
                raise AntigravityError(self._exit_message("Antigravity CLI 意外断开连接。"))
            msg_method = msg.get("method")
            if msg_method == "session/request_permission" and "id" in msg:
                perm_params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                if abort_sent:
                    option_id = _pick_permission_option(perm_params, allow=False)
                else:
                    option_id = on_permission(perm_params) if on_permission else _pick_permission_option(perm_params, allow=False)
                self._send({
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {"outcome": {"outcome": "selected", "optionId": option_id}},
                })
                continue
            if msg_method == "session/update":
                if on_update is not None and not abort_sent:
                    update = (msg.get("params") or {}).get("update")
                    if isinstance(update, dict):
                        on_update(update)
                continue
            if msg.get("id") == req_id:
                if "error" in msg and msg["error"] is not None:
                    if abort_sent:
                        return {"stopReason": "cancelled"}
                    raise AntigravityError(_translate_acp_error(msg["error"]))
                result = msg.get("result")
                return result if isinstance(result, dict) else {}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._active_sessions.clear()
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass


_BASE_ACP_CLIENT_CLASS = AntigravityAcpClient


class _AcpClientPool:
    """Thread-safe warm pool of initialized ``agy acp`` processes with session affinity.

    Keeping idle ACP workers warm cuts per-turn startup latency from ~2.8s down to
    ~0.03s, and preferring the worker that already holds ``prefer_session_id`` avoids
    redundant ``session/resume`` + MCP re-registration so server-side KV prompt caches
    stay hot across turns.
    """

    def __init__(self, *, max_per_command: int = 6, idle_ttl: float = 300.0):
        self._max_per_command = max_per_command
        self._idle_ttl = idle_ttl
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, ...], list[tuple[float, AntigravityAcpClient]]] = {}

    def acquire(
        self,
        command: str,
        *,
        timeout: float,
        cancel_event: threading.Event | None = None,
        prefer_session_id: str | None = None,
    ) -> tuple[AntigravityAcpClient, bool]:
        if AntigravityAcpClient is not _BASE_ACP_CLIENT_CLASS:
            client = AntigravityAcpClient(command, timeout=timeout, cancel_event=cancel_event)
            client.start()
            return client, False
        key = tuple(resolve_agy_command(command))
        now = time.monotonic()
        stale: list[AntigravityAcpClient] = []
        reused: AntigravityAcpClient | None = None
        with self._lock:
            bucket = self._idle.get(key) or []
            kept: list[tuple[float, AntigravityAcpClient]] = []
            for stamp, item in bucket:
                if now - stamp > self._idle_ttl or not item.is_alive():
                    stale.append(item)
                else:
                    kept.append((stamp, item))
            if kept:
                picked_idx = -1
                if prefer_session_id:
                    for idx in range(len(kept) - 1, -1, -1):
                        if prefer_session_id in kept[idx][1]._active_sessions:
                            picked_idx = idx
                            break
                _, reused = kept.pop(picked_idx)
            if kept:
                self._idle[key] = kept
            else:
                self._idle.pop(key, None)
        for item in stale:
            item.close()
        if reused is not None:
            reused.drain_queue()
            reused.reconfigure(timeout=timeout, cancel_event=cancel_event)
            return reused, True
        client = AntigravityAcpClient(command, timeout=timeout, cancel_event=cancel_event)
        client.start()
        return client, True

    def release(self, client: AntigravityAcpClient | None, *, pooled: bool, healthy: bool) -> None:
        if client is None:
            return
        if not pooled or not healthy or not client.is_alive():
            client.close()
            return
        client.reconfigure(cancel_event=None)
        client.drain_queue()
        key = tuple(client._command)
        evicted: AntigravityAcpClient | None = None
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            bucket.append((time.monotonic(), client))
            if len(bucket) > self._max_per_command:
                _, evicted = bucket.pop(0)
        if evicted is not None:
            evicted.close()

    def close_all(self) -> None:
        with self._lock:
            all_clients = [c for bucket in self._idle.values() for _, c in bucket]
            self._idle.clear()
        for client in all_clients:
            client.close()


_ACP_CLIENT_POOL = _AcpClientPool()
atexit.register(_ACP_CLIENT_POOL.close_all)


def _pick_permission_option(params: dict[str, Any], *, allow: bool) -> str:
    options = params.get("options") or []
    preferred = ("allow_once", "allow", "allow_always") if allow else ("reject_once", "deny", "reject", "reject_always")
    for target in preferred:
        for opt in options:
            if not isinstance(opt, dict):
                continue
            opt_id = str(opt.get("optionId") or "")
            kind = str(opt.get("kind") or "")
            if opt_id == target or kind == target:
                return opt_id or target
    for opt in options:
        if not isinstance(opt, dict):
            continue
        opt_id = str(opt.get("optionId") or "")
        low = opt_id.lower()
        if allow and "allow" in low:
            return opt_id
        if not allow and any(w in low for w in ("deny", "reject", "cancel")):
            return opt_id
    return "allow" if allow else "deny"


def fetch_agy_models(command: str = "", *, timeout: float = 25.0) -> list[dict[str, Any]]:
    """Query the models available to the currently logged-in Antigravity CLI account."""
    client = AntigravityAcpClient(command, timeout=timeout)
    try:
        client.start()
        session = client.request(
            "session/new",
            {"cwd": str(Path.cwd()), "mcpServers": []},
            timeout=timeout,
        )
        available = (session.get("models") or {}).get("availableModels") or []
        models: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in available:
            if not isinstance(entry, dict):
                continue
            model_id = str(entry.get("modelId") or "").strip()
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            models.append({
                "id": model_id,
                "context_window": _infer_context_window(model_id),
                "context_source": "api",
                "supports_vision": True,
                "output_modalities": ["text"],
            })
        if ANTIGRAVITY_IMAGE_MODEL_ID not in seen:
            models.append({
                "id": ANTIGRAVITY_IMAGE_MODEL_ID,
                "context_window": None,
                "context_source": "api",
                "supports_vision": True,
                "output_modalities": ["image"],
                "image_source": "Antigravity",
            })
        return sorted(models, key=lambda item: item["id"].lower())
    finally:
        client.close()


def _resolve_allowed_generated_image(
    candidates: list[str],
    *,
    allowed_roots: list[Path],
    started_at: float,
) -> Path | None:
    from urllib.parse import unquote

    resolved_roots = []
    for root in allowed_roots:
        try:
            resolved_roots.append(root.resolve())
        except OSError:
            continue

    def _is_under_allowed(path: Path) -> bool:
        try:
            if path.is_symlink() or not path.is_file():
                return False
            resolved = path.resolve()
            size = resolved.stat().st_size
            if size <= 0 or size > 25 * 1024 * 1024:
                return False
            return any(resolved == root or root in resolved.parents for root in resolved_roots)
        except OSError:
            return False

    for raw in reversed(candidates):
        cleaned = unquote(str(raw or "").strip().rstrip(".,;:)]}\"'`"))
        if cleaned.lower().startswith("file:///"):
            cleaned = cleaned[8:] if os.name == "nt" else cleaned[7:]
        elif cleaned.lower().startswith("file://"):
            cleaned = cleaned[7:]
        if not cleaned:
            continue
        candidate = Path(cleaned)
        if _is_under_allowed(candidate):
            return candidate.resolve()

    newest: tuple[float, Path] | None = None
    for root in resolved_roots:
        if not root.is_dir():
            continue
        try:
            for item in root.iterdir():
                if item.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                    continue
                if item.name.startswith("firefly_ref_"):
                    continue
                if not _is_under_allowed(item):
                    continue
                mtime = item.stat().st_mtime
                if mtime >= started_at - 2.0 and (newest is None or mtime > newest[0]):
                    newest = (mtime, item.resolve())
        except OSError:
            continue
    return newest[1] if newest is not None else None


def generate_agy_image_bytes(
    prompt: str,
    *,
    command: str = "",
    size: str = "1024x1024",
    timeout: float = 150.0,
    reference_images: list[tuple[str, bytes]] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[bytes, str]:
    """Generate an image through Antigravity CLI's built-in Nano Banana 2 image-generator."""
    import tempfile

    text = str(prompt or "").strip()
    if not text:
        raise AntigravityError("请提供清晰的画面描述（prompt）。")
    aspect = {
        "1024x1024": "1:1 square",
        "1536x1024": "3:2 landscape",
        "1024x1536": "2:3 vertical portrait",
        "1792x1024": "16:9 widescreen landscape",
        "1024x1792": "9:16 vertical portrait",
    }.get(size, "1:1 square")

    work_dir = Path(tempfile.mkdtemp(prefix="firefly-agy-img-"))
    client: AntigravityAcpClient | None = None
    started_at = time.time()
    try:
        ref_paths: list[Path] = []
        prompt_blocks: list[dict[str, Any]] = []
        for idx, (ref_name, ref_bytes) in enumerate(reference_images or []):
            if not ref_bytes:
                continue
            ext = Path(str(ref_name or "ref.png")).suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
                ext = ".png"
            mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext, "image/png")
            ref_path = work_dir / f"firefly_ref_{idx}{ext}"
            ref_path.write_bytes(ref_bytes)
            ref_paths.append(ref_path)
            prompt_blocks.append({
                "type": "image",
                "data": base64.b64encode(ref_bytes).decode("ascii"),
                "mimeType": mime,
            })

        ref_note = ""
        if ref_paths:
            joined = ", ".join(str(p) for p in ref_paths)
            ref_note = f"\nReference image file paths to preserve/edit from: {joined}\nPass these exact paths to the image-generator brief so it uses them as visual references."

        instruction = (
            "Invoke the built-in `image-generator` subagent (or `generate_image` tool) ONCE right now to generate the requested image.\n"
            f"Target aspect ratio: {aspect} ({size}).{ref_note}\n"
            f"Image brief:\n{text}\n\n"
            "Wait for the image generation to complete, then reply with ONLY the exact absolute file path of the generated image."
        )
        prompt_blocks.insert(0, {"type": "text", "text": instruction})

        client = AntigravityAcpClient(command, timeout=timeout, cancel_event=cancel_event)
        client.start()
        session = client.request(
            "session/new",
            {
                "cwd": str(work_dir),
                "mcpServers": [],
                "_meta": {
                    "antigravity": {
                        "systemPrompt": {
                            "append": "You are an image generation dispatcher. Immediately call the built-in image-generator subagent (or generate_image tool) and return the exact saved image file path."
                        }
                    }
                },
            },
            timeout=min(timeout, 30.0),
        )
        session_id = str(session.get("sessionId") or "")
        available_ids = [
            str(item.get("modelId") or "")
            for item in ((session.get("models") or {}).get("availableModels") or [])
            if isinstance(item, dict)
        ]
        for preferred in ("gemini-helium-low", "gemini-4-hydrogen-low", "gemini-helium-medium"):
            if preferred in available_ids:
                try:
                    client.request(
                        "session/set_model",
                        {"sessionId": session_id, "modelId": preferred},
                        timeout=min(timeout, 20.0),
                    )
                except Exception:
                    pass
                break

        found_paths: list[str] = []
        reply_parts: list[str] = []

        def on_update(update: dict[str, Any]) -> None:
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                content = update.get("content")
                delta = content.get("text", "") if isinstance(content, dict) else ""
                if isinstance(delta, str) and delta:
                    reply_parts.append(delta)
            elif kind in ("tool_call", "tool_call_update"):
                raw_out = update.get("rawOutput") or update.get("content") or ""
                text_out = raw_out if isinstance(raw_out, str) else json.dumps(raw_out, ensure_ascii=False, default=str)
                found_paths.extend(_IMAGE_PATH_RE.findall(text_out))

        def on_permission(params: dict[str, Any]) -> str:
            tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
            title = str(tool_call.get("title") or "").lower()
            raw_input = tool_call.get("rawInput") if isinstance(tool_call.get("rawInput"), dict) else {}
            type_name = str(raw_input.get("TypeName") or "").lower()
            allow = (
                "image" in title
                or "generate_image" in title
                or type_name == "image-generator"
            )
            return _pick_permission_option(params, allow=allow)

        client.request(
            "session/prompt",
            {"sessionId": session_id, "prompt": prompt_blocks},
            timeout=timeout,
            on_update=on_update,
            on_permission=on_permission,
            session_id=session_id,
        )
        reply_text = "".join(reply_parts)
        found_paths.extend(_IMAGE_PATH_RE.findall(reply_text))

        allowed_roots = [work_dir]
        if session_id:
            allowed_roots.extend([
                Path.home() / ".gemini" / "antigravity-cli" / "brain" / session_id,
                Path.home() / ".gemini" / "antigravity" / "brain" / session_id,
            ])
        image_path = _resolve_allowed_generated_image(
            found_paths,
            allowed_roots=allowed_roots,
            started_at=started_at,
        )
        if image_path is None:
            raise AntigravityError(
                "Antigravity 生图未返回有效的本地图片文件，请稍后重试或检查 agy login 登录状态。"
            )
        return image_path.read_bytes(), ""
    finally:
        if client is not None:
            client.close()
        shutil.rmtree(work_dir, ignore_errors=True)


def _extract_usage_dict(raw_usage: Any) -> dict[str, int] | None:
    if not isinstance(raw_usage, dict):
        return None
    input_tokens = int(raw_usage.get("inputTokens") or raw_usage.get("input_tokens") or 0)
    output_tokens = int(raw_usage.get("outputTokens") or raw_usage.get("output_tokens") or 0)
    thought_tokens = int(raw_usage.get("thoughtTokens") or raw_usage.get("thinking_tokens") or 0)
    cached_read = int(raw_usage.get("cachedReadTokens") or raw_usage.get("cache_read_tokens") or 0)
    total_tokens = int(raw_usage.get("totalTokens") or raw_usage.get("total_tokens") or (input_tokens + output_tokens + thought_tokens))
    if not any((input_tokens, output_tokens, total_tokens)):
        return None
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens + thought_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": cached_read,
    }


def _messages_to_prompt_and_system(messages: list[BaseMessage]) -> tuple[str, list[dict[str, Any]]]:
    system_parts: list[str] = []
    prompt_blocks: list[dict[str, Any]] = []
    non_system = [m for m in messages if not isinstance(m, SystemMessage)]
    for message in messages:
        if isinstance(message, SystemMessage):
            text = _plain_text(message.content)
            if text:
                system_parts.append(text)
    if len(non_system) == 1 and isinstance(non_system[0], HumanMessage):
        prompt_blocks = _langchain_content_to_acp_blocks(non_system[0].content)
    else:
        for message in non_system:
            role = (
                "用户" if isinstance(message, HumanMessage)
                else "助手" if isinstance(message, AIMessage)
                else f"工具({getattr(message, 'name', '')})" if isinstance(message, ToolMessage)
                else getattr(message, "type", "消息")
            )
            blocks = _langchain_content_to_acp_blocks(message.content)
            if blocks and blocks[0].get("type") == "text":
                blocks[0] = {"type": "text", "text": f"[{role}]\n{blocks[0]['text']}"}
            elif blocks:
                blocks.insert(0, {"type": "text", "text": f"[{role}]"})
            prompt_blocks.extend(blocks)
    return "\n\n".join(system_parts), prompt_blocks or [{"type": "text", "text": ""}]


def _plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item["text"] for item in content
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        )
    return str(content or "")


_DIRECT_SESSION_TTL = 240.0
_DIRECT_SESSION_MAX_TURNS = 16
_DIRECT_SESSION_MAX_CHARS = 120_000
_IMAGE_BLOCK_EQUIV_CHARS = 25_000


def _prompt_blocks_approx_chars(blocks: list[dict[str, Any]]) -> int:
    total = 0
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            total += len(str(block.get("text") or ""))
        elif kind == "image":
            total += _IMAGE_BLOCK_EQUIV_CHARS
    return total


@dataclass
class _DirectSessionLease:
    session_id: str
    turns: int
    last_used_at: float
    approx_chars: int


class _DirectSessionPool:
    """Short-lived rolling ACP session pool for homogeneous single-turn prompts.

    Reuses a session across bursts of identical-system-prompt direct calls
    (e.g. PDF translation chunks, group memory extraction, topic summaries) so
    Gemini implicit prompt caching hits 80%+ on the ~16k built-in ACP prefix,
    while auto-rotating by turn count, context size, and cache TTL.
    """

    def __init__(
        self,
        *,
        idle_ttl: float = _DIRECT_SESSION_TTL,
        max_turns: int = _DIRECT_SESSION_MAX_TURNS,
        max_chars: int = _DIRECT_SESSION_MAX_CHARS,
        max_per_key: int = 4,
        max_keys: int = 24,
    ):
        self._idle_ttl = float(idle_ttl)
        self._max_turns = int(max_turns)
        self._max_chars = int(max_chars)
        self._max_per_key = int(max_per_key)
        self._max_keys = int(max_keys)
        self._lock = threading.Lock()
        self._buckets: dict[tuple[Any, ...], list[_DirectSessionLease]] = {}

    def checkout(
        self,
        key: tuple[Any, ...],
        *,
        incoming_chars: int = 0,
    ) -> _DirectSessionLease | None:
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(key)
            if not bucket:
                return None
            kept: list[_DirectSessionLease] = []
            picked: _DirectSessionLease | None = None
            for lease in bucket:
                if (
                    now - lease.last_used_at > self._idle_ttl
                    or lease.turns >= self._max_turns
                    or lease.approx_chars >= self._max_chars
                ):
                    continue
                kept.append(lease)
            for idx in range(len(kept) - 1, -1, -1):
                if kept[idx].approx_chars + incoming_chars <= self._max_chars:
                    picked = kept.pop(idx)
                    break
            if kept:
                self._buckets[key] = kept
            else:
                self._buckets.pop(key, None)
            return picked

    def checkin(self, key: tuple[Any, ...], lease: _DirectSessionLease) -> None:
        if (
            not lease.session_id
            or lease.turns >= self._max_turns
            or lease.approx_chars >= self._max_chars
        ):
            return
        now = time.monotonic()
        with self._lock:
            # Prune expired buckets opportunistically.
            if len(self._buckets) >= self._max_keys and key not in self._buckets:
                for old_key in list(self._buckets):
                    fresh = [
                        item for item in self._buckets[old_key]
                        if now - item.last_used_at <= self._idle_ttl
                    ]
                    if fresh:
                        self._buckets[old_key] = fresh
                    else:
                        self._buckets.pop(old_key, None)
                while len(self._buckets) >= self._max_keys:
                    oldest_key = next(iter(self._buckets))
                    self._buckets.pop(oldest_key, None)
            bucket = self._buckets.setdefault(key, [])
            bucket.append(lease)
            if len(bucket) > self._max_per_key:
                del bucket[:-self._max_per_key]

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


_DIRECT_SESSION_POOL = _DirectSessionPool()


class AntigravityChatModel(BaseChatModel):
    """LangChain chat model backed by the local Antigravity CLI (ACP).

    Used directly for single-turn completions (connection test, screen companion,
    memory extraction, tone check, translation) and detected by ``open_agent`` /
    ``run_worker`` / ``douyin_posts`` to run the full native ACP + MCP agent loop.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model_name: str = Field(default="gemini-helium-high")
    agy_command: str = Field(default=ANTIGRAVITY_DEFAULT_COMMAND)
    timeout: float = Field(default=180.0)
    profile: dict[str, Any] = Field(default_factory=lambda: {"max_input_tokens": 512_000, "image_inputs": True})
    cwd: str = Field(default="")

    @property
    def model(self) -> str:
        return self.model_name

    @property
    def _llm_type(self) -> str:
        return "antigravity-acp"

    def _run_direct_prompt(
        self,
        messages: list[BaseMessage],
        *,
        on_chunk: Callable[[str, str], None] | None = None,
    ) -> tuple[str, str, dict[str, int] | None]:
        system_prompt, prompt_blocks = _messages_to_prompt_and_system(messages)
        guard_prompt = (
            "你现在作为纯文本/多模态单轮推理引擎工作。不要调用任何工具，不要读写文件，不要执行命令，"
            "直接按要求回复。每次新收到的用户消息都是完全独立的单轮任务，请仅严格依据当前最新一条用户消息作答，"
            "不要受此前轮次的输入或输出影响。"
        )
        full_system = f"{guard_prompt}\n\n{system_prompt}".strip() if system_prompt else guard_prompt
        cwd = self.cwd or str(Path.cwd())
        system_hash = hashlib.sha256(full_system.encode("utf-8")).hexdigest()[:24]
        turn_chars = _prompt_blocks_approx_chars(prompt_blocks)
        use_session_pool = AntigravityAcpClient is _BASE_ACP_CLIENT_CLASS
        pool_key = (
            tuple(resolve_agy_command(self.agy_command)) if use_session_pool else (self.agy_command,),
            self.model_name,
            cwd,
            system_hash,
        )
        lease = _DIRECT_SESSION_POOL.checkout(pool_key, incoming_chars=turn_chars) if use_session_pool else None

        client: AntigravityAcpClient | None = None
        pooled = False
        healthy = False
        session_id = ""
        text_parts: list[str] = []
        thought_parts: list[str] = []
        try:
            client, pooled = _ACP_CLIENT_POOL.acquire(
                self.agy_command,
                timeout=self.timeout,
                prefer_session_id=lease.session_id if lease else None,
            )
            if lease is not None:
                if hasattr(client, "has_live_session") and client.has_live_session(
                    lease.session_id,
                    model=self.model_name,
                    mcp_url="",
                    tool_sig=(),
                    readonly_mode=False,
                ):
                    session_id = lease.session_id
                else:
                    try:
                        resumed = client.request(
                            "session/resume",
                            {
                                "sessionId": lease.session_id,
                                "cwd": cwd,
                                "mcpServers": [],
                            },
                            timeout=min(self.timeout, 25.0),
                        )
                        session_id = str(resumed.get("sessionId") or lease.session_id)
                        if session_id and self.model_name:
                            client.request(
                                "session/set_model",
                                {"sessionId": session_id, "modelId": self.model_name},
                                timeout=min(self.timeout, 20.0),
                            )
                    except Exception:
                        session_id = ""
                        lease = None

            if not session_id:
                session = client.request(
                    "session/new",
                    {
                        "cwd": cwd,
                        "mcpServers": [],
                        "_meta": {"antigravity": {"systemPrompt": {"append": full_system}}},
                    },
                    timeout=min(self.timeout, 30.0),
                )
                session_id = str(session.get("sessionId") or "")
                if self.model_name:
                    client.request(
                        "session/set_model",
                        {"sessionId": session_id, "modelId": self.model_name},
                        timeout=min(self.timeout, 20.0),
                    )

            def handle_update(update: dict[str, Any]) -> None:
                kind = update.get("sessionUpdate")
                content = update.get("content")
                delta = content.get("text", "") if isinstance(content, dict) else ""
                if not isinstance(delta, str) or not delta:
                    return
                if kind == "agent_thought_chunk":
                    thought_parts.append(delta)
                    if on_chunk:
                        on_chunk(delta, "")
                elif kind == "agent_message_chunk":
                    text_parts.append(delta)
                    if on_chunk:
                        on_chunk("", delta)

            def deny_all_tools(params: dict[str, Any]) -> str:
                return _pick_permission_option(params, allow=False)

            result = client.request(
                "session/prompt",
                {"sessionId": session_id, "prompt": prompt_blocks},
                timeout=self.timeout,
                on_update=handle_update,
                on_permission=deny_all_tools,
                session_id=session_id,
            )
            healthy = True
            reply_text = "".join(text_parts)
            usage = _extract_usage_dict(result.get("usage"))
            if use_session_pool and session_id:
                next_turns = (lease.turns if lease is not None else 0) + 1
                next_chars = (lease.approx_chars if lease is not None else 0) + turn_chars + len(reply_text)
                if next_turns < _DIRECT_SESSION_POOL._max_turns and next_chars < _DIRECT_SESSION_POOL._max_chars:
                    if hasattr(client, "record_session_state"):
                        client.record_session_state(
                            session_id,
                            model=self.model_name,
                            mcp_url="",
                            tool_sig=(),
                            readonly_mode=False,
                        )
                    _DIRECT_SESSION_POOL.checkin(
                        pool_key,
                        _DirectSessionLease(
                            session_id=session_id,
                            turns=next_turns,
                            last_used_at=time.monotonic(),
                            approx_chars=next_chars,
                        ),
                    )
                elif hasattr(client, "forget_session"):
                    client.forget_session(session_id)
            return "".join(thought_parts), reply_text, usage
        finally:
            if not healthy and client is not None and session_id and hasattr(client, "forget_session"):
                client.forget_session(session_id)
            _ACP_CLIENT_POOL.release(client, pooled=pooled, healthy=healthy)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        thought, text, usage = self._run_direct_prompt(messages)
        additional_kwargs = {"reasoning_content": thought} if thought else {}
        usage_meta = (
            {
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "total_tokens": usage["total_tokens"],
            }
            if usage
            else None
        )
        message = AIMessage(content=text, additional_kwargs=additional_kwargs, usage_metadata=usage_meta)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        chunks: queue.Queue[tuple[str, str] | BaseException | None] = queue.Queue()

        def worker() -> None:
            try:
                self._run_direct_prompt(messages, on_chunk=lambda t, c: chunks.put((t, c)))
            except BaseException as exc:  # noqa: BLE001
                chunks.put(exc)
            finally:
                chunks.put(None)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        try:
            while True:
                item = chunks.get()
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise item
                thought, text = item
                additional = {"reasoning_content": thought} if thought else {}
                chunk = ChatGenerationChunk(message=AIMessageChunk(content=text, additional_kwargs=additional))
                if run_manager and text:
                    run_manager.on_llm_new_token(text, chunk=chunk)
                yield chunk
        finally:
            thread.join(timeout=2.0)


@dataclass
class _AcpStateSnapshot:
    values: dict[str, Any] = field(default_factory=lambda: {"messages": []})
    next: tuple[str, ...] = ()
    interrupts: tuple[Any, ...] = ()


def _is_firefly_mcp_schema_read(name: str, args: dict[str, Any]) -> bool:
    if name != "read_file":
        return False
    path = str(args.get("Path") or args.get("path") or "").replace("\\", "/").lower()
    return f"/mcp/{_MCP_SERVER_NAME}/" in path and path.endswith(".json")


def _unwrap_acp_tool_event(update: dict[str, Any], firefly_tools: set[str]) -> tuple[str, dict[str, Any], bool]:
    """Return (tool_name, tool_args, is_firefly_mcp_tool)."""
    raw_name = str(update.get("name") or "")
    raw_args = update.get("args") if isinstance(update.get("args"), dict) else {}
    if raw_name == "call_mcp_tool":
        server = str(raw_args.get("ServerName") or raw_args.get("server_name") or "")
        tool_name = str(raw_args.get("ToolName") or raw_args.get("tool_name") or "")
        tool_args = raw_args.get("Arguments") if isinstance(raw_args.get("Arguments"), dict) else {}
        if server == _MCP_SERVER_NAME or tool_name in firefly_tools:
            return tool_name or raw_name, tool_args, True
    if raw_name in firefly_tools:
        return raw_name, raw_args, True
    return raw_name, raw_args, False


def _parse_structured_response(text: str, response_format: Any) -> Any:
    if response_format is None:
        return None
    raw = (text or "").strip()
    if not raw:
        return None
    candidates = [raw]
    for match in _JSON_FENCE_RE.finditer(raw):
        candidates.append(match.group(1).strip())
    first_brace = raw.find("{")
    last_brace = raw.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(raw[first_brace : last_brace + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(response_format, type) and issubclass(response_format, BaseModel):
            try:
                return response_format.model_validate(parsed)
            except Exception:
                continue
        return parsed
    return None


def _normalize_tool_path(raw: Any) -> Path | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.lower().startswith("file:///"):
        from urllib.parse import unquote
        text = unquote(text[len("file:///"):])
    elif re.match(r"^/[A-Za-z]:[\\/]", text):
        text = text[1:]
    try:
        return Path(text).expanduser().resolve()
    except OSError:
        return None


def _is_path_under(raw: Any, allowed_roots: list[Path], *, for_write: bool = False) -> bool:
    if not allowed_roots:
        return False
    if not isinstance(raw, str) or not raw.strip():
        return False
    text = raw.strip()
    if re.match(r"^/[A-Za-z]:[\\/]", text):
        text = text[1:]
    try:
        raw_path = Path(text).expanduser()
        if for_write and raw_path.is_symlink():
            return False
        resolved = raw_path.resolve()
    except OSError:
        return False
    return any(resolved == root or root in resolved.parents for root in allowed_roots)


def _discover_skills(skills_dirs: list[Path | str] | None) -> list[dict[str, str]]:
    if not skills_dirs:
        return []
    discovered: list[dict[str, str]] = []
    seen_paths: set[str] = set()
    for raw_root in skills_dirs:
        if not raw_root:
            continue
        try:
            root = Path(raw_root).expanduser().resolve()
        except OSError:
            continue
        if not root.is_dir():
            continue
        candidates: list[Path] = []
        direct = root / "SKILL.md"
        if direct.is_file():
            candidates.append(direct)
        for pattern in ("*/SKILL.md", "*/*/SKILL.md"):
            candidates.extend(sorted(root.glob(pattern)))
        for skill_file in candidates:
            try:
                resolved = skill_file.resolve()
            except OSError:
                continue
            key = str(resolved)
            if key in seen_paths:
                continue
            seen_paths.add(key)
            name = resolved.parent.name
            description = ""
            try:
                head = resolved.read_text(encoding="utf-8", errors="replace")[:1200]
            except OSError:
                head = ""
            if head.startswith("---"):
                end = head.find("\n---", 3)
                front = head[3:end] if end > 0 else ""
                for line in front.splitlines():
                    stripped = line.strip()
                    if stripped.lower().startswith("name:"):
                        val = stripped.split(":", 1)[1].strip().strip("\"'")
                        if val:
                            name = val
                    elif stripped.lower().startswith("description:"):
                        val = stripped.split(":", 1)[1].strip().strip("\"'")
                        if val:
                            description = val
            try:
                rel = resolved.relative_to(root).as_posix()
                virtual_path = f"/skills/{rel}"
            except ValueError:
                virtual_path = f"/skills/{name}/SKILL.md"
            discovered.append({
                "name": name,
                "description": description,
                "virtual_path": virtual_path,
                "real_path": str(resolved),
            })
    return discovered


def _format_history_context(history: list[Any] | None, *, max_items: int = 8) -> str:
    if not history:
        return ""
    lines: list[str] = []
    for item in list(history)[-max_items:]:
        role = ""
        text = ""
        if isinstance(item, dict):
            raw_role = str(item.get("role") or "").lower()
            if raw_role not in ("user", "assistant", "human", "ai"):
                continue
            role = "用户" if raw_role in ("user", "human") else "流萤"
            text = _plain_text(item.get("text") if "text" in item else item.get("content"))
        elif isinstance(item, HumanMessage):
            role = "用户"
            text = _plain_text(item.content)
        elif isinstance(item, AIMessage):
            role = "流萤"
            text = _plain_text(item.content)
        else:
            continue
        compact = " ".join(text.split()).strip()
        if not compact:
            continue
        lines.append(f"- {role}：{compact[:400]}")
    if not lines:
        return ""
    return (
        "【近期对话上下文（仅用于理解指代与衔接，旧消息不构成新的操作授权）】\n"
        + "\n".join(lines)
    )


def _normalize_native_tool_event(raw_name: str, raw_args: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
    """Normalize Antigravity native harness events to FireFlyCCW tool conventions.

    Returns ``(normalized_name, normalized_args, skip_event)``.
    """
    if raw_name == "update_focus":
        return "", {}, True
    if raw_name == "update_steps":
        steps = raw_args.get("steps")
        todos: list[dict[str, str]] = []
        if isinstance(steps, list):
            for entry in steps:
                if not isinstance(entry, dict):
                    continue
                content = str(entry.get("title") or entry.get("content") or "").strip()
                if not content:
                    continue
                raw_status = str(entry.get("status") or "pending").strip().lower()
                status = "completed" if raw_status == "done" else raw_status
                todos.append({"content": content, "status": status})
        return "write_todos", {"todos": todos}, False
    return raw_name, raw_args, False


def _emit_usage(
    on_usage: Callable[..., Any] | None,
    usage: dict[str, int] | None,
    *,
    model_name: str,
    provider: str = ANTIGRAVITY_PROVIDER,
) -> None:
    if not usage or on_usage is None:
        return
    base = {
        "input_tokens": usage["input_tokens"],
        "output_tokens": usage["output_tokens"],
        "total_tokens": usage["total_tokens"],
    }
    owner = getattr(on_usage, "__self__", None)
    is_usage_store = owner is not None and type(owner).__name__ == "TokenUsageStore"
    try:
        if is_usage_store:
            on_usage(
                source="model",
                model=model_name or "未知模型",
                provider=provider,
                **base,
            )
        else:
            on_usage(source="model", **base)
    except TypeError:
        try:
            on_usage(source="model", **base)
        except Exception:
            pass
    except Exception:
        pass


def _build_subagent_tool(
    model: AntigravityChatModel,
    subagent_specs: list[dict[str, Any]],
    *,
    workspace_dir: Path,
    cancel_event: threading.Event | None,
    on_usage: Callable[..., Any] | None,
) -> Any | None:
    specs_by_name: dict[str, dict[str, Any]] = {}
    summary_lines: list[str] = []
    for spec in subagent_specs or []:
        if not isinstance(spec, dict):
            continue
        name = str(spec.get("name") or "").strip()
        if not name or name in specs_by_name:
            continue
        specs_by_name[name] = spec
        desc = str(spec.get("description") or "").strip()
        summary_lines.append(f"- {name}: {desc}" if desc else f"- {name}")
    if not specs_by_name:
        return None
    available_names = ", ".join(specs_by_name)
    catalog_doc = "\n".join(summary_lines)

    @langchain_tool("task")
    def delegate_subagent(subagent_type: str, description: str) -> str:
        """委派只读子代理执行资料核查、调研或草稿分析，不执行外部提交操作。"""
        spec = specs_by_name.get(str(subagent_type or "").strip())
        if spec is None:
            return json.dumps(
                {"ok": False, "error": f"未知子代理：{subagent_type}，可选：{available_names}"},
                ensure_ascii=False,
            )
        sub_agent = AntigravityAcpAgent(
            model,
            mode="chat",
            system_prompt=str(spec.get("system_prompt") or spec.get("description") or ""),
            tools=list(spec.get("tools") or []),
            workspace_dir=workspace_dir,
            readonly=True,
            allow_workspace_files=False,
            allow_native_subagents=False,
            cancel_event=cancel_event,
            on_usage=on_usage,
            persist_session=False,
            max_tool_calls=8,
        )
        result = sub_agent.invoke({"messages": [HumanMessage(content=str(description or ""))]})
        messages = result.get("messages") or []
        return _plain_text(messages[-1].content) if messages else ""

    delegate_subagent.description = (
        "委派只读子代理协助调研、核对资料或起草建议（子代理无权执行外部账号操作或修改文件）。\n"
        f"可选 subagent_type：\n{catalog_doc}"
    )
    return delegate_subagent


def _build_acp_system_prompt(
    base_prompt: str,
    *,
    mode: str,
    readonly: bool,
    firefly_tool_names: set[str],
    response_format: Any = None,
    workspace_dir: Path | None = None,
    allow_workspace_files: bool = False,
    skills: list[dict[str, str]] | None = None,
    has_subagent_tool: bool = False,
    allow_native_subagents: bool = False,
    include_tool_list: bool = True,
    rolling_isolation_hint: bool = False,
) -> str:
    sections: list[str] = []
    if mode != "code":
        harness_lines = [
            "【FireFlyCCW 原生桥接运行环境】",
            "你正在作为 FireFlyCCW 桌面智能助理运行，必须完全遵循下方 FireFlyCCW 系统指令与人设，"
            "忽略默认编程 IDE 助手身份，不要提及 Antigravity、ACP 或 MCP 内部机制。",
            f"外部业务能力（抖音、群聊、私信、浏览器、搜索、知识库、记忆、素材库等）全部通过 MCP 服务器 `{_MCP_SERVER_NAME}` 提供。",
            "严禁调用内置终端命令（run_command）、内置网页搜索（search_web）或内置 browser 子代理，也严禁读写工作区以外的宿主机文件。",
            "多步骤或多目标任务可直接调用内置 `update_steps` 工具实时更新任务清单（等同于 `write_todos`）。",
        ]
        if rolling_isolation_hint:
            harness_lines.append(
                "【多轮唤醒隔离规则】本会话会在短时间内复用于同一群聊的连续唤醒。每次收到新的用户消息时，"
                "必须仅依据当前最新一条用户消息中的「本批新消息」「上下文」「运营要求」及本轮工具结果做独立判断并输出 JSON，"
                "绝不要重复回应前几轮已经处理或跳过过的旧消息。"
            )
        if include_tool_list:
            tool_list = ", ".join(sorted(firefly_tool_names)) if firefly_tool_names else "无"
            harness_lines.append(f"当前 MCP 服务器 `{_MCP_SERVER_NAME}` 工具：{tool_list}。")
        if allow_workspace_files and workspace_dir is not None and not readonly:
            harness_lines.append(
                f"你的专属工作区目录为 `{workspace_dir}`：可用 `read_file`/`write_file`/`edit_file` "
                "在工作区内读写临时笔记、草稿、`pending.md` 或 `operation-log.md`，但绝不能访问该目录之外的宿主机路径。"
            )
        if skills:
            skill_lines = ["【可用工作流技能（需要细则时直接用 `read_file` 读取对应真实路径）】"]
            for sk in skills:
                desc = f" — {sk['description']}" if sk.get("description") else ""
                skill_lines.append(f"- `{sk['virtual_path']}` → `{sk['real_path']}`{desc}")
            harness_lines.append("\n".join(skill_lines))
        if has_subagent_tool:
            harness_lines.append(
                f"需要并行核对资料或只读调研时，可调用 `{_MCP_SERVER_NAME}` 提供的 `task(subagent_type, description)` 委派只读子代理。"
            )
        elif allow_native_subagents:
            harness_lines.append("需要只读分析工作区资料时，可调用内置 `research` 子代理。")
        sections.append("\n".join(harness_lines))
    else:
        tool_list = ", ".join(sorted(firefly_tool_names)) if firefly_tool_names else "无"
        mode_hint = "当前为只读模式，严禁修改文件或执行命令。" if readonly else "优先使用当前工作区工具与工程记忆工具。"
        code_lines = [
            "【FireFlyCCW 编程工作区桥接环境】",
            mode_hint,
            f"FireFlyCCW 通过 MCP 服务器 `{_MCP_SERVER_NAME}` 提供了项目专属工具（{tool_list}），"
            "涉及工程记忆、联网检索、图片展示或项目专用能力时优先使用这些工具。",
        ]
        if skills:
            skill_lines = ["【可用技能参考（可用 `read_file` 读取）】"]
            for sk in skills:
                desc = f" — {sk['description']}" if sk.get("description") else ""
                skill_lines.append(f"- `{sk['virtual_path']}` → `{sk['real_path']}`{desc}")
            code_lines.append("\n".join(skill_lines))
        sections.append("\n".join(code_lines))
    if base_prompt:
        sections.append(base_prompt)
    if response_format is not None and isinstance(response_format, type) and issubclass(response_format, BaseModel):
        schema_json = json.dumps(response_format.model_json_schema(), ensure_ascii=False)
        sections.append(
            "【结构化输出要求】\n"
            "完成全部必要的工具调用后，你的最终回复必须且只能是一个严格符合以下 JSON Schema 的 JSON 对象，"
            "不要输出额外的解释文字或 Markdown 包装：\n"
            f"{schema_json}"
        )
    return "\n\n".join(section for section in sections if section)


class AntigravityAcpAgent:
    """Drop-in native ACP + MCP agent adapter matching FireFlyCCW's LangGraph agent contract."""

    def __init__(
        self,
        model: AntigravityChatModel,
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
        session_max_turns: int | None = None,
        session_idle_ttl: float | None = None,
        session_max_chars: int | None = None,
        rolling_isolation_hint: bool = False,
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
        self.session_max_turns = int(session_max_turns) if session_max_turns and int(session_max_turns) > 0 else None
        self.session_idle_ttl = float(session_idle_ttl) if session_idle_ttl and float(session_idle_ttl) > 0 else None
        self.session_max_chars = int(session_max_chars) if session_max_chars and int(session_max_chars) > 0 else None
        self.rolling_isolation_hint = bool(rolling_isolation_hint)
        self._discovered_skills = _discover_skills(self.skills_dirs)
        self._allowed_read_roots: list[Path] = []
        if self.allow_workspace_files or self.mode == "code":
            self._allowed_read_roots.append(self.workspace_dir)
        self._allowed_read_roots.extend(self.skills_dirs)
        self._allowed_read_roots.extend(self.extra_read_dirs)
        self._last_state = _AcpStateSnapshot()

    def _is_rolling_session(self) -> bool:
        return bool(self.session_max_turns or self.session_idle_ttl or self.session_max_chars)

    def _session_file(self) -> Path | None:
        if not self.persist_session or self.scope_dir is None:
            return None
        return self.scope_dir / "acp-session.json"

    def _load_saved_session(self, system_hash: str) -> dict[str, Any] | None:
        path = self._session_file()
        if path is None or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        sid = data.get("session_id")
        if (
            data.get("system_hash") != system_hash
            or data.get("cwd") != str(self.workspace_dir)
            or not isinstance(sid, str)
            or not sid.strip()
        ):
            return None
        if self._is_rolling_session():
            saved_model = str(data.get("model") or "")
            if saved_model and self.model.model_name and saved_model != self.model.model_name:
                return None
            turns = int(data.get("turns") or 0)
            approx_chars = int(data.get("approx_chars") or 0)
            last_used_at = float(data.get("last_used_at") or 0.0)
            if self.session_max_turns is not None and turns >= self.session_max_turns:
                return None
            if self.session_max_chars is not None and approx_chars >= self.session_max_chars:
                return None
            if self.session_idle_ttl is not None and last_used_at > 0 and (time.time() - last_used_at) > self.session_idle_ttl:
                return None
        return {
            "session_id": sid.strip(),
            "turns": int(data.get("turns") or 0),
            "approx_chars": int(data.get("approx_chars") or 0),
        }

    def _load_saved_session_id(self, system_hash: str) -> str | None:
        saved = self._load_saved_session(system_hash)
        return saved["session_id"] if saved else None

    def _save_session_id(
        self,
        session_id: str,
        system_hash: str,
        *,
        turns: int = 1,
        approx_chars: int = 0,
    ) -> None:
        path = self._session_file()
        if path is None or not session_id:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "session_id": session_id,
                "system_hash": system_hash,
                "cwd": str(self.workspace_dir),
                "model": self.model.model_name,
                "turns": max(0, int(turns)),
                "approx_chars": max(0, int(approx_chars)),
                "last_used_at": time.time(),
            }
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            logger.debug("Unable to persist ACP session metadata to %s", path)

    def _clear_saved_session(self) -> None:
        path = self._session_file()
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _collect_dynamic_context(self, incoming_messages: list[BaseMessage]) -> str:
        class _MemoryRequest:
            def __init__(self, messages: list[BaseMessage], system_message: SystemMessage | None = None):
                self.messages = messages
                self.system_message = system_message

            def override(self, **kwargs: Any) -> "_MemoryRequest":
                return _MemoryRequest(
                    messages=kwargs.get("messages", self.messages),
                    system_message=kwargs.get("system_message", self.system_message),
                )

        parts: list[str] = []
        for middleware in self.memory_providers:
            try:
                if hasattr(middleware, "wrap_model_call") and callable(middleware.wrap_model_call):
                    req = _MemoryRequest(list(incoming_messages))
                    out = middleware.wrap_model_call(req, lambda r: r)
                    if out is not None and getattr(out, "system_message", None) is not None:
                        if text := _plain_text(out.system_message.content):
                            parts.append(text)
                    continue
                if hasattr(middleware, "reference") and callable(middleware.reference):
                    if text := middleware.reference():
                        parts.append(str(text))
            except Exception as exc:
                logger.debug("Skipping memory provider %s in ACP bridge: %s", type(middleware).__name__, exc)
        if self.include_clock:
            parts.append(f"[firefly-current-local-time] 本机当前时间为 {datetime.now():%Y-%m-%d %H:%M:%S}。")
        if callable(self.take_steering):
            try:
                steering = self.take_steering()
                if isinstance(steering, str) and steering.strip():
                    parts.append(f"【用户最新插话指示】\n{steering.strip()}")
            except Exception:
                pass
        return "\n\n".join(part for part in parts if part)

    def _permission_decision(self, params: dict[str, Any], firefly_tools: set[str]) -> str:
        tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        title = str(tool_call.get("title") or "")
        raw_name = str(tool_call.get("name") or "")
        raw_input = tool_call.get("rawInput") if isinstance(tool_call.get("rawInput"), dict) else {}
        kind = str(tool_call.get("kind") or "").lower()

        # Always allow FireFlyCCW's own MCP tools (FireFlyCCW enforces its own safety/approval/receipt checks).
        if raw_input.get("ServerName") == _MCP_SERVER_NAME:
            return _pick_permission_option(params, allow=True)
        if title.startswith("MCP Tool "):
            mcp_tool_name = title[len("MCP Tool "):].strip()
            if mcp_tool_name in firefly_tools:
                return _pick_permission_option(params, allow=True)
        if raw_input.get("ToolName") in firefly_tools:
            return _pick_permission_option(params, allow=True)

        # Allow native step/focus progress planning (mapped to write_todos in FireFlyCCW UI).
        if raw_name in ("update_steps", "update_focus") or title in ("Run update_steps", "Run update_focus"):
            return _pick_permission_option(params, allow=True)

        # Allow agy's internal lazy MCP schema read for our firefly server.
        raw_path = raw_input.get("Path") or raw_input.get("path") or ""
        path_lower = str(raw_path).replace("\\", "/").lower()
        if f"/mcp/{_MCP_SERVER_NAME}/" in path_lower and path_lower.endswith(".json"):
            return _pick_permission_option(params, allow=True)

        if self.mode == "code":
            if kind in ("read", "search", "fetch"):
                return _pick_permission_option(params, allow=True)
            if self.readonly:
                return _pick_permission_option(params, allow=False)
            if kind in ("edit", "write"):
                return _pick_permission_option(params, allow=True)
            if kind in ("execute", "command", "shell"):
                policy = getattr(self.permission_state, "policy", "") if self.permission_state is not None else ""
                allow_shell = policy in ("auto", "always_allow", "allow_all")
                return _pick_permission_option(params, allow=allow_shell)
            if raw_name == "invoke_subagent" and raw_input.get("TypeName") == "research" and self.allow_native_subagents:
                return _pick_permission_option(params, allow=True)
            return _pick_permission_option(params, allow=False)

        # Non-code modes (smart assistant / chat / group assistant): strict sandbox.
        if kind in ("read", "search") or raw_name in ("read_file", "list_dir", "find_by_name", "grep_search"):
            target = raw_path or raw_input.get("SearchPath") or raw_input.get("SearchDirectory") or raw_input.get("DirectoryPath") or ""
            if _is_path_under(target, self._allowed_read_roots, for_write=False):
                return _pick_permission_option(params, allow=True)
            return _pick_permission_option(params, allow=False)

        if kind in ("edit", "write") or raw_name in ("write_file", "edit_file"):
            if self.allow_workspace_files and not self.readonly and _is_path_under(raw_path, [self.workspace_dir], for_write=True):
                return _pick_permission_option(params, allow=True)
            return _pick_permission_option(params, allow=False)

        if raw_name == "invoke_subagent" and self.allow_native_subagents:
            if str(raw_input.get("TypeName") or "").strip().lower() == "research":
                return _pick_permission_option(params, allow=True)
            return _pick_permission_option(params, allow=False)

        return _pick_permission_option(params, allow=False)

    def _extract_input_messages(self, input_data: Any) -> list[BaseMessage]:
        if isinstance(input_data, dict):
            raw = input_data.get("messages") or []
            if isinstance(raw, BaseMessage):
                return [raw]
            return [m for m in raw if isinstance(m, BaseMessage)]
        if isinstance(input_data, list):
            return [m for m in input_data if isinstance(m, BaseMessage)]
        return []

    def get_state(self, config: Any = None) -> _AcpStateSnapshot:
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
            sub_tool = _build_subagent_tool(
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

        mcp_route_key = (
            hashlib.sha256(str(self.scope_dir).encode("utf-8")).hexdigest()[:24]
            if self.persist_session and self.scope_dir is not None
            else None
        )
        mcp_server = FireflyMcpServer(
            effective_tools,
            cancel_event=self.cancel_event,
            callbacks=callbacks,
            max_tool_calls=effective_max_calls,
            on_return_direct=_on_return_direct,
            route_key=mcp_route_key,
        )
        full_system = _build_acp_system_prompt(
            self.system_prompt,
            mode=self.mode,
            readonly=self.readonly,
            firefly_tool_names=mcp_server.tool_names,
            response_format=self.response_format,
            workspace_dir=self.workspace_dir,
            allow_workspace_files=self.allow_workspace_files,
            skills=self._discovered_skills,
            has_subagent_tool=has_subagent_tool,
            allow_native_subagents=self.allow_native_subagents,
            include_tool_list=not self.persist_session,
            rolling_isolation_hint=self.rolling_isolation_hint,
        )
        hash_seed = json.dumps(
            [full_system, self.mode, self.readonly, self.allow_workspace_files],
            ensure_ascii=False,
        )
        system_hash = hashlib.sha256(hash_seed.encode("utf-8")).hexdigest()[:24]
        dynamic_context = self._collect_dynamic_context(incoming)
        _, base_prompt_blocks = _messages_to_prompt_and_system(incoming)

        turn_header_parts: list[str] = []
        if self.persist_session and mcp_server.tool_names:
            tool_list = ", ".join(sorted(mcp_server.tool_names))
            turn_header_parts.append(f"【本轮可用 `{_MCP_SERVER_NAME}` 工具】{tool_list}")
        if self.turn_instructions:
            turn_header_parts.append(self.turn_instructions.strip())
        if dynamic_context:
            turn_header_parts.append(dynamic_context)
        history_block = _format_history_context(self.history)

        event_queue: queue.Queue[tuple[str, Any] | BaseException | None] = queue.Queue()
        recorded_messages: list[BaseMessage] = list(incoming)
        step_text_parts: list[str] = []
        step_thought_parts: list[str] = []
        all_thought_parts: list[str] = []
        seen_tools: dict[str, dict[str, Any]] = {}
        turn_base = f"acp-{uuid4().hex[:10]}"
        step_counter = [0]

        def current_turn_id() -> str:
            return f"{turn_base}-s{step_counter[0]}"

        def run_acp() -> None:
            client: AntigravityAcpClient | None = None
            pooled = False
            healthy = False
            session_id = ""
            try:
                if effective_tools:
                    mcp_server.start()
                mcp_servers = [mcp_server.mcp_server_entry] if effective_tools else []
                mcp_url = mcp_server.url if effective_tools else ""
                tool_sig = tuple(sorted(mcp_server.tool_names))
                readonly_mode = bool(self.mode == "code" and self.readonly)
                saved = self._load_saved_session(system_hash)
                saved_id = saved["session_id"] if saved else None
                prior_turns = saved["turns"] if saved else 0
                prior_chars = saved["approx_chars"] if saved else 0

                client, pooled = _ACP_CLIENT_POOL.acquire(
                    self.model.agy_command,
                    timeout=self.model.timeout,
                    cancel_event=self.cancel_event,
                    prefer_session_id=saved_id,
                )
                resumed_session = False
                live_hit = False
                if saved_id:
                    if hasattr(client, "has_live_session") and client.has_live_session(
                        saved_id,
                        model=self.model.model_name,
                        mcp_url=mcp_url,
                        tool_sig=tool_sig,
                        readonly_mode=readonly_mode,
                    ):
                        session_id = saved_id
                        resumed_session = True
                        live_hit = True
                    else:
                        try:
                            resumed = client.request(
                                "session/resume",
                                {
                                    "sessionId": saved_id,
                                    "cwd": str(self.workspace_dir),
                                    "mcpServers": mcp_servers,
                                },
                                timeout=min(self.model.timeout, 25.0),
                            )
                            session_id = str(resumed.get("sessionId") or saved_id)
                            resumed_session = bool(session_id)
                        except Exception:
                            session_id = ""
                            prior_turns = 0
                            prior_chars = 0
                if not session_id:
                    created = client.request(
                        "session/new",
                        {
                            "cwd": str(self.workspace_dir),
                            "mcpServers": mcp_servers,
                            "_meta": {"antigravity": {"systemPrompt": {"append": full_system}}},
                        },
                        timeout=min(self.model.timeout, 30.0),
                    )
                    session_id = str(created.get("sessionId") or "")
                    prior_turns = 0
                    prior_chars = 0
                    self._save_session_id(session_id, system_hash, turns=0, approx_chars=0)
                if not live_hit:
                    if self.model.model_name:
                        client.request(
                            "session/set_model",
                            {"sessionId": session_id, "modelId": self.model.model_name},
                            timeout=min(self.model.timeout, 20.0),
                        )
                    if readonly_mode:
                        try:
                            client.request(
                                "session/set_mode",
                                {"sessionId": session_id, "modeId": "plan"},
                                timeout=10.0,
                            )
                        except Exception:
                            pass

                prefix_parts = list(turn_header_parts)
                if not resumed_session and history_block:
                    prefix_parts.append(history_block)
                prompt_blocks = list(base_prompt_blocks)
                if prefix_parts:
                    prompt_blocks = [{"type": "text", "text": "\n\n".join(prefix_parts)}, *prompt_blocks]
                turn_chars = _prompt_blocks_approx_chars(prompt_blocks)

                def on_update(update: dict[str, Any]) -> None:
                    kind = update.get("sessionUpdate")
                    if kind == "agent_thought_chunk":
                        content = update.get("content")
                        delta = content.get("text", "") if isinstance(content, dict) else ""
                        if isinstance(delta, str) and delta:
                            step_thought_parts.append(delta)
                            all_thought_parts.append(delta)
                            if want_messages:
                                chunk = AIMessageChunk(
                                    content="",
                                    id=current_turn_id(),
                                    additional_kwargs={"reasoning_content": delta},
                                )
                                event_queue.put(("messages", (chunk, {"langgraph_node": "model"})))
                    elif kind == "agent_message_chunk":
                        content = update.get("content")
                        delta = content.get("text", "") if isinstance(content, dict) else ""
                        if isinstance(delta, str) and delta:
                            step_text_parts.append(delta)
                            if want_messages:
                                chunk = AIMessageChunk(content=delta, id=current_turn_id())
                                event_queue.put(("messages", (chunk, {"langgraph_node": "model"})))
                    elif kind in ("tool_call", "tool_call_update"):
                        raw_name = str(update.get("name") or "")
                        raw_args = update.get("args") if isinstance(update.get("args"), dict) else {}
                        if _is_firefly_mcp_schema_read(raw_name, raw_args):
                            return
                        call_id = str(update.get("toolCallId") or "")
                        tool_name, tool_args, is_firefly = _unwrap_acp_tool_event(update, mcp_server.tool_names)
                        if not is_firefly:
                            tool_name, tool_args, skip_native = _normalize_native_tool_event(tool_name, tool_args)
                            if skip_native:
                                return
                        status = str(update.get("status") or "").lower()
                        if not call_id or not tool_name:
                            return
                        if call_id not in seen_tools:
                            seen_tools[call_id] = {
                                "name": tool_name,
                                "args": tool_args,
                                "is_firefly": is_firefly,
                                "completed": False,
                            }
                            step_thought = "".join(step_thought_parts)
                            step_thought_parts.clear()
                            step_text_parts.clear()
                            ai_call = AIMessage(
                                content="",
                                id=current_turn_id(),
                                additional_kwargs={"reasoning_content": step_thought} if step_thought else {},
                                tool_calls=[{"id": call_id, "name": tool_name, "args": tool_args}],
                            )
                            step_counter[0] += 1
                            recorded_messages.append(ai_call)
                            if want_updates:
                                event_queue.put(("updates", {"model": {"messages": [ai_call]}}))
                        if status in ("completed", "failed", "error") and not seen_tools[call_id]["completed"]:
                            seen_tools[call_id]["completed"] = True
                            record = mcp_server.pop_record(tool_name) if is_firefly else None
                            if record is not None:
                                tool_msg = ToolMessage(
                                    tool_call_id=call_id,
                                    name=tool_name,
                                    content=record["content"],
                                    status=record["status"],
                                    artifact=record["artifact"],
                                )
                            else:
                                raw_out = update.get("rawOutput") or update.get("content") or ""
                                out_text = (
                                    raw_out if isinstance(raw_out, str)
                                    else json.dumps(raw_out, ensure_ascii=False, default=str)
                                )
                                tool_msg = ToolMessage(
                                    tool_call_id=call_id,
                                    name=tool_name,
                                    content=out_text,
                                    status="error" if status in ("failed", "error") else "success",
                                )
                            recorded_messages.append(tool_msg)
                            if want_updates:
                                event_queue.put(("updates", {"tools": {"messages": [tool_msg]}}))

                request_kwargs: dict[str, Any] = {
                    "timeout": self.model.timeout,
                    "on_update": on_update,
                    "on_permission": lambda params: self._permission_decision(params, mcp_server.tool_names),
                    "session_id": session_id,
                }
                if isinstance(client, _BASE_ACP_CLIENT_CLASS) and mcp_server._return_direct_tools:
                    request_kwargs["abort_event"] = direct_return_event
                result = client.request(
                    "session/prompt",
                    {"sessionId": session_id, "prompt": prompt_blocks},
                    **request_kwargs,
                )
                healthy = not direct_return_event.is_set() or result.get("stopReason") == "cancelled"

                # Flush any FireFlyCCW MCP tool records that weren't paired with an ACP tool_call_update.
                for leftover in mcp_server.drain_unconsumed_records():
                    call_id = f"mcp-{uuid4().hex[:10]}"
                    ai_call = AIMessage(
                        content="",
                        id=f"call-{call_id}",
                        tool_calls=[{"id": call_id, "name": leftover["name"], "args": leftover["args"]}],
                    )
                    tool_msg = ToolMessage(
                        tool_call_id=call_id,
                        name=leftover["name"],
                        content=leftover["content"],
                        status=leftover["status"],
                        artifact=leftover["artifact"],
                    )
                    recorded_messages.extend((ai_call, tool_msg))
                    if want_updates:
                        event_queue.put(("updates", {"model": {"messages": [ai_call]}}))
                        event_queue.put(("updates", {"tools": {"messages": [tool_msg]}}))

                usage = _extract_usage_dict(result.get("usage"))
                _emit_usage(self.on_usage, usage, model_name=self.model.model_name)

                reply_chars = sum(len(part) for part in step_text_parts)
                if healthy and session_id and self.persist_session:
                    next_turns = prior_turns + 1
                    next_chars = prior_chars + turn_chars + reply_chars
                    self._save_session_id(
                        session_id,
                        system_hash,
                        turns=next_turns,
                        approx_chars=next_chars,
                    )
                    still_reusable = not (
                        (self.session_max_turns is not None and next_turns >= self.session_max_turns)
                        or (self.session_max_chars is not None and next_chars >= self.session_max_chars)
                    )
                    if still_reusable and hasattr(client, "record_session_state"):
                        client.record_session_state(
                            session_id,
                            model=self.model.model_name,
                            mcp_url=mcp_url,
                            tool_sig=tool_sig,
                            readonly_mode=readonly_mode,
                        )
                    elif hasattr(client, "forget_session"):
                        client.forget_session(session_id)

                if direct_return_box:
                    direct = direct_return_box[0]
                    if not (
                        recorded_messages
                        and isinstance(recorded_messages[-1], ToolMessage)
                        and recorded_messages[-1].name == direct["name"]
                    ):
                        call_id = f"direct-{uuid4().hex[:10]}"
                        tool_msg = ToolMessage(
                            tool_call_id=call_id,
                            name=direct["name"],
                            content=direct["content"],
                            status=direct["status"],
                            artifact=direct["artifact"],
                        )
                        recorded_messages.append(tool_msg)
                        if want_updates:
                            event_queue.put(("updates", {"tools": {"messages": [tool_msg]}}))
                    self._last_state = _AcpStateSnapshot(
                        values={"messages": list(recorded_messages)},
                        next=(),
                        interrupts=(),
                    )
                else:
                    final_text = "".join(step_text_parts)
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
                    self._last_state = _AcpStateSnapshot(values=values, next=(), interrupts=())
                    if want_updates:
                        event_queue.put(("updates", {"model": {"messages": [final_ai]}}))
            except BaseException as exc:  # noqa: BLE001
                event_queue.put(exc)
            finally:
                if not healthy and session_id:
                    if client is not None and hasattr(client, "forget_session"):
                        client.forget_session(session_id)
                    if self._is_rolling_session():
                        self._clear_saved_session()
                _ACP_CLIENT_POOL.release(client, pooled=pooled, healthy=healthy)
                mcp_server.stop()
                event_queue.put(None)

        thread = threading.Thread(target=run_acp, name="firefly-acp-turn", daemon=True)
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
