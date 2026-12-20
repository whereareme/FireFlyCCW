"""Exercise the wardrobe's real mesh submissions without a GPU or a model download."""

import subprocess
from pathlib import Path

import pytest


WEB = Path(__file__).resolve().parents[1] / "src/fireflyccw/live2d/web"


@pytest.mark.parametrize("script", ["fabric.js", "wardrobe.js", "renderer.js"])
def test_wardrobe_syntax(script):
    subprocess.run(["node", "--check", script], cwd=WEB, check=True)


def run_node(body):
    result = subprocess.run(
        ["node"], cwd=WEB, input=HARNESS + body, encoding="utf-8", capture_output=True
    )
    assert result.returncode == 0, result.stderr


HARNESS = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
global.window = global;
const copies = [], fills = [];
let repacked = true;
const ctx = new Proxy({
  drawImage(...args) { copies.push(args); },
  fill(path) { fills.push(path); },
  createLinearGradient: () => ({addColorStop() {}}),
  createRadialGradient: () => ({addColorStop() {}}),
  getImageData: () => ({data:[0, 0, 0, repacked ? 255 : 0]}),
}, {get: (target, name) => target[name] ?? (() => {})});
global.Path2D = class { constructor(path) { this.path = path; } };
global.document = {createElement: () => ({getContext: () => ctx})};
function texture({width = 1254, height = 1254} = {}) {
  return {width, height, destroy() {}, baseTexture: {resource: {source: {width, height}}, setStyle() {}}};
}
global.PIXI = {Texture: {from: texture}, SCALE_MODES: {}, MIPMAP_MODES: {}};
vm.runInThisContext(fs.readFileSync("fabric.js", "utf8"));
// Expose the live pose and sampler only inside this VM, without a browser debug API.
const wardrobe = fs.readFileSync("wardrobe.js", "utf8");
vm.runInThisContext(wardrobe.replace("enable(on) {",
  "armPoint, armRows, get arms() { return arms; }, enable(on) {"));
"""


def test_continuous_arm_architecture_contract_and_all_body_moods():
    source = (WEB / "wardrobe.js").read_text(encoding="utf-8")
    assert "const sleeveUpper" in source
    assert "const sleeveLower" in source
    assert "const sleeveFull" in source
    assert "const neckAnchor = rotate(neck, sign * (side ? 40 : 49), 28 * breath, torsoTilt)" in source
    assert "0.46 + v * 0.54" in source
    assert "elbowCap" not in source
    assert "26 * hang * (2 - hang)" not in source
    run_node(MESHES + r"""
const moods = [
  {118:1,126:1}, {115:1,130:1}, {118:1,103:1}, {74:1,78:1},
  {118:1,126:1}, {118:1,126:1}, {118:1,126:1}, {118:1,126:1},
  {118:1,81:1}, {90:1,103:1}, {94:1,99:1}, {118:1,126:1}, {115:1,130:1},
];
for (const name of Object.keys(fireflyOutfits)) {
  const outfit = rig(name, true, false, true);
  outfit.enable(true);
  for (const values of moods) {
    const calls = render(values, 33);
    assert(calls.some(c => c.layer === 106), name + " missing rear arm layer");
    assert(calls.every(c => c.xy.every(Number.isFinite)), name + " non-finite arm vertices");
  }
  outfit.enable(false);
  outfit.dispose();
}
""")


def test_fabric_and_spring_contracts():
    run_node(r"""
const atlas = texture();
assert.deepEqual(Object.keys(fireflyOutfits).sort(), ["holiday", "jk", "maid", "pajamas", "spring", "winter"]);
for (const [name, base] of Object.entries(fireflyOutfits)) {
  for (repacked of [true, false]) {
    const fit = resolveOutfit(atlas, base, name);
    assert.equal(fit === base, repacked);
    fills.length = copies.length = 0;
    const fabric = makeOutfitFabric(atlas, fit, name);
    for (const region of ["shadow", "stocking", "upper", "otherSleeve"]) {
      const [x,y,w,h] = fabric[region];
      assert(x >= atlas.width && y >= 0 && x+w <= fabric.texture.width && y+h <= fabric.texture.height);
    }
    assert.deepEqual(fills.map(f => f.path), fit.collarOpening ? [fit.collarOpening] : []);
    assert(copies.every(c => c[0] === atlas.baseTexture.resource.source));
    assert.equal(copies.length, 1 + (fit.sleeve ? 2 : 0) + (fit.stocking ? 1 : 0));
    assert(fit.headScale >= .96 && fit.headScale <= 1);
    if (fit.sleeve) assert(fit.armWidth >= 82 && fit.armWidth <= 96);
  }
}
const spring = makeSpring(108, 16, .25);
const first = spring.step(.2, 16);
assert(first > 0 && first < .2);
assert.equal(spring.step(-.2, 0), first);
for (let i = 0; i < 500; ++i) {
  const value = spring.step(i % 9 ? 100 : -100, [0,16,64,300,3600000][i % 5]);
  assert(Number.isFinite(value) && Math.abs(value) <= .25);
}
assert.equal(spring.step(.2, 3600000), 0);
for (let i=0; i<100; i++) spring.step(.1, 16);
assert(Math.abs(spring.step(0, 0) - .1) < .00001);
spring.reset();
assert.equal(spring.step(.1, 0), 0);
""")


# Positions in the bundled model's 1008-unit reference space. Cubism reuses
# the same vertex arrays between frames. Keep that identity in the mock too.
MESHES = r"""
const mesh = Array.from({length:160}, (_,n) =>
  new Float32Array(({18:212,112:162,131:140})[n] || 440));
function point(n,i,x,y) { mesh[n].set([(x-800)/1008,(546-y)/1008],2*i); }
for (const p of [[109,53,749,603],[109,24,748,574],[109,59,749,633],
  [112,66,668,653],[112,21,662,739],[131,58,788,651],[131,12,849,708],
  [129,0,893,662],[129,3,634,842],[134,0,822,783],[138,1,809,783],
  [18,78,610,323],[18,29,880,292],[18,0,770,223],[16,72,692,163],[17,65,790,157],
  [69,10,960,423]]) point(...p);
for (const [n,x,y] of [[118,625,804],[126,825,768],[74,799,689],[78,710,682],
    [81,795,607],[115,706,763],[130,824,726],[90,480,649],[103,778,663],
    [94,742,666],[99,758,666]]) {
  point(n,0,x+25,y-20); point(n,1,x-25,y-20); point(n,3,x-25,y+20);
}
let opacity = {}, layer, calls = [];
const coreModel = {
  getDrawableIndex: id => Number(id.slice(7)),
  getDrawableVertices: n => mesh[n],
  getDrawableOpacity: n => opacity[n] || 0,
  getDrawableVertexUvs: n => new Float32Array([.11,.9,.1,.9,.11,.89,.1,.89]),
};
const matrix = new Float32Array(16);
const renderer = {
  getMvpMatrix: () => ({getArray: () => matrix}),
  getClippingContextBufferForMask: () => null,
  setIsCulling() {}, setClippingContextBufferForDraw() {},
  drawMesh(tex, count, size, indices, xy, uv, alpha) {
    assert(xy.every(Number.isFinite) && uv.every(Number.isFinite));
    assert(alpha >= 0 && alpha <= 1.00001);
    calls.push({tex, layer, buffer:xy, xy:Array.from(xy, v => v*1008), alpha});
  },
};
const model = {elapsedTime:0, textures:[texture({width:4096,height:4096})], internalModel:{coreModel,renderer}};
function rig(name, upgraded=true, fallback=false, isolateArms=false) {
  const main = texture(), base = fireflyOutfits[name];
  repacked = upgraded;
  const fit = {...resolveOutfit(main, base, name)};
  // Isolate hands at layer 15 from the hat and the moving pin.
  if (isolateArms) fit.hat = fit.hairpin = null;
  const textures = [main];
  if (!fallback && fit.headTexture) textures.push(texture());
  return createOutfit(model, textures, fit, name);
}
function render(values, dt=33) {
  opacity = values;
  model.elapsedTime += dt;
  calls = [];
  for (layer of [138,134,129,106,90,84,71,70,69,18,15]) {
    renderer.drawMesh(0, 6, mesh[layer].length/2, [], mesh[layer], [0,1], opacity[layer] ?? 1);
  }
  return calls;
}
"""


def test_arm_thickness_and_normal_projection_across_gestures():
    run_node(MESHES + r"""
const distance = (p,q) => Math.hypot(p[0]-q[0], p[1]-q[1]);
const area = (a,b,c) => (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0]);
for (const name of ["maid", "jk", "winter"]) {
  const gestures = [[118,[115,74,94,90]], [126,[130,78,81,99,103]]];
  if (name === "winter") {
    // In a live smile the mitten comes almost onto the shoulder-elbow axis.
    point(131,58,786,651); point(131,12,850,721);
    point(99,0,798,625); point(99,1,748,625); point(99,3,748,665);
  }
  const outfit = rig(name);
  outfit.enable(true);
  const width = fireflyOutfits[name].armWidth;
  for (const [rest, targets] of gestures) {
    for (const target of targets) {
      let previous;
      for (let step=0; step<=20; step++) {
        const t = step/20;
        render({[rest]:1-t, [target]:t}, 501);
        const arm = outfit.arms.find(a => a.side === Number(rest === 126));
        const point = (u,v) => outfit.armPoint(arm,u,v);
        const label = name+" "+rest+"->"+target+" step "+step;
        const edges = [];
        for (const v of [.25,.5,.75,1]) {
          const l = point(0,v), r = point(1,v);
          edges.push(l,r);
          // A backward three-point derivative is exact for a quadratic, even
          // at the cuff. It is independent of the renderer's normal calculation.
          const p = point(.5,v), q = point(.5,v-.01), s = point(.5,v-.02);
          const [dx,dy] = p.map((x,i) => 3*x - 4*q[i] + s[i]);
          const projected = ((r[0]-l[0])*dy - (r[1]-l[1])*dx) / Math.hypot(dx,dy);
          assert(distance(l,r) >= width*.5, label+" thin at "+v);
          assert(projected >= width*.5, label+" folded at "+v+" projection "+projected);
        }
        if (previous) assert(edges.every((p,i) => distance(p,previous[i]) < 36), label+" jump");
        previous = edges;

        // Both ends of each row must stay on the same side of the next
        // cross-section, including the inside of the tightest elbow folds.
        let a = point(0,0), b = point(1,0);
        for (let j=1; j<=outfit.armRows; j++) {
          const c = point(0,j/outfit.armRows), d = point(1,j/outfit.armRows);
          assert(Math.min(area(a,b,c),area(a,b,d),area(c,a,d),area(c,b,d)) > 0,
            label+" inverted strip at row "+j);
          a = c;
          b = d;
        }
      }
    }
  }
  outfit.enable(false);
  outfit.dispose();
}
""")


def test_arm_vertices_and_layer_weights_across_bend():
    run_node(MESHES + r"""
for (const name of ["maid", "jk"]) {
  const outfit = rig(name, true, false, true);
  outfit.enable(true);
  for (const [rest, raised] of [[126,81],[118,74],[126,78],[118,115],[126,130],[126,103],[118,94],[126,99]]) {
    let previous, lastFront = 0;
    for (let step=0; step<=20; step++) {
      const t = step/20;
      // Reset the clock to measure the exact authoring weight, without
      // letting the time filter hide a discontinuity in the deformation.
      const drawn = render({118:1,126:1,[rest]:1-t,[raised]:t}, 501)
        .filter(c => (c.layer===106 || c.layer===15) && c.buffer !== mesh[15]);
      const front = drawn.filter(c => c.layer===15).reduce((max,c)=>Math.max(max,c.alpha),0);
      assert(front >= lastFront - 1e-5);
      if (raised===115 || raised===130) assert.equal(front,0);
      else if (step===20) assert.equal(front,1);
      else if (step===10) assert(Math.abs(front-.5)<.001);
      lastFront = front;
      if (previous) {
        for (const c of drawn) {
          // A cross-dissolve may submit the same buffer in both layers.
          const candidates = previous.filter(p => p.buffer === c.buffer);
          if (!candidates.length) continue;
          const jump = Math.min(...candidates.map(p => {
            let max=0;
            for(let i=0;i<c.xy.length;i+=2)
              max=Math.max(max,Math.hypot(c.xy[i]-p.xy[i],c.xy[i+1]-p.xy[i+1]));
            return max;
          }));
          assert(jump < 36, name+" "+raised+" step "+step+" jump "+jump+" vertices "+c.xy.length/2);
        }
      }
      previous = drawn;
    }
  }
  outfit.enable(false);
  outfit.dispose();
}
""")


def test_gesture_fades_device_opacity_and_reset():
    run_node(MESHES + r"""
for (const name of ["winter","jk","maid"]) {
  const outfit = rig(name);
  outfit.enable(true);
  const idle = {118:1,126:1}, angry = {74:1,78:1};
  const settled = render(idle);
  const first = render(angry,16);
  assert(first.some(c => c.layer===15 && c.alpha > 0 && c.alpha < 1));
  assert.deepEqual(render(angry,0),first);
  assert(require("node:util").isDeepStrictEqual(render(idle,1000),settled), name+" pause");
  for (const a of [0.1,0.49,0.51,0.9,1]) {
    const draws = render({118:1-a,90:a,126:1});
    const prop = draws.find(c=>c.layer===90);
    assert.equal(prop.alpha,a);
    // The device-only strip starts at the left corner (vertex 1) of
    // the native quad. All outfits must exclude the baked-in fingers.
    const wing = draws.find(c=>c.layer===84);
    assert(prop.xy.length > 8);
    for (const axis of [0,1]) {
      const shift = wing.xy[axis] - 1008*mesh[84][axis];
      assert(Math.abs(prop.xy[axis] - shift - 1008*mesh[90][2+axis]) < .001);
    }
    assert(!draws.some(c=>[69,70,71].includes(c.layer) && c.tex===0));
  }
  outfit.enable(false);
  assert.equal(model.textures.length,1);
  outfit.enable(true);
  assert(require("node:util").isDeepStrictEqual(render(idle),settled), name+" enable");
  outfit.enable(false);
}
// A lap-to-hip change must blend the two actual palm sprites below the
// face, with their centres on one moving wrist, even if both weights sum to 1.6.
const cuffs = rig("jk");
cuffs.enable(true);
let previousX = Infinity;
for (let i=0; i<=20; i++) {
  const palms = render({118:1,126:1-i/20,130:i/20},501)
    .filter(c => c.layer===106 && c.tex===model.textures.length-1);
  const right = palms.slice(0,-1);
  assert.equal(right.length,i===0 || i===20 ? 1 : 2);
  assert(Math.abs(right.reduce((a,c)=>a+c.alpha,0)-1) < 1e-5);
  // Wrist is at (0.5, 0.25) within the sprite, independent of hand rotation.
  for (const {xy} of right) {
    const x=(xy[0]+xy[2])*.375+(xy[4]+xy[6])*.125;
    assert(x<=previousX+.001);
    previousX=x;
  }
}
const mixed = render({118:1,126:.8,130:.8},501)
  .filter(c=>c.layer===106 && c.tex===model.textures.length-1);
assert.deepEqual(mixed.map(c=>c.alpha),[.5,.5,1]);
cuffs.enable(false);
const fallback = rig("maid", true, true);
fallback.enable(true);
assert(render({118:1,126:1}).some(c=>c.layer===106));
fallback.enable(false);
const old = rig("jk", false);
old.enable(true);
assert(render({74:1,78:1}).some(c=>c.layer===15 && c.tex>0));
old.enable(false);
""")
