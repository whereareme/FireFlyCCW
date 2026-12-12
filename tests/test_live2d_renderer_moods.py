import json
import subprocess
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "src/fireflyccw/live2d/web/renderer.js"


def _run_node(script: str) -> None:
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"Node script failed (code {result.returncode}):\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )


class Live2DRendererMoodUnitTests(unittest.TestCase):
    def test_before_model_update_preserves_mouth_when_silent_and_applies_lipsync(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{ clientWidth: 200, clientHeight: 200 }};
const status = {{ textContent: "" }};
const mouthWrites = [];
const handlers = {{}};

const model = {{
  scale: {{ set() {{}} }},
  internalModel: {{
    coreModel: {{
      setParameterValueById(id, val) {{
        if (id === "ParamMouthOpenY") mouthWrites.push(val);
      }},
    }},
    motionManager: {{ stopAllMotions() {{}} }},
    focusController: {{ focus() {{}} }},
    on(event, fn) {{ handlers[event] = fn; }},
  }},
  getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  getBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  expression: async () => true,
  motion: async () => true,
  hitTest: () => [],
  focus() {{}},
}};

const config = {{
  enabled: true,
  modelUrl: "model.json",
  modelName: "test",
  motionGroups: {{
    "表情组": ["回正", "难受（按键）", "鄙夷（按键）", "流汗（按键）", "呆愣（按键）", "嘻嘻（按键）"],
  }},
  motionDurations: {{
    "表情组:回正": 1.633,
    "表情组:难受（按键）": 1.633,
    "表情组:鄙夷（按键）": 1.633,
    "表情组:流汗（按键）": 1.633,
    "表情组:呆愣（按键）": 1.633,
    "表情组:嘻嘻（按键）": 1.633,
  }},
  motionSounds: {{}},
}};

const PIXI = {{
  live2d: {{ config: {{}}, Live2DModel: {{ from: async () => model }} }},
  Application: function() {{
    return {{
      renderer: {{ gl: {{}} }},
      stage: {{ addChild() {{}} }},
      ticker: {{ maxFPS: 0, add() {{}}, stop() {{}} }},
      stop() {{}},
      destroy() {{}},
    }};
  }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};

const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => 2, clearInterval() {{}},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  fetch: async () => ({{ ok: true, json: async () => config }}),
  document: {{
    querySelector(s) {{ return s === "#stage" ? stage : s === "#status" ? status : {{}}; }},
  }},
}};

vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));

if (typeof handlers.beforeModelUpdate !== "function") {{
  throw new Error("beforeModelUpdate listener not registered");
}}

// Silent ticks across mouth-opening moods must never overwrite ParamMouthOpenY.
for (const mood of ["idle", "sad", "disdain", "sweat", "blank"]) {{
  window.fireAgentLive2D.setMood(mood);
  for (let i = 0; i < 10; i += 1) handlers.beforeModelUpdate();
}}
if (mouthWrites.length !== 0) {{
  throw new Error("Expected 0 ParamMouthOpenY writes when silent, got " + mouthWrites.length);
}}
if (window.fireAgentLive2DState.mouth !== 0) {{
  throw new Error("Expected state.mouth === 0 when silent");
}}

// Active lip sync (used by --check with 0.65) must ramp state.mouth > 0.4 and write ParamMouthOpenY.
window.fireAgentLive2D.setLipSyncLevel(0.65);
for (let i = 0; i < 5; i += 1) handlers.beforeModelUpdate();
if (!(window.fireAgentLive2DState.mouth > 0.4)) {{
  throw new Error("Expected state.mouth > 0.4 during lip sync, got " + window.fireAgentLive2DState.mouth);
}}
if (mouthWrites.length !== 5 || !(mouthWrites.at(-1) > 0.4)) {{
  throw new Error("Expected ParamMouthOpenY writes during lip sync");
}}

// Returning lip sync to 0 must decay to 0 and stop overwriting ParamMouthOpenY completely.
window.fireAgentLive2D.setLipSyncLevel(0);
for (let i = 0; i < 30; i += 1) handlers.beforeModelUpdate();
if (window.fireAgentLive2DState.mouth !== 0) {{
  throw new Error("Expected state.mouth to settle to 0, got " + window.fireAgentLive2DState.mouth);
}}
const countAfterDecay = mouthWrites.length;
for (let i = 0; i < 10; i += 1) handlers.beforeModelUpdate();
if (mouthWrites.length !== countAfterDecay) {{
  throw new Error("ParamMouthOpenY was still overwritten after lip sync decayed to 0");
}}
"""
        _run_node(script)

    def test_closed_eye_moods_suspend_and_restore_eye_blink_safely(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");

function runScenario(withEyeBlink) {{
  const window = {{}};
  const stage = {{ clientWidth: 200, clientHeight: 200 }};
  const status = {{ textContent: "" }};
  const originalBlink = withEyeBlink ? {{ updateParameters() {{}} }} : undefined;

  const internalModel = {{
    coreModel: {{ setParameterValueById() {{}} }},
    motionManager: {{ stopAllMotions() {{}} }},
    focusController: {{ focus() {{}} }},
    on() {{}},
  }};
  if (withEyeBlink) internalModel.eyeBlink = originalBlink;

  const model = {{
    scale: {{ set() {{}} }},
    internalModel,
    getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
    getBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
    expression: async () => true,
    motion: async () => true,
    destroy() {{}},
    focus() {{}},
  }};

  const config = {{
    enabled: true,
    modelUrl: "model.json",
    modelName: "test",
    motionGroups: {{
      "表情组": ["回正", "点燃星海（点击）", "难受（按键）", "鄙夷（按键）", "生气（按键）", "疑问（按键）", "哭泣（按键）", "流汗（按键）", "呆愣（按键）", "嘻嘻（按键）"],
      "其他组#2": ["回正", "猫耳（点击）"],
      "其他组#3": ["回正", "墨镜（点击）"],
      Tick2: ["笑一笑（待机）", "一起看（待机）", "很可爱（待机）"],
    }},
    motionDurations: {{ "表情组:回正": 1.633 }},
    motionSounds: {{}},
  }};

  const PIXI = {{
    live2d: {{ config: {{}}, Live2DModel: {{ from: async () => model }} }},
    Application: function() {{
      return {{
        renderer: {{ gl: {{}} }},
        stage: {{ addChild() {{}} }},
        ticker: {{ maxFPS: 0, add() {{}}, stop() {{}} }},
        stop() {{}},
        destroy() {{}},
      }};
    }},
  }};
  window.PIXI = PIXI;
  window.Live2DCubismCore = {{}};

  const context = {{
    window, PIXI, console, Promise, Math,
    setTimeout: () => 1, clearTimeout() {{}},
    setInterval: () => 2, clearInterval() {{}},
    ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
    fetch: async () => ({{ ok: true, json: async () => config }}),
    document: {{
      querySelector(s) {{ return s === "#stage" ? stage : s === "#status" ? status : {{}}; }},
    }},
  }};

  vm.runInNewContext(source, context);
  return new Promise(r => globalThis.setTimeout(r, 10)).then(() => ({{ window, internalModel, originalBlink }}));
}}

// 1. With real eyeBlink present.
const s1 = await runScenario(true);
const closedMoods = ["sad", "angry", "disdain", "cry", "sweat"];
const openMoods = ["idle", "happy", "blank", "thinking", "cat", "sunglasses", "ignite", "smile", "watch", "cute"];

for (const mood of closedMoods) {{
  s1.window.fireAgentLive2D.setMood(mood);
  if (s1.internalModel.eyeBlink !== null) {{
    throw new Error("Expected eyeBlink === null for closed-eye mood " + mood);
  }}
}}
for (const mood of openMoods) {{
  s1.window.fireAgentLive2D.setMood("sad");
  if (s1.internalModel.eyeBlink !== null) throw new Error("Failed to disable eyeBlink for sad");
  s1.window.fireAgentLive2D.setMood(mood);
  if (s1.internalModel.eyeBlink !== s1.originalBlink) {{
    throw new Error("Expected original eyeBlink restored for mood " + mood);
  }}
}}
// Dispose while in closed-eye mood should cleanly restore/release without throwing.
s1.window.fireAgentLive2D.setMood("cry");
s1.window.fireAgentLive2D.dispose();
if (s1.internalModel.eyeBlink !== s1.originalBlink) {{
  throw new Error("Expected dispose() to restore original eyeBlink reference before destroying");
}}

// 2. Null-safe when eyeBlink is absent from mock internalModel.
const s2 = await runScenario(false);
s2.window.fireAgentLive2D.setMood("sad");
s2.window.fireAgentLive2D.setMood("idle");
if ("eyeBlink" in s2.internalModel) {{
  throw new Error("Should not mutate missing eyeBlink property on minimal mock");
}}
s2.window.fireAgentLive2D.dispose();
"""
        _run_node(script)

    def test_switching_to_cat_sunglasses_stops_active_motions_and_resets_defaults(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{ clientWidth: 200, clientHeight: 200 }};
const status = {{ textContent: "" }};
const events = [];

const defaults = [0, 0, 1, 1, 0];
const values = [0, 0, 1, 1, 0];
let saved = [...values];

const model = {{
  scale: {{ set() {{}} }},
  internalModel: {{
    coreModel: {{
      getParameterCount: () => values.length,
      getParameterDefaultValue: i => defaults[i],
      setParameterValueByIndex(i, v) {{ values[i] = v; }},
      saveParameters() {{ saved = [...values]; events.push("saveParameters"); }},
      setParameterValueById() {{}},
    }},
    motionManager: {{
      stopAllMotions() {{ events.push("stopAllMotions"); }},
    }},
    focusController: {{ focus() {{}} }},
    on() {{}},
  }},
  getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  getBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  expression: async () => true,
  motion: async (group, index, priority) => {{
    events.push(`motion:${{group}}:${{index}}:${{priority}}`);
    // Simulate a full-body motion leaving residual non-default parameters.
    values[0] = 29.5;
    values[4] = 18.0;
    return true;
  }},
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
    "表情组:回正": 1.633,
    "表情组:点燃星海（点击）": 2.467,
    "表情组:嘻嘻（按键）": 1.633,
    "Tick2:笑一笑（待机）": 10.333,
    "Tick2:一起看（待机）": 70.333,
    "Tick2:很可爱（待机）": 10.333,
  }},
  motionSounds: {{}},
}};

const PIXI = {{
  live2d: {{ config: {{}}, Live2DModel: {{ from: async () => model }} }},
  Application: function() {{
    return {{
      renderer: {{ gl: {{}} }},
      stage: {{ addChild() {{}} }},
      ticker: {{ maxFPS: 0, add() {{}}, stop() {{}} }},
      stop() {{}},
      destroy() {{}},
    }};
  }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};

const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => 2, clearInterval() {{}},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  fetch: async () => ({{ ok: true, json: async () => config }}),
  document: {{
    querySelector(s) {{ return s === "#stage" ? stage : s === "#status" ? status : {{}}; }},
  }},
}};

vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));

// Play full-body motion watch -> switch to cat.
events.length = 0;
window.fireAgentLive2D.setMood("watch");
await new Promise(r => globalThis.setTimeout(r, 0));
if (values[0] !== 29.5) throw new Error("Expected watch motion to mutate parameter");

events.length = 0;
window.fireAgentLive2D.setMood("cat");
await new Promise(r => globalThis.setTimeout(r, 0));
if (!events.includes("stopAllMotions")) throw new Error("Switching to cat did not stopAllMotions");
if (events.some(e => e.startsWith("motion:"))) throw new Error("cat should not start a motion");
if (values[0] !== 0 || values[4] !== 0 || saved[0] !== 0) {{
  throw new Error("Residual motion parameters were not reset when switching to cat");
}}

// Play ignite -> switch to sunglasses.
window.fireAgentLive2D.setMood("ignite");
await new Promise(r => globalThis.setTimeout(r, 0));
if (values[0] !== 29.5) throw new Error("Expected ignite motion to mutate parameter");

events.length = 0;
window.fireAgentLive2D.setMood("sunglasses");
await new Promise(r => globalThis.setTimeout(r, 0));
if (!events.includes("stopAllMotions")) throw new Error("Switching to sunglasses did not stopAllMotions");
if (values[0] !== 0 || values[4] !== 0) {{
  throw new Error("Residual motion parameters were not reset when switching to sunglasses");
}}

// Subsequent motion mood (smile) must still stop prior motions first and play its own motion with priority 3.
events.length = 0;
window.fireAgentLive2D.setMood("smile");
await new Promise(r => globalThis.setTimeout(r, 0));
if (events[0] !== "stopAllMotions" || events[1] !== "motion:Tick2:0:3") {{
  throw new Error("Unexpected event order for smile: " + JSON.stringify(events));
}}
"""
        _run_node(script)

    def test_same_expression_switch_keeps_expression_applied_true_and_preserves_failure(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{ clientWidth: 200, clientHeight: 200 }};
const status = {{ textContent: "" }};
let currentExpr = null;
let failExpr = null;

const model = {{
  scale: {{ set() {{}} }},
  internalModel: {{
    coreModel: {{ setParameterValueById() {{}} }},
    motionManager: {{ stopAllMotions() {{}} }},
    focusController: {{ focus() {{}} }},
    on() {{}},
  }},
  getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  getBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  // Mimic pixi-live2d-display ExpressionManager.setExpression semantics:
  // returns false when target expression is already active or fails to load.
  expression: async name => {{
    if (name === failExpr) return false;
    if (name === currentExpr) return false;
    currentExpr = name;
    return true;
  }},
  motion: async () => true,
  focus() {{}},
}};

const config = {{
  enabled: true,
  modelUrl: "model.json",
  modelName: "test",
  motionGroups: {{
    "表情组": ["回正", "点燃星海（点击）", "嘻嘻（按键）"],
    Tick2: ["笑一笑（待机）", "一起看（待机）", "很可爱（待机）"],
  }},
  motionDurations: {{
    "表情组:回正": 1.633,
    "表情组:点燃星海（点击）": 2.467,
    "表情组:嘻嘻（按键）": 1.633,
    "Tick2:笑一笑（待机）": 10.333,
    "Tick2:一起看（待机）": 70.333,
    "Tick2:很可爱（待机）": 10.333,
  }},
  motionSounds: {{}},
}};

const PIXI = {{
  live2d: {{ config: {{}}, Live2DModel: {{ from: async () => model }} }},
  Application: function() {{
    return {{
      renderer: {{ gl: {{}} }},
      stage: {{ addChild() {{}} }},
      ticker: {{ maxFPS: 0, add() {{}}, stop() {{}} }},
      stop() {{}},
      destroy() {{}},
    }};
  }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};

const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => 2, clearInterval() {{}},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  fetch: async () => ({{ ok: true, json: async () => config }}),
  document: {{
    querySelector(s) {{ return s === "#stage" ? stage : s === "#status" ? status : {{}}; }},
  }},
}};

vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));

if (window.fireAgentLive2DState.expressionApplied !== true) {{
  throw new Error("Initial idle should have expressionApplied === true");
}}

// Switching among moods sharing expression00.exp3 must stay true even though model.expression returns false.
for (const mood of ["smile", "watch", "cute", "ignite", "idle"]) {{
  window.fireAgentLive2D.setMood(mood);
  await new Promise(r => globalThis.setTimeout(r, 0));
  if (window.fireAgentLive2DState.expressionApplied !== true) {{
    throw new Error(`Expected expressionApplied === true for same-expression mood ${{mood}}`);
  }}
}}

// Genuine expression application failure must still report false.
failExpr = "expression10.exp3";
window.fireAgentLive2D.setMood("happy");
await new Promise(r => globalThis.setTimeout(r, 0));
if (window.fireAgentLive2DState.expressionApplied !== false) {{
  throw new Error("Expected expressionApplied === false when expression genuinely fails");
}}
// Retrying the failed expression must remain false (must not treat failed expr as active).
window.fireAgentLive2D.setMood("happy");
await new Promise(r => globalThis.setTimeout(r, 0));
if (window.fireAgentLive2DState.expressionApplied !== false) {{
  throw new Error("Expected expressionApplied === false on repeated genuine failure");
}}

// Switching back to idle (expression00.exp3, still active) should be true again.
window.fireAgentLive2D.setMood("idle");
await new Promise(r => globalThis.setTimeout(r, 0));
if (window.fireAgentLive2DState.expressionApplied !== true) {{
  throw new Error("Expected expressionApplied === true when returning to still-active expression00.exp3");
}}

// Once happy succeeds, switching to happy again (same expression) reports true.
failExpr = null;
window.fireAgentLive2D.setMood("happy");
await new Promise(r => globalThis.setTimeout(r, 0));
if (window.fireAgentLive2DState.expressionApplied !== true) {{
  throw new Error("Expected expressionApplied === true after happy succeeds");
}}
window.fireAgentLive2D.setMood("happy");
await new Promise(r => globalThis.setTimeout(r, 0));
if (window.fireAgentLive2DState.expressionApplied !== true) {{
  throw new Error("Expected expressionApplied === true when repeating happy");
}}
"""
        _run_node(script)


class Live2DRendererQtWebEngineIntegrationTests(unittest.TestCase):
    def test_real_model_fixes_in_offscreen_qtwebengine(self):
        try:
            from PySide6.QtCore import QEventLoop, Qt, QTimer, QUrl
            from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript
            from PySide6.QtWebEngineWidgets import QWebEngineView
            from PySide6.QtWidgets import QApplication
            from fireflyccw.live2d.server import AssetServer
        except Exception as exc:
            self.skipTest(f"QtWebEngine unavailable: {exc}")

        server = AssetServer()
        if not server.enabled:
            self.skipTest("Bundled Live2D runtime assets are incomplete")

        app = QApplication.instance() or QApplication([])
        app.setQuitOnLastWindowClosed(False)
        server.start()
        self.addCleanup(server.close)

        profile = QWebEngineProfile()
        page = QWebEnginePage(profile)
        view = QWebEngineView()
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        view.setPage(page)
        view.resize(360, 360)

        hook = QWebEngineScript()
        hook.setName("capture_live2d_model")
        hook.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        hook.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        hook.setSourceCode("""
(function() {
  let _pixi;
  Object.defineProperty(window, "PIXI", {
    configurable: true,
    get() { return _pixi; },
    set(val) {
      _pixi = val;
      if (val && typeof val === "object" && typeof val.Application === "function" && !val.Application.__wrapped) {
        const OrigApp = val.Application;
        const WrappedApp = function(...args) {
          const instance = new OrigApp(...args);
          const origAddChild = instance.stage.addChild.bind(instance.stage);
          instance.stage.addChild = function(...children) {
            for (const c of children) {
              if (c && c.internalModel && !window.__capturedModel) {
                window.__capturedModel = c;
              }
            }
            return origAddChild(...children);
          };
          return instance;
        };
        WrappedApp.prototype = OrigApp.prototype;
        WrappedApp.__wrapped = true;
        val.Application = WrappedApp;
      }
    },
  });
})();
""")
        profile.scripts().insert(hook)
        view.show()

        def run_js(code: str):
            box = {}
            loop = QEventLoop()

            def callback(value):
                box["value"] = value
                loop.quit()

            page.runJavaScript(code, callback)
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            return box.get("value")

        def wait_ms(ms: int):
            loop = QEventLoop()
            QTimer.singleShot(ms, loop.quit)
            loop.exec()

        try:
            view.load(QUrl(server.url))
            state = {}
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                raw = run_js("JSON.stringify(window.fireAgentLive2DState || {})")
                if raw:
                    state = json.loads(raw)
                    if state.get("error"):
                        self.skipTest(f"Live2D WebGL runtime unavailable: {state['error']}")
                    if state.get("ready") and state.get("frames", 0) > 5:
                        break
                wait_ms(100)

            if not (state.get("ready") and state.get("webgl") and state.get("frames", 0) > 5):
                self.skipTest(f"Live2D renderer did not reach active WebGL frames: {state}")

            # First use of a menu item must work even if later asset requests are aborted.
            server.close()

            # Attach probe AFTER renderer.js registered its beforeModelUpdate listener so we read final params.
            attached = run_js("""
(function() {
  const m = window.__capturedModel;
  if (!m) return false;
  m.internalModel.on("beforeModelUpdate", () => {
    const cm = m.internalModel.coreModel;
    window.__lastParams = {
      mouth: cm.getParameterValueById("ParamMouthOpenY"),
      eyeL: cm.getParameterValueById("ParamEyeLOpen"),
      eyeR: cm.getParameterValueById("ParamEyeROpen"),
      cat: cm.getParameterValueById("Param40"),
      sunglasses: cm.getParameterValueById("Param"),
      param45: cm.getParameterValueById("Param45"),
      playing: Boolean(m.internalModel.motionManager.playing),
      hasEyeBlink: Boolean(m.internalModel.eyeBlink),
    };
  });
  return true;
})();
""")
            self.assertTrue(attached)
            wait_ms(150)

            def read_snapshot():
                return json.loads(run_js(
                    "JSON.stringify({state: window.fireAgentLive2DState, params: window.__lastParams})"
                ))

            # Bug 1: expression mouth openings are preserved when lip sync is silent.
            for mood, min_mouth in (("sad", 0.35), ("disdain", 0.55), ("sweat", 0.9), ("blank", 0.9)):
                run_js(f"window.fireAgentLive2D.setMood({json.dumps(mood)})")
                wait_ms(700)
                snap = read_snapshot()
                self.assertGreaterEqual(snap["params"]["mouth"], min_mouth, f"{mood} mouth overwritten")

            # Bug 1: lip sync still works for --check and stops overwriting once returned to 0.
            run_js('window.fireAgentLive2D.setMood("happy"); window.fireAgentLive2D.setLipSyncLevel(0.65);')
            wait_ms(450)
            snap = read_snapshot()
            self.assertGreater(snap["state"]["mouth"], 0.4)
            self.assertGreater(snap["params"]["mouth"], 0.4)

            run_js("window.fireAgentLive2D.setLipSyncLevel(0);")
            wait_ms(900)
            run_js('window.fireAgentLive2D.setMood("sweat");')
            wait_ms(700)
            snap = read_snapshot()
            self.assertEqual(snap["state"]["mouth"], 0)
            self.assertGreaterEqual(snap["params"]["mouth"], 0.9)

            # Bug 2: closed-eye mood stays closed past 1.633s motion end, and idle restores eyeBlink.
            run_js('window.fireAgentLive2D.setMood("sad");')
            wait_ms(2200)
            snap = read_snapshot()
            self.assertFalse(snap["params"]["playing"])
            self.assertFalse(snap["params"]["hasEyeBlink"])
            self.assertLess(snap["params"]["eyeL"], 0.05)
            self.assertLess(snap["params"]["eyeR"], 0.05)

            run_js('window.fireAgentLive2D.setMood("idle");')
            wait_ms(700)
            snap = read_snapshot()
            self.assertTrue(snap["params"]["hasEyeBlink"])
            self.assertGreater(snap["params"]["eyeL"], 0.8)
            self.assertGreater(snap["params"]["eyeR"], 0.8)

            # Bug 3: switching from watch/ignite to cat/sunglasses stops motion and clears residual pose.
            run_js('window.fireAgentLive2D.setMood("watch");')
            wait_ms(600)
            self.assertTrue(read_snapshot()["params"]["playing"])
            run_js('window.fireAgentLive2D.setMood("cat");')
            wait_ms(500)
            snap = read_snapshot()
            self.assertFalse(snap["params"]["playing"])
            self.assertGreater(snap["params"]["cat"], 0.8)

            run_js('window.fireAgentLive2D.setMood("ignite");')
            wait_ms(700)
            self.assertGreater(read_snapshot()["params"]["param45"], 10.0)
            run_js('window.fireAgentLive2D.setMood("sunglasses");')
            wait_ms(500)
            snap = read_snapshot()
            self.assertFalse(snap["params"]["playing"])
            self.assertGreater(snap["params"]["sunglasses"], 0.8)
            self.assertLess(abs(snap["params"]["param45"]), 0.1)

            # Bug 4: switching among moods sharing expression00.exp3 keeps expressionApplied === True.
            for mood in ("idle", "smile", "watch", "cute", "ignite", "idle"):
                run_js(f"window.fireAgentLive2D.setMood({json.dumps(mood)})")
                wait_ms(120)
                snap = read_snapshot()
                self.assertEqual(snap["state"]["lastMood"], mood)
                self.assertTrue(snap["state"]["expressionApplied"], f"{mood} expressionApplied was False")
        finally:
            run_js("window.fireAgentLive2D?.dispose?.()")
            view.close()
            view.deleteLater()
            page.deleteLater()
            app.processEvents()

    def test_set_paused_suspends_and_resumes_ticker_safely(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{ clientWidth: 200, clientHeight: 200 }};
const status = {{ textContent: "" }};
const events = [];
const listeners = {{}};

const model = {{
  scale: {{ set() {{}} }},
  internalModel: {{
    coreModel: {{ setParameterValueById() {{}} }},
    motionManager: {{ stopAllMotions() {{}} }},
    focusController: {{ focus() {{}} }},
    on() {{}},
  }},
  getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  getBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  expression: async () => true,
  motion: async () => true,
  destroy() {{}},
  focus() {{}},
}};

const config = {{
  enabled: true,
  modelUrl: "model.json",
  modelName: "test",
  motionGroups: {{ "表情组": ["回正"] }},
  motionDurations: {{ "表情组:回正": 1.633 }},
  motionSounds: {{}},
}};

const PIXI = {{
  live2d: {{ config: {{}}, Live2DModel: {{ from: async () => model }} }},
  Application: function() {{
    return {{
      renderer: {{ gl: {{}} }},
      stage: {{ addChild() {{}} }},
      ticker: {{
        maxFPS: 0,
        add() {{}},
        stop() {{ events.push("ticker.stop"); }},
        start() {{ events.push("ticker.start"); }},
      }},
      stop() {{ events.push("app.stop"); }},
      start() {{ events.push("app.start"); }},
      destroy() {{}},
    }};
  }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};

const document = {{
  hidden: false,
  querySelector(s) {{ return s === "#stage" ? stage : s === "#status" ? status : {{}}; }},
  addEventListener(type, fn) {{ listeners[type] = fn; }},
}};

const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => {{ events.push("idle.start"); return 2; }},
  clearInterval: () => {{ events.push("idle.stop"); }},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  fetch: async () => ({{ ok: true, json: async () => config }}),
  document,
}};

vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));
events.length = 0;

// Idempotent pause stops ticker, app, and idle timer once.
if (window.fireAgentLive2D.setPaused(true) !== true) throw new Error("Expected setPaused(true) -> true");
if (window.fireAgentLive2D.setPaused(true) !== true) throw new Error("Expected second setPaused(true) -> true");
if (JSON.stringify(events) !== JSON.stringify(["ticker.stop", "app.stop", "idle.stop"])) {{
  throw new Error("Unexpected pause events: " + JSON.stringify(events));
}}

// visibilitychange returning visible while paused must NOT resume rendering.
events.length = 0;
document.hidden = false;
listeners.visibilitychange?.();
if (events.length !== 0) {{
  throw new Error("visibilitychange resumed while renderPaused: " + JSON.stringify(events));
}}

// Resume restarts ticker, app, and idle timer.
if (window.fireAgentLive2D.setPaused(false) !== false) throw new Error("Expected setPaused(false) -> false");
if (JSON.stringify(events) !== JSON.stringify(["ticker.start", "app.start", "idle.start"])) {{
  throw new Error("Unexpected resume events: " + JSON.stringify(events));
}}

// Pause then resume while document is hidden must stay stopped until visible again.
events.length = 0;
window.fireAgentLive2D.setPaused(true);
document.hidden = true;
events.length = 0;
window.fireAgentLive2D.setPaused(false);
if (events.length !== 0) {{
  throw new Error("Resumed while document.hidden: " + JSON.stringify(events));
}}
"""
        _run_node(script)

    def test_set_mirrored_flips_canvas_and_mirrors_tap_and_focus_coordinates(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{ clientWidth: 400, clientHeight: 280 }};
const status = {{ textContent: "" }};
const canvas = {{ style: {{ transform: "" }} }};
const focusCalls = [];
const hitTestCalls = [];

const model = {{
  scale: {{ set() {{}} }},
  internalModel: {{
    coreModel: {{ setParameterValueById() {{}} }},
    motionManager: {{ stopAllMotions() {{}} }},
    focusController: {{ focus() {{}} }},
    on() {{}},
  }},
  getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  getBounds: () => ({{ x: 250, y: 40, width: 100, height: 180 }}),
  expression: async () => true,
  motion: async () => true,
  hitTest(x, y) {{
    hitTestCalls.push([x, y]);
    return x >= 280 && x <= 320 ? ["蛋糕"] : [];
  }},
  focus(x, y) {{
    focusCalls.push([x, y]);
  }},
}};

const config = {{
  enabled: true,
  modelUrl: "model.json",
  modelName: "test",
  motionGroups: {{ "表情组": ["回正", "嘻嘻（按键）"] }},
  motionDurations: {{ "表情组:回正": 1.633, "表情组:嘻嘻（按键）": 1.633 }},
  motionSounds: {{}},
}};

const PIXI = {{
  live2d: {{ config: {{}}, Live2DModel: {{ from: async () => model }} }},
  Application: function() {{
    return {{
      renderer: {{ gl: {{}} }},
      stage: {{ addChild() {{}} }},
      ticker: {{ maxFPS: 0, add() {{}}, stop() {{}}, start() {{}} }},
      stop() {{}},
      start() {{}},
      destroy() {{}},
    }};
  }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};

const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => 2, clearInterval() {{}},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  fetch: async () => ({{ ok: true, json: async () => config }}),
  document: {{
    querySelector(s) {{
      if (s === "#stage") return stage;
      if (s === "#status") return status;
      if (s === "canvas") return canvas;
      return {{}};
    }},
  }},
}};

vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));

if (window.fireAgentLive2DState.mirrored !== false || canvas.style.transform !== "") {{
  throw new Error("Expected initial unmirrored state");
}}

// Enable mirror: canvas flips, tap & focus map x -> stage.clientWidth - x.
if (window.fireAgentLive2D.setMirrored(true) !== true) throw new Error("Expected setMirrored(true) -> true");
if (window.fireAgentLive2DState.mirrored !== true) throw new Error("Expected state.mirrored === true");
if (canvas.style.transform !== "scaleX(-1)") throw new Error("Unexpected canvas transform: " + canvas.style.transform);

window.fireAgentLive2D.focus(90, 120);
if (JSON.stringify(focusCalls.at(-1)) !== JSON.stringify([310, 120])) {{
  throw new Error("Expected mirrored focus [310, 120], got " + JSON.stringify(focusCalls.at(-1)));
}}
const tapMood = window.fireAgentLive2D.tap(100, 150);
if (JSON.stringify(hitTestCalls.at(-1)) !== JSON.stringify([300, 150]) || tapMood !== "happy") {{
  throw new Error("Expected mirrored tap at [300, 150] hitting cake -> happy, got " + JSON.stringify(hitTestCalls.at(-1)) + " / " + tapMood);
}}

// Disable mirror: restores transform and identity coordinates.
if (window.fireAgentLive2D.setMirrored(false) !== false) throw new Error("Expected setMirrored(false) -> false");
if (canvas.style.transform !== "") throw new Error("Expected transform cleared");
window.fireAgentLive2D.focus(90, 120);
if (JSON.stringify(focusCalls.at(-1)) !== JSON.stringify([90, 120])) {{
  throw new Error("Expected unmirrored focus [90, 120], got " + JSON.stringify(focusCalls.at(-1)));
}}
"""
        _run_node(script)

    def test_desktop_auto_and_manual_mirror_modes(self):
        import tempfile
        from PySide6.QtCore import QRect, QSettings
        from PySide6.QtWidgets import QApplication, QWidget
        from fireflyccw.desktop import FireflyDesktopMenu, Live2DWindow
        from fireflyccw.preferences import PreferencesBridge

        app = QApplication.instance() or QApplication([])
        screen = app.primaryScreen()
        geo = screen.availableGeometry()
        midpoint = geo.left() + geo.width() / 2.0
        commands = []

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            class _StubDesktop(QWidget):
                def __init__(self):
                    super().__init__()
                    self.resize(300, 210)
                    self.ready = True
                    self.check = False
                    self.always_on_top = True
                    self.current_mood = "idle"
                    self.settings = QSettings(str(root / "desktop.ini"), QSettings.Format.IniFormat)
                    self.mirror_mode = "auto"
                    self.mirrored = False
                    self.desktop_menu = None
                    self._repositioned = 0

                def command(self, method, *args):
                    commands.append((method, args))

                def _schedule_bubble_reposition(self, *, immediate=False):
                    self._repositioned += 1

                def is_screen_companion_active(self):
                    return False

                def _should_mirror_for_screen(self, *, use_hysteresis=True):
                    return Live2DWindow._should_mirror_for_screen(self, use_hysteresis=use_hysteresis)

                def _update_auto_mirror(self, *, force_sync=False, use_hysteresis=True):
                    return Live2DWindow._update_auto_mirror(
                        self, force_sync=force_sync, use_hysteresis=use_hysteresis,
                    )

                def set_mirror_mode(self, mode):
                    return Live2DWindow.set_mirror_mode(self, mode)

            stub = _StubDesktop()
            menu = FireflyDesktopMenu(stub)
            stub.desktop_menu = menu
            self.assertEqual(set(menu.mirror_buttons.keys()), {"auto", "normal", "mirrored"})
            self.assertTrue(menu.mirror_buttons["auto"].property("active"))

            # Auto mode: right half -> mirrored = True.
            stub.setGeometry(QRect(geo.right() - 320, geo.top() + 100, 300, 210))
            self.assertTrue(stub._update_auto_mirror(use_hysteresis=False))
            self.assertTrue(stub.mirrored)
            self.assertEqual(commands[-1], ("setMirrored", (True,)))

            # Auto mode: slightly left of midpoint (within hysteresis band) -> stays mirrored.
            commands.clear()
            stub.setGeometry(QRect(int(midpoint) - 155, geo.top() + 100, 300, 210))
            self.assertTrue(stub._update_auto_mirror(use_hysteresis=True))
            self.assertEqual(commands, [])

            # Auto mode: clearly on the left half -> flips back to unmirrored.
            stub.setGeometry(QRect(geo.left() + 40, geo.top() + 100, 300, 210))
            self.assertFalse(stub._update_auto_mirror(use_hysteresis=True))
            self.assertFalse(stub.mirrored)
            self.assertEqual(commands[-1], ("setMirrored", (False,)))

            # Manual mirrored mode from menu overrides left-half position and persists.
            menu._set_mirror_mode("mirrored")
            self.assertEqual(stub.mirror_mode, "mirrored")
            self.assertTrue(stub.mirrored)
            self.assertTrue(menu.mirror_buttons["mirrored"].property("active"))
            self.assertFalse(menu.mirror_buttons["auto"].property("active"))
            self.assertEqual(commands[-1], ("setMirrored", (True,)))
            persisted = QSettings(str(root / "desktop.ini"), QSettings.Format.IniFormat)
            self.assertEqual(persisted.value("mirror_mode", ""), "mirrored")

            # Manual normal mode via PreferencesBridge overrides right-half position.
            stub.setGeometry(QRect(geo.right() - 320, geo.top() + 100, 300, 210))
            prefs = PreferencesBridge(None, root=root, desktop=stub)
            self.assertEqual(prefs.current()["avatar_mirror_mode"], "mirrored")
            res = json.loads(prefs.setAvatarMirrorMode("normal"))
            self.assertTrue(res["ok"])
            self.assertEqual(res["preferences"]["avatar_mirror_mode"], "normal")
            self.assertFalse(stub.mirrored)
            self.assertTrue(menu.mirror_buttons["normal"].property("active"))

            # Switching back to auto immediately mirrors on the right half.
            res_auto = json.loads(prefs.setAvatarMirrorMode("auto"))
            self.assertTrue(res_auto["ok"])
            self.assertTrue(stub.mirrored)
            self.assertTrue(menu.mirror_buttons["auto"].property("active"))

            # Invalid value rejected cleanly.
            res_bad = json.loads(prefs.setAvatarMirrorMode("sideways"))
            self.assertFalse(res_bad["ok"])

            # Self-check mode always disables mirror.
            stub.check = True
            self.assertFalse(stub._should_mirror_for_screen(use_hysteresis=False))

            menu.close()
            stub.close()
            app.processEvents()

    def test_right_click_mood_retries_rejected_motion_cancels_stale_and_restores_same_expression(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{ clientWidth: 200, clientHeight: 200 }};
const status = {{ textContent: "" }};
const events = [];
let motionAttempts = 0;
let resolveSlowSmile = null;
let currentExpr = null;

const motionState = {{
  currentGroup: null,
  currentIndex: null,
  reset() {{
    this.currentGroup = null;
    this.currentIndex = null;
    events.push("state.reset");
  }},
}};
const expressionManager = {{
  restoreExpression() {{ events.push("restoreExpression"); }},
}};

const model = {{
  scale: {{ set() {{}} }},
  internalModel: {{
    coreModel: {{
      getParameterCount: () => 1,
      getParameterDefaultValue: () => 0,
      setParameterValueByIndex() {{ events.push("resetCore"); }},
      saveParameters() {{}},
      setParameterValueById() {{}},
    }},
    motionManager: {{
      state: motionState,
      expressionManager,
      stopAllMotions() {{
        motionState.currentGroup = null;
        motionState.currentIndex = null;
        events.push("stopAllMotions");
      }},
    }},
    focusController: {{ focus() {{}} }},
    on() {{}},
  }},
  getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  getBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  expression: async name => {{
    events.push("expr:" + name);
    if (name === currentExpr) return false;
    currentExpr = name;
    return true;
  }},
  motion: (group, index, priority) => {{
    motionAttempts += 1;
    events.push(`motion:${{group}}:${{index}}:${{priority}}`);
    if (group === "表情组" && index === 1 && motionAttempts === 2) {{
      return Promise.resolve(false);
    }}
    if (group === "Tick2" && index === 0) {{
      return new Promise(resolve => {{
        resolveSlowSmile = () => {{
          motionState.currentGroup = group;
          motionState.currentIndex = index;
          resolve(true);
        }};
      }});
    }}
    motionState.currentGroup = group;
    motionState.currentIndex = index;
    return Promise.resolve(true);
  }},
  focus() {{}},
}};

const config = {{
  enabled: true,
  modelUrl: "model.json",
  modelName: "test",
  motionGroups: {{
    "表情组": ["回正", "点燃星海（点击）", "嘻嘻（按键）"],
    "其他组#2": ["回正", "猫耳（点击）"],
    Tick2: ["笑一笑（待机）"],
  }},
  motionDurations: {{
    "表情组:回正": 1.633,
    "表情组:点燃星海（点击）": 2.467,
    "表情组:嘻嘻（按键）": 1.633,
    "Tick2:笑一笑（待机）": 10.333,
  }},
  motionSounds: {{}},
}};

const PIXI = {{
  live2d: {{ config: {{}}, Live2DModel: {{ from: async () => model }} }},
  Application: function() {{
    return {{
      renderer: {{ gl: {{}} }},
      stage: {{ addChild() {{}} }},
      ticker: {{ maxFPS: 0, started: true, add() {{}}, start() {{}}, stop() {{}} }},
      start() {{}},
      stop() {{}},
      destroy() {{}},
    }};
  }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};

const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => 2, clearInterval() {{}},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  fetch: async () => ({{ ok: true, json: async () => config }}),
  document: {{ hidden: false, querySelector(s) {{ return s === "#stage" ? stage : s === "#status" ? status : {{}}; }} }},
}};

vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));

// 1. Rejected motion retries once cleanly.
events.length = 0;
window.fireAgentLive2D.setMood("ignite");
await new Promise(r => globalThis.setTimeout(r, 10));
const igniteCalls = events.filter(e => e === "motion:表情组:1:3");
if (igniteCalls.length !== 2) throw new Error("Expected retry on rejected ignite motion, got " + JSON.stringify(events));
if (motionState.currentGroup !== "表情组" || motionState.currentIndex !== 1) throw new Error("Retry did not leave ignite playing");

// 2. Repeated same expression calls restoreExpression().
events.length = 0;
window.fireAgentLive2D.setMood("happy");
await new Promise(r => globalThis.setTimeout(r, 5));
events.length = 0;
window.fireAgentLive2D.setMood("happy");
await new Promise(r => globalThis.setTimeout(r, 5));
if (!events.includes("restoreExpression")) throw new Error("Expected restoreExpression on repeated happy: " + JSON.stringify(events));

// 3. Stale slow-loading motion resolving after switching to cat is stopped, and cat resets core before expression.
events.length = 0;
window.fireAgentLive2D.setMood("smile");
window.fireAgentLive2D.setMood("cat");
await new Promise(r => globalThis.setTimeout(r, 5));
if (events.indexOf("resetCore") > events.indexOf("expr:expression2.exp3")) {{
  throw new Error("Expected resetCore before expression for cat: " + JSON.stringify(events));
}}
resolveSlowSmile();
await new Promise(r => globalThis.setTimeout(r, 5));
if (motionState.currentGroup !== null) throw new Error("Stale smile motion was not stopped after switching to cat");
"""
        _run_node(script)

    def test_long_run_resilience_wakes_hidden_paused_clears_null_cache_and_handles_webgl_loss(self):
        script = f"""
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync({json.dumps(str(RENDERER))}, "utf8");
const window = {{}};
const stage = {{ clientWidth: 200, clientHeight: 200 }};
const status = {{ textContent: "" }};
const canvasListeners = {{}};
const canvas = {{
  style: {{ transform: "" }},
  addEventListener(type, fn) {{ canvasListeners[type] = fn; }},
  removeEventListener(type, fn) {{ if (canvasListeners[type] === fn) delete canvasListeners[type]; }},
}};
const events = [];
const modelUpdates = [];
let fromOptions = null;

const exprHappyObj = {{ name: "expression10.exp3" }};
const exprManager = {{
  expressions: [{{ name: "expression00.exp3" }}, null, exprHappyObj],
  currentExpression: exprHappyObj,
  reserveExpressionIndex: 1,
  getExpressionIndex(name) {{
    return ["expression00.exp3", "expression5.exp3", "expression10.exp3"].indexOf(name);
  }},
  restoreExpression() {{ events.push("restoreExpression"); }},
}};
const motionGroupsCache = {{
  "表情组": [{{}}, null, {{}}],
}};
const motionManager = {{
  state: {{ reset() {{}} }},
  expressionManager: exprManager,
  motionGroups: motionGroupsCache,
  stopAllMotions() {{}},
}};

const model = {{
  scale: {{ set() {{}} }},
  internalModel: {{
    coreModel: {{ setParameterValueById() {{}} }},
    motionManager,
    focusController: {{ focus() {{}} }},
    on() {{}},
  }},
  update(dt) {{ modelUpdates.push(dt); }},
  getLocalBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  getBounds: () => ({{ x: 0, y: 0, width: 100, height: 100 }}),
  expression: async name => {{
    events.push("expr:" + name);
    const idx = exprManager.getExpressionIndex(name);
    if (exprManager.expressions[idx] === null) return false;
    if (exprManager.expressions[idx] && exprManager.expressions[idx] === exprManager.currentExpression) return false;
    exprManager.expressions[idx] = {{ name }};
    exprManager.currentExpression = exprManager.expressions[idx];
    return true;
  }},
  motion: async (group, index) => {{
    events.push(`motion:${{group}}:${{index}}`);
    if (motionGroupsCache[group]?.[index] === null) return false;
    return true;
  }},
  destroy() {{}},
  focus() {{}},
}};

const config = {{
  enabled: true,
  modelUrl: "model.json",
  modelName: "test",
  motionGroups: {{ "表情组": ["回正", "生气（按键）", "嘻嘻（按键）"] }},
  motionDurations: {{ "表情组:回正": 1.633, "表情组:生气（按键）": 1.633, "表情组:嘻嘻（按键）": 1.633 }},
  motionSounds: {{}},
}};

let tickCb = null;
const ticker = {{
  maxFPS: 0,
  started: true,
  deltaMS: 3600000,
  add(fn) {{ tickCb = fn; }},
  stop() {{ this.started = false; events.push("ticker.stop"); }},
  start() {{ this.started = true; events.push("ticker.start"); }},
}};
const app = {{
  renderer: {{ gl: {{}} }},
  stage: {{ addChild() {{}} }},
  ticker,
  stop() {{ events.push("app.stop"); }},
  start() {{ events.push("app.start"); }},
  destroy() {{}},
}};

const PIXI = {{
  live2d: {{
    config: {{}},
    Live2DModel: {{
      from: async (_url, opts) => {{ fromOptions = opts; return model; }},
    }},
  }},
  Application: function() {{ return app; }},
}};
window.PIXI = PIXI;
window.Live2DCubismCore = {{}};

const document = {{
  hidden: false,
  querySelector(s) {{
    if (s === "#stage") return stage;
    if (s === "#status") return status;
    if (s === "canvas") return canvas;
    return {{}};
  }},
  addEventListener() {{}},
}};

const context = {{
  window, PIXI, console, Promise, Math,
  setTimeout: () => 1, clearTimeout() {{}},
  setInterval: () => 2, clearInterval() {{}},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  fetch: async () => ({{ ok: true, json: async () => config }}),
  document,
}};

vm.runInNewContext(source, context);
await new Promise(r => globalThis.setTimeout(r, 10));

// 1. Unified single ticker: autoUpdate is false and huge sleep deltaMS is clamped <= 100ms.
if (fromOptions?.autoUpdate !== false) throw new Error("Expected autoUpdate: false, got " + JSON.stringify(fromOptions));
tickCb();
if (modelUpdates.length !== 1 || modelUpdates[0] !== 100) {{
  throw new Error("Expected clamped dt === 100, got " + JSON.stringify(modelUpdates));
}}

// 2. Stuck document.hidden + renderPaused must still wake on explicit setMood.
window.fireAgentLive2D.setPaused(true);
document.hidden = true;
events.length = 0;
window.fireAgentLive2D.setMood("angry");
await new Promise(r => globalThis.setTimeout(r, 5));
if (!ticker.started || window.fireAgentLive2DState.paused !== false) {{
  throw new Error("setMood failed to wake paused/hidden renderer");
}}
if (exprManager.expressions[1] === null || motionGroupsCache["表情组"][1] === null) {{
  throw new Error("Poisoned null expression/motion cache entries were not cleared before retry");
}}
if (exprManager.reserveExpressionIndex !== -1) {{
  throw new Error("Stale reserveExpressionIndex was not cleared");
}}

// 3. Desynced activeExpression still calls restoreExpression when ExpressionManager already holds target.
exprManager.currentExpression = exprHappyObj;
events.length = 0;
window.fireAgentLive2D.setMood("happy");
await new Promise(r => globalThis.setTimeout(r, 5));
if (!events.includes("restoreExpression") || !window.fireAgentLive2DState.expressionApplied) {{
  throw new Error("Expected restoreExpression when manager already had target expression: " + JSON.stringify(events));
}}

// 4. WebGL context loss stops rendering and flags health; restore resumes and re-applies lastMood.
events.length = 0;
let prevented = false;
canvasListeners.webglcontextlost({{ preventDefault() {{ prevented = true; }} }});
if (!prevented || !window.fireAgentLive2D.health().contextLost || ticker.started) {{
  throw new Error("webglcontextlost did not pause and flag contextLost");
}}
events.length = 0;
canvasListeners.webglcontextrestored();
await new Promise(r => globalThis.setTimeout(r, 5));
if (window.fireAgentLive2D.health().contextLost || !ticker.started) {{
  throw new Error("webglcontextrestored did not resume rendering");
}}
"""
        _run_node(script)

    def test_desktop_live2d_watchdog_recovers_on_crash_context_loss_and_frozen_frames(self):
        from unittest.mock import Mock
        from fireflyccw.desktop import Live2DWindow

        class _StubWindow:
            _RECOVERY_WINDOW_S = 60.0
            _MAX_RECOVERIES_PER_WINDOW = 3

            def __init__(self):
                self._url = "http://127.0.0.1:9999/live2d.html"
                self.check = False
                self.ready = True
                self._recovering = False
                self._recovery_timestamps = []
                self._health_check_seq = 0
                self._health_check_mood = ""
                self._health_check_frames = None
                self._health_check_timer = Mock()
                self.current_mood = "happy"
                self._pending_mood = None
                self.state = {"ready": True, "frames": 10}
                self._drag_optimizing = False
                self._system_move_active = False
                self._system_move_pending = False
                self.poll = Mock()
                self.deadline = Mock()
                self.view = Mock()
                self.view.updatesEnabled.return_value = True
                self.commands = []
                self.failed_messages = []

            def isVisible(self):
                return True

            def _is_drag_in_progress(self):
                return False

            def command(self, method, *args):
                self.commands.append((method, args))

            def failed(self, message):
                self.ready = False
                self._recovering = False
                self.failed_messages.append(message)

        win = _StubWindow()
        win._recover_renderer = Live2DWindow._recover_renderer.__get__(win)
        win._on_render_process_terminated = Live2DWindow._on_render_process_terminated.__get__(win)
        win._on_health_probe = Live2DWindow._on_health_probe.__get__(win)
        win._on_frame_progress = Live2DWindow._on_frame_progress.__get__(win)

        # 1. Renderer process termination triggers reload & preserves pending mood.
        win._on_render_process_terminated()
        self.assertFalse(win.ready)
        self.assertTrue(win._recovering)
        self.assertEqual(win._pending_mood, "happy")
        self.assertEqual(win.view.load.call_count, 1)
        win.poll.start.assert_called_once()

        # 2. Frozen frame count after health probe triggers recovery.
        win.ready = True
        win._recovering = False
        win._health_check_seq = 5
        win._on_health_probe(json.dumps({"ready": True, "frames": 42, "paused": False}), seq=5, mood="angry")
        self.assertEqual(win._health_check_frames, 42)
        win._health_check_timer.start.assert_called_once()
        win._on_frame_progress(json.dumps({"ready": True, "frames": 42}), seq=5, before=42, mood="angry")
        self.assertFalse(win.ready)
        self.assertTrue(win._recovering)
        self.assertEqual(win._pending_mood, "angry")
        self.assertEqual(win.view.load.call_count, 2)

        # 3. Context lost triggers recovery; 4th failure in window hits cap and calls failed().
        win.ready = True
        win._recovering = False
        win._health_check_seq = 6
        win._on_health_probe(json.dumps({"ready": True, "contextLost": True, "frames": 10}), seq=6, mood="cat")
        self.assertEqual(win.view.load.call_count, 3)

        win.ready = True
        win._recovering = False
        win._health_check_seq = 7
        win._on_health_probe("", seq=7, mood="cat")
        self.assertEqual(win.view.load.call_count, 3)
        self.assertEqual(len(win.failed_messages), 1)
        self.assertIn("自动恢复上限", win.failed_messages[0])


if __name__ == "__main__":
    unittest.main()
