"""Exercise the real WebEngine UI with deterministic, concurrent bridge snapshots."""

import json

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.window import ConversationWindow
from fireflyccw.smoke import OfflineModel


@pytest.fixture
def js(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = ConversationWindow(root=tmp_path, model_factory=lambda mode: OfflineModel(),
                                settings_path=tmp_path / ".env", settings_environ={})
    page = window.view.page()

    def evaluate(script):
        result = []
        loop = QEventLoop()
        page.runJavaScript(f"JSON.stringify((() => {{ {script} }})())",
                           lambda value: (result.append(value), loop.quit()))
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        assert result and result[0], f"WebEngine did not return a result: {script}"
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
        assert evaluate("""
            window.calls = [];
            bridge = {
              send: text => calls.push(['send', text]),
              sendWithBurst: (text, delay) => calls.push(['burst', text, delay]),
              notifyTyping: (id, typing) => calls.push(['typing', id, typing]),
              cancelConversation: id => calls.push(['stop', id]),
              cancelRequest: () => calls.push(['legacy']),
              selectConversation: id => calls.push(['jump', id]),
            };
            FireflyCode.bind(bridge);
            window.snapshot = overrides => render({...window.fireflyUIState,
              mode: 'chat', active: 'a', busy: null, busy_ids: [], active_runs: [],
              conversations: ['a','b','c'].map(id => ({id, mode: 'chat', title: '会话' + id})),
              messages: [], attachments: [], live: null, current_busy: false, current_queued_count: 0,
              project_busy_by: null, pending_approvals: [], pending_approval: null, ...overrides});
            window.typeText = text => {
              $('input').value = text;
              $('input').dispatchEvent(new Event('input', {bubbles: true}));
            };
            return true;
        """)
        yield evaluate
    finally:
        window.review.timer.stop()
        window.shutdown()
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_bubble_boundaries_and_streaming_tail(js):
    assert js(r"""
        const split = content => splitChatBubbles(content, 'chat');
        const code = '  ````js\n```\n[[msg]]\n````';
        const widget = '~~~firefly-ui\n{"title":"[[msg]]"}\n~~~';
        return [split(' A [[msg]]\n B [[msg]][[msg]] C '), split(code),
                split(widget + '\n[[msg]]next'), split('part[[ms'),
                split('intro[[msg]]```firefly-ui\n[[msg]]\n```[[msg]]end'),
                split('```js\n[[ms'), splitChatBubbles('a[[msg]]b', 'code')];
    """) == [["A", "B", "C"], ["  ````js\n```\n[[msg]]\n````"],
             ['~~~firefly-ui\n{"title":"[[msg]]"}\n~~~', 'next'], ['part'],
             ['intro', '```firefly-ui\n[[msg]]\n```', 'end'], ['```js\n[[ms'], ['a[[msg]]b']]


def test_single_bubble_hides_extra_edge_separator(js):
    assert js("""
        const replies = ['Hello[[msg]]', '[[msg]]Hello'];
        snapshot({messages: replies.map((content, id) => ({id, role: 'assistant', content}))});
        const displayed = [...document.querySelectorAll('#messages .assistant > .message-text')];
        return [replies.map(text => splitChatBubbles(text, 'chat')), displayed.map(node => node.textContent)];
    """) == [[['Hello'], ['Hello']], ['Hello', 'Hello']]


def test_background_actions_are_session_scoped(js):
    assert js("""
        snapshot({busy_ids: ['b']});
        typeText('hello');
        const banner = $('background-run-banner');
        const row = id => document.querySelector(`[data-conversation-id="${id}"].history-item`);
        const single = [!$('send').disabled, $('composer').ariaBusy, !!row('b').querySelector('.history-run-indicator'),
          row('b').querySelector('.danger').disabled, row('a').querySelector('.danger').disabled,
          banner.querySelector('.background-run-message').textContent];
        snapshot({busy_ids: ['b','c'], active_runs: [
          {conversation_id:'b'}, {conversation_id:'c', has_pending_approval:true}]});
        calls.length = 0;
        banner.querySelector('[data-bg-action=jump]').click();
        banner.querySelector('.bg-run-chip [data-conversation-id=b][data-bg-action=stop]').click();
        return [single, banner.textContent.includes('共 2 个后台会话运行中'),
          row('c').classList.contains('is-approval-waiting'), banner.querySelectorAll('.bg-run-chip').length,
          banner.querySelector('[data-bg-action=stop]').disabled, calls];
    """) == [[True, "false", True, True, False, "另一会话「会话b」正在执行中…"],
             True, True, 2, False, [["jump", "c"], ["stop", "b"]]]
    assert js("""
        delete bridge.cancelConversation;
        FireflyCode.syncState({active:'a', busy:'b', mode:'code'});
        const stop = () => $('background-run-banner').querySelector('[data-bg-action=stop]');
        const stillStopping = stop().disabled;
        FireflyCode.syncState({active:'a', busy:null, mode:'code'});
        FireflyCode.syncState({active:'a', busy:'b', mode:'code'});
        stop().click();
        return [stillStopping, stop().textContent, calls.at(-1)];
    """) == [True, '正在停止…', ['legacy']]


def test_busy_chat_burst_typing_queue_and_acceptance(js):
    assert js("""
        snapshot({busy_ids:['a'], current_busy:true, current_queued_count:2});
        typeText('f'); typeText('first');
        const ready = [!$('send').hidden, !$('send').disabled, !$('stop').hidden,
          !$('chat-queued-pill').hidden, $('chat-queued-pill').textContent];
        $('composer').requestSubmit();
        typeText('second'); $('composer').requestSubmit();
        acceptSubmission('chat', 'a');
        const pending = $('input').value;
        $('stop').click();
        snapshot({active:'b'}); typeText('/help'); $('composer').requestSubmit();
        acceptSubmission('chat','a');
        const otherDraft = $('input').value;
        acceptSubmission('chat','b');
        return [ready, pending, otherDraft, $('input').value, $('chat-queued-pill').hidden,
          calls.filter(c => c[0] !== 'typing'), calls.filter(c => c[0] === 'typing').slice(0,2)];
    """) == [[True, True, True, True, '已排队 2 条追问，回复后自动接上'], 'second', '/help', '', True,
             [['burst', 'first', 1050], ['burst', 'second', 1050], ['stop', 'a'], ['send', '/help']],
             [['typing', 'a', True], ['typing', 'a', False]]]
    assert js("""
        snapshot({mode:'code', busy:'b', busy_ids:['b']}); typeText('edit');
        const idle = !$('send').disabled;
        snapshot({mode:'code', project_busy_by:'b'});
        const locked = $('send').disabled;
        snapshot({mode:'code', current_busy:true});
        const running = $('send').hidden && !$('stop').hidden;
        snapshot({current_busy:true, active_runs:[{conversation_id:'a', compacting:true}]});
        typeText('wait');
        return [idle, locked, running, $('send').disabled, $('stop').hidden];
    """) == [True] * 5


def test_running_task_steer_or_enqueue(js):
    assert js("""
        bridge.sendDuringRun = (id, text, steer, done) => {
          calls.push([id, text, steer]);
          acceptSubmission(state.mode, id);
          done(true);
        };
        const press = (key, options = {}) => $('input').dispatchEvent(new KeyboardEvent('keydown',
          {key, bubbles:true, cancelable:true, ...options}));
        const running = {mode:'code', current_busy:true, current_accepts_followups:true, busy_ids:['a']};
        snapshot(running);
        typeText('现在补充');
        const ready = ['send','stop'].every(id => $(id).offsetWidth && !$(id).disabled);
        press('Enter', {isComposing:true});
        press('Enter', {shiftKey:true});
        press('Tab');
        press('Enter');
        typeText('下一轮'); press('Enter', {ctrlKey:true});
        typeText('补充两句'); $('send').click();
        applyPreferences({...preferencesState, followup_mode:'queue'});
        typeText('再追加'); $('send').click();
        typeText('临时引导'); press('Enter', {ctrlKey:true});
        typeText('仍然排队'); press('Enter');
        applyPreferences({...preferencesState, send_key:'ctrl_enter'});
        typeText('默认发送'); press('Enter'); press('Enter', {ctrlKey:true});
        typeText('临时切换'); press('Enter', {ctrlKey:true, altKey:true});
        applyPreferences({...preferencesState, send_key:'enter'});
        snapshot({...running, current_queued_count:2});
        const queued = $('chat-queued-pill').textContent;
        snapshot({...running, current_cancelling:true, current_accepts_followups:false});
        typeText('停止中'); press('Enter');
        return [ready, calls, queued, $('input').value, $('send').disabled];
    """) == [True, [['a', '现在补充', True], ['a', '下一轮', False], ['a', '补充两句', True],
                    ['a', '再追加', False], ['a', '临时引导', True], ['a', '仍然排队', False],
                    ['a', '默认发送', False], ['a', '临时切换', True]],
             '已排队 2 条，当前任务完成后依次执行', '停止中', True]


def test_burst_navigation_and_completed_bubbles(js):
    assert js("""
        snapshot({messages: ['first', 'second', '**reply**[[msg]][[sticker:cake]]', 'next', 'plain']
          .map((content, id) => ({id:id+1, content, role:[2,4].includes(id) ? 'assistant' : 'user'}))});
        const dots = [...document.querySelectorAll('.turn-nav-dot')];
        const [multi, single] = document.querySelectorAll('#messages .assistant');
        return [dots.map(d => d.dataset.turnId), dots[0].getAttribute('aria-label'),
          multi.querySelectorAll('.message-label').length, multi.querySelectorAll('.message-bubbles > .message-bubble').length,
          !!multi.querySelector('strong'), !!multi.querySelector('.chat-sticker-img'),
          single.querySelector(':scope > .message-text.message-bubble').textContent, !single.querySelector('.message-bubbles')];
    """) == [['1', '4'], '跳转到第 1 轮：first · second', 1, 2, True, True, 'plain', True]


def test_stream_reuses_bubbles_and_switches_running_session(js):
    assert js("""
        const show = (id, content) => snapshot({active:id, busy:'b', busy_ids:['a','b'], current_busy:true,
          live:{conversation_id:id, message_id:1, mode:'chat', content, duration_ms:0}});
        show('a', 'first[[ms');
        const first = document.querySelector('.live-message .message-text.message-bubble');
        const partial = first.textContent;
        const update = content => { streamUpdate({...state.live, content}); flushPendingStreamRender(); };
        update('first[[msg]]');
        const dots = document.querySelector('.chat-typing-dots');
        const second = dots.parentNode;
        update('first[[msg]]second');
        const stable = first.isConnected && second.isConnected && !dots.isConnected;
        show('b', 'other');
        streamUpdate({...state.live, conversation_id:'a', content:'late'}); flushPendingStreamRender();
        return [partial, stable, second.textContent, document.querySelectorAll('.live-message').length,
          document.querySelector('.live-message .message-text').textContent];
    """) == ['first', True, 'second', 1, 'other']
