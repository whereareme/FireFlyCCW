"""Regression tests for malformed tool-call recovery and Windows shell output."""

import os
import socket
import ssl
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai.chat_models.base import (
    OpenAIConnectionError,
    OpenAIResponsesServerError,
    OpenAIStreamServerError,
    OpenAITimeoutError,
)
from langgraph.errors import GraphRecursionError
from openai import APIConnectionError, APIError

from fireflyccw.coding.shell import _decode_shell_output, run_shell_process
from fireflyccw.conversation.window import RequestWorker
from fireflyccw.runtime import PROMPTS, _DEEP_REASONING_MODEL, make_model
from fireflyccw.settings import (
    _iter_error_chain,
    connection_error,
    is_tool_call_json_error,
    is_transient_connection_error,
    sanitize_error_detail,
)


TOOL_JSON_ERROR = "工具调用参数不是有效 JSON"
TOOL_ERROR_MESSAGE = "模型生成的工具调用参数不是有效 JSON，本轮已中断。请点击重试，或简化单次请求内容。"


def api_error(message, *, body=None, status=None):
    error = APIError(message, httpx.Request("POST", "https://example.invalid/v1"), body=body)
    error.status_code = status
    return error


def wrapped_connection_error(cause=None):
    error = OpenAIConnectionError(request=httpx.Request("POST", "https://example.invalid/v1"))
    error.__cause__ = cause
    return error


class ConnectionChainTests(unittest.TestCase):
    def test_specific_causes_override_generic_connection_wrapper(self):
        for cause, diagnostic in (
            (httpx.ReadTimeout(""), "等待模型响应超时"),
            (httpx.ConnectTimeout(""), "连接超时"),
            (httpx.PoolTimeout(""), "连接超时"),
            (TimeoutError(), "等待模型响应超时"),
            (ssl.SSLError("PRIVATE"), "安全连接验证失败"),
            (socket.gaierror(), "域名解析失败"),
            (httpx.ConnectError("getaddrinfo failed"), "域名解析失败"),
            (ConnectionRefusedError(), "拒绝连接"),
            (httpx.ConnectError("connection refused"), "拒绝连接"),
        ):
            with self.subTest(cause=cause):
                error = wrapped_connection_error(cause)
                self.assertIn(diagnostic, connection_error(error))
                self.assertNotIn("PRIVATE", connection_error(error))
                self.assertFalse(is_transient_connection_error(error))

    def test_stream_drops_and_bare_wrappers_are_transient(self):
        request = httpx.Request("POST", "https://example.invalid/v1")
        stream = OpenAIStreamServerError("PRIVATE", request, body=None)
        stream.__cause__ = api_error("PRIVATE")
        for cause in (
            wrapped_connection_error(), APIConnectionError(request=request), stream,
            OpenAIResponsesServerError("PRIVATE"), httpx.RemoteProtocolError("PRIVATE"),
            httpx.ReadError(""), httpx.WriteError(""), ConnectionResetError(),
            BrokenPipeError(), ConnectionAbortedError(),
            *(RuntimeError(text) for text in (
                "peer closed connection", "incomplete chunked read", "server disconnected",
                "RemoteProtocolError", "unexpected EOF", "reset by peer", "socket closed",
                "connection closed",
            )),
        ):
            for error in (cause, wrapped_connection_error(cause)):
                with self.subTest(cause=cause, error=error):
                    self.assertTrue(is_transient_connection_error(error))
                    message = connection_error(error)
                    self.assertIn("上游连接中断", message)
                    self.assertNotIn("PRIVATE", message)

    def test_successful_http_headers_do_not_mask_a_later_stream_failure(self):
        error = wrapped_connection_error(httpx.ReadError("PRIVATE"))
        error.response = httpx.Response(200)
        self.assertIn("上游连接中断", connection_error(error))
        self.assertTrue(is_transient_connection_error(error))

    def test_timeout_wrapper_retains_connect_phase(self):
        error = OpenAITimeoutError(httpx.Request("POST", "https://example.invalid/v1"))
        self.assertIn("等待模型响应超时", connection_error(error))
        error.__cause__ = httpx.ConnectTimeout("")
        self.assertIn("连接超时", connection_error(error))

    def test_permanent_causes_and_generic_api_errors_are_not_retried(self):
        self.assertFalse(is_transient_connection_error(api_error("socket closed")))
        self.assertFalse(is_transient_connection_error(RuntimeError("unrelated")))
        self.assertFalse(is_transient_connection_error(wrapped_connection_error(ValueError("socket closed"))))
        for cause in (
            GraphRecursionError("PRIVATE"),
            *(api_error("PRIVATE", status=status) for status in (400, 401, 403, 404, 405, 422, 429)),
        ):
            with self.subTest(cause=cause):
                error = wrapped_connection_error(cause)
                self.assertFalse(is_transient_connection_error(error))
                self.assertEqual(connection_error(error), connection_error(cause))

    def test_context_and_cause_are_visited_once_even_with_cycles(self):
        cause = httpx.RemoteProtocolError("server disconnected")
        error = wrapped_connection_error(cause)
        error.__context__ = socket.gaierror()
        cause.__cause__ = error
        self.assertEqual(list(_iter_error_chain(error)), [error, cause, error.__context__])
        self.assertIn("域名解析失败", connection_error(error))
        self.assertFalse(is_transient_connection_error(error))

    def test_detail_falls_back_through_sdk_wrappers_without_leaking_secrets(self):
        inner = APIConnectionError(request=httpx.Request("POST", "https://example.invalid/v1"))
        outer = wrapped_connection_error(inner)
        inner.__cause__ = RuntimeError("")
        inner.__cause__.__context__ = httpx.ReadError(
            "read failed Bearer PRIVATE sk-PRIVATE api_key=PRIVATE https://PRIVATE.invalid/v1"
        )
        detail = sanitize_error_detail(outer)
        self.assertIn("read failed", detail)
        self.assertNotIn("PRIVATE", detail)
        self.assertNotIn("read failed", connection_error(outer))
        for text in ("<body>PRIVATE</body>", "Traceback (most recent call last): PRIVATE"):
            inner.__cause__ = RuntimeError(text)
            self.assertNotIn("PRIVATE", sanitize_error_detail(outer))


class ReasoningModelTests(unittest.TestCase):
    def test_new_model_families_match_only_at_boundaries(self):
        for name in ("gpt-5", "proxy/GPT-6.3", "astra", "v2-sol", "codex-mini", "DeepSeek-R1", "QwQ-32B"):
            self.assertRegex(name, _DEEP_REASONING_MODEL)
        for name in ("gpt-50", "notgpt-6", "astral", "solution", "mycodex", "r10", "qwqish"):
            self.assertNotRegex(name, _DEEP_REASONING_MODEL)

    def test_astra_code_budget_and_openai_timeouts(self):
        settings = {"FIREFLY_MODEL": "gpt-6.3-astra", "OPENAI_API_KEY": "sk-offline-only"}
        code = make_model("code", settings=settings)
        self.assertEqual(code.max_tokens, 32768)
        self.assertEqual(code.request_timeout.read, 600.0)
        self.assertEqual(code.stream_chunk_timeout, 600.0)
        self.assertEqual(code.max_retries, 2)
        self.assertEqual(make_model("chat", settings=settings).request_timeout.read, 600.0)
        small = make_model("code", settings={**settings, "FIREFLY_CONTEXT_WINDOW": "4096"})
        self.assertEqual(small.max_tokens, 1024)
        probe = make_model("chat", settings=settings, timeout=30, max_retries=0, max_tokens=64)
        self.assertEqual(probe.request_timeout, 30)
        self.assertEqual(probe.stream_chunk_timeout, 30)
        self.assertEqual(probe.max_retries, 0)
        self.assertEqual(probe.max_tokens, 64)


class ErrorClassificationTests(unittest.TestCase):
    def test_stream_tool_json_error_has_specific_message_without_network_advice(self):
        error = api_error(TOOL_JSON_ERROR)
        self.assertTrue(is_tool_call_json_error(error))
        message = connection_error(error)
        self.assertIn(TOOL_JSON_ERROR, message)
        self.assertNotIn("请检查网络和接口配置", message)

    def test_http_400_tool_json_error_is_classified_from_response_body(self):
        error = api_error(
            "Bad Request",
            body={"error": {"message": "Failed to parse tool call arguments as valid JSON"}},
            status=400,
        )
        self.assertTrue(is_tool_call_json_error(error))
        self.assertEqual(connection_error(error), TOOL_ERROR_MESSAGE)

    def test_generic_stream_error_maps_to_safe_connection_category(self):
        message = connection_error(api_error("upstream stream reset by peer"))
        self.assertIn("APIError", message)
        self.assertIn("连接中断", message)
        self.assertNotIn("upstream stream reset by peer", message)

    def test_secrets_urls_and_html_are_not_echoed(self):
        error = api_error("auth failed Bearer secret123 sk-abc12345 api_key=mykey https://internal.local/v1")
        message = connection_error(error)
        for secret in ("secret123", "sk-abc12345", "mykey", "https://internal.local/v1"):
            self.assertNotIn(secret, message)

        html = connection_error(api_error("<html><body>502 Bad Gateway</body></html>"))
        self.assertNotIn("<html>", html)
        self.assertNotIn("502 Bad Gateway", html)
        self.assertIn("APIError", html)

    def test_provider_error_text_is_never_echoed(self):
        for error in (
            RuntimeError("PRIVATE-PROVIDER-ERROR sk-never-display"),
            api_error("PRIVATE-PROMPT hidden provider body"),
        ):
            message = connection_error(error)
            self.assertNotIn("PRIVATE", message)
            self.assertNotIn("sk-never-display", message)
            self.assertNotIn("hidden provider body", message)

    def test_existing_http_status_messages_remain_intact(self):
        expected = {
            401: "认证失败（HTTP 401），请检查密钥和模型权限。",
            429: "接口限流或额度不足（HTTP 429），请稍后重试或检查账户额度。",
            404: "接口或模型不存在（HTTP 404），请检查基础地址与模型 ID。",
        }
        for status, text in expected.items():
            with self.subTest(status=status):
                self.assertEqual(connection_error(api_error("provider failure", status=status)), text)
        not_found = api_error("unknown model", body={"error": {"message": "model_not_found"}}, status=400)
        self.assertIn("不存在或未启用", connection_error(not_found, model="test-model", mode="chat"))

    def test_timeout_errors_distinguish_connect_and_read(self):
        self.assertEqual(
            connection_error(httpx.ConnectTimeout("connect timed out")),
            "连接超时，请检查地址与网络后重试。",
        )
        read_msg = connection_error(httpx.ReadTimeout("read timed out"))
        self.assertIn("等待模型响应超时", read_msg)
        self.assertNotIn("请检查地址与网络", read_msg)

    def test_http_405_diagnostics_and_redirect_detection(self):
        plain = connection_error(api_error("Method Not Allowed", status=405))
        self.assertIn("HTTP 405", plain)
        self.assertIn("接口协议", plain)
        self.assertIn("/v1", plain)

        post_req = httpx.Request("POST", "http://api.example.com/v1/chat/completions")
        get_req = httpx.Request("GET", "https://api.example.com/v1/chat/completions")
        redir_resp = httpx.Response(301, request=post_req, headers={"Location": str(get_req.url)})
        final_resp = httpx.Response(405, request=get_req, history=[redir_resp])
        err_https = api_error("Method Not Allowed", status=405)
        err_https.response = final_resp
        msg_https = connection_error(err_https)
        self.assertIn("HTTP 405", msg_https)
        self.assertIn("http://", msg_https)
        self.assertIn("https://", msg_https)

        other_req = httpx.Request("GET", "https://other.example.net/v1/chat/completions")
        other_resp = httpx.Response(405, request=other_req, history=[redir_resp])
        err_other = api_error("Method Not Allowed", status=405)
        err_other.response = other_resp
        msg_other = connection_error(err_other)
        self.assertIn("HTTP 405", msg_other)
        self.assertIn("地址跳转把 POST 转成了 GET", msg_other)

    def test_settings_worker_auto_recovers_http_405_redirect_and_missing_v1(self):
        import asyncio
        import json
        from fireflyccw.settings import SettingsWorker, configuration

        with self.assertRaises(ValueError):
            configuration(json.dumps({
                "provider": "openai",
                "base_url": "https://api.example.com/V1/CHAT/COMPLETIONS",
                "api_key": "sk-test",
                "model": "gpt-4o",
                "system_role": "system",
            }), {})
        with self.assertRaises(ValueError):
            configuration(json.dumps({
                "provider": "openai",
                "base_url": "https://api.example.com/v1/images/generations",
                "api_key": "sk-test",
                "model": "gpt-image-1",
                "system_role": "system",
            }), {})

        # 1. Same-host http -> https 301 POST->GET redirect auto-upgrades and succeeds
        seen_urls = []
        post_req = httpx.Request("POST", "http://api.example.com/v1/chat/completions")
        get_req = httpx.Request("GET", "https://api.example.com/v1/chat/completions")
        redir = httpx.Response(301, request=post_req, headers={"Location": str(get_req.url)})
        resp_405 = httpx.Response(405, request=get_req, history=[redir])

        class _FakeModel:
            def __init__(self, base_url):
                self.base_url = base_url

            async def ainvoke(self, _messages):
                seen_urls.append(self.base_url)
                if self.base_url.startswith("http://"):
                    err = api_error("Method Not Allowed", status=405)
                    err.response = resp_405
                    raise err
                return AIMessage(content="连接成功")

        values = {
            "FIREFLY_PROVIDER": "openai",
            "FIREFLY_MODEL": "gpt-4o",
            "OPENAI_BASE_URL": "http://api.example.com/v1",
            "OPENAI_API_KEY": "sk-test",
            "FIREFLY_OPENAI_SYSTEM_ROLE": "system",
        }
        worker = SettingsWorker("test", values, None)
        with patch("fireflyccw.settings.make_model", side_effect=lambda _m, *, settings, **_: _FakeModel(settings["OPENAI_BASE_URL"])):
            asyncio.run(worker.perform())
        self.assertTrue(worker.result["ok"])
        self.assertEqual(worker.result["suggested_base_url"], "https://api.example.com/v1")
        self.assertEqual(seen_urls, ["http://api.example.com/v1", "https://api.example.com/v1"])

        # 2. Cross-host redirect MUST NOT auto-retry (protects API key)
        seen_cross = []
        cross_req = httpx.Request("GET", "https://evil.example.net/v1/chat/completions")
        cross_resp = httpx.Response(405, request=cross_req, history=[redir])

        class _CrossModel:
            def __init__(self, base_url):
                self.base_url = base_url

            async def ainvoke(self, _messages):
                seen_cross.append(self.base_url)
                err = api_error("Method Not Allowed", status=405)
                err.response = cross_resp
                raise err

        worker_cross = SettingsWorker("test", values, None)
        with patch("fireflyccw.settings.make_model", side_effect=lambda _m, *, settings, **_: _CrossModel(settings["OPENAI_BASE_URL"])):
            asyncio.run(worker_cross.perform())
        self.assertFalse(worker_cross.result["ok"])
        self.assertEqual(seen_cross, ["http://api.example.com/v1"])
        self.assertIn("HTTP 405", worker_cross.result["message"])

        # 3. OpenAI subpath missing /v1 auto-retries with /v1 on 405
        seen_v1 = []

        class _SubpathModel:
            def __init__(self, base_url):
                self.base_url = base_url

            async def ainvoke(self, _messages):
                seen_v1.append(self.base_url)
                if not self.base_url.endswith("/v1"):
                    raise api_error("Method Not Allowed", status=405)
                return AIMessage(content="连接成功")

        subpath_values = {**values, "OPENAI_BASE_URL": "https://relay.example.com/openai"}
        worker_v1 = SettingsWorker("test", subpath_values, None)
        with patch("fireflyccw.settings.make_model", side_effect=lambda _m, *, settings, **_: _SubpathModel(settings["OPENAI_BASE_URL"])):
            asyncio.run(worker_v1.perform())
        self.assertTrue(worker_v1.result["ok"])
        self.assertEqual(worker_v1.result["suggested_base_url"], "https://relay.example.com/openai/v1")
        self.assertEqual(seen_v1, ["https://relay.example.com/openai", "https://relay.example.com/openai/v1"])


class _FakeAgent:
    def __init__(self, streams):
        self.streams = streams
        self.inputs = []

    def stream(self, stream_input, config, stream_mode):
        self.inputs.append(stream_input)
        for event in self.streams.pop(0):
            if isinstance(event, BaseException):
                raise event
            yield event

    def get_state(self, config):
        return SimpleNamespace(next=(), interrupts=())


@contextmanager
def _agent_context(agent):
    yield agent, {"configurable": {"thread_id": "test"}}


def run_request(streams):
    agent = _FakeAgent(streams)
    worker = RequestWorker(
        {"id": "conversation", "mode": "chat"}, "原始输入", object(), Path.cwd(), None,
        message_id=1, attachments=[],
    )
    worker.cancel_event.wait = lambda timeout: False
    with patch("fireflyccw.conversation.window.open_agent", return_value=_agent_context(agent)):
        result = worker._request(None)
    return result, agent


class RequestWorkerRecoveryTests(unittest.TestCase):
    def test_mid_stream_retry_resumes_checkpoint_without_replaying_input(self):
        tool_update = {"model": {"messages": [AIMessage(id="turn-1", content="", tool_calls=[{
            "name": "search", "args": {}, "id": "call-1", "type": "tool_call",
        }])]}}
        final_update = {"model": {"messages": [AIMessage(id="turn-2", content="分析完成")]}}
        result, agent = run_request([
            [("updates", tool_update), api_error(TOOL_JSON_ERROR)],
            [("updates", final_update)],
        ])
        self.assertEqual(result, ("分析完成", ""))
        self.assertIsNone(agent.inputs[1])

    def test_first_step_retry_replays_original_human_message(self):
        result, agent = run_request([
            [api_error(TOOL_JSON_ERROR)],
            [("updates", {"model": {"messages": [AIMessage(content="恢复成功")]}})],
        ])
        self.assertEqual(result, ("恢复成功", ""))
        self.assertIsInstance(agent.inputs[0]["messages"][0], HumanMessage)
        self.assertIs(agent.inputs[1], agent.inputs[0])

    def test_malformed_tool_json_retry_exhaustion_stops_after_three_attempts(self):
        result, agent = run_request([[api_error(TOOL_JSON_ERROR)]] * 3)
        self.assertEqual(len(agent.inputs), 3)
        self.assertEqual(result, ("", TOOL_ERROR_MESSAGE))

    def test_generic_api_error_is_not_retried(self):
        result, agent = run_request([[api_error("socket closed")]])
        self.assertEqual(len(agent.inputs), 1)
        self.assertIn("APIError", result[1])
        self.assertIn("连接中断", result[1])
        self.assertNotIn("socket closed", result[1])


class ShellOutputTests(unittest.TestCase):
    def test_utf8_chinese_decodes_cleanly(self):
        self.assertEqual(_decode_shell_output("错误：文件不存在".encode("utf-8")), "错误：文件不存在")

    def test_gb18030_powershell_error_decodes_cleanly_on_windows(self):
        raw = "所在位置 行:1 字符:118\r\n重定向运算符“<”保留供将来使用".encode("gb18030")
        with patch("fireflyccw.coding.shell.os.name", "nt"):
            decoded = _decode_shell_output(raw)
        self.assertNotIn("\ufffd", decoded)
        self.assertIn("重定向运算符", decoded)

    def test_mixed_utf8_and_gb18030_lines_decode_cleanly(self):
        raw = "UTF-8：错误\n".encode("utf-8") + "PowerShell：重定向运算符“<”\n".encode("gb18030")
        with patch("fireflyccw.coding.shell.os.name", "nt"):
            decoded = _decode_shell_output(raw)
        self.assertNotIn("\ufffd", decoded)
        self.assertIn("UTF-8：错误", decoded)
        self.assertIn("PowerShell：重定向运算符", decoded)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell test")
    def test_real_powershell_heredoc_failure_has_no_mojibake(self):
        with TemporaryDirectory() as directory:
            result = run_shell_process(
                "python3 - <<'EOF'\nprint(1)\nEOF",
                workspace_root=Path(directory),
                cwd="",
            )
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("\ufffd", result["output"])


class PromptAndCssRegressionTests(unittest.TestCase):
    def test_code_prompt_mentions_powershell_and_direct_attachment_analysis(self):
        self.assertIn("PowerShell", PROMPTS["code"])
        self.assertIn("附件", PROMPTS["code"])

    def test_error_message_css_has_no_left_border(self):
        css = (Path(__file__).parents[1] / "src/fireflyccw/conversation/web/style.css").read_text(encoding="utf-8")
        start = css.index(".message.error {")
        end = css.index("}", start)
        self.assertNotIn("border-left: 3px", css[start:end])


if __name__ == "__main__":
    unittest.main()
