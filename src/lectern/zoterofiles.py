"""The files of a Zotero library, read from zotero.sqlite without Zotero running.

Unlike ``zotero``, which talks to the desktop app, this reads the database in
the Zotero data directory (``~/Zotero``) and finds the attached PDFs, EPUBs and
web snapshots in its ``storage`` folder, so it works with Zotero closed and
without its local API.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from lectern import citation, filemeta, localdb, net
from lectern.holdings import Item

# Attachment link modes: imported file, imported URL (snapshot), linked file.
IMPORTED_FILE, IMPORTED_URL, LINKED_FILE = 0, 1, 2
CONTENT_TYPES = {"application/pdf": "PDF", "application/epub+zip": "EPUB", "text/html": "HTML"}
RANK = {"PDF": 0, "EPUB": 1, "HTML": 2}
USER_LIBRARY = 1


def default_directory() -> Path:
    return Path.home() / "Zotero"


def find_directory(configured: str = "") -> Path | None:
    """The Zotero data directory, which holds zotero.sqlite and storage/."""
    candidate = Path(configured).expanduser() if configured else default_directory()
    return candidate if (candidate / "zotero.sqlite").is_file() else None


def base_attachment_path() -> Path | None:
    """The base folder of relative linked files, from Zotero's preferences."""
    home = Path.home()
    roots = {
        "darwin": home / "Library/Application Support/Zotero/Profiles",
        "win32": home / "AppData/Roaming/Zotero/Zotero/Profiles",
    }
    root = roots.get(sys.platform, home / ".zotero/zotero")
    try:
        for prefs in root.glob("*/prefs.js"):
            match = re.search(r'user_pref\("extensions\.zotero\.baseAttachmentPath",\s*"((?:[^"\\]|\\.)*)"\)', prefs.read_text(encoding="utf-8", errors="replace"))
            if match:
                return Path(match.group(1).encode().decode("unicode_escape"))
    except OSError:
        pass
    return None


def _epoch(value: str | None) -> float:
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=UTC).timestamp()
    except (TypeError, ValueError):
        return 0.0


def attachment_path(directory: Path, key: str, link_mode: int, stored: str, base: Path | None = None) -> Path | None:
    """Where the file of an attachment is, if it has one."""
    if not stored:
        return None
    if link_mode in (IMPORTED_FILE, IMPORTED_URL):
        if not stored.startswith("storage:"):
            return None
        return directory / "storage" / key / stored.removeprefix("storage:")
    if link_mode == LINKED_FILE:
        if stored.startswith("attachments:"):
            return base / stored.removeprefix("attachments:") if base else None
        return Path(stored)
    return None


def entries(directory: Path, base: Path | None = None) -> list[Item]:
    """Every item with a readable file attached, with the best of its files."""
    with localdb.read_only(directory / "zotero.sqlite") as conn:
        types = ", ".join("?" * len(CONTENT_TYPES))
        attachments = conn.execute(
            f"""
            SELECT a.itemID, a.parentItemID, a.linkMode, a.contentType, a.path, i.key, i.libraryID, i.dateAdded
            FROM itemAttachments a JOIN items i ON i.itemID = a.itemID
            WHERE a.contentType IN ({types}) AND a.linkMode IN (0, 1, 2)
              AND a.itemID NOT IN (SELECT itemID FROM deletedItems)
              AND (a.parentItemID IS NULL OR a.parentItemID NOT IN (SELECT itemID FROM deletedItems))
            """,
            tuple(CONTENT_TYPES),
        ).fetchall()
        best: dict[int, tuple] = {}  # item -> (rank, attachment row)
        for row in attachments:
            owner = row["parentItemID"] or row["itemID"]
            rank = RANK[CONTENT_TYPES[row["contentType"]]]
            if owner not in best or rank < best[owner][0]:
                best[owner] = (rank, row)
        if not best:
            return []
        owners = json.dumps(list(best))
        among = "IN (SELECT value FROM json_each(?))"

        def grouped(sql: str) -> dict[int, list[str]]:
            out: dict[int, list[str]] = {}
            for item, value in conn.execute(sql.format(among=among), (owners,)):
                if value:
                    out.setdefault(item, []).append(str(value))
            return out

        fields: dict[int, dict[str, str]] = {}
        for item, name, value in conn.execute(
            f"""
            SELECT d.itemID, f.fieldName, v.value FROM itemData d
            JOIN fields f ON f.fieldID = d.fieldID JOIN itemDataValues v ON v.valueID = d.valueID
            WHERE f.fieldName IN ('title', 'date', 'language', 'publicationTitle', 'DOI', 'ISBN') AND d.itemID {among}
            """,
            (owners,),
        ):
            fields.setdefault(item, {})[name] = str(value)
        creators = grouped(
            "SELECT c.itemID, TRIM(COALESCE(p.lastName, '') || CASE WHEN COALESCE(p.firstName, '') = '' THEN '' ELSE ', ' || p.firstName END)"
            " FROM itemCreators c JOIN creators p ON p.creatorID = c.creatorID"
            " WHERE c.itemID {among} ORDER BY c.itemID, c.orderIndex"
        )
        tags = grouped(
            "SELECT t.itemID, g.name FROM itemTags t JOIN tags g ON g.tagID = t.tagID WHERE t.itemID {among} ORDER BY g.name"
        )
        collections = grouped(
            "SELECT c.itemID, k.collectionName FROM collectionItems c JOIN collections k ON k.collectionID = c.collectionID"
            " WHERE c.itemID {among} ORDER BY k.collectionName"
        )
        owner_rows = {
            row["itemID"]: row
            for row in conn.execute(f"SELECT itemID, key, libraryID, dateAdded FROM items WHERE itemID {among}", (owners,))
        }
    items = []
    for owner, (_, attachment) in best.items():
        path = attachment_path(directory, attachment["key"], attachment["linkMode"], attachment["path"] or "", base)
        if path is None:
            continue
        info = owner_rows.get(owner) or attachment
        values = fields.get(owner, {})
        library = info["libraryID"]
        key = info["key"] if library == USER_LIBRARY else f"{library}/{info['key']}"
        items.append(Item(
            key=f"zotero:{key}", origin="zotero",
            title=values.get("title") or filemeta.title_from_name(path),
            authors="; ".join(dict.fromkeys(creators.get(owner, []))), subjects="; ".join(tags.get(owner, [])),
            shelf="; ".join(dict.fromkeys(collections.get(owner, []))), issued=filemeta.date_prefix(values.get("date", "")),
            language=values.get("language", ""), path=str(path), format=CONTENT_TYPES[attachment["contentType"]],
            ident=filemeta.identifier(values.get("DOI", "")) or filemeta.identifier("isbn:" + values.get("ISBN", "").split()[0] if values.get("ISBN", "").split() else ""),
            added=_epoch(info["dateAdded"]), place=" ".join(filter(None, (values.get("publicationTitle", ""), path.name))),
        ))
    return items


def select_url(key: str) -> str:
    """The zotero:// link that shows an item in the desktop app."""
    library, _, item = key.rpartition("/")
    if library and library != str(USER_LIBRARY):
        return f"zotero://select/items/{library}_{item}"
    return f"zotero://select/library/items/{item}"


# -- citation keys -----------------------------------------------------------
#
# A text quoted in the notebook is cited with the key Zotero knows it by, when
# it is in the library: Better BibTeX's, else Zotero 7's own Citation Key field.

_ARXIV = re.compile(
    r"(?i)(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:\s*|10\.48550/arxiv\.)"
    r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?"
)
_KEYED_FIELDS = ("DOI", "ISBN", "url", "extra", "archiveID", "citationKey")
CACHE_NAME = "zotero-citation-keys.json"


def doi_id(value: str) -> str:
    doi = citation._find_doi(value)
    return f"doi:{doi.lower()}" if doi else ""


def arxiv_ids(value: str) -> list[str]:
    return [f"arxiv:{match.group(1).lower()}" for match in _ARXIV.finditer(value)]


def isbn_ids(value: str) -> list[str]:
    found = (filemeta.identifier("isbn:" + part) for part in re.split(r"[\s,;/()]+", value) if part)
    return [ident for ident in found if ident]


def url_id(value: str) -> str:
    """A URL as matched: without scheme, www., fragment or trailing slash."""
    parts = urlsplit(value.strip())
    host = (parts.hostname or "").removeprefix("www.")
    if not host or parts.scheme not in ("http", "https"):
        return ""
    query = f"?{parts.query}" if parts.query else ""
    return f"url:{host}{parts.path.rstrip('/')}{query}"


def _identifiers(field: str, value: str) -> list[str]:
    if field == "DOI":
        return [doi_id(value), *arxiv_ids(value)]
    if field == "ISBN":
        return isbn_ids(value)
    if field == "url":
        return [url_id(value), doi_id(value) if "doi.org/" in value else "", *arxiv_ids(value)]
    if field == "archiveID":
        return arxiv_ids(value)
    if field == "extra":  # "arXiv: 2312.07511", "DOI: 10…" lines
        dois = [doi_id(line) for line in value.splitlines() if line.lower().startswith("doi:")]
        return [*dois, *arxiv_ids(value)]
    return []


def better_bibtex_files(directory: Path) -> list[Path]:
    """Better BibTeX's databases, the current one first."""
    found = [directory / "better-bibtex.sqlite", *sorted(directory.glob("better-bibtex.migrated/*.sqlite"))]
    found += sorted(directory.glob("better-bibtex*.migrated"))
    return [path for path in found if path.is_file()]


def better_bibtex_keys(directory: Path) -> dict[str, str]:
    """Better BibTeX's citation keys, by "library/item key" (or item id where that is all there is)."""
    for path in better_bibtex_files(directory):
        try:
            with localdb.read_only(path) as conn:
                columns = localdb.columns(conn, "citationkey")
                if "citationKey" not in columns:
                    continue
                if {"itemKey", "libraryID"} <= columns:
                    rows = conn.execute("SELECT libraryID || '/' || itemKey, citationKey FROM citationkey")
                elif "itemID" in columns:
                    rows = conn.execute("SELECT CAST(itemID AS TEXT), citationKey FROM citationkey")
                else:
                    continue
                return {str(item): str(key) for item, key in rows if item and key}
        except (sqlite3.Error, OSError):
            continue
    return {}


def citation_keys(directory: Path) -> dict[str, str]:
    """The citation key of every keyed item, by its identifiers and by "item:library/key".

    Identifiers are doi:…, arxiv:…, isbn:… and url:… as made by the functions above.
    Where several items share one, the user's own library wins, then the oldest item.
    """
    bbt = better_bibtex_keys(directory)
    fields = ", ".join("?" * len(_KEYED_FIELDS))
    items: dict[int, dict] = {}
    with localdb.read_only(directory / "zotero.sqlite") as conn:
        for row in conn.execute(
            f"""
            SELECT i.itemID, i.libraryID, i.key, f.fieldName, v.value FROM items i
            JOIN itemTypes t ON t.itemTypeID = i.itemTypeID
            JOIN itemData d ON d.itemID = i.itemID JOIN fields f ON f.fieldID = d.fieldID
            JOIN itemDataValues v ON v.valueID = d.valueID
            WHERE t.typeName NOT IN ('attachment', 'note', 'annotation') AND f.fieldName IN ({fields})
              AND i.itemID NOT IN (SELECT itemID FROM deletedItems)
            ORDER BY i.libraryID != {USER_LIBRARY}, i.libraryID, i.itemID
            """,
            _KEYED_FIELDS,
        ):
            item = items.setdefault(row["itemID"], {"name": f"{row['libraryID']}/{row['key']}", "fields": []})
            item["fields"].append((row["fieldName"], str(row["value"] or "")))
        if bbt:  # items without identifiers can still be quoted from the library itself
            for row in conn.execute("SELECT itemID, libraryID, key FROM items WHERE itemID NOT IN (SELECT itemID FROM deletedItems)"):
                items.setdefault(row["itemID"], {"name": f"{row['libraryID']}/{row['key']}", "fields": []})
    keys: dict[str, str] = {}
    for item_id, item in items.items():
        native = next((value.strip() for field, value in item["fields"] if field == "citationKey" and value.strip()), "")
        key = bbt.get(item["name"]) or bbt.get(str(item_id)) or native
        if not key:
            continue
        keys.setdefault(f"item:{item['name']}", key)
        for field, value in item["fields"]:
            for ident in _identifiers(field, value):
                if ident:
                    keys.setdefault(ident, key)
    return keys


def _signature(directory: Path) -> list:
    """What changes when the library or its keys do."""
    files = [directory / "zotero.sqlite", *better_bibtex_files(directory)]
    out = []
    for path in files:
        for one in (path, path.with_name(path.name + "-wal")):
            try:
                info = one.stat()
            except OSError:
                continue
            out.append([one.name, info.st_mtime_ns, info.st_size])
    return out


_cached: dict[str, tuple[list, dict[str, str]]] = {}


def cached_citation_keys(directory: Path, cache: Path | None = None) -> dict[str, str]:
    """``citation_keys``, kept in memory and in ``cache`` until the databases change."""
    name, signature = str(directory.resolve()), _signature(directory)
    held = _cached.get(name)
    if held and held[0] == signature:
        return held[1]
    keys = None
    if cache is not None:
        try:
            stored = json.loads(cache.read_text(encoding="utf-8"))
            if stored.get("directory") == name and stored.get("signature") == signature:
                keys = dict(stored["keys"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    if keys is None:
        keys = citation_keys(directory)
        if cache is not None:
            try:
                data = json.dumps({"directory": name, "signature": signature, "keys": keys}, ensure_ascii=False)
                net.write_atomic(cache, data.encode("utf-8"))
            except OSError:
                pass
    _cached[name] = (signature, keys)
    return keys


def citation_key(directory: Path, identifiers: list[str], cache: Path | None = None) -> str:
    """Zotero's citation key for the first of ``identifiers`` it knows, else ''."""
    keys = cached_citation_keys(directory, cache)
    return next((keys[ident] for ident in identifiers if ident in keys), "")
