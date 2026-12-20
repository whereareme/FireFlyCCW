import subprocess
import unittest
from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "src/fireflyccw/live2d/web"


def run_node(body: str, *, setup: str = "") -> None:
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=HARNESS + setup + START + body,
        cwd=WEB,
        capture_output=True,
        encoding="utf-8",
    )
    if result.returncode:
        raise AssertionError(result.stderr or result.stdout)


HARNESS = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {EventEmitter} from "node:events";

const source = fs.readFileSync("renderer.js", "utf8");
const stage = {clientWidth: 430, clientHeight: 301};
const canvas = new EventEmitter();
canvas.style = {};
canvas.addEventListener = canvas.on;
canvas.removeEventListener = canvas.off;
const frame = new Uint8ClampedArray(80 * 56 * 4);
const calls = [];
let now = 0, resize, boundsCalls = 0, renders = 0, hitAreas = [];

function alpha(col, row, value) {
  frame[(row * 80 + col) * 4 + 3] = value;
}
for (let row = 20; row < 28; row++) {
  for (let col = 20; col < 30; col++) alpha(col, row, 255);
}

const offscreen = {
  getContext(type, options) {
    calls.push([type, options.willReadFrequently, this.width, this.height]);
    return {
      clearRect(...args) { calls.push(["clear", ...args]); },
      drawImage(view, ...args) { calls.push(["draw", view === canvas, ...args]); },
      getImageData(...args) {
        calls.push(["read", ...args]);
        return {data: frame};
      },
    };
  },
};
const document = {
  createElement(tag) { return tag === "canvas" ? offscreen : null; },
  querySelector(selector) {
    return {"#stage": stage, canvas, "#status": {}}[selector];
  },
};
const model = {
  scale: {set() {}},
  internalModel: {motionManager: {}, on() {}},
  getLocalBounds() { return {x: 0, y: 0, width: 100, height: 100}; },
  getBounds() {
    boundsCalls++;
    return {x: 0, y: 0, width: stage.clientWidth, height: stage.clientHeight};
  },
  hitTest() { return hitAreas; },
  expression() { return true; },
};
const app = {
  renderer: new EventEmitter(),
  ticker: {add() {}},
  stage: {addChild() {}},
  render() {
    renders++;
    this.renderer.emit("postrender");
  },
};
const config = {enabled: true, modelDirectory: "firefly", motionGroups: {}};
const PIXI = {
  live2d: {config: {}, Live2DModel: {from: async () => model}},
  Texture: {fromURL: async () => ({})},
  Application: function() { return app; },
};
const window = {
  PIXI, Live2DCubismCore: {}, fireflyOutfits: {maid: {}},
  createOutfit: () => ({enable() {}, dispose() {}}),
};
const context = {
  window, document, PIXI, console, Date: {now: () => now},
  fetch: async () => ({ok: true, json: async () => config}),
  ResizeObserver: class { constructor(fn) { resize = fn; } },
  setTimeout: () => 1, clearTimeout() {},
};
"""

START = r"""
vm.runInNewContext(source, context);
const api = window.fireAgentLive2D;
const state = window.fireAgentLive2DState;
assert.equal(api.getHitMask(true), null);
await new Promise(resolve => setImmediate(resolve));
assert.equal(state.ready, true, state.error);
assert.equal(state.hitMaskVersion, 0);
assert.equal(calls.length, 0);
"""


class Live2DRendererHitMaskTests(unittest.TestCase):
    def test_postrender_packs_every_byte_before_css_mirroring(self):
        run_node(r"""
api.setMirrored(true);
assert.equal(canvas.style.transform, "scaleX(-1)");
alpha(0, 0, 20);
alpha(1, 0, 19);
alpha(7, 0, 21);
alpha(8, 0, 255);
alpha(79, 55, 255);
frame[4] = 255;  // RGB must not turn a transparent cell opaque.
app.render();
assert.equal(state.hitMaskVersion, 1);
assert.deepEqual(calls, [
  ["2d", true, 80, 56], ["clear", 0, 0, 80, 56],
  ["draw", true, 0, 0, 80, 56], ["read", 0, 0, 80, 56],
]);
const expected = Buffer.alloc(560);
expected[0] = 0x81;
expected[1] = 0x01;
expected[559] = 0x80;
for (let row = 20; row < 28; row++) {
  expected[row * 10 + 2] = 0xf0;
  expected[row * 10 + 3] = 0x3f;
}
const first = api.getHitMask();
assert.deepEqual({...first}, {
  cols: 80, rows: 56, stageWidth: 430, stageHeight: 301,
  bits: expected.toString("base64"), opaqueRatio: 84 / 4480, version: 1,
});
api.setMirrored(false);
context.btoa = str => Buffer.from(str, "latin1").toString("base64");
assert.equal(api.getHitMask(true).bits, first.bits);
assert.equal(renders, 2);
assert.equal(calls.length, 7);
""")

    def test_blank_and_sparse_frames_preserve_last_valid_pixels(self):
        run_node(r"""
frame.fill(0);
assert.equal(api.getHitMask(), null);
assert.equal(state.hitMaskVersion, 0);
for (let col = 0; col < 67; col++) alpha(col, 0, 255);
assert.equal(api.getHitMask(), null);
alpha(67, 0, 255);
const first = api.getHitMask();
assert.equal(first.version, 1);
assert.equal(first.opaqueRatio, 68 / 4480);
frame.fill(0);
assert.equal(api.getHitMask(true), first);
assert.equal(state.hitMaskVersion, 1);
assert.ok(api.tap(1, 1));
assert.equal(api.tap(1, 200), "");
stage.clientWidth = 0;
const count = calls.length;
assert.equal(api.getHitMask(true), first);
assert.equal(calls.length, count);
""")

    def test_dirty_throttle_force_and_refresh_events(self):
        run_node(r"""
const first = api.getHitMask();
assert.equal(first.version, 1);
assert.equal(renders, 1);
now += 180;
app.render();
assert.equal(state.hitMaskVersion, 1);
api.markHitMaskDirty();
app.render();
assert.equal(state.hitMaskVersion, 2);
api.setMood("happy");
now += 179;
app.render();
assert.equal(state.hitMaskVersion, 2);
now++;
app.render();
assert.equal(state.hitMaskVersion, 3);
alpha(31, 20, 255);
const forced = api.getHitMask(true);
assert.equal(forced.version, 4);
assert.notEqual(forced.bits, first.bits);
assert.equal(renders, 6);
assert.equal(api.setSkin("maid"), true);
app.render();
assert.equal(state.hitMaskVersion, 4);
now += 180;
app.render();
assert.equal(state.hitMaskVersion, 5);
api.setSkin("maid");
now += 180;
app.render();
assert.equal(state.hitMaskVersion, 5);
stage.clientWidth = 399.8;
stage.clientHeight = 280.2;
resize();
app.render();
assert.equal(state.hitMaskVersion, 6);
assert.equal(api.getHitMask().stageWidth, 400);
assert.equal(api.getHitMask().stageHeight, 280);
""")

    def test_tap_uses_bounds_only_before_sampling_and_dilates_one_cell(self):
        run_node(r"""
const tap = (col, row) => api.tap((col + .5) * 430 / 80, (row + .5) * 301 / 56);
const friendly = result => assert.ok(["smile", "cute", "happy"].includes(result));
friendly(tap(0, 0));
assert.equal(tap(-1, 0), "");
assert.equal(boundsCalls, 2);
app.render();
friendly(tap(25, 23));
friendly(tap(19, 23));
friendly(tap(19, 19));
assert.equal(tap(18, 23), "");
assert.equal(tap(0, 0), "");
assert.equal(tap(79, 55), "");
assert.equal(tap(54, 23), "");
alpha(79, 0, 255);
api.getHitMask(true);
assert.equal(api.tap(430, 0), "");
api.setMirrored(true);
friendly(api.tap(0, 0));
friendly(tap(54, 23));
assert.equal(tap(25, 23), "");
assert.equal(boundsCalls, 2);
for (const [name, mood] of [
  ["刘海", "sunglasses"], ["刘海", "idle"], ["右侧后发", "cat"], ["右侧后发", "idle"],
  ["左侧后发", "ignite"], ["蛋糕", "happy"], ["饮料", "idle"],
]) {
  hitAreas = [name];
  assert.equal(tap(0, 0), mood);
  assert.equal(state.lastTapHit, name);
}
""")

    def test_context_loss_restore_and_disposal(self):
        run_node(r"""
assert.equal(app.renderer.listenerCount("postrender"), 1);
const first = api.getHitMask();
api.setPaused(true);
canvas.emit("webglcontextlost");
assert.equal(api.getHitMask(), first);
assert.equal(renders, 1);
canvas.emit("webglcontextrestored");
now += 180;
app.render();
assert.equal(state.hitMaskVersion, 2);
canvas.emit("webglcontextlost");
assert.equal(api.getHitMask(true).version, 2);
assert.equal(renders, 2);
api.dispose();
assert.equal(app.renderer.listenerCount("postrender"), 0);
assert.equal(api.getHitMask(true), null);
assert.equal(state.hitMaskVersion, 0);
assert.equal(vm.runInContext("cachedHitMask === null && cachedHitMaskBits === null", context), true);
""")

    def test_missing_postrender_and_canvas_apis(self):
        run_node(
            r"""
const first = api.getHitMask();
assert.equal(first.version, 1);
assert.equal(api.getHitMask(true).version, 2);
api.dispose();
""",
            setup="app.renderer.on = undefined;",
        )
        run_node(
            r"""
assert.equal(api.getHitMask(), null);
assert.equal(api.getHitMask(true), null);
assert.equal(state.ready, true);
api.dispose();
""",
            setup="delete document.createElement; delete app.render;",
        )
