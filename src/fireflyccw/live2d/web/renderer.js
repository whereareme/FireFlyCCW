"use strict";

const state = window.fireAgentLive2DState = {
  ready: false, error: "", frames: 0, lastMood: "idle", expressionApplied: false,
  mouth: 0, lastFocus: null, lastTapHit: null, availableMoods: [], webgl: false,
  mirrored: false, contextLost: false, paused: false,
  skin: "classic", availableSkins: ["classic"],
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
let model, config, app, resetTimer, idleTimer, resizeObserver, disposed = false, mouthTarget = 0;
let defaultEyeBlink = null, activeExpression = null, moodSeq = 0, renderPaused = false, mirrored = false;
let canvasEl = null, onContextLost = null, onContextRestored = null;
const outfits = new Map();
const PERSISTENT_MOODS = new Set(["idle", "thinking", "sunglasses"]);
const FULL_MOTION_MOODS = new Set(["ignite", "smile", "watch", "cute"]);
const CLOSED_EYE_MOODS = new Set(["sad", "angry", "disdain", "cry", "sweat"]);
const LIP_SYNC_EPSILON = 0.001;
const MAX_ACTION_DURATION_MS = 12000;
const FALLBACK_DURATIONS = { ignite: 3500, smile: 11000, watch: 12000, cute: 11000 };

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
    if (state.lastMood === "idle") {
      const actions = ["smile", "watch", "cute"];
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

function fit() {
  if (!model) return;
  const stage = document.querySelector("#stage");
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
    if (canvasEl && typeof canvasEl.removeEventListener === "function") {
      if (onContextLost) canvasEl.removeEventListener("webglcontextlost", onContextLost);
      if (onContextRestored) canvasEl.removeEventListener("webglcontextrestored", onContextRestored);
    }
    canvasEl = onContextLost = onContextRestored = null;
    app?.ticker?.stop?.();
    app?.stop?.();
    if (model?.internalModel && defaultEyeBlink !== null) {
      model.internalModel.eyeBlink = defaultEyeBlink;
    }
    outfits.get(state.skin)?.enable(false);
    for (const outfit of outfits.values()) outfit.dispose();
    outfits.clear();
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
  setLowLoad(enabled, gameFps = 10) {
    if (!app?.ticker || disposed) return;
    app.ticker.maxFPS = enabled ? gameFps : 30;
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
    if (!model || !moods[name] || disposed) return false;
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
    state.lastMood = name;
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
  setSkin(name) {
    if (disposed || !state.ready || (name !== "classic" && !outfits.has(name))) return false;
    if (name !== state.skin) {
      outfits.get(state.skin)?.enable(false);
      outfits.get(name)?.enable(true);
      state.skin = name;
      if (renderPaused && !state.contextLost) app.render();
    }
    return true;
  },
  setMirrored(enabled) {
    mirrored = Boolean(enabled);
    state.mirrored = mirrored;
    applyMirror();
    return mirrored;
  },
  tap(x, y) {
    if (!model) return "";
    x = mapStageX(x);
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

    let bounds;
    try {
      bounds = model.getBounds();
    } catch (error) {
      console.warn("Live2D bounds lookup failed", error);
      return "";
    }
    if (!bounds || x < bounds.x || x > bounds.x + bounds.width
      || y < bounds.y || y > bounds.y + bounds.height) return "";
    const friendly = ["smile", "cute", "happy"];
    const choices = friendly.filter(mood => mood !== state.lastMood);
    const mood = choices[Math.floor(Math.random() * choices.length)];
    return this.setMood(mood) ? mood : "";
  },
  focus(x, y) {
    if (!model) return false;
    x = mapStageX(x);
    model.focus(x, y);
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
  const stage = document.querySelector("#stage");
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
    view: canvasEl, resizeTo: stage,
    backgroundAlpha: 0, antialias: true, autoStart: true,
  });
  app.ticker.maxFPS = 30;
  // Drive model updates on app.ticker (autoUpdate: false) so PIXI.Ticker.shared cannot desync
  // or accumulate huge deltaTime spikes while paused/hidden.
  model = await PIXI.live2d.Live2DModel.from(config.modelUrl, { autoInteract: false, autoUpdate: false });
  await Promise.all([preloadMenuAssets(), preloadOutfits()]);
  if (disposed) return;
  model.interactive = false;
  defaultEyeBlink = model?.internalModel?.eyeBlink ?? null;
  app.stage.addChild(model);
  fit();
  applyMirror();
  resizeObserver = typeof ResizeObserver === "function" ? new ResizeObserver(fit) : null;
  resizeObserver?.observe?.(stage);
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
  app.ticker.add(() => {
    const rawDelta = Number(app?.ticker?.deltaMS);
    const dt = Number.isFinite(rawDelta) && rawDelta > 0 ? Math.min(rawDelta, 100) : 16.67;
    model?.update?.(dt);
    state.frames += 1;
  });
  state.webgl = Boolean(app.renderer.gl);
  state.modelName = config.modelName;
  state.ready = true;
  window.fireAgentLive2D.setMood("idle");
  document.querySelector("#status").textContent = "";
  startIdleTimer();
}

async function preloadOutfits() {
  if (!window.createOutfit || config.modelDirectory !== "firefly") return;
  await Promise.all(Object.entries(window.fireflyOutfits).map(async ([name, fit]) => {
    const textures = [];
    try {
      textures.push(await PIXI.Texture.fromURL(`/${name}.png`));
      if (fit.headTexture && !disposed) textures.push(await PIXI.Texture.fromURL(fit.headTexture));
      if (disposed) {
        for (const texture of textures) texture.destroy(true);
        return;
      }
      outfits.set(name, window.createOutfit(model, textures, fit));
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
