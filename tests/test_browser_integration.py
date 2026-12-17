import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, patch

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication

from fireflyccw import runtime
from fireflyccw.browser import BROWSER_TOOL_GUIDANCE, BrowserBridge, BrowserController
from fireflyccw.conversation.window import AttachmentWebView, ConversationWindow, RequestWorker
from fireflyccw.smoke import OfflineModel


@pytest.fixture
def data_root():
    with TemporaryDirectory() as root:
        yield Path(root)


@pytest.mark.parametrize("mode", ["chat", "writing", "code"])
@pytest.mark.parametrize(
    "with_controller, enable_web_search",
    [(True, True), (False, True), (True, False)],
    ids=["enabled", "no-controller", "search-disabled"],
)
def test_open_agent_browser_tools(data_root, monkeypatch, mode, with_controller, enable_web_search):
    create = Mock()
    monkeypatch.setattr(runtime, "create_deep_agent", create)
    controller = Mock(spec=BrowserController) if with_controller else None
    with runtime.open_agent(
        mode,
        project=None if mode == "chat" else "demo",
        model=OfflineModel(),
        data_root=data_root,
        memory_enabled=False,
        enable_shell=False,
        browser_controller=controller,
        enable_web_search=enable_web_search,
    ):
        create.assert_called_once()
        kwargs = create.call_args.kwargs
        tools = [tool for tool in kwargs["tools"] if tool.name.startswith("browser_")]
        prompt = kwargs["system_prompt"]
        if controller is None or not enable_web_search:
            assert not tools
            assert BROWSER_TOOL_GUIDANCE not in prompt
            return

        assert len(tools) == 12
        by_name = {tool.name: tool for tool in tools}
        assert set(by_name) == {
            "browser_open", "browser_snapshot", "browser_click", "browser_type", "browser_video",
            "browser_scroll", "browser_back", "browser_tabs", "browser_close", "browser_switch_tab",
            "browser_screenshot", "browser_request_takeover",
        }
        assert prompt.endswith(BROWSER_TOOL_GUIDANCE)
        controller.ai_open.return_value = {"ok": True, "url": "https://example.com"}
        by_name["browser_open"].invoke({"url": "https://example.com"})
        controller.ai_open.assert_called_once()
        assert controller.ai_open.call_args.kwargs["allow_localhost"] is (mode == "code")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_close_browser_command_runs_locally(app, data_root):
    controller = Mock(spec=BrowserController)
    controller.close_from_user.return_value = "内置浏览器窗口已关闭。"
    worker = RequestWorker({"id": "session", "mode": "code"}, "关闭浏览器", OfflineModel(),
                           data_root, None, message_id=1, attachments=[], browser_controller=controller)
    completed = Mock()
    worker.completed.connect(completed)
    worker.run()
    controller.close_from_user.assert_called_once_with(cancel_event=worker.cancel_event)
    completed.assert_called_once_with("session", 1, "内置浏览器窗口已关闭。", "")


@pytest.mark.parametrize("leaks", [0, 1, 2])
def test_chat_video_loop_reserves_a_final_reply(data_root, leaks):
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from fireflyccw.thinking import TOOL_REPLY_FALLBACK

    summaries = []

    class RepeatVideo(OfflineModel):
        def _generate(self, messages, **kwargs):
            if "本轮浏览器操作已结束" in str(messages[0].content):
                summaries.append(messages[-1])
                reply = AIMessage(content=(
                    '\n<｜｜DSML｜｜ calls>\n<｜｜DSML｜｜ invoke name="browser_video">'
                    if len(summaries) <= leaks else "未确认点赞。"
                ))
            else:
                reply = AIMessage(content="", tool_calls=[{
                    "name": "browser_video", "args": {"action": "snapshot"}, "id": str(len(messages)),
                }])
            return ChatResult(generations=[ChatGeneration(message=reply)])

    controller = Mock(spec=BrowserController)
    controller.ai_video.return_value = {"ok": True, "snapshot": {"feed": {"video_id": "101", "liked": False}}}
    with runtime.open_agent("chat", session="video", data_root=data_root, model=RepeatVideo(),
                            browser_controller=controller, memory_enabled=False, take_steering=lambda: []) as (agent, config):
        result = agent.invoke({"messages": [{"role": "user", "content": "刷会抖音"}]},
                              {**config, "recursion_limit": 42})
    assert controller.ai_video.call_count > 1
    assert all(call.args == ("snapshot",) for call in controller.ai_video.call_args_list)
    assert len(summaries) == (2 if leaks else 1)
    assert isinstance(summaries[-1], HumanMessage) == bool(leaks)
    assert result["messages"][-1].content == (TOOL_REPLY_FALLBACK if leaks == 2 else "未确认点赞。")


def test_conversation_window_browser_wiring(app, data_root, monkeypatch):
    factory = MagicMock()
    factory.return_value.active_tab.return_value = None
    monkeypatch.setattr("fireflyccw.browser.controller.FireflyBrowserWindow", factory)
    desktop_open = Mock()
    monkeypatch.setattr(QDesktopServices, "openUrl", desktop_open)
    monkeypatch.setattr(AttachmentWebView, "load", Mock())
    window = ConversationWindow(
        root=data_root, settings_path=data_root / ".env", settings_environ={},
        model_factory=lambda mode: OfflineModel(),
    )
    try:
        assert isinstance(window.browser, BrowserController)
        assert isinstance(window.browser_bridge, BrowserBridge)
        assert window.bridge.browser_controller is window.browser
        assert window.channel.registeredObjects()["browser"] is window.browser_bridge
        assert window.browser.snapshot_state()["initialized"] is False
        factory.assert_not_called()

        url = "https://example.com"
        with patch.object(window.browser, "open_url", wraps=window.browser.open_url) as open_url:
            assert json.loads(window.bridge.openExternalUrl(url))["ok"] is True
            open_url.assert_called_once_with(QUrl(url))
        desktop_open.assert_not_called()
        factory.return_value.open_user_url.assert_called_once_with(url, new_tab=True)
    finally:
        window.shutdown()
        window.deleteLater()
    factory.return_value.shutdown.assert_called_once()
    factory.return_value.deleteLater.assert_called_once()
    assert window.browser.snapshot_state()["initialized"] is False


def test_clear_data_before_browser_window_init(app, data_root):
    profile = data_root / "browser-profile"
    for name in ("cache", "storage"):
        directory = profile / name
        directory.mkdir(parents=True)
        (directory / "data").write_bytes(b"test")
    keep = profile / "other"
    keep.touch()

    controller = BrowserController(root=data_root)
    controller.clear_data()
    assert not (profile / "cache").exists()
    assert not (profile / "storage").exists()
    assert keep.exists()
    assert controller.snapshot_state()["initialized"] is False
