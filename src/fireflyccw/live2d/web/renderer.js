"use strict";

const state = window.fireAgentLive2DState = {
  ready: false, error: "", frames: 0, lastMood: "idle", expressionApplied: false,
  mouth: 0, lastFocus: null, lastTapHit: null, availableMoods: [], webgl: false,
  mirrored: false,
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
const PERSISTENT_MOODS = new Set(["idle", "thinking", "cat", "sunglasses"]);
const FULL_MOTION_MOODS = new Set(["ignite", "smile", "watch", "cute"]);
const CLOSED_EYE_MOODS = new Set(["sad", "angry", "disdain", "cry", "sweat"]);
const LIP_SYNC_EPSILON = 0.001;
const MAX_ACTION_DURATION_MS = 12000;
const FALLBACK_DURATIONS = { ignite: 3500, smile: 11000, watch: 12000, cute: 11000 };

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
    app?.ticker?.stop?.();
    app?.stop?.();
    if (model?.internalModel && defaultEyeBlink !== null) {
      model.internalModel.eyeBlink = defaultEyeBlink;
    }
    model?.destroy?.();
    app?.destroy?.();
    resetTimer = idleTimer = resizeObserver = model = app = config = null;
    defaultEyeBlink = activeExpression = null;
    renderPaused = false;
    mouthTarget = 0;
    state.mouth = 0;
    state.ready = false;
  },
  setPaused(paused) {
    const next = Boolean(paused);
    if (renderPaused === next) return renderPaused;
    renderPaused = next;
    if (renderPaused) {
      app?.ticker?.stop?.();
      app?.stop?.();
      stopIdleTimer();
    } else if (!disposed && state.ready && !document.hidden) {
      app?.ticker?.start?.();
      app?.start?.();
      startIdleTimer();
    }
    return renderPaused;
  },
  setMood(name) {
    if (!model || !moods[name]) return false;
    clearTimeout(resetTimer);
    const seq = ++moodSeq;
    if (!disposed && state.ready && !renderPaused && !document.hidden
      && app?.ticker && app.ticker.started === false) {
      app.ticker.start?.();
      app.start?.();
    }
    state.lastMood = name;
    const [expression, group, motion] = moods[name];
    const alreadyActive = activeExpression === expression;
    state.expressionApplied = alreadyActive;
    const motionManager = model.internalModel?.motionManager;
    motionManager?.stopAllMotions?.();
    motionManager?.state?.reset?.();
    const index = (config.motionGroups[group] || []).indexOf(motion);
    const motionKey = `${group}:${motion}`;
    const hasMotion = index >= 0 && Boolean(config.motionDurations?.[motionKey] || config.motionSounds?.[motionKey]);
    if (model.internalModel && defaultEyeBlink !== null) {
      model.internalModel.eyeBlink = CLOSED_EYE_MOODS.has(name) ? null : defaultEyeBlink;
    }
    if (name === "idle") {
      this.resetFocus();
      model.internalModel?.coreModel?.setParameterValueById?.("ParamEyeBallX", 0);
      model.internalModel?.coreModel?.setParameterValueById?.("ParamEyeBallY", 0);
    }
    if (!hasMotion) resetCoreParametersToDefault();
    const exprResult = model.expression(expression);
    if (exprResult && typeof exprResult.then === "function") {
      exprResult.then(result => {
        if (disposed || seq !== moodSeq) return;
        if (result !== false) activeExpression = expression;
        if (result === false && alreadyActive) {
          motionManager?.expressionManager?.restoreExpression?.();
          state.expressionApplied = true;
        } else {
          state.expressionApplied = result !== false || alreadyActive;
        }
      }).catch(fail);
    } else {
      if (exprResult !== false) activeExpression = expression;
      if (exprResult === false && alreadyActive) {
        motionManager?.expressionManager?.restoreExpression?.();
        state.expressionApplied = true;
      } else {
        state.expressionApplied = exprResult !== false || alreadyActive;
      }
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
  app = new PIXI.Application({
    view: document.querySelector("canvas"), resizeTo: stage,
    backgroundAlpha: 0, antialias: true, autoStart: true,
  });
  app.ticker.maxFPS = 30;
  model = await PIXI.live2d.Live2DModel.from(config.modelUrl, { autoInteract: false });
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
  app.ticker.add(() => { state.frames += 1; });
  state.webgl = Boolean(app.renderer.gl);
  state.modelName = config.modelName;
  state.ready = true;
  window.fireAgentLive2D.setMood("idle");
  document.querySelector("#status").textContent = "";
  startIdleTimer();
}

document.addEventListener?.("visibilitychange", () => {
  if (document.hidden) {
    app?.ticker?.stop?.();
    app?.stop?.();
    stopIdleTimer();
  } else if (!disposed && state.ready && !renderPaused) {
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
