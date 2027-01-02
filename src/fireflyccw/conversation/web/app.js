"use strict";
const $ = id => document.getElementById(id);
const FIREFLY_THEME_META = {
  classic: {title: "筑梦萤火", tag: "经典常服", desc: "匹诺康尼星夜与青金萤火微光", avatar: "assets/firefly_avatar.png", banner: "assets/themes/classic_card.webp", brandSubtitle: "筑梦萤火", idleMessage: "微光常在", atmosphere: "「会找到的，属于我的梦…」", defaultBg: {dark: "#0b0f17", light: "#f9f7f2"}, defaultPalette: {dark: {accent: "#5ce5c2", code: "#f0b27a"}, light: {accent: "#148468", code: "#b84a27"}}, stickerCategory: "stickers"},
  spring: {title: "春日手信", tag: "学院制服", desc: "樱风明信片、薄荷丝带与学院格纹", avatar: "assets/themes/spring_avatar.png", banner: "assets/themes/spring_card.webp", brandSubtitle: "春日手信", idleMessage: "樱风寄信", atmosphere: "「把春天的风，折进这封寄给你的信里。」", defaultBg: {dark: "#12151b", light: "#f6faf4"}, defaultPalette: {dark: {accent: "#f2a2bc", code: "#7ce4ca"}, light: {accent: "#c8557c", code: "#1b8a6f"}}, stickerCategory: "stickers_jk"},
  afterflare: {title: "流萤·末光", tag: "星砂虹翼", desc: "虹彩蝶翼、时光沙漏与极光星穹", avatar: "assets/themes/afterflare_avatar.png", banner: "assets/themes/afterflare_card.webp", brandSubtitle: "流萤·末光", idleMessage: "星砂长明", atmosphere: "「纵使时光流尽，这一刻的微光也会为你停留。」", defaultBg: {dark: "#080d1a", light: "#f2f7fc"}, defaultPalette: {dark: {accent: "#6ee7f8", code: "#f6d27a"}, light: {accent: "#1977b8", code: "#b57d1f"}}, stickerCategory: "stickers_moguang"},
  sam: {title: "萨姆", tag: "焦土铁骑", desc: "格拉默白钛装甲、焦土翠焰与战术 HUD", avatar: "assets/themes/sam_avatar.png", banner: "assets/themes/sam_card.webp", brandSubtitle: "焦土铁骑", idleMessage: "铁骑待命", atmosphere: "「执行焦土作战——我将，点燃星海。」", defaultBg: {dark: "#090b0f", light: "#f1f4f8"}, defaultPalette: {dark: {accent: "#48f5b8", code: "#ff9c4a"}, light: {accent: "#0c8c69", code: "#c95b16"}}, stickerCategory: "stickers_sam"},
};
function normalizeFireflyTheme(value) { return Object.prototype.hasOwnProperty.call(FIREFLY_THEME_META, value) ? value : "classic"; }
function currentFireflyTheme() { return normalizeFireflyTheme(document.documentElement.dataset.fireflyTheme || preferencesState?.firefly_theme); }
function currentFireflyMeta() { return FIREFLY_THEME_META[currentFireflyTheme()]; }
function applyFireflyTheme(themeId) {
  const normalized = normalizeFireflyTheme(themeId);
  const meta = FIREFLY_THEME_META[normalized];
  document.documentElement.dataset.fireflyTheme = normalized;
  document.querySelectorAll(".welcome-avatar, #messages .message-avatar").forEach(img => { img.src = meta.avatar; });
  if ($("brand-subtitle")) $("brand-subtitle").textContent = meta.brandSubtitle;
  document.querySelectorAll("[data-theme-choice]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.themeChoice === normalized)));
  if (state) {
    updateCompanionPresence(state);
  } else if ((document.body.dataset.appMode || "chat") === "chat") {
    if ($("welcome-atmosphere")) $("welcome-atmosphere").textContent = meta.atmosphere;
    if ($("companion-message")) $("companion-message").textContent = meta.idleMessage;
  }
  window.dispatchEvent(new CustomEvent("firefly:theme-changed", {detail: {fireflyTheme: normalized}}));
  return normalized;
}
const isProjectMode = mode => window.FireflyCode?.isProjectMode ? window.FireflyCode.isProjectMode(mode) : (mode === "code");
const parseBridgePayload = (raw, fallback = null) => window.FireflyBridgeUtils
  ? window.FireflyBridgeUtils.parseBridgeJson(raw, fallback)
  : (() => {
    if (raw == null || raw === "") return fallback;
    if (typeof raw === "object") return raw;
    if (typeof raw !== "string") return fallback;
    try { const parsed = JSON.parse(raw); return parsed === undefined ? fallback : parsed; }
    catch (_) { return fallback; }
  })();
let bridge, settingsBridge, state, previousKey, previousCount = -1;
const submitted = new Map();
let lastTypingAt = -Infinity;

function getActiveRuns(s) {
  if (Array.isArray(s?.active_runs)) return s.active_runs;
  if (!s?.busy) return [];
  const item = s.conversations?.find(item => item.id === s.busy);
  return [{
    conversation_id: s.busy, mode: item?.mode || s.mode, title: item?.title || "",
    compacting: Boolean(s.compacting),
    has_pending_approval: Boolean(s.pending_approval?.conversation_id === s.busy
      || s.pending_approval_elsewhere?.conversation_id === s.busy),
  }];
}
function isSessionBusy(s, id) {
  return Boolean(id && (s?.busy_ids?.includes?.(id)
    || getActiveRuns(s).some(run => run?.conversation_id === id)
    || s?.busy === id));
}
function isCurrentBusy(s) {
  return typeof s?.current_busy === "boolean"
    ? s.current_busy
    : Boolean(s?.active && isSessionBusy(s, s.active));
}
function isCurrentCompacting(s) {
  if (Array.isArray(s?.active_runs)) {
    return Boolean(s.active_runs.find(run => run?.conversation_id === s.active)?.compacting);
  }
  return Boolean(s?.compacting && (!s?.busy || s.busy === s.active));
}
function canSendInCurrent(s) {
  if (!s || isCurrentCompacting(s) || s.current_cancelling) return false;
  if (s.mode === "chat") return true;
  return (!isCurrentBusy(s) || s.current_accepts_followups) && !s.project_busy_by;
}
function splitChatBubbles(text, mode, streaming = false) {
  if (mode !== "chat" || !text.includes("[[")) return [text];
  const parts = [];
  let fence = "", start = 0;
  // Match the same fence widths and indentation as markdown.js, including firefly-ui.
  const tokens = /(?:^|(?<=\[\[msg\]\])) {0,3}(`{3,}|~{3,})|\[\[msg\]\]/gm;
  for (const match of text.matchAll(tokens)) {
    const marker = match[1];
    if (marker) {
      if (!fence) {
        fence = marker;
      } else if (marker.startsWith(fence) && /[\r\n]/.test(text[match.index - 1])) {
        const rest = text.slice(match.index + match[0].length);
        if (/^[ \t]*(?:[\r\n]|\[\[msg\]\]|$)/.test(rest)) fence = "";
      }
    } else if (!fence) {
      const part = text.slice(start, match.index).trim();
      if (part) parts.push(part);
      start = match.index + match[0].length;
    }
  }
  if (!fence) text = text.replace(/\[\[(?:m|ms|msg|msg\])?$/, "");
  const tail = text.slice(start).trim();
  // A trailing separator reserves the next bubble only while streaming.
  if (tail || (streaming && parts.length)) parts.push(tail);
  return parts.length > 1 ? parts : (start > 0 ? [parts[0] ?? ""] : [text]);
}

function invokeBridge(method, args, callback) {
  if (typeof method !== "function") return false;
  let settled = false;
  const done = raw => {
    if (settled) return;
    settled = true;
    callback(parseBridgePayload(raw, {ok: false, error: "操作失败。"}));
  };
  try {
    const result = method(...args, done);
    if (result?.then) result.then(done, () => done({ok: false, error: "操作失败。"}));
    else if (result && typeof result === "object") done(result);
    else if (typeof result === "string") done(result);
  } catch (_) {
    done({ok: false, error: "操作失败。"});
  }
  return true;
}
function revealNotice(message) {
  const notice = $("notice") || $("preferences-status");
  if (!notice) return;
  notice.textContent = message || "";
  notice.dataset.tone = "error";
  if (message) window.setTimeout(() => {
    if (notice.textContent === message) notice.textContent = "";
  }, 3600);
}
window.fireflyRevealFile = payload => new Promise(resolve => {
  if (!bridge?.revealInFileManager) {
    revealNotice("当前环境不支持在文件管理器中打开。");
    resolve({ok: false, error: "当前环境不支持在文件管理器中打开。"});
    return;
  }
  invokeBridge(bridge.revealInFileManager.bind(bridge), [JSON.stringify(payload || {})], result => {
    if (!result?.ok) revealNotice(result?.error || "无法在文件管理器中打开。");
    resolve(result || {ok: false, error: "操作失败。"});
  });
});
window.fireflyContextMenu = (() => {
  let menu = null;
  const close = () => {
    if (!menu) return;
    menu.hidden = true;
    menu.replaceChildren();
  };
  const ensure = () => {
    if (menu) return menu;
    menu = document.createElement("div");
    menu.className = "firefly-context-menu";
    menu.hidden = true;
    menu.setAttribute("role", "menu");
    document.body.append(menu);
    return menu;
  };
  const open = (x, y, items = []) => {
    const target = ensure();
    const host = document.querySelector("dialog[open]") || document.body;
    if (target.parentNode !== host) host.append(target);
    target.replaceChildren();
    for (const item of items) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "firefly-context-menu-item";
      button.setAttribute("role", "menuitem");
      if (item.icon) button.append(item.icon);
      button.append(document.createTextNode(item.label || ""));
      button.onclick = event => {
        event.stopPropagation();
        close();
        item.action?.();
      };
      target.append(button);
    }
    if (!items.length) return;
    target.hidden = false;
    target.style.left = `${Math.max(8, x)}px`;
    target.style.top = `${Math.max(8, y)}px`;
    const rect = target.getBoundingClientRect();
    target.style.left = `${Math.max(8, Math.min(x, window.innerWidth - rect.width - 8))}px`;
    target.style.top = `${Math.max(8, Math.min(y, window.innerHeight - rect.height - 8))}px`;
    target.querySelector("button")?.focus();
  };
  const menuIcon = drawing => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", drawing);
    svg.append(path);
    return svg;
  };
  document.addEventListener("click", event => {
    if (!menu?.contains(event.target)) close();
  });
  document.addEventListener("keydown", event => { if (event.key === "Escape") close(); });
  window.addEventListener("blur", close);
  window.addEventListener("scroll", close, true);
  return {
    open,
    close,
    revealItem: payload => ({
      label: "在文件管理器中打开",
      icon: menuIcon("M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"),
      action: () => window.fireflyRevealFile(payload),
    }),
    browserItem: url => ({
      label: "在外部浏览器打开",
      icon: menuIcon("M13 4h7v7m0-7-10 10m0-9H4v15h15v-6"),
      action: () => invokeBridge(bridge.openInSystemBrowser.bind(bridge), [url], result => {
        if (!result?.ok) revealNotice(result?.error || "无法在外部浏览器打开链接。");
      }),
    }),
  };
})();
let settingsState, settingsBusy = false;
let settingsOperation = null;
const searchClearKeys = {keenable: false, tavily: false};
const literatureClearKeys = {openalex: false, s2: false, easyscholar: false};
const literatureProviders = {openalex: "openalex", s2: "semantic_scholar", easyscholar: "easyscholar"};
const searchQuotaState = {
  keenable: {status: "idle"},
  tavily: {status: "idle"},
};
let preferencesBridge, preferencesState = {start_mode: "chat", send_key: "enter", followup_mode: "steer"};
let liveWatchWindows = [];
let updateManifest = null;
let updateReleaseUrl = "";
let updateCheckResult = null;
let updateCheckMode = "manual";
let updateAutoChecked = false;
let updateInstalling = false;
let appliedPreferencesSnapshot = "";
let settingsModels = [], catalogPurpose = null, editingApi = "", cacheTime = null;
let selectionChange = null;
let settingsModelMode = "chat";
const apiDrafts = new Map();
const drafts = new Map();
const expandedThinking = new Set();
const expandedLiveThinking = new Set();
let liveView = null;
let liveTimer = null;
let pendingStreamUpdate = null;
let streamRenderFrame = null;
const renderedMessages = new Map();
const FIGURE_CACHE_MAX = 24;
const figureCache = new Map();
function trimFigureCache(limit = FIGURE_CACHE_MAX) {
  while (figureCache.size > limit) {
    const oldest = figureCache.keys().next().value;
    if (oldest === undefined) break;
    figureCache.delete(oldest);
  }
}
function touchFigureCache(id, value) {
  if (figureCache.has(id)) figureCache.delete(id);
  figureCache.set(id, value);
  trimFigureCache();
}
window.fireflyHydrateFigures = container => {
  if (!bridge?.getFigure) return;
  for (const img of container.querySelectorAll(".md-figure-img[data-figure-id]")) {
    const id = img.dataset.figureId;
    if (!/^[0-9a-f]{32}\.png$/.test(id)) continue;
    const apply = url => {
      if (url && img.getAttribute("src") !== url) img.src = url;
    };
    if (!figureCache.has(id)) {
      let resolvePending;
      const pending = new Promise(resolve => { resolvePending = resolve; });
      touchFigureCache(id, pending);
      bridge.getFigure(id, raw => {
        // A cleared/replaced entry must not be repopulated by an older request.
        if (figureCache.get(id) !== pending) { resolvePending(""); return; }
        let url = "";
        const value = parseBridgePayload(raw);
        if (value?.ok && /^data:image\/png;base64,[A-Za-z0-9+/]+=*$/.test(value.data_url)) url = value.data_url;
        touchFigureCache(id, url);
        resolvePending(url);
      });
    } else {
      touchFigureCache(id, figureCache.get(id));
    }
    const cached = figureCache.get(id);
    if (typeof cached === "string") apply(cached);
    else cached.then(apply);
  }
};
window.fireflyCopyText = text => new Promise(resolve => {
  if (!bridge?.copyText) { resolve(false); return; }
  try {
    bridge.copyText(String(text ?? ""), ok => resolve(Boolean(ok)));
  } catch (_) {
    resolve(false);
  }
});

let activeFigureId = "";
let activeAttachmentId = "";
let lightboxRequest = 0;
function openFigure(img) {
  const isFigure = Boolean(img?.matches(".md-figure-img"));
  const isAttachment = Boolean(img?.matches(".attachment-preview"));
  if (!isFigure && !isAttachment) return;
  const src = img.getAttribute("src") || "";
  if (!src.startsWith("data:image/")) return;
  const dialog = $("figure-lightbox");
  const preview = dialog.querySelector("img");
  const seq = ++lightboxRequest;
  activeFigureId = isFigure ? (img.dataset.figureId || "") : "";
  activeAttachmentId = isAttachment ? (img.dataset.attachmentId || "") : "";
  preview.src = img.src;
  preview.alt = img.alt;
  dialog.querySelector("figcaption").textContent = img.alt;
  if ($("figure-lightbox-status")) $("figure-lightbox-status").textContent = "";
  if ($("figure-lightbox-save")) $("figure-lightbox-save").hidden = !activeFigureId && !activeAttachmentId;
  if (!dialog.open) dialog.showModal();
  if (activeAttachmentId && bridge?.getAttachmentImage) {
    bridge.getAttachmentImage(activeAttachmentId, raw => {
      if (seq !== lightboxRequest || !dialog.open) return;
      const res = parseBridgePayload(raw);
      if (res?.ok && typeof res.data_url === "string" && res.data_url.startsWith("data:image/")) {
        preview.src = res.data_url;
      }
    });
  }
}
document.addEventListener("click", event => {
  if (event.defaultPrevented || event.button !== 0) return;
  const link = event.target?.closest?.("a[href]");
  if (!link || link.hasAttribute("download") || !/^https?:\/\//i.test(link.href)) return;
  if (typeof bridge?.openExternalUrl !== "function") return;
  event.preventDefault();
  invokeBridge(bridge.openExternalUrl.bind(bridge), [link.href], result => {
    if (result?.ok === false) revealNotice(result.error || result.message || "无法在本地浏览器中打开链接。");
  });
});
document.addEventListener("click", event => openFigure(event.target));
document.addEventListener("keydown", event => {
  if ((event.key === "Enter" || event.key === " ") && event.target.matches(".md-figure-img, .attachment-preview")) {
    event.preventDefault();
    openFigure(event.target);
  }
});
$("figure-lightbox").addEventListener("close", () => {
  const preview = $("figure-lightbox-image");
  if (preview) preview.removeAttribute("src");
  activeFigureId = activeAttachmentId = "";
});
$("figure-lightbox-close").onclick = () => $("figure-lightbox").close();
if ($("figure-lightbox-save")) {
  $("figure-lightbox-save").onclick = () => {
    const showStatus = raw => {
      const res = parseBridgePayload(raw);
      if (res?.message && $("figure-lightbox-status")) $("figure-lightbox-status").textContent = res.message;
    };
    if (activeFigureId && bridge?.saveFigure) {
      bridge.saveFigure(activeFigureId, showStatus);
    } else if (activeAttachmentId && bridge?.saveAttachmentImage) {
      bridge.saveAttachmentImage(activeAttachmentId, showStatus);
    }
  };
}
$("figure-lightbox").addEventListener("click", event => {
  const dialog = event.currentTarget;
  const rect = dialog.getBoundingClientRect();
  if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right ||
      event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close();
});
let contextRevealToken = 0;
document.addEventListener("contextmenu", () => {
  ++contextRevealToken;
  window.fireflyContextMenu?.close();
}, true);
document.addEventListener("contextmenu", event => {
  if (event.defaultPrevented) return;
  const target = event.target;
  const link = target.closest?.("a.md-link[href]:not([download])");
  if (link && /^https?:\/\//i.test(link.href) && typeof bridge?.openInSystemBrowser === "function") {
    event.preventDefault();
    window.fireflyContextMenu.open(event.clientX, event.clientY, [window.fireflyContextMenu.browserItem(link.href)]);
    return;
  }
  const figure = target.closest?.(".md-figure-img") || target.closest?.(".md-figure")?.querySelector?.(".md-figure-img");
  const lightboxImage = target.closest?.(".figure-lightbox img");
  const attachment = target.closest?.(".attachment-card");
  const payload = figure?.dataset.figureId
    ? {kind: "figure", figure_id: figure.dataset.figureId || "", conversation_id: state?.active || ""}
    : lightboxImage && activeFigureId
      ? {kind: "figure", figure_id: activeFigureId, conversation_id: state?.active || ""}
      : lightboxImage && activeAttachmentId
        ? {kind: "attachment", attachment_id: activeAttachmentId, conversation_id: state?.active || ""}
      : attachment && attachment.dataset.attachmentId
        ? {kind: "attachment", attachment_id: attachment.dataset.attachmentId, conversation_id: state?.active || ""}
        : null;
  if (!payload) return;
  event.preventDefault();
  window.fireflyContextMenu?.open(event.clientX, event.clientY, [
    window.fireflyContextMenu.revealItem(payload),
  ]);
});
const messagesRoot = $("messages");
messagesRoot?.addEventListener("contextmenu", event => {
  if (event.defaultPrevented) return;
  const code = event.target.closest?.(".message.assistant .md-inline-code");
  if (!code || code.closest("a[href]") || code.classList.contains("md-inline-code-diff")) return;
  const rawText = code.textContent.trim();
  if (!rawText) return;
  event.preventDefault();
  const token = contextRevealToken;
  const payload = {kind: "auto", path: rawText, conversation_id: state?.active || ""};
  if (!bridge?.canRevealFile) return;
  invokeBridge(bridge.canRevealFile.bind(bridge), [JSON.stringify(payload)], result => {
    if (token !== contextRevealToken || !result?.ok) return;
    window.fireflyContextMenu?.open(event.clientX, event.clientY, [
      window.fireflyContextMenu.revealItem(payload),
    ]);
  });
});
let compactingView = null;

function thinkingSummary(value, live = false) {
  const trace = value?.trace && typeof value.trace === "object" ? value.trace : value;
  const steps = Array.isArray(value?.steps) ? value.steps : Array.isArray(trace?.steps) ? trace.steps : [];
  const parts = ["思考过程"];
  if (live) {
    const running = steps.find(step => step.status === "running");
    parts.push(running ? `正在调用：${running.label}` : value.content ? "正在回复…" : "正在思考…");
  }
  if (steps.length) parts.push(`${steps.length} 步`);
  parts.push(`${((value.duration_ms || 0) / 1000).toFixed(1)} 秒`);
  return parts.join(" · ");
}
function hasThinkingTrace(value) {
  const trace = value?.trace && typeof value.trace === "object" ? value.trace : value;
  return Boolean(value?.reasoning || value?.steps?.length || trace?.steps?.length || trace?.todos?.length);
}
function timeGreeting(hour = new Date().getHours()) {
  if (hour < 6) return "深夜也别忘了给自己留一点温柔。";
  if (hour < 9) return "早安，今天也慢慢来就好。";
  if (hour < 12) return "上午好，灵感正在悄悄靠近。";
  if (hour < 18) return "午后好，和我一起把思绪理清吧。";
  if (hour < 22) return "晚上好，今天辛苦了，我在这里。";
  return "夜深了，先让心绪安静下来吧。";
}
function updateCompanionPresence(next) {
  const card = $("companion-card");
  const badge = $("companion-badge");
  const message = $("companion-message");
  if (!card || !badge || !message || !next) return;
  const writing = next.mode === "writing";
  const code = next.mode === "code";
  const novel = writing && next.writing_track === "novel";
  const workspace = next.workspace;
  const projectName = workspace?.custom ? workspace.name :
    next.projects?.find(item => item.id === next.active_project)?.name;
  const codeHint = {
    plan: "描述目标和约束，先梳理实现路径与验证步骤。此模式只读。",
    debug: "粘贴报错或引用终端输出，说明如何复现问题。",
    review: "引用 Git 差异或指定文件，检查潜在缺陷和遗漏。此模式只读。",
  }[next.code_mode];
  const projectHint = workspace?.custom && !workspace.exists ? "项目文件夹不可用，请重新绑定本地目录。" :
    code ? codeHint || (workspace ? "输入 @ 引用文件，或在文件面板中编辑源码、选段提问。" : window.FireflyCode.copy.subtitle) :
    novel ? "从人物和场景开始，推演大纲、续写章节，或选一段文字润色。" :
    workspace ? "在文件面板中编辑文稿、引用选段，或导入论文开始阅读。" :
    "从主题和材料开始，搭建提纲、打磨论证，或切换到小说写作。";
  const runs = getActiveRuns(next);
  const busy = isCurrentBusy(next) || runs.length > 0 || Boolean(next.busy_ids?.length);
  const compacting = isCurrentCompacting(next) || Boolean(next.compacting);
  card.classList.toggle("has-background-runs", runs.some(run => run.conversation_id !== next.active)
    || Boolean(next.busy_ids?.some(id => id !== next.active)));
  card.dataset.state = compacting ? "compacting" : busy ? "busy" : code ? "code" : writing ? "writing" : "idle";
  const texts = [
    [badge, code ? "伴码中" : writing ? "伴写中" : "陪伴中"],
    [message, compacting ? "整理记忆…" :
      busy ? (code ? "推演代码中…" : writing ? "梳理文稿…" : "认真思索…") : code ? "星光伴码" : writing ? "暖灯候你" : currentFireflyMeta().idleMessage],
    [$("greeting"), code ? window.FireflyCode.copy.greeting : novel ? "故事从哪里继续？" : writing ? "把想法，写成下一段。" : timeGreeting()],
    [$("subtitle"), code || writing ? projectHint : "从一个念头开始，流萤在这里。"],
    [$("welcome-atmosphere"), code || writing ? (projectName ? `当前项目 · ${projectName}` : "可直接开始，也可以选择本地项目") : currentFireflyMeta().atmosphere],
  ];
  for (const [element, text] of texts) {
    if (element.textContent !== text) element.textContent = text;
  }
}
let companionClock = null;
function syncCompanionClock() {
  clearTimeout(companionClock);
  companionClock = null;
  document.body.classList.toggle("page-hidden", document.hidden);
  if (document.hidden) {
    trimFigureCache(8);
    return;
  }
  updateCompanionPresence(state);
  const now = new Date();
  const nextHour = new Date(now);
  nextHour.setHours(now.getHours() + 1, 0, 0, 0);
  companionClock = setTimeout(syncCompanionClock, nextHour - now);
}
document.addEventListener("visibilitychange", syncCompanionClock);
syncCompanionClock();
applyFireflyTheme(document.documentElement.dataset.fireflyTheme || "classic");
function assistantLabel(mode) {
  const project = isProjectMode(mode);
  const label = document.createElement("div");
  label.className = "message-label";
  const avatar = document.createElement(project ? "span" : "img");
  if (project) {
    avatar.className = "message-avatar-emblem";
    avatar.setAttribute("aria-hidden", "true");
    avatar.append(document.querySelector(mode === "code" ? ".welcome-code-emblem svg" : ".welcome-emblem svg").cloneNode(true));
  } else {
    avatar.className = "message-avatar";
    avatar.src = currentFireflyMeta().avatar;
    avatar.alt = "";
    avatar.draggable = false;
  }
  label.append(avatar);
  const name = document.createElement("span");
  name.className = "message-author-name";
  name.textContent = mode === "code" ? "编程助手" : "流萤";
  label.append(name);
  if (project) {
    const badge = document.createElement("span");
    badge.className = "message-mode-badge";
    badge.textContent = mode === "code" ? "编程" : "写作陪伴";
    label.append(badge);
  }
  return label;
}
const reviewCardExpanded = new Map();
function reviewCard(review, conversationId = "") {
  if (!review?.files?.length) return null;
  const card = document.createElement("section");
  card.className = "inline-review-card";
  const reviewKey = review.run_id || review.id || `${conversationId}:${review.files[0]?.path || ""}`;
  const bar = document.createElement("div");
  bar.className = "inline-review-bar";
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "inline-review-toggle";
  toggle.setAttribute("aria-expanded", String(Boolean(reviewCardExpanded.get(reviewKey))));
  const title = document.createElement("strong");
  title.textContent = `${review.change_count ?? review.files.length} 个文件已改动`;
  const added = document.createElement("span");
  added.className = "inline-review-add";
  added.textContent = `+${review.added_lines || 0}`;
  const deleted = document.createElement("span");
  deleted.className = "inline-review-del";
  deleted.textContent = `-${review.deleted_lines || 0}`;
  const chevron = document.createElement("span");
  chevron.className = "inline-review-chevron";
  chevron.textContent = "›";
  toggle.append(title, added, deleted, chevron);
  const files = document.createElement("div");
  files.className = "inline-review-files";
  files.hidden = !reviewCardExpanded.get(reviewKey);
  const setExpanded = expanded => {
    reviewCardExpanded.set(reviewKey, expanded);
    files.hidden = !expanded;
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.classList.toggle("is-expanded", expanded);
    card.classList.toggle("is-expanded", expanded);
  };
  setExpanded(Boolean(reviewCardExpanded.get(reviewKey)));
  toggle.onclick = () => setExpanded(files.hidden);
  for (const file of review.files) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "inline-review-file";
    item.dataset.path = file.path || "";
    item.dataset.runId = review.run_id || "";
    item.title = `审视 ${file.path}`;
    const badge = document.createElement("span");
    const kind = file.kind || "modified";
    badge.className = `inline-review-kind inline-review-kind-${kind}`;
    badge.textContent = kind === "added" ? "新增" : kind === "deleted" ? "删除" : "修改";
    const name = document.createElement("span");
    name.className = "inline-review-file-path";
    name.textContent = file.path;
    name.title = file.path;
    const stats = document.createElement("span");
    stats.className = "inline-review-file-stats";
    const fileAdded = document.createElement("span");
    fileAdded.className = "inline-review-add";
    fileAdded.textContent = `+${file.added_lines || 0}`;
    const fileDeleted = document.createElement("span");
    fileDeleted.className = "inline-review-del";
    fileDeleted.textContent = `-${file.deleted_lines || 0}`;
    stats.append(fileAdded, document.createTextNode(" "), fileDeleted);
    item.append(badge, name, stats);
    item.onclick = () => window.reviewUI?.openAt(review.run_id, file.path);
    item.oncontextmenu = event => {
      event.preventDefault();
      window.fireflyContextMenu?.open(event.clientX, event.clientY, [
        window.fireflyContextMenu.revealItem({
          kind: "workspace", path: file.path, conversation_id: conversationId || state?.active || "",
        }),
      ]);
    };
    files.append(item);
  }
  const open = document.createElement("button");
  open.type = "button";
  open.className = "inline-review-open";
  open.append($("review-open-label").content.cloneNode(true));
  open.onclick = () => window.reviewUI?.openAt(review.run_id, review.files[0]?.path || "");
  bar.append(toggle, open);
  card.append(bar, files);
  return card;
}
function thinkingCard(value, key, live = false) {
  const card = document.createElement("details");
  card.className = `thinking-card${live ? " thinking-live" : ""}`;
  card.open = live ? expandedLiveThinking.has(key) : expandedThinking.has(key);
  const summary = document.createElement("summary");
  const indicator = document.createElement("span");
  indicator.className = "thinking-indicator";
  indicator.setAttribute("aria-hidden", "true");
  const summaryText = document.createElement("span");
  summaryText.className = "thinking-summary-text";
  summaryText.textContent = thinkingSummary(value, live);
  const chevron = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  chevron.setAttribute("class", "thinking-chevron");
  chevron.setAttribute("viewBox", "0 0 24 24");
  chevron.setAttribute("aria-hidden", "true");
  const chevronPath = document.createElementNS(chevron.namespaceURI, "path");
  chevronPath.setAttribute("d", "m9 6 6 6-6 6");
  chevron.append(chevronPath);
  summary.append(indicator, summaryText, chevron);
  const body = document.createElement("div");
  body.className = "thinking-body";
  const todos = document.createElement("div");
  todos.className = "trace-todos";
  todos.hidden = true;
  const steps = document.createElement("ol");
  steps.className = "thinking-steps";
  const reasoning = document.createElement("div");
  reasoning.className = "thinking-reasoning";
  reasoning.tabIndex = 0;
  reasoning.setAttribute("aria-label", "模型推理文字");
  body.append(todos, steps, reasoning);
  card.append(summary, body);
  let disclosureAnimation = null, expanding = card.open;
  summary.addEventListener("click", event => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches || body.hidden) return;
    event.preventDefault();
    const startHeight = card.getBoundingClientRect().height;
    expanding = disclosureAnimation ? !expanding : !card.open;
    disclosureAnimation?.cancel();
    card.open = true;
    const endHeight = expanding ? card.scrollHeight : summary.offsetHeight;
    card.classList.add("thinking-animating");
    disclosureAnimation = card.animate(
      [{height: `${startHeight}px`}, {height: `${endHeight}px`}],
      {duration: 240, easing: "cubic-bezier(0.22, 1, 0.36, 1)"},
    );
    disclosureAnimation.onfinish = () => {
      card.open = expanding;
      card.classList.remove("thinking-animating");
      disclosureAnimation = null;
    };
  });
  card.addEventListener("toggle", () => {
    if (!card.isConnected) return;
    if (live) {
      if (card.open) expandedLiveThinking.add(key); else expandedLiveThinking.delete(key);
    } else {
      if (card.open) expandedThinking.add(key); else expandedThinking.delete(key);
    }
  });
  updateThinking(card, value, live);
  return card;
}
function renderThinkingReasoning(container, rawText) {
  if (container.dataset.rawReasoning === rawText) return;
  container.dataset.rawReasoning = rawText;
  // Older summaries joined the closing and opening markers of adjacent headings.
  const parts = rawText.replace(/(?<=[^\s*])\*\*(?=\*\*[^\s*])/g, "**\n\n").split(/\*\*(.+?)\*\*/);
  if (parts.length === 1) {
    container.textContent = rawText;
    return;
  }
  container.replaceChildren();
  parts.forEach((part, index) => {
    if (!part) return;
    if (index % 2 === 0) {
      container.append(document.createTextNode(part));
    } else {
      const strong = document.createElement("strong");
      strong.textContent = part;
      container.append(strong);
    }
  });
}
function renderTaskPlan(traceTodos, todos) {
  const todoSignature = JSON.stringify(todos);
  if (traceTodos.dataset.signature !== todoSignature) {
    traceTodos.dataset.signature = todoSignature;
    traceTodos.replaceChildren();
    if (todos.length) {
      const completed = todos.filter(todo => todo?.status === "completed").length;
      const heading = document.createElement("div");
      heading.className = "trace-todos-heading";
      heading.textContent = `任务规划 (${completed}/${todos.length})`;
      const list = document.createElement("ul");
      list.className = "trace-todos-list";
      for (const todo of todos) {
        const item = document.createElement("li");
        item.className = `trace-todo trace-todo-${todo?.status || "pending"}`;
        const marker = document.createElement("span");
        marker.className = "trace-todo-marker";
        marker.setAttribute("aria-hidden", "true");
        marker.textContent = todo?.status === "completed" ? "✓" : todo?.status === "in_progress" ? "◉" : "○";
        const content = document.createElement("span");
        content.textContent = typeof todo === "string" ? todo : todo?.content || "";
        item.append(marker, content);
        list.append(item);
      }
      traceTodos.append(heading, list);
    }
  }
  traceTodos.hidden = !todos.length;
}
function updateThinking(card, value, live) {
  const summaryText = card.querySelector(".thinking-summary-text") || card.querySelector("summary");
  summaryText.textContent = thinkingSummary(value, live);
  const body = card.querySelector(".thinking-body");
  const trace = value.trace && typeof value.trace === "object" ? value.trace : value;
  const todos = Array.isArray(trace?.todos) ? trace.todos : [];
  renderTaskPlan(card.querySelector(".trace-todos"), todos);
  const list = card.querySelector(".thinking-steps");
  const steps = Array.isArray(value.steps) ? value.steps : Array.isArray(trace?.steps) ? trace.steps : [];
  const signature = JSON.stringify(steps);
  if (list.dataset.signature !== signature) {
    list.dataset.signature = signature;
    list.replaceChildren();
    for (const step of steps) {
      const row = document.createElement("li");
      row.className = `thinking-step ${["running", "done", "skipped", "error"].includes(step.status) ? step.status : "error"}`;
      if (step.subgraph) row.classList.add("trace-step-subgraph");
      const heading = document.createElement("div");
      heading.className = "thinking-step-heading";
      const label = document.createElement("span");
      label.textContent = step.label;
      if (step.subgraph) {
        const badge = document.createElement("span");
        badge.className = "trace-agent-badge";
        badge.textContent = step.agent_label || "子代理";
        heading.append(badge);
      }
      const status = document.createElement("span");
      status.className = "thinking-step-status";
      status.textContent = step.status === "running" ? "进行中" : step.status === "done" ? "完成"
        : step.status === "skipped" ? "已跳过" : "失败";
      heading.append(label, status);
      row.append(heading);
      if (step.detail || step.result) {
        const detail = document.createElement("div");
        detail.className = "thinking-step-detail";
        detail.textContent = [step.detail, step.result].filter(Boolean).join(" · ");
        row.append(detail);
      }
      list.append(row);
    }
  }
  list.hidden = !steps.length;
  const reasoning = card.querySelector(".thinking-reasoning");
  const follow = reasoning.scrollHeight - reasoning.scrollTop - reasoning.clientHeight < 40;
  renderThinkingReasoning(reasoning, value.reasoning || "");
  reasoning.hidden = !value.reasoning;
  body.hidden = !steps.length && !todos.length && !value.reasoning;
  if (live && card.open && follow) reasoning.scrollTop = reasoning.scrollHeight;
}
function stopLiveTimer() {
  if (liveTimer !== null) {
    clearInterval(liveTimer);
    liveTimer = null;
  }
}
function updateLiveTimerDisplay() {
  if (!liveView?.card) return;
  const summaryText = liveView.card.querySelector(".thinking-summary-text") || liveView.card.querySelector("summary");
  if (!summaryText) return;
  summaryText.textContent = thinkingSummary({
    ...liveView.value,
    duration_ms: liveView.value.duration_ms + performance.now() - liveView.received,
  }, true);
}
function startLiveTimer() {
  if (liveTimer !== null || document.hidden || document.visibilityState === "hidden") return;
  liveTimer = setInterval(() => {
    if (!state?.live || !liveView?.block.isConnected) {
      stopLiveTimer();
      return;
    }
    updateLiveTimerDisplay();
  }, 250);
}
function renderMessageBody(node, content, isAssistant, streaming = false) {
  let result = null;
  if (window.FireflyStickers?.renderContent) {
    result = window.FireflyStickers.renderContent(node, content || "", {
      isAssistant, streaming,
    });
  } else if (isAssistant && window.fireflyMarkdown) {
    if (streaming && window.fireflyMarkdown.renderStreaming) window.fireflyMarkdown.renderStreaming(node, content || "");
    else window.fireflyMarkdown.render(node, content || "");
  } else {
    node.textContent = content || "";
  }
  if (!isAssistant && window.fireflyMarkdown?.renderReferences) {
    const parts = result?.hasSticker ? node.querySelectorAll(".message-text-segment") : [node];
    parts.forEach(window.fireflyMarkdown.renderReferences);
  }
  return result;
}
function renderChatBubbles(host, bubbles, streaming) {
  if (!host.classList.contains("message-bubbles")) {
    const first = host;
    host = document.createElement("div");
    host.className = "message-bubbles";
    first.replaceWith(host);
    first.classList.add("message-bubble");
    host.append(first);
  }
  while (host.children.length > bubbles.length) host.lastElementChild.remove();
  bubbles.forEach((value, index) => {
    let node = host.children[index];
    if (!node) {
      node = document.createElement("div");
      node.className = "message-bubble message-text";
      host.append(node);
    }
    if (node.bubbleContent === value) return;
    node.bubbleContent = value;
    node.hidden = false;
    if (value) {
      renderMessageBody(node, value, true, streaming);
    } else {
      const dots = document.createElement("span");
      dots.className = "chat-typing-dots";
      dots.setAttribute("aria-label", "正在输入下一句");
      dots.textContent = "···";
      node.replaceChildren(dots);
    }
  });
  return host;
}
function renderLive(value, enter = true) {
  const key = `${value.conversation_id}:${value.message_id}`;
  if (value.mode === "code") window.FireflyCode.renderTask(value);
  const messages = $("messages");
  const follow = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 100;
  if (!liveView || liveView.key !== key || !liveView.block.isConnected) {
    const block = document.createElement("article");
    block.className = "message assistant live-message";
    if (enter) block.classList.add("message-enter");
    const label = assistantLabel(value.mode);
    const card = thinkingCard(value, key, true);
    const text = document.createElement("div");
    text.className = "message-text";
    block.append(label, card, text);
    messages.append(block);
    liveView = {key, block, card, text};
  }
  liveView.value = value;
  liveView.received = performance.now();
  startLiveTimer();
  updateThinking(liveView.card, value, true);
  const bubbles = splitChatBubbles(value.content || "", value.mode, true);
  if (bubbles.length > 1) {
    liveView.text = renderChatBubbles(liveView.text, bubbles, true);
    liveView.block.classList.remove("message-sticker-only");
  } else {
    if (liveView.text.classList.contains("message-bubbles")) {
      const text = document.createElement("div");
      text.className = "message-text";
      liveView.text.replaceWith(text);
      liveView.text = text;
    }
    const result = renderMessageBody(liveView.text, bubbles[0], true, true);
    liveView.text.classList.toggle("message-bubble", value.mode === "chat" && Boolean(bubbles[0].trim()));
    liveView.text.bubbleContent = bubbles[0];
    liveView.text.hidden = !bubbles[0];
    liveView.block.classList.toggle("message-sticker-only", Boolean(result?.stickerOnly));
  }
  if (follow) messages.scrollTop = messages.scrollHeight;
}
function streamUpdate(raw) {
  const value = parseBridgePayload(raw);
  if (!value || typeof value !== "object") return;
  if (!state?.live || state.active !== value.conversation_id || state.mode !== value.mode
      || !isSessionBusy(state, value.conversation_id) || state.live.message_id !== value.message_id) return;
  state.live = value;
  pendingStreamUpdate = value;
  if (document.hidden || document.visibilityState === "hidden") return;
  if (typeof requestAnimationFrame !== "function") {
    flushPendingStreamRender();
    return;
  }
  if (streamRenderFrame !== null) return;
  streamRenderFrame = requestAnimationFrame(() => {
    streamRenderFrame = null;
    flushPendingStreamRender();
  });
}
function flushPendingStreamRender() {
  if (streamRenderFrame !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(streamRenderFrame);
  }
  streamRenderFrame = null;
  if (!pendingStreamUpdate) return;
  const value = pendingStreamUpdate;
  pendingStreamUpdate = null;
  renderLive(value);
}
window.flushPendingStreamRender = flushPendingStreamRender;
document.addEventListener("visibilitychange", () => {
  if (document.hidden || document.visibilityState === "hidden") {
    stopLiveTimer();
    return;
  }
  if (pendingStreamUpdate) flushPendingStreamRender();
  if (state?.live && liveView?.block.isConnected) {
    updateLiveTimerDisplay();
    startLiveTimer();
  }
});
function draftKey(s) { return `${s.mode}:${s.active || (isProjectMode(s.mode) ? `new:${s.active_project || ""}` : "new")}`; }
function saveDraft() { if (state) drafts.set(draftKey(state), $("input").value); }
function formatBytes(value) {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
  return `${(value / 1024 / 1024 / 1024).toFixed(1)} GB`;
}
function parseContext(value) {
  const text = String(value || "").trim().toUpperCase().replace(/,/g, "");
  const match = text.match(/^(\d+(?:\.\d+)?)\s*(K|M)?$/);
  if (!match) return null;
  const number = Number(match[1]) * (match[2] === "M" ? 1000000 : match[2] === "K" ? 1000 : 1);
  const rounded = Math.round(number);
  return Math.abs(number - rounded) < 0.000001 && rounded > 0 && rounded <= 100000000 ? rounded : null;
}
function renderModelCatalog() {
  const catalog = $("model-catalog");
  catalog.replaceChildren();
  const heading = document.createElement("div");
  heading.className = "model-catalog-row model-catalog-heading";
  for (const text of ["模型 ID", "上下文", "来源"]) {
    const label = document.createElement("span");
    label.textContent = text;
    heading.append(label);
  }
  catalog.append(heading);
  for (const model of settingsModels) {
    const row = document.createElement("div");
    row.className = "model-catalog-row";
    const id = document.createElement("code");
    id.textContent = model.id || model;
    id.title = id.textContent;
    const input = document.createElement("input");
    input.className = "model-context";
    const capacity = model.context_window;
    input.value = capacity
      ? (capacity >= 1000000 ? `${capacity / 1000000}M` : capacity >= 1000 ? `${capacity / 1000}K` : String(capacity)) : "";
    input.maxLength = 24;
    input.spellcheck = false;
    input.placeholder = "例如 500K";
    input.title = "上下文窗口";
    input.setAttribute("aria-label", `${id.textContent} 上下文窗口`);
    const source = document.createElement("span");
    source.className = "model-context-source";
    const showSource = () => {
      source.textContent = model.context_source === "manual" ? "手动" : model.context_source === "api" ? "接口" : "未配置";
    };
    input.oninput = () => {
      const parsed = parseContext(input.value);
      if (input.value.trim() && !parsed) {
        input.setCustomValidity("请输入正整数，或使用 K/M 格式，例如 500K、1M、1.05M。");
        return;
      }
      input.setCustomValidity("");
      model.context_window = parsed;
      model.context_source = parsed ? "manual" : "unknown";
      showSource();
      settingsStatus("有未保存的更改。");
    };
    showSource();
    row.append(id, input, source);
    catalog.append(row);
  }
}
function renderAttachments(container, attachments, editable = false) {
  container.replaceChildren();
  for (const attachment of attachments) {
    const card = document.createElement("article");
    card.className = "attachment-card";
    card.dataset.attachmentId = attachment.id || "";
    card.dataset.conversationId = state?.active || "";
    card.title = `${attachment.name}\n${formatBytes(attachment.size)} · ${attachment.mime}`;
    const icon = document.createElement("span");
    icon.className = "attachment-icon";
    icon.textContent = attachment.name.includes(".") ? attachment.name.split(".").pop().slice(0, 8).toUpperCase() : "文件";
    const info = document.createElement("div");
    info.className = "attachment-info";
    const name = document.createElement("span");
    name.className = "attachment-name";
    name.textContent = attachment.name;
    name.title = attachment.name;
    const meta = document.createElement("span");
    meta.className = "attachment-meta";
    meta.textContent = formatBytes(attachment.size);
    info.append(name, meta);
    card.append(icon, info);
    if (attachment.preview) {
      const image = document.createElement("img");
      image.className = "attachment-preview";
      image.dataset.attachmentId = attachment.id;
      image.alt = attachment.name;
      image.title = `${attachment.name} · 点击放大查看`;
      image.tabIndex = 0;
      image.setAttribute("role", "button");
      image.draggable = false;
      image.onload = () => card.classList.add("has-preview");
      image.onerror = () => { image.remove(); card.classList.remove("has-preview"); };
      image.src = attachment.preview;
      card.append(image);
    }
    if (editable) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "attachment-remove";
      remove.textContent = "×";
      remove.title = `删除 ${attachment.name}`;
      remove.setAttribute("aria-label", `删除附件 ${attachment.name}`);
      remove.onclick = event => {
        event.stopPropagation();
        bridge.removeAttachment(attachment.id);
      };
      card.append(remove);
    }
    container.append(card);
  }
}
function followupShortcut() {
  return preferencesState.send_key === "ctrl_enter" ? "Ctrl + Alt + Enter" : "Ctrl + Enter";
}
function followupAction(text, invert = false) {
  if (!state?.current_accepts_followups || !isCurrentBusy(state)) return null;
  if (state.mode === "writing" && state.running_writing_track && state.running_writing_track !== state.writing_track)
    return {steer: false, title: "写作方向已切换，本条消息将在当前任务完成后发送"};
  const current = state?.mode === "code" && state.running_code_workflow;
  const changed = current && (current.mode !== state.code_mode || current.web_search !== state.code_web_search);
  if (changed || state.attachments?.length || (state.mode === "code" && /^\/(plan|review|test|fix)(?:\s|$)/.test(text.trim()))) {
    return {steer: false, title: changed ? "编程设置已更改，本条消息将排队" : "附件和模式命令将在任务完成后发送"};
  }
  const steer = (preferencesState.followup_mode !== "queue") !== invert;
  const title = steer ? `引导当前任务（${followupShortcut()} 排队）` : `排队（${followupShortcut()} 引导当前任务）`;
  return {steer, title};
}
function updateSendButton() {
  const text = $("input").value.trim();
  const action = followupAction(text);
  const send = $("send");
  send.disabled = !bridge || !canSendInCurrent(state) || (!text && !state.attachments?.length)
    || Boolean(action && ["/compact", "/compose"].includes(text));
  send.title = action?.title || "发送消息";
  send.setAttribute("aria-label", send.title);
}
function resizeInput() {
  // Pause the welcome canvases once per draft, including restored drafts.
  document.body.classList.toggle("writing-draft", state?.mode === "writing" &&
    document.querySelector("main").classList.contains("empty") && !!$("input").value);
  $("input").style.height = "auto";
  $("input").style.height = `${Math.min(180, $("input").scrollHeight)}px`;
  updateSendButton();
}
function conversationAction(label, title, callback, conversationId = "") {
  const action = document.createElement("button");
  action.type = "button";
  action.className = "history-action";
  const paths = {
    "重命名": "M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17v3ZM13.5 6.5l4 4",
    "归档": "M4 9v11h16V9M3 4h18v5H3ZM12 11v6m-3-3 3 3 3-3",
    "恢复": "M4 9v11h16V9M3 4h18v5H3ZM12 17v-6m-3 3 3-3 3 3",
    "删除": "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
    "+": "M12 5v14M5 12h14",
  };
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", paths[label]);
  svg.append(path);
  action.append(svg);
  if (label === "删除") action.classList.add("danger");
  action.title = title;
  action.setAttribute("aria-label", title);
  const blocked = () => conversationId && (window.isSessionBusy?.(state, conversationId) ?? Boolean(state?.busy));
  action.disabled = Boolean(blocked());
  action.onclick = event => {
    event.stopPropagation();
    if (blocked()) return;
    callback();
  };
  return action;
}
const expandedProjects = new Map();
let lastHistoryProject = null;
let activeRename = null;
let suspendingRename = false;

function beginConversationRename(item, row, title, renameState = null) {
  if (row.classList.contains("editing")) return;
  const input = document.createElement("input");
  input.type = "text";
  input.className = "history-rename-input";
  input.maxLength = 36;
  input.setAttribute("aria-label", "重命名会话");
  const currentRename = activeRename = renameState || {
    id: item.id,
    originalTitle: item.title,
    value: item.title,
    selectionStart: 0,
    selectionEnd: item.title.length,
  };
  input.value = currentRename.value;
  let settled = false;
  const syncRenameState = () => {
    if (activeRename !== currentRename) return;
    currentRename.value = input.value;
    currentRename.selectionStart = input.selectionStart ?? input.value.length;
    currentRename.selectionEnd = input.selectionEnd ?? input.value.length;
  };
  const restore = () => {
    input.remove();
    row.classList.remove("editing");
  };
  const finish = commit => {
    if (settled) return;
    syncRenameState();
    if (!commit) {
      settled = true;
      if (activeRename === currentRename) activeRename = null;
      restore();
      return;
    }
    const nextTitle = currentRename.value.trim().replace(/\s+/g, " ");
    if (!nextTitle || nextTitle === currentRename.originalTitle) {
      settled = true;
      if (activeRename === currentRename) activeRename = null;
      restore();
      return;
    }
    settled = true;
    title.lastChild.textContent = nextTitle;
    title.title = nextTitle;
    bridge.renameConversation(item.id, nextTitle);
    if (activeRename === currentRename) activeRename = null;
    restore();
  };
  input.oninput = syncRenameState;
  input.onkeyup = syncRenameState;
  input.onmouseup = syncRenameState;
  input.onkeydown = event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === "Enter") {
      event.preventDefault();
      finish(true);
    } else if (event.key === "Escape") {
      event.preventDefault();
      finish(false);
    }
  };
  input.onblur = () => {
    if (suspendingRename) return;
    finish(true);
  };
  row.classList.add("editing");
  row.insertBefore(input, title);
  input.focus();
  const start = Math.min(currentRename.selectionStart ?? input.value.length, input.value.length);
  const end = Math.min(currentRename.selectionEnd ?? start, input.value.length);
  input.setSelectionRange(start, end);
}

function conversationActions(item, archived) {
  const actions = document.createElement("span");
  actions.className = archived ? "archived-item-actions" : "history-actions";
  if (!archived) {
    actions.append(conversationAction("重命名", "重命名", () => {
      const row = actions.parentElement;
      beginConversationRename(item, row, row.querySelector(".history-title"));
    }));
  }
  actions.append(archived
    ? conversationAction("恢复", "恢复", () => bridge.restore(item.id), item.id)
    : conversationAction("归档", "归档", () => bridge.archive(item.id), item.id));
  actions.append(conversationAction("删除", "删除", () => {
    const legacyPrompt = `确定要永久删除“${item.title}”吗？`;
    window.fireflyUI.confirm({
      title: "删除会话",
      message: legacyPrompt,
      detail: "删除后将无法恢复此会话的聊天记录与附件。",
      confirmText: "永久删除",
      cancelText: "取消",
      danger: true,
      legacyPrompt,
    }).then(ok => { if (ok) bridge.delete(item.id); });
  }, item.id));
  return actions;
}

function historyRow(item) {
  const row = document.createElement("div");
  row.className = `history-item${item.id === state.active ? " active" : ""}`;
  row.dataset.conversationId = item.id;
  const title = document.createElement("button");
  title.type = "button";
  title.className = "history-title";
  const displayTitle = window.FireflyStickers?.formatPreview ? window.FireflyStickers.formatPreview(item.title) : item.title;
  if (isSessionBusy(state, item.id)) {
    const approvalWaiting = getActiveRuns(state).some(run => run.conversation_id === item.id && run.has_pending_approval)
      || state.pending_approvals?.some(approval => approval.conversation_id === item.id)
      || state.pending_approval?.conversation_id === item.id || state.pending_approval_elsewhere?.conversation_id === item.id;
    row.classList.add("is-running");
    if (approvalWaiting) row.classList.add("is-approval-waiting");
    const indicator = document.createElement("span");
    indicator.className = "history-run-indicator";
    indicator.title = approvalWaiting ? "正在等待终端命令审批" : "正在执行中";
    indicator.setAttribute("aria-label", indicator.title);
    title.append(indicator);
  }
  title.append(document.createTextNode(displayTitle));
  title.title = displayTitle;
  if (item.id === state.active) title.setAttribute("aria-current", "page");
  title.onclick = () => {
    if (item.id !== state.active) bridge.selectConversation(item.id);
  };
  title.ondblclick = event => {
    event.stopPropagation();
    beginConversationRename(item, row, title);
  };
  row.append(title, conversationActions(item, false));
  return row;
}

const archivedRequests = {chat: 0, writing: 0, code: 0};
const archivedSelected = {chat: new Set(), writing: new Set(), code: new Set()};
const archivedItems = {chat: [], writing: [], code: []};
const archivedLastChecked = {chat: null, writing: null, code: null};
let archivedToolbarsBound = false;

function syncArchivedToolbar(mode) {
  const items = archivedItems[mode] || [];
  const selected = archivedSelected[mode] || new Set();
  const toolbar = $(`${mode}-archived-toolbar`);
  if (!items.length || !toolbar) {
    selected.clear();
    if (toolbar) toolbar.hidden = true;
    return;
  }
  const ids = new Set(items.map(item => item.id));
  for (const id of selected) if (!ids.has(id)) selected.delete(id);
  const count = selected.size;
  const total = items.length;
  const selectAll = $(`${mode}-archived-select-all`);
  const label = $(`${mode}-archived-selection-label`);
  const clear = $(`${mode}-archived-clear`);
  const remove = $(`${mode}-archived-delete-selected`);
  toolbar.hidden = false;
  selectAll.checked = count === total;
  selectAll.indeterminate = count > 0 && count < total;
  label.textContent = count ? `已选 ${count} / ${total} 项` : "全选";
  clear.hidden = count === 0;
  remove.disabled = count === 0;
  const text = remove.querySelector?.("span");
  if (text) text.textContent = count ? `删除所选 (${count})` : "删除所选";
  const list = $(`${mode}-archived-list`);
  for (const row of Array.from(list?.children || [])) {
    const checked = selected.has(row.dataset.conversationId);
    if (row.classList.toggle) row.classList.toggle("selected", checked);
    else if (checked) row.classList.add("selected");
    const checkbox = row.children?.[0];
    if (checkbox?.className?.includes("archived-item-checkbox")) checkbox.checked = checked;
  }
}

function setArchivedSelection(mode, id, checked, shiftKey = false) {
  const items = archivedItems[mode] || [];
  const selected = archivedSelected[mode];
  const ids = items.map(item => item.id);
  const index = ids.indexOf(id);
  if (index < 0) return;
  const last = archivedLastChecked[mode];
  const lastIndex = last == null ? -1 : ids.indexOf(last);
  if (shiftKey && lastIndex >= 0) {
    const from = Math.min(lastIndex, index), to = Math.max(lastIndex, index);
    for (let i = from; i <= to; i++) {
      if (checked) selected.add(ids[i]);
      else selected.delete(ids[i]);
    }
  } else if (checked) {
    selected.add(id);
  } else {
    selected.delete(id);
  }
  archivedLastChecked[mode] = id;
  syncArchivedToolbar(mode);
}

function bindArchivedToolbars() {
  if (archivedToolbarsBound) return;
  archivedToolbarsBound = true;
  for (const mode of ["chat", "code"]) {
    $(`${mode}-archived-select-all`).onchange = event => {
      const selected = archivedSelected[mode];
      selected.clear();
      if (event.target.checked) archivedItems[mode].forEach(item => selected.add(item.id));
      archivedLastChecked[mode] = null;
      syncArchivedToolbar(mode);
    };
    $(`${mode}-archived-clear`).onclick = () => {
      archivedSelected[mode].clear();
      archivedLastChecked[mode] = null;
      syncArchivedToolbar(mode);
    };
    $(`${mode}-archived-delete-selected`).onclick = () => {
      const ids = archivedItems[mode].map(item => item.id)
        .filter(id => archivedSelected[mode].has(id));
      if (!ids.length) return;
      window.fireflyUI.confirm({
        title: `永久删除 ${ids.length} 条已归档会话？`,
        message: "删除后对话记录无法恢复。",
        detail: mode === "writing" ? "不会删除本地写作项目文件夹和正文文件。" : "",
        confirmText: `永久删除 ${ids.length} 条`,
        cancelText: "取消",
        danger: true,
      }).then(ok => {
        if (!ok) return;
        bridge.deleteArchivedBatch(JSON.stringify({ids, mode}), raw => {
          const result = parseBridgePayload(raw, {});
          for (const id of result.deleted || []) archivedSelected[mode].delete(id);
          refreshArchived(mode);
        });
      });
    };
    const drawer = $(`${mode}-archived-drawer`);
    if (typeof drawer?.addEventListener === "function") {
      drawer.addEventListener("toggle", event => {
        if (event.target.open) refreshArchived(mode);
      });
    }
  }
}

function refreshArchived(mode) {
  bindArchivedToolbars();
  if (!bridge?.archivedList) return;
  const request = ++archivedRequests[mode];
  bridge.archivedList(mode, raw => {
    if (request !== archivedRequests[mode]) return;
    const result = parseBridgePayload(raw, {ok: false});
    const list = $(`${mode}-archived-list`);
    list.replaceChildren();
    if (!result?.ok || !Array.isArray(result.items)) {
      archivedItems[mode] = [];
      archivedSelected[mode].clear();
      $(`${mode}-archived-count`).textContent = "—";
      const error = document.createElement("p");
      error.className = "archived-empty";
      error.textContent = result?.error || "归档列表读取失败，请重新打开此设置页。";
      list.append(error);
      syncArchivedToolbar(mode);
      return;
    }
    archivedItems[mode] = result.items;
    $(`${mode}-archived-count`).textContent = String(result.items.length);
    for (const item of result.items) {
      const row = document.createElement("div");
      row.className = "archived-item";
      row.dataset.conversationId = item.id;
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "archived-checkbox archived-item-checkbox";
      checkbox.setAttribute("aria-label", `选择会话 ${item.title}`);
      checkbox.checked = archivedSelected[mode].has(item.id);
      let pendingShift = false;
      checkbox.onclick = event => { pendingShift = Boolean(event?.shiftKey); };
      checkbox.onchange = event => {
        const shift = pendingShift || Boolean(event?.shiftKey);
        pendingShift = false;
        setArchivedSelection(mode, item.id, checkbox.checked, shift);
      };
      const identity = document.createElement("div");
      identity.className = "archived-item-identity";
      identity.onclick = event => setArchivedSelection(
        mode, item.id, !archivedSelected[mode].has(item.id), Boolean(event?.shiftKey));
      const title = document.createElement("div");
      title.className = "archived-item-title";
      title.textContent = item.title;
      title.title = item.title;
      identity.append(title);
      if (mode === "writing") {
        const project = document.createElement("div");
        project.className = "archived-item-project";
        project.textContent = item.project_name || "未关联项目";
        project.title = project.textContent;
        identity.append(project);
      }
      row.append(checkbox, identity, conversationActions(item, true));
      list.append(row);
    }
    if (!result.items.length) {
      const empty = document.createElement("p");
      empty.className = "archived-empty";
      empty.textContent = `暂无已归档的${mode === "writing" ? "写作" : mode === "code" ? "编程" : "聊天"}会话。`;
      list.append(empty);
    }
    syncArchivedToolbar(mode);
  });
}

function renderHistory() {
  const history = $("history");
  const input = history.querySelector(".history-rename-input");
  const suspendedRename = activeRename && input ? activeRename : null;
  if (suspendedRename) {
    input.oninput?.();
    suspendingRename = true;
  }
  history.replaceChildren();
  const items = state.conversations.filter(item => item.mode === state.mode && !item.archived);
  if (!isProjectMode(state.mode)) {
    for (const item of items) history.append(historyRow(item));
  } else {
    if (lastHistoryProject !== state.active_project) {
      expandedProjects.set(state.active_project, true);
      lastHistoryProject = state.active_project;
    }
    for (const project of state.projects || []) {
      if (project.archived) continue;
      const group = document.createElement("section");
      group.className = `project-group${project.id === state.active_project ? " active" : ""}`;
      group.dataset.projectId = project.id;
      const header = document.createElement("div");
      header.className = "project-group-header";
      const expanded = expandedProjects.get(project.id) ?? false;
      const sessions = document.createElement("div");
      sessions.className = "project-sessions";
      sessions.id = `sessions-${project.id}`;
      sessions.hidden = !expanded;
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "project-expand";
      toggle.textContent = expanded ? "⌄" : "›";
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.setAttribute("aria-controls", sessions.id);
      toggle.setAttribute("aria-label", `${expanded ? "折叠" : "展开"} ${project.name}`);
      toggle.onclick = () => { expandedProjects.set(project.id, !expanded); renderHistory(); };
      const name = document.createElement("button");
      name.type = "button";
      name.className = "project-name";
      name.title = project.workspace_path || project.name;
      if (project.custom && project.exists === false) {
        group.classList.add("missing-workspace");
        name.title += "（本地目录不存在）";
      }
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      icon.setAttribute("viewBox", "0 0 24 24");
      icon.setAttribute("aria-hidden", "true");
      const path = document.createElementNS(icon.namespaceURI, "path");
      path.setAttribute("d", "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z");
      icon.append(path);
      const label = document.createElement("span");
      label.textContent = project.name;
      name.append(icon, label);
      name.onclick = () => { expandedProjects.set(project.id, true); bridge.selectProject(project.id); };
      header.append(toggle, name);
      const actions = document.createElement("span");
      actions.className = "project-actions";
      actions.append(conversationAction("+", `在 ${project.name} 中新建会话`, () => {
        expandedProjects.set(project.id, true);
        bridge.newProjectConversation(project.id);
      }));
      const remove = conversationAction("删除", "删除项目", () => {
        const legacyPrompt = `确定移除项目“${project.name}”及其全部会话吗？不会删除本地文件夹。`;
        window.fireflyUI.confirm({
          title: state.mode === "code" ? "移除代码项目" : "移除写作项目",
          message: `确定移除项目“${project.name}”及其全部会话吗？`,
          detail: "仅移除 FireFlyCCW 中的项目记录与对话，不会删除本地磁盘上的文件夹。",
          confirmText: "确认移除",
          cancelText: "取消",
          danger: true,
          legacyPrompt,
        }).then(ok => { if (ok) bridge.deleteProject(project.id); });
      });
      remove.disabled = getActiveRuns(state).some(run => run.project_id === project.id)
        || items.some(item => item.project_id === project.id && isSessionBusy(state, item.id));
      remove.classList.add("project-remove");
      actions.append(remove);
      header.append(actions);
      const conversations = items.filter(item => item.project_id === project.id);
      for (const item of conversations) sessions.append(historyRow(item));
      if (!conversations.length) {
        const empty = document.createElement("button");
        empty.type = "button";
        empty.className = "project-empty";
        empty.textContent = "暂无会话，点击新建";
        empty.onclick = () => bridge.newProjectConversation(project.id);
        sessions.append(empty);
      }
      group.append(header, sessions);
      history.append(group);
    }
  }
  if (!history.children.length) {
    const empty = document.createElement("div");
    empty.className = "empty-history";
    empty.textContent = state.mode === "code" ? "还没有代码项目" : state.mode === "writing" ? "还没有写作项目" : "还没有对话，开始聊聊吧";
    history.append(empty);
  }
  if (suspendedRename) {
    const row = [...history.querySelectorAll(".history-item")]
      .find(candidate => candidate.dataset.conversationId === suspendedRename.id);
    const item = state.conversations.find(candidate => candidate.id === suspendedRename.id);
    const title = row?.querySelector(".history-title");
    if (row && item && title) {
      beginConversationRename(item, row, title, suspendedRename);
    } else {
      activeRename = null;
    }
    suspendingRename = false;
  }
}
function messageBlock(item, mode, enter) {
  const block = document.createElement("article");
  block.className = `message ${item.role}`;
  block.dataset.messageId = String(item.id);
  if (item.delivery) {
    const label = document.createElement("span");
    label.className = "message-delivery";
    label.textContent = item.delivery === "queued" ? "完成后追加" : "本轮插话";
    block.append(label);
  }
  if (enter) block.classList.add("message-enter");
  if (item.role === "assistant") {
    const label = assistantLabel(mode);
    const voiceBtn = window.FireflyVoice?.createMessageButton?.(item, mode);
    if (voiceBtn) label.append(voiceBtn);
    block.append(label);
  }
  if (item.attachments?.length) {
    const attachments = document.createElement("div");
    attachments.className = "attachments message-attachments";
    renderAttachments(attachments, item.attachments);
    block.append(attachments);
  }
  if (mode === "code" && item.code_context_refs?.length) {
    const refs = document.createElement("div");
    refs.className = "code-context-chips message-code-refs";
    refs.setAttribute("aria-label", "随消息发送的代码引用");
    window.FireflyCode.fillContextChips(refs, item.code_context_refs);
    block.append(refs);
  }
  if (hasThinkingTrace(item.thinking)) {
    block.append(thinkingCard(item.thinking, `${state.active}:${item.id}`));
  }
  if (item.content) {
    const text = document.createElement("div");
    text.className = "message-text";
    block.append(text);
    const assistant = item.role === "assistant";
    const bubbles = assistant ? splitChatBubbles(item.content, mode) : [item.content];
    if (bubbles.length > 1) {
      renderChatBubbles(text, bubbles, false);
    } else {
      if (assistant && mode === "chat" && bubbles[0].trim()) text.classList.add("message-bubble");
      const result = renderMessageBody(text, bubbles[0], assistant);
      if (result?.stickerOnly && !item.attachments?.length) block.classList.add("message-sticker-only");
    }
  }
  const review = reviewCard(item.review, item.conversation_id || state?.active || "");
  if (review) block.append(review);
  if (item.role === "user" && item.status === "failed") {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "message-retry";
    retry.onclick = () => bridge.retry(item.id);
    block.append(retry);
  }
  return block;
}
function render(raw) {
  flushPendingStreamRender();
  const next = parseBridgePayload(raw);
  if (!next || typeof next !== "object" || Array.isArray(next) || !Array.isArray(next.messages)) return;
  if (state && draftKey(state) !== draftKey(next)) {
    if (lastTypingAt !== -Infinity && $("input").value.trim()) notifyTyping(false);
    lastTypingAt = -Infinity;
  }
  saveDraft();
  if (state && !state.active && next.active && state.mode === next.mode
      && (!isProjectMode(state.mode) || state.active_project === next.active_project)) {
    const text = drafts.get(draftKey(state));
    if (text) drafts.set(draftKey(next), text);
    drafts.delete(draftKey(state));
  }
  state = next;
  window.FireflyCode?.syncState?.(state);
  if (document.body.dataset.appMode !== state.mode) document.body.dataset.appMode = state.mode;
  window.FireflyCode.syncMode(state.mode);
  emojiPicker?.setMode?.(state.mode);
  updateCompanionPresence(state);
  window.workspaceUI?.context(state);
  window.reviewUI?.context(state);
  window.FireflyMemory?.context(state);
  const project = isProjectMode(state.mode), key = draftKey(state);
  const live = state.live?.conversation_id === state.active ? state.live : null;
  document.querySelector("main").classList.toggle("empty", !state.messages.length && !live && !isCurrentCompacting(state));
  document.querySelectorAll("[data-mode]").forEach(el => {
    const selected = el.dataset.mode === state.mode;
    el.setAttribute("aria-selected", String(selected));
    el.tabIndex = selected ? 0 : -1;
  });
  $("input").placeholder = state.mode === "code" ? window.FireflyCode.copy.placeholder : "和流萤说点什么…";
  $("input").value = drafts.get(key) || "";
  $("list-heading").textContent = state.mode === "code" ? window.FireflyCode.copy.heading : project ? "写作项目" : "聊天记录";
  $("new").querySelector("span").textContent = project ? "新会话" : "新对话";
  const modelLabel = $("model").querySelector(".model-label") || $("model");
  modelLabel.textContent = state.model;
  $("model").title = `当前模型：${state.model} · 点击切换`;
  $("notice").textContent = state.notice;
  const context = state.context || {};
  const contextStatus = $("context-status");
  const contextLabel = contextStatus.querySelector(".context-status-label");
  const contextPercent = contextStatus.querySelector(".context-status-percent");
  const contextPopover = $("context-status-popover");
  const used = context.used != null ? formatContext(context.used) : "—";
  const total = context.total != null ? formatContext(context.total) : "默认上限";
  const percent = Number.isFinite(Number(context.percent)) ? Math.max(0, Math.min(100, Number(context.percent))) : 0;
  const compact = context.used != null && context.total != null
    ? `上下文 ${used} / ${total} · ${context.percent ?? 0}%`
    : "上下文用量暂无法估算";
  contextLabel.textContent = compact;
  if (contextPercent) contextPercent.textContent = context.used != null && context.total != null ? `${Math.round(percent)}%` : "";
  contextStatus.style.setProperty("--context-progress", `${percent}%`);
  contextStatus.setAttribute("aria-label", `${compact}，点击查看详情`);
  contextStatus.title = compact;
  contextPopover.textContent = [
    "背景信息窗口：",
    context.used != null ? `${context.percent ?? 0}% 已用` : "用量暂无法估算",
    context.used != null && context.total != null ? `已用 ${used} 标记，共 ${total}` : "",
    !context.measured ? "完整指令开销在首次请求后计入。" : "",
    context.api_input != null ? `上次请求 API 报告的输入量：${context.api_input} tokens。` : "",
    context.configured === false ? "当前上限为本地默认值，请到模型设置中填写 API 实际支持的上下文。" : "",
  ].filter(Boolean).join("\n");
  contextPopover.setAttribute("aria-label", contextPopover.textContent);
  renderAttachments($("attachments"), state.attachments, true);
  renderHistory();
  const messages = $("messages"), nearBottom = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 100;
  const viewChanged = previousKey !== key;
  const previousLiveKey = liveView?.key;
  messages.classList.toggle("view-enter", viewChanged);
  if (viewChanged || (!state.messages.length && !live)) {
    messages.replaceChildren();
    renderedMessages.clear();
    stopLiveTimer();
    liveView = null;
  }
  compactingView?.remove();
  compactingView = null;
  const messageIds = new Set(state.messages.map(item => item.id));
  for (const [id, cached] of renderedMessages) {
    if (!messageIds.has(id)) {
      cached.block.remove();
      renderedMessages.delete(id);
    }
  }
  let position = messages.firstChild;
  for (const [index, item] of state.messages.entries()) {
    const signature = JSON.stringify([
      item.role, item.status, item.content, item.review, item.attachments, item.code_context_refs, item.delivery,
    ]);
    const thinkingSignature = JSON.stringify(item.thinking);
    let cached = renderedMessages.get(item.id);
    if (!cached || cached.signature !== signature) {
      const block = messageBlock(item, state.mode,
        !viewChanged && index >= previousCount && !(previousLiveKey && item.role === "assistant"));
      if (cached) {
        if (position === cached.block) position = block;
        cached.block.replaceWith(block);
      }
      cached = {block, signature, thinkingSignature};
      renderedMessages.set(item.id, cached);
    } else if (cached.thinkingSignature !== thinkingSignature) {
      const card = cached.block.querySelector(".thinking-card");
      if (hasThinkingTrace(item.thinking)) {
        if (card) updateThinking(card, item.thinking, false);
        else cached.block.insertBefore(thinkingCard(item.thinking, `${state.active}:${item.id}`),
          cached.block.querySelector(":scope > .message-text, :scope > .message-bubbles"));
      } else {
        card?.remove();
      }
      cached.thinkingSignature = thinkingSignature;
    }
    if (cached.block !== position) messages.insertBefore(cached.block, position);
    position = cached.block.nextSibling;
    const retry = cached.block.querySelector(".message-retry");
    if (retry) {
      const nextItem = state.messages[index + 1];
      const interrupted = nextItem?.role === "error"
        && (nextItem.thinking?.steps?.length > 0 || nextItem.review?.files?.length > 0);
      if (cached.retrySignature !== interrupted) {
        retry.textContent = interrupted ? "回复中断 · 继续重试" : "发送失败 · 重试";
        retry.title = interrupted ? "已执行部分步骤，点击继续完成或重试（已改动文件可在审视区查看）"
          : "使用当前选择的模型重新发送这条消息及附件";
        cached.retrySignature = interrupted;
      }
      retry.disabled = isCurrentBusy(state) || Boolean(live || state.project_busy_by);
    }
  }
  const liveKey = live && `${live.conversation_id}:${live.message_id}`;
  if (liveView && liveView.key !== liveKey) {
    liveView.block.remove();
    liveView = null;
  }
  if (!live) stopLiveTimer();
  for (const key of expandedLiveThinking) {
    if (!isSessionBusy(state, key.slice(0, key.lastIndexOf(":")))) expandedLiveThinking.delete(key);
  }
  if (live) {
    renderLive(live, !viewChanged && previousLiveKey !== liveKey);
    if (messages.lastChild !== liveView.block) messages.append(liveView.block);
  } else if (isCurrentCompacting(state)) {
    compactingView = document.createElement("div");
    compactingView.className = "thinking";
    compactingView.textContent = "正在压缩上下文…";
    messages.append(compactingView);
  }
  if (previousKey !== key || (nearBottom && previousCount !== state.messages.length)) messages.scrollTop = messages.scrollHeight;
  previousKey = key; previousCount = state.messages.length;
  window.turnNavUI?.sync(state);
  resizeInput();
  $("composer").setAttribute("aria-busy", String(isCurrentBusy(state)));
  const queued = Number(state.current_queued_count || 0);
  const pill = $("chat-queued-pill");
  pill.hidden = !(queued > 0);
  const status = pill.hidden ? "" : state.mode === "chat" ? `已排队 ${queued} 条追问，回复后自动接上`
    : `已排队 ${queued} 条，当前任务完成后依次执行`;
  if (pill.textContent !== status) pill.textContent = status;
  syncArchivedToolbar("chat");
  window.fireflyUIState = state;
}
$("messages").addEventListener("animationend", event => {
  if (event.animationName === "msgEnter") event.target.classList.remove("message-enter");
  if (event.animationName === "panelFadeIn" && event.target === $("messages")) event.target.classList.remove("view-enter");
});

const PASTE_MAX_SIZE = 50 * 1024 * 1024;
function pasteTargetAllowed(event) {
  if (document.body.classList.contains("pa-active")) return false;
  if (document.body.classList.contains("reviewing") ||
      $("review-workspace")?.contains(event.target) ||
      [...document.querySelectorAll("dialog")].some(dialog => dialog.open)) {
    return false;
  }
  const active = document.activeElement;
  if (active === $("input")) return true;
  if (active?.matches("input, textarea, [contenteditable='true']")) return false;
  return document.querySelector("main")?.contains(event.target) || event.target === document || event.target === document.body;
}
function insertPastedText(text) {
  const input = $("input");
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? start;
  input.value = input.value.slice(0, start) + text + input.value.slice(end);
  input.selectionStart = input.selectionEnd = start + text.length;
  input.dispatchEvent(new Event("input", {bubbles: true}));
}
function readPastedFiles(files) {
  const items = [];
  let pending = files.length;
  if (!pending) return;
  for (const file of files) {
    if (file.size > PASTE_MAX_SIZE) {
      $("notice").textContent = `${file.name || "文件"}：单个文件不能超过 50 MB。`;
      if (!--pending && items.length) bridge.addPastedFiles(JSON.stringify(items));
      continue;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const data = String(reader.result || "");
      items.push({
        name: file.name || "pasted-file",
        mime: file.type || "application/octet-stream",
        data_base64: data.includes(",") ? data.slice(data.indexOf(",") + 1) : data,
      });
      if (!--pending && items.length) bridge.addPastedFiles(JSON.stringify(items));
    };
    reader.onerror = () => {
      $("notice").textContent = `无法读取 ${file.name || "粘贴文件"}。`;
      if (!--pending && items.length) bridge.addPastedFiles(JSON.stringify(items));
    };
    reader.readAsDataURL(file);
  }
}
function handlePaste(event) {
  if (event.__fireflyPasteHandled || !pasteTargetAllowed(event)) return;
  event.__fireflyPasteHandled = true;
  const dt = event.clipboardData;
  if (!dt) return;
  const plainText = dt.getData("text/plain") || "";
  let files = Array.from(dt.files || []);
  if (!files.length) {
    files = Array.from(dt.items || [])
      .filter(item => item.kind === "file")
      .map(item => item.getAsFile())
      .filter(Boolean);
  }
  const hasFileHint = files.length > 0 || Array.from(dt.types || []).includes("Files");
  if (!hasFileHint) return;
  if (plainText.trim() && files.length && files.every(file => file.type?.startsWith("image/"))) return;
  event.preventDefault();
  bridge?.pasteClipboard(raw => {
    const result = parseBridgePayload(raw, {});
    if (result.handled === true) return;
    if (files.length) {
      readPastedFiles(files);
    } else if (plainText) {
      insertPastedText(plainText);
    }
  });
}
function notifyTyping(isTyping) {
  if (state?.mode !== "chat" || typeof bridge?.notifyTyping !== "function") return;
  if (isTyping) {
    const now = performance.now();
    if (now - lastTypingAt < 400) return;
    lastTypingAt = now;
  }
  bridge.notifyTyping(state.active || "", isTyping);
}
function queueSubmission(text) {
  const key = draftKey(state);
  if (!submitted.has(key)) submitted.set(key, []);
  const entry = {text, wasBusy: isCurrentBusy(state)};
  submitted.get(key).push(entry);
  return entry;
}
window.fireflySubmitCodeFeedback = (text, done) => {
  if (!bridge?.sendCodeFeedback || state?.mode !== "code" || !state.active_project) return done(false);
  bridge.sendCodeFeedback(state.active_project, state.active || "", text, done);
};
function acceptSubmission(mode, id) {
  const key = `${mode}:${id}`;
  // The first acceptance can precede the snapshot assigning a new conversation its ID.
  const pendingKey = submitted.has(key) ? key : draftKey({mode, active_project: state.active_project});
  const queue = submitted.get(pendingKey);
  if (!queue) return;
  const entry = queue.shift();
  const text = typeof entry === "string" ? entry : entry.text;
  if (!queue.length) submitted.delete(pendingKey);
  else if (pendingKey !== key) {
    submitted.set(key, queue);
    submitted.delete(pendingKey);
  }
  for (const draft of [pendingKey, key]) {
    if (drafts.get(draft) === text) drafts.delete(draft);
  }
  if (draftKey(state) !== pendingKey && draftKey(state) !== key) return;
  if (!entry.wasBusy) window.fireflyAmbientEffects?.burstFrom($("send"));
  if ($("input").value === text) {
    $("input").value = "";
    if (mode === "code") window.FireflyCode.hideCompletions();
    resizeInput();
  }
}
$("input").addEventListener("paste", handlePaste);
document.addEventListener("paste", handlePaste);
$("input").addEventListener("input", resizeInput);
$("input").addEventListener("input", () => {
  window.FireflyCode?.onInput?.();
  notifyTyping(Boolean($("input").value.trim()));
});
const emojiPicker = window.FireflyEmojiPicker?.init?.({
  onSendSticker(token) {
    if (!bridge || !state || !canSendInCurrent(state) || state.mode !== "chat") return false;
    queueSubmission(token);
    bridge.send(token);
    return true;
  },
});
$("attach").onclick = () => bridge?.selectFiles();
$("composer").addEventListener("submit", event => {
  event.preventDefault();
  submitComposer();
});
function submitComposer(invert = false) {
  emojiPicker?.close?.();
  if (!bridge || !canSendInCurrent(state) || (!$("input").value.trim() && !state.attachments?.length)) return;
  const text = $("input").value;
  if ($("send").disabled) return;
  const entry = queueSubmission(text);
  const key = draftKey(state);
  const onReceipt = accepted => {
    if (accepted) return;
    const queue = submitted.get(key);
    const index = queue?.indexOf(entry) ?? -1;
    if (index >= 0) queue.splice(index, 1);
    if (!queue?.length) submitted.delete(key);
  };
  notifyTyping(false);
  const action = followupAction(text, invert);
  if (action) {
    bridge.sendDuringRun(state.active, text, action.steer, onReceipt);
    $("input").focus();
  } else if (state.mode === "chat" && text.length <= 120 && !state.attachments?.length && !text.trimStart().startsWith("/")
      && typeof bridge.sendWithBurst === "function") {
    bridge.sendWithBurst(text, 1050);
  } else {
    bridge.send(text, onReceipt);
  }
}
$("input").addEventListener("keydown", event => {
  if (event.isComposing || event.keyCode === 229) return;
  if (window.FireflyCode?.onInputKeydown?.(event)) return;
  if (event.key !== "Enter" || event.shiftKey) return;
  const ctrl = event.ctrlKey || event.metaKey;
  const ctrlSend = preferencesState.send_key === "ctrl_enter";
  if (ctrlSend && !ctrl) return;
  event.preventDefault();
  if (!event.repeat) submitComposer(ctrlSend ? event.altKey : ctrl);
});
$("collapse").onclick = () => {
  closeFireflyThemePopover();
  document.body.classList.add("collapsed");
  document.querySelector(".sidebar").inert = true;
  $("expand").focus();
};
$("expand").onclick = () => {
  document.body.classList.remove("collapsed");
  document.querySelector(".sidebar").inert = false;
  $("collapse").focus();
};

function applyFontSize(size) {
  const parsed = Number(size);
  const clamped = Number.isFinite(parsed) ? Math.min(22, Math.max(12, Math.round(parsed))) : 15;
  document.documentElement.dataset.fontSize = String(clamped);
  if ($("font-size")) $("font-size").value = String(clamped);
  if ($("font-size-value")) $("font-size-value").textContent = `${clamped} px`;
  if ($("font-size-reset")) $("font-size-reset").hidden = clamped === 15;
}
const palettePresets = {
  firefly: {dark: {accent: "#5ce5c2", code: "#f0b27a"}, light: {accent: "#148468", code: "#b84a27"}},
  ocean: {dark: {accent: "#72c7ff", code: "#8bd5ff"}, light: {accent: "#1769aa", code: "#1667a8"}},
  violet: {dark: {accent: "#b8a2ff", code: "#d2b8ff"}, light: {accent: "#7450b5", code: "#7048aa"}},
  rose: {dark: {accent: "#ff9fbe", code: "#ffb0c6"}, light: {accent: "#c34b72", code: "#b63f68"}},
  amber: {dark: {accent: "#f4c56d", code: "#f3b36d"}, light: {accent: "#a96e12", code: "#a45d1b"}},
  emerald: {dark: {accent: "#69e1a8", code: "#82dcb0"}, light: {accent: "#168458", code: "#18794e"}},
};
const paletteVars = ["--accent", "--accent-hover", "--accent-soft", "--accent-ring", "--accent-ink",
  "--surface-active", "--chat-accent", "--chat-accent-hover", "--chat-accent-ink",
  "--chat-accent-soft", "--chat-accent-ring", "--mode-accent", "--code-inline-ink",
  "--code-inline-bg", "--code-inline-border", "--bg", "--bg-elevated", "--surface",
  "--surface-subtle", "--surface-hover"];
function hexRgb(hex) {
  const value = hex.replace("#", "");
  return [parseInt(value.slice(0, 2), 16), parseInt(value.slice(2, 4), 16), parseInt(value.slice(4, 6), 16)];
}
function rgba(hex, alpha) {
  const [r, g, b] = hexRgb(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}
function mixHex(hex, target, amount) {
  const a = hexRgb(hex), b = hexRgb(target);
  return `#${a.map((value, index) => Math.round(value + (b[index] - value) * amount).toString(16).padStart(2, "0")).join("")}`;
}
function contrastInk(hex) {
  const rgb = hexRgb(hex).map(value => {
    const channel = value / 255;
    return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) > 0.46 ? "#071c16" : "#ffffff";
}
function setPaletteVar(name, value) {
  document.documentElement.style.setProperty(name, value);
  document.body.style.setProperty(name, value);
}
function clearPaletteVars() {
  for (const name of paletteVars) {
    document.documentElement.style.removeProperty(name);
    document.body.style.removeProperty(name);
  }
}
function applyThemePalette(prefs) {
  const theme = prefs.theme === "light" ? "light" : "dark";
  const preset = palettePresets[prefs.color_preset] || palettePresets.firefly;
  const customAccent = /^#[0-9a-f]{6}$/i.test(prefs.custom_accent || "") ? prefs.custom_accent.toLowerCase() : "";
  const customCode = /^#[0-9a-f]{6}$/i.test(prefs.custom_code || "") ? prefs.custom_code.toLowerCase() : "";
  const customBg = /^#[0-9a-f]{6}$/i.test(prefs.custom_bg || "") ? prefs.custom_bg.toLowerCase() : "";
  const customAccentActive = prefs.color_preset !== "firefly" || customAccent;
  const customCodeActive = prefs.color_preset !== "firefly" || customCode;
  clearPaletteVars();
  if (customAccentActive) {
    const accent = customAccent || preset[theme].accent;
    const hover = mixHex(accent, theme === "light" ? "#000000" : "#ffffff", theme === "light" ? 0.14 : 0.18);
    const ink = contrastInk(accent);
    const soft = rgba(accent, theme === "light" ? 0.10 : 0.13);
    const ring = rgba(accent, theme === "light" ? 0.28 : 0.36);
    for (const [name, value] of Object.entries({
      "--accent": accent, "--accent-hover": hover, "--accent-soft": soft, "--accent-ring": ring,
      "--accent-ink": ink, "--surface-active": soft, "--chat-accent": accent,
      "--chat-accent-hover": hover, "--chat-accent-ink": ink, "--chat-accent-soft": soft,
      "--chat-accent-ring": ring, "--mode-accent": accent,
    })) setPaletteVar(name, value);
    document.body.style.setProperty("--user-border", ring);
    document.body.style.setProperty("--user-bubble", rgba(accent, theme === "light" ? 0.06 : 0.10));
  } else {
    document.body.style.removeProperty("--user-border");
    document.body.style.removeProperty("--user-bubble");
  }
  if (customCodeActive) {
    const code = customCode || preset[theme].code;
    setPaletteVar("--code-inline-ink", code);
    setPaletteVar("--code-inline-bg", rgba(code, theme === "light" ? 0.08 : 0.11));
    setPaletteVar("--code-inline-border", rgba(code, theme === "light" ? 0.20 : 0.24));
  }
  if (customBg) {
    const dark = theme === "dark";
    setPaletteVar("--bg", customBg);
    setPaletteVar("--bg-elevated", mixHex(customBg, dark ? "#ffffff" : "#000000", dark ? 0.08 : 0.04));
    setPaletteVar("--surface", mixHex(customBg, dark ? "#ffffff" : "#000000", dark ? 0.14 : 0.10));
    setPaletteVar("--surface-subtle", mixHex(customBg, dark ? "#ffffff" : "#000000", dark ? 0.06 : 0.06));
    setPaletteVar("--surface-hover", mixHex(customBg, dark ? "#ffffff" : "#000000", dark ? 0.20 : 0.14));
  }
}
function applyVisualPreferences(preferencesState) {
  const snapshot = JSON.stringify({
    theme: preferencesState.theme,
    color_preset: preferencesState.color_preset,
    custom_accent: preferencesState.custom_accent,
    custom_code: preferencesState.custom_code,
    custom_bg: preferencesState.custom_bg,
    firefly_theme: preferencesState.firefly_theme,
    font_size: preferencesState.font_size,
  });
  const themeChanged = snapshot !== appliedPreferencesSnapshot;
  appliedPreferencesSnapshot = snapshot;
  const theme = preferencesState.theme === "light" ? "light" : "dark";
  if (themeChanged) {
    document.documentElement.dataset.theme = theme;
    applyFireflyTheme(preferencesState.firefly_theme);
    applyThemePalette(preferencesState);
    applyFontSize(preferencesState.font_size ?? 15);
  }
  const colorPreset = preferencesState.color_preset || "firefly";
  document.querySelectorAll("[data-color-preset]").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.colorPreset === colorPreset && !preferencesState.custom_accent && !preferencesState.custom_code));
  });
  for (const key of ["accent", "code"]) {
    const value = preferencesState[`custom_${key}`] || (colorPreset === "firefly" ? currentFireflyMeta().defaultPalette[theme][key] : palettePresets[colorPreset]?.[theme]?.[key]) || palettePresets.firefly[theme][key];
    if ($(`custom-${key}-color`)) $(`custom-${key}-color`).value = value;
    if ($(`custom-${key}-hex`)) $(`custom-${key}-hex`).textContent = value;
  }
  const bg = preferencesState.custom_bg || "";
  if ($("custom-bg-color")) $("custom-bg-color").value = bg || (colorPreset === "firefly" ? currentFireflyMeta().defaultBg[theme] : (theme === "light" ? "#f9f7f2" : "#0b0f17"));
  if ($("custom-bg-hex")) $("custom-bg-hex").textContent = bg || "主题默认";
  if ($("clear-custom-bg")) $("clear-custom-bg").hidden = !bg;
  if ($("reset-theme-colors")) $("reset-theme-colors").hidden =
    colorPreset === "firefly" && !preferencesState.custom_accent && !preferencesState.custom_code && !bg;
  return theme;
}
function applyPreferences(raw) {
  const prefs = parseBridgePayload(raw);
  if (!prefs || typeof prefs !== "object") return;
  preferencesState = prefs;
  const theme = applyVisualPreferences(preferencesState);
  if ($("theme-select")) $("theme-select").value = theme;
  $("rendering-mode-select").value = preferencesState.rendering_mode || "auto";
  document.body.classList.toggle("static-welcome", ["compatible", "d3d11_compatible"].includes(prefs.rendering_mode));
  if ($("theme-toggle")) {
    const label = theme === "dark" ? "切换浅色主题" : "切换深色主题";
    $("theme-toggle").title = label;
    $("theme-toggle").setAttribute("aria-label", label);
  }
  if ($("launch-at-startup")) {
    const supported = preferencesState.autostart_supported === true;
    $("launch-at-startup").checked = supported && preferencesState.launch_at_startup === true;
    $("launch-at-startup").disabled = !supported;
    $("launch-at-startup-help").textContent = supported
      ? "登录 Windows 时自动启动 FireFlyCCW 桌面端。"
      : "当前系统暂不支持开机自启。"
  }
  if ($("update-current-version")) $("update-current-version").textContent = `v${preferencesState.app_version || "0.1.0"}`;
  if ($("update-feed-url") && document.activeElement !== $("update-feed-url")) {
    $("update-feed-url").value = preferencesState.update_feed_url || "";
  }
  $("start-mode").value = preferencesState.start_mode;
  $("send-key").value = preferencesState.send_key;
  const mode = preferencesState.followup_mode === "queue" ? "queue" : "steer";
  $("followup-mode").querySelector(`input[value="${mode}"]`).checked = true;
  $("followup-shortcut").textContent = followupShortcut();
  updateSendButton();
  if ($("chat-expression-frequency")) {
    $("chat-expression-frequency").value = preferencesState.chat_expression_frequency || "balanced";
  }
  if ($("pref-code-permission-mode")) {
    $("pref-code-permission-mode").value = preferencesState.code_permission_mode === "turbo" ? "turbo" : "request_review";
  }
  if ($("pref-code-default-mode")) {
    $("pref-code-default-mode").value = ["implement", "plan", "debug", "review"].includes(preferencesState.code_default_mode)
      ? preferencesState.code_default_mode : "implement";
  }
  if ($("pref-code-protect-sensitive")) $("pref-code-protect-sensitive").checked = preferencesState.code_protect_sensitive_files !== false;
  if ($("pref-code-default-web-search")) $("pref-code-default-web-search").checked = Boolean(preferencesState.code_default_web_search);
  if ($("pref-code-subagents")) $("pref-code-subagents").checked = preferencesState.code_subagents_enabled !== false;
  if ($("pref-code-rubric")) $("pref-code-rubric").checked = Boolean(preferencesState.code_rubric_enabled);
  if ($("pref-code-load-agents-md")) $("pref-code-load-agents-md").checked = Boolean(preferencesState.code_load_agents_md);
  if ($("pref-code-discover-skills")) $("pref-code-discover-skills").checked = preferencesState.code_discover_workspace_skills !== false;
  $("avatar-size").min = preferencesState.avatar_min_width ?? 240;
  $("avatar-size").value = preferencesState.avatar_width;
  $("avatar-size-value").textContent = `${preferencesState.avatar_width} px`;
  const gameMode = preferencesState.live_watch_state?.game_compatibility === true;
  $("avatar-game-mode").checked = Boolean(preferencesState.avatar_manual_game_mode);
  $("avatar-game-status").textContent = preferencesState.avatar_manual_game_mode
    ? "已手动启用，关闭开关后恢复自动切换"
    : gameMode ? "当前已自动启用兼容模式" : "当前按游戏自动切换";
  const gameFps = preferencesState.avatar_game_fps ?? 10;
  $("avatar-game-fps").value = gameFps === 0 ? $("avatar-game-fps").max : gameFps;
  updateGameFpsLabel();
  if ($("avatar-mouse-follow-range")) {
    const rawRange = Number(preferencesState.avatar_mouse_follow_range);
    const followRange = rawRange === -1
      ? -1
      : (Number.isFinite(rawRange) ? Math.max(0, Math.min(1500, Math.round(rawRange))) : 0);
    $("avatar-mouse-follow-range").value = String(followRange === -1 ? 1550 : followRange);
    if ($("avatar-mouse-follow-range-value")) {
      $("avatar-mouse-follow-range-value").textContent = formatAvatarFollowRange(followRange);
    }
  }
  $("avatar-on-top").checked = preferencesState.avatar_on_top;
  if ($("avatar-mirror-mode")) {
    $("avatar-mirror-mode").value = ["auto", "normal", "mirrored"].includes(preferencesState.avatar_mirror_mode)
      ? preferencesState.avatar_mirror_mode : "auto";
  }
  $("avatar-controls").disabled = !preferencesState.desktop_available;
  $("avatar-unavailable").hidden = preferencesState.desktop_available;
  if ($("avatar-overlay-click-through")) {
    $("avatar-overlay-click-through").checked = Boolean(preferencesState.overlay_click_through);
  }
  if ($("avatar-overlay-opacity")) {
    const opacity = Math.max(25, Math.min(100, Number(preferencesState.overlay_opacity) || 100));
    $("avatar-overlay-opacity").value = String(opacity);
    if ($("avatar-overlay-opacity-value")) $("avatar-overlay-opacity-value").textContent = `${opacity}%`;
  }
  if ($("avatar-overlay-hotkey")) {
    const hotkey = String(preferencesState.overlay_toggle_hotkey || "");
    if (document.activeElement !== $("avatar-overlay-hotkey")) {
      $("avatar-overlay-hotkey").value = hotkey;
    }
    if ($("avatar-overlay-hotkey-clear")) $("avatar-overlay-hotkey-clear").hidden = !hotkey;
  }
  if ($("avatar-screen-enabled")) {
    $("avatar-screen-enabled").checked = Boolean(preferencesState.screen_companion_enabled);
    $("avatar-screen-mode").value = preferencesState.screen_companion_mode || "smart";
    const interval = Number(preferencesState.screen_companion_interval) || 90;
    $("avatar-screen-interval").value = String(Math.max(20, Math.min(1800, interval)));
    $("avatar-screen-interval-value").textContent = `${interval} 秒`;
    $("avatar-screen-style").value = preferencesState.screen_companion_style || "canon";
    const memoryMode = ["off", "replies_only", "replies_and_habits"].includes(preferencesState.screen_companion_memory_mode)
      ? preferencesState.screen_companion_memory_mode : "replies_and_habits";
    if ($("avatar-screen-memory-mode")) $("avatar-screen-memory-mode").value = memoryMode;
    const bubbleDuration = Number(preferencesState.screen_companion_bubble_duration) || 11;
    $("avatar-screen-bubble-duration").value = String(Math.max(4, Math.min(60, bubbleDuration)));
    $("avatar-screen-bubble-duration-value").textContent = `${bubbleDuration} 秒`;
    $("avatar-screen-random-interval").checked = Boolean(preferencesState.screen_companion_random_interval);
    $("avatar-screen-interval-min").value = String(preferencesState.screen_companion_interval_min ?? 120);
    $("avatar-screen-interval-max").value = String(preferencesState.screen_companion_interval_max ?? 600);
    updateRandomIntervalControls("", {commit: true});
    $("avatar-screen-skip-fullscreen").checked = preferencesState.screen_companion_skip_fullscreen !== false;
    if (document.activeElement !== $("avatar-screen-ignore")) {
      $("avatar-screen-ignore").value = preferencesState.screen_companion_ignore || "";
    }
    if ($("avatar-screen-now")) $("avatar-screen-now").disabled = !preferencesState.desktop_available;
    renderAvatarCompanionModel();
  }
  if ($("avatar-live-watch-pace")) {
    $("avatar-live-watch-pace").value = ["quiet", "normal", "lively"].includes(preferencesState.live_watch_pace)
      ? preferencesState.live_watch_pace : "normal";
    $("avatar-live-watch-fullscreen").checked = preferencesState.live_watch_allow_fullscreen !== false;
    const maxFrames = Math.max(2, Math.min(6, Number(preferencesState.live_watch_max_frames) || 4));
    $("avatar-live-watch-max-frames").value = String(maxFrames);
    $("avatar-live-watch-max-frames-value").textContent = `${maxFrames} 帧`;
    const bufferSeconds = Math.max(15, Math.min(120, Number(preferencesState.live_watch_buffer_seconds) || 45));
    $("avatar-live-watch-buffer-seconds").value = String(bufferSeconds);
    $("avatar-live-watch-buffer-seconds-value").textContent = `${bufferSeconds} 秒`;
    const liveState = preferencesState.live_watch_state || {};
    if (liveState.scope === "window" && liveState.locked_hwnd) {
      const target = `window:${liveState.locked_hwnd}`;
      if ([...$("avatar-live-watch-target").options].some(option => option.value === target)) {
        $("avatar-live-watch-target").value = target;
      }
    } else if (!liveState.active) {
      $("avatar-live-watch-target").value = $("avatar-live-watch-target").value || "screen";
    }
  }
  renderLiveWatchState(preferencesState.live_watch_state);
  window.FireflyAvatarSettings?.syncSummaries?.(preferencesState, liveWatchState());
  $("data-directory").textContent = preferencesState.data_path;
  const storage = preferencesState.storage || {};
  const autoClean = preferencesState.auto_clean_cache !== false;
  if ($("storage-auto-clean")) $("storage-auto-clean").checked = autoClean;
  if ($("storage-cache-limit")) {
    $("storage-cache-limit").value = String(preferencesState.paper_cache_limit_mb ?? 500);
    $("storage-cache-limit").disabled = !autoClean;
  }
  if ($("storage-paper-stats")) {
    $("storage-paper-stats").textContent =
      `${storage.paper_count || 0} 篇 · ${storage.paper_files || 0} 个文件 · ${formatBytes(storage.paper_bytes || 0)}`;
  }
  if ($("storage-figure-stats")) {
    $("storage-figure-stats").textContent =
      `${storage.figure_count || 0} 张 · ${formatBytes(storage.figure_bytes || 0)} · 未引用 ${storage.orphan_figure_count || 0} 张（${formatBytes(storage.orphan_figure_bytes || 0)}）`;
  }
  if ($("clear-paper-cache")) $("clear-paper-cache").disabled = !(storage.paper_files > 0);
  if ($("clear-orphan-figures")) $("clear-orphan-figures").disabled = !(storage.orphan_figure_count > 0);
  if ($("clear-all-figures")) $("clear-all-figures").disabled = !(storage.figure_count > 0);
}
function updateStatusText(message, tone = "") {
  const status = $("update-status"); if (status) status.textContent = message || "";
  const badge = $("update-status-badge"); if (!badge) return;
  const labels = {busy: "处理中", success: "待重启", available: "发现新版", ok: "已是最新", error: "失败", neutral: "未检查"};
  badge.textContent = labels[tone] || (message ? labels.busy : labels.neutral);
  badge.dataset.tone = tone || "neutral";
}
function resetUpdateUi() {
  updateManifest = null; updateReleaseUrl = ""; updateCheckResult = null;
  $("update-available").hidden = true; $("hot-update").hidden = true;
  $("restart-after-update").hidden = true; renderUpdateProgress(null);
  if ($("view-update-notes")) $("view-update-notes").hidden = true;
  $("open-release-page").hidden = true;
}
function appendReleaseInline(parent, text) {
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let lastIndex = 0;
  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIndex) parent.append(document.createTextNode(text.slice(lastIndex, match.index)));
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      const strong = document.createElement("strong");
      strong.textContent = token.slice(2, -2);
      parent.append(strong);
    } else if (token.startsWith("`") && token.endsWith("`")) {
      const code = document.createElement("code");
      code.textContent = token.slice(1, -1);
      parent.append(code);
    }
    lastIndex = match.index + token.length;
  }
  if (lastIndex < text.length) parent.append(document.createTextNode(text.slice(lastIndex)));
}
function renderReleaseNotesDom(container, rawText) {
  if (!container) return;
  container.replaceChildren();
  const normalized = String(rawText || "").replace(/\r\n?/g, "\n").trim();
  if (!normalized) {
    const empty = document.createElement("p");
    empty.textContent = "暂无详细更新说明。";
    container.append(empty);
    return;
  }
  let listEl = null;
  let listTag = "";
  const flushList = () => {
    if (listEl) { container.append(listEl); listEl = null; listTag = ""; }
  };
  for (const rawLine of normalized.split("\n")) {
    const line = rawLine.trim();
    if (!line) { flushList(); continue; }
    const headingMatch = line.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      flushList();
      const el = document.createElement(headingMatch[1].length <= 2 ? "h3" : "h4");
      appendReleaseInline(el, headingMatch[2].trim());
      container.append(el);
      continue;
    }
    const ulMatch = line.match(/^[-*•]\s+(.+)$/);
    if (ulMatch) {
      if (listTag !== "ul") { flushList(); listEl = document.createElement("ul"); listTag = "ul"; }
      const li = document.createElement("li");
      appendReleaseInline(li, ulMatch[1].trim());
      listEl.append(li);
      continue;
    }
    const olMatch = line.match(/^\d+[.)]\s+(.+)$/);
    if (olMatch) {
      if (listTag !== "ol") { flushList(); listEl = document.createElement("ol"); listTag = "ol"; }
      const li = document.createElement("li");
      appendReleaseInline(li, olMatch[1].trim());
      listEl.append(li);
      continue;
    }
    flushList();
    const p = document.createElement("p");
    appendReleaseInline(p, line);
    container.append(p);
  }
  flushList();
}
function formatReleaseDate(value) {
  const raw = String(value || "").trim();
  if (!raw) return "";
  const match = raw.match(/^(\d{4}-\d{2}-\d{2})/);
  return match ? match[1] : "";
}
function setUpdateDialogStatus(message, tone = "") {
  const el = $("update-dialog-status");
  if (!el) return;
  el.textContent = message || "";
  el.dataset.tone = tone || "";
  el.hidden = !message;
}
function openUpdateNotesDialog(result) {
  const dialog = $("update-notes-dialog");
  if (!dialog || !result || !result.available) return;
  const latest = result.latest_version ? `v${result.latest_version}` : "";
  const current = result.current_version ? `v${result.current_version}` : `v${preferencesState.app_version || "0.1.0"}`;
  const published = formatReleaseDate(result.published_at || result.manifest?.published_at || "");
  const hotfix = result.update_type === "hotfix";
  $("update-dialog-title").textContent = hotfix ? "发现修复补丁" : (latest ? `发现新版本 ${latest}` : "发现新版本");
  $("update-dialog-badge").textContent = hotfix ? `补丁 #${result.latest_revision}` : (latest || "新版本");
  $("update-dialog-apply").textContent = hotfix ? "立即修复" : "立即更新";
  $("update-dialog-skip").textContent = hotfix ? "忽略此补丁" : "忽略此版本";
  const metaParts = [`当前版本 ${current}`];
  if (published) metaParts.push(`发布于 ${published}`);
  $("update-dialog-meta").textContent = metaParts.join(" · ");
  renderReleaseNotesDom($("update-dialog-notes"), result.notes);
  const hint = $("update-dialog-hint");
  if (hint) {
    const reason = !result.can_hot_update ? (result.hot_update_reason || "") : "";
    hint.textContent = reason;
    hint.hidden = !reason;
  }
  const canApply = Boolean(result.can_hot_update);
  const applyBtn = $("update-dialog-apply");
  const releaseBtn = $("update-dialog-release");
  const restartBtn = $("update-dialog-restart");
  if (applyBtn) { applyBtn.hidden = !canApply; applyBtn.disabled = updateInstalling; }
  if (restartBtn) restartBtn.hidden = true;
  if (releaseBtn) {
    releaseBtn.hidden = !updateReleaseUrl;
    releaseBtn.className = canApply ? "secondary-button" : "primary-button";
  }
  if ($("update-dialog-skip")) $("update-dialog-skip").disabled = updateInstalling;
  if ($("update-dialog-later")) $("update-dialog-later").disabled = updateInstalling;
  if ($("update-dialog-close")) $("update-dialog-close").disabled = updateInstalling;
  if (!updateInstalling) {
    renderUpdateProgress(null);
    setUpdateDialogStatus("");
  }
  if (!dialog.open) dialog.showModal();
}
function renderUpdateProgress(payload) {
  const value = payload ? Math.max(0, Math.min(100, Number(payload.progress_percent) || 0)) : 0;
  const stageText = payload ? (payload.message || payload.stage || "处理中") : "";
  for (const [wrapId, progressId, stageId, percentId] of [
    ["update-progress-wrap", "update-progress", "update-stage", "update-progress-percent"],
    ["update-dialog-progress-wrap", "update-dialog-progress", "update-dialog-stage", "update-dialog-progress-percent"],
  ]) {
    const wrap = $(wrapId);
    const progress = $(progressId);
    if (!wrap || !progress) continue;
    wrap.hidden = !payload;
    if (!payload) continue;
    progress.value = value;
    if ($(stageId)) $(stageId).textContent = stageText;
    if ($(percentId)) $(percentId).textContent = `${value}%`;
  }
}
function renderUpdateResult(result) {
  const mode = updateCheckMode;
  if (result.operation === "check") updateCheckMode = "manual";
  if (result.operation === "check" && result.ok) {
    updateManifest = result.manifest || null; updateReleaseUrl = result.release_url || "";
    updateCheckResult = result;
    const hotfix = result.update_type === "hotfix";
    $("hot-update").textContent = hotfix ? "立即修复" : "立即更新";
    $("update-latest-label").textContent = hotfix ? "可用补丁" : "最新版本";
    $("update-available").hidden = !result.available;
    $("update-latest-version").textContent = hotfix ? `#${result.latest_revision}` : (result.latest_version ? `v${result.latest_version}` : "");
    $("update-notes").textContent = result.notes || "暂无发布说明。";
    $("update-notes").hidden = !result.available;
    $("hot-update").hidden = !result.available || !result.can_hot_update;
    if ($("view-update-notes")) $("view-update-notes").hidden = !result.available;
    $("open-release-page").hidden = !result.available || !updateReleaseUrl;
    const hint = !result.can_hot_update && result.hot_update_reason;
    updateStatusText(result.available ? (hint || (hotfix ? "发现修复补丁" : "发现新版本")) : "当前已是最新版本", result.available ? "available" : "ok");
    if (result.available) {
      const skipped = String(preferencesState.skipped_update_version || "").trim().replace(/^v/i, "");
      const latest = String(result.update_id || result.latest_version || "").trim().replace(/^v/i, "");
      if (mode !== "auto" || !skipped || skipped !== latest) {
        openUpdateNotesDialog(result);
      }
    }
    return;
  }
  if (result.operation === "apply" && result.ok) {
    updateInstalling = false;
    $("hot-update").hidden = true; $("restart-after-update").hidden = false;
    if ($("update-dialog-apply")) $("update-dialog-apply").hidden = true;
    if ($("update-dialog-restart")) $("update-dialog-restart").hidden = false;
    if ($("update-dialog-skip")) $("update-dialog-skip").hidden = true;
    if ($("update-dialog-later")) $("update-dialog-later").disabled = false;
    if ($("update-dialog-close")) $("update-dialog-close").disabled = false;
    const msg = result.message || "更新完成，请重启生效。";
    updateStatusText(msg, "success");
    setUpdateDialogStatus(msg, "success");
    renderUpdateProgress({stage: "completed", progress_percent: 100, message: msg});
    return;
  }
  if (!result.ok) {
    updateInstalling = false;
    if (result.operation === "check" && mode === "auto") {
      return;
    }
    const errMsg = result.message || "更新操作失败。";
    if (result.operation === "apply") {
      if ($("update-dialog-apply")) $("update-dialog-apply").disabled = false;
      if ($("update-dialog-skip")) $("update-dialog-skip").disabled = false;
      if ($("update-dialog-later")) $("update-dialog-later").disabled = false;
      if ($("update-dialog-close")) $("update-dialog-close").disabled = false;
      setUpdateDialogStatus(errMsg, "error");
      updateStatusText(errMsg, "error");
      return;
    }
    resetUpdateUi();
    updateStatusText(errMsg, "error");
  }
}
function startUpdateCheck({silent = false} = {}) {
  if (!preferencesBridge) return;
  if (silent && ($("check-updates")?.disabled || updateInstalling)) return;
  updateCheckMode = silent ? "auto" : "manual";
  if (!silent) {
    resetUpdateUi();
    $("check-updates").disabled = true;
    $("hot-update").disabled = true;
    updateStatusText("正在检查更新…", "busy");
  } else {
    $("check-updates").disabled = true;
  }
  preferencesBridge.checkForUpdates(raw => {
    const result = parseBridgePayload(raw, {ok: false, operation: "check", message: "检查更新失败。"});
    if (!result.ok) {
      $("check-updates").disabled = false;
      $("hot-update").disabled = false;
      updateCheckMode = "manual";
      if (!silent) {
        resetUpdateUi();
        updateStatusText(result.message, "error");
      }
    }
  });
}
function startHotUpdate() {
  if (!updateManifest || updateInstalling) return;
  updateInstalling = true;
  $("check-updates").disabled = true;
  $("hot-update").disabled = true;
  if ($("update-dialog-apply")) $("update-dialog-apply").disabled = true;
  if ($("update-dialog-skip")) $("update-dialog-skip").disabled = true;
  if ($("update-dialog-later")) $("update-dialog-later").disabled = true;
  if ($("update-dialog-close")) $("update-dialog-close").disabled = true;
  updateStatusText("正在准备更新…", "busy");
  setUpdateDialogStatus("正在准备更新…", "");
  preferencesBridge.applyHotUpdate("", raw => {
    const result = parseBridgePayload(raw, {ok: false, operation: "apply", message: "启动更新失败。"});
    if (!result.ok) {
      updateInstalling = false;
      $("check-updates").disabled = false;
      $("hot-update").disabled = false;
      if ($("update-dialog-apply")) $("update-dialog-apply").disabled = false;
      if ($("update-dialog-skip")) $("update-dialog-skip").disabled = false;
      if ($("update-dialog-later")) $("update-dialog-later").disabled = false;
      if ($("update-dialog-close")) $("update-dialog-close").disabled = false;
      setUpdateDialogStatus(result.message, "error");
      updateStatusText(result.message, "error");
    }
  });
}
if ($("open-reminders")) $("open-reminders").onclick = () => preferencesBridge.openReminders();
if ($("launch-at-startup")) {
  $("launch-at-startup").onchange = () => preferencesBridge.setLaunchAtStartup($("launch-at-startup").checked, preferenceResult);
}
if ($("check-updates")) $("check-updates").onclick = () => startUpdateCheck({silent: false});
if ($("hot-update")) $("hot-update").onclick = startHotUpdate;
if ($("view-update-notes")) $("view-update-notes").onclick = () => {
  if (updateCheckResult?.available) openUpdateNotesDialog(updateCheckResult);
};
if ($("restart-after-update")) $("restart-after-update").onclick = () => preferencesBridge.restartApplication(preferenceResult);
if ($("open-release-page")) $("open-release-page").onclick = () => {
  if (updateReleaseUrl) preferencesBridge.openUpdateRelease(updateReleaseUrl, preferenceResult);
};
if ($("update-notes-dialog")) {
  const updateDialog = $("update-notes-dialog");
  updateDialog.addEventListener("cancel", event => {
    if (updateInstalling) event.preventDefault();
  });
  const closeUpdateDialog = () => {
    if (!updateInstalling && updateDialog.open) updateDialog.close();
  };
  if ($("update-dialog-close")) $("update-dialog-close").onclick = closeUpdateDialog;
  if ($("update-dialog-later")) $("update-dialog-later").onclick = closeUpdateDialog;
  if ($("update-dialog-apply")) $("update-dialog-apply").onclick = startHotUpdate;
  if ($("update-dialog-restart")) $("update-dialog-restart").onclick = () => preferencesBridge.restartApplication(preferenceResult);
  if ($("update-dialog-release")) $("update-dialog-release").onclick = () => {
    if (updateReleaseUrl) preferencesBridge.openUpdateRelease(updateReleaseUrl, preferenceResult);
  };
  if ($("update-dialog-skip")) $("update-dialog-skip").onclick = () => {
    const version = updateCheckResult?.update_id || updateCheckResult?.latest_version || "";
    if (version && preferencesBridge?.skipUpdateVersion) {
      preferencesBridge.skipUpdateVersion(version, preferenceResult);
    }
    closeUpdateDialog();
  };
}
if ($("save-update-feed")) $("save-update-feed").onclick = () =>
  preferencesBridge.setUpdateFeedUrl($("update-feed-url").value, preferenceResult);
if ($("reset-update-feed")) $("reset-update-feed").onclick = () => {
  $("update-feed-url").value = "";
  preferencesBridge.setUpdateFeedUrl("", preferenceResult);
};

function renderPaperCacheList(raw) {
  const result = parseBridgePayload(raw, {ok: false, message: "无法读取文献缓存列表。"});
  const list = $("storage-paper-list");
  list.replaceChildren();
  if (!result.ok || !result.items?.length) {
    const empty = document.createElement("p");
    empty.className = "storage-item-empty";
    empty.textContent = result.ok ? "当前没有在线文献缓存。" : result.message || "无法读取文献缓存列表。";
    list.append(empty);
    return;
  }
  for (const item of result.items) {
    const row = document.createElement("article");
    row.className = "storage-item";
    const info = document.createElement("div");
    info.className = "storage-item-info";
    const title = document.createElement("strong");
    title.textContent = item.canonical_id;
    title.title = item.source_url || item.source_label || item.canonical_id;
    const project = document.createElement("span");
    project.className = "storage-item-project";
    project.textContent = item.project_name;
    const meta = document.createElement("span");
    meta.className = "storage-item-meta";
    meta.textContent = `${item.page_count || 0} 页 · ${item.size_text} · ${item.has_pdf ? "含原 PDF" : "仅文本缓存"}`;
    info.append(title, project, meta);
    const actions = document.createElement("div");
    actions.className = "storage-item-actions";
    const open = document.createElement("button");
    open.type = "button";
    open.className = "secondary-button";
    open.textContent = item.has_pdf ? "打开 PDF" : "打开目录";
    open.onclick = () => preferencesBridge.openPaperCacheItem(item.project_id, item.digest, preferenceResult);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "secondary-button";
    remove.textContent = "删除";
    remove.setAttribute("aria-label", `删除文献缓存 ${item.canonical_id}`);
    remove.onclick = () => {
      remove.disabled = true;
      preferencesBridge.deletePaperCacheItem(item.project_id, item.digest, preferenceResult);
    };
    actions.append(open, remove);
    row.append(info, actions);
    list.append(row);
  }
}
let paperCacheListRequest = 0;
function loadPaperCacheList() {
  const request = ++paperCacheListRequest;
  if (!$("storage-paper-list") || $("storage-paper-list").hidden) return;
  preferencesBridge?.listPaperCache(raw => {
    if (request === paperCacheListRequest) renderPaperCacheList(raw);
  });
}
function renderFigureCacheList(raw) {
  const result = parseBridgePayload(raw, {ok: false, message: "无法读取配图列表。"});
  const list = $("storage-figure-list");
  list.replaceChildren();
  if (!result.ok || !result.items?.length) {
    const empty = document.createElement("p");
    empty.className = "storage-item-empty";
    empty.textContent = result.ok ? "当前没有论文配图缓存。" : result.message || "无法读取配图列表。";
    list.append(empty);
    return;
  }
  for (const item of result.items) {
    const card = document.createElement("article");
    card.className = "storage-figure-card";
    const image = document.createElement("img");
    image.className = "md-figure-img storage-figure-thumb";
    image.dataset.figureId = item.figure_id;
    image.alt = item.figure_id;
    image.tabIndex = 0;
    image.setAttribute("role", "button");
    image.setAttribute("aria-label", `放大配图 ${item.figure_id}`);
    const badge = document.createElement("span");
    badge.className = `storage-figure-badge${item.referenced === false ? " orphan" : ""}`;
    badge.textContent = item.referenced === false ? "未引用" : item.referenced === true ? "引用中" : "引用状态未知";
    const meta = document.createElement("span");
    meta.className = "storage-item-meta";
    meta.textContent = item.size_text;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "secondary-button";
    remove.textContent = "删除";
    remove.setAttribute("aria-label", `删除配图 ${item.figure_id}`);
    remove.onclick = () => {
      remove.disabled = true;
      figureCache.delete(item.figure_id);
      preferencesBridge.deleteFigureItem(item.figure_id, figureCacheResult);
    };
    card.append(image, badge, meta, remove);
    list.append(card);
  }
  window.fireflyHydrateFigures(list);
}
let figureCacheListRequest = 0;
function loadFigureCacheList() {
  const request = ++figureCacheListRequest;
  if (!$("storage-figure-list") || $("storage-figure-list").hidden) return;
  preferencesBridge?.listFigures(raw => {
    if (request === figureCacheListRequest) renderFigureCacheList(raw);
  });
}
function refreshStorageLists() {
  loadPaperCacheList();
  loadFigureCacheList();
}
function figureCacheResult(raw) {
  figureCache.clear();
  preferenceResult(raw);
}
function preferenceResult(raw) {
  const result = parseBridgePayload(raw, {ok: false, message: "偏好设置返回数据无效。"});
  if (result.preferences) applyPreferences(result.preferences);
  else if (!result.ok) applyVisualPreferences(preferencesState);
  $("preferences-status").textContent = result.message;
  $("preferences-status").dataset.tone = result.ok ? "success" : "error";
  refreshStorageLists();
}
function codeSettingsStatus(message, tone = "") {
  const status = $("code-settings-status");
  if (!status) return;
  status.textContent = message || "";
  status.dataset.tone = tone;
}
function saveCodeSetting(key, value) {
  const done = raw => {
    const result = parseBridgePayload(raw, {ok: false, message: "编程设置保存失败。"});
    if (result.preferences) applyPreferences(result.preferences);
    codeSettingsStatus(result.message, result.ok ? "success" : "error");
  };
  if (typeof preferencesBridge?.setCodeSettings === "function") {
    preferencesBridge.setCodeSettings(JSON.stringify({[key]: value}), done);
  } else if (typeof preferencesBridge?.setValue === "function") {
    preferencesBridge.setValue(key, String(value), done);
  } else {
    codeSettingsStatus("当前环境不支持保存编程设置。", "error");
  }
}
function updateRandomIntervalControls(source = "", {commit = false} = {}) {
  const minInput = $("avatar-screen-interval-min");
  const maxInput = $("avatar-screen-interval-max");
  const random = $("avatar-screen-random-interval");
  if (!minInput || !maxInput || !random) return;
  const parse = value => /^\d+$/.test(value.trim()) ? Number(value.trim()) : null;
  let min = parse(minInput.value);
  let max = parse(maxInput.value);
  if (!commit) {
    if (min === null || max === null || min < 20 || min > 1800 || max < 20 || max > 1800) return;
  } else {
    min = Math.max(20, Math.min(1800, min ?? 120));
    max = Math.max(20, Math.min(1800, max ?? 600));
    if (source === "min" && min > max) max = min;
    if (source === "max" && max < min) min = max;
    if (min > max) max = min;
    minInput.value = String(min);
    maxInput.value = String(max);
  }
  $("avatar-screen-random-range").hidden = !random.checked;
  $("avatar-screen-interval").disabled = random.checked;
  const preview = min < 60
    ? `每次在 ${min}–${max} 秒之间随机触发`
    : `每次在 ${min}–${max} 秒（约 ${Math.round(min / 60)}–${Math.round(max / 60)} 分钟）之间随机触发`;
  $("avatar-screen-random-preview").textContent = preview;
}
function renderAvatarCompanionModel() {
  const label = $("avatar-screen-model-label");
  const follow = $("avatar-screen-model-follow");
  if (!label || !settingsState) return;
  const selections = settingsState.selections || {};
  const explicit = selections.companion;
  const findModel = (profile, modelId) =>
    (profile?.models || []).find(item => item.id === modelId);
  if (explicit?.model) {
    const profile = (settingsState.profiles || []).find(item => item.id === explicit.profile_id);
    const entry = findModel(profile, explicit.model);
    label.textContent = profile
      ? entry?.supports_vision === false
        ? `${profile.name} · ${explicit.model}（该模型仅支持纯文本，无法看屏，建议切换支持视觉的模型）`
        : `${profile.name} · ${explicit.model}`
      : `互动模型提供商不可用 · ${explicit.model}`;
    follow.hidden = false;
    return;
  }
  const chat = selections.chat;
  const profile = (settingsState.profiles || []).find(item => item.id === chat?.profile_id);
  const entry = findModel(profile, chat?.model);
  if (chat?.model && profile && entry?.supports_vision === false) {
    const fastModelRank = id => {
      if (/(?:^|[-_/.@])(xhigh|high|thinking|reasoner|pro|opus|embed|embedding|rerank|whisper|tts|audio|image|vision|dall|sora|veo)(?:$|[-_/.@0-9])/i.test(id)) return 99;
      if (/(?:^|[-_/.@])flash(?:$|[-_/.@0-9])/i.test(id)) return 0;
      if (/(?:^|[-_/.@])mini(?:$|[-_/.@0-9])/i.test(id)) return 1;
      if (/(?:^|[-_/.@])lite(?:$|[-_/.@0-9])/i.test(id)) return 2;
      if (/(?:^|[-_/.@])haiku(?:$|[-_/.@0-9])/i.test(id)) return 3;
      return 99;
    };
    const visionModel = (profile.models || [])
      .filter(item => item?.supports_vision === true)
      .sort((a, b) => fastModelRank(a.id) - fastModelRank(b.id) || a.id.toLowerCase().localeCompare(b.id.toLowerCase()))[0];
    label.textContent = visionModel
      ? `跟随对话模型（${chat.model} 仅支持纯文本，已自动改用视觉模型：${profile.name} · ${visionModel.id}）`
      : `跟随对话模型（当前：${profile.name} · ${chat.model}，仅支持纯文本，无法看屏）`;
  } else {
    label.textContent = chat?.model && profile
      ? `跟随对话模型（当前：${profile.name} · ${chat.model}）`
      : "跟随对话模型（未配置对话模型）";
  }
  follow.hidden = true;
}
function focusSettingsTitle() {
  $("settings-title")?.focus({preventScroll: true});
}
function setSettingsPage(section) {
  closeFireflyThemePopover();
  const titles = {general: "常规", models: "模型服务", search: "联网搜索", usage: "Token 统计", chat: "聊天模式", writing: "写作模式", code: "编程模式", avatar: "桌面角色", voice: "语音合成", storage: "数据与存储"};
  for (const [key, id] of Object.entries({general: "general-settings", models: "provider-home", search: "search-settings", usage: "usage-settings", chat: "chat-settings", writing: "writing-settings", code: "code-settings", avatar: "avatar-settings", voice: "voice-settings", storage: "storage-settings"})) {
    $(id).hidden = key !== section;
  }
  $("settings-form").hidden = true;
  $("settings-back").hidden = true;
  $("settings-title").textContent = titles[section];
  $("preferences-status").hidden = ["models", "search", "usage", "writing", "code", "voice"].includes(section);
  $("preferences-status").textContent = "";
  if ($("code-settings-status") && section !== "code") $("code-settings-status").textContent = "";
  if (section === "chat") window.FireflyMemory?.openChat();
  else window.FireflyMemory?.closeChat();
  if (section === "chat" || section === "writing" || section === "code") refreshArchived(section);
  if (section === "avatar") renderAvatarCompanionModel();
  document.querySelectorAll("[data-settings-section]").forEach(button => {
    if (button.dataset.settingsSection === section) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  focusSettingsTitle();
}
function selectSettingsSection(section) {
  if (section === "models") { showProviders(); return; }
  if (!$("settings-form").hidden) rememberApiDraft();
  cancelSettingsRequest();
  setSettingsPage(section);
  if (section === "usage") window.usageUI?.open();
  if (section === "voice") window.FireflyVoice?.openSettings?.();
  if (section === "search" && settingsState?.search) {
    renderSearchSettings();
    searchStatus("");
    refreshSearchQuota(searchPayload(), false);
  }
  if (section === "avatar") {
    window.FireflyAvatarSettings?.open?.();
    preferencesBridge.snapshot(raw => {
      applyPreferences(raw);
      refreshWatchableWindows();
      if (!updateAutoChecked && preferencesState.auto_update_check !== false) {
        updateAutoChecked = true;
        setTimeout(() => startUpdateCheck({silent: true}), 1500);
      }
    });
    renderAvatarCompanionModel();
  }
  if (section === "storage") {
    preferencesBridge.snapshot(raw => {
      applyPreferences(raw);
      refreshStorageLists();
    });
  }
  if (section === "writing" && settingsState?.literature) {
    renderLiteratureSettings();
    literatureStatus("");
  }
}
if ($("theme-select")) $("theme-select").onchange = () => preferencesBridge.setValue("theme", $("theme-select").value, preferenceResult);
$("rendering-mode-select").onchange = () => preferencesBridge.setValue("rendering_mode", $("rendering-mode-select").value, preferenceResult);
function closeFireflyThemePopover() {
  const popover = $("firefly-theme-popover");
  const trigger = $("firefly-theme-trigger");
  if (!popover) return;
  popover.hidden = true;
  trigger?.setAttribute("aria-expanded", "false");
}
function selectFireflyTheme(themeId) {
  const next = {
    ...preferencesState,
    firefly_theme: normalizeFireflyTheme(themeId),
    color_preset: "firefly",
    custom_accent: "",
    custom_code: "",
    custom_bg: preferencesState.custom_bg || "",
  };
  // Preview through the same snapshot guard, keeping preferencesState confirmed for rollback.
  applyVisualPreferences(next);
  saveThemeColors(next);
  closeFireflyThemePopover();
}
document.querySelectorAll("[data-theme-choice]").forEach(button => {
  button.onclick = () => selectFireflyTheme(button.dataset.themeChoice);
});
const fireflyThemeTrigger = $("firefly-theme-trigger");
if (fireflyThemeTrigger) {
  fireflyThemeTrigger.onclick = event => {
    event.stopPropagation();
    const popover = $("firefly-theme-popover");
    if (!popover) return;
    popover.hidden = !popover.hidden;
    fireflyThemeTrigger.setAttribute("aria-expanded", String(!popover.hidden));
  };
  document.addEventListener("pointerdown", event => {
    const popover = $("firefly-theme-popover");
    if (popover && !popover.hidden && !popover.contains(event.target) && !fireflyThemeTrigger.contains(event.target)) {
      closeFireflyThemePopover();
    }
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") closeFireflyThemePopover();
  });
}
function saveThemeColors(prefs) {
  preferencesBridge?.setThemeColors(JSON.stringify({
    firefly_theme: prefs.firefly_theme || currentFireflyTheme(),
    color_preset: prefs.color_preset || "firefly",
    custom_accent: prefs.custom_accent || "",
    custom_code: prefs.custom_code || "",
    custom_bg: prefs.custom_bg || "",
  }), preferenceResult);
}
document.querySelectorAll("[data-color-preset]").forEach(button => {
  button.onclick = () => saveThemeColors({
    ...preferencesState,
    color_preset: button.dataset.colorPreset,
    custom_accent: "",
    custom_code: "",
  });
});
for (const key of ["accent", "code", "bg"]) {
  const input = $(`custom-${key}-color`);
  if (!input) continue;
  input.oninput = () => {
    const next = {
      ...preferencesState,
      ...(key !== "bg" ? {color_preset: "custom"} : {}),
      [`custom_${key}`]: input.value.toLowerCase(),
    };
    if ($(`custom-${key}-hex`)) $(`custom-${key}-hex`).textContent = input.value.toLowerCase();
    if (key === "bg" && $("clear-custom-bg")) $("clear-custom-bg").hidden = false;
    if ($("reset-theme-colors")) $("reset-theme-colors").hidden = false;
    applyThemePalette(next);
  };
  input.onchange = () => saveThemeColors({
    ...preferencesState,
    ...(key !== "bg" ? {color_preset: "custom"} : {}),
    [`custom_${key}`]: input.value.toLowerCase(),
  });
}
if ($("clear-custom-bg")) $("clear-custom-bg").onclick = () =>
  saveThemeColors({...preferencesState, custom_bg: ""});
if ($("reset-theme-colors")) $("reset-theme-colors").onclick = () =>
  preferencesBridge?.resetThemeColors(preferenceResult);
if ($("font-size")) {
  $("font-size").oninput = () => applyFontSize($("font-size").value);
  $("font-size").onchange = () => preferencesBridge.setValue("font_size", String($("font-size").value), preferenceResult);
}
if ($("font-size-reset")) {
  $("font-size-reset").onclick = () => {
    applyFontSize(15);
    preferencesBridge.setValue("font_size", "15", preferenceResult);
  };
}
if ($("theme-toggle")) $("theme-toggle").onclick = () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  preferencesBridge?.setValue("theme", next, raw => applyPreferences(parseBridgePayload(raw)?.preferences));
};
$("start-mode").onchange = () => preferencesBridge.setValue("start_mode", $("start-mode").value, preferenceResult);
$("send-key").onchange = () => preferencesBridge.setValue("send_key", $("send-key").value, preferenceResult);
$("followup-mode").onchange = event => preferencesBridge.setValue("followup_mode", event.target.value, preferenceResult);
if ($("chat-expression-frequency")) {
  $("chat-expression-frequency").onchange = () =>
    preferencesBridge.setValue("chat_expression_frequency", $("chat-expression-frequency").value, preferenceResult);
}
const codeSettingControls = {
  "pref-code-default-mode": "code_default_mode",
  "pref-code-permission-mode": "code_permission_mode",
  "pref-code-protect-sensitive": "code_protect_sensitive_files",
  "pref-code-default-web-search": "code_default_web_search",
  "pref-code-subagents": "code_subagents_enabled",
  "pref-code-rubric": "code_rubric_enabled",
  "pref-code-load-agents-md": "code_load_agents_md",
  "pref-code-discover-skills": "code_discover_workspace_skills",
};
for (const [id, key] of Object.entries(codeSettingControls)) {
  const control = $(id);
  if (!control) continue;
  control.onchange = () => saveCodeSetting(key, control.type === "checkbox" ? control.checked : control.value);
}
$("avatar-on-top").onchange = () => preferencesBridge.setAvatarOnTop($("avatar-on-top").checked, preferenceResult);
if ($("avatar-mirror-mode")) $("avatar-mirror-mode").onchange = () => preferencesBridge.setAvatarMirrorMode($("avatar-mirror-mode").value, preferenceResult);
$("avatar-size").oninput = () => { $("avatar-size-value").textContent = `${$("avatar-size").value} px`; };
$("avatar-size").onchange = () => preferencesBridge.resizeAvatar(Number($("avatar-size").value), preferenceResult);
$("avatar-game-mode").onchange = () => preferencesBridge.setAvatarManualGameMode($("avatar-game-mode").checked, preferenceResult);
function updateGameFpsLabel() {
  const slider = $("avatar-game-fps");
  const fps = slider.value === slider.max ? 0 : slider.valueAsNumber;
  const label = fps === 0 ? "不限帧" : `${fps} FPS${fps === 10 ? "（默认）" : ""}`;
  $("avatar-game-fps-value").textContent = label;
  slider.setAttribute("aria-valuetext", label);
  return fps;
}
$("avatar-game-fps").oninput = updateGameFpsLabel;
$("avatar-game-fps").onchange = () => preferencesBridge.setAvatarGameFps(updateGameFpsLabel(), preferenceResult);
function formatAvatarFollowRange(range) {
  if (range === -1) return "全屏跟随";
  if (!range || range <= 0) return "仅角色内（默认）";
  return `周围 +${range} px`;
}
function avatarFollowRangeFromSlider(value) {
  const num = Number(value);
  if (!Number.isFinite(num) || num <= 0) return 0;
  return num >= 1550 ? -1 : Math.min(1500, Math.round(num));
}
if ($("avatar-mouse-follow-range")) {
  $("avatar-mouse-follow-range").oninput = () => {
    const range = avatarFollowRangeFromSlider($("avatar-mouse-follow-range").value);
    if ($("avatar-mouse-follow-range-value")) {
      $("avatar-mouse-follow-range-value").textContent = formatAvatarFollowRange(range);
    }
  };
  $("avatar-mouse-follow-range").onchange = () => {
    const range = avatarFollowRangeFromSlider($("avatar-mouse-follow-range").value);
    preferencesBridge?.setAvatarMouseFollowRange?.(range, preferenceResult);
  };
}
$("reset-avatar").onclick = () => preferencesBridge.resetAvatarPosition(preferenceResult);
const OVERLAY_HOTKEY_CODE_MAP = {
  Insert: "Insert", Delete: "Delete", Home: "Home", End: "End",
  PageUp: "PageUp", PageDown: "PageDown", Pause: "Pause", ScrollLock: "ScrollLock",
  Backquote: "`", Minus: "-", Equal: "=", BracketLeft: "[", BracketRight: "]",
  Semicolon: ";", Quote: "'", Comma: ",", Period: ".", Slash: "/",
};
const OVERLAY_HOTKEY_SOLO_KEYS = new Set([
  "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12", "Pause", "ScrollLock",
]);
function overlayHotkeyFromEvent(event) {
  const code = String(event.code || "");
  let mainKey = "";
  if (/^Key[A-Z]$/.test(code)) mainKey = code.slice(3);
  else if (/^Digit[0-9]$/.test(code)) mainKey = code.slice(5);
  else if (/^F([1-9]|1[0-2])$/.test(code)) mainKey = code;
  else if (OVERLAY_HOTKEY_CODE_MAP[code]) mainKey = OVERLAY_HOTKEY_CODE_MAP[code];
  else return {error: "不支持该按键，请使用字母、数字、符号或 F1–F12。"};
  const mods = [];
  if (event.ctrlKey) mods.push("Ctrl");
  if (event.altKey) mods.push("Alt");
  if (event.shiftKey) mods.push("Shift");
  if (!OVERLAY_HOTKEY_SOLO_KEYS.has(mainKey) && !event.ctrlKey && !event.altKey) {
    return {error: "普通按键需配合 Ctrl 或 Alt 使用，或直接使用 F1–F12 功能键。"};
  }
  const spec = [...mods, mainKey].join("+");
  if (spec === "Alt+F4" || spec === "Ctrl+Alt+Delete") {
    return {error: `不能使用系统保留快捷键（${spec}）。`};
  }
  return {spec};
}
if ($("avatar-overlay-click-through")) {
  $("avatar-overlay-click-through").onchange = () => {
    preferencesBridge?.setOverlaySettings?.(JSON.stringify({
      click_through: $("avatar-overlay-click-through").checked,
    }), preferenceResult);
  };
}
if ($("avatar-overlay-opacity")) {
  $("avatar-overlay-opacity").oninput = () => {
    if ($("avatar-overlay-opacity-value")) {
      $("avatar-overlay-opacity-value").textContent = `${$("avatar-overlay-opacity").value}%`;
    }
  };
  $("avatar-overlay-opacity").onchange = () => {
    preferencesBridge?.setOverlaySettings?.(JSON.stringify({
      opacity: Number($("avatar-overlay-opacity").value),
    }), preferenceResult);
  };
}
if ($("avatar-overlay-hotkey")) {
  const hotkeyInput = $("avatar-overlay-hotkey");
  const defaultPlaceholder = hotkeyInput.placeholder;
  hotkeyInput.onfocus = () => {
    hotkeyInput.classList.add("is-recording");
    hotkeyInput.value = "";
    hotkeyInput.placeholder = "请按下组合键（Esc 取消，Backspace 清除）";
  };
  hotkeyInput.onblur = () => {
    hotkeyInput.classList.remove("is-recording");
    hotkeyInput.placeholder = defaultPlaceholder;
    hotkeyInput.value = String(preferencesState.overlay_toggle_hotkey || "");
  };
  hotkeyInput.onkeydown = event => {
    event.preventDefault();
    event.stopPropagation();
    if (["Control", "Shift", "Alt", "Meta"].includes(event.key)) return;
    if (event.key === "Escape" && !event.ctrlKey && !event.altKey && !event.shiftKey) {
      hotkeyInput.blur();
      return;
    }
    if ((event.key === "Backspace" || event.key === "Delete") && !event.ctrlKey && !event.altKey && !event.shiftKey) {
      preferencesBridge?.setOverlaySettings?.(JSON.stringify({hotkey: ""}), raw => {
        preferenceResult(raw);
        hotkeyInput.blur();
      });
      return;
    }
    const parsed = overlayHotkeyFromEvent(event);
    if (parsed.error) {
      settingsStatus(parsed.error, "error");
      avatarSettingsStatus(parsed.error, "error");
      return;
    }
    preferencesBridge?.setOverlaySettings?.(JSON.stringify({hotkey: parsed.spec}), raw => {
      preferenceResult(raw);
      const result = parseBridgePayload(raw, {ok: false});
      if (result.ok) hotkeyInput.blur();
    });
  };
}
if ($("avatar-overlay-hotkey-clear")) {
  $("avatar-overlay-hotkey-clear").onclick = () => {
    preferencesBridge?.setOverlaySettings?.(JSON.stringify({hotkey: ""}), preferenceResult);
  };
}
function saveScreenCompanion() {
  if (!preferencesBridge?.setScreenCompanion || !$("avatar-screen-enabled")) return;
  updateRandomIntervalControls("", {commit: true});
  preferencesBridge.setScreenCompanion(JSON.stringify({
    enabled: $("avatar-screen-enabled").checked,
    mode: $("avatar-screen-mode").value,
    interval: Number($("avatar-screen-interval").value),
    style: $("avatar-screen-style").value,
    bubble_duration: Number($("avatar-screen-bubble-duration").value),
    random_interval: $("avatar-screen-random-interval").checked,
    interval_min: Number($("avatar-screen-interval-min").value),
    interval_max: Number($("avatar-screen-interval-max").value),
    skip_fullscreen: $("avatar-screen-skip-fullscreen").checked,
    ignore: $("avatar-screen-ignore").value,
    memory_mode: $("avatar-screen-memory-mode")?.value || "replies_and_habits",
    live_watch_pace: $("avatar-live-watch-pace")?.value || "normal",
    live_watch_allow_fullscreen: $("avatar-live-watch-fullscreen")?.checked !== false,
    live_watch_max_frames: Number($("avatar-live-watch-max-frames")?.value || 4),
    live_watch_buffer_seconds: Number($("avatar-live-watch-buffer-seconds")?.value || 45),
  }), preferenceResult);
}
if ($("avatar-screen-enabled")) {
  $("avatar-screen-enabled").onchange = saveScreenCompanion;
  $("avatar-screen-mode").onchange = saveScreenCompanion;
  $("avatar-screen-style").onchange = saveScreenCompanion;
  $("avatar-screen-memory-mode").onchange = () => saveScreenCompanion();
  $("avatar-screen-bubble-duration").oninput = () => {
    $("avatar-screen-bubble-duration-value").textContent = `${$("avatar-screen-bubble-duration").value} 秒`;
  };
  $("avatar-screen-bubble-duration").onchange = saveScreenCompanion;
  $("avatar-screen-interval").oninput = () => {
    $("avatar-screen-interval-value").textContent = `${$("avatar-screen-interval").value} 秒`;
  };
  $("avatar-screen-interval").onchange = saveScreenCompanion;
  $("avatar-screen-random-interval").onchange = () => {
    updateRandomIntervalControls("", {commit: true});
    saveScreenCompanion();
  };
  $("avatar-screen-interval-min").oninput = () => updateRandomIntervalControls("min");
  $("avatar-screen-interval-max").oninput = () => updateRandomIntervalControls("max");
  $("avatar-screen-interval-min").onchange = () => {
    updateRandomIntervalControls("min", {commit: true});
    saveScreenCompanion();
  };
  $("avatar-screen-interval-max").onchange = () => {
    updateRandomIntervalControls("max", {commit: true});
    saveScreenCompanion();
  };
  $("avatar-screen-skip-fullscreen").onchange = saveScreenCompanion;
  $("avatar-screen-ignore").onchange = saveScreenCompanion;
  $("avatar-screen-now").onclick = () => preferencesBridge?.triggerScreenCompanionNow?.(preferenceResult);
}
function liveWatchState() {
  return preferencesState.live_watch_state && typeof preferencesState.live_watch_state === "object"
    ? preferencesState.live_watch_state : {
      active: false, paused: false, pace: "normal", scope: "screen", locked_hwnd: 0,
      locked_title: "", locked_process: "", buffered_frames: 0, span_seconds: 0,
      privacy_paused: false, window_missing: false, storyline_count: 0, allow_fullscreen: true,
    };
}
function renderLiveWatchState(state = liveWatchState()) {
  const dot = $("avatar-live-watch-dot");
  const status = $("avatar-live-watch-status");
  const toggle = $("avatar-live-watch-toggle");
  const pause = $("avatar-live-watch-pause");
  const bar = $("avatar-live-watch-bar");
  if (bar) {
    bar.checked = state?.bar_visible !== false;
    bar.disabled = preferencesState.desktop_available !== true;
  }
  if (!dot || !status || !toggle || !pause) {
    window.FireflyAvatarSettings?.syncSummaries?.(preferencesState, state);
    return;
  }
  if ($("avatar-live-watch-pace") && ["quiet", "normal", "lively"].includes(state?.pace)) {
    $("avatar-live-watch-pace").value = state.pace;
  }
  if ($("avatar-live-watch-fullscreen") && typeof state?.allow_fullscreen === "boolean") {
    $("avatar-live-watch-fullscreen").checked = state.allow_fullscreen;
  }
  if ($("avatar-live-watch-target") && state?.active === true && state?.scope === "screen") {
    $("avatar-live-watch-target").value = "screen";
  }
  const active = state?.active === true;
  const paused = state?.paused === true;
  const privacyPaused = state?.privacy_paused === true;
  dot.className = `live-watch-dot${active ? " is-active" : ""}${paused ? " is-paused" : ""}${privacyPaused ? " is-privacy" : ""}`;
  if (privacyPaused) status.textContent = "隐私窗口回避中";
  else if (!active) status.textContent = "未开启";
  else if (paused) status.textContent = "已暂停";
  else if (state.window_missing) status.textContent = "等待目标窗口恢复";
  else if (state.capture_unavailable) status.textContent = "暂未收到有效画面，正在等待窗口恢复";
  else if (state.scope === "window") {
    const title = state.locked_title || state.locked_process || "已锁定窗口";
    status.textContent = `实时陪看中 · 锁定窗口：${title}`;
  } else {
    status.textContent = `实时陪看中 · 全屏 · 已缓冲 ${Number(state.buffered_frames) || 0} 帧`;
  }
  toggle.textContent = active ? "停止陪看" : "开启实时陪看";
  toggle.disabled = preferencesState.desktop_available !== true;
  pause.hidden = !active;
  pause.textContent = paused ? "继续" : "暂停";
  pause.disabled = preferencesState.desktop_available !== true;
  $("avatar-live-watch-card")?.classList.toggle("is-active", active);
  $("avatar-live-watch-card")?.classList.toggle("is-paused", paused);
  $("avatar-live-watch-card")?.classList.toggle("is-privacy", privacyPaused);
  window.FireflyAvatarSettings?.syncSummaries?.(preferencesState, state);
}
function selectedLiveWatchTarget() {
  const value = $("avatar-live-watch-target")?.value || "screen";
  if (!value.startsWith("window:")) return {scope: "screen", locked_hwnd: 0, locked_title: "", locked_process: ""};
  const hwnd = Number(value.slice(7));
  const item = liveWatchWindows.find(window => Number(window.hwnd) === hwnd);
  const state = liveWatchState();
  return {
    scope: "window",
    locked_hwnd: Number.isInteger(hwnd) && hwnd >= 0 ? hwnd : 0,
    locked_title: item?.title || (state.locked_hwnd === hwnd ? state.locked_title : ""),
    locked_process: item?.process_name || (state.locked_hwnd === hwnd ? state.locked_process : ""),
  };
}
function startLiveWatchFromControls(callback = preferenceResult) {
  if (!preferencesBridge?.startLiveWatch) return;
  const target = selectedLiveWatchTarget();
  preferencesBridge.startLiveWatch(JSON.stringify({
    ...target,
    pace: $("avatar-live-watch-pace")?.value || "normal",
    allow_fullscreen: $("avatar-live-watch-fullscreen")?.checked !== false,
  }), callback);
}
function refreshWatchableWindows() {
  if (!preferencesBridge?.listWatchableWindows) return;
  const select = $("avatar-live-watch-target");
  if (!select) return;
  const previous = select.value || "screen";
  preferencesBridge.listWatchableWindows(raw => {
    const result = parseBridgePayload(raw, {ok: false, windows: []});
    liveWatchWindows = Array.isArray(result.windows) ? result.windows : [];
    const state = liveWatchState();
    const lockedValue = state.scope === "window" && state.locked_hwnd
      ? `window:${state.locked_hwnd}` : "";
    const values = new Map(liveWatchWindows
      .filter(item => item && item.hwnd != null)
      .map(item => [`window:${item.hwnd}`, item]));
    if (lockedValue && !values.has(lockedValue)) {
      liveWatchWindows.push({
        hwnd: state.locked_hwnd, title: state.locked_title || "已锁定窗口",
        process_name: state.locked_process || "", display_label: state.locked_title || "已锁定窗口",
        is_fullscreen: false, is_minimized: false,
      });
    }
    select.replaceChildren(new Option("整个屏幕（自动跟随当前窗口）", "screen"));
    for (const item of liveWatchWindows) {
      if (item == null || item.hwnd == null) continue;
      const option = new Option(
        item.display_label || item.title || item.process_name || `窗口 ${item.hwnd}`,
        `window:${item.hwnd}`,
      );
      option.disabled = item.is_minimized === true;
      select.append(option);
    }
    const preferred = [previous, lockedValue, "screen"].find(value => value && [...select.options].some(option => option.value === value));
    select.value = preferred || "screen";
  });
}
window.FireflyAvatarSettings?.setOnTabChange?.(tab => {
  if (tab === "live-watch") refreshWatchableWindows();
});
if ($("avatar-live-watch-refresh-windows")) $("avatar-live-watch-refresh-windows").onclick = refreshWatchableWindows;
if ($("avatar-live-watch-toggle")) $("avatar-live-watch-toggle").onclick = () => {
  if (liveWatchState().active) preferencesBridge?.stopLiveWatch?.(preferenceResult);
  else startLiveWatchFromControls();
};
if ($("avatar-live-watch-target")) $("avatar-live-watch-target").onchange = () => {
  if (liveWatchState().active) startLiveWatchFromControls();
};
if ($("avatar-live-watch-pause")) $("avatar-live-watch-pause").onclick = () => {
  const state = liveWatchState();
  preferencesBridge?.setLiveWatchPaused?.(!state.paused, preferenceResult);
};
if ($("avatar-live-watch-bar")) $("avatar-live-watch-bar").onchange = event => {
  preferencesBridge.setLiveWatchBarVisible(event.target.checked, preferenceResult);
};
if ($("avatar-live-watch-pace")) $("avatar-live-watch-pace").onchange = saveScreenCompanion;
if ($("avatar-live-watch-fullscreen")) $("avatar-live-watch-fullscreen").onchange = saveScreenCompanion;
if ($("avatar-live-watch-max-frames")) {
  $("avatar-live-watch-max-frames").oninput = () => {
    $("avatar-live-watch-max-frames-value").textContent = `${$("avatar-live-watch-max-frames").value} 帧`;
  };
  $("avatar-live-watch-max-frames").onchange = saveScreenCompanion;
}
if ($("avatar-live-watch-buffer-seconds")) {
  $("avatar-live-watch-buffer-seconds").oninput = () => {
    $("avatar-live-watch-buffer-seconds-value").textContent = `${$("avatar-live-watch-buffer-seconds").value} 秒`;
  };
  $("avatar-live-watch-buffer-seconds").onchange = saveScreenCompanion;
}
$("avatar-screen-model-pick").onclick = () => openProviderModelPicker("companion", $("avatar-screen-model-pick"));
$("avatar-screen-model-follow").onclick = () => {
  if (settingsBusy || !settingsBridge?.clearModel) return;
  settingsLoading(true);
  settingsBridge.clearModel("companion", raw => {
    settingsLoading(false);
    const result = parseBridgePayload(raw, {ok: false, message: "清除模型失败。"});
    if (result.ok) {
      settingsState = result.settings;
      renderAvatarCompanionModel();
      renderProviders();
    }
    settingsStatus(result.message, result.ok ? "success" : "error");
    avatarSettingsStatus(result.message, result.ok ? "success" : "error");
  });
};
$("open-data-folder").onclick = () => preferencesBridge.openDataFolder(preferenceResult);
if ($("storage-auto-clean")) {
  $("storage-auto-clean").onchange = () =>
    preferencesBridge.setAutoCleanCache($("storage-auto-clean").checked, preferenceResult);
}
if ($("storage-cache-limit")) {
  $("storage-cache-limit").onchange = () =>
    preferencesBridge.setValue("paper_cache_limit_mb", $("storage-cache-limit").value, preferenceResult);
}
if ($("clear-paper-cache")) {
  $("clear-paper-cache").onclick = () => preferencesBridge.clearPaperCache(preferenceResult);
}
if ($("toggle-paper-cache-list")) {
  $("toggle-paper-cache-list").onclick = () => {
    const list = $("storage-paper-list");
    list.hidden = !list.hidden;
    $("toggle-paper-cache-list").textContent = list.hidden ? "查看列表" : "收起列表";
    $("toggle-paper-cache-list").setAttribute("aria-expanded", String(!list.hidden));
    loadPaperCacheList();
  };
}
if ($("open-paper-cache-folder")) {
  $("open-paper-cache-folder").onclick = () => preferencesBridge.openPaperCacheFolder(preferenceResult);
}
if ($("clear-orphan-figures")) {
  $("clear-orphan-figures").onclick = () => {
    preferencesBridge.clearFigures(true, figureCacheResult);
  };
}
if ($("clear-all-figures")) {
  $("clear-all-figures").onclick = () => {
    preferencesBridge.clearFigures(false, figureCacheResult);
  };
}
if ($("toggle-figure-cache-list")) {
  $("toggle-figure-cache-list").onclick = () => {
    const list = $("storage-figure-list");
    list.hidden = !list.hidden;
    $("toggle-figure-cache-list").textContent = list.hidden ? "查看配图" : "收起配图";
    $("toggle-figure-cache-list").setAttribute("aria-expanded", String(!list.hidden));
    loadFigureCacheList();
  };
}
if ($("open-figures-folder")) {
  $("open-figures-folder").onclick = () => preferencesBridge.openFiguresFolder(preferenceResult);
}
document.querySelectorAll("[data-settings-section]").forEach(button => {
  button.onclick = () => selectSettingsSection(button.dataset.settingsSection);
});

function settingsStatus(message, tone = "") {
  for (const id of ["settings-status", "provider-status"]) {
    $(id).textContent = message;
    $(id).dataset.tone = tone;
  }
}
function avatarSettingsStatus(message, tone = "") {
  const status = $("preferences-status");
  if (!status) return;
  status.textContent = message;
  status.dataset.tone = tone;
  status.hidden = false;
}
function searchStatus(message, tone = "") {
  $("search-status").textContent = message;
  $("search-status").dataset.tone = tone;
}
function resetSearchKey(provider) {
  $(`search-${provider}-key`).value = "";
  $(`search-${provider}-key`).type = "password";
  $(`search-${provider}-toggle`).textContent = "显示";
  $(`search-${provider}-toggle`).setAttribute("aria-pressed", "false");
}
function resetSearchKeys() {
  for (const provider of ["keenable", "tavily"]) {
    searchClearKeys[provider] = false;
    resetSearchKey(provider);
  }
}
function renderSearchKey(provider) {
  const saved = settingsState?.search?.[provider];
  const clear = searchClearKeys[provider];
  const input = $(`search-${provider}-key`);
  const badge = $(`search-${provider}-badge`);
  const enteredKey = input.value.trim();
  badge.textContent = clear ? "待清除（保存后生效）" : enteredKey ? "新密钥待保存" :
    ({saved: "已保存密钥", env: "环境变量", none: "未配置"}[saved?.key_source] || "未配置");
  badge.dataset.configured = String(Boolean(!clear && (saved?.has_key || enteredKey)));
  input.placeholder = clear ? "保存后清除本地密钥" : saved?.has_key ? "已有密钥，留空保持不变" : "输入 API 密钥";
  $(`search-${provider}-clear`).disabled = settingsBusy || clear || saved?.key_source !== "saved";
  renderSearchQuotaControl(provider);
}
function renderSearchQuota(provider, value) {
  const state = searchQuotaState[provider] = value;
  const element = $(`search-${provider}-quota`);
  if (!element) return;
  const text = state.status === "loading" ? "查询中…" :
    state.status === "ok" ? state.summary :
    state.status === "unconfigured" ? "未配置密钥" :
    state.status === "error" ? (state.message || "查询失败") : "未查询";
  element.textContent = text;
  element.dataset.tone = state.status === "ok" ? "ok" :
    state.status === "error" ? "error" : "muted";
  element.title = state.fetched_at ? `${text}\n更新时间：${state.fetched_at}` : text;
  renderSearchQuotaControl(provider);
}
function renderSearchQuotaControl(provider) {
  const saved = settingsState?.search?.[provider];
  const clear = searchClearKeys[provider];
  const input = $(`search-${provider}-key`);
  const button = $(`search-${provider}-quota-refresh`);
  if (!button || !input) return;
  button.disabled = settingsBusy || searchQuotaState[provider].status === "loading" ||
    (!clear && !saved?.has_key && !input.value.trim());
}
function invalidateSearchQuota(provider) {
  settingsBridge?.cancelSearchQuota();
  for (const name of ["keenable", "tavily"]) {
    if (name === provider || searchQuotaState[name].status === "loading") {
      renderSearchQuota(name, {status: "idle"});
    }
  }
}
function refreshSearchQuota(raw = searchPayload(), force = false, providers = ["keenable", "tavily"]) {
  if (!settingsBridge) return;
  const payload = parseBridgePayload(raw, {});
  payload.providers = providers;
  for (const provider of ["keenable", "tavily"]) {
    if (!providers.includes(provider) && searchQuotaState[provider].status === "loading") {
      renderSearchQuota(provider, {status: "idle"});
    }
  }
  for (const provider of providers) renderSearchQuota(provider, {status: "loading"});
  settingsBridge.refreshSearchQuota(JSON.stringify(payload), force);
}
function renderSearchSettings() {
  const search = settingsState.search;
  resetSearchKeys();
  $("search-enabled").checked = search.enabled;
  $("search-strategy").value = search.strategy;
  $("search-fallback-bing").checked = search.fallback_bing;
  $("search-keenable-mode").value = search.keenable.mode;
  $("search-tavily-depth").value = search.tavily.search_depth;
  for (const provider of ["keenable", "tavily"]) renderSearchKey(provider);
}
function searchPayload() {
  return JSON.stringify({
    enabled: $("search-enabled").checked,
    strategy: $("search-strategy").value,
    fallback_bing: $("search-fallback-bing").checked,
    keenable: {api_key: $("search-keenable-key").value, clear_key: searchClearKeys.keenable, mode: $("search-keenable-mode").value},
    tavily: {api_key: $("search-tavily-key").value, clear_key: searchClearKeys.tavily, search_depth: $("search-tavily-depth").value},
  });
}
for (const provider of ["keenable", "tavily"]) {
  $(`search-${provider}-toggle`).onclick = () => {
    const input = $(`search-${provider}-key`);
    const visible = input.type === "password";
    input.type = visible ? "text" : "password";
    $(`search-${provider}-toggle`).textContent = visible ? "隐藏" : "显示";
    $(`search-${provider}-toggle`).setAttribute("aria-pressed", String(visible));
  };
  $(`search-${provider}-clear`).onclick = () => {
    searchClearKeys[provider] = true;
    resetSearchKey(provider);
    invalidateSearchQuota(provider);
    renderSearchKey(provider);
    searchStatus("保存后清除本地密钥；环境变量中的密钥仍然有效。");
  };
  $(`search-${provider}-key`).oninput = () => {
    searchClearKeys[provider] = false;
    invalidateSearchQuota(provider);
    renderSearchKey(provider);
  };
  $(`search-${provider}-quota-refresh`).onclick = () => {
    refreshSearchQuota(searchPayload(), true, [provider]);
  };
}
$("search-keenable-mode").addEventListener("change", () => invalidateSearchQuota("keenable"));
$("search-settings").addEventListener("input", () => searchStatus("有未保存的更改。"));
$("save-search").onclick = () => {
  if (settingsBusy) return;
  settingsLoading(true);
  settingsBridge.saveSearch(searchPayload(), raw => {
    settingsLoading(false);
    const result = parseBridgePayload(raw, {ok: false, message: "保存搜索设置失败。"});
    if (result.ok) {
      settingsState = result.settings;
      renderSearchSettings();
      if ($("settings-dialog").open) refreshSearchQuota(searchPayload(), false);
    }
    searchStatus(result.message, result.ok ? "success" : "error");
  });
};
$("test-search").onclick = () => {
  if (settingsBusy) return;
  settingsOperation = "search_test";
  settingsLoading(true);
  searchStatus("正在测试当前搜索设置（最长 20 秒，可取消）…");
  settingsBridge.request("search_test", searchPayload());
};
$("cancel-search").onclick = () => {
  searchStatus("正在取消请求…");
  settingsBridge.cancelRequest();
};
function resetKey() {
  $("api-key").value = "";
  $("api-key").type = "password";
  $("key-visibility").textContent = "显示";
  $("key-visibility").setAttribute("aria-pressed", "false");
}
function literatureStatus(message, tone = "") {
  $("literature-status").textContent = message;
  $("literature-status").dataset.tone = tone;
}
function resetLiteratureKey(id) {
  $(`literature-${id}-key`).value = "";
  $(`literature-${id}-key`).type = "password";
  $(`literature-${id}-toggle`).textContent = "显示";
  $(`literature-${id}-toggle`).setAttribute("aria-pressed", "false");
}
function resetLiteratureKeys() {
  for (const id of Object.keys(literatureProviders)) {
    literatureClearKeys[id] = false;
    resetLiteratureKey(id);
  }
}
function renderLiteratureKey(id) {
  const saved = settingsState?.literature?.[literatureProviders[id]];
  const isEasyScholar = id === "easyscholar";
  const clear = literatureClearKeys[id];
  const input = $(`literature-${id}-key`);
  const badge = $(`literature-${id}-badge`);
  const enteredKey = input.value.trim();
  const emptyLabel = isEasyScholar ? "选填" : "免 Key";
  badge.textContent = clear ? "待清除（保存后生效）" : enteredKey ? "新密钥待保存" :
    ({saved: isEasyScholar ? "已保存" : "已保存密钥", env: "环境变量"}[saved?.key_source] || emptyLabel);
  badge.dataset.configured = String(Boolean(!clear && (saved?.has_key || enteredKey)));
  input.placeholder = clear ? "保存后清除本地密钥" : saved?.has_key ? "已有密钥，留空保持不变" :
    isEasyScholar ? "粘贴 EasyScholar 开放接口 SecretKey" : "选填，不填可免 Key 使用";
  const clearButton = $(`literature-${id}-clear`);
  clearButton.disabled = settingsBusy || clear || saved?.key_source !== "saved";
  if (isEasyScholar) clearButton.hidden = saved?.key_source !== "saved";
}
function renderLiteratureSettings() {
  const literature = settingsState.literature;
  const es = literature.easyscholar || {};
  resetLiteratureKeys();
  $("literature-enabled").checked = literature.enabled;
  $("literature-source").value = literature.source;
  $("literature-crossref-mailto").value = literature.crossref.mailto;
  $("literature-easyscholar-auto").checked = es.auto_lookup !== false;
  for (const id of Object.keys(literatureProviders)) renderLiteratureKey(id);
}
function literaturePayload() {
  const payload = {
    enabled: $("literature-enabled").checked,
    source: $("literature-source").value,
    crossref: {mailto: $("literature-crossref-mailto").value.trim()},
    easyscholar: {
      secret_key: $("literature-easyscholar-key").value.trim(),
      clear_key: Boolean(literatureClearKeys.easyscholar),
      auto_lookup: Boolean($("literature-easyscholar-auto").checked),
    },
  };
  for (const [id, provider] of Object.entries(literatureProviders)) {
    if (id === "easyscholar") continue;
    payload[provider] = {api_key: $(`literature-${id}-key`).value.trim(), clear_key: literatureClearKeys[id]};
  }
  return JSON.stringify(payload);
}
for (const id of Object.keys(literatureProviders)) {
  $(`literature-${id}-toggle`).onclick = () => {
    const input = $(`literature-${id}-key`);
    const visible = input.type === "password";
    input.type = visible ? "text" : "password";
    $(`literature-${id}-toggle`).textContent = visible ? "隐藏" : "显示";
    $(`literature-${id}-toggle`).setAttribute("aria-pressed", String(visible));
  };
  $(`literature-${id}-clear`).onclick = () => {
    literatureClearKeys[id] = true;
    resetLiteratureKey(id);
    renderLiteratureKey(id);
    literatureStatus(id === "easyscholar" ? "有未保存的更改。" : "保存后清除本地密钥；环境变量中的密钥仍然有效。");
  };
  $(`literature-${id}-key`).oninput = () => {
    literatureClearKeys[id] = false;
    renderLiteratureKey(id);
  };
}
$("writing-settings").addEventListener("input", () => literatureStatus("有未保存的更改。"));
$("save-literature").onclick = () => {
  if (settingsBusy) return;
  settingsLoading(true);
  settingsBridge.saveLiterature(literaturePayload(), raw => {
    settingsLoading(false);
    const result = parseBridgePayload(raw, {ok: false, message: "保存文献设置失败。"});
    if (result.ok) {
      settingsState = result.settings;
      renderLiteratureSettings();
    }
    literatureStatus(result.message, result.ok ? "success" : "error");
  });
};
$("test-literature").onclick = () => {
  if (settingsBusy) return;
  settingsOperation = "literature_test";
  settingsLoading(true);
  literatureStatus("正在测试当前文献设置（最长 20 秒，可取消）…");
  settingsBridge.request("literature_test", literaturePayload());
};
$("test-easyscholar").onclick = () => {
  if (settingsBusy) return;
  settingsOperation = "easyscholar_test";
  settingsLoading(true);
  literatureStatus("正在测试 EasyScholar 接口…");
  settingsBridge.request("easyscholar_test", literaturePayload());
};
$("cancel-literature").onclick = () => {
  literatureStatus("正在取消请求…");
  settingsBridge.cancelRequest();
};
const CLI_GUIDE_DEFAULTS = {
  antigravity: {
    display_name: "Antigravity CLI (agy)",
    download_url: "https://antigravity.google/download",
    install_command: "irm https://antigravity.google/cli/install.ps1 | iex",
    login_command: "agy login",
  },
  codex: {
    display_name: "Codex CLI (codex)",
    download_url: "https://developers.openai.com/codex/cli",
    install_command: "npm install -g @openai/codex",
    login_command: "codex login",
  },
};
let cliGuideSeq = 0;
let cliGuideState = null;
function isLocalCliProvider(provider) {
  return provider === "antigravity" || provider === "codex";
}
function renderCliGuide(info) {
  const card = $("api-cli-guide");
  if (!card) return;
  const provider = $("api-provider")?.value || "";
  if (!isLocalCliProvider(provider)) {
    card.hidden = true;
    cliGuideState = null;
    return;
  }
  const fallback = CLI_GUIDE_DEFAULTS[provider] || {};
  const data = {...fallback, ...(info || {}), provider};
  cliGuideState = data;
  card.hidden = false;
  const checking = Boolean(data.checking);
  const installed = Boolean(data.installed);
  card.dataset.state = checking ? "checking" : (installed ? "installed" : "missing");
  const titleEl = $("api-cli-title");
  const detailEl = $("api-cli-detail");
  const installBox = $("api-cli-install-box");
  const cmdEl = $("api-cli-install-cmd");
  const stepsEl = $("api-cli-steps");
  const copyLoginBtn = $("api-cli-copy-login");
  if (checking) {
    if (titleEl) titleEl.textContent = `正在检测本机 ${data.display_name || "CLI"}…`;
    if (detailEl) detailEl.textContent = "检查可执行文件位置与本地环境…";
    if (installBox) installBox.hidden = true;
    return;
  }
  if (installed) {
    if (titleEl) titleEl.textContent = `已检测到本机 ${data.display_name}`;
    if (detailEl) {
      const pathText = data.resolved_path ? `路径：${data.resolved_path} · ` : "";
      detailEl.textContent = `${pathText}若首次使用，请先在终端执行 \`${data.login_command}\` 登录，再点击下方“刷新列表”。`;
    }
    if (installBox) installBox.hidden = true;
  } else {
    if (titleEl) titleEl.textContent = `尚未安装 ${data.display_name}`;
    if (detailEl) {
      detailEl.textContent = `未在本机找到可执行文件。安装并在终端执行 \`${data.login_command}\` 登录后即可直接复用账号额度，无需 API 密钥。`;
    }
    if (cmdEl) cmdEl.textContent = data.install_command || "";
    if (stepsEl) {
      stepsEl.textContent = `安装步骤：① 在终端运行上方安装命令（或点击“前往官网下载”） → ② 运行 \`${data.login_command}\` 完成登录 → ③ 点击“重新检测”并刷新模型列表。`;
    }
    if (copyLoginBtn) copyLoginBtn.textContent = `复制 ${data.login_command}`;
    if (installBox) installBox.hidden = false;
  }
}
function refreshCliGuide() {
  const provider = $("api-provider")?.value || "";
  const card = $("api-cli-guide");
  if (!isLocalCliProvider(provider)) {
    if (card) card.hidden = true;
    cliGuideState = null;
    return;
  }
  const seq = ++cliGuideSeq;
  renderCliGuide({checking: true});
  const command = ($("api-url")?.value || "").trim();
  if (typeof settingsBridge?.cliStatus !== "function") {
    renderCliGuide({installed: false});
    return;
  }
  settingsBridge.cliStatus(provider, command, raw => {
    if (seq !== cliGuideSeq) return;
    if ($("api-provider")?.value !== provider) return;
    const result = parseBridgePayload(raw, {ok: false, installed: false});
    renderCliGuide(result);
  });
}
function providerFields() {
  const provider = $("api-provider").value;
  const openai = provider === "openai";
  const antigravity = provider === "antigravity";
  const codex = provider === "codex";
  const localCli = antigravity || codex;
  const urlLabel = $("api-url-label");
  if (urlLabel) {
    urlLabel.textContent = antigravity
      ? "Antigravity CLI 命令或路径"
      : codex
        ? "Codex CLI 命令或路径"
        : "API 地址";
  }
  $("api-url").type = localCli ? "text" : "url";
  $("api-url").placeholder = antigravity
    ? "agy（留空自动查找本机 agy.exe）"
    : codex
      ? "codex（留空自动查找本机 codex.exe）"
      : (openai ? "http://127.0.0.1:18081/v1" : "https://api.anthropic.com");
  $("api-url-help").textContent = antigravity
    ? "直接调用本机官方 agy acp 协议，复用 agy login 登录账号与订阅额度，无需反代或 API 密钥。"
    : codex
      ? "直接调用本机官方 codex app-server 协议，复用 codex login 登录账号与订阅额度，无需反代或 API 密钥。"
      : (openai ? "填写 API 基础地址（云端接口建议用 https://；仅填域名时自动补全 /v1）。" : "填写 Anthropic API 根地址，例如 https://api.anthropic.com。");
  $("api-advanced").hidden = !openai;
  const keyGroup = $("api-key-group");
  if (keyGroup) keyGroup.hidden = localCli;
  const saved = settingsState.profiles.find(p => p.id === editingApi);
  const hasKey = saved?.provider === provider && saved.has_key;
  $("api-key").placeholder = hasKey ? "已保存密钥，留空保持不变" : "输入 API 密钥";
  $("api-key-help").textContent = hasKey ? "密钥不会回显。留空保持当前 API 的密钥，输入新值可替换。" : "每个 API 使用独立密钥，仅保存在本机。";
  refreshCliGuide();
}
function cacheStatus() {
  $("api-cache-status").textContent = cacheTime ? `已缓存 ${settingsModels.length} 个模型 · ${new Date(cacheTime).toLocaleString()} 更新。切换无需联网。` : "尚无已获取的列表。可手动输入模型 ID，或主动刷新一次。";
  const state = $("api-model-options")?.querySelector(".editor-summary-state");
  if (state) state.textContent = settingsModels.length ? `已缓存 ${settingsModels.length} 个模型` : "尚未获取模型列表";
}
function selectedModel() {
  return selectionChange?.[settingsModelMode] || settingsState.selections?.[settingsModelMode] || null;
}
function renderModelSelection() {
  const selection = selectedModel();
  const value = selection?.profile_id === editingApi ? selection.model : "";
  const button = $("api-model");
  button.dataset.value = value;
  button.querySelector("span").textContent = value || "选择模型";
  button.title = value || "选择此 API 的模型";
  document.querySelectorAll("[data-model-mode]").forEach(tab => {
    tab.classList.toggle("active", tab.dataset.modelMode === settingsModelMode);
    tab.setAttribute("aria-selected", String(tab.dataset.modelMode === settingsModelMode));
  });
}
function rememberApiDraft() {
  apiDrafts.set(editingApi, {form: JSON.parse(settingsPayload()), models: settingsModels, time: cacheTime});
}
function loadApiProfile(id) {
  editingApi = id;
  const saved = settingsState.profiles.find(p => p.id === id);
  const draft = apiDrafts.get(id);
  const value = draft?.form || saved || {name: "", provider: "openai", base_url: "", system_role: "system"};
  $("api-name").value = value.name;
  $("api-provider").value = value.provider;
  $("api-url").value = value.base_url;
  $("api-system-role").value = value.system_role || "system";
  resetKey();
  $("api-key").value = draft?.form.api_key || "";
  selectionChange = draft?.form.selections || JSON.parse(JSON.stringify(settingsState.selections || {chat: null, writing: null, code: null}));
  settingsModels = JSON.parse(JSON.stringify(draft?.models || saved?.models || []));
  if (!settingsModels.length) {
    for (const selection of Object.values(selectionChange || {})) {
      if (selection?.profile_id === id && !settingsModels.some(model => model.id === selection.model)) {
        settingsModels.push({id: selection.model, context_window: null, context_source: "unknown"});
      }
    }
  }
  cacheTime = draft ? draft.time : saved?.fetched_at;
  providerFields(); renderModelSelection(); cacheStatus(); renderModelCatalog();
}
function renderModelRouting() {
  const grid = $("model-routing-grid");
  if (!grid || !settingsState) return;
  const profiles = settingsState.profiles || [];
  const selections = settingsState.selections || {};
  for (const card of grid.querySelectorAll(".model-route-card")) {
    const mode = card.dataset.routeMode;
    const selection = selections[mode];
    const profile = profiles.find(item => item.id === selection?.profile_id);
    const model = card.querySelector(".model-route-model");
    const provider = card.querySelector(".model-route-provider");
    const configured = Boolean(selection?.model);
    if (mode === "fallback") {
      model.textContent = configured ? selection.model : "未配置（关闭）";
      model.title = configured ? selection.model : "未配置兜底模型";
      model.classList.toggle("is-empty", !configured);
      provider.textContent = configured
        ? `${profile?.name || "提供商不可用"} · 主模型失败时自动接管`
        : (profiles.length ? "当前模型失败时自动切换" : "请先添加提供商");
      const switchHint = card.querySelector(".model-route-switch");
      if (switchHint) switchHint.textContent = configured ? "切换" : "配置";
      const clearBtn = $("route-fallback-clear");
      if (clearBtn) {
        clearBtn.hidden = !configured;
        clearBtn.disabled = settingsBusy;
      }
    } else {
      model.textContent = configured ? selection.model : "未配置模型";
      model.title = configured ? selection.model : "未配置模型";
      model.classList.toggle("is-empty", !configured);
      provider.textContent = configured ? (profile?.name || "提供商不可用") :
        (profiles.length ? "点击选择模型" : "请先添加提供商");
    }
    card.disabled = settingsBusy;
    card.setAttribute("aria-label", `${card.querySelector(".model-route-label").textContent.trim()}：${model.textContent}`);
  }
}
function updateCurrentModelLabel() {
  const label = $("model")?.querySelector(".model-label");
  if (!label) return;
  const selection = settingsState?.selections?.[state?.mode];
  const profile = settingsState?.profiles?.find(item => item.id === selection?.profile_id);
  label.textContent = selection?.model && profile ? `${profile.name} · ${selection.model}` : (state?.model || "选择模型");
  $("model").title = `当前模型：${label.textContent} · 点击切换`;
}
function openProviderModelPicker(mode, anchor) {
  if (settingsBusy) return;
  if (!settingsState.profiles.length) {
    openApiEditor("");
    return;
  }
  let profileId = settingsState.selections?.[mode]?.profile_id
    || ((mode === "companion" || mode === "fallback") ? settingsState.selections?.chat?.profile_id : null)
    || settingsState.profiles[0].id;
  const modeLabel = {chat: "聊天模式", writing: "写作模式", code: "编程模式", image: "生图模型", companion: "桌面互动", fallback: "兜底模型"}[mode] || "模型";
  const showProfile = () => {
    const profile = settingsState.profiles.find(item => item.id === profileId) || settingsState.profiles[0];
    profileId = profile.id;
    const selected = settingsState.selections?.[mode];
    showModelPicker({
      anchor, title: `${modeLabel} · 选择模型`, models: profile.models, mode,
      profiles: settingsState.profiles, profileId,
      selected: selected?.profile_id === profileId ? selected.model : "",
      onProfile: id => { profileId = id; showProfile(); },
      onCancel: cancelSettingsRequest,
      onSelect: id => {
        if (settingsBusy) return;
        settingsLoading(true);
        updatePicker({loading: true});
        settingsBridge.selectModel(mode, profileId, id, raw => {
          settingsLoading(false);
          const result = parseBridgePayload(raw, {ok: false, message: "模型选择失败。"});
          if (result.ok) {
            settingsState = result.settings;
            renderModelRouting();
            renderAvatarCompanionModel();
            renderProviders();
            updateCurrentModelLabel();
            if (mode === "companion") avatarSettingsStatus(result.message, "success");
            closePicker();
          } else {
            if (mode === "companion") avatarSettingsStatus(result.message, "error");
            updatePicker({loading: false, error: result.message});
          }
        });
      },
      onRefresh: () => {
        updatePicker({loading: true, error: ""});
        requestSettings("models", JSON.stringify(profile), {
          context: "provider-home",
          update: result => {
            settingsState = result.settings;
            renderModelRouting();
            renderAvatarCompanionModel();
            renderProviders();
            updatePicker({profiles: settingsState.profiles});
          },
        });
      },
    });
  };
  showProfile();
}
function renderProviders() {
  const list = $("provider-list");
  const profiles = settingsState?.profiles || [];
  $("provider-count").textContent = `${profiles.length} 个`;
  list.replaceChildren();
  if (!profiles.length) {
    const empty = document.createElement("div");
    empty.className = "provider-empty-state";
    empty.append($("provider-empty-label").content.cloneNode(true));
    const add = document.createElement("button");
    add.type = "button"; add.className = "secondary-button provider-empty-add"; add.textContent = "添加模型提供商";
    add.disabled = settingsBusy; add.onclick = () => openApiEditor("");
    empty.append(add); list.append(empty); return;
  }
  const usages = {chat: "聊天", code: "编程", image: "生图", companion: "桌面互动", fallback: "兜底"};
  for (const profile of profiles) {
    const card = document.createElement("article");
    card.className = "provider-card"; card.dataset.id = profile.id;
    const body = document.createElement("div"); body.className = "provider-card-body";
    const head = document.createElement("div"); head.className = "provider-card-head";
    const identity = document.createElement("div"); identity.className = "provider-identity";
    const mark = document.createElement("span"); mark.className = `provider-protocol-mark ${profile.provider}`;
    mark.textContent = profile.provider === "anthropic" ? "A" : profile.provider === "antigravity" ? "G" : profile.provider === "codex" ? "C" : "O"; mark.setAttribute("aria-hidden", "true");
    const name = document.createElement("span"); name.className = "provider-name"; name.textContent = profile.name; name.title = profile.name;
    const protocol = document.createElement("span"); protocol.className = "provider-protocol";
    protocol.textContent = profile.provider === "anthropic" ? "Anthropic" : profile.provider === "antigravity" ? "Antigravity CLI" : profile.provider === "codex" ? "Codex CLI" : "OpenAI 兼容";
    const configured = Boolean(profile.has_key);
    const statusPill = document.createElement("span"); statusPill.className = `provider-status-pill${configured ? " configured" : ""}`;
    const dot = document.createElement("span"); dot.className = `provider-dot${configured ? " configured" : ""}`;
    dot.setAttribute("aria-hidden", "true"); statusPill.append(dot, document.createTextNode(isLocalCliProvider(profile.provider) ? "本机登录" : (configured ? "已就绪" : "未填密钥")));
    identity.append(mark, name, protocol, statusPill);
    const actions = document.createElement("div"); actions.className = "provider-actions";
    const edit = document.createElement("button"); edit.type = "button"; edit.className = "provider-edit"; edit.textContent = "编辑";
    edit.setAttribute("aria-label", `编辑 ${profile.name}`); edit.disabled = settingsBusy; edit.onclick = () => openApiEditor(profile.id);
    const remove = document.createElement("button"); remove.type = "button"; remove.className = "provider-delete"; remove.textContent = "删除";
    remove.setAttribute("aria-label", `删除 ${profile.name}`); remove.disabled = settingsBusy;
    remove.onclick = () => window.fireflyUI.confirm({
      title: "删除模型提供商", message: `确定删除“${profile.name}”吗？`,
      detail: "不会删除已产生的聊天记录。删除后需要重新选择其他模型。",
      confirmText: "确认删除", cancelText: "取消", danger: true,
      legacyPrompt: `确定删除“${profile.name}”吗？`,
    }).then(ok => { if (ok) removeApiProfile(profile.id); });
    actions.append(edit, remove); head.append(identity, actions);
    const details = document.createElement("div"); details.className = "provider-card-details";
    const meta = document.createElement("span"); meta.className = "provider-meta";
    const fullUrl = (profile.base_url || "").trim();
    const shortUrl = fullUrl ? fullUrl.replace(/^https?:\/\//i, "") : "默认地址";
    meta.title = fullUrl || "使用协议默认地址";
    meta.textContent = `${shortUrl} · 已缓存 ${profile.models?.length || 0} 个模型`;
    if (profile.fetched_at) meta.textContent += ` · 更新 ${new Date(profile.fetched_at).toLocaleDateString()}`;
    const usage = document.createElement("div"); usage.className = "provider-usage-badges";
    for (const [mode, label] of Object.entries(usages)) {
      if (settingsState.selections?.[mode]?.profile_id !== profile.id) continue;
      const badge = document.createElement("span"); badge.className = `provider-usage-badge usage-${mode}`; badge.textContent = label; usage.append(badge);
    }
    details.append(meta, usage); body.append(head, details); card.append(body); list.append(card);
  }
}
function showProviders(remember = true) {
  if (remember && !$("settings-form").hidden) rememberApiDraft();
  cancelSettingsRequest();
  setSettingsPage("models");
  renderModelRouting();
  renderProviders();
  settingsStatus("");
  $("settings-title").focus();
}
function openApiEditor(id) {
  if (settingsBusy) return;
  loadApiProfile(id);
  setSettingsPage("models");
  $("provider-home").hidden = true;
  $("settings-form").hidden = false;
  $("settings-back").hidden = false;
  $("settings-title").textContent = id ? "编辑模型提供商" : "添加模型提供商";
  const saved = settingsState.profiles.find(profile => profile.id === id);
  $("api-model-options").open = Boolean(id && saved?.has_key);
  $("api-advanced").open = false;
  document.querySelector(".settings-scroll").scrollTop = 0;
  settingsStatus("");
  if (!id) $("api-name").focus();
  else $("settings-title").focus();
}
function removeApiProfile(id) {
  if (settingsBusy) return;
  settingsLoading(true);
  settingsBridge.deleteProfile(id, raw => {
    settingsLoading(false);
    const result = parseBridgePayload(raw, {ok: false, message: "删除模型提供商失败。"});
    if (result.ok) {
      apiDrafts.delete(id);
      settingsState = result.settings;
      renderModelRouting();
      renderAvatarCompanionModel();
      renderProviders();
    }
    settingsStatus(result.message, result.ok ? "success" : "error");
  });
}
function openSettings(section = "general") {
  saveDraft();
  for (const mode of ["chat", "code"]) refreshArchived(mode);
  settingsBridge.snapshot(raw => {
    apiDrafts.clear();
    $("settings-form").hidden = true;
    settingsState = parseBridgePayload(raw, {});
    if (!Array.isArray(settingsState.profiles)) {
      settingsStatus("设置快照返回数据无效。", "error");
      return;
    }
    renderAvatarCompanionModel();
    renderSearchSettings();
    searchStatus("");
    renderLiteratureSettings();
    literatureStatus("");
    preferencesBridge.snapshot(rawPreferences => {
      applyPreferences(rawPreferences);
      selectSettingsSection(section);
      if (!$("settings-dialog").open) $("settings-dialog").showModal();
      focusSettingsTitle();
    });
  });
}
document.querySelectorAll("[data-model-mode]").forEach(tab => {
  tab.onclick = () => {
    settingsModelMode = tab.dataset.modelMode;
    renderModelSelection();
  };
});
document.querySelectorAll("[data-route-mode]").forEach(card => {
  card.onclick = () => openProviderModelPicker(card.dataset.routeMode, card);
});

function settingsPayload() {
  const selection = selectedModel();
  return JSON.stringify({
    id: editingApi, name: $("api-name").value,
    provider: $("api-provider").value, base_url: $("api-url").value,
    api_key: $("api-key").value,
    models: settingsModels,
    model: selection?.profile_id === editingApi ? selection.model : "",
    model_mode: settingsModelMode,
    system_role: $("api-system-role").value, selections: selectionChange,
  });
}
function settingsLoading(busy) {
  settingsBusy = busy;
  if (!busy) settingsOperation = null;
  $("settings-fields").disabled = busy;
  $("save-settings").disabled = busy;
  $("test-api").disabled = busy;
  $("cancel-api").hidden = !busy;
  $("add-api").disabled = busy;
  document.querySelectorAll("#model-routing-grid button, #provider-list button").forEach(button => { button.disabled = busy; });
  document.querySelectorAll("#search-settings input, #search-settings select, #search-settings button").forEach(control => {
    control.disabled = busy && control.id !== "cancel-search";
  });
  $("cancel-search").hidden = !busy || settingsOperation !== "search_test";
  for (const provider of ["keenable", "tavily"]) renderSearchKey(provider);
  document.querySelectorAll("#writing-settings input, #writing-settings select, #writing-settings button").forEach(control => {
    control.disabled = busy && control.id !== "cancel-literature";
  });
  $("cancel-literature").hidden = !busy || !["literature_test", "easyscholar_test"].includes(settingsOperation);
  for (const id of Object.keys(literatureProviders)) renderLiteratureKey(id);
}
function cancelSettingsRequest() {
  if (!settingsBusy) return;
  settingsStatus("正在取消请求…");
  if (settingsOperation === "search_test") searchStatus("正在取消请求…");
  if (settingsOperation === "literature_test" || settingsOperation === "easyscholar_test") literatureStatus("正在取消请求…");
  settingsBridge.cancelRequest();
}
function requestSettings(operation, raw = settingsPayload(), purpose = null) {
  if (settingsBusy) return;
  catalogPurpose = purpose;
  settingsOperation = operation;
  settingsLoading(true);
  settingsStatus(operation === "models" ? "正在刷新模型列表（最长 15 秒，可取消）…" :
    settingsModelMode === "image" ? "正在测试生图，最长等待 160 秒，可取消…" : "正在测试当前 API 的选定模型（最长 45 秒，可取消）…");
  settingsBridge.request(operation, raw);
}
function openSettingsModel(refresh = false) {
  if (settingsBusy) return;
  const selection = selectedModel();
  showModelPicker({
    anchor: $("api-model"),
    mode: settingsModelMode,
    title: `${$("api-name").value || "新 API"} · 选择模型`,
    selected: selection?.profile_id === editingApi ? selection.model : "",
    models: settingsModels,
    onCancel: cancelSettingsRequest,
    onSelect: id => {
      selectionChange[settingsModelMode] = {profile_id: editingApi, model: id};
      if (!settingsModels.some(model => model.id === id)) {
        settingsModels.push({id, context_window: null, context_source: "unknown"});
        renderModelCatalog();
      }
      renderModelSelection();
      const modeLabel = {chat: "聊天模式", writing: "写作模式", code: "编程模式", image: "生图模型", companion: "桌面互动"}[settingsModelMode] || "当前模式";
      settingsStatus(`保存后，${modeLabel}使用此模型。`);
      closePicker();
    },
    onRefresh: () => {
      updatePicker({loading: true, error: ""});
      requestSettings("models", settingsPayload(), {context: "settings"});
    },
  });
  if (refresh) window.FireflyModelPicker?.refresh();
}
function openComposerModel() {
  if (settingsBusy) return;
  settingsBridge.snapshot(raw => {
    let value = parseBridgePayload(raw, {});
    if (!Array.isArray(value.profiles)) {
      settingsStatus("模型快照返回数据无效。", "error");
      return;
    }
    if (!value.profiles.length) { openSettings("models"); return; }
    let profileId = value.selections?.[state.mode]?.profile_id || value.profiles[0].id;
    const showProfile = () => {
      const profile = value.profiles.find(p => p.id === profileId);
      const selected = value.selections?.[state.mode];
      showModelPicker({
        anchor: $("model"), models: profile.models, mode: state.mode,
        profiles: value.profiles, profileId,
        selected: selected?.profile_id === profileId ? selected.model : "",
        onProfile: id => { profileId = id; showProfile(); },
        onCancel: cancelSettingsRequest,
        onSelect: id => {
          if (settingsBusy) return;
          settingsLoading(true);
          updatePicker({loading: true});
          settingsBridge.selectModel(state.mode, profileId, id, saved => {
            settingsLoading(false);
            const result = parseBridgePayload(saved, {ok: false, message: "模型选择失败。"});
            if (result.ok) {
              settingsState = result.settings;
              renderAvatarCompanionModel();
              renderProviders();
              updateCurrentModelLabel();
              closePicker();
            }
            else updatePicker({loading: false, error: result.message});
          });
        },
        onRefresh: () => {
          updatePicker({loading: true, error: ""});
          requestSettings("models", JSON.stringify(profile), {
            context: "composer",
            update: result => { value = result.settings; updatePicker({profiles: value.profiles}); },
          });
        },
      });
    };
    showProfile();
  });
}
$("settings-close").onclick = () => $("settings-dialog").close();
$("cancel-api").onclick = cancelSettingsRequest;
$("settings-dialog").addEventListener("close", () => {
  cancelSettingsRequest();
  settingsBridge?.cancelSearchQuota();
  for (const provider of ["keenable", "tavily"]) renderSearchQuota(provider, {status: "idle"});
  apiDrafts.clear(); resetKey(); resetSearchKeys();
  resetLiteratureKeys();
  window.FireflyMemory?.closeChat();
});
$("settings-back").onclick = () => showProviders();
$("editor-cancel").onclick = () => showProviders();
$("add-api").onclick = () => openApiEditor("");
$("api-provider").onchange = () => {
  const provider = $("api-provider").value;
  $("api-url").value = provider === "openai"
    ? "https://api.openai.com/v1"
    : provider === "anthropic"
      ? "https://api.anthropic.com"
      : provider === "codex"
        ? "codex"
        : "agy";
  resetKey(); providerFields(); invalidateCatalog();
  settingsStatus(provider === "antigravity"
    ? "已切换为 Antigravity 本机 CLI，直接点击“刷新列表”即可获取当前登录账号可用的反重力模型。"
    : provider === "codex"
      ? "已切换为 Codex 本机 CLI，直接点击“刷新列表”即可获取当前登录账号可用的 Codex 模型。"
      : "已切换协议，请填写此接口的地址、密钥，再刷新或手动选择模型。");
};
if ($("route-fallback-clear")) {
  $("route-fallback-clear").onclick = event => {
    event.stopPropagation();
    if (settingsBusy || !settingsBridge?.clearModel) return;
    settingsLoading(true);
    settingsBridge.clearModel("fallback", raw => {
      settingsLoading(false);
      const result = parseBridgePayload(raw, {ok: false, message: "清除兜底模型失败。"});
      if (result.ok) {
        settingsState = result.settings;
        renderModelRouting();
        renderProviders();
        settingsStatus(result.message, "success");
      } else {
        settingsStatus(result.message, "error");
      }
    });
  };
}
$("api-url").addEventListener("change", () => {
  if (isLocalCliProvider($("api-provider").value)) refreshCliGuide();
});
if ($("api-cli-recheck")) {
  $("api-cli-recheck").onclick = () => refreshCliGuide();
}
if ($("api-cli-download")) {
  $("api-cli-download").onclick = () => {
    const url = cliGuideState?.download_url;
    if (!url) return;
    const openFn = typeof bridge?.openInSystemBrowser === "function"
      ? bridge.openInSystemBrowser.bind(bridge)
      : (typeof bridge?.openExternalUrl === "function" ? bridge.openExternalUrl.bind(bridge) : null);
    if (openFn) {
      invokeBridge(openFn, [url], result => {
        if (result && result.ok === false) {
          settingsStatus(result.error || result.message || `请手动访问：${url}`, "error");
        } else {
          settingsStatus("已在系统浏览器打开官方下载页面。", "success");
        }
      });
    } else {
      window.open(url, "_blank", "noopener,noreferrer");
    }
  };
}
if ($("api-cli-copy-install")) {
  $("api-cli-copy-install").onclick = async () => {
    const cmd = cliGuideState?.install_command;
    if (!cmd) return;
    const ok = await window.fireflyCopyText(cmd);
    settingsStatus(ok ? "已复制安装命令，请在系统终端中粘贴运行。" : `请手动复制命令：${cmd}`, ok ? "success" : "info");
  };
}
if ($("api-cli-copy-login")) {
  $("api-cli-copy-login").onclick = async () => {
    const cmd = cliGuideState?.login_command;
    if (!cmd) return;
    const ok = await window.fireflyCopyText(cmd);
    settingsStatus(ok ? `已复制登录命令（${cmd}），请在系统终端中运行。` : `请手动复制命令：${cmd}`, ok ? "success" : "info");
  };
}
function invalidateCatalog() { settingsModels = []; cacheTime = null; cacheStatus(); renderModelCatalog(); }
$("api-url").addEventListener("input", invalidateCatalog);
$("api-key").addEventListener("input", invalidateCatalog);

$("settings-fields").addEventListener("input", () => settingsStatus("有未保存的更改。"));
$("key-visibility").onclick = () => {
  const visible = $("api-key").type === "password";
  $("api-key").type = visible ? "text" : "password";
  $("key-visibility").textContent = visible ? "隐藏" : "显示";
  $("key-visibility").setAttribute("aria-pressed", String(visible));
};
$("fetch-models").onclick = () => openSettingsModel(true);
$("api-model").onclick = () => openSettingsModel();
$("context-status").onclick = event => {
  event.stopPropagation();
  const open = $("context-status").dataset.open === "true";
  $("context-status").dataset.open = String(!open);
  $("context-status").setAttribute("aria-expanded", String(!open));
};
document.addEventListener("click", event => {
  const status = $("context-status");
  if (!status.contains(event.target)) {
    status.dataset.open = "false";
    status.setAttribute("aria-expanded", "false");
  }
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    $("context-status").dataset.open = "false";
    $("context-status").setAttribute("aria-expanded", "false");
  }
});
$("test-api").onclick = () => {
  const form = JSON.parse(settingsPayload());
  if (!form.model) {
    $("api-model-options").open = true;
    settingsStatus("请先选择当前 API 的模型，再测试连接。");
    $("api-model").focus();
    return;
  }
  requestSettings("test");
};
$("settings-form").addEventListener("submit", event => {
  event.preventDefault();
  if (settingsBusy) return;
  settingsLoading(true);
  settingsBridge.save(settingsPayload(), raw => {
    settingsLoading(false);
    const result = parseBridgePayload(raw, {ok: false, message: "保存模型提供商失败。"});
    if (result.ok) {
      apiDrafts.delete(editingApi);
      settingsState = result.settings;
      renderAvatarCompanionModel();
      resetKey();
      showProviders(false);
    }
    settingsStatus(result.message, result.ok ? "success" : "error");
  });
});
function bindBrowserPreview(button, id, describe, ready) {
  const preview = document.createElement("aside");
  preview.id = id;
  preview.className = "browser-preview";
  preview.setAttribute("role", "tooltip");
  preview.hidden = true;
  preview.innerHTML = `
    <div class="browser-preview-heading">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h18v14H3zM3 9h18M6 7h1M9 7h1"/></svg>
      <strong></strong><span></span>
    </div>
    <div class="browser-preview-frame"><span></span><img alt="网页预览" hidden></div>`;
  document.body.append(preview);
  const image = preview.querySelector("img");
  const title = preview.querySelector("strong");
  const message = preview.querySelector(".browser-preview-frame span");
  let timer, seq = 0;
  function hide() {
    clearTimeout(timer);
    seq++;
    preview.hidden = image.hidden = true;
    image.removeAttribute("src");
    button.removeAttribute("aria-describedby");
  }
  function refresh() {
    const info = describe();
    if (!info || document.hidden || !button.matches(":hover") || !button.getClientRects().length) return hide();
    const rect = button.getBoundingClientRect();
    if (preview.hidden) {
      title.textContent = info.title;
      message.textContent = "正在获取画面…";
      preview.hidden = false;
      button.setAttribute("aria-describedby", id);
    }
    preview.querySelector(".browser-preview-heading span").textContent = info.label;
    const {width, height} = preview.getBoundingClientRect();
    const left = Math.min(rect.left + (rect.width - width) / 2, innerWidth - width - 10);
    const top = rect.bottom + height + 18 <= innerHeight ? rect.bottom + 8 : rect.top - height - 8;
    preview.style.left = Math.max(10, left) + "px";
    preview.style.top = Math.max(10, top) + "px";
    info.request(++seq);
  }
  ready.connect((request, jpeg, pageTitle) => {
    if (request !== seq || preview.hidden) return;
    const info = describe();
    if (!info) return hide();
    title.textContent = pageTitle || info.title;
    if (jpeg) image.src = "data:image/jpeg;base64," + jpeg;
    image.hidden = !jpeg;
    message.textContent = jpeg ? "" : info.empty || "暂时无法预览，点击可打开网页";
    timer = setTimeout(refresh, 1000);
  });
  button.addEventListener("mouseenter", () => { timer = setTimeout(refresh, 250); });
  button.addEventListener("mouseleave", hide);
  button.addEventListener("click", hide);
  window.addEventListener("blur", hide);
  document.addEventListener("visibilitychange", hide);
  document.addEventListener("keydown", e => { if (e.key === "Escape") hide(); }, true);
  return hide;
}

async function copyComponentLink(url, status) {
  const copied = await window.fireflyCopyText(url);
  status.textContent = copied
    ? "已复制下载链接。下载 ZIP 后选择「离线导入」，无需解压。"
    : "未能复制，请手动复制链接 " + url;
}

function confirmRemoval(name, detail) {
  return window.fireflyUI.confirm({
    title: "卸载" + name, message: "确定要卸载「" + name + "」吗？",
    detail, confirmText: "卸载", cancelText: "取消", danger: true,
  });
}

function bindComponents(bridge, browser) {
  if (!$("qt-components") || !bridge) return;
  const labels = {
    pdf: "PDF 阅读", "3d": "3D 建模与渲染", bluetooth: "蓝牙通信", serial: "串口通信",
    maps: "地图与定位", charts: "图表", qml: "QML 开发工具",
    languages: "额外语言资源", dev: "开发辅助工具",
  };
  const mib = n => (n / 1048576).toFixed(2) + " MiB";
  const refresh = $("components-refresh");
  const rows = new Map();
  function createRow(key, label) {
    const row = document.createElement("div");
    row.className = "component-row";
    row.innerHTML = '<div class="update-card-heading"><span class="preference-label"></span><span class="update-badge"></span></div><p></p><div class="update-actions"></div>';
    row.querySelector(".preference-label").textContent = label;
    const notice = document.createElement("p");
    notice.className = "component-notice";
    notice.setAttribute("role", "status");
    row.append(notice);
    $(key === "pdf" ? "qt-reader" : "qt-tools").append(row);
    rows.set(key, row);
    return row;
  }
  function render(state) {
    if (!state) return;
    const packages = state.packages || {};
    const items = Object.values(packages);
    const installed = items.filter(item => item.installed).length;
    refresh.disabled = Boolean(state.active);
    $("qt-component-count").hidden = !items.length;
    $("qt-component-count").textContent = "已安装 " + installed + " / " + items.length;
    $("qt-extras").hidden = !items.length;
    const total = items.reduce((sum, item) => sum + item.disk, 0);
    const help = state.managed ? "下载失败会自动换源，也可导入原始 ZIP。" :
      "当前环境由 Python 管理依赖，此处仅显示组件状态和占用。";
    $("qt-component-help").textContent = items.length ? "Qt " + state.version + " · 组件占用 " + mib(total) + "。" + help : "";
    for (const [key, label] of Object.entries(labels)) {
      const item = packages[key];
      if (!item) { if (rows.has(key)) rows.get(key).hidden = true; continue; }
      const row = rows.get(key) || createRow(key, label);
      row.hidden = false;
      const busy = state.active === key;
      const notice = row.querySelector(".component-notice");
      notice.textContent = (state.active || state.last) === key ? state.message : "";
      const badge = row.querySelector(".update-badge");
      badge.textContent = busy ? "处理中" : item.installed ? "已安装" : item.partial ? "不完整" : "未安装";
      const bytes = item.disk ? "占用 " + mib(item.disk) : "";
      const size = !item.installed && item.size ? "下载 " + mib(item.size) : "";
      const description = key === "pdf" ? "用于聊天和编程中的 PDF 附件。" : "";
      row.querySelector("p").textContent = description + [bytes, size].filter(Boolean).join(" · ");
      const actions = row.querySelector(".update-actions");
      const mode = !state.managed ? "readonly" : item.installed ? "remove" : "install";
      const actionKey = [mode, item.partial, item.url].join("|");
      if (row.dataset.mode !== actionKey) {
        actions.replaceChildren();
        row.dataset.mode = actionKey;
        function action(title, fn, primary = false) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = primary ? "secondary-button" : "text-button";
          button.textContent = title;
          button.setAttribute("aria-label", title + " " + label);
          button.onclick = fn;
          actions.append(button);
        }
        if (mode === "remove") {
          action("卸载", async () => {
            const detail = key === "pdf" ? "卸载后将无法读取 PDF，已有附件和笔记会保留。" : "使用此组件的扩展可能暂时无法工作。";
            if (await confirmRemoval(label, detail + "可随时重新安装。")) bridge.uninstall(key);
          });
        } else if (mode === "install") {
          action(item.partial ? "修复安装" : "下载安装", () => bridge.install(key), true);
          action("离线导入", () => bridge.importArchive(key));
          action("复制下载链接", () => copyComponentLink(item.url, notice));
        }
      }
      for (const b of actions.children) b.disabled = Boolean(state.active);
    }
    $("qt-component-status").textContent = (state.active || state.last) === "scan" ? state.message : "";
  }
  bridge.changed.connect(render);
  refresh.onclick = () => {
    bridge.refresh();
    if (browser?.videoRuntimeState) browser.videoRuntimeState(renderVideoRuntime);
  };
  bridge.refresh();
}

function renderVideoRuntime(raw) {
  const state = parseBridgePayload(raw);
  if (!state?.supported) return;
  $("video-runtime-card").hidden = false;
  const busy = state.installing;
  $("video-runtime-badge").textContent = state.removing ? "卸载中" : busy ? "安装中" :
    state.installed ? (state.enabled ? "已安装" : "已停用") : "未安装";
  $("video-runtime-status").textContent = state.message || (state.installed
    ? "占用约 321 MiB。" + (state.enabled ? "打开视频时才会启动。" : "已停用，已打开的页面可继续使用。")
    : "下载约 151 MiB，安装后占用约 321 MiB。支持自动换源，也可导入 " + state.archive + "。");
  for (const id of ["install", "import", "copy", "toggle", "remove"]) {
    const button = $("video-runtime-" + id);
    button.hidden = ["toggle", "remove"].includes(id) ? !state.installed : state.installed;
    button.disabled = busy;
  }
  $("video-runtime-install").textContent = busy ? "安装中…" : "安装视频内核";
  $("video-runtime-toggle").textContent = state.enabled ? "停用视频内核" : "启用视频内核";
  $("video-runtime-copy").onclick = () => copyComponentLink(state.url, $("video-runtime-status"));
}

function bindVideoRuntime(browser) {
  if (!$("video-runtime-card") || !browser?.videoRuntimeState) return;
  $("video-runtime-install").onclick = () => browser.installVideoRuntime();
  $("video-runtime-import").onclick = () => browser.importVideoRuntime();
  $("video-runtime-toggle").onclick = () => browser.videoRuntimeState(raw => {
    browser.setVideoEnabled(!parseBridgePayload(raw).enabled);
  });
  $("video-runtime-remove").onclick = async () => {
    if (await confirmRemoval("视频内核", "卸载后仍可用系统浏览器看视频，已保存的浏览器数据会保留。")) {
      browser.uninstallVideoRuntime();
    }
  };
  browser.videoRuntimeChanged.connect(renderVideoRuntime);
  browser.videoRuntimeState(renderVideoRuntime);
}

function bindBrowser(browserBridge) {
  const button = $("browser-window-toggle");
  const badge = $("browser-status-badge");
  if (!button || !badge) return;
  button.hidden = !browserBridge;
  if (!browserBridge) return;
  let status = {};
  document.body.insertAdjacentHTML("beforeend", `
    <section id="browser-verification" role="alert" hidden>
      <strong>浏览器正在等待你接管</strong>
      <p></p>
      <button class="primary" type="button">接管并验证</button>
      <button type="button">中止操作</button>
    </section>`);
  const prompt = $("browser-verification");
  const hidePreview = bindBrowserPreview(button, "browser-preview", () => ({
    title: status.activeTitle || "FireFly 浏览器",
    label: status.awaitingTakeover ? "等待接管" : status.visible ? "网页预览" : "后台预览",
    empty: status.tabCount ? "" : "暂无网页，点击打开浏览器",
    request: id => browserBridge.requestPreview(id)
  }), browserBridge.previewReady);
  const open = () => status.awaitingTakeover ? browserBridge.takeOver() : browserBridge.openWindow();
  button.addEventListener("click", open);
  prompt.querySelector(".primary").onclick = open;
  prompt.querySelector("button:last-child").onclick = () => browserBridge.cancelAi();
  function updateBrowserStatus(raw) {
    const next = parseBridgePayload(raw);
    if (!next) return;
    if ((next.visible && next.activeTabId !== status.activeTabId) ||
        next.awaitingTakeover !== status.awaitingTakeover || (status.tabCount && !next.tabCount)) hidePreview();
    status = next;
    const browsing = status?.aiBusy;
    const takeover = status?.awaitingTakeover || status?.userTakeover;
    badge.hidden = !takeover && !browsing;
    badge.dataset.state = takeover ? "takeover" : browsing ? "busy" : "idle";
    button.removeAttribute("title");
    button.setAttribute("aria-label", takeover ? "接管浏览器" : browsing ? "查看流萤正在操作的网页" : "打开内置浏览器");
    prompt.hidden = !status.awaitingTakeover || (status.userTakeover && status.visible);
    if (!prompt.hidden) {
      prompt.querySelector("p").textContent = (status.takeoverReason || "网页需要人工验证") +
        "。完成后点击「交回 AI 继续」。";
    }
  }
  browserBridge.changed.connect(updateBrowserStatus);
  browserBridge.state(updateBrowserStatus);
}
new QWebChannel(qt.webChannelTransport, channel => {
  bridge = channel.objects.bridge;
  window.FireflyCode?.bind(bridge);
  bindArchivedToolbars();
  settingsBridge = channel.objects.settings;
  preferencesBridge = channel.objects.preferences;
  bindBrowser(channel.objects.browser);
  bindVideoRuntime(channel.objects.browser);
  bindComponents(channel.objects.components, channel.objects.browser);
  window.FireflyMemory?.init(channel.objects.memory, bridge);
  window.FireflyCode?.bindMemory?.(channel.objects.memory);
  window.FireflyVoice?.init(channel.objects.voice);
  (() => {
    const pairs = [
      [$("voice-call-toggle"), $("voice-call-badge")],
      [$("composer-voice-call"), $("composer-voice-call-badge")],
    ].filter(([btn]) => Boolean(btn));
    const voiceObj = channel.objects.voice;
    if (!pairs.length || !voiceObj || typeof voiceObj.openVoiceCall !== "function") return;
    const syncCallState = (active) => {
      const on = Boolean(active);
      const label = on ? "查看进行中的语音通话" : "和流萤语音通话";
      for (const [btn, badge] of pairs) {
        btn.classList.toggle("active", on);
        if (badge) badge.hidden = !on;
        btn.title = label;
        btn.setAttribute("aria-label", label);
      }
    };
    for (const [btn] of pairs) {
      btn.addEventListener("click", () => voiceObj.openVoiceCall());
    }
    voiceObj.voiceCallActiveChanged?.connect(syncCallState);
    voiceObj.isVoiceCallActive?.(syncCallState);
  })();
  window.usageUI?.bind(channel.objects.usage);
  window.reviewUI.bind(channel.objects.review);
  window.workspaceUI?.bind(bridge, channel.objects.review);
  preferencesBridge.changed.connect(applyPreferences);
  preferencesBridge.avatarSizeChanged?.connect((width, minimum) => {
    preferencesState.avatar_width = width;
    preferencesState.avatar_min_width = minimum;
    $("avatar-size").min = minimum;
    $("avatar-size").value = width;
    $("avatar-size-value").textContent = `${width} px`;
    window.FireflyAvatarSettings?.syncSummaries?.();
  });
  if (preferencesBridge?.liveWatchChanged) {
    preferencesBridge.liveWatchChanged.connect(raw => {
      const liveState = parseBridgePayload(raw, null);
      if (!liveState || typeof liveState !== "object") return;
      preferencesState.live_watch_state = liveState;
      renderLiveWatchState(liveState);
    });
  }
  preferencesBridge.updateProgress.connect(raw => {
    const payload = parseBridgePayload(raw, {});
    renderUpdateProgress(payload);
  });
  preferencesBridge.updateCompleted.connect(raw => {
    const result = parseBridgePayload(raw, {ok: false, message: "更新操作返回数据无效。"});
    $("check-updates").disabled = false;
    $("hot-update").disabled = false;
    renderUpdateResult(result);
  });
  preferencesBridge.snapshot(raw => {
    applyPreferences(raw);
    if (!updateAutoChecked && preferencesState.auto_update_check !== false) {
      updateAutoChecked = true;
      setTimeout(() => startUpdateCheck({silent: true}), 1500);
    }
  });
  settingsBridge.busyChanged.connect(settingsLoading);
  settingsBridge.searchQuotaUpdated.connect(raw => {
    if (!$("settings-dialog").open) return;
    const result = parseBridgePayload(raw, {ok: false, message: "搜索配额返回数据无效。"});
    for (const [provider, value] of Object.entries(result.providers || {})) {
      renderSearchQuota(provider, value);
    }
    if (result.message) {
      for (const provider of ["keenable", "tavily"]) {
        if (searchQuotaState[provider].status === "loading") {
          renderSearchQuota(provider, {status: "error", message: result.message});
        }
      }
    }
  });
  settingsBridge.completed.connect(raw => {
    settingsLoading(false);
    const result = parseBridgePayload(raw, {ok: false, message: "设置请求返回数据无效。"});
    if (result.operation === "literature_test" || result.operation === "easyscholar_test") {
      if (result.settings) settingsState = result.settings;
      for (const id of Object.keys(literatureProviders)) renderLiteratureKey(id);
      const attempts = (result.attempts || []).map(attempt => `${attempt.source}：${attempt.message}`).join(" ");
      literatureStatus([result.message, attempts].filter(Boolean).join(" "),
        result.ok ? "success" : result.cancelled ? "" : "error");
      return;
    }
    if (result.operation === "search_test") {
      if (result.settings) settingsState = result.settings;
      for (const provider of ["keenable", "tavily"]) renderSearchKey(provider);
      const attempts = (result.attempts || []).map(attempt => `${attempt.provider}：${attempt.message}`).join(" ");
      const messages = [result.message];
      if ((result.attempts || []).length > 1) messages.push(attempts);
      searchStatus(messages.join(" "), result.ok ? "success" : result.cancelled ? "" : "error");
      if ($("settings-dialog").open && result.ok && ["keenable", "tavily"].includes(result.provider)) {
        refreshSearchQuota(searchPayload(), true, [result.provider]);
      }
      return;
    }
    if (result.operation === "models") {
      if (catalogPurpose?.context === "settings" && result.ok) {
        const records = new Map(result.models.map(model => [model.id, model]));
        for (const model of settingsModels) {
          if (records.has(model.id) && model.context_source === "manual") records.set(model.id, model);
        }
        settingsModels = [...records.values()]; cacheTime = result.fetched_at;
        renderModelCatalog();
        settingsState = result.settings; cacheStatus(); renderAvatarCompanionModel();
      }
      if (catalogPurpose?.context === "composer" && result.ok) catalogPurpose.update(result);
      if (catalogPurpose?.context === "provider-home" && result.ok) catalogPurpose.update(result);
      updatePicker({loading: false, ...(result.ok ? {models: result.models, error: ""} : {error: result.message})});
    }
    if (result.operation === "test" && result.ok && typeof result.suggested_base_url === "string" && result.suggested_base_url) {
      if ($("api-url")) {
        $("api-url").value = result.suggested_base_url;
        rememberApiDraft();
      }
    }
    if (!result.operation || !["literature_test", "easyscholar_test", "search_test", "models"].includes(result.operation)) {
      updatePicker({loading: false, error: result.message || "设置请求返回数据无效。"});
    }
    catalogPurpose = null;
    if (!result.ok && !result.cancelled && !$("settings-form").hidden && isLocalCliProvider($("api-provider")?.value)) {
      refreshCliGuide();
    }
    settingsStatus(result.message, result.ok ? "success" : result.cancelled ? "" : "error");
  });
  bridge.changed.connect(raw => {
    render(raw);
    if ($("settings-dialog")?.open) {
      for (const mode of ["chat", "code"]) {
        if ($(`${mode}-archived-drawer`)?.open) refreshArchived(mode);
      }
    }
  });
  bridge.approvalRequested?.connect(raw => window.FireflyCode?.onApproval?.(raw));
  bridge.terminalUpdated?.connect(raw => window.FireflyCode?.onTerminal?.(raw));
  bridge.streamUpdated.connect(streamUpdate);
  bridge.accepted.connect(acceptSubmission);
  bridge.dropState.connect(active => {
    $("drop-hint").hidden = !active;
  $("composer").classList.toggle("dragging", active);
  });
  bridge.snapshot(render);
  $("new").onclick = () => bridge.newConversation();
  document.querySelectorAll("[data-mode]").forEach(el => {
    el.onclick = () => bridge.switchMode(el.dataset.mode);
    el.onkeydown = event => {
      if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        const tabs = [...document.querySelectorAll(".mode-switch [data-mode]")];
        const index = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 :
          (tabs.indexOf(el) + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        bridge.switchMode(tabs[index].dataset.mode);
        tabs[index].focus();
      }
    };
  });
  $("config").onclick = () => openSettings();
  $("companion-card").onclick = () => openSettings("avatar");
  $("model").onclick = openComposerModel;
  document.addEventListener("keydown", event => {
    if (event.ctrlKey && event.key.toLowerCase() === "n" && !$("settings-dialog").open && !$("model-picker").open) {
      event.preventDefault();
      bridge.newConversation(); $("input").focus();
    }
  });
  $("input").focus();
  window.__fireflyReadyDetail = channel.objects;
  window.dispatchEvent(new CustomEvent("firefly:ready", {detail: channel.objects}));
});
(function initSidebarResizer() {
  const sidebar = document.querySelector(".sidebar");
  if (!sidebar) return;
  const MIN_WIDTH = 210;
  const MAX_WIDTH = 480;
  const STORAGE_KEY = "fireflyccw.sidebarWidth";
  const root = document.documentElement;
  // Older shells supply the separator as a sibling of the sidebar.
  const resizer = sidebar.querySelector(".sidebar-resizer") || $("sidebar-resizer") || document.createElement("div");
  resizer.id = "sidebar-resizer";
  resizer.classList.add("sidebar-resizer");
  resizer.tabIndex = 0;
  resizer.title = "拖动调整左侧边栏宽度，双击恢复默认";
  resizer.setAttribute("role", "separator");
  resizer.setAttribute("aria-orientation", "vertical");
  resizer.setAttribute("aria-label", "调整左侧边栏宽度");
  resizer.setAttribute("aria-valuemin", String(MIN_WIDTH));
  resizer.setAttribute("aria-valuemax", String(MAX_WIDTH));
  sidebar.append(resizer);

  let currentWidth;
  let drag = null;
  let frame = null;
  let serializePixels = false;

  function syncDefaultWidth() {
    if (root.attributeStyleMap.has("--sidebar-width")) return;
    currentWidth = parseFloat(getComputedStyle(root).getPropertyValue("--sidebar-width"));
    resizer.setAttribute("aria-valuenow", String(currentWidth));
  }

  function applyWidth(value) {
    const width = Math.round(Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, value)));
    if (width === currentWidth) return;
    // Qt WebEngine requires serialized CSS values for custom properties.
    if (!serializePixels) {
      try {
        root.attributeStyleMap.set("--sidebar-width", CSS.px(width));
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        serializePixels = true;
      }
    }
    if (serializePixels) root.attributeStyleMap.set("--sidebar-width", CSS.px(width).toString());
    currentWidth = width;
    resizer.setAttribute("aria-valuenow", String(width));
  }

  function commitWidth() {
    try { localStorage.setItem(STORAGE_KEY, String(currentWidth)); } catch (_) {}
    window.dispatchEvent(new Event("resize"));
  }

  function resetWidth() {
    root.attributeStyleMap.delete("--sidebar-width");
    try { localStorage.removeItem(STORAGE_KEY); } catch (_) {}
    window.dispatchEvent(new Event("resize"));
  }

  let stored;
  try { stored = Number(localStorage.getItem(STORAGE_KEY)); } catch (_) {}
  if (stored >= MIN_WIDTH && stored <= MAX_WIDTH) applyWidth(stored);
  else syncDefaultWidth();
  window.addEventListener("resize", syncDefaultWidth);

  function flushWidth() {
    frame = null;
    applyWidth(drag.width);
  }

  function stopDrag(event) {
    if (!drag || (event.type !== "blur" && event.pointerId !== drag.pointerId)) return;
    if (frame !== null) {
      cancelAnimationFrame(frame);
      flushWidth();
    }
    const {pointerId} = drag;
    drag = null;
    if (resizer.hasPointerCapture(pointerId)) resizer.releasePointerCapture(pointerId);
    document.body.classList.remove("is-resizing-sidebar");
    commitWidth();
  }

  resizer.addEventListener("pointerdown", event => {
    if (drag || event.button !== 0 || !resizer.offsetWidth) return;
    event.preventDefault();
    const startWidth = sidebar.getBoundingClientRect().width;
    drag = {pointerId: event.pointerId, startX: event.clientX, startWidth, width: startWidth};
    try { resizer.setPointerCapture(event.pointerId); } catch (_) {}
    document.body.classList.add("is-resizing-sidebar");
  });
  window.addEventListener("pointermove", event => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    drag.width = drag.startWidth + (event.clientX - drag.startX);
    if (frame === null) frame = requestAnimationFrame(flushWidth);
  });
  window.addEventListener("pointerup", stopDrag);
  window.addEventListener("pointercancel", stopDrag);
  window.addEventListener("blur", stopDrag);
  resizer.addEventListener("lostpointercapture", stopDrag);
  resizer.addEventListener("dblclick", resetWidth);
  resizer.addEventListener("keydown", event => {
    if (drag || !["ArrowLeft", "ArrowRight", "Home"].includes(event.key)) return;
    event.preventDefault();
    if (event.key === "Home") return resetWidth();
    applyWidth(currentWidth + (event.key === "ArrowRight" ? 16 : -16));
    commitWidth();
  });
})();
