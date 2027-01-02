"""QWebChannel bridge exposing voice settings, voice-pack import, engine control, and playback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable
from uuid import uuid4

from PySide6.QtCore import QObject, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from fireflyccw.voice.local import inspect_bundle, inspect_model
from fireflyccw.voice.player import VoiceController, infer_voice_mood
from fireflyccw.voice.settings import compatible_pack, local_provider, selected_model


class VoiceBridge(QObject):
    changed = Signal(str)
    playbackChanged = Signal(str)
    engineStatusChanged = Signal(str)
    testCompleted = Signal(str)
    previewProgress = Signal(str)
    weightsCompleted = Signal(str)
    voiceUploadCompleted = Signal(str)
    voiceCallActiveChanged = Signal(bool)

    def __init__(
        self,
        controller: VoiceController,
        parent: QObject | None = None,
        *,
        file_picker: Callable[[str, str, str], str] | None = None,
        folder_picker: Callable[[str, str], str] | None = None,
        open_path: Callable[[str], bool] | None = None,
        open_voice_call: Callable[[], None] | None = None,
        is_voice_call_active: Callable[[], bool] | None = None,
    ):
        super().__init__(parent)
        self.controller = controller
        self.file_picker = file_picker
        self.folder_picker = folder_picker
        self.open_path = open_path
        self.open_voice_call_cb = open_voice_call
        self.is_voice_call_active_cb = is_voice_call_active
        self.controller.settingsChanged.connect(self.changed)
        self.controller.stateChanged.connect(self.playbackChanged)
        self.controller.engineStatusChanged.connect(self.engineStatusChanged)
        self.controller.testCompleted.connect(self.testCompleted)
        self.controller.previewProgress.connect(self.previewProgress)
        self.controller.weightsCompleted.connect(self.weightsCompleted)
        self.controller.voiceUploadCompleted.connect(self.voiceUploadCompleted)

    @Slot(result=str)
    def snapshot(self) -> str:
        return json.dumps(self.controller.snapshot(), ensure_ascii=False)

    @Slot(str, result=bool)
    def openVoicePortal(self, page: str) -> bool:
        url = {
            "sf": "https://cloud.siliconflow.cn/account/ak",
            "fish": "https://fish.audio/app/api-keys",
            "voices": "https://fish.audio/app/my-voices/",
        }.get(page)
        return bool(url and QDesktopServices.openUrl(QUrl(url)))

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
        config = self.controller.settings.effective_config()
        voice = config.get("active_voice", config["gptsovits"])
        start_dir = str(Path(voice["pack_dir"]).parent) if voice.get("pack_dir") else ""
        picked = self.folder_picker("选择语音包目录", start_dir) or ""
        if not picked:
            return json.dumps({"ok": False, "cancelled": True}, ensure_ascii=False)
        try:
            result = self.controller.import_voice_pack(picked)
            return json.dumps(result, ensure_ascii=False)
        except ValueError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": f"导入语音包失败：{exc}"}, ensure_ascii=False)

    @Slot(str, bool, bool, result=str)
    def importLocalModel(self, source: str, custom: bool, external_python: bool) -> str:
        data = self.controller.settings.data
        start = self.controller.settings.path.parent / "voice-models"
        current = selected_model(data)
        if current:
            start = Path(current.get("root") or current["path"]).parent
        if not start.is_dir():
            start = Path.home()
        cancelled = json.dumps({"cancelled": True})
        try:
            if source == "folder" and self.folder_picker:
                picked = self.folder_picker("选择本地模型整合包目录", str(start))
            elif source == "file" and self.file_picker:
                filters = "所有模型文件 (*)" if custom else "ONNX 语音模型 (*.onnx)"
                picked = self.file_picker("选择本地语音模型文件", str(start), filters)
            else:
                raise ValueError("当前环境不支持此选择器。")
            if not picked:
                return cancelled
            adapter = python = ""
            if custom:
                if not self.file_picker:
                    raise ValueError("当前环境不支持选择加载脚本。")
                root = Path(picked) if source == "folder" else Path(picked).parent
                adapter = self.file_picker("选择要运行的模型加载脚本", str(root), "Python 脚本 (*.py)")
                if not adapter:
                    return cancelled
                if external_python:
                    python = self.file_picker("选择模型环境中的 Python 解释器", str(root), "Python (python.exe python python3)")
                    if not python:
                        return cancelled
            if source == "folder" and not custom:
                model = inspect_bundle(picked)
            else:
                model = inspect_model(picked, adapter=adapter, python=python)
            models = data["local_models"].copy()
            key = next((k for k, item in models.items() if all(
                item.get(field, "") == model.get(field, "") for field in ("path", "kind", "adapter", "python")
            )), None)
            if key is None:
                key = uuid4().hex
                model.setdefault("engine", model["kind"])
                model.setdefault("use_reference", model["kind"] in ("zipvoice", "gptsovits"))
                previous_pack = current.get("pack_id")
                if previous_pack and compatible_pack(model, data["voice_packs"][previous_pack]):
                    model["pack_id"] = previous_pack
                models[key] = model
            payload = {"provider": local_provider(model), "local_models": models, "local_model_id": key}
            if model["kind"] == "gptsovits" and not data["gptsovits"]["gptsovits_dir"]:
                payload["gptsovits"] = {"auto_start_server": True}
            snap = self.controller.save_settings(payload, allow_registry=True)
            return json.dumps({"ok": True, "settings": snap}, ensure_ascii=False)
        except (ValueError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def removeLocalModel(self, key: str) -> str:
        data = self.controller.settings.data
        models = data["local_models"].copy()
        if not models.pop(key, None):
            return json.dumps({"ok": False, "error": "该模型已移除。"})
        current = data["local_model_id"]
        try:
            snap = self.controller.save_settings({
                "local_models": models,
                "provider": "local_model",
                "local_model_id": next(iter(models), "") if current == key else current,
            }, allow_registry=True)
            return json.dumps({"ok": True, "settings": snap}, ensure_ascii=False)
        except (ValueError, OSError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    @Slot(str, result=str)
    def removeVoicePack(self, key: str) -> str:
        data = self.controller.settings.data
        packs = data["voice_packs"].copy()
        if not packs.pop(key, None):
            return json.dumps({"ok": False, "error": "该语音包已移除。"})
        models = {k: dict(v, pack_id="") if v["pack_id"] == key else v for k, v in data["local_models"].items()}
        try:
            snap = self.controller.save_settings({"voice_packs": packs, "local_models": models}, allow_registry=True)
            return json.dumps({"ok": True, "settings": snap}, ensure_ascii=False)
        except (ValueError, OSError) as exc:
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
            if overrides:
                self.controller.save_settings(overrides)
            result = self.controller.upload_siliconflow_voice_async(
                None,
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

    @Slot(result=bool)
    def openVoiceCall(self) -> bool:
        if self.open_voice_call_cb is None:
            return False
        self.open_voice_call_cb()
        return True

    @Slot(result=bool)
    def isVoiceCallActive(self) -> bool:
        if self.is_voice_call_active_cb is None:
            return False
        return bool(self.is_voice_call_active_cb())

    def notify_voice_call_active(self, active: bool) -> None:
        self.voiceCallActiveChanged.emit(bool(active))
