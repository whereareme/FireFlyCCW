"""Split the locked Windows Qt distribution without modifying the build environment."""
from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from importlib import metadata
from pathlib import Path

from fireflyccw.qt_catalog import component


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
