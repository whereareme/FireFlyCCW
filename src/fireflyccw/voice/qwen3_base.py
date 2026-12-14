"""Local Qwen3-TTS Base bundle adapter, executed in the bundle's Python environment."""

import re


def resolve_qwen3_language(text: str, prompt_lang: str = "") -> str:
    """Use the reference language only to disambiguate Chinese with ASCII tokens."""
    has_kana = bool(re.search(r"[\u3040-\u30ff]", text))
    has_hangul = bool(re.search(r"[\uac00-\ud7af]", text))
    if has_kana and has_hangul:
        return "Auto"
    if has_kana:
        return "Japanese"
    if has_hangul:
        return "Korean"

    han_count = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin_count = len(re.findall(r"[A-Za-z]", text))
    if not han_count:
        return "English" if latin_count else "Auto"
    if not latin_count:
        return "Chinese"
    prompt_lang = prompt_lang.strip().lower()
    if han_count >= latin_count and (not prompt_lang or prompt_lang.startswith(("zh", "all_zh"))):
        return "Chinese"
    return "Auto"


def load_model(path):
    import torch
    from qwen_tts import Qwen3TTSModel

    cuda = torch.cuda.is_available()
    return Qwen3TTSModel.from_pretrained(
        path,
        device_map="cuda:0" if cuda else "cpu",
        dtype=torch.float16 if cuda else torch.float32,
        local_files_only=True,
    )


def synthesize(model, request, output_path):
    import soundfile as sf

    ref = request["reference"]
    if not ref:
        raise ValueError("请先选择包含参考音和台词的语音包。")
    waves, rate = model.generate_voice_clone(
        text=request["text"],
        language=resolve_qwen3_language(request["text"], str(ref.get("prompt_lang") or "")),
        ref_audio=ref["ref_audio_path"],
        ref_text=ref["prompt_text"],
    )
    sf.write(output_path, waves[0], rate, subtype="PCM_16")
