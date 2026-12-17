import ctypes
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QHideEvent, QShowEvent
from PySide6.QtWidgets import QApplication, QMainWindow

from fireflyccw.conversation import window as ui


class _Window(ui.ConversationWindow):
    """Exercise Qt event handlers without starting Chromium or any workers."""

    def __init__(self):
        QMainWindow.__init__(self)
        self.view = Mock()
        self.page = QObject(self)
        self.page.runJavaScript = Mock()
        self.page.setBackgroundColor = Mock()
        self.page.setWebChannel = Mock()
        self.view.page.return_value = self.page
        self._freeze_timer = Mock()
        self.preferences = Mock()
        self.preferences.current.return_value = {"theme": "dark", "firefly_theme": "classic"}

    def drag_scripts(self):
        return [args[0] for args, _ in self.page.runJavaScript.call_args_list if "window-dragging" in args[0]]


@pytest.fixture
def window():
    app = QApplication.instance() or QApplication([])
    win = _Window()
    yield win
    win.hide()
    win.deleteLater()


ENTER = "document.body && document.body.classList.toggle('window-dragging', true);"
EXIT = "document.body && document.body.classList.toggle('window-dragging', false);"


@pytest.mark.skipif(sys.platform != "win32", reason="requires a Win32 HWND")
def test_native_sizemove_deduplicates_and_keeps_live_resize_enabled(window):
    import ctypes.wintypes

    hwnd = ctypes.wintypes.HWND(int(window.winId()))
    for code in (0x0231, 0x0231, 0x0232, 0x0232):
        ctypes.windll.user32.SendMessageW(hwnd, code, 0, 0)
        assert window._window_dragging is (code == 0x0231)
    assert window.drag_scripts() == [ENTER, EXIT]
    window.view.setUpdatesEnabled.assert_not_called()


def test_deactivation_does_not_interrupt_drag_but_minimize_and_hide_do(window):
    window._set_window_dragging(True)
    window.changeEvent(QEvent(QEvent.Type.WindowDeactivate))
    assert window.drag_scripts() == [ENTER]
    window.hideEvent(QHideEvent())
    window._set_window_dragging(False)
    assert not window._window_dragging
    assert window.drag_scripts() == [ENTER, EXIT]
    window._set_window_dragging(True)
    window.setWindowState(Qt.WindowState.WindowMinimized)
    assert not window._window_dragging
    assert window.drag_scripts() == [ENTER, EXIT, ENTER, EXIT]
    window.view.setUpdatesEnabled.assert_not_called()


def test_shutdown_ends_drag_before_page_teardown(window):
    window.bridge = Mock(_chat_bursts={}, _runs={}, _legacy_worker=None)
    QApplication.instance().aboutToQuit.connect(window.bridge.stop_memory)
    window.channel = window.settings = window.library = Mock()
    window.novel = window.reading = window.memory = Mock()
    window._palette_changed = Mock()

    def assert_drag_finished(_channel=None):
        assert not window._window_dragging
        assert window.drag_scripts() == [ENTER, EXIT]

    window.page.setWebChannel.side_effect = assert_drag_finished
    window._set_window_dragging(True)
    window.shutdown()
    window._set_window_dragging(True)
    assert_drag_finished()
    window.view.setUpdatesEnabled.assert_not_called()


def test_deleted_page_does_not_block_drag_cleanup(window, monkeypatch):
    monkeypatch.setattr(ui, "isValid", lambda page: False)
    window._set_window_dragging(True)
    window.page.runJavaScript.assert_not_called()
    window.view.page.side_effect = RuntimeError("view already deleted")
    window._set_window_dragging(False)
    assert not window._window_dragging


def test_theme_cache_tracks_background_icon_and_realized_titlebar(window, monkeypatch):
    dwm = Mock(return_value=0)
    monkeypatch.setattr(ui, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.delattr(ctypes, "wintypes", raising=False)
    monkeypatch.setattr(ctypes, "windll", Mock(dwmapi=Mock(DwmSetWindowAttribute=dwm)), raising=False)
    monkeypatch.setattr(ui, "QApplication", Mock())
    window.setWindowIcon = Mock()
    window._wake_webengine = Mock()
    window.winId = Mock(return_value=42)
    window.isVisible = Mock(return_value=False)
    prefs = window.preferences.current.return_value
    background = window.page.setBackgroundColor

    window._apply_window_theme(prefs)
    background.assert_called_once_with(QColor("#0b0f17"))
    window.winId.assert_not_called()
    dwm.assert_not_called()
    window.isVisible.return_value = True
    window.showEvent(QShowEvent())
    window.showEvent(QShowEvent())
    assert window.preferences.current.call_count == 2
    dwm.assert_called_once()
    assert dwm.call_args.args[0].value == 42
    window.setWindowIcon.assert_called_once()
    ui.QApplication.instance().setWindowIcon.assert_called_once()
    assert background.call_count == 1

    prefs["theme"] = "light"
    window._apply_window_theme("light")  # themeChanged carries a string
    background.assert_called_with(QColor("#f9f7f2"))
    assert dwm.call_count == 2
    prefs["firefly_theme"] = "spring"
    window._apply_window_theme(prefs)
    background.assert_called_with(QColor("#f6faf4"))
    prefs["custom_bg"] = "#123456"
    window._apply_window_theme(prefs)
    window._apply_window_theme(dict(prefs, custom_accent="#ffffff"))
    background.assert_called_with(QColor("#123456"))
    assert background.call_count == 4
    assert window.setWindowIcon.call_count == dwm.call_count == 2
    window.winId.return_value = 43
    window.showEvent(QShowEvent())
    assert dwm.call_count == 3
    assert background.call_count == 4


@pytest.mark.parametrize("script", ["ambient-effects.js", "avatar-particles.js"])
def test_canvas_script_parses(script):
    subprocess.run(["node", "--check", script], cwd=ui.WEB, check=True)


def test_canvas_drag_resize_dialog_and_populated_chat_lifecycle():
    # Drive the real scripts with a deterministic frame clock. Both clearRect and
    # assigning a canvas dimension erase its contents, even if the size is unchanged.
    subprocess.run(["node", "-e", r"""
        const assert = require("node:assert/strict");
        const frames = new Map(), observers = [], resizes = [];
        let id = 0, empty = true;
        const bodyClasses = new Set();
        const settings = {open: false}, picker = {open: false};
        global.window = global;
        global.Element = class {};
        global.requestAnimationFrame = fn => { frames.set(++id, fn); return id; };
        global.cancelAnimationFrame = key => frames.delete(key);
        function tick(now) {
          const batch = [...frames.values()];
          frames.clear();
          batch.forEach(fn => fn(now));
        }
        global.matchMedia = () => ({matches: false, addEventListener() {}});
        global.addEventListener = (name, fn) => { if (name === "resize") resizes.push(fn); };
        global.ResizeObserver = class { observe() {} };
        global.MutationObserver = class {
          constructor(fn) { this.fn = fn; }
          observe(target, options) {
            observers.push({target, attributes: options.attributeFilter, fn: this.fn});
          }
        };
        function notify(target, name) {
          for (const observer of observers) {
            if (observer.target === target && observer.attributes.includes(name)) observer.fn();
          }
        }
        const main = {clientWidth: 800, clientHeight: 600, addEventListener() {},
                      getBoundingClientRect: () => ({left: 0, top: 0}),
                      classList: {contains: name => name === "empty" && empty, remove() {}}};
        function canvas() {
          const bitmap = {clears: 0, paints: 0, blank: true};
          const ctx = new Proxy({
            clearRect() { bitmap.clears++; bitmap.blank = true; },
            drawImage() { bitmap.paints++; bitmap.blank = false; },
          }, {get: (obj, key) => obj[key] ?? (() => ({addColorStop() {}}))});
          bitmap.getContext = () => ctx;
          return new Proxy(bitmap, {set(obj, key, value) {
            if (key === "width" || key === "height") obj.clears++;
            obj[key] = value;
            return true;
          }});
        }
        const ambient = canvas(), avatar = canvas();
        global.document = {
          body: {dataset: {}, classList: {contains: key => bodyClasses.has(key)}},
          documentElement: {dataset: {}}, addEventListener() {}, createElement: canvas,
          querySelector: selector => selector === "dialog[open]" ? [settings, picker].find(d => d.open) : main,
          querySelectorAll: selector => selector === "dialog" ? [settings, picker] : [],
          getElementById: key => ({"ambient-stage-canvas": ambient, "welcome-particles": avatar,
                                   "settings-dialog": settings})[key],
        };
        require("./ambient-effects.js");
        require("./avatar-particles.js");
        tick(100);
        tick(150);
        assert(ambient.paints && avatar.paints);
        fireflyAvatarParticles.burst();
        const snapshot = () => [ambient.clears, avatar.clears, ambient.paints, avatar.paints];
        const before = snapshot();
        resizes.forEach(fn => fn()); // already queued when the drag begins
        bodyClasses.add("window-dragging");
        notify(document.body, "class");
        assert.equal(frames.size, 0);
        main.clientWidth = 1000;
        global.devicePixelRatio = 1.5;
        resizes.forEach(fn => fn());
        tick(5000);
        assert.deepEqual(snapshot(), before);
        assert.equal(frames.size, 0);
        bodyClasses.delete("window-dragging");
        notify(document.body, "class");
        tick(10000);
        assert.equal(ambient.width, 1500);
        assert.equal(avatar.width, 330);
        assert(ambient.paints > before[2] && avatar.paints > before[3]);
        assert(fireflyAvatarParticles.stats().butterflyBoost > 0.98);
        assert.equal(frames.size, 2);

        const origin = {x: 500, y: 300};
        let now = 10000;
        for (const pause of ["is-resizing-sidebar", "lib-resizing-panel", "model-picker"]) {
          function toggle(on) {
            if (pause === "model-picker") {
              picker.open = on;
              notify(picker, "open");
            } else {
              if (on) bodyClasses.add(pause); else bodyClasses.delete(pause);
              notify(document.body, "class");
            }
          }
          fireflyAmbientEffects.burstFrom(origin);
          const count = fireflyAmbientEffects.stats().bursts;
          toggle(true);
          assert.equal(frames.size, 0, pause);
          const frozen = snapshot();
          fireflyAmbientEffects.burstFrom(origin);
          assert.equal(fireflyAmbientEffects.stats().bursts, count);
          assert.equal(fireflyAmbientEffects.stats().sparks, 0);
          assert.equal(fireflyAmbientEffects.stats().transientButterflies, 0);
          resizes.forEach(fn => fn());
          tick(now += 50);
          assert.deepEqual(snapshot(), frozen);
          toggle(false);
          tick(now += 50);
          assert.equal(frames.size, 2, pause);
        }

        empty = false;
        notify(main, "class");
        function assertIdle() {
          assert.equal(frames.size, 0);
          assert(!fireflyAmbientEffects.isRunning() && !fireflyAvatarParticles.isRunning());
          assert(ambient.blank);
          const idle = snapshot();
          notify(document.body, "class");
          resizes.forEach(fn => fn());
          tick(now += 1000);
          assert.deepEqual(snapshot(), idle);
          assert.equal(frames.size, 0);
        }
        assertIdle();
        const count = fireflyAmbientEffects.stats().bursts;
        const paints = ambient.paints;
        fireflyAmbientEffects.burstFrom(origin);
        assert.equal(fireflyAmbientEffects.stats().bursts, count + 1);
        assert(fireflyAmbientEffects.isRunning() && !fireflyAvatarParticles.isRunning());
        tick(now += 50);
        tick(now += 50);
        assert(ambient.paints > paints);
        for (let i = 0; i < 60; i++) tick(now += 50);
        assert.equal(fireflyAmbientEffects.stats().sparks, 0);
        assert.equal(fireflyAmbientEffects.stats().transientButterflies, 0);
        assertIdle();
    """], cwd=ui.WEB, check=True)
