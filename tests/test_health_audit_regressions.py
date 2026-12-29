"""Regression tests for v0.4.4.1 memory leak, disk I/O, and stability fixes."""

from __future__ import annotations

import ctypes
from datetime import timedelta
import http.client
from pathlib import Path
import sqlite3
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
import pytest

from fireflyccw.browser import video_audio
from fireflyccw.chibi_life import ChibiLife
from fireflyccw.codex_app_server import _build_codex_system_prompt
from fireflyccw.coding.background import BackgroundProcessManager
from fireflyccw.conversation.store import ConversationStore
from fireflyccw.conversation import thumbnails
from fireflyccw.live2d.server import AssetServer
from fireflyccw.memory.chat_network import ChatMemoryNetwork
from fireflyccw.memory.core import connect_sqlite, parse_iso
from fireflyccw.memory.extraction_events import ensure_extraction_events
from fireflyccw.preferences import PreferencesBridge
from fireflyccw.review.bridge import ReviewBridge
from fireflyccw.review.store import MAX_STORED_FINISHED_RUNS, ReviewStore
from fireflyccw import runtime
from fireflyccw.voice.launcher import GPTSoVITSProcessManager
from fireflyccw.writing.library_store import LiteratureLibraryStore


def _ensure_qt_app():
    if QApplication.instance() is None:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    return QApplication.instance() or QApplication([])


# ---------------------------------------------------------------------------
# 1. ReviewStore BLOB pruning & ReviewBridge cache cleanup
# ---------------------------------------------------------------------------

def test_review_finish_run_prunes_unchanged_blobs_and_caps_old_runs(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "unchanged.py").write_bytes(b"x" * 4096)
    (repo / "changed.py").write_bytes(b"before = 1\n")
    store = ReviewStore(tmp_path / "data", "proj1", files_root=repo, mode="code")

    run_id = store.begin_run("edit")
    (repo / "changed.py").write_bytes(b"before = 2\n")
    payload = store.finish_run(run_id)
    assert [c["path"] for c in payload["changes"]] == ["changed.py"]

    with store.connect() as db:
        unchanged_blob = db.execute(
            "SELECT before_data FROM review_files WHERE run_id=? AND path='unchanged.py'", (run_id,)
        ).fetchone()[0]
        changed_blob = db.execute(
            "SELECT before_data FROM review_files WHERE run_id=? AND path='changed.py'", (run_id,)
        ).fetchone()[0]
    assert unchanged_blob is None
    assert changed_blob == b"before = 1\n"

    restored = store.reject_all_files(run_id)
    assert restored["changes"] == []
    assert (repo / "changed.py").read_bytes() == b"before = 1\n"

    for idx in range(MAX_STORED_FINISHED_RUNS + 4):
        rid = store.begin_run(f"run-{idx}")
        store.finish_run(rid)
    with store.connect() as db:
        count = db.execute("SELECT COUNT(*) FROM review_runs WHERE status='finished'").fetchone()[0]
    assert count == MAX_STORED_FINISHED_RUNS


def test_review_bridge_forget_project_clears_git_diff_cache():
    assert _ensure_qt_app() is not None
    owner = SimpleNamespace(busy_id=None, active_project="p1", publish=Mock())
    parent = QObject()
    bridge = ReviewBridge(owner, parent)
    try:
        bridge._git_diff_cache["p1"] = '{"ok": true, "files": []}'
        bridge.forget_project("p1")
        assert "p1" not in bridge._git_diff_cache
    finally:
        bridge.shutdown()


# ---------------------------------------------------------------------------
# 2. Memory & Library SQLite write-amplification & index fixes
# ---------------------------------------------------------------------------

def test_memory_sqlite_uses_wal_synchronous_normal_and_user_version_fast_path(tmp_path: Path):
    db_path = tmp_path / "test.sqlite"
    conn = connect_sqlite(db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    finally:
        conn.close()

    net1 = ChatMemoryNetwork(tmp_path)
    net1.close()

    traced: list[str] = []
    real_connect = connect_sqlite

    def spy_connect(path):
        db = real_connect(path)
        db.set_trace_callback(traced.append)
        return db

    with patch("fireflyccw.memory.chat_network.connect_sqlite", side_effect=spy_connect):
        net2 = ChatMemoryNetwork(tmp_path)
        net2.close()
    assert not any(sql.strip().upper().startswith(("CREATE ", "UPDATE ", "BEGIN ")) for sql in traced)


def test_chat_network_apply_decay_min_interval_skips_frequent_writes(tmp_path: Path):
    net = ChatMemoryNetwork(tmp_path)
    try:
        node = net.upsert_node(
            node_type="entity",
            label="蛋糕卷",
            summary="流萤喜欢的点心",
            epistemic_type="explicit",
            conversation_id="c1",
            message_id="m1",
            quote_excerpt="蛋糕卷",
            fact_key="pref.food.roll",
        )
        base_ts = parse_iso(node["last_decayed_at"])
        res_5m = net.apply_decay(base_ts + timedelta(minutes=5), min_interval_days=0.25)
        assert res_5m["changed"] == []
        res_12h = net.apply_decay(base_ts + timedelta(hours=12), min_interval_days=0.25)
        assert res_12h["changed"] == [node["id"]]
    finally:
        net.close()


def test_ensure_extraction_events_is_zero_write_noop_when_indexed(tmp_path: Path):
    net = ChatMemoryNetwork(tmp_path)
    try:
        ensure_extraction_events(net.db)
        traced: list[str] = []
        net.db.set_trace_callback(traced.append)
        ensure_extraction_events(net.db)
        net.db.set_trace_callback(None)
        assert not any(sql.strip().upper().startswith(("DELETE ", "CREATE ", "ALTER ")) for sql in traced)
    finally:
        net.close()


def test_library_store_creates_pdf_annotations_item_id_index(tmp_path: Path):
    store = LiteratureLibraryStore(tmp_path)
    try:
        indexes = {
            row[0] for row in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_pdf_annotations_item_id" in indexes
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 3. Win32 GDI, Voice launcher, Browser/Video, Codex, Background processes
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 ctypes check")
def test_win32_gdi_and_foreground_ctypes_have_64bit_restypes():
    from ctypes import wintypes
    from fireflyccw import live_watch, screen_companion

    live_watch._win32()
    assert ctypes.windll.user32.GetDC.restype == wintypes.HDC
    assert ctypes.windll.gdi32.CreateCompatibleDC.restype == wintypes.HDC
    assert ctypes.windll.gdi32.CreateDIBSection.restype == wintypes.HBITMAP
    assert ctypes.windll.gdi32.SelectObject.restype == wintypes.HGDIOBJ

    screen_companion._configure_foreground_win32(ctypes.windll.user32)
    assert ctypes.windll.user32.GetForegroundWindow.restype == wintypes.HWND
    assert ctypes.windll.user32.MonitorFromWindow.restype == wintypes.HMONITOR


def test_voice_launcher_terminates_process_on_startup_timeout(tmp_path: Path):
    mgr = GPTSoVITSProcessManager(log_dir=tmp_path)
    fake_proc = Mock()
    fake_proc.pid = 99999
    fake_proc.poll.return_value = None
    mgr._proc = fake_proc
    mgr._watch_gen = 1
    with patch.object(GPTSoVITSProcessManager, "_terminate_process") as term, \
            patch("fireflyccw.voice.launcher.is_port_open", return_value=False):
        mgr._watch_startup(1, "127.0.0.1", 9880, timeout_seconds=0.0)
    term.assert_called_once_with(fake_proc)
    assert mgr._proc is None
    assert mgr._state == "error"


def test_video_audio_unload_releases_engine():
    video_audio._engine = object()
    video_audio.unload_asr_engine()
    assert video_audio._engine is None


def test_codex_system_prompt_accepts_discovered_skills_without_keyerror():
    skills = [
        {"name": "demo-skill", "description": "desc", "virtual_path": "/skills/demo/SKILL.md", "real_path": "C:/demo/SKILL.md"}
    ]
    prompt = _build_codex_system_prompt(
        "base", mode="chat", workspace_dir=None, allow_workspace_files=False,
        readonly=False, skills=skills, has_subagent_tool=False,
        response_format=None, firefly_tool_names=[],
    )
    assert "/skills/demo/SKILL.md" in prompt


def test_background_process_manager_evicts_finished_tasks_and_clears_on_shutdown(tmp_path: Path):
    mgr = BackgroundProcessManager()
    for i in range(40):
        mgr._tasks[f"bg_{i}"] = SimpleNamespace(
            task_id=f"bg_{i}", command="echo", cwd=str(tmp_path),
            proc=Mock(pid=i, returncode=0), started=float(i), ended=float(i + 1),
            status="completed", exit_code=0, output=bytearray(), truncated=False,
            reader=None, output_lock=threading.Lock(),
        )
    with mgr._lock:
        mgr._evict_finished_unlocked(max_finished=10)
    assert len(mgr._tasks) == 10
    mgr.shutdown_all()
    assert len(mgr._tasks) == 0


# ---------------------------------------------------------------------------
# 4. Preferences, ConversationStore, Thumbnails, Runtime, ChibiLife
# ---------------------------------------------------------------------------

def test_preferences_current_fast_flags_skip_disk_and_registry(tmp_path: Path):
    assert _ensure_qt_app() is not None
    bridge = PreferencesBridge(None, root=tmp_path)
    with patch("fireflyccw.preferences.storage_stats", side_effect=AssertionError("should skip storage_stats")), \
            patch("fireflyccw.preferences.get_autostart_enabled", side_effect=AssertionError("should skip registry")):
        data = bridge.current(include_storage=False, include_autostart=False)
    assert data["theme"] in {"dark", "light"}
    assert data["storage"] == {}


def test_conversation_store_delete_message_removes_attachment_files(tmp_path: Path):
    store = ConversationStore(tmp_path)
    try:
        key = store.create("chat")
        att_dir = store.attachments_root / key
        att_dir.mkdir(parents=True, exist_ok=True)
        att_file = att_dir / "sample.txt"
        att_file.write_text("payload", encoding="utf-8")
        msg_id = store.append(key, "user", "hello")
        with store.db:
            store.db.execute(
                "INSERT INTO attachments(id,conversation_id,message_id,name,stored_name,mime,size) "
                "VALUES ('a1', ?, ?, 'sample.txt', 'sample.txt', 'text/plain', 7)",
                (key, msg_id),
            )
        assert store.delete_message(key, msg_id) is True
        assert not att_file.exists()
        assert store.db.execute("SELECT COUNT(*) FROM attachments WHERE id='a1'").fetchone()[0] == 0
    finally:
        store.close()


def test_thumbnails_caches_are_decoupled_and_opaque_full_uses_jpeg(tmp_path: Path):
    thumbnails.clear_thumbnail_caches()
    img_path = tmp_path / "photo.png"
    img = QImage(400, 300, QImage.Format.Format_RGB32)
    img.fill(QColor(80, 140, 200))
    assert img.save(str(img_path), "PNG")

    thumb = thumbnails.attachment_preview(tmp_path, "photo.png")
    assert thumb.startswith("data:image/png;base64,")
    assert thumbnails._render_image.cache_info().currsize == 0

    full = thumbnails.attachment_full_image(tmp_path, "photo.png", max_edge=2400)
    assert full.startswith("data:image/jpeg;base64,")
    assert thumbnails._render_image.cache_info().currsize == 1
    thumbnails.clear_thumbnail_caches()
    assert thumbnails._thumbnail.cache_info().currsize == 0
    assert thumbnails._render_image.cache_info().currsize == 0


def test_sync_packaged_skill_uses_stat_cache_on_repeat_calls(tmp_path: Path):
    src = tmp_path / "src_skill"
    dst = tmp_path / "dst_skill"
    src.mkdir()
    (src / "SKILL.md").write_text("# skill\n", encoding="utf-8")

    assert runtime._sync_packaged_skill(src, dst) is True
    with patch.object(runtime, "_sha256_file", side_effect=AssertionError("should use stat cache")):
        assert runtime._sync_packaged_skill(src, dst) is True


def test_chibi_life_static_dock_does_not_start_200ms_timer():
    assert _ensure_qt_app() is not None

    class _FakeSettings:
        def value(self, _k, default=None, type=None):
            return type(default) if type is not None and default is not None else default

    class _FakePet(QObject):
        ready = False
        settings = _FakeSettings()
        def pos(self): return QPoint(100, 100)
        def width(self): return 200
        def height(self): return 140
        def screen(self): return None
        def set_mood(self, *_a, **_kw): pass

    owner = _FakePet()
    life = ChibiLife(owner)
    with patch.object(life, "align"):
        life.dock("edge")
    assert not life.timer.isActive()


# ---------------------------------------------------------------------------
# 5. Live2D AssetServer Keep-Alive & ETag + Frontend/JS contracts
# ---------------------------------------------------------------------------

def test_live2d_server_supports_http11_keep_alive_and_static_etag(tmp_path: Path):
    web_root = tmp_path / "web"
    asset_root = tmp_path / "assets"
    web_root.mkdir()
    asset_root.mkdir()
    (web_root / "sample.txt").write_bytes(b"hello-live2d-static")

    server = AssetServer(asset_root=asset_root, web_root=web_root)
    server.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.httpd.server_port, timeout=3)
        try:
            conn.request("GET", "/sample.txt")
            r1 = conn.getresponse()
            body1 = r1.read()
            assert r1.status == 200
            assert body1 == b"hello-live2d-static"
            etag = r1.getheader("ETag")
            assert etag
            assert "public" in (r1.getheader("Cache-Control") or "")

            conn.request("GET", "/sample.txt", headers={"If-None-Match": etag})
            r2 = conn.getresponse()
            assert r2.status == 304
            assert r2.read() == b""

            received = []
            server.set_chibi_frame_handler(lambda *f: received.append(f))
            token = server.chibi_frame_token
            sock_before = conn.sock
            for seq in (1, 2, 3):
                conn.request(
                    "POST",
                    f"/api/chibi/frame?stream={seq}&w=2&h=2&token={token}",
                    body=b"\x01" * 16,
                    headers={"Content-Type": "application/octet-stream"},
                )
                resp = conn.getresponse()
                assert resp.status == 204
                assert resp.read() == b""
            assert conn.sock is sock_before
            assert len(received) == 3
        finally:
            conn.close()
    finally:
        server.close()


def test_frontend_and_electron_leak_contracts():
    root = Path(__file__).resolve().parents[1] / "src" / "fireflyccw"
    video_cjs = (root / "browser" / "video.cjs").read_text(encoding="utf-8")
    assert "app.getPath('userData')" in video_cjs

    portrait_js = (root / "live2d" / "web" / "chibi-portrait.js").read_text(encoding="utf-8")
    assert "surface(1086,696)" in portrait_js
    assert "window.__chibiPortraitKits" in portrait_js

    chibi_js = (root / "live2d" / "web" / "chibi.js").read_text(encoding="utf-8")
    assert "slot.canvas.width=slot.canvas.height=0" in chibi_js

    app_js = (root / "conversation" / "web" / "app.js").read_text(encoding="utf-8")
    assert 'preview.removeAttribute("src")' in app_js
    assert '$("settings-dialog")?.open' in app_js
