"""Split the locked Windows Qt distribution without modifying the build environment."""
from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from importlib import metadata
from pathlib import Path


def component(name: str) -> str | None:
    # Keep native libraries used indirectly by WebEngine, including Positioning,
    # Quick, Qml, OpenGL and PrintSupport. Only their optional clients move.
    if name.startswith("resources/") and ".debug." in name:
        return None
    if name.startswith("translations/"):
        if name.endswith(("_zh_CN.qm", "_zh_TW.qm", "_en.qm", "/en-US.pak", "/zh-CN.pak", "/zh-TW.pak")):
            return "base"
        return "languages"
    if name.endswith((".lib", ".pyi")) or name.startswith((
        "include/", "lib/", "glue/", "doc/", "typesystems/", "metatypes/", "scripts/",
        "plugins/designer/", "designer.exe", "assistant.exe", "linguist.exe", "uic.exe",
        "rcc.exe", "lrelease.exe", "lupdate.exe", "QtDesigner", "Qt6Designer", "Qt6Help", "QtHelp",
        "QtUiTools", "plugins/sqldrivers/",
    )):
        return "dev"
    if name.startswith(("Qt6Pdf", "QtPdf", "plugins/imageformats/qpdf.", "qml/QtQuick/Pdf/")):
        return "pdf"
    if name.startswith(("QtBluetooth.", "Qt6Bluetooth.")):
        return "bluetooth"
    if name == "Qt6SerialPort.dll":  # Also required by the NMEA positioning plugin.
        return "base"
    if name.startswith(("QtSerial", "Qt6Serial", "plugins/canbus/")):
        return "serial"
    if name.startswith(("Qt6Location", "QtLocation", "QtPositioning", "Qt6PositioningQuick",
                        "plugins/geoservices/", "plugins/position/", "qml/QtLocation/", "qml/QtPositioning/")):
        return "maps"
    if name.startswith(("QtCharts", "Qt6Charts", "QtDataVisualization", "Qt6DataVisualization",
                        "qml/QtCharts/", "qml/QtDataVisualization/")):
        return "charts"
    if name.startswith(("Qt3D", "Qt63D", "QtGraphs", "Qt6Graphs", "qml/QtGraphs/", "Qt6Quick3D", "QtQuick3D", "balsam", "qml/Qt3D/",
                        "qml/QtQuick3D/", "qml/QtQuick/Scene", "plugins/assetimporters/",
                        "plugins/geometryloaders/", "plugins/renderers/", "plugins/renderplugins/",
                        "plugins/sceneparsers/", "plugins/qmltooling/qmldbg_quick3dprofiler.")):
        return "3d"
    if name.startswith(("qml/", "qmlcachegen", "qmlformat", "qmlimportscanner", "qmllint", "qmlls",
                        "qmltyperegistrar", "qsb.exe", "svgtoqml", "plugins/qmllint/", "plugins/qmltooling/",
                        "Qt6QmlCompiler", "Qt6QuickControls", "Qt6QuickDialogs", "Qt6QuickTemplates",
                        "Qt6QuickVectorImage", "QtQuickControls", "QtQuickTest", "Qt6QuickTest",
                        "Qt6Labs", "Qt6VirtualKeyboard", "plugins/platforminputcontexts/")):
        return "qml"
    return "base"


def build_qt(staging: Path, output: Path, requirements: Path, base_url: str):
    qt = staging / "qt"
    qt.mkdir()
    groups = {}
    versions = {}
    pins = requirements.read_text(encoding="utf-8").splitlines()
    for package in ("pyside6", "pyside6-addons", "pyside6-essentials", "shiboken6"):
        dist = metadata.distribution(package)
        versions[package] = dist.version
        if f"{package}=={dist.version}" not in pins:
            raise RuntimeError(f"Build environment and lock disagree on {package}")
        for entry in dist.files:
            path = Path(entry)
            if path.is_absolute() or ".." in path.parts or "__pycache__" in path.parts:
                continue
            if path.parts[0] not in ("PySide6", "shiboken6") and not path.parts[0].endswith(".dist-info"):
                continue
            group = component(path.relative_to("PySide6").as_posix()) if path.parts[0] == "PySide6" else "base"
            if group:
                groups.setdefault(group, {})[path.as_posix()] = Path(dist.locate_file(entry))
    for name, source in groups.pop("base").items():
        target = qt / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    if not (qt / "PySide6/Qt6WebEngineCore.dll").is_file():
        raise RuntimeError("Windows x64 WebEngine is required")
    manifest = {"version": versions["pyside6"], "packages": {}}
    assets = []
    for key, files in sorted(groups.items()):
        archive = output / f"qt-{versions['pyside6']}-win64-{key}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for name, source in sorted(files.items()):
                info = zipfile.ZipInfo(name)
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, source.read_bytes())
        with archive.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        manifest["packages"][key] = dict(filename=archive.name, url=f"{base_url.rstrip('/')}/{archive.name}",
                                         sha256=sha, size=archive.stat().st_size, count=len(files))
        assets.append(archive)
    (qt / "components.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (qt / "exclude.txt").write_text("\n".join(versions) + "\n", encoding="ascii")
    (qt / "versions.txt").write_text("".join(f"{k}=={v}\n" for k, v in versions.items()), encoding="ascii")
    return assets
