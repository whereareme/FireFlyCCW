"use strict";

window.FireflyVoice = (() => {
  let voiceBridge = null;
  let voiceState = null;
  let activeProvider = "local_gptsovits";
  let clearFishKey = false;
  let clearSfKey = false;
  let playback = {enabled: false, speaking: false, loading: false, active: false, source_id: "", error: ""};
  let engine = {state: "stopped", managed: false, pid: 0, port: 9880, device: "", message: "语音引擎未启动"};
  let emotionRowsRendered = false;
  let bound = false;

  const $ = id => document.getElementById(id);

  function parseJson(raw, fallback = null) {
    if (window.FireflyBridgeUtils?.parseBridgeJson) {
      return window.FireflyBridgeUtils.parseBridgeJson(raw, fallback);
    }
    if (raw == null || raw === "") return fallback;
    if (typeof raw === "object") return raw;
    try {
      return JSON.parse(raw);
    } catch (_) {
      return fallback;
    }
  }

  function setStatus(message, tone = "") {
    const el = $("voice-status");
    if (!el) return;
    el.textContent = message || "";
    el.dataset.tone = tone || "";
  }

  function speakerSvg(playing) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    if (playing) {
      const rect = document.createElementNS(svg.namespaceURI, "rect");
      rect.setAttribute("x", "6");
      rect.setAttribute("y", "6");
      rect.setAttribute("width", "12");
      rect.setAttribute("height", "12");
      rect.setAttribute("rx", "2");
      svg.append(rect);
    } else {
      const p1 = document.createElementNS(svg.namespaceURI, "path");
      p1.setAttribute("d", "M11 5 6 9H3v6h3l5 4Z");
      const p2 = document.createElementNS(svg.namespaceURI, "path");
      p2.setAttribute("d", "M15.5 8.5a5 5 0 0 1 0 7M18.5 6a8.5 8.5 0 0 1 0 12");
      svg.append(p1, p2);
    }
    return svg;
  }

  function syncButton(button) {
    if (!button) return;
    const id = button.dataset.voiceId || "";
    const isTarget = Boolean(id && playback.source_id === id && playback.active);
    const state = isTarget ? (playback.speaking ? "playing" : "loading") : "idle";
    button.dataset.state = state;
    button.setAttribute("aria-pressed", String(isTarget));
    button.title = isTarget ? "停止朗读" : "让流萤朗读这条消息";
    button.replaceChildren(
      speakerSvg(isTarget),
      document.createTextNode(state === "playing" ? "停止" : state === "loading" ? "合成中…" : "朗读"),
    );
  }

  function syncMessageButtons() {
    document.querySelectorAll(".voice-play-btn[data-voice-id]").forEach(syncButton);
    const stopBtn = $("voice-stop-test");
    if (stopBtn) {
      stopBtn.hidden = !playback.active;
      stopBtn.disabled = !playback.active;
    }
  }

  function createMessageButton(item, mode) {
    if (mode !== "chat" || item?.role !== "assistant" || !item?.content) return null;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "voice-play-btn";
    btn.dataset.voiceId = String(item.id);
    syncButton(btn);
    btn.onclick = event => {
      event.stopPropagation();
      if (!voiceBridge?.speakMessage) return;
      voiceBridge.speakMessage(String(item.id), String(item.content || ""), "", raw => {
        const res = parseJson(raw, {ok: false});
        if (res?.playback) {
          playback = res.playback;
          syncMessageButtons();
        }
        if (!res?.ok && res?.error) {
          const notice = $("notice");
          if (notice) {
            notice.textContent = res.error;
            notice.dataset.tone = "error";
          }
        }
      });
    };
    return btn;
  }

  function setProviderView(provider) {
    activeProvider = ["local_gptsovits", "cloud_fish", "cloud_siliconflow"].includes(provider)
      ? provider
      : "local_gptsovits";
    document.querySelectorAll("[data-voice-provider]").forEach(btn => {
      btn.setAttribute("aria-pressed", String(btn.dataset.voiceProvider === activeProvider));
    });
    if ($("voice-pane-local")) $("voice-pane-local").hidden = activeProvider !== "local_gptsovits";
    if ($("voice-pane-fish")) $("voice-pane-fish").hidden = activeProvider !== "cloud_fish";
    if ($("voice-pane-siliconflow")) $("voice-pane-siliconflow").hidden = activeProvider !== "cloud_siliconflow";
    if ($("voice-advanced-local")) $("voice-advanced-local").hidden = activeProvider !== "local_gptsovits";
    syncHeroBar();
  }

  function syncHeroBar() {
    const heroPill = $("voice-hero-pill");
    const heroBtn = $("voice-start-and-test");
    const enabled = Boolean(voiceState?.enabled);
    const st = engine.state || "stopped";
    const localReady = st === "running" || st === "external";

    if (heroPill) {
      if (!enabled) {
        heroPill.textContent = "未启用";
        heroPill.dataset.tone = "";
      } else if (activeProvider === "local_gptsovits") {
        heroPill.textContent = localReady ? "已就绪" : st === "starting" ? "启动中" : "已开启";
        heroPill.dataset.tone = localReady ? "ok" : "warn";
      } else if (activeProvider === "cloud_fish") {
        const ok = Boolean(voiceState?.cloud?.fish_audio?.has_key && voiceState?.cloud?.fish_audio?.reference_id);
        heroPill.textContent = ok ? "Fish Audio" : "待配置";
        heroPill.dataset.tone = ok ? "ok" : "warn";
      } else {
        const ok = Boolean(voiceState?.cloud?.siliconflow?.has_key && voiceState?.cloud?.siliconflow?.voice);
        heroPill.textContent = ok ? "硅基流动" : "待配置";
        heroPill.dataset.tone = ok ? "ok" : "warn";
      }
    }
    if (heroBtn) {
      if (activeProvider === "local_gptsovits" && !localReady) {
        heroBtn.textContent = st === "starting" ? "启动中…" : "启动并试听";
        heroBtn.disabled = st === "starting";
      } else {
        heroBtn.textContent = "试听声音";
        heroBtn.disabled = false;
      }
    }
  }

  function renderKeyBadge(badgeId, clearBtnId, hasKey, pendingClear) {
    const badge = $(badgeId);
    const clearBtn = $(clearBtnId);
    const configured = Boolean(hasKey && !pendingClear);
    if (badge) {
      badge.dataset.configured = configured ? "true" : "false";
      badge.textContent = pendingClear ? "保存后将清除" : configured ? "已保存密钥" : "未配置密钥";
    }
    if (clearBtn) clearBtn.hidden = !hasKey || pendingClear;
  }

  function renderEngineState(nextEngine) {
    if (nextEngine && typeof nextEngine === "object") {
      engine = nextEngine;
    }
    const banner = $("voice-engine-banner");
    const text = $("voice-engine-text");
    const startBtn = $("voice-engine-start");
    const stopBtn = $("voice-engine-stop");
    const step2 = $("voice-step-engine");
    const step3 = $("voice-step-test");

    const st = engine.state || "stopped";
    const ready = st === "running" || st === "external";
    if (banner) banner.dataset.state = st;
    if (text) text.textContent = engine.message || (ready ? "语音引擎已就绪" : "语音引擎未启动");
    if (startBtn) {
      startBtn.hidden = ready;
      startBtn.disabled = st === "starting";
      startBtn.textContent = st === "starting" ? "启动中…" : "启动引擎";
    }
    if (stopBtn) {
      stopBtn.hidden = !engine.managed || st === "stopped";
      stopBtn.disabled = !engine.managed;
    }
    if (step2) {
      const hasDir = Boolean(voiceState?.gptsovits_dir_info?.valid || voiceState?.gptsovits?.gptsovits_dir);
      step2.dataset.done = (ready || hasDir) ? "true" : "false";
    }
    syncHeroBar();
  }

  function renderEmotionRows(slots) {
    const container = $("voice-emotion-list");
    if (!container || emotionRowsRendered) return;
    container.replaceChildren();
    for (const slot of slots || []) {
      const card = document.createElement("div");
      card.className = "voice-emotion-item";
      card.dataset.emotionKey = slot.key;

      const head = document.createElement("div");
      head.className = "voice-emotion-head";
      const title = document.createElement("span");
      title.className = "voice-emotion-title";
      title.textContent = `${slot.label}（${slot.key}）`;
      const actions = document.createElement("div");
      actions.className = "voice-emotion-actions";
      const badge = document.createElement("span");
      badge.className = "voice-emotion-badge";
      badge.id = `voice-emo-badge-${slot.key}`;
      badge.textContent = "跟随默认";
      const testBtn = document.createElement("button");
      testBtn.type = "button";
      testBtn.className = "text-button";
      testBtn.textContent = "试听";
      testBtn.onclick = () => runTestSpeak(slot.key);
      actions.append(badge, testBtn);
      head.append(title, actions);

      const grid = document.createElement("div");
      grid.className = "voice-field-grid single";

      const pathField = document.createElement("div");
      pathField.className = "voice-field";
      const pathLabel = document.createElement("label");
      pathLabel.htmlFor = `voice-emo-ref-${slot.key}`;
      pathLabel.textContent = "参考音频路径（留空则使用默认参考音频）";
      const pathRow = document.createElement("div");
      pathRow.className = "voice-path-row";
      const pathInput = document.createElement("input");
      pathInput.type = "text";
      pathInput.id = `voice-emo-ref-${slot.key}`;
      pathInput.placeholder = "例如 D:\\GPT-SoVITS\\ref\\firefly_happy.wav";
      const pickBtn = document.createElement("button");
      pickBtn.type = "button";
      pickBtn.className = "secondary-button";
      pickBtn.textContent = "浏览…";
      pickBtn.onclick = () => pickIntoInput("audio", pathInput, () => updateEmotionBadge(slot.key));
      pathRow.append(pathInput, pickBtn);
      pathField.append(pathLabel, pathRow);

      const textField = document.createElement("div");
      textField.className = "voice-field";
      const textLabel = document.createElement("label");
      textLabel.htmlFor = `voice-emo-prompt-${slot.key}`;
      textLabel.textContent = "该段参考音频对应的文字内容";
      const textInput = document.createElement("input");
      textInput.type = "text";
      textInput.id = `voice-emo-prompt-${slot.key}`;
      textInput.placeholder = "填写参考音频里说的话（提高克隆准确度）";
      textField.append(textLabel, textInput);

      pathInput.addEventListener("input", () => {
        updateEmotionBadge(slot.key);
        setStatus("高级设置中有未保存的更改。");
      });
      textInput.addEventListener("input", () => setStatus("高级设置中有未保存的更改。"));

      grid.append(pathField, textField);
      card.append(head, grid);
      container.append(card);
    }
    emotionRowsRendered = true;
  }

  function updateEmotionBadge(key) {
    const input = $(`voice-emo-ref-${key}`);
    const badge = $(`voice-emo-badge-${key}`);
    if (!input || !badge) return;
    const configured = Boolean(input.value.trim());
    badge.dataset.configured = configured ? "true" : "false";
    badge.textContent = configured ? "已配置专属参考" : "跟随默认";
  }

  function pickIntoInput(kind, inputEl, afterPick) {
    if (!voiceBridge?.pickFile || !inputEl) return;
    voiceBridge.pickFile(kind, inputEl.value || "", raw => {
      const res = parseJson(raw, {ok: false});
      if (res?.ok && res.path) {
        inputEl.value = res.path;
        afterPick?.();
      }
    });
  }

  function syncRangeLabels() {
    if ($("voice-volume") && $("voice-volume-value")) {
      $("voice-volume-value").textContent = `${Math.round(Number($("voice-volume").value) * 100)}%`;
    }
    if ($("voice-lip-gain") && $("voice-lip-gain-value")) {
      $("voice-lip-gain-value").textContent = `${Number($("voice-lip-gain").value).toFixed(2)}x`;
    }
    if ($("voice-speed") && $("voice-speed-value")) {
      $("voice-speed-value").textContent = `${Number($("voice-speed").value).toFixed(2)}x`;
    }
    if ($("voice-fish-speed") && $("voice-fish-speed-value")) {
      $("voice-fish-speed-value").textContent = `${Number($("voice-fish-speed").value).toFixed(2)}x`;
    }
    if ($("voice-sf-speed") && $("voice-sf-speed-value")) {
      $("voice-sf-speed-value").textContent = `${Number($("voice-sf-speed").value).toFixed(2)}x`;
    }
  }

  function saveAll(statusText = "") {
    if (!voiceBridge?.save) return;
    voiceBridge.save(JSON.stringify(collectPayload()), raw => {
      const res = parseJson(raw, {ok: false, error: "保存失败。"});
      if (res?.ok) {
        clearFishKey = false;
        clearSfKey = false;
        if ($("voice-fish-key")) $("voice-fish-key").value = "";
        if ($("voice-sf-key")) $("voice-sf-key").value = "";
        if (res.settings) renderForm(res.settings);
        if (statusText) setStatus(statusText, "success");
      } else {
        setStatus(res?.error || "保存失败。", "error");
      }
    });
  }

  function renderForm(snap) {
    if (!snap || typeof snap !== "object") return;
    voiceState = snap;
    setProviderView(snap.provider || "local_gptsovits");
    if (snap.playback) {
      playback = snap.playback;
      syncMessageButtons();
    }
    renderEmotionRows(snap.emotion_slots || []);
    const gs = snap.gptsovits || {};
    const cloud = snap.cloud || {};
    const fish = cloud.fish_audio || {};
    const sf = cloud.siliconflow || {};
    const emotionRefs = gs.emotion_refs || {};
    const configuredCount = (snap.emotion_slots || []).filter(slot => Boolean(emotionRefs[slot.key]?.ref_audio_path)).length;

    // Local Step 1 & Step 2 summaries
    const step1 = $("voice-step-pack");
    const packPill = $("voice-pack-pill");
    const packMeta = $("voice-pack-summary");
    const packBtn = $("voice-import-pack");
    const hasLocalRef = Boolean(gs.ref_audio_path);
    if (step1) step1.dataset.done = hasLocalRef ? "true" : "false";
    if (packPill) {
      packPill.dataset.tone = hasLocalRef ? "ok" : "";
      packPill.textContent = gs.pack_name || (hasLocalRef ? "已配置" : "未导入");
    }
    if (packMeta) {
      if (hasLocalRef) {
        packMeta.textContent = `已加载默认参考音与 ${configuredCount} 组情绪干声`;
      } else {
        packMeta.textContent = "选择含 voice-pack.json 的语音包文件夹，一键导入模型权重与情绪参考音。";
      }
    }
    if (packBtn) packBtn.textContent = hasLocalRef ? "更换语音包…" : "导入语音包…";

    const dirMetaWrap = $("voice-dir-meta");
    const dirMeta = $("voice-dir-summary");
    const dirHint = $("voice-dir-hint");
    const gpuPill = $("voice-gpu-pill");
    const dirBtn = $("voice-pick-gptsovits-dir");
    const dirInfo = snap.gptsovits_dir_info || {};
    if (dirInfo.valid) {
      if (dirMetaWrap) dirMetaWrap.hidden = false;
      if (dirMeta) {
        dirMeta.textContent = dirInfo.root;
        dirMeta.title = dirInfo.root;
      }
      if (dirHint) dirHint.hidden = true;
      if (gpuPill) {
        gpuPill.hidden = false;
        gpuPill.dataset.tone = dirInfo.has_cuda ? "ok" : "warn";
        gpuPill.textContent = dirInfo.has_cuda ? "NVIDIA GPU" : "CPU 模式";
      }
      if (dirBtn) dirBtn.textContent = "更换目录…";
    } else {
      if (dirMetaWrap) dirMetaWrap.hidden = true;
      if (gpuPill) gpuPill.hidden = true;
      if (dirHint) {
        dirHint.hidden = false;
        dirHint.textContent = gs.gptsovits_dir
          ? (dirInfo.error || gs.gptsovits_dir)
          : (snap.engine?.state === "external"
            ? "已检测到外部运行的 9880 服务；如需随应用自动启停，可选定整合包目录。"
            : "选择解压后的 GPT-SoVITS 根目录，由应用后台静默启停。");
      }
      if (dirBtn) dirBtn.textContent = "选择目录…";
    }

    // Fish Audio fields
    if ($("voice-fish-url")) $("voice-fish-url").value = fish.base_url || "https://api.fish.audio";
    if ($("voice-fish-ref-id")) $("voice-fish-ref-id").value = fish.reference_id || "";
    if ($("voice-fish-model")) $("voice-fish-model").value = fish.model || "s1";
    if ($("voice-fish-speed")) $("voice-fish-speed").value = String(fish.speed ?? 1.0);
    renderKeyBadge("voice-fish-key-badge", "voice-fish-key-clear", Boolean(fish.has_key), clearFishKey);

    // SiliconFlow fields
    if ($("voice-sf-url")) $("voice-sf-url").value = sf.base_url || "https://api.siliconflow.cn/v1";
    if ($("voice-sf-model")) $("voice-sf-model").value = sf.model || "FunAudioLLM/CosyVoice2-0.5B";
    if ($("voice-sf-voice")) $("voice-sf-voice").value = sf.voice || "FunAudioLLM/CosyVoice2-0.5B:anna";
    if ($("voice-sf-speed")) $("voice-sf-speed").value = String(sf.speed ?? 1.0);
    renderKeyBadge("voice-sf-key-badge", "voice-sf-key-clear", Boolean(sf.has_key), clearSfKey);

    // Main switches & controls
    if ($("voice-enabled")) $("voice-enabled").checked = Boolean(snap.enabled);
    if ($("voice-auto-chat")) $("voice-auto-chat").checked = snap.auto_play_chat !== false;
    if ($("voice-auto-companion")) $("voice-auto-companion").checked = snap.auto_play_companion !== false;
    if ($("voice-streaming-sentences")) $("voice-streaming-sentences").checked = snap.streaming_sentences !== false;
    if ($("voice-lip-sync")) $("voice-lip-sync").checked = snap.lip_sync_enabled !== false;
    if ($("voice-auto-start")) $("voice-auto-start").checked = Boolean(gs.auto_start_server);
    if ($("voice-volume")) $("voice-volume").value = String(snap.volume ?? 0.85);
    if ($("voice-lip-gain")) $("voice-lip-gain").value = String(snap.lip_sync_gain ?? 1.35);

    // Local advanced fields
    if ($("voice-base-url")) $("voice-base-url").value = gs.base_url || "http://127.0.0.1:9880";
    if ($("voice-device")) $("voice-device").value = gs.device || "auto";
    if ($("voice-ref-audio")) $("voice-ref-audio").value = gs.ref_audio_path || "";
    if ($("voice-prompt-text")) $("voice-prompt-text").value = gs.prompt_text || "";
    if ($("voice-prompt-lang")) $("voice-prompt-lang").value = gs.prompt_lang || "zh";
    if ($("voice-text-lang")) $("voice-text-lang").value = gs.text_lang || "zh";
    if ($("voice-split-method")) $("voice-split-method").value = gs.text_split_method || "cut5";
    if ($("voice-speed")) $("voice-speed").value = String(gs.speed_factor ?? 1.0);
    if ($("voice-gpt-weights")) $("voice-gpt-weights").value = gs.gpt_weights_path || "";
    if ($("voice-sovits-weights")) $("voice-sovits-weights").value = gs.sovits_weights_path || "";

    for (const slot of snap.emotion_slots || []) {
      const item = emotionRefs[slot.key] || {};
      const refEl = $(`voice-emo-ref-${slot.key}`);
      const promptEl = $(`voice-emo-prompt-${slot.key}`);
      if (refEl) refEl.value = item.ref_audio_path || "";
      if (promptEl) promptEl.value = item.prompt_text || "";
      updateEmotionBadge(slot.key);
    }

    if ($("voice-emotion-count")) $("voice-emotion-count").textContent = `${configuredCount} 项已配`;
    syncRangeLabels();
    renderEngineState(snap.engine || engine);
    window.FireflySelect?.syncAll?.($("voice-settings"));
  }

  function collectPayload() {
    const emotionRefs = {};
    for (const slot of voiceState?.emotion_slots || []) {
      emotionRefs[slot.key] = {
        ref_audio_path: $(`voice-emo-ref-${slot.key}`)?.value.trim() || "",
        prompt_text: $(`voice-emo-prompt-${slot.key}`)?.value.trim() || "",
      };
    }
    const fishKey = $("voice-fish-key")?.value.trim() || "";
    const sfKey = $("voice-sf-key")?.value.trim() || "";
    return {
      provider: activeProvider,
      enabled: Boolean($("voice-enabled")?.checked),
      auto_play_chat: Boolean($("voice-auto-chat")?.checked),
      auto_play_companion: Boolean($("voice-auto-companion")?.checked),
      streaming_sentences: Boolean($("voice-streaming-sentences")?.checked),
      lip_sync_enabled: Boolean($("voice-lip-sync")?.checked),
      volume: Number($("voice-volume")?.value ?? 0.85),
      lip_sync_gain: Number($("voice-lip-gain")?.value ?? 1.35),
      gptsovits: {
        base_url: $("voice-base-url")?.value.trim() || "http://127.0.0.1:9880",
        auto_start_server: Boolean($("voice-auto-start")?.checked),
        device: $("voice-device")?.value || "auto",
        ref_audio_path: $("voice-ref-audio")?.value.trim() || "",
        prompt_text: $("voice-prompt-text")?.value.trim() || "",
        prompt_lang: $("voice-prompt-lang")?.value || "zh",
        text_lang: $("voice-text-lang")?.value || "zh",
        text_split_method: $("voice-split-method")?.value || "cut5",
        speed_factor: Number($("voice-speed")?.value ?? 1.0),
        gpt_weights_path: $("voice-gpt-weights")?.value.trim() || "",
        sovits_weights_path: $("voice-sovits-weights")?.value.trim() || "",
        emotion_refs: emotionRefs,
      },
      cloud: {
        fish_audio: {
          base_url: $("voice-fish-url")?.value.trim() || "https://api.fish.audio",
          reference_id: $("voice-fish-ref-id")?.value.trim() || "",
          model: $("voice-fish-model")?.value || "s1",
          speed: Number($("voice-fish-speed")?.value ?? 1.0),
          clear_key: clearFishKey,
          ...(fishKey ? {api_key: fishKey} : {}),
        },
        siliconflow: {
          base_url: $("voice-sf-url")?.value.trim() || "https://api.siliconflow.cn/v1",
          model: $("voice-sf-model")?.value.trim() || "FunAudioLLM/CosyVoice2-0.5B",
          voice: $("voice-sf-voice")?.value.trim() || "",
          speed: Number($("voice-sf-speed")?.value ?? 1.0),
          clear_key: clearSfKey,
          ...(sfKey ? {api_key: sfKey} : {}),
        },
      },
    };
  }

  function runTestSpeak(mood = "") {
    if (!voiceBridge?.testSpeak) return;
    const text = $("voice-test-text")?.value.trim() || "";
    setStatus("正在合成试听语音…");
    voiceBridge.testSpeak(JSON.stringify({settings: collectPayload(), text, mood}), raw => {
      const res = parseJson(raw, {ok: false, message: "试听请求失败。"});
      if (!res?.ok) setStatus(res?.message || "试听请求失败。", "error");
    });
  }

  function runStartAndTest(enableVoice = true) {
    if (!voiceBridge?.startAndTest) return;
    const text = $("voice-test-text")?.value.trim() || "";
    setStatus(activeProvider === "local_gptsovits" ? "正在准备本地语音引擎并试听…" : "正在请求云端 TTS 合成试听…");
    voiceBridge.startAndTest(
      JSON.stringify({settings: collectPayload(), text, mood: "", enable_voice: enableVoice}),
      raw => {
        const res = parseJson(raw, {ok: false, message: "试听启动失败。"});
        if (res?.status) renderEngineState(res.status);
        clearFishKey = false;
        clearSfKey = false;
        if ($("voice-fish-key")) $("voice-fish-key").value = "";
        if ($("voice-sf-key")) $("voice-sf-key").value = "";
        setStatus(res?.message || "", res?.ok ? "" : "error");
      },
    );
  }

  function bindUi() {
    if (bound) return;
    const panel = $("voice-settings");
    if (!panel) return;
    bound = true;

    // 3-provider tab switcher
    document.querySelectorAll("[data-voice-provider]").forEach(btn => {
      btn.addEventListener("click", () => {
        setProviderView(btn.dataset.voiceProvider);
        saveAll("");
      });
    });

    // Instant-save switches & sliders
    for (const id of [
      "voice-enabled",
      "voice-auto-chat",
      "voice-auto-companion",
      "voice-lip-sync",
      "voice-auto-start",
      "voice-streaming-sentences",
    ]) {
      $(id)?.addEventListener("change", () => saveAll(""));
    }
    for (const id of ["voice-volume", "voice-lip-gain", "voice-speed", "voice-fish-speed", "voice-sf-speed"]) {
      $(id)?.addEventListener("input", syncRangeLabels);
      $(id)?.addEventListener("change", () => saveAll(""));
    }

    // Local GPT-SoVITS 3-step controls
    $("voice-import-pack")?.addEventListener("click", () => {
      if (!voiceBridge?.importVoicePack) return;
      voiceBridge.importVoicePack(raw => {
        const res = parseJson(raw, {ok: false, error: "导入语音包失败。"});
        if (res?.cancelled) return;
        if (res?.ok) {
          if (res.settings) renderForm(res.settings);
          setStatus(res.message || "语音包已导入。", "success");
        } else {
          setStatus(res?.error || "导入语音包失败。", "error");
        }
      });
    });

    $("voice-pick-gptsovits-dir")?.addEventListener("click", () => {
      if (!voiceBridge?.pickGptsovitsDir) return;
      const cur = voiceState?.gptsovits?.gptsovits_dir || "";
      voiceBridge.pickGptsovitsDir(cur, raw => {
        const res = parseJson(raw, {ok: false, error: "无法识别目录。"});
        if (res?.cancelled) return;
        if (res?.ok) {
          if (res.settings) renderForm(res.settings);
          setStatus(res.message || "已绑定 GPT-SoVITS 目录。", "success");
        } else {
          setStatus(res?.error || "所选目录无效。", "error");
        }
      });
    });

    $("voice-engine-start")?.addEventListener("click", () => {
      if (!voiceBridge?.startEngine) return;
      setStatus("正在后台启动语音引擎…");
      voiceBridge.startEngine(JSON.stringify(collectPayload()), raw => {
        const res = parseJson(raw, {ok: false, message: "启动失败。"});
        if (res?.status) renderEngineState(res.status);
        setStatus(res?.message || "", res?.ok ? "" : "error");
      });
    });

    $("voice-engine-stop")?.addEventListener("click", () => {
      if (!voiceBridge?.stopEngine) return;
      voiceBridge.stopEngine(raw => {
        const res = parseJson(raw, {ok: false});
        if (res?.status) renderEngineState(res.status);
        setStatus("语音引擎已停止。");
      });
    });

    $("voice-engine-log")?.addEventListener("click", () => voiceBridge?.openEngineLog?.(() => {}));

    $("voice-start-and-test")?.addEventListener("click", () => runStartAndTest(true));
    $("voice-fish-test")?.addEventListener("click", () => runStartAndTest(true));
    $("voice-sf-test")?.addEventListener("click", () => runStartAndTest(true));

    for (const id of ["voice-stop-test", "voice-fish-stop", "voice-sf-stop"]) {
      $(id)?.addEventListener("click", () => voiceBridge?.stop?.(() => setStatus("已停止播放。")));
    }

    // Cloud save & clear key buttons
    $("voice-fish-save")?.addEventListener("click", () => saveAll("Fish Audio 设置已保存。"));
    $("voice-sf-save")?.addEventListener("click", () => saveAll("硅基流动语音设置已保存。"));

    $("voice-fish-key-clear")?.addEventListener("click", () => {
      clearFishKey = true;
      if ($("voice-fish-key")) $("voice-fish-key").value = "";
      renderKeyBadge("voice-fish-key-badge", "voice-fish-key-clear", true, true);
      setStatus("点击保存后将清除已保存的 Fish Audio API Key。");
    });
    $("voice-fish-key")?.addEventListener("input", () => {
      if ($("voice-fish-key").value.trim()) {
        clearFishKey = false;
        renderKeyBadge("voice-fish-key-badge", "voice-fish-key-clear", Boolean(voiceState?.cloud?.fish_audio?.has_key), false);
      }
    });

    $("voice-sf-key-clear")?.addEventListener("click", () => {
      clearSfKey = true;
      if ($("voice-sf-key")) $("voice-sf-key").value = "";
      renderKeyBadge("voice-sf-key-badge", "voice-sf-key-clear", true, true);
      setStatus("点击保存后将清除已保存的硅基流动 API Key。");
    });
    $("voice-sf-key")?.addEventListener("input", () => {
      if ($("voice-sf-key").value.trim()) {
        clearSfKey = false;
        renderKeyBadge("voice-sf-key-badge", "voice-sf-key-clear", Boolean(voiceState?.cloud?.siliconflow?.has_key), false);
      }
    });

    // SiliconFlow preset voice chips
    document.querySelectorAll("[data-sf-voice-preset]").forEach(btn => {
      btn.addEventListener("click", () => {
        if ($("voice-sf-voice")) $("voice-sf-voice").value = btn.dataset.sfVoicePreset || "";
        if ($("voice-sf-model") && btn.dataset.sfModelPreset) {
          $("voice-sf-model").value = btn.dataset.sfModelPreset;
        }
        setStatus("已填入预设音色，点击「试听并开启」或「保存配置」生效。");
      });
    });

    // SiliconFlow one-click reference audio upload -> custom voice URI
    $("voice-sf-upload-pick")?.addEventListener("click", () => pickIntoInput("audio", $("voice-sf-upload-audio")));
    $("voice-sf-upload-btn")?.addEventListener("click", () => {
      if (!voiceBridge?.uploadSiliconflowVoice) return;
      const audioPath = $("voice-sf-upload-audio")?.value.trim() || "";
      const promptText = $("voice-sf-upload-text")?.value.trim() || "";
      const customName = $("voice-sf-upload-name")?.value.trim() || "firefly_voice";
      setStatus("正在上传参考音频到硅基流动…");
      voiceBridge.uploadSiliconflowVoice(
        JSON.stringify({
          settings: collectPayload(),
          audio_path: audioPath,
          prompt_text: promptText,
          custom_name: customName,
        }),
        raw => {
          const res = parseJson(raw, {ok: false, message: "上传失败。"});
          setStatus(res?.message || "", res?.ok ? "" : "error");
        },
      );
    });

    // Local advanced controls
    $("voice-pick-ref-audio")?.addEventListener("click", () => pickIntoInput("audio", $("voice-ref-audio")));
    $("voice-pick-gpt-weights")?.addEventListener("click", () => pickIntoInput("gpt", $("voice-gpt-weights")));
    $("voice-pick-sovits-weights")?.addEventListener("click", () => pickIntoInput("sovits", $("voice-sovits-weights")));
    $("voice-save")?.addEventListener("click", () => saveAll("高级设置已保存。"));

    $("voice-apply-weights")?.addEventListener("click", () => {
      if (!voiceBridge?.applyWeights) return;
      setStatus("正在向 GPT-SoVITS 切换权重…");
      voiceBridge.applyWeights(JSON.stringify(collectPayload()), raw => {
        const res = parseJson(raw, {ok: false, message: "切换权重失败。"});
        if (!res?.ok) setStatus(res?.message || "切换权重失败。", "error");
      });
    });
  }

  function init(bridgeObj) {
    voiceBridge = bridgeObj;
    bindUi();
    if (!voiceBridge) return;
    voiceBridge.changed?.connect(raw => {
      const snap = parseJson(raw, null);
      if (snap) renderForm(snap);
    });
    voiceBridge.playbackChanged?.connect(raw => {
      const next = parseJson(raw, null);
      if (!next) return;
      playback = next;
      syncMessageButtons();
      if (next.error && $("settings-dialog")?.open && !$("voice-settings")?.hidden) {
        setStatus(next.error, "error");
      }
    });
    voiceBridge.engineStatusChanged?.connect(raw => {
      const next = parseJson(raw, null);
      if (!next) return;
      renderEngineState(next);
      if ($("settings-dialog")?.open && !$("voice-settings")?.hidden && next.message && activeProvider === "local_gptsovits") {
        setStatus(next.message, next.state === "error" ? "error" : next.state === "running" ? "success" : "");
      }
    });
    voiceBridge.testCompleted?.connect(raw => {
      const res = parseJson(raw, {ok: false, message: "试听失败。"});
      setStatus(res?.message || "", res?.ok ? "success" : "error");
    });
    voiceBridge.weightsCompleted?.connect(raw => {
      const res = parseJson(raw, {ok: false, message: "切换权重失败。"});
      setStatus(res?.message || "", res?.ok ? "success" : "error");
    });
    voiceBridge.voiceUploadCompleted?.connect(raw => {
      const res = parseJson(raw, {ok: false, message: "上传失败。"});
      if (res?.settings) renderForm(res.settings);
      else if (res?.uri && $("voice-sf-voice")) $("voice-sf-voice").value = res.uri;
      setStatus(res?.message || "", res?.ok ? "success" : "error");
    });
    voiceBridge.snapshot?.(raw => {
      const snap = parseJson(raw, null);
      if (snap) renderForm(snap);
    });
  }

  function openSettings() {
    clearFishKey = false;
    clearSfKey = false;
    setStatus("");
    voiceBridge?.snapshot?.(raw => {
      const snap = parseJson(raw, null);
      if (snap) renderForm(snap);
    });
  }

  return {init, openSettings, createMessageButton, syncMessageButtons};
})();
