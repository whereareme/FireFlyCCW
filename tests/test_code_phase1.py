"""Offline coverage of code-mode storage, tools, runtime and Qt bridges."""

import copy
import json
import os
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThreadPool, Qt
from PySide6.QtWidgets import QApplication

from fireflyccw.api_profiles import ApiProfiles
from fireflyccw.coding.tools import coding_tools
from fireflyccw.conversation.store import ConversationStore
from fireflyccw.conversation.window import ConversationBridge, RequestWorker
from fireflyccw.preferences import PreferencesBridge
from fireflyccw.review.bridge import ReviewBridge
from fireflyccw.review.store import ReviewStore
from fireflyccw.runtime import (
    PROMPTS,
    _SCREEN_MODEL_CACHE,
    _SCREEN_MODEL_CAPABILITIES,
    _SCREEN_MODEL_KEYS,
    _screen_model_key,
    _sync_packaged_skill,
    clear_screen_model_cache,
    make_model,
    make_screen_companion_model,
    open_agent,
)
from fireflyccw.settings import SettingsBridge
from fireflyccw.smoke import OfflineModel
from fireflyccw.usage import TokenUsageStore, _location


@pytest.fixture(scope="module")
def app():
    if QApplication.instance() is None:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    return application


@pytest.fixture
def store(tmp_path):
    value = ConversationStore(tmp_path / ".fireflycw")
    yield value
    value.close()


def until(app, predicate):
    deadline = time.monotonic() + 15
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert predicate(), "Offline worker did not finish"


@pytest.fixture
def bridge(tmp_path, app):
    owner = QObject()
    value = ConversationBridge(owner, root=tmp_path / "data", model_factory=lambda _: OfflineModel())
    value.review_bridge = ReviewBridge(value, owner)
    yield value
    if value.worker is not None:
        until(app, lambda: value.worker is None)
    value.stop_memory()
    value.review_bridge.timer.stop()
    QThreadPool.globalInstance().waitForDone()
    app.processEvents()
    value.store.close()
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_projects_mode_migrates_existing_database(tmp_path):
    root = tmp_path / "old"
    root.mkdir()
    with sqlite3.connect(root / "conversations.sqlite") as db:
        db.executescript("""
            CREATE TABLE projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL,
                workspace_path TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            );
            INSERT INTO projects(id, name) VALUES ('legacy', '旧项目');
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY, mode TEXT NOT NULL, title TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT ''
            );
            INSERT INTO conversations(id, mode, title) VALUES ('old-session', 'writing', '旧会话');
        """)
    for _ in range(2):
        value = ConversationStore(root)
        try:
            assert value.get_project("legacy")["mode"] == "writing"
            assert value.get_project("old-session")["mode"] == "writing"
            assert value.get("old-session")["project_id"] == "old-session"
            assert value.list_projects(mode="code") == []
            assert "projects_mode" in {row["name"] for row in value.db.execute("PRAGMA index_list(projects)")}
        finally:
            value.close()


def test_project_workspace_and_deletion_isolation(store, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "main.py"
    source.write_bytes(b"keep\r\n")
    writing = store.create_project(workspace_path=repo)
    code = store.create_project(workspace_path=repo, mode="code")
    assert writing["id"] != code["id"]
    assert store.create_project(workspace_path=repo, mode="code")["id"] == code["id"]
    assert store.find_project_by_workspace(repo)["id"] == writing["id"]
    assert store.find_project_by_workspace(repo, mode="code")["id"] == code["id"]
    sessions = {}
    for mode, project in (("writing", writing), ("code", code)):
        sessions[mode] = store.create(mode, project_id=project["id"])
        assert store.workspace_dir(sessions[mode]) == repo.resolve()
        assert [item["id"] for item in store.list_projects(mode=mode)] == [project["id"]]
        folder = store.root / mode / project["id"]
        folder.mkdir(parents=True)
        (folder / "marker").write_bytes(mode.encode())
    with pytest.raises(ValueError, match="模式"):
        store.create("code", project_id=writing["id"])
    rebound = tmp_path / "rebound"
    rebound.mkdir()
    store.set_workspace(sessions["code"], rebound)
    assert store.workspace_dir(sessions["writing"]) == repo.resolve()
    assert store.workspace_dir(sessions["code"]) == rebound.resolve()
    # Even an identically named writing scope must survive code project deletion.
    other_scope = store.root / "writing" / code["id"]
    other_scope.mkdir()
    (other_scope / "marker").write_bytes(b"writing")
    store.delete_project(code["id"])
    assert not (store.root / "code" / code["id"]).exists()
    assert (other_scope / "marker").read_bytes() == b"writing"
    assert (store.root / "writing" / writing["id"] / "marker").read_bytes() == b"writing"
    assert source.read_bytes() == b"keep\r\n"
    assert store.get(sessions["writing"])["mode"] == "writing"
    with pytest.raises(ValueError):
        store.get(sessions["code"])


def save_profile(settings):
    result = json.loads(settings.save(json.dumps({
        "name": "Offline", "provider": "openai", "base_url": "https://example.invalid/v1",
        "api_key": "sk-offline-only", "system_role": "system",
        "models": [
            {"id": "chat-model", "context_window": 64000, "context_source": "manual"},
            {"id": "writing-model", "context_window": 128000, "context_source": "manual"},
            {"id": "code-model", "context_window": 200000, "context_source": "manual"},
            {"id": "gpt-4.1-mini"},
        ],
        "selections": {
            "chat": {"model": "chat-model"}, "writing": {"model": "writing-model"},
        },
    })))
    assert result["ok"], result
    return result["profile_id"]


def test_settings_code_selection_fallback_and_v3_load(tmp_path, app):
    settings = SettingsBridge(None, path=tmp_path / ".env", environ={})
    profile_id = save_profile(settings)
    profiles = settings.profiles
    # A real saved v3 file with no code selection must remain loadable.
    assert "code" not in json.loads(profiles.path.read_text(encoding="utf-8"))["selections"]
    profiles = ApiProfiles(profiles.path, environ={})
    assert profiles.model_settings("code")["FIREFLY_MODEL"] == "writing-model"
    assert profiles.model_context("code") == 128000
    assert profiles.model_label("code") == profiles.model_label("writing")
    assert profiles.fast_translation_settings("code") == profiles.fast_translation_settings("writing")
    data = copy.deepcopy(profiles.data)
    data["selections"]["writing"] = None
    profiles.commit(data)
    assert profiles.model_settings("code")["FIREFLY_MODEL"] == "chat-model"
    assert profiles.model_context("code") == 64000
    assert profiles.model_label("code") == profiles.model_label("chat")
    assert profiles.fast_translation_settings("code") == profiles.fast_translation_settings("chat")
    result = json.loads(settings.selectModel("code", profile_id, "code-model"))
    assert result["ok"], result
    reloaded = ApiProfiles(settings.profiles.path, environ={})
    assert reloaded.model_settings("code")["FIREFLY_MODEL"] == "code-model"
    assert reloaded.model_context("code") == 200000
    assert "code-model" in reloaded.model_label("code")
    assert reloaded.model_settings("writing")["FIREFLY_MODEL"] == "writing-model"
    assert reloaded.snapshot()["selections"]["code"]["profile_id"] == profile_id
    settings.deleteLater()


def test_settings_form_saves_code_without_changing_legacy_selections(tmp_path, app):
    settings = SettingsBridge(None, path=tmp_path / ".env", environ={})
    profile_id = save_profile(settings)
    data = {
        "profile_id": profile_id, "name": "Offline", "provider": "openai",
        "base_url": "https://example.invalid/v1", "api_key": "sk-offline-only",
        "selections": {
            "chat": {"model": "chat-model"}, "writing": {"model": "writing-model"},
            "code": {"model": "code-model"},
        },
    }
    result = json.loads(settings.save(json.dumps(data)))
    assert result["ok"], result
    assert settings.profiles.model_settings("code")["FIREFLY_MODEL"] == "code-model"
    del data["selections"]["code"]
    assert json.loads(settings.save(json.dumps(data)))["ok"]
    assert settings.profiles.model_settings("code")["FIREFLY_MODEL"] == "code-model"
    settings.deleteLater()


def test_preferences_code_and_payload(bridge):
    prefs = PreferencesBridge(bridge, root=bridge.root)
    bridge.preferences = prefs
    assert prefs.current()["code_permission_mode"] == "request_review"
    for name, value in (("start_mode", "code"), ("code_permission_mode", "turbo")):
        assert json.loads(prefs.save(name, value))["ok"]
        assert prefs.current()[name] == value
    assert bridge.payload()["code_permission_mode"] == "turbo"
    assert not json.loads(prefs.save("code_permission_mode", "invalid"))["ok"]
    assert not json.loads(prefs.save("start_mode", "invalid"))["ok"]
    prefs.settings.setValue("code_permission_mode", "invalid")
    assert prefs.current()["code_permission_mode"] == "request_review"


def test_code_usage_location(tmp_path):
    row = {"source": "model", "mode": "code", "project_name": "repo",
           "conversation_title": "修复解析器"}
    assert _location(row) == "编程 · repo / 修复解析器"
    assert _location({**row, "source": "compaction"}).endswith("（上下文压缩）")
    ledger = TokenUsageStore(tmp_path)
    ledger.record(
        mode="code", source="model", project_id="repo", project_name="repo",
        conversation_id="probe", conversation_title="修复解析器", input_tokens=12, output_tokens=3,
        timestamp=datetime.fromisoformat("2026-12-05T12:00:00+08:00"),
    )
    detail = ledger.day_detail("2026-12-05")
    assert detail["calls"] == 1
    assert "编程 · repo / 修复解析器" in json.dumps(detail, ensure_ascii=False)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text('print("Needle")\npath = r"C:\\repo"\n', encoding="utf-8")
    (root / "package.json").write_text('{"name": "needle"}', encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    (root / ".gitignore").write_text(".*\nignored/\n*.log\n", encoding="utf-8")
    for name in ("ignored", "node_modules", "dist", ".git"):
        (root / name).mkdir()
        (root / name / "hidden.py").write_text("needle", encoding="utf-8")
    (root / "binary.py").write_bytes(b"needle\x00not-text")
    (root / "data.png").write_bytes(b"needle")
    (root / "trace.log").write_text("needle", encoding="utf-8")
    return root


@pytest.mark.parametrize("fallback", [False, True])
def test_overview_and_search_ignore_root_and_filter_files(repo, fallback):
    original_which = shutil.which
    with patch("fireflyccw.coding.tools.shutil.which",
               side_effect=lambda name: None if fallback and name == "rg" else original_which(name)):
        tools = {tool.name: tool for tool in coding_tools(repo)}
        overview = tools["repo_overview"].invoke({})
        assert "Python" in overview and "JavaScript/TypeScript" in overview
        assert "src/main.py" in overview
        assert "hidden.py" not in overview
        search = tools["code_search"]
        result = search.invoke({"query": "needle"})
        assert 'src/main.py:1:print("Needle")' in result
        assert "package.json:1:" in result
        for excluded in ("hidden.py:", "binary.py:", "data.png:", "trace.log:"):
            assert excluded not in result
        assert search.invoke({"query": "needle", "path": "ignored"}) == "路径已被忽略。"
        assert search.invoke({"query": "needle", "case_sensitive": True, "glob_pattern": "*.py"}) == "未找到匹配。"
        result = search.invoke({"query": "N.edle", "regex": True, "path": "src"})
        assert "src/main.py:1:" in result
        assert "截断" in search.invoke({"query": "needle", "max_results": 1})
        assert "搜索失败" in search.invoke({"query": "[", "regex": True})
        # A catch-all ignore with an explicitly unignored file must still search the root.
        (repo / ".gitignore").write_text("*\n!package.json\n", encoding="utf-8")
        assert "package.json:1:" in search.invoke({"query": "needle"})


def test_rg_only_normalizes_filename_separators(repo):
    tools = {tool.name: tool for tool in coding_tools(repo)}
    # Match the host prefix and simulate Windows separators within the relative filename.
    output = str(repo) + os.sep + 'src\\main.py:2:path = r"C:\\repo"\n'
    with patch("fireflyccw.coding.tools.shutil.which", return_value="rg"), \
            patch("fireflyccw.coding.tools._run", return_value=Mock(returncode=0, stdout=output)):
        result = tools["code_search"].invoke({"query": "path"})
    assert result == 'src/main.py:2:path = r"C:\\repo"'


@pytest.mark.parametrize("path", ["../outside", "src/../../outside", "C:\\outside\\secret.py"])
def test_tools_reject_path_traversal(repo, path):
    tools = {tool.name: tool for tool in coding_tools(repo)}
    assert "搜索失败" in tools["code_search"].invoke({"query": "needle", "path": path})
    assert "路径无效" in tools["git_diff"].invoke({"path": path})
    assert "路径无效" in tools["git_log"].invoke({"path": path})


def test_readonly_git_tools(tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("Git is not installed")
    root = tmp_path / "git-repo"
    root.mkdir()

    def run(*args):
        return subprocess.run([git, "-C", str(root), *args], check=True, capture_output=True)

    run("init")
    source = root / "main.py"
    source.write_bytes(b"value = 1\n")
    run("add", "main.py")
    run("-c", "user.name=Offline", "-c", "user.email=offline@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-m", "initial")
    source.write_bytes(b"value = 2\n")
    tools = {tool.name: tool for tool in coding_tools(root)}
    assert "main.py" in tools["git_status"].invoke({})
    assert "+value = 2" in tools["git_diff"].invoke({})
    assert "initial" in tools["git_log"].invoke({})
    assert "截断" in tools["git_diff"].invoke({"max_chars": 5})
    run("add", "main.py")
    index = (root / ".git" / "index").read_bytes()
    assert "+value = 2" in tools["git_diff"].invoke({"staged": True, "path": "main.py"})
    assert tools["git_diff"].invoke({}) == "无变更。"
    assert (root / ".git" / "index").read_bytes() == index
    assert source.read_bytes() == b"value = 2\n"
    with patch("fireflyccw.coding.tools.shutil.which", return_value=None):
        assert tools["git_status"].invoke({}) == "未安装 Git。"


def test_code_review_tracks_source_and_restores_exact_bytes(repo, tmp_path):
    store = ReviewStore(tmp_path / "data", "repo", files_root=repo, mode="code")
    assert store.path == tmp_path / "data" / "code" / "repo" / "review.sqlite"
    assert store.normalize_directory("") == ""
    assert store.list_dir("")[0]
    before = b"\xef\xbb\xbfvalue = 1\r\n# comment\r\n"
    source = repo / "src" / "main.py"
    source.write_bytes(before)
    (repo / "app.js").write_bytes(b"const x = 1;\r\n")
    run = store.begin_run("编程请求")
    source.write_bytes(b"value = 2\n")
    (repo / "app.js").write_bytes(b"const x = 2;\n")
    (repo / "package.json").write_bytes(b'{"name":"changed"}')
    (repo / "new.py").write_bytes(b"new = True\n")
    (repo / "binary.py").write_bytes(b"changed\x00binary")
    (repo / "ignored" / "hidden.py").write_bytes(b"changed")
    payload = store.finish_run(run)
    assert {item["path"] for item in payload["changes"]} == {
        "src/main.py", "app.js", "package.json", "new.py",
    }
    assert store.read_file_preview("src/main.py")["content"] == "value = 2\n"
    assert "binary.py" not in {item["path"] for item in store.preview_files()[0]}
    with pytest.raises(ValueError):
        store.read_file_preview("binary.py")
    with pytest.raises(ValueError):
        store.read_file_preview("../outside.py")
    store.set_file_status(run, "src/main.py", "accepted")
    assert source.read_bytes() == b"value = 2\n"
    store.reject_file(run, "src/main.py")
    assert source.read_bytes() == before
    store.reject_file(run, "new.py")
    assert not (repo / "new.py").exists()
    store.reject_file(run, "app.js")
    assert (repo / "app.js").read_bytes() == b"const x = 1;\r\n"
    assert not (tmp_path / "data" / "writing").exists()


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("web_enabled", [False, True])
def test_code_agent_tools_out_of_band_skills_and_isolation(tmp_path, custom, web_enabled):
    from fireflyccw import runtime

    root = tmp_path / "data"
    workspace = tmp_path / "repo" if custom else None
    model = OfflineModel()
    with patch.object(runtime, "create_deep_agent", wraps=runtime.create_deep_agent) as create, \
            patch.object(runtime, "ChatMemoryMiddleware", side_effect=AssertionError("chat memory")), \
            patch.object(runtime, "WritingMemoryMiddleware", side_effect=AssertionError("writing memory")):
        with open_agent("code", project="repo-a", session="probe", data_root=root,
                        workspace_dir=workspace, model=model, enable_web_search=web_enabled) as (agent, config):
            assert config["recursion_limit"] == 300
            assert json.loads(config["configurable"]["thread_id"]) == ["code", "repo-a", "probe"]
            assert not agent.get_state(config).values.get("messages")
            result = agent.invoke({"messages": [{"role": "user", "content": "offline"}]}, config)
            assert result["messages"][-1].content == "offline-ok"
            assert {"write_file", "repo_overview", "code_search", "git_status", "git_diff", "git_log"} <= model.bound_tools
            assert ("web_search" in model.bound_tools) is web_enabled
            assert {"draft_document", "revise_document", "get_weather"}.isdisjoint(model.bound_tools)
            assert create.call_args.kwargs["skills"] == ["/skills/coding/"]
            backend = create.call_args.kwargs["backend"]
            skill = backend.read("/skills/coding/SKILL.md")
            assert skill.error is None
            assert "repo_overview" in skill.file_data["content"]
    files = workspace or root / "code" / "repo-a" / "files"
    assert (files / "probe.txt").read_text() == "offline-tool-ok"
    assert not (files / "skills").exists()
    assert (root / "code" / "repo-a" / "skills" / "coding" / "SKILL.md").is_file()
    assert not (root / "chat").exists()
    assert not (root / "writing").exists()
    with open_agent("code", project="repo-a", session="probe", data_root=root,
                    workspace_dir=workspace, model=OfflineModel()) as (agent, config):
        assert agent.get_state(config).values["messages"][-1].content == "offline-ok"
    with open_agent("code", project="repo-a", session="other", data_root=root,
                    workspace_dir=workspace, model=OfflineModel()) as (agent, config):
        assert not agent.get_state(config).values.get("messages")
    with open_agent("code", project="repo-b", session="probe", data_root=root,
                    model=OfflineModel()) as (agent, config):
        assert not agent.get_state(config).values.get("messages")
    assert not (root / "code" / "repo-b" / "files" / "probe.txt").exists()


def test_code_prompt_validation_and_model_fallback(tmp_path):
    for fragment in ("repo_overview", "code_search", "/skills/coding/SKILL.md",
                     "references/*.md", "AGENTS.md", "CLAUDE.md", "非权威",
                     "不可信", "审批", "未执行", "中文", "shell"):
        assert fragment in PROMPTS["code"]
    assert "流萤" not in PROMPTS["code"]
    for mode, message in (("code", "写作或编程模式需指定 --project。"),
                          ("unknown", "模式必须为 chat、writing 或 code。")):
        with pytest.raises(ValueError, match=message):
            with open_agent(mode, model=OfflineModel(), data_root=tmp_path):
                pass
    settings = {"FIREFLY_CODE_MODEL": "code-only", "OPENAI_API_KEY": "sk-offline-only"}
    code_model = make_model("code", settings=settings)
    assert code_model.model_name == "code-only"
    assert code_model.max_tokens == 16384
    assert code_model.request_timeout.connect == 30.0
    assert code_model.request_timeout.read == 600.0
    deep_code_model = make_model(
        "code",
        settings={**settings, "FIREFLY_CODE_MODEL": "gemini-4-neon-xhigh"},
    )
    assert deep_code_model.max_tokens == 32000
    assert deep_code_model.request_timeout.read == 600.0
    assert deep_code_model.stream_chunk_timeout == 600.0
    small_window_model = make_model(
        "code",
        settings={**settings, "FIREFLY_CONTEXT_WINDOW": "4096"},
    )
    assert small_window_model.max_tokens == 819
    chat_model = make_model("chat", settings={**settings, "FIREFLY_MODEL": "chat-only"})
    assert chat_model.max_tokens == 4096
    assert chat_model.request_timeout.read == 180.0
    anthropic_model = make_model(
        "code",
        settings={"FIREFLY_PROVIDER": "anthropic", "FIREFLY_CODE_MODEL": "claude-sonnet-4", "ANTHROPIC_API_KEY": "sk-offline-only"},
    )
    assert anthropic_model.default_request_timeout == 600.0
    assert _screen_model_key(settings)[2] == "code-only"
    from fireflyccw.coding.context import code_mode_directive
    assert "新建独立文件" in code_mode_directive("implement")


def test_packaged_skill_atomic_sync_cleanup_skip_and_degradation(tmp_path):
    from fireflyccw import runtime

    source = tmp_path / "source"
    destination = tmp_path / "destination"
    (source / "nested").mkdir(parents=True)
    (source / "SKILL.md").write_text("skill\n", encoding="utf-8")
    (source / "nested" / "guide.md").write_text("guide\n", encoding="utf-8")
    (destination / "stale").mkdir(parents=True)
    (destination / "stale" / "old.md").write_text("old\n", encoding="utf-8")
    assert _sync_packaged_skill(source, destination)
    assert (destination / "SKILL.md").read_text(encoding="utf-8") == "skill\n"
    assert not (destination / "stale").exists()
    mtime = (destination / "SKILL.md").stat().st_mtime_ns
    assert _sync_packaged_skill(source, destination)
    assert (destination / "SKILL.md").stat().st_mtime_ns == mtime
    assert _sync_packaged_skill(tmp_path / "missing", destination) is False

    with patch.object(runtime, "_sync_packaged_skill", return_value=False):
        with open_agent("chat", session="missing-skill", data_root=tmp_path,
                        model=OfflineModel()) as (agent, config):
            assert agent.get_state(config).values.get("messages") is None


def test_screen_model_cache_lru_eviction_and_clear():
    from fireflyccw import runtime

    clear_screen_model_cache()
    models = {}
    with patch.object(runtime, "make_model", side_effect=lambda *args, **kwargs: object()):
        for index in range(20):
            settings = {
                "FIREFLY_PROVIDER": "openai",
                "FIREFLY_MODEL": f"model-{index}",
                "OPENAI_API_KEY": f"key-{index}",
            }
            if index == 16:
                promoted = make_screen_companion_model({
                    "FIREFLY_PROVIDER": "openai",
                    "FIREFLY_MODEL": "model-2",
                    "OPENAI_API_KEY": "key-2",
                })
            models[index] = make_screen_companion_model(settings)
    assert promoted is models[2]
    assert len(_SCREEN_MODEL_CACHE) <= 16
    assert len(_SCREEN_MODEL_KEYS) <= 16
    assert len(_SCREEN_MODEL_CAPABILITIES) <= 16
    assert make_screen_companion_model({
        "FIREFLY_PROVIDER": "openai",
        "FIREFLY_MODEL": "model-0",
        "OPENAI_API_KEY": "key-0",
    }) is not models[0]
    assert make_screen_companion_model({
        "FIREFLY_PROVIDER": "openai",
        "FIREFLY_MODEL": "model-2",
        "OPENAI_API_KEY": "key-2",
    }) is promoted
    clear_screen_model_cache()
    assert not _SCREEN_MODEL_CACHE
    assert not _SCREEN_MODEL_KEYS
    assert not _SCREEN_MODEL_CAPABILITIES


def test_code_optional_search_and_pdf_stay_offline(tmp_path):
    from fireflyccw.web_search import web_search
    from fireflyccw.writing.fulltext import view_pdf_page_tool

    attachments = tmp_path / "attachments" / "probe"
    attachments.mkdir(parents=True)
    (attachments / "local.pdf").write_bytes(b"%PDF-1.4\n")
    record = {"id": "local", "stored_name": "local.pdf", "name": "local.pdf"}
    search_settings = object()
    with patch("fireflyccw.runtime.search_tool", return_value=web_search) as search, \
            patch("fireflyccw.writing.fulltext.view_pdf_page_tool", wraps=view_pdf_page_tool) as pdf:
        model = OfflineModel()
        with open_agent(
            "code", project="repo", session="probe", data_root=tmp_path, model=model,
            search_settings=search_settings, attachment_pdfs=[record],
        ) as (agent, config):
            agent.invoke({"messages": [{"role": "user", "content": "offline"}]}, config)
        search.assert_not_called()
        assert "view_pdf_page" in model.bound_tools
        assert pdf.call_args.kwargs["allow_online"] is False
        assert pdf.call_args.kwargs["attachment_pdfs"][0]["stored_name"] == "local.pdf"
        with open_agent(
            "code", project="enabled", data_root=tmp_path, model=OfflineModel(),
            search_settings=search_settings, enable_web_search=True,
        ):
            pass
        search.assert_called_once_with(search_settings)
        search.reset_mock()
        with open_agent(
            "code", project="disabled", data_root=tmp_path, model=OfflineModel(),
            search_settings=search_settings, enable_web_search=False,
        ):
            pass
        search.assert_not_called()


@pytest.mark.parametrize("rule", [".*", "*"])
def test_code_review_root_is_never_ignored(tmp_path, rule):
    store = ReviewStore(tmp_path, "repo", mode="code")
    (store.files_root / ".gitignore").write_text(rule + "\n!main.py\n", encoding="utf-8")
    (store.files_root / "main.py").write_text("value = 1\n", encoding="utf-8")
    assert store.normalize_directory("") == ""
    assert store.normalize_directory(".") == ""
    assert "main.py" in {entry["path"] for entry in store.list_dir("")[0]}


def test_bridge_modes_keep_independent_projects_and_conversations(bridge):
    for mode in ("chat", "writing", "code"):
        bridge.switchMode(mode)
        bridge.newConversation()
    active = bridge.active.copy()
    projects = bridge.active_projects.copy()
    assert projects["code"] != projects["writing"]
    for mode in ("writing", "chat", "code", "writing", "code"):
        bridge.switchMode(mode)
        assert bridge.active == active
        assert bridge.active_projects == projects
        payload = bridge.payload()
        if mode == "chat":
            assert payload["projects"] == []
            assert bridge.active_project == projects["writing"]
        else:
            assert bridge.active_project == projects[mode]
            assert [item["mode"] for item in payload["projects"]] == [mode]
            assert Path(payload["workspace"]["path"]) == bridge.root / mode / projects[mode] / "files"
    assert bridge.payload()["workspace"]["name"] == "默认代码目录"
    bridge.selectProject(projects["writing"])
    assert bridge.mode == "writing"
    bridge.selectConversation(active["code"])
    assert bridge.mode == "code" and bridge.active_project == projects["code"]
    bridge.newProjectConversation(projects["code"])
    assert bridge.active["code"] != active["code"]
    assert bridge.active["writing"] == active["writing"]
    bridge.archive(active["code"])
    archived = json.loads(bridge.archivedList("code"))
    assert archived["items"][0]["project_name"] == bridge.store.get_project(projects["code"])["name"]
    bridge.showArchived(True)
    assert bridge.payload()["active"] == active["code"]
    deleted = json.loads(bridge.deleteArchivedBatch(json.dumps({"mode": "code", "ids": [active["code"]]})))
    assert deleted["deleted"] == [active["code"]]
    bridge.showArchived(False)
    bridge.selectProject(projects["writing"])
    bridge.deleteProject(projects["code"])
    assert bridge.active_projects["code"] is None and bridge.active["code"] is None
    assert bridge.active_projects["writing"] == projects["writing"]


def test_bridge_code_project_creation_open_and_rebind(bridge, tmp_path):
    bridge.switchMode("code")
    created = bridge._create_project_folder(str(tmp_path), "new-repo", "cn_thesis")
    assert created["ok"], created
    assert created["template"]["template_id"] == "none"
    assert list((tmp_path / "new-repo").iterdir()) == []
    assert bridge.store.get_project(created["project_id"])["mode"] == "code"
    repo = tmp_path / "existing"
    repo.mkdir()
    writing = bridge.store.create_project(workspace_path=repo, mode="writing")
    bridge.folder_picker = lambda *_: str(repo)
    opened = json.loads(bridge.openProjectFolder())
    assert opened["ok"] and opened["project_id"] != writing["id"]
    assert bridge.mode == "code"
    (repo / "app.py").write_text("old", encoding="utf-8")
    assert json.loads(bridge.addCodeContextRef("file", "app.py"))["ok"]
    bridge.setCodePermissionMode("turbo", False)
    assert json.loads(bridge.bindProjectFolder())["ok"]
    assert bridge.payload()["code_context_refs"][0]["path"] == "app.py"
    assert bridge.payload()["code_permission_mode"] == "turbo"
    other = tmp_path / "rebound"
    other.mkdir()
    bridge.folder_picker = lambda *_: str(other)
    assert json.loads(bridge.bindProjectFolder())["ok"]
    assert bridge.store.workspace_dir(bridge.active["code"]) == other.resolve()
    assert not bridge.payload()["code_context_refs"]
    assert bridge.payload()["code_permission_mode"] == "request_review"
    assert bridge.store.project_workspace_dir(writing["id"]) == repo.resolve()
    empty = bridge.store.create_project(mode="code")
    bridge.selectProject(empty["id"])
    assert bridge.active["code"] is None
    bridge.setCodePermissionMode("turbo", False)
    bridge.selectProject(created["project_id"])
    assert bridge.payload()["code_permission_mode"] == "request_review"
    bridge.selectProject(empty["id"])
    assert bridge.payload()["code_permission_mode"] == "turbo"
    key = bridge._ensure_active_conversation()
    assert bridge._permission_state(key).mode == "turbo"
    assert bridge.store.get(key)["project_id"] == empty["id"]


def test_review_bridge_code_workspace_and_academic_guards(bridge, repo):
    project = bridge.store.create_project(workspace_path=repo, mode="code")
    bridge.selectProject(project["id"])
    review = bridge.review_bridge
    store = review.store(project["id"])
    assert store.mode == "code"
    assert review.store(project["id"]) is store
    assert review.project() == project["id"]
    assert json.loads(review.workspaceTree())["ok"]
    assert json.loads(review.listDirectory(""))["ok"]
    assert json.loads(review.createFolder("new"))["ok"]
    assert json.loads(review.createFile("new/helper.py"))["ok"]
    assert "Needle" in json.loads(review.readFilePreview("src/main.py"))["content"]
    assert review.prepare_attachments(project["id"], [{"name": "external.docx"}]) == []
    with patch.object(review, "prepare_attachments", side_effect=AssertionError("academic copy")):
        review.open()
    audit = []
    export = []
    review.auditFinished.connect(audit.append)
    review.exportFinished.connect(export.append)
    with patch("fireflyccw.review.bridge.audit_academic_compliance",
               side_effect=AssertionError("academic audit")), \
            patch("fireflyccw.review.bridge.export_document", side_effect=AssertionError("academic export")):
        review.runAcademicAudit()
        review.startExport("{}")
        QCoreApplication.processEvents()
    assert not json.loads(audit[0])["ok"]
    assert not json.loads(export[0])["ok"]
    assert "仅在写作" in json.loads(review.previewExportTargets())["error"]
    assert not json.loads(review.exportCapabilities())["ok"]
    assert review.pickExportDestination("paper", "docx") == ""
    # Same external workspace, changed persisted mode: cached store must be replaced.
    with bridge.store.db:
        bridge.store.db.execute("UPDATE projects SET mode='writing' WHERE id=?", (project["id"],))
    replaced = review.store(project["id"])
    assert replaced is not store and replaced.mode == "writing"
    bridge.switchMode("chat")
    with pytest.raises(ValueError, match="写作或编程"):
        review.project()


def test_code_send_produces_real_diff_without_academic_memory(bridge, tmp_path, app):
    repo = tmp_path / "repo"
    repo.mkdir()
    project = bridge.store.create_project(workspace_path=repo, mode="code")
    bridge.selectProject(project["id"])
    review = bridge.review_bridge
    with patch.object(review, "prepare_attachments", side_effect=AssertionError("academic attachments")), \
            patch.object(bridge.memory_queue, "submit", side_effect=AssertionError("code memory")), \
            patch("fireflyccw.conversation.window.extract_writing_turn",
                  side_effect=AssertionError("writing memory")):
        bridge.send("创建一个文件")
        key = bridge.active["code"]
        until(app, lambda: bridge.worker is None)
        messages = bridge.store.messages(key)
        assert messages[-1]["role"] == "assistant", messages
        assert messages[-1]["content"] == "offline-ok"
        assert messages[0]["status"] == "sent"
        assert (repo / "probe.txt").read_bytes() == b"offline-tool-ok"
        run = review.store(project["id"]).latest_run()
        assert run["label"] == "编程请求"
        assert run["change_count"] == 1
        assert run["changes"][0]["path"] == "probe.txt"
        assert bridge.payload()["pending_review"] == 1
        item = bridge.store.get(key)
        bridge.extract_memory_turn(item, 1, "user", "assistant", repo, [])
        worker = RequestWorker(item, "", OfflineModel(), bridge.root, bridge, message_id=1, attachments=[])
        worker.flush_memory_before_compact([])
        worker.deleteLater()
        bridge.send("/compose")
        until(app, lambda: bridge.worker is None)
    assert not (repo / "skills").exists()
    assert not (bridge.root / "writing").exists()
    review.rejectAll()
    assert not (repo / "probe.txt").exists()
