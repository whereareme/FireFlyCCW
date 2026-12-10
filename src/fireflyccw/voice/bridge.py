"""QWebChannel bridge exposing voice settings, voice-pack import, engine control, and playback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Signal, Slot

from fireflyccw.voice.launcher import inspect_gptsovits_dir
from fireflyccw.voice.player import VoiceController, infer_voice_mood


class VoiceBridge(QObject):
    changed = Signal(str)
    playbackChanged = Signal(str)
    engineStatusChanged = Signal(str)
    testCompleted = Signal(str)
    weightsCompleted = Signal(str)
    voiceUploadCompleted = Signal(str)

    def __init__(
        self,
        controller: VoiceController,
        parent: QObject | None = None,
        *,
        file_picker: Callable[[str, str, str], str] | None = None,
        folder_picker: Callable[[str, str], str] | None = None,
        open_path: Callable[[str], bool] | None = None,
    ):
        super().__init__(parent)
        self.controller = controller
        self.file_picker = file_picker
        self.folder_picker = folder_picker
        self.open_path = open_path
        self.controller.settingsChanged.connect(self.changed)
        self.controller.stateChanged.connect(self.playbackChanged)
        self.controller.engineStatusChanged.connect(self.engineStatusChanged)
        self.controller.testCompleted.connect(self.testCompleted)
        self.controller.weightsCompleted.connect(self.weightsCompleted)
        self.controller.voiceUploadCompleted.connect(self.voiceUploadCompleted)

    @Slot(result=str)
    def snapshot(self) -> str:
        return json.dumps(self.controller.snapshot(), ensure_ascii=False)

    @Slot(str, result=str)
    def save(self, raw_payload: str) -> str:
        try:
            payload = json.loads(raw_payload) if raw_payload else {}
            snap = self.controller.save_settings(payload)
            return json.dumps({"ok": True, "settings": snap, "message": "语音设置已保存。"}, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"保存语音设置失败：{exc}"}, ensure_ascii=False)

    @Slot(result=str)
    def importVoicePack(self) -> str:
        if self.folder_picker is None:
            return json.dumps({"ok": False, "error": "当前环境不支持选择文件夹。"}, ensure_ascii=False)
        start_dir = str(self.controller.settings.data.get("gptsovits", {}).get("pack_dir") or "")
        picked = self.folder_picker("选择流萤语音包文件夹（含 voice-pack.json）", start_dir) or ""
        if not picked:
            return json.dumps({"ok": False, "cancelled": True}, ensure_ascii=False)
        try:
            result = self.controller.import_voice_pack(picked)
            return json.dumps(result, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"导入语音包失败：{exc}"}, ensure_ascii=False)

    @Slot(str, result=str)
    def pickGptsovitsDir(self, current_path: str) -> str:
        if self.folder_picker is None:
            return json.dumps({"ok": False, "error": "当前环境不支持选择文件夹。"}, ensure_ascii=False)
        start_dir = current_path.strip() if isinstance(current_path, str) else ""
        picked = self.folder_picker("选择 GPT-SoVITS 整合包根目录", start_dir) or ""
        if not picked:
            return json.dumps({"ok": False, "cancelled": True}, ensure_ascii=False)
        info = inspect_gptsovits_dir(picked)
        if not info["valid"]:
            return json.dumps({"ok": False, "info": info, "error": info["error"]}, ensure_ascii=False)
        try:
            was_empty = not bool(self.controller.settings.data.get("gptsovits", {}).get("gptsovits_dir"))
            gs_update: dict[str, object] = {"gptsovits_dir": info["root"]}
            if was_empty:
                gs_update["auto_start_server"] = True
            snap = self.controller.save_settings({"gptsovits": gs_update})
            gpu_hint = "（已检测到 NVIDIA 显卡）" if info["has_cuda"] else "（未检测到 NVIDIA 显卡，将使用 CPU 模式）"
            return json.dumps(
                {
                    "ok": True,
                    "info": info,
                    "settings": snap,
                    "message": f"已识别 GPT-SoVITS 目录{gpu_hint}。",
                },
                ensure_ascii=False,
            )
        except ValueError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def startEngine(self, raw_payload: str) -> str:
        try:
            payload = json.loads(raw_payload) if raw_payload else {}
            overrides = payload if isinstance(payload, dict) and payload else None
            if overrides:
                self.controller.save_settings(overrides)
            result = self.controller.start_engine()
            return json.dumps(result, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)

    @Slot(result=str)
    def stopEngine(self) -> str:
        return json.dumps(self.controller.stop_engine(), ensure_ascii=False)

    @Slot(result=str)
    def refreshEngineStatus(self) -> str:
        cfg = self.controller.settings.effective_config()
        status = self.controller.launcher.status(cfg)
        return json.dumps({"ok": True, "engine": status}, ensure_ascii=False)

    @Slot(str, result=str)
    def startAndTest(self, raw_payload: str) -> str:
        try:
            payload = json.loads(raw_payload) if raw_payload else {}
            if not isinstance(payload, dict):
                raise ValueError("试听参数无效。")
            overrides = payload.get("settings") if isinstance(payload.get("settings"), dict) else None
            if overrides:
                to_save = dict(overrides)
                if payload.get("enable_voice"):
                    to_save["enabled"] = True
                self.controller.save_settings(to_save)
                overrides = None
            text = str(payload.get("text") or "")
            mood = str(payload.get("mood") or "")
            result = self.controller.start_and_test(overrides, text=text, mood=mood)
            return json.dumps(result, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)

    @Slot(result=str)
    def openEngineLog(self) -> str:
        log_path = self.controller.launcher.log_path
        target = log_path if log_path.is_file() else log_path.parent
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            log_path.parent.mkdir(parents=True, exist_ok=True)
            target = log_path.parent
        if self.open_path is None:
            return json.dumps({"ok": False, "error": "当前环境不支持打开日志。"}, ensure_ascii=False)
        ok = bool(self.open_path(str(target)))
        return json.dumps({"ok": ok, "path": str(target)}, ensure_ascii=False)

    @Slot(str, str, str, result=str)
    def speakMessage(self, message_id: str, text: str, mood: str) -> str:
        resolved_mood = mood.strip() if isinstance(mood, str) and mood.strip() else infer_voice_mood("", text)
        result = self.controller.toggle_speak_message(str(message_id or ""), str(text or ""), mood=resolved_mood)
        return json.dumps(result, ensure_ascii=False)

    @Slot(result=str)
    def stop(self) -> str:
        self.controller.stop()
        return json.dumps({"ok": True, "playback": self.controller.playback_state()}, ensure_ascii=False)

    @Slot(str, result=str)
    def testSpeak(self, raw_payload: str) -> str:
        try:
            payload = json.loads(raw_payload) if raw_payload else {}
            if not isinstance(payload, dict):
                raise ValueError("试听参数无效。")
            overrides = payload.get("settings") if isinstance(payload.get("settings"), dict) else None
            text = str(payload.get("text") or "")
            mood = str(payload.get("mood") or "")
            result = self.controller.test_speak(overrides, text=text, mood=mood)
            return json.dumps(result, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def uploadSiliconflowVoice(self, raw_payload: str) -> str:
        try:
            payload = json.loads(raw_payload) if raw_payload else {}
            if not isinstance(payload, dict):
                raise ValueError("上传参数无效。")
            overrides = payload.get("settings") if isinstance(payload.get("settings"), dict) else None
            audio_path = str(payload.get("audio_path") or "")
            prompt_text = str(payload.get("prompt_text") or "")
            custom_name = str(payload.get("custom_name") or "firefly_voice")
            result = self.controller.upload_siliconflow_voice_async(
                overrides,
                audio_path=audio_path,
                prompt_text=prompt_text,
                custom_name=custom_name,
            )
            return json.dumps(result, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def applyWeights(self, raw_payload: str) -> str:
        try:
            payload = json.loads(raw_payload) if raw_payload else {}
            overrides = payload if isinstance(payload, dict) else None
            result = self.controller.apply_weights_async(overrides)
            return json.dumps(result, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)

    @Slot(str, str, result=str)
    def pickFile(self, kind: str, current_path: str) -> str:
        if self.file_picker is None:
            return json.dumps({"ok": False, "path": "", "error": "当前环境不支持文件选择。"}, ensure_ascii=False)
        specs = {
            "audio": ("选择参考音频", "音频文件 (*.wav *.flac *.mp3 *.ogg);;所有文件 (*)"),
            "gpt": ("选择 GPT 权重 (.ckpt)", "GPT 权重 (*.ckpt);;所有文件 (*)"),
            "sovits": ("选择 SoVITS 权重 (.pth)", "SoVITS 权重 (*.pth);;所有文件 (*)"),
        }
        title, file_filter = specs.get(kind, ("选择文件", "所有文件 (*)"))
        start_dir = ""
        if isinstance(current_path, str) and current_path.strip():
            candidate = Path(current_path.strip())
            if candidate.is_dir():
                start_dir = str(candidate)
            elif candidate.parent.is_dir():
                start_dir = str(candidate.parent)
        picked = self.file_picker(title, start_dir, file_filter) or ""
        return json.dumps({"ok": bool(picked), "path": picked}, ensure_ascii=False)

    @Slot(result=str)
    def toggleMute(self) -> str:
        enabled = self.controller.toggle_enabled()
        return json.dumps(
            {"ok": True, "enabled": enabled, "playback": self.controller.playback_state()},
            ensure_ascii=False,
        )
