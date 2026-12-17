"""Douyin's recipient picker and the separate group chat composer."""

from hashlib import sha256
import json
from pathlib import Path
import time

from .dom_scripts import _FEED_JS


class ShareHistory:
    """Bounded checkpoints for the controller's serialized share operations."""

    def __init__(self, root: Path):
        self.path = root / "browser-profile" / "douyin-shares.json"

    @staticmethod
    def _account(storage):
        return sha256(str(storage or "default").encode()).hexdigest()

    def _rows(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def latest(self, account, video_id="", recipient="", mode=""):
        account_id = self._account(account)
        return next((row for row in reversed(self._rows())
                     if row["account"] == account_id and (not video_id or video_id == row["video_id"])
                     and (not recipient or recipient == row["recipient"]) and (not mode or mode == row["mode"])), None)

    def save(self, key, stage, *, anchor=None, cover=None, reason=None, reason_stage=None):
        video_id, recipient, account, mode = key
        target = dict(account=self._account(account), video_id=video_id, recipient=recipient, mode=mode)
        rows = self._rows()
        row = next((r for r in rows if target.items() <= r.items()), None)
        if row:
            rows.remove(row)
        else:
            row = dict(**target, anchor="", cover="")
        for field, value in (("anchor", anchor), ("cover", cover), ("reason", reason), ("reason_stage", reason_stage)):
            if value is not None:
                row[field] = value
        row.update(stage=stage, updated=int(time.time()))
        if reason_stage == "confirmed":
            row.pop("reason", None)
        rows.append(row)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(rows[-128:], ensure_ascii=False), encoding="utf-8")
        temp.replace(self.path)
        return rows[-1]


def share_script(video_id: str, recipient: str, stage: str) -> str:
    args = json.dumps([video_id, recipient, stage])
    return "(() => {" + _FEED_JS + "const [expected, name, stage] = " + args + r""";
      if (loginPanel() || [...document.querySelectorAll('.captcha_verify_container,.geetest_panel,iframe[title*="验证码"]')].some(visible))
        return {ok:true, login_required:true};
      if (!card || !videoId || videoId !== expected)
        return {ok:false, error:'视频已切换或未就绪，请重新核对当前视频。'};
      const clean = s => (s || '').replace(/[\u200b\ufeff]/g,'').trim();
      const notice = [...document.querySelectorAll('[role="alert"],[role="status"],[class*="toast" i]')]
        .filter(visible).map(el => clean(el.innerText)).find(t =>
          /^(分享成功|发送成功|分享失败|发送失败)/.test(t) || (t.startsWith('已分享给') && t.includes(name)));
      const inSlide = el => {
        const slide = el.closest('[data-e2e="feed-active-video"],[data-e2e="feed-video"]');
        return (!slide || slide === card) && !el.closest('[data-e2e="comment-item"],[data-e2e="comment-list"]');
      };
      // The picker can be rendered outside the slide. Its search field and
      // heading distinguish it from the global search bar and the video toolbar.
      const panels = [];
      for (const input of document.querySelectorAll('input[placeholder*="搜索"],input[aria-label*="搜索"],input[type="search"],input[role="searchbox"]')) {
        if (!visible(input) || !inSlide(input)) continue;
        for (let root=input.parentElement; root && root!==card && root!==document.body; root=root.parentElement) {
          if (root.querySelector('video') || root.querySelectorAll('input').length > 1) break;
          if (/分享给(?:朋友|好友|群聊)|转发给|选择分享对象/.test(root.innerText || '') ||
              /分享给|转发给/.test(root.getAttribute('aria-label') || '')) {
            panels.push({root, input});
            break;
          }
        }
      }
      // A compact picker can omit search. Only accept an explicitly identified share surface.
      if (!panels.length) {
        const compact = [...document.querySelectorAll('[role="dialog"],[role="menu"],[data-e2e*="share-panel"]')]
          .filter(el => visible(el) && inSlide(el) && !el.querySelector('video,input') &&
            /分享给(?:朋友|好友|群聊)|转发给|选择分享对象/.test(el.innerText || ''));
        for (const root of compact.filter(el => !compact.some(child => el!==child && el.contains(child))))
          panels.push({root, input:null});
      }
      if (panels.length > 1) return {ok:false, error:'出现多个分享面板，未选择收件人。'};
      if (!panels.length) {
        if (stage === 'send') return {ok:false,error:'分享面板已收起，未点击。'};
        if (stage === 'open' || stage === 'hover') {
          const button = controls.get('share');
          if (stage === 'hover' && button?.info.ref) {
            const r = button.el.getBoundingClientRect();
            return {ok:true, point:{x:Math.floor(r.left+r.width/2),y:Math.floor(r.top+r.height/2)}};
          }
          if (!button?.info.ref || !activate('share', button.el))
            return {ok:false, error:'分享入口被遮挡或不可用，未点击。用可视快照核对图标，只悬停打开分享面板再用 share。'};
        }
        return {ok:true, notice};
      }
      const {root, input} = panels[0];
      // Douyin uses plain divs, not HTML buttons. Walk up from the action
      // label only to the first row containing a name, never to the whole list.
      const rows = [];
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const label = clean(walker.currentNode.data);
        if (!/^(分享|发送|已分享|已发送|再次分享)$/.test(label)) continue;
        const node = walker.currentNode;
        let button = walker.currentNode.parentElement;
        if (!visible(button)) continue;
        for (let row=button.parentElement; row && row!==root; row=row.parentElement) {
          const full = clean(row.innerText);
          if (full === label) { button = row; continue; }
          if (!full.endsWith(label) || row.contains(input)) break;
          const user = clean(full.slice(0, -label.length));
          if (user && !user.includes('\n') && user.length <= 100) rows.push({user, button, label, node});
          break;
        }
      }
      const matches = rows.filter(r => r.user === name);
      const state = {ok:true, notice, names:rows.map(r => r.user).slice(0,30), query:input?.value, searchable:!!input,
                     count:matches.length, shared:matches.length===1 && !['分享','发送'].includes(matches[0].label)};
      if (stage === 'search' && input) {
        input.focus();
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, name);
        input.dispatchEvent(new Event('input', {bubbles:true}));
      }
      if (stage !== 'send') return state;
      if (matches.length !== 1 || state.shared)
        return {ok:false, error:'分享对象已变化、重名或已分享，未提交。'};
      // The outer layout wrapper may also contain only "分享". Aim at the
      // rendered characters so the actual inner control receives the press.
      const {button, node} = matches[0];
      button.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
      const range = document.createRange();
      range.selectNodeContents(node);
      const r = range.getBoundingClientRect();
      const x = Math.floor(r.left + r.width/2), y = Math.floor(r.top + r.height/2);
      const target = document.elementFromPoint(x,y);
      if (!r.width || !r.height || !target || !button.contains(target) ||
          target.closest(':disabled,[aria-disabled="true"],.disabled'))
        return {ok:false, error:'对应的分享按钮被遮挡或不可用，未提交。'};
      const poster = card.querySelector('video[poster]')?.poster || '';
      const cover = /^https?:/.test(poster) ? new URL(poster).pathname.split('/').pop().split('~')[0].slice(0,180) : '';
      return {...state, point:{x,y}, cover};
    })()"""


def group_script(recipient: str, text: str, stage: str, previous=()) -> str:
    args = json.dumps([recipient, text, stage, previous])
    return "(() => {const [name, text, stage, previous] = " + args + r""";
      if (location.origin !== 'https://www.douyin.com' || !/^\/chat\/?$/.test(location.pathname))
        return {ok:false, error:'聊天页尚未就绪。'};
      const clean = s => (s || '').replace(/[\u200b\ufeff]/g,'').trim();
      const label = s => clean(s).replace(/\u00ad/g,'').replace(/\s+/g,' ');
      const matches = el => label(el.textContent) === label(name);
      const headerMatches = el => matches(el) ||
        label(el.textContent).replace(/\s*[（(]\s*\d+\s*[）)]$/, '') === label(name);
      // The send control is an SVG. SVG elements have no offsetWidth/offsetHeight.
      const visible = (root, selector) => [...root.querySelectorAll(selector)].filter(el => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
      });
      const select = el => {
        el.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
        const r = el.getBoundingClientRect();
        const x = Math.floor((Math.max(r.left,0)+Math.min(r.right,innerWidth))/2);
        const y = Math.floor((Math.max(r.top,0)+Math.min(r.bottom,innerHeight))/2);
        if (!el.contains(document.elementFromPoint(x,y))) return {ok:true, pending:'入口被遮挡'};
        return {ok:true,selected:true,point:{x,y}};
      };
      const titles = visible(document, '.conversationConversationListwrapper .conversationConversationItemtitle').filter(matches);
      if (titles.length > 1) return {ok:false, error:'聊天列表中存在同名会话，未发送。'};
      const rooms = visible(document, '.componentsRightPanelwrapper').filter(room =>
        visible(room,'.RightPanelHeadertitle').some(headerMatches) &&
        visible(room,'.componentsRightPanelgroupTabPane.semi-tabs-pane-active').length === 1);
      if (rooms.length > 1) return {ok:false, error:'存在多个同名群聊窗口，未发送。'};
      if (rooms.length !== 1) {
        // Recent conversations open on mouseDown, not HTMLElement.click().
        if (stage === 'select' && titles.length === 1) return select(titles[0]);
        if (stage === 'search') {
          const fields = visible(document,'.searchSearchInputsearch_header input').filter(el=>!el.disabled);
          if (fields.length!==1) return {ok:true,pending:'聊天搜索框尚未就绪'};
          const input = fields[0];
          input.focus();
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,name);
          input.dispatchEvent(new Event('input',{bubbles:true}));
          return {ok:true,searched:true};
        }
        if (stage === 'results') {
          // Search also lists contacts. Only the group section may open a conversation.
          const sections = visible(document,'.searchSearchPanelsearch_result .SearchPanelgroupbox')
            .filter(box=>label(box.querySelector('.SearchPanelgrouptitle')?.textContent)==='群聊');
          const rows = sections.flatMap(box=>visible(box,'.SearchPanelitembox'))
            .filter(row=>visible(row,'.SearchPanelitemtitle').some(matches));
          if (rows.length>1) return {ok:false,error:'搜索到多个同名群聊，未发送。'};
          if (!rows.length) return {ok:true,pending:'群聊搜索没有完整同名结果'};
          const buttons = visible(rows[0],'.SearchPanelitemchat_btn').filter(el=>label(el.textContent)==='发消息');
          if (buttons.length===1) return select(buttons[0]);
          return {ok:true,pending:'群聊搜索结果没有唯一的发消息入口'};
        }
        if (stage === 'select' || stage === 'wait')
          return {ok:true,pending:titles.length ? '已选择会话，尚未核对到群标题' : '最近会话中未找到该群'};
        return {ok:false, error:'无法核对当前群名，已停止。'};
      }
      const room = rooms[0], lists = visible(room,'.componentsRightPanelgroupTabPane.semi-tabs-pane-active .messageMessageListlist');
      const boxes = visible(room,'[data-e2e="msg-input"],.messageMsgInputcontainer');
      const editors = visible(room, '.messageEditorinputArea[contenteditable=true]').filter(
        el => boxes.some(box => box.contains(el)));
      if (lists.length !== 1) return {ok:true, ready:false, pending:'已进入群聊，消息列表尚未就绪'};
      const messages = [...lists[0].querySelectorAll('[data-message-server-id]')].filter(
        msg => /^\d+$/.test(msg.dataset.messageServerId));
      if (getComputedStyle(lists[0]).flexDirection === 'column-reverse') messages.reverse();
      const own = msg => msg.querySelector('.messageMessageBoxisFromMe,.MessageBoxContentisFromMe,.MessageItemTextisFromMe');
      const bubble = msg => msg.querySelector('.MessageItemTextbubbleTextContent');
      const content = msg => clean(bubble(msg)?.innerText);
      if (['select','wait','search','results'].includes(stage)) {
        const list = lists[0], reverse = getComputedStyle(list).flexDirection === 'column-reverse';
        if ((reverse ? Math.abs(list.scrollTop) : list.scrollHeight-list.clientHeight-list.scrollTop) > 100) {
          list.scrollTop = reverse ? 0 : list.scrollHeight;
          return {ok:true,ready:false,pending:'正在定位群聊最新消息'};
        }
        if (text && editors.length !== 1) return {ok:true,ready:false,pending:'已进入群聊，输入框尚未就绪'};
        return {ok:true, ready:true, anchor:messages.at(-1)?.dataset.messageServerId || ''};
      }
      if (stage === 'read') {
        const rows = messages.slice(-20).map(msg => {
          const picture = msg.querySelector('.MessageItemImageImageBox img,img.MessageItemImageImage');
          const r = picture?.getBoundingClientRect();
          const rect = r && picture.complete && r.width > 12 && r.height > 12 && r.top >= 0 &&
            r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight &&
            picture.parentElement.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
            ? {x:r.x,y:r.y,width:r.width,height:r.height} : null;
          const video = msg.querySelector('[class*="MessageItemVideopost"]');
          return {id:msg.dataset.messageServerId, mine:!!own(msg),
            sender:clean(msg.querySelector('.MessageBoxMessageTitleavatarName')?.innerText).slice(0,50),
            text:(content(msg) || (picture ? '（图片）' : video ? '（视频）'+clean(video.innerText) : '')).slice(0,400),
            quote:clean(msg.querySelector('.MessageBoxRefContainerrefTextContainer')?.innerText).slice(0,160),rect};
        }).filter(row=>row.text);
        return {ok:true, rows};
      }
      if (stage === 'video') {
        const {anchor, videoId, cover: key = ''} = previous;
        const index = messages.findIndex(msg => msg.dataset.messageServerId === anchor);
        // Never treat old messages loaded asynchronously as a receipt.
        if (!anchor || index < 0) return {ok:true,confirmed:false};
        const imageKey = src => {
          try { return new URL(src).pathname.split('/').pop().split('~')[0]; }
          catch { return ''; }
        };
        const confirmed = messages.slice(index+1).filter(own).some(msg => {
          // A text bubble containing a video URL is not a native video card.
          const post = msg.querySelector('[class*="MessageItemVideopost"],[data-e2e="video-card"],[data-aweme-id],[data-video-id],[data-e2e-vid]');
          if (!post || bubble(msg)?.contains(post) || post.closest('.MessageBoxRefContainerrefTextContainer')) return false;
          const ids = [...msg.querySelectorAll('[data-video-id],[data-aweme-id],[data-e2e-vid],a[href]')].map(el =>
            el.dataset.videoId || el.dataset.awemeId || el.dataset.e2eVid ||
            el.href?.match(/(?:\/video\/|[?&]modal_id=)(\d+)/)?.[1]).filter(Boolean);
          if (ids.length) return ids.every(id => id === videoId);
          const cover = msg.querySelector('img.MessageItemVideopostImage,.MessageItemVideopostImage img');
          return !!cover && key.length >= 16 && imageKey(cover.currentSrc || cover.src) === key;
        });
        return {ok:true, confirmed};
      }
      const mine = messages.filter(own);
      const normalize = s => clean(s).replace(/\s+/g,' ');
      const matchesText = msg => {
        if (normalize(content(msg)) === normalize(text)) return true;
        // Chat sometimes replaces the URL with a labelled link.
        const link = text.match(/https:\/\/www\.douyin\.com\/video\/\d+$/)?.[0];
        if (!link || !bubble(msg)) return false;
        const copy = bubble(msg).cloneNode(true);
        const anchors = [...copy.querySelectorAll('a[href]')].filter(a=>a.href.split(/[?#]/)[0]===link);
        if (anchors.length!==1) return false;
        anchors[0].replaceWith(link);
        return normalize(copy.textContent)===normalize(text);
      };
      const ids = mine.filter(matchesText)
        .map(msg => msg.dataset.messageServerId);
      if (stage === 'existing') return {ok:true,exists:ids.length>0};
      if (stage === 'verify') {
        const index = messages.findIndex(m=>m.dataset.messageServerId===previous.anchor);
        const recent = previous.anchor ? messages.slice(index+1) : messages;
        const confirmed = (!previous.anchor || index>=0) && recent.some(m =>
          ids.includes(m.dataset.messageServerId) && !previous.ids.includes(m.dataset.messageServerId));
        return {ok:true,confirmed};
      }
      if (editors.length !== 1) return {ok:true, ready:false};
      const editor = editors[0];
      if (editor.querySelector('img,[contenteditable=false]') || (stage !== 'send' && clean(editor.innerText)))
        return {ok:false, error:'群聊输入框已有草稿，未覆盖。'};
      if (stage === 'write') {
        editor.focus();
        if (editor !== document.activeElement) return {ok:false, error:'群聊输入框未获得焦点。'};
        document.execCommand('insertText', false, text);
      }
      if (stage === 'send') {
        const buttons = visible(room, '.e2e-send-msg-btn').filter(el => boxes.some(box => box.contains(el)));
        const send = buttons[0];
        if (buttons.length !== 1 || send.matches(':disabled,[aria-disabled=true],.disabled') ||
            editor !== document.activeElement || clean(editor.innerText) !== text)
          return {ok:false, error:'群聊草稿或发送按钮已变化，未发文字。'};
        const r = send.getBoundingClientRect();
        if (!send.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)))
          return {ok:false, error:'群聊发送按钮被遮挡，未发文字。'};
        return {ok:true, ready:true, ids, anchor:messages.at(-1)?.dataset.messageServerId || '',
                point:{x:Math.floor(r.left+r.width/2), y:Math.floor(r.top+r.height/2)}};
      }
      return {ok:true, ready:true, ids};
    })()"""
