"use strict";

window.FireflyCode = (() => {
  const isProjectMode = mode => mode === "writing" || mode === "code";
  const copy = {
    brand: "编程工作台",
    heading: "代码仓库",
    greeting: "开始一个编程任务",
    subtitle: "打开本地代码库，浏览结构、修改源码并在审视区核对差异。",
    placeholder: "描述需求、粘贴报错或指定要查看的文件…",
    newProject: "新建项目",
    openProject: "打开代码库",
  };
  const permissionLabels = {request_review: "审批模式", turbo: "Turbo"};
  const statusLabels = {
    pending_approval: "审批中", running: "运行中", completed: "成功",
    failed: "失败", denied: "已拒绝", cancelled: "已中止", stopped: "已停止", timeout: "超时",
  };
  const riskLabels = {low: "低风险", medium: "中风险", high: "高风险"};
  const codeModes = {
    implement: "开发",
    plan: "规划 · 只读",
    debug: "排错",
    review: "审查 · 只读",
  };
  const contextIcons = {file: "▤", folder: "□", git_diff: "⑂", terminal: "›_"};
  const inclusionLabels = {included: "已载入", partial: "部分载入", unavailable: "未读到内容", omitted: "超出上限"};
  const memoryKinds = {guardrail: "红线", command: "命令", convention: "约定", pitfall: "排错"};
  let bridge = null, state = null, pendingApproval = null, terminalLogs = [];
  let terminalDraft = null;
  const terminalDrafts = new Map();
  const conversationTitles = new Map();
  let memory = null, memoryState = null, memoryFilter = "all";
  let approvalLocked = false, bound = false, permissionOpen = false;
  const stopRequestedIds = new Set();
  let contextOpen = false, contextTimer = 0, searchId = 0, activeSearch = null, scopeId = 0;

  const $ = id => document.getElementById(id);
  const text = (tag, value = "", className = "") => {
    const node = document.createElement(tag);
    node.textContent = value;
    if (className) node.className = className;
    return node;
  };
  const svg = paths => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    node.setAttribute("viewBox", "0 0 24 24");
    node.setAttribute("aria-hidden", "true");
    for (const d of paths) {
      const path = document.createElementNS(node.namespaceURI, "path");
      path.setAttribute("d", d);
      node.append(path);
    }
    return node;
  };
  const parse = raw => {
    try {
      const value = window.FireflyBridgeUtils?.parseBridgeJson
        ? window.FireflyBridgeUtils.parseBridgeJson(raw)
        : JSON.parse(raw);
      return value && typeof value === "object" ? value : null;
    } catch (_) { return null; }
  };
  const currentConversation = () => state?.active || "";
  const currentMode = () => state?.mode || document.body?.dataset?.appMode || "chat";
  const isCode = () => currentMode() === "code";
  const callback = (method, args = []) => new Promise(resolve => {
    try {
      if (typeof bridge?.[method] !== "function") return resolve(null);
      bridge[method](...args, raw => resolve(parse(raw) || {}));
    } catch (_) { resolve(null); }
  });
  const memoryCallback = (method, args = []) => new Promise(resolve => {
    try {
      if (typeof memory?.[method] !== "function") return resolve(null);
      memory[method](...args, raw => resolve(parse(raw) || {}));
    } catch (_) { resolve(null); }
  });

  function closeContextMenu() {
    setContextOpen(false);
  }

  function positionPopover(trigger, popover) {
    if (!trigger || !popover || popover.hidden) return;
    const rect = trigger.getBoundingClientRect();
    const spaceAbove = rect.top - 72;
    const spaceBelow = window.innerHeight - rect.bottom - 16;
    const openUp = spaceAbove >= 260 || spaceAbove >= spaceBelow;
    popover.style.top = openUp ? "auto" : "calc(100% + 10px)";
    popover.style.bottom = openUp ? "calc(100% + 10px)" : "auto";
    popover.style.maxHeight = `${Math.max(220, Math.floor(openUp ? spaceAbove : spaceBelow))}px`;
  }

  function setContextOpen(open) {
    contextOpen = Boolean(open && isCode());
    if (contextOpen) hideCompletions();
    const trigger = $("code-context-trigger"), popover = $("code-context-popover");
    trigger?.setAttribute("aria-expanded", String(contextOpen));
    if (popover) {
      popover.hidden = !contextOpen;
      if (contextOpen) {
        popover.scrollTop = 0;
        positionPopover(trigger, popover);
      }
    }
    showContextSection("");
  }

  function showContextSection(section) {
    if (section !== "picker" && activeSearch?.target === "code-context-results") cancelSearch();
    for (const id of ["code-context-picker"]) {
      const element = $(id);
      if (element) element.hidden = id !== `code-context-${section}`;
    }
    if ($("code-context-main")) $("code-context-main").hidden = section === "picker";
    if (section === "picker") $("code-context-search")?.focus();
    if (section === "picker") searchContext(
      $("code-context-search")?.value || "",
      document.querySelector("[data-context-kind].active")?.dataset.contextKind || ""
    );
  }

  function fillContextChips(strip, refs, editable = false) {
    strip.replaceChildren();
    refs.forEach(ref => {
      const chip = text("span", "", "code-context-chip");
      chip.title = ref.path || ref.label || "";
      const open = ref.kind === "file" || ref.kind === "terminal";
      const label = text(open ? "button" : "span", ref.label || ref.path || "上下文", "code-context-label");
      if (open) {
        label.type = "button";
        label.title = ref.kind === "file" ? "打开当前工作区文件 " + ref.path : "查看当前会话终端";
        label.onclick = () => ref.kind === "file" ? window.workspaceUI.edit(ref.path)
          : window.FireflyWritingPane.setTerminalOpen(true, true);
      }
      chip.append(text("span", contextIcons[ref.kind] || "•", "code-context-chip-icon"), label);
      if (!editable && inclusionLabels[ref.inclusion]) {
        chip.dataset.inclusion = ref.inclusion;
        const badge = text("span", inclusionLabels[ref.inclusion], "code-context-inclusion");
        if (ref.inclusion === "omitted") badge.title = "本轮引用已超过 24,000 字符，未加入此项。";
        if (ref.inclusion === "unavailable") badge.title = "未取得内容，请检查路径、文件大小或记录是否可用。";
        chip.append(badge);
      }
      strip.append(chip);
      if (!editable) return;
      const remove = text("button", "×", "code-context-chip-remove");
      remove.type = "button";
      remove.setAttribute("aria-label", `移除 ${ref.label || ref.path || "上下文"}`);
      remove.onclick = () => bridge?.removeCodeContextRef?.(ref.id);
      chip.append(remove);
    });
  }

  function renderContextChips() {
    const strip = $("code-context-chips");
    if (!strip) return;
    const refs = Array.isArray(state?.code_context_refs) ? state.code_context_refs : [];
    strip.hidden = !isCode() || !refs.length;
    fillContextChips(strip, refs, true);
  }

  function renderCodeMode() {
    const mode = codeModes[state?.code_mode] ? state.code_mode : "implement";
    const badge = $("code-active-mode-badge"), label = $("code-active-mode-label");
    if (badge) badge.hidden = !isCode() || mode === "implement";
    if (label) label.textContent = codeModes[mode];
    document.querySelectorAll("[data-code-mode]").forEach(item => {
      const active = item.dataset.codeMode === mode;
      item.classList.toggle("active", active);
      item.setAttribute("aria-checked", String(active));
    });
  }

  function renderContextMenu() {
    const trigger = $("code-context-trigger"), search = $("code-web-search");
    if (trigger) trigger.hidden = !isCode();
    if (search) search.checked = state?.code_web_search !== false;
    const attach = $("attach");
    if (attach) attach.hidden = isCode();
  }

  function renderMemory() {
    const list = $("code-memory-list"), badge = $("code-memory-badge");
    if (!list) return;
    const entries = Array.isArray(memoryState?.entries) ? memoryState.entries : [];
    const filtered = memoryFilter === "all" ? entries : entries.filter(item => item.kind === memoryFilter);
    if (badge) {
      badge.textContent = entries.length ? String(entries.length) : "";
      badge.hidden = !isCode() || !entries.length;
    }
    const docs = $("code-memory-repo-docs");
    if (docs) {
      const repoDocs = memoryState?.repo_docs || [];
      docs.hidden = !repoDocs.length;
      docs.textContent = repoDocs.length ? `已自动载入：${repoDocs.join("、")}` : "";
    }
    const project = $("code-memory-project");
    if (project) project.textContent = memoryState?.project_name || state?.active_project || "尚未选择项目";
    list.replaceChildren();
    if (!filtered.length) {
      list.append(text("p", "暂无工程记忆。", "code-memory-empty"));
      return;
    }
    filtered.forEach(entry => {
      const card = text("article", "", "code-memory-card");
      const head = text("div", "", "code-memory-card-head");
      head.append(text("span", memoryKinds[entry.kind] || entry.kind, `code-memory-kind code-memory-kind-${entry.kind}`), text("strong", entry.title || "未命名规则"));
      card.append(head, text("p", entry.content || ""));
      const actions = text("div", "", "code-memory-card-actions");
      const lock = text("button", entry.locked ? "已锁定" : "未锁定", "text-button");
      lock.type = "button";
      lock.onclick = () => memoryCallback("setCodeMemoryLocked", [entry.id, !entry.locked]).then(refreshMemory);
      const remove = text("button", "删除", "text-button");
      remove.type = "button";
      remove.disabled = Boolean(entry.locked);
      remove.onclick = () => memoryCallback("deleteCodeMemory", [entry.id]).then(refreshMemory);
      actions.append(lock, remove);
      card.append(actions);
      list.append(card);
    });
  }

  function refreshMemory() {
    if (!memory || !isCode()) return;
    memoryCallback("codeSnapshot").then(result => {
      if (result?.ok !== false) {
        memoryState = result || {entries: []};
        renderMemory();
      }
    });
  }

  function cancelSearch() {
    clearTimeout(contextTimer);
    if (activeSearch?.target === "code-context-results") $("code-context-search").removeAttribute("aria-activedescendant");
    activeSearch = null;
  }

  function hideCompletions() {
    if (activeSearch?.token) cancelSearch();
    $("code-mention-popover").hidden = $("code-slash-popover").hidden = true;
    $("input").removeAttribute("aria-activedescendant");
  }

  function highlight(list, row, scroll = false) {
    list.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
    const input = $(list.id === "code-context-results" ? "code-context-search" : "input");
    if (!row) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    row.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", row.id);
    if (scroll) row.scrollIntoView({block: "nearest"});
  }

  function searchContext(query, kind = "", token = null) {
    if (!isCode()) return;
    cancelSearch();
    const target = token ? "code-mention-results" : "code-context-results";
    const list = $(target);
    const id = ++searchId;
    activeSearch = {id, target, token, pending: true};
    highlight(list, null);
    list.replaceChildren(text("p", "正在搜索…", "code-context-empty"));
    contextTimer = setTimeout(() => bridge.requestCodeContext(id, query, kind), 100);
  }

  function showSearchResults(id, raw) {
    if (id !== activeSearch?.id || !isCode()) return;
    const search = activeSearch;
    search.pending = false;
    const list = $(search.target), result = parse(raw);
    list.replaceChildren();
    if (!result?.items?.length) {
      const message = result?.ok ? "没有匹配的仓库上下文。" : result?.error || "搜索失败，请重试。";
      list.append(text("p", message, "code-context-empty"));
      return;
    }
    result.items.forEach((item, index) => {
      const row = text("button", "", "code-context-result");
      row.type = "button";
      row.id = list.id + "-" + index;
      row.setAttribute("role", "option");
      row.dataset.kind = item.kind;
      row.dataset.path = item.path;
      row.append(text("span", contextIcons[item.kind] || "•", "code-context-result-icon"), text("span", item.label));
      row.title = item.path || item.label;
      row.onmousedown = event => event.preventDefault();
      row.onclick = () => addContext(item, search);
      list.append(row);
    });
    highlight(list, list.firstElementChild);
  }

  async function addContext(item, search = null) {
    if (search && activeSearch !== search) return;
    const token = search?.token;
    const input = $("input");
    if (token && !sameMention(token)) return hideCompletions();
    const scope = scopeId;
    const result = await callback("addCodeContextRef", [item.kind, item.path, item.label]);
    if (scope !== scopeId || (search && activeSearch !== search)) return;
    if (!result?.ok) {
      window.revealNotice(result?.error || "无法添加代码上下文。");
      return;
    }
    if (token && sameMention(token)) {
      const space = /^\s/.test(input.value.slice(token.end)) ? "" : " ";
      input.setRangeText("@" + item.label + space, token.start, token.end, "end");
      input.dispatchEvent(new Event("input", {bubbles: true}));
      hideCompletions();
    }
    closeContextMenu();
    input.focus();
  }

  function insertInput(value) {
    const input = $("input");
    if (!input) return;
    input.value = value;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    input.focus();
    input.selectionStart = input.selectionEnd = input.value.length;
  }

  function addQuickContext(kind) {
    if (kind === "at") {
      insertInput(`${$("input")?.value || ""}@`);
      closeContextMenu();
      return;
    }
    const item = kind === "git_diff"
      ? {kind: "git_diff", path: "git:diff", label: "@git:diff"}
      : {kind: "terminal", path: "terminal", label: "@terminal"};
    addContext(item);
  }

  function selectSlash(command, fromMenu = false) {
    closeContextMenu();
    const draft = fromMenu ? $("input").value : "";
    if (command === "/compact") {
      if (fromMenu) {
        if (canSendInCurrent(state)) bridge.send(command);
      } else {
        insertInput(command);
        $("composer").requestSubmit();
      }
    } else {
      insertInput(command + " " + draft.replace(/^\/(plan|review|test|fix)(?:\s+|$)/, ""));
    }
    hideCompletions();
  }

  function mentionToken() {
    const input = $("input");
    if (!input || !isCode() || input.selectionStart !== input.selectionEnd) return null;
    const before = input.value.slice(0, input.selectionStart);
    const match = before.match(/(?:^|[^\w.@+-])@([^\s@]*)$/);
    return match ? {query: match[1], start: before.length - match[1].length - 1, end: before.length} : null;
  }

  function sameMention(token) {
    const now = mentionToken();
    return now?.start === token.start && now.query === token.query;
  }

  function onInput() {
    if (!isCode()) return;
    hideCompletions();
    const token = mentionToken();
    const slash = $("input").value.match(/^\/([^\s]*)$/);
    if (slash) renderSlashMatches(slash[1]);
    else if (token) {
      $("code-mention-popover").hidden = false;
      searchContext(token.query, "", token);
    }
  }

  function renderSlashMatches(query) {
    const list = $("code-slash-results");
    list.replaceChildren();
    [["/plan", "只读规划"], ["/review", "只读代码审查"], ["/test", "运行并修复测试"], ["/fix", "结合报错排错"], ["/compact", "压缩上下文"]]
      .filter(([command]) => command.slice(1).startsWith(query))
      .forEach(([command, description]) => {
        const row = text("button", "", "code-slash-result");
        row.type = "button";
        row.id = "code-slash-" + command.slice(1);
        row.setAttribute("role", "option");
        row.append(text("strong", command), text("span", description));
        row.onclick = () => selectSlash(command);
        list.append(row);
      });
    $("code-slash-popover").hidden = !list.childElementCount;
    highlight(list, list.firstElementChild);
  }

  function onInputKeydown(event) {
    if (!isCode() || event.isComposing || event.keyCode === 229) return false;
    const picker = event.target === $("code-context-search");
    const list = picker ? $("code-context-results")
      : !$("code-mention-popover").hidden ? $("code-mention-results")
      : !$("code-slash-popover").hidden ? $("code-slash-results") : null;
    if (!list) return false;
    if (event.key === "Escape") {
      event.preventDefault();
      if (picker) closeContextMenu();
      else hideCompletions();
      return true;
    }
    if (event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return false;
    if (activeSearch?.token && !sameMention(activeSearch.token)) {
      hideCompletions();
      return false;
    }
    const rows = [...list.querySelectorAll('[role="option"]')];
    const current = rows.findIndex(row => row.getAttribute("aria-selected") === "true");
    if (rows.length && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      highlight(list, rows[(current + delta + rows.length) % rows.length], true);
      return true;
    }
    if (event.key !== "Enter" && event.key !== "Tab") return false;
    // Enter on a complete command follows the user's normal send shortcut.
    if (event.key === "Enter" && list.id === "code-slash-results" && rows.length === 1
        && rows[0].querySelector("strong").textContent === $("input").value) return false;
    if (current < 0 && !(event.key === "Enter" && (picker || activeSearch?.pending))) return false;
    event.preventDefault();
    rows[current]?.click();
    return true;
  }

  function syncMode(mode) {
    const code = mode === "code";
    const writingLabel = state?.writing_track === "novel" ? "小说写作" : "学术写作";
    const themeSubtitles = {classic: "筑梦萤火", spring: "春日手信", afterflare: "流萤·末光", sam: "焦土铁骑"};
    const chatBrandSubtitle = themeSubtitles[document.documentElement.dataset.fireflyTheme] || "筑梦萤火";
    document.querySelector(".brand-subtitle").textContent = code ? copy.brand : mode === "writing" ? writingLabel : chatBrandSubtitle;
    document.querySelector(".writing-folder-actions").setAttribute("aria-label", code ? "代码项目操作" : "写作项目操作");
    for (const id of ["new-project-folder", "welcome-new-folder", "open-project-folder", "welcome-open-folder"]) {
      const button = document.getElementById(id);
      if (!button) continue;
      const creating = id.includes("new");
      const label = code ? (creating ? copy.newProject : copy.openProject) : (creating ? "新建项目" : "打开本地项目");
      button.querySelector("span").textContent = label;
      button.title = label;
    }
    const trigger = $("code-permission-trigger"), railToggle = $("code-terminal-toggle");
    if (trigger) trigger.hidden = !code;
    if (railToggle) railToggle.hidden = !code;
    if (!code) {
      setPermissionOpen(false);
      closeContextMenu();
      if ($("code-mention-popover")) $("code-mention-popover").hidden = true;
      if ($("code-slash-popover")) $("code-slash-popover").hidden = true;
      if ($("code-approval-dock")) $("code-approval-dock").hidden = true;
      window.FireflyWritingPane?.setTerminalOpen?.(false);
    }
    renderContextChips();
    renderContextMenu();
    renderCodeMode();
    renderMemory();
    renderPermission();
    renderApproval();
    renderTerminal();
  }

  function setPermissionOpen(open) {
    permissionOpen = Boolean(open && currentMode() === "code");
    if (permissionOpen) hideCompletions();
    const trigger = $("code-permission-trigger"), popover = $("code-permission-popover");
    trigger?.classList.toggle("is-open", permissionOpen);
    trigger?.setAttribute("aria-expanded", String(permissionOpen));
    if (popover) {
      popover.hidden = !permissionOpen;
      if (permissionOpen) positionPopover(trigger, popover);
    }
  }

  function currentPermission() {
    return state?.code_permission_mode === "turbo" ? "turbo" : "request_review";
  }

  function renderPermission() {
    const mode = currentPermission();
    const trigger = $("code-permission-trigger"), label = $("code-permission-label");
    const badge = $("code-permission-settings-badge"), saveDefault = $("code-permission-save-default");
    if (trigger) trigger.hidden = currentMode() !== "code";
    if (label) label.textContent = permissionLabels[mode];
    if (badge) badge.hidden = !state?.code_permission_from_settings;
    if (saveDefault) saveDefault.checked = Boolean(state?.code_permission_from_settings);
    document.querySelectorAll("[data-permission-mode]").forEach(option => {
      const active = option.dataset.permissionMode === mode;
      option.setAttribute("aria-checked", String(active));
      option.classList.toggle("active", active);
    });
  }

  function selectPermission(mode) {
    if (!["request_review", "turbo"].includes(mode)) return;
    const saveDefault = Boolean($("code-permission-save-default")?.checked);
    if (state) {
      state.code_permission_mode = mode;
      state.code_permission_from_settings = saveDefault;
    }
    renderPermission();
    setPermissionOpen(false);
    try { bridge?.setCodePermissionMode?.(mode, saveDefault); } catch (_) {}
  }

  function renderApproval() {
    const dock = $("code-approval-dock"), approval = pendingApproval;
    const visible = currentMode() === "code" && Boolean(approval)
      && Boolean(currentConversation()) && approval.conversation_id === currentConversation();
    if (!dock) return;
    dock.hidden = !visible;
    if (!visible) {
      dock.replaceChildren();
      approvalLocked = false;
      return;
    }
    dock.replaceChildren();
    const card = document.createElement("article");
    card.id = "code-approval-card";
    card.className = "code-approval-card";
    const header = text("header", "", "code-approval-header");
    header.append(text("strong", "需要确认执行终端命令"),
      text("span", riskLabels[approval.risk?.level] || "风险未知", `code-risk-badge code-risk-${approval.risk?.level || "medium"}`));
    card.append(header);
    const command = document.createElement("pre");
    command.className = "code-approval-command";
    command.append(text("code", approval.command || ""));
    card.append(command);
    const meta = text("div", "", "code-approval-meta");
    meta.append(text("span", `工作目录：${approval.cwd || "未指定"}`));
    if (approval.reason) meta.append(text("span", `原因：${approval.reason}`));
    if (approval.risk?.reason) meta.append(text("span", `风险说明：${approval.risk.reason}`));
    card.append(meta);
    const note = document.createElement("textarea");
    note.id = "code-approval-note";
    note.rows = 2;
    note.maxLength = 1000;
    note.placeholder = "可选：填写拒绝原因或替代指令…";
    note.disabled = approvalLocked;
    card.append(note);
    const actions = text("div", "", "code-approval-actions");
    const resolve = (action, prefix = "", noteValue = "") => {
      if (approvalLocked) return;
      approvalLocked = true;
      actions.querySelectorAll("button").forEach(button => { button.disabled = true; });
      try { bridge?.resolveApproval?.(approval.call_id, action, prefix, noteValue); } catch (_) {}
    };
    const allow = document.createElement("button");
    allow.type = "button"; allow.className = "primary-button"; allow.textContent = "允许一次";
    allow.onclick = () => resolve("allow_once");
    actions.append(allow);
    if (approval.suggested_prefix && approval.risk?.level !== "high") {
      const prefix = document.createElement("button");
      prefix.type = "button"; prefix.className = "secondary-button";
      prefix.textContent = `本会话允许 "${approval.suggested_prefix}"`;
      prefix.onclick = () => resolve("allow_prefix", approval.suggested_prefix);
      actions.append(prefix);
    }
    const deny = document.createElement("button");
    deny.type = "button"; deny.className = "code-approval-deny"; deny.textContent = "拒绝";
    deny.onclick = () => resolve("deny", "", note.value.trim());
    actions.append(deny);
    card.append(actions);
    dock.append(card);
  }

  function requestStop(id) {
    if (!id || stopRequestedIds.has(id)) return;
    stopRequestedIds.add(id);
    renderRunControls();
    renderBackgroundRunBanner();
    if (typeof bridge?.cancelConversation === "function") bridge.cancelConversation(id);
    else bridge?.cancelRequest?.();
  }

  function renderRunControls() {
    const active = isCurrentBusy(state) && !isCurrentCompacting(state);
    const cancelling = Boolean(state?.current_cancelling || stopRequestedIds.has(state?.active));
    const send = $("send"), stop = $("stop");
    if (send) send.hidden = active && state.mode !== "chat" && !state.current_accepts_followups;
    if (stop) {
      stop.hidden = !active;
      stop.disabled = !active || cancelling;
      stop.classList.toggle("is-cancelling", cancelling);
      stop.title = cancelling ? "正在停止当前执行…" : "停止当前执行";
      stop.setAttribute("aria-label", cancelling ? "正在停止当前执行" : "停止生成");
    }
  }

  function setTaskExpanded(open) {
    $("code-task-toggle").setAttribute("aria-expanded", String(open));
    $("code-task-panel").hidden = !open;
  }

  function renderTask(live = state?.live) {
    const bar = $("code-task");
    const visible = isCode() && live && live.conversation_id === currentConversation()
      && live.message_id === state?.live?.message_id && !state.terminal_run_id;
    bar.hidden = !visible;
    const key = visible ? live.conversation_id + ":" + live.message_id : "";
    if (bar.dataset.key !== key) {
      bar.dataset.key = key;
      setTaskExpanded(false);
      for (const id of ["code-task-plan", "code-task-steps", "code-task-files"]) {
        $(id).replaceChildren();
        delete $(id).dataset.signature;
      }
      $("code-task-status").title = $("code-task-status").textContent = "";
      $("code-task-count").textContent = $("code-task-review").textContent = "";
    }
    if (!visible) return;
    const todos = live.todos || [], steps = live.steps || [];
    const running = steps.filter(step => step.status === "running");
    const latest = running.at(-1);
    const active = todos.find(todo => todo.status === "in_progress");
    const waiting = pendingApproval?.conversation_id === currentConversation();
    const stopping = state.current_cancelling || stopRequestedIds.has(state.active);
    const activity = latest && [latest.agent_label, latest.label, latest.detail].filter(Boolean).join(" · ");
    const status = stopping ? "正在停止任务" : waiting ? "等待确认终端命令"
      : activity || (live.content ? "正在回复" : active?.content || (steps.length ? "正在分析结果" : "正在分析需求"));
    const current = state.running_code_workflow;
    const changed = current && (current.mode !== state.code_mode || current.web_search !== state.code_web_search);
    const count = changed ? "本轮" + codeModes[current.mode] + (current.web_search ? " · 搜索开" : " · 搜索关")
      : todos.length ? "任务 " + todos.filter(todo => todo.status === "completed").length + "/" + todos.length
      : steps.length ? steps.length + " 步" : "执行中";
    const label = $("code-task-status");
    if (label.textContent !== status) label.textContent = label.title = status;
    if ($("code-task-count").textContent !== count) $("code-task-count").textContent = count;
    bar.classList.toggle("is-waiting", Boolean(waiting));
    const changes = state.code_changes;
    const review = $("code-task-review");
    review.hidden = !changes?.count;
    if (changes?.count) {
      const caption = "变更 " + changes.count;
      if (review.textContent !== caption) review.textContent = caption;
    }
    $("code-task-terminal").hidden = !steps.some(step => step.tool === "run_command") && !waiting;
    if ($("code-task-panel").hidden) return;

    renderTaskPlan($("code-task-plan"), todos);
    const history = $("code-task-steps");
    const recent = [...running, ...steps.filter(step => step.status !== "running").slice(-4).reverse()];
    const signature = JSON.stringify(recent);
    if (history.dataset.signature !== signature) {
      history.dataset.signature = signature;
      history.replaceChildren(text("strong", "最近操作"));
      if (!recent.length) history.append(text("span", "尚未调用工具"));
      for (const step of recent) {
        const row = text("div", "", "code-task-row");
        const result = step.tool === "run_command" && ["已拒绝", "已取消", "已超时"].includes(step.result)
          ? step.result : {running: "执行中", done: "完成", error: "失败", skipped: "跳过"}[step.status];
        row.append(text("span", result, "code-task-" + step.status),
          text("span", [step.agent_label, step.label, step.detail].filter(Boolean).join(" · ")));
        history.append(row);
      }
    }
    const files = $("code-task-files");
    files.hidden = !changes?.count;
    const fileSignature = JSON.stringify(changes || null);
    if (files.dataset.signature === fileSignature) return;
    files.dataset.signature = fileSignature;
    files.replaceChildren();
    if (!changes?.count) return;
    files.append(text("strong", "本轮文件变更"));
    for (const file of changes.files) {
      const row = text("div", "", "code-task-row");
      const diff = text("button", file.path);
      diff.type = "button";
      diff.title = "查看差异 " + file.path;
      diff.onclick = () => window.reviewUI.openAt(changes.run_id, file.path);
      row.append(text("span", {added: "新增", deleted: "删除"}[file.kind] || "修改"), diff);
      if (file.kind !== "deleted") {
        const edit = text("button", "打开");
        edit.type = "button";
        edit.title = "在编辑器中打开 " + file.path;
        edit.onclick = () => window.workspaceUI.edit(file.path);
        row.append(edit);
      }
      files.append(row);
    }
    if (changes.count > changes.files.length) files.append(text("span", "点击上方变更按钮查看全部文件。"));
  }

  function renderBackgroundRunBanner() {
    const banner = $("background-run-banner");
    if (!banner) return;
    const runs = new Map(getActiveRuns(state).map(run => [run.conversation_id, run]));
    // Partial and legacy snapshots may only identify the running conversations.
    for (const id of [...(state?.busy_ids || []), state?.busy]) {
      if (id && !runs.has(id)) runs.set(id, {conversation_id: id});
    }
    const approvals = new Set([pendingApproval, state?.pending_approval_elsewhere, ...(state?.pending_approvals || [])]
      .map(item => item?.conversation_id).filter(Boolean));
    for (const id of approvals) if (!runs.has(id)) runs.set(id, {conversation_id: id});
    runs.delete(state?.active);
    banner.hidden = !runs.size;
    banner.replaceChildren();
    if (!runs.size) return;

    const waiting = run => Boolean(run.has_pending_approval || approvals.has(run.conversation_id));
    const ordered = [...runs.values()].sort((a, b) => Number(waiting(b)) - Number(waiting(a)));
    const primary = ordered[0];
    const titleFor = run => run.title || conversationTitles.get(run.conversation_id) || "";
    const label = titleFor(primary) ? `「${titleFor(primary)}」` : "";
    const status = waiting(primary) ? "正在等待终端命令审批" : primary.compacting ? "正在整理上下文…" : "正在执行中…";
    const message = runs.size === 1 ? `另一会话${label}${status}` : `共 ${runs.size} 个后台会话运行中 · ${label}${status}`;
    banner.append(text("span", message, "background-run-message"));

    function addActions(host, run, compact = false) {
      const id = run.conversation_id;
      const title = titleFor(run) || id;
      const stopping = run.cancelling || stopRequestedIds.has(id);
      const jump = text("button", compact ? title : "切回会话", "secondary-button");
      const stop = text("button", stopping ? "正在停止…" : compact ? "停止" : "停止执行", "code-approval-deny");
      jump.type = stop.type = "button";
      jump.dataset.bgAction = "jump";
      stop.dataset.bgAction = "stop";
      jump.dataset.conversationId = stop.dataset.conversationId = id;
      jump.title = `切回会话「${title}」`;
      stop.title = `停止会话「${title}」`;
      jump.onclick = () => bridge?.selectConversation?.(id);
      stop.disabled = Boolean(stopping);
      stop.onclick = () => requestStop(id);
      host.append(jump, stop);
    }
    addActions(banner, primary);
    if (runs.size > 1) {
      const chips = text("div", "", "bg-run-chips");
      for (const run of ordered) {
        const chip = text("div", "", "bg-run-chip");
        chip.classList.toggle("is-approval-waiting", waiting(run));
        addActions(chip, run, true);
        chips.append(chip);
      }
      banner.append(chips);
    }
  }

  function switchTerminalDraft() {
    const input = $("code-terminal-input");
    if (terminalDraft?.key && input) {
      terminalDraft.value = input.value;
      if (terminalDraft.value || terminalDraft.sending || terminalDraft.historyId)
        terminalDrafts.set(terminalDraft.key, terminalDraft);
    }
    const key = isCode() && currentConversation()
      ? JSON.stringify([state.active_project, currentConversation(), state.workspace?.path]) : "";
    terminalDraft = terminalDrafts.get(key) || {key, value: "", historyId: null, saved: "", sending: false, error: ""};
    terminalDrafts.delete(key);
    if (input) input.value = terminalDraft.value;
  }

  function terminalBlockReason() {
    if (!isCode() || !currentConversation() || !state.active_project) return "请先打开代码项目并选择会话。";
    if (state.show_archived) return "归档会话仅可查看日志。";
    if (!["implement", "debug"].includes(state.code_mode)) return "当前为只读模式，请切换到开发或排错。";
    if (!state.workspace?.exists) return "项目目录不可用，请重新打开项目。";
    if (typeof bridge?.runTerminalCommand !== "function" || typeof bridge?.stopTerminalCommand !== "function")
      return "当前版本仅支持查看终端日志。";
    if (state.project_busy_by) return "同一项目的另一会话正在执行任务。";
    if (state.terminal_run_id) {
      if (state.current_cancelling) return "正在停止命令…";
      return pendingApproval ? "请在会话中确认命令，或停止执行。" : "正在执行命令…";
    }
    if (isCurrentBusy(state)) return "请等待当前会话任务完成。";
    if (terminalDraft?.sending) return "正在提交命令…";
    return "";
  }

  function renderTerminalControls() {
    const input = $("code-terminal-input");
    if (!input) return;
    const reason = terminalBlockReason(), stop = $("code-terminal-stop"), run = $("code-terminal-run");
    const running = Boolean(isCode() && state?.terminal_run_id);
    input.disabled = Boolean(reason) && !running && !terminalDraft?.sending;
    run.disabled = Boolean(reason) || !input.value.trim();
    run.hidden = running;
    stop.hidden = !running;
    stop.disabled = !running || state.current_cancelling;
    const clear = $("code-terminal-clear");
    if (clear) clear.disabled = !terminalLogs.length || isCurrentBusy(state) || Boolean(terminalDraft?.sending);
    const hint = $("code-terminal-hint");
    hint.textContent = reason || terminalDraft?.error || `${permissionLabels[currentPermission()]} · Enter 执行 · ↑ ↓ 手动历史`;
    hint.classList.toggle("is-error", !reason && Boolean(terminalDraft?.error));
    const path = $("code-terminal-path");
    path.textContent = path.title = state?.workspace?.path || "未选择项目目录";
    $("code-terminal-runtime").textContent = state?.terminal_shell
      ? `${state.terminal_shell} · 单次执行 · 非交互 · ${state.terminal_timeout} 秒超时` : "";
  }

  async function submitTerminal() {
    const input = $("code-terminal-input"), draft = terminalDraft;
    if (!draft || terminalBlockReason() || !input.value.trim()) return;
    const command = input.value;
    draft.sending = true;
    draft.error = "";
    renderTerminalControls();
    const result = await callback("runTerminalCommand", [currentConversation(), state.workspace.path, command]);
    draft.sending = false;
    const active = draft === terminalDraft;
    if (result?.ok && (active ? input.value : draft.value) === command) {
      draft.historyId = null;
      draft.saved = draft.value = "";
      if (active) input.value = "";
      else terminalDrafts.delete(draft.key);
    } else if (!result?.ok) {
      draft.error = result?.error || "未收到执行确认，请检查终端日志。";
    }
    if (active) renderTerminalControls();
  }

  function bindTerminal() {
    const panel = $("code-terminal-panel");
    if (!panel || $("code-terminal-input")) return;
    const box = text("div", "", "code-terminal-controls"), line = text("div", "", "code-terminal-line");
    const input = document.createElement("input"), runtime = text("div"), path = text("div"), hint = text("div");
    runtime.id = "code-terminal-runtime";
    path.id = "code-terminal-path";
    hint.id = "code-terminal-hint";
    hint.setAttribute("role", "status");
    input.id = "code-terminal-input";
    input.setAttribute("aria-label", "终端命令");
    input.setAttribute("aria-describedby", "code-terminal-runtime code-terminal-path code-terminal-hint");
    input.placeholder = "输入单行命令";
    input.autocomplete = "off";
    input.spellcheck = false;
    const run = text("button", "执行", "primary-button"), stop = text("button", "停止", "code-approval-deny");
    run.id = "code-terminal-run";
    stop.id = "code-terminal-stop";
    run.type = stop.type = "button";
    run.onclick = submitTerminal;
    stop.onclick = () => {
      if (isCode() && state?.terminal_run_id) bridge.stopTerminalCommand(currentConversation(), state.terminal_run_id);
    };
    input.oninput = () => {
      terminalDraft.historyId = null;
      terminalDraft.saved = "";
      terminalDraft.error = "";
      renderTerminalControls();
    };
    input.onpaste = event => {
      if (/[\r\n]/.test(event.clipboardData?.getData("text/plain") || "")) {
        event.preventDefault();
        terminalDraft.error = "请一次粘贴一行命令。";
        renderTerminalControls();
      }
    };
    input.onkeydown = event => {
      if (event.isComposing || event.keyCode === 229 || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
      if (event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) submitTerminal();
        return;
      }
      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
      const history = terminalLogs.filter(log => log.terminal_id && log.cwd === state.workspace.path
        && !log.command.includes("[REDACTED"));
      const draft = terminalDraft;
      if (!history.length || (!draft.historyId && event.key === "ArrowDown")) return;
      event.preventDefault();
      if (!draft.historyId) draft.saved = input.value;
      const index = draft.historyId ? history.findIndex(log => log.id === draft.historyId) : history.length;
      const entry = history[Math.max(0, index + (event.key === "ArrowUp" ? -1 : 1))];
      draft.historyId = entry?.id || null;
      input.value = entry ? entry.command : draft.saved;
      input.setSelectionRange(input.value.length, input.value.length);
      draft.error = "";
      renderTerminalControls();
    };
    line.append(input, run, stop);
    box.append(runtime, path, line, hint);
    panel.append(box);
  }

  function terminalItem(log) {
    const item = document.createElement("details");
    item.dataset.logId = log.id;
    const summary = document.createElement("summary");
    summary.append(text("span", "", "code-terminal-status"),
      text("code", log.command || "未命名命令", "code-terminal-command"),
      text("span", "", "code-terminal-summary-meta"));
    item.append(summary);
    const body = text("div", "", "code-terminal-item-body");
    body.append(text("div", `工作目录：${log.cwd || "未指定"}`, "code-terminal-cwd"));
    const output = document.createElement("pre");
    output.className = "code-terminal-output";
    const copy = document.createElement("button");
    copy.type = "button"; copy.className = "text-button code-terminal-copy"; copy.textContent = "复制输出";
    copy.onclick = event => {
      event.preventDefault(); event.stopPropagation();
      window.fireflyCopyText?.(terminalLogs.find(entry => entry.id === log.id)?.output || "").then(ok => {
        copy.textContent = ok ? "已复制" : "复制失败";
        setTimeout(() => { copy.textContent = "复制输出"; }, 1200);
      });
    };
    body.append(copy, output);
    item.append(body);
    item.open = Boolean(log.terminal_id) || ["running", "failed", "timeout"].includes(log.status);
    return item;
  }

  function updateTerminalItem(item, log) {
    const status = statusLabels[log.status] ? log.status : "failed";
    if (log.finished_at && item.classList.contains(`code-terminal-${status}`)) return;
    if (!log.terminal_id && status === "running" && item.classList.contains("code-terminal-pending_approval")) item.open = true;
    item.className = `code-terminal-item code-terminal-${status}`;
    item.querySelector(".code-terminal-status").textContent = statusLabels[status];
    const meta = [log.terminal_id ? "手动" : "", log.exit_code == null ? "" : `退出码 ${log.exit_code}`,
      log.duration_ms == null ? "" : `${log.duration_ms} ms`, log.truncated ? "输出已截断" : ""];
    item.querySelector(".code-terminal-summary-meta").textContent = meta.filter(Boolean).join(" · ");
    const output = item.querySelector("pre");
    const value = log.output || ({running: "正在接收输出…", pending_approval: "等待审批…"}[status] || "无输出");
    if (output.textContent !== value) {
      const follow = output.scrollTop + output.clientHeight >= output.scrollHeight - 4;
      output.textContent = value;
      if (follow) output.scrollTop = output.scrollHeight;
    }
  }

  function renderTerminal() {
    const list = $("code-terminal-list"), badge = $("code-terminal-badge"), code = currentMode() === "code";
    if (terminalDraft?.historyId && !terminalLogs.some(log => log.id === terminalDraft.historyId)) {
      $("code-terminal-input").value = terminalDraft.saved;
      terminalDraft.historyId = null;
      terminalDraft.saved = "";
    }
    renderTerminalControls();
    if (badge) {
      const running = terminalLogs.filter(log => log.status === "running").length;
      badge.textContent = running ? `${running} 运行` : terminalLogs.length ? String(terminalLogs.length) : "";
      badge.hidden = !code || !terminalLogs.length;
    }
    if (!list) return;
    if (!terminalLogs.length) {
      list.replaceChildren(text("p", "本会话尚未执行终端命令。", "code-terminal-empty"));
      return;
    }
    const follow = list.scrollTop + list.clientHeight >= list.scrollHeight - 8;
    const ids = new Set(terminalLogs.map(log => log.id));
    for (const row of Array.from(list.children)) if (!ids.has(row.dataset.logId)) row.remove();
    let added = false;
    terminalLogs.forEach((log, i) => {
      const row = list.children[i] || terminalItem(log);
      if (!row.parentNode) {
        list.append(row);
        added = true;
      }
      updateTerminalItem(row, log);
    });
    if (added || follow) list.scrollTop = list.scrollHeight;
  }

  function onApproval(raw) {
    const approval = parse(raw);
    if (approval && approval.conversation_id !== currentConversation()) {
      if (state) state.pending_approval_elsewhere = approval;
    } else {
      pendingApproval = approval;
      approvalLocked = false;
      if (state) state.pending_approval = approval;
    }
    renderApproval();
    renderTask();
    renderBackgroundRunBanner();
  }

  function onTerminal(raw) {
    const payload = parse(raw);
    if (!isCode() || !payload?.conversation_id || payload.conversation_id !== currentConversation()) return;
    terminalLogs = Array.isArray(payload.logs) ? payload.logs : [];
    state.terminal_logs = terminalLogs;
    renderTerminal();
  }

  function syncState(next) {
    const previousProject = state?.active_project;
    const previousMode = state?.mode;
    const scopeChanged = !terminalDraft || previousMode !== next?.mode || previousProject !== next?.active_project
      || state?.active !== next?.active || state?.workspace?.path !== next?.workspace?.path;
    state = next || null;
    if (scopeChanged) {
      scopeId++;
      hideCompletions();
      closeContextMenu();
      $("code-context-search").value = "";
      switchTerminalDraft();
      $("code-terminal-list")?.replaceChildren();
    }
    for (const conversation of state?.conversations || []) {
      if (conversation?.id) conversationTitles.set(conversation.id, conversation.title || "");
    }
    const approval = state?.pending_approval || state?.pending_approvals?.find(item => item.conversation_id === state.active);
    if (approval?.call_id !== pendingApproval?.call_id) approvalLocked = false;
    pendingApproval = approval || null;
    for (const id of stopRequestedIds) {
      if (!isSessionBusy(state, id) && !(id === state?.active && isCurrentBusy(state))) stopRequestedIds.delete(id);
    }
    terminalLogs = isCode() && Array.isArray(state?.terminal_logs) ? state.terminal_logs : [];
    renderRunControls();
    renderTask();
    renderPermission(); renderApproval(); renderBackgroundRunBanner(); renderTerminal();
    renderContextChips(); renderContextMenu(); renderCodeMode(); renderMemory();
    if (previousProject !== state?.active_project || previousMode !== state?.mode) refreshMemory();
  }

  function bind(nextBridge) {
    if (nextBridge) bridge = nextBridge;
    if (bound) return;
    bound = true;
    bridge.codeContextReady.connect(showSearchResults);
    $("code-task-toggle").onclick = () => {
      setTaskExpanded($("code-task-panel").hidden);
      renderTask();
      const panel = $("code-task-panel");
      if (!panel.hidden) {
        const current = panel.querySelector(".trace-todo-in_progress");
        panel.scrollTop = 0;
        if (current && current.getBoundingClientRect().bottom > panel.getBoundingClientRect().bottom) {
          panel.scrollTop = current.getBoundingClientRect().top - panel.getBoundingClientRect().top - 12;
        }
      }
    };
    $("code-task-review").onclick = () => window.reviewUI.openAt(state.code_changes.run_id, "");
    $("code-task-terminal").onclick = () => window.FireflyWritingPane.setTerminalOpen(true, true);
    $("code-permission-trigger")?.addEventListener("click", event => {
      event.stopPropagation();
      closeContextMenu();
      setPermissionOpen(!permissionOpen);
    });
    $("code-permission-close")?.addEventListener("click", () => setPermissionOpen(false));
    document.querySelectorAll("[data-permission-mode]").forEach(option =>
      option.addEventListener("click", () => selectPermission(option.dataset.permissionMode)));
    $("stop")?.addEventListener("click", () => {
      if (isCurrentBusy(state) && !isCurrentCompacting(state)) requestStop(state.active);
    });
    bindTerminal();
    $("code-terminal-clear")?.addEventListener("click", () => {
      if (!isCode() || !currentConversation() || isCurrentBusy(state)) return;
      bridge?.clearTerminalLogs?.(currentConversation());
    });
    $("code-terminal-close")?.addEventListener("click", () => window.FireflyWritingPane?.setTerminalOpen?.(false, true));
    $("code-context-trigger")?.addEventListener("click", event => {
      event.stopPropagation();
      setPermissionOpen(false);
      setContextOpen(!contextOpen);
    });
    window.addEventListener("resize", () => {
      if (contextOpen) positionPopover($("code-context-trigger"), $("code-context-popover"));
      if (permissionOpen) positionPopover($("code-permission-trigger"), $("code-permission-popover"));
    });
    $("code-context-close")?.addEventListener("click", closeContextMenu);
    document.querySelectorAll("[data-context-action]").forEach(button => button.addEventListener("click", () => {
      const action = button.dataset.contextAction;
      if (action === "repo") showContextSection("picker");
    }));
    $("code-context-picker-back")?.addEventListener("click", () => showContextSection(""));
    $("code-context-search").addEventListener("keydown", onInputKeydown);
    $("code-context-search")?.addEventListener("input", event => searchContext(
      event.target.value,
      document.querySelector("[data-context-kind].active")?.dataset.contextKind || ""
    ));
    document.querySelectorAll("[data-context-kind]").forEach(button => button.addEventListener("click", () => {
      document.querySelectorAll("[data-context-kind]").forEach(item => item.classList.toggle("active", item === button));
      searchContext($("code-context-search")?.value || "", button.dataset.contextKind || "");
    }));
    $("code-context-upload")?.addEventListener("click", () => {
      try { bridge?.selectFiles?.(); } catch (_) {}
      closeContextMenu();
    });
    document.querySelectorAll("[data-context-quick]").forEach(button => button.addEventListener("click", () => addQuickContext(button.dataset.contextQuick)));
    document.querySelectorAll("[data-context-command]").forEach(button => button.addEventListener("click", () => selectSlash(button.dataset.contextCommand, true)));
    $("code-web-search")?.addEventListener("change", event => {
      if (state) state.code_web_search = event.target.checked;
      bridge?.setCodeWebSearch?.(event.target.checked);
    });
    $("code-active-mode-open")?.addEventListener("click", event => {
      event.stopPropagation();
      setPermissionOpen(false);
      setContextOpen(true);
    });
    $("code-active-mode-clear")?.addEventListener("click", () => {
      if (state) state.code_mode = "implement";
      bridge?.setCodeMode?.("implement");
      renderCodeMode();
      closeContextMenu();
    });
    document.querySelectorAll("[data-code-mode]").forEach(button => button.addEventListener("click", () => {
      const mode = button.dataset.codeMode;
      if (state) state.code_mode = mode;
      bridge?.setCodeMode?.(mode);
      renderCodeMode();
      closeContextMenu();
    }));
    $("code-memory-refresh")?.addEventListener("click", refreshMemory);
    document.querySelectorAll("[data-memory-kind]").forEach(button => button.addEventListener("click", () => {
      memoryFilter = button.dataset.memoryKind;
      document.querySelectorAll("[data-memory-kind]").forEach(item => item.setAttribute("aria-pressed", String(item === button)));
      renderMemory();
    }));
    $("code-memory-form")?.addEventListener("submit", event => {
      event.preventDefault();
      const form = event.target, data = new FormData(form);
      memoryCallback("upsertCodeMemory", [data.get("kind"), String(data.get("title") || "").trim(), String(data.get("content") || "").trim(), data.get("locked") === "on", ""]).then(result => {
        if (result?.ok !== false) { form.reset(); refreshMemory(); }
      });
    });
    document.addEventListener("click", event => {
      if (permissionOpen && !$("code-permission-popover")?.contains(event.target)
          && !$("code-permission-trigger")?.contains(event.target)) setPermissionOpen(false);
      if (contextOpen && !$("code-context-popover")?.contains(event.target)
          && !$("code-context-trigger")?.contains(event.target)
          && !$("code-active-mode-badge")?.contains(event.target)) closeContextMenu();
      if (!$("code-mention-popover").contains(event.target) && !$("code-slash-popover").contains(event.target)
          && event.target !== $("input")) hideCompletions();
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && permissionOpen) setPermissionOpen(false);
      if (event.key === "Escape" && contextOpen) closeContextMenu();
      if (event.key === "Escape") hideCompletions();
    });
    renderPermission(); renderApproval(); renderBackgroundRunBanner(); renderTerminal();
    renderContextChips(); renderContextMenu(); renderCodeMode(); renderMemory();
  }

  function bindMemory(nextMemory) {
    memory = nextMemory;
    memory?.changed?.connect?.(refreshMemory);
    refreshMemory();
  }

  return {bind, bindMemory, copy, fillContextChips, hideCompletions, isProjectMode, onApproval, onInput, onInputKeydown, onTerminal, renderTask, syncMode, syncState};
})();
