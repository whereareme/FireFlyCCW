"""Local usage ledger: metadata only, independent of conversation lifetimes."""

import calendar
import json
import logging
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import QMetaObject, QObject, QThread, Qt, Signal, Slot
from shiboken6 import isValid

logger = logging.getLogger(__name__)
_INIT_CACHE_LOCK = threading.Lock()
_INIT_CACHE: dict[str, tuple[int, int, int, int]] = {}
_INIT_CACHE_LIMIT = 128


def nonnegative(value):
    try:
        return min(2**63 - 1, max(0, int(value or 0)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _name(value):
    return " ".join(str(value or "").split())[:120]


def _totals(rows):
    return {key: sum(row[key] for row in rows)
            for key in ("input_tokens", "output_tokens", "total_tokens", "calls")}


def _location(row):
    if row["source"] == "desktop_companion":
        return "桌面角色 · 屏幕陪伴"
    title = row["conversation_title"] or "新对话"
    label = f"聊天 · {title}"
    if row["mode"] == "writing":
        label = f"写作 · {row['project_name'] or '新项目'} / {title}"
    elif row["mode"] == "code":
        label = f"编程 · {row['project_name'] or '新代码项目'} / {title}"
    return label + ("（上下文压缩）" if row["source"] == "compaction" else "")


class _IntegerSum:
    """Preserve Python's unbounded totals only when SQLite's SUM overflows."""

    def __init__(self):
        self.total = 0

    def step(self, value):
        self.total += value

    def finalize(self):
        return self.total if self.total <= 2**63 - 1 else str(self.total)


class TokenUsageStore:
    def __init__(self, root: Path):
        # Initialization is lazy so an unavailable ledger cannot prevent chatting.
        self.path = Path(root) / "token-usage.sqlite"
        self._initialized = False

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        resolved = str(self.path.resolve())
        try:
            stat = self.path.stat()
            signature = (stat.st_dev, stat.st_ino, stat.st_ctime_ns)
        except OSError:
            signature = None
        with closing(sqlite3.connect(self.path, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA synchronous=NORMAL")
            schema_version = conn.execute("PRAGMA schema_version").fetchone()[0]
            with _INIT_CACHE_LOCK:
                cached = _INIT_CACHE.get(resolved)
            cache_hit = (
                signature is not None
                and cached is not None
                and cached[:3] == signature
                and schema_version > 0
                and schema_version == cached[3]
            )
            if not cache_hit:
                self._initialized = False
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript("""
                CREATE TABLE IF NOT EXISTS token_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL, local_date TEXT NOT NULL,
                    local_hour INTEGER NOT NULL, mode TEXT NOT NULL,
                    source TEXT NOT NULL, model TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT '',
                    project_id TEXT NOT NULL DEFAULT '',
                    project_name TEXT NOT NULL DEFAULT '',
                    conversation_id TEXT NOT NULL DEFAULT '',
                    conversation_title TEXT NOT NULL DEFAULT '',
                    input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL, estimated INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS token_usage_date_hour
                ON token_usage(local_date, local_hour);
                CREATE INDEX IF NOT EXISTS token_usage_date_created
                ON token_usage(local_date, created_at DESC, id DESC);
                """)
                schema_version = conn.execute("PRAGMA schema_version").fetchone()[0]
                if signature is None:
                    try:
                        stat = self.path.stat()
                        signature = (stat.st_dev, stat.st_ino, stat.st_ctime_ns)
                    except OSError:
                        signature = None
                if signature is not None and schema_version > 0:
                    with _INIT_CACHE_LOCK:
                        _INIT_CACHE[resolved] = (*signature, schema_version)
                        while len(_INIT_CACHE) > _INIT_CACHE_LIMIT:
                            _INIT_CACHE.pop(next(iter(_INIT_CACHE)))
                self._initialized = True
            elif cache_hit:
                self._initialized = True
            with conn:
                yield conn

    def record(self, *, mode="chat", source="model", model="未知模型", provider="",
               project_id="", project_name="", conversation_id="", conversation_title="",
               input_tokens=0, output_tokens=0, total_tokens=0, estimated=False,
               timestamp: datetime | None = None):
        incoming, outgoing = nonnegative(input_tokens), nonnegative(output_tokens)
        total = nonnegative(total_tokens) or nonnegative(incoming + outgoing)
        if not total:
            return
        ts = timestamp if timestamp is not None else datetime.now().astimezone()
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO token_usage (
                    created_at, local_date, local_hour, mode, source, model, provider,
                    project_id, project_name, conversation_id, conversation_title,
                    input_tokens, output_tokens, total_tokens, estimated
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (ts.isoformat(timespec="seconds"), ts.strftime("%Y-%m-%d"), ts.hour,
                  _name(mode), _name(source), _name(model) or "未知模型", _name(provider),
                  _name(project_id), _name(project_name), _name(conversation_id),
                  _name(conversation_title), incoming, outgoing, total, int(bool(estimated))))

    def record_safe(self, **kwargs):
        try:
            self.record(**kwargs)
        except (sqlite3.Error, OSError, ValueError) as error:
            logger.warning("Token usage record failed (%s)", type(error).__name__)

    def month_summary(self, year: int | None = None, month: int | None = None) -> dict:
        today = datetime.now().astimezone().date()
        year, month = year or today.year, month or today.month
        if not isinstance(year, int) or not 1970 <= year <= 2100:
            raise ValueError("年份须在 1970–2100 之间。")
        if not isinstance(month, int) or not 1 <= month <= 12:
            raise ValueError("月份须在 1–12 之间。")
        first_weekday, length = calendar.monthrange(year, month)
        prefix = f"{year:04d}-{month:02d}"
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT local_date, SUM(input_tokens) input_tokens,
                    SUM(output_tokens) output_tokens, SUM(total_tokens) total_tokens,
                    COUNT(*) calls, SUM(estimated) estimated_calls
                FROM token_usage WHERE local_date >= ? AND local_date <= ?
                GROUP BY local_date
            """, (f"{prefix}-01", f"{prefix}-{length:02d}")).fetchall()
        lookup = {row["local_date"]: dict(row) for row in rows}
        days = []
        for day in range(1, length + 1):
            stamp = f"{prefix}-{day:02d}"
            days.append({
                **dict.fromkeys(("input_tokens", "output_tokens", "total_tokens",
                                 "calls", "estimated_calls"), 0),
                **lookup.get(stamp, {}), "date": stamp, "day": day,
                "weekday": (first_weekday + day - 1) % 7,
            })
        peak = max(days, key=lambda item: item["total_tokens"])
        maximum = peak["total_tokens"]
        for item in days:
            tokens = item["total_tokens"]
            item["level"] = min(4, (tokens * 4 + maximum - 1) // maximum) if tokens else 0
        active = [item for item in days if item["calls"]]
        selected = (today.isoformat() if (year, month) == (today.year, today.month)
                    else active[-1]["date"] if active else days[0]["date"])
        return {
            "year": year, "month": month, "first_weekday": first_weekday,
            "days_in_month": length, "days": days, **_totals(days),
            "estimated_calls": sum(item["estimated_calls"] for item in days),
            "active_days": len(active), "peak_date": peak["date"] if maximum else None,
            "peak_tokens": maximum, "default_selected_date": selected,
        }

    def day_detail(self, date_str: str) -> dict:
        if not isinstance(date_str, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
            raise ValueError("日期须为 YYYY-MM-DD。")
        date.fromisoformat(date_str)
        token_keys = ("input_tokens", "output_tokens", "total_tokens")
        sums = ", ".join(f"SUM({key}) {key}" for key in token_keys) + ", COUNT(*) calls"
        groups = []
        with self._connect() as conn:
            def aggregate(sql, parameters):
                try:
                    result = conn.execute(sql, parameters).fetchall()
                except sqlite3.OperationalError as error:
                    if str(error) != "integer overflow":
                        raise
                    conn.create_aggregate("SUM", 1, _IntegerSum)
                    result = conn.execute(sql, parameters).fetchall()
                return [{**dict(row), **{key: int(row[key]) for key in token_keys}}
                        for row in result]

            # All four reads must see the same ledger snapshot during concurrent writes.
            conn.execute("BEGIN")
            hours = aggregate(f"""
                SELECT local_hour, {sums}, SUM(estimated) estimated_calls
                FROM token_usage WHERE local_date=? GROUP BY local_hour
            """, (date_str,))
            for keys, names in (
                (("model", "provider"), ()),
                (("mode", "source", "project_id", "conversation_id"),
                 ("project_name", "conversation_title")),
            ):
                group_by = ", ".join(keys)
                matches = " AND ".join(f"record.{key}=summed.{key}" for key in keys)
                totals_columns = ", ".join(f"summed.{key}" for key in (*token_keys, "calls"))
                result_columns = ", ".join(
                    [f"record.{key}" for key in (*keys, *names)]
                    + [f"latest.{key}" for key in (*token_keys, "calls")])
                # Probe the date/time index once per group, rather than re-scanning the day.
                groups.append(aggregate(f"""
                    WITH summed AS (
                        SELECT {group_by}, {sums}, MAX(created_at) latest_at
                        FROM token_usage WHERE local_date=? GROUP BY {group_by}
                    ), latest AS (
                        SELECT (
                            SELECT record.id FROM token_usage record
                            WHERE record.local_date=? AND record.created_at=summed.latest_at
                              AND {matches}
                            ORDER BY record.id DESC LIMIT 1
                        ) id, {totals_columns}
                        FROM summed
                    )
                    SELECT {result_columns}
                    FROM latest JOIN token_usage record ON record.id=latest.id
                    ORDER BY latest.total_tokens DESC, record.created_at DESC, record.id DESC
                """, (date_str, date_str)))
            rows = [dict(row) for row in conn.execute(
                """SELECT * FROM token_usage WHERE local_date=?
                   ORDER BY created_at DESC, id DESC LIMIT 201""",
                (date_str,),
            )]
        models, locations = groups
        for location in locations:
            location["label"] = _location(location)
        hourly = [{"hour": hour, "label": f"{hour:02d}:00",
                   **dict.fromkeys(("input_tokens", "output_tokens", "total_tokens", "calls"), 0)}
                  for hour in range(24)]
        for row in hours:
            hourly[row["local_hour"]].update({key: row[key] for key in (*token_keys, "calls")})
        totals = _totals(hourly)
        total = totals["total_tokens"]

        def share(item):
            return {**item, "share": round(item["total_tokens"] * 100 / total, 1) if total else 0}

        periods = []
        for index, (key, label) in enumerate((
            ("night", "凌晨"), ("morning", "上午"), ("afternoon", "下午"), ("evening", "晚上"),
        )):
            start = index * 6
            span = f"{start:02d}–{start + 6:02d}"
            periods.append(share({"key": key, "label": f"{label} {span}", "range": span,
                                  **_totals(hourly[start:start + 6])}))
        for row in rows[:200]:
            try:
                row["time"] = datetime.fromisoformat(row["created_at"]).strftime("%H:%M:%S")
            except (ValueError, TypeError):
                row["time"] = f"{row['local_hour']:02d}:00:00"
        # Overflow sums cross SQLite as text; stable integer sorting restores their order.
        return {
            "date": date_str, **totals, "estimated_calls": sum(row["estimated_calls"] for row in hours),
            "by_model": [share(item) for item in sorted(models, key=lambda x: -x["total_tokens"])],
            "by_location": [share(item) for item in sorted(locations, key=lambda x: -x["total_tokens"])],
            "hourly": hourly, "periods": periods, "records_truncated": len(rows) > 200,
            "records": [{
                "time": row["time"],
                "model": row["model"], "location": _location(row), "source": row["source"],
                **{key: row[key] for key in ("input_tokens", "output_tokens", "total_tokens")},
                "estimated": bool(row["estimated"]),
            } for row in rows[:200]],
        }


class UsageBridge(QObject):
    updated = Signal()

    def __init__(self, parent=None, *, root: Path):
        super().__init__(parent)
        self.store = TokenUsageStore(root)

    @Slot()
    def notify_updated(self):
        self.updated.emit()

    def notify_from_worker(self):
        if not isValid(self):
            return
        if QThread.currentThread() == self.thread():
            self.notify_updated()
        else:
            QMetaObject.invokeMethod(self, "notify_updated", Qt.ConnectionType.QueuedConnection)

    def _query(self, method, *args):
        try:
            result = {"ok": True, **method(*args)}
        except (sqlite3.Error, OSError, ValueError, TypeError):
            result = {"ok": False, "error": "无法读取 Token 统计，请检查日期或本地数据目录。"}
        return json.dumps(result, ensure_ascii=False)

    @Slot(int, int, result=str)
    def monthSummary(self, year=0, month=0):
        return self._query(self.store.month_summary, year, month)

    @Slot(str, result=str)
    def dayDetail(self, date_str):
        return self._query(self.store.day_detail, date_str)
