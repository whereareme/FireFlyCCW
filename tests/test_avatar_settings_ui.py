"""Focused Qt WebEngine coverage for the avatar settings subtabs and drawers."""

from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.window import ConversationWindow
from fireflyccw.smoke import OfflineModel


ROOT = Path(__file__).resolve().parents[1]


class AvatarSettingsWebEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="firefly-avatar-settings-")
        self.root = Path(self.temporary.name)
        self.window = ConversationWindow(
            root=self.root / "data",
            model_factory=lambda mode: OfflineModel(),
            settings_path=self.root / ".env",
            settings_environ={},
        )
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState)"))
        self.js(
            "window.sessionStorage.removeItem('fireflyccw.avatarSettingsTab'); "
            "window.FireflyAvatarSettings.selectTab('display')"
        )
        self.open_avatar()

    def tearDown(self):
        window = getattr(self, "window", None)
        if window is not None:
            window.shutdown()
            window.hide()
            window.close()
            window.deleteLater()
        self.window = None
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.temporary.cleanup()

    def js(self, code):
        box = []
        loop = QEventLoop()
        self.window.view.page().runJavaScript(code, lambda value: (box.append(value), loop.quit()))
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        self.assertTrue(box, "WebEngine JavaScript callback timed out")
        return box[0]

    def until(self, predicate, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            loop = QEventLoop()
            QTimer.singleShot(25, loop.quit)
            loop.exec()
        self.fail("Timed out waiting for WebEngine state")

    def open_avatar(self):
        self.js("openSettings('avatar')")
        self.until(lambda: self.js(
            "document.getElementById('settings-dialog').open && "
            "!document.getElementById('avatar-settings').hidden"
        ))

    def tab_state(self):
        return json.loads(self.js("""JSON.stringify({
            active: window.FireflyAvatarSettings.getActiveTab(),
            tabs: Array.from(document.querySelectorAll('#avatar-settings [data-avatar-tab]')).map(tab => ({
                id: tab.dataset.avatarTab,
                role: tab.getAttribute('role'),
                selected: tab.getAttribute('aria-selected'),
                tabIndex: tab.tabIndex,
            })),
            panes: Array.from(document.querySelectorAll('#avatar-settings [data-avatar-pane]')).map(pane => ({
                id: pane.dataset.avatarPane,
                hidden: pane.hidden,
            })),
        })"""))

    def test_subtabs_default_switching_keyboard_and_persistence(self):
        state = self.tab_state()
        self.assertEqual(state["active"], "display")
        self.assertEqual(
            [(tab["id"], tab["role"], tab["selected"], tab["tabIndex"]) for tab in state["tabs"]],
            [
                ("display", "tab", "true", 0),
                ("overlay", "tab", "false", -1),
                ("companion", "tab", "false", -1),
                ("live-watch", "tab", "false", -1),
            ],
        )
        self.assertEqual(
            {pane["id"]: pane["hidden"] for pane in state["panes"]},
            {"display": False, "overlay": True, "companion": True, "live-watch": True},
        )

        for tab_name in ("overlay", "companion", "live-watch", "display"):
            self.js(f"document.querySelector('[data-avatar-tab=\"{tab_name}\"]').click()")
            self.until(lambda tab_name=tab_name: self.js(
                f"window.FireflyAvatarSettings.getActiveTab() === '{tab_name}' && "
                f"!document.querySelector('[data-avatar-pane=\"{tab_name}\"]').hidden"
            ))
            state = self.tab_state()
            self.assertEqual(state["active"], tab_name)
            self.assertEqual(
                [tab["id"] for tab in state["tabs"] if tab["selected"] == "true"],
                [tab_name],
            )

        self.js("""(() => {
            document.querySelector('[data-avatar-tab="companion"]').click();
            const trigger = document.querySelector('.ff-select[data-select-id="avatar-screen-mode"] .ff-select-trigger');
            trigger.click();
            return Boolean(document.querySelector('.ff-select-menu[data-for-select="avatar-screen-mode"]:not([hidden])'));
        })()""")
        self.assertTrue(self.js(
            "Boolean(document.querySelector('.ff-select-menu[data-for-select=\"avatar-screen-mode\"]:not([hidden])'))"
        ))
        self.js("document.querySelector('[data-avatar-tab=\"overlay\"]').click()")
        self.assertFalse(self.js(
            "Boolean(document.querySelector('.ff-select-menu[data-for-select=\"avatar-screen-mode\"]:not([hidden])'))"
        ))

        self.js("""(() => {
            const tab = document.querySelector('[data-avatar-tab="display"]');
            tab.focus();
            tab.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));
        })()""")
        self.until(lambda: self.js(
            "window.FireflyAvatarSettings.getActiveTab() === 'overlay' && "
            "document.activeElement.dataset.avatarTab === 'overlay'"
        ))
        self.js("""document.activeElement.dispatchEvent(
            new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true})
        )""")
        self.until(lambda: self.js(
            "window.FireflyAvatarSettings.getActiveTab() === 'companion' && "
            "document.activeElement.dataset.avatarTab === 'companion'"
        ))
        self.js("""document.activeElement.dispatchEvent(
            new KeyboardEvent('keydown', {key: 'End', bubbles: true})
        )""")
        self.until(lambda: self.js(
            "window.FireflyAvatarSettings.getActiveTab() === 'live-watch' && "
            "document.activeElement.dataset.avatarTab === 'live-watch'"
        ))
        self.js("""document.activeElement.dispatchEvent(
            new KeyboardEvent('keydown', {key: 'Home', bubbles: true})
        )""")
        self.until(lambda: self.js(
            "window.FireflyAvatarSettings.getActiveTab() === 'display' && "
            "document.activeElement.dataset.avatarTab === 'display'"
        ))
        self.js("""document.activeElement.dispatchEvent(
            new KeyboardEvent('keydown', {key: 'ArrowLeft', bubbles: true})
        )""")
        self.until(lambda: self.js(
            "window.FireflyAvatarSettings.getActiveTab() === 'live-watch' && "
            "document.activeElement.dataset.avatarTab === 'live-watch'"
        ))

        self.js("document.getElementById('settings-dialog').close()")
        self.until(lambda: self.js("!document.getElementById('settings-dialog').open"))
        self.open_avatar()
        self.assertEqual(self.js("window.FireflyAvatarSettings.getActiveTab()"), "live-watch")

    def test_live_summaries_dots_and_state_preservation(self):
        self.js("document.querySelector('[data-avatar-tab=\"overlay\"]').click()")
        self.js("""const toggle = document.getElementById('avatar-overlay-click-through');
            toggle.checked = true;
            toggle.dispatchEvent(new Event('change', {bubbles: true}));
        """)
        self.until(lambda: self.window.preferences.current()["overlay_click_through"] is True)
        self.js("""const opacity = document.getElementById('avatar-overlay-opacity');
            opacity.value = '65';
            opacity.dispatchEvent(new Event('input', {bubbles: true}));""")
        self.assertTrue(self.js("document.getElementById('avatar-subtab-dot-overlay').classList.contains('is-locked')"))
        self.assertIn("65%", self.js("document.getElementById('avatar-subtab-meta-overlay').textContent"))

        self.js("document.querySelector('[data-avatar-tab=\"companion\"]').click()")
        self.js("""const enabled = document.getElementById('avatar-screen-enabled');
            enabled.checked = true;
            enabled.dispatchEvent(new Event('change', {bubbles: true}));
            const mode = document.getElementById('avatar-screen-mode');
            mode.value = 'interval';
            mode.dispatchEvent(new Event('change', {bubbles: true}));""")
        self.assertTrue(self.js("document.getElementById('avatar-subtab-dot-companion').classList.contains('is-active')"))
        self.assertIn("定时", self.js("document.getElementById('avatar-subtab-meta-companion').textContent"))
        self.assertEqual(self.js("document.getElementById('avatar-screen-status-pill').dataset.state"), "active")

        self.js("""const interval = document.getElementById('avatar-screen-interval');
            interval.value = '180';
            interval.dispatchEvent(new Event('input', {bubbles: true}));
            const random = document.getElementById('avatar-screen-random-interval');
            random.checked = true;
            random.dispatchEvent(new Event('change', {bubbles: true}));
            document.getElementById('avatar-screen-interval-min').value = '30';
            document.getElementById('avatar-screen-interval-min').dispatchEvent(new Event('input', {bubbles: true}));
            document.getElementById('avatar-screen-interval-max').value = '90';
            document.getElementById('avatar-screen-interval-max').dispatchEvent(new Event('input', {bubbles: true}));
            document.getElementById('avatar-screen-skip-fullscreen').checked = false;
            document.getElementById('avatar-screen-skip-fullscreen').dispatchEvent(new Event('change', {bubbles: true}));
            const memory = document.getElementById('avatar-screen-memory-mode');
            memory.value = 'replies_only';
            memory.dispatchEvent(new Event('change', {bubbles: true}));""")
        self.assertIn("30", self.js("document.getElementById('avatar-companion-timing-summary').textContent"))
        self.assertIn("90", self.js("document.getElementById('avatar-companion-timing-summary').textContent"))
        self.assertIn("全屏允许", self.js("document.getElementById('avatar-companion-privacy-summary').textContent"))
        self.assertIn("仅记回复", self.js("document.getElementById('avatar-companion-privacy-summary').textContent"))

        self.js("window.FireflyAvatarSettings.syncSummaries(null, {active: true, paused: false, privacy_paused: false})")
        self.assertEqual(self.js("document.getElementById('avatar-subtab-meta-live-watch').textContent"), "陪看中")
        self.assertTrue(self.js("document.getElementById('avatar-subtab-dot-live-watch').classList.contains('is-active')"))
        self.js("""const frames = document.getElementById('avatar-live-watch-max-frames');
            frames.value = '6';
            frames.dispatchEvent(new Event('input', {bubbles: true}));""")
        self.assertIn("6", self.js("document.getElementById('avatar-live-watch-advanced-summary').textContent"))
        self.assertEqual(self.js("document.getElementById('avatar-subtab-meta-live-watch').textContent"), "陪看中")

    def test_computed_styles_switches_drawers_and_themes(self):
        for theme in ("dark", "light"):
            self.js(f"""(() => {{
                const select = document.getElementById('theme-select');
                select.value = '{theme}';
                select.dispatchEvent(new Event('change', {{bubbles: true}}));
            }})()""")
            self.until(lambda theme=theme: self.js(
                f"document.documentElement.dataset.theme === '{theme}'"
            ))
            self.js("""document.querySelector('[data-avatar-tab="display"]').click();
                document.getElementById('avatar-companion-timing-drawer').open = true;
                document.getElementById('avatar-companion-privacy-drawer').open = true;
                document.querySelector('[data-avatar-tab="live-watch"]').click();
                document.getElementById('avatar-live-watch-advanced-drawer').open = true;""")
            switches = self.js("""JSON.stringify(Array.from(
                document.querySelectorAll('#avatar-settings input[role="switch"]')
            ).map(input => {
                const style = getComputedStyle(input);
                return {id: input.id, width: style.width, height: style.height};
            }))""")
            for item in json.loads(switches):
                self.assertEqual(item["width"], "40px", item["id"])
                self.assertEqual(item["height"], "22px", item["id"])

            drawer_data = json.loads(self.js("""JSON.stringify(
                Array.from(document.querySelectorAll('#avatar-settings .avatar-drawer')).map(drawer => {
                    const chevron = drawer.querySelector('.provider-drawer-chevron, .provider-drawer-summary > svg');
                    const row = drawer.querySelector('.provider-drawer-body .preference-row');
                    const rowStyle = getComputedStyle(row);
                    return {
                        id: drawer.id,
                        open: drawer.open,
                        chevronClass: chevron?.className?.baseVal || chevron?.className || '',
                        chevronWidth: chevron?.getBoundingClientRect().width || 0,
                        chevronHeight: chevron?.getBoundingClientRect().height || 0,
                        paddingLeft: rowStyle.paddingLeft,
                        paddingRight: rowStyle.paddingRight,
                    };
                })
            )"""))
            self.assertEqual(len(drawer_data), 3)
            for drawer in drawer_data:
                self.assertTrue(drawer["open"], drawer["id"])
                self.assertIn("provider-drawer-chevron", drawer["chevronClass"], drawer["id"])
                self.assertLessEqual(drawer["chevronWidth"], 20, drawer["id"])
                self.assertLessEqual(drawer["chevronHeight"], 20, drawer["id"])
                self.assertGreaterEqual(float(drawer["paddingLeft"].replace("px", "")), 12, drawer["id"])
                self.assertGreaterEqual(float(drawer["paddingRight"].replace("px", "")), 12, drawer["id"])

            range_data = json.loads(self.js("""JSON.stringify(
                ['avatar-screen-interval', 'avatar-live-watch-max-frames'].map(id => {
                    const style = getComputedStyle(document.getElementById(id));
                    return {id, borderTopWidth: style.borderTopWidth, paddingTop: style.paddingTop};
                })
            )"""))
            for item in range_data:
                self.assertEqual(item["borderTopWidth"], "0px", item["id"])
                self.assertEqual(item["paddingTop"], "0px", item["id"])
            self.assertLessEqual(self.js(
                "document.getElementById('avatar-live-watch-heading').getBoundingClientRect().width"
            ), 1)


if __name__ == "__main__":
    unittest.main()
