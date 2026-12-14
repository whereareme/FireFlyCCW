"""Regression coverage for language selection on short, already split TTS input."""

import builtins
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from fireflyccw.voice.gptsovits import (
    GPTSoVITSClient,
    resolve_gptsovits_split_method,
    resolve_gptsovits_text_lang,
)
from fireflyccw.voice.player import VoiceAudioCache
from fireflyccw.voice.sanitizer import SentenceStreamSplitter, sanitize_for_tts, split_sentences
from fireflyccw.voice.settings import DEFAULTS


FIRST = "我将，点燃星海。"
SECOND = "这句话我每次念出来，心里都会跟着热一下。"
ADAPTER = Path(__file__).resolve().parents[1] / "src/fireflyccw/voice/qwen3_base.py"


def test_corner_quotes_do_not_reach_synthesis_or_change_sentence_boundaries():
    quoted = f"「{FIRST}」"
    assert sanitize_for_tts(quoted) == FIRST
    assert sanitize_for_tts(f"『{quoted}』") == FIRST
    assert split_sentences(quoted + SECOND) == [FIRST, SECOND]

    splitter = SentenceStreamSplitter()
    assert splitter.feed("「我将，") == []
    assert splitter.feed(quoted[:-1]) == [FIRST]
    assert splitter.flush(quoted + SECOND) == [SECOND]


@pytest.mark.parametrize(("text", "zh", "auto"), [
    (FIRST, "all_zh", "all_zh"),
    ("第 3 次！", "all_zh", "all_zh"),
    ("今天用 TTS。", "zh", "zh"),
    ("Hello!", "zh", "en"),
    ("星海です。", "zh", "auto"),
    ("カナ", "zh", "auto"),
    ("안녕", "zh", "auto"),
    ("中文 ABC 안녕", "zh", "auto"),
    ("123", "zh", "auto"),
])
def test_gptsovits_script_detection(text, zh, auto):
    assert resolve_gptsovits_text_lang(text) == zh
    assert resolve_gptsovits_text_lang(text, "zh") == zh
    assert resolve_gptsovits_text_lang(text, "auto") == auto
    assert resolve_gptsovits_text_lang(text, "") == auto


@pytest.mark.parametrize("lang", ["ja", "en", "ko", "yue", "all_zh", "all_ja", "all_ko", "all_yue", "auto_yue"])
def test_gptsovits_explicit_language(lang):
    assert resolve_gptsovits_text_lang(FIRST, lang) == lang
    assert resolve_gptsovits_text_lang("Hello", lang) == lang


@pytest.mark.parametrize(("text", "expected"), [
    (FIRST, "cut0"),
    ("我将，点燃星海", "cut0"),
    ("  " + "星" * 32 + "  ", "cut0"),
    ("星" * 33, "cut5"),
    ("我将，\n点燃星海。", "cut5"),
    (FIRST + "\n", "cut5"),
    (FIRST + SECOND, "cut5"),
    ("真的？好！", "cut5"),
    ("Yes! OK?", "cut5"),
])
def test_gptsovits_split_method(text, expected):
    assert resolve_gptsovits_split_method(text) == expected
    for method in ("cut0", "cut1", "cut2", "cut3", "cut4"):
        assert resolve_gptsovits_split_method(text, method) == method


@pytest.mark.parametrize(("text", "options", "lang", "split"), [
    (FIRST, {}, "all_zh", "cut0"),
    (FIRST, {"text_lang": "auto", "text_split_method": "cut5"}, "all_zh", "cut0"),
    ("Hello!", {}, "zh", "cut0"),
    ("Hello!", {"text_lang": ""}, "en", "cut0"),
    ("中文 TTS。", {"text_lang": "auto"}, "zh", "cut0"),
    (FIRST + SECOND, {"text_lang": "auto"}, "all_zh", "cut5"),
    (FIRST, {"text_lang": "ja", "text_split_method": "cut2"}, "ja", "cut2"),
])
def test_gptsovits_payloads(text, options, lang, split):
    assert DEFAULTS["gptsovits"]["text_lang"] == "zh"
    config = {"gptsovits": {"ref_audio_path": "ref.wav", "prompt_lang": "zh", **options}}
    client = GPTSoVITSClient()
    v2 = client.build_tts_payload(text, config)
    v1 = client.build_v1_payload(text, config)
    assert v2["text_lang"] == v1["text_language"] == lang
    assert v2["prompt_lang"] == v1["prompt_language"] == "zh"
    assert v2["text_split_method"] == split
    assert "text_split_method" not in v1


@pytest.fixture
def qwen3(monkeypatch):
    original_import = builtins.__import__

    def standalone_import(name, *args, **kwargs):
        if name == "fireflyccw" or name.startswith("fireflyccw."):
            pytest.fail(f"Standalone adapter imported {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", standalone_import)
    return runpy.run_path(str(ADAPTER))


@pytest.mark.parametrize(("text", "prompt_lang", "expected"), [
    (FIRST, "en", "Chinese"),
    ("使用 AI", "", "Chinese"),
    ("今天用 TTS", "zh-CN", "Chinese"),
    ("今天用 TTS", "all_zh", "Chinese"),
    ("今天用 TTS", "en", "Auto"),
    ("用 English", "zh", "Auto"),
    ("Hello!", "zh", "English"),
    ("星海です。", "zh", "Japanese"),
    ("カナ ABC", "", "Japanese"),
    ("星海 안녕", "zh", "Korean"),
    ("かな 안녕", "", "Auto"),
    ("123", "zh", "Auto"),
])
def test_qwen3_language(qwen3, text, prompt_lang, expected):
    assert qwen3["resolve_qwen3_language"](text, prompt_lang) == expected


@pytest.mark.parametrize(("text", "prompt_lang", "expected"), [
    (FIRST, "zh", "Chinese"),
    ("今天用 TTS", "en", "Auto"),
])
def test_qwen3_standalone_synthesis(qwen3, monkeypatch, text, prompt_lang, expected):
    sf = Mock()
    monkeypatch.setitem(sys.modules, "soundfile", sf)
    model = Mock()
    model.generate_voice_clone.return_value = ([b"wave"], 24000)
    ref = {"ref_audio_path": "ref.wav", "prompt_text": "参考", "prompt_lang": prompt_lang}
    qwen3["synthesize"](model, {"text": text, "reference": ref}, "out.wav")
    model.generate_voice_clone.assert_called_once_with(
        text=text, language=expected, ref_audio="ref.wav", ref_text="参考",
    )
    sf.write.assert_called_once_with("out.wav", b"wave", 24000, subtype="PCM_16")


def test_gptsovits_cache_uses_effective_parameters():
    def key(text, lang, split):
        config = {"provider": "local_gptsovits", "gptsovits": {"text_lang": lang, "text_split_method": split}}
        return VoiceAudioCache.cache_key(text, config)

    base = key(FIRST, "zh", "cut5")
    assert base == key(FIRST, "auto", "cut5") == key(FIRST, "all_zh", "cut0")
    assert base != key(FIRST, "ja", "cut5")
    assert base != key(FIRST, "zh", "cut2")
    assert key(FIRST + SECOND, "zh", "cut5") != key(FIRST + SECOND, "zh", "cut0")
    assert key("Hello", "auto", "cut5") != key("Hello", "zh", "cut5")


def test_qwen3_cache_distinguishes_script_policy_from_legacy_python():
    model = {
        "kind": "python", "path": "model", "adapter": str(ADAPTER), "python": "",
        "speed": 1.0, "sid": 0, "use_reference": True,
    }
    config = {
        "provider": "local_model", "local_model_id": "local", "local_models": {"local": model},
        "active_voice": {"prompt_lang": "zh"},
    }
    legacy = VoiceAudioCache.cache_key(FIRST, config)
    model["engine"] = "qwen3-base"
    assert VoiceAudioCache.cache_key(FIRST, config) != legacy
    mixed = VoiceAudioCache.cache_key("今天用 TTS", config)
    config["active_voice"]["prompt_lang"] = "en"
    assert VoiceAudioCache.cache_key("今天用 TTS", config) != mixed
