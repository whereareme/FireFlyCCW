"""Discover user-selected TTS files and manage a single local inference process."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from threading import Event

from PySide6.QtCore import QProcess

from fireflyccw.voice.gptsovits import GPTSoVITSError, WavAudio, parse_wav_pcm
from fireflyccw.voice.launcher import inspect_gptsovits_dir


def inspect_bundle(folder: str) -> dict:
    """Identify a complete runtime folder, never run anything during discovery."""
    root = Path(folder).resolve()
    if not root.is_dir():
        raise ValueError("请选择解压后的模型整合包目录。")
    if not any(root.glob("*.onnx")) and not any((root / f).exists() for f in (
        "tts-engine.json", "api.py", "api_v2.py", "config.json", "runtime", ".venv",
    )):
        dirs = [p for p in root.iterdir() if p.is_dir()]
        if len(dirs) == 1:
            root = dirs[0]

    def member(relative: str) -> Path:
        if not isinstance(relative, str) or not relative.strip():
            raise ValueError("请检查 tts-engine.json 中的文件路径。")
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.exists():
            raise ValueError(f"整合包内找不到文件或目录：{relative}")
        return path

    manifest = root / "tts-engine.json"
    spec = {}
    if manifest.is_file():
        try:
            spec = json.loads(manifest.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"tts-engine.json 格式错误：第 {exc.lineno} 行。") from None
        if not isinstance(spec, dict):
            raise ValueError("tts-engine.json 应为整合包配置对象。")
        if spec.get("voice_mode", "reference") not in ("reference", "custom"):
            raise ValueError("tts-engine.json 的 voice_mode 需为 reference 或 custom。")
    target = member(spec.get("model", "."))
    if not spec:
        for sub in (root, root / "model", root / "models"):
            if (sub / "config.json").is_file():
                try:
                    cfg = json.loads((sub / "config.json").read_text(encoding="utf-8-sig"))
                except ValueError:
                    continue
                if isinstance(cfg, dict) and cfg.get("model_type") == "qwen3_tts" and cfg.get("tts_model_type") == "base":
                    target = sub
                    spec = {"engine": "qwen3-base", "voice_mode": "reference"}
                    break

    if not spec and ((root / "api.py").is_file() or (root / "api_v2.py").is_file()):
        info = inspect_gptsovits_dir(root)
        if not info["valid"]:
            raise ValueError(info["error"])
        return {"kind": "gptsovits", "name": root.name, "path": info["root"]}

    if spec.get("adapter") or spec.get("engine") == "qwen3-base":
        runtime = next((root / f for f in (
            "runtime/python.exe", ".venv/Scripts/python.exe", "venv/Scripts/python.exe",
            "python/python.exe", ".venv/bin/python", "runtime/bin/python",
        ) if (root / f).is_file()), None)
        if spec.get("python"):
            runtime = member(spec["python"])
        adapter = member(spec["adapter"]) if spec.get("adapter") else Path(__file__).with_name("qwen3_base.py")
        result = inspect_model(str(target), adapter=str(adapter), python=str(runtime or ""))
        result["engine"] = spec.get("engine") or root.name
        result["use_reference"] = spec.get("voice_mode", "reference") == "reference"
    else:
        if target.is_dir() and not any(target.glob("*.onnx")):
            raise ValueError("未识别整合包。请选择 GPT-SoVITS、Qwen3-TTS Base、sherpa-onnx 模型目录，或含 tts-engine.json 的自定义整合包。")
        result = inspect_model(str(target))
    result["root"] = str(root)
    result["name"] = spec.get("name") or root.name
    return result


def inspect_model(path: str, *, adapter: str = "", python: str = "") -> dict:
    target = Path(path).resolve()
    if not target.exists():
        raise ValueError("找不到本地模型，请重新选择。")
    root = target if target.is_dir() else target.parent
    if adapter:
        if not Path(adapter).is_file() or Path(adapter).suffix.lower() != ".py":
            raise ValueError("请选择 Python 加载脚本（.py）。")
        if python and not Path(python).is_file():
            raise ValueError("找不到所选 Python 解释器。")
        kind = "python"
    else:
        if target.is_file() and target.suffix.lower() != ".onnx":
            raise ValueError("请选择 ONNX 模型，其他格式请使用自定义加载器。")
        if target.is_dir():
            candidates = [p for p in root.glob("*.onnx") if p.is_file() and not p.name.lower().startswith(("decoder", "vocos", "vocoder"))]
            if not candidates:
                raise ValueError("该目录没有可加载的 ONNX 主模型。其他格式请使用自定义加载器。")
            if len(candidates) != 1:
                raise ValueError("目录内有多个主模型，请点「添加文件」指定其中一个。")
            target = candidates[0]
        if target.name.lower().startswith(("encoder", "decoder", "vocos", "vocoder")):
            if not target.name.lower().startswith("encoder"):
                raise ValueError("请选 ZipVoice 的 encoder 文件或整个文件夹。")
            kind = "zipvoice"
        else:
            kind = "kokoro" if (root / "voices.bin").is_file() else "vits"
        model_files(target, kind)
    name = root.name if target.stem.split(".")[0] in ("model", "encoder") else target.stem
    return {"name": name or target.name, "kind": kind, "path": str(target), "adapter": adapter, "python": python}


def model_files(target: Path, kind: str) -> dict:
    root = target.parent

    def require(*names: str) -> str:
        for name in names:
            if (root / name).is_file():
                return str(root / name)
        raise ValueError(f"模型目录缺少 {' 或 '.join(names)}：{root}")

    tokens = require("tokens.txt")
    if kind == "zipvoice":
        return dict(tokens=tokens, encoder=str(target), decoder=require("decoder" + target.name[7:], "decoder.onnx"),
                    vocoder=require("vocos_24khz.onnx", "vocoder.onnx"),
                    lexicon=require("lexicon.txt") + "," + require("lexicon-en-us.txt"))
    files = {"model": str(target), "tokens": tokens}
    if kind == "kokoro":
        files["voices"] = require("voices.bin")
    lexicons = sorted(root.glob("lexicon*.txt"))
    if lexicons:
        files["lexicon"] = ",".join(map(str, lexicons))
    elif (root / "espeak-ng-data").is_dir():
        files["data_dir"] = str(root / "espeak-ng-data")
    return files


def model_key(model: dict) -> tuple:
    # Invalidate the resident engine and the audio cache after replacing weights in place.
    def stamp(path: str) -> int:
        try:
            return Path(path).stat().st_mtime_ns if path else 0
        except OSError:
            return 0
    return (model["kind"], model["path"], stamp(model["path"]), model["adapter"], stamp(model["adapter"]),
            model["python"], model.get("pack_id"), model.get("voice_pack"))


class LocalTTS:
    """Only the synthesis thread touches this process. Native loader failures stay isolated."""

    def __init__(self):
        self.process = QProcess()
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.key = None

    def close(self) -> None:
        self.key = None
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1500)

    def synthesize(self, text: str, model: dict, reference: dict | None, mood: str, cancel: Event) -> WavAudio:
        key = model_key(model)
        if self.key != key or self.process.state() == QProcess.NotRunning:
            self.close()
            self.process.setWorkingDirectory(model.get("root") or "")
            self.process.start(model["python"] or sys.executable, ["-u", str(Path(__file__).with_name("local_runner.py"))])
            if not self.process.waitForStarted(5000):
                raise GPTSoVITSError("无法启动本地加载器，请检查 Python 解释器。")
            self.key = key
        with tempfile.TemporaryDirectory(prefix="firefly-tts-") as tmp:
            output = Path(tmp) / "speech.wav"
            request = {"text": text, "speed": model["speed"], "sid": model["sid"], "mood": mood, "reference": reference}
            request["voice_pack"] = model.get("voice_pack", {})
            payload = {"model": model, "request": request, "output": str(output)}
            if model["kind"] != "python":
                payload["files"] = model_files(Path(model["path"]), model["kind"])
                voices = request["voice_pack"].get("files", {}).get("voices")
                if model["kind"] == "kokoro" and voices:
                    payload["files"]["voices"] = voices
            self.process.write((json.dumps(payload) + "\n").encode())
            deadline = time.monotonic() + 180
            while not cancel.is_set() and time.monotonic() < deadline:
                if not self.process.canReadLine():
                    if self.process.state() == QProcess.NotRunning:
                        raise GPTSoVITSError("本地推理进程已退出，请检查模型格式、配套文件和 Python 环境。")
                    self.process.waitForReadyRead(80)
                    continue
                line = bytes(self.process.readLine())
                if not line.startswith(b"FIREFLY_TTS:"):
                    continue
                error = json.loads(line.split(b":", 1)[1])
                if error:
                    raise GPTSoVITSError(f"本地合成失败：{error}")
                if not output.is_file():
                    raise GPTSoVITSError("加载器没有生成 WAV 文件。")
                return parse_wav_pcm(output.read_bytes())
            self.close()
            raise GPTSoVITSError("语音合成已取消。" if cancel.is_set() else "本地推理超过 180 秒，请检查模型和设备。")
