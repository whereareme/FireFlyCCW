"""Shared literature library, local managed files and external library snapshots."""

from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from fireflyccw.memory.core import (
    build_fts_query, connect_sqlite, decode_row, json_text, string_list, tokenize_for_fts, transaction, utc_now,
)
from fireflyccw.writing.journal_metrics import (
    METRIC_FIELDS, clean_scientific_markup, extract_author_roles, lookup_journal_metrics, parse_metrics_from_text,
)
from fireflyccw.writing.literature_settings import _path_lock, validate_key


LIBRARY_DIR_NAME = "literature_library"
ANNOTATION_COLORS = {"yellow", "green", "blue", "pink", "purple"}
_AI_DEFAULTS = {
    "mode": "inherit_writing", "profile_id": "", "model": "",
    "overwrite_zotero_zh": True, "prefer_fast_model": True,
}
_TRANSLATION_FIELDS = ("abstract_zh", "ai_summary", "title_zh_source")
ITEM_FIELDS = (
    "source_id", "external_key", "item_type", "title", "title_zh", "authors", "first_author",
    "corresponding_author", "journal", "year", "volume", "issue", "pages", "doi", "issn", "url",
    "abstract", *METRIC_FIELDS, "tags", "notes", "extra", "project_id", "is_read", "last_opened_at",
    "trashed", "trashed_at", *_TRANSLATION_FIELDS,
)
FTS_FIELDS = (
    "title", "title_zh", "first_author", "corresponding_author", "authors", "journal", "doi",
    "cas_partition", "jcr_quartile", "tags", "notes", "abstract",
)
_SEARCH_FIELDS = (*FTS_FIELDS, "abstract_zh", "ai_summary")
LOCAL_FIELDS = ("title_zh", "corresponding_author", *METRIC_FIELDS, "notes")
VIEWS = {
    "all": "i.trashed=0",
    "recent": "i.trashed=0 AND i.last_opened_at!=''",
    "unfiled": "i.trashed=0 AND NOT EXISTS (SELECT 1 FROM item_collections ic WHERE ic.item_id=i.id)",
    "trash": "i.trashed=1",
}
_ITEM_SELECT = """SELECT i.*, COALESCE(s.name,'') AS source_name
                  FROM items i LEFT JOIN sources s ON i.source_id=s.id"""


def _required(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 不能为空，且必须为字符串。")
    return value.strip()


def _public_config(value, secret: str = ""):
    if isinstance(value, dict):
        return {
            key: _public_config(item, secret) for key, item in value.items()
            if not re.sub(r"[^a-z]", "", key.lower()).endswith(
                ("apikey", "token", "authorization", "password", "secret")
            ) and key.lower() != "key"
        }
    if isinstance(value, (list, tuple)):
        return [_public_config(item, secret) for item in value]
    if isinstance(value, str):
        if secret:
            value = value.replace(secret, "[redacted]")
        return re.sub(r"([?&](?:api[_-]?key|key|access_token|token)=)[^&#\s]+", r"\1[redacted]", value, flags=re.I)
    return value


def _column(field: str) -> str:
    return field + "_json" if field in ("authors", "tags") else field


def _like(text: str) -> str:
    return "%" + text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def _json_objects(value: list[dict] | None) -> str:
    if value is None:
        return "[]"
    if not isinstance(value, list) or not all(isinstance(entry, dict) for entry in value):
        raise ValueError("列表字段必须为对象列表。")
    return json_text(value)


def _write_json_atomic(path: Path, data: dict) -> None:
    fd, name = tempfile.mkstemp(prefix=f".{path.stem}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json_text(data))
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _ai_settings(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("文献 AI 配置必须为对象。")
    settings = {key: payload.get(key, default) for key, default in _AI_DEFAULTS.items()}
    if settings["mode"] not in ("inherit_writing", "custom"):
        raise ValueError("mode 必须为 inherit_writing 或 custom。")
    for key in ("overwrite_zotero_zh", "prefer_fast_model"):
        if not isinstance(settings[key], bool):
            raise ValueError(f"{key} 必须为布尔值。")
    # Legacy custom-model clients round-trip the exact keys. The preference only
    # applies to inherited models; keep it once explicitly supplied in either mode.
    if settings["mode"] == "custom" and "prefer_fast_model" not in payload:
        settings.pop("prefer_fast_model")
    for key in ("profile_id", "model"):
        value = settings[key]
        if not isinstance(value, str) or (value and not value.isprintable()):
            raise ValueError(f"{key} 必须为不含控制字符的字符串。")
        settings[key] = value.strip()
    return settings


class LiteratureLibraryStore:
    def __init__(self, library_dir: Path):
        self.library_dir = Path(library_dir).resolve()
        self.root = self.library_dir
        self.ai_settings_path = self.root / "ai-settings.json"
        self.path = self.library_dir / "library.sqlite"
        self.attachments_dir = self.library_dir / "attachments"
        self.secrets_path = self.library_dir / "secrets.json"
        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        self.db = connect_sqlite(self.path)
        try:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY, source_type TEXT NOT NULL, name TEXT NOT NULL,
                    location TEXT NOT NULL DEFAULT '', config_json TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 1, auto_sync INTEGER NOT NULL DEFAULT 0,
                    last_synced_at TEXT NOT NULL DEFAULT '', last_sync_status TEXT NOT NULL DEFAULT '',
                    last_sync_error TEXT NOT NULL DEFAULT '', item_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collections (
                    id TEXT PRIMARY KEY, source_id TEXT DEFAULT NULL REFERENCES sources(id) ON DELETE SET NULL,
                    external_key TEXT NOT NULL DEFAULT '',
                    parent_id TEXT DEFAULT NULL REFERENCES collections(id) ON DELETE SET NULL,
                    name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY, source_id TEXT DEFAULT NULL REFERENCES sources(id) ON DELETE SET NULL,
                    external_key TEXT NOT NULL DEFAULT '', item_type TEXT NOT NULL DEFAULT 'journalArticle',
                    title TEXT NOT NULL, title_zh TEXT NOT NULL DEFAULT '', authors_json TEXT NOT NULL DEFAULT '[]',
                    first_author TEXT NOT NULL DEFAULT '', corresponding_author TEXT NOT NULL DEFAULT '',
                    journal TEXT NOT NULL DEFAULT '', year INTEGER, volume TEXT NOT NULL DEFAULT '',
                    issue TEXT NOT NULL DEFAULT '', pages TEXT NOT NULL DEFAULT '', doi TEXT NOT NULL DEFAULT '',
                    issn TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', abstract TEXT NOT NULL DEFAULT '',
                    abstract_zh TEXT NOT NULL DEFAULT '', ai_summary TEXT NOT NULL DEFAULT '',
                    title_zh_source TEXT NOT NULL DEFAULT '',
                    impact_factor TEXT NOT NULL DEFAULT '', jcr_quartile TEXT NOT NULL DEFAULT '',
                    cas_partition TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '', extra TEXT NOT NULL DEFAULT '', project_id TEXT NOT NULL DEFAULT '',
                    is_read INTEGER NOT NULL DEFAULT 0, last_opened_at TEXT NOT NULL DEFAULT '',
                    trashed INTEGER NOT NULL DEFAULT 0, trashed_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS item_collections (
                    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
                    PRIMARY KEY (item_id, collection_id)
                );
                CREATE TABLE IF NOT EXISTS attachments (
                    id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                    source_id TEXT DEFAULT NULL REFERENCES sources(id) ON DELETE SET NULL,
                    external_key TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, filename TEXT NOT NULL,
                    file_path TEXT NOT NULL, mime_type TEXT NOT NULL DEFAULT '',
                    link_mode TEXT NOT NULL DEFAULT 'managed' CHECK(link_mode IN ('managed','linked','external_url')),
                    size_bytes INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sync_fields (
                    item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
                    hashes_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS pdf_translations (
                    id TEXT PRIMARY KEY,
                    attachment_id TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    source_hash TEXT NOT NULL,
                    source_text TEXT NOT NULL DEFAULT '',
                    translated_text TEXT NOT NULL DEFAULT '',
                    blocks_json TEXT NOT NULL DEFAULT '[]',
                    model_label TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE(attachment_id, page_number, source_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_pdf_translations_att_page
                    ON pdf_translations(attachment_id, page_number);
                CREATE TABLE IF NOT EXISTS pdf_annotations (
                    id TEXT PRIMARY KEY,
                    attachment_id TEXT NOT NULL,
                    item_id TEXT NOT NULL DEFAULT '',
                    page_number INTEGER NOT NULL,
                    quote_text TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    color TEXT NOT NULL DEFAULT 'yellow',
                    rects_json TEXT NOT NULL DEFAULT '[]',
                    start_idx INTEGER NOT NULL DEFAULT -1,
                    end_idx INTEGER NOT NULL DEFAULT -1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pdf_annotations_att_page
                    ON pdf_annotations(attachment_id, page_number);
                CREATE TRIGGER IF NOT EXISTS attachments_delete_translations AFTER DELETE ON attachments BEGIN
                    DELETE FROM pdf_translations WHERE attachment_id=old.id;
                END;
                CREATE TRIGGER IF NOT EXISTS attachments_delete_annotations AFTER DELETE ON attachments BEGIN
                    DELETE FROM pdf_annotations WHERE attachment_id=old.id;
                END;
                CREATE TABLE IF NOT EXISTS library_qa_history (
                    id TEXT PRIMARY KEY,
                    item_ids_json TEXT NOT NULL DEFAULT '[]',
                    question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    model_label TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_library_qa_created ON library_qa_history(created_at DESC);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_items_source_ext
                    ON items(source_id, external_key) WHERE external_key!='';
                CREATE INDEX IF NOT EXISTS idx_items_trashed ON items(trashed, updated_at);
                CREATE INDEX IF NOT EXISTS idx_items_doi ON items(doi);
                CREATE INDEX IF NOT EXISTS idx_attachments_item ON attachments(item_id);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_collections_source_ext
                    ON collections(source_id, external_key) WHERE external_key!='';
                CREATE INDEX IF NOT EXISTS idx_item_collections_collection ON item_collections(collection_id);
                CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
                    item_id UNINDEXED, title, title_zh, first_author, corresponding_author, authors, journal,
                    doi, cas_partition, jcr_quartile, tags, notes, abstract, tokenize='unicode61'
                );
                CREATE TRIGGER IF NOT EXISTS items_delete_fts AFTER DELETE ON items BEGIN
                    DELETE FROM items_fts WHERE rowid=old.rowid;
                END;
            """)
            self._migrate_items()
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def _migrate_items(self) -> None:
        def missing_columns():
            return set(_TRANSLATION_FIELDS) - {row["name"] for row in self.db.execute("PRAGMA table_info(items)")}

        if not missing_columns() and self.db.execute("SELECT 1 FROM items_fts LIMIT 1").fetchone():
            return
        with transaction(self.db):
            # Recheck under the write lock in case another connection migrated first.
            missing = missing_columns()
            for field in sorted(missing):
                self.db.execute(f"ALTER TABLE items ADD COLUMN {field} TEXT NOT NULL DEFAULT ''")
            if "title_zh_source" in missing:
                # Old snapshots hashed every nonempty external title. A local translation
                # can predate the first external one, in which case no hash exists yet.
                for row in self.db.execute(
                    """SELECT i.id,i.title_zh,s.hashes_json FROM items i
                    LEFT JOIN sync_fields s ON s.item_id=i.id
                    WHERE i.title_zh!='' AND i.external_key!=''"""
                ):
                    previous = json.loads(row["hashes_json"] or "{}").get("title_zh")
                    digest = hashlib.sha256(row["title_zh"].encode("utf-8")).hexdigest()
                    source = "external" if previous == digest else "manual"
                    self.db.execute("UPDATE items SET title_zh_source=? WHERE id=?", (source, row["id"]))
            for row in self.db.execute("SELECT rowid,* FROM items"):
                self._index_item(row)

    def _index_item(self, row):
        # Keep the original FTS5 columns and the original titles in items for lossless resync.
        text = {field: row[_column(field)] for field in FTS_FIELDS}
        for field in ("title", "title_zh"):
            text[field] = clean_scientific_markup(text[field])
        text["abstract"] += "\n" + row["abstract_zh"]
        text["notes"] += "\n" + row["ai_summary"]
        values = [tokenize_for_fts(text[field]) for field in FTS_FIELDS]
        self.db.execute(
            f"INSERT OR REPLACE INTO items_fts(rowid,item_id,{','.join(FTS_FIELDS)}) "
            f"VALUES (?, ?, {','.join('?' for _ in values)})", [row["rowid"], row["id"], *values],
        )

    def get_ai_settings(self) -> dict:
        try:
            return _ai_settings(json.loads(self.ai_settings_path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return _AI_DEFAULTS.copy()

    def save_ai_settings(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("文献 AI 配置必须为对象。")
        with _path_lock(self.ai_settings_path):
            current = self.get_ai_settings() if self.ai_settings_path.exists() else {}
            settings = _ai_settings({**current, **payload})
            _write_json_atomic(self.ai_settings_path, settings)
            return settings

    def _secrets(self) -> dict:
        try:
            data = json.loads(self.secrets_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
                raise ValueError
            return data
        except FileNotFoundError:
            return {}
        except ValueError:
            raise ValueError("文献源密钥无法读取，请检查 secrets.json。") from None

    def set_source_secret(self, source_id: str, api_key: str) -> None:
        source_id = _required(source_id, "source_id")
        api_key = validate_key(api_key)
        with _path_lock(self.secrets_path):
            data = self._secrets()
            if api_key:
                # The source can predate its key. Item queries join the stored
                # name directly, so redacting only list_sources would miss them.
                with transaction(self.db):
                    self.db.execute(
                        "UPDATE sources SET name=replace(name, ?, '[redacted]') WHERE id=? AND instr(name, ?)>0",
                        (api_key, source_id, api_key),
                    )
                data[source_id] = api_key
            elif data.pop(source_id, None) is None:
                return
            _write_json_atomic(self.secrets_path, data)

    def get_source_secret(self, source_id: str) -> str:
        return self._secrets().get(source_id, "")

    def delete_source_secret(self, source_id: str) -> None:
        self.set_source_secret(source_id, "")

    @staticmethod
    def _source(row, secrets: dict) -> dict:
        source = decode_row(row)
        secret = secrets.get(source["id"], "")
        for field in ("name", "config", "location", "last_sync_error", "last_sync_status"):
            source[field] = _public_config(source[field], secret)
        source["enabled"] = bool(source["enabled"])
        source["auto_sync"] = bool(source["auto_sync"])
        source["has_api_key"] = bool(secret)
        return source

    def upsert_source(self, source_type: str, name: str, location: str = "", *, source_id: str = "",
                      config: dict | None = None, enabled: bool = True, auto_sync: bool = False) -> dict:
        source_id = _required(source_id or uuid4().hex, "source_id")
        source_type = _required(source_type, "文献源类型")
        name = _required(name, "文献源名称")
        if config is not None and not isinstance(config, dict):
            raise ValueError("文献源配置必须为对象。")
        secret = self.get_source_secret(source_id)
        name = _public_config(name, secret)
        location = _public_config(location, secret)
        public = _public_config(config or {}, secret)
        now = utc_now()
        with transaction(self.db):
            self.db.execute(
                """INSERT INTO sources(id,source_type,name,location,config_json,enabled,auto_sync,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                source_type=excluded.source_type,name=excluded.name,location=excluded.location,
                config_json=CASE WHEN ? THEN excluded.config_json ELSE sources.config_json END,
                enabled=excluded.enabled,auto_sync=excluded.auto_sync,updated_at=excluded.updated_at""",
                (source_id, source_type, name, location, json_text(public),
                 bool(enabled), bool(auto_sync), now, now, config is not None),
            )
        return self.get_source(source_id)

    def get_source(self, source_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        return self._source(row, self._secrets()) if row else None

    def list_sources(self) -> list[dict]:
        secrets = self._secrets()
        return [self._source(row, secrets) for row in self.db.execute("SELECT * FROM sources ORDER BY rowid")]

    def update_source_sync_status(self, source_id: str, *, status: str, error: str = "",
                                  item_count: int | None = None, synced_at: str | None = None) -> dict | None:
        secret = self.get_source_secret(source_id)
        error = _public_config(error, secret)
        now = utc_now()
        with transaction(self.db):
            self.db.execute(
                """UPDATE sources SET last_sync_status=?,last_sync_error=?,item_count=COALESCE(?,item_count),
                last_synced_at=?,updated_at=? WHERE id=?""",
                (status, error, item_count, now if synced_at is None else synced_at, now, source_id),
            )
        return self.get_source(source_id)

    def delete_source(self, source_id: str, *, remove_items: bool = False) -> bool:
        files = []
        with transaction(self.db):
            if remove_items:
                files = self._managed_files("source_id=?", (source_id,))
                self.db.execute(
                    """DELETE FROM pdf_annotations
                    WHERE attachment_id IN (
                        SELECT a.id FROM attachments a
                        JOIN items i ON i.id=a.item_id WHERE i.source_id=?
                    )""", (source_id,),
                )
                self.db.execute("DELETE FROM items WHERE source_id=?", (source_id,))
                self.db.execute("DELETE FROM collections WHERE source_id=?", (source_id,))
            deleted = self.db.execute("DELETE FROM sources WHERE id=?", (source_id,)).rowcount
        if deleted:
            self.delete_source_secret(source_id)
            self._unlink_managed(files)
        return bool(deleted)

    def create_collection(self, name: str, *, parent_id: str | None = None, source_id: str | None = None,
                          external_key: str = "", collection_id: str = "") -> dict:
        collection_id = _required(collection_id or uuid4().hex, "collection_id")
        now = utc_now()
        with transaction(self.db):
            self.db.execute(
                """INSERT INTO collections(id,name,parent_id,source_id,external_key,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?)""",
                (collection_id, _required(name, "分类名称"), parent_id or None, source_id or None,
                 external_key, now, now),
            )
            return dict(self.db.execute("SELECT * FROM collections WHERE id=?", (collection_id,)).fetchone())

    def rename_collection(self, collection_id: str, name: str) -> dict:
        with transaction(self.db):
            changed = self.db.execute("UPDATE collections SET name=?,updated_at=? WHERE id=?",
                                      (_required(name, "分类名称"), utc_now(), collection_id))
            if not changed.rowcount:
                raise ValueError("文献分类不存在。")
            return dict(self.db.execute("SELECT * FROM collections WHERE id=?", (collection_id,)).fetchone())

    def delete_collection(self, collection_id: str) -> bool:
        with transaction(self.db):
            return bool(self.db.execute("DELETE FROM collections WHERE id=?", (collection_id,)).rowcount)

    def list_collections(self, source_id: str | None = None) -> list[dict]:
        where = "WHERE c.source_id=?" if source_id else ""
        return [dict(row) for row in self.db.execute(
            f"""SELECT c.*,COUNT(i.id) AS item_count FROM collections c
            LEFT JOIN item_collections ic ON ic.collection_id=c.id
            LEFT JOIN items i ON i.id=ic.item_id AND i.trashed=0
            {where} GROUP BY c.id ORDER BY c.sort_order,c.name COLLATE NOCASE,c.id""",
            (source_id,) if source_id else (),
        )]

    def _set_collections(self, item_id: str, ids: list[str], *, source_id: str | None = None) -> list[str]:
        ids = list(dict.fromkeys(string_list(ids)))
        sql = "DELETE FROM item_collections WHERE item_id=?"
        params = [item_id]
        if source_id:
            sql += " AND collection_id IN (SELECT id FROM collections WHERE source_id=? AND external_key!='')"
            params.append(source_id)
        self.db.execute(sql, params)
        try:
            self.db.executemany("INSERT INTO item_collections VALUES (?,?)", [(item_id, key) for key in ids])
        except sqlite3.IntegrityError:
            raise ValueError("文献或分类不存在。") from None
        return ids

    def set_item_collections(self, item_id: str, collection_ids: list[str]) -> list[str]:
        with transaction(self.db):
            if not self.db.execute("UPDATE items SET updated_at=? WHERE id=?", (utc_now(), item_id)).rowcount:
                raise ValueError("文献不存在。")
            return self._set_collections(item_id, collection_ids)

    def _save_item(self, fields: dict, old: dict | None = None, *, enrich: bool = True) -> str:
        """Write one row and its FTS entry inside the caller's transaction."""
        now = utc_now()
        item = dict(old or {})
        for field, value in fields.items():
            if field not in ITEM_FIELDS:
                raise ValueError(f"不支持的文献字段：{field}。")
            if field == "year":
                if value is not None and type(value) is not int:
                    raise ValueError("year 必须为整数。")
            elif field == "tags":
                value = string_list(value if value is not None else [])
            elif field in ("is_read", "trashed"):
                value = bool(value)
            elif field != "authors":
                if value is not None and not isinstance(value, str):
                    raise ValueError(f"{field} 必须为字符串。")
                value = (value or "").strip()
                if field == "source_id":
                    value = value or None
                elif field == "title_zh_source" and value not in ("", "external", "ai", "manual"):
                    raise ValueError("title_zh_source 必须为空、external、ai 或 manual。")
            item[field] = value
        item["title"] = _required(item.get("title"), "文献标题")
        item["item_type"] = item.get("item_type") or "journalArticle"
        if "trashed" in fields and "trashed_at" not in fields:
            item["trashed_at"] = (item.get("trashed_at") or now) if item["trashed"] else ""

        extra = item.get("extra", "")
        tags = item.get("tags", [])
        if not old or fields.keys() & {"authors", "first_author", "corresponding_author", "extra", "tags"}:
            parsed = parse_metrics_from_text(extra, tags)
            if not item.get("title_zh") and (not old or "title_zh" not in fields):
                item["title_zh"] = parsed["title_zh"]
                if item["title_zh"]:
                    item["title_zh_source"] = "external"
            first = item.get("first_author", "")
            if "authors" in fields and "first_author" not in fields:
                first = ""
            roles = extract_author_roles(
                item.get("authors"), first_author=first,
                corresponding_author=item.get("corresponding_author") or parsed["corresponding_author"],
            )
            item.update(roles)
        if enrich and (not old or "journal" in fields):
            missing = [key for key in METRIC_FIELDS if not item.get(key) and (not old or key not in fields)]
            if missing:
                metrics = lookup_journal_metrics(item.get("journal", ""), issn=item.get("issn", ""),
                                                 extra=extra, tags=tags)
                for key in missing:
                    item[key] = metrics[key]

        values = {
            _column(key): json_text(item[key]) if key in ("authors", "tags") else item[key]
            for key in ITEM_FIELDS if key in item and (not old or item[key] != old[key])
        }
        item_id = old["id"] if old else uuid4().hex
        values["updated_at"] = now
        if old:
            assignments = ",".join(f"{key}=?" for key in values)
            self.db.execute(f"UPDATE items SET {assignments} WHERE id=?", [*values.values(), item_id])
        else:
            values.update(id=item_id, created_at=now)
            self.db.execute(
                f"INSERT INTO items({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                list(values.values()),
            )
        if not old or any(_column(key) in values for key in _SEARCH_FIELDS):
            self._index_item(self.db.execute("SELECT rowid,* FROM items WHERE id=?", (item_id,)).fetchone())
        return item_id

    def add_item(self, title: str, *, title_zh: str = "", authors: list[str] | str | None = None,
                 first_author: str = "", corresponding_author: str = "", journal: str = "",
                 year: int | None = None, volume: str = "", issue: str = "", pages: str = "",
                 doi: str = "", issn: str = "", url: str = "", abstract: str = "", impact_factor: str = "",
                 jcr_quartile: str = "", cas_partition: str = "", tags: list[str] | None = None,
                 notes: str = "", extra: str = "", item_type: str = "journalArticle",
                 source_id: str | None = None, external_key: str = "", project_id: str = "",
                 collection_ids: list[str] | None = None, auto_enrich_metrics: bool = True,
                 abstract_zh: str = "", ai_summary: str = "", title_zh_source: str = "") -> dict:
        supplied = locals()
        with transaction(self.db):
            fields = {key: supplied[key] for key in ITEM_FIELDS if key in supplied}
            item_id = self._save_item(fields, enrich=auto_enrich_metrics)
            if collection_ids:
                self._set_collections(item_id, collection_ids)
            return self.get_item(item_id)

    def update_item(self, item_id: str, **fields) -> dict:
        ids = fields.pop("collection_ids", None)
        if "title_zh" in fields:
            fields.setdefault("title_zh_source", "manual")
        with transaction(self.db):
            row = self.db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
            if not row:
                raise ValueError("文献不存在。")
            self._save_item(fields, decode_row(row))
            if ids is not None:
                self._set_collections(item_id, ids)
            return self.get_item(item_id)

    def _with_details(self, rows) -> list[dict]:
        items = {}
        for row in rows:
            item = decode_row(row)
            for field in ("title", "title_zh"):
                item[field] = clean_scientific_markup(item[field])
            item.update(is_read=bool(item["is_read"]), trashed=bool(item["trashed"]), attachments=[], collection_ids=[])
            items[item["id"]] = item
        ids = list(items)
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            where = f"WHERE item_id IN ({','.join('?' for _ in batch)}) ORDER BY rowid"
            for row in self.db.execute("SELECT * FROM attachments " + where, batch):
                items[row["item_id"]]["attachments"].append(dict(row))
            for row in self.db.execute("SELECT * FROM item_collections " + where, batch):
                items[row["item_id"]]["collection_ids"].append(row["collection_id"])
        return list(items.values())

    def get_item(self, item_id: str) -> dict | None:
        items = self._with_details(self.db.execute(_ITEM_SELECT + " WHERE i.id=?", (item_id,)))
        return items[0] if items else None

    def list_items(self, *, view: str = "all", collection_id: str = "", source_id: str = "",
                   query: str = "", journal: str = "", quartile: str = "", project_id: str = "",
                   limit: int = 200, offset: int = 0) -> list[dict]:
        if view not in VIEWS:
            raise ValueError("文献视图必须为 all、recent、unfiled 或 trash。")
        clauses, params = [VIEWS[view]], []
        for field, value in (("source_id", source_id), ("project_id", project_id)):
            if value:
                clauses.append(f"i.{field}=?")
                params.append(value)
        if collection_id:
            clauses.append("i.id IN (SELECT item_id FROM item_collections WHERE collection_id=?)")
            params.append(collection_id)
        if journal:
            clauses.append("i.journal LIKE ? ESCAPE '!'")
            params.append(_like(journal.strip()))
        if quartile:
            clauses.append("(i.jcr_quartile LIKE ? ESCAPE '!' OR i.cas_partition LIKE ? ESCAPE '!')")
            params.extend([_like(quartile.strip())] * 2)
        order = {"recent": "last_opened_at", "trash": "trashed_at"}.get(view, "updated_at")
        sort = f"i.{order} DESC,i.rowid DESC"
        where = " WHERE " + " AND ".join(clauses)
        page = [max(1, int(limit)), max(0, int(offset))]
        query = (query or "").strip()
        if re.fullmatch(r"10\.\d{4,9}/\S+", query, re.I):
            # FTS disjoins the parts of a DOI, including the common '10' prefix.
            where += " AND i.doi=? COLLATE NOCASE"
            params.append(query)
        elif query:
            match = build_fts_query(query)
            if match:
                sql = _ITEM_SELECT + " JOIN items_fts ON items_fts.rowid=i.rowid" + where + " AND items_fts MATCH ?"
                rank = "rank," if view != "recent" else ""
                try:
                    rows = self.db.execute(sql + f" ORDER BY {rank}{sort} LIMIT ? OFFSET ?",
                                           [*params, match, *page]).fetchall()
                    if rows or (offset and self.db.execute(sql + " LIMIT 1", [*params, match]).fetchone()):
                        return self._with_details(rows)
                except sqlite3.OperationalError as error:
                    if "fts5" not in str(error).lower():
                        raise
            where += " AND (" + " OR ".join(f"i.{_column(key)} LIKE ? ESCAPE '!'" for key in _SEARCH_FIELDS) + ")"
            params.extend([_like(query)] * len(_SEARCH_FIELDS))
        return self._with_details(self.db.execute(
            _ITEM_SELECT + where + f" ORDER BY {sort} LIMIT ? OFFSET ?", [*params, *page],
        ))

    def search_items(self, query: str = "", *, journal: str = "", quartile: str = "", limit: int = 15) -> list[dict]:
        return self.list_items(query=query, journal=journal, quartile=quartile, limit=limit)

    def mark_opened(self, item_id: str) -> dict | None:
        with transaction(self.db):
            now = utc_now()
            self.db.execute("UPDATE items SET is_read=1,last_opened_at=?,updated_at=? WHERE id=?", (now, now, item_id))
            return self.get_item(item_id)

    def _set_trashed(self, item_id: str, trashed: bool) -> bool:
        with transaction(self.db):
            now = utc_now()
            return bool(self.db.execute(
                "UPDATE items SET trashed=?,trashed_at=?,updated_at=? WHERE id=?",
                (trashed, now if trashed else "", now, item_id),
            ).rowcount)

    def trash_item(self, item_id: str) -> bool:
        return self._set_trashed(item_id, True)

    def restore_item(self, item_id: str) -> bool:
        return self._set_trashed(item_id, False)

    def _managed_files(self, where: str, params: tuple) -> list:
        return self.db.execute(
            f"""SELECT item_id,file_path FROM attachments WHERE link_mode='managed'
            AND item_id IN (SELECT id FROM items WHERE {where})""", params,
        ).fetchall()

    def _delete_items(self, where: str, params: tuple) -> int:
        with transaction(self.db):
            files = self._managed_files(where, params)
            self.db.execute(
                "DELETE FROM pdf_annotations WHERE attachment_id IN "
                "(SELECT a.id FROM attachments a JOIN items i ON i.id=a.item_id WHERE "
                + where.replace("id=?", "i.id=?", 1) + ")",
                params,
            )
            count = self.db.execute("DELETE FROM items WHERE " + where, params).rowcount
        self._unlink_managed(files)
        return count

    def delete_item_permanently(self, item_id: str) -> bool:
        return bool(self._delete_items("id=?", (item_id,)))

    def empty_trash(self) -> int:
        return self._delete_items("trashed=1", ())

    def _managed_dir(self, item_id: str) -> Path:
        folder = self.attachments_dir / item_id
        # Both the attachments root and the item directory may have been replaced
        # with symlinks or Windows junctions since the attachment was saved.
        if (folder.parent != self.attachments_dir or folder.name != item_id or item_id in (".", "..")
                or self.attachments_dir.resolve() != self.attachments_dir or folder.resolve() != folder):
            raise ValueError("托管附件目录无效。")
        return folder

    def _unlink_managed(self, files):
        for row in files:
            path = Path(row["file_path"])
            try:
                folder = self._managed_dir(row["item_id"])
                if path.parent == folder and path.resolve().parent == folder and path.is_file():
                    path.unlink(missing_ok=True)
            except (ValueError, RuntimeError, OSError):
                # A stale or inaccessible file must never redirect cleanup to a linked original.
                continue

    def _copy_file(self, item_id: str, source: Path) -> Path:
        if not source.is_file():
            raise ValueError("附件文件不存在。")
        folder = self._managed_dir(item_id)
        folder.mkdir(exist_ok=True)
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]|\.\.+', "_", source.name).strip(" .") or "attachment"
        if PureWindowsPath(name).is_reserved():
            name = "_" + name
        target = folder / name
        sequence = 1
        while True:
            try:
                stream = target.open("xb")
                break
            except FileExistsError:
                sequence += 1
                target = folder / f"{Path(name).stem} ({sequence}){Path(name).suffix}"
        try:
            with stream, source.open("rb") as original:
                shutil.copyfileobj(original, stream)
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return target

    def _write_attachment(self, item_id: str, file_path: str, *, title: str, mime_type: str, link_mode: str,
                          source_id: str | None, external_key: str, attachment_id: str = "", filename: str = "") -> dict:
        if link_mode == "external_url":
            filename = filename or PureWindowsPath(unquote(urlsplit(file_path).path)).name or "link"
            size = 0
        else:
            path = Path(file_path)
            filename = filename or PureWindowsPath(file_path).name or "attachment"
            try:
                size = path.stat().st_size if path.is_file() else 0
            except OSError:
                size = 0
        mime_type = mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        attachment_id = attachment_id or uuid4().hex
        self.db.execute(
            """INSERT INTO attachments(id,item_id,source_id,external_key,title,filename,file_path,mime_type,
            link_mode,size_bytes,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title,filename=excluded.filename,
            file_path=excluded.file_path,mime_type=excluded.mime_type,link_mode=excluded.link_mode,
            size_bytes=excluded.size_bytes""",
            (attachment_id, item_id, source_id or None, external_key, title or filename, filename, file_path,
             mime_type, link_mode, size, utc_now()),
        )
        return self.get_attachment(attachment_id)

    def add_attachment(self, item_id: str, file_path: str, *, copy_file: bool = True, title: str = "",
                       mime_type: str = "", link_mode: str = "", source_id: str | None = None,
                       external_key: str = "") -> dict:
        file_path = _required(str(file_path or ""), "附件路径")
        remote = link_mode == "external_url" or re.match(r"https?://", file_path, re.I)
        copied = None
        try:
            with transaction(self.db):
                if not self.db.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
                    raise ValueError("文献不存在。")
                if copy_file and not remote:
                    copied = self._copy_file(item_id, Path(file_path))
                    file_path = str(copied)
                mode = "managed" if copied else "external_url" if remote else "linked"
                return self._write_attachment(
                    item_id, file_path, title=title, mime_type=mime_type, link_mode=mode,
                    source_id=source_id, external_key=external_key,
                )
        except Exception:
            if copied:
                self._unlink_managed([{"item_id": item_id, "file_path": str(copied)}])
            raise

    def get_attachment(self, attachment_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM attachments WHERE id=?", (attachment_id,)).fetchone()
        return dict(row) if row else None

    def list_attachments(self, item_id: str) -> list[dict]:
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM attachments WHERE item_id=? ORDER BY rowid", (item_id,),
        )]

    def delete_attachment(self, attachment_id: str, *, delete_managed_file: bool = True) -> bool:
        with transaction(self.db):
            entry = self.get_attachment(attachment_id)
            if not entry:
                return False
            self.db.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
        if delete_managed_file and entry["link_mode"] == "managed":
            self._unlink_managed([entry])
        return True

    def add_pdf_annotation(self, attachment_id: str, page_number: int, quote_text: str, *,
                           item_id: str = "", note: str = "", color: str = "yellow",
                           rects: list[dict] | None = None, start_idx: int = -1,
                           end_idx: int = -1) -> dict:
        attachment_id = _required(attachment_id, "attachment_id")
        quote_text = _required(quote_text, "引用文字")
        if type(page_number) is not int or page_number < 1:
            raise ValueError("页码必须为大于等于 1 的整数。")
        if not isinstance(color, str) or color not in ANNOTATION_COLORS:
            raise ValueError("标注颜色无效。")
        if not isinstance(note, str) or not isinstance(item_id, str):
            raise ValueError("标注文字必须为字符串。")
        if type(start_idx) is not int or type(end_idx) is not int:
            raise ValueError("文本索引必须为整数。")
        if rects is None:
            rects = []
        if not isinstance(rects, list):
            raise ValueError("标注坐标必须为对象列表。")
        normalized_rects = []
        for rect in rects:
            if not isinstance(rect, dict) or set(rect) != {"x", "y", "w", "h"}:
                raise ValueError("标注坐标必须包含 x、y、w、h。")
            values = [rect[key] for key in ("x", "y", "w", "h")]
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   or not math.isfinite(float(value)) or not 0 <= float(value) <= 1 for value in values):
                raise ValueError("标注坐标必须归一化在 0 到 1 之间。")
            if rect["x"] + rect["w"] > 1 or rect["y"] + rect["h"] > 1:
                raise ValueError("标注坐标超出页面范围。")
            normalized_rects.append({key: float(rect[key]) for key in ("x", "y", "w", "h")})
        with transaction(self.db):
            attachment = self.db.execute(
                "SELECT item_id FROM attachments WHERE id=?", (attachment_id,)
            ).fetchone()
            if not attachment:
                raise ValueError("附件不存在。")
            resolved_item_id = item_id.strip() or attachment["item_id"]
            annotation_id = uuid4().hex
            now = utc_now()
            self.db.execute(
                """INSERT INTO pdf_annotations(
                    id,attachment_id,item_id,page_number,quote_text,note,color,rects_json,
                    start_idx,end_idx,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (annotation_id, attachment_id, resolved_item_id, page_number, quote_text.strip(),
                 note, color, json_text(normalized_rects), start_idx, end_idx, now, now),
            )
            return self._decode_pdf_annotation(
                self.db.execute("SELECT * FROM pdf_annotations WHERE id=?", (annotation_id,)).fetchone()
            )

    @staticmethod
    def _decode_pdf_annotation(row) -> dict | None:
        if row is None:
            return None
        result = dict(row)
        try:
            result["rects"] = json.loads(result.pop("rects_json") or "[]")
        except (TypeError, ValueError):
            result["rects"] = []
        return result

    def update_pdf_annotation(self, annotation_id: str, *, note: str | None = None,
                              color: str | None = None) -> dict:
        annotation_id = _required(annotation_id, "annotation_id")
        if note is not None and not isinstance(note, str):
            raise ValueError("标注文字必须为字符串。")
        if color is not None and (not isinstance(color, str) or color not in ANNOTATION_COLORS):
            raise ValueError("标注颜色无效。")
        with transaction(self.db):
            current = self.db.execute(
                "SELECT * FROM pdf_annotations WHERE id=?", (annotation_id,)
            ).fetchone()
            if not current:
                raise ValueError("标注不存在。")
            fields, values = [], []
            if note is not None:
                fields.append("note=?")
                values.append(note)
            if color is not None:
                fields.append("color=?")
                values.append(color)
            fields.append("updated_at=?")
            values.append(utc_now())
            values.append(annotation_id)
            self.db.execute(
                "UPDATE pdf_annotations SET " + ",".join(fields) + " WHERE id=?", values
            )
            return self._decode_pdf_annotation(
                self.db.execute("SELECT * FROM pdf_annotations WHERE id=?", (annotation_id,)).fetchone()
            )

    def list_pdf_annotations(self, attachment_id: str, *, page_number: int | None = None) -> list[dict]:
        attachment_id = _required(attachment_id, "attachment_id")
        sql = "SELECT * FROM pdf_annotations WHERE attachment_id=?"
        params: list = [attachment_id]
        if isinstance(page_number, int) and page_number > 0:
            sql += " AND page_number=?"
            params.append(page_number)
        sql += " ORDER BY page_number ASC, created_at ASC"
        return [self._decode_pdf_annotation(row) for row in self.db.execute(sql, params)]

    def delete_pdf_annotation(self, annotation_id: str) -> bool:
        with transaction(self.db):
            return bool(self.db.execute(
                "DELETE FROM pdf_annotations WHERE id=?", (annotation_id,)
            ).rowcount)

    def count_pdf_annotations(self, attachment_id: str) -> int:
        attachment_id = _required(attachment_id, "attachment_id")
        return int(self.db.execute(
            "SELECT COUNT(*) FROM pdf_annotations WHERE attachment_id=?", (attachment_id,)
        ).fetchone()[0])

    def get_pdf_translation(self, attachment_id: str, page_number: int, *, source_hash: str = "") -> dict | None:
        sql = "SELECT * FROM pdf_translations WHERE attachment_id=? AND page_number=?"
        params = [attachment_id, page_number]
        if source_hash:
            sql += " AND source_hash=?"
            params.append(source_hash)
        row = self.db.execute(sql + " ORDER BY updated_at DESC,rowid DESC LIMIT 1", params).fetchone()
        return decode_row(row) if row else None

    def save_pdf_translation(self, attachment_id: str, page_number: int, *, source_hash: str, source_text: str,
                             translated_text: str, blocks: list[dict] | None = None, model_label: str = "") -> dict:
        attachment_id = _required(attachment_id, "attachment_id")
        source_hash = _required(source_hash, "source_hash")
        if type(page_number) is not int or page_number < 0:
            raise ValueError("页码必须为非负整数。")
        with transaction(self.db):
            self.db.execute(
                """INSERT INTO pdf_translations(id,attachment_id,page_number,source_hash,source_text,
                translated_text,blocks_json,model_label,updated_at) VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(attachment_id,page_number,source_hash) DO UPDATE SET
                source_text=excluded.source_text,translated_text=excluded.translated_text,
                blocks_json=excluded.blocks_json,model_label=excluded.model_label,updated_at=excluded.updated_at""",
                (uuid4().hex, attachment_id, page_number, source_hash, source_text, translated_text,
                 _json_objects(blocks), model_label, utc_now()),
            )
            self.db.execute(
                "DELETE FROM pdf_translations WHERE attachment_id=? AND page_number=? AND source_hash!=?",
                (attachment_id, page_number, source_hash),
            )
            return self.get_pdf_translation(attachment_id, page_number, source_hash=source_hash)

    def list_translated_pages(self, attachment_id: str) -> list[int]:
        return [row[0] for row in self.db.execute(
            "SELECT DISTINCT page_number FROM pdf_translations WHERE attachment_id=? ORDER BY page_number",
            (attachment_id,),
        )]

    def add_qa_record(self, item_ids: list[str], question: str, answer: str, *, sources: list[dict] | None = None,
                      model_label: str = "") -> dict:
        qa_id = uuid4().hex
        with transaction(self.db):
            self.db.execute(
                """INSERT INTO library_qa_history(id,item_ids_json,question,answer,sources_json,model_label,created_at)
                VALUES (?,?,?,?,?,?,?)""",
                (qa_id, json_text(string_list(item_ids)), _required(question, "问题"), _required(answer, "回答"),
                 _json_objects(sources), model_label, utc_now()),
            )
            return decode_row(self.db.execute("SELECT * FROM library_qa_history WHERE id=?", (qa_id,)).fetchone())

    def list_qa_records(self, *, item_id: str = "", limit: int = 30) -> list[dict]:
        sql = "SELECT * FROM library_qa_history"
        params = []
        if item_id:
            sql += " WHERE EXISTS (SELECT 1 FROM json_each(item_ids_json) WHERE value=?)"
            params.append(item_id)
        sql += " ORDER BY created_at DESC,rowid DESC LIMIT ?"
        return [decode_row(row) for row in self.db.execute(sql, [*params, max(0, int(limit))])]

    def delete_qa_record(self, qa_id: str) -> bool:
        with transaction(self.db):
            return bool(self.db.execute("DELETE FROM library_qa_history WHERE id=?", (qa_id,)).rowcount)

    def _sync_attachments(self, source_id: str, item_id: str, attachments: list[dict], remove_missing: bool) -> int:
        existing = {row["external_key"] or row["file_path"]: row["id"] for row in self.db.execute(
            """SELECT id,external_key,file_path FROM attachments
            WHERE item_id=? AND source_id=? AND link_mode!='managed'""", (item_id, source_id),
        )}
        seen = set()
        for attachment in attachments:
            path = str(attachment.get("file_path") or attachment.get("url") or "").strip()
            if not path:
                continue
            key = attachment.get("external_key") or path
            if key in seen:
                continue
            seen.add(key)
            remote = attachment.get("link_mode") == "external_url" or re.match(r"https?://", path, re.I)
            self._write_attachment(
                item_id, path, title=attachment.get("title") or "", filename=attachment.get("filename") or "",
                mime_type=attachment.get("mime_type") or "", link_mode="external_url" if remote else "linked",
                source_id=source_id, external_key=key, attachment_id=existing.pop(key, ""),
            )
        if remove_missing:
            self.db.executemany("DELETE FROM attachments WHERE id=?", [(key,) for key in existing.values()])
        return len(seen)

    def _sync_collections(self, source_id: str, collections: list[dict], remove_missing: bool) -> dict:
        ids = {row["external_key"]: row["id"] for row in self.db.execute(
            "SELECT id,external_key FROM collections WHERE source_id=? AND external_key!=''", (source_id,),
        )}
        now = utc_now()
        parents = {}
        # Allocate every ID before linking children: connectors need not emit parents first.
        for order, collection in enumerate(collections):
            key = _required(collection.get("external_key"), "分类外部标识")
            parents[key] = collection.get("parent_external_key")
            ids.setdefault(key, uuid4().hex)
            self.db.execute(
                """INSERT INTO collections(id,source_id,external_key,name,sort_order,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,sort_order=excluded.sort_order,updated_at=excluded.updated_at""",
                (ids[key], source_id, key, _required(collection.get("name"), "分类名称"), order, now, now),
            )
        if remove_missing:
            for key in ids.keys() - parents.keys():
                self.db.execute("DELETE FROM collections WHERE id=?", (ids.pop(key),))
        for key, parent in parents.items():
            self.db.execute("UPDATE collections SET parent_id=? WHERE id=?",
                            (ids.get(parent) if parent != key else None, ids[key]))
        return ids

    def _merge_external(self, data: dict, old: dict | None, previous: dict) -> str:
        # Connectors may include the same inferred IF on every run. Only a changed,
        # nonempty incoming value should replace a local correction. Do not duplicate notes.
        if data.get("extra") or data.get("tags"):
            parsed = parse_metrics_from_text(data.get("extra", ""), data.get("tags"))
            for field, value in parsed.items():
                if value and not data.get(field):
                    data[field] = value
        # Source labels are local metadata, never supplied by a connector.
        data.pop("title_zh_source", None)
        if old:
            if old["title_zh"] and old["title_zh_source"] in ("ai", "manual"):
                data.pop("title_zh", None)
            for field in ("abstract_zh", "ai_summary"):
                if old[field]:
                    data.pop(field, None)
        hashes = dict(previous)
        for field in LOCAL_FIELDS:
            value = (data.get(field) or "").strip()
            if not value:
                data.pop(field, None)
                continue
            digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
            if old and old[field] and digest == previous.get(field):
                data.pop(field)
            hashes[field] = digest
        if data.get("title_zh"):
            data["title_zh_source"] = "external"
        item_id = self._save_item(data, old)
        if hashes != previous:
            self.db.execute(
                """INSERT INTO sync_fields(item_id,hashes_json) VALUES (?,?)
                ON CONFLICT(item_id) DO UPDATE SET hashes_json=excluded.hashes_json""", (item_id, json_text(hashes)),
            )
        return item_id

    def sync_external_snapshot(self, source_id: str, *, collections: list[dict], items: list[dict],
                               remove_missing: bool = False) -> dict:
        added = updated = attachments = 0
        with transaction(self.db):
            if not self.db.execute("SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone():
                raise ValueError("文献源不存在。")
            ids = self._sync_collections(source_id, collections, remove_missing)
            seen = set()
            for entry in items:
                key = _required(entry.get("external_key"), "文献外部标识")
                if key in seen:
                    raise ValueError("同一快照中的文献外部标识不能重复。")
                seen.add(key)
                row = self.db.execute(
                    """SELECT i.*,sf.hashes_json FROM items i LEFT JOIN sync_fields sf ON sf.item_id=i.id
                    WHERE i.source_id=? AND i.external_key=?""", (source_id, key),
                ).fetchone()
                previous = {}
                old = None
                if row:
                    old = dict(row)
                    previous = json.loads(old.pop("hashes_json") or "{}")
                    old = decode_row(old)
                    updated += 1
                else:
                    added += 1
                data = {field: entry[field] for field in ITEM_FIELDS if field in entry
                        and field not in ("last_opened_at", "is_read", "project_id", "trashed_at")}
                if entry.get("last_opened_at") and (not old or entry["last_opened_at"] > old["last_opened_at"]):
                    data["last_opened_at"] = entry["last_opened_at"]
                if entry.get("is_read") or data.get("last_opened_at"):
                    data["is_read"] = True
                data.update(source_id=source_id, external_key=key, trashed=bool(entry.get("trashed")))
                item_id = self._merge_external(data, old, previous)
                if "collection_external_keys" in entry or remove_missing:
                    keys = entry.get("collection_external_keys") or []
                    self._set_collections(item_id, [ids[k] for k in keys if k in ids], source_id=source_id)
                if "attachments" in entry or remove_missing:
                    attachments += self._sync_attachments(source_id, item_id, entry.get("attachments") or [], remove_missing)
            now = utc_now()
            if remove_missing:
                # Treat absence as a reversible deletion. Managed copies survive until the trash is emptied.
                missing = [row["id"] for row in self.db.execute(
                    "SELECT id,external_key FROM items WHERE source_id=? AND external_key!='' AND trashed=0",
                    (source_id,),
                ) if row["external_key"] not in seen]
                self.db.executemany("UPDATE items SET trashed=1,trashed_at=?,updated_at=? WHERE id=?",
                                    [(now, now, key) for key in missing])
            total = self.db.execute("SELECT COUNT(*) FROM items WHERE source_id=? AND trashed=0",
                                    (source_id,)).fetchone()[0]
            self.db.execute(
                """UPDATE sources SET item_count=?,last_synced_at=?,last_sync_status='ok',
                last_sync_error='',updated_at=? WHERE id=?""", (total, now, now, source_id),
            )
        return {"added": added, "updated": updated, "collections": len(collections),
                "attachments": attachments, "total_items": total}

    def export_state(self, *, view: str = "all", collection_id: str = "", source_id: str = "",
                     query: str = "", limit: int = 300) -> dict:
        filters = {"view": view, "collection_id": collection_id, "source_id": source_id, "query": query, "limit": limit}
        counts = {name: self.db.execute("SELECT COUNT(*) FROM items i WHERE " + where).fetchone()[0]
                  for name, where in VIEWS.items()}
        return {
            "counts": counts, "sources": self.list_sources(), "collections": self.list_collections(),
            "items": self.list_items(**filters), "filter": filters,
        }


def open_library_store(data_root: Path) -> LiteratureLibraryStore:
    return LiteratureLibraryStore(Path(data_root) / LIBRARY_DIR_NAME)
