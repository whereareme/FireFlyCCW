"use strict";

window.FireflyWritingEditor = (() => {
  const $ = id => document.getElementById(id);
  const views = {edit: "编辑", preview: "预览", split: "双栏"};
  const texLevels = {part: 1, chapter: 1, section: 2, subsection: 3, subsubsection: 4, paragraph: 5, subparagraph: 6};
  let active = null;

  function chineseLevel(line) {
    if (line.length > 100 || /[。！？；]$/.test(line)) return 0;
    const numbered = /^(?:正文\s*)?第\s*[零〇一二两三四五六七八九十百千万\d０-９]+\s*([卷部篇章节回幕集])/.exec(line);
    if (numbered) return numbered[1] === "节" ? 2 : 1;
    if (/^[（(][一二三四五六七八九十百\d０-９]+[）)]/.test(line)) return 2;
    if (/^(?:[卷篇]\s*[零〇一二三四五六七八九十百\d０-９]+|[一二三四五六七八九十百]+、)/.test(line)) return 1;
    return /^(?:序|序章|序言|序幕|前言|楔子|引子|尾声|终章|后记|番外篇?|附录)(?:$|[\s：:、·（(—\-一二三四五六七八九十\d０-９])/.test(line) ? 1 : 0;
  }

  function outline(source) {
    const lines = source.split("\n"), chapters = [];
    let offset = 0, fence = "", end = "";
    for (let i = 0; i < lines.length; i++) {
      const raw = lines[i], line = raw.trim(), start = offset, lineNumber = i + 1;
      offset += raw.length + 1;
      if (end) {
        if (line.includes(end)) end = "";
        continue;
      }
      const marker = /^ {0,3}(`{3,}|~{3,})/.exec(raw)?.[1];
      if (fence) {
        if (marker?.startsWith(fence) && line === marker) fence = "";
        continue;
      }
      if (marker) { fence = marker; continue; }
      if (!line) continue;
      const env = /^\\begin\{(verbatim\*?|lstlisting|minted|equation\*?|align\*?)\}/.exec(line);
      if (env || line.startsWith("$$") || line.startsWith("\\[")) {
        const close = env ? `\\end{${env[1]}}` : line.startsWith("$$") ? "$$" : "\\]";
        if (!line.includes(close, env ? env[0].length : 2)) end = close;
        continue;
      }

      const md = /^ {0,3}(#{1,6})\s+(.+)$/.exec(raw);
      const tex = /^\\(part|chapter|section|subsection|subsubsection|paragraph|subparagraph)\*?\s*(?:\[[^\]]*\]\s*)?\{((?:[^{}]|\{[^{}]*\})+)\}/.exec(line);
      let title = line, level, body = offset;
      if (md) {
        title = md[2].replace(/\s+#+\s*$/, "").trim();
        level = md[1].length;
      } else if (tex) {
        title = tex[2].trim();
        level = texLevels[tex[1]];
        const tail = line.slice(tex[0].length).trimStart();
        if (tail && !tail.startsWith("%")) body = start + raw.trimEnd().length - tail.length;
      } else if (!/^[>%-]|^[-*+]\s/.test(line) && /^ {0,3}(?:=+|-+)\s*$/.test(lines[i + 1])) {
        level = lines[++i].includes("=") ? 1 : 2;
        offset += lines[i].length + 1;
        body = offset;
      } else {
        level = chineseLevel(line);
      }
      if (level && title) chapters.push({start, body, title, level, line: lineNumber});
    }
    return chapters;
  }

  function updateCount(node, source) {
    const han = source.match(/\p{Script=Han}/gu)?.length || 0;
    const words = source.replace(/\p{Script=Han}+/gu, " ").match(/[\p{L}\p{N}]+(?:['’][\p{L}\p{N}]+)*/gu)?.length || 0;
    node.textContent = `${han + words} 字`;
    node.title = `原稿估算：汉字 ${han} 字，外文及数字 ${words} 词，不计空白和标点`;
  }

  // markdown.js invokes widgets and figure hydration during rendering, even on
  // detached nodes. Neutralize their tokens first, including inside blockquotes.
  function passiveMarkdown(source) {
    return source
      .replace(/(```|~~~)[^\S\n]*firefly-ui(?=\s|$)/gi, "$1text")
      .replace(/(>\s?)\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]/gi, "$1\\[!$2]")
      .replace(/\]\(firefly-figure:\/\//g, "](firefly-figure:\u200b//");
  }

  function renderSection(source) {
    const section = document.createElement("section");
    try {
      window.fireflyMarkdown.render(section, passiveMarkdown(source));
      section.querySelectorAll("a[href]").forEach(link => link.removeAttribute("href"));
      section.querySelectorAll("button").forEach(button => button.remove());
      section.querySelectorAll("input").forEach(input => { input.disabled = true; });
    } catch {
      section.className = "writing-plain";
      section.textContent = source;
    }
    return section;
  }

  // Measure wrapped lines at the actual textarea width without modifying its
  // value, undo stack or the project's draft state.
  function revealSource(text, offset) {
    if (!offset) { text.scrollTop = 0; return; }
    const style = getComputedStyle(text);
    const probe = document.createElement("div");
    probe.className = "writing-measure";
    Object.assign(probe.style, {
      width: `${text.clientWidth}px`, paddingInline: style.paddingInline,
      font: style.font, lineHeight: style.lineHeight, tabSize: style.tabSize,
      whiteSpace: style.whiteSpace, overflowWrap: style.overflowWrap,
    });
    probe.textContent = text.value.slice(0, offset - 1) + "\u200b";
    text.parentNode.append(probe);
    text.scrollTop = probe.offsetHeight;
    probe.remove();
  }

  function mount(path, tools, panes, text, initialView) {
    const bar = document.createElement("div");
    bar.className = "writing-tools";
    const modes = document.createElement("div");
    modes.className = "writing-modes";
    modes.setAttribute("role", "group");
    modes.setAttribute("aria-label", "写作视图");
    for (const [view, label] of Object.entries(views)) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.dataset.view = view;
      button.onclick = () => switchView(view);
      modes.append(button);
    }
    const nav = document.createElement("select");
    nav.className = "writing-chapters";
    nav.setAttribute("aria-label", "跳转章节");
    const count = document.createElement("span");
    count.className = "writing-count";
    bar.append(modes, nav, count);
    tools.append(bar);

    const preview = document.createElement("article");
    preview.className = "writing-preview";
    preview.setAttribute("aria-label", "Markdown 预览");
    preview.tabIndex = 0;
    preview.hidden = true;
    panes.append(preview);
    let timer = null, source = null, chapters = [], rendered = [], destination = null;

    function render() {
      // Keep unchanged chapters in place when typing in a long manuscript.
      const parts = [source.slice(0, chapters[0]?.start)];
      for (const [i, chapter] of chapters.entries()) {
        const heading = "#".repeat(Math.min(chapter.level, 4));
        parts.push(`${heading} ${chapter.title}\n${source.slice(chapter.body, chapters[i + 1]?.start)}`);
      }
      const top = preview.scrollTop;
      parts.forEach((part, i) => {
        if (part === rendered[i]) return;
        const section = renderSection(part);
        if (preview.children[i]) preview.children[i].replaceWith(section);
        else preview.append(section);
      });
      while (preview.childElementCount > parts.length) preview.lastElementChild.remove();
      rendered = parts;
      preview.scrollTop = top;
    }

    function updateChapters(next) {
      const changed = !nav.options.length || chapters.length !== next.length || chapters.some((old, i) =>
        old.line !== next[i].line || old.title !== next[i].title || old.level !== next[i].level);
      chapters = next;
      if (!changed) return;
      const options = document.createDocumentFragment();
      options.append(new Option("章节", ""));
      chapters.forEach(({title, level, line}, i) => {
        options.append(new Option(`${"　".repeat(level - 1)}${title.slice(0, 80)} · 第 ${line} 行`, String(i)));
      });
      nav.replaceChildren(options);
      nav.disabled = !chapters.length;
      nav.title = chapters.length ? `跳转章节（${chapters.length}）` : "未识别到章节标题";
    }

    function refresh() {
      clearTimeout(timer);
      timer = null;
      const value = text.value;
      if (source !== value) {
        destination = null;
        updateCount(count, value);
        updateChapters(outline(value));
        source = value;
      }
      if (!preview.hidden) render();
    }

    function focusView() {
      const previewOnly = panes.dataset.writingView === "preview";
      (previewOnly ? preview : text).focus({preventScroll: true});
      if (destination === null || text.selectionStart !== chapters[destination].start) return;
      const {start} = chapters[destination];
      if (!previewOnly) revealSource(text, start);
      if (!preview.hidden) {
        const target = preview.children[destination + 1];
        preview.scrollTop += target.getBoundingClientRect().top - preview.getBoundingClientRect().top - 14;
      }
    }

    function switchView(view) {
      panes.dataset.writingView = view;
      preview.hidden = view === "edit";
      for (const button of modes.children) {
        button.setAttribute("aria-pressed", String(button.dataset.view === view));
      }
      refresh();
      focusView();
    }

    nav.onfocus = () => { if (timer !== null) refresh(); };
    nav.onchange = () => {
      if (!nav.value) return;
      destination = Number(nav.value);
      nav.selectedIndex = 0;
      const {start} = chapters[destination];
      text.setSelectionRange(start, start);
      focusView();
    };
    function onInput() {
      if (timer === null) timer = setTimeout(refresh, 140);
    }
    text.addEventListener("input", onInput);
    switchView(initialView);
    return {
      path, refresh,
      dispose() {
        clearTimeout(timer);
        text.removeEventListener("input", onInput);
        delete panes.dataset.writingView;
        bar.remove();
        preview.remove();
      },
    };
  }

  function hide() {
    active?.dispose();
    active = null;
  }

  function show(path, initialView = "edit") {
    if (active && active.path === path) return active.refresh();
    hide();
    const tools = $("editor-mode-tools"), panes = $("editor-panes"), text = $("editor-text");
    if (tools && panes && text) active = mount(path, tools, panes, text, initialView);
  }

  return {show, hide};
})();
