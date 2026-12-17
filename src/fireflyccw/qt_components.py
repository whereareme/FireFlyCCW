"""Manage optional Qt files in Windows bundles, and inspect full PySide6 environments."""
from __future__ import annotations

import base64
import csv
import importlib
import json
import shutil
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

import PySide6
from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QApplication, QFileDialog

from fireflyccw import QT_ROOT, updater
from fireflyccw.qt_catalog import LEGACY_ARCHIVES, LEGACY_QT_VERSION, component


def _catalog(root):
    # RECORD also lists files omitted from the slim bundle. Distribution.files
    # filters missing paths, so read RECORD directly to support reinstall.
    groups = {key: {} for key in LEGACY_ARCHIVES}
    for dist in ("pyside6", "pyside6_addons", "pyside6_essentials"):
        record = root / f"{dist}-{PySide6.__version__}.dist-info/RECORD"
        with record.open(encoding="utf-8", newline="") as stream:
            for name, digest, size in csv.reader(stream):
                if not name.startswith("PySide6/") or "__pycache__" in name:
                    continue
                key = component(name[8:])
                if key not in groups:
                    continue
                if (Path(name).as_posix() != name or ".." in Path(name).parts or ":" in name
                        or not digest.startswith("sha256=")):
                    raise ValueError("无效的组件文件记录")
                groups[key][name] = (int(size), base64.urlsafe_b64decode(digest[7:] + "=").hex())
    if not all(groups.values()):
        raise ValueError("组件文件记录不完整")
    return groups


def _packages(root):
    if QT_ROOT:
        manifest = json.loads((root / "components.json").read_text(encoding="utf-8"))
        if manifest["version"] != PySide6.__version__:
            raise ValueError("Qt 版本不匹配")
        packages = manifest["packages"]
        if set(packages) != set(LEGACY_ARCHIVES):
            raise ValueError("组件清单与当前程序不匹配")
        for item in packages.values():
            if not item["sha256"] or not item["size"] or not item["url"]:
                raise ValueError("缺少组件清单信息")
        return packages
    # Do not delete or overwrite files in source checkouts or shared Python environments.
    deployment = updater.deployment_info()
    app = deployment["app_root"]
    if (sys.platform != "win32" or PySide6.__version__ != LEGACY_QT_VERSION
            or deployment["source_checkout"] or not app or not (app / "package-stamp.txt").is_file()
            or Path(sys.prefix).resolve() not in (deployment["venv_root"], app / "python")
            or root != Path(sys.prefix).resolve() / "Lib/site-packages"):
        return {}
    base = "https://github.com/whereareme/FireFlyCCW/releases/download/v0.4.0"
    return {key: dict(size=size, sha256=sha, url=f"{base}/qt-{LEGACY_QT_VERSION}-win64-{key}.zip")
            for key, (size, sha) in LEGACY_ARCHIVES.items()}


def _status(root, files):
    present = total = 0
    for name, (size, _) in files.items():
        try:
            actual = (root / name).stat().st_size
        except FileNotFoundError:
            continue
        total += actual
        present += actual == size
    return dict(installed=present == len(files), disk=total, partial=bool(total and present != len(files)))


def _apply(root, key, package, files, remove, progress, offline=None):
    with tempfile.TemporaryDirectory(dir=root) as folder:
        stage = Path(folder)
        if not remove:
            if not package["sha256"]:
                raise ValueError("缺少组件校验信息。")
            archive = stage / "component.zip"
            if offline:
                progress("verifying", 0, "正在校验离线包…")
                shutil.copyfile(offline, archive)
                if updater.sha256_file(archive) != package["sha256"]:
                    raise ValueError("离线包校验失败，请选择 " + package["url"].rsplit("/", 1)[-1])
            else:
                try:
                    updater._download(
                        package["url"], archive, timeout=15, stage="downloading",
                        sha256=package["sha256"], progress=progress,
                    )
                except updater.UpdateError as exc:
                    raise ValueError("下载或校验失败，请重试或使用离线导入。") from exc
            progress("installing", 100, "正在安装…")
            with zipfile.ZipFile(archive) as z:
                if len(z.infolist()) != len(files) or set(z.namelist()) != files.keys():
                    raise ValueError("组件与当前 Qt 文件清单不匹配。")
                z.extractall(stage)
        # Preflight the entire group. Never remove a modified file or follow a junction.
        changes = []
        for name, (size, digest) in files.items():
            dst = root / name
            if dst.resolve() != dst or dst.is_symlink():
                raise ValueError("组件目录包含重定向路径。")
            exists = dst.is_file()
            if exists and updater.sha256_file(dst) == digest:
                if not remove:
                    continue
            elif remove:
                if exists:
                    raise ValueError("组件文件已被修改，已取消卸载。")
                continue
            if not remove and ((stage / name).stat().st_size != size or updater.sha256_file(stage / name) != digest):
                raise ValueError("组件文件校验失败。")
            changes.append((name, exists))
        # Move bindings first on removal and last on install. Restore on a locked DLL.
        changes.sort(key=lambda item: item[0].endswith(".pyd"), reverse=remove)
        saved, added = [], []
        try:
            for name, exists in changes:
                dst = root / name
                if exists:
                    backup = stage / "previous" / name
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    dst.replace(backup)
                    saved.append((backup, dst))
                if not remove:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    (stage / name).replace(dst)
                    added.append(dst)
            if QT_ROOT:
                marker = root / f"{key}.installed"
                if remove:
                    marker.unlink(missing_ok=True)
                else:
                    (stage / "marker").write_text(package["sha256"], encoding="ascii")
                    (stage / "marker").replace(marker)
        except OSError:
            for path in reversed(added):
                path.unlink(missing_ok=True)
            for backup, dst in reversed(saved):
                backup.replace(dst)
            raise
        finally:
            importlib.invalidate_caches()


class ComponentsBridge(QObject):
    changed = Signal("QVariantMap")
    _progress = Signal(str)
    _finished = Signal(object, object, object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.root = (QT_ROOT or Path(PySide6.__file__).parent.parent).resolve()
        self.packages = {}
        self.files = {}
        self.items = {}
        self.active = ""
        self.last = ""
        self.message = ""
        self._progress.connect(self._report)
        self._finished.connect(self._complete)

    @Slot(result="QVariantMap")
    def state(self):
        return dict(active=self.active, last=self.last, message=self.message, managed=bool(self.packages),
                    packages=self.items, version=PySide6.__version__)

    @Slot(str)
    def _report(self, message):
        self.message = message
        self.changed.emit(self.state())

    @Slot(object, object, object, str)
    def _complete(self, files, packages, items, message):
        self.last = self.active
        self.active = ""
        self.files = files
        self.packages = packages
        self.items = items
        self._report(message)

    @Slot()
    def refresh(self):
        if not self.active:
            self._start("scan")

    @Slot(str)
    def install(self, key):
        if not self.active and key in self.packages and not self.items[key]["installed"]:
            self._start(key)

    @Slot(str)
    def importArchive(self, key):
        if self.active or key not in self.packages or self.items[key]["installed"]:
            return
        name = self.packages[key]["url"].rsplit("/", 1)[-1]
        path, _ = QFileDialog.getOpenFileName(QApplication.activeWindow(), f"选择 {name}", "", "Qt 组件包 (*.zip)")
        if path and not self.active:
            self._start(key, offline=Path(path))

    @Slot(str)
    def uninstall(self, key):
        if not self.active and key in self.packages and self.items[key]["installed"]:
            if key == "pdf" and "PySide6.QtPdf" in sys.modules:
                self.last = key
                self._report("PDF 阅读组件正在使用。请重启应用后，在打开 PDF 前卸载。")
                return
            self._start(key, remove=True)

    def _start(self, key, remove=False, offline=None):
        self.active = key
        self._report("正在检查组件…" if key == "scan" else "正在卸载…" if remove else "正在准备安装…")

        def progress(stage, percent, message):
            self._progress.emit(f"正在下载 {percent}%" if stage == "downloading" and percent else message.replace("component.zip", "组件"))

        def run():
            files, packages, items = self.files, self.packages, self.items.copy()
            message = ""
            try:
                if key == "scan":
                    files = _catalog(self.root)
                    packages = _packages(self.root)
                    items = {k: dict(size=packages.get(k, {}).get("size", 0),
                                     url=packages.get(k, {}).get("url", ""),
                                     **_status(self.root, paths)) for k, paths in files.items()}
                else:
                    _apply(self.root, key, packages[key], files[key], remove, progress, offline)
                    items[key] = {**items[key], **_status(self.root, files[key])}
                    message = "已卸载，可随时重新安装。" if remove else (
                        "PDF 阅读组件已安装，可直接重试。" if key == "pdf" else "安装完成，重启后生效。")
            except PermissionError:
                if key == "scan":
                    packages, items = {}, {}
                    message = "无法读取组件文件，请检查安装目录权限。"
                else:
                    message = "组件正在使用或目录不可写。请重启后先打开组件管理再重试。"
            except Exception as exc:
                if key == "scan":
                    packages, items = {}, {}
                    message = "无法读取组件清单，请检查安装环境。"
                else:
                    message = f"操作失败，可重试。{exc}"
            try:
                self._finished.emit(files, packages, items, message)
            except RuntimeError:
                pass  # Window already closed.

        threading.Thread(target=run, daemon=True, name="qt-component").start()
