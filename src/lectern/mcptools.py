"""What Claude Code, OpenCode and other MCP clients may see of the desk.

Plain functions on a ``Desk``, without the MCP SDK, so that they can be
tested on their own; ``mcpserver`` publishes them as tools. Everything is
read from the app's own data directory (``LECTERN_DATA``) with the database
opened read-only. Outputs are bounded: lists take ``limit`` and ``offset``,
texts are read a stretch of paragraphs or lines at a time.

What writes:

- ``open_location`` saves a new text the way the app does (its file in the
  books folder, its name in the database);
- ``add_to_notebook``, ``quick_note`` and ``draft_email`` only when the desk
  was made with ``writes=True`` (``lectern mcp --allow-writes``). Notes are
  written atomically; ``draft_email`` opens a new message for the user to
  check and send, and nothing here can send mail.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta
from itertools import islice
from pathlib import Path

from lectern import citation, diary, gutenberg, holdings, library, notebook, paths, text
from lectern import query as queries
from lectern import vault as vaults
from lectern.annotations import Annotations
from lectern.catalog import SCHEMA, Book, Catalog
from lectern.notes import DEFAULT_FOLDER as NOTES_FOLDER
from lectern.notes import file_id, file_name

MAX_LIMIT = 100  # items in one answer
MAX_PARAGRAPHS = 100  # paragraphs in one answer
MAX_CHARS = 40_000  # characters of text in one answer
MAX_LINES = 1000  # lines of a note in one answer
MAX_DAYS = 62  # days in one calendar answer
CONTEXT_ENV = "LECTERN_CONTEXT"  # a JSON file the app writes: what is being read


class DeskError(Exception):
    """Something the client should be told in words."""


def _clamp(value: int | None, default: int, top: int) -> int:
    if value is None:
        return default
    return max(1, min(int(value), top))


def _page(items: list, limit: int, offset: int) -> dict:
    """A page of a list, with where the next starts."""
    offset = max(0, int(offset or 0))
    chosen = items[offset : offset + limit]
    following = offset + len(chosen)
    return {"total": len(items), "offset": offset, "items": chosen, "next_offset": following if following < len(items) else None}


def _day(value: str | None, default: date | None = None) -> date:
    if not value:
        return default or date.today()
    value = value.strip().lower()
    today = date.today()
    if value == "today":
        return today
    if value == "yesterday":
        return today - timedelta(days=1)
    if value == "tomorrow":
        return today + timedelta(days=1)
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise DeskError(f"not a day: {value!r} (use YYYY-MM-DD, today, yesterday or tomorrow)") from exc


def readonly_connection(db: Path) -> sqlite3.Connection:
    """The app's database, opened so that nothing can be written through it."""
    if not db.exists():  # a desk that never ran the app: make the tables once
        with closing(sqlite3.connect(str(db))) as conn:
            conn.executescript(SCHEMA)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.create_function("alive", 3, queries.alive, deterministic=True)
    return conn


class ReadOnlyIndex(holdings.Index):
    """The Library tab's index, read as it stands (never refreshed from here)."""

    def connect(self) -> sqlite3.Connection:
        if not self.path.exists():
            raise DeskError("the Library has not been indexed yet: open the Library tab in lectern once")
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn


def book_summary(book: Book, saved: bool | None = None) -> dict:
    found = {
        "id": book.id, "title": book.short_title, "authors": book.authors, "source": book.source,
        "key": book.key, "issued": book.issued, "url": _url(book),
    }
    if saved is not None:
        found["saved"] = saved
    if book.summary:
        found["summary"] = book.summary[:300]
    return found


def _url(book: Book) -> str:
    try:
        return book.url
    except Exception:  # noqa: BLE001 - a URL is a nicety
        return ""


class Desk:
    """The reader's texts, notes, vault, calendar, docs and mail, for an assistant."""

    def __init__(self, writes: bool = False, context_file: Path | None = None) -> None:
        self.writes = writes
        self.conn = readonly_connection(paths.db_path())
        self.catalog = Catalog(self.conn)
        self.annotations = Annotations(self.conn)
        self.context_file = context_file or (Path(os.environ[CONTEXT_ENV]) if os.environ.get(CONTEXT_ENV) else None)
        self._found: dict[int, Book] = {}  # texts met in searches of this session
        self._texts: dict[tuple, list[str]] = {}  # paragraphs of texts read lately

    # -- settings and places -------------------------------------------------

    def meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default

    @property
    def vault(self) -> Path | None:
        value = self.meta("obsidian_vault")
        return Path(value) if value and Path(value).is_dir() else None

    def need_vault(self) -> Path:
        vault = self.vault
        if vault is None:
            raise DeskError("no Obsidian vault is chosen in lectern (press , in the app to choose one)")
        return vault

    def notebook_dir(self) -> Path:
        vault = self.vault
        return paths.data_dir() / "notebook" if vault is None else vault / (self.meta("notebook_folder") or notebook.DEFAULT_FOLDER)

    def text_notes_dir(self) -> Path:
        vault = self.vault
        return paths.data_dir() / "notes" if vault is None else vault / (self.meta("notes_folder") or NOTES_FOLDER)

    def roots(self) -> list[Path]:
        """The folders whose notes may be read."""
        found = [self.vault, self.notebook_dir(), self.text_notes_dir()]
        return [root.resolve() for root in dict.fromkeys(found) if root is not None and root.is_dir()]

    def _shown(self, path: Path) -> str:
        """A note's path as the client should give it back."""
        for root in self.roots():
            if path.resolve().is_relative_to(root):
                if self.vault and root == self.vault.resolve():
                    return path.resolve().relative_to(root).as_posix()
                return str(path)
        return str(path)

    # -- texts ---------------------------------------------------------------

    def book(self, text_id: int) -> Book:
        book = self._found.get(int(text_id)) or self.catalog.find(int(text_id))
        if book is None:
            raise DeskError(f"no text with id {text_id}; search_texts gives the ids")
        return book

    def _remember(self, books: list[Book]) -> None:
        for book in books:
            self._found[book.id] = book

    def is_saved(self, book: Book) -> bool:
        return paths.book_path(book.id).exists()

    def paragraphs(self, book: Book, fetch: bool = False) -> list[str]:
        """The paragraphs of a text, numbered from 0 as in the app."""
        path = paths.book_path(book.id)
        if path.exists():
            stamp = path.stat().st_mtime
            cached = self._texts.get((book.id, stamp))
            if cached is None:
                cached = text.paragraphs(text.strip_boilerplate(gutenberg.read_book(path)))
                self._texts = {key: value for key, value in list(self._texts.items())[-7:]}
                self._texts[(book.id, stamp)] = cached
            return cached
        if book.source == holdings.LIBRARY:  # a file on this computer: read where it is
            content = holdings.fetch_text(book.key, index=ReadOnlyIndex(paths.data_dir() / "library.db"))
            return text.paragraphs(text.strip_boilerplate(content))
        if not fetch:
            raise DeskError(
                f"“{book.short_title}” is not saved on this computer; call read_text with fetch=true to download it"
            )
        self.save(book)
        return self.paragraphs(book)

    def save(self, book: Book) -> Book:
        """Download a text and remember it, as the app does when it opens one."""
        from lectern import sources

        path = paths.book_path(book.id)
        if not path.exists():
            sources.fetch(book, path)
        if book.source != sources.GUTENBERG:
            with closing(sqlite3.connect(str(paths.db_path()), timeout=10)) as conn:
                Catalog(conn).save_remote(book)
        self._remember([book])
        return book

    def saved_texts(self) -> list[Book]:
        return library.saved(self.catalog)

    def search_texts(self, query: str, sources_: list[str] | None = None, limit: int = 20, offset: int = 0) -> dict:
        limit = _clamp(limit, 20, MAX_LIMIT)
        words = [word.casefold() for word in queries.parse(query).words]
        found: dict[str, dict] = {}
        saved = [
            book for book in self.saved_texts()
            if all(word in f"{book.title} {book.authors} {book.subjects} {book.key}".casefold() for word in words)
        ]
        self._remember(saved)
        found["saved"] = _page([book_summary(book, True) for book in saved], limit, offset)
        wanted = [name.strip().lower() for name in (sources_ or []) if name.strip()]
        if not wanted or "library" in wanted:
            try:
                items = ReadOnlyIndex(paths.data_dir() / "library.db").search(query, limit=MAX_LIMIT * 2) if query.strip() else []
                books = [item.book() for item in items]
                self._remember(books)
                found["library"] = _page([book_summary(book, self.is_saved(book)) | {"path": item.path} for book, item in zip(books, items)], limit, offset)
            except (DeskError, sqlite3.Error) as exc:
                found["library"] = {"error": str(exc)}
        for name in wanted:
            if name in ("library", "saved"):
                continue
            try:
                books = self._search_source(name, query)
            except DeskError as exc:
                found[name] = {"error": str(exc)}
                continue
            except Exception as exc:  # noqa: BLE001 - a source being down is news, not a crash
                found[name] = {"error": f"{type(exc).__name__}: {exc}"}
                continue
            self._remember(books)
            found[name] = _page([book_summary(book, self.is_saved(book)) for book in books], limit, offset)
        return {"query": query, "results": found}

    def _search_source(self, name: str, query: str) -> list[Book]:
        from lectern import mail, sources

        if name == sources.GUTENBERG:  # the catalogue is on this computer
            return self.catalog.search(query, limit=MAX_LIMIT * 2)
        if name not in sources.SEARCHABLE:
            raise DeskError(f"unknown source {name!r}; known: {', '.join(['saved', *sources.SEARCHABLE])}")
        if name == sources.MAIL:
            return mail.search(mail.Accounts(self.conn).list(), query)
        if name == sources.FEEDS:
            from lectern import feeds

            return sources.search(name, query, self.meta("wiki_language", "en"), subscriptions=feeds.Feeds(self.conn).list())
        return sources.search(name, query, self.meta("wiki_language", "en"))

    def read_text(self, text_id: int, start: int = 1, count: int = 20, fetch: bool = False) -> dict:
        book = self.book(text_id)
        paras = self.paragraphs(book, fetch)
        return {**book_summary(book, True), **_stretch(paras, start, count)}

    def open_location(self, location: str) -> dict:
        from lectern import sources

        book = sources.open_location(location.strip(), paths.book_path)
        if book.source == sources.GUTENBERG:
            book = self.catalog.get(book.id) or book
        self.save(book)
        return {**book_summary(book, True), "paragraphs_total": len(self.paragraphs(book))}

    def grep_texts(self, needle: str, limit: int = 50, offset: int = 0) -> dict:
        limit = _clamp(limit, 50, MAX_LIMIT)
        offset = max(0, int(offset or 0))
        hits = list(islice(library.grep(self.saved_texts(), needle), offset + limit + 1))
        items = [{"id": hit.book.id, "title": hit.book.short_title, "paragraph": hit.paragraph + 1, "line": hit.line} for hit in hits]
        page = _page(items, limit, offset)
        if len(hits) > offset + limit:
            page["total"] = None  # more than counted
            page["next_offset"] = offset + limit
        return {"query": needle, **page}

    # -- highlights and notes ---------------------------------------------------

    def list_highlights(self, text_id: int | None = None, query: str = "", limit: int = 50, offset: int = 0) -> dict:
        limit = _clamp(limit, 50, MAX_LIMIT)
        if text_id is not None:
            book = self.book(text_id)
            hits = [library.NoteHit(book, item) for item in self.annotations.list(book.id)]
        else:
            hits = library.all_notes(self.annotations, self.catalog)
        needle = query.casefold().strip()
        items = [
            {
                "id": hit.item.id, "text_id": hit.book.id, "title": hit.book.short_title, "paragraph": hit.item.paragraph + 1,
                "colour": hit.item.colour if hit.item.quote else "", "quote": hit.item.quote, "note": hit.item.note,
                "created": hit.item.created_at,
            }
            for hit in hits
            if not needle or needle in f"{hit.item.quote} {hit.item.note} {hit.book.title}".casefold()
        ]
        return _page(items, limit, offset)

    def note_of_text(self, book: Book) -> Path | None:
        """The text's own note file, found without changing anything."""
        row = self.conn.execute("SELECT path FROM note_files WHERE book_id = ?", (book.id,)).fetchone()
        if row and Path(row["path"]).is_file():
            return Path(row["path"])
        candidate = self.text_notes_dir() / f"{file_name(book.short_title)}.md"
        if candidate.is_file() and file_id(candidate) == book.id:
            return candidate
        return None

    def list_notes(self, kind: str = "all", query: str = "", limit: int = 50, offset: int = 0) -> dict:
        limit = _clamp(limit, 50, MAX_LIMIT)
        kind = (kind or "all").lower()
        needle = query.casefold().strip()
        items: list[dict] = []
        if kind in ("all", "texts"):
            for row in self.conn.execute("SELECT book_id, path FROM note_files").fetchall():
                path = Path(row["path"])
                if not path.is_file():
                    continue
                book = self.catalog.find(row["book_id"])
                items.append({
                    "kind": "text", "path": self._shown(path), "text_id": row["book_id"],
                    "title": book.short_title if book else path.stem, "modified": _mtime(path),
                })
        folder = self.notebook_dir()
        if kind in ("all", "notebook") and folder.is_dir():
            for path in notebook.listing(folder):
                hole = notebook.hole_of(folder, path)
                items.append({
                    "kind": "rabbit hole index" if hole and path == notebook.index(hole) else "notebook",
                    "path": self._shown(path), "title": path.stem, "rabbit_hole": hole.name if hole else "",
                    "modified": _mtime(path),
                })
        if kind == "holes":
            if folder.is_dir():
                for hole in notebook.holes(folder):
                    items.append({
                        "kind": "rabbit hole", "name": hole.name, "index": self._shown(notebook.index(hole)),
                        "notes": [note.stem for note in notebook.notes_in(hole)][:50], "modified": _mtime(hole),
                    })
        if kind == "vault":
            vault = self.need_vault()
            found = sorted(vaults.notes(vault), key=_mtime, reverse=True)
            items = [{"kind": "vault", "path": self._shown(path), "title": path.stem, "modified": _mtime(path)} for path in found]
        if kind not in ("all", "texts", "notebook", "holes", "vault"):
            raise DeskError("kind is one of all, texts, notebook, holes, vault")
        if needle:
            items = [item for item in items if needle in json.dumps(item, ensure_ascii=False).casefold()]
        items.sort(key=lambda item: item.get("modified", ""), reverse=True)
        return _page(items, limit, offset)

    def resolve_note(self, note: str) -> Path:
        """A note by path (in the vault, notebook or notes folder) or by title."""
        note = note.strip()
        if not note:
            raise DeskError("which note? give a path or a title")
        roots = self.roots()
        if not roots:
            raise DeskError("there are no notes yet")
        given = Path(note).expanduser()
        names = [given] if given.suffix == ".md" else [given, given.with_name(given.name + ".md")]
        for candidate in names:
            for place in ([candidate] if candidate.is_absolute() else [root / candidate for root in roots]):
                place = place.resolve()
                if place.is_file() and any(place.is_relative_to(root) for root in roots):
                    return place
        if given.is_absolute():
            raise DeskError(f"{note} is not a note of the vault, the notebook or the notes folder")
        vault = self.vault
        if vault is not None:
            found = vaults.resolve(vault, note.removesuffix(".md"))
            if found is not None and found.resolve().is_relative_to(vault.resolve()):
                return found
        wanted = Path(note).stem.casefold()
        for root in roots:
            for path in root.rglob("*.md"):
                if path.stem.casefold() == wanted and not any(part.startswith(".") for part in path.relative_to(root).parts):
                    return path
        raise DeskError(f"no note called {note!r}; list_notes or vault_search finds them")

    def read_note(self, note: str = "", text_id: int | None = None, start_line: int = 1, max_lines: int = 400) -> dict:
        if text_id is not None:
            book = self.book(text_id)
            path = self.note_of_text(book)
            if path is None:
                raise DeskError(f"“{book.short_title}” has no note file yet")
        else:
            path = self.resolve_note(note)
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
        return {"path": self._shown(path), "title": path.stem, **_lines(lines, start_line, max_lines)}

    # -- the vault ------------------------------------------------------------

    def vault_search(self, query: str, limit: int = 50) -> dict:
        vault = self.need_vault()
        limit = _clamp(limit, 50, MAX_LIMIT)
        found = vaults.notes(vault)
        words = [word.casefold() for word in query.split()]
        titles = [path for path in found if words and all(word in path.relative_to(vault).as_posix().casefold() for word in words)]
        titles.sort(key=_mtime, reverse=True)
        lines = vaults.grep(found, query, limit=limit, root=vault)
        return {
            "query": query,
            "notes": [{"path": self._shown(path), "title": path.stem} for path in titles[:limit]],
            "lines": [{"path": self._shown(path), "line": number, "text": row[:300]} for path, number, row in lines],
            "lines_truncated": len(lines) >= limit,
        }

    def backlinks(self, note: str, limit: int = 100) -> dict:
        vault = self.need_vault()
        target = self.resolve_note(note)
        links = vaults.backlinks(vault, target, vaults.scan(vault))
        items = [
            {"path": self._shown(found.path), "line": link.line, "link": link.target + link.anchor, "label": link.label}
            for found, link in links
        ]
        return {"note": self._shown(target), **_page(items, _clamp(limit, 100, MAX_LIMIT), 0)}

    def tags(self, tag: str = "", limit: int = 100) -> dict:
        vault = self.need_vault()
        limit = _clamp(limit, 100, MAX_LIMIT)
        found = vaults.tags(vaults.scan(vault))
        if tag:
            name = tag.lstrip("#")
            notes_ = found.get(name) or next((value for key, value in found.items() if key.lower() == name.lower()), [])
            return {"tag": name, **_page([self._shown(path) for path in sorted(notes_, key=_mtime, reverse=True)], limit, 0)}
        items = sorted(({"tag": name, "notes": len(value)} for name, value in found.items()), key=lambda item: -item["notes"])
        return _page(items, limit, 0)

    # -- the calendar -----------------------------------------------------------

    def calendar(self, start: str | None = None, end: str | None = None, per_day: int = 50) -> dict:
        first = _day(start)
        last = _day(end, first)
        if last < first:
            first, last = last, first
        if (last - first).days >= MAX_DAYS:
            raise DeskError(f"at most {MAX_DAYS} days at a time")
        per_day = _clamp(per_day, 50, MAX_LIMIT)
        folder = self.notebook_dir()
        days = diary.activity(self.conn, folder if folder.is_dir() else None)
        vault = self.vault
        dailies: dict[date, Path] = {}
        if vault is not None:
            dailies = {day: path for day in _days(first, last) if (path := diary.daily_path(vault, day)).is_file()}
            days = diary.merge(days, diary.vault_entries(vault, set(dailies.values()), [folder]))
        out = []
        for day in _days(first, last):
            entries = days.get(day, [])
            out.append({
                "day": day.isoformat(),
                "daily_note": self._shown(dailies[day]) if day in dailies else None,
                "entries": [self._entry(entry) for entry in entries[:per_day]],
                "more": max(0, len(entries) - per_day),
            })
        return {"start": first.isoformat(), "end": last.isoformat(), "days": out}

    def _entry(self, entry: diary.Entry) -> dict:
        found = {"kind": entry.kind, "label": entry.label, "time": entry.when.isoformat(timespec="minutes")}
        value = entry.value
        if entry.kind == "read":
            found["text_id"] = value
        elif entry.kind == "highlight":
            found["text_id"], found["paragraph"] = value[0], value[1] + 1
        elif isinstance(value, Path):
            found["path"] = self._shown(value)
        elif isinstance(value, tuple) and value and isinstance(value[0], Path):
            found["path"] = self._shown(value[0])
            if value[1]:
                found["line"] = value[1]
        return found

    def tasks(self, start: str | None = None, end: str | None = None, include_undated: bool = False, include_done: bool = False, limit: int = 100) -> dict:
        vault = self.need_vault()
        limit = _clamp(limit, 100, MAX_LIMIT)
        first = _day(start) if start else None
        last = _day(end) if end else None
        found = []
        for task in vaults.tasks(vaults.scan(vault), done=include_done):
            when = task.due or task.scheduled
            if when is None:
                if not include_undated:
                    continue
            elif (first and when < first) or (last and when > last):
                continue
            found.append({
                "text": task.text, "due": task.due.isoformat() if task.due else None,
                "scheduled": task.scheduled.isoformat() if task.scheduled else None, "done": task.done,
                "kind": task.kind, "recurring": task.recurring, "path": self._shown(task.path), "line": task.line,
            })
        found.sort(key=lambda item: (item["due"] or item["scheduled"] or "9999", item["path"], item["line"]))
        return _page(found, limit, 0)

    def daily_note(self, day: str | None = None, start_line: int = 1, max_lines: int = 400) -> dict:
        vault = self.need_vault()
        when = _day(day)
        path = diary.daily_path(vault, when)
        if not path.is_file():
            return {"day": when.isoformat(), "path": self._shown(path), "exists": False}
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
        return {"day": when.isoformat(), "path": self._shown(path), "exists": True, **_lines(lines, start_line, max_lines)}

    # -- citations ---------------------------------------------------------------

    def _bibliography(self) -> str:
        bib = self.notebook_dir() / notebook.BIB
        return bib.read_text(encoding="utf-8") if bib.is_file() else ""

    def cite_key(self, text_id: int) -> dict:
        book = self.book(text_id)
        content = self._bibliography()
        for match in notebook._ENTRY.finditer(content):
            if int(match.group(1)) == book.id:
                return {"id": book.id, "key": match.group(2), "in_bibliography": True}
        reference = citation.from_book(book)
        key = citation.bibtex_key(reference, set(notebook._KEY.findall(content)))
        return {"id": book.id, "key": key, "in_bibliography": False}

    def bibtex(self, text_ids: list[int]) -> dict:
        if not text_ids:
            raise DeskError("give the ids of the texts")
        content = self._bibliography()
        taken = set(notebook._KEY.findall(content))
        known = {int(match.group(1)): match.group(2) for match in notebook._ENTRY.finditer(content)}
        entries, problems = [], []
        for text_id in text_ids[:MAX_LIMIT]:
            try:
                book = self.book(text_id)
                reference = citation.from_book(book, date.today().isoformat())
            except (DeskError, NotImplementedError, ValueError) as exc:
                problems.append(f"{text_id}: {exc}")
                continue
            key = known.get(book.id) or citation.bibtex_key(reference, taken)
            taken.add(key)
            entries.append(citation.bibtex(reference, key).strip())
        return {"bibtex": "\n\n".join(entries) + ("\n" if entries else ""), "problems": problems}

    # -- docs -----------------------------------------------------------------------

    def docs_search(self, query: str, lang: str = "", limit: int = 20, offset: int = 0) -> dict:
        from lectern import docs, net

        limit = _clamp(limit, 20, MAX_LIMIT)
        wanted = f"{query} lang:{lang}" if lang else query
        with net.client() as http:
            books = docs.search(http, wanted)
        self._remember(books)
        items = [{"key": book.key, "id": book.id, "title": book.short_title, "manual": book.subjects, "url": _url(book)} for book in books]
        return {"query": wanted, **_page(items, limit, offset)}

    def docs_read(self, key: str, start: int = 1, count: int = 40) -> dict:
        from lectern import docs, net

        book = docs.book_for(key)
        path = paths.book_path(book.id)
        if path.exists():
            content = gutenberg.read_book(path)
        else:
            with net.client() as http:
                content = docs.fetch_text(http, key)
        paras = text.paragraphs(content)
        return {"key": key, "title": book.short_title, "url": _url(book), **_stretch(paras, start, count)}

    # -- mail (read-only) ------------------------------------------------------------

    def mail_search(self, query: str = "", folder: str = "", limit: int = 20, offset: int = 0) -> dict:
        from lectern import mail

        limit = _clamp(limit, 20, MAX_LIMIT)
        accounts = mail.Accounts(self.conn).list()
        if not accounts:
            raise DeskError("no mail accounts are set up in lectern (M in the app adds one)")
        if folder:
            accounts = [replace(account, folders=(folder,)) for account in accounts]
        problems: list[str] = []
        books = mail.search(accounts, query, warn=problems.append)
        items = [
            {"key": book.key, "subject": book.title, "from": book.authors, "date": book.issued, "folder": book.subjects, "account": book.bookshelves}
            for book in books
        ]
        return {"query": query, **_page(items, limit, offset), "problems": problems}

    def mail_read(self, key: str, start: int = 1, count: int = 60) -> dict:
        from lectern import mail

        if not key.startswith("imap://"):
            raise DeskError("give the key of a message from mail_search (imap://…)")
        paras = text.paragraphs(mail.fetch_text(key))
        return {"key": key, **_stretch(paras, start, count)}

    # -- writing (only with writes=True) -----------------------------------------------

    def _may_write(self) -> None:
        if not self.writes:
            raise DeskError("writing is off: start the server with `lectern mcp --allow-writes`")

    def add_to_notebook(self, note: str, markdown: str, rabbit_hole: str = "") -> dict:
        self._may_write()
        if not markdown.strip():
            raise DeskError("nothing to add")
        folder = self.notebook_dir()
        folder.mkdir(parents=True, exist_ok=True)
        vault = self.vault
        hole = notebook.create_hole(folder, rabbit_hole, vault) if rabbit_hole.strip() else None
        path = self._notebook_note(folder, note, hole)
        created = path is None
        if path is None:
            path = notebook.create(folder, note.strip().removesuffix(".md"), hole, vault)
        notebook.append(path, ["", *markdown.rstrip().split("\n")])
        return {"path": self._shown(path), "created": created, "rabbit_hole": hole.name if hole else ""}

    def _notebook_note(self, folder: Path, note: str, hole: Path | None) -> Path | None:
        """An existing note of the notebook, by path or title."""
        note = note.strip()
        if not note:
            raise DeskError("which note? give a title or a path in the notebook")
        given = Path(note if note.endswith(".md") else f"{note}.md")
        for base in ([hole] if hole else []) + [folder]:
            place = (base / given).resolve()
            if place.is_file() and place.is_relative_to(folder.resolve()):
                return place
        wanted = given.stem.casefold()
        for path in notebook.listing(hole or folder):
            if path.stem.casefold() == wanted:
                return path
        if given.parent != Path(".") or given.is_absolute():
            raise DeskError(f"{note} is not a note of the notebook")
        return None

    def quick_note(self, words: str, inbox: bool = False) -> dict:
        self._may_write()
        vault = self.need_vault()
        if not words.strip():
            raise DeskError("nothing to note")
        target = vault / self.meta("inbox_note", diary.INBOX) if inbox else None
        if target is not None and not target.resolve().is_relative_to(vault.resolve()):
            raise DeskError("the inbox note is outside the vault")
        path = diary.capture(vault, words, datetime.now(), "", target)
        return {"path": self._shown(path)}

    def draft_email(self, subject: str, body: str, to: str = "") -> dict:
        """A new message for the user to check and send: never sent from here."""
        from lectern import mail

        self._may_write()
        via = self.meta("mail_composer", "auto")
        used = mail.compose(subject, body, to, via if via in mail.COMPOSERS else "auto")
        return {"opened_in": used, "sent": False, "note": "A draft was opened for the user; only the user can send it."}

    # -- the app's context -----------------------------------------------------------------

    def current_context(self) -> dict:
        if self.context_file is None or not self.context_file.is_file():
            return {"reading": None, "note": "lectern did not say what is being read (the server was not started from the app)"}
        try:
            return json.loads(self.context_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DeskError(f"could not read the context: {exc}") from exc


def _mtime(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="minutes")
    except OSError:
        return ""


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


def _stretch(paras: list[str], start: int, count: int) -> dict:
    """Paragraphs ``start``… (numbered from 1, as ¶ in the notes), within the limits."""
    count = _clamp(count, 20, MAX_PARAGRAPHS)
    start = max(1, int(start or 1))
    chosen, size = [], 0
    for number in range(start, min(len(paras), start + count - 1) + 1):
        body = paras[number - 1]
        if chosen and size + len(body) > MAX_CHARS:
            break
        if len(body) > MAX_CHARS:
            body = body[:MAX_CHARS] + "…"
        chosen.append({"n": number, "text": body})
        size += len(body)
    following = chosen[-1]["n"] + 1 if chosen else None
    return {
        "paragraphs_total": len(paras), "start": start, "paragraphs": chosen,
        "next_start": following if following and following <= len(paras) else None,
    }


def _lines(lines: list[str], start: int, count: int) -> dict:
    count = _clamp(count, 400, MAX_LINES)
    start = max(1, int(start or 1))
    chosen = lines[start - 1 : start - 1 + count]
    content = "\n".join(chosen)
    if len(content) > MAX_CHARS:
        content = content[:MAX_CHARS] + "…"
        count = content.count("\n") + 1
        chosen = chosen[:count]
    following = start + len(chosen)
    return {
        "lines_total": len(lines), "start_line": start, "content": content,
        "next_line": following if following <= len(lines) else None,
    }


