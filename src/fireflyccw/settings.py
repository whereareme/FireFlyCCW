"""Local API configuration and non-blocking connection checks."""

import asyncio
import copy
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import re
import socket
import ssl
import time
import uuid
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit, urlunsplit

from PySide6.QtCore import QCoreApplication, QObject, QThread, Signal, Slot

from fireflyccw.antigravity_acp import (
    ANTIGRAVITY_DEFAULT_COMMAND,
    ANTIGRAVITY_LOCAL_KEY_MARKER,
    ANTIGRAVITY_PROVIDER,
    AntigravityError,
    antigravity_cli_status,
    fetch_agy_models,
)
from fireflyccw.codex_app_server import (
    CODEX_DEFAULT_COMMAND,
    CODEX_LOCAL_KEY_MARKER,
    CODEX_PROVIDER,
    CodexError,
    codex_cli_status,
    fetch_codex_models,
)
from fireflyccw.runtime import PROJECT_ROOT, make_model
from fireflyccw.image_gen import ImageGenerationError, generate_image_bytes
from fireflyccw.api_profiles import (
    MAX_CONTEXT_WINDOW,
    ApiProfiles,
    DEFAULT_URLS,
    connection_id,
)
from fireflyccw.search_settings import SearchSettings
from fireflyccw.writing import journal_metrics
from fireflyccw.writing.literature_settings import LiteratureSettings
from fireflyccw.writing.literature import (
    LITERATURE_CANCELLED, _metrics_text, _redact, execute_literature_search, literature_error,
)
from fireflyccw.web_search import (
    SEARCH_CANCELLED,
    execute_search,
    fetch_search_quotas,
    search_error,
)

QUOTA_CACHE_TTL = 120
QUOTA_CACHE_MAX_ENTRIES = 64
logger = logging.getLogger(__name__)

def configuration(raw, environ, *, require_model=True):
    """Build a complete request snapshot without mutating active settings."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise ValueError("设置数据无效，请重新打开设置。") from None
    if not isinstance(data, dict):
        raise ValueError("设置数据无效。")
    fields = ("provider", "base_url", "api_key", "model", "system_role")
    if any(not isinstance(data.get(name, ""), str) for name in fields):
        raise ValueError("设置字段必须为文本。")
    data = {name: data.get(name, "").strip() for name in fields}
    if any(len(value) > 8192 or any(ord(c) < 32 for c in value) for value in data.values()):
        raise ValueError("设置字段过长或包含无效控制字符。")
    provider = data["provider"]
    if provider not in DEFAULT_URLS:
        raise ValueError("请选择 OpenAI 兼容接口、Anthropic 接口、Antigravity（本机 CLI）或 Codex（本机 CLI）。")
    if provider == ANTIGRAVITY_PROVIDER:
        base = data["base_url"] or ANTIGRAVITY_DEFAULT_COMMAND
        if require_model and not data["model"]:
            raise ValueError("请先选择模型。")
        return {
            "FIREFLY_PROVIDER": provider,
            "FIREFLY_MODEL": data["model"],
            "ANTIGRAVITY_BASE_URL": base,
            "ANTIGRAVITY_API_KEY": ANTIGRAVITY_LOCAL_KEY_MARKER,
            "FIREFLY_OPENAI_SYSTEM_ROLE": "system",
        }
    if provider == CODEX_PROVIDER:
        base = data["base_url"] or CODEX_DEFAULT_COMMAND
        if require_model and not data["model"]:
            raise ValueError("请先选择模型。")
        return {
            "FIREFLY_PROVIDER": provider,
            "FIREFLY_MODEL": data["model"],
            "CODEX_BASE_URL": base,
            "CODEX_API_KEY": CODEX_LOCAL_KEY_MARKER,
            "FIREFLY_OPENAI_SYSTEM_ROLE": "system",
        }
    base = data["base_url"] or DEFAULT_URLS[provider]
    try:
        parts = urlsplit(base)
        valid = (parts.scheme in {"https", "http"} and parts.hostname
                 and not parts.username and not parts.password
                 and not parts.query and not parts.fragment)
        parts.port
    except ValueError:
        valid = False
    if not valid or any(c.isspace() for c in base):
        raise ValueError("接口地址需为 http(s) URL，不要包含密钥、查询参数或 # 片段。")
    path = parts.path.rstrip("/")
    if path.lower().endswith((
        "/chat/completions", "/responses", "/messages", "/models",
        "/images/generations", "/images/edits", "/completions", "/embeddings",
    )):
        raise ValueError("请填写 API 基础地址，不要包含 /chat/completions、/messages 等操作路径。")
    if provider == "openai" and not path:
        path = "/v1"
    if provider == "anthropic" and path.lower().endswith("/v1"):
        path = path[:-3]
    base = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
    prefix = provider.upper()
    key = data["api_key"] or environ.get(f"{prefix}_API_KEY", "").strip()
    if not key:
        raise ValueError("请填写 API 密钥。")
    if require_model and not data["model"]:
        raise ValueError("请先选择模型。")
    role = data["system_role"] or "system"
    if role not in {"system", "developer"}:
        raise ValueError("指令角色需为 system 或 developer。")
    values = {
        "FIREFLY_PROVIDER": provider,
        "FIREFLY_MODEL": data["model"],
        f"{prefix}_BASE_URL": base,
        f"{prefix}_API_KEY": key,
        "FIREFLY_OPENAI_SYSTEM_ROLE": role,
    }
    return values


def _iter_error_chain(error):
    """Visit explicit causes before implicit contexts, including shared or cyclic chains."""
    pending = [error]
    seen = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.append(getattr(current, "__context__", None))
        pending.append(getattr(current, "__cause__", None))


def _error_detail_candidates(error):
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        nested = body.get("error")
        if isinstance(nested, dict):
            yield nested.get("message")
        yield body.get("message")
    yield getattr(error, "message", None)
    yield str(error)


def _extract_error_detail(error) -> str:
    fallback = ""
    for item in _iter_error_chain(error):
        for value in _error_detail_candidates(item):
            if not isinstance(value, str):
                continue
            detail = re.sub(r"\s+", " ", value).strip()
            if not detail or re.search(r"(?i)<[!/?a-z]|\btraceback\b", detail):
                continue
            if detail.lower().rstrip(".") in ("connection error", "request timed out"):
                fallback = fallback or detail
                continue
            detail = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", detail)
            detail = re.sub(r"(?i)\b(api[_-]?key|key|token)['\"]?\s*[:=]\s*\S+", r"\1=[redacted]", detail)
            detail = re.sub(r"(?i)\bsk-[A-Za-z0-9_-]+", "sk-[redacted]", detail)
            detail = re.sub(r"(?i)\b[a-z][a-z0-9+.-]*://\S+", "[url redacted]", detail)
            return detail[:137] + "..." if len(detail) > 140 else detail
    return fallback


sanitize_error_detail = _extract_error_detail


def is_tool_call_json_error(error) -> bool:
    detail = _extract_error_detail(error).lower()
    text = str(error).lower()
    status = getattr(error, "status_code", None)
    response = getattr(error, "response", None)
    if status is None:
        status = getattr(response, "status_code", None)
    if status is not None and status not in (400, 500, 502, 503):
        return False
    haystacks = (detail, text)
    if any(
        phrase in value
        for value in haystacks
        for phrase in (
            "工具调用参数不是有效 json",
            "工具调用参数不是有效json",
            "invalid function arguments",
            "failed to parse tool",
        )
    ):
        return True
    return any(
        "tool" in value and "json" in value
        and any(word in value for word in ("invalid", "malformed", "parse", "decode", "有效", "格式"))
        for value in haystacks
    )

def _http_status_code(error) -> int | None:
    status = getattr(error, "status_code", None)
    if status is None:
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _redirect_downgraded_post_info(error) -> tuple[bool, bool, str]:
    """Detect 301/302/303 redirects that converted a POST request into GET (causing HTTP 405)."""
    response = getattr(error, "response", None)
    if response is None:
        return False, False, ""
    final_request = getattr(response, "request", None)
    final_method = str(getattr(final_request, "method", "") or "").upper()
    if final_method != "GET":
        return False, False, ""
    history = getattr(response, "history", None) or ()
    post_origin_url = ""
    for item in history:
        item_status = getattr(item, "status_code", None)
        item_req = getattr(item, "request", None)
        item_method = str(getattr(item_req, "method", "") or "").upper()
        if item_status in (301, 302, 303) and item_method == "POST":
            post_origin_url = str(getattr(item_req, "url", "") or "")
            break
    if not post_origin_url:
        return False, False, ""
    final_url = str(getattr(final_request, "url", "") or getattr(response, "url", "") or "")
    same_host_https = False
    try:
        orig = urlsplit(post_origin_url)
        dest = urlsplit(final_url)
        same_host_https = (
            orig.scheme.lower() == "http"
            and dest.scheme.lower() == "https"
            and bool(orig.hostname)
            and (orig.hostname or "").lower() == (dest.hostname or "").lower()
            and dest.port in (None, 443)
        )
    except ValueError:
        same_host_https = False
    return True, same_host_https, final_url


def _same_host_https_base_url(base_url: str, redirected_url: str) -> str | None:
    try:
        base = urlsplit(base_url)
        dest = urlsplit(redirected_url)
    except ValueError:
        return None
    if (
        base.scheme.lower() != "http"
        or dest.scheme.lower() != "https"
        or not base.hostname
        or (base.hostname or "").lower() != (dest.hostname or "").lower()
        or dest.port not in (None, 443)
    ):
        return None
    netloc = dest.netloc or base.hostname
    return urlunsplit(("https", netloc, base.path.rstrip("/"), "", ""))


def _v1_fallback_base_url(provider: str, base_url: str) -> str | None:
    if provider != "openai":
        return None
    try:
        parts = urlsplit(base_url)
    except ValueError:
        return None
    path = parts.path.rstrip("/")
    if not path or re.search(r"/v\d+(?:beta\d*)?$", path, re.I):
        return None
    return urlunsplit((parts.scheme, parts.netloc, f"{path}/v1", "", ""))


def _connection_issue(error):
    name = type(error).__name__
    text = str(error).lower()
    if isinstance(error, ssl.SSLError) or any(
        phrase in text for phrase in ("ssl", "tls", "certificate", "cert verify")
    ):
        return "tls"
    if isinstance(error, socket.gaierror) or any(
        phrase in text for phrase in (
            "getaddrinfo failed", "name or service not known", "nodename nor servname",
            "temporary failure in name resolution", "no such host is known",
        )
    ):
        return "dns"
    if isinstance(error, ConnectionRefusedError) or "connection refused" in text:
        return "refused"
    if isinstance(error, TimeoutError) or "Timeout" in name:
        return "connect_timeout" if "Connect" in name or "Pool" in name else "timeout"
    if (
        isinstance(error, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError))
        or name in {
            "APIConnectionError", "OpenAIConnectionError", "OpenAIStreamServerError",
            "OpenAIResponsesServerError", "RemoteProtocolError", "ReadError", "WriteError",
        }
        or any(phrase in text for phrase in (
            "reset by peer", "socket closed", "connection closed", "unexpected eof",
            "remoteprotocolerror", "incomplete chunked read", "server disconnected",
            "peer closed connection",
        ))
    ):
        return "interrupted"
    return None


def is_transient_connection_error(error) -> bool:
    """Require evidence of a disconnect and let permanent causes veto a retry."""
    interrupted = False
    for item in _iter_error_chain(error):
        name = type(item).__name__
        status = _http_status_code(item)
        if status is not None and 400 <= status < 500:
            return False
        if name == "GraphRecursionError" or (
            isinstance(item, ValueError) and name != "OpenAIResponsesServerError"
        ):
            return False
        issue = _connection_issue(item)
        if issue and issue != "interrupted":
            return False
        # A bare SDK APIError can contain arbitrary provider text, not a transport failure.
        if issue == "interrupted" and name != "APIError":
            interrupted = True
    return interrupted


def connection_error(error, *, model="", mode=""):
    # Never display provider error bodies: they can echo credentials or prompts.
    logger.debug("Provider error detail: %s", _extract_error_detail(error))
    chain = tuple(_iter_error_chain(error))
    antigravity_error = next((item for item in chain if isinstance(item, AntigravityError)), None)
    if antigravity_error is not None:
        return str(antigravity_error)
    codex_error = next((item for item in chain if isinstance(item, CodexError)), None)
    if codex_error is not None:
        return str(codex_error)
    if any(type(item).__name__ == "GraphRecursionError" for item in chain):
        return (
            "本轮任务执行的工具步骤达到上限，已自动中止。"
            "你可以让助手先总结目前查到的内容，或将问题拆小后继续。"
        )
    error = next((item for item in chain if (_http_status_code(item) or 0) >= 400), error)
    status = _http_status_code(error)
    response = getattr(error, "response", None)
    if status in (400, 404):
        bodies = [getattr(error, "body", None)]
        if response is not None:
            try:
                bodies.append(response.json())
            except Exception:
                pass  # An unreadable/non-JSON response must still get a safe error message.
        keywords = (
            "模型不存在", "未启用", "模型不可用", "unknown model", "model_not_found",
            "model not found", "does not exist", "not enabled", "invalid model",
        )
        for body in bodies:
            if isinstance(body, (str, bytes)):
                try:
                    body = json.loads(body)
                except ValueError:
                    continue
            if not isinstance(body, dict):
                continue
            for detail in (body, body.get("error")):
                if not isinstance(detail, dict):
                    continue
                if any(
                    keyword in value.lower()
                    for field in ("message", "code", "type")
                    if isinstance(value := detail.get(field), str)
                    for keyword in keywords
                ):
                    mode_name = {"chat": "聊天模式", "writing": "写作模式", "code": "编程模式"}.get(mode, "")
                    model_name = f"「{model}」" if model else ""
                    return (
                        f"{mode_name}所选模型{model_name}不存在或未启用（HTTP {status}）。"
                        "请点击右下角模型选择器，刷新列表并切换可用模型。"
                    )
    if status in (401, 403):
        return f"认证失败（HTTP {status}），请检查密钥和模型权限。"
    if status == 404:
        return "接口或模型不存在（HTTP 404），请检查基础地址与模型 ID。"
    if status == 405:
        downgraded, same_host_https, _ = _redirect_downgraded_post_info(error)
        if same_host_https:
            return (
                "接口发生重定向导致请求方法不被允许（HTTP 405）：http:// 自动跳转为 https:// 时 "
                "POST 被转成了 GET。请将 API 地址改为 https:// 开头后重试。"
            )
        if downgraded:
            return (
                "接口发生重定向导致请求方法不被允许（HTTP 405）：地址跳转把 POST 转成了 GET，"
                "请填写跳转后的真实 API 基础地址（注意 https:// 与 /v1 路径）。"
            )
        return (
            "接口不支持当前请求方式（HTTP 405），请检查：① API 基础地址是否正确"
            "（如使用 https://、是否缺少或多了 /v1、未填成网页控制台地址）；"
            "② 接口协议是否选对（OpenAI 兼容 / Anthropic）。"
        )
    if status == 429:
        return "接口限流或额度不足（HTTP 429），请稍后重试或检查账户额度。"
    if is_tool_call_json_error(error):
        return "模型生成的工具调用参数不是有效 JSON，本轮已中断。请点击重试，或简化单次请求内容。"
    if status == 400:
        return "接口拒绝请求（HTTP 400），请检查模型 ID、指令角色，以及当前模型或网关是否支持所发送的图片 / PDF。"
    # A stream can disconnect after the server already returned HTTP 200.
    if status and not 200 <= status < 300:
        return f"接口请求失败（HTTP {status}），请检查服务状态。"
    error_type = type(error).__name__
    issues = {_connection_issue(item) for item in chain}
    if "tls" in issues:
        return f"安全连接验证失败（{error_type}），请检查接口证书或网络代理配置。"
    if "dns" in issues:
        return f"域名解析失败（{error_type}），请检查接口地址与网络连接。"
    if "refused" in issues:
        return f"目标服务拒绝连接（{error_type}），请检查接口地址与服务状态。"
    if "connect_timeout" in issues:
        return "连接超时，请检查地址与网络后重试。"
    if "timeout" in issues:
        return "等待模型响应超时（深度思考或单次大文件输出耗时较长），请重试、拆分任务，或切换更快的模型。"
    if "interrupted" in issues:
        return f"上游连接中断（{error_type}），请检查网络或重试。"
    return f"请求未完成（{error_type}），请检查网络和接口配置。"



class SettingsWorker(QThread):
    deadlines = {"models": 15, "test": 45, "search_test": 20, "literature_test": 20, "easyscholar_test": 15}
    profile_free = {"search_test", "literature_test", "easyscholar_test"}

    def __init__(self, operation, values, parent):
        super().__init__(parent)
        self.operation, self.values = operation, values
        self.result = None
        self.loop = None
        self.task = None
        self.search_cancelled = Event()

    def run(self):
        if self.operation not in self.profile_free:
            asyncio.run(self.perform())
            return
        # urllib cannot interrupt an active socket; don't block cancellation on executor shutdown.
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self.perform())
        finally:
            loop.close()

    def cancel(self):
        self.search_cancelled.set()
        self.requestInterruption()
        loop, task = self.loop, self.task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # The request has already completed and closed its loop.

    async def perform(self):
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        try:
            if self.isInterruptionRequested() or self.search_cancelled.is_set():
                raise asyncio.CancelledError
            is_draw = self.operation == "test" and self.values.get("FIREFLY_TEST_MODE") == "image"
            self.result = await asyncio.wait_for(self.execute(), 160 if is_draw else self.deadlines[self.operation])
        except asyncio.CancelledError:
            self.result = {"ok": False, "cancelled": True, "message": "已取消请求，可以继续操作。"}
        except Exception as error:
            self.result = {
                "ok": False,
                "message": (
                    self.easyscholar_error(error) if self.operation == "easyscholar_test"
                    else str(error) if isinstance(error, ImageGenerationError)
                    else literature_error(error) if self.operation == "literature_test"
                    else search_error(error) if self.operation == "search_test"
                    else connection_error(error, model=self.values.get("FIREFLY_MODEL", ""))
                ),
            }
        finally:
            self.search_cancelled.set()
            self.task = None
            self.loop = None
        self.result["operation"] = self.operation
        if self.operation == "search_test":
            self.result.setdefault("provider", None)
            self.result.setdefault("attempts", [])
        elif self.operation == "literature_test":
            self.result.setdefault("source", None)
            self.result.setdefault("attempts", [])
        elif self.operation == "easyscholar_test":
            self.result["message"] = _redact(self.result["message"], self.values["config"])

    @staticmethod
    def easyscholar_error(error):
        if isinstance(error, journal_metrics.EasyScholarError):
            return str(error)
        if isinstance(error, TimeoutError):
            return "EasyScholar 连接超时，请稍后重试。"
        return "EasyScholar 连接失败，请检查网络和密钥后重试。"

    async def execute(self):
        if self.operation == "easyscholar_test":
            secret = self.values["config"]["easyscholar"]["secret_key"]
            metrics = await asyncio.to_thread(journal_metrics.query_easyscholar, "Nature", secret, timeout=12)
            summary = _metrics_text(metrics) or "未返回期刊指标"
            return {"ok": True, "message": f"EasyScholar 连接正常：Nature -> {summary}"}
        if self.operation == "literature_test":
            token = LITERATURE_CANCELLED.set(self.search_cancelled)
            try:
                result = await asyncio.to_thread(
                    execute_literature_search, self.values["query"], config=self.values["config"],
                )
            finally:
                LITERATURE_CANCELLED.reset(token)
            return {key: result[key] for key in ("ok", "source", "message", "attempts")}
        if self.operation == "search_test":
            token = SEARCH_CANCELLED.set(self.search_cancelled)
            try:
                result = await asyncio.to_thread(
                    execute_search, self.values["query"], config=self.values["config"],
                )
            finally:
                SEARCH_CANCELLED.reset(token)
            return {key: result[key] for key in ("ok", "provider", "message", "attempts")}
        if self.operation == "models":
            models = await self.fetch_models()
            return {"ok": True, "models": models, "message": (
                f"已获取 {len(models)} 个模型，点击列表中的模型即可选择。"
                if models else "接口没有返回模型，可手动填写模型 ID。"
            )}
        if self.values.get("FIREFLY_TEST_MODE") == "image":
            await asyncio.to_thread(
                generate_image_bytes,
                "A minimal glowing mint star icon on a dark background",
                settings=self.values,
                size="1024x1024",
                timeout=150,
                retries=0,
            )
            return {"ok": True, "message": f"生图连接成功，已收到模型返回图像：{self.values['FIREFLY_MODEL']}。"}
        from langchain_core.messages import HumanMessage, SystemMessage

        test_messages = [
            SystemMessage(content="你正在执行连接测试，请简短回答。"),
            HumanMessage(content="仅回复：连接成功"),
        ]

        async def _probe(values):
            model = make_model("chat", settings=values, timeout=30, max_retries=0)
            answer = await model.ainvoke(test_messages)
            if not answer.content:
                raise ValueError("Empty response")
            return answer

        try:
            await _probe(self.values)
        except Exception as error:
            if _http_status_code(error) != 405:
                raise
            provider = self.values.get("FIREFLY_PROVIDER", "openai")
            base_key = f"{provider.upper()}_BASE_URL"
            current_base = self.values.get(base_key, "")
            _, same_host_https, redirected_url = _redirect_downgraded_post_info(error)
            retry_candidates = []
            if same_host_https:
                upgraded = _same_host_https_base_url(current_base, redirected_url)
                if upgraded and upgraded != current_base:
                    retry_candidates.append((
                        upgraded,
                        f"连接成功（原 http:// 地址发生重定向，已自动升级为 {upgraded}，请点击保存）：{self.values['FIREFLY_MODEL']}。",
                    ))
            else:
                v1_base = _v1_fallback_base_url(provider, current_base)
                if v1_base and v1_base != current_base:
                    retry_candidates.append((
                        v1_base,
                        f"连接成功（已自动补全地址为 {v1_base}，请点击保存）：{self.values['FIREFLY_MODEL']}。",
                    ))
            for candidate_base, success_message in retry_candidates:
                retry_values = {**self.values, base_key: candidate_base}
                try:
                    await _probe(retry_values)
                except Exception:
                    continue
                return {
                    "ok": True,
                    "suggested_base_url": candidate_base,
                    "message": success_message,
                }
            raise
        return {"ok": True, "message": f"连接成功，已收到模型回复：{self.values['FIREFLY_MODEL']}。"}

    async def fetch_models(self):
        def model_record(model):
            if isinstance(model, str):
                return {"id": model, "context_window": None, "context_source": "unknown"}
            values = model if isinstance(model, dict) else model.model_dump()
            get = values.get
            modalities = get("input_modalities")
            if not isinstance(modalities, (list, tuple)):
                arch = get("architecture")
                if isinstance(arch, dict):
                    modalities = arch.get("input_modalities")
                elif arch is not None:
                    modalities = getattr(arch, "input_modalities", None)
            if not isinstance(modalities, (list, tuple)):
                modalities = get("modalities")
                if isinstance(modalities, dict):
                    modalities = modalities.get("input")
            supports_vision = None
            if isinstance(modalities, (list, tuple)) and any(
                isinstance(item, str) and item.strip() for item in modalities
            ):
                lower_mods = {
                    item.strip().lower()
                    for item in modalities
                    if isinstance(item, str) and item.strip()
                }
                if lower_mods:
                    supports_vision = bool(
                        lower_mods & {"image", "vision", "multimodal"}
                    )
            else:
                caps = get("capabilities")
                if isinstance(caps, dict) and isinstance(caps.get("vision"), bool):
                    supports_vision = caps["vision"]
                elif isinstance(get("vision"), bool):
                    supports_vision = get("vision")
            context = next(
                (
                    get(name)
                    for name in (
                        "context_window", "context_length", "max_context_tokens",
                        "max_input_tokens", "input_token_limit",
                    )
                    if get(name) is not None
                ),
                None,
            )
            if context is None:
                top = get("top_provider")
                if isinstance(top, dict):
                    context = top.get("context_length") or top.get("max_input_tokens")
                elif top is not None:
                    context = getattr(top, "context_length", None) or getattr(top, "max_input_tokens", None)
            try:
                if isinstance(context, bool) or isinstance(context, float) and not context.is_integer():
                    context = None
                context = int(context) if context is not None else None
            except (TypeError, ValueError):
                context = None
            if context is not None and not 1 <= context <= MAX_CONTEXT_WINDOW:
                context = None
            model_id = get("id")
            architecture = get("architecture")
            outputs = get("output_modalities")
            if not outputs and isinstance(architecture, dict):
                outputs = architecture.get("output_modalities")
            if isinstance(outputs, list):
                outputs = [item.get("type") if isinstance(item, dict) else item for item in outputs]
            return ApiProfiles.normalize_model({
                "id": model_id,
                "output_modalities": outputs,
                "image_source": get("image_source"),
                "context_window": context,
                "context_source": "api" if context else "unknown",
                "supports_vision": supports_vision,
            })

        provider = self.values["FIREFLY_PROVIDER"]
        if provider == ANTIGRAVITY_PROVIDER:
            return await asyncio.to_thread(
                fetch_agy_models,
                self.values.get("ANTIGRAVITY_BASE_URL", ANTIGRAVITY_DEFAULT_COMMAND),
            )
        if provider == CODEX_PROVIDER:
            return await asyncio.to_thread(
                fetch_codex_models,
                self.values.get("CODEX_BASE_URL", CODEX_DEFAULT_COMMAND),
            )
        if provider == "openai":
            from openai import AsyncOpenAI

            async with AsyncOpenAI(api_key=self.values["OPENAI_API_KEY"],
                        base_url=self.values["OPENAI_BASE_URL"],
                        timeout=15, max_retries=0) as client:
                page = await client.models.list()
                models = [model_record(model) async for model in page]
                return sorted(
                    {item["id"]: item for item in models}.values(),
                    key=lambda item: item["id"].lower(),
                )
        from anthropic import AsyncAnthropic

        async with AsyncAnthropic(api_key=self.values["ANTHROPIC_API_KEY"],
                       base_url=self.values["ANTHROPIC_BASE_URL"],
                       timeout=15, max_retries=0) as client:
            # Iterate pages so models beyond the first page remain selectable.
            page = await client.models.list()
            models = [model_record(model) async for model in page]
            return sorted(
                {item["id"]: item for item in models}.values(),
                key=lambda item: item["id"].lower(),
            )


class SearchQuotaWorker(QThread):
    deadline = 15

    def __init__(self, config, providers, parent=None):
        super().__init__(parent)
        self.config = config
        self.providers = tuple(providers)
        self.result = {}
        self.loop = None
        self.task = None

    def run(self):
        # A cancelled urllib socket finishes in the background without delaying the UI.
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self.perform())
        finally:
            self.config = None
            loop.close()

    async def perform(self):
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        try:
            if self.isInterruptionRequested():
                raise asyncio.CancelledError
            self.result = await asyncio.wait_for(
                asyncio.to_thread(fetch_search_quotas, self.config, providers=self.providers),
                self.deadline,
            )
        except asyncio.CancelledError:
            pass
        except Exception:
            self.result = {
                provider: {
                    "ok": False, "provider": provider, "status": "error", "summary": "",
                    "message": "额度查询超时或未完成，请稍后再试。",
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                } for provider in self.providers
            }
        finally:
            self.loop = None
            self.task = None

    def cancel(self):
        self.requestInterruption()
        loop, task = self.loop, self.task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # The worker already closed its loop.


class SettingsBridge(QObject):
    completed = Signal(str)
    busyChanged = Signal(bool)
    saved = Signal()
    searchQuotaUpdated = Signal(str)

    def __init__(self, parent, *, path=None, environ=None):
        super().__init__(parent)
        env_path = Path(path) if path is not None else PROJECT_ROOT / ".env"
        self.profiles = ApiProfiles(env_path.parent / ".fireflycw" / "api-settings.json", environ)
        self.search_settings = SearchSettings(env_path.parent / ".fireflycw" / "search-settings.json", environ)
        self.literature_settings = LiteratureSettings(env_path.parent / ".fireflycw" / "literature-settings.json", environ)
        self.worker = None
        self.quota_worker = None
        self._workers = set()
        self._shutting_down = False
        self.quota_cache = {}
        self.quota_seq = 0
        # Unsaved form catalogs can be reused on save, but never cross connections.
        self.catalog = {}

    def current_snapshot(self):
        return {**self.profiles.snapshot(), "search": self.search_settings.snapshot(),
                "literature": self.literature_settings.snapshot()}

    @Slot(result=str)
    def snapshot(self):
        return json.dumps(self.current_snapshot(), ensure_ascii=False)

    def form_values(self, raw, *, test=False):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            raise ValueError("设置数据无效。") from None
        if not isinstance(data, dict) or not isinstance(data.get("id", ""), str):
            raise ValueError("设置数据无效。")
        profile = self.profiles.profile(data.get("id"))
        if data.get("id") and profile is None:
            raise ValueError("此 API 已不存在，请重新打开设置。")
        # A new profile or a changed protocol must never borrow another API's key.
        existing = profile["values"] if profile else {}
        values = configuration(json.dumps(data), existing, require_model=test)
        return data, values

    def response(self, action):
        if self.worker:
            return json.dumps({"ok": False, "message": "请先取消或等待当前请求完成。"}, ensure_ascii=False)
        try:
            result = action()
        except ValueError as error:
            result = {"ok": False, "message": str(error)}
        except OSError:
            result = {"ok": False, "message": "无法保存本地配置，请检查目录是否可写。"}
        else:
            self.saved.emit()
            result.update(ok=True, settings=self.current_snapshot())
        return json.dumps(result, ensure_ascii=False)

    @staticmethod
    def validate_model(model):
        if not isinstance(model, str) or not model.strip() or len(model) > 8192 or any(ord(c) < 32 for c in model):
            raise ValueError("请输入有效的模型 ID。")
        return model.strip()

    @Slot(str, result=str)
    def saveLiterature(self, raw):
        def action():
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                raise ValueError("文献设置数据无效。") from None
            self.literature_settings.save(payload)
            return {"message": "学术文献检索设置已保存。"}
        return self.response(action)

    @Slot(str, result=str)
    def saveSearch(self, raw):
        def action():
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                raise ValueError("搜索设置数据无效。") from None
            self.search_settings.save(payload)
            return {"message": "联网搜索设置已保存。"}
        return self.response(action)

    @Slot(str, bool)
    def refreshSearchQuota(self, raw="", force=False):
        if self._shutting_down:
            return
        self.cancelSearchQuota()
        try:
            payload = json.loads(raw) if raw else {}
            if not isinstance(payload, dict):
                raise ValueError
            providers = payload.get("providers", ["keenable", "tavily"])
            if not isinstance(providers, list) or any(
                provider not in {"keenable", "tavily"} for provider in providers
            ):
                raise ValueError
            providers = tuple(dict.fromkeys(providers))
            config = self.search_settings.effective_config(overrides=payload)
        except (TypeError, ValueError):
            self.searchQuotaUpdated.emit(json.dumps({
                "providers": {}, "message": "搜索设置数据无效。",
            }, ensure_ascii=False))
            return

        sequence = self.quota_seq

        results, pending = {}, []
        now = time.monotonic()
        self._prune_quota_cache(now)
        for provider in providers:
            values = config[provider]
            api_key = values["api_key"]
            if not api_key:
                results[provider] = {
                    "ok": False, "provider": provider, "status": "unconfigured",
                    "summary": "未配置密钥", "message": "", "fetched_at": "",
                }
                continue
            cache_key = (
                provider,
                hashlib.sha256(api_key.encode("utf-8")).hexdigest(),
                values.get("mode", "") if provider == "keenable" else "",
            )
            cached = self.quota_cache.get(cache_key)
            if not force and cached and now - cached[0] < QUOTA_CACHE_TTL:
                results[provider] = copy.deepcopy(cached[1])
            else:
                pending.append((provider, cache_key))

        if not pending:
            self.searchQuotaUpdated.emit(json.dumps({"providers": results}, ensure_ascii=False))
            return

        self.quota_worker = SearchQuotaWorker(
            copy.deepcopy(config), [provider for provider, _ in pending], self,
        )
        self.quota_worker.sequence = sequence
        self.quota_worker.pending = pending
        self.quota_worker.immediate = results
        self.quota_worker.finished.connect(self.finishSearchQuota)
        self._workers.add(self.quota_worker)
        self.quota_worker.start()

    def _prune_quota_cache(self, now: float | None = None):
        now = time.monotonic() if now is None else now
        for key in [
            key for key, (stamp, _value) in self.quota_cache.items()
            if now - stamp >= QUOTA_CACHE_TTL
        ]:
            self.quota_cache.pop(key, None)
        excess = len(self.quota_cache) - QUOTA_CACHE_MAX_ENTRIES
        if excess > 0:
            for key, _entry in sorted(self.quota_cache.items(), key=lambda item: item[1][0])[:excess]:
                self.quota_cache.pop(key, None)

    @Slot()
    def cancelSearchQuota(self):
        self.quota_seq += 1
        if self.quota_worker is not None:
            self.quota_worker.cancel()
            self.quota_worker = None

    @Slot()
    def finishSearchQuota(self):
        worker = self.sender()
        if worker is None:
            return
        if self._shutting_down:
            self._workers.discard(worker)
            worker.deleteLater()
            return
        if worker.sequence != self.quota_seq:
            self._workers.discard(worker)
            worker.deleteLater()
            return
        results = copy.deepcopy(worker.immediate)
        for provider, cache_key in worker.pending:
            value = worker.result.get(provider, {
                "ok": False, "provider": provider, "status": "error",
                "summary": "", "message": "额度查询未完成。", "fetched_at": "",
            })
            results[provider] = value
            if value.get("ok"):
                self.quota_cache[cache_key] = (time.monotonic(), copy.deepcopy(value))
        self._prune_quota_cache()
        self.quota_worker = None
        self._workers.discard(worker)
        worker.deleteLater()
        self.searchQuotaUpdated.emit(json.dumps({"providers": results}, ensure_ascii=False))

    @Slot(str, result=str)
    def save(self, raw):
        def action():
            form, values = self.form_values(raw)
            name = form.get("name", "")
            if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
                raise ValueError("请填写 1–80 字的 API 名称。")
            data = copy.deepcopy(self.profiles.data)
            profile_id = form.get("id") or uuid.uuid4().hex
            old = self.profiles.profile(profile_id)
            submitted_models = form.get("models", [])
            if not isinstance(submitted_models, list):
                raise ValueError("模型列表无效。")
            submitted_models = ApiProfiles.normalize_catalog(submitted_models)
            catalog = copy.deepcopy(self.catalog.get(connection_id(values)))
            if old and connection_id(old["values"]) == connection_id(values):
                catalog = {
                    "models": ApiProfiles.merge_catalog(old["models"], catalog["models"]) if catalog else old["models"],
                    "fetched_at": catalog["fetched_at"] if catalog else old.get("fetched_at"),
                }
            catalog = catalog or {"models": submitted_models, "fetched_at": None}
            if submitted_models:
                catalog["models"] = submitted_models
            values = {k: v for k, v in values.items() if not k.endswith("_MODEL")}
            profile = {"id": profile_id, "name": name.strip(), "values": values, **catalog}
            if old:
                data["profiles"] = [profile if p["id"] == profile_id else p for p in data["profiles"]]
            else:
                data["profiles"].append(profile)
            selections = form.get("selections")
            if selections is not None:
                if not isinstance(selections, dict):
                    raise ValueError("聊天/写作/编程/生图/桌面互动模型选择无效。")
                next_selections = {}
                for mode in ("chat", "writing", "code"):
                    if mode == "code" and mode not in selections:
                        if mode in data["selections"]:
                            next_selections[mode] = data["selections"][mode]
                        continue
                    selection = selections.get(mode)
                    if selection is None:
                        next_selections[mode] = None
                        continue
                    selected_id = selection.get("profile_id") or profile_id
                    if not any(p["id"] == selected_id for p in data["profiles"]):
                        raise ValueError("选中的 API 已不存在。")
                    next_selections[mode] = {
                        "profile_id": selected_id,
                        "model": self.validate_model(selection.get("model")),
                    }
                if "image" in selections:
                    image_sel = selections.get("image")
                    if image_sel is not None:
                        selected_id = image_sel.get("profile_id") or profile_id
                        if not any(p["id"] == selected_id for p in data["profiles"]):
                            raise ValueError("选中的 API 已不存在。")
                        next_selections["image"] = {
                            "profile_id": selected_id,
                            "model": self.validate_model(image_sel.get("model")),
                        }
                elif (existing_img := data["selections"].get("image")) is not None:
                    if any(p["id"] == existing_img["profile_id"] for p in data["profiles"]):
                        next_selections["image"] = existing_img
                if "companion" in selections:
                    companion_sel = selections.get("companion")
                    if companion_sel is not None:
                        selected_id = companion_sel.get("profile_id") or profile_id
                        if not any(p["id"] == selected_id for p in data["profiles"]):
                            raise ValueError("选中的 API 已不存在。")
                        next_selections["companion"] = {
                            "profile_id": selected_id,
                            "model": self.validate_model(companion_sel.get("model")),
                        }
                elif (existing_companion := data["selections"].get("companion")) is not None:
                    if any(p["id"] == existing_companion["profile_id"] for p in data["profiles"]):
                        next_selections["companion"] = existing_companion
                if "fallback" in selections:
                    fallback_sel = selections.get("fallback")
                    if fallback_sel is not None:
                        selected_id = fallback_sel.get("profile_id") or profile_id
                        if not any(p["id"] == selected_id for p in data["profiles"]):
                            raise ValueError("选中的 API 已不存在。")
                        next_selections["fallback"] = {
                            "profile_id": selected_id,
                            "model": self.validate_model(fallback_sel.get("model")),
                        }
                elif (existing_fallback := data["selections"].get("fallback")) is not None:
                    if any(p["id"] == existing_fallback["profile_id"] for p in data["profiles"]):
                        next_selections["fallback"] = existing_fallback
                data["selections"] = next_selections
            self.profiles.commit(data)
            return {"message": "API 已保存，模型列表会保留在本机。", "profile_id": profile_id}
        return self.response(action)

    @Slot(str, str, str, result=str)
    def selectModel(self, mode, profile_id, model):
        def action():
            if mode not in {"chat", "writing", "code", "image", "companion", "fallback"}:
                raise ValueError("模式无效。")
            if self.profiles.profile(profile_id) is None:
                raise ValueError("API 已不存在，请重新打开模型列表。")
            data = copy.deepcopy(self.profiles.data)
            data["selections"][mode] = {"profile_id": profile_id, "model": self.validate_model(model)}
            self.profiles.commit(data)
            return {"message": "兜底模型已更新。" if mode == "fallback" else "模型已切换。"}
        return self.response(action)

    @Slot(str, result=str)
    def clearModel(self, mode):
        def action():
            if mode not in {"companion", "fallback"}:
                raise ValueError("只有桌面互动模型或兜底模型支持清除配置。")
            data = copy.deepcopy(self.profiles.data)
            data["selections"].pop(mode, None)
            self.profiles.commit(data)
            return {
                "message": "已关闭兜底模型。" if mode == "fallback" else "桌面互动模型已恢复跟随对话模型。",
            }
        return self.response(action)

    @Slot(str, result=str)
    def deleteProfile(self, profile_id):
        def action():
            if self.profiles.profile(profile_id) is None:
                raise ValueError("此 API 已不存在。")
            data = copy.deepcopy(self.profiles.data)
            if any(
                selection and selection["profile_id"] == profile_id
                for selection in data["selections"].values()
            ):
                raise ValueError("当前正在使用此 API，请先切换到其他 API 再删除。")
            data["profiles"] = [p for p in data["profiles"] if p["id"] != profile_id]
            self.profiles.commit(data)
            return {"message": "API 已删除。"}
        return self.response(action)

    @Slot(str, str)
    def request(self, operation, raw):
        if self._shutting_down or self.worker or operation not in SettingsWorker.deadlines:
            return
        try:
            if operation in {"literature_test", "easyscholar_test"}:
                try:
                    form = json.loads(raw)
                except (TypeError, ValueError):
                    raise ValueError("文献设置数据无效。") from None
                if not isinstance(form, dict):
                    raise ValueError("文献设置数据无效。")
                config = self.literature_settings.effective_config(overrides=form)
                if operation == "easyscholar_test" and not config["easyscholar"]["secret_key"]:
                    raise ValueError("请先填写 EasyScholar SecretKey（或设置 EASYSCHOLAR_SECRET_KEY 环境变量）。")
                values = {"config": config, "query": form.get("query", "model predictive control")}
            elif operation == "search_test":
                try:
                    form = json.loads(raw)
                except (TypeError, ValueError):
                    raise ValueError("搜索设置数据无效。") from None
                if not isinstance(form, dict):
                    raise ValueError("搜索设置数据无效。")
                values = {"config": self.search_settings.effective_config(overrides=form)}
                values["query"] = form.get("query", "Python")
            else:
                form, values = self.form_values(raw, test=operation == "test")
                if operation == "test" and form.get("model_mode") == "image":
                    values["FIREFLY_TEST_MODE"] = "image"
        except ValueError as error:
            result = {"ok": False, "operation": operation, "message": str(error)}
            if operation == "search_test":
                result.update(provider=None, attempts=[], settings=self.current_snapshot())
            elif operation == "literature_test":
                result.update(source=None, attempts=[], settings=self.current_snapshot())
            self.completed.emit(json.dumps(result, ensure_ascii=False))
            return
        self.worker = SettingsWorker(operation, values, self)
        self.worker.profile_id = "" if operation in SettingsWorker.profile_free else form.get("id", "")
        self.worker.finished.connect(self.finish)
        self._workers.add(self.worker)
        self.busyChanged.emit(True)
        self.worker.start()

    @Slot()
    def cancelRequest(self):
        if self.worker:
            self.worker.cancel()

    @Slot()
    def finish(self):
        worker = self.sender() or self.worker
        if self._shutting_down or worker is None:
            if worker is not None:
                self._workers.discard(worker)
                try:
                    worker.deleteLater()
                except RuntimeError:
                    pass
            return
        result = worker.result
        result["profile_id"] = worker.profile_id
        if result.get("ok") and worker.operation == "models":
            profile = self.profiles.profile(worker.profile_id)
            live_ids = {item["id"] for item in ApiProfiles.normalize_catalog(result["models"])}
            fetched_at = datetime.now(timezone.utc).isoformat()
            # This cache is connection-scoped; manual overrides belong only to a profile.
            self.catalog[connection_id(worker.values)] = {
                "models": copy.deepcopy(result["models"]), "fetched_at": fetched_at,
            }
            existing = (
                profile["models"]
                if profile and connection_id(profile["values"]) == connection_id(worker.values)
                else []
            )
            catalog = {
                "models": ApiProfiles.merge_catalog(existing, result["models"]),
                "fetched_at": fetched_at,
            }
            result["models"] = catalog["models"]
            if profile and connection_id(profile["values"]) == connection_id(worker.values):
                data = copy.deepcopy(self.profiles.data)
                next(p for p in data["profiles"] if p["id"] == profile["id"]).update(catalog)
                try:
                    self.profiles.commit(data)
                except OSError:
                    result["message"] = "模型已获取，但本地缓存写入失败，请检查目录是否可写。"
                if live_ids:
                    for mode, name in (
                        ("chat", "聊天模式"),
                        ("code", "编程模式"),
                        ("image", "生图模型"),
                        ("companion", "桌面互动"),
                        ("fallback", "兜底模型"),
                    ):
                        selection = data["selections"].get(mode)
                        if (selection and selection["profile_id"] == profile["id"]
                                and selection["model"] not in live_ids):
                            result["message"] += (
                                f" {name}所选模型「{selection['model']}」已失效"
                                "（不在本次返回的模型列表中），请点击右下角模型选择器重新选择可用模型。"
                            )
            else:
                result["message"] += " 保存 API 后，列表会保留到下次启动。"
            result["fetched_at"] = catalog["fetched_at"]
            self.saved.emit()
        result["settings"] = self.current_snapshot()
        self._workers.discard(worker)
        worker.deleteLater()
        self.worker = None
        self.busyChanged.emit(False)
        self.completed.emit(json.dumps(result, ensure_ascii=False))

    @Slot(str, str, result=str)
    def cliStatus(self, provider, command=""):
        def action():
            clean_provider = str(provider or "").strip().lower()
            clean_cmd = str(command or "").strip()
            if clean_provider == ANTIGRAVITY_PROVIDER:
                return antigravity_cli_status(clean_cmd)
            if clean_provider == CODEX_PROVIDER:
                return codex_cli_status(clean_cmd)
            raise ValueError("该接口协议不需要本机 CLI。")
        return self.response(action)

    def shutdown(self, timeout_ms: int = 3000) -> bool:
        self._shutting_down = True
        self.quota_seq += 1
        workers = set(self._workers)
        if self.worker is not None:
            workers.add(self.worker)
        if self.quota_worker is not None:
            workers.add(self.quota_worker)
        for worker in workers:
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        deadline = time.monotonic() + max(0, timeout_ms) / 1000
        running = []
        app = QCoreApplication.instance()
        for worker in workers:
            if isinstance(worker, QThread) and worker.isRunning():
                remaining = max(0, int((deadline - time.monotonic()) * 1000))
                if not worker.wait(remaining):
                    # Reparent running workers so destroying SettingsBridge cannot abort Qt.
                    if app is not None:
                        worker.setParent(app)
                    else:
                        worker.setParent(None)
                    worker.finished.connect(worker.deleteLater)
                    running.append(worker)
        self.worker = None
        self.quota_worker = None
        self._workers = set(running)
        return not running
