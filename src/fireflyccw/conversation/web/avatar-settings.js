"use strict";

window.FireflyAvatarSettings = (() => {
  const VALID_TABS = ["display", "overlay", "companion", "live-watch"];
  const STORAGE_KEY = "fireflyccw.avatarSettingsTab";
  const $ = id => document.getElementById(id);
  let activeTab = "display";
  let onTabChange = null;
  let bound = false;
  let lastPrefs = null;
  let lastLiveState = null;

  function readStoredTab() {
    try {
      const value = window.sessionStorage?.getItem(STORAGE_KEY);
      return VALID_TABS.includes(value) ? value : "display";
    } catch (_) {
      return "display";
    }
  }

  function storeTab(tab) {
    try {
      window.sessionStorage?.setItem(STORAGE_KEY, tab);
    } catch (_) {
      // Storage can be unavailable in embedded WebEngine contexts.
    }
  }

  function closeOpenSelectMenu() {
    if (typeof window.fireflyUI?.closeMenus === "function") {
      window.fireflyUI.closeMenus();
      return;
    }
    const menu = document.querySelector("#settings-dialog .ff-select-menu:not([hidden])");
    if (menu) document.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", bubbles: true}));
  }

  function setDot(id, state = "") {
    const dot = $(id);
    if (!dot) return;
    dot.classList.remove("is-active", "is-locked", "is-paused", "is-privacy");
    if (state) dot.classList.add(state);
    dot.hidden = id === "avatar-subtab-dot-display";
  }

  function numberValue(id, fallback, prefs, key) {
    const value = $(id)?.value;
    if (value !== undefined && value !== "" && Number.isFinite(Number(value))) return Number(value);
    const pref = prefs?.[key];
    return Number.isFinite(Number(pref)) ? Number(pref) : fallback;
  }

  function boolValue(id, fallback, prefs, key) {
    const input = $(id);
    if (input) return Boolean(input.checked);
    if (prefs && key in prefs) return Boolean(prefs[key]);
    return fallback;
  }

  function textValue(id, fallback, prefs, key) {
    const value = $(id)?.value;
    return value !== undefined ? value : (prefs?.[key] ?? fallback);
  }

  function setText(id, text) {
    const node = $(id);
    if (node) node.textContent = text;
  }

  function syncSummaries(prefs = null, liveState = null) {
    if (prefs && typeof prefs === "object") lastPrefs = prefs;
    if (liveState && typeof liveState === "object") lastLiveState = liveState;
    else if (prefs?.live_watch_state && typeof prefs.live_watch_state === "object") {
      lastLiveState = prefs.live_watch_state;
    }
    const resolvedPrefs = prefs || lastPrefs;
    const width = numberValue("avatar-size", 430, resolvedPrefs, "avatar_width");
    const onTop = boolValue("avatar-on-top", false, resolvedPrefs, "avatar_on_top");
    setText("avatar-subtab-meta-display", `${width}px · ${onTop ? "置顶" : "不置顶"}`);
    setDot("avatar-subtab-dot-display");

    const opacity = numberValue("avatar-overlay-opacity", 100, resolvedPrefs, "overlay_opacity");
    const clickThrough = boolValue("avatar-overlay-click-through", false, resolvedPrefs, "overlay_click_through");
    const hotkey = textValue("avatar-overlay-hotkey", "", resolvedPrefs, "overlay_toggle_hotkey");
    setText("avatar-subtab-meta-overlay", clickThrough
      ? `已穿透 · ${opacity}%`
      : `透明度 ${opacity}%${hotkey ? " · 有热键" : ""}`);
    setDot("avatar-subtab-dot-overlay", clickThrough ? "is-locked" : "");

    const enabled = boolValue("avatar-screen-enabled", false, resolvedPrefs, "screen_companion_enabled");
    const mode = textValue("avatar-screen-mode", "smart", resolvedPrefs, "screen_companion_mode");
    const modeLabel = {smart: "智能", interval: "定时", manual: "仅手动"}[mode] || "智能";
    const companionMeta = enabled ? `已开启 · ${modeLabel}` : "未开启";
    setText("avatar-subtab-meta-companion", companionMeta);
    setDot("avatar-subtab-dot-companion", enabled ? "is-active" : "");
    const pill = $("avatar-screen-status-pill");
    if (pill) {
      pill.dataset.state = enabled ? "active" : "off";
      pill.textContent = companionMeta;
    }

    const state = liveState || prefs?.live_watch_state || lastLiveState || {};
    const privacyPaused = state?.privacy_paused === true;
    const active = state?.active === true;
    const paused = state?.paused === true;
    const liveMeta = privacyPaused ? "隐私回避中" : paused && active ? "已暂停" : active ? "陪看中" : "未开启";
    setText("avatar-subtab-meta-live-watch", liveMeta);
    setDot("avatar-subtab-dot-live-watch", privacyPaused ? "is-privacy" : paused && active ? "is-paused" : active ? "is-active" : "");

    const random = boolValue("avatar-screen-random-interval", false, resolvedPrefs, "screen_companion_random_interval");
    const min = numberValue("avatar-screen-interval-min", 120, resolvedPrefs, "screen_companion_interval_min");
    const max = numberValue("avatar-screen-interval-max", 600, resolvedPrefs, "screen_companion_interval_max");
    const interval = numberValue("avatar-screen-interval", 90, resolvedPrefs, "screen_companion_interval");
    setText("avatar-companion-timing-summary", random ? `随机 ${min}–${max} 秒` : `${interval} 秒`);

    const skipFullscreen = boolValue("avatar-screen-skip-fullscreen", true, resolvedPrefs, "screen_companion_skip_fullscreen");
    const memoryMode = textValue("avatar-screen-memory-mode", "replies_and_habits", resolvedPrefs, "screen_companion_memory_mode");
    const memoryLabel = {replies_and_habits: "记习惯", replies_only: "仅记回复", off: "不记记忆"}[memoryMode] || "记习惯";
    setText("avatar-companion-privacy-summary", `${skipFullscreen ? "全屏免打扰" : "全屏允许"} · ${memoryLabel}`);

    const maxFrames = numberValue("avatar-live-watch-max-frames", 4, resolvedPrefs, "live_watch_max_frames");
    const bufferSeconds = numberValue("avatar-live-watch-buffer-seconds", 45, resolvedPrefs, "live_watch_buffer_seconds");
    setText("avatar-live-watch-advanced-summary", `${maxFrames} 帧 · ${bufferSeconds} 秒`);
  }

  function selectTab(tabName, options = {}) {
    const next = VALID_TABS.includes(tabName) ? tabName : "display";
    const changed = activeTab !== next;
    activeTab = next;
    closeOpenSelectMenu();
    document.querySelectorAll("[data-avatar-tab]").forEach(button => {
      const selected = button.dataset.avatarTab === activeTab;
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
    });
    document.querySelectorAll("[data-avatar-pane]").forEach(pane => {
      pane.hidden = pane.dataset.avatarPane !== activeTab;
    });
    const panel = $("avatar-settings");
    if (panel && options.resetScroll !== false) panel.scrollTop = 0;
    if (options.focus === true) {
      document.querySelector(`[data-avatar-tab="${activeTab}"]`)?.focus({preventScroll: true});
    }
    storeTab(activeTab);
    if (changed || options.notify === true) onTabChange?.(activeTab);
    return activeTab;
  }

  function bind() {
    if (bound) return;
    const panel = $("avatar-settings");
    const tablist = panel?.querySelector(".avatar-subtabs");
    if (!panel || !tablist) return;
    bound = true;
    activeTab = readStoredTab();
    panel.addEventListener("input", () => syncSummaries());
    panel.addEventListener("change", () => syncSummaries());
    tablist.addEventListener("click", event => {
      const button = event.target.closest("[data-avatar-tab]");
      if (button) selectTab(button.dataset.avatarTab, {focus: false});
    });
    tablist.addEventListener("keydown", event => {
      const current = event.target.closest("[data-avatar-tab]");
      if (!current) return;
      const index = VALID_TABS.indexOf(current.dataset.avatarTab);
      let nextIndex = -1;
      if (event.key === "ArrowRight") nextIndex = (index + 1) % VALID_TABS.length;
      else if (event.key === "ArrowLeft") nextIndex = (index - 1 + VALID_TABS.length) % VALID_TABS.length;
      else if (event.key === "Home") nextIndex = 0;
      else if (event.key === "End") nextIndex = VALID_TABS.length - 1;
      if (nextIndex < 0) return;
      event.preventDefault();
      selectTab(VALID_TABS[nextIndex], {focus: true});
    });
    selectTab(activeTab, {resetScroll: false, notify: false});
  }

  function open() {
    bind();
    selectTab(activeTab, {resetScroll: false, notify: false});
    syncSummaries();
  }

  const api = {
    selectTab,
    getActiveTab: () => activeTab,
    syncSummaries,
    open,
    setOnTabChange(callback) {
      onTabChange = typeof callback === "function" ? callback : null;
    },
  };
  window.selectAvatarSettingsTab = tabName => api.selectTab(tabName, {focus: true});
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind, {once: true});
  else bind();
  return api;
})();
