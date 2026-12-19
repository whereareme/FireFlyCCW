"""Build Windows portable ZIP and Inno Setup installer artifacts for FireFlyCCW.

By default, bundles uv.exe and a relocatable standalone Python 3.12 runtime so
users in mainland China do not need a VPN/proxy to reach astral.sh or GitHub
during first launch; Python package dependencies are fetched automatically via
domestic PyPI mirrors with fallback.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def read_project_version(repo_root: Path) -> str:
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"]).strip()


def release_revision(version: str, tag: str) -> int:
    if tag == f"v{version}":
        return 0
    match = re.fullmatch(rf"v{re.escape(version)}\.([1-9][0-9]*)", tag)
    if not match or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"Expected v{version} or v{version}.<revision>, got {tag!r}")
    return int(match[1])


def next_hotfix_tag(version: str) -> str:
    refs = subprocess.check_output(
        ["git", "ls-remote", "--tags", "--refs", "origin", f"refs/tags/v{version}*"],
        cwd=REPO_ROOT, text=True,
    )
    tags = [line.split("refs/tags/")[-1] for line in refs.splitlines()]
    if f"v{version}" not in tags:
        raise ValueError(f"Publish v{version} before creating a hotfix")
    revisions = [release_revision(version, tag) for tag in tags
                 if re.fullmatch(rf"v{re.escape(version)}\.[1-9][0-9]*", tag)]
    return f"v{version}.{max(revisions, default=0) + 1}"


def read_python_version(repo_root: Path) -> str:
    version_file = repo_root / ".python-version"
    if version_file.is_file():
        value = version_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    return "3.12"


def run_checked(cmd: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    if result.returncode != 0:
        detail = (result.stdout or "") + "\n" + (result.stderr or "")
        raise RuntimeError(f"Command failed ({result.returncode}): {' '.join(cmd)}\n{detail.strip()}")
    return result.stdout


def write_crlf(path: Path, text: str, *, encoding: str = "ascii") -> None:
    normalized = text.replace("\r\n", "\n").replace("\n", "\r\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(normalized.encode(encoding))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_csc_executable() -> Path:
    candidates: list[Path] = []
    win_dir = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    candidates.extend(
        [
            win_dir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe",
            win_dir / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe",
        ]
    )
    which_csc = shutil.which("csc")
    if which_csc:
        candidates.append(Path(which_csc))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise RuntimeError(
        "Could not locate Windows .NET C# compiler (csc.exe) to build FireFlyCCW.exe."
    )


def _normalize_assembly_version(version: str) -> str:
    parts: list[str] = []
    for token in version.split("-")[0].split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        parts.append(digits or "0")
    while len(parts) < 4:
        parts.append("0")
    return ".".join(parts[:4])


def compile_windows_launcher(
    *,
    repo_root: Path,
    output_exe: Path,
    version: str,
) -> Path:
    """Compile packaging/windows/launcher/FireFlyLauncher.cs into a native GUI FireFlyCCW.exe."""
    source_cs = repo_root / "packaging" / "windows" / "launcher" / "FireFlyLauncher.cs"
    if not source_cs.is_file():
        raise FileNotFoundError(f"Missing Windows launcher source: {source_cs}")
    icon_src = repo_root / "src" / "fireflyccw" / "conversation" / "web" / "assets" / "firefly_avatar.ico"
    if not icon_src.is_file():
        raise FileNotFoundError(f"Missing application icon: {icon_src}")

    csc_exe = find_csc_executable()
    output_exe = output_exe.resolve()
    output_exe.parent.mkdir(parents=True, exist_ok=True)

    asm_version = _normalize_assembly_version(version)
    version_cs = output_exe.parent / "FireFlyLauncherVersion.g.cs"
    version_cs.write_text(
        "using System.Reflection;\n"
        f"[assembly: AssemblyVersion(\"{asm_version}\")]\n"
        f"[assembly: AssemblyFileVersion(\"{asm_version}\")]\n"
        f"[assembly: AssemblyInformationalVersion(\"{version}\")]\n",
        encoding="utf-8",
    )
    try:
        run_checked(
            [
                str(csc_exe),
                "/nologo",
                "/utf8output",
                "/codepage:65001",
                "/warnaserror",
                "/optimize+",
                "/platform:anycpu",
                "/target:winexe",
                f"/win32icon:{icon_src.resolve()}",
                "/r:System.dll",
                "/r:System.Core.dll",
                "/r:System.Drawing.dll",
                "/r:System.Windows.Forms.dll",
                f"/out:{output_exe}",
                str(source_cs.resolve()),
                str(version_cs.resolve()),
            ],
            cwd=repo_root,
        )
    finally:
        version_cs.unlink(missing_ok=True)

    if not output_exe.is_file():
        raise RuntimeError(f"Expected compiled launcher was not created: {output_exe}")
    return output_exe


def find_uv_executable() -> Path:
    candidates: list[Path] = []
    which_uv = shutil.which("uv")
    if which_uv:
        candidates.append(Path(which_uv))
    for fallback in (
        Path.home() / ".local" / "bin" / "uv.exe",
        Path.home() / ".cargo" / "bin" / "uv.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "uv" / "uv.exe",
    ):
        if str(fallback):
            candidates.append(fallback)
    for candidate in candidates:
        if candidate.is_file() and candidate.suffix.lower() == ".exe":
            return candidate.resolve()
    raise RuntimeError("Could not locate a native uv.exe binary to bundle.")


def prepare_standalone_python(
    repo_root: Path,
    staging_root: Path,
    *,
    uv_exe: Path,
    python_version: str,
) -> Path:
    """Install/reuse a relocatable uv-managed standalone Python directory."""
    python_cache = staging_root / "python-runtime"
    python_cache.mkdir(parents=True, exist_ok=True)

    def _find_cached() -> Path | None:
        matches = sorted(
            (
                child
                for child in python_cache.iterdir()
                if child.is_dir()
                and child.name.startswith(f"cpython-{python_version}")
                and (child / "python.exe").is_file()
            ),
            reverse=True,
        )
        return matches[0] if matches else None

    existing = _find_cached()
    if existing is not None:
        return existing

    env = dict(os.environ)
    env["UV_PYTHON_DOWNLOADS"] = "automatic"
    run_checked(
        [
            str(uv_exe),
            "python",
            "install",
            "--install-dir",
            str(python_cache),
            "--managed-python",
            "--no-bin",
            python_version,
        ],
        cwd=repo_root,
        env=env,
    )
    installed = _find_cached()
    if installed is None:
        raise RuntimeError(
            f"Standalone Python {python_version} was not found under {python_cache} after uv python install."
        )
    return installed


def build_wheel_and_requirements(
    repo_root: Path,
    staging_root: Path,
    *,
    uv_exe: Path,
    revision: int = 0,
) -> tuple[Path, Path]:
    wheels_dir = staging_root / "wheels"
    if wheels_dir.exists():
        shutil.rmtree(wheels_dir)
    wheels_dir.mkdir(parents=True, exist_ok=True)

    command = [str(uv_exe), "build", "--wheel", "--out-dir", str(wheels_dir.resolve()), "--no-sources"]
    if revision:
        # Build against a private copy so the checkout and uv.lock retain the public version.
        version = read_project_version(repo_root)
        with tempfile.TemporaryDirectory(dir=staging_root) as temp:
            source = Path(temp)
            for name in ("README.md", "LICENSE", ".gitignore"):
                shutil.copy2(repo_root / name, source / name)
            shutil.copytree(repo_root / "src", source / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            project = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
            project = project.replace(f'version = "{version}"', f'version = "{version}.{revision}"', 1)
            (source / "pyproject.toml").write_text(project, encoding="utf-8")
            run_checked(command, cwd=source)
    else:
        run_checked(command, cwd=repo_root)
    wheels = sorted(wheels_dir.glob("fireflyccw-*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"Expected 1 built wheel in {wheels_dir}, found {len(wheels)}")
    wheel_path = wheels[0]
    if revision and not wheel_path.name.startswith(f"fireflyccw-{version}.{revision}-"):
        raise RuntimeError(f"Missing hotfix revision in {wheel_path.name}")

    run_checked(
        [
            sys.executable,
            str(repo_root / "scripts" / "check_package.py"),
            "--source-root",
            str(repo_root),
            "--archive",
            str(wheel_path),
        ],
        cwd=repo_root,
    )

    requirements_text = run_checked(
        [
            str(uv_exe),
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--no-hashes",
            "--format",
            "requirements.txt",
        ],
        cwd=repo_root,
    )
    requirements_path = staging_root / "requirements.lock.txt"
    write_crlf(requirements_path, requirements_text, encoding="utf-8")
    return wheel_path, requirements_path


def make_entry_launcher(*, mode: str) -> str:
    return (
        "@echo off\n"
        "setlocal\n"
        f"set \"FIREFLY_DIST_MODE={mode}\"\n"
        "call \"%~dp0app\\runtime-launcher.cmd\" %*\n"
        "exit /b %ERRORLEVEL%\n"
    )


def make_live2d_alias() -> str:
    return (
        "@echo off\n"
        "rem Compatibility alias for start-fireflyccw.cmd.\n"
        "call \"%~dp0start-fireflyccw.cmd\" %*\n"
        "exit /b %ERRORLEVEL%\n"
    )


def make_repair_launcher(*, mode: str) -> str:
    return (
        "@echo off\n"
        "setlocal\n"
        f"set \"FIREFLY_DIST_MODE={mode}\"\n"
        "set \"FIREFLY_FORCE_REPAIR=1\"\n"
        "set \"FIREFLY_SETUP_ONLY=1\"\n"
        "call \"%~dp0app\\runtime-launcher.cmd\"\n"
        "exit /b %ERRORLEVEL%\n"
    )


def make_open_logs_script(*, mode: str) -> str:
    if mode == "portable":
        return (
            "@echo off\n"
            "setlocal\n"
            "set \"LOG_DIR=%~dp0.fireflycw\\logs\"\n"
            "if defined FIREFLY_DATA_DIR set \"LOG_DIR=%FIREFLY_DATA_DIR%\\.fireflycw\\logs\"\n"
            "if not exist \"%LOG_DIR%\" mkdir \"%LOG_DIR%\" >nul 2>&1\n"
            "start \"\" explorer \"%LOG_DIR%\"\n"
            "exit /b 0\n"
        )
    return (
        "@echo off\n"
        "setlocal\n"
        "set \"LOG_DIR=%APPDATA%\\FireFlyCCW\\.fireflycw\\logs\"\n"
        "if defined FIREFLY_DATA_DIR set \"LOG_DIR=%FIREFLY_DATA_DIR%\\.fireflycw\\logs\"\n"
        "if not exist \"%LOG_DIR%\" mkdir \"%LOG_DIR%\" >nul 2>&1\n"
        "start \"\" explorer \"%LOG_DIR%\"\n"
        "exit /b 0\n"
    )


def make_user_guide(*, version: str, mode: str, preinstalled: bool = False) -> str:
    if mode == "portable":
        data_desc = "当前解压目录内的 .fireflycw\\（绿色便携，换电脑直接拷贝整个文件夹即可）"
        log_desc = "当前目录内的 .fireflycw\\logs\\launcher.log（双击 open-logs.cmd 可直接打开）"
    else:
        data_desc = "%APPDATA%\\FireFlyCCW\\.fireflycw\\（卸载或覆盖升级不会删除你的聊天记录和配置）"
        log_desc = "%APPDATA%\\FireFlyCCW\\.fireflycw\\logs\\launcher.log（可在开始菜单点击 Open FireFlyCCW Logs）"
    if mode == "portable" and preinstalled:
        title = f"FireFlyCCW v{version} (Windows 免安装便携版) 使用说明"
        step2 = (
            "2. 开箱即用（基础功能可离线启动）\n"
            "   - 本便携包已内置独立 Python 3.12 与基础运行依赖，解压后即可直接离线启动。\n"
            "   - 双击 FireFlyCCW.exe 直接启动 Live2D 与三模式对话窗口，无命令行黑框。\n"
            "   - 打开界面无需先配置 API Key；进入软件后可在左下角「设置」中接入 DeepSeek、通义千问、\n"
            "     智谱 GLM、Kimi、硅基流动、本地 Ollama 或 OpenAI/Anthropic 兼容接口。\n\n"
        )
    else:
        title = f"FireFlyCCW v{version} ({'Windows 便携版' if mode == 'portable' else 'Windows 安装版'}) 使用说明"
        step2 = (
            "2. 首次启动可视化进度条自动安装依赖（无需梯子，正常联网即可）\n"
            "   - 本包已内置 uv 与独立 Python 3.12 运行时，无需访问 GitHub 或手动装 Python。\n"
            "   - 首次打开 FireFlyCCW.exe 会弹出图形化进度窗口，自动从国内镜像源\n"
            "     （清华大学 → 阿里云 → 腾讯云 → PyPI 官方源自动切换）下载运行依赖，一般 15~60 秒完成。\n"
            "   - 安装完成后自动打开 Live2D 与三模式对话窗口；后续启动无黑框直接秒开。\n"
            "   - 打开界面无需先配置 API Key；进入软件后可在左下角「设置」中接入 DeepSeek、通义千问、\n"
            "     智谱 GLM、Kimi、硅基流动、本地 Ollama 或 OpenAI/Anthropic 兼容接口。\n\n"
        )
    return (
        title + "\n"
        "PDF 阅读、其他 Qt 组件和视频内核可在「设置 → 常规」中按需下载安装。\n"
        "============================================================\n\n"
        "1. 启动方法\n"
        "   - 便携版请先将压缩包完整解压到普通文件夹（不要在压缩包预览中直接双击）。\n"
        "   - 双击 FireFlyCCW.exe（安装版可直接点桌面或开始菜单中的 FireFlyCCW 图标；命令行兼容入口仍保留 start-fireflyccw.cmd）。\n\n"
        + step2
        + "3. 自定义镜像或代理（可选，用于热更新或环境修复）\n"
        "   - 如需指定自定义镜像或公司代理，可在终端设置环境变量后再启动：\n"
        "       set UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple\n"
        "       set HTTPS_PROXY=http://127.0.0.1:你的代理端口\n"
        "       start-fireflyccw.cmd\n\n"
        "4. 修复环境与日志反馈\n"
        "   - 数据目录：" + data_desc + "\n"
        "   - 日志目录：" + log_desc + "\n"
        "   - 若环境损坏或依赖异常，双击 repair-env.cmd 即可自动重建运行环境（不会删除聊天记录和配置）。\n"
        "   - 如遇启动失败，窗口会自动暂停并打印错误，请截图或将 launcher.log / desktop-error.log 提交至：\n"
        "     https://github.com/whereareme/FireFlyCCW/issues\n\n"
        "5. 许可与第三方资源声明\n"
        "   - 本项目自研代码采用 MIT License（见 LICENSE）。\n"
        "   - 内置运行库（uv、Python 3.12）及 Live2D 资源许可见 THIRD-PARTY-NOTICES.txt、\n"
        "     ATTRIBUTION.md 与 UPSTREAM-LICENSE。\n"
    )


def make_install_notice(version: str) -> str:
    return (
        f"FireFlyCCW v{version} Windows Installer (Direct CN Mirror Edition)\n"
        "------------------------------------------------------------\n\n"
        "What is included & what happens on first launch:\n"
        "1. uv, standalone Python 3.12 and the base Qt runtime are bundled\n"
        "   for startup. PDF and other optional components are available in Settings.\n"
        "2. On first launch, FireFlyCCW.exe shows a visual setup progress window\n"
        "   and automatically downloads locked Python packages into its private\n"
        "   .venv using fast domestic PyPI mirrors\n"
        "   (Tsinghua -> Aliyun -> Tencent -> official PyPI fallback).\n"
        "3. Subsequent launches open FireFlyCCW directly without any console window.\n\n"
        "User data & logs are stored in:\n"
        "  %APPDATA%\\FireFlyCCW\\.fireflycw\\\n"
        "Upgrading or uninstalling preserves your conversations and settings.\n\n"
        "Third-party components:\n"
        "See THIRD-PARTY-NOTICES.txt, ATTRIBUTION.md and UPSTREAM-LICENSE.\n"
    )


def make_third_party_notices(python_dir_name: str | None) -> str:
    py_note = python_dir_name or "Python 3.12"
    return (
        "FireFlyCCW Windows Package - Third-Party Runtime Notices\n"
        "========================================================\n\n"
        "1. uv (app/bin/uv.exe)\n"
        "   - Project: https://github.com/astral-sh/uv\n"
        "   - License: Dual-licensed under MIT License and Apache License, Version 2.0.\n\n"
        f"2. Standalone Python Runtime ({py_note}, app/python/)\n"
        "   - Project: CPython / astral-sh/python-build-standalone\n"
        "   - License: Python Software Foundation License (see app/python/LICENSE.txt).\n\n"
        "3. Live2D Model, Cubism Core, PixiJS & PaperRefine References\n"
        "   - See ATTRIBUTION.md and UPSTREAM-LICENSE in this directory.\n"
    )


def preinstall_bundled_python(
    *,
    repo_root: Path,
    uv_exe: Path,
    python_dir: Path,
    wheel_path: Path,
    requirements_path: Path,
    stamp_text: str,
) -> None:
    """Install all locked runtime dependencies and fireflyccw wheel directly into the relocatable bundled Python."""
    python_exe = python_dir / "python.exe"
    if not python_exe.is_file():
        raise FileNotFoundError(f"Bundled python.exe not found: {python_exe}")

    # Remove uv's PEP 668 EXTERNALLY-MANAGED marker from our private portable copy
    # so both build-time preinstall and future in-app hot updates can install into app/python.
    for marker in (python_dir / "EXTERNALLY-MANAGED", python_dir / "Lib" / "EXTERNALLY-MANAGED"):
        if marker.is_file():
            marker.unlink()

    env = dict(os.environ)
    env["UV_PYTHON_DOWNLOADS"] = "never"
    exclude = python_dir.parent / "qt/exclude.txt"
    if exclude.is_file():
        env["UV_EXCLUDE"] = str(exclude)
    run_checked(
        [
            str(uv_exe),
            "pip",
            "install",
            "--python",
            str(python_exe),
            "--break-system-packages",
            "--requirement",
            str(requirements_path),
        ],
        cwd=repo_root,
        env=env,
    )
    run_checked(
        [
            str(uv_exe),
            "pip",
            "install",
            "--python",
            str(python_exe),
            "--break-system-packages",
            "--no-deps",
            "--force-reinstall",
            str(wheel_path),
        ],
        cwd=repo_root,
        env=env,
    )
    check = "import fireflyccw, PySide6, deepagents"
    if exclude.is_file():
        check += (
            "; from PySide6 import QtWebEngineWidgets, QtMultimedia"
            "; from pathlib import Path"
            "; assert Path(PySide6.__file__).is_relative_to(fireflyccw.QT_ROOT)"
            "; assert not Path(PySide6.__file__).with_name('QtPdf.pyd').exists()"
        )
        if (python_dir / "Lib/site-packages/PySide6").exists():
            raise RuntimeError("Full PySide6 unexpectedly installed alongside bundled Qt")
    run_checked(
        [str(python_exe), "-I", "-c", check],
        cwd=repo_root,
        env=env,
    )
    write_crlf(python_dir / ".fireflyccw-env-stamp", stamp_text + "\n", encoding="ascii")


def populate_bundle(
    *,
    repo_root: Path,
    target_dir: Path,
    wheel_path: Path,
    requirements_path: Path,
    stamp_text: str,
    version: str,
    mode: str,
    bundled_uv: Path | None,
    bundled_python_dir: Path | None,
    launcher_exe: Path | None = None,
    qt_dir: Path | None = None,
    preinstall_deps: bool = False,
) -> None:
    if target_dir.exists():
        shutil.rmtree(target_dir)
    app_dir = target_dir / "app"
    app_dir.mkdir(parents=True, exist_ok=True)

    if qt_dir:
        shutil.copytree(qt_dir, app_dir / "qt")
    shutil.copy2(wheel_path, app_dir / wheel_path.name)
    shutil.copy2(requirements_path, app_dir / "requirements.lock.txt")
    shutil.copy2(repo_root / ".python-version", app_dir / ".python-version")
    write_crlf(app_dir / "package-stamp.txt", stamp_text + "\n", encoding="ascii")
    write_crlf(app_dir / "dist-mode.txt", mode + "\n", encoding="ascii")

    runtime_launcher = (repo_root / "packaging" / "windows" / "runtime-launcher.cmd").read_text(
        encoding="ascii"
    )
    write_crlf(app_dir / "runtime-launcher.cmd", runtime_launcher, encoding="ascii")

    icon_src = repo_root / "src" / "fireflyccw" / "conversation" / "web" / "assets" / "firefly_avatar.ico"
    if not icon_src.is_file():
        raise FileNotFoundError(f"Missing application icon: {icon_src}")
    shutil.copy2(icon_src, app_dir / "firefly_avatar.ico")
    avatar_png_src = repo_root / "src" / "fireflyccw" / "conversation" / "web" / "assets" / "firefly_avatar.png"
    if avatar_png_src.is_file():
        shutil.copy2(avatar_png_src, app_dir / "firefly_avatar.png")
    if launcher_exe is not None:
        if not launcher_exe.is_file():
            raise FileNotFoundError(f"Missing compiled Windows launcher EXE: {launcher_exe}")
        shutil.copy2(launcher_exe, target_dir / "FireFlyCCW.exe")

    if bundled_uv is not None:
        bin_dir = app_dir / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bundled_uv, bin_dir / "uv.exe")

    preinstalled = False
    if bundled_python_dir is not None:
        shutil.copytree(bundled_python_dir, app_dir / "python")
        if preinstall_deps:
            if bundled_uv is None:
                raise RuntimeError("preinstall_deps requires bundled_uv.")
            preinstall_bundled_python(
                repo_root=repo_root,
                uv_exe=bundled_uv,
                python_dir=app_dir / "python",
                wheel_path=wheel_path,
                requirements_path=requirements_path,
                stamp_text=stamp_text,
            )
            preinstalled = True

    write_crlf(target_dir / "start-fireflyccw.cmd", make_entry_launcher(mode=mode), encoding="ascii")
    write_crlf(target_dir / "start-live2d.cmd", make_live2d_alias(), encoding="ascii")
    write_crlf(target_dir / "repair-env.cmd", make_repair_launcher(mode=mode), encoding="ascii")
    write_crlf(target_dir / "open-logs.cmd", make_open_logs_script(mode=mode), encoding="ascii")
    write_crlf(
        target_dir / "README-Windows.txt",
        make_user_guide(version=version, mode=mode, preinstalled=preinstalled),
        encoding="utf-8-sig",
    )
    write_crlf(
        target_dir / "THIRD-PARTY-NOTICES.txt",
        make_third_party_notices(bundled_python_dir.name if bundled_python_dir else None),
        encoding="utf-8",
    )

    shutil.copy2(repo_root / "LICENSE", target_dir / "LICENSE")
    shutil.copy2(repo_root / "src" / "fireflyccw" / "live2d" / "ATTRIBUTION.md", target_dir / "ATTRIBUTION.md")
    shutil.copy2(
        repo_root / "src" / "fireflyccw" / "live2d" / "UPSTREAM-LICENSE",
        target_dir / "UPSTREAM-LICENSE",
    )
    if mode == "installed":
        write_crlf(target_dir / "INSTALL-NOTICE.txt", make_install_notice(version), encoding="ascii")


def create_portable_zip(portable_dir: Path, zip_path: Path, *, root_folder_name: str) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for file_path in sorted(portable_dir.rglob("*")):
            if file_path.is_file():
                rel = file_path.relative_to(portable_dir).as_posix()
                archive.write(file_path, f"{root_folder_name}/{rel}")
    return zip_path


def find_iscc() -> Path | None:
    found = shutil.which("iscc")
    if found:
        return Path(found)
    for candidate in (
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ):
        if candidate.is_file():
            return candidate
    return None


def build_installer(
    *,
    repo_root: Path,
    installer_staging_dir: Path,
    output_dir: Path,
    version: str,
    require_installer: bool,
) -> Path | None:
    iscc = find_iscc()
    if iscc is None:
        if require_installer:
            raise RuntimeError("Inno Setup compiler (ISCC.exe) was not found.")
        print("[build_windows_release] Inno Setup (ISCC.exe) not found; skipping .exe installer build.")
        return None

    output_base = f"FireFlyCCW-v{version}-windows-setup"
    iss_path = repo_root / "packaging" / "windows" / "fireflyccw.iss"
    run_checked(
        [
            str(iscc),
            f"/DMyAppVersion={version}",
            f"/DSourceDir={installer_staging_dir.resolve()}",
            f"/DOutputDir={output_dir.resolve()}",
            f"/DOutputBaseFilename={output_base}",
            str(iss_path),
        ],
        cwd=repo_root,
    )
    installer_path = output_dir / f"{output_base}.exe"
    if not installer_path.is_file():
        raise RuntimeError(f"Expected installer was not created: {installer_path}")
    return installer_path


def write_checksums(output_dir: Path, files: list[Path]) -> Path:
    lines = [f"{sha256_file(path)}  {path.name}" for path in files if path.is_file()]
    checksum_path = output_dir / "SHA256SUMS.txt"
    checksum_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return checksum_path


def _artifact_manifest_item(path: Path, base_url: str) -> dict:
    return {
        "filename": path.name,
        "url": f"{base_url.rstrip('/')}/{path.name}",
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
    }


def write_release_manifest(
    output_dir: Path,
    *,
    version: str,
    python_version: str,
    wheel: Path,
    requirements: Path,
    portable: Path,
    installer: Path | None,
    release_base_url: str,
    notes: str,
    tag: str | None = None,
) -> Path:
    tag = tag or f"v{version}"
    revision = release_revision(version, tag)
    if revision and not wheel.name.startswith(f"fireflyccw-{tag[1:]}-"):
        raise ValueError("Hotfix wheel version does not match release tag")
    manifest = {
        "version": tag[1:],
        "display_version": version,
        "revision": revision,
        "update_type": "hotfix" if revision else "release",
        "tag": tag,
        "published_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "notes": notes.strip() or f"FireFlyCCW v{version} Windows release.",
        "release_url": f"https://github.com/whereareme/FireFlyCCW/releases/tag/{tag}",
        "wheel": _artifact_manifest_item(wheel, release_base_url),
        "requirements": _artifact_manifest_item(requirements, release_base_url),
        "portable": _artifact_manifest_item(portable, release_base_url),
        "min_python": python_version,
    }
    if installer is not None:
        manifest["installer"] = _artifact_manifest_item(installer, release_base_url)
    path = output_dir / "latest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build FireFlyCCW Windows portable ZIP and installer.")
    parser.add_argument("--source-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "dist" / "release")
    parser.add_argument("--staging-dir", type=Path, default=REPO_ROOT / "dist" / "staging")
    parser.add_argument("--require-installer", action="store_true", help="Fail if Inno Setup (ISCC.exe) is unavailable.")
    parser.add_argument("--notes-file", type=Path, help="Optional release notes file for latest.json.")
    parser.add_argument("--tag", help="Release tag name (defaults to v<version>).")
    parser.add_argument("--next-hotfix", action="store_true", help="Print the next available hotfix tag and exit.")
    parser.add_argument(
        "--release-base-url",
        help="Base URL used for downloadable assets in latest.json.",
    )
    parser.add_argument(
        "--no-bundle-runtime",
        action="store_true",
        help="Skip bundling uv.exe and standalone Python 3.12 (produces a smaller online-only package).",
    )
    parser.add_argument(
        "--slim-portable",
        action="store_true",
        help="Skip preinstalling Python dependencies into the portable ZIP (online first-launch mode).",
    )
    args = parser.parse_args()

    repo_root = args.source_root.resolve()
    version = read_project_version(repo_root)
    if args.next_hotfix:
        print(next_hotfix_tag(version))
        return 0
    output_dir = args.output_dir.resolve()
    staging_dir = args.staging_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    python_version = read_python_version(repo_root)
    tag = args.tag or f"v{version}"
    revision = release_revision(version, tag)
    release_base_url = args.release_base_url or (
        f"https://github.com/whereareme/FireFlyCCW/releases/download/{tag}"
    )
    if args.notes_file is not None and not args.notes_file.is_file():
        raise FileNotFoundError(args.notes_file)
    uv_exe = find_uv_executable()

    wheel_path, requirements_path = build_wheel_and_requirements(
        repo_root, staging_dir, uv_exe=uv_exe, revision=revision,
    )

    bundled_uv: Path | None = None
    bundled_python_dir: Path | None = None
    if not args.no_bundle_runtime:
        bundled_uv = uv_exe
        bundled_python_dir = prepare_standalone_python(
            repo_root,
            staging_dir,
            uv_exe=uv_exe,
            python_version=python_version,
        )

    stamp_parts = [
        sha256_file(wheel_path),
        sha256_file(requirements_path)
        if requirements_path is not None and requirements_path.is_file()
        else "",
    ]
    stamp_text = f"{tag[1:]}-{hashlib.sha256(':'.join(stamp_parts).encode('ascii')).hexdigest()[:12]}"

    launcher_exe = compile_windows_launcher(
        repo_root=repo_root,
        output_exe=staging_dir / "FireFlyCCW.exe",
        version=version,
    )

    if __package__:
        from .qt_components import build_qt
    else:
        from qt_components import build_qt

    with tempfile.TemporaryDirectory(dir=staging_dir) as temp:
        qt_assets = build_qt(Path(temp), output_dir, requirements_path, release_base_url)
        portable_dir = staging_dir / "portable"
        populate_bundle(
            repo_root=repo_root,
            target_dir=portable_dir,
            wheel_path=wheel_path,
            requirements_path=requirements_path,
            stamp_text=stamp_text,
            version=version,
            mode="portable",
            bundled_uv=bundled_uv,
            bundled_python_dir=bundled_python_dir,
            launcher_exe=launcher_exe,
            qt_dir=Path(temp) / "qt",
            preinstall_deps=not args.no_bundle_runtime and not args.slim_portable,
        )
        portable_zip = create_portable_zip(
            portable_dir,
            output_dir / f"FireFlyCCW-v{version}-windows-portable.zip",
            root_folder_name=f"FireFlyCCW-v{version}-portable",
        )

        installer_dir = staging_dir / "installer"
        populate_bundle(
            repo_root=repo_root,
            target_dir=installer_dir,
            wheel_path=wheel_path,
            requirements_path=requirements_path,
            stamp_text=stamp_text,
            version=version,
            mode="installed",
            bundled_uv=bundled_uv,
            bundled_python_dir=bundled_python_dir,
            launcher_exe=launcher_exe,
            qt_dir=Path(temp) / "qt",
        )
    installer_exe = build_installer(
        repo_root=repo_root,
        installer_staging_dir=installer_dir,
        output_dir=output_dir,
        version=version,
        require_installer=args.require_installer,
    )

    artifacts = [portable_zip, *qt_assets]
    if installer_exe is not None:
        artifacts.append(installer_exe)
    release_wheel = output_dir / wheel_path.name
    release_requirements = output_dir / requirements_path.name
    for stale_wheel in output_dir.glob("fireflyccw-*.whl"):
        stale_wheel.unlink()
    shutil.copy2(wheel_path, release_wheel)
    shutil.copy2(requirements_path, release_requirements)
    artifacts = [release_wheel, release_requirements, *artifacts]
    checksum_path = write_checksums(output_dir, artifacts)
    notes = (
        args.notes_file.read_text(encoding="utf-8")
        if args.notes_file is not None
        else f"FireFlyCCW v{version} Windows release with incremental hot-update assets."
    )
    manifest_path = write_release_manifest(
        output_dir,
        version=version,
        python_version=python_version,
        wheel=release_wheel,
        requirements=release_requirements,
        portable=portable_zip,
        installer=installer_exe,
        release_base_url=release_base_url,
        notes=notes,
        tag=tag,
    )

    if bundled_python_dir is not None:
        print(f"Bundled runtime:        uv.exe + {bundled_python_dir.name}")
    print(f"Built portable package: {portable_zip} ({portable_zip.stat().st_size:,} bytes)")
    if installer_exe is not None:
        print(f"Built installer:        {installer_exe} ({installer_exe.stat().st_size:,} bytes)")
    print(f"Checksums:              {checksum_path}")
    print(f"Update manifest:        {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
