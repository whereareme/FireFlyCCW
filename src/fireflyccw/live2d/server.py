"""Serve bundled rendering assets only, on a random loopback port."""

from __future__ import annotations

import json
import logging
import mimetypes
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock, Thread
from urllib.parse import parse_qs, unquote, urlsplit

from fireflyccw.live2d.model import Live2DModule

ROOT = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)


class _BoundedHTTPServer(ThreadingHTTPServer):
    request_queue_size = 16

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.semaphore = BoundedSemaphore(16)

    def process_request(self, request, client_address):
        if not self.semaphore.acquire(timeout=0.1):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.semaphore.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.semaphore.release()


class AssetServer:
    def __init__(self, asset_root: Path | None = None, web_root: Path | None = None):
        self.asset_root = Path(asset_root or ROOT / "assets" / "live2d").resolve()
        self.web_root = Path(web_root or ROOT / "web").resolve()
        self.config = Live2DModule(self.asset_root).client_config()
        required = [
            self.asset_root / "Core/live2dcubismcore.min.js",
            self.web_root / "vendor/pixi.min.js",
            self.web_root / "vendor/pixi-live2d-display-cubism4.min.js",
        ]
        missing = [str(path) for path in required if not path.is_file()]
        if missing:
            self.config["missingAssets"] = [*self.config.get("missingAssets", []), *missing]
            self.config["message"] = "Live2D runtime assets are missing"
        self.enabled = bool(self.config.get("enabled")) and not missing
        self.config["enabled"] = self.enabled
        self.chibi_frame_token = secrets.token_urlsafe(16)
        self.config["chibiFrameToken"] = self.chibi_frame_token
        self._chibi_frame_lock = Lock()
        self._chibi_frame_handler = None
        if not self.enabled:
            logger.warning("Live2D disabled: %s", self.config.get("message"))
        config = self.config
        asset_root_value, web_root_value = self.asset_root, self.web_root
        asset_server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def setup(self):
                super().setup()
                self.request.settimeout(5.0)

            def _allowed(self):
                if len(self.path.encode("utf-8", "ignore")) > 2048:
                    self.send_error(414)
                    return False
                host = self.headers.get("Host", "")
                if host.startswith("["):
                    closing = host.find("]")
                    host_name = host[1:closing] if closing >= 0 else ""
                    suffix = host[closing + 1:] if closing >= 0 else ""
                    port = suffix[1:] if suffix.startswith(":") else None
                    valid_host = closing >= 0 and host_name == "::1" and suffix in {"", f":{port}"}
                else:
                    if host.count(":") > 1:
                        host_name, port, valid_host = "", None, False
                    elif ":" in host:
                        host_name, port = host.split(":", 1)
                        valid_host = port.isdigit()
                    else:
                        host_name, port, valid_host = host, None, True
                    valid_host = valid_host and host_name in {"127.0.0.1", "localhost"}
                if not valid_host or (port is not None and port != str(self.server.server_port)):
                    self.send_error(403)
                    return False
                origin = self.headers.get("Origin")
                if origin:
                    try:
                        parsed = urlsplit(origin)
                        origin_host = parsed.hostname
                    except ValueError:
                        origin_host = None
                        parsed = None
                    if (parsed is None or parsed.scheme != "http"
                            or origin_host not in {"127.0.0.1", "localhost", "::1"}):
                        self.send_error(403)
                        return False
                return True

            def do_GET(self):
                if not self._allowed():
                    return
                path = unquote(urlsplit(self.path).path)
                is_api = path == "/api/live2d/config"
                etag = None
                if is_api:
                    body = json.dumps(config, ensure_ascii=False).encode("utf-8")
                    content_type = "application/json; charset=utf-8"
                else:
                    relative = path.lstrip("/") or "live2d.html"
                    if relative.startswith("assets/live2d/"):
                        root = asset_root_value
                        relative = relative.removeprefix("assets/live2d/")
                    elif relative.startswith("assets/"):
                        self.send_error(404)
                        return
                    else:
                        root = web_root_value
                    try:
                        target = (root / relative).resolve()
                        if not target.is_relative_to(root) or not target.is_file():
                            self.send_error(404)
                            return
                        st = target.stat()
                        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
                        if self.headers.get("If-None-Match") == etag:
                            self.send_response(304)
                            self.send_header("ETag", etag)
                            self.send_header("Cache-Control", "public, max-age=3600")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        body = target.read_bytes()
                    except (OSError, ValueError):
                        self.send_error(404)
                        return
                    content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                if is_api:
                    self.send_header("Cache-Control", "no-store")
                else:
                    if etag:
                        self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True

            def _safe_send_error(self, status):
                self.close_connection = True
                try:
                    self.send_error(status)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def do_POST(self):
                if not self._allowed():
                    self.close_connection = True
                    return
                parsed = urlsplit(self.path)
                path = unquote(parsed.path)
                if path != "/api/chibi/frame":
                    self._safe_send_error(404)
                    return

                params = parse_qs(parsed.query, keep_blank_values=False)
                token = (params.get("token") or [""])[0]
                if not secrets.compare_digest(token, asset_server.chibi_frame_token):
                    self._safe_send_error(403)
                    return

                def parse_integer(name, minimum, maximum=None):
                    values = params.get(name)
                    if not values:
                        return None
                    try:
                        value = int(values[0])
                    except (TypeError, ValueError):
                        return None
                    if value < minimum or (maximum is not None and value > maximum):
                        return None
                    return value

                stream_id = parse_integer("stream", 1)
                width = parse_integer("w", 1, 1280)
                height = parse_integer("h", 1, 1280)
                if stream_id is None or width is None or height is None:
                    self._safe_send_error(400)
                    return

                expected = width * height * 4
                maximum = 1280 * 1280 * 4
                try:
                    content_length = int(self.headers.get("Content-Length", ""))
                except (TypeError, ValueError):
                    self._safe_send_error(400)
                    return
                if content_length > maximum:
                    self._safe_send_error(413)
                    return
                if content_length <= 0 or content_length != expected:
                    self._safe_send_error(400)
                    return

                chunks = []
                remaining = content_length
                while remaining:
                    try:
                        chunk = self.rfile.read(remaining)
                    except (OSError, ValueError):
                        self._safe_send_error(400)
                        return
                    if not chunk:
                        self._safe_send_error(400)
                        return
                    chunks.append(chunk)
                    remaining -= len(chunk)
                raw_bytes = b"".join(chunks)

                with asset_server._chibi_frame_lock:
                    handler = asset_server._chibi_frame_handler
                if callable(handler):
                    try:
                        handler(stream_id, width, height, raw_bytes)
                    except Exception:
                        logger.warning("Chibi frame handler failed", exc_info=True)

                try:
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.httpd = _BoundedHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = Thread(target=self.httpd.serve_forever, daemon=True)
        self._closed = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_port}/live2d.html"

    def start(self):
        if not self.thread.is_alive():
            self.thread.start()

    def set_chibi_frame_handler(self, handler) -> None:
        with self._chibi_frame_lock:
            self._chibi_frame_handler = handler

    def close(self):
        if self._closed:
            return
        self._closed = True
        with self._chibi_frame_lock:
            self._chibi_frame_handler = None
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
