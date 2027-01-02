"use strict";

const state = window.fireAgentLive2DState = {
  ready: false, error: "", frames: 0, lastMood: "idle", expressionApplied: false,
  mouth: 0, lastFocus: null, lastTapHit: null, availableMoods: [], webgl: false,
  mirrored: false, contextLost: false, paused: false,
  form: "live2d", availableForms: ["live2d"], skin: "classic", availableSkins: ["classic"], hitMaskVersion: 0,
};
const moods = {
  idle: ["expression00.exp3", "表情组", "回正"],
  thinking: ["expression6.exp3", "表情组", "疑问（按键）"],
  cat: ["expression2.exp3", "其他组#2", "猫耳（点击）"],
  sunglasses: ["expression1.exp3", "其他组#3", "墨镜（点击）"],
  happy: ["expression10.exp3", "表情组", "嘻嘻（按键）"],
  sad: ["expression3.exp3", "表情组", "难受（按键）"],
  angry: ["expression5.exp3", "表情组", "生气（按键）"],
  disdain: ["expression4.exp3", "表情组", "鄙夷（按键）"],
  cry: ["expression7.exp3", "表情组", "哭泣（按键）"],
  sweat: ["expression8.exp3", "表情组", "流汗（按键）"],
  blank: ["expression9.exp3", "表情组", "呆愣（按键）"],
  ignite: ["expression00.exp3", "表情组", "点燃星海（点击）"],
  smile: ["expression00.exp3", "Tick2", "笑一笑（待机）"],
  watch: ["expression00.exp3", "Tick2", "一起看（待机）"],
  cute: ["expression00.exp3", "Tick2", "很可爱（待机）"],
};
state.availableMoods = Object.keys(moods);
state.lastTapHit = null;
let model, chibi, config, app, resetTimer, idleTimer, resizeObserver, disposed = false, mouthTarget = 0;
let defaultEyeBlink = null, activeExpression = null, moodSeq = 0, renderPaused = false, mirrored = false;
let canvasEl = null, stageEl = null, onContextLost = null, onContextRestored = null;
let dprMediaQuery = null, onDprChange = null;
let hitMaskCanvas = null, hitMaskCtx = null, cachedHitMask = null, cachedHitMaskBits = null;
let hitMaskDirty = false, lastHitMaskSampleAt = 0, hitMaskVersion = 0;
let hitMaskForceRefresh = false, onPostRender = null;
let chibiStreamCanvas = null, chibiStreamCtx = null;
let chibiStreamId = 0, chibiStreamWidth = 0, chibiStreamHeight = 0;
let chibiStreamInFlight = false, chibiStreamUploadSeq = 0;
const outfits = new Map();
const PERSISTENT_MOODS = new Set(["idle", "thinking", "sunglasses", "sit", "sleep", "lift", "perch", "peek", "lean",
  "walkLeft", "walkRight", "runLeft", "runRight", "walkFront", "walkBack", "runFront", "runBack"]);
const FULL_MOTION_MOODS = new Set(["ignite", "smile", "watch", "cute"]);
const CLOSED_EYE_MOODS = new Set(["sad", "angry", "disdain", "cry", "sweat"]);
const LIP_SYNC_EPSILON = 0.001;
const MAX_ACTION_DURATION_MS = 12000;
const FALLBACK_DURATIONS = { ignite: 3500, smile: 11000, watch: 12000, cute: 11000 };
const HIT_MASK_COLS = 80;
const HIT_MASK_ROWS = 56;
const HIT_MASK_ALPHA_THRESHOLD = 20;
const HIT_MASK_MIN_OPAQUE_CELLS = 8;
const HIT_MASK_MIN_OPAQUE_RATIO = 0.015;
const HIT_MASK_MIN_SAMPLE_INTERVAL_MS = 180;

function encodeHitMaskBase64(bytes) {
  if (typeof btoa === "function") {
    let binary = "";
    for (const byte of bytes) binary += String.fromCharCode(byte);
    return btoa(binary);
  }
  // Minimal VM contexts may provide neither btoa nor Node's Buffer.
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  let encoded = "";
  for (let i = 0; i < bytes.length; i += 3) {
    const a = bytes[i];
    const b = i + 1 < bytes.length ? bytes[i + 1] : 0;
    const c = i + 2 < bytes.length ? bytes[i + 2] : 0;
    const n = (a << 16) | (b << 8) | c;
    encoded += alphabet[(n >> 18) & 63];
    encoded += alphabet[(n >> 12) & 63];
    encoded += i + 1 < bytes.length ? alphabet[(n >> 6) & 63] : "=";
    encoded += i + 2 < bytes.length ? alphabet[n & 63] : "=";
  }
  return encoded;
}

function canDrawChibiHitMask() {
  return state.form === "chibi" && typeof chibi?.drawHitMask === "function";
}

function pushChibiStreamFrame() {
  if (disposed || !state.ready || state.form !== "chibi" || chibiStreamId <= 0 || chibiStreamInFlight
    || !stageEl || typeof chibi?.drawToCanvas !== "function" || typeof fetch !== "function") return false;
  const token = config?.chibiFrameToken;
  if (!token) return false;
  const stageWidth = Math.round(Number(stageEl.clientWidth) || 0);
  const stageHeight = Math.round(Number(stageEl.clientHeight) || 0);
  if (stageWidth <= 0 || stageHeight <= 0) return false;
  try {
    if (!chibiStreamCanvas) chibiStreamCanvas = document.createElement?.("canvas");
    if (!chibiStreamCanvas) return false;
    if (!chibiStreamCtx) chibiStreamCtx = chibiStreamCanvas.getContext?.("2d", { willReadFrequently: true });
    if (!chibiStreamCtx) return false;
    if (chibiStreamCanvas.width !== chibiStreamWidth || chibiStreamCanvas.height !== chibiStreamHeight) {
      chibiStreamCanvas.width = chibiStreamWidth;
      chibiStreamCanvas.height = chibiStreamHeight;
    }
    const drew = chibi.drawToCanvas(chibiStreamCtx, chibiStreamWidth, chibiStreamHeight,
      stageWidth, stageHeight, mirrored);
    if (!drew) return false;
    const imageData = chibiStreamCtx.getImageData(0, 0, chibiStreamWidth, chibiStreamHeight);
    const data = imageData?.data;
    if (!data || data.byteLength !== chibiStreamWidth * chibiStreamHeight * 4) return false;
    const body = data.byteOffset === 0 && data.byteLength === data.buffer.byteLength
      ? data.buffer : data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
    const streamId = chibiStreamId, w = chibiStreamWidth, h = chibiStreamHeight;
    const uploadSeq = ++chibiStreamUploadSeq;
    chibiStreamInFlight = true;
    Promise.resolve(fetch(`/api/chibi/frame?stream=${streamId}&w=${w}&h=${h}&token=${encodeURIComponent(token)}`, {
      method: "POST", body, headers: { "Content-Type": "application/octet-stream" },
    })).catch(() => {}).finally(() => {
      if (chibiStreamUploadSeq === uploadSeq) chibiStreamInFlight = false;
    });
    return true;
  } catch {
    chibiStreamInFlight = false;
    return false;
  }
}

function sampleHitMaskFromCanvas() {
  if (disposed || !state.ready || state.contextLost || !canvasEl || !stageEl) return cachedHitMask;
  const stageWidth = Math.round(Number(stageEl.clientWidth) || 0);
  const stageHeight = Math.round(Number(stageEl.clientHeight) || 0);
  if (stageWidth <= 0 || stageHeight <= 0) return cachedHitMask;
  const total = HIT_MASK_COLS * HIT_MASK_ROWS;
  let data;
  try {
    if (!hitMaskCtx) {
      hitMaskCanvas = document.createElement?.("canvas");
      if (!hitMaskCanvas) return cachedHitMask;
      hitMaskCanvas.width = HIT_MASK_COLS;
      hitMaskCanvas.height = HIT_MASK_ROWS;
      hitMaskCtx = hitMaskCanvas.getContext?.("2d", { willReadFrequently: true });
      if (!hitMaskCtx) return cachedHitMask;
    }
    // Copy the backing buffer before compositing. CSS mirroring only affects display.
    hitMaskCtx.clearRect(0, 0, HIT_MASK_COLS, HIT_MASK_ROWS);
    if (canDrawChibiHitMask()) {
      const drew = chibi.drawHitMask(hitMaskCtx, HIT_MASK_COLS, HIT_MASK_ROWS, stageWidth, stageHeight);
      if (!drew) return cachedHitMask;
    } else {
      hitMaskCtx.drawImage(canvasEl, 0, 0, HIT_MASK_COLS, HIT_MASK_ROWS);
    }
    const imageData = hitMaskCtx.getImageData(0, 0, HIT_MASK_COLS, HIT_MASK_ROWS);
    data = imageData?.data;
  } catch {
    return cachedHitMask;
  }
  if (!data || data.length < total * 4) return cachedHitMask;
  const bits = new Uint8Array((total + 7) >> 3);
  let opaqueCount = 0;
  for (let i = 0; i < total; i += 1) {
    if (data[i * 4 + 3] >= HIT_MASK_ALPHA_THRESHOLD) {
      opaqueCount += 1;
      bits[i >> 3] |= 1 << (i & 7);
    }
  }
  const opaqueRatio = opaqueCount / total;
  if (opaqueCount < HIT_MASK_MIN_OPAQUE_CELLS || opaqueRatio < HIT_MASK_MIN_OPAQUE_RATIO) {
    return cachedHitMask;
  }
  cachedHitMask = {
    cols: HIT_MASK_COLS, rows: HIT_MASK_ROWS, stageWidth, stageHeight,
    bits: encodeHitMaskBase64(bits), opaqueRatio, version: ++hitMaskVersion,
  };
  cachedHitMaskBits = bits;
  hitMaskDirty = false;
  lastHitMaskSampleAt = Date.now();
  state.hitMaskVersion = hitMaskVersion;
  return cachedHitMask;
}

function hitMaskContains(x, y) {
  const { cols, rows, stageWidth, stageHeight } = cachedHitMask;
  // mapStageX maps the mirrored left edge to stageWidth.
  if (!Number.isFinite(x) || !Number.isFinite(y) || y < 0 || y >= stageHeight
    || (mirrored ? x <= 0 || x > stageWidth : x < 0 || x >= stageWidth)) return false;
  const col = Math.min(cols - 1, Math.floor(x / stageWidth * cols));
  const row = Math.floor(y / stageHeight * rows);
  for (let r = Math.max(0, row - 1); r <= Math.min(rows - 1, row + 1); r += 1) {
    for (let c = Math.max(0, col - 1); c <= Math.min(cols - 1, col + 1); c += 1) {
      const index = r * cols + c;
      if ((cachedHitMaskBits[index >> 3] & (1 << (index & 7))) !== 0) return true;
    }
  }
  return false;
}

function markHitMaskDirty() {
  if (!disposed) hitMaskDirty = true;
}

function installHitMaskPostRender() {
  if (!app?.renderer || typeof app.renderer.on !== "function") return;
  onPostRender = () => {
    if (!hitMaskDirty) return;
    const now = Date.now();
    if (hitMaskForceRefresh || !cachedHitMask || now - lastHitMaskSampleAt >= HIT_MASK_MIN_SAMPLE_INTERVAL_MS) {
      sampleHitMaskFromCanvas();
    }
  };
  app.renderer.on("postrender", onPostRender);
}

async function preloadMenuAssets() {
  const manager = model.internalModel.motionManager;
  const expressions = manager?.expressionManager;
  const pending = [];
  const names = new Set();
  for (const [expression, group, motion] of Object.values(moods)) {
    if (!names.has(expression)) {
      names.add(expression);
      const id = expressions?.getExpressionIndex?.(expression);
      if (id >= 0 && expressions.loadExpression) pending.push(expressions.loadExpression(id));
    }
    const index = config.motionGroups[group]?.indexOf(motion);
    // Accessories such as cat ears have an expression but no motion file.
    if (manager?.definitions?.[group]?.[index]?.File) {
      pending.push(manager.loadMotion(group, index));
    }
  }
  const results = await Promise.allSettled(pending);
  if (results.some(result => !result.value)) {
    // Pixi 0.4 also caches failed requests separately from the loaded assets.
    // Let the next click retry them without discarding successfully loaded data.
    const release = PIXI.live2d.Live2DFactory?.releaseTasks;
    release?.call(manager);
    if (expressions) release?.call(expressions);
  }
}

function resetCoreParametersToDefault() {
  const coreModel = model?.internalModel?.coreModel;
  if (
    !coreModel
    || typeof coreModel.getParameterCount !== "function"
    || typeof coreModel.getParameterDefaultValue !== "function"
    || typeof coreModel.setParameterValueByIndex !== "function"
  ) {
    return;
  }
  const count = coreModel.getParameterCount();
  for (let i = 0; i < count; i += 1) {
    coreModel.setParameterValueByIndex(i, coreModel.getParameterDefaultValue(i));
  }
  coreModel.saveParameters?.();
}

function startIdleTimer() {
  if (disposed || document.hidden || idleTimer != null || typeof setInterval !== "function") return;
  idleTimer = setInterval(() => {
    if (state.form === "chibi" && (state.managed || state.quiet)) return;
    if (state.lastMood === "idle" && mouthTarget < 0.1) {
      const actions = state.form === "chibi"
        ? ["smile", "watch", "stretch", "yawn", "hair", "daydream", "doze", "wave"]
        : ["smile", "watch", "cute"];
      window.fireAgentLive2D.setMood(actions[Math.floor(Math.random() * actions.length)]);
    }
  }, 60000);
}

function stopIdleTimer() {
  if (typeof clearInterval === "function") clearInterval(idleTimer);
  idleTimer = null;
}

function fail(error) {
  state.error = error.message || String(error);
  document.querySelector("#status").textContent = `Live2D 加载失败：${state.error}`;
  console.error(error);
}

function applyMirror() {
  const canvas = document.querySelector("canvas");
  if (canvas && canvas.style) {
    canvas.style.transform = mirrored ? "scaleX(-1)" : "";
  }
}

function mapStageX(x) {
  if (!mirrored) return x;
  const stage = document.querySelector("#stage");
  const width = Number(stage?.clientWidth);
  return Number.isFinite(width) && width > 0 ? width - x : x;
}

function currentDevicePixelRatio() {
  const dpr = Number(window.devicePixelRatio);
  return Number.isFinite(dpr) && dpr > 1 ? dpr : 1;
}

function unwatchDevicePixelRatio() {
  if (dprMediaQuery && onDprChange) {
    if (typeof dprMediaQuery.removeEventListener === "function") {
      dprMediaQuery.removeEventListener("change", onDprChange);
    } else if (typeof dprMediaQuery.removeListener === "function") {
      dprMediaQuery.removeListener(onDprChange);
    }
  }
  dprMediaQuery = onDprChange = null;
}

function watchDevicePixelRatio() {
  unwatchDevicePixelRatio();
  if (disposed || typeof window.matchMedia !== "function") return;
  const rawDpr = Number(window.devicePixelRatio);
  if (!Number.isFinite(rawDpr) || rawDpr <= 0) return;
  const mq = window.matchMedia(`(resolution: ${rawDpr}dppx)`);
  if (!mq) return;
  dprMediaQuery = mq;
  onDprChange = () => {
    if (disposed) return;
    watchDevicePixelRatio();
    fit();
  };
  if (typeof mq.addEventListener === "function") {
    mq.addEventListener("change", onDprChange);
  } else if (typeof mq.addListener === "function") {
    mq.addListener(onDprChange);
  }
}

function fit() {
  const stage = document.querySelector("#stage");
  if (!stage) return;
  const width = stage.clientWidth || 1;
  const height = stage.clientHeight || 1;
  const dpr = currentDevicePixelRatio();
  if (app?.renderer) {
    const dprChanged = Number(app.renderer.resolution) !== dpr;
    const targetWidth = Math.round(width * dpr);
    const targetHeight = Math.round(height * dpr);
    const sizeChanged = Number.isFinite(app.renderer.width) && Number.isFinite(app.renderer.height)
      && (app.renderer.width !== targetWidth || app.renderer.height !== targetHeight);
    if (dprChanged || sizeChanged) {
      app.renderer.resolution = dpr;
      if (typeof app.renderer.resize === "function") {
        app.renderer.resize(width, height);
        if (renderPaused && !state.contextLost && state.ready) app.render?.();
      }
    }
  }
  chibi?.fit(stage.clientWidth, stage.clientHeight);
  markHitMaskDirty();
  if (!model) return;
  model.scale.set(1);
  const bounds = model.getLocalBounds();
  const scale = Math.min(stage.clientWidth / bounds.width, stage.clientHeight / bounds.height) * 0.96;
  model.scale.set(scale);
  model.x = (stage.clientWidth - bounds.width * scale) / 2 - bounds.x * scale;
  model.y = stage.clientHeight - bounds.height * scale - bounds.y * scale;
}

window.fireAgentLive2D = {
  dispose() {
    disposed = true;
    moodSeq += 1;
    if (typeof clearTimeout === "function") clearTimeout(resetTimer);
    if (typeof clearInterval === "function") clearInterval(idleTimer);
    resizeObserver?.disconnect?.();
    unwatchDevicePixelRatio();
    if (canvasEl && typeof canvasEl.removeEventListener === "function") {
      if (onContextLost) canvasEl.removeEventListener("webglcontextlost", onContextLost);
      if (onContextRestored) canvasEl.removeEventListener("webglcontextrestored", onContextRestored);
    }
    if (onPostRender) app?.renderer?.off?.("postrender", onPostRender);
    canvasEl = stageEl = onContextLost = onContextRestored = onPostRender = null;
    if (hitMaskCanvas) hitMaskCanvas.width = hitMaskCanvas.height = 0;
    if (chibiStreamCanvas) chibiStreamCanvas.width = chibiStreamCanvas.height = 0;
    hitMaskCanvas = hitMaskCtx = cachedHitMask = cachedHitMaskBits = null;
    chibiStreamCanvas = chibiStreamCtx = null;
    chibiStreamId = chibiStreamWidth = chibiStreamHeight = 0;
    chibiStreamInFlight = false;
    hitMaskDirty = hitMaskForceRefresh = false;
    lastHitMaskSampleAt = hitMaskVersion = state.hitMaskVersion = 0;
    app?.ticker?.stop?.();
    app?.stop?.();
    if (model?.internalModel && defaultEyeBlink !== null) {
      model.internalModel.eyeBlink = defaultEyeBlink;
    }
    outfits.get(state.skin)?.enable(false);
    for (const outfit of outfits.values()) outfit.dispose();
    outfits.clear();
    chibi?.dispose();
    chibi = null;
    model?.destroy?.();
    app?.destroy?.();
    resetTimer = idleTimer = resizeObserver = model = app = config = null;
    defaultEyeBlink = activeExpression = null;
    renderPaused = false;
    mouthTarget = 0;
    state.mouth = 0;
    state.paused = false;
    state.contextLost = false;
    state.ready = false;
  },
  health() {
    return {
      ready: Boolean(state.ready),
      disposed: Boolean(disposed),
      contextLost: Boolean(state.contextLost),
      error: String(state.error || ""),
      frames: Number(state.frames) || 0,
      lastMood: String(state.lastMood || ""),
      paused: Boolean(renderPaused),
      hidden: Boolean(typeof document !== "undefined" && document.hidden),
      tickerStarted: app?.ticker ? app.ticker.started !== false : true,
    };
  },
  setOutfit(key) {
    if (state.form !== "chibi" || !chibi.setOutfit(key)) return false;
    state.outfit = key;
    markHitMaskDirty();
    return true;
  },
  holdTask(name) { state.task = name; },
  setVoice(value) { chibi?.setVoice(value); },
  setQuiet(value) {
    state.quiet = Boolean(value);
    state.managed = true;
    chibi?.setQuiet(state.quiet);
  },
  setFirefly(side) { chibi?.setFirefly(side); },
  setLowLoad(enabled, gameFps = 10) {
    if (!app?.ticker || disposed) return;
    state.lowLoad = enabled;
    state.gameFps = gameFps;
    app.ticker.maxFPS = enabled ? gameFps : state.form === "chibi" ? chibi.refreshRate : 30;
  },
  resumeVisible() {
    if (!disposed && state.ready && !renderPaused && !state.contextLost && !document.hidden) {
      app?.start?.();
      startIdleTimer();
    }
  },
  setPaused(paused) {
    const next = Boolean(paused);
    if (renderPaused === next) return renderPaused;
    renderPaused = next;
    state.paused = renderPaused;
    if (renderPaused) {
      app?.ticker?.stop?.();
      app?.stop?.();
      stopIdleTimer();
    } else if (!disposed && state.ready && !document.hidden && !state.contextLost) {
      app?.ticker?.start?.();
      app?.start?.();
      startIdleTimer();
    }
    return renderPaused;
  },
  setMood(name) {
    if ((!model && state.form !== "chibi") || disposed || (!moods[name] &&
        !(state.form === "chibi" && window.CHIBI_ACTIONS?.includes(name)))) return false;
    if (state.form === "chibi" && name === state.lastMood && PERSISTENT_MOODS.has(name)
      && state.expressionApplied && !renderPaused && app?.ticker?.started) return true;
    markHitMaskDirty();
    clearTimeout(resetTimer);
    const seq = ++moodSeq;
    if (renderPaused) {
      renderPaused = false;
      state.paused = false;
    }
    // Always wake the render loop on an explicit mood/action command, even if Chromium
    // left document.hidden stuck true after display sleep, lock screen, or fullscreen occlusion.
    if (!disposed && state.ready && !state.contextLost
      && app?.ticker && app.ticker.started === false) {
      app.ticker.start?.();
      app.start?.();
      startIdleTimer();
    }
    if (name !== state.task) state.task = "";
    state.lastMood = name;
    if (state.form === "chibi") {
      chibi.pose(name);
      state.expressionApplied = true;
      if (name === "idle") this.resetFocus();
      return true;
    }
    const [expression, group, motion] = moods[name];
    const motionManager = model.internalModel?.motionManager;
    const exprManager = motionManager?.expressionManager;
    let exprIndex = -1;
    if (exprManager) {
      if (typeof exprManager.getExpressionIndex === "function") {
        exprIndex = exprManager.getExpressionIndex(expression);
      }
      if (exprIndex >= 0 && Array.isArray(exprManager.expressions) && exprManager.expressions[exprIndex] === null) {
        exprManager.expressions[exprIndex] = undefined;
      }
      if ("reserveExpressionIndex" in exprManager) {
        exprManager.reserveExpressionIndex = -1;
      }
    }
    const managerHasSameExpr = exprIndex >= 0
      && Boolean(exprManager?.expressions?.[exprIndex])
      && exprManager.expressions[exprIndex] === exprManager.currentExpression;
    const alreadyActive = activeExpression === expression || managerHasSameExpr;
    state.expressionApplied = alreadyActive;
    motionManager?.stopAllMotions?.();
    motionManager?.state?.reset?.();
    const index = (config.motionGroups[group] || []).indexOf(motion);
    const motionKey = `${group}:${motion}`;
    const hasMotion = index >= 0 && Boolean(config.motionDurations?.[motionKey] || config.motionSounds?.[motionKey]);
    if (hasMotion && motionManager?.motionGroups?.[group] && motionManager.motionGroups[group][index] === null) {
      motionManager.motionGroups[group][index] = undefined;
    }
    if (model.internalModel && defaultEyeBlink !== null) {
      model.internalModel.eyeBlink = CLOSED_EYE_MOODS.has(name) ? null : defaultEyeBlink;
    }
    if (name === "idle") {
      this.resetFocus();
      model.internalModel?.coreModel?.setParameterValueById?.("ParamEyeBallX", 0);
      model.internalModel?.coreModel?.setParameterValueById?.("ParamEyeBallY", 0);
    }
    if (!hasMotion) resetCoreParametersToDefault();
    const applyExprOutcome = result => {
      if (result !== false) {
        activeExpression = expression;
        state.expressionApplied = true;
        return;
      }
      const sameInManager = exprIndex >= 0
        && Boolean(exprManager?.expressions?.[exprIndex])
        && exprManager.expressions[exprIndex] === exprManager.currentExpression;
      if (alreadyActive || sameInManager) {
        exprManager?.restoreExpression?.();
        activeExpression = expression;
        state.expressionApplied = true;
      } else {
        state.expressionApplied = false;
      }
    };
    const exprResult = model.expression(expression);
    if (exprResult && typeof exprResult.then === "function") {
      exprResult.then(result => {
        if (disposed || seq !== moodSeq) return;
        applyExprOutcome(result);
      }).catch(fail);
    } else {
      applyExprOutcome(exprResult);
    }
    if (hasMotion) {
      const startMotion = () => Promise.resolve(model.motion(group, index, 3)).then(started => {
        if (disposed) return;
        if (seq !== moodSeq) {
          const current = motionManager?.state;
          const currentMood = moods[state.lastMood];
          if (started !== false && current?.currentGroup === group && current?.currentIndex === index
            && !(currentMood && currentMood[1] === group && (config.motionGroups[group] || []).indexOf(currentMood[2]) === index)) {
            motionManager?.stopAllMotions?.();
          }
          return;
        }
        if (started === false) {
          motionManager?.stopAllMotions?.();
          motionManager?.state?.reset?.();
          Promise.resolve(model.motion(group, index, 3)).catch(fail);
        }
      }).catch(fail);
      startMotion();
    }
    if (!PERSISTENT_MOODS.has(name)) {
      const duration = FULL_MOTION_MOODS.has(name)
        ? (() => {
          const durationSec = Number(config.motionDurations?.[`${group}:${motion}`]);
          const computed = Number.isFinite(durationSec) && durationSec > 0
            ? Math.ceil(durationSec * 1000) + 500
            : FALLBACK_DURATIONS[name];
          return Math.min(computed, MAX_ACTION_DURATION_MS);
        })()
        : 7000;
      resetTimer = setTimeout(() => window.fireAgentLive2D.setMood("idle"), duration);
    }
    return true;
  },
  setForm(name) {
    if (name !== "chibi") {
      chibiStreamId = 0;
      chibiStreamWidth = 0;
      chibiStreamHeight = 0;
      chibiStreamInFlight = false;
    }
    if (disposed || !state.ready || !state.availableForms.includes(name) || name === state.form) return false;
    state.form = name;
    model.visible = name === "live2d";
    chibi.root.visible = name === "chibi";
    chibi.reset();
    chibi.setVoice(false);
    state.availableMoods = Object.keys(moods);
    if (name === "chibi") state.availableMoods = ["idle", ...window.CHIBI_ACTIONS];
    this.setMood("idle");
    app.ticker.maxFPS = state.lowLoad ? state.gameFps || 10 : (name === "chibi" ? chibi.refreshRate : 30);
    markHitMaskDirty();
    this.resetFocus();
    this.getHitMask(true);
    return true;
  },
  setChibiFrameStream(streamId, targetWidth = 0, targetHeight = 0) {
    const id = Math.max(0, Math.floor(Number(streamId) || 0));
    if (id === 0 || disposed || state.form !== "chibi") {
      chibiStreamId = 0;
      chibiStreamWidth = 0;
      chibiStreamHeight = 0;
      chibiStreamInFlight = false;
      return false;
    }
    const w = Math.max(1, Math.min(1280, Math.round(Number(targetWidth) || 0)));
    const h = Math.max(1, Math.min(1280, Math.round(Number(targetHeight) || 0)));
    chibiStreamId = id;
    chibiStreamWidth = w;
    chibiStreamHeight = h;
    chibiStreamInFlight = false;
    if (!disposed && state.ready && !renderPaused && !state.contextLost
      && app?.ticker && app.ticker.started === false) {
      app.ticker.start?.();
      app.start?.();
    }
    pushChibiStreamFrame();
    return true;
  },
  setSkin(name) {
    if (name === "chibi" || state.form !== "live2d") return false;
    if (disposed || !state.ready || !state.availableSkins.includes(name)) return false;
    if (name !== state.skin) {
      outfits.get(state.skin)?.enable(false);
      outfits.get(name)?.enable(true);
      state.skin = name;
      markHitMaskDirty();
      if (renderPaused && !state.contextLost) app.render?.();
    }
    return true;
  },
  setMirrored(enabled) {
    mirrored = Boolean(enabled);
    state.mirrored = mirrored;
    applyMirror();
    return mirrored;
  },
  tap(x, y, held = false) {
    if (!model && state.form !== "chibi") return "";
    x = mapStageX(x);
    if (state.form === "chibi") {
      if (cachedHitMask && !hitMaskContains(x, y)) return "";
      const head = chibi.isHead(y);
      state.lastTapHit = head ? "头部" : "身体";
      const mood = state.lastMood === "sleep" ? "idle" : chibi.touch(x, y, held);
      return this.setMood(mood) ? mood : "";
    }
    let hits = [];
    try {
      hits = model.hitTest(x, y) || [];
    } catch (error) {
      console.warn("Live2D hit test failed", error);
    }
    const hit = ["饮料", "刘海", "右侧后发", "左侧后发", "蛋糕"].find(name => hits.includes(name));
    state.lastTapHit = hit || null;
    if (hit === "饮料") return this.setMood("idle") ? "idle" : "";
    if (hit === "刘海") {
      const mood = state.lastMood === "sunglasses" ? "idle" : "sunglasses";
      return this.setMood(mood) ? mood : "";
    }
    if (hit === "右侧后发") {
      const mood = state.lastMood === "cat" ? "idle" : "cat";
      return this.setMood(mood) ? mood : "";
    }
    if (hit === "左侧后发") return this.setMood("ignite") ? "ignite" : "";
    if (hit === "蛋糕") return this.setMood("happy") ? "happy" : "";

    if (cachedHitMask && cachedHitMaskBits) {
      if (!hitMaskContains(x, y)) return "";
    } else {
      let bounds;
      try {
        bounds = model.getBounds();
      } catch (error) {
        console.warn("Live2D bounds lookup failed", error);
        return "";
      }
      if (!bounds || x < bounds.x || x > bounds.x + bounds.width
        || y < bounds.y || y > bounds.y + bounds.height) return "";
    }
    const friendly = ["smile", "cute", "happy"];
    const choices = friendly.filter(mood => mood !== state.lastMood);
    const mood = choices[Math.floor(Math.random() * choices.length)];
    return this.setMood(mood) ? mood : "";
  },
  focus(x, y) {
    if (!model && state.form !== "chibi") return false;
    x = mapStageX(x);
    if (state.form !== "chibi") model.focus(x, y);
    state.lastFocus = { x, y };
    return true;
  },
  resetFocus() {
    model?.internalModel?.focusController?.focus(0, 0, true);
    state.lastFocus = null;
  },
  setLipSyncLevel(level) {
    const value = Number(level);
    mouthTarget = Number.isFinite(value) ? Math.max(0, Math.min(1, value)) : 0;
  },
  getHitMask(forceRefresh = false) {
    if (disposed || !state.ready) return null;
    if (cachedHitMask && !forceRefresh) return cachedHitMask;
    markHitMaskDirty();
    // The completed 2D frame is available between ticks without a WebGL render.
    if (canDrawChibiHitMask()) return sampleHitMaskFromCanvas();
    if (state.contextLost || typeof app?.render !== "function") {
      return cachedHitMask || sampleHitMaskFromCanvas();
    }
    if (!onPostRender) return sampleHitMaskFromCanvas();
    // Pixi emits postrender synchronously, while the WebGL drawing buffer is intact.
    hitMaskForceRefresh = Boolean(forceRefresh);
    try {
      app.render();
    } finally {
      hitMaskForceRefresh = false;
    }
    return cachedHitMask;
  },
  markHitMaskDirty,
};

async function start() {
  const response = await fetch("/api/live2d/config");
  if (!response.ok) throw new Error(`模型配置请求失败：${response.status}`);
  config = await response.json();
  if (!config.enabled) throw new Error("模型文件不完整");
  if (!window.Live2DCubismCore || !window.PIXI?.live2d?.Live2DModel) {
    throw new Error("本地 Cubism / Pixi 运行库未加载");
  }
  PIXI.live2d.config.sound = false;
  stageEl = document.querySelector("#stage");
  canvasEl = document.querySelector("canvas");
  if (canvasEl && typeof canvasEl.addEventListener === "function") {
    onContextLost = event => {
      event?.preventDefault?.();
      state.contextLost = true;
      app?.ticker?.stop?.();
      app?.stop?.();
      stopIdleTimer();
    };
    onContextRestored = () => {
      state.contextLost = false;
      markHitMaskDirty();
      if (!disposed && state.ready && !renderPaused) {
        app?.ticker?.start?.();
        app?.start?.();
        startIdleTimer();
        window.fireAgentLive2D.setMood(state.lastMood || "idle");
      }
    };
    canvasEl.addEventListener("webglcontextlost", onContextLost, false);
    canvasEl.addEventListener("webglcontextrestored", onContextRestored, false);
  }
  app = new PIXI.Application({
    view: canvasEl, resizeTo: stageEl,
    backgroundAlpha: 0, antialias: true, autoStart: true, preserveDrawingBuffer: true,
    resolution: currentDevicePixelRatio(), autoDensity: true,
  });
  installHitMaskPostRender();
  app.ticker.maxFPS = 30;
  // Drive model updates on app.ticker (autoUpdate: false) so PIXI.Ticker.shared cannot desync
  // or accumulate huge deltaTime spikes while paused/hidden.
  // The saved Q outfit can be interactive while Cubism and its costumes load.
  const saved = window.location?.hash?.match(/^#chibi\/(\w+)$/);
  if (saved) await preloadChibi();
  if (disposed) return;
  if (chibi) {
    state.form = "chibi";
    state.loadingLive2D = true;
    state.availableForms = ["chibi"];
    state.availableMoods = ["idle", ...window.CHIBI_ACTIONS];
    state.outfit = chibi.setOutfit(saved[1]) ? saved[1] : "default";
    chibi.root.visible = true;
  } else {
    await loadLive2D();
    if (disposed) return;
    if (!saved) {
      state.loadingChibi = true;
      preloadChibi().finally(() => { state.loadingChibi = false; });
    }
  }
  fit();
  applyMirror();
  resizeObserver = typeof ResizeObserver === "function" ? new ResizeObserver(fit) : null;
  resizeObserver?.observe?.(stageEl);
  watchDevicePixelRatio();
  app.ticker.add(() => {
    const rawDelta = Number(app?.ticker?.deltaMS);
    const dt = Number.isFinite(rawDelta) && rawDelta > 0 ? Math.min(rawDelta, 100) : 16.67;
    if (state.form === "chibi") {
      state.mouth += (mouthTarget - state.mouth) * (1 - Math.exp(-dt/77));
      if (state.mouth < LIP_SYNC_EPSILON) state.mouth = 0;
      const current = chibi.update(dt, state.lastFocus, state.mouth);
      if (!state.lowLoad && app.ticker.maxFPS !== chibi.refreshRate) app.ticker.maxFPS = chibi.refreshRate;
      if (current === "idle" && !PERSISTENT_MOODS.has(state.lastMood)) {
        if (state.task === state.lastMood) chibi.pose(state.task);
        else window.fireAgentLive2D.setMood("idle");
      }
      if (chibiStreamId > 0) pushChibiStreamFrame();
    } else {
      model?.update?.(dt);
    }
    state.frames += 1;
  });
  state.webgl = Boolean(app.renderer.gl);
  state.modelName = config.modelName;
  state.ready = true;
  markHitMaskDirty();
  window.fireAgentLive2D.setMood("idle");
  document.querySelector("#status").textContent = "";
  startIdleTimer();
  if (state.loadingLive2D) {
    try {
      await loadLive2D();
      if (disposed) return;
      fit();
      state.availableForms.unshift("live2d");
    } catch (error) {
      console.warn("Cubism preload failed", error);
    } finally {
      state.loadingLive2D = false;
    }
  }
}

async function loadLive2D() {
  const live = await PIXI.live2d.Live2DModel.from(config.modelUrl, { autoInteract: false, autoUpdate: false });
  if (disposed) return live.destroy?.();
  model = live;
  await Promise.all([preloadMenuAssets(), preloadOutfits()]);
  if (disposed) return;
  model.interactive = false;
  model.visible = state.form === "live2d";
  defaultEyeBlink = model.internalModel?.eyeBlink ?? null;
  app.stage.addChild(model);
  // Apply lip sync before Cubism updates its render data, without overriding expression mouth poses when silent.
  model.internalModel.on("beforeModelUpdate", () => {
    if (mouthTarget <= LIP_SYNC_EPSILON && state.mouth <= LIP_SYNC_EPSILON) {
      state.mouth = 0;
      return;
    }
    state.mouth += (mouthTarget - state.mouth) * 0.35;
    if (mouthTarget <= LIP_SYNC_EPSILON && state.mouth <= LIP_SYNC_EPSILON) {
      state.mouth = 0;
      return;
    }
    model.internalModel.coreModel.setParameterValueById("ParamMouthOpenY", state.mouth);
  });
}

async function preloadChibi() {
  if (!window.createChibi) return;
  try {
    const rig = await window.createChibi();
    if (disposed) return rig.dispose();
    // Live2D-first startup finishes fit() before the background rig is ready.
    // Attach and size it before exposing the form to the desktop menu.
    app.stage.addChild(rig.root);
    rig.fit(stageEl.clientWidth, stageEl.clientHeight);
    rig.setQuiet(state.quiet);
    chibi = rig;
    state.availableForms.push("chibi");
  } catch (error) {
    console.warn("Q版常服加载失败", error);
  }
}

async function preloadOutfits() {
  if (!window.createOutfit || config.modelDirectory !== "firefly") return;
  await Promise.all(Object.entries(window.fireflyOutfits).map(async ([name, fit]) => {
    const textures = [];
    try {
      textures.push(await PIXI.Texture.fromURL(`/${name}.png`));
      fit = window.resolveOutfit?.(textures[0], fit, name) ?? fit;
      if (fit.headTexture && !disposed) {
        try {
          textures.push(await PIXI.Texture.fromURL(fit.headTexture));
        } catch {
          fit = {...fit, missingHead: true};
        }
      }
      if (disposed) {
        for (const texture of textures) texture.destroy(true);
        return;
      }
      outfits.set(name, window.createOutfit(model, textures, fit, name));
      state.availableSkins.push(name);
    } catch (error) {
      for (const texture of textures) texture.destroy(true);
      console.warn(`服装 ${name} 加载失败`, error);
    }
  }));
}

document.addEventListener?.("visibilitychange", () => {
  if (document.hidden) {
    app?.ticker?.stop?.();
    app?.stop?.();
    stopIdleTimer();
  } else if (!disposed && state.ready && !renderPaused && !state.contextLost) {
    app?.ticker?.start?.();
    app?.start?.();
    startIdleTimer();
  }
});
window.addEventListener?.("pagehide", () => window.fireAgentLive2D.dispose());
window.addEventListener?.("beforeunload", () => window.fireAgentLive2D.dispose());
start().catch(err => {
  window.fireAgentLive2D.dispose();
  fail(err);
});
