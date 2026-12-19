"""In-app update discovery and packaged-wheel hot updates."""

from __future__ import annotations

import concurrent.futures
import hashlib
import http.client
import importlib.metadata
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from functools import total_ordering
from pathlib import Path
from typing import Callable


DEFAULT_MANIFEST_URL = (
    "https://github.com/whereareme/FireFlyCCW/releases/latest/download/latest.json"
)
GITHUB_RELEASES_URL = "https://api.github.com/repos/whereareme/FireFlyCCW/releases/latest"
DEFAULT_RELEASE_PAGE = "https://github.com/whereareme/FireFlyCCW/releases/latest"
GITHUB_MIRRORS = (
    "https://hk.gh-proxy.org/",
    "https://cdn.gh-proxy.org/",
    "https://gh-proxy.org/",
    "https://gh-proxy.com/",
    "https://ghfast.top/",
)
_READ_CHUNK_SIZE = 128 * 1024
_CHUNKED_MIN_BYTES = 2 * 1024 * 1024
_CHUNKED_MAX_WORKERS = 4
_LOW_SPEED_MIN_BYTES_PER_SEC = 48 * 1024
_LOW_SPEED_GRACE_SECONDS = 8.0
_LOW_SPEED_WINDOW_SECONDS = 6.0
_PROGRESS_INTERVAL_SECONDS = 0.25
PYPI_MIRRORS = (
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.aliyun.com/pypi/simple/",
    "https://mirrors.cloud.tencent.com/pypi/simple",
    "https://pypi.org/simple",
)
_VERSION_RE = re.compile(r"^[vV]?\s*(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
_SHA_RE = re.compile(r"(?i)\b([0-9a-f]{64})\s+\*?(.+?)\s*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_WHEEL_FILENAME_RE = re.compile(r"^fireflyccw-[A-Za-z0-9._-]+\.whl$")
_REQUIREMENTS_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.txt$")
logger = logging.getLogger(__name__)


class UpdateError(RuntimeError):
    """A user-facing update failure."""


@total_ordering
@dataclass(frozen=True)
class ParsedVersion:
    release: tuple[int, ...]
    prerelease: tuple[tuple[int, object], ...]

    def _release(self):
        release = self.release
        while len(release) > 1 and release[-1] == 0:
            release = release[:-1]
        return release

    def __eq__(self, other):
        if not isinstance(other, ParsedVersion):
            return NotImplemented
        return self._release() == other._release() and self.prerelease == other.prerelease

    def __lt__(self, other):
        if not isinstance(other, ParsedVersion):
            return NotImplemented
        if self._release() != other._release():
            return self._release() < other._release()
        if not self.prerelease:
            return False
        if not other.prerelease:
            return True
        for left, right in zip(self.prerelease, other.prerelease):
            if left == right:
                continue
            if left[0] != right[0]:
                return left[0] < right[0]
            return left[1] < right[1]
        return len(self.prerelease) < len(other.prerelease)

    def __str__(self) -> str:
        release = ".".join(str(part) for part in self.release)
        if not self.prerelease:
            return release
        return f"{release}-" + ".".join(str(part[1]) for part in self.prerelease)


def parse_version(value: str) -> ParsedVersion:
    if not isinstance(value, str):
        raise ValueError("版本号必须是文本。")
    match = _VERSION_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"版本号格式无效：{value[:80]}")
    release = tuple(int(part) for part in match.group(1).split("."))
    prerelease = []
    for part in (match.group(2).split(".") if match.group(2) else ()):
        if not part:
            raise ValueError("版本号预发布标签无效。")
        if part.isdigit():
            prerelease.append((0, int(part)))
        else:
            prerelease.append((1, part.lower()))
    return ParsedVersion(release, tuple(prerelease))


def is_newer_version(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def _split_build(version: str) -> tuple[str, int]:
    # Older clients already compare the fourth numeric component. Keep it on
    # the wire and in wheel metadata, but hide it in the application UI.
    match = re.fullmatch(r"[vV]?(\d+\.\d+\.\d+)\.(\d+)", version)
    if match:
        return match[1], int(match[2])
    return version.lstrip("vV"), 0


def display_version(version: str) -> str:
    return _split_build(version)[0]


def _manifest_build(manifest: dict) -> str:
    version = str(manifest["version"]).strip().lstrip("vV")
    parse_version(version)
    base, embedded = _split_build(version)
    revision = manifest.get("revision", embedded)
    if type(revision) is not int or revision < 0:
        raise UpdateError("更新清单中的修订号必须是非负整数。")
    if base != version and revision != embedded:
        raise UpdateError("更新清单中的修订号和版本号不一致。")
    if revision and not re.fullmatch(r"\d+\.\d+\.\d+", base):
        raise UpdateError("修复补丁必须指定三段正式版本号。")
    return f"{base}.{revision}" if revision else base


def current_app_version() -> str:
    try:
        return importlib.metadata.version("fireflyccw")
    except importlib.metadata.PackageNotFoundError:
        pass
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        return str(data["project"]["version"]).strip()
    except (OSError, KeyError, TypeError, ValueError, tomllib.TOMLDecodeError):
        return "0.1.0"


def validate_update_url(url: str) -> str:
    if not isinstance(url, str):
        raise UpdateError("更新地址无效。")
    candidate = url.strip()
    if any(char in candidate for char in ("\r", "\n", "\x00")):
        raise UpdateError("更新地址无效。")
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise UpdateError("更新地址只允许使用 http:// 或 https://。")
    return candidate


def _safe_url(value, *, required=False):
    if not value:
        if required:
            raise UpdateError("更新清单缺少下载地址。")
        return ""
    return validate_update_url(str(value))


def _check_https_response(request_url: str, response) -> str:
    final_url = response.geturl() if hasattr(response, "geturl") else request_url
    validate_update_url(final_url)
    if (
        urllib.parse.urlsplit(request_url).scheme.lower() == "https"
        and urllib.parse.urlsplit(final_url).scheme.lower() != "https"
    ):
        raise UpdateError("更新地址禁止从 HTTPS 降级到 HTTP。")
    return final_url


def _fetch_bytes(url: str, *, timeout: int) -> bytes:
    try:
        request = urllib.request.Request(
            validate_update_url(url),
            headers={
                "User-Agent": f"FireFlyCCW/{current_app_version()}",
                "Cache-Control": "no-cache",
            },
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            _check_https_response(url, response)
            return response.read()
    except urllib.error.HTTPError as error:
        failure = UpdateError(f"更新服务器返回 HTTP {error.code}。")
        failure.status_code = error.code
        raise failure from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, UnicodeDecodeError, ValueError):
        raise UpdateError("无法连接更新服务器，请检查网络后重试。") from None


def _race_latest_manifest(candidates: list[str], *, timeout: int = 8, grace_seconds: float = 1.5) -> dict:
    if len(candidates) == 1:
        return _normalize_manifest(_fetch_json(candidates[0], timeout=timeout))
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=min(len(candidates), 6),
        thread_name_prefix="firefly-update-manifest",
    )
    pending = {
        executor.submit(lambda u: _normalize_manifest(_fetch_json(u, timeout=timeout)), candidate)
        for candidate in candidates
    }
    best: dict | None = None
    best_ver: ParsedVersion | None = None
    last_error: UpdateError | None = None
    deadline = time.monotonic() + timeout
    grace_deadline: float | None = None
    try:
        while pending:
            now = time.monotonic()
            limit = min(deadline, grace_deadline) if grace_deadline is not None else deadline
            wait_for = limit - now
            if wait_for <= 0:
                break
            done, pending = concurrent.futures.wait(
                pending,
                timeout=wait_for,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            if not done:
                break
            for future in done:
                try:
                    manifest = future.result()
                except UpdateError as error:
                    last_error = error
                    continue
                ver = parse_version(manifest["version"])
                if best is None or ver > best_ver:
                    best = manifest
                    best_ver = ver
                if grace_deadline is None:
                    grace_deadline = time.monotonic() + grace_seconds
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    if best is not None:
        return best
    if last_error is not None:
        raise last_error
    raise UpdateError("无法连接更新服务器，请检查网络后重试。")


def _race_candidates(candidates: list[str], worker: Callable[[str], object]):
    if not candidates:
        return None
    if len(candidates) == 1:
        return worker(candidates[0])
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=min(len(candidates), 6),
        thread_name_prefix="firefly-update-race",
    )
    futures = [executor.submit(worker, candidate) for candidate in candidates]
    last_error = None
    try:
        for future in concurrent.futures.as_completed(futures):
            try:
                return future.result()
            except UpdateError as error:
                last_error = error
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    if last_error is not None:
        raise last_error
    raise UpdateError("无法连接更新服务器，请检查网络后重试。")


def _github_candidate_urls(url: str, *, allow_mirrors: bool = True, environ=None) -> list[str]:
    validate_update_url(url)
    candidates = [url]
    if allow_mirrors and url.startswith("https://github.com/whereareme/FireFlyCCW/"):
        environ = os.environ if environ is None else environ
        configured = re.split(r"[\s,]+", environ.get("FIREFLY_GITHUB_MIRRORS", "").strip())
        mirrors = configured if any(configured) else list(GITHUB_MIRRORS)
        for mirror in mirrors:
            mirror = mirror.strip()
            if not mirror:
                continue
            try:
                if urllib.parse.urlsplit(mirror).scheme.lower() != "https":
                    continue
                validate_update_url(mirror)
            except UpdateError:
                continue
            candidates.append(f"{mirror.rstrip('/')}/{url}")
    return candidates


def _fetch_json(url: str, *, timeout: int = 15) -> dict:
    try:
        payload = json.loads(_fetch_bytes(url, timeout=timeout).decode("utf-8"))
    except json.JSONDecodeError:
        raise UpdateError("更新清单格式无效。") from None
    if not isinstance(payload, dict):
        raise UpdateError("更新清单格式无效。")
    return payload


def _parse_checksums(text: str) -> dict[str, str]:
    result = {}
    for line in text.splitlines():
        match = _SHA_RE.match(line.strip())
        if match:
            result[Path(match.group(2).strip().strip('"')).name] = match.group(1).lower()
    return result


def _asset_map(release: dict) -> dict[str, dict]:
    assets = {}
    for asset in release.get("assets", []):
        if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
            continue
        name = asset["name"]
        url = asset.get("browser_download_url")
        if url:
            assets[name] = {"filename": name, "url": _safe_url(url)}
    return assets


def _github_manifest(release: dict) -> dict:
    assets = _asset_map(release)
    wheel = next((item for name, item in assets.items() if name.startswith("fireflyccw-") and name.endswith(".whl")), None)
    requirements = assets.get("requirements.lock.txt")
    checksums = assets.get("SHA256SUMS.txt")
    checksums_map = {}
    if checksums and (wheel is not None or requirements is not None):
        checksum_text = None
        try:
            checksum_text = _race_candidates(
                _github_candidate_urls(checksums["url"]),
                lambda candidate: _fetch_bytes(candidate, timeout=10).decode("utf-8", "replace"),
            )
        except UpdateError:
            checksum_text = None
        if checksum_text is not None:
            checksums_map = _parse_checksums(checksum_text)
    if wheel is not None:
        wheel["sha256"] = checksums_map.get(wheel["filename"], "")
    if requirements is not None:
        requirements["sha256"] = checksums_map.get(requirements["filename"], "")
    tag = str(release.get("tag_name") or "").strip()
    version = tag.lstrip("vV") or str(release.get("name") or "").strip()
    return {
        "version": version,
        "tag": tag or f"v{version}",
        "published_at": release.get("published_at") or "",
        "notes": str(release.get("body") or ""),
        "release_url": _safe_url(release.get("html_url") or DEFAULT_RELEASE_PAGE),
        "wheel": wheel,
        "requirements": requirements,
        "checksums_url": checksums["url"] if checksums else "",
    }


def _normalize_manifest(manifest: dict, *, require_wheel: bool = False) -> dict:
    try:
        version = _manifest_build(manifest)
    except (KeyError, TypeError, ValueError):
        raise UpdateError("更新清单缺少有效版本号。") from None
    result = dict(manifest)
    result["version"] = version
    result["revision"] = _split_build(version)[1]
    result["notes"] = str(manifest.get("notes") or "")
    result["release_url"] = _safe_url(manifest.get("release_url") or DEFAULT_RELEASE_PAGE)
    wheel = manifest.get("wheel")
    if isinstance(wheel, str):
        wheel = {"filename": Path(urllib.parse.urlsplit(wheel).path).name, "url": wheel}
    if wheel is None:
        if require_wheel:
            raise UpdateError("更新清单缺少 wheel。")
        result["wheel"] = None
    elif not isinstance(wheel, dict):
        raise UpdateError("更新清单缺少 wheel。")
    else:
        wheel = dict(wheel)
        wheel["filename"] = str(wheel.get("filename") or Path(urllib.parse.urlsplit(str(wheel.get("url") or "")).path).name)
        if not _WHEEL_FILENAME_RE.fullmatch(wheel["filename"]):
            raise UpdateError("更新清单中的 wheel 文件名无效。")
        wheel["url"] = _safe_url(wheel.get("url"), required=True)
        wheel["sha256"] = str(wheel.get("sha256") or "")
        result["wheel"] = wheel
    requirements = manifest.get("requirements")
    if isinstance(requirements, str):
        requirements = {"filename": Path(urllib.parse.urlsplit(requirements).path).name, "url": requirements}
    if isinstance(requirements, dict):
        requirements = dict(requirements)
        requirements["filename"] = str(
            requirements.get("filename")
            or Path(urllib.parse.urlsplit(str(requirements.get("url") or "")).path).name
            or "requirements.lock.txt"
        )
        if (
            not _REQUIREMENTS_FILENAME_RE.fullmatch(requirements["filename"])
            or (result["wheel"] is not None and requirements["filename"] == result["wheel"]["filename"])
        ):
            raise UpdateError("更新清单中的 requirements 文件名无效。")
        requirements["url"] = _safe_url(requirements.get("url"), required=True)
        requirements["sha256"] = str(requirements.get("sha256") or "")
        result["requirements"] = requirements
    else:
        result["requirements"] = None
    if manifest.get("checksums_url"):
        result["checksums_url"] = _safe_url(manifest["checksums_url"])
    return result


def resolve_update_manifest(feed_url: str | None = None) -> dict:
    custom = feed_url or os.environ.get("FIREFLY_UPDATE_URL")
    url = validate_update_url(custom or DEFAULT_MANIFEST_URL)
    if not custom:
        candidates = _github_candidate_urls(DEFAULT_MANIFEST_URL)
        try:
            return _race_latest_manifest(candidates, timeout=8)
        except UpdateError:
            return _normalize_manifest(_github_manifest(_fetch_json(GITHUB_RELEASES_URL, timeout=12)))
    try:
        return _normalize_manifest(_fetch_json(url))
    except UpdateError as error:
        if getattr(error, "status_code", None) == 404:
            raise UpdateError("自定义更新源未找到 latest.json。") from None
        raise


def source_checkout(source_root: Path | None = None) -> bool:
    source_root = Path(source_root) if source_root is not None else Path(__file__).resolve().parents[2]
    # GitHub source ZIPs also use editable installs. uv sync would undo
    # an in-place wheel upgrade when the source launcher runs again.
    return (source_root / "pyproject.toml").is_file() and (
        (source_root / ".git").exists() or (source_root / "src/fireflyccw/cli.py").is_file()
    )


def deployment_info(*, source_root: Path | None = None, bundle_root: Path | None = None) -> dict:
    source = source_checkout(source_root) if (source_root is not None or bundle_root is None) else False
    bundle = Path(bundle_root) if bundle_root is not None else None
    if bundle is None:
        executable = Path(sys.executable)
        for candidate in (executable.parent.parent.parent, executable.parent.parent):
            if (candidate / "app").is_dir():
                bundle = candidate
                break
    bundle = bundle.resolve() if bundle is not None else None
    app_root = bundle / "app" if bundle else None
    try:
        importlib.metadata.distribution("fireflyccw")
        installed_distribution = True
    except importlib.metadata.PackageNotFoundError:
        installed_distribution = False
    if source:
        root = Path(source_root) if source_root is not None else Path(__file__).resolve().parents[2]
        if (root / ".git").exists():
            reason = "当前以源码模式运行，请退出后使用 git pull 更新，再重新启动。"
        else:
            reason = ("当前以源码模式运行。请退出流萤，将新版解压到新目录，复制原目录的 "
                      ".fireflycw 文件夹及 .env 文件（如有）到新目录，再启动。建议使用 Windows 便携包，后续可在应用内更新。")
    elif (app_root is not None and app_root.is_dir()) or installed_distribution:
        reason = ""
    else:
        reason = "当前安装方式不支持增量热更新，请下载完整安装包。"
    return {
        "source_checkout": source,
        "bundle_root": bundle,
        "app_root": app_root,
        "venv_root": bundle / ".venv" if bundle else None,
        "can_hot_update": bool(not source and ((app_root is not None and app_root.is_dir()) or installed_distribution)),
        "hot_update_reason": reason,
    }


def check_for_updates(
    *,
    feed_url: str | None = None,
    current: str | None = None,
    source_root: Path | None = None,
    bundle_root: Path | None = None,
) -> dict:
    current = current or current_app_version()
    manifest = resolve_update_manifest(feed_url)
    latest = _manifest_build(manifest)
    available = is_newer_version(latest, current)
    current_base, current_revision = _split_build(current)
    latest_base, latest_revision = _split_build(latest)
    hotfix = available and current_base == latest_base and latest_revision > current_revision
    deployment = deployment_info(source_root=source_root, bundle_root=bundle_root)
    can_hot_update = bool(deployment["can_hot_update"] and manifest.get("wheel") is not None)
    hot_update_reason = deployment["hot_update_reason"]
    if not hot_update_reason and available and manifest.get("wheel") is None:
        hot_update_reason = "该版本未附带增量热更新包，请前往发布页下载安装包。"
    return {
        "ok": True,
        "available": available,
        "current_version": current_base,
        "current_revision": current_revision,
        "latest_version": latest_base,
        "latest_revision": latest_revision,
        "update_id": latest,
        "update_type": "hotfix" if hotfix else "release",
        "published_at": manifest.get("published_at", ""),
        "notes": manifest.get("notes", ""),
        "release_url": manifest.get("release_url", DEFAULT_RELEASE_PAGE),
        "can_hot_update": can_hot_update,
        "hot_update_reason": hot_update_reason,
        "manifest": manifest,
    }


def _find_uv(bundle_root: Path | None = None, environ=None) -> Path | None:
    environ = os.environ if environ is None else environ
    candidates = []
    if bundle_root is not None:
        candidates.append(Path(bundle_root) / "app" / "bin" / "uv.exe")
    found = shutil.which("uv", path=environ.get("PATH"))
    if found:
        candidates.append(Path(found))
    candidates.extend(
        Path(value) / "uv.exe"
        for value in (
            Path.home() / ".local" / "bin",
            Path.home() / ".cargo" / "bin",
        *([Path(environ["LOCALAPPDATA"]) / "Programs" / "uv"] if environ.get("LOCALAPPDATA", "").strip() else []),
        )
    )
    return next((path.resolve() for path in candidates if path.is_file()), None)


class _RangeUnsupported(Exception):
    """Raised when a server ignores Range headers during chunked download."""


def _format_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{max(1, num_bytes // 1024)} KB"


def _format_speed(bps: float) -> str:
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{max(0, int(bps))} B/s"


def _format_download_progress(filename: str, downloaded: int, total: int, bps: float) -> str:
    speed = _format_speed(bps) if bps > 0 else "测速中"
    if total > 0:
        return f"正在下载 {filename}（{_format_size(downloaded)} / {_format_size(total)} · {speed}）…"
    return f"正在下载 {filename}（{_format_size(downloaded)} · {speed}）…"


def _parse_content_range_total(header: str) -> int:
    match = re.search(r"/(\d+)\s*$", str(header or ""))
    return int(match.group(1)) if match else 0


def _response_status(response) -> int:
    status = getattr(response, "status", None)
    if status is None and hasattr(response, "getcode"):
        status = response.getcode()
    try:
        return int(status) if status is not None else 200
    except (TypeError, ValueError):
        return 200


def _probe_candidate(url: str, *, timeout: float = 5.0) -> dict | None:
    started = time.monotonic()
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"FireFlyCCW/{current_app_version()}",
            "Range": "bytes=0-0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            _check_https_response(url, response)
            status = _response_status(response)
            if status not in (200, 206):
                return None
            headers = getattr(response, "headers", {}) or {}
            content_type = str(headers.get("Content-Type") or "").lower()
            if content_type.startswith("text/html"):
                return None
            if status == 206:
                total = _parse_content_range_total(headers.get("Content-Range", ""))
                supports_range = total > 0
            else:
                try:
                    total = int(headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    total = 0
                accept_ranges = str(headers.get("Accept-Ranges") or "").lower()
                supports_range = "bytes" in accept_ranges and total > 0
            response.read(1)
            return {
                "url": url,
                "ttfb": time.monotonic() - started,
                "total": total,
                "supports_range": supports_range,
            }
    except Exception:
        return None


def _order_candidates(candidates: list[str], *, probe_timeout: float = 5.0) -> list[dict]:
    if len(candidates) <= 1:
        return [{"url": c, "ttfb": 0.0, "total": 0, "supports_range": False} for c in candidates]
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=min(len(candidates), 6),
        thread_name_prefix="firefly-update-probe",
    )
    future_to_url = {
        executor.submit(_probe_candidate, candidate, timeout=probe_timeout): candidate
        for candidate in candidates
    }
    probed: list[dict] = []
    pending = set(future_to_url)
    deadline = time.monotonic() + probe_timeout
    grace_deadline: float | None = None
    try:
        while pending:
            now = time.monotonic()
            limit = min(deadline, grace_deadline) if grace_deadline is not None else deadline
            wait_for = limit - now
            if wait_for <= 0:
                break
            done, pending = concurrent.futures.wait(
                pending,
                timeout=wait_for,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            if not done:
                break
            for future in done:
                try:
                    info = future.result()
                except Exception:
                    info = None
                if info is not None:
                    probed.append(info)
                    if grace_deadline is None:
                        grace_deadline = time.monotonic() + 0.45
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    probed.sort(key=lambda item: (0 if item["supports_range"] else 1, item["ttfb"]))
    seen = {item["url"] for item in probed}
    for candidate in candidates:
        if candidate not in seen:
            probed.append({"url": candidate, "ttfb": float("inf"), "total": 0, "supports_range": False})
    return probed


def _download_chunked(
    candidate: str,
    partial: Path,
    *,
    total: int,
    timeout: int,
    stage: str,
    filename: str,
    progress: Callable[[str, int, str], None] | None,
    has_fallback: bool,
) -> None:
    workers = min(_CHUNKED_MAX_WORKERS, max(2, total // _CHUNKED_MIN_BYTES))
    part_size = (total + workers - 1) // workers
    ranges = []
    for index in range(workers):
        start = index * part_size
        if start >= total:
            break
        end = min(total - 1, start + part_size - 1)
        ranges.append((start, end))

    with partial.open("wb") as output:
        output.truncate(total)

    io_lock = threading.Lock()
    state_lock = threading.Lock()
    abort_event = threading.Event()
    started = time.monotonic()
    state = {
        "downloaded": 0,
        "last_emit": 0.0,
        "window_start": started,
        "window_bytes": 0,
    }
    socket_timeout = min(timeout, 20) if has_fallback else timeout

    def report_progress(delta: int, force: bool = False) -> None:
        now = time.monotonic()
        with state_lock:
            state["downloaded"] += delta
            state["window_bytes"] += delta
            downloaded = state["downloaded"]
            window_elapsed = now - state["window_start"]
            elapsed = max(0.001, now - started)
            if has_fallback and elapsed >= _LOW_SPEED_GRACE_SECONDS and window_elapsed >= _LOW_SPEED_WINDOW_SECONDS:
                recent_bps = state["window_bytes"] / window_elapsed
                state["window_start"] = now
                state["window_bytes"] = 0
                if recent_bps < _LOW_SPEED_MIN_BYTES_PER_SEC:
                    abort_event.set()
                    raise UpdateError("当前镜像下载过慢，正在切换更快的源。")
            if progress and (force or now - state["last_emit"] >= _PROGRESS_INTERVAL_SECONDS):
                state["last_emit"] = now
                bps = downloaded / elapsed
                pct = min(99, int(downloaded * 100 / total)) if total else 0
                progress(stage, pct, _format_download_progress(filename, downloaded, total, bps))

    def fetch_range(start: int, end: int, handle) -> None:
        pos = start
        retries = 0
        while pos <= end:
            if abort_event.is_set():
                return
            request = urllib.request.Request(
                candidate,
                headers={
                    "User-Agent": f"FireFlyCCW/{current_app_version()}",
                    "Range": f"bytes={pos}-{end}",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=socket_timeout) as response:
                    _check_https_response(candidate, response)
                    if _response_status(response) != 206:
                        raise _RangeUnsupported("Server did not return HTTP 206")
                    while pos <= end:
                        if abort_event.is_set():
                            return
                        remaining = end - pos + 1
                        chunk = response.read(min(_READ_CHUNK_SIZE, remaining))
                        if not chunk:
                            break
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]
                        with io_lock:
                            handle.seek(pos)
                            handle.write(chunk)
                        pos += len(chunk)
                        report_progress(len(chunk))
                if pos <= end:
                    raise OSError("Unexpected EOF during chunked download")
            except (_RangeUnsupported, UpdateError):
                abort_event.set()
                raise
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, http.client.HTTPException) as error:
                retries += 1
                if retries > 2 or abort_event.is_set():
                    abort_event.set()
                    raise error

    with partial.open("r+b") as shared_handle:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=len(ranges),
            thread_name_prefix="firefly-update-chunk",
        ) as executor:
            futures = [executor.submit(fetch_range, start, end, shared_handle) for start, end in ranges]
            for future in concurrent.futures.as_completed(futures):
                future.result()


def _download_stream(
    candidate: str,
    partial: Path,
    *,
    timeout: int,
    stage: str,
    filename: str,
    progress: Callable[[str, int, str], None] | None,
    has_fallback: bool,
    resume: bool,
) -> bool:
    headers = {"User-Agent": f"FireFlyCCW/{current_app_version()}"}
    existing = partial.stat().st_size if (resume and partial.is_file()) else 0
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
    socket_timeout = min(timeout, 20) if has_fallback else timeout
    request = urllib.request.Request(candidate, headers=headers)
    supports_range = False
    with urllib.request.urlopen(request, timeout=socket_timeout) as response:
        _check_https_response(candidate, response)
        status = _response_status(response)
        resp_headers = getattr(response, "headers", {}) or {}
        content_range = str(resp_headers.get("Content-Range") or "")
        accept_ranges = str(resp_headers.get("Accept-Ranges") or "").lower()
        resuming = existing > 0 and status == 206 and content_range.startswith(f"bytes {existing}-")
        supports_range = status == 206 or "bytes" in accept_ranges
        if resuming:
            total = _parse_content_range_total(content_range)
            if not total:
                try:
                    total = existing + int(resp_headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    total = 0
            downloaded = existing
            mode = "ab"
        else:
            try:
                total = int(resp_headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            downloaded = 0
            mode = "wb"
        started = time.monotonic()
        session_bytes = 0
        window_start = started
        window_bytes = 0
        last_emit = 0.0
        with partial.open(mode) as output:
            while chunk := response.read(_READ_CHUNK_SIZE):
                output.write(chunk)
                downloaded += len(chunk)
                session_bytes += len(chunk)
                window_bytes += len(chunk)
                now = time.monotonic()
                elapsed = max(0.001, now - started)
                window_elapsed = now - window_start
                if has_fallback and elapsed >= _LOW_SPEED_GRACE_SECONDS and window_elapsed >= _LOW_SPEED_WINDOW_SECONDS:
                    recent_bps = window_bytes / window_elapsed
                    window_start = now
                    window_bytes = 0
                    if recent_bps < _LOW_SPEED_MIN_BYTES_PER_SEC:
                        raise UpdateError("当前镜像下载过慢，正在切换更快的源。")
                if progress and (now - last_emit >= _PROGRESS_INTERVAL_SECONDS or (total and downloaded >= total)):
                    last_emit = now
                    pct = min(100, int(downloaded * 100 / total)) if total else 0
                    progress(stage, pct, _format_download_progress(filename, downloaded, total, session_bytes / elapsed))
    return supports_range


def _download(
    url: str,
    path: Path,
    *,
    timeout: int,
    stage: str,
    progress: Callable[[str, int, str], None] | None,
    sha256: str = "",
    mirrors: tuple[str, ...] = (),
) -> Path:
    if sha256 and not _SHA256_RE.fullmatch(sha256):
        raise UpdateError(f"{path.name} 缺少有效的 SHA-256。")
    if sha256 and path.is_file():
        try:
            if sha256_file(path).lower() == sha256.lower():
                if progress:
                    progress(stage, 100, f"{path.name} 已校验，直接使用本地缓存。")
                return path
        except OSError:
            pass
    candidates = _github_candidate_urls(validate_update_url(url))
    candidates.extend(validate_update_url(mirror) for mirror in mirrors if mirror not in candidates)
    if len(candidates) > 1 and progress:
        progress(stage, 0, f"正在测速选择最快下载源 ({path.name})…")
    ordered = _order_candidates(candidates)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    last_error = None
    hash_mismatch = False
    allow_resume = False
    for index, info in enumerate(ordered):
        candidate = info["url"]
        if index and progress:
            progress(stage, 0, f"正在切换下载源（{index + 1}/{len(ordered)}）…")
        has_fallback = index < len(ordered) - 1
        used_chunked = False
        try:
            if info["supports_range"] and info["total"] >= _CHUNKED_MIN_BYTES and not allow_resume:
                used_chunked = True
                try:
                    _download_chunked(
                        candidate,
                        partial,
                        total=info["total"],
                        timeout=timeout,
                        stage=stage,
                        filename=path.name,
                        progress=progress,
                        has_fallback=has_fallback,
                    )
                except _RangeUnsupported:
                    used_chunked = False
                    allow_resume = _download_stream(
                        candidate,
                        partial,
                        timeout=timeout,
                        stage=stage,
                        filename=path.name,
                        progress=progress,
                        has_fallback=has_fallback,
                        resume=False,
                    )
            else:
                allow_resume = _download_stream(
                    candidate,
                    partial,
                    timeout=timeout,
                    stage=stage,
                    filename=path.name,
                    progress=progress,
                    has_fallback=has_fallback,
                    resume=allow_resume,
                )
            if sha256 and sha256_file(partial).lower() != sha256.lower():
                partial.unlink(missing_ok=True)
                allow_resume = False
                hash_mismatch = True
                logger.warning("update download sha256 mismatch candidate=%s file=%s", candidate, path.name)
                continue
            partial.replace(path)
            break
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, http.client.HTTPException, UnicodeDecodeError, ValueError, UpdateError) as error:
            last_error = error
            logger.warning("update download attempt failed candidate=%s error=%s", candidate, error)
            partial_size = partial.stat().st_size if partial.is_file() else 0
            can_keep_partial = (
                not used_chunked
                and info["supports_range"]
                and partial_size > 0
                and (not info["total"] or partial_size < info["total"])
            )
            if can_keep_partial:
                allow_resume = True
            else:
                partial.unlink(missing_ok=True)
                allow_resume = False
    else:
        partial.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        if hash_mismatch and last_error is None:
            raise UpdateError(f"{path.name} SHA-256 校验失败，更新已停止。")
        if hash_mismatch:
            raise UpdateError(f"{path.name} SHA-256 校验失败，更新已停止。") from last_error
        raise UpdateError(f"下载 {path.name} 失败，请检查网络后重试。") from last_error
    if progress:
        progress(stage, 100, f"{path.name} 已下载并校验。")
    return path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_hashes(manifest: dict) -> dict[str, str]:
    hashes = {}
    needed = [item for item in (manifest.get("wheel"), manifest.get("requirements")) if item]
    for item in needed:
        value = str(item.get("sha256") or "").lower()
        if value and not _SHA256_RE.fullmatch(value):
            raise UpdateError(f"{item['filename']} 缺少有效的 SHA-256。")
        if value:
            hashes[item["filename"]] = value
    missing = [item for item in needed if item["filename"] not in hashes]
    if missing:
        if not manifest.get("checksums_url"):
            raise UpdateError("更新清单缺少必需的 SHA-256。")
        checksum_text = None
        try:
            checksum_text = _race_candidates(
                _github_candidate_urls(manifest["checksums_url"]),
                lambda candidate: _fetch_bytes(candidate, timeout=10).decode("utf-8", "replace"),
            )
        except UpdateError:
            checksum_text = None
        if checksum_text is None:
            raise UpdateError("无法下载 SHA-256 校验文件。")
        for name, value in _parse_checksums(checksum_text).items():
            hashes.setdefault(name, value)
        if any(item["filename"] not in hashes or not _SHA256_RE.fullmatch(hashes[item["filename"]]) for item in missing):
            raise UpdateError("更新清单缺少必需的 SHA-256。")
    return hashes


def _command_error_detail(error: Exception) -> str:
    detail = getattr(error, "stderr", None) or getattr(error, "stdout", None) or str(error)
    detail = re.sub(r"[\r\n\t]+", " ", str(detail)).strip()
    return detail or "未知错误"


def _format_command_error(error: Exception) -> str:
    detail = _command_error_detail(error)
    return detail if len(detail) <= 320 else detail[:80] + " … " + detail[-235:]


def _run(command: list[str], *, runner=None, env=None):
    try:
        if runner is not None:
            return runner(command, env=env)
        kwargs = {"check": True, "capture_output": True, "text": True, "env": env, "timeout": 300, "encoding": "utf-8", "errors": "replace"}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        return subprocess.run(command, **kwargs)
    except (subprocess.CalledProcessError, OSError) as error:
        logger.warning("update command failed command=%r returncode=%s stderr=%s stdout=%s", command, getattr(error, "returncode", None), _format_command_error(error), getattr(error, "stdout", ""))
        raise



def _target_python() -> str:
    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe":
        sibling = executable.with_name("python.exe")
        if sibling.is_file():
            return str(sibling)
    return str(executable)


def _clean_install_env(environ=None) -> dict[str, str]:
    env = dict(os.environ if environ is None else environ)
    for name in ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH"):
        env.pop(name, None)
    env.update({"UV_PYTHON_DOWNLOADS": "never", "UV_LINK_MODE": "copy"})
    return env


def _lock_failure(error: Exception) -> bool:
    text = _command_error_detail(error).lower()
    return (isinstance(error, PermissionError) or bool(re.search(r"(?:os error |winerror )(?:5|32)\b", text))
            or "access is denied" in text or "being used by another process" in text)


def _install_requirements(req_path: Path, *, uv: Path | None, runner=None, environ=None):
    environ = os.environ if environ is None else environ
    indexes = []
    for value in environ.get("FIREFLY_PYPI_MIRRORS", "").split():
        if value.strip() and value.strip() not in indexes:
            indexes.append(value.strip())
    for name in ("UV_DEFAULT_INDEX", "UV_INDEX_URL", "PIP_INDEX_URL"):
        value = environ.get(name, "").strip()
        if value and value not in indexes:
            indexes.append(value)
    if not indexes:
        indexes = list(PYPI_MIRRORS)
    last_error = None
    target_python = _target_python()
    install_env = _clean_install_env(environ)
    for index in indexes:
        command = (
            [str(uv), "pip", "install", "--python", target_python, "--break-system-packages", "--requirement", str(req_path)]
            if uv else [target_python, "-m", "pip", "install", "--break-system-packages", "--requirement", str(req_path)]
        )
        command += (["--default-index", index] if uv else ["--index-url", index])
        try:
            _run(command, runner=runner, env=install_env)
            return
        except Exception as error:
            last_error = error
    raise UpdateError("更新依赖安装失败，已尝试所有可用 PyPI 镜像。") from last_error


def _package_stamp(version: str, wheel_path: Path, requirements_path: Path | None = None) -> str:
    stamp_parts = [
        sha256_file(wheel_path),
        sha256_file(requirements_path) if requirements_path is not None and requirements_path.is_file() else "",
    ]
    return f"{version}-{hashlib.sha256(':'.join(stamp_parts).encode('ascii')).hexdigest()[:12]}"


def _safe_child(base: Path, name: str) -> Path:
    base = base.resolve()
    path = (base / name).resolve()
    if path.parent != base:
        raise UpdateError("更新文件名越界。")
    return path


def _atomic_copy(source: Path, destination: Path) -> None:
    temporary = destination.with_name(f".{destination.name}.tmp")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise UpdateError("写入更新文件失败。") from error


def apply_hot_update(
    manifest: dict,
    *,
    data_root: Path,
    bundle_root: Path | None = None,
    source_root: Path | None = None,
    progress: Callable[[str, int, str], None] | None = None,
    runner=None,
    environ=None,
) -> dict:
    deployment = deployment_info(source_root=source_root, bundle_root=bundle_root)
    if not deployment["can_hot_update"]:
        raise UpdateError(deployment["hot_update_reason"])
    manifest = _normalize_manifest(manifest, require_wheel=True)
    base, revision = _split_build(manifest["version"])
    package_label = f"v{base} 修复补丁" if revision else f"v{base} 更新包"
    data_root = Path(data_root)
    update_dir = data_root / "updates" / re.sub(r"[^A-Za-z0-9._-]", "_", manifest["version"])
    hashes = _manifest_hashes(manifest)
    wheel = _download(
        manifest["wheel"]["url"],
        _safe_child(update_dir, manifest["wheel"]["filename"]),
        timeout=120,
        stage="downloading",
        progress=progress,
        sha256=hashes.get(manifest["wheel"]["filename"], ""),
    )
    app_root = deployment["app_root"]
    local_req = (app_root / "requirements.lock.txt") if app_root is not None else None
    requirements = None
    if manifest.get("requirements"):
        req_name = manifest["requirements"]["filename"]
        req_sha = hashes.get(req_name, "")
        if (
            local_req is not None
            and local_req.is_file()
            and req_sha
            and sha256_file(local_req).lower() == req_sha.lower()
        ):
            requirements = local_req
        else:
            requirements = _download(
                manifest["requirements"]["url"],
                _safe_child(update_dir, req_name),
                timeout=120,
                stage="downloading",
                progress=progress,
                sha256=req_sha,
            )
    if progress:
        progress("verifying", 100, "下载文件校验完成。")
    uv = _find_uv(deployment["bundle_root"], environ=environ)
    if requirements is not None and (
        local_req is None
        or not local_req.is_file()
        or (requirements.resolve() != local_req.resolve() and local_req.read_bytes() != requirements.read_bytes())
    ):
        if progress:
            progress("installing", 15, "正在更新依赖…")
        install_req = requirements
        qt_versions = app_root / "qt/versions.txt" if app_root else None
        if qt_versions and qt_versions.is_file():
            pins = set(qt_versions.read_text(encoding="ascii").splitlines())
            lines = requirements.read_text(encoding="utf-8").splitlines()
            if not pins.issubset(lines):
                raise UpdateError("新版需要更新 Qt 基础组件，请下载新版安装包或便携包。")
            install_req = update_dir / "requirements-without-qt.txt"
            install_req.write_text("".join(line + "\n" for line in lines if line not in pins), encoding="utf-8")
        _install_requirements(install_req, uv=uv, runner=runner, environ=environ)
    target_python = _target_python()
    install_env = _clean_install_env(environ)
    command = (
        [str(uv), "pip", "install", "--python", target_python, "--break-system-packages", "--offline", "--link-mode=copy", "--cache-dir", str(update_dir / ".uv-cache"), "--no-deps", "--reinstall", str(wheel)]
        if uv else [target_python, "-m", "pip", "install", "--break-system-packages", "--no-index", "--no-deps", "--force-reinstall", str(wheel)]
    )
    if progress:
        progress("installing", 60, "正在安装 FireFlyCCW wheel…")
    install_error = None
    for attempt in range(3):
        try:
            _run(command, runner=runner, env=install_env)
            install_error = None
            break
        except Exception as error:
            install_error = error
            if attempt < 2 and _lock_failure(error):
                import time
                time.sleep(0.5)
            else:
                break
    if install_error is not None and uv and not _lock_failure(install_error) and shutil.which("pip", path=install_env.get("PATH")):
        fallback = [target_python, "-m", "pip", "install", "--break-system-packages", "--no-index", "--no-deps", "--force-reinstall", str(wheel)]
        try:
            _run(fallback, runner=runner, env=install_env)
            install_error = None
        except Exception as error:
            install_error = error
    if install_error is not None:
        reason = _format_command_error(install_error)
        if app_root is None or not app_root.is_dir():
            if _lock_failure(install_error):
                raise UpdateError("无法替换旧版文件，请退出所有流萤进程，确认目录可写后再试。"
                                  f"如从命令行启动，请使用 python -m fireflyccw.cli desktop。{reason}") from install_error
            raise UpdateError(f"FireFlyCCW wheel 安装失败：{reason}") from install_error
        destination = _safe_child(app_root, wheel.name)
        _atomic_copy(wheel, destination)
        for old in app_root.glob("fireflyccw-*.whl"):
            if old != destination:
                old.unlink(missing_ok=True)
        if requirements is not None and requirements.resolve() != _safe_child(app_root, local_req.name).resolve():
            _atomic_copy(requirements, _safe_child(app_root, local_req.name))
        stamp_req = requirements or (local_req if local_req.is_file() else None)
        stamp = _package_stamp(manifest["version"], destination, stamp_req)
        for name, content in (
            ("package-stamp.txt", stamp + "\r\n"),
            ("pending-wheel.txt", wheel.name + "\r\n"),
        ):
            target = _safe_child(app_root, name)
            temporary = target.with_name(f".{target.name}.tmp")
            try:
                temporary.write_bytes(content.encode("ascii"))
                os.replace(temporary, target)
            except OSError as error:
                temporary.unlink(missing_ok=True)
                raise UpdateError("写入待安装更新标记失败。") from error
        if progress:
            progress("completed", 100, f"已准备好 {package_label}，重启后将自动完成安装。")
        return {
            "ok": True,
            "version": manifest["version"],
            "message": f"已准备好 {package_label}，请点击重启自动完成安装。",
            "restart_required": True,
            "deferred": True,
            "update_dir": str(update_dir),
        }
    if progress:
        progress("installing", 90, "正在同步启动包元数据…")
    if app_root is not None and app_root.is_dir():
        (app_root / "pending-wheel.txt").unlink(missing_ok=True)
        destination = _safe_child(app_root, wheel.name)
        _atomic_copy(wheel, destination)
        for old in app_root.glob("fireflyccw-*.whl"):
            if old != destination:
                try:
                    old.unlink(missing_ok=True)
                except OSError as error:
                    raise UpdateError("清理旧版 wheel 失败。") from error
        if requirements is not None and requirements.resolve() != _safe_child(app_root, local_req.name).resolve():
            _atomic_copy(requirements, _safe_child(app_root, local_req.name))
        stamp_req = requirements or (local_req if local_req.is_file() else None)
        stamp = _package_stamp(manifest["version"], destination, stamp_req)
        stamp_bytes = (stamp + "\r\n").encode("ascii")
        for stamp_path in (_safe_child(app_root, "package-stamp.txt"),):
            temporary = stamp_path.with_name(f".{stamp_path.name}.tmp")
            try:
                temporary.write_bytes(stamp_bytes)
                os.replace(temporary, stamp_path)
            except OSError as error:
                temporary.unlink(missing_ok=True)
                raise UpdateError("写入更新标记失败。") from error
        stamp_targets = []
        venv_root = deployment["venv_root"]
        if venv_root is not None and venv_root.is_dir():
            stamp_targets.append(venv_root / ".fireflyccw-env-stamp")
        bundled_py_dir = app_root / "python"
        bundled_py_stamp = bundled_py_dir / ".fireflyccw-env-stamp"
        try:
            running_from_bundled_py = bundled_py_dir.is_dir() and Path(sys.executable).resolve().is_relative_to(bundled_py_dir.resolve())
        except OSError:
            running_from_bundled_py = False
        if bundled_py_dir.is_dir() and (running_from_bundled_py or bundled_py_stamp.is_file()):
            stamp_targets.append(bundled_py_stamp)
        for env_stamp_path in stamp_targets:
            temporary = env_stamp_path.with_name(f".{env_stamp_path.name}.tmp")
            try:
                temporary.write_bytes(stamp_bytes)
                os.replace(temporary, env_stamp_path)
            except OSError as error:
                temporary.unlink(missing_ok=True)
                raise UpdateError("写入环境标记失败。") from error
    message = f"已安装 {package_label}，请重启生效。" if revision else f"已更新到 v{base}，请重启生效。"
    if progress:
        progress("completed", 100, message)
    return {
        "ok": True,
        "version": manifest["version"],
        "message": message,
        "restart_required": True,
        "update_dir": str(update_dir),
    }
