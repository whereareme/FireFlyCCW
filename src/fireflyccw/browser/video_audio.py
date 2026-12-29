"""Optional offline speech recognition for a specific, verified video element."""

import asyncio
import base64
from difflib import SequenceMatcher
import io
import math
import os
import threading
import wave
from pathlib import Path

_root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "FireFlyCCW" / "asr"
_model = _root / "model.int8.onnx"
_tokens = _root / "tokens.txt"
_lock = threading.Lock()
_engine = None


def available():
    return _model.is_file() and _tokens.is_file()


# The caller selects the player and verifies its work ID at both ends. A
# captureStream contains this element's tracks only. Keep the output silent.
CAPTURE_JS = r"""(video, action) => {
  const key = Symbol.for('firefly.videoAudio');
  const prior = video[key];
  if (prior && action !== 'drain') prior.stop();
  if (action === 'finish' || action === 'drain') {
    if (!prior || prior.url !== video.currentSrc || !prior.length) return null;
    const bytes = new Uint8Array(prior.pcm.buffer, 0, prior.length*2);
    let raw = '';
    for (let i=0; i<bytes.length; i+=8192)
      raw += String.fromCharCode(...bytes.subarray(i, i+8192));
    const gap=Math.abs(prior.end-prior.start-prior.length/16000*video.playbackRate)>.45;
    const chunk = {start:prior.start, end:prior.end, gap, pcm:btoa(raw)};
    if (action === 'drain') {
      prior.length=0;
      prior.renew();
    }
    return chunk;
  }
  let stream, ctx, src, node, timer;
  const stop = () => {
    clearTimeout(timer);
    if (node) { node.port?.close(); node.onaudioprocess=null; node.disconnect(); }
    src?.disconnect();
    stream?.getTracks().forEach(t => t.stop());
    ctx?.close().catch(()=>{});
    delete video[key];
  };
  try {
    stream=video.captureStream();
    if (!stream.getAudioTracks().length) { stop(); return null; }
    ctx=new AudioContext({sampleRate:16000});
    src=ctx.createMediaStreamSource(stream);
    const renew=()=>{ clearTimeout(timer); timer=setTimeout(stop,38000); };
    const state={url:video.currentSrc, pcm:new Int16Array(16000*32), length:0, stop, renew};
    video[key]=state;
    const accept=samples=>{
      if (video.currentSrc!==state.url || !video.isConnected) { stop(); return; }
      if (video.seeking || video.paused || video.readyState<2) return;
      const end=video.currentTime;
      // A site's auto-replay must not erase the track we just finished.
      if (state.length && end<state.end-.1) return;
      if (state.length+samples.length>state.pcm.length) return;
      if (!state.length) state.start=Math.max(0,end-samples.length/16000*video.playbackRate);
      state.end=end;
      for (const x of samples) state.pcm[state.length++]=Math.min(32767,Math.max(-32768,x*32768));
    };
    const attach=()=>{ src.connect(node); node.connect(ctx.destination); };
    const fallback=()=>{
      if (video[key]!==state) return;
      node=ctx.createScriptProcessor(2048,1,1);
      node.onaudioprocess=e=>accept(e.inputBuffer.getChannelData(0));
      attach();
    };
    // Decoding a large video frame may block the page's main thread. Queue
    // PCM on the audio thread instead of losing samples during those pauses.
    if (ctx.audioWorklet) {
      const code=`class Collector extends AudioWorkletProcessor {
        constructor(){ super(); this.buf=new Float32Array(1024); this.n=0; }
        process(inputs){
          const ch=inputs[0]?.[0];
          if(ch) for(const x of ch){
            this.buf[this.n++]=x;
            if(this.n===this.buf.length){
              this.port.postMessage(this.buf);
              this.n=0;
            }
          }
          return true;
        }
      }
      registerProcessor("firefly-pcm", Collector);`;
      const url=URL.createObjectURL(new Blob([code],{type:"text/javascript"}));
      ctx.audioWorklet.addModule(url).then(()=>{
        if(video[key]!==state) return;
        node=new AudioWorkletNode(ctx,'firefly-pcm',{channelCount:1,channelCountMode:'explicit'});
        node.port.onmessage=e=>accept(e.data);
        attach();
      }).catch(fallback).finally(()=>URL.revokeObjectURL(url));
    } else fallback();
    renew();
    ctx.resume().catch(stop);
    return true;
  } catch (_) { stop(); return null; }
}"""


def identify_music(chunks, stopped):
    """Only send an acoustic fingerprint, never the recording or room metadata."""
    async def match(raw):
        from shazamio import Shazam

        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", ""))
            wav.writeframes(raw)
        async with Shazam() as client:
            return await asyncio.wait_for(client.recognize(out.getvalue()), timeout=10)

    status = "no_audio"
    for chunk in chunks:
        stopped()
        if not isinstance(chunk, dict) or not 85000 <= len(chunk.get("pcm", "")) <= 1400000:
            continue
        try:
            raw = base64.b64decode(chunk["pcm"], validate=True)
            if not any(raw):
                continue
            info = asyncio.run(match(raw))
            track = info.get("track") or {}
            if info.get("matches") and track.get("title"):
                return dict(status="matched", title=str(track["title"])[:120],
                            artist=str(track.get("subtitle") or "")[:100],
                            start=round(chunk["start"], 1), end=round(chunk["end"], 1))
            status = "no_match"
        except Exception:
            if status == "no_audio":
                status = "unavailable"
                break
    stopped()
    return dict(status=status)


def _phrases(result, start, end, seconds):
    """Split at real pauses or punctuation only when tokens match the decoded text."""
    text = " ".join(result.text.split())[:600]
    tokens = [word.replace("▁", " ") for word in result.tokens]
    times = result.timestamps
    if (not times or len(tokens) != len(times) or " ".join("".join(tokens).split()) != text
            or not .9 <= (end - start) / seconds <= 1.1):
        yield start, end, text
        return
    first = 0
    for i, token in enumerate(tokens):
        last = i == len(tokens)-1
        if not (last or times[i+1]-times[i] >= .85 or token in "。！？!?" or
                (times[i]-times[first] >= 3 and token in "，,、")):
            continue
        phrase = " ".join("".join(tokens[first:i+1]).split())
        a = start + times[first]
        b = min(end, start + times[i] + .3, end if last else start + times[i+1])
        if phrase and a < b:
            yield a, b, phrase
        first = i + 1


_idle_timer = None
_ASR_IDLE_UNLOAD_SECONDS = 600.0


def unload_asr_engine():
    """Release the SenseVoice ONNX recognizer to reclaim 250-500 MB RAM when idle."""
    global _engine, _idle_timer
    with _lock:
        if _idle_timer is not None:
            _idle_timer.cancel()
            _idle_timer = None
        _engine = None


def _schedule_idle_unload():
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
    timer = threading.Timer(_ASR_IDLE_UNLOAD_SECONDS, unload_asr_engine)
    timer.daemon = True
    timer.start()
    _idle_timer = timer


def _decode(samples):
    import sherpa_onnx
    global _engine
    # Run inference on one shared CPU model. Do not hold the lock between passes.
    with _lock:
        if _engine is None:
            _engine = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(_model), tokens=str(_tokens), num_threads=3, language="auto", use_itn=True)
        stream = _engine.create_stream()
        stream.accept_waveform(16000, samples)
        _engine.decode_stream(stream)
        result = stream.result
        _schedule_idle_unload()
        return result


def _crosscheck(lines, samples):
    """Mark unstable readings in mixed audio without replacing the primary transcript."""
    import numpy as np
    if not lines or len(samples) < 32000:
        return
    # A small change of speaking rate can change the decoder's segmentation.
    # Both passes refer to the very same track and only the original supplies times.
    second = _decode(np.interp(np.arange(0, len(samples), 1.04), np.arange(len(samples)),
                               samples).astype(np.float32))
    alternate = "".join(c for c in second.text if c.isalnum())
    words = ["".join(c for c in line["text"] if c.isalnum()) for line in lines]
    primary = "".join(words)
    if not alternate or not primary:
        return
    blocks = SequenceMatcher(None, primary, alternate, autojunk=False).get_matching_blocks()
    start = 0
    for line, word in zip(lines, words):
        end = start + len(word)
        matches = [primary[max(start, i):min(end, i+size)] for i, _, size in blocks
                   if i < end and i+size > start]
        if sum(map(len, matches)) < .85 * len(word):
            line["uncertain"] = True
            line["agreed"] = [part for part in matches if len(part) >= 3]
        start = end


def transcribe(chunks, stopped, *, music_ranges=None):
    """Leave raw PCM out of the model payload, history and frame cache."""
    lines = []
    for chunk in chunks:
        stopped()
        if not chunk or not available():
            continue
        try:
            import numpy as np

            start, end = float(chunk["start"]), float(chunk["end"])
            if not (0 <= start < end and math.isfinite(end) and end-start <= 70):
                continue
            if not 16000 <= len(chunk["pcm"]) <= 1400000:
                continue
            pcm = np.frombuffer(base64.b64decode(chunk["pcm"], validate=True), dtype="<i2")
            samples = pcm.astype(np.float32) / 32768
            if np.max(np.abs(samples)) < .004:
                continue
            result = _decode(samples)
            text = " ".join(result.text.split())[:600]
            # SenseVoice labels many narrated game clips BGM even with clear
            # dialogue. Keep plausible words but flag mixed audio as uncertain.
            mixed = result.event == "<|BGM|>"
            if mixed and music_ranges is not None:
                music_ranges.append([round(start, 2), round(end, 2)])
            if mixed and (result.lang not in {"<|zh|>", "<|en|>", "<|yue|>", "<|ja|>", "<|ko|>"}
                          or len({c for c in text if c.isalnum()}) < 3):
                continue
            if not mixed and result.event != "<|Speech|>":
                continue
            offset = len(lines)
            for a, b, phrase in _phrases(result, start, end, len(samples)/16000):
                if not any(c.isalnum() for c in phrase):
                    continue
                line = dict(start=round(a, 2), end=round(b, 2), text=phrase)
                if mixed:
                    line["mixedMusic"] = True
                lines.append(line)
            if mixed and result.lang in ("<|zh|>", "<|yue|>"):
                _crosscheck(lines[offset:], samples)
        except Exception:
            # Missing runtime or an undecodable track must not cost the frames.
            continue
    stopped()
    return lines
