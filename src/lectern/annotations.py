"""Highlights and notes, anchored to the paragraphs of a text."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime

COLOURS = ("yellow", "green", "blue", "pink")

Position = tuple[int, int]  # paragraph index, character offset

_FIELDS = "id, book_id, paragraph, start, end_paragraph, end, quote, colour, note, created_at"


@dataclass(frozen=True)
class Annotation:
    id: int
    book_id: int
    paragraph: int
    start: int
    end_paragraph: int
    end: int
    quote: str  # empty for a note about a whole paragraph
    colour: str
    note: str
    created_at: str


def span_text(paras: list[str], start: Position, end: Position) -> str:
    """The text between two positions; paragraphs separated by a blank line."""
    (first, a), (last, b) = start, end
    if not 0 <= first <= last < len(paras):
        return ""
    if first == last:
        return paras[first][a:b]
    return "\n\n".join([paras[first][a:], *paras[first + 1 : last], paras[last][:b]])


def reanchor(paras: list[str], item: Annotation) -> Annotation | None:
    """Find an annotation's place in a text that may have changed.

    Returns None if the quoted passage is gone.
    """
    if not item.quote:
        return replace(item, paragraph=min(item.paragraph, max(len(paras) - 1, 0)), end_paragraph=min(item.paragraph, max(len(paras) - 1, 0)))
    if span_text(paras, (item.paragraph, item.start), (item.end_paragraph, item.end)) == item.quote:
        return item
    pieces = item.quote.split("\n\n")
    candidates = []
    for index, para in enumerate(paras[: len(paras) - len(pieces) + 1]):
        offset = para.find(pieces[0])
        while offset >= 0:
            end = (index + len(pieces) - 1, offset + len(pieces[0]) if len(pieces) == 1 else len(pieces[-1]))
            if span_text(paras, (index, offset), end) == item.quote:
                candidates.append((abs(index - item.paragraph), abs(offset - item.start), index, offset, end))
            offset = para.find(pieces[0], offset + 1)
    if not candidates:
        return None
    _, _, index, offset, end = min(candidates)
    return replace(item, paragraph=index, start=offset, end_paragraph=end[0], end=end[1])


class Annotations:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def list(self, book_id: int) -> list[Annotation]:
        rows = self.conn.execute(
            f"SELECT {_FIELDS} FROM annotations WHERE book_id = ? ORDER BY paragraph, start, id", (book_id,)
        ).fetchall()
        return [Annotation(*row) for row in rows]

    def add(self, book_id: int, start: Position, end: Position, quote: str, colour: str = COLOURS[0], note: str = "") -> int:
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO annotations (book_id, paragraph, start, end_paragraph, end, quote, colour, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (book_id, *start, *end, quote, colour, note, datetime.now(UTC).isoformat(timespec="seconds")),
            )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def set_note(self, annotation_id: int, note: str) -> None:
        self._update(annotation_id, "note = ?", note)

    def set_colour(self, annotation_id: int, colour: str) -> None:
        self._update(annotation_id, "colour = ?", colour)

    def move(self, item: Annotation) -> None:
        self._update(
            item.id, "paragraph = ?, start = ?, end_paragraph = ?, end = ?",
            item.paragraph, item.start, item.end_paragraph, item.end,
        )

    def _update(self, annotation_id: int, assignment: str, *values) -> None:
        with self.conn:
            self.conn.execute(f"UPDATE annotations SET {assignment} WHERE id = ?", (*values, annotation_id))

    def remove(self, annotation_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
