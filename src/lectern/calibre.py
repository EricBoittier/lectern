"""A Calibre library, read from its metadata.db without Calibre running.

Calibre keeps every book in ``<library>/<author>/<title> (<id>)/`` with one
file per format; metadata.db says which. The library is found where Calibre
puts it by default, or where its global preferences say.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from lectern import filemeta, localdb
from lectern.holdings import Item

# The formats that can be read, best first.
FORMATS = ("EPUB", "PDF", "TXT", "MD", "MARKDOWN", "TXTZ", "HTML", "HTM")
READABLE = {"EPUB": "EPUB", "PDF": "PDF", "TXT": "Text", "MD": "Markdown", "MARKDOWN": "Markdown", "HTML": "HTML", "HTM": "HTML"}


def preference_files() -> list[Path]:
    """Where Calibre keeps global.py.json on this system."""
    home = Path.home()
    found = []
    if os.environ.get("CALIBRE_CONFIG_DIRECTORY"):
        found.append(Path(os.environ["CALIBRE_CONFIG_DIRECTORY"]) / "global.py.json")
    if sys.platform == "darwin":
        found.append(home / "Library/Preferences/calibre/global.py.json")
    elif sys.platform == "win32":
        found.append(Path(os.environ.get("APPDATA", home)) / "calibre/global.py.json")
    found.append(Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "calibre/global.py.json")
    return found


def find_library(configured: str = "") -> Path | None:
    """The Calibre library folder: the configured one, Calibre's own, or the default."""
    candidates = [Path(configured).expanduser()] if configured else []
    if not configured:
        for prefs in preference_files():
            try:
                path = json.loads(prefs.read_text(encoding="utf-8")).get("library_path")
            except (OSError, ValueError, AttributeError):
                continue
            if path:
                candidates.append(Path(path).expanduser())
        candidates.append(Path.home() / "Calibre Library")
    for candidate in candidates:
        if (candidate / "metadata.db").is_file():
            return candidate
    return None


def _epoch(value: str | None) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def entries(library: Path) -> list[Item]:
    """Every book of the library that has a readable format."""
    with localdb.read_only(library / "metadata.db") as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

        def linked(table: str, link: str, column: str, value: str = "name") -> dict[int, list[str]]:
            out: dict[int, list[str]] = {}
            if table not in names or link not in names:
                return out
            rows = conn.execute(
                f"SELECT l.book, t.{value} FROM {link} l JOIN {table} t ON t.id = l.{column} ORDER BY l.id"
            )
            for book, name in rows:
                out.setdefault(book, []).append(str(name))
            return out

        authors = linked("authors", "books_authors_link", "author")
        tags = linked("tags", "books_tags_link", "tag")
        series = linked("series", "books_series_link", "series")
        languages = linked("languages", "books_languages_link", "lang_code", "lang_code")
        identifiers: dict[int, str] = {}
        if "identifiers" in names:
            for row in conn.execute("SELECT book, type, val FROM identifiers ORDER BY type"):  # doi before isbn
                found = filemeta.identifier(f"{row['type']}:{row['val']}" if row["type"] == "isbn" else str(row["val"]))
                if found and row["type"] in ("doi", "isbn"):
                    identifiers.setdefault(row["book"], found)
        formats: dict[int, dict[str, str]] = {}
        for row in conn.execute("SELECT book, format, name FROM data"):
            formats.setdefault(row["book"], {})[str(row["format"]).upper()] = row["name"]
        rows = conn.execute("SELECT id, title, path, timestamp, pubdate, series_index FROM books").fetchall()
    items = []
    for row in rows:
        have = formats.get(row["id"], {})
        best = next((name for name in FORMATS if name in have and name in READABLE), None)
        if best is None:
            continue
        file = library / row["path"] / f"{have[best]}.{best.lower()}"
        shelf = ""
        if row["id"] in series:
            index = row["series_index"]
            number = f" {index:g}" if isinstance(index, (int, float)) else ""
            shelf = f"{series[row['id']][0]}{number}"
        items.append(Item(
            key=f"calibre:{row['id']}", origin="calibre", title=row["title"] or filemeta.title_from_name(file),
            authors="; ".join(authors.get(row["id"], [])), subjects="; ".join(tags.get(row["id"], [])),
            shelf=shelf, issued=filemeta.date_prefix(str(row["pubdate"] or "")),
            language="; ".join(languages.get(row["id"], [])), path=str(file), format=READABLE[best],
            added=_epoch(row["timestamp"]), place=str(row["path"]), ident=identifiers.get(row["id"], ""),
        ))
    return items
