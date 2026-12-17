import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QSettings
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

from fireflyccw.preferences import CODE_DEFAULT_MODES, PreferencesBridge
from fireflyccw.thinking import ThinkingStream, bounded_thinking, tool_step
from fireflyccw.conversation import window as conversation_window
from fireflyccw.conversation.window import RequestWorker


def _app():
    return QApplication.instance() or QApplication([])


def test_code_preferences_defaults_validation_and_subset_persistence(tmp_path):
    _app()
    bridge = PreferencesBridge(None, root=Path(tmp_path))
    defaults = bridge.current()
    assert defaults["code_default_mode"] == "implement"
    assert defaults["code_permission_mode"] == "request_review"
    assert defaults["code_default_web_search"] is False
    assert defaults["code_protect_sensitive_files"] is True
    assert defaults["code_subagents_enabled"] is True
    assert defaults["code_rubric_enabled"] is False
    assert defaults["code_load_agents_md"] is False
    assert defaults["code_discover_workspace_skills"] is True

    assert json.loads(bridge.setValue("code_default_mode", "debug"))["ok"]
    assert json.loads(bridge.setValue("code_default_web_search", "true"))["ok"]
    assert not json.loads(bridge.setValue("code_default_mode", "bad"))["ok"]
    assert not json.loads(bridge.setValue("code_rubric_enabled", "yes"))["ok"]
    assert CODE_DEFAULT_MODES == {"implement", "plan", "debug", "review"}

    result = json.loads(bridge.setCodeSettings(json.dumps({
        "code_permission_mode": "turbo",
        "code_protect_sensitive_files": False,
        "code_rubric_enabled": True,
    })))
    assert result["ok"]
    assert bridge.current()["code_permission_mode"] == "turbo"
    assert bridge.current()["code_protect_sensitive_files"] is False
    assert bridge.current()["code_rubric_enabled"] is True
    assert bridge.current()["code_default_mode"] == "debug"

    before = bridge.current()
    assert not json.loads(bridge.setCodeSettings(json.dumps({"code_default_mode": "invalid"})))["ok"]
    assert bridge.current() == before
    with patch.object(bridge.settings, "status", return_value=QSettings.Status.AccessError):
        assert not json.loads(bridge.setCodeSettings(json.dumps({"code_default_mode": "plan"})))["ok"]
    assert bridge.current() == before


def test_thinking_stream_subgraphs_todos_and_safe_step_details():
    stream = ThinkingStream()
    stream.consume("updates", {"model": {"messages": [AIMessage(
        content="", tool_calls=[{
            "name": "task",
            "args": {"subagent_type": "explorer", "description": "检索路由实现"},
            "id": "task-1",
        }, {
            "name": "write_todos",
            "args": {"todos": [{"content": "检查", "status": "pending"}]},
            "id": "todos-1",
        }],
    )]}})
    stream.consume("messages", (
        AIMessageChunk(content="root answer", id="root"),
        {"langgraph_node": "model"},
    ))
    stream.consume("updates", {
        "model": {
            "messages": [AIMessage(content="subagent chatter", tool_calls=[{
                "name": "delete", "args": {"path": "secret.txt"}, "id": "delete-1",
            }, {
                "name": "write_todos", "args": {"todos": [{"content": "子任务", "status": "pending"}]},
                "id": "nested-plan",
            }])],
            "todos": [{"content": "子代理内部待办不应覆盖主任务", "status": "pending"}],
        },
    }, namespace=("tools:uuid-1",))
    assert stream.snapshot()["todos"][0]["content"] == "检查"
    stream.consume("updates", {"tools": {"messages": [
        ToolMessage(content="done", tool_call_id="delete-1"),
    ]}}, namespace=("tools:uuid-1",))
    stream.consume("updates", {
        "todos": [{"content": "完成", "status": "in_progress"}],
        "_rubric_status": "running",
        "_rubric_iterations": 2,
    })

    snap = stream.snapshot()
    assert snap["content"] == "root answer"
    assert snap["todos"] == [{"content": "完成", "status": "in_progress"}]
    assert snap["rubric"] == {"status": "running", "iterations": 2}
    task = next(step for step in snap["steps"] if step["tool"] == "task")
    delete = next(step for step in snap["steps"] if step["tool"] == "delete")
    assert task["detail"] == "explorer · 检索路由实现"
    assert delete["detail"] == "secret.txt"
    assert delete["subgraph"] is True
    assert delete["agent_label"] == "explorer"
    assert delete["status"] == "done"
    saved = bounded_thinking(snap)
    assert saved["todos"] == snap["todos"]
    assert next(step for step in saved["steps"] if step["tool"] == "delete")["agent_label"] == "explorer"
    assert tool_step({"name": "write_todos", "args": {"todos": [{}, {}]}})["detail"] == "共 2 项任务"


def test_request_worker_forwards_harness_preferences_and_subgraphs(tmp_path):
    _app()
    calls = {}

    class Agent:
        def stream(self, stream_input, config, *, stream_mode, subgraphs):
            calls["subgraphs"] = subgraphs
            yield ("updates", {"model": {"messages": [AIMessage(content="ok")]}})

    @contextmanager
    def fake_open_agent(mode, **kwargs):
        calls.update(kwargs)
        yield Agent(), {}

    item = {"id": "conversation", "mode": "code", "project_id": None}
    worker = RequestWorker(
        item, "hello", object(), Path(tmp_path), None, message_id=1, attachments=[],
        code_mode="debug", code_web_search=False, code_subagents_enabled=False,
        code_protect_sensitive_files=False, code_load_agents_md=True,
        code_discover_workspace_skills=False, code_rubric_enabled=True,
    )
    with patch.object(conversation_window, "open_agent", fake_open_agent):
        text, error = worker._request(None)
    assert not error and text == "ok"
    assert calls["code_subagents_enabled"] is False
    assert calls["code_protect_sensitive_files"] is False
    assert calls["code_load_agents_md"] is True
    assert calls["code_discover_workspace_skills"] is False
    assert calls["code_rubric_enabled"] is True
    assert calls["subgraphs"] is True
