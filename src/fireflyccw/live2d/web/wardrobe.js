"use strict";

// Runtime costume for the bundled Firefly moc3. The atlas is a second Cubism
// texture, so Pixi uploads it again automatically after a WebGL context reset.
// Rectangles are [left, top, width, height] in the 1254 px sprite sheets.
// Each headpiece has its own [width, height, pivot, dx, dy] on the headband.
// Bib sizes are [width, height, top offset, optional neckline depth].
// Skirts use [width, drop from lap, rise over knees].
// Shoes use [width, height, ankle centre, rim depth, rim curvature].
window.fireflyOutfits = {
  winter: {
    headScale: 0.91,
    fullCap: true, earOffsets: [[-47, 17], [18, 62]],
    hat: [27, 12, 577, 507], head: [548, 398, 0.7, -27, 7],
    dress: [606, 78, 623, 432], collar: [115, 538, 537, 375], bib: [291, 134, -23],
    sleeve: [790, 537, 235, 366], armWidth: 115, hands: [[174, 953, 226, 258], [459, 953, 231, 258]],
    shoe: [811, 940, 263, 280], ankle: [103, 115, 0.45, 0.236, 0.09],
  },
  holiday: {
    headScale: 0.92,
    replaceBand: true, earOffsets: [[-48, 51], [19, 77]],
    headTexture: "/holiday-beret.png",
    hat: [64, 78, 1648, 724], head: [571, 267, 0.76, -28, -17, -0.095],
    dress: [611, 64, 571, 454], skirt: [391, 138, 55],
    collar: [129, 548, 535, 368], bib: [227, 113, -18, 15],
    sleeve: [780, 524, 226, 420], cuff: 0.99, armWidth: 100,
    shoe: [796, 949, 297, 272], ankle: [110, 99, 0.36, 0.18, 0.056],
  },
  spring: {
    headScale: 0.94,
    hat: [259, 85, 332, 447], head: [135, 184, 0.45, 169, -8],
    dress: [633, 68, 548, 464], skirt: [376, 141, 54],
    collar: [168, 548, 450, 404], bib: [204, 105, -17, 14],
    sleeve: [761, 531, 272, 406], cuff: 0.94, armWidth: 110,
    shoe: [807, 942, 304, 278], ankle: [102, 96, 0.32, 0.15, 0.04],
    stocking: [820, 992, 170, 26],
  },
  pajamas: {
    headScale: 0.93,
    hat: [129, 166, 433, 250], head: [302, 159, 0.62, -4, -49],
    // Mirror the pocket so the hand resting on the knee doesn't hide the rabbit.
    dress: [1174, 56, -552, 467], skirt: [378, 136, 49],
    collar: [163, 564, 444, 355], bib: [219, 108, -18, 15],
    sleeve: [758, 528, 271, 412], cuff: 0.943, armWidth: 110,
    shoe: [788, 948, 320, 279], ankle: [114, 95, 0.345, 0.15, 0.04],
    stocking: [815, 999, 169, 12],
  },
  maid: {
    headScale: 0.93,
    replaceBand: true, headTexture: "/maid-accessories.png",
    hat: [52, 35, 1148, 616], head: [471, 252, 0.38, -16, -27, -0.03],
    dress: [627, 74, 553, 469], skirt: [398, 139, 61],
    collar: [289, 802, 675, 411], bib: [202, 102, -25], separateCollar: true,
    sleeve: [775, 545, 221, 395], cuff: 0.99, armWidth: 97,
    shoe: [787, 948, 304, 279], ankle: [102, 96, 0.36, 0.15, 0.04],
    stocking: [808, 1006, 182, 24],
  },
  jk: {
    headScale: 0.94,
    headTexture: "/jk-headband.png", band: [70, 174, 2030, 405],
    clip: [290, 65, 286, 360],
    dress: [617, 66, 576, 455], skirt: [363, 130, 52],
    collar: [133, 537, 526, 392], bib: [214, 111, -18, 16],
    sleeve: [772, 528, 253, 411], cuff: 0.94, armWidth: 99,
    shoe: [799, 937, 312, 288], ankle: [103, 96, 0.35, 0.155, 0.045],
    stocking: [817, 993, 182, 30],
  },
  afterflare: {
    headTexture: "/afterflare-head.png", headpiece: true, tintHair: true, headScale: 0.93,
    earOffsets: [[20, 12], [-4, 10]],
    dress: [529, 174, 703, 472], skirt: [394, 141, 64], bodiceDrop: 107,
    collar: [42, 63, 514, 485], bib: [235, 147, -21],
    detachedSleeves: true, charm: [562, 895, 115, 312],
    shoe: [852, 717, 292, 476], ankle: [101, 145, 0.314, 0.241, 0.05],
    stocking: [864, 779, 157, 49],
  },
};

window.createOutfit = function (model, textures, fit) {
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
  const anchors = [15, 16, 17, 18, 74, 78, 81, 90, 94, 99, 103, 106, 109, 112, 115, 118,
                   126, 129, 130, 131, 133, 134, 137, 138];
  if (fit.tintHair) anchors.push(146, 147, 148, 149, 150, 151);
  if (fit.headpiece) anchors.push(29, 30, 31, 32, 33, 34, 35, 37, 152);
  if (typeof original !== "function" || anchors.some(n => !mesh[n]) ||
      (fit.headpiece && (mesh[16].length < 430 || mesh[17].length < 422 ||
                        textures[1]?.width !== 1254 || textures[1].height !== 1254)) ||
      mesh[18].length !== 212 || mesh[112].length !== 162 || mesh[131].length !== 140 ||
      atlas.width !== 1254 || atlas.height !== 1254) {
    throw new Error("Unsupported outfit mesh or atlas");
  }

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
      for (let p = 0; p < xy.length; p += 2) {
        const [px, py] = position(local[p], local[p + 1]);
        xy[p] = (px - 800) / unit;
        xy[p + 1] = (546 - py) / unit;
      }
      renderer.setIsCulling(false);
      original.call(renderer, texture, triangles.length, xy.length / 2, triangles, xy, uv, alpha, 0, false);
    };
  }
  const headSlot = fit.headTexture ? slot + 1 : slot;
  const hat = fit.hat && piece(...fit.hat, 6, 4, { texture: headSlot });
  const band = fit.band && piece(...fit.band, 1, 1, { texture: headSlot });
  const clip = fit.clip && piece(...fit.clip);
  // The shoulder cutout beside the skirt extends into the top left corner.
  const coat = fit.bodiceDrop ? piece(...fit.dress, 16, 12, {
    seam: (u, v) => v + (1 - v) * Math.max(0, 0.52 - 5 * u),
  }) : piece(...fit.dress, 12, 10);
  const hourglass = fit.charm && piece(...fit.charm);
  const bareArm = fit.detachedSleeves && piece(...fit.stocking, 12, 18);
  const drape = fit.detachedSleeves && makeDrape();
  // The skirt intrudes into the bottom-right corner of Afterflare's bodice.
  const collar = piece(...fit.collar, 24, 6, {
    texture: fit.separateCollar ? headSlot : slot,
    seam: drape ? (u, v) => v * (1 - 3 * Math.max(0, u - 0.91)) : undefined,
  });
  // ArtMesh109 shares its neck with the original high collar. Sample only
  // the exposed skin between the jaw and that collar, including its outline.
  const neckSkin = piece(3669, 3160, 162, 20, 12, 6, {
    texture: 0, sample: (u, v) => Math.min(1, 0.1 + u * 2) * v,
  });
  const [sx, sy, sw, sh] = fit.sleeve || [];
  const upper = !drape && piece(sx, sy, sw, sh * 0.46, 1, 16, { sample: (_, v) => Math.sin(Math.PI * v) });
  // End the sleeve at the curved inner seam, over the glove's ribbed band.
  const sleeve = !drape && piece(...fit.sleeve, 10, 10, {
    seam: (u, v) => v * (fit.cuff ?? (0.91 + 0.055 * Math.min(1, ((u - 0.5) / 0.30) ** 2))),
  });
  const gloves = fit.hands?.map(rect => piece(...rect));
  const armWidth = fit.armWidth ?? 101;
  // Seam through the inner lip of the fleece cuff. Both strips use the
  // same curve so the stocking can pass between the back and front lips.
  const [bootWidth, bootHeight, opening, depth, curvature] = fit.ankle;
  const rim = u => fit.stocking ? (fit.stocking[1] + fit.stocking[3] - fit.shoe[1]) / fit.shoe[3]
    : depth - curvature * Math.min(1, ((u - opening) / 0.35) ** 2);
  const bootBack = !fit.stocking && piece(...fit.shoe, 16, 1, { seam: (u, v) => v * rim(u) });
  const bootFront = piece(...fit.shoe, 16, 1, { seam: (u, v) => rim(u) + v * (1 - rim(u)) });
  const stocking = fit.stocking && piece(...fit.stocking, 12, 6);
  // The original transformation device shares its mesh with bare fingers.
  // Trace the device silhouette in the original atlas, excluding fingertips.
  const deviceTop = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0.215, 0.224, 0.224, 0.225, 0.226, 0.232, 0.26, 0.32, 0.43, 0.55];
  const deviceBottom = [1, 1, 1, 0.73, 0.72, 0.72, 0.72, 0.70, 0.70, 0.70, 0.73, 0.75, 0.79, 0.84, 0.85, 0.86, 0.85, 0.82, 0.76];
  const device = piece(267, 3609, 188, 127, deviceTop.length - 1, 1, {
    texture: 0,
    seam: (u, v) => (v ? deviceBottom : deviceTop)[Math.round(u * (deviceTop.length - 1))],
  });

  function drawDevice() {
    const a = point(90, 1), b = point(90, 0), c = point(90, 3);
    device((u, v) => offset(mix(a, b, u), (c[0] - a[0]) * v, (c[1] - a[1]) * v), opacity(90));
  }

  function place(draw, at, width, height, rotation = 0, pivotY = 0.5) {
    const cos = Math.cos(rotation), sin = Math.sin(rotation);
    draw((u, v) => {
      const x = (u - 0.5) * width, y = (v - pivotY) * height;
      return offset(at, x * cos - y * sin, x * sin + y * cos);
    });
  }

  function drawHat() {
    if (!hat) return;
    const [width, height, pivot, dx, dy, roll = 0] = fit.head;
    // Fasten the brim to opposite temples on the original headband.
    const left = point(18, 78), right = point(18, 29);
    const tilt = angle(left, right) + 0.12;
    const cos = Math.cos(tilt), sin = Math.sin(tilt);
    if (!fit.fullCap) {
      const anchor = offset(mix(left, right, 0.5), dx * cos - dy * sin, dx * sin + dy * cos);
      place(hat, anchor, width, height, tilt + roll, pivot);
      return;
    }
    const base = offset(mix(left, right, 0.5), dx, dy);
    const crown = mix(point(16, 72), point(17, 65), 0.5);
    hat((u, v) => {
      const x = (u - 0.5) * width, y = (v - pivot) * height;
      const t = Math.max(0, 1 - v / pivot);
      return [base[0] + cos * x - sin * y + t * (crown[0] - base[0] - 21) * 0.4,
              base[1] + sin * x + cos * y];
    });
  }

  // Reuse the six original moving locks, including their outlines and physics.
  // Pack their UV rectangles into a small tint layer once, never per frame.
  const locks = new Map();
  const lockSlot = slot + textures.length;
  if (fit.tintHair) {
    const source = model.textures[0].baseTexture.resource.source;
    const canvas = document.createElement("canvas");
    canvas.width = 1024;
    canvas.height = 512;
    const ctx = canvas.getContext("2d");
    let x = 3;
    for (let n = 146; n <= 151; n++) {
      const uv = core.getDrawableVertexUvs(index[n]);
      const us = uv.filter((_, i) => i % 2 === 0);
      const vs = uv.filter((_, i) => i % 2 === 1);
      const left = Math.min(...us), top = Math.max(...vs);
      const w = (Math.max(...us) - left) * source.width;
      const h = (top - Math.min(...vs)) * source.height;
      const width = Math.ceil(w * 0.41), height = Math.ceil(h * 0.41);
      const src = [left * source.width, (1 - top) * source.height, w, h];
      const dst = [x, 3, width, height];
      const tone = ctx.createLinearGradient(x, 3, x, 3 + height);
      tone.addColorStop(0, "#ffffff");
      const fade = n === 147 ? 0.36 : 0.20;
      tone.addColorStop(fade, "#ffffff");
      tone.addColorStop(0.52, "#bed4ee");
      const outer = n === 147 || n === 150;
      tone.addColorStop(0.69, outer ? "#7ab5cb" : "#99b7d5");
      tone.addColorStop(0.95, outer ? "#4bf3df" : "#549bc0");
      ctx.save();
      ctx.beginPath();
      ctx.rect(...dst);
      ctx.clip();
      ctx.drawImage(source, ...src, ...dst);
      // Leave the untinted roots intact: multiplying translucent edges by
      // white before applying alpha a second time leaves a pale seam.
      ctx.beginPath();
      const start = height * fade;
      ctx.rect(x, 3 + start, width, height - start);
      ctx.clip();
      ctx.globalCompositeOperation = "multiply";
      ctx.fillStyle = tone;
      ctx.fillRect(...dst);
      ctx.globalCompositeOperation = "destination-in";
      ctx.drawImage(source, ...src, ...dst);
      ctx.restore();
      locks.set(n, uv.map((v, i) => i % 2
        ? 1 - (3 + (top - v) * source.height * height / h) / canvas.height
        : (x + (v - left) * source.width * width / w) / canvas.width));
      x += width + 6;
    }
    textures.push(PIXI.Texture.from(canvas));
  }

  const headpiece = fit.headpiece && makeAfterflareHeadpiece();
  // The shorter temple lock leaves more of the rear hair visible. Give the
  // crown and the long lock below the pin a common contour at their seam.
  const rearHair = new Map();
  if (headpiece) {
    for (const n of [147, 152]) {
      rearHair.set(n, new Float32Array(mesh[n].length));
    }
  }

  function fitRearHair(n, positions) {
    const out = rearHair.get(n);
    const [cx, cy] = point(16, 75);
    // The crown's left edge tilts on a nod. Match the root to that edge,
    // then taper the adjustment to zero before the swinging ends.
    const lean = (mesh[152][6] - mesh[152][2]) * unit;
    const rootShift = 19 + Math.max(0, Math.min(4, lean * 0.1));
    for (let i = 0; i < positions.length; i += 2) {
      const side = Math.max(0, Math.min(1, (cx - 20 - (800 + positions[i] * unit)) / 145));
      const height = (546 - positions[i + 1] * unit - cy - 192) / 255;
      const shift = n === 152 ? 16 : rootShift * Math.max(0, 1 - height * height) ** 2;
      out[i] = positions[i] - side * shift / unit;
      out[i + 1] = positions[i + 1];
    }
    return out;
  }

  function makeAfterflareHeadpiece() {
    // Keep the chosen silver butterfly, crystal and white ties. The hair and
    // face underneath use the model's animated strands and expression meshes.
    const canvas = document.createElement("canvas");
    canvas.width = 768;
    canvas.height = 1080;
    const ctx = canvas.getContext("2d");
    const outlines = new Path2D(
      "M188 273 Q232 315 254 349 Q266 406 269 453 L294 493 L264 537 L260 531 " +
      "Q229 596 235 690 L195 680 L170 686 L175 630 L158 618 L133 613 Q157 534 236 502 " +
      "L230 493 L233 488 L175 490 Q147 491 126 457 L99 417 L182 418 L231 451 L179 386 Q176 377 188 273Z " +
      "M555 311 Q621 318 650 355 L660 345 L667 354 Q692 317 756 309 L733 376 L712 388 " +
      "Q725 397 720 434 Q685 426 669 405 L660 417 L650 405 Q631 425 596 434 Q589 407 597 395 L606 387 L583 376Z");
    ctx.save();
    ctx.clip(outlines);
    ctx.drawImage(textures[1].baseTexture.resource.source, 0, 0);
    ctx.restore();

    // Extend the circlet under both moving temple locks. Only the centre
    // section between them is visible, including when the head turns.
    const gradient = ctx.createLinearGradient(0, 750, 0, 917);
    gradient.addColorStop(0, "#b6b1ca");
    gradient.addColorStop(0.55, "#f1eff9");
    gradient.addColorStop(1, "#c6c2de");
    const bandShape = new Path2D("M10 996 Q76 865 170 826 C310 760 513 724 648 793 " +
                                 "Q712 836 720 898 C573 827 309 806 10 996Z");
    ctx.fillStyle = gradient;
    ctx.fill(bandShape);
    ctx.save();
    ctx.clip(bandShape);
    ctx.strokeStyle = "#ffffff80";
    ctx.lineWidth = 4;
    for (let x = -180; x < 900; x += 114) {
      ctx.beginPath();
      ctx.moveTo(x, 735);
      ctx.lineTo(x + 237, 963);
      ctx.moveTo(x, 735);
      ctx.lineTo(x - 220, 963);
      ctx.stroke();
    }
    ctx.restore();
    ctx.lineWidth = 9;
    ctx.strokeStyle = "#594d5d";
    ctx.stroke(bandShape);

    const texture = slot + textures.length;
    textures.push(PIXI.Texture.from(canvas));
    const pin = piece(92, 265, 214, 436, 1, 1, { texture });
    const jewel = piece(550, 304, 214, 136, 1, 1, { texture });
    const circlet = piece(0, 700, 730, 340, 1, 1, { texture });
    function drawBand() {
      const pivot = offset(point(18, 0), -1, 36);
      const tilt = angle(point(18, 78), point(18, 29)) + 0.115;
      place(circlet, offset(pivot, -17, 26), 326, 151, tilt);
      place(jewel, pivot, 112, 71, tilt);
    }
    function drawPin() {
      const root = point(16, 116);
      const roll = angle(root, point(16, 214)) - 1.28;
      place(pin, offset(root, 23, 5), 106, 216, roll, 0.523);
    }
    return { drawBand, drawPin };
  }

  function drawCoat() {
    if (!drape) {
      const top = point(109, 24), base = point(109, 59);
      neckSkin((u, v) => offset(mix(top, base, v), (u - 0.5) * (55 + 36 * v ** 3), 6 * v));
    } else {
      // The tied sash is part of the skirt, in front of the fitted bodice.
      drawCollar();
    }
    const neck = offset(point(109, 52), 17, fit.bodiceDrop ?? 23);
    const [width, length, rise] = fit.skirt ?? [438, 144, 67];
    const lap = offset(center(129), fit.skirt ? 1 : -16, length);
    const peak = drape ? 0.69 : 0.66;
    // The top follows the shoulders, the lower edge rests on the knees.
    coat((u, v) => {
      const axis = mix(neck, lap, v);
      const fold = fit.skirt ? Math.exp(-(((u - peak) / 0.28) ** 2))
        : Math.exp(-Math.pow((u - 0.65) / 0.21, 4));
      // Carry extra fabric around the ribcage and release it towards the hem.
      const side = Math.min(1, Math.abs(u - 0.5) * 5);
      const ease = drape ? 0 : (gloves ? 0.07 : 0.15) * side * (1 - v * v);
      // Reserve depth for the folded trim even where the skirt arches over the knees.
      const lift = v ** 2.6 + (drape ? 0 : 1.15 * v ** 5 * (1 - v));
      return offset(axis, (u - 0.5) * width * (1 + ease), -rise * fold * lift);
    });
  }

  function drawBoot(leg, args) {
    const near = leg === 134;
    const shoe = leg - 1;
    // The two stockings occupy different fractions of their texture quads.
    const left = mix(point(leg, 1), point(leg, 3), 0.74);
    const right = mix(point(leg, 0), point(leg, 2), 0.74);
    const ankle = mix(left, right, near ? 0.30 : 0.39);
    const tilt = angle(point(shoe, 1), point(shoe, 0)) + (near ? 0.42 : 0.18);
    const cos = Math.cos(tilt), sin = Math.sin(tilt);
    const project = (u, v) => {
      const x = (u - opening) * (near ? bootWidth : bootWidth - 3);
      const y = (v - depth + 0.022) * bootHeight;
      return offset(ankle, x * cos - y * sin, x * sin + y * cos);
    };
    if (stocking) {
      // Both halves meet at exactly the same UV row and ankle tilt.
      const knee = mix(point(leg, 1), point(leg, 0), near ? 0.72 : 0.47);
      // Angle the shins back towards the dangling boots. Keep the far
      // knee behind the sloping outer edge of the skirt as the legs swing.
      if (drape) {
        knee[0] += near ? 16 : 12;
        knee[1] += near ? 8 : 23;
      } else {
        knee[0] += near ? 12 : 8;
        knee[1] += near ? 6 : 19;
      }
      stocking((u, v) => {
        const at = (fit.stocking[0] + u * fit.stocking[2] - fit.shoe[0]) / fit.shoe[2];
        const top = offset(knee, (u - 0.5) * (drape ? 84 : 81), -21 + 15 * (2 * u - 1) ** 2);
        if (!near) top[1] += (drape ? 20 : 14) * u ** 2;
        return mix(top, project(at, rim(at) + 0.006), v);
      });
    } else {
      bootBack(project);
      original.apply(renderer, args);
    }
    bootFront(project);
  }

  // Pose keys are the actual hand drawables. During transitions Cubism
  // cross-fades them, even when two gestures share the same expression.
  // Each row: mesh, palm offset (x, y), wrist rotation, elbow bend.
  const hands = [
    [ // screen left
      [118, -25, 6, 0.62, 0],    // on the seat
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

  // Without mittens, keep the fingers and rings belonging to each gesture.
  // The resting palm shares a texture with the original cuff. Follow its
  // outline from fingertips to wrist to leave that cuff out of the new sleeve.
  const fingers = new Map();
  if (!gloves && !drape) {
    const edge = [0, 0, 0, 0, 0.15, 0.13, 0.06, 0.21, 0.35, 0.47, 0.53, 0.40, 0.39, 0.40, 0.42, 0.44];
    const heel = [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0.98, 0.87, 0.65, 0.44];
    const wrist = [0, 0, 0, 0, 0.15, 0.13, 0.06, -0.03, -0.12, -0.23, -0.28, -0.29, -0.30, -0.27, -0.12, 0.13];
    const palmEdge = (u, v, top) => {
      const i = Math.round(u * 15);
      if (!v) return top[i];
      return v === 1 ? heel[i] : Math.min(0.59, (heel[i] + edge[i]) / 2 + 0.05);
    };
    const palm = piece(751, 3428, 155, 80, 15, 2, {
      texture: 0,
      seam: (u, v) => palmEdge(u, v, wrist),
      sample: (u, v) => palmEdge(u, v, edge),
    });
    fingers.set(118, [palm, 67, 35]);
    for (const id of [74, 78, 81, 94, 99, 103, 115, 126]) {
      const uv = core.getDrawableVertexUvs(index[id]);
      const atlas = model.textures[0];
      const x = uv[2] * atlas.width, y = (1 - uv[1]) * atlas.height;
      const w = (uv[0] - uv[2]) * atlas.width, h = (uv[1] - uv[7]) * atlas.height;
      fingers.set(id, [piece(x, y, w, h, 1, 1, {texture: 0}), w * 0.43, h * 0.43]);
    }
    // The far wrist is hidden inside the original hip sleeve.
    const [hip, w, h] = fingers.get(115);
    fingers.set(130, [hip, -w, h]);
  }
  const bareHands = [
    [[118, -25, 16, 0.55, 0], [115, 0, 0, -1.14, 1], [74, 0, 0, -1.98, 1],
     [94, 0, 0, -2.66, 1], [90, 17, 0, 1.46, 0]],
    [[126, 0, 0, 0.18, 0], [130, -20, 7, 1.18, 1], [78, 0, 0, 1.93, 1],
     [99, 0, 0, 2.68, 1], [81, 0, 0, 2.94, 1], [103, 0, 0, 2.13, 1]],
  ];

  // Afterflare's short cuffs expose the whole hand. Its pivots are at the
  // wrist crease, so a bent wrist never pushes the cuff onto the knuckles.
  const wrists = [
    [[118, -19, -1, 0, 0], [115, -39, -27, -0.77, 1], [74, -18, 8, -1.96, 1],
     [94, -15, 21, -2.67, 1], [90, 33, -2, 1.53, 0]],
    [[126, 6, -7, 0.40, 0], [130, -5, 10, 0.77, 1], [78, 19, 7, 1.87, 1],
     [99, 15, 21, 2.67, 1], [81, 8, 28, 2.57, 1], [103, 19, 11, 2.12, 1]],
  ];
  const poses = drape ? wrists : gloves ? hands : bareHands;

  // Rasterize the silhouettes once, with the wrist at (0, 0) in each cell.
  function makeHands() {
    const canvas = document.createElement("canvas");
    canvas.width = 768;
    canvas.height = 512;
    const ctx = canvas.getContext("2d");
    const texture = slot + textures.length;
    textures.push(PIXI.Texture.from(canvas));
    function shape(i, outline, shade, creases, ring) {
      const x = (i % 3) * 256, y = Math.floor(i / 3) * 256;
      ctx.save();
      ctx.translate(x + 128, y + 68);
      ctx.scale(3, 3);
      ctx.lineJoin = ctx.lineCap = "round";
      const path = new Path2D(outline);
      const skin = ctx.createLinearGradient(0, -3, 0, 41);
      skin.addColorStop(0, "#f8dbd3");
      skin.addColorStop(0.44, "#fff3ed");
      skin.addColorStop(1, "#ffe8df");
      ctx.fillStyle = skin;
      ctx.fill(path);
      ctx.save();
      ctx.clip(path);
      ctx.fillStyle = "#edb8ab";
      ctx.fill(new Path2D(shade));
      ctx.restore();
      ctx.strokeStyle = "#ae7064";
      ctx.lineWidth = 1.45;
      ctx.stroke(new Path2D(creases));
      ctx.strokeStyle = "#56383f";
      ctx.lineWidth = 1.95;
      ctx.stroke(path);
      if (ring) {
        ctx.lineWidth = 3;
        ctx.strokeStyle = "#8b203b";
        ctx.stroke(new Path2D(ring));
        ctx.lineWidth = 1;
        ctx.strokeStyle = "#ff9292";
        ctx.stroke(new Path2D(ring));
      }
      ctx.restore();
      return piece(x + 8, y + 8, 240, 240, 1, 1, {texture});
    }
    const lap = shape(0,
      "M-12 -9 L-13 1 C-14 6 -24 14 -24 22 Q-24 29 -18 24 L-15 20 " +
      "L-17 35 C-18 41 -12 42 -9 37 Q-9 44 -3 43 Q0 42 2 38 " +
      "Q7 43 11 36 L13 30 Q18 34 20 28 C23 17 16 8 14 1 L13 -9 Z",
      "M-26 17 Q-24 26 -13 12 L-13 22 L-16 33 Q-15 40 -9 36 Q-4 44 2 36 " +
      "Q7 40 12 28 Q20 32 19 17 L25 27 L17 46 L-28 47 Z",
      "M-9 37 Q-7 30 -7 22 M2 38 Q4 31 3 23 M13 30 Q14 27 12 21 M-15 20 L-14 16");
    const reach = shape(1,
      "M-13 -9 L-13 0 C-15 7 -23 14 -23 23 Q-23 29 -17 26 L-14 22 " +
      "L-13 38 Q-12 44 -5 41 Q0 48 5 42 Q12 44 14 37 L15 33 " +
      "Q21 35 22 28 C23 17 17 9 14 0 L13 -9 Z",
      "M-24 19 Q-22 27 -14 15 L-11 37 Q-10 41 -5 38 Q0 45 5 39 " +
      "Q11 40 14 30 Q20 33 21 20 L26 43 L-26 48 Z",
      "M-14 22 L-14 16 M-5 41 L-5 21 M5 42 Q6 33 5 22 M15 33 L14 19");
    // The index pad touches the chin. The other fingers curl behind it.
    const chin = shape(2,
      "M-12 -8 L-12 1 C-13 10 -19 17 -14 25 L-12 29 Q-12 37 -7 46 " +
      "C-5 51 2 49 1 44 L-2 30 Q3 35 9 31 Q16 31 18 25 Q23 23 21 16 " +
      "Q20 12 16 8 L12 1 L12 -8Z",
      "M-16 15 Q-12 20 -11 28 Q-7 41 -3 49 L-11 52 L-21 35Z " +
      "M0 26 Q7 31 10 27 Q15 27 17 23 Q21 21 19 15 L25 20 L20 34 L0 36Z",
      "M-2 30 L-4 23 M9 31 Q10 25 5 21 M18 25 L13 19 M-12 29 Q-9 21 -12 17");
    // On the waist the thumb rests above the four fingers on the sash.
    const hip = shape(4,
      "M-12 -13 L-12 0 C-13 7 -20 9 -22 16 Q-23 22 -16 19 " +
      "Q-18 26 -14 36 Q-12 41 -6 37 Q-2 46 4 39 Q11 42 13 33 " +
      "Q19 35 19 29 Q20 19 15 9 L12 0 L12 -13Z",
      "M-23 12 Q-21 19 -15 15 L-17 22 L-24 22Z M-19 25 Q-12 40 -7 34 " +
      "Q-1 42 4 36 Q10 39 13 30 Q17 33 19 24 L22 45 L-20 45Z",
      "M-16 19 L-14 15 M-6 37 Q-10 28 -8 22 M4 39 Q1 31 2 23 M13 33 Q12 26 11 22");
    // Flatten the fingertips on the seat and fold the thumb alongside.
    const seat = shape(3,
      "M-9 -13 L-14 -3 C-19 2 -32 3 -38 16 Q-41 21 -36 22 Q-39 28 -33 27 " +
      "Q-34 33 -28 32 Q-26 36 -20 32 L-11 28 Q-16 35 -8 35 L2 34 " +
      "C11 33 11 21 13 10 L17 -4 Z",
      "M-39 16 Q-37 24 -32 17 L-35 26 L-30 23 Q-32 33 -25 28 Q-24 32 -10 25 " +
      "Q-14 33 -4 32 Q10 32 12 8 L17 37 L-39 37 Z",
      "M-36 22 Q-33 15 -27 12 M-33 27 Q-28 18 -21 16 M-28 32 Q-23 24 -14 21 M-11 28 Q-7 23 -3 23",
      "M-28 13 Q-24 13 -23 17");
    const styles = {118: seat, 126: lap, 81: chin, 115: hip, 130: hip};
    return (gesture, side, wrist, rotation) => {
      if (gesture === 90) return; // The device includes the gripping fingers.
      const draw = styles[gesture] || reach;
      const flip = !side && draw !== seat;
      place(draw, wrist, flip ? -80 : 80, 80, rotation, 0.25);
    };
  }
  const drawPalm = drape && makeHands();

  // A few gestures swap the entire hand in two frames. Ease just the
  // wrist across that jump, using the model clock (independent of frame rate).
  const previous = [];
  function armPose(side) {
    const joint = side ? point(131, 58) : point(112, 66);
    const shoulder = drape ? offset(point(109, 53), side ? 93 : -93, 41)
      : gloves ? offset(joint, side ? 6 : -5, 0) : offset(joint, side ? 11 : 2, side ? -6 : -9);
    let elbow = side ? point(131, 12) : point(112, 21);
    if (drape) {
      // Let both elbows flare slightly as the hands settle on the hips.
      const hip = opacity(side ? 130 : 115);
      elbow = mix(elbow, offset(shoulder, side ? 51 : -54, side ? 76 : 81), hip);
    }
    let x = 0, y = 0, rotation = 0, bend = 0, weight = 0;
    let gesture, strongest = 0, handAngle, grip;
    for (const [id, dx, dy, turn, flex] of poses[side]) {
      const alpha = opacity(id);
      if (alpha <= 0) continue;
      const pivot = center(id);
      const angleZ = angle(point(id, 1), point(id, 0));
      if (drape && id === 90) {
        // The original prop rotates with the fingers. Follow its local wrist.
        grip = offset(pivot, dx * Math.cos(angleZ) - dy * Math.sin(angleZ),
          dx * Math.sin(angleZ) + dy * Math.cos(angleZ));
      }
      if (alpha > strongest) {
        strongest = alpha;
        gesture = id;
        handAngle = angleZ;
      }
      x += (pivot[0] + dx) * alpha;
      y += (pivot[1] + dy) * alpha;
      rotation += (turn + angleZ) * alpha;
      bend += flex * alpha;
      weight += alpha;
    }
    const last = previous[side];
    if (!weight) return last;
    let hand = grip && gesture === 90 ? grip : [x / weight, y / weight];
    rotation /= weight;
    bend /= weight;
    const time = model.elapsedTime;
    // The device and its wings are driven directly by the source motion.
    if (last && (side || opacity(90) === 0)) {
      const dt = Math.max(0, time - last.time);
      const t = 1 - Math.exp(-dt / 56);
      hand = mix(last.hand, hand, t);
      rotation = last.rotation + (rotation - last.rotation) * t;
      bend = last.bend + (bend - last.bend) * t;
    }
    const pose = {side, shoulder, elbow, hand, rotation, bend, time, gesture, handAngle};
    previous[side] = pose;
    return pose;
  }

  function upperArm({shoulder, elbow}) {
    const direction = angle(shoulder, elbow) - Math.PI / 2;
    const length = Math.hypot(elbow[0] - shoulder[0], elbow[1] - shoulder[1]);
    place(upper, mix(shoulder, elbow, 0.42), armWidth - 10, length + 49, direction);
  }

  function drawHand(gesture, hand, handAngle, side, rotation) {
    if (gloves) {
      place(gloves[side], hand, 79, 84, rotation);
    } else if (gesture !== 90) {
      const [draw, w, h] = fingers.get(gesture);
      place(draw, hand, w, h, handAngle);
    }
  }

  // Detached silk sleeves, trailing fabric and the two different wrist
  // wraps share one atlas. Their pivots follow separate points on the arm.
  function makeDrape() {
    const canvas = document.createElement("canvas");
    canvas.width = 1024;
    canvas.height = 512;
    const ctx = canvas.getContext("2d");
    const texture = slot + textures.length;
    textures.push(PIXI.Texture.from(canvas));
    ctx.lineJoin = ctx.lineCap = "round";
    const ink = "#303961", silver = "#585978";
    function paint(outline, fill, stroke = ink, width = 1.45) {
      const path = new Path2D(outline);
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fill(path);
      }
      if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = width;
        ctx.stroke(path);
      }
    }
    function silk(light, middle, dark, length = 80) {
      const g = ctx.createLinearGradient(-8, -12, length * 0.52, length);
      g.addColorStop(0, light);
      g.addColorStop(0.54, middle);
      g.addColorStop(1, dark);
      return g;
    }
    // Both layers share the gold pin at (0, 0). Positive x is outwards.
    const panel = x => {
      ctx.setTransform(2.25, 0, 0, 2.25, x + 106, 84);
      return piece(x + 7, 12, 243, 360, 12, 18, {texture});
    };
    const tail = panel(0);
    const blue = "#29336b";
    const lining = silk("#5685de", "#263d96", "#111f60", 92);
    const satin = silk("#fffefe", "#e7e8fc", "#949acf", 60);
    const frost = silk("#e1e4fc", "#aab7ed", "#4964b5", 50);
    // Long lining and the folded-back edge behind the forearm.
    paint("M-18 7 C-26 26 -6 54 -27 95 Q-12 87 -15 121 " +
      "C1 113 17 91 38 109 Q34 93 42 87 Q58 78 50 64 L27 26Z", lining, blue);
    paint("M-12 19 C-15 44 3 60 -19 97 Q-10 92 -12 111 Q15 71 3 42Z",
      silk("#9ce3ff", "#3489de", "#183487"), null);
    paint("M33 51 Q41 72 19 98 Q29 95 35 103 Q30 86 47 80Z", "#192970", null);
    paint("M51 65 Q49 78 35 85 Q58 82 51 65Z", "#3d5cb3", null);
    for (const [x, y, r] of [[-11,62,1],[-16,82,0.7],[18,88,0.8],[32,81,1],[6,99,1.2]]) {
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fillStyle = "#a8dfff";
      ctx.fill();
    }

    const front = panel(256);
    // Silver arm loop, narrow gold piping, then the blue-to-white lower flounce.
    paint("M-25 -9 Q-10 -5 2 -3 L10 9 L-21 17Z", satin, silver);
    paint("M-22 12 Q-14 4 2 -1 L1 4 Q-13 8 -21 16Z", "#d6a66c", "#815f4a", 0.9);
    paint("M0 1 C-24 11 -21 32 -9 47 Q2 39 16 58 Q36 42 39 34Z", lining, blue);
    const fade = ctx.createLinearGradient(4, 33, 52, 68);
    fade.addColorStop(0, "#a4a8d5");
    fade.addColorStop(0.33, "#f6f6ff");
    fade.addColorStop(0.61, "#83deff");
    fade.addColorStop(0.8, "#336cce");
    fade.addColorStop(1, "#132560");
    paint("M1 8 C13 36 48 51 52 73 C39 56 15 70 6 43 Q-3 33 1 8Z", fade, blue);
    paint("M10 28 Q26 50 46 63 Q30 56 27 60 Q19 41 10 28Z", "#bedbff", null);
    paint("M0 1 C-8 17 -5 43 -7 65 Q-2 57 6 44 Q10 27 0 1Z", satin, silver);
    paint("M-6 55 Q-2 42 6 40 L-6 31Z", "#9ba2d0", null);
    // Curled dark underside remains visible under the white outer fold.
    paint("M3 4 Q40 28 39 33 Q42 42 30 47 Q19 33 6 27Z", frost, blue);
    paint("M38 33 Q33 26 12 29 Q13 33 38 33Z", "#44518a", null);
    paint("M1 0 Q-7 18 -8 38 Q-4 34 5 37 Q10 24 6 8Z", satin, silver);
    paint("M1 4 L3 31 L6 21Z", "#a0a7d8", null);
    paint("M0 0 C11 23 33 18 39 33 C30 24 21 35 11 29 Q7 23 0 25Z", satin, silver);
    paint("M1 4 Q13 18 26 23 Q16 21 12 29Z", "#b4b9e2", null);
    paint("M4 5 Q8 19 10 27 Q5 22 1 24Z", "#fffefb", null);
    // Small upright leaf and flat white ribbon at the outside of the arm.
    paint("M0 1 C-10 -12 3 -17 2 -25 Q9 -14 0 1Z", satin, silver, 1.2);
    paint("M0 -2 L3 -20 Q5 -8 0 -2Z", "#a5a9d0", null);
    paint("M-1 0 Q-12 -7 -15 -1 L-8 5Z M1 0 Q10 -1 18 6 L12 10Z", satin, silver, 1.2);
    paint("M1 1 L13 7 L11 8Z M-2 1 L-10 -2 L-8 2Z", "#b4b9db", null);
    paint("M0 1 Q8 -1 5 -7 Q0 -6 0 1Z", "#e4b974", "#856047", 1);
    paint("M-4 -1 Q-2 -6 3 -3 Q6 0 1 4 Q-4 5 -4 -1Z", "#e8b96c", "#73513f", 1.15);
    paint("M-2 -1 L1 -3 L2 0 L-1 2Z", "#fff4d7", null);

    // The thin strap ends at the outside pleat of the bodice.
    ctx.setTransform(2, 0, 0, 2, 448, 440);
    paint("M-10 -21 Q3 -19 6 6 L3 11 Q2 -11 -10 -21Z", "#fafaff", silver, 1.15);
    paint("M-4 -8 L-2 -1 L-6 -4 L0 5 L-1 -3Z", "#3ad6e1", null);
    paint("M-8 14 Q-5 8 5 7 Q12 8 10 14 L5 22 L-3 23 L-5 18",
      silk("#ffffff","#f3effa","#b9bed3",18), silver, 1.2);
    paint("M-4 17 Q2 11 8 11 L-2 19Z", "#b9bcd1", null);
    const strap = piece(422, 388, 52, 104, 1, 1, {texture});

    // Each remaining piece has an 80-unit cell.
    function cell(x, y) {
      ctx.setTransform(3, 0, 0, 3, x + 128, y + 128);
      return piece(x + 8, y + 8, 240, 240, 1, 1, {texture});
    }
    const white = silk("#ffffff", "#edeefa", "#a6abd0", 16);
    function wristWrap(x, chain) {
      const draw = cell(x, 0);
      paint("M-15 -6 Q-26 1 -23 24 Q-13 14 10 10 L17 -6Z", white, silver);
      paint("M-23 24 L-16 4 L-6 8Z", "#babedb", null);
      paint("M-18 -17 Q-3 -21 18 -14 L16 -8 Q23 -5 17 3 Q21 9 17 13 " +
        "Q0 8 -19 9 Q-23 4 -17 -1 Q-22 -5 -17 -10Z", white, silver);
      paint("M-17 -10 Q0 -15 16 -8 Q8 -9 -7 -5Z M-17 -1 Q-1 -4 14 6 " +
        "Q-2 1 -13 4Z", "#b3b6d6", null);
      if (chain) {
        paint("M-19 3 Q0 -1 19 7 L18 14 Q0 7 -20 10Z", "#d7aa65", "#765541", 1.3);
        paint("M-11 4 L-4 4 L-6 8 L-14 8Z", "#ffebbb", null);
      }
      return draw;
    }
    const wrap = wristWrap(512, true);
    const cuff = wristWrap(768, false);

    // The rounded end above the elbow stays the same size while the
    // tapered section below it stretches to the wrist.
    ctx.setTransform(3, 0, 0, 3, 640, 324);
    const skin = ctx.createLinearGradient(-20, 0, 20, 0);
    skin.addColorStop(0, "#f5cfc9");
    skin.addColorStop(0.35, "#fbddd8");
    skin.addColorStop(1, "#ffe5df");
    paint("M-14 52 C-14 31 -20 15 -19 -1 C-18 -24 17 -25 19 -1 " +
      "C21 16 15 33 14 52Z", skin, "#745360", 1.35);
    const forearm = piece(520, 264, 240, 240, 1, 12, {texture});

    // Inlaid glass and gold edging follow the existing four wings.
    const brooch = cell(768, 256);
    for (const flip of [1, -1]) {
      ctx.save();
      ctx.scale(flip, 1);
      paint("M3 -3 Q6 -25 34 -29 Q32 -8 9 -3Z", silk("#42e5ed","#168fbe","#253474"), ink, 1.2);
      paint("M9 -8 Q15 -20 26 -24 L21 -16 L23 -16 Q16 -10 9 -8Z", "#9cfff1", null);
      paint("M9 0 Q23 1 28 11 Q14 8 9 0Z", "#202d65", null);
      paint("M4 7 Q15 9 17 23 L9 16Z", "#87f7e8", null);
      ctx.restore();
    }
    paint("M-4 0 Q-18 -14 0 -15 Q18 -14 4 0 Q19 15 0 18 Q-19 15 -4 0Z",
      silk("#ffecbb","#cf9254","#f9d991", 13), "#583f48", 1.7);
    paint("M-6 -9 Q0 -14 6 -9 L0 -1Z", "#64e0ee", "#694959", 1);
    paint("M0 3 Q12 15 0 15 Q-12 15 0 3Z", "#c61e3b", "#633a4e", 1);
    paint("M0 6 L-3 11 L0 10Z M-4 -10 L0 -10 L-2 -8Z", "#fffefa", null);
    return {tail, front, wrap, cuff, strap, brooch, forearm};
  }

  // Blend the outer shoulder into the exposed upper arm above the armlet.
  function drawBareArm(arm, raised) {
    const {side, shoulder, elbow, hand: wrist, rotation, bend, gesture} = arm;
    const bent = bend >= 0.5;
    if (!raised) {
      // A straight arm is one continuous strip, without an elbow cap.
      const joint = bent ? elbow : wrist;
      const turn = angle(shoulder, joint) - Math.PI / 2;
      const sign = side ? 1 : -1;
      const span = Math.hypot(joint[0] - shoulder[0], joint[1] - shoulder[1]);
      const join = Math.min(0.52, 43 / span);
      const cross = (u, v) => {
        const width = bent ? 42 - 6 * v : 42 - 12 * v;
        const x = sign * (u - 0.5) * width;
        return offset(mix(shoulder, joint, v), x * Math.cos(turn), x * Math.sin(turn));
      };
      bareArm((u, v) => {
        v *= 0.46 + 0.54 * v;
        if (v >= join) return cross(u, v);
        const start = offset(shoulder, (-9 - 8 * u) * sign, 21 - 45 * u);
        const target = cross(u, join);
        const control = offset(shoulder, sign * (35 * u - 14), 27 - 55 * u);
        const t = v / join;
        return mix(mix(start, control, t), mix(control, target, t), t);
      });
    }
    if (raised !== bent) return;
    const turn = angle(bent ? elbow : shoulder, wrist) - Math.PI / 2;
    const cos = Math.cos(turn), sin = Math.sin(turn);
    if (bent) {
      drape.forearm((u, v) => {
        const x = (u - 0.5) * 75;
        const along = v * 80 - 20;
        const y = Math.min(0, along);
        return offset(mix(elbow, wrist, Math.max(0, along) / 52), x * cos - y * sin, x * sin + y * cos);
      });
    }
    drawPalm(gesture, side, wrist, rotation);
    // Turn the cuff partway with the hand, keeping the joint tucked inside.
    const bandAt = offset(wrist, 11 * sin, -11 * cos);
    const flex = Math.atan2(Math.sin(rotation - turn), Math.cos(rotation - turn));
    const roll = turn + 0.30 * flex;
    place(side ? drape.cuff : drape.wrap, bandAt, side ? -74 : 74, 68, roll);
    if (!side) {
      const across = 14 * Math.max(-1, Math.min(1, Math.cos(roll) + Math.sin(roll)));
      const hook = offset(bandAt, across * Math.cos(roll) - 8 * Math.sin(roll),
        across * Math.sin(roll) + 8 * Math.cos(roll));
      place(hourglass, hook, 16, 42, 0.10 * Math.sin(model.elapsedTime * 0.004), 0);
    }
  }

  function drawDrape(arm) {
    const {shoulder, elbow, hand, bend, side} = arm;
    const end = bend >= 0.5 ? elbow : hand;
    const turn = angle(shoulder, end) - Math.PI / 2;
    const span = Math.hypot(end[0] - shoulder[0], end[1] - shoulder[1]);
    const at = mix(shoulder, end, Math.min(0.36, 31 / span));
    const sign = side ? 1 : -1;
    const cos = Math.cos(turn), sin = Math.sin(turn);
    const pin = offset(at, 7 * sign * cos, 7 * sign * sin);
    // Use the same moving clasp and sleeve opening on both sides of the arm.
    // The lower folds are pulled down by gravity when the elbow lifts.
    const length = Math.min(1, span / (bend < 0.5 ? 161 : 112));
    const project = (u, v) => {
      const y = v * 160 - 32;
      const hang = Math.max(0, Math.min(1, (y - 12) / 96));
      const x = sign * (u * 116 - 47 - Math.min(21, Math.max(0, y) * 0.30));
      const wave = Math.sin(model.elapsedTime * 0.0026 - v * 3 + side) * hang * hang * 5;
      const drop = y - Math.max(0, y - 10) * (1 - length) * (1 - hang * 0.65);
      const tilt = turn * (1 - 0.76 * hang);
      return offset(pin, x * Math.cos(tilt) - drop * Math.sin(tilt) + wave,
        x * Math.sin(tilt) + drop * Math.cos(tilt));
    };
    drape.tail(project);
    drawBareArm(arm, false);
    place(drape.strap, offset(shoulder, -13 * sign, -3), sign * 26, 52);
    drape.front(project);
  }

  function forearm({side, shoulder, elbow, hand, rotation, bend, gesture, handAngle}) {
    const wrist = offset(hand, 24 * Math.sin(rotation), -24 * Math.cos(rotation));
    const from = mix(shoulder, elbow, bend);
    const direction = angle(from, wrist) - Math.PI / 2;
    const start = offset(from, 39 * Math.sin(direction), -39 * Math.cos(direction));
    // Cover the original dark wrist band on the lap and chin poses.
    const visibleBand = gesture === 126 || gesture === 81;
    const overlap = gloves ? 12 : visibleBand ? 29 : 22;
    const end = !gloves && gesture === 118 ? offset(hand, 9, 6)
      : offset(wrist, -overlap * Math.sin(rotation), overlap * Math.cos(rotation));
    const rest = (1 - bend) * (side ? 1 : 1 - opacity(90));
    // Bow out around the elbow and turn the cuff in towards the palm.
    const curve = rest * (side ? 22 : -10);
    const delta = Math.atan2(Math.sin(rotation - direction), Math.cos(rotation - direction));
    const cuffTurn = Math.max(-0.95, Math.min(0.95, delta));
    drawHand(gesture, hand, handAngle, side, rotation);
    sleeve((u, v) => {
      const axis = mix(start, end, v);
      const turn = direction + cuffTurn * v - rest * (side ? 0.48 : -0.23) * (1 - v);
      const fullness = 1 + 0.05 * Math.sin(Math.PI * v) - 0.11 * v ** 4;
      const x = (u - 0.5) * (armWidth + (side ? -3 : 3)) * fullness;
      return offset(axis, x * Math.cos(turn) + curve * 6 * v * (1 - v) ** 1.5, x * Math.sin(turn));
    });
  }

  let arms = [];
  function drawArms() {
    const right = armPose(1), left = armPose(0);
    // The original slim palms cross briefly while closing. Keep the padded
    // mittens touching side by side, except during the folded-arms gesture.
    if (gloves && right && left && opacity(94) > 0.1 && opacity(74) < 0.1) {
      const spread = Math.max(0, 57 - (right.hand[0] - left.hand[0])) / 2;
      left.hand[0] -= spread;
      right.hand[0] += spread;
    }
    arms = [right, left].filter(Boolean);
    for (const arm of arms) {
      if (drape) drawDrape(arm);
      else {
        if (arm.bend > 0.24) upperArm(arm);
        if (arm.bend < 0.5) forearm(arm);
      }
    }
    if (!drape) drawCollar();
  }

  function drawCollar() {
    const [width, height, drop, depth = 0] = fit.bib;
    const base = point(109, 53);
    // Shape just the top edge around the neck, keeping the bow and buttons level.
    collar((u, v) => {
      const taper = drape ? 1 - Math.max(0, v - 0.74) * 0.67 : 1;
      let x = (u - 0.5) * width * taper;
      // The original shoulder ends inside the new moving shoulder contour.
      if (drape) x -= Math.sign(x) * Math.max(0, Math.abs(x) - 80) * 0.54;
      const scoop = depth * Math.max(0, 1 - (x / 34) ** 2) * Math.max(0, 1 - v * 3);
      return offset(base, x, drop + height * v + scoop);
    });
    if (drape) place(drape.brooch, offset(base, 1.4, 77), 89, 89);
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
  const savedMatrix = fit.headScale && new Float32Array(16);
  function drawOutfit(texture, count, size, indices, positions) {
    const n = vertices.get(positions);
    if (n === undefined || this.getClippingContextBufferForMask()) {
      return original.apply(this, arguments);
    }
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
    if (n === 15) {
      for (const arm of arms) {
        if (arm.bend >= 0.5) {
          if (drape) drawBareArm(arm, true);
          else forearm(arm);
        }
      }
    }
  }

  function drawLayer(n, positions, args) {
    if (rearHair.has(n)) args[4] = fitRearHair(n, positions);
    if (headpiece) {
      if (n >= 69 && n <= 71) return;
      if (n === 18) {
        renderer.setClippingContextBufferForDraw(null);
        headpiece.drawBand();
        return;
      }
      // Switch expressions at the midpoint of the motion fade. Keep normal
      // eye detail alpha (and blinking) without two sets of lashes at once.
      if (n >= 35 && n <= 38) {
        if (opacity(n) < 0.5) return;
        args[6] = 1;
      } else if (n >= 39 && n <= 56) {
        const special = Math.max(opacity(35), opacity(37));
        if (special >= 0.5) return;
        if (special > 0) args[6] = Math.min(1, args[6] / (1 - special));
      }
    }
    if (ears.has(n)) {
      const leftEar = n <= 31;
      const [dx, dy] = fit.earOffsets[leftEar ? 0 : 1];
      const raised = ears.get(n);
      const crown = headpiece && mix(point(16, 75), point(17, 210), 0.5);
      for (let i = 0; i < raised.length; i += 2) {
        if (headpiece) {
          // Tuck the cut inner edge into the crown, leaving the animated tips
          // clear of the crystal pin. Apply the same fit to all three layers.
          const sign = leftEar ? -1 : 1;
          const distance = (800 + positions[i] * unit - crown[0]) * sign;
          const root = Math.max(0, Math.min(1, (178 - distance) / 148));
          raised[i] = positions[i] + (dx + sign * root * 40) / unit;
          raised[i + 1] = positions[i + 1] + (dy - root * 35) / unit;
          continue;
        }
        // Keep the ear roots seated in the hair around the slanted beret.
        const lift = fit.fullCap ? 1 : Math.max(0, Math.min(1, (positions[i + 1] * unit - 226) / 150));
        raised[i] = positions[i] + lift * dx / unit;
        raised[i + 1] = positions[i + 1] + lift * dy / unit;
      }
      args[4] = raised;
      return original.apply(renderer, args);
    }
    if (locks.has(n)) {
      args[0] = lockSlot;
      args[5] = locks.get(n);
      return original.apply(renderer, args);
    }
    // Anchor hats and pins in the same projection as the temples and ears.
    if (n === 15) {
      original.apply(renderer, args);
      renderer.setClippingContextBufferForDraw(null);
      if (headpiece) headpiece.drawPin();
      else drawHat();
      return;
    }
    // Use the original band layer, behind both side locks but over the bangs.
    if (n === 18 && band) {
      const left = point(18, 78), right = point(18, 29);
      const tilt = angle(left, right) + 0.064;
      const [w, h, dx, dy] = fit.bandFit ?? [338, 146, -6, 0];
      place(band, offset(point(18, 0), dx, dy), w, h, tilt, 0);
      return;
    }
    if ((n === 18 && (fit.fullCap || fit.replaceBand)) || n === 145 || n === 159 || n === 157) return;
    if (n === 69 && clip) {
      const [w, h, dx, dy, turn] = fit.clipFit ?? [110, 133, 16, -75, -0.22];
      place(clip, offset(point(69, 10), dx, dy), w, h, turn);
      return;
    }
    if (hat && !fit.fullCap && n >= 69 && n <= 71) return;
    if (n < 72 || (n >= 84 && n <= 87) || n > 144) {
      return original.apply(renderer, args);
    }
    renderer.setClippingContextBufferForDraw(null);
    if (n === 129) drawCoat();
    if (n === 134 || n === 138) drawBoot(n, args);
    if (n === 106) drawArms();
    if (n === 90) {
      if (gloves) return drawDevice();
      if (drape) {
        // Switch the prop and grip together to avoid a second set of fingers.
        if (!arms.some(arm => arm.gesture === 90)) return;
        args[6] = 1;
      }
      return original.apply(renderer, args);
    }
  }

  // Pixi's default POW2 mode skips non-power-of-two sheets. At desktop size a
  // single pixel spans several stitches, so use trilinear minification.
  for (const texture of textures) {
    texture.baseTexture.setStyle(PIXI.SCALE_MODES.LINEAR, PIXI.MIPMAP_MODES.ON);
    texture.baseTexture.anisotropicLevel = 2;
  }
  return {
    enable(on) {
      previous.length = 0;
      if (on) model.textures.push(...textures);
      else model.textures.splice(slot, textures.length);
      renderer.drawMesh = on ? drawOutfit : original;
    },
    dispose() {
      for (const texture of textures) texture.destroy(true);
    },
  };
};
