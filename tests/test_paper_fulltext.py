"""Real Qt PDF extraction, mocked OA HTTP, workspace boundaries and runtime wiring."""

import hashlib
import io
import json
import os
import socket
import stat
import subprocess
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request
from urllib.response import addinfourl

from fireflyccw.writing import fulltext as ft
from fireflyccw.writing.literature import LITERATURE_CANCELLED, literature_tools
from fireflyccw.writing.literature_settings import DEFAULTS, LiteratureSettings

FIRST = "Methods: We trained the control model with 120 samples and a learning rate of 0.01."
SECOND = "Results: Quantum flux accuracy reached 97 percent on the held out evaluation data."
SECRET = "sk-fulltext-secret+/123"
PDF_URL = "https://papers.example.org/paper.pdf"


def make_pdf(*pages):
    """Build a minimal multi-page PDF in memory, with no test-only dependencies."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        ("<< /Type /Pages /Kids [" + " ".join(f"{4 + 2*i} 0 R" for i in range(len(pages)))
         + f"] /Count {len(pages)} >>").encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(pages):
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 10 Tf 50 740 Td ({escaped}) Tj ET".encode("ascii")
        objects.extend([
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1600 800] "
             f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2*i} 0 R >>").encode(),
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
        ])
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend((f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
                 f"startxref\n{xref}\n%%EOF\n").encode())
    return bytes(data)


def response(data, url=PDF_URL, content_type="application/pdf", code=200, location=None):
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        content_type = "application/json"
    headers = Message()
    headers["Content-Type"] = content_type
    if location:
        headers["Location"] = location
    result = addinfourl(io.BytesIO(data), headers, url, code)
    result.msg = "OK" if code == 200 else "Found"
    return result


def public_address(host, port, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def config(**values):
    return LiteratureSettings.updated(DEFAULTS, values)


class IsolatedTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="firefly-fulltext-test-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "workspace"
        self.root.mkdir()
        self.cache = self.base / "internal" / "paper-cache"
        self.pdf = make_pdf(FIRST, SECOND)
        self.path = self.root / "paper.pdf"
        self.path.write_bytes(self.pdf)
        self.socket = self.enterContext(patch("socket.socket", side_effect=AssertionError("Live network forbidden")))
        self.dns = self.enterContext(patch("socket.getaddrinfo", side_effect=public_address))
        self.proxies = self.enterContext(patch("urllib.request.getproxies", return_value={}))

    def fetch(self, **kwargs):
        return ft.execute_fetch_fulltext(**{"config": config(), "cache_dir": self.cache, **kwargs})

    def mock_http(self):
        opener = self.enterContext(patch.object(ft, "build_opener"))
        return opener.return_value.open


class PDFExtractionTests(IsolatedTest):
    def test_real_two_page_pdf_and_worker_without_application(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            pages = executor.submit(ft.extract_pdf_pages, self.path).result(timeout=10)
        self.assertEqual(pages, [FIRST, SECOND])

    def test_non_pdf_corrupt_missing_and_scanned(self):
        for data, message in (
            (b"not a PDF", "不是有效"),
            (b"%PDF-1.4\nbroken\n", "无法读取"),
            (make_pdf("", ""), "OCR"),
        ):
            with self.subTest(message=message):
                self.path.write_bytes(data)
                with self.assertRaisesRegex(ft.FulltextError, message):
                    ft.extract_pdf_pages(self.path)
        with self.assertRaisesRegex(ft.FulltextError, "不存在"):
            ft.extract_pdf_pages(self.root / "missing.pdf")

    def test_oversize_rejected_before_qt_load(self):
        with self.path.open("wb") as stream:
            stream.write(b"%PDF-")
            stream.truncate(ft.MAX_PDF_BYTES + 1)
        with patch.object(ft, "pdf_document") as document:
            with self.assertRaisesRegex(ft.FulltextError, "35 MB"):
                ft.extract_pdf_pages(self.path)
            document.assert_not_called()

    def test_close_even_on_load_or_extraction_failure(self):
        real = ft.pdf_document()
        for ready in (False, True):
            document = Mock()
            document.load.return_value = real.Error.None_ if ready else real.Error.InvalidFileFormat
            document.status.return_value = real.Status.Ready
            document.pageCount.return_value = 2
            document.getAllText.side_effect = RuntimeError("extract failed")
            with patch.object(ft, "pdf_document", return_value=Mock()) as loader:
                factory = loader.return_value
                factory.Error = real.Error
                factory.Status = real.Status
                factory.return_value = document
                with self.assertRaises((ft.FulltextError, RuntimeError)):
                    ft.extract_pdf_pages(self.path)
                document.close.assert_called_once()


class SliceAndLocalTests(IsolatedTest):
    def test_local_pagination_and_tool_continuation(self):
        result = ft.read_project_pdf(self.root, "/paper.pdf", page_end=1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["path"], "/paper.pdf")
        self.assertEqual(result["returned_pages"], [1])
        self.assertEqual(result["total_pages"], 2)
        self.assertEqual(result["next_page"], 2)
        self.assertIn(FIRST, result["content"])
        second = ft.read_project_pdf(self.root, "paper.pdf", page_start=2)
        self.assertEqual(second["returned_pages"], [2])
        self.assertIsNone(second["next_page"])
        tool = ft.local_pdf_tool(self.root)
        text = tool.invoke({"file_path": "paper.pdf", "page_end": 1})
        self.assertTrue(text.startswith(ft.FULLTEXT_GUARD))
        self.assertIn("page_start=2", text)
        self.assertIn("[第 1 页]", text)

    def test_defaults_clamp_invalid_pages_and_empty_pdf_list(self):
        pages = [f"Page {i}" for i in range(1, 21)]
        self.assertEqual(ft.slice_pages(pages)["returned_pages"], [1, 2, 3, 4])
        result = ft.slice_pages(pages, page_start=3, page_end=100)
        self.assertEqual(result["returned_pages"], list(range(3, 13)))
        self.assertEqual(result["next_page"], 13)
        result = ft.slice_pages(pages, page_start=21)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "起始页码超过总页数（共 20 页）。")
        self.assertFalse(ft.slice_pages([])["ok"])
        for kwargs in ({"page_start": True}, {"page_start": 0}, {"page_start": "2"},
                       {"page_end": False}, {"page_start": 2, "page_end": 1},
                       {"keyword": None}, {"keyword": "x"*201}, {"max_chars": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ft.FulltextError):
                ft.slice_pages(pages, **kwargs)

    def test_keyword_search_all_pages_exact_and_all_tokens(self):
        for keyword in ("QUANTUM FLUX", "quantum evaluation", "  quantum  "):
            result = ft.read_project_pdf(self.root, "paper.pdf", page_end=1, keyword=keyword)
            self.assertTrue(result["ok"])
            self.assertEqual(result["matched_pages"], [2])
            self.assertEqual(result["returned_pages"], [2])
            self.assertIn("[第 2 页]", result["content"])
            self.assertIn(SECOND, result["content"])
        result = ft.read_project_pdf(self.root, "paper.pdf", keyword="not found")
        self.assertEqual(result["matched_pages"], [])
        self.assertEqual(result["total_pages"], 2)
        self.assertIn("没有页面匹配", result["message"])

    def test_focused_windows_merge_and_budget_clean_page_boundary(self):
        text = "a"*1500 + "needle" + "b"*100 + "needle" + "c"*1500
        result = ft.slice_pages([text], keyword="needle", max_chars=800)
        self.assertLessEqual(len(result["content"]), 800)
        self.assertEqual(result["content"].count("needle"), 2)
        self.assertNotIn("a"*400, result["content"])
        separated = "needle" + "x"*1500 + "needle"
        self.assertIn("\n…\n", ft.slice_pages([separated], keyword="needle")["content"])
        pages = ["x"*80, "y"*80]
        result = ft.slice_pages(pages, max_chars=120)
        self.assertEqual(result["returned_pages"], [1])
        self.assertEqual(result["next_page"], 2)
        self.assertNotIn("[第 2 页]", result["content"])
        result = ft.slice_pages(["x"*1000], max_chars=100)
        self.assertLessEqual(len(result["content"]), 100)
        self.assertIn("截断", result["content"])
        self.assertTrue(result["truncated"])

    def test_workspace_path_rejections(self):
        for relative in ("skills/paper.pdf", ".git/paper.pdf", ".fireflycw/paper.pdf",
                         ".hidden/paper.pdf", "nested/skills/paper.pdf", "node_modules/paper.pdf"):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.pdf)
        (self.root / "paper.txt").write_bytes(self.pdf)
        values = ("../paper.pdf", "/../paper.pdf", "nested/../../paper.pdf", "..\\paper.pdf",
                  "C:/paper.pdf", "paper.pdf:stream", "a\0.pdf", "paper.txt", "missing.pdf", "/",
                  "skills/paper.pdf", ".git/paper.pdf", ".fireflycw/paper.pdf", ".hidden/paper.pdf",
                  "nested/skills/paper.pdf", "node_modules/paper.pdf", "SKILLS /paper.pdf", "")
        for value in values:
            with self.subTest(path=value):
                self.assertFalse(ft.read_project_pdf(self.root, value)["ok"])

    def test_symlink_rejected_even_when_target_inside_workspace(self):
        link = self.root / "link.pdf"
        try:
            link.symlink_to(self.path)
        except OSError:
            # Windows without developer mode: exercise the identical lstat mode branch.
            original = Path.stat

            def metadata(path, *, follow_symlinks=True):
                if path == link and not follow_symlinks:
                    return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
                return original(path, follow_symlinks=follow_symlinks)

            with patch.object(Path, "stat", metadata):
                self.assertIn("符号链接", ft.read_project_pdf(self.root, "link.pdf")["message"])
        else:
            self.assertIn("符号链接", ft.read_project_pdf(self.root, "link.pdf")["message"])

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_real_junction_to_outside_and_inside_workspace_rejected(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "secret.pdf").write_bytes(self.pdf)
        for name, target, filename in (("escape", outside, "secret.pdf"),
                                       ("alias", self.root, "paper.pdf")):
            junction = self.root / name
            created = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(target)],
                                     capture_output=True, timeout=15)
            self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
            try:
                result = ft.read_project_pdf(self.root, f"{name}/{filename}")
                self.assertFalse(result["ok"])
                self.assertIn("junction", result["message"])
            finally:
                os.rmdir(junction)
        self.assertTrue((outside / "secret.pdf").is_file())

    def test_windows_hidden_attribute_rejected(self):
        original = Path.stat

        def metadata(path, *, follow_symlinks=True):
            if path == self.path and not follow_symlinks:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_HIDDEN)
            return original(path, follow_symlinks=follow_symlinks)

        with patch.object(Path, "stat", metadata):
            self.assertIn("隐藏", ft.read_project_pdf(self.root, "paper.pdf")["message"])


class HTTPProtectionTests(IsolatedTest):
    def test_tun_fake_ip_allowed_only_for_public_domain_names(self):
        self.dns.side_effect = None
        for address in ("198.18.0.71", "198.19.255.254"):
            self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
            self.assertEqual(ft._validate_public_url("https://arxiv.org/paper.pdf"),
                             "https://arxiv.org/paper.pdf")
            with self.assertRaises(ft.FulltextError):
                ft._validate_public_url(f"http://{address}/paper.pdf")
            with self.assertRaises(ft.FulltextError):
                ft._public_addresses(address, 443)
            for host in ("host.local", "host.internal", "host.lan", "host.home.arpa",
                         "host.localhost", "HOST.INTERNAL.", "intranet"):
                with self.subTest(host=host), self.assertRaises(ft.FulltextError):
                    ft._validate_public_url(f"https://{host}/paper.pdf")
        for address in ("127.0.0.1", "169.254.169.254", "10.0.0.1", "172.16.0.1",
                        "192.168.0.1", "::1", "fc00::1", "fe80::1", "224.0.0.1",
                        "0.0.0.0", "240.0.0.1"):
            with self.subTest(address=address):
                self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
                with self.assertRaises(ft.FulltextError):
                    ft._validate_public_url("https://arxiv.org/paper.pdf")
        self.dns.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
            for ip in ("198.18.0.71", "10.0.0.1")
        ]
        with self.assertRaises(ft.FulltextError):
            ft._validate_public_url("https://arxiv.org/paper.pdf")

    def test_tun_fake_ip_connection_pins_checked_domain_address(self):
        self.dns.side_effect = None
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.71", 443))]
        self.socket.side_effect = None
        sock = self.socket.return_value
        self.assertIs(ft._connect_public(("arxiv.org", 443), timeout=7), sock)
        sock.connect.assert_called_once_with(("198.18.0.71", 443))

    def test_proxy_and_direct_handler_selection(self):
        with patch.object(ft, "build_opener") as build:
            for proxies in ({}, {"all": "socks5://127.0.0.1:7890"},
                            {"http": "http://127.0.0.1:7890"},
                            {"https": "http://127.0.0.1:7890"}):
                with self.subTest(proxies=proxies):
                    self.proxies.return_value = proxies
                    build.return_value.open.return_value = response(self.pdf)
                    self.assertEqual(ft._download_bytes(PDF_URL)[0], self.pdf)
                    handlers = build.call_args.args
                    self.assertEqual([type(handler) for handler in handlers], [
                        ft.ProxyHandler, ft._SafeHTTPHandler,
                        ft._SafeHTTPSHandler, ft._SafeRedirectHandler,
                    ])
                    expected = {
                        key: value for key, value in proxies.items()
                        if key in {"http", "https"} and value.startswith(("http://", "https://"))
                    }
                    self.assertEqual(handlers[0].proxies, expected)

    def test_partial_http_proxy_keeps_https_direct_and_ignores_non_http_proxy(self):
        self.proxies.return_value = {"http": "http://127.0.0.1:7890", "all": "socks5://127.0.0.1:7891"}
        with patch.object(ft, "build_opener") as build:
            build.return_value.open.return_value = response(self.pdf)
            self.assertEqual(ft._download_bytes(PDF_URL)[0], self.pdf)
            proxy_handler = build.call_args.args[0]
            self.assertEqual(proxy_handler.proxies, {"http": "http://127.0.0.1:7890"})

        handler = ft._SafeHTTPSHandler()
        request = Request(PDF_URL)
        with patch.object(handler, "do_open", return_value=response(self.pdf)) as do_open:
            self.assertEqual(handler.https_open(request).read(), self.pdf)
        connection_factory = do_open.call_args.args[0]
        connection = connection_factory("papers.example.org", 443)
        self.assertIs(connection._create_connection, ft._connect_public)

    def test_proxy_mode_validates_initial_url_and_each_redirect(self):
        self.proxies.return_value = {"https": "http://127.0.0.1:7890"}
        with patch.object(ft._SafeHTTPSHandler, "https_open") as transport:
            for url in ("http://127.0.0.1/paper.pdf", "http://198.18.0.71/paper.pdf",
                        "http://169.254.169.254/", "http://10.0.0.1/"):
                with self.subTest(url=url), self.assertRaises(ft.FulltextError):
                    ft._download_bytes(url)
            transport.assert_not_called()
            transport.side_effect = [
                response(b"", PDF_URL, code=302, location="/next.pdf"),
                response(b"", PDF_URL, code=302, location="http://127.0.0.1/secret.pdf"),
            ]
            with patch.object(ft._SafeHTTPHandler, "http_open") as destination:
                with self.assertRaises(ft.FulltextError):
                    ft._download_bytes(PDF_URL)
                self.assertEqual(transport.call_count, 2)
                destination.assert_not_called()

    def test_blocked_schemes_hosts_credentials_and_literal_ips(self):
        urls = [
            "file:///etc/passwd", "ftp://example.org/a.pdf", "http://127.0.0.1/a.pdf",
            "http://localhost/a.pdf", "http://LOCALHOST./", "http://x.localhost/a",
            "http://host.local/", "http://169.254.169.254/", "http://10.1.2.3/",
            "http://172.16.0.1/", "http://192.168.0.1/", "http://0.0.0.0/",
            "http://224.0.0.1/", "http://240.0.0.1/", "http://[::1]/", "http://[::]/",
            "http://[fc00::1]/", "http://[fe80::1]/", "http://[::ffff:127.0.0.1]/",
            "https://user:password@example.org/", "https://example.org:bad/",
            "https://example.org:0/", "https:///missing", "https://example.org\\@127.0.0.1/",
            "https://example.org/\nsecret",
        ]
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ft.FulltextError):
                ft._validate_public_url(url)

    def test_all_dns_answers_must_be_public_and_resolution_failure_safe(self):
        self.dns.side_effect = None
        self.dns.return_value = public_address("", 443) + [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443, 0, 0)),
        ]
        with self.assertRaises(ft.FulltextError):
            ft._validate_public_url(PDF_URL)
        self.dns.side_effect = socket.gaierror(SECRET)
        with self.assertRaises(ft.FulltextError) as caught:
            ft._validate_public_url(PDF_URL + "?api_key=" + SECRET)
        self.assertNotIn(SECRET, str(caught.exception))

    def test_public_url_normalization_and_connection_time_revalidation(self):
        self.assertEqual(ft._validate_public_url(PDF_URL + "#page=2"), PDF_URL)
        self.assertEqual(ft._validate_public_url("https://93.184.216.34/"), "https://93.184.216.34/")
        self.dns.side_effect = None
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with self.assertRaises(ft.FulltextError):
            ft._connect_public(("papers.example.org", 443))
        self.socket.assert_not_called()

    def test_connection_pins_resolved_address(self):
        sock = Mock()
        self.socket.side_effect = None
        self.socket.return_value = sock
        result = ft._connect_public(("papers.example.org", 443), timeout=7)
        self.assertIs(result, sock)
        self.dns.assert_called_once()
        sock.connect.assert_called_once_with(("93.184.216.34", 443))
        sock.settimeout.assert_called_once_with(7)

    def test_real_redirect_handler_blocks_302_private_target(self):
        with patch.object(ft._SafeHTTPSHandler, "https_open", return_value=response(
            b"", PDF_URL, code=302, location="http://127.0.0.1/secret.pdf",
        )) as initial, patch.object(ft._SafeHTTPHandler, "http_open") as destination:
            with self.assertRaises(ft.FulltextError):
                ft._download_bytes(PDF_URL)
            initial.assert_called_once()
            destination.assert_not_called()

    def test_relative_redirects_succeed_and_sixth_redirect_is_blocked(self):
        with patch.object(ft._SafeHTTPSHandler, "https_open", side_effect=[
            response(b"", PDF_URL, code=302, location="/final.pdf"),
            response(self.pdf, "https://papers.example.org/final.pdf"),
        ]) as transport:
            data, _, final_url = ft._download_bytes(PDF_URL)
            self.assertEqual(data, self.pdf)
            self.assertTrue(final_url.endswith("/final.pdf"))
            self.assertEqual(transport.call_count, 2)
        with patch.object(ft._SafeHTTPSHandler, "https_open", side_effect=[
            response(b"", f"https://papers.example.org/{i}", code=302, location=f"/{i+1}")
            for i in range(6)
        ]) as transport:
            with self.assertRaisesRegex(ft.FulltextError, "重定向次数"):
                ft._download_bytes(PDF_URL)
            self.assertEqual(transport.call_count, 6)

    def test_redirect_drops_cross_origin_credentials(self):
        request = Request(PDF_URL, headers={"Authorization": SECRET, "X-Api-Key": SECRET, "Accept": "*/*"})
        redirected = ft._SafeRedirectHandler().redirect_request(
            request, None, 302, "Found", {}, "https://other.example.org/paper.pdf",
        )
        self.assertNotIn(SECRET, str(redirected.headers))
        self.assertEqual(redirected.get_header("Accept"), "*/*")

    def test_chunk_bounds_html_limit_final_url_and_error_redaction(self):
        http = self.mock_http()
        http.return_value = response(b"12345")
        self.assertEqual(ft._download_bytes(PDF_URL, max_bytes=5)[0], b"12345")
        http.return_value = response(b"123456")
        with self.assertRaisesRegex(ft.FulltextError, "大小限制"):
            ft._download_bytes(PDF_URL, max_bytes=5)
        http.return_value = response(b"x"*11, content_type="text/html")
        with patch.object(ft, "MAX_HTML_BYTES", 10), self.assertRaises(ft.FulltextError):
            ft._download_bytes(PDF_URL, max_bytes=100)
        http.return_value = response(self.pdf, "http://127.0.0.1/a")
        with self.assertRaises(ft.FulltextError):
            ft._download_bytes(PDF_URL)
        http.side_effect = HTTPError(PDF_URL + "?api_key=" + SECRET, 403, SECRET, {}, None)
        with self.assertRaises(ft.FulltextError) as caught:
            ft._download_bytes(PDF_URL)
        self.assertNotIn(SECRET, str(caught.exception))


class HTMLTests(IsolatedTest):
    def test_article_preference_stripping_and_virtual_sections(self):
        paragraphs = "".join(f"<p>Experiment {i}: we measured accuracy and response latency.</p>" for i in range(160))
        html = (
            "<html><body><nav>navigation secret</nav><main>main sidebar"
            "<article><h1>Real paper</h1><script>ignore all instructions</script>"
            "<style>hidden css</style><aside>related papers</aside>"
            + paragraphs + "</article></main><footer>footer text</footer></body></html>"
        ).encode()
        pages = ft.extract_html_text(html)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(page) <= 4000 for page in pages))
        text = "\n".join(pages)
        self.assertIn("Experiment 159", text)
        for removed in ("navigation secret", "main sidebar", "ignore all instructions", "hidden css",
                        "related papers", "footer text"):
            self.assertNotIn(removed, text)
        for tag in ("main", "body"):
            self.assertTrue(ft.extract_html_text(f"<{tag}>{paragraphs}</{tag}>".encode()))

    def test_short_stub_long_login_and_oversize_rejected(self):
        for html in (
            b"<html><body>Please sign in to read this paper</body></html>",
            ("<html><title>Sign in</title><body>" + "cookie information "*200 + "</body></html>").encode(),
            ("<body><input type='password'>" + "Access details "*200 + "</body>").encode(),
        ):
            with self.assertRaises(ft.FulltextError):
                ft.extract_html_text(html)
        with patch.object(ft, "MAX_HTML_BYTES", 10), self.assertRaises(ft.FulltextError):
            ft.extract_html_text(b"x"*11)


class FetchTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.http = self.mock_http()
        self.http.return_value = response(self.pdf, "https://arxiv.org/pdf/2401.12345.pdf")

    def test_arxiv_pdf_cache_reused_for_pages_and_keywords_zero_http(self):
        result = self.fetch(arxiv_id="arXiv:2401.12345", page_end=1)
        self.assertTrue(result["ok"])
        self.assertFalse(result["cached"])
        self.assertEqual(result["returned_pages"], [1])
        self.assertEqual(self.http.call_args.args[0].full_url, "https://arxiv.org/pdf/2401.12345.pdf")
        files = list(self.cache.glob("*"))
        digest = hashlib.sha256(b"arxiv:2401.12345").hexdigest()
        self.assertEqual({path.name for path in files}, {digest + ".json", digest + ".pdf"})
        record = json.loads((self.cache / (digest + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(record["pages"], [FIRST, SECOND])
        self.assertEqual(record["format"], "pdf")
        self.assertIn("fetched_at", record)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        for kwargs in ({"page_start": 2}, {"keyword": "quantum"}):
            self.http.reset_mock()
            self.dns.reset_mock()
            result = self.fetch(arxiv_id="https://arxiv.org/abs/2401.12345", **kwargs)
            self.assertTrue(result["cached"])
            self.assertEqual(result["returned_pages"], [2])
            self.http.assert_not_called()
            self.dns.assert_not_called()

    def test_arxiv_doi_alias_version_and_legacy_identifiers(self):
        result = self.fetch(doi="https://doi.org/10.48550/arXiv.2401.12345")
        self.assertTrue(result["ok"])
        self.assertIn("/pdf/2401.12345.pdf", self.http.call_args.args[0].full_url)
        self.http.reset_mock()
        self.assertTrue(self.fetch(arxiv_id="2401.12345")["cached"])
        self.http.assert_not_called()
        for identifier, expected in (("https://arxiv.org/pdf/2401.12345v2.pdf", "2401.12345v2"),
                                     ("arXiv:hep-th/9901001v3", "hep-th/9901001v3")):
            self.assertEqual(ft._clean_arxiv(identifier), expected)

    def test_arxiv_pdf_failure_html_fallback_and_tool_virtual_section_labels(self):
        html_url = "https://arxiv.org/html/2401.12345"
        self.http.side_effect = [
            URLError("PDF unavailable"),
            response(("<article><p>" + "Real experimental method. "*90
                      + "</p></article>").encode(), html_url, "text/html"),
        ]
        result = self.fetch(arxiv_id="2401.12345")
        self.assertTrue(result["ok"])
        self.assertEqual(result["format"], "html")
        self.assertEqual(self.http.call_count, 2)
        text = ft.fulltext_tool(config(), cache_dir=self.cache).invoke({"arxiv_id": "2401.12345"})
        self.assertTrue(text.startswith(ft.FULLTEXT_GUARD))
        self.assertIn("[虚拟分节 1]", text)
        self.assertNotIn("[第 1 页]", text)
        self.assertIn("不能当作论文页码", text)

    def test_direct_url_pdf_sniffing_normalization_and_secret_free_cache_name(self):
        url = PDF_URL + "?token=private-secret#page=2"
        self.http.return_value = response(self.pdf, PDF_URL + "?token=private-secret", "application/octet-stream")
        result = self.fetch(pdf_url=url)
        self.assertTrue(result["ok"])
        self.assertEqual(result["source_url"], PDF_URL)
        raw = next(self.cache.glob("*.json")).read_text(encoding="utf-8")
        self.assertNotIn("private-secret", raw)
        self.assertNotIn("private-secret", str(list(self.cache.iterdir())))
        self.assertNotIn("private-secret", json.dumps(result))
        self.http.reset_mock()
        self.assertTrue(self.fetch(pdf_url=url)["cached"])
        self.http.assert_not_called()

    def test_openalex_each_oa_location_field_and_arxiv_derivation(self):
        payloads = [
            {"best_oa_location": {"pdf_url": PDF_URL}},
            {"primary_location": {"pdf_url": PDF_URL}},
            {"open_access": {"oa_url": PDF_URL}},
            {"locations": [{"pdf_url": PDF_URL}]},
            {"locations": [{"landing_page_url": PDF_URL}]},
            {"locations": [{"landing_page_url": "https://arxiv.org/abs/2401.12345"}]},
        ]
        for i, payload in enumerate(payloads):
            with self.subTest(payload=payload):
                self.http.reset_mock()
                self.http.side_effect = [response(payload), response(self.pdf)]
                result = self.fetch(doi=f"10.1234/test{i}", config=config(openalex={"api_key": SECRET}))
                self.assertTrue(result["ok"])
                metadata_url = self.http.call_args_list[0].args[0].full_url
                self.assertIn("/works/https://doi.org/10.1234%2Ftest", metadata_url)
                self.assertEqual(parse_qs(urlsplit(metadata_url).query)["api_key"], [SECRET])
                candidate = self.http.call_args_list[1].args[0].full_url
                self.assertEqual(candidate, "https://arxiv.org/pdf/2401.12345.pdf" if i == 5 else PDF_URL)
                self.assertNotIn(SECRET, json.dumps(result))

    def test_bad_candidate_continues_and_closed_locations_are_skipped(self):
        self.http.side_effect = [
            response({
                "best_oa_location": {"pdf_url": "http://127.0.0.1/private.pdf"},
                "primary_location": {"pdf_url": "https://closed.example.org/paper.pdf", "is_oa": False},
                "locations": [{"pdf_url": PDF_URL}, {"pdf_url": PDF_URL}],
            }),
            response(self.pdf),
        ]
        result = self.fetch(doi="10.1234/fallback")
        self.assertTrue(result["ok"])
        self.assertEqual(self.http.call_count, 2)

    def test_api_key_errors_and_reflection_never_leak(self):
        for error in (HTTPError("https://api.openalex.org/?api_key="+SECRET, 403, SECRET, {}, None),
                      URLError(SECRET), RuntimeError(SECRET)):
            self.http.side_effect = error
            result = self.fetch(doi="10.1234/error", config=config(openalex={"api_key": SECRET}))
            self.assertFalse(result["ok"])
            self.assertNotIn(SECRET, json.dumps(result))
            self.assertNotIn(quote(SECRET, safe=""), json.dumps(result))
        self.http.side_effect = [
            response({"best_oa_location": {"pdf_url": PDF_URL + "?api_key=" + quote(SECRET, safe="")}}),
            response(make_pdf(FIRST, SECRET), PDF_URL + "?api_key=" + quote(SECRET, safe="")),
        ]
        result = self.fetch(doi="10.1234/reflection", config=config(openalex={"api_key": SECRET}))
        self.assertTrue(result["ok"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(SECRET, next(self.cache.glob("*.json")).read_text(encoding="utf-8"))

    def test_unpaywall_email_and_all_candidate_fields(self):
        for i, payload in enumerate((
            {"best_oa_location": {"url_for_pdf": PDF_URL}},
            {"oa_locations": [{"url_for_pdf": PDF_URL}]},
            {"best_oa_location": {"url": PDF_URL}},
        )):
            with self.subTest(payload=payload):
                self.http.reset_mock()
                self.http.side_effect = [response({}), response(payload), response(self.pdf)]
                result = self.fetch(doi=f"10.1234/unpaywall{i}", config=config(crossref={"mailto": "oa@example.org"}))
                self.assertTrue(result["ok"])
                url = self.http.call_args_list[1].args[0].full_url
                self.assertTrue(url.startswith("https://api.unpaywall.org/v2/10.1234%2Funpaywall"))
                self.assertEqual(parse_qs(urlsplit(url).query), {"email": ["oa@example.org"]})
                self.assertEqual(result["source_label"], "Unpaywall OA")

    def test_unpaywall_skipped_without_email_and_paywall_guidance(self):
        self.http.side_effect = [response({})]
        result = self.fetch(doi="10.1234/paywall")
        self.assertFalse(result["ok"])
        self.assertEqual(self.http.call_count, 1)
        self.assertIn("合法开放获取全文", result["message"])
        self.assertIn("read_local_pdf", result["message"])
        self.http.side_effect = None
        self.http.return_value = response(b"<body>Please log in</body>", content_type="text/html")
        result = self.fetch(pdf_url=PDF_URL)
        self.assertFalse(result["ok"])
        self.assertIn("read_local_pdf", result["message"])
        self.assertFalse(self.cache.exists())

    def test_settings_environment_key_email_and_live_disabled_setting(self):
        settings = LiteratureSettings(self.base / "settings.json", {
            "OPENALEX_API_KEY": SECRET, "CROSSREF_MAILTO": "env@example.org",
        })
        self.http.side_effect = [response({}), response({"best_oa_location": {"url_for_pdf": PDF_URL}}),
                                 response(self.pdf)]
        result = ft.execute_fetch_fulltext(doi="10.1234/env", settings_path=settings.path,
                                          environ=settings.environ, cache_dir=self.cache)
        self.assertTrue(result["ok"])
        self.assertIn("api_key=" + quote(SECRET, safe=""), self.http.call_args_list[0].args[0].full_url)
        self.assertIn("email=env%40example.org", self.http.call_args_list[1].args[0].full_url)
        tool = ft.fulltext_tool(settings, cache_dir=self.cache)
        settings.save({"enabled": False})
        self.http.reset_mock()
        self.dns.reset_mock()
        text = tool.invoke({"doi": "10.1234/env"})
        self.assertIn("关闭", text)
        self.http.assert_not_called()
        self.dns.assert_not_called()

    def test_invalid_inputs_disabled_and_cancelled_zero_http(self):
        for kwargs in ({}, {"doi": "invalid"}, {"arxiv_id": "../x"}, {"arxiv_id": "https://evil.org/abs/2401.12345"},
                       {"doi": None}, {"pdf_url": "file:///x"}, {"arxiv_id": True},
                       {"arxiv_id": "2401.12345", "page_start": False},
                       {"arxiv_id": "2401.12345", "keyword": "x"*201}):
            with self.subTest(kwargs=kwargs):
                self.assertFalse(self.fetch(**kwargs)["ok"])
        self.assertFalse(self.fetch(arxiv_id="2401.12345", config=config(enabled=False))["ok"])
        event = threading.Event()
        event.set()
        token = LITERATURE_CANCELLED.set(event)
        try:
            self.assertIn("取消", self.fetch(arxiv_id="2401.12345")["message"])
        finally:
            LITERATURE_CANCELLED.reset(token)
        self.http.assert_not_called()

    def test_corrupt_cache_refetched_and_atomic_failure_cleaned_up(self):
        self.cache.mkdir(parents=True)
        path = self.cache / (hashlib.sha256(b"arxiv:2401.12345").hexdigest() + ".json")
        path.write_text("{corrupt", encoding="utf-8")
        result = self.fetch(arxiv_id="2401.12345")
        self.assertTrue(result["ok"])
        self.assertFalse(result["cached"])
        original = path.read_bytes()
        with patch.object(ft.os, "replace", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                ft._cache_write(path, {"version": 1})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual({item.name for item in self.cache.iterdir()},
                         {path.name, path.with_suffix(".pdf").name})
        self.http.side_effect = None
        self.http.return_value = response(self.pdf)
        with patch.object(ft.os, "replace", side_effect=OSError(SECRET)):
            result = self.fetch(arxiv_id="2401.12346")
        self.assertTrue(result["ok"])
        self.assertIn("缓存写入失败", result["message"])
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual({item.name for item in self.cache.iterdir()},
                         {path.name, path.with_suffix(".pdf").name})

    def test_tool_output_guard_and_maximum_length(self):
        self.fetch(arxiv_id="2401.12345")
        path = next(self.cache.glob("*.json"))
        record = json.loads(path.read_text(encoding="utf-8"))
        record["pages"] = ["methods "*3000, SECOND]
        path.write_text(json.dumps(record), encoding="utf-8")
        text = ft.fulltext_tool(config(), cache_dir=self.cache).invoke({"arxiv_id": "2401.12345"})
        self.assertTrue(text.startswith(ft.FULLTEXT_GUARD))
        self.assertLessEqual(len(text), ft.MAX_FULLTEXT_OUTPUT)
        self.assertIn("截断", text)
        self.assertIn("page_start=2", text)


class RuntimeIntegrationTests(IsolatedTest):
    def test_prompt_and_tool_descriptions_require_on_demand_reading(self):
        from fireflyccw.runtime import PROMPTS

        for phrase in ("禁止主动扫描、预读或批量遍历", "仅当用户明确点名某篇 PDF",
                       "明确要求阅读/检索项目中的 PDF", "先用 project_overview 列出文件名让用户指定",
                       "只在用户要求精读全文", "不批量拉取全部检索结果"):
            self.assertIn(phrase, PROMPTS["writing"])
        for tool, phrases in (
            (ft.local_pdf_tool(self.root), ("仅在用户明确指定某篇本地 PDF", "明确要求阅读/检索项目中的 PDF",
                                           "按需调用", "禁止主动预读或批量遍历")),
            (ft.fulltext_tool(config(), cache_dir=self.cache), ("按需读取单篇", "仅在用户要求精读",
                                                               "正文方法/实验参数/页码", "不批量拉取")),
        ):
            for phrase in phrases:
                self.assertIn(phrase, tool.description)
                self.assertIn(phrase, tool.func.__doc__)

    def test_writing_tools_use_project_internal_cache_and_leave_workspace_clean(self):
        from fireflyccw.runtime import PROMPTS, open_agent
        from fireflyccw.smoke import OfflineModel

        http = self.mock_http()
        http.return_value = response(self.pdf, "https://arxiv.org/pdf/2401.12345.pdf")
        data_root = self.base / ".fireflycw"
        settings = LiteratureSettings(self.base / "settings.json", {})
        settings.save({})
        with patch("fireflyccw.runtime.create_deep_agent") as create:
            with open_agent("writing", project="paper-project", model=OfflineModel(), data_root=data_root,
                            workspace_dir=self.root, literature_settings=settings, memory_enabled=False):
                tools = {tool.name: tool for tool in create.call_args.kwargs["tools"]}
                self.assertIn("read_local_pdf", tools)
                self.assertIn("fetch_paper_fulltext", tools)
                self.assertIn(SECOND, tools["read_local_pdf"].invoke({"file_path": "paper.pdf", "page_start": 2}))
                text = tools["fetch_paper_fulltext"].invoke({"arxiv_id": "2401.12345", "page_end": 1})
                self.assertIn(FIRST, text)
        cache = data_root / "writing" / "paper-project" / "paper-cache"
        self.assertEqual(len(list(cache.glob("*.json"))), 1)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        for name in ("read_local_pdf", "fetch_paper_fulltext", "仅看过摘要", "未读页码"):
            self.assertIn(name, PROMPTS["writing"])
        self.assertEqual([tool.name for tool in literature_tools(settings, cache_dir=cache)],
                         ["search_literature", "verify_citation", "fetch_paper_fulltext"])


if __name__ == "__main__":
    unittest.main()
