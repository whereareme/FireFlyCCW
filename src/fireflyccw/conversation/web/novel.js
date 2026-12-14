"use strict";

window.FireflyNovel = (() => {
  const $ = id => document.getElementById(id);
  const bibleFields = {
    title: "故事名", genre: "题材", pov: "叙事视角", tone_style: "文风基调",
    premise: "核心梗概", world_rules: "世界观铁律", style_taboos: "避雷禁区",
  };
  const threadStates = {open: "待回收", progressed: "推进中", resolved: "已回收"};
  const chapterStates = {planned: "待写", drafted: "已起草", polished: "已润色"};
  const forms = ["char", "thread", "chapter", "bible"];
  let novel, chat, result = null, open = false, generation = 0, request = 0;

  function node(tag, text = "", className = "") {
    const value = document.createElement(tag);
    value.textContent = text;
    if (className) value.className = className;
    return value;
  }
  function button(text, action, className = "secondary-button") {
    const value = node("button", text, className);
    value.type = "button";
    value.addEventListener("click", () => action(value));
    return value;
  }
  function status(message = "", error = false) {
    $("writing-novel-status").textContent = message;
    $("writing-novel-status").dataset.error = String(error);
  }
  function call(name, args, done) {
    if (typeof novel?.[name] !== "function") {
      done({ok: false, error: "小说桥接不可用，请重新打开窗口。"});
      return;
    }
    try {
      novel[name](...args, raw => {
        let value;
        try { value = JSON.parse(raw); } catch { value = null; }
        done(value && typeof value === "object" && !Array.isArray(value)
          ? value : {ok: false, error: "无法读取小说数据，请刷新重试。"});
      });
    } catch (error) { done({ok: false, error: error.message || "小说操作失败。"}); }
  }
  function start(mode, prompt = "") {
    document.querySelector(`[data-novel-mode="${mode}"]`)?.click();
    const input = $("input");
    if (prompt) input.value = prompt;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    input.focus();
  }
  function empty(target, message) {
    const box = node("div", "", "novel-empty"), actions = node("div", "", "novel-card-actions");
    actions.append(
      button("建立故事总纲", () => start("bible")),
      button("推演第一章大纲", () => start("outline"))
    );
    box.append(node("p", chat?.active_project ? message : "选择一个写作项目，让人物与伏笔随故事沉淀。"), actions);
    target.append(box);
  }
  function fields(entries) {
    const list = node("dl", "", "novel-fields");
    for (const [label, value] of entries) {
      list.append(node("dt", label), node("dd", value || "尚待补充"));
    }
    return list;
  }
  function mutate(control, epoch, name, args, done = () => {}) {
    if (epoch !== generation || control.disabled) return;
    if (chat?.mode !== "writing" || !chat.active_project) {
      status("请先选择写作项目。", true); return;
    }
    control.disabled = true;
    call(name, args, value => {
      if (epoch !== generation) return;
      control.disabled = false;
      if (value.project_id !== undefined && value.project_id !== chat.active_project) return;
      const field = {
        saveStoryBible: "story_bible", saveCharacter: "character",
        savePlotThread: "plot_thread", setPlotThreadStatus: "plot_thread",
        saveChapterCard: "chapter_card",
      }[name] || "deleted";
      if (!value.ok || !value[field]) {
        status(value.error || "操作未完成，条目可能已被删除，请刷新重试。", true); return;
      }
      done();
      refresh();
    });
  }
  function deleteButton(epoch, method, key, label) {
    const control = button("", value => mutate(value, epoch, method, [key]), "explorer-icon-btn novel-delete");
    control.title = label; control.setAttribute("aria-label", label);
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7");
    svg.append(path); control.append(svg);
    return control;
  }
  function characterCard(item) {
    const epoch = generation, card = node("article", "", "novel-card");
    card.dataset.charKey = item.char_key;
    const heading = node("div", "", "novel-card-heading");
    heading.append(node("h3", item.name), node("span", item.role || "角色", "novel-chip"));
    card.append(heading, fields([
      ["性格", item.personality], ["口癖", item.speech_style], ["当前状态", item.current_state],
    ]));
    const boundary = node("div", "", "novel-knowledge");
    boundary.append(node("strong", "知情边界"), node("p", item.knowledge_boundary || "尚待明确"));
    const actions = node("div", "", "novel-card-actions");
    actions.append(button("写TA戏份", () => {
      if (epoch === generation) start("draft", `请撰写${item.name}的戏份（char_key: ${item.char_key}），遵循人物性格、口癖与当前状态，严格核对知情边界：${item.knowledge_boundary || "请先查询设定集"}。`);
    }), deleteButton(epoch, "deleteCharacter", item.char_key, "删除人物"));
    card.append(boundary, actions);
    return card;
  }
  function threadCard(item) {
    const epoch = generation, card = node("article", "", "novel-card");
    card.dataset.threadId = String(item.id);
    if (item.thread_type === "foreshadowing" && item.status !== "resolved") card.classList.add("novel-unresolved");
    card.append(node("h3", item.title), node("span", threadStates[item.status] || item.status, "novel-chip"),
      fields([["类型", {foreshadowing: "伏笔", arc: "角色弧光", timeline: "时间线"}[item.thread_type]],
        ["埋设章节", item.setup_chapter], ["回收章节", item.payoff_chapter], ["详情", item.detail]]));
    const next = {open: ["推进", "progressed"], progressed: ["标记回收", "resolved"], resolved: ["重开", "open"]}[item.status];
    const actions = node("div", "", "novel-card-actions");
    if (next) actions.append(button(next[0], control => mutate(control, epoch, "setPlotThreadStatus", [item.id, next[1]])));
    actions.append(deleteButton(epoch, "deletePlotThread", item.id, "删除伏笔"));
    card.append(actions);
    return card;
  }
  function chapterCard(item) {
    const epoch = generation, card = node("article", "", "novel-card");
    card.dataset.chapterKey = item.chapter_key;
    card.append(node("h3", `${item.order_index} · ${item.title}`),
      node("span", chapterStates[item.status] || item.status, "novel-chip"),
      fields([["章节标识", item.chapter_key], ["POV", item.pov_character], ["目标冲突", item.goal_conflict], ["章末钩子", item.hook]]));
    const actions = node("div", "", "novel-card-actions");
    actions.append(button("按纲续写", () => {
      if (epoch === generation) start("draft", `请按章节细纲续写《${item.title}》（chapter_key: ${item.chapter_key}），POV：${item.pov_character || "按设定"}，目标冲突：${item.goal_conflict || "查询章节卡"}，章末钩子：${item.hook || "查询章节卡"}。先核对人物知情边界与待回收伏笔。`);
    }), deleteButton(epoch, "deleteChapterCard", item.chapter_key, "删除章节"));
    card.append(actions);
    return card;
  }
  function setEditing(editing) {
    $("writing-novel-bible-form").hidden = !editing;
    $("writing-novel-bible-edit").setAttribute("aria-expanded", String(editing));
  }
  function render() {
    const state = result?.state;
    $("writing-novel-project").textContent = result?.project_name || "尚未选择项目";
    let count = 0;
    for (const [id, key, card, message] of [
      ["character", "characters", characterCard, "还没有人物卡。先为故事登记一位人物。"],
      ["thread", "plot_threads", threadCard, "还没有伏笔或时间线。把值得回收的线索记下来。"],
      ["chapter", "chapter_cards", chapterCard, "还没有章节细纲。从第一章的目标冲突开始。"],
    ]) {
      const target = $(`writing-novel-${id}-list`), items = Array.isArray(state?.[key]) ? state[key] : [];
      target.replaceChildren();
      items.forEach(item => target.append(card(item)));
      count += items.length;
      if (!items.length) empty(target, message);
    }
    const badge = $("writing-novel-badge");
    badge.textContent = count > 99 ? "99+" : count ? String(count) : "";
    badge.hidden = !count;
    const summary = $("writing-novel-bible-summary"), bible = state?.story_bible;
    summary.replaceChildren();
    if (bible && Object.keys(bibleFields).some(key => bible[key])) {
      const card = node("article", "", "novel-card");
      card.append(fields(Object.entries(bibleFields).map(([key, label]) => [label, bible[key]])));
      summary.append(card);
    } else empty(summary, "还没有故事总纲。先定下故事的方向与铁律。");
    window.FireflyWritingPane?.sync();
  }
  function refresh() {
    const current = ++request, epoch = generation;
    if (chat?.mode !== "writing" || !chat.active_project) {
      result = null; status(); render(); return;
    }
    status("正在读取小说设定集…");
    call("novelState", [], value => {
      if (current !== request || epoch !== generation) return;
      if (value.project_id !== undefined && value.project_id !== chat.active_project) return;
      result = value.ok ? value : null;
      render();
      status(value.ok ? "" : value.error || "读取小说设定集失败。", !value.ok);
    });
  }
  function setNovelOpen(next) {
    open = Boolean(next && chat?.mode === "writing" && chat?.writing_track === "novel");
    if (open) {
      window.FireflyWritingPane?.setLastTab("novel");
      window.FireflyLibrary?.setLibraryOpen?.(false);
      window.workspaceUI?.setOpen(false, true);
      window.FireflyReading?.setReadingOpen(false);
      window.FireflyMemory?.setWritingOpen(false);
    }
    $("writing-novel-panel").hidden = !open;
    $("writing-novel-toggle").setAttribute("aria-expanded", String(open));
    $("writing-novel-toggle").classList.toggle("active", open);
    if (open) refresh();
    window.FireflyWritingPane?.sync();
  }
  function context(value) {
    const changed = chat?.mode !== value?.mode || chat?.active_project !== value?.active_project;
    chat = {...value};
    if (changed) {
      ++generation; ++request; result = null;
      for (const kind of forms) {
        const form = $(`writing-novel-${kind}-form`);
        form.reset();
        form.querySelector('button[type="submit"]').disabled = false;
        const drawer = form.closest("details");
        if (drawer) drawer.open = false;
      }
      setEditing(false); status(); render();
    }
    if (chat.mode !== "writing") setNovelOpen(false);
    window.FireflyWritingPane?.setMode(chat.mode);
    window.FireflyWritingPane?.setTrack(chat.writing_track);
    if (changed) refresh();
  }
  function selectTab(tab) {
    document.querySelectorAll("[data-novel-tab]").forEach(control => {
      const active = control.dataset.novelTab === tab;
      control.setAttribute("aria-selected", String(active));
      control.tabIndex = active ? 0 : -1;
      $(`writing-novel-${control.dataset.novelTab}`).hidden = !active;
    });
  }
  function init(novelBridge, chatBridge) {
    novel = novelBridge; chat = chatBridge?.state ? {...chatBridge.state} : chat;
    $("writing-novel-toggle").addEventListener("click", () => setNovelOpen(!open));
    $("writing-novel-close").addEventListener("click", () => setNovelOpen(false));
    $("writing-novel-refresh").addEventListener("click", refresh);
    const tabs = [...document.querySelectorAll("[data-novel-tab]")];
    tabs.forEach((control, index) => {
      control.addEventListener("click", () => selectTab(control.dataset.novelTab));
      control.addEventListener("keydown", event => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
          : (index + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length;
        tabs[next].click(); tabs[next].focus();
      });
    });
    $("writing-novel-bible-edit").addEventListener("click", () => {
      const form = $("writing-novel-bible-form"), editing = form.hidden;
      if (editing) for (const key of Object.keys(bibleFields)) form.elements[key].value = result?.state?.story_bible?.[key] || "";
      setEditing(editing);
      if (editing) form.elements.title.focus();
    });
    $("writing-novel-bible-cancel").addEventListener("click", () => setEditing(false));
    for (const [kind, method] of [["char", "saveCharacter"], ["thread", "savePlotThread"],
      ["chapter", "saveChapterCard"], ["bible", "saveStoryBible"]]) {
      const form = $(`writing-novel-${kind}-form`);
      form.addEventListener("submit", event => {
        event.preventDefault();
        const data = Object.fromEntries(new FormData(form));
        if (kind === "chapter") data.order_index = Number(data.order_index);
        mutate(form.querySelector('button[type="submit"]'), generation, method, [JSON.stringify(data)], () => {
          if (kind === "bible") setEditing(false);
          else {
            form.reset();
            form.closest("details").open = false;
          }
        });
      });
    }
    novel?.changed?.connect(kind => {
      if (kind === "novel" || kind === "context") refresh();
    });
  }
  return {init, context, refresh, setNovelOpen};
})();
