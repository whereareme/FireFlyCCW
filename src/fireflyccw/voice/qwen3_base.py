"""Local Qwen3-TTS Base bundle adapter, executed in the bundle's Python environment."""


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
        language="Auto",
        ref_audio=ref["ref_audio_path"],
        ref_text=ref["prompt_text"],
    )
    sf.write(output_path, waves[0], rate, subtype="PCM_16")
