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
    try:  # earlier days of texts opened again since
        rows = conn.execute("SELECT day, book_id FROM reading_days").fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        day = date.fromisoformat(row["day"])
        if not any(entry.kind == "read" and entry.value == row["book_id"] for entry in days.get(day, [])):
            add(Entry("read", titles.get(row["book_id"], f"text {row['book_id']}"), datetime(day.year, day.month, day.day).astimezone(), row["book_id"]))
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
    """Obsidian's daily-notes folder, date format and template, as set in the vault.

    The Periodic Notes plugin's daily settings win when it is on for daily notes.
    """
    try:
        data = json.loads((vault / ".obsidian" / "daily-notes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    try:
        periodic = json.loads((vault / ".obsidian" / "plugins" / "periodic-notes" / "data.json").read_text(encoding="utf-8"))
        enabled = json.loads((vault / ".obsidian" / "community-plugins.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        periodic, enabled = {}, []
    daily = periodic.get("daily") if isinstance(periodic, dict) else None
    if isinstance(daily, dict) and daily.get("enabled") and isinstance(enabled, list) and "periodic-notes" in enabled:
        data = daily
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


# -- quick notes ---------------------------------------------------------------

NOTES_HEADING = "## Notes"
INBOX = "Inbox.md"
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")


def quick_note(text: str, when: datetime, link: str = "") -> list[str]:
    """A fleeting note as list lines: the time, the words, where it was written."""
    lines = [line.rstrip() for line in text.strip().replace("\r\n", "\n").split("\n")]
    first = f"- {when:%H:%M} {lines[0]}".rstrip()
    if link:
        first += f" — {link}" if len(lines) == 1 else ""
    out = [first, *(f"  {line}".rstrip() for line in lines[1:])]
    if link and len(lines) > 1:
        out.append(f"  — {link}")
    return out


def add_under_heading(content: str, heading: str, lines: list[str]) -> str:
    """``content`` with ``lines`` at the end of the section ``heading``.

    The section is added if it is missing: before the reading log if there is
    one, else at the end.
    """
    rows = content.replace("\r\n", "\n").split("\n")
    level = len(heading) - len(heading.lstrip("#"))
    title = heading.lstrip("#").strip().lower()
    start = next(
        (index for index, row in enumerate(rows) if (m := _HEADING.match(row)) and len(m.group(1)) == level and m.group(2).lower() == title),
        None,
    )
    if start is None:
        log = _LOG.search(content)
        if log:
            before = content[: log.start()]
            heading_above = re.search(rf"^{re.escape(LOG_HEADING)}[ \t]*\n+\Z", before, re.M)
            cut = heading_above.start() if heading_above else log.start()
            head, tail = content[:cut].rstrip("\n"), content[cut:]
            return f"{head}\n\n{heading}\n\n" + "\n".join(lines) + f"\n\n{tail}"
        head = content.rstrip("\n")
        return (f"{head}\n\n" if head else "") + f"{heading}\n\n" + "\n".join(lines) + "\n"
    end = len(rows)
    fenced = False
    for index in range(start + 1, len(rows)):
        if rows[index].startswith(("```", "~~~")):
            fenced = not fenced
        found = None if fenced else _HEADING.match(rows[index])
        if (found and len(found.group(1)) <= level) or rows[index].startswith(LOG_BEGIN[:16]):
            end = index
            break
    last = end
    while last > start + 1 and not rows[last - 1].strip():
        last -= 1
    insert = lines if _in_list(rows[last - 1]) and last > start + 1 else ["", *lines]
    tail = rows[last:]
    if end < len(rows) and (not tail or tail[0].strip()):
        tail = ["", *tail]
    elif not tail:
        tail = [""]
    return "\n".join(rows[:last] + insert + tail)


def _has(content: str, lines: list[str]) -> bool:
    """Whether the very same note is there already (a second press of enter, a sync)."""
    return f"\n{chr(10).join(lines)}\n" in f"\n{content}\n"


def _in_list(row: str) -> bool:
    return row.startswith((" ", "\t")) or row.lstrip().startswith(("- ", "* ", "+ "))


def _append_list(content: str, lines: list[str]) -> str:
    head = content.rstrip("\n")
    if not head:
        return "\n".join(lines) + "\n"
    return head + ("\n" if _in_list(head.split("\n")[-1]) else "\n\n") + "\n".join(lines) + "\n"


def write_note(path: Path, change) -> None:
    """Change a note's text, keeping its line ends."""
    with open(path, encoding="utf-8", newline="") as handle:
        old = handle.read()
    new = change(old.replace("\r\n", "\n"))
    if "\r\n" in old:
        new = new.replace("\n", "\r\n")
    if new != old:
        net.write_atomic(path, new.encode("utf-8"))


def capture(vault: Path, text: str, when: datetime, link: str = "", inbox: Path | None = None) -> Path:
    """Add a quick note to the day's daily note, or to the end of ``inbox``."""
    lines = quick_note(text, when, link)
    if inbox is not None:
        if not inbox.exists():
            inbox.parent.mkdir(parents=True, exist_ok=True)
            net.write_atomic(inbox, b"# Inbox\n\n")
        write_note(inbox, lambda content: content if _has(content, lines) else _append_list(content, lines))
        return inbox
    path = daily_note(vault, when.date())
    write_note(path, lambda content: content if _has(content, lines) else add_under_heading(content, NOTES_HEADING, lines))
    return path


# -- the reading log -------------------------------------------------------------

LOG_HEADING = "## Reading log"
LOG_BEGIN = "%% lectern:log-begin (written by lectern; write outside the markers) %%"
LOG_END = "%% lectern:log-end %%"
_LOG = re.compile(r"^%% lectern:log-begin\b[^\n]*%%[ \t]*\n.*?^%% lectern:log-end %%[ \t]*$", re.S | re.M)


def remember_reading(conn: sqlite3.Connection) -> None:
    """Keep the days texts were opened, which ``history`` forgets on the next opening."""
    with conn:
        conn.execute("CREATE TABLE IF NOT EXISTS reading_days (day TEXT NOT NULL, book_id INTEGER NOT NULL, PRIMARY KEY (day, book_id))")
        for row in conn.execute("SELECT book_id, opened_at FROM history").fetchall():
            when = local(row["opened_at"])
            if when:
                conn.execute("INSERT OR IGNORE INTO reading_days (day, book_id) VALUES (?, ?)", (when.date().isoformat(), row["book_id"]))


def read_on(conn: sqlite3.Connection, day: date) -> list[int]:
    """The texts opened on a day, the last opened first."""
    remember_reading(conn)
    opened = {}
    for row in conn.execute("SELECT book_id, opened_at FROM history"):
        when = local(row["opened_at"])
        if when and when.date() == day:
            opened[row["book_id"]] = when
    ordered = sorted(opened, key=opened.__getitem__, reverse=True)
    for row in conn.execute("SELECT book_id FROM reading_days WHERE day = ? ORDER BY rowid", (day.isoformat(),)):
        if row["book_id"] not in opened:
            ordered.append(row["book_id"])
    return ordered


@dataclass(frozen=True)
class Logged:
    book_id: int
    title: str
    note: Path | None  # the text's note file
    highlights: list[tuple[int, int, str]]  # annotation id, paragraph, words


def day_log(conn: sqlite3.Connection, day: date, note_of=lambda book_id: None) -> list[Logged]:
    """What was read and highlighted on a day, by text."""
    titles = _titles(conn)
    marked: dict[int, list[tuple[int, int, str]]] = {}
    for row in conn.execute("SELECT id, book_id, paragraph, quote, note, created_at FROM annotations ORDER BY paragraph, id"):
        when = local(row["created_at"])
        if when and when.date() == day:
            marked.setdefault(row["book_id"], []).append((row["id"], row["paragraph"], " ".join((row["quote"] or row["note"] or "").split())))
    books = list(dict.fromkeys([*read_on(conn, day), *marked]))
    return [Logged(book, titles.get(book, f"text {book}"), note_of(book), marked.get(book, [])) for book in books]


def render_log(entries: list[Logged], vault: Path | None) -> str:
    from lectern.vault import wiki_link

    lines = []
    for entry in entries:
        title = entry.title.replace("[", "(").replace("]", ")")
        name = wiki_link(vault, entry.note, title) if entry.note else title
        count = len(entry.highlights)
        lines.append(f"- {name}" + (f" · {count} highlight{'s' if count != 1 else ''}" if count else ""))
        for ident, paragraph, words in entry.highlights:
            label = f"¶{paragraph + 1}"
            place = wiki_link(vault, entry.note, label, f"#^gt-{ident}") if entry.note else label
            short = words if len(words) <= 120 else words[:119].rstrip() + "…"
            lines.append(f"  - {place} {short}".rstrip())
    return "\n".join(lines)


def update_log(content: str, body: str) -> str:
    """``content`` with the reading log replaced, or added at the end."""
    region = f"{LOG_BEGIN}\n{body}\n{LOG_END}" if body else f"{LOG_BEGIN}\n{LOG_END}"
    if _LOG.search(content):
        return _LOG.sub(lambda match: region, content, count=1)
    return f"{content.rstrip()}\n\n{LOG_HEADING}\n\n{region}\n".lstrip("\n")


def write_log(vault: Path, conn: sqlite3.Connection, day: date, note_of=lambda book_id: None) -> Path | None:
    """Bring the day's reading log up to date; None if there is nothing to log and no note."""
    entries = day_log(conn, day, note_of)
    path = daily_path(vault, day)
    if not entries and not path.exists():
        return None
    if not entries:
        try:
            if not _LOG.search(path.read_text(encoding="utf-8")):
                return None
        except OSError:
            return None
    path = daily_note(vault, day)
    body = render_log(entries, vault)
    write_note(path, lambda content: update_log(content, body))
    return path


# -- the vault in the calendar ---------------------------------------------------


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day).astimezone()


def vault_entries(vault: Path, skip: set[Path] | None = None, skip_folders: list[Path] | None = None) -> dict[date, list[Entry]]:
    """Vault notes made or changed on each day, tasks on their due day, TODOs on their note's day.

    Notes in ``skip`` (daily notes) or under ``skip_folders`` (the notebook)
    are shown by the calendar already, but their tasks are not, so they count
    for those.
    """
    from lectern import vault as vaults

    skip = skip or set()
    folders = skip_folders or []
    days: dict[date, list[Entry]] = {}
    scanned = vaults.scan(vault)
    for day, changes in vaults.changed_on(scanned).items():
        for how, note in changes:
            if note.path in skip or any(note.path.is_relative_to(folder) for folder in folders):
                continue
            stamp = note.created if how == "created" else note.mtime
            name = note.path.relative_to(vault).with_suffix("").as_posix()
            days.setdefault(day, []).append(Entry("vault", f"{how} · {name}", datetime.fromtimestamp(stamp).astimezone(), (note.path, None)))
    for note in scanned:
        for task in note.tasks:
            if task.done:
                continue
            day = task.due or task.scheduled
            if day is not None:
                sign = "" if task.due else "⏳ "
                days.setdefault(day, []).append(Entry("task", f"{sign}{task.text}  · {note.path.stem}", _midnight(day), (task.path, task.line)))
            else:
                when = datetime.fromtimestamp(note.mtime).astimezone()
                days.setdefault(when.date(), []).append(Entry("todo", f"{task.text}  · {note.path.stem}", when, (task.path, task.line)))
    return days


def merge(days: dict[date, list[Entry]], more: dict[date, list[Entry]]) -> dict[date, list[Entry]]:
    """Both together, tasks first on each day, then the newest first."""
    for day, entries in more.items():
        days.setdefault(day, []).extend(entries)
    for entries in days.values():
        entries.sort(key=lambda entry: (entry.kind != "task", -entry.when.timestamp()))
    return days


def agenda(days: dict[date, list[Entry]], start: date, today: date, length: int = 7, ahead: int = 60) -> list[tuple[str, list[Entry]]]:
    """Sections for a week view: tasks overdue, each day of the week, tasks after it."""
    from datetime import timedelta

    sections: list[tuple[str, list[Entry]]] = []
    if start <= today:
        overdue = [entry for day, entries in sorted(days.items()) if day < today for entry in entries if entry.kind == "task"]
        if overdue:
            sections.append(("Overdue", overdue))
    for offset in range(length):
        day = start + timedelta(days=offset)
        sections.append((f"{day:%a %-d %b}" + ("  · today" if day == today else ""), days.get(day, [])))
    end = start + timedelta(days=length)
    later = [
        entry for day, entries in sorted(days.items()) if end <= day < end + timedelta(days=ahead) for entry in entries if entry.kind == "task"
    ]
    if later:
        sections.append(("Upcoming", later))
    return sections
