"""Tests for local GPT-SoVITS voice synthesis, streaming splitter, and Live2D lip sync."""

from __future__ import annotations

import array
import io
import json
import math
import struct
import time
import wave
from pathlib import Path

import httpx
import pytest
from PySide6.QtCore import QCoreApplication, QObject, Signal
from PySide6.QtWidgets import QApplication


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])

from fireflyccw.voice.bridge import VoiceBridge
from fireflyccw.voice.gptsovits import (
    GPTSoVITSClient,
    GPTSoVITSError,
    WavAudio,
    compute_rms_level,
    parse_wav_pcm,
)
from fireflyccw.voice.player import VoiceController
from fireflyccw.voice.sanitizer import SentenceStreamSplitter, sanitize_for_tts, split_sentences
from fireflyccw.voice.settings import VoiceSettings, resolve_emotion_reference


def _make_wav_bytes(
    *,
    sample_rate: int = 32000,
    channels: int = 1,
    duration_sec: float = 0.08,
    amplitude: float = 0.5,
    streaming_header: bool = False,
    float32: bool = False,
) -> bytes:
    frames = int(sample_rate * duration_sec)
    if float32:
        floats = array.array(
            "f",
            (
                amplitude * math.sin(2.0 * math.pi * 440.0 * i / sample_rate)
                for i in range(frames)
                for _ in range(channels)
            ),
        )
        pcm = floats.tobytes()
        fmt_chunk = struct.pack(
            "<4sIHHIIHH",
            b"fmt ",
            16,
            3,  # IEEE float
            channels,
            sample_rate,
            sample_rate * channels * 4,
            channels * 4,
            32,
        )
        data_size = 0xFFFFFFFF if streaming_header else len(pcm)
        riff_size = 0xFFFFFFFF if streaming_header else 4 + len(fmt_chunk) + 8 + len(pcm)
        return b"RIFF" + struct.pack("<I", riff_size) + b"WAVE" + fmt_chunk + b"data" + struct.pack("<I", data_size) + pcm

    ints = array.array(
        "h",
        (
            int(round(amplitude * 32767 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate)))
            for i in range(frames)
            for _ in range(channels)
        ),
    )
    pcm = ints.tobytes()
    if streaming_header:
        fmt_chunk = struct.pack(
            "<4sIHHIIHH",
            b"fmt ",
            16,
            1,
            channels,
            sample_rate,
            sample_rate * channels * 2,
            channels * 2,
            16,
        )
        return (
            b"RIFF"
            + struct.pack("<I", 0xFFFFFFFF)
            + b"WAVE"
            + fmt_chunk
            + b"data"
            + struct.pack("<I", 0xFFFFFFFF)
            + pcm
        )

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class _FakePlayer(QObject):
    lipSyncLevelChanged = Signal(float)
    playbackIdle = Signal()
    playbackError = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.enqueued: list[tuple[int, WavAudio]] = []
        self.configured: list[dict] = []
        self.stopped_count = 0
        self._playing = False

    def configure(self, *, volume: float, lip_sync_enabled: bool, lip_sync_gain: float) -> None:
        self.configured.append(
            {"volume": volume, "lip_sync_enabled": lip_sync_enabled, "lip_sync_gain": lip_sync_gain}
        )

    def is_playing(self) -> bool:
        return self._playing

    def enqueue(self, generation: int, audio: WavAudio) -> None:
        self.enqueued.append((generation, audio))
        self._playing = True
        self.lipSyncLevelChanged.emit(compute_rms_level(audio.pcm))

    def stop(self) -> None:
        self.stopped_count += 1
        self._playing = False
        self.lipSyncLevelChanged.emit(0.0)

    def finish_playback(self) -> None:
        self._playing = False
        self.lipSyncLevelChanged.emit(0.0)
        self.playbackIdle.emit()


def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    QCoreApplication.processEvents()
    assert predicate()


def test_voice_settings_persistence_and_emotion_resolution(tmp_path: Path):
    settings_path = tmp_path / "voice-settings.json"
    vs = VoiceSettings(path=settings_path)
    assert vs.data["enabled"] is False
    assert vs.data["gptsovits"]["base_url"] == "http://127.0.0.1:9880"

    snap = vs.save(
        {
            "enabled": True,
            "volume": 0.75,
            "lip_sync_gain": 1.6,
            "gptsovits": {
                "base_url": "http://127.0.0.1:9880/",
                "ref_audio_path": r"D:\GPT-SoVITS\ref\default.wav",
                "prompt_text": "你好呀",
                "speed_factor": 1.1,
                "emotion_refs": {
                    "happy": {
                        "ref_audio_path": r"D:\GPT-SoVITS\ref\happy.wav",
                        "prompt_text": "太好了！",
                    },
                    "sad": {
                        "ref_audio_path": r"D:\GPT-SoVITS\ref\sad.wav",
                        "prompt_text": "别难过啦…",
                    },
                },
            },
        }
    )
    assert snap["configured"] is True
    assert snap["gptsovits"]["base_url"] == "http://127.0.0.1:9880"

    reloaded = VoiceSettings(path=settings_path)
    assert reloaded.data["enabled"] is True
    assert reloaded.data["volume"] == 0.75
    assert resolve_emotion_reference(reloaded.data, "happy")["ref_audio_path"].endswith("happy.wav")
    # Alias mapping: cry -> sad; everyday smile/watch stay on gentle default voice
    assert resolve_emotion_reference(reloaded.data, "smile")["emotion_key"] == "default"
    assert resolve_emotion_reference(reloaded.data, "watch")["emotion_key"] == "default"
    assert resolve_emotion_reference(reloaded.data, "cry")["emotion_key"] == "sad"
    assert resolve_emotion_reference(reloaded.data, "cat")["emotion_key"] == "default"
    # Unconfigured mood falls back to default
    assert resolve_emotion_reference(reloaded.data, "angry")["emotion_key"] == "default"
    assert resolve_emotion_reference(reloaded.data, "angry")["ref_audio_path"].endswith("default.wav")

    with pytest.raises(ValueError):
        vs.save({"gptsovits": {"base_url": "ftp://127.0.0.1:9880"}})
    with pytest.raises(ValueError):
        vs.save({"volume": 2.0})


def test_sanitizer_strips_stickers_emojis_markdown_and_code():
    raw = "今天辛苦啦✨ [[sticker:happy]] 看看 [这篇说明](https://example.com) 吧\n```python\nprint('hi')\n```\n(*/ω＼*)"
    cleaned = sanitize_for_tts(raw)
    assert "sticker" not in cleaned
    assert "print" not in cleaned
    assert "https://" not in cleaned
    assert "这篇说明" in cleaned
    assert "今天辛苦啦" in cleaned

    assert sanitize_for_tts("[[sticker:cat]] ✨ (*/ω＼*)") == ""


def test_sentence_stream_splitter_incremental_and_safe_boundaries():
    splitter = SentenceStreamSplitter(min_chars=4, soft_max_chars=30)

    # Partial sticker or unclosed sentence should not emit prematurely
    assert splitter.feed("今天天气真不错呀") == []
    assert splitter.feed("今天天气真不错呀！[[sticker:hap") == ["今天天气真不错呀！"]
    assert splitter.feed("今天天气真不错呀！[[sticker:happy]] 我们去吃橡木蛋糕卷吧？") == [
        "我们去吃橡木蛋糕卷吧？"
    ]
    # Unclosed code fence is held back until closed
    assert splitter.feed("今天天气真不错呀！[[sticker:happy]] 我们去吃橡木蛋糕卷吧？```py\nx=1") == []
    assert splitter.flush("今天天气真不错呀！[[sticker:happy]] 我们去吃橡木蛋糕卷吧？```py\nx=1\n``` 记得带伞") == [
        "记得带伞"
    ]

    # Decimals and filenames should not be split in the middle
    parts = split_sentences("版本号是 3.14 哦，启动 api_v2.py 就行。晚安！")
    assert any("3.14" in p and "api_v2.py" in p for p in parts)
    assert parts[-1] == "晚安！"

    # Long comma-only replies split cleanly and terminate clauses with "。" instead of dangling "，"
    long_msg = "突然给我装上语音功能了呀，你该不会是刚才还没逗够，专门装好想亲耳听我说那些让人脸红的话吧，快试试看效果怎么样，要是声音怪怪的可不许笑我"
    clauses = split_sentences(long_msg)
    assert len(clauses) >= 2
    assert all(not c.endswith("，") for c in clauses)

    from fireflyccw.voice.player import infer_voice_mood
    assert infer_voice_mood("", long_msg) == "shy"
    assert infer_voice_mood("", "非要听的话就勉强小声来一句，可不许笑话我呀") == "shy"


def test_wav_parser_and_rms_calculation():
    standard = parse_wav_pcm(_make_wav_bytes(amplitude=0.5))
    assert standard.sample_rate == 32000
    assert standard.channels == 1
    assert standard.sample_width == 2
    assert compute_rms_level(standard.pcm) > 0.4

    streaming = parse_wav_pcm(_make_wav_bytes(amplitude=0.4, streaming_header=True))
    assert len(streaming.pcm) == len(standard.pcm)
    assert compute_rms_level(streaming.pcm) > 0.3

    f32 = parse_wav_pcm(_make_wav_bytes(amplitude=0.5, float32=True))
    assert f32.sample_width == 2
    assert compute_rms_level(f32.pcm) > 0.4

    silent = parse_wav_pcm(_make_wav_bytes(amplitude=0.0))
    assert compute_rms_level(silent.pcm) == 0.0

    with pytest.raises(GPTSoVITSError):
        parse_wav_pcm(b"not a wav file at all")


def test_gptsovits_client_synthesizes_and_caches_weights(tmp_path: Path):
    calls: list[tuple[str, str, dict | None]] = []
    sample_wav = _make_wav_bytes(amplitude=0.5)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/set_gpt_weights":
            calls.append(("GET", request.url.path, dict(request.url.params)))
            return httpx.Response(200, json={"message": "success"})
        if request.url.path == "/set_sovits_weights":
            calls.append(("GET", request.url.path, dict(request.url.params)))
            return httpx.Response(200, json={"message": "success"})
        if request.url.path == "/tts":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(("POST", request.url.path, body))
            return httpx.Response(200, content=sample_wav, headers={"content-type": "audio/wav"})
        return httpx.Response(404, json={"message": "not found"})

    client = GPTSoVITSClient(transport=httpx.MockTransport(handler))
    vs = VoiceSettings(path=tmp_path / "voice-settings.json")
    cfg = vs.save(
        {
            "enabled": True,
            "gptsovits": {
                "base_url": "http://127.0.0.1:9880",
                "gpt_weights_path": r"D:\models\firefly.ckpt",
                "sovits_weights_path": r"D:\models\firefly.pth",
                "ref_audio_path": r"D:\ref\default.wav",
                "prompt_text": "默认台词",
                "emotion_refs": {
                    "happy": {"ref_audio_path": r"D:\ref\happy.wav", "prompt_text": "开心台词"}
                },
            },
        }
    )

    audio1 = client.synthesize("你好呀！", cfg, mood="happy")
    assert audio1.sample_rate == 32000
    # Second call should NOT re-apply identical weights.
    audio2 = client.synthesize("今天天气真好。", cfg, mood="idle")
    assert audio2.sample_rate == 32000

    assert [c[1] for c in calls] == ["/set_gpt_weights", "/set_sovits_weights", "/tts", "/tts"]
    assert calls[2][2]["ref_audio_path"] == r"D:\ref\happy.wav"
    assert calls[2][2]["prompt_text"] == "开心台词"
    assert calls[3][2]["ref_audio_path"] == r"D:\ref\default.wav"


def test_gptsovits_client_auto_falls_back_to_v1_api_py(tmp_path: Path):
    calls: list[tuple[str, str, dict | None]] = []
    sample_wav = _make_wav_bytes(sample_rate=48000, amplitude=0.4)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tts":
            calls.append(("POST", "/tts", None))
            return httpx.Response(404, json={"detail": "Not Found"})
        if request.url.path == "/":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(("POST", "/", body))
            return httpx.Response(200, content=sample_wav)
        if request.url.path in ("/set_gpt_weights", "/set_sovits_weights"):
            return httpx.Response(404, json={"detail": "Not Found"})
        if request.url.path == "/set_model":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(("POST", "/set_model", body))
            return httpx.Response(200, json={"code": 0, "message": "Success"})
        return httpx.Response(404)

    client = GPTSoVITSClient(transport=httpx.MockTransport(handler))
    vs = VoiceSettings(path=tmp_path / "voice-settings.json")
    cfg = vs.save(
        {
            "enabled": True,
            "gptsovits": {
                "api_mode": "auto",
                "base_url": "http://127.0.0.1:9880",
                "ref_audio_path": r"D:\ref\default.wav",
                "prompt_text": "默认台词",
            },
        }
    )

    audio1 = client.synthesize("第一句。", cfg)
    audio2 = client.synthesize("第二句。", cfg)
    assert audio1.sample_rate == 48000
    assert audio2.sample_rate == 48000
    # First call probes /tts -> 404 -> falls back to POST /; second call goes straight to POST /.
    assert [c[1] for c in calls] == ["/tts", "/", "/"]
    assert calls[1][2]["refer_wav_path"] == r"D:\ref\default.wav"
    assert calls[1][2]["prompt_language"] == "zh"


def test_voice_controller_streaming_and_bridge(qapp, tmp_path: Path):
    synthesized: list[tuple[str, str]] = []
    sample_wav = _make_wav_bytes(amplitude=0.45)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tts":
            body = json.loads(request.content.decode("utf-8"))
            synthesized.append((body["text"], body["ref_audio_path"]))
            return httpx.Response(200, content=sample_wav)
        return httpx.Response(200, json={"message": "ok"})

    settings = VoiceSettings(path=tmp_path / "voice-settings.json")
    settings.save(
        {
            "enabled": True,
            "auto_play_chat": True,
            "auto_play_companion": True,
            "streaming_sentences": True,
            "gptsovits": {
                "ref_audio_path": r"D:\ref\default.wav",
                "prompt_text": "默认",
                "emotion_refs": {
                    "happy": {"ref_audio_path": r"D:\ref\happy.wav", "prompt_text": "开心"}
                },
            },
        }
    )
    player = _FakePlayer()
    controller = VoiceController(
        settings=settings,
        client=GPTSoVITSClient(transport=httpx.MockTransport(handler)),
        player=player,
    )
    bridge = VoiceBridge(controller, file_picker=lambda title, start, flt: r"D:\picked\voice.wav")
    lip_levels: list[float] = []
    controller.lipSyncLevelChanged.connect(lip_levels.append)

    try:
        assert controller.begin_chat_stream("turn:c1:1", user_text="今天好开心呀")
        controller.feed_chat_stream("turn:c1:1", "太好了，恭喜你呀！")
        controller.finish_chat_stream("turn:c1:1", "太好了，恭喜你呀！我们去吃蛋糕卷吧。", mood="happy", final_source_id="42")

        _wait_until(lambda: len(player.enqueued) == 2)
        assert [s[0] for s in synthesized] == ["太好了，恭喜你呀！", "我们去吃蛋糕卷吧。"]
        assert all(s[1] == r"D:\ref\happy.wav" for s in synthesized)
        assert controller.playback_state()["source_id"] == "42"
        assert any(level > 0.3 for level in lip_levels)

        # Clicking speakMessage on the active message toggles stop
        stop_res = json.loads(bridge.speakMessage("42", "太好了，恭喜你呀！", ""))
        assert stop_res["ok"] is True
        assert stop_res["action"] == "stopped"
        assert lip_levels[-1] == 0.0

        # File picker bridge works
        picked = json.loads(bridge.pickFile("audio", ""))
        assert picked == {"ok": True, "path": r"D:\picked\voice.wav"}

        # Companion bubble speech with calm "smile" mood uses gentle default voice
        assert controller.speak_companion("屏幕上的代码写得挺顺利嘛。", mood="smile")
        _wait_until(lambda: len(synthesized) == 3)
        assert synthesized[-1][1] == r"D:\ref\default.wav"

        # Toggle mute disables and stops
        mute_res = json.loads(bridge.toggleMute())
        assert mute_res["enabled"] is False
        assert controller.is_enabled() is False
    finally:
        controller.shutdown()


def test_voice_cache_instant_hit_and_on_ready_sync(qapp, tmp_path: Path):
    calls: list[str] = []
    sample_wav = _make_wav_bytes(sample_rate=48000, amplitude=0.4)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/tts":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(body["text"])
            if "失败" in body["text"]:
                return httpx.Response(500, json={"message": "boom"})
            return httpx.Response(200, content=sample_wav)
        return httpx.Response(200, json={"message": "ok"})

    settings = VoiceSettings(path=tmp_path / "voice-settings.json")
    settings.save(
        {
            "enabled": True,
            "auto_play_companion": True,
            "gptsovits": {
                "ref_audio_path": r"D:\ref\default.wav",
                "prompt_text": "默认",
            },
        }
    )
    player = _FakePlayer()
    controller = VoiceController(
        settings=settings,
        client=GPTSoVITSClient(transport=httpx.MockTransport(handler)),
        player=player,
    )
    try:
        # First call synthesizes asynchronously, then invokes on_ready when audio arrives.
        ready_events: list[str] = []
        assert controller.speak_companion("我先瞄一眼屏幕…", mood="watch", on_ready=lambda: ready_events.append("first"))
        assert ready_events == []  # Not shown before audio is ready
        _wait_until(lambda: ready_events == ["first"])
        assert len(calls) == 1
        assert len(player.enqueued) == 1

        # Second call hits disk cache synchronously: 0 extra HTTP requests, instant on_ready!
        assert controller.speak_companion("我先瞄一眼屏幕…", mood="watch", on_ready=lambda: ready_events.append("cached"))
        assert ready_events == ["first", "cached"]
        assert len(calls) == 1  # Zero network calls on cache hit!
        assert len(player.enqueued) == 2

        # On synthesis failure, on_ready fallback still runs so bubble never gets lost.
        assert controller.speak_companion("触发失败测试。", mood="watch", on_ready=lambda: ready_events.append("fallback"))
        _wait_until(lambda: "fallback" in ready_events)
    finally:
        controller.shutdown()


def test_patrol_and_live_watch_interval_reset_on_voice_playback_start(qapp):
    from fireflyccw.desktop import Live2DWindow
    from fireflyccw.screen_companion import ScreenCompanionController

    companion = ScreenCompanionController(model_factory=lambda: None)
    try:
        companion.configure(enabled=True, mode="interval", interval_seconds=45)
        companion._last_interaction_at = 100.0
        companion.set_voice_busy(True)
        assert companion._run_check(manual=False) is False

        companion.mark_voice_playback_started(now=250.0)
        assert companion._last_interaction_at == 250.0
        assert companion._timer.isActive()
        assert companion._timer.interval() == 45000

        # Live watch mode resets _live_last_reaction_at on voice playback start too
        companion.live_watch_active = True
        companion._live_last_reaction_at = 120.0
        companion.mark_voice_playback_started(now=320.0)
        assert companion._live_last_reaction_at == 320.0

        # Verify Live2DWindow.on_voice_state_changed wiring
        class _DummyBubble:
            def __init__(self):
                self.holds = []

            def set_voice_hold(self, holding: bool):
                self.holds.append(holding)

        dummy_window = type("_DummyWindow", (), {})()
        dummy_window.speech_bubble = _DummyBubble()
        dummy_window.screen_companion = companion
        dummy_window._companion_voice_speaking = False

        # Loading prompt ("companion:loading") holds bubble but does NOT reset patrol/live cooldown
        prev_live_ts = companion._live_last_reaction_at
        Live2DWindow.on_voice_state_changed(
            dummy_window,
            json.dumps({"active": True, "speaking": True, "source_id": "companion:loading"}),
        )
        assert dummy_window.speech_bubble.holds[-1] is True
        assert companion._voice_busy is False
        assert companion._live_last_reaction_at == prev_live_ts

        # Companion synthesizing (loading=True, speaking=False) marks voice_busy without resetting timer yet
        Live2DWindow.on_voice_state_changed(
            dummy_window,
            json.dumps({"active": True, "speaking": False, "loading": True, "source_id": "companion"}),
        )
        assert companion._voice_busy is True
        assert companion._live_last_reaction_at == prev_live_ts

        # Companion playback actually starts -> resets timer & live-watch cooldown now!
        Live2DWindow.on_voice_state_changed(
            dummy_window,
            json.dumps({"active": True, "speaking": True, "loading": False, "source_id": "companion"}),
        )
        assert companion._live_last_reaction_at > prev_live_ts

        # Playback finishes -> releases voice_busy and bubble hold
        Live2DWindow.on_voice_state_changed(
            dummy_window,
            json.dumps({"active": False, "speaking": False, "loading": False, "source_id": ""}),
        )
        assert companion._voice_busy is False
        assert dummy_window.speech_bubble.holds[-1] is False
    finally:
        companion.stop()


def test_voice_pack_export_and_import_roundtrip(tmp_path: Path):
    from fireflyccw.voice.pack import VOICE_PACK_FILENAME, export_voice_pack, load_voice_pack

    src = tmp_path / "src"
    src.mkdir()
    wav_bytes = _make_wav_bytes(amplitude=0.4)
    (src / "default.wav").write_bytes(wav_bytes)
    (src / "happy.wav").write_bytes(wav_bytes)
    (src / "firefly.ckpt").write_bytes(b"fake-ckpt")
    (src / "firefly.pth").write_bytes(b"fake-pth")

    vs = VoiceSettings(path=tmp_path / "voice-settings.json")
    cfg = vs.save(
        {
            "enabled": True,
            "gptsovits": {
                "gpt_weights_path": str(src / "firefly.ckpt"),
                "sovits_weights_path": str(src / "firefly.pth"),
                "ref_audio_path": str(src / "default.wav"),
                "prompt_text": "默认台词",
                "emotion_refs": {
                    "happy": {"ref_audio_path": str(src / "happy.wav"), "prompt_text": "开心台词"}
                },
            },
        }
    )

    pack_dir = tmp_path / "outer" / "firefly-pack"
    exported = export_voice_pack(cfg, pack_dir, name="流萤测试包", model_version="v4")
    assert exported["has_weights"] is True
    assert exported["emotion_count"] == 1
    assert (pack_dir / VOICE_PACK_FILENAME).is_file()
    assert (pack_dir / "README.txt").is_file()

    # Importing via outer folder handles Windows double-nested unzip cleanly
    loaded = load_voice_pack(tmp_path / "outer")
    assert loaded["summary"]["name"] == "流萤测试包"
    assert loaded["summary"]["emotion_count"] == 1
    gs = loaded["payload"]["gptsovits"]
    assert Path(gs["ref_audio_path"]).is_file()
    assert Path(gs["gpt_weights_path"]).is_file()
    assert Path(gs["emotion_refs"]["happy"]["ref_audio_path"]).is_file()

    # Path traversal outside pack directory is rejected
    bad_manifest = pack_dir / VOICE_PACK_FILENAME
    bad = json.loads(bad_manifest.read_text(encoding="utf-8"))
    bad["default_ref"]["audio"] = "../../outside.wav"
    bad_manifest.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="越界"):
        load_voice_pack(pack_dir)


def test_gptsovits_dir_inspection_and_launch_command(tmp_path: Path):
    from fireflyccw.voice.launcher import build_launch_command, inspect_gptsovits_dir

    # Support nested GPT-SoVITS folder inside unzipped archive
    gs_root = tmp_path / "GPT-SoVITS-v4" / "GPT-SoVITS"
    (gs_root / "runtime").mkdir(parents=True)
    (gs_root / "runtime" / "python.exe").write_bytes(b"")
    (gs_root / "api.py").write_text("# api", encoding="utf-8")

    info = inspect_gptsovits_dir(tmp_path / "GPT-SoVITS-v4")
    assert info["valid"] is True
    assert Path(info["root"]) == gs_root
    assert info["script_kind"] == "v1"

    vs = VoiceSettings(path=tmp_path / "voice-settings.json")
    cfg = vs.save(
        {
            "gptsovits": {
                "base_url": "http://127.0.0.1:9880",
                "device": "cpu",
                "gpt_weights_path": r"D:\m\f.ckpt",
                "sovits_weights_path": r"D:\m\f.pth",
                "ref_audio_path": r"D:\r\default.wav",
                "prompt_text": "你好",
            }
        }
    )
    cmd, device_flag = build_launch_command(info, cfg)
    assert device_flag == "cpu"
    assert "-s" in cmd and r"D:\m\f.pth" in cmd
    assert "-g" in cmd and r"D:\m\f.ckpt" in cmd
    assert "-dr" in cmd and r"D:\r\default.wav" in cmd
    assert "-hp" not in cmd  # half precision only on CUDA


def test_cloud_tts_fish_and_siliconflow_redaction_and_upload(qapp, tmp_path: Path):
    from fireflyccw.voice.cloud import CloudTTSClient

    calls: list[tuple[str, str, dict, object]] = []
    sample_wav = _make_wav_bytes(sample_rate=32000, amplitude=0.45)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tts":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(("fish", str(request.url), dict(request.headers), body))
            return httpx.Response(200, content=sample_wav)
        if request.url.path == "/v1/audio/speech":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(("sf_tts", str(request.url), dict(request.headers), body))
            return httpx.Response(200, content=sample_wav)
        if request.url.path == "/v1/uploads/audio/voice":
            calls.append(("sf_upload", str(request.url), dict(request.headers), len(request.content)))
            return httpx.Response(200, json={"uri": "speech:firefly_voice:abc123:xyz789"})
        return httpx.Response(404)

    settings = VoiceSettings(path=tmp_path / "voice-settings.json")
    snap = settings.save(
        {
            "provider": "cloud_fish",
            "enabled": True,
            "cloud": {
                "fish_audio": {
                    "api_key": "fish-secret-token",
                    "reference_id": "7f92f8afb8ec43bf81429cc1c9199cb1",
                    "model": "s1",
                    "speed": 1.05,
                },
                "siliconflow": {
                    "api_key": "sf-secret-token",
                    "model": "FunAudioLLM/CosyVoice2-0.5B",
                    "voice": "FunAudioLLM/CosyVoice2-0.5B:anna",
                },
            },
        }
    )
    # Secrets must be redacted in snapshot!
    assert "api_key" not in snap["cloud"]["fish_audio"]
    assert "api_key" not in snap["cloud"]["siliconflow"]
    assert snap["cloud"]["fish_audio"]["has_key"] is True
    assert snap["cloud"]["siliconflow"]["has_key"] is True
    assert snap["configured"] is True

    player = _FakePlayer()
    cloud_client = CloudTTSClient(transport=httpx.MockTransport(handler))
    controller = VoiceController(settings=settings, cloud_client=cloud_client, player=player)
    bridge = VoiceBridge(controller)
    try:
        # Fish Audio synthesis via VoiceController
        assert controller.speak("你好呀，云端 Fish Audio 测试。", source_id="m1")
        _wait_until(lambda: len(player.enqueued) == 1)
        assert calls[0][0] == "fish"
        assert calls[0][2]["authorization"] == "Bearer fish-secret-token"
        assert calls[0][2]["model"] == "s1"
        assert calls[0][3]["reference_id"] == "7f92f8afb8ec43bf81429cc1c9199cb1"

        # Switch to SiliconFlow and synthesize
        settings.save({"provider": "cloud_siliconflow"})
        assert controller.speak("硅基流动测试。", source_id="m2")
        _wait_until(lambda: len(player.enqueued) == 2)
        assert calls[1][0] == "sf_tts"
        assert calls[1][2]["authorization"] == "Bearer sf-secret-token"
        assert calls[1][3]["voice"] == "FunAudioLLM/CosyVoice2-0.5B:anna"

        # SiliconFlow one-click reference upload auto-saves returned URI
        ref_wav = tmp_path / "ref.wav"
        ref_wav.write_bytes(sample_wav)
        upload_events: list[dict] = []
        bridge.voiceUploadCompleted.connect(lambda raw: upload_events.append(json.loads(raw)))
        res = json.loads(
            bridge.uploadSiliconflowVoice(
                json.dumps({"audio_path": str(ref_wav), "prompt_text": "你好呀", "custom_name": "firefly_voice"})
            )
        )
        assert res["ok"] is True
        _wait_until(lambda: len(upload_events) == 1)
        assert upload_events[0]["ok"] is True
        assert upload_events[0]["uri"] == "speech:firefly_voice:abc123:xyz789"
        assert settings.data["cloud"]["siliconflow"]["voice"] == "speech:firefly_voice:abc123:xyz789"

        # Clear key removes stored secret
        cleared = settings.save({"cloud": {"fish_audio": {"clear_key": True}}})
        assert cleared["cloud"]["fish_audio"]["has_key"] is False
        assert settings.data["cloud"]["fish_audio"]["api_key"] == ""
    finally:
        controller.shutdown()


def test_conversation_window_registers_voice_bridge(qapp, tmp_path: Path):
    from fireflyccw.conversation.window import ConversationWindow

    win = ConversationWindow(root=tmp_path)
    try:
        assert hasattr(win, "voice_controller")
        assert hasattr(win, "voice")
        assert win.bridge.voice_controller is win.voice_controller
        assert "voice" in win.channel.registeredObjects()
    finally:
        win.shutdown()
        win.close()
