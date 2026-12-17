"""Optional Qt packages for Windows distributions."""
from __future__ import annotations

import filecmp
import importlib
import json
import tempfile
import threading
import zipfile
from pathlib import Path

import PySide6
from PySide6.QtCore import QObject, Signal, Slot

from fireflyccw import QT_ROOT, updater


def _install(root: Path, key: str, package: dict, progress):
    if not package["sha256"]:
        raise ValueError("缺少组件校验信息。")
    with tempfile.TemporaryDirectory(dir=root) as folder:
        stage = Path(folder)
        archive = updater._download(
            package["url"], stage / "component.zip", timeout=120, stage="downloading",
            sha256=package["sha256"], progress=progress,
        )
        progress("installing", 100, "正在安装…")
        with zipfile.ZipFile(archive) as z:
            names = z.namelist()
            if len(names) != package["count"] or not names:
                raise ValueError("组件文件不完整。")
            for name in names:
                path = Path(name)
                if (not name.startswith("PySide6/") or ".." in path.parts
                        or not (root / path).resolve().is_relative_to(root / "PySide6")):
                    raise ValueError("组件文件路径无效。")
            z.extractall(stage)
        # Publish Python bindings last, after their DLLs. A retry can reuse
        # identical files even if the previous process closed mid-install.
        for name in sorted(names, key=lambda n: n.endswith(".pyd")):
            src, dst = stage / name, root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists() and filecmp.cmp(src, dst, shallow=False):
                continue
            src.replace(dst)
        importlib.invalidate_caches()
        marker = stage / "installed"
        marker.write_text(package["sha256"], encoding="ascii")
        marker.replace(root / f"{key}.installed")


class ComponentsBridge(QObject):
    changed = Signal("QVariantMap")
    _progress = Signal(str)
    _finished = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.packages = {}
        self.active = ""
        self.message = ""
        self._progress.connect(self._report)
        self._finished.connect(self._complete)
        if QT_ROOT:
            try:
                manifest = json.loads((QT_ROOT / "components.json").read_text(encoding="utf-8"))
                if manifest["version"] != PySide6.__version__:
                    raise ValueError
                self.packages = manifest["packages"]
            except (OSError, ValueError, KeyError, TypeError):
                self.message = "组件清单损坏或版本不符，请重新安装应用。"

    def _installed(self, key):
        try:
            return (QT_ROOT / f"{key}.installed").read_text(encoding="ascii") == self.packages[key]["sha256"]
        except (OSError, UnicodeError):
            return False

    @Slot(result="QVariantMap")
    def state(self):
        return dict(
            supported=bool(QT_ROOT), active=self.active, message=self.message,
            packages={key: dict(size=p["size"], installed=self._installed(key))
                      for key, p in self.packages.items()},
        )

    @Slot(str)
    def _report(self, message):
        self.message = message
        self.changed.emit(self.state())

    @Slot(str)
    def _complete(self, message):
        self.active = ""
        self._report(message)

    @Slot(str)
    def install(self, key):
        if self.active or key not in self.packages or self._installed(key):
            return
        self.active = key
        self._report("正在准备下载…")

        def progress(stage, percent, message):
            self._progress.emit(f"正在下载 {percent}%" if stage == "downloading" else message)

        def run():
            try:
                _install(QT_ROOT, key, self.packages[key], progress)
                message = "PDF 阅读组件已安装，可直接重试。" if key == "pdf" else "安装完成，重启后生效。"
            except PermissionError:
                message = "无法写入组件，请检查安装目录权限或关闭占用文件的程序后重试。"
            except Exception as exc:
                message = f"安装失败，可重新下载。{exc}"
            self._finished.emit(message)

        threading.Thread(target=run, daemon=True, name="qt-component-install").start()
