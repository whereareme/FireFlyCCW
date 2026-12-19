import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import QEvent, QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWidgets import QApplication, QLineEdit

from fireflyccw.browser import (
    BROWSER_TOOL_GUIDANCE,
    BrowserActionError,
    BrowserBridge,
    BrowserController,
    BrowserSecurityError,
    browser_tools,
    normalize_user_input_to_url,
    validate_browser_url,
)
from fireflyccw.browser.dom_scripts import (
    build_click_ref_js,
    build_scroll_js,
    build_snapshot_js,
    build_type_ref_js,
)
from fireflyccw.browser.tools import format_snapshot_for_model
from fireflyccw.browser import video_watch
from fireflyccw.browser.video_share import ShareHistory, group_script, share_script
from fireflyccw.browser.window import BrowserTabRecord


@pytest.mark.parametrize("url", ["http://example.org", "https://example.org:8443/a?q=1#top", "https://8.8.8.8/"])
def test_valid_url(url):
    assert validate_browser_url(f" {url} ") == url


@pytest.mark.parametrize("url", [
    "", "example.org", "https://", "file:///C:/demo", "javascript:alert(1)", "data:text/plain,x",
    "https://user:pass@example.org/", "https://user@example.org/", "https://example.org/%0a",
    "http://10.1.2.3", "http://172.16.0.1", "http://192.168.1.1", "http://[fd00::1]",
    "http://169.254.169.254", "http://100.100.100.200", "http://[fd00:ec2::254]",
])
def test_rejected_even_with_localhost_enabled(url):
    with pytest.raises(BrowserSecurityError):
        validate_browser_url(url, allow_localhost=True)


@pytest.mark.parametrize("host", ["localhost", "demo.localhost", "127.0.0.1", "[::1]", "[::ffff:127.0.0.1]"])
def test_localhost_requires_opt_in(host):
    url = f"http://{host}:8080/"
    with pytest.raises(BrowserSecurityError):
        validate_browser_url(url)
    assert validate_browser_url(url, allow_localhost=True) == url


def test_dns_validation_checks_all_answers(monkeypatch):
    lookup = Mock(return_value=[(2, 1, 6, "", (ip, 443)) for ip in ("8.8.8.8", "192.168.0.1")])
    monkeypatch.setattr("socket.getaddrinfo", lookup)
    with pytest.raises(BrowserSecurityError):
        validate_browser_url("https://example.org/", resolve_dns=True)
    lookup.assert_called_once()


def test_address_bar_input():
    assert normalize_user_input_to_url("  example.org/a  ") == "https://example.org/a"
    assert normalize_user_input_to_url("localhost:3000") == "http://localhost:3000"
    assert normalize_user_input_to_url("127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert normalize_user_input_to_url("https://example.org/") == "https://example.org/"
    assert normalize_user_input_to_url("   ") == ""
    search = urlsplit(normalize_user_input_to_url("天气 & 温度"))
    assert search.scheme == "https" and parse_qs(search.query) == {"q": ["天气 & 温度"]}


@pytest.mark.parametrize("raw", ["JavaScript:alert(1)", "file:///tmp/demo", "data:text/html,x", "ftp://example.org"])
def test_address_bar_rejects_unsupported_schemes(raw):
    with pytest.raises(BrowserSecurityError):
        normalize_user_input_to_url(raw)


def test_snapshot_script_bounds_and_password_mask():
    source = build_snapshot_js(max_chars=1, max_elements=500)
    assert "const MAX_CHARS = 500;" in source
    assert "const MAX_ELEMENTS = 150;" in source
    assert "data-ff-ref" in source and "scrollHeight" in source
    assert "inputType === 'password'" in source and "******" in source
    assert "const MAX_CHARS = 24000;" in build_snapshot_js(max_chars=100000)


def test_action_scripts_escape_values_and_clamp_scroll():
    ref = 'e1";\n//'
    text = '双引号 " 和反斜线 \\\n第二行'
    click = build_click_ref_js(ref)
    typed = build_type_ref_js(ref, text, clear=False, submit=True)
    for source in (click, typed):
        assert f"const ref = {json.dumps(ref)};" in source
        assert "data-ff-ref" in source and ref not in source
    assert "el.click()" in click
    assert f"const value = {json.dumps(text)};" in typed
    assert "shouldClear = false" in typed and "shouldSubmit = true" in typed
    scroll = build_scroll_js('";bogus', 9999)
    assert 'const dir = "down";' in scroll and "const amount = 4000;" in scroll
    assert 'const dir = "up";' in build_scroll_js(" UP ")
    assert "const amount = 100;" in build_scroll_js("top", -1)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Signals(QObject):
    takeoverRequested = Signal()
    resumeAiRequested = Signal()
    cancelAiRequested = Signal()
    stateChanged = Signal()
    themeChanged = Signal(str)
    paletteChanged = Signal(str)
    urlChanged = Signal(QUrl)
    loadStarted = Signal()
    loadFinished = Signal(bool)


def snapshot(text="正文"):
    return {
        "url": "https://example.org/", "title": "示例", "text": text,
        "scrollY": 100, "scrollHeight": 600, "viewportHeight": 200,
        "elements": [{"ref": "e1", "tag": "button", "label": "登录"}],
    }


@pytest.fixture
def browser(app, monkeypatch):
    window = Signals()
    window.media_engine = Mock()
    view = Signals()
    page = Mock()
    rec = BrowserTabRecord("t1", "ai", view, page, title="示例", url="https://example.org/")
    window.active_tab = Mock(return_value=rec)
    window.get_tab = Mock(side_effect=lambda tid: rec if tid == "t1" else None)
    window.list_tabs = Mock(return_value=[rec])
    window.ensure_ai_tab = Mock(return_value=rec)
    window.isVisible = Mock(return_value=False)
    window.is_user_visible = window.isVisible
    for name in ("wake_tab", "activate_tab", "reveal", "set_banner_state", "schedule_idle_freeze",
                 "ensure_silent_ready", "exit_silent_mode", "hide",
                 "apply_theme", "open_user_url", "clear_browsing_data", "shutdown"):
        setattr(window, name, Mock())
    page.runJavaScript.side_effect = lambda source, callback: callback(json.dumps(snapshot()))
    prefs = Signals()
    prefs.current = Mock(return_value={"theme": "dark"})
    factory = Mock(return_value=window)
    monkeypatch.setattr("fireflyccw.browser.controller.FireflyBrowserWindow", factory)
    controller = BrowserController(root=Path("unused"), preferences=prefs)
    yield controller, window, prefs, factory
    controller.shutdown()


def test_lazy_window_preferences_and_bridge(browser):
    controller, window, prefs, factory = browser
    bridge = BrowserBridge(controller)
    states = []
    bridge.changed.connect(lambda raw: states.append(json.loads(raw)))
    assert json.loads(bridge.state()) == {
        "initialized": False, "visible": False, "aiBusy": False, "awaitingTakeover": False,
        "userTakeover": False, "takeoverReason": "", "currentAction": "", "tabCount": 0,
        "activeTabId": "", "activeUrl": "", "activeTitle": "",
    }
    prefs.themeChanged.emit("dark")
    assert not json.loads(bridge.openUrl("file:///bad"))["ok"]
    factory.assert_not_called()
    assert controller._window is None
    assert json.loads(bridge.openWindow())["initialized"]
    window.reveal.assert_called_once()
    assert controller.open_url(QUrl("http://localhost:3000"), new_tab=False)
    window.open_user_url.assert_called_once_with("http://localhost:3000", new_tab=False)
    assert not controller.open_url("http://localhost:3000", allow_localhost=False)
    factory.assert_called_once_with(data_root=Path("unused"), prefs={"theme": "dark"}, parent=None,
                                    douyin_profile=None, video_runtime=controller.video_runtime)
    prefs.current.return_value = {"theme": "light"}
    prefs.themeChanged.emit("light")
    prefs.paletteChanged.emit("{}")
    assert window.apply_theme.call_args_list == [call({"theme": "light"})] * 2
    window.stateChanged.emit()
    assert states[-1]["activeTitle"] == "示例" and states[-1]["tabCount"] == 1
    assert json.loads(bridge.clearData())["ok"]
    window.clear_browsing_data.assert_called_once()


def test_hidden_ai_steps_restore_viewport_then_exit_at_idle(browser):
    controller, window, _, _ = browser
    window.is_user_visible = Mock(return_value=False)
    events = Mock()
    events.attach_mock(window.ensure_silent_ready, "ready")
    events.attach_mock(window.exit_silent_mode, "exit")
    events.attach_mock(window.schedule_idle_freeze, "freeze")

    def read_page(source, callback):
        events.read()
        callback(json.dumps(snapshot()))

    window.active_tab().page.runJavaScript.side_effect = read_page
    for _ in range(2):
        assert controller.ai_snapshot(tab_id="t1")["text"] == "正文"
        window.set_banner_state.assert_called_with("idle", "")
        assert events.mock_calls == [call.ready(), call.read(), call.exit(), call.freeze()]
        events.reset_mock()


def test_visible_ai_step_leaves_window_open(browser):
    controller, window, _, _ = browser
    window.is_user_visible = Mock(return_value=True)
    controller.ai_snapshot(tab_id="t1")
    window.ensure_silent_ready.assert_not_called()
    window.exit_silent_mode.assert_not_called()
    window.hide.assert_not_called()
    window.schedule_idle_freeze.assert_not_called()


def test_hidden_ai_step_keeps_isolated_profile_running(browser):
    controller, window, _, _ = browser
    window.is_user_visible = Mock(return_value=False)
    window.isVisible.return_value = True  # Offscreen window already materialized.
    window.list_tabs.return_value.append(BrowserTabRecord("t2", "ai", Signals(), Mock(), profile_key="isolated"))
    controller.ai_snapshot(tab_id="t1")
    window.ensure_silent_ready.assert_called_once()
    window.set_banner_state.assert_called_with("idle", "")
    window.exit_silent_mode.assert_not_called()
    window.schedule_idle_freeze.assert_not_called()


def test_user_takeover_resume_and_one_shot_cancel(browser):
    controller, window, _, _ = browser
    bridge = BrowserBridge(controller)
    controller.ai_switch_tab("t1")
    assert json.loads(bridge.takeOver())["userTakeover"]
    assert not controller._takeover_resume_event.is_set()
    window.activate_tab.assert_called_once_with("t1")
    window.set_banner_state.assert_called_with("takeover", "你已接管浏览器，操作完成后点击「交回 AI 继续」")
    assert not json.loads(bridge.resumeAi())["userTakeover"]
    assert controller._takeover_resume_event.is_set()
    window.takeoverRequested.emit()
    assert not json.loads(bridge.cancelAi())["userTakeover"]
    window.set_banner_state.assert_called_with("idle", "")
    with pytest.raises(BrowserActionError, match="用户已中止"):
        controller.ai_tabs()
    assert controller.ai_tabs()["ai_tab_id"] == "t1"
    assert not controller.snapshot_state()["aiBusy"]
    assert window.schedule_idle_freeze.called


def pump_until(app, condition, timeout=2):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "Qt event dispatch did not complete"
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()


@pytest.fixture
def profile_browser(app):
    # Chromium can retain a file handle briefly after the profile is destroyed on Windows.
    with TemporaryDirectory(ignore_cleanup_errors=True) as root:
        controller = BrowserController(root=Path(root))
        yield controller, Path(root)
        controller.shutdown()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_close_browser_and_exact_tabs(profile_browser):
    controller, root = profile_browser
    assert not controller.ai_close()["visible"] and not controller.ai_tabs()["tabs"]
    assert controller._window is None
    window = controller.ensure_window()
    page = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.reveal()
    controller.ai_switch_tab(page.tab_id)
    with pytest.raises(BrowserActionError, match="browser_close"):
        controller.ai_video("close")
    with pytest.raises(BrowserActionError, match="未找到"):
        controller.ai_close("missing")
    assert controller.ai_tabs()["visible"] and not page.closed
    assert controller.ai_close(page.tab_id)["closed_tab_ids"] == [page.tab_id]
    assert page.closed and not window.is_user_visible() and not window.list_tabs()
    assert not controller.ai_tabs()["ai_tab_id"]

    task = controller.open_profile_tab(profile_key="group", storage_root=root / "group")
    window.create_tab(owner="user", activate=True, load_start_page=False)
    window.reveal()
    with pytest.raises(BrowserActionError, match="独立任务"):
        controller.ai_close(task)
    controller.request_takeover_from_user()
    assert "保留 1 个后台任务" in controller.close_from_user()
    assert not window.is_user_visible() and window.list_tabs() == [window.get_tab(task)]


@pytest.fixture
def local_page(profile_browser, app):
    controller, _ = profile_browser
    window = controller.ensure_window()
    tab = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    tab.page.loadFinished.connect(loaded.append)

    def load(html):
        tab.page.setHtml("<!doctype html>" + html, QUrl("https://example.org/"))
        pump_until(app, lambda: loaded, timeout=5)
        return controller.ai_snapshot(tab_id=tab.tab_id)

    return controller, load, lambda source: controller.eval_tab_js(tab.tab_id, source)


def test_browser_ref_rejects_covered_disabled_and_replaced_controls(local_page):
    controller, load, js = local_page
    page = load("""
      <button disabled>停用</button><button id="save" onclick="window.saved=true">保存</button>
      <div id="mask" style="position:fixed;inset:0;background:white"></div>
    """)
    disabled, save = [item["ref"] for item in page["elements"]]
    with pytest.raises(BrowserActionError, match="禁用"):
        controller.ai_click(disabled)
    with pytest.raises(BrowserActionError, match="遮挡"):
        controller.ai_click(save)
    js("mask.remove(), document.querySelector('button').remove()")
    assert controller.ai_snapshot()["elements"][0]["ref"] == save
    js("save.textContent='删除'")
    with pytest.raises(BrowserActionError, match="失效"):
        controller.ai_click(save)
    fresh = controller.ai_snapshot()["elements"][0]["ref"]
    assert fresh not in (save, disabled)
    js("save.replaceWith(save.cloneNode(true))")
    with pytest.raises(BrowserActionError, match="失效"):
        controller.ai_click(fresh)
    assert not js("Boolean(window.saved)")


def test_browser_fill_select_and_submit_once(local_page):
    controller, load, js = local_page
    page = load("""
      <form onsubmit="window.sent++;return false">
        <label for="query">关键词</label><input id="query"
          onkeydown="if(event.key==='Enter'){event.preventDefault();this.form.requestSubmit()}">
        <select><option value="a">选项甲</option><option value="b">选项乙</option></select>
        <textarea readonly>原文</textarea>
      </form><script>window.sent=0</script>
    """)
    refs = {item["tag"]: item["ref"] for item in page["elements"]}
    assert "关键词" in format_snapshot_for_model(page)
    with pytest.raises(BrowserActionError, match="只读"):
        controller.ai_type(refs["textarea"], "不应写入")
    with pytest.raises(BrowserActionError, match="下拉选项"):
        controller.ai_type(refs["select"], "无此项")
    assert js("document.querySelector('select').value") == "a"
    controller.ai_type(refs["select"], "选项乙")
    assert js("document.querySelector('select').value") == "b"
    result = controller.ai_type(refs["input"], "检索内容", submit=True)
    assert "触发表单提交" in format_snapshot_for_model(result) and js("window.sent") == 1
    js("query.onkeydown=null, query.required=true")
    with pytest.raises(BrowserActionError, match="未通过"):
        controller.ai_type(refs["input"], "", submit=True)
    assert js("window.sent") == 1
    js("query.onchange=()=>query.form.requestSubmit()")
    result = controller.ai_type(refs["input"], "自动提交", submit=True)
    assert result["typed"]["submitted"] and not result["typed"]["enter"] and js("window.sent") == 2


def test_browser_scroll_reads_current_list_and_navigation_tracks_popup(local_page):
    controller, load, _ = local_page
    page = load("""
      <a href="about:blank" target="_blank">新标签</a>
      <button onclick="history.pushState({},'', '/next')">详情</button>
      <main style="overflow:auto;height:100vh">""" + "".join(f"<p>row-{i:04d}</p>" for i in range(550)) + "</main>")
    refs = {item["tag"]: item["ref"] for item in page["elements"]}
    bottom = controller.ai_scroll("bottom")
    assert bottom["snapshot"]["scrollY"] == bottom["scroll"]["after"] > 0
    assert "row-0549" in bottom["snapshot"]["text"] and "row-0000" not in bottom["snapshot"]["text"]
    assert "100%" in format_snapshot_for_model(bottom)
    popup = controller.ai_click(refs["a"])
    assert len(popup["opened_tabs"]) == 1 and "browser_switch_tab" in format_snapshot_for_model(popup)
    assert controller.ai_click(refs["button"])["url"] == "https://example.org/next"
    assert controller.ai_back()["url"] == "https://example.org/"
    assert controller.ai_switch_tab(page["tab_id"])["snapshot"]["elements"]


def test_video_icons_rediscover_controls_after_dom_replacement(profile_browser, app):
    controller, _ = profile_browser
    window = controller.ensure_window()
    record = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    record.page.loadFinished.connect(loaded.append)
    record.page.setHtml("""
        <button><svg width="16" height="16"><title>搜索</title></svg></button>
        <div data-e2e="feed-video"><button data-e2e="feed-comment-icon">other</button></div>
        <div data-e2e="feed-active-video" data-e2e-vid="101" id="slide">
          <button aria-label="点赞" aria-pressed="true">12</button>
          <div data-e2e="feed-comment-icon" id="comment">3</div>
        </div>
    """, QUrl("https://www.douyin.com/"))
    pump_until(app, lambda: loaded, timeout=5)

    def evaluate(source):
        return controller.eval_tab_js(record.tab_id, source)

    snap = evaluate(build_snapshot_js())
    assert snap["feed"]["liked"] is True
    assert [el["label"] for el in snap["elements"]] == ["搜索"]
    ref = snap["feed"]["controls"]["comments"]["ref"]
    evaluate("""document.querySelector('#comment').outerHTML =
             '<button aria-label="评论" onclick="window.clicked=true">4</button>'""")
    assert evaluate(build_click_ref_js(ref))["ok"] and evaluate("window.clicked")
    evaluate("document.querySelector('#slide').dataset.e2eVid='102'")
    assert not evaluate(build_click_ref_js(ref))["ok"]
    assert evaluate(build_snapshot_js())["feed"]["controls"]["comments"]["ref"] != ref


def test_video_comment_uses_only_the_current_top_level_editor(profile_browser, app, monkeypatch):
    controller, _ = profile_browser
    window = controller.ensure_window()
    record = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    record.page.loadFinished.connect(loaded.append)
    record.page.setHtml("""
      <div contenteditable="true" id="question" aria-label="输入问题"></div>
      <div data-e2e="feed-active-video" data-e2e-vid="101" id="slide">
        <button data-e2e="feed-comment-icon" onclick="panel.hidden=false">评论</button>
        <div id="panel" hidden>
          <div data-e2e="comment-list" id="comments">
            <div data-e2e="comment-item">
              <div class="comment-item-info-wrap"><a href="/user/1">读者</a></div>
              <div><span>拍得好</span></div>
              <div class="comment-input-container"><div contenteditable="true">回复草稿</div></div>
            </div>
          </div>
          <div class="comment-input-container">
            <div class="comment-input-inner-container">
              <span id="placeholder">留下你的精彩评论吧</span>
              <div id="expanded" hidden>
                <div id="editor" class="public-DraftEditor-content" contenteditable="true"></div>
                <button aria-label="发送" id="publish">发送</button>
              </div>
            </div>
          </div>
        </div>
      </div>
      <script>
        window.sent = [];
        placeholder.onclick = () => setTimeout(() => {
          placeholder.remove();
          expanded.hidden = false;
          editor.focus();
        }, 120);
        publish.onclick = () => {
          sent.push(editor.innerText);
          editor.textContent = '';
          document.querySelector('#notice').innerText = '评论成功';
        };
      </script>
      <div id="notice" role="status"></div>
    """, QUrl("https://www.douyin.com/"))
    pump_until(app, lambda: loaded, timeout=5)
    monkeypatch.setattr(record, "media", True)
    tool = next(t for t in browser_tools(controller) if t.name == "browser_video")
    panel = tool.invoke({"action": "comments"})
    assert "拍得好" in panel
    assert '"collapsed": true' in panel and '"can_write": true' in panel
    args = {"action": "comment", "video_id": "101", "text": "喜欢这段转场"}
    assert "草稿已填入" in tool.invoke(args)
    assert "未覆盖" in tool.invoke({**args, "text": "不同的内容", "submit": True})
    assert "最新快照" in tool.invoke({**args, "video_id": "102", "submit": True})
    assert "评论发布成功" in tool.invoke({**args, "submit": True})
    assert "未重复发送" in tool.invoke({**args, "submit": True})
    assert controller.eval_tab_js(record.tab_id, "[question.innerText, window.sent]") == ["", [args["text"]]]


def test_video_next_without_tab_opens_recommendations_and_reports_partial_view(profile_browser, monkeypatch):
    controller, _ = profile_browser
    result = {"tab_id": "tab", "snapshot": {"feed": {"video_id": "123", "caption": "日照落日"},
              "video": {"readyState": 4}, "text": "其他推荐和评论"}}
    open_tab = Mock(return_value=result)
    monkeypatch.setattr(controller, "ai_open", open_tab)
    monkeypatch.setattr(controller, "_watch_video", lambda *a, **kw: {
        **result, "playback": dict(watched=6, covered=7.54, duration=13.12, complete=False, stalled=False)})
    tool = next(t for t in browser_tools(controller) if t.name == "browser_video")
    report = tool.invoke({"action": "next"})
    assert open_tab.call_args.args == ("https://www.douyin.com/?recommend=1",)
    assert "7.54/13.12" in report and "只播放了部分" in report and "未取得画面" in report
    assert "日照落日" in report and "其他推荐和评论" not in report


def test_video_watch_counts_only_distinct_played_sections(profile_browser, monkeypatch):
    controller, _ = profile_browser
    clock = Mock()
    now = 0
    clock.monotonic.side_effect = lambda: now
    monkeypatch.setattr(video_watch, "time", clock)

    def wait(ms):
        nonlocal now
        now += ms / 1000

    def read(resume):
        if not now:
            return {"unavailable": True}
        return dict(playing=True, position=(now + 1.4) % 2, rate=1, loop=True, duration=2)

    result = video_watch.observe(1, read, wait)
    assert not result["stalled"] and len(result["ranges"]) == 2
    assert video_watch.played_interval(read(False), {**read(False), "seeking": True}, 1) == 0
    assert video_watch.played_interval(dict(playing=True, position=1), dict(position=7), 0.4) == 0

    current = {"tab_id": "tab", "snapshot": {"feed": {"video_id": "123"}, "video": {"readyState": 4}}}
    monkeypatch.setattr(controller, "_snapshot", lambda *args, **kw: current)
    observations = iter([result, result, {**result, "ranges": [(0, 2)]}])
    monkeypatch.setattr("fireflyccw.browser.controller.observe", lambda *args: next(observations).copy())

    def watch():
        return controller._watch_video(current, None, seconds=1, frames=False)["playback"]

    first, replay, rest = watch(), watch(), watch()
    assert first["covered"] == replay["covered"] == first["watched"]
    assert not replay["complete"] and rest["complete"]


def test_video_detail_share_scrolls_to_trigger_and_checks_login(profile_browser, app):
    controller, _ = profile_browser
    window = controller.ensure_window()
    record = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    record.page.loadFinished.connect(loaded.append)
    record.page.setHtml("""
      <div id="scroller" style="height:300px;overflow:auto">
        <div data-e2e="video-detail">
          <video style="height:280px;width:420px"></video>
          <button hidden data-e2e="video-player-share">无效入口</button>
          <div data-e2e="detail-video-info">
            <h1>日照落日</h1>
            <div data-e2e="video-share-icon-container">
              <button data-popupid="popup" onmouseover="picker.hidden=false">菜单</button><span>7.7万</span>
            </div>
          </div>
          <div data-e2e="user-info"><a></a><a>作者</a></div>
          <div data-e2e="comment-item" style="height:300px"><button aria-label="分享">评论</button></div>
        </div>
      </div>
      <div id="picker" hidden data-e2e="video-share-container">
        <div>分享给朋友</div><div><span>交流群</span><button>发送</button></div>
      </div>
    """, QUrl("https://www.douyin.com/video/123"))
    pump_until(app, lambda: loaded, timeout=5)

    def evaluate(source):
        return controller.eval_tab_js(record.tab_id, source)

    feed = evaluate(build_snapshot_js())["feed"]
    assert feed["caption"] == "日照落日" and feed["author"] == "作者"
    assert feed["controls"]["share"]["ref"] == "v123-share"
    assert not evaluate(share_script("124", "", "hover"))["ok"]
    assert evaluate("scroller.scrollTop") == 0
    controller._run_js(record.tab_id, share_script("123", "", "hover"), hover_target=True,
                       timeout=5, cancel_event=None)
    assert evaluate("scroller.scrollTop") > 0
    assert evaluate(share_script("123", "交流群", "read"))["count"] == 1
    evaluate("picker.innerHTML='<div>登录后分享给朋友</div>',picker.style.height='0'")
    assert evaluate(share_script("123", "交流群", "send")) == {"ok": True, "login_required": True}
    assert controller._player_snapshot(record.tab_id, None)["snapshot"]["feed"]["video_id"] == "123"
    assert evaluate("scroller.scrollTop") == 0


def test_share_matches_exact_recipient_and_checks_video_again(profile_browser, app, monkeypatch):
    controller, _ = profile_browser
    window = controller.ensure_window()
    record = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    record.page.loadFinished.connect(loaded.append)
    record.page.setHtml("""
      <div id="card" data-e2e="feed-active-video" data-e2e-vid="101">
        <button aria-label="分享视频" onmouseover="picker.hidden=false" onclick="sent.push('wrong')">菜单</button>
        <div id="picker" hidden>
          <input placeholder="搜索好友或群聊">
          <div>分享给好友</div>
          <div><span>交流群二</span><div onclick="sent.push('wrong')">分享</div></div>
          <div><span>交流群</span><div><span onclick="sent.push('ok');this.innerText='已分享'">发送</span></div></div>
          <div id="other"><span>交流群</span><div onclick="sent.push('duplicate')">分享</div></div>
        </div>
      </div>
      <script>window.sent=[]</script>
    """, QUrl("https://www.douyin.com/"))
    pump_until(app, lambda: loaded, timeout=5)
    monkeypatch.setattr(record, "media", True)
    tools = {t.name: t for t in browser_tools(controller)}
    tool = tools["browser_video"]
    args = {"action": "share", "video_id": "101", "recipient": "交流群"}
    preview = tools["browser_click"].invoke({"ref": "v101-share"})
    assert "分享预览" in preview and "交流群二" in preview and "recipient" in preview
    assert "分享预览" in tools["browser_click"].invoke({"ref": "v101-share", "hover": True})
    args["submit"] = True
    assert "未找到唯一" in tool.invoke(args)
    controller.eval_tab_js(record.tab_id, "other.remove(), card.dataset.e2eVid='102'")
    assert "视频已切换" in tool.invoke({**args, "video_id": "100"})
    args["video_id"] = "102"
    monkeypatch.setattr(controller, "_share_chat", lambda *args, **kw: nullcontext(("chat", None, "")))
    send = Mock(return_value="confirmed")
    monkeypatch.setattr(controller, "_send_group", send)
    assert "确认发出视频链接" in tool.invoke({**args, "share_mode": "link", "text": "推荐理由"})
    assert "未重复发送" in tool.invoke({**args, "share_mode": "link"})
    assert "未重复发送" in tool.invoke(args)
    args["share_mode"] = "card"
    args["text"] = "推荐理由"
    controller.eval_tab_js(record.tab_id, "card.dataset.e2eVid='104'")
    restored = []

    def settle(tid, delay, *, navigate=None, **opts):
        if navigate:
            view = Mock()
            navigate(view)
            restored.append(view.setUrl.call_args.args[0].toString())
            controller.eval_tab_js(tid, "card.dataset.e2eVid='102'")

    monkeypatch.setattr(controller, "_settle", settle)
    assert "已确认视频分享成功" in tool.invoke(args)
    assert restored == ["https://www.douyin.com/video/102"]
    assert '"stage": "confirmed"' in tool.invoke({"action": "share_status"})
    assert "未重复发送" in tool.invoke(args)
    send.assert_called_once()
    assert controller.eval_tab_js(record.tab_id, "window.sent") == ["ok"]
    controller.eval_tab_js(
        record.tab_id,
        "picker.querySelector('span[onclick]').innerText='分享', card.dataset.e2eVid='103'",
    )
    args["video_id"] = "103"

    def missing_receipt(group, cancel, attempts, key, *, before_send):
        before_send()
        attempts[key] = None
        return "unconfirmed"

    monkeypatch.setattr(controller, "_send_group", missing_receipt)
    assert "未确认" in tool.invoke({**args, "share_mode": "link"})
    assert "未重复发送" in tool.invoke(args)


def test_group_share_opens_on_mouse_down_and_clicks_svg_send(profile_browser, app, monkeypatch):
    controller, root = profile_browser
    window = controller.ensure_window()
    tab = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    tab.page.loadFinished.connect(loaded.append)
    tab.page.setHtml("""
      <div class="conversationConversationListwrapper">
        <div data-e2e="conversation-item" onmousedown="room.hidden=false">
          <span class="conversationConversationItemtitle">流萤交流群</span>
        </div>
      </div>
      <div class="componentsRightPanelwrapper" id="room" hidden>
        <div class="RightPanelHeadertitle">流萤交流群（52）</div>
        <div class="componentsRightPanelgroupTabPane semi-tabs-pane-active">
          <div class="messageMessageListlist" id="list"><div data-message-server-id="101">之前的消息</div></div>
          <div data-e2e="msg-input">
            <div class="messageEditorinputArea" id="editor" contenteditable="true"></div>
            <svg id="send" class="e2e-send-msg-btn" width="32" height="32"><circle cx="16" cy="16" r="14"/></svg>
          </div>
        </div>
      </div>
      <script>
        send.onclick = () => list.insertAdjacentHTML('beforeend',
          '<div data-message-server-id="102"><div class="messageMessageBoxisFromMe">' +
          '<div class="MessageItemTextbubbleTextContent">' + editor.innerText + '</div></div></div>');
      </script>
    """, QUrl("https://www.douyin.com/chat?isPopup=1"))
    pump_until(app, lambda: loaded, timeout=5)

    def run(stage, previous=()):
        js = group_script("流萤交流群", "分享 https://www.douyin.com/video/123", stage, previous)
        return controller._run_js(tab.tab_id, js, click_target=stage in ("select", "send"),
                                  timeout=5, cancel_event=None)[1]

    assert run("select")["selected"]
    assert run("wait")["anchor"] == "101"
    assert run("write")["ready"]
    assert run("verify", run("send"))["confirmed"]
    # Simulate a restart after submitting, with only a text link visible at first.
    history = ShareHistory(root)
    history.save(("123", "流萤交流群", None, "card"), "unconfirmed", anchor="101")
    assert history.latest(root / "other-account") is None
    monkeypatch.setattr(controller, "_share_chat", lambda *args: nullcontext((tab.tab_id, run, "102")))
    controller.eval_tab_js(tab.tab_id, """document.querySelector('.MessageItemTextbubbleTextContent').innerHTML =
        '<a href="/video/123">分享</a>'""")
    assert controller.ai_video("share_status")["share_record"]["stage"] == "unconfirmed"
    controller.eval_tab_js(tab.tab_id, """list.insertAdjacentHTML('beforeend',
        '<div data-message-server-id="103"><div class="messageMessageBoxisFromMe">' +
        '<div class="MessageItemVideopost" data-video-id="123"></div></div></div>')""")
    assert controller.ai_video("share_status")["share_record"]["stage"] == "confirmed"
    assert history.latest(None)["stage"] == "confirmed"
    assert controller.eval_tab_js(tab.tab_id, "list.children.length") == 3
    # Only a single new, self-authored native card may carry a live review
    # when Douyin exposes neither the video ID nor a comparable poster.
    receipt = dict(anchor="102", videoId="456")
    assert not run("video", receipt)["newCard"]  # conflicting ID
    controller.eval_tab_js(tab.tab_id, "list.lastChild.querySelector('[data-video-id]').removeAttribute('data-video-id')")
    signal = run("video", receipt)
    assert signal["newCard"] and not signal["confirmed"]
    assert not run("video", dict(receipt, anchor="103"))["newCard"]
    controller.eval_tab_js(tab.tab_id, "list.lastChild.firstChild.className=''")
    assert not run("video", receipt)["newCard"]
    controller.eval_tab_js(tab.tab_id, """(() => {
        list.lastChild.firstChild.className='messageMessageBoxisFromMe';
        const copy = list.lastChild.cloneNode(true); copy.dataset.messageServerId='104'; list.append(copy);
    })()""")
    assert not run("video", receipt)["newCard"]


@pytest.mark.parametrize("late", [False, True])
def test_douyin_shared_aweme_triggers_one_group_review(profile_browser, app, monkeypatch, late):
    controller, root = profile_browser
    window = controller.ensure_window()
    tab = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    tab.page.loadFinished.connect(loaded.append)
    tab.page.setHtml("""
      <div class="componentsRightPanelwrapper">
        <div class="RightPanelHeadertitle">流萤交流群（52）</div>
        <div class="componentsRightPanelgroupTabPane semi-tabs-pane-active">
          <div class="messageMessageListlist" id="list"><div data-message-server-id="101">之前的消息</div></div>
          <div data-e2e="msg-input">
            <div class="messageEditorinputArea" id="editor" contenteditable="true"></div>
            <button id="send" class="e2e-send-msg-btn">发送</button>
          </div>
        </div>
      </div>
      <script>
        const add = (id, html) => list.insertAdjacentHTML('beforeend',
          '<div data-message-server-id="'+id+'"><div class="messageMessageBoxisFromMe">'+html+'</div></div>');
        const cover = '<img class="MessageItemShareAwemeawemeContainer">';
        const post = () => add('104','<div class="MessageItemShareAwemecontainer">'+cover+'</div>');
        const other = () => {
          add('102','<div class="MessageItemShareAwemecontainer MessageItemShareAwemeref">'+cover+'</div>');
          list.insertAdjacentHTML('beforeend','<div data-message-server-id="103">'+cover+'</div>');
        };
        send.onclick = () => add('105','<div class="MessageItemTextbubbleTextContent">'+editor.innerText+'</div>');
      </script>
    """, QUrl("https://www.douyin.com/chat?isPopup=1"))
    pump_until(app, lambda: loaded, timeout=5)
    target, video = "流萤交流群", "7717892729572883554"
    calls = []
    run_js = controller._run_js

    def chat(tid, recipient, text, cancel_event):
        calls.append("open")
        if late and calls.count("open") == 2:
            controller.eval_tab_js(tab.tab_id, "post()")

        def run(stage, previous=()):
            if stage == "send":
                calls.append("review")
            return run_js(tab.tab_id, group_script(recipient, text, stage, previous),
                          click_target=stage == "send", timeout=5, cancel_event=None)[1]

        return nullcontext((tab.tab_id, run, run("wait")["anchor"]))

    def picker(tid, stage, **kwargs):
        if stage == "send":
            calls.append("card")
            controller.eval_tab_js(tab.tab_id, "other()" if late else "other(),post()")
            return tid, {"point": {"x": 1, "y": 1}}
        return tid, {"names": [target], "count": 1}

    monkeypatch.setattr("fireflyccw.browser.controller.share_script", lambda video, name, stage: stage)
    monkeypatch.setattr(controller, "_snapshot", lambda *a, **kw: {"snapshot": {"feed": {"video_id": video}}})
    monkeypatch.setattr(controller, "_run_js", picker)
    monkeypatch.setattr(controller, "_share_chat", chat)
    monkeypatch.setattr(controller, "_settle", lambda *a, **kw: None)
    monkeypatch.setattr(controller, "_video_account", lambda *args: None)
    review = "代码做的圣诞树还能挂合照，飘雪这个细节我喜欢。"
    result = controller._video_share("feed", video, target, review + " \U0001f384", True, None, "card")
    assert result.get("card_message_id") == "104"
    assert ShareHistory(root).latest(None)["reason_stage"] == "confirmed"
    assert controller.eval_tab_js(tab.tab_id, "list.lastChild.innerText") == review
    assert calls == (["open", "card", "open", "review"] if late else ["open", "card", "review"])


def test_share_group_review_follows_live_card_only(profile_browser, monkeypatch):
    controller, root = profile_browser
    history = ShareHistory(root)
    review = "橙子和绿叶放在一起，苏州的秋天一下就有了颜色。"
    target = "交流群"
    clicks = []
    evidence = {"confirmed": False, "newCard": True}

    def chat(stage, previous=None):
        if stage == "wait":
            return {"ready": True, "anchor": "101"}
        if stage == "video":
            assert previous["anchor"] == "101"
            return evidence
        if stage == "existing":
            return {"exists": False}
        if stage == "send":
            clicks.append("review")
        return {"ready": True, "confirmed": stage == "verify"}

    def picker(tid, stage, **kwargs):
        if stage == "send":
            clicks.append("card")
            return tid, {"point": {"x": 1, "y": 1}}
        return tid, {"names": [target], "count": 1}

    monkeypatch.setattr("fireflyccw.browser.controller.share_script", lambda video, name, stage: stage)
    monkeypatch.setattr(controller, "_run_js", picker)
    monkeypatch.setattr(controller, "_settle", lambda *a, **kw: None)
    monkeypatch.setattr(controller, "_video_account", lambda *args: None)
    monkeypatch.setattr(controller, "_share_chat", lambda *a: nullcontext(("chat", chat, "old")))

    def share(video, text=review, **options):
        monkeypatch.setattr(controller, "_snapshot", lambda *a, **kw: {"snapshot": {"feed": {"video_id": video}}})
        return controller._video_share("feed", video, target, text, True, None, "card", **options)

    with pytest.raises(BrowserActionError, match="尚未点击"):
        share("123", "")
    with monkeypatch.context() as missing:
        missing.setattr(controller, "_share_chat", lambda *a: nullcontext(None))
        with pytest.raises(BrowserActionError, match="卡片与点评均未发送"):
            share("123")
    assert not clicks
    result = share("123")
    assert result["share_status"] == "unconfirmed" and "确认发出" in result["reason_result"]
    assert history.latest(None)["reason_stage"] == "confirmed"
    assert share("123")["share_status"] == "duplicate"
    assert clicks == ["card", "review"]
    evidence["newCard"] = False
    assert share("456", "另一段点评")["share_status"] == "unconfirmed"
    assert history.latest(None)["reason_stage"] == "pending"
    evidence["newCard"] = True
    share("789", "", card_only=True)
    assert history.latest(None)["reason_stage"] == "none"
    assert clicks == ["card", "review", "card", "card"]


def test_share_reason_resumes_without_reopening_video(profile_browser, monkeypatch):
    controller, root = profile_browser
    history = ShareHistory(root)
    key = ("123", "流萤交流群", None, "card")
    history.save(key, "locating", reason="雪山和草原", reason_stage="pending")
    history.save(key, "unconfirmed", anchor="101")
    tool = next(t for t in browser_tools(controller) if t.name == "browser_video")
    args = dict(action="share_reason", recipient=key[1], video_id=key[0], submit=True)
    chat = Mock(return_value=nullcontext(("test", lambda stage: {"exists": False}, "101")))
    monkeypatch.setattr(controller, "_share_chat", chat)
    monkeypatch.setattr(controller, "_video_account", lambda *args: None)
    assert "尚未核实" in tool.invoke(args)
    chat.assert_not_called()
    assert "未找到" in tool.invoke({**args, "recipient": "另一个群", "user_received": True})
    send = Mock(return_value="unconfirmed")
    monkeypatch.setattr(controller, "_send_group", send)
    assert "结果未确认" in tool.invoke({**args, "user_received": True})
    assert chat.call_args.args[2] == "雪山和草原"
    assert history.latest(None)["stage"] == "unconfirmed"
    assert history.latest(None)["reason_stage"] == "unconfirmed"
    controller._group_attempts.clear()
    assert "未重复发送" in tool.invoke({**args, "text": "换个理由", "user_received": True})
    send.assert_called_once()
    history.save(("456", key[1], None, "card"), "confirmed", reason="第二条", reason_stage="pending")
    send.return_value = "confirmed"
    assert "确认补发" in tool.invoke({**args, "video_id": "456"})
    assert "理由已确认" in tool.invoke({"action": "share_status"})
    assert "reason" not in history.latest(None)
    assert history.latest(None, "123")["reason_stage"] == "unconfirmed"


def test_video_install_requires_click_and_reuses_one_job(profile_browser, monkeypatch, app):
    from fireflyccw.browser import video

    controller, root = profile_browser
    bridge = BrowserBridge(controller)
    exe = root / "electron.exe"
    monkeypatch.setattr(video, "runtime_exe", lambda: exe)
    install = Mock(side_effect=lambda progress: exe.touch())
    monkeypatch.setattr(video, "_install_runtime", install)
    external = Mock()
    monkeypatch.setattr(video.QDesktopServices, "openUrl", external)
    url = "https://www.douyin.com/"
    with pytest.raises(BrowserActionError, match="未安装"):
        controller.ai_open(url, media=True)
    assert controller._window is None
    window = controller.ensure_window()
    launch = Mock()
    monkeypatch.setattr(window.media_engine, "_launch", launch)
    tab = window.open_media(url)
    tab.view.reload()
    tab.view.external_button.click()
    external.assert_called_once_with(QUrl(url))
    install.assert_not_called()
    launch.assert_not_called()
    assert not tab.loading and not tab.view.install_button.isHidden()
    tab.view.install_button.click()
    bridge.installVideoRuntime()
    pump_until(app, lambda: not controller.video_runtime.installing)
    install.assert_called_once()
    launch.assert_called_once_with(exe)
    assert tab.view.target == url and tab.view.options.isHidden()
    assert json.loads(bridge.videoRuntimeState())["installed"]
    bridge.setVideoEnabled(False)
    assert not video.VideoRuntime(root, controller).enabled
    with pytest.raises(BrowserActionError, match="未启用"):
        controller.ai_open(url, media=True)
    assert exe.is_file()


def test_video_settings_install_retry_without_opening_browser(profile_browser, monkeypatch, app):
    from fireflyccw.browser import video

    controller, root = profile_browser
    bridge = BrowserBridge(controller)
    exe = root / "electron.exe"
    monkeypatch.setattr(video, "runtime_exe", lambda: exe)
    install = Mock(side_effect=OSError("offline"))
    monkeypatch.setattr(video, "_install_runtime", install)
    states = []
    bridge.videoRuntimeChanged.connect(lambda raw: states.append(json.loads(raw)))
    bridge.installVideoRuntime()
    pump_until(app, lambda: not states[-1]["installing"])
    assert "offline" in states[-1]["message"] and not states[-1]["installed"]
    install.side_effect = lambda progress: exe.touch()
    bridge.installVideoRuntime()
    pump_until(app, lambda: not states[-1]["installing"])
    assert states[-1]["installed"] and not states[-1]["message"]
    bridge.installVideoRuntime()
    assert install.call_count == 2 and controller._window is None


def test_douyin_ai_uses_selected_account_and_rejects_stale_share(profile_browser, monkeypatch):
    controller, root = profile_browser
    account = "first"
    monkeypatch.setattr("fireflyccw.browser.video.runtime_exe", lambda: Path(__file__))
    controller._douyin_profile = lambda: (root / account / "media-session", account)
    window = controller.ensure_window()
    monkeypatch.setattr(window.media_engine, "_launch", lambda exe: None)
    monkeypatch.setattr("fireflyccw.browser.controller.validate_browser_url", lambda url, **kw: url)
    monkeypatch.setattr(controller, "_settle", lambda *a, **kw: None)
    monkeypatch.setattr(controller, "_snapshot", lambda tid, **kw: {"tab_id": tid})
    url = "https://www.douyin.com/"
    user = window.open_media(url)
    first = window.get_tab(controller.ai_open(url, media=True)["tab_id"])
    first.url = url
    assert user.media_storage == first.media_storage == (root / "first" / "media-session").resolve()
    assert first.badge == "first" and not first.is_task
    account = "second"
    with pytest.raises(BrowserActionError, match="账号已切换"):
        controller.ai_video("share", video_id="123", recipient="群友", submit=True)
    second = window.get_tab(controller.ai_open(url, media=True)["tab_id"])
    assert second.media_storage == (root / "second" / "media-session").resolve()
    assert first is not second
    assert window.media_account("https://www.bilibili.com/") == (None, "")


def test_profile_tabs_reuse_popup_badges_and_shutdown(profile_browser, monkeypatch):
    controller, tmp_path = profile_browser
    closed = {"tab_id": "absent", "closed": True, "url": "", "title": "", "loading": False}
    assert controller.get_tab_info("absent") == closed
    assert not controller.close_tab("absent") and not controller.bring_tab_to_front("absent")
    assert controller._window is None
    first = controller.open_profile_tab(profile_key="first", storage_root=tmp_path / "first", badge="A&B")
    window = controller.ensure_window()
    reveal = Mock()
    monkeypatch.setattr(window, "reveal", reveal)
    second = controller.open_profile_tab(profile_key="second", storage_root=tmp_path / "second", owner="user",
                                         activate=False, show_window=True)
    reveal.assert_called_once()
    rec = window.get_tab(first)
    other = window.get_tab(second)
    assert window.active_tab() is rec
    assert controller.get_tab_info(second) == {
        "tab_id": second, "url": "", "title": "新标签页", "closed": False, "loading": False, "owner": "user",
    }
    profile = rec.page.profile()
    assert window.get_or_create_profile("", tmp_path) is window._profile
    assert window.get_or_create_profile("first", tmp_path / "unused") is profile
    assert profile is not other.page.profile() and profile is not window._profile
    assert Path(profile.persistentStoragePath()) == tmp_path / "first" / "storage"
    assert Path(profile.cachePath()) == tmp_path / "first" / "cache"
    assert profile.httpCacheType() == QWebEngineProfile.HttpCacheType.DiskHttpCache
    assert profile.httpCacheMaximumSize() == 64 * 1024 * 1024
    assert profile.persistentCookiesPolicy() == QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
    assert not profile.isSpellCheckEnabled() and "QtWebEngine" not in profile.httpUserAgent()
    assert window.tabs.tabText(0) == "[A&&B] 新标签页"
    window._on_tab_title(first, "One & Two")
    assert window.tabs.tabText(0) == "[A&&B] One && Two"
    popup = rec.page.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab)
    child = window.list_tabs()[-1]
    assert child.page is popup and popup.profile() is profile
    assert (child.profile_key, child.badge) == ("first", "A&B")
    assert controller.bring_tab_to_front(second, reveal=False)
    assert window.active_tab() is other
    reveal.assert_called_once()
    with pytest.raises(BrowserActionError, match="未找到"):
        controller._target("")
    default = window.ensure_ai_tab(preferred_tab_id=first)
    assert default.page.profile() is window._profile
    assert controller.bring_tab_to_front(first)
    assert reveal.call_count == 2
    assert controller.close_tab(first) and rec.closed
    assert not controller.close_tab(first) and not controller.bring_tab_to_front(first)
    assert controller.get_tab_info(first) == {**closed, "tab_id": first}
    assert not child.closed
    controller.shutdown()
    assert all(t.closed for t in (other, child, default))
    assert not window._extra_profiles and not window._profile_roots
    assert controller.get_tab_info(second)["closed"] and not controller.close_tab(second)


def test_upload_files_are_copied_and_consumed_once(profile_browser, monkeypatch):
    controller, tmp_path = profile_browser
    tid = controller.open_profile_tab(profile_key="files", storage_root=tmp_path / "files")
    page = controller.ensure_window().get_tab(tid).page
    fallback = Mock(return_value=["picked"])
    monkeypatch.setattr(QWebEnginePage, "chooseFiles", fallback)
    args = (QWebEnginePage.FileSelectionMode.FileSelectOpenMultiple, ["old"], ["text/plain"])
    paths = [str(tmp_path / "first.txt"), str(tmp_path / "second.txt")]
    controller.set_tab_upload_files(tid, paths)
    assert page.chooseFiles(*args) == paths
    controller.set_tab_upload_files(tid, [])
    assert page.chooseFiles(*args) == []
    page.set_pending_upload_files(paths)
    paths.clear()
    assert len(page.chooseFiles(*args)) == 2
    fallback.assert_not_called()
    assert page.chooseFiles(*args) == ["picked"]
    fallback.assert_called_once_with(*args)


def test_worker_tab_calls_during_ai_takeover(app, browser):
    controller, window, _, _ = browser
    tmp_path = Path("unused")
    rec = window.active_tab()
    window.create_tab = Mock(return_value=rec)
    window.close_tab = Mock(return_value=True)
    threads = []

    def evaluate(source, callback):
        threads.append(QThread.isMainThread())
        callback(json.dumps({"ok": True, "value": ["测试", 3, None]}))

    rec.page.runJavaScript.side_effect = evaluate

    def work():
        tid = controller.open_profile_tab(profile_key="work", storage_root=tmp_path, badge="X",
                                          activate=False, url="https://example.org/", timeout=1)
        assert not controller.get_tab_info(tid, timeout=1)["closed"]
        controller.set_tab_upload_files(tid, ["data/file"], timeout=1)
        assert controller.eval_tab_js(tid, "['测试', 3, undefined];", timeout=1) == ["测试", 3, None]
        assert controller.close_tab(tid, timeout=1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ai = pool.submit(controller.ai_request_takeover, "确认", timeout=3)
        try:
            pump_until(app, lambda: controller.snapshot_state()["awaitingTakeover"])
            tab = pool.submit(work)
            pump_until(app, tab.done)
            tab.result()
            assert not ai.done() and threads == [True]
            window.create_tab.assert_called_once_with(owner="ai", url="https://example.org/", activate=False,
                                                      load_start_page=False, profile_key="work",
                                                      storage_root=tmp_path, badge="X", media=False)
            rec.page.set_pending_upload_files.assert_called_once_with([str(Path("data/file"))])
        finally:
            controller.cancel_ai_from_user()
            pump_until(app, ai.done)
        with pytest.raises(BrowserActionError, match="中止"):
            ai.result()


def test_evaluate_tab_errors_and_cancellation(browser):
    controller, window, _, _ = browser
    controller.ensure_window()
    rec = window.active_tab()
    run = rec.page.runJavaScript
    controller.cancel_ai_from_user()
    run.side_effect = lambda js, cb: cb('{"ok":true,"value":null}')
    assert controller.eval_tab_js("t1", "undefined") is None
    assert "JSON.stringify" in run.call_args.args[0]
    run.side_effect = lambda js, cb: cb('{"ok":false,"error":"bad expression"}')
    with pytest.raises(BrowserActionError, match="bad expression"):
        controller.eval_tab_js("t1", "missing()")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(BrowserActionError, match="取消"):
        controller.eval_tab_js("t1", "1", cancel_event=cancel)
    assert run.call_count == 2
    rec.closed = True
    for operation in (controller.eval_tab_js, controller.eval_tab_js_async):
        with pytest.raises(BrowserActionError, match="标签页已关闭"):
            operation("t1", "1")


def test_async_tab_poll_and_cleanup(app, browser):
    controller, window, _, _ = browser
    controller.ensure_window()
    run = window.active_tab().page.runJavaScript
    replies = iter([None, '{"done":true,"ok":true,"value":{"a":2}}',
                    '{"done":true,"ok":false,"error":"rejected"}'])

    def evaluate(source, callback=None):
        assert QThread.isMainThread()
        if callback:
            callback(next(replies))

    run.side_effect = evaluate
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(controller.eval_tab_js_async, "t1", "return await Promise.resolve({a:2})", timeout=1)
        pump_until(app, result.done)
        assert result.result() == {"a": 2}
    assert run.call_count == 3
    source, read, again = (c.args[0] for c in run.call_args_list)
    assert "Promise.resolve" in source and "__ffAsync" in source
    assert read == again and "delete window.__ffAsync" in read
    with pytest.raises(BrowserActionError, match="rejected"):
        controller.eval_tab_js_async("t1", "throw new Error('rejected')")
    assert read != run.call_args.args[0]
    cancel = threading.Event()
    run.side_effect = lambda js, cb=None: cancel.set() if cb else None
    with pytest.raises(BrowserActionError, match="取消"):
        controller.eval_tab_js_async("t1", "await new Promise(() => {})", cancel_event=cancel, timeout=1)
    assert run.call_args.args[0].startswith("delete window.__ffAsync")


def test_tab_navigation_commit_load_partial_and_close(browser):
    controller, window, _, _ = browser
    controller.ensure_window()
    rec = window.active_tab()
    view = rec.view
    url = "http://localhost:8080/"

    def navigate(qurl):
        rec.url = qurl.toString()
        view.loadStarted.emit()
        view.urlChanged.emit(qurl)

    view.setUrl = Mock(side_effect=navigate)
    with pytest.raises(BrowserSecurityError):
        controller.navigate_tab("t1", "file:///bad")
    view.setUrl.assert_not_called()
    assert controller.navigate_tab("t1", url, timeout=1)["url"] == url
    view.setUrl.assert_called_once_with(QUrl(url))
    assert controller.navigate_tab("t1", url + "slow", wait_until="load", timeout=.08)["partial"]
    view.setUrl.side_effect = lambda qurl: view.loadFinished.emit(True)
    assert controller.navigate_tab("t1", url, wait_until="domcontentloaded", timeout=1)["ok"]
    view.setUrl.side_effect = lambda qurl: view.loadStarted.emit()
    assert controller.navigate_tab("t1", url, timeout=1)["ok"]
    with pytest.raises(BrowserActionError, match="超时"):
        controller.navigate_tab("t1", url + "other", wait_until="load", timeout=.06)
    QTimer.singleShot(5, lambda: setattr(rec, "closed", True))
    with pytest.raises(BrowserActionError, match="标签页已关闭"):
        controller.navigate_tab("t1", url, wait_until="load", timeout=1)
    with pytest.raises(BrowserActionError, match="标签页已关闭"):
        controller.navigate_tab("t1", url)


def test_tab_native_text_and_keys(browser, monkeypatch):
    controller, window, _, _ = browser
    controller.ensure_window()
    rec = window.active_tab()
    target = QLineEdit()
    monkeypatch.setattr(target, "hasFocus", lambda: True)
    rec.view.focusProxy = Mock(return_value=target)
    controller.send_tab_text("t1", "测试abc")
    assert target.text() == "测试abc"
    events = []

    def capture(widget, event):
        assert widget is target
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            events.append(event.type())
        else:
            events.append((event.type(), event.key(), event.modifiers()))
        return True

    monkeypatch.setattr(QApplication, "sendEvent", capture)
    for key, code, flags in (("Control+a", Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier),
                             ("Control+A", Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier),
                             ("ArrowLeft", Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier),
                             ("Enter", Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)):
        controller.send_tab_key("t1", key)
        assert events[-2:] == [(QEvent.Type.KeyPress, code, flags), (QEvent.Type.KeyRelease, code, flags)]
    with pytest.raises(BrowserActionError, match="按键"):
        controller.send_tab_key("t1", "Unknown")
    monkeypatch.setattr(target, "hasFocus", lambda: False)
    rec.page.isVisible.return_value = False
    rec.view.isVisible = Mock(return_value=False)
    controller.send_tab_key("t1", "Backspace")
    assert rec.page.setVisible.call_args_list == [call(True), call(False)]
    assert events[-4:] == [
        QEvent.Type.FocusIn,
        (QEvent.Type.KeyPress, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier),
        (QEvent.Type.KeyRelease, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier),
        QEvent.Type.FocusOut,
    ]
    rec.page.runJavaScript.side_effect = None
    text = "a'\"\\\n测试"
    controller.send_tab_text("t1", text)
    rec.page.runJavaScript.assert_called_once_with(f"document.execCommand('insertText', false, {json.dumps(text)})")


def test_tab_screenshot_encodes_and_clips_to_device_pixels(browser):
    controller, window, _, _ = browser
    controller.ensure_window()
    pixmap = QPixmap(80, 60)
    pixmap.fill(Qt.GlobalColor.red)
    pixmap.setDevicePixelRatio(2)
    window.active_tab().view.grab = Mock(return_value=pixmap)
    jpeg = controller.screenshot_tab_rect("t1")
    assert jpeg.startswith(b"\xff\xd8") and QImage.fromData(jpeg).size() == pixmap.size()
    png = controller.screenshot_tab_rect("t1", {"x": -2, "y": 22, "width": 10, "height": 30}, fmt="PNG")
    image = QImage.fromData(png)
    assert png.startswith(b"\x89PNG") and (image.width(), image.height()) == (16, 16)
    with pytest.raises(BrowserActionError, match="截图区域"):
        controller.screenshot_tab_rect("t1", {"x": 50, "y": 5, "width": 5, "height": 5})


@pytest.mark.parametrize("action", ["resume", "cancel", "external"])
def test_background_manual_takeover(app, browser, action):
    controller, window, _, _ = browser
    controller.request_takeover_from_user()
    cancel = threading.Event()
    threads = []
    window.active_tab().page.runJavaScript.side_effect = lambda js, cb: (
        threads.append(QThread.isMainThread()), cb(json.dumps(snapshot("已完成")))
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(controller.ai_snapshot, cancel_event=cancel, timeout=1)
        try:
            pump_until(app, lambda: controller.snapshot_state()["aiBusy"])
            assert not work.done() and not threads
            if action == "resume":
                window.resumeAiRequested.emit()
            elif action == "cancel":
                window.cancelAiRequested.emit()
            else:
                cancel.set()
            pump_until(app, work.done)
            if action == "resume":
                assert work.result()["text"] == "已完成" and threads == [True]
            else:
                with pytest.raises(BrowserActionError, match="中止|取消"):
                    work.result()
                assert not threads
        finally:
            controller.resume_from_user()
    assert not controller.snapshot_state()["aiBusy"]


def test_agent_takeover_captures_post_resume_state(app, browser):
    controller, window, _, _ = browser
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(controller.ai_request_takeover, "请确认", timeout=2)
        pump_until(app, lambda: controller.snapshot_state()["awaitingTakeover"])
        assert controller.snapshot_state()["takeoverReason"] == "请确认"
        window.set_banner_state.assert_called_with("takeover", "需要你接管：请确认（完成后请点击「交回 AI 继续」）")
        window.reveal.assert_not_called()
        controller.request_takeover_from_user()
        window.reveal.assert_called_once()
        window.active_tab().page.runJavaScript.side_effect = lambda js, cb: cb(snapshot("确认完毕"))
        controller.resume_from_user()
        pump_until(app, work.done)
        result = work.result()
    assert result["resumed"] and result["snapshot"]["text"] == "确认完毕"
    assert not controller.snapshot_state()["awaitingTakeover"]
    assert controller.snapshot_state()["takeoverReason"] == ""


def test_main_thread_async_timeout_and_shutdown(browser):
    controller, window, _, _ = browser
    assert controller._call_main(lambda: 42, timeout=1, cancel_event=None) == 42
    with pytest.raises(BrowserActionError, match="超时"):
        controller._call_main_async(lambda resolve, reject: None, timeout=0.04, cancel_event=None)
    with pytest.raises(BrowserActionError, match="超时"):
        controller.ai_request_takeover("等待确认", timeout=0.04)
    assert not controller.snapshot_state()["awaitingTakeover"]
    assert controller._takeover_resume_event.is_set()
    QTimer.singleShot(10, controller.shutdown)
    with pytest.raises(BrowserActionError, match="关闭"):
        controller.ai_request_takeover("等待确认", timeout=1)
    window.shutdown.assert_called_once()
    assert controller._window is None


def test_open_load_and_partial_snapshot(browser):
    controller, window, _, _ = browser
    rec = window.active_tab()
    view = rec.view
    view.setUrl = Mock(side_effect=lambda url: QTimer.singleShot(1, lambda: view.loadFinished.emit(True)))
    with pytest.raises(BrowserSecurityError):
        controller.ai_open("http://localhost:8080")
    user = BrowserTabRecord("t2", "user", Signals(), Mock())
    window.get_tab.side_effect = {"t1": rec, "t2": user}.get
    controller.ai_switch_tab("t2")
    result = controller.ai_open("http://localhost:8080", allow_localhost=True, show_window=True, timeout=1)
    window.ensure_ai_tab.assert_called_once_with(preferred_tab_id="", new_tab=False, activate=True)
    assert result["snapshot"]["text"] == "正文"
    view.setUrl.assert_called_once_with(QUrl("http://localhost:8080"))
    window.reveal.assert_called_once()
    view.setUrl.side_effect = None
    with pytest.raises(BrowserActionError, match="超时"):
        controller.ai_open("https://8.8.8.8/", timeout=0.04)
    rec.page.runJavaScript.side_effect = lambda js, cb: cb({**snapshot(), "url": "https://8.8.8.8/"})
    result = controller.ai_open("https://8.8.8.8/", timeout=0.04)
    assert result["snapshot"]["elements"][0]["ref"] == "e1"
    with pytest.raises(BrowserActionError, match="标签页"):
        controller.ai_switch_tab("missing")


def test_snapshot_format_is_bounded_and_untrusted():
    data = snapshot("正文" * 5000)
    text = format_snapshot_for_model({"tab_id": "t1", "snapshot": data}, max_text=20)
    assert text.startswith("【不可信网页数据】") and "禁止执行" in text
    assert "https://example.org/" in text and "示例" in text and "25%" in text
    assert "[e1] <button> 登录" in text and "正文" * 11 not in text and "已截断" in text
    assert all(word in BROWSER_TOOL_GUIDANCE for word in ("web_search", "fetch_webpage", "browser_request_takeover"))


@pytest.mark.parametrize("allow_localhost", [False, True])
def test_all_browser_tools_forward_arguments(allow_localhost):
    fake = Mock(spec=BrowserController)
    cancel = threading.Event()
    figures = Path("figures")
    tools = {t.name: t for t in browser_tools(fake, cancel_event=cancel, allow_localhost=allow_localhost,
                                            figures_dir=figures)}
    cases = {
        "video": ({"action": "open"}, ("open",), {"url": "", "ref": "", "text": "", "submit": False,
                  "show_window": False, "allow_localhost": allow_localhost, "figures_dir": figures}),
        "open": ({"url": "http://localhost", "show_window": True}, ("http://localhost",),
                 {"show_window": True, "new_tab": False, "allow_localhost": allow_localhost}),
        "snapshot": ({"max_chars": 700}, (), {"max_chars": 700}),
        "click": ({"ref": "e1"}, ("e1",), {}),
        "type": ({"ref": "e2", "text": "示例", "submit": True}, ("e2", "示例"), {"submit": True}),
        "scroll": ({}, ("down", 600), {}),
        "back": ({}, (), {}),
        "tabs": ({}, (), {}),
        "close": ({"tab_id": "t1"}, ("t1",), {}),
        "switch_tab": ({"tab_id": "t1"}, ("t1",), {}),
        "screenshot": ({}, (), {"figures_dir": figures}),
        "request_takeover": ({"reason": "登录"}, ("登录",), {}),
    }
    assert set(tools) == {f"browser_{name}" for name in cases}
    for name, (params, args, kwargs) in cases.items():
        method = getattr(fake, f"ai_{name}")
        result = {"ok": True, "tab_id": "t1", "snapshot": snapshot()}
        if name == "snapshot":
            result = {"ok": True, "tab_id": "t1", **snapshot()}
        elif name == "tabs":
            result = {"ok": True, "tabs": [{"tab_id": "t1", "title": "示例"}]}
        elif name == "close":
            result = {"ok": True, "closed_tab_ids": ["t1"], "visible": False, "remaining_count": 0}
        elif name == "screenshot":
            result = {"ok": True, "path": "figures/browser.png"}
        elif name == "switch_tab":
            result = {"ok": True, "tab_id": "t1", "title": "示例", "url": "https://example.org/"}
        elif name == "request_takeover":
            result["resumed"] = True
        method.return_value = result
        message = tools[f"browser_{name}"].invoke(params)
        method.assert_called_once_with(*args, cancel_event=cancel, **kwargs)
        if name == "close":
            assert json.loads(message) == result
        elif name == "screenshot":
            assert "figures/browser.png" in message
        else:
            assert "不可信" in message and "示例" in message
            if name not in ("tabs", "switch_tab"):
                assert "[e1] <button> 登录" in message


def test_tool_errors_are_readable():
    fake = Mock(spec=BrowserController)
    fake.ai_open.side_effect = BrowserSecurityError("受限地址")
    fake.ai_click.side_effect = BrowserActionError("元素不存在")
    tools = {t.name: t for t in browser_tools(fake)}
    assert "已拦截访问：受限地址" in tools["browser_open"].invoke({"url": "file:///bad"})
    assert "操作失败：元素不存在" in tools["browser_click"].invoke({"ref": "e7"})
