"""Phase 3 coverage for code memory, context chips, sub-modes and Git review."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from fireflyccw.coding.context import render_context_refs, search_context_items
from fireflyccw.coding.tools import resolve_path
from fireflyccw.conversation.window import ConversationBridge, RequestWorker
from fireflyccw.memory.bridge import MemoryBridge
from fireflyccw.memory.code_ledger import (
    CodeLedger, GuardrailLockedError, code_ledger_path, open_code_ledger,
)
from fireflyccw.memory.middleware import CodeMemoryMiddleware
from fireflyccw.review.bridge import ReviewBridge
from fireflyccw.review import store as review_store
from fireflyccw.review.store import ReviewStore
from fireflyccw.runtime import open_agent
from fireflyccw.smoke import OfflineModel


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    return application


def test_code_ledger_crud_search_locks_and_repo_instruction_files(tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("先运行 uv run pytest。\n", encoding="utf-8")
    (workspace / "CLAUDE.md").write_text("保持 Python 3.12 兼容。\n", encoding="utf-8")
    with CodeLedger(code_ledger_path(tmp_path, "repo")) as ledger:
        command = ledger.upsert_entry("command", "测试", "uv run pytest -q", actor="user")
        assert ledger.search_entries("pytest")[0]["id"] == command["id"]
        guardrail = ledger.upsert_entry(
            "guardrail", "禁止改动", "不要修改 migrations 目录", locked=True, actor="user",
        )
        with pytest.raises(GuardrailLockedError):
            ledger.upsert_entry("guardrail", "禁止改动", "覆盖红线", actor="agent")
        with pytest.raises(GuardrailLockedError):
            ledger.delete_entry(guardrail["id"], actor="agent")
        edited = ledger.upsert_entry(
            "guardrail", "禁止改动", "只允许新增迁移", actor="user", entry_id=guardrail["id"],
        )
        assert not edited["locked"]
        edited = ledger.set_locked(edited["id"], True)
        assert edited["locked"]
        unlocked = ledger.set_locked(edited["id"], False)
        assert not unlocked["locked"]
        assert ledger.delete_entry(edited["id"], actor="user")
        assert {item["name"] for item in ledger.detect_repo_instructions(workspace)} == {
            "AGENTS.md", "CLAUDE.md",
        }
        link = workspace / "LINK.md"
        try:
            link.symlink_to(workspace / "AGENTS.md")
        except (OSError, NotImplementedError):
            pass
        else:
            assert ledger._safe_instruction_file(workspace, "LINK.md", 100) is None


def test_code_memory_middleware_is_request_local(tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("仓库规则：先读后改。", encoding="utf-8")
    with open_code_ledger(tmp_path, "repo") as ledger:
        ledger.upsert_entry("guardrail", "锁定红线", "不得删除用户数据", locked=True, actor="user")
    request = ModelRequest(
        model=OfflineModel(),
        messages=[HumanMessage(content="修复测试", id="u1")],
        system_message=SystemMessage(content="基础系统提示"),
    )
    result = CodeMemoryMiddleware(tmp_path, "repo", workspace_root=workspace).wrap_model_call(
        request, lambda value: value
    )
    assert "先读后改" in result.system_message.content
    assert "不得删除用户数据" in result.system_message.content
    assert result.messages is request.messages
    assert request.system_message.content == "基础系统提示"
    assert not (tmp_path / "code" / "repo" / "checkpoints.sqlite").exists()


def test_memory_bridge_code_crud(tmp_path, app):
    owner = ConversationBridge(None, root=tmp_path / "data", model_factory=lambda _: OfflineModel())
    project = owner.store.create_project(name="repo", mode="code")
    owner.mode = "code"
    owner.active_projects["code"] = project["id"]
    owner.active["code"] = owner.store.create("code", project_id=project["id"])
    memory = MemoryBridge(owner)
    try:
        saved = json.loads(memory.upsertCodeMemory("command", "测试", "uv run pytest -q", True))
        assert saved["ok"]
        entry_id = saved["result"]["id"]
        snapshot = json.loads(memory.codeSnapshot())
        assert snapshot["counts"]["command"] == 1
        assert json.loads(memory.setCodeMemoryLocked(entry_id, False))["ok"]
        assert json.loads(memory.deleteCodeMemory(entry_id))["ok"]
    finally:
        owner.stop_memory()
        owner.store.close()


class FileMutationModel(BaseChatModel):
    operation: str = "write_file"
    bound_tools: set[str] = Field(default_factory=set, exclude=True)

    @property
    def _llm_type(self):
        return "phase3-file-mutation"

    def bind_tools(self, tools, **kwargs):
        self.bound_tools.update(tool.name for tool in tools)
        return self

    def get_num_tokens_from_messages(self, messages, tools=None):
        return sum(len(str(message.content)) for message in messages)

    def _generate(self, messages, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="完成"))])
        args = {"file_path": "/main.py", "content": "changed\n"}
        if self.operation == "edit_file":
            args = {"file_path": "/main.py", "old_string": "original", "new_string": "changed"}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content="", tool_calls=[{
                "name": self.operation, "args": args, "id": "mutation", "type": "tool_call",
            }],
        ))])


@pytest.mark.parametrize("mode", ["plan", "review"])
@pytest.mark.parametrize("operation", ["write_file", "edit_file"])
def test_readonly_code_modes_deny_file_mutations(tmp_path, mode, operation):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "main.py").write_text("original", encoding="utf-8")
    model = FileMutationModel(operation=operation)
    with open_agent(
        "code", project="repo", session=mode, model=model, data_root=tmp_path / "data",
        workspace_dir=workspace, code_mode=mode, enable_web_search=False,
    ) as (agent, config):
        agent.invoke({"messages": [{"role": "user", "content": "请处理"}]}, config)
        assert "run_command" not in model.bound_tools
    assert (workspace / "main.py").read_text(encoding="utf-8") == "original"
    assert not (workspace / "new.py").exists()


def test_code_context_search_render_and_traversal_rejection(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "main.py").write_text("needle = 1\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "README.md").write_text("docs", encoding="utf-8")
    items = search_context_items(root, "main")
    assert any(item["kind"] == "file" and item["path"] == "src/main.py" for item in items)
    assert search_context_items(root, "main", has_terminal=True, limit=1) == items
    assert search_context_items(root, kind="folder", limit=1)[0]["kind"] == "folder"
    assert search_context_items(root, "src\\main", kind="file") == items
    rendered = render_context_refs(
        [
            {"kind": "file", "path": "src/main.py"},
            {"kind": "folder", "path": "docs"},
            {"kind": "terminal", "path": ""},
        ],
        workspace_root=root,
        terminal_logs=[{"command": "pytest", "status": "failed", "output_tail": "failed"}],
    )
    assert "needle = 1" in rendered and "README.md" in rendered and "pytest" in rendered
    report = []
    (root / "long.py").write_text("x" * 9000, encoding="utf-8")
    bounded = render_context_refs(
        [{"kind": "file", "path": name} for name in ("src/main.py", "gone.py", "long.py", "docs/README.md")],
        workspace_root=root, max_total_chars=500, report=report,
    )
    assert len(bounded) <= 500
    assert [ref["inclusion"] for ref in report] == ["included", "unavailable", "partial", "omitted"]
    with pytest.raises(ValueError):
        resolve_path(root, "../outside")


def test_code_context_refs_redact_secrets(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "secret.txt").write_text(
        "password=hidden\npostgres://user:pass@host/db\n", encoding="utf-8",
    )
    rendered = render_context_refs(
        [
            {"kind": "file", "path": "secret.txt"},
            {"kind": "terminal", "path": ""},
        ],
        workspace_root=root,
        terminal_logs=[{
            "command": "cat secret.txt",
            "status": "completed",
            "output_tail": "Bearer abcdefghijkl password=terminal-secret",
        }],
    )
    assert "[REDACTED]" in rendered
    assert "hidden" not in rendered
    assert "terminal-secret" not in rendered
    assert "user:pass@" not in rendered


@pytest.fixture
def code_bridge(tmp_path, app):
    owner = ConversationBridge(None, root=tmp_path / "data", model_factory=lambda _: OfflineModel())
    project = owner.store.create_project(name="repo", mode="code")
    owner.mode = "code"
    owner.active_projects["code"] = project["id"]
    owner.active["code"] = owner.store.create("code", project_id=project["id"])
    owner.review_bridge = ReviewBridge(owner, owner)
    yield owner
    if owner.worker is not None:
        owner.worker.wait(5000)
    owner.stop_memory()
    owner.store.close()
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_conversation_code_slots_and_slash_actions(code_bridge):
    bridge = code_bridge
    assert json.loads(bridge.snapshot())["code_context_refs"] == []
    bridge.setCodeMode("review")
    bridge.setCodeWebSearch(False)
    assert bridge.code_mode == "review" and bridge.code_web_search is False
    workspace = bridge.root / "code" / bridge.active_project / "files"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "main.py").write_text("x = 1", encoding="utf-8")
    added = json.loads(bridge.addCodeContextRef("file", "main.py", "入口"))
    assert added["ok"]
    assert json.loads(bridge.addCodeContextRef("file", "../outside"))["ok"] is False
    assert json.loads(bridge.addCodeContextRef("file", "main.py"))["ref"]["id"] == added["ref"]["id"]
    bridge.send("/plan")
    assert bridge.code_mode == "plan"
    assert bridge.busy_id is None
    with patch.object(bridge, "start_request") as start:
        bridge.send("/review")
        assert bridge.code_mode == "review"
        assert any(ref["kind"] == "git_diff" for ref in bridge._code_context_refs[bridge.active["code"]])
        bridge.send("/test custom test")
        assert bridge.code_mode == "implement"
        bridge.send("/fix")
        assert bridge.code_mode == "debug"
        assert start.call_count == 3
    bridge.clearCodeContextRefs()
    assert json.loads(bridge.snapshot())["code_context_refs"] == []
    bridge.addCodeContextRef("git_diff")
    ref_id = json.loads(bridge.snapshot())["code_context_refs"][0]["id"]
    bridge.removeCodeContextRef(ref_id)
    assert json.loads(bridge.snapshot())["code_context_refs"] == []


class CodeMemoryModel(BaseChatModel):
    bound_tools: set[str] = Field(default_factory=set, exclude=True)

    @property
    def _llm_type(self):
        return "phase3-code-memory"

    def bind_tools(self, tools, **kwargs):
        self.bound_tools.update(tool.name for tool in tools)
        return self

    def get_num_tokens_from_messages(self, messages, tools=None):
        return sum(len(str(message.content)) for message in messages)

    def _generate(self, messages, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="已保存"))])
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content="", tool_calls=[{
                "name": "save_code_memory",
                "args": {"kind": "pitfall", "title": "测试坑", "content": "先运行测试"},
                "id": "save-memory", "type": "tool_call",
            }],
        ))])


def test_code_retry_and_compact_leave_draft_refs_intact(code_bridge):
    bridge = code_bridge
    key = bridge.active["code"]
    with patch.object(RequestWorker, "start"):
        bridge.setCodeMode("review")
        bridge.setCodeWebSearch(False)
        bridge.addCodeContextRef("git_diff")
        bridge.send("检查改动")
        message = bridge.store.messages(key)[0]
        assert message["code_context_refs"] == bridge.worker.code_context_refs
        bridge.result(key, message["id"], "", "离线")
        bridge.worker = None
        bridge.setCodeMode("implement")
        bridge.setCodeWebSearch(True)
        bridge.addCodeContextRef("terminal")
        bridge.retry(message["id"])
        assert bridge.worker.code_mode == "review" and not bridge.worker.code_web_search
        assert bridge.code_mode == "implement" and bridge.code_web_search
        assert [ref["kind"] for ref in bridge.worker.code_context_refs] == ["git_diff"]
        bridge.worker = None
        bridge.send("/compact")
        assert not bridge.worker.code_context_refs
        assert [ref["kind"] for ref in bridge._code_context_refs[key]] == ["terminal"]
        bridge.worker = None


def test_conversation_consumes_code_refs_and_emits_memory_update(code_bridge):
    bridge = code_bridge
    key = bridge.active["code"]
    bridge.addCodeContextRef("git_diff")
    with patch.object(RequestWorker, "start"):
        bridge.start_request(key, 0, "inspect", OfflineModel())
    assert key not in bridge._code_context_refs
    bridge.worker = None

    emitted = []
    worker = RequestWorker(
        bridge.store.get(key), "inspect", CodeMemoryModel(), bridge.root, bridge,
        message_id=0, attachments=[], code_mode="implement", project_name="repo",
    )
    worker.memoryUpdated.connect(emitted.append)
    text, error = worker._request(None)
    assert not error and text == "已保存"
    assert emitted == [f"code:{bridge.active_project}"]


def test_review_git_working_tree_diff_and_bridge_snapshot(tmp_path, app):
    if shutil.which("git") is None:
        pytest.skip("Git is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *args: subprocess.run(
        [shutil.which("git"), "-C", str(repo), *args],
        check=True, capture_output=True,
    )
    run("init")
    (repo / "modified.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "deleted.py").write_text("gone\n", encoding="utf-8")
    run("add", ".")
    run("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-m", "initial")
    (repo / "modified.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "deleted.py").unlink()
    (repo / "added.py").write_text("new\n", encoding="utf-8")
    store = ReviewStore(tmp_path / "data", "repo", files_root=repo, mode="code")
    with patch.object(review_store.subprocess, "run", wraps=review_store.subprocess.run) as git_run:
        payload = store.git_working_tree_diff()
    commands = [call.args[0] for call in git_run.call_args_list]
    assert any("cat-file" in command for command in commands)
    assert not any("show" in command for command in commands)
    assert {item["path"] for item in payload["files"]} == {
        "modified.py", "deleted.py", "added.py",
    }

    owner = ConversationBridge(None, root=tmp_path / "bridge-data", model_factory=lambda _: OfflineModel())
    project = owner.store.create_project(name="repo", mode="code", workspace_path=repo)
    owner.mode = "code"
    owner.active_projects["code"] = project["id"]
    owner.review_bridge = ReviewBridge(owner, owner)
    try:
        snapshot = json.loads(owner.review_bridge.gitDiffSnapshot())
        assert {item["path"] for item in snapshot["files"]} == {
            "modified.py", "deleted.py", "added.py",
        }
    finally:
        owner.stop_memory()
        owner.store.close()


def test_review_git_diff_strips_repo_prefix_for_nested_workspace(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("Git is not installed")
    repo = tmp_path / "repo"
    workspace = repo / "FireFlyCCW"
    workspace.mkdir(parents=True)
    run = lambda *args: subprocess.run(
        [shutil.which("git"), "-C", str(repo), *args], check=True, capture_output=True,
    )
    (workspace / "nested.py").write_text("value = 1\n", encoding="utf-8")
    (repo / "outside.py").write_text("ignored = 1\n", encoding="utf-8")
    run("init")
    run("add", ".")
    run("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "initial")
    (workspace / "nested.py").write_text("value = 2\n", encoding="utf-8")

    payload = ReviewStore(tmp_path / "data", "repo", files_root=workspace, mode="code").git_working_tree_diff()
    assert [item["path"] for item in payload["files"]] == ["nested.py"]
    assert payload["files"][0]["before"] == "value = 1\n"
    assert payload["files"][0]["after"].startswith("value = 2")
