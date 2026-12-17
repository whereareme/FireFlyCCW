"use strict";

window.FireflyCodeEditor = (() => {
  const $ = id => document.getElementById(id);
  const paintLimit = 200000;
  let dispose;

  function hide() {
    dispose?.();
    dispose = null;
  }

  function suffixOf(path) {
    const suffix = String(path).toLowerCase().match(/\.[a-z0-9]+$/)?.[0] || "";
    return ({".mjs": ".js", ".cjs": ".js", ".mts": ".ts", ".cts": ".ts",
      ".pyw": ".py", ".jsonc": ".json", ".bash": ".sh", ".zsh": ".sh",
      ".cc": ".cpp", ".cxx": ".cpp", ".hpp": ".h", ".htm": ".html"})[suffix] || suffix;
  }

  function indentOf(path, suffix, value) {
    if (/(?:^|[/\\])(?:GNUmakefile|Makefile)(?:\..*)?$/i.test(path)) return "\t";
    const sample = value.slice(0, 16000);
    if (/^\t+\S/m.test(sample)) return "\t";
    if (/^  \S/m.test(sample)) return "  ";
    if (/^    \S/m.test(sample)) return "    ";
    if (suffix === ".go") return "\t";
    return /^\.(js|jsx|ts|tsx|css|html|json|ya?ml)$/.test(suffix) ? "  " : "    ";
  }

  function lineStart(value, at) {
    return at ? value.lastIndexOf("\n", at - 1) + 1 : 0;
  }

  function rowAt(value, at) {
    let row = 0;
    for (let i = value.indexOf("\n"); i >= 0 && i < at; i = value.indexOf("\n", i + 1)) row++;
    return row;
  }

  // Keep edits in the textarea's undo history and on the existing draft/input path.
  function replace(text, start, end, value) {
    text.setSelectionRange(start, end);
    if (document.execCommand?.(value ? "insertText" : "delete", false, value)) return;
    text.setRangeText(value, start, end, "end");
    text.dispatchEvent(new Event("input", {bubbles: true}));
  }

  function indent(text, unit, outdent) {
    if (text.readOnly || text.disabled) return;
    text.focus({preventScroll: true});
    const {value, selectionStart: start, selectionEnd: end, selectionDirection} = text;
    if (!outdent && start === end) {
      replace(text, start, end, unit);
      return;
    }
    const first = lineStart(value, start);
    // A selection ending at column one doesn't include that next line.
    const newline = value.indexOf("\n", Math.max(start, end - 1));
    const last = newline < 0 ? value.length : newline;
    const source = value.slice(first, last);
    const remove = unit.length === 2 ? /^(?:\t| {1,2})/ : /^(?:\t| {1,4})/;
    let delta = 0, left = start, right = end;
    const result = source.replace(/^[ \t]*/gm, (space, offset) => {
      const next = outdent ? space.replace(remove, "") : unit + space;
      const at = first + offset + delta;
      const change = next.length - space.length;
      if (!offset) left = Math.max(at, left + change);
      right = Math.max(at, right + change);
      delta += change;
      return next;
    });
    if (!delta) return;
    const {scrollTop, scrollLeft} = text;
    replace(text, first, last, result);
    text.setSelectionRange(left, right, selectionDirection);
    text.scrollTop = scrollTop;
    text.scrollLeft = scrollLeft;
  }

  function show(path, tab = {}) {
    hide();
    const panel = $("project-editor"), host = $("editor-mode-tools");
    const text = $("editor-text"), lines = $("editor-lines");
    const buffer = text.closest(".editor-buffer");
    const suffix = suffixOf(path);
    let unit = tab.indentUnit || indentOf(path, suffix, text.value);
    const controller = new AbortController();
    const listen = (el, type, fn) => el.addEventListener(type, fn, {signal: controller.signal});
    const bar = document.createElement("div");
    bar.className = "ce-tools";
    const wasHidden = host.hidden;
    host.hidden = false;
    host.append(bar);

    // Keep the native textarea as the only scrollable element. Clip both mirrors
    // to its client box (excluding the gutter and either native scrollbar).
    const overlay = document.createElement("div");
    overlay.className = "ce-overlay";
    overlay.setAttribute("aria-hidden", "true");
    const paint = document.createElement("pre"), marker = document.createElement("pre");
    paint.className = "ce-paint";
    marker.className = "ce-marker";
    overlay.append(paint, marker);
    buffer.classList.add("ce-buffer");
    buffer.insertBefore(overlay, text);
    const lineHeight = parseFloat(getComputedStyle(text).lineHeight);
    const highlight = window.reviewUI?.highlightCodeLine;
    let rows, first = 0, after = 0, markedRow = 0, composing = false;
    let rendered = new Map();

    function sync() {
      const {scrollTop: y, scrollLeft: x, clientWidth, clientHeight} = text;
      lines.scrollTop = y;
      overlay.style.left = `${text.offsetLeft}px`;
      overlay.style.top = `${text.offsetTop}px`;
      overlay.style.width = `${clientWidth}px`;
      overlay.style.height = `${clientHeight}px`;
      if (marker.firstChild) marker.style.transform = `translate(${-x}px, ${markedRow * lineHeight - y}px)`;
      if (!rows) return;
      const top = Math.max(0, Math.floor(y / lineHeight) - 1);
      const bottom = Math.min(rows.length, Math.ceil((y + clientHeight) / lineHeight) + 1);
      if (top < first || bottom > after) {
        first = Math.max(0, top - 8);
        after = Math.min(rows.length, bottom + 8);
        const fragment = document.createDocumentFragment(), visible = new Map();
        for (let i = first; i < after; i++) {
          let row = rendered.get(i);
          if (row?.source !== rows[i]) {
            const node = document.createElement("span");
            node.append(highlight(rows[i], suffix), "\n");
            row = {source: rows[i], node};
          }
          visible.set(i, row);
          fragment.append(row.node);
        }
        rendered = visible;
        paint.replaceChildren(fragment);
      }
      paint.style.transform = `translate(${-x}px, ${first * lineHeight - y}px)`;
    }

    function refresh() {
      rows = null;
      first = after = 0;
      if (!composing && highlight && text.textLength <= paintLimit) {
        const all = text.value.split("\n", 10001);
        if (all.length <= 10000 && !all.some(line => line.length > 4096)) rows = all;
      }
      if (!rows) {
        rendered.clear();
        paint.replaceChildren();
      }
      sync();
      buffer.classList.toggle("ce-colored", Boolean(rows));
    }

    // The field keeps focus during incremental search. Paint the current hit
    // even when the browser hides the textarea's inactive selection.
    function locate(start, end, row) {
      const value = text.value;
      const hit = document.createElement("span");
      hit.textContent = value.slice(start, end);
      marker.replaceChildren(value.slice(lineStart(value, start), start), hit);
      markedRow = row;
      text.setSelectionRange(start, end);
      text.scrollTop = row * lineHeight - (text.clientHeight - lineHeight) / 2;
      // Measure the prefix with the same font and tab stops, not a column estimate.
      const x = hit.offsetLeft, width = hit.offsetWidth;
      if (start === end) text.scrollLeft = 0;
      else if (x < text.scrollLeft + 8 || x + width > text.scrollLeft + text.clientWidth - 8) {
        text.scrollLeft = x - Math.max(10, (text.clientWidth - width) / 2);
      }
      sync();
    }

    let mode = "", query = "", anchor = 0, lineCount = 0;
    let matches = [], current = 0;
    const field = document.createElement("input"), status = document.createElement("span");
    field.autocomplete = "off";
    field.spellcheck = false;
    status.className = "ce-result";
    status.setAttribute("role", "status");

    function button(label, title, action) {
      const el = document.createElement("button");
      el.type = "button";
      el.textContent = label;
      el.title = title;
      el.onclick = action;
      bar.append(el);
      return el;
    }

    function toolbar() {
      mode = "";
      matches = [];
      marker.replaceChildren();
      bar.replaceChildren();
      button("查找", "查找文本 (Ctrl+F)", () => open("find"));
      button("跳行", "跳转到行 (Ctrl+G)", () => open("line"));
      button("缩进", "插入缩进或缩进选中行 (Tab)", () => indent(text, unit, false));
      button("反缩进", "减少缩进 (Shift+Tab)", () => indent(text, unit, true));
      const label = () => unit === "\t" ? "Tab" : `${unit.length} 空格`;
      const size = button(label(), "切换缩进：2 空格、4 空格、制表符", () => {
        unit = unit === "\t" ? "  " : unit.length === 2 ? "    " : "\t";
        tab.indentUnit = unit;
        size.textContent = label();
        text.focus({preventScroll: true});
      });
      size.className = "ce-unit";
    }

    function find(step = 0) {
      query = field.value;
      status.textContent = "";
      marker.replaceChildren();
      if (!step) matches = [];
      if (!query) {
        text.setSelectionRange(anchor, anchor);
        return;
      }
      const value = text.value;
      let pos = -1;
      if (value.length <= paintLimit) {
        if (!step) {
          for (let i = value.indexOf(query); i >= 0; i = value.indexOf(query, i + query.length)) {
            matches.push(i);
          }
          current = Math.max(0, matches.findIndex(i => i >= anchor));
        }
        if (matches.length) {
          current = (current + step + matches.length) % matches.length;
          pos = matches[current];
          status.textContent = `${current + 1}/${matches.length}`;
        }
      } else if (step < 0) {
        // Large buffers: navigate directly without building a full match index.
        const from = text.selectionStart - query.length;
        if (from >= 0) pos = value.lastIndexOf(query, from);
        if (pos < 0) pos = value.lastIndexOf(query);
      } else {
        pos = value.indexOf(query, step ? text.selectionEnd : anchor);
        if (pos < 0) pos = value.indexOf(query);
      }
      if (pos < 0) {
        status.textContent = "无结果";
        text.setSelectionRange(anchor, anchor);
        return;
      }
      locate(pos, pos + query.length, rowAt(value, pos));
    }

    function close() {
      toolbar();
      text.focus({preventScroll: true});
    }

    function jump() {
      const number = Number(field.value);
      if (!/^\d+$/.test(field.value) || number < 1 || number > lineCount) {
        status.textContent = `1–${lineCount}`;
        field.focus();
        field.select();
        return;
      }
      const value = text.value;
      let start = 0;
      for (let i = 1; i < number; i++) start = value.indexOf("\n", start) + 1;
      locate(start, start, number - 1);
      close();
    }

    function open(next) {
      mode = next;
      anchor = text.selectionStart;
      status.textContent = "";
      marker.replaceChildren();
      bar.replaceChildren(field, status);
      if (mode === "find") {
        const selected = text.value.slice(anchor, text.selectionEnd);
        field.value = selected && selected.length <= 500 && !selected.includes("\n") ? selected : query;
        field.inputMode = "text";
        field.placeholder = "查找文本";
        field.title = "区分大小写，Enter 下一个，Shift+Enter 上一个";
        button("上个", "上一个 (Shift+Enter)", () => find(-1));
        button("下个", "下一个 (Enter)", () => find(1));
        find();
      } else {
        lineCount = rowAt(text.value, text.textLength) + 1;
        field.value = "";
        field.inputMode = "numeric";
        field.placeholder = `行号 (1–${lineCount})`;
        field.title = "输入行号后按 Enter 跳转";
        button("跳转", "跳转 (Enter)", jump);
      }
      field.setAttribute("aria-label", field.placeholder);
      button("关闭", "关闭 (Esc)", close);
      field.focus({preventScroll: true});
      field.select();
    }

    function onKey(event) {
      if (event.defaultPrevented || event.isComposing || composing || event.keyCode === 229) return;
      const key = event.key;
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && /^[fg]$/i.test(key)) {
        event.preventDefault();
        open(key.toLowerCase() === "f" ? "find" : "line");
      } else if (mode && key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.target === field && key === "Enter") {
        event.preventDefault();
        if (mode === "find") find(event.shiftKey ? -1 : 1);
        else jump();
      } else if (event.target === text && !text.readOnly && !event.ctrlKey && !event.metaKey && !event.altKey) {
        if (key === "Tab") {
          event.preventDefault();
          indent(text, unit, event.shiftKey);
        } else if (key === "Enter" && !event.shiftKey) {
          const {selectionStart: start, selectionEnd: end, value} = text;
          const prefix = value.slice(lineStart(value, start), start);
          const extra = /[({\[]\s*$/.test(prefix) || (suffix === ".py" && /:\s*$/.test(prefix));
          const space = prefix.match(/^[ \t]*/)[0] + (extra ? unit : "");
          if (space) {
            event.preventDefault();
            replace(text, start, end, "\n" + space);
          }
        }
      }
    }

    // Close the search bar before Escape reaches the expanded editor.
    panel.addEventListener("keydown", onKey, {capture: true, signal: controller.signal});
    listen(field, "input", event => {
      if (event.isComposing) return;
      if (mode === "find") find();
      else status.textContent = "";
    });
    listen(field, "compositionend", () => { if (mode === "find") find(); });
    listen(text, "focus", () => { if (mode) toolbar(); });
    listen(text, "compositionstart", () => { composing = true; refresh(); });
    listen(text, "compositionend", () => { composing = false; refresh(); });
    listen(text, "input", event => { if (!composing && !event.isComposing) refresh(); });
    listen(text, "scroll", sync);
    const resize = new ResizeObserver(sync);
    resize.observe(text);
    dispose = () => {
      controller.abort();
      resize.disconnect();
      buffer.classList.remove("ce-buffer", "ce-colored");
      overlay.remove();
      bar.remove();
      if (wasHidden) host.hidden = true;
    };
    toolbar();
    refresh();
  }

  return {show, hide};
})();
