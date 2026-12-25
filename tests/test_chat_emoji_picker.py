"""Tests for chat emoji/kaomoji picker UI, Firefly sticker pack, persona rules, and Live2D mood cues."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from fireflyccw.character.firefly.voice_core import FIREFLY_VOICE_RULES, build_chat_persona_core
from fireflyccw.conversation.window import ConversationWindow
from fireflyccw.live2d.model import infer_chat_mood

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = REPO_ROOT / "src" / "fireflyccw" / "conversation" / "web"
REGULAR_STICKER_IDS = (
    "happy",
    "cake",
    "cat",
    "thinking",
    "sweat",
    "cry",
    "sunglasses",
    "ignite",
    "love",
    "sleepy",
    "angry",
    "shock",
    "shy",
    "tea",
    "notebook",
    "wave",
)
MOGUANG_STICKER_IDS = (
    "mg_hourglass",
    "mg_smile",
    "mg_wish",
    "mg_wings",
    "mg_shy",
    "mg_thinking",
    "mg_tear",
    "mg_goodnight",
)
JK_STICKER_IDS = (
    "jk_letter",
    "jk_sakura",
    "jk_wink",
    "jk_study",
    "jk_boba",
    "jk_shy",
    "jk_cheer",
    "jk_bye",
)
SAM_STICKER_IDS = (
    "sam_ignite",
    "sam_thumbsup",
    "sam_ready",
    "sam_protect",
    "sam_question",
    "sam_cake",
    "sam_overheat",
    "sam_salute",
)
STICKER_IDS = REGULAR_STICKER_IDS + MOGUANG_STICKER_IDS + JK_STICKER_IDS + SAM_STICKER_IDS


def test_emoji_picker_assets_stickers_and_security_contract():
    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    css = (WEB_ROOT / "emoji-picker.css").read_text(encoding="utf-8")
    js = (WEB_ROOT / "emoji-picker.js").read_text(encoding="utf-8")

    assert 'href="emoji-picker.css"' in html
    assert 'src="emoji-picker.js"' in html
    for element_id in (
        "emoji-picker-wrap",
        "emoji-trigger",
        "emoji-popover",
        "emoji-search",
        "emoji-tabs",
        "emoji-grid",
    ):
        assert f'id="{element_id}"' in html

    assert "backdrop-filter" not in css
    assert "innerHTML" not in js

    sticker_dir = WEB_ROOT / "assets" / "stickers"
    for sticker_id in STICKER_IDS:
        sticker_file = sticker_dir / f"firefly_{sticker_id}.png"
        assert sticker_file.is_file(), f"Missing sticker asset: {sticker_file}"
        assert sticker_file.stat().st_size > 10_000
        assert f'id: "{sticker_id}"' in js


def test_firefly_persona_allows_subtle_natural_emojis_and_stickers_without_stacking():
    prompt_md = (REPO_ROOT / "src" / "fireflyccw" / "character" / "firefly" / "prompt.md").read_text(
        encoding="utf-8"
    )
    assert "禁止输出表情符号" not in prompt_md
    assert "偶尔" in prompt_md and "emoji" in prompt_md.lower()
    assert "不要连续堆砌" in prompt_md
    assert "[[sticker:编号]]" in prompt_md
    for sticker_id in STICKER_IDS:
        assert sticker_id in prompt_md
        assert sticker_id in FIREFLY_VOICE_RULES

    assert "不输出动作描写、旁白、心理独白、emoji" not in FIREFLY_VOICE_RULES
    assert "偶尔带 1 个" in FIREFLY_VOICE_RULES
    assert "不连发堆砌" in FIREFLY_VOICE_RULES
    assert "偶尔带 1 个" in build_chat_persona_core()
    assert "你自己的 Q 版形象" in build_chat_persona_core()
    assert "机械二段模板" in FIREFLY_VOICE_RULES
    from fireflyccw import runtime

    assert "不输出表情符号" not in runtime.PROMPTS["chat"]
    assert "严格遵循当前表情频率设置" in runtime.PROMPTS["chat"]


def test_live2d_infer_chat_mood_recognizes_chat_emojis_kaomoji_and_stickers():
    assert infer_chat_mood("去吧 🔥", "") == "ignite"
    assert infer_chat_mood("", "(=^･ω･^=)") == "cat"
    assert infer_chat_mood("今天吃了 🍰", "") == "cute"
    assert infer_chat_mood("", "好感动 🥹") == "cry"
    assert infer_chat_mood("", "晚安 ✨") == "smile"
    assert infer_chat_mood("哈哈哈 😄", "") == "happy"
    assert infer_chat_mood("[[sticker:ignite]]", "") == "ignite"
    assert infer_chat_mood("[[sticker:cat]]", "") == "cat"
    assert infer_chat_mood("[[sticker:sunglasses]]", "") == "sunglasses"
    assert infer_chat_mood("[[sticker:cry]]", "") == "cry"
    assert infer_chat_mood("[[sticker:angry]]", "") == "angry"
    assert infer_chat_mood("[[sticker:sweat]]", "") == "sweat"
    assert infer_chat_mood("[[sticker:shock]]", "") == "blank"
    assert infer_chat_mood("[[sticker:cake]]", "") == "cute"
    assert infer_chat_mood("[[sticker:love]]", "") == "cute"
    assert infer_chat_mood("[[sticker:thinking]]", "") == "thinking"
    assert infer_chat_mood("[[sticker:jk_letter]]", "") == "cute"
    assert infer_chat_mood("[[sticker:jk_sakura]]", "") == "happy"
    assert infer_chat_mood("[[sticker:jk_wink]]", "") == "cute"
    assert infer_chat_mood("[[sticker:jk_study]]", "") == "thinking"
    assert infer_chat_mood("[[sticker:jk_boba]]", "") == "cute"
    assert infer_chat_mood("[[sticker:jk_shy]]", "") == "cute"
    assert infer_chat_mood("[[sticker:jk_cheer]]", "") == "ignite"
    assert infer_chat_mood("[[sticker:jk_bye]]", "") == "smile"
    assert infer_chat_mood("[[sticker:sam_ignite]]", "") == "ignite"
    assert infer_chat_mood("[[sticker:sam_thumbsup]]", "") == "sunglasses"
    assert infer_chat_mood("[[sticker:sam_question]]", "") == "thinking"
    assert infer_chat_mood("[[sticker:sam_cake]]", "") == "cute"
    assert infer_chat_mood("[[sticker:sam_overheat]]", "") == "sweat"
    assert infer_chat_mood("[[sticker:sam_protect]]", "") == "smile"
    assert infer_chat_mood("[[sticker:mg_hourglass]]", "") == "watch"
    assert infer_chat_mood("[[sticker:mg_smile]]", "") == "happy"
    assert infer_chat_mood("[[sticker:mg_wish]]", "") == "cute"
    assert infer_chat_mood("[[sticker:mg_wings]]", "") == "ignite"
    assert infer_chat_mood("[[sticker:mg_shy]]", "") == "cute"
    assert infer_chat_mood("[[sticker:mg_thinking]]", "") == "thinking"
    assert infer_chat_mood("[[sticker:mg_tear]]", "") == "cry"
    assert infer_chat_mood("[[sticker:mg_goodnight]]", "") == "smile"


def test_emoji_and_firefly_stickers_end_to_end_in_conversation_window(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    window = ConversationWindow(root=tmp_path)
    loaded = {"ok": False}
    loop = QEventLoop()

    def _on_load(ok: bool):
        loaded["ok"] = ok
        loop.quit()

    window.view.loadFinished.connect(_on_load)
    QTimer.singleShot(8000, loop.quit)
    loop.exec()
    assert loaded["ok"], "ConversationWindow page failed to load"

    wait_loop = QEventLoop()
    QTimer.singleShot(400, wait_loop.quit)
    wait_loop.exec()

    result_box = {"value": None}
    js_loop = QEventLoop()

    def _capture(value):
        result_box["value"] = value
        js_loop.quit()

    script = r"""
    (() => {
      try { localStorage.removeItem('fireflyccw.emoji.recent.v1'); } catch {}
      const trigger = document.getElementById('emoji-trigger');
      const popover = document.getElementById('emoji-popover');
      const search = document.getElementById('emoji-search');
      const input = document.getElementById('input');
      const wrap = document.getElementById('emoji-picker-wrap');

      // Open picker: defaults to 流萤常服 tab when recent is empty
      trigger.click();
      const openedAfterClick = !popover.hidden;
      const stickerCount = document.querySelectorAll('#emoji-grid .emoji-item.is-sticker').length;

      // Switch to 流萤·末光, 春日手信 (JK), and 萨姆机甲 (SAM) tabs
      document.querySelector('#emoji-tabs [data-emoji-tab="stickers_moguang"]')?.click();
      const moguangStickerCount = document.querySelectorAll('#emoji-grid .emoji-item.is-sticker').length;
      document.querySelector('#emoji-tabs [data-emoji-tab="stickers_jk"]')?.click();
      const jkStickerCount = document.querySelectorAll('#emoji-grid .emoji-item.is-sticker').length;
      document.querySelector('#emoji-tabs [data-emoji-tab="stickers_sam"]')?.click();
      const samStickerCount = document.querySelectorAll('#emoji-grid .emoji-item.is-sticker').length;
      document.querySelector('#emoji-tabs [data-emoji-tab="stickers_mood"]')?.click();
      const moodStickerCount = document.querySelectorAll('#emoji-grid .emoji-item[data-sticker-id^="mood_"]').length;
      const moodPreview = window.FireflyStickers.formatPreview('[[sticker:mood_littlefish]]');
      const voiceCounts = ['cling','sharp','tsundere'].map(voice => {
        document.querySelector('#emoji-tabs [data-emoji-tab="stickers_' + voice + '"]')?.click();
        return document.querySelectorAll('#emoji-grid .emoji-item[data-sticker-id^="' + voice + '_"]').length;
      });
      document.querySelector('#emoji-tabs [data-emoji-tab="stickers"]')?.click();

      // Shift-click a sticker inserts token into input
      const cakeSticker = document.querySelector('#emoji-grid .emoji-item[data-sticker-id="cake"]');
      input.value = '一起吃 ';
      input.setSelectionRange(4, 4);
      if (cakeSticker) {
        cakeSticker.dispatchEvent(new MouseEvent('click', {bubbles: true, shiftKey: true}));
      }
      const valueAfterStickerInsert = input.value;

      // Search finds emoji + stickers across all outfits
      search.value = '蛋糕';
      search.dispatchEvent(new Event('input', {bubbles: true}));
      const searchStickerFound = Boolean(document.querySelector('#emoji-grid .emoji-item[data-sticker-id="cake"]'));
      const searchSamCakeFound = Boolean(document.querySelector('#emoji-grid .emoji-item[data-sticker-id="sam_cake"]'));
      const searchEmojiFound = Array.from(document.querySelectorAll('#emoji-grid .emoji-item')).some(el => el.textContent === '🍰');

      search.value = '春日手信';
      search.dispatchEvent(new Event('input', {bubbles: true}));
      const searchJkFound = Boolean(document.querySelector('#emoji-grid .emoji-item[data-sticker-id="jk_letter"]'));

      search.value = '末光';
      search.dispatchEvent(new Event('input', {bubbles: true}));
      const searchMoguangFound = Boolean(document.querySelector('#emoji-grid .emoji-item[data-sticker-id="mg_hourglass"]'));

      // Test message sticker rendering (sticker-only, mixed text+sticker, Moguang/JK/SAM forms, and unknown ID safety)
      const host1 = document.createElement('div');
      const r1 = window.FireflyStickers.renderContent(host1, '[[sticker:ignite]]', {isAssistant: false});
      const host2 = document.createElement('div');
      const r2 = window.FireflyStickers.renderContent(host2, '辛苦啦 [[sticker:tea]]', {isAssistant: true});
      const host3 = document.createElement('div');
      const r3 = window.FireflyStickers.renderContent(host3, '[[sticker:../evil]]', {isAssistant: true});
      const host4 = document.createElement('div');
      const r4 = window.FireflyStickers.renderContent(host4, '[[sticker:mg_hourglass]] [[sticker:jk_letter]] [[sticker:sam_ignite]]', {isAssistant: true});

      const previewText = window.FireflyStickers.formatPreview('[[sticker:cake]] 好吃');
      const previewJkSam = window.FireflyStickers.formatPreview('[[sticker:mg_hourglass]] [[sticker:jk_letter]] [[sticker:sam_cake]]');

      // Mode switching hides picker in code mode and restores in chat mode
      window.FireflyEmojiPicker.instance.setMode('code');
      const hiddenInCode = wrap.hidden && popover.hidden;
      window.FireflyEmojiPicker.instance.setMode('chat');
      const visibleInChat = !wrap.hidden;

      return JSON.stringify({
        openedAfterClick,
        stickerCount,
        moguangStickerCount,
        jkStickerCount,
        samStickerCount,
        moodStickerCount,
        moodPreview,
        voiceCounts,
        totalStickers: window.FireflyStickers.list.length,
        valueAfterStickerInsert,
        searchStickerFound,
        searchSamCakeFound,
        searchJkFound,
        searchMoguangFound,
        searchEmojiFound,
        r1StickerOnly: r1.stickerOnly,
        r1ImgSrc: host1.querySelector('.chat-sticker-img')?.getAttribute('src') || '',
        r2HasSticker: r2.hasSticker,
        r2StickerOnly: r2.stickerOnly,
        r2ImgCount: host2.querySelectorAll('.chat-sticker-img').length,
        r3HasSticker: r3.hasSticker,
        r3ImgCount: host3.querySelectorAll('.chat-sticker-img').length,
        r4ImgCount: host4.querySelectorAll('.chat-sticker-img').length,
        r4Srcs: Array.from(host4.querySelectorAll('.chat-sticker-img')).map(el => el.getAttribute('src')),
        previewText,
        previewJkSam,
        hiddenInCode,
        visibleInChat,
      });
    })()
    """
    window.view.page().runJavaScript(script, _capture)
    QTimer.singleShot(5000, js_loop.quit)
    js_loop.exec()
    window.shutdown()

    assert result_box["value"] is not None
    data = json.loads(result_box["value"])
    assert data["openedAfterClick"] is True
    assert data["stickerCount"] == 16
    assert data["moguangStickerCount"] == 8
    assert data["jkStickerCount"] == 8
    assert data["samStickerCount"] == 8
    assert data["moodStickerCount"] == 12
    assert "杂鱼" in data["moodPreview"]
    assert data["voiceCounts"] == [10, 10, 10]
    assert data["totalStickers"] == 82
    assert data["valueAfterStickerInsert"] == "一起吃 [[sticker:cake]]"
    assert data["searchStickerFound"] is True
    assert data["searchSamCakeFound"] is True
    assert data["searchJkFound"] is True
    assert data["searchMoguangFound"] is True
    assert data["searchEmojiFound"] is True
    assert data["r1StickerOnly"] is True
    assert data["r1ImgSrc"] == "assets/stickers/firefly_ignite.png"
    assert data["r2HasSticker"] is True
    assert data["r2StickerOnly"] is False
    assert data["r2ImgCount"] == 1
    assert data["r3HasSticker"] is False
    assert data["r3ImgCount"] == 0
    assert data["r4ImgCount"] == 3
    assert data["r4Srcs"] == [
        "assets/stickers/firefly_mg_hourglass.png",
        "assets/stickers/firefly_jk_letter.png",
        "assets/stickers/firefly_sam_ignite.png",
    ]
    assert data["previewText"] == "[流萤 · 吃蛋糕卷] 好吃"
    assert data["previewJkSam"] == "[流萤(末光) · 轻捧沙漏] [流萤(春日手信) · 春日手信] [萨姆 · 机甲捧蛋糕]"
    assert data["hiddenInCode"] is True
    assert data["visibleInChat"] is True


def test_chat_expression_frequency_preferences_and_prompt_injection(tmp_path: Path, monkeypatch):
    from fireflyccw import runtime
    from fireflyccw.character.firefly.voice_core import (
        CHAT_EXPRESSION_FREQUENCIES,
        chat_expression_directive,
        normalize_chat_expression_frequency,
    )
    from fireflyccw.preferences import PreferencesBridge

    assert normalize_chat_expression_frequency("invalid") == "balanced"
    directives = {level: chat_expression_directive(level) for level in CHAT_EXPRESSION_FREQUENCIES}
    assert len(set(directives.values())) == 4
    assert "严禁输出任何 emoji" in directives["off"]
    assert "偶尔" in directives["low"]
    assert "2~3 轮" in directives["balanced"]
    assert "活泼常用" in directives["high"]

    bridge = PreferencesBridge(None, root=tmp_path)
    assert bridge.current()["chat_expression_frequency"] == "balanced"

    bad = json.loads(bridge.setValue("chat_expression_frequency", "always"))
    assert bad["ok"] is False

    for level in CHAT_EXPRESSION_FREQUENCIES:
        res = json.loads(bridge.setValue("chat_expression_frequency", level))
        assert res["ok"] is True
        assert res["preferences"]["chat_expression_frequency"] == level

    reloaded = PreferencesBridge(None, root=tmp_path)
    assert reloaded.current()["chat_expression_frequency"] == "high"

    # Verify runtime.open_agent injects the selected directive into chat system_prompt only
    captured = {}

    def fake_create_deep_agent(*, system_prompt, **kwargs):
        captured["system_prompt"] = system_prompt
        return object()

    class _StubModel:
        profile = {}

        def with_retry(self, **_kwargs):
            return self

    monkeypatch.setattr(runtime, "create_deep_agent", fake_create_deep_agent)
    with runtime.open_agent(
        "chat",
        session="s1",
        model=_StubModel(),
        context_window=32000,
        data_root=tmp_path,
        memory_enabled=False,
        chat_expression_frequency="off",
    ):
        pass
    assert "严禁输出任何 emoji" in captured["system_prompt"]

    with runtime.open_agent(
        "chat",
        session="s2",
        model=_StubModel(),
        context_window=32000,
        data_root=tmp_path,
        memory_enabled=False,
        chat_expression_frequency="high",
    ):
        pass
    assert "活泼常用" in captured["system_prompt"]

    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    chat_section = html.split('id="chat-settings"', 1)[1].split("</section>", 1)[0]
    assert 'id="chat-expression-frequency"' in chat_section
    for level in CHAT_EXPRESSION_FREQUENCIES:
        assert f'value="{level}"' in chat_section

