"use strict";

window.FireflyCompare = (() => {
  const $ = id => document.getElementById(id);
  const dialog = $("editor-compare-dialog"), body = $("compare-body"), select = $("compare-version");
  const status = $("compare-status"), keep = $("compare-keep"), apply = $("compare-apply");
  let session = null, sequence = 0, changes = [], position = 0;

  function close() {
    ++sequence;
    session = null;
    changes = [];
    body.replaceChildren();
    if (dialog.open) dialog.close();
  }

  function jump(step) {
    if (!changes.length) return;
    changes[position]?.classList.remove("is-current");
    position = (position + step + changes.length) % changes.length;
    const target = changes[position];
    target.classList.add("is-current");
    target.scrollIntoView({block: "center"});
    status.textContent = `差异 ${position + 1} / ${changes.length} · 载入后需手动保存`;
  }

  function render(result, revision) {
    const {file} = session;
    if (!result.ok) {
      status.textContent = result.error || "版本读取失败。";
      return;
    }
    session.result = result;
    select.replaceChildren(new Option("当前磁盘文件", ""));
    for (const entry of result.history) {
      select.add(new Option(`保存前 · ${entry.saved_at} · #${entry.id}`, String(entry.id)));
    }
    select.value = revision;
    const changed = result.content !== file.content;
    const conflict = result.disk_version !== file.version;
    keep.hidden = Boolean(revision) || !conflict || !changed;
    apply.disabled = !changed && (Boolean(revision) || !conflict);
    apply.textContent = revision ? "载入此版本为草稿" : "载入磁盘版本";
    const oldLines = result.blocks && result.content.split("\n");
    const newLines = result.blocks && file.content.split("\n");
    const fragment = document.createDocumentFragment();
    function row(left, right, kind, range) {
      const pair = document.createElement("div");
      pair.className = `compare-row ${kind}`;
      for (const value of [left, right]) {
        const cell = document.createElement("pre");
        cell.textContent = value;
        pair.append(cell);
      }
      if (range) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "采用左侧这处";
        button.onclick = () => {
          const [a, b, c, d] = range;
          const merged = [...newLines.slice(0, c), ...oldLines.slice(a, b), ...newLines.slice(d)].join("\n");
          finish(merged, !revision && merged === result.content);
        };
        pair.append(button);
        changes.push(pair);
      }
      fragment.append(pair);
    }
    if (!result.blocks) {
      row(result.content, file.content, "large");
      status.textContent = changed ? "文件较大，仅并排展示全文。" : "内容一致。";
    } else {
      for (const [kind, a, b, c, d] of result.blocks) {
        row(oldLines.slice(a, b).join("\n"), newLines.slice(c, d).join("\n"), kind,
          kind === "equal" ? null : [a, b, c, d]);
      }
      status.textContent = "内容一致。";
    }
    body.replaceChildren(fragment);
    body.scrollTop = 0;
    $("compare-prev").disabled = $("compare-next").disabled = changes.length < 2;
    jump(0);
  }

  function read(revision) {
    const {api, project, file} = session;
    const seq = ++sequence;
    session.result = null;
    body.replaceChildren();
    position = 0;
    changes = [];
    keep.hidden = true;
    apply.disabled = $("compare-prev").disabled = $("compare-next").disabled = true;
    status.textContent = "正在读取版本…";
    api.compareEditor(project, file.path, revision, file.content, raw => {
      if (!session || sequence !== seq) return;
      let result;
      try { result = JSON.parse(raw); } catch { result = {}; }
      render(result, revision);
    });
  }

  async function finish(content, useDisk) {
    const active = session;
    if (!active?.result) return;
    if (content !== active.file.content && active.file.content !== active.file.base) {
      const confirmed = await window.fireflyUI.confirm({
        title: "更新编辑器中的草稿", message: "将所选内容应用到当前草稿？磁盘文件会在手动保存后更新。",
        confirmText: "应用到草稿", cancelText: "取消",
      });
      if (!confirmed || active !== session) return;
    }
    close();
    active.done({content, disk: useDisk ? active.result : null});
  }

  function show(api, project, file, done) {
    session = {api, project, file, done};
    select.replaceChildren(new Option("当前磁盘文件", ""));
    $("compare-title").textContent = `版本对照 · ${file.path}`;
    dialog.showModal();
    read("");
  }

  select.onchange = () => read(select.value);
  $("compare-close").onclick = close;
  dialog.addEventListener("cancel", event => { event.preventDefault(); close(); });
  $("compare-prev").onclick = () => jump(-1);
  $("compare-next").onclick = () => jump(1);
  keep.onclick = () => finish(session.file.content, true);
  apply.onclick = () => finish(session.result.content, !select.value);
  return {show, close};
})();
