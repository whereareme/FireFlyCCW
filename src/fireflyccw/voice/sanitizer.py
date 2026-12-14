"""Text sanitization and incremental sentence splitting for TTS playback."""

from __future__ import annotations

import re

_STICKER_RE = re.compile(r"\[\[sticker:[^\]]*\]\]", re.IGNORECASE)
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_HEADING_OR_QUOTE_RE = re.compile(r"(?m)^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+\.\s+)")
_BOLD_ITALIC_RE = re.compile(r"(\*\*\*|\*\*|__|~~|\*)")
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_KAOMOJI_RE = re.compile(
    r"(?:"
    r"\(\*/ω＼\*\)|"
    r"\(=[\^＾][･·•.]ω[･·•.][\^＾]=\)|"
    r"\(´・ω・｀\)|"
    r"\(｡•́︿•̀｡\)|"
    r"\(；一_一\)|"
    r"\(>_<\)|"
    r"\(°ー°〃\)|"
    r"\(つд⊂\)|"
    r"\(´▽｀\)|"
    r"\(｡◕‿◕｡\)|"
    r"ヽ\(✿ﾟ▽ﾟ\)ノ|"
    r"ヾ\(≧▽≦\*\)o|"
    r"\bQAQ\b|\bTAT\b|\bOrz\b"
    r")"
)
# Common emoji blocks, dingbats, symbols, variation selectors, and ZWJ.
_EMOJI_RE = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0E-\U0000FE0F"
    "\U0000200D"
    "]+"
)
_SPEAKABLE_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7afA-Za-z0-9]")
_CORNER_QUOTES_RE = re.compile(r"[「」『』]")
_WHITESPACE_RE = re.compile(r"\s+")

_STRONG_BREAKS = frozenset("。！？!?\n")
_MEDIUM_BREAKS = frozenset("；;…")
_SOFT_BREAKS = frozenset("，,、：:")
_TRAILING_DANGLING_PUNCT = "，,、；;：:"
_CLOSING_PUNCT = frozenset("」』”’\"')）】》")


def _finalize_tts_clause(text: str) -> str:
    stripped = text.rstrip()
    if stripped and stripped[-1] in _TRAILING_DANGLING_PUNCT:
        stripped = stripped.rstrip(_TRAILING_DANGLING_PUNCT)
        if stripped:
            return stripped + "。"
    return stripped


def _replace_inline_code(match: re.Match[str]) -> str:
    inner = match.group(1).strip()
    # Skip long symbol-heavy code tokens/paths; keep short natural words.
    if len(inner) > 24 or any(sym in inner for sym in ("/", "\\", "::", "=>", "{", "}", ";")):
        return " "
    return inner


def sanitize_for_tts(text: str) -> str:
    """Strip stickers, emojis, code fences, URLs, and Markdown noise before TTS."""
    if not isinstance(text, str) or not text:
        return ""
    cleaned = _STICKER_RE.sub(" ", text)
    cleaned = _FENCED_CODE_RE.sub(" ", cleaned)
    cleaned = _MD_IMAGE_RE.sub(lambda m: m.group(1) or " ", cleaned)
    cleaned = _MD_LINK_RE.sub(lambda m: m.group(1), cleaned)
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _INLINE_CODE_RE.sub(_replace_inline_code, cleaned)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = _KAOMOJI_RE.sub(" ", cleaned)
    cleaned = _EMOJI_RE.sub(" ", cleaned)
    cleaned = _HEADING_OR_QUOTE_RE.sub("", cleaned)
    cleaned = _BOLD_ITALIC_RE.sub("", cleaned)
    cleaned = _CORNER_QUOTES_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if not _SPEAKABLE_CHAR_RE.search(cleaned):
        return ""
    return cleaned


def _count_speakable(text: str) -> int:
    return len(_SPEAKABLE_CHAR_RE.findall(text))


def _safe_scan_limit(text: str) -> int:
    """Exclude incomplete trailing markdown/sticker/URL tokens while streaming."""
    limit = len(text)
    # Unclosed fenced code block: stop scanning before the opening ```
    fence_positions = [m.start() for m in re.finditer(r"```", text)]
    if len(fence_positions) % 2 == 1:
        limit = min(limit, fence_positions[-1])
    # Unclosed [[sticker:...
    sticker_idx = text.rfind("[[", 0, limit)
    if sticker_idx != -1 and "]]" not in text[sticker_idx:limit]:
        limit = min(limit, sticker_idx)
    # Unclosed inline backtick
    ticks = [i for i, ch in enumerate(text[:limit]) if ch == "`"]
    if len(ticks) % 2 == 1:
        limit = min(limit, ticks[-1])
    # Unclosed markdown link/image `[...](...`
    bracket_idx = text.rfind("[", 0, limit)
    if bracket_idx != -1 and ("]" not in text[bracket_idx:limit] or (
        "](" in text[bracket_idx:limit] and ")" not in text[text.find("](", bracket_idx, limit):limit]
    )):
        limit = min(limit, bracket_idx)
    return limit


class SentenceStreamSplitter:
    """Incrementally extracts speakable sentences from growing LLM reply text."""

    def __init__(self, *, min_chars: int = 4, soft_max_chars: int = 26):
        self.min_chars = max(1, int(min_chars))
        self.soft_max_chars = max(self.min_chars + 8, int(soft_max_chars))
        self._cursor = 0

    def reset(self) -> None:
        self._cursor = 0

    def feed(self, full_text: str) -> list[str]:
        """Consume newly completed sentences from cumulative `full_text`."""
        if not isinstance(full_text, str) or len(full_text) <= self._cursor:
            return []
        safe_end = _safe_scan_limit(full_text)
        if safe_end <= self._cursor:
            return []

        ready: list[str] = []
        while self._cursor < safe_end:
            cut = self._find_next_cut(full_text, self._cursor, safe_end)
            if cut is None:
                break
            raw_segment = full_text[self._cursor:cut]
            cleaned = sanitize_for_tts(raw_segment)
            if not cleaned:
                self._cursor = cut
                continue
            if _count_speakable(cleaned) < self.min_chars:
                # Look ahead for another cut; merge short interjection with next clause.
                next_cut = self._find_next_cut(full_text, cut, safe_end)
                if next_cut is None:
                    break
                merged = _finalize_tts_clause(sanitize_for_tts(full_text[self._cursor:next_cut]))
                self._cursor = next_cut
                if merged:
                    ready.append(merged)
                continue
            self._cursor = cut
            ready.append(_finalize_tts_clause(cleaned))
        return ready

    def flush(self, full_text: str) -> list[str]:
        """Flush all remaining text at end of stream."""
        if not isinstance(full_text, str):
            return []
        ready = self.feed(full_text)
        if self._cursor < len(full_text):
            tail = _finalize_tts_clause(sanitize_for_tts(full_text[self._cursor:]))
            self._cursor = len(full_text)
            if tail:
                ready.append(tail)
        return ready

    def _find_next_cut(self, text: str, start: int, end: int) -> int | None:
        idx = start
        while idx < end:
            ch = text[idx]
            # Skip over complete fenced code blocks as atomic regions.
            if ch == "`" and text.startswith("```", idx):
                close = text.find("```", idx + 3, end)
                if close == -1:
                    return None
                idx = close + 3
                continue
            if ch == "[" and text.startswith("[[", idx):
                close = text.find("]]", idx + 2, end)
                if close == -1:
                    return None
                idx = close + 2
                continue

            is_break = False
            if ch in _STRONG_BREAKS:
                is_break = True
            elif ch in _MEDIUM_BREAKS:
                # Wait if ellipsis continues right at boundary.
                if ch == "…" and idx + 1 == end:
                    return None
                is_break = True
            elif ch == ".":
                # Avoid splitting decimals (3.14), filenames (api_v2.py), or ongoing "...".
                prev_ch = text[idx - 1] if idx > start else ""
                next_ch = text[idx + 1] if idx + 1 < end else ""
                if next_ch == ".":
                    idx += 1
                    continue
                if prev_ch == ".":
                    # End of "..." ellipsis if followed by non-dot
                    if idx + 1 < end and next_ch != ".":
                        is_break = True
                elif next_ch and (next_ch.isspace() or ord(next_ch) > 127) and not prev_ch.isdigit():
                    is_break = True
            elif ch in _SOFT_BREAKS:
                if _count_speakable(sanitize_for_tts(text[start:idx + 1])) >= self.soft_max_chars:
                    is_break = True

            if is_break:
                cut = idx + 1
                # Include trailing repeated punctuation and closing quotes/brackets.
                while cut < end and (text[cut] in _STRONG_BREAKS or text[cut] in _CLOSING_PUNCT or text[cut] == "…"):
                    if text[cut] == "\n":
                        cut += 1
                        break
                    cut += 1
                return cut
            idx += 1
        return None


def split_sentences(text: str, *, min_chars: int = 4, soft_max_chars: int = 26) -> list[str]:
    """Split a complete response into speakable sentences for pipelined TTS."""
    splitter = SentenceStreamSplitter(min_chars=min_chars, soft_max_chars=soft_max_chars)
    return splitter.flush(text)
