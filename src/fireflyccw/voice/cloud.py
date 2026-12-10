"""Cloud TTS clients for Fish Audio and SiliconFlow (OpenAI-compatible /audio/speech)."""

from __future__ import annotations

import mimetypes
import re
import threading
from pathlib import Path
from typing import Any

import httpx

from fireflyccw.voice.gptsovits import GPTSoVITSError, WavAudio, _extract_error_detail, parse_wav_pcm


class CloudTTSError(GPTSoVITSError):
    """Raised when a cloud TTS API call or reference upload fails."""


class CloudTTSClient:
    """HTTP client supporting Fish Audio (/v1/tts) and SiliconFlow (/audio/speech)."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport

    def _make_client(self, timeout: float) -> httpx.Client:
        # Cloud APIs respect system proxy settings (trust_env=True).
        return httpx.Client(
            timeout=httpx.Timeout(connect=min(12.0, timeout), read=timeout, write=min(20.0, timeout), pool=10.0),
            trust_env=True,
            transport=self._transport,
        )

    def synthesize_fish(
        self,
        text: str,
        config: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> WavAudio:
        if cancel_event is not None and cancel_event.is_set():
            raise CloudTTSError("语音合成已取消。")

        fish = config.get("cloud", {}).get("fish_audio", {})
        base_url = str(fish.get("base_url") or "https://api.fish.audio").rstrip("/")
        api_key = str(fish.get("api_key") or "").strip()
        reference_id = str(fish.get("reference_id") or "").strip()
        model = str(fish.get("model") or "s1").strip() or "s1"
        speed = float(fish.get("speed") or 1.0)
        timeout = float(fish.get("timeout_seconds") or 45.0)

        if not api_key:
            raise CloudTTSError("请先填写 Fish Audio API Key。")
        if not reference_id:
            raise CloudTTSError("请先填写 Fish Audio 音色 ID（reference_id）。")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "model": model,
        }
        payload = {
            "text": text,
            "reference_id": reference_id,
            "format": "wav",
            "prosody": {"speed": speed, "volume": 0},
        }
        url = f"{base_url}/v1/tts"

        try:
            with self._make_client(timeout) as client:
                with client.stream("POST", url, headers=headers, json=payload) as resp:
                    if resp.status_code != 200:
                        resp.read()
                        raise CloudTTSError(f"Fish Audio 合成失败（HTTP {resp.status_code}）：{_extract_error_detail(resp)}")
                    chunks: list[bytes] = []
                    for chunk in resp.iter_bytes(chunk_size=16384):
                        if cancel_event is not None and cancel_event.is_set():
                            raise CloudTTSError("语音合成已取消。")
                        if chunk:
                            chunks.append(chunk)
        except CloudTTSError:
            raise
        except httpx.ConnectError:
            raise CloudTTSError(f"无法连接 Fish Audio（{base_url}），请检查网络或代理设置。") from None
        except httpx.TimeoutException:
            raise CloudTTSError(f"Fish Audio 请求超时（>{int(timeout)} 秒）。") from None
        except httpx.HTTPError as exc:
            raise CloudTTSError(f"Fish Audio 请求失败：{exc}") from None

        return parse_wav_pcm(b"".join(chunks))

    def synthesize_siliconflow(
        self,
        text: str,
        config: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> WavAudio:
        if cancel_event is not None and cancel_event.is_set():
            raise CloudTTSError("语音合成已取消。")

        sf = config.get("cloud", {}).get("siliconflow", {})
        base_url = str(sf.get("base_url") or "https://api.siliconflow.cn/v1").rstrip("/")
        api_key = str(sf.get("api_key") or "").strip()
        model = str(sf.get("model") or "FunAudioLLM/CosyVoice2-0.5B").strip()
        voice = str(sf.get("voice") or "").strip()
        speed = float(sf.get("speed") or 1.0)
        response_format = str(sf.get("response_format") or "wav").strip().lower() or "wav"
        timeout = float(sf.get("timeout_seconds") or 45.0)

        if not api_key:
            raise CloudTTSError("请先填写硅基流动 API Key。")
        if not model:
            raise CloudTTSError("请先填写云端语音模型 ID。")
        if not voice:
            raise CloudTTSError("请先填写云端音色 ID / URI。")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "input": text,
            "voice": voice,
            "response_format": response_format,
            "speed": speed,
        }
        if response_format == "wav":
            payload["sample_rate"] = 32000
        elif response_format == "pcm":
            payload["sample_rate"] = 24000

        url = f"{base_url}/audio/speech"

        try:
            with self._make_client(timeout) as client:
                with client.stream("POST", url, headers=headers, json=payload) as resp:
                    if resp.status_code != 200:
                        resp.read()
                        raise CloudTTSError(f"云端 TTS 合成失败（HTTP {resp.status_code}）：{_extract_error_detail(resp)}")
                    chunks: list[bytes] = []
                    for chunk in resp.iter_bytes(chunk_size=16384):
                        if cancel_event is not None and cancel_event.is_set():
                            raise CloudTTSError("语音合成已取消。")
                        if chunk:
                            chunks.append(chunk)
        except CloudTTSError:
            raise
        except httpx.ConnectError:
            raise CloudTTSError(f"无法连接云端 TTS 服务（{base_url}），请检查网络或服务地址。") from None
        except httpx.TimeoutException:
            raise CloudTTSError(f"云端 TTS 请求超时（>{int(timeout)} 秒）。") from None
        except httpx.HTTPError as exc:
            raise CloudTTSError(f"云端 TTS 请求失败：{exc}") from None

        raw_bytes = b"".join(chunks)
        if response_format == "pcm":
            usable = len(raw_bytes) - (len(raw_bytes) % 2)
            if usable < 2:
                raise CloudTTSError("云端 TTS 返回的 PCM 音频为空。")
            return WavAudio(pcm=raw_bytes[:usable], sample_rate=24000, channels=1, sample_width=2)
        return parse_wav_pcm(raw_bytes)

    def upload_siliconflow_voice(
        self,
        config: dict[str, Any],
        *,
        audio_path: str,
        prompt_text: str,
        custom_name: str = "firefly_voice",
    ) -> str:
        """Upload a local reference audio clip to SiliconFlow and return its custom voice URI."""
        sf = config.get("cloud", {}).get("siliconflow", {})
        base_url = str(sf.get("base_url") or "https://api.siliconflow.cn/v1").rstrip("/")
        api_key = str(sf.get("api_key") or "").strip()
        model = str(sf.get("model") or "FunAudioLLM/CosyVoice2-0.5B").strip()
        timeout = float(sf.get("timeout_seconds") or 45.0)

        if not api_key:
            raise CloudTTSError("请先填写硅基流动 API Key。")
        path = Path(str(audio_path or "")).expanduser().resolve()
        if not path.is_file():
            raise CloudTTSError("请先选择有效的本地参考音频文件（.wav / .mp3）。")
        text_clean = str(prompt_text or "").strip()
        if not text_clean:
            raise CloudTTSError("请填写该段参考音频对应的文字内容。")

        safe_name = re.sub(r"[^A-Za-z0-9_-]", "_", str(custom_name or "firefly_voice").strip())[:48] or "firefly_voice"
        mime = mimetypes.guess_type(str(path))[0] or "audio/wav"
        url = f"{base_url}/uploads/audio/voice"

        try:
            audio_bytes = path.read_bytes()
        except OSError as exc:
            raise CloudTTSError(f"无法读取本地参考音频：{exc}") from None

        try:
            with self._make_client(timeout) as client:
                resp = client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    data={"model": model, "customName": safe_name, "text": text_clean},
                    files={"file": (path.name, audio_bytes, mime)},
                )
        except httpx.ConnectError:
            raise CloudTTSError(f"无法连接硅基流动服务（{base_url}）。") from None
        except httpx.TimeoutException:
            raise CloudTTSError(f"上传参考音频超时（>{int(timeout)} 秒）。") from None
        except httpx.HTTPError as exc:
            raise CloudTTSError(f"上传参考音频失败：{exc}") from None

        if resp.status_code != 200:
            raise CloudTTSError(f"上传参考音频失败（HTTP {resp.status_code}）：{_extract_error_detail(resp)}")

        try:
            data = resp.json()
        except ValueError:
            raise CloudTTSError("硅基流动返回的音色 URI 格式无效。") from None

        uri = str((data.get("uri") if isinstance(data, dict) else "") or "").strip()
        if not uri:
            raise CloudTTSError("硅基流动未返回有效的音色 URI。")
        return uri
