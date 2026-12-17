"""Minimal JavaScript helpers injected into QtWebEngine pages for AI browsing."""

from __future__ import annotations

import json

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
      const author = norm(info?.querySelector('a[href*="/user/"]')?.innerText);
      const text = norm(info?.nextElementSibling?.querySelector(':scope > span')?.innerText);
      if (!author || !text) continue;
      const mine = [...info.querySelectorAll('span')].some(el => norm(el.innerText) === '我' && !el.closest('a'));
      rows.push({author:author.slice(0,60), text:text.slice(0,500), mine});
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


SNAPSHOT_JS_TEMPLATE = r"""
(() => {
  __FEED_JS__
  __COMMENTS_JS__
  __SEARCH_JS__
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
    '[contenteditable="true"]',
    '[contenteditable=""]'
  ].join(',');

  const candidates = [];
  const seen = new Set();
  const vh = window.innerHeight || 800;
  const vw = window.innerWidth || 1200;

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
    const inView = rect.bottom >= 0 && rect.top <= vh && rect.right >= 0 && rect.left <= vw;
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || '';
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    const text = el.innerText || el.textContent || '';
    const label = clean(iconLabel(el, text.trim()) ||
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
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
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
    const ref = 'e' + (i + 1);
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
    if (item.checked !== undefined) entry.checked = item.checked;
    elements.push(entry);
  }

  let bodyText = '';
  const root = document.querySelector('main, article, [role="main"]') || document.body;
  if (root) {
    bodyText = String(root.innerText || root.textContent || '');
  }
  const lines = bodyText
    .split(/\r?\n/)
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .filter(Boolean);
  let text = lines.join('\n');
  let truncated = false;
  if (text.length > MAX_CHARS) {
    text = text.slice(0, MAX_CHARS);
    truncated = true;
  }

  let video, largest = 0;
  for (const v of (card || document).querySelectorAll('video')) {
    const r = v.getBoundingClientRect();
    const area = Math.max(0, Math.min(innerWidth, r.right) - Math.max(0, r.left)) *
                 Math.max(0, Math.min(innerHeight, r.bottom) - Math.max(0, r.top));
    if (area > largest) {
      largest = area;
      video = {seconds:v.currentTime, paused:v.paused, width:v.videoWidth, height:v.videoHeight,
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
      caption:clean(card.querySelector('[data-e2e="video-desc"]')?.innerText || card.innerText, 360),
      author:clean(card.querySelector('a[href*="/user/"]')?.innerText, 60)
    } : undefined,
    url: location.href,
    title: document.title || '',
    scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || 0),
    scrollHeight: Math.round(document.documentElement.scrollHeight || (document.body ? document.body.scrollHeight : 0)),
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
        .replace("__FEED_JS__", _FEED_JS)
        .replace("__COMMENTS_JS__", _COMMENTS_JS)
        .replace("__SEARCH_JS__", SEARCH_JS)
        .replace("__MAX_CHARS__", str(safe_chars))
        .replace("__MAX_ELEMENTS__", str(safe_elements))
    )


def build_hover_ref_js(ref: str) -> str:
    return "(() => {const ref = " + json.dumps(ref) + r""";
      const nodes = /^e\d+$/.test(ref) ? document.querySelectorAll('[data-ff-ref="'+ref+'"]') : [];
      if (nodes.length !== 1) return {ok:false,error:'请用最近快照中的唯一元素编号悬停。'};
      const el = nodes[0];
      el.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
      const r = el.getBoundingClientRect();
      const x = Math.floor(r.left+r.width/2), y = Math.floor(r.top+r.height/2);
      if (!r.width || !r.height || !el.contains(document.elementFromPoint(x,y)))
        return {ok:false,error:'元素已移走或被遮挡，请刷新快照。'};
      return {ok:true,point:{x,y}};
    })()"""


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
    return f"""
(() => {{
  const ref = {ref_json};
  const el = document.querySelector('[data-ff-ref="' + ref.replace(/"/g, '') + '"]');
  if (!el) {{
    return {{ ok: false, error: '未找到元素编号 ' + ref + '，请先调用 browser_snapshot 刷新页面元素。' }};
  }}
  if (location.hostname === 'www.douyin.com' && el.closest('[data-e2e="video-player-digg"]')) {{
    return {{ ok: false, error: '请通过 browser_video 的 like 操作传入当前 video_id，以免误取消点赞。' }};
  }}
  try {{
    el.scrollIntoView({{ behavior: 'instant', block: 'center', inline: 'center' }});
  }} catch (_e) {{}}
  try {{
    el.focus({{ preventScroll: true }});
  }} catch (_e) {{}}
  const rect = el.getBoundingClientRect();
  const cx = rect.left + rect.width / 2;
  const cy = rect.top + rect.height / 2;
  const mouseOpts = {{ bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy }};
  el.dispatchEvent(new MouseEvent('mousedown', mouseOpts));
  el.dispatchEvent(new MouseEvent('mouseup', mouseOpts));
  el.click();
  const label = String(
    el.getAttribute('aria-label') || el.innerText || el.textContent || el.getAttribute('placeholder') || ''
  ).replace(/\\s+/g, ' ').trim().slice(0, 80);
  return {{
    ok: true,
    ref,
    tag: el.tagName.toLowerCase(),
    label,
    href: el.tagName.toLowerCase() === 'a' ? String(el.href || '') : ''
  }};
}})();
"""


def build_type_ref_js(ref: str, text: str, *, clear: bool = True, submit: bool = False) -> str:
    ref_json = json.dumps(str(ref or "").strip())
    text_json = json.dumps(str(text or ""))
    clear_json = "true" if clear else "false"
    submit_json = "true" if submit else "false"
    return f"""
(() => {{
  const ref = {ref_json};
  const value = {text_json};
  const shouldClear = {clear_json};
  const shouldSubmit = {submit_json};
  const el = document.querySelector('[data-ff-ref="' + ref.replace(/"/g, '') + '"]');
  if (!el) {{
    return {{ ok: false, error: '未找到元素编号 ' + ref + '，请先调用 browser_snapshot 刷新页面元素。' }};
  }}
  try {{
    el.scrollIntoView({{ behavior: 'instant', block: 'center', inline: 'center' }});
  }} catch (_e) {{}}
  el.focus();
  const tag = el.tagName.toLowerCase();
  if (tag === 'input' || tag === 'textarea') {{
    const proto = tag === 'textarea' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
    const nextVal = shouldClear ? value : (String(el.value || '') + value);
    if (descriptor && descriptor.set) {{
      descriptor.set.call(el, nextVal);
    }} else {{
      el.value = nextVal;
    }}
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
  }} else if (tag === 'select') {{
    el.value = value;
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
  }} else if (el.isContentEditable) {{
    if (shouldClear) {{
      el.textContent = value;
    }} else {{
      el.textContent = String(el.textContent || '') + value;
    }}
    el.dispatchEvent(new InputEvent('input', {{ bubbles: true, data: value, inputType: 'insertText' }}));
  }} else {{
    return {{ ok: false, error: '元素 ' + ref + ' (' + tag + ') 不支持文本输入。' }};
  }}
  if (shouldSubmit) {{
    const keyOpts = {{ key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }};
    el.dispatchEvent(new KeyboardEvent('keydown', keyOpts));
    el.dispatchEvent(new KeyboardEvent('keypress', keyOpts));
    el.dispatchEvent(new KeyboardEvent('keyup', keyOpts));
    if (el.form) {{
      if (typeof el.form.requestSubmit === 'function') {{
        try {{ el.form.requestSubmit(); }} catch (_e) {{ el.form.submit(); }}
      }} else {{
        try {{ el.form.submit(); }} catch (_e) {{}}
      }}
    }}
  }}
  return {{
    ok: true,
    ref,
    tag,
    submitted: shouldSubmit
  }};
}})();
"""


def build_scroll_js(direction: str = "down", amount: int = 600) -> str:
    norm_dir = str(direction or "down").strip().lower()
    if norm_dir not in {"down", "up", "top", "bottom"}:
        norm_dir = "down"
    safe_amount = max(100, min(int(amount), 4000))
    return f"""
(() => {{
  const dir = {json.dumps(norm_dir)};
  const amount = {safe_amount};
  const findScroller = () => {{
    const doc = document.scrollingElement || document.documentElement || document.body;
    if (doc && doc.scrollHeight > doc.clientHeight + 20) return doc;
    let best = doc;
    let bestArea = 0;
    for (const el of document.querySelectorAll('main, article, section, div')) {{
      const st = window.getComputedStyle(el);
      if (!st || !/auto|scroll|overlay/.test(st.overflowY)) continue;
      if (el.scrollHeight <= el.clientHeight + 20) continue;
      const area = el.clientWidth * el.clientHeight;
      if (area > bestArea) {{
        bestArea = area;
        best = el;
      }}
    }}
    return best;
  }};
  const scroller = findScroller();
  const before = scroller ? scroller.scrollTop : window.scrollY;
  if (scroller === document.scrollingElement || scroller === document.documentElement || scroller === document.body) {{
    if (dir === 'top') window.scrollTo(0, 0);
    else if (dir === 'bottom') window.scrollTo(0, document.documentElement.scrollHeight);
    else if (dir === 'up') window.scrollBy(0, -amount);
    else window.scrollBy(0, amount);
  }} else if (scroller) {{
    if (dir === 'top') scroller.scrollTop = 0;
    else if (dir === 'bottom') scroller.scrollTop = scroller.scrollHeight;
    else if (dir === 'up') scroller.scrollTop = Math.max(0, scroller.scrollTop - amount);
    else scroller.scrollTop = scroller.scrollTop + amount;
  }}
  const after = scroller ? scroller.scrollTop : window.scrollY;
  const maxScroll = scroller ? Math.max(0, scroller.scrollHeight - scroller.clientHeight) : 0;
  return {{
    ok: true,
    direction: dir,
    before: Math.round(before),
    after: Math.round(after),
    maxScroll: Math.round(maxScroll),
    atBottom: after >= maxScroll - 4
  }};
}})();
"""
