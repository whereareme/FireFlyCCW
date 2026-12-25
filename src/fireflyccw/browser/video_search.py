"""Search the running Douyin web app and open its rendered video cards in place."""

from __future__ import annotations

import json


def build_search_js(query: str) -> str:
    return "(() => { const query = " + json.dumps(query.strip()) + r""";
      if (!query || location.hostname !== 'www.douyin.com')
        return {ok:false, error:'请在抖音页面输入搜索关键词。'};
      const shown = selector => [...document.querySelectorAll(selector)].filter(el => {
        const r=el.getBoundingClientRect();
        return r.width && r.height && !el.disabled && getComputedStyle(el).visibility !== 'hidden' &&
          el.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2));
      });
      const fields = shown('input[data-e2e="searchbar-input"]');
      const buttons = shown('[data-e2e="searchbar-button"]');
      if (fields.length !== 1 || buttons.length !== 1)
        return {ok:false, error:'未找到唯一的抖音站内搜索框和按钮，请检查页面是否就绪。'};
      const input = fields[0];
      input.focus();
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, query);
      input.dispatchEvent(new Event('input', {bubbles:true}));
      if (input.value !== query || !buttons[0].isConnected)
        return {ok:false, error:'搜索框已变化，请刷新页面快照。'};
      buttons[0].click();
      return {ok:true, query};
    })()"""


# Search cards are often plain divs. Match a video by its duration, title and
# creator, never by the current position in a virtualized, reordering list.
SEARCH_JS = r"""
  const searchHits = new Map();
  // On desktop the search grid and the fullscreen player can both stay mounted.
  // The app appends /search/<query> to the current route, including
  // /jingxuan and /video/<id>. The card may be below the first viewport.
  if (douyin && /\/search\/[^/]+\/?$/.test(location.pathname) &&
      !new URLSearchParams(location.search).get('modal_id') &&
      !(card && card.contains(document.elementFromPoint(innerWidth/2,innerHeight/2)))) {
    const duration = /^(?:\d{1,2}:)?\d{1,2}:[0-5]\d$/;
    const root = document.querySelector('#search-content-area,[data-e2e="search-content-area"],.search-content-area') || document.body;
    const cardSelector = '[data-e2e="search-result-card"],.search-result-card,[id^="search-result-card"]';
    const seen = new Set();
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode() && searchHits.size < 24) {
      const time = walker.currentNode.data.trim();
      if (!duration.test(time)) continue;
      const stamp = walker.currentNode.parentElement;
      if (stamp.closest('[data-e2e="feed-active-video"],[data-e2e="comment-item"]')) continue;
      let item = stamp.closest(cardSelector);
      if (!item) {
        // Some builds only label the outer waterfall, not individual cards.
        for (let p=stamp.parentElement; p && p!==root; p=p.parentElement) {
          if (p.querySelector('img,video') && p.innerText?.includes('@')) { item=p; break; }
        }
      }
      if (!item || seen.has(item) || !item.offsetWidth || !item.offsetHeight ||
          getComputedStyle(item).visibility === 'hidden' || Number(getComputedStyle(item).opacity) === 0) continue;
      seen.add(item);
      const lines = item.innerText.split(/\n+/).map(t=>t.trim()).filter(Boolean);
      const start = lines.indexOf(time);
      if (start < 0 || lines.filter(t=>duration.test(t)).length !== 1) continue;
      const body = lines.slice(start+1);
      if (/^[\d.,万亿+]+$/.test(body[0])) body.shift();
      const authorIndex = body.findLastIndex(t=>t.startsWith('@'));
      const author = authorIndex < 0 ? '' : body[authorIndex].split('·')[0].trim();
      const title = (authorIndex < 0 ? body : body.slice(0,authorIndex)).join(' ');
      if (!title) continue;
      const cover = [...item.querySelectorAll('img,video')].find(el => {
        const r = el.getBoundingClientRect();
        return r.width > 80 && r.height > 60;
      }) || item;
      const link = item.closest('a[href*="/video/"]') || item.querySelector('a[href*="/video/"]');
      const id = item.getAttribute('data-e2e-vid') || item.getAttribute('data-video-id') ||
        link?.href?.match(/\/video\/(\d+)/)?.[1];
      let hash = 2166136261;
      for (const c of [location.pathname,time,title,author].join('\n'))
        hash = Math.imul(hash ^ c.codePointAt(0), 16777619);
      const ref = 's' + (/^\d+$/.test(id) ? id : (hash >>> 0).toString(36));
      const info = {ref, title:title.slice(0,180), author:author.slice(0,60), duration:time};
      if (/^\d+$/.test(id)) info.video_id = id;
      searchHits.set(ref, searchHits.has(ref) ? null : {item, cover, info});
    }
  }
  const searchResults = [...searchHits.values()].filter(Boolean).map(hit => hit.info);
"""


def build_open_result_js(ref: str) -> str:
    from .dom_scripts import _FEED_JS

    return "(() => {" + _FEED_JS + SEARCH_JS + "const ref = " + json.dumps(ref.strip()) + r""";
      const entry = searchHits.get(ref);
      if (!entry) return {ok:false, error:searchResults.length
        ? '此 ref 无效，未打开。只可复制以下当前卡片的 ref，不猜序号：'+JSON.stringify(searchResults.slice(0,8))
        : '当前页没有可播放的卡片编号。不要猜序号或重复 open_result。'};
      const {item, cover} = entry;
      cover.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
      const r = cover.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      const target = document.elementFromPoint(x, y);
      if (!target || !item.contains(target) || target.closest('a[href*="/user/"],button,[role="button"][aria-label="点赞"]'))
        return {ok:false, error:'搜索结果封面被遮挡，未打开视频。'};
      target.dispatchEvent(new MouseEvent('click', {
        view:window,bubbles:true,cancelable:true,clientX:x,clientY:y,button:0,detail:1
      }));
      return {ok:true, ...entry.info};
    })()"""
