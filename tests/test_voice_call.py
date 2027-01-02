"""Unit and integration tests for real-time voice call engine, VAD, WS server, and Call UI."""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import struct
import threading
import time
from unittest.mock import Mock
import urllib.error
import urllib.request
import wave

import numpy as np
import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from fireflyccw.browser import video_audio
from fireflyccw.voice.call import (
    SAMPLE_RATE,
    LocalMicCapture,
    StreamingVoiceDetector,
    VoiceCallController,
    VoiceCallServer,
    pack_audio_frame,
    transcribe_utterance,
    wav_audio_to_bytes,
)
from fireflyccw.voice.call_window import VoiceCallWindow
from fireflyccw.voice.gptsovits import WavAudio
from fireflyccw.voice.player import VoiceController
from fireflyccw.voice.settings import VoiceSettings


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


def _tone(seconds: float, freq: float = 700.0, amp: float = 0.25) -> np.ndarray:
    t = np.arange(int(SAMPLE_RATE * seconds), dtype=np.float32) / SAMPLE_RATE
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32)


def _to_pcm16(samples: np.ndarray) -> bytes:
    return np.clip(samples * 32768.0, -32768, 32767).astype("<i2").tobytes()


def test_streaming_vad_hands_free_endpoints_and_preserves_preroll():
    vad = StreamingVoiceDetector(use_silero=False)
    events = []
    # 0.4s silence -> 0.8s speech -> 0.8s silence
    stream = np.concatenate([_silence(0.4), _tone(0.8, 800.0, 0.22), _silence(0.8)])
    for i in range(0, len(stream), 512):
        events.extend(vad.feed(stream[i:i + 512], ai_speaking=False, mode="hands_free"))
    kinds = [e[0] for e in events]
    assert "speech_start" in kinds
    assert "speech_end" in kinds
    end_audio = next(e[1] for e in events if e[0] == "speech_end")
    # Pre-roll + speech + trailing silence should exceed the raw 0.8s speech tone
    assert len(end_audio) > int(SAMPLE_RATE * 0.9)


def test_streaming_vad_barge_in_debounces_short_burst_and_triggers_sustained_voice():
    vad = StreamingVoiceDetector(use_silero=False)
    short_burst = np.concatenate([_tone(0.09, 900.0, 0.35), _silence(0.3)])
    ev_short = vad.feed(short_burst, ai_speaking=True, mode="hands_free")
    assert not any(e[0] == "speech_start" for e in ev_short)

    sustained = _tone(0.32, 900.0, 0.35)
    ev_sustained = vad.feed(sustained, ai_speaking=True, mode="hands_free")
    assert any(e[0] == "speech_start" for e in ev_sustained)


def test_streaming_vad_push_to_talk_accumulates_and_flushes():
    vad = StreamingVoiceDetector(use_silero=False)
    ev_start = vad.set_ptt(True)
    assert ev_start == [("speech_start",)]
    assert vad.feed(_tone(0.5, 650.0, 0.2), mode="ptt") == []
    ev_end = vad.set_ptt(False)
    assert len(ev_end) == 1 and ev_end[0][0] == "speech_end"
    assert len(ev_end[0][1]) == int(SAMPLE_RATE * 0.5)


def test_streaming_vad_accepts_soft_male_voice_and_respects_barge_in_toggle():
    vad = StreamingVoiceDetector(use_silero=False)
    t = np.arange(int(SAMPLE_RATE * 0.7), dtype=np.float32) / SAMPLE_RATE
    # 140 Hz male fundamental + 280 Hz harmonic at modest volume (RMS ~ 0.012)
    male = (0.014 * np.sin(2 * np.pi * 140 * t) + 0.008 * np.sin(2 * np.pi * 280 * t)).astype(np.float32)
    stream = np.concatenate([_silence(0.3), male, _silence(0.8)])
    events = vad.feed(stream, ai_speaking=False, mode="hands_free")
    kinds = [e[0] for e in events]
    assert "speech_start" in kinds and "speech_end" in kinds

    # When allow_barge_in=False during ai_speaking, loud speaker echo is ignored
    vad2 = StreamingVoiceDetector(use_silero=False)
    assert vad2.feed(_tone(0.5, 800.0, 0.35), ai_speaking=True, mode="hands_free", allow_barge_in=False) == []


def test_local_mic_capture_resamples_48khz_stereo_to_16khz_mono(qapp):
    mic = LocalMicCapture()
    mic._src_rate = 48000
    mic._src_channels = 2
    mic._src_format = "int16"
    # 48000 stereo frames = 1.0 s -> should resample to 16000 mono samples
    left = (np.ones(48000, dtype=np.float32) * 0.5)
    right = (np.ones(48000, dtype=np.float32) * 0.3)
    interleaved = np.empty(96000, dtype=np.float32)
    interleaved[0::2] = left
    interleaved[1::2] = right
    raw = np.clip(interleaved * 32768.0, -32768, 32767).astype("<i2").tobytes()
    out = mic._decode_raw(raw)
    assert len(out) == 16000
    assert float(np.mean(out)) == pytest.approx(0.4, abs=0.01)


def test_wav_audio_serialization_and_frame_packing():
    pcm = _to_pcm16(_tone(0.25))
    audio = WavAudio(pcm=pcm, sample_rate=16000, channels=1, sample_width=2)
    wav_bytes = wav_audio_to_bytes(audio)
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        assert w.getframerate() == 16000
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.readframes(w.getnframes()) == pcm
    frame = pack_audio_frame(7, 3, wav_bytes)
    gen, seq = struct.unpack("<II", frame[:8])
    assert (gen, seq) == (7, 3)
    assert frame[8:] == wav_bytes


def test_voice_call_server_token_auth_http_and_websocket():
    got_pcm = []
    got_events = []
    connected = threading.Event()
    server = VoiceCallServer(
        on_pcm=got_pcm.append,
        on_event=got_events.append,
        on_connected=connected.set,
    )
    url = server.start()
    try:
        # Missing/bad token must be rejected with 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"http://127.0.0.1:{server.port}/call?token=wrong", timeout=3)
        assert exc.value.code == 403

        # Valid token serves HTML with tokenized CSS/JS links
        with urllib.request.urlopen(url, timeout=3) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert f'/call.css?token={server.token}' in html
            assert f'/call.js?token={server.token}' in html

        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/call.js?token={server.token}", timeout=3) as resp:
            assert resp.status == 200
            js_body = resp.read()
            assert b"enqueueAudioFrame" in js_body and b"mic_level" in js_body

        # WebSocket round-trip (JSON + binary PCM + binary WAV)
        async def ws_client():
            import websockets

            ws_url = f"ws://127.0.0.1:{server.port}/ws?token={server.token}"
            async with websockets.connect(ws_url) as ws:
                assert connected.wait(timeout=2)
                await ws.send(json.dumps({"type": "set_mode", "mode": "ptt"}))
                await ws.send(b"\x01\x02\x03\x04")
                server.send_json({"type": "state", "state": "listening"})
                text_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
                assert text_msg == {"type": "state", "state": "listening"}
                server.send_audio(4, 1, b"RIFFfake")
                bin_msg = await asyncio.wait_for(ws.recv(), timeout=3)
                assert bin_msg[:8] == struct.pack("<II", 4, 1)
                assert bin_msg[8:] == b"RIFFfake"

        asyncio.run(ws_client())
        assert got_pcm == [b"\x01\x02\x03\x04"]
        assert got_events == [{"type": "set_mode", "mode": "ptt"}]
    finally:
        server.stop()


def test_voice_controller_external_sink_and_forced_stream(qapp, tmp_path):
    settings = VoiceSettings(path=tmp_path / "voice-settings.json", environ={})
    # Configure cloud_fish with a fake key so provider is considered configured, but keep enabled=False
    settings.save({
        "enabled": False,
        "auto_play_chat": False,
        "provider": "cloud_fish",
        "cloud": {"fish_audio": {"api_key": "test-key", "model": "s1"}},
    })
    vc = VoiceController(settings=settings)
    try:
        sink_calls = []
        stop_calls = []
        lip_levels = []
        vc.set_external_sink(
            lambda gen, sid, audio: sink_calls.append((gen, sid, audio)),
            lambda gen: stop_calls.append(gen),
        )
        vc.lipSyncLevelChanged.connect(lip_levels.append)

        # Normal stream respects enabled=False; forced call stream starts!
        assert vc.begin_chat_stream("turn:1:1", user_text="hi", force=False) is False
        assert vc.begin_chat_stream("turn:1:2", user_text="hi", force=True) is True

        sample = WavAudio(pcm=b"\x00\x00" * 160, sample_rate=16000, channels=1, sample_width=2)
        vc._pending_synth = 1
        vc._on_chunk_ready(vc._generation, "turn:1:2", sample, False, "default")
        assert len(sink_calls) == 1
        assert sink_calls[0][1] == "turn:1:2"

        vc.emit_external_lip_sync(0.75)
        assert lip_levels and lip_levels[-1] == pytest.approx(0.75)

        vc.stop()
        assert stop_calls
    finally:
        vc.shutdown()


def test_voice_call_controller_and_window_lifecycle(qapp, tmp_path):
    settings = VoiceSettings(path=tmp_path / "voice-settings.json", environ={})
    vc = VoiceController(settings=settings)
    bridge = Mock()
    bridge.send_voice_call_turn = Mock(return_value=(True, "", "conv1", 10))
    bridge.cancel_voice_call_turn = Mock()
    ctrl = VoiceCallController(bridge, vc)
    win = VoiceCallWindow(ctrl)
    try:
        active_events = []
        ctrl.activeChanged.connect(active_events.append)

        url = ctrl.start_call()
        assert ctrl.active is True
        assert url.startswith("http://127.0.0.1:")
        assert active_events == [True]
        assert vc._external_sink is not None

        # _CallPage rejects unrelated external origins and accepts local call origin
        assert win.page.acceptNavigationRequest(QUrl(url), None, True) is True
        assert win.page.acceptNavigationRequest(QUrl("https://example.com/"), None, True) is False

        # Simulate ASR completed -> submits to bridge -> streams reply -> interrupt cancels cleanly
        gen = ctrl._call_generation
        ctrl._handle_asr_done(gen, "流萤在吗", 180)
        bridge.send_voice_call_turn.assert_called_once_with("流萤在吗")
        ctrl.on_assistant_stream("conv1", 10, "我在呀")
        ctrl.interrupt()
        bridge.cancel_voice_call_turn.assert_called_once()
        assert ctrl._call_generation == gen + 1

        win.end_and_close()
        assert ctrl.active is False
        assert vc._external_sink is None
        assert active_events == [True, False]
    finally:
        ctrl.end_call()
        win.deleteLater()
        vc.shutdown()


def test_voice_controller_warmup_for_call_with_gptsovits_dir(qapp, tmp_path):
    settings = VoiceSettings(path=tmp_path / "voice-settings.json", environ={})
    settings.save({
        "enabled": False,
        "provider": "local_gptsovits",
        "gptsovits": {
            "gptsovits_dir": str(tmp_path / "gptsovits"),
            "base_url": "http://127.0.0.1:9880",
        },
    })
    vc = VoiceController(settings=settings)
    try:
        started_calls = []

        def fake_start(cfg, *, on_ready=None):
            started_calls.append(cfg)
            if callable(on_ready):
                on_ready(True, "ready")
            return {"ok": True, "status": {"state": "running"}, "message": "ready"}

        vc.launcher.start = fake_start
        vc.client.apply_weights = Mock(return_value=[])
        assert hasattr(vc.launcher, "is_running")
        vc.warmup_for_call()
        assert len(started_calls) == 1
        deadline = time.monotonic() + 2.0
        while not vc.client.apply_weights.called and time.monotonic() < deadline:
            time.sleep(0.02)
        vc.client.apply_weights.assert_called_once()
    finally:
        vc.shutdown()


@pytest.mark.skipif(not video_audio.available(), reason="SenseVoice model not installed locally")
def test_transcribe_utterance_with_local_sensevoice():
    zh_wav = Path(os.environ.get("LOCALAPPDATA", "")) / "FireFlyCCW" / "asr" / "test_wavs" / "zh.wav"
    if not zh_wav.is_file():
        pytest.skip("zh.wav sample not present")
    with wave.open(str(zh_wav), "rb") as w:
        raw = w.readframes(w.getnframes())
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    text, ms = transcribe_utterance(samples)
    assert "9点" in text or "早上" in text
    assert ms >= 0
