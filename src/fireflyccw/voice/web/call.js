(() => {
  const params = new URLSearchParams(location.search);
  const token = params.get("token") || "";
  const withToken = (path) => `${path}?token=${encodeURIComponent(token)}`;

  const cssLink = document.getElementById("call-css-link");
  if (cssLink && !cssLink.href.includes("token=")) cssLink.href = withToken("/call.css");
  const avatarImg = document.getElementById("firefly-avatar");
  if (avatarImg) avatarImg.src = withToken("/avatar.png");

  const $ = (id) => document.getElementById(id);
  const timerEl = $("call-timer");
  const memoryBadge = $("memory-badge");
  const orbWrap = $("orb-wrap");
  const orbCanvas = $("orb-canvas");
  const bgCanvas = $("bg-motes");
  const statusPill = $("status-pill");
  const statusText = $("status-text");
  const statusHint = $("status-hint");
  const noticeBanner = $("notice-banner");
  const noticeText = $("notice-text");
  const noticeSettingsBtn = $("notice-settings-btn");
  const transcriptPanel = $("transcript-panel");
  const transcriptList = $("transcript-list");
  const transcriptEmpty = $("transcript-empty");
  const asrLatency = $("asr-latency");
  const modeHandsFree = $("mode-hands-free");
  const modePtt = $("mode-ptt");
  const pttHoldBtn = $("ptt-hold-btn");
  const pttHoldLabel = $("ptt-hold-label");
  const muteBtn = $("mute-btn");
  const interruptBtn = $("interrupt-btn");
  const subtitleBtn = $("subtitle-btn");
  const hangupBtn = $("hangup-btn");
  const pinBtn = $("pin-btn");
  const micSelectBtn = $("mic-select-btn");
  const micPopover = $("mic-popover");
  const micDeviceSelect = $("mic-device-select");
  const micMeterFill = $("mic-meter-fill");
  const stageMeterFill = $("stage-meter-fill");
  const bargeInToggle = $("barge-in-toggle");

  let ws = null;
  let startedAt = Date.now() / 1000;
  let callState = "connecting";
  let callMode = "hands_free";
  let isMuted = false;
  let isPinned = true;
  let pttHolding = false;
  let activeGeneration = 0;

  let playCtx = null;
  let playAnalyser = null;
  let playBins = null;
  let playNextTime = 0;
  let scheduledSources = [];
  let decodeQueue = Promise.resolve();
  let isPlayingAudio = false;
  let lastLipSent = 0;
  let backendMicLevel = 0;
  let micLevel = 0;
  let aiLevel = 0;

  let streamingAssistantEl = null;
  let streamingGeneration = -1;

  function sendJson(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
    }
  }

  let noticeAction = "";

  function showNotice(message, { level = "warn", showSettings = false, action = "" } = {}) {
    if (!message) {
      noticeBanner.hidden = true;
      noticeAction = "";
      return;
    }
    noticeText.textContent = message;
    noticeBanner.dataset.level = level;
    noticeAction = action || (showSettings ? "voice_settings" : "");
    if (noticeAction === "system_sound") {
      noticeSettingsBtn.textContent = "打开系统声音设置";
      noticeSettingsBtn.hidden = false;
    } else if (noticeAction === "voice_settings") {
      noticeSettingsBtn.textContent = "打开语音设置";
      noticeSettingsBtn.hidden = false;
    } else {
      noticeSettingsBtn.hidden = true;
    }
    noticeBanner.hidden = false;
  }

  function applyTheme(themeObj) {
    const mode = themeObj?.theme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = mode;
  }

  function updateStatusUI(state, detail) {
    callState = state || "listening";
    orbWrap.dataset.state = callState;
    statusPill.dataset.state = callState;

    const labels = {
      connecting: "正在建立通话连接…",
      listening: callMode === "ptt" ? (pttHolding ? "正在收音…" : "等待按键说话") : "聆听中",
      transcribing: "正在识别你的话…",
      thinking: "流萤正在想怎么回你…",
      speaking: "流萤说话中",
      muted: "麦克风已静音",
    };
    statusText.textContent = detail || labels[callState] || "通话中";

    if (callState === "muted") {
      statusHint.textContent = "点击下方「静音」恢复收音";
    } else if (callState === "speaking") {
      statusHint.textContent = callMode === "hands_free"
        ? "直接开口或点「打断」即可随时插话"
        : "按住 Space 或点「打断」即可插话";
    } else if (callMode === "ptt") {
      statusHint.textContent = "按住下方按钮或空格键说话，松开发送";
    } else {
      statusHint.textContent = "免提模式下直接开口说话，说完停顿片刻自动回应";
    }

    interruptBtn.disabled = !(callState === "speaking" || callState === "thinking" || isPlayingAudio);
  }

  function setModeUI(mode) {
    callMode = mode === "ptt" ? "ptt" : "hands_free";
    modeHandsFree.classList.toggle("active", callMode === "hands_free");
    modeHandsFree.setAttribute("aria-selected", String(callMode === "hands_free"));
    modePtt.classList.toggle("active", callMode === "ptt");
    modePtt.setAttribute("aria-selected", String(callMode === "ptt"));
    pttHoldBtn.hidden = callMode !== "ptt";
    updateStatusUI(callState);
  }

  function appendLine(role, text) {
    if (!text) return null;
    if (transcriptEmpty) transcriptEmpty.hidden = true;
    const row = document.createElement("div");
    row.className = `line-row ${role}`;
    const bubble = document.createElement("div");
    bubble.className = "line-bubble";
    bubble.textContent = text;
    row.appendChild(bubble);
    transcriptList.appendChild(row);
    while (transcriptList.children.length > 40) {
      const first = transcriptList.firstElementChild;
      if (first && first !== transcriptEmpty) first.remove();
      else break;
    }
    transcriptList.scrollTop = transcriptList.scrollHeight;
    return bubble;
  }

  function clearAudioPlayback(newGen) {
    if (typeof newGen === "number" && newGen >= activeGeneration) {
      activeGeneration = newGen;
    }
    for (const src of scheduledSources) {
      try { src.onended = null; src.stop(); } catch (_) {}
    }
    scheduledSources = [];
    if (playCtx) {
      playNextTime = playCtx.currentTime;
    }
    if (isPlayingAudio) {
      isPlayingAudio = false;
      sendJson({ type: "playback_state", playing: false, generation: activeGeneration });
      sendJson({ type: "lip_sync", level: 0 });
    }
    updateStatusUI(isMuted ? "muted" : "listening");
  }

  function ensurePlayContext() {
    if (!playCtx) {
      playCtx = new AudioContext();
      playAnalyser = playCtx.createAnalyser();
      playAnalyser.fftSize = 256;
      playAnalyser.smoothingTimeConstant = 0.72;
      playBins = new Uint8Array(playAnalyser.frequencyBinCount);
      playAnalyser.connect(playCtx.destination);
      playNextTime = playCtx.currentTime;
    }
    if (playCtx.state === "suspended") {
      playCtx.resume().catch(() => {});
    }
    return playCtx;
  }

  function enqueueAudioFrame(arrayBuffer) {
    if (arrayBuffer.byteLength <= 8) return;
    const view = new DataView(arrayBuffer);
    const gen = view.getUint32(0, true);
    if (gen < activeGeneration) return;
    activeGeneration = gen;
    const wavBytes = arrayBuffer.slice(8);

    decodeQueue = decodeQueue.then(async () => {
      if (gen < activeGeneration) return;
      const ctx = ensurePlayContext();
      let decoded;
      try {
        decoded = await ctx.decodeAudioData(wavBytes);
      } catch (_) {
        return;
      }
      if (gen < activeGeneration) return;
      const source = ctx.createBufferSource();
      source.buffer = decoded;
      source.connect(playAnalyser);
      const startAt = Math.max(ctx.currentTime + 0.015, playNextTime);
      playNextTime = startAt + decoded.duration;
      scheduledSources.push(source);

      if (!isPlayingAudio) {
        isPlayingAudio = true;
        sendJson({ type: "playback_state", playing: true, generation: gen });
        updateStatusUI("speaking");
      }

      source.onended = () => {
        scheduledSources = scheduledSources.filter((s) => s !== source);
        if (scheduledSources.length === 0 && isPlayingAudio) {
          isPlayingAudio = false;
          sendJson({ type: "playback_state", playing: false, generation: activeGeneration });
          sendJson({ type: "lip_sync", level: 0 });
          if (callState === "speaking") {
            updateStatusUI(isMuted ? "muted" : "listening");
          }
        }
      };
      source.start(startAt);
    }).catch(() => {});
  }

  function renderDeviceOptions(devices, selectedId) {
    if (!micDeviceSelect) return;
    micDeviceSelect.innerHTML = "";
    if (!Array.isArray(devices) || !devices.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "未检测到麦克风";
      micDeviceSelect.appendChild(opt);
      return;
    }
    for (const dev of devices) {
      const opt = document.createElement("option");
      opt.value = dev.id || "";
      opt.textContent = dev.default ? `${dev.label}（默认）` : dev.label;
      micDeviceSelect.appendChild(opt);
    }
    if (selectedId) micDeviceSelect.value = selectedId;
  }

  function connectWs() {
    const wsUrl = `ws://${location.host}/ws?token=${encodeURIComponent(token)}`;
    ws = new WebSocket(wsUrl);
    ws.binaryType = "arraybuffer";

    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        enqueueAudioFrame(ev.data);
        return;
      }
      let msg;
      try { msg = JSON.parse(ev.data); } catch (_) { return; }
      if (!msg || typeof msg !== "object") return;

      if (msg.type === "init") {
        startedAt = msg.startedAt || (Date.now() / 1000);
        if (msg.theme) applyTheme(msg.theme);
        isMuted = Boolean(msg.muted);
        muteBtn.classList.toggle("muted", isMuted);
        muteBtn.setAttribute("aria-pressed", String(isMuted));
        if (bargeInToggle) bargeInToggle.checked = msg.allowBargeIn !== false;
        renderDeviceOptions(msg.devices || [], msg.selectedDeviceId || "");
        setModeUI(msg.mode || "hands_free");
        const diag = msg.diagnostics || {};
        if (!diag.micActive) {
          showNotice("未成功打开麦克风，请点右上角麦克风图标切换输入设备。", { level: "error" });
        } else if (diag.systemMuted) {
          showNotice(`Windows 系统已将「${diag.micLabel || "当前麦克风"}」静音（音量 ${diag.systemVolume ?? 0}%），请取消系统静音。`, { level: "error", action: "system_sound" });
        } else if (typeof diag.systemVolume === "number" && diag.systemVolume <= 10) {
          showNotice(`「${diag.micLabel || "当前麦克风"}」系统输入音量仅 ${diag.systemVolume}%，建议调大后再通话。`, { level: "warn", action: "system_sound" });
        } else if (!diag.asrAvailable) {
          showNotice("未检测到本地语音识别模型（SenseVoice），请确认 %LOCALAPPDATA%\\FireFlyCCW\\asr。", { level: "error" });
        } else if (!diag.ttsConfigured) {
          showNotice("尚未配置流萤语音合成引擎，通话将只显示文字回复。", { level: "warn", showSettings: true });
        } else {
          showNotice("");
        }
      } else if (msg.type === "devices") {
        renderDeviceOptions(msg.devices || [], msg.selectedDeviceId || "");
      } else if (msg.type === "mic_level") {
        backendMicLevel = Math.max(0, Math.min(1, Number(msg.level) || 0));
      } else if (msg.type === "theme") {
        applyTheme(msg);
      } else if (msg.type === "mode") {
        setModeUI(msg.mode);
      } else if (msg.type === "state") {
        updateStatusUI(msg.state, msg.detail || "");
      } else if (msg.type === "clear_audio") {
        streamingAssistantEl = null;
        clearAudioPlayback(msg.generation);
      } else if (msg.type === "transcript") {
        streamingAssistantEl = null;
        appendLine("user", msg.text);
        if (msg.asrMs) {
          asrLatency.textContent = `识别 ${msg.asrMs} ms`;
          asrLatency.hidden = false;
        }
      } else if (msg.type === "assistant_delta") {
        if (!streamingAssistantEl || streamingGeneration !== msg.generation) {
          streamingAssistantEl = appendLine("assistant", msg.text);
          streamingGeneration = msg.generation;
        } else {
          streamingAssistantEl.textContent = msg.text;
          transcriptList.scrollTop = transcriptList.scrollHeight;
        }
      } else if (msg.type === "assistant_done") {
        if (streamingAssistantEl && streamingGeneration === msg.generation) {
          streamingAssistantEl.textContent = msg.text;
        } else if (msg.text) {
          appendLine("assistant", msg.text);
        }
        streamingAssistantEl = null;
        transcriptList.scrollTop = transcriptList.scrollHeight;
      } else if (msg.type === "memory_saved") {
        memoryBadge.textContent = "已记住这段对话";
        memoryBadge.classList.add("flash");
        setTimeout(() => {
          memoryBadge.classList.remove("flash");
          memoryBadge.textContent = "记忆同步中";
        }, 2600);
      } else if (msg.type === "notice") {
        showNotice(msg.message, {
          level: msg.level || "warn",
          action: msg.action || "",
          showSettings: !msg.action && String(msg.message || "").includes("语音合成"),
        });
      }
    };

    ws.onclose = () => {
      updateStatusUI("connecting", "通话连接已断开");
    };
  }

  // Controls
  modeHandsFree.onclick = () => sendJson({ type: "set_mode", mode: "hands_free" });
  modePtt.onclick = () => sendJson({ type: "set_mode", mode: "ptt" });

  function setPttHolding(active) {
    if (callMode !== "ptt" || isMuted) return;
    if (active === pttHolding) return;
    pttHolding = active;
    pttHoldBtn.classList.toggle("holding", active);
    pttHoldLabel.textContent = active ? "松开发送给流萤…" : "按住说话 · 或按住 Space 键";
    sendJson({ type: "ptt", active });
    if (active) updateStatusUI("listening", "正在收音…");
  }

  pttHoldBtn.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    pttHoldBtn.setPointerCapture?.(e.pointerId);
    setPttHolding(true);
  });
  pttHoldBtn.addEventListener("pointerup", () => setPttHolding(false));
  pttHoldBtn.addEventListener("pointercancel", () => setPttHolding(false));

  window.addEventListener("keydown", (e) => {
    if (e.code === "Space" && !e.repeat && document.activeElement?.tagName !== "SELECT") {
      if (callMode === "ptt") {
        e.preventDefault();
        setPttHolding(true);
      } else if (callState === "speaking" || callState === "thinking" || isPlayingAudio) {
        e.preventDefault();
        sendJson({ type: "interrupt" });
      }
    }
  });
  window.addEventListener("keyup", (e) => {
    if (e.code === "Space" && callMode === "ptt") {
      e.preventDefault();
      setPttHolding(false);
    }
  });

  muteBtn.onclick = () => {
    isMuted = !isMuted;
    muteBtn.classList.toggle("muted", isMuted);
    muteBtn.setAttribute("aria-pressed", String(isMuted));
    muteBtn.querySelector("span").textContent = isMuted ? "已静音" : "静音";
    sendJson({ type: "set_muted", muted: isMuted });
  };

  interruptBtn.onclick = () => {
    sendJson({ type: "interrupt" });
    clearAudioPlayback(activeGeneration + 1);
  };

  subtitleBtn.onclick = () => {
    const collapsed = transcriptPanel.classList.toggle("collapsed");
    subtitleBtn.classList.toggle("active", !collapsed);
    subtitleBtn.setAttribute("aria-pressed", String(!collapsed));
  };

  hangupBtn.onclick = () => {
    clearAudioPlayback(activeGeneration + 1);
    sendJson({ type: "hangup" });
  };

  pinBtn.onclick = () => {
    isPinned = !isPinned;
    pinBtn.classList.toggle("active", isPinned);
    pinBtn.setAttribute("aria-pressed", String(isPinned));
    sendJson({ type: "set_pin", pinned: isPinned });
  };

  micSelectBtn.onclick = (e) => {
    e.stopPropagation();
    const opening = micPopover.hidden;
    micPopover.hidden = !opening;
    micSelectBtn.setAttribute("aria-expanded", String(opening));
    if (opening) sendJson({ type: "refresh_devices" });
  };

  document.addEventListener("click", (e) => {
    if (!micPopover.hidden && !micPopover.contains(e.target) && e.target !== micSelectBtn) {
      micPopover.hidden = true;
      micSelectBtn.setAttribute("aria-expanded", "false");
    }
  });

  micDeviceSelect.onchange = () => {
    sendJson({ type: "select_device", deviceId: micDeviceSelect.value || "" });
    micPopover.hidden = true;
    micSelectBtn.setAttribute("aria-expanded", "false");
  };

  if (bargeInToggle) {
    bargeInToggle.onchange = () => {
      sendJson({ type: "set_barge_in", enabled: bargeInToggle.checked });
    };
  }

  noticeSettingsBtn.onclick = () => {
    if (noticeAction === "system_sound") sendJson({ type: "open_system_sound" });
    else sendJson({ type: "open_voice_settings" });
  };

  // Call timer
  setInterval(() => {
    const elapsed = Math.max(0, Math.floor(Date.now() / 1000 - startedAt));
    const mm = String(Math.floor(elapsed / 60)).padStart(2, "0");
    const ss = String(elapsed % 60).padStart(2, "0");
    timerEl.textContent = `${mm}:${ss}`;
  }, 500);

  // Ambient firefly motes + 60fps reactive orb visualizer
  const motes = Array.from({ length: 22 }, () => ({
    x: Math.random(),
    y: Math.random(),
    r: 1.2 + Math.random() * 2.2,
    vx: (Math.random() - 0.5) * 0.00025,
    vy: -0.00012 - Math.random() * 0.00025,
    phase: Math.random() * Math.PI * 2,
    warm: Math.random() > 0.55,
  }));

  function sampleLevel(analyser, bins) {
    if (!analyser || !bins) return 0;
    analyser.getByteTimeDomainData(bins);
    let sum = 0;
    for (let i = 0; i < bins.length; i++) {
      const v = (bins[i] - 128) / 128;
      sum += v * v;
    }
    return Math.min(1, Math.sqrt(sum / bins.length) * 3.4);
  }

  function renderFrame(now) {
    // Background motes
    if (bgCanvas) {
      const dpr = window.devicePixelRatio || 1;
      const w = bgCanvas.clientWidth;
      const h = bgCanvas.clientHeight;
      if (bgCanvas.width !== Math.round(w * dpr) || bgCanvas.height !== Math.round(h * dpr)) {
        bgCanvas.width = Math.round(w * dpr);
        bgCanvas.height = Math.round(h * dpr);
      }
      const bctx = bgCanvas.getContext("2d");
      bctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      bctx.clearRect(0, 0, w, h);
      for (const m of motes) {
        m.x = (m.x + m.vx + 1) % 1;
        m.y = (m.y + m.vy + 1) % 1;
        const alpha = 0.16 + 0.35 * (0.5 + 0.5 * Math.sin(now * 0.0016 + m.phase));
        bctx.beginPath();
        bctx.arc(m.x * w, m.y * h, m.r, 0, Math.PI * 2);
        bctx.fillStyle = m.warm ? `rgba(243,200,123,${alpha})` : `rgba(75,209,171,${alpha})`;
        bctx.fill();
      }
    }

    // Audio levels + Live2D lip sync relay
    const rawMic = isMuted ? 0 : backendMicLevel;
    const rawAi = isPlayingAudio ? sampleLevel(playAnalyser, playBins) : 0;
    micLevel = micLevel * 0.65 + rawMic * 0.35;
    aiLevel = aiLevel * 0.65 + rawAi * 0.35;

    const pct = `${Math.round(micLevel * 100)}%`;
    if (micMeterFill) micMeterFill.style.width = pct;
    if (stageMeterFill) stageMeterFill.style.width = callState === "speaking" ? `${Math.round(aiLevel * 100)}%` : pct;

    if (isPlayingAudio && now - lastLipSent > 48) {
      lastLipSent = now;
      sendJson({ type: "lip_sync", level: Math.min(1, Math.pow(aiLevel, 0.75) * 1.15) });
    }

    // Orb aura canvas
    if (orbCanvas) {
      const ctx = orbCanvas.getContext("2d");
      const size = orbCanvas.width;
      const cx = size / 2, cy = size / 2;
      ctx.clearRect(0, 0, size, size);

      const level = callState === "speaking" ? aiLevel : (callState === "muted" ? 0 : micLevel);
      const baseR = 78;
      const breathe = Math.sin(now * 0.0024) * 3.5;

      // Soft radial glow
      const grad = ctx.createRadialGradient(cx, cy, baseR * 0.55, cx, cy, baseR + 46 + level * 26);
      if (callState === "speaking") {
        grad.addColorStop(0, "rgba(75,209,171,0.38)");
        grad.addColorStop(0.55, "rgba(243,200,123,0.22)");
        grad.addColorStop(1, "rgba(75,209,171,0)");
      } else if (callState === "thinking" || callState === "transcribing") {
        grad.addColorStop(0, "rgba(243,200,123,0.30)");
        grad.addColorStop(0.6, "rgba(75,209,171,0.14)");
        grad.addColorStop(1, "rgba(243,200,123,0)");
      } else {
        grad.addColorStop(0, `rgba(75,209,171,${0.18 + level * 0.32})`);
        grad.addColorStop(1, "rgba(75,209,171,0)");
      }
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, baseR + 48 + level * 26, 0, Math.PI * 2);
      ctx.fill();

      // Organic reactive wave ring
      const points = 64;
      for (let ring = 0; ring < 2; ring++) {
        ctx.beginPath();
        const rBase = baseR + 10 + ring * 14 + breathe * (ring ? -0.6 : 1);
        const amp = (callState === "thinking" || callState === "transcribing")
          ? 4.5
          : (2.5 + level * (ring ? 18 : 26));
        for (let i = 0; i <= points; i++) {
          const theta = (i / points) * Math.PI * 2;
          const wave = Math.sin(theta * (ring ? 5 : 3) + now * (ring ? -0.0038 : 0.0045)) * amp * 0.6
                     + Math.cos(theta * 7 - now * 0.003) * amp * 0.4;
          const r = rBase + wave;
          const x = cx + Math.cos(theta) * r;
          const y = cy + Math.sin(theta) * r;
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.closePath();
        ctx.lineWidth = ring === 0 ? 2.2 : 1.3;
        ctx.strokeStyle = callState === "speaking"
          ? (ring === 0 ? "rgba(75,209,171,0.82)" : "rgba(243,200,123,0.52)")
          : (callState === "thinking" || callState === "transcribing")
            ? (ring === 0 ? "rgba(243,200,123,0.72)" : "rgba(75,209,171,0.36)")
            : (ring === 0 ? `rgba(75,209,171,${0.42 + level * 0.5})` : `rgba(243,200,123,${0.2 + level * 0.35})`);
        ctx.stroke();
      }
    }

    requestAnimationFrame(renderFrame);
  }

  requestAnimationFrame(renderFrame);
  connectWs();
})();
