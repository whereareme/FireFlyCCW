"""Error turns and inline reviews in the real conversation WebEngine."""

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.window import ConversationWindow
from fireflyccw.smoke import OfflineModel


def test_error_review_styles():
    css = (Path(__file__).parents[1] / "src/fireflyccw/conversation/web/style.css").read_text(encoding="utf-8")

    def rule(selector):
        _, found, body = css.partition(f"\n{selector} {{")
        assert found, selector
        return body.split("}", 1)[0]

    review = rule(".message.error .inline-review-card")
    assert "margin-left: 0;" in review
    assert "max-width: 100%;" in review
    assert "border-left: 3px" not in rule(".message.error")
    assert "border-radius: 12px;" in rule(".inline-review-card")
    for button in (".inline-review-toggle", ".inline-review-open"):
        assert "border-radius: 8px;" in rule(button)


@pytest.fixture
def js(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = ConversationWindow(
        root=tmp_path, model_factory=lambda mode: OfflineModel(),
        settings_path=tmp_path / ".env", settings_environ={},
    )

    def evaluate(script):
        result, loop = [], QEventLoop()
        window.view.page().runJavaScript(
            f"JSON.stringify((() => {{ {script} }})())", lambda value: (result.append(value), loop.quit())
        )
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        assert result and result[0], f"No WebEngine result: {script}"
        return json.loads(result[0])

    try:
        window.show()
        for _ in range(200):
            if evaluate("return Boolean(window.fireflyUIState)"):
                break
            loop = QEventLoop()
            QTimer.singleShot(25, loop.quit)
            loop.exec()
        else:
            pytest.fail("Conversation UI did not initialize")
        yield evaluate
    finally:
        window.shutdown()
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_review_alignment_and_corners(js):
    measurements = js("""
        const review = {added_lines: 361, files: [{path: 'pelican.html'}]};
        render({...window.fireflyUIState, mode: 'code', active: 'alignment', messages: [
            {id: 1, role: 'error', content: 'OpenAIConnectionError', review,
             thinking: {reasoning: '正在核对', duration_ms: 250300}},
            {id: 2, role: 'assistant', content: '完成', review}
        ]});
        const error = document.querySelector('.message.error');
        const cards = [...document.querySelectorAll('.inline-review-card')];
        const rows = [];
        for (const theme of ['dark', 'light']) {
            document.documentElement.dataset.theme = theme;
            for (const expanded of [false, true]) {
                const rects = ['.thinking-card', '.message-text', '.inline-review-card']
                    .map(selector => error.querySelector(selector).getBoundingClientRect());
                rows.push({left: rects.map(r => r.left), visible: rects.every(r => r.width > 0),
                           stateMatches: cards.every(card => card.classList.contains('is-expanded') === expanded),
                           radii: cards.map(card => getComputedStyle(card).borderRadius)});
                cards.forEach(card => card.querySelector('.inline-review-toggle').click());
            }
        }
        return rows;
    """)
    for row in measurements:
        assert row["visible"] and row["stateMatches"]
        assert max(row["left"]) - min(row["left"]) <= 2
        assert row["radii"] == ["12px", "12px"]


def test_thinking_headings_and_plain_text(js):
    result = js(r"""
        const thinking = {reasoning: '**Preparing pelican.html****Planning pelican SVG scene**'};
        const publish = () => {
            render({...window.fireflyUIState, mode: 'code', active: 'headings', messages: [
                {id: 1, role: 'error', content: 'OpenAIConnectionError', thinking}
            ]});
            return document.querySelector('.thinking-reasoning');
        };
        const node = publish(), first = node.firstChild;
        const headings = [...node.querySelectorAll('strong')].map(el => el.textContent);
        const text = node.textContent;
        thinking.duration_ms = 250300;
        const cached = publish().firstChild === first;
        thinking.reasoning = '**A**\n\n**B** <img> **<b>**';
        const mixed = publish();
        const safe = !mixed.querySelector('img, b') && mixed.textContent === 'A\n\nB <img> <b>';
        thinking.reasoning = '正在核对';
        return {headings, text, cached, safe, plain: publish().textContent};
    """)
    assert result["headings"] == ["Preparing pelican.html", "Planning pelican SVG scene"]
    assert result["text"] == "Preparing pelican.html\n\nPlanning pelican SVG scene"
    assert result["cached"] and result["safe"]
    assert result["plain"] == "正在核对"


def test_retry_tracks_following_error_progress(js):
    labels = js("""
        const user = {id: 1, role: 'user', status: 'failed', content: '写文件'};
        const error = {id: 2, role: 'error', content: 'OpenAIConnectionError'};
        const thinking = {steps: [{label: '写入文件', status: 'done'}]};
        const review = {files: [{path: 'pelican.html'}]};
        return [{thinking: {reasoning: '正在核对'}}, {thinking}, {}, {review}, {review, role: 'assistant'}]
            .map(change => {
                render({...window.fireflyUIState, mode: 'code', active: 'retry',
                        messages: [user, {...error, ...change}]});
                const button = document.querySelector('.message.user .message-retry');
                return [button.textContent, button.title];
            });
    """)
    failed = ["发送失败 · 重试", "使用当前选择的模型重新发送这条消息及附件"]
    interrupted = ["回复中断 · 继续重试", "已执行部分步骤，点击继续完成或重试（已改动文件可在审视区查看）"]
    assert labels == [failed, interrupted, failed, interrupted, failed]
