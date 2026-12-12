"use strict";

// Runs the real memory.js with a deterministic DOM/RAF, without browser dependencies.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {performance} = require("node:perf_hooks");
const source = fs.readFileSync(process.argv[2] === "--benchmark" && process.argv[3]
  ? path.resolve(process.argv[3]) : path.join(__dirname, "../src/fireflyccw/conversation/web/memory.js"), "utf8");
const apiReturn = "  return {init, context, openChat, closeChat, refreshGraph, refreshWriting, setWritingOpen};";
assert.ok(source.includes(apiReturn));
const instrumented = source.replace(apiReturn, `
  window.graphTest = {
    tick, draw,
    get graph() { return graph; },
    get index() { return typeof nodeById === "undefined" ? null : nodeById; },
    get repulsionVisits() { return repulsionVisits; },
    get selected() { return selected; },
    get drag() { return drag; },
    get pan() { return pan; },
    get scale() { return scale; }
  };
${apiReturn}`);

function fixture(count, edgeCount = count * 3) {
  return {
    nodes: Array.from({length: count}, (_, i) => ({
      id: i + 1, label: `node-${i + 1}`, node_type: i % 2 ? "event" : "entity",
      strength: .5, status: "active", pinned: i === 0,
      x: 80 + (i * 137 % 640), y: 60 + (i * 83 % 480), vx: 0, vy: 0,
    })),
    edges: Array.from({length: edgeCount}, (_, i) => ({
      id: i + 1, source_id: i % count + 1,
      target_id: (i % count + 1 + Math.floor(i / count)) % count + 1,
      weight: .5, relation: "related",
    })),
    stats: {nodes: count, edges: edgeCount}, conflicts: [],
  };
}

function harness(data = fixture(1, 0), observeResize = false) {
  let clock = 0, nextId = 0, draws = 0, maps = 0, changed;
  const observers = [];
  const raf = new Map(), elements = new Map(), listeners = {}, reads = [], pending = [];
  const labels = new Map();
  const ctx = {
    setTransform() {}, clearRect() { draws++; labels.clear(); },
    save() {}, restore() {}, translate() {}, scale() {}, beginPath() {}, arc() {},
    fill() {}, stroke() {}, moveTo() {}, lineTo() {}, closePath() {}, quadraticCurveTo() {},
    roundRect() {}, setLineDash() {}, fillRect() {},
    fillText(text, x, y) { labels.set(text, {x, y}); },
    measureText(text) { return {width: String(text).length * 7}; },
    createRadialGradient() { return {addColorStop() {}}; },
    createLinearGradient() { return {addColorStop() {}}; },
  };
  class Element {
    constructor() {
      this.value = ""; this.checked = false; this.hidden = false; this.dataset = {};
      this.children = []; this.clientWidth = 800; this.clientHeight = 600;
      this.classes = new Set();
      this.classList = {
        add: name => this.classes.add(name),
        remove: name => this.classes.delete(name),
        toggle: (name, force = !this.classes.has(name)) => {
          if (force) this.classes.add(name); else this.classes.delete(name);
          return force;
        },
      };
    }
    getBoundingClientRect() { return {left: 0, top: 0, width: this.clientWidth, height: this.clientHeight}; }
    getContext() { return ctx; }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute() {}
    setPointerCapture(id) { this.captured = id; }
    releasePointerCapture() { this.captured = null; }
  }
  const $ = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const canvas = $("chat-memory-canvas");
  canvas.parentElement = new Element();
  const window = {
    devicePixelRatio: 1, addEventListener: (name, fn) => listeners[name] = fn,
    matchMedia: () => ({matches: false}),
  };
  if (observeResize) window.ResizeObserver = class {
    constructor(callback) { this.callback = callback; observers.push(this); }
    observe(target) { this.target = target; }
  };
  vm.runInNewContext(instrumented, {
    window, document: {getElementById: $, createElement: () => new Element(),
      querySelectorAll: () => [], documentElement: new Element(), body: new Element()},
    getComputedStyle: () => ({getPropertyValue: () => "#fff"}),
    Map: class extends Map { constructor(...args) { super(...args); maps++; } },
    requestAnimationFrame: fn => { const id = ++nextId; raf.set(id, fn); return id; },
    cancelAnimationFrame: id => raf.delete(id),
  }, {filename: "memory.js"});
  const bridge = {
    changed: {connect: fn => changed = fn},
    chatGraph: (dormant, callback) => {
      reads.push(dormant);
      const reply = () => callback(JSON.stringify({ok: true, graph: data}));
      if (h.defer) pending.push(reply); else reply();
    },
    chatNodeSources: (id, callback) => callback('{"ok":true,"sources":[]}'),
    chatPreviewRecall: (query, callback) => callback(JSON.stringify({
      ok: true, preview: {nodes: [{id: 1, score: .9}], trace: {traversed_edges: [1]}},
    })),
  };
  const h = {
    $, canvas, listeners, reads, labels, pending, observers, api: window.FireflyMemory, state: window.graphTest,
    get draws() { return draws; }, get maps() { return maps; }, get queued() { return raf.size; },
    setData(value) { data = value; },
    notify(kind = "chat") { changed(kind); },
    step() {
      clock += 32;
      const callbacks = [...raf.values()]; raf.clear();
      callbacks.forEach(fn => fn(clock));
      assert.ok(raf.size <= 1, "only one RAF may be pending");
    },
    settle(limit = 2000) {
      let frames = 0;
      while (raf.size && frames < limit) { h.step(); frames++; }
      assert.equal(raf.size, 0, `graph did not settle in ${limit} frames`);
      return frames;
    },
  };
  h.api.init(bridge, {state: {mode: "chat"}});
  return h;
}

function centered(h) {
  h.state.graph.nodes.forEach(n => { n.x = 400; n.y = 292; n.vx = n.vy = 0; });
}
function event(x, y, offsets = null) { return {clientX: x, clientY: y, pointerId: 1, preventDefault() {}, ...(offsets || {})}; }
function edgeVisits(h) {
  const edges = h.state.graph.edges;
  let visits = 0, finds = 0;
  const nodes = h.state.graph.nodes, find = nodes.find;
  nodes.find = function (...args) { finds++; return find.apply(this, args); };
  edges[Symbol.iterator] = function* () { for (let i = 0; i < this.length; i++) { visits++; yield this[i]; } };
  try {
    h.state.tick();
    const tickVisits = visits;
    h.state.draw();
    return {tickVisits, drawVisits: visits - tickVisits, finds};
  } finally {
    delete edges[Symbol.iterator]; delete nodes.find;
  }
}

const tests = {
  containerResize() {
    const h = harness(fixture(1, 0), true), c = h.canvas, box = c.parentElement;
    assert.equal(h.observers.length, 1);
    const observer = h.observers[0];
    assert.equal(observer.target, box, "observe the container, not the canvas");
    const notify = () => observer.callback([{target: box, contentRect: box.getBoundingClientRect()}]);
    h.api.openChat(); notify(); h.settle();
    let draws = h.draws;
    notify(); assert.equal(h.queued, 0); assert.equal(h.draws, draws);
    for (const [width, height] of [[650, 600], [650, 420]]) {
      box.clientWidth = c.clientWidth = width; box.clientHeight = c.clientHeight = height;
      notify();
      assert.equal(h.queued, 1, "container-only resize wakes a settled graph");
      assert.equal(c.width, width); assert.equal(c.height, height);
      assert.ok(h.draws > draws);
      // Canvas fitting may cause another observer delivery at the same size.
      draws = h.draws; notify(); assert.equal(h.draws, draws); assert.equal(h.queued, 1);
      const n = h.state.graph.nodes[0]; n.x = width / 2; n.y = (height - 16) / 2; n.vx = n.vy = 0;
      notify(); h.settle();
      assert.equal(h.queued, 0, "duplicate notifications must not reset stability");
      draws = h.draws; notify(); assert.equal(h.draws, draws); assert.equal(h.queued, 0);
    }
    h.api.closeChat();
    box.clientWidth = c.clientWidth = 500; notify();
    assert.equal(h.queued, 0); assert.equal(h.draws, draws, "hidden resize must not render");
    h.api.openChat(); assert.equal(c.width, 500); assert.equal(h.queued, 1); h.settle();
    const fallback = harness(); fallback.api.openChat(); fallback.settle();
    fallback.listeners.resize(); assert.equal(fallback.queued, 1); fallback.settle();
  },
  settling() {
    const h = harness(); h.api.openChat(); centered(h);
    h.step();
    assert.equal(h.queued, 1, "one quiet frame must not stop RAF");
    for (let i = 0; i < 9; i++) h.step();
    h.state.graph.nodes[0].x += 30; h.state.graph.nodes[0].y += 12; h.api.refreshGraph();
    const before = h.draws; h.settle();
    assert.equal(h.queued, 0); assert.ok(h.draws > before, "draw the final settling frame");
    assert.equal(h.labels.get("node-1").x, h.state.graph.nodes[0].x);
    const idleDraws = h.draws; for (let i = 0; i < 100; i++) h.step();
    assert.equal(h.draws, idleDraws, "idle graph must not draw");
    for (const data of [fixture(0, 0), fixture(30)]) {
      const other = harness(data); other.api.openChat(); other.settle();
    }
    const tiny = harness(); tiny.canvas.clientWidth = tiny.canvas.clientHeight = 0;
    tiny.api.openChat(); tiny.settle();
    tiny.canvas.clientWidth = 800; tiny.canvas.clientHeight = 600;
    tiny.listeners.resize(); assert.equal(tiny.queued, 1); tiny.settle();
  },
  wake() {
    const h = harness(); h.api.openChat(); h.settle();
    const actions = [
      () => h.notify(), () => h.notify("context"),
      () => h.api.refreshGraph(),
      () => { h.canvas.clientWidth = 700; h.listeners.resize(); },
      () => h.$("chat-memory-zoom").onclick(),
      () => { h.$("chat-memory-type").value = "entity"; h.$("chat-memory-type").onchange(); },
      () => { h.$("chat-memory-type").value = ""; h.$("chat-memory-type").onchange(); },
      () => { h.$("chat-memory-dormant").checked = true; h.$("chat-memory-dormant").onchange(); },
      () => { h.api.closeChat(); h.api.openChat(); },
    ];
    for (const action of actions) {
      action(); assert.equal(h.queued, 1, "event must wake RAF"); h.settle();
    }
    assert.equal(h.reads.at(-1), true);
    h.notify(); h.notify(); h.listeners.resize(); assert.equal(h.queued, 1);
    h.api.closeChat(); assert.equal(h.queued, 0);
    h.listeners.resize(); h.notify(); assert.equal(h.queued, 0, "hidden graph stays asleep");
    h.defer = true; h.api.openChat(); h.api.closeChat(); h.pending.shift()();
    assert.equal(h.queued, 0, "late data callback must not wake a closed graph");
    h.api.openChat(); h.pending.shift()(); h.settle();
  },
  shiftedCanvasHitCoordinates() {
    const h = harness(); h.api.openChat(); h.settle();
    const node = h.state.graph.nodes[0], c = h.canvas;
    c.onpointermove(event(760, 560, {offsetX: node.x, offsetY: node.y}));
    assert.equal(h.state.selected, null);
    assert.ok(c.classes.has("hovering"), "hit testing must use canvas-local coordinates when the page scrolls");
    c.onpointerdown(event(760, 560, {offsetX: node.x, offsetY: node.y}));
    c.onpointerup(event(760, 560, {offsetX: node.x, offsetY: node.y}));
    assert.equal(h.state.selected.id, node.id);
    h.settle();
  },
  interaction() {
    const h = harness(); h.api.openChat(); h.settle();
    const n = h.state.graph.nodes[0], c = h.canvas;
    const hoverDraws = h.draws;
    c.onpointermove(event(n.x, n.y)); assert.ok(c.classes.has("hovering"));
    assert.equal(h.draws, hoverDraws, "pointermove must defer drawing to the shared RAF");
    assert.equal(h.queued, 1); h.settle(); assert.ok(h.draws > hoverDraws);
    c.onpointerleave(); assert.ok(!c.classes.has("hovering")); h.settle();
    c.onpointerdown(event(n.x, n.y)); assert.equal(h.queued, 1);
    c.onpointerup(event(n.x, n.y)); assert.equal(h.state.selected.id, n.id); h.settle();
    c.onpointerdown(event(n.x, n.y));
    c.onpointermove(event(200, 180));
    for (let i = 0; i < 20; i++) h.step();
    assert.equal(n.x, 200); assert.equal(n.y, 180); assert.equal(h.queued, 1);
    h.notify(); assert.equal(h.state.drag.node, h.state.graph.nodes[0], "drag follows refreshed object");
    c.onpointerup(event(200, 180)); h.settle();
    assert.notEqual(h.state.graph.nodes[0].x, 200, "release resumes layout even for pinned nodes");
    c.onpointerdown(event(5, 5)); c.onpointermove(event(25, 35));
    assert.equal(h.state.pan.x, 20); assert.equal(h.state.pan.y, 30);
    c.onpointerup(event(25, 35)); h.settle();
    c.onwheel({...event(25, 35), deltaY: -1}); assert.equal(h.state.scale, 1.1);
    h.$("chat-memory-reset").onclick(); assert.equal(h.state.scale, 1); assert.equal(h.state.pan.x, 0);
    const current = h.state.graph.nodes[0];
    c.onpointerdown(event(current.x, current.y)); c.onpointercancel(event(current.x, current.y));
    assert.equal(h.state.drag, null); assert.ok(!c.parentElement.classes.has("dragging")); h.settle();
    h.$("chat-memory-query").value = "node";
    const before = h.draws; h.$("chat-memory-recall").onclick(); assert.ok(h.draws > before);
    h.$("chat-memory-query").value = ""; h.$("chat-memory-query").oninput();
    h.$("chat-memory-paths").checked = true; h.$("chat-memory-paths").onchange();
    assert.equal(h.labels.get("node-1").x, h.state.graph.nodes[0].x);
  },
  index() {
    const h = harness(fixture(4)); h.api.openChat();
    const index = h.state.index, maps = h.maps;
    assert.equal(index.size, 4);
    const visits = edgeVisits(h);
    assert.deepEqual(visits, {tickVisits: 12, drawVisits: 12, finds: 0});
    for (let i = 0; i < 10; i++) { h.state.tick(); h.state.draw(); }
    assert.equal(h.maps, maps, "no per-frame Map allocation");
    const old = h.state.graph.nodes[0], x = old.x;
    h.api.refreshGraph(); assert.equal(h.state.index, index); assert.equal(h.state.graph.nodes[0].x, x);
    assert.notEqual(index.get(old.id), old, "index points at new bridge objects");
    h.$("chat-memory-type").value = "entity"; h.$("chat-memory-type").onchange();
    assert.equal(index.size, 2); assert.equal(index.has(2), false);
    assert.deepEqual(edgeVisits(h), {tickVisits: 12, drawVisits: 12, finds: 0});
    h.setData(fixture(0, 0)); h.notify(); assert.equal(index.size, 0); h.settle();
    for (const count of [10, 50, 100]) {
      const other = harness(fixture(count, 100)); other.api.openChat();
      assert.deepEqual(edgeVisits(other), {tickVisits: 100, drawVisits: 100, finds: 0});
    }
  },
  forces() {
    const data = fixture(3, 0);
    data.nodes.forEach((n, i) => { n.x = 250 + i * 130; n.y = 210 + i * 70; });
    data.edges = [
      {source_id: 1, target_id: 2, weight: .7},
      {source_id: 2, target_id: 3, weight: .3},
      {source_id: 1, target_id: 1, weight: .8},
      {source_id: 3, target_id: 999, weight: .6},
    ];
    const expected = data.nodes.map(a => {
      const degree = 2, maxDegree = 2, width = 800, height = 600, cx = 400, cy = 292, limit = 258;
      const dx0 = cx - a.x, dy0 = cy - a.y, distance0 = Math.max(1, Math.hypot(dx0, dy0));
      const targetRadius = 600 * (.13 + (1 - degree / maxDegree) * .20), radial = (distance0 - targetRadius) * .0042;
      let fx = dx0 / distance0 * radial, fy = dy0 / distance0 * radial;
      const sectorRadius = targetRadius * .82, sx = cx - a.x, sy = cy - sectorRadius - a.y;
      fx += sx * .0014 + (a.id === 1 ? dx0 * .0014 : 0); fy += sy * .0014 + (a.id === 1 ? dy0 * .0014 : 0);
      if (distance0 > limit) { const soft = (distance0 - limit) * .006; fx += dx0 / distance0 * soft; fy += dy0 / distance0 * soft; }
      for (const b of data.nodes) {
        if (a === b) continue;
        const dx = a.x - b.x, dy = a.y - b.y, distance = Math.max(1, Math.hypot(dx, dy));
        const ux = dx / distance, uy = dy / distance, repel = 720 / Math.max(360, distance * distance);
        fx += ux * repel; fy += uy * repel;
      }
      for (const edge of data.edges) {
        if (edge.source_id === edge.target_id) continue;
        const id = edge.source_id === a.id ? edge.target_id : edge.target_id === a.id ? edge.source_id : null;
        const b = data.nodes.find(n => n.id === id); if (!b) continue;
        const dx = b.x - a.x, dy = b.y - a.y, distance = Math.max(1, Math.hypot(dx, dy));
        const ideal = 108 - Math.max(0, Math.min(1, edge.weight || .5)) * 24;
        const pull = (distance - ideal) * .008 * (.65 + (edge.weight || .5) * .35);
        fx += dx / distance * pull; fy += dy / distance * pull;
      }
      const vx = Math.max(-7, Math.min(7, fx * .82)), vy = Math.max(-7, Math.min(7, fy * .82));
      return {id: a.id, x: a.x + vx, y: a.y + vy, vx, vy};
    });
    for (const reverse of [false, true]) {
      const copy = structuredClone(data); if (reverse) copy.nodes.reverse();
      const h = harness(copy); h.api.openChat();
      const delta = h.state.tick();
      for (const actual of h.state.graph.nodes) {
        const wanted = expected.find(n => n.id === actual.id);
        for (const key of ["x", "y", "vx", "vy"]) assert.ok(Math.abs(actual[key] - wanted[key]) < 1e-9, key);
      }
      assert.ok(Math.abs(delta - Math.max(...expected.map(n => Math.hypot(n.vx, n.vy)))) < 1e-9);
    }
    const h = harness(data); h.api.openChat();
    const held = h.state.graph.nodes[0], neighbor = h.state.graph.nodes[1], previous = neighbor.x;
    h.canvas.onpointerdown(event(held.x, held.y)); h.state.tick();
    assert.equal(held.x, data.nodes[0].x); assert.notEqual(neighbor.x, previous);
    const organic = harness(fixture(26)); organic.api.openChat(); organic.settle();
    const edgeLocked = organic.state.graph.nodes.filter(n => n.x < 4 || n.x > 796 || n.y < 4 || n.y > 596).length;
    assert.ok(edgeLocked < 13, `too many nodes on rectangular boundary: ${edgeLocked}`);
  }
};

function benchmark() {
  const rows = [];
  for (const count of [100, 300, 600]) {
    const h = harness(fixture(count)); h.api.openChat();
    const accesses = edgeVisits(h), maps = h.maps;
    for (let i = 0; i < 20; i++) h.state.tick();
    const timings = [];
    for (let run = 0; run < 5; run++) {
      const start = performance.now();
      for (let i = 0; i < 20; i++) h.state.tick();
      timings.push((performance.now() - start) / 20);
    }
    for (let i = 0; i < 20; i++) h.state.draw();
    rows.push({nodes: count, edges: count * 3,
      median_tick_ms: +timings.sort((a, b) => a - b)[2].toFixed(4),
      repulsion_visits: h.state.repulsionVisits,
      ...accesses, maps_in_20_draws: h.maps - maps});
  }
  const h = harness(); h.api.openChat(); centered(h);
  const before = h.draws;
  for (let i = 0; i < 600; i++) h.step();
  const idle = {callbacks_offered: 600, draws: h.draws - before, pending_raf: h.queued};
  console.log(JSON.stringify({node: process.version, frame_interval_ms: 32, rows, idle}, null, 2));
}

if (process.argv[2] === "--benchmark") benchmark();
else {
  const names = process.argv[2] ? [process.argv[2]] : Object.keys(tests);
  for (const name of names) { assert.ok(tests[name], name); tests[name](); console.log(`PASS ${name}`); }
}
