"""Real-time voice call server, native QtMultimedia mic capture, adaptive VAD, SenseVoice ASR, and Qt controller."""

from __future__ import annotations

import asyncio
from collections import deque
import io
import json
import logging
import math
from pathlib import Path
import secrets
import struct
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit
import wave

import numpy as np
from PySide6.QtCore import QIODevice, QObject, QTimer, Signal, Slot

from fireflyccw.browser import video_audio
from fireflyccw.voice.gptsovits import WavAudio
from fireflyccw.voice.settings import VoiceSettings

logger = logging.getLogger(__name__)

CALL_WEB_DIR = Path(__file__).resolve().parent / "web"
AVATAR_PATH = Path(__file__).resolve().parent.parent / "conversation" / "web" / "assets" / "firefly_avatar.png"
SILERO_VAD_PATH = video_audio._root / "silero_vad.onnx"

SAMPLE_RATE = 16000
VOICE_CALL_STYLE_HINT = (
    "当前处于与用户的【实时语音通话】中。请像真正打电话一样自然、口语化地直接回应："
    "保持简短亲切（通常 1 到 3 句自然口语，除非用户明确让你详细讲），"
    "不要使用 Markdown 标题、项目符号、代码块、链接或括号里的动作旁白，直接说人话。"
)


def wav_audio_to_bytes(audio: WavAudio) -> bytes:
    """Serialize a WavAudio PCM container to standard RIFF WAV bytes for WebAudio."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(max(1, int(audio.channels)))
        wav.setsampwidth(max(1, int(audio.sample_width)))
        wav.setframerate(max(8000, int(audio.sample_rate)))
        wav.writeframes(audio.pcm)
    return buf.getvalue()


def pack_audio_frame(generation: int, seq: int, wav_bytes: bytes) -> bytes:
    """Prepend an 8-byte little-endian (generation, seq) header to WAV bytes."""
    return struct.pack("<II", generation & 0xFFFFFFFF, seq & 0xFFFFFFFF) + wav_bytes


def _speech_band_ratio(frame: np.ndarray, sr: int = SAMPLE_RATE) -> float:
    """Estimate fraction of spectral energy inside 100-4000 Hz human voice band (includes male fundamentals)."""
    if len(frame) < 64:
        return 1.0
    centered = frame - float(np.mean(frame))
    spec = np.abs(np.fft.rfft(centered)) ** 2
    total = float(np.sum(spec))
    if total <= 1e-12:
        return 0.0
    freqs = np.fft.rfftfreq(len(centered), d=1.0 / sr)
    voice = float(np.sum(spec[(freqs >= 100.0) & (freqs <= 4000.0)]))
    return voice / total


def inspect_windows_mic_state(device_id_hex: str = "") -> dict[str, Any]:
    """Read Windows WASAPI capture endpoint mute state and volume scalar (read-only)."""
    if not device_id_hex:
        return {}
    try:
        import ctypes
        from ctypes import wintypes
        import os
        import uuid

        if os.name != "nt":
            return {}
        target_id = bytes.fromhex(device_id_hex).decode("utf-8", errors="ignore").strip("\x00")
        if not target_id:
            return {}

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

            @classmethod
            def from_str(cls, s: str):
                return cls.from_buffer_copy(uuid.UUID(s).bytes_le)

        ole32 = ctypes.OleDLL("ole32")
        ole32.CoInitializeEx(None, 0x2)
        clsid_enum = _GUID.from_str("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        iid_enum = _GUID.from_str("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        iid_vol = _GUID.from_str("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        enum_ptr = ctypes.c_void_p()
        ole32.CoCreateInstance(
            ctypes.byref(clsid_enum), None, 0x17, ctypes.byref(iid_enum), ctypes.byref(enum_ptr)
        )

        def _vcall(ptr, idx, restype, *argtypes):
            vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
            return lambda *args: fn(ptr, *args)

        dev_ptr = ctypes.c_void_p()
        # IMMDeviceEnumerator::GetDevice is vtable index 5
        _vcall(enum_ptr, 5, ctypes.HRESULT, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p))(
            target_id, ctypes.byref(dev_ptr)
        )
        vol_ptr = ctypes.c_void_p()
        _vcall(
            dev_ptr, 3, ctypes.HRESULT, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(ctypes.byref(iid_vol), 0x17, None, ctypes.byref(vol_ptr))
        scalar = ctypes.c_float()
        muted = wintypes.BOOL()
        _vcall(vol_ptr, 9, ctypes.HRESULT, ctypes.POINTER(ctypes.c_float))(ctypes.byref(scalar))
        _vcall(vol_ptr, 15, ctypes.HRESULT, ctypes.POINTER(wintypes.BOOL))(ctypes.byref(muted))
        return {"systemMuted": bool(muted.value), "systemVolume": round(float(scalar.value) * 100)}
    except Exception:
        return {}


def list_audio_input_devices() -> list[dict[str, Any]]:
    """Enumerate Windows/Qt microphone devices via QtMultimedia."""
    try:
        from PySide6.QtMultimedia import QMediaDevices

        default_dev = QMediaDevices.defaultAudioInput()
        default_id = bytes(default_dev.id()).hex() if not default_dev.isNull() else ""
        items = []
        for dev in QMediaDevices.audioInputs():
            dev_id = bytes(dev.id()).hex()
            items.append({
                "id": dev_id,
                "label": dev.description() or "麦克风",
                "default": bool(default_id and dev_id == default_id),
            })
        return items
    except Exception as exc:
        logger.warning("Failed to list audio input devices: %s", exc)
        return []


class LocalMicCapture(QObject):
    """Native QtMultimedia QAudioSource microphone reader producing 16 kHz mono float32 frames."""

    frameReady = Signal(object)  # np.ndarray float32 @ 16kHz
    errorOccurred = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._source = None
        self._io: QIODevice | None = None
        self._device_id = ""
        self._device_label = ""
        self._src_rate = SAMPLE_RATE
        self._src_channels = 1
        self._src_format = "int16"
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(25)
        self._poll_timer.timeout.connect(self._drain_io)

    @property
    def active(self) -> bool:
        return self._source is not None and self._io is not None

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def device_label(self) -> str:
        return self._device_label

    def start(self, device_id: str = "") -> tuple[bool, str]:
        self.stop()
        try:
            from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices

            target = None
            if device_id:
                for dev in QMediaDevices.audioInputs():
                    if bytes(dev.id()).hex() == device_id:
                        target = dev
                        break
            if target is None or target.isNull():
                target = QMediaDevices.defaultAudioInput()
            if target is None or target.isNull():
                msg = "未检测到可用的麦克风设备。"
                self.errorOccurred.emit(msg)
                return False, msg

            fmt = QAudioFormat()
            fmt.setSampleRate(SAMPLE_RATE)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            if not target.isFormatSupported(fmt):
                fmt = target.preferredFormat()

            sf = fmt.sampleFormat()
            if sf == QAudioFormat.SampleFormat.Float:
                self._src_format = "float32"
            elif sf == QAudioFormat.SampleFormat.Int32:
                self._src_format = "int32"
            elif sf == QAudioFormat.SampleFormat.UInt8:
                self._src_format = "uint8"
            else:
                self._src_format = "int16"

            self._src_rate = max(8000, int(fmt.sampleRate() or SAMPLE_RATE))
            self._src_channels = max(1, int(fmt.channelCount() or 1))
            self._device_id = bytes(target.id()).hex()
            self._device_label = target.description() or "系统默认麦克风"

            source = QAudioSource(target, fmt, self)
            source.setBufferSize(self._src_rate * self._src_channels * 4 // 5)
            io_dev = source.start()
            if io_dev is None:
                msg = f"无法打开麦克风「{self._device_label}」，请检查系统麦克风权限。"
                self.errorOccurred.emit(msg)
                return False, msg
            self._source = source
            self._io = io_dev
            io_dev.readyRead.connect(self._drain_io)
            self._poll_timer.start()
            logger.info(
                "VoiceCall mic started: %s (%dHz %dch %s)",
                self._device_label, self._src_rate, self._src_channels, self._src_format,
            )
            return True, self._device_label
        except Exception as exc:
            msg = f"无法启动麦克风：{exc}"
            logger.warning("LocalMicCapture start failed: %s", exc)
            self.errorOccurred.emit(msg)
            return False, msg

    def stop(self) -> None:
        self._poll_timer.stop()
        io_dev, self._io = self._io, None
        if io_dev is not None:
            try:
                io_dev.readyRead.disconnect(self._drain_io)
            except (RuntimeError, TypeError):
                pass
        source, self._source = self._source, None
        if source is not None:
            try:
                source.stop()
                source.deleteLater()
            except RuntimeError:
                pass

    def _decode_raw(self, raw: bytes) -> np.ndarray:
        if self._src_format == "float32":
            step = 4 * self._src_channels
            usable = len(raw) - (len(raw) % step)
            if usable <= 0:
                return np.zeros(0, dtype=np.float32)
            arr = np.frombuffer(raw[:usable], dtype="<f4").astype(np.float32, copy=False)
        elif self._src_format == "int32":
            step = 4 * self._src_channels
            usable = len(raw) - (len(raw) % step)
            if usable <= 0:
                return np.zeros(0, dtype=np.float32)
            arr = np.frombuffer(raw[:usable], dtype="<i4").astype(np.float32) / 2147483648.0
        elif self._src_format == "uint8":
            step = self._src_channels
            usable = len(raw) - (len(raw) % step)
            if usable <= 0:
                return np.zeros(0, dtype=np.float32)
            arr = (np.frombuffer(raw[:usable], dtype="u1").astype(np.float32) - 128.0) / 128.0
        else:
            step = 2 * self._src_channels
            usable = len(raw) - (len(raw) % step)
            if usable <= 0:
                return np.zeros(0, dtype=np.float32)
            arr = np.frombuffer(raw[:usable], dtype="<i2").astype(np.float32) / 32768.0

        if self._src_channels > 1:
            arr = arr.reshape(-1, self._src_channels).mean(axis=1)
        if self._src_rate != SAMPLE_RATE and len(arr) >= 2:
            out_len = max(1, int(round(len(arr) * SAMPLE_RATE / self._src_rate)))
            xp = np.arange(len(arr), dtype=np.float32)
            x = np.linspace(0, len(arr) - 1, out_len, dtype=np.float32)
            arr = np.interp(x, xp, arr).astype(np.float32)
        return np.clip(arr, -1.0, 1.0).astype(np.float32, copy=False)

    @Slot()
    def _drain_io(self) -> None:
        io_dev = self._io
        if io_dev is None:
            return
        try:
            raw = bytes(io_dev.readAll())
        except RuntimeError:
            return
        if not raw:
            return
        samples = self._decode_raw(raw)
        if len(samples) > 0:
            self.frameReady.emit(samples)


class StreamingVoiceDetector:
    """Low-latency streaming VAD supporting hands-free endpointing, barge-in, and push-to-talk."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        silence_ms: int = 520,
        min_speech_ms: int = 200,
        max_utterance_ms: int = 22000,
        pre_roll_ms: int = 350,
        start_confirm_ms: int = 64,
        barge_in_confirm_ms: int = 192,
        min_rms: float = 0.0055,
        barge_in_rms: float = 0.022,
        use_silero: bool = True,
    ):
        self.sample_rate = sample_rate
        self.silence_ms = silence_ms
        self.min_speech_ms = min_speech_ms
        self.max_utterance_ms = max_utterance_ms
        self.pre_roll_ms = pre_roll_ms
        self.start_confirm_ms = start_confirm_ms
        self.barge_in_confirm_ms = barge_in_confirm_ms
        self.min_rms = min_rms
        self.barge_in_rms = barge_in_rms

        self._noise_floor = 0.0025
        self._pre_roll: deque[np.ndarray] = deque()
        self._pre_roll_samples = 0
        self._pre_roll_limit = int(sample_rate * pre_roll_ms / 1000)

        self._in_speech = False
        self._confirm_ms = 0.0
        self._confirm_misses = 0
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._confirm_buf: list[np.ndarray] = []
        self._utterance: list[np.ndarray] = []
        self._utterance_samples = 0

        self._ptt_active = False
        self._ptt_buf: list[np.ndarray] = []
        self._ptt_samples = 0

        self._silero = self._try_load_silero() if use_silero else None

    @staticmethod
    def _try_load_silero():
        if not SILERO_VAD_PATH.is_file():
            return None
        try:
            import sherpa_onnx

            cfg = sherpa_onnx.VadModelConfig()
            cfg.silero_vad.model = str(SILERO_VAD_PATH)
            cfg.silero_vad.threshold = 0.42
            cfg.silero_vad.min_silence_duration = 0.55
            cfg.silero_vad.min_speech_duration = 0.20
            cfg.silero_vad.window_size = 512
            cfg.sample_rate = SAMPLE_RATE
            return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=25)
        except Exception as exc:
            logger.debug("Silero VAD unavailable, using adaptive speech-band VAD: %s", exc)
            return None

    def reset(self) -> None:
        self._pre_roll.clear()
        self._pre_roll_samples = 0
        self._in_speech = False
        self._confirm_ms = 0.0
        self._confirm_misses = 0
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._confirm_buf.clear()
        self._utterance.clear()
        self._utterance_samples = 0
        self._ptt_active = False
        self._ptt_buf.clear()
        self._ptt_samples = 0
        if self._silero is not None:
            try:
                self._silero.reset()
            except Exception:
                pass

    def set_ptt(self, active: bool) -> list[tuple]:
        events: list[tuple] = []
        active = bool(active)
        if active and not self._ptt_active:
            self._ptt_active = True
            self._ptt_buf.clear()
            self._ptt_samples = 0
            events.append(("speech_start",))
        elif not active and self._ptt_active:
            self._ptt_active = False
            if self._ptt_buf:
                audio = np.concatenate(self._ptt_buf)
                self._ptt_buf.clear()
                self._ptt_samples = 0
                if len(audio) >= int(self.sample_rate * 0.18):
                    events.append(("speech_end", audio))
            else:
                self._ptt_samples = 0
        return events

    def _push_pre_roll(self, frame: np.ndarray) -> None:
        self._pre_roll.append(frame)
        self._pre_roll_samples += len(frame)
        while self._pre_roll_samples > self._pre_roll_limit and self._pre_roll:
            old = self._pre_roll.popleft()
            self._pre_roll_samples -= len(old)

    def _is_voice_frame(self, frame: np.ndarray, *, ai_speaking: bool) -> bool:
        if len(frame) == 0:
            return False
        centered = frame - float(np.mean(frame))
        rms = float(np.sqrt(np.mean(centered * centered)))
        if ai_speaking:
            threshold = max(self.barge_in_rms, self._noise_floor * 4.0)
            if rms < threshold:
                return False
            return _speech_band_ratio(centered, self.sample_rate) >= 0.28
        threshold = max(self.min_rms, self._noise_floor * 2.4)
        if rms < threshold:
            self._noise_floor = min(0.018, max(0.001, self._noise_floor * 0.96 + rms * 0.04))
            return False
        ratio = _speech_band_ratio(centered, self.sample_rate)
        if ratio < 0.20:
            return False
        return True

    def feed_pcm16(
        self,
        pcm_bytes: bytes,
        *,
        ai_speaking: bool = False,
        mode: str = "hands_free",
        allow_barge_in: bool = True,
    ) -> list[tuple]:
        if not pcm_bytes or len(pcm_bytes) < 4:
            return []
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        samples = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
        return self.feed(samples, ai_speaking=ai_speaking, mode=mode, allow_barge_in=allow_barge_in)

    def feed(
        self,
        samples: np.ndarray,
        *,
        ai_speaking: bool = False,
        mode: str = "hands_free",
        allow_barge_in: bool = True,
    ) -> list[tuple]:
        if len(samples) == 0:
            return []
        if mode == "ptt":
            if self._ptt_active:
                max_samples = int(self.sample_rate * self.max_utterance_ms / 1000)
                if self._ptt_samples < max_samples:
                    self._ptt_buf.append(samples.copy())
                    self._ptt_samples += len(samples)
            return []

        if ai_speaking and not allow_barge_in and not self._in_speech:
            return []

        events: list[tuple] = []
        step = 512
        for offset in range(0, len(samples), step):
            frame = samples[offset:offset + step]
            if len(frame) < 64:
                continue
            frame_ms = len(frame) * 1000.0 / self.sample_rate
            voiced = self._is_voice_frame(frame, ai_speaking=ai_speaking)

            if not self._in_speech:
                if voiced:
                    self._confirm_buf.append(frame.copy())
                    self._confirm_ms += frame_ms
                    self._confirm_misses = 0
                    needed = self.barge_in_confirm_ms if ai_speaking else self.start_confirm_ms
                    if self._confirm_ms >= needed:
                        self._in_speech = True
                        self._speech_ms = self._confirm_ms
                        self._silence_ms = 0.0
                        self._utterance = [*list(self._pre_roll), *self._confirm_buf]
                        self._utterance_samples = sum(len(x) for x in self._utterance)
                        self._confirm_buf.clear()
                        self._confirm_ms = 0.0
                        self._confirm_misses = 0
                        self._pre_roll.clear()
                        self._pre_roll_samples = 0
                        events.append(("speech_start",))
                else:
                    if self._confirm_buf and self._confirm_misses < 1 and not ai_speaking:
                        # Allow a single brief unvoiced consonant dip without dropping onset.
                        self._confirm_buf.append(frame.copy())
                        self._confirm_misses += 1
                    else:
                        if self._confirm_buf:
                            for old in self._confirm_buf:
                                self._push_pre_roll(old)
                            self._confirm_buf.clear()
                            self._confirm_ms = 0.0
                            self._confirm_misses = 0
                        self._push_pre_roll(frame.copy())
            else:
                self._utterance.append(frame.copy())
                self._utterance_samples += len(frame)
                if voiced:
                    self._speech_ms += frame_ms
                    self._silence_ms = 0.0
                else:
                    self._silence_ms += frame_ms
                utterance_ms = self._utterance_samples * 1000.0 / self.sample_rate
                if self._silence_ms >= self.silence_ms or utterance_ms >= self.max_utterance_ms:
                    audio = np.concatenate(self._utterance) if self._utterance else np.zeros(0, dtype=np.float32)
                    enough_speech = self._speech_ms >= self.min_speech_ms
                    self._in_speech = False
                    self._speech_ms = 0.0
                    self._silence_ms = 0.0
                    self._utterance.clear()
                    self._utterance_samples = 0
                    if enough_speech and len(audio) >= int(self.sample_rate * 0.18):
                        events.append(("speech_end", audio))
        return events


def transcribe_utterance(samples: np.ndarray) -> tuple[str, int]:
    """Run local SenseVoice ASR on one spoken utterance and return (text, elapsed_ms)."""
    if not video_audio.available():
        return "", 0
    started = time.monotonic()
    conditioned = video_audio._condition_audio(samples.astype(np.float32, copy=False))
    if conditioned is None or len(conditioned) < 2400:
        return "", 0
    duration = len(conditioned) / float(SAMPLE_RATE)
    trimmed, _, _ = video_audio._trim_silence(conditioned, 0.0, duration, sr=SAMPLE_RATE)
    if len(trimmed) < 2400:
        trimmed = conditioned
    result = video_audio._decode(trimmed)
    elapsed_ms = int(round((time.monotonic() - started) * 1000))
    text = " ".join(str(getattr(result, "text", "") or "").split())[:600]
    if not text or not any(c.isalnum() for c in text):
        return "", elapsed_ms
    lang = getattr(result, "lang", "")
    if lang == "<|nospeech|>":
        return "", elapsed_ms
    return text, elapsed_ms


class VoiceCallServer:
    """Single-port 127.0.0.1 HTTP + WebSocket server for the dedicated Voice Call UI."""

    def __init__(
        self,
        *,
        on_pcm: Callable[[bytes], None],
        on_event: Callable[[dict[str, Any]], None],
        on_connected: Callable[[], None] | None = None,
        on_disconnected: Callable[[], None] | None = None,
    ):
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self._on_pcm = on_pcm
        self._on_event = on_event
        self._on_connected = on_connected
        self._on_disconnected = on_disconnected
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server = None
        self._ws = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._start_error: Exception | None = None
        self._closed = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/call?token={self.token}"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 5.0) -> str:
        if self._thread is not None and self._thread.is_alive() and self.port:
            return self.url
        self._closed = False
        self._ready.clear()
        self._start_error = None
        self._thread = threading.Thread(target=self._run_loop, name="firefly-voice-call-ws", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=timeout):
            raise RuntimeError("语音通话本地服务启动超时。")
        if self._start_error is not None:
            raise RuntimeError(f"语音通话本地服务启动失败：{self._start_error}") from self._start_error
        return self.url

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._serve_forever())
        except Exception as exc:
            self._start_error = exc
            self._ready.set()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _serve_forever(self) -> None:
        from websockets.asyncio.server import serve
        from websockets.datastructures import Headers
        from websockets.http11 import Response

        async def process_request(connection, request):
            parsed = urlsplit(request.path)
            qs = parse_qs(parsed.query)
            supplied = (qs.get("token") or [""])[0]
            if not supplied or not secrets.compare_digest(supplied, self.token):
                return Response(403, "Forbidden", Headers([("Content-Type", "text/plain; charset=utf-8")]), b"Forbidden")
            if parsed.path == "/ws":
                return None
            routes = {
                "/": (CALL_WEB_DIR / "call.html", "text/html; charset=utf-8"),
                "/call": (CALL_WEB_DIR / "call.html", "text/html; charset=utf-8"),
                "/call.css": (CALL_WEB_DIR / "call.css", "text/css; charset=utf-8"),
                "/call.js": (CALL_WEB_DIR / "call.js", "application/javascript; charset=utf-8"),
                "/avatar.png": (AVATAR_PATH, "image/png"),
            }
            entry = routes.get(parsed.path)
            if entry is None:
                return Response(404, "Not Found", Headers([("Content-Type", "text/plain")]), b"Not Found")
            file_path, content_type = entry
            if not file_path.is_file():
                return Response(404, "Not Found", Headers([("Content-Type", "text/plain")]), b"Missing asset")
            body = file_path.read_bytes()
            if parsed.path in ("/", "/call"):
                html = body.decode("utf-8")
                html = html.replace('href="/call.css"', f'href="/call.css?token={self.token}"')
                html = html.replace('src="/call.js"', f'src="/call.js?token={self.token}"')
                body = html.encode("utf-8")
            headers = Headers([
                ("Content-Type", content_type),
                ("Cache-Control", "no-store"),
                ("Content-Length", str(len(body))),
            ])
            return Response(200, "OK", headers, body)

        async def ws_handler(websocket):
            old = self._ws
            self._ws = websocket
            if old is not None and old is not websocket:
                try:
                    await old.close()
                except Exception:
                    pass
            if self._on_connected is not None:
                try:
                    self._on_connected()
                except Exception:
                    logger.exception("Voice call on_connected callback failed")
            try:
                async for message in websocket:
                    if isinstance(message, (bytes, bytearray)):
                        self._on_pcm(bytes(message))
                    elif isinstance(message, str):
                        try:
                            payload = json.loads(message)
                        except ValueError:
                            continue
                        if isinstance(payload, dict):
                            self._on_event(payload)
            except Exception:
                pass
            finally:
                if self._ws is websocket:
                    self._ws = None
                    if self._on_disconnected is not None:
                        try:
                            self._on_disconnected()
                        except Exception:
                            logger.exception("Voice call on_disconnected callback failed")

        self._stop_event = asyncio.Event()
        async with serve(
            ws_handler,
            "127.0.0.1",
            0,
            process_request=process_request,
            max_size=16 * 1024 * 1024,
            ping_interval=20,
            ping_timeout=20,
        ) as server:
            self._server = server
            sock = next(iter(server.sockets))
            self.port = int(sock.getsockname()[1])
            self._ready.set()
            await self._stop_event.wait()

    def send_json(self, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or self._closed:
            return
        text = json.dumps(payload, ensure_ascii=False)

        async def _send():
            ws = self._ws
            if ws is not None:
                try:
                    await ws.send(text)
                except Exception:
                    pass

        try:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_send()))
        except RuntimeError:
            pass

    def send_audio(self, generation: int, seq: int, wav_bytes: bytes) -> None:
        loop = self._loop
        if loop is None or self._closed:
            return
        frame = pack_audio_frame(generation, seq, wav_bytes)

        async def _send():
            ws = self._ws
            if ws is not None:
                try:
                    await ws.send(frame)
                except Exception:
                    pass

        try:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_send()))
        except RuntimeError:
            pass

    def stop(self) -> None:
        self._closed = True
        loop = self._loop
        if loop is not None:
            async def _shutdown():
                ws = self._ws
                self._ws = None
                if ws is not None:
                    try:
                        await ws.close()
                    except Exception:
                        pass
                stop_ev = getattr(self, "_stop_event", None)
                if stop_ev is not None:
                    stop_ev.set()

            try:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_shutdown()))
            except RuntimeError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self.port = 0


class VoiceCallController(QObject):
    """Coordinates real-time voice call state between Call UI, ConversationBridge, and VoiceController."""

    activeChanged = Signal(bool)
    openVoiceSettingsRequested = Signal()
    hangupRequested = Signal()
    pinChanged = Signal(bool)

    _clientEvent = Signal(object)
    _clientConnected = Signal()
    _clientDisconnected = Signal()
    _speechStarted = Signal()
    _utteranceReady = Signal(int, object)
    _asrDone = Signal(int, str, int)

    def __init__(self, bridge, voice_controller, preferences=None, parent: QObject | None = None):
        super().__init__(parent)
        self.bridge = bridge
        self.voice_controller = voice_controller
        self.preferences = preferences
        self._active = False
        self._mode = "hands_free"  # "hands_free" | "ptt"
        self._muted = False
        self._allow_barge_in = True
        self._state = "idle"
        self._call_generation = 0
        self._audio_seq = 0
        self._tts_generation = 0
        self._client_playing = False
        self._playback_ended_at = 0.0
        self._active_conversation_id = ""
        self._active_message_id = 0
        self._started_at = 0.0
        self._last_level_sent = 0.0
        self._mic_device_id = ""
        self._vad = StreamingVoiceDetector()
        self._vad_lock = threading.Lock()
        self._mic = LocalMicCapture(self)
        self._mic.frameReady.connect(self._on_local_mic_frame)
        self._mic.errorOccurred.connect(self._on_local_mic_error)
        self._server: VoiceCallServer | None = None

        self._clientEvent.connect(self._handle_client_event)
        self._clientConnected.connect(self._handle_connected)
        self._clientDisconnected.connect(self._handle_disconnected)
        self._speechStarted.connect(self._handle_speech_start)
        self._utteranceReady.connect(self._handle_utterance_ready)
        self._asrDone.connect(self._handle_asr_done)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def url(self) -> str:
        return self._server.url if self._server is not None and self._server.port else ""

    @property
    def origin(self) -> str:
        return self._server.origin if self._server is not None and self._server.port else ""

    def diagnostics(self) -> dict[str, Any]:
        asr_ok = video_audio.available()
        tts_cfg = self.voice_controller.settings.effective_config() if self.voice_controller is not None else {}
        tts_ok = bool(self.voice_controller is not None and VoiceSettings.is_provider_configured(tts_cfg))
        provider = str(tts_cfg.get("provider") or "")
        sys_mic = inspect_windows_mic_state(self._mic.device_id)
        return {
            "asrAvailable": asr_ok,
            "ttsConfigured": tts_ok,
            "ttsProvider": provider,
            "sileroVad": SILERO_VAD_PATH.is_file(),
            "micActive": self._mic.active,
            "micLabel": self._mic.device_label,
            **sys_mic,
        }

    def theme_payload(self) -> dict[str, Any]:
        prefs = self.preferences.current() if self.preferences is not None and hasattr(self.preferences, "current") else {}
        return {
            "theme": str(prefs.get("theme") or "dark"),
            "accent": str(prefs.get("accent") or ""),
            "fireflyTheme": str(prefs.get("firefly_theme") or "dream"),
        }

    def start_call(self) -> str:
        if self._active and self._server is not None and self._server.port:
            return self._server.url
        self._active = True
        self._muted = False
        self._state = "connecting"
        self._client_playing = False
        self._playback_ended_at = 0.0
        self._call_generation += 1
        self._audio_seq = 0
        self._started_at = time.time()
        with self._vad_lock:
            self._vad.reset()

        if self.voice_controller is not None:
            self.voice_controller.set_external_sink(self._on_tts_chunk, self._on_tts_stop)
            try:
                if hasattr(self.voice_controller, "warmup_for_call"):
                    self.voice_controller.warmup_for_call()
                else:
                    self.voice_controller.maybe_auto_start_engine()
            except Exception:
                logger.exception("Voice call TTS warmup failed; continuing call startup")

        self._mic.start(self._mic_device_id)

        if self._server is None:
            self._server = VoiceCallServer(
                on_pcm=self._on_pcm_from_ws,
                on_event=lambda payload: self._clientEvent.emit(payload),
                on_connected=lambda: self._clientConnected.emit(),
                on_disconnected=lambda: self._clientDisconnected.emit(),
            )
        try:
            url = self._server.start()
        except Exception:
            self.end_call()
            raise
        self.activeChanged.emit(True)
        return url

    def end_call(self) -> None:
        if not self._active and self._server is None:
            return
        self._active = False
        self._call_generation += 1
        self._client_playing = False
        self._state = "idle"
        self._active_conversation_id = ""
        self._active_message_id = 0
        self._mic.stop()
        with self._vad_lock:
            self._vad.reset()
        if self.bridge is not None and hasattr(self.bridge, "cancel_voice_call_turn"):
            try:
                self.bridge.cancel_voice_call_turn()
            except Exception:
                logger.exception("Failed cancelling active voice call turn")
        if self.voice_controller is not None:
            self.voice_controller.stop()
            self.voice_controller.set_external_sink(None, None)
            self.voice_controller.emit_external_lip_sync(0.0)
        if self._server is not None:
            self._server.stop()
            self._server = None
        self.activeChanged.emit(False)

    def push_theme(self) -> None:
        if self._active and self._server is not None:
            self._server.send_json({"type": "theme", **self.theme_payload()})

    def _set_state(self, state: str, *, detail: str = "") -> None:
        self._state = state
        if self._server is not None:
            payload = {"type": "state", "state": state}
            if detail:
                payload["detail"] = detail
            self._server.send_json(payload)

    def _process_mic_samples(self, samples: np.ndarray) -> None:
        if not self._active or self._muted or len(samples) == 0:
            return
        now = time.monotonic()
        # Visual mic level meter (~20 Hz) so the user immediately sees live input response.
        if self._server is not None and now - self._last_level_sent >= 0.048:
            self._last_level_sent = now
            rms = float(np.sqrt(np.mean(samples * samples)))
            level = min(1.0, math.sqrt(max(0.0, rms) * 18.0))
            self._server.send_json({"type": "mic_level", "level": round(level, 3)})

        in_tail_guard = (not self._allow_barge_in) and (now - self._playback_ended_at < 0.28)
        ai_speaking = self._client_playing or self._state in ("speaking", "thinking") or in_tail_guard
        with self._vad_lock:
            events = self._vad.feed(
                samples,
                ai_speaking=ai_speaking,
                mode=self._mode,
                allow_barge_in=self._allow_barge_in,
            )
        gen = self._call_generation
        for ev in events:
            if ev[0] == "speech_start":
                self._speechStarted.emit()
            elif ev[0] == "speech_end":
                self._utteranceReady.emit(gen, ev[1])

    @Slot(object)
    def _on_local_mic_frame(self, samples: np.ndarray) -> None:
        self._process_mic_samples(samples)

    @Slot(str)
    def _on_local_mic_error(self, message: str) -> None:
        if self._active and self._server is not None:
            self._server.send_json({"type": "notice", "level": "error", "message": message})

    def _on_pcm_from_ws(self, pcm_bytes: bytes) -> None:
        # Fallback if native QtMultimedia mic isn't running.
        if not self._active or self._muted or self._mic.active or len(pcm_bytes) < 4:
            return
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        samples = np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
        self._process_mic_samples(samples)

    @Slot()
    def _handle_connected(self) -> None:
        if not self._active or self._server is None:
            return
        devices = list_audio_input_devices()
        self._server.send_json({
            "type": "init",
            "mode": self._mode,
            "muted": self._muted,
            "allowBargeIn": self._allow_barge_in,
            "startedAt": self._started_at,
            "devices": devices,
            "selectedDeviceId": self._mic.device_id or self._mic_device_id,
            "diagnostics": self.diagnostics(),
            "theme": self.theme_payload(),
        })
        self._set_state("muted" if self._muted else "listening")

    @Slot()
    def _handle_disconnected(self) -> None:
        self._client_playing = False
        if self.voice_controller is not None:
            self.voice_controller.emit_external_lip_sync(0.0)

    @Slot(object)
    def _handle_client_event(self, payload: dict[str, Any]) -> None:
        if not self._active or not isinstance(payload, dict):
            return
        kind = str(payload.get("type") or "")
        if kind == "set_mode":
            mode = str(payload.get("mode") or "")
            if mode in ("hands_free", "ptt"):
                self._mode = mode
                with self._vad_lock:
                    self._vad.reset()
                if self._server is not None:
                    self._server.send_json({"type": "mode", "mode": mode})
                if not self._muted and self._state in ("listening", "muted"):
                    self._set_state("listening")
        elif kind == "set_muted":
            self._muted = bool(payload.get("muted"))
            with self._vad_lock:
                self._vad.reset()
            if self._muted:
                if self._server is not None:
                    self._server.send_json({"type": "mic_level", "level": 0.0})
                self._set_state("muted")
            elif not self._client_playing and self._state in ("muted", "idle"):
                self._set_state("listening")
        elif kind == "set_barge_in":
            self._allow_barge_in = bool(payload.get("enabled", True))
        elif kind == "select_device":
            dev_id = str(payload.get("deviceId") or "")
            self._mic_device_id = dev_id
            with self._vad_lock:
                self._vad.reset()
            ok, info = self._mic.start(dev_id)
            if self._server is not None:
                sys_mic = inspect_windows_mic_state(self._mic.device_id) if ok else {}
                self._server.send_json({
                    "type": "devices",
                    "devices": list_audio_input_devices(),
                    "selectedDeviceId": self._mic.device_id,
                    "micActive": ok,
                    "micLabel": info if ok else "",
                    **sys_mic,
                })
                if ok:
                    if sys_mic.get("systemMuted"):
                        self._server.send_json({
                            "type": "notice",
                            "level": "error",
                            "action": "system_sound",
                            "message": f"Windows 系统已将「{info}」静音（音量 {sys_mic.get('systemVolume', 0)}%），请取消系统静音。",
                        })
                    elif isinstance(sys_mic.get("systemVolume"), int) and sys_mic["systemVolume"] <= 10:
                        self._server.send_json({
                            "type": "notice",
                            "level": "warn",
                            "action": "system_sound",
                            "message": f"「{info}」系统输入音量仅 {sys_mic['systemVolume']}%，建议调大以免收不到声音。",
                        })
                    else:
                        self._server.send_json({"type": "notice", "level": "info", "message": ""})
        elif kind == "open_system_sound":
            try:
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices

                QDesktopServices.openUrl(QUrl("ms-settings:sound"))
            except Exception:
                pass
        elif kind == "refresh_devices":
            if self._server is not None:
                self._server.send_json({
                    "type": "devices",
                    "devices": list_audio_input_devices(),
                    "selectedDeviceId": self._mic.device_id,
                    "micActive": self._mic.active,
                    "micLabel": self._mic.device_label,
                })
        elif kind == "ptt":
            active = bool(payload.get("active"))
            if active and (self._client_playing or self._state in ("speaking", "thinking")):
                self.interrupt()
            with self._vad_lock:
                events = self._vad.set_ptt(active)
            gen = self._call_generation
            for ev in events:
                if ev[0] == "speech_start":
                    self._speechStarted.emit()
                elif ev[0] == "speech_end":
                    self._utteranceReady.emit(gen, ev[1])
        elif kind == "interrupt":
            self.interrupt()
        elif kind == "playback_state":
            playing = bool(payload.get("playing"))
            gen = int(payload.get("generation") or 0)
            if gen and gen < self._call_generation:
                return
            self._client_playing = playing
            if playing:
                self._set_state("speaking")
            else:
                self._playback_ended_at = time.monotonic()
                if self.voice_controller is not None:
                    self.voice_controller.emit_external_lip_sync(0.0)
                if self._state == "speaking":
                    self._set_state("muted" if self._muted else "listening")
        elif kind == "lip_sync":
            if self.voice_controller is not None:
                self.voice_controller.emit_external_lip_sync(float(payload.get("level") or 0.0))
        elif kind == "hangup":
            self.hangupRequested.emit()
        elif kind == "open_voice_settings":
            self.openVoiceSettingsRequested.emit()
        elif kind == "set_pin":
            self.pinChanged.emit(bool(payload.get("pinned")))

    @Slot()
    def _handle_speech_start(self) -> None:
        if not self._active or self._muted:
            return
        if self._client_playing or self._state in ("speaking", "thinking"):
            self.interrupt(keep_vad=True)
        self._set_state("listening", detail="正在收音…")

    def interrupt(self, *, keep_vad: bool = False) -> None:
        """Immediately halt Firefly playback and cancel in-flight LLM/TTS work."""
        if not self._active:
            return
        self._call_generation += 1
        self._audio_seq = 0
        self._client_playing = False
        if not keep_vad:
            with self._vad_lock:
                self._vad.reset()
        if self._server is not None:
            self._server.send_json({"type": "clear_audio", "generation": self._call_generation})
        if self.bridge is not None and hasattr(self.bridge, "cancel_voice_call_turn"):
            self.bridge.cancel_voice_call_turn()
        if self.voice_controller is not None:
            self.voice_controller.stop()
            self.voice_controller.emit_external_lip_sync(0.0)
        self._set_state("muted" if self._muted else "listening")

    @Slot(int, object)
    def _handle_utterance_ready(self, generation: int, samples: np.ndarray) -> None:
        if not self._active or generation != self._call_generation:
            return
        if not video_audio.available():
            if self._server is not None:
                self._server.send_json({
                    "type": "notice",
                    "level": "warn",
                    "message": "未检测到本地 SenseVoice 语音识别模型（model.int8.onnx / tokens.txt）。",
                })
            self._set_state("muted" if self._muted else "listening")
            return
        self._set_state("transcribing")

        def worker():
            try:
                text, elapsed_ms = transcribe_utterance(samples)
            except Exception as exc:
                logger.warning("Voice call ASR failed: %s", exc)
                text, elapsed_ms = "", 0
            self._asrDone.emit(generation, text, elapsed_ms)

        threading.Thread(target=worker, name="firefly-voice-call-asr", daemon=True).start()

    @Slot(int, str, int)
    def _handle_asr_done(self, generation: int, text: str, elapsed_ms: int) -> None:
        if not self._active or generation != self._call_generation:
            return
        text = text.strip()
        if not text:
            self._set_state("muted" if self._muted else "listening", detail="没听清，可以再说一遍")
            return
        if self._server is not None:
            self._server.send_json({
                "type": "transcript",
                "role": "user",
                "text": text,
                "asrMs": elapsed_ms,
                "generation": generation,
            })
        self._set_state("thinking")
        if self.bridge is None or not hasattr(self.bridge, "send_voice_call_turn"):
            self._set_state("listening")
            return
        ok, err, conv_id, msg_id = self.bridge.send_voice_call_turn(text)
        if not ok:
            if self._server is not None:
                self._server.send_json({
                    "type": "notice",
                    "level": "error",
                    "message": err or "无法发送语音消息，请检查模型配置。",
                })
            self._set_state("muted" if self._muted else "listening")
            return
        self._active_conversation_id = conv_id
        self._active_message_id = msg_id

    def on_assistant_stream(self, conversation_id: str, message_id: int, content: str) -> None:
        if not self._active or self._server is None:
            return
        if conversation_id != self._active_conversation_id or message_id != self._active_message_id:
            return
        clean = str(content or "").replace("[[msg]]", " ").strip()
        if clean:
            self._server.send_json({
                "type": "assistant_delta",
                "text": clean,
                "generation": self._call_generation,
            })

    def on_assistant_done(self, conversation_id: str, message_id: int, content: str, error: str = "") -> None:
        if not self._active or self._server is None:
            return
        if conversation_id != self._active_conversation_id or message_id != self._active_message_id:
            return
        if error:
            self._server.send_json({"type": "notice", "level": "error", "message": error})
            self._set_state("muted" if self._muted else "listening")
            return
        clean = str(content or "").replace("[[msg]]", " ").strip()
        self._server.send_json({
            "type": "assistant_done",
            "text": clean,
            "generation": self._call_generation,
        })
        # If TTS isn't configured or nothing was queued, return cleanly to listening.
        tts_cfg = self.voice_controller.settings.effective_config() if self.voice_controller is not None else {}
        if not VoiceSettings.is_provider_configured(tts_cfg):
            self._server.send_json({
                "type": "notice",
                "level": "warn",
                "message": "尚未配置流萤语音合成引擎，本次仅显示文字回复。",
            })
            self._set_state("muted" if self._muted else "listening")
        elif not self._client_playing and self.voice_controller is not None and self.voice_controller._pending_synth == 0:
            self._set_state("muted" if self._muted else "listening")

    def on_memory_updated(self, kind: str) -> None:
        if self._active and self._server is not None and kind == "chat":
            self._server.send_json({"type": "memory_saved"})

    def _on_tts_chunk(self, tts_gen: int, source_id: str, audio: WavAudio) -> None:
        if not self._active or self._server is None:
            return
        self._tts_generation = tts_gen
        self._audio_seq += 1
        wav_bytes = wav_audio_to_bytes(audio)
        self._server.send_audio(self._call_generation, self._audio_seq, wav_bytes)
        if self._state != "speaking":
            self._set_state("speaking")

    def _on_tts_stop(self, tts_gen: int) -> None:
        if not self._active or self._server is None:
            return
        if self._tts_generation and tts_gen != self._tts_generation:
            self._server.send_json({"type": "clear_audio", "generation": self._call_generation})
