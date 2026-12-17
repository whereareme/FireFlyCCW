"use strict";

window.FireflyEditor = (() => {
  const $ = id => document.getElementById(id);
  const panel = $("project-editor"), text = $("editor-text"), lines = $("editor-lines");
  const drafts = new Map();
  const tabs = new Map(), strip = $("editor-tabs");
  let api, state, scope, current = null, request = 0, busy = false, loading = false;
  let modeTools = null;

  function parse(raw) {
    try { return JSON.parse(raw); }
    catch { return {error: "无法读取文件操作结果。"}; }
  }

  function rememberPosition() {
    const tab = tabs.get(current?.key);
    if (tab) Object.assign(tab, {
      start: text.selectionStart, end: text.selectionEnd, direction: text.selectionDirection,
      top: text.scrollTop, left: text.scrollLeft,
      view: $("editor-panes").dataset.writingView,
      previewTop: panel.querySelector(".writing-preview")?.scrollTop,
    });
  }

  function expand(active) {
    panel.classList.toggle("is-expanded", active);
    $("editor-expand").textContent = active ? "还原" : "展开";
    $("editor-expand").setAttribute("aria-pressed", String(active));
  }

  async function closeTab(tab) {
    if (loading || current?.saving || drafts.get(tab.key)?.saving) return;
    if (drafts.has(tab.key) && !await window.fireflyUI.confirm({
      title: "关闭文件", message: `放弃对 ${tab.path} 的未保存修改？`,
      confirmText: "放弃并关闭", cancelText: "取消", danger: true,
    })) return;
    if (scope !== tab.scope) return;
    const visible = [...tabs.values()].filter(item => item.scope === scope);
    const index = visible.indexOf(tab);
    drafts.delete(tab.key);
    tabs.delete(tab.key);
    if (tab.key !== current?.key) return renderTabs();
    const next = visible[index + 1] || visible[index - 1];
    const expanded = panel.classList.contains("is-expanded");
    back();
    if (next) {
      expand(expanded);
      open(next.path);
    }
  }

  function renderTabs() {
    strip.replaceChildren();
    for (const tab of tabs.values()) {
      if (tab.scope !== scope) continue;
      const item = document.createElement("div");
      item.className = "editor-tab";
      const active = tab.key === current?.key;
      item.classList.toggle("is-current", active);
      item.classList.toggle("is-dirty", drafts.has(tab.key));
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = tab.path.split("/").pop();
      button.title = tab.path;
      button.setAttribute("aria-current", String(active));
      button.onclick = () => {
        if (!active) return open(tab.path);
        if (loading) {
          ++request;
          loading = false;
          $("explorer-status").textContent = "";
          updateActions();
        }
        text.focus();
      };
      const close = document.createElement("button");
      close.type = "button";
      close.textContent = "×";
      close.title = `关闭 ${tab.path}`;
      close.setAttribute("aria-label", close.title);
      close.onclick = () => closeTab(tab);
      item.append(button, close);
      strip.append(item);
    }
    strip.hidden = !strip.childElementCount;
    strip.querySelector(".is-current")?.scrollIntoView({block: "nearest", inline: "nearest"});
  }

  function back() {
    rememberPosition();
    window.FireflyCompare.close();
    modeTools?.hide();
    modeTools = null;
    expand(false);
    ++request;
    if (loading) $("explorer-status").textContent = "";
    loading = false;
    current = null;
    panel.hidden = true;
    text.value = lines.textContent = "";
    renderTabs();
  }

  function updateActions() {
    if (!current) return;
    const dirty = drafts.has(current.key);
    strip.querySelector(".is-current")?.classList.toggle("is-dirty", dirty);
    $("editor-save").disabled = !dirty || busy || current.saving || loading;
    $("editor-compare").disabled = current.saving || loading;
    $("editor-reload").disabled = current.saving || loading;
    text.readOnly = loading;
    $("editor-back").disabled = current.saving;
    $("editor-status").classList.toggle("error", Boolean(current.error));
    $("editor-status").textContent = current.error || (current.saving ? "正在保存…" :
      busy ? "项目任务进行中，完成后可保存" :
      dirty ? "未保存 · 草稿仅保留在当前窗口" : `已同步 · ${current.encoding.toUpperCase()}`);
  }

  function context(next) {
    const nextScope = JSON.stringify([next.mode, next.active_project, next.workspace?.path]);
    const wasBusy = busy;
    state = next;
    busy = Boolean(next.current_busy || next.project_busy_by);
    if (scope !== nextScope) {
      scope = nextScope;
      back();
    } else if (current) {
      updateActions();
      if (wasBusy && !busy) refresh();
    }
  }

  function updatePosition() {
    if (!current) return;
    const start = text.selectionStart, length = text.selectionEnd - start;
    const prefix = text.value.slice(0, start);
    const line = prefix.split("\n").length;
    $("editor-position").textContent = length ? `已选 ${length} 字符` :
      state.mode === "code" ? `行 ${line} · 列 ${start - prefix.lastIndexOf("\n")}` :
      `${text.value.length} 字符 · 第 ${line} 行`;
    $("editor-quote").textContent = length ? "引用选段" : "引用文件";
    $("editor-assist").disabled = !length;
  }

  function updateLines() {
    if (state.mode !== "code") return;
    const count = text.value.split("\n").length;
    lines.hidden = count > 10000;
    if (!lines.hidden && lines.dataset.count !== String(count)) {
      lines.dataset.count = String(count);
      lines.textContent = Array.from({length: count}, (_, i) => i + 1).join("\n");
    }
    lines.scrollTop = text.scrollTop;
  }

  function display(file, resetHistory = current !== file) {
    rememberPosition();
    modeTools?.hide();
    if (!tabs.has(file.key)) tabs.set(file.key, {scope, key: file.key, path: file.path});
    const tab = tabs.get(file.key);
    // Assigning .value does not clear Chromium's native undo history.
    // Detach briefly so undo cannot insert edits from the previous buffer.
    if (resetHistory) {
      const anchor = document.createComment("editor");
      text.replaceWith(anchor);
      anchor.replaceWith(text);
    }
    current = file;
    panel.hidden = false;
    renderTabs();
    $("editor-path").textContent = $("editor-path").title = file.path;
    const code = state.mode === "code";
    $("editor-assist").textContent = code ? "解释选段" : "润色选段";
    text.wrap = code ? "off" : "soft";
    text.value = file.content;
    text.setSelectionRange(tab.start || 0, tab.end || 0, tab.direction || "none");
    lines.hidden = !code;
    delete lines.dataset.count;
    updateLines();
    updatePosition();
    updateActions();
    modeTools = code ? window.FireflyCodeEditor : window.FireflyWritingEditor;
    modeTools?.show(file.path, code ? tab : tab.view);
    if (tab.view !== "preview") text.focus({preventScroll: true});
    if (tab.previewTop) panel.querySelector(".writing-preview").scrollTop = tab.previewTop;
    text.scrollTop = tab.top || 0;
    text.scrollLeft = tab.left || 0;
    text.dispatchEvent(new Event("scroll"));
  }

  function open(path, discard = false) {
    if (!api?.readEditor || !state?.active_project || current?.saving) return;
    const key = JSON.stringify([scope, path]);
    const seq = ++request;
    if (!discard && drafts.has(key)) {
      loading = false;
      $("explorer-status").textContent = "";
      display(drafts.get(key));
      refresh();
      return;
    }
    loading = true;
    updateActions();
    $("explorer-status").textContent = "正在读取文件…";
    api.readEditor(state.active_project, path, raw => {
      if (seq !== request) return;
      loading = false;
      $("explorer-status").textContent = "";
      const result = parse(raw);
      if (!result.ok) {
        if (current) { current.error = result.error; updateActions(); }
        else { expand(false); $("explorer-status").textContent = result.error; }
        return;
      }
      drafts.delete(key);
      const content = result.content.replace(/\r\n?/g, "\n");
      display({...result, content, base: content, scope, key, path});
    });
  }

  // Refresh clean buffers after an agent run or a review rollback. Never
  // replace a draft, including edits typed while the bridge was reading.
  function refresh() {
    const file = current;
    if (!file || busy || file.saving || loading || $("editor-compare-dialog").open) return;
    const seq = ++request;
    api.readEditor(state.active_project, file.path, raw => {
      if (seq !== request || current !== file || file.saving || $("editor-compare-dialog").open) return;
      const result = parse(raw);
      if (result.version === file.version) return;
      if (!result.ok || drafts.has(file.key)) {
        file.error = result.error || "磁盘内容已更新，草稿仍在。请打开「对照」核对两个版本。";
        updateActions();
        return;
      }
      file.base = file.content = result.content.replace(/\r\n?/g, "\n");
      file.version = result.version;
      file.encoding = result.encoding;
      file.error = "";
      const focus = document.activeElement;
      display(file, true);
      if (focus && focus !== text) focus.focus({preventScroll: true});
    });
  }

  function save() {
    const file = current;
    if (!file || $("editor-save").disabled) return;
    ++request;
    const sent = file.content;
    file.saving = true;
    file.error = "";
    updateActions();
    api.saveEditor(state.active_project, file.path, file.version, sent, raw => {
      const result = parse(raw);
      file.saving = false;
      if (result.ok) {
        file.base = sent;
        file.version = result.version;
      } else file.error = result.error;
      if (file.base === file.content) drafts.delete(file.key);
      else drafts.set(file.key, file);
      if (current === file) updateActions();
      else renderTabs();
    });
  }

  function quote(assist) {
    if (!current) return;
    const start = text.selectionStart, end = text.selectionEnd;
    const selection = text.value.slice(start, end);
    const dirty = drafts.has(current.key);
    let reference = `项目文件「${current.path}」`;
    if (selection) {
      const first = text.value.slice(0, start).split("\n").length;
      const last = first + selection.replace(/\n$/, "").split("\n").length - 1;
      const range = first === last ? first : `${first}–${last}`;
      let width = 3;
      for (const match of selection.matchAll(/`+/g)) width = Math.max(width, match[0].length + 1);
      const fence = "`".repeat(width);
      reference += `${dirty ? "（未保存草稿）" : ""}第 ${range} 行选段：\n${fence}\n${selection}\n${fence}`;
    } else if (dirty) reference += "（请读取磁盘上的版本，未包含编辑器草稿）";
    if (assist) {
      const prompt = state.mode === "code" ? "请结合项目上下文解释选段的作用和边界条件。" :
        state.writing_track === "novel" ? "请润色选段，保持叙述视角、人物语气和情节不变。" :
        "请润色选段，保留原意、数据、术语和引文。";
      reference += `\n${prompt}先在对话中给出结果，不修改文件。`;
    }
    const input = $("input");
    expand(false);
    input.value += `${input.value ? "\n\n" : ""}${reference}\n`;
    input.setSelectionRange(input.value.length, input.value.length);
    input.dispatchEvent(new Event("input", {bubbles: true}));
    input.focus();
  }

  function bind(review) {
    api = review;
    $("editor-back").onclick = back;
    $("editor-expand").onclick = () => expand(!panel.classList.contains("is-expanded"));
    $("editor-save").onclick = save;
    $("editor-compare").onclick = () => {
      const file = current;
      window.FireflyCompare.show(api, state.active_project, file, ({content, disk}) => {
        if (file !== current) return;
        if (disk) {
          file.version = disk.disk_version;
          file.encoding = disk.disk_encoding;
          file.base = disk.content;
          file.error = "";
        }
        file.content = content;
        if (file.base === content) drafts.delete(file.key);
        else drafts.set(file.key, file);
        display(file);
      });
    };
    $("editor-reload").onclick = async () => {
      const file = current;
      if (drafts.has(file.key) && !await window.fireflyUI.confirm({
        title: "重新载入文件", message: `放弃对 ${file.path} 的未保存修改？`,
        confirmText: "放弃并载入", cancelText: "继续编辑", danger: true,
      })) return;
      if (file === current) open(file.path, true);
    };
    $("editor-quote").onclick = () => quote(false);
    $("editor-assist").onclick = () => quote(true);
    text.addEventListener("input", () => {
      if (!current) return;
      current.content = text.value;
      if (current.base === current.content && !current.saving) drafts.delete(current.key);
      else drafts.set(current.key, current);
      updateLines();
      updateActions();
      updatePosition();
    });
    text.addEventListener("selectionchange", updatePosition);
    text.addEventListener("scroll", () => { lines.scrollTop = text.scrollTop; });
    panel.addEventListener("keydown", event => {
      if (event.isComposing || event.defaultPrevented) return;
      if (event.key === "Escape") expand(false);
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        save();
      }
    });
    strip.addEventListener("wheel", event => {
      if (!event.deltaY || strip.scrollWidth <= strip.clientWidth) return;
      event.preventDefault();
      strip.scrollLeft += event.deltaY;
    }, {passive: false});
  }
  return {bind, context, open, back, refresh};
})();
