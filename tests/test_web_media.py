"""Tests for web image search, SSRF-safe fetch, SVG rasterization, and runtime binding."""

from __future__ import annotations

import html
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage

from fireflyccw.image_gen import PNG_MAGIC
from fireflyccw.runtime import PROMPTS, open_agent
from fireflyccw.search_settings import SearchSettings
from fireflyccw.thinking import tool_step
from fireflyccw.web_media import (
    WebMediaError,
    image_bytes_to_png,
    parse_bing_image_results,
    _search_bing_images,
    search_web_image_candidates,
    web_media_tools,
    workspace_image_tool,
)
from tests.test_thinking_window import OfflineModel


SAMPLE_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
    b'<circle cx="32" cy="32" r="28" fill="#10a37f"/></svg>'
)


def _sample_raster(fmt: str = "PNG", size: int = 32) -> bytes:
    image = QImage(size, size, QImage.Format.Format_RGBA8888)
    image.fill(QColor(16, 163, 127))
    buf = QBuffer()
    assert buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, fmt)
    data = bytes(buf.data())
    buf.close()
    return data


class _FakeResponse:
    def __init__(self, body: bytes, *, url: str = "", content_type: str = "image/png"):
        self._body = body
        self._url = url
        self.headers = {"Content-Type": content_type}

    def geturl(self) -> str:
        return self._url

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class WebMediaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="firefly-webmedia-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.figures_dir = self.root / "figures"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)

    def test_svg_and_raster_conversion_and_rejections(self):
        png_bytes, meta = image_bytes_to_png(SAMPLE_SVG)
        self.assertTrue(png_bytes.startswith(PNG_MAGIC))
        self.assertEqual(meta["format"], "svg")
        self.assertEqual(meta["width"], 512)
        self.assertEqual(meta["height"], 512)

        jpg_bytes = _sample_raster("JPEG", 40)
        png_from_jpg, jpg_meta = image_bytes_to_png(jpg_bytes)
        self.assertTrue(png_from_jpg.startswith(PNG_MAGIC))
        self.assertEqual(jpg_meta["width"], 40)
        self.assertEqual(jpg_meta["height"], 40)

        with self.assertRaises(WebMediaError):
            image_bytes_to_png(b"<!DOCTYPE html><html><body>Not an image</body></html>")

        xxe_svg = b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg>&xxe;</svg>'
        with self.assertRaises(WebMediaError):
            image_bytes_to_png(xxe_svg)

    def test_search_web_images_merges_wikimedia_and_bing_for_logo_queries(self):
        wiki_payload = json.dumps({
            "query": {
                "pages": {
                    "1": {
                        "index": 1,
                        "title": "File:ChatGPT-Logo.svg",
                        "imageinfo": [{
                            "url": "https://upload.wikimedia.org/wikipedia/commons/e/ef/ChatGPT-Logo.svg",
                            "thumburl": "https://thumb.wikimedia.org/wikipedia/commons/thumb/e/ef/ChatGPT-Logo.svg/512px-ChatGPT-Logo.svg.png",
                            "descriptionurl": "https://commons.wikimedia.org/wiki/File:ChatGPT-Logo.svg",
                            "mime": "image/svg+xml",
                            "width": 512,
                            "height": 512,
                        }],
                    }
                }
            }
        }).encode("utf-8")
        bing_meta = html.escape(json.dumps({
            "murl": "https://cdn.openai.com/chatgpt/share-og.png",
            "t": "ChatGPT Official",
            "purl": "https://chatgpt.com/",
            "turl": "https://tse1.mm.bing.net/th?id=OIP.test",
        }))
        bing_html = f'<a class="iusc" m="{bing_meta}"></a>'.encode("utf-8")

        def opener(req, timeout=0):
            if "commons.wikimedia.org" in req.full_url:
                return _FakeResponse(wiki_payload, url=req.full_url, content_type="application/json")
            return _FakeResponse(bing_html, url=req.full_url, content_type="text/html")

        res = search_web_image_candidates(
            "ChatGPT 官方图标",
            max_results=4,
            config={"enabled": True, "strategy": "bing", "fallback_bing": True},
            opener=opener,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["results"][0]["source"], "wikimedia")
        self.assertTrue(res["results"][0]["image_url"].endswith("ChatGPT-Logo.svg"))
        self.assertEqual(res["results"][1]["source"], "bing")
        self.assertEqual(res["results"][1]["image_url"], "https://cdn.openai.com/chatgpt/share-og.png")

        disabled = search_web_image_candidates(
            "ChatGPT logo",
            config={"enabled": False},
            opener=opener,
        )
        self.assertFalse(disabled["ok"])
        self.assertIn("关闭", disabled["error"])

    def test_bing_search_falls_back_to_cn_when_www_is_empty(self):
        bing_meta = html.escape(json.dumps({
            "murl": "https://cdn.example.com/firefly.png",
            "t": "Firefly",
            "purl": "https://example.com",
        }))
        calls = []

        def opener(req, timeout=0):
            calls.append(req.full_url)
            if "www.bing.com" in req.full_url:
                return _FakeResponse(b"<html></html>", url=req.full_url, content_type="text/html")
            return _FakeResponse(f'<a class="iusc" m="{bing_meta}"></a>'.encode(),
                                 url=req.full_url, content_type="text/html")

        results = _search_bing_images("Firefly", opener=opener)
        self.assertEqual(results[0]["image_url"], "https://cdn.example.com/firefly.png")
        self.assertIn("www.bing.com/images/search", calls[0])
        self.assertIn("cn.bing.com/images/search", calls[1])

    def test_parse_bing_image_results_deduplicates(self):
        entry = html.escape(json.dumps({"murl": "https://example.com/a.png", "t": "Icon A", "purl": "https://example.com"}))
        parsed = parse_bing_image_results(f'<a m="{entry}"></a><a m="{entry}"></a>', max_results=5)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["image_url"], "https://example.com/a.png")

    def test_fetch_web_image_svg_preview_save_and_ssrf_block(self):
        def opener(req, timeout=0):
            if "blocked403" in req.full_url and "Mozilla/5.0" not in req.headers.get("User-agent", ""):
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b""))
            return _FakeResponse(SAMPLE_SVG, url=req.full_url, content_type="image/svg+xml")

        tools = {
            t.name: t
            for t in web_media_tools(
                figures_dir=self.figures_dir,
                workspace_root=self.workspace,
                allow_save=True,
                opener=opener,
            )
        }
        fetch = tools["fetch_web_image"]

        # Downloads SVG, renders PNG figure, and saves unmodified SVG into workspace
        ok = json.loads(fetch.invoke({
            "url": "https://upload.wikimedia.org/wikipedia/commons/e/ef/ChatGPT-Logo.svg",
            "caption": "ChatGPT 官方图标",
            "save_path": "assets/icons/chatgpt.svg",
        }))
        self.assertTrue(ok["ok"], ok)
        self.assertRegex(ok["markdown"], r"^!\[ChatGPT 官方图标\]\(firefly-figure://[0-9a-f]{32}\.png\)$")
        self.assertEqual(ok["format"], "svg")
        self.assertEqual(ok["saved_path"], "assets/icons/chatgpt.svg")
        self.assertEqual((self.workspace / "assets/icons/chatgpt.svg").read_bytes(), SAMPLE_SVG)
        self.assertTrue((self.figures_dir / ok["figure_id"]).is_file())

        # Retries with browser UA when a host blocks custom UA with HTTP 403
        retry_ok = json.loads(fetch.invoke({
            "url": "https://cdn.example.com/blocked403/logo.svg",
            "caption": "Fallback Logo",
        }))
        self.assertTrue(retry_ok["ok"], retry_ok)

        # Rejects local/private SSRF targets (including literal 198.18.x.x)
        for blocked_url in ("http://127.0.0.1/secret.png", "http://198.18.1.71/fakeip.png"):
            ssrf = json.loads(fetch.invoke({"url": blocked_url}))
            self.assertFalse(ssrf["ok"], blocked_url)
            self.assertIn("公网", ssrf["error"])

        # Allows public domain resolving to TUN Fake-IP (198.18.0.0/15)
        from unittest.mock import patch
        from fireflyccw.image_gen import _validate_image_url
        with patch("fireflyccw.image_gen.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("198.18.1.71", 443))]):
            validated = _validate_image_url("https://upload.wikimedia.org/logo.svg", resolve_dns=True)
            self.assertEqual(validated, "https://upload.wikimedia.org/logo.svg")

        # Rejects workspace traversal in save_path while keeping preview safe
        escape = json.loads(fetch.invoke({
            "url": "https://upload.wikimedia.org/wikipedia/commons/e/ef/ChatGPT-Logo.svg",
            "save_path": "../escape.svg",
        }))
        self.assertTrue(escape["ok"])
        self.assertIn("save_warning", escape)
        self.assertFalse((self.root / "escape.svg").exists())

        # Readonly mode does not write workspace files
        ro_tools = {
            t.name: t
            for t in web_media_tools(
                figures_dir=self.figures_dir,
                workspace_root=self.workspace,
                allow_save=False,
                opener=opener,
            )
        }
        ro_res = json.loads(ro_tools["fetch_web_image"].invoke({
            "url": "https://upload.wikimedia.org/wikipedia/commons/e/ef/ChatGPT-Logo.svg",
            "save_path": "assets/readonly.svg",
        }))
        self.assertTrue(ro_res["ok"])
        self.assertIn("只读", ro_res["save_warning"])
        self.assertFalse((self.workspace / "assets/readonly.svg").exists())


    def test_fetch_web_image_vision_returns_text_and_thumbnail_blocks(self):
        def opener(req, timeout=0):
            return _FakeResponse(SAMPLE_SVG, url=req.full_url, content_type="image/svg+xml")

        tools = {
            t.name: t
            for t in web_media_tools(
                figures_dir=self.figures_dir,
                opener=opener,
                vision=True,
            )
        }
        result = tools["fetch_web_image"].invoke({"url": "https://example.com/firefly.svg"})
        self.assertIsInstance(result, list)
        self.assertEqual([block["type"] for block in result], ["text", "image"])
        payload = json.loads(result[0]["text"])
        self.assertTrue(payload["ok"])
        self.assertIn("figure_id", payload)
        self.assertEqual(result[1]["mime_type"], "image/jpeg")
        self.assertTrue(result[1]["base64"])

        plain = {
            t.name: t
            for t in web_media_tools(figures_dir=self.figures_dir, opener=opener)
        }["fetch_web_image"].invoke({"url": "https://example.com/firefly.svg"})
        self.assertIsInstance(plain, str)
        self.assertIn("figure_id", json.loads(plain))

    def test_show_workspace_image_and_traversal_guard(self):
        icon = self.workspace / "logo.svg"
        icon.write_bytes(SAMPLE_SVG)
        outside = self.root / "outside.svg"
        outside.write_bytes(SAMPLE_SVG)

        tool_fn = workspace_image_tool(self.workspace, figures_dir=self.figures_dir)
        res = json.loads(tool_fn.invoke({"file_path": "logo.svg", "caption": "本地 Logo"}))
        self.assertTrue(res["ok"], res)
        self.assertRegex(res["markdown"], r"^!\[本地 Logo\]\(firefly-figure://[0-9a-f]{32}\.png\)$")
        self.assertTrue((self.figures_dir / res["figure_id"]).is_file())

        bad = json.loads(tool_fn.invoke({"file_path": "../outside.svg"}))
        self.assertFalse(bad["ok"])

    def test_runtime_binds_web_media_tools_across_modes(self):
        settings = SearchSettings(path=self.root / "search-settings.json", environ={})
        img_provider = lambda: None

        # Chat mode
        chat_model = OfflineModel()
        with open_agent("chat", session="media-chat", data_root=self.root,
                        model=chat_model, search_settings=settings) as (agent, config):
            agent.invoke({"messages": [{"role": "user", "content": "hi"}]}, config)
            self.assertTrue({"search_web_images", "fetch_web_image"} <= chat_model.bound_tools)

        # Code mode with web search enabled + image provider
        code_model = OfflineModel()
        with open_agent("code", project="media-code", session="s1", data_root=self.root,
                        workspace_dir=self.workspace, model=code_model, search_settings=settings,
                        image_settings_provider=img_provider, enable_web_search=True) as (agent, config):
            agent.invoke({"messages": [{"role": "user", "content": "hi"}]}, config)
            self.assertTrue({
                "search_web_images", "fetch_web_image", "show_workspace_image", "generate_image"
            } <= code_model.bound_tools)

        # Code mode with web search disabled: no web media tools, keep local show_workspace_image
        code_offline = OfflineModel()
        with open_agent("code", project="media-code", session="s2", data_root=self.root,
                        workspace_dir=self.workspace, model=code_offline, search_settings=settings,
                        enable_web_search=False) as (agent, config):
            agent.invoke({"messages": [{"role": "user", "content": "hi"}]}, config)
            self.assertIn("show_workspace_image", code_offline.bound_tools)
            self.assertNotIn("search_web_images", code_offline.bound_tools)
            self.assertNotIn("fetch_web_image", code_offline.bound_tools)

        # Code readonly (plan) mode: no generate_image
        code_plan = OfflineModel()
        with open_agent("code", project="media-code", session="s3", data_root=self.root,
                        workspace_dir=self.workspace, model=code_plan, search_settings=settings,
                        image_settings_provider=img_provider, enable_web_search=True, code_mode="plan") as (agent, config):
            agent.invoke({"messages": [{"role": "user", "content": "hi"}]}, config)
            self.assertNotIn("generate_image", code_plan.bound_tools)
            self.assertIn("fetch_web_image", code_plan.bound_tools)

        # Prompts mention the new workflow
        self.assertIn("search_web_images", PROMPTS["code"])
        self.assertIn("fetch_web_image", PROMPTS["code"])
        self.assertIn("search_web_images", PROMPTS["chat"])
        self.assertIn("fetch_web_image", PROMPTS["chat"])

    def test_thinking_tool_step_labels(self):
        s1 = tool_step({"id": "1", "name": "search_web_images", "args": {"query": "ChatGPT logo"}})
        self.assertEqual(s1["label"], "搜索网络图片")
        self.assertEqual(s1["detail"], "ChatGPT logo")

        s2 = tool_step({"id": "2", "name": "fetch_web_image", "args": {"url": "https://example.com/a.svg"}})
        self.assertEqual(s2["label"], "下载网络图片")
        self.assertEqual(s2["detail"], "[链接已隐藏]")

        s3 = tool_step({"id": "3", "name": "show_workspace_image", "args": {"file_path": "assets/logo.svg"}})
        self.assertEqual(s3["label"], "展示本地图片")
        self.assertEqual(s3["detail"], "assets/logo.svg")


if __name__ == "__main__":
    unittest.main()
