"""Textual application: screens and widgets."""

from __future__ import annotations

import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widgets import (
    Footer,
    Header,
    Input,
    Label,
    LoadingIndicator,
    OptionList,
    ProgressBar,
    Static,
    Tab,
    TabbedContent,
    TabPane,
    Tabs,
)
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from gutenberg_tui import documents, editor, feeds, gutenberg, net, notes, paths, sources, text
from gutenberg_tui.annotations import COLOURS, Annotation, Annotations, reanchor
from gutenberg_tui.bookview import BookView
from gutenberg_tui.catalog import Book, Catalog, connect
from gutenberg_tui.notespanel import NotesPanel
from gutenberg_tui.shelf import Shelf

CATALOG_MAX_AGE = timedelta(days=7)


# --------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------


class BookList(OptionList):
    """An OptionList of books, one line per book."""

    DEFAULT_CSS = """
    BookList { text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.books: list[Book] = []

    def set_books(self, books: list[Book], extra: dict[int, str] | None = None, show_source: bool = False) -> None:
        self.books = books
        self.clear_options()
        options = []
        for book in books:
            prompt = Text(book.short_title)
            if book.authors:
                prompt.append(f" — {book.authors}", style="dim")
            if book.source in (*sources.WIKIS, "hn", "openalex") and book.subjects:
                prompt.append(f" — {book.subjects}", style="dim")
            if show_source and book.source != sources.GUTENBERG:
                prompt.append(f"  {sources.NAMES.get(book.source, book.source)}", style="cyan")
            prompt.append(f"  {book.language}", style="italic dim")
            if extra and book.id in extra:
                prompt.append(f"  {extra[book.id]}", style="bold green")
            options.append(Option(prompt, id=str(book.id)))
        self.add_options(options)
        if books:
            self.highlighted = 0

    @property
    def current(self) -> Book | None:
        if self.highlighted is None or not self.books:
            return None
        return self.books[self.highlighted]


# --------------------------------------------------------------------------
# Modal screens
# --------------------------------------------------------------------------


class InfoScreen(ModalScreen[None]):
    """Details of a single book."""

    BINDINGS = [Binding("escape,q,i", "dismiss", "Close")]

    DEFAULT_CSS = """
    InfoScreen { align: center middle; }
    InfoScreen > VerticalScroll {
        width: 80; max-width: 95%; height: auto; max-height: 90%;
        border: round $primary; background: $surface; padding: 1 2;
    }
    InfoScreen .title { text-style: bold; }
    InfoScreen .hint { color: $text-muted; margin-top: 1; }
    """

    def __init__(self, book: Book, on_shelf: bool) -> None:
        super().__init__()
        self.book = book
        self.on_shelf = on_shelf

    def compose(self) -> ComposeResult:
        b = self.book
        rows = [
            ("Source", sources.NAMES.get(b.source, b.source)),
            ("Author", b.authors or "—"),
            ("Language", b.language or "—"),
            ("Issued", b.issued or "—"),
            ("Subjects", b.subjects.replace("; ", "\n") or "—"),
            ("Bookshelves", b.bookshelves.replace("; ", "\n") or "—"),
            ("URL", b.url),
            ("On shelf", "yes" if self.on_shelf else "no"),
        ]
        with VerticalScroll():
            yield Static(b.title, classes="title", markup=False)
            for name, value in rows:
                yield Static(Text.assemble((f"{name}: ", "bold"), value))
            yield Static("esc to close", classes="hint")


class CatalogScreen(ModalScreen[bool]):
    """Downloads and indexes the catalogue with a progress bar."""

    BINDINGS = [Binding("escape", "dismiss(False)", "Continue in background")]

    DEFAULT_CSS = """
    CatalogScreen { align: center middle; }
    CatalogScreen > Vertical {
        width: 60; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    CatalogScreen Label { margin-bottom: 1; }
    CatalogScreen .hint { color: $text-muted; margin-top: 1; }
    """

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Downloading the Project Gutenberg catalogue…", id="status")
            yield ProgressBar(total=None, show_eta=False, id="progress")
            yield Static("esc to continue in the background", classes="hint")

    def on_mount(self) -> None:
        self.download()

    @work(thread=True, exclusive=True)
    def download(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)

        def progress(done: int, total: int | None) -> None:
            if total:
                app.call_from_thread(self._set_progress, 100 * done / total)

        try:
            count = app.refresh_catalog(progress, status=lambda s: app.call_from_thread(self._set_status, s))
        except Exception as exc:  # network / parse errors
            app.call_from_thread(app.notify, f"Catalogue download failed: {net.describe(exc)}", severity="error", timeout=10)
            app.call_from_thread(self._finish, False)
            return
        app.call_from_thread(app.notify, f"Catalogue ready: {count:,} books")
        app.call_from_thread(self._finish, True)

    # The user may have closed the screen while the download runs.

    def _set_progress(self, percent: float) -> None:
        if self.is_attached:
            self.query_one(ProgressBar).update(total=100, progress=percent)

    def _set_status(self, value: str) -> None:
        if self.is_attached:
            self.query_one("#status", Label).update(value)

    def _finish(self, ok: bool) -> None:
        if self.is_current:
            self.dismiss(ok)
        elif ok:
            self.app._after_catalog(ok)  # type: ignore[attr-defined]


class LanguageScreen(ModalScreen[str | None]):
    """Asks for the language edition of the wikis."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    DEFAULT_CSS = """
    LanguageScreen { align: center middle; }
    LanguageScreen > Vertical {
        width: 60; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    """

    def __init__(self, language: str) -> None:
        super().__init__()
        self.language = language

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Wiki language code (en, fr, de, it, simple, …)")
            yield Input(self.language, id="language")

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        code = event.value.strip().lower()
        if sources.valid_language(code):
            self.dismiss(code)
        else:
            self.notify(f"“{code}” is not a language code", severity="warning")


# --------------------------------------------------------------------------
# Screens
# --------------------------------------------------------------------------


class BookActions:
    """Bindings and actions shared by screens that show a BookList."""

    BINDINGS = [
        Binding("enter", "open", "Read"),
        Binding("a", "shelve", "Add to shelf"),
        Binding("i", "info", "Info"),
    ]

    def current_book(self) -> Book | None:  # pragma: no cover - overridden
        raise NotImplementedError

    def action_open(self) -> None:
        book = self.current_book()
        if book:
            self.app.open_book(book)  # type: ignore[attr-defined]

    def action_shelve(self) -> None:
        book = self.current_book()
        if book:
            self.app.add_to_shelf(book)  # type: ignore[attr-defined]

    def action_info(self) -> None:
        book = self.current_book()
        if book:
            self.app.show_info(book)  # type: ignore[attr-defined]


class SettingsScreen(ModalScreen[bool]):
    """Where the notes are kept."""

    BINDINGS = [Binding("escape", "dismiss(False)", "Cancel")]

    DEFAULT_CSS = """
    SettingsScreen { align: center middle; }
    SettingsScreen > Vertical {
        width: 84; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    SettingsScreen OptionList { height: auto; max-height: 8; }
    SettingsScreen .hint { color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        app = self.app
        assert isinstance(app, GutenbergApp)
        self.vaults = notes.detect_vaults()
        vault = app.notes.vault
        with Vertical():
            yield Label("Obsidian vault for notes (empty: keep them in the data directory)")
            yield Input(str(vault or ""), placeholder="~/path/to/vault", id="vault")
            if self.vaults:
                yield Label("Found on this computer (enter to fill in):", classes="hint")
                yield OptionList(*(Option(Text(str(path))) for path in self.vaults), id="vaults")
            yield Label("Folder inside the vault")
            yield Input(app.notes.folder, id="folder")
            yield Static("enter in a field saves, esc cancels", classes="hint")

    @on(OptionList.OptionSelected, "#vaults")
    def _on_vault(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.query_one("#vault", Input).value = str(self.vaults[event.option_index])
        self.query_one("#folder", Input).focus()

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        app = self.app
        assert isinstance(app, GutenbergApp)
        vault = self.query_one("#vault", Input).value.strip()
        try:
            app.notes.configure(Path(vault) if vault else None, self.query_one("#folder", Input).value)
        except (ValueError, OSError) as exc:
            app.notify(str(exc), severity="error")
            return
        app.notify(f"Notes are kept in {vault or 'the data directory'}")
        self.dismiss(True)


class OpenScreen(ModalScreen[str | None]):
    """Asks for an address to read."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    DEFAULT_CSS = """
    OpenScreen { align: center middle; }
    OpenScreen > Vertical {
        width: 80; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    """

    def __init__(self, prompt: str) -> None:
        super().__init__()
        self.prompt = prompt

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.prompt)
            yield Input(placeholder="https://…", id="address")

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value.strip() or None)


class FeedsScreen(Screen):
    """Manages feed subscriptions."""

    TITLE = "Feeds"

    BINDINGS = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("a", "add", "Add feed"),
        Binding("d", "delete", "Unsubscribe"),
    ]

    DEFAULT_CSS = """
    FeedsScreen OptionList { height: 1fr; margin: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def compose(self) -> ComposeResult:
        yield Header()
        yield OptionList(id="feeds")
        yield Footer()

    def on_mount(self) -> None:
        self.reload()
        self.query_one(OptionList).focus()

    def reload(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        self.feeds = app.feeds.list()
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options([Option(Text.assemble(f.title, (f"  {f.url}", "dim"))) for f in self.feeds])
        if self.feeds:
            options.highlighted = 0
        self.sub_title = f"{len(self.feeds)} subscriptions" if self.feeds else "press a to add a feed"

    def action_add(self) -> None:
        def done(url: str | None) -> None:
            if url:
                self.sub_title = "looking for a feed…"
                self.subscribe(url)

        self.app.push_screen(OpenScreen("Address of a feed, or of a site that has one"), done)

    @work(thread=True, exclusive=True)
    def subscribe(self, url: str) -> None:
        try:
            feed = feeds.subscribe(sources.normalise_url(url))
        except Exception as exc:
            self.app.call_from_thread(self._subscribed, None, net.describe(exc))
        else:
            self.app.call_from_thread(self._subscribed, feed, "")

    def _subscribed(self, feed: feeds.Feed | None, error: str) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        if feed:
            app.feeds.add(feed)
            app.notify(f"Subscribed to “{feed.title}”")
        else:
            app.notify(f"Could not subscribe: {error}", severity="error", timeout=8)
        if self.is_attached:
            self.reload()

    def action_delete(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        index = self.query_one(OptionList).highlighted
        if index is not None and self.feeds:
            app.feeds.remove(self.feeds[index].url)
            self.reload()


class MainScreen(BookActions, Screen):
    TITLE = "Gutenberg"

    BINDINGS = [
        Binding("slash", "search", "Search"),
        Binding("ctrl+t", "next_source", "Next source", priority=True),
        Binding("t", "next_source", "Next source", show=False),
        Binding("T", "previous_source", "Previous source", show=False),
        Binding("ctrl+o", "open_location", "Open URL/DOI", priority=True),
        Binding("o", "open_location", "Open URL/DOI", show=False),
        Binding("f", "feeds", "Feeds"),
        Binding("comma", "app.settings", "Settings"),
        Binding("l", "language", "Wiki language"),
        Binding("b", "browse", "Browse"),
        Binding("s", "shelf", "Shelf"),
        Binding("r", "refresh", "Refresh catalogue"),
        Binding("q", "app.quit", "Quit"),
    ]

    DEFAULT_CSS = """
    MainScreen Input { margin: 0 1; }
    MainScreen BookList { height: 1fr; margin: 0 1; }
    """

    SEARCH_DELAY = 0.15
    SWITCH_DELAY = 0.6

    def __init__(self) -> None:
        super().__init__()
        self.source = sources.GUTENBERG
        self._timer: Timer | None = None
        self._feeds: list[feeds.Feed] = []
        self._request = 0  # number of the latest search; older answers are dropped

    def compose(self) -> ComposeResult:
        yield Header()
        tabs = Tabs(*(Tab(name, id=source) for source, name in sources.SEARCHABLE.items()), id="sources")
        tabs.can_focus = False
        yield tabs
        yield Input(placeholder="Search… (↓ for results, ctrl+t for next source)", id="query")
        yield BookList(id="results")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        self.refresh_results()

    def current_book(self) -> Book | None:
        return self.query_one(BookList).current

    def refresh_results(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        self._stop_timer()
        self._request += 1
        query = self.query_one(Input).value
        if self.source != sources.GUTENBERG:
            name = sources.NAMES[self.source]
            if self.source in sources.WIKIS:
                name += f" ({app.wiki_language})"
            if not query.strip() and self.source not in sources.ALWAYS_LISTED:
                self.query_one(BookList).set_books([])
                self.sub_title = f"{name} — type a query and press enter"
                return
            subscriptions = app.feeds.list()
            if self.source == sources.FEEDS and not subscriptions:
                self.query_one(BookList).set_books([])
                self.sub_title = f"{name} — no subscriptions yet; press f in the list to add one"
                return
            self.sub_title = f"{name} — searching…" if query.strip() else f"{name} — loading…"
            self.search_online(self._request, self.source, query, app.wiki_language, subscriptions, name)
            return
        books = app.catalog.search(query)
        self.query_one(BookList).set_books(books)
        self.sub_title = f"{len(books)} results" if query.strip() else f"{app.catalog.count():,} books — newest first"

    @work(thread=True, exclusive=True, group="search")
    def search_online(self, request: int, source: str, query: str, language: str, subscriptions: list[feeds.Feed], name: str) -> None:
        worker = get_current_worker()

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        def warn(message: str) -> None:
            self.app.call_from_thread(self.app.notify, message, severity="warning", timeout=8)

        try:
            books = sources.search(source, query, language, tick, subscriptions, warn)
        except net.Cancelled:
            return
        except Exception as exc:
            self.app.call_from_thread(self._show_online, request, [], f"{name} — search failed: {net.describe(exc)}")
            return
        more = "+" if len(books) >= sources.SEARCH_LIMIT else ""
        self.app.call_from_thread(self._show_online, request, books, f"{name} — {len(books)}{more} results")

    def _show_online(self, request: int, books: list[Book], status: str) -> None:
        if request == self._request and self.is_attached:
            self.query_one(BookList).set_books(books)
            self.sub_title = status

    def _stop_timer(self) -> None:
        if self._timer:
            self._timer.stop()
            self._timer = None

    @on(Input.Changed, "#query")
    def _on_changed(self) -> None:
        self._stop_timer()
        self._request += 1  # answers to the previous query are now stale
        if self.source == sources.GUTENBERG:
            self._timer = self.set_timer(self.SEARCH_DELAY, self.refresh_results, name="search")
        else:  # be gentle with other people's servers: search on enter only
            self.sub_title = f"{sources.NAMES[self.source]} — press enter to search"

    @on(Input.Submitted, "#query")
    def _on_submitted(self) -> None:
        if self._timer or self.source != sources.GUTENBERG:
            self.refresh_results()
        self.query_one(BookList).focus()

    @on(Tabs.TabActivated, "#sources")
    def _on_source(self, event: Tabs.TabActivated) -> None:
        if event.tab.id and event.tab.id != self.source:
            self.source = event.tab.id
            self.query_one(BookList).set_books([])
            self._stop_timer()
            self._request += 1
            online = self.source != sources.GUTENBERG and (
                self.query_one(Input).value.strip() or self.source in sources.ALWAYS_LISTED
            )
            if online:  # the user may be cycling past this source
                self.sub_title = sources.NAMES[self.source]
                self._timer = self.set_timer(self.SWITCH_DELAY, self.refresh_results, name="search")
            else:
                self.refresh_results()

    def action_next_source(self) -> None:
        self.query_one(Tabs).action_next_tab()

    def action_previous_source(self) -> None:
        self.query_one(Tabs).action_previous_tab()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # Priority bindings would otherwise also fire below a modal dialog.
        if action in ("open_location", "next_source"):
            return self.is_current
        return True

    def action_open_location(self) -> None:
        def done(value: str | None) -> None:
            if value:
                self.app.open_location(value)  # type: ignore[attr-defined]

        self.app.push_screen(OpenScreen("Read a web page, PDF, EPUB, DOI or arXiv number"), done)

    def action_feeds(self) -> None:
        self.app.push_screen(FeedsScreen())

    def on_screen_resume(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        current = app.feeds.list()
        if current != self._feeds and self.source == sources.FEEDS:
            self.refresh_results()
        self._feeds = current

    def action_language(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)

        def done(code: str | None) -> None:
            if code and code != app.wiki_language:
                app.wiki_language = code
                if self.source in sources.WIKIS:
                    self.query_one(BookList).set_books([])
                    self.refresh_results()

        app.push_screen(LanguageScreen(app.wiki_language), done)

    def on_key(self, event) -> None:
        if event.key == "down" and self.query_one(Input).has_focus:
            self.query_one(BookList).focus()
            event.stop()
        elif event.key == "escape" and self.query_one(Input).has_focus:
            self.query_one(BookList).focus()
            event.stop()

    @on(OptionList.OptionSelected)
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_open()

    def action_search(self) -> None:
        inp = self.query_one(Input)
        inp.focus()
        inp.select_all()

    def action_browse(self) -> None:
        self.app.push_screen(BrowseScreen())

    def action_shelf(self) -> None:
        self.app.push_screen(ShelfScreen())

    def action_refresh(self) -> None:
        self.app.push_screen(CatalogScreen(), self.app._after_catalog)  # type: ignore[attr-defined]


class BrowseScreen(BookActions, Screen):
    TITLE = "Browse"

    BINDINGS = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("t", "toggle_tab", "Bookshelves/Languages"),
        Binding("tab", "focus_next", "Next pane", show=False),
    ]

    DEFAULT_CSS = """
    BrowseScreen OptionList { text-wrap: nowrap; text-overflow: ellipsis; }
    BrowseScreen Horizontal { height: 1fr; }
    BrowseScreen TabbedContent { width: 40; }
    BrowseScreen #categories-shelves, BrowseScreen #categories-langs { height: 1fr; }
    BrowseScreen BookList { width: 1fr; height: 1fr; }
    """

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal():
            with TabbedContent():
                with TabPane("Bookshelves", id="shelves"):
                    yield OptionList(id="categories-shelves")
                with TabPane("Languages", id="langs"):
                    yield OptionList(id="categories-langs")
            yield BookList(id="results")
        yield Footer()

    def on_mount(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        shelves = self.query_one("#categories-shelves", OptionList)
        shelves.add_options(
            [Option(Text.assemble(name, (f"  {count:,}", "dim")), id=f"s:{name}") for name, count in app.catalog.bookshelves()]
        )
        langs = self.query_one("#categories-langs", OptionList)
        langs.add_options(
            [Option(Text.assemble(code, (f"  {count:,}", "dim")), id=f"l:{code}") for code, count in app.catalog.languages()]
        )
        shelves.focus()

    def current_book(self) -> Book | None:
        return self.query_one(BookList).current

    @on(OptionList.OptionHighlighted, "#categories-shelves, #categories-langs")
    def _on_category(self, event: OptionList.OptionHighlighted) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        option_id = event.option.id or ""
        kind, _, name = option_id.partition(":")
        books = app.catalog.by_bookshelf(name) if kind == "s" else app.catalog.by_language(name)
        self.query_one(BookList).set_books(books)
        more = "+" if len(books) >= app.catalog.BROWSE_LIMIT else ""
        self.sub_title = f"{name} — {len(books):,}{more} books"

    @on(OptionList.OptionSelected, "#categories-shelves, #categories-langs")
    def _on_category_selected(self, event: OptionList.OptionSelected) -> None:
        self.query_one(BookList).focus()

    @on(OptionList.OptionSelected, "#results")
    def _on_book_selected(self) -> None:
        self.action_open()

    def action_focus_next(self) -> None:
        self.focus_next()

    def action_toggle_tab(self) -> None:
        tabs = self.query_one(TabbedContent)
        tabs.active = "langs" if tabs.active == "shelves" else "shelves"
        self.query_one(f"#categories-{tabs.active}", OptionList).focus()


class ShelfScreen(BookActions, Screen):
    TITLE = "My shelf"

    BINDINGS = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("d", "delete", "Remove"),
    ]

    DEFAULT_CSS = """
    ShelfScreen BookList { height: 1fr; margin: 0 1; }
    ShelfScreen .empty { padding: 2 4; color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        yield Header()
        yield BookList(id="results")
        yield Static("Your shelf is empty. Press a on a book to add it.", classes="empty", id="empty")
        yield Footer()

    def on_mount(self) -> None:
        self.reload()
        self.query_one(BookList).focus()

    def on_screen_resume(self) -> None:
        self.reload()

    def reload(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        entries = app.shelf.list()
        extra = {}
        for entry in entries:
            local = "saved" if paths.book_path(entry.book.id).exists() else "not downloaded"
            extra[entry.book.id] = f"[{local}]" + (f" ¶{entry.position}" if entry.position else "")
        self.query_one(BookList).set_books([e.book for e in entries], extra, show_source=True)
        self.query_one("#empty").display = not entries
        self.sub_title = f"{len(entries)} books"

    def current_book(self) -> Book | None:
        return self.query_one(BookList).current

    @on(OptionList.OptionSelected)
    def _on_selected(self) -> None:
        self.action_open()

    def action_delete(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        book = self.current_book()
        if not book:
            return
        app.shelf.remove(book.id)
        paths.book_path(book.id).unlink(missing_ok=True)
        app.notify(f"Removed “{book.short_title}” from shelf")
        self.reload()


class ReaderScreen(Screen):
    BINDINGS = [
        Binding("escape,q", "back", "Back"),
        Binding("slash", "search", "Search in book"),
        Binding("n", "next_match", "Next", show=False),
        Binding("N", "previous_match", "Previous", show=False),
        Binding("v", "select", "Select"),
        Binding("c", "comment", "Note"),
        Binding("m", "notes", "Notes panel"),
        Binding("e", "edit_notes", "Notes in editor"),
        Binding("E", "edit_text", "Text in editor", show=False),
        Binding("O", "obsidian", "Obsidian"),
        Binding("right_square_bracket", "next_highlight", "Next highlight", show=False),
        Binding("left_square_bracket", "previous_highlight", "Previous highlight", show=False),
        Binding("comma", "app.settings", "Settings", show=False),
        Binding("a", "shelve", "Add to shelf"),
        Binding("i", "info", "Info"),
        Binding("r", "reload", "Download again"),
        Binding("j", "line_down", "Down", show=False),
        Binding("k", "line_up", "Up", show=False),
        Binding("space", "page_down", "Page down", show=False),
        Binding("b", "page_up", "Page up", show=False),
        Binding("g", "top", "Top", show=False),
        Binding("G", "bottom", "Bottom", show=False),
    ]

    DEFAULT_CSS = """
    ReaderScreen #body { height: 1fr; }
    ReaderScreen #page { width: 1fr; height: 1fr; align-horizontal: center; }
    ReaderScreen #search { display: none; }
    ReaderScreen #search.visible { display: block; }
    ReaderScreen LoadingIndicator { height: 1fr; }
    """

    def __init__(self, book: Book) -> None:
        super().__init__()
        self.book = book
        self.title = book.short_title
        self.loaded = False
        self.view = BookView(id="view")
        self.highlights: list[Annotation] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with Vertical(id="page"):
                yield LoadingIndicator(id="loading")
                yield self.view
            yield NotesPanel(id="panel")
        yield Input(placeholder="Search in book… (enter: find, esc: close)", id="search")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(BookView).display = False
        self.load()

    @work(thread=True, exclusive=True)
    def load(self, force: bool = False) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        path = paths.book_path(self.book.id)
        last = [-1]

        worker = get_current_worker()

        def progress(done: int, total: int | None) -> None:
            if worker.is_cancelled:  # the user left the reader
                raise net.Cancelled
            percent = 100 * done // total if total else 0
            if percent != last[0]:
                last[0] = percent
                app.call_from_thread(self._set_subtitle, f"downloading… {percent}%" if total else "downloading…")

        try:
            if force or not path.exists():
                app.call_from_thread(self._set_subtitle, "downloading…")
                sources.fetch(self.book, path, progress)
            raw = gutenberg.read_book(path)
        except net.Cancelled:
            return
        except net.BookNotAvailable:
            app.call_from_thread(self._fail, f"“{self.book.short_title}” has no plain-text edition")
            return
        except Exception as exc:
            app.call_from_thread(self._fail, f"Could not load “{self.book.short_title}”: {net.describe(exc)}")
            return
        paras = text.paragraphs(text.strip_boilerplate(raw))
        app.call_from_thread(self._show, paras)

    def _set_subtitle(self, value: str) -> None:
        self.sub_title = value

    def _fail(self, message: str) -> None:
        self.app.notify(message, severity="error", timeout=8)
        if self.loaded:  # downloading again failed: keep what we have
            self._update_status()
        elif self.is_current:  # the user may have left already
            self.app.pop_screen()

    def _show(self, paras: list[str]) -> None:
        if not self.is_attached:
            return
        app = self.app
        assert isinstance(app, GutenbergApp)
        view = self.query_one(BookView)
        self.query_one(LoadingIndicator).display = False
        view.display = True
        top = view.top_paragraph if self.loaded else app.shelf.get_position(self.book.id)
        view.set_paragraphs(paras, top)
        if view.needle:
            view.matches = text.find(paras, view.needle)
            view.match_index = -1
        view.focus()
        if not self.loaded:
            self.loaded = True
            self.set_interval(2.0, self._save_position)
        self._pull_notes()
        self._update_status()

    def _update_status(self) -> None:
        view = self.query_one(BookView)
        if view.selecting:
            what = "passage" if view.anchor else "sentence"
            self.sub_title = f"SELECT {what} — v: anchor  enter/1-4: highlight  c: note  y: copy  esc: cancel"
            return
        status = f"{view.percent}%"
        if view.needle:
            if view.matches:
                status += f"  match {view.match_index + 1}/{len(view.matches)} for “{view.needle}”"
            else:
                status += f"  no matches for “{view.needle}”"
        self.sub_title = status

    @on(BookView.Scrolled)
    def _on_scrolled(self) -> None:
        self._update_status()

    def _save_position(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        if self.loaded and app.shelf.contains(self.book.id):
            app.shelf.set_position(self.book.id, self.view.top_paragraph)

    def on_screen_suspend(self) -> None:
        self._save_position()

    def on_unmount(self) -> None:
        self._save_position()

    # -- highlights and notes ----------------------------------------------

    @property
    def panel(self) -> NotesPanel:
        return self.query_one(NotesPanel)

    def _refresh_notes(self, select: int | None = None) -> None:
        """Show the annotations, finding their place again if the text changed."""
        app = self.app
        assert isinstance(app, GutenbergApp)
        shown: list[Annotation] = []
        lost: set[int] = set()
        items = app.annotations.list(self.book.id)
        for item in items:
            placed = reanchor(self.view.paras, item)
            if placed is None:
                lost.add(item.id)
                continue
            if placed != item:
                app.annotations.move(placed)
            shown.append(placed)
        self.highlights = shown
        self.view.set_highlights(shown)
        self.panel.set_items(app.annotations.list(self.book.id), lost, select)

    def _pull_notes(self) -> None:
        """Take over what was edited in the note file."""
        app = self.app
        assert isinstance(app, GutenbergApp)
        try:
            app.notes.pull(self.book)
        except (OSError, UnicodeDecodeError) as exc:
            app.notify(f"Could not read the note file: {exc}", severity="error", timeout=8)
        self._refresh_notes()

    def _change_notes(self, change: Callable[[Annotations], int | None]) -> int | None:
        """Change the annotations and the note file with them."""
        app = self.app
        assert isinstance(app, GutenbergApp)
        result = None
        try:
            app.notes.pull(self.book)
        except (OSError, UnicodeDecodeError) as exc:
            app.notify(f"Saved here, but the note file could not be read: {exc}", severity="error", timeout=8)
            result = change(app.annotations)
        else:
            result = change(app.annotations)
            try:
                app.notes.push(self.book)
            except (OSError, UnicodeDecodeError) as exc:
                app.notify(f"Saved here, but the note file could not be written: {exc}", severity="error", timeout=8)
        self._refresh_notes(select=result)
        return result

    def _annotate(self, start, end, quote: str, colour: str = COLOURS[0]) -> Annotation:
        app = self.app
        assert isinstance(app, GutenbergApp)
        app.keep(self.book)
        new = self._change_notes(lambda store: store.add(self.book.id, start, end, quote, colour))
        return next(item for item in app.annotations.list(self.book.id) if item.id == new)

    @on(BookView.SelectionChanged)
    def _on_selection(self) -> None:
        self._update_status()

    @on(BookView.Marked)
    def _on_marked(self, event: BookView.Marked) -> None:
        if event.action == "copy":
            self.app.copy_to_clipboard(event.quote)
            self.notify(f"Copied {len(event.quote):,} characters")
            return
        item = self._annotate(event.start, event.end, event.quote, event.colour)
        if event.action == "note":
            self.panel.edit(item)

    @on(NotesPanel.Jump)
    def _on_jump(self, event: NotesPanel.Jump) -> None:
        item = reanchor(self.view.paras, event.item)
        if item is None:
            self.notify("This passage is no longer in the text", severity="warning")
        else:
            self.view.scroll_to_position((item.paragraph, item.start))

    @on(NotesPanel.NoteChanged)
    def _on_note_changed(self, event: NotesPanel.NoteChanged) -> None:
        self._save_note(event.item, event.note)

    def _save_note(self, item: Annotation, note: str) -> None:
        def change(store: Annotations) -> int | None:
            if not notes.clean_note(note) and not item.quote:
                store.remove(item.id)  # an empty note about a paragraph is nothing
                return None
            store.set_note(item.id, notes.clean_note(note))
            return item.id

        self._change_notes(change)

    @on(NotesPanel.DeleteRequested)
    def _on_delete(self, event: NotesPanel.DeleteRequested) -> None:
        if isinstance(event, NotesPanel.RecolourRequested):
            return
        self._change_notes(lambda store: store.remove(event.item.id))

    @on(NotesPanel.RecolourRequested)
    def _on_recolour(self, event: NotesPanel.RecolourRequested) -> None:
        item = event.item
        following = COLOURS[(COLOURS.index(item.colour) + 1) % len(COLOURS)] if item.colour in COLOURS else COLOURS[0]
        self._change_notes(lambda store: store.set_colour(item.id, following))

    @on(NotesPanel.Left)
    def _on_left(self) -> None:
        self.view.focus()

    def action_select(self) -> None:
        if self.loaded:
            self.view.focus()
            self.view.start_selecting()

    def action_comment(self) -> None:
        """Write a note about the paragraph at the top of the page."""
        if self.loaded and self.view.paras:
            top = (self.view.top_paragraph, 0)
            self.panel.edit(self._annotate(top, top, ""))

    def action_notes(self) -> None:
        if not self.panel.shown:
            self.panel.show()
        elif self.panel.has_focus_within:
            self.panel.hide()
            self.view.focus()
        else:
            self.panel.show()

    def _step_highlight(self, step: int) -> None:
        marks = sorted((item.paragraph, item.start) for item in self.highlights)
        if not marks or not self.view.lines:
            self.notify("No highlights or notes yet")
            return
        # jumps leave three lines of context above the passage
        here = int(self.view.scroll_offset.y) + 3
        places = [(self.view._line_of(mark), mark) for mark in marks]
        if step > 0:
            target = next((mark for y, mark in places if y > here), None)
        else:
            target = next((mark for y, mark in reversed(places) if y < here), None)
        if target:
            self.view.scroll_to_position(target)

    def action_next_highlight(self) -> None:
        self._step_highlight(1)

    def action_previous_highlight(self) -> None:
        self._step_highlight(-1)

    def _note_file(self) -> Path | None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        try:
            app.notes.pull(self.book)
            path = app.notes.push(self.book, create=True)
        except (OSError, UnicodeDecodeError) as exc:
            app.notify(f"Could not write the note file: {exc}", severity="error", timeout=8)
            return None
        app.keep(self.book)
        return path

    def action_edit_notes(self) -> None:
        if not self.loaded:
            return
        path = self._note_file()
        if path:
            self.app.edit_file(path)  # type: ignore[attr-defined]
            self._pull_notes()

    def action_edit_text(self) -> None:
        if not self.loaded:
            return
        path = paths.book_path(self.book.id)
        top = self.view.top_paragraph
        raw = gutenberg.read_book(path)
        line = editor.line_of_paragraph(raw, self.view.paras[top], top / len(self.view.paras)) if self.view.paras else 1
        self.app.edit_file(path, line, readonly=True)  # type: ignore[attr-defined]

    def action_obsidian(self) -> None:
        app = self.app
        assert isinstance(app, GutenbergApp)
        if not self.loaded:
            return
        if app.notes.vault is None:
            app.notify("Choose an Obsidian vault first, then press O again")
            app.action_settings()
            return
        path = self._note_file()
        if path:
            try:
                notes.open_url(notes.obsidian_url(path))
            except (OSError, subprocess.SubprocessError) as exc:
                app.notify(f"Could not open Obsidian: {exc}", severity="error", timeout=8)

    def on_screen_resume(self) -> None:
        if self.loaded:
            self._pull_notes()

    def app_focused(self) -> None:
        if self.loaded and not self.panel.editing:
            self._pull_notes()  # perhaps edited in Obsidian meanwhile

    # -- actions -----------------------------------------------------------

    def action_back(self) -> None:
        search = self.query_one("#search", Input)
        if search.has_focus:
            self._hide_search()
        else:
            unsaved = self.panel.unsaved()
            if unsaved:
                self._save_note(*unsaved)
            self.app.pop_screen()

    def action_reload(self) -> None:
        if self.loaded:
            self.load(force=True)

    def action_search(self) -> None:
        search = self.query_one("#search", Input)
        search.add_class("visible")
        search.focus()
        search.select_all()

    def _hide_search(self) -> None:
        self.query_one("#search", Input).remove_class("visible")
        self.query_one(BookView).focus()

    @on(Input.Submitted, "#search")
    def _on_search(self, event: Input.Submitted) -> None:
        view = self.query_one(BookView)
        count = view.set_needle(event.value)
        self._hide_search()
        self._update_status()
        if event.value.strip() and not count:
            self.notify(f"No matches for “{event.value.strip()}”", severity="warning")

    def action_next_match(self) -> None:
        self.query_one(BookView).next_match()
        self._update_status()

    def action_previous_match(self) -> None:
        self.query_one(BookView).previous_match()
        self._update_status()

    def action_shelve(self) -> None:
        self.app.add_to_shelf(self.book)  # type: ignore[attr-defined]
        self._save_position()

    def action_info(self) -> None:
        self.app.show_info(self.book)  # type: ignore[attr-defined]

    def action_line_down(self) -> None:
        self.query_one(BookView).scroll_relative(y=1, animate=False)

    def action_line_up(self) -> None:
        self.query_one(BookView).scroll_relative(y=-1, animate=False)

    def action_page_down(self) -> None:
        self.query_one(BookView).scroll_page_down(animate=False)

    def action_page_up(self) -> None:
        self.query_one(BookView).scroll_page_up(animate=False)

    def action_top(self) -> None:
        self.query_one(BookView).scroll_home(animate=False)

    def action_bottom(self) -> None:
        self.query_one(BookView).scroll_end(animate=False)


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------


class GutenbergApp(App[None]):
    TITLE = "Gutenberg"
    BINDINGS = [Binding("ctrl+q", "quit", "Quit", show=False, priority=True)]

    def __init__(self, db_path: Path | None = None, location: str | None = None) -> None:
        super().__init__()
        self.db_path = db_path or paths.db_path()
        self.conn: sqlite3.Connection = connect(self.db_path)
        self.catalog = Catalog(self.conn)
        self.shelf = Shelf(self.conn)
        self.feeds = feeds.Feeds(self.conn)
        self.annotations = Annotations(self.conn)
        self.notes = notes.Notes(self.conn, self.annotations)
        self.location = location

    def on_mount(self) -> None:
        self.push_screen(MainScreen())
        if self.catalog.is_empty():
            self.push_screen(CatalogScreen(), self._after_catalog)
        else:
            updated = self.catalog.updated_at()
            if updated is None or datetime.now(UTC) - updated > CATALOG_MAX_AGE:
                self.background_refresh()
        if self.location:
            self.open_location(self.location)

    def _after_catalog(self, ok: bool | None) -> None:
        main = self.screen
        if isinstance(main, MainScreen) and main.source == sources.GUTENBERG:
            main.refresh_results()

    @property
    def wiki_language(self) -> str:
        return self.catalog.get_meta("wiki_language", "en")

    @wiki_language.setter
    def wiki_language(self, code: str) -> None:
        self.catalog.set_meta("wiki_language", code)

    # -- catalogue ---------------------------------------------------------

    def refresh_catalog(self, progress=None, status=None) -> int:
        """Download and import the catalogue. Runs in a worker thread."""
        csv_path = paths.data_dir() / "pg_catalog.csv"
        gutenberg.fetch_catalog(csv_path, progress)
        if status:
            status("Indexing catalogue…")
        conn = connect(self.db_path)
        try:
            return Catalog(conn).import_csv(csv_path)
        finally:
            conn.close()

    @work(thread=True, exclusive=True, group="catalog")
    def background_refresh(self) -> None:
        try:
            count = self.refresh_catalog()
        except Exception as exc:
            self.call_from_thread(self.notify, f"Catalogue refresh failed: {net.describe(exc)}", severity="warning", timeout=8)
            return
        self.call_from_thread(self.notify, f"Catalogue refreshed: {count:,} books")
        self.call_from_thread(self._after_catalog, True)

    def notify(self, message: str, *, markup: bool = False, **kwargs) -> None:
        """Titles may contain brackets, so messages are never markup."""
        super().notify(message, markup=False, **kwargs)

    # -- book actions ------------------------------------------------------

    def open_book(self, book: Book) -> None:
        self.push_screen(ReaderScreen(book))

    @work(thread=True, exclusive=True, group="open")
    def open_location(self, value: str) -> None:
        worker = get_current_worker()

        def progress(done: int, total: int | None) -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        self.call_from_thread(self.notify, f"Opening {value}…", timeout=3)
        try:
            book = sources.open_location(value, paths.book_path, progress)
        except net.Cancelled:
            return
        except net.BookNotAvailable:
            message = f"No readable text at {value}"
        except documents.IsFeed:
            message = "That is a feed: press f in the list, then a, to subscribe"
        except Exception as exc:
            message = f"Could not open {value}: {net.describe(exc)}"
        else:
            self.call_from_thread(self._opened, book)
            return
        self.call_from_thread(self.notify, message, severity="error", timeout=8)

    def _opened(self, book: Book) -> None:
        if book.source == sources.GUTENBERG:
            book = self.catalog.get(book.id) or book
        self.open_book(book)

    def show_info(self, book: Book) -> None:
        self.push_screen(InfoScreen(book, self.shelf.contains(book.id)))

    @on(events.AppFocus)
    def _regained_focus(self) -> None:
        if isinstance(self.screen, ReaderScreen):
            self.screen.app_focused()

    def action_settings(self) -> None:
        self.push_screen(SettingsScreen())

    def edit_file(self, path: Path, line: int | None = None, readonly: bool = False) -> None:
        """Open a file in the editor and wait, or in the Neovim around us."""
        parent = editor.parent_command(path)
        try:
            if parent:
                subprocess.run(parent, check=True, capture_output=True, timeout=10)
                return
            with self.suspend():
                editor.run(editor.command(path, line, readonly))
        except SuspendNotSupported:
            self.notify(f"The editor cannot be opened from here; the file is {path}", severity="warning", timeout=8)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.notify(f"Could not open the editor: {exc}", severity="error", timeout=8)

    def keep(self, book: Book) -> None:
        """Shelve a book that has notes, without further ado."""
        if book.source != sources.GUTENBERG:
            self.catalog.save_remote(book)
        self.shelf.add(book.id)

    def add_to_shelf(self, book: Book) -> None:
        if book.source != sources.GUTENBERG:
            self.catalog.save_remote(book)
        if not self.shelf.add(book.id):
            self.notify(f"“{book.short_title}” is already on your shelf")
            return
        self.notify(f"Added “{book.short_title}” to your shelf")
        if not paths.book_path(book.id).exists():
            self.download_for_shelf(book)

    @work(thread=True, group="downloads")
    def download_for_shelf(self, book: Book) -> None:
        worker = get_current_worker()

        def progress(done: int, total: int | None) -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        try:
            sources.fetch(book, paths.book_path(book.id), progress)
        except net.Cancelled:
            return
        except net.BookNotAvailable:
            self.call_from_thread(self.notify, f"“{book.short_title}” has no plain-text edition; kept on shelf without a file", severity="warning", timeout=8)
        except Exception as exc:
            self.call_from_thread(self.notify, f"Download of “{book.short_title}” failed: {net.describe(exc)}", severity="error", timeout=8)
        else:
            self.call_from_thread(self.notify, f"Saved “{book.short_title}” locally")
