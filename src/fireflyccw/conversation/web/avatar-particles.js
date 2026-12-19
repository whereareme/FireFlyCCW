"use strict";
(() => {
  const SIZE = 220;
  const HALF = SIZE / 2;
  const AVATAR_RADIUS = 38;
  const MAX_RADIUS = 104;
  const FRAME_INTERVAL = 1000 / 30;

  const PALETTES = {
    dark: {
      composite: "lighter",
      ring: "rgba(92, 229, 194, 0.34)",
      ringAccent: "rgba(240, 196, 116, 0.42)",
      auraInner: "rgba(92, 229, 194, 0.20)",
      auraMid: "rgba(92, 229, 194, 0.06)",
      ripple: [128, 243, 213],
      colors: [
        [92, 229, 194],
        [154, 167, 239],
        [240, 196, 116],
        [226, 152, 194],
        [232, 255, 248],
      ],
    },
    light: {
      composite: "source-over",
      ring: "rgba(20, 132, 104, 0.22)",
      ringAccent: "rgba(181, 121, 34, 0.34)",
      auraInner: "rgba(20, 132, 104, 0.12)",
      auraMid: "rgba(20, 132, 104, 0.03)",
      ripple: [20, 132, 104],
      colors: [
        [20, 132, 104],
        [142, 160, 224],
        [181, 121, 34],
        [196, 122, 166],
        [61, 166, 135],
      ],
    },
  };
  const CHAT_PALETTES = {
    classic: PALETTES,
    spring: {
      dark: {
        composite: "lighter",
        ring: "rgba(245, 165, 192, 0.42)",
        ringAccent: "rgba(122, 227, 181, 0.46)",
        auraInner: "rgba(229, 223, 116, 0.20)",
        auraMid: "rgba(245, 165, 192, 0.07)",
        ripple: [229, 223, 116],
        colors: [[245, 165, 192], [122, 227, 181], [229, 223, 116], [255, 244, 247], [184, 239, 205]],
      },
      light: {
        composite: "source-over",
        ring: "rgba(204, 88, 128, 0.30)",
        ringAccent: "rgba(31, 138, 103, 0.38)",
        auraInner: "rgba(191, 165, 46, 0.12)",
        auraMid: "rgba(204, 88, 128, 0.04)",
        ripple: [191, 165, 46],
        colors: [[204, 88, 128], [31, 138, 103], [191, 165, 46], [156, 56, 92], [121, 193, 160]],
      },
    },
    afterflare: {
      dark: {
        composite: "lighter",
        ring: "rgba(110, 231, 248, 0.42)",
        ringAccent: "rgba(247, 210, 122, 0.48)",
        auraInner: "rgba(184, 158, 255, 0.22)",
        auraMid: "rgba(110, 231, 248, 0.07)",
        ripple: [184, 158, 255],
        colors: [[110, 231, 248], [247, 210, 122], [184, 158, 255], [242, 251, 255], [125, 211, 230]],
      },
      light: {
        composite: "source-over",
        ring: "rgba(25, 119, 184, 0.28)",
        ringAccent: "rgba(194, 142, 44, 0.38)",
        auraInner: "rgba(108, 124, 224, 0.12)",
        auraMid: "rgba(25, 119, 184, 0.04)",
        ripple: [108, 124, 224],
        colors: [[25, 119, 184], [194, 142, 44], [108, 124, 224], [18, 78, 125], [119, 192, 219]],
      },
    },
    sam: {
      dark: {
        composite: "lighter",
        ring: "rgba(72, 245, 184, 0.42)",
        ringAccent: "rgba(255, 156, 74, 0.50)",
        auraInner: "rgba(122, 255, 216, 0.21)",
        auraMid: "rgba(72, 245, 184, 0.07)",
        ripple: [72, 245, 184],
        colors: [[72, 245, 184], [255, 156, 74], [122, 255, 216], [236, 255, 248], [217, 127, 67]],
      },
      light: {
        composite: "source-over",
        ring: "rgba(12, 140, 105, 0.30)",
        ringAccent: "rgba(212, 98, 28, 0.42)",
        auraInner: "rgba(44, 184, 144, 0.12)",
        auraMid: "rgba(12, 140, 105, 0.04)",
        ripple: [44, 184, 144],
        colors: [[12, 140, 105], [212, 98, 28], [44, 184, 144], [11, 84, 63], [185, 93, 42]],
      },
    },
  };
  const WRITING_PALETTES = {
    dark: {
      composite: "lighter",
      ring: "rgba(240, 196, 116, 0.30)",
      ringAccent: "rgba(247, 225, 185, 0.38)",
      auraInner: "rgba(240, 196, 116, 0.18)",
      auraMid: "rgba(240, 196, 116, 0.06)",
      ripple: [240, 196, 116],
      colors: [[240, 196, 116], [247, 225, 185], [255, 243, 216], [210, 158, 63], [234, 211, 168]],
    },
    light: {
      composite: "source-over",
      ring: "rgba(181, 121, 34, 0.24)",
      ringAccent: "rgba(200, 159, 92, 0.30)",
      auraInner: "rgba(181, 121, 34, 0.10)",
      auraMid: "rgba(181, 121, 34, 0.03)",
      ripple: [181, 121, 34],
      colors: [[181, 121, 34], [202, 161, 99], [229, 211, 176], [155, 110, 48], [211, 184, 135]],
    },
  };
  const CODE_PALETTES = {
    dark: {
      composite: "lighter",
      ring: "rgba(124, 183, 255, 0.32)",
      ringAccent: "rgba(154, 167, 239, 0.40)",
      auraInner: "rgba(124, 183, 255, 0.19)",
      auraMid: "rgba(124, 183, 255, 0.06)",
      ripple: [124, 183, 255],
      colors: [[124, 183, 255], [154, 167, 239], [195, 223, 255], [102, 198, 224], [232, 245, 255]],
    },
    light: {
      composite: "source-over",
      ring: "rgba(50, 105, 194, 0.24)",
      ringAccent: "rgba(142, 160, 224, 0.34)",
      auraInner: "rgba(50, 105, 194, 0.11)",
      auraMid: "rgba(50, 105, 194, 0.03)",
      ripple: [50, 105, 194],
      colors: [[50, 105, 194], [110, 145, 214], [142, 160, 224], [64, 142, 196], [168, 194, 235]],
    },
  };

  function rgba(rgb, alpha) {
    return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${Math.max(0, Math.min(1, alpha)).toFixed(3)})`;
  }

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function random(min, max) {
    return min + Math.random() * (max - min);
  }

  function pick(items) {
    return items[Math.floor(Math.random() * items.length)];
  }

  function init() {
    const main = document.querySelector("main");
    const mark = document.querySelector(".welcome-mark");
    const canvas = document.getElementById("welcome-particles");
    const reviewWorkspace = document.getElementById("review-workspace");
    const settingsDialog = document.getElementById("settings-dialog");
    if (!main || !mark || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const motionQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
    const dragging = () => document.body.classList.contains("window-dragging")
      || document.body.classList.contains("game-in-foreground")
      || document.body.classList.contains("is-resizing-sidebar")
      || document.body.classList.contains("lib-resizing-panel");
    let reducedMotion = Boolean(motionQuery?.matches);
    let rafId = null;
    let lastTime = 0;
    let elapsed = 0;
    let hover = false;
    let hoverStrength = 0;
    let pointerX = HALF;
    let pointerY = HALF;
    let dpr = 1;
    let pageActive = true;
    let butterflyBoost = 0;
    let frameCount = 0;
    let currentKey = "";
    const butterflies = [
      {angle: 0.6, wingPhase: 0},
      {angle: 3.7, wingPhase: 1.2},
    ];

    const orbitals = [];
    const drifters = [];
    const bursts = [];
    const ripples = [];
    const glowCache = new Map();

    function themeKey() {
      return document.documentElement.dataset.theme === "light" ? "light" : "dark";
    }

    function fireflyTheme() {
      const value = document.documentElement.dataset.fireflyTheme;
      return value === "spring" || value === "afterflare" || value === "sam" ? value : "classic";
    }

    function palette() {
      const mode = document.body.dataset.appMode;
      return (mode === "writing" ? WRITING_PALETTES : mode === "code" ? CODE_PALETTES : CHAT_PALETTES[fireflyTheme()])[themeKey()];
    }

    function resize() {
      const nextDpr = Math.min(window.devicePixelRatio || 1, 1.75);
      if (nextDpr === dpr && canvas.width === Math.round(SIZE * nextDpr)) return;
      dpr = nextDpr;
      canvas.width = Math.round(SIZE * dpr);
      canvas.height = Math.round(SIZE * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function createOrbital(index, total) {
      const baseAngle = (index / total) * Math.PI * 2 + random(-0.24, 0.24);
      const radiusX = random(45, 70);
      const radiusY = radiusX * random(0.84, 1.08);
      return {
        angle: baseAngle,
        speed: random(0.32, 0.72) * (index % 3 === 0 ? -1 : 1),
        radiusX,
        radiusY,
        tilt: random(-0.45, 0.45),
        size: random(1.4, 2.8),
        phase: random(0, Math.PI * 2),
        pulseSpeed: random(1.6, 3.2),
        colorIndex: index % 5,
        star: index % 4 === 0,
        trail: [],
      };
    }

    function resetDrifter(particle, warmStart = false) {
      const angle = random(-Math.PI * 0.95, Math.PI * 0.95);
      const startRadius = random(AVATAR_RADIUS + 4, AVATAR_RADIUS + 18);
      particle.x = HALF + Math.cos(angle) * startRadius;
      particle.y = HALF + Math.sin(angle) * startRadius;
      particle.vx = Math.cos(angle) * random(3, 10);
      particle.vy = Math.sin(angle) * random(2, 7) - random(9, 20);
      particle.swayAmp = random(5, 14);
      particle.swayFreq = random(1.1, 2.4);
      particle.phase = random(0, Math.PI * 2);
      particle.size = random(1.2, 2.7);
      particle.life = warmStart ? random(0, 1) : 0;
      particle.maxLife = random(2.4, 4.8);
      particle.colorIndex = Math.floor(random(0, 5));
      particle.star = Math.random() < 0.22;
      if (warmStart) {
        const dt = particle.life * particle.maxLife;
        particle.x += particle.vx * dt;
        particle.y += particle.vy * dt;
      }
      return particle;
    }

    function seedParticles() {
      orbitals.length = 0;
      drifters.length = 0;
      for (let i = 0; i < 12; i++) orbitals.push(createOrbital(i, 12));
      for (let i = 0; i < 18; i++) drifters.push(resetDrifter({}, true));
    }

    function reseedIfNeeded() {
      const nextKey = `${document.body.dataset.appMode || "chat"}:${fireflyTheme()}:${themeKey()}`;
      if (currentKey === nextKey) return;
      currentKey = nextKey;
      seedParticles();
      bursts.length = ripples.length = 0;
      glowCache.clear();
    }

    function spawnBurst(originX = HALF, originY = HALF) {
      if (reducedMotion || !isActive()) return;
      butterflyBoost = 1;
      ripples.push({
        x: HALF,
        y: HALF,
        radius: AVATAR_RADIUS + 1,
        maxRadius: 96,
        alpha: 0.72,
      });
      const count = 18;
      for (let i = 0; i < count; i++) {
        const angle = (i / count) * Math.PI * 2 + random(-0.22, 0.22);
        const speed = random(42, 92);
        const startR = random(AVATAR_RADIUS - 2, AVATAR_RADIUS + 6);
        bursts.push({
          x: HALF + Math.cos(angle) * startR + (originX - HALF) * 0.12,
          y: HALF + Math.sin(angle) * startR + (originY - HALF) * 0.12,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed - random(8, 22),
          size: random(1.5, 3.2),
          life: 0,
          maxLife: random(0.75, 1.35),
          colorIndex: i % 5,
          star: i % 3 === 0,
        });
      }
      // Bound rapid clicks while preserving the newest sparks.
      if (bursts.length > 90) bursts.splice(0, bursts.length - 90);
      if (ripples.length > 5) ripples.splice(0, ripples.length - 5);
    }

    function isActive() {
      if (!pageActive || document.hidden || dragging() || document.body.classList.contains("reviewing")) return false;
      if (main.classList && !main.classList.contains("empty")) return false;
      if (document.body.classList.contains("static-welcome") || document.body.classList.contains("writing-draft")) return false;
      if (reviewWorkspace && !reviewWorkspace.hidden && reviewWorkspace.dataset.presentation !== "docked") return false;
      if (settingsDialog?.open || (typeof document.querySelector === "function" && Boolean(document.querySelector("dialog[open]")))) return false;
      return true;
    }

    function glowTexture(rgb) {
      const key = rgb.join(",");
      const cached = glowCache.get(key);
      if (cached) return cached;
      const texture = document.createElement("canvas");
      texture.width = texture.height = 64;
      const textureContext = texture.getContext("2d");
      const gradient = textureContext.createRadialGradient(32, 32, 0, 32, 32, 32);
      gradient.addColorStop(0, rgba(rgb, 0.88));
      gradient.addColorStop(0.38, rgba(rgb, 0.38));
      gradient.addColorStop(1, rgba(rgb, 0));
      textureContext.fillStyle = gradient;
      textureContext.fillRect(0, 0, 64, 64);
      glowCache.set(key, texture);
      return texture;
    }

    function drawSparkle(x, y, radius, rgb, alpha, star, appMode = "chat") {
      const dist = Math.hypot(x - HALF, y - HALF);
      const edgeFade = clamp((MAX_RADIUS - dist) / 22, 0, 1);
      const innerFade = clamp((dist - (AVATAR_RADIUS - 4)) / 8, 0.25, 1);
      const a = alpha * edgeFade * innerFade;
      if (a <= 0.01) return;

      const glowR = radius * 3.6;
      ctx.save();
      ctx.globalAlpha = Math.min(1, a);
      ctx.drawImage(glowTexture(rgb), x - glowR, y - glowR, glowR * 2, glowR * 2);
      ctx.restore();

      ctx.fillStyle = rgba(themeKey() === "dark" ? [242, 255, 250] : rgb, Math.min(1, a * 1.15));
      if (appMode === "writing") {
        // Warm ink-diamond mote
        const r = Math.max(1.1, radius * 0.85);
        ctx.beginPath();
        ctx.moveTo(x, y - r * 1.45);
        ctx.lineTo(x + r * 0.85, y);
        ctx.lineTo(x, y + r * 1.45);
        ctx.lineTo(x - r * 0.85, y);
        ctx.closePath();
        ctx.fill();
      } else if (appMode === "code") {
        // Crisp geometric pixel-diamond node
        const s = Math.max(1.5, radius * 1.15);
        ctx.fillRect(x - s / 2, y - s / 2, s, s);
      } else {
        ctx.beginPath();
        ctx.arc(x, y, Math.max(0.85, radius * 0.62), 0, Math.PI * 2);
        ctx.fill();
      }

      if (star && a > 0.35) {
        const arm = radius * 3.1;
        ctx.save();
        ctx.strokeStyle = rgba(rgb, a * 0.78);
        ctx.lineWidth = 0.95;
        ctx.beginPath();
        ctx.moveTo(x - arm, y);
        ctx.lineTo(x + arm, y);
        ctx.moveTo(x, y - arm);
        ctx.lineTo(x, y + arm);
        ctx.stroke();
        ctx.restore();
      }
    }

    function drawAuraAndRings(pal, time, appMode = "chat") {
      const pulse = 0.86 + 0.14 * Math.sin(time * 1.9);
      const boost = 1 + hoverStrength * 0.32;

      const aura = ctx.createRadialGradient(HALF, HALF, AVATAR_RADIUS - 6, HALF, HALF, 76);
      aura.addColorStop(0, pal.auraInner);
      aura.addColorStop(0.55, pal.auraMid);
      aura.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.save();
      ctx.globalAlpha = clamp(pulse * boost, 0, 1);
      ctx.fillStyle = aura;
      ctx.beginPath();
      ctx.arc(HALF, HALF, 76, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();

      ctx.save();
      ctx.translate(HALF, HALF);
      if (appMode === "writing") {
        // Literary compass-rose ring with cardinal ink-diamonds
        ctx.rotate(time * 0.14);
        ctx.strokeStyle = pal.ring;
        ctx.lineWidth = 0.95;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 9, 0, Math.PI * 2);
        ctx.stroke();
        ctx.fillStyle = pal.ringAccent;
        for (let i = 0; i < 4; i++) {
          const a = (i * Math.PI) / 2;
          const dx = Math.cos(a) * (AVATAR_RADIUS + 9);
          const dy = Math.sin(a) * (AVATAR_RADIUS + 9);
          ctx.beginPath();
          ctx.moveTo(dx, dy - 3);
          ctx.lineTo(dx + 2.4, dy);
          ctx.lineTo(dx, dy + 3);
          ctx.lineTo(dx - 2.4, dy);
          ctx.closePath();
          ctx.fill();
        }
        ctx.rotate(-time * 0.34);
        ctx.strokeStyle = pal.ringAccent;
        ctx.lineWidth = 1.05;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 16, 0.3, Math.PI * 0.85);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 16, Math.PI * 1.3, Math.PI * 1.85);
        ctx.stroke();
      } else if (appMode === "code") {
        // Precision dashed orbital track + rotating geometric corner brackets
        ctx.rotate(time * 0.22);
        ctx.strokeStyle = pal.ring;
        ctx.lineWidth = 1.1;
        ctx.setLineDash([7, 6]);
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 9, 0, Math.PI * 2);
        ctx.stroke();
        ctx.setLineDash([]);

        ctx.rotate(-time * 0.42);
        ctx.strokeStyle = pal.ringAccent;
        ctx.lineWidth = 1.25;
        const r = AVATAR_RADIUS + 15 + hoverStrength * 2;
        const span = 8;
        for (let i = 0; i < 4; i++) {
          ctx.save();
          ctx.rotate((i * Math.PI) / 2 + Math.PI / 4);
          ctx.beginPath();
          ctx.moveTo(r - span, -span);
          ctx.lineTo(r, -span);
          ctx.lineTo(r, 0);
          ctx.stroke();
          ctx.restore();
        }
      } else if (fireflyTheme() === "spring") {
        ctx.rotate(time * 0.18);
        ctx.strokeStyle = pal.ring;
        ctx.lineWidth = 1.15;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 8, 0, Math.PI * 2);
        ctx.stroke();
        ctx.rotate(-time * 0.42);
        ctx.strokeStyle = pal.ringAccent;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 15, 0.15, Math.PI * 0.92);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 15, Math.PI * 1.12, Math.PI * 1.9);
        ctx.stroke();
        ctx.fillStyle = pal.ringAccent;
        for (let i = 0; i < 5; i++) {
          const a = time * 0.42 + i * Math.PI * 2 / 5;
          const r = AVATAR_RADIUS + 12;
          ctx.beginPath();
          ctx.arc(Math.cos(a) * r, Math.sin(a) * r, 2.1, 0, Math.PI * 2);
          ctx.fill();
        }
      } else if (fireflyTheme() === "afterflare") {
        ctx.rotate(time * 0.14);
        ctx.strokeStyle = pal.ring;
        ctx.lineWidth = 1.05;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 8, 0.15, Math.PI * 0.9);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 8, Math.PI * 1.1, Math.PI * 1.86);
        ctx.stroke();
        ctx.rotate(-time * 0.32);
        ctx.strokeStyle = pal.ringAccent;
        ctx.lineWidth = 0.95;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 16, 0, Math.PI * 2);
        ctx.stroke();
        for (let i = 0; i < 4; i++) {
          const a = i * Math.PI / 2 + time * 0.1;
          const r = AVATAR_RADIUS + 16;
          const x = Math.cos(a) * r, y = Math.sin(a) * r;
          ctx.save();
          ctx.translate(x, y);
          ctx.rotate(a);
          ctx.beginPath();
          ctx.moveTo(-3.5, 0);
          ctx.lineTo(0, -3.5);
          ctx.lineTo(3.5, 0);
          ctx.lineTo(0, 3.5);
          ctx.closePath();
          ctx.fillStyle = pal.ringAccent;
          ctx.fill();
          ctx.restore();
        }
        ctx.strokeStyle = pal.ringAccent;
        ctx.lineWidth = 0.7;
        for (let i = 0; i < 8; i++) {
          const a = i * Math.PI / 4;
          const r1 = AVATAR_RADIUS + 11, r2 = AVATAR_RADIUS + 14;
          ctx.beginPath();
          ctx.moveTo(Math.cos(a) * r1, Math.sin(a) * r1);
          ctx.lineTo(Math.cos(a) * r2, Math.sin(a) * r2);
          ctx.stroke();
        }
      } else if (fireflyTheme() === "sam") {
        ctx.rotate(time * 0.22);
        ctx.strokeStyle = pal.ring;
        ctx.lineWidth = 1.15;
        ctx.setLineDash([5, 4, 2, 5]);
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 9, 0, Math.PI * 2);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.rotate(-time * 0.4);
        ctx.strokeStyle = pal.ringAccent;
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        for (let i = 0; i < 8; i++) {
          const a = i * Math.PI / 4;
          const r = AVATAR_RADIUS + 15;
          const x = Math.cos(a) * r, y = Math.sin(a) * r;
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.closePath();
        ctx.stroke();
        const r = AVATAR_RADIUS + 19;
        for (let i = 0; i < 4; i++) {
          const a = i * Math.PI / 2;
          ctx.save();
          ctx.rotate(a);
          ctx.beginPath();
          ctx.moveTo(r - 8, -1.1);
          ctx.lineTo(r, -1.1);
          ctx.lineTo(r, 1.1);
          ctx.stroke();
          ctx.restore();
        }
      } else {
        ctx.rotate(time * 0.24);
        ctx.strokeStyle = pal.ring;
        ctx.lineWidth = 1.15;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 8, 0.2, Math.PI * 1.05);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 8, Math.PI * 1.24, Math.PI * 1.86);
        ctx.stroke();

        ctx.rotate(-time * 0.56);
        ctx.strokeStyle = pal.ringAccent;
        ctx.lineWidth = 1.0;
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 15, 0.55, Math.PI * 0.95);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, 0, AVATAR_RADIUS + 15, Math.PI * 1.5, Math.PI * 1.88);
        ctx.stroke();
      }
      ctx.restore();
    }

    function updateAndDraw(dt) {
      resize();
      elapsed += dt;
      hoverStrength += ((hover ? 1 : 0) - hoverStrength) * Math.min(1, dt * 6);

      const appMode = document.body.dataset.appMode || "chat";
      const pal = palette();
      ctx.clearRect(0, 0, SIZE, SIZE);
      ctx.save();
      ctx.globalCompositeOperation = pal.composite;
      const butterflyArt = window.FireflyButterflies;

      drawAuraAndRings(pal, elapsed, appMode);

      if (butterflyArt) {
        butterflyBoost = Math.max(0, butterflyBoost - dt * 0.9);
        const writing = appMode === "writing";
        const coding = appMode === "code";
        const butterflyPalette = butterflyArt.palette();
        for (let i = 0; i < (writing ? 1 : 2); i++) {
          const b = butterflies[i];
          b.angle += dt * (writing ? 0.16 : coding ? 0.28 : 0.26) * (1 + butterflyBoost * 1.4);
          b.wingPhase += dt * ((coding ? 2.4 : 3) + Math.max(0, Math.sin(elapsed + i)) * (coding ? 3 : 6) + butterflyBoost * 14);
          const bx = HALF + Math.cos(b.angle) * (coding ? 72 : 77);
          const by = HALF + Math.sin(b.angle) * (coding ? 72 : 63);
          if (writing && butterflyArt.drawFeather) {
            butterflyArt.drawFeather(ctx, bx, by, 9, Math.sin(b.angle) * 0.45 + 0.35, b.wingPhase, butterflyPalette.alpha * 1.2, butterflyPalette);
          } else if (coding && butterflyArt.drawCodeGlyph) {
            butterflyArt.drawCodeGlyph(ctx, bx, by, 7.5, Math.sin(b.angle) * 0.22, b.wingPhase, butterflyPalette.alpha * 1.2, butterflyPalette);
          } else if (fireflyTheme() === "spring" && butterflyArt.drawSakuraPetal) {
            butterflyArt.drawSakuraPetal(ctx, bx, by, 7, Math.sin(b.angle) * 0.4, b.wingPhase, butterflyPalette.alpha, butterflyPalette);
          } else if (fireflyTheme() === "afterflare" && butterflyArt.drawPrismButterfly) {
            butterflyArt.drawPrismButterfly(ctx, bx, by, 8, Math.sin(b.angle) * 0.4, b.wingPhase, butterflyPalette.alpha, butterflyPalette);
          } else if (fireflyTheme() === "sam" && butterflyArt.drawPlasmaShard) {
            butterflyArt.drawPlasmaShard(ctx, bx, by, 8, -0.4 + Math.sin(b.angle) * 0.25, b.wingPhase, butterflyPalette.alpha, butterflyPalette);
          } else {
            butterflyArt.draw(ctx, bx, by, 7, Math.sin(b.angle) * 0.4, b.wingPhase, butterflyPalette.alpha, butterflyPalette);
          }
        }
      }

      for (const orb of orbitals) {
        orb.angle += orb.speed * (appMode === "writing" ? 0.72 : 1) * (1 + hoverStrength * 0.55) * dt;
        const breathe = 1 + Math.sin(elapsed * 1.3 + orb.phase) * 0.06 + hoverStrength * 0.05;
        const cosT = Math.cos(orb.tilt);
        const sinT = Math.sin(orb.tilt);
        const lx = Math.cos(orb.angle) * orb.radiusX * breathe;
        const ly = Math.sin(orb.angle) * orb.radiusY * breathe;
        let x = HALF + lx * cosT - ly * sinT;
        let y = HALF + lx * sinT + ly * cosT;

        if (hoverStrength > 0.01) {
          x += (pointerX - HALF) * 0.06 * hoverStrength;
          y += (pointerY - HALF) * 0.06 * hoverStrength;
        }

        if (dt > 0) {
          orb.trail.push({x, y});
          if (orb.trail.length > 5) orb.trail.shift();
        }

        const rgb = pal.colors[orb.colorIndex % pal.colors.length];
        const twinkle = 0.52 + 0.48 * Math.sin(elapsed * orb.pulseSpeed + orb.phase);
        const alpha = (0.48 + twinkle * 0.44) * (1 + hoverStrength * 0.14);

        if (appMode === "code" && orb.trail.length > 1) {
          ctx.strokeStyle = rgba(rgb, alpha * 0.24);
          ctx.lineWidth = 0.9;
          ctx.beginPath();
          ctx.moveTo(orb.trail[0].x, orb.trail[0].y);
          for (let i = 1; i < orb.trail.length; i++) ctx.lineTo(orb.trail[i].x, orb.trail[i].y);
          ctx.stroke();
        } else {
          for (let i = 0; i < orb.trail.length - 1; i++) {
            const pt = orb.trail[i];
            const ratio = (i + 1) / orb.trail.length;
            ctx.fillStyle = rgba(rgb, alpha * ratio * 0.28);
            ctx.beginPath();
            ctx.arc(pt.x, pt.y, Math.max(0.6, orb.size * ratio * 0.55), 0, Math.PI * 2);
            ctx.fill();
          }
        }

        drawSparkle(x, y, orb.size * (0.9 + twinkle * 0.25), rgb, alpha,
          fireflyTheme() === "afterflare" || orb.star && twinkle > 0.72, appMode);
      }

      for (const p of drifters) {
        if (dt > 0) {
          p.life += dt / p.maxLife;
          if (p.life >= 1) {
            resetDrifter(p, false);
          } else {
            const sway = Math.sin(elapsed * p.swayFreq + p.phase) * p.swayAmp;
            p.x += (p.vx + (appMode === "code" ? sway * 0.35 : sway)) * dt;
            p.y += p.vy * dt;
            if (hoverStrength > 0.02) {
              const dx = pointerX - p.x;
              const dy = pointerY - p.y;
              const d = Math.hypot(dx, dy);
              if (d > 10 && d < 96) {
                const pull = (1 - d / 96) * 24 * hoverStrength * dt;
                p.x += (dx / d) * pull;
                p.y += (dy / d) * pull;
              }
            }
          }
        }
        const env = Math.sin(clamp(p.life, 0, 1) * Math.PI);
        const twinkle = 0.62 + 0.38 * Math.sin(elapsed * 3.8 + p.phase);
        const rgb = pal.colors[p.colorIndex % pal.colors.length];
        const chatTheme = fireflyTheme();
        if (appMode === "chat" && chatTheme === "spring" && butterflyArt?.drawSakuraPetal) {
          butterflyArt.drawSakuraPetal(ctx, p.x, p.y, p.size * 1.3, p.phase, elapsed * p.swayFreq + p.phase, env * twinkle * 0.78, butterflyArt.palette());
        } else if (appMode === "chat" && chatTheme === "afterflare" && butterflyArt?.drawPrismButterfly && p.star) {
          butterflyArt.drawPrismButterfly(ctx, p.x, p.y, p.size * 2.2, p.phase, elapsed * 3 + p.phase, env * twinkle * 0.78, butterflyArt.palette());
        } else if (appMode === "chat" && chatTheme === "sam" && butterflyArt?.drawPlasmaShard && p.star) {
          butterflyArt.drawPlasmaShard(ctx, p.x, p.y, p.size * 2.0, -0.4, elapsed * 4 + p.phase, env * twinkle * 0.8, butterflyArt.palette());
        } else {
          drawSparkle(p.x, p.y, p.size * (0.75 + env * 0.35), rgb, env * twinkle * 0.92, p.star && env > 0.55, appMode);
        }
      }

      for (let i = ripples.length - 1; i >= 0; i--) {
        const r = ripples[i];
        r.radius += 110 * dt;
        r.alpha -= 1.35 * dt;
        if (r.alpha <= 0.01 || r.radius >= r.maxRadius) {
          ripples.splice(i, 1);
          continue;
        }
        ctx.strokeStyle = rgba(pal.ripple, r.alpha * 0.65);
        ctx.lineWidth = 1.4;
        if (appMode === "code") {
          const half = r.radius * 0.92;
          const cr = Math.min(20, half * 0.35);
          ctx.beginPath();
          ctx.roundRect(r.x - half, r.y - half, half * 2, half * 2, cr);
          ctx.stroke();
        } else {
          ctx.beginPath();
          ctx.arc(r.x, r.y, r.radius, 0, Math.PI * 2);
          ctx.stroke();
        }
      }

      for (let i = bursts.length - 1; i >= 0; i--) {
        const b = bursts[i];
        b.life += dt / b.maxLife;
        if (b.life >= 1) {
          bursts.splice(i, 1);
          continue;
        }
        b.vx *= Math.pow(0.18, dt);
        b.vy = b.vy * Math.pow(0.24, dt) - 10 * dt;
        b.x += b.vx * dt;
        b.y += b.vy * dt;
        const fade = (1 - b.life) * (1 - b.life * 0.35);
        const rgb = pal.colors[b.colorIndex % pal.colors.length];
        if (appMode === "chat" && fireflyTheme() === "spring" && butterflyArt?.drawSakuraPetal && b.star) {
          butterflyArt.drawSakuraPetal(ctx, b.x, b.y, b.size * 2.2, Math.atan2(b.vy, b.vx), elapsed * 2 + b.colorIndex, fade * 0.9, butterflyArt.palette());
        } else if (appMode === "chat" && fireflyTheme() === "afterflare" && butterflyArt?.drawPrismButterfly && b.star) {
          butterflyArt.drawPrismButterfly(ctx, b.x, b.y, b.size * 2.8, Math.atan2(b.vy, b.vx), elapsed * 4 + b.colorIndex, fade, butterflyArt.palette());
        } else if (appMode === "chat" && fireflyTheme() === "sam" && butterflyArt?.drawPlasmaShard && b.star) {
          butterflyArt.drawPlasmaShard(ctx, b.x, b.y, b.size * 2.6, Math.atan2(b.vy, b.vx), elapsed * 4 + b.colorIndex, fade, butterflyArt.palette());
        } else {
          drawSparkle(b.x, b.y, b.size * (0.7 + fade * 0.45), rgb, fade * 0.96, b.star, appMode);
        }
      }

      ctx.restore();
    }

    function frame(now) {
      rafId = null;
      if (!isActive() || reducedMotion) {
        sync();
        return;
      }
      if (!lastTime || now - lastTime >= FRAME_INTERVAL) {
        const dt = lastTime ? Math.min(0.05, (now - lastTime) / 1000) : 0.016;
        lastTime = now;
        updateAndDraw(dt);
        frameCount++;
      }
      rafId = requestAnimationFrame(frame);
    }

    function sync() {
      const active = isActive();
      if (!active || reducedMotion) {
        if (rafId !== null) {
          cancelAnimationFrame(rafId);
          rafId = null;
        }
        lastTime = 0;
        if (dragging()) return;
        hover = false;
        hoverStrength = 0;
        butterflyBoost = 0;
        pointerX = pointerY = HALF;
        bursts.length = ripples.length = 0;
        for (const orb of orbitals) orb.trail.length = 0;
        mark.classList.remove("bursting");
        if (active) updateAndDraw(0);
        return;
      }
      if (rafId === null) {
        lastTime = 0;
        rafId = requestAnimationFrame(frame);
      }
    }

    mark.addEventListener("pointerenter", () => {
      hover = true;
    });
    mark.addEventListener("pointerleave", () => {
      hover = false;
      pointerX = HALF;
      pointerY = HALF;
    });
    mark.addEventListener("pointermove", event => {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      pointerX = clamp(((event.clientX - rect.left) / rect.width) * SIZE, 0, SIZE);
      pointerY = clamp(((event.clientY - rect.top) / rect.height) * SIZE, 0, SIZE);
    });
    mark.addEventListener("click", event => {
      if (reducedMotion || !isActive()) return;
      const rect = canvas.getBoundingClientRect();
      const x = rect.width ? ((event.clientX - rect.left) / rect.width) * SIZE : HALF;
      const y = rect.height ? ((event.clientY - rect.top) / rect.height) * SIZE : HALF;
      spawnBurst(x, y);
      mark.classList.remove("bursting");
      void mark.offsetWidth;
      mark.classList.add("bursting");
    });

    const observer = new MutationObserver(() => {
        reseedIfNeeded();
        sync();
    });
    observer.observe(main, {attributes: true, attributeFilter: ["class"]});
    observer.observe(document.body, {attributes: true, attributeFilter: ["class", "data-app-mode"]});
    observer.observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme", "data-firefly-theme"]});
    if (reviewWorkspace) observer.observe(reviewWorkspace, {attributes: true, attributeFilter: ["hidden", "data-presentation"]});
    const dialogs = typeof document.querySelectorAll === "function" ? document.querySelectorAll("dialog") : [settingsDialog];
    for (const dialog of dialogs) {
      if (dialog) observer.observe(dialog, {attributes: true, attributeFilter: ["open"]});
    }
    document.addEventListener("visibilitychange", sync);
    window.addEventListener("pagehide", () => { pageActive = false; sync(); });
    window.addEventListener("pageshow", () => { pageActive = true; sync(); });
    window.addEventListener("resize", () => {
      // updateAndDraw resizes and paints together, including on the first frame after drag.
      if (reducedMotion && isActive()) updateAndDraw(0);
    });
    if (motionQuery?.addEventListener) {
      motionQuery.addEventListener("change", event => {
        reducedMotion = event.matches;
        sync();
      });
    }

    seedParticles();
    currentKey = `${document.body.dataset.appMode || "chat"}:${fireflyTheme()}:${themeKey()}`;
    sync();

    window.fireflyAvatarParticles = {
      isRunning: () => rafId !== null,
      burst: () => spawnBurst(HALF, HALF),
      stats: () => ({
        orbitals: orbitals.length,
        drifters: drifters.length,
        bursts: bursts.length,
        ripples: ripples.length,
        butterflies: document.body.dataset.appMode === "writing" ? 1 : 2,
        butterflyBoost,
        theme: themeKey(),
        fireflyTheme: fireflyTheme(),
        mode: document.body.dataset.appMode,
        reducedMotion,
        frames: frameCount,
        running: rafId !== null,
      }),
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
