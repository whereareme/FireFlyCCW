"use strict";

window.reviewUI = (() => {
  const el = id => document.getElementById(id);
  let api, chat, current, visible = false, presentation = "closed", request = 0, selectedPath = "";
  let selectedHunk = 0, view = "unified", source = "run", gitCurrent = null, pendingTarget = null, previewRequest = 0;
  let mainParent, workspaceBody;
  let userSelectedSource = false, gitProbeRequest = 0, lastRunCount = null, lastGitCount = null;
  let collapsedFiles = new Set(), expandedGaps = new Set(), expandedLargeFiles = new Set();
  let gitReadyWaiters = [], lastRenderSignature = "";
  let activeComposer = null; // { path, hunkIndex, line, side, snippet, editingId }
  let reviewKey = "";
  const commentsByReview = new Map(), draftsByReview = new Map(), sending = new Set();
  const compactChromeHomes = new Map();

  const kindLabel = {modified: "修改", added: "新增", deleted: "删除"};
  const suffixLabel = {".md": "Markdown", ".markdown": "Markdown", ".txt": "TXT", ".tex": "LaTeX", ".latex": "LaTeX", ".docx": "DOCX"};
  const codeSuffixes = new Set([".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".css", ".html", ".rs", ".go", ".sh", ".ps1", ".sql", ".md", ".yaml", ".yml", ".toml", ".c", ".cpp", ".h", ".java"]);
  const keywordPattern = /\b(?:as|async|await|break|case|catch|class|const|continue|def|else|export|extends|for|from|fn|function|if|import|in|interface|let|match|new|null|package|private|public|return|select|struct|switch|throw|try|type|var|while|with|yield|and|or|not|True|False|None)\b/g;

  function switchReview(key) {
    if (reviewKey === key) return;
    if (activeComposer) draftsByReview.set(reviewKey, activeComposer);
    else draftsByReview.delete(reviewKey);
    if (!commentsByReview.get(reviewKey)?.length) commentsByReview.delete(reviewKey);
    reviewKey = key;
    activeComposer = draftsByReview.get(key) || null;
    lastRenderSignature = "";
  }
  function getComments() {
    if (!commentsByReview.has(reviewKey)) commentsByReview.set(reviewKey, []);
    return commentsByReview.get(reviewKey);
  }
  function suffixOf(path = "") {
    const match = String(path).toLowerCase().match(/(\.[a-z0-9]+)$/);
    return match ? match[1] : "";
  }
  function languageMark(path = "") {
    const suffix = suffixOf(path);
    return ({".css": "{}", ".html": "</>", ".js": "JS", ".jsx": "JS", ".ts": "TS",
      ".tsx": "TS", ".py": "PY", ".json": "{}", ".md": "MD", ".rs": "RS",
      ".go": "GO", ".sql": "SQL"}[suffix] || suffix.slice(1).toUpperCase() || "TXT");
  }
  function splitPath(path = "") {
    const normalized = String(path || "").replace(/\\/g, "/");
    const index = normalized.lastIndexOf("/");
    if (index < 0) return {name: normalized, dir: ""};
    return {name: normalized.slice(index + 1), dir: normalized.slice(0, index)};
  }

  function bindRevealContextMenu(target, path) {
    target.oncontextmenu = event => {
      event.preventDefault();
      window.fireflyContextMenu?.open(event.clientX, event.clientY, [
        window.fireflyContextMenu.revealItem({kind: "workspace", path}),
      ]);
    };
  }

  function highlightCodeLine(value, suffix = "") {
    const fragment = document.createDocumentFragment();
    const text = String(value ?? "");
    if (text.length > 500) {
      fragment.append(node("span", text));
      return fragment;
    }
    if (!codeSuffixes.has(String(suffix).toLowerCase())) {
      fragment.append(node("span", text));
      return fragment;
    }
    const pattern = /(\"(?:\\.|[^"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\/\/.*$|#.*$|\/\*.*?\*\/|--.*$|\b\d+(?:\.\d+)?\b)/g;
    let cursor = 0, match;
    while ((match = pattern.exec(text))) {
      if (match.index > cursor) appendCodeTokens(fragment, text.slice(cursor, match.index));
      const token = match[0];
      const className = /^(?:\/\/|#|\/\*|--)/.test(token) ? "syntax-comment" : /^\d/.test(token) ? "syntax-number" : "syntax-string";
      fragment.append(node("span", token, className));
      cursor = match.index + token.length;
    }
    if (cursor < text.length) appendCodeTokens(fragment, text.slice(cursor));
    return fragment;
  }

  function appendCodeTokens(parent, text) {
    let cursor = 0, match;
    keywordPattern.lastIndex = 0;
    while ((match = keywordPattern.exec(text))) {
      if (match.index > cursor) parent.append(node("span", text.slice(cursor, match.index)));
      parent.append(node("span", match[0], "syntax-keyword"));
      cursor = match.index + match[0].length;
    }
    if (cursor < text.length) parent.append(node("span", text.slice(cursor)));
  }

  function node(tag, text = "", className = "") {
    const value = document.createElement(tag);
    value.textContent = text;
    if (className) value.className = className;
    return value;
  }
  function button(text, action, className = "") {
    const value = node("button", text, className);
    value.type = "button";
    value.onclick = action;
    return value;
  }
  function svg(paths, className = "") {
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("aria-hidden", "true");
    if (className) icon.setAttribute("class", className);
    for (const d of paths) {
      const path = document.createElementNS(icon.namespaceURI, "path");
      path.setAttribute("d", d);
      icon.append(path);
    }
    return icon;
  }
  function splitLines(text) {
    return text ? String(text).split(/\r?\n/) : [];
  }
  function lineCount(text) {
    return splitLines(text).length;
  }
  function diffCounts(change) {
    const added = change?.added_lines ?? change?.addedLines ?? (change?.hunks || []).reduce((total, hunk) => total + lineCount(hunk.after), 0);
    const deleted = change?.deleted_lines ?? change?.deletedLines ?? (change?.hunks || []).reduce((total, hunk) => total + lineCount(hunk.before), 0);
    return {added, deleted};
  }
  function stats(change) {
    const {added, deleted} = diffCounts(change);
    return `+${added} -${deleted}`;
  }
  function renderStatsBadge(change, className = "review-stat-pills") {
    const {added, deleted} = diffCounts(change);
    const wrap = node("span", "", className);
    if (added > 0 || deleted === 0) wrap.append(node("span", `+${added}`, "review-stat-add"));
    if (deleted > 0) wrap.append(node("span", `-${deleted}`, "review-stat-del"));
    return wrap;
  }
  function isPending(change) {
    if (change?.status === "git") return false;
    return change?.status === "pending" || (change?.hunks || []).some(hunk => (hunk.status || "pending") === "pending");
  }
  function isCodeMode() {
    return (chat?.mode || document.body?.dataset?.appMode) === "code";
  }
  function setSourceUI(nextSource) {
    source = nextSource === "git" ? "git" : "run";
    document.querySelectorAll("[data-review-source]").forEach(item => {
      item.setAttribute("aria-pressed", String(item.dataset.reviewSource === source));
    });
    const runsNav = el("review-runs");
    const branchEl = el("review-git-branch");
    if (runsNav) runsNav.hidden = source === "git" && isCodeMode();
    if (branchEl) branchEl.hidden = !(source === "git" && isCodeMode() && branchEl.textContent);
    const contextLabel = el("review-context-label");
    if (contextLabel) {
      contextLabel.textContent = source === "git"
        ? `Git · ${gitCurrent?.branch || "工作区"}`
        : "本轮变更";
    }
  }

  function moveCodeChrome(code) {
    const toolbar = el("review-toolbar");
    const controls = toolbar?.querySelector(".review-editor-controls");
    if (!toolbar || !controls) return;
    const nodes = [document.querySelector(".review-context-chip"), document.querySelector(".review-meta-row"),
      el("review-refresh"), el("review-toggle-all"), el("review-expand")];
    if (code) {
      for (const item of nodes) {
        if (!item || compactChromeHomes.has(item)) continue;
        compactChromeHomes.set(item, {parent: item.parentNode, next: item.nextSibling});
        if (item.classList.contains("review-context-chip") || item.classList.contains("review-meta-row")) {
          toolbar.insertBefore(item, controls);
        } else {
          controls.insertBefore(item, controls.firstChild);
        }
      }
    } else {
      for (const item of nodes) {
        const home = compactChromeHomes.get(item);
        if (!home || !home.parent?.isConnected) continue;
        home.parent.insertBefore(item, home.next && home.next.parentNode === home.parent ? home.next : null);
        compactChromeHomes.delete(item);
      }
    }
  }
  function updateSourceCounts() {
    const runBadge = el("review-source-run-count");
    const gitBadge = el("review-source-git-count");
    if (runBadge) {
      runBadge.textContent = lastRunCount != null && lastRunCount > 0 ? String(lastRunCount) : "";
      runBadge.hidden = !(lastRunCount > 0);
    }
    if (gitBadge) {
      gitBadge.textContent = lastGitCount != null && lastGitCount > 0 ? String(lastGitCount) : "";
      gitBadge.hidden = !(lastGitCount > 0);
    }
  }

  function mountWorkspace(target) {
    window.fireflyUI?.closeMenus?.();
    const workspace = el("review-workspace");
    const dockHost = el("code-review-panel");
    if (!workspace) return;
    if (target === "docked" && dockHost) {
      if (workspace.parentNode !== dockHost) dockHost.append(workspace);
      workspace.dataset.presentation = "docked";
      dockHost.hidden = false;
      workspace.hidden = false;
      return;
    }
    if (mainParent && workspace.parentNode !== mainParent) {
      if (workspaceBody && workspaceBody.parentNode === mainParent) mainParent.insertBefore(workspace, workspaceBody);
      else mainParent.append(workspace);
    }
    workspace.dataset.presentation = target === "fullscreen" ? "fullscreen" : "closed";
    if (dockHost) dockHost.hidden = true;
    workspace.hidden = target !== "fullscreen";
  }
  function syncPresentationUI() {
    const code = isCodeMode();
    const docked = presentation === "docked" && code;
    const fullscreen = presentation === "fullscreen";
    document.body.classList.toggle("reviewing", fullscreen);
    if (el("review-back")) el("review-back").hidden = !fullscreen;
    if (el("review-expand")) el("review-expand").hidden = !docked;
    if (el("review-dock")) el("review-dock").hidden = !(fullscreen && code);
    if (el("review-refresh")) el("review-refresh").hidden = !code;
    if (el("review-open")) el("review-open").setAttribute("aria-expanded", String(presentation !== "closed"));
  }
  function hideOtherCodeTabs() {
    window.FireflyLibrary?.setLibraryOpen?.(false);
    window.workspaceUI?.setOpen?.(false);
    if (el("code-terminal-panel")) el("code-terminal-panel").hidden = true;
    if (el("code-memory-panel")) el("code-memory-panel").hidden = true;
    window.FireflyReading?.setReadingOpen?.(false);
    window.FireflyNovel?.setNovelOpen?.(false);
    window.FireflyMemory?.setWritingOpen?.(false);
    window.FireflyWritingPane?.setLastTab?.("review");
  }
  function openDocked({refreshData = true} = {}) {
    if (!isCodeMode()) return openFullscreen({refreshData});
    const wasClosed = presentation === "closed";
    hideOtherCodeTabs();
    presentation = "docked";
    visible = true;
    mountWorkspace("docked");
    syncPresentationUI();
    window.FireflyWritingPane?.sync?.();
    if (wasClosed) api?.open?.();
    if (wasClosed && isCodeMode()) refresh();
    else if ((!wasClosed && refreshData) || (!current && !isCodeMode())) refresh();
    else if (current) render(current);
  }
  function openFullscreen({refreshData = true} = {}) {
    window.FireflyLibrary?.setLibraryOpen?.(false);
    const wasClosed = presentation === "closed";
    presentation = "fullscreen";
    visible = true;
    mountWorkspace("fullscreen");
    syncPresentationUI();
    window.FireflyWritingPane?.sync?.();
    if (wasClosed) api?.open?.();
    if (wasClosed && isCodeMode()) refresh();
    else if ((!wasClosed && refreshData) || (!current && !isCodeMode())) refresh();
    else if (current) render(current);
  }
  function expandToFullscreen() {
    openFullscreen({refreshData: !current});
  }
  function collapseToDocked() {
    if (isCodeMode()) openDocked({refreshData: !current});
  }
  function closeDocked() {
    if (presentation !== "docked") return;
    presentation = "closed";
    visible = false;
    request++;
    previewRequest++;
    gitProbeRequest++;
    mountWorkspace("closed");
    syncPresentationUI();
  }
  function close({resetSource = true} = {}) {
    presentation = "closed";
    visible = false;
    if (resetSource) {
      userSelectedSource = false;
      setSourceUI("run");
    }
    request++;
    previewRequest++;
    gitProbeRequest++;
    mountWorkspace("closed");
    syncPresentationUI();
    window.FireflyWritingPane?.sync?.();
  }
  function context(value) {
    const changed = chat?.active_project !== value.active_project || chat?.workspace?.path !== value.workspace?.path || chat?.mode !== value.mode;
    const modeChanged = chat?.mode !== value.mode;
    chat = value;
    const pending = Number(value.pending_review || 0);
    const project = window.FireflyCode.isProjectMode(value.mode);
    const code = (value?.mode || document.body?.dataset?.appMode) === "code";
    const sourceSwitch = el("review-source-switch");
    if (sourceSwitch) sourceSwitch.hidden = !code;
    moveCodeChrome(code);
    if (!code) setSourceUI("run");
    el("review-open").hidden = !project;
    el("review-back").querySelector("span").textContent = code ? "返回编程对话" : "返回写作对话";
    if (el("review-heading")) el("review-heading").textContent = code ? "代码变更" : "变更记录";
    const reviewOpen = el("review-open");
    const reviewTitle = code ? "审视代码变更与 Git 差异" : "审视写作 Agent 的实际修改";
    if (reviewOpen) {
      reviewOpen.title = reviewTitle;
      reviewOpen.setAttribute("aria-label", reviewTitle);
    }
    el("review-workspace")?.setAttribute("aria-label", code ? "代码变更审视工作区" : "写作修改审视工作区");
    el("review-import").hidden = code;
    el("review-badge").textContent = pending ? String(pending) : "";
    el("review-badge").hidden = !pending;
    if (!project || modeChanged) close();
    if (changed) {
      selectedPath = "";
      current = null;
      gitCurrent = null;
      pendingTarget = null;
      userSelectedSource = false;
      lastRunCount = null;
      lastGitCount = null;
      collapsedFiles.clear();
      expandedGaps.clear();
      expandedLargeFiles.clear();
      switchReview("");
      el("review-source").replaceChildren();
      el("review-submit-comments").hidden = true;
      previewRequest++;
      gitProbeRequest++;
      updateSourceCounts();
    }
    syncPresentationUI();
    if (visible && api) refresh();
    window.FireflyWritingPane?.setMode(value.mode);
    window.FireflyWritingPane?.sync();
  }

  function probeGitInBackground(autoFallback = false) {
    if (!visible || !api || !isCodeMode()) return;
    const seq = ++gitProbeRequest;
    requestGitSnapshot(autoFallback, raw => {
      if (!visible || seq !== gitProbeRequest) return;
      let value;
      try { value = JSON.parse(raw); } catch { return; }
      if (!value || !value.ok) return;
      gitCurrent = value;
      lastGitCount = Array.isArray(value.files) ? value.files.length : 0;
      updateSourceCounts();
      if (autoFallback && source === "run" && !userSelectedSource && value.is_git && lastGitCount > 0) {
        setSourceUI("git");
        renderGitPayload(value);
      }
    });
  }

  function refresh() {
    if (!visible || !api) return;
    if (source === "git" && isCodeMode()) {
      loadGit();
      return;
    }
    const sequence = ++request;
    api.snapshot(raw => {
      if (!visible || sequence !== request) return;
      let value;
      try { value = JSON.parse(raw); } catch { el("review-notice").textContent = "无法读取审视数据。"; return; }
      if (value.error) { el("review-notice").textContent = value.error; return; }
      if (value.project !== chat?.active_project) return;
      let targetReady = !pendingTarget?.runId || value.run?.id === pendingTarget.runId;
      if (pendingTarget?.runId && !targetReady) {
        if (!pendingTarget.attempted) {
          pendingTarget.attempted = true;
          const target = pendingTarget;
          if (typeof api.openFile === "function") {
            let completed = false;
            const done = () => {
              if (completed) return;
              completed = true;
              refresh();
            };
            try {
              const result = api.openFile(target.runId, target.path || "", done);
              if (result?.then) result.then(done, done);
            } catch (_) { done(); }
          } else {
            api.selectRun(target.runId);
          }
          return;
        }
        pendingTarget.runId = "";
        pendingTarget.path = "";
        targetReady = false;
      }
      const runChanges = value.run?.changes || [];
      lastRunCount = runChanges.length;
      updateSourceCounts();
      const targetPath = targetReady ? (pendingTarget?.path || "") : "";
      pendingTarget = null;
      render(value);
      if (targetPath) {
        selectPath(targetPath, {scroll: true, focusCard: true});
      }
      if (isCodeMode()) {
        const shouldFallback = !userSelectedSource && !targetPath && runChanges.length === 0;
        probeGitInBackground(shouldFallback);
      }
    });
  }

  function renderGitPayload(value) {
    const changes = (value.files || []).map(item => ({
      ...item,
      before_text: item.before_text ?? item.before ?? "",
      after_text: item.after_text ?? item.after ?? "",
      status: "git",
      hunks: item.hunks || [],
    }));
    const gitValue = {
      git: true,
      is_git: Boolean(value.is_git),
      branch: value.branch || "",
      notice: value.notice || "",
      files: changes,
      run: {changes},
      busy: false,
    };
    render(gitValue);
  }

  function loadGit(force = false) {
    const sequence = ++request;
    if (typeof api.requestGitDiff !== "function" && typeof api.gitDiffSnapshot !== "function") {
      el("review-notice").textContent = "当前后端不支持 Git 工作区视图。";
      return;
    }
    requestGitSnapshot(force, raw => {
      if (!visible || sequence !== request || source !== "git") return;
      let value;
      try { value = JSON.parse(raw); } catch { value = {ok: false, notice: "无法读取 Git 工作区。"}; }
      if (!value.ok) {
        el("review-notice").textContent = value.notice || value.error || "无法读取 Git 工作区。";
        render({git: true, is_git: false, branch: "", notice: value.notice || "", files: [], run: {changes: []}, busy: false});
        return;
      }
      gitCurrent = value;
      lastGitCount = Array.isArray(value.files) ? value.files.length : 0;
      updateSourceCounts();
      renderGitPayload(value);
    });
  }

  function requestGitSnapshot(force, callback) {
    if (typeof api?.requestGitDiff === "function" && typeof api?.gitDiffReady?.connect === "function") {
      gitReadyWaiters.push(callback);
      api.requestGitDiff(Boolean(force));
      return;
    }
    if (typeof api?.gitDiffSnapshot === "function") api.gitDiffSnapshot(callback);
  }

  function filteredChanges(value) {
    const filter = el("review-filter")?.value || "all";
    return (value?.run?.changes || []).filter(change => filter === "all" || change.kind === filter);
  }

  function selectPath(path, {scroll = true, focusCard = true} = {}) {
    selectedPath = path;
    selectedHunk = 0;
    if (path) collapsedFiles.delete(path);
    if (!current) return;
    const changes = filteredChanges(current);
    const inChanges = changes.some(entry => entry.path === path);
    if (inChanges) {
      render(current);
      if (scroll && focusCard) {
        requestAnimationFrame(() => {
          const target = isCodeMode()
            ? findFileCard(path)
            : (el("review-source")?.querySelector(".review-hunk") || el("review-source"));
          if (target) {
            target.scrollIntoView({behavior: "smooth", block: "start"});
            jumpHighlight(target);
          }
        });
      }
    } else if (path) {
      previewFile(path);
    }
  }

  function jumpHighlight(target) {
    if (!target) return;
    target.classList.remove("is-jump-highlight");
    requestAnimationFrame(() => {
      target.classList.add("is-jump-highlight");
      window.setTimeout(() => target.classList.remove("is-jump-highlight"), 1400);
    });
  }

  function findFileCard(path) {
    const container = el("review-source");
    if (!container) return null;
    return Array.from(container.querySelectorAll(".review-file-card")).find(card => card.dataset.path === path) || null;
  }

  function renderRuns(value) {
    const select = el("review-run-select");
    const runsNav = el("review-runs");
    const branchEl = el("review-git-branch");
    const metaRow = document.querySelector(".review-meta-row");
    if (value.git) {
      if (metaRow) metaRow.hidden = false;
      if (runsNav) runsNav.hidden = true;
      if (branchEl) {
        branchEl.textContent = value.branch ? `⎇ ${value.branch}` : "Git 工作区";
        branchEl.hidden = false;
      }
      return;
    }
    if (branchEl) branchEl.hidden = true;
    if (runsNav) runsNav.hidden = false;
    select.replaceChildren();
    const runs = value.runs || [];
    if (metaRow) metaRow.hidden = isCodeMode() && !runs.length;
    if (!runs.length) {
      const option = node("option", "暂无变更记录");
      option.value = "";
      select.append(option);
      select.disabled = true;
      return;
    }
    for (const run of runs) {
      const timeText = (run.started_at || "").replace("T", " ").slice(5, 16) || run.started_at || "";
      const prefix = run.status === "active" ? "进行中" : isCodeMode() ? "编程" : "写作";
      const option = node("option", `${prefix} · ${timeText}`);
      option.value = run.id;
      option.selected = value.run?.id === run.id;
      select.append(option);
    }
    select.disabled = false;
  }

  function renderFiles(value) {
    const list = el("review-documents");
    list.replaceChildren();
    if (!(value.files || []).length) {
      list.append(node("p", isCodeMode() ? "项目文件夹里还没有可预览的源码文件。" : "项目文件夹里还没有可预览的文档。", "review-empty"));
      return;
    }
    for (const file of value.files) {
      const item = button("", () => {
        const change = value.run?.changes?.find(entry => entry.path === file.path);
        if (change) selectPath(change.path);
        else previewFile(file.path);
      }, "review-document");
      item.classList.toggle("selected", file.path === selectedPath);
      item.dataset.path = file.path;
      item.title = file.path;
      bindRevealContextMenu(item, file.path);
      item.append(
        node("span", suffixLabel[file.suffix] || file.suffix?.toUpperCase() || "TEXT", "review-file-type"),
        node("span", file.path, "review-file-name"),
      );
      list.append(item);
    }
  }

  function fileStatus(change) {
    const status = change?.status || "pending";
    if (status === "git") return "未提交";
    return status === "accepted" ? "已接受" : status === "rejected" ? "已拒绝" : "待审视";
  }

  function renderChangeItem(change, value) {
    const row = node("div", "", "review-issue");
    row.classList.toggle("selected", change.path === selectedPath);
    row.classList.toggle("is-accepted", change.status === "accepted");
    row.dataset.path = change.path;
    bindRevealContextMenu(row, change.path);
    row.setAttribute("role", "button");
    row.tabIndex = 0;

    const {name, dir} = splitPath(change.path);
    const marker = node("span", languageMark(change.path), `review-kind review-kind-${change.kind}`);
    marker.title = kindLabel[change.kind] || change.kind;

    const info = node("span", "", "review-issue-info");
    const nameEl = node("span", name || change.path, "review-issue-name");
    nameEl.title = change.path;
    info.append(nameEl);
    if (dir) info.append(node("span", dir, "review-issue-dir"));

    const right = node("span", "", "review-issue-right");
    if (!value.git && change.status === "accepted") {
      right.append(node("span", "✓", "review-issue-done-mark"));
    } else if (!value.git && !value.busy && isPending(change)) {
      const quickActions = node("span", "", "review-issue-quick");
      const acc = button("✓", event => { event.stopPropagation(); api.acceptFile(change.path); }, "review-quick-accept");
      acc.title = "接受此文件";
      acc.setAttribute("aria-label", `接受 ${change.path}`);
      const rej = button("✕", event => { event.stopPropagation(); api.rejectFile(change.path); }, "review-quick-reject");
      rej.title = "撤销此文件";
      rej.setAttribute("aria-label", `撤销 ${change.path}`);
      quickActions.append(acc, rej);
      right.append(quickActions);
    }

    row.append(marker, info, right);
    const activate = () => selectPath(change.path, {scroll: true, focusCard: true});
    row.onclick = activate;
    row.onkeydown = event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        activate();
      }
    };
    return row;
  }

  function renderIssues(value, changes) {
    const list = el("review-issues");
    const section = el("review-findings");
    list.replaceChildren();
    el("review-count").textContent = String(changes.length);

    if (section) {
      // In docked narrow code mode, hide the redundant empty file-list section when 0 changes.
      const hideEmpty = isCodeMode() && presentation === "docked" && changes.length === 0;
      section.hidden = hideEmpty;
    }

    if (!changes.length) {
      list.append(node("p", value.git
        ? "Git 工作区暂无符合筛选条件的变更。"
        : value.run ? "这次请求没有符合筛选条件的文件变更。" : isCodeMode() ? "还没有可审视的编程请求。" : "还没有可审视的写作请求。", "review-empty"));
      return;
    }
    for (const change of changes) list.append(renderChangeItem(change, value));
  }

  function appendSegments(parent, segments, fallback, side) {
    if (!Array.isArray(segments) || !segments.length) {
      parent.append(node("span", fallback));
      return;
    }
    let cursor = 0;
    for (const segment of segments) {
      const text = side === "before" ? segment.before : segment.after;
      if (!text) continue;
      const index = fallback.indexOf(text, cursor);
      if (index < 0) continue;
      if (index > cursor) parent.append(node("span", fallback.slice(cursor, index)));
      parent.append(node("span", text, segment.kind === "equal" ? "" : `review-word-${side}`));
      cursor = index + text.length;
    }
    if (cursor < fallback.length) parent.append(node("span", fallback.slice(cursor)));
    if (!parent.childNodes.length) parent.append(node("span", fallback));
  }

  function pairedLineSegments(before, after) {
    if (!before || !after || before.length > 400 || after.length > 400) return [null, null];
    let prefix = 0;
    while (prefix < before.length && prefix < after.length && before[prefix] === after[prefix]) prefix++;
    let suffix = 0;
    while (suffix < before.length - prefix && suffix < after.length - prefix
      && before[before.length - suffix - 1] === after[after.length - suffix - 1]) suffix++;
    const oldMiddle = before.slice(prefix, before.length - suffix);
    const newMiddle = after.slice(prefix, after.length - suffix);
    const oldSegments = [], newSegments = [];
    if (prefix) {
      const equal = before.slice(0, prefix);
      oldSegments.push({kind: "equal", before: equal, after: equal});
      newSegments.push({kind: "equal", before: equal, after: equal});
    }
    if (oldMiddle) oldSegments.push({kind: "replace", before: oldMiddle, after: newMiddle});
    if (newMiddle) newSegments.push({kind: "replace", before: oldMiddle, after: newMiddle});
    if (suffix) {
      const equal = before.slice(before.length - suffix);
      oldSegments.push({kind: "equal", before: equal, after: equal});
      newSegments.push({kind: "equal", before: equal, after: equal});
    }
    return [oldSegments, newSegments];
  }

  function rerenderFileCard(path) {
    lastRenderSignature = "";
    if (!activeComposer) {
      el("review-source").querySelector(":scope > .review-comment-composer")?.remove();
      const notice = el("review-notice");
      if (notice.textContent === "请先保存或取消正在编辑的意见。") notice.textContent = current?.notice || "";
    }
    if (!isCodeMode() || !current) {
      if (current) render(current);
      return;
    }
    const change = current.run?.changes?.find(item => item.path === path);
    const card = findFileCard(path);
    if (change && card) {
      card.replaceWith(renderFileCard(change, current));
      syncSidebarSelection();
      updateFooterBar(current, filteredChanges(current));
    } else {
      render(current);
    }
  }

  function hasUnfinishedComment() {
    if (!activeComposer?.initialText?.trim() || activeComposer.initialText === activeComposer.originalText) return false;
    const host = el("review-source");
    const input = host.querySelector(".review-comment-input");
    if (!input) host.prepend(renderCommentComposer(activeComposer));
    el("review-notice").textContent = "请先保存或取消正在编辑的意见。";
    host.querySelector(".review-comment-input")?.focus();
    return true;
  }

  function openCommentComposer(anchor) {
    const previous = activeComposer;
    if (previous && previous.path === anchor.path && previous.line === anchor.line
        && previous.side === anchor.side && previous.editingId === anchor.editingId) anchor = previous;
    else if (hasUnfinishedComment()) return;
    if (anchor !== previous) anchor.originalText = anchor.initialText;
    activeComposer = anchor;
    if (previous && previous.path !== anchor.path) rerenderFileCard(previous.path);
    rerenderFileCard(anchor.path);
    requestAnimationFrame(() => {
      const textarea = el("review-source")?.querySelector(".review-comment-input");
      textarea?.focus();
    });
  }

  function saveComment(anchor, rawText) {
    const text = String(rawText || "").trim();
    if (!text) return;
    const list = getComments();
    if (anchor.editingId) {
      const existing = list.find(item => item.id === anchor.editingId);
      if (existing) existing.text = text;
    } else {
      list.push({
        id: `c-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        path: anchor.path,
        line: anchor.line,
        side: anchor.side || "after",
        snippet: String(anchor.snippet || "").trim().slice(0, 180),
        text,
      });
    }
    activeComposer = null;
    rerenderFileCard(anchor.path);
  }

  function deleteComment(commentId) {
    const list = getComments();
    const index = list.findIndex(item => item.id === commentId);
    const path = index >= 0 ? list[index].path : selectedPath;
    if (index >= 0) list.splice(index, 1);
    if (activeComposer?.editingId === commentId) activeComposer = null;
    rerenderFileCard(path);
  }

  function renderCommentCard(comment) {
    const card = node("div", "", "review-comment-card");
    card.dataset.commentId = comment.id;
    const head = node("div", "", "review-comment-card-head");
    const loc = comment.line ? `${comment.side === "before" ? "修改前" : "修改后"}第 ${comment.line} 行` : "文件意见";
    head.append(node("span", `审视意见 · ${loc}`, "review-comment-badge"));
    const actions = node("div", "", "review-comment-card-actions");
    actions.append(
      button("编辑", () => openCommentComposer({
        path: comment.path,
        line: comment.line,
        side: comment.side,
        snippet: comment.snippet,
        editingId: comment.id,
        initialText: comment.text,
      }), "review-comment-action"),
      button("删除", () => deleteComment(comment.id), "review-comment-action review-comment-delete"),
    );
    head.append(actions);
    const body = node("p", comment.text, "review-comment-text");
    card.append(head, body);
    return card;
  }

  function renderCommentComposer(anchor) {
    const box = node("div", "", "review-comment-composer");
    const loc = anchor.line ? `${anchor.path} · 第 ${anchor.line} 行` : anchor.path;
    box.append(node("div", `添加审视意见 · ${loc}`, "review-comment-composer-head"));
    const textarea = document.createElement("textarea");
    textarea.className = "review-comment-input";
    textarea.rows = 2;
    textarea.placeholder = "输入修改建议或问题（Ctrl+Enter 添加）…";
    textarea.value = anchor.initialText || "";
    textarea.oninput = () => { anchor.initialText = textarea.value; };
    textarea.onkeydown = event => {
      if (event.isComposing) return;
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        saveComment(anchor, textarea.value);
      } else if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        activeComposer = null;
        rerenderFileCard(anchor.path);
      }
    };
    const foot = node("div", "", "review-comment-composer-foot");
    const cancel = button("取消", () => {
      activeComposer = null;
      rerenderFileCard(anchor.path);
    }, "review-comment-cancel");
    const submit = button(anchor.editingId ? "保存修改" : "添加意见", () => saveComment(anchor, textarea.value), "review-comment-save");
    foot.append(cancel, submit);
    box.append(textarea, foot);
    return box;
  }

  function attachLineComments(container, path, lineNumber, side) {
    const matches = getComments().filter(c => c.path === path && c.line === lineNumber && (c.side || "after") === side);
    for (const comment of matches) {
      if (activeComposer?.editingId === comment.id) {
        container.append(renderCommentComposer(activeComposer));
      } else {
        container.append(renderCommentCard(comment));
      }
    }
    if (activeComposer && !activeComposer.editingId && activeComposer.path === path && activeComposer.line === lineNumber && (activeComposer.side || "after") === side) {
      container.append(renderCommentComposer(activeComposer));
    }
  }

  function lineRow(oldNumber, newNumber, prefix, text, className = "", segments, side = "", filePath = selectedPath, commentable = false) {
    const row = node("div", "", `review-code-row ${className}`);
    if (isCodeMode()) {
      const lineNum = side === "before" ? oldNumber : (newNumber ?? oldNumber);
      const numberCell = node("span", lineNum == null ? "" : String(lineNum), "review-line-number");
      if (commentable) {
        const commentBtn = button("+", event => {
          event.stopPropagation();
          openCommentComposer({
            path: filePath,
            line: lineNum || 0,
            side: side || (oldNumber != null && newNumber == null ? "before" : "after"),
            snippet: text,
          });
        }, "review-line-comment-btn");
        commentBtn.title = "在此行添加审视意见";
        commentBtn.setAttribute("aria-label", `在 ${filePath} 第 ${lineNum || 1} 行添加审视意见`);
        numberCell.append(commentBtn);
      }
      row.append(numberCell);
      const content = node("span", "", "review-code-text");
      if (segments?.length && text.length <= 500) appendSegments(content, segments, text, side);
      else content.append(highlightCodeLine(text || " ", suffixOf(filePath)));
      row.append(content);
      return row;
    }
    const oldCell = node("span", oldNumber == null ? "" : String(oldNumber), "review-old-number");
    const newCell = node("span", newNumber == null ? "" : String(newNumber), "review-new-number");
    const prefixCell = node("span", prefix, "review-prefix");

    if (commentable && isCodeMode()) {
      const lineNum = side === "before" ? oldNumber : (newNumber ?? oldNumber);
      const commentBtn = button("+", event => {
        event.stopPropagation();
        openCommentComposer({
          path: filePath,
          line: lineNum || 0,
          side: side || (oldNumber != null && newNumber == null ? "before" : "after"),
          snippet: text,
        });
      }, "review-line-comment-btn");
      commentBtn.title = "在此行添加审视意见";
      commentBtn.setAttribute("aria-label", `在 ${filePath} 第 ${lineNum || 1} 行添加审视意见`);
      prefixCell.append(commentBtn);
    }

    row.append(oldCell, newCell, prefixCell);
    const content = node("span", "", "review-code-text");
    if (segments && side) appendSegments(content, segments, text, side);
    else content.append(node("span", text || " "));
    row.append(content);
    return row;
  }

  function appendLineWithComments(container, oldNumber, newNumber, prefix, text, className, segments, side, filePath, commentable) {
    container.append(lineRow(oldNumber, newNumber, prefix, text, className, segments, side, filePath, commentable));
    if (commentable && isCodeMode()) {
      const effectiveSide = side || (oldNumber != null && newNumber == null ? "before" : "after");
      const lineNum = effectiveSide === "before" ? oldNumber : (newNumber ?? oldNumber);
      if (lineNum) attachLineComments(container, filePath, lineNum, effectiveSide);
    }
  }

  function hunkRangeHeader(hunk) {
    const oldCount = lineCount(hunk.before);
    const newCount = lineCount(hunk.after);
    const oldStart = hunk.before_start || 0;
    const newStart = hunk.after_start || 0;
    return `@@ -${oldStart},${oldCount} +${newStart},${newCount} @@`;
  }

  function computeHunkWindows(change) {
    const hunks = change.hunks || [];
    const oldLines = splitLines(change.before_text ?? change.before ?? "");
    const newLines = splitLines(change.after_text ?? change.after ?? "");
    const hasFull = oldLines.length > 0 || newLines.length > 0;
    const CONTEXT = 3;

    const windows = hunks.map(hunk => ({
      lead: [],
      trail: [],
      gapBefore: null,
      gapAfter: null,
      hunk,
    }));

    if (!hasFull || newLines.length === 0) {
      hunks.forEach((hunk, idx) => {
        const oldCtx = hunk.before_context || [];
        const newCtx = hunk.after_context || [];
        const count = Math.max(oldCtx.length, newCtx.length);
        for (let i = 0; i < count; i++) {
          windows[idx].lead.push({
            oldNum: (hunk.before_start || 1) - oldCtx.length + i,
            newNum: (hunk.after_start || 1) - newCtx.length + i,
            text: newCtx[i] ?? oldCtx[i] ?? "",
          });
        }
      });
      return windows;
    }

    let cursorNew = 0;
    for (let idx = 0; idx < hunks.length; idx++) {
      const hunk = hunks[idx];
      const nextHunk = idx + 1 < hunks.length ? hunks[idx + 1] : null;
      const beforeCount = lineCount(hunk.before);
      const afterCount = lineCount(hunk.after);
      const newStartIdx = Math.max(0, (hunk.after_start || 1) - 1);
      const oldStartIdx = Math.max(0, (hunk.before_start || 1) - 1);
      const newEndIdx = Math.min(newLines.length, newStartIdx + afterCount);
      const oldEndIdx = Math.min(oldLines.length, oldStartIdx + beforeCount);

      // Leading context starts no earlier than cursorNew (which already accounts for prev trail)
      const firstTopContext = idx === 0 && newStartIdx > CONTEXT * 2;
      const desiredLeadStart = firstTopContext
        ? newStartIdx - CONTEXT
        : Math.max(cursorNew, newStartIdx - CONTEXT);
      if (firstTopContext) {
        for (let nIdx = 0; nIdx < CONTEXT; nIdx++) {
          windows[idx].lead.push({
            oldNum: nIdx < oldLines.length ? nIdx + 1 : null,
            newNum: nIdx + 1,
            text: newLines[nIdx] ?? oldLines[nIdx] ?? "",
          });
        }
        windows[idx].gapBefore = {
          fromNewIdx: CONTEXT,
          toNewIdx: newStartIdx,
          oldOffset: oldStartIdx - newStartIdx,
          afterLead: true,
        };
      }
      if (!firstTopContext && desiredLeadStart > cursorNew) {
        windows[idx].gapBefore = {
          fromNewIdx: cursorNew,
          toNewIdx: desiredLeadStart,
          oldOffset: oldStartIdx - newStartIdx,
        };
      }
      const leadCount = firstTopContext ? 0 : Math.max(0, newStartIdx - desiredLeadStart);
      for (let i = 0; i < leadCount; i++) {
        const nIdx = desiredLeadStart + i;
        const oIdx = oldStartIdx - leadCount + i;
        windows[idx].lead.push({
          oldNum: oIdx >= 0 && oIdx < oldLines.length ? oIdx + 1 : null,
          newNum: nIdx + 1,
          text: newLines[nIdx] ?? oldLines[oIdx] ?? "",
        });
      }

      // Trailing context extends up to CONTEXT lines without intruding into next hunk
      const nextStartNew = nextHunk ? Math.max(newEndIdx, (nextHunk.after_start || 1) - 1) : newLines.length;
      const trailEnd = Math.min(newLines.length, nextStartNew, newEndIdx + CONTEXT);
      for (let nIdx = newEndIdx; nIdx < trailEnd; nIdx++) {
        const offset = nIdx - newEndIdx;
        const oIdx = oldEndIdx + offset;
        windows[idx].trail.push({
          oldNum: oIdx >= 0 && oIdx < oldLines.length ? oIdx + 1 : null,
          newNum: nIdx + 1,
          text: newLines[nIdx] ?? "",
        });
      }
      cursorNew = trailEnd;
      if (!nextHunk && newLines.length - trailEnd > CONTEXT) {
        windows[idx].gapAfter = {
          fromNewIdx: trailEnd,
          toNewIdx: newLines.length,
          oldOffset: oldLines.length - newLines.length,
        };
      }
    }

    return windows;
  }

  function renderGapExpander(change, fromNewIdx, toNewIdx, oldOffset) {
    const hiddenCount = toNewIdx - fromNewIdx;
    if (hiddenCount <= 0) return null;
    const gapKey = `${change.path}:${fromNewIdx}:${toNewIdx}`;
    const newLines = splitLines(change.after_text ?? change.after ?? "");
    const oldLines = splitLines(change.before_text ?? change.before ?? "");
    if (expandedGaps.has(gapKey)) {
      const block = node("div", "", "review-context-rows review-expanded-gap");
      for (let nIdx = fromNewIdx; nIdx < toNewIdx; nIdx++) {
        const oIdx = nIdx + oldOffset;
        appendLineWithComments(
          block,
          oIdx >= 0 && oIdx < oldLines.length ? oIdx + 1 : null,
          nIdx + 1,
          " ",
          newLines[nIdx] ?? "",
          "review-context-row",
          null,
          "after",
          change.path,
          true,
        );
      }
      return block;
    }
    const wrap = node("div", "", "review-gap-expander");
    const btn = button(`+${hiddenCount} 行未变更`, () => {
      expandedGaps.add(gapKey);
      if (current) render(current);
    }, "review-gap-expand");
    const up = button("+10", () => {
      expandedGaps.add(gapKey);
      if (current) render(current);
    }, "review-gap-step review-gap-step-up");
    const down = button("+10", () => {
      expandedGaps.add(gapKey);
      if (current) render(current);
    }, "review-gap-step review-gap-step-down");
    wrap.append(up, btn, down);
    return wrap;
  }

  function renderUnifiedHunk(change, hunk, index, windowSlice, value) {
    const filePath = change.path;
    const section = node("section", "", `review-hunk review-hunk-${hunk.kind}`);
    if (hunk.status === "accepted") section.classList.add("is-accepted");
    section.dataset.hunkIndex = String(index);
    section.dataset.path = filePath;

    const header = node("header", "", "review-hunk-header");
    const labelText = isCodeMode()
      ? `变更块 · ${stats({added_lines: lineCount(hunk.after), deleted_lines: lineCount(hunk.before)})}`
      : `${kindLabel[hunk.kind] || "变更"} · 原文 ${hunk.before_start || "—"} 行 · 修改后 ${hunk.after_start || "—"} 行`;
    header.append(node("h3", labelText));

    const actions = node("div", "", "review-hunk-actions");
    if (isCodeMode()) {
      const commentBtn = button("+ 意见", () => openCommentComposer({
        path: filePath,
        line: hunk.after_start || hunk.before_start || 1,
        side: hunk.kind === "deleted" ? "before" : "after",
        snippet: (hunk.after || hunk.before || "").split(/\r?\n/)[0] || "",
      }), "review-hunk-comment-btn");
      commentBtn.title = "对此变更块添加审视意见";
      actions.append(commentBtn);
    }
    if (!value.git) {
      const busy = Boolean(value.busy);
      if (hunk.hunk_rejectable === false) {
        actions.append(node("span", "DOCX 请整份撤销", "review-hunk-hint"));
      }
      const accept = button(hunk.status === "accepted" ? "已接受" : "接受", () => api.acceptHunk(filePath, index), "review-accept");
      const reject = button("撤销", () => api.rejectHunk(filePath, index), "review-reject");
      accept.disabled = busy || hunk.status === "accepted";
      reject.disabled = busy || hunk.status === "rejected" || hunk.hunk_rejectable === false;
      if (hunk.hunk_rejectable === false) reject.title = "DOCX 请使用拒绝此文件恢复";
      actions.append(accept, reject);
    }
    header.append(actions);
    section.append(header);

    const code = node("div", "", "review-code");
    const lead = windowSlice?.lead || [];
    const trail = windowSlice?.trail || [];
    if (lead.length) {
      const contextRows = node("div", "", "review-context-rows");
      for (const ctx of lead) {
        appendLineWithComments(contextRows, ctx.oldNum, ctx.newNum, " ", ctx.text, "review-context-row", null, "after", filePath, true);
      }
      code.append(contextRows);
    }
    if (windowSlice?.gapBefore?.afterLead) {
      const gap = renderGapExpander(change, windowSlice.gapBefore.fromNewIdx,
        windowSlice.gapBefore.toNewIdx, windowSlice.gapBefore.oldOffset);
      if (gap) code.append(gap);
    }

    let oldNum = hunk.before_start || 1;
    let nextNum = hunk.after_start || 1;
    const before = splitLines(hunk.before);
    const after = splitLines(hunk.after);
    if (hunk.kind === "added") {
      for (const text of after) appendLineWithComments(code, null, nextNum++, "+", text, "review-added-row", null, "after", filePath, true);
    } else if (hunk.kind === "deleted") {
      for (const text of before) appendLineWithComments(code, oldNum++, null, "-", text, "review-deleted-row", null, "before", filePath, true);
    } else {
      const pairs = Math.min(before.length, after.length);
      const segmentPairs = before.slice(0, pairs).map((text, i) => pairedLineSegments(text, after[i]));
      for (let i = 0; i < before.length; i++) {
        appendLineWithComments(code, oldNum++, null, "-", before[i], "review-deleted-row",
          i < pairs ? segmentPairs[i][0] : null, "before", filePath, true);
      }
      for (let i = 0; i < after.length; i++) {
        appendLineWithComments(code, null, nextNum++, "+", after[i], "review-added-row",
          i < pairs ? segmentPairs[i][1] : null, "after", filePath, true);
      }
    }

    if (trail.length) {
      const trailRows = node("div", "", "review-context-rows");
      for (const ctx of trail) {
        appendLineWithComments(trailRows, ctx.oldNum, ctx.newNum, " ", ctx.text, "review-context-row", null, "after", filePath, true);
      }
      code.append(trailRows);
    }

    section.append(code);
    return section;
  }

  function renderSplitHunk(change, hunk, index, value) {
    const filePath = change.path;
    const section = node("section", "", `review-hunk review-hunk-split review-hunk-${hunk.kind}`);
    if (hunk.status === "accepted") section.classList.add("is-accepted");
    section.dataset.hunkIndex = String(index);
    section.dataset.path = filePath;

    const header = node("header", "", "review-hunk-header");
    header.append(node("h3", isCodeMode()
      ? `${hunkRangeHeader(hunk)} · ${stats({added_lines: lineCount(hunk.after), deleted_lines: lineCount(hunk.before)})}`
      : `${kindLabel[hunk.kind] || "变更"} · ${stats({added_lines: lineCount(hunk.after), deleted_lines: lineCount(hunk.before)})}`));

    const actions = node("div", "", "review-hunk-actions");
    if (isCodeMode()) {
      actions.append(button("+ 意见", () => openCommentComposer({
        path: filePath,
        line: hunk.after_start || hunk.before_start || 1,
        side: hunk.kind === "deleted" ? "before" : "after",
        snippet: (hunk.after || hunk.before || "").split(/\r?\n/)[0] || "",
      }), "review-hunk-comment-btn"));
    }
    if (!value.git) {
      const busy = Boolean(value.busy);
      if (hunk.hunk_rejectable === false) {
        actions.append(node("span", "DOCX 请整份撤销", "review-hunk-hint"));
      }
      const accept = button(hunk.status === "accepted" ? "已接受" : "接受", () => api.acceptHunk(filePath, index), "review-accept");
      const reject = button("撤销", () => api.rejectHunk(filePath, index), "review-reject");
      accept.disabled = busy || hunk.status === "accepted";
      reject.disabled = busy || hunk.status === "rejected" || hunk.hunk_rejectable === false;
      actions.append(accept, reject);
    }
    header.append(actions);
    section.append(header);

    const grid = node("div", "", "review-split-grid");
    const left = node("div", "", "review-split-column review-before");
    const right = node("div", "", "review-split-column review-after");
    left.append(node("h4", "修改前"));
    right.append(node("h4", "修改后"));
    const before = splitLines(hunk.before);
    const after = splitLines(hunk.after);
    const rows = Math.max(before.length, after.length);
    const segmentPairs = before.slice(0, Math.min(before.length, after.length))
      .map((text, i) => pairedLineSegments(text, after[i]));
    for (let i = 0; i < rows; i++) {
      left.append(i < before.length
        ? lineRow((hunk.before_start || 1) + i, null, "-", before[i], "review-deleted-row",
          i < segmentPairs.length ? segmentPairs[i][0] : null, "before", filePath, true)
        : lineRow(null, null, " ", " ", "review-empty-row", null, "", filePath, false));
      right.append(i < after.length
        ? lineRow(null, (hunk.after_start || 1) + i, "+", after[i], "review-added-row",
          i < segmentPairs.length ? segmentPairs[i][1] : null, "after", filePath, true)
        : lineRow(null, null, " ", " ", "review-empty-row", null, "", filePath, false));
    }
    grid.append(left, right);
    section.append(grid);
    if (isCodeMode()) {
      const beforeStart = hunk.before_start || 1;
      const beforeEnd = beforeStart + Math.max(before.length - 1, 0);
      const afterStart = hunk.after_start || 1;
      const afterEnd = afterStart + Math.max(after.length - 1, 0);
      const inRange = item => item.path === filePath && item.line > 0 && (
        (item.side === "before" && item.line >= beforeStart && item.line <= beforeEnd)
        || ((item.side || "after") === "after" && item.line >= afterStart && item.line <= afterEnd)
      );
      const splitComments = node("div", "", "review-split-comments");
      for (const comment of getComments().filter(inRange)) {
        splitComments.append(activeComposer?.editingId === comment.id
          ? renderCommentComposer(activeComposer)
          : renderCommentCard(comment));
      }
      if (activeComposer && !activeComposer.editingId && inRange(activeComposer)) {
        splitComments.append(renderCommentComposer(activeComposer));
      }
      if (splitComments.childNodes.length) section.append(splitComments);
    }
    return section;
  }

  function renderFileCard(change, value) {
    const collapsed = collapsedFiles.has(change.path);
    const card = node("article", "", "review-file-card");
    card.dataset.path = change.path;
    bindRevealContextMenu(card, change.path);
    card.classList.toggle("is-collapsed", collapsed);
    card.classList.toggle("is-active", change.path === selectedPath);
    card.classList.toggle("is-accepted", change.status === "accepted");

    const header = node("header", "", "review-file-card-header");
    const toggle = button("", () => {
      selectedPath = change.path;
      if (collapsedFiles.has(change.path)) collapsedFiles.delete(change.path);
      else collapsedFiles.add(change.path);
      const card = findFileCard(change.path);
      if (card && current) card.replaceWith(renderFileCard(change, current));
      syncSidebarSelection();
    }, "review-file-card-toggle");
    toggle.setAttribute("aria-expanded", String(!collapsed));

    const chevron = svg([collapsed ? "m9 6 6 6-6 6" : "m6 9 6 6 6-6"], "review-file-chevron");
    const marker = node("span", languageMark(change.path), `review-kind review-kind-${change.kind}`);
    const {name, dir} = splitPath(change.path);
    const pathWrap = node("span", "", "review-file-card-path");
    const nameNode = node("strong", name || change.path, "review-file-card-name");
    nameNode.title = change.path;
    pathWrap.append(nameNode);
    if (dir) pathWrap.append(node("span", dir, "review-file-card-dir"));

    toggle.append(chevron, marker, pathWrap, renderStatsBadge(change, "review-file-card-stats"));

    const actions = node("div", "", "review-file-card-actions");
    if (isCodeMode() && change.kind !== "deleted" && !(change.kind === "added" && change.status === "rejected")) {
      const edit = button("编辑", event => {
        event.stopPropagation();
        window.workspaceUI.edit(change.path);
      }, "review-card-comment-btn review-card-edit");
      edit.title = "在编辑器中打开 " + change.path;
      actions.append(edit);
    }
    const commentCount = getComments().filter(c => c.path === change.path).length;
    const commentBtn = button(commentCount ? `意见 ${commentCount}` : "+ 意见", event => {
      event.stopPropagation();
      collapsedFiles.delete(change.path);
      openCommentComposer({path: change.path, line: 0, side: "after", snippet: ""});
    }, "review-card-comment-btn");
    commentBtn.title = "为此文件添加审视意见";
    actions.append(commentBtn);

    if (!value.git) {
      if (change.status === "accepted") {
        actions.append(node("span", "已接受", "review-status-pill review-status-accepted"));
      }
      const acceptBtn = button("接受", event => {
        event.stopPropagation();
        api.acceptFile(change.path);
      }, "review-accept");
      acceptBtn.disabled = Boolean(value.busy) || !isPending(change);
      const rejectBtn = button("撤销", event => {
        event.stopPropagation();
        api.rejectFile(change.path);
      }, "review-reject");
      rejectBtn.disabled = Boolean(value.busy);
      actions.append(acceptBtn, rejectBtn);
    }

    header.append(toggle, actions);
    card.append(header);

    const body = node("div", "", "review-file-card-body");
    body.hidden = collapsed;
    if (!collapsed) {
      // File-level comments (line === 0)
      attachLineComments(body, change.path, 0, "after");

      const hunks = change.hunks || [];
      if (!hunks.length) {
        body.append(node("p", "检测到文件变化，但没有可展开的文本差异。", "review-empty"));
      } else {
        const windows = computeHunkWindows(change);
        const lineTotal = hunks.reduce((total, hunk) => total + lineCount(hunk.before) + lineCount(hunk.after), 0);
        const lazy = lineTotal > 250 && !expandedLargeFiles.has(change.path);
        const visibleWindows = lazy ? windows.slice(0, 1) : windows;
        visibleWindows.forEach((winSlice, index) => {
          if (view === "unified" && winSlice.gapBefore && !winSlice.gapBefore.afterLead) {
            const gap = renderGapExpander(change, winSlice.gapBefore.fromNewIdx,
              winSlice.gapBefore.toNewIdx, winSlice.gapBefore.oldOffset);
            if (gap) body.append(gap);
          }
          body.append(view === "split"
            ? renderSplitHunk(change, winSlice.hunk, index, value)
            : renderUnifiedHunk(change, winSlice.hunk, index, winSlice, value));
          if (view === "unified" && winSlice.gapAfter) {
            const gap = renderGapExpander(change, winSlice.gapAfter.fromNewIdx,
              winSlice.gapAfter.toNewIdx, winSlice.gapAfter.oldOffset);
            if (gap) body.append(gap);
          }
        });
        if (lazy) {
          body.append(button(`显示剩余变更（${lineTotal} 行）`, () => {
            expandedLargeFiles.add(change.path);
            const card = findFileCard(change.path);
            if (card && current) card.replaceWith(renderFileCard(change, current));
          }, "review-large-diff-expand"));
        }
      }
    }
    card.append(body);
    return card;
  }

  function renderFormats(change) {
    const formats = change?.format_changes || [];
    const details = el("review-formats");
    const list = el("review-formats-list");
    list.replaceChildren();
    details.hidden = !formats.length;
    if (!formats.length) return;
    el("review-formats-summary").textContent = `格式变更 · ${formats.length} 处`;
    for (const format of formats) {
      const row = node("div", "", "review-format-row");
      row.append(
        node("strong", format.location || "格式调整"),
        node("span", `修改前：${format.before || "—"}`),
        node("span", `修改后：${format.after || "—"}`),
      );
      list.append(row);
    }
  }

  function renderPreview(path, result) {
    const sourceEl = el("review-source");
    sourceEl.replaceChildren();
    const toolbar = el("review-toolbar");
    if (toolbar) toolbar.hidden = false;
    el("review-title").textContent = path;
    el("review-location").textContent = "项目文件预览";
    el("review-file-stats").textContent = "";
    el("review-formats").hidden = true;
    el("review-accept-file").disabled = true;
    el("review-reject-file").disabled = true;
    el("review-prev").disabled = true;
    el("review-next").disabled = true;
    el("review-hunk-position").textContent = "预览";
    if (result.error) { sourceEl.append(node("p", result.error, "review-empty")); return; }
    if (result.editable) {
      sourceEl.append(button("编辑项目文件", () => window.workspaceUI.edit(path), "preview-edit"));
    }
    if (result.kind === "image" && typeof result.data_url === "string" && /^data:image\/png;base64,[A-Za-z0-9+/]+=*$/.test(result.data_url)) {
      const wrap = node("div", "", "review-image-preview");
      const img = document.createElement("img");
      img.className = "review-image-preview-img";
      img.src = result.data_url;
      img.alt = path;
      wrap.append(img);
      const dims = result.width && result.height ? `${result.width} × ${result.height}` : "";
      const fmt = result.format ? String(result.format).toUpperCase() : "";
      const sizeText = typeof result.bytes === "number" ? `${(result.bytes / 1024).toFixed(1)} KB` : "";
      const meta = [fmt, dims, sizeText].filter(Boolean).join(" · ");
      if (meta) {
        el("review-file-stats").textContent = meta;
        wrap.append(node("p", meta, "review-image-preview-meta"));
      }
      sourceEl.append(wrap);
      if (!result.content) return;
    }
    const pre = node("div", "", "review-preview");
    String(result.content || "").split("\n").forEach((line, index) => {
      pre.append(lineRow(null, index + 1, " ", line, "review-preview-row", null, "", path, false));
    });
    sourceEl.append(pre);
    if (result.truncated) sourceEl.append(node("p", "文件较大，仅显示前 200000 个字符。", "review-empty"));
  }

  function syncSidebarSelection() {
    document.querySelectorAll("#review-documents .review-document, #review-issues .review-issue").forEach(item => {
      item.classList.toggle("selected", item.dataset.path === selectedPath);
    });
  }

  function previewFile(path) {
    const sequence = ++previewRequest;
    selectedPath = path;
    syncSidebarSelection();
    api.readFilePreview(path, raw => {
      if (sequence !== previewRequest) return;
      let result;
      try { result = JSON.parse(raw); } catch { result = {error: "无法读取文件预览。"}; }
      renderPreview(path, result);
      requestAnimationFrame(() => {
        const target = el("review-source")?.querySelector(".review-preview");
        if (target) {
          (el("review-source").querySelector(".preview-edit") || target).scrollIntoView({behavior: "smooth", block: "start"});
          jumpHighlight(target);
        }
      });
    });
  }

  function renderEmptyState(sourceElement, value) {
    const box = node("div", "", "review-empty-state");
    const icon = svg(
      value.git
        ? ["M20 6 9 17l-5-5"]
        : ["M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z", "M14 3v5h5", "M9 14h6"],
      "review-empty-icon",
    );
    box.append(icon);
    if (isCodeMode()) {
      if (value.git) {
        const title = value.is_git === false ? "当前目录不是 Git 仓库" : "Git 工作区干净";
        const desc = value.notice || "当前没有未提交的源码变更。";
        box.append(node("h3", title), node("p", desc));
        const actions = node("div", "", "review-empty-actions");
        actions.append(button("刷新检查", () => loadGit(), "review-empty-btn"));
        if (lastRunCount > 0) {
          actions.append(button(`查看本轮变更 (${lastRunCount})`, () => switchSource("run"), "review-empty-btn review-empty-btn-primary"));
        }
        box.append(actions);
      } else {
        box.append(
          node("h3", "本轮请求暂无代码变更"),
          node("p", "编程助手修改源码后，变更会自动以文件折叠卡片展示在这里，支持逐块接受、撤销与行内审视意见。"),
        );
        const actions = node("div", "", "review-empty-actions");
        const gitLabel = lastGitCount > 0 ? `查看 Git 工作区 (${lastGitCount})` : "查看 Git 工作区";
        actions.append(button(gitLabel, () => switchSource("git"), "review-empty-btn review-empty-btn-primary"));
        box.append(actions);
      }
    } else {
      box.append(
        node("h3", "暂无文稿变更"),
        node("p", "写作助手完成一次文件修改后，回到这里查看实际差异，或在左侧选择项目文件预览。"),
      );
    }
    sourceElement.replaceChildren(box);
  }

  function updateToggleAllButton(changes) {
    const btn = el("review-toggle-all");
    if (!btn) return;
    const show = isCodeMode() && changes.length > 0;
    btn.hidden = !show;
    if (!show) return;
    const allCollapsed = changes.every(c => collapsedFiles.has(c.path));
    btn.title = allCollapsed ? "全部展开文件" : "全部折叠文件";
    btn.setAttribute("aria-label", btn.title);
    btn.dataset.collapsed = String(allCollapsed);
  }

  function updateFooterBar(value, changes) {
    const footer = el("review-footer-bar");
    const progress = el("review-footer-progress");
    const submitBtn = el("review-submit-comments");
    const acceptAll = el("review-accept-all");
    const rejectAll = el("review-reject-all");
    if (!footer) return;

    const comments = getComments();
    const hasChanges = Boolean(value.run?.changes?.length);
    const pendingFiles = (value.run?.changes || []).filter(isPending).length;
    const totalFiles = (value.run?.changes || []).length;

    const shouldShow = hasChanges || comments.length > 0;
    footer.hidden = !shouldShow;
    if (!shouldShow) {
      if (submitBtn) submitBtn.hidden = true;
      return;
    }

    if (progress) {
      if (value.git) {
        progress.textContent = `${totalFiles} 个未提交文件${comments.length ? ` · ${comments.length} 条意见` : ""}`;
      } else if (pendingFiles > 0) {
        progress.textContent = `${pendingFiles} / ${totalFiles} 待审视`;
      } else if (totalFiles > 0) {
        progress.textContent = `全部 ${totalFiles} 个文件已审视`;
      } else {
        progress.textContent = `${comments.length} 条待提交意见`;
      }
    }

    if (submitBtn) {
      submitBtn.hidden = !isCodeMode() || comments.length === 0;
      submitBtn.textContent = `发送 ${comments.length} 条审视意见`;
      submitBtn.disabled = Boolean(value.busy || chat?.current_busy || chat?.project_busy_by || sending.has(reviewKey));
    }

    const showBatch = !value.git && hasChanges;
    if (acceptAll) {
      acceptAll.hidden = !showBatch;
      acceptAll.disabled = Boolean(value.git || value.busy) || pendingFiles === 0;
    }
    if (rejectAll) {
      rejectAll.hidden = !showBatch;
      rejectAll.disabled = Boolean(value.git || value.busy) || !hasChanges;
    }
  }

  function updateSummaryStats(changes) {
    const badge = el("review-summary-stats");
    if (!badge) return;
    if (!changes.length) {
      badge.hidden = true;
      badge.replaceChildren();
      return;
    }
    let added = 0, deleted = 0;
    for (const c of changes) {
      const counts = diffCounts(c);
      added += counts.added;
      deleted += counts.deleted;
    }
    badge.replaceChildren(
      node("span", `${changes.length} 文件`, "review-summary-files"),
      node("span", `+${added}`, "review-stat-add"),
      node("span", `-${deleted}`, "review-stat-del"),
    );
    badge.hidden = false;
  }

  function renderSelected(value, changes) {
    const sourceElement = el("review-source");
    const toolbar = el("review-toolbar");
    const allChanges = value.run?.changes || [];
    const activeChange = changes.find(entry => entry.path === selectedPath)
      || (!selectedPath ? changes[0] : allChanges.find(entry => entry.path === selectedPath));

    if (!activeChange && selectedPath && !value.git && !changes.length) {
      // User clicked an unchanged project file to preview.
      el("review-title").textContent = selectedPath;
      el("review-location").textContent = "项目文件预览加载中…";
      el("review-file-stats").textContent = "";
      if (toolbar) toolbar.hidden = false;
      previewFile(selectedPath);
      return;
    }

    if (!changes.length) {
      el("review-title").textContent = "变更审视";
      el("review-location").textContent = "";
      el("review-file-stats").textContent = "";
      el("review-formats").hidden = true;
      el("review-accept-file").disabled = true;
      el("review-reject-file").disabled = true;
      el("review-prev").disabled = true;
      el("review-next").disabled = true;
      el("review-hunk-position").textContent = "0 / 0";
      if (toolbar) toolbar.hidden = isCodeMode() && presentation === "docked";
      renderEmptyState(sourceElement, value);
      return;
    }

    if (toolbar) toolbar.hidden = false;
    const focusChange = activeChange || changes[0];
    selectedPath = focusChange.path;
    el("review-title").textContent = focusChange.path;
    el("review-location").textContent = value.git
      ? `${kindLabel[focusChange.kind] || focusChange.kind} · Git 工作区${value.branch ? ` · ${value.branch}` : ""}`
      : `${kindLabel[focusChange.kind] || focusChange.kind} · ${fileStatus(focusChange)}`;
    el("review-file-stats").textContent = stats(focusChange);
    el("review-accept-file").disabled = Boolean(value.git || value.busy) || !isPending(focusChange);
    el("review-reject-file").disabled = Boolean(value.git || value.busy);
    el("review-accept-file").hidden = Boolean(value.git || isCodeMode());
    el("review-reject-file").hidden = Boolean(value.git || isCodeMode());
    renderFormats(focusChange);

    sourceElement.replaceChildren();

    if (isCodeMode()) {
      // Auto-collapse overflow files on first load when there are many files.
      if (changes.length > 2 && collapsedFiles.size === 0) {
        changes.forEach((item, idx) => {
          if (idx >= 2 && item.path !== selectedPath) collapsedFiles.add(item.path);
        });
      }
      const stream = node("div", "", "review-file-stream");
      for (const item of changes) {
        stream.append(renderFileCard(item, value));
      }
      sourceElement.append(stream);
      const totalHunks = sourceElement.querySelectorAll(".review-hunk").length;
      selectedHunk = totalHunks ? Math.min(selectedHunk, totalHunks - 1) : 0;
      el("review-hunk-position").textContent = totalHunks ? `${selectedHunk + 1} / ${totalHunks}` : "0 / 0";
      el("review-prev").disabled = totalHunks < 2;
      el("review-next").disabled = totalHunks < 2;
    } else {
      const hunks = focusChange.hunks || [];
      if (!hunks.length) sourceElement.append(node("p", "检测到文件变化，但没有可展开的文字差异。", "review-empty"));
      const windows = computeHunkWindows(focusChange);
      windows.forEach((winSlice, index) => {
        sourceElement.append(view === "split"
          ? renderSplitHunk(focusChange, winSlice.hunk, index, value)
          : renderUnifiedHunk(focusChange, winSlice.hunk, index, winSlice, value));
      });
      selectedHunk = hunks.length ? Math.min(selectedHunk, hunks.length - 1) : 0;
      el("review-hunk-position").textContent = hunks.length ? `${selectedHunk + 1} / ${hunks.length}` : "0 / 0";
      el("review-prev").disabled = hunks.length < 2;
      el("review-next").disabled = hunks.length < 2;
      if (hunks.length) requestAnimationFrame(() => sourceElement.querySelector(`[data-hunk-index="${selectedHunk}"]`)?.scrollIntoView({block: "nearest"}));
    }
    syncSidebarSelection();
  }

  function render(value) {
    switchReview(JSON.stringify([chat?.mode, chat?.active_project, chat?.workspace?.path,
      value.git ? "git" : "run", value.git ? value.branch : value.run?.id]));
    const signature = [
      view, chat?.current_busy, chat?.project_busy_by, sending.has(reviewKey),
      value.git, value.branch, value.notice, value.busy, value.run?.id,
      (value.run?.changes || []).map(change => [
        change.path, change.status, change.kind, change.added_lines, change.deleted_lines,
        (change.hunks || []).map(hunk => hunk.status).join(","),
      ].join(":")).join("|"),
      selectedPath, el("review-filter")?.value || "all",
      [...collapsedFiles], [...expandedGaps], [...expandedLargeFiles],
      getComments().map(comment => `${comment.id}:${comment.text}`).join("|"),
    ].join(";");
    if (signature === lastRenderSignature) return;
    lastRenderSignature = signature;
    current = value;
    window.fireflyReviewState = value;
    const noticeText = value.git
      ? (value.is_git === false ? (value.notice || "") : "")
      : (value.notice && !value.notice.startsWith("本次编程请求已完成，记录 0 个") ? value.notice : "");
    el("review-notice").textContent = noticeText;
    el("review-import").disabled = Boolean(value.busy);

    const changes = filteredChanges(value);
    renderRuns(value);
    renderFiles(value);
    updateSummaryStats(changes);
    updateToggleAllButton(changes);
    renderIssues(value, changes);
    renderSelected(value, changes);
    updateFooterBar(value, changes);
  }

  function moveHunk(delta) {
    const hunkNodes = Array.from(el("review-source")?.querySelectorAll(".review-hunk") || []);
    if (!hunkNodes.length) return;
    selectedHunk = (selectedHunk + delta + hunkNodes.length) % hunkNodes.length;
    el("review-hunk-position").textContent = `${selectedHunk + 1} / ${hunkNodes.length}`;
    const target = hunkNodes[selectedHunk];
    if (target?.dataset.path) {
      selectedPath = target.dataset.path;
      el("review-title").textContent = selectedPath;
      syncSidebarSelection();
    }
    target?.scrollIntoView({behavior: "smooth", block: "center"});
  }

  function switchSource(nextSource) {
    if (!isCodeMode()) return;
    userSelectedSource = true;
    setSourceUI(nextSource);
    selectedPath = "";
    collapsedFiles.clear();
    expandedGaps.clear();
    gitCurrent = null;
    refresh();
  }

  function submitReviewComments() {
    const list = getComments();
    const key = reviewKey;
    if (!isCodeMode() || !current || !list.length || sending.has(key) || current.busy
        || chat?.current_busy || chat?.project_busy_by || Boolean(current.git) !== (source === "git")) return;
    if (hasUnfinishedComment()) return;
    const lines = ["请根据以下审视意见修改代码：", ""];
    list.forEach((item, index) => {
      const loc = item.line ? `${item.side === "before" ? "修改前" : "修改后"}第 ${item.line} 行` : "文件整体";
      lines.push(`${index + 1}. \`${item.path}\` (${loc})`);
      if (item.snippet) lines.push(`   > ${item.snippet}`);
      lines.push(`   意见：${item.text}`);
    });
    const sent = new Map(list.map(item => [item.id, item.text]));
    sending.add(key);
    el("review-submit-comments").disabled = true;
    const done = accepted => {
      if (!sending.delete(key)) return;
      if (accepted) {
        const remaining = list.filter(item => sent.get(item.id) !== item.text);
        if (remaining.length) commentsByReview.set(key, remaining);
        else commentsByReview.delete(key);
      }
      if (key !== reviewKey || !current) return;
      if (accepted && presentation === "fullscreen") collapseToDocked();
      lastRenderSignature = "";
      render(current);
      if (!accepted) el("review-notice").textContent = chat?.notice || "审视意见未发送，已保留，请重试。";
    };
    try { window.fireflySubmitCodeFeedback(lines.join("\n"), done); }
    catch (_) { done(false); }
  }

  function openAt(runId, path) {
    pendingTarget = {runId: runId || "", path: path || ""};
    if (runId) {
      userSelectedSource = true;
      setSourceUI("run");
    } else if (source === "git") {
      setSourceUI("run");
    }
    if (path) collapsedFiles.delete(path);
    if (isCodeMode()) {
      if (presentation === "fullscreen") refresh();
      else openDocked({refreshData: true});
    } else if (presentation === "closed") {
      openFullscreen({refreshData: true});
    } else refresh();
  }

  function bind(channel) {
    api = channel;
    const workspace = el("review-workspace");
    mainParent = workspace?.parentNode;
    workspaceBody = document.querySelector(".workspace-body");
    mountWorkspace("closed");
    api.changed.connect(refresh);
    if (typeof api.gitDiffReady?.connect === "function") {
      api.gitDiffReady.connect(raw => {
        const waiters = gitReadyWaiters.splice(0);
        waiters.forEach(callback => callback(raw));
      });
    }

    el("review-open").onclick = () => {
      if (isCodeMode()) {
        if (presentation === "docked") close({resetSource: false});
        else if (presentation === "fullscreen") collapseToDocked();
        else openDocked({refreshData: true});
      } else if (presentation !== "closed") close();
      else openFullscreen({refreshData: true});
    };
    if (el("review-expand")) el("review-expand").onclick = () => expandToFullscreen();
    if (el("review-dock")) el("review-dock").onclick = () => collapseToDocked();
    if (el("review-refresh")) el("review-refresh").onclick = () => {
      if (source === "git" && isCodeMode()) loadGit(true);
      else refresh();
    };
    if (el("review-toggle-all")) {
      el("review-toggle-all").onclick = () => {
        if (!current) return;
        const changes = filteredChanges(current);
        const allCollapsed = changes.every(c => collapsedFiles.has(c.path));
        if (allCollapsed) collapsedFiles.clear();
        else changes.forEach(c => collapsedFiles.add(c.path));
        render(current);
      };
    }
    if (el("review-files-toggle")) {
      el("review-files-toggle").onclick = () => {
        const workspace = el("review-workspace");
        const collapsed = workspace?.classList.toggle("review-files-collapsed");
        el("review-files-toggle").setAttribute("aria-expanded", String(!collapsed));
      };
    }
    if (el("review-context-clear")) {
      el("review-context-clear").onclick = () => switchSource(source === "git" ? "run" : "git");
    }
    if (el("review-submit-comments")) el("review-submit-comments").onclick = submitReviewComments;
    el("review-back").onclick = () => { close(); el("review-open").focus(); };
    el("review-import").onclick = () => api.importFiles();
    el("review-folder").onclick = () => api.openFolder();
    el("review-filter").onchange = () => current && render(current);
    el("review-run-select").onchange = event => {
      userSelectedSource = true;
      api.selectRun(event.target.value);
      selectedPath = "";
      collapsedFiles.clear();
      expandedGaps.clear();
    };
    el("review-accept-all").onclick = () => api.acceptAll();
    el("review-reject-all").onclick = () => api.rejectAll();
    el("review-accept-file").onclick = () => selectedPath && api.acceptFile(selectedPath);
    el("review-reject-file").onclick = () => selectedPath && api.rejectFile(selectedPath);
    el("review-prev").onclick = () => moveHunk(-1);
    el("review-next").onclick = () => moveHunk(1);
    document.querySelectorAll("[data-review-source]").forEach(btn => btn.onclick = () => {
      switchSource(btn.dataset.reviewSource === "git" ? "git" : "run");
    });
    el("review-unified").onclick = () => {
      view = "unified";
      el("review-unified").setAttribute("aria-pressed", "true");
      el("review-split").setAttribute("aria-pressed", "false");
      current && render(current);
    };
    el("review-split").onclick = () => {
      view = "split";
      el("review-unified").setAttribute("aria-pressed", "false");
      el("review-split").setAttribute("aria-pressed", "true");
      current && render(current);
    };
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && isCodeMode() && presentation === "fullscreen") {
        if (document.querySelector("dialog[open], .ff-select.is-open")) return;
        event.preventDefault();
        collapseToDocked();
      }
    });
  }

  return {
    bind, close, closeDocked, collapseToDocked, context, expandToFullscreen,
    getPresentation: () => presentation, getComments: () => getComments().slice(),
    highlightCodeLine, openAt, openDocked, openFullscreen, refresh, submitReviewComments,
  };
})();
