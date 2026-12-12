"use strict";

window.FireflyVoice = (() => {
  let voiceBridge = null;
  let voiceState = null;
  let activeProvider = "local_gptsovits";
  const groupProviders = {local: "local_model", cloud: "cloud_siliconflow"};
  const panes = {
    cloud_fish: "fish", cloud_siliconflow: "siliconflow",
  };
  const clearKeys = new Set();
  const sfModel = "FunAudioLLM/CosyVoice2-0.5B";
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
    syncHeroBar();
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
    activeProvider = provider;
    const group = activeProvider.split("_")[0];
    groupProviders[group] = activeProvider;
    document.querySelectorAll("[data-voice-group]").forEach(btn => {
      btn.setAttribute("aria-pressed", String(btn.dataset.voiceGroup === group));
    });
    document.querySelectorAll("[data-voice-provider]").forEach(btn => {
      btn.setAttribute("aria-pressed", String(btn.dataset.voiceProvider === activeProvider));
    });
    for (const [id, pane] of Object.entries(panes)) {
      $(`voice-pane-${pane}`).hidden = activeProvider !== id;
    }
    $("voice-cloud-options").hidden = group !== "cloud";
    $("voice-local-library").hidden = group !== "local";
    const gpt = provider === "local_gptsovits" && Boolean(voiceState.local_model_id || voiceState.engine?.state === "external");
    $("voice-advanced-local").hidden = !gpt;
    $("voice-gpt-runtime").hidden = !gpt;
    syncHeroBar();
  }

  function renderModels(snap, configuredCount) {
    const models = snap.local_models || {};
    const current = models[snap.local_model_id];
    const labels = {gptsovits: "GPT-SoVITS", zipvoice: "ZipVoice", kokoro: "Kokoro", vits: "Piper / VITS", python: "自定义"};
    const select = $("voice-model-select");
    const options = Object.entries(models).map(([id, model]) => {
      const label = model.kind === "python" && model.engine !== "python" ? model.engine : labels[model.kind];
      return new Option(model.name.includes(label) ? model.name : `${model.name} · ${label}`, id);
    });
    if (!current) options.unshift(new Option("请选择模型整合包", ""));
    select.replaceChildren(...options);
    select.value = snap.local_model_id || "";
    const path = $("voice-model-path");
    path.textContent = current?.root || current?.path || "选择解压后的 TTS 引擎目录，应用会自动识别整合包。";
    path.title = path.textContent;
    const gpu = $("voice-gpu-pill");
    gpu.hidden = !snap.gptsovits_dir_info?.valid;
    gpu.textContent = snap.gptsovits_dir_info?.has_cuda ? "NVIDIA GPU" : "CPU 模式";
    const packs = $("voice-pack-select");
    const manual = current?.use_reference ? "手动设置参考音" : "使用整合包自带音色";
    packs.replaceChildren(new Option(current ? manual : "请先选择整合包", ""),
      ...Object.entries(snap.voice_packs || {}).map(([id, pack]) => new Option(pack.name, id)));
    packs.value = current?.pack_id || "";
    packs.disabled = !current;
    $("voice-import-pack").disabled = !current;
    $("voice-pack-manage").hidden = !current;
    $("voice-pack-remove").disabled = !current?.pack_id;
    const summary = $("voice-pack-summary");
    summary.title = snap.active_voice?.pack_dir || "";
    summary.textContent = !current ? "每个整合包会记住上次选择的语音包。"
      : current.use_reference ? (snap.active_voice?.ref_audio_path ? `已设置默认参考音与 ${configuredCount} 组情绪参考音` : "添加语音包，或在下方选择参考音并填写台词。")
      : current.kind === "python" ? summary.title || "可选择整合包配套的语音资源目录。"
      : `音色编号 ${current.sid} · 支持导入配套的音色配置包`;
    $("voice-adapter-ref").checked = Boolean(current?.use_reference);
    if (!current) return;
    $("voice-model-name").value = current.name;
    $("voice-model-speed-field").hidden = current.kind === "gptsovits";
    $("voice-model-speaker").hidden = current.use_reference || snap.active_voice?.sid != null;
    $("voice-model-sid").value = current.sid;
    $("voice-model-speed").value = current.speed;
    $("voice-adapter-ref-row").hidden = current.kind !== "python" || current.engine !== "python";
    $("voice-model-hint").textContent = current.adapter ? `加载脚本：${current.adapter}` : "";
  }

  function syncReference() {
    const fish = $("voice-fish-ref").checked;
    const sf = $("voice-sf-ref").checked;
    $("voice-fish-ref-id").closest(".voice-field").hidden = fish;
    $("voice-sf-presets").hidden = sf;
    $("voice-sf-voice").closest(".voice-field").hidden = sf;
    $("voice-sf-upload-btn").closest("details").hidden = sf;
    $("voice-cloud-reference").hidden = !activeProvider.startsWith("cloud_");
    $("voice-reference").hidden = !((activeProvider.startsWith("local_") && $("voice-adapter-ref").checked) ||
      (activeProvider === "local_gptsovits" && voiceState.engine?.state === "external") ||
      (activeProvider === "cloud_fish" && fish) || (activeProvider === "cloud_siliconflow" && sf));
  }

  function syncPreset() {
    let matched = false;
    document.querySelectorAll("[data-sf-voice-preset]").forEach(btn => {
      const active = $("voice-sf-model").value === sfModel &&
        $("voice-sf-voice").value === `${sfModel}:${btn.dataset.sfVoicePreset}`;
      btn.setAttribute("aria-pressed", String(active));
      matched ||= active;
    });
    $("voice-sf-custom").hidden = matched;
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
      } else {
        const ok = voiceState?.configured;
        heroPill.textContent = ok ? "已开启" : "待配置";
        heroPill.dataset.tone = ok ? "ok" : "warn";
      }
    }
    if (heroBtn) {
      if (playback.loading && playback.source_id?.startsWith("test:")) {
        heroBtn.textContent = "准备中…";
        heroBtn.disabled = true;
      } else if (activeProvider.startsWith("local_") && !voiceState?.local_model_id && voiceState?.engine?.state !== "external") {
        heroBtn.textContent = "试听声音";
        heroBtn.disabled = true;
      } else if (activeProvider === "local_model") {
        heroBtn.textContent = "加载并试听";
        heroBtn.disabled = !voiceState?.local_model_id;
      } else if (activeProvider === "local_gptsovits" && !localReady) {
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
    const input = $(badgeId.replace("-badge", ""));
    if (input) input.placeholder = configured ? "留空保留原密钥" :
      "粘贴从服务商复制的 API Key";
  }

  function renderEngineState(nextEngine) {
    if (nextEngine && typeof nextEngine === "object") {
      engine = nextEngine;
    }
    const banner = $("voice-engine-banner");
    const text = $("voice-engine-text");
    const startBtn = $("voice-engine-start");
    const stopBtn = $("voice-engine-stop");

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
    for (const key of ["fish", "sf", "model"]) {
      $(`voice-${key}-speed-value`).textContent = `${Number($(`voice-${key}-speed`).value).toFixed(2)}x`;
    }
  }

  function resetKeys() {
    clearKeys.clear();
    for (const key of ["fish", "sf"]) $(`voice-${key}-key`).value = "";
  }

  function saveAll(statusText = "", payload = collectPayload()) {
    if (!voiceBridge?.save) return;
    voiceBridge.save(JSON.stringify(payload), raw => {
      const res = parseJson(raw, {ok: false, error: "保存失败。"});
      if (res?.ok) {
        resetKeys();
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
    const voice = snap.active_voice || gs;
    const emotionRefs = voice.emotion_refs || {};
    const configuredCount = (snap.emotion_slots || []).filter(slot => Boolean(emotionRefs[slot.key]?.ref_audio_path)).length;
    renderModels(snap, configuredCount);
    for (const [key, config] of Object.entries({fish, sf})) {
      $(`voice-${key}-ref`).checked = Boolean(config.use_reference);
      renderKeyBadge(`voice-${key}-key-badge`, `voice-${key}-key-clear`, Boolean(config.has_key), clearKeys.has(key));
    }

    syncReference();
    $("voice-cloud-pack-summary").textContent = gs.pack_name || (gs.ref_audio_path ? "已配置参考音" : "请选择参考音");

    // Fish Audio fields
    if ($("voice-fish-url")) $("voice-fish-url").value = fish.base_url || "https://api.fish.audio";
    if ($("voice-fish-ref-id")) $("voice-fish-ref-id").value = fish.reference_id || "";
    if ($("voice-fish-model")) $("voice-fish-model").value = fish.model || "s3-pro-free";
    if ($("voice-fish-speed")) $("voice-fish-speed").value = String(fish.speed ?? 1.0);

    // SiliconFlow fields
    if ($("voice-sf-url")) $("voice-sf-url").value = sf.base_url || "https://api.siliconflow.cn/v1";
    if ($("voice-sf-model")) $("voice-sf-model").value = sf.model || "FunAudioLLM/CosyVoice2-0.5B";
    if ($("voice-sf-voice")) $("voice-sf-voice").value = sf.voice || "FunAudioLLM/CosyVoice2-0.5B:anna";
    if ($("voice-sf-speed")) $("voice-sf-speed").value = String(sf.speed ?? 1.0);
    syncPreset();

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
    if ($("voice-ref-audio")) $("voice-ref-audio").value = voice.ref_audio_path || "";
    if ($("voice-prompt-text")) $("voice-prompt-text").value = voice.prompt_text || "";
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
  }

  function collectPayload() {
    const emotionRefs = {};
    for (const slot of voiceState?.emotion_slots || []) {
      emotionRefs[slot.key] = {
        ref_audio_path: $(`voice-emo-ref-${slot.key}`)?.value.trim() || "",
        prompt_text: $(`voice-emo-prompt-${slot.key}`)?.value.trim() || "",
      };
    }
    const keyFields = key => ({use_reference: $(`voice-${key}-ref`).checked, api_key: $(`voice-${key}-key`).value.trim(), clear_key: clearKeys.has(key)});
    const payload = {
      provider: activeProvider,
      enabled: Boolean($("voice-enabled")?.checked),
      auto_play_chat: Boolean($("voice-auto-chat")?.checked),
      auto_play_companion: Boolean($("voice-auto-companion")?.checked),
      streaming_sentences: Boolean($("voice-streaming-sentences")?.checked),
      lip_sync_enabled: Boolean($("voice-lip-sync")?.checked),
      volume: Number($("voice-volume")?.value ?? 0.85),
      lip_sync_gain: Number($("voice-lip-gain")?.value ?? 1.35),
    };
    if (activeProvider.startsWith("local_") && voiceState?.local_model_id) {
      payload.model_edit = {name: $("voice-model-name").value.trim()};
      if (activeProvider === "local_model") {
        payload.model_edit.speed = Number($("voice-model-speed").value);
        if (!$("voice-model-speaker").hidden) payload.model_edit.sid = Number($("voice-model-sid").value);
        if (!$("voice-adapter-ref-row").hidden) payload.model_edit.use_reference = $("voice-adapter-ref").checked;
      }
    }
    if (activeProvider === "local_gptsovits") {
      payload.gptsovits = {
        base_url: $("voice-base-url")?.value.trim() || "http://127.0.0.1:9880",
        auto_start_server: Boolean($("voice-auto-start")?.checked),
        device: $("voice-device")?.value || "auto",
        text_lang: $("voice-text-lang")?.value || "zh",
        text_split_method: $("voice-split-method")?.value || "cut5",
        speed_factor: Number($("voice-speed")?.value ?? 1.0),
      };
    } else if (activeProvider === "cloud_fish") {
      payload.cloud = {fish_audio: {
        base_url: $("voice-fish-url").value.trim(),
        reference_id: $("voice-fish-ref-id").value.trim(),
        model: $("voice-fish-model").value,
        speed: Number($("voice-fish-speed").value),
        ...keyFields("fish"),
      }};
    } else if (activeProvider === "cloud_siliconflow") {
      payload.cloud = {siliconflow: {
        base_url: $("voice-sf-url").value.trim(),
        model: $("voice-sf-model").value.trim() || sfModel,
        voice: $("voice-sf-voice").value.trim(),
        speed: Number($("voice-sf-speed").value),
        ...keyFields("sf"),
      }};
    }
    if (!$("voice-reference").hidden) {
      const voice = {
        ref_audio_path: $("voice-ref-audio").value.trim(),
        prompt_text: $("voice-prompt-text").value.trim(),
        emotion_refs: emotionRefs,
      };
      if (activeProvider === "local_gptsovits") {
        voice.prompt_lang = $("voice-prompt-lang").value;
        voice.gpt_weights_path = $("voice-gpt-weights").value.trim();
        voice.sovits_weights_path = $("voice-sovits-weights").value.trim();
      }
      if (activeProvider.startsWith("local_") && voiceState.local_model_id) payload.voice_edit = voice;
      else payload.gptsovits = {...payload.gptsovits, ...voice};
    }
    return payload;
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

  function runStartAndTest() {
    if (!voiceBridge?.startAndTest) return;
    const text = $("voice-test-text")?.value.trim() || "";
    setStatus("正在准备试听…");
    voiceBridge.startAndTest(
      JSON.stringify({settings: collectPayload(), text, mood: ""}),
      raw => {
        const res = parseJson(raw, {ok: false, message: "试听启动失败。"});
        if (res?.status) renderEngineState(res.status);
        if (res?.ok) resetKeys();
        setStatus(res?.message || "", res?.ok ? "" : "error");
      },
    );
  }

  function bindUi() {
    if (bound) return;
    const panel = $("voice-settings");
    if (!panel) return;
    bound = true;

    document.querySelectorAll("[data-voice-group], [data-voice-provider]").forEach(btn => {
      btn.addEventListener("click", () => {
        const provider = btn.dataset.voiceProvider || groupProviders[btn.dataset.voiceGroup];
        if (provider === activeProvider) return;
        setStatus("");
        saveAll("", {provider});
      });
    });
    document.querySelectorAll("[data-add-model]").forEach(btn => {
      btn.addEventListener("click", () => {
        const custom = btn.hasAttribute("data-custom");
        voiceBridge.importLocalModel(btn.dataset.addModel, custom, $("voice-model-python").checked, raw => {
          const res = parseJson(raw);
          if (res?.cancelled) return;
          if (!res?.ok) return setStatus(res?.error || "添加模型失败。", "error");
          renderForm(res.settings);
          $("voice-model-custom").open = false;
          setStatus("已选中整合包，请选择配套语音包或直接试听。", "success");
        });
      });
    });
    $("voice-model-select").addEventListener("change", event => {
      saveAll("已切换整合包。", {local_model_id: event.target.value});
    });
    $("voice-pack-select").addEventListener("change", event => {
      saveAll("已切换语音包。", {voice_pack_id: event.target.value});
    });
    $("voice-pack-remove").addEventListener("click", () => {
      const key = voiceState.local_models[voiceState.local_model_id].pack_id;
      voiceBridge.removeVoicePack(key, raw => {
        const res = parseJson(raw);
        if (!res?.ok) return setStatus(res?.error || "移除失败。", "error");
        renderForm(res.settings);
        setStatus("已移除语音包记录，磁盘文件仍保留。", "success");
      });
    });
    $("voice-model-remove").addEventListener("click", () => {
      voiceBridge.removeLocalModel(voiceState.local_model_id, raw => {
        const res = parseJson(raw);
        if (!res?.ok) return setStatus(res?.error || "移除失败。", "error");
        renderForm(res.settings);
        setStatus("已从列表移除，磁盘文件仍保留。", "success");
      });
    });
    for (const key of ["fish", "sf", "adapter"]) {
      $(`voice-${key}-ref`).addEventListener("change", () => {
        syncReference();
        saveAll("");
      });
    }
    $("voice-save-reference").addEventListener("click", () => saveAll("参考音设置已保存。"));
    document.querySelectorAll("[data-voice-portal]").forEach(btn => {
      btn.addEventListener("click", () => voiceBridge?.openVoicePortal?.(btn.dataset.voicePortal, ok => {
        if (!ok) setStatus("无法打开系统浏览器，请检查默认浏览器设置。", "error");
      }));
    });

    // Instant-save switches & sliders
    for (const id of [
      "voice-enabled",
      "voice-auto-chat",
      "voice-auto-companion",
      "voice-lip-sync",
      "voice-auto-start",
      "voice-streaming-sentences",
      "voice-model-name",
      "voice-model-sid",
    ]) {
      $(id)?.addEventListener("change", () => saveAll(""));
    }
    for (const id of ["voice-volume", "voice-lip-gain", "voice-speed", "voice-fish-speed", "voice-sf-speed", "voice-model-speed"]) {
      $(id)?.addEventListener("input", syncRangeLabels);
      $(id)?.addEventListener("change", () => saveAll(""));
    }

    // Shared references and GPT-SoVITS controls
    function importPack() {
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
    }
    $("voice-import-pack").addEventListener("click", importPack);
    $("voice-cloud-import").addEventListener("click", importPack);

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

    for (const id of ["voice-start-and-test", "voice-fish-test", "voice-sf-test"]) {
      $(id).addEventListener("click", runStartAndTest);
    }

    for (const id of ["voice-stop-test", "voice-fish-stop", "voice-sf-stop"]) {
      $(id)?.addEventListener("click", () => voiceBridge?.stop?.(() => setStatus("已停止播放。")));
    }

    $("voice-fish-save")?.addEventListener("click", () => saveAll("Fish Audio 设置已保存。"));
    $("voice-sf-save")?.addEventListener("click", () => saveAll("硅基流动语音设置已保存。"));

    for (const key of ["fish", "sf"]) {
      const id = `voice-${key}-key`;
      $(`${id}-clear`).addEventListener("click", () => {
        clearKeys.add(key);
        $(id).value = "";
        renderKeyBadge(`${id}-badge`, `${id}-clear`, true, true);
        setStatus("点击保存后将清除已保存的密钥。");
      });
      $(id).addEventListener("input", () => {
        if ($(id).value.trim() && clearKeys.delete(key)) {
          renderKeyBadge(`${id}-badge`, `${id}-clear`, true, false);
          setStatus("");
        }
      });
    }

    // SiliconFlow preset voice chips
    document.querySelectorAll("[data-sf-voice-preset]").forEach(btn => {
      btn.addEventListener("click", () => {
        $("voice-sf-voice").value = `${sfModel}:${btn.dataset.sfVoicePreset}`;
        $("voice-sf-model").value = sfModel;
        syncPreset();
        setStatus("已选中预设音色，点击「保存并试听」试听。");
      });
    });
    $("voice-sf-voice").addEventListener("input", syncPreset);
    $("voice-sf-model").addEventListener("input", syncPreset);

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
    voiceBridge.previewProgress?.connect(message => {
      if (activeProvider === "local_model" && playback.loading) setStatus(message);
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
    resetKeys();
    setStatus("");
    voiceBridge?.snapshot?.(raw => {
      const snap = parseJson(raw, null);
      if (snap) renderForm(snap);
    });
  }

  return {init, openSettings, createMessageButton, syncMessageButtons};
})();
