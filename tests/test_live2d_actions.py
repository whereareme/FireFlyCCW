import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QWidget

from fireflyccw.desktop import ACTION_ITEMS, MOOD_ITEMS, FireflyDesktopMenu
from fireflyccw.live2d.model import MUTED_MOTION_SOUNDS, VALID_MOODS, Live2DModule, infer_chat_mood
from fireflyccw.live2d.server import AssetServer


ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "src/fireflyccw/live2d/web/renderer.js"
ASSETS = ROOT / "src/fireflyccw/live2d/assets/live2d"


class FakeOwner(QWidget):
    def __init__(self):
        super().__init__()
        self.current_mood = "idle"
        self.ready = True
        self.always_on_top = True
        self.picked = []
        self.conversation_requested = type("Signal", (), {"emit": lambda *_: None})()

    def set_mood(self, mood):
        self.current_mood = mood
        self.picked.append(mood)

    def scale(self, _factor):
        pass

    def set_always_on_top(self, enabled):
        self.always_on_top = enabled

    def reset_position(self):
        pass

    def restart(self):
        pass


class Live2DActionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_model_config_contains_all_usable_motions_and_expressions(self):
        config = Live2DModule(ASSETS).client_config()
        self.assertTrue(config["enabled"])
        self.assertEqual(config["modelName"], "FileReferences_Moc_0")

        expected = {
            "idle": ("expression00.exp3", "表情组", "回正"),
            "thinking": ("expression6.exp3", "表情组", "疑问（按键）"),
            "cat": ("expression2.exp3", "其他组#2", "猫耳（点击）"),
            "sunglasses": ("expression1.exp3", "其他组#3", "墨镜（点击）"),
            "happy": ("expression10.exp3", "表情组", "嘻嘻（按键）"),
            "sad": ("expression3.exp3", "表情组", "难受（按键）"),
            "angry": ("expression5.exp3", "表情组", "生气（按键）"),
            "disdain": ("expression4.exp3", "表情组", "鄙夷（按键）"),
            "cry": ("expression7.exp3", "表情组", "哭泣（按键）"),
            "sweat": ("expression8.exp3", "表情组", "流汗（按键）"),
            "blank": ("expression9.exp3", "表情组", "呆愣（按键）"),
            "ignite": ("expression00.exp3", "表情组", "点燃星海（点击）"),
            "smile": ("expression00.exp3", "Tick2", "笑一笑（待机）"),
            "watch": ("expression00.exp3", "Tick2", "一起看（待机）"),
            "cute": ("expression00.exp3", "Tick2", "很可爱（待机）"),
        }
        self.assertEqual(set(expected), set(VALID_MOODS))
        self.assertTrue(set(name for name, *_ in expected.values()) <= set(config["expressionNames"]))
        for _mood, (_expression, group, motion) in expected.items():
            self.assertIn(motion, config["motionGroups"][group])
            if group == "Tick2" or motion == "点燃星海（点击）":
                self.assertGreater(config["motionDurations"][f"{group}:{motion}"], 0)
        self.assertEqual(MUTED_MOTION_SOUNDS, {"表情组:点燃星海（点击）"})

    def test_renderer_syntax_and_tap_duration_guards(self):
        subprocess.run(["node", "--check", str(RENDERER)], check=True, capture_output=True, text=True)
        source = RENDERER.read_text(encoding="utf-8")
        self.assertIn("PIXI.live2d.config.sound = false", source)
        self.assertIn("state.availableMoods = Object.keys(moods)", source)
        self.assertIn("state.lastTapHit = null", source)
        self.assertIn("model.hitTest(x, y)", source)
        self.assertIn("model.getBounds()", source)
        self.assertIn("config.motionDurations", source)
        self.assertIn("Math.ceil(durationSec * 1000) + 500", source)
        self.assertNotIn("使一颗心免于哀伤（点击）", source)
        self.assertNotIn("setTimeout(() => window.fireAgentLive2D.setMood(\"idle\"), 7000)", source)

        script = f"""
import fs from "node:fs";
import vm from "node:vm";
const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const status = {{}};
const stage = {{clientWidth: 100, clientHeight: 100}};
const canvas = {{}};
let hits = [];
const motionCalls = [];
const model = {{
  scale: {{set() {{}}}},
  internalModel: {{
    coreModel: {{setParameterValueById() {{}}}},
    on() {{}},
  }},
  getLocalBounds: () => ({{x: 0, y: 0, width: 100, height: 100}}),
  getBounds: () => ({{x: 0, y: 0, width: 100, height: 100}}),
  expression: () => true,
  motion: (group, index) => motionCalls.push([group, index]),
  hitTest: () => hits,
  focus() {{}},
}};
const config = {{
  enabled: true,
  modelUrl: "model.json",
  modelName: "test",
  motionGroups: {{
    "表情组": ["回正", "点燃星海（点击）", "嘻嘻（按键）"],
    "其他组#2": ["回正", "猫耳（点击）"],
    "其他组#3": ["回正", "墨镜（点击）"],
    Tick2: ["笑一笑（待机）", "一起看（待机）", "很可爱（待机）"],
  }},
  motionDurations: {{
    "表情组:点燃星海（点击）": 2.5,
    "表情组:嘻嘻（按键）": 1.6,
    "Tick2:笑一笑（待机）": 10.3,
    "Tick2:一起看（待机）": 70.3,
    "Tick2:很可爱（待机）": 10.3,
  }},
  motionSounds: {{}},
}};
const PIXI = {{
  live2d: {{
    config: {{}},
    Live2DModel: {{from: async () => model}},
  }},
  Application: function() {{
    return {{
      renderer: {{gl: {{}}}},
      stage: {{addChild() {{}}}},
      ticker: {{maxFPS: 0, add() {{}}}},
    }};
  }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};
const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout, clearTimeout, setInterval: () => 0,
  ResizeObserver: class {{observe() {{}}}},
  fetch: async () => ({{ok: true, json: async () => config}}),
  document: {{querySelector(selector) {{
    if (selector === "#stage") return stage;
    if (selector === "#status") return status;
    return canvas;
  }}}},
}};
vm.runInNewContext(source, context);
await new Promise(resolve => setTimeout(resolve, 10));
if (!window.fireAgentLive2DState.ready) throw new Error("model did not become ready");
if (PIXI.live2d.config.sound !== false) throw new Error("motion audio is enabled");
if (window.fireAgentLive2DState.availableMoods.length !== 15) throw new Error("mood count");
hits = ["左侧后发"];
if (window.fireAgentLive2D.tap(50, 50) !== "ignite") throw new Error("ignite tap");
hits = ["蛋糕"];
if (window.fireAgentLive2D.tap(50, 50) !== "happy") throw new Error("cake tap");
hits = [];
if (window.fireAgentLive2D.tap(150, 150) !== "") throw new Error("padding tap");
if (!motionCalls.some(([group]) => group === "表情组")) throw new Error("motion was not played");
process.exit(0);
"""
        subprocess.run(
            ["node", "--input-type=module", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )

    def test_renderer_lifecycle_disposes_and_pauses(self):
        failure_script = """
import fs from "node:fs";
import vm from "node:vm";
const source = fs.readFileSync(__RENDERER__, "utf8");
const app = {ticker: {stop() { this.stopped = true; }}, stop() { this.stopped = true; },
  destroy() { this.destroyed = true; }, stage: {addChild() {}}};
const document = {querySelector() { return {textContent: ""}; }, addEventListener() {}};
const window = {addEventListener() {}, Live2DCubismCore: {}, PIXI: {
  live2d: {config: {}, Live2DModel: {from: async () => { throw new Error("load failed"); }}},
  Application: function() { return app; },
}};
const context = {window, document, PIXI: window.PIXI, console, Promise,
  setTimeout: () => 1, clearTimeout() {}, setInterval: () => 2, clearInterval() {},
  fetch: async () => ({ok: true, json: async () => ({enabled: true, modelUrl: "model.json"})})};
vm.runInNewContext(source, context);
await new Promise(resolve => setTimeout(resolve, 0));
if (!app.destroyed || !app.stopped) throw new Error("load failure did not dispose");
""".replace("__RENDERER__", json.dumps(str(RENDERER)))
        subprocess.run(
            ["node", "--input-type=module", "-e", failure_script],
            check=True,
            capture_output=True,
            text=True,
        )
        script = f"""
import fs from "node:fs";
import vm from "node:vm";
const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const listeners = {{}};
const app = {{
  renderer: {{gl: {{}}}}, stage: {{addChild() {{}}}},
  ticker: {{add() {{}}, stop() {{ this.stopped = (this.stopped || 0) + 1; }},
            start() {{ this.started = (this.started || 0) + 1; }} }},
  stop() {{ this.stops = (this.stops || 0) + 1; }},
  destroy() {{ this.destroyed = (this.destroyed || 0) + 1; }},
}};
const model = {{
  scale: {{set() {{}}}}, x: 0, y: 0,
  internalModel: {{coreModel: {{setParameterValueById() {{}}}}, on() {{}}}},
  getLocalBounds: () => ({{x: 0, y: 0, width: 100, height: 100}}),
  expression: async () => true, motion: async () => {{}},
  destroy() {{ this.destroyed = (this.destroyed || 0) + 1; }},
  focus() {{}},
}};
const config = {{enabled: true, modelUrl: "model.json", modelName: "test",
  motionGroups: {{"表情组": ["回正"]}}, motionDurations: {{}}, motionSounds: {{}}}};
const stage = {{clientWidth: 100, clientHeight: 100}};
const status = {{textContent: ""}};
const document = {{
  hidden: false,
  addEventListener(name, fn) {{ listeners[name] = fn; }},
  querySelector(selector) {{ return selector === "#stage" ? stage : selector === "#status" ? status : {{}}; }},
}};
const window = {{
  addEventListener(name, fn) {{ listeners[name] = fn; }},
}};
const PIXI = {{
  live2d: {{config: {{}}, Live2DModel: {{from: async () => model}}}},
  Application: function() {{ return app; }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};
const context = {{
  window, document, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => 2, clearInterval() {{}},
  ResizeObserver: class {{observe() {{}} disconnect() {{}}}},
  fetch: async () => ({{ok: true, json: async () => config}}),
}};
vm.runInNewContext(source, context);
await new Promise(resolve => setTimeout(resolve, 0));
if (!window.fireAgentLive2DState.ready) throw new Error("model did not become ready");
document.hidden = true; listeners.visibilitychange();
if (!app.ticker.stopped || !app.stops) throw new Error("visibility did not pause");
document.hidden = false; listeners.visibilitychange();
if (!app.ticker.started || app.stops !== 1) throw new Error("visibility did not resume");
listeners.pagehide();
if (!app.destroyed) throw new Error("pagehide did not dispose");
"""
        subprocess.run(
            ["node", "--input-type=module", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )

    def test_chat_mood_priority_and_fallback(self):
        cases = {
            "ignite": "我们要点燃星海，绝不放弃。",
            "cry": "我忍不住落泪了。",
            "sad": "别难过，我知道你很孤独。",
            "angry": "这也太过分了，真生气。",
            "disdain": "无语，别再敷衍了。",
            "sweat": "等一下，咳咳，有点尴尬。",
            "blank": "居然会这样，真的吗？",
            "watch": "今晚一起看星空吧。",
            "cute": "火萤真的很可爱，喜欢你。",
            "smile": "晚安，慢慢来，放心休息。",
        }
        for mood, text in cases.items():
            with self.subTest(mood=mood):
                self.assertEqual(infer_chat_mood("", text), mood)
        self.assertEqual(infer_chat_mood("", "ok"), "happy")
        self.assertEqual(infer_chat_mood("", "hello"), "happy")
        self.assertEqual(infer_chat_mood("", "点燃星海", error=True), "idle")
        self.assertTrue(all(infer_chat_mood("", text) in VALID_MOODS for text in cases.values()))

    def test_chat_mood_expanded_cues_and_assistant_priority(self):
        expanded_cases = {
            "cat": (
                "猫耳戴上啦，喵~",
                "这只小猫一直在蹭蹭你。",
                "Look at these cat ears, meow!",
            ),
            "sunglasses": (
                "墨镜戴上，低调耍帅一下。",
                "这波操作也太酷毙了吧！",
                "Put on the sunglasses, so cool.",
            ),
            "sweat": (
                "这个报错让我头疼，代码又卡住了。",
                "今天加班好累，差点崩溃了。",
                "哎呀，我忘了带钥匙。",
                "Hit a nasty bug and crashed again.",
            ),
            "thinking": (
                "我来帮你分析一下这个方案的思路。",
                "先排查一下原理，现在还不太确定。",
                "Let me think and compare the two approaches.",
            ),
            "smile": (
                "好的，没问题，随时叫我就行。",
                "明白啦，谢谢你，今天也要加油。",
                "你好呀，先喝口水休息一下。",
            ),
            "happy": (
                "哈哈，太好了，终于全部搞定啦！",
                "恭喜你顺利通关，真厉害！",
                "Awesome, we solved it!",
            ),
        }
        for mood, samples in expanded_cases.items():
            for sample in samples:
                with self.subTest(mood=mood, sample=sample):
                    self.assertEqual(infer_chat_mood("", sample), mood)

        # Assistant mood takes priority over conflicting cues in user_text.
        self.assertEqual(
            infer_chat_mood("这个 bug 让我好崩溃", "哈哈太好了，终于修好搞定了！"),
            "happy",
        )
        self.assertEqual(
            infer_chat_mood("今天好难过", "别担心，我在呢，慢慢来。"),
            "smile",
        )
        self.assertEqual(
            infer_chat_mood("怎么又报错了", "墨镜戴上，是不是帅呆了！"),
            "sunglasses",
        )

        # When assistant_text has no mood cue, fall back to user_text.
        self.assertEqual(infer_chat_mood("给我看看猫耳", "你看这样怎么样？"), "cat")
        self.assertEqual(infer_chat_mood("这里报错卡住了", "我记下了。"), "sweat")

        # Word-boundary and substring false-positive guards.
        for neutral in ("category list", "encrypt payload", "ambassador", "累计结果", "难忘的回忆", "最终答复：文件已写入。"):
            with self.subTest(neutral=neutral):
                self.assertEqual(infer_chat_mood("开始", neutral), "happy")

    def test_invalid_or_incomplete_live2d_models_disable_cleanly(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            corrupt = root / "corrupt"
            corrupt.mkdir()
            (corrupt / "model.model3.json").write_text("{", encoding="utf-8")
            missing_moc = root / "missing-moc"
            missing_moc.mkdir()
            (missing_moc / "model.model3.json").write_text(json.dumps({
                "FileReferences": {"Textures": ["texture.png"]},
            }), encoding="utf-8")
            (missing_moc / "texture.png").write_bytes(b"texture")
            missing_texture = root / "missing-texture"
            missing_texture.mkdir()
            (missing_texture / "model.model3.json").write_text(json.dumps({
                "FileReferences": {"Moc": "model.moc3"},
            }), encoding="utf-8")
            (missing_texture / "model.moc3").write_bytes(b"moc")
            for case in (corrupt, missing_moc, missing_texture):
                self.assertFalse(Live2DModule(case).client_config()["enabled"])
            unreadable = root / "unreadable"
            unreadable.mkdir()
            (unreadable / "model.model3.json").write_text("{}", encoding="utf-8")
            with patch("pathlib.Path.read_text", side_effect=OSError("unreadable")):
                self.assertFalse(Live2DModule(unreadable).client_config()["enabled"])

    def test_asset_server_rejects_untrusted_hosts_and_missing_assets_degrade(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            server = AssetServer(root / "custom-assets", root / "web")
            server.start()
            self.addCleanup(server.close)

            def request(path="/api/live2d/config", headers=None):
                request = Request(server.url.replace("/live2d.html", path), headers=headers or {})
                return urlopen(request, timeout=3)

            for host in ("127.0.0.1", f"127.0.0.1:{server.httpd.server_port}",
                         "localhost", f"localhost:{server.httpd.server_port}",
                         "[::1]", f"[::1]:{server.httpd.server_port}"):
                with request(headers={"Host": host}) as response:
                    payload = json.loads(response.read())
                    self.assertFalse(payload["enabled"])
            for host in ("example.com", "127.0.0.1:not-port",
                         f"127.0.0.1:{server.httpd.server_port + 1}", "[::1]broken"):
                with self.subTest(host=host), self.assertRaises(HTTPError) as error:
                    request(headers={"Host": host})
                self.assertEqual(error.exception.code, 403)
            with self.assertRaises(HTTPError) as error:
                request(headers={"Host": "127.0.0.1", "Origin": "http://example.com"})
            self.assertEqual(error.exception.code, 403)
            with self.assertRaises(HTTPError) as error:
                request("/" + "x" * 2050, headers={"Host": "127.0.0.1"})
            self.assertEqual(error.exception.code, 414)
            server.close()
            server.close()

    def test_menu_covers_all_fifteen_moods(self):
        moods = [mood for _label, mood in MOOD_ITEMS + ACTION_ITEMS]
        self.assertEqual(len(moods), 15)
        self.assertEqual(len(set(moods)), 15)
        self.assertEqual(set(moods), set(VALID_MOODS))
        labels = [label for label, _mood in MOOD_ITEMS + ACTION_ITEMS]
        self.assertNotIn("使一颗心免于哀伤", labels)

        owner = FakeOwner()
        menu = FireflyDesktopMenu(owner)
        try:
            self.assertEqual(set(menu.mood_buttons), set(VALID_MOODS))
            self.assertEqual(len(menu.mood_buttons), 15)
            self.assertGreaterEqual(menu.width(), 240)
            self.assertLessEqual(menu.width(), 270)
            for mood, button in menu.mood_buttons.items():
                self.assertTrue(button.isEnabled(), mood)
            self.assertTrue(menu.mood_buttons["idle"].property("active"))
            self.assertEqual(menu.status_label.text(), "默认")
            menu.sync_mood("ignite")
            self.assertEqual(menu.status_label.text(), "点燃星海")
            self.assertTrue(menu.mood_buttons["ignite"].property("active"))
            self.assertFalse(menu.mood_buttons["idle"].property("active"))
            menu.sync_mood("idle")
            self.assertTrue(menu.mood_buttons["idle"].property("active"))
            self.assertFalse(menu.mood_buttons["ignite"].property("active"))
            menu.sync_timer.start()
            self.assertTrue(menu.sync_timer.isActive())
        finally:
            menu.close()
            self.assertFalse(menu.sync_timer.isActive())
            menu.deleteLater()
            owner.deleteLater()
            self.app.processEvents()

    def test_menu_themes_accents_and_popup_bounds(self):
        screen = self.app.primaryScreen().availableGeometry()
        cases = (
            ("dark", "#d9f99d", "#071c16"),
            ("dark", "#123456", "#ffffff"),
            ("light", "#f3e9a5", "#071c16"),
            ("light", "#123456", "#ffffff"),
        )
        for theme, accent, foreground in cases:
            with self.subTest(theme=theme, accent=accent):
                owner = FakeOwner()
                owner.setGeometry(screen.center().x() - 100, screen.center().y() - 100, 200, 200)
                menu = FireflyDesktopMenu(owner, theme=theme, accent=accent)
                try:
                    self.assertEqual(menu.theme_name, theme)
                    self.assertEqual(menu.card.theme_name, theme)
                    self.assertIn("qlineargradient", menu.styleSheet())
                    self.assertIn(f"color: {foreground};", menu.styleSheet())
                    self.assertEqual(menu.card.graphicsEffect().blurRadius(), 22)
                    menu.popup_at(QPoint(screen.right(), screen.bottom()))
                    self.app.processEvents()
                    rect = menu.frameGeometry()
                    self.assertGreaterEqual(rect.left(), screen.left())
                    self.assertGreaterEqual(rect.top(), screen.top())
                    self.assertLessEqual(rect.right(), screen.right())
                    self.assertLessEqual(rect.bottom(), screen.bottom())
                finally:
                    menu.close()
                    menu.deleteLater()
                    owner.deleteLater()
                    self.app.processEvents()

    def test_actions_auto_reset_to_idle_in_renderer_and_desktop(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";
const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{clientWidth: 100, clientHeight: 100}};
const status = {{textContent: ""}};
const scheduled = [];
const stoppedMotions = [];
const resetParams = [];
const focusResets = [];
const model = {{
  scale: {{set() {{}}}},
  internalModel: {{
    coreModel: {{setParameterValueById(id, val) {{ resetParams.push([id, val]); }}}},
    motionManager: {{stopAllMotions() {{ stoppedMotions.push(true); }}}},
    focusController: {{focus(x, y, instant) {{ focusResets.push([x, y, instant]); }}}},
    on() {{}},
  }},
  getLocalBounds: () => ({{x: 0, y: 0, width: 100, height: 100}}),
  getBounds: () => ({{x: 0, y: 0, width: 100, height: 100}}),
  expression: () => true,
  motion: () => true,
  focus() {{}},
}};
const config = {{
  enabled: true, modelUrl: "model.json", modelName: "test",
  motionGroups: {{
    "表情组": ["回正", "点燃星海（点击）"],
    Tick2: ["笑一笑（待机）", "一起看（待机）", "很可爱（待机）"],
  }},
  motionDurations: {{
    "表情组:回正": 1.633,
    "表情组:点燃星海（点击）": 2.467,
    "Tick2:笑一笑（待机）": 10.333,
    "Tick2:一起看（待机）": 70.333,
    "Tick2:很可爱（待机）": 10.333,
  }},
  motionSounds: {{}},
}};
const PIXI = {{
  live2d: {{config: {{}}, Live2DModel: {{from: async () => model}}}},
  Application: function() {{ return {{renderer: {{gl: {{}}}}, stage: {{addChild() {{}}}}, ticker: {{maxFPS: 0, add() {{}}}}}}; }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};
const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: (fn, ms) => {{ scheduled.push([fn, ms]); return scheduled.length; }},
  clearTimeout() {{}},
  setInterval: () => 0,
  ResizeObserver: class {{observe() {{}}}},
  fetch: async () => ({{ok: true, json: async () => config}}),
  document: {{querySelector(s) {{ return s === "#stage" ? stage : s === "#status" ? status : {{}}; }}}},
}};
vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));
for (const action of ["ignite", "smile", "watch", "cute", "cat"]) {{
  scheduled.length = 0;
  stoppedMotions.length = 0;
  resetParams.length = 0;
  focusResets.length = 0;
  if (!window.fireAgentLive2D.setMood(action)) throw new Error("failed " + action);
  if (scheduled.length !== 1) throw new Error("no reset timer for " + action);
  const [cb, delay] = scheduled[0];
  if (delay <= 0 || delay > 12000) throw new Error("unexpected delay for " + action + ": " + delay);
  cb();
  if (window.fireAgentLive2DState.lastMood !== "idle") throw new Error(action + " did not reset to idle");
  if (!stoppedMotions.length) throw new Error(action + " did not stopAllMotions");
  if (!focusResets.length) throw new Error(action + " did not resetFocus");
  if (!resetParams.some(([k, v]) => k === "ParamEyeBallX" && v === 0)) throw new Error(action + " did not reset ParamEyeBallX");
}}
"""
        subprocess.run(
            ["node", "--input-type=module", "-e", script],
            check=True,
            capture_output=True,
            text=True,
        )

        from PySide6.QtCore import QTimer
        from fireflyccw.desktop import ACTION_RESET_MS, Live2DWindow, PERSISTENT_MOODS

        for _label, action in ACTION_ITEMS:
            self.assertNotIn(action, PERSISTENT_MOODS)
            self.assertIn(action, ACTION_RESET_MS)
            self.assertLessEqual(ACTION_RESET_MS[action], 12500)

        owner = FakeOwner()
        menu = FireflyDesktopMenu(owner)
        js_calls = []
        dummy = type("DummyWindow", (), {
            "current_mood": "idle",
            "ready": True,
            "desktop_menu": menu,
            "_mood_reset_timer": QTimer(),
            "view": type("V", (), {"page": lambda self: type("P", (), {"runJavaScript": lambda self, code: js_calls.append(code)})()})(),
            "command": lambda self, *args: None,
        })()
        dummy._mood_reset_timer.setSingleShot(True)
        try:
            for mood, label in (("watch", "一起看"), ("cat", "猫耳")):
                js_calls.clear()
                Live2DWindow._schedule_mood_reset(dummy, mood)
                self.assertTrue(dummy._mood_reset_timer.isActive())
                dummy.current_mood = mood
                menu.sync_mood(mood)
                self.assertEqual(menu.status_label.text(), label)
                Live2DWindow._reset_temporary_mood(dummy)
                self.assertEqual(dummy.current_mood, "idle")
                self.assertEqual(menu.status_label.text(), "默认")
                self.assertTrue(menu.mood_buttons["idle"].property("active"))
                self.assertFalse(menu.mood_buttons[mood].property("active"))
                self.assertTrue(any('setMood?.("idle")' in code for code in js_calls))
            Live2DWindow._schedule_mood_reset(dummy, "thinking")
            self.assertFalse(dummy._mood_reset_timer.isActive())
        finally:
            dummy._mood_reset_timer.stop()
            menu.close()
            menu.deleteLater()
            owner.deleteLater()
            self.app.processEvents()

    def test_right_click_menu_recovers_drag_freeze_queues_pending_mood_and_guards_down_buttons(self):
        from PySide6.QtCore import QTimer, Qt
        from fireflyccw.desktop import Live2DWindow

        owner = FakeOwner()
        owner.ready = False
        menu = FireflyDesktopMenu(owner)
        try:
            # Buttons start disabled while not ready, then unlock on _poll_mood once ready becomes True.
            self.assertFalse(menu.mood_buttons["happy"].isEnabled())
            self.assertEqual(menu.mood_buttons["happy"].focusPolicy(), Qt.FocusPolicy.NoFocus)
            owner.ready = True
            menu._poll_mood()
            self.assertTrue(menu.mood_buttons["happy"].isEnabled())

            # sync_mood must not unpolish/restyle a button while it is pressed down.
            styled = []
            orig_refresh = menu._refresh_style
            menu._refresh_style = lambda widget: (styled.append(widget), orig_refresh(widget))
            menu.mood_buttons["sad"].setDown(True)
            menu.sync_mood("sad")
            self.assertNotIn(menu.mood_buttons["sad"], styled)
            menu.mood_buttons["sad"].setDown(False)
            menu.sync_mood("sad")
            self.assertIn(menu.mood_buttons["sad"], styled)

            # Live2DWindow.set_mood recovers stuck drag optimization, restores view updates, and queues pending mood.
            calls = []
            end_drag_calls = []
            view = type("FakeView", (), {
                "_enabled": False,
                "updates": 0,
                "updatesEnabled": lambda self: self._enabled,
                "setUpdatesEnabled": lambda self, val: setattr(self, "_enabled", bool(val)),
                "update": lambda self: setattr(self, "updates", self.updates + 1),
            })()
            win = type("FakeLive2D", (), {
                "ready": False,
                "current_mood": "idle",
                "_drag_optimizing": True,
                "_system_move_active": False,
                "_mood_sync_generation": 0,
                "_mood_reset_timer": QTimer(),
                "desktop_menu": menu,
                "view": view,
                "_end_drag_optimization": lambda self: (end_drag_calls.append(True), setattr(self, "_drag_optimizing", False)),
                "_schedule_mood_reset": lambda self, mood: None,
                "command": lambda self, *args: calls.append(args),
            })()
            win._mood_reset_timer.setSingleShot(True)
            Live2DWindow.set_mood(win, "ignite")
            self.assertEqual(end_drag_calls, [True])
            self.assertTrue(view.updatesEnabled())
            self.assertGreaterEqual(view.updates, 1)
            self.assertEqual(getattr(win, "_pending_mood", None), "ignite")
        finally:
            menu.close()
            menu.deleteLater()
            owner.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
