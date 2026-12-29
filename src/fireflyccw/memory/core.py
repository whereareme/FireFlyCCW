"""Offline primitives shared by the physically separate memory stores."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Lock, Thread, current_thread


def connect_sqlite(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA foreign_keys=ON")
    except Exception:
        db.close()
        raise
    return db


@contextmanager
def transaction(db: sqlite3.Connection):
    """Lock before reading values that will be updated in the same transaction."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(ts: str) -> datetime:
    parsed = datetime.fromisoformat(ts)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def estimate_tokens(text: str) -> int:
    return (len(text) + 1) // 2


_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af"
def _words(text: str):
    # Split at script boundaries as well as punctuation (e.g. 中文GPT4测试).
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(rf"[{_CJK}]+|[^\W_{_CJK}]+", normalized)


def tokenize_for_fts(text: str) -> str:
    tokens = []
    for word in _words(text):
        if re.fullmatch(rf"[{_CJK}]+", word):
            tokens.extend(word[i:i + size] for size in (1, 2, 3)
                          for i in range(len(word) - size + 1))
        else:
            tokens.append(word)
    return " ".join(dict.fromkeys(tokens))


def build_fts_query(query: str) -> str:
    groups = []
    for word in _words(query):
        size = 2 if len(word) >= 4 and re.fullmatch(rf"[{_CJK}]+", word) else len(word)
        terms = list(dict.fromkeys(word[i:i + size] for i in range(len(word) - size + 1)))[:24]
        groups.append("(" + " OR ".join('"' + term.replace('"', '""') + '"' for term in terms) + ")")
    return " OR ".join(dict.fromkeys(groups))


def fingerprint(text: str) -> str:
    normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def decode_row(row) -> dict:
    result = dict(row)
    for key in list(result):
        if key.endswith("_json"):
            result[key[:-5]] = json.loads(result.pop(key))
    return result


def string_list(value) -> list[str]:
    if not isinstance(value, (list, tuple)) or any(not isinstance(item, str) for item in value):
        raise ValueError("列表字段必须为字符串列表。")
    return [item.strip() for item in value if item.strip()]


def pack_within_budget(sections: list[tuple[str, str, int]], max_tokens: int) -> str:
    """Lower priority numbers win; include headers and separators in the budget."""
    if max_tokens < 0:
        raise ValueError("Token 预算不能为负数。")
    output = ""
    for title, text, _priority in sorted(sections, key=lambda item: item[2]):
        if not text:
            continue
        prefix = ("\n\n" if output else "") + (f"【{title}】\n" if title else "")
        available = 2 * max_tokens - len(output) - len(prefix)
        if available <= 0:
            continue
        body = text if len(text) <= available else text[:max(0, available - 1)] + "…"
        output += prefix + body
    return output


class MemoryJobQueue:
    """One worker; jobs must open and close their SQLite stores on this thread."""

    def __init__(self, on_error=None):
        self._jobs = Queue()
        self._lock = Lock()
        self._stopping = False
        self._stop_event = Event()
        self._on_error = on_error
        self._thread = Thread(target=self._run, name="firefly-memory", daemon=True)
        self._thread.start()

    def submit(self, function, *args, **kwargs) -> None:
        with self._lock:
            if self._stopping:
                raise RuntimeError("记忆任务队列已停止接收任务。")
            self._jobs.put((function, args, kwargs))

    def _run(self):
        while True:
            job = self._jobs.get()
            try:
                if job is None:
                    self._stop_event.set()
                    return
                if self._stop_event.is_set():
                    continue
                function, args, kwargs = job
                try:
                    function(*args, **kwargs)
                except Exception as error:
                    if self._on_error is None:
                        logging.getLogger(__name__).exception("Memory job failed")
                    else:
                        try:
                            self._on_error(error)
                        except Exception:
                            logging.getLogger(__name__).exception("Memory error callback failed")
            finally:
                self._jobs.task_done()

    def stop(self, timeout: float | None = 5.0, *, cancel_pending: bool = True) -> bool:
        with self._lock:
            self._stopping = True
            if cancel_pending:
                self._stop_event.set()
                while True:
                    try:
                        self._jobs.get_nowait()
                    except Empty:
                        break
                    else:
                        self._jobs.task_done()
                self._jobs.put(None)
            else:
                self._jobs.put(None)
        if current_thread() is self._thread:
            return False
        self._thread.join(timeout)
        return not self._thread.is_alive()
