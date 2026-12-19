"""Read reference libraries and exports into the writing library's snapshot format."""

from __future__ import annotations

import configparser
import hashlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from html.parser import HTMLParser
from pathlib import Path, PureWindowsPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

from fireflyccw.writing.journal_metrics import extract_author_roles, lookup_journal_metrics, parse_metrics_from_text
from fireflyccw.writing.literature import (
    LiteratureError, _atom_text, _authors, _doi, _json, _openalex_item, _read, _redact, _similar,
    format_bibtex, format_gbt7714, lookup_crossref, search_arxiv,
)
from fireflyccw.writing.literature_settings import DEFAULTS, LiteratureSettings, validate_key

_LOCAL_API = "http://127.0.0.1:23119"
_DOI = re.compile(r"10\.\d{4,9}/[^\s<>\"，。；]+", re.I)


class ConnectorError(ValueError):
    """Only fixed, credential-free messages may cross the frontend boundary."""


def _endnote_value(value) -> str:
    """Make one EndNote Tagged Format value safe to write as one line."""
    return _text(value).replace("\r", " ").replace("\n", " ").strip()


def _endnote_item_type(value) -> str:
    name = re.sub(r"[\s_-]", "", _text(value).casefold())
    return {
        "journalarticle": "Journal Article",
        "article": "Journal Article",
        "conferencepaper": "Conference Paper",
        "inproceedings": "Conference Paper",
        "conference": "Conference Paper",
        "book": "Book",
        "monograph": "Book",
        "thesis": "Thesis",
        "phdthesis": "Thesis",
        "mastersthesis": "Thesis",
        "manuscript": "Manuscript",
        "preprint": "Unpublished Work",
    }.get(name, "Generic")


def format_endnote_enw(items: list[dict], *, group_label: str = "") -> str:
    """Format FireFlyCCW item dictionaries as EndNote Tagged Format records."""
    if not isinstance(items, list) or not items:
        raise ConnectorError("没有可导出的 EndNote 文献。")
    records = []
    group_label = _endnote_value(group_label)
    fields = (
        ("%T", "title"),
        ("%Q", "title_zh"),
        ("%J", "journal"),
        ("%D", "year"),
        ("%V", "volume"),
        ("%N", "issue"),
        ("%P", "pages"),
        ("%R", "doi"),
        ("%@", "issn"),
        ("%U", "url"),
        ("%X", "abstract"),
        ("%Z", "notes"),
    )
    for item in items:
        if not isinstance(item, dict):
            raise ConnectorError("EndNote 导出项必须为文献对象。")
        lines = [f"%0 {_endnote_item_type(item.get('item_type'))}"]
        for tag, key in fields:
            value = _endnote_value(item.get(key))
            if value:
                lines.append(f"{tag} {value}")
        authors = item.get("authors") or []
        if isinstance(authors, str):
            authors = _split(authors)
        for author in authors:
            author = _endnote_value(author)
            if author:
                lines.append(f"%A {author}")
        tags = item.get("tags") or []
        if isinstance(tags, str):
            tags = _keywords(tags)
        for tag in [*tags, group_label]:
            tag = _endnote_value(tag)
            if tag:
                lines.append(f"%K {tag}")
        for attachment in item.get("attachments") or []:
            if not isinstance(attachment, dict):
                continue
            path = _endnote_value(attachment.get("file_path") or attachment.get("path") or attachment.get("url"))
            if path:
                lines.append(f"%> {path}")
        records.append("\n".join(lines))
    return "\n\n".join(records) + "\n"


def find_endnote_executable() -> Path | None:
    """Find EndNote through its registered .ENW/.ENL handlers without writing anything."""
    candidates = []
    if os.name == "nt":
        try:
            import winreg
            for key_name in (r"EndNotePlus.ENW\shell\open\command", r"EndNotePlus.ENL\shell\open\command"):
                try:
                    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, key_name) as key:
                        command = winreg.QueryValueEx(key, "")[0]
                except OSError:
                    continue
                matches = re.findall(r'"([^"]+?\.exe)"|([A-Za-z]:\\.*?\.exe)', command, flags=re.I)
                candidates.extend(Path(a or b) for a, b in matches)
        except (ImportError, OSError):
            pass
        for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"),
                     os.environ.get("ProgramFiles(x86)")):
            if root:
                base = Path(root)
                candidates.extend((
                    base / "EndNote" / "EndNote.exe",
                    base / "Clarivate" / "EndNote" / "EndNote.exe",
                    base / "EndNote X9" / "EndNote.exe",
                ))
    for candidate in candidates:
        try:
            if candidate.is_file() and candidate.suffix.casefold() == ".exe":
                return candidate
        except OSError:
            continue
    return None


def push_items_to_endnote(items: list[dict], *, out_dir: Path, launcher=None, group_label: str = "") -> dict:
    if not isinstance(items, list) or not items:
        raise ConnectorError("没有可推送到 EndNote 的文献。")
    directory = Path(out_dir).expanduser().resolve() / "endnote_push"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        name = datetime.now().strftime("fireflyccw-%Y%m%d-%H%M%S-%f.enw")
        enw_path = directory / name
        enw_path.write_text(format_endnote_enw(items, group_label=group_label), encoding="utf-8")
    except OSError as error:
        raise ConnectorError(f"无法生成 EndNote .enw 文件：{error}") from None
    exe = find_endnote_executable()
    if launcher is not None:
        try:
            launched = bool(launcher(exe, enw_path))
        except Exception as error:
            raise ConnectorError(f"调用 EndNote 启动器失败，已保留文件：{enw_path}") from error
        if not launched:
            raise ConnectorError(f"EndNote 启动器未确认导入，已保留文件：{enw_path}")
    elif exe is not None:
        try:
            subprocess.Popen([str(exe), str(enw_path)])
        except OSError as error:
            raise ConnectorError(f"无法启动 EndNote，已保留文件：{enw_path}（可手动双击导入）") from error
    elif os.name == "nt":
        try:
            os.startfile(str(enw_path))
        except OSError as error:
            raise ConnectorError(f"未找到 EndNote，已保留文件：{enw_path}（请手动双击导入）") from error
    else:
        raise ConnectorError(f"未找到 EndNote，已保留文件：{enw_path}（请在 Windows 上手动导入）")
    return {"pushed": len(items), "enw_path": str(enw_path), "executable": str(exe) if exe else ""}


def _guard(message):
    def decorate(func):
        @wraps(func)
        def guarded(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except ConnectorError:
                raise
            except Exception:
                pass
            raise ConnectorError(message) from None
        return guarded
    return decorate


def _text(value):
    return "" if value is None else str(value).strip()


def _unique(values):
    return list(dict.fromkeys(s for v in values if (s := _text(v))))


def _split(value):
    return _unique(re.split(r"[\r\n;；]+", _text(value)))


def _keywords(value):
    return _unique(re.split(r"[,，;；\r\n]+", value)) if isinstance(value, str) else _unique(value or [])


def _clean_doi(value):
    match = _DOI.search(_doi(value))
    if not match:
        return ""
    doi = match[0].rstrip(".,;")
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    return doi


def _key(*parts):
    return hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()[:24]


class _NoteParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "br", "div", "li", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")


def _plain(value):
    parser = _NoteParser()
    parser.feed(_text(value))
    parser.close()
    return "\n".join(s.strip() for s in "".join(parser.parts).splitlines() if s.strip())


def _collection(key, name, parent=None):
    return {"external_key": _text(key), "name": _text(name), "parent_external_key": _text(parent) or None}


def _snapshot(items, collections=()):
    # Exports can contain duplicate citation keys or multiple copies of one DOI.
    counts = defaultdict(lambda: 1)
    used = set()
    result = []
    for item in items:
        base = item["external_key"]
        while item["external_key"] in used:
            counts[base] += 1
            item["external_key"] = f"{base}:{counts[base]}"
        used.add(item["external_key"])
        result.append(item)
    return {"collections": list(collections), "items": result}


def _item(key="", *, authors=(), tags=(), attachments=(), collection_external_keys=(),
          trashed=False, allow_online=False, timeout=8, **fields):
    result = {name: _text(fields.get(name)) for name in (
        "item_type", "title", "title_zh", "journal", "volume", "issue", "pages", "issn",
        "url", "abstract", "notes", "extra",
    )}
    result["item_type"] = result["item_type"] or "journalArticle"
    year = re.search(r"(?<!\d)([12]\d{3})(?!\d)", _text(fields.get("year")))
    doi = _clean_doi(fields.get("doi"))
    tags = _keywords(tags)
    extra = result["extra"]
    parsed = parse_metrics_from_text(extra, tags)
    metrics = lookup_journal_metrics(result["journal"], issn=result["issn"], extra=extra,
                                     tags=tags, allow_online=allow_online, timeout=timeout)
    roles = extract_author_roles(
        _split(authors) if isinstance(authors, str) else [_text(a) for a in authors or [] if _text(a)],
        first_author=_text(fields.get("first_author")),
        corresponding_author=_text(fields.get("corresponding_author") or parsed.get("corresponding_author")),
        extra=extra,
    )
    result.update(
        external_key=_text(key) or doi or _key(result["title"], roles["authors"], result["url"], fields.get("year")),
        doi=doi, year=int(year[1]) if year else None, authors=roles["authors"],
        first_author=_text(roles["first_author"]), corresponding_author=_text(roles["corresponding_author"]),
        title_zh=result["title_zh"] or _text(parsed.get("title_zh")), tags=tags,
        collection_external_keys=_unique(collection_external_keys), trashed=bool(trashed),
        attachments=[entry for entry in attachments if entry],
    )
    result["title"] = result["title"] or result["title_zh"] or doi or "无标题文献"
    for name in ("impact_factor", "jcr_quartile", "cas_partition"):
        result[name] = _text(fields.get(name) or parsed.get(name) or metrics.get(name))
    return result


def _under(root, relative):
    """Resolve a library-relative path without following traversal or symlinks outside it."""
    relative = relative.replace("\\", "/")
    if (not relative or "\0" in relative or PureWindowsPath(relative).anchor
            or ".." in relative.split("/") or (os.name == "nt" and ":" in relative)):
        return ""
    if root is None:
        return relative
    root = Path(root).resolve()
    target = (root / relative).resolve()
    return str(target) if target != root and target.is_relative_to(root) else ""


def _attachment(path, *, key="", title="", filename="", mime="", base=None, pdf_dir=None):
    path = _text(path)
    if not path or "\0" in path:
        return None
    remote = path.lower().startswith(("http://", "https://"))
    if path.lower().startswith("internal-pdf://"):
        path = _under(pdf_dir, unquote(path[15:]).lstrip("/"))
    elif path.lower().startswith("file://"):
        uri = urlsplit(path)
        path = unquote(uri.path)
        if uri.netloc and uri.netloc != "localhost":
            path = "//" + uri.netloc + path
        elif re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]
    elif not remote and not (Path(path).is_absolute() or PureWindowsPath(path).is_absolute()):
        if "://" in path:
            return None
        path = _under(base, path)
    if not path:
        return None
    name = PureWindowsPath(_text(filename) or (unquote(urlsplit(path).path) if remote else path)).name
    return {
        "external_key": _text(key) or _key(path), "title": _text(title) or name or path,
        "filename": name, "file_path": path, "mime_type": _text(mime) or mimetypes.guess_type(name)[0] or "",
        "link_mode": "external_url" if remote else "linked",
    }


def _files(paths, **kwargs):
    return [_attachment(path, **kwargs) for path in _unique(paths)]


# Discovery and read-only database snapshots

def _zotero_profiles():
    if not os.environ.get("APPDATA"):
        return
    root = Path(os.environ["APPDATA"]) / "Zotero" / "Zotero"
    ini = configparser.ConfigParser(interpolation=None)
    try:
        ini.read(root / "profiles.ini", encoding="utf-8-sig")
    except (configparser.Error, UnicodeError, OSError):
        return
    for section in ini.sections():
        profile = ini[section].get("Path")
        if not profile or not section.lower().startswith("profile"):
            continue
        try:
            prefs = (root / profile / "prefs.js").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        paths = {}
        for name, value in re.findall(
            r'user_pref\(\s*"extensions\.zotero\.(dataDir|baseAttachmentPath)"\s*,\s*("(?:\\.|[^"\\])*")\s*\)', prefs
        ):
            try:
                paths[name] = Path(json.loads(value)).expanduser()
            except ValueError:
                continue
        yield paths


def detect_zotero_data_dirs() -> list[dict]:
    default = Path.home() / "Zotero"
    candidates = [default, *(p["dataDir"] for p in _zotero_profiles() if "dataDir" in p)]
    found = {}
    for path in candidates:
        try:
            path = path.resolve()
            db = path / "zotero.sqlite"
            if db.is_file():
                found[path] = {"type": "zotero_local", "name": "Zotero 本地文库", "path": str(path),
                               "db_path": str(db), "has_storage": (path / "storage").is_dir()}
        except (OSError, ValueError):
            continue
    return list(found.values())


def _endnote_archive_files(archive):
    # Only use known table names, never archive paths as extraction targets.
    return {PureWindowsPath(name).name.lower(): name for name in archive.namelist()}


def _endnote_data_dir(path):
    if path.suffix.lower() == ".enl":
        return path.with_suffix(".Data")
    if path.suffix.lower() == ".eni" or path.name.lower() == "refs.myd":
        path = path.parent
    return path.parent if path.name.lower() in ("sdb", "rdb", "tdb") else path


def local_source_signature(source_type: str, location: str) -> str:
    """Fingerprint live database files without opening a database or reading an .enl archive."""
    if source_type not in ("endnote_local", "zotero_local") or not location:
        return ""
    files = []

    def add(path, name, info=None):
        try:
            if info is None:
                info = os.stat(path)
        except FileNotFoundError:
            return
        if stat.S_ISREG(info.st_mode):
            files.append((name, info.st_size, info.st_mtime_ns))

    def scan(folder, prefix, suffixes):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.lower().endswith(suffixes) and entry.is_file():
                        info = entry.stat()
                        files.append((prefix + entry.name, info.st_size, info.st_mtime_ns))
        except FileNotFoundError:
            # Both optional subdirectories and transient WAL files can disappear.
            return

    try:
        path = Path(location).expanduser()
        info = path.stat()
        directory = stat.S_ISDIR(info.st_mode)
        if source_type == "zotero_local":
            if directory:
                path /= "zotero.sqlite"
            add(path, path.name, None if directory else info)
            if not files:
                return ""
            for suffix in ("-wal", "-shm", "-journal"):
                add(str(path) + suffix, path.name + suffix)
            prefix = "zotero"
        else:
            data = _endnote_data_dir(path)
            sqlite = (".eni", ".eni-wal", ".eni-shm")
            myisam = (".myd", ".myi")
            suffix = path.suffix.lower()
            if suffix == ".enl":
                add(path, path.name, info)
            elif data.suffix.lower() == ".data":
                enl = data.with_suffix(".enl")
                add(enl, enl.name)
            if suffix == ".eni" and path.parent == data:
                add(path, path.name, info)
                for sidecar in ("-wal", "-shm"):
                    add(str(path) + sidecar, path.name + sidecar)
            elif (directory and path == data) or (path.name.lower() == "refs.myd" and path.parent == data):
                scan(data, "", sqlite + myisam)
            scan(data / "sdb", "sdb/", sqlite)
            for folder in ("rdb", "tdb"):
                scan(data / folder, folder + "/", myisam)
            prefix = "endnote"
        if not files:
            return ""
        payload = json.dumps(sorted(files), separators=(",", ":")).encode()
        return prefix + ":" + hashlib.sha256(payload).hexdigest()[:24]
    except (OSError, ConnectorError, ValueError, RuntimeError):
        return ""


def _locate_endnote(path):
    path = Path(path)
    if path.suffix.lower() == ".eni" or path.name.lower() == "refs.myd":
        return path, path.parent.parent / "PDF"
    data = _endnote_data_dir(path)
    sqlite = data / "sdb" / "sdb.eni"
    myisam = data / "rdb" / "refs.MYD"
    pdf = data / "PDF"
    if sqlite.is_file():
        return sqlite, pdf
    if myisam.is_file():
        return myisam, pdf
    if database := next((data / "sdb").glob("*.eni"), None):
        return database, pdf
    if path.is_dir():
        if (path / "refs.MYD").is_file():
            return path / "refs.MYD", pdf
        if database := next(path.glob("*.eni"), None):
            return database, pdf
    # An X9 .enl can also be a standalone ZIP snapshot. Prefer the live Data tree.
    if path.suffix.lower() == ".enl" and path.is_file() and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            if {"refs.frm", "refs.myd"} <= _endnote_archive_files(archive).keys():
                return path, pdf
    return sqlite, pdf


def _windows_endnote_sources():
    import ctypes
    import winreg

    def values(key):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                for i in range(winreg.QueryInfoKey(handle)[1]):
                    name, value, _ = winreg.EnumValue(handle, i)
                    if isinstance(value, str) and value.strip():
                        yield name.lower(), os.path.expandvars(value.strip())
        except OSError:
            return

    libraries, roots = [], []
    for section in ("Recent Libraries", "Preferences"):
        for vendor in ("ISI ResearchSoft", "Clarivate Analytics", "Clarivate"):
            for _, value in values(fr"Software\{vendor}\EndNote\{section}"):
                value = value.strip('{}" \t')
                if value.lower().endswith(".enl"):
                    libraries.append(Path(value))
    for name, value in values(r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"):
        if name in {"personal", "desktop"}:
            roots.append(Path(value))
            if name == "personal":
                roots.append(Path(value) / "EndNote")
    # A different Windows profile may have no recent files. Bound the fallback
    # to the conventional folder on fixed drives, never walk whole volumes.
    try:
        for drive in os.listdrives():
            if ctypes.windll.kernel32.GetDriveTypeW(drive) == 3:  # DRIVE_FIXED
                roots.append(Path(drive) / "EndNote")
    except OSError:
        pass
    return libraries, roots


def detect_endnote_libraries(extra_roots: list[Path] | None = None) -> list[dict]:
    found = {}

    def add(path):
        try:
            enl = path.suffix.lower() == ".enl"
            if enl and not path.is_file():
                return
            db, pdf = _locate_endnote(path)
            if not db.is_file():
                return
            db = db.resolve()
            if db not in found or enl:
                found[db] = {"type": "endnote_local", "name": path.stem, "path": str(path),
                             "db_path": str(db), "has_pdf_dir": pdf.is_dir(),
                             "engine": "sqlite" if db.suffix.lower() == ".eni" else "myisam"}
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
            return

    def scan(root, depth):
        try:
            for path in root.iterdir():
                if path.suffix.lower() in {".data", ".enl"}:
                    add(path)
                elif depth and path.is_dir() and not path.is_symlink() and not path.is_junction():
                    scan(path, depth - 1)
        except (OSError, ValueError):
            return

    roots = extra_roots
    if roots is None:
        home = Path.home()
        roots = [home / "Documents", home / "Documents" / "EndNote", home / "Desktop"]
        if os.name == "nt":
            recent, redirected = _windows_endnote_sources()
            for path in recent:
                add(path)
            roots.extend(redirected)
    for root in dict.fromkeys(Path(p).expanduser() for p in roots):
        if root.suffix.lower() in {".data", ".enl"}:
            add(root)
        else:
            scan(root, 2)
    return list(found.values())


def detect_all_managers() -> dict:
    return {"zotero_local": detect_zotero_data_dirs(), "zotero_local_api": detect_zotero_local_api(),
            "endnote_local": detect_endnote_libraries()}


@contextmanager
def _database(path):
    if not path.is_file():
        raise ConnectorError("找不到文献数据库，请检查文库路径。")
    with tempfile.TemporaryDirectory(prefix="firefly-library-") as folder:
        copy = Path(folder) / path.name
        wal = Path(str(path) + "-wal")

        def stamp():
            stats = (file.stat() for file in (path, wal) if file.exists())
            return [(s.st_size, s.st_mtime_ns) for s in stats]

        # A checkpoint or write between copies can invalidate the snapshot. Never
        # use immutable=1: SQLite would then ignore uncheckpointed WAL records.
        for _ in range(3):
            try:
                before = stamp()
                shutil.copyfile(path, copy)
                # Windows locks ranges of the live -shm during writes. SQLite
                # rebuilds this transient index from the WAL in our temp dir.
                copied_wal = Path(str(copy) + "-wal")
                if wal.is_file():
                    shutil.copyfile(wal, copied_wal)
                else:
                    copied_wal.unlink(missing_ok=True)
                if before == stamp():
                    break
            except FileNotFoundError:
                continue
        else:
            raise ConnectorError("文库正在更新，请稍后重试。")
        with closing(sqlite3.connect(copy.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            tables = {r[0].lower() for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
            yield db, tables


def _columns(db, table):
    return {row["name"].lower() for row in db.execute(f'PRAGMA table_info("{table}")')}


# Zotero desktop and API records share field names and attachment semantics.

def _zotero_item(key, data, **kwargs):
    return _item(
        key, item_type=data.get("itemType"), title=data.get("title"), title_zh=data.get("title_zh"),
        journal=data.get("publicationTitle") or data.get("proceedingsTitle") or data.get("bookTitle")
        or data.get("conferenceName"), year=data.get("date"), volume=data.get("volume"),
        issue=data.get("issue"), pages=data.get("pages"), doi=data.get("DOI"), issn=data.get("ISSN"),
        url=data.get("url"), abstract=data.get("abstractNote"), extra=data.get("extra"), **kwargs,
    )


def _zotero_authors(creators):
    authors, others = [], []
    for creator in creators:
        name = creator.get("name") or " ".join(filter(None, (creator.get("firstName"), creator.get("lastName"))))
        if name:
            target = authors if creator.get("creatorType", "author") in ("author", "inventor", "programmer") else others
            target.append(name)
    return authors or others


def _local_creators(db, tables):
    result = defaultdict(list)
    if not {"itemcreators", "creators"} <= tables:
        return result
    cols = _columns(db, "creators")
    join, alias = "", "c"
    if "creatordata" in tables and "creatordataid" in cols:
        join, alias = " JOIN creatorData d USING(creatorDataID)", "d"
        cols = _columns(db, "creatorData")
    kind = "'author'"
    if "creatortypes" in tables and "creatortypeid" in _columns(db, "itemCreators"):
        join += " LEFT JOIN creatorTypes t ON t.creatorTypeID=ic.creatorTypeID"
        kind = "coalesce(t.creatorType,'author')"
    first = f"{alias}.firstName" if "firstname" in cols else "''"
    mode = f"{alias}.fieldMode" if "fieldmode" in cols else "0"
    query = f"""SELECT ic.itemID, {kind}, {first}, {alias}.lastName, {mode}
                FROM itemCreators ic JOIN creators c USING(creatorID) {join}
                ORDER BY ic.itemID, ic.orderIndex"""
    for item_id, role, given, family, single in db.execute(query):
        result[item_id].append({"creatorType": role, "firstName": given, "lastName": family,
                                "name": family if single else ""})
    return result


@_guard("无法读取 Zotero 本地文库，请检查数据库格式和访问权限。")
def read_zotero_local(data_dir: str | Path) -> dict:
    path = Path(data_dir).expanduser().resolve()
    db_path = path / "zotero.sqlite" if path.is_dir() else path
    root = db_path.parent
    linked = next((p["baseAttachmentPath"] for p in _zotero_profiles() if "baseAttachmentPath" in p
                   and p.get("dataDir", Path.home() / "Zotero").resolve() == root), None)
    with _database(db_path) as (db, tables):
        keys, types = {}, {}
        for ident, key, kind in db.execute("SELECT itemID, key, typeName FROM items JOIN itemTypes USING(itemTypeID)"):
            keys[ident], types[ident] = key, kind
        deleted = {r[0] for r in db.execute("SELECT itemID FROM deletedItems")} if "deleteditems" in tables else set()
        collections, membership = [], defaultdict(list)
        if "collections" in tables:
            collections = [_collection(*row) for row in db.execute("""
                SELECT c.key, c.collectionName, p.key FROM collections c
                LEFT JOIN collections p ON p.collectionID=c.parentCollectionID""")]
            if "collectionitems" in tables:
                for ident, key in db.execute("SELECT itemID, key FROM collectionItems JOIN collections USING(collectionID)"):
                    membership[ident].append(key)
        fields = "fieldsCombined" if "fieldscombined" in tables else "fields"
        data = defaultdict(dict)
        for ident, field, value in db.execute(f"""
                SELECT itemID, fieldName, value FROM itemData
                JOIN itemDataValues USING(valueID) JOIN {fields} USING(fieldID)"""):
            data[ident][field] = value
        creators = _local_creators(db, tables)
        tags, notes, attachments = defaultdict(list), defaultdict(list), defaultdict(list)
        if {"itemtags", "tags"} <= tables:
            for ident, tag in db.execute("SELECT itemID, name FROM itemTags JOIN tags USING(tagID)"):
                tags[ident].append(tag)
        if "itemnotes" in tables:
            for child, parent, note in db.execute("SELECT itemID, parentItemID, note FROM itemNotes"):
                if parent and child not in deleted and note:
                    notes[parent].append(_plain(note))
        if "itemattachments" in tables:
            for child, parent, value, mime, mode in db.execute(
                "SELECT itemID, parentItemID, path, contentType, linkMode FROM itemAttachments"
            ):
                if not parent or child in deleted or child not in keys:
                    continue
                key = keys[child]
                value = _text(value)
                if mode == 3:
                    value = data[child].get("url") or value
                    if not value.lower().startswith(("http://", "https://")):
                        continue
                elif value.startswith("storage:"):
                    value = _under(root / "storage", key + "/" + value[8:])
                elif value.startswith("attachments:"):
                    # Without a configured linked-file base, retain a relative
                    # reference instead of guessing an absolute location.
                    value = _under(linked, value[12:])
                attachments[parent].append(_attachment(value, key=key, title=data[child].get("title"), mime=mime))
        return _snapshot((
            _zotero_item(keys[ident], {**data[ident], "itemType": kind}, authors=_zotero_authors(creators[ident]),
                         tags=tags[ident], notes="\n".join(notes[ident]), trashed=ident in deleted,
                         collection_external_keys=membership[ident], attachments=attachments[ident])
            for ident, kind in types.items() if kind not in {"attachment", "note", "annotation"}
        ), collections)


def _local_root(base_url):
    url = urlsplit(base_url)
    if (url.scheme not in {"http", "https"} or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.username is not None or url.query or url.fragment):
        raise ConnectorError("请输入有效的 Zotero 本机服务地址。")
    return base_url.rstrip("/") + "/api/users/0"


def _web_root(user_id, library_type):
    if library_type not in ("users", "groups") or not re.fullmatch(r"[0-9]+", _text(user_id)):
        raise ConnectorError("请输入正确的 Zotero 用户或群组数字 ID。")
    return f"https://api.zotero.org/{library_type}/{_text(user_id)}"


@_guard("Zotero 请求失败，请检查服务地址和连接设置。")
def _zotero_request(url, api_key, timeout, *, payload=None, text=False):
    headers = {"Zotero-API-Version": "3", "Accept": "text/plain" if text else "application/json",
               "User-Agent": "FireFlyCCW/0.1"}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    request = Request(url, headers=headers, data=body)
    if api_key:
        request.add_unredirected_header("Zotero-API-Key", validate_key(api_key))
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(32_000_001)
            total = getattr(response, "headers", {}).get("Total-Results")
        if len(raw) > 32_000_000:
            raise ConnectorError("Zotero 单页响应过大，请缩小文库范围。")
        return (raw.decode().strip() if text else json.loads(raw)), int(total) if total is not None else None
    except HTTPError as error:
        if error.code in (401, 403):
            message = "Zotero 访问被拒绝，请检查文库权限或密钥。"
        elif error.code == 429:
            message = "Zotero 请求过于频繁，请稍后重试。"
        else:
            message = "Zotero 服务请求失败，请检查文库 ID 和服务设置。"
    except (URLError, TimeoutError, OSError):
        message = "无法连接 Zotero 服务，请检查网络或桌面端设置。"
    except ValueError:
        message = "Zotero 返回的数据无效。"
    raise ConnectorError(message) from None


def detect_zotero_local_api(base_url: str = _LOCAL_API, timeout: float = 1.5) -> dict:
    available = False
    try:
        records, _ = _zotero_request(_local_root(base_url) + "/collections?limit=1", "", timeout)
        available = isinstance(records, list)
    except (ConnectorError, ValueError):
        pass
    return {"available": available, "base_url": base_url.rstrip("/")}


def _pages(url, api_key, timeout, **params):
    start, previous = 0, None
    while True:
        query = urlencode({"limit": 100, **params, "start": start})
        rows, total = _zotero_request(f"{url}?{query}", api_key, timeout)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ConnectorError("Zotero 文库列表格式无效。")
        if not rows:
            break
        keys = [r.get("key") or r.get("data", {}).get("key") for r in rows]
        if keys == previous:
            raise ConnectorError("Zotero 分页数据重复，请稍后重新同步。")
        previous = keys
        yield from rows
        start += len(rows)
        if (total is not None and start >= total) or (total is None and len(rows) < 100):
            break


def _api_attachment(root, row, local, timeout):
    data = row.get("data", row)
    key = row.get("key") or data["key"]
    mode = data.get("linkMode")
    file_url = f"{root}/items/{quote(key, safe='')}/file"
    links = row.get("links") or {}
    url = (links.get("enclosure") or {}).get("href")
    if mode in ("linked_url", 3):
        url = data.get("url") or url
    elif local:
        url = data.get("path") or url
        if not url:
            try:
                url, _ = _zotero_request(file_url + "/view/url", "", timeout, text=True)
            except ConnectorError:
                url = None
        url = url or file_url
    else:
        if mode == "linked_file":
            url = url or data.get("url") or (links.get("alternate") or {}).get("href") or data.get("filename")
        else:
            url = url or file_url
    return _attachment(url, key=key, title=data.get("title"), filename=data.get("filename"),
                       mime=data.get("contentType"))


def _read_api(root, api_key, timeout, *, local):
    collections = []
    for row in _pages(root + "/collections", api_key, timeout):
        data = row.get("data", row)
        collections.append(_collection(row.get("key") or data["key"], data["name"], data.get("parentCollection") or None))
    records = {}
    parents = []
    for row in _pages(root + "/items/top", api_key, timeout):
        data = row.get("data", row)
        if data.get("itemType") in {"note", "attachment", "annotation"}:
            continue
        key = row.get("key") or data["key"]
        records[key] = data
        if (row.get("meta") or {}).get("numChildren") != 0:
            parents.append(key)
    attachments, notes = defaultdict(list), defaultdict(list)

    def children():
        # Avoid a separate HTTP round trip per parent for large libraries.
        if len(parents) > 10:
            for row in _pages(root + "/items", api_key, timeout, itemType="attachment || note"):
                yield row.get("data", row).get("parentItem"), row
        else:
            for key in parents:
                for row in _pages(f"{root}/items/{quote(key, safe='')}/children", api_key, timeout):
                    yield key, row

    for parent, row in children():
        child = row.get("data", row)
        if parent not in records or child.get("deleted"):
            continue
        if child.get("itemType") == "attachment":
            attachments[parent].append(_api_attachment(root, row, local, timeout))
        elif child.get("itemType") == "note":
            notes[parent].append(_plain(child.get("note")))
    return _snapshot((
        _zotero_item(key, data, authors=_zotero_authors(data.get("creators") or []),
                     tags=[t.get("tag") if isinstance(t, dict) else t for t in data.get("tags") or []],
                     collection_external_keys=data.get("collections") or [], trashed=data.get("deleted"),
                     attachments=attachments[key], notes="\n".join(notes[key]))
        for key, data in records.items()
    ), collections)


@_guard("无法读取 Zotero 本机接口，请检查桌面端是否允许本机访问。")
def read_zotero_local_api(base_url: str = _LOCAL_API, *, timeout: int = 15) -> dict:
    return _read_api(_local_root(base_url), "", timeout, local=True)


@_guard("无法读取 Zotero 云端文库，请检查文库配置。")
def read_zotero_web_api(user_id: str, api_key: str = "", *, library_type: str = "users", timeout: int = 20) -> dict:
    return _read_api(_web_root(user_id, library_type), api_key, timeout, local=False)


@_guard("Zotero 云端写入失败，请检查文献字段和写入权限。")
def push_item_to_zotero_web_api(user_id: str, api_key: str, item: dict, *,
                                library_type: str = "users", timeout: int = 20) -> dict:
    root = _web_root(user_id, library_type)
    if not validate_key(api_key):
        raise ConnectorError("写入 Zotero 云端文库需要有效的 API 密钥。")
    if not _text(item.get("title")):
        raise ConnectorError("请填写文献标题后再写入 Zotero。")
    kind = item.get("item_type") or "journalArticle"
    venue = {"journalArticle": "publicationTitle", "conferencePaper": "proceedingsTitle",
             "bookSection": "bookTitle", "preprint": "repository", "book": "publisher"}
    if kind not in venue:
        kind = "journalArticle"
    record = {"itemType": kind, "title": item["title"], "creators": [], "tags": [
        {"tag": tag} for tag in _keywords(item.get("tags"))
    ]}
    for name in item.get("authors") or []:
        family, comma, given = name.partition(",")
        if not comma:
            given, _, family = name.rpartition(" ")
        record["creators"].append({"creatorType": "author", "firstName": given.strip(), "lastName": family.strip()})
    mapping = {"journal": venue[kind], "year": "date", "abstract": "abstractNote", "url": "url", "extra": "extra"}
    if kind in {"journalArticle", "conferencePaper", "preprint"}:
        mapping["doi"] = "DOI"
    if kind == "journalArticle":
        mapping.update(issn="ISSN", issue="issue")
    if kind in {"journalArticle", "bookSection", "book"}:
        mapping["volume"] = "volume"
    if kind in {"journalArticle", "bookSection", "conferencePaper"}:
        mapping["pages"] = "pages"
    for field, target in mapping.items():
        if value := _text(item.get(field)):
            record[target] = value
    result, _ = _zotero_request(root + "/items", api_key, timeout, payload=[record])
    key = (result.get("successful", {}).get("0") or {}).get("key") or result.get("success", {}).get("0")
    if not key:
        raise ConnectorError("Zotero 未接受该文献，请检查字段和写入权限。")
    return {"external_key": str(key)}


# EndNote

def _pick(row, *keys):
    return next((row[k] for k in keys if _text(row.get(k))), "")


def _rows(db, table, columns=None):
    select = "*" if columns is None else ", ".join(f'"{name}"' for name in columns)
    for row in db.execute(f'SELECT {select} FROM "{table}"'):
        yield {k.lower(): row[k] for k in row.keys()}


def _xml(content):
    if re.search(r"<!ENTITY\b", content, re.I):
        raise ConnectorError("文献 XML 包含不支持的实体声明。")
    root = ET.fromstring(content)
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    return root


def _xml_text(element, *paths):
    for path in paths:
        child = element.find(path)
        if child is not None and (value := "".join(child.itertext()).strip()):
            return value
    return ""


def _group_members(blob):
    # Some libraries pack little-endian reference IDs after a four-byte marker.
    if isinstance(blob, bytes):
        if blob.startswith(b"\x00\x00\x00\x02") and len(blob) % 4 == 0:
            return [str(n) for n, in struct.iter_unpack("<I", blob[4:]) if n]
        if b"\0" in blob:
            return []
        blob = blob.decode(errors="replace")
    return re.findall(r"\d+", _text(blob))


def _endnote_groups(db, tables):
    groups, membership = {}, defaultdict(list)
    for table in ("groups", "custom_groups", "group_refs"):
        if table not in tables:
            continue
        for row in _rows(db, table):
            key = _text(_pick(row, "group_id", "groups_id", "groupid", "id"))
            if not key:
                continue
            name = _pick(row, "name", "group_name", "title")
            if not name and row.get("spec"):
                spec = row["spec"]
                try:
                    root = _xml(spec.decode("utf-8-sig") if isinstance(spec, bytes) else spec)
                    name = _xml_text(root, ".//name", ".//Name")
                except (ET.ParseError, ValueError):
                    pass
            if name:
                groups[key] = _collection(key, name, _pick(row, "parent_id", "parent_group_id") or None)
            ref = _pick(row, "refs_id", "ref_id", "refid", "reference_id")
            if ref:
                membership[_text(ref)].append(key)
            for ident in _group_members(_pick(row, "members", "ref_ids")):
                membership[ident].append(key)
    return list(groups.values()), membership


def _endnote_files(paths, base, pdf_dir):
    result = {}
    for path in paths:
        for value in _split(path):
            entry = _attachment(value, base=base, pdf_dir=pdf_dir)
            if entry:
                result[entry["file_path"]] = entry
    return list(result.values())


# EndNote X7-X9: MySQL 5.x binary forms and dynamic MyISAM rows.

def _copy_myisam_table(myd, root):
    frm = myd.with_suffix(".frm")

    def stamp():
        return [(s.st_size, s.st_mtime_ns) for s in (frm.stat(), myd.stat())]

    for _ in range(3):
        before = stamp()
        shutil.copyfile(frm, root / frm.name)
        shutil.copyfile(myd, root / myd.name)
        if stamp() == before:
            return
    raise ConnectorError("文库正在更新，请稍后重试。")


@contextmanager
def _myisam_snapshot(database):
    with tempfile.TemporaryDirectory(prefix="firefly-endnote-") as folder:
        root = Path(folder)
        if database.suffix.lower() == ".enl":
            with zipfile.ZipFile(database) as archive:
                files = _endnote_archive_files(archive)
                for table in ("refs", "refs_ext", "misc"):
                    for name in (table + ".frm", table + ".MYD"):
                        if member := files.get(name.lower()):
                            with archive.open(member) as src, (root / name).open("wb") as dest:
                                shutil.copyfileobj(src, dest)
        else:
            try:
                _copy_myisam_table(database, root)
            except FileNotFoundError:
                raise ConnectorError("找不到 EndNote 文献表，请检查 rdb 下的 refs.frm 和 refs.MYD。") from None
            for table in ("refs_ext", "misc"):
                try:
                    _copy_myisam_table(database.parent / (table + ".MYD"), root)
                except (OSError, ConnectorError):
                    # Never consult a partial copy of an optional table.
                    (root / (table + ".frm")).unlink(missing_ok=True)
        yield root


_MYSQL_FIXED = {
    1: 1, 2: 2, 3: 4, 4: 4, 5: 8, 7: 4, 8: 8, 9: 3,
    10: 3, 11: 3, 12: 8, 13: 1, 14: 3,
}
_MYSQL_BLOB = {249: 1, 250: 3, 251: 4, 252: 2}


@dataclass
class _MyISAMField:
    name: str
    kind: int
    length: int
    flags: int
    width: int  # fixed size or variable-length prefix size
    null_mask: int = 0
    pack_mask: int = 0


def _myisam_schema(frm):
    """Read the form directory, 17-byte field descriptors and delimited name list."""
    def short(pos):
        return struct.unpack_from("<H", frm, pos)[0]

    if frm[:2] != b"\xfe\x01" or frm[2] < 9 or frm[3] != 9:
        raise ValueError("Invalid MyISAM form")
    form = struct.unpack_from("<I", frm, 64 + short(4))[0]
    count = short(form + 258)
    start = form + 288 + short(form + 260)
    end = start + count * 17
    names = frm[end:end + short(form + 268)].rstrip(b"\0").split(b"\xff")[1:-1]
    if not count or len(names) != count:
        raise ValueError("Invalid MyISAM columns")
    fields, packed = [], []
    nullable = 0
    for i, name in enumerate(names):
        pos = start + 17 * i
        length, flags, kind = short(pos + 3), short(pos + 8), frm[pos + 13]
        if kind in _MYSQL_BLOB:
            # Newer forms may encode all four blob types as MYSQL_TYPE_BLOB.
            width = _MYSQL_BLOB[kind]
            if kind == 252 and flags & 0x400:
                width = _MYSQL_FIXED.get((flags >> 3) & 15, width)
        elif kind in (15, 253):
            width = 1 if length <= 255 else 2
        elif kind == 254:
            width = length
        elif kind in _MYSQL_FIXED:
            width = _MYSQL_FIXED[kind]
        else:
            raise ValueError("Unsupported MyISAM column")
        field = _MyISAMField(name.decode().lower(), kind, length, flags, width)
        if flags & 0x8000:
            field.null_mask = 1 << nullable
            nullable += 1
        if kind not in (15, 253) and not (kind == 254 and width <= 3):
            packed.append(field)
        fields.append(field)

    if nullable != short(form + 282):
        raise ValueError("Invalid MyISAM NULL bitmap")
    # mi_create.c drops the last one-byte zero flag if it saves a bitmap byte.
    if len(packed) % 8 == 1:
        for field in reversed(packed):
            if field.kind in (1, 13):
                packed.remove(field)
                break
    for i, field in enumerate(packed):
        field.pack_mask = 1 << i
    return fields, (len(packed) + 7) // 8, (nullable + 7) // 8


def _myisam_misc_kind(row):
    return {15: "groupspec", 16: "groupreclist", 17: "groupsetspec"}.get(
        row.get("code"), _text(row.get("code_name")).lower())


def _myisam_unpack(record, schema, *, packed_varchar=True):
    fields, pack_size, null_size = schema
    pos = 0

    def take(size):
        nonlocal pos
        pos += size
        if pos > len(record):
            raise ValueError("Truncated MyISAM row")
        return record[pos - size:pos]

    # The SQL NULL map is itself stored as an uncompressed field. A NULL
    # still consumes its physical bytes unless the independent pack bit is set.
    packed = int.from_bytes(take(pack_size), "little")
    nulls = int.from_bytes(take(null_size), "little")
    row = {}
    for field in fields:
        kind, width = field.kind, field.width
        skip = packed & field.pack_mask
        if kind in _MYSQL_BLOB:
            size = 0 if skip else int.from_bytes(take(width), "little")
            value = take(size)
        elif kind in (15, 253):
            # Dynamic rows use MyISAM key lengths for long VARCHARs.
            if width == 2 and packed_varchar:
                size = take(1)[0]
                if size == 255:
                    size = int.from_bytes(take(2), "big")
            else:
                size = int.from_bytes(take(width), "little")
            if size > field.length:
                raise ValueError("Invalid VARCHAR length")
            value = take(size)
        elif kind in (7, 254) and skip:
            size = take(1)[0]
            if width > 255 and size & 128:
                size = (size & 127) | (take(1)[0] << 7)
            if size >= width:
                raise ValueError("Invalid packed field length")
            raw = take(size)
            value = raw.decode(errors="replace") if kind == 254 else int.from_bytes(raw.rjust(width), "little")
        elif kind == 254:
            value = take(width).rstrip(b" ").decode(errors="replace")
        elif skip:
            value = 0
        elif kind in (4, 5):
            value = struct.unpack("<f" if kind == 4 else "<d", take(width))[0]
        else:
            value = int.from_bytes(take(width), "little", signed=bool(field.flags & 1))
            if kind == 13 and value:
                value += 1900
        if isinstance(value, bytes) and field.name != "value":
            value = value.decode("utf-8", errors="replace")
        row[field.name] = None if nulls & field.null_mask else value
    if pos != len(record):
        raise ValueError("Unexpected MyISAM row length")
    # misc.value mixes XML and binary IDs. Wait for code/code_name regardless of column order.
    if isinstance(row.get("value"), bytes) and _myisam_misc_kind(row) != "groupreclist":
        row["value"] = row["value"].decode("utf-8", errors="replace")
    return row


def _myisam_block(stream, offset, limit):
    """Return physical end, payload size, logical row size (first only), and link."""
    if not 0 <= offset < limit:
        raise ValueError("Invalid MyISAM block offset")
    stream.seek(offset)

    def number(width):
        raw = stream.read(width)
        if len(raw) != width:
            raise ValueError("Truncated MyISAM header")
        return int.from_bytes(raw, "big")

    kind = number(1)
    if kind == 0:
        end = offset + number(3)
        if not stream.tell() <= end <= limit:
            raise ValueError("Invalid deleted MyISAM block")
        return end, 0, None, None
    if kind > 13:
        raise ValueError("Unknown MyISAM block")
    # mi_dynrec.c: 13 starts a row whose total length needs four bytes.
    # 7-12 mirror 1-6 without the logical row length.
    width = 2 if kind in (1, 3, 5, 7, 9, 11) else 3
    total = number(4 if kind == 13 else width) if kind in (5, 6, 13) else None
    size = number(width)
    if kind <= 4:
        total = size
    unused = number(1) if kind in (3, 4, 9, 10) else 0
    link = number(8) if kind in (5, 6, 11, 12, 13) else None
    end = stream.tell() + size + unused
    if not size or end > limit:
        raise ValueError("Invalid MyISAM payload")
    return end, size, total, link


def _myisam_records(stream):
    limit = stream.seek(0, os.SEEK_END)
    pos = 0
    while pos < limit:
        pos, size, total, link = _myisam_block(stream, pos, limit)
        if total is None:
            continue
        if not size <= total <= limit:
            raise ValueError("Invalid MyISAM row length")
        parts = [stream.read(size)]
        remaining = total - size
        visited = set()
        while link is not None:
            if link in visited or not remaining:
                raise ValueError("Invalid MyISAM chain")
            visited.add(link)
            _, size, first, link = _myisam_block(stream, link, limit)
            if first is not None or not 0 < size <= remaining:
                raise ValueError("Invalid MyISAM continuation")
            parts.append(stream.read(size))
            remaining -= size
        if remaining:
            raise ValueError("Incomplete MyISAM chain")
        yield b"".join(parts)


def _myisam_rows(root, table):
    schema = _myisam_schema((root / (table + ".frm")).read_bytes())
    if table == "refs" and not {"id", "title"} <= {f.name for f in schema[0]}:
        raise ConnectorError("未找到 EndNote 文献表，请选择有效的文库。")
    long_varchar = any(f.kind in (15, 253) and f.width == 2 for f in schema[0])
    with (root / (table + ".MYD")).open("rb") as stream:
        for record in _myisam_records(stream):
            try:
                row = _myisam_unpack(record, schema)
            except ValueError:
                if not long_varchar:
                    raise
                row = _myisam_unpack(record, schema, packed_varchar=False)
            yield row


def _myisam_group_ids(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) % 4:
        return
    # X9 stores a version marker followed by a count and IDs. The marker's
    # byte order need not match the count and must never be read as a ref ID.
    versioned = len(raw) >= 8 and raw[:4] in (b"\x00\x00\x00\x02", b"\x02\x00\x00\x00")
    # A versionless list with a count of two has the same first word.
    for offset in ((4, 0) if versioned else (0,)):
        for order in ("<", ">"):
            count = struct.unpack_from(order + "I", raw, offset)[0]
            for width, fmt in ((4, "I"), (8, "Q")):
                if len(raw) == offset + 4 + width * count:
                    ids = struct.iter_unpack(order + fmt, memoryview(raw)[offset + 4:])
                    yield from (str(n) for n, in ids if n)
                    return
    # Some lists have just a marker and one ID, or bare little-endian IDs.
    # Do not reinterpret a damaged count in a longer versioned list as an ID.
    if not versioned or len(raw) == 8:
        yield from (str(n) for n, in struct.iter_unpack("<I", raw[4:] if versioned else raw) if n)


def _myisam_metadata(root, ref_ids):
    groups, membership, trashed = {}, defaultdict(list), set()
    group_keys, parents, record_lists = {}, {}, []

    def optional_rows(table):
        try:
            yield from _myisam_rows(root, table)
        except (OSError, ValueError, IndexError, struct.error):
            # A missing or incompatible auxiliary table must not hide refs.
            return

    for row in optional_rows("misc"):
        kind = _myisam_misc_kind(row)
        subcode = _text(row.get("subcode"))
        if kind == "groupreclist" and subcode:
            record_lists.append((subcode, row.get("value")))
        if kind not in {"groupspec", "groupsetspec"}:
            continue
        try:
            spec = _xml(_text(row.get("value")))
        except (ET.ParseError, ValueError):
            continue
        key = _xml_text(spec, "ids/id", "id") or subcode
        name = _xml_text(spec, "ids/name", "name")
        if key and name:
            groups[key] = _collection(key, name)
            if kind == "groupsetspec":
                for member in spec.findall("members/member"):
                    parents[_text(member.text)] = key
            elif subcode:
                group_keys[subcode] = key
            for member in spec.findall("members/ref"):
                ident = _text(member.get("id") or member.text)
                if ident in ref_ids:
                    membership[ident].append(key)

    # Specs, sets and record lists can occur in any physical row order.
    for child, parent in parents.items():
        if child in groups and child != parent:
            groups[child]["parent_external_key"] = parent
    for subcode, raw in record_lists:
        if key := group_keys.get(subcode):
            for ident in _myisam_group_ids(raw):
                if ident in ref_ids:
                    membership[ident].append(key)

    for row in optional_rows("refs_ext"):
        ident = _text(row.get("refs_id"))
        if ident not in ref_ids:
            continue
        if _text(row.get("trash_state")) == "2":
            trashed.add(ident)
        try:
            props = _xml(_text(row.get("record_properties")))
        except (ET.ParseError, ValueError):
            continue
        if (_xml_text(props, ".//trash_state", ".//trash-state") == "2"
                or _xml_text(props, ".//trashed").lower() in {"true", "1"}):
            trashed.add(ident)
        for member in props.findall(".//collection") + props.findall(".//group"):
            key = _text(member.get("id") or member.findtext("id") or member.text)
            if key in groups:
                membership[ident].append(key)
    return list(groups.values()), membership, trashed


def _endnote_item(row, pdf, membership=None, *, sqlite_paths=None):
    ident = _text(_pick(row, "id", "refs_id", "ref_id", "rec_number", "rowid"))
    notes = _pick(row, "notes", "research_notes")
    if sqlite_paths is None:
        links = _text(row.get("link_to_pdf")).splitlines()
        attachments = _files(links, base=pdf, pdf_dir=pdf)
        tags = _text(row.get("keywords")).splitlines()
        authors = _text(row.get("author")).splitlines()
    else:
        files = [*sqlite_paths[ident], row.get("file_res_path"), row.get("pdf")]
        attachments = _endnote_files(files, pdf, pdf)
        tags = _keywords(row.get("keywords"))
        authors = _split(row.get("author"))
    return _item(
        ident, title=row["title"], title_zh=row.get("translated_title"), authors=authors,
        journal=_pick(row, "secondary_title", "alternate_title", "alt_title", "journal"), year=row.get("year"),
        volume=row.get("volume"), issue=row.get("number"), pages=row.get("pages"),
        doi=_clean_doi(row.get("electronic_resource_number")) or row.get("doi"),
        issn=_pick(row, "issn", "isbn"), url=row.get("url"), abstract=row.get("abstract"),
        notes=notes, extra=row.get("extra") or notes, tags=tags,
        trashed=_text(row.get("trash_state")) == "2",
        collection_external_keys=membership[ident] if membership is not None else (), attachments=attachments,
    )


@_guard("无法读取 EndNote 文库，请检查数据库格式和访问权限。")
def read_endnote_local(path: str | Path) -> dict:
    database, pdf = _locate_endnote(Path(path).expanduser().resolve())
    if database.suffix.lower() != ".eni":
        with _myisam_snapshot(database) as root:
            items = [_endnote_item(row, pdf) for row in _myisam_rows(root, "refs")]
            collections, membership, trashed = _myisam_metadata(root, {item["external_key"] for item in items})
            for item in items:
                ident = item["external_key"]
                item["collection_external_keys"] = _unique(membership.get(ident, ()))
                item["trashed"] |= ident in trashed
            return _snapshot(items, collections)
    with _database(database) as (db, tables):
        cols = _columns(db, "refs")
        if "title" not in cols:
            raise ConnectorError("未找到 EndNote 文献表，请选择有效的文库。")
        wanted = """id refs_id ref_id rec_number title translated_title author secondary_title alt_title journal
                    year volume number pages electronic_resource_number doi abstract notes keywords url issn isbn
                    trash_state file_res_path pdf extra""".split()
        selected = [field for field in wanted if field in cols]
        if not cols.intersection({"id", "refs_id", "ref_id", "rec_number"}):
            selected.append("rowid")
        collections, membership = _endnote_groups(db, tables)
        paths = defaultdict(list)
        if "file_res" in tables and {"refs_id", "file_path"} <= _columns(db, "file_res"):
            for ident, value in db.execute("SELECT refs_id, file_path FROM file_res"):
                paths[_text(ident)].append(value)
        return _snapshot((_endnote_item(row, pdf, membership, sqlite_paths=paths)
                          for row in _rows(db, "refs", selected)), collections)


def _item_type(kind):
    name = re.sub(r"[\s_-]", "", _text(kind).lower())
    if name in {"book", "monograph"}:
        return "book"
    if name in {"booksection", "chapter", "chap", "incollection", "inbook"}:
        return "bookSection"
    if name in {"inproceedings", "conferencepaper", "conference", "conferenceproceedings",
                "conf", "cpaper", "paperconference", "proceedingsarticle"}:
        return "conferencePaper"
    if name in {"thesis", "phdthesis", "mastersthesis", "thes", "dissertation"}:
        return "thesis"
    if name in {"preprint", "postedcontent", "unpublished"}:
        return "preprint"
    if name in {"manuscript", "manuscriptdraft", "underreview", "inreview", "submitted"}:
        return "manuscript"
    if name in {"report", "rprt", "techreport"}:
        return "report"
    if name in {"webpage", "elec", "online"}:
        return "webpage"
    return "journalArticle"


@_guard("无法解析 EndNote XML，请检查导出格式。")
def parse_endnote_xml(content: str, *, base_dir: Path | None = None) -> dict:
    root = _xml(content)
    if root.tag not in {"xml", "records", "record"} and root.find(".//records") is None:
        raise ConnectorError("文件不是 EndNote XML 导出格式。")
    pdf = base_dir / "PDF" if base_dir else None
    items = []
    for record in root.iter("record"):
        def field(*paths):
            return _xml_text(record, *paths)

        def values(path):
            return ["".join(e.itertext()).strip() for e in record.findall(path)]

        ref_type = record.find("ref-type")
        kind = ref_type.get("name") if ref_type is not None else ""
        notes = field("notes")
        files = values("urls/pdf-urls/url")
        items.append(_item(
            field("rec-number", "foreign-keys/key"), item_type=_item_type(kind),
            title=field("titles/title", "title"), title_zh=field("titles/translated-title", "translated-title"),
            journal=field("titles/secondary-title", "periodical/full-title", "secondary-title"),
            authors=values("contributors/authors/author"), year=field("dates/year", "year"),
            volume=field("volume"), issue=field("number"), pages=field("pages"),
            doi=field("electronic-resource-num", "doi"), issn=field("issn", "isbn"),
            url=field("urls/related-urls/url", "urls/web-urls/url", "url"),
            abstract=field("abstract"), notes=notes, extra=field("research-notes") or notes,
            tags=values("keywords/keyword"), attachments=_endnote_files(files, base_dir, pdf),
        ))
    return _snapshot(items)


# Text exports

def _bib_value(text, start):
    """Scan a single delimited value; quotes inside brace groups are literal."""
    opening = text[start]
    if opening not in '{"(':
        match = re.compile(r"[^,\s#})]+").match(text, start)
        if not match:
            raise ConnectorError("BibTeX 字段缺少值。")
        return match[0], match.end()
    end = {"{": "}", '"': '"', "(": ")"}[opening]
    depth, i = 0, start + 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if not depth and c == end:
            return text[start + 1:i], i + 1
        if c == "{":
            depth += 1
        elif c == "}" and depth:
            depth -= 1
        i += 1
    raise ConnectorError("BibTeX 字段的括号或引号未闭合。")


def _bib_records(content):
    entry = re.compile(r"(?m)^[ \t]*%[^\n]*|@([a-zA-Z]+)\s*([({])")
    skip = re.compile(r"(?:[\s,]|%[^\n]*)*")
    field = re.compile(r"([\w:.-]+)\s*=\s*")
    macros = {}
    pos = 0
    while match := entry.search(content, pos):
        pos = match.end()
        if not match[1]:
            continue
        kind = match[1].lower()
        if kind in {"comment", "preamble"}:
            _, pos = _bib_value(content, pos - 1)
            continue
        end = "}" if match[2] == "{" else ")"
        key = ""
        if kind != "string":
            comma = content.find(",", pos)
            if comma == -1 or any(c in content[pos:comma] for c in "{}="):
                raise ConnectorError("BibTeX 文献键或分隔符无效。")
            key, pos = content[pos:comma].strip(), comma + 1
        fields = {}
        while True:
            pos = skip.match(content, pos).end()
            if content[pos] == end:
                pos += 1
                break
            name = field.match(content, pos)
            if not name:
                raise ConnectorError("BibTeX 字段格式无效。")
            pos = name.end()
            parts = []
            while True:
                raw = content[pos] not in '{"'
                value, pos = _bib_value(content, pos)
                parts.append(macros.get(value.lower(), value) if raw else value)
                while pos < len(content) and content[pos].isspace():
                    pos += 1
                if content[pos:pos + 1] != "#":
                    break
                pos += 1
                while pos < len(content) and content[pos].isspace():
                    pos += 1
            fields[name[1].lower()] = re.sub(r"\\([&%_#$\{\}])", r"\1", "".join(parts)).strip()
        if kind == "string":
            macros.update(fields)
        else:
            yield kind, key, fields


def _bib_authors(value):
    start, level = 0, 0
    for token in re.finditer(r"\\.|[{}]|\s+and\s+", value, re.I):
        if token[0] == "{":
            level += 1
        elif token[0] == "}":
            level -= 1
        elif not level and token[0].strip().lower() == "and":
            yield value[start:token.start()].strip().strip("{}")
            start = token.end()
    yield value[start:].strip().strip("{}")


def _bib_files(value):
    for entry in _split(value):
        # Zotero/JabRef: "label:path:application/pdf" or ":C\:\path:PDF".
        entry = entry.replace(r"\:", ":")
        entry = re.sub(r":(?:PDF|[a-z]+/[\w.+-]+)$", "", entry, flags=re.I)
        if not re.match(r"^(?:[A-Za-z]:[\\/]|(?:https?|file|internal-pdf)://)", entry, re.I):
            entry = re.sub(r"^[^:/\\]*:", "", entry, count=1)
        yield entry


@_guard("无法解析 BibTeX 文件，请检查字段和括号。")
def parse_bibtex(content: str) -> dict:
    items = []
    for kind, key, fields in _bib_records(content):
        items.append(_item(
            key, item_type=_item_type(kind), title=fields.get("title"), title_zh=fields.get("title_zh"),
            authors=list(_bib_authors(fields.get("author", ""))), journal=_pick(fields, "journal", "booktitle", "journaltitle"),
            year=_pick(fields, "year", "date"), volume=fields.get("volume"), issue=_pick(fields, "number", "issue"),
            pages=fields.get("pages"), doi=fields.get("doi"), issn=fields.get("issn"), url=fields.get("url"),
            abstract=fields.get("abstract"), tags=fields.get("keywords"), notes=fields.get("note"),
            extra=_pick(fields, "extra", "note"), attachments=_files(_bib_files(fields.get("file"))),
        ))
    if not items and content.strip():
        raise ConnectorError("文件中没有可识别的 BibTeX 文献。")
    return _snapshot(items)


def _tagged_records(content, *, ris):
    pattern = re.compile(r"^([A-Z0-9]{2})\s*-\s?(.*)$" if ris else r"^%(\S)\s*(.*)$")
    start = "TY" if ris else "0"
    fields = defaultdict(list)
    current = None
    for line in content.lstrip("\ufeff").splitlines():
        match = pattern.match(line)
        if not match:
            if current and line.strip():
                fields[current][-1] += "\n" + line.strip()
            continue
        tag, value = match.groups()
        if tag in {start, "ER"} and fields:
            yield fields
            fields = defaultdict(list)
        if tag == "ER":
            current = None
            continue
        current = tag
        fields[tag].append(value.strip())
    if fields:
        yield fields


def _parse_tagged(content, *, ris):
    items = []
    for fields in _tagged_records(content, ris=ris):
        def first(*names):
            return next((v for name in names for v in fields.get(name, ()) if v), "")

        if ris:
            start, end = first("SP"), first("EP")
            pages = f"{start}-{end}" if start and end and start != end and not start.endswith("-" + end) else start or end
            data = dict(
                item_type=_item_type(first("TY")), title=first("TI", "T1"), title_zh=first("TT"),
                authors=fields.get("AU") or fields.get("A1"), journal=first("JO", "JF", "T2", "JA"),
                year=first("PY", "Y1", "DA"), volume=first("VL"), issue=first("IS"), pages=pages,
                doi=first("DO"), issn=first("SN"), url=first("UR"), abstract=first("AB", "N2"),
            )
            key, notes, tags, files = first("ID", "AN"), fields["N1"], fields["KW"], fields["L1"]
        else:
            data = dict(
                item_type=_item_type(first("0")), title=first("T"), title_zh=first("H"),
                authors=fields.get("A"), journal=first("J", "B"), year=first("D"),
                volume=first("V"), issue=first("N"), pages=first("P"), doi=first("R"),
                issn=first("@"), url=first("U"), abstract=first("X"),
            )
            key, notes, tags, files = first("F", "M"), fields["Z"], fields["K"], fields[">"]
        if not data["title"] and not data["doi"] and not data["authors"]:
            continue
        note = "\n".join(notes)
        items.append(_item(key, **data, notes=note, extra=note, tags=[s for tag in tags for s in _keywords(tag)],
                           attachments=_files(s for value in files for s in value.splitlines())))
    if not items and content.strip():
        raise ConnectorError("没有识别到文献记录，请检查文件标签格式。")
    return _snapshot(items)


@_guard("无法解析 RIS 文件，请检查导出格式。")
def parse_ris(content: str) -> dict:
    return _parse_tagged(content, ris=True)


@_guard("无法解析 EndNote Tagged 文件，请检查导出格式。")
def parse_enw(content: str) -> dict:
    return _parse_tagged(content, ris=False)


def _csl_date(value):
    if isinstance(value, dict):
        parts = value.get("date-parts")
        if parts and parts[0]:
            return parts[0][0]
        return value.get("raw") or value.get("literal")
    return value


def _scalar(value):
    if isinstance(value, list):
        return value[0] if value else ""
    return value


@_guard("无法解析 CSL-JSON 文件，请检查文献数组和字段格式。")
def parse_csl_json(content: str) -> dict:
    records = json.loads(content.lstrip("\ufeff"))
    if isinstance(records, dict):
        records = records.get("references", [records])
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        raise ConnectorError("CSL-JSON 应包含文献对象数组。")
    items = []
    for row in records:
        if not any(row.get(field) for field in ("title", "title_zh", "DOI", "doi", "author", "container-title")):
            raise ConnectorError("CSL-JSON 记录缺少可识别的文献字段。")
        creators = row.get("author") or []
        if isinstance(creators, str):
            creators = _split(creators)
        authors = []
        for author in creators:
            if isinstance(author, str):
                authors.append(author)
            else:
                authors.append(author.get("literal") or " ".join(filter(None, (
                    author.get("given"), author.get("non-dropping-particle"), author.get("family"), author.get("suffix"),
                ))))
        note = row.get("note")
        items.append(_item(
            row.get("id"), item_type=_item_type(row.get("type")), title=_scalar(row.get("title")),
            title_zh=_pick(row, "title_zh", "translated-title"), authors=authors,
            journal=_scalar(_pick(row, "container-title", "container-title-short", "journal")),
            year=_csl_date(row.get("issued") or row.get("year")), volume=row.get("volume"),
            issue=row.get("issue"), pages=row.get("page"), doi=_pick(row, "DOI", "doi"),
            issn=_scalar(_pick(row, "ISSN", "issn")), url=_pick(row, "URL", "url"), abstract=row.get("abstract"),
            tags=row.get("keyword") or row.get("keywords"), notes=note, extra=row.get("extra") or note,
        ))
    return _snapshot(items)


def _pdf_info(path):
    try:
        from pypdf import PdfReader
        info = PdfReader(path, strict=False).metadata
        if info and (info.title or info.author):
            return info.title, info.author
    except Exception:
        pass
    with path.open("rb") as stream:
        raw = stream.read(256 * 1024)
        if path.stat().st_size > len(raw):
            stream.seek(-256 * 1024, os.SEEK_END)
            raw += b"\n" + stream.read(256 * 1024)

    def field(name):
        match = re.search(rb"/" + name + rb"\s*(?:\(((?:\\.|[^()\\]){1,4096})\)|<([a-fA-F0-9]{2,8192})>)", raw)
        if not match:
            return ""
        try:
            value = (re.sub(rb"\\([()\\])", rb"\1", match[1]) if match[1] else bytes.fromhex(match[2].decode()))
            if value.startswith((b"\xfe\xff", b"\xff\xfe")):
                return value.decode("utf-16")
            return value.decode("utf-8")
        except ValueError:
            return ""
    return field(b"Title"), field(b"Author")


def _read_text(path):
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeError:
            pass
    raise ConnectorError("无法识别文献文件编码，请另存为 UTF-8 后导入。")


def _import_xml(path):
    data_dir = path.with_suffix(".Data")
    return parse_endnote_xml(_read_text(path), base_dir=data_dir if data_dir.is_dir() else path.parent)


@_guard("文献文件读取失败，请检查路径、格式和访问权限。")
def import_reference_file(file_path: str | Path) -> dict:
    path = Path(file_path).expanduser().resolve()
    suffix = path.suffix.lower()
    if suffix in {".enl", ".eni", ".data"} or path.name.lower() == "refs.myd":
        return read_endnote_local(path)
    if suffix == ".sqlite":
        return read_zotero_local(path)
    if not path.is_file():
        raise ConnectorError("找不到要导入的文献文件。")
    if suffix == ".pdf":
        title, author = _pdf_info(path)
        return _snapshot([_item(_key(path), title=_text(title) or path.stem, authors=_split(author),
                                attachments=[_attachment(path, mime="application/pdf")])])
    if suffix == ".xml":
        return _import_xml(path)
    parser = {".bib": parse_bibtex, ".ris": parse_ris, ".enw": parse_enw, ".json": parse_csl_json}.get(suffix)
    if not parser:
        raise ConnectorError("暂不支持该文献文件格式。")
    snapshot = parser(_read_text(path))
    for item in snapshot["items"]:
        for attachment in item["attachments"]:
            value = attachment["file_path"]
            if attachment["link_mode"] == "linked" and not (Path(value).is_absolute() or PureWindowsPath(value).is_absolute()):
                attachment["file_path"] = _under(path.parent, value)
    return snapshot


# Online enrichment

def _openalex_reference(work, doi=""):
    paper = _openalex_item(work)
    doi = doi or paper["doi"]
    authorships = work.get("authorships") or []
    corresponding = _authors(a for a in authorships if a.get("is_corresponding"))
    first = _authors(a for a in authorships if a.get("author_position") == "first")
    location = work.get("primary_location") or {}
    source = location.get("source") or {}
    paper.update(corresponding_author="; ".join(corresponding), first_author=first[0] if first else "",
                 issn=source.get("issn_l") or _scalar(source.get("issn")),
                 url=location.get("landing_page_url") or ("https://doi.org/" + doi if doi else paper["url"]))
    if paper["pages"] == "None":
        paper["pages"] = ""
    return paper


def _openalex_references(query, doi, api_key, timeout):
    # The generic search projection drops authorship roles and ISSNs. Keep
    # the original works until both DOI and title hits have been enriched.
    url = "https://api.openalex.org/works"
    params = {}
    if doi:
        url += "/https://doi.org/" + quote(doi, safe="")
    else:
        params = {
            "search": query, "per-page": 5,
            "select": "id,doi,title,publication_year,type,authorships,primary_location,biblio,abstract_inverted_index",
        }
    if api_key:
        params["api_key"] = api_key
    if params:
        url += "?" + urlencode(params)
    data = _json(url, headers={"Accept": "application/json", "User-Agent": "FireFlyCCW/0.1"}, timeout=timeout)
    works = [data] if doi else data.get("results", [])
    return [_openalex_reference(work, doi) for work in works if isinstance(work, dict)]


def _merge_papers(candidates, doi, title):
    candidates = [p for p in candidates if isinstance(p, dict) and (p.get("title") or doi)]
    if doi:
        candidates = [p for p in candidates if not p.get("doi") or _doi(p["doi"]).casefold() == doi.casefold()]
    else:
        candidates.sort(key=lambda p: _similar(title, p["title"]), reverse=True)
        if candidates and _similar(title, candidates[0]["title"]) < .60:
            candidates = []
    if not any(p.get("title") for p in candidates):
        raise ConnectorError("没有找到与该 DOI 或标题匹配的文献。")
    paper = dict(candidates[0])
    if doi:
        paper["doi"] = doi
    for other in candidates[1:]:
        # Never combine similarly titled papers with different DOIs.
        if paper.get("doi") and other.get("doi"):
            if _doi(paper["doi"]).casefold() != _doi(other["doi"]).casefold():
                continue
        elif not doi and _similar(paper["title"], other["title"]) < .9:
            continue
        for key, value in other.items():
            if value and (not paper.get(key) or (key == "work_type" and paper[key] == "other")):
                paper[key] = value
        if len(other.get("authors") or []) > len(paper.get("authors") or []):
            paper["authors"] = other["authors"]
    return paper


def _arxiv_by_id(ident, timeout):
    for paper in search_arxiv(ident, limit=5, timeout=timeout):
        found = paper.get("arxiv_id") or ident
        if found == ident or re.sub(r"v\d+$", "", found) == ident:
            return {**paper, "work_type": "preprint", "arxiv_id": found}
    # The existing helper searches all:...; identifiers need not occur in the
    # indexed text. Ask the Atom endpoint for the exact ID in that case.
    raw = _read("https://export.arxiv.org/api/query?" + urlencode({"id_list": ident}),
                headers={"Accept": "application/atom+xml", "User-Agent": "FireFlyCCW/0.1"}, timeout=timeout)
    ns = "{http://www.w3.org/2005/Atom}"
    for entry in ET.fromstring(raw).findall(ns + "entry"):
        url = _atom_text(entry, "a:id")
        found = url.partition("/abs/")[2]
        if found == ident or re.sub(r"v\d+$", "", found) == ident:
            return {
                "title": _atom_text(entry, "a:title"), "arxiv_id": found, "work_type": "preprint",
                "authors": [_atom_text(a, "a:name") for a in entry.findall(ns + "author")],
                "year": _atom_text(entry, "a:published")[:4], "venue": "arXiv", "url": url,
                "doi": _atom_text(entry, "arxiv:doi"), "abstract": _atom_text(entry, "a:summary"),
            }
    raise ConnectorError("没有找到该 arXiv 编号对应的文献。")


def _lookup_paper(query, config, timeout):
    arxiv = re.fullmatch(r"(?:arxiv:\s*|https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/)?"
                         r"((?:\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?)(?:\.pdf)?", query, re.I)
    if arxiv:
        return _arxiv_by_id(arxiv[1], timeout)
    doi = _clean_doi(query) if _DOI.fullmatch(_doi(query)) else ""
    api_key, mailto = config["openalex"]["api_key"], config["crossref"]["mailto"]
    candidates = []
    failures = 0
    try:
        candidates.extend(_openalex_references(query, doi, api_key, timeout))
    except (LiteratureError, OSError, ValueError, KeyError, TypeError, AttributeError):
        failures += 1
    try:
        params = {"doi": doi} if doi else {"title": query}
        results = lookup_crossref(**params, mailto=mailto, timeout=timeout)
        candidates.extend([results] if isinstance(results, dict) else results)
    except (LiteratureError, OSError, ValueError, KeyError, TypeError, AttributeError):
        failures += 1
    if failures == 2:
        raise ConnectorError("文献检索服务暂时不可用，请稍后重试。")
    return _merge_papers(candidates, doi, query)


@_guard("文献元数据获取失败，请检查检索设置和网络。")
def lookup_reference_metadata(query_or_doi: str, *, literature_settings=None,
                              allow_online_metrics: bool = True, timeout: int = 15) -> dict:
    query = query_or_doi.strip()
    if not 1 <= len(query) <= 500 or any(ord(c) < 32 for c in query):
        raise ConnectorError("请输入有效的 DOI、arXiv 编号或论文标题（最多 500 个字符）。")
    if literature_settings is None:
        literature_settings = LiteratureSettings()
    if isinstance(literature_settings, dict):
        config = LiteratureSettings.updated(DEFAULTS, literature_settings)
    else:
        config = LiteratureSettings.updated(DEFAULTS, literature_settings.effective_config())
    if not config["enabled"]:
        raise ConnectorError("学术文献检索已在写作模式设置中关闭。")
    paper = _redact(_lookup_paper(query, config, timeout), config)
    item = _item(
        paper.get("doi") or paper.get("arxiv_id"), item_type=_item_type(paper.get("work_type")),
        title=paper["title"], authors=paper.get("authors"), first_author=paper.get("first_author"),
        corresponding_author=paper.get("corresponding_author"), journal=paper.get("venue") or paper.get("journal"),
        year=paper.get("year"), volume=paper.get("volume"), issue=paper.get("issue"), pages=paper.get("pages"),
        doi=paper.get("doi"), issn=paper.get("issn"), url=paper.get("url"), abstract=paper.get("abstract"),
        allow_online=allow_online_metrics, timeout=timeout,
    )
    # These belong only to sync_external_snapshot, not add_item(**item).
    for field in ("trashed", "collection_external_keys", "attachments"):
        del item[field]
    return item


# Store integration and citation export

def _source_snapshot(source, api_key=""):
    kind = source["source_type"]
    config = {**source, **(source.get("config") or {})}
    path = _pick(config, "path", "data_dir", "file_path", "db_path", "location")
    if kind == "zotero_local_api":
        return read_zotero_local_api(config.get("base_url") or source.get("location") or _LOCAL_API)
    if kind == "zotero_web":
        user_id = _pick(config, "user_id", "library_id", "group_id", "location")
        return read_zotero_web_api(user_id, api_key or config.get("api_key") or "",
                                   library_type=config.get("library_type") or "users")
    if not path:
        raise ConnectorError("请先配置文库或导入文件路径。")
    if kind == "zotero_local":
        return read_zotero_local(path)
    if kind == "endnote_local":
        return read_endnote_local(path)
    if kind == "endnote_xml":
        return _import_xml(Path(path).expanduser().resolve())
    if kind == "file_import":
        return import_reference_file(path)
    raise ConnectorError("不支持该文献来源类型。")


def sync_source_into_store(store, source_id: str, *, source_signature: str | None = None) -> dict:
    try:
        source = store.get_source(source_id)
        if not source:
            raise ConnectorError("找不到要同步的文献来源。")
        key = store.get_source_secret(source_id) if source["source_type"] == "zotero_web" else ""
        if source_signature is None:
            source_signature = local_source_signature(source["source_type"], source["location"])
        snapshot = _source_snapshot(source, key)
        return store.sync_external_snapshot(source_id, **snapshot, source_signature=source_signature)
    except ConnectorError as error:
        message = str(error)
    except Exception:
        message = "文献来源同步失败，请检查来源配置和文库状态。"
    try:
        store.update_source_sync_status(source_id, status="error", error=message)
    except Exception:
        pass
    raise ConnectorError(message) from None


def _apa_name(name):
    family, comma, given = name.partition(",")
    if not comma:
        given, _, family = name.rpartition(" ")
    initials = " ".join("-".join(p[0].upper() + "." for p in word.split("-") if p) for word in given.split())
    return f"{family.strip()}, {initials}" if initials else family.strip()


def _apa(paper):
    names = [_apa_name(name) for name in paper["authors"]]
    if len(names) > 20:
        author = ", ".join(names[:19]) + ", … " + names[-1]
    elif len(names) > 1:
        author = ", ".join(names[:-1]) + ", & " + names[-1]
    else:
        author = names[0] if names else ""
    title = paper["title"].rstrip(".")
    result = f"{(author or title).rstrip('.')}. ({paper.get('year') or 'n.d.'})."
    if author:
        result += " " + title + ("" if title.endswith(("?", "!")) else ".")
    volume = _text(paper.get("volume"))
    if paper.get("issue"):
        volume += f"({paper['issue']})"
    pages = re.sub(r"(?<=\d)--?(?=\d)", "–", _text(paper.get("pages")))
    venue = ", ".join(filter(None, (paper["venue"], volume, pages)))
    if venue:
        result += " " + venue.rstrip(".") + "."
    url = "https://doi.org/" + paper["doi"] if paper["doi"] else _text(paper.get("url"))
    return result + (" " + url if url else "")


@_guard("文献字段无效，无法生成引文。")
def format_citation(item: dict, fmt: str = "bibtex") -> str:
    authors = item.get("authors") or []
    kind = _item_type(item.get("item_type") or item.get("work_type"))
    paper = {
        **item, "title": _text(item.get("title") or item.get("title_zh")),
        "authors": _split(authors) if isinstance(authors, str) else [_text(n) for n in authors if _text(n)],
        "venue": _text(item.get("journal") or item.get("venue")), "doi": _doi(item.get("doi")),
        "work_type": {"journalArticle": "journal", "conferencePaper": "conference",
                      "preprint": "preprint"}.get(kind, "other"),
    }
    renderer = {"bibtex": format_bibtex, "gbt7714": format_gbt7714, "apa": _apa}.get(fmt.lower().strip())
    if renderer is None:
        raise ConnectorError("不支持该引文格式，请选择 BibTeX、GB/T 7714 或 APA。")
    return renderer(paper)
