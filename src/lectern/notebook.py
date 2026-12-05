"""The notebook: Markdown notes on topics rather than texts.

Notes are grouped in rabbit holes: a folder each, with an index note of the
folder's name that lists the notes in it (a map of content for Obsidian).
Notes made before rabbit holes, at the top of the notebook, are "loose".

They live in a folder of the Obsidian vault (or of the data directory), are
edited full-width in the app, and collect quotes from any text. Each quote
links back to its highlight in the text's own note file, and the texts quoted
are cited from ``references.bib`` beside the notes.

A text that is in the Zotero library is cited with Zotero's own key (Better
BibTeX's, else Zotero's Citation Key field) and left out of references.bib:
its entry is in the user's own bibliography, the "bibliography_file" setting
(such as Better BibTeX's auto-export), which new notes then cite too.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

from lectern import citation, net, paths, zoterofiles
from lectern.catalog import Book
from lectern.notes import Notes, file_name

DEFAULT_FOLDER = "Notebook"
BIB = "references.bib"
BIBLIOGRAPHY_KEY = "bibliography_file"  # the user's own .bib, such as Better BibTeX's auto-export
SETTING = object()  # an argument left to the saved settings
_ENTRY = re.compile(r"^% lectern-id: (-?\d+)\n@\w+\{([^,\s]+),", re.M)
_KEY = re.compile(r"^@\w+\{([^,\s]+),", re.M)
INDEX_BEGIN = "%% lectern:notes (this list is rewritten; write above or below it) %%"
INDEX_END = "%% lectern:notes-end %%"
_INDEX = re.compile(r"^[ \t]*%% lectern:notes\b[^\n]*%%[ \t]*\n.*?^[ \t]*%% lectern:notes-end %%[ \t]*$", re.S | re.M)


def folder_name(store: Notes) -> str:
    return store._meta("notebook_folder") or DEFAULT_FOLDER


def directory(store: Notes) -> Path:
    """The notebook's folder, made if need be."""
    path = paths.data_dir() / "notebook" if store.vault is None else store.root() / folder_name(store)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _newest_first(paths_: list[Path]) -> list[Path]:
    return sorted(paths_, key=lambda path: path.stat().st_mtime, reverse=True)


def _visible(path: Path, folder: Path) -> bool:
    return not any(part.startswith(".") for part in path.relative_to(folder).parts)


def listing(folder: Path) -> list[Path]:
    """Every note, index notes included, most recently changed first."""
    return _newest_first([path for path in folder.rglob("*.md") if _visible(path, folder)])


def holes(folder: Path) -> list[Path]:
    """The rabbit holes, the most recently active first."""
    found = [path for path in folder.iterdir() if path.is_dir() and _visible(path, folder)]
    activity = {hole: max([hole.stat().st_mtime, *(note.stat().st_mtime for note in hole.rglob("*.md"))]) for hole in found}
    return sorted(found, key=activity.__getitem__, reverse=True)


def loose(folder: Path) -> list[Path]:
    """Notes outside any rabbit hole."""
    return _newest_first([path for path in folder.glob("*.md")])


def index(hole: Path) -> Path:
    return hole / f"{hole.name}.md"


def notes_in(hole: Path) -> list[Path]:
    """The notes of a rabbit hole, without its index."""
    return [path for path in listing(hole) if path != index(hole)]


def hole_of(folder: Path, path: Path) -> Path | None:
    """The rabbit hole a note is in."""
    try:
        parts = path.relative_to(folder).parts
    except ValueError:
        return None
    return folder / parts[0] if len(parts) > 1 else None


def topics(folder: Path, limit: int = 12) -> list[str]:
    """What the rabbit holes are about: their names, then their newest notes."""
    found = [hole.name for hole in holes(folder)]
    for hole in holes(folder):
        found += [note.stem for note in notes_in(hole)[:3]]
    return list(dict.fromkeys(found))[:limit]


def _settings(*keys: str) -> dict[str, str]:
    """Saved settings, read from any thread."""
    db = paths.db_path()
    if not db.exists():
        return {}
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)) as conn:
            marks = ", ".join("?" * len(keys))
            return dict(conn.execute(f"SELECT key, value FROM meta WHERE key IN ({marks})", keys))
    except sqlite3.Error:
        return {}


def bibliography_file() -> str:
    """The user's own bibliography, or ''."""
    value = _settings(BIBLIOGRAPHY_KEY).get(BIBLIOGRAPHY_KEY, "").strip()
    return str(Path(value).expanduser()) if value else ""


def zotero_directory() -> Path | None:
    """The Zotero data directory of the library settings, unless Zotero is off."""
    from lectern import holdings

    value = _settings(holdings.ZOTERO_KEY).get(holdings.ZOTERO_KEY, "").strip()
    return None if value == holdings.OFF else zoterofiles.find_directory(value)


def new_file(title: str, bib: str | list[str] = BIB, hole: str = "") -> str:
    fields = [f"title: {json.dumps(title, ensure_ascii=False)}", f"created: {date.today().isoformat()}"]
    if hole:
        fields.append(f"rabbit-hole: {json.dumps(f'[[{hole}]]', ensure_ascii=False)}")
    if not isinstance(bib, str):
        bib = "[" + ", ".join(json.dumps(one, ensure_ascii=False) for one in bib) + "]"
    fields += ["tags: [notebook]", f"bibliography: {bib}"]
    return "---\n" + "\n".join(fields) + f"\n---\n\n# {title}\n\n"


def create_hole(folder: Path, name: str, vault: Path | None = None) -> Path:
    """A new rabbit hole with its index note, or the one of that name."""
    hole = folder / file_name(name)
    hole.mkdir(parents=True, exist_ok=True)
    if not index(hole).exists():
        matter = f"title: {json.dumps(hole.name, ensure_ascii=False)}\ncreated: {date.today().isoformat()}\ntags: [rabbit-hole]"
        body = f"---\n{matter}\n---\n\n# {hole.name}\n\nWhat this rabbit hole is about:\n\n## Notes\n\n{INDEX_BEGIN}\n{INDEX_END}\n"
        net.write_atomic(index(hole), body.encode("utf-8"))
    refresh_index(hole, vault)
    return hole


def create(folder: Path, title: str, hole: Path | None = None, vault: Path | None = None, bibliography=SETTING) -> Path:
    """A new note, in a rabbit hole or loose, or the one of that title if there is one.

    Its bibliography is references.bib, after the user's own bibliography if there is one.
    """
    where = hole or folder
    path = where / f"{file_name(title)}.md"
    if not path.exists():
        own = bibliography_file() if bibliography is SETTING else bibliography
        local = f"../{BIB}" if hole else BIB
        bib: str | list[str] = [own, local] if own else local
        net.write_atomic(path, new_file(title.strip() or "Untitled", bib, hole.name if hole else "").encode("utf-8"))
    if hole:
        refresh_index(hole, vault)
    return path


def _wiki_link(path: Path, vault: Path | None, base: Path) -> str:
    target = path.relative_to(vault) if vault and path.is_relative_to(vault) else path.relative_to(base)
    return f"[[{target.with_suffix('').as_posix()}|{path.stem}]]"


def refresh_index(hole: Path, vault: Path | None = None) -> None:
    """List the rabbit hole's notes in its index, by name."""
    path = index(hole)
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    notes = sorted(notes_in(hole), key=lambda note: note.relative_to(hole).as_posix().lower())
    items = "".join(f"- {_wiki_link(note, vault, hole)}\n" for note in notes)
    region = f"{INDEX_BEGIN}\n{items}{INDEX_END}"
    new = _INDEX.sub(lambda match: region, content, count=1) if _INDEX.search(content) else f"{content.rstrip()}\n\n## Notes\n\n{region}\n"
    if new != content:
        net.write_atomic(path, new.encode("utf-8"))


def link(target: Path, vault: Path | None, anchor: str, label: str) -> str:
    """An Obsidian link to a block of a file, or the label alone outside a vault."""
    if vault is None or not target.is_relative_to(vault):
        return label
    name = target.relative_to(vault).with_suffix("").as_posix()
    return f"[[{name}#^{anchor}|{label.replace('|', '-').replace(']', ')')}]]"


def quote_block(quote: str, source: str, paragraph: int, key: str) -> list[str]:
    """The lines a quote adds to a note: a blank line, the quote, where from."""
    lines = [f"> {line}".rstrip() for line in quote.strip().split("\n")]
    cite = f" [@{key}]" if key else ""
    return ["", *lines, f"> — {source}, ¶{paragraph + 1}{cite}"]


def identifiers(book: Book) -> list[str]:
    """What a text could be known by in Zotero, the surest first."""
    found: list[str] = []
    if book.source == "library":
        origin, _, rest = book.key.partition(":")
        if origin == "zotero":
            found.append(f"item:{rest if '/' in rest else f'{zoterofiles.USER_LIBRARY}/{rest}'}")
        else:
            try:
                from lectern import holdings

                item = holdings.default_index().get(book.key)
            except (OSError, sqlite3.Error):
                item = None
            if item and item.ident:
                found.append(item.ident)
    reference = citation.from_book(book)
    if reference.arxiv:
        found += zoterofiles.arxiv_ids(f"arXiv:{reference.arxiv}")
    found.append(zoterofiles.doi_id(reference.doi))
    found.append(zoterofiles.url_id(reference.url or book.url))
    return list(dict.fromkeys(ident for ident in found if ident))


def zotero_key(book: Book, directory=SETTING) -> str:
    """The key Zotero cites a text by, if the text is in the Zotero library."""
    if directory is SETTING:
        directory = zotero_directory()
    if directory is None:
        return ""
    try:
        return zoterofiles.citation_key(directory, identifiers(book), paths.data_dir() / zoterofiles.CACHE_NAME)
    except (OSError, sqlite3.Error):
        return ""


def cite(folder: Path, book: Book, accessed: str = "", zotero=SETTING) -> str:
    """The citation key of a text.

    Zotero's key if the text is in the Zotero library (``zotero``: its data
    directory, by default the one of the settings), else lectern's own, with
    the text added to the notebook's references.bib if new.
    """
    key = zotero_key(book, zotero)
    if key:
        return key
    bib = folder / BIB
    content = bib.read_text(encoding="utf-8") if bib.exists() else ""
    for match in _ENTRY.finditer(content):
        if int(match.group(1)) == book.id:
            return match.group(2)
    reference = citation.from_book(book, accessed)
    key = citation.bibtex_key(reference, set(_KEY.findall(content)))
    entry = f"% lectern-id: {book.id}\n{citation.bibtex(reference, key).strip()}\n"
    net.write_atomic(bib, f"{content.rstrip()}\n\n{entry}".lstrip().encode("utf-8"))
    return key


def _identity(reference: citation.Reference) -> str:
    """What makes two references the same work: arXiv number, DOI, else title."""
    if reference.arxiv:
        return "arxiv:" + re.sub(r"v\d+$", "", reference.arxiv.lower())
    if reference.doi:
        return "doi:" + reference.doi.lower()
    return "title:" + " ".join(re.findall(r"\w+", reference.title.lower()))


_SAME = re.compile(r"^% lectern-ref: (.+)\n@\w+\{([^,\s]+),", re.M)


def add_reference(folder: Path, reference: citation.Reference) -> tuple[str, bool]:
    """Add a reference (from a text's bibliography, say) to the notebook's references.bib.

    Returns its citation key and whether it was new; a reference already there
    keeps its key.
    """
    bib = folder / BIB
    content = bib.read_text(encoding="utf-8") if bib.exists() else ""
    identity = _identity(reference)
    for match in _SAME.finditer(content):
        if match.group(1) == identity:
            return match.group(2), False
    key = citation.bibtex_key(reference, set(_KEY.findall(content)))
    entry = f"% lectern-ref: {identity}\n{citation.bibtex(reference, key).strip()}\n"
    net.write_atomic(bib, f"{content.rstrip()}\n\n{entry}".lstrip().encode("utf-8"))
    return key, True


def append(path: Path, lines: list[str]) -> None:
    """Add lines at the end of a note file."""
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    if content and not content.endswith("\n"):
        content += "\n"
    net.write_atomic(path, (content + "\n".join(lines) + "\n").encode("utf-8"))
