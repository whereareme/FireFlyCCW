"use strict";

window.FireflyWritingPane = (() => {
  const $ = id => document.getElementById(id);
  const DEFAULT_WIDTH = 372, MIN_WIDTH = 300, MAX_WIDTH = 960, MIN_CHAT_WIDTH = 320;
  const STORAGE_KEY = "fireflyccw.rightSidebarWidth";
  let lastTab = "explorer", mode = document.body?.dataset?.appMode || "chat", track = "academic", bound = false;
  let currentWidth = DEFAULT_WIDTH, savedWidth = null, dragging = false, pointerId = null;
  try {
    const value = Number(localStorage.getItem(STORAGE_KEY));
    if (Number.isFinite(value) && value >= MIN_WIDTH) savedWidth = value;
  } catch {}

  function maxAllowedWidth() {
    const measured = document.querySelector?.(".workspace-body")?.getBoundingClientRect?.().width || 0;
    const containerWidth = measured > 0 ? measured : (window.innerWidth || 1200);
    return Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, Math.floor(containerWidth * 0.72), Math.floor(containerWidth - MIN_CHAT_WIDTH)));
  }

  function clampWidth(value) {
    return Math.round(Math.max(MIN_WIDTH, Math.min(maxAllowedWidth(), Number(value) || DEFAULT_WIDTH)));
  }

  function applyWidth(value, persist = false) {
    const width = clampWidth(value);
    currentWidth = width;
    document.documentElement?.style?.setProperty("--right-sidebar-width", `${width}px`);
    const resizer = $("writing-sidebar-resizer");
    if (resizer) {
      resizer.setAttribute?.("aria-valuemin", String(MIN_WIDTH));
      resizer.setAttribute?.("aria-valuemax", String(maxAllowedWidth()));
      resizer.setAttribute?.("aria-valuenow", String(width));
    }
    if (persist) {
      savedWidth = width;
      try { localStorage.setItem(STORAGE_KEY, String(width)); } catch {}
    }
    return width;
  }

  function resetWidth() {
    return applyWidth(DEFAULT_WIDTH, true);
  }

  function getWidth() {
    return currentWidth;
  }

  function badgeCount(id) {
    const el = $(id);
    if (!el || el.hidden) return 0;
    const text = el.textContent?.trim();
    if (!text) return 0;
    const value = Number(text);
    return Number.isFinite(value) ? value : 1;
  }

  function sync() {
    const explorer = $("workspace-explorer"), terminal = $("code-terminal-panel"), codeMemory = $("code-memory-panel"), codeReview = $("code-review-panel"), reading = $("writing-reading-panel"), novel = $("writing-novel-panel"), memory = $("writing-memory-panel");
    const sidebar = $("writing-right-sidebar"), toggle = $("writing-pane-toggle"), resizer = $("writing-sidebar-resizer");
    const reviewing = Boolean(
      document.body?.classList?.contains("reviewing")
      || document.body?.classList?.contains("is-reviewing")
    );
    const writing = mode === "writing";
    const isProject = writing || mode === "code";
    const explorerOpen = Boolean(explorer && !explorer.hidden);
    const terminalOpen = Boolean(terminal && !terminal.hidden);
    const codeMemoryOpen = Boolean(codeMemory && !codeMemory.hidden);
    const codeReviewOpen = Boolean(mode === "code" && codeReview && !codeReview.hidden);
    const libraryOpen = Boolean(document.body?.classList?.contains("library-workspace-open"));
    const readingOpen = Boolean(window.FireflyReading && reading && !reading.hidden);
    const novelOpen = Boolean(window.FireflyNovel && novel && !novel.hidden);
    const memoryOpen = Boolean(memory && !memory.hidden);
    const sidebarOpen = Boolean(isProject && !reviewing && !libraryOpen && (explorerOpen || terminalOpen || (mode === "code" && (codeMemoryOpen || codeReviewOpen)) || (writing && (readingOpen || novelOpen || memoryOpen))));
    if ($("writing-reading-toggle")) $("writing-reading-toggle").hidden = !writing || track === "novel";
    if ($("writing-novel-toggle")) $("writing-novel-toggle").hidden = !writing || track !== "novel";
    if ($("writing-memory-toggle")) $("writing-memory-toggle").hidden = !writing;
    if ($("code-terminal-toggle")) $("code-terminal-toggle").hidden = mode !== "code";
    if ($("code-memory-toggle")) $("code-memory-toggle").hidden = mode !== "code";
    if ($("review-open")) $("review-open").hidden = !isProject;
    if (terminal && mode !== "code") terminal.hidden = true;
    const panelName = mode === "code" ? "编程" : "写作";
    sidebar?.setAttribute("aria-label", `${panelName}右侧栏`);
    $("writing-rail")?.setAttribute("aria-label", `${panelName}功能切换`);
    const closeButton = $("writing-pane-close");
    if (closeButton) {
      closeButton.title = `收起右侧${panelName}面板`;
      closeButton.setAttribute("aria-label", closeButton.title);
    }
    if (sidebar) sidebar.hidden = !sidebarOpen;
    if (resizer) {
      resizer.hidden = !sidebarOpen;
      if (sidebarOpen && !dragging) applyWidth(savedWidth ?? currentWidth, false);
    }
    if (toggle) {
      toggle.hidden = !isProject || reviewing || libraryOpen;
      toggle.setAttribute("aria-expanded", String(sidebarOpen));
      toggle.title = `${sidebarOpen ? "收起" : "展开"}右侧${panelName}面板`;
      toggle.setAttribute("aria-label", toggle.title);
      toggle.classList.toggle("active", sidebarOpen);
      const count = badgeCount("review-badge") + (writing ? badgeCount("writing-memory-badge") : 0);
      const badge = $("writing-pane-badge");
      if (badge) {
        badge.textContent = count ? String(count) : "";
        badge.hidden = !count;
      }
    }
    const reviewToggle = $("review-open");
    if (reviewToggle) {
      const dockedActive = Boolean(mode === "code" && !reviewing && codeReviewOpen);
      reviewToggle.classList.toggle("active", dockedActive);
      if (mode === "code" && !reviewing) {
        reviewToggle.setAttribute("aria-expanded", String(codeReviewOpen));
      } else {
        reviewToggle.setAttribute("aria-expanded", String(reviewing));
      }
    }
    $("explorer-toggle")?.classList.toggle("active", explorerOpen);
    $("code-terminal-toggle")?.classList.toggle("active", terminalOpen);
    $("code-terminal-toggle")?.setAttribute("aria-expanded", String(terminalOpen));
    $("code-memory-toggle")?.classList.toggle("active", codeMemoryOpen);
    $("code-memory-toggle")?.setAttribute("aria-expanded", String(codeMemoryOpen));
    $("writing-reading-toggle")?.classList.toggle("active", readingOpen);
    $("writing-novel-toggle")?.classList.toggle("active", novelOpen);
    $("writing-memory-toggle")?.classList.toggle("active", memoryOpen);
  }

  function closeCodeReview() {
    window.reviewUI?.closeDocked?.();
    if ($("code-review-panel")) $("code-review-panel").hidden = true;
  }

  function setMode(next) {
    const changed = mode !== next;
    mode = next || "chat";
    if (mode !== "code") closeCodeReview();
    if (changed && mode === "chat") window.FireflyLibrary?.setLibraryOpen?.(false);
    if (changed && mode === "code") {
      const wasOpen = ["writing-reading-panel", "writing-novel-panel", "writing-memory-panel"]
        .some(id => $(id) && !$(id).hidden);
      window.FireflyReading?.setReadingOpen(false);
      window.FireflyLibrary?.setLibraryOpen?.(false);
      window.FireflyNovel?.setNovelOpen(false);
      window.FireflyMemory?.setWritingOpen(false);
      if ($("code-terminal-panel")) $("code-terminal-panel").hidden = true;
      if ($("code-memory-panel")) $("code-memory-panel").hidden = true;
      closeCodeReview();
      lastTab = "explorer";
      if (wasOpen) window.workspaceUI?.setOpen(true);
    }
    sync();
  }

  function setLastTab(tab) {
    if (["explorer", "terminal", "code-memory", "review", "reading", "novel", "memory"].includes(tab)) lastTab = tab;
  }

  function setTrack(next) {
    track = next === "novel" ? "novel" : "academic";
    if (mode === "writing") {
      if (track === "novel") window.FireflyLibrary?.setLibraryOpen?.(false);
      if (track === "novel" && $("writing-reading-panel") && !$("writing-reading-panel").hidden) {
        window.FireflyNovel?.setNovelOpen(true);
      } else if (track === "academic" && $("writing-novel-panel") && !$("writing-novel-panel").hidden) {
        window.FireflyReading?.setReadingOpen(true);
      }
    }
    sync();
  }

  function close() {
    window.workspaceUI?.setOpen(false, true);
    setTerminalOpen(false);
    setCodeMemoryOpen(false);
    closeCodeReview();
    window.FireflyReading?.setReadingOpen(false);
    window.FireflyNovel?.setNovelOpen(false);
    window.FireflyMemory?.setWritingOpen(false);
    sync();
  }

  function openLastTab() {
    if (mode === "code" && !["explorer", "terminal", "code-memory", "review"].includes(lastTab)) lastTab = "explorer";
    if (lastTab === "reading" && track === "novel") lastTab = "novel";
    if (lastTab === "novel" && track === "academic") lastTab = "reading";
    if (lastTab === "terminal") setTerminalOpen(true);
    else if (lastTab === "code-memory") setCodeMemoryOpen(true);
    else if (mode === "code" && lastTab === "review") {
      if (typeof window.reviewUI?.openDocked === "function") window.reviewUI.openDocked();
      else window.workspaceUI?.setOpen(true, true);
    } else if (lastTab === "memory") window.FireflyMemory?.setWritingOpen(true);
    else if (lastTab === "novel") window.FireflyNovel?.setNovelOpen(true);
    else if (lastTab === "reading") window.FireflyReading?.setReadingOpen(true);
    else window.workspaceUI?.setOpen(true, true);
    sync();
  }

  function toggle() {
    const sidebar = $("writing-right-sidebar");
    if (sidebar && !sidebar.hidden) close();
    else openLastTab();
  }

  function bind() {
    if (bound) return;
    bound = true;
    applyWidth(savedWidth ?? currentWidth, false);
    $("writing-pane-toggle")?.addEventListener("click", toggle);
    $("writing-pane-close")?.addEventListener("click", close);
    $("code-terminal-toggle")?.addEventListener("click", () => setTerminalOpen(!Boolean($("code-terminal-panel") && !$("code-terminal-panel").hidden), true));
    $("code-terminal-close")?.addEventListener("click", () => setTerminalOpen(false, true));
    $("code-memory-toggle")?.addEventListener("click", () => setCodeMemoryOpen(!Boolean($("code-memory-panel") && !$("code-memory-panel").hidden), true));
    $("code-memory-close")?.addEventListener("click", () => setCodeMemoryOpen(false, true));
    const resizer = $("writing-sidebar-resizer"), sidebar = $("writing-right-sidebar");
    resizer?.addEventListener("pointerdown", event => {
      if (event.button !== 0 || !sidebar || sidebar.hidden) return;
      event.preventDefault();
      pointerId = event.pointerId ?? null;
      if (pointerId !== null) {
        try { resizer.setPointerCapture?.(pointerId); } catch {}
      }
      dragging = true;
      document.body?.classList?.add("resizing-right-sidebar");
      currentWidth = Math.round(sidebar?.getBoundingClientRect().width) || currentWidth;
    });
    const stopDragging = event => {
      if (!dragging || (pointerId !== null && event.pointerId != null && event.pointerId !== pointerId)) return;
      dragging = false;
      document.body?.classList?.remove("resizing-right-sidebar");
      if (pointerId !== null) {
        try { resizer?.releasePointerCapture?.(pointerId); } catch {}
      }
      pointerId = null;
      applyWidth(currentWidth, true);
    };
    window.addEventListener?.("pointermove", event => {
      if (!dragging || (pointerId !== null && event.pointerId != null && event.pointerId !== pointerId)) return;
      const rect = document.querySelector?.(".workspace-body")?.getBoundingClientRect?.();
      applyWidth((rect?.right || window.innerWidth) - event.clientX, false);
    });
    window.addEventListener?.("pointerup", stopDragging);
    window.addEventListener?.("pointercancel", stopDragging);
    resizer?.addEventListener("dblclick", resetWidth);
    resizer?.addEventListener("keydown", event => {
      if (!sidebar || sidebar.hidden) return;
      const width = Math.round(sidebar?.getBoundingClientRect().width) || currentWidth;
      if (event.key === "ArrowLeft") applyWidth(width + 24, true);
      else if (event.key === "ArrowRight") applyWidth(width - 24, true);
      else if (event.key === "Home") resetWidth();
      else return;
      event.preventDefault();
    });
    window.addEventListener?.("resize", () => applyWidth(savedWidth ?? currentWidth, false));
    sync();
  }

  function setTerminalOpen(next, byUser = false) {
    const panel = $("code-terminal-panel");
    if (!panel || mode !== "code") return;
    const open = Boolean(next);
    if (open) {
      window.workspaceUI?.setOpen(false);
      closeCodeReview();
      window.FireflyReading?.setReadingOpen(false);
      window.FireflyLibrary?.setLibraryOpen?.(false);
      window.FireflyNovel?.setNovelOpen(false);
      window.FireflyMemory?.setWritingOpen(false);
      if ($("code-memory-panel")) $("code-memory-panel").hidden = true;
      lastTab = "terminal";
    }
    panel.hidden = !open;
    if (!open && lastTab === "terminal") lastTab = "explorer";
    sync();
  }

  function setCodeMemoryOpen(next, byUser = false) {
    const panel = $("code-memory-panel");
    if (!panel || mode !== "code") return;
    const open = Boolean(next);
    if (open) {
      window.workspaceUI?.setOpen(false);
      closeCodeReview();
      if ($("code-terminal-panel")) $("code-terminal-panel").hidden = true;
      window.FireflyReading?.setReadingOpen(false);
      window.FireflyLibrary?.setLibraryOpen?.(false);
      window.FireflyNovel?.setNovelOpen(false);
      window.FireflyMemory?.setWritingOpen(false);
      lastTab = "code-memory";
    }
    panel.hidden = !open;
    if (!open && lastTab === "code-memory") lastTab = "explorer";
    sync();
  }

  return {bind, close, getTrack: () => track, getWidth, openLastTab, resetWidth, setCodeMemoryOpen, setLastTab, setMode, setTerminalOpen, setTrack, setWidth: applyWidth, sync, toggle};
})();

window.workspaceUI = (() => {
  const $ = id => document.getElementById(id);
  const isProjectMode = mode => window.FireflyCode?.isProjectMode ? window.FireflyCode.isProjectMode(mode) : (mode === "writing" || mode === "code");
  let bridge = null, review = null, chatState = null;
  let open = false, userToggled = false, createKind = "", treeRequest = 0;
  let dirty = true, refreshTimer = null, latestChangeMap = {}, changeRequest = 0;
  let exportSource = "/", exportResult = null, auditResult = null, auditTarget = "/", academicTemplates = [];
  const expandedDirs = new Set();
  const dirCache = new Map();
  const loadingDirs = new Set();
  const nodes = new Map();
  const pendingLoads = new Map();
  const reloadDirs = new Set();
  let requestId = 0;

  function el(tag, text = "", className = "") {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function svgIcon(paths, className = "") {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    if (className) svg.setAttribute("class", className);
    for (const d of paths) {
      const path = document.createElementNS(svg.namespaceURI, "path");
      path.setAttribute("d", d);
      svg.append(path);
    }
    return svg;
  }

  function setOpen(next, byUser = false) {
    if (byUser) userToggled = true;
    const allowed = isProjectMode(chatState?.mode);
    open = Boolean(next && allowed);
    if (open) {
      window.FireflyWritingPane?.setLastTab("explorer");
      window.reviewUI?.closeDocked?.();
      const terminal = $("code-terminal-panel");
      if (terminal) terminal.hidden = true;
      const codeMemory = $("code-memory-panel");
      if (codeMemory) codeMemory.hidden = true;
      const codeReview = $("code-review-panel");
      if (codeReview) codeReview.hidden = true;
      window.FireflyReading?.setReadingOpen(false);
      window.FireflyLibrary?.setLibraryOpen?.(false);
      window.FireflyNovel?.setNovelOpen(false);
      window.FireflyMemory?.setWritingOpen(false);
    }
    const panel = $("workspace-explorer");
    const toggle = $("explorer-toggle");
    if (panel) panel.hidden = !open;
    if (toggle) {
      toggle.setAttribute("aria-expanded", String(open));
      toggle.classList.toggle("active", open);
    }
    if (!open) {
      clearTimeout(refreshTimer);
    } else if (dirty || !dirCache.has("")) {
      refreshTree();
      window.FireflyEditor?.refresh();
    }
    window.FireflyWritingPane?.sync();
  }

  function edit(path) {
    window.reviewUI?.close?.();
    setOpen(true, true);
    setCreateBar("");
    window.FireflyEditor?.open(path);
  }

  function setCreateBar(kind = "") {
    createKind = kind;
    const bar = $("explorer-create-bar");
    const input = $("explorer-create-input");
    const status = $("explorer-status");
    if (!bar || !input) return;
    if (!kind) {
      bar.hidden = true;
      input.value = "";
      return;
    }
    bar.hidden = false;
    input.placeholder = chatState?.mode === "code"
      ? (kind === "folder" ? "新建文件夹路径，如 src 或 tests" : "新建文件路径，如 src/main.py")
      : (kind === "folder" ? "新建文件夹路径，如 chapters 或 notes" : "新建文档路径，如 outline.md 或 chapters/intro.md");
    if (status) status.textContent = "";
    input.focus();
    input.select();
  }

  function submitCreateBar() {
    if (!review || !createKind) return;
    const input = $("explorer-create-input");
    const status = $("explorer-status");
    const raw = (input?.value || "").trim();
    if (!raw) {
      setCreateBar("");
      return;
    }
    const kind = createKind;
    const generation = treeRequest;
    const creatingProject = !chatState?.active_project;
    const call = kind === "folder"
      ? (cb) => review.createFolder(raw, cb)
      : (cb) => review.createFile(raw, cb);
    call(response => {
      let data;
      try { data = JSON.parse(response); } catch { data = {ok: false, error: "创建失败。"}; }
      if (generation !== treeRequest && !(creatingProject && data.project && data.project === chatState?.active_project)) return;
      if (!data.ok) {
        if (status) status.textContent = data.error || "创建失败。";
        return;
      }
      if (status) status.textContent = kind === "folder" ? `已创建文件夹：${data.path}` : `已创建文件：${data.path}`;
      setCreateBar("");
      revealCreated(data.path);
      if (open && kind === "file" && !/\.docx$/i.test(data.path)) edit(data.path);
    });
  }

  function renderTemplatePreview(template) {
    const preview = $("project-template-preview");
    if (!preview || !template) return;
    const files = template.files || [];
    preview.textContent = files.length ? "将初始化：\n" + files.join("\n") : "不初始化任何文件或目录。";
  }

  function loadAcademicTemplates(selected = "basic") {
    $("project-template-select").replaceChildren();
    $("project-template-preview").textContent = "";
    bridge?.listAcademicTemplates(raw => {
      try { academicTemplates = JSON.parse(raw) || []; } catch { academicTemplates = []; }
      const select = $("project-template-select");
      if (!select) return;
      select.replaceChildren();
      academicTemplates.forEach(template => {
        const option = el("option", template.name);
        option.value = template.id;
        option.title = template.summary + (template.citation_style && selected !== "novel" ? "；引文：" + template.citation_style : "");
        select.append(option);
      });
      select.value = academicTemplates.some(item => item.id === selected) ? selected : "none";
      renderTemplatePreview(academicTemplates.find(item => item.id === select.value));
    });
  }

  function openProjectDialog() {
    const dialog = $("project-dialog");
    if (!dialog || !bridge) return;
    $("project-name-input").value = "";
    $("project-dialog-status").textContent = "";
    const code = chatState?.mode === "code";
    const novel = chatState?.writing_track === "novel";
    $("project-dialog-title").textContent = code ? window.FireflyCode.copy.newProject : novel ? "新建小说项目" : "新建写作项目";
    $("project-name-input").placeholder = code ? "例如：my-app 或 cli-tool" : novel ? "例如：雾港来信" : "例如：毕业论文_2026 或 AI综述";
    document.querySelector('label[for="project-template-select"]').hidden = code;
    $("project-template-select").hidden = code;
    $("project-template-preview").hidden = code;
    if (!code) loadAcademicTemplates(novel ? "novel" : "basic");
    bridge.defaultProjectsParent(parent => {
      $("project-parent-input").value = parent || "";
      if (!dialog.open) dialog.showModal();
      $("project-name-input").focus();
    });
  }

  function renderAudit() {
    const list = $("compliance-issues");
    const result = auditResult || {};
    const filter = $("compliance-filter")?.value || "all";
    if ($("compliance-target")) $("compliance-target").textContent = "扫描范围：" + (result.target_path || auditTarget);
    const summary = result.summary || {};
    const summaryEl = $("compliance-summary");
    if (summaryEl) {
      summaryEl.replaceChildren();
      [["错误", summary.errors || 0], ["警告", summary.warnings || 0], ["提示", summary.infos || 0], ["文件", (result.scanned_files || []).length]].forEach(([label, value]) => summaryEl.append(el("span", label + " " + value, "compliance-badge")));
    }
    if (!list) return;
    list.replaceChildren();
    const allIssues = result.issues || [];
    if ($("compliance-fix")) $("compliance-fix").disabled = Boolean(result.loading) || !allIssues.length;
    if (result.loading) { list.append(el("p", "正在扫描项目文稿…", "export-target")); return; }
    const issues = allIssues.filter(issue => filter === "all" || issue.severity === filter);
    if (!issues.length) { list.append(el("p", result.ok === false ? (result.error || "体检失败") : "当前筛选没有问题。", "export-target")); return; }
    issues.forEach(issue => {
      const item = el("article", "", "compliance-issue");
      item.setAttribute("role", "listitem");
      item.append(el("strong", issue.file + ":" + issue.line + " · " + issue.category + " · " + issue.severity));
      item.append(el("div", issue.message));
      item.append(el("code", "原文：" + (issue.snippet || "") + "\n建议：" + (issue.suggestion || "")));
      list.append(item);
    });
  }

  function openAcademicAudit(target = "/") {
    if (!review || !chatState?.active_project) return;
    auditTarget = target || "/";
    auditResult = {target_path: auditTarget, summary: {}, issues: [], scanned_files: [], loading: true};
    renderAudit();
    const dialog = $("compliance-dialog");
    if (dialog && !dialog.open) dialog.showModal();
    review.runAcademicAudit(auditTarget);
  }

  function draftAuditFixPrompt() {
    const issues = (auditResult?.issues || []).slice(0, 12);
    if (!issues.length) return;
    const prompt = "请根据以下学术规范体检结果修改当前项目文件。逐条核对原文和证据边界，不要编造内容；完成后说明实际修改的文件。\n\n" + issues.map((i, n) => (n + 1) + ". " + i.file + ":" + i.line + " [" + i.category + "/" + i.severity + "] " + i.message + "\n原文：" + i.snippet + "\n建议：" + i.suggestion).join("\n\n");
    const input = $("input");
    if (input) { input.value = prompt; input.dispatchEvent(new Event("input", {bubbles: true})); input.focus(); }
    $("compliance-dialog")?.close();
  }

  function renderRoot(data) {
    const container = $("explorer-tree");
    const title = $("explorer-title");
    const pathEl = $("explorer-path");
    const status = $("explorer-status");
    if (!container) return;

    if (!data?.ok) {
      container.replaceChildren();
      if (title) title.textContent = chatState?.mode === "code" ? "代码文件" : "项目文件夹";
      if (pathEl) {
        pathEl.textContent = "尚未创建或打开项目";
        pathEl.title = "";
      }
      const empty = el("div", "", "explorer-empty");
      empty.append(el("p", chatState?.mode === "code" ? window.FireflyCode.copy.subtitle : "新建或打开一个本地文件夹，Agent 将直接在该目录中撰写、修改与审视文稿。"));
      const actions = el("div", "", "explorer-empty-actions");
      const btnNew = el("button", "新建项目", "secondary-button");
      btnNew.type = "button";
      btnNew.onclick = openProjectDialog;
      const btnOpen = el("button", "打开本地项目", "secondary-button");
      btnOpen.type = "button";
      btnOpen.onclick = () => openExistingFolder();
      actions.append(btnNew, btnOpen);
      empty.append(actions);
      container.append(empty);
      return;
    }

    if (title) title.textContent = chatState?.mode === "code" ? "代码文件" : data.is_custom ? data.root_name : "默认项目目录";
    if (pathEl) {
      pathEl.textContent = data.root_path || "";
      pathEl.title = data.root_path || "";
    }
    const entries = data.entries || [];
    if (status) status.textContent = "";

    if (!entries.length) {
      for (const child of [...container.children]) {
        if (child.classList.contains("explorer-node")) forgetNode(child.firstChild.dataset.path);
        child.remove();
      }
      const empty = el("div", "", "explorer-empty");
      empty.append(el("p", "当前项目文件夹还是空的。"));
      const actions = el("div", "", "explorer-empty-actions");
      if (chatState?.mode === "code") {
        const create = el("button", "新建文件", "secondary-button");
        create.type = "button";
        create.onclick = () => setCreateBar("file");
        actions.append(create);
        empty.append(actions);
        container.append(empty);
        return;
      }
      const btnOutline = el("button", "新建 outline.md", "secondary-button");
      btnOutline.type = "button";
      btnOutline.onclick = () => {
        const generation = treeRequest;
        review?.createFile("outline.md", raw => {
          if (generation !== treeRequest) return;
          let res;
          try { res = JSON.parse(raw); } catch { res = {ok: false, error: "创建失败"}; }
          if (status) status.textContent = res.ok ? "已创建 outline.md" : (res.error || "创建失败");
          if (res.ok) {
            revealCreated(res.path || "outline.md");
            if (open) edit(res.path || "outline.md");
          }
        });
      };
      const btnImport = el("button", "导入文档", "secondary-button");
      btnImport.type = "button";
      btnImport.onclick = () => review?.importFiles();
      actions.append(btnOutline, btnImport);
      empty.append(actions);
      container.append(empty);
      if (data.truncated) container.append(directoryNote("此目录项较多，已显示前 0 项"));
      return;
    }
    renderDirectory("");
  }

  function directoryNote(text) {
    return el("div", text, "explorer-note");
  }

  function directoryContainer(path) {
    return path ? nodes.get(path)?.children : $("explorer-tree");
  }

  function isExpanded(path) {
    for (let current = path; current; current = current.split("/").slice(0, -1).join("/")) {
      if (!expandedDirs.has(current)) return false;
    }
    return true;
  }

  function setExpanded(path, expanded) {
    const item = nodes.get(path);
    if (!item?.children) return;
    if (expanded) expandedDirs.add(path);
    else expandedDirs.delete(path);
    item.children.hidden = !expanded;
    item.row.setAttribute("aria-expanded", String(expanded));
    item.row.querySelector(".explorer-chevron path").setAttribute("d",
      expanded ? "m6 9 6 6 6-6" : "m9 6 6 6-6 6");
  }

  function forgetNode(path) {
    const children = nodes.get(path)?.children;
    if (children) {
      for (const child of children.children) {
        if (child.classList.contains("explorer-node")) forgetNode(child.firstChild.dataset.path);
      }
    }
    nodes.delete(path);
    expandedDirs.delete(path);
    dirCache.delete(path);
    loadingDirs.delete(path);
    pendingLoads.delete(path);
    reloadDirs.delete(path);
  }

  function updateFile(item) {
    const {row, entry} = item;
    const change = latestChangeMap[entry.path];
    const text = change ? (change.kind === "added" ? "A" : change.kind === "deleted" ? "D" : "M")
      : (entry.suffix || "").slice(1).toUpperCase();
    let badge = row.querySelector(".explorer-badge, .explorer-ext");
    if (!text) badge?.remove();
    else {
      if (!badge) { badge = el("span"); row.append(badge); }
      if (badge.textContent !== text) badge.textContent = text;
      const className = change ? `explorer-badge explorer-badge-${change.kind}` : "explorer-ext";
      if (badge.className !== className) badge.className = className;
    }
    row.disabled = !entry.supported && !change;
    if (item.edit) item.edit.hidden = !entry.editable;
  }

  function createNode(entry) {
    const node = el("div", "", "explorer-node");
    const row = el("button", "", `explorer-item explorer-${entry.kind}`);
    row.type = "button";
    row.dataset.path = entry.path;
    row.title = entry.path;
    row.oncontextmenu = event => {
      event.preventDefault();
      window.fireflyContextMenu?.open(event.clientX, event.clientY, [
        window.fireflyContextMenu.revealItem({kind: "workspace", path: entry.path}),
      ]);
    };
    row.style.paddingLeft = `${10 + (entry.path.split("/").length - 1) * 14}px`;
    const item = {node, row, entry, children: null};
    if (entry.kind === "dir") {
      row.append(svgIcon(["m9 6 6 6-6 6"], "explorer-chevron"),
        svgIcon(["M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"], "explorer-icon"));
      item.children = el("div", "", "explorer-list explorer-children");
      item.children.hidden = true;
      row.setAttribute("aria-expanded", "false");
      row.onclick = () => {
        const expanded = !expandedDirs.has(entry.path);
        setExpanded(entry.path, expanded);
        if (!expanded) return;
        if (!dirCache.has(entry.path)) loadDirectory(entry.path);
        else if (!item.children.childElementCount) renderDirectory(entry.path);
      };
    } else {
      row.append(svgIcon(["M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z", "M14 3v5h5"], "explorer-icon"));
      row.onclick = () => {
        const change = latestChangeMap[entry.path];
        window.reviewUI?.openAt(change?.run_id || "", entry.path);
      };
    }
    row.append(el("span", entry.name, "explorer-name"));
    if (chatState?.mode === "writing" && (entry.kind === "file" && /\.(?:md|markdown)$/i.test(entry.name) || entry.kind === "dir")) {
      const exportAction = el("span", "导出", "explorer-export-action");
      exportAction.setAttribute("role", "button");
      exportAction.tabIndex = 0;
      exportAction.title = "导出此文件或文件夹";
      exportAction.onclick = event => {
        event.preventDefault();
        event.stopPropagation();
        openExport(entry.path);
      };
      exportAction.onkeydown = event => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          event.stopPropagation();
          openExport(entry.path);
        }
      };
      row.append(exportAction);
    }
    node.append(row);
    if (entry.kind === "file" && window.FireflyEditor) {
      item.edit = el("button", "编辑", "explorer-edit");
      item.edit.type = "button";
      item.edit.title = `编辑 ${entry.path}`;
      item.edit.setAttribute("aria-label", item.edit.title);
      item.edit.onclick = () => edit(entry.path);
      node.classList.add("explorer-file-row");
      node.append(item.edit);
    }
    if (item.children) node.append(item.children);
    nodes.set(entry.path, item);
    return item;
  }

  function renderDirectory(path) {
    const container = directoryContainer(path);
    const data = dirCache.get(path);
    if (!container || !data) return;
    const wanted = new Set(data.entries.map(entry => entry.path));
    for (const child of [...container.children]) {
      if (!child.classList.contains("explorer-node")) child.remove();
      else if (!wanted.has(child.firstChild.dataset.path)) {
        forgetNode(child.firstChild.dataset.path);
        child.remove();
      }
    }
    let cursor = container.firstChild;
    for (const entry of data.entries) {
      let item = nodes.get(entry.path);
      if (item && item.entry.kind !== entry.kind) {
        if (cursor === item.node) cursor = cursor.nextSibling;
        item.node.remove();
        forgetNode(entry.path);
        item = null;
      }
      item ||= createNode(entry);
      item.entry = entry;
      const name = item.row.querySelector(".explorer-name");
      if (name.textContent !== entry.name) name.textContent = entry.name;
      if (entry.kind === "file") updateFile(item);
      if (item.node !== cursor) container.insertBefore(item.node, cursor);
      cursor = item.node.nextSibling;
    }
    if (data.truncated) container.append(directoryNote(`此目录项较多，已显示前 ${data.entries.length} 项`));
    else if (!data.entries.length) container.append(directoryNote("此文件夹为空"));
  }

  function requestDirectory(path) {
    return new Promise(resolve => {
      const callback = raw => {
        let data;
        try { data = JSON.parse(raw); } catch { data = null; }
        if (!data || typeof data !== "object" || (data.ok && !Array.isArray(data.entries))) {
          data = {ok: false, error: "读取目录失败。"};
        }
        if (typeof review.listDirectory !== "function" && data.ok) {
          data.entries = (data.entries || []).filter(entry => (entry.parent || "") === path);
        }
        resolve(data);
      };
      try {
        if (typeof review.listDirectory === "function") review.listDirectory(path, callback);
        else review.workspaceTree(callback);
      } catch {
        resolve({ok: false, error: "读取目录失败。"});
      }
    });
  }

  function loadDirectory(path, force = false) {
    if (!open || !review || !isProjectMode(chatState?.mode)) { dirty = true; return Promise.resolve(false); }
    if (loadingDirs.has(path)) {
      if (force) reloadDirs.add(path);
      return pendingLoads.get(path);
    }
    const generation = treeRequest;
    const id = ++requestId;
    const container = directoryContainer(path);
    loadingDirs.add(path);
    container?.setAttribute("aria-busy", "true");
    if (container && !dirCache.has(path)) {
      container.querySelectorAll(":scope > .explorer-note").forEach(note => note.remove());
      container.append(directoryNote("加载中…"));
    }
    const pending = requestDirectory(path).then(data => {
      if (generation !== treeRequest || pendingLoads.get(path) !== pending) return false;
      loadingDirs.delete(path);
      pendingLoads.delete(path);
      container?.removeAttribute("aria-busy");
      // A removed/replaced directory must not be resurrected by an old callback.
      if (path && container !== directoryContainer(path)) return false;
      if (data.project && data.project !== chatState?.active_project) return false;
      if (!path) window.fireflyWorkspaceTree = data;
      if (!data.ok) {
        if (!path && !dirCache.has("")) renderRoot(data);
        else if (container) {
          container.querySelectorAll(":scope > .explorer-note").forEach(note => note.remove());
          container.append(directoryNote(data.error || "读取目录失败，请折叠后重试。"));
        }
        if (!path && $("explorer-status")) $("explorer-status").textContent = data.error || "读取目录失败。";
      } else {
        dirCache.set(path, {entries: data.entries || [], truncated: Boolean(data.truncated)});
        if (id >= changeRequest) {
          const previous = latestChangeMap;
          latestChangeMap = data.change_map || {};
          changeRequest = id;
          for (const key of new Set([...Object.keys(previous), ...Object.keys(latestChangeMap)])) {
            const item = nodes.get(key);
            if (item?.entry.kind === "file" && previous[key]?.kind !== latestChangeMap[key]?.kind) updateFile(item);
          }
        }
        if (!path) {
          renderRoot(data);
        } else renderDirectory(path);
        if (window.fireflyWorkspaceTree) {
          window.fireflyWorkspaceTree.entries = [...dirCache.values()].flatMap(value => value.entries);
          window.fireflyWorkspaceTree.change_map = latestChangeMap;
        }
      }
      if (reloadDirs.delete(path)) {
        if (open && isExpanded(path)) return loadDirectory(path);
        dirCache.delete(path);
        dirty = true;
      }
      return Boolean(data.ok);
    });
    pendingLoads.set(path, pending);
    return pending;
  }

  function refreshTree() {
    clearTimeout(refreshTimer);
    if (!open || !review || !isProjectMode(chatState?.mode)) { dirty = true; return; }
    dirty = false;
    // Hidden caches become stale, but only visible directories are requested.
    for (const path of dirCache.keys()) if (path && !isExpanded(path)) dirCache.delete(path);
    loadDirectory("", true);
    for (const path of expandedDirs) if (isExpanded(path) && nodes.has(path)) loadDirectory(path, true);
  }

  async function revealCreated(path) {
    clearTimeout(refreshTimer);
    const generation = treeRequest;
    const parent = path.split("/").slice(0, -1).join("/");
    dirCache.delete(parent);
    if (!open) { dirty = true; return; }
    dirty = false;
    // Creation may also have made missing ancestors; load only that path.
    let ancestor = "";
    for (const part of parent ? parent.split("/") : []) {
      const next = ancestor ? `${ancestor}/${part}` : part;
      if (!nodes.has(next)) {
        dirCache.delete(ancestor);
        if (!await loadDirectory(ancestor, true) || generation !== treeRequest) return;
      }
      if (!nodes.has(next)) return;
      setExpanded(next, true);
      ancestor = next;
    }
    await loadDirectory(parent, true);
  }

  function openExistingFolder() {
    if (!bridge) return;
    bridge.openProjectFolder(raw => {
      let res;
      try { res = JSON.parse(raw); } catch { return; }
      if (res.ok && res.project_id === chatState?.active_project) setOpen(true, true);
      else if (res.error && $("notice")) $("notice").textContent = res.error;
    });
  }

  function bindCurrentFolder() {
    if (!bridge) return;
    bridge.bindProjectFolder(raw => {
      let res;
      try { res = JSON.parse(raw); } catch { return; }
      if (res.ok && open) refreshTree();
      else if (res.error && $("explorer-status")) $("explorer-status").textContent = res.error;
    });
  }

  function context(state) {
    const prevMode = chatState?.mode;
    const prevActive = chatState?.active_project;
    const prevPath = chatState?.workspace?.path;
    chatState = state;
    window.FireflyEditor?.context(state);
    if (prevMode !== state?.mode || prevActive !== state?.active_project || prevPath !== state?.workspace?.path) {
      ++treeRequest;
      setCreateBar("");
      clearTimeout(refreshTimer);
      expandedDirs.clear();
      dirCache.clear();
      loadingDirs.clear();
      pendingLoads.clear();
      reloadDirs.clear();
      nodes.clear();
      latestChangeMap = {};
      dirty = true;
      window.fireflyWorkspaceTree = null;
      $("explorer-tree")?.replaceChildren();
      if ($("explorer-title")) $("explorer-title").textContent = state?.mode === "code" ? "代码文件" : state?.workspace?.name || "项目文件";
      if ($("explorer-path")) {
        $("explorer-path").textContent = state?.workspace?.path || "";
        $("explorer-path").title = state?.workspace?.path || "";
      }
      if ($("explorer-status")) $("explorer-status").textContent = "";
    }

    const project = isProjectMode(state?.mode);
    const files = $("welcome-project-files");
    if (files) {
      files.hidden = !project || !state.active_project;
      files.title = state.workspace?.path || "";
    }
    for (const id of ["explorer-import", "explorer-audit", "explorer-export"]) {
      if ($(id)) $(id).hidden = state?.mode !== "writing" || (id === "explorer-audit" && state.writing_track === "novel");
    }
    $("explorer-new-file").title = state?.mode === "code" ? "新建文件" : "新建文档";
    $("explorer-new-file").setAttribute("aria-label", $("explorer-new-file").title);
    window.FireflyWritingPane?.setMode(state?.mode);
    const toggle = $("explorer-toggle");
    const label = $("explorer-toggle-label");
    if (toggle) toggle.hidden = !project;
    if (label) {
      const ws = state?.workspace;
      label.textContent = "文件";
      if (toggle) {
        toggle.title = state?.mode === "code" ? (ws?.path ? `代码文件：${ws.path}` : "查看或管理代码项目文件夹") : (ws?.path ? `项目文件夹：${ws.path}` : "查看或管理写作项目文件夹");
        toggle.setAttribute("aria-label", toggle.title);
      }
    }

    if (!project) {
      setOpen(false, false);
      setCreateBar("");
      return;
    }

    if (open && (prevActive !== state.active_project || prevPath !== state?.workspace?.path || prevMode !== state.mode)) {
      refreshTree();
    }
  }

  function bind(chatBridge, reviewBridge) {
    bridge = chatBridge;
    review = reviewBridge;
    window.FireflyEditor?.bind(review);
    review?.changed.connect(() => {
      dirty = true;
      clearTimeout(refreshTimer);
      if (open && isProjectMode(chatState?.mode)) refreshTimer = setTimeout(() => {
        refreshTree();
        window.FireflyEditor?.refresh();
      }, 250);
    });
    review?.auditFinished?.connect(raw => {
      try { auditResult = JSON.parse(raw); } catch { auditResult = {ok: false, error: "体检结果无法读取。", issues: [], summary: {}}; }
      renderAudit();
    });
    review?.exportFinished?.connect(raw => {
      let result;
      try { result = JSON.parse(raw); } catch { result = {ok: false, error: "导出结果无法读取。"}; }
      const status = $("export-status");
      if (!result.ok) {
        if (status) status.textContent = result.error || "导出失败。";
        $("export-submit").disabled = false;
        $("export-save-as").disabled = false;
        return;
      }
      exportResult = result;
      if (status) {
        status.textContent = `已完成：${result.bytes} 字节，使用 ${result.engine_used} 引擎。`
          + (result.fallback_reason ? ` ${result.fallback_reason}` : "");
      }
      $("export-result-text").textContent = result.output_path || result.host_path;
      $("export-result").hidden = false;
      $("export-submit").disabled = false;
      $("export-save-as").disabled = false;
      refreshTree();
    });

    $("explorer-toggle")?.addEventListener("click", () => setOpen(!open, true));
    $("explorer-close")?.addEventListener("click", () => setOpen(false, true));
    $("explorer-new-file")?.addEventListener("click", () => setCreateBar(createKind === "file" ? "" : "file"));
    $("explorer-new-folder")?.addEventListener("click", () => setCreateBar(createKind === "folder" ? "" : "folder"));
    $("explorer-import")?.addEventListener("click", () => review?.importFiles());
    $("explorer-export")?.addEventListener("click", () => openExport("/"));
    $("explorer-audit")?.addEventListener("click", () => openAcademicAudit("/"));
    $("compliance-filter")?.addEventListener("change", renderAudit);
    $("compliance-rerun")?.addEventListener("click", () => openAcademicAudit(auditTarget));
    $("compliance-fix")?.addEventListener("click", draftAuditFixPrompt);
    $("explorer-reveal")?.addEventListener("click", () => review?.openFolder());
    $("explorer-refresh")?.addEventListener("click", () => refreshTree());
    $("explorer-bind")?.addEventListener("click", () => bindCurrentFolder());

    $("explorer-create-confirm")?.addEventListener("click", submitCreateBar);
    $("explorer-create-cancel")?.addEventListener("click", () => setCreateBar(""));
    $("explorer-create-input")?.addEventListener("keydown", event => {
      if (event.key === "Enter") { event.preventDefault(); submitCreateBar(); }
      if (event.key === "Escape") { event.preventDefault(); setCreateBar(""); }
    });

    $("new-project-folder")?.addEventListener("click", openProjectDialog);
    $("open-project-folder")?.addEventListener("click", openExistingFolder);
    $("welcome-new-folder")?.addEventListener("click", openProjectDialog);
    $("welcome-open-folder")?.addEventListener("click", openExistingFolder);
    $("welcome-project-files")?.addEventListener("click", () => {
      window.FireflyEditor?.back();
      setOpen(true, true);
    });

    $("project-browse")?.addEventListener("click", () => {
      bridge?.pickParentFolder($("project-parent-input").value, picked => {
        if (picked) $("project-parent-input").value = picked;
      });
    });
    $("project-cancel")?.addEventListener("click", () => $("project-dialog").close());
    $("project-close")?.addEventListener("click", () => $("project-dialog").close());
    $("project-template-select")?.addEventListener("change", event => renderTemplatePreview(academicTemplates.find(item => item.id === event.target.value)));
    $("project-form")?.addEventListener("submit", event => {
      event.preventDefault();
      const parent = $("project-parent-input").value.trim();
      const name = $("project-name-input").value.trim();
      const code = chatState?.mode === "code";
      const template = code ? "none" : $("project-template-select").value;
      const status = $("project-dialog-status");
      if (!template) {
        status.textContent = "请等待项目模板加载完成。";
        return;
      }
      if (!name) {
        status.textContent = "请输入项目文件夹名称。";
        $("project-name-input").focus();
        return;
      }
      const complete = raw => {
        let res;
        try { res = JSON.parse(raw); } catch { res = {ok: false, error: "创建失败。"}; }
        if (!res.ok) {
          status.textContent = res.error || "创建失败。";
          return;
        }
        $("project-dialog").close();
        if (open) refreshTree();
      };
      if (code) bridge?.createProjectFolder(parent, name, false, complete);
      else bridge?.createProjectFolderWithTemplate(parent, name, template, complete);
    });
    window.FireflyWritingPane?.bind();
  }

  function openExport(source = "/") {
    if (!review || !chatState?.active_project) return;
    exportSource = source || "/";
    const dialog = $("export-dialog");
    if (!dialog) return;
    $("export-target").textContent = `导出目标：${exportSource}`;
    $("export-preview").textContent = "正在读取章节顺序…";
    $("export-status").textContent = "";
    $("export-result").hidden = true;
    $("export-submit").disabled = false;
    $("export-save-as").disabled = false;
    $("export-format").value = "docx";
    $("export-engine-label").hidden = false;
    $("export-engine").hidden = false;
    $("export-pandoc-status").hidden = false;
    const currentTrack = window.FireflyWritingPane?.getTrack?.() || "academic";
    $("export-preset").value = currentTrack === "novel" ? "novel" : "academic";
    $("export-title-input").value = "";
    $("export-author-input").value = "";
    $("export-page-break").checked = currentTrack === "novel";
    review.exportCapabilities?.(raw => {
      let caps;
      try { caps = JSON.parse(raw); } catch { caps = {}; }
      $("export-pandoc-status").textContent = caps.pandoc_available ? "Pandoc：可用" : "Pandoc：未安装，将使用内置引擎";
    });
    review.previewExportTargets(exportSource, raw => {
      let data;
      try { data = JSON.parse(raw); } catch { data = {ok: false, error: "章节预览失败。"}; }
      $("export-preview").textContent = data.ok
        ? (data.source_count === 1
          ? `单篇导出：${data.sources[0]}`
          : `将合并 ${data.source_count} 篇：\n${data.sources.join("\n")}`)
        : (data.error || "章节预览失败。");
    });
    if (!dialog.open) dialog.showModal();
  }

  function exportPayload(outputPath = "") {
    return {
      source_path: exportSource,
      output_format: $("export-format").value,
      preset: $("export-preset").value,
      engine: $("export-engine").value,
      title: $("export-title-input").value.trim(),
      author: $("export-author-input").value.trim(),
      page_break_between_chapters: $("export-page-break").checked,
      output_path: outputPath,
    };
  }

  $("export-format")?.addEventListener("change", () => {
    const pdf = $("export-format").value === "pdf";
    $("export-engine-label").hidden = pdf;
    $("export-engine").hidden = pdf;
    $("export-pandoc-status").hidden = pdf;
  });
  $("export-cancel")?.addEventListener("click", () => $("export-dialog")?.close());
  $("export-close")?.addEventListener("click", () => $("export-dialog")?.close());
  $("export-form")?.addEventListener("submit", event => {
    event.preventDefault();
    $("export-status").textContent = "正在导出…";
    $("export-submit").disabled = true;
    $("export-save-as").disabled = true;
    review?.startExport(JSON.stringify(exportPayload()));
  });
  $("export-save-as")?.addEventListener("click", () => {
    const format = $("export-format").value;
    const name = $("export-title-input").value.trim() || "文稿";
    review?.pickExportDestination(name, format, path => {
      if (path) {
        $("export-status").textContent = "正在导出…";
        $("export-submit").disabled = true;
        $("export-save-as").disabled = true;
        review.startExport(JSON.stringify(exportPayload(path)));
      }
    });
  });
  $("export-open")?.addEventListener("click", () => exportResult && review?.openExportFile(exportResult.host_path));
  $("export-reveal")?.addEventListener("click", () => exportResult && review?.revealExportFile(exportResult.host_path));

  return {bind, context, refresh: refreshTree, openDialog: openProjectDialog, setOpen, edit};
})();
