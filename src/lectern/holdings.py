"""The reader's own libraries, searched in the Library tab.

Four kinds of holdings are indexed together in ``library.db`` in the data
directory:

- files in chosen folders (PDF, EPUB, Markdown, plain text, HTML), named by
  their own metadata or else their file name; re-read only when they change;
- a Calibre library (``calibre``), its best readable format per book;
- the files attached to Zotero items (``zoterofiles``);
- the Markdown notes of the Obsidian vault.

Each has a stable key, and so a stable book id: ``file:/abs/path``,
``calibre:<id>``, ``zotero:<item key>``, ``vault:<path in the vault>``.
Indexing runs in a background thread; searches use what is indexed so far.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat as stats
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path

from lectern import documents, filemeta, paths
from lectern import query as queries
from lectern.catalog import Book, _fts
from lectern.net import BookNotAvailable, TooLarge
from lectern.query import Query
from lectern.remote import Tick, make_book, no_tick, remote_id

LIBRARY = "library"
NAME = "Library"
EXTENSIONS = {
    ".pdf": "PDF", ".epub": "EPUB", ".md": "Markdown", ".markdown": "Markdown",
    ".txt": "Text", ".html": "HTML", ".htm": "HTML",
}
DEFAULT_FOLDERS = ("~/Documents", "~/Books")
# Folders never worth walking into.
SKIP_DIRS = {
    "node_modules", "__pycache__", "site-packages", "venv", "Library", "Applications", "build", "dist", "target",
}
# Folders that macOS shows as files: applications, libraries, documents.
PACKAGES = (
    ".app", ".bundle", ".framework", ".photoslibrary", ".musiclibrary", ".pages", ".numbers", ".key", ".rtfd",
    ".xcodeproj", ".xcworkspace", ".sparsebundle", ".plugin", ".kext", ".lproj",
)
MAX_FILES = 50_000  # per refresh, over all folders
MAX_DEPTH = 12
MAX_BYTES = 300_000_000  # the largest file that is opened
STALE_SECONDS = 600.0  # an index older than this is refreshed in the background
FIRST_WAIT = 8.0  # how long the first search waits for the first indexing
COMMIT_EVERY = 100
SEARCH_LIMIT = 200
_DATALESS = 0x40000000  # macOS: the file's content is in the cloud, not here
ICLOUD = ".icloud"  # older macOS: .name.pdf.icloud stands for name.pdf
IN_CLOUD = "in iCloud, not downloaded"
MISSING = "file not on this computer"  # such as a Zotero attachment kept only online

# Settings, kept in the catalogue's meta table.
FOLDERS_KEY = "library_folders"  # JSON list of folders
CALIBRE_KEY = "library_calibre"  # "" to look for it, "off", or the library folder
ZOTERO_KEY = "library_zotero"  # "" for ~/Zotero, "off", or the Zotero data directory
VAULT_KEY = "library_vault"  # "off" leaves the Obsidian vault out
OFF = "off"

ORIGINS = {"file": "", "vault": "Obsidian vault", "calibre": "Calibre", "zotero": "Zotero"}
# What kind: in a query can name.
KINDS = {
    "pdf": ("format", "PDF"), "epub": ("format", "EPUB"), "md": ("format", "Markdown"),
    "markdown": ("format", "Markdown"), "txt": ("format", "Text"), "text": ("format", "Text"),
    "html": ("format", "HTML"), "file": ("origin", "file"), "files": ("origin", "file"),
    "vault": ("origin", "vault"), "note": ("origin", "vault"), "notes": ("origin", "vault"),
    "calibre": ("origin", "calibre"), "zotero": ("origin", "zotero"),
}


@dataclass(frozen=True)
class Item:
    key: str
    origin: str  # file, vault, calibre or zotero
    title: str
    authors: str = ""
    subjects: str = ""  # tags
    shelf: str = ""  # folder, series or collections
    issued: str = ""
    language: str = ""
    path: str = ""
    format: str = ""
    added: float = 0.0  # when added or last changed, seconds since the epoch
    place: str = ""  # where it is, for searching by path words
    ident: str = ""  # doi:… or isbn:…
    digest: str = ""  # of the file's size and first bytes
    note: str = ""  # such as "in iCloud, not downloaded"
    also: tuple[str, ...] = ()  # the other origins of the same book

    @property
    def badge(self) -> str:
        """Its format and where it is: PDF · Zotero · Calibre."""
        origins = [ORIGINS.get(origin, "") for origin in (self.origin, *self.also)]
        if self.also and self.origin == "file":
            origins[0] = "folder"
        return " · ".join(dict.fromkeys(filter(None, (self.format, *origins, self.note))))

    def book(self) -> Book:
        summary = "\n".join(filter(None, (self.badge, _home(self.path))))
        return make_book(
            LIBRARY, self.key, self.title, authors=self.authors, subjects=self.subjects, bookshelves=self.shelf,
            issued=self.issued, language=self.language, summary=summary,
        )


def matching(books: list[Book], query: str | Query) -> list[Book]:
    """The books whose title, authors or subjects have every word of ``query`` and none it excludes.

    For lists kept outside the index, such as the shelf (``kind:shelf``).
    """
    parsed = queries.parse(query)

    def text(book: Book) -> str:
        return " ".join((book.title, book.authors, book.subjects, book.bookshelves, book.language)).lower()

    def has(book: Book, term) -> bool:
        return all(word.lower() in text(book) for word in term.words)

    return [
        book for book in books
        if all(has(book, term) for term in parsed.positive) and not any(has(book, term) for term in parsed.negative)
    ]


def badge(book: Book) -> str:
    """The badge of a library book, from the first line of its summary."""
    return book.summary.partition("\n")[0]


def file_digest(path: Path) -> str:
    """A fingerprint of a file that is cheap to take: its size and first 64 kB."""
    try:
        info = path.stat()
        if _is_dataless(info):
            return ""  # reading it would download it
        with open(path, "rb") as handle:
            head = handle.read(65536)
    except OSError:
        return ""
    return hashlib.sha1(info.st_size.to_bytes(8, "big") + head).hexdigest()


def merge_duplicates(items: list[Item]) -> list[Item]:
    """One entry per book found in several places, by DOI, ISBN or file.

    The first of them is kept, with the others' origins in ``also``.
    """
    kept: list[Item] = []
    owner: dict[str, int] = {}
    for item in items:
        marks = [mark for mark in (item.ident, item.digest and f"sha:{item.digest}") if mark]
        index = next((owner[mark] for mark in marks if mark in owner), None)
        if index is None:
            index = len(kept)
            kept.append(item)
        else:
            first = kept[index]
            if item.origin != first.origin and item.origin not in first.also:
                kept[index] = replace(first, also=(*first.also, item.origin))
        for mark in marks:
            owner.setdefault(mark, index)
    return kept


def book_id(key: str) -> int:
    return remote_id(LIBRARY, key)


def _home(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


# -- settings --------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    folders: tuple[Path, ...] = ()
    calibre: Path | None = None  # the library folder, with metadata.db
    zotero: Path | None = None  # the data directory, with zotero.sqlite
    vault: Path | None = None


GetMeta = Callable[[str, str], str]


def suggested_folders() -> list[str]:
    """The usual places for documents that exist here."""
    return [folder for folder in DEFAULT_FOLDERS if Path(folder).expanduser().is_dir()]


def folder_list(get_meta: GetMeta) -> list[str]:
    """The chosen folders as written; the suggestions until some are chosen."""
    value = get_meta(FOLDERS_KEY, "")
    if not value:
        return suggested_folders()
    try:
        folders = json.loads(value)
    except ValueError:
        return []
    return [str(folder) for folder in folders if isinstance(folder, str) and folder.strip()]


def load_settings(get_meta: GetMeta) -> Settings:
    from lectern import calibre, zoterofiles

    folders = []
    for folder in folder_list(get_meta):
        path = Path(folder).expanduser()
        if path.is_absolute():
            folders.append(path)
    calibre_value = get_meta(CALIBRE_KEY, "").strip()
    zotero_value = get_meta(ZOTERO_KEY, "").strip()
    vault = get_meta("obsidian_vault", "").strip()
    return Settings(
        folders=tuple(dict.fromkeys(folders)),
        calibre=None if calibre_value == OFF else calibre.find_library(calibre_value),
        zotero=None if zotero_value == OFF else zoterofiles.find_directory(zotero_value),
        vault=Path(vault).expanduser() if vault and get_meta(VAULT_KEY, "") != OFF else None,
    )


def current_settings() -> Settings:
    """The settings saved in the catalogue, read from any thread."""
    db = paths.db_path()
    values: dict[str, str] = {}
    if db.exists():
        try:
            with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)) as conn:
                values = dict(conn.execute("SELECT key, value FROM meta WHERE key LIKE 'library_%' OR key = 'obsidian_vault'"))
        except sqlite3.Error:
            pass
    return load_settings(lambda key, default: values.get(key, default))


# -- walking folders -------------------------------------------------------


def _is_dataless(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_flags", 0) & _DATALESS)


def placeholder(path: Path) -> Path:
    """Where iCloud keeps the stand-in of a file it has not downloaded: .name.pdf.icloud."""
    return path.with_name(f".{path.name}{ICLOUD}")


def walk(roots: list[Path], skip: set[Path], suffixes: set[str], tick: Tick = no_tick, limit: int = MAX_FILES) -> Iterator[tuple[Path, os.stat_result, bool]]:
    """Files under ``roots`` with one of ``suffixes``, without hidden folders,
    packages or symbolic links to folders, and nothing under ``skip``.

    The third value says the file is in iCloud only: the path is then where
    it will be once downloaded, the stat that of its stand-in.
    """
    count = 0
    pending = [(root, 0) for root in roots]
    seen: set[Path] = set()
    while pending:
        folder, depth = pending.pop()
        if folder in seen or folder in skip:
            continue
        seen.add(folder)
        tick()
        try:
            entries = sorted(os.scandir(folder), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            name, in_cloud = entry.name, False
            if name.startswith(".") and name.endswith(ICLOUD) and Path(name[1 : -len(ICLOUD)]).suffix.lower() in suffixes:
                name, in_cloud = name[1 : -len(ICLOUD)], True
            elif name.startswith((".", "~$")):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < MAX_DEPTH and entry.name not in SKIP_DIRS and not entry.name.lower().endswith(PACKAGES):
                        pending.append((Path(entry.path), depth + 1))
                    continue
                if Path(name).suffix.lower() not in suffixes or not entry.is_file():
                    continue
                info = entry.stat()
            except OSError:
                continue
            if not stats.S_ISREG(info.st_mode) or (info.st_size == 0 and not in_cloud):
                continue
            yield Path(folder) / name, info, in_cloud
            count += 1
            if count >= limit:
                return


# -- the index -------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    key TEXT PRIMARY KEY,
    origin TEXT NOT NULL,
    title TEXT NOT NULL,
    authors TEXT NOT NULL,
    subjects TEXT NOT NULL,
    bookshelves TEXT NOT NULL,
    issued TEXT NOT NULL,
    language TEXT NOT NULL,
    path TEXT NOT NULL,
    format TEXT NOT NULL,
    added REAL NOT NULL,
    place TEXT NOT NULL,
    ident TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    mtime REAL NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS items_by_added ON items (added);
CREATE INDEX IF NOT EXISTS items_by_origin ON items (origin);
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    title, authors, subjects, bookshelves, place, tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
_FIELDS = "key, origin, title, authors, subjects, bookshelves, issued, language, path, format, added, place, ident, digest, note"
_COUNT = len(_FIELDS.split(", "))


def _item(row: sqlite3.Row) -> Item:
    return Item(
        key=row["key"], origin=row["origin"], title=row["title"], authors=row["authors"], subjects=row["subjects"],
        shelf=row["bookshelves"], issued=row["issued"], language=row["language"], path=row["path"],
        format=row["format"], added=row["added"], place=row["place"], ident=row["ident"], digest=row["digest"],
        note=row["note"],
    )


def _ignored_by_obsidian(vault: Path, relative: str, cache: dict[Path, tuple]) -> bool:
    """Whether Obsidian leaves the note out (attachments, Excluded files)."""
    from lectern import vault as vaults

    if vault not in cache:
        cache[vault] = vaults.ignored(vault)
    folders, patterns = cache[vault]
    return any(relative == folder or relative.startswith(folder + "/") for folder in folders) or any(
        pattern.search(relative) for pattern in patterns
    )


def _forget_text(key: str) -> None:
    """Drop the text extracted from a file that has changed since."""
    paths.book_path(book_id(key)).unlink(missing_ok=True)


@dataclass
class Report:
    """What a refresh did."""

    files: int = 0  # files and notes looked at
    changed: int = 0
    imported: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


class Index:
    def __init__(self, path: Path, forget: Callable[[str], None] = _forget_text) -> None:
        self.path = path
        self.forget = forget

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
        if columns and "note" not in columns:  # an index of an older version: only a cache
            conn.executescript("DROP TABLE items; DROP TABLE items_fts; DELETE FROM state;")
        conn.executescript(SCHEMA)
        return conn

    # -- writing --------------------------------------------------------

    @staticmethod
    def _put(conn: sqlite3.Connection, item: Item, mtime: float = 0.0, size: int = 0) -> None:
        values = (
            item.key, item.origin, item.title, item.authors, item.subjects, item.shelf, item.issued,
            item.language, item.path, item.format, item.added, item.place, item.ident, item.digest, item.note,
        )
        old = conn.execute("SELECT rowid FROM items WHERE key = ?", (item.key,)).fetchone()
        if old:
            rowid = old[0]
            conn.execute("DELETE FROM items_fts WHERE rowid = ?", (rowid,))
            conn.execute(
                f"UPDATE items SET ({_FIELDS}, mtime, size) = ({', '.join('?' * (_COUNT + 2))}) WHERE rowid = ?",
                (*values, mtime, size, rowid),
            )
        else:
            rowid = conn.execute(
                f"INSERT INTO items ({_FIELDS}, mtime, size) VALUES ({', '.join('?' * (_COUNT + 2))})", (*values, mtime, size)
            ).lastrowid
        conn.execute(
            "INSERT INTO items_fts (rowid, title, authors, subjects, bookshelves, place) VALUES (?, ?, ?, ?, ?, ?)",
            (rowid, item.title, item.authors, item.subjects, item.shelf, item.place),
        )

    @staticmethod
    def _drop(conn: sqlite3.Connection, keys: list[str]) -> None:
        for key in keys:
            row = conn.execute("SELECT rowid FROM items WHERE key = ?", (key,)).fetchone()
            if row:
                conn.execute("DELETE FROM items_fts WHERE rowid = ?", (row[0],))
                conn.execute("DELETE FROM items WHERE rowid = ?", (row[0],))

    @staticmethod
    def _state(conn: sqlite3.Connection, name: str) -> str:
        row = conn.execute("SELECT value FROM state WHERE name = ?", (name,)).fetchone()
        return row[0] if row else ""

    @staticmethod
    def _set_state(conn: sqlite3.Connection, name: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO state (name, value) VALUES (?, ?)", (name, value))

    def refresh(self, settings: Settings, tick: Tick = no_tick, seen_file: Callable[[int], None] = lambda n: None) -> Report:
        """Bring the index up to date with the folders, the vault, Calibre and Zotero."""
        report = Report()
        with closing(self.connect()) as conn:
            vault = settings.vault.expanduser().resolve() if settings.vault and settings.vault.is_dir() else None
            elsewhere = {vault, settings.calibre, settings.zotero} - {None}
            roots = [folder.expanduser().resolve() for folder in settings.folders]
            self._scan(conn, "file", roots, {p.resolve() for p in elsewhere}, set(EXTENSIONS), tick, report, seen_file)
            self._scan(conn, "vault", [vault] if vault else [], set(), {".md", ".markdown"}, tick, report, seen_file)
            self._import(conn, "calibre", settings.calibre, "metadata.db", report)
            self._import(conn, "zotero", settings.zotero, "zotero.sqlite", report)
            with conn:
                self._set_state(conn, "refreshed", str(time.time()))
        return report

    def _scan(
        self, conn: sqlite3.Connection, origin: str, roots: list[Path], skip: set[Path], suffixes: set[str],
        tick: Tick, report: Report, seen_file: Callable[[int], None],
    ) -> None:
        known = {row["key"]: (row["mtime"], row["size"]) for row in conn.execute("SELECT key, mtime, size FROM items WHERE origin = ?", (origin,))}
        seen: set[str] = set()
        walked = [root for root in roots if root.is_dir()]
        pending = files = 0
        hidden: dict[Path, tuple] = {}
        for path, info, in_cloud in walk(walked, skip, suffixes, tick):
            files += 1
            report.files += 1
            seen_file(report.files)
            root = next((r for r in walked if path.is_relative_to(r)), path.parent)
            relative = path.relative_to(root).as_posix()
            if origin == "vault" and _ignored_by_obsidian(root, relative, hidden):
                continue
            key = f"vault:{relative}" if origin == "vault" else f"file:{path}"
            seen.add(key)
            if known.get(key) == (info.st_mtime, info.st_size):
                continue
            local = not in_cloud and not _is_dataless(info)
            meta = filemeta.describe(path, read_content=local)
            folder = path.parent.relative_to(root).as_posix() if origin == "vault" else path.parent.name
            item = Item(
                key=key, origin=origin, title=meta.title, authors=meta.authors, subjects=meta.subjects,
                shelf="" if folder == "." else folder, issued=meta.issued, language=meta.language, path=str(path),
                format=EXTENSIONS[path.suffix.lower()], added=info.st_mtime, place=f"{root.name}/{relative}",
                ident=meta.ident, digest=file_digest(path) if local else "", note="" if local else IN_CLOUD,
            )
            if key in known:
                self.forget(key)
            self._put(conn, item, info.st_mtime, info.st_size)
            report.changed += 1
            pending += 1
            if pending >= COMMIT_EVERY:  # let searches see the first ones
                conn.commit()
                pending = 0
        complete = files < MAX_FILES
        if not complete:
            report.problems.append(f"only the first {MAX_FILES:,} files were indexed")
        missing = [root for root in roots if not root.is_dir()]
        gone = []
        for key in known.keys() - seen:
            if origin == "vault":
                if complete or not walked:
                    gone.append(key)
                continue
            path = Path(key.removeprefix("file:"))
            if any(path.is_relative_to(root) for root in missing):
                continue  # on a disk that is not mounted, say
            if complete or not any(path.is_relative_to(root) for root in walked):
                gone.append(key)
        self._drop(conn, gone)
        conn.commit()

    def _import(self, conn: sqlite3.Connection, origin: str, folder: Path | None, database: str, report: Report) -> None:
        """Read a Calibre or Zotero database again if it changed."""
        from lectern import calibre, zoterofiles

        if folder is None:
            if self._state(conn, origin):
                with conn:
                    conn.execute("DELETE FROM items_fts WHERE rowid IN (SELECT rowid FROM items WHERE origin = ?)", (origin,))
                    conn.execute("DELETE FROM items WHERE origin = ?", (origin,))
                    conn.execute("DELETE FROM state WHERE name = ?", (origin,))
            return
        db = folder / database
        try:
            versions = [db.stat().st_mtime]
            wal = db.with_name(db.name + "-wal")
            if wal.exists():
                versions.append(wal.stat().st_mtime)
        except OSError as exc:
            report.problems.append(f"{ORIGINS[origin]}: {exc}")
            return
        signature = f"{folder}|{versions}"
        if self._state(conn, origin) == signature:
            return
        try:
            if origin == "calibre":
                items = calibre.entries(folder)
            else:
                items = zoterofiles.entries(folder, zoterofiles.base_attachment_path())
        except (OSError, sqlite3.Error) as exc:
            report.problems.append(f"could not read {ORIGINS[origin]}: {exc}")
            return
        before = {
            row["key"]: (row["path"], row["mtime"], row["size"], row["digest"])
            for row in conn.execute("SELECT key, path, mtime, size, digest FROM items WHERE origin = ?", (origin,))
        }
        with conn:
            conn.execute("DELETE FROM items_fts WHERE rowid IN (SELECT rowid FROM items WHERE origin = ?)", (origin,))
            conn.execute("DELETE FROM items WHERE origin = ?", (origin,))
            for item in items:
                try:
                    info = os.stat(item.path)
                except OSError:
                    info = None
                mtime, size = (info.st_mtime, info.st_size) if info else (0.0, 0)
                old = before.get(item.key)
                if old and old[:3] == (item.path, mtime, size):
                    digest = old[3]  # unchanged: no need to read it again
                else:
                    digest = file_digest(Path(item.path)) if info else ""
                    if old:
                        self.forget(item.key)
                note = item.note or ("" if info else MISSING)
                self._put(conn, replace(item, digest=digest, note=note), mtime, size)
            self._set_state(conn, origin, signature)
        report.imported[origin] = len(items)

    # -- reading --------------------------------------------------------

    def refreshed(self) -> bool:
        """Whether the index was ever completed."""
        if not self.path.exists():
            return False
        with closing(self.connect()) as conn:
            return bool(self._state(conn, "refreshed"))

    def count(self) -> dict[str, int]:
        with closing(self.connect()) as conn:
            return {row[0]: row[1] for row in conn.execute("SELECT origin, count(*) FROM items GROUP BY origin")}

    def get(self, key: str) -> Item | None:
        with closing(self.connect()) as conn:
            row = conn.execute(f"SELECT {_FIELDS} FROM items WHERE key = ?", (key,)).fetchone()
        return _item(row) if row else None

    def recent(self, limit: int = SEARCH_LIMIT) -> list[Item]:
        """The most recently added or changed, each book once."""
        with closing(self.connect()) as conn:
            rows = conn.execute(f"SELECT {_FIELDS} FROM items ORDER BY added DESC LIMIT ?", (2 * limit,)).fetchall()
        return merge_duplicates([_item(row) for row in rows])[:limit]

    def random(self, count: int) -> list[Item]:
        with closing(self.connect()) as conn:
            rows = conn.execute(f"SELECT {_FIELDS} FROM items ORDER BY random() LIMIT ?", (count,)).fetchall()
        return [_item(row) for row in rows]

    def search(self, query: str | Query, limit: int = SEARCH_LIMIT) -> list[Item]:
        parsed = queries.parse(query)
        where: list[str] = []
        values: list = []
        if parsed.after:
            where.append("i.issued != '' AND i.issued >= substr(?, 1, length(i.issued))")
            values.append(parsed.after.isoformat())
        if parsed.before:
            where.append("i.issued != '' AND i.issued <= ?")
            values.append(parsed.before.isoformat())
        if parsed.language:
            where.append("('; ' || i.language) LIKE ?")
            values.append(f"%; {parsed.language}%")
        if parsed.kind and parsed.kind != "any":
            column, value = KINDS.get(parsed.kind, ("format", parsed.kind))
            where.append(f"lower(i.{column}) = lower(?)")
            values.append(value)
        for term in parsed.negative:
            where.append("i.rowid NOT IN (SELECT rowid FROM items_fts WHERE items_fts MATCH ?)")
            values.append(_fts(term))
        order = {"new": "i.issued DESC, i.added DESC", "old": "i.issued = '', i.issued, i.added", "title": "i.title COLLATE NOCASE"}.get(parsed.sort)
        fields = ", ".join(f"i.{name}" for name in _FIELDS.split(", "))
        match = " AND ".join(_fts(term) for term in parsed.positive)
        with closing(self.connect()) as conn:
            if not match:
                rows = conn.execute(
                    f"SELECT {fields} FROM items i WHERE {' AND '.join(where) or '1'} ORDER BY {order or 'i.added DESC'} LIMIT ?",
                    (*values, 2 * limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT {fields} FROM items_fts JOIN items i ON i.rowid = items_fts.rowid
                    WHERE {' AND '.join(['items_fts MATCH ?', *where])}
                    ORDER BY {order or 'bm25(items_fts, 10.0, 5.0, 2.0, 2.0, 1.0)'} LIMIT ?
                    """,
                    (match, *values, 2 * limit),
                ).fetchall()
        return merge_duplicates([_item(row) for row in rows])[:limit]


def default_index() -> Index:
    return Index(paths.data_dir() / "library.db")


# -- indexing in the background --------------------------------------------

_lock = threading.Lock()
_worker: threading.Thread | None = None
_fresh_at = 0.0  # time.monotonic() of the last finished refresh
_progress = 0  # files looked at by the running refresh
_last_report: Report | None = None


def invalidate() -> None:
    """The settings changed: index again at the next chance."""
    global _fresh_at
    _fresh_at = 0.0


def indexing() -> bool:
    return _worker is not None and _worker.is_alive()


def progress() -> int:
    return _progress


def last_report() -> Report | None:
    return _last_report


def refresh_in_background(index: Index | None = None, settings: Settings | None = None, force: bool = False) -> threading.Thread | None:
    """Start refreshing the index unless that is running or was done lately."""
    global _worker
    with _lock:
        if indexing():
            return _worker
        if not force and _fresh_at and time.monotonic() - _fresh_at < STALE_SECONDS:
            return None

        def run() -> None:
            global _fresh_at, _progress, _last_report
            _progress = 0

            def seen(count: int) -> None:
                global _progress
                _progress = count

            try:
                _last_report = (index or default_index()).refresh(settings or current_settings(), seen_file=seen)
            except (OSError, sqlite3.Error) as exc:
                _last_report = Report(problems=[str(exc)])
            finally:
                _fresh_at = time.monotonic()

        _worker = threading.Thread(target=run, name="library-index", daemon=True)
        _worker.start()
        return _worker


def _ready(index: Index, settings: Settings | None, tick: Tick, warn: Callable[[str], None], wait: float) -> None:
    """Refresh in the background; the first time, wait a little for it."""
    worker = refresh_in_background(index, settings)
    if worker is None or index.refreshed():
        return
    end = time.monotonic() + wait
    while worker.is_alive() and time.monotonic() < end:
        tick()
        worker.join(0.1)
    if worker.is_alive():
        warn(f"Library: still indexing your folders ({_progress:,} files so far); search again in a moment")


# -- the source ------------------------------------------------------------


def search(
    query: str | Query, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None,
    index: Index | None = None, settings: Settings | None = None, wait: float = FIRST_WAIT,
) -> list[Book]:
    """Books of the library matching ``query``; without one, the most recently added."""
    index = index or default_index()
    _ready(index, settings, tick, warn, wait)
    parsed = queries.parse(query)
    items = index.recent() if parsed.empty else index.search(parsed)
    if not items and parsed.empty and not indexing():
        warn("Your library is empty. Add a folder: , on the Library tab (or space w l)")
    return [item.book() for item in items]


def random_books(
    count: int = 10, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None,
    index: Index | None = None, settings: Settings | None = None, wait: float = FIRST_WAIT,
) -> list[Book]:
    index = index or default_index()
    _ready(index, settings, tick, warn, wait)
    return [item.book() for item in index.random(count)]


def locate(key: str, index: Index | None = None, settings: Settings | None = None) -> Item:
    """The indexed item of ``key``, looked up afresh if it is not (yet) indexed."""
    from lectern import calibre, zoterofiles

    index = index or default_index()
    found = index.get(key)
    if found:
        return found
    origin, _, rest = key.partition(":")
    if origin == "file":
        path = Path(rest)
        return Item(key, "file", filemeta.title_from_name(path), path=str(path), format=EXTENSIONS.get(path.suffix.lower(), ""))
    settings = settings or current_settings()
    if origin == "vault" and settings.vault:
        vault = settings.vault.expanduser().resolve()
        path = (vault / rest).resolve()
        if path.is_relative_to(vault):
            return Item(key, "vault", filemeta.title_from_name(path), path=str(path), format="Markdown")
    try:
        if origin == "calibre" and settings.calibre:
            found = next((item for item in calibre.entries(settings.calibre) if item.key == key), None)
        elif origin == "zotero" and settings.zotero:
            found = next((item for item in zoterofiles.entries(settings.zotero, zoterofiles.base_attachment_path()) if item.key == key), None)
    except (OSError, sqlite3.Error):
        found = None
    if found:
        return found
    raise BookNotAvailable(f"{key} is not in your library any more")


def read_file(path: Path, tick: Tick = no_tick) -> documents.Extracted:
    """Title and text of a document on this computer."""
    suffix = path.suffix.lower()
    if suffix not in EXTENSIONS:
        raise BookNotAvailable(f"{path.name}: not a PDF, EPUB, Markdown, text or HTML file")
    try:
        if path.stat().st_size > MAX_BYTES:
            raise TooLarge(f"{path.name} is larger than {MAX_BYTES // 1_000_000} MB")
        data = path.read_bytes()
    except FileNotFoundError as exc:
        if placeholder(path).exists():
            raise BookNotAvailable(f"{path.name} is {IN_CLOUD}: open it in Finder to download it, then try again") from exc
        raise BookNotAvailable(f"{path} is not there any more") from exc
    if suffix == ".pdf":
        return documents.pdf(data, tick)
    if suffix == ".epub":
        return documents.epub(data, tick)
    if suffix in (".html", ".htm"):
        return documents.web_page(data, path.as_uri())
    content = documents.decode(data)
    if suffix in (".md", ".markdown"):
        return documents.Extracted("", documents.markdown(content))
    return documents.Extracted("", content)


def fetch_text(key: str, tick: Tick = no_tick, index: Index | None = None, settings: Settings | None = None) -> str:
    """The text of a library item, with its title on top."""
    item = locate(key, index, settings)
    extracted = read_file(Path(item.path), tick)
    title = item.title or extracted.title
    content = extracted.content
    if title and not content.lstrip().lower().startswith(title.lower()):
        content = f"{title}\n\n{content}"
    return content


def web_url(key: str) -> str:
    """Where the item is: the file, or the item in Zotero."""
    from lectern import zoterofiles

    origin, _, rest = key.partition(":")
    if origin == "zotero":
        return zoterofiles.select_url(rest)
    if origin == "file":
        return Path(rest).as_uri() if rest.startswith("/") else rest
    try:
        item = default_index().get(key)
    except (OSError, sqlite3.Error):
        item = None
    return Path(item.path).as_uri() if item and item.path else key
