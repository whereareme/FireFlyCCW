"use strict";

// Bake once in UV space. Source-atop preserves the artist's coverage at lace,
// cutouts and antialiased edges. Leave gutters between the mipmapped strips.
window.makeOutfitFabric = function (atlas, fit) {
  const source = atlas.baseTexture.resource.source;
  const canvas = document.createElement("canvas");
  const edge = atlas.width + 16;
  canvas.width = edge + 218;
  canvas.height = Math.max(atlas.height, 1156);
  const ctx = canvas.getContext("2d");
  ctx.drawImage(source, 0, 0);
  const stocking = [edge, 16, 192, 256];
  const shadow = [edge, 288, 192, 192];
  const upper = [edge, 500, 202, 205];
  const otherSleeve = [edge, 724, 202, 416];

  const contact = ctx.createRadialGradient(edge + 96, 384, 0, edge + 96, 384, 96);
  contact.addColorStop(0, "#3b2a4a40");
  contact.addColorStop(0.5, "#3b2a4a1a");
  contact.addColorStop(1, "#3b2a4a00");
  ctx.fillStyle = contact;
  ctx.fillRect(...shadow);

  function light([x, y, width, height], vertical, horizontal, opening) {
    ctx.save();
    // The 400 x 300 neckline coordinates also work for mirrored panels.
    ctx.translate(x, y);
    ctx.scale(width / 400, height / 300);
    ctx.beginPath();
    ctx.rect(0, 0, 400, 300);
    ctx.clip();
    ctx.globalCompositeOperation = "source-atop";
    function wash(dx, dy, stops) {
      const gradient = ctx.createLinearGradient(0, 0, dx, dy);
      for (const [t, color] of stops) gradient.addColorStop(t, color);
      ctx.fillStyle = gradient;
      ctx.fillRect(0, 0, 400, 300);
    }
    wash(0, 300, vertical);
    if (horizontal) wash(400, 0, horizontal);
    if (opening) {
      const skin = ctx.createLinearGradient(0, 20, 0, 130);
      skin.addColorStop(0, "#f4c8be");
      skin.addColorStop(1, "#fde2d8");
      ctx.fillStyle = skin;
      ctx.fill(new Path2D(opening));
    }
    ctx.restore();
  }

  const round = [[0, "#49366314"], [0.4, "#fff1da09"], [0.65, "#fff1da00"], [1, "#49366316"]];
  light(fit.dress, [[0, "#fff1da0c"], [0.36, "#49366312"], [0.64, "#fff1da0a"],
    [0.82, "#49366300"], [1, "#49366313"]], round);
  if (!fit.separateCollar) {
    light(fit.collar, [[0, "#49366314"], [0.48, "#fff1da0c"], [1, "#4936630a"]],
      null, fit.collarOpening);
  }
  if (fit.sleeve) {
    const [x, y, w, h] = fit.sleeve;
    if (fit.fleeceLip) {
      // Extend the front fleece over the empty opening, retaining the
      // rounded outline that overlaps the hand or mitten.
      ctx.save();
      ctx.clip(new Path2D(fit.fleeceLip));
      ctx.globalCompositeOperation = "source-atop";
      const fur = ctx.createLinearGradient(0, y + h - 37, 0, y + h);
      fur.addColorStop(0, "#ddc6c7");
      fur.addColorStop(1, "#b595a6");
      ctx.fillStyle = fur;
      ctx.fillRect(x, y, w, h);
      ctx.restore();
    }
    // Copy from the unlit source so the second arm never receives two washes.
    ctx.drawImage(source, x, y, w, h * 0.46, ...upper);
    ctx.drawImage(source, ...fit.sleeve, ...otherSleeve);
    for (const rect of [fit.sleeve, otherSleeve, upper]) {
      light(rect, [[0, "#fff1da0e"], [0.36, "#49366300"], [0.8, "#49366310"], [1, "#49366304"]], round);
    }
  }
  if (fit.stocking) {
    ctx.drawImage(source, ...fit.stocking, ...stocking);
    light(stocking, [[0, "#3b2a4a28"], [0.4, "#54406c10"], [0.78, "#54406c00"]], round);
  }
  return {texture: PIXI.Texture.from(canvas), stocking, shadow, upper, otherSleeve};
};
