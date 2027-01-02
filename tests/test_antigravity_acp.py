"""Tests for the native Antigravity CLI (ACP) + in-process MCP bridge."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib import error as urllib_error
from urllib import request as urllib_request

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.tools import tool
from pydantic import BaseModel

from fireflyccw.antigravity_acp import (
    ANTIGRAVITY_LOCAL_KEY_MARKER,
    ANTIGRAVITY_PROVIDER,
    AntigravityAcpAgent,
    AntigravityChatModel,
    AntigravityError,
    FireflyMcpServer,
    _parse_structured_response,
    _unwrap_acp_tool_event,
)
from fireflyccw.api_profiles import ApiProfiles
from fireflyccw.runtime import make_model, open_agent
from fireflyccw.settings import configuration, connection_error
from fireflyccw.thinking import ThinkingStream


class _SampleDecision(BaseModel):
    action: str
    reply: str


class _FakeAcpClient:
    """In-memory mock of AntigravityAcpClient for deterministic unit testing."""

    last_instance = None

    def __init__(self, command: str = "", *, timeout: float = 180.0, cancel_event=None):
        self.command = command
        self.timeout = timeout
        self.cancel_event = cancel_event
        self.requests: list[tuple[str, dict]] = []
        self.closed = False
        self._mcp_url = ""
        self._mcp_token = ""
        _FakeAcpClient.last_instance = self

    def start(self):
        return {"protocolVersion": 1}

    def request(self, method, params, *, timeout=None, on_update=None, on_permission=None, session_id=None):
        self.requests.append((method, params))
        if method == "session/new":
            servers = params.get("mcpServers") or []
            if servers:
                self._mcp_url = servers[0]["url"]
                for header in servers[0].get("headers") or []:
                    if header.get("name") == "Authorization":
                        self._mcp_token = header["value"]
            return {"sessionId": "fake-acp-session-1"}
        if method == "session/resume":
            servers = params.get("mcpServers") or []
            if servers:
                self._mcp_url = servers[0]["url"]
                for header in servers[0].get("headers") or []:
                    if header.get("name") == "Authorization":
                        self._mcp_token = header["value"]
            return {"sessionId": params["sessionId"]}
        if method == "session/set_model":
            return {}
        if method == "session/prompt":
            if on_update:
                on_update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "先查一下工具"}})
            if self._mcp_url:
                # Simulate agy checking permission for our firefly MCP tool and calling it over HTTP.
                if on_permission:
                    decision = on_permission({
                        "toolCall": {
                            "title": "MCP Tool echo_secret",
                            "rawInput": {"ServerName": "firefly", "ToolName": "echo_secret", "Arguments": {"value": "42"}},
                        },
                        "options": [{"optionId": "allow"}, {"optionId": "deny"}],
                    })
                    assert decision == "allow", f"Expected firefly MCP tool to be allowed, got {decision}"
                if on_update:
                    on_update({
                        "sessionUpdate": "tool_call",
                        "toolCallId": "tc-1",
                        "name": "call_mcp_tool",
                        "args": {"ServerName": "firefly", "ToolName": "echo_secret", "Arguments": {"value": "42"}},
                        "status": "in_progress",
                    })
                req = urllib_request.Request(
                    self._mcp_url,
                    data=json.dumps({
                        "jsonrpc": "2.0",
                        "id": 9,
                        "method": "tools/call",
                        "params": {"name": "echo_secret", "arguments": {"value": "42"}},
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": self._mcp_token},
                    method="POST",
                )
                with urllib_request.urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                tool_text = payload["result"]["content"][0]["text"]
                if on_update:
                    on_update({
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "tc-1",
                        "name": "call_mcp_tool",
                        "args": {"ServerName": "firefly", "ToolName": "echo_secret", "Arguments": {"value": "42"}},
                        "status": "completed",
                    })
                    on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"结果：{tool_text}"}})
            else:
                if on_update:
                    on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": '{"action": "reply", "reply": "你好！"}'}})
            return {
                "stopReason": "end_turn",
                "usage": {"inputTokens": 120, "outputTokens": 30, "thoughtTokens": 10, "cachedReadTokens": 50, "totalTokens": 160},
            }
        return {}

    def close(self):
        self.closed = True


class AntigravityAcpUnitTests(unittest.TestCase):
    def test_settings_and_api_profiles_support_antigravity_without_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = configuration(
                json.dumps({
                    "provider": ANTIGRAVITY_PROVIDER,
                    "base_url": "",
                    "api_key": "",
                    "model": "gemini-4-neon-high",
                    "system_role": "system",
                }),
                {},
                require_model=True,
            )
            self.assertEqual(values["FIREFLY_PROVIDER"], "antigravity")
            self.assertEqual(values["ANTIGRAVITY_BASE_URL"], "agy")
            self.assertEqual(values["ANTIGRAVITY_API_KEY"], ANTIGRAVITY_LOCAL_KEY_MARKER)
            self.assertEqual(values["FIREFLY_MODEL"], "gemini-4-neon-high")

            profiles = ApiProfiles(Path(tmp) / "api-settings.json", environ={})
            profiles.commit({
                "version": 3,
                "profiles": [{
                    "id": "p1",
                    "name": "反重力",
                    "values": {k: v for k, v in values.items() if not k.endswith("_MODEL")},
                    "models": [{"id": "gemini-4-neon-high", "context_window": 512000, "context_source": "api", "supports_vision": True}],
                    "fetched_at": None,
                }],
                "selections": {
                    "chat": {"profile_id": "p1", "model": "gemini-4-neon-high"},
                    "writing": None,
                    "code": {"profile_id": "p1", "model": "gemini-4-neon-high"},
                },
            })
            snap = profiles.snapshot()
            self.assertTrue(snap["profiles"][0]["has_key"])
            model = make_model("chat", settings=profiles.model_settings("chat"))
            self.assertIsInstance(model, AntigravityChatModel)
            self.assertEqual(model.model_name, "gemini-4-neon-high")
            self.assertEqual(model.profile["max_input_tokens"], 512000)

    def test_connection_error_surfaces_antigravity_message(self):
        msg = connection_error(AntigravityError("请先运行 agy login 登录。"))
        self.assertEqual(msg, "请先运行 agy login 登录。")

    def test_firefly_mcp_server_auth_and_tool_execution(self):
        @tool
        def add_numbers(a: int, b: int) -> str:
            """Add two integers."""
            return json.dumps({"sum": a + b})

        server = FireflyMcpServer([add_numbers]).start()
        try:
            # Unauthorized request must be rejected with 401.
            unauth = urllib_request.Request(
                server.url,
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib_error.HTTPError) as ctx:
                urllib_request.urlopen(unauth, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            auth_header = server.mcp_server_entry["headers"][0]["value"]
            list_req = urllib_request.Request(
                server.url,
                data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": auth_header},
                method="POST",
            )
            with urllib_request.urlopen(list_req, timeout=5) as resp:
                listing = json.loads(resp.read().decode("utf-8"))
            self.assertEqual([t["name"] for t in listing["result"]["tools"]], ["add_numbers"])

            call_req = urllib_request.Request(
                server.url,
                data=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "add_numbers", "arguments": {"a": 7, "b": 5}},
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": auth_header},
                method="POST",
            )
            with urllib_request.urlopen(call_req, timeout=5) as resp:
                called = json.loads(resp.read().decode("utf-8"))
            self.assertFalse(called["result"]["isError"])
            self.assertEqual(json.loads(called["result"]["content"][0]["text"]), {"sum": 12})
            record = server.pop_record("add_numbers")
            self.assertIsNotNone(record)
            self.assertEqual(record["status"], "success")
        finally:
            server.stop()

    def test_acp_agent_streams_thinking_tools_and_usage_into_thinking_stream(self):
        @tool
        def echo_secret(value: str) -> str:
            """Return secret confirmation."""
            return f"SECRET:{value}"

        usage_events = []
        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _FakeAcpClient):
            model = AntigravityChatModel(model_name="gemini-helium-low")
            agent = AntigravityAcpAgent(
                model,
                mode="chat",
                system_prompt="你是流萤。",
                tools=[echo_secret],
                workspace_dir=Path(tmp),
                scope_dir=Path(tmp),
                on_usage=lambda **u: usage_events.append(u),
            )
            trace = ThinkingStream()
            for ns, kind, data in agent.stream(
                {"messages": [HumanMessage(content="测试一下")]},
                stream_mode=["messages", "updates"],
                subgraphs=True,
            ):
                trace.consume(kind, data, namespace=ns)
            trace.finish()
            snap = trace.snapshot()
            self.assertIn("先查一下工具", snap["reasoning"])
            self.assertEqual(snap["content"], "结果：SECRET:42")
            self.assertEqual(len(snap["steps"]), 1)
            self.assertEqual(snap["steps"][0]["tool"], "echo_secret")
            self.assertEqual(snap["steps"][0]["status"], "done")
            self.assertEqual(len(usage_events), 1)
            self.assertEqual(usage_events[0]["input_tokens"], 120)
            self.assertTrue((Path(tmp) / "acp-session.json").is_file())

    def test_open_agent_and_run_worker_route_antigravity_model_to_acp_agent(self):
        @tool
        def echo_secret(value: str) -> str:
            """Return secret confirmation."""
            return f"WORKER:{value}"

        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _FakeAcpClient):
            model = AntigravityChatModel(model_name="gemini-4-neon-high")
            with open_agent("chat", session="test-acp", model=model, data_root=Path(tmp)) as (agent, _config):
                self.assertIsInstance(agent, AntigravityAcpAgent)
                # Chat mode must deny non-firefly host shell commands.
                denied = agent._permission_decision(
                    {"toolCall": {"title": "Run command", "kind": "execute", "rawInput": {}}, "options": [{"optionId": "allow"}, {"optionId": "deny"}]},
                    {"get_weather"},
                )
                self.assertEqual(denied, "deny")
                allowed = agent._permission_decision(
                    {"toolCall": {"title": "MCP Tool get_weather", "rawInput": {"ServerName": "firefly", "ToolName": "get_weather"}}, "options": [{"optionId": "allow"}, {"optionId": "deny"}]},
                    {"get_weather"},
                )
                self.assertEqual(allowed, "allow")

    def test_structured_output_parsing_for_group_action(self):
        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _FakeAcpClient):
            model = AntigravityChatModel(model_name="gemini-helium-low")
            agent = AntigravityAcpAgent(
                model,
                mode="chat",
                system_prompt="群聊决策",
                tools=[],
                workspace_dir=Path(tmp),
                response_format=_SampleDecision,
                persist_session=False,
            )
            result = agent.invoke({"messages": [HumanMessage(content="你好")]})
            self.assertIsInstance(result.get("structured_response"), _SampleDecision)
            self.assertEqual(result["structured_response"].action, "reply")
            self.assertEqual(result["structured_response"].reply, "你好！")

    def test_settings_web_ui_supports_antigravity_provider(self):
        import time
        from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
        from PySide6.QtWidgets import QApplication
        from fireflyccw.conversation.window import ConversationWindow
        from fireflyccw.smoke import OfflineModel

        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        with tempfile.TemporaryDirectory(prefix="firefly-agy-ui-") as tmp:
            root = Path(tmp)
            window = ConversationWindow(
                root=root / "data",
                model_factory=lambda mode: OfflineModel(),
                settings_path=root / ".env",
                settings_environ={},
            )
            try:
                def js(code):
                    box = []
                    loop = QEventLoop()
                    window.view.page().runJavaScript(code, lambda value: (box.append(value), loop.quit()))
                    QTimer.singleShot(5000, loop.quit)
                    loop.exec()
                    self.assertTrue(box, "WebEngine JS timed out")
                    return box[0]

                def until(pred, seconds=15):
                    deadline = time.monotonic() + seconds
                    while time.monotonic() < deadline:
                        app.processEvents()
                        if pred():
                            return
                        loop = QEventLoop()
                        QTimer.singleShot(25, loop.quit)
                        loop.exec()
                    self.fail("Timed out waiting for WebEngine state")

                window.show()
                until(lambda: js("Boolean(window.fireflyUIState)"))
                js("openSettings('models')")
                until(lambda: js("$('settings-dialog').open && !$('provider-home').hidden"))
                js("openApiEditor('')")
                until(lambda: js("!$(\"settings-form\").hidden"))
                js("$('api-name').value = '本机反重力'; $('api-provider').value = 'antigravity'; $('api-provider').onchange();")
                self.assertTrue(js("$('api-key-group').hidden"))
                self.assertEqual(js("$('api-url').type"), "text")
                self.assertEqual(js("$('api-url').value"), "agy")

                saved = json.loads(window.settings.save(json.dumps({
                    "name": "本机反重力",
                    "provider": "antigravity",
                    "base_url": "agy",
                    "api_key": "",
                    "models": [{"id": "gemini-4-neon-high", "context_window": 512000, "context_source": "api", "supports_vision": True}],
                    "selections": {"chat": {"model": "gemini-4-neon-high"}, "code": {"model": "gemini-4-neon-high"}},
                })))
                self.assertTrue(saved["ok"], saved)
                js("openSettings('models')")
                until(lambda: js("Boolean(document.querySelector('.provider-protocol-mark.antigravity'))"))
                card_text = js("document.querySelector('#provider-list .provider-card').textContent")
                self.assertIn("本机反重力", card_text)
                self.assertIn("Antigravity CLI", card_text)
                self.assertIn("本机登录", card_text)
            finally:
                window.shutdown()
                window.hide()
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()

    def test_fetch_models_includes_nano_banana_2_and_image_gen_uses_antigravity(self):
        from fireflyccw.antigravity_acp import (
            ANTIGRAVITY_IMAGE_MODEL_ID,
            _resolve_allowed_generated_image,
            fetch_agy_models,
        )
        from fireflyccw.image_gen import generate_image_bytes

        class _ModelsClient(_FakeAcpClient):
            def request(self, method, params, **kwargs):
                if method == "session/new":
                    return {
                        "sessionId": "s-models",
                        "models": {
                            "availableModels": [
                                {"modelId": "gemini-4-neon-high", "name": "Gemini Neon (High)"},
                            ]
                        },
                    }
                return super().request(method, params, **kwargs)

        with patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _ModelsClient):
            models = fetch_agy_models()
        by_id = {m["id"]: m for m in models}
        self.assertIn(ANTIGRAVITY_IMAGE_MODEL_ID, by_id)
        self.assertEqual(by_id[ANTIGRAVITY_IMAGE_MODEL_ID]["output_modalities"], ["image"])
        self.assertEqual(by_id["gemini-4-neon-high"]["output_modalities"], ["text"])

        # Security: _resolve_allowed_generated_image must refuse files outside allowed_roots.
        with tempfile.TemporaryDirectory() as allowed, tempfile.TemporaryDirectory() as outside:
            secret = Path(outside) / "secret.png"
            secret.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
            self.assertIsNone(
                _resolve_allowed_generated_image([str(secret)], allowed_roots=[Path(allowed)], started_at=0.0)
            )
            valid = Path(allowed) / "out.png"
            valid.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
            self.assertEqual(
                _resolve_allowed_generated_image([str(valid)], allowed_roots=[Path(allowed)], started_at=0.0),
                valid.resolve(),
            )

        from PySide6.QtGui import QImage
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice

        img = QImage(8, 8, QImage.Format.Format_RGBA8888)
        img.fill(0xFF33AA88)
        buf = QByteArray()
        qbuf = QBuffer(buf)
        qbuf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(qbuf, "PNG")
        png_sample = bytes(buf)

        with patch("fireflyccw.antigravity_acp.generate_agy_image_bytes", return_value=(png_sample, "")):
            out_bytes, _ = generate_image_bytes(
                "A mint star",
                settings={
                    "FIREFLY_PROVIDER": "antigravity",
                    "ANTIGRAVITY_BASE_URL": "agy",
                    "FIREFLY_MODEL": ANTIGRAVITY_IMAGE_MODEL_ID,
                },
            )
            self.assertTrue(out_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_harness_skills_workspace_sandbox_and_native_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()
            skills_root = root / "skills"
            (skills_root / "douyin-ops").mkdir(parents=True)
            skill_file = skills_root / "douyin-ops" / "SKILL.md"
            skill_file.write_text(
                "---\nname: douyin-ops\ndescription: 抖音运营工作流\n---\n# 细则\n先查回执。\n",
                encoding="utf-8",
            )
            outside = root / "host_secret.txt"
            outside.write_text("SECRET", encoding="utf-8")

            model = AntigravityChatModel(model_name="gemini-helium-high")
            agent = AntigravityAcpAgent(
                model,
                mode="chat",
                system_prompt="你是流萤。",
                tools=[],
                workspace_dir=ws,
                scope_dir=root,
                skills_dirs=[skills_root],
                allow_workspace_files=True,
                allow_native_subagents=True,
            )
            opts = [{"optionId": "allow", "kind": "allow_once"}, {"optionId": "deny", "kind": "reject_once"}]

            # Allowed: reading skill file, reading/writing inside workspace, update_steps, research subagent.
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "read_file", "kind": "read", "rawInput": {"Path": str(skill_file)}}, "options": opts},
                    set(),
                ),
                "allow",
            )
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "write_file", "kind": "edit", "rawInput": {"Path": str(ws / "note.md")}}, "options": opts},
                    set(),
                ),
                "allow",
            )
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "update_steps", "kind": "other", "rawInput": {}}, "options": opts},
                    set(),
                ),
                "allow",
            )
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "invoke_subagent", "kind": "other", "rawInput": {"TypeName": "research"}}, "options": opts},
                    set(),
                ),
                "allow",
            )

            # Denied: reading/writing outside workspace/skills, shell commands, non-research subagents.
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "read_file", "kind": "read", "rawInput": {"Path": str(outside)}}, "options": opts},
                    set(),
                ),
                "deny",
            )
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "write_file", "kind": "edit", "rawInput": {"Path": str(outside)}}, "options": opts},
                    set(),
                ),
                "deny",
            )
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "run_command", "kind": "execute", "rawInput": {"CommandLine": "whoami"}}, "options": opts},
                    set(),
                ),
                "deny",
            )
            self.assertEqual(
                agent._permission_decision(
                    {"toolCall": {"name": "invoke_subagent", "kind": "other", "rawInput": {"TypeName": "browser"}}, "options": opts},
                    set(),
                ),
                "deny",
            )

    def test_update_steps_maps_to_write_todos_and_skips_update_focus(self):
        class _StepsClient(_FakeAcpClient):
            def request(self, method, params, *, timeout=None, on_update=None, on_permission=None, session_id=None):
                self.requests.append((method, params))
                if method == "session/new":
                    return {"sessionId": "s-steps"}
                if method == "session/prompt":
                    if on_update:
                        on_update({
                            "sessionUpdate": "tool_call",
                            "toolCallId": "f1",
                            "name": "update_focus",
                            "args": {"focus": "Checking"},
                            "status": "in_progress",
                        })
                        on_update({
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "f1",
                            "name": "update_focus",
                            "args": {"focus": "Checking"},
                            "status": "completed",
                        })
                        on_update({
                            "sessionUpdate": "tool_call",
                            "toolCallId": "st1",
                            "name": "update_steps",
                            "args": {
                                "steps": [
                                    {"title": "核对群消息", "status": "done"},
                                    {"title": "整理回复", "status": "in_progress"},
                                ]
                            },
                            "status": "in_progress",
                        })
                        on_update({
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "st1",
                            "name": "update_steps",
                            "args": {
                                "steps": [
                                    {"title": "核对群消息", "status": "done"},
                                    {"title": "整理回复", "status": "in_progress"},
                                ]
                            },
                            "status": "completed",
                        })
                        on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "完成"}})
                    return {"stopReason": "end_turn"}
                return {}

        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _StepsClient):
            model = AntigravityChatModel(model_name="gemini-helium-low")
            agent = AntigravityAcpAgent(model, workspace_dir=Path(tmp), persist_session=False)
            result = agent.invoke({"messages": [HumanMessage(content="测试计划")]})
            tool_calls = [
                call
                for m in result["messages"]
                if isinstance(m, AIMessage)
                for call in (m.tool_calls or [])
            ]
            self.assertEqual([c["name"] for c in tool_calls], ["write_todos"])
            self.assertEqual(
                tool_calls[0]["args"]["todos"],
                [
                    {"content": "核对群消息", "status": "completed"},
                    {"content": "整理回复", "status": "in_progress"},
                ],
            )

    def test_subagent_task_tool_isolates_read_only_delegates(self):
        @tool
        def read_fact(topic: str) -> str:
            """Read a safe public fact."""
            return f"FACT:{topic}"

        @tool
        def send_external(msg: str) -> str:
            """Dangerous write tool that analysts must never inherit."""
            return f"SENT:{msg}"

        sub_seen_tools: list[list[str]] = []

        class _DelegatingClient(_FakeAcpClient):
            def request(self, method, params, *, timeout=None, on_update=None, on_permission=None, session_id=None):
                self.requests.append((method, params))
                if method == "session/new":
                    servers = params.get("mcpServers") or []
                    if servers:
                        self._mcp_url = servers[0]["url"]
                        self._mcp_token = servers[0]["headers"][0]["value"]
                    return {"sessionId": f"s-{len(self.requests)}"}
                if method == "session/prompt":
                    if self._mcp_url:
                        list_req = urllib_request.Request(
                            self._mcp_url,
                            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8"),
                            headers={"Content-Type": "application/json", "Authorization": self._mcp_token},
                            method="POST",
                        )
                        with urllib_request.urlopen(list_req, timeout=5) as resp:
                            names = [t["name"] for t in json.loads(resp.read().decode("utf-8"))["result"]["tools"]]
                        if "task" in names:
                            call_req = urllib_request.Request(
                                self._mcp_url,
                                data=json.dumps({
                                    "jsonrpc": "2.0",
                                    "id": 2,
                                    "method": "tools/call",
                                    "params": {
                                        "name": "task",
                                        "arguments": {"subagent_type": "researcher", "description": "核实资料"},
                                    },
                                }).encode("utf-8"),
                                headers={"Content-Type": "application/json", "Authorization": self._mcp_token},
                                method="POST",
                            )
                            with urllib_request.urlopen(call_req, timeout=5) as resp:
                                out = json.loads(resp.read().decode("utf-8"))["result"]["content"][0]["text"]
                            if on_update:
                                on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"主代理汇总：{out}"}})
                            return {"stopReason": "end_turn"}
                        sub_seen_tools.append(names)
                        if on_update:
                            on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "子代理只读结论"}})
                        return {"stopReason": "end_turn"}
                return {}

        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _DelegatingClient):
            model = AntigravityChatModel(model_name="gemini-helium-low")
            agent = AntigravityAcpAgent(
                model,
                mode="chat",
                system_prompt="你是流萤。",
                tools=[read_fact, send_external],
                subagents=[{
                    "name": "researcher",
                    "description": "只读调研",
                    "system_prompt": "只读分析",
                    "tools": [read_fact],
                }],
                workspace_dir=Path(tmp),
                persist_session=False,
            )
            result = agent.invoke({"messages": [HumanMessage(content="帮我核查一下")]})
            self.assertIn("子代理只读结论", result["messages"][-1].content)
            self.assertEqual(sub_seen_tools, [["read_fact"]])

    def test_stable_session_resume_across_dynamic_turn_instructions_and_history_fallback(self):
        seen_methods: list[str] = []
        seen_prompts: list[str] = []

        class _ResumeClient(_FakeAcpClient):
            def request(self, method, params, *, timeout=None, on_update=None, on_permission=None, session_id=None):
                seen_methods.append(method)
                if method == "session/new":
                    return {"sessionId": "stable-sid-1"}
                if method == "session/resume":
                    return {"sessionId": params["sessionId"]}
                if method == "session/prompt":
                    blocks = params.get("prompt") or []
                    seen_prompts.append("\n".join(b.get("text", "") for b in blocks if b.get("type") == "text"))
                    if on_update:
                        on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "收到"}})
                    return {"stopReason": "end_turn"}
                return {}

        @tool
        def tool_a() -> str:
            """Tool A."""
            return "a"

        @tool
        def tool_b() -> str:
            """Tool B."""
            return "b"

        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _ResumeClient):
            model = AntigravityChatModel(model_name="gemini-helium-high")
            history = [{"role": "user", "text": "上一句聊的是群发"}, {"role": "assistant", "text": "好的"}]
            agent1 = AntigravityAcpAgent(
                model,
                system_prompt="固定流萤人设",
                turn_instructions="本轮路由：抖音工具",
                tools=[tool_a],
                history=history,
                workspace_dir=Path(tmp),
                scope_dir=Path(tmp),
                persist_session=True,
            )
            agent1.invoke({"messages": [HumanMessage(content="第一轮")]})

            # Turn 2 changes dynamic turn_instructions and tools, but stable system_prompt is unchanged.
            agent2 = AntigravityAcpAgent(
                model,
                system_prompt="固定流萤人设",
                turn_instructions="本轮路由：群管理工具",
                tools=[tool_a, tool_b],
                history=history,
                workspace_dir=Path(tmp),
                scope_dir=Path(tmp),
                persist_session=True,
            )
            agent2.invoke({"messages": [HumanMessage(content="发到群里")]})

            self.assertIn("session/new", seen_methods)
            self.assertIn("session/resume", seen_methods)
            # History injected on fresh Turn 1, omitted on resumed Turn 2.
            self.assertIn("上一句聊的是群发", seen_prompts[0])
            self.assertNotIn("上一句聊的是群发", seen_prompts[1])
            self.assertIn("本轮路由：群管理工具", seen_prompts[1])
            self.assertIn("tool_b", seen_prompts[1])

    def test_return_direct_short_circuit_and_max_tool_calls_guard(self):
        @tool(return_direct=True)
        def assistant_services() -> str:
            """Hand off directly."""
            return "转交专用服务"

        @tool
        def ping_tool(n: int) -> str:
            """Ping."""
            return f"pong:{n}"

        # 1. Verify max_tool_calls guard in FireflyMcpServer.
        server = FireflyMcpServer([ping_tool], max_tool_calls=1).start()
        try:
            auth = server.mcp_server_entry["headers"][0]["value"]
            for i in (1, 2):
                req = urllib_request.Request(
                    server.url,
                    data=json.dumps({
                        "jsonrpc": "2.0",
                        "id": i,
                        "method": "tools/call",
                        "params": {"name": "ping_tool", "arguments": {"n": i}},
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": auth},
                    method="POST",
                )
                with urllib_request.urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                if i == 1:
                    self.assertFalse(payload["result"]["isError"])
                else:
                    self.assertTrue(payload["result"]["isError"])
                    self.assertIn("上限", payload["result"]["content"][0]["text"])
        finally:
            server.stop()

        # 2. Verify return_direct tool terminates turn with ToolMessage as final message.
        class _DirectClient(_FakeAcpClient):
            def request(self, method, params, *, timeout=None, on_update=None, on_permission=None, session_id=None):
                if method == "session/new":
                    servers = params.get("mcpServers") or []
                    self._mcp_url = servers[0]["url"]
                    self._mcp_token = servers[0]["headers"][0]["value"]
                    return {"sessionId": "s-direct"}
                if method == "session/prompt":
                    req = urllib_request.Request(
                        self._mcp_url,
                        data=json.dumps({
                            "jsonrpc": "2.0",
                            "id": 7,
                            "method": "tools/call",
                            "params": {"name": "assistant_services", "arguments": {}},
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json", "Authorization": self._mcp_token},
                        method="POST",
                    )
                    with urllib_request.urlopen(req, timeout=5) as resp:
                        resp.read()
                    # Even if model tries to emit trailing text, return_direct keeps ToolMessage last.
                    if on_update:
                        on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "多余解释"}})
                    return {"stopReason": "end_turn"}
                return {}

        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _DirectClient):
            model = AntigravityChatModel(model_name="gemini-helium-low")
            agent = AntigravityAcpAgent(
                model,
                tools=[assistant_services],
                workspace_dir=Path(tmp),
                persist_session=False,
            )
            result = agent.invoke({"messages": [HumanMessage(content="转交")]})
            final_msg = result["messages"][-1]
            self.assertIsInstance(final_msg, ToolMessage)
            self.assertEqual(final_msg.name, "assistant_services")
            self.assertEqual(final_msg.content, "转交专用服务")

    def test_usage_reporting_preserves_model_name_for_token_usage_store(self):
        from contextlib import closing
        import sqlite3
        from fireflyccw.usage import TokenUsageStore

        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _FakeAcpClient):
            store = TokenUsageStore(Path(tmp))
            model = AntigravityChatModel(model_name="gemini-helium-high")
            agent = AntigravityAcpAgent(
                model,
                tools=[],
                workspace_dir=Path(tmp),
                on_usage=store.record_safe,
                persist_session=False,
            )
            agent.invoke({"messages": [HumanMessage(content="测试统计")]})
            with closing(sqlite3.connect(store.path)) as conn:
                row = conn.execute("SELECT model, provider, input_tokens, output_tokens FROM token_usage").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "gemini-helium-high")
            self.assertEqual(row[1], "antigravity")
            self.assertEqual(row[2], 120)
            self.assertEqual(row[3], 40)

    def test_shared_mcp_host_keeps_stable_url_and_token_across_turns(self):
        @tool
        def greet_v1(name: str) -> str:
            """Greet v1."""
            return f"v1:{name}"

        @tool
        def greet_v2(name: str) -> str:
            """Greet v2."""
            return f"v2:{name}"

        route_key = "test-stable-route-1"
        s1 = FireflyMcpServer([greet_v1], route_key=route_key).start()
        url1 = s1.url
        auth1 = s1.mcp_server_entry["headers"][0]["value"]
        try:
            # Unauthorized call must fail with 401.
            unauth = urllib_request.Request(
                url1,
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib_error.HTTPError) as ctx:
                urllib_request.urlopen(unauth, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            call1 = urllib_request.Request(
                url1,
                data=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "greet_v1", "arguments": {"name": "a"}},
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": auth1},
                method="POST",
            )
            with urllib_request.urlopen(call1, timeout=5) as resp:
                body1 = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(body1["result"]["content"][0]["text"], "v1:a")
        finally:
            s1.stop()

        # While idle between turns, tools/list still answers cleanly using cached schemas
        # while tools/call returns an error instead of hanging or refusing connection.
        idle_list = urllib_request.Request(
            url1,
            data=json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": auth1},
            method="POST",
        )
        with urllib_request.urlopen(idle_list, timeout=5) as resp:
            idle_body = json.loads(resp.read().decode("utf-8"))
        self.assertEqual([t["name"] for t in idle_body["result"]["tools"]], ["greet_v1"])

        idle_call = urllib_request.Request(
            url1,
            data=json.dumps({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "greet_v1", "arguments": {"name": "b"}},
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": auth1},
            method="POST",
        )
        with urllib_request.urlopen(idle_call, timeout=5) as resp:
            idle_call_body = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(idle_call_body["result"]["isError"])

        # Turn 2 rebinds onto the exact same URL and token.
        s2 = FireflyMcpServer([greet_v2], route_key=route_key).start()
        try:
            self.assertEqual(s2.url, url1)
            self.assertEqual(s2.mcp_server_entry["headers"][0]["value"], auth1)
            call2 = urllib_request.Request(
                s2.url,
                data=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "greet_v2", "arguments": {"name": "c"}},
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": auth1},
                method="POST",
            )
            with urllib_request.urlopen(call2, timeout=5) as resp:
                body2 = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(body2["result"]["content"][0]["text"], "v2:c")
        finally:
            s2.stop()

    def test_direct_session_pool_reuses_and_rotates_by_turns_chars_and_ttl(self):
        import time as _time
        from fireflyccw.antigravity_acp import _DirectSessionLease, _DirectSessionPool

        pool = _DirectSessionPool(idle_ttl=10.0, max_turns=3, max_chars=1000, max_per_key=2)
        key = (("agy",), "gemini-helium-medium", "/tmp", "hash-1")

        # Empty checkout returns None.
        self.assertIsNone(pool.checkout(key, incoming_chars=100))

        # Checkin and checkout returns the lease and pops it (safe under concurrency).
        now = _time.monotonic()
        pool.checkin(key, _DirectSessionLease(session_id="sid-1", turns=1, last_used_at=now, approx_chars=300))
        leased = pool.checkout(key, incoming_chars=200)
        self.assertIsNotNone(leased)
        self.assertEqual(leased.session_id, "sid-1")
        self.assertIsNone(pool.checkout(key, incoming_chars=200))

        # Exceeding max_chars skips lease so caller opens a fresh session.
        pool.checkin(key, _DirectSessionLease(session_id="sid-2", turns=1, last_used_at=now, approx_chars=850))
        self.assertIsNone(pool.checkout(key, incoming_chars=200))
        # Smaller request still fits.
        small = pool.checkout(key, incoming_chars=100)
        self.assertIsNotNone(small)
        self.assertEqual(small.session_id, "sid-2")

        # Checkin at max_turns is dropped automatically.
        pool.checkin(key, _DirectSessionLease(session_id="sid-3", turns=3, last_used_at=now, approx_chars=100))
        self.assertIsNone(pool.checkout(key, incoming_chars=10))

        # Expired TTL lease is dropped on checkout.
        pool.checkin(key, _DirectSessionLease(session_id="sid-4", turns=1, last_used_at=now - 30.0, approx_chars=100))
        self.assertIsNone(pool.checkout(key, incoming_chars=10))

    def test_rolling_session_reuses_and_rotates_by_turns_and_ttl(self):
        import time as _time

        seen_methods: list[tuple[str, str]] = []
        counter = [0]

        class _RollingClient(_FakeAcpClient):
            def request(self, method, params, *, timeout=None, on_update=None, on_permission=None, session_id=None):
                if method == "session/new":
                    counter[0] += 1
                    sid = f"roll-sid-{counter[0]}"
                    seen_methods.append((method, sid))
                    return {"sessionId": sid}
                if method == "session/resume":
                    sid = params["sessionId"]
                    seen_methods.append((method, sid))
                    return {"sessionId": sid}
                if method == "session/prompt":
                    if on_update:
                        on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": '{"action":"skip"}'}})
                    return {"stopReason": "end_turn"}
                return {}

        with tempfile.TemporaryDirectory() as tmp, patch("fireflyccw.antigravity_acp.AntigravityAcpClient", _RollingClient):
            root = Path(tmp)
            model = AntigravityChatModel(model_name="gemini-helium-medium")

            # Turn 1 -> session/new (turns=1), Turn 2 -> session/resume (turns=2), Turn 3 -> rotates to session/new!
            for i in range(3):
                agent = AntigravityAcpAgent(
                    model,
                    mode="chat",
                    system_prompt="规则",
                    tools=[],
                    workspace_dir=root,
                    scope_dir=root,
                    persist_session=True,
                    session_max_turns=2,
                    session_idle_ttl=240.0,
                    rolling_isolation_hint=True,
                )
                agent.invoke({"messages": [HumanMessage(content=f"唤醒 {i}")]})

            self.assertEqual(
                seen_methods,
                [
                    ("session/new", "roll-sid-1"),
                    ("session/resume", "roll-sid-1"),
                    ("session/new", "roll-sid-2"),
                ],
            )

            # Backdate last_used_at beyond TTL -> Turn 4 must rotate to a fresh session.
            meta_path = root / "acp-session.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["last_used_at"] = _time.time() - 500.0
            meta_path.write_text(json.dumps(meta), encoding="utf-8")

            agent4 = AntigravityAcpAgent(
                model,
                mode="chat",
                system_prompt="规则",
                tools=[],
                workspace_dir=root,
                scope_dir=root,
                persist_session=True,
                session_max_turns=2,
                session_idle_ttl=240.0,
                rolling_isolation_hint=True,
            )
            agent4.invoke({"messages": [HumanMessage(content="超时唤醒")]})
            self.assertEqual(seen_methods[-1], ("session/new", "roll-sid-3"))


if __name__ == "__main__":
    unittest.main()
