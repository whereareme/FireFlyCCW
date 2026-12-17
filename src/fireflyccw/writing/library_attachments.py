"""Choose the default reading file and compare a paper with the rest of the library."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

from .journal_metrics import clean_scientific_markup
from .word_reader import is_docx_path


_SUPPLEMENT = re.compile(
    r"补充|附录|附[图表件]|支持材料|(?:^|[\W_])(?:suppl?(?:ement(?:al|ary|s)?)?|suppinfo|"
    r"supporting|appendi[xc]\w*|additional|mmc|esm|si|s\d{1,3}(?!\d)|table|fig(?:ure)?)(?:[\W_\d]|$)", re.I,
)


def attachment_kind(entry):
    path, mime = entry["file_path"], entry.get("mime_type") or ""
    if entry.get("link_mode") == "external_url":
        return ""
    if is_docx_path(path, mime):
        return "docx"
    if path.lower().endswith(".pdf") or mime.lower() == "application/pdf":
        return "pdf"
    return ""


def order_attachments(files, preferred_id="", doi=""):
    """Prefer the user's choice, then likely main text. Keep ties in import order."""
    doi_suffix = _doi_key(doi).rpartition("/")[2]

    def rank(entry):
        kind = attachment_kind(entry)
        if not kind:
            return 10
        if preferred_id == entry["id"]:
            return -2
        # Publisher filenames such as s41467-025-66869-4.pdf encode the DOI, not a supplement number.
        if doi_suffix and Path(entry["filename"]).stem.casefold() == doi_suffix and entry["size_bytes"]:
            return -1
        supplement = _SUPPLEMENT.search(entry["filename"]) or _SUPPLEMENT.search(entry["title"])
        return (4 if supplement else 0) + (2 if kind == "docx" else 0) + (not entry["size_bytes"])

    files.sort(key=rank)
    if not files or not attachment_kind(files[0]):
        return ""
    if preferred_id == files[0]["id"]:
        files[0]["is_primary"] = True
    return files[0]["id"]


def _doi_key(text):
    return re.sub(r"^(?:(?:https?://)?(?:dx\.)?doi\.org/|doi:\s*)", "", text.strip().casefold())


def _title_key(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", clean_scientific_markup(text)).casefold())


def duplicate_report(store, item_id, cancel):
    """Read local files on demand. Do not reuse stale checksums from external managers."""
    item = store.get_item(item_id)
    if not item:
        raise ValueError("文献不存在。")
    doi, title = _doi_key(item["doi"]), _title_key(item["title"])
    matches = []
    for row in store.db.execute(
        """SELECT i.id,i.title,i.doi,i.year,COALESCE(s.name,'我的文库') AS source
           FROM items i LEFT JOIN sources s ON i.source_id=s.id WHERE i.trashed=0 AND i.id!=?""", (item_id,),
    ):
        if cancel.is_set():
            return {}
        if doi and doi == _doi_key(row["doi"]):
            reason = "DOI 相同"
        elif title and title == _title_key(row["title"]):
            reason = "题名相近"
        else:
            continue
        matches.append({**dict(row), "reason": reason})

    sizes, digests, skipped = {}, {}, []
    for file in item["attachments"]:
        if file["link_mode"] == "external_url":
            continue
        path = Path(file["file_path"])
        try:
            if not path.is_file() or not (size := path.stat().st_size):
                skipped.append(file["filename"])
                continue
        except OSError:
            skipped.append(file["filename"])
            continue
        sizes.setdefault(size, []).append(file)
    for group in sizes.values():
        if len(group) < 2:
            continue
        for file in group:
            digest = hashlib.sha256()
            try:
                with Path(file["file_path"]).open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        if cancel.is_set():
                            return {}
                        digest.update(chunk)
            except OSError:
                skipped.append(file["filename"])
                continue
            digests.setdefault(digest.hexdigest(), []).append(file["id"])
    return {"duplicates": [ids for ids in digests.values() if len(ids) > 1],
            "matches": matches, "skipped": skipped}
