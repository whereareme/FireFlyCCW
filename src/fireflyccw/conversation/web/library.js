"use strict";

window.FireflyLibrary = (() => {
  const $ = id => document.getElementById(id);
  const panel = $("writing-library-panel"), inspector = $("library-inspector");
  const addDialog = $("library-add-dialog"), connectDialog = $("library-connect-dialog");
  const metricsDialog = $("library-metrics-dialog");
  const endnoteDialog = $("library-endnote-sync-dialog");
  const collectionDialog = $("library-collection-dialog");
  const aiDialog = $("library-ai-dialog"), aiForm = $("library-ai-form");
  const editor = $("library-edit-form"), manual = $("library-manual"), search = $("writing-library-search");
  const views = {
    all: "我的文库", unread: "未读文献", read: "已读文献", recent: "最近阅读", unfiled: "未分类条目", trash: "回收站",
  };
  const kinds = {
    zotero_local: "Zotero 本地文库", zotero_local_api: "Zotero 7 本地 API", zotero_web: "Zotero Web API",
    endnote_local: "EndNote 文库", endnote_xml: "EndNote XML",
  };
  const itemTypeLabels = {
    journalArticle: "期刊论文", manuscript: "审稿中", preprint: "预印本",
    conferencePaper: "会议论文", thesis: "学位论文", book: "图书",
    bookSection: "图书章节", report: "报告", webpage: "网页",
  };
  const paths = {
    all: "M4 4v16m5-16v16m5-16 5 16M3 8h7",
    unread: "M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9Z",
    read: "M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9ZM8 12l3 3 5-6",
    recent: "M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9ZM12 7v5l3 2",
    unfiled: "M4 5h16l2 14H2L4 5ZM3 13h5l2 3h4l2-3h5",
    trash: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
    restore: "M4 10h10a6 6 0 0 1 0 12H9M4 10l6-6m-6 6 6 6",
    folder: "M2 5h8l2 2h10v12H2z",
    file: "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h4",
    clip: "m20 11-8 8a6 6 0 0 1-9-8l8-8a4 4 0 0 1 6 6l-8 8a2 2 0 0 1-3-3l8-8",
    open: "M13 4h7v7m0-7-10 10m0-9H4v15h15v-6",
    save: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
    copy: "M9 9h12v12H9zM5 15H3V3h12v2",
    plus: "M5 12h14M12 5v14",
    zoom: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6M7 10h6m-3-3v6",
    book: "M4 5.5A2.5 2.5 0 0 1 6.5 3H12v17H6.5A2.5 2.5 0 0 0 4 22V5.5Zm16 0A2.5 2.5 0 0 0 17.5 3H12v17h5.5a2.5 2.5 0 0 1 2.5 2V5.5Z",
  };
  const pageSize = 200, unfolded = new Set(), collapsed = new Set(), drafts = new Map();
  let library, project, available = false, open = false, wide = false;
  let snapshot = {items: [], sources: [], collections: [], counts: {}};
  let filter = {view: "all", collection_id: "", source_id: "", query: "", limit: pageSize};
  let selected = "", request = 0, detection = 0, timer, noticeTimer, targetCollection = "";
  let staleChecking = false, lastFocusCheck = -Infinity;
  let editingFolder = "", parentFolder = "";
  const checkedPapers = new Set(), translating = new Set(), pendingReads = new Set();
  let aiConfig, configRequest = 0, batchId = "", reader = null;
  let endnoteQueue = {pending: [], counts: {add: 0, move: 0, trash: 0, total: 0}, endnote_available: false};

  function el(tag, text = "", cls = "") {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    node.textContent = text;
    return node;
  }
  // The library store converts supported sub/sup pairs to Unicode before export.
  const scientificRuns = /<(sub|sup|i|em)>([^<>]*)<\/\1>|([₀-₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ]+)|[⁰¹²³⁴-⁹⁺⁻⁼⁽⁾ⁱⁿ]+(?:[,–-][⁰¹²³⁴-⁹⁺⁻⁼⁽⁾ⁱⁿ]+)*/gi;
  function appendScientificText(container, text) {
    const value = String(text ?? "");
    const clean = part => part.replace(/<\/?(?:sub|sup|i|em)\s*\/?>|<\/?(?:sub|sup|i|em)\s*$/gi, "");
    let offset = 0;
    for (const match of value.matchAll(scientificRuns)) {
      container.append(document.createTextNode(clean(value.slice(offset, match.index))));
      const tag = match[1]?.toLowerCase() ?? (match[3] ? "sub" : "sup");
      const node = document.createElement(tag === "i" ? "em" : tag);
      node.textContent = match[2] ?? match[0].normalize("NFKC");
      container.append(node);
      offset = match.index + match[0].length;
    }
    container.append(document.createTextNode(clean(value.slice(offset))));
    return container;
  }
  function paperTitle(text, cls = "lib-clip") {
    const node = appendScientificText(el("span", "", cls), text);
    node.title = node.textContent;
    return node;
  }
  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    path.setAttribute("d", paths[name]);
    svg.append(path);
    return svg;
  }
  function clip(text) {
    const span = el("span", text, "lib-clip");
    span.title = text;
    return span;
  }
  function notice(message = "", error = false) {
    const dialog = [addDialog, connectDialog, aiDialog, endnoteDialog, collectionDialog].find(dialog => dialog?.open);
    const target = dialog ? dialog.querySelector(".lib-status") : $(reader ? "library-pdf-status" : "writing-library-status");
    clearTimeout(noticeTimer);
    target.textContent = message;
    target.classList.toggle("lib-error", error);
    if (message && !error) noticeTimer = setTimeout(() => { target.textContent = ""; }, 4500);
  }
  function bind(control, action) {
    const form = control.tagName === "FORM";
    control.addEventListener(form ? "submit" : "click", async event => {
      event.preventDefault();
      const trigger = form ? control.querySelector('[type="submit"]') : control;
      if (trigger.disabled) return;
      trigger.disabled = true;
      try { await action(); }
      catch (error) { notice(error.message || "文献操作失败。", true); }
      finally { trigger.disabled = false; }
    });
  }
  function button(text, action, cls = "", symbol = "", title = text) {
    const btn = el("button", text, cls);
    btn.type = "button";
    btn.title = title;
    btn.setAttribute("aria-label", title);
    if (symbol) btn.prepend(icon(symbol));
    bind(btn, action);
    return btn;
  }
  const confirm = (title, message, confirmText) =>
    window.fireflyUI.confirm({title, message, confirmText, danger: true});

  function call(method, ...args) {
    return new Promise((resolve, reject) => {
      if (typeof library?.[method] !== "function") {
        reject(new Error("文献库桥接不可用，请重新打开窗口。"));
        return;
      }
      library[method](...args, raw => {
        let result;
        try { result = JSON.parse(raw); }
        catch { reject(new Error("无法读取文献库返回的数据。")); return; }
        if (result?.ok || result?.cancelled) resolve(result);
        else reject(new Error(result?.error || "文献操作失败。"));
      });
    });
  }

  const pdfRequests = new Map();
  let asyncPdfPages = false, pdfRequestId = 0;
  function receivePdfPage(raw) {
    let result;
    try { result = typeof raw === "string" ? JSON.parse(raw) : raw; }
    catch { return; }
    pdfRequests.get(result?.request_id)?.(result);
  }
  async function requestPdfPage(id, number, includeImage, purpose = "pdf") {
    if (!asyncPdfPages) return call("getPdfPage", id, number, includeImage);
    const key = `${purpose}-${Date.now()}-${++pdfRequestId}`;
    // Register before invoking the slot: even a queued result can beat its acknowledgement.
    const ready = new Promise(resolve => pdfRequests.set(key, resolve));
    try {
      const ack = await call("requestPdfPage", key, id, number, includeImage);
      const result = ack.queued ? await ready : ack;
      if (result.cancelled) return null;
      if (!result.ok || !result.page) throw new Error(result.error || "无法读取 PDF 页面。");
      return result.page;
    } finally {
      pdfRequests.delete(key);
    }
  }

  // A cached result can arrive over QWebChannel before the slot's acknowledgement.
  const tasks = new Map(), earlyEvents = new Map();
  let starting = 0;
  function receiveAi(event) {
    const task = tasks.get(event.task_id);
    if (!task) {
      if (starting && event.task_id) {
        if (!earlyEvents.has(event.task_id)) earlyEvents.set(event.task_id, []);
        earlyEvents.get(event.task_id).push(event);
      }
      return;
    }
    if (event.status === "progress" || event.status === "delta" || event.status === "partial") {
      task.progress?.(event);
      return;
    }
    tasks.delete(event.task_id);
    if (event.status === "error") task.reject(new Error(event.error || "AI 任务失败。"));
    else if (event.status === "cancelled" && !["batch_translate", "batch_translate_pdf"].includes(event.kind)) task.reject(new Error("任务已取消。"));
    else task.resolve(event);
  }
  async function runAi(method, args, progress) {
    if (!library?.aiProgress?.connect) throw new Error("文献 AI 服务尚未就绪。");
    ++starting;
    try {
      const response = await call(method, ...args);
      if (method === "readResearchDraft" && response.cancelled) return response;
      if (method === "translatePdfGlossary" && response.terms) return response;
      const id = response.task_id;
      if (method.startsWith("askLibraryPapers") && !id && (response.qa || response.answer)) return response;
      if (!id) throw new Error("未收到 AI 任务编号。");
      return new Promise((resolve, reject) => {
        tasks.set(id, {resolve, reject, progress});
        progress?.(response);
        for (const event of earlyEvents.get(id) || []) receiveAi(event);
        earlyEvents.delete(id);
      });
    } finally {
      starting -= 1;
      if (!starting) earlyEvents.clear();
    }
  }

  function schedule(delay = 60) {
    ++request;
    clearTimeout(timer);
    timer = setTimeout(refresh, delay);
  }
  async function checkStaleSources({quiet = true, force = false} = {}) {
    if (typeof library?.syncStaleSources !== "function" || staleChecking) return false;
    staleChecking = true;
    try {
      const {changed, summary, errors} = await call("syncStaleSources", Boolean(force));
      if (changed) {
        // Coalesce the bridge's changed signal and the refresh button's immediate reload.
        schedule(0);
        notice(`已自动同步 EndNote/Zotero 最新变更（+${summary?.added ?? 0} / 更新 ${summary?.updated ?? 0}）`);
      }
      if (!quiet && errors?.length) {
        const first = errors[0];
        notice(first.error || first.message || String(first), true);
      }
      return Boolean(changed);
    } catch (error) {
      if (!quiet) notice(error.message, true);
      return false;
    } finally {
      staleChecking = false;
    }
  }
  function checkOnFocus() {
    const now = performance.now();
    if (panel.hidden || document.visibilityState !== "visible" || now - lastFocusCheck < 3000) return;
    lastFocusCheck = now;
    checkStaleSources({quiet: true});
  }
  async function refresh(append = false) {
    clearTimeout(timer);
    if (!available) return;
    const current = ++request;
    try {
      const sameQuery = Object.keys(filter).every(key => key === "limit" || filter[key] === snapshot.filter?.[key]);
      const offset = append === true && sameQuery ? snapshot.items.length : 0;
      const params = offset ? {...filter, offset, limit: pageSize} : open ? filter : {...filter, limit: 1};
      const response = await call("libraryState", JSON.stringify(params));
      if (current !== request || (response.project_id && response.project_id !== project)) return;
      const data = response.state ?? response;
      const badge = $("writing-library-badge");
      badge.hidden = !data.counts.all;
      badge.textContent = badge.hidden ? "" : String(data.counts.all);
      badge.title = `我的文库 · ${data.counts.all} 篇`;
      if (!open) return;
      if (data.translation_save_failures) {
        notice(`有 ${data.translation_save_failures} 份译文附件未写入，已保留翻译进度。请检查文件占用和目录权限后刷新。`, true);
      }
      if (offset) {
        const known = new Set(snapshot.items.map(item => item.id));
        if (!data.items.length || data.items.some(item => known.has(item.id))) return refresh();
        data.items = snapshot.items.concat(data.items);
        filter.limit = offset + pageSize;
      }
      snapshot = data;
      const visible = new Map(data.items.map(item => [item.id, item]));
      for (const tab of readerTabs.values()) {
        const item = visible.get(tab.item?.id);
        if (!item) continue;
        tab.item = item;
        if (tab.info) tab.info.siblings = item.attachments;
      }
      if (reader) {
        renderReadControl($("library-pdf-read-toggle"), reader.item);
        drawAttachments();
      }
      for (const id of checkedPapers) if (!visible.has(id) || visible.get(id).trashed) checkedPapers.delete(id);
      if ((filter.source_id && !data.sources.some(s => s.id === filter.source_id)) ||
          (filter.collection_id && !data.collections.some(c => c.id === filter.collection_id))) {
        navigate("all");
        return;
      }
      if (!currentItem()) selected = data.items[0]?.id || "";
      $("writing-library-sync").disabled = !data.sources.length;
      renderTree();
      renderTable(offset);
      renderInspector();
      if (connectDialog.open) renderConnected();
      if (endnoteDialog?.open) loadEndnoteQueue(endnoteDialog.dataset.sourceId || "");
    } catch (error) {
      if (current === request) notice(error.message, true);
    }
  }
  function navigate(view, collection_id = "", source_id = "") {
    closePdf();
    checkedPapers.clear();
    filter = {...filter, view, collection_id, source_id, limit: pageSize};
    if (view === "read" || view === "unread") filter.read_status = "";
    syncListFilters();
    selected = "";
    $("library-scroll").scrollTop = 0;
    if (!wide) showInspector(false);
    notice();
    refresh();
  }
  function showInspector(visible) {
    inspector.hidden = !visible;
    $("library-detail-toggle").setAttribute("aria-expanded", String(visible));
  }
  function layout() {
    if (!open) return;
    const next = panel.clientWidth >= 930;
    if (wide === next) return;
    wide = next;
    panel.classList.toggle("lib-columns", wide);
    showInspector(wide);
  }
  async function autoEnrichIncomplete() {
    if (typeof library?.enrichIncompleteItems !== "function") return;
    try { await call("enrichIncompleteItems"); } catch {}
  }
  function setLibraryOpen(next) {
    if (open === Boolean(next && available)) return;
    open = Boolean(next && available);
    if (!open) closePdf();
    document.body.classList.toggle("library-workspace-open", open);
    $("library-sidebar-pane").hidden = panel.hidden = !open;
    $("writing-projects-tab").setAttribute("aria-pressed", String(!open));
    const toggle = $("writing-library-toggle");
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-pressed", String(open));
    if (open) {
      if (document.body.classList.contains("reviewing")) window.reviewUI?.close?.();
      window.FireflyWritingPane?.close();
      layout();
      refreshConfig();
      loadMetricsStatus();
      refresh();
      checkStaleSources({quiet: true});
      autoEnrichIncomplete();
      restoreTabs({autoOpen: true});
    } else {
      for (const dialog of [addDialog, connectDialog, aiDialog, metricsDialog, endnoteDialog, collectionDialog]) {
        if (dialog.open) dialog.close();
      }
    }
    window.FireflyWritingPane?.sync();
  }
  function context(state) {
    const next = state?.mode === "writing" && state?.writing_track !== "novel";
    const changed = available !== next || state?.active_project !== project;
    available = next;
    project = state?.active_project;
    window.FireflyResearch.context(available ? project : "", changed);
    $("writing-sidebar-switch").hidden = $("writing-library-toggle").hidden = !available;
    if (!changed) return;
    ++request;
    checkedPapers.clear();
    closePdf();
    tabsHydrated = false;
    tabsRestorePromise = null;
    for (const tab of readerTabs.values()) destroyDocument(tab);
    readerTabs.clear();
    readingHistory.clear();
    qaWebHistory.clear();
    drawTabs();
    if (aiDialog.open) aiDialog.close();
    if (open && available) {
      refreshConfig();
      checkStaleSources({quiet: true});
      restoreTabs({autoOpen: true});
    }
    if (!available) setLibraryOpen(false);
    else refresh();
  }

  function treeButton(label, count, symbol, active, action) {
    const btn = button("", action, "lib-tree-entry", symbol, label);
    btn.append(clip(label), el("span", count ?? 0, "lib-count"));
    btn.setAttribute("aria-current", String(active));
    return btn;
  }
  function toggleBranch(row, children, id) {
    children.hidden = collapsed.has(id);
    const toggle = button(children.hidden ? "▸" : "▾", () => {
      children.hidden = !children.hidden;
      if (children.hidden) collapsed.add(id);
      else collapsed.delete(id);
      toggle.textContent = children.hidden ? "▸" : "▾";
      toggle.setAttribute("aria-expanded", String(!children.hidden));
    }, "lib-arrow", "", "展开或收起分类");
    toggle.setAttribute("aria-expanded", String(!children.hidden));
    row.prepend(toggle);
  }
  function folders(sourceId) {
    const list = snapshot.collections.filter(c => (c.source_id || "") === sourceId);
    const ids = new Set(list.map(c => c.id)), groups = new Map(), seen = new Set();
    for (const c of list) {
      const parent = ids.has(c.parent_id) ? c.parent_id : "";
      if (!groups.has(parent)) groups.set(parent, []);
      groups.get(parent).push(c);
    }
    function branch(parent) {
      const group = el("div", "", "lib-group");
      for (const c of groups.get(parent) || []) {
        if (seen.has(c.id)) continue;
        seen.add(c.id);
        const active = filter.collection_id === c.id;
        const row = el("div", "", "lib-row lib-branch");
        row.append(treeButton(c.name, c.item_count, "folder", active, () => navigate("all", c.id)));
        group.append(row);
        if (!sourceId && active) {
          const actions = el("div", "", "lib-row lib-folder-actions");
          actions.append(button("+ 子分类", () => folderForm(null, c)), button("重命名", () => folderForm(c)),
            button("删除", async () => {
              if (!await confirm("删除分类", `删除“${c.name}”？文献将保留在文库中。`, "删除")) return;
              await call("deleteCollection", c.id);
              navigate("all");
            }, "lib-danger"));
          group.append(actions);
        }
        if (groups.has(c.id)) {
          const children = branch(c.id);
          toggleBranch(row, children, c.id);
          group.append(children);
        }
      }
      return group;
    }
    return branch("");
  }
  function folderForm(existing, parent) {
    const form = $("library-folder-form");
    editingFolder = existing?.id || "";
    parentFolder = parent?.id || "";
    $("library-folder-label").textContent = existing ? "重命名分类" : parent ? `在“${parent.name}”中新建` : "新建分类";
    form.hidden = false;
    form.elements.folder.value = existing?.name || "";
    form.elements.folder.select();
    form.elements.folder.focus();
  }
  async function saveFolder() {
    const form = $("library-folder-form"), name = form.elements.folder.value.trim();
    if (!name) throw new Error("请输入分类名称。");
    const {collection} = editingFolder ? await call("renameCollection", editingFolder, name)
      : await call("createCollection", name, parentFolder);
    collapsed.delete(parentFolder);
    form.hidden = true;
    navigate("all", collection.id);
  }
  function sourceStatus(source) {
    if (source.last_sync_error || source.last_sync_status === "error") return "同步失败";
    if (source.enabled === false) return "已暂停";
    return source.last_synced_at ? "已同步" : "待同步";
  }
  function endnoteSources() {
    return snapshot.sources.filter(source => source.source_type === "endnote_local");
  }
  function hasEndnoteSource() {
    return endnoteSources().length > 0;
  }
  function endnoteSource(sourceId = "") {
    return endnoteSources().find(source => !sourceId || source.id === sourceId) || null;
  }
  function pendingCount(source) {
    if (source?.source_type !== "endnote_local") return 0;
    const own = source.pending_outbox_count;
    const count = Number(own);
    return own !== null && own !== undefined && Number.isFinite(count)
      ? count : Number(snapshot.counts.endnote_pending || 0);
  }
  function showEndnoteSync(sourceId = "") {
    if (!endnoteDialog) return;
    endnoteDialog.dataset.sourceId = sourceId;
    endnoteDialog.showModal();
    loadEndnoteQueue(sourceId);
  }
  function renderTree() {
    const smart = $("library-views"), sources = $("library-sources");
    smart.replaceChildren();
    for (const [view, label] of Object.entries(views)) {
      const active = filter.view === view && !filter.collection_id && !filter.source_id;
      const entry = treeButton(label, snapshot.counts[view], view, active, () => navigate(view));
      entry.dataset.view = view;
      smart.append(entry);
      if (active && view === "trash" && snapshot.counts.trash) {
        smart.append(button("清空回收站", async () => {
          if (!await confirm("清空回收站", "将永久删除回收站内的全部文献及其托管附件。", "清空")) return;
          const result = await call("emptyTrash");
          notice(`已删除 ${result.deleted_count} 篇文献。`);
          refresh();
        }, "lib-danger"));
      }
    }
    $("library-folders").replaceChildren(folders(""));
    sources.replaceChildren();
    if (!snapshot.sources.length) sources.append(button("连接文献管理器", showConnect));
    const shortKinds = {
      zotero_local: "Zotero", zotero_local_api: "Zotero API", zotero_web: "Zotero Web",
      endnote_local: "EndNote", endnote_xml: "EndNote XML",
    };
    for (const source of snapshot.sources) {
      const block = el("div", "", "lib-source-block");
      const row = el("div", "", "lib-row lib-branch lib-source-head");
      const meta = el("div", "", "lib-row lib-source-meta");
      const group = folders(source.id);
      group.classList.add("lib-source-tree");
      row.append(treeButton(source.name, source.item_count, "all", filter.source_id === source.id && !filter.collection_id,
        () => navigate("all", "", source.id)));
      if (group.childElementCount) toggleBranch(row, group, `source:${source.id}`);
      const kindText = shortKinds[source.source_type] || kinds[source.source_type] || source.source_type;
      const statusText = sourceStatus(source);
      const statusClass = source.last_sync_error || source.last_sync_status === "error"
        ? "lib-source-status is-error"
        : source.last_synced_at && source.enabled !== false
          ? "lib-source-status is-ok"
          : "lib-source-status";
      const status = el("span", statusText, statusClass);
      status.title = source.last_sync_error || source.last_synced_at || "";
      meta.append(status);
      if (kindText && !String(source.name || "").toLowerCase().includes(kindText.split(" ")[0].toLowerCase())) {
        const badge = el("span", kindText, "lib-type lib-clip");
        badge.title = kinds[source.source_type] || kindText;
        meta.append(badge);
      }
      meta.append(button("↻ 同步", () => syncSource(source.id), "lib-source-sync"));
      if (source.source_type === "endnote_local") {
        const pending = pendingCount(source);
        const queueButton = button(pending ? `待同步到 EndNote (${pending})` : "EndNote 同步队列",
          () => showEndnoteSync(source.id), "lib-endnote-pending-btn");
        queueButton.setAttribute("aria-haspopup", "dialog");
        queueButton.setAttribute("aria-controls", "library-endnote-sync-dialog");
        meta.append(queueButton);
      }
      block.append(row, meta);
      if (group.childElementCount) block.append(group);
      sources.append(block);
    }
  }

  function modelLabel(model) {
    return model?.label || [model?.profile_name, model?.model].filter(Boolean).join(" · ");
  }
  function showModel() {
    const {settings, writing_default, fast_default} = aiConfig;
    const custom = settings.mode === "custom";
    const fast = !custom && settings.prefer_fast_model !== false && fast_default?.model?.trim();
    const current = custom ? settings : fast ? fast_default : writing_default;
    const name = current?.model?.trim() || "跟随写作";
    const btn = $("library-ai-model-btn"), pdf = $("library-pdf-model-btn");
    btn.firstElementChild.textContent = fast ? `⚡ 极速翻译: ${name}` : `翻译模型: ${custom ? name : "跟随写作"}`;
    btn.title = `${fast ? "极速翻译" : "翻译模型"}: ${modelLabel(current) || name}`;
    pdf.firstElementChild.textContent = (fast ? "⚡ " : "") + name.split("@")[0];
    pdf.title = `切换翻译模型 · ${btn.title}`;
    pdf.setAttribute("aria-label", pdf.title);
    $("library-pdf-model").textContent = $("library-pdf-model").title = btn.title;
    const qa = $("library-qa-model-btn");
    const qaName = settings.qa_mode === "custom" ? settings.qa_model : "跟随写作";
    qa.firstElementChild.textContent = `解答: ${qaName}`;
    qa.title = `切换解答模型 · ${qaName}`;
    const figureModel = $("library-figure-model-btn");
    figureModel.firstElementChild.textContent = `解答: ${settings.qa_mode === "custom" ? qaName : writing_default?.model || qaName}`;
    figureModel.title = `切换解答模型 · ${figureModel.textContent}`;
    $("library-qa-web-toggle").setAttribute("aria-pressed", String(settings.qa_web_search !== false));
    if (reader) pdfControls();
  }
  async function refreshConfig() {
    if (!library?.getAiConfig) return;
    const request = ++configRequest;
    try {
      const config = await call("getAiConfig");
      if (request !== configRequest) return;
      aiConfig = config;
      showModel();
      return config;
    } catch (error) {
      if (request === configRequest) notice(error.message, true);
    }
  }
  function modelMode() {
    const custom = aiForm.elements.mode.value === "custom";
    $("library-model-choice").hidden = !custom;
    $("library-qa-model-choice").hidden = aiForm.elements.qa_mode.value !== "custom";
    $("library-writing-model").hidden = custom;
    const prefer = aiForm.elements.prefer_fast_model, fast = aiConfig.fast_default;
    prefer.disabled = custom;
    const match = fast?.model?.trim() ? modelLabel(fast) : "";
    $("library-fast-model-hint").textContent = custom ? "仅在跟随写作时生效，当前使用自定义模型。" :
      !match ? "同档案暂无可用的极速模型，翻译将使用写作模型。" :
      `当前自动匹配：${match}` + (prefer.checked ? "（仅用于翻译）" : "（已关闭，翻译将使用写作模型）");
  }
  async function openAi(batch) {
    if (!library?.getAiConfig) throw new Error("文献 AI 服务尚未就绪。");
    const config = await refreshConfig();
    if (!config || !open || aiDialog.open) return;
    const {settings, writing_default, models} = config, fields = aiForm.elements;
    $("library-ai-title").textContent = batch ? "批量 AI 翻译" : "文献模型设置";
    $("library-batch-settings").hidden = $("library-batch-hint").hidden = !batch;
    aiForm.querySelector('[type="submit"]').textContent = batch ? "保存并开始翻译" : "保存设置";
    fields.scope.options[0].disabled = !checkedPapers.size;
    fields.scope.options[0].textContent = `已勾选文献（${checkedPapers.size} 篇）`;
    fields.scope.value = checkedPapers.size ? "checked" : "list";
    fields.abstract.checked = fields.overwrite.checked = false;
    fields.zotero.checked = settings.overwrite_zotero_zh;
    fields.translate_figure_labels.checked = Boolean(settings.translate_figure_labels);
    fields.prefer_fast_model.checked = settings.prefer_fast_model !== false;
    fields.mode.value = settings.mode;
    fields.qa_mode.value = settings.qa_mode || "inherit_writing";
    fields.qa_web_search.checked = settings.qa_web_search !== false;
    $("library-writing-model").textContent = `当前写作模型：${modelLabel(writing_default) || "尚未配置"}`;
    for (const prefix of ["", "qa_"]) {
      const select = fields[prefix + "model"];
      select.replaceChildren(...models.map((model, index) => new Option(modelLabel(model), String(index))));
      if (!models.length) select.append(el("option", "请先在设置中配置 API 模型"));
      const index = models.findIndex(m => m.profile_id === settings[prefix + "profile_id"] && m.model === settings[prefix + "model"]);
      select.selectedIndex = Math.max(0, index);
    }
    modelMode();
    aiDialog.showModal();
    notice();
  }
  async function saveAi() {
    const fields = aiForm.elements, mode = fields.mode.value;
    const model = aiConfig.models[fields.model.selectedIndex];
    const qaMode = fields.qa_mode.value, qaModel = aiConfig.models[fields.qa_model.selectedIndex];
    if (mode === "custom" && !model) throw new Error("请先配置 API 模型。");
    if (qaMode === "custom" && !qaModel) throw new Error("请先配置解答模型。");
    const batch = !$("library-batch-settings").hidden, ids = [...checkedPapers];
    const useChecked = fields.scope.value === "checked";
    if (batch && useChecked && !ids.length) throw new Error("请先勾选文献。");
    const prevTranslateFigures = Boolean(aiConfig.settings?.translate_figure_labels);
    const config = {
      mode, profile_id: mode === "custom" ? model.profile_id : "", model: mode === "custom" ? model.model : "",
      prefer_fast_model: fields.prefer_fast_model.checked,
      overwrite_zotero_zh: fields.zotero.checked,
      translate_figure_labels: fields.translate_figure_labels.checked,
      qa_mode: qaMode, qa_profile_id: qaMode === "custom" ? qaModel.profile_id : "",
      qa_model: qaMode === "custom" ? qaModel.model : "", qa_web_search: fields.qa_web_search.checked,
    };
    const options = {overwrite_existing: fields.overwrite.checked, overwrite_zotero: fields.zotero.checked,
      translate_abstract: fields.abstract.checked};
    const {settings} = await call("setAiConfig", JSON.stringify(config));
    ++configRequest;
    aiConfig.settings = settings;
    showModel();
    if (!aiDialog.open) return;
    aiDialog.close();
    if (reader && reader.engine !== "docx" && prevTranslateFigures !== Boolean(settings.translate_figure_labels)) {
      for (const [pageNo, page] of reader.pages) {
        if (!reader.busy.has(pageNo)) {
          page.translation = null;
          page.translationLayout = page.fontSizes = null;
        }
      }
      if (reader.mode !== "original") loadPage(reader.number, {forceReload: true});
    }
    if (batch) startBatch(useChecked ? ids : [], options);
    else notice("已保存文献模型设置。");
  }
  async function toggleWebSearch() {
    const config = aiConfig || await refreshConfig();
    if (!config) return;
    const previous = config.settings;
    config.settings = {...previous, qa_web_search: previous.qa_web_search === false};
    showModel();
    try {
      const {settings} = await call("setAiConfig", JSON.stringify(config.settings));
      config.settings = settings;
    } catch (error) {
      config.settings = previous;
      throw error;
    } finally { showModel(); }
  }
  function batchProgress(event) {
    batchId = event.task_id;
    const {total = 0, translated = 0, skipped = 0, failed = 0, done = translated + skipped + failed} = event;
    const finished = ["done", "cancelled", "error"].includes(event.status);
    const progress = $("library-ai-progress");
    progress.max = Math.max(1, total);
    progress.value = done;
    progress.hidden = finished;
    $("library-ai-progress-bar").hidden = false;
    $("library-ai-stop").hidden = finished || !batchId;
    $("library-ai-dismiss").hidden = !finished;
    const label = {done: "翻译完成", cancelled: "已停止", error: "翻译失败"}[event.status] || "正在翻译";
    const text = $("library-ai-progress-text");
    text.textContent = `${label} ${done} / ${total}（已翻 ${translated} · 跳过 ${skipped} · 失败 ${failed}）`;
    if (!finished && event.current_title) appendScientificText(text, ` · ${event.current_title}`);
    if (event.error) text.append(event.error);
    text.title = text.textContent;
  }
  async function startBatch(ids, options) {
    if (batchId) return notice("已有批量翻译正在进行。", true);
    batchId = "starting";
    const {view, collection_id, source_id, query} = filter;
    const params = {...options, view, collection_id, source_id, query};
    // The bridge otherwise stops at 500 results for an unpaginated list.
    if (!ids.length && snapshot.counts[view] > 500) params.limit = snapshot.counts[view];
    const buttons = [$("library-batch-translate"), $("library-selection-translate")];
    for (const btn of buttons) btn.disabled = true;
    $("library-ai-stop").disabled = false;
    $("library-ai-stop").textContent = "停止";
    let latest = {};
    try {
      const result = await runAi("batchTranslateItems", [JSON.stringify(ids), JSON.stringify(params)], event => {
        latest = event;
        batchProgress(event);
      });
      batchProgress({...latest, ...result});
    } catch (error) {
      batchProgress({...latest, status: "error", error: error.message});
    } finally {
      batchId = "";
      for (const btn of buttons) btn.disabled = false;
      refresh();
    }
  }
  async function translateItem(item, full) {
    if (!item || translating.has(item.id)) return;
    if (full && drafts.get(item.id)?.abstract !== undefined) throw new Error("请先保存原文摘要。");
    const options = {translate_title: !full, translate_abstract: full, generate_summary: full};
    translating.add(item.id);
    itemBusy(item.id);
    try {
      const result = await runAi("translateItem", [item.id, JSON.stringify(options)]);
      if (result.item) Object.assign(item, result.item);
      const status = full ? "已更新文献翻译与速览" : "已翻译标题";
      notice(`${status}${result.model_label ? ` · ${result.model_label}` : ""}`);
      refresh();
    } finally {
      translating.delete(item.id);
      itemBusy(item.id);
    }
  }
  function itemBusy(id) {
    const busy = translating.has(id);
    for (const btn of panel.querySelectorAll("[data-translate-id]")) {
      if (btn.dataset.translateId === id) {
        btn.disabled = busy;
        btn.setAttribute("aria-busy", String(busy));
      }
    }
  }
  function metrics(item) {
    const prefix = (value, pattern, label) => value ? String(value).replace(pattern, label) : "";
    return {
      if: prefix(item.impact_factor, /^(?:IF\s*)?/i, "IF "),
      jcr: prefix(item.jcr_quartile, /^(?=Q\d)/i, "SCI "),
      cas: prefix(String(item.cas_partition ?? "").trim(), /^(?!中科院|新锐)/, "中科院 "),
    };
  }
  function pills(item) {
    const group = el("div", "", "lib-pills");
    for (const [kind, text] of Object.entries(metrics(item))) {
      if (!text) continue;
      const isXr = kind === "cas" && text.startsWith("新锐");
      const pill = isXr ? "xr" : kind;
      let tier = "";
      if (kind === "if") {
        const num = parseFloat(text.replace(/^IF\s*/i, ""));
        if (Number.isFinite(num) && num >= 10) tier = " is-high";
      } else if (kind === "jcr" && /\bQ1\b/i.test(text)) {
        tier = " is-top";
      } else if (kind === "cas" && !isXr && (text.includes("1区") || /\bTop\b/i.test(text))) {
        tier = " is-top";
      }
      group.append(el("span", text, `lib-pill-${pill}${tier}`));
    }
    return group;
  }
  function statusBadge(item) {
    if (item.item_type === "manuscript") {
      const badge = el("span", "审稿中", "lib-status-badge is-manuscript");
      badge.title = item.extra || "审稿中稿件（Manuscript Draft）";
      return badge;
    }
    if (item.item_type === "preprint") {
      const badge = el("span", "预印本", "lib-status-badge is-preprint");
      badge.title = item.extra || "预印本（Preprint）";
      return badge;
    }
    return null;
  }
  function primaryReadable(item) {
    const files = item.attachments || [];
    const preferred = item.primary_attachment_id && files.find(f => f.id === item.primary_attachment_id && isReadable(f) && f.link_mode !== "external_url");
    return preferred || files.find(f => isReadable(f) && f.link_mode !== "external_url") || null;
  }
  function translationSignal(item) {
    const files = item.attachments || [];
    const tr = files.find(f => f.translation_of);
    if (!tr) return null;
    const match = String(tr.title || "").match(/已译\s*(\d+)(?:\/(\d+))?\s*页/);
    const done = match ? Number(match[1]) : 0;
    const total = match && match[2] ? Number(match[2]) : 0;
    const label = total && done >= total ? `已全译 ${total}页` : total ? `已译 ${done}/${total}页` : done ? `已译 ${done}页` : "有译文";
    const original = files.find(f => f.id === tr.translation_of) || primaryReadable(item);
    return {label, complete: Boolean(total && done >= total), title: tr.title || label, original};
  }
  function manuscriptNumber(item) {
    const m = String(item.extra || "").match(/Manuscript\s+(?:Number|ID)\s*[:：]\s*([A-Za-z0-9_./-]+)/i);
    return m ? m[1] : "";
  }
  function rowSignals(item) {
    const strip = el("div", "", "lib-row lib-wrap lib-signals");
    const tr = translationSignal(item);
    if (tr) {
      const chip = button(tr.label, () => {
        if (tr.original) openPdf(tr.original);
        else select(item);
      }, `lib-signal-chip is-translation${tr.complete ? " is-complete" : ""}`, "", `${tr.title}（点击打开阅读）`);
      chip.addEventListener("click", event => event.stopPropagation());
      strip.append(chip);
    }
    if (item.has_reading_card) {
      const chip = button("精读笔记", () => {
        select(item);
        showTab(false, true);
      }, "lib-signal-chip is-card", "", "查看精读笔记");
      chip.addEventListener("click", event => event.stopPropagation());
      strip.append(chip);
    }
    if (item.annotation_count > 0) {
      const chip = el("span", `批注 ${item.annotation_count}`, "lib-signal-chip is-note");
      chip.title = `包含 ${item.annotation_count} 条 PDF 批注高亮`;
      strip.append(chip);
    }
    if (item.ai_summary) {
      const chip = el("span", "AI 速览", "lib-signal-chip is-summary");
      chip.title = "已生成 AI 核心速览";
      strip.append(chip);
    }
    const msNo = item.item_type === "manuscript" ? manuscriptNumber(item) : "";
    if (msNo) {
      const chip = el("span", `稿号 ${msNo}`, "lib-signal-chip is-manuscript-id");
      chip.title = item.extra || `稿号 ${msNo}`;
      strip.append(chip);
    }
    return strip.childElementCount ? strip : null;
  }
  function authorLine(roleText, name, cls = "") {
    const span = el("span", "", "lib-clip lib-author-line");
    const role = el("b", roleText, `lib-author-role${cls ? " " + cls : ""}`);
    span.append(role, " ", name);
    return span;
  }
  function authors(item) {
    const box = el("td", "", "lib-authors");
    const first = item.first_author || item.authors?.[0], corresponding = item.corresponding_author;
    box.title = (item.authors || []).join("、");
    if (first) box.append(authorLine(first === corresponding ? "一作 · 通讯 *" : "一作", first, first === corresponding ? "is-corr" : ""));
    if (corresponding && first !== corresponding) box.append(authorLine("通讯 *", corresponding, "is-corr"));
    if (!first && !corresponding) box.textContent = "—";
    for (const child of box.children) child.title = box.title || child.textContent;
    return box;
  }
  function currentItem() {
    return snapshot.items.find(item => item.id === selected);
  }
  function renderReadControl(control, item) {
    control.hidden = !item || Boolean(item.trashed);
    if (control.hidden) return;
    const read = Boolean(item.is_read);
    control.setAttribute("aria-pressed", String(read));
    control.classList.toggle("is-read", read);
    control.setAttribute("aria-label", read ? "标记为未读" : "标记为已读");
    if (control.dataset.readToggle) {
      control.title = read ? "已读（点击标为未读）" : "未读（点击标记为已读）";
      control.closest(".lib-item").classList.toggle("is-read", read);
    } else {
      control.textContent = read ? "已读 ✓" : control.id === "library-read-toggle" ? "标记为已读" : "标为已读";
      if (control.id === "library-read-toggle") control.title = read ? "点击标记为未读" : "点击标记为已读";
    }
  }
  function applyReadStates(states) {
    for (const item of snapshot.items) {
      if (states.has(item.id)) item.is_read = states.get(item.id);
    }
    for (const tab of readerTabs.values()) {
      if (tab.item && states.has(tab.item.id)) tab.item.is_read = states.get(tab.item.id);
    }
    for (const control of $("library-rows").querySelectorAll("[data-read-toggle]")) {
      const id = control.dataset.readToggle;
      if (states.has(id)) renderReadControl(control, {is_read: states.get(id)});
    }
    renderReadControl($("library-read-toggle"), currentItem());
    if (reader) renderReadControl($("library-pdf-read-toggle"), reader.item);
  }
  async function setItemsRead(items, read, batch = false) {
    const previous = new Map(items.map(item => [item.id, Boolean(item.is_read)]));
    const ids = [...previous.keys()];
    if (!ids.length || ids.some(id => pendingReads.has(id))) return;
    for (const id of ids) pendingReads.add(id);
    applyReadStates(new Map(ids.map(id => [id, read])));
    try {
      const result = await call("setItemsRead", JSON.stringify(ids), read);
      if (batch) notice(`已将 ${result.updated ?? ids.length} 篇文献标记为${read ? "已读" : "未读"}。`);
    } catch (error) {
      applyReadStates(previous);
      throw error;
    } finally {
      for (const id of ids) pendingReads.delete(id);
    }
    await refresh();
  }
  function toggleRead(item) {
    if (item && !item.trashed) return setItemsRead([item], !item.is_read);
  }
  function selection() {
    return snapshot.items.filter(item => checkedPapers.has(item.id) && !item.trashed);
  }
  function syncSelection() {
    const all = $("library-select-all"), count = checkedPapers.size;
    const eligible = snapshot.items.filter(item => !item.trashed).length;
    all.disabled = !eligible;
    all.checked = Boolean(eligible && count === eligible);
    all.indeterminate = count > 0 && !all.checked;
    $("library-selection-bar").hidden = !count;
    const allMatches = $("library-enrich-matches");
    allMatches.hidden = !all.checked || !(snapshot.total > eligible);
    allMatches.textContent = "补全全部匹配文献（" + snapshot.total + " 篇）";
    $("library-selection-count").textContent = `已选 ${count} 篇`;
    for (const check of $("library-rows").querySelectorAll(".lib-select-check")) {
      check.checked = checkedPapers.has(check.value);
    }
    if (!count) qaChecked = false;
    if (!$("library-qa-pane").hidden) renderQa();
    const push = $("library-selection-push-endnote");
    if (push) push.hidden = !count || !hasEndnoteSource();
  }
  function collectionLabel(collection) {
    const byId = new Map(snapshot.collections.map(item => [item.id, item]));
    const parts = [collection.name];
    const seen = new Set([collection.id]);
    let parent = byId.get(collection.parent_id);
    while (parent && !seen.has(parent.id)) {
      parts.unshift(parent.name);
      seen.add(parent.id);
      parent = byId.get(parent.parent_id);
    }
    const source = snapshot.sources.find(item => item.id === collection.source_id);
    if (source) parts.unshift(source.name);
    return parts.join(" / ");
  }
  function renderCollectionChoices() {
    const box = $("library-collection-choices");
    box.replaceChildren();
    const selectedItems = selection();
    const common = selectedItems.length
      ? new Set(selectedItems[0].collection_ids || [])
      : new Set();
    for (const item of selectedItems.slice(1)) {
      for (const id of [...common]) if (!(item.collection_ids || []).includes(id)) common.delete(id);
    }
    const groups = new Map();
    for (const collection of snapshot.collections) {
      const source = snapshot.sources.find(item => item.id === collection.source_id);
      const key = source?.id || "local";
      if (!groups.has(key)) groups.set(key, {label: source?.name || "我的分类", items: []});
      groups.get(key).items.push(collection);
    }
    if (!groups.size) {
      box.append(el("p", "暂无可用分组，请先在左侧新建分类。", "lib-muted"));
      return;
    }
    for (const group of groups.values()) {
      box.append(el("div", group.label, "lib-collection-group"));
      for (const collection of group.items) {
        const label = el("label", "", "lib-check");
        const check = el("input");
        check.type = "checkbox";
        check.name = "selection_collection_ids";
        check.value = collection.id;
        check.checked = common.has(collection.id);
        label.append(check, collectionLabel(collection));
        box.append(label);
      }
    }
  }
  function showCollectionDialog() {
    if (!checkedPapers.size) return;
    renderCollectionChoices();
    collectionDialog.showModal();
  }
  async function applySelectionCollections() {
    const ids = selection().map(item => item.id);
    if (!ids.length) return;
    const collectionIds = [...$("library-collection-choices").querySelectorAll("input:checked")].map(input => input.value);
    const result = await call("setItemCollections", JSON.stringify({item_ids: ids, collection_ids: collectionIds}));
    collectionDialog.close();
    notice(`已将 ${result.updated ?? ids.length} 篇文献移动到所选分组`);
    await refresh();
  }
  function queueDetail(entry) {
    const detail = entry?.detail && typeof entry.detail === "object" ? entry.detail : {};
    const names = detail.target_collection_names || detail.collection_names || detail.target_groups;
    if (Array.isArray(names) && names.length) return `目标分组：${names.join("、")}`;
    if (detail.target_label || detail.group_label) return `目标分组：${detail.target_label || detail.group_label}`;
    if (detail.message || detail.reason) return String(detail.message || detail.reason);
    if (entry.action === "add") return "新增文献，等待写入 EndNote";
    if (entry.action === "trash") return "已在 FireFlyCCW 移入回收站";
    return "分组已在 FireFlyCCW 更新";
  }
  function endnoteStatus(message = "", error = false) {
    const status = $("library-endnote-sync-status");
    status.textContent = message;
    status.classList.toggle("lib-error", error);
  }
  function queueBadge(action) {
    const labels = {add: ["新增", "lib-endnote-badge-add"], move: ["改分组", "lib-endnote-badge-move"],
      trash: ["删除", "lib-endnote-badge-trash"]};
    const [label, cls] = labels[action] || [action || "变更", "lib-type"];
    return el("span", label, `lib-endnote-badge ${cls}`);
  }
  function renderEndnoteQueue() {
    const list = $("library-endnote-queue-list");
    list.replaceChildren();
    const counts = endnoteQueue.counts || {};
    $("library-endnote-push-all").disabled = Number(counts.add || 0) === 0;
    if (!endnoteQueue.pending?.length) {
      list.append(el("p", "当前没有待同步到 EndNote 的变更。", "lib-muted"));
      return;
    }
    for (const entry of endnoteQueue.pending) {
      const row = el("article", "", "lib-endnote-entry");
      const body = el("div");
      const title = el("h3", entry.title || entry.item_id || "未命名文献");
      title.title = title.textContent;
      body.append(title, el("p", queueDetail(entry)));
      const actions = el("div", "", "lib-row lib-wrap");
      if (entry.action === "add") actions.append(button("推入", () => pushEndnote({outbox_ids: [entry.id]}), "lib-primary"));
      actions.append(button("忽略", () => dismissEndnote(entry.id), "lib-danger"));
      row.append(queueBadge(entry.action), body, actions);
      list.append(row);
    }
  }
  async function loadEndnoteQueue(sourceId = "") {
    if (!library?.getEndNoteSyncQueue) {
      endnoteQueue = {pending: [], counts: {add: 0, move: 0, trash: 0, total: 0}, endnote_available: false};
      renderEndnoteQueue();
      endnoteStatus("当前客户端不支持 EndNote 同步队列", true);
      return;
    }
    try {
      endnoteQueue = await call("getEndNoteSyncQueue", sourceId);
      renderEndnoteQueue();
      endnoteStatus(endnoteQueue.endnote_available ? "" : "未检测到可用的 EndNote 启动通道", !endnoteQueue.endnote_available);
    } catch (error) {
      endnoteStatus(error.message, true);
    }
  }
  async function pushEndnote(payload = "") {
    if (!library?.pushToEndNote) throw new Error("当前客户端不支持推入 EndNote");
    const result = await call("pushToEndNote", payload ? JSON.stringify(payload) : "");
    endnoteStatus(result.message || `已推入 ${result.pushed || 0} 篇文献`);
    notice(result.message || `已推入 ${result.pushed || 0} 篇文献`);
    await refresh();
    if (endnoteDialog?.open) await loadEndnoteQueue(endnoteDialog.dataset.sourceId || "");
  }
  async function dismissEndnote(outboxId = "") {
    const result = await call("dismissEndNoteQueue", outboxId);
    endnoteStatus(`已标为已处理 ${result.dismissed || 0} 项`);
    await loadEndnoteQueue(endnoteDialog?.dataset.sourceId || "");
    await refresh();
  }
  async function exportEndnoteGuide() {
    const result = await call("exportEndNoteSyncGuide", endnoteDialog.dataset.sourceId || "");
    const text = result.text || "";
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
    else {
      const textarea = el("textarea");
      textarea.value = text;
      textarea.setAttribute("readonly", "true");
      document.body.append(textarea);
      textarea.select();
      const copied = document.execCommand("copy");
      textarea.remove();
      if (!copied) throw new Error("当前环境不支持复制到剪贴板");
    }
    endnoteStatus(`同步清单已复制（${result.count || 0} 项）`);
  }
  function selectAll(checked) {
    checkedPapers.clear();
    if (checked) for (const item of snapshot.items) if (!item.trashed) checkedPapers.add(item.id);
    syncSelection();
  }
  function select(item, translate = false) {
    selected = item.id;
    for (const row of $("library-rows").querySelectorAll(".lib-item")) {
      row.classList.toggle("is-selected", row.dataset.id === selected);
    }
    showInspector(true);
    if (translate) showTab(false);
    else qaChecked = false;
    if (!$("library-qa-pane").hidden) renderQa();
    renderInspector();
    if (translate) editor.elements.title_zh.focus();
  }
  function disposition(item, compact) {
    const box = el("div", "", "lib-row");
    const action = (label, method, symbol, danger) => button(compact ? "" : label, async () => {
      if (method === "deleteItem" && !await confirm(label, `永久删除“${item.title}”及其托管附件？`, label)) return;
      await call(method, item.id);
      if (method === "deleteItem") {
        drafts.delete(item.id);
        for (const file of item.attachments || []) closeTab(file.id);
      }
      refresh();
    }, danger ? "lib-danger" : "", symbol, label);
    if (item.trashed) box.append(action("恢复", "restoreItem", "restore"), action("彻底删除", "deleteItem", "trash", true));
    else box.append(action("移入回收站", "trashItem", "trash", true));
    return box;
  }
  async function attach(item) {
    const result = await call("addAttachment", item.id, "", true);
    if (result.cancelled) return;
    unfolded.add(item.id);
    for (const tab of readerTabs.values()) {
      if (tab.item?.id === item.id) tab.refreshInfo = true;
    }
    refresh();
  }
  function isPdf(file) {
    return file.is_pdf ?? (file.mime_type === "application/pdf" ||
      [file.filename, file.file_name, file.file_path, file.title].some(name => /\.pdf$/i.test(name)));
  }
  function isDocx(file) {
    const mime = file.mime_type?.split(";", 1)[0].trim().toLowerCase();
    return file.is_docx ?? (mime === "application/vnd.openxmlformats-officedocument.wordprocessingml.document" ||
      [file.filename, file.file_name, file.file_path, file.title].some(name => /\.docx$/i.test(name)));
  }
  function isReadable(file) {
    return file.is_readable ?? (isPdf(file) || isDocx(file));
  }
  function openExternal(file) {
    if (!isDocx(file) && (file.mime_type === "application/msword" ||
        [file.filename, file.file_name, file.file_path, file.title].some(name => /\.doc$/i.test(name)))) {
      notice("旧版 .doc 将在外部打开，另存为 .docx 后可在文库中阅读。");
    }
    return call("openAttachment", file.id);
  }
  function duplicateKey(item) {
    return JSON.stringify([item.id, item.title, item.doi, (item.attachments || []).map(f => [f.id, f.size_bytes])]);
  }
  async function checkPaperDuplicates() {
    const item = currentItem(), key = duplicateKey(item), report = $("library-duplicate-report");
    report.dataset.key = key;
    report.hidden = false;
    report.textContent = "正在比对全库题录和本篇本地附件…";
    let result;
    try {
      result = await runAi("checkPaperDuplicates", [item.id]);
    } catch (error) {
      if (report.dataset.key === key) report.hidden = true;
      throw error;
    }
    if (!currentItem() || duplicateKey(currentItem()) !== key) return;
    const {duplicates, matches, skipped} = result;
    report.replaceChildren(el("strong", `疑似重复文献 ${matches.length} 篇 · 本篇相同附件 ${duplicates.length} 组`));
    for (const match of matches) {
      const other = snapshot.items.find(row => row.id === match.id);
      const title = other ? button("", () => select(other), "", "", "查看 " + match.title) : el("span");
      title.append(clip(match.title));
      const row = el("div", [match.reason, match.source, match.year].filter(Boolean).join(" · ") + " ");
      row.append(title);
      report.append(row);
    }
    for (const ids of duplicates) {
      const group = el("div", "SHA-256 相同");
      for (const id of ids) {
        const file = item.attachments.find(f => f.id === id);
        if (!file) continue;
        const entry = button("", () => call("revealAttachment", id), "", "folder", file.file_path);
        entry.append(clip(file.filename));
        group.append(entry);
      }
      report.append(group);
    }
    if (skipped.length) report.append(el("div", "已跳过不可读或空文件：" + skipped.join("、")));
    report.append(button("收起", () => { report.hidden = true; }));
  }
  async function resumeTranslation(original) {
    await openPdf(original);
    if (reader?.id !== original.id || !reader.panes.length) return;
    if (reader.mode === "original") setMode("bilingual", false);
    const done = new Set(reader.translated);
    let first = 1;
    while (done.has(first)) first++;
    if (first > reader.info.page_count) return notice("所有页面均已有译文，可选择页面重翻。");
    jumpTo(first);
    if (pdfBatches.has(original.id) || reader.busy.size) return;
    setRange(true, true);
    rangeForm.dataset.resume = original.id;
    rangeForm.elements.first.value = first;
    rangeForm.elements.force.checked = false;
  }
  function fileRow(file, detail, item) {
    const row = el("div", "", "lib-file");
    const name = file.title || file.filename || "附件";
    if (file.link_mode !== "external_url") {
      row.addEventListener("contextmenu", event => {
        event.preventDefault();
        window.fireflyContextMenu.open(event.clientX, event.clientY, [{
          label: "另存为…", icon: icon("save"),
          action: async () => {
            try {
              const result = await call("saveAttachmentAs", file.id);
              if (!result.cancelled) notice(`附件已另存为：${result.path}`);
            } catch (error) { notice(error.message, true); }
          },
        }]);
      });
    }
    const readable = isReadable(file);
    const openFile = () => openExternal(file);
    const link = button("", readable ? () => openPdf(file) : openFile, "lib-file-name", "", `打开 ${name}`);
    link.title = file.file_path || name;
    link.append(isDocx(file) ? el("span", "Word", "lib-docx") : isPdf(file) ? el("span", "PDF", "lib-pdf") : icon("file"), clip(name));
    const bytes = file.size_bytes;
    const size = bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` :
      bytes >= 1024 ? `${Math.ceil(bytes / 1024)} KB` : bytes ? `${bytes} B` : "";
    row.append(link, el("span", size, "lib-size"));
    const localDocument = readable && file.link_mode !== "external_url";
    const primary = item.primary_attachment_id === file.id;
    if (localDocument && (primary || detail)) {
      const label = el("span", primary ? "主文档" : "补充材料", primary ? "lib-docx" : "lib-type");
      if (primary) label.title = file.is_primary ? "手动指定" : "自动识别";
      row.append(label);
    }
    if (detail) row.append(el("span", file.link_mode === "managed" ? "本地托管" : "外部链接", "lib-type"));
    const actions = el("div", "", "lib-row lib-file-actions");
    const action = (symbol, text, title, handler) => button(detail ? text : "", handler,
      symbol === "trash" ? "lib-danger" : "", symbol, title);
    if (readable) actions.append(button("内置阅读", () => openPdf(file), "lib-read"));
    const original = file.translation_of && item.attachments.find(f => f.id === file.translation_of);
    if (original && !item.trashed) {
      actions.append(button("继续翻译", () => resumeTranslation(original), "lib-read", "",
        "前往首个未译页，续译后更新此附件"));
    }
    if (detail && localDocument && !item.trashed && (!primary || file.is_primary)) {
      actions.append(button(primary ? "恢复自动识别" : "设为主文档", async () => {
        await call("setPrimaryAttachment", item.id, primary ? "" : file.id);
        await refresh();
        notice(primary ? "已恢复自动识别主文档。" : "已设为主文档。");
      }, "lib-primary-choice"));
    }
    actions.append(readable ? action("open", "外部打开", "外部打开", openFile) : action("open", "打开", "打开附件", openFile),
      action("folder", "定位", "在文件夹显示", () => call("revealAttachment", file.id)),
      action("copy", "导入项目", "复制到当前写作项目", async () => {
        const result = await call("copyAttachmentToProject", file.id);
        notice(`已复制到项目：${result.relative_path}`);
      }),
      action("trash", "删除", "删除附件", async () => {
        if (!await confirm("删除附件", `删除附件“${name}”？`, "删除")) return;
        await call("deleteAttachment", file.id);
        closeTab(file.id);
        for (const tab of readerTabs.values()) {
          if (tab.info?.siblings) tab.info.siblings = tab.info.siblings.filter(a => a.id !== file.id);
        }
        refresh();
      }));
    row.append(actions);
    return row;
  }
  const listFilters = $("library-filters");
  const columnInputs = [...$("library-columns").querySelectorAll("input")];
  const columnsKey = "fireflyccw.libraryColumns";
  const visibleColumns = () => columnInputs.filter(box => box.checked).map(box => box.value);
  function syncListFilters() {
    let count = 0;
    for (const field of listFilters.querySelectorAll("[name]")) {
      field.value = filter[field.name] || "";
      if (field.value) count++;
    }
    $("library-filter-toggle").textContent = count ? `筛选与排序 · ${count}` : "筛选与排序";
    for (const btn of panel.querySelectorAll(".lib-table [data-sort]")) {
      const active = filter.sort?.startsWith(btn.dataset.sort + "_");
      const asc = active && filter.sort.endsWith("_asc");
      btn.parentElement.setAttribute("aria-sort", active ? (asc ? "ascending" : "descending") : "none");
      btn.textContent = (btn.dataset.sort === "if" ? "IF" : "年份") + (active ? asc ? " ↑" : " ↓" : "");
    }
  }
  function applyListFilters(values) {
    filter = {...filter, ...values, limit: pageSize};
    if (["read", "unread"].includes(filter.view) && filter.read_status && filter.view !== filter.read_status) {
      filter.view = "all";
    }
    $("library-scroll").scrollTop = 0;
    syncListFilters();
    refresh();
  }
  function bindToolsMenu() {
    const tools = $("library-tools");
    const closeOutside = event => {
      if (tools.open && !tools.contains(event.target)) tools.open = false;
    };
    document.addEventListener("click", closeOutside, true);
    document.addEventListener("focusin", closeOutside);
    tools.addEventListener("click", event => {
      if (event.target.closest("button")) tools.open = false;
    });
    tools.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !tools.open) return;
      event.preventDefault();
      tools.open = false;
      tools.querySelector("summary").focus();
    });
  }
  function bindListFilters() {
    for (const key of ["filter", "columns"]) {
      const toggle = $("library-" + key + "-toggle");
      const section = $(toggle.getAttribute("aria-controls"));
      toggle.addEventListener("click", () => {
        section.hidden = !section.hidden;
        toggle.setAttribute("aria-expanded", String(!section.hidden));
      });
    }
    listFilters.addEventListener("submit", event => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(listFilters));
      if (values.year_from && values.year_to && +values.year_from > +values.year_to) {
        return notice("起始年份不能晚于结束年份。", true);
      }
      applyListFilters(values);
    });
    $("library-filters-reset").addEventListener("click", () => {
      search.value = "";
      listFilters.reset();
      applyListFilters({...Object.fromEntries(new FormData(listFilters)), query: ""});
    });
    for (const btn of panel.querySelectorAll(".lib-table [data-sort]")) {
      btn.addEventListener("click", () => {
        const key = btn.dataset.sort;
        applyListFilters({sort: filter.sort === key + "_desc" ? key + "_asc" : key + "_desc"});
      });
    }
    try {
      const saved = JSON.parse(localStorage.getItem(columnsKey));
      if (Array.isArray(saved)) for (const box of columnInputs) box.checked = saved.includes(box.value);
    } catch {}
    $("library-columns").addEventListener("change", () => {
      try { localStorage.setItem(columnsKey, JSON.stringify(visibleColumns())); } catch {}
      renderTable();
    });
  }
  function renderTable(offset = 0) {
    const {items, sources, collections} = snapshot;
    const fields = visibleColumns();
    const showTranslation = fields.includes("zh");
    const columns = fields.filter(name => name !== "zh");
    for (const head of panel.querySelectorAll("th[data-column]")) head.hidden = !columns.includes(head.dataset.column);
    const label = collections.find(c => c.id === filter.collection_id)?.name ||
      sources.find(s => s.id === filter.source_id)?.name || views[filter.view];
    const total = snapshot.total ?? items.length;
    $("writing-library-count").textContent = `${label} · ${items.length < total ? items.length + " / " : ""}${total} 篇`;
    $("library-more").hidden = items.length >= total;
    $("library-more").textContent = `加载更多（剩余 ${total - items.length} 篇）`;
    const filtered = filter.query || filter.attachment || filter.year_from || filter.year_to || filter.read_status || filter.quartile || filter.item_type;
    const empty = $("library-empty");
    empty.hidden = Boolean(items.length);
    empty.textContent = filtered ? "没有匹配的文献，请调整关键词或筛选条件。" :
      filter.view === "unread" ? "太棒了，当前没有未读文献。" :
      filter.view === "read" ? "还没有标记为已读的文献。" :
      filter.view === "trash" ? "回收站为空" : "这里还没有文献。";
    if (!items.length && !filtered && filter.view === "all") {
      empty.append(button("+ 添加文献", showAdd), button("连接 Zotero / EndNote", showConnect));
    }
    const rows = document.createDocumentFragment();
    for (const item of items.slice(offset)) {
      const row = el("tr", "", "lib-item");
      row.dataset.id = item.id;
      row.classList.toggle("is-selected", selected === item.id);
      row.addEventListener("click", event => { if (!event.target.closest("button, input")) select(item); });
      const title = el("td"), titleRow = el("div", "", "lib-row lib-title");
      const files = item.attachments || [];
      const attachmentRows = () => files.map(file => {
        const sub = el("tr", "", "lib-attachment"), cell = el("td");
        cell.colSpan = columns.length + 1;
        cell.append(fileRow(file, false, item));
        sub.append(cell);
        return sub;
      });
      const toggle = () => {
        if (unfolded.has(item.id)) {
          unfolded.delete(item.id);
          while (row.nextElementSibling?.classList.contains("lib-attachment")) row.nextElementSibling.remove();
        } else {
          unfolded.add(item.id);
          row.after(...attachmentRows());
        }
        const arrow = titleRow.querySelector(".lib-arrow");
        arrow.textContent = unfolded.has(item.id) ? "▾" : "▸";
        arrow.setAttribute("aria-expanded", String(unfolded.has(item.id)));
      };
      const check = el("input", "", "lib-select-check");
      check.type = "checkbox";
      check.value = item.id;
      check.disabled = Boolean(item.trashed);
      check.addEventListener("change", () => {
        if (check.checked) checkedPapers.add(item.id);
        else checkedPapers.delete(item.id);
        syncSelection();
      });
      titleRow.append(check);
      if (files.length) {
        const expanded = unfolded.has(item.id);
        const arrow = button(expanded ? "▾" : "▸", toggle, "lib-arrow", "", "展开或收起附件");
        arrow.setAttribute("aria-expanded", String(expanded));
        titleRow.append(arrow);
      } else titleRow.append(el("span", "", "lib-arrow"));
      const paper = appendScientificText(button("", () => select(item), "lib-paper"), item.title);
      paper.title = paper.textContent;
      paper.setAttribute("aria-label", paper.title);
      check.setAttribute("aria-label", `勾选 ${paper.title}`);
      title.append(titleRow);
      row.append(title);
      const titles = el("div", "", "lib-titles");
      titles.append(paper);
      if (item.trashed) titleRow.append(icon("file"), titles);
      else {
        const readToggle = button("", () => toggleRead(item), "lib-read-toggle");
        readToggle.dataset.readToggle = item.id;
        readToggle.addEventListener("click", event => event.stopPropagation());
        titleRow.append(readToggle, titles);
        renderReadControl(readToggle, item);
      }
      if (showTranslation && (item.title_zh || !item.trashed)) {
        const zh = el("div", "", "lib-row lib-translation"), translated = el("div", "", "lib-zh");
        if (item.title_zh) {
          const text = paperTitle(item.title_zh);
          const source = {ai: "AI 翻译", manual: "手动翻译", external: "导入"}[item.title_zh_source];
          if (source) text.title += `（${source}）`;
          translated.append(text);
        } else translated.append(button("手动编辑", () => select(item, true)));
        zh.append(translated);
        if (!item.trashed) {
          const ai = button(item.title_zh ? "AI 重翻" : "AI 翻译", () => translateItem(item, false),
            item.title_zh ? "lib-on-hover" : "");
          ai.dataset.translateId = item.id;
          ai.disabled = translating.has(item.id);
          ai.setAttribute("aria-busy", String(ai.disabled));
          zh.append(ai);
        }
        titles.append(zh);
      }
      if (!item.trashed) {
        const signals = rowSignals(item);
        if (signals) titles.append(signals);
      }
      const journal = el("td", "", "lib-journal");
      const labels = pills(item);
      if (columns.includes("if")) labels.querySelector(".lib-pill-if")?.remove();
      labels.title = [...labels.children].map(label => label.textContent).join(" · ");
      const publication = el("div", "", "lib-row lib-publication");
      const badge = statusBadge(item);
      if (badge) publication.append(badge);
      if (item.journal) publication.append(clip(item.journal));
      if (item.year && !columns.includes("year")) {
        const yearNode = el("span", (item.journal ? "· " : "") + item.year, "lib-year-chip");
        publication.append(yearNode);
      }
      if (!publication.childElementCount) publication.textContent = "—";
      journal.append(publication, labels);
      const actions = el("td"), tools = el("div", "", "lib-row lib-tools");
      const readable = !item.trashed ? primaryReadable(item) : null;
      if (readable) {
        const readBtn = button("阅读", () => openPdf(readable), "lib-quick-read", "book", `打开阅读：${readable.filename || readable.title || "主文档"}`);
        readBtn.addEventListener("click", event => event.stopPropagation());
        tools.append(readBtn);
      }
      if (files.length) tools.append(button(String(files.length), toggle, "", "clip", `附件 ${files.length} 个`));
      if (!item.trashed) tools.append(button("", () => attach(item), files.length ? "lib-on-hover" : "", "plus", "+ 附件"));
      const controls = disposition(item, true);
      if (!item.trashed) controls.classList.add("lib-on-hover");
      tools.append(controls);
      actions.append(tools);
      const cells = {authors: authors(item), journal, year: el("td", item.year || "—"),
        if: el("td", metrics(item).if || "—"), tools: actions};
      for (const name of columns) row.append(cells[name]);
      rows.append(row);
      if (unfolded.has(item.id)) rows.append(...attachmentRows());
    }
    if (offset) $("library-rows").append(rows);
    else $("library-rows").replaceChildren(rows);
    syncSelection();
  }

  function fillForm(form, item) {
    const draft = drafts.get(item.id) || {};
    for (const field of form.querySelectorAll("textarea, input:not([type=checkbox])")) {
      const value = draft[field.name] ?? item[field.name] ?? "";
      const text = Array.isArray(value) ? value.join("\n") : String(value);
      if (field.value !== text) field.value = text;
    }
    const choices = form.querySelector(".lib-choices");
    const checked = new Set(draft.collection_ids ?? item.collection_ids ?? []);
    const byId = new Map(snapshot.collections.map(c => [c.id, c]));
    const names = new Map(snapshot.sources.map(s => [s.id, s.name]));
    const list = document.createDocumentFragment();
    for (const c of snapshot.collections) {
      const parts = [c.name], seen = new Set([c.id]);
      let parent = byId.get(c.parent_id);
      while (parent && !seen.has(parent.id)) {
        parts.unshift(parent.name);
        seen.add(parent.id);
        parent = byId.get(parent.parent_id);
      }
      if (names.has(c.source_id)) parts.unshift(names.get(c.source_id));
      const label = el("label"), check = el("input");
      check.type = "checkbox";
      check.name = "collection_ids";
      check.value = c.id;
      check.checked = checked.has(c.id);
      label.append(check, parts.join(" / "));
      list.append(label);
    }
    choices.replaceChildren(list);
    if (!choices.childElementCount) choices.textContent = "暂无分类，可在分类栏新建。";
  }
  function sourceLink(value, {normalizeDoi = false} = {}) {
    const link = window.fireflyMarkdown?.referenceLink?.(String(value).trim(), {normalizeDoi});
    if (!link || !/^https?:\/\//i.test(link.href)) return null;
    link.classList.add("lib-source-link");
    return link;
  }
  function canPushItemToEndnote(item) {
    if (!item || item.trashed || !hasEndnoteSource()) return false;
    const source = item.source_id ? endnoteSource(item.source_id) : null;
    return !item.source_id || item.source_type === "endnote_local" || Boolean(source) ||
      endnoteQueue.pending?.some(entry => entry.action === "add" && entry.item_id === item.id);
  }
  function renderInspector() {
    const item = currentItem(), info = $("library-info");
    if (!$("library-card-pane").hidden) renderReadingCard();
    renderReadControl($("library-read-toggle"), item);
    $("library-detail-content").hidden = !item;
    info.replaceChildren();
    if (!item) {
      $("library-push-endnote").hidden = true;
      info.textContent = "选择文献以查看详情与附件。";
      return;
    }
    if (editor.dataset.id !== item.id) $("library-details-pane").scrollTop = 0;
    editor.dataset.id = item.id;
    const infoPills = pills(item);
    const infoStatus = statusBadge(item);
    if (infoStatus) infoPills.prepend(infoStatus);
    info.append(appendScientificText(el("strong"), item.title), infoPills);
    if (item.title_zh) info.append(paperTitle(item.title_zh, "lib-info-zh"));
    const files = item.attachments?.filter(isReadable) || [];
    const summary = $("library-summary"), file = files[0];
    if (summary.dataset.file !== (file?.id || "")) {
      summary.dataset.file = file?.id || "";
      summary.replaceChildren(el("div"));
    }
    renderSafeMarkdown(summary.firstElementChild, item.ai_summary || "翻译摘要后，在这里查看论文要点。",
      {onJumpPage: jumpInFile(file)});
    for (const btn of [$("library-translate-title"), $("library-translate-abstract")]) {
      btn.dataset.translateId = item.id;
      btn.hidden = Boolean(item.trashed);
    }
    const pushEndnote = $("library-push-endnote");
    pushEndnote.hidden = !canPushItemToEndnote(item);
    pushEndnote.disabled = pushEndnote.hidden;
    itemBusy(item.id);
    const metadata = [item.source_name || "我的文库", itemTypeLabels[item.item_type] || item.item_type,
      item.volume && `卷 ${item.volume}`, item.issue && `期 ${item.issue}`, item.pages,
      item.issn && `ISSN ${item.issn}`, ...(item.tags || [])];
    info.append(el("p", metadata.filter(Boolean).join(" · ")));
    $("library-metadata").hidden = Boolean(item.trashed);
    for (const source of new Set(Object.values(item.metadata_sources || {}))) {
      const names = Object.keys(item.metadata_sources).filter(key => item.metadata_sources[key] === source);
      const prefix = source === "手动" ? "已手动修正" : source + " 补全了";
      info.append(el("p", prefix + names.map(key => metadataLabels[key] || key).join("、"), "lib-muted"));
    }
    const doi = item.doi && sourceLink(item.doi, {normalizeDoi: true});
    if (item.doi) {
      const row = el("p", "DOI：");
      row.append(doi || item.doi);
      info.append(row);
    }
    if (item.url) {
      const url = sourceLink(item.url);
      if (!url || url.href !== doi?.href) {
        const row = el("p");
        row.append(url || item.url);
        info.append(row);
      }
    }
    const fileList = $("library-files");
    const report = $("library-duplicate-report");
    if (report.dataset.key !== duplicateKey(item) || item.trashed) report.hidden = true;
    $("library-check-duplicates").hidden = item.trashed;
    fileList.replaceChildren(...(item.attachments || []).map(file => fileRow(file, true, item)));
    if (!fileList.childElementCount) fileList.textContent = "暂无附件";
    $("library-attach").hidden = item.trashed;
    fillForm(editor, item);
    $("library-disposition").replaceChildren(disposition(item, false));
  }
  const checkedIds = form => [...form.querySelectorAll("input:checked")].map(check => check.value);
  function payload(values) {
    const fields = {...values};
    for (const key of Object.keys(fields)) {
      if (typeof fields[key] === "string") fields[key] = fields[key].trim();
    }
    if ("title" in fields && !fields.title) throw new Error("请输入文献原标题。");
    if ("year" in fields) fields.year = fields.year ? Number(fields.year) : null;
    if ("authors" in fields) fields.authors = fields.authors.split(/[,，;；\n]+/).map(s => s.trim()).filter(Boolean);
    return JSON.stringify(fields);
  }
  async function saveChanges() {
    const id = selected, draft = drafts.get(id);
    if (!draft) { notice("没有待保存的修改。"); return; }
    const fields = {id, ...draft};
    if ("title_zh" in draft) fields.title_zh_source = draft.title_zh.trim() ? "manual" : "";
    await call("saveItem", payload(fields));
    if (drafts.get(id) === draft) drafts.delete(id);
    notice("已保存修改。");
    refresh();
  }
  const metadataLabels = {title: "标题", item_type: "文献类型", abstract: "摘要", doi: "DOI", tags: "标签",
    journal: "期刊", year: "年份", authors: "作者", corresponding_author: "通讯作者", volume: "卷",
    issue: "期", pages: "页码", issn: "ISSN", url: "网址", extra: "稿件信息"};
  const metadataDialog = $("library-metadata-dialog"), metadataStatus = $("library-metadata-status");
  let metadataIds = [], metadataTask = "";
  function openMetadata(ids) {
    if (!ids.length) return;
    if (ids.some(id => drafts.has(id))) throw new Error("请先保存所选文献的修改。");
    metadataIds = ids;
    metadataStatus.textContent = "";
    $("library-metadata-title").textContent = `补全缺失信息 · ${ids.length} 篇`;
    $("library-metadata-start").hidden = false;
    metadataDialog.showModal();
  }
  async function startMetadata() {
    const stop = $("library-metadata-stop"), online = $("library-metadata-online");
    metadataStatus.textContent = "正在检查缺失字段…";
    $("library-metadata-close").disabled = online.disabled = true;
    try {
      const result = await runAi("enrichMetadata", [JSON.stringify(metadataIds), online.checked], event => {
        metadataTask = event.task_id;
        stop.hidden = false;
        metadataStatus.textContent = `已检查 ${event.done || 0} / ${metadataIds.length} 篇，已补全 ${event.updated || 0} 篇`;
      });
      const fields = Object.entries(result.fields || {}).map(([key, n]) => `${metadataLabels[key] || key} ${n} 篇`);
      metadataStatus.textContent = (result.updated ? `已补全 ${result.updated} 篇（${fields.join("、")}）。` :
        "未发现可补全的信息。") + (result.lookup_failed ? `${result.lookup_failed} 篇在线检索失败或未匹配。` : "");
      $("library-metadata-start").hidden = online.checked && !result.lookup_failed;
    } catch (error) {
      metadataStatus.textContent = error.message;
    } finally {
      metadataTask = "";
      stop.hidden = true;
      $("library-metadata-close").disabled = online.disabled = false;
      refresh();
    }
  }
  async function enrich() {
    if (drafts.get(selected)?.journal !== undefined) {
      throw new Error("请先保存期刊名称，再补全指标。");
    }
    notice("正在匹配期刊指标…");
    const result = await call("refreshJournalMetrics", selected, true);
    notice(result.updated ? "已更新期刊指标。" : "没有新的期刊指标。");
    refresh();
  }
  function send(items, question = "") {
    if (!items.length || !items[0]) return notice("请先选择文献。", true);
    const input = $("input");
    const papers = items.map(item => [
      `文献 ID：${item.id}`, `标题：${paperTitle(item.title).textContent}`, item.title_zh && paperTitle(item.title_zh).textContent,
      item.authors?.length && `作者：${item.authors.join("、")}`,
      item.first_author && `第一作者：${item.first_author}`,
      item.corresponding_author && `通讯作者：${item.corresponding_author}`,
      [item.journal, item.year, ...Object.values(metrics(item))].filter(Boolean).join(" · "),
      item.doi && `DOI：${item.doi}`,
      ...(item.attachments || []).map(file =>
        `${file.id === item.primary_attachment_id ? "主文档" : "附件"} ID：${file.id} · ${file.filename || file.title}`),
    ].filter(Boolean).join("\n"));
    const prompt = [
      "请按文献 ID 调用 get_library_item 获取元数据与已保存的精读笔记，再调用 read_library_pdf 核对本地 PDF 原文，标明来源与页码，区分作者结论与个人笔记。",
      question || (items.length > 1 ? "横向对比研究方法、关键结果与局限，给出引用建议。" : "拆解这篇论文，给出适合当前写作项目的引用建议。"),
      ...papers,
    ].join("\n\n");
    setLibraryOpen(false);
    input.value = [input.value, prompt].filter(Boolean).join("\n\n");
    input.dispatchEvent(new Event("input", {bubbles: true}));
    input.focus();
  }
  async function copyCitation(ids = [selected]) {
    const {text} = await call("exportCitations", JSON.stringify(ids), $("library-format").value);
    if (!text || !await window.fireflyCopyText(text)) throw new Error("复制引文失败。");
    notice("引文已复制。");
  }

  let qaChecked = false, qaKey = "", qaRecords = [], qaRequest = 0;
  const qaPending = new Map(), qaDrafts = new Map(), qaWebHistory = new Map();
  const qaItems = () => reader?.item ? [reader.item] : qaChecked ? selection() : [currentItem()].filter(Boolean);
  const scopeKey = ids => JSON.stringify([...ids].sort());

  const cardDrafts = new Map();
  let cardRequest = 0;
  async function renderReadingCard(force = false) {
    const pane = $("library-card-pane"), item = currentItem();
    if (!item) {
      ++cardRequest;
      pane.dataset.key = "";
      pane.replaceChildren(el("p", "选择文献后可记录精读笔记。", "lib-muted"));
      return;
    }
    const files = item.attachments.filter(f => isReadable(f) && f.link_mode !== "external_url");
    const key = JSON.stringify([item.id, item.trashed, item.title, ...files.map(f => f.id)]);
    if (!force && pane.dataset.key === key) return;
    const token = ++cardRequest;
    if (pane.dataset.key !== key) pane.scrollTop = 0;
    pane.dataset.key = key;
    let draft = cardDrafts.get(item.id);
    if (!draft) {
      pane.replaceChildren(el("p", "正在读取笔记…", "lib-muted"));
      try {
        const {card, labels} = await call("getReadingCard", item.id);
        if (token !== cardRequest) return;
        draft = {card, labels, pending: {}, dirty: false};
        cardDrafts.set(item.id, draft);
      } catch (error) {
        if (token === cardRequest) {
          pane.dataset.key = "";
          pane.replaceChildren(el("p", error.message, "lib-error"), button("重试", () => renderReadingCard(true)));
        }
        return;
      }
    }
    const {card, labels, pending} = draft;
    const redraw = () => {
      if (currentItem()?.id === item.id) renderReadingCard(true);
    };
    const actions = el("div", "", "lib-row lib-wrap lib-card-actions");
    const status = el("span", "", "lib-muted");
    const markDirty = () => { draft.dirty = true; status.textContent = "未保存"; };
    status.textContent = draft.dirty ? "未保存" : card.revision ? "已保存" : "新笔记";
    async function save() {
      if (!draft.dirty) return;
      const serialized = JSON.stringify(card);
      const result = await call("saveReadingCard", item.id, serialized);
      draft.dirty = JSON.stringify(card) !== serialized;
      card.revision = result.card.revision;
      status.textContent = draft.dirty ? "未保存" : "已保存";
    }
    if (!item.trashed) actions.append(button("保存", save, "lib-primary"));
    actions.append(button("重载", async () => {
      if ((draft.dirty || Object.keys(pending).length) &&
          !await confirm("重新载入笔记", "将丢弃未保存的笔记与草稿。", "重载")) return;
      cardDrafts.delete(item.id);
      redraw();
    }));
    actions.lastChild.disabled = !!draft.busy;
    for (const [fmt, label] of [["md", "Markdown"], ["docx", "Word"]]) {
      actions.append(button(label, async () => {
        await save();
        const response = await call("exportReadingCard", item.id, fmt);
        if (response.filename) notice("已导出 " + response.filename);
      }, "", "", "导出 " + label));
    }
    actions.append(status);
    const content = document.createDocumentFragment();
    content.append(actions, paperTitle(item.title_zh || item.title, "lib-card-title"));
    if (!item.trashed && files.length) {
      const select = el("select", "", "lib-card-source");
      select.setAttribute("aria-label", "精读来源附件");
      for (const file of files) select.add(new Option(file.filename, file.id));
      if (files.some(f => f.id === draft.file)) select.value = draft.file;
      select.addEventListener("change", () => { draft.file = select.value; });
      select.disabled = !!draft.busy;
      const generate = button(draft.busy ? "正在精读…" : "AI 生成草稿", async () => {
        const fileId = select.value;
        draft.busy = true;
        draft.file = fileId;
        redraw();
        try {
          const result = await runAi("generateReadingCard", [item.id, fileId], event => {
            draft.task = event.task_id;
            if (event.task_id) redraw();
          });
          draft.pending = result.sections;
          draft.source = (result.partial ? "节选自 " : "已读取 ") + result.page_count + " 页 · " + result.model_label;
        } finally {
          draft.busy = false;
          draft.task = "";
          redraw();
        }
      });
      generate.disabled = !!draft.busy || Object.keys(pending).length > 0;
      generate.classList.add("lib-card-generate");
      content.append(el("p", "精读来源", "lib-card-source-label lib-muted"), select, generate);
      window.fireflyUI.enhanceSelect(select);
      if (draft.task) content.append(button("取消", () => call("cancelAiTask", draft.task)));
    } else {
      content.append(el("p", item.trashed ? "恢复文献后可编辑。" : "添加本地 PDF 或 Word 后可以生成草稿。", "lib-muted"));
    }
    const hasText = key => !!card.sections[key]?.text.trim();
    if (Object.keys(pending).length && !item.trashed) {
      content.append(el("p", draft.source + "。核对后采纳，再点击保存。", "lib-muted"));
      if (Object.keys(pending).some(k => !hasText(k))) content.append(button("填入空白栏", () => {
        for (const k of Object.keys(pending)) {
          if (!hasText(k)) {
            card.sections[k] = pending[k];
            delete pending[k];
          }
        }
        markDirty();
        redraw();
      }));
      content.append(button("丢弃剩余草稿", () => { draft.pending = {}; redraw(); }));
    }
    function appendEvidence(parent, refs, editable) {
      for (const ref of refs) {
        const file = files.find(f => f.id === ref.attachment_id);
        const details = el("details");
        details.append(el("summary", "第 " + ref.page + " 页 · " + ref.filename), el("p", ref.quote));
        if (file) details.append(button("定位原文", () => jumpInFile(file)(ref.page)));
        else details.append(el("span", "原附件已移除", "lib-muted"));
        if (editable) details.append(button("移除摘录", () => {
          refs.splice(refs.indexOf(ref), 1);
          markDirty();
          details.remove();
        }));
        parent.append(details);
      }
    }
    for (const [name, label] of Object.entries(labels)) {
      const section = card.sections[name] || {text: "", evidence: []};
      const field = el("div", "", "lib-card-field"), input = el("textarea");
      input.value = section.text;
      input.maxLength = 20000;
      input.rows = Math.min(10, Math.max(2, Math.ceil(section.text.length / 22)));
      input.readOnly = !!item.trashed;
      input.setAttribute("aria-label", label);
      input.addEventListener("input", () => {
        section.text = input.value;
        card.sections[name] = section;
        markDirty();
      });
      field.append(el("h3", label), input);
      appendEvidence(field, section.evidence, !item.trashed);
      const suggestion = pending[name];
      if (suggestion && !item.trashed) {
        const preview = el("div", "", "lib-card-preview");
        preview.append(el("p", suggestion.text));
        appendEvidence(preview, suggestion.evidence, false);
        if (!suggestion.evidence.length) preview.append(el("p", "未匹配到逐字摘录，请核实。", "lib-muted"));
        preview.append(button("采用此项", async () => {
          if (hasText(name) && !await confirm("替换" + label, "将替换本栏的笔记与摘录。", "替换")) return;
          card.sections[name] = suggestion;
          delete pending[name];
          markDirty();
          redraw();
        }));
        field.append(preview);
      }
      content.append(field);
    }
    pane.replaceChildren(content);
  }

  function showTab(qa, card = false) {
    $("library-details-pane").hidden = qa || card;
    $("library-card-pane").hidden = !card;
    $("library-qa-pane").hidden = !qa;
    $("library-details-tab").setAttribute("aria-pressed", String(!qa && !card));
    $("library-card-tab").setAttribute("aria-pressed", String(card));
    $("library-qa-tab").setAttribute("aria-pressed", String(qa));
    if (card) renderReadingCard();
    if (qa) renderQa(true);
  }
  function openQa(checked) {
    qaChecked = checked && checkedPapers.size > 0;
    showInspector(true);
    showTab(true);
    $("library-qa-question").focus();
  }
  function normalizeDegrees(source) {
    // The degree glyph already sits above the baseline; don't superscript it twice.
    return source.replace(/(?:\^\s*(?:\{\s*\\circ\s*\}|\\circ)|\\circ)\s*(?=\\(?:text|mathrm)\{[CF]\})/g, "°");
  }
  function normalizeAcademicMarkdown(text) {
    let fence;
    return String(text ?? "").replace(/\r\n?/g, "\n").split("\n").map(line => {
      if (fence) {
        if (fence.test(line)) fence = null;
        return line;
      }
      const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1];
      if (marker) {
        fence = new RegExp(`^ {0,3}${marker[0]}{${marker.length},}\\s*$`);
        return line;
      }
      // Keep code and math opaque to emphasis cleanup, including multiplication signs.
      const spans = [];
      const masked = line.replace(/(`+).*?\1|(?<!\\)(\${1,2})[^$]+\2|\\\(.*?\\\)|\\\[.*?\\\]|\0/g, part => {
        spans.push(part.startsWith("`") ? part : normalizeDegrees(part));
        return "\0";
      });
      // A leading unpaired star is a list marker, even before another emphasized span.
      const bullet = /^\s*\*\s+/.exec(masked)?.[0];
      const prefix = bullet && masked.match(/(?<![\\*])\*(?!\*)/g)?.length % 2 ? bullet : "";
      const cleaned = prefix + masked.slice(prefix.length).replace(/(?<![\\*])(\*{1,3})(?!\*)([^*]+?)\1(?!\*)/g,
        (all, stars, body) => body.trim() ? stars + body.trim() + stars : all);
      let i = 0;
      return cleaned.replace(/\0/g, () => spans[i++]);
    }).join("\n");
  }
  const inlineFormula = /(?<!\\)(\${1,2})([^$\n]+)\1|\\\((.+?)\\\)/g;
  const fallbackTokens = new RegExp(inlineFormula.source + /|`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*/.source, "g");
  function simpleMath(source) {
    const math = el("span", "", "md-math");
    const text = normalizeDegrees(source.trim()).replace(/\\(?:text|mathrm|textrm)\{([^{}]*)\}/g, "$1")
      .replace(/\\circ\b/g, "°").replace(/\\pm\b/g, "±");
    let offset = 0;
    for (const m of text.matchAll(/([_^])(?:\{([^{}]*)\}|(\S))/g)) {
      const tag = m[1] === "_" ? "sub" : "sup";
      math.append(text.slice(offset, m.index), el(tag, m[2] ?? m[3], `md-math-${tag}`));
      offset = m.index + m[0].length;
    }
    math.append(text.slice(offset));
    return math;
  }
  function fallbackMarkdown(container, text) {
    const fragment = document.createDocumentFragment();
    function inline(parent, line, depth = 0) {
      if (depth > 3) return parent.append(line);
      let start = 0;
      for (const match of line.matchAll(fallbackTokens)) {
        parent.append(line.slice(start, match.index));
        if (match[2] || match[3]) parent.append(simpleMath(match[2] || match[3]));
        else if (match[4]) parent.append(el("code", match[4]));
        else {
          const emphasis = el(match[5] ? "strong" : "em");
          inline(emphasis, match[5] || match[6], depth + 1);
          parent.append(emphasis);
        }
        start = match.index + match[0].length;
      }
      parent.append(line.slice(start));
    }
    let block, code;
    for (const line of text.split("\n")) {
      if (/^ {0,3}(`{3,}|~{3,})/.test(line)) {
        block = null;
        if (code) code = null;
        else {
          const pre = el("pre");
          code = el("code");
          pre.append(code);
          fragment.append(pre);
        }
        continue;
      }
      if (code) { code.append(line + "\n"); continue; }
      if (!line.trim()) { block = null; continue; }
      const heading = line.match(/^\s*(#{2,3})\s+(.+)/);
      if (heading) {
        const title = el(`h${heading[1].length}`);
        inline(title, heading[2]);
        fragment.append(title);
        block = null;
        continue;
      }
      const item = line.match(/^\s*(?:[-+*]|(\d+)[.)])\s+(.+)/);
      const kind = !item ? "p" : item[1] ? "ol" : "ul";
      if (block?.localName !== kind) {
        block = el(kind);
        if (kind === "ol") block.start = Number(item[1]);
        fragment.append(block);
      }
      if (item) {
        const li = el("li");
        inline(li, item[2]);
        block.append(li);
      } else {
        if (block.hasChildNodes()) block.append(el("br"));
        inline(block, line);
      }
    }
    container.replaceChildren(fragment);
  }
  function pendingMessage(text) {
    return el("p", text, "lib-muted lib-pending");
  }
  function renderSafeMarkdown(container, text, {onJumpPage} = {}) {
    const normalized = normalizeAcademicMarkdown(text);
    container.classList.add("lib-md");
    // The streaming diff only sees elements. Keep its previously rendered blocks intact.
    if (container.dataset.mdRendered !== "1") {
      container.replaceChildren();
      container.dataset.mdRendered = "1";
    } else {
      for (const node of [...container.childNodes]) {
        if (node.nodeType === Node.TEXT_NODE || node.classList?.contains("lib-pending")) node.remove();
      }
    }
    if (window.fireflyMarkdown?.render) window.fireflyMarkdown.render(container, normalized);
    else fallbackMarkdown(container, normalized);

    // Streaming renders reuse earlier blocks. Only decorate new plain text, never code or existing chips.
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if ((node.data.includes("[第") || node.data.search(scientificRuns) !== -1) &&
          !node.parentElement.closest("a, code, pre, button, .lib-page-chip, [role=math], .md-math")) nodes.push(node);
    }
    for (const node of nodes) {
      const fragment = document.createDocumentFragment();
      let start = 0;
      for (const m of node.data.matchAll(/\[第\s*(\d+)\s*页\]/g)) {
        appendScientificText(fragment, node.data.slice(start, m.index));
        const page = Number(m[1]), label = `第${page}页`;
        const chip = button(label, () => onJumpPage(page), "lib-page-chip", "", `跳转到${label}`);
        chip.dataset.jumpPage = page;
        chip.disabled = !onJumpPage;
        fragment.append(chip);
        start = m.index + m[0].length;
      }
      appendScientificText(fragment, node.data.slice(start));
      node.replaceWith(fragment);
    }
  }
  function jumpInFile(file) {
    return file && (async number => {
      await openPdf(file);
      if (reader?.id === file.id) jumpTo(number);
    });
  }
  function appendWebSources(body, {web_sources = [], search_note, used_web_search}) {
    const group = el("details", "", "lib-web-sources");
    for (const source of web_sources || []) {
      if (!/^https?:\/\//i.test(source.url)) continue;
      const link = sourceLink(source.url);
      if (!link) continue;
      const row = el("details"), title = el("summary", source.title || link.hostname);
      title.append(el("small", link.hostname));
      const url = el("p", "", "lib-source-url");
      url.append(link);
      row.append(title, url);
      if (source.summary) {
        const summary = el("p", source.summary);
        window.fireflyMarkdown?.renderReferences?.(summary);
        row.append(summary);
      }
      group.append(row);
    }
    if (group.childElementCount) {
      group.prepend(el("summary", `联网参考来源 · ${group.childElementCount}`));
      body.append(group);
    }
    if (search_note || (used_web_search && !group.childElementCount)) {
      body.append(el("p", search_note || "已联网补充", "lib-muted"));
    }
  }
  function answerBody(record) {
    const body = el("div", "", "lib-answer"), sources = record.sources || [];
    const items = qaItems(), files = items.length === 1 ? items[0].attachments?.filter(isReadable) || [] : [];
    const file = files.find(f => f.filename === sources[0]?.pdf_filename) || files[0];
    renderSafeMarkdown(body, record.answer, {onJumpPage: reader ? jumpTo : jumpInFile(file)});
    const evidence = el("div", "", "lib-row lib-wrap lib-evidence");
    for (const source of sources) {
      const pages = source.pages_used?.join(", ");
      const file = source.pdf_filename || source.title || "PDF";
      const label = source.used_pdf ? `${file}${pages ? ` · 第 ${pages} 页` : ""}` :
        `${sources.length > 1 ? `${source.title || source.item_id} · ` : ""}仅依据摘要`;
      const chip = paperTitle(label, "lib-type");
      chip.title = [source.title, chip.title].filter(Boolean).join("\n");
      evidence.append(chip);
    }
    body.append(evidence);
    appendWebSources(body, qaWebHistory.get(record.id) || record);
    return body;
  }
  function questionBody(text) {
    const question = el("p", text, "lib-question");
    window.fireflyMarkdown?.renderReferences?.(question);
    return question;
  }
  function drawHistory() {
    const list = $("library-qa-messages"), pending = qaPending.get(qaKey);
    list.replaceChildren();
    for (const record of qaRecords) {
      const meta = el("div", "", "lib-row lib-qa-meta");
      meta.append(clip([record.model_label, record.created_at?.slice(0, 16).replace("T", " ")].filter(Boolean).join(" · ")));
      if (record.id) meta.append(button("删除", async () => {
        await call("deleteQaHistory", record.id);
        qaWebHistory.delete(record.id);
        qaRecords = qaRecords.filter(entry => entry.id !== record.id);
        drawHistory();
      }, "lib-danger", "", "删除这条问答"));
      const question = record.question.split("\n请注明依据的页码。\n本页定位：")[0];
      list.append(questionBody(question), answerBody(record), meta);
    }
    if (pending) list.append(questionBody(pending.question), pending.output);
    if (!list.childElementCount) list.append(el("p", "优先查阅本地 PDF 和 Word 文档。没有可用正文时，将依据摘要与元数据回答。", "lib-muted"));
    list.scrollTop = list.scrollHeight;
  }
  async function renderQa(reload = false) {
    const items = qaItems(), key = scopeKey(items.map(item => item.id));
    const count = checkedPapers.size, checked = $("library-qa-checked");
    checked.textContent = `已勾选 ${count} 篇${count > 1 ? "横向对比" : ""}`;
    checked.disabled = !count;
    checked.setAttribute("aria-pressed", String(qaChecked));
    $("library-qa-current").setAttribute("aria-pressed", String(!qaChecked));
    $("library-qa-compare").hidden = items.length < 2;
    $("library-qa-papers").replaceChildren(...items.map(item => paperTitle(item.title, "lib-clip lib-type")));
    if (key === qaKey && !reload) return;
    const input = $("library-qa-question"), list = $("library-qa-messages");
    if (qaKey && key !== qaKey) {
      if (input.value) qaDrafts.set(qaKey, input.value);
      else qaDrafts.delete(qaKey);
      input.value = qaDrafts.get(key) || "";
    }
    if (key !== qaKey) qaRecords = [];
    qaKey = key;
    const token = ++qaRequest;
    const valid = items.length && items.length <= 8;
    $("library-qa-submit").disabled = true;
    input.disabled = !valid;
    if (!valid) {
      list.textContent = items.length ? "一次可对比最多 8 篇文献，请减少勾选数量。" : "请先选择文献。";
      return;
    }
    list.textContent = "正在加载历史问答…";
    try {
      const {records} = await call("listQaHistory", items.length === 1 ? items[0].id : "");
      if (token !== qaRequest) return;
      qaRecords = records.filter(record => scopeKey(record.item_ids) === key).reverse();
      drawHistory();
    } catch (error) {
      if (token === qaRequest) list.textContent = error.message;
    } finally {
      if (token === qaRequest) $("library-qa-submit").disabled = qaPending.has(key);
    }
  }
  function askPapers(item_ids, question, records, progress) {
    const history = records.slice(-6).map(({question, answer}) => ({question, answer}));
    const extra = {context: reader?.page?.raw_text || "", focus_page: reader?.number || 0, attachment_id: reader?.id,
      use_web_search: aiConfig?.settings.qa_web_search !== false};
    // QWebChannel also exposes each slot by its full Qt signature.
    const signature = "askLibraryPapers(QString,QString,QString)";
    return runAi(library[signature] ? signature : "askLibraryPapers",
      [JSON.stringify(item_ids), question, JSON.stringify({...extra, history})], progress);
  }
  async function submitQa(event) {
    event.preventDefault();
    const input = $("library-qa-question"), question = input.value.trim(), key = qaKey;
    if (!question || $("library-qa-submit").disabled || qaPending.has(key)) return;
    const output = el("div", "", "lib-answer");
    output.append(pendingMessage("正在查阅文献…"));
    qaPending.set(key, {question, output});
    $("library-qa-submit").disabled = true;
    input.value = "";
    drawHistory();
    try {
      const result = await askPapers(qaItems().map(item => item.id), question, qaRecords, event => {
        if (event.status === "delta") renderSafeMarkdown(output, event.result_text || event.answer || "");
      });
      const record = {question, ...result, ...result.qa};
      // History rows on older stores only persist the local PDF evidence.
      if (record.id && (record.web_sources?.length || record.search_note)) {
        const {web_sources, used_web_search, search_note} = record;
        qaWebHistory.set(record.id, {web_sources, used_web_search, search_note});
        if (qaWebHistory.size > 80) qaWebHistory.delete(qaWebHistory.keys().next().value);
      }
      if (key === qaKey) {
        ++qaRequest;
        if (record.id) qaRecords = qaRecords.filter(entry => entry.id !== record.id);
        qaRecords.push(record);
      }
    } catch (error) {
      if (key === qaKey && !input.value) input.value = question;
      else if (key !== qaKey && !qaDrafts.has(key)) qaDrafts.set(key, question);
      notice(error.message, true);
    } finally {
      qaPending.delete(key);
      if (key === qaKey) {
        $("library-qa-submit").disabled = false;
        drawHistory();
      }
    }
  }

  const pdfView = $("library-reader-view"), pdfBody = $("library-pdf-body"), pdfPage = $("library-pdf-page");
  const pdfSide = $("library-pdf-side"), outline = $("library-pdf-outline"), rangeForm = $("library-pdf-range");
  const popover = $("library-selection-popover"), preview = $("library-pdf-preview");
  const abbrTooltip = $("library-abbr-tooltip"), glossaryEditor = $("library-glossary-editor");
  const glossaryFilter = $("library-glossary-filter"), glossarySuggestions = $("library-glossary-suggestions");
  const glossaryBatch = $("library-glossary-batch"), glossaryStatus = $("library-glossary-status");
  const glossaryJobs = new Map();
  const colors = {yellow: "黄", green: "绿", blue: "蓝", pink: "粉", purple: "紫"};
  const modes = ["original", "bilingual", "translated"];
  const pdfBatches = new Map();
  const readingHistory = new Map();
  const figureDialog = $("library-figure-dialog"), figureStage = $("library-figure-stage");
  const figureCanvas = $("library-figure-canvas"), figureImage = $("library-figure-img");
  const figureMessages = $("library-figure-messages"), figureInput = $("library-figure-question");
  const figureSync = $("library-figure-sync"), figureWeb = $("library-figure-web-toggle");
  const cropButton = $("library-pdf-crop-btn");
  let figureView = null, hoveredFigure = null, cropDrag = null;
  const readerTabs = new Map();
  const attachmentsBtn = $("library-pdf-attachments-btn"), attachmentsMenu = $("library-pdf-attachments-menu");
  const paperButton = $("library-pdf-paper-theme"), paperMenu = $("library-pdf-paper-menu");
  const paperOptions = [...paperMenu.querySelectorAll("[data-paper-theme]")];
  let tabClock = 0;
  let tabsHydrated = false, tabsRestorePromise = null, tabsSaveTimer = 0;
  // Older stores accept a mixed list but silently omit Word from reader-tabs.json.
  // Keep only omitted Word entries; never override a tab returned by the store.
  const wordTabsKey = "fireflyccw.wordReaderTabs";
  async function restoreWordTabs(data) {
    let backup;
    try { backup = JSON.parse(localStorage.getItem(wordTabsKey)); } catch { return; }
    if (!Array.isArray(backup?.tabs) || data.tabs.some(isDocx)) return;
    for (const tab of backup.tabs.slice(0, 12)) {
      if (data.tabs.length >= 12 || !isDocx(tab) || data.tabs.some(t => t.attachment_id === tab.attachment_id)) continue;
      // Verify that this attachment still belongs to the current library.
      const info = await call("getPdfInfo", tab.attachment_id).catch(() => null);
      if (info?.doc_type !== "docx" || info.item_id !== tab.item_id) continue;
      data.tabs.splice(tab.index, 0, tab);
      if (tab.attachment_id === backup.active_id) {
        data.active_id = backup.active_id;
        data.reader_open = backup.reader_open;
      }
    }
  }
  function persistTabs(immediate = false) {
    if (!tabsHydrated) return;
    clearTimeout(tabsSaveTimer);
    if (!immediate) {
      tabsSaveTimer = setTimeout(() => persistTabs(true), 350);
      return;
    }
    tabsSaveTimer = 0;
    const tabs = [];
    for (const tab of readerTabs.values()) {
      const position = tab === reader ? scrollPosition() : tab.position;
      tabs.push({
        attachment_id: tab.id,
        item_id: tab.file?.item_id || tab.info?.item_id || "",
        file_name: tab.info?.filename || tab.file?.filename || tab.file?.file_name || "",
        page: tab.number || 1,
        mode: tab.mode || "original",
        zoom: Number.isFinite(tab.zoom) ? tab.zoom : 0,
        scroll_top: position?.anchor === tab.number ? (position.top || 0) : 0,
      });
      if (tabs.length === 12) break;
    }
    const payload = {tabs, active_id: reader?.id || recentTab()?.id || "", reader_open: !pdfView.hidden && Boolean(reader)};
    call("saveReaderTabs", JSON.stringify(payload)).then(saved => {
      if (!Array.isArray(saved.tabs)) return;
      const missing = tabs.map((tab, index) => ({...tab, index})).filter(tab =>
        isDocx(tab) && !saved.tabs.some(t => t.attachment_id === tab.attachment_id));
      if (missing.length) localStorage.setItem(wordTabsKey, JSON.stringify({...payload, tabs: missing}));
      else localStorage.removeItem(wordTabsKey);
    }).catch(() => {});
  }
  function flushTabs() {
    if (tabsSaveTimer) persistTabs(true);
  }
  function restoreTabs({autoOpen = false} = {}) {
    if (tabsHydrated || tabsRestorePromise) return tabsRestorePromise;
    const clock = tabClock;
    const pending = call("getReaderTabs").then(async data => {
      await restoreWordTabs(data);
      // A project change can invalidate this reply, or a manual open can win the race.
      if (tabsRestorePromise !== pending) return;
      const userOpened = tabClock !== clock;
      for (const t of data.tabs) {
        const id = t.attachment_id;
        if (readerTabs.has(id)) continue;
        const file = {id, item_id: t.item_id, filename: t.file_name, file_path: t.file_path,
          is_readable: t.is_readable, is_pdf: t.is_pdf, is_docx: t.is_docx, mime_type: t.mime_type};
        if (!isReadable(file)) continue;
        readerTabs.set(id, {
          id, restored: true, lastUsed: 0,
          file,
          number: t.page, mode: t.mode, zoom: t.zoom,
          position: {anchor: t.page, top: t.scroll_top, atStart: t.page <= 1 && !t.scroll_top},
        });
      }
      tabsHydrated = true;
      const activeTab = readerTabs.get(data.active_id);
      if (activeTab && !userOpened) activeTab.lastUsed = ++tabClock;
      drawTabs();
      if (userOpened) persistTabs(true);
      else if (autoOpen && open && data.reader_open && activeTab && !reader) return openPdf(activeTab.file);
    }).catch(() => {
      if (tabsRestorePromise === pending) tabsRestorePromise = null;
    });
    tabsRestorePromise = pending;
    return pending;
  }
  function setAttachments(visible) {
    attachmentsMenu.hidden = !visible;
    attachmentsBtn.setAttribute("aria-expanded", String(visible));
  }
  function drawTabs() {
    const tabs = $("library-pdf-tabs"), resume = $("library-resume-reader-btn");
    resume.hidden = !readerTabs.size;
    resume.replaceChildren(icon("file"), `返回阅读 (${readerTabs.size})`);
    tabs.replaceChildren();
    for (const tab of readerTabs.values()) {
      const label = tab.info?.filename || tab.file.file_name || tab.file.filename || tab.file.title || "文档";
      const row = el("div", "", "lib-row lib-doc-tab");
      row.dataset.attachmentId = tab.id;
      const select = button("", () => openPdf(tab.file), "lib-tab-select", "file", label);
      select.append(clip(label.replace(/\.pdf$/i, "")));
      select.setAttribute("aria-current", String(reader === tab));
      row.append(select, button("×", () => closeTab(tab.id), "lib-tab-close", "", `关闭 ${label}`));
      tabs.append(row);
      if (tab === reader) row.scrollIntoView({inline: "nearest", block: "nearest"});
    }
    setAttachments(false);
    drawAttachments();
  }
  function drawAttachments() {
    attachmentsMenu.replaceChildren();
    attachmentsBtn.disabled = !reader?.info;
    if (!reader?.info) return;
    const files = reader.info.siblings?.length ? reader.info.siblings :
      reader.item.attachments?.length ? reader.item.attachments : [reader.file];
    const badge = attachmentsBtn.querySelector(".lib-type");
    badge.hidden = files.length <= 1;
    badge.textContent = files.length;
    for (const file of files) {
      const readable = isReadable(file);
      const name = file.translation_of ? file.title : file.filename || file.title || "附件";
      const entry = button("", () => {
        setAttachments(false);
        return readable ? openPdf(file) : openExternal(file);
      }, "", readable ? "file" : "open", name);
      entry.append(clip(name));
      entry.setAttribute("aria-current", String(file.id === reader.id));
      attachmentsMenu.append(entry);
    }
  }
  function recentTab() {
    return [...readerTabs.values()].sort((a, b) => b.lastUsed - a.lastUsed)[0];
  }
  function closeTab(id) {
    const tab = readerTabs.get(id);
    if (!tab) return;
    const active = tab === reader;
    readerTabs.delete(id);
    if (active) closePdf(readerTabs.size > 0);
    destroyDocument(tab);
    if (active && readerTabs.size) return openPdf(recentTab().file);
    drawTabs();
    if (!active) persistTabs(true);
  }
  let paperRgb, inkLuminance;
  function paperTheme(theme) {
    const previous = pdfView.dataset.paperTheme;
    const current = paperOptions.find(option => option.dataset.paperTheme === theme) || paperOptions[0];
    pdfView.dataset.paperTheme = current.dataset.paperTheme;
    pdfView.classList.toggle("lib-night-paper", current.dataset.paperTheme === "night");
    paperButton.textContent = `纸面: ${current.querySelector("span").textContent}`;
    for (const option of paperOptions) option.setAttribute("aria-checked", String(option === current));
    const palette = getComputedStyle(pdfView);
    const rgb = name => {
      const hex = palette.getPropertyValue(name).trim();
      return /^#[\da-f]{6}$/i.test(hex) ? [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16)) : null;
    };
    paperRgb = rgb("--lib-paper-bg");
    const ink = rgb("--paper-ink"), heading = rgb("--paper-heading");
    inkLuminance = ink && heading ? Math.max(luminance(ink), luminance(heading)) : 1;
    for (const stage of pdfBody.querySelectorAll('.lib-pdf-frame[data-translated="true"]')) {
      syncCellBackgrounds(stage, reader.pages.get(Number(stage.dataset.page)));
    }
    if (reader?.engine === "pdfjs" && reader.panes.length && previous !== pdfView.dataset.paperTheme) queuePaper();
  }
  function setPaperMenu(visible) {
    paperMenu.hidden = !visible;
    paperButton.setAttribute("aria-expanded", String(visible));
    if (visible) paperMenu.querySelector('[aria-checked="true"]').focus();
    else if (paperMenu.contains(document.activeElement)) paperButton.focus();
  }
  const clamp = (n, min = 0, max = 1) => Math.max(min, Math.min(max, n));
  const positionKey = id => `fireflyccw.pdfPosition.${id}`;
  const paperWidth = 1200;
  const pageLimit = 16;

  function getPdfJs(timeoutMs = 2000) {
    if (window.FireflyPdfJs) return Promise.resolve(window.FireflyPdfJs);
    return new Promise(resolve => {
      const ready = () => {
        clearTimeout(timeout);
        window.removeEventListener("firefly-pdfjs-ready", ready);
        resolve(window.FireflyPdfJs || null);
      };
      const timeout = setTimeout(ready, timeoutMs);
      window.addEventListener("firefly-pdfjs-ready", ready, {once: true});
    });
  }
  function destroyDocument(session) {
    const oldDoc = session.pdfDoc || session.documentTask;
    session.pdfDoc = session.documentTask = null;
    session.engine = "image";
    session.references = null;
    session.destinations?.clear();
    const worker = session.pdfWorker;
    session.pdfWorker = null;
    if (oldDoc) oldDoc.destroy().catch(() => {}).finally(() => worker?.release());
    else worker?.release();
  }
  async function openVectorDocument(session) {
    if (session.pdfDoc || typeof library?.getPdfBinary !== "function" || session.info.size_bytes > 50 * 1024 * 1024) return;
    const epoch = session.lastUsed;
    const active = () => reader === session && session.lastUsed === epoch;
    const pdfjs = await getPdfJs();
    if (!pdfjs?.TextLayer || !active()) return;
    let timer;
    const deadline = new Promise(resolve => { timer = setTimeout(() => resolve(null), 5000); });
    try {
      const result = await Promise.race([call("getPdfBinary", session.id), deadline]);
      if (!active() || !result?.ok || !result.base64) return;
      let bytes;
      if (Uint8Array.fromBase64) bytes = Uint8Array.fromBase64(result.base64);
      else {
        const binary = atob(result.base64);
        bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; ++i) bytes[i] = binary.charCodeAt(i);
      }
      session.pdfWorker = pdfjs.acquireWorker?.();
      session.documentTask = pdfjs.getDocument({data: bytes, worker: session.pdfWorker?.worker,
        isEvalSupported: false, useSystemFonts: true, verbosity: 0});
      const doc = await Promise.race([session.documentTask.promise, deadline]);
      if (!doc || !active() || doc.numPages !== session.info.page_count) return;
      session.documentTask = null;
      session.pdfDoc = doc;
      session.engine = "pdfjs";
      const cached = [...readerTabs.values()].filter(tab => tab.pdfDoc).sort((a, b) => b.lastUsed - a.lastUsed);
      for (const tab of cached.slice(6)) destroyDocument(tab);
    } catch {
      // Older bridges, unsupported documents and timeouts use the existing per-page renderer.
    } finally {
      clearTimeout(timer);
      if (active() && !session.pdfDoc && (session.documentTask || session.pdfWorker)) destroyDocument(session);
    }
  }

  // The pane is the offset parent of every slot. Binary search avoids scanning a whole book on scroll.
  function pageAt(y) {
    const {slots} = reader.panes[0];
    let lo = 1, hi = slots.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (slots[mid].offsetTop - 8 <= y) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }
  function centrePage() {
    const {node} = reader.panes[0];
    if (reader.jumpFocus?.top === node.scrollTop) return reader.jumpFocus.number;
    return pageAt(node.scrollTop + node.clientHeight / 2);
  }
  function scrollPosition() {
    const pane = reader.panes[0];
    if (!pane) return reader.position || {};
    const {scrollTop, scrollLeft, scrollWidth} = pane.node;
    const anchor = pageAt(scrollTop + 12), slot = pane.slots[anchor];
    return {anchor, top: (scrollTop + 12 - slot.offsetTop) / slot.offsetHeight, left: scrollLeft / scrollWidth,
      atStart: scrollTop === 0};
  }
  function disconnectPanes(keep = []) {
    setCropMode(false);
    clearHover(true);
    clearTimeout(reader.zoomTimer);
    clearTimeout(reader.scrollIdleTimer);
    reader.scrolling = false;
    reader.scrollDirection = 0;
    reader.lastScrollTop = null;
    reader.zoomTimer = 0;
    for (const pane of reader.panes) {
      if (reader.engine === "pdfjs") {
        for (const n of reader.mounted) stopVector(pane.slots[n].firstChild, !keep.includes(pane.translated));
      }
      if (keep.includes(pane.translated)) continue;
      pane.observer.disconnect();
      pane.node.remove();
    }
    cancelAnimationFrame(reader.scrollFrame);
    cancelAnimationFrame(reader.paintFrame);
    reader.scrollFrame = reader.paintFrame = 0;
    reader.panes = reader.panes.filter(pane => keep.includes(pane.translated));
  }
  function closePdf(switching = false) {
    if (!reader) return;
    if (figureDialog.open) figureDialog.close();
    if (reader.metadataPending) library.cancelPdfLayout?.(reader.id);
    const {id, number, mode, zoom, qaVisible, returnFocus} = reader;
    if (reader.panes.length) {
      reader.position = scrollPosition();
      reader.sideOpen = !pdfSide.hidden;
      reader.outlineOpen = !outline.hidden;
      try { localStorage.setItem(positionKey(id), JSON.stringify({number, mode, zoom, ...reader.position})); }
      catch { /* Storage may be unavailable in a private WebEngine profile. */ }
    }
    hideCard();
    disconnectPanes();
    releasedRange = null;
    pdfBody.classList.remove("lib-drag-through");
    reader.pages.clear();
    reader.mounted.clear();
    reader.flash = reader.translateOnLoad = null;
    if (reader.documentTask) destroyDocument(reader);
    setAttachments(false);
    setPaperMenu(false);
    reader = null;
    pdfBody.classList.remove("is-docx-mode");
    pdfBody.replaceChildren();
    if (switching) return;
    pdfView.hidden = true;
    persistTabs(true);
    $("library-list-view").hidden = false;
    inspector.append($("library-qa-pane"));
    showTab(qaVisible, !$("library-card-pane").hidden);
    if (open && returnFocus?.isConnected) returnFocus.focus({preventScroll: true});
  }
  function pdfControls() {
    const {info, number, page, mode, translated, busy, id} = reader;
    const count = info?.page_count || 0, batch = pdfBatches.get(id);
    const word = reader.engine === "docx";
    cropButton.hidden = $("library-pdf-figures").hidden = word;
    pdfSide.querySelector('[data-reader-tab="notes"]').hidden = word;
    const back = $("library-pdf-jump-back"), previous = reader.jumpHistory.at(-1);
    back.hidden = !previous;
    back.textContent = previous ? `↩ 返回第 ${previous.page} 页` : "";
    if (document.activeElement !== pdfPage) pdfPage.value = number;
    pdfPage.max = String(count);
    pdfPage.disabled = !count;
    $("library-pdf-count").textContent = count || "—";
    $("library-pdf-prev").disabled = number <= 1;
    $("library-pdf-next").disabled = number >= count;
    for (const btn of pdfView.querySelectorAll("[data-pdf-mode]")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.pdfMode === mode));
    }
    const pages = $("library-pdf-pages"), translate = $("library-pdf-translate");
    const status = $("library-pdf-translation-status"), message = busy.get(number)?.message || "";
    if (status.textContent !== message) status.textContent = status.title = message;
    const waiting = page && mode !== "original" && !page.translation;
    pages.textContent = `已译 ${translated.length}/${count}` + (waiting ? busy.has(number) ? " · 正在翻译" : " · 本页暂显原文" : "");
    pages.title = translated.length ? `第 ${translated.join("、")} 页` : "暂无已译页";
    translate.disabled = !page || busy.has(number) || !!batch || !page.blocks.some(b => b.translatable);
    translate.textContent = busy.has(number) ? "翻译中…" : page?.translation ? "重翻本页" : "翻译本页";
    translate.title = page?.translation?.model_label || $("library-pdf-model").textContent;
    $("library-pdf-batch").disabled = !count || !!batch || !!busy.size;
    $("library-pdf-side-toggle").disabled = !info;
    $("library-pdf-outline-toggle").disabled = !info;
    $("library-pdf-figures").disabled = !page || reader.figures.has(number);
    cropButton.disabled = !count;
    $("library-pdf-figures").textContent = reader.figures.has(number) ? "图表解读中…" : "AI 图表解读";
    const bar = $("library-pdf-progress");
    bar.hidden = !batch;
    if (batch) {
      const progress = bar.querySelector("progress");
      progress.max = batch.total;
      progress.value = batch.done;
      bar.querySelector("span").textContent = `${batch.stopping ? "正在停止" : "翻译进度"} ${batch.done}/${batch.total} · 缓存 ${batch.cached} · 失败 ${batch.failed}`;
      $("library-pdf-stop").disabled = batch.stopping;
    }
  }
  function setOutline(visible) {
    outline.hidden = !visible;
    $("library-pdf-outline-toggle").setAttribute("aria-expanded", String(visible));
  }
  function showAssistant(tab) {
    pdfSide.hidden = !tab;
    $("library-pdf-side-toggle").setAttribute("aria-expanded", String(!!tab));
    if (!tab) return;
    reader.tab = tab;
    for (const btn of pdfSide.querySelectorAll("[data-reader-tab]")) {
      const key = btn.dataset.readerTab;
      btn.setAttribute("aria-pressed", String(key === tab));
      $(`library-pdf-${key}`).hidden = key !== tab;
    }
    if (tab === "notes") listNotes();
    if (tab === "glossary") drawGlossary();
    if (tab === "qa") drawHistory();
  }
  async function openPdf(file) {
    if (!isReadable(file)) return openExternal(file);
    if (reader?.id === file.id && reader.panes.length) return;
    const qaVisible = reader?.qaVisible ?? !$("library-qa-pane").hidden;
    const returnFocus = reader?.returnFocus || document.activeElement;
    closePdf(true);
    let session = readerTabs.get(file.id);
    if (!session || session.restored) {
      let saved = session || {};
      if (!session) {
        try { saved = JSON.parse(localStorage.getItem(positionKey(file.id))) || {}; } catch {}
      }
      session = {
        file, position: saved.position || saved, jumpHistory: [], destinations: new Map(),
        id: file.id, number: saved.number || 1, mode: modes.includes(saved.mode) ? saved.mode : "original",
        zoom: Number.isFinite(saved.zoom) ? saved.zoom : 0, translated: [],
        engine: isDocx(file) ? "docx" : "image", pdfDoc: null, panes: [], pages: new Map(), sizes: [], mounted: new Set(),
        metadataPending: 0, scrolling: false, scrollIdleTimer: 0,
        get page() { return this.pages.get(this.number); },
        busy: new Map(), figures: new Set(), tab: "results", notesRequest: 0,
      };
    }
    const epoch = ++tabClock;
    Object.assign(session, {lastUsed: epoch, qaVisible, returnFocus});
    readerTabs.set(file.id, session);
    reader = session;
    renderReadControl($("library-pdf-read-toggle"), session.item);
    $("library-list-view").hidden = true;
    pdfView.hidden = false;
    drawTabs();
    const title = $("library-pdf-title"), filename = $("library-pdf-filename");
    title.textContent = "正在打开文档…";
    filename.textContent = file.file_name || file.filename || file.title;
    pdfBody.textContent = "";
    $("library-note-filter").value = "";
    $("library-notes-list").replaceChildren();
    closeGlossaryEditor();
    glossaryFilter.value = "";
    glossarySuggestions.open = false;
    $("library-glossary-list").replaceChildren();
    $("library-glossary-candidates").replaceChildren();
    $("library-pdf-results").replaceChildren(...(readingHistory.get(file.id) || []));
    rangeForm.reset();
    setRange(false);
    setOutline(false);
    showAssistant(null);
    outline.replaceChildren();
    pdfControls();
    notice();
    pdfBody.focus();
    try {
      const cached = session.info && !session.refreshInfo;
      const info = cached ? session.info : await call("getPdfInfo", file.id);
      let terms = info.glossary;
      if ((cached || !terms) && typeof library?.listPdfGlossary === "function") {
        try { terms = (await call("listPdfGlossary", info.item_id)).terms; }
        catch (error) {
          if (reader === session && epoch === session.lastUsed) notice(error.message, true);
        }
      }
      if (reader !== session || epoch !== session.lastUsed) return;
      if (!info.page_count) throw new Error("文档中没有可读页面。");
      if (!session.info) {
        session.number = clamp(session.number, 1, info.page_count);
        session.translated = info.translated_pages || [];
      }
      info.siblings ??= info.sibling_attachments;
      session.info = info;
      const word = info.doc_type === "docx";
      if (word) session.engine = "docx";
      else if (session.engine === "docx") session.engine = "image";
      pdfBody.classList.toggle("is-docx-mode", word);
      session.selectionTools = selectionTools(session);
      if (!$("library-pdf-results").childElementCount) {
        const tip = word ? "点击内嵌图片可放大查看或向 AI 提问。" : "遇到插图和扫描表格，可使用「AI 图表解读」。";
        $("library-pdf-results").append(el("p", "划选词句，结合上下文翻译或解释。" + tip, "lib-muted"));
      }
      setGlossary(session, terms || []);
      session.refreshInfo = false;
      session.item = snapshot.items.find(item => item.id === info.item_id) || session.item ||
        {id: info.item_id, title: info.item_title, is_read: info.is_read, attachments: [file]};
      renderReadControl($("library-pdf-read-toggle"), session.item);
      drawTabs();
      persistTabs(true);
      title.replaceChildren(paperTitle(info.item_title || info.item_title_zh || info.filename || "文档"));
      filename.textContent = filename.title = info.filename || filename.textContent;
      for (const entry of info.outline || []) {
        const jump = button("", () => {
          setOutline(false);
          jumpTo(entry.page);
        }, "", "", entry.title);
        jump.attributeStyleMap.set("padding-left", CSS.px(10 + clamp(entry.level, 0, 8) * 12));
        jump.append(clip(entry.title), el("span", entry.page, "lib-count"));
        outline.append(jump);
      }
      if (!outline.childElementCount) outline.append(el("p", "此文档没有目录。", "lib-muted"));
      $("library-pdf-qa").append($("library-qa-pane"));
      $("library-qa-pane").hidden = false;
      renderQa(true);
      if (session.sideOpen) showAssistant(session.tab);
      if (session.outlineOpen) setOutline(true);
      const opened = typeof library?.recordOpened === "function" ? "recordOpened" : "markOpened";
      call(opened, info.item_id).then(({item}) => {
        // Restored tabs may be outside the active filter or loaded page.
        if (item && reader === session && epoch === session.lastUsed && !pendingReads.has(info.item_id)) {
          session.item = item;
          renderReadControl($("library-pdf-read-toggle"), item);
        }
      }).catch(error => { if (reader === session) notice(error.message, true); });
      for (const size of info.page_sizes || []) {
        if (size.width > 0 && size.height > 0) session.sizes[size.page] = size;
      }
      if (!word) await openVectorDocument(session);
      if (reader !== session || epoch !== session.lastUsed) return;
      buildPanes(session.position);
    } catch (error) {
      if (reader !== session || epoch !== session.lastUsed) return;
      title.textContent = "无法打开文档";
      pdfBody.replaceChildren(el("p", error.message, "lib-error"), button("重试", () => openPdf(file)));
    }
  }
  function loadPage(number, mark) {
    const session = reader;
    const pane = session?.panes[0];
    if (!pane) return;
    if (!Number.isInteger(number) || number < 1 || number > session.info.page_count) {
      pdfPage.value = session.number;
      return;
    }
    hideCard();
    notice();
    sizePages();
    const {node, slots} = pane, slot = slots[number], rect = mark?.rects[0];
    const top = rect ? slot.offsetTop + (rect.y + rect.h / 2) * slot.offsetHeight - node.clientHeight / 2 :
      slot.offsetTop - Math.max(12, (node.clientHeight - slot.offsetHeight) / 2);
    const left = rect ? slot.offsetLeft + (rect.x + rect.w / 2) * slot.offsetWidth - node.clientWidth / 2 : node.scrollLeft;
    session.flash = mark && {number, id: mark.id};
    node.scrollTo({top, left, behavior: "smooth"});
    persistTabs();
    if (mark) flashMark();
  }
  function jumpTo(number, targetYRatio = 0) {
    const pane = reader?.panes[0], slot = pane?.slots[number];
    if (!slot || !Number.isInteger(number)) return;
    hideCard();
    const {node} = pane;
    reader.jumpHistory.push({page: reader.number, scrollTop: node.scrollTop, scrollLeft: node.scrollLeft,
      width: pane.slots[reader.number].offsetWidth, anchor: scrollPosition()});
    pdfControls();
    sizePages();
    const y = slot.offsetTop + clamp(targetYRatio) * slot.offsetHeight;
    for (const {node: view} of reader.panes) {
      view.scrollTop = y - view.clientHeight * .2;
      view.querySelector(".lib-pdf-jump-flash")?.remove();
      const flash = el("div", "", "lib-pdf-jump-flash");
      flash.attributeStyleMap.set("top", CSS.px(y));
      flash.addEventListener("animationend", () => flash.remove(), {once: true});
      view.append(flash);
    }
    reader.jumpFocus = {number, top: node.scrollTop};
    trackPage();
    queuePaper();
  }
  function jumpBack() {
    const pane = reader?.panes[0], entry = pane && reader.jumpHistory.pop();
    if (!entry) return;
    hideCard();
    pdfControls();
    const {anchor, page} = entry, slot = pane.slots[anchor.anchor];
    const sameWidth = pane.slots[page].offsetWidth === entry.width;
    for (const {node} of reader.panes) {
      node.querySelector(".lib-pdf-jump-flash")?.remove();
      node.scrollTo(sameWidth ? entry.scrollLeft : anchor.left * node.scrollWidth,
        sameWidth ? entry.scrollTop : anchor.atStart ? 0 : slot.offsetTop - 12 + anchor.top * slot.offsetHeight);
    }
    reader.jumpFocus = {number: page, top: pane.node.scrollTop};
    trackPage();
    queuePaper();
  }
  async function resolveDestination(doc, dest) {
    const array = typeof dest === "string" ? await doc.getDestination(dest) : dest;
    if (!Array.isArray(array)) return;
    const [ref, mode, x] = array;
    const page = (Number.isInteger(ref) ? ref : await doc.getPageIndex(ref)) + 1;
    if (page < 1 || page > doc.numPages) return;
    const y = mode?.name === "XYZ" ? array[3] : mode?.name === "FitR" ? array[5] :
      ["FitH", "FitBH"].includes(mode?.name) ? array[2] : null;
    if (!Number.isFinite(y)) return {page, ratio: 0};
    const viewport = (await doc.getPage(page)).getViewport({scale: 1});
    const [, top] = viewport.convertToViewportPoint(mode.name === "FitH" || mode.name === "FitBH" ? 0 : x ?? 0, y);
    return {page, ratio: clamp(top / viewport.height)};
  }
  async function paintLinks(session, stage, pdfPage, viewport) {
    const doc = session.pdfDoc, annotations = await pdfPage.getAnnotations();
    const active = () => {
      if (!stage.isConnected || session.pdfDoc !== doc) return false;
      if (session.scrolling) stage.linksRequested = false;
      return !session.scrolling;
    };
    if (!active()) return;
    const links = el("div", "", "lib-pdf-links");
    const targets = await Promise.all(annotations.filter(a => a.subtype === "Link" && a.dest && a.rect).map(async a => {
      const key = typeof a.dest === "string" ? a.dest : JSON.stringify(a.dest);
      if (!session.destinations.has(key)) {
        session.destinations.set(key, resolveDestination(doc, a.dest).catch(() => null));
      }
      const target = await session.destinations.get(key);
      if (!target) return;
      const [x1, y1, x2, y2] = viewport.convertToViewportRectangle(a.rect);
      const link = place(el("a", "", "lib-pdf-link"), {
        x: Math.min(x1, x2) / viewport.width, y: Math.min(y1, y2) / viewport.height,
        w: Math.abs(x2 - x1) / viewport.width, h: Math.abs(y2 - y1) / viewport.height,
      });
      link.dataset.dest = key;
      link.dataset.targetPage = target.page;
      link.dataset.targetYRatio = target.ratio;
      link.title = `跳转到第 ${target.page} 页${/bib|ref/i.test(key) ? "参考文献" : ""}`;
      link.tabIndex = 0;
      link.setAttribute("role", "link");
      link.setAttribute("aria-label", link.title);
      link.addEventListener("keydown", event => {
        if (event.key === "Enter") { event.preventDefault(); link.click(); }
      });
      return link;
    }));
    if (!active()) return;
    links.append(...targets.filter(Boolean));
    if (links.childElementCount) stage.insertBefore(links, stage.querySelector(".lib-pdf-figures"));
  }

  // Look up the exact character under the pointer, even when a citation is split
  // into several PDF text runs (e.g. the year uses a different colour).
  function citationAt(stage, event) {
    const {text, offsets} = stage.textIndex;
    const caret = document.caretRangeFromPoint(event.clientX, event.clientY);
    const start = offsets.get(caret?.startContainer);
    if (start == null) return;
    const index = start + caret.startOffset;
    for (const match of text.matchAll(/\[(\d{1,4})\]|\(([^()]{1,240}?\b(?:19|20)\d{2}[a-z]?)\)/gi)) {
      if (index < match.index || index > match.index + match[0].length) continue;
      if (match[1]) return {number: match[1]};
      let offset = match.index + 1;
      for (const entry of match[2].split(";")) {
        offset += entry.length + 1;
        if (index > offset) continue;
        const author = entry.trim().match(/^(?:([A-Z])\.\s*)?([\p{L}’'-]+)(?:\s+et\s+al\.?)?\s*,?\s*((?:19|20)\d{2}[a-z]?)$/iu);
        if (author) return {initial: author[1], name: author[2], year: author[3]};
        break;
      }
    }
  }
  async function referenceLines(session) {
    const doc = session.pdfDoc, pages = [];
    for (let n = doc.numPages; n >= 1 && session.pdfDoc === doc; --n) {
      const page = await doc.getPage(n), viewport = page.getViewport({scale: 1});
      const content = await (session.pages.get(n)?.textContent || page.getTextContent());
      const rows = [];
      for (const {str, transform: t, hasEOL} of content.items) {
        if (!t || Math.abs(t[0]) < Math.abs(t[1])) continue;
        const [x, y] = viewport.convertToViewportPoint(t[4], t[5]);
        const last = rows.at(-1);
        if (last && !last.end && Math.abs(y - last.y) < 3 && x >= last.x - 1) {
          last.text += str;
          last.end = hasEOL;
        } else if (str.trim()) rows.push({text: str, x, y, page: n, ratio: y / viewport.height, end: hasEOL});
      }
      const heading = rows.findIndex(row => /^\s*(?:\d+\.?\s*)?(?:references|bibliography|参考文献)\s*[:：]?\s*$/i.test(row.text));
      pages.push(rows.slice(heading + 1));
      if (heading >= 0) return pages.reverse().flat();
    }
    return [];
  }
  async function followCitation(session, citation) {
    const epoch = session.lastUsed, page = session.number;
    const lines = await (session.references ??= referenceLines(session));
    if (reader !== session || session.lastUsed !== epoch || session.number !== page || !getSelection().isCollapsed) return;
    const pattern = citation.number ? new RegExp(`^\\s*(?:\\[${citation.number}\\]|${citation.number}(?:[.)]|\\s))\\s*`) :
      new RegExp(`^\\s*${citation.name}\\b\\s*,?\\s*${citation.initial || ""}`, "iu");
    const match = lines.find((line, i) => {
      if (!pattern.test(line.text)) return false;
      if (citation.number) return true;
      const entry = `${line.text} ${lines[i + 1]?.text || ""}`;
      return entry.match(/\b(?:19|20)\d{2}[a-z]?\b/i)?.[0] === citation.year;
    });
    if (match) jumpTo(match.page, match.ratio);
  }
  function flashMark() {
    const {flash, panes} = reader;
    if (!flash) return;
    const {node, slots} = panes[0], slot = slots[flash.number];
    const mark = slot.querySelector(`[data-annotation="${CSS.escape(flash.id)}"]`);
    if (!mark) return;
    const box = mark.getBoundingClientRect(), view = node.getBoundingClientRect();
    if (box.bottom < view.top || box.top > view.bottom) return;
    renderMarks(flash.number, flash.id);
    reader.flash = null;
  }
  function trackPage() {
    const {node, slots} = reader.panes[0], half = node.clientHeight / 2;
    if (reader.jumpFocus?.top !== node.scrollTop) reader.jumpFocus = null;
    const number = centrePage();
    // No layout queries or toolbar work between page boundaries on the scroll hot path.
    reader.minTop = slots[number].offsetTop - 8 - half;
    reader.maxTop = slots[number + 1] ? slots[number + 1].offsetTop - 8 - half : Infinity;
    if (reader.number !== number) {
      reader.translateOnLoad = null;
      reader.number = number;
      persistTabs();
      pdfControls();
      updateZoom();
      queuePaper();
    }
    if (reader.flash) flashMark();
    if (reader.card) positionCard();
  }
  function syncPanes(pane) {
    const source = pane.node;
    if (!source.isConnected || !reader) return;
    const {scrollLeft, scrollTop} = source;
    // A mirrored scroll event must not cancel a smooth jump that is still moving the source.
    if (scrollTop === pane.syncedTop && scrollLeft === pane.syncedLeft) return;
    const session = reader;
    const previous = session.lastScrollTop ?? 0;
    const direction = Math.sign(scrollTop - previous) || session.scrollDirection || 1;
    const turning = direction !== session.scrollDirection;
    session.lastScrollTop = scrollTop;
    session.scrollDirection = direction;
    if (!session.scrolling && session.engine === "pdfjs" && session.metadataPending) {
      library.cancelPdfLayout?.(session.id);
    }
    if ((!session.scrolling || turning) && session.engine === "pdfjs") queuePaper();
    session.scrolling = true;
    clearTimeout(session.scrollIdleTimer);
    session.scrollIdleTimer = setTimeout(() => {
      session.scrolling = false;
      if (reader !== session) return;
      persistTabs();
      queuePaper(true);
    }, 110);
    if (hoveredFigure) hoverFigure(null);
    if (!abbrTooltip.hidden || !preview.hidden || linkedBlocks.size || hoverFrame) clearHover(true);
    pane.syncedTop = pane.syncedLeft = null;
    for (const other of reader.panes) {
      if (other !== pane) {
        other.syncedTop = scrollTop;
        other.syncedLeft = scrollLeft;
        other.node.scrollTo(scrollLeft, scrollTop);
      }
    }
    if (reader.scrollFrame) return;
    if (!reader.card && !reader.flash && !reader.jumpFocus &&
        scrollTop >= reader.minTop && scrollTop < reader.maxTop) return;
    reader.scrollFrame = requestAnimationFrame(() => {
      reader.scrollFrame = 0;
      trackPage();
    });
  }
  function buildPanes(position) {
    const {mode, info} = reader;
    const word = reader.engine === "docx";
    const columns = word ? [false] : mode === "bilingual" ? [false, true] : [mode === "translated"];
    disconnectPanes(columns);
    const {panes} = reader;
    for (const translated of columns) {
      if (panes.some(pane => pane.translated === translated)) continue;
      const node = el("div", "", "lib-pdf-pane"), slots = [null], near = new Set();
      if (word) {
        node.id = "library-pdf-stage";
        node.classList.add("is-docx-mode");
      }
      node.setAttribute("aria-label", word ? "Word 连续阅读" : translated ? "译文连续阅读" : "原文连续阅读");
      const observer = new IntersectionObserver(entries => {
        if (!node.isConnected) return;
        for (const {target, isIntersecting} of entries) {
          const number = Number(target.dataset.page);
          if (isIntersecting) near.add(number);
          else near.delete(number);
        }
        queuePaper();
      }, {root: node, rootMargin: reader.engine === "pdfjs" ? "0px" : "900px 0px"});
      for (let number = 1; number <= info.page_count; number++) {
        const slot = word ? el("section", "", "lib-pdf-slot lib-word-page") : el("div", "", "lib-pdf-slot lib-pdf-sheet");
        slot.dataset.page = number;
        slots.push(slot);
        node.append(slot);
        observer.observe(slot);
      }
      const pane = {node, slots, translated, near, observer};
      node.addEventListener("scroll", () => syncPanes(pane), {passive: true});
      if (translated) {
        panes.push(pane);
        pdfBody.append(node);
      } else {
        panes.unshift(pane);
        pdfBody.prepend(node);
      }
    }
    pdfControls();
    sizePages(position);
    if (reader.engine === "pdfjs" && !reader.zoomTimer && pdfBody.clientWidth) queueVector();
    else queuePaper();
  }
  function queuePaper(settled = false) {
    if (reader.loading || reader.drag || reader.zoomTimer) return;
    // The idle timer already yielded to scrolling. Don't wait an extra frame for selection.
    if (settled && reader.engine === "pdfjs") {
      cancelAnimationFrame(reader.paintFrame);
      reader.paintFrame = 0;
      queueVector();
      return;
    }
    if (reader.paintFrame) return;
    // Admit one page per frame, with at most one image request in flight. Re-evaluate
    // proximity each time so a long jump never queues all the intervening pages.
    reader.paintFrame = requestAnimationFrame(() => {
      reader.paintFrame = 0;
      if (reader.drag || reader.zoomTimer) return;
      if (reader.engine === "pdfjs") {
        queueVector();
        return;
      }
      const {number, panes, mounted} = reader;
      const nearby = new Set([number, ...panes.flatMap(pane => [...pane.near])]);
      const wanted = [...nearby].sort((a, b) => Math.abs(a - number) - Math.abs(b - number)).slice(0, pageLimit);
      for (const n of mounted) {
        if (wanted.includes(n)) continue;
        for (const {slots} of panes) {
          const slot = slots[n];
          if (slot.contains(reader.card?.stage) || slot.contains(reader.pending?.stage)) hideCard();
          if (reader.engine === "docx") {
            // Reserve the measured height so unloading a long table doesn't shift later pages.
            slot.attributeStyleMap.set("--word-height", `${slot.offsetHeight / reader.scale}px`);
          }
          slot.replaceChildren();
        }
        mounted.delete(n);
      }
      const next = wanted.find(n => panes.some(pane => !pane.slots[n].firstChild));
      if (next) mountPaper(next);
    });
  }
  function releaseCanvas(canvas) {
    if (canvas) canvas.width = canvas.height = 0;
  }
  function stopVector(stage, dispose = false) {
    if (!stage) return;
    const paint = stage.paint;
    stage.paint = null;
    paint?.renderTask?.cancel();
    stage.layerPaint?.textTask?.cancel();
    stage.layerPaint = null;
    if (dispose) {
      activeTextLayers.delete(stage.querySelector(".textLayer"));
      releaseCanvas(stage.querySelector("canvas"));
      stage.drawnWidth = 0;
      stage.remove();
    }
  }
  function vectorRadius(session) {
    return session.panes.length === 2 ? 1 : 2;
  }
  function needsRaster(stage, width, theme) {
    return stage.drawnWidth !== width || stage.drawnTheme !== theme;
  }
  function queueVector() {
    const session = reader, {panes, number, mounted, pages, info} = session;
    const {node} = panes[0];
    if (!node.clientWidth || !session.fitWidth) return;
    const first = pageAt(node.scrollTop), last = pageAt(node.scrollTop + node.clientHeight);
    const distance = n => Math.max(first - n, n - last, 0);
    const radius = vectorRadius(session);
    // Keep one raster ahead of motion, without building its text/translation layers.
    const before = session.scrolling ? Number(session.scrollDirection < 0) : radius;
    const after = session.scrolling ? Number(session.scrollDirection > 0) : radius;
    const theme = pdfView.dataset.paperTheme || "white";
    const wanted = [];
    for (let n = Math.max(first - before, 1); n <= Math.min(last + after, info.page_count); n++) wanted.push(n);
    wanted.sort((a, b) => distance(a) - distance(b) || Math.abs(a - number) - Math.abs(b - number));
    for (const n of mounted) {
      const gap = distance(n);
      if (gap <= (session.scrolling ? 1 : radius)) continue;
      const dispose = gap > radius + 2;
      for (const pane of panes) {
        const stage = pane.slots[n].firstChild;
        if (dispose && stage && stage === session.card?.stage) hideCard();
        stopVector(stage, dispose);
      }
      if (dispose) {
        pages.get(n)?.pdfPage?.cleanup();
        pages.delete(n);
        mounted.delete(n);
      }
    }
    // Both panes use the same slot width. Admit a single raster job per page.
    for (const n of wanted) {
      const width = panes[0].slots[n].attributeStyleMap.get("width").value;
      const stages = panes.map(({slots, translated}) =>
        slots[n].firstChild || vectorStage(slots[n], translated, n, width));
      const primary = stages[0], page = pages.get(n);
      if (primary.paint && primary.paint.theme !== theme) stopVector(primary);
      const visible = !distance(n);
      const raster = stages.some(stage => needsRaster(stage, width, theme));
      // Layout extraction and overlay construction compete with the next frame.
      const canLoad = !session.scrolling && (visible || session.mode !== "original") &&
        (asyncPdfPages ? !session.metadataPending || visible : visible && !raster);
      if (canLoad && page.waitingMetadata && !page.metadataRequested) {
        page.metadataRequested = true;
        loadMetadata(session, n, page);
      }
      if (!primary.paint && raster) paintVector(session, stages, n, width, theme);
      if (!session.scrolling && !primary.layerPaint) {
        const needText = !panes[0].translated &&
          (!primary.textTask || Math.abs(primary.textWidth - width) > .001 || primary.abbrPending);
        if (needText || stages.some(stage => !stage.linksRequested)) paintVectorLayers(session, stages, page, width);
      }
      if (primary.paint || primary.layerPaint) return;
    }
  }
  function vectorStage(slot, translated, number, width) {
    let page = reader.pages.get(number);
    if (!page) {
      const size = reader.sizes[number] || a4;
      page = {page_width: size.width, page_height: size.height, blocks: [], annotations: [], raw_text: "",
        waitingMetadata: true};
      page.loadingPage = reader.pdfDoc.getPage(number).then(pdfPage => {
        page.pdfPage = pdfPage;
        page.baseViewport = pdfPage.getViewport({scale: 1});
        return pdfPage;
      });
      reader.pages.set(number, page);
      reader.mounted.add(number);
    }
    const stage = el("div", "", "lib-pdf-frame lib-pdf-page-stage lib-pdf-stage");
    stage.dataset.page = number;
    stage.dataset.translated = translated;
    const overlay = el("div", "", "lib-pdf-overlay-layer lib-pdf-overlay");
    const height = paperWidth * page.page_height / page.page_width;
    overlay.attributeStyleMap.set("width", CSS.px(paperWidth));
    overlay.attributeStyleMap.set("height", CSS.px(height));
    overlay.attributeStyleMap.set("transform", `scale(${width / paperWidth})`);
    stage.append(el("div", "", "lib-pdf-annot-layer lib-pdf-marks"), overlay, el("div", "", "lib-pdf-note-pins"));
    drawFigures(stage, page);
    slot.append(stage);
    if (!page.waitingMetadata) {
      overlayLayer(page, translated, height, overlay);
      if (translated) fitText(stage, page);
      renderMarks(number);
    }
    return stage;
  }
  async function loadMetadata(session, number, page) {
    session.metadataPending++;
    try {
      const data = await requestPdfPage(session.id, number, false, "layout");
      if (reader !== session || session.pages.get(number) !== page) return;
      const {node} = session.panes[0];
      const radius = vectorRadius(session);
      if (session.scrolling || !data || number < pageAt(node.scrollTop) - radius ||
          number > pageAt(node.scrollTop + node.clientHeight) + radius) {
        page.metadataRequested = false;
        return;
      }
      if (data.page_width > 0 && data.page_height > 0) {
        const oldRatio = page.page_width / page.page_height, newRatio = data.page_width / data.page_height;
        const size = session.sizes[number];
        page.page_width = data.page_width;
        page.page_height = data.page_height;
        if (!size || Math.abs(oldRatio - newRatio) > .002 || Math.abs(size.width / size.height - newRatio) > .002) {
          session.sizes[number] = {width: data.page_width, height: data.page_height};
          page.overlayRects = page.translationLayout = page.fontSizes = null;
          sizePages(scrollPosition(), number);
        }
      }
      page.raw_text = data.raw_text || "";
      page.blocks = data.blocks || [];
      page.figures = data.figures || [];
      // A highlight may already have been saved while the layout was in flight.
      page.annotations = [...(data.annotations || []).filter(a => !page.annotations.some(b => b.id === a.id)), ...page.annotations];
      const cached = data.translation;
      page.translation = session.busy.get(number)?.partial || page.translation ||
        (cached?.blocks?.some(b => b.id && b.w > 0 && b.h > 0) ? cached : null);
      page.waitingMetadata = false;
      for (const {slots, translated} of session.panes) {
        const stage = slots[number].firstChild;
        if (!stage) continue;
        overlayLayer(page, translated, paperWidth * page.page_height / page.page_width, stage.querySelector(".lib-pdf-overlay"));
        drawFigures(stage, page);
        if (translated) fitText(stage, page);
      }
      renderMarks(number);
      if (session.flash?.number === number) flashMark();
      pageReady(number, page);
    } catch (error) {
      if (reader === session && session.number === number && session.pages.get(number) === page) notice(error.message, true);
    } finally {
      session.metadataPending--;
      if (reader === session && session.panes.length) queuePaper();
    }
  }
  // PDF coordinates increase upwards. Keep column and line order inside each band.
  function selectableContent(content, [x0, y0, x1, y1]) {
    const header = [], body = [], footer = [], pageW = x1 - x0, pageHeight = y1 - y0;
    for (const item of content.items) {
      const t = item.transform;
      if (!t) { body.push(item); continue; }
      const x = t[4] - x0, y = t[5] - y0;
      if (Math.abs(t[1]) > Math.abs(t[0]) * 1.5 && (x < .05 * pageW || x > .92 * pageW)) continue;
      const horizontal = Math.abs(t[0]) > Math.abs(t[1]);
      if (horizontal && y > .90 * pageHeight) header.push(item);
      else if (horizontal && y < .06 * pageHeight) footer.push(item);
      else body.push(item);
    }
    return {...content, items: header.concat(body, footer)};
  }
  // PDF.js TextLayerBuilder's moving selection sentinel keeps Chromium's gap
  // hit-test next to the moving endpoint instead of the last glyph on the page.
  const activeTextLayers = new Map();
  let prevRange = null, releasedRange = null;
  function resetSentinel(layer, endDiv) {
    if (endDiv !== layer.lastChild) layer.append(endDiv);
    endDiv.attributeStyleMap.delete("width");
    endDiv.attributeStyleMap.delete("height");
    layer.classList.remove("selecting");
  }
  function resetTextSelection() {
    prevRange = null;
    for (const [layer, endDiv] of activeTextLayers) {
      if (layer.classList.contains("selecting")) resetSentinel(layer, endDiv);
    }
  }
  function releaseTextSelection() {
    resetTextSelection();
    // Chromium may deliver the final selectionchange *after* mouseup.
    const sel = getSelection();
    releasedRange = sel?.rangeCount && !sel.isCollapsed && pdfBody.contains(sel.anchorNode) ? sel.getRangeAt(0) : null;
  }
  function nearestTextSpan(layer, clientX, clientY) {
    let best = null, bestDist = Infinity;
    for (const span of layer.querySelectorAll("span:not(.markedContent)")) {
      const box = span.getBoundingClientRect();
      if (!box.width || !box.height) continue;
      const dy = clientY < box.top ? box.top - clientY : clientY > box.bottom ? clientY - box.bottom : 0;
      if (dy > 18) continue;
      const dx = clientX < box.left ? box.left - clientX : clientX > box.right ? clientX - box.right : 0;
      if (dx > 28) continue;
      const dist = dy * 2 + dx;
      if (dist < bestDist) {
        bestDist = dist;
        best = span;
      }
    }
    return best;
  }
  function moveSentinel(parentTextLayer, anchor, modifyStart) {
    const endDiv = activeTextLayers.get(parentTextLayer);
    if (!endDiv) return;
    parentTextLayer.classList.add("selecting");
    if (anchor === parentTextLayer || anchor === endDiv || CSS.supports("-moz-user-select", "none")) return;
    while (anchor && anchor.parentElement && anchor.parentElement !== parentTextLayer) anchor = anchor.parentElement;
    if (!anchor || anchor.parentElement !== parentTextLayer) return;
    const dimensions = parentTextLayer.attributeStyleMap;
    endDiv.attributeStyleMap.set("width", dimensions.get("width") || CSS.px(parentTextLayer.clientWidth));
    endDiv.attributeStyleMap.set("height", dimensions.get("height") || CSS.px(parentTextLayer.clientHeight));
    if ((modifyStart ? anchor.previousSibling : anchor.nextSibling) !== endDiv) {
      parentTextLayer.insertBefore(endDiv, modifyStart ? anchor : anchor.nextSibling);
    }
  }
  function trackTextSelection() {
    if (!activeTextLayers.size) return;
    const sel = window.getSelection();
    if (!sel?.rangeCount) return releaseTextSelection();
    // The first mouse move can already land in a gap. Keep the sentinel at the
    // pressed run while Chromium reports its initial, still collapsed caret.
    if (sel.isCollapsed && !reader?.drag?.layer?.contains(sel.anchorNode)) return releaseTextSelection();
    const range = sel.getRangeAt(0);
    if (range === releasedRange) return;
    const movedStart = prevRange && range.compareBoundaryPoints(Range.START_TO_START, prevRange) !== 0;
    const movedEnd = prevRange && range.compareBoundaryPoints(Range.END_TO_END, prevRange) !== 0;
    const modifyStart = !sel.isCollapsed && (movedStart !== movedEnd ? movedStart :
      sel.focusNode === range.startContainer && sel.focusOffset === range.startOffset);
    let anchor = modifyStart ? range.startContainer : range.endContainer;
    if (anchor.nodeType === Node.TEXT_NODE) anchor = anchor.parentNode;
    const parentTextLayer = anchor.closest?.(".textLayer");
    for (const [layer, end] of activeTextLayers) {
      if (layer !== parentTextLayer && layer.classList.contains("selecting")) resetSentinel(layer, end);
    }
    if (!activeTextLayers.has(parentTextLayer)) { prevRange = null; return; }
    moveSentinel(parentTextLayer, anchor, modifyStart);
    prevRange = range.cloneRange();
  }
  async function paintText(session, stage, page, viewport, paint) {
    const textContent = await (page.textContent ??= page.pdfPage.getTextContent()
      .then(content => selectableContent(content, page.pdfPage.view)));
    if (stage.layerPaint !== paint || session.scrolling) return;
    const layer = el("div", "", "textLayer lib-pdf-text");
    layer.attributeStyleMap.set("--scale-factor", String(viewport.scale));
    const textTask = new window.FireflyPdfJs.TextLayer({textContentSource: textContent, container: layer, viewport});
    paint.textTask = textTask;
    await textTask.render();
    if (stage.layerPaint !== paint || session.scrolling) return;
    const endDiv = el("div", "", "endOfContent");
    layer.append(endDiv);
    activeTextLayers.set(layer, endDiv);
    // Index once, including line breaks. The pointer-up path only needs two offsets.
    stage.textIndex = indexText(layer);
    stage.textTask = textTask;
    stage.textWidth = viewport.width;
    stage.append(layer);
    renderAbbreviations(stage);
    if (!stage.textIndex.text.trim() && session.number === Number(stage.dataset.page)) notice("本页没有可选文字，可用「AI 图表解读」读取扫描图。");
  }
  let bgContext;
  function samplePage(canvas) {
    try {
      if (!bgContext) {
        const buffer = document.createElement("canvas");
        buffer.width = 96;
        buffer.height = 128;
        bgContext = buffer.getContext("2d", {willReadFrequently: true});
      }
      bgContext.drawImage(canvas, 0, 0, 96, 128);
      const {width, height, data} = bgContext.getImageData(0, 0, 96, 128);
      return {width, height, data};
    } catch {
      // An unreadable sample should never disable the vector renderer.
      bgContext = null;
      return null;
    }
  }
  async function paintVector(session, stages, number, width, theme) {
    const stage = stages[0];
    const page = session.pages.get(number), paint = {theme};
    stage.paint = paint;
    let canvas;
    try {
      const pdfPage = await page.loadingPage;
      if (stage.paint !== paint) return;
      const base = page.baseViewport;
      if (!session.sizes[number]) {
        session.sizes[number] = base;
        page.page_width = base.width;
        page.page_height = base.height;
        sizePages(scrollPosition(), number);
        return;
      }
      const viewport = pdfPage.getViewport({scale: width / base.width});
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const outputScale = Math.min(Math.max(dpr, width < 900 ? 1.5 : 1.25), 2.0, 2400 / Math.max(viewport.width, viewport.height));
      let sourceCanvas = stages.find(target => !needsRaster(target, width, theme))?.querySelector(".lib-pdf-canvas");
      for (const target of stages) {
        if (!needsRaster(target, width, theme)) continue;
        // Swap a finished buffer, never resize the canvas the user is reading.
        canvas = el("canvas", "", "lib-pdf-canvas");
        canvas.width = sourceCanvas?.width ?? Math.round(viewport.width * outputScale);
        canvas.height = sourceCanvas?.height ?? Math.round(viewport.height * outputScale);
        const canvasContext = canvas.getContext("2d", {alpha: false});
        if (sourceCanvas) {
          canvasContext.drawImage(sourceCanvas, 0, 0);
        } else {
          paint.renderTask = pdfPage.render({canvasContext, viewport, transform: [outputScale, 0, 0, outputScale, 0, 0]});
          await paint.renderTask.promise;
          if (stage.paint !== paint || theme !== (pdfView.dataset.paperTheme || "white")) return;
          if (stages.some(target => target.dataset.translated === "true")) {
            page.bgSample = samplePage(canvas);
          } else {
            page.bgSample = null;
          }
          if (paperRgb && ["sepia", "green", "gray"].includes(theme)) {
            canvasContext.save();
            canvasContext.globalCompositeOperation = "multiply";
            canvasContext.fillStyle = `rgb(${paperRgb.join(", ")})`;
            canvasContext.fillRect(0, 0, canvas.width, canvas.height);
            canvasContext.restore();
          }
          sourceCanvas = canvas;
        }
        const old = target.querySelector(".lib-pdf-canvas");
        if (old) old.replaceWith(canvas);
        else target.prepend(canvas);
        releaseCanvas(old);
        canvas = null;
        target.drawnWidth = width;
        target.drawnTheme = theme;
        if (target.dataset.translated === "true" && page.translationLayout) syncCellBackgrounds(target, page);
      }
    } catch (error) {
      if (stage.paint === paint && error.name !== "RenderingCancelledException") fallbackVector(session, stage);
    } finally {
      releaseCanvas(canvas);
      if (stage.paint === paint) {
        stage.paint = null;
        queuePaper();
      }
    }
  }
  // Selection and links can settle even while a cold raster is still in flight.
  async function paintVectorLayers(session, stages, page, width) {
    const stage = stages[0], paint = {};
    stage.layerPaint = paint;
    try {
      const pdfPage = await page.loadingPage;
      if (stage.layerPaint !== paint || session.scrolling) return;
      const viewport = pdfPage.getViewport({scale: width / page.baseViewport.width});
      for (const target of stages) {
        if (target.linksRequested) continue;
        target.linksRequested = true;
        paintLinks(session, target, pdfPage, viewport).catch(() => {
          // A malformed annotation dictionary must not disable vector rendering.
        });
      }
      if (stage.dataset.translated === "true") return;
      if (!stage.textTask) {
        await paintText(session, stage, page, viewport, paint);
      } else if (Math.abs(stage.textWidth - width) > .001) {
        const layer = stage.querySelector(".textLayer");
        layer.attributeStyleMap.set("--scale-factor", String(viewport.scale));
        layer.attributeStyleMap.delete("scale");
        stage.textTask.update({viewport});
        stage.textWidth = viewport.width;
        renderAbbreviations(stage);
      } else if (stage.abbrPending) renderAbbreviations(stage);
    } catch {
      if (stage.layerPaint === paint) fallbackVector(session, stage);
    } finally {
      if (stage.layerPaint === paint) {
        stage.layerPaint = null;
        queuePaper();
      }
    }
  }
  function fallbackVector(session, failedStage = null) {
    // Keep the document, existing canvas and scroll position intact. A single
    // PDF.js paint error must not tear down every pane and make the reader flash.
    if (reader !== session) return;
    const stages = failedStage ? [failedStage] : session.panes
      .map(pane => pane.slots[session.number]?.firstChild).filter(Boolean);
    for (const stage of stages) {
      const textFailed = Boolean(stage.layerPaint);
      stage.paint?.renderTask?.cancel();
      stage.paint = null;
      stage.layerPaint?.textTask?.cancel();
      stage.layerPaint = null;
      if (textFailed) {
        stage.querySelector(".textLayer")?.remove();
        stage.textTask = null;
        stage.textIndex = null;
        stage.textWidth = 0;
        stage.linksRequested = false;
      }
      stage.renderErrors = (stage.renderErrors || 0) + 1;
    }
    const retry = stages[0];
    if (!retry) return;
    if (retry.renderErrors >= 3) {
      retry.renderErrors = 0;
      notice("当前页面暂时加载失败，保留已有内容，滚动后会自动重试。", true);
    }
    const delay = Math.min(250 * retry.renderErrors, 1000) || 250;
    setTimeout(() => {
      if (reader === session && retry.isConnected) queuePaper(true);
    }, delay);
  }
  function pageReady(number, page) {
    if (reader.number !== number) return;
    pdfControls();
    if (reader.engine === "image" && !page.lines.length) notice("本页没有可选文字，可用「AI 图表解读」读取扫描图。");
    if (reader.translateOnLoad === number) {
      reader.translateOnLoad = null;
      if (reader.mode !== "original" && !page.translation && !$("library-pdf-translate").disabled) translatePage();
    }
  }
  async function mountPaper(number) {
    const session = reader, {pages, sizes, lastUsed} = session;
    const word = session.engine === "docx";
    session.loading = true;
    try {
      const page = pages.get(number) || await (word ? call("getWordPage", session.id, number) :
        requestPdfPage(session.id, number, true));
      if (!page || reader !== session || session.lastUsed !== lastUsed) return;
      if (word) {
        page.raw_text = page.text || "";
        for (const block of page.blocks) block.translatable = block.kind !== "image" && !!(block.text || block.rows?.length);
      } else {
        if (!/^data:image\/(?:png|jpeg|webp);base64,/i.test(page.image_data_url) ||
            !(page.page_width > 0 && page.page_height > 0)) throw new Error("无法读取页面图像或尺寸。");
        if (page.translation && !page.translation.blocks?.some(b => b.id && b.w > 0 && b.h > 0)) page.translation = null;
      }
      // A page may have left the render cache while its translation was running.
      page.translation = session.busy.get(number)?.partial || page.translation;
      if (session.number !== number && !session.panes.some(p => p.near.has(number))) return;
      pages.delete(number);
      pages.set(number, page);
      if (pages.size > pageLimit) {
        const keys = [...pages.keys()];
        pages.delete(keys.find(n => n !== number && !session.mounted.has(n)) ?? keys[0]);
      }
      if (session.drag) return;
      if (word) {
        session.mounted.add(number);
        paintWordPage(number, page);
        pageReady(number, page);
        return;
      }
      if (!sizes[number]) {
        sizes[number] = {width: page.page_width, height: page.page_height};
        sizePages(scrollPosition(), number);
      }
      session.mounted.add(number);
      for (const pane of session.panes) {
        const slot = pane.slots[number];
        if (!slot.firstChild) pageStage(slot, page, pane.translated);
      }
      renderMarks(number);
      if (session.flash?.number === number) flashMark();
      pageReady(number, page);
    } catch (error) {
      if (reader !== session || session.lastUsed !== lastUsed) return;
      pages.delete(number);
      session.mounted.add(number);
      for (const pane of session.panes) {
        pane.slots[number].replaceChildren(el("p", error.message, "lib-error"), button("重试", () => {
          for (const p of session.panes) p.slots[number].replaceChildren();
          queuePaper();
        }));
      }
    } finally {
      session.loading = false;
      if (reader === session) queuePaper();
    }
  }

  function wordTable(rows, header) {
    const wrap = el("div", "", "lib-word-table-wrap"), table = el("table", "", "lib-word-table");
    const body = el("tbody");
    rows.forEach((cells, i) => {
      const heading = header && i === 0, row = el("tr");
      for (const text of cells) {
        const cell = appendScientificText(el(heading ? "th" : "td"), text);
        if (heading) cell.scope = "col";
        wrapAbbreviations(cell);
        row.append(cell);
      }
      if (heading) table.createTHead().append(row);
      else body.append(row);
    });
    table.append(body);
    wrap.append(table);
    return wrap;
  }
  function wordContent(block, translated) {
    if (block.kind === "table") {
      const rows = translated ? translated.rows_zh : block.rows;
      if (rows?.length) return wordTable(rows, block.has_header);
      // Large tables may arrive as pipe-separated text rather than rows_zh.
      if (translated?.translation?.includes("|")) {
        const lines = translated.translation.trim().split(/\r?\n/).map(line => line.split("|").map(cell => cell.trim()));
        if (lines.length === block.rows.length && lines.every((row, i) => row.length === block.rows[i].length)) {
          return wordTable(lines, block.has_header);
        }
      }
    }
    const tag = block.kind === "heading" ? `h${clamp(block.level || 1, 1, 4)}` : "p";
    const node = el(tag, "", "lib-word-text");
    if (translated) appendTranslation(node, translated.translation);
    else if (block.runs?.length) {
      for (const run of block.runs) {
        let parent = node;
        for (const [key, tag] of [["bold", "strong"], ["italic", "em"], ["sup", "sup"], ["sub", "sub"]]) {
          if (!run[key]) continue;
          const child = el(tag);
          parent.append(child);
          parent = child;
        }
        parent.append(run.text);
      }
    } else node.textContent = block.text || "";
    wrapAbbreviations(node);
    return node;
  }
  function wordBlock(block, translation) {
    const group = el("div", "", "lib-word-block");
    group.dataset.block = block.id;
    group.dataset.kind = block.kind;
    group.dataset.align = block.align || "left";
    const hasTranslation = translation?.translation || translation?.rows_zh?.length;
    if (reader.mode !== "translated" || !hasTranslation) group.append(wordContent(block));
    if (reader.mode !== "original" && hasTranslation) {
      const translated = wordContent(block, translation);
      translated.lang = "zh-CN";
      if (reader.mode === "bilingual") translated.classList.add("lib-word-trans");
      group.append(translated);
    }
    return group;
  }
  const readerImageUrl = /^data:image\/(?:png|jpeg|gif|webp);base64,/i;
  function wordFigure(block, number, caption, translations) {
    const figure = el("figure", "", "lib-word-figure"), legend = el("figcaption");
    figure.dataset.figureId = block.figure_id;
    if (caption) legend.append(wordBlock(caption, translations.get(caption.id)));
    else legend.textContent = block.caption || block.label || "插图";
    if (readerImageUrl.test(block.data_url)) {
      const image = el("img", "", "lib-word-img");
      image.alt = block.label || block.caption || "Word 插图";
      if (block.width > 0 && block.height > 0) {
        image.width = block.width;
        image.height = block.height;
      }
      image.src = block.data_url;
      const show = () => openFigure(number, {...block, caption_block_id: caption?.id});
      image.addEventListener("click", show);
      const tools = el("div", "", "lib-row lib-word-tools");
      tools.append(button("放大查看", show, "", "zoom"), button("向 AI 提问", () => {
        show();
        figureInput.focus();
      }));
      figure.append(image, tools);
    } else figure.append(el("p", "无法显示内嵌图片。", "lib-error"));
    figure.append(legend);
    return figure;
  }
  function renderWordPage(slot, page) {
    const {blocks, page_number: number, translation} = page;
    const translations = new Map((translation?.blocks || []).map(block => [block.id, block]));
    const header = el("header", "", "lib-word-header");
    const state = translation?.partial ? "翻译中…" : translation ? ["已翻译", translation.model_label].filter(Boolean).join(" · ") :
      reader.mode === "original" ? "未翻译" : "本页暂显原文，可点击「翻译本页」";
    header.append(el("span", `第 ${number} / ${reader.info.page_count} 页`), el("span", state));
    const content = document.createDocumentFragment();
    content.append(header);
    // The bridge retains caption runs as a separate block. Place them in the figure exactly once.
    const captions = new Map(), paired = new Set();
    blocks.forEach((block, i) => {
      if (block.kind !== "image" || !block.caption) return;
      const caption = [blocks[i + 1], blocks[i - 1]].find(b => b?.kind === "caption" && b.text.trim() === block.caption);
      if (caption && !paired.has(caption)) {
        captions.set(block, caption);
        paired.add(caption);
      }
    });
    for (const block of blocks) {
      if (paired.has(block)) continue;
      if (block.kind === "image") content.append(wordFigure(block, number, captions.get(block), translations));
      else content.append(wordBlock(block, translations.get(block.id)));
    }
    slot.replaceChildren(content);
  }
  function paintWordPage(number, page) {
    const slot = reader.panes[0].slots[number], position = scrollPosition();
    renderWordPage(slot, page);
    // A logical page can grow significantly when a table or a bilingual block arrives.
    restorePosition(position);
  }

  function place(node, rect) {
    const css = node.attributeStyleMap;
    css.set("left", CSS.percent(rect.x * 100));
    css.set("top", CSS.percent(rect.y * 100));
    css.set("width", CSS.percent(rect.w * 100));
    css.set("height", CSS.percent(rect.h * 100));
    return node;
  }
  function paperRect({x, y, w, h}, bleedX, bleedY = bleedX, neighbors = []) {
    if (Array.isArray(bleedY)) {
      neighbors = bleedY;
      bleedY = bleedX;
    }
    let left = clamp(x - bleedX), top = clamp(y - bleedY);
    let right = clamp(x + w + bleedX), bottom = clamp(y + h + bleedY);
    // Share a narrow gutter between the two masks, even before both translations arrive.
    for (const other of neighbors) {
      const endX = other.x + other.w, endY = other.y + other.h;
      if (other.x < x + w + 2 * bleedX && endX > x - 2 * bleedX) {
        if (endY <= y) top = Math.max(top, (endY + y) / 2);
        if (other.y >= y + h) bottom = Math.min(bottom, (y + h + other.y) / 2);
      }
      if (other.y < y + h + 2 * bleedY && endY > y - 2 * bleedY) {
        if (endX <= x) left = Math.max(left, (endX + x) / 2);
        if (other.x >= x + w) right = Math.min(right, (x + w + other.x) / 2);
      }
    }
    return {x: left, y: top, w: right - left, h: bottom - top};
  }
  function maskRect(rect, neighbors) {
    const mask = paperRect(rect, .002, clamp(rect.h * .14, .0028, .0045), neighbors);
    // Publisher rules often sit directly below the last line of the imprint.
    if (/^(?:©|ISSN\b)/i.test(rect.text || "")) {
      mask.h = Math.min(mask.h, rect.y + rect.h - mask.y);
    }
    return mask;
  }
  function luminance(rgb) {
    const [r, g, b] = rgb.map(value => {
      const c = value / 255;
      return c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4;
    });
    return .2126 * r + .7152 * g + .0722 * b;
  }
  function sampleCellBg(stage, rect, page) {
    if (!rect || !paperRgb || pdfView.dataset.paperTheme === "night") return null;
    if (!page?.bgSample && page) {
      const canvas = stage.querySelector(".lib-pdf-canvas");
      if (canvas && canvas.width > 0 && canvas.height > 0 && (pdfView.dataset.paperTheme || "white") === "white") {
        page.bgSample = samplePage(canvas);
      }
    }
    if (!page?.bgSample) return null;
    const {width, height, data} = page.bgSample;
    // Normalized mask corners can share a row or column in the small uncoloured sample.
    const left = clamp(Math.floor(rect.x * width), 0, width - 1);
    const right = clamp(Math.ceil((rect.x + rect.w) * width) - 1, left, width - 1);
    const top = clamp(Math.floor(rect.y * height), 0, height - 1);
    const bottom = clamp(Math.ceil((rect.y + rect.h) * height) - 1, top, height - 1);
    const a = (top * width + left) * 4, b = (top * width + right) * 4;
    const c = (bottom * width + left) * 4, d = (bottom * width + right) * 4;
    const rgb = [];
    let sum = 0;
    for (let i = 0; i < 3; i++) {
      const p = data[a + i], q = data[b + i], r = data[c + i], s = data[d + i];
      if (Math.max(p, q, r, s) - Math.min(p, q, r, s) > 18) return null;
      const channel = (p + q + r + s) / 4;
      sum += channel;
      rgb.push(Math.round(channel * paperRgb[i] / 255));
    }
    if (sum <= 155 * 3 || sum >= 248 * 3 || (luminance(rgb) + .05) / (inkLuminance + .05) < 4.5) return null;
    return `rgb(${rgb.join(", ")})`;
  }
  function cellBackground(stage, node, rect, page) {
    const color = sampleCellBg(stage, rect, page);
    const paint = target => {
      if (color) target.attributeStyleMap.set("background-color", color);
      else target.attributeStyleMap.delete("background-color");
    };
    if (node.classList.contains("lib-masked")) {
      for (const mask of node.parentElement.querySelectorAll(".lib-pdf-paper")) paint(mask);
      if (!node.classList.contains("lib-single-line")) return;
    }
    paint(node);
  }
  function syncCellBackgrounds(stage, page) {
    if (!page?.overlayRects) return;
    for (const node of stage.querySelectorAll(".lib-pdf-trans-block")) {
      cellBackground(stage, node, page.overlayRects.get(node.dataset.block), page);
    }
  }
  function bodyMetrics(blocks, height) {
    const paragraphs = blocks.filter(b => b.kind === "paragraph");
    const wide = paragraphs.filter(b => b.w >= .25);
    const columns = wide.length ? wide : paragraphs;
    const sizes = columns.map(b => b.font_size_norm).filter(n => n > 0).sort((a, b) => a - b);
    const mid = Math.floor(sizes.length / 2);
    const norm = !sizes.length ? 14 / (height * 1.06) :
      sizes.length % 2 ? sizes[mid] : (sizes[mid - 1] + sizes[mid]) / 2;
    return {columns, norm, size: clamp(norm * height * 1.06, 11.5, 19.5)};
  }
  function compactBlock(block) {
    return block.kind === "table" || block.kind === "figure_label";
  }
  function singleLine(block) {
    if (block.vertical) return false;
    return (block.text?.length || 0) <= 120 &&
      (block.line_rects?.length === 1 || block.h <= (block.font_size_norm || .012) * 1.45);
  }
  function translationSize(block, height, {size: bodySize, norm}) {
    if (block.kind === "heading") {
      const ratio = (block.font_size_norm || norm) / norm;
      if (block.line_rects?.length > 1 && block.y < .35 && ratio >= 1.3) {
        return clamp(block.font_size_norm * height * 1.04, bodySize * 1.35, bodySize * 2.1);
      }
      return bodySize * (ratio <= 1.25 ? clamp(ratio * 1.09, 1.06, 1.14) : clamp(ratio, 1.35, 1.72));
    }
    if (block.kind === "figure_caption") return Math.max(10.5, bodySize * .90);
    if (compactBlock(block)) return clamp((block.font_size_norm || .01) * height * .98, 9.5, bodySize * .92);
    const original = block.font_size_norm * height;
    if (original > 0 && original < bodySize * .82) return Math.max(10, original * 1.08);
    return block.w < .30 ? Math.max(10, bodySize * .90) : bodySize;
  }
  let titleSegmenter;
  function appendTitle(node, cover) {
    node.lang = "zh-CN";
    if (!Intl.Segmenter || !/^[\u3400-\u9fff]{8,}$/.test(cover)) {
      appendTranslation(node, cover);
      return;
    }
    // Keep Chinese words intact while the browser balances the title lines.
    titleSegmenter ??= new Intl.Segmenter("zh", {granularity: "word"});
    // The default word segmenter often splits place names and compound terms.
    const terms = /(青藏高原|多年冻土|热融滑塌|热融冲沟|土壤有机碳|土壤属性|无人机影像|数字制图)/g;
    for (const [index, part] of cover.split(terms).entries()) {
      if (index % 2) node.append(el("span", part, "lib-title-word"));
      else for (const {segment} of titleSegmenter.segment(part)) {
        node.append(el("span", segment, "lib-title-word"));
      }
    }
  }
  function appendTranslation(node, cover) {
    const prefix = cover.match(/^(?:摘要|简明摘要|通俗(?:语言)?摘要|要点|关键点|Abstract)(?:\s*[:：]|\s+)/i)?.[0];
    if (prefix) node.append(el("strong", prefix, "lib-pdf-runin"));
    const text = cover.slice(prefix?.length || 0);
    let start = 0;
    for (const match of text.matchAll(inlineFormula)) {
      const source = normalizeDegrees((match[2] || match[3]).trim());
      if (!source || (match[1] === "$" && /^\d/.test(source) && !/[\\^_=°]/.test(source))) continue;
      appendScientificText(node, text.slice(start, match.index));
      const temp = el("div");
      window.fireflyMarkdown?.render(temp, `\\(${source}\\)`);
      const math = temp.querySelector(".md-math") || simpleMath(source);
      node.append(...math.childNodes);
      start = match.index + match[0].length;
    }
    appendScientificText(node, text.slice(start));
  }
  // Use a fixed paper coordinate system. Only the stage is scaled at zoom/resize time.
  function textLayer(page, height) {
    const layer = el("div", "", "lib-pdf-text-layer");
    page.lines.forEach((line, index) => {
      const span = place(el("span", line.text, "lib-pdf-line"), line);
      span.dataset.line = index;
      span.attributeStyleMap.set("font-size", CSS.px(line.h * height));
      span.attributeStyleMap.set("width", "max-content");
      layer.append(span);
    });
    return layer;
  }
  function freeSpace(rect, rects, height) {
    // Normalized coordinates; gaps are measured on the unscaled 1200px paper.
    let availTop = 3 / height, availBottom = 1 - 4 / height, availRight = 1 - 6 / paperWidth;
    for (const other of rects.values()) {
      if (other === rect) continue;
      if (other.y < rect.y + rect.h && other.y + other.h > rect.y && other.x >= rect.x + rect.w - 1e-8) {
        availRight = Math.min(availRight, other.x - 6 / paperWidth);
      }
      if (other.x < rect.x + rect.w && other.x + other.w > rect.x) {
        if (other.y > rect.y) availBottom = Math.min(availBottom, other.y - 4 / height);
        else availTop = Math.max(availTop, other.y + other.h + 3 / height);
      }
    }
    return {availTop, availBottom, availRight};
  }
  const numberedHeading = text => /^\s*\d+(?:\.\d+)*\.?(?:\s|(?=[\u3400-\u9fff]))/.test(text);
  function translationLayout(page, height) {
    const body = bodyMetrics(page.blocks, height);
    const rects = new Map(page.blocks.map(block => {
      const rect = page.overlayRects.get(block.id);
      const centered = block.kind === "figure_label" || (block.align === "center" &&
        (block.kind !== "heading" || !numberedHeading(block.text)));
      return [block.id, {...rect, size: translationSize(block, height, body), single: singleLine(block), centered}];
    }));
    // Reserve headings first, even when translations arrive out of order. Later blocks
    // see the widened and raised masks, so two neighbors never claim the same gap.
    for (const block of page.blocks) {
      if (block.kind !== "heading" || !block.translatable) continue;
      const rect = rects.get(block.id);
      const column = body.columns.filter(b => Math.abs(b.x - block.x) < .035)
        .sort((a, b) => Math.abs(a.y - block.y) - Math.abs(b.y - block.y))[0];
      if (!rect.centered && block.h * height < rect.size * 2) {
        const {availRight} = freeSpace(rect, rects, height);
        const edge = column ? column.x + column.w : block.x + .35;
        rect.w = Math.max(rect.w, Math.min(edge, availRight) - rect.x);
      }
      const {availTop, availBottom} = freeSpace(rect, rects, height);
      const extra = Math.max(0, (rect.size * (rect.single ? 1.22 : 1.38) + 4) / height - rect.h);
      const down = Math.min(extra, Math.max(0, availBottom - rect.y - rect.h));
      const up = Math.min(extra - down, Math.max(0, rect.y - availTop));
      rect.y -= up;
      rect.h += up + down;
    }
    for (const block of page.blocks) {
      const rect = rects.get(block.id);
      if (!block.translatable) continue;
      if (block.vertical) {
        const targetW = Math.min(rect.size * 1.65 + 6, 28) / paperWidth;
        const extraW = Math.max(0, targetW - rect.w);
        if (extraW > 0) {
          let availLeft = 6 / paperWidth, availRight = 1 - 6 / paperWidth;
          for (const other of rects.values()) {
            if (other === rect || other.y >= rect.y + rect.h || other.y + other.h <= rect.y) continue;
            if (other.x + other.w <= rect.x + 1e-8) availLeft = Math.max(availLeft, (other.x + other.w + rect.x) / 2);
            if (other.x >= rect.x + rect.w - 1e-8) availRight = Math.min(availRight, (rect.x + rect.w + other.x) / 2);
          }
          const maxSide = 8 / paperWidth;
          const leftRoom = clamp(rect.x - availLeft - 3 / paperWidth, 0, maxSide);
          const rightRoom = clamp(availRight - rect.x - rect.w - 3 / paperWidth, 0, maxSide);
          const leftAdd = Math.min(extraW / 2, leftRoom);
          const rightAdd = Math.min(extraW - leftAdd, rightRoom);
          const leftExtra = Math.min(extraW - leftAdd - rightAdd, leftRoom - leftAdd);
          rect.x -= leftAdd + leftExtra;
          rect.w += leftAdd + leftExtra + rightAdd;
        }
        continue;
      }
      if (!rect.single || block.kind === "heading") continue;
      if (!rect.centered && rect.w * paperWidth < rect.size * 8) {
        const {availRight} = freeSpace(rect, rects, height);
        rect.w += clamp(availRight - rect.x - rect.w, 0, 4 / paperWidth);
      }
      const extra = clamp(rect.size * 1.22 + 4 - rect.h * height, 0, 4) / height;
      if (!extra) continue;
      const {availTop, availBottom} = freeSpace(rect, rects, height);
      const up = clamp(rect.y - availTop, 0, extra / 2);
      const down = clamp(availBottom - rect.y - rect.h, 0, extra - up);
      rect.y -= up;
      rect.h += up + down;
    }
    for (const block of page.blocks) {
      const rect = rects.get(block.id);
      const {availBottom} = freeSpace(rect, rects, height);
      const base = rect.h * height;
      const limit = block.kind === "heading" ? base + rect.size * 1.38 : Math.min(base * 1.12, base + 14);
      rect.maxHeight = Math.max(base, Math.min(limit, (availBottom - rect.y) * height));
    }
    return rects;
  }
  function flowParagraphs(stage, page) {
    // The masks stay on the original ink. Only adjacent prose in the same
    // column may move, keeping a separate hover target for each paragraph.
    const layer = stage.querySelector(".lib-pdf-overlay-layer");
    const height = paperWidth * page.page_height / page.page_width;
    const runs = [];
    let run = [];
    for (const [i, block] of page.blocks.entries()) {
      const node = layer.children[i]?.querySelector(".lib-indented");
      if (!node) { run = []; continue; }
      const last = run.at(-1)?.block;
      const gap = last && block.y - last.y - last.h;
      if (!last || gap < -.001 || gap > .009 || Math.abs(last.x - block.x) > .008 ||
          Math.abs(last.w - block.w) > .015 || Math.abs(last.font_size_norm - block.font_size_norm) > .002) {
        run = [];
        runs.push(run);
      }
      run.push({block, node, rect: page.translationLayout.get(block.id)});
    }
    const groups = runs.filter(rows => rows.length > 1);
    for (const rows of groups) {
      for (const {node} of rows) node.attributeStyleMap.set("height", "auto");
    }
    for (const rows of groups) {
      let next = rows[0].rect.y * height;
      for (const row of rows) {
        row.top = Math.min(next, row.rect.y * height);
        next = row.top + row.node.offsetHeight + row.rect.size * .35;
      }
    }
    for (const rows of groups) {
      for (const {node, top} of rows) node.attributeStyleMap.set("top", CSS.px(top));
    }
  }
  function fitText(stage, page) {
    const lines = [...stage.querySelectorAll(".lib-pdf-line")];
    if (lines.length) {
      // offsetWidth is local to the unscaled 1200px stage, independent of the zoom transform.
      page.lineWidths ??= lines.map(line => line.offsetWidth);
      lines.forEach((line, i) => {
        const width = page.lineWidths[i];
        if (width) line.attributeStyleMap.set("transform", `scaleX(${page.lines[i].w * paperWidth / width})`);
      });
      return;
    }
    // Parallel chunks can arrive in any order. Only measure new or changed text.
    page.fontSizes ??= new Map();
    const boxes = [];
    for (const node of stage.querySelectorAll(".lib-pdf-trans-block")) {
      if (node.fitted) continue;
      const id = node.dataset.block, text = node.textContent, cover = node.pdfCover;
      const cached = page.fontSizes.get(id);
      if (cached?.text === text && cached.cover === cover) {
        node.attributeStyleMap.set("font-size", CSS.px(cached.size));
        if (cached.height) node.attributeStyleMap.set("height", CSS.px(cached.height));
        node.fitted = true;
        continue;
      }
      const size = node.attributeStyleMap.get("font-size").value;
      boxes.push({node, id, text, cover, lo: 0, hi: size, size});
    }
    if (!boxes.length) return flowParagraphs(stage, page);
    const overflows = ({node}) => node.scrollHeight > node.clientHeight || node.scrollWidth > node.clientWidth;
    // Batch measurements before writes. Leave every fitting block at its exact target size.
    let pending = boxes.filter(overflows);
    for (const box of pending) {
      const {maxHeight} = page.translationLayout.get(box.id);
      const needed = Math.min(maxHeight, box.node.scrollHeight + 1);
      if (needed > box.node.clientHeight) box.height = needed;
    }
    for (const {node, height} of pending) {
      if (height) node.attributeStyleMap.set("height", CSS.px(height));
    }
    pending = pending.filter(overflows);
    for (let pass = 0; pending.length && pass < 9; ++pass) {
      for (const box of pending) {
        box.size = (box.lo + box.hi) / 2;
        box.node.attributeStyleMap.set("font-size", CSS.px(box.size));
      }
      for (const box of pending) {
        if (overflows(box)) box.hi = box.size;
        else box.lo = box.size;
      }
    }
    for (const box of pending) {
      box.size = box.lo;
      box.node.attributeStyleMap.set("font-size", CSS.px(box.size));
    }
    for (const {node, id, text, cover, size, height} of boxes) {
      page.fontSizes.set(id, {text, cover, size, height});
      node.fitted = true;
    }
    flowParagraphs(stage, page);
  }
  function scaleImageStage(stage, width) {
    const scale = width / paperWidth;
    stage.attributeStyleMap.set("transform", `scale(${scale})`);
    // The fallback engine scales the entire sheet. Keep the floating controls readable.
    stage.attributeStyleMap.set("--figure-action-scale", String(1 / scale));
  }
  function pageStage(slot, page, translated) {
    const frame = el("div", "", "lib-pdf-frame"), stage = el("div", "", "lib-pdf-page-stage lib-pdf-stage");
    const height = paperWidth * page.page_height / page.page_width;
    stage.dataset.page = slot.dataset.page;
    stage.dataset.translated = translated;
    stage.attributeStyleMap.set("width", CSS.px(paperWidth));
    stage.attributeStyleMap.set("height", CSS.px(height));
    scaleImageStage(stage, slot.attributeStyleMap.get("width").value);
    const image = el("img", "", "lib-pdf-page-img");
    image.src = page.image_data_url;
    image.decoding = "async";
    image.alt = `第 ${slot.dataset.page} 页${translated ? "译文" : "原文"}`;
    image.draggable = false;
    if (!translated) stage.append(textLayer(page, height));
    stage.append(overlayLayer(page, translated, height));
    drawFigures(stage, page);
    frame.append(image, stage, el("div", "", "lib-pdf-annot-layer"));
    if (!translated) frame.append(el("div", "", "lib-pdf-live-selection"));
    slot.append(frame);
    fitText(stage, page);
    if (!translated) renderAbbreviations(stage);
  }
  function overlayLayer(page, translated, height, layer = el("div", "", "lib-pdf-overlay-layer")) {
    if (!page.blocks.length) return layer;
    page.overlayRects ??= new Map(page.blocks.map(b => [b.id,
      compactBlock(b) && !singleLine(b) ? b : maskRect(b, page.blocks)]));
    if (translated) page.translationLayout ??= translationLayout(page, height);
    const translations = new Map((translated && page.translation?.blocks || []).map(b => [b.id, b]));
    for (const [index, block] of page.blocks.entries()) {
      const cover = translated && block.translatable && translations.get(block.id)?.translation?.trim() || "";
      // Formatted CO₂ and plain CO2 have identical textContent but different DOM.
      const previous = layer.children[index];
      if (previous?.pdfCover === cover) continue;
      const rect = (cover ? page.translationLayout : page.overlayRects).get(block.id);
      const node = place(el("div", "", cover ? "lib-pdf-trans-block" : "lib-pdf-block"), rect);
      let group = node;
      node.dataset.block = block.id;
      if (cover) {
        node.dataset.kind = block.kind;
        if (block.vertical) {
          node.classList.add("lib-vertical");
        } else if (rect.single) node.classList.add("lib-single-line");
        if (!block.vertical && block.kind === "paragraph" && !rect.centered && block.line_rects?.length >= 2 &&
            block.line_rects[0].x - block.x >= .010) {
          node.classList.add("lib-indented");
        }
        if (block.kind === "heading" && !rect.single) appendTitle(node, cover);
        else appendTranslation(node, cover);
        wrapAbbreviations(node);
        const compact = compactBlock(block);
        if (node.classList.contains("lib-indented") && block.w >= .30 && !block.in_figure) {
          node.classList.add("lib-masked");
          group = el("div");
          group.append(place(el("span", "", "lib-pdf-paper"), page.overlayRects.get(block.id)), node);
        } else if (compact && block.line_rects?.length) {
          node.classList.add("lib-masked");
          group = el("div");
          const neighbors = rect.single ? page.blocks : page.blocks.concat(block.line_rects);
          for (const line of block.line_rects) {
            group.append(place(el("span", "", "lib-pdf-paper"), maskRect(line, neighbors)));
          }
          group.append(node);
        }
        const {size} = rect;
        node.attributeStyleMap.set("font-size", CSS.px(size));
        if (block.kind === "heading") {
          const centered = rect.centered && !numberedHeading(cover);
          node.classList.toggle("lib-centered", centered);
          // Only paint the part of the reserved column needed by this heading.
          const base = page.overlayRects.get(block.id).w * paperWidth;
          const target = centered ? base : Math.max(base, (node.textContent.length + 1) * size * 1.05);
          node.attributeStyleMap.set("width", CSS.px(Math.min(rect.w * paperWidth, target)));
        } else if (rect.centered) node.classList.add("lib-centered");
        else if (["paragraph", "figure_caption"].includes(block.kind) && block.w >= .35 &&
                   node.textContent.length * size > block.w * paperWidth) {
          node.attributeStyleMap.set("text-align", "justify");
        }
        if (layer.parentElement) cellBackground(layer.parentElement, node, page.overlayRects.get(block.id), page);
      }
      group.pdfCover = node.pdfCover = cover;
      if (previous) previous.replaceWith(group);
      else layer.append(group);
    }
    return layer;
  }
  const a4 = {width: 595.28, height: 841.89};
  const wordPaperWidth = 880;
  function updateZoom() {
    const {zoom, fitWidth, sizes, number} = reader;
    const width = reader.engine === "docx" ? wordPaperWidth : (sizes[number] || a4).width * 96 / 72;
    reader.scale = zoom || fitWidth / width;
    $("library-pdf-zoom").textContent = `${Math.round(reader.scale * 100)}%`;
    $("library-pdf-fit").setAttribute("aria-pressed", String(!zoom));
  }
  function sizePages(position, changedPage) {
    if (!reader?.panes.length || !pdfBody.clientWidth) return;
    const {panes, sizes, zoom, info} = reader;
    const {slots, node} = panes[0];
    const fitWidth = Math.max(1, Math.min(...panes.map(p => p.node.clientWidth)) - 24);
    const resize = !!changedPage || !!position || zoom !== reader.lastZoom || (!zoom && fitWidth !== reader.fitWidth);
    const viewHeight = node.clientHeight;
    if (!resize && reader.viewHeight === viewHeight) return;
    position ??= scrollPosition();
    reader.fitWidth = fitWidth;
    reader.lastZoom = zoom;
    reader.viewHeight = viewHeight;
    if (resize && reader.engine === "pdfjs" && reader.mounted.size && !changedPage) {
      const session = reader;
      clearTimeout(session.zoomTimer);
      session.zoomTimer = setTimeout(() => {
        session.zoomTimer = 0;
        if (reader === session) queuePaper();
      }, 90);
    }
    updateZoom();
    if (reader.engine === "docx") {
      node.attributeStyleMap.set("--lib-word-zoom", String(reader.scale));
      node.attributeStyleMap.set("--lib-word-width", `${wordPaperWidth}px`);
      restorePosition(position);
      return;
    }
    const through = resize ? changedPage || info.page_count : 0;
    for (let n = changedPage || 1; n <= through; n++) {
      const size = sizes[n] || a4;
      const width = zoom ? size.width * 96 / 72 * zoom : fitWidth;
      const page = changedPage && reader.engine === "pdfjs" && reader.pages.get(n);
      if (page) page.overlayRects = page.translationLayout = page.fontSizes = null;
      for (const {slots, translated} of panes) {
        const slot = slots[n], stage = reader.mounted.has(n) && slot.querySelector(".lib-pdf-page-stage");
        slot.attributeStyleMap.set("width", CSS.px(width));
        slot.attributeStyleMap.set("height", CSS.px(width * size.height / size.width));
        if (!stage) continue;
        if (reader.engine === "pdfjs") {
          stopVector(stage);
          const overlay = stage.querySelector(".lib-pdf-overlay");
          overlay.attributeStyleMap.set("transform", `scale(${width / paperWidth})`);
          if (changedPage) {
            const height = paperWidth * size.height / size.width;
            overlay.attributeStyleMap.set("height", CSS.px(height));
            if (page && !page.waitingMetadata) {
              for (const child of overlay.children) delete child.pdfCover;
              overlayLayer(page, translated, height, overlay);
              if (translated) fitText(stage, page);
            }
          }
          if (stage.textTask) stage.querySelector(".textLayer").attributeStyleMap.set("scale", String(width / stage.textWidth));
        } else scaleImageStage(stage, width);
      }
    }
    // Even a very short landscape page at either end must be reachable by the viewport centre.
    const edge = slot => CSS.px(Math.max(12, viewHeight / 2 - slot.attributeStyleMap.get("height").value + 1));
    const first = edge(slots[1]), last = edge(slots.at(-1));
    for (const pane of panes) {
      pane.node.attributeStyleMap.set("padding-top", first);
      pane.node.attributeStyleMap.set("padding-bottom", last);
    }
    restorePosition(position);
    if (reader.engine === "pdfjs") queuePaper();
  }
  function restorePosition(position) {
    const {panes} = reader, {node, slots} = panes[0];
    const anchor = slots[position.anchor] || slots[reader.number];
    const atStart = position.atStart ?? (reader.number === 1 && !position.top);
    const top = atStart ? 0 : anchor.offsetTop - 12 + (position.top || 0) * anchor.offsetHeight;
    const left = (position.left || 0) * node.scrollWidth;
    for (const pane of panes) pane.node.scrollTo(left, top);
    trackPage();
  }
  function setMode(mode, translate = true) {
    if (translate) for (const task of reader.busy.values()) task.reveal = false;
    if (translate && mode !== "original" && reader.info) {
      const session = reader;
      call("saveTranslationAttachment", session.id, mode, session.info.page_count)
        .catch(error => { if (reader === session) notice("译文附件保存失败。" + error.message, true); });
    }
    if (mode === reader.mode || !reader.panes.length) return;
    const position = scrollPosition();
    hideCard();
    reader.mode = mode;
    if (reader.engine === "docx") {
      for (const n of reader.mounted) {
        const page = reader.pages.get(n);
        if (page) renderWordPage(reader.panes[0].slots[n], page);
      }
      restorePosition(position);
      pdfControls();
      persistTabs(true);
      return;
    }
    buildPanes(position);
    persistTabs(true);
    reader.translateOnLoad = null;
    if (translate && mode !== "original" && !reader.page?.translation) {
      if (!reader.page || reader.page.waitingMetadata) reader.translateOnLoad = reader.number;
      else if (!$("library-pdf-translate").disabled) translatePage();
    }
  }
  function applyTranslation(number, translation) {
    const page = reader.pages.get(number);
    if (!page) return;
    page.translation = translation;
    if (figureView?.number === number) showFigureCaption(figureView.rect, page);
    if (reader.number === number) pdfControls();
    if (reader.engine === "docx") {
      if (reader.mounted.has(number)) paintWordPage(number, page);
      return;
    }
    if (reader.mode === "original") return;
    const stage = reader.panes.find(p => p.translated).slots[number].querySelector(".lib-pdf-page-stage");
    if (!stage) return;
    overlayLayer(page, true, paperWidth * page.page_height / page.page_width, stage.querySelector(".lib-pdf-overlay-layer"));
    fitText(stage, page);
    renderMarks(number);
  }
  async function translatePage() {
    const session = reader, {id, busy} = session;
    const number = centrePage(), page = session.pages.get(number);
    if (!page?.blocks.some(b => b.translatable) || busy.has(number) || pdfBatches.has(id)) return;
    const previous = page.translation;
    // Match the layout translator's language filter, which also skips already-Chinese text.
    const total = page.blocks.filter(({translatable, text = ""}) => {
      if (!translatable) return false;
      if (session.engine === "docx") return true;
      const latin = text.match(/[a-zA-Z]/g)?.length || 0;
      const chinese = text.match(/[\u3400-\u9fff]/g)?.length || 0;
      return latin >= 2 && latin > 6 * chinese;
    }).length;
    const pending = {message: `正在并行翻译第 ${number} 页…`, reveal: session.mode === "original"};
    busy.set(number, pending);
    pdfControls();
    notice();
    const reveal = () => {
      if (pending.reveal && session.number === number && session.mode === "original") setMode("bilingual", false);
      pending.reveal = false;
    };
    try {
      const result = await runAi("translatePdfPage", [id, number, Boolean(previous)], event => {
        if (event.kind !== "translate_pdf_page" || event.status !== "partial" || reader !== session ||
            event.attachment_id !== id || event.page_number !== number || !event.blocks?.length) return;
        const done = event.blocks.length, model = event.model_label ? ` · ${event.model_label}` : "";
        pending.message = `正在并行翻译第 ${number} 页（已译 ${done}/${Math.max(total, done)} 块${model}）…`;
        pending.partial = {blocks: event.blocks, model_label: event.model_label, partial: true};
        applyTranslation(event.page_number, pending.partial);
        reveal();
      });
      session.translated = result.translated_pages || [...new Set([...session.translated, number])];
      if (reader !== session) return;
      applyTranslation(number, result.translation || result);
      reveal();
    } catch (error) {
      if (reader !== session) return;
      if (pending.partial) applyTranslation(number, previous);
      notice(`第 ${number} 页：${error.message}`, true);
    } finally {
      busy.delete(number);
      if (reader === session) pdfControls();
    }
  }
  function setRange(visible, all = false) {
    delete rangeForm.dataset.resume;
    rangeForm.hidden = !visible;
    $("library-pdf-batch").setAttribute("aria-expanded", String(visible));
    if (!visible) return;
    const {first, last} = rangeForm.elements;
    first.max = last.max = reader.info.page_count;
    first.value = all ? 1 : reader.number;
    last.value = all ? reader.info.page_count : Math.min(reader.number + 4, reader.info.page_count);
  }
  async function refreshTranslation(id, number) {
    const page = reader?.pages.get(number);
    if (!page || reader.id !== id) return;
    if (page.refreshing) return page.refreshing;
    const request = reader.engine === "docx" ? call("getWordPage", id, number) : requestPdfPage(id, number, false);
    page.refreshing = request.then(data => {
      if (reader?.pages.get(number) !== page || !data?.translation) return;
      applyTranslation(number, data.translation);
    }).finally(() => { page.refreshing = null; });
    return page.refreshing;
  }
  async function batchPages() {
    const {id} = reader;
    const {first, last, force} = rangeForm.elements;
    let start = first.valueAsNumber;
    const end = last.valueAsNumber, overwrite = force.checked;
    if (start > end) throw new Error("结束页不能小于起始页。");
    if (pdfBatches.has(id)) return;
    // Older saved pages can still be read in the attachment even if their layout hash changed.
    const saved = new Set(!overwrite && rangeForm.dataset.resume === id ? reader.translated : []);
    const batch = {total: end - start + 1, done: 0, cached: 0, failed: 0, stopping: false};
    pdfBatches.set(id, batch);
    setRange(false);
    pdfControls();
    notice();
    try {
      // The bridge prepares at most 30 pages per task. Continue from its acknowledged range.
      while (start <= end && !batch.stopping) {
        if (saved.has(start)) {
          batch.cached++;
          batch.done++;
          start++;
          continue;
        }
        const {done, cached, failed} = batch;
        let through = start;
        while (through < end && through < start + 29 && !saved.has(through + 1)) through++;
        const update = event => {
          if (event.end_page) through = event.end_page;
          batch.task = event.task_id;
          if (event.done != null) batch.done = done + event.done;
          else if (event.status === "done") batch.done = done + through - start + 1;
          if (event.cached != null) batch.cached = cached + event.cached;
          if (event.failed != null) batch.failed = failed + event.failed;
          const session = readerTabs.get(id);
          if (session && event.translated_pages) session.translated = event.translated_pages;
          if (reader?.id !== id) return;
          pdfControls();
        };
        const result = await runAi("batchTranslatePdfPages", [id, start, through, overwrite], event => {
          update(event);
          if (batch.stopping && !event.status) call("cancelAiTask", batch.task).catch(error => notice(error.message, true));
          if (event.page_number && reader?.id === id) {
            refreshTranslation(id, event.page_number).catch(error => notice(error.message, true));
          }
        });
        update(result);
        batch.task = "";
        if (result.status === "cancelled") batch.stopping = true;
        if (reader?.id === id && reader.number >= start && reader.number <= through && !reader.page?.translation) {
          await refreshTranslation(id, reader.number);
        }
        start = through + 1;
      }
      if (reader?.id === id) notice(`${batch.stopping ? "已停止" : "翻译完成"} · ${batch.done}/${batch.total} 页，缓存 ${batch.cached} 页，失败 ${batch.failed} 页。`);
    } finally {
      pdfBatches.delete(id);
      if (reader?.id === id) pdfControls();
    }
  }

  // PDF.js can split one word across several spans, as can sub/sup in a translation.
  // Match the whole run before mapping UTF-16 offsets back to individual text nodes.
  function indexText(root) {
    const offsets = new WeakMap(), runs = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    let text = "";
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        if (node.matches("br, .lib-pdf-line")) text += " ";
        else if (node.matches("code, button, abbr")) text += "\0";
      } else if (node.length && !node.parentElement.closest("code, button, abbr")) {
        offsets.set(node, text.length);
        runs.push({node, start: text.length});
        text += node.data;
      }
    }
    return {text, offsets, runs};
  }
  // Match the scanner's PDF dash variants without changing any text offsets.
  const foldDashes = value => value.replace(/[‐‑‒–−]/g, "-");
  const cleanAbbr = value => foldDashes(value.trim()).replace(/\s+/g, " ");
  const sameAbbr = (a, b) => cleanAbbr(a).toLowerCase() === cleanAbbr(b).toLowerCase();
  const literalPattern = value => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/ /g, "\\s+");
  function setGlossary(session, terms) {
    session.glossary = session.info.glossary = terms;
    session.termsByAbbr = new Map(terms.map(term => [cleanAbbr(term.abbr), term]));
    const keys = [...session.termsByAbbr.keys()].filter(Boolean).sort((a, b) => b.length - a.length);
    const patterns = keys.map(key => literalPattern(key) + (/[A-Z]/.test(key) && !key.endsWith("s") ? "s?" : ""));
    session.abbrPattern = patterns.length ? new RegExp(`(?<![a-zA-Z0-9])(?:${patterns.join("|")})(?![a-zA-Z0-9])`, "g") : null;
  }
  function* abbreviationParts({text, runs}) {
    let i = 0;
    for (const match of foldDashes(text).matchAll(reader.abbrPattern)) {
      const key = cleanAbbr(match[0]);
      const term = reader.termsByAbbr.get(key) || reader.termsByAbbr.get(key.slice(0, -1));
      const end = match.index + match[0].length;
      while (i < runs.length && runs[i].start + runs[i].node.length <= match.index) i++;
      for (let j = i; j < runs.length && runs[j].start < end; j++) {
        const {node, start} = runs[j];
        yield {node, term, from: Math.max(0, match.index - start), to: Math.min(node.length, end - start)};
      }
    }
  }
  function renderAbbreviations(stage, force = false) {
    if (!force && reader.engine === "pdfjs" && reader.scrolling) {
      stage.abbrPending = true;
      return;
    }
    stage.abbrPending = false;
    let layer = stage.querySelector(".lib-pdf-abbr-layer");
    if (!layer) {
      layer = el("div", "", "lib-pdf-abbr-layer");
      layer.setAttribute("aria-hidden", "true");
      stage.append(layer);
    }
    const hits = stage.abbrHits = [];
    if (reader.abbrPattern) {
      const index = stage.textIndex || indexText(stage.querySelector(".lib-pdf-text-layer"));
      const range = new Range();
      let bounds;
      for (const {node, term, from, to} of abbreviationParts(index)) {
        bounds ??= stage.getBoundingClientRect();
        range.setStart(node, from);
        range.setEnd(node, to);
        for (const rect of selectionRects(range, bounds)) hits.push({abbr: term.abbr, term, ...rect});
      }
    }
    layer.replaceChildren(...hits.map(hit => {
      const bar = place(el("span", "", "lib-pdf-abbr-mark"), hit);
      bar.dataset.abbr = hit.abbr;
      return bar;
    }));
  }
  function wrapAbbreviations(block) {
    const old = block.querySelectorAll("abbr.lib-abbr-hit");
    for (const hit of old) hit.replaceWith(...hit.childNodes);
    if (old.length) block.normalize();
    if (!reader.abbrPattern) return;
    // Work right to left so earlier offsets in the same text node remain valid.
    for (const {node, term, from, to} of [...abbreviationParts(indexText(block))].reverse()) {
      const hit = el("abbr", node.substringData(from, to - from), "lib-abbr-hit");
      hit.dataset.abbr = term.abbr;
      const tail = node.splitText(to);
      node.deleteData(from, to - from);
      tail.before(hit);
    }
  }
  function updateGlossary(itemId, terms) {
    for (const tab of readerTabs.values()) {
      if (tab.info?.item_id === itemId) setGlossary(tab, terms);
    }
    if (reader?.info?.item_id !== itemId) return;
    clearHover(true);
    for (const block of pdfBody.querySelectorAll(".lib-word-text, .lib-word-table :is(th, td)")) wrapAbbreviations(block);
    for (const stage of pdfBody.querySelectorAll(".lib-pdf-page-stage")) {
      if (stage.dataset.translated === "true") {
        for (const block of stage.querySelectorAll(".lib-pdf-trans-block")) wrapAbbreviations(block);
        renderMarks(Number(stage.dataset.page));
      } else if (stage.textIndex || stage.querySelector(".lib-pdf-text-layer")) renderAbbreviations(stage, true);
    }
    drawGlossary();
  }
  function translatedRects(stage, page, ranges) {
    // Remeasure the selected glyphs after fitting, zooming or adding glossary spans.
    const bounds = stage.getBoundingClientRect(), rects = [];
    for (const part of ranges) {
      const matches = page.blocks.filter(b => b.text === part.source);
      const block = matches.find(b => b.id === part.id) || (matches.length === 1 && matches[0]);
      const node = block && stage.querySelector('.lib-pdf-trans-block[data-block="' + CSS.escape(block.id) + '"]');
      if (!node) continue;
      const full = node.textContent;
      let start = Array.from(full).slice(0, part.start).join("").length;
      if (!full.startsWith(part.text, start)) {
        start = full.indexOf(part.text);
        if (start < 0 || start !== full.lastIndexOf(part.text)) continue;
      }
      const end = start + part.text.length, walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
      let offset = 0;
      while (offset < end && walk.nextNode()) {
        const text = walk.currentNode, next = offset + text.length;
        if (next > start && text.length) {
          const range = document.createRange();
          range.setStart(text, Math.max(0, start - offset));
          range.setEnd(text, Math.min(text.length, end - offset));
          rects.push(...selectionRects(range, bounds));
        }
        offset = next;
      }
    }
    return rects;
  }
  function renderMarks(number, flashId) {
    const page = reader.pages.get(number);
    if (!page) return;
    for (const {slots, translated} of reader.panes) {
      const layer = slots[number].querySelector(".lib-pdf-annot-layer");
      if (!layer) continue;
      layer.replaceChildren();
      const stage = slots[number].querySelector(".lib-pdf-page-stage");
      stage.markRects = new Map();
      const pins = slots[number].querySelector(".lib-pdf-note-pins");
      pins?.replaceChildren();
      for (const mark of page.annotations || []) {
        const rects = translated && page.translation
          ? (mark.translation ? translatedRects(stage, page, mark.translation.ranges) : [])
          : mark.rects;
        stage.markRects.set(mark.id, rects);
        rects.forEach((rect, index) => {
          const bar = place(el("span", "", "lib-pdf-mark"), rect);
          bar.dataset.annotation = mark.id;
          bar.dataset.color = mark.color;
          if (index === rects.length - 1 && mark.note) {
            bar.classList.add("has-note");
            if (pins) {
              const pin = button("", () => editMark(mark, pins.parentElement, rect), "lib-pdf-pin", "", mark.note);
              pin.dataset.color = mark.color;
              pin.attributeStyleMap.set("left", CSS.percent((rect.x + rect.w) * 100));
              pin.attributeStyleMap.set("top", CSS.percent(rect.y * 100));
              pins.append(pin);
            }
          }
          if (mark.id === flashId) bar.classList.add("is-flashing");
          layer.append(bar);
        });
      }
    }
  }
  function hideCard() {
    const resume = reader.drag;
    resetTextSelection();
    reader.card?.stage.parentElement?.querySelector(".lib-pdf-live-selection")?.replaceChildren();
    reader.card = reader.drag = reader.pending = null;
    if (resume) queuePaper();
    clearHover(true);
    popover.hidden = true;
    popover.classList.remove("lib-selection-above", "lib-selection-below");
    popover.replaceChildren();
  }
  function positionPopup(node, x, top, bottom) {
    const bounds = pdfView.getBoundingClientRect();
    node.classList.remove("lib-selection-above", "lib-selection-below");
    node.hidden = false;
    const gap = node === preview ? 4 : 8;
    const y = top - bounds.top - node.offsetHeight - gap;
    node.attributeStyleMap.set("left", CSS.px(clamp(x - bounds.left - node.offsetWidth / 2, 4, bounds.width - node.offsetWidth - 4)));
    node.attributeStyleMap.set("top", CSS.px(clamp(y < 4 ? bottom - bounds.top + gap : y, 4, bounds.height - node.offsetHeight - 4)));
  }
  function positionCard() {
    const {stage, rect, data} = reader.card;
    const box = stage.getBoundingClientRect();
    const x = box.left + (rect.x + rect.w / 2) * box.width;
    const pane = stage.closest(".lib-pdf-pane").getBoundingClientRect();
    const y = box.top + rect.y * box.height, last = data?.rects.at(-1) || rect;
    const bottom = box.top + (last.y + last.h) * box.height;
    if (bottom < pane.top || y > pane.bottom) {
      popover.hidden = true;
      return;
    }
    positionPopup(popover, x, Math.max(y, pane.top), bottom);
  }
  function palette(action, current) {
    const row = el("div", "", "lib-row lib-palette");
    for (const [color, label] of Object.entries(colors)) {
      const dot = button("", () => action(color), "lib-swatch", "", `${label}色高亮`);
      dot.dataset.color = color;
      dot.setAttribute("aria-pressed", String(current === color));
      row.append(dot);
    }
    return row;
  }
  async function saveMark(data, card, edit = false) {
    if (card.saving) return;
    card.saving = true;
    const number = Number(card.stage.dataset.page), page = reader.pages.get(number);
    const {annotation} = await call("savePdfAnnotation", JSON.stringify(data)).finally(() => { card.saving = false; });
    if (!page || reader?.pages.get(number) !== page) return;
    page.annotations = [...(page.annotations || []).filter(mark => mark.id !== annotation.id), annotation];
    renderMarks(number);
    if (data.translation && annotation.translation?.ranges.some(r => r.alignment === "block")) {
      notice("中英文断句不同，已同步标记对应英文段落。");
    }
    if (reader.tab === "notes") listNotes();
    if (reader.card !== card) return;
    window.getSelection().removeAllRanges();
    if (edit) editMark(annotation, card.stage, card.rect);
    else hideCard();
  }
  function editMark(mark, stage, rect) {
    hideCard();
    const card = {stage, rect, mark};
    reader.card = card;
    const note = el("textarea");
    note.placeholder = "写下批注…";
    note.setAttribute("aria-label", "编辑批注");
    note.rows = 3;
    note.value = mark.note;
    const row = el("div", "", "lib-row lib-wrap");
    const save = color => saveMark({id: mark.id, color, note: note.value.trim()}, card);
    row.append(palette(save, mark.color), button("问 AI", () => askQuote(mark.quote_text, mark.page_number)),
      button("删除", async () => {
        const number = mark.page_number, page = reader.pages.get(number);
        const result = await call("deletePdfAnnotation", mark.id);
        if (!page || reader?.pages.get(number) !== page || !result.deleted) return;
        page.annotations = page.annotations.filter(a => a.id !== mark.id);
        renderMarks(number);
        if (reader.card === card) hideCard();
        if (reader.tab === "notes") listNotes();
      }, "lib-danger"), button("保存", () => save(mark.color), "lib-primary"));
    popover.replaceChildren(clip(mark.quote_text), note, row);
    if (mark.translation) popover.prepend(clip(mark.translation.quote));
    positionCard();
    note.focus({preventScroll: true});
  }
  async function listNotes() {
    const session = reader, token = ++session.notesRequest;
    try {
      const {annotations} = await call("listPdfAnnotations", session.id, 0);
      if (reader !== session || token !== session.notesRequest) return;
      session.notes = annotations;
      drawNotes();
    } catch (error) {
      if (reader === session) notice(error.message, true);
    }
  }
  function drawNotes() {
    const list = $("library-notes-list"), search = $("library-note-filter").value.trim().toLowerCase();
    list.replaceChildren();
    for (const mark of reader.notes || []) {
      if (![mark.quote_text, mark.translation?.quote, mark.note, "第" + mark.page_number + "页"]
        .join(" ").toLowerCase().includes(search)) continue;
      const entry = button("", () => {
        if (reader.mode === "translated") setMode("original");
        if (pdfSide.offsetWidth > pdfView.clientWidth / 2) showAssistant(null);
        loadPage(mark.page_number, mark);
      }, "lib-note-entry", "", `跳至第 ${mark.page_number} 页`);
      entry.dataset.color = mark.color;
      entry.append(el("span", `第 ${mark.page_number} 页`, "lib-muted"), el("span", mark.quote_text));
      if (mark.translation) entry.append(el("span", mark.translation.quote));
      if (mark.note) entry.append(el("strong", mark.note));
      list.append(entry);
    }
    if (!list.childElementCount) list.append(el("p", search ? "没有匹配的标注。" : "划选原文或译文，点击颜色即可高亮。", "lib-muted"));
  }

  function definitionOnPage(abbr, text) {
    text = foldDashes(text);
    const marker = new RegExp(`[(（]\\s*${literalPattern(abbr)}\\s*[)）]`).exec(text);
    if (!marker) return "";
    // Align initials backwards, allowing internal capitals (phosphoLipid) and hyphens.
    const words = text.slice(Math.max(0, marker.index - 200), marker.index).trim()
      .match(/[\p{L}\d/-]+(?:\s+[\p{L}\d/-]+)*$/u)?.[0].split(/\s+/).slice(-8) || [];
    const key = abbr.replace(/[^A-Z]/g, "").toLowerCase();
    let k = key.length - 1;
    for (let i = words.length - 1; i >= 0 && k >= 0; i--) {
      const word = words[i].toLowerCase();
      for (let j = word.length - 1; j >= 0; j--) {
        if (word[j] !== key[k] || (!k && j)) continue;
        if (--k < 0) return words.slice(i).join(" ");
      }
    }
    return words.length === 1 ? words[0] : "";
  }
  function closeGlossaryEditor() {
    glossaryEditor.replaceChildren();
    $("library-glossary-add").setAttribute("aria-expanded", "false");
  }
  function openGlossaryEditor(term = {}) {
    const form = glossaryForm(term);
    glossaryEditor.replaceChildren(form);
    $("library-glossary-add").setAttribute("aria-expanded", "true");
    $("library-pdf-glossary").scrollTop = 0;
    form.elements[term.abbr ? "meaning_zh" : "abbr"].focus({preventScroll: true});
  }
  function cleanTermTranslation(raw, abbr = "") {
    let text = String(raw || "").split(/\r?\n/).map(s => s.trim()).find(Boolean) || "";
    if (!text || /^[\[{]/.test(text)) return "";
    text = text.replace(/^["'“‘《【「\s]+|["'”’》】」\s。；;,.，]+$/g, "");
    if (abbr) {
      const esc = abbr.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      text = text.replace(new RegExp(`\\s*[（(]\\s*${esc}\\s*[)）]\\s*$`, "i"), "").trim();
    }
    return text.slice(0, 120);
  }
  function glossaryForm(term, card) {
    const session = reader, form = el("form", "", "lib-glossary-form");
    if (term.id) form.dataset.termId = term.id;
    const fields = [["abbr", "缩写", 40], ["full_en", "英文全称", 500],
      ["meaning_zh", "中文含义", 500], ["note", card ? "补充说明" : "备注", 2000]];
    for (const [name, label, limit] of fields) {
      const row = el("label", label), input = el("input");
      input.name = name;
      input.maxLength = limit;
      input.required = name === "abbr";
      input.placeholder = name === "note" ? "选填" : name === "meaning_zh" ? "如：土壤有机碳" : "";
      input.value = term[name] || "";
      row.append(input);
      form.append(row);
    }
    const meaningInput = form.elements.meaning_zh;
    let meaningEdited = Boolean(term.meaning_zh), translateToken = 0;
    meaningInput.addEventListener("input", () => { meaningEdited = Boolean(meaningInput.value.trim()); });
    const aiBtn = button("AI 翻译", () => autoTranslate(true), "lib-glossary-ai", "", "用 AI 自动翻译该缩写的中文含义");
    async function autoTranslate(manual) {
      const abbr = cleanAbbr(form.elements.abbr.value);
      const fullEn = form.elements.full_en.value.trim();
      const source = fullEn ? (abbr ? `${abbr} (${fullEn})` : fullEn) : abbr;
      if (!source || !session?.info) {
        if (manual) notice("请先填写缩写或英文全称。", true);
        return;
      }
      const token = ++translateToken;
      aiBtn.disabled = true;
      aiBtn.textContent = "翻译中…";
      if (!meaningInput.value.trim()) meaningInput.placeholder = "正在自动翻译中文含义…";
      try {
        const payload = {
          text: source,
          action: "term",
          paper_title: session.info.item_title || "",
          context_text: card?.context || "",
          attachment_id: session.id,
          page_number: term.page_number || card?.data?.page_number || session.number,
        };
        const response = await runAi("translateSelection", [JSON.stringify(payload)]);
        if (!form.isConnected || reader !== session || token !== translateToken) return;
        const translated = cleanTermTranslation(response.result_text || response.answer || "", abbr);
        if (translated && (manual || (!meaningEdited && !meaningInput.value.trim()))) {
          meaningInput.value = translated;
          meaningEdited = false;
        }
      } catch (error) {
        if (manual && form.isConnected && reader === session && token === translateToken) {
          notice(error.message || "自动翻译失败，可手动填写。", true);
        }
      } finally {
        if (form.isConnected && token === translateToken) {
          aiBtn.disabled = false;
          aiBtn.textContent = "AI 翻译";
          meaningInput.placeholder = "如：土壤有机碳";
        }
      }
    }
    const close = () => {
      if (!form.isConnected) return;
      ++translateToken;
      if (card) {
        form.remove();
        positionCard();
      } else closeGlossaryEditor();
    };
    const row = el("div", "", "lib-row"), save = el("button", "保存", "lib-primary");
    save.type = "submit";
    row.append(aiBtn, button("取消", close), save);
    form.append(row);
    bind(form, async () => {
      const values = Object.fromEntries(fields.map(([name]) => [name, form.elements[name].value.trim()]));
      const abbr = cleanAbbr(values.abbr), item_id = session.info.item_id;
      if (!abbr || (!values.full_en && !values.meaning_zh)) throw new Error("请填写缩写，以及英文全称或中文含义。");
      const existing = session.glossary.find(t => sameAbbr(t.abbr, abbr));
      if (existing && existing.id !== term.id) throw new Error("该缩写已标记，请在词表中编辑。");
      const definition = card && !sameAbbr(term.abbr, abbr) ? card.data : term;
      const payload = {...values, abbr, item_id, attachment_id: definition.attachment_id || session.id,
        page_number: definition.page_number || session.number};
      const result = await call("savePdfGlossaryTerm", JSON.stringify(payload));
      // The bridge upserts by abbreviation. Only retire an old spelling after a successful rename.
      let terms = result.terms;
      if (!card && term.id && result.term.id !== term.id) {
        try { terms = (await call("deletePdfGlossaryTerm", term.id)).terms; }
        catch (error) { updateGlossary(item_id, terms); throw error; }
      }
      if (reader === session && !card) glossaryFilter.value = "";
      updateGlossary(item_id, terms);
      if (reader !== session) return;
      if (card && reader.card === card) {
        getSelection().removeAllRanges();
        hideCard();
      } else close();
      notice(`已标记缩写 ${abbr}`);
    });
    if (!term.meaning_zh && (term.full_en || term.abbr)) autoTranslate(false);
    return form;
  }
  function markSelection(card) {
    if (popover.querySelector(".lib-glossary-form")) return;
    const abbr = cleanAbbr(card.data.quote_text), number = card.data.page_number;
    const saved = reader.glossary.find(t => sameAbbr(t.abbr, abbr));
    const candidate = reader.candidates?.find(t => sameAbbr(t.abbr, abbr));
    const pageText = reader.pages.get(number)?.raw_text || card.stage.textIndex?.text || "";
    let fullEn = definitionOnPage(abbr, pageText);
    if (!fullEn && !saved && !candidate) {
      for (const page of reader.pages.values()) {
        if (page.raw_text && (fullEn = definitionOnPage(abbr, page.raw_text))) break;
      }
    }
    const term = saved || candidate || {abbr, full_en: fullEn, page_number: number};
    const form = glossaryForm(term, card);
    popover.replaceChildren(reader.selectionTools, form);
    positionCard();
    form.elements[term.full_en ? "meaning_zh" : "full_en"].focus({preventScroll: true});
  }
  async function jumpToDefinition(term) {
    if (term.attachment_id && term.attachment_id !== reader.id) {
      const file = reader.info.siblings?.find(f => f.id === term.attachment_id && isReadable(f));
      if (!file) throw new Error("找不到定义所在的可读附件。");
      await openPdf(file);
      if (reader?.id !== file.id) return;
    }
    jumpTo(term.page_number);
  }
  function pendingTerms(session) {
    const marked = new Set(session.glossary.map(t => cleanAbbr(t.abbr).toLowerCase()));
    return (session.candidates || []).filter(t => !marked.has(cleanAbbr(t.abbr).toLowerCase()));
  }
  async function scanGlossary(session) {
    const result = await call("scanPdfAbbreviations", session.id);
    session.candidates = result.candidates;
    session.glossaryMessage = "";
    if (reader === session) glossarySuggestions.open = true;
    updateGlossary(session.info.item_id, result.existing);
  }
  function glossaryControls() {
    const job = glossaryJobs.get(reader.info?.item_id);
    const count = pendingTerms(reader).length;
    const finished = reader.candidates && !count;
    glossaryBatch.textContent = job ? (job.stopping ? "正在停止…" : "停止处理") :
      count ? `一键标记并翻译（${count}）` : "一键标记并翻译";
    glossaryBatch.disabled = job ? job.stopping : Boolean(finished || reader.scanningGlossary);
    glossaryBatch.title = job ? "停止后保留已保存的词条" : "自动扫描，翻译并保存未标记的缩写，跳过已有词条";
    $("library-glossary-scan").disabled = !!job || !!reader.scanningGlossary;
    $("library-glossary-scan").textContent = reader.scanningGlossary ? "正在扫描…" : "扫描文中缩写";
    glossaryStatus.textContent = job?.message || reader.glossaryMessage || "";
    glossaryStatus.classList.toggle("lib-error", !job && !!reader.glossaryError);
  }
  async function translateGlossary(term) {
    const session = reader, itemId = session.info.item_id;
    if (glossaryJobs.has(itemId)) return;
    const job = {message: "正在扫描文中缩写…", stopping: false};
    glossaryJobs.set(itemId, job);
    let added = 0, failed = 0;
    session.glossaryError = false;
    try {
      glossaryControls();
      if (!session.candidates) await scanGlossary(session);
      const terms = term ? [term] : pendingTerms(session);
      if (reader === session) {
        glossarySuggestions.open = true;
        drawGlossary();
      }
      for (let i = 0; i < terms.length && !job.stopping; i += 20) {
        const batch = terms.slice(i, i + 20);
        job.message = term ? `正在翻译 ${term.abbr}…` : `正在翻译，已处理 ${i} / ${terms.length} 条`;
        if (reader?.info?.item_id === itemId) glossaryControls();
        const result = await runAi("translatePdfGlossary", [JSON.stringify({
          attachment_id: session.id, terms: batch,
        })], event => {
          job.task = event.task_id;
          if (job.stopping) call("cancelAiTask", job.task).catch(error => notice(error.message, true));
        });
        job.task = "";
        added += result.added;
        failed += result.failed;
        if (reader === session && added) glossaryFilter.value = "";
        updateGlossary(itemId, result.terms);
      }
      session.glossaryError = failed > 0;
      session.glossaryMessage = terms.length ? `已标记并翻译 ${added} 条。` +
        (failed ? `${failed} 条未取得有效译名，可重试。` : "") : "没有待标记的缩写。";
    } catch (error) {
      session.glossaryError = !job.stopping;
      session.glossaryMessage = `已保存 ${added} 条。${error.message || "翻译失败，请重试。"}`;
    } finally {
      if (job.stopping) {
        session.glossaryMessage = "已停止，已保存的词条会保留。";
        try { updateGlossary(itemId, (await call("listPdfGlossary", itemId)).terms); }
        catch (error) { session.glossaryMessage = error.message; }
      }
      glossaryJobs.delete(itemId);
      if (reader?.info?.item_id === itemId) drawGlossary();
    }
  }
  function drawGlossary() {
    if (!reader?.info || !reader.glossary) return;
    glossaryControls();
    const candidates = $("library-glossary-candidates");
    candidates.replaceChildren();
    glossarySuggestions.hidden = !reader.candidates;
    if (reader.candidates) {
      for (const term of pendingTerms(reader)) {
        const row = el("div", "", "lib-row"), label = el("div");
        label.append(el("strong", term.abbr), ` · ${term.full_en} · `,
          el("span", `第 ${term.page_number} 页`, "lib-term-page"));
        const quick = button("标记并翻译", () => translateGlossary(term), "", "", `标记并翻译 ${term.abbr}`);
        quick.disabled = glossaryJobs.has(reader.info.item_id) || !!reader.scanningGlossary;
        const actions = el("div", "", "lib-term-actions");
        actions.append(button("手动标记", () => openGlossaryEditor(term)), quick);
        row.append(label, actions);
        candidates.append(row);
      }
      glossarySuggestions.querySelector("summary").textContent = candidates.childElementCount ?
        `待标记缩写 (${candidates.childElementCount})` : "未发现新的缩写";
    }
    drawGlossaryList();
  }
  function drawGlossaryList() {
    const session = reader, list = $("library-glossary-list"), filter = glossaryFilter.value.trim().toLowerCase();
    list.replaceChildren();
    for (const term of session.glossary) {
      if (![term.abbr, term.full_en, term.meaning_zh, term.note].some(v => v?.toLowerCase().includes(filter))) continue;
      const entry = el("article", "", "lib-card"), row = el("div", "", "lib-row lib-wrap");
      row.append(el("strong", term.abbr));
      if (term.page_number) row.append(button(`第 ${term.page_number} 页`, () => jumpToDefinition(term), "lib-definition-page"));
      row.append(button("编辑", () => openGlossaryEditor(term)), button("删除", async () => {
        const result = await call("deletePdfGlossaryTerm", term.id);
        if (reader === session && glossaryEditor.firstChild?.dataset.termId === term.id) closeGlossaryEditor();
        const itemId = session.info.item_id;
        updateGlossary(itemId, result.deleted ? result.terms : (await call("listPdfGlossary", itemId)).terms);
        if (reader === session && result.deleted) notice(`已删除缩写 ${term.abbr}`);
      }, "lib-danger"));
      entry.append(row);
      if (term.full_en) entry.append(el("p", term.full_en, "lib-term-en"));
      if (term.meaning_zh) entry.append(el("p", term.meaning_zh));
      if (term.note) entry.append(el("p", term.note, "lib-muted"));
      list.append(entry);
    }
    if (!list.childElementCount) list.append(el("p", filter ? "没有匹配的缩写。" :
      "划词选中缩写后点「标记缩写」，或点上方「扫描文中缩写」快速导入。", "lib-muted"));
  }

  // DOM ranges count UTF-16 units; PDF indices count Unicode characters before whitespace normalization.
  function rawIndex(line, offset, raw) {
    const count = Array.from(line.text.slice(0, offset)).length;
    let i = line.start_idx;
    while (i < line.end_idx && /\s/.test(raw[i])) i++;
    for (let n = 0; n < count && i < line.end_idx; ++n) {
      if (/\s/.test(raw[i++])) while (i < line.end_idx && /\s/.test(raw[i])) i++;
    }
    return i;
  }
  function selectionRects(range, bounds) {
    const rects = [];
    for (const box of range.getClientRects()) {
      const x = clamp((box.left - bounds.left) / bounds.width);
      const y = clamp((box.top - bounds.top) / bounds.height);
      const right = clamp((box.right - bounds.left) / bounds.width);
      const bottom = clamp((box.bottom - bounds.top) / bounds.height);
      const w = right - x, h = bottom - y;
      if (w <= 0 || h <= 0 || (w > .99 && h > .99)) continue;
      const prev = rects.at(-1);
      if (prev && Math.abs(prev.y - y) < Math.min(.008, h * .5) && Math.abs(prev.h - h) < h * .35 &&
          x <= prev.x + prev.w + .008 && right >= prev.x - .008) {
        const left = Math.min(prev.x, x), top = Math.min(prev.y, y);
        prev.w = Math.max(prev.x + prev.w, right) - left;
        prev.h = Math.max(prev.y + prev.h, bottom) - top;
        prev.x = left;
        prev.y = top;
      } else rects.push({x, y, w, h});
    }
    return rects;
  }
  function nativeSelection(sel, stage) {
    const layer = sel.anchorNode?.parentElement?.closest(".textLayer") || sel.anchorNode?.closest?.(".textLayer");
    if (!layer || !layer.contains(sel.focusNode) || !pdfBody.contains(layer)) return;
    if (stage && stage !== layer.parentElement) return;
    stage = layer.parentElement;
    if (stage.dataset.translated !== "false") return;
    const selectedText = sel.toString();
    const text = selectedText.replace(/\s+/g, " ").trim();
    if (!text) return;
    const range = sel.getRangeAt(0);
    const bounds = stage.getBoundingClientRect();
    const rects = selectionRects(range, bounds);
    if (!rects.length) return;
    const {text: full, offsets} = stage.textIndex;
    const start = offsets.has(range.startContainer) ? offsets.get(range.startContainer) + range.startOffset : Math.max(0, full.indexOf(text));
    const end = offsets.has(range.endContainer) ? offsets.get(range.endContainer) + range.endOffset : start + text.length;
    const context_text = full.slice(Math.max(0, start - 300), end + 300).replace(/\s+/g, " ").trim();
    showSelection(stage, {text, rects, context_text, selectedText}, bounds);
  }
  function wordSelection(sel, expectedStage) {
    const range = sel.getRangeAt(0);
    const blockAt = node => (node.nodeType === Node.TEXT_NODE ? node.parentElement : node).closest?.(".lib-word-block");
    const start = blockAt(range.startContainer), end = blockAt(range.endContainer);
    const stage = start?.closest(".lib-word-page");
    if (!stage || !end || !stage.contains(end) || !pdfBody.contains(stage) || (expectedStage && stage !== expectedStage)) return;
    const selectedText = sel.toString(), text = selectedText.replace(/\s+/g, " ").trim();
    if (!text) return;
    const rects = selectionRects(range, stage.getBoundingClientRect());
    if (!rects.length) return;
    const blocks = [stage.previousElementSibling, stage, stage.nextElementSibling]
      .flatMap(sheet => sheet ? [...sheet.querySelectorAll(".lib-word-block")] : []);
    const context_text = blocks.slice(Math.max(0, blocks.indexOf(start) - 1), blocks.indexOf(end) + 2)
      .map(block => block.innerText.trim()).join("\n\n");
    showSelection(stage, {text, rects, context_text, selectedText});
  }
  function translatedSelection(range, stage) {
    if (!stage.contains(range.endContainer)) return notice("请在同一页译文内划选。");
    const page = reader.pages.get(Number(stage.dataset.page)), ranges = [];
    if (!page) return;
    for (const node of stage.querySelectorAll(".lib-pdf-trans-block")) {
      if (!range.intersectsNode(node)) continue;
      const full = node.textContent, id = node.dataset.block;
      const prefix = document.createRange();
      prefix.selectNodeContents(node);
      function offset(container, index, fallback) {
        if (!node.contains(container)) return fallback;
        prefix.setEnd(container, index);
        return prefix.toString().length;
      }
      const from = offset(range.startContainer, range.startOffset, 0);
      const to = offset(range.endContainer, range.endOffset, full.length);
      const text = full.slice(from, to).trim();
      if (!text) continue;
      const start = Array.from(full.slice(0, full.indexOf(text, from))).length;
      ranges.push({id, full, text, start, source: page.blocks.find(b => b.id === id).text});
    }
    if (!ranges.length) return;
    const rects = translatedRects(stage, page, ranges);
    if (rects.length) showSelection(stage, {text: ranges.map(r => r.text).join("\n"), rects,
      context_text: ranges.map(r => r.full).join("\n"), translation: {ranges}}, stage.getBoundingClientRect());
  }
  function captureSelection(expectedStage) {
    const selection = window.getSelection();
    if (!reader || !selection || selection.isCollapsed || !selection.rangeCount || reader.card?.mark) return;
    if (reader.engine === "docx") return wordSelection(selection, expectedStage);
    const range = selection.getRangeAt(0);
    const start = range.startContainer;
    const translated = (start.nodeType === Node.TEXT_NODE ? start.parentElement : start)
      .closest?.('.lib-pdf-page-stage[data-translated="true"]');
    if (translated && pdfBody.contains(translated) && (!expectedStage || translated === expectedStage)) {
      return translatedSelection(range, translated);
    }
    if (reader.engine === "pdfjs") return nativeSelection(selection, expectedStage);
    const layer = (start.nodeType === Node.TEXT_NODE ? start.parentElement : start).closest?.(".lib-pdf-text-layer");
    if (!layer || !layer.contains(range.endContainer) || !pdfBody.contains(layer)) return;
    const stage = layer.parentElement, page = reader.pages.get(Number(stage.dataset.page));
    if (!page || (expectedStage && stage !== expectedStage)) return;
    const bounds = stage.getBoundingClientRect();
    const raw = Array.from(page.raw_text), rects = [], parts = [];
    let start_idx, end_idx;
    for (const span of layer.children) {
      const node = span.firstChild, line = page.lines[span.dataset.line];
      if (!node || !range.intersectsNode(node)) continue;
      let from = range.startContainer === node ? range.startOffset : 0;
      let to = range.endContainer === node ? range.endOffset : node.length;
      const text = node.data.slice(from, to);
      if (!text.trim()) continue;
      from += text.length - text.trimStart().length;
      to -= text.length - text.trimEnd().length;
      const part = new Range();
      part.setStart(node, from);
      part.setEnd(node, to);
      const box = part.getBoundingClientRect();
      if (!box.width || !box.height) continue;
      const x = clamp((box.left - bounds.left) / bounds.width);
      const rect = {x, y: clamp(line.y), w: clamp(box.width / bounds.width, 0, 1 - x), h: clamp(line.h)};
      const prev = rects.at(-1);
      if (prev && Math.abs(prev.y - rect.y) < rect.h * .25 && x >= prev.x && x - prev.x - prev.w < .005) {
        prev.w = Math.max(prev.w, x + rect.w - prev.x);
      } else rects.push(rect);
      start_idx ??= rawIndex(line, from, raw);
      end_idx = rawIndex(line, to, raw);
      parts.push(text.trim());
    }
    if (!rects.length) return;
    showSelection(stage, {text: parts.join("\n"), rects, start_idx, end_idx});
  }
  function pagePoint(stage, event) {
    const box = stage.getBoundingClientRect();
    return {x: clamp((event.clientX - box.left) / box.width), y: clamp((event.clientY - box.top) / box.height)};
  }
  async function finishSelection(event) {
    const session = reader, drag = session?.drag;
    if (!drag || event.button !== 0) return;
    session.drag = null;
    queuePaper();
    const {stage, x, y, clientX, clientY} = drag;
    if (!stage.isConnected) return;
    if (session.engine === "docx" || stage.dataset.translated === "true") return captureSelection(stage);
    if (session.engine === "pdfjs") {
      try { captureSelection(stage); }
      finally { releaseTextSelection(); }
      return;
    }
    if (Math.hypot(event.clientX - clientX, event.clientY - clientY) <= 4) {
      if (event.detail >= 2 || !window.getSelection().isCollapsed) captureSelection(stage);
      return;
    }
    const end = pagePoint(stage, event), number = Number(stage.dataset.page);
    session.pending = drag;
    let hit;
    if (typeof library?.resolvePdfSelection === "function") {
      try {
        hit = await call("resolvePdfSelection", session.id, number, x, y, end.x, end.y);
      } catch { /* Older bridges and pages without a native text map use the DOM range. */ }
    }
    if (reader !== session || session.pending !== drag || !stage.isConnected) return;
    session.pending = null;
    if (!hit?.text?.trim() || !hit.rects?.length) {
      captureSelection(stage);
      return;
    }
    window.getSelection().removeAllRanges();
    showSelection(stage, hit);
  }
  function selectionTools(session) {
    const row = el("div", "", "lib-row lib-wrap");
    const save = (color, edit = false) => saveMark({...session.card.data, color, note: ""}, session.card, edit);
    const glossary = button("标记缩写", () => markSelection(session.card));
    glossary.dataset.action = "glossary";
    if (session.engine !== "docx") row.append(palette(save), button("写批注", () => save("yellow", true)));
    row.append(button("翻译", () => readerResult("translate", session.card, {floatingOnly: true})), glossary,
      button("上下文翻译", () => readerResult("translate", session.card)),
      button("语境解释", () => readerResult("explain", session.card)),
      button("问 AI", () => askQuote(session.card.data.quote_text, session.card.data.page_number)));
    return row;
  }
  function showSelection(stage, {text, rects, start_idx, end_idx, context_text, selectedText = text, translation}, bounds) {
    const number = Number(stage.dataset.page), page = reader.pages.get(number);
    if (!page || !stage.isConnected) return;
    if (start_idx != null && reader.card?.stage === stage && reader.card.data?.start_idx === start_idx && reader.card.data.end_idx === end_idx) return;
    const view = bounds && pdfView.getBoundingClientRect();
    if (reader.card) hideCard();
    else clearHover(true);
    const data = {quote_text: text, rects, start_idx, end_idx, attachment_id: reader.id,
      item_id: reader.info.item_id, page_number: number};
    if (translation) data.translation = translation;
    const context = context_text?.trim() || Array.from(page.raw_text || "")
      .slice(Math.max(0, start_idx - 240), end_idx + 240).join("").replace(/\s+/g, " ").trim();
    const card = {data, stage, rect: rects[0], context};
    reader.card = card;
    const live = !bounds ? stage.parentElement?.querySelector(".lib-pdf-live-selection") : null;
    live?.replaceChildren(...rects.map(rect => place(el("span"), rect)));
    reader.selectionTools.querySelector('[data-action="glossary"]').hidden =
      !text.trim() || /[\r\n]/.test(selectedText) || Array.from(selectedText.trim()).length > 40;
    popover.replaceChildren(reader.selectionTools);
    if (translation) popover.prepend(el("div", "选颜色或写批注，同步标记英文原句或段落", "lib-muted"));
    if (!bounds) return positionCard();
    // Centre with CSS, avoiding a synchronous layout of the newly inserted toolbar.
    const rect = rects[0], x = bounds.left - view.left + (rect.x + rect.w / 2) * bounds.width;
    const top = bounds.top - view.top + rect.y * bounds.height;
    const margin = Math.min(232, view.width / 2);
    const above = top >= 85;
    popover.classList.add(above ? "lib-selection-above" : "lib-selection-below");
    popover.attributeStyleMap.set("left", CSS.px(clamp(x, margin, view.width - margin)));
    popover.attributeStyleMap.set("top", CSS.px(above ? top - 8 : Math.max(4, top + rect.h * bounds.height + 8)));
    popover.hidden = false;
  }
  function askQuote(quote, number) {
    hideCard();
    if (reader.engine === "image") window.getSelection().removeAllRanges();
    showAssistant("qa");
    const input = $("library-qa-question");
    input.value = `请结合上下文解释第 ${number} 页的这段话：\n“${quote}”\n`;
    input.focus();
  }
  function readerQuestion(question) {
    const {info} = reader;
    if (question.includes("\n本页定位：")) return question;
    const quoted = question.match(/^请结合上下文解释第 (\d+) 页的这段话：/);
    const number = quoted ? Number(quoted[1]) : reader.number;
    const page = reader.pages.get(number);
    if (!page) return question;
    return `针对 ${info.filename} 第 ${number} 页：${question}\n请注明依据的页码。\n本页定位：${page.raw_text.slice(0, 420)}`;
  }
  function addReaderResult(entry) {
    const list = $("library-pdf-results"), {id} = reader;
    if (!list.querySelector("article")) list.replaceChildren();
    list.prepend(entry);
    if (list.childElementCount > 50) list.lastChild.remove();
    readingHistory.delete(id);
    readingHistory.set(id, [...list.children]);
    if (readingHistory.size > 8) readingHistory.delete(readingHistory.keys().next().value);
    showAssistant("results");
    list.scrollTop = 0;
  }
  async function readerResult(action, card, options = {}) {
    const session = reader, {id, info} = session;
    const number = card?.data.page_number ?? centrePage();
    const figures = action === "figures";
    const label = {translate: "上下文翻译", explain: "语境解释", figures: "AI 图表解读"}[action];
    const entry = el("article", "", "lib-card");
    const result = el("div", "", "lib-answer"), status = el("p", "", "lib-muted");
    const contextLabel = action === "translate" ? "已结合上下文翻译" : "已结合上下文解释";
    const output = card && el("div", "", "lib-answer"), floating = el("div");
    result.append(pendingMessage("正在分析…"));
    if (card) floating.append(pendingMessage("正在分析…"));
    const hint = el("p", "", "lib-muted");
    const isActive = () => card && session.card === card && card.output === output;
    let streamed = "", model = "", frame = 0;
    function paint(response) {
      frame = 0;
      const text = [card?.context && contextLabel, model].filter(Boolean).join(" · ");
      status.textContent = text;
      const targets = [result];
      if (isActive()) {
        hint.textContent = text;
        targets.push(floating);
      }
      for (const target of targets) {
        renderSafeMarkdown(target, streamed, {onJumpPage: jumpTo});
        if (response) appendWebSources(target, response);
      }
      if (isActive()) positionCard();
    }
    function progress(event) {
      if (event.status !== "delta") return;
      // The bridge sends the complete draft so far, including any corrections.
      streamed = event.result_text ?? event.answer ?? streamed;
      model = event.model_label || model;
      if (!frame) frame = requestAnimationFrame(() => paint());
    }
    entry.append(el("strong", `${label} · 第 ${number} 页`));
    if (card) entry.append(el("p", card.data.quote_text, "lib-muted"));
    entry.append(result, status);
    if (!options.floatingOnly) addReaderResult(entry);
    if (figures) {
      session.figures.add(number);
      pdfControls();
    } else {
      popover.querySelector(".lib-glossary-form")?.remove();
      card.output?.remove();
      card.output = output;
      output.append(hint, floating);
      popover.append(output);
    }
    try {
      const {quote_text, start_idx, end_idx} = card?.data || {};
      const response = figures ? await runAi("translatePageFigures", [id, number], progress) :
        await runAi("translateSelection", [JSON.stringify({text: quote_text, action, paper_title: info.item_title,
          context_text: card.context, attachment_id: id, page_number: number, start_idx, end_idx})], progress);
      cancelAnimationFrame(frame);
      streamed = response.result_text || response.answer || streamed;
      model = response.model_label || model;
      paint(response);
    } catch (error) {
      cancelAnimationFrame(frame);
      result.textContent = error.message;
      if (isActive()) {
        floating.textContent = error.message;
        positionCard();
      }
    } finally {
      if (figures) session.figures.delete(number);
      if (reader === session && figures) pdfControls();
    }
  }

  function drawFigures(stage, page) {
    const layer = el("div", "", "lib-pdf-figures");
    for (const figure of page.figures || []) {
      if (![figure.x, figure.y, figure.w, figure.h].every(Number.isFinite) || figure.w <= 0 || figure.h <= 0) continue;
      const hotspot = place(el("div", "", "lib-pdf-figure-hotspot"), figure);
      hotspot.figure = figure;
      hotspot.dataset.figureId = figure.id;
      const actions = el("div", "", "lib-pdf-figure-actions");
      const control = el("button", "放大 / 问 AI");
      control.type = "button";
      control.title = `放大查看 ${figure.label || "图表"} 并向 AI 提问`;
      control.setAttribute("aria-label", control.title);
      control.prepend(icon("zoom"));
      actions.append(control);
      hotspot.append(actions);
      layer.append(hotspot);
    }
    stage.querySelector(".lib-pdf-figures")?.remove();
    stage.append(layer);
  }
  function hoverFigure(hotspot) {
    if (hoveredFigure === hotspot) return;
    hoveredFigure?.classList.remove("is-hovered");
    hoveredFigure?.closest(".lib-pdf-stage")?.classList.remove("over-figure");
    hoveredFigure = hotspot;
    hotspot?.classList.add("is-hovered");
    hotspot?.closest(".lib-pdf-stage")?.classList.add("over-figure");
  }
  function clearCrop() {
    if (!cropDrag) return;
    const {box, pointerId} = cropDrag;
    cropDrag = null;
    box.remove();
    if (pointerId != null && pdfBody.hasPointerCapture(pointerId)) pdfBody.releasePointerCapture(pointerId);
  }
  function setCropMode(active) {
    clearCrop();
    hoverFigure(null);
    if (active) {
      hideCard();
      getSelection().removeAllRanges();
    }
    pdfBody.classList.toggle("is-crop-mode", active);
    cropButton.setAttribute("aria-pressed", String(active));
    $("library-pdf-crop-hint").hidden = !active;
  }
  function startCrop(event) {
    if (event.button !== 0 || cropDrag) return;
    const stage = event.target.closest(".lib-pdf-stage");
    if (!stage) return;
    event.preventDefault();
    const start = pagePoint(stage, event);
    const box = place(el("div", "", "lib-pdf-crop-box"), {...start, w: 0, h: 0});
    stage.append(box);
    cropDrag = {stage, start, box, pointerId: event.pointerId};
    if (event.isTrusted && event.pointerId != null) pdfBody.setPointerCapture(event.pointerId);
  }
  function trackCrop(event, finish = false) {
    if (!cropDrag || cropDrag.pointerId !== event.pointerId) return;
    const {stage, start, box} = cropDrag;
    if (!stage.isConnected) return clearCrop();
    const end = pagePoint(stage, event);
    const rect = {x: Math.min(start.x, end.x), y: Math.min(start.y, end.y),
      w: Math.abs(start.x - end.x), h: Math.abs(start.y - end.y)};
    if (!finish) return place(box, rect);
    clearCrop();
    if (rect.w < .02 || rect.h < .02) return;
    setCropMode(false);
    openFigure(Number(stage.dataset.page), {...rect, label: "框选区域"});
  }

  function showFigureCaption(rect, page) {
    const caption = $("library-figure-caption"), body = caption.querySelector("div");
    const translation = rect.caption_block_id && page?.translation?.blocks?.find(b => b.id === rect.caption_block_id);
    body.replaceChildren();
    for (const text of [rect.caption, translation?.translation]) {
      if (text) body.append(appendScientificText(el("p"), text));
    }
    caption.hidden = !body.childElementCount;
  }
  function invertFigure(active) {
    const theme = pdfView.dataset.paperTheme;
    figureDialog.dataset.paperTheme = active ? "night" : theme === "night" ? "white" : theme;
    figureStage.classList.toggle("lib-night-paper", active);
    $("library-figure-invert").setAttribute("aria-pressed", String(active));
  }
  // Keep offsets in viewport pixels so the point under the wheel stays stationary.
  function layoutFigure() {
    const view = figureView;
    if (!view?.media || !figureStage.clientWidth) return;
    const w = figureStage.clientWidth, h = figureStage.clientHeight;
    if (view.fit) view.scale = Math.min(w / view.width, h / view.height, 4);
    const dx = Math.max(0, (view.width * view.scale - w) / 2);
    const dy = Math.max(0, (view.height * view.scale - h) / 2);
    view.x = clamp(view.x, -dx, dx);
    view.y = clamp(view.y, -dy, dy);
    view.media.attributeStyleMap.set("transform",
      `translate3d(${view.x}px, ${view.y}px, 0) translate(-50%, -50%) scale(${view.scale})`);
    figureStage.classList.toggle("can-pan", dx > .5 || dy > .5);
    $("library-figure-zoom-label").textContent = `${Math.round(view.scale * 100)}%`;
    $("library-figure-fit").setAttribute("aria-pressed", String(view.fit));
    $("library-figure-minus").disabled = view.scale <= .5;
    $("library-figure-plus").disabled = view.scale >= 4;
  }
  function zoomFigure(scale, event) {
    const view = figureView;
    if (!view?.media) return;
    // Fit may need less than 50%. Scrolling out there must never enlarge the image.
    if (scale != null && scale < view.scale && view.scale <= .5) return;
    view.fit = scale == null;
    if (view.fit) view.x = view.y = 0;
    else {
      const bounds = figureStage.getBoundingClientRect();
      const cx = event ? event.clientX - bounds.left - bounds.width / 2 : 0;
      const cy = event ? event.clientY - bounds.top - bounds.height / 2 : 0;
      const next = clamp(scale, .5, 4), ratio = next / view.scale;
      view.x = cx + (view.x - cx) * ratio;
      view.y = cy + (view.y - cy) * ratio;
      view.scale = next;
    }
    layoutFigure();
  }
  async function renderFigure(view) {
    const {session, number, rect} = view, {x, y, w, h} = rect;
    const loading = $("library-figure-loading");
    const active = () => figureView === view && figureDialog.open;
    if (session.engine === "pdfjs" && session.pdfDoc) {
      try {
        const page = await session.pdfDoc.getPage(number);
        if (!active()) return;
        const pagePtW = page.getViewport({scale: 1}).width;
        const scale = Math.min(4, Math.max(2.6, 2200 / (w * pagePtW)));
        const viewport = page.getViewport({scale});
        figureCanvas.width = Math.ceil(w * viewport.width);
        figureCanvas.height = Math.ceil(h * viewport.height);
        view.task = page.render({viewport, canvasContext: figureCanvas.getContext("2d", {alpha: false}),
          transform: [1, 0, 0, 1, -x * viewport.width, -y * viewport.height]});
        await view.task.promise;
        if (!active()) return;
        view.media = figureCanvas;
      } catch {
        if (!active()) return;
        releaseCanvas(figureCanvas);
      } finally { view.task = null; }
    }
    if (!view.media) {
      try {
        const url = session.engine === "docx" ? rect.data_url :
          (await call("renderPdfRegion", session.id, number, x, y, w, h)).image_data_url;
        if (!active()) return;
        if (!readerImageUrl.test(url)) throw new Error("无法读取图表图像。");
        figureImage.src = url;
        await figureImage.decode();
        if (!active()) return;
        view.media = figureImage;
      } catch (error) {
        if (active()) loading.textContent = error.message;
        return;
      }
    }
    view.width = view.media.naturalWidth || view.media.width;
    view.height = view.media.naturalHeight || view.media.height;
    loading.hidden = true;
    view.media.hidden = false;
    layoutFigure();
  }
  function openFigure(number, rect) {
    if (!reader || figureDialog.open) return;
    if (figureView) disposeFigure();
    hideCard();
    hoverFigure(null);
    const title = `${rect.label || "图表"} · 第 ${number} 页`;
    figureView = {session: reader, number, rect, title, fit: true, x: 0, y: 0, scale: 1};
    $("library-figure-title").textContent = $("library-figure-title").title = title;
    $("library-figure-loading").textContent = "正在绘制高清图表…";
    $("library-figure-loading").hidden = false;
    $("library-figure-zoom-label").textContent = "—";
    $("library-figure-fit").setAttribute("aria-pressed", "true");
    $("library-figure-caption").open = true;
    showFigureCaption(rect, reader.pages.get(number));
    invertFigure(pdfView.classList.contains("lib-night-paper"));
    figureWeb.setAttribute("aria-pressed", String(aiConfig?.settings.qa_web_search !== false));
    figureInput.value = "";
    figureMessages.replaceChildren();
    figureSync.textContent = "同步到阅读助手";
    figureSync.disabled = true;
    figureBusy(false);
    figureDialog.showModal();
    renderFigure(figureView);
  }
  function disposeFigure() {
    if (figureDialog.open) return;
    figureView?.task?.cancel();
    figureView = null;
    figureStage.classList.remove("can-pan", "is-panning");
    figureImage.hidden = figureCanvas.hidden = true;
    figureImage.removeAttribute("src");
    releaseCanvas(figureCanvas);
    figureMessages.replaceChildren();
  }
  function figureBusy(busy) {
    for (const btn of figureDialog.querySelectorAll("#library-figure-prompts button, #library-figure-send")) {
      btn.disabled = busy;
    }
    $("library-figure-send").textContent = busy ? "解答中…" : "发送提问";
  }
  function renderFigureAnswer(node, response, onJumpPage) {
    renderSafeMarkdown(node, response.answer, {onJumpPage});
    appendWebSources(node, response);
    if (response.model_label) node.append(el("p", response.model_label, "lib-muted"));
  }
  async function askFigure(question) {
    const view = figureView;
    if (!view || !question || $("library-figure-send").disabled) return;
    const {number, rect: {x, y, w, h, figure_id, label, caption = ""}} = view;
    const jumpFromFigure = page => {
      figureDialog.close();
      jumpTo(page);
    };
    const use_web_search = figureWeb.getAttribute("aria-pressed") === "true";
    const output = el("div", "", "lib-card lib-answer");
    output.append(pendingMessage("正在识别图表…"));
    const prompt = el("p", question, "lib-figure-prompt");
    figureMessages.append(prompt, output);
    figureMessages.scrollTop = figureMessages.scrollHeight;
    figureBusy(true);
    try {
      const json = JSON.stringify(view.session.engine === "docx" ? {figure_id, label, caption, use_web_search} :
        {x, y, w, h, label, caption, use_web_search});
      const response = await runAi("askPdfFigure", [view.session.id, number, json, question], event => {
        if (event.status === "delta") renderSafeMarkdown(output, event.result_text || event.answer || "", {onJumpPage: jumpFromFigure});
      });
      if (figureView !== view) return;
      if (!response.answer) throw new Error("未收到图表解答，请重试。");
      renderFigureAnswer(output, response, jumpFromFigure);
      view.latest = {question, response};
      figureSync.disabled = false;
      figureSync.textContent = "同步到阅读助手";
    } catch (error) {
      if (figureView !== view) return;
      output.classList.add("lib-error");
      output.textContent = error.message;
      if (!figureInput.value) figureInput.value = question;
    } finally {
      if (figureView === view) {
        figureBusy(false);
        figureMessages.scrollTop = prompt.offsetTop;
      }
    }
  }
  function syncFigure() {
    if (!figureView?.latest || reader !== figureView.session) return;
    const {media, width, height, title, latest: {question, response}} = figureView;
    const entry = el("article", "", "lib-card"), image = el("img", "", "lib-figure-thumb");
    image.alt = title;
    if (media) {
      const thumb = el("canvas"), ratio = Math.min(1, 640 / width, 640 / height);
      thumb.width = Math.max(1, Math.round(width * ratio));
      thumb.height = Math.max(1, Math.round(height * ratio));
      thumb.getContext("2d").drawImage(media, 0, 0, thumb.width, thumb.height);
      image.src = thumb.toDataURL();
    } else if (/^data:image\/(?:png|jpeg|webp);base64,/i.test(response.image_data_url)) {
      image.src = response.image_data_url;
    }
    const answer = el("div", "", "lib-answer");
    renderFigureAnswer(answer, response, jumpTo);
    entry.append(el("strong", title));
    if (image.src) entry.append(image);
    entry.append(el("p", question, "lib-muted"), answer);
    addReaderResult(entry);
    figureSync.disabled = true;
    figureSync.textContent = "已同步到阅读助手";
  }
  function bindFigure() {
    cropButton.addEventListener("click", () => setCropMode(!pdfBody.classList.contains("is-crop-mode")));
    figureDialog.addEventListener("close", disposeFigure);
    $("library-figure-close").addEventListener("click", () => figureDialog.close());
    $("library-figure-invert").addEventListener("click", () => invertFigure(!figureStage.classList.contains("lib-night-paper")));
    $("library-figure-fit").addEventListener("click", () => zoomFigure(null));
    $("library-figure-actual").addEventListener("click", () => zoomFigure(1));
    $("library-figure-plus").addEventListener("click", () => zoomFigure(figureView.scale * 1.25));
    $("library-figure-minus").addEventListener("click", () => zoomFigure(figureView.scale / 1.25));
    new ResizeObserver(layoutFigure).observe(figureStage);
    figureStage.addEventListener("wheel", event => {
      event.preventDefault();
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? figureStage.clientHeight : 1);
      if (delta) zoomFigure(figureView.scale * Math.exp(-clamp(delta, -150, 150) * .0015), event);
    }, {passive: false});
    figureStage.addEventListener("dblclick", event => zoomFigure(figureView.fit ? 2 : null, event));
    figureStage.addEventListener("pointerdown", event => {
      if (event.button !== 0 || !figureStage.classList.contains("can-pan")) return;
      figureStage.setPointerCapture(event.pointerId);
      figureStage.classList.add("is-panning");
      figureView.pan = {x: event.clientX - figureView.x, y: event.clientY - figureView.y};
    });
    figureStage.addEventListener("pointermove", event => {
      if (!figureView?.pan || !figureStage.hasPointerCapture(event.pointerId)) return;
      figureView.x = event.clientX - figureView.pan.x;
      figureView.y = event.clientY - figureView.pan.y;
      layoutFigure();
    });
    figureStage.addEventListener("lostpointercapture", () => {
      if (figureView) figureView.pan = null;
      figureStage.classList.remove("is-panning");
    });
    bind($("library-figure-model-btn"), () => openAi(false));
    figureWeb.addEventListener("click", () => figureWeb.setAttribute("aria-pressed", String(figureWeb.getAttribute("aria-pressed") !== "true")));
    $("library-figure-prompts").addEventListener("click", event => {
      const btn = event.target.closest("button");
      if (btn) askFigure(btn.textContent);
    });
    figureInput.addEventListener("keydown", event => {
      if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      $("library-figure-form").requestSubmit();
    });
    $("library-figure-form").addEventListener("submit", event => {
      event.preventDefault();
      const question = figureInput.value.trim();
      if (!question || $("library-figure-send").disabled) return;
      figureInput.value = "";
      askFigure(question);
    });
    figureSync.addEventListener("click", syncFigure);
  }

  function dismissReaderLayer() {
    if (!paperMenu.hidden) return setPaperMenu(false);
    if (!abbrTooltip.hidden) return clearHover(true);
    if (pdfBody.classList.contains("is-crop-mode")) return setCropMode(false);
    if (!attachmentsMenu.hidden) return setAttachments(false);
    if (reader.card || reader.pending || reader.drag || !preview.hidden) {
      hideCard();
      if (reader.engine === "image") window.getSelection().removeAllRanges();
    }
    else if (!pdfSide.hidden && reader.tab === "glossary" && glossaryEditor.firstChild) closeGlossaryEditor();
    else if (!rangeForm.hidden) setRange(false);
    else if (!outline.hidden) setOutline(false);
    else if (!pdfSide.hidden) showAssistant(null);
    else closePdf();
  }

  // Hit-test through the non-interactive ink and outline layers so dragging still selects text.
  function pageHit(event) {
    const stage = event.target.closest(".lib-pdf-page-stage");
    const page = stage && reader?.pages.get(Number(stage.dataset.page));
    if (!page) return {};
    const {x, y} = pagePoint(stage, event);
    const contains = r => x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h;
    const rectangles = a => stage.markRects?.get(a.id) ?? a.rects;
    const mark = page.annotations?.findLast(a => rectangles(a).some(contains));
    const translated = event.target.closest(".lib-pdf-trans-block");
    // Fitted translations can extend beyond the original PDF block.
    const block = reader.mode !== "original" &&
      page.blocks.find(translated ? b => b.id === translated.dataset.block : contains);
    let hotspot = event.target.closest(".lib-pdf-figure-hotspot");
    if (!hotspot && !mark && !translated && page.figures?.length && !event.target.closest(".lib-pdf-link, .lib-pdf-pin")) {
      hotspot = [...stage.querySelectorAll(".lib-pdf-figure-hotspot")].find(node => contains(node.figure));
    }
    return {stage, mark, rect: mark && rectangles(mark).find(contains), block, translated, hotspot};
  }
  const linkedBlocks = new Set();
  let hoverFrame = 0, hoverEvent, hoverSource = null;
  let previewHovered = false, previewHideTimer = 0;
  function cancelHidePreview() {
    clearTimeout(previewHideTimer);
    previewHideTimer = 0;
  }
  function scheduleHidePreview() {
    if (previewHideTimer || previewHovered || preview.hidden || preview.classList.contains("is-pinned")) return;
    previewHideTimer = setTimeout(() => clearHover(true), 220);
  }
  function clearHover(immediate = false) {
    if (!abbrTooltip.hidden) {
      abbrTooltip.hidden = true;
      abbrTooltip.anchor = null;
    }
    cancelAnimationFrame(hoverFrame);
    hoverFrame = 0;
    hoverEvent = null;
    // Keep both highlights while the pointer crosses the gap to the popup.
    if (!immediate && !preview.hidden) return scheduleHidePreview();
    cancelHidePreview();
    previewHovered = false;
    hoverSource = null;
    if (!preview.hidden) {
      preview.hidden = true;
      preview.classList.remove("is-pinned");
    }
    for (const node of linkedBlocks) node.classList.remove("is-linked");
    linkedBlocks.clear();
  }
  function hoverAbbreviation(event) {
    const stage = event.target.closest(".lib-pdf-page-stage");
    let hit = event.target.closest("abbr.lib-abbr-hit");
    if (!hit && stage?.abbrHits?.length) {
      const {x, y} = pagePoint(stage, event);
      hit = stage.abbrHits.find(r => x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h);
    }
    if (!hit || document.querySelector("dialog[open]")) return false;
    if (abbrTooltip.anchor === hit) return true;
    const term = hit.term || reader.termsByAbbr.get(cleanAbbr(hit.dataset.abbr));
    if (!term) return false;
    clearHover(true);
    hoverFigure(null);
    const row = el("div", "", "lib-row");
    row.append(el("strong", term.abbr));
    if (term.page_number) row.append(el("span", `定义于第 ${term.page_number} 页`, "lib-muted"));
    abbrTooltip.replaceChildren(row);
    if (term.meaning_zh) abbrTooltip.append(el("p", term.meaning_zh, "lib-term-zh"));
    if (term.full_en) abbrTooltip.append(el("p", term.full_en, "lib-term-en"));
    if (term.note) abbrTooltip.append(el("p", term.note, "lib-muted"));
    abbrTooltip.anchor = hit;
    if (hit.term) {
      const box = stage.getBoundingClientRect(), top = box.top + hit.y * box.height;
      positionPopup(abbrTooltip, box.left + (hit.x + hit.w / 2) * box.width, top, top + hit.h * box.height);
    } else {
      const box = [...hit.getClientRects()].find(r => event.clientY >= r.top && event.clientY <= r.bottom) ||
        hit.getBoundingClientRect();
      positionPopup(abbrTooltip, box.left + box.width / 2, box.top, box.bottom);
    }
    return true;
  }
  function hoverPage(event, pin = false) {
    if (!reader || previewHovered || preview.contains(event.target) || event.buttons || reader.drag || reader.pending ||
        reader.card || pdfBody.classList.contains("is-crop-mode") || preview.classList.contains("is-pinned")) return;
    const {stage, block, translated, mark, hotspot} = pageHit(event);
    hoverFigure(hotspot);
    if (reader.mode === "original" || (!pin && reader.mode === "translated")) return;
    if (stage) stage.classList.toggle("over-mark", !!mark);
    if (!pin && !preview.hidden && !translated) return clearHover();
    if (!block) return clearHover(pin);
    const source = translated || block;
    if (!pin && source === hoverSource) return cancelHidePreview();
    clearHover(true);
    hoverSource = source;
    if (reader.mode === "bilingual") {
      for (const {slots} of reader.panes) {
        const node = slots[stage.dataset.page].querySelector(`[data-block="${CSS.escape(block.id)}"]`);
        if (node) {
          node.classList.add("is-linked");
          linkedBlocks.add(node);
        }
      }
    }
    if (pin && translated) {
      const box = translated.getBoundingClientRect();
      preview.replaceChildren();
      if (reader.mode === "translated") preview.append(appendScientificText(el("p"), block.tagged_text || block.text));
      const previewTrans = el("p");
      appendTranslation(previewTrans, translated.pdfCover || translated.textContent);
      preview.append(previewTrans);
      preview.classList.add("is-pinned");
      if (preview.childElementCount) {
        positionPopup(preview, event.clientX, box.top, box.bottom);
        preview.scrollTop = 0;
      }
    }
  }

  function bindPanelResizer(side, property, key) {
    const handle = $(`${side.id}-resizer`), workspace = side.parentElement;
    const min = Number(handle.ariaValueMin), cap = Number(handle.ariaValueMax);
    let preferred = 0, drag = null, lastClick = null;
    try { preferred = Number(localStorage.getItem(key)) || 0; } catch {}

    function applyWidth(width) {
      const max = clamp(Math.floor(workspace.clientWidth * .62), min, cap);
      const value = width ? clamp(Math.round(width), min, max) : 0;
      // Qt WebEngine only accepts unparsed values for custom properties.
      if (value) side.attributeStyleMap.set(property, String(CSS.px(value)));
      else side.attributeStyleMap.delete(property);
      handle.ariaValueMax = String(max);
      handle.ariaValueNow = String(value || side.offsetWidth);
      return value;
    }
    function commit(width) {
      preferred = width;
      try {
        if (width) localStorage.setItem(key, String(width));
        else localStorage.removeItem(key);
      } catch {}
      sizePages();
      window.dispatchEvent(new Event("resize"));
    }
    function reset() {
      lastClick = null;
      if (preferred) commit(applyWidth(0));
    }
    function finish(event) {
      if (!drag || (event.pointerId !== undefined && event.pointerId !== drag.id)) return;
      const {id, width, moved} = drag;
      drag = null;
      if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
      handle.classList.remove("is-dragging");
      document.body.classList.remove("lib-resizing-panel");
      // Some WebEngine hosts send two separate single clicks instead of dblclick.
      if (!moved && event.type === "pointerup") {
        if (lastClick && event.timeStamp - lastClick.time < 400 &&
            Math.hypot(event.clientX - lastClick.x, event.clientY - lastClick.y) < 5) return reset();
        lastClick = {time: event.timeStamp, x: event.clientX, y: event.clientY};
        return;
      }
      lastClick = null;
      commit(width);
    }
    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || drag) return;
      handle.focus({preventScroll: true});
      drag = {id: event.pointerId, x: event.clientX, start: side.offsetWidth, width: preferred};
      try { handle.setPointerCapture(drag.id); } catch { /* Window listeners still track the drag. */ }
      handle.classList.add("is-dragging");
      document.body.classList.add("lib-resizing-panel");
    });
    window.addEventListener("pointermove", event => {
      if (drag?.id !== event.pointerId) return;
      const delta = drag.x - event.clientX;
      if (!drag.moved && Math.abs(delta) < 2) return;
      drag.moved = true;
      drag.width = applyWidth(Math.max(min, drag.start + delta));
    });
    window.addEventListener("pointerup", finish);
    window.addEventListener("pointercancel", finish);
    handle.addEventListener("lostpointercapture", finish);
    window.addEventListener("blur", finish);
    handle.addEventListener("dblclick", reset);
    handle.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      lastClick = null;
      commit(applyWidth(side.offsetWidth + (event.key === "ArrowLeft" ? 20 : -20)));
    });
    new ResizeObserver(() => {
      if (!drag && workspace.clientWidth) applyWidth(preferred);
    }).observe(workspace);
    new ResizeObserver(() => {
      if (side.offsetWidth) handle.ariaValueNow = String(side.offsetWidth);
    }).observe(side);
  }
  function bindReader() {
    bindFigure();
    const paperKey = "fireflyccw.pdfPaperTheme";
    let savedPaper;
    try { savedPaper = localStorage.getItem(paperKey); } catch {}
    paperTheme(savedPaper);
    paperButton.addEventListener("click", () => setPaperMenu(paperMenu.hidden));
    for (const option of paperOptions) {
      option.tabIndex = -1;
      option.addEventListener("click", () => {
        paperTheme(option.dataset.paperTheme);
        try { localStorage.setItem(paperKey, option.dataset.paperTheme); } catch {}
        setPaperMenu(false);
      });
    }
    paperMenu.addEventListener("keydown", event => {
      if (event.key === "Tab") return setPaperMenu(false);
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      const next = paperOptions.indexOf(event.target) + (event.key === "ArrowDown" ? 1 : -1);
      paperOptions.at(next % paperOptions.length).focus();
    });
    $("library-pdf-jump-back").addEventListener("click", jumpBack);
    $("library-resume-reader-btn").addEventListener("click", () => {
      if (readerTabs.size) openPdf(recentTab().file);
    });
    attachmentsBtn.addEventListener("click", () => setAttachments(attachmentsMenu.hidden));
    document.addEventListener("click", event => {
      if (!attachmentsMenu.hidden && !event.target.closest(".lib-attachments")) setAttachments(false);
      if (!paperMenu.hidden && !event.target.closest(".lib-paper-picker")) setPaperMenu(false);
    });
    $("library-pdf-tabs").addEventListener("wheel", event => {
      const strip = event.currentTarget;
      if (!event.deltaY || strip.scrollWidth <= strip.clientWidth) return;
      event.preventDefault();
      strip.scrollLeft += event.deltaY;
    }, {passive: false});
    $("library-pdf-back").addEventListener("click", () => closePdf());
    $("library-pdf-prev").addEventListener("click", () => loadPage(reader.number - 1));
    $("library-pdf-next").addEventListener("click", () => loadPage(reader.number + 1));
    let enteringPage = false;
    pdfPage.addEventListener("change", () => {
      if (!enteringPage) loadPage(pdfPage.valueAsNumber);
    });
    pdfPage.addEventListener("keydown", event => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      const number = pdfPage.valueAsNumber;
      enteringPage = true;
      pdfPage.blur();
      enteringPage = false;
      loadPage(number);
    });
    $("library-pdf-external").addEventListener("click", () => {
      if (reader) call("openAttachment", reader.id).catch(error => notice(error.message, true));
    });
    $("library-pdf-translate").addEventListener("click", translatePage);
    $("library-pdf-batch").addEventListener("click", () => setRange(rangeForm.hidden));
    $("library-pdf-five").addEventListener("click", () => setRange(true));
    $("library-pdf-all").addEventListener("click", () => setRange(true, true));
    rangeForm.addEventListener("submit", event => {
      event.preventDefault();
      batchPages().catch(error => notice(error.message, true));
    });
    $("library-pdf-stop").addEventListener("click", () => {
      const batch = reader && pdfBatches.get(reader.id);
      if (!batch) return;
      batch.stopping = true;
      if (batch.task) call("cancelAiTask", batch.task).catch(error => notice(error.message, true));
      pdfControls();
    });
    $("library-pdf-figures").addEventListener("click", () => readerResult("figures"));
    for (const btn of pdfView.querySelectorAll("[data-pdf-mode]")) {
      btn.addEventListener("click", () => setMode(btn.dataset.pdfMode));
    }
    for (const key of ["minus", "plus", "zoom", "fit"]) {
      $("library-pdf-" + key).addEventListener("click", () => {
        const scale = reader.scale || 1;
        reader.zoom = key === "fit" ? 0 : key === "zoom" ? 1 : clamp(scale + (key === "plus" ? .15 : -.15), .2, 4);
        sizePages();
        persistTabs(true);
      });
    }
    pdfBody.addEventListener("wheel", event => {
      clearHover(true);
      if (!event.ctrlKey || !reader?.panes.length || !event.deltaY) return;
      event.preventDefault();
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? pdfBody.clientHeight : 1);
      reader.zoom = clamp(reader.scale * Math.exp(-clamp(delta, -150, 150) * .0015), .2, 4);
      sizePages();
      persistTabs(true);
    }, {passive: false});
    $("library-pdf-outline-toggle").addEventListener("click", () => setOutline(outline.hidden));
    $("library-pdf-side-toggle").addEventListener("click", () => showAssistant(pdfSide.hidden ? reader.tab : null));
    $("library-pdf-side-close").addEventListener("click", () => showAssistant(null));
    pdfSide.addEventListener("click", event => {
      const tab = event.target.closest("[data-reader-tab]")?.dataset.readerTab;
      if (tab) showAssistant(tab);
    });
    $("library-note-filter").addEventListener("input", drawNotes);
    $("library-glossary-add").addEventListener("click", () => {
      if (glossaryEditor.firstChild) closeGlossaryEditor();
      else openGlossaryEditor();
    });
    glossaryFilter.addEventListener("input", drawGlossaryList);
    glossaryBatch.addEventListener("click", () => {
      const job = glossaryJobs.get(reader.info.item_id);
      if (!job) return translateGlossary();
      job.stopping = true;
      if (job.task) call("cancelAiTask", job.task).catch(error => notice(error.message, true));
      glossaryControls();
    });
    const scan = $("library-glossary-scan");
    scan.addEventListener("click", async () => {
      const session = reader;
      session.scanningGlossary = true;
      drawGlossary();
      try {
        await scanGlossary(session);
      } catch (error) {
        if (reader === session) notice(error.message, true);
      } finally {
        session.scanningGlossary = false;
        if (reader === session) drawGlossary();
      }
    });
    bind($("library-notes-export"), async () => {
      const result = await call("exportPdfAnnotations", reader.id);
      if (!result.markdown || !await window.fireflyCopyText(result.markdown)) throw new Error("导出笔记失败。");
      notice(`已复制 ${result.count || 0} 条标注。`);
    });
    document.addEventListener("selectionchange", trackTextSelection);
    document.addEventListener("pointerup", event => {
      if (!reader) return;
      if (cropDrag) return finishCrop(event);
      trackPress(event);
      releaseTextSelection();
    });
    document.addEventListener("pointercancel", () => {
      clearCrop();
      press = null;
      pdfBody.classList.remove("lib-drag-through");
      if (reader?.drag) hideCard();
      releaseTextSelection();
    });
    let press;
    function finishCrop(event) {
      press = null;
      trackCrop(event, true);
    }
    function startPress(event) {
      if (!abbrTooltip.hidden) clearHover(true);
      releasedRange = null;
      if (pdfBody.classList.contains("is-crop-mode")) {
        press = {blocked: true};
        startCrop(event);
        return;
      }
      press = {x: event.clientX, y: event.clientY, link: event.target.closest(".lib-pdf-link"),
        blocked: !getSelection().isCollapsed, moved: false,
        wasPinned: preview.classList.contains("is-pinned") && event.target.closest(".lib-pdf-trans-block") === hoverSource};
    }
    function trackPress(event) {
      if (cropDrag) return trackCrop(event);
      if (!press || press.moved || Math.hypot(event.clientX - press.x, event.clientY - press.y) <= 4) return;
      press.moved = true;
      if (!press.link || !reader?.drag) return;
      // Reveal the glyphs under the hotspot and start a text drag at the original press.
      pdfBody.classList.add("lib-drag-through");
      const start = document.caretRangeFromPoint(press.x, press.y);
      if (start && reader.drag.layer.contains(start.startContainer)) press.origin = start;
    }
    function extendPress(event) {
      trackPress(event);
      if (!press?.origin || !reader?.drag) return;
      const end = document.caretRangeFromPoint(event.clientX, event.clientY);
      if (end && reader.drag.layer.contains(end.startContainer)) {
        getSelection().setBaseAndExtent(press.origin.startContainer, press.origin.startOffset, end.startContainer, end.startOffset);
      }
    }
    pdfBody.addEventListener("pointerdown", startPress);
    document.addEventListener("pointermove", trackPress);
    document.addEventListener("mousemove", extendPress);
    document.addEventListener("mousedown", event => {
      if (pdfBody.contains(event.target)) startPress(event);
      else press = null;
      if (cropDrag || figureDialog.open) return;
      if (!reader || popover.contains(event.target) || preview.contains(event.target)) return;
      hideCard();
      hoverFigure(null);
      if (event.button !== 0) return;
      if (reader.engine === "docx") {
        const stage = event.target.closest(".lib-word-page");
        if (stage && event.target.closest(".lib-word-block")) reader.drag = {stage};
        return;
      }
      if (event.target.closest(".lib-pdf-figure-actions")) return;
      const translated = event.target.closest(".lib-pdf-trans-block")?.closest(".lib-pdf-page-stage");
      if (translated) {
        reader.drag = {stage: translated};
        return;
      }
      const stage = event.target.closest('.lib-pdf-page-stage[data-translated="false"]');
      if (reader.engine === "pdfjs") {
        const layer = event.target.closest(".textLayer") || (press?.link && stage?.querySelector(".textLayer"));
        if (stage && layer) {
          if (press?.link) {
            event.preventDefault();
            if (press.blocked) getSelection().removeAllRanges();
          }
          else pdfBody.classList.add("lib-drag-through");
          moveSentinel(layer, event.target.closest(".textLayer span") || nearestTextSpan(layer, event.clientX, event.clientY) || layer, false);
          reader.drag = {stage, layer};
        } else if (pdfBody.contains(event.target) && !event.target.closest(".lib-pdf-trans-block, .lib-pdf-pin")) {
          window.getSelection().removeAllRanges();
        }
        return;
      }
      if (stage) reader.drag = {stage, clientX: event.clientX, clientY: event.clientY, ...pagePoint(stage, event)};
      if (pdfBody.contains(event.target) && !event.target.closest(".lib-pdf-line")) window.getSelection().removeAllRanges();
    });
    popover.addEventListener("mousedown", event => {
      if (event.target.closest("button")) event.preventDefault();
    });
    document.addEventListener("mouseup", event => {
      if (!reader) return;
      if (cropDrag) return finishCrop(event);
      trackPress(event);
      pdfBody.classList.remove("lib-drag-through");
      finishSelection(event);
    });
    window.addEventListener("blur", () => {
      clearHover(true);
      clearCrop();
      press = null;
      pdfBody.classList.remove("lib-drag-through");
      releaseTextSelection();
      if (reader?.drag) hideCard();
    });
    document.addEventListener("keyup", event => {
      if (!reader || reader.drag || reader.pending || reader.card?.mark) return;
      if (event.shiftKey || event.key === "Shift" || (event.ctrlKey && event.key === "a")) captureSelection();
    });
    document.addEventListener("copy", event => {
      if (!reader?.card?.data || !window.getSelection().isCollapsed || !event.clipboardData) return;
      event.clipboardData.setData("text/plain", reader.card.data.quote_text);
      event.preventDefault();
    });
    document.addEventListener("keydown", event => {
      if (!reader || (event.key !== "ArrowLeft" && event.key !== "ArrowRight") ||
          event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey ||
          event.target.closest?.("input, textarea, select, [contenteditable], .mode-switch, [role=separator]") || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      loadPage(reader.number + (event.key === "ArrowLeft" ? -1 : 1));
    });
    new ResizeObserver(() => sizePages()).observe(pdfBody);
    for (const type of ["pointerenter", "mouseenter"]) {
      preview.addEventListener(type, () => {
        previewHovered = true;
        cancelHidePreview();
      });
    }
    for (const type of ["pointerleave", "mouseleave"]) {
      preview.addEventListener(type, () => {
        previewHovered = false;
        scheduleHidePreview();
      });
    }
    preview.addEventListener("wheel", event => {
      if (!event.ctrlKey) event.stopPropagation();
    }, {passive: true});
    pdfBody.addEventListener("mousemove", event => {
      if (!reader || reader.scrolling || reader.drag || event.buttons || cropDrag) return;
      // Resolve glossary hits synchronously, before queuing the heavier bilingual preview.
      if (reader.abbrPattern && !reader.pending && !reader.card && !previewHovered && attachmentsMenu.hidden &&
          !pdfBody.classList.contains("is-crop-mode") && !preview.classList.contains("is-pinned") &&
          hoverAbbreviation(event)) return;
      if (!abbrTooltip.hidden) clearHover(true);
      if (previewHideTimer && event.target.closest(".lib-pdf-trans-block") === hoverSource) cancelHidePreview();
      hoverEvent = event;
      if (!hoverFrame) hoverFrame = requestAnimationFrame(() => {
        hoverFrame = 0;
        hoverPage(hoverEvent);
      });
    });
    pdfBody.addEventListener("mouseleave", event => {
      if (previewHovered || preview.contains(event.target)) return;
      clearHover();
      hoverFigure(null);
    });
    pdfBody.addEventListener("click", event => {
      const down = press;
      press = null;
      if (!reader || figureDialog.open || pdfBody.classList.contains("is-crop-mode") || event.button !== 0 ||
          reader.pending || reader.card || !window.getSelection().isCollapsed ||
          down?.moved || down?.blocked || (down && event.detail && Math.hypot(event.clientX - down.x, event.clientY - down.y) > 4)) return;
      const {stage, mark, rect, hotspot} = pageHit(event);
      if (hotspot && event.target.closest(".lib-pdf-figure-actions")) return openFigure(Number(stage.dataset.page), hotspot.figure);
      if (event.target.closest(".lib-pdf-pin")) return;
      if (mark) return editMark(mark, stage, rect);
      const link = event.target.closest(".lib-pdf-link");
      if (link) return jumpTo(Number(link.dataset.targetPage), Number(link.dataset.targetYRatio));
      if (stage?.textIndex && event.target.closest(".textLayer") && event.detail < 2) {
        const citation = citationAt(stage, event);
        if (citation) {
          const session = reader;
          followCitation(session, citation).catch(() => { session.references = null; });
          return;
        }
      }
      if (hotspot && !down?.link && !event.target.closest(".lib-pdf-trans-block")) return openFigure(Number(stage.dataset.page), hotspot.figure);
      if (!down?.wasPinned) hoverPage(event, true);
    });
  }

  function showAdd() {
    targetCollection = filter.collection_id;
    const name = snapshot.collections.find(c => c.id === targetCollection)?.name || "我的文库";
    for (const span of addDialog.querySelectorAll(".lib-destination")) span.textContent = `“${name}”`;
    fillForm(manual, {collection_ids: targetCollection ? [targetCollection] : []});
    const pushWrap = $("library-add-push-endnote-wrap");
    pushWrap.hidden = !hasEndnoteSource();
    $("library-add-push-endnote").checked = false;
    $("library-lookup").reset();
    addDialog.querySelector(".lib-tabs button").click();
    addDialog.showModal();
    notice();
    manual.elements.title.focus();
  }
  async function add(method, ...args) {
    notice(method === "lookupAndAdd" ? "正在检索文献…" : "正在导入…");
    const result = await call(method, ...args);
    if (result.cancelled) { notice(); return; }
    addDialog.close();
    const first = result.item || result.items?.[0];
    const destination = first?.collection_ids?.includes(targetCollection) ? targetCollection : "";
    search.value = "";
    filter = {view: "all", collection_id: destination, source_id: "", query: "", limit: pageSize};
    syncListFilters();
    selected = first?.id || "";
    $("library-scroll").scrollTop = 0;
    if (!wide) showInspector(false);
    notice(`已导入 ${result.added ?? 1} 篇文献。`);
    refresh();
  }
  async function syncSource(id) {
    notice("正在同步文库…");
    try {
      const {summary} = await call("syncSource", id);
      notice(`同步完成，新增 ${summary.added} 篇，更新 ${summary.updated} 篇。`);
    } finally { refresh(); }
  }
  async function connect(source_type, location, name = kinds[source_type], config = {}, api_key = "") {
    location = location.trim();
    if (!location) throw new Error("请填写文库位置或 ID。");
    if (source_type === "zotero_local_api") config.base_url = location;
    notice("正在连接并同步文库…");
    try {
      const result = await call("connectSource", JSON.stringify({source_type, name, location, config, api_key, sync_now: true}));
      notice(`已连接 ${result.source.name}。`);
    } finally { refresh(); }
  }
  function renderConnected() {
    const list = $("library-connected");
    list.replaceChildren();
    if (!snapshot.sources.length) list.textContent = "尚未连接文献管理器。";
    for (const source of snapshot.sources) {
      const card = el("div", "", "lib-card");
      const time = source.last_synced_at ? new Date(source.last_synced_at).toLocaleString() : "未同步";
      card.append(el("strong", source.name), el("span", kinds[source.source_type] || source.source_type, "lib-type"),
        el("p", `${source.item_count} 篇 · ${sourceStatus(source)} · ${time}`), el("p", source.location));
      if (source.last_sync_error) card.append(el("p", source.last_sync_error, "lib-error"));
      const remove = el("input"), label = el("label", "", "lib-check");
      remove.type = "checkbox";
      label.append(remove, "同时删除已同步条目");
      const actions = el("div", "", "lib-row lib-wrap");
      actions.append(button("立即同步", () => syncSource(source.id)));
      if (source.source_type === "endnote_local") {
        actions.append(button("同步队列", () => showEndnoteSync(source.id)));
      }
      actions.append(label, button("断开连接", async () => {
        const deleted = remove.checked;
        const message = `断开“${source.name}”${deleted ? "并永久删除已同步条目及其托管附件" : "并保留已同步条目"}？`;
        if (!await confirm("断开连接", message, "断开连接")) return;
        await call("removeSource", source.id, deleted);
        refresh();
      }, "lib-danger"));
      card.append(actions);
      list.append(card);
    }
  }
  async function detect() {
    const token = ++detection, box = $("library-detected");
    box.textContent = "正在检测本机文库…";
    try {
      const {detected} = await call("detectManagers");
      if (token !== detection) return;
      box.replaceChildren();
      for (const type of ["zotero_local", "zotero_local_api", "endnote_local"]) {
        const found = detected[type];
        const entries = Array.isArray(found) ? found : found?.available ? [found] : [];
        for (const entry of entries) {
          const name = entry.name || kinds[type], location = entry.path || entry.base_url || entry.db_path;
          const card = el("div", "", "lib-card lib-row lib-wrap"), detail = el("div");
          detail.append(el("strong", name), el("p", location));
          card.append(detail, button("一键直连并同步", () => connect(type, location, name), "lib-primary"));
          box.append(card);
        }
      }
      if (!box.childElementCount) box.textContent = "未检测到本机文库，可在下方手动连接。";
    } catch (error) {
      if (token === detection) box.textContent = error.message;
    }
  }
  function showConnect() {
    connectDialog.showModal();
    notice();
    renderConnected();
    detect();
  }

  const schemeLabels = {cas_2025: "中科院2025", xr_2026: "新锐2026"};
  const schemeCards = [...metricsDialog.querySelectorAll("[data-metrics-scheme]")];
  const metricsControls = metricsDialog.querySelectorAll(".lib-dialog-body button");
  const metricCount = value => Number(value || 0).toLocaleString("zh-CN");
  let metricsRequest = 0, metricsBusy = false, metricsTask = null;

  function metricsNotice(message = "", error = false) {
    const status = $("library-metrics-status");
    status.textContent = message;
    status.classList.toggle("lib-error", error);
  }
  function lockMetrics(locked) {
    for (const control of metricsControls) control.disabled = locked;
    $("library-metrics-progress-wrap").hidden = !metricsTask;
  }
  function renderMetricsStatus(data) {
    const scheme = data.partition_scheme;
    $("library-metrics-btn").textContent = `期刊指标库 · ${schemeLabels[scheme]}`;
    for (const card of schemeCards) {
      const active = card.dataset.metricsScheme === scheme;
      card.setAttribute("aria-checked", String(active));
      card.tabIndex = active ? 0 : -1;
    }
    const jcr = $("library-metrics-jcr");
    jcr.textContent = !data.jcr_count && data.builtin_count
      ? `使用内置 ${metricCount(data.builtin_count)} 种` : `${metricCount(data.jcr_count)} 种`;
    jcr.title = data.jcr_label || "";
    $("library-metrics-cas").textContent = `${metricCount(data.cas_2025_count)} 种`;
    $("library-metrics-xr").textContent = `${metricCount(data.xr_2026_count)} 种`;
    const dates = [data.jcr_updated_at, data.cas_2025_updated_at, data.xr_2026_updated_at].map(Date.parse);
    const latest = Math.max(...dates.filter(Number.isFinite));
    const updated = $("library-metrics-updated");
    const localTime = time => Number.isFinite(time)
      ? new Date(time).toLocaleString("zh-CN", {dateStyle: "short", timeStyle: "short"}) : "尚未更新";
    updated.textContent = localTime(latest);
    updated.title = ["JCR", "中科院", "新锐"].map((name, i) => `${name}：${localTime(dates[i])}`).join("\n");
  }
  function metricsProgress(percent = 0, message = "正在同步期刊指标库…") {
    const bar = $("library-metrics-progress");
    bar.value = percent;
    $("library-metrics-progress-text").textContent = `${bar.value}% · ${message}`;
  }
  async function loadMetricsStatus() {
    if (metricsBusy) return;
    const current = ++metricsRequest;
    lockMetrics(true);
    try {
      if (!library?.getJournalMetricsStatus) throw new Error("期刊指标库服务暂不可用，请更新客户端后重试。");
      const data = await call("getJournalMetricsStatus");
      if (current !== metricsRequest) return;
      renderMetricsStatus(data);
      if (data.syncing && !metricsTask) {
        metricsTask = {};
        metricsProgress();
      }
      lockMetrics(Boolean(metricsTask));
    } catch (error) {
      if (current === metricsRequest) metricsNotice(error.message, true);
    }
  }
  function metricsSyncError(message) {
    metricsTask = null;
    lockMetrics(false);
    metricsNotice(`在线同步失败，可改用本地 CSV 导入。${message || ""}`, true);
  }
  function receiveMetrics(event) {
    if (metricsTask?.id && metricsTask.id !== event.task_id) return;
    if (event.status === "running") {
      metricsTask ??= {};
      metricsTask.id = event.task_id;
      lockMetrics(true);
      metricsProgress(event.percent, event.message);
      return;
    }
    if (event.status !== "done" && event.status !== "error") return;
    ++metricsRequest;
    if (event.status === "error") return metricsSyncError(event.message || event.error);
    metricsProgress(100, event.message || "同步完成");
    metricsTask = null;
    lockMetrics(false);
    const warnings = event.warnings?.join("；") || "";
    metricsNotice(`同步完成，已刷新 ${metricCount(event.updated_items)} 篇文献。${warnings}`);
    if (event.metrics_status?.partition_scheme) renderMetricsStatus(event.metrics_status);
    else loadMetricsStatus();
    refresh();
  }
  async function syncMetrics() {
    if (!library?.aiProgress?.connect) return metricsSyncError("同步进度服务暂不可用");
    // A terminal signal can arrive before the slot acknowledges the task.
    const task = {};
    metricsTask = task;
    metricsNotice();
    metricsProgress(0, "正在启动同步…");
    lockMetrics(true);
    try {
      const result = await call("syncOnlineJournalMetrics", true);
      task.id = result.task_id;
    } catch (error) {
      if (metricsTask === task) metricsSyncError(error.message);
    }
  }
  async function updateMetrics(message, action) {
    metricsBusy = true;
    lockMetrics(true);
    metricsNotice(message);
    try {
      const result = await action();
      if (result.cancelled) return metricsNotice("已取消导入。");
      renderMetricsStatus(result.status);
      if (result.imported) {
        const rows = result.imported.reduce((sum, file) => sum + file.rows, 0);
        metricsNotice(`已导入 ${metricCount(rows)} 条指标。新文献将使用新数据，已有文献可点击「按当前口径刷新全库文献指标」。`);
        return;
      }
      if (result.partition_scheme) {
        metricsNotice(`已切换为${schemeLabels[result.partition_scheme]}，刷新 ${metricCount(result.updated_items)} 篇文献。`);
      } else {
        metricsNotice(`已更新 ${metricCount(result.updated)} 篇文献，全库共 ${metricCount(result.total)} 篇。`);
      }
      refresh();
    } catch (error) {
      metricsNotice(error.message, true);
    } finally {
      metricsBusy = false;
      lockMetrics(Boolean(metricsTask));
    }
  }
  function bindMetrics() {
    $("library-metrics-btn").addEventListener("click", () => {
      metricsDialog.showModal();
      loadMetricsStatus();
    });
    metricsDialog.addEventListener("close", () => {
      if (!metricsBusy && !metricsTask) metricsNotice();
    });
    for (const card of schemeCards) {
      card.addEventListener("click", async () => {
        if (card.getAttribute("aria-checked") === "true") return;
        await updateMetrics("正在切换分区口径并刷新全库文献…",
          () => call("setJournalPartitionScheme", card.dataset.metricsScheme, true));
        if (metricsDialog.open) schemeCards.find(item => item.tabIndex === 0)?.focus();
      });
      card.addEventListener("keydown", event => {
        if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
        event.preventDefault();
        schemeCards.find(item => item !== card).click();
      });
    }
    $("library-metrics-sync-btn").addEventListener("click", syncMetrics);
    $("library-metrics-import-btn").addEventListener("click", () =>
      updateMetrics("正在导入期刊指标…", () => call("importJournalMetricsFiles", "")));
    $("library-metrics-refresh-btn").addEventListener("click", () =>
      updateMetrics("正在刷新全库文献指标…", () => call("refreshAllJournalMetrics", false)));
  }
  function bindDialogs() {
    for (const dialog of [addDialog, connectDialog, metricsDialog, endnoteDialog, collectionDialog]) {
      dialog.querySelector("[data-lib-close]").addEventListener("click", () => dialog.close());
      const tabs = dialog.querySelectorAll(".lib-tabs button");
      for (const tab of tabs) tab.addEventListener("click", () => {
        for (const other of tabs) {
          other.setAttribute("aria-pressed", String(tab === other));
          $(other.getAttribute("aria-controls")).hidden = tab !== other;
        }
        dialog.querySelector(".lib-status").textContent = "";
      });
    }
    bind($("library-endnote-push-all"), () => pushEndnote());
    bind($("library-endnote-export-guide"), exportEndnoteGuide);
    bind($("library-endnote-dismiss-all"), () => dismissEndnote(""));
    bind($("library-collection-apply"), applySelectionCollections);
    $("library-collection-clear").addEventListener("click", () => {
      for (const check of $("library-collection-choices").querySelectorAll("input")) check.checked = false;
    });
    bind(manual, () => add("saveItem", payload({
      ...Object.fromEntries(new FormData(manual)),
      collection_ids: checkedIds(manual),
      auto_enrich_metrics: true,
      push_to_endnote: Boolean($("library-add-push-endnote").checked),
    })));
    const lookup = $("library-lookup");
    bind(lookup, () => {
      const query = lookup.elements.query.value.trim();
      if (!query) throw new Error("请输入 DOI、arXiv 号或论文标题。");
      return add("lookupAndAdd", query, targetCollection);
    });
    bind($("library-import-file"), () => add("importFile", "", targetCollection));
    bind($("library-detect"), detect);
    const api = $("library-api").elements, endnote = $("library-endnote").elements;
    connectDialog.addEventListener("close", () => { ++detection; api.api_key.value = ""; });
    api.kind.addEventListener("change", () => {
      const cloud = api.kind.value === "zotero_web";
      $("library-local-api").hidden = cloud;
      $("library-web-api").hidden = !cloud;
      api.base_url.disabled = cloud;
      api.user_id.disabled = !cloud;
      if (!cloud) api.api_key.value = "";
    });
    bind($("library-api"), () => {
      const kind = api.kind.value;
      if (kind === "zotero_local_api") return connect(kind, api.base_url.value);
      const user_id = api.user_id.value.trim(), library_type = api.library_type.value;
      const key = api.api_key.value.trim();
      api.api_key.value = "";
      return connect(kind, user_id, `Zotero ${library_type === "users" ? "个人" : "群组"}文库 ${user_id}`,
        {user_id, library_type}, key);
    });
    endnote.kind.addEventListener("change", () => { endnote.location.value = ""; });
    for (const form of [$("library-zotero"), $("library-endnote")]) {
      const kind = () => form.elements.kind?.value || "zotero_local";
      bind(form.querySelector("[data-lib-browse]"), async () => {
        const result = await call("browseManagerPath", kind());
        if (!result.cancelled) form.elements.location.value = result.path;
      });
      bind(form, () => connect(kind(), form.elements.location.value));
    }
  }

  function bindAi() {
    library?.aiProgress?.connect(raw => {
      let event;
      try { event = JSON.parse(raw); } catch { return; }
      if (event?.kind === "metrics_sync") receiveMetrics(event);
      else if (event?.task_id) receiveAi(event);
    });
    aiDialog.querySelector("[data-lib-close]").addEventListener("click", () => aiDialog.close());
    bind($("library-ai-model-btn"), () => openAi(false));
    bind($("library-pdf-model-btn"), () => openAi(false));
    bind($("library-qa-model-btn"), () => openAi(false));
    bind($("library-qa-web-toggle"), toggleWebSearch);
    bind($("library-batch-translate"), () => openAi(true));
    aiForm.elements.mode.addEventListener("change", modelMode);
    aiForm.elements.qa_mode.addEventListener("change", modelMode);
    aiForm.elements.prefer_fast_model.addEventListener("change", modelMode);
    bind(aiForm, saveAi);
    bind($("library-ai-stop"), async () => {
      const id = batchId;
      if (!id || id === "starting") return;
      const {cancelled} = await call("cancelAiTask", id);
      if (cancelled && batchId === id) $("library-ai-stop").textContent = "正在停止…";
    });
    $("library-ai-dismiss").addEventListener("click", () => { $("library-ai-progress-bar").hidden = true; });
    $("library-select-all").addEventListener("change", event => selectAll(event.target.checked));
    $("library-selection-clear").addEventListener("click", () => selectAll(false));
    $("library-selection-move").addEventListener("click", showCollectionDialog);
    bind($("library-selection-push-endnote"), () => pushEndnote({item_ids: selection().map(item => item.id)}));
    bind($("library-selection-translate"), () => {
      if (checkedPapers.size) return startBatch([...checkedPapers], {
        overwrite_existing: true, overwrite_zotero: true, translate_abstract: false,
      });
    });
    bind($("library-selection-copy"), () => copyCitation([...checkedPapers]));
    $("library-selection-send").addEventListener("click", () => send(selection()));
    $("library-details-tab").addEventListener("click", () => showTab(false));
    $("library-card-tab").addEventListener("click", () => showTab(false, true));
    $("library-qa-tab").addEventListener("click", () => openQa(checkedPapers.size > 1));
    for (const id of ["library-open-qa", "library-selection-qa", "library-qa-checked"]) {
      $(id).addEventListener("click", () => openQa(true));
    }
    $("library-qa-current").addEventListener("click", () => openQa(false));
    $("library-qa-prompts").addEventListener("click", event => {
      const btn = event.target.closest("button");
      if (!btn) return;
      $("library-qa-question").value = btn.textContent;
      $("library-qa-question").focus();
    });
    $("library-qa-form").addEventListener("submit", submitQa);
    $("library-qa-deepen").addEventListener("click", () => {
      const question = $("library-qa-question").value.trim() || qaPending.get(qaKey)?.question || qaRecords.at(-1)?.question;
      send(qaItems(), reader?.page ? readerQuestion(question || "精读并分析本页。") : question);
    });
    const zh = editor.elements.title_zh.closest("label");
    const row = editor.querySelector(".lib-title-edit");
    zh.replaceWith(row);
    row.prepend(zh);
    row.after($("library-ai-abstract"));
    bind($("library-translate-title"), () => translateItem(currentItem(), false));
    bind($("library-translate-abstract"), () => translateItem(currentItem(), true));
    bind($("library-push-endnote"), () => pushEndnote({item_ids: [currentItem()?.id].filter(Boolean)}));
  }
  function init(libraryBridge) {
    library = libraryBridge;
    window.FireflyResearch.init({
      call, runAi, renderSafeMarkdown, el,
      selectedItems: () => checkedPapers.size ? selection() : [currentItem()].filter(item => item && !item.trashed),
      toWriting: () => setLibraryOpen(false),
      openSource: async (id, page) => {
        const {file} = await call("researchAttachment", id);
        setLibraryOpen(true);
        await jumpInFile(file)(page);
      },
    });
    asyncPdfPages = typeof library?.requestPdfPage === "function" && !!library?.pdfPageReady?.connect;
    if (asyncPdfPages) library.pdfPageReady.connect(receivePdfPage);
    for (const form of [manual, editor]) {
      form.querySelector(".lib-fields").append($("library-fields-template").content.cloneNode(true));
    }
    bindDialogs();
    bindMetrics();
    bindAi();
    bindPanelResizer(inspector, "--lib-inspector-width", "fireflyccw.libraryInspectorWidth");
    bindPanelResizer(pdfSide, "--lib-pdf-side-width", "fireflyccw.pdfSideWidth");
    bindReader();
    window.addEventListener("pagehide", flushTabs);
    window.addEventListener("beforeunload", flushTabs);
    $("writing-library-toggle").addEventListener("click", () => setLibraryOpen(true));
    $("writing-projects-tab").addEventListener("click", () => setLibraryOpen(false));
    bind($("writing-library-refresh"), async () => {
      notice();
      await checkStaleSources({quiet: false});
      refreshConfig();
      await refresh();
    });
    window.addEventListener("focus", checkOnFocus);
    document.addEventListener("visibilitychange", checkOnFocus);
    setInterval(() => {
      if (!panel.hidden && !$("library-list-view").hidden && document.visibilityState === "visible") {
        checkStaleSources({quiet: true});
      }
    }, 12000);
    $("writing-library-add").addEventListener("click", showAdd);
    $("writing-library-connect").addEventListener("click", showConnect);
    bind($("writing-library-sync"), () => syncSource(""));
    search.addEventListener("input", () => {
      filter.query = search.value.trim();
      filter.limit = pageSize;
      $("library-scroll").scrollTop = 0;
      schedule(220);
    });
    bindToolsMenu();
    bindListFilters();
    bind($("library-more"), () => refresh(true));
    $("library-detail-toggle").addEventListener("click", () => showInspector(inspector.hidden));
    bind($("library-read-toggle"), () => toggleRead(currentItem()));
    bind($("library-pdf-read-toggle"), () => toggleRead(reader?.item));
    bind($("library-selection-read"), () => setItemsRead(selection(), true, true));
    bind($("library-selection-unread"), () => setItemsRead(selection(), false, true));
    $("library-detail-close").addEventListener("click", () => showInspector(false));
    $("library-new").addEventListener("click", () => folderForm());
    $("library-folder-cancel").addEventListener("click", () => { $("library-folder-form").hidden = true; });
    bind($("library-folder-form"), saveFolder);
    // Store only edited fields so background synchronization can update the rest.
    editor.addEventListener("input", event => {
      const {name, value} = event.target;
      const edit = name === "collection_ids" ? checkedIds(editor) : value;
      drafts.set(selected, {...drafts.get(selected), [name]: edit});
    });
    bind(editor, saveChanges);
    bind($("library-metadata"), () => openMetadata([selected]));
    bind($("library-selection-enrich"), () => openMetadata([...checkedPapers]));
    bind($("library-enrich-matches"), async () => {
      const state = snapshot;
      const {ids} = await call("matchingLibraryIds", JSON.stringify(state.filter));
      if (state === snapshot && ids.length) openMetadata(ids);
    });
    bind($("library-metadata-start"), startMetadata);
    bind($("library-metadata-stop"), () => metadataTask && call("cancelAiTask", metadataTask));
    $("library-metadata-close").addEventListener("click", () => metadataDialog.close());
    metadataDialog.addEventListener("cancel", event => {
      if ($("library-metadata-close").disabled) event.preventDefault();
    });
    bind($("library-enrich"), enrich);
    bind($("library-attach"), () => attach(currentItem()));
    bind($("library-check-duplicates"), checkPaperDuplicates);
    bind($("library-copy"), copyCitation);
    $("library-send").addEventListener("click", () => send([currentItem()]));
    document.addEventListener("keydown", event => {
      if (!open || event.defaultPrevented || event.key !== "Escape" || document.querySelector("dialog[open]")) return;
      if (reader) dismissReaderLayer();
      else showInspector(false);
    });
    new ResizeObserver(layout).observe(panel);
    library?.changed?.connect(() => schedule());
  }
  return {init, context, refresh, setLibraryOpen};
})();
