"""Small local raster previews; originals never go through the WebChannel."""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QSize, Qt
from PySide6.QtGui import QImageReader


def attachment_preview(folder: Path, stored_name: str) -> str:
    raw_folder = folder
    raw_path = raw_folder / stored_name
    if any(
        path.is_symlink() or bool(getattr(path, "is_junction", None) and path.is_junction())
        for path in (raw_folder, raw_path)
    ):
        return ""
    resolved_folder = raw_folder.resolve()
    path = raw_path.resolve()
    if path.parent != resolved_folder or not path.is_file():
        return ""
    try:
        stat = path.stat()
        return _thumbnail(str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return ""


def attachment_full_image(folder: Path, stored_name: str, max_edge: int = 2400) -> str:
    raw_folder = folder
    raw_path = raw_folder / stored_name
    if raw_folder.is_symlink() or raw_path.is_symlink():
        return ""
    resolved_folder = raw_folder.resolve()
    path = raw_path.resolve()
    if path.parent != resolved_folder or not path.is_file():
        return ""
    try:
        stat = path.stat()
        return _render_image(str(path), stat.st_mtime_ns, stat.st_size, max_edge)
    except OSError:
        return ""


@lru_cache(maxsize=256)
def _thumbnail(path: str, modified: int, size: int) -> str:
    return _render_image_uncached(path, 256)


@lru_cache(maxsize=8)
def _render_image(path: str, modified: int, size: int, max_edge: int) -> str:
    return _render_image_uncached(path, max_edge)


def clear_thumbnail_caches() -> None:
    _thumbnail.cache_clear()
    _render_image.cache_clear()


def _render_image_uncached(path: str, max_edge: int) -> str:
    reader = QImageReader(path)
    if bytes(reader.format()).lower() not in {b"png", b"jpeg", b"jpg", b"webp", b"gif", b"bmp"}:
        return ""
    dimensions = reader.size()
    if not dimensions.isValid() or dimensions.width() * dimensions.height() > 64_000_000:
        return ""
    reader.setAutoTransform(True)
    if dimensions.width() > max_edge or dimensions.height() > max_edge:
        reader.setScaledSize(dimensions.scaled(QSize(max_edge, max_edge), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        return ""
    use_jpeg = max_edge > 256 and not image.hasAlphaChannel()
    fmt = "JPEG" if use_jpeg else "PNG"
    mime = "image/jpeg" if use_jpeg else "image/png"
    quality = 88 if use_jpeg else -1
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    try:
        if not image.save(buffer, fmt, quality):
            return ""
        return f"data:{mime};base64," + bytes(buffer.data().toBase64()).decode("ascii")
    finally:
        buffer.close()
