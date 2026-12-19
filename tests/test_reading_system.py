"""Tests for the three-stage literature reading system (skills, store, tools, bridge, directive)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication

from fireflyccw.conversation.store import ConversationStore
from fireflyccw.conversation.window import ConversationBridge, READING_MODES, RequestWorker, reading_mode_directive
from fireflyccw.memory.writing_ledger import open_writing_ledger
from fireflyccw.runtime import PROMPTS
from fireflyccw.writing.literature import literature_tools
from fireflyccw.writing.literature_settings import LiteratureSettings
from fireflyccw.writing.reading_bridge import ReadingBridge
from fireflyccw.writing.reading_store import (
    MAX_JSON_BYTES, MAX_LIST_ITEMS, MAX_TEXT_LENGTH, STAGE_ORDER, STAGES, open_reading_store,
)
from fireflyccw.writing.reading_tools import reading_tools
from tests.test_memory_bridge_and_ui import Page

ROOT = Path(__file__).resolve().parents[1]
ACADEMIC = ROOT / "src/fireflyccw/writing/academic"
WEB = ROOT / "src/fireflyccw/conversation/web"


class ReadingSkillContractTests(unittest.TestCase):
    def test_reading_skill_files_indexed_and_no_raw_mermaid(self):
        refs = ACADEMIC / "references"
        files = [
            refs / "literature-reading.md",
            refs / "reading-mode-map.md",
            refs / "reading-mode-deconstruct.md",
            refs / "reading-mode-critique.md",
            refs / "reading-mode-figure.md",
            refs / "reading-mode-polish.md",
        ]
        for path in files:
            self.assertTrue(path.is_file(), str(path))
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("```mermaid", text.lower())
        skill = (ACADEMIC / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("references/literature-reading.md", skill)
        self.assertIn("literature-reading.md", PROMPTS["writing"])
        for mode in ("map", "deconstruct", "critique", "figure", "polish"):
            directive = reading_mode_directive(mode)
            self.assertIn(f"reading-mode-{mode}.md", directive)
            self.assertIn(mode, directive)
        self.assertIn("view_pdf_page", reading_mode_directive("figure"))
        self.assertIn("firefly-figure://", reading_mode_directive("figure"))
        self.assertIn("必须先调用 view_pdf_page", reading_mode_directive("figure"))
        figure_skill = (ACADEMIC / "references/reading-mode-figure.md").read_text(encoding="utf-8")
        self.assertIn("必须先调用 `view_pdf_page`", figure_skill)
        self.assertIn("firefly-figure://", figure_skill)
        self.assertIn("禁止仅凭提取文本跳过看图", figure_skill)
        self.assertIn("natural-academic-prose.md", reading_mode_directive("polish"))
        self.assertEqual(reading_mode_directive(""), "")
        self.assertEqual(reading_mode_directive("invalid"), "")
        self.assertEqual(READING_MODES, {"", "map", "deconstruct", "critique", "figure", "polish"})


class ProjectReadingStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_project_isolation_stage_upgrade_and_chinese_fts(self):
        self.assertEqual(STAGES, ("triaged", "deconstructed", "critiqued"))
        self.assertEqual(STAGE_ORDER, {"triaged": 0, "deconstructed": 1, "critiqued": 2})

        with open_reading_store(self.root, "proj-a") as store_a, open_reading_store(self.root, "proj-b") as store_b:
            saved_map = store_a.upsert_domain_map(
                "合成孔径雷达地表形变监测",
                overview="利用多时相 InSAR 监测微米级地表形变。",
                subproblems=[{"name": "大气相位延迟校正"}],
                glossary=[{"term": "相干性", "plain": "两景影像相位稳定程度"}],
                evolution=[{"from": "D-InSAR", "to": "PS-InSAR", "why": "克服时空失相干"}],
                experiment_norms=[{"metric": "RMSE", "baseline": "SBAS-InSAR"}],
                frontier_summary="物理约束深度学习已开始用于大气延迟分离。",
                reading_roadmap=[{"order": 1, "paper": "Ferretti 2001"}],
            )
            self.assertEqual(saved_map["topic"], "合成孔径雷达地表形变监测")
            self.assertEqual(store_b.list_domain_maps(), [])

            # Search domain map by topic and by Chinese term + punctuation safety
            found_map = store_a.search_notes("合成孔径雷达")
            self.assertEqual(len(found_map["domain_maps"]), 1)
            self.assertEqual(store_a.search_notes('InSAR: "RMSE" (test)')["domain_maps"][0]["topic"], "合成孔径雷达地表形变监测")

            # Paper note incremental merge: deconstructed -> critiqued -> re-upsert triaged keeps critiqued & fields
            key = "doi:10.1000/SAR-2025.01"
            p1 = store_a.upsert_paper_note(
                key,
                title="物理引导的大气相位分离网络",
                authors="Zhang et al.",
                year=2025,
                venue="TGRS",
                species="hybrid",
                reading_stage="deconstructed",
                problem_solved="山区地形相关大气延迟与真实形变耦合",
                author_insight="将高程梯度先验直接编码为分层残差约束",
                method_mechanics="双分支分离形变与对流层延迟 (p.4)",
                achieved_level="RMSE 从 8.2mm 降至 3.1mm (p.9)",
                evidence_anchors=[{"page": 9, "quote": "RMSE reduced to 3.1 mm"}],
                linked_section_key="related_work",
            )
            self.assertEqual(p1["reading_stage"], "deconstructed")

            p2 = store_a.upsert_paper_note(
                key,
                reading_stage="critiqued",
                critique={"cost_transfer": "依赖高精度 DEM 输入", "missing_exp": "未测试高湿度热带山地"},
            )
            self.assertEqual(p2["reading_stage"], "critiqued")
            self.assertEqual(p2["author_insight"], "将高程梯度先验直接编码为分层残差约束")
            self.assertEqual(p2["critique"]["cost_transfer"], "依赖高精度 DEM 输入")

            # Re-running a lower stage must NOT downgrade stage or wipe critique
            p3 = store_a.upsert_paper_note(
                key,
                reading_stage="triaged",
                critique={"mechanism_check": "去掉高程约束后 RMSE 回升至 6.4mm"},
            )
            self.assertEqual(p3["reading_stage"], "critiqued")
            self.assertEqual(p3["critique"]["cost_transfer"], "依赖高精度 DEM 输入")
            self.assertEqual(p3["critique"]["mechanism_check"], "去掉高程约束后 RMSE 回升至 6.4mm")

            # Uppercase / punctuation paper_key FTS join & update deduplication must work cleanly
            found = store_a.search_notes("高程梯度", species="hybrid", stage="critiqued", section_key="related_work")
            self.assertEqual([item["paper_key"] for item in found["paper_notes"]], [key])
            self.assertEqual(store_b.search_notes("高程梯度")["paper_notes"], [])

            state = store_a.export_state()
            self.assertEqual(state["stats"]["maps"], 1)
            self.assertEqual(state["stats"]["papers"], 1)
            self.assertEqual(state["stats"]["by_species"], {"hybrid": 1})
            self.assertEqual(state["stats"]["by_stage"], {"critiqued": 1})

            self.assertTrue(store_a.delete_paper_note(key))
            self.assertEqual(store_a.search_notes("高程梯度")["paper_notes"], [])
            self.assertTrue(store_a.delete_domain_map(saved_map["id"]))
            self.assertEqual(store_a.list_domain_maps(), [])

    def test_store_limits_keys_strings_lists_and_json_payloads(self):
        with open_reading_store(self.root, "limits") as store:
            with self.assertRaises(ValueError):
                store.upsert_domain_map("x" * 201)
            with self.assertRaises(ValueError):
                store.upsert_domain_map("topic", overview="x" * (MAX_TEXT_LENGTH + 1))
            with self.assertRaises(ValueError):
                store.upsert_domain_map("topic", subproblems=list(range(MAX_LIST_ITEMS + 1)))
            with self.assertRaises(ValueError):
                store.upsert_domain_map("topic", subproblems=["x" * 600 for _ in range(MAX_LIST_ITEMS)])


class ReadingToolsAndBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if QApplication.instance() is None:
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = ConversationStore(self.root)
        self.addCleanup(self.store.db.close)

    def test_reading_tools_promote_to_writing_ledger_and_preserve_literature_tools(self):
        settings = LiteratureSettings(self.root / "lit.json", {})
        settings.save({})
        self.assertEqual(
            [tool.name for tool in literature_tools(settings, cache_dir=self.root / "cache")],
            ["search_literature", "verify_citation", "fetch_paper_fulltext"],
        )

        events = []
        tools = {t.name: t for t in reading_tools(self.root, "proj-one", on_change=events.append)}
        self.assertEqual(
            set(tools.keys()),
            {"save_domain_map", "save_paper_note", "query_reading_notes", "promote_note_to_writing_memory"},
        )

        res_map = tools["save_domain_map"].invoke({
            "topic": "稀疏注意力",
            "overview": "降低长上下文自注意力二次复杂度。",
        })
        self.assertTrue(res_map["ok"])

        res_paper = tools["save_paper_note"].invoke({
            "paper_key": "arxiv:2501.00001",
            "title": "Native Sparse Attention",
            "species": "method",
            "reading_stage": "deconstructed",
            "problem_solved": "长序列解码显存带宽受限",
            "author_insight": "硬件对齐分块压缩 + 精选精细块 + 滑窗三路协同",
            "achieved_level": "64k 长度解码加速 11.6x (p.7)",
            "limitations_and_takeaways": "需要端到端预训练协同适应",
        })
        self.assertTrue(res_paper["ok"])

        res_query = tools["query_reading_notes"].invoke({"query": "硬件对齐"})
        self.assertTrue(res_query["ok"])
        self.assertEqual(len(res_query["paper_notes"]), 1)

        for target_type in ("term", "fact", "claim", "gap"):
            promoted = tools["promote_note_to_writing_memory"].invoke({
                "paper_key": "arxiv:2501.00001",
                "target_type": target_type,
            })
            self.assertTrue(promoted["ok"], promoted)

        with open_writing_ledger(self.root, "proj-one") as ledger:
            state = ledger.export_state()
            self.assertEqual(len(state["glossary"]), 1)
            self.assertEqual(len(state["locked_facts"]), 1)
            self.assertEqual(len(state["claims"]), 1)
            self.assertEqual(len(state["open_gaps"]), 1)
        self.assertIn("reading", events)
        self.assertIn("writing", events)

    def test_reading_bridge_thread_safety_and_mode_directive_does_not_pollute_store(self):
        cid = self.store.create("writing", title="文献精读")
        pid = self.store.get(cid)["project_id"]

        conv_bridge = ConversationBridge(None, root=self.root)
        self.addCleanup(conv_bridge.stop_memory)
        self.addCleanup(conv_bridge.store.db.close)
        conv_bridge.switchMode("writing")
        conv_bridge.active["writing"] = cid
        conv_bridge.active_project = pid

        conv_bridge.setReadingMode("map")
        self.assertEqual(conv_bridge.reading_mode, "map")
        self.assertEqual(conv_bridge.payload()["reading_mode"], "map")
        conv_bridge.setReadingMode("invalid_mode")
        self.assertEqual(conv_bridge.reading_mode, "map")

        reading_bridge = ReadingBridge(conv_bridge)
        with open_reading_store(self.root, pid) as store:
            store.upsert_paper_note(
                "local:demo.pdf",
                title="Demo Paper",
                problem_solved="解决样本漂移",
                achieved_level="F1=92.4%",
            )

        state_resp = json.loads(reading_bridge.readingState())
        self.assertTrue(state_resp["ok"])
        self.assertEqual(state_resp["project_id"], pid)
        self.assertEqual(state_resp["state"]["stats"]["papers"], 1)

        promote_resp = json.loads(reading_bridge.promotePaperNote("local:demo.pdf", "fact", "{}"))
        self.assertTrue(promote_resp["ok"])
        self.assertTrue(promote_resp["promoted"])
        for payload in ("[]", "null"):
            result = json.loads(reading_bridge.promotePaperNote("local:demo.pdf", "fact", payload))
            self.assertFalse(result["ok"])
            self.assertIn("JSON 对象", result["error"])

        # Cross-thread _notify_from_worker must emit signal on GUI/main thread
        main_thread = threading.get_ident()
        emitted = []
        reading_bridge.changed.connect(lambda kind: emitted.append((kind, threading.get_ident())))
        worker_thread = threading.Thread(target=lambda: reading_bridge._notify_from_worker("reading"))
        worker_thread.start()
        worker_thread.join()
        QCoreApplication.processEvents()
        self.assertEqual(emitted, [("reading", main_thread)])

        # Verify RequestWorker injects directive into LLM content without changing stored user message
        captured = {}

        class FakeAgent:
            def stream(self, payload, config, stream_mode=None):
                captured["content"] = payload["messages"][0].content
                return iter([])

        class FakeContext:
            def __enter__(self):
                return FakeAgent(), {}
            def __exit__(self, *_):
                return False

        msg_id = conv_bridge.store.submit(cid, "请帮我梳理这个方向")
        for mode in ("figure", "polish"):
            worker = RequestWorker(
                conv_bridge.store.get(cid), "请帮我梳理这个方向", object(), self.root, None,
                message_id=msg_id, attachments=[], reading_mode=mode,
            )
            with patch("fireflyccw.conversation.window.open_agent", return_value=FakeContext()):
                worker._request("")
            self.assertIn(f"reading-mode-{mode}.md", captured["content"])
            self.assertIn("请帮我梳理这个方向", captured["content"])
        saved_msgs = conv_bridge.store.messages(cid)
        self.assertEqual(saved_msgs[-1]["content"], "请帮我梳理这个方向")


class ReadingUIContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.page = Page(cls.html)
        cls.ids = {attrs["id"]: (tag, attrs, parents)
                   for tag, attrs, parents in cls.page.elements if "id" in attrs}

    def test_external_assets_csp_unique_ids_and_safe_rendering(self):
        counts = Counter(attrs["id"] for _, attrs, _ in self.page.elements if "id" in attrs)
        self.assertTrue(all(count == 1 for count in counts.values()))
        policies = [attrs["content"] for tag, attrs, _ in self.page.elements
                    if tag == "meta" and attrs.get("http-equiv", "").lower() == "content-security-policy"]
        self.assertEqual(policies, ["default-src 'self' qrc:; script-src 'self' qrc:; "
                                    "style-src 'self'; img-src 'self' data:; connect-src 'none'"])
        for tag, attrs, _ in self.page.elements:
            self.assertNotEqual(tag, "style")
            self.assertNotIn("style", attrs)
            self.assertFalse(any(key.startswith("on") for key in attrs))
            if tag == "script":
                self.assertTrue(attrs.get("src"))
                self.assertNotIn("://", attrs["src"].replace("qrc://", ""))
        scripts = [attrs["src"] for tag, attrs, _ in self.page.elements if tag == "script"]
        self.assertLess(scripts.index("reading.js"), scripts.index("app.js"))
        self.assertTrue(any(tag == "link" and attrs.get("href") == "reading.css"
                            and attrs.get("rel") == "stylesheet" for tag, attrs, _ in self.page.elements))
        source = (WEB / "reading.js").read_text(encoding="utf-8")
        self.assertIn("textContent", source)
        for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", ".onclick", ".style"):
            self.assertNotIn(unsafe, source)
        css = (WEB / "reading.css").read_text(encoding="utf-8")
        for name in ("explorer-close", "writing-memory-close", "writing-reading-close"):
            self.assertIn(f".writing-right-sidebar #{name}", css)
        for name in ("review-badge", "writing-memory-badge", "writing-reading-badge"):
            self.assertIn(f".writing-rail-tabs #{name}", css)
        self.assertIn("position: static", css)
        self.assertIn(".writing-reading-panel[hidden]", css)
        self.assertIn("var(--accent)", css)
        self.assertNotIn("@import", css)
        app = (WEB / "app.js").read_text(encoding="utf-8")
        self.assertIn("window.FireflyReading?.init(channel.objects.reading, bridge)", app)
        render = app.split("function render(raw)", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn("window.FireflyReading?.context(state)", render)
        self.assertIn("renderReadingMode();", render)

    def test_mode_bar_panel_tabs_and_initial_sidebar_contract(self):
        tag, attrs, parents = self.ids["reading-mode-bar"]
        self.assertEqual(tag, "div")
        self.assertEqual(self.ids["writing-track-switch"][1]["role"], "radiogroup")
        self.assertEqual(self.ids["writing-track-switch"][1]["aria-label"], "写作方向")
        self.assertIn("hidden", attrs)
        self.assertIn("composer-area", [a.get("class") for _, a in parents])
        self.assertIn("composer", [a.get("id") for _, a in parents])
        self.assertNotIn("writing-mode-popover", self.ids)
        modes = [a for tag, a, parents in self.page.elements if "data-writing-track" in a]
        self.assertEqual([a["data-writing-track"] for a in modes], ["academic", "novel"])
        for index, attrs in enumerate(modes):
            self.assertEqual(attrs["type"], "button")
            self.assertEqual(attrs["role"], "radio")
            self.assertEqual(attrs["aria-checked"], str(index == 0).lower())
        for key in ("explorer-toggle", "writing-reading-toggle", "writing-memory-toggle", "review-open"):
            _, attrs, parents = self.ids[key]
            self.assertEqual(attrs["aria-expanded"], "false")
            self.assertIn("hidden", attrs)
            self.assertIn("writing-rail", [a.get("id") for _, a in parents])
            self.assertNotIn("topbar", [a.get("class") for _, a in parents])
        for previous, following in (("explorer-toggle", "writing-reading-toggle"),
                                    ("writing-reading-toggle", "writing-memory-toggle"),
                                    ("workspace-explorer", "writing-reading-panel"),
                                    ("writing-reading-panel", "writing-memory-panel")):
            self.assertLess(self.html.index(f'id="{previous}"'), self.html.index(f'id="{following}"'))
        self.assertIn("writing-sidebar-body", [a.get("class") for _, a in self.ids["writing-reading-panel"][2]])
        self.assertIn("hidden", self.ids["writing-reading-panel"][1])
        self.assertIn("hidden", self.ids["writing-reading-close"][1])
        for name in ("writing-right-sidebar", "writing-pane-toggle"):
            self.assertIn("hidden", self.ids[name][1])
        self.assertEqual(self.ids["writing-reading-status"][1]["role"], "status")
        self.assertEqual(self.ids["writing-reading-status"][1]["aria-live"], "polite")
        filters = [a["data-reading-species"] for _, a, _ in self.page.elements if "data-reading-species" in a]
        self.assertEqual(filters, ["all", "method", "mechanism", "hybrid", "survey"])
        tabs = [a["data-reading-tab"] for _, a, _ in self.page.elements if "data-reading-tab" in a]
        self.assertEqual(tabs, ["papers", "maps"])

    @unittest.skipUnless(shutil.which("node"), "Node is needed for the browser-free DOM check")
    def test_three_panels_cards_filters_actions_modes_and_stale_callbacks(self):
        # Keep IDs, hidden flags and data attributes tied to the actual HTML.
        markup = [(tag, attrs, next((a["id"] for _, a in reversed(parents) if "id" in a), None))
                  for tag, attrs, parents in self.page.elements
                  if "id" in attrs or any(key.startswith("data-reading-") for key in attrs)]
        script = "const markup = " + json.dumps(markup, ensure_ascii=False) + ";\n" + r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
let focused = null, inputEvents = 0;
class Element {
  constructor(tag = "div", attrs = {}) {
    this.tag = tag; this.children = []; this._text = ""; this.attributes = {...attrs};
    this.hidden = "hidden" in attrs; this.disabled = false; this.value = ""; this.dataset = {};
    this.className = attrs.class || ""; this.listeners = {};
    for (const [key, value] of Object.entries(attrs)) if (key.startsWith("data-"))
      this.dataset[key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = value;
    this.classList = {
      contains: name => this.className.split(/\s+/).includes(name),
      add: name => { if (!this.classList.contains(name)) this.className += ` ${name}`; },
      remove: name => { this.className = this.className.split(/\s+/).filter(x => x !== name).join(" "); },
      toggle: (name, force) => {
        const active = force === undefined ? !this.classList.contains(name) : force;
        active ? this.classList.add(name) : this.classList.remove(name); return active;
      }
    };
    this.elements = new Proxy({}, {get: (fields, key) => fields[key] ||= {value: "", type: "text"}});
  }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(""); }
  set textContent(value) { this._text = String(value ?? ""); this.children = []; }
  set innerHTML(_) { throw new Error("HTML injection is forbidden"); }
  append(...children) { children.forEach(child => { child.parentElement = this; this.children.push(child); }); }
  replaceChildren(...children) { this.textContent = ""; this.append(...children); }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  addEventListener(name, handler) { (this.listeners[name] ||= []).push(handler); }
  dispatchEvent(event) {
    event.target ||= this;
    (this.listeners[event.type] || []).forEach(fn => fn(event));
    this[`on${event.type}`]?.(event);
  }
  click() { if (!this.disabled) this.dispatchEvent({type: "click"}); }
  focus() { focused = this; }
  reset() { Object.values(this.elements).forEach(field => field.value = ""); }
  querySelectorAll(selector) {
    const found = [];
    for (const child of this.children) {
      if (matches(child, selector)) found.push(child);
      found.push(...child.querySelectorAll(selector));
    }
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}
function matches(el, selector) {
  if (selector.startsWith(".")) return el.classList.contains(selector.slice(1));
  const attr = selector.match(/^\[([^=\]]+)(?:="([^"]*)")?\]$/);
  if (attr) return attr[1] in el.attributes && (attr[2] === undefined || el.attributes[attr[1]] === attr[2]);
  return el.tag === selector;
}
const elements = {}, initial = [];
for (const [tag, attrs, parent] of markup) {
  const el = new Element(tag, attrs);
  if (attrs.id) elements[attrs.id] = el;
  initial.push(el);
  elements[parent]?.append(el);
}
const $ = id => elements[id] || null;
const document = {
  body: new Element("body", {"data-app-mode": "chat"}),
  getElementById: $, createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag),
  querySelectorAll: selector => initial.filter(el => matches(el, selector)),
  querySelector: selector => initial.find(el => matches(el, selector)) || null
};
const window = {addEventListener() {}};
const calls = [], modes = [], reads = [];
let changed, mutationCallback = null, deferMutation = false, failMutation = false;
let state = {mode: "writing", active_project: "one", reading_mode: "", workspace: {custom: false}};
const bridge = {setReadingMode: mode => modes.push(mode)};
const sandbox = {document, window, $, bridge, state, clearTimeout, setTimeout, MutationObserver: class { observe() {} },
  Event: class {constructor(type) { this.type = type; }}};
vm.createContext(sandbox);
for (const file of ["workspace.js", "memory.js", "reading.js"])
  vm.runInContext(fs.readFileSync(`${process.argv[2]}/${file}`, "utf8"), sandbox);
const app = fs.readFileSync(`${process.argv[2]}/app.js`, "utf8");
vm.runInContext(app.slice(app.indexOf("function renderReadingMode()"), app.indexOf("function render(raw)")), sandbox);
sandbox.bindReadingModes();
$("input").addEventListener("input", () => inputEvents++);
const memory = {
  changed: {connect() {}},
  writingState: cb => cb(JSON.stringify({ok: true, project_id: state.active_project,
    project_name: "项目", state: state.active_project ? {charter: {}, open_gaps: []} : null, history: []}))
};
const reading = {
  changed: {connect: callback => changed = callback},
  readingState: cb => reads.push(cb),
  promotePaperNote: (key, type, payload, cb) => {
    calls.push(["promote", key, type, payload]);
    if (deferMutation) { mutationCallback = cb; return; }
    cb(JSON.stringify(failMutation ? {ok: false, error: "写入失败"} : {ok: true, promoted: true, project_id: state.active_project}));
  },
  deletePaperNote: (key, cb) => { calls.push(["paper-delete", key]); cb(JSON.stringify({ok: true, deleted: true, project_id: state.active_project})); },
  deleteDomainMap: (id, cb) => { calls.push(["map-delete", id]); cb(JSON.stringify({ok: true, deleted: true, project_id: state.active_project})); }
};
const api = window.FireflyReading, pane = window.FireflyWritingPane;
window.FireflyMemory.init(memory, bridge);
window.workspaceUI.bind(bridge, null);
api.init(reading, bridge);
function context(next) {
  state = next; sandbox.state = next;
  document.body.dataset.appMode = next.mode;
  window.workspaceUI.context(next);
  window.FireflyMemory.context(next);
  api.context(next);
  sandbox.renderReadingMode();
}
const attack = '<img src=x onerror="alert(1)">';
const notes = ["method", "mechanism", "hybrid", "survey"].map((species, i) => ({
  paper_key: `local:${i}.pdf`, title: i ? `Paper ${i}` : attack, authors: "张三", year: 2026, venue: "TGRS",
  species, reading_stage: i ? "deconstructed" : "critiqued", problem_solved: `痛点${i}`,
  author_insight: `切入点${i}`, achieved_level: "F1=92%", method_mechanics: "双分支机制",
  experiment_setup: "对照实验", limitations_and_takeaways: "需要新数据",
  evidence_anchors: [{page: 9, quote: attack}], critique: i ? {} : {cost_transfer: attack}
}));
const data = {ok: true, project_id: "one", project_name: attack, state: {
  paper_notes: notes, domain_maps: [{id: 7, topic: "领域甲", overview: "概览甲",
    subproblems: [{name: "子问题"}], glossary: [{term: attack, plain: "术语释义"}],
    evolution: [{from: "旧方法", to: "新方法", why: "降低代价"}],
    experiment_norms: [{metric: "RMSE", baseline: "对照"}], frontier_summary: "前沿甲",
    reading_roadmap: [{order: 1, paper: "路线甲"}]}]
}};
const reply = value => { while (reads.length) reads.shift()(JSON.stringify(value)); };
const papers = () => $("writing-reading-paper-list").querySelectorAll(".reading-card");
const maps = () => $("writing-reading-map-list").querySelectorAll(".reading-card");
const findButton = (root, label) => root.querySelectorAll("button").find(el => el.textContent === label);
const choose = species => document.querySelector(`[data-reading-species="${species}"]`).click();
context(state);
assert.equal($("writing-right-sidebar").hidden, true);
assert.equal($("writing-pane-toggle").hidden, false);
assert.equal($("reading-mode-bar").hidden, false);
reply(data);
assert.equal(papers().length, 4);
assert.equal(maps().length, 1);
assert.equal(papers()[0].querySelector("h3").textContent, attack);
assert.equal(papers()[0].querySelectorAll("img").length, 0);
assert.equal($("writing-reading-project").textContent, attack);
for (const text of ["张三", "2026", "TGRS", "方法工程", "已审读", "痛点0", "切入点0", "F1=92%",
                    "双分支机制", "对照实验", "审读要点", "代价转移"])
  assert.ok(papers()[0].textContent.includes(text), text);
assert.equal(papers()[1].textContent.includes("审读要点"), false);
for (const text of ["概览甲", "问题版图", "高频术语表", "术语释义", "演进脉络", "旧方法",
                    "实验规范", "RMSE", "研究进展", "前沿甲", "阅读顺序", "路线甲", attack])
  assert.ok(maps()[0].textContent.includes(text), text);
assert.ok(papers()[0].querySelectorAll("details").every(el => !el.open));
assert.equal($("writing-reading-badge").textContent, "5");
assert.equal($("writing-pane-badge").hidden, true);
assert.ok($("input").placeholder.includes("修改文稿"));
assert.equal(document.querySelectorAll("[data-reading-mode]").length, 0);
state.reading_mode = "map"; sandbox.renderReadingMode();
assert.ok($("input").placeholder.includes("修改文稿"));
const panels = ["workspace-explorer", "writing-reading-panel", "writing-memory-panel"];
const toggles = ["explorer-toggle", "writing-reading-toggle", "writing-memory-toggle"];
function only(index) {
  panels.forEach((id, i) => assert.equal($(id).hidden, i !== index, id));
  toggles.forEach((id, i) => {
    assert.equal($(id).attributes["aria-expanded"], String(i === index), id);
    assert.equal($(id).classList.contains("active"), i === index, id);
  });
  assert.equal($("writing-right-sidebar").hidden, index < 0);
  assert.equal($("writing-pane-toggle").attributes["aria-expanded"], String(index >= 0));
}
for (const from of [0, 1, 2]) {
  $(toggles[from]).click(); reply(data);
  for (const to of [0, 1, 2]) {
    // Exercise every direction, with actual module handlers and coordinator.
    [() => window.workspaceUI.setOpen(true, true), () => api.setReadingOpen(true),
      () => window.FireflyMemory.setWritingOpen(true)][to]();
    reply(data); only(to);
    $("writing-pane-close").click(); only(-1);
    $("writing-pane-toggle").click(); reply(data); only(to);
  }
}
api.setReadingOpen(true); reply(data); only(1);
pane.setLastTab("invalid"); pane.close(); pane.openLastTab(); reply(data); only(1);
document.body.classList.add("reviewing"); pane.sync();
assert.equal($("writing-right-sidebar").hidden, true);
assert.equal($("writing-pane-toggle").hidden, true);
document.body.classList.remove("reviewing"); pane.sync(); only(1);
$("review-badge").hidden = false; $("review-badge").textContent = "2";
$("writing-memory-badge").hidden = false; $("writing-memory-badge").textContent = "3";
pane.sync(); assert.equal($("writing-pane-badge").textContent, "5");
$("review-badge").hidden = true; $("writing-memory-badge").hidden = true;
pane.sync(); assert.equal($("writing-pane-badge").hidden, true);
for (const type of ["method", "mechanism", "hybrid", "survey"]) {
  choose(type); assert.equal(papers().length, 1);
  assert.equal(papers()[0].dataset.paperKey, notes.find(note => note.species === type).paper_key);
  assert.equal(document.querySelector(`[data-reading-species="${type}"]`).attributes["aria-pressed"], "true");
}
choose("all"); assert.equal(papers().length, 4);
findButton(papers()[0], "继续审读").click();
assert.equal(modes.length, 0);
assert.equal(focused, $("input"));
assert.ok($("input").value.includes("local:0.pdf"));
assert.ok($("input").value.includes(attack));
assert.equal(inputEvents, 1);
for (const [type, label] of [["term", "术语"], ["fact", "数值"], ["claim", "主张"], ["gap", "缺口"]]) {
  const control = findButton(papers()[0], label);
  control.click();
  assert.deepEqual(calls.at(-1), ["promote", "local:0.pdf", type, "{}"]);
  assert.equal(control.disabled, false);
  assert.equal($("writing-reading-status").textContent, `已将${label}写入项目记忆。`);
}
failMutation = true;
findButton(papers()[0], "术语").click();
assert.equal($("writing-reading-status").textContent, "写入失败");
assert.equal($("writing-reading-status").dataset.error, "true");
failMutation = false;
document.querySelector('[data-reading-tab="maps"]').click();
assert.equal($("writing-reading-papers").hidden, true);
assert.equal($("writing-reading-maps").hidden, false);
assert.equal(document.querySelector('[data-reading-tab="maps"]').attributes["aria-selected"], "true");
maps()[0].querySelector(".reading-delete").click();
assert.deepEqual(calls.at(-1), ["map-delete", 7]);
reply({...data, state: {...data.state, domain_maps: []}});
assert.equal(maps().length, 0);
assert.equal($("writing-reading-map-list").textContent.includes("领域甲"), false);
assert.ok(findButton($("writing-reading-map-list"), "梳理领域"));
document.querySelector('[data-reading-tab="maps"]').dispatchEvent({type: "keydown", key: "Home", preventDefault() {}});
assert.equal($("writing-reading-papers").hidden, false);
papers()[0].querySelector(".reading-delete").click();
assert.deepEqual(calls.at(-1), ["paper-delete", "local:0.pdf"]);
reply({...data, state: {...data.state, paper_notes: notes.slice(1)}});
assert.equal(papers().length, 3);
choose("method"); assert.equal(papers().length, 0);
assert.ok($("writing-reading-paper-list").textContent.includes("当前类型"));
findButton($("writing-reading-paper-list"), "精读论文").click();
assert.ok($("input").value.includes("精读这篇论文"));
assert.equal(focused, $("input"));
assert.equal($("writing-reading-badge").textContent, "4");
choose("all");
api.refresh(); reply({...data, state: {paper_notes: [], domain_maps: []}});
assert.equal(papers().length, 0); assert.equal(maps().length, 0);
assert.equal($("writing-reading-badge").hidden, true);
assert.equal($("writing-reading-badge").textContent, "");
assert.equal($("writing-reading-paper-list").textContent.includes(attack), false);
$("input").value = "保留草稿";
findButton($("writing-reading-map-list"), "梳理领域").click();
const prepared = $("input").value;
assert.ok(prepared.startsWith("保留草稿") && prepared.includes("阅读顺序"));
findButton($("writing-reading-map-list"), "梳理领域").click();
assert.equal($("input").value, prepared);
api.refresh(); const older = reads.shift();
api.refresh(); reply(data);
older(JSON.stringify({...data, state: null}));
assert.equal(papers().length, 4);
const readCount = reads.length;
api.context(state); assert.equal(reads.length, readCount);
changed("reading"); assert.equal(reads.length, readCount + 1); reply(data);
const card = papers()[0];
deferMutation = true;
const promote = findButton(card, "主张");
const before = calls.length;
promote.click(); promote.click();
assert.equal(calls.length, before + 1); assert.equal(promote.disabled, true);
api.refresh(); const staleProject = reads.shift();
context({...state, active_project: "two"});
assert.equal(papers().length, 0); assert.equal(maps().length, 0);
assert.equal($("writing-reading-badge").hidden, true);
assert.equal($("writing-reading-project").textContent, "尚未选择项目");
reply({ok: true, project_id: "two", project_name: "项目乙", state: {paper_notes: [], domain_maps: []}});
staleProject(JSON.stringify(data));
mutationCallback(JSON.stringify({ok: true, promoted: true, project_id: "one"}));
assert.equal($("writing-reading-project").textContent, "项目乙");
assert.equal($("writing-reading-status").textContent, "");
assert.equal(papers().length, 0);
const beforeStaleClick = calls.length;
findButton(card, "术语").click(); card.querySelector(".reading-delete").click();
assert.equal(calls.length, beforeStaleClick);
api.refresh(); reads.shift()("{");
assert.equal($("writing-reading-status").dataset.error, "true");
assert.ok($("writing-reading-status").textContent.includes("无法读取文献数据"));
reading.readingState = () => { throw new Error("断开连接"); };
api.refresh(); assert.equal($("writing-reading-status").textContent, "断开连接");
reading.readingState = undefined;
api.refresh(); assert.ok($("writing-reading-status").textContent.includes("文献桥接不可用"));
reading.readingState = cb => reads.push(cb);
api.refresh(); const staleChat = reads.shift();
context({mode: "chat", active_project: null});
staleChat(JSON.stringify(data));
only(-1);
assert.equal($("writing-pane-toggle").hidden, true);
assert.equal($("reading-mode-bar").hidden, true);
assert.equal($("input").placeholder, "和流萤说点什么…");
toggles.forEach(id => assert.equal($(id).hidden, true));
assert.equal(papers().length, 0); assert.equal(maps().length, 0);
context({mode: "writing", active_project: null, reading_mode: ""});
assert.equal(reads.length, 0);
assert.ok($("writing-reading-paper-list").textContent.includes("选择一个写作项目"));
console.log("Reading UI contracts passed");
"""
        result = subprocess.run([shutil.which("node"), "-", str(WEB)], input=script,
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
