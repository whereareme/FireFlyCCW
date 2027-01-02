"""GPT-SoVITS api_v2.py HTTP client, WAV PCM parser, and RMS lip-sync calculator."""

from __future__ import annotations

import array
import math
import re
import struct
import threading
from dataclasses import dataclass
from typing import Any

import httpx

from fireflyccw.voice.settings import resolve_emotion_reference


class GPTSoVITSError(RuntimeError):
    """Raised when local GPT-SoVITS synthesis or weight switching fails."""


def resolve_gptsovits_text_lang(text: str, configured: str = "zh") -> str:
    """Avoid automatic language detection for unambiguous Chinese and English."""
    configured = configured or "auto"
    if configured not in ("zh", "auto"):
        return configured
    if re.search(r"[\u3040-\u30ff\uac00-\ud7af]", text):
        return configured

    has_han = bool(re.search(r"[\u4e00-\u9fff]", text))
    has_latin = bool(re.search(r"[A-Za-z]", text))
    if has_han:
        return "zh" if has_latin else "all_zh"
    if configured == "auto" and has_latin:
        return "en"
    return configured


def resolve_gptsovits_split_method(text: str, configured: str = "cut5") -> str:
    """Keep short streamed sentences intact instead of splitting again at commas."""
    if (
        configured == "cut5"
        and "\n" not in text
        and len(text.strip()) <= 32
        and len(re.findall(r"[。！？!?]", text)) <= 1
    ):
        return "cut0"
    return configured


@dataclass(frozen=True)
class WavAudio:
    pcm: bytes
    sample_rate: int
    channels: int
    sample_width: int  # bytes per sample (always normalized to 2 = signed 16-bit LE)


def parse_wav_pcm(wav_bytes: bytes) -> WavAudio:
    """Parse WAV bytes (including streaming 0xFFFFFFFF chunk sizes) into int16 PCM."""
    if not isinstance(wav_bytes, (bytes, bytearray)) or len(wav_bytes) < 44:
        raise GPTSoVITSError("语音服务返回的音频数据过短或格式无效。")
    data = bytes(wav_bytes)
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise GPTSoVITSError("语音服务没有返回有效的 WAV 音频，请确认接口支持 WAV 格式。")

    offset = 12
    total_len = len(data)
    audio_format = 1
    channels = 1
    sample_rate = 32000
    bits_per_sample = 16
    found_fmt = False
    pcm_chunks: list[bytes] = []

    while offset + 8 <= total_len:
        chunk_id = data[offset:offset + 4]
        chunk_size = struct.unpack_from("<I", data, offset + 4)[0]
        payload_start = offset + 8

        if chunk_id == b"fmt ":
            if payload_start + 16 > total_len:
                raise GPTSoVITSError("WAV 音频 fmt 头不完整。")
            audio_format, channels, sample_rate, _byte_rate, _block_align, bits_per_sample = (
                struct.unpack_from("<HHIIHH", data, payload_start)
            )
            found_fmt = True
            advance = chunk_size + (chunk_size % 2)
            offset = payload_start + advance
        elif chunk_id == b"data":
            # Streaming WAV headers frequently set data size to 0 or 0xFFFFFFFF.
            if chunk_size in (0, 0xFFFFFFFF) or payload_start + chunk_size > total_len:
                pcm_chunks.append(data[payload_start:])
                break
            pcm_chunks.append(data[payload_start:payload_start + chunk_size])
            advance = chunk_size + (chunk_size % 2)
            offset = payload_start + advance
        else:
            if chunk_size in (0, 0xFFFFFFFF) and payload_start >= total_len:
                break
            advance = chunk_size + (chunk_size % 2)
            if advance <= 0 or payload_start + advance > total_len:
                break
            offset = payload_start + advance

    if not found_fmt or not pcm_chunks:
        raise GPTSoVITSError("WAV 音频缺少必要的格式或声音数据块。")

    raw_pcm = b"".join(pcm_chunks)
    if channels < 1 or channels > 8 or sample_rate <= 0:
        raise GPTSoVITSError(f"不支持的 WAV 音频参数：{sample_rate}Hz / {channels}声道。")

    # Normalize PCM to signed 16-bit little-endian for uniform playback and RMS calculation.
    if audio_format == 1 and bits_per_sample == 16:
        usable = len(raw_pcm) - (len(raw_pcm) % (2 * channels))
        return WavAudio(pcm=raw_pcm[:usable], sample_rate=sample_rate, channels=channels, sample_width=2)

    if audio_format == 3 and bits_per_sample == 32:
        usable = len(raw_pcm) - (len(raw_pcm) % (4 * channels))
        floats = array.array("f")
        floats.frombytes(raw_pcm[:usable])
        ints = array.array(
            "h",
            (max(-32768, min(32767, int(round(sample * 32767.0)))) for sample in floats),
        )
        return WavAudio(pcm=ints.tobytes(), sample_rate=sample_rate, channels=channels, sample_width=2)

    if audio_format == 1 and bits_per_sample == 8:
        ints = array.array("h", ((byte - 128) * 256 for byte in raw_pcm))
        return WavAudio(pcm=ints.tobytes(), sample_rate=sample_rate, channels=channels, sample_width=2)

    raise GPTSoVITSError(f"暂不支持的 WAV 编码格式（format={audio_format}, bits={bits_per_sample}）。")


def compute_rms_level(pcm_chunk: bytes, *, sample_width: int = 2, gain: float = 1.35) -> float:
    """Compute normalized 0.0..1.0 Live2D mouth openness from a signed int16 PCM slice."""
    if not pcm_chunk or sample_width != 2:
        return 0.0
    usable = len(pcm_chunk) - (len(pcm_chunk) % 2)
    if usable < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_chunk[:usable])
    if not samples:
        return 0.0
    # Downsample step for fast RMS calculation on large slices without losing envelope fidelity.
    step = max(1, len(samples) // 256)
    acc = 0.0
    count = 0
    for idx in range(0, len(samples), step):
        val = samples[idx] / 32768.0
        acc += val * val
        count += 1
    if count == 0:
        return 0.0
    rms = math.sqrt(acc / count)
    if rms < 0.012:
        return 0.0
    # Square-root perceptual curve makes soft speech visibly animate Live2D lips without clipping.
    level = math.sqrt(min(1.0, rms * max(0.2, float(gain)) * 2.2))
    return round(max(0.0, min(1.0, level)), 4)


def _extract_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            parts = [str(payload.get(k)).strip() for k in ("message", "detail", "Exception", "error") if payload.get(k)]
            if parts:
                return " / ".join(parts)
    except ValueError:
        pass
    text = response.text.strip()
    if text:
        return text[:240]
    return f"HTTP {response.status_code}"


class GPTSoVITSClient:
    """HTTP client targeting GPT-SoVITS api_v2.py and api.py (auto-detected)."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport
        self._lock = threading.Lock()
        self._applied_gpt: tuple[str, str] | None = None
        self._applied_sovits: tuple[str, str] | None = None
        self._detected_mode: dict[str, str] = {}

    def _make_client(self, timeout: float) -> httpx.Client:
        # Localhost TTS should bypass system HTTP proxies by default.
        return httpx.Client(
            timeout=httpx.Timeout(connect=min(10.0, timeout), read=timeout, write=min(15.0, timeout), pool=10.0),
            trust_env=False,
            transport=self._transport,
        )

    def reset_weight_cache(self) -> None:
        with self._lock:
            self._applied_gpt = None
            self._applied_sovits = None
            self._detected_mode.clear()

    def _effective_api_mode(self, base_url: str, config: dict[str, Any]) -> str:
        gs = config.get("gptsovits", {})
        configured = str(gs.get("api_mode") or "auto").strip().lower()
        if configured in {"v1", "v2"}:
            return configured
        with self._lock:
            return self._detected_mode.get(base_url, "auto")

    def _apply_weights_v1(
        self,
        client: httpx.Client,
        base_url: str,
        gpt_path: str,
        sovits_path: str,
        *,
        force: bool,
    ) -> list[str]:
        if not gpt_path or not sovits_path:
            return []
        gpt_key = (base_url, gpt_path)
        sovits_key = (base_url, sovits_path)
        with self._lock:
            need = force or self._applied_gpt != gpt_key or self._applied_sovits != sovits_key
        if not need:
            return []
        resp = client.post(
            f"{base_url}/set_model",
            json={"gpt_model_path": gpt_path, "sovits_model_path": sovits_path},
        )
        if resp.status_code != 200:
            raise GPTSoVITSError(f"切换模型权重失败：{_extract_error_detail(resp)}")
        with self._lock:
            self._applied_gpt = gpt_key
            self._applied_sovits = sovits_key
            self._detected_mode[base_url] = "v1"
        return ["GPT", "SoVITS"]

    def apply_weights(
        self,
        config: dict[str, Any],
        *,
        force: bool = False,
    ) -> list[str]:
        """Apply configured GPT / SoVITS weights via api_v2.py or api.py endpoints if set."""
        gs = config.get("gptsovits", {})
        base_url = str(gs.get("base_url") or "http://127.0.0.1:9880").rstrip("/")
        gpt_path = str(gs.get("gpt_weights_path") or "").strip()
        sovits_path = str(gs.get("sovits_weights_path") or "").strip()
        timeout = float(gs.get("timeout_seconds") or 45.0)
        mode = self._effective_api_mode(base_url, config)
        applied: list[str] = []

        if not gpt_path and not sovits_path:
            return applied

        try:
            with self._make_client(timeout) as client:
                if mode == "v1":
                    return self._apply_weights_v1(client, base_url, gpt_path, sovits_path, force=force)

                if gpt_path:
                    key = (base_url, gpt_path)
                    with self._lock:
                        need_gpt = force or self._applied_gpt != key
                    if need_gpt:
                        resp = client.get(f"{base_url}/set_gpt_weights", params={"weights_path": gpt_path})
                        if resp.status_code in (404, 405) and mode == "auto":
                            return self._apply_weights_v1(client, base_url, gpt_path, sovits_path, force=force)
                        if resp.status_code != 200:
                            raise GPTSoVITSError(f"切换 GPT 权重失败：{_extract_error_detail(resp)}")
                        with self._lock:
                            self._applied_gpt = key
                            self._detected_mode[base_url] = "v2"
                        applied.append("GPT")

                if sovits_path:
                    key = (base_url, sovits_path)
                    with self._lock:
                        need_sovits = force or self._applied_sovits != key
                    if need_sovits:
                        resp = client.get(f"{base_url}/set_sovits_weights", params={"weights_path": sovits_path})
                        if resp.status_code in (404, 405) and mode == "auto":
                            return self._apply_weights_v1(client, base_url, gpt_path, sovits_path, force=force)
                        if resp.status_code != 200:
                            raise GPTSoVITSError(f"切换 SoVITS 权重失败：{_extract_error_detail(resp)}")
                        with self._lock:
                            self._applied_sovits = key
                            self._detected_mode[base_url] = "v2"
                        applied.append("SoVITS")
        except httpx.ConnectError:
            raise GPTSoVITSError(
                f"无法连接本地 GPT-SoVITS 服务（{base_url}），请确认已启动 api_v2.py 或 api.py。"
            ) from None
        except httpx.TimeoutException:
            raise GPTSoVITSError(f"切换模型权重超时（>{int(timeout)} 秒）。") from None
        except httpx.HTTPError as exc:
            raise GPTSoVITSError(f"切换模型权重请求失败：{exc}") from None

        return applied

    def build_tts_payload(self, text: str, config: dict[str, Any], *, mood: str = "") -> dict[str, Any]:
        gs = config.get("gptsovits", {})
        ref = resolve_emotion_reference(config, mood=mood)
        if not ref["ref_audio_path"]:
            raise GPTSoVITSError("请先在「设置 → 语音合成」中填写默认参考音频路径。")

        return {
            "text": text,
            "text_lang": resolve_gptsovits_text_lang(text, gs.get("text_lang", "zh")),
            "ref_audio_path": ref["ref_audio_path"],
            "prompt_lang": ref["prompt_lang"],
            "prompt_text": ref["prompt_text"],
            "text_split_method": resolve_gptsovits_split_method(text, gs.get("text_split_method") or "cut5"),
            "speed_factor": float(gs.get("speed_factor") or 1.0),
            "top_k": int(gs.get("top_k") or 15),
            "top_p": float(gs.get("top_p") or 1.0),
            "temperature": float(gs.get("temperature") or 1.0),
            "fragment_interval": float(gs.get("fragment_interval") or 0.25),
            "sample_steps": int(gs.get("sample_steps") or 8),
            "parallel_infer": True,
            "media_type": "wav",
            "streaming_mode": False,
        }

    def build_v1_payload(self, text: str, config: dict[str, Any], *, mood: str = "") -> dict[str, Any]:
        gs = config.get("gptsovits", {})
        ref = resolve_emotion_reference(config, mood=mood)
        if not ref["ref_audio_path"]:
            raise GPTSoVITSError("请先在「设置 → 语音合成」中填写默认参考音频路径。")

        return {
            "refer_wav_path": ref["ref_audio_path"],
            "prompt_text": ref["prompt_text"],
            "prompt_language": ref["prompt_lang"],
            "text": text,
            "text_language": resolve_gptsovits_text_lang(text, gs.get("text_lang", "zh")),
            "top_k": int(gs.get("top_k") or 15),
            "top_p": float(gs.get("top_p") or 1.0),
            "temperature": float(gs.get("temperature") or 1.0),
            "speed": float(gs.get("speed_factor") or 1.0),
            "sample_steps": int(gs.get("sample_steps") or 8),
        }

    def _stream_post(
        self,
        client: httpx.Client,
        url: str,
        payload: dict[str, Any],
        *,
        cancel_event: threading.Event | None,
    ) -> tuple[int, bytes, str]:
        with client.stream("POST", url, json=payload) as resp:
            if resp.status_code != 200:
                resp.read()
                return resp.status_code, b"", _extract_error_detail(resp)
            chunks: list[bytes] = []
            for chunk in resp.iter_bytes(chunk_size=16384):
                if cancel_event is not None and cancel_event.is_set():
                    raise GPTSoVITSError("语音合成已取消。")
                if chunk:
                    chunks.append(chunk)
            return 200, b"".join(chunks), ""

    def synthesize(
        self,
        text: str,
        config: dict[str, Any],
        *,
        mood: str = "",
        cancel_event: threading.Event | None = None,
        ensure_weights: bool = True,
    ) -> WavAudio:
        """Synthesize a single speakable sentence via GPT-SoVITS api_v2.py or api.py."""
        if cancel_event is not None and cancel_event.is_set():
            raise GPTSoVITSError("语音合成已取消。")

        if ensure_weights:
            self.apply_weights(config, force=False)

        if cancel_event is not None and cancel_event.is_set():
            raise GPTSoVITSError("语音合成已取消。")

        gs = config.get("gptsovits", {})
        base_url = str(gs.get("base_url") or "http://127.0.0.1:9880").rstrip("/")
        timeout = float(gs.get("timeout_seconds") or 45.0)
        mode = self._effective_api_mode(base_url, config)

        try:
            with self._make_client(timeout) as client:
                if mode == "v1":
                    status, raw_bytes, err = self._stream_post(
                        client,
                        f"{base_url}/",
                        self.build_v1_payload(text, config, mood=mood),
                        cancel_event=cancel_event,
                    )
                    if status != 200:
                        raise GPTSoVITSError(f"GPT-SoVITS 合成失败：{err}")
                    return parse_wav_pcm(raw_bytes)

                status, raw_bytes, err = self._stream_post(
                    client,
                    f"{base_url}/tts",
                    self.build_tts_payload(text, config, mood=mood),
                    cancel_event=cancel_event,
                )
                if status in (404, 405) and mode == "auto":
                    with self._lock:
                        self._detected_mode[base_url] = "v1"
                    status, raw_bytes, err = self._stream_post(
                        client,
                        f"{base_url}/",
                        self.build_v1_payload(text, config, mood=mood),
                        cancel_event=cancel_event,
                    )
                    if status != 200:
                        raise GPTSoVITSError(f"GPT-SoVITS 合成失败：{err}")
                    return parse_wav_pcm(raw_bytes)

                if status != 200:
                    raise GPTSoVITSError(f"GPT-SoVITS 合成失败：{err}")
                with self._lock:
                    self._detected_mode[base_url] = "v2"
                return parse_wav_pcm(raw_bytes)
        except GPTSoVITSError:
            raise
        except httpx.ConnectError:
            raise GPTSoVITSError(
                f"无法连接本地 GPT-SoVITS 服务（{base_url}），请先启动 api_v2.py 或 api.py。"
            ) from None
        except httpx.TimeoutException:
            raise GPTSoVITSError(f"GPT-SoVITS 语音合成超时（>{int(timeout)} 秒）。") from None
        except httpx.HTTPError as exc:
            raise GPTSoVITSError(f"GPT-SoVITS 请求失败：{exc}") from None
