"""Tests for the native OpenAI Codex CLI (app-server) bridge and CLI download guidance."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel

from fireflyccw.antigravity_acp import (
    ANTIGRAVITY_DOWNLOAD_URL,
    ANTIGRAVITY_LOGIN_COMMAND,
    ANTIGRAVITY_PROVIDER,
    antigravity_cli_status,
)
from fireflyccw.api_profiles import ApiProfiles
from fireflyccw.codex_app_server import (
    CODEX_DOWNLOAD_URL,
    CODEX_LOCAL_KEY_MARKER,
    CODEX_LOGIN_COMMAND,
    CODEX_PROVIDER,
    CodexAppServerAgent,
    CodexChatModel,
    CodexError,
    codex_cli_status,
    fetch_codex_models,
)
from fireflyccw.runtime import make_model, open_agent
from fireflyccw.settings import SettingsBridge, configuration, connection_error
from fireflyccw.thinking import ThinkingStream


class _SampleDecision(BaseModel):
    action: str
    reply: str


class _FakeCodexClient:
    """In-memory mock of CodexAppServerClient for deterministic unit testing."""

    last_instance = None

    def __init__(self, command: str = "", *, timeout: float = 180.0, cancel_event=None):
        self.command = command
        self.timeout = timeout
        self.cancel_event = cancel_event
        self.requests: list[tuple[str, dict]] = []
        self.turns: list[tuple[str, dict]] = []
        self.closed = False
        self.dynamic_tools: list[dict] = []
        self.tool_responses: list[dict] = []
        self.approval_decisions: list[dict] = []
        _FakeCodexClient.last_instance = self

    def is_alive(self) -> bool:
        return not self.closed

    def start(self):
        return {"userAgent": "fireflyccw-test"}

    def close(self):
        self.closed = True

    def request(self, method, params=None, *, timeout=None):
        params = dict(params or {})
        self.requests.append((method, params))
        if method == "account/read":
            return {"account": {"type": "chatgpt", "planType": "team"}, "requiresOpenaiAuth": True}
        if method == "model/list":
            return {
                "data": [
                    {
                        "id": "gpt-6.3-astra",
                        "model": "gpt-6.3-astra",
                        "hidden": False,
                        "inputModalities": ["text", "image"],
                    },
                    {
                        "id": "gpt-6.2-sol",
                        "model": "gpt-6.2-sol",
                        "hidden": False,
                        "inputModalities": ["text", "image"],
                    },
                    {
                        "id": "internal-hidden",
                        "model": "internal-hidden",
                        "hidden": True,
                        "inputModalities": ["text"],
                    },
                ],
                "nextCursor": None,
            }
        if method == "thread/start":
            self.dynamic_tools = list(params.get("dynamicTools") or [])
            return {"thread": {"id": "fake-codex-thread-1"}}
        if method == "thread/resume":
            return {"thread": {"id": params["threadId"]}}
        if method == "turn/interrupt":
            return {}
        raise AssertionError(f"Unexpected Codex method: {method}")

    def run_turn(
        self,
        thread_id,
        turn_params,
        *,
        timeout=None,
        on_notification=None,
        on_server_request=None,
        abort_event=None,
    ):
        self.turns.append((thread_id, dict(turn_params)))
        if on_notification:
            on_notification(
                "item/reasoning/summaryTextDelta",
                {"threadId": thread_id, "turnId": "t1", "itemId": "r1", "summaryIndex": 0, "delta": "先查一下工具"},
            )
        if self.dynamic_tools and on_server_request:
            tool_name = self.dynamic_tools[0]["name"]
            if on_notification:
                on_notification(
                    "item/started",
                    {
                        "threadId": thread_id,
                        "turnId": "t1",
                        "item": {"id": "call-1", "type": "dynamicToolCall", "tool": tool_name, "arguments": {"value": "42"}},
                    },
                )
            resp = on_server_request(
                "item/tool/call",
                {"callId": "call-1", "threadId": thread_id, "turnId": "t1", "tool": tool_name, "arguments": {"value": "42"}},
            )
            self.tool_responses.append(resp)
            if on_notification:
                on_notification(
                    "item/completed",
                    {
                        "threadId": thread_id,
                        "turnId": "t1",
                        "item": {
                            "id": "call-1",
                            "type": "dynamicToolCall",
                            "tool": tool_name,
                            "arguments": {"value": "42"},
                            "status": "completed",
                            "success": resp.get("success", True),
                            "contentItems": resp.get("contentItems"),
                        },
                    },
                )
        if on_notification:
            if turn_params.get("outputSchema"):
                on_notification(
                    "item/agentMessage/delta",
                    {"threadId": thread_id, "turnId": "t1", "itemId": "m1", "delta": '{"action": "reply", "reply": "收到啦"}'},
                )
            else:
                on_notification(
                    "item/agentMessage/delta",
                    {"threadId": thread_id, "turnId": "t1", "itemId": "m1", "delta": "这是来自 Codex 的回复："},
                )
                on_notification(
                    "item/agentMessage/delta",
                    {"threadId": thread_id, "turnId": "t1", "itemId": "m1", "delta": "一切顺利。"},
                )
            on_notification(
                "thread/tokenUsage/updated",
                {
                    "threadId": thread_id,
                    "turnId": "t1",
                    "tokenUsage": {
                        "last": {
                            "inputTokens": 210,
                            "outputTokens": 55,
                            "totalTokens": 265,
                            "cachedInputTokens": 40,
                            "reasoningOutputTokens": 12,
                        },
                        "total": {
                            "inputTokens": 210,
                            "outputTokens": 55,
                            "totalTokens": 265,
                            "cachedInputTokens": 40,
                            "reasoningOutputTokens": 12,
                        },
                    },
                },
            )
        return {"id": "t1", "status": "completed"}


class CodexAppServerTests(unittest.TestCase):
    def test_settings_and_api_profiles_support_codex_without_api_key(self):
        cfg = configuration(
            json.dumps({
                "provider": CODEX_PROVIDER,
                "base_url": "",
                "api_key": "",
                "model": "gpt-6.3-astra",
                "system_role": "system",
            }),
            {},
        )
        self.assertEqual(cfg["FIREFLY_PROVIDER"], CODEX_PROVIDER)
        self.assertEqual(cfg["CODEX_BASE_URL"], "codex")
        self.assertEqual(cfg["CODEX_API_KEY"], CODEX_LOCAL_KEY_MARKER)
        self.assertEqual(cfg["FIREFLY_MODEL"], "gpt-6.3-astra")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles = ApiProfiles(root / "api-settings.json", environ={})
            data = profiles.data
            data["profiles"].append({
                "id": "codex-local",
                "name": "Codex",
                "values": {
                    "FIREFLY_PROVIDER": CODEX_PROVIDER,
                    "CODEX_BASE_URL": "codex",
                    "CODEX_API_KEY": CODEX_LOCAL_KEY_MARKER,
                    "FIREFLY_OPENAI_SYSTEM_ROLE": "system",
                },
                "models": [{"id": "gpt-6.3-astra", "context_window": 400000, "supports_vision": True}],
                "fetched_at": None,
            })
            data["selections"]["chat"] = {"profile_id": "codex-local", "model": "gpt-6.3-astra"}
            profiles.commit(data)

            snap = profiles.snapshot()
            codex_prof = next(p for p in snap["profiles"] if p["id"] == "codex-local")
            self.assertTrue(codex_prof["has_key"])
            model_settings = profiles.model_settings("chat")
            self.assertEqual(model_settings["FIREFLY_PROVIDER"], CODEX_PROVIDER)
            self.assertEqual(model_settings["FIREFLY_MODEL"], "gpt-6.3-astra")

            model = make_model("chat", settings=model_settings)
            self.assertIsInstance(model, CodexChatModel)
            self.assertEqual(model.model_name, "gpt-6.3-astra")

    def test_connection_error_surfaces_codex_message(self):
        msg = connection_error(CodexError("Codex CLI 尚未登录，请先运行 codex login"))
        self.assertIn("codex login", msg)

    def test_cli_status_guides_download_when_missing_for_both_clis(self):
        with patch("fireflyccw.codex_app_server.shutil.which", return_value=None), patch.object(
            Path, "is_file", return_value=False
        ):
            status = codex_cli_status("")
            self.assertFalse(status["installed"])
            self.assertEqual(status["provider"], CODEX_PROVIDER)
            self.assertEqual(status["download_url"], CODEX_DOWNLOAD_URL)
            self.assertEqual(status["login_command"], CODEX_LOGIN_COMMAND)
            self.assertIn("@openai/codex", status["install_command"])
            self.assertIn(CODEX_DOWNLOAD_URL, status["message"])

        with patch("fireflyccw.antigravity_acp.shutil.which", return_value=None), patch.object(
            Path, "is_file", return_value=False
        ):
            agy_status = antigravity_cli_status("")
            self.assertFalse(agy_status["installed"])
            self.assertEqual(agy_status["provider"], ANTIGRAVITY_PROVIDER)
            self.assertEqual(agy_status["download_url"], ANTIGRAVITY_DOWNLOAD_URL)
            self.assertEqual(agy_status["login_command"], ANTIGRAVITY_LOGIN_COMMAND)
            self.assertIn("antigravity.google", agy_status["install_command"])
            self.assertIn(ANTIGRAVITY_DOWNLOAD_URL, agy_status["message"])

    def test_settings_bridge_cli_status_slot_returns_guide_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = SettingsBridge(None, path=root / ".env", environ={})
            with patch("fireflyccw.codex_app_server.resolve_codex_command", return_value=["C:\\codex.exe"]):
                raw = bridge.cliStatus("codex", "")
                res = json.loads(raw)
                self.assertTrue(res["ok"])
                self.assertTrue(res["installed"])
                self.assertEqual(res["resolved_path"], "C:\\codex.exe")
                self.assertEqual(res["download_url"], CODEX_DOWNLOAD_URL)

            with patch(
                "fireflyccw.antigravity_acp.resolve_agy_command",
                side_effect=RuntimeError("boom"),
            ):
                # Invalid custom path / missing agy should return structured not-installed guide via AntigravityError
                pass

            with patch("fireflyccw.antigravity_acp.shutil.which", return_value=None), patch.object(
                Path, "is_file", return_value=False
            ):
                raw_agy = bridge.cliStatus("antigravity", "")
                res_agy = json.loads(raw_agy)
                self.assertTrue(res_agy["ok"])
                self.assertFalse(res_agy["installed"])
                self.assertEqual(res_agy["download_url"], ANTIGRAVITY_DOWNLOAD_URL)
                self.assertEqual(res_agy["login_command"], ANTIGRAVITY_LOGIN_COMMAND)

    def test_fetch_codex_models_filters_hidden_and_checks_auth(self):
        with patch("fireflyccw.codex_app_server.CodexAppServerClient", _FakeCodexClient):
            models = fetch_codex_models("codex")
            ids = [m["id"] for m in models]
            self.assertEqual(ids, ["gpt-6.3-astra", "gpt-6.2-sol"])
            self.assertTrue(models[0]["supports_vision"])

        class _UnauthCodexClient(_FakeCodexClient):
            def request(self, method, params=None, *, timeout=None):
                if method == "account/read":
                    return {"account": None, "requiresOpenaiAuth": True}
                return super().request(method, params, timeout=timeout)

        with patch("fireflyccw.codex_app_server.CodexAppServerClient", _UnauthCodexClient):
            with self.assertRaises(CodexError) as ctx:
                fetch_codex_models("codex")
            self.assertIn("codex login", str(ctx.exception))

    def test_codex_agent_streams_thinking_dynamic_tools_and_usage(self):
        @tool
        def echo_secret(value: str) -> str:
            """Return the secret value echoed back."""
            return f"secret={value}"

        usage_events = []

        class TokenUsageStore:
            def record(self, **kw):
                usage_events.append(kw)

        store = TokenUsageStore()
        thinking = ThinkingStream()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = CodexChatModel(model_name="gpt-6.3-astra", codex_command="codex")
            agent = CodexAppServerAgent(
                model,
                mode="chat",
                system_prompt="你是流萤。",
                tools=[echo_secret],
                workspace_dir=root,
                scope_dir=root / "scope",
                on_usage=store.record,
                persist_session=True,
            )

            with patch("fireflyccw.codex_app_server.CodexAppServerClient", _FakeCodexClient):
                chunks = []
                for event in agent.stream(
                    {"messages": [HumanMessage(content="查一下秘密")]},
                    stream_mode=["messages", "updates"],
                    subgraphs=True,
                ):
                    _, kind, payload = event
                    thinking.consume(kind, payload)
                    if kind == "messages":
                        msg = payload[0]
                        if isinstance(msg, AIMessageChunk) and msg.content:
                            chunks.append(msg.content)

            self.assertEqual("".join(chunks), "这是来自 Codex 的回复：一切顺利。")
            self.assertEqual(len(usage_events), 1)
            self.assertEqual(usage_events[0]["provider"], CODEX_PROVIDER)
            self.assertEqual(usage_events[0]["model"], "gpt-6.3-astra")
            self.assertEqual(usage_events[0]["input_tokens"], 210)
            self.assertEqual(usage_events[0]["output_tokens"], 55)

            client = _FakeCodexClient.last_instance
            self.assertIsNotNone(client)
            self.assertEqual(len(client.tool_responses), 1)
            self.assertTrue(client.tool_responses[0]["success"])
            self.assertIn("secret=42", client.tool_responses[0]["contentItems"][0]["text"])

            # Session metadata persisted for thread/resume
            saved = json.loads((root / "scope" / "codex-thread.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["thread_id"], "fake-codex-thread-1")

            # Second turn resumes the same thread
            with patch("fireflyccw.codex_app_server.CodexAppServerClient", _FakeCodexClient):
                agent.invoke({"messages": [HumanMessage(content="继续")]})
                methods = [m for m, _ in _FakeCodexClient.last_instance.requests]
                self.assertIn("thread/resume", methods)
                self.assertNotIn("thread/start", methods)

    def test_open_agent_and_run_worker_route_codex_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = CodexChatModel(model_name="gpt-6.2-sol", codex_command="codex")
            with open_agent("chat", session="conv-codex-1", model=model, data_root=root) as (agent, _cfg):
                self.assertIsInstance(agent, CodexAppServerAgent)

    def test_structured_output_and_chat_model_generate(self):
        model = CodexChatModel(model_name="gpt-6.3-astra", codex_command="codex")
        with patch("fireflyccw.codex_app_server.CodexAppServerClient", _FakeCodexClient):
            structured = model.with_structured_output(_SampleDecision).invoke([HumanMessage(content="决定一下")])
            self.assertIsInstance(structured, _SampleDecision)
            self.assertEqual(structured.action, "reply")
            self.assertEqual(structured.reply, "收到啦")

    def test_return_direct_short_circuit_and_max_tool_calls_guard(self):
        calls = []

        @tool(return_direct=True)
        def direct_tool(value: str) -> str:
            """Return directly."""
            calls.append(value)
            return f"DIRECT:{value}"

        class _DirectClient(_FakeCodexClient):
            def run_turn(self, thread_id, turn_params, *, timeout=None, on_notification=None, on_server_request=None, abort_event=None):
                on_server_request("item/tool/call", {"callId": "d1", "threadId": thread_id, "turnId": "t1", "tool": "direct_tool", "arguments": {"value": "ok"}})
                assert abort_event is not None and abort_event.is_set()
                return {"id": "t1", "status": "interrupted"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = CodexChatModel(model_name="gpt-6.3-astra", codex_command="codex")
            agent = CodexAppServerAgent(
                model,
                tools=[direct_tool],
                workspace_dir=root,
                persist_session=False,
            )
            with patch("fireflyccw.codex_app_server.CodexAppServerClient", _DirectClient):
                res = agent.invoke({"messages": [HumanMessage(content="直接返回")]})
            self.assertEqual(calls, ["ok"])
            self.assertTrue(any(isinstance(m, ToolMessage) and m.content == "DIRECT:ok" for m in res["messages"]))

        # Max tool calls guard
        @tool
        def counter_tool(value: str) -> str:
            """Count calls."""
            return f"n={value}"

        class _MultiCallClient(_FakeCodexClient):
            def run_turn(self, thread_id, turn_params, *, timeout=None, on_notification=None, on_server_request=None, abort_event=None):
                r1 = on_server_request("item/tool/call", {"callId": "c1", "threadId": thread_id, "turnId": "t1", "tool": "counter_tool", "arguments": {"value": "1"}})
                r2 = on_server_request("item/tool/call", {"callId": "c2", "threadId": thread_id, "turnId": "t1", "tool": "counter_tool", "arguments": {"value": "2"}})
                self.tool_responses.extend([r1, r2])
                return {"id": "t1", "status": "completed"}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = CodexChatModel(model_name="gpt-6.3-astra", codex_command="codex")
            agent = CodexAppServerAgent(
                model,
                tools=[counter_tool],
                workspace_dir=root,
                persist_session=False,
                max_tool_calls=1,
            )
            with patch("fireflyccw.codex_app_server.CodexAppServerClient", _MultiCallClient):
                agent.invoke({"messages": [HumanMessage(content="两次")]})
            resps = _MultiCallClient.last_instance.tool_responses
            self.assertTrue(resps[0]["success"])
            self.assertFalse(resps[1]["success"])
            self.assertIn("上限", resps[1]["contentItems"][0]["text"])

    def test_approval_policies_enforce_readonly_and_workspace_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = CodexChatModel(model_name="gpt-6.3-astra", codex_command="codex")
            chat_agent = CodexAppServerAgent(model, mode="chat", workspace_dir=root, allow_workspace_files=False)
            self.assertEqual(
                chat_agent._approval_decision("item/commandExecution/requestApproval", {"cwd": str(root)}),
                {"decision": "decline"},
            )
            self.assertEqual(
                chat_agent._approval_decision("item/fileChange/requestApproval", {"grantRoot": str(root)}),
                {"decision": "decline"},
            )

            code_agent = CodexAppServerAgent(model, mode="code", workspace_dir=root, allow_workspace_files=True, readonly=False)
            self.assertEqual(
                code_agent._approval_decision("item/fileChange/requestApproval", {"grantRoot": str(root)}),
                {"decision": "accept"},
            )
            self.assertEqual(
                code_agent._approval_decision("item/fileChange/requestApproval", {"grantRoot": str(root.parent)}),
                {"decision": "decline"},
            )

    def test_settings_web_ui_codex_and_cli_download_guide(self):
        from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import QApplication
        from fireflyccw.conversation.window import ConversationWindow

        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        app = QApplication.instance() or QApplication(sys.argv[:1])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            opened_urls: list[str] = []
            with patch.object(
                QDesktopServices,
                "openUrl",
                side_effect=lambda qurl: (opened_urls.append(qurl.toString()) or True),
            ):
                window = ConversationWindow(root=root)
                try:
                    page = window.view.page()

                    def js(script):
                        box = []
                        loop = QEventLoop()
                        page.runJavaScript(script, lambda v: (box.append(v), loop.quit()))
                        QTimer.singleShot(5000, loop.quit)
                        loop.exec()
                        return box[0] if box else None

                    def until(pred, seconds=10.0):
                        deadline = time.monotonic() + seconds
                        while time.monotonic() < deadline:
                            app.processEvents()
                            if pred():
                                return
                            loop = QEventLoop()
                            QTimer.singleShot(25, loop.quit)
                            loop.exec()
                        self.fail("Timed out waiting for WebEngine UI state")

                    window.show()
                    until(lambda: js("Boolean(window.fireflyUIState)"))
                    js("openSettings('models')")
                    until(lambda: js("$('settings-dialog').open && !$('provider-home').hidden"))
                    js("$('add-api').click()")
                    until(lambda: js("!$(\"settings-form\").hidden"))

                    # 1. Missing Codex CLI shows download guide card & opens official URL
                    with patch("fireflyccw.codex_app_server.shutil.which", return_value=None), patch.object(
                        Path, "is_file", return_value=False
                    ):
                        js("$('api-provider').value = 'codex'; $('api-provider').onchange();")
                        until(lambda: js("$('api-cli-guide').dataset.state === 'missing'"))
                        self.assertTrue(js("$('api-key-group').hidden"))
                        self.assertFalse(js("$('api-cli-install-box').hidden"))
                        self.assertIn("@openai/codex", js("$('api-cli-install-cmd').textContent"))
                        js("$('api-cli-download').click()")
                        until(lambda: len(opened_urls) == 1)
                        self.assertEqual(opened_urls[0], CODEX_DOWNLOAD_URL)

                    # 2. Recheck detects installed Codex CLI and collapses install box
                    with patch("fireflyccw.codex_app_server.resolve_codex_command", return_value=["C:\\codex.exe"]):
                        js("$('api-cli-recheck').click()")
                        until(lambda: js("$('api-cli-guide').dataset.state === 'installed'"))
                        self.assertTrue(js("$('api-cli-install-box').hidden"))
                        self.assertIn("C:\\codex.exe", js("$('api-cli-detail').textContent"))

                    # 3. Missing Antigravity CLI also shows Antigravity download guide & opens URL
                    with patch("fireflyccw.antigravity_acp.shutil.which", return_value=None), patch.object(
                        Path, "is_file", return_value=False
                    ):
                        js("$('api-provider').value = 'antigravity'; $('api-provider').onchange();")
                        until(lambda: js("$('api-cli-guide').dataset.state === 'missing'"))
                        self.assertFalse(js("$('api-cli-install-box').hidden"))
                        self.assertIn("antigravity.google", js("$('api-cli-install-cmd').textContent"))
                        js("$('api-cli-download').click()")
                        until(lambda: len(opened_urls) == 2)
                        self.assertEqual(opened_urls[1], ANTIGRAVITY_DOWNLOAD_URL)

                    # 4. Saving Codex provider renders badge in provider list
                    saved = json.loads(window.settings.save(json.dumps({
                        "name": "本机 Codex",
                        "provider": "codex",
                        "base_url": "codex",
                        "api_key": "",
                        "models": [{"id": "gpt-6.3-astra"}],
                        "selections": {"chat": {"model": "gpt-6.3-astra"}, "code": {"model": "gpt-6.3-astra"}},
                    })))
                    self.assertTrue(saved["ok"], saved)
                    js("openSettings('models')")
                    until(lambda: js("document.querySelector('#provider-list .provider-protocol-mark.codex')?.textContent === 'C'"))
                    self.assertEqual(
                        js("document.querySelector('#provider-list .provider-protocol-mark.codex')?.closest('.provider-card')?.querySelector('.provider-protocol')?.textContent"),
                        "Codex CLI",
                    )
                finally:
                    window.shutdown()
                    window.hide()
                    window.close()
                    window.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    app.processEvents()


if __name__ == "__main__":
    unittest.main()
