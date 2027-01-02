"""Tests for video audio capture, ASR conditioning/segmentation, retry, and status reporting."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from fireflyccw.browser import video_audio
from fireflyccw.browser.tools import browser_tools


def _make_pcm_b64(samples: np.ndarray) -> str:
    clipped = np.clip(samples * 32768.0, -32768, 32767).astype("<i2")
    return base64.b64encode(clipped.tobytes()).decode("ascii")


def _fake_result(text: str, *, event: str = "<|Speech|>", lang: str = "<|zh|>",
                 tokens: list[str] | None = None, timestamps: list[float] | None = None):
    if tokens is None:
        tokens = list(text)
    if timestamps is None:
        timestamps = [i * 0.2 for i in range(len(tokens))]
    return SimpleNamespace(text=text, event=event, lang=lang, tokens=tokens, timestamps=timestamps)


def test_plausible_text_keeps_vocal_events_and_rejects_bgm_noise():
    assert video_audio._plausible_text("开饭时间", "<|Speech|>", "<|zh|>")
    assert video_audio._plausible_text("哈哈笑死我了", "<|Laughter|>", "<|zh|>")
    assert video_audio._plausible_text("救命", "<|BGM|>", "<|zh|>")
    assert video_audio._plausible_text("这波操作绝了", "<|Event_UNK|>", "<|zh|>")
    assert video_audio._plausible_text("hello world", "<|BGM|>", "<|en|>")
    assert not video_audio._plausible_text("The.", "<|BGM|>", "<|en|>")
    assert not video_audio._plausible_text("Yeah", "<|BGM|>", "<|en|>")
    assert not video_audio._plausible_text("开饭时间", "<|BGM|>", "<|nospeech|>")
    assert not video_audio._plausible_text("...", "<|Speech|>", "<|zh|>")


def test_condition_audio_removes_dc_and_normalizes_quiet_speech():
    t = np.arange(16000, dtype=np.float32) / 16000.0
    quiet = 0.015 * np.sin(2 * np.pi * 440 * t) + 0.02
    conditioned = video_audio._condition_audio(quiet)
    assert conditioned is not None
    assert abs(float(np.mean(conditioned))) < 1e-4
    assert float(np.max(np.abs(conditioned))) > 0.08
    assert float(np.max(np.abs(conditioned))) <= 1.0
    assert video_audio._condition_audio(np.zeros(16000, dtype=np.float32)) is None


def test_segment_audio_splits_long_clip_at_pause_valley():
    sr = 16000
    t6 = np.arange(sr * 6, dtype=np.float32) / sr
    part1 = 0.4 * np.sin(2 * np.pi * 500 * t6)
    pause = np.zeros(sr * 1, dtype=np.float32)
    part2 = 0.4 * np.sin(2 * np.pi * 600 * t6)
    audio = np.concatenate([part1, pause, part2])  # 13 s total
    segments = video_audio._segment_audio(audio, 0.0, 13.0, sr=sr)
    assert len(segments) == 2
    assert segments[0][0] <= 0.3
    assert 5.5 <= segments[0][1] <= 7.0
    assert 6.0 <= segments[1][0] <= 7.5
    assert segments[1][1] >= 12.7


def test_phrases_scales_timestamps_under_playback_drift():
    res = _fake_result("你好，世界！", tokens=["你", "好", "，", "世", "界", "！"],
                       timestamps=[0.0, 0.5, 1.0, 4.0, 4.5, 5.0])
    # Audio duration is 6.0 s, video timeline spanned 7.5 s (1.25x scale)
    phrases = list(video_audio._phrases(res, 10.0, 17.5, 6.0))
    assert len(phrases) == 2
    assert phrases[0][2] == "你好，"
    assert phrases[1][2] == "世界！"
    assert phrases[0][0] == pytest.approx(10.0, abs=0.05)
    assert phrases[1][0] == pytest.approx(15.0, abs=0.1)


def test_transcribe_accepts_laughter_and_rescues_bgm_masked_speech(monkeypatch):
    sr = 16000
    t = np.arange(sr * 3, dtype=np.float32) / sr
    tone = 0.25 * np.sin(2 * np.pi * 600 * t)
    chunk = {"start": 0.0, "end": 3.0, "pcm": _make_pcm_b64(tone)}

    monkeypatch.setattr(video_audio, "available", lambda: True)

    # 1. Laughter event with real Chinese dialogue must be preserved
    monkeypatch.setattr(video_audio, "_decode", lambda s: _fake_result("笑死我了真离谱", event="<|Laughter|>", lang="<|zh|>"))
    lines = video_audio.transcribe([chunk], lambda: None)
    assert len(lines) == 1 and "笑死我了真离谱" in lines[0]["text"]

    # 2. Pure BGM hallucination "The." triggers rescue pass; if rescue succeeds, dialogue is recovered
    calls = {"n": 0}
    def fake_decode(samples):
        calls["n"] += 1
        if calls["n"] == 1:
            return _fake_result("The.", event="<|BGM|>", lang="<|en|>")
        return _fake_result("终于听清这句话了", event="<|Speech|>", lang="<|zh|>")

    monkeypatch.setattr(video_audio, "_decode", fake_decode)
    music_ranges = []
    lines = video_audio.transcribe([chunk], lambda: None, music_ranges=music_ranges)
    assert music_ranges == [[0.0, 3.0]]
    assert len(lines) == 1
    assert "终于听清这句话了" in lines[0]["text"]
    assert lines[0]["mixedMusic"] is True


def test_transcribe_recovers_missing_end_timestamp(monkeypatch):
    sr = 16000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    tone = 0.2 * np.sin(2 * np.pi * 500 * t)
    chunk = {"start": 1.0, "end": 1.0, "pcm": _make_pcm_b64(tone)}
    monkeypatch.setattr(video_audio, "available", lambda: True)
    monkeypatch.setattr(video_audio, "_decode", lambda s: _fake_result("测试语音", event="<|Speech|>", lang="<|zh|>"))
    lines = video_audio.transcribe([chunk], lambda: None)
    assert len(lines) == 1
    assert lines[0]["start"] >= 1.0 and lines[0]["end"] <= 3.01


def test_watch_video_retries_audio_listen_and_reports_status(monkeypatch):
    from fireflyccw.browser.controller import BrowserController

    controller = BrowserController.__new__(BrowserController)
    controller._viewed_ranges = {}
    controller._recent_videos = []
    controller._last_viewed = None
    controller._check_cancelled = lambda ev: None
    controller._settle = lambda *a, **kw: None
    controller._wait_if_taken_over = lambda ev: None

    current = {"tab_id": "t1", "snapshot": {"feed": {"video_id": "999"}, "video": {"readyState": 4}}}
    controller._snapshot = lambda *a, **kw: current

    listen_calls = {"n": 0}
    finish_called = {"n": 0}
    sr = 16000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    pcm_b64 = _make_pcm_b64(0.2 * np.sin(2 * np.pi * 500 * t))

    def fake_run_js(tid, script, **kw):
        if "firefly.videoAudio" in script:
            if '"listen"' in script:
                listen_calls["n"] += 1
                # First attempt fails (track not ready), second succeeds!
                return ("ok", {"audio": True if listen_calls["n"] >= 2 else None})
            if '"finish"' in script:
                finish_called["n"] += 1
                return ("ok", {"audio": {"start": 0.0, "end": 2.0, "gap": False, "pcm": pcm_b64}})
        return ("ok", {"ok": True, "playing": True, "seeking": False, "position": 1.0, "duration": 10.0, "rate": 1})

    controller._run_js = fake_run_js
    monkeypatch.setattr(video_audio, "available", lambda: True)
    monkeypatch.setattr(video_audio, "transcribe", lambda chunks, cb, music_ranges=None: [
        {"start": 0.2, "end": 1.8, "text": "重试后成功听到了"}
    ])

    def fake_observe(duration, read, wait, capture=None, **kw):
        read(True)
        read(False)
        return {"watched": 2.0, "ended": False, "duration": 10.0, "ranges": [(0.0, 2.0)], "stalled": False}

    monkeypatch.setattr("fireflyccw.browser.controller.observe", fake_observe)

    res = controller._watch_video(current, None, seconds=2, frames=False)
    pb = res["playback"]
    assert listen_calls["n"] == 2
    assert finish_called["n"] == 1
    assert pb["audio_status"] == "speech"
    assert pb["speech"] == [{"start": 0.2, "end": 1.8, "text": "重试后成功听到了"}]


def test_browser_tools_surfaces_speech_without_frames_and_audio_status():
    controller = Mock()
    controller.use_browser_turn = Mock()
    controller.ai_video = Mock(side_effect=[
        {
            "tab_id": "t1",
            "snapshot": {"url": "https://www.douyin.com/video/1", "title": "测试", "feed": {"video_id": "1"}, "video": {}},
            "playback": {"watched": 5.0, "stalled": False, "speech": [{"start": 0.5, "end": 2.0, "text": "你好流萤"}], "audio_status": "speech"},
        },
        {
            "tab_id": "t1",
            "snapshot": {"url": "https://www.douyin.com/video/2", "title": "纯音乐", "feed": {"video_id": "2"}, "video": {}},
            "playback": {"watched": 5.0, "stalled": False, "audio_status": "music_only", "music_ranges": [[0.0, 5.0]]},
        },
        {
            "tab_id": "t1",
            "snapshot": {"url": "https://www.douyin.com/video/3", "title": "无音轨", "feed": {"video_id": "3"}, "video": {}},
            "playback": {"watched": 5.0, "stalled": False, "audio_status": "capture_failed"},
        },
    ])
    tool = next(t for t in browser_tools(controller, video_frames=False) if t.name == "browser_video")
    r1 = tool.invoke({"action": "watch", "video_id": "1", "seconds": 5})
    assert "你好流萤" in r1
    r2 = tool.invoke({"action": "watch", "video_id": "2", "seconds": 5})
    assert "检测到配乐时段" in r2
    r3 = tool.invoke({"action": "watch", "video_id": "3", "seconds": 5})
    assert "未采集到视频音轨" in r3
