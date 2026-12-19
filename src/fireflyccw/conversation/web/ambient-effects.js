"use strict";
(() => {
  const palettes = {
    "chat-classic-dark": {wing: "#62f0cb", edge: "#f3cb7e", halo: "#e5a2ca", body: "#edfff8", alpha: 0.58, composite: "lighter"},
    "chat-classic-light": {wing: "#1a9476", edge: "#c58a2e", halo: "#b87aa0", body: "#276a57", alpha: 0.40, composite: "source-over"},
    "chat-spring-dark": {wing: "#f5a5c0", edge: "#7ae3b5", halo: "#e5df74", body: "#fff4f7", alpha: 0.56, composite: "lighter"},
    "chat-spring-light": {wing: "#cc5880", edge: "#1f8a67", halo: "#bfa52e", body: "#9c385c", alpha: 0.42, composite: "source-over"},
    "chat-afterflare-dark": {wing: "#6ee7f8", edge: "#f7d27a", halo: "#b89eff", body: "#f2fbff", alpha: 0.62, composite: "lighter"},
    "chat-afterflare-light": {wing: "#1977b8", edge: "#c28e2c", halo: "#6c7ce0", body: "#124e7d", alpha: 0.42, composite: "source-over"},
    "chat-sam-dark": {wing: "#48f5b8", edge: "#ff9c4a", halo: "#7affd8", body: "#ecfff8", alpha: 0.62, composite: "lighter"},
    "chat-sam-light": {wing: "#0c8c69", edge: "#d4621c", halo: "#2cb890", body: "#0b543f", alpha: 0.42, composite: "source-over"},
    "writing-dark": {wing: "#f3cb7e", edge: "#fff0cb", halo: "#e5ba80", body: "#fff6e1", alpha: 0.44, composite: "lighter"},
    "writing-light": {wing: "#b57922", edge: "#d2b782", halo: "#cba36c", body: "#91652c", alpha: 0.32, composite: "source-over"},
    "code-dark": {wing: "#7cb7ff", edge: "#c3dfff", halo: "#9aa7ef", body: "#edf6ff", alpha: 0.46, composite: "lighter"},
    "code-light": {wing: "#3269c2", edge: "#8ea0e0", halo: "#7fa8de", body: "#264f94", alpha: 0.34, composite: "source-over"},
  };
  const random = (min, max) => min + Math.random() * (max - min);
  const MAX_CANVAS_PIXELS = 3_000_000;
  const mode = () => document.body.dataset.appMode === "writing" ? "writing" : document.body.dataset.appMode === "code" ? "code" : "chat";
  const theme = () => document.documentElement.dataset.theme === "light" ? "light" : "dark";
  const fireflyTheme = () => {
    const value = document.documentElement.dataset.fireflyTheme;
    return value === "spring" || value === "afterflare" || value === "sam" ? value : "classic";
  };
  const palette = () => palettes[mode() === "chat" ? `chat-${fireflyTheme()}-${theme()}` : `${mode()}-${theme()}`];

  function glow(color) {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 48;
    const ctx = canvas.getContext("2d");
    const light = ctx.createRadialGradient(24, 24, 0, 24, 24, 24);
    light.addColorStop(0, color);
    light.addColorStop(0.18, `${color}99`);
    light.addColorStop(1, `${color}00`);
    ctx.fillStyle = light;
    ctx.fillRect(0, 0, 48, 48);
    return canvas;
  }

  function prepare(pal) {
    // Cache the Bézier wings and glow once, rather than blur paths on every frame.
    const wing = document.createElement("canvas");
    wing.width = 80;
    wing.height = 128;
    const ctx = wing.getContext("2d");
    ctx.scale(2, 2);
    ctx.translate(4, 32);
    const paint = ctx.createLinearGradient(0, -16, 24, 19);
    paint.addColorStop(0, pal.wing);
    paint.addColorStop(0.65, pal.wing);
    paint.addColorStop(1, pal.edge);
    ctx.fillStyle = paint;
    ctx.strokeStyle = pal.edge;
    ctx.lineWidth = 0.65;
    ctx.beginPath();
    ctx.moveTo(0, -2);
    ctx.bezierCurveTo(7, -16, 25, -27, 26, -16);
    ctx.bezierCurveTo(29, -4, 15, 3, 3, 4);
    ctx.bezierCurveTo(17, 0, 25, 7, 17, 17);
    ctx.bezierCurveTo(11, 25, 5, 14, 0, 5);
    ctx.closePath();
    ctx.globalAlpha = 0.42;
    ctx.fill();
    ctx.globalAlpha = 0.90;
    ctx.stroke();
    ctx.strokeStyle = pal.body;
    ctx.lineWidth = 0.45;
    ctx.globalAlpha = 0.65;
    ctx.beginPath();
    ctx.moveTo(1, 1);
    ctx.bezierCurveTo(7, -4, 16, -15, 23, -17);
    ctx.moveTo(7, -5);
    ctx.quadraticCurveTo(16, -4, 23, -9);
    ctx.moveTo(1, 4);
    ctx.quadraticCurveTo(10, 8, 15, 16);
    ctx.stroke();
    pal.sprite = wing;
    pal.glow = glow(pal.halo);
    pal.sparks = [glow(pal.wing), glow(pal.edge), glow(pal.halo)];
  }

  function draw(ctx, x, y, size, angle, wingPhase, opacity, pal = palette()) {
    if (!pal.sprite) prepare(pal);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.scale(size / 26, size / 26);
    ctx.globalCompositeOperation = pal.composite;
    ctx.globalAlpha *= opacity;
    const alpha = ctx.globalAlpha;
    ctx.globalAlpha = alpha * 0.20;
    ctx.drawImage(pal.glow, -42, -42, 84, 84);
    ctx.globalAlpha = alpha;
    for (const side of [-1, 1]) {
      ctx.save();
      const perspective = 0.18 + 0.82 * Math.abs(Math.cos(wingPhase + side * 0.14));
      ctx.scale(side * perspective, 1);
      ctx.drawImage(pal.sprite, -4, -32, 40, 64);
      ctx.restore();
    }
    ctx.strokeStyle = pal.body;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, -7);
    ctx.quadraticCurveTo(1.5, 1, 0, 10);
    ctx.moveTo(0, -5);
    ctx.quadraticCurveTo(-2, -11, -5, -12);
    ctx.moveTo(0, -5);
    ctx.quadraticCurveTo(2, -11, 5, -12);
    ctx.stroke();
    ctx.restore();
  }

  function drawFeather(ctx, x, y, size, angle, swayPhase, opacity, pal = palette()) {
    if (!pal.sprite) prepare(pal);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle + Math.sin(swayPhase) * 0.16);
    const scale = size / 14;
    ctx.scale(scale, scale);
    ctx.globalCompositeOperation = pal.composite;
    ctx.globalAlpha *= opacity;
    const alpha = ctx.globalAlpha;
    ctx.globalAlpha = alpha * 0.24;
    ctx.drawImage(pal.glow, -28, -28, 56, 56);
    ctx.globalAlpha = alpha;
    // Translucent golden quill vane
    const vane = ctx.createLinearGradient(-10, -14, 10, 14);
    vane.addColorStop(0, pal.edge);
    vane.addColorStop(0.55, pal.wing);
    vane.addColorStop(1, pal.halo);
    ctx.fillStyle = vane;
    ctx.strokeStyle = pal.edge;
    ctx.lineWidth = 0.7;
    ctx.beginPath();
    ctx.moveTo(0, -14);
    ctx.bezierCurveTo(6.5, -10, 7.5, -1, 4.2, 5.5);
    ctx.lineTo(1.8, 3.8);
    ctx.lineTo(3.4, 7.2);
    ctx.bezierCurveTo(2, 9.5, 0.8, 10.5, 0, 11.2);
    ctx.bezierCurveTo(-1.2, 10, -3.5, 7.5, -4.5, 3.8);
    ctx.lineTo(-2.2, 1.8);
    ctx.lineTo(-5.1, 1.2);
    ctx.bezierCurveTo(-6.2, -4.5, -4.5, -10.5, 0, -14);
    ctx.closePath();
    ctx.globalAlpha = alpha * 0.42;
    ctx.fill();
    ctx.globalAlpha = alpha * 0.88;
    ctx.stroke();
    // Fine quill shaft & barbs
    ctx.strokeStyle = pal.body;
    ctx.lineWidth = 0.8;
    ctx.beginPath();
    ctx.moveTo(0, -13);
    ctx.quadraticCurveTo(0.8, 1, -1.2, 15);
    ctx.stroke();
    ctx.restore();
  }

  function drawCodeGlyph(ctx, x, y, size, angle, pulsePhase, opacity, pal = palette()) {
    if (!pal.sprite) prepare(pal);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    const scale = size / 13;
    const pulse = 0.92 + 0.12 * Math.sin(pulsePhase);
    ctx.scale(scale * pulse, scale * pulse);
    ctx.globalCompositeOperation = pal.composite;
    ctx.globalAlpha *= opacity;
    const alpha = ctx.globalAlpha;
    ctx.globalAlpha = alpha * 0.24;
    ctx.drawImage(pal.glow, -28, -28, 56, 56);
    ctx.globalAlpha = alpha * 0.85;
    // Outer crystal diamond
    ctx.strokeStyle = pal.wing;
    ctx.fillStyle = pal.edge;
    ctx.lineWidth = 0.9;
    ctx.beginPath();
    ctx.moveTo(0, -8.5);
    ctx.lineTo(8.5, 0);
    ctx.lineTo(0, 8.5);
    ctx.lineTo(-8.5, 0);
    ctx.closePath();
    ctx.globalAlpha = alpha * 0.22;
    ctx.fill();
    ctx.globalAlpha = alpha * 0.88;
    ctx.stroke();
    // Crisp angled code brackets < >
    ctx.strokeStyle = pal.body;
    ctx.lineWidth = 0.85;
    ctx.beginPath();
    ctx.moveTo(-10.5, -3.5);
    ctx.lineTo(-13.5, 0);
    ctx.lineTo(-10.5, 3.5);
    ctx.moveTo(10.5, -3.5);
    ctx.lineTo(13.5, 0);
    ctx.lineTo(10.5, 3.5);
    ctx.stroke();
    // Luminous inner node
    ctx.fillStyle = pal.body;
    ctx.globalAlpha = alpha * 0.95;
    ctx.beginPath();
    ctx.moveTo(0, -2.6);
    ctx.lineTo(2.6, 0);
    ctx.lineTo(0, 2.6);
    ctx.lineTo(-2.6, 0);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function drawSakuraPetal(ctx, x, y, size, angle, swayPhase, opacity, pal = palette()) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle + Math.sin(swayPhase) * 0.18);
    ctx.globalCompositeOperation = pal.composite;
    ctx.globalAlpha *= opacity;
    const r = size * 0.72;
    const fill = ctx.createLinearGradient(-r, -r, r, r);
    fill.addColorStop(0, pal.wing);
    fill.addColorStop(0.68, pal.body);
    fill.addColorStop(1, pal.edge);
    ctx.fillStyle = fill;
    ctx.strokeStyle = pal.edge;
    ctx.lineWidth = Math.max(0.35, size * 0.08);
    ctx.beginPath();
    ctx.moveTo(0, -r * 1.25);
    ctx.bezierCurveTo(r * 0.9, -r * 0.98, r * 1.1, -r * 0.1, r * 0.48, r * 0.42);
    ctx.lineTo(r * 0.16, r * 0.25);
    ctx.lineTo(0, r * 0.9);
    ctx.lineTo(-r * 0.16, r * 0.25);
    ctx.lineTo(-r * 0.48, r * 0.42);
    ctx.bezierCurveTo(-r * 1.1, -r * 0.1, -r * 0.9, -r * 0.98, 0, -r * 1.25);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.strokeStyle = pal.edge;
    ctx.globalAlpha *= 0.72;
    ctx.beginPath();
    ctx.moveTo(0, -r * 1.02);
    ctx.quadraticCurveTo(r * 0.04, -r * 0.1, 0, r * 0.74);
    ctx.stroke();
    ctx.restore();
  }

  function drawPrismButterfly(ctx, x, y, size, angle, wingPhase, opacity, pal = palette()) {
    if (!pal.glow) prepare(pal);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.scale(size / 18, size / 18);
    ctx.globalCompositeOperation = pal.composite;
    ctx.globalAlpha *= opacity;
    const alpha = ctx.globalAlpha;
    ctx.globalAlpha = alpha * 0.22;
    ctx.drawImage(pal.glow || glow(pal.halo), -32, -32, 64, 64);
    const gradient = ctx.createLinearGradient(-15, -10, 15, 12);
    gradient.addColorStop(0, pal.wing);
    gradient.addColorStop(0.48, pal.halo);
    gradient.addColorStop(1, pal.edge);
    ctx.fillStyle = gradient;
    ctx.strokeStyle = pal.edge;
    ctx.lineWidth = 0.8;
    for (const side of [-1, 1]) {
      ctx.save();
      const flap = 0.26 + 0.74 * Math.abs(Math.cos(wingPhase + side * 0.1));
      ctx.scale(side * flap, 1);
      ctx.beginPath();
      ctx.moveTo(0, 0);
      ctx.bezierCurveTo(5, -12, 17, -16, 15, -5);
      ctx.bezierCurveTo(14, 2, 6, 4, 1, 3);
      ctx.bezierCurveTo(9, 5, 10, 13, 4, 14);
      ctx.bezierCurveTo(1, 12, 0, 6, 0, 0);
      ctx.closePath();
      ctx.globalAlpha = alpha * 0.55;
      ctx.fill();
      ctx.globalAlpha = alpha * 0.9;
      ctx.stroke();
      ctx.strokeStyle = pal.body;
      ctx.globalAlpha = alpha * 0.66;
      ctx.beginPath();
      ctx.moveTo(1, 1);
      ctx.lineTo(11, -7);
      ctx.moveTo(2, 3);
      ctx.lineTo(9, 9);
      ctx.stroke();
      ctx.restore();
    }
    ctx.strokeStyle = pal.body;
    ctx.globalAlpha = alpha * 0.92;
    ctx.lineWidth = 0.9;
    ctx.beginPath();
    ctx.moveTo(0, -4);
    ctx.lineTo(0, 7);
    ctx.moveTo(-1, -4);
    ctx.lineTo(-4, -8);
    ctx.moveTo(1, -4);
    ctx.lineTo(4, -8);
    ctx.stroke();
    ctx.fillStyle = pal.body;
    ctx.globalAlpha = alpha;
    ctx.beginPath();
    ctx.moveTo(0, -12);
    ctx.lineTo(2.1, -9.9);
    ctx.lineTo(0, -7.8);
    ctx.lineTo(-2.1, -9.9);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function drawPlasmaShard(ctx, x, y, size, angle, pulsePhase, opacity, pal = palette()) {
    if (!pal.glow) prepare(pal);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.scale(size / 16, size / 16);
    ctx.globalCompositeOperation = pal.composite;
    ctx.globalAlpha *= opacity;
    const alpha = ctx.globalAlpha;
    ctx.globalAlpha = alpha * 0.22;
    ctx.drawImage(pal.glow || glow(pal.halo), -30, -30, 60, 60);
    const core = ctx.createLinearGradient(-15, 0, 15, 0);
    core.addColorStop(0, pal.edge);
    core.addColorStop(0.52, pal.wing);
    core.addColorStop(1, pal.body);
    ctx.fillStyle = core;
    ctx.strokeStyle = pal.edge;
    ctx.lineWidth = 0.8;
    const pulse = 0.88 + Math.sin(pulsePhase) * 0.12;
    ctx.globalAlpha = alpha * pulse;
    ctx.beginPath();
    ctx.moveTo(-14, 0);
    ctx.lineTo(-3, -7);
    ctx.lineTo(10, -3);
    ctx.lineTo(2, 0);
    ctx.lineTo(10, 3);
    ctx.lineTo(-3, 7);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.strokeStyle = pal.body;
    ctx.globalAlpha = alpha * 0.78;
    ctx.beginPath();
    ctx.moveTo(-16, 0);
    ctx.lineTo(-4, 0);
    ctx.moveTo(-12, -3);
    ctx.lineTo(-4, 0);
    ctx.lineTo(-12, 3);
    ctx.stroke();
    ctx.restore();
  }

  window.FireflyButterflies = {
    draw, drawFeather, drawCodeGlyph, drawSakuraPetal, drawPrismButterfly, drawPlasmaShard, palette,
  };

  function init() {
    const main = document.querySelector("main");
    const canvas = document.getElementById("ambient-stage-canvas");
    const column = document.querySelector(".chat-column");
    const settings = document.getElementById("settings-dialog");
    const review = document.getElementById("review-workspace");
    if (!main || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let reducedMotion = motion.matches;
    const dragging = () => document.body.classList.contains("window-dragging")
      || document.body.classList.contains("game-in-foreground")
      || document.body.classList.contains("is-resizing-sidebar")
      || document.body.classList.contains("lib-resizing-panel");
    const isWelcome = () => !main.classList || main.classList.contains("empty");
    let pageActive = true, rafId = null, resizePending = false, lastTime = 0, elapsed = 0, fade = 0;
    let width = 0, height = 0, columnWidth = 0, dpr = 1, currentMode = "", currentKey = "";
    let painted = false;
    let frameCount = 0, burstCount = 0;
    let pointer = null;
    const butterflies = [], fireflies = [], sparks = [], transientButterflies = [], themeParticles = [];
    const hasEffects = () => isWelcome() || sparks.length > 0 || transientButterflies.length > 0;

    function populate() {
      const nextMode = mode();
      const nextKey = `${nextMode}:${fireflyTheme()}`;
      if (currentKey === nextKey) return;
      currentKey = nextKey;
      currentMode = nextMode;
      for (const key of Object.keys(palettes)) {
        delete palettes[key].sprite;
        delete palettes[key].glow;
        delete palettes[key].sparks;
      }
      butterflies.length = fireflies.length = sparks.length = transientButterflies.length = themeParticles.length = 0;
      for (let i = 0; i < (currentMode === "writing" ? 2 : 3); i++) {
        butterflies.push({
          side: i % 2, phase: i * 2.4, wingPhase: random(0, Math.PI),
          size: random(10, 14), dodge: 0, avoidX: 0, avoidY: 0, dust: random(1, 3),
        });
      }
      const particleCount = currentMode === "writing" ? 12 : currentMode === "code" ? 18 : 22;
      for (let i = 0; i < particleCount; i++) {
        fireflies.push({u: Math.random(), v: Math.random(), phase: random(0, Math.PI * 2),
          size: random(0.8, 1.6), color: i % 3, star: i % 7 === 0});
      }
      if (currentMode === "chat") {
        const activeTheme = fireflyTheme();
        const count = activeTheme === "spring" ? 5 : activeTheme === "afterflare" ? 12 : activeTheme === "sam" ? 10 : 8;
        for (let i = 0; i < count; i++) {
          themeParticles.push({
            u: random(0.08, 0.92), v: random(0.08, 0.92), phase: random(0, Math.PI * 2),
            size: random(2.2, 4.8), angle: random(-Math.PI, Math.PI), kind: activeTheme, color: i % 3,
          });
        }
      }
    }

    function active() {
      return pageActive && !document.hidden && !reducedMotion && !dragging()
        && !document.body.classList.contains("static-welcome")
        && !document.body.classList.contains("writing-draft")
        && (resizePending || (width > 0 && height > 0))
        && !document.body.classList.contains("reviewing")
        && !document.body.classList.contains("library-workspace-open")
        && !settings?.open
        && !(typeof document.querySelector === "function" && Boolean(document.querySelector("dialog[open]")))
        && (!review || review.hidden || review.dataset.presentation === "docked");
    }

    function resize() {
      resizePending = false;
      width = main.clientWidth;
      height = main.clientHeight;
      columnWidth = column?.clientWidth || width;
      const cssPixels = Math.max(1, width * height);
      dpr = Math.min(window.devicePixelRatio || 1, 1.75, Math.sqrt(MAX_CANVAS_PIXELS / cssPixels));
      let w = Math.round(width * dpr), h = Math.round(height * dpr);
      while (w * h > MAX_CANVAS_PIXELS) {
        dpr *= 0.999;
        w = Math.round(width * dpr);
        h = Math.round(height * dpr);
      }
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function scheduleResize() {
      resizePending = true;
      if (!dragging()) sync();
    }

    function addSpark(x, y, vx, vy, life, color, size = 1.2) {
      if (sparks.length >= 48) sparks.shift();
      sparks.push({x, y, vx, vy, age: 0, life, color, size});
    }

    function burstFrom(targetOrPoint) {
      if (!active()) { sync(); return; }
      const bounds = main.getBoundingClientRect();
      let x, y;
      if (targetOrPoint instanceof Element) {
        const rect = targetOrPoint.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        x = rect.left + rect.width / 2 - bounds.left;
        y = rect.top + rect.height / 2 - bounds.top;
      } else {
        // Points are viewport coordinates, just like pointer events.
        x = targetOrPoint?.x - bounds.left;
        y = targetOrPoint?.y - bounds.top;
      }
      // An idle chat defers backing-store resizes until the next burst.
      if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || x > main.clientWidth || y < 0 || y > main.clientHeight) return;
      populate();
      burstCount++;
      const activeTheme = fireflyTheme();
      const sparkCount = activeTheme === "spring" ? 14 : activeTheme === "afterflare" ? 16 : activeTheme === "sam" ? 18 : 12;
      for (let i = 0; i < sparkCount; i++) {
        const rising = activeTheme === "sam";
        addSpark(x, y, random(-22, 22), rising ? random(-104, -42) : random(-78, -32),
          random(1.1, 1.8), i % 3, random(1, 1.8));
      }
      if (transientButterflies.length >= 3) transientButterflies.shift();
      transientButterflies.push({x, y, age: 0, phase: random(0, 6), kind: activeTheme});
      sync();
    }

    function sparkle(x, y, size, opacity, color, star, pal) {
      ctx.globalAlpha = opacity * fade;
      if (currentMode === "writing") {
        ctx.drawImage(pal.sparks[color], x - size * 3.6, y - size * 3.6, size * 7.2, size * 7.2);
        const r = Math.max(1.2, size * 1.15);
        ctx.fillStyle = color === 1 ? pal.edge : pal.wing;
        ctx.beginPath();
        ctx.moveTo(x, y - r * 1.35);
        ctx.lineTo(x + r * 0.8, y);
        ctx.lineTo(x, y + r * 1.35);
        ctx.lineTo(x - r * 0.8, y);
        ctx.closePath();
        ctx.fill();
        return;
      }
      if (currentMode === "code") {
        ctx.drawImage(pal.sparks[color], x - size * 3.5, y - size * 3.5, size * 7, size * 7);
        const s = Math.max(1.4, size * 1.35);
        ctx.fillStyle = color === 1 ? pal.edge : pal.wing;
        ctx.fillRect(x - s / 2, y - s / 2, s, s);
        if (star) {
          ctx.strokeStyle = pal.edge;
          ctx.lineWidth = 0.65;
          ctx.beginPath();
          ctx.moveTo(x - s * 2.2, y);
          ctx.lineTo(x + s * 2.2, y);
          ctx.moveTo(x, y - s * 2.2);
          ctx.lineTo(x, y + s * 2.2);
          ctx.stroke();
        }
        return;
      }
      ctx.drawImage(pal.sparks[color], x - size * 4, y - size * 4, size * 8, size * 8);
      if (star) {
        ctx.strokeStyle = color === 1 ? pal.edge : pal.wing;
        ctx.lineWidth = 0.6;
        ctx.beginPath();
        ctx.moveTo(x - size * 2.5, y);
        ctx.lineTo(x + size * 2.5, y);
        ctx.moveTo(x, y - size * 2.5);
        ctx.lineTo(x, y + size * 2.5);
        ctx.stroke();
      }
    }

    function renderWelcome(dt, pal, writing, coding) {
      elapsed += dt * (writing ? 0.65 : coding ? 0.85 : 1);
      const codeNodes = coding ? [] : null;
      for (const p of fireflies) {
        const drift = Math.sin(elapsed * 0.28 + p.phase);
        const x = columnWidth * (0.06 + p.u * 0.88) + drift * (coding ? 10 : 6);
        const span = Math.max(80, height - 110);
        let y;
        let edgeFade = 1;
        if (writing) {
          // Warm dust motes slowly rising in lamplight
          const rise = ((p.v - elapsed * 0.018) % 1 + 1) % 1;
          y = 75 + rise * span;
          edgeFade = Math.sin(rise * Math.PI);
        } else if (coding) {
          // Precision diagonal constellation drift
          const step = ((p.v - elapsed * 0.014) % 1 + 1) % 1;
          y = 75 + step * span + Math.cos(elapsed * 0.32 + p.phase) * 6;
          edgeFade = 0.35 + 0.65 * Math.sin(step * Math.PI);
          codeNodes.push({x, y});
        } else {
          y = 75 + p.v * span + Math.sin(elapsed * 0.40 + p.phase) * 12;
        }
        const pulse = 0.55 + 0.45 * Math.sin(elapsed * (coding ? 1.15 : 0.65) + p.phase);
        sparkle(x, y, p.size, (writing ? 0.28 : coding ? 0.32 : 0.34) * (0.4 + pulse * 0.6) * edgeFade,
          p.color, p.star && pulse > 0.82, pal);
      }
      if (coding && codeNodes && codeNodes.length > 1) {
        ctx.save();
        ctx.strokeStyle = pal.wing;
        ctx.lineWidth = 0.65;
        for (let i = 0; i < codeNodes.length; i++) {
          for (let j = i + 1; j < codeNodes.length; j++) {
            const dx = codeNodes[i].x - codeNodes[j].x;
            const dy = codeNodes[i].y - codeNodes[j].y;
            const d = Math.hypot(dx, dy);
            if (d < 120) {
              ctx.globalAlpha = (1 - d / 120) * 0.14 * fade;
              ctx.beginPath();
              ctx.moveTo(codeNodes[i].x, codeNodes[i].y);
              ctx.lineTo(codeNodes[j].x, codeNodes[j].y);
              ctx.stroke();
            }
          }
        }
        ctx.restore();
      }
      if (!writing && !coding) {
        const activeTheme = fireflyTheme();
        for (const p of themeParticles) {
          const drift = Math.sin(elapsed * 0.55 + p.phase);
          const x = columnWidth * p.u + drift * (activeTheme === "spring" ? 18 : 10);
          let y;
          let opacity = 0.34 + 0.22 * Math.sin(elapsed * 0.9 + p.phase);
          if (activeTheme === "spring") {
            const fall = ((p.v + elapsed * 0.022 + p.phase * 0.02) % 1 + 1) % 1;
            y = 56 + fall * Math.max(100, height - 130);
            opacity *= Math.sin(fall * Math.PI);
            drawSakuraPetal(ctx, x, y, p.size * 1.55, p.angle + elapsed * 0.12, elapsed * 1.4 + p.phase, opacity, pal);
            if (p.color !== 0) sparkle(x + 8, y - 5, p.size * 0.42, opacity * 0.9, p.color % 3, p.color === 2, pal);
          } else if (activeTheme === "afterflare") {
            const orbit = ((p.v + elapsed * (p.color === 0 ? -0.018 : 0.014) + 1) % 1 + 1) % 1;
            y = 62 + orbit * Math.max(100, height - 140) + Math.sin(elapsed * 0.7 + p.phase) * 14;
            sparkle(x, y, p.size * 0.6, opacity * 0.9, p.color, true, pal);
          } else if (activeTheme === "sam") {
            const rise = ((p.v - elapsed * 0.038 + p.phase * 0.01) % 1 + 1) % 1;
            y = height - 52 - rise * Math.max(100, height - 145);
            opacity *= Math.sin(rise * Math.PI);
            if (p.color === 0) {
              drawPlasmaShard(ctx, x, y, p.size * 1.8, -0.42 + Math.sin(elapsed + p.phase) * 0.18,
                elapsed * 4 + p.phase, opacity, pal);
            } else {
              sparkle(x, y, p.size * 0.65, opacity, p.color, p.color === 2, pal);
            }
          } else {
            y = 66 + p.v * Math.max(100, height - 145) + Math.sin(elapsed * 0.6 + p.phase) * 12;
            sparkle(x, y, p.size * 0.55, opacity, p.color, p.color === 2, pal);
          }
        }
      }
      for (const b of butterflies) {
        const t = elapsed * (writing ? 0.15 : coding ? 0.22 : 0.19) + b.phase;
        let x = columnWidth * (b.side ? 0.79 : 0.21) + Math.sin(t) * Math.min(writing ? 78 : 65, columnWidth * 0.085);
        let y;
        let itemOpacity = pal.alpha;
        if (writing) {
          // Graceful falling quill-feather S-arc
          const drop = ((elapsed * 0.032 + b.phase * 0.17) % 1 + 1) % 1;
          y = 84 + drop * Math.max(120, height * 0.62 - 84);
          itemOpacity *= Math.sin(drop * Math.PI);
        } else if (coding) {
          y = 104 + (0.5 + Math.cos(t * 0.72) * 0.5) * Math.max(0, height * 0.52 - 104);
        } else {
          y = 100 + (0.5 + Math.sin(t * 0.68) * 0.5) * Math.max(0, height * 0.55 - 100);
        }
        const dx = pointer ? x - pointer.x : 0, dy = pointer ? y - pointer.y : 0;
        const distance = Math.hypot(dx, dy);
        const nearby = pointer && distance < 85;
        const repel = nearby ? (1 - distance / 85) / Math.max(1, distance) : 0;
        b.dodge += ((nearby ? 1 : 0) - b.dodge) * Math.min(1, dt * 2.5);
        b.avoidX += ((dx * 28 - dy * 12) * repel - b.avoidX) * Math.min(1, dt * 3);
        b.avoidY += ((dy * 28 + dx * 12) * repel - b.avoidY) * Math.min(1, dt * 3);
        x += b.avoidX;
        y += b.avoidY;
        const flutter = Math.max(0, Math.sin(elapsed * 0.8 + b.phase));
        b.wingPhase += dt * ((writing ? 1.6 : coding ? 2.4 : 3.4) + flutter * (coding ? 3 : 9) + b.dodge * 5);
        ctx.globalAlpha = fade;
        if (writing) {
          drawFeather(ctx, x, y, b.size * 1.08, Math.cos(t) * 0.42, b.wingPhase, itemOpacity * 1.15, pal);
        } else if (coding) {
          drawCodeGlyph(ctx, x, y, b.size * 0.95, Math.sin(t * 0.7) * 0.18, b.wingPhase, itemOpacity * 1.15, pal);
        } else if (fireflyTheme() === "spring") {
          drawSakuraPetal(ctx, x, y, b.size * 0.95, Math.sin(t) * 0.5, b.wingPhase, itemOpacity, pal);
        } else if (fireflyTheme() === "afterflare") {
          drawPrismButterfly(ctx, x, y, b.size * 1.4, Math.sin(t) * 0.35, b.wingPhase, itemOpacity, pal);
        } else if (fireflyTheme() === "sam") {
          drawPlasmaShard(ctx, x, y, b.size * 1.4, -0.45 + Math.sin(t) * 0.25, b.wingPhase, itemOpacity, pal);
        } else {
          draw(ctx, x, y, b.size, Math.sin(t) * 0.32, b.wingPhase, itemOpacity, pal);
        }
        b.dust -= dt;
        if (b.dust <= 0) {
          addSpark(x + Math.cos(b.wingPhase) * b.size * 0.7, y, random(-3, 3), coding ? -8 : 7, 1.2, 1, 0.8);
          b.dust = random(1.6, 3.4);
        }
      }
    }

    function render(dt) {
      const pal = palette();
      if (!pal.sprite) prepare(pal);
      const writing = currentMode === "writing";
      const coding = currentMode === "code";
      fade = Math.min(1, fade + dt * 2);
      ctx.clearRect(0, 0, width, height);
      ctx.globalCompositeOperation = pal.composite;
      if (isWelcome()) renderWelcome(dt, pal, writing, coding);
      for (let i = sparks.length - 1; i >= 0; i--) {
        const p = sparks[i];
        p.age += dt;
        if (p.age >= p.life) { sparks.splice(i, 1); continue; }
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.vx *= Math.exp(-dt * 0.7);
        sparkle(p.x, p.y, p.size, (1 - p.age / p.life) * pal.alpha, p.color, false, pal);
      }
      for (let i = transientButterflies.length - 1; i >= 0; i--) {
        const b = transientButterflies[i];
        b.age += dt;
        if (b.age >= 2.6) { transientButterflies.splice(i, 1); continue; }
        ctx.globalAlpha = fade;
        const tx = b.x + Math.sin(b.age * 2 + b.phase) * 16;
        const ty = b.y - b.age * 56;
        const tAlpha = pal.alpha * Math.sin(b.age / 2.6 * Math.PI);
        if (writing) {
          drawFeather(ctx, tx, ty, 9.5, Math.sin(b.age * 2.2) * 0.4, b.phase + b.age * 5, tAlpha * 1.15, pal);
        } else if (coding) {
          drawCodeGlyph(ctx, tx, ty, 8.5, Math.sin(b.age * 1.8) * 0.25, b.phase + b.age * 6, tAlpha * 1.15, pal);
        } else if (b.kind === "spring") {
          drawSakuraPetal(ctx, tx, ty, 10, Math.sin(b.age * 2) * 0.45, b.phase + b.age * 4, tAlpha, pal);
        } else if (b.kind === "afterflare") {
          drawPrismButterfly(ctx, tx, ty, 12, Math.sin(b.age * 1.8) * 0.35, b.phase + b.age * 12, tAlpha, pal);
        } else if (b.kind === "sam") {
          drawPlasmaShard(ctx, tx, ty, 12, -0.4 + Math.sin(b.age * 2) * 0.2, b.phase + b.age * 10, tAlpha, pal);
        } else {
          draw(ctx, tx, ty, 8, Math.sin(b.age * 2) * 0.3, b.phase + b.age * 15, tAlpha, pal);
        }
      }
      ctx.globalAlpha = 1;
      frameCount++;
    }

    function frame(now) {
      rafId = null;
      if (!active() || !hasEffects()) { sync(); return; }
      // Resizing clears the backing store, so redraw in this same frame.
      const resizing = resizePending;
      if (resizing) resize();
      if (!width || !height) { sync(); return; }
      // Ambient motion needs only 30fps, including on high-refresh displays.
      if (resizing || !lastTime || now - lastTime >= 1000 / 30) {
        const dt = lastTime ? Math.min(0.05, (now - lastTime) / 1000) : 0;
        lastTime = now;
        render(dt);
        // The frame that expires the last particle already cleared the canvas.
        painted = hasEffects();
        if (!painted) {
          lastTime = fade = 0;
          return;
        }
      }
      rafId = requestAnimationFrame(frame);
    }

    function sync() {
      populate();
      if (!active() || !hasEffects()) {
        if (rafId !== null) cancelAnimationFrame(rafId);
        rafId = null;
        lastTime = 0;
        pointer = null;
        sparks.length = transientButterflies.length = 0;
        if (dragging()) {
          // Keep the last frame and fade level, even across a monitor/DPR change.
          resizePending = true;
          return;
        }
        fade = 0;
        if (painted) ctx.clearRect(0, 0, width, height);
        painted = false;
      } else if (rafId === null) {
        lastTime = 0;
        rafId = requestAnimationFrame(frame);
      }
    }

    main.addEventListener("pointermove", event => {
      if (!isWelcome() || event.pointerType === "touch" || !active()) return;
      const rect = main.getBoundingClientRect();
      pointer = {x: event.clientX - rect.left, y: event.clientY - rect.top};
    }, {passive: true});
    main.addEventListener("pointerleave", () => { pointer = null; }, {passive: true});
    const observer = new MutationObserver(sync);
    observer.observe(main, {attributes: true, attributeFilter: ["class"]});
    observer.observe(document.body, {attributes: true, attributeFilter: ["class", "data-app-mode"]});
    observer.observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme", "data-firefly-theme"]});
    const dialogs = typeof document.querySelectorAll === "function" ? document.querySelectorAll("dialog") : [settings];
    for (const dialog of dialogs) {
      if (dialog) observer.observe(dialog, {attributes: true, attributeFilter: ["open"]});
    }
    if (review) observer.observe(review, {attributes: true, attributeFilter: ["hidden", "data-presentation"]});
    const resizeObserver = new ResizeObserver(scheduleResize);
    resizeObserver.observe(main);
    if (column) resizeObserver.observe(column);
    window.addEventListener("resize", scheduleResize);
    document.addEventListener("visibilitychange", sync);
    window.addEventListener("pagehide", () => { pageActive = false; sync(); });
    window.addEventListener("pageshow", () => { pageActive = true; scheduleResize(); });
    motion.addEventListener("change", event => { reducedMotion = event.matches; sync(); });
    window.fireflyAmbientEffects = {
      burstFrom,
      isRunning: () => rafId !== null,
      stats: () => ({
        butterflies: butterflies.length, fireflies: fireflies.length,
        sparks: sparks.length, transientButterflies: transientButterflies.length,
        mode: mode(), theme: theme(), fireflyTheme: fireflyTheme(), running: rafId !== null, reducedMotion,
        dpr, width, height, pixels: canvas.width * canvas.height, frames: frameCount, bursts: burstCount,
      }),
    };
    scheduleResize();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, {once: true});
  else init();
})();
