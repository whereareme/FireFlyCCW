"""Pipelined speech synthesis and QtMultimedia playback with Live2D lip sync."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import tempfile
import threading
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices

from fireflyccw.live2d.model import _match_chat_mood
from fireflyccw.voice.cloud import CloudTTSClient, CloudTTSError
from fireflyccw.voice.gptsovits import GPTSoVITSClient, GPTSoVITSError, WavAudio, compute_rms_level, parse_wav_pcm
from fireflyccw.voice.launcher import GPTSoVITSProcessManager, inspect_gptsovits_dir
from fireflyccw.voice.local import LocalTTS, model_key
from fireflyccw.voice.pack import load_voice_pack
from fireflyccw.voice.sanitizer import SentenceStreamSplitter, sanitize_for_tts, split_sentences
from fireflyccw.voice.settings import DEFAULT_TEST_TEXT, VoiceSettings, resolve_emotion_reference, selected_model, uses_reference

logger = logging.getLogger(__name__)

_VOICE_LABELS = {
    "local_model": "本地模型",
    "cloud_fish": "Fish Audio",
    "cloud_siliconflow": "硅基流动",
}


_PLAYFUL_SHY_CUES = (
    "脸红",
    "害羞",
    "犯规",
    "可不许笑",
    "不许笑",
    "别笑话",
    "别笑我",
    "逗够",
    "不好意思",
    "小声",
    "[[sticker:shy]]",
    "[[sticker:mg_shy]]",
)


def infer_voice_mood(user_text: str, assistant_text: str) -> str:
    """Infer an explicit emotion for TTS, returning '' (default gentle voice) for neutral replies."""
    text = assistant_text or ""
    if any(cue in text for cue in _PLAYFUL_SHY_CUES):
        return "shy"
    cleaned_assistant = text.replace("不许笑", "").replace("可不许笑", "")
    return _match_chat_mood(cleaned_assistant) or _match_chat_mood(user_text) or ""


@dataclass
class _SynthJob:
    generation: int
    source_id: str
    text: str
    mood: str
    config: dict[str, Any]
    cancel_event: threading.Event
    is_test: bool = False
    is_first: bool = False


class VoiceAudioCache:
    """Bounded local WAV cache for instant replay of fixed phrases and repeated sentences."""

    MAX_FILES = 200

    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)
        self._lock = threading.Lock()

    @staticmethod
    def cache_key(text: str, config: dict[str, Any], *, mood: str = "") -> str:
        provider = str(config.get("provider") or "local_gptsovits") if isinstance(config, dict) else "local_gptsovits"
        if provider == "cloud_fish":
            fish = config.get("cloud", {}).get("fish_audio", {})
            key_obj: dict[str, Any] = {
                "provider": provider,
                "text": text,
                "base_url": str(fish.get("base_url") or ""),
                "reference_id": str(fish.get("reference_id") or ""),
                "model": str(fish.get("model") or "s1"),
                "speed": round(float(fish.get("speed") or 1.0), 3),
            }
        elif provider == "local_model":
            model = selected_model(config)
            key_obj = {"provider": provider, "text": text, "model": model_key(model),
                       "speed": model["speed"], "sid": model["sid"]}
            if model["kind"] == "python":
                key_obj["mood"] = mood
                if model.get("engine") == "qwen3-base":
                    key_obj["language_policy"] = "script-v1"
        elif provider == "cloud_siliconflow":
            sf = config["cloud"]["siliconflow"]
            key_obj = {
                "provider": provider,
                "text": text,
                "base_url": str(sf.get("base_url") or ""),
                "model": str(sf.get("model") or ""),
                "voice": str(sf.get("voice") or ""),
                "speed": round(float(sf.get("speed") or 1.0), 3),
                "response_format": str(sf.get("response_format") or "wav"),
            }
        else:
            from fireflyccw.voice.gptsovits import resolve_gptsovits_split_method, resolve_gptsovits_text_lang

            gs = config.get("gptsovits", {}) if isinstance(config, dict) else {}
            ref = resolve_emotion_reference(config, mood=mood)
            key_obj = {
                "text": text,
                "provider": provider,
                "base_url": gs.get("base_url"),
                "weights": [gs.get("gpt_weights_path"), gs.get("sovits_weights_path")],
                "ref_audio_path": ref["ref_audio_path"],
                "prompt_text": ref["prompt_text"],
                "prompt_lang": ref["prompt_lang"],
                "text_lang": resolve_gptsovits_text_lang(text, gs.get("text_lang", "zh")),
                "text_split_method": resolve_gptsovits_split_method(text, gs.get("text_split_method") or "cut5"),
                "speed_factor": round(float(gs.get("speed_factor") or 1.0), 3),
                "top_k": int(gs.get("top_k") or 15),
                "top_p": round(float(gs.get("top_p") or 1.0), 3),
                "temperature": round(float(gs.get("temperature") or 1.0), 3),
            }
        if uses_reference(config):
            key_obj["reference"] = resolve_emotion_reference(config, mood=mood)
        raw = json.dumps(key_obj, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def get(self, text: str, config: dict[str, Any], *, mood: str = "") -> WavAudio | None:
        key = self.cache_key(text, config, mood=mood)
        path = self.cache_dir / f"{key}.wav"
        if not path.is_file():
            return None
        try:
            audio = parse_wav_pcm(path.read_bytes())
            try:
                os.utime(path, None)
            except OSError:
                pass
            return audio
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None

    def put(self, text: str, config: dict[str, Any], audio: WavAudio, *, mood: str = "") -> Path | None:
        if not audio.pcm:
            return None
        key = self.cache_key(text, config, mood=mood)
        with self._lock:
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                target = self.cache_dir / f"{key}.wav"
                fd, tmp_name = tempfile.mkstemp(prefix=".voice-", suffix=".wav", dir=self.cache_dir)
                os.close(fd)
                tmp_path = Path(tmp_name)
                try:
                    with wave.open(str(tmp_path), "wb") as wf:
                        wf.setnchannels(audio.channels)
                        wf.setsampwidth(audio.sample_width)
                        wf.setframerate(audio.sample_rate)
                        wf.writeframes(audio.pcm)
                    os.replace(tmp_path, target)
                finally:
                    tmp_path.unlink(missing_ok=True)
                self._prune()
                return target
            except OSError:
                logger.debug("Voice cache write skipped", exc_info=True)
                return None

    def _prune(self) -> None:
        try:
            files = sorted(self.cache_dir.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
            for stale in files[self.MAX_FILES:]:
                stale.unlink(missing_ok=True)
        except OSError:
            pass


class QtAudioPlayer(QObject):
    """Plays queued int16 PCM WavAudio items via pull-mode QBuffer while driving Live2D lip sync."""

    lipSyncLevelChanged = Signal(float)
    playbackIdle = Signal()
    playbackError = Signal(str)

    _TICK_MS = 33  # ~30 FPS, aligned with Live2D renderer maxFPS=30

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._queue: deque[tuple[int, WavAudio]] = deque()
        self._current_gen: int = 0
        self._current_audio: WavAudio | None = None
        self._current_duration_us: int = 0
        self._sink: QAudioSink | None = None
        self._buffer: QBuffer | None = None
        self._byte_array: QByteArray | None = None
        self._volume: float = 0.85
        self._lip_sync_enabled: bool = True
        self._lip_sync_gain: float = 1.35
        self._last_level: float = 0.0
        self._active: bool = False

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._on_tick)

    def configure(self, *, volume: float, lip_sync_enabled: bool, lip_sync_gain: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))
        self._lip_sync_enabled = bool(lip_sync_enabled)
        self._lip_sync_gain = max(0.2, min(3.0, float(lip_sync_gain)))
        if self._sink is not None:
            try:
                self._sink.setVolume(self._volume)
            except RuntimeError:
                pass
        if not self._lip_sync_enabled and self._last_level > 0.0:
            self._emit_level(0.0)

    def is_playing(self) -> bool:
        return self._active

    def enqueue(self, generation: int, audio: WavAudio) -> None:
        if not audio.pcm:
            return
        self._queue.append((generation, audio))
        self._active = True
        if self._current_audio is None:
            self._start_next()

    def stop(self) -> None:
        self._timer.stop()
        self._queue.clear()
        self._current_audio = None
        self._current_duration_us = 0
        self._active = False
        self._teardown_sink()
        self._emit_level(0.0)

    def _emit_level(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        if abs(clamped - self._last_level) > 0.002 or (clamped == 0.0 and self._last_level != 0.0):
            self._last_level = clamped
            self.lipSyncLevelChanged.emit(clamped)

    def _teardown_sink(self) -> None:
        sink = self._sink
        self._sink = None
        if sink is not None:
            try:
                sink.stateChanged.disconnect(self._on_sink_state_changed)
            except (RuntimeError, TypeError):
                pass
            try:
                sink.stop()
            except RuntimeError:
                pass
            sink.deleteLater()

        buf = self._buffer
        self._buffer = None
        self._byte_array = None
        if buf is not None:
            try:
                buf.close()
            except RuntimeError:
                pass
            buf.deleteLater()

    def _start_next(self) -> None:
        self._teardown_sink()
        if not self._queue:
            self._timer.stop()
            self._current_audio = None
            self._current_duration_us = 0
            self._active = False
            self._emit_level(0.0)
            self.playbackIdle.emit()
            return

        self._current_gen, audio = self._queue.popleft()
        self._current_audio = audio

        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            logger.warning("No default audio output device available; skipping audio sink playback")
            self._queue.clear()
            self._current_audio = None
            self._current_duration_us = 0
            self._active = False
            self._timer.stop()
            self._emit_level(0.0)
            self.playbackIdle.emit()
            return

        fmt = QAudioFormat()
        fmt.setSampleRate(audio.sample_rate)
        fmt.setChannelCount(audio.channels)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)

        frame_bytes = max(2, audio.channels * audio.sample_width)
        bytes_per_sec = audio.sample_rate * frame_bytes
        self._current_duration_us = int((len(audio.pcm) / float(bytes_per_sec)) * 1_000_000)

        sink = QAudioSink(device, fmt, self)
        sink.setBufferSize(max(16384, int(bytes_per_sec * 0.5)))
        sink.setVolume(self._volume)
        sink.stateChanged.connect(self._on_sink_state_changed)

        byte_array = QByteArray(audio.pcm)
        buf = QBuffer(self)
        buf.setData(byte_array)
        if not buf.open(QIODevice.OpenModeFlag.ReadOnly):
            sink.deleteLater()
            buf.deleteLater()
            self.playbackError.emit("无法初始化音频播放缓冲区。")
            self._start_next()
            return

        self._sink = sink
        self._buffer = buf
        self._byte_array = byte_array
        sink.start(buf)
        if not self._timer.isActive():
            self._timer.start()

    @Slot(QAudio.State)
    def _on_sink_state_changed(self, state: QAudio.State) -> None:
        if self._sink is None or not self._active:
            return
        if state == QAudio.State.IdleState:
            # Current QBuffer finished draining cleanly through hardware output.
            self._start_next()

    def _on_tick(self) -> None:
        audio = self._current_audio
        sink = self._sink
        if audio is None or sink is None:
            self._start_next()
            return

        if sink.state() in (QAudio.State.IdleState, QAudio.State.StoppedState):
            self._start_next()
            return

        frame_bytes = max(2, audio.channels * audio.sample_width)
        elapsed_us = max(0, int(sink.processedUSecs()))
        byte_pos = int((elapsed_us / 1_000_000.0) * audio.sample_rate) * frame_bytes
        if byte_pos >= len(audio.pcm):
            if self._buffer is not None and self._buffer.atEnd() and elapsed_us >= self._current_duration_us + 80_000:
                self._start_next()
            else:
                self._emit_level(0.0)
            return

        if self._lip_sync_enabled:
            window_bytes = max(frame_bytes, int(audio.sample_rate * 0.04) * frame_bytes)
            slice_pcm = audio.pcm[byte_pos:byte_pos + window_bytes]
            level = compute_rms_level(slice_pcm, sample_width=audio.sample_width, gain=self._lip_sync_gain)
            self._emit_level(level)
        else:
            self._emit_level(0.0)


class VoiceController(QObject):
    """Coordinates streaming sentence splitting, synthesis, and Live2D lip-synced playback."""

    lipSyncLevelChanged = Signal(float)
    stateChanged = Signal(str)
    settingsChanged = Signal(str)
    engineStatusChanged = Signal(str)
    testCompleted = Signal(str)
    weightsCompleted = Signal(str)
    voiceUploadCompleted = Signal(str)
    previewProgress = Signal(str)

    _chunkReady = Signal(int, str, object, bool, str)
    _synthFailed = Signal(int, str, str, bool)
    _weightsFinished = Signal(bool, str)
    _uploadFinished = Signal(bool, str, str)
    _deferredTestReady = Signal(bool, str, object, str, str)

    def __init__(
        self,
        *,
        settings: VoiceSettings | None = None,
        client: GPTSoVITSClient | None = None,
        cloud_client: CloudTTSClient | None = None,
        player: QtAudioPlayer | None = None,
        cache: VoiceAudioCache | None = None,
        launcher: GPTSoVITSProcessManager | None = None,
        parent: QObject | None = None,
    ):
        super().__init__(parent)
        self.settings = settings or VoiceSettings()
        self.client = client or GPTSoVITSClient()
        self.cloud_client = cloud_client or CloudTTSClient()
        self.player = player or QtAudioPlayer(self)
        self.cache = cache or VoiceAudioCache(self.settings.path.parent / "voice-cache")
        self.launcher = launcher or GPTSoVITSProcessManager(
            log_dir=self.settings.path.parent / "logs",
            parent=self,
        )

        self._generation = 0
        self._cancel_event = threading.Event()
        self._active_source_id = ""
        self._pending_synth = 0
        self._stream_active = False
        self._stream_source_id = ""
        self._stream_force = False
        self._cancelled_stream_id = ""
        self._stream_user_text = ""
        self._stream_splitter = SentenceStreamSplitter()
        self._ready_callbacks: dict[int, Callable[[], None]] = {}
        self._external_sink: Callable[[int, str, WavAudio], None] | None = None
        self._external_stop: Callable[[int], None] | None = None
        self._last_error = ""
        self._shutdown = False

        self._job_queue: queue.Queue[_SynthJob | None] = queue.Queue()
        self._worker = threading.Thread(target=self._worker_loop, name="firefly-voice-tts", daemon=True)
        self._worker.start()

        self._chunkReady.connect(self._on_chunk_ready)
        self._synthFailed.connect(self._on_synth_failed)
        self._weightsFinished.connect(self._on_weights_finished)
        self._uploadFinished.connect(self._on_upload_finished)
        self._deferredTestReady.connect(self._on_deferred_test_ready)
        self.launcher.statusChanged.connect(self.engineStatusChanged)
        self.player.lipSyncLevelChanged.connect(self.lipSyncLevelChanged)
        self.player.playbackIdle.connect(self._on_playback_idle)
        self.player.playbackError.connect(self._on_playback_error)

        self._apply_player_settings()

    def _apply_player_settings(self, config: dict[str, Any] | None = None) -> None:
        cfg = config or self.settings.effective_config()
        self.player.configure(
            volume=float(cfg.get("volume", 0.85)),
            lip_sync_enabled=bool(cfg.get("lip_sync_enabled", True)),
            lip_sync_gain=float(cfg.get("lip_sync_gain", 1.35)),
        )

    def is_enabled(self) -> bool:
        return bool(self.settings.data.get("enabled", False))

    def snapshot(self) -> dict[str, Any]:
        return self._with_playback(self.settings.snapshot())

    def _with_playback(self, snap: dict[str, Any]) -> dict[str, Any]:
        snap["playback"] = self.playback_state()
        if snap["provider"] == "local_gptsovits":
            snap["engine"] = self.launcher.status(snap)
            snap["gptsovits_dir_info"] = inspect_gptsovits_dir(snap["gptsovits"].get("gptsovits_dir", ""))
        return snap

    def maybe_auto_start_engine(self) -> None:
        if self._shutdown:
            return
        cfg = self.settings.effective_config()
        if str(cfg.get("provider") or "local_gptsovits") != "local_gptsovits":
            return
        gs = cfg.get("gptsovits", {})
        if cfg.get("enabled") and gs.get("auto_start_server") and gs.get("gptsovits_dir"):
            self.launcher.start(cfg)

    def warmup_for_call(self) -> None:
        """Start local GPT-SoVITS (even if chat auto-play is disabled) and pre-load weights in background."""
        if self._shutdown:
            return
        cfg = self.settings.effective_config()
        if str(cfg.get("provider") or "local_gptsovits") != "local_gptsovits":
            return

        def _spawn_prewarm(ok: bool = True, _msg: str = "") -> None:
            if not ok or self._shutdown:
                return

            def _prewarm():
                try:
                    self.client.apply_weights(cfg, force=False)
                except Exception as exc:
                    logger.debug("Voice call prewarm skipped: %s", exc)

            threading.Thread(target=_prewarm, name="firefly-voice-call-warmup", daemon=True).start()

        gs = cfg.get("gptsovits", {})
        if gs.get("gptsovits_dir"):
            self.launcher.start(cfg, on_ready=_spawn_prewarm)
        else:
            _spawn_prewarm(True)

    def import_voice_pack(self, folder_or_manifest: str) -> dict[str, Any]:
        data = self.settings.data
        model = selected_model(data) if data["provider"].startswith("local_") else None
        loaded = load_voice_pack(folder_or_manifest, model=model)
        if model:
            packs = data["voice_packs"].copy()
            voice = loaded["voice"]
            key = next((k for k, pack in packs.items() if pack.get("pack_dir") == voice["pack_dir"]), None)
            key = key or uuid4().hex
            packs[key] = voice
            snap = self.save_settings({"voice_packs": packs, "voice_pack_id": key}, allow_registry=True)
        else:
            snap = self.save_settings(loaded["payload"])
        summary = loaded["summary"]
        emo_text = f"（含 {summary['emotion_count']} 组情绪参考音）" if summary["emotion_count"] else ""
        return {
            "ok": True,
            "summary": summary,
            "settings": snap,
            "message": f"已导入语音包「{summary['name']}」{emo_text}。",
        }

    def start_engine(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = self.settings.effective_config(overrides)
        return self.launcher.start(cfg)

    def stop_engine(self) -> dict[str, Any]:
        self.stop()
        return self.launcher.stop()

    @staticmethod
    def _missing_config_error(config: dict[str, Any], *, mood: str = "") -> str:
        provider = str(config.get("provider") or "local_gptsovits")
        if uses_reference(config):
            ref = resolve_emotion_reference(config, mood=mood)
            if not Path(ref["ref_audio_path"]).is_file() or not ref["prompt_text"]:
                return "请选择包含参考音的语音包，或选择可用的参考音频并填写对应台词。"
            if provider == "local_model" and selected_model(config).get("kind") == "zipvoice" and not ref["ref_audio_path"].lower().endswith(".wav"):
                return "ZipVoice 需要 WAV 参考音，请选择流萤的 WAV 干声。"
        if provider == "local_model":
            model = selected_model(config)
            if not model:
                return "请先添加模型整合包。"
            if not Path(model["path"]).exists():
                return "找不到本地模型，请重新添加整合包。"
            return ""
        if provider == "cloud_fish":
            fish = config.get("cloud", {}).get("fish_audio", {})
            if not str(fish.get("api_key") or "").strip():
                return "请先在「设置 → 语音合成 → Fish Audio」中填写 API Key。"
            return ""
        if provider == "cloud_siliconflow":
            sf = config.get("cloud", {}).get("siliconflow", {})
            if not str(sf.get("api_key") or "").strip():
                return "请先在「设置 → 语音合成 → 硅基流动」中填写 API Key。"
            if not sf.get("use_reference") and not str(sf.get("voice") or "").strip():
                return "请先填写硅基流动音色 ID 或上传参考音频生成音色 URI。"
            return ""
        if not resolve_emotion_reference(config, mood=mood).get("ref_audio_path"):
            return "请先导入语音包（或填写默认参考音频路径）。"
        return ""

    def start_and_test(self, overrides: dict[str, Any] | None = None, *, text: str = "", mood: str = "") -> dict[str, Any]:
        try:
            cfg = self.settings.effective_config(overrides)
        except ValueError as exc:
            msg = str(exc)
            self.testCompleted.emit(json.dumps({"ok": False, "message": msg}, ensure_ascii=False))
            return {"ok": False, "message": msg}

        missing = self._missing_config_error(cfg, mood=mood)
        if missing:
            self.testCompleted.emit(json.dumps({"ok": False, "message": missing}, ensure_ascii=False))
            return {"ok": False, "message": missing}

        provider = str(cfg.get("provider") or "local_gptsovits")
        if provider != "local_gptsovits":
            return self.test_speak(overrides, text=text, mood=mood)

        eng = self.launcher.status(cfg)
        if eng["state"] in {"running", "external"}:
            return self.test_speak(overrides, text=text, mood=mood)

        if not cfg["gptsovits"].get("gptsovits_dir"):
            msg = "未检测到运行中的本地语音服务，请先选择 GPT-SoVITS 整合包目录。"
            self.testCompleted.emit(json.dumps({"ok": False, "message": msg}, ensure_ascii=False))
            return {"ok": False, "message": msg}

        def _after_start(ok: bool, message: str):
            if self.settings.data["provider"] == "local_gptsovits":
                self._deferredTestReady.emit(ok, message, overrides, text, mood)

        return self.launcher.start(cfg, on_ready=_after_start)

    def upload_siliconflow_voice_async(
        self,
        overrides: dict[str, Any] | None,
        *,
        audio_path: str,
        prompt_text: str,
        custom_name: str = "firefly_voice",
    ) -> dict[str, Any]:
        try:
            cfg = self.settings.effective_config(overrides)
        except ValueError as exc:
            msg = str(exc)
            self.voiceUploadCompleted.emit(json.dumps({"ok": False, "message": msg}, ensure_ascii=False))
            return {"ok": False, "message": msg}

        def run():
            try:
                uri = self.cloud_client.upload_siliconflow_voice(
                    cfg,
                    audio_path=audio_path,
                    prompt_text=prompt_text,
                    custom_name=custom_name,
                )
                self._uploadFinished.emit(True, uri, "上传成功，已自动填入专属音色 URI 并保存。")
            except CloudTTSError as exc:
                self._uploadFinished.emit(False, "", str(exc))
            except Exception as exc:
                logger.exception("Unexpected error uploading SiliconFlow voice")
                self._uploadFinished.emit(False, "", f"上传参考音频失败：{exc}")

        threading.Thread(target=run, name="firefly-voice-upload", daemon=True).start()
        return {"ok": True, "message": "正在上传参考音频到硅基流动生成专属音色 URI…"}

    @Slot(bool, str, str)
    def _on_upload_finished(self, ok: bool, uri: str, message: str) -> None:
        if self._shutdown:
            return
        payload: dict[str, Any] = {"ok": ok, "uri": uri, "message": message}
        if ok and uri:
            try:
                snap = self.save_settings({"cloud": {"siliconflow": {"voice": uri, "use_reference": False}}})
                payload["settings"] = snap
            except ValueError as exc:
                payload = {"ok": False, "uri": uri, "message": f"音色 URI 已生成但保存失败：{exc}"}
        self.voiceUploadCompleted.emit(json.dumps(payload, ensure_ascii=False))

    @Slot(bool, str, object, str, str)
    def _on_deferred_test_ready(self, ok: bool, message: str, overrides: object, text: str, mood: str) -> None:
        if self._shutdown:
            return
        if not ok:
            self.testCompleted.emit(json.dumps({"ok": False, "message": message}, ensure_ascii=False))
            return
        self.test_speak(overrides if isinstance(overrides, dict) else None, text=text, mood=mood)

    def playback_state(self) -> dict[str, Any]:
        loading = self._pending_synth > 0
        speaking = self.player.is_playing()
        return {
            "enabled": self.is_enabled(),
            "speaking": speaking,
            "loading": loading,
            "active": speaking or loading or self._stream_active,
            "source_id": self._active_source_id if (speaking or loading or self._stream_active) else "",
            "error": self._last_error,
        }

    def _emit_state(self) -> None:
        self.stateChanged.emit(json.dumps(self.playback_state(), ensure_ascii=False))

    def save_settings(self, payload: dict[str, Any], *, allow_registry: bool = False) -> dict[str, Any]:
        previous = self.settings.effective_config()
        previous_gs = previous["gptsovits"]
        snap = self.settings.save(payload, allow_registry=allow_registry)
        new_gs = snap["gptsovits"]
        if (
            previous_gs.get("base_url") != new_gs.get("base_url")
            or previous_gs.get("gpt_weights_path") != new_gs.get("gpt_weights_path")
            or previous_gs.get("sovits_weights_path") != new_gs.get("sovits_weights_path")
        ):
            self.client.reset_weight_cache()
        self._apply_player_settings()
        provider = self.settings.data["provider"]
        changed_engine = previous["provider"] != provider or previous["local_model_id"] != snap["local_model_id"]
        changed_voice = selected_model(previous).get("pack_id") != selected_model(snap).get("pack_id")
        if (previous["enabled"] and not self.is_enabled()) or changed_engine or changed_voice:
            self.stop()
        if previous["provider"] == "local_gptsovits" and changed_engine:
            self.launcher.stop()
        self._with_playback(snap)
        self.settingsChanged.emit(json.dumps(snap, ensure_ascii=False))
        self._emit_state()
        return snap

    def toggle_enabled(self) -> bool:
        next_state = not self.is_enabled()
        self.save_settings({"enabled": next_state})
        return next_state

    def set_external_sink(
        self,
        sink: Callable[[int, str, WavAudio], None] | None,
        on_stop: Callable[[int], None] | None = None,
    ) -> None:
        """Route synthesized audio chunks to an external player (e.g. WebAudio call UI for AEC)."""
        self._external_sink = sink
        self._external_stop = on_stop
        if sink is not None:
            self.player.stop()

    def emit_external_lip_sync(self, level: float) -> None:
        if self._shutdown:
            return
        cfg = self.settings.effective_config()
        if not cfg.get("lip_sync_enabled", True):
            return
        self.lipSyncLevelChanged.emit(max(0.0, min(1.0, float(level))))

    def stop(self, *, source_id: str = "") -> None:
        if source_id and source_id != self._active_source_id:
            return
        if self._stream_active:
            self._cancelled_stream_id = self._stream_source_id
        self._generation += 1
        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._drain_queue()
        self._ready_callbacks.clear()
        self._pending_synth = 0
        self._stream_active = False
        self._stream_source_id = ""
        self._stream_force = False
        self._active_source_id = ""
        self._last_error = ""
        self.player.stop()
        if self._external_stop is not None:
            try:
                self._external_stop(self._generation)
            except Exception:
                logger.exception("External voice stop callback failed")
        self._emit_state()

    def _drain_queue(self) -> None:
        while True:
            try:
                item = self._job_queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                # Re-insert shutdown sentinel if shutting down.
                if self._shutdown:
                    self._job_queue.put(None)
                break

    def _start_generation(self, source_id: str, *, config: dict[str, Any] | None = None) -> tuple[int, threading.Event]:
        self._generation += 1
        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._drain_queue()
        self._ready_callbacks.clear()
        self._pending_synth = 0
        self._stream_active = False
        self._stream_source_id = ""
        self._stream_force = False
        self._active_source_id = source_id
        self._last_error = ""
        self.player.stop()
        if self._external_stop is not None:
            try:
                self._external_stop(self._generation)
            except Exception:
                logger.exception("External voice stop callback failed")
        self._apply_player_settings(config)
        return self._generation, self._cancel_event

    def _enqueue_sentence(
        self,
        *,
        generation: int,
        cancel_event: threading.Event,
        source_id: str,
        sentence: str,
        mood: str,
        config: dict[str, Any],
        is_test: bool = False,
    ) -> None:
        if not sentence or self._shutdown:
            return
        self._pending_synth += 1
        self._job_queue.put(
            _SynthJob(
                generation=generation,
                source_id=source_id,
                text=sentence,
                mood=mood,
                config=config,
                cancel_event=cancel_event,
                is_test=is_test,
            )
        )
        self._emit_state()

    def begin_chat_stream(self, source_id: str, *, user_text: str = "", force: bool = False) -> bool:
        config = self.settings.effective_config()
        if not force and (not config.get("enabled") or not config.get("auto_play_chat")):
            return False
        if not VoiceSettings.is_provider_configured(config):
            return False
        self._start_generation(source_id, config=config)
        self._cancelled_stream_id = ""
        self._stream_active = True
        self._stream_source_id = source_id
        self._stream_force = bool(force)
        self._stream_user_text = user_text
        # Use faster first-clause splitting during voice calls so TTS starts while LLM is still generating.
        self._stream_splitter = SentenceStreamSplitter(min_chars=4, soft_max_chars=10 if force else 26)
        self._emit_state()
        return True

    def feed_chat_stream(self, source_id: str, full_text: str) -> None:
        if not self._stream_active or self._stream_source_id != source_id:
            return
        config = self.settings.effective_config()
        if not self._stream_force and (not config.get("enabled") or not config.get("auto_play_chat")):
            return
        if not config.get("streaming_sentences", True):
            return
        full_text = full_text.replace("[[msg]]", "\n")
        sentences = self._stream_splitter.feed(full_text)
        if not sentences:
            return
        mood = infer_voice_mood(self._stream_user_text, full_text)
        for sentence in sentences:
            self._enqueue_sentence(
                generation=self._generation,
                cancel_event=self._cancel_event,
                source_id=source_id,
                sentence=sentence,
                mood=mood,
                config=config,
            )

    def finish_chat_stream(
        self,
        source_id: str,
        final_text: str,
        *,
        mood: str = "",
        final_source_id: str = "",
    ) -> None:
        if source_id == self._cancelled_stream_id or (self._active_source_id and self._active_source_id != source_id):
            return
        final_text = final_text.replace("[[msg]]", "\n")
        config = self.settings.effective_config()
        resolved_source = final_source_id or source_id
        if self._stream_active and self._stream_source_id == source_id:
            forced = self._stream_force
            self._stream_active = False
            self._stream_source_id = ""
            self._stream_force = False
            if final_source_id and self._active_source_id == source_id:
                self._active_source_id = final_source_id
            if not forced and (not config.get("enabled") or not config.get("auto_play_chat")):
                self._emit_state()
                return
            if config.get("streaming_sentences", True):
                sentences = self._stream_splitter.flush(final_text)
            else:
                cleaned = sanitize_for_tts(final_text)
                sentences = [cleaned] if cleaned else []
            for sentence in sentences:
                self._enqueue_sentence(
                    generation=self._generation,
                    cancel_event=self._cancel_event,
                    source_id=resolved_source,
                    sentence=sentence,
                    mood=mood,
                    config=config,
                )
            if self._pending_synth == 0 and not self.player.is_playing():
                self._active_source_id = ""
            self._emit_state()
            return

        # Fallback if stream wasn't started (e.g. non-streamed reply or enabled mid-turn).
        if config.get("enabled") and config.get("auto_play_chat") and VoiceSettings.is_provider_configured(config):
            self.speak(final_text, mood=mood, source_id=resolved_source, force=False)

    def speak_companion(
        self,
        text: str,
        *,
        mood: str = "",
        source_id: str = "companion",
        on_ready: Callable[[], None] | None = None,
    ) -> bool:
        config = self.settings.effective_config()
        if not config.get("enabled") or not config.get("auto_play_companion"):
            return False
        if not VoiceSettings.is_provider_configured(config):
            return False
        return self.speak(text, mood=mood, source_id=source_id, force=False, on_ready=on_ready)

    def speak(
        self,
        text: str,
        *,
        mood: str = "",
        source_id: str = "",
        force: bool = False,
        config_override: dict[str, Any] | None = None,
        is_test: bool = False,
        on_ready: Callable[[], None] | None = None,
    ) -> bool:
        config = self.settings.effective_config(config_override)
        if not force and not config.get("enabled"):
            return False
        missing = self._missing_config_error(config, mood=mood)
        if missing:
            if force:
                self._last_error = missing
                self._emit_state()
            return False

        text = text.replace("[[msg]]", "\n")
        if config.get("streaming_sentences", True) and not is_test:
            sentences = split_sentences(text)
        else:
            cleaned = sanitize_for_tts(text)
            sentences = [cleaned] if cleaned else []

        if not sentences:
            if force:
                self._last_error = "该消息没有可朗读的文字内容。"
                self._emit_state()
            return False

        generation, cancel_event = self._start_generation(source_id or "manual", config=config)
        resolved_source = source_id or "manual"

        # Fast-path leading sentences that are already cached on disk for 0ms playback.
        start_idx = 0
        if not is_test and self.cache is not None:
            while start_idx < len(sentences):
                cached = self.cache.get(sentences[start_idx], config, mood=mood)
                if cached is None:
                    break
                self.player.enqueue(generation, cached)
                start_idx += 1

        if start_idx > 0:
            self._emit_state()
            if on_ready is not None:
                try:
                    on_ready()
                except Exception:
                    logger.exception("Voice on_ready callback failed")
        elif on_ready is not None:
            self._ready_callbacks[generation] = on_ready

        for sentence in sentences[start_idx:]:
            self._enqueue_sentence(
                generation=generation,
                cancel_event=cancel_event,
                source_id=resolved_source,
                sentence=sentence,
                mood=mood,
                config=config,
                is_test=is_test,
            )
        return True

    def toggle_speak_message(self, source_id: str, text: str, *, mood: str = "") -> dict[str, Any]:
        if source_id and self._active_source_id == source_id and (self.player.is_playing() or self._pending_synth > 0):
            self.stop()
            return {"ok": True, "action": "stopped", "playback": self.playback_state()}
        started = self.speak(text, mood=mood, source_id=source_id, force=True)
        if not started:
            return {"ok": False, "error": self._last_error or "无法开始朗读。", "playback": self.playback_state()}
        return {"ok": True, "action": "started", "playback": self.playback_state()}

    def test_speak(self, overrides: dict[str, Any] | None = None, *, text: str = "", mood: str = "") -> dict[str, Any]:
        try:
            config = self.settings.effective_config(overrides)
        except ValueError as exc:
            msg = str(exc)
            self.testCompleted.emit(json.dumps({"ok": False, "message": msg}, ensure_ascii=False))
            return {"ok": False, "message": msg}

        sample_text = (text or DEFAULT_TEST_TEXT).strip() or DEFAULT_TEST_TEXT
        missing = self._missing_config_error(config, mood=mood)
        if missing:
            self.testCompleted.emit(json.dumps({"ok": False, "message": missing}, ensure_ascii=False))
            return {"ok": False, "message": missing}

        started = self.speak(
            sample_text,
            mood=mood,
            source_id=f"test:{mood or 'default'}",
            force=True,
            config_override=overrides,
            is_test=True,
        )
        if not started:
            msg = self._last_error or "试听启动失败。"
            self.testCompleted.emit(json.dumps({"ok": False, "message": msg}, ensure_ascii=False))
            return {"ok": False, "message": msg}
        provider = str(config.get("provider") or "local_gptsovits")
        wait_msg = f"正在请求{_VOICE_LABELS.get(provider, '本地 GPT-SoVITS')}合成试听…"
        return {"ok": True, "message": wait_msg}

    def apply_weights_async(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            config = self.settings.effective_config(overrides)
        except ValueError as exc:
            msg = str(exc)
            self.weightsCompleted.emit(json.dumps({"ok": False, "message": msg}, ensure_ascii=False))
            return {"ok": False, "message": msg}

        gs = config["gptsovits"]
        if not gs.get("gpt_weights_path") and not gs.get("sovits_weights_path"):
            msg = "尚未填写 GPT (.ckpt) 或 SoVITS (.pth) 权重路径。"
            self.weightsCompleted.emit(json.dumps({"ok": False, "message": msg}, ensure_ascii=False))
            return {"ok": False, "message": msg}

        def run():
            try:
                applied = self.client.apply_weights(config, force=True)
                label = " 和 ".join(applied) if applied else "模型"
                self._weightsFinished.emit(True, f"已向 GPT-SoVITS 切换 {label} 权重。")
            except GPTSoVITSError as exc:
                self._weightsFinished.emit(False, str(exc))
            except Exception as exc:
                logger.exception("Unexpected error applying GPT-SoVITS weights")
                self._weightsFinished.emit(False, f"切换权重失败：{exc}")

        threading.Thread(target=run, name="firefly-voice-weights", daemon=True).start()
        return {"ok": True, "message": "正在切换 GPT-SoVITS 权重…"}

    def _worker_loop(self) -> None:
        local = LocalTTS()
        loaded_id = ""
        http_clients = {
            "cloud_fish": self.cloud_client.synthesize_fish,
            "cloud_siliconflow": self.cloud_client.synthesize_siliconflow,
        }
        while not self._shutdown:
            try:
                job = self._job_queue.get(timeout=1 if loaded_id else None)
            except queue.Empty:
                cfg = self.settings.data
                if cfg["provider"] != "local_model" or cfg["local_model_id"] != loaded_id:
                    local.close()
                    loaded_id = ""
                continue
            if job is None:
                break
            if job.cancel_event.is_set() or job.generation != self._generation:
                continue
            try:
                provider = str(job.config.get("provider") or "local_gptsovits")
                if loaded_id and (provider != "local_model" or job.config["local_model_id"] != loaded_id):
                    local.close()
                    loaded_id = ""
                audio = None
                if not job.is_test and self.cache is not None:
                    audio = self.cache.get(job.text, job.config, mood=job.mood)
                cache_hit = audio is not None
                if provider == "local_model":
                    label_key = provider
                    if audio is None:
                        loaded_id = job.config["local_model_id"]
                        model = selected_model(job.config)
                        if job.is_test:
                            self.previewProgress.emit(f"正在使用「{model['name']}」合成试听…")
                        ref = resolve_emotion_reference(job.config, job.mood) if uses_reference(job.config) else None
                        audio = local.synthesize(job.text, model, ref, job.mood, job.cancel_event)
                elif provider in http_clients:
                    label_key = provider
                    if audio is None:
                        ref = resolve_emotion_reference(job.config, job.mood) if uses_reference(job.config) else None
                        audio = http_clients[provider](job.text, job.config, cancel_event=job.cancel_event, reference=ref)
                else:
                    ref = resolve_emotion_reference(job.config, mood=job.mood)
                    label_key = ref["emotion_key"]
                    if audio is None:
                        audio = self.client.synthesize(
                            job.text,
                            job.config,
                            mood=job.mood,
                            cancel_event=job.cancel_event,
                            ensure_weights=True,
                        )
                if not job.is_test and self.cache is not None and not cache_hit:
                    self.cache.put(job.text, job.config, audio, mood=job.mood)
                if job.cancel_event.is_set() or job.generation != self._generation:
                    continue
                self._chunkReady.emit(job.generation, job.source_id, audio, job.is_test, label_key)
            except GPTSoVITSError as exc:
                if job.cancel_event.is_set() or job.generation != self._generation:
                    continue
                self._synthFailed.emit(job.generation, job.source_id, str(exc), job.is_test)
            except Exception as exc:
                if job.cancel_event.is_set() or job.generation != self._generation:
                    continue
                logger.exception("Unexpected error in voice synthesis worker")
                self._synthFailed.emit(job.generation, job.source_id, f"语音合成异常：{exc}", job.is_test)

        local.close()

    @Slot(int, str, object, bool, str)
    def _on_chunk_ready(self, generation: int, source_id: str, audio: WavAudio, is_test: bool, emotion_key: str) -> None:
        if generation != self._generation or self._shutdown:
            return
        self._pending_synth = max(0, self._pending_synth - 1)
        self._last_error = ""
        if self._external_sink is not None and not is_test:
            try:
                self._external_sink(generation, source_id, audio)
            except Exception:
                logger.exception("External voice sink failed")
        else:
            self.player.enqueue(generation, audio)
        ready_cb = self._ready_callbacks.pop(generation, None)
        if ready_cb is not None:
            try:
                ready_cb()
            except Exception:
                logger.exception("Voice on_ready callback failed")
        if is_test:
            if emotion_key in _VOICE_LABELS:
                suffix = f"（{_VOICE_LABELS[emotion_key]}）"
            elif emotion_key != "default":
                suffix = f"（使用情绪参考：{emotion_key}）"
            else:
                suffix = "（使用默认参考音频）"
            self.testCompleted.emit(
                json.dumps({"ok": True, "message": f"正在播放试听语音{suffix}。", "emotion_key": emotion_key}, ensure_ascii=False)
            )
        self._emit_state()

    @Slot(int, str, str, bool)
    def _on_synth_failed(self, generation: int, source_id: str, error: str, is_test: bool) -> None:
        if generation != self._generation or self._shutdown:
            return
        self._pending_synth = max(0, self._pending_synth - 1)
        self._last_error = error
        logger.warning("Voice synthesis failed (%s): %s", source_id, error)
        ready_cb = self._ready_callbacks.pop(generation, None)
        if ready_cb is not None:
            try:
                ready_cb()
            except Exception:
                logger.exception("Voice on_ready fallback callback failed")
        if is_test:
            self.testCompleted.emit(json.dumps({"ok": False, "message": error}, ensure_ascii=False))
        if self._pending_synth == 0 and not self.player.is_playing() and not self._stream_active:
            self._active_source_id = ""
        self._emit_state()

    @Slot(bool, str)
    def _on_weights_finished(self, ok: bool, message: str) -> None:
        if self._shutdown:
            return
        self.weightsCompleted.emit(json.dumps({"ok": ok, "message": message}, ensure_ascii=False))

    @Slot()
    def _on_playback_idle(self) -> None:
        if self._pending_synth == 0 and not self._stream_active:
            self._active_source_id = ""
        self._emit_state()

    @Slot(str)
    def _on_playback_error(self, message: str) -> None:
        self._last_error = message
        self._emit_state()

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._generation += 1
        self._cancel_event.set()
        self._drain_queue()
        self._job_queue.put(None)
        self.player.stop()
        self.launcher.stop()
        if self._worker.is_alive():
            self._worker.join(timeout=2.0)
