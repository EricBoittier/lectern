"""Everything on this computer: opened texts, their contents and notes."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable, Iterator

from lectern import gutenberg, paths, query, text
from lectern.annotations import Annotation, Annotations
from lectern.catalog import Book, Catalog

MAX_HITS = 500


@dataclass(frozen=True)
class Hit:
    book: Book
    paragraph: int
    line: str


@dataclass(frozen=True)
class NoteHit:
    book: Book
    item: Annotation


class History:
    def __init__(self, conn: sqlite3.Connection, catalog: Catalog) -> None:
        self.conn = conn
        self.catalog = catalog

    def opened(self, book: Book) -> None:
        if book.source != "gutenberg":
            self.catalog.save_remote(book)
        with self.conn:
            self.conn.execute(
                "INSERT INTO history (book_id, opened_at) VALUES (?, ?)"
                " ON CONFLICT (book_id) DO UPDATE SET opened_at = excluded.opened_at",
                (book.id, datetime.now(UTC).isoformat()),
            )

    def set_position(self, book_id: int, position: int) -> None:
        with self.conn:
            self.conn.execute("UPDATE history SET position = ? WHERE book_id = ?", (position, book_id))

    def get_position(self, book_id: int) -> int:
        row = self.conn.execute("SELECT position FROM history WHERE book_id = ?", (book_id,)).fetchone()
        return row["position"] if row else 0

    def recent(self, limit: int = 200) -> list[Book]:
        rows = self.conn.execute("SELECT book_id FROM history ORDER BY opened_at DESC LIMIT ?", (limit,)).fetchall()
        books = (self.catalog.find(row["book_id"]) for row in rows)
        return [book for book in books if book]


def saved(catalog: Catalog) -> list[Book]:
    """The texts whose files are on this computer, by title."""
    books = []
    for path in paths.books_dir().glob("*.txt"):
        stem = path.stem
        digits = stem.removeprefix("remote-")
        if digits.isdecimal():
            book = catalog.find(-int(digits) if stem.startswith("remote-") else int(digits))
            if book:
                books.append(book)
    return sorted(books, key=lambda book: book.title.lower())


def grep(books: list[Book], needle: str, tick: Callable[[], None] = lambda: None) -> Iterator[Hit]:
    """Paragraphs of saved texts that contain every word of ``needle``.

    A quoted needle must occur as it stands. Case counts only if the needle
    has capitals.
    """
    phrase = len(needle) > 2 and needle[0] == needle[-1] == '"'
    parts = [needle[1:-1]] if phrase else needle.split()
    if not parts:
        return
    sensitive = query.smartcase(needle)
    if not sensitive:
        parts = [part.lower() for part in parts]
    # formulas are written differently in the file, so only plain words can rule it out
    words = [word for part in parts for word in part.split() if word.isascii() and word.isalnum()]
    count = 0
    for book in books:
        tick()
        try:
            raw = gutenberg.read_book(paths.book_path(book.id))
        except OSError:
            continue
        hay = raw if sensitive else raw.lower()
        if not all(word in hay for word in words):
            continue
        for index, para in enumerate(text.paragraphs(text.strip_boilerplate(raw))):
            hay = para if sensitive else para.lower()
            if all(part in hay for part in parts):
                at = hay.find(parts[0])
                start = max(0, at - 40)
                yield Hit(book, index, ("…" if start else "") + " ".join(para[start : start + 200].split()))
                count += 1
                if count >= MAX_HITS:
                    return


def all_notes(annotations: Annotations, catalog: Catalog) -> list[NoteHit]:
    """Every highlight and note, newest first."""
    hits = []
    for row in annotations.conn.execute("SELECT DISTINCT book_id FROM annotations").fetchall():
        book = catalog.find(row["book_id"])
        if book:
            hits += [NoteHit(book, item) for item in annotations.list(book.id)]
    return sorted(hits, key=lambda hit: (hit.item.created_at, hit.item.id), reverse=True)
