"""The details of a text: everything booky knows about it, a line for each thing.

``i`` on a row of the lists or the Feed, or in the reader, shows a header (title,
authors, source, date, language, subjects and shelves as tags) and then three
sections, each line one to act on:

- Links: the text's page, its DOI, arXiv, PMC, Gutenberg or wiki forms, the address
  a post points to, what it plays, the saved copy and the links found in it;
- Notes: the text's note file, its highlights, and the notebook notes, AI chats and
  blog posts that mention it;
- Reading: the shelf, the last place, its tab or rabbit hole, its citation key.

``enter`` does a line's own thing (reads a link here, opens a note in the editor,
jumps to a highlight, plays), ``o`` opens it outside (the browser, Obsidian, the
Finder), ``y`` copies its address, path or quote, ``a`` shelves the text or takes
it off. What the app's tables say shows at once; what needs files (the note, the
notes that mention the text, the saved copy) fills in from a thread. Nothing here
asks the network.
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar
from urllib.parse import quote, unquote

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from lectern import (
    blog,
    citation,
    gutenberg,
    images,
    media,
    notebook,
    notes,
    paths,
    sources,
    text,
)
from lectern.annotations import COLOURS, Annotation, Annotations
from lectern.browserscreen import links_in
from lectern.catalog import Book
from lectern.ui import symbols

MAX_LINKS = 10  # links of the saved copy shown here; the rest are a picker away
MAX_HIGHLIGHTS = 6  # quotes shown under the counts
MAX_MENTIONS = 10  # notes of each kind that mention the text
MAX_NOTES = 3000  # notes read in a folder, at most
MAX_NOTE_BYTES = 300_000  # read of each note
MAX_TEXT_BYTES = 8_000_000  # saved copies larger than this are not read for links and length
LABEL_WIDTH = 12  # the labels' column, in cells
# Sources whose summary holds the address the post is about.
POSTS = {"hn", "reddit", "bsky", "mastodon", "lobsters", "lemmy", "devto", "x", "frontpages"}
HINT = "enter open · o browser, Obsidian or Finder · y copy · a shelf · esc close"


# -- what is known ---------------------------------------------------------------


@dataclass(frozen=True)
class Mention:
    """A note that mentions the text: of the notebook, an AI chat, or a blog post."""

    kind: str  # "notebook", "chat" or "blog"
    path: Path
    title: str
    line: int
    excerpt: str


@dataclass
class Facts:
    """What the app's tables and files say about a text."""

    book: Book
    # from the tables (``recorded``)
    on_shelf: bool = False
    shelved: str = ""  # when, ISO
    position: int = 0  # the paragraph last read
    opened: str = ""  # when last opened, ISO
    days: int = 0  # how many days it was opened on
    tab: bool = False  # open in a tab now
    hole: str = ""  # the rabbit hole it was last quoted into or opened from
    highlights: list[Annotation] = field(default_factory=list)
    # from the files (``look``)
    looked: bool = False
    saved: Path | None = None
    size: int = 0  # of the saved copy, in bytes
    paragraphs: int = 0  # of the saved copy
    outbound: list[str] = field(default_factory=list)  # links in the saved copy
    note: Path | None = None  # the text's own note file
    vault: Path | None = None
    hole_path: Path | None = None
    mentions: list[Mention] = field(default_factory=list)
    more: dict[str, int] = field(default_factory=dict)  # mentions beyond those kept, by kind
    key: str = ""  # citation key
    zotero: bool = False  # the key is Zotero's


def recorded(conn: sqlite3.Connection, book: Book, workspace=None) -> Facts:
    """What the app's tables say: shelf, history, days read, highlights, tab. Quick."""
    facts = Facts(book)
    row = conn.execute("SELECT added_at, position FROM shelf WHERE book_id = ?", (book.id,)).fetchone()
    if row:
        facts.on_shelf, facts.shelved, facts.position = True, row[0], row[1]
    row = conn.execute("SELECT opened_at, position FROM history WHERE book_id = ?", (book.id,)).fetchone()
    if row:
        facts.opened = row[0]
        facts.position = facts.position or row[1]
    try:
        facts.days = conn.execute("SELECT COUNT(*) FROM reading_days WHERE book_id = ?", (book.id,)).fetchone()[0]
    except sqlite3.Error:  # kept only once the reading log was written
        facts.days = 0
    facts.highlights = Annotations(conn).list(book.id)
    if workspace is not None:
        tab = workspace.find("text", str(book.id))
        facts.tab = tab is not None
        if tab is not None and tab.position is not None:
            facts.position = tab.position
        facts.hole = (tab.group if tab is not None else "") or workspace.text_groups.get(str(book.id), "")
    return facts


def _page(book: Book) -> str:
    try:
        return book.url
    except Exception:  # noqa: BLE001 - a library item whose index is gone, say
        return ""


def pattern(book: Book, note: Path | None = None, key: str = "") -> re.Pattern | None:
    """What a note that mentions the text contains: its address, a [[link]] to it, its key."""
    found: list[str] = []
    url = _page(book)
    if url.startswith(("http://", "https://")):
        for form in dict.fromkeys([url, unquote(url)]):
            bare = re.sub(r"^https?://(?:www\.)?", "", form).rstrip("/")
            if len(bare) > 8:
                found.append(rf"(?<![\w-])(?:https?://)?(?:www\.)?{re.escape(bare)}(?![\w-])")
    names = {" ".join(book.short_title.split()), notes.file_name(book.short_title)}
    if note is not None:
        names.add(note.stem)
    for name in sorted(name for name in names if len(name) >= 3):
        name = re.escape(name)
        found += [rf"\[\[(?:[^\]|#\n]*/)?{name}\s*(?:[|#]|\]\])", rf"— {name}, ¶", rf"\*{name}\*"]
    found.append(rf"lectern text id {book.id}(?!\d)")  # a quote pasted into an AI chat
    if key:
        found.append(rf"@{re.escape(key)}(?![\w-])")
    reference = citation.from_book(book)
    if reference.doi:
        found.append(rf"{re.escape(reference.doi)}(?!\.?[\w/-])")
    if reference.arxiv:
        bare = re.escape(re.sub(r"v\d+$", "", reference.arxiv))
        found.append(rf"arxiv(?:\.org/(?:abs|pdf|html)/|:\s?){bare}(?!\d)")
    return re.compile("|".join(f"(?:{one})" for one in found), re.IGNORECASE) if found else None


def scan(folder: Path, wanted: re.Pattern, skip: set[Path] | None = None, limit: int = MAX_NOTES) -> list[tuple[Path, int, str]]:
    """The notes of a folder that match: each with the line and the words of its first match."""
    found = []
    for count, path in enumerate(folder.rglob("*.md")):
        if count >= limit:
            break
        if (skip and path in skip) or any(part.startswith(".") for part in path.relative_to(folder).parts):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                content = handle.read(MAX_NOTE_BYTES)
        except OSError:
            continue
        match = wanted.search(content)
        if match is None:
            continue
        start = content.rfind("\n", 0, match.start()) + 1
        end = content.find("\n", match.start())
        words = " ".join(content[start : end if end >= 0 else len(content)].split()).lstrip(">-*+ ")
        found.append((path, content.count("\n", 0, match.start()) + 1, words))

    def changed(hit: tuple[Path, int, str]) -> float:
        try:
            return hit[0].stat().st_mtime
        except OSError:
            return 0.0

    return sorted(found, key=changed, reverse=True)


def cited_key(folder: Path | None, book: Book) -> str:
    """The text's key in the notebook's references.bib, if it is cited there."""
    if folder is None:
        return ""
    try:
        content = (folder / notebook.BIB).read_text(encoding="utf-8")
    except OSError:
        return ""
    return next((match.group(2) for match in notebook._ENTRY.finditer(content) if int(match.group(1)) == book.id), "")


def look(
    facts: Facts, note: Path | None = None, notebook_folder: Path | None = None, blog_folder: Path | None = None,
    vault: Path | None = None, zotero: Callable[[Book], str] | None = None,
) -> Facts:
    """Add what the files say: the saved copy, the note, the notes that mention the text. For a thread."""
    book = facts.book
    found = replace(facts, looked=True, note=note, vault=vault, mentions=[], more={})
    path = paths.book_path(book.id)
    try:
        if path.is_file():
            found.saved, found.size = path, path.stat().st_size
            if found.size <= MAX_TEXT_BYTES:
                body = text.strip_boilerplate(gutenberg.read_book(path))
                own = _page(book)
                found.outbound = [url for url in links_in(body) if url.rstrip("/") != own.rstrip("/")]
                found.paragraphs = len(text.paragraphs(body))
    except (OSError, ValueError):
        pass
    key = ""
    try:
        key = zotero(book) if zotero is not None else ""
    except Exception:  # noqa: BLE001 - Zotero's files are its own; without them, no key from there
        key = ""
    found.zotero = bool(key)
    found.key = key or cited_key(notebook_folder, book)
    try:
        if notebook_folder is not None and facts.hole:
            hole = notebook_folder / notes.file_name(facts.hole)
            found.hole_path = hole if hole.is_dir() else None
    except OSError:
        found.hole_path = None
    wanted = pattern(book, note, found.key)
    if wanted is None:
        return found
    skip = {note} if note is not None else set()
    hits: dict[str, list[Mention]] = {"notebook": [], "chat": [], "blog": []}
    try:
        if notebook_folder is not None and notebook_folder.is_dir():
            for hit, line, words in scan(notebook_folder, wanted, skip):
                if hit.parent.name == "Chats" and hit.parent.parent != notebook_folder:  # chats.FOLDER of a rabbit hole
                    hits["chat"].append(Mention("chat", hit, f"{hit.parent.parent.name} › {hit.stem}", line, words))
                    continue
                hole = notebook.hole_of(notebook_folder, hit)
                title = f"{hole.name} › {hit.stem}" if hole is not None and hit != notebook.index(hole) else hit.stem
                hits["notebook"].append(Mention("notebook", hit, title, line, words))
    except OSError:  # the folder went away while being read
        hits["notebook"], hits["chat"] = [], []
    try:
        if blog_folder is not None and blog_folder.is_dir():
            for hit, line, words in scan(blog_folder, wanted, skip):
                if hit.relative_to(blog_folder).parts[0] == blog.MEDIA:
                    continue
                try:
                    post = blog.load(hit)
                    title = post.title + ("  (draft)" if post.draft else "")
                except (OSError, UnicodeDecodeError, ValueError):
                    title = hit.stem
                hits["blog"].append(Mention("blog", hit, title, line, words))
    except OSError:
        hits["blog"] = []
    for kind, mentions in hits.items():
        found.mentions += mentions[:MAX_MENTIONS]
        if len(mentions) > MAX_MENTIONS:
            found.more[kind] = len(mentions) - MAX_MENTIONS
    return found


# -- the lines ---------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    """One line of the details, and what it is about."""

    kind: str  # what enter does; see InfoScreen.act
    label: str
    value: str
    target: str = ""  # the address, path or quote: what y copies and o opens
    detail: str = ""  # dim, after the value
    paragraph: int | None = None  # a highlight's, or the place to read from
    line: int | None = None  # of a note that mentions the text
    colour: str = ""  # of a highlight
    italic: bool = False


@dataclass(frozen=True)
class Section:
    title: str
    rows: list[Row]


def _where(path: Path, vault: Path | None = None) -> str:
    """A path as short as it can be said: inside the vault, inside Lectern's data folder, or
    from the home folder. (y and o still take the whole path.)"""
    if vault is not None and path.is_relative_to(vault):
        return path.relative_to(vault).as_posix()
    try:
        data = paths.data_dir().resolve()
        if path.resolve().is_relative_to(data):
            return f"data folder › {path.resolve().relative_to(data).as_posix()}"
    except OSError:
        pass
    home = Path.home()
    return f"~/{path.relative_to(home).as_posix()}" if path.is_relative_to(home) else str(path)


def _size(count: int) -> str:
    for unit in ("bytes", "KB", "MB"):
        if count < 1024 or unit == "MB":
            return f"{count:,} {unit}" if unit == "bytes" else f"{count:.1f} {unit}"
        count /= 1024  # type: ignore[assignment]
    return ""


def _when(stamp: str) -> str:
    from lectern import diary

    moment = diary.local(stamp)
    return moment.strftime("%Y-%m-%d %H:%M") if moment else stamp[:16]


def tags(book: Book) -> list[str]:
    """The subjects and the human shelves of a text, without the app's own markers."""
    found = [part.strip() for part in re.split(r";|\s·\s", book.subjects) if part.strip()]
    for shelf in book.bookshelves.split(";"):
        shelf = shelf.strip()
        if not shelf or shelf.startswith(images.PREFIX) or shelf == "NSFW":
            continue
        if book.source == sources.ARCHIVE and shelf in media.ARCHIVE_KINDS:  # the mediatype of what plays
            continue
        found.append(shelf)
    return list(dict.fromkeys(found))


def header(book: Book) -> Text:
    """Title, authors, then source, date and language."""
    title = ": ".join(" ".join(line.split()) for line in book.title.splitlines() if line.strip()) or book.key
    out = Text(title, style="bold")
    if book.authors:
        out.append("\n" + " ".join(book.authors.split()))
    where = [f"{symbols.badge(book.source).strip()} {sources.NAMES.get(book.source, book.source)}"]
    where += [value for value in (book.issued, book.language) if value]
    out.append("\n" + " · ".join(where), style="dim")
    return out


def _recognised(location: str) -> tuple[str, str, str] | None:
    """(label, what is shown, address) of an address in a form that a source handles."""
    try:
        found = sources.recognise(location)
    except Exception:  # noqa: BLE001 - an odd address is simply not recognised
        return None
    if found is None:
        return None
    source, key = found
    if source == "doi":
        return "DOI", key, f"https://doi.org/{key}"
    if source == "arxiv":
        return "arXiv", key, f"https://arxiv.org/abs/{key}"
    if source == "epmc":
        return "PMC", key, f"https://pmc.ncbi.nlm.nih.gov/articles/{key}/"
    if source == sources.GUTENBERG:
        return "Gutenberg", f"#{key}", f"https://www.gutenberg.org/ebooks/{key}"
    if source in sources.WIKIS:
        language, _, title = key.partition(":")
        return sources.WIKIS[source], f"{language}: {title}", f"https://{language}.{source}.org/wiki/{quote(title.replace(' ', '_'))}"
    return None


def pointed_to(book: Book) -> list[str]:
    """The addresses a post is about: what HN, Reddit and the social sites link to."""
    first = media._linked(book)
    found = [first] if first else []
    if book.source in POSTS and book.summary:
        found += links_in(book.summary)[:3]
    page = _page(book).rstrip("/")
    return [url for url in dict.fromkeys(found) if url.rstrip("/") != page]


def link_rows(facts: Facts) -> list[Row]:
    book = facts.book
    rows: list[Row] = []
    seen: set[str] = set()

    def add(row: Row) -> None:
        if row.target.rstrip("/") not in seen:
            seen.add(row.target.rstrip("/"))
            rows.append(row)

    page = _page(book)
    if page:
        add(Row("read", "page", page, page))
    reference = citation.from_book(book)
    if reference.doi:
        add(Row("location", "DOI", reference.doi, f"https://doi.org/{reference.doi}"))
    if reference.arxiv:
        add(Row("location", "arXiv", reference.arxiv, f"https://arxiv.org/abs/{reference.arxiv}"))
    if book.source == "epmc" and book.key:
        add(Row("location", "PMC", book.key, f"https://pmc.ncbi.nlm.nih.gov/articles/{book.key}/"))
    linked = pointed_to(book)
    for location in [page, *linked]:
        known = _recognised(location) if location else None
        if known:
            add(Row("location", known[0], known[1], known[2]))
    for url in linked:
        add(Row("location", "links to", url, url))
    how, track = media.of_book(book)
    if how == "archive":
        rows.append(Row("play", "play", "the item's files, in order", page, "Internet Archive"))
    elif track is not None:
        kind = "video" if track.video else "audio"
        rows.append(Row("play", "play", track.title or track.url, track.url, kind + (" · besides the text" if how == "linked" else "")))
    if facts.saved is not None:
        detail = _size(facts.size) + (f" · {facts.paragraphs:,} paragraphs" if facts.paragraphs else "")
        rows.append(Row("read", "saved copy", _where(facts.saved), str(facts.saved), detail))
    for url in facts.outbound[:MAX_LINKS]:
        add(Row("location", "in the text", url, url))
    if len(facts.outbound) > MAX_LINKS:
        rows.append(Row("links", "", f"+{len(facts.outbound) - MAX_LINKS} more: enter lists them all", italic=True))
    return rows


def _quote(item: Annotation) -> str:
    return " ".join((item.quote or item.note).split())


def note_rows(facts: Facts) -> list[Row]:
    rows: list[Row] = []
    if facts.note is not None:
        rows.append(Row("note", "note", _where(facts.note, facts.vault), str(facts.note)))
    elif facts.looked:
        rows.append(Row("note", "note", "none yet: enter starts one", italic=True))
    items = facts.highlights
    if items:
        counts: dict[str, int] = {}
        for item in items:
            if item.quote:
                counts[item.colour] = counts.get(item.colour, 0) + 1
        order = {colour: index for index, colour in enumerate(COLOURS)}  # as the reader numbers them, 1–4
        words = [f"{counts[colour]} {colour}" for colour in sorted(counts, key=lambda colour: order.get(colour, len(order)))]
        written = sum(1 for item in items if item.note)
        quotes = "\n\n".join(f"{_quote(item)} (¶{item.paragraph + 1})" for item in items)
        rows.append(Row("highlights", "highlights", " · ".join(words) or "notes only", quotes,
                        f"{written} with notes" if written else "", paragraph=items[0].paragraph))
        for item in items[:MAX_HIGHLIGHTS]:
            note = " ".join(item.note.split()) if item.quote and item.note else ""
            rows.append(Row("highlight", f"¶{item.paragraph + 1}", _quote(item), _quote(item), note,
                            paragraph=item.paragraph, colour=item.colour if item.quote else "", italic=not item.quote))
        if len(items) > MAX_HIGHLIGHTS:
            rows.append(Row("highlights", "", f"+{len(items) - MAX_HIGHLIGHTS} more: m in the reader lists them all",
                            paragraph=items[MAX_HIGHLIGHTS].paragraph, italic=True))
    labels = {"notebook": "notebook", "chat": "AI chat", "blog": "blog"}
    for kind, label in labels.items():
        for mention in (one for one in facts.mentions if one.kind == kind):
            rows.append(Row(kind, label, mention.title, str(mention.path), mention.excerpt, line=mention.line))
        if facts.more.get(kind):
            rows.append(Row("none", "", f"+{facts.more[kind]} more {label} notes", italic=True))
    if not facts.looked:
        rows.append(Row("none", "", "looking in the notebook and the blog…", italic=True))
    return rows


def reading_rows(facts: Facts) -> list[Row]:
    rows: list[Row] = []
    if facts.on_shelf:
        rows.append(Row("shelf", "shelf", f"on your shelf since {facts.shelved[:10]}", detail="a takes it off"))
    else:
        rows.append(Row("shelf", "shelf", "not on your shelf", detail="a adds it"))
    if facts.opened or facts.position:
        place = f"¶{facts.position + 1}"
        if facts.paragraphs:
            place += f" of {facts.paragraphs:,} · {min(100, 100 * (facts.position + 1) // facts.paragraphs)} %"
        detail = [f"last opened {_when(facts.opened)}"] if facts.opened else []
        if facts.days > 1:
            detail.append(f"read on {facts.days} days")
        rows.append(Row("read", "place", place, place, " · ".join(detail), paragraph=facts.position))
    else:
        rows.append(Row("read", "place", "not opened yet"))
    if facts.tab:
        rows.append(Row("read", "tab", "open in a tab", detail=f"rabbit hole {facts.hole}" if facts.hole else ""))
    if facts.hole_path is not None:
        rows.append(Row("hole", "rabbit hole", facts.hole, str(facts.hole_path)))
    if facts.key:
        where = "Zotero's key" if facts.zotero else "in references.bib"
        rows.append(Row("cite", "cite", f"[@{facts.key}]", f"[@{facts.key}]", where))
    elif facts.looked:
        rows.append(Row("cite", "cite", "BibTeX: enter shows it", italic=True))
    return rows


def sections(facts: Facts) -> list[Section]:
    """The sections that have something to show."""
    found = []
    for title, make in (("Links", link_rows), ("Notes", note_rows), ("Reading", reading_rows)):
        try:
            rows = make(facts)
        except Exception:  # noqa: BLE001 - a section that fails is left out
            rows = []
        if rows:
            found.append(Section(title, rows))
    return found


def line(row: Row) -> Text:
    """A row as the list shows it."""
    from lectern.bookview import HIGHLIGHT_STYLES

    out = Text("  ")
    out.append(f"{row.label:<{LABEL_WIDTH - 1}} ", style="dim")
    if row.colour:
        out.append("  ", style=HIGHLIGHT_STYLES.get(row.colour, ""))
        out.append(" ")
    out.append(row.value, style="italic" if row.italic else "")
    if row.detail:
        out.append(f"  {row.detail}", style="dim")
    return out


# -- outside the app -----------------------------------------------------------------


def reveal(path: Path) -> None:
    """Show a file in the Finder, or its folder in the file manager."""
    if sys.platform == "darwin":
        subprocess.run(
            ["open", "-R", str(path)], check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=15,
        )
    else:
        notes.open_url((path if path.is_dir() else path.parent).as_uri())


# -- the screen ------------------------------------------------------------------------


class InfoScreen(ModalScreen[None]):
    """Everything known of one text, each line to act on."""

    BINDINGS: ClassVar = [
        Binding("escape,q,i", "dismiss", "Close"),
        Binding("enter", "open", "Open", priority=True),
        Binding("o", "outside", "Browser · Obsidian · Finder"),
        Binding("y", "copy", "Copy"),
        Binding("a", "shelve", "Shelf"),
        Binding("j", "move(1)", "Down", show=False),
        Binding("k", "move(-1)", "Up", show=False),
    ]

    DEFAULT_CSS = """
    InfoScreen { align: center middle; }
    InfoScreen > #info {
        width: 100; max-width: 95%; height: auto; max-height: 90%;
        border: round $primary; background: $surface; padding: 0 1;
        border-subtitle-color: $text-muted;
    }
    InfoScreen #info-head { height: auto; padding: 0 1; }
    InfoScreen #info-tags { height: auto; max-height: 2; padding: 0 1; color: $text-muted; text-style: italic; }
    InfoScreen #info-rows {
        height: auto; max-height: 100%; margin-top: 1; border: none; background: $surface;
        text-wrap: nowrap; text-overflow: ellipsis;
    }
    InfoScreen #info-rows > .option-list--option-disabled { color: $text-muted; }
    """

    def __init__(self, book: Book) -> None:
        super().__init__()
        self.book = book
        self.facts = Facts(book)
        self.rows: list[Row | None] = []  # None for a heading

    def compose(self) -> ComposeResult:
        with Vertical(id="info") as box:
            box.border_subtitle = HINT
            yield Static(header(self.book), id="info-head", markup=False)
            labels = tags(self.book)
            if labels:
                yield Static("  ·  ".join(labels)[:400], id="info-tags", markup=False)
            yield OptionList(id="info-rows")
        yield Footer()

    def on_mount(self) -> None:
        app = self.app
        try:
            self.facts = recorded(app.conn, self.book, getattr(app, "workspace", None))  # type: ignore[attr-defined]
        except sqlite3.Error:
            self.facts = Facts(self.book)
        self._draw()
        self.query_one(OptionList).focus()
        self.gather()

    @work(thread=True, exclusive=True, group="info")
    def gather(self) -> None:
        """The note, the notes that mention the text, the saved copy: from the files."""
        app = self.app
        note = vault = folder = posts = None
        try:
            with closing(sqlite3.connect(app.db_path, timeout=5)) as conn:  # type: ignore[attr-defined]  # this thread's own
                conn.row_factory = sqlite3.Row
                store = notes.Notes(conn, Annotations(conn))
                vault = store.vault
                if vault is not None and not vault.is_dir():  # moved or unplugged: nothing of it
                    vault = None
                else:
                    # the folders as they are; making them is for writing
                    folder = paths.data_dir() / "notebook" if vault is None else vault / notebook.folder_name(store)
                    posts = paths.data_dir() / "blog" if vault is None else vault / blog.FOLDER
                    own = store.root() if vault is None else store.root() / store.folder
                    try:
                        if own.is_dir() or store._known(self.book) is not None:  # find makes the folder otherwise
                            note = store.find(self.book)
                    except (OSError, sqlite3.Error, ValueError):
                        note = None
        except (OSError, sqlite3.Error, ValueError):
            pass
        try:
            facts = look(self.facts, note, folder, posts, vault, notebook.zotero_key)
        except Exception:  # noqa: BLE001 - what the tables said stays
            facts = replace(self.facts, looked=True)
        app.call_from_thread(self._looked, facts)

    def _looked(self, facts: Facts) -> None:
        if not self.is_attached:
            return
        # the shelf may have changed meanwhile
        self.facts = replace(facts, on_shelf=self.facts.on_shelf, shelved=self.facts.shelved)
        self._draw()

    def _draw(self) -> None:
        listing = self.query_one(OptionList)
        wanted = self.current
        listing.clear_options()
        self.rows = []
        options: list[Option] = []
        accent = self.app.get_css_variables().get("accent", "")
        for section in sections(self.facts):
            options.append(Option(Text(section.title, style=f"bold {accent}".strip()), disabled=True))
            self.rows.append(None)
            for row in section.rows:
                options.append(Option(line(row), disabled=row.kind == "none"))
                self.rows.append(row)
        listing.add_options(options)
        place = next((index for index, row in enumerate(self.rows) if row is not None and row == wanted), None)
        if place is None:
            place = next((index for index, row in enumerate(self.rows) if row is not None and row.kind != "none"), None)
        if place is not None:
            listing.highlighted = place

    @property
    def current(self) -> Row | None:
        try:
            index = self.query_one(OptionList).highlighted
        except Exception:  # noqa: BLE001 - not composed yet
            return None
        return self.rows[index] if index is not None and 0 <= index < len(self.rows) else None

    # -- the keys ------------------------------------------------------------

    def action_move(self, step: int) -> None:
        listing = self.query_one(OptionList)
        if step > 0:
            listing.action_cursor_down()
        else:
            listing.action_cursor_up()

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.action_open()

    def _leave(self, then: Callable[[], object]) -> None:
        """Close, then act: what opens comes over the screen below."""
        app = self.app
        self.dismiss()
        app.call_later(then)

    def action_open(self) -> None:
        row = self.current
        if row is None or row.kind == "none":
            return
        if row.kind == "shelf":
            self.action_shelve()
            return
        app = self.app
        self._leave(lambda: self.act(row, app))

    def act(self, row: Row, app) -> None:
        """Do what enter on a row means. Runs once the screen is gone."""
        book = self.book
        kind = row.kind
        if kind == "read":
            app.open_book(book, row.paragraph if row.label == "place" else None)  # type: ignore[attr-defined]
        elif kind in ("highlight", "highlights"):
            app.open_book(book, row.paragraph)  # type: ignore[attr-defined]
        elif kind == "location":
            app.open_location(row.target)  # type: ignore[attr-defined]
        elif kind == "links":
            app.action_browser_links()  # type: ignore[attr-defined]
        elif kind == "play":
            if not app.play_book(book):  # type: ignore[attr-defined]
                app.notify(f"Nothing to play in {book.short_title}")
        elif kind == "note":
            self._edit_note(app)
        elif kind in ("notebook", "blog"):
            app.open_notebook(Path(row.target), row.line)  # type: ignore[attr-defined]
        elif kind == "chat":
            from lectern import assistantscreen

            assistantscreen.open_chat(app, Path(row.target))
        elif kind == "hole":
            app.pick_in_hole(Path(row.target))  # type: ignore[attr-defined]
        elif kind == "cite":
            app.cite_books([book], f"BibTeX for “{book.short_title}”")  # type: ignore[attr-defined]

    def _edit_note(self, app) -> None:
        """The text's note in the editor: beside the text in its reader, else full width."""
        from lectern.app import ReaderScreen

        screen = app.screen
        if isinstance(screen, ReaderScreen) and screen.book.id == self.book.id:
            screen.action_edit_notes()
            return
        try:
            app.notes.pull(self.book)  # type: ignore[attr-defined]
            path = app.notes.push(self.book, create=True)  # type: ignore[attr-defined]
        except (OSError, UnicodeDecodeError) as exc:
            app.notify(f"Could not write the note file: {exc}", severity="error", timeout=8)
            return
        app.keep(self.book)  # type: ignore[attr-defined]  # a text with a note stays, as from the reader
        if path is not None:
            app.open_notebook(path)  # type: ignore[attr-defined]

    def action_outside(self) -> None:
        """The row outside booky: an address in the browser, a note in Obsidian, a file in the Finder."""
        row = self.current
        if row is None:
            return
        app = self.app
        target = row.target
        if row.kind in ("highlight", "highlights"):
            target = str(self.facts.note) if self.facts.note else ""
        elif row.kind == "hole" and target:
            target = str(notebook.index(Path(target)))
        elif row.kind in ("shelf", "cite", "none", "links") or (row.kind == "read" and row.label in ("place", "tab")):
            target = ""
        if not target:
            app.notify("Nothing to open outside booky on this line")
            return
        try:
            if target.startswith(("http://", "https://")):
                app._send_url(target)  # type: ignore[attr-defined]
            elif "://" in target:  # file://, zotero://, imap://: the desktop knows
                notes.open_url(target)
            else:
                path = Path(target)
                vault = self.facts.vault
                if path.suffix == ".md" and vault is not None and path.is_relative_to(vault):
                    notes.open_url(notes.obsidian_url(path))
                else:
                    reveal(path)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            app.notify(f"Could not open it: {exc}", severity="error", timeout=8)

    def action_copy(self) -> None:
        row = self.current
        if row is None:
            return
        value = row.target or " ".join(part for part in (row.value, row.detail) if part)
        self.app.copy_to_clipboard(value)
        shown = " ".join(value.split())
        self.app.notify(f"Copied {shown[:60]}{'…' if len(shown) > 60 else ''}", timeout=3)

    def action_shelve(self) -> None:
        app = self.app
        book = self.book
        if app.shelf.contains(book.id):  # type: ignore[attr-defined]
            app.shelf.remove(book.id)  # type: ignore[attr-defined]  # the saved copy stays
            app.notify(f"Took “{book.short_title}” off your shelf")
        else:
            app.add_to_shelf(book)  # type: ignore[attr-defined]
        try:
            fresh = recorded(app.conn, book)  # type: ignore[attr-defined]
        except sqlite3.Error:
            return
        self.facts = replace(self.facts, on_shelf=fresh.on_shelf, shelved=fresh.shelved)
        self._draw()
