"""Qt WebEngine coverage for the code-mode composer controls."""

import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer, Qt
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWidgets import QApplication

import fireflyccw.conversation.window as conversation_window
from fireflyccw.conversation.window import ConversationWindow, LocalPage
from fireflyccw.smoke import OfflineModel


class ConsolePage(LocalPage):
    """Keep JavaScript errors visible to the test class."""

    def __init__(self, parent=None, *, open_external_url=None):
        super().__init__(parent, open_external_url=open_external_url)
        self.console_errors = []

    def javaScriptConsoleMessage(self, level, message, line_number, source_id):
        error_level = getattr(QWebEnginePage.JavaScriptConsoleMessageLevel, "ErrorMessage", QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel)
        if level == error_level:
            self.console_errors.append((message, line_number, source_id))
        super().javaScriptConsoleMessage(level, message, line_number, source_id)


class CodeWebEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temporary = TemporaryDirectory(
            prefix="firefly-code-ui-",
            ignore_cleanup_errors=True,
        )
        self.root = Path(self.temporary.name)
        self.repository = self.root / "repository"
        self.repository.mkdir()
        (self.repository / "app.py").write_text("print('test')\n", encoding="utf-8")
        (self.repository / "README.md").write_text("# test\n", encoding="utf-8")

        original_page = conversation_window.LocalPage
        conversation_window.LocalPage = ConsolePage
        try:
            self.window = ConversationWindow(
                root=self.root / "data",
                model_factory=lambda mode: OfflineModel(),
                settings_path=self.root / ".env",
                settings_environ={},
            )
        finally:
            conversation_window.LocalPage = original_page

        self.page = self.window.view.page()
        project = self.window.bridge.store.create_project(
            name="测试代码仓库",
            workspace_path=self.repository,
            mode="code",
        )
        self.window.bridge.active_projects["code"] = project["id"]
        self.window.bridge.switchMode("code")
        self.window.bridge.newConversation()
        self.window.show()
        self.until(lambda: self.js("Boolean(window.fireflyUIState && document.body.dataset.appMode === 'code')"))

    def tearDown(self):
        errors = list(getattr(self.page, "console_errors", []))
        self.window.review.timer.stop()
        self.window.shutdown()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        for _ in range(20):
            try:
                self.temporary.cleanup()
                break
            except PermissionError:
                self.app.processEvents()
                time.sleep(0.05)
        self.assertFalse(errors, f"JavaScript console errors: {errors}")

    def js(self, code):
        box = []
        loop = QEventLoop()
        self.window.view.page().runJavaScript(code, lambda value: (box.append(value), loop.quit()))
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        self.assertTrue(box, "WebEngine JavaScript callback timed out")
        return box[0]

    def until(self, predicate, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            loop = QEventLoop()
            QTimer.singleShot(25, loop.quit)
            loop.exec()
        self.fail("Timed out waiting for WebEngine state")

    def switch_mode(self, mode):
        self.window.bridge.switchMode(mode)
        self.until(lambda: self.js("document.body.dataset.appMode") == mode)

    def test_background_run_banner_for_other_conversation(self):
        other = self.window.bridge.store.create(
            "code", title="后台会话", project_id=self.window.bridge.active_projects["code"],
        )
        current = self.window.bridge.active["code"]
        self.js(f"""(() => {{
            const next = {{...window.fireflyUIState,
                active: {current!r}, busy: {other!r},
                conversations: [...window.fireflyUIState.conversations, {{id: {other!r}, title: "后台会话", mode: "code"}}],
                pending_approval: {{conversation_id: {other!r}, command: "echo test"}}
            }};
            window.FireflyCode.syncState(next);
        }})()""")
        self.assertFalse(self.js("$('background-run-banner').hidden"))
        self.assertIn("后台会话", self.js("$('background-run-banner').textContent"))
        self.assertTrue(self.js("Boolean($('background-run-banner').querySelector('[data-bg-action=\"jump\"]'))"))
        self.assertTrue(self.js("Boolean($('background-run-banner').querySelector('[data-bg-action=\"stop\"]'))"))
        self.js("$('background-run-banner').querySelector('[data-bg-action=\"jump\"]').click()")
        self.until(lambda: self.window.bridge.active["code"] == other)
        self.js(f"""window.FireflyCode.syncState({{
            mode: "code", active: {current!r}, busy: {other!r}, compacting: false,
            conversations: [{{id: {other!r}, title: "后台会话", mode: "code"}}],
            pending_approval: {{conversation_id: {other!r}, command: "echo test"}}
        }})""")
        self.assertEqual(self.js("""(() => {
            const banner = $('background-run-banner');
            banner.querySelector('[data-bg-action="stop"]').click();
            return banner.querySelector('[data-bg-action="stop"]').textContent;
        })()"""), "正在停止…")
        self.js(f"""window.FireflyCode.syncState({{
            mode: "code", active: {other!r}, busy: {other!r}, compacting: false,
            conversations: [{{id: {other!r}, title: "后台会话", mode: "code"}}],
            pending_approval: null
        }})""")
        self.assertTrue(self.js("$('background-run-banner').hidden"))

    def open_context(self):
        self.js("if ($('code-context-popover').hidden) $('code-context-trigger').click()")
        self.until(lambda: self.js("!$('code-context-popover').hidden"))

    def close_popovers(self):
        self.js("document.body.click()")
        self.until(lambda: self.js("$('code-context-popover').hidden && $('code-permission-popover').hidden"))

    def _record_code_changes(self):
        project = self.window.bridge.active_projects["code"]
        store = self.window.review.store(project)
        run_id = store.begin_run("编程请求")
        (self.repository / "app.py").write_text(
            "print('test')\n\n\ndef added_function():\n    return 'changed'\n",
            encoding="utf-8",
        )
        (self.repository / "helper.py").write_text(
            "def helper():\n    return True\n",
            encoding="utf-8",
        )
        store.finish_run(run_id)
        self.window.review.selected_runs[project] = run_id
        self.window.review.changed.emit()
        self.until(lambda: self.js("Boolean($('review-open') && !$('review-open').hidden)"))
        return run_id

    def test_mode_visibility_and_unified_context_trigger(self):
        for mode in ("chat", "writing"):
            self.switch_mode(mode)
            self.assertNotEqual(self.js("getComputedStyle($('attach')).display"), "none")

        self.switch_mode("code")
        self.assertEqual(self.js("getComputedStyle($('attach')).display"), "none")
        self.assertTrue(self.js("Boolean($('code-context-trigger'))"))
        self.assertFalse(self.js("Boolean($('code-submode-trigger'))"))

        self.js("$('code-context-trigger').click()")
        self.until(lambda: self.js("!$('code-context-popover').hidden"))
        self.js("$('code-context-trigger').click()")
        self.until(lambda: self.js("$('code-context-popover').hidden"))
        self.js("$('code-context-trigger').querySelector('svg, span').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        self.until(lambda: self.js("!$('code-context-popover').hidden"))
        self.js("$('code-context-trigger').querySelector('svg, span').dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        self.until(lambda: self.js("$('code-context-popover').hidden"))

    def test_context_upload_search_quick_actions_modes_and_commands(self):
        attachment = self.root / "outside.txt"
        attachment.write_text("external context\n", encoding="utf-8")
        self.window.bridge.file_picker = lambda: [str(attachment)]

        self.open_context()
        self.assertTrue(self.js("Boolean(document.querySelector('[data-context-action=\"repo\"]'))"))
        self.js("document.querySelector('[data-context-action=\"repo\"]').click()")
        self.until(lambda: self.js("!$('code-context-picker').hidden"))
        self.assertTrue(self.js("Boolean($('code-context-search') && $('code-context-results'))"))

        self.js("$('code-context-search').value = 'app.py'; $('code-context-search').dispatchEvent(new Event('input', {bubbles: true}))")
        self.until(lambda: self.js("Array.from($('code-context-results').querySelectorAll('button')).some(button => button.textContent.includes('app.py'))"))
        self.js("Array.from($('code-context-results').querySelectorAll('button')).find(button => button.textContent.includes('app.py')).click()")
        self.until(lambda: self.js("$('code-context-chips').textContent.includes('app.py')"))

        self.open_context()
        self.js("$('code-context-upload').click()")
        self.until(lambda: bool(self.window.bridge.store.attachments(self.window.bridge.active["code"])))
        self.assertEqual(len(self.window.bridge.store.attachments(self.window.bridge.active["code"])), 1)

        self.open_context()
        self.js("document.querySelector('[data-context-action=\"repo\"]').click()")
        self.until(lambda: self.js("!$('code-context-picker').hidden"))
        self.js("$('code-context-picker-back').click()")
        self.until(lambda: self.js("$('code-context-picker').hidden"))

        self.open_context()
        self.js("document.querySelector('[data-context-quick=\"git_diff\"]').click()")
        self.until(lambda: self.js("$('code-context-chips').textContent.includes('git:diff')"))
        self.open_context()
        self.js("document.querySelector('[data-context-quick=\"terminal\"]').click()")
        self.until(lambda: self.js("$('code-context-chips').textContent.includes('terminal')"))

        self.open_context()
        for mode, label in (("plan", "规划"), ("debug", "排错"), ("review", "审查")):
            self.js(f"document.querySelector('[data-code-mode=\"{mode}\"]').click()")
            self.until(lambda mode=mode: self.window.bridge.code_mode == mode)
            self.assertFalse(self.js("$('code-active-mode-badge').hidden"))
            self.assertIn(label, self.js("$('code-active-mode-label').textContent"))
            if mode != "review":
                self.open_context()
        self.js("$('code-active-mode-clear').click()")
        self.until(lambda: self.window.bridge.code_mode == "implement")
        self.assertTrue(self.js("$('code-active-mode-badge').hidden"))

        self.open_context()
        self.assertEqual(
            self.js("""[
                '[data-context-command="/test"]',
                '[data-context-command="/fix"]',
                '[data-context-command="/compact"]'
            ].filter(selector => Boolean(document.querySelector(selector))).length"""),
            3,
        )
        initial_search = self.js("$('code-web-search').checked")
        self.js("$('code-web-search').checked = !$('code-web-search').checked; $('code-web-search').dispatchEvent(new Event('change', {bubbles: true}))")
        self.until(lambda: self.window.bridge.code_web_search is not initial_search)

    def test_code_completion_selection_and_plan_submission(self):
        def type_text(value):
            self.js(f"""$('input').focus(); $('input').value = {value!r};
                $('input').dispatchEvent(new Event('input', {{bubbles: true}}))""")

        def press(key):
            self.js(f"""$('input').dispatchEvent(new KeyboardEvent('keydown',
                {{key: {key!r}, bubbles: true, cancelable: true}}))""")

        type_text("检查@app")
        self.until(lambda: self.js("Boolean($('code-mention-results').querySelector('button'))"))
        self.js("$('code-mention-results').querySelector('button').click()")
        self.until(lambda: self.js("$('input').value === '检查@app.py ' && $('code-mention-popover').hidden"))
        type_text("检查@app.py @")
        self.until(lambda: self.js("$('code-mention-results').querySelectorAll('button').length >= 3"))
        press("ArrowUp")
        self.assertTrue(self.js("document.activeElement === $('input')"))
        press("Tab")
        self.until(lambda: self.js("$('input').value.endsWith('@README.md ')"))
        self.assertEqual(self.js("$('code-context-chips').childElementCount"), 2)
        type_text("/")
        press("ArrowDown")
        press("Enter")
        self.assertEqual(self.js("$('input').value"), "/review ")
        type_text("/unknown")
        self.assertTrue(self.js("$('code-slash-popover').hidden"))
        type_text("/plan")
        press("Enter")
        self.until(lambda: self.js("window.fireflyUIState.code_mode === 'plan' && !$('input').value"))
        self.assertEqual(self.js("submitted.size"), 0)
        self.assertEqual(self.js("$('code-context-chips').childElementCount"), 2)

    def test_permission_trigger_click_targets_mutual_exclusion_and_modes(self):
        self.assertTrue(self.js("Boolean($('code-permission-trigger'))"))

        targets = (
            "$('code-permission-trigger')",
            "$('code-permission-label')",
            "$('code-permission-trigger').querySelector('svg')",
        )
        for target in targets:
            self.close_popovers()
            self.js(f"{target}.dispatchEvent(new MouseEvent('click', {{bubbles: true, cancelable: true}}))")
            self.until(lambda: self.js("!$('code-permission-popover').hidden"))
            self.assertFalse(self.js("$('code-permission-popover').hidden"))
            self.js(f"{target}.dispatchEvent(new MouseEvent('click', {{bubbles: true, cancelable: true}}))")
            self.until(lambda: self.js("$('code-permission-popover').hidden"))

        self.close_popovers()
        target_id = self.js("""(() => {
            const rect = $('code-permission-trigger').getBoundingClientRect();
            const target = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
            target.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
            return target.id;
        })()""")
        self.until(lambda: self.js("!$('code-permission-popover').hidden"))
        self.assertEqual(target_id, "code-permission-trigger")
        self.js("$('code-permission-trigger').click()")
        self.until(lambda: self.js("$('code-permission-popover').hidden"))

        self.open_context()
        self.js("$('code-permission-trigger').click()")
        self.until(lambda: self.js("!$('code-permission-popover').hidden && $('code-context-popover').hidden"))
        self.js("$('code-context-trigger').click()")
        self.until(lambda: self.js("!$('code-context-popover').hidden && $('code-permission-popover').hidden"))
        self.close_popovers()

        self.js("$('code-permission-trigger').click()")
        self.until(lambda: self.js("!$('code-permission-popover').hidden"))
        self.js("document.querySelector('[data-permission-mode=\"turbo\"]').click()")
        self.until(lambda: self.window.bridge.payload()["code_permission_mode"] == "turbo")
        self.assertEqual(self.js("$('code-permission-label').textContent"), "Turbo")
        self.js("$('code-permission-trigger').click()")
        self.until(lambda: self.js("!$('code-permission-popover').hidden"))
        self.js("document.querySelector('[data-permission-mode=\"request_review\"]').click()")
        self.until(lambda: self.window.bridge.payload()["code_permission_mode"] == "request_review")
        self.assertEqual(self.js("$('code-permission-label').textContent"), "审批模式")

        self.js("$('code-context-trigger').click()")
        self.js("document.body.click()")
        self.until(lambda: self.js("$('code-context-popover').hidden && $('code-permission-popover').hidden"))

    def test_live_code_task_review_editor_and_history(self):
        from threading import Event
        from tests.test_thinking_window import StreamingModel

        gate = Event()
        bridge = self.window.bridge
        bridge.model_factory = lambda _: StreamingModel(answer_gate=gate)
        bridge.addCodeContextRef("file", "app.py", "app.py")
        try:
            bridge.send("列出任务并写入一个文件")
            self.until(lambda: self.js("!$('code-task').hidden && !$('code-task-review').hidden"))
            self.js("$('code-task-toggle').click()")
            self.assertIn("任务 0/1", self.js("$('code-task-count').textContent"))
            self.assertIn("thinking-test.txt", self.js("$('code-task-files').textContent"))
            self.assertEqual(self.js("document.querySelector('.message-code-refs .code-context-chip').dataset.inclusion"), "included")
            self.js("$('code-task-files').querySelector('button').click()")
            self.until(lambda: self.js("$('review-title').textContent === 'thinking-test.txt' && Boolean(document.querySelector('.review-card-edit'))"))
            self.js("document.querySelector('.review-card-edit').click()")
            self.until(lambda: self.js("!$('project-editor').hidden && $('editor-text').value.includes('PRIVATE-FILE')"))
        finally:
            gate.set()
        self.until(lambda: bridge.worker is None and self.js("$('code-task').hidden"))
        saved = bridge.store.messages(bridge.active["code"])[-1]
        self.assertEqual(saved["thinking"]["todos"][0]["status"], "in_progress")
        self.assertEqual(saved["review"]["files"][0]["path"], "thinking-test.txt")

    def test_code_review_defaults_to_docked_sidebar_with_changes_and_tab_switching(self):
        run_id = self._record_code_changes()
        self.window.resize(1360, 860)
        self.js("$('review-open').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked'"))
        self.assertFalse(self.js("document.body.classList.contains('reviewing')"))
        self.assertTrue(self.js("!$('writing-right-sidebar').hidden && !$('writing-sidebar-resizer').hidden && !$('code-review-panel').hidden"))
        self.assertTrue(self.js("$('review-workspace').parentElement === $('code-review-panel') && $('review-workspace').dataset.presentation === 'docked'"))
        self.assertGreater(self.js("document.querySelector('.chat-column').getBoundingClientRect().width"), 200)
        self.assertTrue(350 <= self.js("$('writing-right-sidebar').getBoundingClientRect().width") <= 390)
        self.assertTrue(self.js("!$('review-expand').hidden && $('review-dock').hidden && $('review-back').hidden"))
        self.assertTrue(self.js("$('review-issues').textContent.includes('app.py') && $('review-issues').textContent.includes('helper.py')"))
        self.assertTrue(self.js("$('review-source').querySelectorAll('.review-hunk').length > 0"))
        self.js("Array.from($('review-issues').querySelectorAll('*')).find(node => node.textContent.trim() === 'helper.py')?.click()")
        self.until(lambda: self.js("$('review-title').textContent === 'helper.py'"))

        self.js("$('explorer-toggle').click()")
        self.until(lambda: self.js("!$('workspace-explorer').hidden && $('code-review-panel').hidden && window.reviewUI.getPresentation() === 'closed'"))
        self.js("$('code-terminal-toggle').click()")
        self.until(lambda: self.js("!$('code-terminal-panel').hidden"))
        self.js("$('review-open').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked'"))
        self.js("$('writing-pane-close').click()")
        self.until(lambda: self.js("$('writing-right-sidebar').hidden"))
        self.js("$('writing-pane-toggle').click()")
        self.until(lambda: self.js("!$('writing-right-sidebar').hidden && window.reviewUI.getPresentation() === 'docked'"))
        self.assertTrue(self.js("!$('code-review-panel').hidden && $('review-workspace').dataset.presentation === 'docked'"))

        self.js("$('writing-pane-close').click()")
        self.js(f"window.reviewUI.openAt('{run_id}', 'app.py')")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked' && $('review-title').textContent === 'app.py'"))

    def test_code_review_expand_fullscreen_collapse_dock_and_writing_mode_regression(self):
        self._record_code_changes()
        self.js("$('review-open').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked'"))
        self.js("Array.from($('review-issues').querySelectorAll('*')).find(node => node.textContent.trim() === 'helper.py')?.click()")
        self.until(lambda: self.js("$('review-title').textContent === 'helper.py'"))
        self.js("$('review-split').click()")
        self.js("$('review-expand').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'fullscreen'"))
        self.assertTrue(self.js("document.body.classList.contains('reviewing')"))
        self.assertTrue(self.js("$('review-workspace').parentElement.tagName === 'MAIN' && $('review-workspace').dataset.presentation === 'fullscreen'"))
        self.assertTrue(self.js("!$('review-dock').hidden && !$('review-back').hidden && $('review-expand').hidden"))
        self.assertEqual(self.js("getComputedStyle($('writing-sidebar-resizer')).display"), "none")
        self.assertEqual(self.js("$('review-title').textContent"), "helper.py")
        self.assertEqual(self.js("$('review-split').getAttribute('aria-pressed')"), "true")

        self.js("$('review-dock').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked'"))
        self.assertFalse(self.js("document.body.classList.contains('reviewing')"))
        self.assertTrue(self.js("$('review-workspace').parentElement === $('code-review-panel') && !$('review-expand').hidden && $('review-dock').hidden"))
        self.assertEqual(self.js("$('review-title').textContent"), "helper.py")
        self.assertEqual(self.js("$('review-split').getAttribute('aria-pressed')"), "true")

        self.js("$('review-expand').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'fullscreen'"))
        self.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked'"))
        self.js("$('review-expand').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'fullscreen'"))
        self.js("$('review-back').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'closed' && !document.body.classList.contains('reviewing')"))

        writing_root = self.root / "writing-repository"
        writing_root.mkdir()
        writing = self.window.bridge.store.create_project(
            name="测试写作项目", workspace_path=writing_root, mode="writing")
        self.window.bridge.active_projects["writing"] = writing["id"]
        self.switch_mode("writing")
        self.js("$('writing-pane-toggle').click()")
        self.until(lambda: self.js("!$('writing-right-sidebar').hidden"))
        self.js("$('review-open').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'fullscreen'"))
        self.assertTrue(self.js("document.body.classList.contains('reviewing')"))
        self.assertTrue(self.js("$('review-expand').hidden && $('review-dock').hidden && !$('review-back').hidden"))
        self.js("$('review-back').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'closed' && !document.body.classList.contains('reviewing')"))

    def test_right_sidebar_resizer_drag_keyboard_persistence_and_wide_layout(self):
        self.window.resize(1360, 860)
        self.js("localStorage.removeItem('fireflyccw.rightSidebarWidth'); window.FireflyWritingPane.resetWidth()")
        self._record_code_changes()
        self.js("$('review-open').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked'"))
        self.assertLessEqual(abs(self.js("$('writing-right-sidebar').getBoundingClientRect().width") - 372), 4)
        self.assertEqual(self.js("getComputedStyle($('review-workspace')).display"), "flex")

        self.js("""(() => {
            const r = $('writing-sidebar-resizer'), w = document.querySelector('.workspace-body').getBoundingClientRect();
            r.dispatchEvent(new PointerEvent('pointerdown', {button: 0, pointerId: 1, clientX: w.right - 372, bubbles: true}));
            window.dispatchEvent(new PointerEvent('pointermove', {pointerId: 1, clientX: w.right - 720, bubbles: true}));
            window.dispatchEvent(new PointerEvent('pointerup', {pointerId: 1, bubbles: true}));
        })()""")
        self.until(lambda: self.js("$('writing-right-sidebar').getBoundingClientRect().width >= 700"))
        self.assertTrue(700 <= self.js("$('writing-right-sidebar').getBoundingClientRect().width") <= 720)
        self.assertEqual(self.js("Number(localStorage.getItem('fireflyccw.rightSidebarWidth'))"), self.js("Number($('writing-sidebar-resizer').getAttribute('aria-valuenow'))"))
        self.assertEqual(self.js("getComputedStyle($('review-workspace')).display"), "grid")

        self.js("""(() => {
            const r = $('writing-sidebar-resizer'), w = document.querySelector('.workspace-body').getBoundingClientRect();
            r.dispatchEvent(new PointerEvent('pointerdown', {button: 0, pointerId: 2, clientX: w.right - 720, bubbles: true}));
            window.dispatchEvent(new PointerEvent('pointermove', {pointerId: 2, clientX: w.right - 100, bubbles: true}));
            window.dispatchEvent(new PointerEvent('pointerup', {pointerId: 2, bubbles: true}));
        })()""")
        self.until(lambda: self.js("$('writing-right-sidebar').getBoundingClientRect().width === 300"))
        self.js("$('writing-sidebar-resizer').dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', bubbles: true}))")
        self.until(lambda: self.js("$('writing-right-sidebar').getBoundingClientRect().width === 324"))
        self.js("$('writing-sidebar-resizer').dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}))")
        self.until(lambda: self.js("$('writing-right-sidebar').getBoundingClientRect().width === 300"))
        self.js("$('writing-sidebar-resizer').dispatchEvent(new KeyboardEvent('keydown', {key: 'Home', bubbles: true}))")
        self.until(lambda: self.js("$('writing-right-sidebar').getBoundingClientRect().width === 372"))

        self.js("""(() => {
            const r = $('writing-sidebar-resizer'), w = document.querySelector('.workspace-body').getBoundingClientRect();
            r.dispatchEvent(new PointerEvent('pointerdown', {button: 0, pointerId: 3, clientX: w.right - 372, bubbles: true}));
            window.dispatchEvent(new PointerEvent('pointermove', {pointerId: 3, clientX: w.right - 520, bubbles: true}));
            window.dispatchEvent(new PointerEvent('pointerup', {pointerId: 3, bubbles: true}));
            r.dispatchEvent(new MouseEvent('dblclick', {bubbles: true}));
        })()""")
        self.until(lambda: self.js("$('writing-right-sidebar').getBoundingClientRect().width === 372"))
        self.assertEqual(self.js("localStorage.getItem('fireflyccw.rightSidebarWidth')"), "372")

    def test_antigravity_review_file_cards_inline_comments_and_empty_git_fallback(self):
        import shutil
        import subprocess

        # 1. Empty state has clean Chinese copy (no garbled '???') and hides dead docked toolbar
        self.js("$('review-open').click()")
        self.until(lambda: self.js("window.reviewUI.getPresentation() === 'docked'"))
        self.assertNotIn("???", self.js("$('review-workspace').textContent"))
        self.assertNotIn("???", self.js("$('review-open').title || ''"))
        self.assertTrue(self.js("Boolean($('review-source').querySelector('.review-empty-state'))"))
        self.assertTrue(self.js("$('review-toolbar').hidden"))
        self.assertTrue(self.js("$('review-footer-bar').hidden"))

        # 2. Populated multi-file Antigravity collapsible cards + expand/collapse all
        self._record_code_changes()
        self.until(lambda: self.js("$('review-source').querySelectorAll('.review-file-card').length === 2"))
        self.assertFalse(self.js("$('review-footer-bar').hidden"))
        self.js("$('review-toggle-all').click()")
        self.until(lambda: self.js("$('review-source').querySelectorAll('.review-file-card.is-collapsed').length === 2"))
        self.js("$('review-toggle-all').click()")
        self.until(lambda: self.js("$('review-source').querySelectorAll('.review-file-card.is-collapsed').length === 0"))

        # 3. Inline review comment composer -> save card -> submit feedback to chat
        self.js("document.querySelector('.review-hunk-comment-btn').click()")
        self.until(lambda: self.js("Boolean(document.querySelector('.review-comment-input'))"))
        self.js("""(() => {
            const input = document.querySelector('.review-comment-input');
            input.value = '请补充边界检查';
            document.querySelector('.review-comment-save').click();
        })()""")
        self.until(lambda: self.js("document.querySelectorAll('.review-comment-card').length === 1"))
        self.assertFalse(self.js("$('review-submit-comments').hidden"))
        self.assertIn("1", self.js("$('review-submit-comments').textContent"))
        bridge = self.window.bridge
        key = bridge.active["code"]
        bridge.store.add_attachment_bytes(key, "draft.txt", b"draft")
        bridge.addCodeContextRef("file", "app.py", "app.py")
        self.js("$('input').value = '下一轮草稿'; $('input').dispatchEvent(new Event('input'))")
        self.js("$('review-submit-comments').click()")
        self.until(lambda: self.js("window.reviewUI.getComments().length === 0"))
        self.until(lambda: self.window.bridge.worker is None and any(
            "请补充边界检查" in msg["content"]
            for msg in self.window.bridge.store.messages(self.window.bridge.active["code"])
        ))
        self.assertEqual(self.js("$('input').value"), "下一轮草稿")
        self.assertIsNone(bridge.store.attachments(key)[0]["message_id"])
        self.assertEqual(bridge.payload()["code_context_refs"][0]["path"], "app.py")
        self.assertNotIn("下一轮草稿", bridge.store.messages(key)[0]["content"])

        # 4. Auto-fallback to Git working tree when latest run has 0 changes
        if shutil.which("git"):
            git = shutil.which("git")
            subprocess.run([git, "-C", str(self.repository), "init"], check=True, capture_output=True)
            subprocess.run([git, "-C", str(self.repository), "add", "."], check=True, capture_output=True)
            subprocess.run(
                [git, "-C", str(self.repository), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-m", "init"],
                check=True, capture_output=True,
            )
            (self.repository / "app.py").write_text("print('git-dirty')\n", encoding="utf-8")
            project = self.window.bridge.active_projects["code"]
            store = self.window.review.store(project)
            empty_run = store.begin_run("编程请求")
            store.finish_run(empty_run)
            self.window.review.selected_runs[project] = empty_run
            self.js("window.reviewUI.close({resetSource: true})")
            self.until(lambda: self.js("window.reviewUI.getPresentation() === 'closed'"))
            self.js("$('review-open').click()")
            self.until(lambda: self.js("document.querySelector('[data-review-source=\"git\"]').getAttribute('aria-pressed') === 'true'"))
            self.assertTrue(self.js("$('review-source').textContent.includes('git-dirty')"))


if __name__ == "__main__":
    unittest.main()
