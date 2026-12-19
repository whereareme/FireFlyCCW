"""Local JCR and journal partitions, with independent, transactional imports."""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import urlopen

from fireflyccw.memory.core import connect_sqlite, transaction, utc_now
from .journal_metrics import BUILTIN_JOURNALS, _NAMES, normalize_journal_name

VALID_SCHEMES = ("cas_2025", "xr_2026")
_KINDS = ("jcr", *VALID_SCHEMES)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS journals (
    norm_name TEXT PRIMARY KEY, title TEXT NOT NULL,
    issn TEXT DEFAULT '', eissn TEXT DEFAULT '', wos TEXT DEFAULT '',
    impact_factor TEXT DEFAULT '', jcr_quartile TEXT DEFAULT '', jcr_year TEXT DEFAULT '',
    cas_2025 TEXT DEFAULT '', xr_2026 TEXT DEFAULT '', warning TEXT DEFAULT '', updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS journal_aliases (alias_key TEXT PRIMARY KEY, norm_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO meta VALUES ('partition_scheme','cas_2025'), ('jcr_label',''),
    ('jcr_updated_at',''), ('cas_2025_updated_at',''), ('xr_2026_updated_at','');
"""


def default_data_root() -> Path:
    from fireflyccw import runtime
    return Path(runtime.DATA_ROOT)


def metrics_db_path(data_root: Path | None = None) -> Path:
    return Path(data_root or default_data_root()) / "library" / "journal_metrics.db"


_write_lock = threading.Lock()


@contextmanager
def _writer(data_root):
    # Serialize first-time WAL/schema initialization as well as the merge itself.
    with _write_lock, closing(connect_sqlite(metrics_db_path(data_root))) as db:
        db.executescript(_SCHEMA)
        with transaction(db):
            yield db
    _snapshot.cache_clear()


@lru_cache(maxsize=1)
def _snapshot(path: str, mtime_ns: int, size: int, wal_stamp: tuple):
    # Keep a single indexed snapshot, not an open handle on the user's file:
    # on Windows a persistent reader prevents replacement/cleanup of the DB.
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=5)) as source:
        db = sqlite3.connect(":memory:", check_same_thread=False)
        source.backup(db)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db, dict(db.execute("SELECT key,value FROM meta"))


_read_lock = threading.Lock()


def _read(data_root):
    path = metrics_db_path(data_root).absolute()
    with _read_lock:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None, {}
        # Other processes can commit to the WAL before checkpointing the main file.
        try:
            wal = Path(str(path) + "-wal").stat()
            stamp = (wal.st_mtime_ns, wal.st_size)
        except FileNotFoundError:
            stamp = ()
        if not stat.st_size and not stamp:
            return None, {}
        return _snapshot(str(path), stat.st_mtime_ns, stat.st_size, stamp)


def _scheme(meta):
    value = meta.get("partition_scheme")
    return value if value in VALID_SCHEMES else VALID_SCHEMES[0]


def get_partition_scheme(data_root: Path | None = None) -> str:
    return _scheme(_read(data_root)[1])


def set_partition_scheme(scheme: str, data_root: Path | None = None) -> str:
    if scheme not in VALID_SCHEMES:
        raise ValueError("不支持的期刊分区口径，请选择 cas_2025 或 xr_2026。")
    with _writer(data_root) as db:
        db.execute("UPDATE meta SET value=? WHERE key='partition_scheme'", (scheme,))
    return scheme


def has_xr_partitions(data_root=None, scheme=None) -> bool:
    if scheme == "cas_2025":
        return False
    _, meta = _read(data_root)
    return (scheme or _scheme(meta)) == "xr_2026" and bool(meta.get("xr_2026_updated_at"))


_ISSN = re.compile(r"(?<!\d)(\d{4})\s*[-–]?\s*(\d{3}[\dXx])(?!\d)")


def _issns(value):
    return [f"{a}-{b.upper()}" for a, b in _ISSN.findall(str(value or ""))]


def lookup_local_journal(journal: str, *, issn: str = "", scheme: str | None = None,
                         data_root: Path | None = None, refresh_openalex: bool = False) -> dict | None:
    db, meta = _read(data_root)
    if db is None:
        return None
    scheme = scheme or _scheme(meta)
    if scheme not in VALID_SCHEMES:
        raise ValueError("不支持的期刊分区口径。")
    key = normalize_journal_name(journal)
    keys = [key]
    if key in _NAMES:
        canonical = normalize_journal_name(_NAMES[key])
        if canonical != key:
            keys.append(canonical)

    def alias(name):
        return db.execute("""SELECT j.* FROM journal_aliases a JOIN journals j USING(norm_name)
                             WHERE a.alias_key=?""", (name,)).fetchone()

    row = None
    with _read_lock:
        for number in _issns(issn):
            row = alias("issn:" + number.lower())
            if row:
                break
        if not row:
            for name in keys:
                row = db.execute("SELECT * FROM journals WHERE norm_name=?", (name,)).fetchone() or alias(name)
                if row:
                    break
    if not row:
        return None
    result = {k: row[k] for k in ("title", "issn", "eissn", "impact_factor", "jcr_quartile",
                                   *VALID_SCHEMES, "wos", "jcr_year", "warning")}
    # OpenAlex's two-year mean is an offline estimate, not an imported JCR value.
    if (refresh_openalex and not (row["jcr_quartile"] and row[scheme])
            and meta.get("openalex_if:" + row["norm_name"]) == result["impact_factor"]):
        result["impact_factor"] = ""
    return dict(result, cas_partition=row[scheme], partition_scheme=scheme, source="local_db")


def get_metrics_db_status(data_root: Path | None = None) -> dict:
    db, meta = _read(data_root)
    counts = (0, 0, 0, 0)
    if db is not None:
        with _read_lock:
            counts = db.execute("""SELECT COUNT(*), COUNT(*) FILTER (WHERE impact_factor!='' OR jcr_quartile!=''),
                                   COUNT(NULLIF(cas_2025,'')), COUNT(NULLIF(xr_2026,'')) FROM journals""").fetchone()
    return {
        "partition_scheme": _scheme(meta), "total_journals": counts[0], "jcr_count": counts[1],
        "cas_2025_count": counts[2], "xr_2026_count": counts[3], "builtin_count": len(BUILTIN_JOURNALS),
        "jcr_label": meta.get("jcr_label", ""), "db_path": str(metrics_db_path(data_root)),
        **{k + "_updated_at": meta.get(k + "_updated_at", "") for k in _KINDS},
    }


_HEADERS = {
    "title": ("journal", "journalname", "fulljournaltitle", "journaltitle", "title", "name", "刊名", "中文刊名"),
    "issn": ("issn", "issnp", "printissn"), "eissn": ("eissn", "issne", "electronicissn"),
    "pair": ("issn/eissn",), "wos": ("webofscience", "wos", "edition", "wosindex"),
    "category": ("大类中文名", "大类", "category"), "cas_zone": ("大类分区",),
    "xr_zone": ("大类新锐分区", "journalranking"), "top": ("top", "top期刊", "是否top"),
    "warning": ("warning", "预警标记", "预警"), "cas_2025": ("cas2025",), "xr_2026": ("xr2026",),
    "partition": ("caspartition",), "jcr_year": ("jcryear",),
}
_ALIAS_HEADERS = {"刊名", "中文刊名", "abbreviation", "abbreviatedjournal", "jcrabbreviation",
                  "isoabbreviation", "abbreviatedjournaltitle", "简称", "缩写", "aliases"}
_FACTOR = re.compile(r"(?:(20\d\d))?(?:j?if|(?:journal)?impactfactor)(20\d\d)?$")
_NUMBER = re.compile(r"(?:\d+(?:\.\d+)?|<0\.1)$")
_QUARTILE = re.compile(r"Q\s*([1-4])(?!\d)", re.I)
_ZONE = re.compile(r"^([1-4])(?!\d)")


def _header(name):
    return re.sub(r"[\s_()（）-]+", "", name).casefold()


def _columns(headers):
    """Resolve column offsets once, preserving repeated discipline headings."""
    names = [_header(h) for h in headers]
    columns = {}
    for field, options in _HEADERS.items():
        for name in options:
            if name in names:
                columns[field] = names.index(name)
                break
    factors = []
    quartiles = []
    aliases = []
    for i, name in enumerate(names):
        if match := _FACTOR.fullmatch(name):
            factors.append((match[1] or match[2] or "", i))
        elif re.match(r"^(?:20\d\d)?(?:j?if|jcr)quartile", name):
            quartiles.append(i)
        elif name in _ALIAS_HEADERS and i != columns.get("title"):
            aliases.append(i)
    year = ""
    if factors:
        year, columns["impact_factor"] = max(factors)
    return columns, quartiles, aliases, year


def _csv_rows(text, path):
    stream = io.StringIO(text, newline="")
    for _ in range(12):  # JCR exports may begin with report title and date.
        line = stream.readline()
        if not line:
            break
        delimiter = max(",\t;", key=line.count)
        headers = next(csv.reader([line], delimiter=delimiter))
        columns, quartiles, aliases, year = _columns(headers)
        if "title" in columns and (quartiles or columns.keys() & {
            "impact_factor", "cas_zone", "xr_zone", "partition", *VALID_SCHEMES,
        }):
            break
    else:
        raise ValueError("无法识别期刊指标 CSV 表头。")
    if not line:
        raise ValueError("CSV 为空或缺少期刊名称和指标列。")
    if not year and (match := re.search(r"^JCR(20\d\d)", path.name, re.I)):
        year = match[1]

    def rows():
        for values in csv.reader(stream, delimiter=delimiter, strict=True):
            if not values:
                continue
            if len(values) < len(headers):
                values.extend([""] * (len(headers) - len(values)))
            row = {k: values[i].strip() for k, i in columns.items()}
            row["quartiles"] = " ".join(values[i] for i in quartiles)
            row["aliases"] = [values[i].strip() for i in aliases]
            if not row["title"]:
                row["title"] = next((values[i].strip() for i in aliases
                                     if headers[i].strip() in ("刊名", "中文刊名") and values[i].strip()), "")
            yield row
    return rows(), year


def _json_rows(text):
    data = json.loads(text)
    if isinstance(data, dict):
        data = [dict(values, journal=name) for name, values in data.items() if isinstance(values, dict)]
    if not isinstance(data, list):
        raise ValueError("期刊 JSON 必须为数组或刊名到指标的映射。")
    for record in data:
        if not isinstance(record, dict):
            continue
        row = {k: str(v).strip() for k, v in record.items() if v is not None and k != "aliases"}
        row["title"] = row.get("journal") or row.get("title", "")
        row["quartiles"] = row.get("jcr_quartile", "")
        row["partition"] = row.get("cas_partition", "")
        aliases = record.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            raise ValueError("期刊 aliases 必须是字符串或字符串列表。")
        row["aliases"] = aliases
        yield row


def _partition(prefix, row, field):
    match = _ZONE.match(row.get(field, ""))
    if not match:
        return ""
    top = row.get("top", "").casefold() in {"是", "true", "yes", "1", "top"}
    return f"{prefix} {row.get('category', '')}{match[1]}区" + (" Top" if top else "")


def _metrics(row, kind, year):
    factor = row.get("impact_factor", "")
    factor = factor if _NUMBER.fullmatch(factor) else ""
    quartiles = row["quartiles"]
    best = min(_QUARTILE.findall(quartiles), default="")
    indices = (row.get("wos") or quartiles).upper().replace("A&HCI", "AHCI")
    wos = next((index for index in ("SCIE", "SSCI", "AHCI", "ESCI", "SCI") if index in indices), "")
    prefix = "SCI" if wos in ("", "SCIE") else wos
    quartile = f"{prefix} Q{best}" if best else ""
    jcr_year = row.get("jcr_year", "")
    if year and (factor or quartile):
        jcr_year = f"{int(year) + 1} (JCR {year})"
    cas = row.get("cas_2025") or _partition("中科院", row, "cas_zone")
    xr = row.get("xr_2026") or _partition("新锐", row, "xr_zone")
    partition = row.get("partition", "")
    if partition.startswith("新锐") or kind == "xr_2026":
        xr = xr or partition
    else:
        cas = cas or partition
    return wos, factor, quartile, jcr_year, cas, xr, row.get("warning", "")


_FIELDS = ("title", "issn", "eissn", "wos", "impact_factor", "jcr_quartile", "jcr_year",
           *VALID_SCHEMES, "warning", "updated_at")
_UPSERT = (
    f"INSERT INTO journals(norm_name,{','.join(_FIELDS)}) VALUES(?{',?' * len(_FIELDS)}) "
    "ON CONFLICT(norm_name) DO UPDATE SET " +
    ",".join(f"{k}=COALESCE(NULLIF(excluded.{k},''),journals.{k})" for k in _FIELDS)
)


def cache_online_journal(journal: str, *, issn: str = "", impact_factor: str = "", jcr_quartile: str = "",
                         cas_2025: str = "", xr_2026: str = "", source: str = "easyscholar",
                         data_root: Path | None = None) -> bool:
    metrics = [str(value).strip() if value is not None else "" for value in
               (impact_factor, jcr_quartile, cas_2025, xr_2026)]
    if not any(metrics):
        return False
    numbers = _issns(issn)
    ids = ["issn:" + number.lower() for number in numbers]
    key = normalize_journal_name(journal)
    if not key and not ids:
        return False
    canonical = normalize_journal_name(_NAMES[key]) if key in _NAMES else key
    aliases = list(dict.fromkeys(filter(None, [*ids, key, canonical])))
    with _writer(data_root) as db:
        target = canonical or ids[0]
        for alias in aliases:
            row = db.execute("SELECT norm_name FROM journal_aliases WHERE alias_key=?", (alias,)).fetchone()
            if row:
                target = row[0]
                break
        existing = db.execute("SELECT * FROM journals WHERE norm_name=?", (target,)).fetchone()
        title = _NAMES.get(key, journal).strip() if key else numbers[0]
        print_id = numbers[0] if numbers else ""
        online_id = numbers[1] if len(numbers) > 1 else ""
        factor, quartile, cas, xr = metrics
        estimate_key = "openalex_if:" + target
        if existing:
            title = existing["title"]
            print_id = existing["issn"] or print_id
            online_id = existing["eissn"] or online_id
            # A lookup for one missing field must not replace imported metrics.
            if existing["impact_factor"] and not db.execute(
                "SELECT 1 FROM meta WHERE key=? AND value=?", (estimate_key, existing["impact_factor"])
            ).fetchone():
                factor = ""
            quartile = existing["jcr_quartile"] or quartile
            cas = existing["cas_2025"] or cas
            xr = existing["xr_2026"] or xr
        db.execute(_UPSERT, (target, title, print_id, online_id, "", factor, quartile, "", cas, xr, "", utc_now()))
        db.executemany("INSERT OR IGNORE INTO journal_aliases VALUES (?,?)", ((a, target) for a in aliases))
        if factor:
            if source == "openalex":
                db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (estimate_key, factor))
            else:
                db.execute("DELETE FROM meta WHERE key=?", (estimate_key,))
    return True


def import_metrics_file(path, *, kind="auto", data_root=None) -> dict:
    if kind not in ("auto", "json", *_KINDS):
        raise ValueError("不支持的期刊指标表类型。")
    path = Path(path)
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030")
    if path.suffix.lower() == ".json" or text.lstrip().startswith(("[", "{")):
        rows, year = _json_rows(text), ""
    else:
        rows, year = _csv_rows(text, path)
    del raw, text

    now = utc_now()
    supplied = set()
    pending = []
    for row in rows:
        key = normalize_journal_name(row["title"])
        if not key:
            continue
        metrics = _metrics(row, kind, year)
        wos, factor, quartile, _, cas, xr, warning = metrics
        if factor or quartile:
            supplied.add("jcr")
        if cas:
            supplied.add("cas_2025")
        if xr:
            supplied.add("xr_2026")
        print_id, _, online_id = (row.get("pair") or row.get("issn", "")).partition("/")
        numbers = _issns(print_id)
        electronic = _issns(row.get("eissn") or online_id) or numbers[1:]
        if not (factor or quartile or cas or xr or warning or numbers or electronic or wos
                or row.get("impact_factor")):
            continue
        aliases = [normalize_journal_name(a) for a in row["aliases"] if a and a.strip() not in {"N/A", "—", "-"}]
        ids = ["issn:" + n.lower() for n in (*numbers, *electronic)]
        values = (row["title"], numbers[0] if numbers else "", electronic[0] if electronic else "", *metrics, now)
        pending.append((key, ids, aliases, values))

    if not supplied or (kind in _KINDS and kind not in supplied):
        raise ValueError(f"{path.name} 未找到有效的{kind if kind in _KINDS else '期刊'}指标。")
    metadata = {k + "_updated_at": now for k in supplied}
    if "jcr" in supplied and year:
        metadata["jcr_label"] = f"JCR {int(year) + 1} ({year}年度数据)"
    with _writer(data_root) as db:
        # Resolve spelling changes across editions by ISSN, including within this file.
        known = dict(db.execute("SELECT alias_key,norm_name FROM journal_aliases"))
        records = []
        aliases = {}
        estimates = {row[0] for row in db.execute("SELECT key FROM meta WHERE key GLOB 'openalex_if:*'")}
        replaced = set()
        factor_index = _FIELDS.index("impact_factor")
        for key, ids, names, values in pending:
            target = next((known[n] for n in ids if n in known), known.get(key, key))
            records.append((target, *values))
            if estimates and values[factor_index] and "openalex_if:" + target in estimates:
                replaced.add("openalex_if:" + target)
            for n in ids:
                known[n] = aliases[n] = target
            aliases[key] = target
            for name in names:
                if name:
                    aliases[name] = target
        db.executemany(_UPSERT, records)
        db.executemany("DELETE FROM meta WHERE key=?", ((key,) for key in replaced))
        db.executemany("INSERT OR REPLACE INTO journal_aliases VALUES (?,?)", aliases.items())
        db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", metadata.items())
    return {"kind": next(iter(supplied)) if len(supplied) == 1 else "mixed",
            "file": path.name, "rows": len(records), "imported": len(records)}


_RAW = "https://raw.githubusercontent.com/"
_SHOW = _RAW + "hitfyd/ShowJCR/master/" + quote("中科院分区表及JCR原始数据文件") + "/"
_FILES = {"jcr": "JCR2025-UTF8.csv", "cas_2025": "FQBJCR2025-UTF8.csv", "xr_2026": "XR2026-UTF8.csv"}
_MAX_DOWNLOAD = 25 * 1024 * 1024


def _urls(kind, name):
    for mirror in ("", "https://ghfast.top/", "https://mirror.ghproxy.com/"):
        yield mirror + _SHOW + name
    if kind == "xr_2026":
        yield _RAW + "lcpmgh/journal/master/journal_xr_2026.csv"


def _download(url, path, opener, timeout):
    size = 0
    with opener(url, timeout=timeout) as response, path.open("wb") as file:
        expected = int((getattr(response, "headers", None) or {}).get("Content-Length") or 0)
        if expected > _MAX_DOWNLOAD:
            raise ValueError("期刊表超过 25 MB。")
        while chunk := response.read(128 * 1024):
            size += len(chunk)
            if size > _MAX_DOWNLOAD:
                raise ValueError("期刊表超过 25 MB。")
            file.write(chunk)
        if not size or (expected and size != expected):
            raise ValueError("期刊表下载不完整。")


def sync_online_metrics(*, data_root=None, on_progress=None, opener=None, timeout=30) -> dict:
    def report(stage, percent, message):
        if on_progress:
            on_progress({"stage": stage, "percent": percent, "message": message})

    synced, warnings = [], []
    with TemporaryDirectory(prefix="journal-metrics-") as directory:
        for i, (kind, name) in enumerate(_FILES.items()):
            path = Path(directory) / name
            percent = i * 33 + 1
            for attempt, url in enumerate(_urls(kind, name), 1):
                report(kind, percent, f"正在下载 {name}（来源 {attempt}）")
                try:
                    _download(url, path, opener or urlopen, timeout)
                except (OSError, HTTPException, ValueError, RuntimeError) as exc:
                    error = str(exc)
                    continue
                percent = i * 33 + 18
                report(kind, percent, f"正在导入 {name}")
                try:
                    result = import_metrics_file(path, kind=kind, data_root=data_root)
                except (ValueError, csv.Error) as exc:
                    error = str(exc)
                    continue
                synced.append(kind)
                report(kind, (i + 1) * 33, f"{name} 已导入 {result['rows']} 条")
                break
            else:
                warnings.append(f"{name} 更新失败：{error}")
                report(kind, (i + 1) * 33, warnings[-1])
    if not synced:
        raise RuntimeError("期刊指标库同步失败，所有来源均不可用。" + "；".join(warnings))
    report("done", 100, "期刊指标同步完成。")
    return {"ok": True, "synced": synced, "warnings": warnings, "status": get_metrics_db_status(data_root)}
