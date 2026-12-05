"""The notebook: Markdown notes on topics rather than texts.

Notes are grouped in rabbit holes: a folder each, with an index note of the
folder's name that lists the notes in it (a map of content for Obsidian).
Notes made before rabbit holes, at the top of the notebook, are "loose".

They live in a folder of the Obsidian vault (or of the data directory), are
edited full-width in the app, and collect quotes from any text. Each quote
links back to its highlight in the text's own note file, and the texts quoted
are cited from ``references.bib`` beside the notes.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from lectern import citation, net, paths
from lectern.catalog import Book
from lectern.notes import Notes, file_name

DEFAULT_FOLDER = "Notebook"
BIB = "references.bib"
_ENTRY = re.compile(r"^% lectern-id: (-?\d+)\n@\w+\{([^,\s]+),", re.M)
_KEY = re.compile(r"^@\w+\{([^,\s]+),", re.M)
INDEX_BEGIN = "%% lectern:notes (this list is rewritten; write above or below it) %%"
INDEX_END = "%% lectern:notes-end %%"
_INDEX = re.compile(r"^%% lectern:notes\b[^\n]*%%[ \t]*\n.*?^%% lectern:notes-end %%[ \t]*$", re.S | re.M)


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


def new_file(title: str, bib: str = BIB, hole: str = "") -> str:
    fields = [f"title: {json.dumps(title, ensure_ascii=False)}", f"created: {date.today().isoformat()}"]
    if hole:
        fields.append(f"rabbit-hole: {json.dumps(f'[[{hole}]]', ensure_ascii=False)}")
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


def create(folder: Path, title: str, hole: Path | None = None, vault: Path | None = None) -> Path:
    """A new note, in a rabbit hole or loose, or the one of that title if there is one."""
    where = hole or folder
    path = where / f"{file_name(title)}.md"
    if not path.exists():
        bib = f"../{BIB}" if hole else BIB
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


def cite(folder: Path, book: Book, accessed: str = "") -> str:
    """The citation key of a text, added to the notebook's bibliography if new."""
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


def append(path: Path, lines: list[str]) -> None:
    """Add lines at the end of a note file."""
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    if content and not content.endswith("\n"):
        content += "\n"
    net.write_atomic(path, (content + "\n".join(lines) + "\n").encode("utf-8"))
