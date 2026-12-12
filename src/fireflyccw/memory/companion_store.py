"""SQLite-backed observation history for the desktop companion."""

from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

from .core import connect_sqlite, transaction, utc_now


class CompanionObservationStore:
    """Own the companion observation ledger without coupling it to the chat graph.

    The legacy JSON file is imported once and kept as a compatibility mirror. It is
    never used as the source of truth after the SQLite store has been initialized.
    """

    def __init__(self, data_root: Path, *, legacy_path: Path | None = None):
        self.data_root = Path(data_root)
        self.memory_dir = self.data_root / "memory"
        self.path = self.memory_dir / "companion_memory.sqlite"
        self.legacy_path = Path(legacy_path) if legacy_path else self.memory_dir / "companion_habits.json"
        self.db = connect_sqlite(self.path)
        try:
            self._ensure_schema()
            self._migrate_legacy_once()
        except Exception:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "CompanionObservationStore":
        return self

    def __exit__(self, *_):
        self.close()

    def _ensure_schema(self) -> None:
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS companion_store_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS companion_habits (
                habit_key TEXT PRIMARY KEY,
                node_type TEXT NOT NULL,
                label TEXT NOT NULL,
                summary TEXT NOT NULL,
                observation_count INTEGER NOT NULL DEFAULT 0 CHECK(observation_count >= 0),
                first_seen REAL,
                last_seen REAL,
                written_count INTEGER NOT NULL DEFAULT 0 CHECK(written_count >= 0),
                promotion_threshold INTEGER NOT NULL DEFAULT 3 CHECK(promotion_threshold >= 1),
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','suppressed')),
                suppressed_at REAL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS companion_observations (
                id INTEGER PRIMARY KEY,
                habit_key TEXT NOT NULL REFERENCES companion_habits(habit_key),
                observed_at REAL NOT NULL,
                sample_count INTEGER NOT NULL DEFAULT 1 CHECK(sample_count > 0),
                source_kind TEXT NOT NULL,
                privacy_class TEXT NOT NULL,
                context_class TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(habit_key, observed_at, source_kind)
            );
            CREATE INDEX IF NOT EXISTS companion_observations_habit_time
                ON companion_observations(habit_key, observed_at);
            CREATE INDEX IF NOT EXISTS companion_habits_status
                ON companion_habits(status, last_seen);
            """
        )

    @staticmethod
    def _safe_int(value, default: int = 0) -> int:
        try:
            return max(0, int(value))
        except (TypeError, ValueError, OverflowError):
            return default

    @staticmethod
    def _safe_float(value, default: float = 0.0) -> float:
        try:
            result = float(value)
            return result if math.isfinite(result) and result >= 0 else default
        except (TypeError, ValueError, OverflowError):
            return default

    def _legacy_data(self) -> dict:
        try:
            data = json.loads(self.legacy_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _migrate_legacy_once(self) -> None:
        migrated = self.db.execute(
            "SELECT value FROM companion_store_meta WHERE key='legacy_json_migrated'"
        ).fetchone()
        if migrated:
            return
        with transaction(self.db):
            # Another worker may have imported the mirror while we waited for the lock.
            if self.db.execute(
                "INSERT OR IGNORE INTO companion_store_meta(key,value) VALUES('legacy_json_migrated','1')"
            ).rowcount == 0:
                return
            for habit_key, raw in self._legacy_data().items():
                if not isinstance(raw, dict):
                    continue
                key = str(habit_key).strip()
                count = self._safe_int(raw.get("count"))
                if not key or count <= 0:
                    continue
                last_seen = self._safe_float(raw.get("last_seen"), 0.0)
                written_count = min(count, self._safe_int(raw.get("written_count")))
                now = utc_now()
                self.db.execute(
                    "INSERT OR IGNORE INTO companion_habits "
                    "(habit_key,node_type,label,summary,observation_count,first_seen,last_seen,"
                    "written_count,promotion_threshold,status,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,'active',?,?)",
                    (key, "", "", "", count, last_seen, last_seen, written_count,
                     max(1, written_count + 3 if written_count else 3), now, now),
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO companion_observations "
                    "(habit_key,observed_at,sample_count,source_kind,privacy_class,context_class,created_at) "
                    "VALUES (?,?,?,'legacy_json','legacy_safe',?,?)",
                    (key, last_seen, count, key, now),
                )

    def get_habit(self, habit_key: str) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM companion_habits WHERE habit_key=?", (habit_key,)
        ).fetchone()
        return dict(row) if row else None

    def list_observations(self, habit_key: str) -> list[dict]:
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM companion_observations WHERE habit_key=? ORDER BY observed_at,id",
            (habit_key,),
        )]

    def mark_suppressed(self, habit_key: str, *, now: float | None = None) -> None:
        moment = time.time() if now is None else float(now)
        with transaction(self.db):
            stamp = utc_now()
            self.db.execute(
                "UPDATE companion_habits SET status='suppressed',suppressed_at=?,updated_at=? "
                "WHERE habit_key=?",
                (moment, stamp, habit_key),
            )
            self._mirror_legacy_locked()

    def record_observation(
        self,
        habit_key: str,
        *,
        node_type: str,
        label: str,
        summary: str,
        observed_at: float | None = None,
        cooldown_seconds: float = 600.0,
        min_count: int = 3,
        promotion_step: int = 3,
        context_class: str = "",
    ) -> dict:
        observed_at = time.time() if observed_at is None else float(observed_at)
        if not math.isfinite(observed_at):
            raise ValueError("Invalid observation timestamp")
        cooldown_seconds = max(0.0, float(cooldown_seconds))
        min_count = max(1, int(min_count))
        promotion_step = max(1, int(promotion_step))
        now = utc_now()
        with transaction(self.db):
            self.db.execute(
                "INSERT OR IGNORE INTO companion_habits "
                "(habit_key,node_type,label,summary,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                (habit_key, node_type, label, summary, now, now),
            )
            item = self.get_habit(habit_key)
            skipped = {"skipped": True, "count": item["observation_count"], "status": item["status"]}
            if item["status"] == "suppressed":
                return {**skipped, "reason": "suppressed"}
            last_seen = item["last_seen"]
            if last_seen is not None:
                if observed_at - last_seen < cooldown_seconds:
                    return {**skipped, "reason": "cooldown"}
                if observed_at == last_seen:  # Includes an imported legacy sample at the same time.
                    return {**skipped, "reason": "duplicate"}
            inserted = self.db.execute(
                "INSERT INTO companion_observations "
                "(habit_key,observed_at,sample_count,source_kind,privacy_class,context_class,created_at) "
                "VALUES (?,?,1,'screen_observation','safe',?,?) "
                "ON CONFLICT(habit_key,observed_at,source_kind) DO NOTHING",
                (habit_key, observed_at, context_class[:120], now),
            )
            if not inserted.rowcount:
                return {**skipped, "reason": "duplicate"}
            threshold = min_count if item["written_count"] == 0 else item["written_count"] + promotion_step
            self.db.execute(
                "UPDATE companion_habits SET node_type=?,label=?,summary=?,observation_count=observation_count+1, "
                "first_seen=coalesce(first_seen,?),last_seen=?,promotion_threshold=?,updated_at=? WHERE habit_key=?",
                (node_type, label, summary, observed_at, observed_at, threshold, now, habit_key),
            )
            item = self.get_habit(habit_key)
            self._mirror_legacy_locked()
            return {
                "skipped": False,
                "count": item["observation_count"],
                "first_seen": item["first_seen"],
                "last_seen": item["last_seen"],
                "written_count": item["written_count"],
                "promotion_threshold": item["promotion_threshold"],
                "should_promote": item["observation_count"] >= threshold,
                "status": item["status"],
            }

    def mark_written(self, habit_key: str, count: int | None = None) -> None:
        with transaction(self.db):
            item = self.get_habit(habit_key)
            if item is None or item["status"] == "suppressed":
                return
            written = item["observation_count"] if count is None else max(0, int(count))
            written = min(written, item["observation_count"])
            if written <= item["written_count"]:
                return
            now = utc_now()
            self.db.execute(
                "UPDATE companion_habits SET written_count=?,promotion_threshold=?,updated_at=? WHERE habit_key=?",
                (written, written + 3, now, habit_key),
            )
            self._mirror_legacy_locked()

    def _legacy_export_locked(self) -> dict:
        rows = self.db.execute(
            "SELECT habit_key,observation_count,last_seen,written_count FROM companion_habits ORDER BY habit_key"
        ).fetchall()
        return {
            row["habit_key"]: {
                "count": int(row["observation_count"]),
                "last_seen": float(row["last_seen"] or 0.0),
                "written_count": int(row["written_count"]),
            }
            for row in rows
        }

    def _mirror_legacy_locked(self) -> None:
        self.legacy_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.legacy_path.with_suffix(self.legacy_path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(self._legacy_export_locked(), ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporary, self.legacy_path)

    def mirror_legacy(self) -> None:
        with transaction(self.db):
            self._mirror_legacy_locked()
