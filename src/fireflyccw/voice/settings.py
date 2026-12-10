"""Voice settings persistence for local GPT-SoVITS TTS and Live2D lip sync."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fireflyccw.api_profiles import DATA_ROOT, data_paths

VOICE_SETTINGS_PATH = DATA_ROOT / "voice-settings.json"

ALLOWED_LANGS = (
    "auto",
    "zh",
    "en",
    "ja",
    "ko",
    "yue",
    "all_zh",
    "all_ja",
    "all_yue",
    "all_ko",
    "auto_yue",
)
ALLOWED_SPLIT_METHODS = ("cut0", "cut1", "cut2", "cut3", "cut4", "cut5")
ALLOWED_API_MODES = ("auto", "v2", "v1")
ALLOWED_DEVICES = ("auto", "cuda", "cpu")
ALLOWED_PROVIDERS = ("local_gptsovits", "cloud_fish", "cloud_siliconflow")
ALLOWED_FISH_MODELS = ("s1", "speech-1.6", "speech-1.5")
ALLOWED_CLOUD_FORMATS = ("wav", "pcm")

EMOTION_SLOTS: tuple[tuple[str, str], ...] = (
    ("happy", "开心 / 轻快"),
    ("sad", "难过 / 轻柔"),
    ("angry", "生气 / 倔强"),
    ("thinking", "思考 / 疑惑"),
    ("shy", "害羞 / 撒娇"),
    ("ignite", "坚定 / 燃"),
    ("sweat", "慌张 / 疲惫"),
)
EMOTION_KEYS = frozenset(key for key, _ in EMOTION_SLOTS)

# Map FireFlyCCW Live2D moods to preferred emotion reference slots in fallback order.
# Calm/everyday moods (idle, smile, watch) stay on the gentle default voice instead of
# jumping to high-energy "happy" so screen companion & casual chat sound natural.
MOOD_TO_EMOTION_FALLBACKS: dict[str, tuple[str, ...]] = {
    "happy": ("happy",),
    "smile": (),
    "watch": (),
    "sad": ("sad",),
    "cry": ("sad",),
    "angry": ("angry",),
    "disdain": ("angry",),
    "thinking": ("thinking",),
    "blank": ("thinking",),
    "cute": ("shy",),
    "cat": ("shy",),
    "shy": ("shy",),
    "ignite": ("ignite",),
    "sunglasses": (),
    "sweat": ("sweat", "sad"),
    "idle": (),
}

DEFAULT_TEST_TEXT = "你好呀，能听见我的声音吗？今天也一起加油吧。"


def _default_emotion_refs() -> dict[str, dict[str, str]]:
    return {
        key: {"ref_audio_path": "", "prompt_text": "", "prompt_lang": ""}
        for key, _ in EMOTION_SLOTS
    }


DEFAULTS: dict[str, Any] = {
    "version": 1,
    "provider": "local_gptsovits",
    "enabled": False,
    "auto_play_chat": True,
    "auto_play_companion": True,
    "streaming_sentences": True,
    "volume": 0.85,
    "lip_sync_enabled": True,
    "lip_sync_gain": 1.35,
    "gptsovits": {
        "api_mode": "auto",
        "base_url": "http://127.0.0.1:9880",
        "gptsovits_dir": "",
        "auto_start_server": False,
        "device": "auto",
        "half_precision": True,
        "pack_name": "",
        "pack_dir": "",
        "gpt_weights_path": "",
        "sovits_weights_path": "",
        "ref_audio_path": "",
        "prompt_text": "",
        "prompt_lang": "zh",
        "text_lang": "auto",
        "text_split_method": "cut5",
        "speed_factor": 1.0,
        "top_k": 12,
        "top_p": 0.9,
        "temperature": 0.8,
        "fragment_interval": 0.25,
        "timeout_seconds": 45.0,
        "emotion_refs": _default_emotion_refs(),
    },
    "cloud": {
        "fish_audio": {
            "base_url": "https://api.fish.audio",
            "api_key": "",
            "reference_id": "",
            "model": "s1",
            "speed": 1.0,
            "timeout_seconds": 45.0,
        },
        "siliconflow": {
            "base_url": "https://api.siliconflow.cn/v1",
            "api_key": "",
            "model": "FunAudioLLM/CosyVoice2-0.5B",
            "voice": "FunAudioLLM/CosyVoice2-0.5B:anna",
            "speed": 1.0,
            "response_format": "wav",
            "timeout_seconds": 45.0,
        },
    },
}


def _validate_text(value: Any, *, field_name: str, max_len: int = 2048) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name}必须为文本。")
    cleaned = value.strip()
    if len(cleaned) > max_len or any(ord(ch) < 32 and ch not in ("\t",) for ch in cleaned):
        raise ValueError(f"{field_name}格式无效或长度超限。")
    return cleaned


def _validate_base_url(value: Any, *, default: str = "http://127.0.0.1:9880", label: str = "服务地址") -> str:
    url = _validate_text(value, field_name=label, max_len=512).rstrip("/")
    if not url:
        return default
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{label}必须以 http:// 或 https:// 开头。")
    return url


def _validate_api_key(value: Any, *, label: str = "API Key") -> str:
    if not isinstance(value, str) or len(value) > 8192 or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{label}必须为有效文本，不能包含控制字符。")
    return value.strip()


def _validate_float(value: Any, *, field_name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name}必须为数字。")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name}必须为数字。") from None
    if not (minimum <= number <= maximum):
        raise ValueError(f"{field_name}需在 {minimum} 到 {maximum} 之间。")
    return round(number, 4)


def _validate_int(value: Any, *, field_name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name}必须为整数。")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name}必须为整数。") from None
    if not (minimum <= number <= maximum):
        raise ValueError(f"{field_name}需在 {minimum} 到 {maximum} 之间。")
    return number


def resolve_emotion_reference(config: dict[str, Any], mood: str = "") -> dict[str, str]:
    """Return the effective ref_audio_path, prompt_text, prompt_lang for a mood."""
    gptsovits = config.get("gptsovits") if isinstance(config, dict) else {}
    if not isinstance(gptsovits, dict):
        gptsovits = {}
    default_ref = str(gptsovits.get("ref_audio_path") or "").strip()
    default_prompt = str(gptsovits.get("prompt_text") or "").strip()
    default_lang = str(gptsovits.get("prompt_lang") or "zh").strip() or "zh"
    emotion_refs = gptsovits.get("emotion_refs")
    if isinstance(emotion_refs, dict) and mood:
        normalized_mood = str(mood).strip().lower()
        candidates: list[str] = []
        if normalized_mood in EMOTION_KEYS:
            candidates.append(normalized_mood)
        for slot in MOOD_TO_EMOTION_FALLBACKS.get(normalized_mood, ()):
            if slot not in candidates:
                candidates.append(slot)
        for slot in candidates:
            entry = emotion_refs.get(slot)
            if not isinstance(entry, dict):
                continue
            ref_path = str(entry.get("ref_audio_path") or "").strip()
            if ref_path:
                prompt_text = str(entry.get("prompt_text") or "").strip()
                prompt_lang = str(entry.get("prompt_lang") or "").strip() or default_lang
                return {
                    "ref_audio_path": ref_path,
                    "prompt_text": prompt_text,
                    "prompt_lang": prompt_lang,
                    "emotion_key": slot,
                }
    return {
        "ref_audio_path": default_ref,
        "prompt_text": default_prompt,
        "prompt_lang": default_lang,
        "emotion_key": "default",
    }


class VoiceSettings:
    """Persistent local settings for GPT-SoVITS voice playback."""

    def __init__(self, path: str | Path | None = None, environ: dict[str, str] | None = None):
        self.path = Path(path) if path is not None else data_paths(environ)[1] / "voice-settings.json"
        self.environ = os.environ if environ is None else environ
        self.data = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                self.data = self.updated(DEFAULTS, loaded)
            except (OSError, ValueError, TypeError):
                raise ValueError("本地语音配置无法读取，请检查 voice-settings.json。") from None

    @staticmethod
    def updated(existing: dict[str, Any], payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("语音设置数据无效。")
        data = copy.deepcopy(existing)
        if "version" in payload and (type(payload["version"]) is not int or payload["version"] != 1):
            raise ValueError("语音配置版本无效。")
        if "provider" in payload:
            prov = _validate_text(payload["provider"], field_name="语音引擎", max_len=32).lower()
            if prov not in ALLOWED_PROVIDERS:
                raise ValueError(f"不支持的语音引擎：{prov}。")
            data["provider"] = prov

        for bool_field in (
            "enabled",
            "auto_play_chat",
            "auto_play_companion",
            "streaming_sentences",
            "lip_sync_enabled",
        ):
            if bool_field in payload:
                if type(payload[bool_field]) is not bool:
                    raise ValueError(f"设置项 {bool_field} 必须为布尔值。")
                data[bool_field] = payload[bool_field]

        if "volume" in payload:
            data["volume"] = _validate_float(payload["volume"], field_name="播放音量", minimum=0.0, maximum=1.0)
        if "lip_sync_gain" in payload:
            data["lip_sync_gain"] = _validate_float(
                payload["lip_sync_gain"], field_name="口型灵敏度", minimum=0.2, maximum=3.0
            )

        if "gptsovits" in payload:
            raw_gs = payload["gptsovits"]
            if not isinstance(raw_gs, dict):
                raise ValueError("GPT-SoVITS 配置格式无效。")
            gs = data["gptsovits"]
            if "api_mode" in raw_gs:
                api_mode = _validate_text(raw_gs["api_mode"], field_name="接口协议", max_len=16).lower()
                if api_mode not in ALLOWED_API_MODES:
                    raise ValueError(f"接口协议不支持：{api_mode}。")
                gs["api_mode"] = api_mode
            if "base_url" in raw_gs:
                gs["base_url"] = _validate_base_url(raw_gs["base_url"])
            for bool_gs, label in (
                ("auto_start_server", "随应用自动启停语音引擎"),
                ("half_precision", "半精度推理"),
            ):
                if bool_gs in raw_gs:
                    if type(raw_gs[bool_gs]) is not bool:
                        raise ValueError(f"{label}必须为布尔值。")
                    gs[bool_gs] = raw_gs[bool_gs]
            if "device" in raw_gs:
                dev = _validate_text(raw_gs["device"], field_name="推理设备", max_len=16).lower()
                if dev not in ALLOWED_DEVICES:
                    raise ValueError(f"推理设备不支持：{dev}。")
                gs["device"] = dev
            for path_field, label in (
                ("gptsovits_dir", "GPT-SoVITS 整合包目录"),
                ("pack_name", "语音包名称"),
                ("pack_dir", "语音包目录"),
                ("gpt_weights_path", "GPT 权重路径"),
                ("sovits_weights_path", "SoVITS 权重路径"),
                ("ref_audio_path", "默认参考音频路径"),
            ):
                if path_field in raw_gs:
                    gs[path_field] = _validate_text(raw_gs[path_field], field_name=label, max_len=1024)
            if "prompt_text" in raw_gs:
                gs["prompt_text"] = _validate_text(raw_gs["prompt_text"], field_name="默认参考音频文本", max_len=1000)
            for lang_field, label in (("prompt_lang", "参考音频语言"), ("text_lang", "合成文本语言")):
                if lang_field in raw_gs:
                    lang = _validate_text(raw_gs[lang_field], field_name=label, max_len=32).lower()
                    if lang not in ALLOWED_LANGS:
                        raise ValueError(f"{label}不支持：{lang}。")
                    gs[lang_field] = lang
            if "text_split_method" in raw_gs:
                method = _validate_text(raw_gs["text_split_method"], field_name="文本切分方式", max_len=16)
                if method not in ALLOWED_SPLIT_METHODS:
                    raise ValueError(f"文本切分方式不支持：{method}。")
                gs["text_split_method"] = method
            if "speed_factor" in raw_gs:
                gs["speed_factor"] = _validate_float(
                    raw_gs["speed_factor"], field_name="语速倍率", minimum=0.6, maximum=1.65
                )
            if "top_k" in raw_gs:
                gs["top_k"] = _validate_int(raw_gs["top_k"], field_name="top_k", minimum=1, maximum=100)
            if "top_p" in raw_gs:
                gs["top_p"] = _validate_float(raw_gs["top_p"], field_name="top_p", minimum=0.05, maximum=1.0)
            if "temperature" in raw_gs:
                gs["temperature"] = _validate_float(
                    raw_gs["temperature"], field_name="temperature", minimum=0.05, maximum=2.0
                )
            if "fragment_interval" in raw_gs:
                gs["fragment_interval"] = _validate_float(
                    raw_gs["fragment_interval"], field_name="分段停顿", minimum=0.01, maximum=1.0
                )
            if "timeout_seconds" in raw_gs:
                gs["timeout_seconds"] = _validate_float(
                    raw_gs["timeout_seconds"], field_name="请求超时", minimum=5.0, maximum=180.0
                )

            if "emotion_refs" in raw_gs:
                raw_emotions = raw_gs["emotion_refs"]
                if not isinstance(raw_emotions, dict):
                    raise ValueError("情绪参考音频配置格式无效。")
                merged = gs.get("emotion_refs") if isinstance(gs.get("emotion_refs"), dict) else _default_emotion_refs()
                for key, _ in EMOTION_SLOTS:
                    merged.setdefault(key, {"ref_audio_path": "", "prompt_text": "", "prompt_lang": ""})
                    if key not in raw_emotions:
                        continue
                    item = raw_emotions[key]
                    if not isinstance(item, dict):
                        raise ValueError(f"情绪 {key} 的参考音频配置无效。")
                    entry = dict(merged[key])
                    if "ref_audio_path" in item:
                        entry["ref_audio_path"] = _validate_text(
                            item["ref_audio_path"], field_name=f"情绪({key})参考音频路径", max_len=1024
                        )
                    if "prompt_text" in item:
                        entry["prompt_text"] = _validate_text(
                            item["prompt_text"], field_name=f"情绪({key})参考音频文本", max_len=1000
                        )
                    if "prompt_lang" in item:
                        lang_val = _validate_text(
                            item["prompt_lang"], field_name=f"情绪({key})参考语言", max_len=32
                        ).lower()
                        if lang_val and lang_val not in ALLOWED_LANGS:
                            raise ValueError(f"情绪({key})参考语言不支持：{lang_val}。")
                        entry["prompt_lang"] = lang_val
                    merged[key] = entry
                gs["emotion_refs"] = merged

        if "cloud" in payload:
            raw_cloud = payload["cloud"]
            if not isinstance(raw_cloud, dict):
                raise ValueError("云端 TTS 配置格式无效。")
            cloud = data.setdefault("cloud", copy.deepcopy(DEFAULTS["cloud"]))

            if "fish_audio" in raw_cloud:
                raw_fish = raw_cloud["fish_audio"]
                if not isinstance(raw_fish, dict):
                    raise ValueError("Fish Audio 配置无效。")
                fish = cloud["fish_audio"]
                if "base_url" in raw_fish:
                    fish["base_url"] = _validate_base_url(
                        raw_fish["base_url"], default="https://api.fish.audio", label="Fish Audio 服务地址"
                    )
                if "reference_id" in raw_fish:
                    fish["reference_id"] = _validate_text(raw_fish["reference_id"], field_name="Fish Audio 音色 ID", max_len=256)
                if "model" in raw_fish:
                    model_val = _validate_text(raw_fish["model"], field_name="Fish Audio 模型", max_len=64) or "s1"
                    if model_val not in ALLOWED_FISH_MODELS:
                        raise ValueError(f"不支持的 Fish Audio 模型：{model_val}。")
                    fish["model"] = model_val
                if "speed" in raw_fish:
                    fish["speed"] = _validate_float(raw_fish["speed"], field_name="Fish Audio 语速", minimum=0.5, maximum=2.0)
                if "timeout_seconds" in raw_fish:
                    fish["timeout_seconds"] = _validate_float(
                        raw_fish["timeout_seconds"], field_name="请求超时", minimum=5.0, maximum=180.0
                    )
                clear_fish = raw_fish.get("clear_key", False)
                if type(clear_fish) is not bool:
                    raise ValueError("清除密钥标记必须为布尔值。")
                if clear_fish:
                    fish["api_key"] = ""
                elif "api_key" in raw_fish:
                    key_val = _validate_api_key(raw_fish["api_key"], label="Fish Audio API Key")
                    if key_val:
                        fish["api_key"] = key_val

            if "siliconflow" in raw_cloud:
                raw_sf = raw_cloud["siliconflow"]
                if not isinstance(raw_sf, dict):
                    raise ValueError("硅基流动 TTS 配置无效。")
                sf = cloud["siliconflow"]
                if "base_url" in raw_sf:
                    sf["base_url"] = _validate_base_url(
                        raw_sf["base_url"], default="https://api.siliconflow.cn/v1", label="硅基流动服务地址"
                    )
                if "model" in raw_sf:
                    sf["model"] = _validate_text(raw_sf["model"], field_name="云端语音模型", max_len=256) or "FunAudioLLM/CosyVoice2-0.5B"
                if "voice" in raw_sf:
                    sf["voice"] = _validate_text(raw_sf["voice"], field_name="云端音色 ID", max_len=512)
                if "speed" in raw_sf:
                    sf["speed"] = _validate_float(raw_sf["speed"], field_name="云端语速", minimum=0.25, maximum=4.0)
                if "response_format" in raw_sf:
                    fmt = _validate_text(raw_sf["response_format"], field_name="音频格式", max_len=16).lower() or "wav"
                    if fmt not in ALLOWED_CLOUD_FORMATS:
                        raise ValueError(f"不支持的云端音频格式：{fmt}。")
                    sf["response_format"] = fmt
                if "timeout_seconds" in raw_sf:
                    sf["timeout_seconds"] = _validate_float(
                        raw_sf["timeout_seconds"], field_name="请求超时", minimum=5.0, maximum=180.0
                    )
                clear_sf = raw_sf.get("clear_key", False)
                if type(clear_sf) is not bool:
                    raise ValueError("清除密钥标记必须为布尔值。")
                if clear_sf:
                    sf["api_key"] = ""
                elif "api_key" in raw_sf:
                    key_val = _validate_api_key(raw_sf["api_key"], label="硅基流动 API Key")
                    if key_val:
                        sf["api_key"] = key_val

        return data

    def effective_config(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.updated(self.data, {} if overrides is None else overrides)

    @staticmethod
    def is_provider_configured(config: dict[str, Any]) -> bool:
        provider = str(config.get("provider") or "local_gptsovits")
        if provider == "cloud_fish":
            fish = config.get("cloud", {}).get("fish_audio", {})
            return bool(str(fish.get("api_key") or "").strip() and str(fish.get("reference_id") or "").strip())
        if provider == "cloud_siliconflow":
            sf = config.get("cloud", {}).get("siliconflow", {})
            return bool(
                str(sf.get("api_key") or "").strip()
                and str(sf.get("model") or "").strip()
                and str(sf.get("voice") or "").strip()
            )
        return bool(str(config.get("gptsovits", {}).get("ref_audio_path") or "").strip())

    def snapshot(self) -> dict[str, Any]:
        config = self.effective_config()
        configured = self.is_provider_configured(config)
        # Never expose raw cloud API keys to the WebEngine frontend.
        redacted = copy.deepcopy(config)
        for key in ("fish_audio", "siliconflow"):
            section = redacted["cloud"][key]
            has_key = bool(str(section.pop("api_key", "") or "").strip())
            section["has_key"] = has_key
        redacted["emotion_slots"] = [{"key": key, "label": label} for key, label in EMOTION_SLOTS]
        redacted["configured"] = configured
        return redacted

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = self.updated(self.data, payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".voice-settings-", dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            try:
                os.chmod(temporary, 0o600)
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self.data = data
        return self.snapshot()
