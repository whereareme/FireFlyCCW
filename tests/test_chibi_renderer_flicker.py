import subprocess
import unittest
from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "src/fireflyccw/live2d/web"


def run_node(body: str) -> None:
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=HARNESS + body,
        cwd=WEB,
        capture_output=True,
        encoding="utf-8",
    )
    if result.returncode:
        raise AssertionError(result.stderr or result.stdout)


HARNESS = r"""
import assert from "node:assert/strict";
import {EventEmitter} from "node:events";
import fs from "node:fs";
import vm from "node:vm";

const textures = [], resizes = [], draws = [];
let sprite, swaps = 0, now = 0;
function checkBack(canvas) {
  assert.notEqual(canvas, sprite?.texture.canvas, "writing to the displayed frame");
}

class Canvas {
  set width(value) { checkBack(this); this.w = value; }
  set height(value) { checkBack(this); this.h = value; }
  get width() { return this.w; }
  get height() { return this.h; }
  getContext(type, options) {
    assert.equal(type, "2d");
    if (options?.willReadFrequently) return maskCtx;
    return {
      canvas: this,
      setTransform(...args) { this.transform = args; },
      clearRect(...args) {
        checkBack(this.canvas);
        assert.deepEqual(this.transform, [1, 0, 0, 1, 0, 0]);
        assert.deepEqual(args, [0, 0, this.canvas.width, this.canvas.height]);
        this.canvas.phase = "cleared";
      },
    };
  }
}

const PIXI = {
  MIPMAP_MODES: {OFF: 7, ON: 8}, SCALE_MODES: {LINEAR: 9},
  Container: class {
    x = 0; y = 0;
    position = {set: (x, y) => { this.x = x; this.y = y; }};
    scale = {x: 1, y: 1, set(s) { this.x = this.y = s; }};
    addChild(child) { return sprite = child; }
    destroy(options) { this.destroyed = options.children; }
  },
  Sprite: class {
    constructor(texture) { this.current = texture; }
    scale = {set(s) { this.x = this.y = s; }};
    get texture() { return this.current; }
    set texture(next) {
      assert.notEqual(next, this.current);
      assert.equal(next.canvas.phase, "updated");
      next.canvas.phase = "published";
      this.current = next;
      swaps++;
    }
  },
  Texture: {
    from(canvas, options) {
      const texture = {
        canvas, options,
        baseTexture: {setSize(w, h) {
          checkBack(canvas);
          assert.deepEqual([w, h], [canvas.width, canvas.height]);
          resizes.push(canvas);
        }},
        update() {
          checkBack(canvas);
          assert.equal(canvas.phase, "rendered");
          canvas.phase = "updated";
        },
        destroy(base) {
          assert.equal(base, true);
          assert.ok(!this.destroyed);
          this.destroyed = true;
        },
      };
      textures.push(texture);
      return texture;
    },
  },
};

const stage = {clientWidth: 700, clientHeight: 468};
const view = {style: {}};
const document = {
  createElement(tag) { assert.equal(tag, "canvas"); return new Canvas(); },
  querySelector(key) { return {"#stage": stage, canvas: view, "#status": {}}[key]; },
};
const window = {
  PIXI, Live2DCubismCore: {},
  loadChibiReferences: async () => ({default: {}}),
  createChibiArt: ctx => (outfit, p) => {
    const canvas = ctx.canvas, d = canvas.width / 560;
    checkBack(canvas);
    assert.equal(canvas.phase, "cleared");
    assert.equal(canvas.height, 468 * d);
    assert.deepEqual(ctx.transform, [d, 0, 0, d, 280 * d, 256 * d]);
    canvas.phase = "rendered";
  },
};
const context = vm.createContext({
  window, document, PIXI, console, Date: {now: () => now},
  clearTimeout() {}, setTimeout: () => 1,
  fetch: async () => ({ok: true, json: async () => ({enabled: true, motionGroups: {}})}),
});
function load(filename) {
  vm.runInContext(fs.readFileSync(filename, "utf8"), context, {filename});
}
load("chibi-locomotion.js");
load("chibi-performance.js");
load("chibi.js");
"""


RENDERER = r"""
let renders = 0, reads = 0, rig, tick;
const frame = new Uint8ClampedArray(80 * 56 * 4);
for (let i = 0; i < 80; i++) frame[4 * i + 3] = 255;
const maskCtx = {
  clearRect() {},
  drawImage(...args) { draws.push(args); },
  getImageData() { reads++; return {data: frame}; },
};
const model = {
  scale: {set() {}}, internalModel: {motionManager: {}, on() {}},
  getLocalBounds: () => ({x: 0, y: 0, width: 100, height: 100}),
  expression: () => true,
};
const app = {
  renderer: new EventEmitter(), stage: {addChild() {}},
  ticker: {
    started: true, add(fn) { tick = fn; },
    start() { this.started = true; }, stop() { this.started = false; },
  },
  render() { renders++; this.renderer.emit("postrender"); },
};
PIXI.live2d = {config: {}, Live2DModel: {from: async () => model}};
PIXI.Application = function() { return app; };
const createChibi = window.createChibi;
window.createChibi = async () => (rig = await createChibi());
load("renderer.js");
await new Promise(resolve => setImmediate(resolve));
const api = window.fireAgentLive2D, state = window.fireAgentLive2DState;
assert.equal(state.ready, true, state.error);
assert.equal(state.form, "live2d");
assert.equal(api.setForm("chibi"), true);
"""


class ChibiRendererFlickerTests(unittest.TestCase):
    def test_javascript_syntax(self):
        for name in ("chibi.js", "renderer.js"):
            with self.subTest(name=name):
                subprocess.run(["node", "--check", name], cwd=WEB, check=True)

    def test_motion_only_publishes_completed_back_buffers(self):
        run_node(r"""
const rig = await window.createChibi();
assert.equal(textures.length, 2);
assert.notEqual(textures[0], textures[1]);
assert.notEqual(textures[0].canvas, textures[1].canvas);
for (const {options} of textures) {
  assert.equal(options.mipmap, PIXI.MIPMAP_MODES.OFF);
  assert.equal(options.scaleMode, PIXI.SCALE_MODES.LINEAR);
}
assert.equal(swaps, 1);
assert.equal(sprite.texture, textures[1]);
rig.fit(280, 312);
const target = {drawImage(...args) { draws.push(args); }};
for (const action of ["lift", "walkLeft", "walkFront", "runRight"]) {
  rig.pose(action);
  for (let i = 0; i < 60; i++) {
    const previous = sprite.texture;
    assert.equal(rig.update(16.67, {x: 140 + i, y: 120}), action);
    assert.notEqual(sprite.texture, previous);
    assert.equal(rig.drawHitMask(target, 80, 56, 280, 312), true);
    assert.deepEqual(draws.pop(), [sprite.texture.canvas, 0, 14, 80, 42]);
  }
}
assert.equal(swaps, 241);
assert.equal(textures.length, 2);
assert.equal(rig.drawHitMask(null, 80, 56, 280, 312), false);
for (let i = 0; i < 4; i++) {
  const dims = [80, 56, 280, 312];
  dims[i] = 0;
  assert.equal(rig.drawHitMask(target, ...dims), false);
}
rig.dispose();
rig.dispose();
assert.equal(rig.root.destroyed, true);
assert.ok(textures.every(t => t.destroyed));
assert.equal(rig.drawHitMask(target, 80, 56, 280, 312), false);
rig.fit(560, 468);
assert.equal(rig.update(16, null), "idle");
assert.equal(swaps, 241);
""")

    def test_fit_resizes_lazily_with_density_hysteresis(self):
        run_node(r"""
delete PIXI.MIPMAP_MODES;
delete PIXI.SCALE_MODES;
const rig = await window.createChibi();
for (const {options} of textures) {
  assert.equal(options.mipmap, 0);
  assert.equal(options.scaleMode, 1);
}
function fitAt(pixelScale, density, expectedResizes, expectedSwaps) {
  window.devicePixelRatio = 2 * pixelScale;
  rig.fit(280, 234);
  assert.equal(sprite.texture.canvas.width, density * 560);
  assert.equal(sprite.scale.x, 1 / density);
  assert.equal(resizes.length, expectedResizes);
  assert.equal(swaps, expectedSwaps);
}
rig.fit(0, 234);
rig.fit(280, 0);
fitAt(.79, 2, 1, 2);
assert.equal(resizes[0], sprite.texture.canvas);
assert.equal(textures[1].canvas.width, 560);
rig.update(16, null);
assert.equal(resizes[1], sprite.texture.canvas);
for (const s of [.77, .79, .78, .76, .74]) fitAt(s, 2, 2, 3);
fitAt(.739, 1, 3, 4);
rig.update(16, null);
for (const s of [.79, .77, .78, .80]) fitAt(s, 1, 4, 5);
fitAt(.801, 2, 5, 6);
""")

    def test_form_switch_and_forced_masks_use_current_2d_frame(self):
        run_node(RENDERER + r"""
assert.equal(renders, 0);
assert.equal(state.hitMaskVersion, 1);
assert.equal(draws.length, 1);
assert.deepEqual(draws[0], [sprite.texture.canvas, 8, 0, 64, 56]);
const expected = Buffer.alloc(560);
expected.fill(255, 0, 10);
assert.deepEqual({...api.getHitMask()}, {
  cols: 80, rows: 56, stageWidth: 700, stageHeight: 468,
  bits: expected.toString("base64"), opaqueRatio: 80 / 4480, version: 1,
});
assert.equal(reads, 1);
const drawHitMask = rig.drawHitMask;
let samples = 0;
rig.drawHitMask = (...args) => { samples++; return drawHitMask(...args); };
for (let i = 1; i <= 10; i++) {
  tick();
  const mask = api.getHitMask(true);
  assert.equal(samples, i);
  assert.equal(mask.version, i + 1);
  assert.equal(state.hitMaskVersion, mask.version);
  assert.equal(mask.bits, expected.toString("base64"));
  assert.deepEqual(draws[i], [sprite.texture.canvas, 8, 0, 64, 56]);
  assert.notEqual(draws[i][0], draws[i - 1][0]);
}
const cached = api.getHitMask();
rig.drawHitMask = () => false;
assert.equal(api.getHitMask(true), cached);
assert.equal(reads, 11);
assert.equal(draws.length, 11);
assert.equal(renders, 0);
""")

    def test_repeated_persistent_moods_skip_work_but_wake_stopped_ticker(self):
        run_node(RENDERER + r"""
const pose = rig.pose;
let poses = 0;
rig.pose = name => { poses++; pose(name); };
for (const action of ["lift", "walkLeft", "walkFront", "runRight"]) {
  assert.equal(api.setMood(action), true);
  const count = poses;
  const version = api.getHitMask(true).version;
  for (let i = 0; i < 5; i++) {
    assert.equal(api.setMood(action), true);
    tick();
    now += 200;
    app.renderer.emit("postrender");
  }
  assert.equal(poses, count);
  assert.equal(state.hitMaskVersion, version);
}
app.ticker.stop();
assert.equal(api.setMood("runRight"), true);
assert.equal(app.ticker.started, true);
api.setPaused(true);
assert.equal(api.setMood("runRight"), true);
assert.equal(state.paused, false);
assert.equal(app.ticker.started, true);
const before = poses;
api.setMood("happy");
api.setMood("happy");
assert.equal(poses, before + 2);
assert.equal(renders, 0);
""")
