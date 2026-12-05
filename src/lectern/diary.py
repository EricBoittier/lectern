"""The calendar: what was read, highlighted and written on each day.

Daily notes follow the vault's own settings for Obsidian's Daily notes
(``.obsidian/daily-notes.json``: folder, date format, template), so a day's
note here is the one Obsidian opens.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from lectern import net

DEFAULT_FORMAT = "YYYY-MM-DD"
# moment.js tokens, longest first, as strftime
_TOKENS = [
    ("YYYY", "%Y"), ("YY", "%y"), ("MMMM", "%B"), ("MMM", "%b"), ("MM", "%m"), ("M", "{month}"),
    ("DDDD", "%j"), ("DD", "%d"), ("Do", "{ordinal}"), ("D", "{day}"), ("dddd", "%A"), ("ddd", "%a"),
    ("ww", "%V"), ("gggg", "%G"), ("GGGG", "%G"), ("WW", "%V"),
]


@dataclass(frozen=True)
class Entry:
    kind: str  # "read", "highlight", "note" (of the notebook) or "daily"
    label: str
    when: datetime  # local time
    value: Any  # what opening it needs: a book id, (book id, paragraph) or a path


def local(stamp: str) -> datetime | None:
    """An ISO time as local time; naive ones are taken as UTC."""
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if moment.tzinfo is None:
        from datetime import UTC

        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone()


def activity(conn: sqlite3.Connection, notebook: Path | None = None) -> dict[date, list[Entry]]:
    """Everything the calendar shows, by local day."""
    days: dict[date, list[Entry]] = {}

    def add(entry: Entry) -> None:
        days.setdefault(entry.when.date(), []).append(entry)

    titles = _titles(conn)
    for row in conn.execute("SELECT book_id, opened_at FROM history"):
        when = local(row["opened_at"])
        if when:
            add(Entry("read", titles.get(row["book_id"], f"text {row['book_id']}"), when, row["book_id"]))
    for row in conn.execute("SELECT book_id, paragraph, quote, note, created_at FROM annotations"):
        when = local(row["created_at"])
        if when:
            words = " ".join((row["quote"] or row["note"]).split())
            title = titles.get(row["book_id"], "")
            add(Entry("highlight", f"{words[:70]}  · {title}" if title else words[:80], when, (row["book_id"], row["paragraph"])))
    if notebook is not None and notebook.is_dir():
        for path in notebook.rglob("*.md"):
            if any(part.startswith(".") for part in path.relative_to(notebook).parts):
                continue
            when = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
            add(Entry("note", path.relative_to(notebook).with_suffix("").as_posix(), when, path))
    for entries in days.values():
        entries.sort(key=lambda entry: entry.when, reverse=True)
    return days


def _titles(conn: sqlite3.Connection) -> dict[int, str]:
    titles: dict[int, str] = {}
    for table in ("books", "remote_books"):
        try:
            rows = conn.execute(
                f"SELECT id, title FROM {table} WHERE id IN (SELECT book_id FROM history UNION SELECT book_id FROM annotations)"
            )
        except sqlite3.Error:
            continue
        titles |= {row["id"]: row["title"].split("\n", 1)[0] for row in rows}
    return titles


# -- daily notes -------------------------------------------------------------


def daily_settings(vault: Path) -> tuple[str, str, str]:
    """Obsidian's daily-notes folder, date format and template, as set in the vault."""
    try:
        data = json.loads((vault / ".obsidian" / "daily-notes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return str(data.get("folder") or "").strip("/"), str(data.get("format") or DEFAULT_FORMAT), str(data.get("template") or "")


def format_day(day: date, pattern: str) -> str:
    """A day in a moment.js format such as ``YYYY-MM-DD`` or ``YYYY/MM/dddd, MMMM Do``."""
    out, index = [], 0
    while index < len(pattern):
        if pattern[index] == "[":  # literal text
            end = pattern.find("]", index)
            end = len(pattern) if end < 0 else end
            out.append(pattern[index + 1 : end].replace("%", "%%"))
            index = end + 1
            continue
        for token, directive in _TOKENS:
            if pattern.startswith(token, index):
                out.append(directive)
                index += len(token)
                break
        else:
            out.append(pattern[index].replace("%", "%%"))
            index += 1
    suffix = "th" if 11 <= day.day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
    return day.strftime("".join(out)).replace("{month}", str(day.month)).replace("{day}", str(day.day)).replace(
        "{ordinal}", f"{day.day}{suffix}"
    )


def daily_path(vault: Path, day: date) -> Path:
    folder, pattern, _ = daily_settings(vault)
    return vault / folder / f"{format_day(day, pattern)}.md"


def daily_note(vault: Path, day: date) -> Path:
    """The day's note, made from the vault's template if it is new."""
    path = daily_path(vault, day)
    if not path.exists():
        _, _, template = daily_settings(vault)
        content = ""
        if template:
            source = vault / (template if template.endswith(".md") else f"{template}.md")
            try:
                content = source.read_text(encoding="utf-8")
            except OSError:
                content = ""
            content = re.sub(r"\{\{\s*date\s*(?::\s*([^}]+?))?\s*\}\}", lambda m: format_day(day, m.group(1) or DEFAULT_FORMAT), content)
            content = re.sub(r"\{\{\s*title\s*\}\}", path.stem, content)
        path.parent.mkdir(parents=True, exist_ok=True)
        net.write_atomic(path, (content or f"# {format_day(day, 'dddd, MMMM Do YYYY')}\n\n").encode("utf-8"))
    return path


def daily_notes(vault: Path) -> dict[date, Path]:
    """The daily notes there are, by day, for days in recent years."""
    folder, pattern, _ = daily_settings(vault)
    if pattern != DEFAULT_FORMAT and "/" in pattern:
        return {}  # nested formats: found by name per day instead
    found = {}
    base = vault / folder
    if not base.is_dir():
        return {}
    names = {path.stem: path for path in base.glob("*.md")}
    today = date.today()
    for year in range(today.year - 3, today.year + 1):
        for ordinal in range(date(year, 1, 1).toordinal(), date(year, 12, 31).toordinal() + 1):
            day = date.fromordinal(ordinal)
            path = names.get(format_day(day, pattern))
            if path:
                found[day] = path
    return found
