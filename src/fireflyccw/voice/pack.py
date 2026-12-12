"""Portable voice-pack manifest (voice-pack.json) importer and exporter."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from fireflyccw.voice.settings import ALLOWED_LANGS, EMOTION_SLOTS

VOICE_PACK_FILENAME = "voice-pack.json"

PACK_README_TEMPLATE = """{name} ({version})
=====================================

一、准备本地引擎（GPT-SoVITS {version} Windows 整合包）
本语音包只包含流萤模型权重与情绪参考音频，运行本地语音需额外下载官方 GPT-SoVITS {version} Windows 整合包（含内置 Python 与预训练底模）：
- 官方中文指南（含国内网盘镜像，推荐）：https://www.yuque.com/baicaigongchang1145haoyuangong/ib3g1e
- Hugging Face 官方整合包：https://huggingface.co/lj1995/GPT-SoVITS-windows-package
  （国内加速镜像：https://hf-mirror.com/lj1995/GPT-SoVITS-windows-package）
- GitHub 官方仓库：https://github.com/RVC-Boss/GPT-SoVITS

提示：请选择带 {version} 标识的整合包，并解压到纯英文路径（例如 D:\\GPT-SoVITS-v4），无需手动打开 go-webui.bat。

二、快速上手（3 步）
1. 将本语音包完整解压到任意不含特殊符号的本地目录。
2. 打开 FireFlyCCW 桌面端 → 左下角「设置」→「语音合成」→ 选择「本地模型」：
   - 第 1 步：在「模型整合包」点击「添加整合包…」，选中解压好的 GPT-SoVITS 根目录；
   - 第 2 步：在「语音包」点击「添加语音包…」，选中本文件夹；
   - 第 3 步：点击右上角的试听按钮，首次加载模型约需 10~20 秒，加载完成后即可听见流萤开口说话。
3. 打开「随 FireFlyCCW 自动启停」开关后，以后启动桌宠会自动在后台拉起语音引擎，关闭桌宠自动释放显存。

三、免责声明与版权提示
- 本语音包仅供个人学习、技术研究与桌面陪伴体验使用，严禁用于任何商业用途。
- 严禁将合成语音用于冒充他人、虚假宣传、侮辱诽谤或任何违法违规场景。
- 角色及配音相关权利归原版权方所有，如有侵权请立即联系删除。
"""


def _find_manifest(target: str | Path) -> tuple[Path, Path]:
    """Locate voice-pack.json from a file, folder, or single nested unzipped subfolder."""
    path = Path(target).expanduser().resolve()
    if path.is_file():
        if path.name.lower() != VOICE_PACK_FILENAME:
            raise ValueError(f"请选择语音包文件夹或 {VOICE_PACK_FILENAME} 文件。")
        return path.parent, path
    if not path.is_dir():
        raise ValueError("所选语音包路径不存在。")

    direct = path / VOICE_PACK_FILENAME
    if direct.is_file():
        return path, direct

    # Handle Windows "Extract All" double-nested folder (e.g. pack/pack/voice-pack.json).
    subdirs = [child for child in path.iterdir() if child.is_dir()]
    if len(subdirs) == 1:
        nested = subdirs[0] / VOICE_PACK_FILENAME
        if nested.is_file():
            return subdirs[0], nested

    raise ValueError(f"所选文件夹中未找到 {VOICE_PACK_FILENAME}，请确认已完整解压语音包。")


def _resolve_pack_file(pack_root: Path, relative: Any, *, label: str, required: bool = False) -> str:
    if not isinstance(relative, str) or not relative.strip():
        if required:
            raise ValueError(f"语音包缺少必需文件配置：{label}。")
        return ""
    rel_clean = relative.strip().replace("\\", "/")
    candidate = (pack_root / rel_clean).resolve()
    if not candidate.is_relative_to(pack_root):
        raise ValueError(f"语音包路径越界（不允许指向包外目录）：{label}。")
    if not candidate.is_file():
        raise ValueError(f"语音包内缺少文件（{label}）：{rel_clean}")
    return str(candidate)


def load_voice_pack(folder_or_manifest: str | Path, *, model: dict | None = None) -> dict[str, Any]:
    """Load a portable voice pack and return a VoiceSettings-compatible payload + summary."""
    root = Path(folder_or_manifest).expanduser().resolve()
    try:
        pack_root, manifest_path = _find_manifest(root)
    except ValueError:
        if not root.is_dir():
            raise
        pack_root = root
        if (root / "default.wav").is_file() and (root / "default.txt").is_file():
            raw = {"default_ref": {"audio": "default.wav", "text": (root / "default.txt").read_text(encoding="utf-8-sig").strip()}}
        elif model and model["kind"] == "kokoro" and (root / "voices.bin").is_file():
            raw = {"engine": "kokoro", "files": {"voices": "voices.bin"}}
        elif model and model["kind"] == "python" and not model["use_reference"] and any(root.iterdir()):
            raw = {"engine": model["engine"]}
        else:
            raise ValueError("请选择含 voice-pack.json 的语音包，或包含 default.wav 和 default.txt 的参考音目录。") from None
    else:
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法解析 {VOICE_PACK_FILENAME}：{exc}") from None

    if not isinstance(raw, dict):
        raise ValueError(f"{VOICE_PACK_FILENAME} 内容格式无效。")

    name = str(raw.get("name") or pack_root.name).strip() or pack_root.name
    version_label = str(raw.get("model_version") or raw.get("version") or "").strip()

    engine = str(raw.get("engine") or "").strip()
    if engine and model and engine != model["engine"]:
        raise ValueError(f"该语音包适用于 {engine}，当前整合包使用 {model['engine']}。")
    files = raw.get("files", {})
    if not isinstance(files, dict):
        raise ValueError("语音包 files 需要按名称列出相对路径。")
    assets = {key: _resolve_pack_file(pack_root, value, label=key, required=True) for key, value in files.items()}
    sid = raw.get("speaker_id")
    if sid is not None and (type(sid) is not int or not 0 <= sid <= 999999):
        raise ValueError("语音包 speaker_id 必须是非负整数。")
    models = raw.get("models") if isinstance(raw.get("models"), dict) else {}
    gpt_weights = _resolve_pack_file(
        pack_root,
        models.get("gpt_weights") or raw.get("gpt_weights"),
        label="GPT 权重",
        required=False,
    )
    sovits_weights = _resolve_pack_file(
        pack_root,
        models.get("sovits_weights") or raw.get("sovits_weights"),
        label="SoVITS 权重",
        required=False,
    )

    default_ref_obj = raw.get("default_ref") if isinstance(raw.get("default_ref"), dict) else {}
    default_ref_path = _resolve_pack_file(
        pack_root,
        default_ref_obj.get("audio") or default_ref_obj.get("ref_audio_path"),
        label="默认参考音频",
        required=not model or model["use_reference"],
    )
    default_prompt_text = str(default_ref_obj.get("text") or default_ref_obj.get("prompt_text") or "").strip()
    default_prompt_lang = str(default_ref_obj.get("lang") or default_ref_obj.get("prompt_lang") or "zh").strip().lower()
    if default_prompt_lang not in ALLOWED_LANGS:
        default_prompt_lang = "zh"

    raw_emotions = raw.get("emotion_refs") if isinstance(raw.get("emotion_refs"), dict) else {}
    emotion_refs: dict[str, dict[str, str]] = {}
    configured_emotions = 0
    for key, _ in EMOTION_SLOTS:
        entry = raw_emotions.get(key)
        if not isinstance(entry, dict):
            emotion_refs[key] = {"ref_audio_path": "", "prompt_text": "", "prompt_lang": ""}
            continue
        audio_path = _resolve_pack_file(
            pack_root,
            entry.get("audio") or entry.get("ref_audio_path"),
            label=f"情绪({key})参考音频",
            required=False,
        )
        prompt_text = str(entry.get("text") or entry.get("prompt_text") or "").strip()
        prompt_lang = str(entry.get("lang") or entry.get("prompt_lang") or "").strip().lower()
        if prompt_lang and prompt_lang not in ALLOWED_LANGS:
            prompt_lang = ""
        if audio_path:
            configured_emotions += 1
        emotion_refs[key] = {
            "ref_audio_path": audio_path,
            "prompt_text": prompt_text,
            "prompt_lang": prompt_lang,
        }

    defaults = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    gs_payload: dict[str, Any] = {
        "pack_name": name,
        "pack_dir": str(pack_root),
        "gpt_weights_path": gpt_weights,
        "sovits_weights_path": sovits_weights,
        "ref_audio_path": default_ref_path,
        "prompt_text": default_prompt_text,
        "prompt_lang": default_prompt_lang,
        "emotion_refs": emotion_refs,
    }
    for key in ("text_lang", "text_split_method", "speed_factor", "top_k", "top_p", "temperature", "fragment_interval"):
        if key in defaults:
            gs_payload[key] = defaults[key]

    voice = {**gs_payload, "engine": engine, "files": assets}
    if engine == "zipvoice":
        for key in ("num_steps", "guidance_scale"):
            if key in defaults:
                voice[key] = defaults[key]
    if sid is not None:
        voice["sid"] = sid
    return {
        "voice": voice,
        "payload": {"gptsovits": gs_payload},
        "summary": {
            "name": name,
            "version_label": version_label,
            "pack_dir": str(pack_root),
            "emotion_count": configured_emotions,
            "has_weights": bool(gpt_weights or sovits_weights),
        },
    }


def export_voice_pack(
    config: dict[str, Any],
    destination: str | Path,
    *,
    name: str = "流萤语音包",
    model_version: str = "v4",
    gpt_weights_override: str = "",
    sovits_weights_override: str = "",
) -> dict[str, Any]:
    """Export current voice config, weights, and reference audios into a portable folder."""
    gs = config.get("gptsovits") if isinstance(config, dict) else {}
    if not isinstance(gs, dict):
        raise ValueError("语音配置无效。")

    dest = Path(destination).expanduser().resolve()
    model_dir = dest / "model"
    refs_dir = dest / "refs"
    model_dir.mkdir(parents=True, exist_ok=True)
    refs_dir.mkdir(parents=True, exist_ok=True)

    def copy_asset(src_str: str, target_dir: Path, target_name: str | None = None) -> str:
        if not src_str:
            return ""
        src = Path(src_str).expanduser().resolve()
        if not src.is_file():
            raise ValueError(f"找不到源文件：{src}")
        out_name = target_name or src.name
        dst = target_dir / out_name
        shutil.copy2(src, dst)
        return dst.relative_to(dest).as_posix()

    gpt_src = (gpt_weights_override or str(gs.get("gpt_weights_path") or "")).strip()
    sovits_src = (sovits_weights_override or str(gs.get("sovits_weights_path") or "")).strip()
    gpt_rel = copy_asset(gpt_src, model_dir)
    sovits_rel = copy_asset(sovits_src, model_dir)

    default_ref_src = str(gs.get("ref_audio_path") or "").strip()
    if not default_ref_src:
        raise ValueError("当前未配置默认参考音频，无法导出语音包。")
    default_ext = Path(default_ref_src).suffix.lower() or ".wav"
    default_rel = copy_asset(default_ref_src, refs_dir, f"default{default_ext}")

    raw_emotions = gs.get("emotion_refs") if isinstance(gs.get("emotion_refs"), dict) else {}
    manifest_emotions: dict[str, dict[str, str]] = {}
    exported_emotions = 0
    for key, _ in EMOTION_SLOTS:
        entry = raw_emotions.get(key)
        if not isinstance(entry, dict):
            continue
        src_path = str(entry.get("ref_audio_path") or "").strip()
        if not src_path:
            continue
        ext = Path(src_path).suffix.lower() or ".wav"
        rel = copy_asset(src_path, refs_dir, f"{key}{ext}")
        manifest_emotions[key] = {
            "audio": rel,
            "text": str(entry.get("prompt_text") or "").strip(),
            "lang": str(entry.get("prompt_lang") or gs.get("prompt_lang") or "zh").strip() or "zh",
        }
        exported_emotions += 1

    manifest = {
        "schema_version": 1,
        "name": name,
        "model_version": model_version,
        "models": {
            "gpt_weights": gpt_rel,
            "sovits_weights": sovits_rel,
        },
        "default_ref": {
            "audio": default_rel,
            "text": str(gs.get("prompt_text") or "").strip(),
            "lang": str(gs.get("prompt_lang") or "zh").strip() or "zh",
        },
        "emotion_refs": manifest_emotions,
        "defaults": {
            "text_lang": str(gs.get("text_lang") or "zh"),
            "text_split_method": str(gs.get("text_split_method") or "cut5"),
            "speed_factor": float(gs.get("speed_factor") or 1.0),
            "top_k": int(gs.get("top_k") or 12),
            "top_p": float(gs.get("top_p") or 0.9),
            "temperature": float(gs.get("temperature") or 0.8),
            "fragment_interval": float(gs.get("fragment_interval") or 0.25),
        },
    }
    manifest_path = dest / VOICE_PACK_FILENAME
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (dest / "README.txt").write_text(
        PACK_README_TEMPLATE.format(name=name, version=model_version),
        encoding="utf-8",
    )
    return {
        "pack_dir": str(dest),
        "manifest_path": str(manifest_path),
        "has_weights": bool(gpt_rel or sovits_rel),
        "emotion_count": exported_emotions,
    }
