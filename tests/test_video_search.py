from PySide6.QtCore import QUrl

from fireflyccw.browser.dom_scripts import _FEED_JS
from fireflyccw.browser.video_search import SEARCH_JS, build_open_result_js, build_search_js
from tests.test_browser_core import app, profile_browser, pump_until


def test_douyin_search_and_open_non_link_result(profile_browser, app):
    browser, _ = profile_browser
    window = browser.ensure_window()
    tab = window.create_tab(owner="ai", activate=True, load_start_page=False)
    window.ensure_silent_ready()
    loaded = []
    tab.page.loadFinished.connect(loaded.append)
    tab.page.setHtml("""
      <input placeholder="搜索"><input data-e2e="searchbar-input">
      <button data-e2e="searchbar-button" onclick="history.pushState({},'', '/root/search/'+term)">搜索</button>
      <button id="suggestion">搜索建议</button>
      <div id="search-content-area">
        <div data-e2e="search-result-card" data-e2e-vid="7712345678901234567" onclick="window.chosen=1">
          <div>00:19</div><div>66.9万</div><div>第一条</div><div>@甲</div>
        </div>
        <div onclick="window.chosen=2">
          <img width="150" height="100">
          <div>00:09</div><div>49.0万</div><div id="title2">第二条</div><div>@乙</div>
        </div>
        <div data-e2e="search-result-card"><div>图文</div><div>照片</div><div>@甲</div></div>
      </div>
      <script>
        document.querySelector('[data-e2e=searchbar-input]').oninput = e => {
          window.term = e.target.value;
          document.getElementById('suggestion').focus();
        };
      </script>
    """, QUrl("https://www.douyin.com/"))
    pump_until(app, lambda: loaded, timeout=5)

    def evaluate(script):
        return browser.eval_tab_js(tab.tab_id, script)

    assert evaluate(build_search_js("流萤"))["ok"]
    assert evaluate("decodeURIComponent(location.pathname)") == "/root/search/流萤"
    scan = "(() => {" + _FEED_JS + SEARCH_JS + "return searchResults;})()"
    results = evaluate(scan)
    assert [r["title"] for r in results] == ["第一条", "第二条"]
    assert evaluate(build_open_result_js(results[0]["ref"]))["video_id"] == "7712345678901234567"
    assert evaluate("window.chosen") == 1
    assert evaluate(build_open_result_js(results[1]["ref"]))["ok"]
    assert evaluate("window.chosen") == 2
    evaluate("document.getElementById('title2').innerText='已被替换'")
    assert not evaluate(build_open_result_js(results[1]["ref"]))["ok"]
    evaluate("""document.body.insertAdjacentHTML('beforeend',
      '<div data-e2e="feed-active-video" style="position:fixed;inset:0"></div>')""")
    assert evaluate(scan) == []
