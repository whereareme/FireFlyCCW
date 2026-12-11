from __future__ import annotations

import ctypes
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from fireflyccw import live_watch as lw


def image(color: QColor, size: tuple[int, int] = (160, 90)) -> QImage:
    result = QImage(*size, QImage.Format.Format_RGB32)
    result.fill(color)
    return result


def jpeg(color: QColor, size: tuple[int, int] = (160, 90)) -> bytes:
    return lw._encode_jpeg(image(color, size), 80)


def frame(
    at: float,
    *,
    change: float = 0.0,
    tile: float = 0.0,
    switched: bool = False,
    data: bytes = b"x",
    title: str = "Editor",
    process: str = "Code.exe",
) -> lw.BufferedFrame:
    return lw.BufferedFrame(
        at,
        f"{at:.0f}",
        data,
        bytes([0]) * 256,
        title,
        process,
        change,
        tile,
        switched,
        True,
    )


class LiveWatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_fingerprint_and_localized_grid_diff(self):
        base = image(QColor("black"), (160, 90))
        same = lw.compute_grid_fingerprint(base)
        self.assertEqual(len(same), 256)
        self.assertEqual(same, lw.compute_grid_fingerprint(base))
        changed = base.copy()
        for y in range(8, 25):
            for x in range(8, 45):
                changed.setPixelColor(x, y, QColor("red"))
        diff = lw.diff_fingerprints(same, lw.compute_grid_fingerprint(changed))
        self.assertGreater(diff.max_tile_diff, diff.global_diff)
        self.assertGreater(diff.score, 0.10)
        self.assertGreater(diff.changed_tiles, 0)
        self.assertEqual(lw.diff_fingerprints(b"", same), lw.FrameDiff(1.0, 1.0, 16, 1.0))

    def test_ring_buffer_retention_and_summaries(self):
        buf = lw.VisualRingBuffer(max_frames=3, window_seconds=20, max_bytes=5)
        self.assertTrue(buf.push(frame(0, data=b"123")))
        self.assertFalse(buf.push(frame(1, data=b"123")))
        self.assertTrue(buf.push(frame(2, change=0.2, data=b"12")))
        self.assertTrue(buf.push(frame(3, switched=True, data=b"123456")))
        self.assertEqual(buf.frame_count(), 1)
        self.assertEqual(buf.total_bytes(), 6)
        buf.push(frame(4, change=0.2, data=b"1"))
        buf.push(frame(5, change=0.2, data=b"1"))
        self.assertLessEqual(buf.frame_count(), 3)
        buf.push(frame(30, change=0.2, data=b"1"))
        self.assertEqual([item.captured_at for item in buf.frames()], [30])
        self.assertEqual(buf.recent_motion_summary(30)["peak_change"], 0.2)
        buf.clear()
        self.assertEqual(buf.frame_count(), 0)
        self.assertEqual(buf.total_bytes(), 0)

    def test_ring_buffer_keyframes_are_chronological_and_salient(self):
        buf = lw.VisualRingBuffer(max_frames=20, window_seconds=100)
        for at, score in enumerate((0.01, 0.2, 0.03, 0.9, 0.04, 0.5, 0.01)):
            buf.push(frame(float(at), change=score, data=b"1"), min_diff=0.0)
        selected = buf.select_keyframes(4)
        self.assertEqual([item.captured_at for item in selected], sorted(item.captured_at for item in selected))
        self.assertEqual(selected[0].captured_at, 0)
        self.assertEqual(selected[-1].captured_at, 6)
        self.assertIn(3, [item.captured_at for item in selected])

    def test_storyboard_dimensions_and_corrupt_frames(self):
        items = [frame(float(i), data=jpeg(QColor(20 + i * 20, 30, 40))) for i in range(6)]
        for count, expected in ((1, (160, 90)), (2, (1600, 482)), (4, (1600, 964)), (6, (2400, 964))):
            result = lw.compose_storyboard_jpeg(items[:count], now=10, cell_width=800)
            decoded = QImage()
            self.assertTrue(decoded.loadFromData(result, "JPEG"))
            if count == 1:
                self.assertEqual((decoded.width(), decoded.height()), expected)
            else:
                self.assertEqual((decoded.width(), decoded.height()), expected)
        result = lw.compose_storyboard_jpeg([items[0], frame(8, data=b"bad"), items[1]], now=10)
        self.assertTrue(QImage().loadFromData(result, "JPEG"))
        self.assertEqual(lw.compose_storyboard_jpeg([], now=10), b"")

    def test_storyline_dedup_caps_purges_and_budget(self):
        tracker = lw.StorylineTracker(max_entries=3, max_age_seconds=10)
        self.assertTrue(tracker.append(event_summary="  first   event ", now=0, process_name="Code.exe"))
        self.assertFalse(tracker.append(event_summary="first event", now=1))
        tracker.append(event_summary="second", now=2)
        tracker.append(event_summary="third", now=3)
        tracker.append(event_summary="fourth", now=4)
        self.assertEqual([e.event_summary for e in tracker.entries(4)], ["second", "third", "fourth"])
        tracker.append(event_summary="old", now=20)
        self.assertEqual([e.event_summary for e in tracker.entries(20)], ["old"])
        tracker.append(event_summary="password page", now=21, window_title="Password Vault")
        self.assertEqual(len(tracker.entries(21)), 2)
        tracker.purge_sensitive()
        self.assertEqual([e.event_summary for e in tracker.entries(21)], ["old"])
        for i in range(10):
            tracker.append(event_summary=f"event {i}", now=30 + i, process_name="Code.exe")
        timeline = tracker.format_timeline(max_entries=8, max_chars=45, now=39)
        self.assertLessEqual(len(timeline), 45)
        self.assertIn("event 9", timeline)

    def test_trigger_policy_priorities_and_gates(self):
        policy = lw.LiveWatchTriggerPolicy()
        buf = lw.VisualRingBuffer(window_seconds=100)
        buf.push(frame(0, change=0.2), min_diff=0.0)
        cut = lw.FrameDiff(0.2, 0.0, 0, 0.2)
        self.assertFalse(policy.evaluate(
            pace="normal", now=10, last_reaction_at=0, buffer=buf, latest_diff=cut,
            window_switched=False, user_idle_seconds=400,
        ).should_trigger)
        self.assertFalse(policy.evaluate(
            pace="normal", now=10, last_reaction_at=1, buffer=buf, latest_diff=cut,
            window_switched=False, user_idle_seconds=0,
        ).should_trigger)
        decision = policy.evaluate(
            pace="normal", now=20, last_reaction_at=1, buffer=buf, latest_diff=cut,
            window_switched=True, user_idle_seconds=0,
        )
        self.assertEqual(decision.reason, "window_switch")
        decision = policy.evaluate(
            pace="normal", now=20, last_reaction_at=1, buffer=buf, latest_diff=cut,
            window_switched=False, user_idle_seconds=0,
        )
        self.assertEqual(decision.reason, "scene_cut")
        localized = lw.FrameDiff(0.03, 0.3, 1, 0.195)
        decision = policy.evaluate(
            pace="normal", now=20, last_reaction_at=1, buffer=buf, latest_diff=localized,
            window_switched=False, user_idle_seconds=0,
        )
        self.assertEqual(decision.reason, "scene_cut")

    def test_trigger_activity_settled_and_heartbeat_not_frozen(self):
        policy = lw.LiveWatchTriggerPolicy()
        settled = lw.VisualRingBuffer(window_seconds=100)
        settled.push(frame(10, change=0.15), min_diff=0.0)
        settled.push(frame(12, change=0.01), min_diff=0.0)
        settled.push(frame(14, change=0.01), min_diff=0.0)
        decision = policy.evaluate(
            pace="normal", now=15, last_reaction_at=0, buffer=settled,
            latest_diff=lw.FrameDiff(0.01, 0.01, 0, 0.01),
            window_switched=False, user_idle_seconds=0,
        )
        self.assertEqual(decision.reason, "activity_settled")
        heartbeat = lw.VisualRingBuffer(window_seconds=100)
        heartbeat.push(frame(2, change=0.04), min_diff=0.0)
        heartbeat.push(frame(5, change=0.0), min_diff=0.0)
        decision = policy.evaluate(
            pace="normal", now=40, last_reaction_at=1, buffer=heartbeat,
            latest_diff=lw.FrameDiff(0.01, 0.01, 0, 0.01),
            window_switched=False, user_idle_seconds=0,
        )
        self.assertEqual(decision.reason, "heartbeat")
        frozen = lw.VisualRingBuffer(window_seconds=100)
        frozen.push(frame(0, change=0.0), min_diff=0.0)
        frozen.push(frame(5, change=0.0), min_diff=0.0)
        decision = policy.evaluate(
            pace="normal", now=40, last_reaction_at=1, buffer=frozen,
            latest_diff=lw.FrameDiff(0.0, 0.0, 0, 0.0),
            window_switched=False, user_idle_seconds=0,
        )
        self.assertFalse(decision.should_trigger)

    def test_non_windows_and_candidate_dict(self):
        candidate = lw.WindowCandidate(5, "A very long title " * 5, "Code.exe")
        self.assertIn("display_label", candidate.to_dict())
        with patch.object(lw.sys, "platform", "linux"):
            self.assertEqual(lw.list_watchable_windows(), [])
            self.assertIsNone(lw.get_window_info(5))
            self.assertTrue(lw.capture_window_image(5).isNull())

    def test_window_picker_filters_sensitive_windows(self):
        candidate = lw.WindowCandidate(1, "Editor", "Code.exe", (0, 0, 500, 400))
        password = lw.WindowCandidate(2, "Password Vault", "vault.exe", (0, 0, 500, 400))
        user32 = SimpleNamespace(
            EnumWindows=lambda cb, arg: (cb(1, arg), cb(2, arg)),
            GetForegroundWindow=lambda: 1,
            GetWindowLongW=lambda hwnd, index: 0,
            GetClassNameW=lambda hwnd, buf, length: 0,
        )
        dwmapi = SimpleNamespace(DwmGetWindowAttribute=lambda *args: 0)
        with patch.object(lw.sys, "platform", "win32"), patch.object(
            lw.ctypes, "windll", SimpleNamespace(user32=user32, kernel32=object(), dwmapi=dwmapi)
        ), patch.object(lw, "get_window_info", side_effect=[candidate, password]):
            result = lw.list_watchable_windows()
        self.assertEqual([item.hwnd for item in result], [1])

    def test_capture_never_grabs_non_foreground_window(self):
        candidate = lw.WindowCandidate(9, "Other", "other.exe", (0, 0, 100, 100))
        user32 = SimpleNamespace(
            GetForegroundWindow=lambda: 10,
        )
        with patch.object(lw.sys, "platform", "win32"), patch.object(
            lw.ctypes, "windll", SimpleNamespace(user32=user32, kernel32=object(), dwmapi=object())
        ), patch.object(lw, "get_window_info", return_value=candidate):
            screen = SimpleNamespace(grabWindow=lambda _wid: (_ for _ in ()).throw(AssertionError("desktop grabbed")))
            self.assertTrue(lw.capture_window_image(9, screen).isNull())

    def test_capture_uses_print_window_before_foreground_fallback(self):
        candidate = lw.WindowCandidate(9, "Other", "other.exe", (0, 0, 100, 80))
        raw = ctypes.create_string_buffer(bytes([255, 0, 0, 255]) * (100 * 80))
        calls = []

        def create_dib(_dc, _info, _usage, bits, _section, _offset):
            bits._obj.value = ctypes.addressof(raw)
            return 3

        user32 = SimpleNamespace(
            GetDC=lambda _hwnd: 1,
            PrintWindow=lambda _hwnd, _dc, flag: calls.append(flag) or 1,
            ReleaseDC=lambda *_args: 1,
            GetForegroundWindow=lambda: 10,
        )
        gdi32 = SimpleNamespace(
            CreateCompatibleDC=lambda _dc: 2,
            CreateDIBSection=create_dib,
            SelectObject=lambda *_args: 4,
            DeleteObject=lambda *_args: 1,
            DeleteDC=lambda *_args: 1,
        )
        with patch.object(lw.sys, "platform", "win32"), patch.object(
            lw.ctypes, "windll",
            SimpleNamespace(user32=user32, kernel32=object(), dwmapi=object(), gdi32=gdi32),
        ), patch.object(lw, "get_window_info", return_value=candidate):
            result = lw.capture_window_image(9)
        self.assertFalse(result.isNull())
        self.assertEqual(calls, [2])

    def test_crop_screen_to_rect_high_dpi_no_double_scaling(self):
        # 150% DPI display: logical geometry 1920x1080, physical grab 2880x1620.
        img = QImage(2880, 1620, QImage.Format.Format_RGB32)
        img.fill(QColor(20, 30, 40))
        for y in range(200, 1000):
            for x in range(1000, 2200):
                img.setPixelColor(x, y, QColor(200, 50, 80))

        class _FakeGeo:
            def x(self): return 0
            def y(self): return 0
            def width(self): return 1920
            def height(self): return 1080

        fake_screen = SimpleNamespace(
            geometry=lambda: _FakeGeo(),
            grabWindow=lambda _wid: SimpleNamespace(toImage=lambda: img),
        )
        # Win32 physical window rect inside the 2880x1620 physical screen
        cropped = lw._crop_screen_to_rect(fake_screen, (1000, 200, 2200, 1000))
        self.assertEqual((cropped.width(), cropped.height()), (1200, 800))
        self.assertEqual(cropped.pixelColor(600, 400), QColor(200, 50, 80))

        # Multi-monitor physical rect mapped via monitor_rect
        cropped_mon = lw._crop_screen_to_rect(
            fake_screen, (2920, 200, 4120, 1000), monitor_rect=(1920, 0, 4800, 1620)
        )
        self.assertEqual((cropped_mon.width(), cropped_mon.height()), (1200, 800))
        self.assertEqual(cropped_mon.pixelColor(600, 400), QColor(200, 50, 80))

    def test_is_black_frame_handles_dark_games_and_corner_overlay(self):
        solid_black = QImage(160, 90, QImage.Format.Format_RGB32)
        solid_black.fill(QColor(0, 0, 0))
        self.assertTrue(lw.is_black_frame(solid_black))

        # Single corner pixel (e.g. tiny FPS counter) on otherwise solid-black capture still counts as black
        solid_black.setPixelColor(0, 0, QColor(255, 255, 255))
        self.assertTrue(lw.is_black_frame(solid_black))

        # Genuine dark game scene (e.g., Elden Ring / Hollow Knight night) is NOT black
        dark_game = QImage(160, 90, QImage.Format.Format_RGB32)
        dark_game.fill(QColor(18, 20, 28))
        self.assertFalse(lw.is_black_frame(dark_game))

    def test_trigger_initial_watch_waits_for_second_frame_then_triggers(self):
        policy = lw.LiveWatchTriggerPolicy()
        buf = lw.VisualRingBuffer(window_seconds=60)
        buf.push(frame(10.0, change=0.0), min_diff=0.0)
        # First cold frame alone should NOT prematurely trigger scene_cut
        first_only = policy.evaluate(
            pace="normal", now=10.0, last_reaction_at=0.0, buffer=buf,
            latest_diff=lw.FrameDiff(1.0, 1.0, 16, 1.0),
            window_switched=False, user_idle_seconds=0.0,
        )
        self.assertFalse(first_only.should_trigger)

        # Second frame after >= 3s triggers initial_watch even with small visual change
        buf.push(frame(13.5, change=0.005), min_diff=0.0)
        initial = policy.evaluate(
            pace="normal", now=13.5, last_reaction_at=0.0, buffer=buf,
            latest_diff=lw.FrameDiff(0.005, 0.01, 0, 0.005),
            window_switched=False, user_idle_seconds=0.0,
        )
        self.assertTrue(initial.should_trigger)
        self.assertEqual(initial.reason, "initial_watch")
        self.assertEqual(initial.reason_label, "刚开启一起看")


if __name__ == "__main__":
    unittest.main()
