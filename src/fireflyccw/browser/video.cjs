const { app, BrowserWindow, Menu, session } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const net = require('node:net')
const readline = require('node:readline')

const [port, profile] = process.argv.slice(-2)
const token = process.env.FF_VIDEO_TOKEN
delete process.env.FF_VIDEO_TOKEN
fs.mkdirSync(profile, {recursive:true})
app.setPath('userData', profile)
app.setPath('sessionData', profile)
app.commandLine.appendSwitch('disk-cache-size', String(32 * 1024 * 1024))
app.commandLine.appendSwitch('media-cache-size', String(16 * 1024 * 1024))
app.commandLine.appendSwitch('disable-background-networking')
app.commandLine.appendSwitch('disable-component-update')
app.commandLine.appendSwitch('disable-breakpad')
app.commandLine.appendSwitch('lang', 'zh-CN')
if (!app.requestSingleInstanceLock()) app.exit()
app.on('window-all-closed', () => {}) // Qt owns the lifetime of this renderer pool.

app.whenReady().then(() => {
  Menu.setApplicationMenu(null)
  const pages = new Map()
  const channel = net.connect(Number(port), '127.0.0.1')
  const send = msg => channel.write(JSON.stringify(msg) + '\n')
  channel.on('connect', () => send({token}))
  channel.on('error', () => app.exit())
  channel.on('close', () => app.quit())
  const configured = new Set()
  const sessionPaths = new Map()
  const CODE_CACHE_MAX_BYTES = 192 * 1024 * 1024
  function isCodeCacheBloated(dir) {
    if (!dir) return false
    const root = path.join(dir, 'Code Cache')
    if (!fs.existsSync(root)) return false
    let total = 0, files = 0
    const stack = [root]
    while (stack.length) {
      const current = stack.pop()
      let entries
      try { entries = fs.readdirSync(current, {withFileTypes:true}) } catch { continue }
      for (const entry of entries) {
        const full = path.join(current, entry.name)
        if (entry.isDirectory()) {
          stack.push(full)
        } else if (entry.isFile()) {
          files++
          try { total += fs.statSync(full).size } catch {}
          if (total > CODE_CACHE_MAX_BYTES || files > 1800) return true
        }
      }
    }
    return false
  }
  let downloadFolder = ''
  const downloading = new Set()
  function download(event, item, contents) {
    const source = [...pages.values()].find(page => page.win.webContents === contents)
    if (!source?.automated || !downloadFolder) return event.preventDefault()
    try {
      if (fs.realpathSync.native(downloadFolder).toLowerCase() !== path.resolve(downloadFolder).toLowerCase())
        return event.preventDefault()
      const name = path.basename(item.getFilename()).replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').replace(/[. ]+$/, '')
      if (!name || /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(name)) return event.preventDefault()
      const parts = path.parse(name)
      let target = path.join(downloadFolder, name)
      for (let i = 1; fs.existsSync(target) || downloading.has(target.toLowerCase()); i++)
        target = path.join(downloadFolder, parts.name + ' (' + i + ')' + parts.ext)
      item.setSavePath(target)
      downloading.add(target.toLowerCase())
      item.once('done', () => downloading.delete(target.toLowerCase()))
    } catch {
      event.preventDefault()
    }
  }

  function create(tab, {storage, automated}) {
    const profile = storage ? session.fromPath(storage) : session.defaultSession
    if (!configured.has(profile)) {
      profile.setPermissionRequestHandler((_wc, _permission, done) => done(false))
      profile.on('will-download', download)
      configured.add(profile)
      sessionPaths.set(profile, storage || app.getPath('userData'))
    }
    // Keep Chromium painting offscreen. Qt embeds the live page only on
    // explicit reveal, without reloading it or losing the current form.
    const win = new BrowserWindow({
      width:1024, height:640, frame:false, show:false, skipTaskbar:true, resizable:false,
      hasShadow:false, thickFrame:false, roundedCorners:false, fullscreenable:false,
      webPreferences:{ session:profile, sandbox:true, contextIsolation:true, nodeIntegration:false,
                       backgroundThrottling:!automated }
    })
    const web = win.webContents
    // Douyin serves the chat shell indefinitely to embedded Electron user agents.
    // Present the bundled Chromium as a regular Chrome browser instead of exposing
    // the Electron token in navigator.userAgent.
    web.setUserAgent(
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 ' +
      '(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36'
    )
    if (automated) web.setAudioMuted(true)
    pages.set(tab, {win, mounted:false, automated})
    const history = web.navigationHistory
    let media = false, playing = false
    const report = () => {
      if (!web.isDestroyed()) send({tab, state:{
        url:web.getURL(), title:web.getTitle().slice(0,160),
        back:history.canGoBack(), forward:history.canGoForward(), media, playing
      }})
    }
    web.on('will-prevent-unload', event => event.preventDefault())
    web.setWindowOpenHandler(({url}) => {
      if (/^https?:\/\//i.test(url)) {
        if (storage) web.loadURL(url).catch(() => {})
        else send({tab, popup:url})
      }
      return {action:'deny'}
    })
    for (const event of ['will-navigate','will-redirect']) {
      web.on(event, (e, url) => { if (!/^https?:\/\//i.test(url)) e.preventDefault() })
    }
    web.on('media-started-playing', () => { media = playing = true; report() })
    web.on('media-paused', () => { playing = false; report() })
    web.on('did-navigate', () => { media = playing = false; report() })
    for (const event of ['page-title-updated','did-navigate-in-page']) web.on(event, report)
    web.on('did-start-navigation', (_e,_url,inPage,main) => {
      if (main && !inPage) send({tab,started:true})
    })
    web.on('did-finish-load', () => { report(); send({tab,finished:true}) })
    web.on('did-fail-load', (_e,code,description,_url,main) => {
      if (main && code !== -3) send({tab,finished:false,error:description})
    })
    // Chromium focuses the DOM element, but the embedding Qt window owns OS focus.
    web.on('before-mouse-event', (_event, mouse) => {
      if (mouse.type === 'mouseDown') send({tab, focus:true})
    })
    web.on('before-input-event', (e, input) => {
      if (input.type !== 'keyDown') return
      const key = input.key.toLowerCase()
      if (input.control && ['t','w','l'].includes(key)) {
        e.preventDefault()
        send({tab, shortcut:key})
      } else if (key === 'f5' || (input.control && key === 'r')) {
        e.preventDefault()
        web.reload()
      }
    })
    win.on('closed', () => pages.delete(tab))
  }

  readline.createInterface({input:channel}).on('line', async line => {
    const {tab, action, value, id} = JSON.parse(line)
    try {
      if (action === 'downloadFolder') {
        downloadFolder = value || ''
        return
      }
      if (action === 'create') return create(tab, value)
      if (action === 'shutdown') {
        await Promise.allSettled([...configured].map(async profile => {
          const storageDir = sessionPaths.get(profile)
          if (isCodeCacheBloated(storageDir)) {
            try { await profile.clearCodeCaches({}) } catch {}
          }
          profile.flushStorageData()
          return profile.cookies.flushStore()
        }))
        app.quit()
        return
      }
      if (action === 'clear') {
        await session.defaultSession.clearCache()
        await session.defaultSession.clearStorageData()
        return
      }
      const page = pages.get(tab)
      if (!page) return
      const web = page.win.webContents
      switch (action) {
        case 'mount':
          if (!page.mounted) {
            const hwnd = Number(page.win.getNativeWindowHandle().readBigUInt64LE())
            page.mounted = true
            send({tab, hwnd})
          }
          return
        case 'attached':
          web.setAudioMuted(false)
          return page.win.showInactive()
        case 'background': return web.setAudioMuted(true)
        case 'play': case 'pause':
          await web.executeJavaScript(`(() => {
            const visible = v => {
              const r = v.getBoundingClientRect()
              return Math.max(0,Math.min(innerWidth,r.right)-Math.max(0,r.left)) *
                     Math.max(0,Math.min(innerHeight,r.bottom)-Math.max(0,r.top))
            }
            const v = [...document.querySelectorAll('video')].sort((a,b) => visible(b)-visible(a))[0]
            if (v && visible(v)) return v.${action}()
          })()`, true)
          break
        case 'open':
          if (/^https?:\/\//i.test(value)) await web.loadURL(value)
          break
        case 'back': return web.navigationHistory.goBack()
        case 'forward': return web.navigationHistory.goForward()
        case 'reload': return web.reload()
        case 'stop': web.stop(); send({tab,finished:false}); break
        case 'close': return page.win.destroy()
        case 'script':
          send({tab,id,result:await web.executeJavaScript(value,true)})
          break
        case 'creatorFile': {
          // Resolve the input in this tab only. Never expose the local path to page scripts.
          const url = new URL(web.getURL())
          if (url.origin !== 'https://creator.douyin.com' || !url.pathname.startsWith('/creator-micro/content/'))
            throw new Error('创作者页面已变化')
          const debug = web.debugger
          debug.attach()
          try {
            const {result} = await debug.sendCommand('Runtime.evaluate', {expression:
              "(() => {const inputs=[...document.querySelectorAll('input[type=file]')].filter(e=>" +
              "!e.disabled && !e.files.length && /video|mp4|mov|m4v/i.test(e.accept));" +
              "return inputs.length===1 ? inputs[0] : null})()"})
            if (!result.objectId || web.getURL() !== url.href) throw new Error('未找到唯一的视频上传入口')
            await debug.sendCommand('DOM.setFileInputFiles', {objectId:result.objectId,files:[value]})
            send({tab,id,result:true})
          } finally {
            if (debug.isAttached()) debug.detach()
          }
          break
        }
        case 'hoverTarget':
        case 'clickTarget': {
          // Resolve against the current DOM immediately before a single native click.
          const result = await web.executeJavaScript(value,true)
          if (result.ok && result.point) {
            const {x,y} = result.point
            if (action === 'hoverTarget') {
              web.sendInputEvent({type:'mouseMove',x,y})
            } else {
              const mouse = {x,y,button:'left',clickCount:1}
              web.sendInputEvent({...mouse,type:'mouseDown'})
              web.sendInputEvent({...mouse,type:'mouseUp'})
            }
          }
          send({tab,id,result})
          break
        }
        case 'capture':
          {
            let image = await web.capturePage(value?.rect || undefined, {stayHidden:true})
            if (value?.preview && image.getSize().width > 640) {
              image = image.resize({width:640, quality:'good'})
            }
            const data = value?.fmt === 'JPEG' ? image.toJPEG(value.quality) : image.toPNG()
            send({tab,id,result:data.toString('base64')})
          }
          break
        case 'text':
          await web.insertText(value)
          send({tab,id,result:true})
          break
        case 'next': case 'previous': case 'key':
          {
            if (action !== 'key') web.focus()
            const parts = action === 'key' ? value.split('+') : [action === 'next' ? 'Down' : 'Up']
            const keyCode = parts.pop().replace(/^Arrow/, '')
            const modifiers = parts.map(k => k.toLowerCase().replace(/^control$/, 'ctrl'))
            for (const type of ['keyDown','keyUp']) web.sendInputEvent({type,keyCode,modifiers})
            if (id) send({tab,id,result:true})
          }
          break
      }
    } catch (error) {
      if (error.code !== 'ERR_ABORTED') send({tab,id,error:String(error.message).slice(0,300)})
    }
  })
})
