"""Managed background launcher for local GPT-SoVITS Windows packages."""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PySide6.QtCore import QObject, Signal

logger = logging.getLogger(__name__)


def _parse_host_port(base_url: str) -> tuple[str, int]:
    parsed = urlparse((base_url or "http://127.0.0.1:9880").strip())
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return host, int(port)


def is_port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def has_nvidia_gpu() -> bool:
    return bool(shutil.which("nvidia-smi"))


def inspect_gptsovits_dir(folder: str | Path) -> dict[str, Any]:
    """Inspect a user-selected GPT-SoVITS directory and locate Python + API script."""
    raw_str = str(folder or "").strip()
    if not raw_str:
        return {
            "valid": False,
            "root": "",
            "python_exe": "",
            "script": "",
            "script_kind": "",
            "has_cuda": has_nvidia_gpu(),
            "error": "尚未选择 GPT-SoVITS 整合包目录。",
        }

    candidate = Path(raw_str).expanduser().resolve()
    if not candidate.is_dir():
        return {
            "valid": False,
            "root": str(candidate),
            "python_exe": "",
            "script": "",
            "script_kind": "",
            "has_cuda": has_nvidia_gpu(),
            "error": "所选 GPT-SoVITS 目录不存在。",
        }

    # Support double-nested unzipped folder (e.g. GPT-SoVITS-v4/GPT-SoVITS/).
    roots = [candidate]
    subdirs = [child for child in candidate.iterdir() if child.is_dir()]
    if len(subdirs) == 1:
        roots.append(subdirs[0])

    resolved_root: Path | None = None
    api_v1: Path | None = None
    api_v2: Path | None = None
    for root in roots:
        v1 = root / "api.py"
        v2 = root / "api_v2.py"
        if v1.is_file() or v2.is_file():
            resolved_root = root
            api_v1 = v1 if v1.is_file() else None
            api_v2 = v2 if v2.is_file() else None
            break

    if resolved_root is None:
        return {
            "valid": False,
            "root": str(candidate),
            "python_exe": "",
            "script": "",
            "script_kind": "",
            "has_cuda": has_nvidia_gpu(),
            "error": "该目录中未找到 api.py 或 api_v2.py，请选择 GPT-SoVITS 整合包根目录。",
        }

    py_candidates = (
        resolved_root / "runtime" / "python.exe",
        resolved_root / ".venv" / "Scripts" / "python.exe",
        resolved_root / "venv" / "Scripts" / "python.exe",
        resolved_root / "python" / "python.exe",
        resolved_root / "runtime" / "bin" / "python",
        resolved_root / ".venv" / "bin" / "python",
    )
    python_exe = next((p for p in py_candidates if p.is_file()), None)
    if python_exe is None:
        return {
            "valid": False,
            "root": str(resolved_root),
            "python_exe": "",
            "script": str(api_v1 or api_v2),
            "script_kind": "v1" if api_v1 else "v2",
            "has_cuda": has_nvidia_gpu(),
            "error": "未在目录内找到自带的 Python 环境（runtime/python.exe 或 .venv）。",
        }

    return {
        "valid": True,
        "root": str(resolved_root),
        "python_exe": str(python_exe),
        "api_v1": str(api_v1) if api_v1 else "",
        "api_v2": str(api_v2) if api_v2 else "",
        "script": str(api_v1 or api_v2),
        "script_kind": "v1" if api_v1 else "v2",
        "has_cuda": has_nvidia_gpu(),
        "error": "",
    }


def build_launch_command(info: dict[str, Any], config: dict[str, Any]) -> tuple[list[str], str]:
    """Build the headless subprocess command for GPT-SoVITS api.py or api_v2.py."""
    gs = config.get("gptsovits", {})
    host, port = _parse_host_port(str(gs.get("base_url") or "http://127.0.0.1:9880"))
    api_mode = str(gs.get("api_mode") or "auto").strip().lower()
    device_pref = str(gs.get("device") or "auto").strip().lower()
    use_cuda = (device_pref == "cuda") or (device_pref == "auto" and bool(info.get("has_cuda")))
    device_flag = "cuda" if use_cuda else "cpu"

    use_v2 = (api_mode == "v2" and bool(info.get("api_v2"))) or (not info.get("api_v1") and bool(info.get("api_v2")))
    python_exe = str(info["python_exe"])

    if use_v2:
        cmd = [python_exe, "-I", str(info["api_v2"]), "-a", host, "-p", str(port)]
        return cmd, device_flag

    # Prefer api.py when present: accepts -s / -g / -dr / -dt / -dl directly without editing YAML (works for v2/v3/v4).
    cmd = [python_exe, "-I", str(info["api_v1"])]
    sovits_path = str(gs.get("sovits_weights_path") or "").strip()
    gpt_path = str(gs.get("gpt_weights_path") or "").strip()
    ref_audio = str(gs.get("ref_audio_path") or "").strip()
    prompt_text = str(gs.get("prompt_text") or "").strip()
    prompt_lang = str(gs.get("prompt_lang") or "zh").strip() or "zh"

    if sovits_path:
        cmd.extend(["-s", sovits_path])
    if gpt_path:
        cmd.extend(["-g", gpt_path])
    if ref_audio and prompt_text:
        cmd.extend(["-dr", ref_audio, "-dt", prompt_text, "-dl", prompt_lang])
    cmd.extend(["-d", device_flag, "-a", host, "-p", str(port)])
    if use_cuda and bool(gs.get("half_precision", True)):
        cmd.append("-hp")
    cmd.extend(["-mt", "wav", "-st", "int16"])
    return cmd, device_flag


class GPTSoVITSProcessManager(QObject):
    """Starts, monitors, and cleanly stops a local GPT-SoVITS background service."""

    statusChanged = Signal(str)

    def __init__(self, *, log_dir: Path, parent: QObject | None = None):
        super().__init__(parent)
        self.log_dir = Path(log_dir)
        self.log_path = self.log_dir / "voice-engine.log"
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._log_file = None
        self._state = "stopped"
        self._managed = False
        self._message = "语音引擎未启动"
        self._device = ""
        self._host = "127.0.0.1"
        self._port = 9880
        self._watch_gen = 0
        self._ready_callbacks: list = []

    def _emit_status(self) -> None:
        self.statusChanged.emit(json.dumps(self._snapshot_unlocked(), ensure_ascii=False))

    def _snapshot_unlocked(self) -> dict[str, Any]:
        pid = self._proc.pid if (self._proc is not None and self._proc.poll() is None) else 0
        return {
            "state": self._state,
            "managed": self._managed,
            "pid": pid,
            "host": self._host,
            "port": self._port,
            "device": self._device,
            "message": self._message,
            "log_path": str(self.log_path),
        }

    def is_running(self, config: dict[str, Any] | None = None) -> bool:
        return self.status(config).get("state") in {"running", "external", "starting"}

    def status(self, config: dict[str, Any] | None = None) -> dict[str, Any]:
        if config is not None:
            gs = config.get("gptsovits", {})
            self._host, self._port = _parse_host_port(str(gs.get("base_url") or "http://127.0.0.1:9880"))
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                if self._state != "running" and is_port_open(self._host, self._port):
                    self._state = "running"
                    self._message = f"语音引擎已就绪（{self._device or 'local'} · 端口 {self._port}）"
                return self._snapshot_unlocked()
            # Not managed or process exited: probe if an external GPT-SoVITS server is listening.
            if self._proc is not None and self._proc.poll() is not None:
                self._close_log_unlocked()
                self._proc = None
                self._managed = False
                if self._state in {"starting", "running"}:
                    self._state = "stopped"
                    self._message = "语音引擎已停止"
            if is_port_open(self._host, self._port):
                self._state = "external"
                self._managed = False
                self._message = f"检测到本地语音服务已运行（端口 {self._port}）"
            elif self._state == "external":
                self._state = "stopped"
                self._message = "语音引擎未启动"
            return self._snapshot_unlocked()

    def _close_log_unlocked(self) -> None:
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    def _tail_log(self, max_lines: int = 8) -> str:
        try:
            if not self.log_path.is_file():
                return ""
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(line.strip() for line in lines[-max_lines:] if line.strip())
        except OSError:
            return ""

    def start(self, config: dict[str, Any], *, on_ready=None) -> dict[str, Any]:
        gs = config.get("gptsovits", {})
        host, port = _parse_host_port(str(gs.get("base_url") or "http://127.0.0.1:9880"))
        self._host, self._port = host, port

        # Already running (either managed or external)?
        current = self.status(config)
        if current["state"] in {"running", "external"}:
            if callable(on_ready):
                on_ready(True, current["message"])
            return {"ok": True, "status": current, "message": current["message"]}

        if current["state"] == "starting":
            if callable(on_ready):
                with self._lock:
                    self._ready_callbacks.append(on_ready)
            return {"ok": True, "status": current, "message": "语音引擎正在启动中，请稍候…"}

        info = inspect_gptsovits_dir(str(gs.get("gptsovits_dir") or ""))
        if not info["valid"]:
            with self._lock:
                self._state = "error"
                self._message = info["error"]
                snap = self._snapshot_unlocked()
            self._emit_status()
            if callable(on_ready):
                on_ready(False, info["error"])
            return {"ok": False, "status": snap, "message": info["error"]}

        cmd, device_flag = build_launch_command(info, config)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

        with self._lock:
            stale_proc = self._proc if self._proc is not None and self._proc.poll() is None else None
            if stale_proc is not None:
                self._proc = None
        if stale_proc is not None:
            try:
                self._terminate_process(stale_proc)
            except Exception:
                logger.debug("Failed to terminate stale GPT-SoVITS process", exc_info=True)

        with self._lock:
            self._close_log_unlocked()
            self._log_file = open(self.log_path, "w", encoding="utf-8", errors="replace")
            self._log_file.write(f"[FireFlyCCW] Launching: {' '.join(cmd)}\n")
            self._log_file.flush()
            try:
                env = os.environ.copy()
                env.setdefault("PYTHONIOENCODING", "utf-8")
                self._proc = subprocess.Popen(
                    cmd,
                    cwd=info["root"],
                    stdout=self._log_file,
                    stderr=subprocess.STDOUT,
                    creationflags=creationflags,
                    env=env,
                )
            except OSError as exc:
                self._close_log_unlocked()
                self._state = "error"
                self._message = f"无法启动 GPT-SoVITS：{exc}"
                snap = self._snapshot_unlocked()
                self._emit_status()
                if callable(on_ready):
                    on_ready(False, self._message)
                return {"ok": False, "status": snap, "message": self._message}

            self._managed = True
            self._device = device_flag
            self._state = "starting"
            self._message = f"正在后台启动语音引擎（{device_flag}，首次加载约 10~25 秒）…"
            self._watch_gen += 1
            watch_gen = self._watch_gen
            if callable(on_ready):
                self._ready_callbacks.append(on_ready)
            snap = self._snapshot_unlocked()

        self._emit_status()
        threading.Thread(
            target=self._watch_startup,
            args=(watch_gen, host, port),
            name="firefly-voice-launcher",
            daemon=True,
        ).start()
        return {"ok": True, "status": snap, "message": snap["message"]}

    def _watch_startup(self, watch_gen: int, host: str, port: int, timeout_seconds: float = 95.0) -> None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            with self._lock:
                if watch_gen != self._watch_gen or self._proc is None:
                    return
                exit_code = self._proc.poll()
            if exit_code is not None:
                tail = self._tail_log(5)
                msg = f"语音引擎启动失败（退出码 {exit_code}）。"
                if tail:
                    msg += f" 请查看日志：{self.log_path.name}"
                self._finish_startup(watch_gen, False, msg)
                return
            if is_port_open(host, port, timeout=0.35):
                self._finish_startup(watch_gen, True, f"语音引擎已就绪（{self._device or 'local'} · 端口 {port}）")
                return
            time.sleep(0.45)

        # Terminate the hung startup process so it cannot remain orphaned holding GPU/RAM.
        timed_out_proc = None
        with self._lock:
            if watch_gen == self._watch_gen and self._proc is not None and self._proc.poll() is None:
                timed_out_proc = self._proc
                self._proc = None
                self._close_log_unlocked()
        if timed_out_proc is not None:
            try:
                self._terminate_process(timed_out_proc)
            except Exception:
                logger.debug("Failed to terminate timed-out GPT-SoVITS process", exc_info=True)
        self._finish_startup(
            watch_gen,
            False,
            f"语音引擎启动超时（>{int(timeout_seconds)} 秒），请检查日志：{self.log_path.name}",
        )

    def _finish_startup(self, watch_gen: int, ok: bool, message: str) -> None:
        callbacks = []
        with self._lock:
            if watch_gen != self._watch_gen:
                return
            self._state = "running" if ok else "error"
            self._message = message
            callbacks = list(self._ready_callbacks)
            self._ready_callbacks.clear()
        self._emit_status()
        for cb in callbacks:
            try:
                cb(ok, message)
            except Exception:
                logger.exception("Voice launcher ready callback failed")

    @staticmethod
    def _terminate_process(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        check=False,
                    )
                else:
                    proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._watch_gen += 1
            proc = self._proc
            managed = self._managed
            self._proc = None
            self._managed = False
            callbacks = list(self._ready_callbacks)
            self._ready_callbacks.clear()

        for cb in callbacks:
            try:
                cb(False, "语音引擎已停止。")
            except Exception:
                pass

        if proc is not None and managed:
            try:
                self._terminate_process(proc)
            except Exception:
                logger.debug("Error stopping managed GPT-SoVITS process", exc_info=True)

        with self._lock:
            self._close_log_unlocked()
            self._state = "stopped"
            self._message = "语音引擎已停止"
            snap = self._snapshot_unlocked()
        self._emit_status()
        return {"ok": True, "status": snap, "message": snap["message"]}
