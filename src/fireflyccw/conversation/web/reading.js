"use strict";

window.FireflyReading = (() => {
  const $ = id => document.getElementById(id);
  const speciesNames = {method: "方法工程", mechanism: "机理实证", hybrid: "混合研究", survey: "综述"};
  const stageNames = {triaged: "已初筛", deconstructed: "已拆解", critiqued: "已审读"};
  const fieldNames = {
    term: "术语", plain: "通俗释义", definition: "定义", name: "名称",
    from: "起点", to: "演进", why: "动机", metric: "指标", baseline: "基线",
    order: "顺序", paper: "文献", reason: "理由", page: "页码", quote: "摘录",
    cost_transfer: "代价转移", missing_exp: "缺失实验", mechanism_check: "机理核查",
    ablation: "消融分析", confounders: "混杂因子", innovation: "创新切口",
  };
  let reading, chat, result = null, open = false, tab = "papers", species = "all";
  let generation = 0, request = 0;

  function node(tag, text = "", className = "") {
    const value = document.createElement(tag);
    value.textContent = text;
    if (className) value.className = className;
    return value;
  }
  function button(text, action, className = "") {
    const value = node("button", text, className);
    value.type = "button";
    value.addEventListener("click", () => action(value));
    return value;
  }
  function status(message = "", error = false) {
    $("writing-reading-status").textContent = message;
    $("writing-reading-status").dataset.error = String(error);
  }
  function call(name, args, done) {
    if (typeof reading?.[name] !== "function") {
      done({ok: false, error: "文献桥接不可用，请重新打开窗口。"});
      return;
    }
    const receive = raw => {
      let value;
      try { value = JSON.parse(raw); } catch { value = null; }
      done(value && typeof value === "object" ? value : {ok: false, error: "无法读取文献数据，请刷新重试。"});
    };
    try { reading[name](...args, receive); }
    catch (error) { done({ok: false, error: error.message || "文献操作失败。"}); }
  }
  function hasValue(value) {
    if (value && typeof value === "object") return Object.values(value).some(hasValue);
    return value !== null && value !== undefined && String(value).trim() !== "";
  }
  function content(value) {
    if (Array.isArray(value)) {
      const list = node("ul");
      value.filter(hasValue).forEach(item => {
        const row = node("li");
        row.append(content(item));
        list.append(row);
      });
      return list;
    }
    if (value && typeof value === "object") {
      const list = node("dl");
      for (const [key, item] of Object.entries(value)) {
        if (!hasValue(item)) continue;
        const description = node("dd");
        description.append(content(item));
        list.append(node("dt", fieldNames[key] || key), description);
      }
      return list;
    }
    return node("span", String(value ?? ""));
  }
  function fields(entries) {
    const list = node("dl", "", "reading-fields");
    for (const [label, value] of entries) {
      if (!hasValue(value)) continue;
      const description = node("dd");
      description.append(content(value));
      list.append(node("dt", label), description);
    }
    return list;
  }
  function details(label, entries) {
    const section = node("details", "", "reading-details");
    section.append(node("summary", label), fields(entries));
    return section;
  }
  function start(mode, prompt = "") {
    // Reuse app.js's radio handler so the bridge, local selection and placeholder agree.
    document.querySelector(`[data-reading-mode="${mode}"]`)?.click();
    const input = $("input");
    if (prompt) input.value = prompt;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    input.focus();
  }
  function empty(target, message) {
    const box = node("div", "", "reading-empty");
    const actions = node("div", "", "reading-empty-actions");
    actions.append(
      button("开始建图", () => start("map"), "secondary-button"),
      button("拆解单篇", () => start("deconstruct"), "secondary-button")
    );
    box.append(node("p", message), actions);
    target.append(box);
  }
  function mutate(control, epoch, name, args, message) {
    if (epoch !== generation || !chat?.active_project || control.disabled) return;
    control.disabled = true;
    call(name, args, value => {
      control.disabled = false;
      if (epoch !== generation || (value.project_id !== undefined && value.project_id !== chat.active_project)) return;
      if (!value.ok || !(name === "promotePaperNote" ? value.promoted : value.deleted)) {
        status(value.error || "操作未完成，笔记可能已被删除，请刷新重试。", true);
        return;
      }
      if (name !== "promotePaperNote") refresh();
      status(message);
    });
  }
  function deleteButton(epoch, name, key) {
    const control = button("", value => mutate(value, epoch, name, [key], "已删除笔记。"), "explorer-icon-btn reading-delete");
    control.title = "删除笔记";
    control.setAttribute("aria-label", "删除笔记");
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7");
    svg.append(path); control.append(svg);
    return control;
  }
  function paperCard(paper) {
    const epoch = generation, card = node("article", "", "reading-card");
    card.dataset.paperKey = paper.paper_key;
    card.append(node("h3", paper.title || paper.paper_key),
      node("p", [paper.authors, paper.year, paper.venue].filter(Boolean).join(" · "), "reading-meta"));
    const chips = node("div", "", "reading-chips");
    chips.append(node("span", speciesNames[paper.species] || paper.species, "reading-chip"),
      node("span", stageNames[paper.reading_stage] || paper.reading_stage, "reading-chip"));
    card.append(chips, fields([
      ["痛点", paper.problem_solved || "尚待拆解"], ["切入点", paper.author_insight || "尚待拆解"],
      ["实测水位", paper.achieved_level || "尚待核实"],
    ]), details("方法机制与实验", [
      ["领域定位", paper.position_in_field], ["方法机制", paper.method_mechanics || "尚待拆解"],
      ["实验设置", paper.experiment_setup], ["局限与启发", paper.limitations_and_takeaways],
      ["证据出处", paper.evidence_anchors],
    ]));
    if (hasValue(paper.critique)) card.append(details("审读要点", [["审稿人深挖", paper.critique]]));
    const actions = node("div", "", "reading-card-actions");
    actions.append(button("继续审读", () => {
      if (epoch !== generation) return;
      start("critique", `请继续审读《${paper.title || paper.paper_key}》（paper_key: ${paper.paper_key}），重点核查消融动机、代价转移、混杂因子与创新切口，并更新文献卡片。`);
    }), deleteButton(epoch, "deletePaperNote", paper.paper_key));
    const promote = node("details", "", "reading-promote");
    const choices = node("div");
    for (const [type, label] of [["term", "术语"], ["fact", "数值"], ["claim", "主张"], ["gap", "缺口"]]) {
      choices.append(button(label, value => mutate(value, epoch, "promotePaperNote", [paper.paper_key, type, "{}"], `已将${label}写入项目记忆。`)));
    }
    promote.append(node("summary", "写入记忆"), choices);
    card.append(actions, promote);
    return card;
  }
  function mapCard(map) {
    const card = node("article", "", "reading-card");
    card.dataset.mapId = String(map.id);
    card.append(node("h3", map.topic), node("p", map.overview || "领域概览尚待补充。"));
    for (const [label, value] of [
      ["问题版图", map.subproblems], ["高频术语表", map.glossary], ["演进脉络", map.evolution],
      ["实验行规", map.experiment_norms], ["前沿水位", map.frontier_summary], ["精读路线图", map.reading_roadmap],
    ]) card.append(details(label, [["内容", hasValue(value) ? value : "尚待补充"]]));
    const actions = node("div", "", "reading-card-actions");
    actions.append(deleteButton(generation, "deleteDomainMap", map.id));
    card.append(actions);
    return card;
  }
  function render() {
    const state = result?.state;
    const papers = Array.isArray(state?.paper_notes) ? state.paper_notes : [];
    const maps = Array.isArray(state?.domain_maps) ? state.domain_maps : [];
    $("writing-reading-project").textContent = result?.project_name || "尚未选择项目";
    const count = papers.length + maps.length, badge = $("writing-reading-badge");
    badge.textContent = count > 99 ? "99+" : count ? String(count) : "";
    badge.hidden = !count;
    badge.title = `${papers.length} 篇文献 · ${maps.length} 张领域地图`;
    const paperList = $("writing-reading-paper-list"), mapList = $("writing-reading-map-list");
    paperList.replaceChildren(); mapList.replaceChildren();
    papers.filter(paper => species === "all" || paper.species === species).forEach(paper => paperList.append(paperCard(paper)));
    maps.forEach(map => mapList.append(mapCard(map)));
    const missingProject = !chat?.active_project;
    if (!paperList.children.length) empty(paperList, missingProject
      ? "选择一个写作项目，让文献笔记随项目沉淀。"
      : papers.length ? "当前物种下还没有文献，试试切换筛选或拆解一篇。" : "还没有文献卡片。从一篇论文开始，逐步积累自己的判断。");
    if (!mapList.children.length) empty(mapList, missingProject
      ? "选择一个写作项目，开始建立领域地图。"
      : "还没有领域地图。输入想入门的方向，把问题、术语与精读路线串起来。");
    document.querySelectorAll("[data-reading-species]").forEach(control =>
      control.setAttribute("aria-pressed", String(control.dataset.readingSpecies === species)));
    window.FireflyWritingPane?.sync();
  }
  function refresh() {
    const current = ++request, epoch = generation;
    if (chat?.mode !== "writing" || !chat.active_project) {
      result = null; render(); return;
    }
    status("正在读取文献笔记…");
    call("readingState", [], value => {
      if (current !== request || epoch !== generation) return;
      if (value.project_id !== undefined && value.project_id !== chat.active_project) return;
      result = value.ok ? value : null;
      render();
      status(value.ok ? "" : value.error || "读取文献笔记失败。", !value.ok);
    });
  }
  function setReadingOpen(next) {
    open = Boolean(next && chat?.mode === "writing" && chat?.writing_track !== "novel");
    if (open) {
      window.FireflyWritingPane?.setLastTab("reading");
      window.FireflyLibrary?.setLibraryOpen?.(false);
      window.workspaceUI?.setOpen(false, true);
      window.FireflyMemory?.setWritingOpen(false);
      window.FireflyNovel?.setNovelOpen(false);
    }
    $("writing-reading-panel").hidden = !open;
    $("writing-reading-toggle").setAttribute("aria-expanded", String(open));
    $("writing-reading-toggle").classList.toggle("active", open);
    if (open) refresh();
    window.FireflyWritingPane?.sync();
  }
  function context(value) {
    const changed = chat?.mode !== value?.mode || chat?.active_project !== value?.active_project;
    chat = value;
    $("writing-reading-toggle").hidden = value?.mode !== "writing" || value?.writing_track === "novel";
    if (changed) {
      ++generation; ++request;
      result = null; species = "all";
      status(); render();
    }
    if (value?.mode !== "writing") setReadingOpen(false);
    else if (changed) refresh();
    window.FireflyWritingPane?.setMode(value?.mode);
  }
  function selectTab(next) {
    tab = next;
    document.querySelectorAll("[data-reading-tab]").forEach(control => {
      const active = control.dataset.readingTab === tab;
      control.setAttribute("aria-selected", String(active));
      control.tabIndex = active ? 0 : -1;
    });
    $("writing-reading-papers").hidden = tab !== "papers";
    $("writing-reading-maps").hidden = tab !== "maps";
  }
  function init(readingBridge, chatBridge) {
    reading = readingBridge; chat = chatBridge?.state || chat;
    $("writing-reading-toggle").addEventListener("click", () => setReadingOpen(!open));
    $("writing-reading-close").addEventListener("click", () => setReadingOpen(false));
    $("writing-reading-refresh").addEventListener("click", refresh);
    const tabs = [...document.querySelectorAll("[data-reading-tab]")];
    tabs.forEach((control, index) => {
      control.addEventListener("click", () => selectTab(control.dataset.readingTab));
      control.addEventListener("keydown", event => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : 1 - index;
        tabs[next].click(); tabs[next].focus();
      });
    });
    document.querySelectorAll("[data-reading-species]").forEach(control =>
      control.addEventListener("click", () => { species = control.dataset.readingSpecies; render(); }));
    reading?.changed?.connect(kind => {
      if (kind === "reading" || kind === "context") refresh();
    });
  }
  return {init, context, refresh, setReadingOpen};
})();
