"""One Markdown file per text, in step with the highlights and notes.

The file can be edited in any editor. Between the two markers it holds the
highlights: the notes there are read back, the rest is regenerated. Everything
outside the markers belongs to the user and is never changed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

from lectern import net, paths
from lectern.annotations import Annotation, Annotations
from lectern.catalog import Book

BEGIN = "%% lectern:begin (notes below each quote can be edited; the rest is rewritten) %%"
END = "%% lectern:end %%"
DEFAULT_FOLDER = "Reading"

_REGION = re.compile(r"^%% (?:lectern|gutenberg-tui):begin\b[^\n]*%%[ \t]*\n(.*?)^%% (?:lectern|gutenberg-tui):end %%[ \t]*$", re.S | re.M)
_ANCHOR = re.compile(r"^\^gt-(\d+)[ \t]*$", re.M)
_ITEM = re.compile(r"^> \[!quote\] ¶\d+ · ", re.M)
_RESERVED = re.compile(r"^(?:\^gt-\d+[ \t]*|%% (?:lectern|gutenberg-tui):.*|> \[!quote\] ¶\d+ · .*)$\n?", re.M)


def clean_note(note: str) -> str:
    """A note without lines that would be mistaken for the file's structure."""
    return _RESERVED.sub("", note.replace("\r\n", "\n")).strip()


def render(items: list[Annotation]) -> str:
    """The region between the markers."""
    blocks = []
    for item in items:
        colour = f" · {item.colour}" if item.quote else ""
        header = f"> [!quote] ¶{item.paragraph + 1} · {item.created_at[:10]}{colour}"
        quoted = "\n".join(f"> {line}".rstrip() for line in (item.quote or "(note)").split("\n"))
        block = f"{header}\n{quoted}\n\n^gt-{item.id}\n"
        if item.note:
            block += f"\n{item.note}\n"
        blocks.append(block)
    return "\n".join(blocks)


def parse(content: str) -> dict[int, str]:
    """The notes by annotation id, as they stand in a file."""
    region = _REGION.search(content)
    if not region:
        return {}
    body = region.group(1)
    found: dict[int, str] = {}
    anchors = list(_ANCHOR.finditer(body))
    for anchor in anchors:
        following = _ITEM.search(body, anchor.end())
        found[int(anchor.group(1))] = body[anchor.end() : following.start() if following else len(body)].strip()
    return found


def annotation_at(content: str, line: int) -> int | None:
    """The id of the quote or note that line ``line`` (1-based) of a file is part of."""
    region = _REGION.search(content)
    if not region:
        return None
    offset = sum(len(text) + 1 for text in content.split("\n")[: line - 1])
    if not region.start(1) <= offset < region.end(1):
        return None
    body, here = region.group(1), offset - region.start(1)
    starts = [match.start() for match in _ITEM.finditer(body)]
    begun = [start for start in starts if start <= here]
    if not begun:
        return None
    anchor = _ANCHOR.search(body, begun[-1])
    following = next((start for start in starts if start > begun[-1]), len(body))
    return int(anchor.group(1)) if anchor and anchor.start() < following else None


def update(content: str, items: list[Annotation]) -> str:
    """``content`` with the region replaced, or added if it is missing."""
    region = f"{BEGIN}\n{render(items)}{END}"
    if _REGION.search(content):
        return _REGION.sub(lambda match: region, content, count=1)
    return f"{content.rstrip()}\n\n## Highlights\n\n{region}\n"


def new_file(book: Book) -> str:
    fields = {
        "title": book.short_title, "authors": book.authors, "source": book.source, "url": book.url,
        "lectern-id": book.id,
    }
    # JSON strings are valid YAML.
    matter = "\n".join(f"{name}: {json.dumps(value, ensure_ascii=False)}" for name, value in fields.items())
    return f"---\n{matter}\ntags: [reading]\n---\n\n# {book.short_title}\n\n## Notes\n\n\n"


def file_id(path: Path) -> int | None:
    """The id of the text a note file belongs to."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            head = handle.read(4000)
    except OSError:
        return None
    if not head.startswith("---\n"):
        return None
    match = re.search(r"^(?:lectern|gutenberg-tui)-id: (-?\d+)\s*$", head.partition("\n---")[0], re.M)
    return int(match.group(1)) if match else None


def file_name(title: str) -> str:
    """A title as a file name that also works as an Obsidian link."""
    name = " ".join(re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', " ", title).split()).lstrip(".")
    while len(name.encode()) > 120:
        name = name[:-1]
    return name.strip() or "Untitled"


def detect_vaults() -> list[Path]:
    """Obsidian's own list of vaults, most recently used first."""
    if sys.platform == "darwin":
        config = Path.home() / "Library/Application Support/obsidian/obsidian.json"
    elif sys.platform == "win32":
        config = Path(os.environ.get("APPDATA", "")) / "obsidian/obsidian.json"
    else:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "obsidian/obsidian.json"
    try:
        vaults = list(json.loads(config.read_text(encoding="utf-8"))["vaults"].values())
        vaults.sort(key=lambda vault: vault.get("ts", 0), reverse=True)
        return [Path(vault["path"]) for vault in vaults if Path(vault["path"]).is_dir()]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def obsidian_url(path: Path) -> str:
    return f"obsidian://open?path={quote(str(path), safe='')}"


def open_url(url: str) -> None:
    """Hand a URL to the desktop."""
    if sys.platform == "win32":
        os.startfile(url)  # type: ignore[attr-defined]
        return
    command = ["open", url] if sys.platform == "darwin" else ["xdg-open", url]
    subprocess.run(command, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)


class Notes:
    """Keeps the note files and the annotations in step."""

    def __init__(self, conn: sqlite3.Connection, annotations: Annotations) -> None:
        self.conn = conn
        self.annotations = annotations

    # -- settings ----------------------------------------------------------

    def _meta(self, key: str) -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else ""

    @property
    def vault(self) -> Path | None:
        value = self._meta("obsidian_vault")
        return Path(value) if value else None

    @property
    def folder(self) -> str:
        return self._meta("notes_folder") or DEFAULT_FOLDER

    def configure(self, vault: Path | None, folder: str) -> None:
        """Set the vault (None: keep notes in the data directory)."""
        if vault is not None:
            vault = vault.expanduser().resolve()
            if not vault.is_dir():
                raise ValueError(f"{vault} is not a folder")
            target = (vault / folder).resolve()
            if not folder.strip() or not target.is_relative_to(vault):
                raise ValueError("the notes folder must be inside the vault")
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                [("obsidian_vault", str(vault or "")), ("notes_folder", folder.strip() or DEFAULT_FOLDER)],
            )

    def root(self) -> Path:
        """The folder under which note files may be found."""
        if self.vault is None:
            return paths.data_dir() / "notes"
        if not self.vault.is_dir():  # do not recreate a vault that was moved
            raise FileNotFoundError(f"the vault {self.vault} is missing; press , to choose another")
        return self.vault

    def directory(self) -> Path:
        path = self.root() if self.vault is None else self.root() / self.folder
        path.mkdir(parents=True, exist_ok=True)
        return path

    # -- files -------------------------------------------------------------

    def _known(self, book: Book) -> Path | None:
        row = self.conn.execute("SELECT path FROM note_files WHERE book_id = ?", (book.id,)).fetchone()
        return Path(row["path"]) if row else None

    def _remember(self, book: Book, path: Path) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO note_files (book_id, path) VALUES (?, ?)", (book.id, str(path)))

    def find(self, book: Book) -> Path | None:
        """The text's note file, following renames and a change of vault."""
        known = self._known(book)
        root = self.root()
        if known is not None and known.is_file():
            if known.is_relative_to(root):
                return known
            target = self._free_name(book)
            shutil.move(known, target)
            self._remember(book, target)
            return target
        candidate = self.directory() / f"{file_name(book.short_title)}.md"
        if candidate.is_file() and file_id(candidate) == book.id:
            self._remember(book, candidate)
            return candidate
        if known is not None:  # renamed or moved within the vault?
            for path in root.rglob("*.md"):
                if file_id(path) == book.id:
                    self._remember(book, path)
                    return path
        return None

    def _free_name(self, book: Book) -> Path:
        directory = self.directory()
        name = file_name(book.short_title)
        path = directory / f"{name}.md"
        number = 2
        while path.exists():
            path = directory / f"{name} ({number}).md"
            number += 1
        return path

    # -- sync --------------------------------------------------------------

    def pull(self, book: Book) -> None:
        """Read notes that were edited in the file."""
        if self._known(book) is None and not self.annotations.list(book.id):
            return
        path = self.find(book)
        if path is None:
            return
        edited = parse(path.read_text(encoding="utf-8"))
        for item in self.annotations.list(book.id):
            if item.id in edited and edited[item.id] != item.note:
                self.annotations.set_note(item.id, edited[item.id])

    def push(self, book: Book, create: bool = False) -> Path | None:
        """Write the highlights and notes to the file.

        Creates the file if there is something to write or ``create`` is set.
        """
        items = self.annotations.list(book.id)
        path = self.find(book)
        if path is None:
            if not items and not create:
                return None
            path = self._free_name(book)
            old, content = None, new_file(book)
        else:
            # newline="" so that the user's line ends survive
            with open(path, encoding="utf-8", newline="") as handle:
                old = content = handle.read()
            if "\r\n" in content:
                content = content.replace("\r\n", "\n")
        new = update(content, items)
        if new != content or old is None:
            if old is not None and "\r\n" in old:
                new = new.replace("\n", "\r\n")
            net.write_atomic(path, new.encode("utf-8"))
        self._remember(book, path)
        return path
