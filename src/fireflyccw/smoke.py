"""One offline integration check, using the actual Harness and SQLite saver."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from fireflyccw.runtime import open_agent


class OfflineModel(BaseChatModel):
    """Deterministic model stand-in; it cannot contact a provider."""

    bound_tools: set[str] = Field(default_factory=set, exclude=True)

    @property
    def _llm_type(self) -> str:
        return "fireflyccw-offline-check"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        self.bound_tools.update(
            tool.name if hasattr(tool, "name") else tool["name"] for tool in tools
        )
        return self

    def get_num_tokens_from_messages(self, messages, tools=None) -> int:
        return sum(len(str(message.content)) for message in messages)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            message = AIMessage(content="offline-ok")
        else:
            message = AIMessage(
                content="",
                tool_calls=[{
                    "name": "write_file",
                    "args": {"file_path": "/probe.txt", "content": "offline-tool-ok"},
                    "id": "offline-write",
                    "type": "tool_call",
                }],
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


def run_check() -> None:
    with TemporaryDirectory(prefix="fireflyccw-check-") as temporary:
        root = Path(temporary)
        model = OfflineModel()
        with open_agent("chat", session="probe", model=model, data_root=root) as (agent, config):
            result = agent.invoke({"messages": [{"role": "user", "content": "offline probe"}]}, config)
            assert result["messages"][-1].content == "offline-ok"
            assert {"write_file", "write_todos", "task"} <= model.bound_tools
            assert {"get_weather", "web_search"} <= model.bound_tools
            assert (root / "chat" / "probe" / "files" / "probe.txt").read_text() == "offline-tool-ok"
            saved_count = len(result["messages"])
        print("PASS: Deep Agent 工具循环和工作区写入；规划及子任务工具已注册")

        with open_agent("chat", session="probe", model=OfflineModel(), data_root=root) as (agent, config):
            restored = agent.get_state(config).values
            assert len(restored["messages"]) == saved_count
            assert restored["messages"][-1].content == "offline-ok"
        print("PASS: 关闭并重开 SQLite checkpoint 后恢复会话")

        for mode, project, session in [
            ("code", "repo-a", "probe"),
            ("chat", None, "other"),
        ]:
            mode_model = OfflineModel()
            with open_agent(
                mode, project=project, session=session, model=mode_model, data_root=root
            ) as (agent, config):
                assert not agent.get_state(config).values.get("messages")
                scope = project if mode == "code" else session
                assert not (root / mode / scope / "files" / "probe.txt").exists()
                if mode == "code":
                    agent.invoke({"messages": [{"role": "user", "content": "code probe"}]}, config)
                    assert {"write_file", "repo_overview", "code_search", "git_status",
                            "git_diff", "git_log", "run_command", "save_code_memory",
                            "query_code_memory", "list_code_memory"} <= mode_model.bound_tools
                    assert (root / mode / scope / "files" / "probe.txt").read_text() == "offline-tool-ok"
                    assert not (root / mode / scope / "files" / "skills").exists()
                    assert (root / mode / scope / "skills" / "coding" / "SKILL.md").is_file()
                else:
                    assert "run_command" not in mode_model.bound_tools
        plan_model = OfflineModel()
        with open_agent(
            "code", project="repo-plan", session="probe", model=plan_model, data_root=root,
            code_mode="plan",
        ) as (agent, config):
            agent.invoke({"messages": [{"role": "user", "content": "plan probe"}]}, config)
            assert "run_command" not in plan_model.bound_tools
        print("PASS: 编程工具和外置技能已注册；聊天和编程的项目、会话及文件隔离")
