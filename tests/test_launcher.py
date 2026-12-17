"""Tests for Windows desktop launcher scripts and desktop crash logging."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fireflyccw import cli, runtime
from fireflyccw import desktop

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows .cmd launcher tests")
def test_launcher_handles_parentheses_and_ampersand_paths_without_syntax_crash(tmp_path: Path):
    target_dir = tmp_path / "FireFlyCCW (1) & Test"
    target_dir.mkdir()
    launcher = target_dir / "start-fireflyccw.cmd"
    shutil.copy2(REPO_ROOT / "start-fireflyccw.cmd", launcher)

    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path / "empty-user"),
        "LOCALAPPDATA": str(tmp_path / "empty-local"),
    }

    result = subprocess.run(
        f'cmd.exe /c ""{launcher}" "',
        input="\r\n",
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )

    assert result.returncode == 1
    assert "was unexpected at this time" not in result.stdout
    assert "was unexpected at this time" not in result.stderr
    assert "pyproject.toml was not found" in result.stdout
    log_file = target_dir / ".fireflycw" / "logs" / "launcher.log"
    assert log_file.is_file()
    log_text = log_file.read_text(encoding="utf-8", errors="replace")
    assert "pyproject.toml was not found" in log_text
    assert str(target_dir) in log_text
    # Pause must have executed on double-click (/c) when CI/FIREFLY_NO_PAUSE are unset.
    assert ("Press any key" in result.stdout) or ("请按任意键" in result.stdout)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows .cmd launcher tests")
def test_start_live2d_alias_respects_no_auto_install_and_logs_missing_uv(tmp_path: Path):
    target_dir = tmp_path / "FireFlyCCW (2)"
    target_dir.mkdir()
    shutil.copy2(REPO_ROOT / "start-fireflyccw.cmd", target_dir / "start-fireflyccw.cmd")
    alias = target_dir / "start-live2d.cmd"
    shutil.copy2(REPO_ROOT / "start-live2d.cmd", alias)
    (target_dir / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (target_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path / "no-uv-home"),
        "LOCALAPPDATA": str(tmp_path / "no-uv-local"),
        "FIREFLY_NO_AUTO_INSTALL": "1",
        "FIREFLY_NO_PAUSE": "1",
    }

    result = subprocess.run(
        ["cmd.exe", "/c", str(alias)],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )

    assert result.returncode == 1
    assert "uv was not found" in result.stdout
    log_file = target_dir / ".fireflycw" / "logs" / "launcher.log"
    assert log_file.is_file()
    assert "uv was not found" in log_file.read_text(encoding="utf-8", errors="replace")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows .cmd launcher tests")
def test_launcher_syncs_dependencies_before_running_desktop(tmp_path: Path):
    target_dir = tmp_path / "FireFlyCCW (3)"
    target_dir.mkdir()
    launcher = target_dir / "start-fireflyccw.cmd"
    shutil.copy2(REPO_ROOT / "start-fireflyccw.cmd", launcher)
    (target_dir / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (target_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "uv.cmd").write_text(
        "@echo off\r\n"
        "if \"%1\"==\"--version\" (echo uv 0.0.0-test & exit /b 0)\r\n"
        "if \"%1\"==\"sync\" (echo synced:%* downloads=%UV_PYTHON_DOWNLOADS% & exit /b 0)\r\n"
        "if \"%1\"==\"run\" (echo ran:%* & echo simulated-desktop-failure 1>&2 & exit /b 42)\r\n"
        "exit /b 99\r\n",
        encoding="ascii",
    )

    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": f"{fake_bin};{os.path.join(os.environ.get('SystemRoot', r'C:\\Windows'), 'System32')}",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_NO_PAUSE": "1",
    }

    result = subprocess.run(
        ["cmd.exe", "/c", str(launcher)],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )

    assert result.returncode == 42
    assert "simulated-desktop-failure" in result.stdout
    log_file = target_dir / ".fireflycw" / "logs" / "launcher.log"
    log_text = log_file.read_text(encoding="utf-8", errors="replace")
    assert "uv 0.0.0-test" in log_text
    assert "synced:sync --locked --inexact downloads=automatic" in log_text
    assert "ran:run --locked --no-sync python -m fireflyccw.cli desktop" in log_text
    assert "simulated-desktop-failure" in log_text
    assert "Process exited with code 42." in log_text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows .cmd launcher tests")
def test_launcher_stops_and_logs_hint_when_dependency_sync_fails(tmp_path: Path):
    target_dir = tmp_path / "FireFlyCCW (4)"
    target_dir.mkdir()
    launcher = target_dir / "start-fireflyccw.cmd"
    shutil.copy2(REPO_ROOT / "start-fireflyccw.cmd", launcher)
    (target_dir / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (target_dir / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "uv.cmd").write_text(
        "@echo off\r\n"
        "if \"%1\"==\"--version\" (echo uv 0.0.0-test & exit /b 0)\r\n"
        "if \"%1\"==\"sync\" (echo network-timeout-during-sync 1>&2 & exit /b 7)\r\n"
        "echo should-not-run-desktop & exit /b 0\r\n",
        encoding="ascii",
    )

    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": f"{fake_bin};{os.path.join(os.environ.get('SystemRoot', r'C:\\Windows'), 'System32')}",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_NO_PAUSE": "1",
    }

    result = subprocess.run(
        ["cmd.exe", "/c", str(launcher)],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )

    assert result.returncode == 7
    assert "network-timeout-during-sync" in result.stdout
    assert "Failed to sync Python 3.12 or locked dependencies" in result.stdout
    assert "should-not-run-desktop" not in result.stdout


def test_cli_desktop_crash_records_sanitized_traceback(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("FIREFLY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["fireflyccw", "desktop"])

    import types

    fake_desktop = types.ModuleType("fireflyccw.desktop")

    def boom(*, check=False, screenshot=None):
        raise RuntimeError("boom with sk-secret123456789 and Bearer tok_abc.123")

    fake_desktop.run_desktop = boom
    monkeypatch.setitem(sys.modules, "fireflyccw.desktop", fake_desktop)

    code = cli.main()

    assert code == 1
    captured = capsys.readouterr()
    assert "桌面端启动失败（RuntimeError）" in captured.err
    assert "sk-secret123456789" not in captured.err
    assert "tok_abc.123" not in captured.err
    assert "[REDACTED]" in captured.err

    crash_log = runtime.DATA_ROOT / "logs" / "desktop-error.log"
    assert crash_log.is_file()
    log_text = crash_log.read_text(encoding="utf-8")
    assert "RuntimeError: boom with" in log_text
    assert "sk-secret123456789" not in log_text
    assert "tok_abc.123" not in log_text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaged runtime launcher tests")
def test_packaged_runtime_launcher_portable_installs_caches_and_repairs(tmp_path: Path):
    bundle = tmp_path / "FireFlyCCW (Portable) & Test"
    app_dir = bundle / "app"
    app_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "packaging" / "windows" / "runtime-launcher.cmd", app_dir / "runtime-launcher.cmd")
    (app_dir / "fireflyccw-0.1.0-py3-none-any.whl").write_bytes(b"fake-wheel")
    (app_dir / "requirements.lock.txt").write_text("pydantic==2.0.0\r\n", encoding="utf-8")
    (app_dir / ".python-version").write_text("3.12\r\n", encoding="ascii")
    (app_dir / "package-stamp.txt").write_text("0.1.0-abc123\r\n", encoding="ascii")

    entry = bundle / "start-fireflyccw.cmd"
    entry.write_text(
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"FIREFLY_DIST_MODE=portable\"\r\n"
        "call \"%~dp0app\\runtime-launcher.cmd\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
        encoding="ascii",
    )

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uv_calls_log = tmp_path / "uv-calls.log"
    real_python = sys.executable
    (fake_bin / "uv.cmd").write_text(
        "@echo off\r\n"
        f"echo %*>>\"{uv_calls_log}\"\r\n"
        "if \"%1\"==\"--version\" (echo uv 0.9.0-test & exit /b 0)\r\n"
        "if \"%1\"==\"venv\" (\r\n"
        f"  \"{real_python}\" -m venv --without-pip \".venv\"\r\n"
        "  exit /b %ERRORLEVEL%\r\n"
        ")\r\n"
        "if \"%1\"==\"pip\" exit /b 0\r\n"
        "exit /b 1\r\n",
        encoding="ascii",
    )

    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": f"{fake_bin};{os.path.join(os.environ.get('SystemRoot', r'C:\\Windows'), 'System32')}",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "APPDATA": str(tmp_path / "appdata"),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_SETUP_ONLY": "1",
        "FIREFLY_NO_PAUSE": "1",
    }

    # First run: creates .venv, installs requirements + wheel, writes stamp & portable log
    first = subprocess.run(
        f'cmd.exe /c ""{entry}" "',
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert (bundle / ".venv" / ".fireflyccw-env-stamp").is_file()
    portable_log = bundle / ".fireflycw" / "logs" / "launcher.log"
    assert portable_log.is_file()
    assert not (tmp_path / "appdata" / "FireFlyCCW").exists()
    calls_first = uv_calls_log.read_text(encoding="utf-8")
    assert 'venv --python "3.12" --allow-existing' in calls_first
    assert "pip install --python" in calls_first
    assert "--no-deps --force-reinstall" in calls_first

    # Second run: stamp matches -> skips uv completely!
    uv_calls_log.unlink()
    second = subprocess.run(
        f'cmd.exe /c ""{entry}" "',
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert not uv_calls_log.exists()

    # Repair run: FIREFLY_FORCE_REPAIR=1 forces uv venv --clear and reinstall
    repair_env = dict(env, FIREFLY_FORCE_REPAIR="1")
    repaired = subprocess.run(
        f'cmd.exe /c ""{entry}" "',
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=repair_env,
        timeout=20,
    )
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    assert 'venv --python "3.12" --clear' in uv_calls_log.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaged runtime launcher tests")
def test_packaged_runtime_launcher_installed_mode_uses_appdata_logs(tmp_path: Path):
    bundle = tmp_path / "InstalledApp"
    app_dir = bundle / "app"
    app_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "packaging" / "windows" / "runtime-launcher.cmd", app_dir / "runtime-launcher.cmd")
    (app_dir / "fireflyccw-0.1.0-py3-none-any.whl").write_bytes(b"fake-wheel")
    (app_dir / "requirements.lock.txt").write_text("pydantic==2.0.0\r\n", encoding="utf-8")
    (app_dir / ".python-version").write_text("3.12\r\n", encoding="ascii")
    (app_dir / "package-stamp.txt").write_text("0.1.0-abc123\r\n", encoding="ascii")

    entry = bundle / "start-fireflyccw.cmd"
    entry.write_text(
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"FIREFLY_DIST_MODE=installed\"\r\n"
        "call \"%~dp0app\\runtime-launcher.cmd\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
        encoding="ascii",
    )

    appdata = tmp_path / "appdata"
    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "APPDATA": str(appdata),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_NO_AUTO_INSTALL": "1",
        "FIREFLY_NO_PAUSE": "1",
    }

    result = subprocess.run(
        f'cmd.exe /c ""{entry}" "',
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert result.returncode == 1
    assert (appdata / "FireFlyCCW" / ".fireflycw" / "logs" / "launcher.log").is_file()
    assert not (bundle / ".fireflycw").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaged runtime launcher tests")
def test_packaged_runtime_launcher_uses_bundled_python_and_falls_back_mirrors(tmp_path: Path):
    bundle = tmp_path / "FireFlyCCW (CN Direct)"
    app_dir = bundle / "app"
    bundled_py_dir = app_dir / "python"
    bundled_py_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "packaging" / "windows" / "runtime-launcher.cmd", app_dir / "runtime-launcher.cmd")
    (app_dir / "fireflyccw-0.1.0-py3-none-any.whl").write_bytes(b"fake-wheel")
    (app_dir / "requirements.lock.txt").write_text("pydantic==2.0.0\r\n", encoding="utf-8")
    (app_dir / ".python-version").write_text("3.12\r\n", encoding="ascii")
    (app_dir / "package-stamp.txt").write_text("0.1.0-cn123\r\n", encoding="ascii")
    (bundled_py_dir / "python.exe").write_bytes(b"placeholder")

    entry = bundle / "start-fireflyccw.cmd"
    entry.write_text(
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"FIREFLY_DIST_MODE=portable\"\r\n"
        "call \"%~dp0app\\runtime-launcher.cmd\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
        encoding="ascii",
    )

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uv_calls_log = tmp_path / "uv-mirror-calls.log"
    real_python = sys.executable
    # Fail first mirror (mirror1), succeed on second mirror (mirror2), verify wheel install follows.
    (fake_bin / "uv.cmd").write_text(
        "@echo off\r\n"
        f"echo %*>>\"{uv_calls_log}\"\r\n"
        "if \"%1\"==\"--version\" (echo uv 0.9.0-test & exit /b 0)\r\n"
        "if \"%1\"==\"venv\" (\r\n"
        f"  \"{real_python}\" -m venv --without-pip \".venv\"\r\n"
        "  exit /b %ERRORLEVEL%\r\n"
        ")\r\n"
        "if \"%1\"==\"pip\" (\r\n"
        "  echo %* | findstr /i \"mirror1.example\" >nul && exit /b 2\r\n"
        "  exit /b 0\r\n"
        ")\r\n"
        "exit /b 1\r\n",
        encoding="ascii",
    )

    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": f"{fake_bin};{os.path.join(os.environ.get('SystemRoot', r'C:\\Windows'), 'System32')}",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "APPDATA": str(tmp_path / "appdata"),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_PYPI_MIRRORS": "https://mirror1.example/simple https://mirror2.example/simple",
        "FIREFLY_SETUP_ONLY": "1",
        "FIREFLY_NO_PAUSE": "1",
    }

    result = subprocess.run(
        f'cmd.exe /c ""{entry}" "',
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = uv_calls_log.read_text(encoding="utf-8")
    assert "--no-python-downloads" in calls
    assert str(bundled_py_dir / "python.exe") in calls
    assert "--default-index \"https://mirror1.example/simple\"" in calls
    assert "--default-index \"https://mirror2.example/simple\"" in calls
    assert "--no-deps --force-reinstall" in calls
    log_text = (bundle / ".fireflycw" / "logs" / "launcher.log").read_text(encoding="utf-8", errors="replace")
    assert "Mirror failed with exit code 2; trying next mirror" in log_text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows .cmd launcher tests")
def test_runtime_launcher_uses_preinstalled_bundled_python_offline(tmp_path: Path):
    bundle = tmp_path / "FireFlyCCW (offline full)"
    app_dir = bundle / "app"
    bundled_py_dir = app_dir / "python"
    bundled_py_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "packaging" / "windows" / "runtime-launcher.cmd", app_dir / "runtime-launcher.cmd")
    (app_dir / "fireflyccw-0.1.2-py3-none-any.whl").write_bytes(b"fake-wheel")
    (app_dir / "requirements.lock.txt").write_text("pydantic==2.12.0\r\n", encoding="utf-8")
    (app_dir / "package-stamp.txt").write_text("0.1.2-fullstamp\r\n", encoding="ascii")
    (bundled_py_dir / ".fireflyccw-env-stamp").write_text("0.1.2-fullstamp\r\n", encoding="ascii")
    # Reuse the active venv python launcher + its pyvenv.cfg so `app/python/python.exe -c "import fireflyccw"` works.
    shutil.copy2(sys.executable, bundled_py_dir / "python.exe")
    venv_cfg = Path(sys.executable).resolve().parent.parent / "pyvenv.cfg"
    if venv_cfg.is_file():
        shutil.copy2(venv_cfg, app_dir / "pyvenv.cfg")
    else:
        (app_dir / "pyvenv.cfg").write_text(f"home = {sys.base_prefix}\r\n", encoding="utf-8")
    # Point PYTHONPATH to repo src so the standalone copied exe can import fireflyccw in this unit test.
    entry = bundle / "start-fireflyccw.cmd"
    entry.write_text(
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"FIREFLY_DIST_MODE=portable\"\r\n"
        "call \"%~dp0app\\runtime-launcher.cmd\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
        encoding="ascii",
    )

    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "APPDATA": str(tmp_path / "appdata"),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_NO_AUTO_INSTALL": "1",
        "FIREFLY_SETUP_ONLY": "1",
        "FIREFLY_NO_PAUSE": "1",
    }

    result = subprocess.run(
        f'cmd.exe /c ""{entry}" "',
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (bundle / ".venv").exists()
    log_text = (bundle / ".fireflycw" / "logs" / "launcher.log").read_text(encoding="utf-8", errors="replace")
    assert "Using preinstalled bundled Python environment." in log_text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaged runtime launcher tests")
def test_runtime_launcher_applies_pending_wheel_offline(tmp_path: Path):
    bundle = tmp_path / "FireFlyCCW (pending wheel)"
    app_dir = bundle / "app"
    bundled_py_dir = app_dir / "python"
    bundled_py_dir.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "packaging" / "windows" / "runtime-launcher.cmd", app_dir / "runtime-launcher.cmd")
    wheel_name = "fireflyccw-0.1.3-py3-none-any.whl"
    (app_dir / wheel_name).write_bytes(b"fake-wheel")
    (app_dir / "requirements.lock.txt").write_text("pydantic==2.12.0\r\n", encoding="utf-8")
    (app_dir / "package-stamp.txt").write_text("0.1.3-new\r\n", encoding="ascii")
    (app_dir / "pending-wheel.txt").write_text(wheel_name + "\r\n", encoding="ascii")
    (bundled_py_dir / ".fireflyccw-env-stamp").write_text("0.1.2-old\r\n", encoding="ascii")
    shutil.copy2(sys.executable, bundled_py_dir / "python.exe")
    venv_cfg = Path(sys.executable).resolve().parent.parent / "pyvenv.cfg"
    if venv_cfg.is_file():
        shutil.copy2(venv_cfg, app_dir / "pyvenv.cfg")
    else:
        (app_dir / "pyvenv.cfg").write_text(f"home = {sys.base_prefix}\r\n", encoding="utf-8")

    entry = bundle / "start-fireflyccw.cmd"
    entry.write_text(
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"FIREFLY_DIST_MODE=portable\"\r\n"
        "call \"%~dp0app\\runtime-launcher.cmd\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n",
        encoding="ascii",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uv_calls_log = tmp_path / "uv-pending-calls.log"
    (fake_bin / "uv.cmd").write_text(
        "@echo off\r\n"
        f"echo %*>>\"{uv_calls_log}\"\r\n"
        "if \"%1\"==\"pip\" exit /b 0\r\n"
        "if \"%1\"==\"--version\" exit /b 0\r\n"
        "exit /b 1\r\n",
        encoding="ascii",
    )
    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": f"{fake_bin};{os.path.join(os.environ.get('SystemRoot', r'C:\\Windows'), 'System32')}",
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "APPDATA": str(tmp_path / "appdata"),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_SETUP_ONLY": "1",
        "FIREFLY_NO_AUTO_INSTALL": "1",
        "FIREFLY_NO_PAUSE": "1",
    }

    result = subprocess.run(
        ["cmd.exe", "/c", str(entry)],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = uv_calls_log.read_text(encoding="utf-8")
    for flag in ("--offline", "--link-mode=copy", "--cache-dir", "--no-deps", "--reinstall"):
        assert flag in calls
    assert not (bundle / ".venv").exists()
    assert (bundled_py_dir / ".fireflyccw-env-stamp").read_bytes() == (app_dir / "package-stamp.txt").read_bytes()
    assert not (app_dir / "pending-wheel.txt").exists()


def test_restart_command_uses_pending_wheel_launcher(tmp_path: Path):
    bundle = tmp_path / "FireFlyCCW (pending)"
    (bundle / "app").mkdir(parents=True)
    executable = bundle / "app" / "python" / "python.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"")
    (bundle / "app" / "pending-wheel.txt").write_text("fireflyccw-0.1.3-py3-none-any.whl\n")
    (bundle / "start-fireflyccw.cmd").write_text("@echo off\n", encoding="ascii")

    assert desktop._restart_command(executable=executable, platform="win32") == [
        "cmd.exe",
        "/c",
        str(bundle / "start-fireflyccw.cmd"),
    ]


def test_restart_command_defaults_to_python(tmp_path: Path):
    executable = tmp_path / "python.exe"
    assert desktop._restart_command(executable=executable, platform="win32") == [
        str(executable),
        "-m",
        "fireflyccw.cli",
        "desktop",
    ]


def test_restart_command_prefers_native_exe_for_pending_wheel(tmp_path: Path):
    bundle = tmp_path / "FireFlyCCW (exe)"
    (bundle / "app").mkdir(parents=True)
    executable = bundle / "app" / "python" / "python.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"")
    (bundle / "app" / "pending-wheel.txt").write_text("fireflyccw-0.3.1-py3-none-any.whl\n")
    (bundle / "FireFlyCCW.exe").write_bytes(b"MZ")
    (bundle / "start-fireflyccw.cmd").write_text("@echo off\n", encoding="ascii")

    assert desktop._restart_command(executable=executable, platform="win32") == [
        str(bundle / "FireFlyCCW.exe"),
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native FireFlyCCW.exe launcher tests")
def test_native_exe_launcher_install_mirror_fallback_repair_and_pending_wheel(tmp_path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "build_windows_release", REPO_ROOT / "scripts" / "build_windows_release.py"
    )
    assert spec is not None and spec.loader is not None
    build_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_mod)

    compiled_exe = build_mod.compile_windows_launcher(
        repo_root=REPO_ROOT,
        output_exe=tmp_path / "compiled" / "FireFlyCCW.exe",
        version="0.3.1",
    )
    assert compiled_exe.is_file() and compiled_exe.stat().st_size > 10_000

    # 1) Installed mode: first run falls back across mirrors, writes APPDATA log, caches on 2nd run, clears on --repair
    bundle = tmp_path / "FireFlyCCW (Installed) & Test"
    app_dir = bundle / "app"
    bundled_py_dir = app_dir / "python"
    bundled_py_dir.mkdir(parents=True)
    shutil.copy2(compiled_exe, bundle / "FireFlyCCW.exe")
    (app_dir / "dist-mode.txt").write_text("installed\r\n", encoding="ascii")
    (app_dir / "fireflyccw-0.3.1-py3-none-any.whl").write_bytes(b"fake-wheel")
    (app_dir / "requirements.lock.txt").write_text("pydantic==2.12.0\r\nhttpx==0.28.1\r\n", encoding="utf-8")
    (app_dir / ".python-version").write_text("3.12\r\n", encoding="ascii")
    (app_dir / "package-stamp.txt").write_text("0.3.1-exetest\r\n", encoding="ascii")
    (bundled_py_dir / "python.exe").write_bytes(b"placeholder")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    uv_calls_log = tmp_path / "uv-exe-calls.log"
    real_python = sys.executable
    fake_uv_py = tmp_path / "fake_uv.py"
    fake_uv_py.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        f"log_path = Path({str(uv_calls_log)!r})\n"
        "args = sys.argv[1:]\n"
        "with log_path.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(' '.join(args) + '\\n')\n"
        "if args and args[0] == '--version':\n"
        "    print('uv 0.9.0-test')\n"
        "    sys.exit(0)\n"
        "if args and args[0] == 'venv':\n"
        f"    sys.exit(subprocess.call([{str(real_python)!r}, '-m', 'venv', '--without-pip', '.venv']))\n"
        "if args and args[0] == 'pip':\n"
        "    joined = ' '.join(args)\n"
        "    if 'mirror1.example' in joined:\n"
        "        sys.exit(2)\n"
        "    print('Resolved 2 packages in 0.2s', file=sys.stderr)\n"
        "    print('Downloading pydantic', file=sys.stderr)\n"
        "    print('Installed 2 packages in 0.1s', file=sys.stderr)\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    (fake_bin / "uv.cmd").write_text(
        f"@echo off\r\n\"{real_python}\" \"{fake_uv_py}\" %*\r\nexit /b %ERRORLEVEL%\r\n",
        encoding="ascii",
    )

    appdata = tmp_path / "appdata"
    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "COMSPEC": os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
        "PATH": f"{fake_bin};{os.path.join(os.environ.get('SystemRoot', r'C:\\Windows'), 'System32')}",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "APPDATA": str(appdata),
        "USERPROFILE": str(tmp_path / "home"),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "FIREFLY_PYPI_MIRRORS": "https://mirror1.example/simple https://mirror2.example/simple",
    }

    first = subprocess.run(
        [str(bundle / "FireFlyCCW.exe"), "--setup-only", "--no-ui"],
        env=env,
        timeout=30,
    )
    assert first.returncode == 0
    assert (bundle / ".venv" / ".fireflyccw-env-stamp").is_file()
    installed_log = appdata / "FireFlyCCW" / ".fireflycw" / "logs" / "launcher.log"
    assert installed_log.is_file()
    assert not (bundle / ".fireflycw").exists()
    calls = uv_calls_log.read_text(encoding="utf-8")
    assert "--no-python-downloads" in calls
    assert "mirror1.example" in calls
    assert "mirror2.example" in calls
    assert "--no-deps --force-reinstall" in calls
    assert "Mirror failed with exit code 2; trying next mirror" in installed_log.read_text(encoding="utf-8")

    # 2) Cached second run skips uv completely
    uv_calls_log.unlink()
    second = subprocess.run(
        [str(bundle / "FireFlyCCW.exe"), "--setup-only", "--no-ui"],
        env=env,
        timeout=30,
    )
    assert second.returncode == 0
    assert not uv_calls_log.exists()

    # 3) Repair flag forces venv --clear
    repaired = subprocess.run(
        [str(bundle / "FireFlyCCW.exe"), "--repair", "--no-ui"],
        env=env,
        timeout=30,
    )
    assert repaired.returncode == 0
    assert "--clear" in uv_calls_log.read_text(encoding="utf-8")

    # 4) Portable mode applies pending offline wheel without creating .venv
    portable = tmp_path / "FireFlyCCW (PortablePending)"
    p_app = portable / "app"
    p_py = p_app / "python"
    p_py.mkdir(parents=True)
    shutil.copy2(compiled_exe, portable / "FireFlyCCW.exe")
    (p_app / "dist-mode.txt").write_text("portable\r\n", encoding="ascii")
    wheel_name = "fireflyccw-0.3.2-py3-none-any.whl"
    (p_app / wheel_name).write_bytes(b"fake-wheel")
    (p_app / "requirements.lock.txt").write_text("pydantic==2.12.0\r\n", encoding="utf-8")
    (p_app / "package-stamp.txt").write_text("0.3.2-new\r\n", encoding="ascii")
    (p_app / "pending-wheel.txt").write_text(wheel_name + "\r\n", encoding="ascii")
    (p_py / ".fireflyccw-env-stamp").write_text("0.3.1-old\r\n", encoding="ascii")
    shutil.copy2(sys.executable, p_py / "python.exe")

    uv_calls_log.unlink()
    pending_run = subprocess.run(
        [str(portable / "FireFlyCCW.exe"), "--setup-only", "--no-ui"],
        env=env,
        timeout=30,
    )
    assert pending_run.returncode == 0
    p_calls = uv_calls_log.read_text(encoding="utf-8")
    for flag in ("--offline", "--link-mode=copy", "--cache-dir", "--no-deps", "--reinstall"):
        assert flag in p_calls
    assert not (portable / ".venv").exists()
    assert not (p_app / "pending-wheel.txt").exists()
    assert (p_py / ".fireflyccw-env-stamp").read_bytes() == (p_app / "package-stamp.txt").read_bytes()

    # 5) Real GUI window preview render smoke test
    preview_png = tmp_path / "launcher-preview.png"
    gui_run = subprocess.run(
        [str(bundle / "FireFlyCCW.exe"), "--preview-screenshot", str(preview_png)],
        env=env,
        timeout=30,
    )
    assert gui_run.returncode == 0
    assert preview_png.is_file() and preview_png.stat().st_size > 2_000


