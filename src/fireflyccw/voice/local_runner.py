"""Standalone child of LocalTTS. Custom environments need only their model's dependencies."""

import json
import os
import runpy
import sys
import wave
from pathlib import Path


def load_sherpa(kind, files):
    import sherpa_onnx as sherpa

    classes = {"vits": sherpa.OfflineTtsVitsModelConfig, "kokoro": sherpa.OfflineTtsKokoroModelConfig,
               "zipvoice": sherpa.OfflineTtsZipvoiceModelConfig}
    engine = sherpa.OfflineTtsModelConfig(**{kind: classes[kind](**files)}, num_threads=4)
    root = Path(files["tokens"]).parent
    # kaldifst uses narrow paths on Windows. Text normalization rules are optional.
    rules = []
    if os.name != "nt" or str(root).isascii():
        for name in ("phone", "date", "number"):
            rules.extend(str(p) for p in root.glob(f"{name}*.fst"))
    config = sherpa.OfflineTtsConfig(model=engine, rule_fsts=",".join(rules))
    if not config.validate():
        raise ValueError("请检查模型目录和配套文件。")
    return sherpa.OfflineTts(config)


def synthesize_sherpa(engine, request, output):
    import numpy as np
    import sherpa_onnx as sherpa

    ref = request["reference"]
    if ref:
        gen = sherpa.GenerationConfig()
        with wave.open(ref["ref_audio_path"], "rb") as source:
            if source.getsampwidth() != 2:
                raise ValueError("ZipVoice 参考音需要 16 位 PCM WAV。")
            samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")[::source.getnchannels()]
            gen.reference_audio = samples.astype(np.float32) / 32768
            gen.reference_sample_rate = source.getframerate()
        gen.reference_text = ref["prompt_text"]
        pack = request.get("voice_pack", {})
        gen.num_steps = pack.get("num_steps", 4)
        if "guidance_scale" in pack:
            gen.extra = {"guidance_scale": str(pack["guidance_scale"])}
        gen.speed = request["speed"]
        audio = engine.generate(request["text"], gen)
    else:
        count = max(1, engine.num_speakers)
        if request["sid"] >= count:
            raise ValueError(f"音色编号超出范围，该模型可用编号为 0 至 {count - 1}。")
        audio = engine.generate(request["text"], sid=request["sid"], speed=request["speed"])
    pcm = np.clip(np.asarray(audio.samples) * 32767, -32768, 32767).astype("<i2").tobytes()
    if not pcm:
        raise ValueError("未生成音频，请检查音色、语言和配套词典。")
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, audio.sample_rate, 0, "NONE", ""))
        stream.writeframes(pcm)


def main():
    # Keep model logs separate from control responses, including native stdout writes.
    channel = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="ascii")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    synthesize = None
    for line in sys.stdin.buffer:
        try:
            job = json.loads(line)
            model = job["model"]
            if synthesize is None:
                if model["kind"] == "python":
                    sys.path.insert(0, str(Path(model["adapter"]).parent))
                    module = runpy.run_path(model["adapter"])
                    if "load_bundle" in module:
                        engine = module["load_bundle"](model["path"], job["request"]["voice_pack"])
                    else:
                        engine = module["load_model"](model["path"])
                    synthesize = module["synthesize"]
                else:
                    engine = load_sherpa(model["kind"], job["files"])
                    synthesize = synthesize_sherpa
            synthesize(engine, job["request"], job["output"])
            error = ""
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:500]
        print("FIREFLY_TTS:" + json.dumps(error), file=channel, flush=True)


if __name__ == "__main__":
    main()
