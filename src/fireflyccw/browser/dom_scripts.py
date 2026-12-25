"""Minimal JavaScript helpers injected into QtWebEngine pages for AI browsing."""

from __future__ import annotations

import json
from itertools import count

from .video_search import SEARCH_JS

_ICON_JS = r"""
  const iconLabel = (el, text = '') => {
    const ids = el.getAttribute('aria-labelledby');
    const labelled = ids?.trim().split(/\s+/).slice(0, 4).map(id => document.getElementById(id)?.textContent).join(' ').trim();
    const name = labelled || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title');
    if (name) return name;
    if (text && !/^[\d.,万亿+]+$/.test(text)) return text;
    const icon = el.matches('svg') ? el : el.querySelector('svg, img, [data-icon]');
    const use = icon?.querySelector('use');
    const symbol = use?.getAttribute('href') || use?.getAttribute('xlink:href') || '';
    return icon?.getAttribute('aria-label') || icon?.getAttribute('alt') ||
           icon?.querySelector('title')?.textContent || el.getAttribute('data-icon') ||
           icon?.getAttribute('data-icon') || (symbol.startsWith('#') ? symbol.slice(1) : '') || text;
  };
"""

# Re-resolve both the active slide and its state in the same JS turn as a click.
# The feed keeps adjacent cards (and their buttons) mounted while scrolling.
_PLAYER_JS = r"""
  const douyin = location.hostname === 'www.douyin.com';
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && r.bottom > 0 && r.top < innerHeight &&
           r.right > 0 && r.left < innerWidth && s.visibility !== 'hidden' && Number(s.opacity) > 0;
  };
  const cards = douyin ? [...document.querySelectorAll('[data-e2e="feed-active-video"]')].filter(visible) : [];
  const modal = douyin && new URLSearchParams(location.search).get('modal_id');
  const detail = douyin && location.pathname.match(/^\/video\/(\d+)\/?$/)?.[1];
  const expectedId = /^\d+$/.test(modal) ? modal : detail;
  if (expectedId && !cards.length) {
    const candidates = [...document.querySelectorAll('[data-e2e="video-detail"],[role="dialog"],[data-e2e-vid]')]
      .filter(el => visible(el) && [...el.querySelectorAll('video')].some(visible) &&
        (!el.hasAttribute('data-e2e-vid') || el.getAttribute('data-e2e-vid') === expectedId));
    cards.push(...candidates.filter(el => !candidates.some(p => p !== el && p.contains(el))));
  }
  const candidate = cards.length === 1 ? cards[0] : null;
  const id = candidate?.getAttribute('data-e2e-vid') || expectedId;
  const card = expectedId && id !== expectedId ? null : candidate;
  const videoId = card && id ? id : '';
"""

_FEED_JS = _ICON_JS + _PLAYER_JS + r"""
  // The login portal can have a zero-sized root with fixed-position children.
  const loginPanel = () => douyin && [...document.querySelectorAll(
    ':is(#login-panel-new,[id^="login-full-panel"],#douyin_login_landing_flat_container),'+
    ':is(#login-panel-new,[id^="login-full-panel"],#douyin_login_landing_flat_container) *'
  )].some(visible);
  const detailInfo = detail && !modal && card?.matches('[data-e2e="video-detail"]')
    ? card.querySelector('[data-e2e="detail-video-info"]') : null;
  const controls = new Map();
  const keys = new Map([
    ['video-player-digg', ['like', '点赞']],
    ['feed-comment-icon', ['comments', '评论']],
    ['video-player-collect', ['collect', '收藏']],
    ['video-player-share', ['share', '分享菜单']],
    ['video-play-more', ['more', '更多菜单']],
    ['feed-follow-icon', ['follow', '关注']],
    ['video-switch-next-arrow', ['next', '下一条']],
    ['video-switch-prev-arrow', ['previous', '上一条']]
  ]);
  const states = new Map([['true', true], ['false', false]]);
  const selected = (el, action) => {
    const state = el.getAttribute('data-e2e-state');
    if (!state) return states.get(el.getAttribute('aria-pressed')) ?? null;
    if (action === 'like') {
      if (state === 'video-player-is-digged') return true;
      if (state === 'video-player-no-digged') return false;
    }
    if (action === 'collect') {
      if (state === 'video-player-is-collected') return true;
      if (state === 'video-player-no-collect') return false;
    }
    return null;
  };
  const controlNodes = new Set();
  const hit = el => {
    const r = el.getBoundingClientRect();
    const target = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return el.contains(target) ? target : null;
  };
  if (card && /^\d+$/.test(videoId)) {
    for (const el of card.querySelectorAll('[data-e2e],button,[role="button"],[aria-label],[title],[data-icon]')) {
      if (el.closest('[data-e2e="comment-list"],[data-e2e="comment-item"],[data-e2e="related-video"],[data-e2e="aweme-relate"]')) continue;
      let spec = keys.get(el.getAttribute('data-e2e'));
      if (!spec && !el.closest('[data-e2e="comment-list"],[data-e2e="comment-item"],[role="menu"],[role="listbox"]') &&
          /^(分享|分享视频|分享作品|转发|share|share video)$/i.test(iconLabel(el).trim())) {
        spec = keys.get('video-player-share');
      }
      if (!spec && el.matches('button,[role="button"]') &&
          !el.closest('[data-e2e="comment-list"],[data-e2e="comment-item"],[role="dialog"]')) {
        const label = iconLabel(el).trim();
        if (/^(?:点赞|取消点赞|已点赞|like|unlike)$/i.test(label)) spec = keys.get('video-player-digg');
        if (/^(?:收藏|取消收藏|已收藏)$/.test(label)) spec = keys.get('video-player-collect');
        if (/^(?:打开评论|评论|评论区|comments)$/i.test(label)) spec = keys.get('feed-comment-icon');
        if (/^(?:下一条|下一个视频|next video)$/i.test(label)) spec = keys.get('video-switch-next-arrow');
        if (/^(?:上一条|上一个视频|previous video)$/i.test(label)) spec = keys.get('video-switch-prev-arrow');
      }
      if (!spec || !visible(el)) continue;
      if ([...controlNodes].some(parent => parent.contains(el))) continue;
      controlNodes.add(el);
      const [action, label] = spec;
      // Never arbitrarily choose between two copies during a transition.
      if (controls.has(action)) { controls.set(action, null); continue; }
      const pressed = selected(el, action);
      const disabled = el.matches(':disabled,[aria-disabled="true"],.disabled') || !hit(el);
      const info = {label, disabled};
      if (action === 'like' || action === 'collect') info.selected = pressed;
      if (action !== 'like' && !disabled && !(action === 'collect' && pressed === null)) {
        info.ref = 'v' + videoId + '-' + action + (action === 'collect' && pressed ? '-remove' : '');
      }
      controls.set(action, {el, info});
    }
    // The standalone page has a hidden feed toolbar. Its actual share trigger
    // is below the title, inside a nested scroller, next to the share count.
    if (detailInfo) {
      const entries = [...detailInfo.querySelectorAll('[data-e2e="video-share-icon-container"]')]
        .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
      if (entries.length === 1) {
        const container = entries[0];
        const el = container.querySelector('[data-popupid],button,[role="button"]') || container;
        controlNodes.add(container);
        const disabled = !!el.closest(':disabled,[aria-disabled="true"],.disabled');
        const info = {label:'分享菜单', disabled, autoScroll:!hit(el)};
        if (!disabled) info.ref = 'v' + videoId + '-share';
        controls.set('share', {el, info, detail:true});
      } else if (entries.length > 1) controls.set('share', null);
    }
  }
  const heart = controls.get('like')?.el;
  const liked = controls.get('like')?.info.selected ?? null;
  const activate = (action, el) => {
    const target = hit(el);
    if (!target) return false;
    if (action === 'share' || action === 'more') {
      target.dispatchEvent(new MouseEvent('mouseover', {bubbles:true, view:window}));
      el.dispatchEvent(new MouseEvent('mouseenter', {view:window}));
    } else if (action === 'follow') {
      target.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true, view:window}));
    } else el.click();
    return true;
  };
"""


def build_video_like_js(video_id: str) -> str:
    return "(() => {" + _FEED_JS + "const expected = " + json.dumps(video_id) + r""";
      if (!card || !videoId || videoId !== expected)
        return {ok:false, error:'视频已切换或未就绪，未点赞。'};
      if (liked === true) return {ok:true, already:true};
      if (liked !== false || heart.matches(':disabled,[aria-disabled="true"],.disabled'))
        return {ok:false, error:'无法确认当前视频的点赞状态，未点击。'};
      if (!hit(heart))
        return {ok:false, error:'点赞按钮被遮挡，未点击。请检查是否需要登录或验证。'};
      const r = heart.getBoundingClientRect();
      return {ok:true, already:false, point:{x:Math.floor(r.left+r.width/2),y:Math.floor(r.top+r.height/2)}};
    })()"""


# The recommendation panel and standalone video page both have a comment list.
# Other mounted slides and the AI question panel can have identical Draft editors.
_COMMENTS_JS = r"""
  const detailId = detail && !modal && (!cards.length || videoId === detail) ? detail : null;
  const commentRoot = card || (detailId && document.querySelector('[data-e2e="video-detail"]'));
  const commentId = videoId || detailId;
  const inPanel = selector => commentRoot ? [...commentRoot.querySelectorAll(selector)].filter(el =>
    visible(el) && !el.closest('[data-e2e="comment-item"]')) : [];
  const lists = inPanel('[data-e2e="comment-list"]');
  const list = lists.length === 1 ? lists[0] : null;
  const login = inPanel('.comment-input-un-login-container').length > 0;
  const boxSelector = '.comment-input-container,.comment-input-inner-container,[data-e2e="comment-input"]';
  const boxes = inPanel(boxSelector);
  const editors = inPanel('[contenteditable="true"],textarea').filter(el =>
    boxes.some(box => box.contains(el)) ||
    (detailId && list?.parentElement.contains(el) && el.matches('.public-DraftEditor-content') &&
     !list.contains(el) && !el.closest('[role="dialog"]')));
  const editor = editors.length === 1 ? editors[0] : null;
  const box = editor?.closest('.comment-input-container,[data-e2e="comment-input"]') ||
              editor?.closest('.comment-input-inner-container') || (editor && list?.parentElement);
  const norm = text => String(text || '').replace(/[\u200b\ufeff]/g,'').trim();
  const draft = () => norm(editor?.value ?? editor?.innerText);
  const replying = box && ([...box.querySelectorAll(
    '.public-DraftEditorPlaceholder-inner,[id^="placeholder-"],.PPsJmqBy'
  )].some(el => /^回复\s*@|输入问题/.test(norm(el.innerText))) ||
    /回复|输入问题/.test(editor.placeholder || editor.getAttribute('aria-label') || '') ||
    [...(list?.querySelectorAll('.comment-item-stats-container') || [])].some(el => el.innerText.includes('回复中')));
  const canWrite = !!editor && !login && !replying && !!hit(editor) &&
                   !editor.matches(':disabled,[readonly],[aria-disabled="true"]');
  // A collapsed composer shows plain text until it mounts Draft.js. Its sibling
  // in the header is the AI tab, not an editor. Match only the comment prompt.
  const findPrompt = () => {
    if (login || replying || canWrite || editors.length > 1) return null;
    const roots = boxes.length ? boxes : (list?.parentElement ? [list.parentElement] : []);
    const matches = new Set();
    for (const root of roots) {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (!/^(?:留下你的精彩评论吧|留下你的评论吧|说点什么吧|写下你的评论)[…。.]*$/.test(norm(node.data))) continue;
        const el = node.parentElement;
        if (!visible(el) || el.closest('[data-e2e="comment-item"],[contenteditable="true"],[role="tab"]')) continue;
        const r = el.getBoundingClientRect();
        const target = document.elementFromPoint(r.left + Math.min(20, r.width / 2), r.top + r.height / 2);
        if (target && (el.contains(target) || (target.contains(el) && target.closest(boxSelector))))
          matches.add(target);
      }
    }
    return matches.size === 1 ? [...matches][0] : null;
  };
  const promptTarget = findPrompt();
  const commentRows = () => {
    const rows = [];
    for (const item of list?.querySelectorAll('[data-e2e="comment-item"]') || []) {
      if (item.parentElement.closest('[data-e2e="comment-item"]') || !visible(item)) continue;
      const info = item.querySelector('.comment-item-info-wrap');
      const link = info?.querySelector('a[href*="/user/"]');
      const author = norm(link?.innerText);
      const body = info?.nextElementSibling;
      const text = norm(body?.querySelector(':scope > span')?.innerText || body?.innerText ||
                        body?.querySelector('img')?.alt);
      if (!author || !text) continue;
      const mine = [...info.querySelectorAll('span')].some(el => norm(el.innerText) === '我' && !el.closest('a'));
      const id = info.querySelector('[data-e2e="video-comment-more"] [id^="tooltip_"]')?.id.match(/^tooltip_(\d+)$/)?.[1];
      const videoAuthor = link.origin===location.origin && /^\/user\/[\w-]+$/.test(link.pathname) &&
        [...commentRoot.querySelectorAll('a[data-e2e="video-avatar"]')].some(a =>
          a.origin===link.origin && a.pathname===link.pathname && !a.closest('[data-e2e="comment-item"]'));
      rows.push({author:author.slice(0,60), text:text.slice(0,500), mine, id, videoAuthor});
      if (rows.length >= 12) break;
    }
    return rows;
  };
"""


def build_video_comment_js(video_id: str, text: str, stage: str) -> str:
    params = json.dumps([video_id, text, stage])
    return "(() => {" + _FEED_JS + _COMMENTS_JS + "const [expected, text, stage] = " + params + r""";
      if (!commentRoot || !commentId || commentId !== expected)
        return {ok:false, error:'视频已切换或未就绪，已停止评论。'};
      if (stage === 'open') {
        if (list || boxes.length || login || promptTarget) return {ok:true};
        if (detailId) {
          const area = commentRoot.querySelector('.comment-input-container,.comment-input-un-login-container,[data-e2e="comment-list"]');
          if (area) area.scrollIntoView({block:'center', behavior:'instant'});
          return {ok:true};
        }
        const button = controls.get('comments');
        if (button?.info.ref && activate('comments', button.el)) return {ok:true};
        return {ok:false, error:'当前视频的评论入口不可用。'};
      }
      if (stage === 'expand') {
        if (canWrite) return {ok:true};
        if (!promptTarget) return {ok:false, error:'评论入口已变化，未点击。'};
        promptTarget.click();
        return {ok:true};
      }
      if (!canWrite)
        return {ok:false, error:'无法确认当前视频的独立评论框，请检查登录、回复状态或遮挡。'};
      if (commentRows().some(row => row.mine && row.text === text))
        return {ok:false, error:'评论区已有自己的同一条评论，不要重复发布。'};
      if (stage === 'write') {
        if (draft() && draft() !== text) return {ok:false, error:'评论框已有其他草稿，未覆盖。'};
        editor.focus();
        if (document.activeElement !== editor || !editor.isConnected)
          return {ok:false, error:'评论框未获得焦点，未输入。'};
        if (!draft()) {
          // Let Draft.js handle paste so its internal content matches the displayed text.
          const data = new DataTransfer();
          data.setData('text/plain', text);
          const paste = new ClipboardEvent('paste', {bubbles:true, cancelable:true, clipboardData:data});
          if (editor.dispatchEvent(paste) && !draft() && document.activeElement === editor)
            document.execCommand('insertText', false, text);
        }
        return {ok:true};
      }
      if (draft() !== text || document.activeElement !== editor)
        return {ok:false, error:'评论内容或焦点发生变化，未发送。'};
      if (stage === 'check') return {ok:true};
      const buttons = [...box.querySelectorAll(
        '[aria-label="发送"],[aria-label="发布评论"],[data-e2e="comment-publish"],.f5hSYimo.siaMKBB_,' +
        '.commentInput-right-ct span:not([aria-label]):has(> svg path[d^="M17.5 30C23.851"]),button,[role="button"]'
      )].filter(el => visible(el) && !el.closest('[data-e2e="comment-item"]') &&
        (!el.matches('button,[role="button"]') || /^(发送|发布|发布评论)$/.test(iconLabel(el, norm(el.innerText))) ||
         el.matches('[data-e2e="comment-publish"],.f5hSYimo.siaMKBB_')));
      const targets = buttons.filter(el => !buttons.some(other => other !== el && other.contains(el)));
      const send = targets[0];
      if (stage === 'send' && !targets.length && editor.matches('.public-DraftEditor-content')) {
        // Some shared Draft.js editors have only an Enter handler. Never also click.
        editor.dispatchEvent(new KeyboardEvent('keydown', {
          key:'Enter', code:'Enter', keyCode:13, which:13, bubbles:true, cancelable:true
        }));
        return {ok:true};
      }
      if (stage !== 'send' || targets.length !== 1 || !hit(send) ||
          send.matches(':disabled,[aria-disabled="true"],.disabled') || getComputedStyle(send).cursor === 'not-allowed')
        return {ok:false, error:'已填写评论，发送按钮不可用或不唯一，未提交。'};
      const r = send.getBoundingClientRect();
      return {ok:true, point:{x:Math.floor(r.left+r.width/2),y:Math.floor(r.top+r.height/2)}};
    })()"""


# Reserve disjoint numbers across tabs and navigations. A surviving element
# keeps its number when a banner, menu or lazy-loaded row shifts its position.
_REF_START = count(1, 150)
_REF_JS = r"""
  const refs = window[Symbol.for('firefly.browser.refs')] ??= new WeakMap();
  const identity = el => JSON.stringify([
    el.tagName, el.type, el.name, el.id, el.getAttribute('role'), el.getAttribute('href'), el.checked,
    el.getAttribute('aria-checked'), el.getAttribute('aria-pressed'),
    el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.getAttribute('title'),
    el.isContentEditable || el.matches('input,textarea,select') ? '' : el.textContent.trim().slice(0,160)
  ]);
  const disabled = el => el.matches(':disabled') || !!el.closest('[aria-disabled="true"],[inert]');
"""

_SCROLLER_JS = r"""
  const doc = document.scrollingElement || document.documentElement;
  const findScroller = () => {
    const dialogs = [...document.querySelectorAll('dialog[open],[role="dialog"],[aria-modal="true"]')];
    const dialog = dialogs.reverse().find(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
    // A viewport-sized inner pane plus body margins can leave the document
    // with only a few pixels of travel. Prefer the pane in that case.
    const pageScrolls = !dialog && doc.scrollHeight > doc.clientHeight + 4 &&
      getComputedStyle(doc).overflowY !== 'hidden' && document.body && getComputedStyle(document.body).overflowY !== 'hidden';
    if (pageScrolls && doc.scrollHeight >= doc.clientHeight*2) return doc;
    let best = doc, bestArea = pageScrolls ? innerWidth*innerHeight/2 : 0;
    const root = dialog || document;
    for (const el of [dialog,...root.querySelectorAll('main,article,section,div,ul,ol,[role="listbox"]')]) {
      if (!el || el.scrollHeight <= el.clientHeight + 4 || !el.clientHeight) continue;
      const st = getComputedStyle(el);
      if (!/auto|scroll|overlay/.test(st.overflowY) || st.visibility === 'hidden') continue;
      const r = el.getBoundingClientRect();
      const left = Math.max(0,r.left), top = Math.max(0,r.top);
      const width = Math.min(innerWidth,r.right)-left, height = Math.min(innerHeight,r.bottom)-top;
      if (width <= 0 || height <= 0 || width*height <= bestArea) continue;
      if (!el.contains(document.elementFromPoint(left+width/2,top+height/2))) continue;
      best = el;
      bestArea = width*height;
    }
    return best;
  };
"""

SNAPSHOT_JS_TEMPLATE = r"""
(() => {
  __FEED_JS__
  __COMMENTS_JS__
  __SEARCH_JS__
  __REF_JS__
  __SCROLLER_JS__
  const MAX_CHARS = __MAX_CHARS__;
  const MAX_ELEMENTS = __MAX_ELEMENTS__;
  const isVisible = (el) => {
    if (!el || el.nodeType !== 1) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width >= 2 && rect.height >= 2;
  };
  const clean = (value, limit) => {
    const s = String(value || '').replace(/\s+/g, ' ').trim();
    return s.length > limit ? s.slice(0, limit) + '…' : s;
  };

  // Clear previous transient refs to avoid stale matches.
  document.querySelectorAll('[data-ff-ref]').forEach((node) => {
    node.removeAttribute('data-ff-ref');
  });

  const selector = [
    'a[href]',
    'button',
    '[onclick]',
    '[tabindex="0"]:is([aria-label],[title],[data-icon])',
    'input:not([type="hidden"])',
    'textarea',
    'select',
    '[role="button"]',
    '[role="link"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="switch"]',
    '[role="textbox"]',
    '[role="searchbox"]',
    '[role="combobox"]',
    '[role="option"]',
    '[contenteditable="true"]',
    '[contenteditable="plaintext-only"]',
    '[contenteditable=""]'
  ].join(',');

  const candidates = [];
  const seen = new Set();
  const vh = window.innerHeight || 800;
  const vw = window.innerWidth || 1200;
  const scroller = card ? doc : findScroller();
  const bounds = scroller === doc ? {top:0,bottom:vh} : scroller.getBoundingClientRect();
  const visibleTop = Math.max(0,bounds.top), visibleBottom = Math.min(vh,bounds.bottom);

  const targets = [...document.querySelectorAll(selector)];
  // Include icon-only hover surfaces when the site's named share control disappeared.
  if (card && !controls.get('share')) {
    for (const icon of card.querySelectorAll('svg,[data-icon]')) {
      if (!icon.closest(selector) && !icon.closest('[data-e2e="comment-list"],[data-e2e="comment-item"]') &&
          ![...controlNodes].some(parent => parent.contains(icon)) && visible(icon)) targets.push(icon);
    }
  }
  for (const el of targets) {
    if (seen.has(el) || !isVisible(el)) continue;
    if (douyin) {
      if (el.closest(boxSelector) || editors.includes(el)) continue;
      const slide = el.closest('[data-e2e="feed-active-video"],[data-e2e="feed-video"]');
      if (slide && slide !== card) continue;
      if (slide && (controlNodes.has(el) || controlNodes.has(el.closest('[data-e2e]')))) continue;
    }
    seen.add(el);
    const rect = el.getBoundingClientRect();
    const inView = rect.bottom > 0 && rect.top < vh && rect.right > 0 && rect.left < vw &&
      (scroller === doc || !scroller.contains(el) || (rect.bottom > visibleTop && rect.top < visibleBottom));
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || '';
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    const text = el.innerText || el.textContent || '';
    const fieldLabel = el.labels?.[0]?.innerText;
    const label = clean(fieldLabel || iconLabel(el, tag === 'select' ? '' : text.trim()) ||
                        (tag === 'input' && inputType !== 'password' ? el.value : ''), 90);
    if (!label && tag === 'a' && !el.getAttribute('href')) continue;
    candidates.push({
      el,
      inView,
      center: inView ? [Math.round(rect.left+rect.width/2),Math.round(rect.top+rect.height/2)] : null,
      top: rect.top,
      tag,
      role,
      inputType,
      label,
      href: tag === 'a' ? clean(el.href || el.getAttribute('href') || '', 160) : '',
      value: (tag === 'input' || tag === 'textarea' || tag === 'select')
        ? (inputType === 'password' ? (el.value ? '******' : '') : clean(el.value || '', 80))
        : '',
      disabled: disabled(el),
      checked: (inputType === 'checkbox' || inputType === 'radio') ? Boolean(el.checked) :
               states.get(el.getAttribute('aria-pressed'))
    });
  }

  candidates.sort((a, b) => {
    if (a.inView !== b.inView) return a.inView ? -1 : 1;
    return a.top - b.top;
  });

  const elements = [];
  for (let i = 0; i < Math.min(candidates.length, MAX_ELEMENTS); i++) {
    const item = candidates[i];
    const key = identity(item.el), old = refs.get(item.el);
    const ref = old?.key === key ? old.ref : 'e' + (__REF_START__ + i);
    refs.set(item.el, {key,ref});
    item.el.setAttribute('data-ff-ref', ref);
    const entry = {
      ref,
      tag: item.tag,
      label: item.label,
      inView: item.inView
    };
    if (item.role) entry.role = item.role;
    if (item.center) entry.center = item.center;
    if (item.inputType) entry.type = item.inputType;
    if (item.href) entry.href = item.href;
    if (item.value) entry.value = item.value;
    if (item.disabled) entry.disabled = true;
    if (item.el.readOnly) entry.readOnly = true;
    if (item.el.isContentEditable) entry.editable = true;
    if (item.tag === 'select') entry.options = [...item.el.options]
      .filter(o => !o.matches(':disabled')).slice(0,15).map(o => clean(o.label,48));
    if (item.checked !== undefined) entry.checked = item.checked;
    elements.push(entry);
  }

  let bodyText = '';
  const atEnd = scroller.scrollTop > 0 && scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight-4;
  const root = scroller !== doc ? scroller : document.querySelector('main, article, [role="main"]') || document.body;
  if (root) {
    bodyText = String(root.innerText || '');
    // A long page otherwise returns the first MAX_CHARS again after every scroll.
    if (scroller.scrollTop > 0 && bodyText) {
      const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      const range = document.createRange();
      // A single wrapped text node can span hundreds of lines. Locate the
      // visible characters by their line bounds instead of copying its prefix.
      const offsetAt = (node, y) => {
        let lo = 0, hi = node.length;
        while (lo < hi) {
          const mid = Math.floor((lo+hi)/2);
          range.setStart(node,mid);
          range.setEnd(node,mid+1);
          if (range.getBoundingClientRect().bottom <= y) lo = mid+1;
          else hi = mid;
        }
        return lo;
      };
      let excerpt = '';
      while (walk.nextNode() && (atEnd || excerpt.length <= MAX_CHARS)) {
        const node = walk.currentNode;
        if (!node.data.trim() || node.parentElement.closest('script,style,noscript')) continue;
        range.selectNodeContents(node);
        const rect = range.getBoundingClientRect();
        if (rect.width && rect.bottom > visibleTop && rect.top < visibleBottom &&
            rect.right > 0 && rect.left < vw && getComputedStyle(node.parentElement).visibility !== 'hidden') {
          const start = rect.top < visibleTop ? offsetAt(node,visibleTop) : 0;
          const end = rect.bottom > visibleBottom ? offsetAt(node,visibleBottom) : node.length;
          excerpt += node.data.slice(start,end).trim() + '\n';
        }
      }
      if (excerpt) bodyText = excerpt;
    }
  }
  const lines = bodyText
    .split(/\r?\n/)
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .filter(Boolean);
  let text = lines.join('\n');
  let truncated = false;
  if (text.length > MAX_CHARS) {
    text = atEnd ? text.slice(-MAX_CHARS) : text.slice(0, MAX_CHARS);
    truncated = true;
  }

  let video, largest = 0;
  for (const v of (card || document).querySelectorAll('video')) {
    const r = v.getBoundingClientRect();
    const area = Math.max(0, Math.min(innerWidth, r.right) - Math.max(0, r.left)) *
                 Math.max(0, Math.min(innerHeight, r.bottom) - Math.max(0, r.top));
    if (area > largest) {
      largest = area;
      video = {seconds:v.currentTime, duration:Number.isFinite(v.duration) ? v.duration : null,
               paused:v.paused, ended:v.ended, width:v.videoWidth, height:v.videoHeight,
               readyState:v.readyState, error:v.error?.code || null};
    }
  }
  // Restrict automatic pauses to visible challenge controls or a blocking
  // verification page. An ordinary sign-in link or article is not a gate.
  const onScreen = el => {
    if (!isVisible(el)) return false;
    const r = el.getBoundingClientRect();
    return r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw;
  };
  const challenge = [...document.querySelectorAll(
    'input[autocomplete="one-time-code"],input[placeholder*="验证码"],input[name*="captcha" i],' +
    'iframe[src*="hcaptcha.com" i],iframe[src*="/recaptcha/" i],iframe[src*="challenges.cloudflare.com" i],' +
    'iframe[title*="验证码"],[role="dialog"],dialog[open],.geetest_panel,.captcha_verify_container'
  )].some(el => onScreen(el) && (el.matches('input,iframe,.geetest_panel,.captcha_verify_container')
    || /请完成.{0,8}验证|安全验证|拖动.{0,10}滑块|验证码登录|verify (that )?you are human/i.test(el.innerText)));
  const gate = /^(安全验证|访问验证|人机验证|请完成验证|身份验证|verify you are human|just a moment\.\.\.|attention required! \| cloudflare)(\s*[-|_].*)?$/i;
  const verification = challenge || loginPanel() ||
    gate.test(document.title.trim()) ||
    [...document.querySelectorAll('h1,h2')].some(el => onScreen(el) && gate.test(el.innerText.trim()));
  return {
    video, verification,
    search_results:searchResults.length ? searchResults : undefined,
    comments: commentRoot && commentId ? {
      video_id:commentId, open:!!list || !!boxes.length || login || !!promptTarget, login_required:login,
      can_write:canWrite || !!promptTarget, collapsed:!!promptTarget, has_draft:!!draft(), items:commentRows(),
      notice:[...document.querySelectorAll('[role="alert"],[role="status"],.semi-toast-content,.douyin-toast')]
        .filter(visible).map(el => norm(el.innerText)).find(t => /^(评论成功|评论发布成功|发布成功|评论失败|发送失败|操作过于频繁)/.test(t))?.slice(0,60)
    } : undefined,
    feed: card && !searchResults.length ? {
      video_id:videoId, liked,
      controls:Object.fromEntries([...controls].filter(([, c]) => c).map(([key, c]) => [key, c.info])),
      caption:clean(detailInfo?.querySelector('h1')?.innerText ||
                    card.querySelector('[data-e2e="video-desc"]')?.innerText || card.innerText, 360),
      author:clean([...(detailInfo ? card.querySelectorAll('[data-e2e="user-info"] a') :
                    card.querySelectorAll('a[href*="/user/"]'))].find(a => a.innerText?.trim())?.innerText, 60)
    } : undefined,
    url: location.href,
    title: document.title || '',
    scrollY: Math.round(scroller.scrollTop), scrollHeight: scroller.scrollHeight,
    scrollViewportHeight: scroller.clientHeight,
    viewportHeight: Math.round(vh), viewportWidth: Math.round(vw),
    elementCount: candidates.length,
    elements,
    text,
    truncated
  };
})();
"""


def build_snapshot_js(*, max_chars: int = 8000, max_elements: int = 80) -> str:
    safe_chars = max(500, min(int(max_chars), 24000))
    safe_elements = max(10, min(int(max_elements), 150))
    return (
        SNAPSHOT_JS_TEMPLATE
        .replace("__REF_JS__", _REF_JS)
        .replace("__REF_START__", str(next(_REF_START)))
        .replace("__SCROLLER_JS__", _SCROLLER_JS)
        .replace("__FEED_JS__", _FEED_JS)
        .replace("__COMMENTS_JS__", _COMMENTS_JS)
        .replace("__SEARCH_JS__", SEARCH_JS)
        .replace("__MAX_CHARS__", str(safe_chars))
        .replace("__MAX_ELEMENTS__", str(safe_elements))
    )


_TARGET_JS = _REF_JS + r"""
  if (location.hostname === 'creator.douyin.com')
    return {ok:false,error:'创作者中心请使用作品授权流程或由用户接管。'};
  const nodes = /^e\d+$/.test(ref) ? document.querySelectorAll('[data-ff-ref="'+ref+'"]') : [];
  const el = nodes.length === 1 ? nodes[0] : null;
  const valid = () => el && el.isConnected && refs.get(el)?.ref === ref && refs.get(el).key === identity(el);
  const stale = {ok:false,error:'元素编号已失效或内容已改变，请刷新快照并按名称重新定位。'};
  if (!valid()) return stale;
  if (disabled(el)) return {ok:false,error:'目标控件已禁用，未操作。'};
  const point = () => {
    if (getComputedStyle(el).visibility !== 'visible' || el.closest('[hidden]')) return null;
    for (let parent=el; parent; parent=parent.parentElement)
      if (Number(getComputedStyle(parent).opacity) === 0) return null;
    for (const rect of el.getClientRects()) {
      const left = Math.max(0,rect.left), right = Math.min(innerWidth,rect.right);
      const top = Math.max(0,rect.top), bottom = Math.min(innerHeight,rect.bottom);
      if (right <= left || bottom <= top) continue;
      const x = Math.floor((left+right)/2), y = Math.floor((top+bottom)/2);
      if (el.contains(document.elementFromPoint(x,y))) return {x,y};
    }
    return null;
  };
  let target = point();
  if (!target) {
    el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
    target = point();
  }
  if (!target) return {ok:false,error:'元素不可见或被遮挡，未操作。请检查弹窗并刷新快照。'};
  const tag = el.tagName.toLowerCase();
"""


def _target_script(ref: str) -> str:
    return "(() => {const ref = " + json.dumps(str(ref or "").strip()) + ";" + _TARGET_JS


def build_hover_ref_js(ref: str) -> str:
    return _target_script(ref) + "return {ok:true,point:target};})()"


def build_click_ref_js(ref: str) -> str:
    ref_json = json.dumps(str(ref or "").strip())
    if str(ref).strip().startswith("v"):
        return "(() => {" + _FEED_JS + "const ref = " + ref_json + r""";
          for (const [action, control] of controls) {
            if (!control || control.info.ref !== ref) continue;
            if (activate(action, control.el)) return {ok:true, ref, label:control.info.label};
          }
          return {ok:false, error:'视频已切换或图标不可用，请刷新当前视频快照。'};
        })()"""
    return _target_script(ref) + r"""
      if (location.hostname === 'www.douyin.com' && el.closest('[data-e2e="video-player-digg"]'))
        return {ok:false,error:'请通过 browser_video 的 like 操作传入当前 video_id，以免误取消点赞。'};
      const opts = {bubbles:true,cancelable:true,view:window,clientX:target.x,clientY:target.y};
      const down = el.dispatchEvent(new MouseEvent('mousedown',{...opts,buttons:1}));
      if (down && el.isConnected && el.focus) el.focus({preventScroll:true});
      if (el.isConnected) el.dispatchEvent(new MouseEvent('mouseup',opts));
      if (!valid() || disabled(el) || !point())
        return {ok:true,ref,tag,changed:true};
      if (typeof el.click === 'function') el.click();
      else el.dispatchEvent(new MouseEvent('click',opts));
      return {ok:true,ref,tag,href:tag === 'a' ? String(el.href || '') : ''};
    })()"""


def build_type_ref_js(ref: str, text: str, *, clear: bool = True, submit: bool = False) -> str:
    return _target_script(ref) + f"""
      const value = {json.dumps(str(text or ""))};
      const shouldClear = {json.dumps(bool(clear))};
      const shouldSubmit = {json.dumps(bool(submit))};
    """ + r"""
      if (el.readOnly) return {ok:false,error:'输入框只读，未填写。'};
      const field = tag === 'textarea' || (tag === 'input' &&
        !/^(button|submit|reset|image|checkbox|radio|file|hidden|range|color)$/.test(el.type));
      if (!field && tag !== 'select' && !el.isContentEditable)
        return {ok:false,error:'元素 '+ref+' ('+tag+') 不支持文本输入，请从最新快照选择输入框。'};
      el.focus({preventScroll:true});
      if (!valid() || disabled(el) || el.readOnly || document.activeElement !== el)
        return {ok:false,error:'输入框已变化或未获得焦点，未填写。'};
      let expected;
      if (tag === 'select') {
        const options = [...el.options].filter(o => !o.matches(':disabled'));
        let matches = options.filter(o => o.value === value);
        if (!matches.length) matches = options.filter(o => o.label.trim() === value.trim());
        if (matches.length !== 1) return {ok:false,error:'未找到唯一可用的下拉选项，未修改。'};
        el.selectedIndex = matches[0].index;
        expected = matches[0].value;
      } else if (field) {
        const proto = tag === 'textarea' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        expected = shouldClear ? value : el.value + value;
        if (el.maxLength >= 0 && expected.length > el.maxLength)
          return {ok:false,error:'文字超过输入框长度限制，未填写。'};
        Object.getOwnPropertyDescriptor(proto,'value').set.call(el,expected);
      } else {
        expected = shouldClear ? value : el.textContent + value;
        el.textContent = expected;
      }
      const form = el.form;
      let submitted = false;
      const mark = () => { submitted = true; };
      const opts = {key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true,cancelable:true};
      const key = type => el.dispatchEvent(new KeyboardEvent(type,opts));
      form?.addEventListener('submit',mark,true);
      try {
        // Some forms submit from input/change, before an Enter key is needed.
        el.dispatchEvent(new InputEvent('input',{bubbles:true,data:value,inputType:'insertText'}));
        if (!submitted && !el.isContentEditable && valid())
          el.dispatchEvent(new Event('change',{bubbles:true}));
        if (submitted) return {ok:true,ref,tag,submitted,enter:false};
        if (!valid() || disabled(el) || (el.isContentEditable ? el.textContent : el.value) !== expected)
          return {ok:false,error:'填写后控件内容已变化，未继续按回车。请检查最新快照。'};
        if (!shouldSubmit) return {ok:true,ref,tag,submitted:false};
        if (document.activeElement !== el || el.form !== form)
          return {ok:false,error:'已填写，焦点或表单已变化，未按回车。请检查页面结果。'};
        const fallback = key('keydown') && !submitted && valid() && key('keypress');
        if (!submitted && valid()) key('keyup');
        if (form && fallback && !submitted && valid() && el.form === form &&
            document.activeElement === el && el.value === expected && !disabled(el)) {
          HTMLFormElement.prototype.requestSubmit.call(form);
          if (!submitted) return {ok:false,error:'表单未通过页面校验，未提交。请检查必填项。'};
        }
      } finally {
        form?.removeEventListener('submit',mark,true);
      }
      return {ok:true,ref,tag,submitted,enter:true};
    })()"""


def build_scroll_js(direction: str = "down", amount: int = 600) -> str:
    norm_dir = str(direction or "down").strip().lower()
    if norm_dir not in {"down", "up", "top", "bottom"}:
        norm_dir = "down"
    safe_amount = max(100, min(int(amount), 4000))
    return "(() => {" + _SCROLLER_JS + f"""
      const dir = {json.dumps(norm_dir)};
      const amount = {safe_amount};
    """ + r"""
      const scroller = findScroller();
      const before = scroller.scrollTop;
      const maxScroll = Math.max(0,scroller.scrollHeight-scroller.clientHeight);
      const top = dir === 'top' ? 0 : dir === 'bottom' ? maxScroll : before + (dir === 'up' ? -amount : amount);
      scroller.scrollTo({top,behavior:'instant'});
      const after = scroller.scrollTop;
      if (scroller !== doc && (after <= 0 || after >= maxScroll-4))
        scroller.scrollIntoView({block:after <= 0 ? 'start' : 'end',inline:'nearest',behavior:'instant'});
      return {ok:true,direction:dir,before:Math.round(before),after:Math.round(after),
              maxScroll:Math.round(maxScroll),atBottom:after >= maxScroll-4};
    })()"""
