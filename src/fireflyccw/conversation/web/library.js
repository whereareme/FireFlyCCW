"use strict";

window.FireflyLibrary = (() => {
  const $ = id => document.getElementById(id);
  const panel = $("writing-library-panel"), inspector = $("library-inspector");
  const addDialog = $("library-add-dialog"), connectDialog = $("library-connect-dialog");
  const aiDialog = $("library-ai-dialog"), aiForm = $("library-ai-form");
  const editor = $("library-edit-form"), manual = $("library-manual"), search = $("writing-library-search");
  const views = {all: "我的文库", recent: "最近阅读", unfiled: "未分类条目", trash: "回收站"};
  const kinds = {
    zotero_local: "Zotero 本地文库", zotero_local_api: "Zotero 7 本地 API", zotero_web: "Zotero Web API",
    endnote_local: "EndNote 文库", endnote_xml: "EndNote XML",
  };
  const paths = {
    all: "M4 4v16m5-16v16m5-16 5 16M3 8h7",
    recent: "M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9ZM12 7v5l3 2",
    unfiled: "M4 5h16l2 14H2L4 5ZM3 13h5l2 3h4l2-3h5",
    trash: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
    restore: "M4 10h10a6 6 0 0 1 0 12H9M4 10l6-6m-6 6 6 6",
    folder: "M2 5h8l2 2h10v12H2z",
    file: "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h4",
    clip: "m20 11-8 8a6 6 0 0 1-9-8l8-8a4 4 0 0 1 6 6l-8 8a2 2 0 0 1-3-3l8-8",
    open: "M13 4h7v7m0-7-10 10m0-9H4v15h15v-6",
    copy: "M9 9h12v12H9zM5 15H3V3h12v2",
    plus: "M5 12h14M12 5v14",
  };
  const pageSize = 200, unfolded = new Set(), collapsed = new Set(), drafts = new Map();
  let library, project, available = false, open = false, wide = false;
  let snapshot = {items: [], sources: [], collections: [], counts: {}};
  let filter = {view: "all", collection_id: "", source_id: "", query: "", limit: pageSize};
  let selected = "", request = 0, detection = 0, timer, noticeTimer, targetCollection = "";
  let editingFolder = "", parentFolder = "";
  const checkedPapers = new Set(), translating = new Set();
  let aiConfig, configRequest = 0, batchId = "", reader = null;

  function el(tag, text = "", cls = "") {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    node.textContent = text;
    return node;
  }
  function appendScientificText(container, text) {
    const value = String(text ?? "");
    const clean = part => part.replace(/<\/?(?:sub|sup|i|em)\s*\/?>|<\/?(?:sub|sup|i|em)\s*$/gi, "");
    let offset = 0;
    // The library store converts supported sub/sup pairs to Unicode before export.
    const runs = /<(sub|sup|i|em)>([^<>]*)<\/\1>|([₀-₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ]+)|[⁰¹²³⁴-⁹⁺⁻⁼⁽⁾ⁱⁿ]+/gi;
    for (const match of value.matchAll(runs)) {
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
    const dialog = [addDialog, connectDialog, aiDialog].find(dialog => dialog.open);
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
      const id = response.task_id;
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
  async function refresh() {
    clearTimeout(timer);
    if (!available) return;
    const current = ++request;
    try {
      const response = await call("libraryState", JSON.stringify(open ? filter : {...filter, limit: 1}));
      if (current !== request || (response.project_id && response.project_id !== project)) return;
      const data = response.state ?? response;
      const badge = $("writing-library-badge");
      badge.hidden = !data.counts.all;
      badge.textContent = badge.hidden ? "" : String(data.counts.all);
      badge.title = `我的文库 · ${data.counts.all} 篇`;
      if (!open) return;
      snapshot = data;
      const visible = new Set(data.items.filter(item => !item.trashed).map(item => item.id));
      for (const id of checkedPapers) if (!visible.has(id)) checkedPapers.delete(id);
      if ((filter.source_id && !data.sources.some(s => s.id === filter.source_id)) ||
          (filter.collection_id && !data.collections.some(c => c.id === filter.collection_id))) {
        navigate("all");
        return;
      }
      if (!currentItem()) selected = data.items[0]?.id || "";
      $("writing-library-sync").disabled = !data.sources.length;
      renderTree();
      renderTable();
      renderInspector();
      if (connectDialog.open) renderConnected();
    } catch (error) {
      if (current === request) notice(error.message, true);
    }
  }
  function navigate(view, collection_id = "", source_id = "") {
    closePdf();
    checkedPapers.clear();
    filter = {...filter, view, collection_id, source_id, limit: pageSize};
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
      refresh();
    } else {
      for (const dialog of [addDialog, connectDialog, aiDialog]) if (dialog.open) dialog.close();
    }
    window.FireflyWritingPane?.sync();
  }
  function context(state) {
    const next = state?.mode === "writing" && state?.writing_track !== "novel";
    const changed = available !== next || state?.active_project !== project;
    available = next;
    project = state?.active_project;
    $("writing-sidebar-switch").hidden = $("writing-library-toggle").hidden = !available;
    if (!changed) return;
    ++request;
    checkedPapers.clear();
    closePdf();
    if (aiDialog.open) aiDialog.close();
    if (open && available) refreshConfig();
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
  function renderTree() {
    const smart = $("library-views"), sources = $("library-sources");
    smart.replaceChildren();
    for (const [view, label] of Object.entries(views)) {
      const active = filter.view === view && !filter.collection_id && !filter.source_id;
      smart.append(treeButton(label, snapshot.counts[view], view, active, () => navigate(view)));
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
    for (const source of snapshot.sources) {
      const row = el("div", "", "lib-row lib-branch"), meta = el("div", "", "lib-row lib-source-meta");
      const group = folders(source.id);
      row.append(treeButton(source.name, source.item_count, "all", filter.source_id === source.id && !filter.collection_id,
        () => navigate("all", "", source.id)));
      if (group.childElementCount) toggleBranch(row, group, `source:${source.id}`);
      const badge = el("span", kinds[source.source_type] || source.source_type, "lib-type lib-clip");
      badge.title = badge.textContent;
      const status = el("span", sourceStatus(source), source.last_sync_error ? "lib-error" : "");
      status.title = source.last_sync_error || source.last_synced_at || "";
      meta.append(badge, status, button("↻ 同步", () => syncSource(source.id)));
      sources.append(row, meta, group);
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
    $("library-writing-model").hidden = custom;
    const prefer = aiForm.elements.prefer_fast_model, fast = aiConfig.fast_default;
    prefer.disabled = custom;
    const match = fast?.model?.trim() ? modelLabel(fast) : "";
    $("library-fast-model-hint").textContent = custom ? "仅在跟随写作时生效，当前使用自定义模型。" :
      !match ? "同档案暂无可用的极速模型，翻译将使用写作模型。" :
      `当前自动匹配：${match}` + (prefer.checked ? "（大幅提速，问答与图表分析仍使用写作模型）" : "（已关闭，翻译将使用写作模型）");
  }
  async function openAi(batch) {
    if (!library?.getAiConfig) throw new Error("文献 AI 服务尚未就绪。");
    const config = await refreshConfig();
    if (!config || !open || aiDialog.open) return;
    const {settings, writing_default, models} = config, fields = aiForm.elements;
    $("library-ai-title").textContent = batch ? "批量 AI 翻译" : "翻译模型";
    $("library-batch-settings").hidden = $("library-batch-hint").hidden = !batch;
    aiForm.querySelector('[type="submit"]').textContent = batch ? "保存并开始翻译" : "保存设置";
    fields.scope.options[0].disabled = !checkedPapers.size;
    fields.scope.options[0].textContent = `已勾选文献（${checkedPapers.size} 篇）`;
    fields.scope.value = checkedPapers.size ? "checked" : "list";
    fields.abstract.checked = fields.overwrite.checked = false;
    fields.zotero.checked = settings.overwrite_zotero_zh;
    fields.prefer_fast_model.checked = settings.prefer_fast_model !== false;
    fields.mode.value = settings.mode;
    $("library-writing-model").textContent = `当前写作模型：${modelLabel(writing_default) || "尚未配置"}`;
    fields.model.replaceChildren(...models.map((model, index) => {
      const option = el("option", model.label || `${model.profile_name} · ${model.model}`);
      option.value = String(index);
      return option;
    }));
    if (!models.length) fields.model.append(el("option", "请先在设置中配置 API 模型"));
    const index = models.findIndex(m => m.profile_id === settings.profile_id && m.model === settings.model);
    fields.model.selectedIndex = Math.max(0, index);
    modelMode();
    aiDialog.showModal();
    notice();
  }
  async function saveAi() {
    const fields = aiForm.elements, mode = fields.mode.value;
    const model = aiConfig.models[fields.model.selectedIndex];
    if (mode === "custom" && !model) throw new Error("请先配置 API 模型。");
    const batch = !$("library-batch-settings").hidden, ids = [...checkedPapers];
    const useChecked = fields.scope.value === "checked";
    if (batch && useChecked && !ids.length) throw new Error("请先勾选文献。");
    const config = {
      mode, profile_id: mode === "custom" ? model.profile_id : "", model: mode === "custom" ? model.model : "",
      prefer_fast_model: fields.prefer_fast_model.checked,
      overwrite_zotero_zh: fields.zotero.checked,
    };
    const options = {overwrite_existing: fields.overwrite.checked, overwrite_zotero: fields.zotero.checked,
      translate_abstract: fields.abstract.checked};
    const {settings} = await call("setAiConfig", JSON.stringify(config));
    ++configRequest;
    aiConfig.settings = settings;
    showModel();
    if (!aiDialog.open) return;
    aiDialog.close();
    if (batch) startBatch(useChecked ? ids : [], options);
    else notice("已保存翻译设置。");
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
    const options = {translate_title: true, translate_abstract: full, generate_summary: full};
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
      cas: prefix(item.cas_partition, /^(?:中科院\s*)?/, "中科院 "),
    };
  }
  function pills(item) {
    const group = el("div", "", "lib-pills");
    for (const [kind, text] of Object.entries(metrics(item))) {
      if (text) group.append(el("span", text, `lib-pill-${kind}`));
    }
    return group;
  }
  function authors(item) {
    const box = el("td", "", "lib-authors");
    const first = item.first_author || item.authors?.[0], corresponding = item.corresponding_author;
    box.title = (item.authors || []).join("、");
    if (first) box.append(clip(`${first === corresponding ? "一作 · 通讯 *" : "一作"} ${first}`));
    if (corresponding && first !== corresponding) box.append(clip(`通讯 * ${corresponding}`));
    if (!first && !corresponding) box.textContent = "—";
    for (const child of box.children) child.title = box.title || child.textContent;
    return box;
  }
  function currentItem() {
    return snapshot.items.find(item => item.id === selected);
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
    $("library-selection-count").textContent = `已选 ${count} 篇`;
    for (const check of $("library-rows").querySelectorAll(".lib-select-check")) {
      check.checked = checkedPapers.has(check.value);
    }
    if (!count) qaChecked = false;
    if (!$("library-qa-pane").hidden) renderQa();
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
    if (!item.trashed) call("markOpened", item.id).then(() => schedule()).catch(error => notice(error.message, true));
  }
  function disposition(item, compact) {
    const box = el("div", "", "lib-row");
    const action = (label, method, symbol, danger) => button(compact ? "" : label, async () => {
      if (method === "deleteItem" && !await confirm(label, `永久删除“${item.title}”及其托管附件？`, label)) return;
      await call(method, item.id);
      if (method === "deleteItem") drafts.delete(item.id);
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
    refresh();
  }
  function fileRow(file, detail) {
    const row = el("div", "", "lib-file");
    const name = file.title || file.filename || "附件";
    const pdf = file.mime_type === "application/pdf" || [file.filename, file.file_path, name].some(s => /\.pdf$/i.test(s));
    const openFile = () => call("openAttachment", file.id);
    const link = button("", pdf ? () => openPdf(file) : openFile, "lib-file-name", "", `打开 ${name}`);
    link.title = file.file_path || name;
    link.append(pdf ? el("span", "PDF", "lib-pdf") : icon("file"), clip(name));
    const bytes = file.size_bytes;
    const size = bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` :
      bytes >= 1024 ? `${Math.ceil(bytes / 1024)} KB` : bytes ? `${bytes} B` : "";
    row.append(link, el("span", size, "lib-size"));
    if (detail) row.append(el("span", file.link_mode === "managed" ? "本地托管" : "外部链接", "lib-type"));
    const actions = el("div", "", "lib-row lib-file-actions");
    const action = (symbol, text, title, handler) => button(detail ? text : "", handler,
      symbol === "trash" ? "lib-danger" : "", symbol, title);
    if (pdf) actions.append(button("内置阅读", () => openPdf(file), "lib-read"));
    actions.append(pdf ? button("", openFile, "", "open", "外部打开") : action("open", "打开", "打开附件", openFile),
      action("folder", "定位", "在文件夹显示", () => call("revealAttachment", file.id)),
      action("copy", "导入项目", "复制到当前写作项目", async () => {
        const result = await call("copyAttachmentToProject", file.id);
        notice(`已复制到项目：${result.relative_path}`);
      }),
      action("trash", "删除", "删除附件", async () => {
        if (!await confirm("删除附件", `删除附件“${name}”？`, "删除")) return;
        await call("deleteAttachment", file.id);
        refresh();
      }));
    row.append(actions);
    return row;
  }
  function renderTable() {
    const {items, sources, collections} = snapshot;
    const label = collections.find(c => c.id === filter.collection_id)?.name ||
      sources.find(s => s.id === filter.source_id)?.name || views[filter.view];
    $("writing-library-count").textContent = `${label} · ${items.length} 篇`;
    $("library-more").hidden = items.length < filter.limit;
    const empty = $("library-empty");
    empty.hidden = Boolean(items.length);
    empty.textContent = filter.query ? "没有匹配的文献，请尝试其他关键词。" :
      filter.view === "trash" ? "回收站为空" : "这里还没有文献。";
    if (!items.length && !filter.query && filter.view === "all") {
      empty.append(button("+ 添加文献", showAdd), button("连接 Zotero / EndNote", showConnect));
    }
    const rows = document.createDocumentFragment();
    for (const item of items) {
      const row = el("tr", "", "lib-item");
      row.dataset.id = item.id;
      row.classList.toggle("is-selected", selected === item.id);
      row.addEventListener("click", event => { if (!event.target.closest("button, input")) select(item); });
      const title = el("td"), titleRow = el("div", "", "lib-row lib-title");
      const files = item.attachments || [];
      const attachmentRows = () => files.map(file => {
        const sub = el("tr", "", "lib-attachment"), cell = el("td");
        cell.colSpan = 5;
        cell.append(fileRow(file, false));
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
      titleRow.append(icon("file"), paper);
      title.append(titleRow);
      const zh = el("td", "", "lib-translation"), translated = el("div", "", "lib-row lib-zh");
      if (item.title_zh) translated.append(paperTitle(item.title_zh));
      else if (!item.trashed) translated.append(button("手动编辑", () => select(item, true)));
      zh.append(translated);
      if (!item.trashed) {
        const actions = el("div", "", "lib-row lib-zh-actions");
        const source = {ai: "AI", manual: "手动", external: "导入"}[item.title_zh_source];
        if (item.title_zh && source) actions.append(el("span", source, "lib-type"));
        const ai = button(item.title_zh ? "AI 重翻" : "AI 翻译", () => translateItem(item, false));
        ai.dataset.translateId = item.id;
        ai.disabled = translating.has(item.id);
        ai.setAttribute("aria-busy", String(ai.disabled));
        actions.append(ai);
        zh.append(actions);
      }
      const journal = el("td", "", "lib-journal");
      journal.append(clip([item.journal, item.year].filter(Boolean).join(" · ") || "—"), pills(item));
      const actions = el("td"), tools = el("div", "", "lib-row lib-tools");
      if (files.length) tools.append(button(String(files.length), toggle, "", "clip", `附件 ${files.length} 个`));
      if (!item.trashed) tools.append(button("", () => attach(item), "", "plus", "+ 附件"));
      tools.append(disposition(item, true));
      actions.append(tools);
      row.append(title, zh, authors(item), journal, actions);
      rows.append(row);
      if (unfolded.has(item.id)) rows.append(...attachmentRows());
    }
    $("library-rows").replaceChildren(rows);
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
  function renderInspector() {
    const item = currentItem(), info = $("library-info");
    $("library-detail-content").hidden = !item;
    info.replaceChildren();
    if (!item) {
      info.textContent = "选择文献以查看详情与附件。";
      return;
    }
    if (editor.dataset.id !== item.id) $("library-details-pane").scrollTop = 0;
    editor.dataset.id = item.id;
    info.append(appendScientificText(el("strong"), item.title), pills(item));
    if (item.title_zh) info.append(paperTitle(item.title_zh, "lib-info-zh"));
    $("library-summary").textContent = item.ai_summary || "翻译摘要后，在这里查看论文要点。";
    for (const btn of [$("library-translate-title"), $("library-translate-abstract")]) {
      btn.dataset.translateId = item.id;
      btn.hidden = Boolean(item.trashed);
    }
    itemBusy(item.id);
    const metadata = [item.source_name || "我的文库", item.item_type, item.volume && `卷 ${item.volume}`,
      item.issue && `期 ${item.issue}`, item.pages, item.issn && `ISSN ${item.issn}`, item.url, ...(item.tags || [])];
    info.append(el("p", metadata.filter(Boolean).join(" · ")));
    const files = $("library-files");
    files.replaceChildren(...(item.attachments || []).map(file => fileRow(file, true)));
    if (!files.childElementCount) files.textContent = "暂无附件";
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
      ...(item.attachments || []).map(file => `附件 ID：${file.id} · ${file.filename || file.title}`),
    ].filter(Boolean).join("\n"));
    const prompt = [
      "请按文献 ID 调用 get_library_item 获取元数据，再调用 read_library_pdf 精读 Zotero / EndNote 本地 PDF 全文，标明来源与页码。",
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
  const qaPending = new Map(), qaDrafts = new Map();
  const qaItems = () => reader?.item ? [reader.item] : qaChecked ? selection() : [currentItem()].filter(Boolean);
  const scopeKey = ids => JSON.stringify([...ids].sort());
  function showTab(qa) {
    $("library-details-pane").hidden = qa;
    $("library-qa-pane").hidden = !qa;
    $("library-details-tab").setAttribute("aria-pressed", String(!qa));
    $("library-qa-tab").setAttribute("aria-pressed", String(qa));
    if (qa) renderQa(true);
  }
  function openQa(checked) {
    qaChecked = checked && checkedPapers.size > 0;
    showInspector(true);
    showTab(true);
    $("library-qa-question").focus();
  }
  function answerBody(text, sources = []) {
    const body = el("div", "", "lib-answer");
    for (const part of String(text || "").split(/\n\s*\n/)) {
      body.append(appendScientificText(el("p"), part));
    }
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
    return body;
  }
  function drawHistory() {
    const list = $("library-qa-messages"), pending = qaPending.get(qaKey);
    list.replaceChildren();
    for (const record of qaRecords) {
      const meta = el("div", "", "lib-row lib-qa-meta");
      meta.append(clip([record.model_label, record.created_at?.slice(0, 16).replace("T", " ")].filter(Boolean).join(" · ")));
      if (record.id) meta.append(button("删除", async () => {
        await call("deleteQaHistory", record.id);
        qaRecords = qaRecords.filter(entry => entry.id !== record.id);
        drawHistory();
      }, "lib-danger", "", "删除这条问答"));
      const question = record.question.split("\n请注明依据的页码。\n本页定位：")[0];
      list.append(el("p", question, "lib-question"), answerBody(record.answer, record.sources), meta);
    }
    if (pending) list.append(el("p", pending, "lib-question"), el("p", "正在查阅文献…", "lib-muted"));
    if (!list.childElementCount) list.append(el("p", "优先查阅本地 PDF。没有可用正文时，将依据摘要与元数据回答。", "lib-muted"));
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
  function askPapers(item_ids, question, records) {
    const history = records.slice(-6).map(({question, answer}) => ({question, answer}));
    return runAi("askLibraryPapers", [JSON.stringify({item_ids, question, history, use_writing_model: true})]);
  }
  async function submitQa(event) {
    event.preventDefault();
    const input = $("library-qa-question"), question = input.value.trim(), key = qaKey;
    if (!question || $("library-qa-submit").disabled || qaPending.has(key)) return;
    qaPending.set(key, question);
    $("library-qa-submit").disabled = true;
    input.value = "";
    drawHistory();
    try {
      const query = reader?.page ? readerQuestion(question) : question;
      const result = await askPapers(qaItems().map(item => item.id), query, qaRecords);
      if (key === qaKey) {
        ++qaRequest;
        qaRecords = qaRecords.filter(record => record.id !== result.qa.id);
        qaRecords.push(result.qa);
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
  const colors = {yellow: "黄", green: "绿", blue: "蓝", pink: "粉", purple: "紫"};
  const modes = ["original", "bilingual", "translated"];
  const pdfBatches = new Map();
  const readingHistory = new Map();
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
    if (oldDoc) oldDoc.destroy().catch(() => {});
  }
  async function openVectorDocument(session) {
    if (typeof library?.getPdfBinary !== "function" || session.info.size_bytes > 50 * 1024 * 1024) return;
    const pdfjs = await getPdfJs();
    if (!pdfjs?.TextLayer || reader !== session) return;
    let timer;
    const deadline = new Promise(resolve => { timer = setTimeout(() => resolve(null), 5000); });
    try {
      const result = await Promise.race([call("getPdfBinary", session.id), deadline]);
      if (reader !== session || !result?.ok || !result.base64) return;
      let bytes;
      if (Uint8Array.fromBase64) bytes = Uint8Array.fromBase64(result.base64);
      else {
        const binary = atob(result.base64);
        bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; ++i) bytes[i] = binary.charCodeAt(i);
      }
      session.documentTask = pdfjs.getDocument({data: bytes, isEvalSupported: false, useSystemFonts: true, verbosity: 0});
      const doc = await Promise.race([session.documentTask.promise, deadline]);
      if (!doc || reader !== session || doc.numPages !== session.info.page_count) return;
      session.documentTask = null;
      session.pdfDoc = doc;
      session.engine = "pdfjs";
    } catch {
      // Older bridges, unsupported documents and timeouts use the existing per-page renderer.
    } finally {
      clearTimeout(timer);
      if (session.documentTask) destroyDocument(session);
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
    return pageAt(node.scrollTop + node.clientHeight / 2);
  }
  function scrollPosition() {
    const pane = reader.panes[0];
    if (!pane) return {};
    const {scrollTop, scrollLeft, scrollWidth} = pane.node;
    const anchor = pageAt(scrollTop + 12), slot = pane.slots[anchor];
    return {anchor, top: (scrollTop + 12 - slot.offsetTop) / slot.offsetHeight, left: scrollLeft / scrollWidth,
      atStart: scrollTop === 0};
  }
  function disconnectPanes(keep = []) {
    clearHover();
    clearTimeout(reader.zoomTimer);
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
  function closePdf() {
    if (!reader) return;
    const {id, number, mode, zoom, qaVisible, returnFocus} = reader;
    if (reader.info) {
      try { localStorage.setItem(positionKey(id), JSON.stringify({number, mode, zoom, ...scrollPosition()})); }
      catch { /* Storage may be unavailable in a private WebEngine profile. */ }
    }
    hideCard();
    disconnectPanes();
    destroyDocument(reader);
    reader = null;
    pdfView.hidden = true;
    pdfBody.replaceChildren();
    $("library-list-view").hidden = false;
    inspector.append($("library-qa-pane"));
    showTab(qaVisible);
    if (open && returnFocus?.isConnected) returnFocus.focus({preventScroll: true});
  }
  function pdfControls() {
    const {info, number, page, mode, translated, busy, id} = reader;
    const count = info?.page_count || 0, batch = pdfBatches.get(id);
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
    if (tab === "qa") drawHistory();
  }
  async function openPdf(file) {
    closePdf();
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(positionKey(file.id))) || {}; } catch {}
    const session = {
      id: file.id, number: 1, mode: modes.includes(saved.mode) ? saved.mode : "original",
      zoom: Number.isFinite(saved.zoom) ? saved.zoom : 0, translated: [],
      engine: "image", pdfDoc: null, panes: [], pages: new Map(), sizes: [], mounted: new Set(),
      get page() { return this.pages.get(this.number); },
      busy: new Map(), figures: new Set(), tab: "results", returnFocus: document.activeElement,
      qaVisible: !$("library-qa-pane").hidden, notesRequest: 0,
    };
    reader = session;
    session.selectionTools = selectionTools(session);
    $("library-list-view").hidden = true;
    pdfView.hidden = false;
    const title = $("library-pdf-title"), filename = $("library-pdf-filename");
    title.textContent = "正在打开 PDF…";
    filename.textContent = file.filename || file.title;
    pdfBody.textContent = "";
    $("library-note-filter").value = "";
    $("library-notes-list").replaceChildren();
    $("library-pdf-results").replaceChildren(...(readingHistory.get(file.id) ||
      [el("p", "在原文上划选词句，结合上下文翻译或解释。遇到插图和扫描表格，可使用「AI 图表解读」。", "lib-muted")]));
    rangeForm.reset();
    setRange(false);
    setOutline(false);
    showAssistant(null);
    outline.replaceChildren();
    pdfControls();
    notice();
    pdfBody.focus();
    try {
      const info = await call("getPdfInfo", file.id);
      if (reader !== session) return;
      session.info = info;
      session.item = snapshot.items.find(item => item.id === info.item_id) ||
        {id: info.item_id, title: info.item_title, attachments: [file]};
      session.translated = info.translated_pages || [];
      title.replaceChildren(paperTitle(info.item_title || info.item_title_zh || "PDF"));
      filename.textContent = filename.title = info.filename || filename.textContent;
      for (const entry of info.outline || []) {
        const jump = button("", () => {
          setOutline(false);
          loadPage(entry.page);
        }, "", "", entry.title);
        jump.attributeStyleMap.set("padding-left", CSS.px(10 + clamp(entry.level, 0, 8) * 12));
        jump.append(clip(entry.title), el("span", entry.page, "lib-count"));
        outline.append(jump);
      }
      if (!outline.childElementCount) outline.append(el("p", "此 PDF 没有书签目录。", "lib-muted"));
      $("library-pdf-qa").append($("library-qa-pane"));
      $("library-qa-pane").hidden = false;
      renderQa(true);
      call("markOpened", info.item_id).catch(error => { if (reader === session) notice(error.message, true); });
      if (!info.page_count) throw new Error("PDF 中没有可读页面。");
      for (const size of info.page_sizes || []) {
        if (size.width > 0 && size.height > 0) session.sizes[size.page] = size;
      }
      session.number = clamp(saved.number || 1, 1, info.page_count);
      await openVectorDocument(session);
      if (reader !== session) return;
      buildPanes(saved);
    } catch (error) {
      if (reader !== session) return;
      title.textContent = "无法打开 PDF";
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
    if (mark) flashMark();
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
    const number = centrePage();
    // No layout queries or toolbar work between page boundaries on the scroll hot path.
    reader.minTop = slots[number].offsetTop - 8 - half;
    reader.maxTop = slots[number + 1] ? slots[number + 1].offsetTop - 8 - half : Infinity;
    if (reader.number !== number) {
      reader.translateOnLoad = null;
      reader.number = number;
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
    if (!reader.zoomTimer) reader.zoomBand = false;
    pane.syncedTop = pane.syncedLeft = null;
    for (const other of reader.panes) {
      if (other !== pane) {
        other.syncedTop = scrollTop;
        other.syncedLeft = scrollLeft;
        other.node.scrollTo(scrollLeft, scrollTop);
      }
    }
    if (reader.scrollFrame) return;
    if (preview.hidden && !linkedBlocks.size && !reader.card && !reader.flash &&
        scrollTop >= reader.minTop && scrollTop < reader.maxTop) return;
    reader.scrollFrame = requestAnimationFrame(() => {
      reader.scrollFrame = 0;
      if (!preview.hidden) {
        preview.hidden = true;
        preview.classList.remove("is-pinned");
      }
      if (linkedBlocks.size) clearHover();
      trackPage();
    });
  }
  function buildPanes(position) {
    const {mode, info} = reader;
    const columns = mode === "bilingual" ? [false, true] : [mode === "translated"];
    disconnectPanes(columns);
    const {panes} = reader;
    for (const translated of columns) {
      if (panes.some(pane => pane.translated === translated)) continue;
      const node = el("div", "", "lib-pdf-pane"), slots = [null], near = new Set();
      node.setAttribute("aria-label", translated ? "译文连续阅读" : "原文连续阅读");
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
        const slot = el("div", "", "lib-pdf-slot lib-pdf-sheet");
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
  function queuePaper() {
    if (reader.paintFrame || reader.loading || reader.drag || reader.zoomTimer) return;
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
    paint?.textTask?.cancel();
    if (dispose) {
      releaseCanvas(stage.querySelector("canvas"));
      stage.drawnWidth = 0;
      stage.remove();
    }
  }
  function queueVector() {
    const session = reader, {panes, number, mounted, pages, info} = session;
    const {node} = panes[0];
    if (!node.clientWidth || !session.fitWidth) return;
    const first = pageAt(node.scrollTop), last = pageAt(node.scrollTop + node.clientHeight);
    const distance = n => Math.max(first - n, n - last, 0);
    const radius = session.zoomBand ? 2 : 3;
    const wanted = [];
    for (let n = Math.max(first - radius, 1); n <= Math.min(last + radius, info.page_count); n++) wanted.push(n);
    wanted.sort((a, b) => distance(a) - distance(b) || Math.abs(a - number) - Math.abs(b - number));
    for (const n of mounted) {
      if (distance(n) <= radius) continue;
      // Drop large backing buffers earlier on high zoom and in the two-column view.
      const dispose = distance(n) > 8 || (distance(n) > 3 && (panes.length > 1 || session.scale > 1.5));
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
    // Start the visible page first. Only admit a neighbour after the closer stages finish.
    for (const n of wanted) {
      let painting = false;
      for (const pane of panes) {
        const slot = pane.slots[n], width = slot.attributeStyleMap.get("width").value;
        const stage = slot.firstChild || vectorStage(slot, pane.translated, n, width);
        if (!stage.paint && stage.drawnWidth !== width) paintVector(session, stage, n, width);
        painting ||= !!stage.paint;
      }
      if (painting) return;
      // Qt extracts layout on its UI thread. Let the first frame reach the screen
      // before asking for it, and don't queue layout work for prefetched pages.
      const page = pages.get(n);
      if (!distance(n) && page.waitingMetadata && !page.metadataRequested) {
        page.metadataRequested = true;
        loadMetadata(session, n, page);
      }
    }
  }
  function vectorStage(slot, translated, number, width) {
    let page = reader.pages.get(number);
    if (!page) {
      const size = reader.sizes[number] || a4;
      page = {page_width: size.width, page_height: size.height, blocks: [], annotations: [], raw_text: "",
        loadingPage: reader.pdfDoc.getPage(number), waitingMetadata: true};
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
    slot.append(stage);
    if (!page.waitingMetadata) {
      overlayLayer(page, translated, height, overlay);
      if (translated) fitText(stage, page);
      renderMarks(number);
    }
    return stage;
  }
  async function loadMetadata(session, number, page) {
    try {
      const data = await call("getPdfPage", session.id, number, false);
      if (reader !== session || session.pages.get(number) !== page) return;
      page.raw_text = data.raw_text || "";
      page.blocks = data.blocks || [];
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
        if (translated) fitText(stage, page);
      }
      renderMarks(number);
      if (session.flash?.number === number) flashMark();
      pageReady(number, page);
    } catch (error) {
      if (reader === session && session.number === number && session.pages.get(number) === page) notice(error.message, true);
    }
  }
  async function paintText(session, stage, page, viewport, paint) {
    const textContent = await (page.textContent ??= page.pdfPage.getTextContent());
    if (stage.paint !== paint) return;
    const layer = el("div", "", "textLayer lib-pdf-text");
    layer.attributeStyleMap.set("--scale-factor", String(viewport.scale));
    const textTask = new window.FireflyPdfJs.TextLayer({textContentSource: textContent, container: layer, viewport});
    paint.textTask = textTask;
    await textTask.render();
    if (stage.paint !== paint) return;
    layer.append(el("div", "", "endOfContent"));
    // Index once, including line breaks. The pointer-up path only needs two offsets.
    const offsets = new WeakMap();
    let text = "";
    for (const child of layer.children) {
      if (child.tagName === "BR") text += " ";
      else if (child.firstChild) {
        offsets.set(child.firstChild, text.length);
        text += child.textContent;
      }
    }
    stage.textIndex = {text, offsets};
    stage.textTask = textTask;
    stage.textWidth = viewport.width;
    stage.append(layer);
    if (!text.trim() && session.number === Number(stage.dataset.page)) notice("本页没有可选文字，可用「AI 图表解读」读取扫描图。");
  }
  async function paintVector(session, stage, number, width) {
    const page = session.pages.get(number), paint = {};
    stage.paint = paint;
    let canvas;
    try {
      const pdfPage = await page.loadingPage;
      if (stage.paint !== paint) return;
      page.pdfPage = pdfPage;
      const base = pdfPage.getViewport({scale: 1});
      if (!session.sizes[number]) {
        session.sizes[number] = base;
        page.page_width = base.width;
        page.page_height = base.height;
        sizePages(scrollPosition(), number);
        return;
      }
      const viewport = pdfPage.getViewport({scale: width / base.width});
      const dpr = Math.min(window.devicePixelRatio || 1, 3);
      const outputScale = Math.min(Math.max(dpr, width < 1100 ? 2 : 1.5), 4096 / Math.max(viewport.width, viewport.height));
      // Swap a finished buffer, never resize the canvas the user is reading.
      canvas = el("canvas", "", "lib-pdf-canvas");
      canvas.width = Math.round(viewport.width * outputScale);
      canvas.height = Math.round(viewport.height * outputScale);
      const canvasContext = canvas.getContext("2d", {alpha: false});
      paint.renderTask = pdfPage.render({canvasContext, viewport, transform: [outputScale, 0, 0, outputScale, 0, 0]});
      const needText = stage.dataset.translated === "false" && !stage.textTask;
      await Promise.all([paint.renderTask.promise, needText && paintText(session, stage, page, viewport, paint)]);
      if (stage.paint !== paint) return;
      if (stage.textTask && !needText) {
        const layer = stage.querySelector(".textLayer");
        layer.attributeStyleMap.set("--scale-factor", String(viewport.scale));
        layer.attributeStyleMap.delete("scale");
        stage.textTask.update({viewport});
        stage.textWidth = viewport.width;
      }
      const old = stage.querySelector("canvas");
      if (old) old.replaceWith(canvas);
      else stage.prepend(canvas);
      releaseCanvas(old);
      canvas = null;
      stage.drawnWidth = width;
    } catch (error) {
      if (stage.paint !== paint || error.name === "RenderingCancelledException") return;
      const position = scrollPosition();
      hideCard();
      disconnectPanes();
      destroyDocument(session);
      session.engine = "image";
      session.mounted.clear();
      session.pages.clear();
      buildPanes(position);
    } finally {
      releaseCanvas(canvas);
      if (stage.paint === paint) {
        stage.paint = null;
        queuePaper();
      }
    }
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
    const session = reader, {pages, sizes} = session;
    session.loading = true;
    try {
      const page = pages.get(number) || await call("getPdfPage", session.id, number, true);
      if (reader !== session) return;
      if (!/^data:image\/(?:png|jpeg|webp);base64,/i.test(page.image_data_url) ||
          !(page.page_width > 0 && page.page_height > 0)) throw new Error("无法读取页面图像或尺寸。");
      if (page.translation && !page.translation.blocks?.some(b => b.id && b.w > 0 && b.h > 0)) page.translation = null;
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
      if (reader !== session) return;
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

  function place(node, rect) {
    const css = node.attributeStyleMap;
    css.set("left", CSS.percent(rect.x * 100));
    css.set("top", CSS.percent(rect.y * 100));
    css.set("width", CSS.percent(rect.w * 100));
    css.set("height", CSS.percent(rect.h * 100));
    return node;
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
      const cached = page.fontSizes.get(node.dataset.block);
      if (cached?.text === node.textContent) {
        node.attributeStyleMap.set("font-size", CSS.px(cached.size));
        continue;
      }
      const size = node.attributeStyleMap.get("font-size").value;
      boxes.push({node, lo: 1, hi: size, size});
    }
    if (!boxes.length) return;
    for (let pass = 0; pass < 7; ++pass) {
      for (const box of boxes) {
        const {node, size} = box;
        if (node.scrollHeight > node.clientHeight || node.scrollWidth > node.clientWidth) box.hi = size;
        else box.lo = size;
      }
      for (const box of boxes) {
        box.size = pass === 6 ? box.lo : (box.lo + box.hi) / 2;
        box.node.attributeStyleMap.set("font-size", CSS.px(box.size));
      }
    }
    for (const {node, size} of boxes) page.fontSizes.set(node.dataset.block, {text: node.textContent, size});
  }
  function pageStage(slot, page, translated) {
    const frame = el("div", "", "lib-pdf-frame"), stage = el("div", "", "lib-pdf-page-stage");
    const height = paperWidth * page.page_height / page.page_width;
    stage.dataset.page = slot.dataset.page;
    stage.dataset.translated = translated;
    stage.attributeStyleMap.set("width", CSS.px(paperWidth));
    stage.attributeStyleMap.set("height", CSS.px(height));
    stage.attributeStyleMap.set("transform", `scale(${slot.attributeStyleMap.get("width").value / paperWidth})`);
    const image = el("img", "", "lib-pdf-page-img");
    image.src = page.image_data_url;
    image.decoding = "async";
    image.alt = `第 ${slot.dataset.page} 页${translated ? "译文" : "原文"}`;
    image.draggable = false;
    if (!translated) stage.append(textLayer(page, height));
    stage.append(overlayLayer(page, translated, height));
    frame.append(image, stage, el("div", "", "lib-pdf-annot-layer"));
    if (!translated) frame.append(el("div", "", "lib-pdf-live-selection"));
    slot.append(frame);
    fitText(stage, page);
  }
  function overlayLayer(page, translated, height, layer = el("div", "", "lib-pdf-overlay-layer")) {
    const translations = new Map((translated && page.translation?.blocks || []).map(b => [b.id, b]));
    for (const [index, source] of page.blocks.entries()) {
      const block = translations.get(source.id) || source;
      const cover = translated && block.translatable && block.translation?.trim() || "";
      // Keep each mask and its text together so later chunks leave other blocks intact.
      const previous = layer.children[index];
      if (previous?.textContent === cover) continue;
      const node = place(el("div", cover, cover ? "lib-pdf-trans-block" : "lib-pdf-block"), block);
      let group = node;
      node.dataset.block = source.id;
      if (cover) {
        node.dataset.kind = block.kind;
        const compact = ["table", "figure_label"].includes(block.kind);
        // Erase only printed lines in multi-line boxes, keeping table rules and inset figures visible.
        if (source.line_rects?.length > 1) {
          node.classList.add("lib-masked");
          group = el("div");
          for (const rect of source.line_rects) group.append(place(el("span", "", "lib-pdf-paper"), rect));
          group.append(node);
        }
        const size = height * Math.min(block.h, (block.font_size_norm || block.h) * (compact ? .94 : 1.08));
        node.attributeStyleMap.set("font-size", CSS.px(size));
        const align = ["center", "left", "right", "justify"].includes(block.align) ? block.align : "left";
        node.attributeStyleMap.set("text-align", compact ? "center" : align);
      }
      if (previous) previous.replaceWith(group);
      else layer.append(group);
    }
    return layer;
  }
  const a4 = {width: 595.28, height: 841.89};
  function updateZoom() {
    const {zoom, fitWidth, sizes, number} = reader;
    reader.scale = zoom || fitWidth / ((sizes[number] || a4).width * 96 / 72);
    $("library-pdf-zoom").textContent = `${Math.round(reader.scale * 100)}%`;
    $("library-pdf-fit").setAttribute("aria-pressed", String(!zoom));
  }
  function sizePages(position, changedPage) {
    if (!reader?.panes.length || !pdfBody.clientWidth) return;
    const {panes, sizes, zoom, info} = reader;
    const {slots, node} = panes[0];
    const fitWidth = Math.max(1, Math.min(...panes.map(p => p.node.clientWidth)) - 24);
    const resize = !!position || zoom !== reader.lastZoom || (!zoom && fitWidth !== reader.fitWidth);
    const viewHeight = node.clientHeight;
    if (!resize && reader.viewHeight === viewHeight) return;
    position ??= scrollPosition();
    reader.fitWidth = fitWidth;
    reader.lastZoom = zoom;
    reader.viewHeight = viewHeight;
    if (resize && reader.engine === "pdfjs" && reader.mounted.size && !changedPage) {
      const session = reader;
      clearTimeout(session.zoomTimer);
      session.zoomBand = true;
      session.zoomTimer = setTimeout(() => {
        session.zoomTimer = 0;
        if (reader === session) queuePaper();
      }, 90);
    }
    const through = resize ? changedPage || info.page_count : 0;
    for (let n = changedPage || 1; n <= through; n++) {
      const size = sizes[n] || a4;
      const width = zoom ? size.width * 96 / 72 * zoom : fitWidth;
      for (const {slots} of panes) {
        const slot = slots[n], stage = reader.mounted.has(n) && slot.querySelector(".lib-pdf-page-stage");
        slot.attributeStyleMap.set("width", CSS.px(width));
        slot.attributeStyleMap.set("height", CSS.px(width * size.height / size.width));
        if (!stage) continue;
        if (reader.engine === "pdfjs") {
          stopVector(stage);
          const overlay = stage.querySelector(".lib-pdf-overlay");
          overlay.attributeStyleMap.set("transform", `scale(${width / paperWidth})`);
          if (changedPage) overlay.attributeStyleMap.set("height", CSS.px(paperWidth * size.height / size.width));
          if (stage.textTask) stage.querySelector(".textLayer").attributeStyleMap.set("scale", String(width / stage.textWidth));
        } else stage.attributeStyleMap.set("transform", `scale(${width / paperWidth})`);
      }
    }
    // Even a very short landscape page at either end must be reachable by the viewport centre.
    const edge = slot => CSS.px(Math.max(12, viewHeight / 2 - slot.attributeStyleMap.get("height").value + 1));
    const first = edge(slots[1]), last = edge(slots.at(-1));
    for (const pane of panes) {
      pane.node.attributeStyleMap.set("padding-top", first);
      pane.node.attributeStyleMap.set("padding-bottom", last);
    }
    const anchor = slots[position.anchor] || slots[reader.number];
    const atStart = position.atStart ?? (reader.number === 1 && !position.top);
    const top = atStart ? 0 : anchor.offsetTop - 12 + (position.top || 0) * anchor.offsetHeight;
    const left = (position.left || 0) * node.scrollWidth;
    for (const pane of panes) pane.node.scrollTo(left, top);
    updateZoom();
    trackPage();
    if (reader.engine === "pdfjs") queuePaper();
  }
  function setMode(mode, translate = true) {
    if (translate) for (const task of reader.busy.values()) task.reveal = false;
    if (mode === reader.mode || !reader.panes.length) return;
    const position = scrollPosition();
    hideCard();
    reader.mode = mode;
    buildPanes(position);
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
    if (reader.number === number) pdfControls();
    if (reader.mode === "original") return;
    const stage = reader.panes.find(p => p.translated).slots[number].querySelector(".lib-pdf-page-stage");
    if (!stage) return;
    overlayLayer(page, true, paperWidth * page.page_height / page.page_width, stage.querySelector(".lib-pdf-overlay-layer"));
    fitText(stage, page);
  }
  async function translatePage() {
    const session = reader, {id, busy} = session;
    const number = centrePage(), page = session.pages.get(number);
    if (!page?.blocks.some(b => b.translatable) || busy.has(number) || pdfBatches.has(id)) return;
    const previous = page.translation;
    // Match the layout translator's language filter, which also skips already-Chinese text.
    const total = page.blocks.filter(({translatable, text = ""}) => {
      if (!translatable) return false;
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
        pending.partial = {blocks: event.blocks, model_label: event.model_label};
        applyTranslation(event.page_number, pending.partial);
        reveal();
      });
      if (reader !== session) return;
      session.translated = result.translated_pages || [...new Set([...session.translated, number])];
      applyTranslation(number, result);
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
    page.refreshing = call("getPdfPage", id, number, false).then(data => {
      if (reader?.pages.get(number) !== page || !data.translation) return;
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
    const batch = {total: end - start + 1, done: 0, cached: 0, failed: 0, stopping: false};
    pdfBatches.set(id, batch);
    setRange(false);
    pdfControls();
    notice();
    try {
      // The bridge prepares at most 30 pages per task. Continue from its acknowledged range.
      while (start <= end && !batch.stopping) {
        const {done, cached, failed} = batch;
        let through = Math.min(end, start + 29);
        const update = event => {
          if (event.end_page) through = event.end_page;
          batch.task = event.task_id;
          if (event.done != null) batch.done = done + event.done;
          else if (event.status === "done") batch.done = done + through - start + 1;
          if (event.cached != null) batch.cached = cached + event.cached;
          if (event.failed != null) batch.failed = failed + event.failed;
          if (reader?.id !== id) return;
          reader.translated = event.translated_pages || reader.translated;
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

  function renderMarks(number, flashId) {
    const page = reader.pages.get(number);
    if (!page) return;
    for (const {slots} of reader.panes) {
      const layer = slots[number].querySelector(".lib-pdf-annot-layer");
      if (!layer) continue;
      layer.replaceChildren();
      const pins = slots[number].querySelector(".lib-pdf-note-pins");
      pins?.replaceChildren();
      for (const mark of page.annotations || []) {
        mark.rects.forEach((rect, index) => {
          const bar = place(el("span", "", "lib-pdf-mark"), rect);
          bar.dataset.annotation = mark.id;
          bar.dataset.color = mark.color;
          if (index === mark.rects.length - 1 && mark.note) {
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
    resume?.layer?.classList.remove("selecting");
    reader.card?.stage.parentElement?.querySelector(".lib-pdf-live-selection")?.replaceChildren();
    reader.card = reader.drag = reader.pending = null;
    if (resume) queuePaper();
    popover.hidden = preview.hidden = true;
    popover.classList.remove("lib-selection-above", "lib-selection-below");
    preview.classList.remove("is-pinned");
    popover.replaceChildren();
  }
  function positionPopup(node, x, top, bottom) {
    const bounds = pdfView.getBoundingClientRect();
    node.classList.remove("lib-selection-above", "lib-selection-below");
    node.hidden = false;
    const y = top - bounds.top - node.offsetHeight - 8;
    node.attributeStyleMap.set("left", CSS.px(clamp(x - bounds.left - node.offsetWidth / 2, 4, bounds.width - node.offsetWidth - 4)));
    node.attributeStyleMap.set("top", CSS.px(clamp(y < 4 ? bottom - bounds.top + 8 : y, 4, bounds.height - node.offsetHeight - 4)));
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
      if (!`${mark.quote_text} ${mark.note} 第${mark.page_number}页`.toLowerCase().includes(search)) continue;
      const entry = button("", () => {
        if (reader.mode === "translated") setMode("original");
        if (pdfSide.offsetWidth > pdfView.clientWidth / 2) showAssistant(null);
        loadPage(mark.page_number, mark);
      }, "lib-note-entry", "", `跳至第 ${mark.page_number} 页`);
      entry.dataset.color = mark.color;
      entry.append(el("span", `第 ${mark.page_number} 页`, "lib-muted"), el("span", mark.quote_text));
      if (mark.note) entry.append(el("strong", mark.note));
      list.append(entry);
    }
    if (!list.childElementCount) list.append(el("p", search ? "没有匹配的标注。" : "划选原文，点击颜色即可高亮。", "lib-muted"));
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
      if (w <= 0 || h <= 0) continue;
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
    const text = sel.toString().replace(/\s+/g, " ").trim();
    if (!text) return;
    const range = sel.getRangeAt(0);
    const bounds = stage.getBoundingClientRect();
    const rects = selectionRects(range, bounds);
    if (!rects.length) return;
    const {text: full, offsets} = stage.textIndex;
    const start = offsets.has(range.startContainer) ? offsets.get(range.startContainer) + range.startOffset : Math.max(0, full.indexOf(text));
    const end = offsets.has(range.endContainer) ? offsets.get(range.endContainer) + range.endOffset : start + text.length;
    const context_text = full.slice(Math.max(0, start - 300), end + 300).replace(/\s+/g, " ").trim();
    showSelection(stage, {text, rects, context_text}, bounds);
  }
  function captureSelection(expectedStage) {
    const selection = window.getSelection();
    if (!reader || !selection || selection.isCollapsed || !selection.rangeCount || reader.card?.mark) return;
    if (reader.engine === "pdfjs") return nativeSelection(selection, expectedStage);
    const range = selection.getRangeAt(0);
    const start = range.startContainer;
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
    if (session.engine === "pdfjs") {
      try { captureSelection(stage); }
      finally { drag.layer.classList.remove("selecting"); }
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
    row.append(palette(save),
      button("写批注", () => save("yellow", true)),
      button("上下文翻译", () => readerResult("translate", session.card)),
      button("语境解释", () => readerResult("explain", session.card)),
      button("问 AI", () => askQuote(session.card.data.quote_text, session.card.data.page_number)));
    return row;
  }
  function showSelection(stage, {text, rects, start_idx, end_idx, context_text}, bounds) {
    const number = Number(stage.dataset.page), page = reader.pages.get(number);
    if (!page || !stage.isConnected) return;
    if (start_idx != null && reader.card?.stage === stage && reader.card.data?.start_idx === start_idx && reader.card.data.end_idx === end_idx) return;
    const view = bounds && pdfView.getBoundingClientRect();
    if (reader.card) hideCard();
    const data = {quote_text: text, rects, start_idx, end_idx, attachment_id: reader.id,
      item_id: reader.info.item_id, page_number: number};
    const context = context_text?.trim() || Array.from(page.raw_text || "")
      .slice(Math.max(0, start_idx - 240), end_idx + 240).join("").replace(/\s+/g, " ").trim();
    const card = {data, stage, rect: rects[0], context};
    reader.card = card;
    const live = !bounds ? stage.parentElement?.querySelector(".lib-pdf-live-selection") : null;
    live?.replaceChildren(...rects.map(rect => place(el("span"), rect)));
    popover.replaceChildren(reader.selectionTools);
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
  async function readerResult(action, card) {
    const session = reader, {id, info} = session;
    const number = card?.data.page_number ?? centrePage();
    const figures = action === "figures";
    const label = {translate: "上下文翻译", explain: "语境解释", figures: "AI 图表解读"}[action];
    const list = $("library-pdf-results"), entry = el("article", "", "lib-card");
    const result = el("div", "正在分析…", "lib-answer"), status = el("p", "", "lib-muted");
    const contextLabel = action === "translate" ? "已结合上下文翻译" : "已结合上下文解释";
    const output = card && el("div", "", "lib-answer"), floating = el("div", "正在分析…");
    const hint = el("p", "", "lib-muted");
    const isActive = () => card && session.card === card && card.output === output;
    let streamed = "", model = "", frame = 0;
    function paint(final = false) {
      frame = 0;
      const text = [card?.context && contextLabel, model].filter(Boolean).join(" · ");
      status.textContent = text;
      const targets = [result];
      if (isActive()) {
        hint.textContent = text;
        targets.push(floating);
      }
      for (const target of targets) {
        if (final) {
          target.replaceChildren();
          window.fireflyMarkdown.render(target, streamed);
        } else target.textContent = streamed;
      }
      if (isActive()) positionCard();
    }
    function progress(event) {
      if (event.status !== "delta") return;
      // The bridge sends the complete draft so far, including any corrections.
      streamed = event.result_text ?? streamed;
      model = event.model_label || model;
      if (!frame) frame = requestAnimationFrame(() => paint());
    }
    entry.append(el("strong", `${label} · 第 ${number} 页`));
    if (card) entry.append(el("p", card.data.quote_text, "lib-muted"));
    entry.append(result, status);
    if (!list.querySelector("article")) list.replaceChildren();
    list.prepend(entry);
    if (list.childElementCount > 50) list.lastChild.remove();
    readingHistory.delete(id);
    readingHistory.set(id, [...list.children]);
    if (readingHistory.size > 8) readingHistory.delete(readingHistory.keys().next().value);
    showAssistant("results");
    list.scrollTop = 0;
    if (figures) {
      session.figures.add(number);
      pdfControls();
    } else {
      card.output?.remove();
      card.output = output;
      output.append(hint, floating);
      popover.append(output);
    }
    try {
      const {quote_text, start_idx, end_idx} = card?.data || {};
      const response = figures ? await runAi("translatePageFigures", [id, number]) :
        await runAi("translateSelection", [JSON.stringify({text: quote_text, action, paper_title: info.item_title,
          context_text: card.context, attachment_id: id, page_number: number, start_idx, end_idx})], progress);
      cancelAnimationFrame(frame);
      streamed = response.result_text || streamed;
      model = response.model_label || model;
      paint(true);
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

  function dismissReaderLayer() {
    if (reader.card || reader.pending || reader.drag || !preview.hidden) {
      hideCard();
      if (reader.engine === "image") window.getSelection().removeAllRanges();
    }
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
    const mark = page.annotations?.findLast(a => a.rects.some(contains));
    const block = page.blocks.find(contains);
    return {stage, mark, rect: mark?.rects.find(contains), block};
  }
  const linkedBlocks = new Set();
  let hoverFrame = 0, hoverEvent;
  function clearHover() {
    cancelAnimationFrame(hoverFrame);
    hoverFrame = 0;
    hoverEvent = null;
    for (const node of linkedBlocks) node.classList.remove("is-linked");
    linkedBlocks.clear();
    if (!preview.classList.contains("is-pinned")) preview.hidden = true;
  }
  function hoverPage(event, pin = false) {
    if (!reader || event.buttons || reader.drag || reader.pending || reader.card || reader.mode === "original" ||
        preview.classList.contains("is-pinned")) return;
    const {stage, block, mark} = pageHit(event);
    if (stage) stage.classList.toggle("over-mark", !!mark);
    if (!pin && block && [...linkedBlocks].some(node => node.dataset.block === block.id && stage.contains(node))) return;
    clearHover();
    if (!stage) return;
    if (!block) return;
    if (reader.mode === "bilingual") {
      for (const {slots} of reader.panes) {
        const node = slots[stage.dataset.page].querySelector(`[data-block="${CSS.escape(block.id)}"]`);
        if (node) {
          node.classList.add("is-linked");
          linkedBlocks.add(node);
        }
      }
    }
    const translated = event.target.closest(".lib-pdf-trans-block");
    if (translated) {
      const box = translated.getBoundingClientRect();
      preview.replaceChildren();
      if (reader.mode === "translated") preview.append(el("p", block.text));
      if (pin || translated.attributeStyleMap.get("font-size").value * box.width / translated.offsetWidth < 12) {
        preview.append(el("p", translated.textContent));
      }
      preview.classList.toggle("is-pinned", pin);
      if (preview.childElementCount) positionPopup(preview, event.clientX, box.top, box.bottom);
    }
  }

  function bindReader() {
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
      });
    }
    pdfBody.addEventListener("wheel", event => {
      if (!event.ctrlKey || !reader?.panes.length || !event.deltaY) return;
      event.preventDefault();
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? pdfBody.clientHeight : 1);
      reader.zoom = clamp(reader.scale * Math.exp(-clamp(delta, -150, 150) * .0015), .2, 4);
      sizePages();
    }, {passive: false});
    $("library-pdf-outline-toggle").addEventListener("click", () => setOutline(outline.hidden));
    $("library-pdf-side-toggle").addEventListener("click", () => showAssistant(pdfSide.hidden ? reader.tab : null));
    $("library-pdf-side-close").addEventListener("click", () => showAssistant(null));
    pdfSide.addEventListener("click", event => {
      const tab = event.target.closest("[data-reader-tab]")?.dataset.readerTab;
      if (tab) showAssistant(tab);
    });
    $("library-note-filter").addEventListener("input", drawNotes);
    bind($("library-notes-export"), async () => {
      const result = await call("exportPdfAnnotations", reader.id);
      if (!result.markdown || !await window.fireflyCopyText(result.markdown)) throw new Error("导出笔记失败。");
      notice(`已复制 ${result.count || 0} 条标注。`);
    });
    document.addEventListener("mousedown", event => {
      if (!reader || popover.contains(event.target) || preview.contains(event.target)) return;
      hideCard();
      clearHover();
      if (event.button !== 0) return;
      const stage = event.target.closest('.lib-pdf-page-stage[data-translated="false"]');
      if (reader.engine === "pdfjs") {
        const layer = event.target.closest(".textLayer");
        if (stage && layer) {
          layer.classList.add("selecting");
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
    document.addEventListener("mouseup", finishSelection);
    window.addEventListener("blur", () => { if (reader?.drag) hideCard(); });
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
      if (!reader || event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey ||
          event.target.closest("input, textarea, select, [contenteditable], .mode-switch, [role=separator]") || document.querySelector("dialog[open]")) return;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        loadPage(reader.number + (event.key === "ArrowLeft" ? -1 : 1));
      }
    });
    new ResizeObserver(() => sizePages()).observe(pdfBody);
    pdfBody.addEventListener("mousemove", event => {
      if (reader?.mode !== "bilingual" || reader.drag || event.buttons) return;
      hoverEvent = event;
      if (!hoverFrame) hoverFrame = requestAnimationFrame(() => {
        hoverFrame = 0;
        hoverPage(hoverEvent);
      });
    });
    pdfBody.addEventListener("mouseleave", clearHover);
    pdfBody.addEventListener("click", event => {
      if (reader?.pending || reader?.card || !window.getSelection().isCollapsed) return;
      const {stage, mark, rect} = pageHit(event);
      if (mark) editMark(mark, stage, rect);
      else hoverPage(event, true);
    });
  }

  function showAdd() {
    targetCollection = filter.collection_id;
    const name = snapshot.collections.find(c => c.id === targetCollection)?.name || "我的文库";
    for (const span of addDialog.querySelectorAll(".lib-destination")) span.textContent = `“${name}”`;
    fillForm(manual, {collection_ids: targetCollection ? [targetCollection] : []});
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
      actions.append(button("立即同步", () => syncSource(source.id)), label, button("断开连接", async () => {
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
  function bindDialogs() {
    for (const dialog of [addDialog, connectDialog]) {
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
    bind(manual, () => add("saveItem", payload({
      ...Object.fromEntries(new FormData(manual)), collection_ids: checkedIds(manual), auto_enrich_metrics: true,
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
      if (event?.task_id) receiveAi(event);
    });
    aiDialog.querySelector("[data-lib-close]").addEventListener("click", () => aiDialog.close());
    bind($("library-ai-model-btn"), () => openAi(false));
    bind($("library-pdf-model-btn"), () => openAi(false));
    bind($("library-batch-translate"), () => openAi(true));
    aiForm.elements.mode.addEventListener("change", modelMode);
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
    bind($("library-selection-translate"), () => {
      if (checkedPapers.size) return startBatch([...checkedPapers], {
        overwrite_existing: true, overwrite_zotero: true, translate_abstract: false,
      });
    });
    bind($("library-selection-copy"), () => copyCitation([...checkedPapers]));
    $("library-selection-send").addEventListener("click", () => send(selection()));
    $("library-details-tab").addEventListener("click", () => showTab(false));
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
      const question = $("library-qa-question").value.trim() || qaPending.get(qaKey) || qaRecords.at(-1)?.question;
      send(qaItems(), reader?.page ? readerQuestion(question || "精读并分析本页。") : question);
    });
    const zh = editor.elements.title_zh.closest("label");
    const row = editor.querySelector(".lib-title-edit");
    zh.replaceWith(row);
    row.prepend(zh);
    row.after($("library-ai-abstract"));
    bind($("library-translate-title"), () => translateItem(currentItem(), false));
    bind($("library-translate-abstract"), () => translateItem(currentItem(), true));
  }
  function init(libraryBridge) {
    library = libraryBridge;
    for (const form of [manual, editor]) {
      form.querySelector(".lib-fields").append($("library-fields-template").content.cloneNode(true));
    }
    bindDialogs();
    bindAi();
    bindReader();
    $("writing-library-toggle").addEventListener("click", () => setLibraryOpen(true));
    $("writing-projects-tab").addEventListener("click", () => setLibraryOpen(false));
    $("writing-library-refresh").addEventListener("click", () => { notice(); refreshConfig(); refresh(); });
    $("writing-library-add").addEventListener("click", showAdd);
    $("writing-library-connect").addEventListener("click", showConnect);
    bind($("writing-library-sync"), () => syncSource(""));
    search.addEventListener("input", () => {
      filter.query = search.value.trim();
      filter.limit = pageSize;
      $("library-scroll").scrollTop = 0;
      schedule(220);
    });
    $("library-more").addEventListener("click", () => { filter.limit += pageSize; refresh(); });
    $("library-detail-toggle").addEventListener("click", () => showInspector(inspector.hidden));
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
    bind($("library-enrich"), enrich);
    bind($("library-attach"), () => attach(currentItem()));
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
