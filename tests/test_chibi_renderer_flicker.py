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
    if (options?.willReadFrequently) {
      maskCtx.canvas = this;
      return maskCtx;
    }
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
    scale = {x: 1, y: 1, set(x, y = x) { this.x = x; this.y = y; }};
    addChild(child) { return sprite = child; }
    destroy(options) { this.destroyed = options.children; }
  },
  Sprite: class {
    constructor(texture) { this.current = texture; }
    scale = {set(x, y = x) { this.x = x; this.y = y; }};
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
    const canvas = ctx.canvas, sx = canvas.width / 560, sy = canvas.height / 468;
    checkBack(canvas);
    assert.equal(canvas.phase, "cleared");
    assert.deepEqual(ctx.transform, [sx, 0, 0, sy, canvas.width / 2, 256 * sy]);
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
let renders = 0, reads = 0, rig, tick, applicationOptions;
const frameFetches = [], pendingFetches = [];
const frame = new Uint8ClampedArray(80 * 56 * 4);
for (let i = 0; i < 80; i++) frame[4 * i + 3] = 255;
const maskCtx = {
  save() {},
  restore() {},
  setTransform() {},
  translate() {},
  scale() {},
  clearRect() {},
  drawImage(...args) { draws.push(args); },
  getImageData() {
    reads++;
    const size = (this.canvas?.width || 80) * (this.canvas?.height || 56) * 4;
    if (size === frame.length) return {data: frame};
    const data = new Uint8ClampedArray(size);
    for (let i = 3; i < size; i += 4) data[i] = 255;
    return {data};
  },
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
PIXI.Application = function(options) { applicationOptions = options; return app; };
function fetchStub(url, options) {
  if (url === "/api/live2d/config") {
    return Promise.resolve({ok: true, json: async () => ({
      enabled: true, motionGroups: {}, chibiFrameToken: "frame token",
    })});
  }
  frameFetches.push({url, options});
  return new Promise(resolve => pendingFetches.push(resolve));
}
const createChibi = window.createChibi;
window.createChibi = async () => (rig = await createChibi());
context.fetch = fetchStub;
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
assert.equal(swaps, 242);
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
assert.equal(swaps, 242);
""")

    def test_fit_sizes_canvas_to_exact_physical_pixels_with_lazy_back_buffer_resize(self):
        run_node(r"""
delete PIXI.MIPMAP_MODES;
delete PIXI.SCALE_MODES;
const rig = await window.createChibi();
for (const {options} of textures) {
  assert.equal(options.mipmap, 0);
  assert.equal(options.scaleMode, 1);
}
rig.fit(0, 234);
rig.fit(280, 0);
assert.equal(resizes.length, 0);
assert.equal(swaps, 1);

// Small taskbar-sized chibi at 1.5x DPR renders 1:1 to physical pixels (no >2x downscale aliasing).
window.devicePixelRatio = 1.5;
rig.fit(120, 84);
assert.equal(sprite.texture.canvas.width, 151);
assert.equal(sprite.texture.canvas.height, 126);
assert.equal(sprite.scale.x, 560 / 151);
assert.equal(sprite.scale.y, 468 / 126);
assert.ok(Math.abs(rig.root.scale.x * sprite.scale.x * 1.5 - 1) < 1e-12);
assert.ok(Math.abs(rig.root.scale.y * sprite.scale.y * 1.5 - 1) < 1e-12);
assert.ok(Number.isInteger(Math.round(rig.root.x * 1.5 * 1e6) / 1e6));
assert.ok(Number.isInteger(Math.round(rig.root.y * 1.5 * 1e6) / 1e6));
assert.equal(resizes.length, 1);
assert.equal(resizes[0], sprite.texture.canvas);
assert.equal(textures[1].canvas.width, 560, "inactive back buffer resizes lazily on next update");
assert.equal(swaps, 2);

// Next animation tick resizes the second slot lazily without mutating the displayed front buffer.
rig.update(16, null);
assert.equal(resizes.length, 2);
assert.equal(resizes[1], sprite.texture.canvas);
assert.equal(swaps, 3);

// Repeated fit at the same physical pixel size skips redundant redraw/resize.
rig.fit(120, 84);
assert.equal(resizes.length, 2);
assert.equal(swaps, 3);

// Huge display scale caps canvas at 2x master resolution (1120x936) while filling stage.
window.devicePixelRatio = 2;
rig.fit(900, 630);
assert.equal(sprite.texture.canvas.width, 1120);
assert.equal(sprite.texture.canvas.height, 936);
assert.equal(sprite.scale.x, 0.5);
assert.equal(sprite.scale.y, 0.5);
assert.equal(rig.root.scale.x, 630 / 468);
assert.equal(resizes.length, 3);
assert.equal(swaps, 4);
""")

    def test_draw_to_canvas_uses_completed_front_frame_and_mirroring(self):
        run_node(r"""
const rig = await window.createChibi();
rig.fit(280, 312);
const operations = [];
const target = {
  save() { operations.push(["save"]); },
  setTransform(...args) { operations.push(["setTransform", ...args]); },
  clearRect(...args) { operations.push(["clearRect", ...args]); },
  translate(...args) { operations.push(["translate", ...args]); },
  scale(...args) { operations.push(["scale", ...args]); },
  drawImage(...args) { operations.push(["drawImage", ...args]); },
  restore() { operations.push(["restore"]); },
};
assert.equal(rig.drawToCanvas(target, 320, 224, 280, 312), true);
assert.deepEqual(operations, [
  ["save"], ["setTransform", 1, 0, 0, 1, 0, 0], ["clearRect", 0, 0, 320, 224],
  ["drawImage", sprite.texture.canvas, 0, 56, 320, 168], ["restore"],
]);
operations.length = 0;
assert.equal(rig.drawToCanvas(target, 320, 224, 280, 312, true), true);
assert.deepEqual(operations, [
  ["save"], ["setTransform", 1, 0, 0, 1, 0, 0], ["clearRect", 0, 0, 320, 224],
  ["translate", 320, 0], ["scale", -1, 1],
  ["drawImage", sprite.texture.canvas, 0, 56, 320, 168], ["restore"],
]);
rig.dispose();
assert.equal(rig.drawToCanvas(target, 320, 224, 280, 312), false);
""")

    def test_renderer_preserves_drawing_buffer(self):
        run_node(RENDERER + r"""
assert.equal(applicationOptions.preserveDrawingBuffer, true);
assert.equal(applicationOptions.autoDensity, true);
assert.equal(applicationOptions.resolution, 1);
""")

    def test_renderer_tracks_high_dpi_and_monitor_scale_changes(self):
        run_node(r"""
window.devicePixelRatio = 1.5;
stage.clientWidth = 430;
stage.clientHeight = 301;
const mediaQueries = [];
window.matchMedia = query => {
  const listeners = new Set();
  const mq = {
    media: query,
    addEventListener(type, fn) { if (type === "change") listeners.add(fn); },
    removeEventListener(type, fn) { if (type === "change") listeners.delete(fn); },
    fire() { for (const fn of [...listeners]) fn(); },
    get listenerCount() { return listeners.size; },
  };
  mediaQueries.push(mq);
  return mq;
};
let observerCb = null;
context.ResizeObserver = class {
  constructor(fn) { observerCb = fn; }
  observe() {}
  disconnect() {}
};
const rendererResizes = [];
""" + RENDERER.replace(
            "PIXI.Application = function(options) { applicationOptions = options; return app; };",
            r"""app.renderer.resize = function(w, h) {
  this.width = Math.round(w * this.resolution);
  this.height = Math.round(h * this.resolution);
  rendererResizes.push([w, h, this.resolution, this.width, this.height]);
};
PIXI.Application = function(options) {
  applicationOptions = options;
  app.renderer.resolution = options.resolution;
  app.renderer.width = Math.round(stage.clientWidth * options.resolution);
  app.renderer.height = Math.round(stage.clientHeight * options.resolution);
  return app;
};""",
        ) + r"""
assert.equal(applicationOptions.resolution, 1.5);
assert.equal(applicationOptions.autoDensity, true);
assert.equal(rendererResizes.length, 0, "initial fit skips redundant resize when resolution and size already match");
assert.equal(sprite.texture.canvas.width, 540, "chibi matches exact physical pixel width at 430x301 @ 1.5x");
assert.equal(sprite.texture.canvas.height, 452, "chibi matches exact physical pixel height at 430x301 @ 1.5x");
assert.equal(mediaQueries.length, 1);
assert.equal(mediaQueries[0].media, "(resolution: 1.5dppx)");
assert.equal(mediaQueries[0].listenerCount, 1);

// Dragged to a 100% DPI monitor with identical CSS dimensions: matchMedia fires fit().
window.devicePixelRatio = 1;
mediaQueries[0].fire();
assert.equal(mediaQueries[0].listenerCount, 0);
assert.equal(mediaQueries.length, 2);
assert.equal(mediaQueries[1].media, "(resolution: 1dppx)");
assert.equal(mediaQueries[1].listenerCount, 1);
assert.equal(app.renderer.resolution, 1);
assert.deepEqual(rendererResizes, [[430, 301, 1, 430, 301]]);
assert.equal(sprite.texture.canvas.width, 360, "chibi matches exact 1x physical pixel width at 430x301 @ 1x");
assert.equal(sprite.texture.canvas.height, 301);

// Resized via ResizeObserver on a 200% DPI monitor while paused: updates resolution, size, and repaints once.
api.setPaused(true);
const rendersBefore = renders;
window.devicePixelRatio = 2;
stage.clientWidth = 500;
stage.clientHeight = 350;
observerCb();
assert.equal(app.renderer.resolution, 2);
assert.deepEqual(rendererResizes.at(-1), [500, 350, 2, 1000, 700]);
assert.equal(renders, rendersBefore + 1);
assert.equal(sprite.texture.canvas.width, 838);
assert.equal(sprite.texture.canvas.height, 700);

// Disposal unregisters the active matchMedia listener.
api.dispose();
assert.equal(mediaQueries[1].listenerCount, 0);
mediaQueries[1].fire();
assert.equal(rendererResizes.length, 2);
""")

    def test_chibi_frame_stream_is_immediate_single_flight_and_stoppable(self):
        run_node(RENDERER + r"""
assert.equal(frameFetches.length, 0);
assert.equal(api.setChibiFrameStream(42, 320, 224), true);
assert.equal(frameFetches.length, 1);
assert.equal(frameFetches[0].url,
  "/api/chibi/frame?stream=42&w=320&h=224&token=frame%20token");
assert.equal(frameFetches[0].options.method, "POST");
assert.equal(frameFetches[0].options.headers["Content-Type"], "application/octet-stream");
assert.equal(frameFetches[0].options.body.byteLength, 320 * 224 * 4);
tick();
assert.equal(frameFetches.length, 1, "an unresolved upload blocks the next tick");
pendingFetches.shift()({ok: true});
await new Promise(resolve => setImmediate(resolve));
tick();
assert.equal(frameFetches.length, 2, "the next completed tick uploads after resolution");
assert.equal(frameFetches[1].options.body.byteLength, 320 * 224 * 4);
assert.equal(api.setChibiFrameStream(0), false);
tick();
assert.equal(frameFetches.length, 2);
assert.equal(api.setForm("live2d"), true);
tick();
assert.equal(frameFetches.length, 2);
api.dispose();
assert.equal(api.setChibiFrameStream(42, 320, 224), false);
assert.equal(frameFetches.length, 2);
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
