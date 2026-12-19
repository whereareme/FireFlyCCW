from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import urllib.error
from pathlib import Path

import pytest

from fireflyccw import updater


def test_version_comparison():
    assert updater.is_newer_version("v0.1.2", "0.1.1")
    assert updater.is_newer_version("0.1.2", "0.1.2-rc1")
    assert not updater.is_newer_version("0.1.2-rc1", "0.1.2")
    assert updater.parse_version("1.2") < updater.parse_version("1.2.1")


def test_url_scheme_validation():
    assert updater.validate_update_url("https://example.com/latest.json").startswith("https")
    for url in ("file:///tmp/latest.json", "javascript:alert(1)", "latest.json"):
        with pytest.raises(updater.UpdateError):
            updater.validate_update_url(url)


class FakeResponse:
    def __init__(self, payload):
        self._stream = io.BytesIO(payload)
        self.headers = {"Content-Length": str(len(payload))}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, size=-1):
        return self._stream.read(size)


def test_hotfix_upgrade_and_restart(monkeypatch):
    manifest = {"version": "0.4.2", "revision": 2}
    monkeypatch.setattr(updater, "resolve_update_manifest", lambda _: updater._normalize_manifest(manifest))
    result = updater.check_for_updates(current="0.4.2.1")
    assert result["available"] and result["update_type"] == "hotfix"
    assert result["current_version"] == result["latest_version"] == "0.4.2"
    assert result["update_id"] == "0.4.2.2"
    monkeypatch.setattr(updater.importlib.metadata, "version", lambda _: result["update_id"])
    assert not updater.check_for_updates()["available"]
    assert not updater.check_for_updates(current="0.4.2.3")["available"]
    assert not updater.check_for_updates(current="0.4.3")["available"]
    assert updater.check_for_updates(current="0.4.1")["update_type"] == "release"
    manifest.update(version="0.4.3", revision=0)
    assert updater.check_for_updates()["available"]
    assert updater.check_for_updates()["latest_revision"] == 0
    for bad in (True, -1, "2", 1.5, 3):
        with pytest.raises(updater.UpdateError, match="修订号"):
            updater._normalize_manifest({"version": "0.4.2.2", "revision": bad})


def test_hotfix_fallback_and_mirrors(monkeypatch):
    fallback = updater._normalize_manifest(updater._github_manifest({"tag_name": "v0.4.2.1"}))
    assert fallback["revision"] == 1
    monkeypatch.setattr(updater, "_fetch_json", lambda url, timeout: {"version": "0.4.2", "revision": int(url)})
    assert updater._race_latest_manifest(["1", "2"])["version"] == "0.4.2.2"


def test_manifest_and_github_fallback(monkeypatch):
    monkeypatch.delenv("FIREFLY_UPDATE_URL", raising=False)
    release = {
        "tag_name": "v0.2.0",
        "body": "notes",
        "html_url": "https://github.com/whereareme/FireFlyCCW/releases/tag/v0.2.0",
        "assets": [{
            "name": "fireflyccw-0.2.0-py3-none-any.whl",
            "browser_download_url": "https://example.com/fireflyccw.whl",
        }, {
            "name": "SHA256SUMS.txt",
            "browser_download_url": "https://example.com/SHA256SUMS.txt",
        }],
    }
    calls = []

    def fake_open(request, timeout=0):
        calls.append(request.full_url)
        if request.full_url.endswith("latest.json"):
            raise urllib.error.HTTPError(request.full_url, 404, "missing", {}, None)
        if request.full_url.endswith("SHA256SUMS.txt"):
            return FakeResponse(("0" * 64 + "  fireflyccw-0.2.0-py3-none-any.whl\n").encode())
        return FakeResponse(json.dumps(release).encode())

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_open)
    result = updater.resolve_update_manifest()
    assert result["version"] == "0.2.0"
    assert result["notes"] == "notes"
    assert any("api.github.com" in url for url in calls)


def test_hot_update_download_verify_and_stamp_sync(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    app = bundle / "app"
    venv = bundle / ".venv"
    app.mkdir(parents=True)
    venv.mkdir()
    (app / "requirements.lock.txt").write_text("old==1\n", encoding="utf-8")
    wheel_bytes = b"new-wheel"
    req_bytes = b"new==2\n"
    wheel_hash = hashlib.sha256(wheel_bytes).hexdigest()
    req_hash = hashlib.sha256(req_bytes).hexdigest()
    payloads = {
        "https://example.com/wheel.whl": wheel_bytes,
        "https://example.com/requirements.lock.txt": req_bytes,
    }

    def fake_open(request, timeout=0):
        return FakeResponse(payloads[request.full_url])

    calls = []

    def runner(command, env=None):
        calls.append(command)
        return None

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_open)
    monkeypatch.setattr(updater, "_find_uv", lambda *_args, **_kwargs: Path("uv.exe"))
    result = updater.apply_hot_update(
        {
            "version": "0.2.0",
            "release_url": "https://example.com/release",
            "wheel": {"filename": "fireflyccw-0.2.0-py3-none-any.whl", "url": "https://example.com/wheel.whl", "sha256": wheel_hash},
            "requirements": {"filename": "requirements.lock.txt", "url": "https://example.com/requirements.lock.txt", "sha256": req_hash},
        },
        data_root=tmp_path / "data",
        bundle_root=bundle,
        source_root=tmp_path,
        runner=runner,
    )
    assert result["ok"]
    assert (app / "fireflyccw-0.2.0-py3-none-any.whl").read_bytes() == wheel_bytes
    assert (app / "requirements.lock.txt").read_bytes() == req_bytes
    stamp = (app / "package-stamp.txt").read_text(encoding="ascii").strip()
    expected_stamp = f"0.2.0-{hashlib.sha256(f'{wheel_hash}:{req_hash}'.encode('ascii')).hexdigest()[:12]}"
    assert stamp == expected_stamp
    assert (venv / ".fireflyccw-env-stamp").read_text(encoding="ascii").strip() == stamp
    assert any("requirements.lock.txt" in " ".join(call) for call in calls)


def test_requirements_install_falls_back_to_next_mirror(tmp_path):
    req = tmp_path / "requirements.lock.txt"
    req.write_text("demo==1\n", encoding="utf-8")
    calls = []

    def runner(command, env=None):
        calls.append(command)
        if "pypi.tuna.tsinghua.edu.cn" in " ".join(command):
            raise RuntimeError("first mirror unavailable")

    updater._install_requirements(
        req,
        uv=Path("uv.exe"),
        runner=runner,
        environ={},
    )
    assert any("mirrors.aliyun.com" in " ".join(command) for command in calls)


def test_download_sha256_failure_deletes_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        updater.urllib.request,
        "urlopen",
        lambda request, timeout=0: FakeResponse(b"unexpected"),
    )
    target = tmp_path / "wheel.whl"
    with pytest.raises(updater.UpdateError, match="SHA-256"):
        updater._download(
            "https://example.com/wheel.whl",
            target,
            timeout=15,
            stage="verifying",
            progress=None,
            sha256="0" * 64,
        )
    assert not target.exists()


def test_source_checkout_hot_update_guard(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nversion='0.1.0'\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    with pytest.raises(updater.UpdateError, match="源码模式"):
        updater.apply_hot_update(
            {
                "version": "0.2.0",
                "wheel": {"filename": "x.whl", "url": "https://example.com/x.whl"},
            },
            data_root=tmp_path,
            source_root=tmp_path,
        )


def test_source_zip_detects_update_without_replacing_editable_install(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").touch()
    cli = tmp_path / "src/fireflyccw/cli.py"
    cli.parent.mkdir(parents=True)
    cli.touch()
    monkeypatch.setattr(updater, "resolve_update_manifest", lambda _: {
        "version": "0.4.1", "wheel": {"filename": "fireflyccw-0.4.1-py3-none-any.whl"},
    })
    result = updater.check_for_updates(current="0.3.7", source_root=tmp_path)
    assert result["available"] and not result["can_hot_update"]
    assert "便携包" in result["hot_update_reason"] and "git pull" not in result["hot_update_reason"]
    with pytest.raises(updater.UpdateError, match="源码模式"):
        updater.apply_hot_update(result["manifest"], data_root=tmp_path, source_root=tmp_path)


def test_restart_flag_for_standalone_preferences(tmp_path):
    from PySide6.QtCore import QObject
    from fireflyccw.preferences import PreferencesBridge

    class Parent(QObject):
        restart_requested = False

        def __init__(self):
            super().__init__()

        def close(self):
            return True

    parent = Parent()
    bridge = PreferencesBridge(parent, root=tmp_path)
    result = json.loads(bridge.restartApplication())
    assert result["ok"]
    assert parent.restart_requested


def test_build_release_manifest_output(tmp_path):
    module_path = Path(__file__).parents[1] / "scripts" / "build_windows_release.py"
    spec = importlib.util.spec_from_file_location("build_windows_release", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    wheel = tmp_path / "fireflyccw-0.2.0-py3-none-any.whl"
    requirements = tmp_path / "requirements.lock.txt"
    portable = tmp_path / "FireFlyCCW-v0.2.0-windows-portable.zip"
    for path in (wheel, requirements, portable):
        path.write_bytes(path.name.encode())
    manifest_path = module.write_release_manifest(
        tmp_path,
        version="0.2.0",
        python_version="3.12",
        wheel=wheel,
        requirements=requirements,
        portable=portable,
        installer=None,
        release_base_url="https://example.com/releases/v0.2.0",
        notes="release notes",
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["version"] == "0.2.0"
    assert manifest["wheel"]["sha256"] == hashlib.sha256(wheel.read_bytes()).hexdigest()
    assert manifest["requirements"]["size"] == requirements.stat().st_size
    assert manifest["min_python"] == "3.12"
    patch_wheel = wheel.rename(tmp_path / "fireflyccw-0.2.0.1-py3-none-any.whl")
    patch = module.write_release_manifest(
        tmp_path, version="0.2.0", tag="v0.2.0.1", python_version="3.12",
        wheel=patch_wheel, requirements=requirements, portable=portable, installer=None,
        release_base_url="https://example.com/releases/v0.2.0.1", notes="patch",
    )
    manifest = json.loads(patch.read_text(encoding="utf-8"))
    assert manifest["revision"] == 1 and manifest["update_type"] == "hotfix"
    assert manifest["display_version"] == "0.2.0"
    assert updater.is_newer_version(manifest["version"], "0.2.0")
    assert not updater.is_newer_version(manifest["version"], "0.2.0.1")


def test_manifest_requires_sha256_and_rejects_traversal():
    with pytest.raises(updater.UpdateError, match="SHA-256"):
        updater._manifest_hashes({
            "wheel": {"filename": "fireflyccw-1.0.0.whl", "sha256": ""},
        })
    with pytest.raises(updater.UpdateError):
        updater._normalize_manifest({
            "version": "1.0.0",
            "wheel": {
                "filename": "../fireflyccw-1.0.0.whl",
                "url": "https://example.com/wheel.whl",
                "sha256": "0" * 64,
            },
        })


def test_requirements_install_uses_pip_index_url(tmp_path):
    req = tmp_path / "requirements.lock.txt"
    req.write_text("demo==1\\n", encoding="utf-8")
    calls = []
    updater._install_requirements(
        req,
        uv=None,
        runner=lambda command, env=None: calls.append(command),
        environ={"FIREFLY_PYPI_MIRRORS": "https://mirror.example/simple"},
    )
    assert "--index-url" in calls[0]


def test_hot_update_allows_no_app_root(monkeypatch, tmp_path):
    wheel_bytes = b"wheel"
    wheel_hash = hashlib.sha256(wheel_bytes).hexdigest()
    monkeypatch.setattr(updater, "deployment_info", lambda **kwargs: {
        "can_hot_update": True, "hot_update_reason": "", "app_root": None,
        "bundle_root": None, "venv_root": None,
    })
    wheel_path = tmp_path / "wheel.whl"
    wheel_path.write_bytes(wheel_bytes)
    monkeypatch.setattr(updater, "_download", lambda *args, **kwargs: wheel_path)
    monkeypatch.setattr(updater, "_run", lambda *args, **kwargs: None)
    result = updater.apply_hot_update({
        "version": "1.0.0",
        "wheel": {"filename": "fireflyccw-1.0.0.whl", "url": "https://example.com/wheel.whl", "sha256": wheel_hash},
    }, data_root=tmp_path / "data")
    assert result["ok"]


def test_preferences_skip_update_version_and_changelog_section(tmp_path):
    import json
    from fireflyccw.preferences import PreferencesBridge

    prefs = PreferencesBridge(None, root=tmp_path)
    assert prefs.current()["skipped_update_version"] == ""
    saved = json.loads(prefs.skipUpdateVersion("v0.1.2"))
    assert saved["ok"]
    assert prefs.current()["skipped_update_version"] == "0.1.2"
    cleared = json.loads(prefs.skipUpdateVersion(""))
    assert cleared["ok"]
    assert prefs.current()["skipped_update_version"] == ""


def test_hot_update_syncs_preinstalled_bundled_python_stamp(monkeypatch, tmp_path):
    bundle = tmp_path / "portable"
    app_root = bundle / "app"
    bundled_py = app_root / "python"
    bundled_py.mkdir(parents=True)
    (bundled_py / ".fireflyccw-env-stamp").write_text("0.1.1-old\r\n", encoding="ascii")
    wheel_bytes = b"wheel-0.1.3"
    wheel_hash = hashlib.sha256(wheel_bytes).hexdigest()
    wheel_path = tmp_path / "fireflyccw-0.1.3-py3-none-any.whl"
    wheel_path.write_bytes(wheel_bytes)
    monkeypatch.setattr(updater, "deployment_info", lambda **kwargs: {
        "can_hot_update": True,
        "hot_update_reason": "",
        "app_root": app_root,
        "bundle_root": bundle,
        "venv_root": bundle / ".venv",
    })
    monkeypatch.setattr(updater, "_download", lambda *args, **kwargs: wheel_path)
    monkeypatch.setattr(updater, "_run", lambda *args, **kwargs: None)
    result = updater.apply_hot_update({
        "version": "0.1.3",
        "wheel": {"filename": wheel_path.name, "url": "https://example.com/wheel.whl", "sha256": wheel_hash},
    }, data_root=bundle)
    assert result["ok"]
    pkg_stamp = (app_root / "package-stamp.txt").read_bytes()
    assert pkg_stamp.startswith(b"0.1.3-")
    assert (bundled_py / ".fireflyccw-env-stamp").read_bytes() == pkg_stamp
    assert not (bundle / ".venv").exists()


def test_update_notes_dialog_popup_markdown_skip_and_apply_in_webengine(tmp_path):
    import json
    import os
    import time
    import pytest
    if os.environ.get("GITHUB_ACTIONS") == "true" and not os.environ.get("FIREFLY_RUN_GUI_TESTS"):
        pytest.skip("Skip interactive QWebEngineView dialog test on headless GitHub Actions runner")
    from PySide6.QtWidgets import QApplication
    from fireflyccw.conversation.window import ConversationWindow

    app = QApplication.instance() or QApplication([])
    window = ConversationWindow(root=tmp_path)
    loaded = {"ok": False}
    window.view.loadFinished.connect(lambda ok: loaded.__setitem__("ok", bool(ok)))
    window.show()

    def pump(seconds: float = 0.05):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

    def wait_until(predicate, timeout: float = 8.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def eval_js(script: str):
        box = {"done": False, "value": None}

        def cb(val):
            box["value"] = val
            box["done"] = True

        window.view.page().runJavaScript(script, cb)
        assert wait_until(lambda: box["done"], timeout=5.0), f"JS timed out: {script}"
        return box["value"]

    try:
        assert wait_until(lambda: loaded["ok"], timeout=10.0)
        assert wait_until(lambda: bool(eval_js("Boolean(window.preferencesBridge || document.getElementById('update-notes-dialog'))")))
        pump(0.4)

        sample_payload = {
            "ok": True,
            "operation": "check",
            "available": True,
            "current_version": "0.1.1",
            "latest_version": "0.2.0",
            "published_at": "2026-12-08T12:00:00Z",
            "notes": "## 新功能\n- 新增 **流萤自动镜像** 与 `更新日志弹窗`\n- <script>window.__xss=1</script>安全过滤测试",
            "release_url": "https://github.com/whereareme/FireFlyCCW/releases/tag/v0.2.0",
            "can_hot_update": True,
            "hot_update_reason": "",
            "manifest": {"version": "0.2.0", "published_at": "2026-12-08T12:00:00Z"},
        }

        # 1. Auto check finds a newer version -> pops up release notes dialog safely.
        eval_js("updateCheckMode = 'auto';")
        window.preferences.updateCompleted.emit(json.dumps(sample_payload, ensure_ascii=False))
        assert wait_until(lambda: bool(eval_js("Boolean(document.getElementById('update-notes-dialog')?.open)")))
        dialog_info = json.loads(eval_js("""JSON.stringify((() => {
            const notes = document.getElementById('update-dialog-notes');
            return {
                title: document.getElementById('update-dialog-title')?.textContent || '',
                meta: document.getElementById('update-dialog-meta')?.textContent || '',
                h3: notes?.querySelectorAll('h3').length || 0,
                li: notes?.querySelectorAll('li').length || 0,
                strong: notes?.querySelectorAll('strong').length || 0,
                code: notes?.querySelectorAll('code').length || 0,
                scripts: notes?.querySelectorAll('script').length || 0,
                xss: Boolean(window.__xss),
                applyHidden: document.getElementById('update-dialog-apply')?.hidden,
            };
        })())"""))
        assert "v0.2.0" in dialog_info["title"]
        assert "v0.1.1" in dialog_info["meta"] and "2026-12-08" in dialog_info["meta"]
        assert dialog_info["h3"] == 1 and dialog_info["li"] == 2
        assert dialog_info["strong"] == 1 and dialog_info["code"] == 1
        assert dialog_info["scripts"] == 0 and not dialog_info["xss"]
        assert dialog_info["applyHidden"] is False

        # 2. Clicking "忽略此版本" persists skipped_update_version and closes dialog.
        eval_js("document.getElementById('update-dialog-skip').click();")
        assert wait_until(lambda: not bool(eval_js("Boolean(document.getElementById('update-notes-dialog')?.open)")))
        assert wait_until(lambda: window.preferences.current()["skipped_update_version"] == "0.2.0")

        # 3. Subsequent auto check for the skipped version stays quiet.
        eval_js("updateCheckMode = 'auto';")
        window.preferences.updateCompleted.emit(json.dumps(sample_payload, ensure_ascii=False))
        pump(0.25)
        assert not bool(eval_js("Boolean(document.getElementById('update-notes-dialog')?.open)"))

        # 4. Manual check for the same version still opens the release notes dialog.
        eval_js("updateCheckMode = 'manual';")
        window.preferences.updateCompleted.emit(json.dumps(sample_payload, ensure_ascii=False))
        assert wait_until(lambda: bool(eval_js("Boolean(document.getElementById('update-notes-dialog')?.open)")))

        # Ignore just this patch. The next revision must still prompt automatically.
        patch = dict(sample_payload, current_version="0.2.0", update_type="hotfix",
                     update_id="0.2.0.1", latest_revision=1)
        window.preferences.updateCompleted.emit(json.dumps(patch))
        assert wait_until(lambda: eval_js("$('update-dialog-title').textContent") == "发现修复补丁")
        assert eval_js("$('update-dialog-apply').textContent") == "立即修复"
        eval_js("$('update-dialog-skip').click()")
        assert wait_until(lambda: window.preferences.current()["skipped_update_version"] == "0.2.0.1")
        eval_js("updateCheckMode = 'auto'")
        window.preferences.updateCompleted.emit(json.dumps(dict(patch, update_id="0.2.0.2", latest_revision=2)))
        assert wait_until(lambda: bool(eval_js("$('update-notes-dialog').open")))
        assert eval_js("$('update-dialog-badge').textContent") == "补丁 #2"

        # 5. Progress + apply completion updates dialog progress and reveals restart button.
        window.preferences.updateProgress.emit(json.dumps({
            "stage": "downloading", "progress_percent": 65, "message": "正在下载更新包…",
        }, ensure_ascii=False))
        assert wait_until(lambda: eval_js("document.getElementById('update-dialog-progress-percent')?.textContent") == "65%")
        window.preferences.updateCompleted.emit(json.dumps({
            "ok": True, "operation": "apply", "message": "更新完成，请重启生效。",
        }, ensure_ascii=False))
        assert wait_until(lambda: eval_js("document.getElementById('update-dialog-restart')?.hidden") is False)
        assert eval_js("document.getElementById('update-dialog-progress-percent')?.textContent") == "100%"
    finally:
        window.shutdown()
        window.close()
        app.processEvents()


def test_resolve_manifest_falls_back_to_cn_github_mirror_and_never_mirrors_custom_feed(monkeypatch):
    seen = []

    def fake_fetch_json(url, *, timeout=15):
        seen.append(url)
        if url == updater.DEFAULT_MANIFEST_URL:
            raise updater.UpdateError("无法连接更新服务器，请检查网络后重试。")
        return {
            "version": "0.1.4",
            "wheel": {
                "filename": "fireflyccw-0.1.4-py3-none-any.whl",
                "url": "https://github.com/whereareme/FireFlyCCW/releases/download/v0.1.4/fireflyccw-0.1.4-py3-none-any.whl",
                "sha256": "a" * 64,
            },
        }

    monkeypatch.setattr(updater, "_fetch_json", fake_fetch_json)
    manifest = updater.resolve_update_manifest()
    assert manifest["version"] == "0.1.4"
    assert any(url.startswith(mirror) for url in seen for mirror in updater.GITHUB_MIRRORS)

    # Custom feed must NEVER be forwarded to third-party mirrors.
    custom_seen = []

    def fail_custom(url, *, timeout=15):
        custom_seen.append(url)
        raise updater.UpdateError("无法连接更新服务器，请检查网络后重试。")

    monkeypatch.setattr(updater, "_fetch_json", fail_custom)
    with pytest.raises(updater.UpdateError):
        updater.resolve_update_manifest("https://custom.example.com/latest.json")
    assert custom_seen == ["https://custom.example.com/latest.json"]


def test_download_falls_back_on_network_or_bad_mirror_hash_and_reuses_valid_cache(monkeypatch, tmp_path):
    good_bytes = b"verified-wheel-payload"
    good_hash = hashlib.sha256(good_bytes).hexdigest()
    target = tmp_path / "fireflyccw-0.1.4-py3-none-any.whl"
    official_url = "https://github.com/whereareme/FireFlyCCW/releases/download/v0.1.4/fireflyccw-0.1.4-py3-none-any.whl"
    calls = []

    class _FakeResp:
        def __init__(self, payload: bytes, final_url: str):
            self._buf = payload
            self._pos = 0
            self._url = final_url
            self.headers = {"Content-Length": str(len(payload))}

        def geturl(self):
            return self._url

        def read(self, n=-1):
            if self._pos >= len(self._buf):
                return b""
            chunk = self._buf[self._pos : self._pos + n] if n > 0 else self._buf[self._pos :]
            self._pos += len(chunk)
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=15):
        url = request.full_url
        calls.append((url, request.get_header("Range")))
        if url == official_url:
            raise OSError("connection reset")
        if url.startswith(updater.GITHUB_MIRRORS[0]):
            # First mirror returns corrupted/HTML page -> SHA-256 mismatch -> must try next mirror!
            return _FakeResp(b"<html>bad mirror page</html>", url)
        return _FakeResp(good_bytes, url)

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    downloaded = updater._download(official_url, target, timeout=15, stage="downloading", progress=None, sha256=good_hash)
    assert downloaded == target
    assert target.read_bytes() == good_bytes
    download_calls = [url for url, rng in calls if rng is None]
    assert any(not url.startswith(updater.GITHUB_MIRRORS[0]) and url != official_url for url in download_calls)

    # Second call with matching cached file skips network completely.
    calls.clear()
    reused = updater._download(official_url, target, timeout=15, stage="downloading", progress=None, sha256=good_hash)
    assert reused == target
    assert calls == []


def test_resolve_manifest_races_mirrors_without_waiting_for_slow_github(monkeypatch):
    import time

    def fake_fetch_json(url, *, timeout=15):
        if url == updater.DEFAULT_MANIFEST_URL:
            time.sleep(1.5)
            raise updater.UpdateError("无法连接更新服务器，请检查网络后重试。")
        return {
            "version": "0.3.7",
            "wheel": {
                "filename": "fireflyccw-0.3.7-py3-none-any.whl",
                "url": "https://github.com/whereareme/FireFlyCCW/releases/download/v0.3.7/fireflyccw-0.3.7-py3-none-any.whl",
                "sha256": "b" * 64,
            },
        }

    monkeypatch.setattr(updater, "_fetch_json", fake_fetch_json)
    started = time.monotonic()
    manifest = updater.resolve_update_manifest()
    elapsed = time.monotonic() - started
    assert manifest["version"] == "0.3.7"
    assert elapsed < 2.2


def test_resolve_manifest_prefers_newest_version_over_stale_cdn_mirror(monkeypatch):
    import time

    def fake_fetch_json(url, *, timeout=15):
        if url.startswith(updater.GITHUB_MIRRORS[0]):
            return {
                "version": "0.3.6",
                "wheel": {
                    "filename": "fireflyccw-0.3.6-py3-none-any.whl",
                    "url": "https://github.com/whereareme/FireFlyCCW/releases/download/v0.3.6/fireflyccw-0.3.6-py3-none-any.whl",
                    "sha256": "a" * 64,
                },
            }
        if url == updater.DEFAULT_MANIFEST_URL:
            time.sleep(0.15)
            return {
                "version": "0.3.8",
                "wheel": {
                    "filename": "fireflyccw-0.3.8-py3-none-any.whl",
                    "url": "https://github.com/whereareme/FireFlyCCW/releases/download/v0.3.8/fireflyccw-0.3.8-py3-none-any.whl",
                    "sha256": "b" * 64,
                },
            }
        raise updater.UpdateError("mirror unavailable")

    monkeypatch.setattr(updater, "_fetch_json", fake_fetch_json)
    manifest = updater.resolve_update_manifest()
    assert manifest["version"] == "0.3.8"


def test_download_chunked_range_and_speed_progress(monkeypatch, tmp_path):
    payload = (b"FireFlyCCW-0.3.7-wheel-data-" * 100_000)[: 2_500_000]
    expected_hash = hashlib.sha256(payload).hexdigest()
    target = tmp_path / "fireflyccw-0.3.7-py3-none-any.whl"
    official_url = "https://github.com/whereareme/FireFlyCCW/releases/download/v0.3.7/fireflyccw-0.3.7-py3-none-any.whl"
    range_headers = []
    progress_events = []

    class _RangeResp:
        def __init__(self, data: bytes, start: int, end: int, total: int, final_url: str, *, html: bool = False):
            self._buf = data
            self._pos = 0
            self._url = final_url
            self.status = 200 if html else 206
            self.headers = (
                {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(data))}
                if html
                else {
                    "Content-Type": "application/octet-stream",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {start}-{end}/{total}",
                }
            )

        def geturl(self):
            return self._url

        def read(self, n=-1):
            if self._pos >= len(self._buf):
                return b""
            chunk = self._buf[self._pos : self._pos + n] if n > 0 else self._buf[self._pos :]
            self._pos += len(chunk)
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=15):
        url = request.full_url
        if url == official_url:
            raise OSError("direct github blocked")
        if url.startswith(updater.GITHUB_MIRRORS[0]):
            return _RangeResp(b"<html>proxy error</html>", 0, 0, 24, url, html=True)
        rng = request.get_header("Range") or ""
        range_headers.append(rng)
        assert rng.startswith("bytes=")
        start_s, end_s = rng[6:].split("-", 1)
        start = int(start_s)
        end = int(end_s) if end_s else len(payload) - 1
        return _RangeResp(payload[start : end + 1], start, end, len(payload), url)

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(updater, "_PROGRESS_INTERVAL_SECONDS", 0.0)
    downloaded = updater._download(
        official_url,
        target,
        timeout=15,
        stage="downloading",
        progress=lambda st, pct, msg: progress_events.append((st, pct, msg)),
        sha256=expected_hash,
    )
    assert downloaded == target
    assert target.read_bytes() == payload
    chunk_ranges = [hdr for hdr in range_headers if hdr != "bytes=0-0"]
    assert len(chunk_ranges) >= 2
    assert any("MB" in msg and ("/s" in msg or "测速中" in msg) for _, _, msg in progress_events)


def test_download_switches_mirror_on_low_speed_and_resumes_partial(monkeypatch, tmp_path):
    payload = b"0123456789abcdef" * 4096  # 64 KB
    expected_hash = hashlib.sha256(payload).hexdigest()
    target = tmp_path / "fireflyccw-0.3.7-py3-none-any.whl"
    official_url = "https://github.com/whereareme/FireFlyCCW/releases/download/v0.3.7/fireflyccw-0.3.7-py3-none-any.whl"
    seen_ranges = []

    class _PartialResp:
        def __init__(self, data: bytes, status: int, headers: dict, url: str, *, fail_after_first: bool = False):
            self._data = data
            self._pos = 0
            self.status = status
            self.headers = headers
            self._url = url
            self._fail_after_first = fail_after_first

        def geturl(self):
            return self._url

        def read(self, n=-1):
            if self._pos >= len(self._data):
                return b""
            if self._fail_after_first and self._pos > 0:
                raise OSError("slow mirror dropped connection")
            step = 16384 if self._fail_after_first else (n if n > 0 else len(self._data))
            chunk = self._data[self._pos : self._pos + step]
            self._pos += len(chunk)
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        updater,
        "_order_candidates",
        lambda candidates, **_kw: [
            {"url": candidates[0], "ttfb": 0.1, "total": len(payload), "supports_range": True},
            {"url": candidates[1], "ttfb": 0.2, "total": len(payload), "supports_range": True},
        ],
    )

    def fake_urlopen(request, timeout=15):
        rng = request.get_header("Range")
        seen_ranges.append((request.full_url, rng))
        if request.full_url == official_url:
            return _PartialResp(
                payload,
                200,
                {"Content-Length": str(len(payload)), "Accept-Ranges": "bytes"},
                request.full_url,
                fail_after_first=True,
            )
        assert rng == "bytes=16384-"
        rest = payload[16384:]
        return _PartialResp(
            rest,
            206,
            {
                "Content-Length": str(len(rest)),
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes 16384-{len(payload) - 1}/{len(payload)}",
            },
            request.full_url,
        )

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    downloaded = updater._download(official_url, target, timeout=15, stage="downloading", progress=None, sha256=expected_hash)
    assert downloaded == target
    assert target.read_bytes() == payload
    assert seen_ranges[1][1] == "bytes=16384-"


def test_hot_update_skips_unchanged_requirements_download_and_uses_offline_uv_flags(monkeypatch, tmp_path):
    bundle = tmp_path / "portable"
    app_root = bundle / "app"
    bundled_py = app_root / "python"
    bundled_py.mkdir(parents=True)
    (bundled_py / ".fireflyccw-env-stamp").write_text("0.1.2-old\r\n", encoding="ascii")
    (app_root / "pending-wheel.txt").write_text("stale.whl\r\n", encoding="ascii")
    req_bytes = b"pydantic==2.12.0\r\n"
    req_hash = hashlib.sha256(req_bytes).hexdigest()
    (app_root / "requirements.lock.txt").write_bytes(req_bytes)

    wheel_bytes = b"wheel-0.1.4"
    wheel_hash = hashlib.sha256(wheel_bytes).hexdigest()
    wheel_path = tmp_path / "fireflyccw-0.1.4-py3-none-any.whl"
    wheel_path.write_bytes(wheel_bytes)

    fake_uv = app_root / "bin" / "uv.exe"
    fake_uv.parent.mkdir(parents=True)
    fake_uv.write_bytes(b"uv")

    download_urls = []

    def fake_download(url, path, **kwargs):
        download_urls.append(url)
        return wheel_path

    ran_commands = []

    def fake_run(command, *, runner=None, env=None):
        ran_commands.append((command, env))

    monkeypatch.setattr(updater, "deployment_info", lambda **kwargs: {
        "can_hot_update": True, "hot_update_reason": "",
        "app_root": app_root, "bundle_root": bundle, "venv_root": bundle / ".venv",
    })
    monkeypatch.setattr(updater, "_download", fake_download)
    monkeypatch.setattr(updater, "_run", fake_run)

    result = updater.apply_hot_update({
        "version": "0.1.4",
        "wheel": {"filename": wheel_path.name, "url": "https://github.com/whereareme/FireFlyCCW/releases/download/v0.1.4/fireflyccw-0.1.4-py3-none-any.whl", "sha256": wheel_hash},
        "requirements": {"filename": "requirements.lock.txt", "url": "https://github.com/whereareme/FireFlyCCW/releases/download/v0.1.4/requirements.lock.txt", "sha256": req_hash},
    }, data_root=bundle)

    assert result["ok"]
    assert not result.get("deferred")
    # Unchanged local requirements.lock.txt (matching SHA-256) was reused without downloading!
    assert len(download_urls) == 1
    assert download_urls[0].endswith(".whl")
    assert len(ran_commands) == 1
    cmd, env = ran_commands[0]
    assert "--offline" in cmd
    assert "--link-mode=copy" in cmd
    assert "--cache-dir" in cmd
    assert "--reinstall" in cmd
    assert env["UV_PYTHON_DOWNLOADS"] == "never"
    assert not (app_root / "pending-wheel.txt").exists()


def test_hot_update_defers_wheel_install_on_windows_file_lock_and_reports_reason_without_app_root(monkeypatch, tmp_path):
    import subprocess

    bundle = tmp_path / "portable"
    app_root = bundle / "app"
    bundled_py = app_root / "python"
    bundled_py.mkdir(parents=True)
    old_stamp = b"0.1.2-old\r\n"
    (bundled_py / ".fireflyccw-env-stamp").write_bytes(old_stamp)

    wheel_bytes = b"wheel-0.1.4-locked"
    wheel_hash = hashlib.sha256(wheel_bytes).hexdigest()
    wheel_path = tmp_path / "fireflyccw-0.1.4-py3-none-any.whl"
    wheel_path.write_bytes(wheel_bytes)

    monkeypatch.setattr(updater, "_download", lambda *args, **kwargs: wheel_path)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    def fail_locked(command, *, runner=None, env=None):
        detail = "error: failed to remove file " + "folder/" * 55 + "Scripts/fireflyccw.exe: 拒绝访问。 (os error 5)"
        raise subprocess.CalledProcessError(1, command, stderr=detail)

    monkeypatch.setattr(updater, "_run", fail_locked)
    monkeypatch.setattr(updater, "deployment_info", lambda **kwargs: {
        "can_hot_update": True, "hot_update_reason": "",
        "app_root": app_root, "bundle_root": bundle, "venv_root": bundle / ".venv",
    })
    deferred = updater.apply_hot_update({
        "version": "0.1.4",
        "wheel": {"filename": wheel_path.name, "url": "https://example.com/wheel.whl", "sha256": wheel_hash},
    }, data_root=bundle)
    assert deferred["ok"] is True
    assert deferred["deferred"] is True
    assert deferred["restart_required"] is True
    assert (app_root / wheel_path.name).read_bytes() == wheel_bytes
    assert (app_root / "pending-wheel.txt").read_text(encoding="ascii").strip() == wheel_path.name
    # Env stamp must NOT be overwritten yet so runtime-launcher.cmd applies the pending wheel on restart.
    assert (bundled_py / ".fireflyccw-env-stamp").read_bytes() == old_stamp

    # Without app_root, install failure surfaces sanitized stderr detail instead of a blind generic message.
    monkeypatch.setattr(updater, "deployment_info", lambda **kwargs: {
        "can_hot_update": True, "hot_update_reason": "",
        "app_root": None, "bundle_root": None, "venv_root": None,
    })
    with pytest.raises(updater.UpdateError, match=r"退出所有流萤进程.*fireflyccw\.exe.*os error 5"):
        updater.apply_hot_update({
            "version": "0.1.4",
            "wheel": {"filename": wheel_path.name, "url": "https://example.com/wheel.whl", "sha256": wheel_hash},
        }, data_root=tmp_path / "data")
