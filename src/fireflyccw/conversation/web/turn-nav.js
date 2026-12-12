"use strict";

window.turnNavUI = (() => {
  const $ = id => document.getElementById(id);
  let lastSignature = "";
  let turns = [];
  let activeId = "";
  let hoveredId = "";
  let rafPending = false;
  let lockUntil = 0;
  let highlightTimer = 0;
  let hideTimer = 0;

  function cleanText(value) {
    return String(value || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/^\s{0,3}#{1,6}\s+/gm, "")
      .replace(/[*_~`]/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function summarize(item, limit = 140) {
    const text = cleanText(item.content);
    if (text) return text.length > limit ? `${text.slice(0, limit)}…` : text;
    if (item.attachments?.length) {
      const first = item.attachments[0]?.name || "附件";
      return item.attachments.length > 1
        ? `[附件] ${first} 等 ${item.attachments.length} 项`
        : `[附件] ${first}`;
    }
    return "空白消息";
  }

  function formatTime(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  }

  function buildTurns(messages) {
    const result = [];
    for (let index = 0; index < messages.length; index += 1) {
      const user = messages[index];
      if (user.role !== "user") continue;
      const prompts = [summarize(user)];
      while (messages[index + 1]?.role === "user") prompts.push(summarize(messages[++index]));
      const title = prompts.join(" · ");
      let reply = "";
      for (let next = index + 1; next < messages.length && messages[next].role !== "user"; next += 1) {
        if (messages[next].role !== "assistant") continue;
        reply = cleanText(messages[next].content).replaceAll("[[msg]]", " ");
        if (reply) break;
      }
      result.push({
        id: String(user.id),
        index: result.length + 1,
        title: title.length > 140 ? `${title.slice(0, 140)}…` : title,
        excerpt: reply.length > 240 ? `${reply.slice(0, 240)}…` : reply,
        time: formatTime(user.created_at),
      });
    }
    return result;
  }

  function scrollChildIntoView(container, child) {
    if (!container || !child) return;
    const top = child.offsetTop;
    const bottom = top + child.offsetHeight;
    if (top < container.scrollTop) container.scrollTop = Math.max(0, top - 4);
    else if (bottom > container.scrollTop + container.clientHeight) {
      container.scrollTop = bottom - container.clientHeight + 4;
    }
  }

  function offsetTopIn(container, el) {
    if (el.offsetParent === container) return el.offsetTop;
    return el.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop;
  }

  function applyActive(id) {
    if (activeId === id) return;
    activeId = id;
    const dots = $("turn-nav-dots");
    dots?.querySelectorAll(".turn-nav-dot").forEach(dot => {
      const current = dot.dataset.turnId === id;
      dot.classList.toggle("active", current);
      if (current) {
        dot.setAttribute("aria-current", "true");
        scrollChildIntoView(dots, dot);
      } else dot.removeAttribute("aria-current");
    });
  }

  function cancelHide() {
    clearTimeout(hideTimer);
    hideTimer = 0;
  }

  function hidePopover() {
    if (hoveredId) {
      const dot = document.querySelector(`.turn-nav-dot[data-turn-id="${CSS.escape(hoveredId)}"]`);
      dot?.classList.remove("hovered");
    }
    hoveredId = "";
    const popover = $("turn-nav-popover");
    if (popover) {
      popover.classList.remove("visible");
      popover.hidden = true;
    }
  }

  function scheduleHide() {
    cancelHide();
    hideTimer = window.setTimeout(hidePopover, 110);
  }

  function positionPopover(dot) {
    const nav = $("turn-nav");
    const popover = $("turn-nav-popover");
    const column = document.querySelector(".chat-column");
    if (!nav || !popover || !column || !dot) return;
    const navRect = nav.getBoundingClientRect();
    const dotRect = dot.getBoundingClientRect();
    const columnRect = column.getBoundingClientRect();
    const height = popover.getBoundingClientRect().height;
    const desired = dotRect.top + dotRect.height / 2 - navRect.top - height / 2;
    const min = columnRect.top - navRect.top + 8;
    const max = Math.max(min, columnRect.bottom - navRect.top - height - 8);
    const snapped = Math.round(Math.min(max, Math.max(min, desired)));
    popover.style.setProperty("--turn-preview-top", `${snapped}px`);
  }

  function showPopover(id, dot) {
    const turn = turns.find(item => item.id === id);
    const popover = $("turn-nav-popover");
    if (!turn || !popover) return;
    cancelHide();
    hoveredId = id;
    $("turn-nav-dots")?.querySelectorAll(".turn-nav-dot").forEach(item => {
      item.classList.toggle("hovered", item.dataset.turnId === id);
    });
    $("turn-nav-title").textContent = turn.title;
    const excerpt = $("turn-nav-excerpt");
    excerpt.textContent = turn.excerpt;
    excerpt.hidden = !turn.excerpt;
    $("turn-nav-count").textContent = `${turn.index} / ${turns.length}`;
    const time = $("turn-nav-time");
    time.textContent = turn.time;
    time.hidden = !turn.time;
    popover.hidden = false;
    positionPopover(dot);
    requestAnimationFrame(() => {
      positionPopover(dot);
      popover.classList.add("visible");
    });
  }

  function refreshActive() {
    if (!turns.length || performance.now() < lockUntil) return;
    const container = $("messages");
    if (!container) return;
    if (container.scrollHeight - container.scrollTop - container.clientHeight <= 24) {
      applyActive(turns[turns.length - 1].id);
      return;
    }
    const anchor = container.scrollTop + 110;
    let current = turns[0].id;
    for (const turn of turns) {
      const el = container.querySelector(`.message.user[data-message-id="${CSS.escape(turn.id)}"]`);
      if (!el) continue;
      if (offsetTopIn(container, el) <= anchor) current = turn.id;
      else break;
    }
    applyActive(current);
  }

  function scheduleRefresh() {
    if (rafPending || !turns.length) return;
    rafPending = true;
    requestAnimationFrame(() => {
      rafPending = false;
      refreshActive();
    });
  }

  function jumpTo(id) {
    const container = $("messages");
    const target = container?.querySelector(`.message.user[data-message-id="${CSS.escape(String(id))}"]`);
    if (!target) return;
    hidePopover();
    applyActive(String(id));
    lockUntil = performance.now() + 550;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    const top = Math.max(0, offsetTopIn(container, target) - 20);
    if (typeof container.scrollTo === "function") container.scrollTo({top, behavior: reduced ? "auto" : "smooth"});
    else container.scrollTop = top;
    container.querySelectorAll(".message.turn-highlight").forEach(el => el.classList.remove("turn-highlight"));
    void target.offsetWidth;
    target.classList.add("turn-highlight");
    clearTimeout(highlightTimer);
    highlightTimer = window.setTimeout(() => target.classList.remove("turn-highlight"), 950);
  }

  function sync(state) {
    const nav = $("turn-nav");
    const dots = $("turn-nav-dots");
    const popover = $("turn-nav-popover");
    const column = document.querySelector(".chat-column");
    if (!nav || !dots || !popover) return;
    const nextTurns = buildTurns(state?.messages || []);
    if (!nextTurns.length) {
      turns = [];
      lastSignature = "";
      activeId = "";
      hidePopover();
      nav.hidden = true;
      column?.classList.remove("has-turn-nav");
      dots.replaceChildren();
      return;
    }
    nav.hidden = false;
    column?.classList.add("has-turn-nav");
    const convKey = `${state.mode || ""}:${state.active || ""}`;
    const signature = `${convKey}|${nextTurns.map(t => `${t.id}:${t.title}:${t.excerpt}:${t.time}`).join("\n")}`;
    if (signature !== lastSignature) {
      lastSignature = signature;
      turns = nextTurns;
      activeId = "";
      const fragment = document.createDocumentFragment();
      for (const turn of turns) {
        const dot = document.createElement("button");
        dot.type = "button";
        dot.className = "turn-nav-dot";
        dot.dataset.turnId = turn.id;
        dot.setAttribute("aria-label", `跳转到第 ${turn.index} 轮：${turn.title}`);
        dot.addEventListener("mouseenter", () => showPopover(turn.id, dot));
        dot.addEventListener("mouseleave", scheduleHide);
        dot.addEventListener("focus", () => showPopover(turn.id, dot));
        dot.addEventListener("blur", scheduleHide);
        dot.addEventListener("click", () => jumpTo(turn.id));
        fragment.append(dot);
      }
      dots.replaceChildren(fragment);
      lockUntil = 0;
    }
    refreshActive();
  }

  const popover = $("turn-nav-popover");
  popover?.addEventListener("mouseenter", cancelHide);
  popover?.addEventListener("mouseleave", scheduleHide);
  popover?.addEventListener("click", () => hoveredId && jumpTo(hoveredId));
  $("messages")?.addEventListener("scroll", scheduleRefresh, {passive: true});
  window.addEventListener("resize", () => {
    scheduleRefresh();
    if (hoveredId) {
      const dot = document.querySelector(`.turn-nav-dot[data-turn-id="${CSS.escape(hoveredId)}"]`);
      if (dot) positionPopover(dot);
    }
  }, {passive: true});

  return {sync, jumpTo, refreshActive};
})();
