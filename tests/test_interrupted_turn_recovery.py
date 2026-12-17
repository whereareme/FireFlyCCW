"""Interrupted tool turns resume from the checkpoint and replace one UI error."""

import ssl
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import httpx
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_openai.chat_models.base import OpenAIConnectionError, OpenAIStreamServerError
from openai import BadRequestError
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.window import ConversationBridge, RequestWorker


REQUEST = httpx.Request("POST", "https://example.invalid/v1")
WRITE = ("updates", {"model": {"messages": [AIMessage(
    id="model-1", content="<think>准备写入</think>", tool_calls=[{
        "id": "write", "name": "write_file", "args": {"file_path": "pelican.html"},
    }],
)]}})
TOOL_RESULT = ToolMessage(content="ok", tool_call_id="write")
WRITTEN = ("updates", {"tools": {"messages": [TOOL_RESULT]}})
FINAL = ("updates", {"model": {"messages": [AIMessage(id="model-2", content="已完成")]}})


class Agent:
    def __init__(self, *attempts, pending=True, values=None):
        self.attempts = iter(attempts)
        self.inputs = []
        self.state = SimpleNamespace(next=("model",) if pending else (), values=values)

    def get_state(self, config):
        return self.state

    def stream(self, stream_input, config, **kwargs):
        self.inputs.append(stream_input)
        for event in next(self.attempts):
            if isinstance(event, Exception):
                raise event
            yield event


def request(tmp_path, agent, *, cancel=False, **kwargs):
    worker = RequestWorker({"id": "test", "mode": "code"}, "写文件", object(), tmp_path, None,
                           message_id=7, attachments=[], **kwargs)
    snapshots = []
    worker.progressed.connect(lambda key, mid, value, force: snapshots.append(value))
    with patch("fireflyccw.conversation.window.open_agent", return_value=nullcontext((agent, {}))), \
            patch.object(worker.cancel_event, "wait", return_value=False) as wait:
        if cancel:
            wait.side_effect = lambda timeout: worker.cancel_event.set()
        result = worker._request(None)
    return result, snapshots[-1], wait.call_args_list


@pytest.mark.parametrize("failure", [
    OpenAIConnectionError(request=REQUEST),
    OpenAIStreamServerError("disconnected", REQUEST, body=None),
    httpx.RemoteProtocolError("incomplete chunked read"),
])
def test_resume_after_write_retains_trace_and_discards_partial_reply(tmp_path, failure):
    def chunk(text):
        return "messages", (AIMessageChunk(id="model-2", content=text), {"langgraph_node": "model"})

    agent = Agent([WRITE, WRITTEN, chunk("未完成<"), failure], [chunk("已完成")], pending=False)
    result, trace, waits = request(tmp_path, agent)
    assert result == ("已完成", "")
    assert agent.inputs[0]["messages"][0].id == "ui-7"
    assert agent.inputs[1:] == [None]
    assert waits == [call(0.6)]
    assert "准备写入" in trace["reasoning"]
    assert [(s["tool"], s["status"]) for s in trace["steps"]] == [("write_file", "done")]


def test_drop_before_summary_resumes_pending_model_without_replaying_write(tmp_path):
    agent = Agent([WRITE, WRITTEN, OpenAIConnectionError(request=REQUEST)], [FINAL])
    result, trace, waits = request(tmp_path, agent)
    assert result == ("已完成", "") and waits == [call(0.6)]
    assert agent.inputs[1:] == [None]
    assert trace["reasoning"].strip() == "准备写入"
    assert [(s["id"], s["status"]) for s in trace["steps"]] == [("write", "done")]


@pytest.mark.parametrize("cause", [
    ConnectionRefusedError(), ssl.SSLError(),
    BadRequestError("invalid", response=httpx.Response(400, request=REQUEST), body=None),
])
def test_permanent_failure_after_write_is_not_retried(tmp_path, cause):
    error = OpenAIConnectionError(request=REQUEST)
    error.__cause__ = cause
    agent = Agent([WRITE, WRITTEN, error])
    result, _, waits = request(tmp_path, agent)
    assert result[1] and len(agent.inputs) == 1 and not waits


def test_cold_failure_does_not_extend_sdk_retry_budget(tmp_path):
    agent = Agent([OpenAIConnectionError(request=REQUEST)], pending=False)
    result, _, waits = request(tmp_path, agent)
    assert result[1] and len(agent.inputs) == 1 and not waits


def test_pending_node_allows_two_retries_without_new_events(tmp_path):
    agent = Agent(*([OpenAIConnectionError(request=REQUEST)] for _ in range(3)))
    result, _, waits = request(tmp_path, agent)
    assert result[1] and agent.inputs[1:] == [None, None]
    assert waits == [call(0.6), call(1.2)]


def test_cancel_during_backoff_stops_resume(tmp_path):
    agent = Agent([WRITE, WRITTEN, OpenAIConnectionError(request=REQUEST)])
    result, _, waits = request(tmp_path, agent, cancel=True)
    assert result == ("", "请求已取消。")
    assert len(agent.inputs) == 1 and waits == [call(0.6)]


@pytest.mark.parametrize("pending,values,resume", [
    (True, {"messages": [HumanMessage(id="ui-7", content="写文件"), TOOL_RESULT]}, True),
    (True, {"messages": [HumanMessage(id="ui-7", content="写文件"), HumanMessage(id="ui-8", content="下一轮")]}, False),
    (False, {"messages": [HumanMessage(id="ui-7", content="写文件")]}, False),
    (True, {"messages": []}, False),
    (True, {}, True),
    (True, None, True),
    (True, OSError("checkpoint unavailable"), False),
])
def test_manual_retry_checks_pending_and_latest_human(tmp_path, pending, values, resume):
    if isinstance(values, dict) and values.get("messages"):
        values = {**values, "todos": [{"content": "核对文件", "status": "in_progress"}]}
    agent = Agent([FINAL], pending=pending, values=values)
    if isinstance(values, Exception):
        agent.get_state = Mock(side_effect=values)
    result, trace, _ = request(tmp_path, agent, is_retry=True, code_rubric_enabled=True)
    assert result == ("已完成", "")
    assert trace["todos"] == (values.get("todos", []) if resume and isinstance(values, dict) else [])
    if resume:
        assert agent.inputs == [None]
    else:
        assert agent.inputs[0]["messages"][0].id == "ui-7"
        assert agent.inputs[0]["rubric"]


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(RequestWorker, "start", Mock())
    owner = ConversationBridge(None, root=tmp_path, model_factory=lambda mode: object())
    owner.selectConversation(owner.store.create("code"))
    yield owner
    owner.stream_timer.stop()
    owner.shutdown_background_processes()
    owner.stop_memory()
    owner.store.close()
    owner.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("error", ["", "再次中断"])
def test_bridge_replaces_error_only_at_result_and_keeps_prior_work(bridge, error):
    key = bridge.active["code"]
    store = bridge.store
    mid = store.submit(key, "写文件")
    store.set_message_status(key, mid, "failed")
    review = {"run_id": "previous", "files": [{"path": "pelican.html", "added_lines": 361, "deleted_lines": 0}]}
    step = {"id": "write", "tool": "write_file", "status": "done"}
    previous = {"steps": [step], "reasoning": "准备写入", "duration_ms": 249000}
    old_id = store.append(key, "error", "连接中断", thinking=previous, review=review)
    assert not store.delete_message("other-session", old_id)
    bridge.retry(mid)
    run = bridge._runs[key]
    assert run.worker.is_retry
    assert store.messages(key)[1]["id"] == old_id
    if not error:
        run.review_summary = {"files": []}
        run.worker.progressed.emit(key, mid, {
            "reasoning": "核对结果", "duration_ms": 1700,
            "steps": [step, {"id": "check", "tool": "read_file", "status": "done"}],
        }, True)
    run.worker.completed.emit(key, mid, "" if error else "已完成", error)
    run.worker.finished.emit()
    user, answer = store.messages(key)
    assert user["status"] == ("failed" if error else "sent")
    assert answer["id"] != old_id and answer["role"] == ("error" if error else "assistant")
    assert answer["content"] == (error or "已完成")
    assert answer["review"] == review
    trace = answer["thinking"]
    assert [s["id"] for s in trace["steps"]] == (["write"] if error else ["write", "check"])
    assert trace["reasoning"].split() == (["准备写入"] if error else ["准备写入", "核对结果"])
    assert trace["duration_ms"] == (249000 if error else 250700)
