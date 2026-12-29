"""Idempotency and atomic-commit helpers for chat-memory extraction."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .core import transaction, utc_now

EXTRACTION_VERSION = "chat-memory-extraction-v3"
PROCESSING_LEASE_SECONDS = 15 * 60

@dataclass(frozen=True)
class ExtractionClaim:
    event_id: int | None
    claimed: bool
    status: str
    claim_token: str | None = None

def auto_memory_setting(db: sqlite3.Connection) -> tuple[bool, int]:
    """The revision invalidates model calls spanning an off/on cycle."""
    row = db.execute("SELECT auto_enabled,revision FROM chat_memory_options WHERE id=1").fetchone()
    return (bool(row[0]), row[1]) if row else (True, 0)


def set_auto_memory(db: sqlite3.Connection, enabled: bool) -> None:
    with transaction(db):
        db.execute(
            "INSERT INTO chat_memory_options(id,auto_enabled,revision) VALUES(1,?,1) "
            "ON CONFLICT(id) DO UPDATE SET auto_enabled=excluded.auto_enabled,revision=revision+1 "
            "WHERE auto_enabled<>excluded.auto_enabled", (int(enabled),),
        )


def chat_input_hash(user_text: str, assistant_text: str) -> str:
    payload = json.dumps({"user": str(user_text or ""), "assistant": str(assistant_text or "")},
                         ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

def _lease_until() -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=PROCESSING_LEASE_SECONDS)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")

def _is_expired(value: str | None) -> bool:
    if not value:
        return True
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed <= datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return True

def ensure_extraction_events(db: sqlite3.Connection) -> None:
    """Create/migrate the event table without requiring a fresh database."""
    existing_idx = {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND name IN ('extraction_event_key','extraction_event_status')"
        )
    }
    if existing_idx == {"extraction_event_key", "extraction_event_status"}:
        return
    db.execute("""
        CREATE TABLE IF NOT EXISTS memory_extraction_events (
            id INTEGER PRIMARY KEY,
            conversation_id TEXT NOT NULL DEFAULT '', message_id TEXT NOT NULL DEFAULT '',
            input_hash TEXT NOT NULL DEFAULT '', extractor_version TEXT NOT NULL DEFAULT 'legacy',
            status TEXT NOT NULL DEFAULT 'committed', claim_token TEXT, lease_until TEXT,
            started_at TEXT NOT NULL DEFAULT '', completed_at TEXT, failed_at TEXT, error TEXT,
            result_json TEXT NOT NULL DEFAULT '{}'
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(memory_extraction_events)")}
    additions = {
        "conversation_id": "TEXT NOT NULL DEFAULT ''", "message_id": "TEXT NOT NULL DEFAULT ''",
        "input_hash": "TEXT NOT NULL DEFAULT ''", "extractor_version": "TEXT NOT NULL DEFAULT 'legacy'",
        "status": "TEXT NOT NULL DEFAULT 'committed'", "claim_token": "TEXT", "lease_until": "TEXT",
        "started_at": "TEXT NOT NULL DEFAULT ''", "completed_at": "TEXT", "failed_at": "TEXT",
        "error": "TEXT", "result_json": "TEXT NOT NULL DEFAULT '{}'",
    }
    for name, definition in additions.items():
        if name not in columns:
            db.execute(f"ALTER TABLE memory_extraction_events ADD COLUMN {name} {definition}")
    # Remove duplicate legacy rows before installing the new invariant.
    db.execute("""
        DELETE FROM memory_extraction_events WHERE id NOT IN (
            SELECT MIN(id) FROM memory_extraction_events
            GROUP BY conversation_id, message_id, input_hash
        )
    """)
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS extraction_event_key ON "
               "memory_extraction_events(conversation_id, message_id, input_hash)")
    db.execute("CREATE INDEX IF NOT EXISTS extraction_event_status ON "
               "memory_extraction_events(status, lease_until)")
    db.commit()

def claim_extraction(db: sqlite3.Connection, conversation_id: str, message_id: int | str,
                     input_hash: str, *, extractor_version: str = EXTRACTION_VERSION) -> ExtractionClaim:
    now = utc_now()
    lease_until = _lease_until()
    token = hashlib.sha256(f"{conversation_id}\0{message_id}\0{input_hash}\0{now}".encode()).hexdigest()
    with transaction(db):
        row = db.execute("SELECT * FROM memory_extraction_events WHERE conversation_id=? AND message_id=? AND input_hash=?",
                         (str(conversation_id), str(message_id), input_hash)).fetchone()
        if row is not None:
            if row["status"] == "committed":
                return ExtractionClaim(row["id"], False, "committed")
            if row["status"] == "processing" and not _is_expired(row["lease_until"]):
                return ExtractionClaim(row["id"], False, "processing")
            db.execute("""UPDATE memory_extraction_events SET status='processing', extractor_version=?,
                          claim_token=?, lease_until=?, started_at=?, completed_at=NULL, failed_at=NULL, error=NULL
                          WHERE id=?""", (extractor_version, token, lease_until, now, row["id"]))
            return ExtractionClaim(row["id"], True, "processing", token)
        cursor = db.execute("""INSERT INTO memory_extraction_events
            (conversation_id,message_id,input_hash,extractor_version,status,claim_token,lease_until,started_at,result_json)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (str(conversation_id), str(message_id), input_hash, extractor_version, "processing",
             token, lease_until, now, "{}"))
        return ExtractionClaim(cursor.lastrowid, True, "processing", token)

def complete_extraction_in_transaction(db: sqlite3.Connection, event_id: int, claim_token: str,
                                       result: dict) -> None:
    cursor = db.execute("""UPDATE memory_extraction_events SET status='committed', completed_at=?,
        claim_token=NULL, lease_until=NULL, error=NULL, result_json=?
        WHERE id=? AND status='processing' AND claim_token=?""",
        (utc_now(), json.dumps(result, ensure_ascii=False, separators=(",", ":")), event_id, claim_token))
    if cursor.rowcount != 1:
        raise RuntimeError("聊天记忆提取事件已被其他任务接管。")

def fail_extraction(db: sqlite3.Connection, event_id: int, claim_token: str, error: str) -> None:
    with transaction(db):
        db.execute("""UPDATE memory_extraction_events SET status='failed', failed_at=?,
            claim_token=NULL, lease_until=NULL, error=?
            WHERE id=? AND status='processing' AND claim_token=?""",
            (utc_now(), str(error)[:4000], event_id, claim_token))
