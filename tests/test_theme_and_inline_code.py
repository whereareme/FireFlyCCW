import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication, QWidget

from fireflyccw.desktop import (
    FireflyDesktopMenu,
    _rounded_avatar_pixmap,
    resolve_menu_theme,
    resolve_theme_avatar_path,
)
from fireflyccw.preferences import FIREFLY_THEMES, PreferencesBridge, _active_palette

ROOT = Path(__file__).resolve().parents[1]
MARKDOWN = ROOT / "src/fireflyccw/conversation/web/markdown.js"
WIDGETS = ROOT / "src/fireflyccw/conversation/web/ui-widgets.js"
UI_CONTROLS = ROOT / "src/fireflyccw/conversation/web/ui-controls.js"
MODEL_PICKER = ROOT / "src/fireflyccw/conversation/web/model-picker.js"


class ThemeAndInlineCodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_markdown_inline_semantics_and_xss_safety(self):
        script = r'''
import fs from "node:fs";
import vm from "node:vm";

class Node {
  constructor(tag = "#node") {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.childNodes = [];
    this.dataset = {};
    this.classList = {
      values: new Set(),
      add: (...names) => names.forEach(name => this.classList.values.add(name)),
      contains: name => this.classList.values.has(name),
    };
    Object.defineProperty(this, "className", {
      set: value => {
        this.classList.values.clear();
        String(value || "").split(/\s+/).filter(Boolean).forEach(name => this.classList.values.add(name));
      },
      get: () => [...this.classList.values].join(" "),
    });
  }
  append(...items) {
    for (const item of items) {
      if (item == null) continue;
      this.childNodes.push(item);
      if (item.nodeType === 1 || item.nodeType === 11) this.children.push(item);
    }
  }
  replaceChildren(...items) { this.children = []; this.childNodes = []; this.append(...items); }
  set textContent(value) { this.childNodes = [{nodeType: 3, textContent: String(value)}]; this.children = []; }
  get textContent() { return this.childNodes.map(node => node.textContent || "").join(""); }
  walk() { return [this, ...this.children.flatMap(child => child.walk())]; }
  matches(selector) {
    const [tag, ...classes] = selector.split(".");
    return (!tag || tag === "" || this.tagName.toLowerCase() === tag.toLowerCase()) && classes.every(name => this.classList.contains(name));
  }
  querySelectorAll(selector) { return this.walk().filter(node => node.nodeType === 1 && node.matches(selector)); }
}
class TextNode { constructor(text) { this.nodeType = 3; this.textContent = text; } }
const document = {
  createElement: tag => new Node(tag),
  createTextNode: text => new TextNode(text),
  createDocumentFragment: () => { const node = new Node("#fragment"); node.nodeType = 11; return node; },
};
const window = {};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {document, window, console});
function render(source) {
  const root = new Node("div");
  window.fireflyMarkdown.render(root, source);
  return root.querySelectorAll("code.md-inline-code");
}
function one(source) { const result = render(source); if (result.length !== 1) throw new Error(source + ": expected one code chip"); return result[0]; }
for (const path of ["/drafts", "/notes", "/outline.md", "src/fireflyccw/desktop.py"]) {
  if (!one("`" + path + "`").classList.contains("md-inline-code-path")) throw new Error(path + ": path class");
}
for (const [source, add, del, zero] of [["+21 -0", "+21", "-0", true], ["+5 -2", "+5", "-2", false], ["-3", null, "-3", false]]) {
  const chip = one("`" + source + "`");
  if (!chip.classList.contains("md-inline-code-diff")) throw new Error(source + ": diff class");
  if (chip.textContent !== source) throw new Error(source + ": exact text");
  if (add && chip.querySelectorAll("span.md-diff-add")[0].textContent !== add) throw new Error(source + ": add token");
  if (chip.querySelectorAll("span.md-diff-del")[0].textContent !== del) throw new Error(source + ": del token");
  if (zero !== (chip.querySelectorAll("span.md-diff-zero").length > 0)) throw new Error(source + ": zero class");
}
for (const value of [">", "<script>alert(1)</script>"]) {
  const chip = one("`" + value + "`");
  if (chip.classList.contains("md-inline-code-path") || chip.classList.contains("md-inline-code-diff")) throw new Error(value + ": wrong semantic class");
  if (chip.textContent !== value) throw new Error(value + ": escaped text");
  if (chip.children.length) throw new Error(value + ": unexpected child element");
}
'''
        result = subprocess.run(["node", "--input-type=module", "-e", script, str(MARKDOWN)], capture_output=True, text=True)
        if result.returncode: raise AssertionError(result.stderr)

    def test_streaming_markdown_bridge_parser_and_picker_scope(self):
        script = r'''
import fs from "node:fs";
import vm from "node:vm";
class Node {
  constructor(tag = "#node") {
    this.nodeType = tag === "#fragment" ? 11 : 1; this.tagName = tag.toUpperCase();
    this.children = []; this.childNodes = []; this.dataset = {}; this.attributes = {};
    this.open = false; this.hidden = false;
    this.classList = {values: new Set(), add: (...names) => names.forEach(name => this.classList.values.add(name)),
      contains: name => this.classList.values.has(name)};
    Object.defineProperty(this, "className", {
      set: value => { this.classList.values.clear(); String(value || "").split(/\s+/).filter(Boolean).forEach(name => this.classList.values.add(name)); },
      get: () => [...this.classList.values].join(" "),
    });
  }
  append(...items) { for (const item of items) { if (item == null) continue; this.childNodes.push(item); if (item.nodeType === 1 || item.nodeType === 11) this.children.push(item); } }
  replaceChildren(...items) { this.children = []; this.childNodes = []; this.append(...items); }
  set textContent(value) { this.childNodes = [{nodeType: 3, textContent: String(value)}]; this.children = []; }
  get textContent() { return this.childNodes.map(node => node.textContent || "").join(""); }
  setAttribute(name, value) { this.attributes[name] = String(value); if (name === "class") this.className = value; }
  getAttribute(name) { return this.attributes[name]; }
  querySelectorAll() { return []; } querySelector() { return null; } addEventListener() {}
  showModal() { this.open = true; } close() { this.open = false; }
  getBoundingClientRect() { return {top: 20, right: 300, bottom: 60, left: 20}; } focus() {}
}
const elements = new Map();
const document = {
  readyState: "complete", createElement: tag => new Node(tag), createElementNS: (_ns, tag) => new Node(tag),
  createTextNode: text => ({nodeType: 3, textContent: String(text)}), createDocumentFragment: () => new Node("#fragment"),
  getElementById: id => elements.get(id) || (elements.set(id, new Node("div")), elements.get(id)),
  addEventListener: () => {},
};
const window = {addEventListener: () => {}, FireflyBridgeUtils: {}};
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), {document, window, console});
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), {document, window, console});
const root = new Node("div");
const source = ["段落一", "", "```js", "const x = 1;", "```", "", "| A | B |", "| --- | --- |", "| 1 | 2 |", "", "$$", "x^2", "$$", "", "```firefly-ui", '{"type":"kv","items":{"x":"y"}}', "```"].join("\n");
window.fireflyMarkdown.renderStreaming(root, source);
const refs = [...root.children];
window.fireflyMarkdown.renderStreaming(root, source + "\n\n段落二");
if (refs.some((node, index) => root.children[index] !== node)) throw new Error("streaming prefix was replaced");
if (root.children.length !== refs.length + 1) throw new Error("streaming tail missing");
const parserSource = fs.readFileSync(process.argv[3], "utf8");
vm.runInNewContext(parserSource.slice(0, parserSource.indexOf("window.fireflyUI =")), {window, console});
if (window.FireflyBridgeUtils.parseBridgeJson("{bad", {ok: false}).ok !== false) throw new Error("malformed bridge JSON");
if (window.FireflyBridgeUtils.parseBridgeJson('{"ok":true}').ok !== true) throw new Error("bridge JSON");
vm.runInNewContext(fs.readFileSync(process.argv[4], "utf8"), {document, window, console, innerWidth: 1000, innerHeight: 800, Option: class {}});
if (!window.FireflyModelPicker || typeof window.FireflyModelPicker.refresh !== "function") throw new Error("picker API missing");
if (window.picker !== undefined) throw new Error("picker leaked globally");
'''
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script, str(MARKDOWN), str(WIDGETS), str(UI_CONTROLS), str(MODEL_PICKER)],
            capture_output=True,
            text=True,
        )
        if result.returncode: raise AssertionError(result.stderr)

    def test_preferences_theme_colors_validate_and_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = PreferencesBridge(None, root=root)
            self.assertEqual(bridge.current()["color_preset"], "firefly")
            saved = json.loads(bridge.setThemeColors(json.dumps({
                "color_preset": "ocean",
                "custom_accent": "#ABCDEF",
                "custom_code": "#123456",
                "custom_bg": "#102030",
            })))
            self.assertTrue(saved["ok"], saved)
            self.assertEqual(saved["preferences"]["custom_accent"], "#abcdef")
            self.assertEqual(bridge.current()["color_preset"], "ocean")
            before = bridge.current()
            rejected = json.loads(bridge.setThemeColors(json.dumps({"custom_accent": "#12345"})))
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["preferences"], before)
            reloaded = PreferencesBridge(None, root=root)
            self.assertEqual(reloaded.current()["custom_code"], "#123456")
            reset = json.loads(reloaded.resetThemeColors())
            self.assertTrue(reset["ok"])
            self.assertEqual(reset["message"], "已恢复默认配色。")
            self.assertEqual(reloaded.current()["custom_bg"], "")

    def test_desktop_menu_resolves_custom_accent(self):
        theme = resolve_menu_theme("dark", accent="#123456")
        self.assertEqual(theme["accent"], "#123456")
        self.assertEqual(theme["ring"], "#123456")
        self.assertIn("rgba(18, 52, 86", theme["active_bg"])
        owner = QWidget()
        owner.current_mood = "idle"
        owner.ready = True
        owner.always_on_top = True
        owner.conversation_requested = type("Signal", (), {"emit": lambda *_: None})()
        owner.set_mood = lambda _mood: None
        owner.scale = lambda _factor: None
        owner.set_always_on_top = lambda _enabled: None
        owner.reset_position = lambda: None
        owner.restart = lambda: None
        owner.is_screen_companion_active = lambda: False
        owner.trigger_screen_companion_now = lambda: None
        owner.toggle_screen_companion = lambda: False
        owner.request_mood_sync = lambda: None
        menu = FireflyDesktopMenu(owner, theme="dark", accent="#123456")
        try:
            self.assertIn("#123456", menu.styleSheet())
        finally:
            menu.close()
            menu.deleteLater()
            owner.deleteLater()
            self.app.processEvents()

    def test_firefly_theme_defaults_switches_and_reloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = PreferencesBridge(None, root=root)
            self.assertEqual(bridge.current()["firefly_theme"], "classic")

            for theme in ("spring", "afterflare", "sam"):
                saved = json.loads(bridge.setValue("firefly_theme", theme))
                self.assertTrue(saved["ok"], saved)
                self.assertEqual(saved["preferences"]["firefly_theme"], theme)
                self.assertEqual(bridge.current()["firefly_theme"], theme)

            reloaded = PreferencesBridge(None, root=root)
            self.assertEqual(reloaded.current()["firefly_theme"], "sam")

    def test_firefly_theme_set_theme_colors_persists_and_is_backward_compatible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = PreferencesBridge(None, root=root)
            self.assertTrue(json.loads(bridge.setValue("firefly_theme", "spring"))["ok"])
            saved = json.loads(bridge.setThemeColors(json.dumps({
                "color_preset": "firefly",
                "custom_accent": "",
                "custom_code": "",
                "custom_bg": "",
                "firefly_theme": "afterflare",
            })))
            self.assertTrue(saved["ok"], saved)
            self.assertEqual(saved["preferences"]["firefly_theme"], "afterflare")

            backward_compatible = json.loads(bridge.setThemeColors(json.dumps({
                "color_preset": "ocean",
                "custom_accent": "#ABCDEF",
                "custom_code": "#123456",
                "custom_bg": "",
            })))
            self.assertTrue(backward_compatible["ok"], backward_compatible)
            self.assertEqual(backward_compatible["preferences"]["firefly_theme"], "afterflare")
            self.assertEqual(PreferencesBridge(None, root=root).current()["firefly_theme"], "afterflare")

            before = bridge.current()
            rejected = json.loads(bridge.setThemeColors(json.dumps({"firefly_theme": "invalid"})))
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["message"], "配色值无效。")
            self.assertEqual(rejected["preferences"], before)

            rejected = json.loads(bridge.setValue("firefly_theme", "invalid"))
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["message"], "流萤形态主题无效。")
            self.assertEqual(bridge.current(), before)

    def test_active_palette_uses_each_firefly_signature_and_custom_accent(self):
        for theme_name, palette in FIREFLY_THEMES.items():
            for mode in ("dark", "light"):
                active = _active_palette({
                    "theme": mode,
                    "color_preset": "firefly",
                    "firefly_theme": theme_name,
                    "custom_accent": "",
                    "custom_code": "",
                })
                self.assertEqual(active["accent"], palette[mode]["accent"])
                self.assertEqual(active["code"], palette[mode]["code"])
                self.assertEqual(active["firefly_theme"], theme_name)

        overridden = _active_palette({
            "theme": "dark",
            "color_preset": "firefly",
            "firefly_theme": "spring",
            "custom_accent": "#ABCDEF",
            "custom_code": "",
        })
        self.assertEqual(overridden["accent"], "#ABCDEF")
        self.assertEqual(overridden["code"], FIREFLY_THEMES["spring"]["dark"]["code"])

    def test_palette_changed_emits_when_firefly_theme_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge = PreferencesBridge(None, root=Path(tmp))
            palettes = []
            bridge.paletteChanged.connect(lambda raw: palettes.append(json.loads(raw)))
            result = json.loads(bridge.setValue("firefly_theme", "sam"))
            self.assertTrue(result["ok"], result)
            self.assertEqual(len(palettes), 1)
            self.assertEqual(palettes[0]["firefly_theme"], "sam")
            self.assertEqual(palettes[0]["accent"], FIREFLY_THEMES["sam"]["dark"]["accent"])

    def test_resolve_menu_theme_tints_each_firefly_form_and_keeps_accent_override(self):
        for mode in ("dark", "light"):
            themes = {
                name: resolve_menu_theme(mode, firefly_theme=name)
                for name in ("classic", "spring", "afterflare", "sam")
            }
            self.assertEqual(len({theme["card"] for theme in themes.values()}), 4)
            self.assertEqual(len({theme["surface"] for theme in themes.values()}), 4)
            for name, theme in themes.items():
                self.assertNotEqual(theme["card"], theme["surface"])
                self.assertEqual(theme["accent"], FIREFLY_THEMES[name][mode]["accent"])

            overridden = resolve_menu_theme(
                mode,
                accent="#123456",
                firefly_theme="spring",
            )
            self.assertEqual(overridden["accent"], "#123456")
            self.assertEqual(overridden["ring"], "#123456")
            self.assertIn("rgba(18, 52, 86", overridden["active_bg"])


    def test_theme_avatar_paths_and_rounded_pixmaps_follow_firefly_theme(self):
        paths = {form: resolve_theme_avatar_path(form) for form in ("classic", "spring", "afterflare", "sam")}
        self.assertEqual(len(set(paths.values())), 4)
        for form, path in paths.items():
            self.assertTrue(path.is_file(), f"Missing avatar for {form}: {path}")
            pixmap = _rounded_avatar_pixmap(22, "#5ce5c2", form)
            self.assertFalse(pixmap.isNull())
        self.assertEqual(resolve_theme_avatar_path("unknown"), paths["classic"])


if __name__ == "__main__":
    unittest.main()




