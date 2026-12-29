"""Permission-aware background shell processes for code mode."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from langchain_core.tools import tool
from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt

from .permissions import SessionPermissionState, classify_command_risk, normalize_prefix
from .shell import (
    MAX_OUTPUT_BYTES,
    _decode_shell_output,
    kill_process_tree,
    redact_sensitive_text,
    sanitize_env,
)
from .tools import resolve_path

MAX_CONCURRENT_TASKS = 6


@dataclass
class _BackgroundTask:
    task_id: str
    command: str
    cwd: str
    proc: subprocess.Popen
    started: float
    reader: threading.Thread | None = None
    output: bytearray = field(default_factory=bytearray)
    truncated: bool = False
    output_lock: threading.Lock = field(default_factory=threading.Lock)
    status: str = "running"
    exit_code: int | None = None
    ended: float | None = None


class BackgroundProcessManager:
    """Thread-safe, session-scoped manager for bounded background processes."""

    def __init__(self, max_tasks: int = MAX_CONCURRENT_TASKS, max_output_bytes: int = MAX_OUTPUT_BYTES):
        try:
            max_tasks = int(max_tasks)
            max_output_bytes = int(max_output_bytes)
        except (TypeError, ValueError) as error:
            raise ValueError("任务和输出上限必须是整数。") from error
        if max_tasks < 1:
            raise ValueError("max_tasks 必须大于 0。")
        if max_output_bytes < 0:
            raise ValueError("max_output_bytes 不能小于 0。")
        self.max_tasks = max_tasks
        self.max_output_bytes = max_output_bytes
        self._lock = threading.Lock()
        self._tasks: dict[str, _BackgroundTask] = {}

    @staticmethod
    def _command_args(command: str) -> tuple[list[str], int, bool]:
        if os.name == "nt":
            prefix = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "$OutputEncoding = [System.Text.Encoding]::UTF8; "
            )
            return (
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", prefix + command],
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                False,
            )
        return ["/bin/sh", "-c", command], 0, True

    def _refresh_unlocked(self, task: _BackgroundTask) -> None:
        if task.status != "running":
            return
        exit_code = task.proc.poll()
        if exit_code is not None:
            task.exit_code = exit_code
            task.status = "completed" if exit_code == 0 else "failed"
            task.ended = task.ended or time.monotonic()

    def _snapshot_unlocked(self, task: _BackgroundTask, tail_chars: int | None = None) -> dict:
        with task.output_lock:
            output = redact_sensitive_text(_decode_shell_output(bytes(task.output)))
            truncated = task.truncated
        encoded = output.encode("utf-8")
        if len(encoded) > self.max_output_bytes:
            output = encoded[-self.max_output_bytes:].decode("utf-8", errors="ignore") if self.max_output_bytes else ""
            truncated = True
        if tail_chars is not None and tail_chars > 0 and len(output) > tail_chars:
            output = output[-tail_chars:]
            truncated = True
        end = task.ended or time.monotonic()
        return {
            "task_id": task.task_id,
            "pid": task.proc.pid,
            "command": task.command,
            "cwd": task.cwd,
            "status": task.status,
            "exit_code": task.exit_code,
            "duration_ms": int((end - task.started) * 1000),
            "output": output,
            "truncated": truncated,
        }

    def _read_output(self, task: _BackgroundTask) -> None:
        stream = task.proc.stdout
        if stream is None:
            return
        try:
            fd = stream.fileno()
        except (OSError, ValueError, AttributeError):
            fd = None
        try:
            while True:
                if fd is not None:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                else:
                    chunk = stream.read(4096)
                if not chunk:
                    break
                with task.output_lock:
                    if self.max_output_bytes <= 0:
                        task.truncated |= bool(chunk)
                        task.output.clear()
                    else:
                        combined = bytes(task.output) + chunk
                        if len(combined) > self.max_output_bytes:
                            task.output.clear()
                            task.output.extend(combined[-self.max_output_bytes:])
                            task.truncated = True
                        else:
                            task.output.extend(chunk)
        finally:
            try:
                stream.close()
            except OSError:
                pass
            with self._lock:
                self._refresh_unlocked(task)

    def start(
        self,
        command: str,
        *,
        workspace_root: Path,
        cwd: str = "",
        startup_wait: float = 0.8,
    ) -> dict:
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise ValueError("命令不能为空且不能包含空字节。")
        risk = classify_command_risk(command)
        if risk.get("blocked"):
            raise ValueError(f"命令被禁止：{risk.get('reason') or '危险命令'}")
        root = Path(workspace_root)
        target_cwd = resolve_path(root, cwd)
        if not target_cwd.is_dir():
            raise ValueError("工作目录必须是工作区内的已有目录。")
        try:
            startup_wait = max(0.0, float(startup_wait))
        except (TypeError, ValueError):
            startup_wait = 0.8

        args, creationflags, start_new_session = self._command_args(command)
        started = time.monotonic()
        with self._lock:
            for existing in self._tasks.values():
                self._refresh_unlocked(existing)
            running = sum(existing.status == "running" for existing in self._tasks.values())
            if running >= self.max_tasks:
                raise ValueError(f"后台任务已达到并发上限（{self.max_tasks}）。")
            proc = subprocess.Popen(
                args,
                cwd=str(target_cwd),
                env=sanitize_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=creationflags,
                start_new_session=start_new_session,
            )
            task = _BackgroundTask(
                task_id=uuid4().hex[:12],
                command=command,
                cwd=str(target_cwd),
                proc=proc,
                started=started,
            )
            reader = threading.Thread(
                target=self._read_output,
                args=(task,),
                name="firefly-background-reader",
                daemon=True,
            )
            task.reader = reader
            self._tasks[task.task_id] = task
            self._evict_finished_unlocked()
        reader.start()

        deadline = time.monotonic() + startup_wait
        done = False
        while time.monotonic() < deadline:
            with self._lock:
                self._refresh_unlocked(task)
                done = task.status != "running"
            if done:
                break
            time.sleep(0.05)
        with self._lock:
            self._refresh_unlocked(task)
            done = task.status != "running"
        if done and reader.is_alive():
            reader.join(timeout=1)
        with self._lock:
            self._refresh_unlocked(task)
            return self._snapshot_unlocked(task)

    def check(self, task_id: str, *, tail_chars: int = 8000) -> dict:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            self._refresh_unlocked(task)
            try:
                tail_chars = int(tail_chars)
            except (TypeError, ValueError):
                tail_chars = 8000
            return self._snapshot_unlocked(task, tail_chars=tail_chars)

    def _evict_finished_unlocked(self, max_finished: int = 32) -> None:
        finished = [
            (task.ended or task.started, tid)
            for tid, task in self._tasks.items()
            if task.status != "running"
        ]
        if len(finished) <= max_finished:
            return
        finished.sort()
        for _ts, tid in finished[: len(finished) - max_finished]:
            self._tasks.pop(tid, None)

    def stop(self, task_id: str) -> dict:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            self._refresh_unlocked(task)
            should_kill = task.status == "running"
            proc = task.proc
            reader = task.reader
        if should_kill:
            kill_process_tree(proc)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            with self._lock:
                task.exit_code = proc.returncode
                task.status = "stopped"
                task.ended = task.ended or time.monotonic()
        if reader is not None:
            reader.join(timeout=1)
        with self._lock:
            self._refresh_unlocked(task)
            self._evict_finished_unlocked()
            return self._snapshot_unlocked(task)

    def list_tasks(self) -> list[dict]:
        with self._lock:
            for task in self._tasks.values():
                self._refresh_unlocked(task)
            return [
                {
                    key: value
                    for key, value in self._snapshot_unlocked(task).items()
                    if key != "output" and key != "truncated"
                }
                for task in self._tasks.values()
            ]

    def shutdown_all(self) -> None:
        with self._lock:
            task_ids = list(self._tasks)
        for task_id in task_ids:
            try:
                self.stop(task_id)
            except KeyError:
                continue
        with self._lock:
            self._tasks.clear()


def _format_result(result: dict, *, include_output: bool = True) -> str:
    text = (
        f"任务：{result['task_id']}\n"
        f"PID：{result['pid']}\n"
        f"状态：{result['status']}\n"
        f"退出码：{result['exit_code']}\n"
        f"耗时：{result['duration_ms']} ms\n"
        f"工作目录：{result['cwd']}"
    )
    if include_output:
        text += f"\n输出：\n{result['output'] or '（无输出）'}"
        if result["truncated"]:
            text += "\n输出已截断。"
    return text


def background_shell_tools(
    workspace_root: Path,
    *,
    permission_state: SessionPermissionState,
    manager: BackgroundProcessManager | None = None,
    on_command_event: Callable[[dict], None] | None = None,
) -> list:
    """Bind permission-aware background shell tools to one workspace."""
    root = resolve_path(workspace_root)
    manager = manager or BackgroundProcessManager()

    def emit(event: dict) -> None:
        if on_command_event is None:
            return
        try:
            on_command_event(event)
        except Exception:
            pass

    def command_event(call_id: str, command: str, cwd: str, status: str, **extra) -> None:
        emit({
            "call_id": call_id,
            "command": command,
            "cwd": cwd,
            "status": status,
            "background": True,
            "timestamp": time.time(),
            **extra,
        })

    @tool
    def start_background_command(command: str, cwd: str = "", reason: str = "") -> str:
        """Start one approved shell command in the background."""
        call_id = uuid4().hex[:12]
        try:
            target_cwd = resolve_path(root, cwd)
            if not target_cwd.is_dir():
                raise ValueError("工作目录必须是工作区内的已有目录。")
            rel_cwd = target_cwd.relative_to(root).as_posix() or "."
        except (OSError, ValueError) as error:
            command_event(call_id, str(command), str(cwd), "denied", reason=str(error))
            return f"命令已拒绝：{error}"

        risk = classify_command_risk(command)
        if risk["blocked"]:
            command_event(call_id, command, rel_cwd, "denied", risk=risk, reason=risk["reason"])
            return f"命令已拒绝：{risk['reason']}"

        approved, _ = permission_state.is_auto_approved(command, risk)
        if not approved:
            approval = {
                "kind": "command_approval",
                "call_id": call_id,
                "command": command,
                "cwd": rel_cwd,
                "reason": str(reason or "").strip()[:300],
                "risk": risk,
                "suggested_prefix": normalize_prefix(command) or "",
            }
            try:
                decision = interrupt(approval)
            except GraphInterrupt:
                command_event(call_id, command, rel_cwd, "pending_approval", risk=risk)
                raise
            if isinstance(decision, bool):
                action, note, selected_prefix = ("allow_once" if decision else "deny"), "", ""
            elif isinstance(decision, dict):
                call_id = str(decision.get("call_id") or call_id)
                action = str(decision.get("action", "deny"))
                note = str(decision.get("note", "") or "").strip()
                selected_prefix = str(decision.get("prefix", "") or "")
            else:
                action, note, selected_prefix = "deny", "", ""
            if action == "allow_prefix":
                permission_state.record_decision("allow_prefix", command, selected_prefix)
            if action not in {"allow_once", "allow_prefix"}:
                command_event(call_id, command, rel_cwd, "denied", risk=risk, note=note)
                return "命令已拒绝。" + (f" 原因：{note}" if note else "")

        try:
            result = manager.start(command, workspace_root=root, cwd=rel_cwd)
        except ValueError as error:
            command_event(call_id, command, rel_cwd, "denied", risk=risk, reason=str(error))
            return f"后台命令已拒绝：{error}"
        except OSError as error:
            command_event(call_id, command, rel_cwd, "failed", risk=risk, reason=str(error))
            return f"后台命令启动失败：{error}"

        event = dict(result)
        event["risk"] = risk
        event.pop("status", None)
        event.pop("cwd", None)
        event.pop("command", None)
        command_event(call_id, command, rel_cwd, result["status"], **event)
        return _format_result(result)

    @tool
    def check_background_command(task_id: str, tail_chars: int = 8000) -> str:
        """Check a background command and return its recent output."""
        try:
            return _format_result(manager.check(task_id, tail_chars=tail_chars))
        except KeyError:
            return f"未找到后台任务：{task_id}"

    @tool
    def stop_background_command(task_id: str) -> str:
        """Stop a background command and return its final state."""
        try:
            result = manager.stop(task_id)
        except KeyError:
            return f"未找到后台任务：{task_id}"
        command_event(
            result["task_id"],
            result["command"],
            result["cwd"],
            result["status"],
            task_id=result["task_id"],
            pid=result["pid"],
            output=result["output"],
            truncated=result["truncated"],
            exit_code=result["exit_code"],
            duration_ms=result["duration_ms"],
        )
        return _format_result(result)

    @tool
    def list_background_commands() -> str:
        """List all background commands in creation order."""
        tasks = manager.list_tasks()
        if not tasks:
            return "暂无后台任务。"
        return "\n\n".join(_format_result(task, include_output=False) for task in tasks)

    return [
        start_background_command,
        check_background_command,
        stop_background_command,
        list_background_commands,
    ]


__all__ = [
    "BackgroundProcessManager",
    "MAX_CONCURRENT_TASKS",
    "MAX_OUTPUT_BYTES",
    "background_shell_tools",
]
