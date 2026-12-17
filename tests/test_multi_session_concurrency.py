"""Session isolation, consecutive chat turns and speech routing, without network calls."""

import json
import time
from threading import Event
from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.store import ConversationStore
from fireflyccw.conversation.window import ConversationBridge, ConversationWindow, RequestWorker
from fireflyccw.review.bridge import ReviewBridge
from fireflyccw.voice import VoiceController, VoiceSettings


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


def until(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    assert predicate()


@pytest.fixture
def owner(app, tmp_path):
    bridge = ConversationBridge(None, root=tmp_path, model_factory=lambda mode: mode)
    bridge.memory_queue.submit = Mock()
    bridge.translate_queue.submit = Mock()
    bridge.review_bridge = ReviewBridge(bridge, bridge)
    yield bridge
    bridge._shutting_down = True
    bridge.stream_timer.stop()
    for key in list(bridge._chat_bursts):
        bridge.cancelConversation(key)
    for run in list(bridge._runs.values()):
        run.worker.cancel()
        run.worker.wait(5000)
    bridge.shutdown_background_processes()
    bridge.review_bridge.shutdown()
    bridge.stop_memory()
    bridge.store.close()
    bridge.deleteLater()


@pytest.fixture
def bridge(owner, monkeypatch):
    # Keep real Qt signals but choose the order of progress, completed and finished.
    monkeypatch.setattr(RequestWorker, "start", Mock())
    return owner


def start(bridge, mode="chat", text="开始"):
    key = bridge.store.create(mode)
    bridge.selectConversation(key)
    bridge.send(text)
    return bridge._runs[key]


def complete(run, text="完成", error=""):
    run.worker.completed.emit(run.conversation_id, run.message_id, text, error)
    run.worker.finished.emit()


def test_real_threads_interleave_without_leaking_thinking_or_results(owner, monkeypatch):
    gates = {label: Event() for label in ("甲", "乙")}
    pushes, moods = [], []
    owner.streamUpdated.connect(lambda raw: pushes.append(json.loads(raw)))
    owner.mood.connect(moods.append)

    def request(worker, run_id):
        label = worker.message
        for n in range(2):
            worker.progressed.emit(worker.conversation["id"], worker.message_id,
                                   {"reasoning": "思考" + label, "content": f"{label}{n}"}, False)
        if not gates[label].wait(8):
            return "", "timeout"
        return "答复" + label, ""

    monkeypatch.setattr(RequestWorker, "_request", request)
    try:
        a, b = start(owner, text="甲"), start(owner, text="乙")
        ka, kb = a.conversation_id, b.conversation_id
        until(lambda: len(pushes) >= 4)
        assert {p["content"] for p in pushes} == {"甲0", "甲1", "乙0", "乙1"}
        assert owner.busy_ids == [ka, kb] and owner.busy_id == kb
        assert owner.payload()["live"]["content"] == "乙1"
        owner.selectConversation(ka)
        assert owner.payload()["live"]["content"] == "甲1"
        owner.selectConversation(kb)
        gates["甲"].set()
        until(lambda: ka not in owner._runs)
        assert owner.worker is b.worker and owner.payload()["live"]["reasoning"] == "思考乙"
        assert moods == ["thinking", "thinking"]
        gates["乙"].set()
        until(lambda: not owner.has_active_runs)
        assert len(moods) == 3
        for key, label in ((ka, "甲"), (kb, "乙")):
            user, answer = owner.store.messages(key)
            assert user["status"] == "sent" and user["content"] == label
            assert answer["content"] == "答复" + label
            assert answer["thinking"]["reasoning"] == "思考" + label
    finally:
        for gate in gates.values():
            gate.set()


@pytest.mark.parametrize("mode", ["writing", "code"])
def test_project_exclusion_before_submit_and_retry_and_independent_review(bridge, mode):
    chat = start(bridge)
    a = start(bridge, mode, "项目甲")
    bridge.newProjectConversation(a.project_id)
    other = bridge.active[mode]
    bridge.send("不应落库")
    assert "项目甲" in bridge.notice and "另一会话" in bridge.notice
    assert bridge.store.messages(other) == []
    assert bridge.payload()["project_busy_by"] == a.conversation_id
    failed = bridge.store.submit(other, "重试")
    bridge.store.set_message_status(other, failed, "failed")
    bridge.retry(failed)
    assert bridge.store.messages(other)[0]["status"] == "failed"
    assert not json.loads(bridge.review_bridge.createFile("blocked.txt"))["ok"]
    b = start(bridge, mode, "项目乙")
    assert len(bridge.payload()["active_runs"]) == 3
    assert bridge.is_project_busy(a.project_id) and not bridge.is_project_busy(a.project_id, a.conversation_id)
    for run in (a, b):
        run.worker.reviewCompleted.emit(run.project_id, "review", {"files": [{"path": run.project_id}]}, False, "")
    complete(a)
    assert bridge.store.messages(a.conversation_id)[-1]["review"]["files"][0]["path"] == a.project_id
    assert bridge.busy_ids == [chat.conversation_id, b.conversation_id]
    bridge.selectConversation(other)
    assert bridge.payload()["project_busy_by"] is None
    assert json.loads(bridge.review_bridge.createFile("allowed.txt"))["ok"]
    complete(b)
    assert bridge.store.messages(b.conversation_id)[-1]["review"]["files"][0]["path"] == b.project_id
    complete(chat)


def test_cancel_only_target_and_preserve_focused_voice(bridge):
    voice = bridge.voice_controller = Mock()
    shared = Mock()
    bridge.model_factory = lambda mode: shared
    a = start(bridge)
    bridge.send("追问")
    b = start(bridge)
    bridge.cancelConversation(a.conversation_id)
    assert a.worker.cancel_event.is_set() and not b.worker.cancel_event.is_set()
    shared.root_client.close.assert_not_called()
    assert not bridge.payload()["current_cancelling"]
    assert bridge.payload()["active_runs"][0]["cancelling"]
    complete(a)  # A successful-looking completion racing with cancellation is still cancelled.
    assert [m["status"] for m in bridge.store.messages(a.conversation_id) if m["role"] == "user"] == ["failed"] * 2
    voice.stop.assert_not_called()
    b.worker.progressed.emit(b.conversation_id, b.message_id, {"content": "乙"}, True)
    voice.feed_chat_stream.assert_called_once_with(f"turn:{b.conversation_id}:{b.message_id}", "乙")
    bridge.newConversation()
    bridge.cancelRequest()
    assert b.worker.cancel_event.is_set()
    voice.stop.assert_called_once()
    complete(b, error="取消")
    assert not bridge.has_active_runs


def test_approvals_route_by_call_not_current_project(bridge, app):
    a, b = start(bridge, "code", "项目一"), start(bridge, "code", "项目二")
    for run, call in ((a, "one"), (b, "two")):
        run.worker.approvalRequested.emit(run.conversation_id, {"call_id": call, "command": call})
    app.processEvents()
    value = bridge.payload()
    assert value["pending_approval"]["call_id"] == "two"
    assert value["pending_approval_elsewhere"]["call_id"] == "one"
    assert [(p["conversation_title"], p["project_id"], p["mode"]) for p in value["pending_approvals"]] == [
        ("项目一", a.project_id, "code"), ("项目二", b.project_id, "code")]
    bridge.focusPendingApproval()
    assert bridge.active["code"] == a.conversation_id
    bridge.resolveApproval("two", "deny", note="拒绝")
    assert b.worker._approval_decision["action"] == "deny" and a.worker._approval_decision is None
    assert a.pending_approval and not b.pending_approval
    bridge.resolveApproval("one", "allow_once")
    assert a.worker._approval_decision["call_id"] == "one"
    assert not bridge.payload()["pending_approvals"]


def test_queued_messages_bundle_after_finish_and_ignore_old_signals(bridge):
    voice = bridge.voice_controller = Mock()
    accepted = []
    bridge.accepted.connect(lambda mode, key: accepted.append((mode, key)))
    first = start(bridge)
    key = first.conversation_id
    bridge.send("第二条")
    bridge.sendWithBurst("第三条", 500)
    assert accepted == [("chat", key)] * 3
    assert bridge.payload()["current_queued_count"] == 2
    users = bridge.store.messages(key)
    assert [m["content"] for m in users] == ["开始", "第二条", "第三条"]
    assert all(m["status"] == "sending" for m in users)
    bridge.switchMode("writing")
    complete(first)
    second = bridge._runs[key]
    assert second.worker.model == "chat" and RequestWorker.start.call_count == 2
    assert second.bundled_message_ids == [m["id"] for m in users[1:]]
    assert second.message_id == users[-1]["id"]
    assert second.worker.message.endswith("[1] 第二条\n[2] 第三条")
    assert voice.begin_chat_stream.call_args.kwargs["user_text"] == "第二条\n第三条"
    first.worker.progressed.emit(key, second.message_id, {"content": "过期"}, True)
    first.worker.completed.emit(key, second.message_id, "过期", "")
    first.worker.finished.emit()
    assert bridge._runs[key] is second and second.live["content"] == ""
    complete(second)
    assert bridge.memory_queue.submit.call_args.args[3] == "第二条\n第三条"
    rows = bridge.store.messages(key)
    assert [m["status"] for m in rows if m["role"] == "user"] == ["sent"] * 3
    assert len(rows) == 5 and not bridge.busy_ids


def test_steer_during_model_then_run_queued_task(owner):
    from fireflyccw.smoke import OfflineModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    entered, resume = Event(), Event()
    prompts = []

    class PausedModel(OfflineModel):
        def _generate(self, messages, **kwargs):
            prompts.append(messages)
            if len(prompts) == 1:
                entered.set()
                assert resume.wait(10)
                return super()._generate(messages, **kwargs)
            answer = "按补充执行" if len(prompts) == 2 else "追加完成"
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])

    owner.model_factory = lambda mode: PausedModel()
    run = start(owner, "code")
    key = run.conversation_id
    try:
        until(entered.is_set, timeout=10)
        assert owner.sendDuringRun(key, "稍后再检查", False)
        assert owner.sendDuringRun(key, "先不要写文件", True)
        assert owner.payload()["current_queued_count"] == 1
        assert len(run.bundled_message_ids) == 2
    finally:
        resume.set()
    until(lambda: not owner.has_active_runs, timeout=15)
    rows = owner.store.messages(key)
    assert [m["content"] for m in rows if m["role"] != "user"] == ["按补充执行", "追加完成"]
    assert [m["content"] for m in rows] == ["开始", "先不要写文件", "按补充执行", "稍后再检查", "追加完成"]
    assert rows[2]["thinking"]["steps"][0]["status"] == "skipped"
    assert len(prompts) == 3
    assert isinstance(prompts[1][-1], HumanMessage) and "先不要写文件" in prompts[1][-1].content
    assert isinstance(prompts[1][-2], ToolMessage) and "尚未执行" in prompts[1][-2].content
    assert "稍后再检查" not in str(prompts[1]) and "稍后再检查" in prompts[2][-1].content
    assert not (owner.review_bridge.store(run.project_id).files_root / "probe.txt").exists()


def test_burst_timer_typing_background_mode_and_failure(bridge):
    bridge.context_window_factory = lambda mode: {"chat": 1234, "code": 4321}[mode]
    bridge.sendWithBurst("甲", 200)
    key = bridge.active["chat"]
    timer = bridge._chat_bursts[key]["timer"]
    assert bridge.payload()["current_busy"] and not bridge._runs
    bridge.notifyTyping(key, True)
    assert 900 <= timer.remainingTime() <= 1200
    for _ in range(5):
        bridge.notifyTyping(key, True)
    assert 2900 <= timer.remainingTime() <= 3200
    bridge.sendWithBurst("乙", 100)
    assert len(bridge.store.messages(key)) == 2 and not bridge._runs
    bridge.switchMode("code")
    until(lambda: key in bridge._runs)
    run = bridge._runs[key]
    assert run.worker.context_window == 1234 and run.worker.model == "chat"
    assert run.bundled_user_texts == ["甲", "乙"] and RequestWorker.start.call_count == 1
    bridge.selectConversation(key)
    bridge.send("丙")
    complete(run, error="网络错误")
    assert [m["status"] for m in bridge.store.messages(key) if m["role"] == "user"] == ["failed"] * 3
    assert not bridge.has_active_runs and not bridge._chat_bursts


def test_pending_burst_cancel_archive_and_immediate_send(bridge):
    bridge.sendWithBurst("暂存", 800)
    key = bridge.active["chat"]
    bridge.archive(key)
    bridge.delete(key)
    assert not bridge.store.get(key)["archived"]
    bridge.cancelConversation(key)
    assert not bridge._chat_bursts and bridge.store.messages(key)[0]["status"] == "failed"
    bridge.context_window_factory = lambda: 5678
    bridge.sendWithBurst("继续", 800)
    bridge.send("马上发")
    run = bridge._runs[key]
    assert run.bundled_user_texts == ["继续", "马上发"] and run.worker.context_window == 5678
    assert not bridge._chat_bursts
    complete(run)
    bridge.send("/compact")
    bridge.send("暂不能发")
    assert bridge.payload()["compacting"] and bridge.notice
    assert not bridge._runs[key].queued_followups


@pytest.mark.parametrize("streaming", [True, False])
def test_voice_strips_bubble_markers_and_ignores_other_sources(app, tmp_path, streaming):
    settings = VoiceSettings(path=tmp_path / "voice.json", environ={})
    settings.save({"enabled": True, "auto_play_chat": True, "streaming_sentences": streaming,
                   "gptsovits": {"ref_audio_path": "test.wav", "prompt_text": "测试"}})
    voice = VoiceController(settings=settings)
    try:
        with patch.object(voice, "_enqueue_sentence") as enqueue:
            assert voice.begin_chat_stream("turn:b:1")
            voice.stop(source_id="turn:a:1")
            voice.finish_chat_stream("turn:a:1", "过期语音。")
            assert voice.playback_state()["source_id"] == "turn:b:1"
            voice.feed_chat_stream("turn:b:1", "第一条消息[[ms")
            voice.feed_chat_stream("turn:b:1", "第一条消息[[msg]]第二条消息。")
            voice.finish_chat_stream("turn:b:1", "第一条消息[[msg]]第二条消息。[[msg]]尾声")
            spoken = "".join(c.kwargs["sentence"] for c in enqueue.call_args_list)
            assert spoken.replace(" ", "") == "第一条消息第二条消息。尾声"
            assert voice.begin_chat_stream("turn:b:2")
            voice.stop(source_id="turn:b:2")
            with patch.object(voice, "speak") as speak:
                voice.finish_chat_stream("turn:b:2", "取消后不应恢复朗读。")
                speak.assert_not_called()
    finally:
        voice.shutdown()
        voice.deleteLater()


def test_background_burst_cannot_take_voice_until_selected(bridge):
    voice = bridge.voice_controller = Mock()
    bridge.sendWithBurst("后台问题", 500)
    background = bridge.active["chat"]
    foreground = start(bridge, text="当前问题")
    bridge._flush_chat_burst(background)
    other = bridge._runs[background]
    assert voice.begin_chat_stream.call_count == 1
    assert bridge._voice_conversation_id == foreground.conversation_id
    bridge.selectConversation(background)
    assert bridge._voice_conversation_id == background
    assert voice.begin_chat_stream.call_args.kwargs["user_text"] == "后台问题"
    complete(foreground)
    voice.finish_chat_stream.assert_not_called()
    complete(other)
    assert voice.finish_chat_stream.call_args.args[0] == f"turn:{background}:{other.message_id}"


def test_missing_result_fails_active_and_waiting_messages(bridge):
    first = start(bridge)
    bridge.send("排队")
    first.worker.finished.emit()
    assert not bridge.has_active_runs and RequestWorker.start.call_count == 1
    assert [m["status"] for m in bridge.store.messages(first.conversation_id)] == ["failed", "failed"]


def test_single_followup_and_failed_model_creation(bridge):
    first = start(bridge)
    key = first.conversation_id
    bridge.send("下一条")
    complete(first)
    second = bridge._runs[key]
    assert second.worker.message == "下一条" and second.bundled_message_ids == [second.message_id]
    bridge.send("第三条")
    bridge.model_factory = Mock(side_effect=ValueError("模型不可用"))
    complete(second)
    assert bridge.notice == "模型不可用" and not bridge.has_active_runs
    assert [m["status"] for m in bridge.store.messages(key) if m["role"] == "user"] == ["sent", "sent", "failed"]
    bridge.sendWithBurst("不应落库", 500)
    assert not bridge._chat_bursts and len(bridge.store.messages(key)) == 5


def test_window_shutdown_cancels_all_workers_and_bursts(app, tmp_path, monkeypatch):
    monkeypatch.setattr(RequestWorker, "start", Mock())
    window = ConversationWindow(root=tmp_path, model_factory=lambda mode: object(),
                                settings_path=tmp_path / ".env", settings_environ={})
    bridge = window.bridge
    try:
        a = start(bridge)
        bridge.send("排队")
        b = start(bridge)
        bridge.newConversation()
        key = bridge.active["chat"]
        bridge.sendWithBurst("尚未发出", 1000)
        cancels = [r.worker.cancel_event for r in (a, b)]
        window.shutdown()
        assert all(event.is_set() for event in cancels)
        assert not bridge._runs and not bridge._chat_bursts
        store = ConversationStore(tmp_path)
        try:
            for cid in (a.conversation_id, b.conversation_id, key):
                rows = store.messages(cid)
                assert rows and all(m["status"] == "failed" for m in rows)
        finally:
            store.close()
    finally:
        window.shutdown()
        window.close()
        window.deleteLater()
