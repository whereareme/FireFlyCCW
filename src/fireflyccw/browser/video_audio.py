"""Optional offline speech recognition for a specific, verified video element."""

import asyncio
import base64
from difflib import SequenceMatcher
import io
import logging
import math
import os
import re
import threading
import wave
from pathlib import Path

logger = logging.getLogger(__name__)

_root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "FireFlyCCW" / "asr"
_model = _root / "model.int8.onnx"
_tokens = _root / "tokens.txt"
_lock = threading.Lock()
_engine = None

_VALID_LANGS = frozenset({"<|zh|>", "<|en|>", "<|yue|>", "<|ja|>", "<|ko|>"})
_SOFT_EVENTS = frozenset({
    "<|BGM|>", "<|Laughter|>", "<|Applause|>", "<|Crying|>",
    "<|Cough|>", "<|Sneeze|>", "<|Event_UNK|>", "",
})
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_BGM_NOISE_WORDS = frozenset({
    "a", "ah", "an", "and", "da", "do", "ha", "he", "hey", "hm", "hmm", "i",
    "in", "is", "it", "la", "mm", "na", "no", "of", "oh", "ok", "on", "or",
    "she", "so", "the", "to", "uh", "um", "we", "ya", "yea", "yeah", "you",
})


def available():
    return _model.is_file() and _tokens.is_file()


# The caller selects the player and verifies its work ID at both ends. A
# captureStream contains this element's tracks only. Keep the output silent.
CAPTURE_JS = r"""(video, action) => {
  const key = Symbol.for('firefly.videoAudio');
  const prior = video[key];
  const encode = (samples) => {
    const bytes = new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength);
    let raw = '';
    for (let i=0; i<bytes.length; i+=8192)
      raw += String.fromCharCode(...bytes.subarray(i, i+8192));
    return btoa(raw);
  };
  if (prior && action !== 'drain') prior.stop();
  if (action === 'finish' || action === 'drain') {
    if (!prior || prior.url !== video.currentSrc) return null;
    if (prior.mode === 'decoded') {
      if (!prior.decoded || !prior.decoded.length) return null;
      const cur = Number.isFinite(video.currentTime) ? video.currentTime : prior.playEnd;
      const endSec = Math.min(prior.decoded.length / 16000, Math.max(prior.playEnd, cur));
      const startSec = Math.max(0, Math.min(prior.cursor, endSec));
      const clippedEnd = Math.min(endSec, startSec + 32);
      const a = Math.floor(startSec * 16000), b = Math.floor(clippedEnd * 16000);
      if (b - a < 1600) return null;
      const chunk = {start:a/16000, end:b/16000, gap:false, pcm:encode(prior.decoded.subarray(a, b))};
      if (action === 'drain') {
        prior.cursor = b / 16000;
        prior.playEnd = Math.max(prior.playEnd, prior.cursor);
        prior.renew();
      }
      return chunk;
    }
    if (!prior.length) return null;
    const gap=Math.abs(prior.end-prior.start-prior.length/16000*video.playbackRate)>.45;
    const chunk = {start:prior.start, end:prior.end, gap, pcm:encode(prior.pcm.subarray(0, prior.length))};
    if (action === 'drain') {
      prior.length=0;
      prior.renew();
      prior.resume?.();
    }
    return chunk;
  }
  let stream, ctx, src, node, timer, watchdog, ac, onPlay, onTime;
  const stop = () => {
    clearTimeout(timer);
    clearTimeout(watchdog);
    if (onPlay) video.removeEventListener('playing', onPlay);
    if (onTime) video.removeEventListener('timeupdate', onTime);
    ac?.abort();
    if (node) { node.port?.close(); node.onaudioprocess=null; node.disconnect(); }
    src?.disconnect();
    stream?.getTracks().forEach(t => t.stop());
    ctx?.close().catch(()=>{});
    delete video[key];
  };
  const startDecodedFallback = () => {
    const srcUrl = video.currentSrc;
    if (!/^https?:\/\//i.test(srcUrl) || !(Number.isFinite(video.duration) && video.duration > 0 && video.duration <= 180)) {
      stop();
      return null;
    }
    ac = new AbortController();
    const renew = () => { clearTimeout(timer); timer = setTimeout(stop, 38000); };
    const t0 = Number.isFinite(video.currentTime) ? Math.max(0, video.currentTime) : 0;
    const state = {mode:'decoded', url:srcUrl, cursor:t0, playEnd:t0, decoded:null, stop, renew};
    video[key] = state;
    onTime = () => {
      if (video.currentSrc !== state.url || !video.isConnected) { stop(); return; }
      if (video.seeking || video.readyState < 2) return;
      const cur = video.currentTime;
      if (cur > state.playEnd) state.playEnd = cur;
      else if (state.playEnd - cur > 0.5 && state.cursor > cur + 0.5 && cur < 0.6) {
        state.cursor = cur;
        state.playEnd = cur;
      }
    };
    video.addEventListener('timeupdate', onTime);
    renew();
    (async () => {
      const fetchBuf = async (credentials) => {
        const res = await fetch(srcUrl, {credentials, signal: ac.signal});
        if (!res.ok) return null;
        const len = Number(res.headers.get('Content-Length') || 0);
        if (len > 32 * 1024 * 1024) return null;
        const buf = await res.arrayBuffer();
        return buf.byteLength <= 32 * 1024 * 1024 ? buf : null;
      };
      let buf = null;
      try { buf = await fetchBuf('omit'); } catch (_) {}
      if (!buf && video[key] === state) {
        try { buf = await fetchBuf('include'); } catch (_) {}
      }
      if (!buf || video[key] !== state) return;
      const off = new OfflineAudioContext(1, 1, 16000);
      const dec = await off.decodeAudioData(buf);
      if (video[key] !== state) return;
      const ch0 = dec.getChannelData(0);
      const ch1 = dec.numberOfChannels > 1 ? dec.getChannelData(1) : null;
      const pcm = new Int16Array(ch0.length);
      for (let i = 0; i < ch0.length; i++) {
        const s = ch1 ? (ch0[i] + ch1[i]) * 0.5 : ch0[i];
        pcm[i] = Math.min(32767, Math.max(-32768, s * 32768));
      }
      state.decoded = pcm;
    })().catch(() => {});
    return true;
  };
  try {
    stream=video.captureStream();
    const tracks = stream.getAudioTracks();
    if (!tracks.length) { stop(); return null; }
    tracks.forEach(t => { try { t.enabled = true; } catch (_) {} });
    ctx=new AudioContext({sampleRate:16000});
    src=ctx.createMediaStreamSource(stream);
    const renew=()=>{ clearTimeout(timer); timer=setTimeout(stop,38000); };
    const resume=()=>{ if (ctx && ctx.state === 'suspended') ctx.resume().catch(()=>{}); };
    const state={mode:'live', url:video.currentSrc, pcm:new Int16Array(16000*32), length:0, stop, renew, resume};
    video[key]=state;
    let received=false;
    const accept=samples=>{
      received=true;
      if (video.currentSrc!==state.url || !video.isConnected) { stop(); return; }
      if (video.seeking || video.paused || video.readyState<2) return;
      const end=video.currentTime;
      // Handle a rewind-to-start race without letting end-of-clip auto-replay overwrite audio.
      if (state.length && end<state.end-.1) {
        if (state.length < 16000 * .45 && end < .6) {
          state.length = 0;
          state.start = Math.max(0, end - samples.length/16000*video.playbackRate);
        } else {
          return;
        }
      }
      if (state.length+samples.length>state.pcm.length) return;
      if (!state.length) state.start=Math.max(0,end-samples.length/16000*video.playbackRate);
      state.end=end;
      for (const x of samples) state.pcm[state.length++]=Math.min(32767,Math.max(-32768,x*32768));
    };
    const attach=()=>{ src.connect(node); node.connect(ctx.destination); resume(); };
    const fallback=()=>{
      if (video[key]!==state) return;
      if (node) { try { node.port?.close(); node.onaudioprocess=null; node.disconnect(); } catch (_) {} }
      node=ctx.createScriptProcessor(2048,1,1);
      node.onaudioprocess=e=>accept(e.inputBuffer.getChannelData(0));
      attach();
    };
    onPlay = () => resume();
    video.addEventListener('playing', onPlay);
    // Decoding a large video frame may block the page's main thread. Queue
    // PCM on the audio thread instead of losing samples during those pauses.
    if (ctx.audioWorklet) {
      const code=`class Collector extends AudioWorkletProcessor {
        constructor(){ super(); this.buf=new Float32Array(1024); this.n=0; }
        process(inputs){
          const ins=inputs[0];
          const ch0=ins?.[0], ch1=ins?.[1];
          if(ch0) for(let i=0;i<ch0.length;i++){
            this.buf[this.n++]=ch1?(ch0[i]+ch1[i])*0.5:ch0[i];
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
        node=new AudioWorkletNode(ctx,'firefly-pcm',{channelCount:1,channelCountMode:'explicit',channelInterpretation:'speakers'});
        node.port.onmessage=e=>accept(e.data);
        attach();
        const tStart = video.currentTime;
        watchdog = setTimeout(() => {
          if (video[key]===state && !received && !video.paused && !video.seeking && video.readyState>=2 && video.currentTime > tStart + 0.35) {
            fallback();
          }
        }, 900);
      }).catch(fallback).finally(()=>URL.revokeObjectURL(url));
    } else fallback();
    renew();
    ctx.resume().catch(()=>{});
    return true;
  } catch (_) {
    stop();
    return startDecodedFallback();
  }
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
    had_error = False
    for chunk in chunks:
        stopped()
        if not isinstance(chunk, dict) or not 85000 <= len(chunk.get("pcm", "")) <= 1600000:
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
        except Exception as exc:
            logger.debug("identify_music failed on chunk: %s", exc)
            had_error = True
    if status == "no_audio" and had_error:
        status = "unavailable"
    stopped()
    return dict(status=status)


def _phrases(result, start, end, seconds):
    """Split at real pauses or punctuation when tokens align with decoded text."""
    text = " ".join(result.text.split())[:600]
    tokens = [word.replace("▁", " ") for word in result.tokens]
    times = result.timestamps
    scale = (end - start) / seconds if seconds > 0 else 0.0
    if (not times or len(tokens) != len(times) or " ".join("".join(tokens).split()) != text
            or not 0.4 <= scale <= 2.5):
        yield start, end, text
        return
    first = 0
    for i, token in enumerate(tokens):
        last = i == len(tokens) - 1
        if not (last or times[i + 1] - times[i] >= .85 or token in "。！？!?" or
                (times[i] - times[first] >= 3 and token in "，,、")):
            continue
        phrase = " ".join("".join(tokens[first:i + 1]).split())
        a = start + times[first] * scale
        b = min(end, start + (times[i] + .3) * scale, end if last else start + times[i + 1] * scale)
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
        matches = [primary[max(start, i):min(end, i + size)] for i, _, size in blocks
                   if i < end and i + size > start]
        if sum(map(len, matches)) < .85 * len(word):
            line["uncertain"] = True
            line["agreed"] = [part for part in matches if len(part) >= 3]
        start = end


def _condition_audio(samples):
    """Remove DC offset and gently normalize quiet recordings without amplifying silence."""
    import numpy as np
    if len(samples) == 0:
        return None
    centered = samples - float(np.mean(samples))
    peak = float(np.max(np.abs(centered)))
    if peak < 0.002:
        return None
    rms = float(np.sqrt(np.mean(centered * centered)))
    if peak < 0.35 and rms > 0.0004:
        gain = min(0.65 / peak, 0.08 / rms, 10.0)
        if gain > 1.05:
            centered = np.clip(centered * gain, -1.0, 1.0)
    return centered.astype(np.float32, copy=False)


def _trim_silence(samples, start, end, sr=16000):
    """Trim long dead silence at edges while preserving timestamp alignment."""
    import numpy as np
    frame = sr // 20  # 50 ms
    n_frames = len(samples) // frame
    if n_frames < 12:
        return samples, start, end
    rms = np.sqrt(np.mean(samples[:n_frames * frame].reshape(n_frames, frame) ** 2, axis=1))
    active = np.flatnonzero(rms >= 0.0025)
    if len(active) == 0:
        return samples[:0], start, end
    pad = 4  # 200 ms padding
    first = max(0, int(active[0]) - pad)
    last = min(n_frames, int(active[-1]) + 1 + pad)
    if first < 8 and n_frames - last < 8:
        return samples, start, end
    i0 = first * frame
    i1 = len(samples) if last >= n_frames else last * frame
    total = len(samples)
    span = end - start
    return samples[i0:i1], start + span * (i0 / total), start + span * (i1 / total)


def _segment_audio(samples, start, end, sr=16000):
    """Split long chunks (>10.5 s) at low-energy valleys so SenseVoice decodes short utterances."""
    import numpy as np
    total = len(samples)
    if total <= sr * 10.5:
        return [(start, end, samples)]
    frame = sr // 20  # 50 ms
    n_frames = total // frame
    rms = np.sqrt(np.mean(samples[:n_frames * frame].reshape(n_frames, frame) ** 2, axis=1))
    # Smooth with a 150 ms moving average to find stable pauses rather than single-frame dips.
    kernel = np.ones(3, dtype=np.float32) / 3.0
    smooth = np.convolve(rms, kernel, mode="same")
    min_f = int(4.5 * 20)
    max_f = int(10.0 * 20)
    tail_min_f = int(3.0 * 20)
    cuts = [0]
    pos = 0
    while n_frames - pos > max_f:
        lo = pos + min_f
        hi = min(pos + max_f, n_frames - tail_min_f)
        if hi <= lo:
            break
        cut = lo + int(np.argmin(smooth[lo:hi]))
        cuts.append(cut * frame)
        pos = cut
    cuts.append(total)
    span = end - start
    segments = []
    for i0, i1 in zip(cuts, cuts[1:]):
        if i1 - i0 < sr // 4:
            continue
        seg = samples[i0:i1]
        seg_start = start + span * (i0 / total)
        seg_end = start + span * (i1 / total)
        seg, seg_start, seg_end = _trim_silence(seg, seg_start, seg_end, sr=sr)
        if len(seg) >= sr // 4 and seg_end > seg_start:
            segments.append((seg_start, seg_end, seg))
    return segments or [(start, end, samples)]


def _voice_bandpass(samples, sr=16000):
    """Attenuate sub-bass and bright treble BGM to rescue masked speech in a fallback pass."""
    import numpy as np
    n = len(samples)
    if n < 1024:
        return None
    spec = np.fft.rfft(samples)
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    mask = np.zeros_like(freqs, dtype=np.float32)
    in_band = (freqs >= 250.0) & (freqs <= 3800.0)
    mask[in_band] = 1.0
    lo_ramp = (freqs >= 160.0) & (freqs < 250.0)
    mask[lo_ramp] = 0.5 * (1.0 - np.cos(math.pi * (freqs[lo_ramp] - 160.0) / 90.0))
    hi_ramp = (freqs > 3800.0) & (freqs <= 4500.0)
    mask[hi_ramp] = 0.5 * (1.0 + np.cos(math.pi * (freqs[hi_ramp] - 3800.0) / 700.0))
    filtered = np.fft.irfft(spec * mask, n=n).astype(np.float32)
    return _condition_audio(filtered)


def _plausible_text(text, event, lang):
    """Keep real speech across vocal/BGM events while rejecting common pure-BGM hallucinations."""
    if not text or not any(c.isalnum() for c in text):
        return False
    if lang == "<|nospeech|>":
        return False
    if event == "<|Speech|>":
        return not lang or lang in _VALID_LANGS
    if event not in _SOFT_EVENTS:
        return False
    if lang not in _VALID_LANGS:
        return False
    cjk = _CJK_RE.findall(text)
    if len(cjk) >= 2:
        return True
    if len(cjk) == 1:
        return event != "<|BGM|>" and sum(c.isalnum() for c in text) >= 2
    words = [w.lower() for w in _LATIN_WORD_RE.findall(text)]
    if not words:
        return False
    if len(words) == 1:
        return words[0] not in _BGM_NOISE_WORDS and len(words[0]) >= 5
    meaningful = [w for w in words if w not in _BGM_NOISE_WORDS]
    return bool(meaningful) and sum(len(w) for w in words) >= 4


def _emit_result(result, seg_start, seg_end, seconds, *, mixed=False):
    emitted = []
    for a, b, phrase in _phrases(result, seg_start, seg_end, seconds):
        if not any(c.isalnum() for c in phrase):
            continue
        line = dict(start=round(a, 2), end=round(b, 2), text=phrase)
        if mixed:
            line["mixedMusic"] = True
        emitted.append(line)
    return emitted


def _dedup_append(lines, new_lines):
    for line in new_lines:
        if lines:
            prev = lines[-1]
            if line["start"] <= prev["end"] + 0.35:
                a = "".join(c for c in prev["text"] if c.isalnum())
                b = "".join(c for c in line["text"] if c.isalnum())
                if b and a and (b == a or (len(b) >= 3 and b in a)):
                    continue
        lines.append(line)


def _rescue_masked_speech(seg_samples, seg_start, seg_end, stopped, sr=16000):
    """When BGM masks dialogue in pass 1, retry on voice-bandpass filtered short windows."""
    import numpy as np
    rms = float(np.sqrt(np.mean(seg_samples * seg_samples)))
    if rms < 0.012:
        return []
    filtered = _voice_bandpass(seg_samples, sr=sr)
    if filtered is None:
        return []
    total = len(filtered)
    span = seg_end - seg_start
    if total > int(sr * 6.5):
        win = int(sr * 5.5)
        step = int(sr * 4.5)
        windows = []
        pos = 0
        while pos < total:
            end_i = min(total, pos + win)
            if end_i - pos < sr:
                break
            windows.append((pos, end_i))
            if end_i >= total:
                break
            pos += step
    else:
        windows = [(0, total)]
    rescued = []
    for i0, i1 in windows:
        stopped()
        sub = _condition_audio(filtered[i0:i1])
        if sub is None:
            continue
        sub_start = seg_start + span * (i0 / total)
        sub_end = seg_start + span * (i1 / total)
        res = _decode(sub)
        text = " ".join(res.text.split())[:600]
        if not _plausible_text(text, res.event, res.lang):
            continue
        emitted = _emit_result(res, sub_start, sub_end, len(sub) / sr, mixed=True)
        if emitted and res.lang in ("<|zh|>", "<|yue|>"):
            _crosscheck(emitted, sub)
        _dedup_append(rescued, emitted)
    return rescued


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
            pcm_b64 = chunk.get("pcm") or ""
            if not 8000 <= len(pcm_b64) <= 1600000:
                continue
            pcm = np.frombuffer(base64.b64decode(pcm_b64, validate=True), dtype="<i2")
            if len(pcm) < 3200:
                continue
            if not math.isfinite(start) or start < 0:
                continue
            if not math.isfinite(end) or end <= start:
                end = start + len(pcm) / 16000.0
            if end - start > 120:
                continue
            samples = _condition_audio(pcm.astype(np.float32) / 32768.0)
            if samples is None:
                continue
            samples, start, end = _trim_silence(samples, start, end)
            if len(samples) < 3200 or end <= start:
                continue
            for seg_start, seg_end, seg_samples in _segment_audio(samples, start, end):
                stopped()
                seg_samples = _condition_audio(seg_samples)
                if seg_samples is None or len(seg_samples) < 3200:
                    continue
                result = _decode(seg_samples)
                text = " ".join(result.text.split())[:600]
                mixed = result.event == "<|BGM|>"
                if mixed and music_ranges is not None:
                    music_ranges.append([round(seg_start, 2), round(seg_end, 2)])
                if _plausible_text(text, result.event, result.lang):
                    emitted = _emit_result(result, seg_start, seg_end, len(seg_samples) / 16000.0, mixed=mixed)
                    if mixed and emitted and result.lang in ("<|zh|>", "<|yue|>"):
                        _crosscheck(emitted, seg_samples)
                    _dedup_append(lines, emitted)
                elif mixed or result.event in ("<|Event_UNK|>", ""):
                    rescued = _rescue_masked_speech(seg_samples, seg_start, seg_end, stopped)
                    _dedup_append(lines, rescued)
        except Exception as exc:
            # Missing runtime or an undecodable track must not cost the frames.
            logger.debug("video_audio.transcribe skipped chunk: %s", exc)
            continue
    stopped()
    return lines
