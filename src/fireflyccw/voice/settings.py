"""Voice provider settings and Live2D lip sync."""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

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
ALLOWED_PROVIDERS = ("local_model", "local_gptsovits", "cloud_fish", "cloud_siliconflow")
ALLOWED_FISH_MODELS = ("s3-pro-free", "s3-pro", "s2-pro", "s1", "speech-1.6", "speech-1.5")
DEFAULT_FISH_MODEL = "s3-pro-free"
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
    "voice_packs": {},
    "local_models": {},
    "local_model_id": "",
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
            "use_reference": False,
            "reference_id": "",
            "model": DEFAULT_FISH_MODEL,
            "speed": 1.0,
            "timeout_seconds": 45.0,
        },
        "siliconflow": {
            "base_url": "https://api.siliconflow.cn/v1",
            "api_key": "",
            "use_reference": False,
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
    gptsovits = config.get("active_voice", config.get("gptsovits")) if isinstance(config, dict) else {}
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


def _update_key(section: dict, raw: dict) -> None:
    if "use_reference" in section and "use_reference" in raw:
        if type(raw["use_reference"]) is not bool:
            raise ValueError("参考音色开关无效。")
        section["use_reference"] = raw["use_reference"]
    clear = raw.get("clear_key", False)
    if type(clear) is not bool:
        raise ValueError("清除密钥标记必须为布尔值。")
    if clear:
        section["api_key"] = ""
    elif "api_key" in raw:
        key = _validate_api_key(raw["api_key"])
        if key:
            section["api_key"] = key


def _model_options(raw: dict) -> dict:
    name = _validate_text(raw.get("name"), field_name="模型名称", max_len=256)
    if not name:
        raise ValueError("请填写模型名称。")
    return {
        "name": name,
        "speed": _validate_float(raw.get("speed", 1), field_name="语速", minimum=0.5, maximum=2),
        "sid": _validate_int(raw.get("sid", 0), field_name="音色编号", minimum=0, maximum=999999),
    }


def _update_gs(gs: dict, raw_gs: dict) -> None:
    if not isinstance(raw_gs, dict):
        raise ValueError("GPT-SoVITS 配置格式无效。")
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


_REFERENCE_FIELDS = ("pack_name", "pack_dir", "ref_audio_path", "prompt_text", "prompt_lang", "emotion_refs")
_WEIGHT_FIELDS = ("gpt_weights_path", "sovits_weights_path")
_PACK_DEFAULTS = ("text_lang", "text_split_method", "speed_factor", "top_k", "top_p", "temperature", "fragment_interval")


def _validate_voice(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("语音包配置无效。")
    voice = {}
    _update_gs(voice, {k: raw[k] for k in _REFERENCE_FIELDS + _WEIGHT_FIELDS + _PACK_DEFAULTS if k in raw})
    if "sid" in raw:
        voice["sid"] = _validate_int(raw["sid"], field_name="音色编号", minimum=0, maximum=999999)
    if "engine" in raw:
        voice["engine"] = _validate_text(raw["engine"], field_name="适用引擎", max_len=128)
    if voice.get("engine") == "zipvoice":
        if "num_steps" in raw:
            voice["num_steps"] = _validate_int(raw["num_steps"], field_name="ZipVoice 采样步数", minimum=1, maximum=32)
        if "guidance_scale" in raw:
            voice["guidance_scale"] = _validate_float(
                raw["guidance_scale"], field_name="ZipVoice 引导强度", minimum=0.1, maximum=10.0
            )
    if "files" in raw:
        if not isinstance(raw["files"], dict):
            raise ValueError("语音包资源列表无效。")
        voice["files"] = {k: _validate_text(v, field_name="语音包文件") for k, v in raw["files"].items()}
    return voice


def compatible_pack(model: dict, pack: dict) -> bool:
    if pack.get("engine") and pack["engine"] != model["engine"]:
        return False
    if model["use_reference"]:
        return bool(pack.get("ref_audio_path"))
    if model["kind"] == "python":
        return bool(pack.get("files") or "sid" in pack or pack.get("pack_dir"))
    return "sid" in pack or (model["kind"] == "kokoro" and "voices" in pack.get("files", {}))


def _validate_model(raw: Any) -> dict:
    if not isinstance(raw, dict) or raw.get("kind") not in ("gptsovits", "vits", "kokoro", "zipvoice", "python"):
        raise ValueError("本地模型类型无效。")
    model = {**_model_options(raw), "kind": raw["kind"]}
    for key in ("path", "adapter", "python"):
        model[key] = _validate_text(raw.get(key, ""), field_name="本地文件路径")
    if not model["path"] or (model["kind"] == "python" and not model["adapter"]):
        raise ValueError("缺少模型路径或加载器。")
    model["engine"] = _validate_text(raw.get("engine") or model["kind"], field_name="整合包类型", max_len=128)
    model["root"] = _validate_text(raw.get("root", ""), field_name="整合包目录")
    model["pack_id"] = _validate_text(raw.get("pack_id", ""), field_name="语音包标识")
    model["manual_voice"] = _validate_voice(raw.get("manual_voice", {}))
    model["use_reference"] = model["kind"] in ("gptsovits", "zipvoice") or (
        model["kind"] == "python" and raw.get("use_reference") is True
    )
    return model


def selected_model(config: dict) -> dict:
    return config.get("local_models", {}).get(config.get("local_model_id"), {})


def local_provider(model: dict) -> str:
    return "local_gptsovits" if model.get("kind") == "gptsovits" else "local_model"


def _upgrade_local_packages(data: dict) -> None:
    """Promote the original GPT directory and the existing voice into separate library entries."""
    gs = data["gptsovits"]
    if gs["gptsovits_dir"]:
        key = uuid4().hex
        data["local_models"][key] = _validate_model({
            "kind": "gptsovits", "name": "GPT-SoVITS", "path": gs["gptsovits_dir"],
        })
        if data["provider"] == "local_gptsovits" or not data["local_model_id"]:
            data["local_model_id"] = key
    if gs["ref_audio_path"]:
        key = uuid4().hex
        pack = {k: copy.deepcopy(gs[k]) for k in _REFERENCE_FIELDS + _WEIGHT_FIELDS}
        pack["pack_name"] = pack["pack_name"] or "原有参考音"
        data["voice_packs"][key] = pack
        for model in data["local_models"].values():
            if model["use_reference"]:
                model["pack_id"] = key


def uses_reference(config: dict) -> bool:
    provider = config.get("provider")
    if provider == "local_model":
        return bool(selected_model(config).get("use_reference"))
    if provider in ("cloud_fish", "cloud_siliconflow"):
        key = "fish_audio" if provider == "cloud_fish" else "siliconflow"
        return bool(config["cloud"][key].get("use_reference"))
    return False


class VoiceSettings:
    """Persistent local settings for voice playback."""

    def __init__(self, path: str | Path | None = None, environ: dict[str, str] | None = None):
        self.path = Path(path) if path is not None else data_paths(environ)[1] / "voice-settings.json"
        self.environ = os.environ if environ is None else environ
        self.data = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                old_provider = loaded.get("provider", "local_gptsovits") if isinstance(loaded, dict) else ""
                self.data = self.updated(DEFAULTS, loaded, allow_registry=True)
                if "voice_packs" not in loaded:
                    self.data["provider"] = old_provider
                    _upgrade_local_packages(self.data)
            except (OSError, ValueError, TypeError):
                raise ValueError("本地语音配置无法读取，请检查 voice-settings.json。") from None

    @staticmethod
    def updated(existing: dict[str, Any], payload: Any, *, allow_registry: bool = False) -> dict[str, Any]:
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

        if "voice_packs" in payload:
            packs = payload["voice_packs"]
            if not allow_registry or not isinstance(packs, dict):
                raise ValueError("请通过文件选择器导入语音包。")
            data["voice_packs"] = {key: _validate_voice(v) for key, v in packs.items()}
        if "local_models" in payload:
            if not allow_registry:
                raise ValueError("请通过文件选择器添加本地模型。")
            models = payload["local_models"]
            if not isinstance(models, dict) or not all(isinstance(k, str) and re.fullmatch(r"[a-f0-9]{32}", k) for k in models):
                raise ValueError("本地模型列表无效。")
            data["local_models"] = {k: _validate_model(v) for k, v in models.items()}
        selected = payload.get("local_model_id", data["local_model_id"])
        if not isinstance(selected, str) or (selected and selected not in data["local_models"]):
            raise ValueError("请选择有效的本地模型。")
        data["local_model_id"] = selected
        model = selected_model(data)
        if model and data["provider"].startswith("local_"):
            data["provider"] = local_provider(model)
        if "voice_pack_id" in payload:
            key = payload["voice_pack_id"]
            if not model or not isinstance(key, str):
                raise ValueError("请先选择模型整合包。")
            if key and (key not in data["voice_packs"] or not compatible_pack(model, data["voice_packs"][key])):
                raise ValueError("语音包与当前整合包不匹配，请选择该引擎支持的语音包。")
            model["pack_id"] = key
        if "voice_packs" in payload or "local_models" in payload:
            for entry in data["local_models"].values():
                if entry["pack_id"] and not compatible_pack(entry, data["voice_packs"].get(entry["pack_id"], {})):
                    entry["pack_id"] = ""
        if "voice_edit" in payload:
            if not model or not isinstance(payload["voice_edit"], dict):
                raise ValueError("请先选择模型整合包。")
            voice = data["voice_packs"].get(model["pack_id"], model["manual_voice"])
            fields = _REFERENCE_FIELDS[2:] + (_WEIGHT_FIELDS if model["kind"] == "gptsovits" else ())
            _update_gs(voice, {k: v for k, v in payload["voice_edit"].items() if k in fields})
            if model["pack_id"] and model["use_reference"] and not voice.get("ref_audio_path"):
                raise ValueError("如需清空语音包的参考音，请改选「手动设置参考音」。")
        if "model_edit" in payload:
            edit = payload["model_edit"]
            if not selected or not isinstance(edit, dict):
                raise ValueError("请先选择模型。")
            model = selected_model(data)
            model.update(_model_options({**model, **edit}))
            if model["kind"] == "python" and "use_reference" in edit:
                model["use_reference"] = edit["use_reference"] is True
                if model["pack_id"] and not compatible_pack(model, data["voice_packs"][model["pack_id"]]):
                    model["pack_id"] = ""

        if "gptsovits" in payload:
            _update_gs(data["gptsovits"], payload["gptsovits"])
            if model.get("kind") == "gptsovits" and model["pack_id"] and not allow_registry and data["provider"] == "local_gptsovits":
                voice = data["voice_packs"][model["pack_id"]]
                for field in _PACK_DEFAULTS:
                    if field in voice and field in payload["gptsovits"]:
                        voice[field] = data["gptsovits"][field]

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
                    ref = _validate_text(raw_fish["reference_id"], field_name="Fish Audio 音色 ID")
                    if "://" in ref:
                        url = urlparse(ref)
                        match = re.search(r"/([0-9a-fA-F]{32})/?$", url.path)
                        if url.hostname not in ("fish.audio", "www.fish.audio") or not match:
                            raise ValueError("请粘贴 Fish Audio 的声音详情页链接，或直接复制音色 ID。")
                        ref = match[1]
                    fish["reference_id"] = _validate_text(ref, field_name="Fish Audio 音色 ID", max_len=256)
                if "model" in raw_fish:
                    model_val = _validate_text(raw_fish["model"], field_name="Fish Audio 模型", max_len=64) or DEFAULT_FISH_MODEL
                    if model_val not in ALLOWED_FISH_MODELS:
                        raise ValueError(f"不支持的 Fish Audio 模型：{model_val}。")
                    fish["model"] = model_val
                if "speed" in raw_fish:
                    fish["speed"] = _validate_float(raw_fish["speed"], field_name="Fish Audio 语速", minimum=0.5, maximum=2.0)
                if "timeout_seconds" in raw_fish:
                    fish["timeout_seconds"] = _validate_float(
                        raw_fish["timeout_seconds"], field_name="请求超时", minimum=5.0, maximum=180.0
                    )
                _update_key(fish, raw_fish)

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
                _update_key(sf, raw_sf)

        return data

    def effective_config(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        config = self.updated(self.data, {} if overrides is None else overrides)
        model = selected_model(config)
        if not model or not config["provider"].startswith("local_"):
            return config
        pack = config["voice_packs"].get(model["pack_id"], model["manual_voice"])
        voice = {k: copy.deepcopy(DEFAULTS["gptsovits"][k]) for k in _REFERENCE_FIELDS + _WEIGHT_FIELDS}
        voice.update(pack)
        config["active_voice"] = voice
        if model["kind"] == "gptsovits":
            gs = config["gptsovits"]
            gs["gptsovits_dir"] = model["path"]
            gs.update({k: v for k, v in voice.items() if k in _REFERENCE_FIELDS + _WEIGHT_FIELDS + _PACK_DEFAULTS})
        else:
            model["sid"] = voice.get("sid", model["sid"])
            model["voice_pack"] = {k: voice[k] for k in ("pack_name", "pack_dir", "files", "sid") if k in voice}
            if model["kind"] == "zipvoice":
                model["voice_pack"].update({k: voice[k] for k in ("num_steps", "guidance_scale") if k in voice})
        return config

    @staticmethod
    def is_provider_configured(config: dict[str, Any]) -> bool:
        provider = str(config.get("provider") or "local_gptsovits")
        if uses_reference(config):
            ref = resolve_emotion_reference(config)
            if not ref["prompt_text"] or not Path(ref["ref_audio_path"]).is_file():
                return False
        if provider == "local_model":
            model = selected_model(config)
            return bool(model and Path(model["path"]).exists())
        if provider == "cloud_fish":
            fish = config.get("cloud", {}).get("fish_audio", {})
            return bool(str(fish.get("api_key") or "").strip())
        if provider == "cloud_siliconflow":
            sf = config.get("cloud", {}).get("siliconflow", {})
            return bool(
                str(sf.get("api_key") or "").strip()
                and str(sf.get("model") or "").strip()
                and (sf.get("use_reference") or str(sf.get("voice") or "").strip())
            )
        return bool(str(config.get("gptsovits", {}).get("ref_audio_path") or "").strip())

    def snapshot(self) -> dict[str, Any]:
        config = self.effective_config()
        configured = self.is_provider_configured(config)
        # Never expose saved API keys to the WebEngine frontend.
        redacted = copy.deepcopy(config)
        for section in redacted["cloud"].values():
            has_key = bool(str(section.pop("api_key", "") or "").strip())
            section["has_key"] = has_key
        model = selected_model(config)
        redacted["voice_packs"] = {
            key: {"name": pack.get("pack_name") or "自定义语音包", "path": pack.get("pack_dir", "")}
            for key, pack in config["voice_packs"].items() if model and compatible_pack(model, pack)
        }
        redacted["emotion_slots"] = [{"key": key, "label": label} for key, label in EMOTION_SLOTS]
        redacted["configured"] = configured
        return redacted

    def save(self, payload: dict[str, Any], *, allow_registry: bool = False) -> dict[str, Any]:
        data = self.updated(self.data, payload, allow_registry=allow_registry)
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
