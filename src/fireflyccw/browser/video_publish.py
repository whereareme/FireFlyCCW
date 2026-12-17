"""Two-stage video publishing in the account's Douyin creator tab."""

import json

UPLOAD_URL = "https://creator.douyin.com/creator-micro/content/upload"
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}


def creator_script(stage, title, caption, token):
    args = json.dumps([stage, title, caption, token])
    return "(() => {const [stage,title,caption,token]=" + args + r""";
      if (location.origin !== 'https://creator.douyin.com')
        return {ok:false,error:'当前页面不是抖音创作者中心。'};
      const visible = el => el.offsetWidth && el.offsetHeight && getComputedStyle(el).visibility !== 'hidden';
      const find = sel => [...document.querySelectorAll(sel)].filter(visible);
      const clean = s => (s||'').replace(/[\u200b\ufeff]/g,'').trim();
      const notices = find('[role=alert],[role=status],[class*="toast" i],.semi-notification-notice,.semi-message')
        .map(el=>clean(el.innerText));
      const failure = notices.find(t=>/发布失败|上传失败|审核不通过|请先|未通过|格式不支持|请设置封面/.test(t));
      if (failure) return {ok:true, failure:failure.slice(0,100)};
      if (stage==='verify') {
        const confirmed = notices.some(t=>/^(作品|视频)?发布成功|^已提交审核/.test(t));
        return {ok:true,confirmed};
      }
      if (find('input[placeholder*="验证码"],[class*="login" i] iframe').length ||
          /扫码登录|登录后即可|手机号登录/.test(document.body.innerText.slice(0,500)))
        return {ok:true, login:true};
      if (!location.pathname.startsWith('/creator-micro/content/')) return {ok:true};
      if (stage==='upload') {
        const files = [...document.querySelectorAll('input[type=file]')].filter(
          el=>!el.disabled && !el.files.length && /video|mp4|mov|m4v/i.test(el.accept));
        return {ok:true,ready:files.length===1};
      }
      const titles = find('input[placeholder*="标题"],textarea[placeholder*="标题"]');
      const editors = find('[contenteditable=true].zone-container,[contenteditable=true][data-placeholder*="描述"],'+
        '[contenteditable=true][data-placeholder*="简介"],textarea[placeholder*="描述"],[contenteditable=true][role=textbox]');
      const buttons = find('button,[role=button]').filter(b=>clean(b.innerText).replace(/\s+/g,'')==='发布');
      if (titles.length!==1 || (caption && editors.length!==1) || buttons.length!==1) return {ok:true};
      const input=titles[0], editor=editors[0], button=buttons[0];
      const read = el=>clean(el?.value ?? el?.innerText);
      if (stage==='fill') {
        if ((read(input) && read(input)!==title) || (read(editor) && read(editor)!==caption))
          return {ok:false,error:'发布页已有其他文案，未覆盖，请接管核对。'};
        for (const [field,value] of [[input,title],[editor,caption]]) {
          if (!value || read(field)===value) continue;
          field.focus();
          if (field.isContentEditable) document.execCommand('insertText',false,value);
          else {
            Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field),'value').set.call(field,value);
            field.dispatchEvent(new Event('input',{bubbles:true}));
            field.dispatchEvent(new Event('change',{bubbles:true}));
          }
          field.blur();
        }
        input.dataset.fireflyDraft=token;
        const invalidate = event => {
          if (event.target.matches('input[type=file]') && [...event.target.files].some(f=>f.type.startsWith('video/')))
            delete input.dataset.fireflyDraft;
        };
        document.addEventListener('change',invalidate,true);
        return {ok:true,filled:true};
      }
      if (input.dataset.fireflyDraft!==token || read(input)!==title || read(editor)!==caption)
        return {ok:false,error:'作品页面、标题或描述已变化，未点击发布。'};
      const busy = find('[role=progressbar]').some(el=>Number(el.getAttribute('aria-valuenow'))<100) ||
        /上传中|转码中|视频处理中|正在上传/.test(document.body.innerText);
      const ready = !busy && !button.matches(':disabled,[aria-disabled=true]') &&
        getComputedStyle(button).cursor!=='not-allowed';
      if (stage!=='publish' || !ready) return {ok:true,ready};
      if (notices.some(t=>/^(作品|视频)?发布成功|^已提交审核/.test(t)))
        return {ok:false,error:'页面已有提交回执，未重复发布。'};
      button.scrollIntoView({block:'center',behavior:'instant'});
      const r=button.getBoundingClientRect(), x=Math.floor(r.left+r.width/2), y=Math.floor(r.top+r.height/2);
      if (!button.contains(document.elementFromPoint(x,y))) return {ok:false,error:'发布按钮被遮挡，未提交。'};
      return {ok:true,ready:true,point:{x,y}};
    })()"""
