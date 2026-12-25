"""Measure time actually played and return a small chronological strip of frames."""

import base64
import json
import math
import time

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter

from .dom_scripts import _PLAYER_JS
from .video_audio import CAPTURE_JS


# The detail share picker scrolls the player and its switch arrows behind the header.
FOCUS_DETAIL_JS = r"""(() => {
  if (location.hostname !== 'www.douyin.com' || !/^\/video\/\d+\/?$/.test(location.pathname) ||
      new URLSearchParams(location.search).has('modal_id')) return {ok:true};
  const players = [...document.querySelectorAll('[data-e2e="video-detail"] video')]
    .filter(v => v.offsetWidth && v.offsetHeight && getComputedStyle(v).visibility !== 'hidden');
  const player = players.sort((a,b) => b.offsetWidth*b.offsetHeight - a.offsetWidth*a.offsetHeight)[0];
  if (!player) return {ok:true};
  player.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
  const r = player.getBoundingClientRect();
  return {ok:true,point:{x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)}};
})()"""


def playback_script(video_id, resume=False, *, audio=None, rewind=False):
    capture = ("return {ok:true,audio:(" + CAPTURE_JS + ")(player," + json.dumps(audio) + ")};"
               if audio else "")
    if rewind:
        capture = "if(Number.isFinite(player.duration)){player.currentTime=0;player.play().catch(()=>{});}"
    return "(() => {" + _PLAYER_JS + "const [expected,resume]=" + json.dumps([video_id, resume]) + r""";
      if (!card || videoId !== expected)
        return {ok:false,error:'当前视频已切换，请刷新快照。'};
      let player, rect, largest=0;
      for (const v of card.querySelectorAll('video')) {
        const r=v.getBoundingClientRect(), x=Math.max(0,r.x), y=Math.max(0,r.y);
        const width=Math.min(innerWidth,r.right)-x, height=Math.min(innerHeight,r.bottom)-y;
        if (width>1 && height>1 && width*height>largest) {
          player=v; rect={x,y,width,height}; largest=width*height;
        }
      }
      if (!player) return {ok:true, unavailable:true};
      if (player.error) return {ok:true, error:player.error.code};
      """ + capture + r"""
      if (resume && player.paused && !player.ended) player.play().catch(()=>{});
      return {ok:true, rect, position:player.currentTime, duration:player.duration,
              rate:player.playbackRate, ended:player.ended, loop:player.loop, seeking:player.seeking,
              playing:!player.paused && player.readyState>=2 && !!player.videoWidth};
    })()"""


def played_interval(before, after, elapsed):
    """Count continuous playback, excluding stalls, seeks and playback speed changes."""
    if (not before.get("playing") or before.get("seeking") or after.get("seeking")
            or "position" not in after or before.get("rate") != after.get("rate")):
        return 0
    rate = before.get("rate") or 1
    delta = after["position"] - before["position"]
    if delta < 0 and before.get("loop") and before.get("duration"):
        delta += before["duration"]
    if rate <= 0 or delta <= 0 or delta / rate > elapsed + 0.25:
        return 0
    return min(elapsed, delta / rate)


def merge_ranges(ranges):
    """Retain only time spans actually sampled, counting replayed sections once."""
    merged = []
    for start, end in sorted(ranges):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _strip(frames):
    columns = 2 if len(frames) <= 4 else 3
    width, height = max(f.width() for f in frames), max(f.height() for f in frames)
    image = QImage(columns * width, math.ceil(len(frames) / columns) * height, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.black)
    with QPainter(image) as painter:
        for index, frame in enumerate(frames):
            row, column = divmod(index, columns)
            painter.drawImage(column * width + (width - frame.width()) // 2,
                              row * height + (height - frame.height()) // 2, frame)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if image.save(buf, "JPEG", 76):
        return base64.b64encode(bytes(buf.data())).decode("ascii")


def observe(seconds, read, wait, capture=None, *, to_end=False):
    """The controller provides cancellable page operations bound to one video ID."""
    start = time.monotonic()
    state = read(True)
    last = time.monotonic()
    watched = 0.0
    ranges = []
    frames, positions = [], []
    count = min(9, max(4, math.ceil(seconds) + 1))
    samples = [0.15 + (seconds - 0.15) * i / (count - 1) for i in range(count)]
    while watched < seconds and time.monotonic() - start < seconds + 4:
        if state.get("ended") or state.get("error"):
            break
        delay = max(60, min(400, round((samples[0] - watched) * 1000)))
        if to_end and state.get("position", 0) >= seconds - .55:
            delay = 50
        wait(delay)
        current = read(bool(state.get("unavailable")))
        now = time.monotonic()
        played = played_interval(state, current, now - last)
        if played:
            a, b = state["position"], current["position"]
            if b < a:
                ranges.extend(((a, state["duration"]), (0, b)))
            else:
                ranges.append((a, b))
        watched += played
        last, state = now, current
        at_end = to_end and state.get("position", 0) >= seconds - .09
        if watched >= samples[0] or state.get("ended") or at_end:
            samples.pop(0)
            if capture and state.get("rect") and watched > 0:
                frame = QImage.fromData(capture(state["rect"]))
                if not frame.isNull():
                    frames.append(frame.scaled(320, 288, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))
                    positions.append(round(state["position"], 2))
        if at_end:
            break
    result = {"watched": round(watched, 2), "ended": bool(state.get("ended")),
              "duration": state.get("duration"), "ranges": merge_ranges(ranges),
              "stalled": watched < seconds and not state.get("ended")
                         and not (to_end and state.get("position", 0) >= seconds - .09)}
    if state.get("error"):
        result["error"] = state["error"]
    if len(frames) >= 2 and (strip := _strip(frames)):
        result.update(frame_strip=strip, positions=positions)
    return result
