"""Controlled shell execution for code mode."""

from __future__ import annotations

import locale
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable
from uuid import uuid4

from langchain_core.tools import tool
from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt

from .permissions import SessionPermissionState, classify_command_risk, normalize_prefix
from .tools import resolve_path

__all__ = [
    "DEFAULT_TIMEOUT", "MAX_OUTPUT_BYTES", "MAX_TIMEOUT", "kill_process_tree",
    "redact_sensitive_text", "sanitize_env", "shell_tool",
]

MAX_OUTPUT_BYTES = 65536
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600

_SECRET_SUFFIXES = (
    "_API_KEY", "_SECRET", "_SECRET_KEY", "_ACCESS_KEY", "_PRIVATE_KEY",
    "_KEY", "_TOKEN", "_PASSWORD", "_PASSWD", "_CREDENTIAL", "_CREDENTIALS",
    "_AUTH", "_COOKIE", "_DSN",
)
_SECRET_PREFIXES = (
    "OPENAI_", "ANTHROPIC_", "FIREFLY_", "TAVILY_", "KEENABLE_",
    "AWS_SECRET", "AWS_SESSION",
)
_SECRET_NAMES = {
    "GH_TOKEN", "GITHUB_TOKEN", "HF_TOKEN", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY",
    "DATABASE_URL", "REDIS_URL", "DSN",
}
_SAFE_ENV_NAMES = {
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "TMPDIR", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432", "OS", "COMPUTERNAME", "USERNAME", "USER",
    "LOGNAME", "USERDOMAIN", "PUBLIC", "ALLUSERSPROFILE", "NUMBER_OF_PROCESSORS", "VIRTUAL_ENV",
    "CONDA_PREFIX", "CONDA_DEFAULT_ENV", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "PIP_CACHE_DIR",
    "LANG", "LANGUAGE", "TERM", "COLORTERM", "NO_COLOR", "FORCE_COLOR", "SHELL", "PWD",
    "SHLVL", "TZ", "PSMODULEPATH", "NODE_ENV", "GOPATH", "GOROOT", "CARGO_HOME", "RUSTUP_HOME",
    "JAVA_HOME", "DOTNET_ROOT", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "UV_INDEX_URL", "UV_DEFAULT_INDEX",
    "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "NPM_CONFIG_REGISTRY", "GOPROXY", "NODE_OPTIONS",
    "CARGO_NET_GIT_FETCH_WITH_CLI",
}
_SAFE_ENV_PREFIXES = (
    "PYTHON", "LC_", "PROCESSOR_", "PROGRAMFILES", "COMMONPROGRAMFILES", "XDG_", "QT_", "PYTEST_",
)


def _is_secret_name(name: str) -> bool:
    upper = str(name).upper()
    return (
        upper in _SECRET_NAMES
        or upper.startswith(_SECRET_PREFIXES)
        or upper.endswith(_SECRET_SUFFIXES)
    )


def _decode_shell_output(raw: bytes) -> str:
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass

    encodings = []
    if os.name == "nt":
        encodings.append("gb18030")
        preferred = locale.getpreferredencoding(False)
        if preferred.lower() not in {"utf-8", "gb18030"}:
            encodings.append(preferred)
    for encoding in encodings:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    decoded = []
    for line in raw.splitlines(keepends=True):
        for encoding in ("utf-8", "gb18030"):
            try:
                decoded.append(line.decode(encoding))
                break
            except UnicodeDecodeError:
                continue
        else:
            decoded.append(line.decode("utf-8", errors="replace"))
    return "".join(decoded)


def sanitize_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    source = os.environ if base_env is None else base_env
    clean = {}
    for key, value in dict(source).items():
        upper = str(key).upper()
        if _is_secret_name(upper):
            continue
        if upper in _SAFE_ENV_NAMES or upper.startswith(_SAFE_ENV_PREFIXES):
            clean[key] = value
    clean.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", GIT_TERMINAL_PROMPT="0")
    return clean


def redact_sensitive_text(text: str) -> str:
    """Redact common credentials before output reaches UI, logs, or the model."""
    value = str(text or "")
    value = re.sub(
        r"-----BEGIN [^-\r\n]+ PRIVATE KEY-----.*?-----END [^-\r\n]+ PRIVATE KEY-----",
        "[REDACTED PRIVATE KEY]", value, flags=re.IGNORECASE | re.DOTALL,
    )
    value = re.sub(
        r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s:@]+:[^@\s/]+@",
        r"\1[REDACTED]@", value,
    )
    value = re.sub(r"\bBearer\s+[^\s,;]{8,}", "Bearer [REDACTED]", value, flags=re.IGNORECASE)
    value = re.sub(
        r"\b(?:sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16})\b",
        "[REDACTED]", value,
    )
    value = re.sub(
        r'''(?i)\b(password|passwd|api[-_]?key|secret(?:[-_]?key)?|token|access[-_]?token|auth[-_]?token|refresh[-_]?token|client[-_]?secret|access_key|private_key)(\s*[:=]\s*)(['"]?)([^\s,;'"']+)(\3)''',
        r"\1\2[REDACTED]", value,
    )
    return value


def kill_process_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, creationflags=flags, timeout=10, check=False,
            )
            if result.returncode:
                proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def _bounded_append(current: bytes, chunk: bytes, limit: int) -> tuple[bytes, bool]:
    if limit <= 0:
        return b"", bool(chunk or current)
    combined = current + chunk
    if len(combined) <= limit:
        return combined, False
    head_size = limit // 2
    tail_size = limit - head_size
    return combined[:head_size] + combined[-tail_size:], True


def _run_shell_process(
    command: str,
    *,
    workspace_root: Path,
    cwd: str = "",
    timeout: int = DEFAULT_TIMEOUT,
    cancel_event: threading.Event | None = None,
    on_output: Callable[[str, bool], None] | None = None,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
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
        timeout = max(1, min(int(timeout), MAX_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    try:
        max_output_bytes = max(0, int(max_output_bytes))
    except (TypeError, ValueError):
        max_output_bytes = MAX_OUTPUT_BYTES

    if os.name == "nt":
        script = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; $OutputEncoding = [System.Text.Encoding]::UTF8; " + command
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        start_new_session = False
    else:
        args = ["/bin/sh", "-c", command]
        creationflags = 0
        start_new_session = True

    started = time.monotonic()
    proc = subprocess.Popen(
        args, cwd=str(target_cwd), env=sanitize_env(), stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, bufsize=0, creationflags=creationflags,
        start_new_session=start_new_session,
    )
    output = bytearray()
    output_lock = threading.Lock()
    truncated = False
    last_emit = 0.0

    def snapshot() -> tuple[str, bool]:
        with output_lock:
            return redact_sensitive_text(_decode_shell_output(bytes(output))), truncated

    def emit(force: bool = False) -> None:
        nonlocal last_emit
        if on_output is None:
            return
        now = time.monotonic()
        if not force and now - last_emit < 0.1:
            return
        last_emit = now
        try:
            on_output(*snapshot())
        except Exception:
            pass

    def read_output() -> None:
        nonlocal truncated
        stream = proc.stdout
        if stream is None:
            return
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                with output_lock:
                    bounded, was_truncated = _bounded_append(bytes(output), chunk, max_output_bytes)
                    output.clear(); output.extend(bounded); truncated |= was_truncated
                emit()
        finally:
            try:
                stream.close()
            except OSError:
                pass
            emit(force=True)

    reader = threading.Thread(target=read_output, name="firefly-shell-reader", daemon=True)
    reader.start()
    status = "completed"
    deadline = started + timeout
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            kill_process_tree(proc); status = "cancelled"; break
        if time.monotonic() >= deadline:
            kill_process_tree(proc); status = "timeout"; break
        time.sleep(0.05)

    if status in {"cancelled", "timeout"}:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try: proc.kill()
            except OSError: pass
            try: proc.wait(timeout=1)
            except subprocess.TimeoutExpired: pass
    else:
        proc.wait()
    reader.join(timeout=1)
    if proc.stdout is not None:
        try:
            proc.stdout.close()
        except OSError:
            pass
    emit(force=True)
    text, was_truncated = snapshot()
    return {
        "status": status if status != "completed" else ("completed" if proc.returncode == 0 else "failed"),
        "exit_code": proc.returncode,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "output": text,
        "truncated": was_truncated,
        "cwd": str(target_cwd),
    }


def run_shell_process(command: str, *, workspace_root: Path, cwd: str = "", timeout: int = DEFAULT_TIMEOUT,
                      cancel_event: threading.Event | None = None, on_output: Callable[[str, bool], None] | None = None,
                      max_output_bytes: int = MAX_OUTPUT_BYTES) -> dict:
    """Compatibility wrapper kept for direct test and internal imports."""
    return _run_shell_process(command, workspace_root=workspace_root, cwd=cwd, timeout=timeout,
                              cancel_event=cancel_event, on_output=on_output, max_output_bytes=max_output_bytes)


def shell_tool(workspace_root: Path, *, permission_state: SessionPermissionState,
               cancel_event: threading.Event | None = None, on_command_event: Callable[[dict], None] | None = None):
    """Create a permission-aware LangChain shell tool bound to one workspace."""
    root = resolve_path(workspace_root)

    def emit(event: dict) -> None:
        if on_command_event is None:
            return
        try: on_command_event(event)
        except Exception: pass

    def command_event(call_id: str, command: str, rel_cwd: str, status: str, **extra) -> None:
        emit({"call_id": call_id, "command": command, "cwd": rel_cwd, "status": status, "timestamp": time.time(), **extra})

    @tool
    def run_command(command: str, cwd: str = "", timeout: int = DEFAULT_TIMEOUT, reason: str = "") -> str:
        """Run one approved shell command inside the current repository.

        On Windows, commands run in Windows PowerShell, not bash: do not use bash
        heredocs such as <<'EOF' or && chaining; use ; and keep command strings concise.
        """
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
            approval = {"kind": "command_approval", "call_id": call_id, "command": command, "cwd": rel_cwd,
                        "reason": str(reason or "").strip()[:300], "risk": risk,
                        "suggested_prefix": normalize_prefix(command) or ""}
            try:
                decision = interrupt(approval)
            except GraphInterrupt:
                command_event(call_id, command, rel_cwd, "pending_approval", risk=risk)
                raise
            if isinstance(decision, bool):
                action, note, selected_prefix = ("allow_once" if decision else "deny"), "", ""
            elif isinstance(decision, dict):
                call_id = str(decision.get("call_id") or call_id)
                action = str(decision.get("action", "deny")); note = str(decision.get("note", "") or "").strip()
                selected_prefix = str(decision.get("prefix", "") or "")
            else:
                action, note, selected_prefix = "deny", "", ""
            if action == "allow_prefix":
                permission_state.record_decision("allow_prefix", command, selected_prefix)
            if action not in {"allow_once", "allow_prefix"}:
                command_event(call_id, command, rel_cwd, "denied", risk=risk, note=note)
                return "命令已拒绝。" + (f" 原因：{note}" if note else "")

        if cancel_event is not None and cancel_event.is_set():
            command_event(call_id, command, rel_cwd, "cancelled", risk=risk)
            return "命令已取消。"

        command_event(call_id, command, rel_cwd, "running", risk=risk)
        result = _run_shell_process(
            command, workspace_root=root, cwd=rel_cwd, timeout=timeout, cancel_event=cancel_event,
            on_output=lambda output, truncated: command_event(call_id, command, rel_cwd, "running", risk=risk,
                                                              output=output, truncated=truncated),
        )
        event_result = dict(result); event_result.pop("cwd", None); event_result.pop("status", None)
        command_event(call_id, command, rel_cwd, result["status"], risk=risk, **event_result)
        return (
            f"状态：{result['status']}\n"
            f"退出码：{result['exit_code']}\n"
            f"耗时：{result['duration_ms']} ms\n"
            f"工作目录：{rel_cwd}\n"
            f"输出：\n{result['output'] or '（无输出）'}"
            + ("\n输出已截断。" if result["truncated"] else "")
        )

    return run_command
