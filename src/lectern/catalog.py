"""Catalogue of Gutenberg books, indexed in sqlite with FTS5."""

from __future__ import annotations

import csv
import difflib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote
from typing import Iterator

from lectern import query as queries
from lectern.query import Query, Term

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    language TEXT NOT NULL,
    authors TEXT NOT NULL,
    subjects TEXT NOT NULL,
    bookshelves TEXT NOT NULL,
    issued TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
    title, authors, subjects, bookshelves,
    content='books', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS shelf (
    book_id INTEGER PRIMARY KEY,
    added_at TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL,
    paragraph INTEGER NOT NULL,
    start INTEGER NOT NULL,
    end_paragraph INTEGER NOT NULL,
    end INTEGER NOT NULL,
    quote TEXT NOT NULL,
    colour TEXT NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS annotations_by_book ON annotations (book_id);
CREATE TABLE IF NOT EXISTS history (
    book_id INTEGER PRIMARY KEY, opened_at TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS note_files (book_id INTEGER PRIMARY KEY, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS feeds (url TEXT PRIMARY KEY, title TEXT NOT NULL);
-- Shelved texts from sources other than Gutenberg; their ids are negative.
CREATE TABLE IF NOT EXISTS remote_books (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    language TEXT NOT NULL,
    authors TEXT NOT NULL,
    subjects TEXT NOT NULL,
    bookshelves TEXT NOT NULL,
    issued TEXT NOT NULL,
    source TEXT NOT NULL,
    key TEXT NOT NULL
);
"""


_URLS = {
    "arxiv": "https://arxiv.org/abs/",
    "epmc": "https://europepmc.org/article/PMC/",
    "hn": "https://news.ycombinator.com/item?id=",
}


@dataclass(frozen=True)
class Book:
    id: int
    title: str
    authors: str
    language: str
    subjects: str
    bookshelves: str
    issued: str
    source: str = "gutenberg"
    key: str = ""  # identifies the text within a source other than Gutenberg
    summary: str = field(default="", compare=False)  # for the preview

    @property
    def short_title(self) -> str:
        return self.title.split("\n", 1)[0]

    @property
    def url(self) -> str:
        if self.bookshelves.startswith("img:"):  # an image of the Images tab: its page
            from lectern import images

            found = images.result_of(self)
            return (found.page_url or found.image_url) if found else ""
        if self.source == "gutenberg":
            return f"https://www.gutenberg.org/ebooks/{self.id}"
        if self.source == "archive":
            return f"https://archive.org/details/{quote(self.key)}"
        if self.source in _URLS:
            return _URLS[self.source] + quote(self.key)
        if self.source == "openalex":
            return f"https://doi.org/{quote(self.key)}" if self.key.startswith("10.") else f"https://openalex.org/{quote(self.key)}"
        if self.source == "github":
            from lectern import github

            return github.web_url(self.key)
        if self.source == "hf":
            from lectern import huggingface

            return huggingface.web_url(self.key)
        if self.source == "docs":
            from lectern import docs

            return docs.web_url(self.key)
        if self.source == "library":
            from lectern import holdings

            return holdings.web_url(self.key)
        if self.source in ("reddit", "bsky", "mastodon", "lobsters", "lemmy", "devto", "x"):
            from lectern import newsdesk

            return newsdesk.web_url(self.source, self.key)
        if self.source in ("web", "mail"):  # mail: an IMAP URL (RFC 5092)
            return self.key
        from lectern import mediasources

        if mediasources.handles(self.source):  # music or video: the page it is described on
            return mediasources.web_url(self.key)
        language, _, title = self.key.partition(":")
        return f"https://{language}.{self.source}.org/wiki/{quote(title.replace(' ', '_'))}"

    def label(self) -> str:
        who = f" — {self.authors}" if self.authors else ""
        return f"{self.short_title}{who}"


def _row_to_book(row: sqlite3.Row) -> Book:
    return Book(
        id=row["id"],
        title=row["title"],
        authors=row["authors"],
        language=row["language"],
        subjects=row["subjects"],
        bookshelves=row["bookshelves"],
        issued=row["issued"],
        source=row["source"] if "source" in row.keys() else "gutenberg",
        key=row["key"] if "key" in row.keys() else "",
        summary=row["summary"] if "summary" in row.keys() else "",
    )


_FTS_COLUMNS = {"title": "title", "author": "authors", "subject": "subjects bookshelves"}


def _fold(word: str) -> str:
    """Lower case without diacritics, as in the full-text index."""
    decomposed = unicodedata.normalize("NFKD", word.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _fts(term: Term) -> str:
    """A term in FTS5 syntax. Words hold only word characters."""
    if term.phrase:
        expression = f'"{term.text}"'
    else:
        expression = " AND ".join(f'"{word}"' + ("" if term.exact else "*") for word in term.words)
    columns = f"{{{_FTS_COLUMNS[term.field]}}} : " if term.field else ""
    return f"({columns}({expression}))"


def _filters(query: Query) -> tuple[list[str], list]:
    where: list[str] = []
    values: list = []
    if query.after:
        where.append("b.issued >= ?")
        values.append(query.after.isoformat())
    if query.before:
        where.append("b.issued <= ?")
        values.append(query.before.isoformat())
    if query.language:
        where.append("'; ' || b.language || ';' LIKE ?")
        values.append(f"%; {query.language};%")
    if query.era:
        where.append("alive(b.authors, ?, ?)")
        values += query.era
    for term in query.negative:
        where.append("b.id NOT IN (SELECT rowid FROM books_fts WHERE books_fts MATCH ?)")
        values.append(_fts(term))
    return where, values


_COLUMNS = "id, title, language, authors, subjects, bookshelves, issued"
_BOOK_COLUMNS = ", ".join(f"b.{column}" for column in _COLUMNS.split(", "))


def connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(remote_books)")}
    if "summary" not in columns:
        conn.execute("ALTER TABLE remote_books ADD COLUMN summary TEXT NOT NULL DEFAULT ''")
    conn.create_function("alive", 3, queries.alive, deterministic=True)
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.vocabulary USING fts5vocab('main', 'books_fts', 'row')")
    return conn


class Catalog:
    BROWSE_LIMIT = 5000

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # -- import -------------------------------------------------------------

    def import_csv(self, path: Path | str) -> int:
        """Replace the catalogue with the rows of a pg_catalog.csv file."""
        rows = list(_read_csv(path))
        if not rows:
            raise ValueError("the catalogue file contains no books")
        with self.conn:
            self.conn.execute("DELETE FROM books")
            self.conn.executemany(
                f"INSERT INTO books ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)", rows
            )
            self.conn.execute("INSERT INTO books_fts(books_fts) VALUES ('rebuild')")
            self.conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('catalog_updated_at', ?)",
                (datetime.now(UTC).isoformat(timespec="seconds"),),
            )
        return len(rows)

    def updated_at(self) -> datetime | None:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'catalog_updated_at'"
        ).fetchone()
        return datetime.fromisoformat(row["value"]) if row else None

    def get_meta(self, key: str, default: str) -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def save_remote(self, book: Book) -> None:
        """Remember a text from another source so that it can be shelved."""
        with self.conn:
            self.conn.execute(
                f"INSERT INTO remote_books ({_COLUMNS}, source, key, summary) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET title = excluded.title,"
                " summary = CASE excluded.summary WHEN '' THEN summary ELSE excluded.summary END",
                (
                    book.id, book.title, book.language, book.authors, book.subjects,
                    book.bookshelves, book.issued, book.source, book.key, book.summary,
                ),
            )

    def is_empty(self) -> bool:
        return self.conn.execute("SELECT 1 FROM books LIMIT 1").fetchone() is None

    def count(self) -> int:
        return self.conn.execute("SELECT count(*) FROM books").fetchone()[0]

    # -- queries ------------------------------------------------------------

    def get(self, book_id: int) -> Book | None:
        row = self.conn.execute(
            f"SELECT {_COLUMNS} FROM books WHERE id = ?", (book_id,)
        ).fetchone()
        return _row_to_book(row) if row else None

    def find(self, book_id: int) -> Book | None:
        """A book of any source that was opened or shelved."""
        if book_id >= 0:
            return self.get(book_id)
        row = self.conn.execute(
            f"SELECT {_COLUMNS}, source, key, summary FROM remote_books WHERE id = ?", (book_id,)
        ).fetchone()
        return _row_to_book(row) if row else None

    def suggest(self, query: str | Query) -> str | None:
        """The query with misspelt words replaced by the closest known ones."""
        parsed = queries.parse(query)
        raw = parsed.raw
        changed = False
        for word in dict.fromkeys(parsed.words):
            key = _fold(word)
            known = self.conn.execute(
                "SELECT 1 FROM vocabulary WHERE term >= ? AND term < ? LIMIT 1", (key, key + "\U0010ffff")
            ).fetchone()
            if known or len(key) < 4:
                continue
            rows = self.conn.execute(
                "SELECT term, doc FROM vocabulary WHERE term >= ? AND term < ? AND length(term) BETWEEN ? AND ?",
                (key[0], key[0] + "\U0010ffff", len(key) - 2, len(key) + 2),
            ).fetchall()
            counts = {row["term"]: row["doc"] for row in rows}
            close = difflib.get_close_matches(key, counts, n=5, cutoff=0.75)
            if close:
                best = max(close, key=lambda t: (difflib.SequenceMatcher(None, key, t).ratio(), counts[t]))
                raw = re.sub(rf"\b{re.escape(word)}\b", best, raw)
                changed = True
        return raw if changed else None

    def search(self, query: str | Query, limit: int = 200) -> list[Book]:
        parsed = queries.parse(query)
        if parsed.empty:
            return self.recent(limit)
        where, values = _filters(parsed)
        order = {"new": "b.issued DESC, b.id DESC", "old": "b.issued, b.id", "title": "b.title COLLATE NOCASE"}.get(parsed.sort)
        match = " AND ".join(_fts(term) for term in parsed.positive)
        if not match:
            rows = self.conn.execute(
                f"SELECT {_BOOK_COLUMNS} FROM books b WHERE {' AND '.join(where) or '1'}"
                f" ORDER BY {order or 'b.issued DESC, b.id DESC'} LIMIT ?",
                (*values, limit),
            ).fetchall()
            return [_row_to_book(row) for row in rows]
        # Rank inside the FTS query itself: a correlated bm25() subquery
        # would run one full-text match per row and freeze on short prefixes.
        rows = self.conn.execute(
            f"""
            SELECT {_BOOK_COLUMNS}
            FROM books_fts JOIN books b ON b.id = books_fts.rowid
            WHERE {' AND '.join(['books_fts MATCH ?', *where])}
            ORDER BY {order or 'bm25(books_fts, 10.0, 5.0, 1.0, 1.0)'}
            LIMIT ?
            """,
            (match, *values, limit),
        ).fetchall()
        return [_row_to_book(row) for row in rows]

    def recent(self, limit: int = 200) -> list[Book]:
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM books ORDER BY issued DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_row_to_book(row) for row in rows]

    def bookshelves(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for (shelves,) in self.conn.execute(
            "SELECT bookshelves FROM books WHERE bookshelves != ''"
        ):
            for name in shelves.split(";"):
                name = name.strip()
                if name:
                    counts[name] = counts.get(name, 0) + 1
        return sorted(counts.items(), key=lambda item: item[0].lower())

    def languages(self) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            "SELECT language, count(*) AS n FROM books GROUP BY language ORDER BY n DESC"
        ).fetchall()
        return [(row["language"], row["n"]) for row in rows]

    def by_bookshelf(self, name: str, limit: int = BROWSE_LIMIT) -> list[Book]:
        rows = self.conn.execute(
            f"""
            SELECT {_COLUMNS} FROM books
            WHERE ';' || replace(bookshelves, '; ', ';') || ';' LIKE ?
            ORDER BY title LIMIT ?
            """,
            (f"%;{name};%", limit),
        ).fetchall()
        return [_row_to_book(row) for row in rows]

    def by_language(self, code: str, limit: int = BROWSE_LIMIT) -> list[Book]:
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM books WHERE language = ? ORDER BY title LIMIT ?",
            (code, limit),
        ).fetchall()
        return [_row_to_book(row) for row in rows]


def _read_csv(path: Path | str) -> Iterator[tuple]:
    with open(path, encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                if row.get("Type") != "Text":
                    continue
                yield (
                    int(row["Text#"]),
                    row["Title"].strip(),
                    row["Language"].strip(),
                    row["Authors"].strip(),
                    row["Subjects"].strip(),
                    row["Bookshelves"].strip(),
                    row["Issued"].strip(),
                )
            except (KeyError, ValueError, TypeError):
                continue
