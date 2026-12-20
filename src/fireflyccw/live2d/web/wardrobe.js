"use strict";

// Runtime costume for the bundled Firefly moc3. The atlas is a second Cubism
// texture, so Pixi uploads it again automatically after a WebGL context reset.
// Rectangles are [left, top, width, height] in the 1254 px sprite sheets.
// Each headpiece has its own [width, height, pivot, dx, dy] on the headband.
// Bib sizes are [width, height, top offset, optional neckline depth].
// Skirts use [width, drop from lap, rise over knees].
// Shoes use [width, height, ankle centre, rim depth, rim curvature].
// Sole centres are measured from the ankle at rest, near then far.
const legacyOutfits = {
  winter: {
    headScale: 1,
    fullCap: true, earOffsets: [[-47, 17], [18, 62]],
    hat: [27, 12, 577, 507], head: [548, 398, 0.7, -27, 7],
    dress: [606, 78, 623, 432], collar: [115, 538, 537, 375], bib: [291, 134, -23],
    sleeve: [790, 537, 235, 366], armWidth: 96, hands: [[174, 953, 226, 258], [459, 953, 231, 258]],
    shoe: [811, 940, 263, 280], ankle: [103, 115, 0.45, 0.236, 0.09],
  },
  holiday: {
    collarOpening: "M131 20 Q200 32 270 20 Q270 55 200 108 Q132 55 131 20Z",
    headScale: 1,
    replaceBand: true, earOffsets: [[-48, 51], [19, 77]],
    headTexture: "/holiday-beret.png",
    hat: [64, 78, 1648, 724], head: [571, 267, 0.76, -28, -17, -0.095],
    dress: [611, 64, 571, 454], skirt: [356, 138, 55],
    collar: [129, 548, 535, 368], bib: [227, 113, -18, 15],
    sleeve: [780, 524, 226, 420], cuff: 0.99, armWidth: 90,
    shoe: [796, 949, 297, 272], ankle: [110, 99, 0.36, 0.18, 0.056],
  },
  spring: {
    replaceBand: true, bandOptional: true, collarOpening: "M100 19 Q200 44 301 19 Q270 59 200 103 Q132 57 100 19Z",
    headScale: 1,
    hat: [259, 85, 332, 447], head: [135, 184, 0.45, 169, -8],
    dress: [633, 68, 548, 464], skirt: [344, 141, 54],
    collar: [168, 548, 450, 404], bib: [204, 105, -17, 14],
    sleeve: [761, 531, 272, 406], cuff: 0.94, armWidth: 95,
    shoe: [807, 942, 304, 278], ankle: [102, 96, 0.32, 0.15, 0.04],
    stocking: [820, 992, 170, 26],
  },
  pajamas: {
    replaceBand: true, bandOptional: true, collarOpening: "M121 20 Q200 30 286 20 Q282 45 205 138 Q120 42 121 20Z",
    headScale: 1,
    hat: [129, 166, 433, 250], head: [302, 159, 0.62, -4, -49],
    // Mirror the pocket so the hand resting on the knee doesn't hide the rabbit.
    dress: [1174, 56, -552, 467], skirt: [345, 136, 49],
    collar: [163, 564, 444, 355], bib: [219, 108, -18, 15],
    sleeve: [758, 528, 271, 412], cuff: 0.943, armWidth: 95,
    shoe: [788, 948, 320, 279], ankle: [114, 95, 0.345, 0.15, 0.04],
    stocking: [815, 999, 169, 12],
  },
  maid: {
    fallbackCollar: [165, 575, 460, 337],
    headScale: 1,
    replaceBand: true, headTexture: "/maid-accessories.png",
    hat: [52, 35, 1148, 616], head: [471, 252, 0.38, -16, -27, -0.03],
    dress: [627, 74, 553, 469], skirt: [360, 139, 61],
    collar: [289, 802, 675, 411], bib: [202, 102, -25], separateCollar: true,
    sleeve: [775, 545, 221, 395], cuff: 0.99, armWidth: 88,
    shoe: [787, 948, 304, 279], ankle: [102, 96, 0.36, 0.15, 0.04],
    stocking: [808, 1006, 182, 24],
  },
  jk: {
    headScale: 1,
    headTexture: "/jk-headband.png", band: [70, 174, 2030, 405],
    clip: [290, 65, 286, 360],
    dress: [617, 66, 576, 455], skirt: [340, 130, 52],
    collar: [133, 537, 526, 392], bib: [214, 111, -18, 16],
    sleeve: [772, 528, 253, 411], cuff: 0.94, armWidth: 88,
    shoe: [799, 937, 312, 288], ankle: [103, 96, 0.35, 0.155, 0.045],
    stocking: [817, 993, 182, 30],
  },
};

window.fireflyOutfits = {
  winter: {
    ...legacyOutfits.winter,
    hat: [32, 30, 551, 471], head: [543, 390, 0.7, -26, 4], dress: [619, 48, 604, 445],
    collar: [77, 545, 562, 344], bib: [241, 116, -24], skirt: [371, 134, 58],
    sleeve: [831, 537, 226, 367], cuff: 0.997, armWidth: 85, sleeveRoot: [3, 0, -7],
    hands: [[145, 949, 221, 266], [424, 949, 221, 266]],
    fleeceLip: "M857 881 Q934 864 1025 880 L1018 887 Q943 909 864 885Z",
    cuffSpan: 33,
    shoe: [811, 944, 273, 277], ankle: [96, 101, 0.43, 0.207, 0.072],
    soles: [[-12, 90], [0, 85]],
  },
  holiday: {
    ...legacyOutfits.holiday,
    dress: [39, 42, 724, 552], sleeve: [868, 45, 288, 551], collar: [46, 698, 652, 400],
    fleeceLip: "M905 566 Q1009 533 1108 566 L1090 575 Q1025 601 916 571Z",
    cuffSpan: 36, sleeveRoot: [10, -4, 9],
    shoe: [765, 693, 440, 401], collarOpening: null, cuff: 1, ankle: [100, 94, 0.347, 0.185, 0.054],
    soles: [[-6, 91], [9, 83]],
    bib: [219, 125, -14, 12], armWidth: 82, head: [552, 246, 0.756, -26, -14, -0.085],
  },
  spring: {
    ...legacyOutfits.spring, bandOptional: false, sleeveRoot: [3, 3, -13],
    dress: [39, 42, 724, 552], sleeve: [868, 45, 288, 551], collar: [46, 698, 652, 400],
    shoe: [765, 693, 440, 401], headTexture: "/spring-head.png", band: [62, 47, 1130, 481],
    hairpin: [401, 596, 451, 603], hat: null, armWidth: 88, hairpinFit: [115, 163, 0.42, -53, -104, 0.03],
    collarOpening: null, cuff: 1, ankle: [98, 96, 0.325, 0.2594, 0.04], stocking: [780, 749, 256, 48],
    soles: [[-4, 86], [10, 77]],
  },
  pajamas: {
    ...legacyOutfits.pajamas, bandOptional: false, sleeveRoot: [5, 1, -6],
    headTexture: "/pajamas-head.png", band: [78, 704, 1100, 468], hat: [99, 65, 1046, 556],
    bandFit: [350, 142, -13, 2], dress: [50, 48, 657, 510], collar: [55, 667, 604, 332],
    collarOpening: null, sleeve: [860, 55, 248, 514], cuff: 1, shoe: [759, 677, 449, 375],
    stocking: [779, 719, 218, 52], ankle: [100, 94, 0.296, 0.24, 0.04], armWidth: 87,
    soles: [[-1, 88], [12, 78]],
  },
  maid: {
    ...legacyOutfits.maid, sleeveRoot: [7, -1, -4],
    hat: [52, 74, 1170, 567], dress: [50, 48, 655, 500], collar: [278, 766, 712, 430],
    fallbackCollar: [55, 667, 562, 339], sleeve: [860, 55, 251, 514], cuff: 1,
    shoe: [759, 677, 431, 376], stocking: [779, 719, 218, 52], ankle: [102, 96, 0.31, 0.24, 0.04], armWidth: 86,
    soles: [[-4, 90], [11, 80]],
  },
  jk: {
    ...legacyOutfits.jk, sleeveRoot: [6, 0, -6],
    bandFit: [340, 124, -10, -3, -0.027],
    band: [64, 88, 1402, 597], clip: [990, 140, 231, 276], dress: [50, 48, 634, 492],
    collar: [55, 667, 638, 353], sleeve: [743, 55, 213, 456], cuff: 1,
    shoe: [759, 677, 431, 376], stocking: [779, 719, 218, 52], ankle: [103, 96, 0.31, 0.24, 0.04], armWidth: 83,
    soles: [[-3, 90], [11, 80]],
  },
};

// Both generations ship 1254px sheets. The new layouts put opaque cloth
// at the neckline (winter uses its right-hand cell), in a former gutter.
// Probe before fetching companion sheets so old installations need no new URLs.
window.resolveOutfit = function (atlas, fit, name) {
  if (!legacyOutfits[name]) return fit;
  const probe = document.createElement("canvas");
  probe.width = probe.height = 1;
  const ctx = probe.getContext("2d");
  const [x, y] = name === "winter" ? [904, 84] : [380, 85];
  ctx.drawImage(atlas.baseTexture.resource.source, x, y, 1, 1, 0, 0, 1, 1);
  return ctx.getImageData(0, 0, 1, 1).data[3] > 128 ? fit : legacyOutfits[name];
};

// Small semi-implicit steps keep the hem stable at low frame rates.
function makeSpring(stiffness, damping, maxAngle) {
  let value = 0, velocity = 0;
  return {
    reset() { value = velocity = 0; },
    step(target, dt) {
      if (!Number.isFinite(dt) || dt > 500) this.reset();
      else if (dt > 0 && Number.isFinite(target)) {
        const seconds = Math.min(dt, 64) / 1000;
        const count = Math.ceil(seconds * 120);
        const h = seconds / count;
        target = Math.max(-maxAngle, Math.min(maxAngle, target));
        for (let i = 0; i < count; i++) {
          velocity += ((target - value) * stiffness - velocity * damping) * h;
          value += velocity * h;
          if (Math.abs(value) > maxAngle) {
            value = Math.sign(value) * maxAngle;
            velocity = 0;
          }
        }
      }
      return value;
    },
  };
}

window.createOutfit = function (model, textures, fit, name) {
  const [atlas] = textures;
  const { coreModel: core, renderer } = model.internalModel;
  const original = renderer.drawMesh;
  const slot = model.textures.length;
  const vertices = new Map();
  const mesh = [];
  const index = [];
  for (let n = 1; n <= 159; n++) {
    const i = core.getDrawableIndex("ArtMesh" + n);
    if (i < 0) continue;
    index[n] = i;
    mesh[n] = core.getDrawableVertices(i);
    vertices.set(mesh[n], n);
  }
  const anchors = [15, 16, 17, 18, 69, 74, 78, 81, 90, 94, 99, 103, 106, 109, 112, 115, 118,
                   126, 129, 130, 131, 133, 134, 137, 138];
  if (typeof original !== "function" || anchors.some(n => !mesh[n]) ||
      mesh[18].length !== 212 || mesh[112].length !== 162 || mesh[131].length !== 140 ||
      !atlas.width || !atlas.height) {
    throw new Error("Unsupported outfit mesh or atlas");
  }

  const headSlot = fit.headTexture && !fit.missingHead && textures[1] ? slot + 1 : null;
  if (fit.separateCollar && !headSlot) {
    fit = {...fit, collar: fit.fallbackCollar, separateCollar: false};
  }
  const fabric = window.makeOutfitFabric(atlas, fit, name);
  textures[0] = fabric.texture;
  atlas.destroy(true);

  // Reference pose: 1600 x 1050, model centre at (800,546), 1008 px tall.
  // Read the live vertices *after* Cubism physics, independent of window scale.
  const unit = 1008;
  const point = (n, i) => [800 + mesh[n][i * 2] * unit, 546 - mesh[n][i * 2 + 1] * unit];
  const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
  const offset = (a, x, y) => [a[0] + x, a[1] + y];
  const center = n => mix(point(n, 0), point(n, 3), 0.5);
  const angle = (a, b) => Math.atan2(b[1] - a[1], b[0] - a[0]);
  const opacity = n => core.getDrawableOpacity(index[n]);

  // Each piece owns its UVs, triangle indices and reusable vertex buffer.
  function piece(x, y, w, h, cols = 1, rows = 1, options = {}) {
    const { texture = slot, seam = (_, v) => v, sample = seam } = options;
    const source = texture < slot ? model.textures[texture] : textures[texture - slot];
    const xy = new Float32Array((cols + 1) * (rows + 1) * 2);
    const local = new Float32Array(xy.length);
    const uv = new Float32Array(xy.length);
    const triangles = new Uint16Array(cols * rows * 6);
    let k = 0;
    for (let j = 0; j <= rows; j++) {
      for (let i = 0; i <= cols; i++) {
        const p = j * (cols + 1) + i;
        const u = i / cols, v = j / rows;
        local[2 * p] = u;
        local[2 * p + 1] = seam(u, v);
        uv[2 * p] = (x + w * u) / source.width;
        uv[2 * p + 1] = 1 - (y + h * sample(u, v)) / source.height;
        if (i && j) {
          triangles.set([p - cols - 2, p - 1, p, p, p - cols - 1, p - cols - 2], k);
          k += 6;
        }
      }
    }
    return function draw(position, alpha = 1) {
      if (alpha <= 0) return;
      for (let p = 0; p < xy.length; p += 2) {
        const [px, py] = position(local[p], local[p + 1]);
        xy[p] = (px - 800) / unit;
        xy[p + 1] = (546 - py) / unit;
      }
      renderer.setIsCulling(false);
      original.call(renderer, texture, triangles.length, xy.length / 2, triangles, xy, uv, alpha, 0, false);
    };
  }
  // Head ornaments use headTexture or the main sheet.
  function optional(rect, texture, cols = 8, rows = 8) {
    const sheet = texture != null && textures[texture - slot];
    if (!rect || !sheet) return null;
    const [x, y, w, h] = rect;
    if (Math.min(x, x + w, y, y + h) < 0 || Math.max(x, x + w) > sheet.width ||
        Math.max(y, y + h) > sheet.height) return null;
    return piece(...rect, cols, rows, {texture});
  }
  const headSheet = headSlot ?? (fit.headTexture ? null : slot);
  const hat = optional(fit.hat, headSheet, 6, 4);
  const band = optional(fit.band, headSheet);
  const hairpin = optional(fit.hairpin, headSheet, 16, 18);
  // Sample the hem on a fine grid where it turns over the knees.
  const skirtCols = 48;
  const clip = optional(fit.clip, slot);
  const shade = piece(...fabric.shadow);
  const coat = piece(...fit.dress, skirtCols, 16);
  const armRows = 50;
  const collar = piece(...fit.collar, 24, 6, {texture: fit.separateCollar ? headSlot : slot});
  // ArtMesh109 shares its neck with the original high collar. Sample only
  // the exposed skin between the jaw and that collar, including its outline.
  const neckSkin = piece(3669, 3160, 162, 20, 12, 6, {
    texture: 0, sample: (u, v) => Math.min(1, 0.1 + u * 2) * v,
  });
  // The full sleeve texture is sampled along one continuous shoulder-to-wrist
  // mesh.  The upper and lower pieces deliberately overlap at v=.46..50 and
  // share the same position function.  This keeps the draw-order split from
  // creating an elbow seam or duplicating a shoulder cap.
  const sleeveUpper = piece(...fit.sleeve, 12, armRows / 2, {
    seam: (_, v) => v * 0.50,
    sample: (_, v) => v * 0.50,
  });
  // Stop at the inner lip of the open cuffs. The hand sits behind this
  // curve so the dark oval painted inside the empty sleeve stays hidden.
  const openingDepth = fit.fleeceLip ? 0 : {winter: 0.072, holiday: 0.071, spring: 0.047}[name] ?? 0;
  const cuffSample = (u, v) => v - openingDepth * Math.max(0, 1 - ((u - 0.5) / 0.35) ** 2)
    * smoothstep(0.8, 1, v);
  const sleeveLower = piece(...fit.sleeve, 12, Math.round(0.54 * armRows), {
    seam: (_, v) => 0.46 + v * 0.54,
    sample: (u, v) => cuffSample(u, 0.46 + v * 0.54),
  });
  const sleeveFull = piece(...fit.sleeve, 12, armRows, {sample: cuffSample});
  const gloves = fit.hands?.map(rect => piece(...rect));
  const mittenPivot = 23;
  const armWidth = fit.armWidth ?? 90;
  const cuffSpan = fit.cuffSpan ?? (gloves ? 33 : 42);
  // Seam through the inner lip of the fleece cuff. Both strips use the
  // same curve so the stocking can pass between the back and front lips.
  const [bootWidth, bootHeight, opening, depth, curvature] = fit.ankle;
  const rim = u => fit.stocking ? (fit.stocking[1] + fit.stocking[3] - fit.shoe[1]) / fit.shoe[3]
    : depth - curvature * Math.min(1, ((u - opening) / 0.35) ** 2);
  const bootBack = !fit.stocking && piece(...fit.shoe, 16, 1, { seam: (u, v) => v * rim(u) });
  const bootFront = piece(...fit.shoe, 16, 1, { seam: (u, v) => rim(u) + v * (1 - rim(u)) });
  // Silhouettes of ArtMesh134 and 138 in their original texture quads.
  // Each row records the two edges in pixels, every 5% down to the ankle.
  // The near knee leans across the far leg. Both stay on the live Cubism
  // quads so the bend and swing are shared with the classic outfit.
  const calves = {
    134: {width: 213, edges: [[160,162],[140,189],[115,201],[97,208],[83,211],[68,212],
      [56,210],[45,206],[35,200],[27,190],[20,179],[15,168],[9,158],[5,147],[2,137],[0,127]]},
    138: {width: 147, edges: [[82,84],[49,123],[35,137],[26,144],[20,146],[16,146],
      [15,144],[11,141],[7,138],[5,135],[3,131],[2,127],[1,123],[1,119],[2,115],[3,113]]},
  };
  const stocking = fit.stocking && piece(...fabric.stocking, 12, 15);
  // The dark stockings extend well below the opening of the fur boots.
  // Keep the original texture and stop it just inside the moving front lip.
  const darkStockings = {};
  if (!stocking && fit.soles) {
    const atlas = model.textures[0];
    for (const leg of [134, 138]) {
      const uv = core.getDrawableVertexUvs(index[leg]);
      darkStockings[leg] = piece(uv[2] * atlas.width, (1 - uv[1]) * atlas.height,
        (uv[0] - uv[2]) * atlas.width, (uv[1] - uv[7]) * atlas.height * 0.75, 12, 15, {texture: 0});
    }
  }
  // The original transformation device shares its mesh with bare fingers.
  // Trace the device silhouette in the original atlas, excluding fingertips.
  const deviceTop = [0, 0, 0, 0, 0, 0, 0, 0, 0.14, 0.19, 0.20, 0.20, 0.20, 0.21, 0.24, 0.29, 0.35, 0.43, 0.55];
  const deviceBottom = [1, 1, 0.77, 0.68, 0.72, 0.78, 0.74, 0.69, 0.69, 0.74, 0.75, 0.8, 0.81, 0.85, 0.87, 0.86, 0.85, 0.82, 0.76];
  const device = piece(267, 3609, 188, 127, deviceTop.length - 1, 1, {
    texture: 0,
    seam: (u, v) => (v ? deviceBottom : deviceTop)[Math.round(u * (deviceTop.length - 1))],
  });

  // Cubism puts the four wings and the device in independent drawables.
  // Translate them by the same wrist correction during the entire fade.
  const propVertices = new Map();
  function drawDevice(n, positions, args) {
    const {hand, grip} = arms[1];
    const dx = hand[0] - grip[0], dy = hand[1] - grip[1];
    if (n === 90) {
      const a = point(90, 1), b = point(90, 0), c = point(90, 3);
      return device((u, v) => offset(mix(a, b, u), dx + (c[0] - a[0]) * v,
        dy + (c[1] - a[1]) * v), args[6]);
    }
    if (!propVertices.has(n)) propVertices.set(n, new Float32Array(positions.length));
    const out = propVertices.get(n);
    for (let i = 0; i < positions.length; i += 2) {
      out[i] = positions[i] + dx / unit;
      out[i + 1] = positions[i + 1] - dy / unit;
    }
    args[4] = out;
    return original.apply(renderer, args);
  }

  function place(draw, at, width, height, rotation = 0, pivotY = 0.5, alpha = 1) {
    const cos = Math.cos(rotation), sin = Math.sin(rotation);
    draw((u, v) => {
      const x = (u - 0.5) * width, y = (v - pivotY) * height;
      return offset(at, x * cos - y * sin, x * sin + y * cos);
    }, alpha);
  }

  function clamp(x, lo = 0, hi = 1) { return Math.max(lo, Math.min(hi, x)); }
  const lerp = (a, b, t) => a + (b - a) * t;
  function smoothstep(a, b, x) {
    const t = clamp((x - a) / (b - a));
    return t * t * (3 - 2 * t);
  }
  const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const rotate = (at, x, y, turn) => offset(at, x * Math.cos(turn) - y * Math.sin(turn),
    x * Math.sin(turn) + y * Math.cos(turn));
  const deltaAngle = a => Math.atan2(Math.sin(a), Math.cos(a));
  const hemSpring = makeSpring(108, 16, 0.09);
  let frame, arms = [];
  function resetMotion() {
    frame = null;
    arms = [];
    hemSpring.reset();
  }

  // Sample once after Cubism updates all vertices, before any costume layer.
  function updateFrame() {
    const time = model.elapsedTime;
    const now = performance.now();
    if (frame && (time < frame.time || time - frame.time > 500 || now - frame.now > 500)) resetMotion();
    const last = frame;
    const dt = last ? clamp(time - last.time, 0, 64) : 0;
    const follow = last ? 1 - Math.exp(-dt / 48) : 1;
    const neck = point(109, 53), chestTop = point(109, 24), lap = center(129);
    const shoulders = [point(112, 66), point(131, 58)];
    const knees = mix(point(134, 0), point(138, 1), 0.5);
    // In the seated rest pose the lap is 14.5 units right of the neckline.
    const lean = Math.atan2(neck[0] - lap[0] + 14.5, lap[1] - neck[1]);
    const tilt = clamp(0.72 * lean + 0.28 * angle(...shoulders), -0.26, 0.26);
    const torsoTilt = lerp(last?.torsoTilt ?? tilt, tilt, follow);
    const shift = neck[0] - lap[0] + 14.5;
    const torsoShiftX = lerp(last?.torsoShiftX ?? shift, shift, follow);
    const scale = clamp(distance(chestTop, lap) / 179, 0.96, 1.04);
    const breath = lerp(last?.breath ?? scale, scale, follow);
    const left = point(18, 78), right = point(18, 29), brow = point(18, 0);
    const temples = mix(left, right, 0.5);
    const crown = mix(point(16, 72), point(17, 65), 0.5);
    const roll = angle(left, right) + 0.115;
    const yaw = clamp(distance(left, right) / 272, 0.9, 1.06);
    const pitch = clamp(distance(crown, temples) / 148, 0.9, 1.1);
    const temple = mix(point(69, 10), rotate(right, 80 * yaw, 130 * pitch, roll), 0.25);
    const head = {temples, brow, crown, roll, yaw, pitch, temple};
    const speed = dt ? (torsoShiftX - last.torsoShiftX) / dt : 0;
    const hem = hemSpring.step(-speed * 0.48 - torsoTilt * 0.2, dt);
    frame = {time, now, dt, neck, chestTop, lap, shoulders, knees, torsoTilt, torsoShiftX, breath, head, hem};
    arms = [1, 0].map(side => armPose(side, arms.find(a => a.side === side)));
    if (gloves) {
      const [right, left] = arms;
      const spread = Math.max(0, 57 - (right.hand[0] - left.hand[0])) * left.weight(94) / 2;
      for (const arm of arms) {
        const dx = arm.side ? spread : -spread;
        arm.hand[0] += dx;
        arm.end[0] += dx;
        arm.control[0] += 0.5 * dx;
      }
    }
    // Measure after the wrists settle. Keep the trim at its resting length
    // while the rest of the sleeve stretches across the chest.
    for (const arm of arms) {
      arm.cuffScale = cuffSpan / Math.max(cuffSpan, distance(armSpine(arm, 0.74), arm.end));
    }
  }

  function drawHat() {
    if (!hat) return;
    const [width, height, pivot, dx, dy, roll = 0] = fit.head;
    const head = frame.head;
    const base = rotate(head.temples, dx * head.yaw, dy * head.pitch, head.roll);
    const top = rotate(head.temples, -4, -148, head.roll);
    hat((u, v) => {
      const influence = Math.max(0, 1 - v / pivot) * (fit.fullCap ? 0.45 : 0.15);
      const at = rotate(base, (u - 0.5) * width * lerp(1, head.yaw, 0.35),
        (v - pivot) * height, head.roll + roll);
      return offset(at, (head.crown[0] - top[0]) * influence, (head.crown[1] - top[1]) * influence);
    });
  }

  function drawBand() {
    const {brow, yaw, pitch, roll} = frame.head;
    const [w, h, dx, dy, turn = 0] = fit.bandFit ?? [338, 146, -6, 0, -0.051];
    place(band, rotate(brow, dx * yaw, dy * pitch, roll), w * yaw, h * pitch, roll + turn, 0);
  }

  function drawPin() {
    const {temple, roll, yaw, pitch} = frame.head;
    const [w, h, pivot, dx, dy, turn = 0] = fit.hairpinFit ?? [106, 138, 0.5, -27, -75];
    const at = rotate(temple, dx * yaw, dy * pitch, roll);
    place(hairpin, at, w * yaw, h * pitch, roll + turn, pivot);
  }

  function drawCoat() {
    const {neck, chestTop, lap, knees, torsoTilt, torsoShiftX, breath, hem} = frame;
    const neckBase = point(109, 59);
    neckSkin((u, v) => rotate(mix(chestTop, neckBase, v), (u - 0.5) * (55 + 36 * v ** 3), 6 * v, torsoTilt));
    const top = rotate(neck, 0, (fit.bodiceDrop ?? 23) * breath, torsoTilt);
    const [width, length, rise] = fit.skirt ?? [396, 144, 67];
    const kneeShift = clamp(knees[0] - lap[0] - 52, -28, 28);
    const kneeLift = clamp(knees[1] - lap[1] - 31, -18, 18);
    const base = offset(lap, (fit.skirt ? 1 : -16) + kneeShift * 0.55 + hem * length,
      length + kneeLift * 0.5);
    const peak = clamp(0.5 + (knees[0] - base[0]) / width, 0.55, 0.72);
    place(shade, offset(base, -width * 0.19, -18), width * 0.78, 52, -0.035);
    // Rotate cross sections with the torso normal, relaxing towards the
    // seated knee line. The waist stays attached even when the hem swings.
    const project = (u, v) => {
      const axis = mix(top, base, v);
      const fold = Math.exp(-Math.pow((u - peak) / 0.257, 4));
      const side = Math.min(1, Math.abs(u - 0.5) * 5);
      const ease = (gloves ? 0.07 : 0.15) * side * (1 - v * v);
      const t = clamp((v - 0.35) / 0.65);
      const lift = t * t * (3 - 2 * t);
      const sweep = (10 + torsoShiftX * 0.2) * Math.sin(Math.PI * t) * (1 - side * 0.7);
      const x = (u - 0.5) * width * (1 + ease - 0.07 * t) + sweep;
      const y = -(rise - 7 - kneeLift * 0.45) * fold * (lift * 0.64 + v * v * 0.36) - (u - 0.5) * 13 * v;
      return rotate(axis, x, y, torsoTilt * (1 - 0.72 * lift) - hem * lift * 0.36);
    };
    coat(project);
  }

  function drawBoot(leg, args) {
    const near = leg === 134;
    const shoe = leg - 1;
    const turn = angle(point(shoe, 1), point(shoe, 0));
    let ankle;
    if (fit.soles) {
      // Register the painted soles to ArtMesh133/137. Their different rests
      // and pivots matter when one foot swings further than the other.
      const [x, y] = fit.soles[near ? 0 : 1];
      const swing = turn + (near ? 0.14 : 0.23);
      ankle = rotate(center(shoe), (near ? -4 : 1) - x, (near ? 60 : 46) - y, swing);
    } else {
      const left = mix(point(leg, 1), point(leg, 3), 0.74);
      const right = mix(point(leg, 0), point(leg, 2), 0.74);
      ankle = mix(left, right, near ? 0.30 : 0.39);
    }
    const tilt = turn + (fit.soles ? (near ? 0.53 : 0.36) : (near ? 0.42 : 0.18));
    const cos = Math.cos(tilt), sin = Math.sin(tilt);
    const project = (u, v) => {
      const x = (u - opening) * (near ? bootWidth : bootWidth - 3);
      const y = (v - depth + 0.022) * bootHeight;
      return offset(ankle, x * cos - y * sin, x * sin + y * cos);
    };
    if (bootBack) bootBack(project);
    const shin = stocking || darkStockings[leg];
    if (shin) {
      const {width, edges} = calves[leg];
      const tl = point(leg, 1), tr = point(leg, 0), bl = point(leg, 3), br = point(leg, 2);
      const [start, finish] = edges[edges.length - 1];
      shin((u, v) => {
        const row = Math.round(v * (edges.length - 1));
        const [l, r] = edges[row];
        const t = stocking ? lerp(l, r, u) / width : u;
        const native = mix(mix(tl, tr, t), mix(bl, br, t), row * 0.05);
        // Ease the change in shoe width over the whole calf so the striped
        // socks stay smooth even when the near ankle is turned inwards.
        const foot = stocking ? lerp(start, finish, u) / width : u;
        const across = (foot * width - start) / (finish - start);
        const at = !stocking ? opening + (across - 0.5) * 0.52
          : (fit.stocking[0] + u * fit.stocking[2] - fit.shoe[0]) / fit.shoe[2];
        const bottom = project(at, rim(at) + (stocking ? 0.006 : 0.05));
        const base = mix(mix(tl, tr, foot), mix(bl, br, foot), 0.75);
        const blend = v * v;
        const p = offset(native, (bottom[0] - base[0]) * blend, (bottom[1] - base[1]) * blend);
        // The ribbing on the low shoes continues into the animated sock.
        // Ease the last few rows into its local axis as the foot rotates.
        if (stocking) {
          const along = (bottom[0] - p[0]) * cos + (bottom[1] - p[1]) * sin;
          const shift = along * v ** 5 * 0.75;
          return offset(p, shift * cos, shift * sin);
        }
        return p;
      });
    } else {
      original.apply(renderer, args);
    }
    bootFront(project);
  }

  // Pose keys are the actual hand drawables. During transitions Cubism
  // cross-fades them, even when two gestures share the same expression.
  // Each row: mesh, palm offset (x, y), wrist rotation, elbow bend.
  const hands = [
    [ // screen left
      [118, -18, 1, 0.62, 0],    // on the seat
      [115, -4, -3, -1.14, 1],   // on hip
      [74, 6, -4, -1.98, 1],     // folded arms
      [94, -16, 3, -2.66, 1],    // hands together
      [90, 17, 0, 1.46, 0],      // transformation device
    ],
    [ // screen right
      [126, -8, 2, 0.79, 0],     // resting on knee
      [130, -27, 9, 1.18, 1],   // on hip
      [78, -10, -1, 1.93, 1],    // folded arms
      [99, 17, 3, 2.68, 1],      // hands together
      [81, 3, 7, 2.94, 1],       // under chin
      [103, -4, 6, 2.13, 1],     // over heart
    ],
  ];

  // The same wrist-centred palms fit both short cuffs and long sleeves.
  // Keeping the pivot inside the cuff hides the cut edge of every gesture.
  const wrists = [
    [[118, -13, -1, 0, 0], [115, -9, -8, -0.77, 1], [74, -18, 8, -1.96, 1],
     [94, -15, 21, -2.67, 1], [90, 33, -2, 1.53, 0]],
    [[126, 0, -13, 0.20, 0], [130, -1, 6, 0.77, 1], [78, 19, 7, 1.87, 1],
     [99, 15, 21, 2.67, 1], [81, 5, 19, 2.75, 1], [103, 19, 11, 2.12, 1]],
  ];
  const poses = gloves ? hands : wrists;
  // Keep the cuff edge over the wrist as the hand pose changes.
  const cuffOverlap = {118: 6, 126: 4, 115: 7, 130: 7, 74: 11, 78: 11,
    94: 10, 99: 10, 81: 11, 90: 11, 103: 16};

  // Original hand art for the wardrobe. Local +Y runs from wrist to fingertips.
  // Leave a short wrist inside the sleeve for its moving cuff to overlap.
  function makeHands() {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 768;
    const ctx = canvas.getContext("2d");
    const texture = slot + textures.length;
    const palms = {};
    textures.push(PIXI.Texture.from(canvas));
    let cell = 0;
    function paint(id, outline, shade, creases, glint) {
      const col = (cell % 3) * 256, row = Math.floor(cell / 3) * 256;
      cell++;
      ctx.save();
      ctx.translate(col + 128, row + 68);
      ctx.scale(2.4, 2.4);
      ctx.lineJoin = ctx.lineCap = "round";
      const shape = new Path2D(outline);
      const skin = ctx.createLinearGradient(0, 3, 5, 43);
      skin.addColorStop(0, "#edb5af");
      skin.addColorStop(0.33, "#ffede7");
      skin.addColorStop(0.64, "#fff6ef");
      skin.addColorStop(1, "#ffd7ce");
      ctx.fillStyle = skin;
      ctx.fill(shape);
      ctx.save();
      ctx.clip(shape);
      ctx.fillStyle = "rgba(203,102,96,0.32)";
      ctx.fill(new Path2D(shade));
      ctx.strokeStyle = "#b46460";
      ctx.lineWidth = 1.35;
      ctx.stroke(new Path2D(creases));
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 2.3;
      ctx.stroke(new Path2D(glint));
      ctx.restore();
      ctx.lineWidth = 2.25;
      ctx.strokeStyle = "#683940";
      ctx.stroke(shape);
      ctx.restore();
      palms[id] = piece(col + 8, row + 8, 240, 240, 1, 1, {texture});
    }

    // Fingers splayed against the seat, thumb tucked towards the skirt.
    paint(118,
      "M-16 -11 L-16 5 Q-16 10 -24 14 Q-32 17 -38 23 Q-41 26 -39 28 Q-46 35 -39 35 Q-40 41 -33 40 Q-31 44 -25 41 L-14 36 Q-19 44 -12 44 Q-5 44 1 39 Q16 37 17 21 L15 5 L15 -11Z",
      "M-43 34 Q-27 36 -11 28 Q-8 34 4 31 Q14 26 15 10 L25 40 L-24 48 L-45 43Z",
      "M-39 28 Q-35 24 -30 22 M-39 35 Q-33 28 -26 25 M-33 40 Q-28 34 -21 31 M-14 36 Q-10 32 -6 32 M1 39 L5 36",
      "M-21 19 Q-16 16 -12 16 M-6 21 L-3 20");

    // Rest on the knee with the fingers falling at different heights.
    paint(126,
      "M-15 -11 L-15 6 C-15 14 -26 19 -28 28 Q-30 35 -24 34 L-17 29 L-18 41 C-18 48 -12 49 -9 44 C-9 52 0 53 1 46 C4 51 10 49 11 43 C14 47 20 44 20 38 L21 24 Q21 17 16 10 Q14 7 15 -11Z",
      "M-29 29 Q-23 30 -16 20 L-14 34 Q-15 48 -10 42 Q-6 47 1 43 Q7 47 11 40 Q18 43 16 33 Q18 18 12 9 L25 16 L24 53 L-32 53Z",
      "M-17 29 L-16 24 M-9 44 Q-8 38 -8 32 M1 46 L2 32 M11 43 L12 31",
      "M-11 20 L-7 18 M1 19 L4 19 M-5 37 L-5 39 M6 35 L6 37");

    // A loose fist on each hip.
    paint(115,
      "M-15 -11 L-16 8 C-20 15 -24 21 -21 28 Q-22 36 -14 36 Q-10 42 -3 39 Q3 43 8 39 Q17 41 19 32 Q25 29 22 21 L16 10 L15 -11Z",
      "M-25 21 Q-20 29 -15 30 Q-9 36 -3 33 Q4 38 10 33 Q17 34 22 24 L25 43 L-24 44Z",
      "M-14 36 L-12 30 M-3 39 L-2 32 M8 39 L9 31 M19 32 Q13 32 13 25",
      "M-10 20 Q-6 17 -3 17 M5 19 L8 20");

    // Laid flat across the opposite upper arm.
    paint(78,
      "M-15 -11 L-16 7 Q-16 13 -21 23 Q-24 31 -19 35 L-17 49 C-16 56 -10 56 -8 52 C-6 60 1 60 2 53 Q9 58 12 50 Q19 53 20 44 L20 26 Q20 16 15 9 L15 -11Z",
      "M-25 22 Q-21 32 -15 29 L-14 46 Q-13 53 -8 50 Q-3 56 2 50 Q8 53 12 47 Q17 49 16 40 L16 25 L23 19 L25 61 L-23 62Z",
      "M-19 35 L-17 28 M-8 52 L-8 35 M2 53 L2 34 M12 50 L12 32",
      "M-9 23 Q-5 20 -2 20 M-4 43 L-4 46");

    // Hands together in front of the mouth.
    paint(94,
      "M-15 -11 L-16 6 Q-24 20 -22 30 L-21 42 Q-20 50 -14 47 L-12 54 C-10 60 -4 59 -3 54 C-1 64 7 63 7 55 C11 61 17 57 17 52 L17 34 Q24 45 27 38 Q28 34 22 23 L15 8 L15 -11Z",
      "M-24 16 Q-19 23 -18 38 Q-16 48 -14 42 Q-9 59 -3 51 Q2 61 7 52 Q14 57 17 46 L19 28 Q22 38 29 36 L29 64 L-25 64Z",
      "M-14 47 L-15 31 M-3 54 L-4 33 M7 55 L7 34 M17 34 L15 27",
      "M-10 23 L-6 21 M1 20 L5 20 M1 44 L1 48");

    // Curled knuckles under the chin, with the index finger raised.
    paint(81,
      "M-15 -11 L-16 6 Q-24 17 -20 29 Q-20 36 -13 36 Q-11 42 -4 40 Q1 45 7 41 L11 48 Q15 53 19 49 C24 45 15 35 18 29 Q24 23 19 16 L15 8 L15 -11Z",
      "M-23 19 Q-19 32 -13 30 Q-10 36 -4 34 Q2 40 8 35 L14 47 Q18 50 21 43 L23 55 L-25 49Z",
      "M-13 36 Q-14 29 -11 26 M-4 40 Q-6 33 -3 28 M7 41 Q3 34 6 27 M18 29 L14 25",
      "M-9 19 L-4 17 M11 36 L13 41");

    // Hand over the heart.
    paint(103,
      "M-15 -11 L-15 7 Q-18 14 -24 21 C-31 31 -25 37 -18 30 L-15 27 L-16 46 Q-16 55 -9 52 Q-8 60 1 55 Q6 59 11 52 C16 54 20 51 20 45 L20 26 Q20 16 15 9 L15 -11Z",
      "M-30 23 Q-24 30 -14 19 L-13 41 Q-12 52 -9 48 Q-6 56 1 51 Q6 55 11 49 Q16 50 17 43 L17 26 L23 19 L24 60 L-29 60Z",
      "M-15 27 L-14 22 M-9 52 L-7 34 M1 55 L2 35 M11 52 L12 33",
      "M-9 22 Q-5 19 -1 19 M-3 41 L-3 45");

    // The device itself is drawn above the curled grip.
    paint(90,
      "M-17 -11 L-19 6 Q-26 17 -26 31 L-25 41 C-25 49 -16 51 -15 41 L-14 35 L-9 49 Q-8 63 1 61 L10 61 Q20 61 17 51 Q25 48 20 39 Q27 34 22 27 Q28 21 22 14 L15 5 L15 -11Z",
      "M-19 42 Q-20 32 -15 24 L13 32 Q19 27 18 13 L27 18 L27 60 L12 65 L-12 64Z",
      "M17 51 L9 49 M20 39 L10 38 M22 27 L12 28",
      "M-22 38 L-22 42 M13 54 L13 55 M17 44 L17 45 M18 32 L18 33");

    const mirrors = {130: 115, 74: 78, 99: 94};
    return (gesture, wrist, rotation, alpha) => {
      const mirrored = mirrors[gesture];
      place(palms[mirrored ?? gesture], wrist, mirrored ? -100 : 100, 100, rotation, 0.25, alpha);
    };
  }
  const drawPalm = !gloves && makeHands();

  const inFront = new Set([74, 78, 81, 94, 99, 103]);
  function armPose(side, last) {
    const {neck, shoulders, torsoTilt, breath, dt} = frame;
    const sign = side ? 1 : -1;
    const joint = shoulders[side];
    // Keep both roots inside the painted armholes.  The neck-relative anchors
    // follow the collar while the live shoulder points absorb lean and breath.
    // This is intentionally a tight blend so watch/ignite never expose a gap.
    const neckAnchor = rotate(neck, sign * (side ? 40 : 49), 28 * breath, torsoTilt);
    const root = mix(neckAnchor, rotate(joint, side ? 31 : 5, -27, torsoTilt), 0.78);
    const keys = poses[side];
    const deviceWeight = side ? 0 : clamp(opacity(90));
    let total = 0;
    const gestures = keys.map(([id, dx, dy, turn, flex]) => {
      const pivot = center(id);
      const angleZ = angle(point(id, 1), point(id, 0));
      const alpha = id === 90 ? 0 : clamp(opacity(id));
      total += alpha;
      return {id, alpha, pivot, angleZ, turn, flex, dx, dy};
    });
    // A prop is painted by Cubism itself. Reserve its actual coverage, even
    // when the other hand opacities do not sum to 1 during a motion fade.
    const activeGestures = [];
    const t = last ? 1 - Math.exp(-dt / 54) : 1;
    let grip, hand = [0, 0], rotation = 0, bend = 0, front = 0;
    for (const g of gestures) {
      const {id, pivot, angleZ, dx, dy, turn, flex} = g;
      const share = total ? g.alpha / total : Number(g === gestures[0]);
      const alpha = id === 90 ? deviceWeight : share * (1 - deviceWeight);
      const position = rotate(pivot, dx, dy, angleZ);
      if (id === 90) grip = position;
      hand[0] += position[0] * alpha;
      hand[1] += position[1] * alpha;
      // Pose turns are authored on the same continuous branch for each wrist.
      rotation += (turn + angleZ) * alpha;
      bend += flex * alpha;
      if (inFront.has(id)) front += alpha;
      const prior = last?.weight(id) ?? 0;
      const oldCoverage = 1 - (last?.weight(90) ?? 0);
      const oldShare = oldCoverage > 0.0001 ? prior / oldCoverage : share;
      g.alpha = id === 90 ? deviceWeight : lerp(oldShare, share, t) * (1 - deviceWeight);
      if (g.alpha > 0.0001) activeGestures.push(g);
    }
    const sum = activeGestures.reduce((s, g) => s + g.alpha, 0);
    for (const g of activeGestures) g.alpha /= sum;
    const weight = id => activeGestures.find(g => g.id === id)?.alpha ?? 0;
    // Cubism changes some hand sprites in three frames. Ease into the
    // reach as well as out of it, without delaying a held prop separately.
    let reach = deviceWeight;
    const targetPose = {hand, rotation, bend, front, reach};
    if (last) {
      const prev = last.targetPose;
      const travel = smoothstep(110, 235, distance(last.palm, hand));
      const follow = 1 - Math.exp(-dt / (54 + 48 * travel));
      targetPose.hand = mix(prev.hand, hand, follow);
      targetPose.rotation = lerp(prev.rotation, rotation, follow);
      targetPose.bend = lerp(prev.bend, bend, follow);
      targetPose.front = lerp(prev.front, front, follow);
      targetPose.reach = lerp(prev.reach, reach, follow);
      hand = mix(last.palm, targetPose.hand, t);
      rotation = lerp(last.rotation, targetPose.rotation, t);
      bend = lerp(last.bend, targetPose.bend, t);
      front = lerp(last.front, targetPose.front, t);
      reach = lerp(last.reach, targetPose.reach, t);
    }
    const frontWeight = smoothstep(0.03, 0.97, front);
    const flex = smoothstep(0.12, 0.88, bend);
    // Arc the wrist around the shoulder on the way from lap to chin.
    // Apply the same filtered weight to the wrist and the tucked elbow.
    const palm = hand;
    const chinArc = Math.sin(Math.PI * weight(81));
    // Cross below the elbow when going straight from the extended device
    // to folded arms. A straight chord would turn the cuff inside out.
    const cross = 4 * reach * bend;
    hand = offset(palm, -12 * chinArc, 62 * cross);
    const wrist = gloves ? rotate(hand, 0, -mittenPivot, rotation) : hand;
    const jointTarget = side ? point(131, 12) : point(112, 21);
    const target = last ? mix(last.target, jointTarget, t) : jointTarget;
    const hip = weight(side ? 130 : 115);
    // Sleeve caps sit under different collar edges. The first two offsets
    // follow screen left/right in torso space, the third sets their height.
    // Tuck the raised arm under the collar as it reaches for the device.
    // The wider winter collar covers the cap earlier in the lift.
    const seam = fit.sleeveRoot;
    const shoulder = seam ? rotate(root,
      lerp(seam[side], gloves ? 17 : 11, reach),
      lerp(seam[2] + 7 * hip, gloves ? 16 : 25, reach), torsoTilt) : root;
    const bent = mix(target, offset(shoulder, sign * 52, 78), hip * 0.4);
    // Move the elbow outwards as the wrist crosses it. This keeps both
    // segments non-degenerate through a fold, even for a nearly vertical arm.
    const rest = weight(side ? 126 : 118);
    const relaxed = offset(mix(shoulder, wrist, 0.52), sign * (side ? 22 : 10) * rest, 4 * rest);
    const elbow = mix(relaxed, bent, flex);
    if (gloves && side) {
      // Leave room for the far cuff when the mitten rests on the hip.
      elbow[0] += 15 * hip;
      elbow[1] -= 6 * hip;
    } else if (!gloves) {
      if (side) elbow[0] += 11 * hip;
      elbow[1] -= (side ? 11 : 9) * hip;
    }
    elbow[0] += sign * (24 * Math.sin(Math.PI * flex) + 17 * cross);
    elbow[0] -= 26 * weight(81);
    elbow[1] += 9 * weight(81);
    const overlap = gloves ? 0 : activeGestures.reduce((s, g) => s + g.alpha * cuffOverlap[g.id], 0);
    const end = gloves ? wrist : rotate(wrist, 2 * weight(118), overlap, rotation);
    const keepOutside = weight(81) > 0.5 || (gloves && weight(99) > 0.5);
    const control = armControl(shoulder, elbow, end, sign, flex, keepOutside);
    return {side, shoulder, elbow, palm, hand, grip, wrist, end, control, rotation, bend, flex, targetPose,
      front, frontWeight, reach, target, activeGestures, weight};
  }

  function armControl(shoulder, elbow, end, sign, flex, keepOutside) {
    const mid = mix(shoulder, end, 0.5);
    if (distance(mid, elbow) < 4 * flex) elbow[0] = mid[0] + sign * 4 * flex;
    const bow = distance(mid, elbow);
    const span = distance(shoulder, end);
    // S' = end - shoulder + 3.3 (1 - 2v) (elbow - mid). Its component
    // normal to the bow is constant. Keep that component large enough to
    // resolve a tight fold across multiple rows, even with touching mittens.
    if (3.3 * bow < span * 0.8) return mix(mid, elbow, 1.65);
    const nx = bow ? (elbow[1] - mid[1]) / bow : 1;
    const ny = bow ? (mid[0] - elbow[0]) / bow : 0;
    const gap = (shoulder[0] - end[0]) * nx + (shoulder[1] - end[1]) * ny;
    const clearance = Math.max(1, 0.18 * bow);
    // A raised wrist can cross the shoulder axis. Keep its elbow outside
    // throughout the lift instead of reversing the fold at the crossing.
    const direction = keepOutside ? sign : Math.sign(gap) || sign;
    if (direction * gap < clearance) {
      // Slide the hidden root under the collar. Moving the elbow half as
      // far preserves the bow vector and keeps the wrist exactly anchored.
      const shift = direction * clearance - gap;
      shoulder[0] += nx * shift;
      shoulder[1] += ny * shift;
      elbow[0] += nx * shift * 0.5;
      elbow[1] += ny * shift * 0.5;
    }
    return mix(mix(shoulder, end, 0.5), elbow, 1.65);
  }

  function armSpine(arm, v) {
    const {shoulder: p0, control: q, end: p2} = arm;
    const u = 1 - v;
    return [
      u * u * p0[0] + 2 * u * v * q[0] + v * v * p2[0],
      u * u * p0[1] + 2 * u * v * q[1] + v * v * p2[1],
    ];
  }
  function armTangent(arm, v) {
    const {shoulder: p0, control: q, end: p2} = arm;
    const tx = 2 * (1 - v) * (q[0] - p0[0]) + 2 * v * (p2[0] - q[0]);
    const ty = 2 * (1 - v) * (q[1] - p0[1]) + 2 * v * (p2[1] - q[1]);
    const turn = Math.atan2(-tx, ty);
    const follow = gloves ? 0.32 : 0.55;
    return turn + follow * smoothstep(0.82, 1, v) * clamp(deltaAngle(arm.rotation - turn), -0.5, 0.5);
  }
  function sleevePosition(arm, v) {
    if (arm.cuffScale === 1) return v;
    // Blend over a wider area for embroidered sleeves so the decorations
    // above the cuff do not get stretched into a single row.
    const blend = gloves ? smoothstep(0.54, 0.65, v) : smoothstep(0.27, 0.69, v);
    return v + (1 - v) * (1 - arm.cuffScale) * blend;
  }
  function armSection(arm, row) {
    const t = sleevePosition(arm, row);
    const centre = armSpine(arm, t);
    const turn = armTangent(arm, t);
    const dTurn = deltaAngle(armTangent(arm, clamp(t + 0.08)) - armTangent(arm, clamp(t - 0.08)));
    const taper = 1.02 - 0.10 * smoothstep(0.05, 0.64, t) + 0.015 * smoothstep(0.78, 1, t);
    const half = 0.5 * armWidth * taper;
    const inner = half * clamp(1 - 0.42 * Math.abs(dTurn), 0.48, 1);
    const outer = half * clamp(1 + 0.10 * Math.abs(dTurn), 1, 1.14);
    // N' = turn' * T, so negative offsets are inside a positive turn.
    let left = dTurn > 0 ? inner : outer, right = dTurn > 0 ? outer : inner;
    // On a hairpin even the narrowed edge can pass the next normal.
    // Stop just short of its intersection on both adjacent mesh rows.
    for (const adjacent of [row - 1 / armRows, row + 1 / armRows]) {
      if (adjacent < -1e-6 || adjacent > 1.000001) continue;
      const v = sleevePosition(arm, adjacent);
      const next = armTangent(arm, v);
      const sine = Math.sin(turn - next);
      if (Math.abs(sine) < 1e-6) continue;
      const [x, y] = armSpine(arm, v);
      const limit = 0.95 * ((y - centre[1]) * Math.cos(next) - (x - centre[0]) * Math.sin(next)) / sine;
      if (limit < 0) left = Math.min(left, -limit);
      else right = Math.min(right, limit);
    }
    return {row, centre, turn, left, right};
  }
  function armPoint(arm, u, v) {
    const row = clamp(v);
    if (arm.section?.row !== row) arm.section = armSection(arm, row);
    const {centre, turn, left, right} = arm.section;
    return rotate(centre, (2 * u - 1) * (u < 0.5 ? left : right), 0, turn);
  }
  function drawSleeveRoot(arm) {
    const front = arm.frontWeight;
    if (front < 1) drawHand(arm, 1);
    if (front <= 0.0001) {
      sleeveFull((u, v) => armPoint(arm, u, v), 1);
      return;
    }
    sleeveUpper((u, v) => armPoint(arm, u, v), 1);
    // Keep an opaque base under the foreground pass. Fading both layers
    // with complementary alpha leaves a quarter of the dress showing.
    if (front < 1) sleeveLower((u, v) => armPoint(arm, u, v));
  }
  function drawSleeveFront(arm, alpha) {
    if (alpha <= 0) return;
    sleeveLower((u, v) => armPoint(arm, u, v), alpha);
  }

  function drawHand(arm, alpha) {
    const {activeGestures, hand, side, rotation} = arm;
    if (gloves) {
      // The thumbs offset the sprite centres from the ribbed wrists.
      // Pivot both mittens under the fleece on the last sleeve section.
      const turn = rotation + 0.82 * Math.sin(armTangent(arm, 1) - rotation);
      const centre = rotate(arm.end, side ? -4.5 : 4.5, mittenPivot, turn);
      place(gloves[side], centre, 75, 80, turn, 0.5, alpha);
      return;
    }
    // Keep the new grip synchronized with the device's unfiltered opacity.
    const devicePose = activeGestures.find(g => g.id === 90);
    const grip = devicePose?.alpha ?? 0;
    const hip = arm.weight(side ? 130 : 115);
    const turn = rotation + 0.6 * hip * Math.sin(armTangent(arm, 1) - rotation);
    if (grip) {
      // The prop rotates before the smoothed sleeve reaches its final angle.
      drawPalm(90, hand, devicePose.angleZ + devicePose.turn, alpha * grip);
    }
    if (grip >= 1) return;
    let total = 0;
    for (const g of activeGestures) if (g.id !== 90) total += g.alpha ** 3;
    for (const g of activeGestures) {
      if (g.id !== 90) drawPalm(g.id, hand, turn, alpha * (1 - grip) * g.alpha ** 3 / total);
    }
  }

  function drawForearms() {
    for (const arm of arms) {
      const alpha = arm.frontWeight;
      if (alpha <= 0) continue;
      drawHand(arm, alpha);
      drawSleeveFront(arm, alpha);
    }
  }

  function drawArms() {
    const {neck, torsoTilt} = frame;
    for (const arm of arms) {
      // Cast a short contact shadow on the seat, lap or sash only while
      // the palm rests there. Keep the shadow on the cloth as fingers lift.
      const palm = rotate(arm.hand, 0, gloves ? 0 : 18, arm.rotation);
      const contact = arm.weight(118) + arm.weight(126) + arm.weight(115) + arm.weight(130);
      place(shade, offset(palm, -3, 12), gloves ? 104 : 84, 40, -0.08, 0.5, contact);
      place(shade, offset(palm, 1, 13), 88, 54, -0.12, 0.5, arm.weight(103));
      place(shade, mix(neck, arm.shoulder, 0.88), 84, 78, torsoTilt, 0.5, 0.66);
      drawSleeveRoot(arm);
    }
    const [width, height, drop] = fit.bib;
    place(shade, rotate(neck, 0, drop + 0.83 * height, torsoTilt),
      width * 0.88, height * 0.55, torsoTilt, 0.5, 0.64);
    drawCollar();
    place(shade, rotate(neck, 0, 12, torsoTilt), 172, 54, torsoTilt, 0.5, 0.78);
  }

  function drawCollar() {
    const [width, height, drop, depth = 0] = fit.bib;
    const {neck, torsoTilt, breath} = frame;
    collar((u, v) => {
      const x = (u - 0.5) * width;
      const scoop = depth * Math.max(0, 1 - (x / 34) ** 2) * Math.max(0, 1 - v * 3);
      const curve = gloves ? 0 : 12 * (2 * u - 1) ** 2 - 10 * (1 - v);
      return rotate(neck, x, drop + (height * v + scoop + curve) * breath, torsoTilt);
    });
  }

  // Offset each ear and its shading together to clear the hat.
  const ears = new Map();
  if (fit.earOffsets) {
    for (let n = 29; n <= 34; n++) {
      if (mesh[n]) ears.set(n, new Float32Array(mesh[n].length));
    }
  }

  // Scale the head around the animated neckline in the final projection.
  // Cubism's eye masks still sample the original, unscaled model coordinates.
  const savedMatrix = fit.headScale && fit.headScale !== 1 && new Float32Array(16);
  function drawOutfit(texture, count, size, indices, positions) {
    const n = vertices.get(positions);
    if (n === undefined || this.getClippingContextBufferForMask()) {
      return original.apply(this, arguments);
    }
    if (!frame || frame.time !== model.elapsedTime) updateFrame();
    // Face, hair, ears and attached effects, including the rear locks.
    const head = n <= 71 || (n >= 146 && n <= 152);
    if (!savedMatrix || !head) {
      drawLayer(n, positions, arguments);
    } else {
      const m = this.getMvpMatrix().getArray();
      savedMatrix.set(m);
      const scale = fit.headScale;
      const neck = 53 * 2;
      const x = mesh[109][neck] * (1 - scale);
      const y = mesh[109][neck + 1] * (1 - scale);
      m[12] += m[0] * x + m[4] * y;
      m[13] += m[1] * x + m[5] * y;
      m[0] *= scale;
      m[1] *= scale;
      m[4] *= scale;
      m[5] *= scale;
      try {
        drawLayer(n, positions, arguments);
      } finally {
        m.set(savedMatrix);
      }
    }
    // Hands in front of the face must stay attached to the unscaled arms.
    if (n === 15) drawForearms();
  }

  function drawLayer(n, positions, args) {
    if (ears.has(n)) {
      const leftEar = n <= 31;
      const [dx, dy] = fit.earOffsets[leftEar ? 0 : 1];
      const raised = ears.get(n);
      for (let i = 0; i < raised.length; i += 2) {
        // Keep the cut edges behind the headwear. The wool hat covers the
        // base of each ear, while the beret covers their inner corners.
        const across = Math.abs(800 + positions[i] * unit - frame.head.temples[0]);
        const height = positions[i + 1] * unit;
        const lift = fit.fullCap
          ? lerp(0.55, 1, smoothstep(238, 352, height))
          : clamp((height - 226) / 150) * lerp(0.42, 1, smoothstep(54, 190, across));
        raised[i] = positions[i] + lift * dx / unit;
        raised[i + 1] = positions[i + 1] + lift * dy / unit;
      }
      args[4] = raised;
      return original.apply(renderer, args);
    }
    // Anchor hats and pins in the same projection as the temples and ears.
    if (n === 15) {
      original.apply(renderer, args);
      renderer.setClippingContextBufferForDraw(null);
      drawHat();
      if (hairpin) drawPin();
      return;
    }
    if (n === 18) {
      if (band) {
        renderer.setClippingContextBufferForDraw(null);
        return drawBand();
      }
      // With no replacement circlet, keep the native one under small pins.
      if (hat && (fit.fullCap || (fit.replaceBand && !fit.bandOptional))) return;
    }
    if (n >= 69 && n <= 71) {
      if (n === 69 && clip) {
        const [w, h, dx, dy, turn] = fit.clipFit ?? [110, 133, 16, -75, -0.22];
        const {temple, roll, yaw, pitch} = frame.head;
        renderer.setClippingContextBufferForDraw(null);
        place(clip, rotate(temple, dx * yaw, dy * pitch, roll), w * yaw, h * pitch, turn + roll);
      }
      if (hat || hairpin || clip) return;
    }
    if (n === 145 || n === 159 || n === 157) return;
    if (n === 90 || (n >= 84 && n <= 87)) {
      renderer.setClippingContextBufferForDraw(null);
      return drawDevice(n, positions, args);
    }
    if (n < 72 || n > 144) {
      return original.apply(renderer, args);
    }
    renderer.setClippingContextBufferForDraw(null);
    if (n === 129) drawCoat();
    if (n === 134 || n === 138) drawBoot(n, args);
    if (n === 106) drawArms();
  }

  // Pixi's default POW2 mode skips non-power-of-two sheets. At desktop size a
  // single pixel spans several stitches, so use trilinear minification.
  for (const texture of textures) {
    texture.baseTexture.setStyle(PIXI.SCALE_MODES.LINEAR, PIXI.MIPMAP_MODES.ON);
    texture.baseTexture.anisotropicLevel = 2;
  }
  return {
    enable(on) {
      resetMotion();
      if (on) model.textures.push(...textures);
      else model.textures.splice(slot, textures.length);
      renderer.drawMesh = on ? drawOutfit : original;
    },
    dispose() {
      for (const texture of textures) texture.destroy(true);
    },
  };
};
