"use strict";
window.FireflyResearch = (() => {
  const $ = id => document.getElementById("research-" + id);
  const dialog = $("dialog"), input = $("text"), search = $("search");
  const modes = {
    exemplar: ["学习重点（可选）", "选择一篇有 PDF 或 Word 正文的论文。逐页核对摘录，学习论证结构、引言和方法写法。", "例如，作者怎样从冻土退化引出碳收支问题？"],
    audit: ["待核验的原稿", "逐条核对引文语境、数字与因果表述。只读到摘要或找不到原句时，报告会注明。", "粘贴含引文的段落，或从文件读取稿件"],
    review: ["待审稿件", "从领域、统计和编辑视角审读同一份稿件。填写稿件时，所选文献作为参考。留空则直接评审单篇文献的主文档。", "粘贴论文、章节或读取文件"],
    idea: ["研究设想", "先提出可检验的解释，再用另一次模型调用质疑假设。可选取相近研究的摘要与精读笔记作比较。", "例如，热融滑塌不同演化阶段的有机碳变化，能否区分侵蚀搬运与矿化损失？"],
    monitor: ["公开检索词", "沿用写作设置，OpenAlex 按近 30 天检索，其他来源按年份筛选，每次最多 10 条。开启每日更新后，在此学术项目打开期间检查，上次检索已满 24 小时才更新。", "例如，热融滑塌 土壤碳通量"],
  };
  const buttons = [...dialog.querySelectorAll("[data-research]")];
  const titles = Object.fromEntries(buttons.map(b => [b.dataset.research, b.textContent]));
  const selected = new Map(), drafts = new Map();
  let api, project = "", mode = "exemplar", data = {}, active = "", task = "", busy = false;
  let epoch = 0, request = 0, searchTimer, checking = false;
  const reports = fields => api.call("researchReports", JSON.stringify({project, ...fields}));
  const node = (...args) => api.el(...args);
  const status = (msg = "", error = false) => {
    $("status").textContent = msg;
    $("status").classList.toggle("lib-error", error);
  };
  const fail = e => status(e.message || "操作失败，请重试。", true);
  function action(text, fn, css = "") {
    const button = node("button", text, css);
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try { await fn(); } catch (e) { fail(e); }
      finally { button.disabled = false; }
    });
    return button;
  }
  function setBusy(value) {
    busy = value;
    for (const el of dialog.querySelectorAll("form button, form input, form textarea, nav button")) el.disabled = value;
    if (!value) $("stop").disabled = false;
    $("stop").hidden = !value;
    if (!value) task = "";
  }
  function drawSelection() {
    const maximum = mode === "exemplar" ? 1 : 8;
    $("count").textContent = selected.size + " / " + maximum + " 篇" +
      (mode === "review" || mode === "idea" ? " · 可选" : "");
    $("selection").replaceChildren();
    for (const [id, title] of selected) {
      const chip = action(title + "  ×", () => { selected.delete(id); drawSelection(); }, "research-paper-chip");
      chip.title = "移除 " + title;
      $("selection").append(chip);
    }
    search.disabled = selected.size >= maximum;
    search.hidden = search.disabled;
    $("hits").replaceChildren();
    search.value = "";
    ++request;
  }
  async function findPapers() {
    const seq = ++request, query = search.value.trim();
    $("hits").replaceChildren();
    const result = await api.call("libraryState", JSON.stringify({view: "all", query, limit: 10}));
    if (seq !== request || busy) return;
    for (const item of result.items) {
      if (selected.has(item.id)) continue;
      const title = item.title_zh || item.title;
      $("hits").append(action([title, item.year].filter(Boolean).join(" · "), () => {
        selected.set(item.id, title);
        drawSelection();
      }, "research-hit"));
    }
    if (!$("hits").childElementCount) $("hits").append(node("p", "未找到其他匹配文献。", "lib-muted"));
  }
  function topics() {
    const box = $("topics");
    box.hidden = mode !== "monitor";
    box.replaceChildren();
    if (box.hidden) return;
    for (const topic of new Set([...Object.keys(data.watches || {}), ...(data.topics || []),
      "热融滑塌", "冻土 土壤碳通量", "青藏高原 甲烷", "土壤有机碳稳定性"])) {
      const watch = data.watches?.[topic];
      box.append(action((watch ? "每日 · " : "") + topic, () => { input.value = topic; input.focus(); }));
      if (watch) box.append(action("停止追踪", async () => {
        await reports({action: "unwatch", topic});
        await reload();
      }, "lib-danger"));
    }
  }
  function choose(next) {
    $("content").scrollTop = 0;
    drafts.set(mode, input.value);
    mode = next;
    active = "";
    $("result").hidden = true;
    $("form").hidden = false;
    $("name").textContent = titles[mode];
    const [label, help, placeholder] = modes[mode];
    $("label").textContent = label;
    $("help").textContent = help;
    input.placeholder = placeholder;
    input.value = drafts.get(mode) || "";
    input.maxLength = mode === "monitor" ? 220 : mode === "exemplar" ? 1500 : 120000;
    input.rows = mode === "monitor" ? 2 : mode === "exemplar" ? 4 : 8;
    $("material").hidden = mode === "monitor";
    $("import").hidden = $("composer").hidden = mode === "monitor" || mode === "exemplar";
    $("submit").textContent = mode === "monitor" ? "检索最新研究" : "开始分析";
    for (const b of buttons) b.setAttribute("aria-pressed", String(b.dataset.research === mode));
    status();
    topics();
    drawSelection();
  }
  async function reload() {
    const token = epoch;
    const result = await reports({action: "state"});
    if (token !== epoch) return;
    data = result;
    $("project").textContent = result.project_name || "当前写作项目";
    $("history").replaceChildren();
    if (!data.reports.length) $("history").append(node("p", "完成分析后可在这里重看。", "lib-muted"));
    for (const row of data.reports) {
      const b = action("", async () => {
        const res = await reports({action: "get", id: row.id});
        if (token === epoch) show(res.report);
      }, "research-history-item");
      b.append(node("small", (row.pinned ? "默认范文" : titles[row.kind]) + " · " +
        new Date(row.created_at).toLocaleDateString()), node("span", row.title));
      b.title = row.title;
      b.disabled = busy;
      b.setAttribute("aria-current", String(row.id === active));
      $("history").append(b);
    }
    topics();
  }
  function show(report) {
    active = report.id;
    $("result").hidden = false;
    $("form").hidden = true;
    const actions = $("actions"), papers = $("papers");
    actions.replaceChildren();
    papers.replaceChildren();
    const article = node("article");
    article.id = "research-report";
    $("report").replaceWith(article);
    api.renderSafeMarkdown(article, report.markdown);
    const token = epoch, id = report.id;
    const manage = async (name, enabled) => {
      await reports({action: name, id, enabled});
      await reload();
      if (token === epoch && id === active) {
        report.pinned = enabled;
        show(report);
      }
    };
    if (report.kind === "exemplar") {
      actions.append(action(report.pinned ? "取消默认范文" : "设为项目默认范文", () => manage("pin", !report.pinned), "lib-primary"));
    }
    if (report.kind === "monitor") {
      const watching = !!data.watches?.[report.title];
      actions.append(action(watching ? "停止每日更新" : "每天自动更新", () => manage("watch", !watching), "lib-primary"));
      actions.append(action("再次检索", () => { choose("monitor"); input.value = report.title; }));
      report.papers.forEach((paper, index) => {
        const line = node("div", "", "lib-row");
        line.append(node("span", (paper.is_new ? "新发现 · " : "") + paper.title), action("加入文库", async () => {
          const response = await reports({action: "add", id, index});
          status(response.added ? "已加入文库。" : "文库中已有这篇文献。");
        }));
        papers.append(line);
      });
    }
    if (["exemplar", "audit"].includes(report.kind)) {
      const pages = new Set();
      for (const match of report.markdown.matchAll(/^(?:\*\*文献 (\d+) · |> )第 (\d+) 页(?:\*\*|　「)/gm)) {
        const n = Number(match[1] || 1), page = Number(match[2]);
        const file = report.sources[n - 1]?.attachment_id;
        if (!file || pages.has(file + "/" + page)) continue;
        pages.add(file + "/" + page);
        papers.append(action("文献 " + n + " · 第 " + page + " 页", async () => {
          dialog.close();
          try { await api.openSource(file, page); }
          catch (e) { dialog.showModal(); fail(e); }
        }));
      }
    }
    actions.append(action("交给写作助手", () => {
      dialog.close();
      api.toWriting();
      const composer = document.getElementById("input");
      const prompt = "请调用 get_research_report 读取当前项目的" + titles[report.kind] +
        "报告（report_id=" + id + "），" + (report.kind === "exemplar" ?
        "只借鉴写作技巧，结合本项目的材料给出写作建议。" : "结合当前稿件给出下一步建议，引用前核对原文。");
      composer.value = [composer.value, prompt].filter(Boolean).join("\n\n");
      composer.dispatchEvent(new Event("input", {bubbles: true}));
      composer.focus();
    }));
    actions.append(action("复制报告", async () => {
      if (!await window.fireflyCopyText(report.markdown)) throw new Error("复制失败。");
      status("已复制 Markdown。");
    }), action("新任务", () => choose(report.kind)), action("删除报告", async () => {
      if (!await window.fireflyUI.confirm({title: "删除这份报告？", message: report.title,
        confirmText: "删除", danger: true})) return;
      await reports({action: "delete", id});
      choose(report.kind);
      await reload();
    }, "lib-danger"));
    status(report.model + " · " + new Date(report.created_at).toLocaleString() + " · 已保存");
    $("result").parentElement.scrollTop = 0;
    for (const b of buttons) b.setAttribute("aria-pressed", String(b.dataset.research === report.kind));
  }
  async function run(importing) {
    if (busy || !project) return;
    const token = epoch, ids = mode === "monitor" ? [] : [...selected.keys()], text = input.value.trim();
    if (!importing) {
      if (mode === "exemplar" && ids.length !== 1) return status("请保留一篇带正文的文献。", true);
      if (mode === "audit" && !ids.length) return status("请添加待核对的参考文献。", true);
      if (ids.length > 8) return status("请保留最多 8 篇文献。", true);
      if (!text && mode !== "exemplar" && !(mode === "review" && ids.length === 1)) return status("请填写" + modes[mode][0] + "。", true);
    }
    status(importing ? "正在读取稿件…" : mode === "monitor" ? "正在检索公开文献…" : "正在分析，关闭窗口后任务仍会继续…");
    setBusy(true);
    const progress = e => { if (token === epoch) task = e.task_id || task; };
    try {
      const result = importing ? await api.runAi("readResearchDraft", [project], progress) :
        await api.runAi("runResearch", [JSON.stringify({project, kind: mode, text, ids})], progress);
      if (token !== epoch) return;
      if (result.cancelled) return status();
      if (importing) {
        input.value = result.text;
        status("已读取 " + result.filename + " · " + result.text.length + " 字符");
      } else {
        show(result.report);
        await reload();
      }
    } catch (err) { if (token === epoch) fail(err); }
    finally { if (token === epoch) setBusy(false); }
  }
  async function open(fromLibrary) {
    if (!project) return;
    if (!busy) {
      if (fromLibrary) {
        selected.clear();
        for (const item of api.selectedItems()) selected.set(item.id, item.title_zh || item.title);
        choose(selected.size > 1 ? "audit" : "exemplar");
      } else if (!active) choose("review");
    }
    dialog.showModal();
    await reload();
  }
  async function checkWatches() {
    if (!project || busy || !api || checking) return;
    checking = true;
    const token = epoch;
    try {
      const {watches} = await reports({action: "watches"});
      for (const [text, time] of Object.entries(watches)) {
        if (token !== epoch || busy) break;
        if (Date.now() - Date.parse(time) < 86400000) continue;
        await api.runAi("runResearch", [JSON.stringify({project, text, kind: "monitor", ids: []})]);
        if (token === epoch && dialog.open) await reload();
      }
    } catch (e) { if (dialog.open && token === epoch) fail(e); }
    finally { checking = false; }
  }
  function context(next, changed) {
    project = next || "";
    document.getElementById("writing-research").hidden = !project;
    document.getElementById("library-research").disabled = !project;
    if (!changed) return;
    ++epoch;
    dialog.close();
    $("history").replaceChildren();
    $("project").textContent = "";
    setBusy(false);
    drafts.clear();
    selected.clear();
    ++request;
    data = {};
    input.value = "";
    $("result").hidden = true;
    active = "";
    if (project) setTimeout(checkWatches, 1000);
  }
  function init(options) {
    api = options;
    document.getElementById("library-research").addEventListener("click", () => open(true).catch(fail));
    document.getElementById("writing-research").addEventListener("click", () => open(false).catch(fail));
    $("close").addEventListener("click", () => dialog.close());
    for (const b of buttons) b.addEventListener("click", () => choose(b.dataset.research));
    $("form").addEventListener("submit", e => { e.preventDefault(); run(false); });
    search.addEventListener("focus", () => findPapers().catch(fail));
    search.addEventListener("input", () => {
      clearTimeout(searchTimer);
      ++request;
      searchTimer = setTimeout(() => findPapers().catch(fail), 240);
    });
    search.addEventListener("keydown", e => {
      if (e.key === "Enter") { e.preventDefault(); findPapers().catch(fail); }
    });
    $("composer").addEventListener("click", () => {
      const value = document.getElementById("input").value;
      if (value) input.value = value;
      else status("写作输入框中没有文字。", true);
    });
    $("import").addEventListener("click", () => run(true));
    $("stop").addEventListener("click", () => { if (task) api.call("cancelAiTask", task).catch(fail); });
    setInterval(checkWatches, 1800000);
  }
  return {init, context};
})();
