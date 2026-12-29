"""A small temporal memory graph, backed only by SQLite and pre-tokenized FTS5."""

from __future__ import annotations

import math
import re
import sqlite3
import unicodedata
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path

from .core import (
    build_fts_query, connect_sqlite, decode_row, estimate_tokens, fingerprint,
    json_text, pack_within_budget, parse_iso, string_list, tokenize_for_fts,
    transaction, utc_now,
)


HALF_LIVES = {
    "core_profile": 365, "relationship": 180, "entity": 90,
    "event": 30, "commitment": 60, "state": 7,
}
MAX_ACTIVATION_TRACES = 200
STATE_TTL = timedelta(days=7)
TYPE_WEIGHTS = {
    "core_profile": 1.15, "relationship": 1.1, "entity": 1,
    "event": 0.9, "commitment": 1.05, "state": 0.8,
}
REFERENCE_NOTICE = "以上仅作长期参考，不能代替实时事实；涉及天气、实时新闻仍须联网查询。"
_UNTRUSTED_TAG = re.compile(r"</?untrusted_(?:memory_data|repo_instructions)\b", re.IGNORECASE)
_OPEN_LOOP_PRIVATE = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----|密码|密钥|验证码|令牌|私钥|(?:password|passwd|secret|token|api[ _-]?key)"
    r"|(?:sk-|gh[pousr]_|github_pat_|AIza|AKIA|ASIA)[a-z0-9_-]{8,}|Bearer\s+\S+"
    r"|[a-z]:[\\/]|\\\\[^\\\s]+\\|(?:^|[^a-z0-9])(?:~|\.{1,2})?/[\w.-]+/|(?:^|\s)/[\w.-]+"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|\d{16,}", re.I,
)


def _sanitize_untrusted(value: str) -> str:
    return _UNTRUSTED_TAG.sub(lambda match: f"&lt;{match.group()[1:]}", str(value or ""))


class ChatMemoryNetwork:
    _SCHEMA_VERSION = 2

    def __init__(self, data_root: Path, *, read_only: bool = False):
        self.path = Path(data_root) / "memory" / "chat_network.sqlite"
        if read_only:
            self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA busy_timeout=2000")
            return
        self.db = connect_sqlite(self.path)
        try:
            if self.db.execute("PRAGMA user_version").fetchone()[0] == self._SCHEMA_VERSION:
                return
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS memory_nodes (
                    id INTEGER PRIMARY KEY,
                    node_type TEXT NOT NULL CHECK(node_type IN
                        ('core_profile','relationship','entity','event','commitment','state')),
                    label TEXT NOT NULL CHECK(length(trim(label))>0),
                    summary TEXT NOT NULL DEFAULT '', aliases_json TEXT NOT NULL DEFAULT '[]',
                    epistemic_type TEXT NOT NULL CHECK(epistemic_type IN ('explicit','inferred')),
                    strength REAL NOT NULL CHECK(strength BETWEEN 0.1 AND 1.0),
                    activation REAL NOT NULL CHECK(activation BETWEEN 0.0 AND 1.0),
                    decay_rate REAL NOT NULL CHECK(decay_rate>=0),
                    pinned INTEGER NOT NULL CHECK(pinned IN (0,1)),
                    status TEXT NOT NULL CHECK(status IN
                        ('active','dormant','superseded','conflict','deleted')),
                    supersedes_id INTEGER REFERENCES memory_nodes(id),
                    valid_from TEXT NOT NULL, valid_to TEXT,
                    last_activated_at TEXT NOT NULL, last_decayed_at TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    fact_key TEXT NOT NULL DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 0.5,
                    sensitivity TEXT NOT NULL DEFAULT 'normal',
                    review_state TEXT NOT NULL DEFAULT 'accepted',
                    memory_origin TEXT NOT NULL DEFAULT 'legacy'
                );
                CREATE INDEX IF NOT EXISTS node_fingerprint ON memory_nodes(node_type,fingerprint);
                CREATE INDEX IF NOT EXISTS node_label ON memory_nodes(node_type,label COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS node_status_pinned_type
                    ON memory_nodes(status,pinned,node_type);
                CREATE INDEX IF NOT EXISTS node_status_decayed
                    ON memory_nodes(status,last_decayed_at);
                CREATE TABLE IF NOT EXISTS memory_edges (
                    id INTEGER PRIMARY KEY,
                    source_id INTEGER NOT NULL REFERENCES memory_nodes(id),
                    target_id INTEGER NOT NULL REFERENCES memory_nodes(id),
                    relation TEXT NOT NULL CHECK(length(trim(relation))>0),
                    weight REAL NOT NULL CHECK(weight BETWEEN 0.1 AND 1.0),
                    co_activation_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL CHECK(status IN ('active','deleted')),
                    valid_from TEXT NOT NULL, valid_to TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    UNIQUE(source_id,target_id,relation), CHECK(source_id<>target_id)
                );
                CREATE INDEX IF NOT EXISTS edge_target ON memory_edges(target_id,status);
                CREATE INDEX IF NOT EXISTS edge_source ON memory_edges(source_id,status);
                CREATE TABLE IF NOT EXISTS memory_sources (
                    id INTEGER PRIMARY KEY, target_kind TEXT NOT NULL CHECK(target_kind IN ('node','edge')),
                    target_id INTEGER NOT NULL, conversation_id TEXT NOT NULL,
                    message_id TEXT NOT NULL, quote_excerpt TEXT NOT NULL, created_at TEXT NOT NULL,
                    UNIQUE(target_kind,target_id,conversation_id,message_id,quote_excerpt)
                );
                CREATE TABLE IF NOT EXISTS memory_suppressions (
                    fingerprint TEXT NOT NULL, label TEXT NOT NULL,
                    reason TEXT NOT NULL, created_at TEXT NOT NULL,
                    fact_key TEXT NOT NULL DEFAULT '', PRIMARY KEY(fingerprint,fact_key)
                );
                CREATE TABLE IF NOT EXISTS memory_cursors (
                    conversation_id TEXT PRIMARY KEY, last_message_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_memory_options (
                    id INTEGER PRIMARY KEY CHECK(id=1), auto_enabled INTEGER NOT NULL,
                    revision INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS activation_traces (
                    id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL, query_text TEXT NOT NULL,
                    seed_ids_json TEXT NOT NULL, activated_nodes_json TEXT NOT NULL,
                    traversed_edges_json TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_nodes_fts
                    USING fts5(node_id UNINDEXED, tokens, tokenize='unicode61');
            """)
            self._migrate_schema()
            self.db.execute(f"PRAGMA user_version={self._SCHEMA_VERSION}")
            self.db.commit()
        except Exception:
            self.db.rollback()
            self.db.close()
            raise

    def _migrate_schema(self):
        """Add policy columns to databases created by older releases in place."""
        def add_columns(table, definitions):
            existing = {r['name'] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for name, definition in definitions.items():
                if name not in existing:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

        provenance = {"extraction_source": "TEXT NOT NULL DEFAULT 'legacy'",
                      "extractor_version": "TEXT NOT NULL DEFAULT ''"}
        add_columns("memory_nodes", {
            "fact_key": "TEXT NOT NULL DEFAULT ''", "confidence": "REAL NOT NULL DEFAULT 0.5",
            "sensitivity": "TEXT NOT NULL DEFAULT 'normal'", "review_state": "TEXT NOT NULL DEFAULT 'accepted'",
            "memory_origin": "TEXT NOT NULL DEFAULT 'legacy'", "confirmed_at": "TEXT", **provenance,
            "deleted_at": "TEXT", "deletion_reason": "TEXT", "previous_status": "TEXT",
            "previous_valid_to": "TEXT",
        })
        add_columns("memory_sources", provenance)
        add_columns("memory_edges", {"closed_by_deletion": "INTEGER NOT NULL DEFAULT 0"})
        self.db.execute("CREATE INDEX IF NOT EXISTS node_fact_key ON memory_nodes(fact_key,status)")
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS chat_open_loops (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_key TEXT NOT NULL UNIQUE,
                topic TEXT NOT NULL,
                summary TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'event',
                status TEXT NOT NULL DEFAULT 'open',
                sensitivity TEXT NOT NULL DEFAULT 'normal',
                source_conversation_id TEXT NOT NULL DEFAULT '',
                source_message_id INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                follow_up_after TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_asked_at TEXT,
                ask_count INTEGER NOT NULL DEFAULT 0,
                resolution_note TEXT NOT NULL DEFAULT ''
            )
        """)
        self.db.execute("CREATE INDEX IF NOT EXISTS chat_open_loops_due "
                        "ON chat_open_loops(status,updated_at DESC)")
        self.db.execute("UPDATE memory_nodes SET fact_key='legacy:'||fingerprint WHERE trim(fact_key)=''")
        if "fact_key" not in {r['name'] for r in self.db.execute("PRAGMA table_info(memory_suppressions)")}:
            # A single fingerprint may occur under several independent fact keys.
            self.db.execute("ALTER TABLE memory_suppressions RENAME TO legacy_suppressions")
            self.db.execute("""CREATE TABLE memory_suppressions (
                fingerprint TEXT NOT NULL, label TEXT NOT NULL, reason TEXT NOT NULL,
                created_at TEXT NOT NULL, fact_key TEXT NOT NULL DEFAULT '', PRIMARY KEY(fingerprint,fact_key))""")
            self.db.execute("""INSERT OR IGNORE INTO memory_suppressions
                SELECT s.fingerprint,s.label,s.reason,s.created_at,coalesce(n.fact_key,'')
                FROM legacy_suppressions s LEFT JOIN memory_nodes n
                ON n.fingerprint=s.fingerprint AND n.status='deleted'""")
            self.db.execute("DROP TABLE legacy_suppressions")
        self.db.execute("CREATE INDEX IF NOT EXISTS suppression_key ON memory_suppressions(fact_key)")
        self.db.execute("CREATE INDEX IF NOT EXISTS suppression_label ON memory_suppressions(label COLLATE NOCASE)")
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='node_current_fact'").fetchone():
            self._migrate_lifecycle()
            self.db.execute("CREATE UNIQUE INDEX node_current_fact ON memory_nodes(fact_key) "
                            "WHERE fact_key<>'' AND status IN ('active','dormant')")

    def _migrate_lifecycle(self):
        # updated_at also changes on recall; it is not evidence of user confirmation.
        self.db.execute("UPDATE memory_nodes SET confidence=min(1,max(0,confidence))")
        self.db.execute("""UPDATE memory_nodes SET deleted_at=updated_at,previous_status='active',
            previous_valid_to=CASE WHEN node_type='state' THEN strftime('%Y-%m-%dT%H:%M:%fZ',valid_from,?) END,
            deletion_reason=coalesce((SELECT reason FROM memory_suppressions s
                WHERE s.fingerprint=memory_nodes.fingerprint AND s.fact_key=memory_nodes.fact_key),'user_deleted')
            WHERE status='deleted' AND deleted_at IS NULL""", (f'+{STATE_TTL.days} days',))
        self.db.execute("""UPDATE memory_nodes SET valid_to=strftime('%Y-%m-%dT%H:%M:%fZ',valid_from,?)
            WHERE node_type='state' AND valid_to IS NULL AND status IN ('active','dormant','conflict')""",
            (f'+{STATE_TTL.days} days',))
        for row in self.db.execute("SELECT * FROM memory_nodes WHERE review_state='rejected' "
                                   "AND deletion_reason IS NOT 'user_rejected'").fetchall():
            self._delete_node(row, True, "user_rejected", row["updated_at"])
        # Older reviews only closed the original parent, leaving accepted siblings live.
        duplicates = self.db.execute("""SELECT * FROM (
            SELECT id,valid_from,lag(valid_from) OVER (PARTITION BY fact_key ORDER BY review_state='accepted' DESC,
                julianday(valid_from) DESC,id DESC) AS next_start FROM memory_nodes WHERE status IN ('active','dormant')
            ) WHERE next_start IS NOT NULL""").fetchall()
        now = utc_now()
        for row in duplicates:
            self._retire(row["id"], max(row["valid_from"], row["next_start"], key=parse_iso), now)
        self.db.execute("DELETE FROM memory_nodes_fts")
        for row in self.db.execute("SELECT id,label,summary,aliases_json FROM memory_nodes "
                                   "WHERE status IN ('active','dormant')"):
            self._insert_tokens(decode_row(row))

    def close(self):
        self.db.close()

    @staticmethod
    def normalize_fact_key(value: str) -> str:
        text = unicodedata.normalize("NFKC", value).casefold()
        return "-".join(re.findall(r"[^\W_]+", text))

    @staticmethod
    def _moment(now=None):
        if now is None:
            return parse_iso(utc_now())
        return parse_iso(now if isinstance(now, str) else now.isoformat())

    @staticmethod
    def _stamp(moment) -> str:
        return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _write_transaction(self):
        # The extraction claim, graph, follow-ups and cursor must commit together.
        return nullcontext() if self.db.in_transaction else transaction(self.db)

    def upsert_open_loop(
        self, *, topic, summary, category="event", conversation_id="", message_id=0,
        follow_up_after_hours=0.5, ttl_days=14, sensitivity="normal", now=None,
    ) -> int | None:
        if not isinstance(topic, str) or not isinstance(summary, str):
            return None
        topic, summary = " ".join(topic.split()), " ".join(summary.split())
        key = self.normalize_fact_key(topic)
        if not key or not summary or len(topic) > 120 or len(summary) > 500:
            return None
        if sensitivity not in ("normal", "sensitive") or _OPEN_LOOP_PRIVATE.search(f"{topic}\n{summary}"):
            return None
        if category not in ("plan", "worry", "event", "health_mood", "goal"):
            raise ValueError("未完事项类别无效。")
        hours, days = float(follow_up_after_hours), float(ttl_days)
        if not math.isfinite(hours) or hours < 0 or not math.isfinite(days) or days <= 0:
            raise ValueError("未完事项的跟进间隔或有效期无效。")
        moment = self._moment(now)
        stamp = self._stamp(moment)
        expires = self._stamp(moment + timedelta(days=days))
        follow_up = self._stamp(moment + timedelta(hours=hours))
        source_id = int(message_id) if str(message_id).isdecimal() else 0
        with self._write_transaction():
            if self.db.execute('SELECT 1 FROM memory_suppressions WHERE label=? COLLATE NOCASE', (topic,)).fetchone():
                return None
            old = self.db.execute("SELECT * FROM chat_open_loops WHERE topic_key=?", (key,)).fetchone()
            # An explicit close must survive backfill and late extraction jobs.
            if old and old['status'] == 'closed':
                return None
            continuing = old and old["status"] == "open" and old["expires_at"] > stamp
            if continuing and old["sensitivity"] == "sensitive":
                sensitivity = "sensitive"
            fields = (topic, summary, category, sensitivity, conversation_id or "", source_id,
                      stamp, follow_up, expires)
            if old:
                self.db.execute(
                    "UPDATE chat_open_loops SET topic=?,summary=?,category=?,sensitivity=?,"
                    "source_conversation_id=?,source_message_id=?,updated_at=?,follow_up_after=?,expires_at=?,"
                    "status='open',resolution_note='',created_at=?,ask_count=?,last_asked_at=? WHERE id=?",
                    (*fields, old["created_at"] if continuing else stamp, old["ask_count"] if continuing else 0,
                     old["last_asked_at"] if continuing else None, old["id"]),
                )
                return old["id"]
            return self.db.execute(
                "INSERT INTO chat_open_loops(topic,summary,category,sensitivity,source_conversation_id,"
                "source_message_id,updated_at,follow_up_after,expires_at,topic_key,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*fields, key, stamp),
            ).lastrowid

    def resolve_open_loop(self, topic_or_key: str, *, resolution_note: str = "", now=None) -> int:
        key = self.normalize_fact_key(topic_or_key) if isinstance(topic_or_key, str) else ""
        if not key:
            return 0
        note = " ".join(str(resolution_note or "").split())
        stamp = self._stamp(self._moment(now))
        with self._write_transaction():
            return self.db.execute(
                "UPDATE chat_open_loops SET status='resolved',resolution_note=?,updated_at=? "
                "WHERE status='open' AND expires_at>? AND (topic_key=? OR instr(topic_key,?)>0)",
                ("" if _OPEN_LOOP_PRIVATE.search(note) else note[:500], stamp, stamp, key, key),
            ).rowcount

    def due_open_loops(self, *, current_conversation_id: str = "", limit: int = 2,
                       cooldown_hours: float = 6.0, now=None) -> list[dict]:
        moment = self._moment(now)
        stamp = self._stamp(moment)
        cooldown = self._stamp(moment - timedelta(hours=cooldown_hours))
        with self._write_transaction():
            self.db.execute("UPDATE chat_open_loops SET status='expired' WHERE status='open' AND expires_at<=?",
                            (stamp,))
            return [dict(row) for row in self.db.execute(
                "SELECT * FROM chat_open_loops WHERE status='open' AND sensitivity='normal' AND ask_count<3 "
                "AND (source_conversation_id!=? OR follow_up_after<=?) "
                "AND (last_asked_at IS NULL OR last_asked_at<=?) ORDER BY updated_at DESC,id DESC LIMIT ?",
                (current_conversation_id, stamp, cooldown, max(0, limit)),
            )]

    def mark_open_loops_followed_up(self, loop_ids: list[int], *, now=None) -> None:
        if not loop_ids:
            return
        stamp = self._stamp(self._moment(now))
        with self._write_transaction():
            self.db.execute(
                "UPDATE chat_open_loops SET last_asked_at=?,ask_count=ask_count+1 "
                f"WHERE status='open' AND expires_at>? AND id IN ({','.join('?' for _ in loop_ids)})",
                (stamp, stamp, *loop_ids),
            )

    def recent_episodic_memories(self, *, limit: int = 3, days: int = 14, now=None) -> list[dict]:
        moment = self._moment(now)
        cutoff = self._stamp(moment - timedelta(days=days))
        return [decode_row(row) for row in self.db.execute(
            "SELECT * FROM memory_nodes WHERE node_type IN ('event','commitment','state') "
            "AND status='active' AND review_state='accepted' AND sensitivity='normal' "
            "AND julianday(valid_from) BETWEEN julianday(?) AND julianday(?) "
            "AND (valid_to IS NULL OR julianday(valid_to)>julianday(?)) "
            "ORDER BY valid_from DESC,id DESC LIMIT ?",
            (cutoff, self._stamp(moment), self._stamp(moment), max(0, limit)),
        )]

    @staticmethod
    def format_relative_time(iso_ts: str, *, now=None) -> str:
        moment = ChatMemoryNetwork._moment(now)
        past = parse_iso(iso_ts)
        days = (moment.astimezone().date() - past.astimezone().date()).days
        if days <= 0:
            return "刚刚" if moment - past < timedelta(hours=1) else "几小时前"
        if days == 1:
            return "昨天"
        if days < 7:
            return f"{days}天前"
        return "上周" if days < 14 else "更早以前"

    def render_continuity_context(self, open_loops, recent_episodes, *, now=None, budget=360) -> str:
        note = "仅在话题自然衔接时顺口关心；不要打断紧急或技术问题，不重复追问同一件事。"
        lines = []
        seen = set()
        for item in [*open_loops, *recent_episodes]:
            label = item.get("topic") or item["label"]
            if label in seen or item.get("sensitivity", "normal") != "normal":
                continue
            seen.add(label)
            when = self.format_relative_time(item.get("valid_from") or item["updated_at"], now=now)
            if "topic" in item:
                tag = "（可顺口关心进展）"
            elif item.get("epistemic_type") == "inferred":
                tag = "（推断，不能当作已确认经历）"
            else:
                tag = "（近期经历，仅作背景）"
            summary = " ".join(item["summary"].split())
            if len(summary) > 110:
                summary = summary[:109] + "…"
            lines.append(_sanitize_untrusted(f"- [{when}] {label}：{summary}{tag}"))
        remaining = budget - estimate_tokens("\n" + note)
        if not lines or remaining < 12:
            return ""
        body = pack_within_budget([("近期牵挂与未完话题", "\n".join(lines), 0)], remaining)
        return body + "\n" + note

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def get_node(self, node_id: int) -> dict:
        row = self.db.execute("SELECT * FROM memory_nodes WHERE id=?", (node_id,)).fetchone()
        if row is None:
            raise ValueError("记忆节点不存在。")
        return decode_row(row)

    def _index(self, node: dict):
        self.db.execute("DELETE FROM memory_nodes_fts WHERE node_id=?", (node["id"],))
        if node["status"] in {"active", "dormant"}:
            self._insert_tokens(node)

    def _insert_tokens(self, node):
        tokens = tokenize_for_fts(" ".join([node["label"], node["summary"], *node["aliases"]]))
        self.db.execute("INSERT INTO memory_nodes_fts(node_id,tokens) VALUES (?,?)", (node["id"], tokens))

    def _source(self, kind, target_id, conversation_id, message_id, quote_excerpt,
                extraction_source="", extractor_version=""):
        if conversation_id or message_id is not None or quote_excerpt:
            self.db.execute(
                "INSERT OR IGNORE INTO memory_sources "
                "(target_kind,target_id,conversation_id,message_id,quote_excerpt,created_at,"
                "extraction_source,extractor_version) VALUES (?,?,?,?,?,?,?,?)",
                (kind, target_id, conversation_id, str(message_id) if message_id is not None else "",
                 quote_excerpt[:500], utc_now(), extraction_source, extractor_version),
            )

    def _current(self, fact_key):
        row = self.db.execute("SELECT * FROM memory_nodes WHERE fact_key=? "
                              "AND status IN ('active','dormant')", (fact_key,)).fetchone()
        return decode_row(row) if row else None

    def _retire(self, node_id, valid_to, now):
        # A later edit cannot extend the historical lifetime of an expired fact.
        closed = self.db.execute(
            "UPDATE memory_nodes SET status='superseded',updated_at=?,"
            "valid_to=CASE WHEN julianday(valid_to)<julianday(?) THEN valid_to ELSE ? END "
            "WHERE id=? RETURNING valid_to", (now, valid_to, valid_to, node_id),
        ).fetchone()
        self._close_edges(node_id, closed["valid_to"], now)
        self.db.execute("DELETE FROM memory_nodes_fts WHERE node_id=?", (node_id,))

    @staticmethod
    def _validate_weights(*, confidence=None, strength=None, activation=None, decay_rate=None, pinned=None):
        for name, value, lower in (("confidence", confidence, 0), ("strength", strength, 0.1),
                                   ("activation", activation, 0)):
            if value is not None and (not math.isfinite(value) or not lower <= value <= 1):
                raise ValueError(f"{name} 超出范围。")
        if decay_rate is not None and (not math.isfinite(decay_rate) or decay_rate < 0):
            raise ValueError("decay_rate 必须为非负有限数。")
        if pinned is not None and pinned not in (True, False):
            raise ValueError("pinned 必须为布尔值。")

    def upsert_node(
        self, node_type: str, label: str, summary: str = "", *,
        node_id: int | None = None, aliases=None, epistemic_type: str = "explicit",
        strength: float | None = None, activation: float | None = None,
        decay_rate: float | None = None, pinned: bool | None = None,
        valid_from: str | None = None, source: str | None = None,
        conversation_id: str = "", message_id=None, quote_excerpt: str = "",
        fact_key: str | None = None, confidence: float | None = None,
        sensitivity: str = "normal", review_state: str | None = None,
        valid_to: str | None = None, extraction_source: str = "", extractor_version: str = "",
    ) -> dict | None:
        # Older local callers omitted both source and fact_key when seeding
        # an already effective graph. Explicit auto writes always need review.
        if source is None:
            source = "auto"
            if not fact_key and review_state is None:
                review_state = "accepted"
        with self._write_transaction():
            return self._upsert_node(
                node_type, label, summary, node_id=node_id, aliases=aliases,
                epistemic_type=epistemic_type, strength=strength, activation=activation,
                decay_rate=decay_rate, pinned=pinned, valid_from=valid_from, source=source,
                conversation_id=conversation_id, message_id=message_id, quote_excerpt=quote_excerpt,
                fact_key=fact_key, confidence=confidence, sensitivity=sensitivity,
                review_state=review_state, valid_to=valid_to, extraction_source=extraction_source,
                extractor_version=extractor_version,
            )

    def _upsert_node(
        self, node_type, label, summary, *, node_id=None, aliases=None,
        epistemic_type="explicit", strength=None, activation=None, decay_rate=None, pinned=None,
        valid_from=None, source="auto", conversation_id="", message_id=None, quote_excerpt="",
        supersedes_id=None, force_new=False, fact_key=None, confidence=None,
        sensitivity="normal", review_state=None, valid_to=None, extraction_source="", extractor_version="",
    ):
        if source not in {"auto", "manual", "user_confirmed"}:
            raise ValueError("source 必须为 auto、manual 或 user_confirmed。")
        label = str(label or "").strip()
        summary = str(summary or "").strip()
        if node_type not in HALF_LIVES or not label:
            raise ValueError("记忆类型或标签无效。")
        if len(label) > 120 or len(summary) > 2000:
            raise ValueError("label 或 summary 超过长度上限。")
        if epistemic_type not in {"explicit", "inferred"}:
            raise ValueError("认知类型无效。")
        if sensitivity not in {"normal", "sensitive", "restricted"}:
            raise ValueError("敏感级别必须为 normal、sensitive 或 restricted。")
        self._validate_weights(confidence=confidence, strength=strength, activation=activation,
                               decay_rate=decay_rate, pinned=pinned)
        if review_state is not None and review_state not in {"candidate", "accepted", "rejected"}:
            raise ValueError("review_state 必须为 candidate、accepted 或 rejected。")
        if valid_from is not None:
            valid_from = self._stamp(parse_iso(valid_from))
        if valid_to is not None:
            valid_to = self._stamp(parse_iso(valid_to))
        now = utc_now()
        manual = source != "auto"
        fp = fingerprint(summary or label)
        explicit_key = bool(str(fact_key or "").strip())
        fact_key = str(fact_key or "").strip() or f"{node_type}:{fingerprint(label)}"
        requested_key = fact_key
        if len(fact_key) > 200:
            raise ValueError("fact_key 超过长度上限。")
        if node_id is not None:
            old = self.get_node(node_id)
            if old["status"] not in {"active", "dormant", "conflict"}:
                raise ValueError("历史或删除节点不能直接覆盖，请显式新建。")
            if not explicit_key:
                fact_key = old["fact_key"]
            if fact_key != old["fact_key"] and (not manual or self._current(fact_key)):
                raise ValueError("不能覆盖其他事实键的当前版本。")
        else:
            old = self._current(fact_key)
            if not old:
                # Keep label matching for unkeyed callers and pre-policy databases only.
                row = self.db.execute(
                    "SELECT * FROM memory_nodes WHERE node_type=? AND status IN ('active','dormant') "
                    "AND (label=? COLLATE NOCASE OR fingerprint=?) "
                    "AND (?=0 OR fact_key LIKE 'legacy:%' OR fact_key=?) "
                    "ORDER BY (label=? COLLATE NOCASE) DESC,id DESC LIMIT 1",
                    (node_type, label, fp, explicit_key, f"{node_type}:{fingerprint(label)}", label),
                ).fetchone()
                if row:
                    old = decode_row(row)
                    if not explicit_key or not manual:
                        fact_key = old["fact_key"]
        if not manual and self.db.execute(
            "SELECT 1 FROM memory_suppressions WHERE fingerprint=? OR fact_key IN (?,?) "
            "OR (?=0 AND label=? COLLATE NOCASE) LIMIT 1", (fp, fact_key, requested_key, explicit_key, label),
        ).fetchone():
            return None
        names = string_list(aliases) if aliases is not None else (old["aliases"] if old else [])
        if len(names) > 20 or any(len(name) > 120 for name in names):
            raise ValueError("aliases 数量或长度超过上限。")
        extraction_source = str(extraction_source or (source if manual else "chat"))
        extractor_version = str(extractor_version or "")
        provenance = (conversation_id, message_id, quote_excerpt, extraction_source, extractor_version)
        effective_review = review_state or ("accepted" if manual else "candidate")
        effective_epistemic = "explicit" if manual else epistemic_type
        effective_confidence = confidence if confidence is not None else (
            1.0 if source == "user_confirmed" else (old["confidence"] if old else (0.85 if effective_epistemic == "explicit" else 0.45))
        )
        changed = bool(old and (
            old["node_type"] != node_type or old["label"] != label or old["summary"] != summary
            or old["aliases"] != names or old["epistemic_type"] != effective_epistemic
            or old["fact_key"] != fact_key or old["sensitivity"] != sensitivity
            or (valid_from is not None and valid_from != old["valid_from"])
            or (valid_to is not None and valid_to != old["valid_to"])
        ))
        protected = old and (
            old["confirmed_at"] or old["pinned"] or old["memory_origin"] != "auto"
            or old["status"] == "conflict"
            or (old["review_state"] == "accepted" and (explicit_key or effective_review == "candidate"))
        )
        conflict_with = None
        if manual and old and old["status"] == "conflict" and not changed:
            return self._review_node(old["id"], effective_review)
        if not manual and protected:
            if not changed:
                self._source("node", old["id"], *provenance)
                return {**old, "ignored_auto_update": True}
            conflict_with = old["id"]
            existing = self.db.execute(
                "SELECT * FROM memory_nodes WHERE status='conflict' AND review_state='candidate' "
                "AND fact_key=? AND fingerprint=? ORDER BY id DESC LIMIT 1", (fact_key, fp),
            ).fetchone()
            if existing:
                self._source("node", existing["id"], *provenance)
                return {**decode_row(existing), "conflict_with": conflict_with}
            old = None
            effective_review = "candidate"
            pinned = False

        new_version = bool(old and (changed or force_new))
        start = valid_from or (old["valid_from"] if old and not new_version else now)
        if valid_to is None:
            if old and not new_version:
                valid_to = old["valid_to"]
            elif node_type == "state":
                valid_to = self._stamp(parse_iso(start) + STATE_TTL)
        if valid_to is not None and parse_iso(valid_to) <= parse_iso(start):
            raise ValueError("失效时间必须晚于生效时间。")
        if new_version:
            supersedes_id = old["id"]
            current = self._current(fact_key) if old["status"] == "conflict" else None
            if current and effective_review != "accepted":
                raise ValueError("待审核冲突不能替代当前事实。")
            if any(parse_iso(start) < parse_iso(n["valid_from"]) for n in (old, current) if n):
                raise ValueError("新版本的生效时间不能早于旧版本。")
            self._retire(old["id"], start, now)
            if current:
                self._retire(current["id"], start, now)
        if manual and effective_review == "accepted":
            self.db.execute("DELETE FROM memory_suppressions WHERE fact_key=? OR (fact_key='' AND fingerprint=?)",
                            (fact_key, fp))
        values = {
            "node_type": node_type, "label": label, "summary": summary,
            "aliases_json": json_text(names), "epistemic_type": effective_epistemic,
            "strength": strength if strength is not None else (min(1, old["strength"] + 0.03) if old else (0.5 if effective_review == "accepted" else 0.35)),
            "activation": activation if activation is not None else (old["activation"] if old else 0.5),
            "decay_rate": decay_rate if decay_rate is not None else (
                old["decay_rate"] if old and old["node_type"] == node_type else math.log(2) / HALF_LIVES[node_type]),
            "pinned": int(pinned if pinned is not None else (old["pinned"] if old else False)),
            "status": "conflict" if conflict_with else (old["status"] if old and not new_version else "active"),
            "valid_from": start, "valid_to": valid_to, "updated_at": now,
            "fingerprint": fp, "fact_key": fact_key, "confidence": effective_confidence,
            "sensitivity": sensitivity, "review_state": effective_review, "memory_origin": source,
            "confirmed_at": now if manual and effective_review == "accepted" else None,
            "extraction_source": extraction_source, "extractor_version": extractor_version,
        }
        if old and not new_version:
            node_id = old["id"]
            self.db.execute(
                "UPDATE memory_nodes SET " + ",".join(f"{key}=?" for key in values) + " WHERE id=?",
                (*values.values(), node_id),
            )
        else:
            values.update(supersedes_id=conflict_with or supersedes_id, created_at=now,
                          last_activated_at=now, last_decayed_at=now)
            cursor = self.db.execute(
                f"INSERT INTO memory_nodes ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                tuple(values.values()),
            )
            node_id = cursor.lastrowid
        result = self.get_node(node_id)
        self._source("node", node_id, *provenance)
        if effective_review == "rejected":
            self._delete_node(result, True, "user_rejected", now)
            return self.get_node(node_id)
        self._index(result)
        return {**result, **({"conflict_with": conflict_with} if conflict_with else {})}

    def supersede_node(self, old_id: int, *, summary: str, source: str = "auto", **fields) -> dict | None:
        if "node_id" in fields:
            raise ValueError("演化必须创建新节点，不能指定 node_id。")
        with transaction(self.db):
            old = self.get_node(old_id)
            if old["status"] not in {"active", "dormant"}:
                raise ValueError("只有有效或休眠节点可以演化。")
            if source == "auto" and old["memory_origin"] == "auto" and not old["extractor_version"]:
                fields.setdefault("review_state", old["review_state"])
            return self._upsert_node(
                fields.pop("node_type", old["node_type"]), fields.pop("label", old["label"]),
                summary, node_id=old_id, source=source, force_new=True, **fields,
            )

    def upsert_edge(
        self, source_id: int, target_id: int, relation: str, *, weight: float = 0.5,
        valid_from: str | None = None, conversation_id: str = "", message_id=None,
        quote_excerpt: str = "", extraction_source: str = "", extractor_version: str = "",
    ) -> dict:
        if not relation.strip() or source_id == target_id:
            raise ValueError("边需要不同的端点和非空关系。")
        if not math.isfinite(weight) or not 0.1 <= weight <= 1:
            raise ValueError("边权必须在 0.1–1.0。")
        now = utc_now()
        valid_from = parse_iso(valid_from or now).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        with self._write_transaction():
            for key in (source_id, target_id):
                if self.get_node(key)["status"] not in {"active", "dormant"}:
                    raise ValueError("边端点必须是有效或休眠节点。")
            self.db.execute(
                "INSERT INTO memory_edges "
                "(source_id,target_id,relation,weight,status,valid_from,created_at,updated_at) "
                "VALUES (?,?,?,?,'active',?,?,?) "
                "ON CONFLICT(source_id,target_id,relation) DO UPDATE SET "
                "weight=min(1.0,max(memory_edges.weight,excluded.weight)+0.03), "
                "status='active',valid_from=CASE WHEN memory_edges.status != 'active' "
                "THEN excluded.valid_from ELSE memory_edges.valid_from END,"
                "valid_to=NULL,closed_by_deletion=0,updated_at=excluded.updated_at",
                (source_id, target_id, relation.strip(), weight, valid_from, now, now),
            )
            result = dict(self.db.execute(
                "SELECT * FROM memory_edges WHERE source_id=? AND target_id=? AND relation=?",
                (source_id, target_id, relation.strip()),
            ).fetchone())
            self._source("edge", result["id"], conversation_id, message_id, quote_excerpt,
                         extraction_source, extractor_version)
            return result

    def _interaction_preferences(self, always):
        # A relationship describes communication preferences only. Several
        # independent days of matching user statements can raise its priority;
        # recalls, pins, guesses and desktop observations cannot.
        ids = {n["id"] for n in always if n["node_type"] == "relationship"
               and n["confirmed_at"] and n["epistemic_type"] == "explicit"}
        if not ids:
            return set()
        return {row[0] for row in self.db.execute("""
            SELECT target_id FROM memory_sources
            WHERE target_kind='node' AND extraction_source='chat' AND message_id<>''
            GROUP BY target_id HAVING count(DISTINCT date(created_at))>=3
            AND count(DISTINCT conversation_id||':'||message_id)>=3
        """) if row[0] in ids}

    @staticmethod
    def _relevance(node, now, intent=""):
        # Confidence calibrates the default explicit fact (0.85); a deliberate
        # confirmation is independent of both the extraction score and pinning.
        days = max(0, (parse_iso(now) - parse_iso(node["last_activated_at"])).total_seconds() / 86400)
        freshness = 1 if node["pinned"] else max(0.15, math.exp(-node["decay_rate"] * days))
        trust = 1 + 0.5 * (node["confidence"] - 0.85)
        if node.get("confirmed_at") or node["memory_origin"] in {"manual", "user_confirmed"}:
            trust *= 1.25
        favored = {
            "recall_query": ("event", "commitment"),
            "emotional_vent": ("relationship", "event", "state"),
            "correction": ("core_profile", "relationship"),
            "casual_chat": ("relationship", "core_profile"),
        }
        if node["node_type"] in favored.get(intent, ()):
            trust *= 1.2
        return node["strength"] * TYPE_WEIGHTS[node["node_type"]] * freshness * trust

    def recall(
        self, query: str, *, conversation_id: str = "", top_k: int = 8,
        hops: int = 2, decay: float = 0.55, reinforce: bool = True, intent: str = "",
    ) -> dict:
        if top_k < 1 or not 0 <= hops <= 6 or not math.isfinite(decay) or not 0 <= decay <= 1:
            raise ValueError("top_k 必须为正数，hops 为 0–6，decay 为 0–1。")
        # A read preview uses a deferred snapshot and never acquires a writer lock.
        if reinforce:
            with transaction(self.db):
                return self._recall(query, conversation_id, top_k, hops, decay, True, intent)
        with self.db:
            self.db.execute("BEGIN")
            return self._recall(query, conversation_id, top_k, hops, decay, False, intent)

    def _recall(self, query, conversation_id, top_k, hops, decay, reinforce, intent):
        now = utc_now()
        # Automatic injection and model tools only see normal records. Explicit
        # local previews can search accepted sensitive facts, never restricted ones.
        policy = ("n.review_state='accepted' AND julianday(n.valid_from)<=julianday(?) "
                  "AND (n.valid_to IS NULL OR julianday(n.valid_to)>julianday(?)) AND "
                  + ("n.sensitivity='normal'" if intent else "n.sensitivity!='restricted'"))
        edge_policy = ("status='active' AND julianday(valid_from)<=julianday(?) "
                       "AND (valid_to IS NULL OR julianday(valid_to)>julianday(?))")
        # Expand a few common questions whose wording rarely occurs in the
        # saved fact itself, without changing ordinary free-text search.
        terms = [query]
        if intent in ("recall_query", "correction", "search"):
            for pattern, aliases in (
                (r"住哪|住在哪|搬到|搬家|定居", "住址 常住城市 居住地 所在地"),
                (r"叫什么|怎么称呼|叫我|名字", "称呼 昵称 姓名"),
                (r"爱吃|忌口|不吃|口味", "口味 饮食 忌口"),
            ):
                if re.search(pattern, query):
                    terms.append(aliases)
        match = build_fts_query(" ".join(terms)) if intent != "knowledge_or_task" else ""
        seeds = []
        if match:
            seeds = [decode_row(row) for row in self.db.execute(
                "SELECT n.* FROM memory_nodes_fts JOIN memory_nodes n ON n.id=memory_nodes_fts.node_id "
                f"WHERE memory_nodes_fts MATCH ? AND n.status IN ('active','dormant') AND {policy} "
                "ORDER BY bm25(memory_nodes_fts),n.id LIMIT ?", (match, now, now, top_k * 3),
            )]
        previous = set()
        if conversation_id and intent in ("casual_chat", "greeting_or_return"):
            last = self.db.execute(
                "SELECT activated_nodes_json FROM activation_traces WHERE conversation_id=? ORDER BY id DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if last:
                previous = {item["id"] for item in decode_row(last)["activated_nodes"]}
        topic = query.casefold()
        scores = {}
        for rank, node in enumerate(seeds):
            value = self._relevance(node, now, intent) / (1 + rank * 0.1)
            if any(term.casefold() in topic for term in (node["label"], *node["aliases"]) if term):
                value *= 1.3
            elif node["id"] in previous:
                value *= 0.8
            scores[node["id"]] = value
        if len(seeds) > top_k:
            keep = set(sorted(scores, key=scores.get, reverse=True)[:top_k])
            seeds = [node for node in seeds if node["id"] in keep]
            scores = {key: score for key, score in scores.items() if key in keep}
        nodes = {node["id"]: node for node in seeds}
        frontier = dict(scores)
        visited = set(frontier)
        traversed = {}
        for _hop in range(hops):
            next_frontier = {}
            adjacent = {key: [] for key in frontier}
            frontier_ids = list(frontier)
            for start in range(0, len(frontier_ids), 400):
                batch = frontier_ids[start:start + 400]
                batch_ids = set(batch)
                placeholders = ",".join("?" for _ in batch)
                for row in self.db.execute(
                    f"SELECT * FROM memory_edges WHERE {edge_policy} "
                    f"AND (source_id IN ({placeholders}) OR target_id IN ({placeholders}))",
                    (now, now, *batch, *batch),
                ):
                    edge = dict(row)
                    for key in (edge["source_id"], edge["target_id"]):
                        if key in batch_ids:
                            adjacent[key].append(edge)
            missing = list(dict.fromkeys(
                key for edges in adjacent.values() for edge in edges
                for key in (edge["source_id"], edge["target_id"])
                if key not in visited and key not in nodes
            ))
            for start in range(0, len(missing), 400):
                batch = missing[start:start + 400]
                placeholders = ",".join("?" for _ in batch)
                for row in self.db.execute(
                    f"SELECT n.* FROM memory_nodes n WHERE n.id IN ({placeholders}) AND {policy}", (*batch, now, now),
                ):
                    nodes[row["id"]] = decode_row(row)
            for source_id, energy in frontier.items():
                # Preserve the old source-index then target-index traversal order.
                ordered = sorted(adjacent[source_id], key=lambda edge: (
                    (0, edge["target_id"], edge["relation"]) if edge["source_id"] == source_id
                    else (1, edge["id"], "")
                ))
                for edge in ordered:
                    forward = edge["source_id"] == source_id
                    target_id = edge["target_id"] if forward else edge["source_id"]
                    if target_id in visited:
                        continue
                    node = nodes.get(target_id)
                    if node is None or node["status"] != "active":
                        continue
                    amount = energy * decay * edge["weight"] * (1 if forward else 0.85)
                    amount *= self._relevance(node, now, intent)
                    if amount <= 0:
                        continue
                    nodes[target_id] = node
                    next_frontier[target_id] = next_frontier.get(target_id, 0) + amount
                    traversed[edge["id"]] = edge
            scores.update(next_frontier)
            visited.update(next_frontier)
            frontier = next_frontier
            if not frontier:
                break
        ids = sorted(scores, key=lambda key: (-scores[key], key))[:top_k]
        selected = set(ids)
        edges = []
        for start in range(0, len(ids), 400):
            batch = ids[start:start + 400]
            placeholders = ",".join("?" for _ in batch)
            edges.extend(dict(row) for row in self.db.execute(
                f"SELECT * FROM memory_edges WHERE {edge_policy} "
                f"AND source_id IN ({placeholders})", (now, now, *batch),
            ) if row["target_id"] in selected)
        edges.sort(key=lambda edge: edge["id"])
        trace = {
            "id": None, "conversation_id": conversation_id, "query_text": query,
            "seed_ids": [node["id"] for node in seeds],
            "activated_nodes": [{"id": key, "score": scores[key]} for key in ids],
            "traversed_edges": list(traversed), "created_at": now,
        }
        if reinforce:
            for start in range(0, len(ids), 400):
                batch = ids[start:start + 400]
                values = ",".join("(?,?)" for _ in batch)
                parameters = [value for key in batch for value in (key, min(1, scores[key]))]
                for row in self.db.execute(
                    f"WITH scores(id,activation) AS (VALUES {values}) "
                    "UPDATE memory_nodes SET strength=min(1.0,strength+0.02),"
                    "activation=scores.activation,"
                    "status='active',last_activated_at=?,last_decayed_at=?,updated_at=? "
                    "FROM scores WHERE memory_nodes.id=scores.id RETURNING *",
                    (*parameters, now, now, now),
                ):
                    nodes[row["id"]] = decode_row(row)
            for start in range(0, len(edges), 400):
                batch = {edge["id"]: edge for edge in edges[start:start + 400]}
                placeholders = ",".join("?" for _ in batch)
                for row in self.db.execute(
                    "UPDATE memory_edges SET weight=min(1.0,weight+0.01),"
                    "co_activation_count=co_activation_count+1,updated_at=? "
                    f"WHERE id IN ({placeholders}) RETURNING *", (now, *batch),
                ):
                    batch[row["id"]].update(row)
            cursor = self.db.execute(
                "INSERT INTO activation_traces "
                "(conversation_id,query_text,seed_ids_json,activated_nodes_json,traversed_edges_json,created_at) "
                "VALUES (?,?,?,?,?,?)",
                (conversation_id, query, json_text(trace["seed_ids"]), json_text(trace["activated_nodes"]),
                 json_text(trace["traversed_edges"]), now),
            )
            trace["id"] = cursor.lastrowid
            self.db.execute(
                "DELETE FROM activation_traces WHERE id < ("
                "SELECT id FROM activation_traces ORDER BY id DESC LIMIT 1 OFFSET ?)",
                (MAX_ACTIVATION_TRACES - 1,),
            )
        always = []
        if intent not in {"knowledge_or_task", "search"}:
            always = [decode_row(row) for row in self.db.execute(
                f"SELECT n.* FROM memory_nodes n WHERE n.status='active' AND {policy} "
                "AND n.sensitivity='normal' AND (pinned=1 OR node_type IN ('core_profile','relationship')) "
                "ORDER BY pinned DESC, id", (now, now),
            )]
            if intent:
                stable = self._interaction_preferences(always)
                for node in always:
                    if node["id"] in stable:
                        node["stable_preference"] = True
                always.sort(key=lambda n: (n["pinned"], n["id"] in selected, n["id"] in stable,
                                           self._relevance(n, now, intent)), reverse=True)
                always = always[:min(top_k, 5)]
        return {
            "pinned": always, "nodes": [{**nodes[key], "score": scores[key]} for key in ids],
            "edges": edges, "trace": trace,
        }

    def apply_decay(self, now=None, *, min_interval_days: float = 0.0) -> dict:
        moment = parse_iso(now) if isinstance(now, str) else (now or parse_iso(utc_now()))
        moment = parse_iso(moment.isoformat())
        stamp = moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        threshold = max(0.0, float(min_interval_days))
        rows = self.db.execute(
            "SELECT * FROM memory_nodes WHERE pinned=0 AND status IN ('active','dormant')"
        ).fetchall()
        updates = []
        changed, dormant = [], []
        for row in rows:
            node = dict(row)
            days = (moment - parse_iso(node["last_decayed_at"])).total_seconds() / 86400
            if days <= threshold:
                continue
            factor = math.exp(-node["decay_rate"] * days)
            strength = max(0.1, node["strength"] * factor)
            status = "dormant" if strength < 0.15 else node["status"]
            updates.append((strength, node["activation"] * factor, status, stamp, stamp, node["id"]))
            changed.append(node["id"])
            if status == "dormant" and node["status"] != "dormant":
                dormant.append(node["id"])
        if updates:
            with transaction(self.db):
                self.db.executemany(
                    "UPDATE memory_nodes SET strength=?,activation=?,status=?,last_decayed_at=?,"
                    "updated_at=? WHERE id=?",
                    updates,
                )
        return {"changed": changed, "dormant": dormant}

    def render_context(self, recall_result: dict, *, max_tokens: int = 1600) -> str:
        if estimate_tokens(REFERENCE_NOTICE) > max_tokens:
            raise ValueError("预算不足以保留长期记忆的实时查询提示。")
        sections, seen = [], {}
        for title, key, priority in (("常驻记忆", "pinned", 0), ("关联记忆", "nodes", 1)):
            lines = []
            for node in recall_result.get(key, []):
                if node["id"] in seen:
                    continue
                label = _sanitize_untrusted(node["label"])
                summary = _sanitize_untrusted(node["summary"])
                seen[node["id"]] = label
                if node.get("stable_preference"):
                    epistemic = "用户已确认的稳定互动偏好，仅影响表达，以当下要求为准"
                elif node.get("confirmed_at"):
                    epistemic = "用户已确认"
                elif node.get("extraction_source") == "companion_observation":
                    epistemic = "桌宠观察，未经用户确认"
                elif node.get("memory_origin") == "legacy":
                    epistemic = "历史推断" if node["epistemic_type"] == "inferred" else "历史记录"
                else:
                    epistemic = "明确" if node["epistemic_type"] == "explicit" else "推断"
                lines.append(f"[{epistemic}] {label}\uff1a{summary}")
            sections.append((title, "\n".join(lines), priority))
        relations = [
            f"{seen[edge['source_id']]} --[{_sanitize_untrusted(edge['relation'])}]--> "
            f"{seen[edge['target_id']]}"
            for edge in recall_result.get("edges", [])
            if edge["status"] == "active" and edge["source_id"] in seen and edge["target_id"] in seen
        ]
        sections.append(("关联关系", "\n".join(relations), 2))
        budget = max_tokens - estimate_tokens("\n\n" + REFERENCE_NOTICE)
        body = pack_within_budget(sections, max(0, budget))
        return (body + "\n\n" if body else "") + REFERENCE_NOTICE

    def edit_node(self, node_id: int, **changes) -> dict:
        weights = {"strength", "activation", "decay_rate", "pinned", "confidence"}
        allowed = weights | {"node_type", "label", "summary", "aliases", "epistemic_type",
                             "valid_from", "valid_to", "fact_key", "sensitivity", "review_state"}
        if changes.keys() - allowed:
            raise ValueError("不支持的节点编辑字段。")
        with transaction(self.db):
            old = self.get_node(node_id)
            if old["status"] in {"superseded", "deleted"}:
                raise ValueError("历史或删除节点不能直接编辑。")
            changes = {k: v for k, v in changes.items() if v != old[k]}
            if changes.keys() <= weights | {"review_state"}:
                state = changes.pop("review_state", None)
                if changes:
                    self._validate_weights(**changes)
                    if None in changes.values():
                        raise ValueError("权重和置顶标记不能为空。")
                    assignments = ",".join(f"{key}=?" for key in changes)
                    self.db.execute(f"UPDATE memory_nodes SET {assignments},updated_at=? WHERE id=?",
                                    (*changes.values(), utc_now(), node_id))
                if state is not None:
                    return self._review_node(node_id, state)
                return self.get_node(node_id)
            fields = {key: old[key] for key in allowed - {"valid_from", "valid_to", "review_state"}}
            fields.update(changes)
            return self._upsert_node(node_id=node_id, source="manual", **fields)

    def pin_node(self, node_id: int, pinned: bool = True) -> dict:
        return self.edit_node(node_id, pinned=pinned)

    def review_node(self, node_id: int, state: str) -> dict:
        """Accept or reject an extracted candidate without rewriting its value."""
        with transaction(self.db):
            return self._review_node(node_id, state)

    def _review_node(self, node_id, state):
        if state not in {"candidate", "accepted", "rejected"}:
            raise ValueError("review state 无效。")
        node = self.get_node(node_id)
        if node["status"] in {"deleted", "superseded"}:
            raise ValueError("历史或已删除节点不能审核。")
        now = utc_now()
        if state == "rejected":
            self._delete_node(node, True, "user_rejected", now)
            return self.get_node(node_id)
        status, parent, start = node["status"], node["supersedes_id"], node["valid_from"]
        if state == "accepted" and node["valid_to"] and parse_iso(node["valid_to"]) <= parse_iso(now):
            raise ValueError("候选记忆已经过期，请核对并编辑后再保存。")
        if state == "accepted" and status == "conflict":
            # A sibling may have won since extraction. Never retire a stale parent.
            current = self._current(node["fact_key"])
            start = self._stamp(max(parse_iso(now), parse_iso(start)))
            if current:
                if parse_iso(start) < parse_iso(current["valid_from"]):
                    raise ValueError("新版本的生效时间不能早于旧版本。")
                parent = current["id"]
                self._retire(parent, start, now)
            status = "active"
        confirmed_at = (node["confirmed_at"] or now) if state == "accepted" else None
        self.db.execute(
            "UPDATE memory_nodes SET review_state=?,status=?,confirmed_at=?,supersedes_id=?,"
            "valid_from=?,updated_at=? WHERE id=?",
            (state, status, confirmed_at, parent, start, now, node_id),
        )
        updated = self.get_node(node_id)
        self._index(updated)
        return updated

    def accept_node(self, node_id: int) -> dict:
        return self.review_node(node_id, "accepted")

    def reject_node(self, node_id: int) -> dict:
        return self.review_node(node_id, "rejected")

    def _close_edges(self, node_id, valid_to, now, *, restorable=False):
        self.db.execute(
            "UPDATE memory_edges SET status='deleted',valid_to=?,updated_at=?,closed_by_deletion=? "
            "WHERE status='active' AND (source_id=? OR target_id=?)",
            (valid_to, now, int(restorable), node_id, node_id),
        )

    def delete_node(self, node_id: int, suppress: bool = True, *, reason: str = "user_deleted"):
        with self._write_transaction():
            node = self.get_node(node_id)
            if node["status"] == "superseded":
                raise ValueError("不能删除已被替代的历史版本。")
            if node["status"] != "deleted":
                self._delete_node(node, suppress, reason, utc_now())

    def _delete_node(self, node, suppress, reason, now):
        rejected = reason == "user_rejected"
        self.db.execute(
            "UPDATE memory_nodes SET previous_status=status,previous_valid_to=valid_to,status='deleted',"
            "review_state=?,valid_to=?,updated_at=?,deleted_at=?,deletion_reason=? WHERE id=?",
            ("rejected" if rejected else node["review_state"], now, now, now, reason, node["id"]),
        )
        self._close_edges(node["id"], now, now, restorable=reason == "user_deleted")
        if reason == 'user_deleted':
            self.db.execute("UPDATE chat_open_loops SET status='closed',updated_at=? WHERE status='open' AND "
                            "(topic_key=? OR (source_message_id>0 AND EXISTS (SELECT 1 FROM memory_sources s "
                            "WHERE s.target_kind='node' AND s.target_id=? AND s.conversation_id=source_conversation_id "
                            "AND s.message_id=CAST(source_message_id AS TEXT))))",
                            (now, self.normalize_fact_key(node['label']), node['id']))
        self.db.execute("DELETE FROM memory_nodes_fts WHERE node_id=?", (node["id"],))
        if suppress:
            self.db.execute(
                "INSERT OR REPLACE INTO memory_suppressions(fingerprint,label,reason,created_at,fact_key) "
                "VALUES (?,?,?,?,?)", (node["fingerprint"], node["label"], reason, now, node["fact_key"]),
            )

    def restore_node(self, node_id: int) -> dict:
        """Undo a user deletion without approving a candidate or displacing a newer fact."""
        with self._write_transaction():
            node = self.get_node(node_id)
            if node["status"] != "deleted" or node["deletion_reason"] != "user_deleted":
                raise ValueError("只能恢复用户删除的记忆。")
            current = self._current(node["fact_key"])
            status = "conflict" if current else node["previous_status"]
            review = "candidate" if status == "conflict" else node["review_state"]
            parent = current["id"] if current else node["supersedes_id"]
            now = utc_now()
            self.db.execute(
                "UPDATE memory_nodes SET status=?,review_state=?,supersedes_id=?,valid_to=previous_valid_to,"
                "confirmed_at=CASE WHEN ?='accepted' THEN confirmed_at END,"
                "deleted_at=NULL,deletion_reason=NULL,previous_status=NULL,previous_valid_to=NULL,updated_at=? "
                "WHERE id=?", (status, review, parent, review, now, node_id),
            )
            self.db.execute("DELETE FROM memory_suppressions WHERE fingerprint=? AND fact_key=? "
                            "AND reason='user_deleted'", (node["fingerprint"], node["fact_key"]))
            self.db.execute("""UPDATE memory_edges SET status='active',valid_to=NULL,updated_at=?,closed_by_deletion=0
                WHERE closed_by_deletion=1 AND (source_id=? OR target_id=?)
                AND source_id IN (SELECT id FROM memory_nodes WHERE status IN ('active','dormant'))
                AND target_id IN (SELECT id FROM memory_nodes WHERE status IN ('active','dormant'))""",
                (now, node_id, node_id))
            updated = self.get_node(node_id)
            self._index(updated)
            return updated

    def list_history(self, node_id: int) -> list[dict]:
        """Return prior versions, newest first, including edits that renamed the key."""
        self.get_node(node_id)
        return [decode_row(row) for row in self.db.execute("""
            WITH RECURSIVE ancestors(id,fact_key,supersedes_id) AS (
                SELECT id,fact_key,supersedes_id FROM memory_nodes WHERE id=?
                UNION
                SELECT n.id,n.fact_key,n.supersedes_id FROM memory_nodes n JOIN ancestors a ON n.id=a.supersedes_id
            ) SELECT * FROM memory_nodes WHERE fact_key IN (SELECT fact_key FROM ancestors)
              AND status='superseded' AND id<>? ORDER BY julianday(valid_from) DESC,id DESC
        """, (node_id, node_id))]

    def delete_edge(self, edge_id: int):
        with transaction(self.db):
            now = utc_now()
            cursor = self.db.execute(
                "UPDATE memory_edges SET status='deleted',valid_to=?,updated_at=?,closed_by_deletion=0 WHERE id=?",
                (now, now, edge_id),
            )
            if not cursor.rowcount:
                raise ValueError("记忆边不存在。")

    def wake_node(self, node_id: int) -> dict:
        with transaction(self.db):
            node = self.get_node(node_id)
            if node["status"] not in {"active", "dormant"}:
                raise ValueError("删除、冲突或历史节点不能通过唤醒恢复。")
            now = utc_now()
            self.db.execute(
                "UPDATE memory_nodes SET status='active',strength=max(strength,0.3),activation=0.5,"
                "last_activated_at=?,last_decayed_at=?,updated_at=? WHERE id=?", (now, now, now, node_id),
            )
            return self.get_node(node_id)

    def list_sources(self, target_id: int, *, target_kind: str = "node") -> list[dict]:
        if target_kind not in {"node", "edge"}:
            raise ValueError("target_kind 必须为 node 或 edge。")
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM memory_sources WHERE target_kind=? AND target_id=? ORDER BY id",
            (target_kind, target_id),
        )]

    def set_cursor(self, conversation_id: str, last_message_id):
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO memory_cursors VALUES (?,?,?) ON CONFLICT(conversation_id) DO UPDATE SET "
                "last_message_id=excluded.last_message_id,updated_at=excluded.updated_at",
                (conversation_id, str(last_message_id), utc_now()),
            )

    def get_cursor(self, conversation_id: str) -> str | None:
        row = self.db.execute("SELECT last_message_id FROM memory_cursors WHERE conversation_id=?",
                              (conversation_id,)).fetchone()
        return row["last_message_id"] if row else None

    def export_graph(self, include_dormant: bool = False) -> dict:
        statuses = ("active", "dormant") if include_dormant else ("active",)
        nodes, conflicts, deleted = [], [], []
        for row in self.db.execute(f"""
            SELECT n.*,s.conversation_id AS source_conversation_id,s.message_id AS source_message_id
            FROM memory_nodes n LEFT JOIN memory_sources s ON s.id=(
                SELECT max(id) FROM memory_sources WHERE target_kind='node' AND target_id=n.id)
            WHERE n.status IN ({','.join('?' for _ in statuses)})
               OR (n.status='conflict' AND n.review_state='candidate')
               OR (n.status='deleted' AND n.deletion_reason='user_deleted')
            ORDER BY n.id
        """, statuses):
            node = decode_row(row)
            if node["status"] == "deleted":
                deleted.append(node)
            elif node["status"] == "conflict":
                conflicts.append({**node, "conflict_with": node["supersedes_id"]})
            else:
                nodes.append(node)
        deleted.sort(key=lambda n: (n["deleted_at"], n["id"]), reverse=True)
        ids = {node["id"] for node in nodes}
        edges = [dict(row) for row in self.db.execute("SELECT * FROM memory_edges WHERE status='active' ORDER BY id")
                 if row["source_id"] in ids and row["target_id"] in ids]
        trace = self.db.execute("SELECT * FROM activation_traces ORDER BY id DESC LIMIT 1").fetchone()
        counts = {row["status"]: row["count"] for row in self.db.execute(
            "SELECT status,count(*) AS count FROM memory_nodes GROUP BY status"
        )}
        return {
            "nodes": nodes, "edges": edges, "last_trace": decode_row(trace) if trace else None,
            "deleted": deleted, "conflicts": conflicts[::-1],
            "metadata": {"state_ttl_days": STATE_TTL.days, "deleted_count": len(deleted),
                         "pending_count": len(conflicts) + sum(n["review_state"] == "candidate" for n in nodes)},
            "stats": {"nodes": len(nodes), "edges": len(edges), "by_status": counts,
                      "suppressions": self.db.execute("SELECT count(*) FROM memory_suppressions").fetchone()[0]},
        }
