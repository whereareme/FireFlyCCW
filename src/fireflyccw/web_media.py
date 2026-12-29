"""Web image search, SSRF-safe download, SVG/raster conversion, and workspace image preview tools."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import html
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import urllib.error
from urllib.parse import quote_plus, urlencode, urlsplit
import urllib.request

from langchain_core.tools import tool
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter
from PySide6.QtSvg import QSvgRenderer

from fireflyccw.coding.tools import resolve_path
from fireflyccw.image_gen import (
    ImageGenerationError,
    MAX_IMAGE_BYTES,
    MAX_IMAGE_DIMENSION,
    MAX_IMAGE_PIXELS,
    PNG_MAGIC,
    _SafeHTTPHandler,
    _SafeHTTPSHandler,
    _SafeRedirectHandler,
    _validate_image_url,
    ensure_png_bytes,
    save_figure_png,
)
from fireflyccw.search_settings import DEFAULTS, SEARCH_SETTINGS_PATH, SearchSettings
from fireflyccw.web_search import SEARCH_CANCELLED, search_error

logger = logging.getLogger(__name__)

APP_USER_AGENT = "FireFlyCCW/1.0 (https://github.com/fireflyccw; desktop assistant)"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_SVG_BYTES = 5 * 1024 * 1024
MAX_SVG_DIMENSION = 2048
MIN_SVG_PREVIEW_DIMENSION = 512
BING_IMAGE_SEARCH_URL = "https://www.bing.com/images/search?q={query}&form=HDRSC2"
CN_BING_IMAGE_SEARCH_URL = "https://cn.bing.com/images/search?q={query}&form=HDRSC2"
WIKIMEDIA_API_URL = "https://commons.wikimedia.org/w/api.php"
TAVILY_SEARCH_URL = "https://api.tavily.com/search"

_LOGO_QUERY_RE = re.compile(
    r"(?:\blogo\b|\bicon\b|\bsvg\b|\bfavicon\b|\bbrand\b|图标|标志|徽标|商标|标识|官方)",
    re.IGNORECASE,
)
_CJK_FILLER_RE = re.compile(
    r"(?:请|帮我|给我|找一张|找一个|找一下|下载|获取|一张|一个|的|官方|原图|高清|无背景|透明|图片|图标|标志|徽标|商标|标识)",
)
_SVG_TAG_RE = re.compile(rb"<svg(?:\s|>|/)", re.IGNORECASE)
_SVG_ENTITY_RE = re.compile(rb"<!ENTITY\b", re.IGNORECASE)
_HTML_HEAD_RE = re.compile(rb"^\s*(?:<!doctype\s+html\b|<html\b|<head\b|<body\b)", re.IGNORECASE)
_WIKIMEDIA_IMAGE_MIMES = {
    "image/svg+xml",
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "image/x-icon",
    "image/vnd.microsoft.icon",
}
_EXT_BY_FORMAT = {
    "svg": ".svg",
    "png": ".png",
    "jpeg": ".jpg",
    "jpg": ".jpg",
    "webp": ".webp",
    "gif": ".gif",
    "bmp": ".bmp",
    "ico": ".ico",
}


class WebMediaError(RuntimeError):
    """User-safe error raised when fetching or converting web/workspace images."""


def _is_svg_bytes(raw: bytes) -> bool:
    head = raw[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head.startswith(b"<"):
        return False
    if _HTML_HEAD_RE.match(head):
        return False
    return bool(_SVG_TAG_RE.search(head))


def _rasterize_svg_to_png(raw: bytes) -> tuple[bytes, dict]:
    if len(raw) > MAX_SVG_BYTES:
        raise WebMediaError("SVG 图像体积超过 5 MB 上限。")
    if _SVG_ENTITY_RE.search(raw):
        raise WebMediaError("SVG 包含不安全的实体定义，已拒绝渲染。")
    renderer = QSvgRenderer(QByteArray(raw))
    if not renderer.isValid():
        raise WebMediaError("SVG 图像无效或无法解析。")
    default_size = renderer.defaultSize()
    width = default_size.width()
    height = default_size.height()
    if width <= 0 or height <= 0:
        view_box = renderer.viewBoxF()
        width = int(round(view_box.width())) if view_box.width() > 0 else MIN_SVG_PREVIEW_DIMENSION
        height = int(round(view_box.height())) if view_box.height() > 0 else MIN_SVG_PREVIEW_DIMENSION
    width, height = max(1, width), max(1, height)
    longest = max(width, height)
    if longest < MIN_SVG_PREVIEW_DIMENSION:
        scale = MIN_SVG_PREVIEW_DIMENSION / longest
        width = max(1, int(round(width * scale)))
        height = max(1, int(round(height * scale)))
    elif longest > MAX_SVG_DIMENSION:
        scale = MAX_SVG_DIMENSION / longest
        width = max(1, int(round(width * scale)))
        height = max(1, int(round(height * scale)))

    image = QImage(width, height, QImage.Format.Format_RGBA8888)
    if image.isNull():
        raise WebMediaError("无法创建 SVG 渲染画布。")
    image.fill(0)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        renderer.render(painter)
    finally:
        painter.end()

    encoded = QBuffer()
    if not encoded.open(QIODevice.OpenModeFlag.WriteOnly):
        raise WebMediaError("无法初始化 PNG 编码缓冲。")
    try:
        if not image.save(encoded, "PNG"):
            raise WebMediaError("无法将 SVG 转换为 PNG 预览。")
        png_bytes = bytes(encoded.data())
    finally:
        encoded.close()
    if not png_bytes.startswith(PNG_MAGIC):
        raise WebMediaError("SVG 转换后的 PNG 数据无效。")
    return png_bytes, {"format": "svg", "width": width, "height": height}


def _select_best_ico_png(raw: bytes) -> tuple[bytes, dict] | None:
    qt_data = QByteArray(raw)
    buf = QBuffer()
    buf.setData(qt_data)
    if not buf.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    try:
        reader = QImageReader(buf)
        fmt = bytes(reader.format()).decode("ascii", errors="ignore").lower()
        if fmt != "ico" or reader.imageCount() <= 1:
            return None
        best_image = None
        best_area = 0
        for index in range(min(reader.imageCount(), 16)):
            if not reader.jumpToImage(index):
                continue
            size = reader.size()
            if (
                not size.isValid()
                or size.width() <= 0
                or size.height() <= 0
                or size.width() > MAX_IMAGE_DIMENSION
                or size.height() > MAX_IMAGE_DIMENSION
                or size.width() * size.height() > MAX_IMAGE_PIXELS
            ):
                continue
            area = size.width() * size.height()
            if area > best_area:
                candidate = reader.read()
                if not candidate.isNull():
                    best_image = candidate
                    best_area = area
        if best_image is None:
            return None
        out = QBuffer()
        if not out.open(QIODevice.OpenModeFlag.WriteOnly):
            return None
        try:
            if not best_image.save(out, "PNG"):
                return None
            png_bytes = bytes(out.data())
        finally:
            out.close()
        if not png_bytes.startswith(PNG_MAGIC):
            return None
        return png_bytes, {
            "format": "ico",
            "width": best_image.width(),
            "height": best_image.height(),
        }
    finally:
        buf.close()


def image_bytes_to_png(raw: bytes) -> tuple[bytes, dict]:
    """Validate and convert raster (PNG/JPG/WebP/GIF/BMP/ICO) or SVG bytes to PNG + metadata."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise WebMediaError("图像数据为空。")
    data = bytes(raw)
    if len(data) > MAX_IMAGE_BYTES:
        raise WebMediaError("图像体积超过 25 MB 上限。")
    if _HTML_HEAD_RE.match(data[:2048]):
        raise WebMediaError("目标地址返回的是网页 HTML，而不是图片文件。请改用真实图片直链。")
    if _is_svg_bytes(data):
        return _rasterize_svg_to_png(data)

    best_ico = _select_best_ico_png(data)
    if best_ico is not None:
        return best_ico

    qt_data = QByteArray(data)
    buf = QBuffer()
    buf.setData(qt_data)
    fmt = "png"
    width = 0
    height = 0
    if buf.open(QIODevice.OpenModeFlag.ReadOnly):
        try:
            reader = QImageReader(buf)
            fmt = bytes(reader.format()).decode("ascii", errors="ignore").lower() or "png"
            size = reader.size()
            if size.isValid():
                width, height = size.width(), size.height()
        finally:
            buf.close()
    try:
        png_bytes = ensure_png_bytes(data)
    except ImageGenerationError as error:
        raise WebMediaError(str(error)) from error
    return png_bytes, {"format": fmt, "width": width, "height": height}


def _safe_opener():
    proxies = urllib.request.getproxies()
    handlers = (
        [urllib.request.ProxyHandler(), urllib.request.HTTPHandler(), urllib.request.HTTPSHandler()]
        if proxies.get("http") or proxies.get("https")
        else [urllib.request.ProxyHandler({}), _SafeHTTPHandler(), _SafeHTTPSHandler()]
    )
    return urllib.request.build_opener(*handlers, _SafeRedirectHandler())


def _is_wikimedia_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == "wikimedia.org" or host.endswith(".wikimedia.org") or host.endswith(".wikipedia.org")


def download_web_image_bytes(
    url: str,
    *,
    timeout: float = 20.0,
    opener=None,
) -> tuple[bytes, str]:
    """Download public image/SVG bytes with SSRF protection and polite User-Agent handling."""
    use_default = opener is None or opener is urllib.request.urlopen
    try:
        safe_url = _validate_image_url(str(url or "").strip(), resolve_dns=use_default)
    except ImageGenerationError as error:
        raise WebMediaError(str(error)) from error

    user_agents = (
        [APP_USER_AGENT]
        if _is_wikimedia_host(safe_url)
        else [APP_USER_AGENT, BROWSER_USER_AGENT]
    )
    last_error: Exception | None = None
    for index, user_agent in enumerate(user_agents):
        req = urllib.request.Request(
            safe_url,
            headers={
                "User-Agent": user_agent,
                "Accept": "image/avif,image/webp,image/svg+xml,image/*,*/*;q=0.8",
            },
        )
        try:
            if use_default:
                response = _safe_opener().open(req, timeout=timeout)
            else:
                response = opener(req, timeout=timeout)
            with response as resp:
                final_url = getattr(resp, "geturl", lambda: safe_url)()
                try:
                    _validate_image_url(final_url, resolve_dns=use_default)
                except ImageGenerationError as error:
                    raise WebMediaError(str(error)) from error
                content_type = ""
                if getattr(resp, "headers", None) is not None:
                    content_type = str(resp.headers.get("Content-Type") or "").lower()
                if not use_default:
                    data = resp.read(MAX_IMAGE_BYTES + 1)
                else:
                    chunks, size = [], 0
                    while size <= MAX_IMAGE_BYTES:
                        chunk = resp.read(min(65536, MAX_IMAGE_BYTES + 1 - size))
                        if not chunk:
                            break
                        chunks.append(chunk)
                        size += len(chunk)
                    data = b"".join(chunks)
            if len(data) > MAX_IMAGE_BYTES:
                raise WebMediaError("下载的图像体积超过 25 MB 上限。")
            if "text/html" in content_type and not _is_svg_bytes(data):
                raise WebMediaError("目标链接返回的是网页而非图片文件，请改用图片直链 URL。")
            return data, final_url
        except urllib.error.HTTPError as error:
            code = error.code
            try:
                error.close()
            except Exception:
                pass
            last_error = f"HTTP {code}"
            if code == 403 and index + 1 < len(user_agents):
                continue
            if code == 404:
                raise WebMediaError("图片地址不存在（HTTP 404），请尝试其他候选链接。") from None
            if code in (401, 403):
                raise WebMediaError(f"目标站点拒绝下载该图片（HTTP {code}），请尝试其他来源。") from None
            if code == 429:
                raise WebMediaError("目标图片站点限流（HTTP 429），请稍后或换一个候选链接重试。") from None
            raise WebMediaError(f"下载图片失败（HTTP {code}）。") from None
        except WebMediaError:
            raise
        except ImageGenerationError as error:
            raise WebMediaError(str(error)) from error
        except Exception as error:
            last_error = error
            if isinstance(error, TimeoutError) or "Timeout" in type(error).__name__:
                raise WebMediaError("下载图片超时，请尝试其他候选链接。") from error
            raise WebMediaError("下载图片失败，请检查网络或更换候选链接。") from error
    raise WebMediaError(f"下载图片失败：{last_error}")


def _wikimedia_query_text(query: str) -> str:
    cleaned = " ".join(_CJK_FILLER_RE.sub(" ", query).split())
    if not cleaned:
        cleaned = query.strip()
    if _LOGO_QUERY_RE.search(query) and not re.search(r"\b(?:logo|icon|svg)\b", cleaned, re.IGNORECASE):
        cleaned = f"{cleaned} logo"
    return cleaned.strip()


def _search_wikimedia_images(query: str, *, max_results: int = 5, timeout: float = 10.0, opener=None) -> list[dict]:
    wiki_query = _wikimedia_query_text(query)
    if not wiki_query:
        return []
    url = WIKIMEDIA_API_URL + "?" + urlencode({
        "action": "query",
        "generator": "search",
        "gsrnamespace": 6,
        "gsrsearch": wiki_query,
        "gsrlimit": max(1, min(max_results * 2, 12)),
        "prop": "imageinfo",
        "iiprop": "url|size|mime",
        "iiurlwidth": 512,
        "format": "json",
    })
    req = urllib.request.Request(url, headers={"User-Agent": APP_USER_AGENT, "Accept": "application/json"})
    run_open = urllib.request.urlopen if opener is None else opener
    with run_open(req, timeout=timeout) as resp:
        payload = json.loads(resp.read(1_000_000).decode("utf-8", errors="replace"))
    pages = (payload.get("query") or {}).get("pages") or {}
    if not isinstance(pages, dict):
        return []
    ordered = sorted(pages.values(), key=lambda item: item.get("index", 9999) if isinstance(item, dict) else 9999)
    results = []
    for page in ordered:
        if not isinstance(page, dict):
            continue
        infos = page.get("imageinfo")
        if not isinstance(infos, list) or not infos or not isinstance(infos[0], dict):
            continue
        info = infos[0]
        mime = str(info.get("mime") or "").lower()
        image_url = str(info.get("url") or "").strip()
        if mime not in _WIKIMEDIA_IMAGE_MIMES or not image_url.startswith(("https://", "http://")):
            continue
        title = str(page.get("title") or "").removeprefix("File:").strip()
        item = {
            "title": title,
            "image_url": image_url,
            "page_url": str(info.get("descriptionurl") or ""),
            "mime": mime,
            "width": info.get("width") or 0,
            "height": info.get("height") or 0,
            "source": "wikimedia",
        }
        thumb = str(info.get("thumburl") or "").strip()
        if thumb.startswith(("https://", "http://")):
            item["preview_url"] = thumb
        results.append(item)
        if len(results) >= max_results:
            break
    return results


def parse_bing_image_results(html_text: str, *, max_results: int = 6) -> list[dict]:
    matches = re.findall(r'\bm="([^"]+)"', html_text or "")
    results = []
    seen = set()
    for raw in matches:
        try:
            obj = json.loads(html.unescape(raw))
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        image_url = str(obj.get("murl") or "").strip()
        if not image_url.startswith(("https://", "http://")) or image_url in seen:
            continue
        seen.add(image_url)
        item = {
            "title": " ".join(str(obj.get("t") or "").split())[:160],
            "image_url": image_url,
            "page_url": str(obj.get("purl") or "").strip(),
            "source": "bing",
        }
        thumb = str(obj.get("turl") or "").strip()
        if thumb.startswith(("https://", "http://")):
            item["preview_url"] = thumb
        results.append(item)
        if len(results) >= max_results:
            break
    return results


def _search_bing_images(query: str, *, max_results: int = 6, timeout: float = 10.0, opener=None) -> list[dict]:
    """Search Bing image endpoints with a regional fallback.

    Real Chinese queries start at cn.bing.com because it is reachable in the
    deployment network. Injected openers retain the historical www-first call
    so existing URL assertions remain stable.
    """
    has_cjk = bool(re.search(r"[\u3400-\u9fff]", query))
    if opener is not None:
        templates = (BING_IMAGE_SEARCH_URL, CN_BING_IMAGE_SEARCH_URL)
    elif has_cjk:
        templates = (CN_BING_IMAGE_SEARCH_URL, BING_IMAGE_SEARCH_URL)
    else:
        templates = (BING_IMAGE_SEARCH_URL, CN_BING_IMAGE_SEARCH_URL)
    run_open = urllib.request.urlopen if opener is None else opener
    last_error = None
    for template in templates:
        url = template.format(query=quote_plus(query))
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": BROWSER_USER_AGENT,
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )
        try:
            with run_open(req, timeout=timeout) as resp:
                html_text = resp.read(1_500_000).decode("utf-8", errors="replace")
            results = parse_bing_image_results(html_text, max_results=max_results)
            if results:
                return results
        except Exception as error:
            last_error = error
            continue
    if last_error is not None:
        raise last_error
    return []


def _search_tavily_images(
    query: str,
    api_key: str,
    *,
    max_results: int = 5,
    timeout: float = 10.0,
    opener=None,
) -> list[dict]:
    body = json.dumps({
        "query": query,
        "search_depth": "basic",
        "max_results": max(1, min(max_results, 6)),
        "include_images": True,
        "include_image_descriptions": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        TAVILY_SEARCH_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": APP_USER_AGENT,
        },
    )
    run_open = urllib.request.urlopen if opener is None else opener
    with run_open(req, timeout=timeout) as resp:
        payload = json.loads(resp.read(1_000_000).decode("utf-8", errors="replace"))
    images = payload.get("images") if isinstance(payload, dict) else None
    if not isinstance(images, list):
        return []
    results = []
    for entry in images:
        if isinstance(entry, str) and entry.startswith(("https://", "http://")):
            results.append({"title": "", "image_url": entry, "page_url": "", "source": "tavily"})
        elif isinstance(entry, dict):
            url = str(entry.get("url") or "").strip()
            if url.startswith(("https://", "http://")):
                results.append({
                    "title": " ".join(str(entry.get("description") or "").split())[:160],
                    "image_url": url,
                    "page_url": "",
                    "source": "tavily",
                })
        if len(results) >= max_results:
            break
    return results


def search_web_image_candidates(
    query: str,
    *,
    max_results: int = 6,
    config: dict | None = None,
    settings_path=None,
    environ=None,
    opener=None,
) -> dict:
    """Search public image and official vector logo sources."""
    if not isinstance(query, str) or not query.strip():
        return {"ok": False, "error": "图片搜索关键词不能为空。", "results": []}
    if len(query) > 300:
        return {"ok": False, "error": "图片搜索关键词过长，最多 300 字符。", "results": []}
    query = " ".join(query.split())
    try:
        limit = max(1, min(int(max_results), 10))
    except (TypeError, ValueError):
        limit = 6

    try:
        effective = (
            SearchSettings(
                path=SEARCH_SETTINGS_PATH if settings_path is None else settings_path,
                environ=environ,
            ).effective_config()
            if config is None
            else SearchSettings.updated(DEFAULTS, config)
        )
    except (ValueError, OSError):
        return {"ok": False, "error": "搜索配置无法读取，请检查联网搜索设置。", "results": []}
    if not effective["enabled"]:
        return {"ok": False, "error": "联网搜索已在设置中关闭。", "results": []}

    cancelled = SEARCH_CANCELLED.get()
    if cancelled is not None and cancelled.is_set():
        return {"ok": False, "error": "搜索请求已取消。", "results": []}

    prefer_wikimedia = bool(_LOGO_QUERY_RE.search(query))
    tavily_key = (effective.get("tavily") or {}).get("api_key", "")
    tasks: list[tuple[str, object]] = [
        ("wikimedia", lambda: _search_wikimedia_images(query, max_results=limit, opener=opener)),
        ("bing", lambda: _search_bing_images(query, max_results=limit, opener=opener)),
    ]
    if tavily_key:
        tasks.append(("tavily", lambda: _search_tavily_images(query, tavily_key, max_results=limit, opener=opener)))

    buckets: dict[str, list[dict]] = {}
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
        futures = {name: executor.submit(fn) for name, fn in tasks}
        for name, future in futures.items():
            try:
                buckets[name] = future.result() or []
            except Exception as error:
                buckets[name] = []
                errors.append(f"{name}: {search_error(error)}")

    merged: list[dict] = []
    seen: set[str] = set()

    def take(source_name: str, count: int) -> None:
        taken = 0
        for item in buckets.get(source_name, []):
            url = item.get("image_url", "")
            if not url or url in seen:
                continue
            seen.add(url)
            merged.append(item)
            taken += 1
            if taken >= count or len(merged) >= limit:
                break

    if prefer_wikimedia:
        take("wikimedia", max(3, (limit + 1) // 2))
        take("bing", limit)
        take("tavily", limit)
        take("wikimedia", limit)
    else:
        take("bing", max(3, (limit + 1) // 2))
        take("tavily", 2)
        take("wikimedia", limit)
        take("bing", limit)

    if not merged:
        return {
            "ok": False,
            "error": errors[0] if errors else "未找到匹配的网络图片，请尝试换用更简洁的英文或中文关键词。",
            "results": [],
        }

    return {
        "ok": True,
        "query": query,
        "results": merged[:limit],
        "sources": sorted({item["source"] for item in merged[:limit]}),
    }


def _save_original_bytes_in_workspace(workspace_root: Path, save_path: str, raw: bytes, detected_format: str) -> str:
    cleaned = str(save_path or "").strip()
    if not cleaned:
        raise WebMediaError("保存路径不能为空。")
    try:
        target = resolve_path(workspace_root, cleaned)
    except (OSError, ValueError) as error:
        raise WebMediaError(f"保存路径无效：{error}") from error
    if target.exists() and target.is_dir():
        raise WebMediaError("保存路径不能是目录，请指定具体文件名。")
    if not target.suffix:
        target = target.with_suffix(_EXT_BY_FORMAT.get(detected_format, ".png"))
        try:
            target = resolve_path(workspace_root, target)
        except (OSError, ValueError) as error:
            raise WebMediaError(f"保存路径无效：{error}") from error
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".media-", dir=target.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        os.replace(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)
    return target.relative_to(resolve_path(workspace_root)).as_posix()


def _jpeg_thumbnail_base64(png_bytes: bytes, max_dimension: int = 768) -> str | None:
    """Encode a bounded JPEG thumbnail for vision-capable tool callers."""
    try:
        image = QImage()
        if not image.loadFromData(png_bytes, "PNG") or image.isNull():
            return None
        if max(image.width(), image.height()) > max_dimension:
            image = image.scaled(
                max_dimension, max_dimension,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        output = QBuffer()
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            return None
        try:
            if not image.save(output, "JPEG", 85):
                return None
            return base64.b64encode(bytes(output.data())).decode("ascii")
        finally:
            output.close()
    except Exception:
        return None

def web_media_tools(
    *,
    figures_dir: Path,
    search_settings=None,
    workspace_root: Path | None = None,
    allow_save: bool = True,
    opener=None,
    vision: bool = False,
) -> list:
    """Create LangChain tools for searching and fetching real web images/logos."""
    figures_path = Path(figures_dir)

    @tool("search_web_images")
    def search_web_images(query: str, max_results: int = 6) -> str:
        """联网检索真实公开图片、官方 Logo、SVG 图标或素材链接（支持 Wikimedia Commons / Bing / Tavily）。

        当用户要求查找官方图标、品牌 Logo、真实照片、原图或网络配图时，必须先调用此工具获取真实图片链接，
        不要用 generate_image 仿造官方原图。
        提示：查询国际品牌/软件官方图标时，优先使用简洁英文词（如 "ChatGPT logo"、"OpenAI icon"、"Python logo"）以命中高清 SVG/PNG。
        拿到候选 URL 后，调用 fetch_web_image 下载并在对话中直接展示给用户。
        """
        payload = search_web_image_candidates(
            query,
            max_results=max_results,
            settings_path=getattr(search_settings, "path", None),
            environ=getattr(search_settings, "environ", None),
            opener=opener,
        )
        return json.dumps(payload, ensure_ascii=False)

    @tool("fetch_web_image")
    def fetch_web_image(url: str, caption: str = "", save_path: str = "") -> str:
        """从公开 URL 安全下载真实图片或 SVG 图标，转存为可在对话区直接预览和保存的内联图片。

        支持 PNG、JPEG、WebP、GIF、BMP、ICO 与 SVG（SVG 会自动高质量光栅化用于对话预览）。
        参数：
        - url: 图片或 SVG 的直链 URL（通常来自 search_web_images 返回的 image_url 或 preview_url）。
        - caption: 简短中文图注。
        - save_path: 可选，仅编程/写作工作区可用；若指定仓库内相对路径（如 "assets/icons/openai.svg"），
          会同时将原始无损文件（如原始 SVG/PNG）保存到当前工作区。

        成功后返回的 JSON 包含 markdown 字段（`![图注](firefly-figure://...)`），
        必须在最终回复正文中单独成行原样嵌入该 markdown 语法，用户即可直接在界面看到原图并点击保存。
        """
        try:
            raw, final_url = download_web_image_bytes(url, opener=opener)
            png_bytes, meta = image_bytes_to_png(raw)
            figure_id, _ = save_figure_png(png_bytes, figures_path)
        except (WebMediaError, ImageGenerationError) as error:
            return json.dumps({"ok": False, "error": str(error), "url": str(url or "")}, ensure_ascii=False)
        except Exception as error:
            logger.warning("fetch_web_image failed (%s)", type(error).__name__)
            return json.dumps({"ok": False, "error": f"下载图片失败（{type(error).__name__}）。"}, ensure_ascii=False)

        alt = re.sub(r"[\[\]\r\n]+", " ", (caption or "网络图片").strip()).strip() or "网络图片"
        result = {
            "ok": True,
            "figure_id": figure_id,
            "markdown": f"![{alt}](firefly-figure://{figure_id})",
            "source_url": final_url,
            "format": meta.get("format", "png"),
            "width": meta.get("width", 0),
            "height": meta.get("height", 0),
            "bytes": len(raw),
        }
        if save_path and str(save_path).strip():
            if workspace_root is None:
                result["save_warning"] = "当前模式没有关联项目工作区，已生成对话预览图，用户可点击图片保存。"
            elif not allow_save:
                result["save_warning"] = "当前为只读模式，未写入工作区文件，仅生成对话预览图。"
            else:
                try:
                    result["saved_path"] = _save_original_bytes_in_workspace(
                        Path(workspace_root), save_path, raw, meta.get("format", "png")
                    )
                except WebMediaError as error:
                    result["save_warning"] = str(error)
        payload = json.dumps(result, ensure_ascii=False)
        if vision:
            thumb_b64 = _jpeg_thumbnail_base64(png_bytes)
            if thumb_b64:
                return [
                    {"type": "text", "text": payload},
                    {"type": "image", "mime_type": "image/jpeg", "base64": thumb_b64},
                ]
        return payload

    return [search_web_images, fetch_web_image]


def workspace_image_tool(workspace_root: Path, *, figures_dir: Path):
    """Create a read-only tool that renders an in-workspace image or SVG inline in chat."""
    root = Path(workspace_root)
    figures_path = Path(figures_dir)

    @tool("show_workspace_image")
    def show_workspace_image(file_path: str, caption: str = "") -> str:
        """将当前工作区内的本地图片或 SVG 文件转为对话区内联预览图。

        当你在工作区生成、修改或下载了图片/SVG 图标，希望让用户在对话区直接看到效果并可点击保存时调用。
        返回 JSON 中的 markdown 字段包含 `![图注](firefly-figure://...)`，请在回复正文中原样嵌入。
        """
        try:
            target = resolve_path(root, file_path)
            if not target.is_file():
                raise WebMediaError("指定图片文件不存在。")
            if target.stat().st_size > MAX_IMAGE_BYTES:
                raise WebMediaError("图片文件超过 25 MB 限制。")
            raw = target.read_bytes()
            png_bytes, meta = image_bytes_to_png(raw)
            figure_id, _ = save_figure_png(png_bytes, figures_path)
        except (WebMediaError, ImageGenerationError, OSError, ValueError) as error:
            return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)

        alt = re.sub(r"[\[\]\r\n]+", " ", (caption or target.name).strip()).strip() or target.name
        return json.dumps({
            "ok": True,
            "figure_id": figure_id,
            "markdown": f"![{alt}](firefly-figure://{figure_id})",
            "path": target.relative_to(resolve_path(root)).as_posix(),
            "format": meta.get("format", "png"),
            "width": meta.get("width", 0),
            "height": meta.get("height", 0),
        }, ensure_ascii=False)

    return show_workspace_image
