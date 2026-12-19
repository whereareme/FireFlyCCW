"use strict";
(() => {
let picker = null;
const pickerElement = id => document.getElementById(id);
const modelId = model => typeof model === "string" ? model : model?.id || "";
function placePicker() {
  if (!picker || !pickerElement("model-picker").open) return;
  const dialog = pickerElement("model-picker"), rect = picker.anchor.getBoundingClientRect();
  const width = Math.min(360, innerWidth - 24);
  dialog.style.width = `${width}px`;
  const above = rect.top - 12, below = innerHeight - rect.bottom - 12;
  const upward = above > below;
  const height = Math.min(470, Math.max(180, upward ? above : below), innerHeight - 24);
  dialog.style.maxHeight = `${height}px`;
  dialog.style.left = `${Math.max(12, Math.min(rect.right - width, innerWidth - width - 12))}px`;
  dialog.style.top = `${Math.max(12, Math.min(upward ? rect.top - dialog.offsetHeight - 6 : rect.bottom + 6, innerHeight - dialog.offsetHeight - 12))}px`;
}
function renderPicker() {
  if (!picker) return;
  const query = pickerElement("picker-search").value.trim();
  const list = pickerElement("picker-list");
  list.replaceChildren();
  const profiles = pickerElement("picker-profile");
  profiles.hidden = !picker.profiles;
  profiles.replaceChildren();
  for (const profile of picker.profiles || []) profiles.add(new Option(`${profile.name} · ${profile.models.length} 个模型`, profile.id));
  profiles.value = picker.profileId || "";
  const records = new Map((picker.models || []).map(model => [
    modelId(model),
    typeof model === "string" ? {id: model} : model,
  ]));
  if (picker.selected && !records.size) records.set(picker.selected, {id: picker.selected});
  const isImage = picker.mode === "image";
  const ids = [...records.keys()].filter(id => {
    const outputs = records.get(id)?.output_modalities;
    if (!outputs?.length || !picker.mode) return true;
    return outputs.includes(isImage ? "image" : "text");
  });
  function imageSource(id) {
    if (records.get(id)?.image_source) return records.get(id).image_source;
    return records.get(id)?.output_modalities?.includes("image") ? "生图" : "";
  }
  if (isImage) ids.sort((a,b) => Number(Boolean(imageSource(b))) - Number(Boolean(imageSource(a))));
  const matches = ids.filter(id => `${id} ${isImage ? imageSource(id) : ""}`.toLowerCase().includes(query.toLowerCase()));
  for (const id of matches) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "picker-option";
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(id === picker.selected));
    button.title = id;
    const label = document.createElement("span");
    label.textContent = id;
    button.append(label);
    const context = records.get(id)?.context_window;
    const source = isImage && imageSource(id);
    if (source || context) {
      const meta = document.createElement("small");
      meta.className = "picker-context";
      meta.textContent = source || formatContext(context);
      button.append(meta);
    }
    if (id === picker.selected) {
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 24 24");
      const path = document.createElementNS(svg.namespaceURI, "path");
      path.setAttribute("d", "m5 12 4 4L19 6");
      svg.append(path);
      button.append(svg);
    }
    button.disabled = picker.loading;
    button.onclick = () => choosePickerModel(id);
    list.append(button);
  }
  pickerElement("picker-count").textContent = `${ids.length} 个${isImage ? "候选生图" : "缓存"}模型`;
  pickerElement("picker-status").textContent = picker.loading ? "正在请求，支持取消或关闭…" : picker.error || (
    picker.selected && !records.has(picker.selected) ? `当前所选模型「${picker.selected}」不在模型列表中，请刷新列表并切换可用模型。` :
    !matches.length ? "没有匹配模型，可刷新列表或输入模型 ID。" : !picker.models.length ? "还没有缓存列表，可使用当前模型或主动刷新。" : ""
  );
  pickerElement("picker-profile").disabled = picker.loading;
  pickerElement("picker-custom").hidden = !query || records.has(query);
  pickerElement("picker-custom").textContent = `使用模型 ID：${query}`;
  pickerElement("picker-custom").disabled = picker.loading;
  pickerElement("picker-refresh").textContent = picker.loading ? "取消请求" : "刷新列表";
  placePicker();
  if (!query) list.querySelector('[aria-selected="true"]')?.scrollIntoView({block: "nearest"});
}
function formatContext(value) {
  if (value == null || !Number.isFinite(Number(value))) return "未知";
  const number = Number(value);
  if (number >= 1000000) return `${Number((number / 1000000).toFixed(2))}M`;
  if (number >= 1000) return `${Number((number / 1000).toFixed(1))}K`;
  return String(number);
}
function showModelPicker(options) {
  picker = {models: [], loading: false, error: "", ...options};
  pickerElement("picker-search").value = "";
  pickerElement("picker-title").textContent = options.title || "选择模型";
  const profiles = pickerElement("picker-profile");
  profiles.onchange = () => picker?.onProfile?.(profiles.value);
  if (!pickerElement("model-picker").open) pickerElement("model-picker").showModal();
  renderPicker();
  pickerElement("picker-search").focus();
}
function updatePicker(values) {
  if (!picker) return;
  Object.assign(picker, values);
  renderPicker();
}
function choosePickerModel(id) {
  if (!picker || picker.loading) return;
  picker.onSelect(id);
}
function closePicker() {
  if (picker?.loading) picker.onCancel?.();
  pickerElement("model-picker").close();
}
function refreshPicker() {
  if (!picker) return;
  if (picker.loading) picker.onCancel?.();
  else picker.onRefresh?.();
}
document.addEventListener("DOMContentLoaded", () => {
  pickerElement("picker-search").oninput = renderPicker;
  pickerElement("picker-close").onclick = closePicker;
  pickerElement("model-picker").addEventListener("cancel", () => {
    if (picker?.loading) picker.onCancel?.();
  });
  pickerElement("model-picker").addEventListener("close", () => {
    if (!pickerElement("model-picker").open) picker = null;
  });
  pickerElement("model-picker").addEventListener("click", event => {
    const box = pickerElement("model-picker").getBoundingClientRect();
    if (event.target === pickerElement("model-picker") &&
        (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom)) closePicker();
  });
  pickerElement("picker-custom").onclick = () => choosePickerModel(pickerElement("picker-search").value.trim());
  pickerElement("picker-refresh").onclick = refreshPicker;
  pickerElement("model-picker").addEventListener("keydown", event => {
    const options = [...pickerElement("picker-list").querySelectorAll("button:not(:disabled)")];
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) &&
        (event.key.startsWith("Arrow") || event.target !== pickerElement("picker-search"))) {
      event.preventDefault();
      let index = options.indexOf(document.activeElement);
      index = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1 :
        (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
      options[index]?.focus();
    }
    if (event.key === "Enter" && event.target === pickerElement("picker-search")) {
      event.preventDefault();
      if (options.length) options[0].click();
      else if (!pickerElement("picker-custom").hidden) pickerElement("picker-custom").click();
    }
  });
  window.addEventListener("resize", placePicker);
});

  window.FireflyModelPicker = {
    show: showModelPicker,
    update: updatePicker,
    close: closePicker,
    refresh: refreshPicker,
    formatContext,
    isOpen: () => Boolean(pickerElement("model-picker")?.open),
  };
  window.showModelPicker = showModelPicker;
  window.updatePicker = updatePicker;
  window.closePicker = closePicker;
  window.formatContext = formatContext;
})();
