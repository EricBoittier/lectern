"""Textual application: screens and widgets."""

from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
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
    TextArea,
)
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from lectern import (
    activity, aids, backdrop, citation, code, diary, documents, editor, feeds, font, fontpicker, github, graphics, gutenberg, holdings, images, leader, library, net, notebook, notes,
    mail, media, mediasources, pageimages, paths, preview, randoms, readingthemes, social, sources, starts, text, theme, themepicker, zotero,
)
from lectern import query as queries
from lectern import quicknote, vault as vaults, vaultpicker
from lectern.annotations import COLOURS, Annotation, Annotations, reanchor, span_text
from lectern.bookview import BookView
from lectern.catalog import Book, Catalog, connect
from lectern.notespanel import NotesPanel
from lectern.picker import Item, PickerScreen, fuzzy
from lectern.browserscreen import BrowserActions
from lectern.blogscreen import BlogActions
from lectern.feedscreen import FeedActions
from lectern.imageactions import ImageActions
from lectern.imagegrid import ImageGrid
from lectern.infoscreen import InfoScreen
from lectern.mailscreen import MailActions
from lectern.mediascreen import MediaActions
from lectern.playgroundscreen import PlaygroundActions
from lectern.shelf import Shelf
from lectern.terminal import TerminalPane
from lectern.trendscreen import TrendsActions
from lectern.ui import symbols
from lectern.ui import tabs as source_tabs
from lectern.ui.interface import Interface
from lectern.ui.tabs import SourceTabs
from lectern import workspace
from lectern.workspace import WorkspaceActions

CATALOG_MAX_AGE = timedelta(days=7)
SHELF_KIND = "shelf"  # kind:shelf in the Library tab lists the shelf
# The Wiki tab searches Wikipedia and Gutenberg's catalogue; kind:wiki or kind:gutenberg keep one.
WIKI_TAB = "wikipedia"
QUIT_AGAIN = 2.0  # seconds in which a second q quits
MIX_GUTENBERG = 10  # Gutenberg's books at most, before Wikipedia's


# --------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------


IDLE_HINT = "/ search · space menu · ctrl+p commands · F1 keys · , settings"


def gather(
    within: tuple[str, ...], run: Callable[[str], list[Book]], tick: Callable[[], None],
    partial: Callable[[dict[str, list[Book]]], None] = lambda found: None,
) -> tuple[dict[str, list[Book]], dict[str, Exception]]:
    """``run`` for each source at once (a category's); what each found, and what failed.

    One source is run in this thread. With several, ``partial`` hears of the
    answers so far while others are still awaited, so that the quick ones show
    at once; ``tick`` may raise to abandon them all.
    """
    found: dict[str, list[Book]] = {}
    failed: dict[str, Exception] = {}
    if len(within) == 1:
        try:
            found[within[0]] = run(within[0])
        except net.Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - told to the caller
            failed[within[0]] = exc
        return found, failed
    pool = ThreadPoolExecutor(len(within))
    try:
        futures = {pool.submit(run, source): source for source in within}
        pending = set(futures)
        while pending:
            tick()
            done, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
            for future in done:
                try:
                    found[futures[future]] = future.result()
                except net.Cancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 - one source must not sink the others
                    failed[futures[future]] = exc
            if done and pending and found:
                partial(dict(found))
        tick()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return found, failed


def counts(within: tuple[str, ...], found: dict[str, list[Book]]) -> str:
    """How many each source found: "24", or "🐙 12 · 🤗 8" in a category ("GH 12 · HF 8" in plain)."""
    if len(within) == 1:
        books = found.get(within[0], [])
        return f"{len(books)}{'+' if len(books) >= sources.SEARCH_LIMIT else ''}"
    return " · ".join(f"{symbols.badge(source).strip()} {len(found[source])}" for source in within if source in found)


class ActivityBar(Static):
    """Says what the app is waiting for; when idle, what plays or where help is."""

    DEFAULT_CSS = """
    ActivityBar { height: 1; padding: 0 2; color: $accent; text-style: bold; }
    ActivityBar.idle { color: $text-muted; text-style: none; }
    """

    def __init__(self) -> None:
        super().__init__(IDLE_HINT, markup=False, classes="idle")
        self._shown = ""
        self._playing = ""

    def on_mount(self) -> None:
        self.set_interval(0.1, self._tick)

    def _tick(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        line = app.activities.line()
        playing = app.now_playing()
        if (line, playing) != (self._shown, self._playing):
            self._shown, self._playing = line, playing
            self.set_class(not line, "idle")
            self.update(line or playing or IDLE_HINT)


class BookList(OptionList):
    """An OptionList of books, one line per book."""

    DEFAULT_CSS = """
    BookList { text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.books: list[Book] = []
        self.grid: ImageGrid | None = None  # shows the books instead, as thumbnails (the Images tab)

    def focus(self, scroll_visible: bool = True):
        if self.grid is not None:
            return self.grid.focus(scroll_visible)
        return super().focus(scroll_visible)

    def set_books(self, books: list[Book], extra: dict[int, str] | None = None, show_source: bool = False, keep: bool = False) -> None:
        """``show_source``: a badge per row (📑 arXiv, 🐙 GitHub…) where sources mix; ``keep`` the highlighted text."""
        before = self.current if keep else None
        books = list({book.id: book for book in books}.values())  # an id may occur only once
        self.books = books
        self.clear_options()
        options = []
        for book in books:
            prompt = Text(f"{symbols.badge(book.source)} ", style="cyan") if show_source else Text()
            prompt.append(book.short_title)
            if book.authors:
                prompt.append(f" — {book.authors}", style="dim")
            shown = book.source in (*sources.WIKIS, "hn", "github", "hf", "mail") or mediasources.handles(book.source) or media.archive_kind(book)
            if shown and book.subjects:  # music and video: length, plays, licence
                prompt.append(f" — {book.subjects}", style="dim")
            if book.source == sources.LIBRARY:  # where it is: PDF · Zotero · Calibre
                prompt.append(f"  {sources.holdings.badge(book)}", style="cyan")
            prompt.append(f"  {book.language}", style="italic dim")
            if extra and book.id in extra:
                prompt.append(f"  {extra[book.id]}", style="bold green")
            options.append(Option(prompt, id=str(book.id)))
        self.add_options(options)
        if books:
            ids = [book.id for book in books]
            self.highlighted = ids.index(before.id) if before is not None and before.id in ids else 0
        if self.grid is not None:
            self.grid.set_books(books, extra, keep)

    def show_message(self, message: str) -> None:
        """Show a line instead of books."""
        self.set_books([])
        self.add_option(Option(Text(message, style="italic dim"), disabled=True))
        if self.grid is not None:
            self.grid.show_message(message)

    @property
    def current(self) -> Book | None:
        if self.grid is not None:
            return self.grid.current
        if self.highlighted is None or not self.books:
            return None
        return self.books[self.highlighted]


# --------------------------------------------------------------------------
# Modal screens
# --------------------------------------------------------------------------


class PreviewPane(VerticalScroll):
    """Shows details and the beginning of the highlighted text."""

    can_focus = False

    DEFAULT_CSS = """
    PreviewPane { width: 45%; height: 1fr; border-left: solid $primary; padding: 0 1; display: none; }
    PreviewPane.visible { display: block; }
    PreviewPane.narrow { width: 40%; }
    PreviewPane #preview-image { height: 16; display: none; }
    PreviewPane.image #preview-image { display: block; }
    """

    DELAY = 0.5  # before asking a server

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.book: Book | None = None
        self._timer: Timer | None = None

    def compose(self) -> ComposeResult:
        from lectern.imageview import Picture

        yield Picture(id="preview-image")
        yield Static("", id="preview-text", markup=False)

    def on_mount(self) -> None:
        self.adapt()

    def adapt(self) -> None:
        """Show unless the user hid it (p), or the terminal is too narrow for a list beside it."""
        app = self.app
        assert isinstance(app, LecternApp)
        choice = app.catalog.get_meta("preview", "")
        visible = choice != "off" and app.size.width >= 60
        self.set_class(visible, "visible")
        self.set_class(app.size.width < 120, "narrow")
        if visible:
            self.show(self.book)

    def show(self, book: Book | None) -> None:
        self.book = book
        if self._timer:
            self._timer.stop()
            self._timer = None
        if not self.has_class("visible"):
            return
        self._timer = self.set_timer(0.05, self._render_book)

    def _render_book(self) -> None:
        self._timer = None
        book = self.book
        picture = images.result_of(book)
        self.set_class(picture is not None, "image")
        if picture is not None:  # an image of the Images tab: larger, with what is known of it
            self._update(images.describe(picture))
            self.load_image(picture)
            return
        self._update(preview.details(book) if book else "")
        if book:
            self.load(book)

    @work(thread=True, exclusive=True, group="preview")
    def load(self, book: Book) -> None:
        try:
            wanted = preview.needs_network(book)
            content = preview.render(book, note="loading a sample…" if wanted else "")
        except OSError as exc:
            wanted, content = False, Text(f"No preview: {exc}", style="dim")
        self.app.call_from_thread(self._loaded, book, content, wanted)

    @work(thread=True, exclusive=True, group="preview-image")
    def load_image(self, picture: images.ImageResult) -> None:
        try:
            path = images.thumbnail(picture)
        except Exception as exc:  # noqa: BLE001 - said in the pane
            self.app.call_from_thread(self.notify_image, picture, None, net.describe(exc))
            return
        self.app.call_from_thread(self.notify_image, picture, path, "")

    def notify_image(self, picture: images.ImageResult, path: Path | None, why: str) -> None:
        from lectern.imageview import Picture

        if not self.is_attached or images.result_of(self.book) != picture:
            return
        if path is not None:
            self.query_one("#preview-image", Picture).show(path)
        else:
            self.query_one("#preview-text", Static).update(Text.assemble((f"✗ no thumbnail: {why}\n\n", "dim"), images.describe(picture)))

    @work(thread=True, exclusive=True, group="preview-fetch")
    def fetch(self, book: Book) -> None:
        with self.app.activities.run("Loading the preview", quiet=True):  # type: ignore[attr-defined]
            content = preview.fetch_and_render(book)
        self.app.call_from_thread(self._loaded, book, content)

    def _loaded(self, book: Book, content: Text, fetch: bool = False) -> None:
        if not self.is_attached or book != self.book:
            return
        self._update(content)
        if fetch:  # not for every line the cursor passes
            if self._timer:
                self._timer.stop()
            self._timer = self.set_timer(self.DELAY, lambda: self.fetch(book))

    def _update(self, content: Text | str) -> None:
        self.query_one("#preview-text", Static).update(content)
        self.scroll_home(animate=False)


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
        assert isinstance(app, LecternApp)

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


class SearchHelpScreen(ModalScreen[None]):
    """Explains the search language."""

    BINDINGS = [Binding("escape,q,question_mark", "dismiss", "Close")]

    DEFAULT_CSS = """
    SearchHelpScreen { align: center middle; }
    SearchHelpScreen > VerticalScroll {
        width: 76; max-width: 95%; height: auto; max-height: 90%;
        border: round $primary; background: $surface; padding: 1 2;
    }
    """

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static((queries.__doc__ or "").strip(), markup=False)
            yield Static(
                "\nA warning tells you when a source cannot use a filter.\n"
                "Gutenberg dates are release dates; use era: for when the author lived.",
                markup=False,
            )


class BookActions(Screen):
    """Bindings and actions shared by screens that show a BookList.

    A Screen, not a plain mixin: Textual ignores bindings of other classes.
    """

    BINDINGS = [
        Binding("enter", "open", "Read"),
        Binding("a", "shelve", "Add to shelf"),
        Binding("i", "info", "Info", show=False),
        Binding("p", "toggle_preview", "Preview"),
        Binding("W", "app.media_play", "Play (watch or listen)", show=False),
        Binding("U", "app.media_enqueue", "Add to the queue (up next)", show=False),
        Binding("question_mark", "help", "Search help", show=False),
    ]

    def current_book(self) -> Book | None:  # pragma: no cover - overridden
        raise NotImplementedError

    @on(OptionList.OptionHighlighted, "#results")
    def _preview_highlighted(self) -> None:
        for pane in self.query(PreviewPane):  # type: ignore[attr-defined]
            pane.show(self.current_book())

    def on_resize(self) -> None:
        for pane in self.query(PreviewPane):  # type: ignore[attr-defined]
            pane.adapt()

    def action_toggle_preview(self) -> None:
        for pane in self.query(PreviewPane):  # type: ignore[attr-defined]
            self.app.catalog.set_meta("preview", "off" if pane.has_class("visible") else "on")  # type: ignore[attr-defined]
            pane.adapt()
            pane.show(self.current_book())

    def action_help(self) -> None:
        self.app.push_screen(SearchHelpScreen())  # type: ignore[attr-defined]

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


class ReadingScreen(ModalScreen[None]):
    """The menu of the reading aids, with a sample that follows it."""

    BINDINGS = [
        Binding("escape,q,R", "dismiss", "Close"),
        Binding("left,h", "step(-1)", "Less", priority=True),
        Binding("right,l,space,enter", "step(1)", "More", priority=True),
        Binding("j", "move(1)", "Down", show=False),
        Binding("k", "move(-1)", "Up", show=False),
    ]

    DEFAULT_CSS = """
    ReadingScreen { align: center middle; }
    ReadingScreen > Vertical {
        width: 92; max-width: 95%; height: auto; max-height: 95%; border: round $primary; background: $surface; padding: 1 2;
    }
    ReadingScreen OptionList { height: auto; max-height: 40vh; border: none; }
    ReadingScreen #reading-sample { background: $background; margin-top: 1; height: auto; align-horizontal: center; }
    ReadingScreen #reading-sample.left { align-horizontal: left; }
    ReadingScreen #sample-view { height: 6; }
    ReadingScreen #sample-progress { height: 1; padding: 0 1; }
    ReadingScreen .hint { color: $text-muted; }
    """

    SAMPLE = (
        "It is a truth universally acknowledged, that a single man in possession of a good fortune must be in want of a wife. "
        "However little known the feelings or views of such a man may be on his first entering a neighbourhood, this truth is so "
        "well fixed in the minds of the surrounding families, that he is considered as the rightful property of some one or other "
        "of their daughters."
    )
    MORE = (
        "“My dear Mr. Bennet,” said his lady to him one day, “have you heard that Netherfield Park is let at last?”",
        "Mr. Bennet replied that he had not.",
        "“But it is,” returned she; “for Mrs. Long has just been here, and she told me all about it.”",
    )

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Reading aids")
            yield OptionList(id="reading-settings")
            with Vertical(id="reading-sample"):
                yield BookView(id="sample-view")
                yield Static("", id="sample-progress", markup=False)
            yield Static("", id="reading-hint", classes="hint", markup=False)

    def on_mount(self) -> None:
        self.names = [*aids.CHOICES, *(["font"] if font.available() else [])]
        sample = self.query_one("#sample-view", BookView)
        sample.can_focus = False
        sample.set_paragraphs([self.SAMPLE, *self.MORE])
        self._fill()
        options = self.query_one(OptionList)
        options.highlighted = 0
        options.focus()

    def _fill(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        settings = app.reading
        options = self.query_one(OptionList)
        current = options.highlighted
        rows = []
        for name in self.names:
            if name == "font":
                label, value, note = "Font", "OpenDyslexic" if font.current() == font.DYSLEXIC else "terminal's own", "changes all kitty windows"
            else:
                label, _, note = aids.CHOICES[name]
                value = getattr(settings, name)
                value = {True: "on", False: "off"}.get(value, str(value)) if isinstance(value, bool) else str(value)
            rows.append(Text.assemble(f"{label:<14}", (f"◂ {value:^14} ▸", "bold"), (f"  {note}", "dim")))
        options.clear_options()
        options.add_options([Option(row) for row in rows])
        options.highlighted = current
        self._show_sample(settings)
        self.query_one("#reading-hint", Static).update("j k choose, h l change, esc closes" + ("" if settings.enabled else " — the aids are off"))

    def _show_sample(self, settings: aids.Settings) -> None:
        """The page as it would look: columns, margins, ruler and all."""
        app = self.app
        assert isinstance(app, LecternApp)
        sample = self.query_one("#sample-view", BookView)
        sample.set_aids(aids.Aids(settings, app.get_css_variables()))
        self.query_one("#reading-sample").set_class(settings.align == "left", "left")
        parts = []
        if settings.paging == "pages":
            parts.append("p. 12 of 340")
        if settings.progress != "off":
            left = aids.time_left(1200, 9000, settings.pace)
            parts.append(left if settings.progress == "status" else "".join(aids.bar(0.3, 20)) + f" 30% · {left}")
        line = self.query_one("#sample-progress", Static)
        line.update(Text("  ·  ".join(parts), style="dim"))
        line.display = bool(parts)

    def action_move(self, step: int) -> None:
        options = self.query_one(OptionList)
        options.highlighted = ((options.highlighted or 0) + step) % len(self.names)

    def action_step(self, direction: int) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        name = self.names[self.query_one(OptionList).highlighted or 0]
        if name == "font":
            app.switch_font()
            return
        settings = app.reading.step(name, direction)
        if name not in ("enabled", *aids.LAYOUT) and not settings.enabled:
            settings = replace(settings, enabled=True)  # choosing one means wanting it
        app.set_reading(settings)
        self._fill()


class OpenScreen(ModalScreen[str | None]):
    """Asks for an address to read."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    DEFAULT_CSS = """
    OpenScreen { align: center middle; }
    OpenScreen > Vertical {
        width: 80; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    """

    def __init__(self, prompt: str, placeholder: str = "https://…", value: str = "") -> None:
        super().__init__()
        self.prompt = prompt
        self.placeholder = placeholder
        self.value = value

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.prompt)
            yield Input(self.value, placeholder=self.placeholder, id="address")

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value.strip() or None)


class CalendarScreen(Screen):
    """A month (or a week with its tasks), with what was read, highlighted and written on each day."""

    BINDINGS = [
        Binding("escape,q", "app.tab_close", "Back"),  # the calendar is a tab: closing it goes to the previous one
        Binding("h,left", "move(-1)", "Day before", show=False, priority=True),
        Binding("l,right", "move(1)", "Day after", show=False, priority=True),
        Binding("k", "move(-7)", "Week before", show=False),
        Binding("j", "move(7)", "Week after", show=False),
        Binding("left_square_bracket,H", "month(-1)", "Month before"),
        Binding("right_square_bracket,L", "month(1)", "Month after"),
        Binding("t", "today", "Today"),
        Binding("d", "daily", "Daily note"),
        Binding("w", "toggle_agenda", "Week/agenda"),
        Binding("r", "reading_log", "Reading log"),
        Binding("x", "tick", "Tick task"),
    ]

    DEFAULT_CSS = """
    CalendarScreen #calendar-body { height: 1fr; }
    CalendarScreen #month { width: 38; padding: 1 2; }
    CalendarScreen #day-list { width: 1fr; border-left: solid $primary; }
    CalendarScreen #calendar-hint { height: 1; color: $text-muted; padding: 0 1; }
    """

    MARKS = {
        "task": ("◆", "red"), "read": ("●", "cyan"), "highlight": ("●", "yellow"), "note": ("●", "magenta"),
        "daily": ("●", "green"), "vault": ("●", "blue"), "todo": ("○", "red"),
    }
    PRECEDENCE = ("task", "daily", "note", "highlight", "read", "vault", "todo")

    def __init__(self) -> None:
        super().__init__()
        self.day = datetime.now().date()
        self.days: dict = {}
        self.listed: list[diary.Entry | None] = []  # what each line of the list opens
        self.agenda = False
        self.title = "Calendar"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="calendar-body"):
            yield Static("", id="month", markup=False)
            yield OptionList(id="day-list")
        hint = Text("h l j k day/week · [ ] month · t today · w week · x tick · d daily · r reading log · enter open   ")
        for kind, label in (("read", "read"), ("highlight", "highlighted"), ("note", "notebook"), ("daily", "daily"),
                            ("vault", "vault"), ("task", "due"), ("todo", "TODO")):
            mark, colour = self.MARKS[kind]
            hint.append(mark, style=colour)
            hint.append(f" {label}  ")
        yield Static(hint, id="calendar-hint")
        yield Footer()

    def on_mount(self) -> None:
        self.reload()
        self.query_one(OptionList).focus()

    def on_screen_resume(self) -> None:
        self.reload()

    def reload(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        folder = app._notebook_folder()
        self.days = diary.activity(app.conn, folder)
        vault = app.notes.vault
        if vault is not None and vault.is_dir():
            daily = diary.daily_notes(vault)
            for day, path in daily.items():
                moment = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
                self.days.setdefault(day, []).insert(0, diary.Entry("daily", f"Daily note · {path.stem}", moment, path))
            try:  # the notebook and the texts' notes are shown already
                shown = [path for path in (folder, vault / app.notes.folder) if path is not None]
                extra = diary.vault_entries(vault, set(daily.values()), shown)
            except OSError as exc:
                app.notify(f"Could not read the vault: {exc}", severity="warning")
                extra = {}
            diary.merge(self.days, extra)
        self._draw()

    def _line(self, entry: diary.Entry, day_shown: bool = False) -> Text:
        mark, colour = self.MARKS[entry.kind]
        when = (f"{entry.when:%a %-d %b}" if day_shown else "due") if entry.kind == "task" else f"{entry.when:%H:%M}"
        return Text.assemble((f"{mark} ", colour), (f"{when:<5}  ", "dim"), entry.label)

    def _draw(self) -> None:
        import calendar as months

        day = self.day
        today = datetime.now().date()
        out = Text()
        weeks = months.Calendar().monthdatescalendar(day.year, day.month)
        if self.agenda:
            weeks = [next(week for week in weeks if day in week)]
            out.append(f"Week of {weeks[0][0]:%-d %B %Y}\n\n", style="bold")
        else:
            out.append(f"{day:%B %Y}\n\n", style="bold")
        out.append(" Mo  Tu  We  Th  Fr  Sa  Su\n", style="dim")
        for week in weeks:
            for cell in week:
                style = "reverse bold" if cell == day else ("bold underline" if cell == today else "")
                if cell.month != day.month and not self.agenda:
                    style += " dim"
                out.append(f"{cell.day:>3}", style=style.strip())
                kinds = {entry.kind for entry in self.days.get(cell, [])}
                mark = next((self.MARKS[kind] for kind in self.PRECEDENCE if kind in kinds), None)
                out.append(mark[0] if mark else " ", style=mark[1] if mark else "")
            out.append("\n")
        entries = self.days.get(day, [])
        counts = {kind: sum(1 for entry in entries if entry.kind == kind) for kind in self.MARKS}
        out.append(f"\n{day:%A %-d %B}\n", style="bold")
        out.append(f"{counts['read']} read · {counts['highlight']} highlights · {counts['note']} notes", style="dim")
        if counts["task"] or counts["vault"]:
            out.append(f"\n{counts['task']} due · {counts['vault']} vault notes", style="dim")
        self.query_one("#month", Static).update(out)
        options = self.query_one(OptionList)
        options.clear_options()
        self.listed = []
        if self.agenda:
            for heading, listed in diary.agenda(self.days, weeks[0][0], today):
                options.add_option(Option(Text(heading, style="bold"), disabled=True))
                self.listed.append(None)
                for entry in listed:
                    options.add_option(Option(Text.assemble("  ", self._line(entry, heading in ("Overdue", "Upcoming")))))
                    self.listed.append(entry)
        else:
            for entry in entries:
                options.add_option(Option(self._line(entry)))
                self.listed.append(entry)
            if not entries:
                options.add_option(Option(Text("Nothing on this day. d makes its daily note.", style="italic dim"), disabled=True))
                self.listed.append(None)
        first = next((index for index, entry in enumerate(self.listed) if entry is not None), None)
        if first is not None:
            options.highlighted = first
        self.sub_title = f"{day:%A %-d %B %Y}" + (" · week" if self.agenda else "")

    def action_move(self, days: int) -> None:
        self.day = self.day + timedelta(days=days)
        self._draw()

    def action_month(self, step: int) -> None:
        month = self.day.month - 1 + step
        year, month = self.day.year + month // 12, month % 12 + 1
        import calendar as months

        self.day = self.day.replace(year=year, month=month, day=min(self.day.day, months.monthrange(year, month)[1]))
        self._draw()

    def action_today(self) -> None:
        self.day = datetime.now().date()
        self._draw()

    def action_tick(self) -> None:
        """Tick (or untick) the task highlighted in the list, in its note."""
        app = self.app
        assert isinstance(app, LecternApp)
        index = self.query_one(OptionList).highlighted
        entry = self.listed[index] if index is not None and index < len(self.listed) else None
        if entry is None or entry.kind not in ("task", "todo"):
            app.notify("Highlight a task in the list, then press x")
            return
        try:
            done = vaults.toggle_task(*entry.value)
        except OSError as exc:
            app.notify(f"Could not change the task: {exc}", severity="error", timeout=8)
            return
        if done is None:
            app.notify("That line is not a task (a TODO is ticked in its note)")
            return
        app.notify("Done" if done else "Not done")
        self.reload()

    def action_toggle_agenda(self) -> None:
        self.agenda = not self.agenda
        self._draw()

    def action_reading_log(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        if app.update_reading_log(day=self.day):
            self.reload()

    def action_daily(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        vault = app.notes.vault
        if vault is None:
            app.notify("Choose an Obsidian vault first (,): daily notes live there")
            return
        try:
            path = diary.daily_note(vault, self.day)
        except OSError as exc:
            app.notify(f"Could not make the daily note: {exc}", severity="error", timeout=8)
            return
        app.open_notebook(path)

    @on(OptionList.OptionSelected, "#day-list")
    def _on_entry(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        app = self.app
        assert isinstance(app, LecternApp)
        if event.option_index >= len(self.listed) or self.listed[event.option_index] is None:
            return
        entry = self.listed[event.option_index]
        if entry.kind in ("note", "daily"):
            app.open_notebook(entry.value)
            return
        if entry.kind in ("vault", "task", "todo"):
            app.open_notebook(*entry.value)
            return
        book_id, paragraph = entry.value if entry.kind == "highlight" else (entry.value, None)
        book = app.catalog.find(book_id)
        if book is None:
            app.notify("That text is no longer in the catalogue")
            return
        app.open_book(book, paragraph)


class ReferenceMenu(ModalScreen[str | None]):
    """What to do with one entry of a text's references."""

    BINDINGS = [
        Binding("escape,q", "dismiss(None)", "Close"),
        Binding("o", "dismiss('open')", "Open"),
        Binding("b,plus", "dismiss('add')", "Add to BibTeX"),
        Binding("y", "dismiss('bibtex')", "Copy BibTeX"),
        Binding("z", "dismiss('zotero')", "Zotero"),
        Binding("s", "dismiss('find')", "Search online"),
    ]
    CHOICES = (
        ("open", "🔗  o  open it"), ("add", "❝  b  add to references.bib"), ("bibtex", "📋  y  BibTeX"),
        ("zotero", "📚  z  send to Zotero"), ("find", "🔎  s  search for it online"),
    )

    DEFAULT_CSS = """
    ReferenceMenu { align: center middle; }
    ReferenceMenu > Vertical { width: 64; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 0 1; }
    ReferenceMenu OptionList { height: auto; border: none; }
    ReferenceMenu .hint { color: $text-muted; }
    """

    def __init__(self, reference: citation.Reference, found: str = "") -> None:
        super().__init__()
        self.reference = reference
        self.found = found  # where a search found it, if it did

    def compose(self) -> ComposeResult:
        from lectern import bibliography

        where = bibliography.target(self.reference) or "no DOI, arXiv number or address · s to search for it"
        if self.found:
            where = f"found on {self.found}: {where}"
        with Vertical():
            yield Static(Text(self.reference.title or "(untitled)", style="bold"), markup=False)
            yield Static(where, classes="hint", markup=False)
            yield OptionList(*(Option(label) for _, label in self.CHOICES), id="reference-choices")

    def on_mount(self) -> None:
        from lectern import bibliography

        options = self.query_one(OptionList)
        options.focus()
        if not bibliography.target(self.reference):
            options.highlighted = [choice for choice, _ in self.CHOICES].index("find")

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(self.CHOICES[event.option_index][0])


class FoundReferences(ModalScreen[int | None]):
    """What a search found for a reference: pick the one it is."""

    BINDINGS = [Binding("escape,q", "dismiss(None)", "Close")]

    DEFAULT_CSS = """
    FoundReferences { align: center middle; }
    FoundReferences > Vertical { width: 100; max-width: 95%; height: auto; max-height: 85%; border: round $primary; background: $surface; padding: 0 1; }
    FoundReferences OptionList { height: auto; max-height: 30; border: none; }
    FoundReferences .hint { color: $text-muted; }
    """

    def __init__(self, title: str, matches: list) -> None:
        super().__init__()
        self.heading = title
        self.matches = matches  # refsearch.Match, best first

    def compose(self) -> ComposeResult:
        rows = []
        for match in self.matches:
            found = match.reference
            names = found.authors[0].split(",")[0] + (" et al." if len(found.authors) > 1 else "") if found.authors else ""
            line = " · ".join(part for part in (names, found.year, found.container or found.publisher) if part)
            rows.append(Option(Text.assemble(
                (f"{round(match.score * 100):3d}%  ", "dim"), (found.title, "bold"), "\n      ",
                (f"{line} · {match.source}: {found.arxiv or found.doi}", "dim"),
            )))
        with Vertical():
            yield Static(Text.assemble("Found for ", (self.heading or "(untitled)", "italic")), markup=False)
            yield OptionList(*rows, id="found-references")
            yield Static("enter take this one · esc none of them", classes="hint")

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option_index)


class BibtexScreen(ModalScreen[None]):
    """BibTeX entries, copied already; ``w`` writes them to a file."""

    BINDINGS = [Binding("escape,q", "dismiss", "Close"), Binding("w", "write", "Save to file"), Binding("y", "copy", "Copy")]

    DEFAULT_CSS = """
    BibtexScreen { align: center middle; }
    BibtexScreen > Vertical { width: 100; max-width: 95%; height: 85%; border: round $primary; background: $surface; padding: 0 1; }
    BibtexScreen VerticalScroll { height: 1fr; }
    BibtexScreen .hint { color: $text-muted; }
    """

    def __init__(self, title: str, content: str) -> None:
        super().__init__()
        self.heading = title
        self.content = content

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.heading)
            with VerticalScroll():
                yield Static(self.content or "(nothing)", markup=False)
            yield Static("copied · w save as .bib · y copy again · esc close", classes="hint")

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self.content)
        self.app.notify("Copied")

    def action_write(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        folder = app._notebook_folder()
        default = str((folder or Path.home()) / "lectern.bib")

        def save(value: str | None) -> None:
            if not value:
                return
            target = Path(value).expanduser()
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                net.write_atomic(target, self.content.encode("utf-8"))
            except OSError as exc:
                app.notify(f"Could not save: {exc}", severity="error", timeout=8)
                return
            app.notify(f"Saved {target}")

        app.push_screen(OpenScreen("Save BibTeX as", "~/references.bib", default), save)


class NotebookScreen(Screen):
    """A note of the notebook in the editor, over the whole width.

    Installed in the app while the editor runs, so that leaving it for a text
    and coming back keeps the editor as it was.
    """

    DEFAULT_CSS = """
    NotebookScreen TerminalPane { border-left: none; }
    NotebookScreen #notebook-hint { height: 1; color: $text-muted; padding: 0 1; }
    """

    def __init__(self, path: Path, line: int | None = None) -> None:
        super().__init__()
        self.path = path
        self.line = line
        self.server = editor.server_path()
        self.title = self._title(path)

    @staticmethod
    def _title(path: Path) -> str:
        hole = path.parent.name if path.parent.name != path.stem else ""
        return f"Notebook · {hole} › {path.stem}" if hole else f"Notebook · {path.stem}"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield TerminalPane(id="notebook-editor")
        yield Static(
            "alt+h or ctrl+w h: back to the text · in a text, v then n quotes the selection here, space n q the paragraph",
            id="notebook-hint", markup=False,
        )

    @property
    def terminal(self) -> TerminalPane:
        return self.query_one(TerminalPane)

    def on_mount(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        try:
            self.terminal.run(editor.command(self.path, self.line, server=self.server))
        except (OSError, ValueError) as exc:
            app.notify(f"Could not open the editor: {exc}", severity="error", timeout=8)
            self.call_after_refresh(app.close_notebook)
            return
        self.terminal.focus()

    def on_screen_resume(self) -> None:
        self.terminal.focus()

    def open(self, path: Path) -> bool:
        """Show another note in the running editor."""
        if editor.edit_file(self.server, path):
            self.path = path
            self.title = self._title(path)
            return True
        return False

    @on(TerminalPane.FocusTextRequested)
    def _leave(self) -> None:
        self.app.leave_tab(self)  # type: ignore[attr-defined]  # to the tab shown before, else the text below

    @on(TerminalPane.Exited)
    def _ended(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        app.close_notebook()


class FeedsScreen(Screen):
    """Manages feed subscriptions; ``suggest``, a feed to subscribe to (a podcast's), is offered at once."""

    TITLE = "Feeds"

    BINDINGS = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("a", "add", "Add feed"),
        Binding("d", "delete", "Unsubscribe"),
    ]

    DEFAULT_CSS = """
    FeedsScreen OptionList { height: 1fr; margin: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, suggest: str = "") -> None:
        super().__init__()
        self.suggest = suggest

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield OptionList(id="feeds")
        yield ActivityBar()
        yield Footer()

    def on_mount(self) -> None:
        self.reload()
        self.query_one(OptionList).focus()
        if self.suggest and self.suggest not in {feed.url for feed in self.feeds}:
            self.action_add()

    def reload(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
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

        suggest, self.suggest = self.suggest, ""
        prompt = "Subscribe to this podcast's feed? enter subscribes" if suggest else "Address of a feed, or of a site that has one"
        self.app.push_screen(OpenScreen(prompt, value=suggest), done)

    @work(thread=True, exclusive=True)
    def subscribe(self, url: str) -> None:
        try:
            with self.app.activities.run(f"Looking for a feed at {url}"):  # type: ignore[attr-defined]
                feed = feeds.subscribe(sources.normalise_url(url))
        except Exception as exc:
            self.app.call_from_thread(self._subscribed, None, net.describe(exc))
        else:
            self.app.call_from_thread(self._subscribed, feed, "")

    def _subscribed(self, feed: feeds.Feed | None, error: str) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        if feed:
            app.feeds.add(feed)
            app.notify(f"Subscribed to “{feed.title}”")
        else:
            app.notify(f"Could not subscribe: {error}", severity="error", timeout=8)
        if self.is_attached:
            self.reload()

    def action_delete(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        index = self.query_one(OptionList).highlighted
        if index is not None and self.feeds:
            app.feeds.remove(self.feeds[index].url)
            self.reload()


def is_location(text: str) -> bool:
    """Whether pasted text is something to open rather than words to search for."""
    if any(c.isspace() for c in text):
        return False
    if text.startswith(("http://", "https://", "file://")) or sources.recognise(text) is not None:
        return True
    try:
        return text.startswith(("/", "~")) and Path(text).expanduser().exists()
    except OSError:
        return False


class MainScreen(BookActions):
    TITLE = "Lectern"

    BINDINGS = [
        Binding("slash", "search", "Search"),
        Binding("F", "app.feed", "Feed"),
        Binding("ctrl+t", "next_source", "Next source", priority=True),
        Binding("t", "next_source", "Next source", show=False),
        Binding("T", "previous_source", "Previous source", show=False),
        Binding("ctrl+o", "open_location", "Open URL/DOI", priority=True, show=False),
        Binding("f", "feeds", "Feeds", show=False),
        Binding("M", "app.mail_accounts", "Mail accounts", show=False),
        Binding("backspace", "ascend", "Up", show=False),
        Binding("comma", "app.settings", "Settings", show=False),
        Binding("l", "language", "Wiki language", show=False),
        Binding("b", "browse", "Browse Gutenberg", show=False),
        Binding("s", "shelf", "Shelf"),
        Binding("d", "unshelve", "Remove from shelf", show=False),
        Binding("r", "refresh", "Refresh", show=False),
        Binding("ctrl+r", "random", "Random texts", show=False),
        *(Binding(str(n), f"app.tab_number({n})", f"Source tab {n}", show=False) for n in range(1, 10)),
        Binding("q", "app.quit_twice", "Quit (qq)"),
    ]

    DEFAULT_CSS = """
    MainScreen Input { margin: 0 1; }
    MainScreen .with-preview { height: 1fr; }
    MainScreen BookList { width: 1fr; height: 1fr; margin: 0 1; }
    MainScreen ImageGrid { display: none; }
    MainScreen.image-tab ImageGrid { display: block; }
    MainScreen.image-tab BookList { display: none; }
    """

    SEARCH_DELAY = 0.15
    SWITCH_DELAY = 0.6
    CACHE_SECONDS = 300

    def __init__(self) -> None:
        super().__init__()
        self.source = sources.GUTENBERG
        self._timer: Timer | None = None
        self._feeds: list[feeds.Feed] = []
        self._trail: list[str] = []  # searches above the present one
        self._request = 0  # number of the latest search; older answers are dropped
        self._syncing = False  # the tabs are being rebuilt
        self._mix: list[Book] = []  # Gutenberg's books to show first in the Wiki tab
        self._within: tuple[str, ...] = ()  # the sources the latest search went to
        self._hinted = False  # "/ searches" said once
        self._fresh = False  # r: the next start page skips the one kept on disk

    @property
    def members(self) -> tuple[str, ...]:
        """The sources of the tab in front: one, or a category's."""
        return source_tabs.members(self.source)

    def placeholder(self) -> str:
        """The search box's hint: the example, and the in: of a category's sources."""
        narrow = " ".join(f"in:{source_tabs.alias(m)}" for m in self.members) if len(self.members) > 1 else ""
        return f'/ search {source_tabs.name(self.source)}… author:austen "a phrase" -not sort:new {narrow}  (? help)'

    def compose(self) -> ComposeResult:
        app = self.app
        assert isinstance(app, LecternApp)
        shown = app.visible_tabs()
        self.source = source_tabs.start_tab(app.catalog.get_meta, shown)
        yield Header(show_clock=True)
        tabs = SourceTabs(*(Tab(source_tabs.label(tab), id=tab) for tab in shown), active=self.source, id="sources")
        tabs.can_focus = False
        yield tabs
        yield Input(placeholder=self.placeholder(), id="query")
        with Horizontal(classes="with-preview"):
            yield BookList(id="results")
            yield ImageGrid(id="grid")
            yield PreviewPane()
        yield ActivityBar()
        yield Footer()

    def on_mount(self) -> None:
        self._set_grid()
        self.query_one(BookList).focus()  # keys are commands until / (or a click) goes to the search box
        self.refresh_results()

    def _set_grid(self) -> None:
        """Thumbnails in a grid for the Images tab (and its sources' tabs), the one-line list elsewhere."""
        on = all(images.handles(member) for member in self.members)
        results, grid = self.query_one(BookList), self.query_one(ImageGrid)
        if on == (results.grid is not None):
            return
        focused = results.has_focus or grid.has_focus
        self.set_class(on, "image-tab")
        results.grid = grid if on else None
        if on:
            grid.set_books(results.books)
        else:
            grid.clear()
        if focused:
            results.focus()

    @on(ImageGrid.Highlighted)
    def _grid_highlighted(self, event: ImageGrid.Highlighted) -> None:
        for pane in self.query(PreviewPane):
            pane.show(event.book)

    @on(ImageGrid.Selected)
    def _grid_selected(self, event: ImageGrid.Selected) -> None:
        self.app.open_book(event.book)  # type: ignore[attr-defined]

    def current_book(self) -> Book | None:
        return self.query_one(BookList).current

    def _search_label(self, within: tuple[str, ...]) -> str:
        """The status line's name of what is searched: "💻 Code", "🐙 GitHub" (narrowed), "Wikipedia (en)"."""
        app = self.app
        assert isinstance(app, LecternApp)
        tab = self.source if len(within) > 1 or within in (self.members, images.usable(self.members)) else within[0]  # in:music: the tab
        out = source_tabs.label(tab) if tab in source_tabs.CATEGORIES else f"{symbols.icon(tab)} {sources.NAMES.get(tab, tab)}".strip()
        if len(within) == 1 and within[0] in sources.WIKIS:
            out += f" ({app.wiki_language})"
        return out

    @staticmethod
    def _key_of(within: tuple[str, ...]) -> str | tuple[str, ...]:
        """What a search is cached under: the source, or the sources of a category."""
        return within[0] if len(within) == 1 else within

    def refresh_results(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        self._stop_timer()
        self._request += 1
        typed = self.query_one(Input).value
        mixing = source_tabs.mixes_gutenberg(typed, self.members)
        within, typed, _ = source_tabs.narrow(typed, self.members)
        try:
            query = queries.parse(typed)
        except queries.QueryError as exc:
            self.sub_title = str(exc)
            return
        if not images.usable(within):  # image sources switched off, or waiting for a key
            self.query_one(BookList).show_message("These sources are switched off or need a key: Settings (,) › Images")
            self.sub_title = f"{self._search_label(within)} · off"
            return
        within = images.usable(within)
        self._within = within
        if within == (sources.LIBRARY,) and query.kind == SHELF_KIND:
            self.show_shelf(query)
            return
        self._mix = []
        if within == (sources.GUTENBERG,) and self.source != sources.GUTENBERG and not query.empty:
            self.show_gutenberg(query)  # in:gutenberg in the Wiki tab
            return
        if mixing and query.words:  # free reading: Gutenberg's catalogue and Wikipedia together
            self._mix = app.catalog.search(query)[:MIX_GUTENBERG]
        if within != (sources.GUTENBERG,):
            name = self._search_label(within)
            subscriptions = app.feeds.list()
            if within == (sources.MAIL,) and not app.mail_accounts.list():
                self.query_one(BookList).set_books([])
                self.sub_title = "📧 no mail accounts · M adds one" if symbols.emoji() else "No mail accounts · M adds one"
                return
            if query.empty:
                self.start_page(name, subscriptions, within=within)
                return
            if sources.FEEDS in within and not subscriptions:
                if within == (sources.FEEDS,):
                    self.query_one(BookList).set_books([])
                    self.sub_title = f"{name} · no subscriptions yet; f in the list adds one"
                    return
                within = tuple(source for source in within if source != sources.FEEDS)
            cached = app.found.get((self._key_of(within), query.raw.strip(), app.wiki_language, tuple(subscriptions)))
            if cached and time.monotonic() - cached[0] < self.CACHE_SECONDS:
                self._show_online(self._request, cached[1], f"{name} · {len(cached[1])}")
                return
            self.sub_title = f"{name} · {symbols.busy()} searching"
            self.query_one(BookList).show_message(f"Searching {name}…")
            for pane in self.query(PreviewPane):
                pane.show(None)
            self.search_online(self._request, self._key_of(within), query, app.wiki_language, subscriptions, name)
            return
        books = app.catalog.search(query)
        self.sub_title = f"{app.catalog.count():,} books · newest first" if query.empty else f"{len(books)} results"
        if query.empty:
            self.query_one(BookList).set_books(books)  # while the start page loads
            self.start_page(self._search_label(within), [], keep=True, within=within)
            return
        if not books and query.words:
            corrected = app.catalog.suggest(query)
            if corrected:
                books = app.catalog.search(corrected)
                self.sub_title = f"nothing for “{typed}” — showing “{corrected}”"
        self.query_one(BookList).set_books(books)
        for pane in self.query(PreviewPane):
            pane.show(self.current_book())

    def show_shelf(self, query: queries.Query) -> None:
        """The shelf in the Library tab: what kind:shelf lists, the words narrowing it."""
        app = self.app
        assert isinstance(app, LecternApp)
        entries = app.shelf.list()
        books = holdings.matching([entry.book for entry in entries], query)
        extra = {}
        for entry in entries:
            local = "saved" if paths.book_path(entry.book.id).exists() else "not downloaded"
            extra[entry.book.id] = f"[{local}]" + (f" ¶{entry.position}" if entry.position else "")
        results = self.query_one(BookList)
        results.set_books(books, extra, show_source=True)
        if not entries:
            results.show_message("Your shelf is empty. Press a on a text to add it.")
        self.sub_title = f"Shelf — {len(books)} of {len(entries)} texts · d removes one · a adds"
        for pane in self.query(PreviewPane):
            pane.show(self.current_book())

    def showing_shelf(self) -> bool:
        if self.source != sources.LIBRARY:
            return False
        try:
            return queries.parse(self.query_one("#query", Input).value).kind == SHELF_KIND
        except queries.QueryError:
            return False

    def show_query(self, source: str, text: str) -> None:
        """A tab with a search typed in, as if by hand."""
        box = self.query_one("#query", Input)
        tab = source_tabs.tab_for(source, self.app.visible_tabs()) or source  # type: ignore[attr-defined]
        if self.source != tab:
            self.query_one("#sources", Tabs).active = tab
            self.switch_source(tab)
        if len(self.members) > 1 and source in self.members:
            text = f"in:{source_tabs.alias(source)} {text}"
        with self.prevent(Input.Changed):
            box.value = text
        self.refresh_results()
        self.query_one(BookList).focus()

    def action_unshelve(self) -> None:
        """Take the highlighted text off the shelf, when the shelf is listed."""
        app = self.app
        assert isinstance(app, LecternApp)
        book = self.current_book()
        if not self.showing_shelf() or book is None:
            return
        app.shelf.remove(book.id)
        paths.book_path(book.id).unlink(missing_ok=True)
        app.notify(f"Removed “{book.short_title}” from shelf")
        self.refresh_results()

    @work(thread=True, exclusive=True, group="search")
    def search_online(
        self, request: int, source: str | tuple[str, ...], query: queries.Query, language: str, subscriptions: list[feeds.Feed], name: str,
    ) -> None:
        """Search a source, or a category's sources at once, each list shown as it comes."""
        worker = get_current_worker()

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        def warn(message: str) -> None:
            self.app.call_from_thread(self.app.notify, message, severity="warning", timeout=8)

        within = source if isinstance(source, tuple) else (source,)

        def partial(found: dict[str, list[Book]]) -> None:
            status = f"{name} · {counts(within, found)} · {symbols.busy()}"
            self.app.call_from_thread(self._show_online, request, source_tabs.mix(found, within), status, None, None, True)

        started = time.monotonic()
        try:
            with self.app.activities.run(f"Searching {name}"):  # type: ignore[attr-defined]
                found, failed = gather(within, lambda one: sources.search(one, query, language, tick, subscriptions, warn), tick, partial)
        except net.Cancelled:
            return
        if not found:
            error = net.describe(next(iter(failed.values()))) if failed else "nothing"
            self.app.call_from_thread(self._show_online, request, [], f"{name} · ✗ search failed: {error}")
            return
        for one, exc in failed.items():
            warn(f"{sources.NAMES.get(one, one)}: {net.describe(exc)}")
        books = source_tabs.mix(found, within)
        key = (source, query.raw.strip(), language, tuple(subscriptions))
        status = f"{name} · {counts(within, found)} · {time.monotonic() - started:.1f}s"
        self.app.call_from_thread(self._show_online, request, books, status, key)

    def start_page(self, name: str, subscriptions: list[feeds.Feed], keep: bool = False, within: tuple[str, ...] = ()) -> None:
        """What a tab shows before a search: the rabbit holes' finds, then what is popular."""
        app = self.app
        assert isinstance(app, LecternApp)
        within = within or self.members
        try:
            topics = notebook.topics(notebook.directory(app.notes))
        except OSError:
            topics = []
        key = (self._key_of(within), "", app.wiki_language, tuple(subscriptions), tuple(topics))
        cached = app.found.get(key)
        if cached and time.monotonic() - cached[0] < self.CACHE_SECONDS:
            self._show_online(self._request, cached[1], f"{name} · start", reasons=app.start_reasons.get(key, {}))
            return
        if not keep:
            self.sub_title = f"{name} · {symbols.busy()} loading"
            self.query_one(BookList).show_message(f"Loading {name}…")
        fresh, self._fresh = self._fresh, False
        self.load_start(self._request, self._key_of(within), topics, app.wiki_language, subscriptions, name, key, keep, fresh)

    @work(thread=True, exclusive=True, group="search")
    def load_start(
        self, request: int, source: str | tuple[str, ...], topics: list[str], language: str, subscriptions: list[feeds.Feed], name: str, key: tuple, keep: bool,
        fresh: bool = False,
    ) -> None:
        worker = get_current_worker()

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        def warn(message: str) -> None:
            self.app.call_from_thread(self.app.notify, message, severity="warning", timeout=8)

        within = source if isinstance(source, tuple) else (source,)
        if sources.FEEDS in within and len(within) > 1 and not subscriptions:
            within = tuple(one for one in within if one != sources.FEEDS)  # News without feeds: Hacker News
        pages: dict[str, starts.Start] = {}

        def page(one: str) -> list[Book]:
            pages[one] = starts.cached_page(one, topics, language, tick, subscriptions, warn, fresh=fresh)
            return pages[one].books

        def partial(found: dict[str, list[Book]]) -> None:
            if not keep:
                reasons = {k: v for start in pages.values() for k, v in start.reasons.items()}
                status = f"{name} · {counts(within, found)} · {symbols.busy()}"
                self.app.call_from_thread(self._show_online, request, source_tabs.mix(found, within), status, None, reasons, True)

        try:
            with self.app.activities.run(f"Loading {name}"):  # type: ignore[attr-defined]
                found, failed = gather(within, page, tick, partial)
        except net.Cancelled:
            return
        if not found:
            if not keep:
                error = net.describe(next(iter(failed.values()))) if failed else "nothing"
                self.app.call_from_thread(self._show_online, request, [], f"{name} · ✗ failed: {error}")
            return
        books = source_tabs.mix(found, within)
        reasons = {k: v for start in pages.values() for k, v in start.reasons.items()}
        if keep and not books:
            return
        holes = sum(1 for book in books if reasons.get(book.id, "").startswith("rabbit hole"))
        status = f"{name} · {counts(within, found)}" if len(within) > 1 else name
        if holes:
            status += f" · {'🐇 ' if symbols.emoji() else ''}{holes} from your rabbit holes, then {len(books) - holes} popular"
        else:
            status += f" · {'🔥 ' if symbols.emoji() else ''}popular"
        self.app.start_reasons[key] = reasons  # type: ignore[attr-defined]
        self.app.call_from_thread(self._show_online, request, books, status, key, reasons)

    def _show_online(
        self, request: int, books: list[Book], status: str, key: tuple | None = None, reasons: dict[int, str] | None = None,
        partial: bool = False,
    ) -> None:
        """Show what a search found; ``partial``: more is coming, the highlighted text stays."""
        if key:
            found = self.app.found  # type: ignore[attr-defined]
            found[key] = (time.monotonic(), books)
            while len(found) > 50:
                del found[next(iter(found))]
        if request == self._request and self.is_attached:
            if self._mix and WIKI_TAB in self._within:  # Gutenberg's first, with their badge
                mix = self._mix
                books = [*mix, *(book for book in books if book.id not in {b.id for b in mix})]
                status += f" · {symbols.badge(sources.GUTENBERG).strip()} {len(mix)} Gutenberg"
            results = self.query_one(BookList)
            results.set_books(books, reasons, show_source=len(self._within) > 1 or bool(self._mix), keep=partial)
            if not books and partial:
                results.show_message(f"{symbols.busy()} still searching…")
            elif not books:
                results.show_message("Nothing found" if "failed" not in status else "The search failed; enter in the search box tries again")
            self.sub_title = status
            for pane in self.query(PreviewPane):
                pane.show(self.current_book())

    def _stop_timer(self) -> None:
        if self._timer:
            self._timer.stop()
            self._timer = None

    @on(Input.Changed, "#query")
    def _on_changed(self) -> None:
        self._stop_timer()
        self._request += 1  # answers to the previous query are now stale
        typed = self.query_one("#query", Input).value
        within = source_tabs.narrow(typed, self.members)[0]
        if all(source in (sources.GUTENBERG, sources.LIBRARY) for source in within):  # local: search as you type
            self._timer = self.set_timer(self.SEARCH_DELAY, self.refresh_results, name="search")
        elif source_tabs.mixes_gutenberg(typed, self.members):  # Gutenberg's part at once, the rest on enter
            self._timer = self.set_timer(self.SEARCH_DELAY, self._preview_gutenberg, name="search")
        else:  # be gentle with other people's servers: search on enter only
            self.sub_title = f"{self._search_label(within)} · {symbols.enter_to_search()}"

    def _preview_gutenberg(self) -> None:
        self._timer = None
        mixing = source_tabs.mixes_gutenberg(self.query_one("#query", Input).value, self.members)
        within, typed, _ = source_tabs.narrow(self.query_one("#query", Input).value, self.members)
        try:
            query = queries.parse(typed)
        except queries.QueryError as exc:
            self.sub_title = str(exc)
            return
        if not mixing or not query.words:
            self.sub_title = f"{self._search_label(within)} · {symbols.enter_to_search()}"
            return
        self.show_gutenberg(query, preview=True)

    def show_gutenberg(self, query: queries.Query, preview: bool = False) -> None:
        """The Wiki tab's Gutenberg part: the local catalogue, searched at once."""
        app = self.app
        assert isinstance(app, LecternApp)
        books = app.catalog.search(query)
        self.query_one(BookList).set_books(books, show_source=True)
        more = f" · {symbols.enter_to_search()} {source_tabs.name(self.source)} too" if preview else ""
        self.sub_title = f"Gutenberg · {len(books)}{more}"
        for pane in self.query(PreviewPane):
            pane.show(self.current_book())

    @on(Input.Submitted, "#query")
    def _on_submitted(self) -> None:
        stray = source_tabs.narrow(self.query_one("#query", Input).value, self.members)[2]
        if stray:
            inside = " ".join(f"in:{source_tabs.alias(m)}" for m in self.members)
            self.app.notify(f"in:{stray} is not in {source_tabs.name(self.source)} ({inside}); searching all of it", severity="warning", timeout=5)
        if self._timer or self.source != sources.GUTENBERG:
            self.refresh_results()
        self.query_one(BookList).focus()

    @on(Tabs.TabActivated, "#sources")
    def _on_source(self, event: Tabs.TabActivated) -> None:
        # while the tabs are rebuilt, and for a tab no longer in front, nothing changes
        if not self._syncing and event.tab.id and event.tab.id == event.tabs.active:
            self.switch_source(event.tab.id)

    def switch_source(self, source: str) -> None:
        if source != self.source:
            self.source = source
            self._set_grid()
            self._mix = []
            self.app.catalog.set_meta(source_tabs.LAST_KEY, self.source)  # type: ignore[attr-defined]
            self._trail.clear()
            self.query_one(BookList).set_books([])
            self._stop_timer()
            self._request += 1
            box = self.query_one("#query", Input)
            box.placeholder = self.placeholder()
            within, rest, stray = source_tabs.narrow(box.value, self.members)
            if stray:  # an in: of the tab before names none of this one's sources
                with self.prevent(Input.Changed):
                    box.value = rest
            online = within != (sources.GUTENBERG,) and (
                box.value.strip() or any(source in sources.ALWAYS_LISTED for source in within)
            )
            if online:  # the user may be cycling past this source
                self.sub_title = self._search_label(within)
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
        """f: the feeds; in a podcast's episodes, its feed is offered to subscribe to."""
        listed = self._within == (mediasources.PODCASTS,)
        self.app.push_screen(FeedsScreen(mediasources.feed_in(self.query_one("#query", Input).value) if listed else ""))

    def on_screen_resume(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        self.sync_tabs()
        current = app.feeds.list()
        if current != self._feeds and sources.FEEDS in self.members:
            self.refresh_results()
        self._feeds = current

    @work(exclusive=True, group="tabs")
    async def sync_tabs(self) -> None:
        """Show the tabs the settings ask for (and Mail once there is an account)."""
        app = self.app
        assert isinstance(app, LecternApp)
        wanted = app.visible_tabs()
        tabs = self.query_one("#sources", SourceTabs)
        if [tab.id for tab in tabs.query(Tab)] == wanted:
            full = getattr(tabs, "_full", {})
            if full and any(tab.id and full.get(tab.id) != source_tabs.label(tab.id) for tab in tabs.query(Tab)):
                tabs.relabel()  # the symbols setting changed
                self.query_one("#query", Input).placeholder = self.placeholder()
            return
        # a category split into its sources goes on as its first source, and the other way round
        target = source_tabs.tab_for(self.source, wanted) or source_tabs.tab_for(self.members[0], wanted) or wanted[0]
        self._syncing = True
        try:
            await tabs.clear()
            for source in wanted:
                await tabs.add_tab(Tab(source_tabs.label(source), id=source))
            tabs.active = target
        finally:
            self.call_after_refresh(self._synced, target)

    def _synced(self, target: str) -> None:
        self._syncing = False
        tabs = self.query_one("#sources", SourceTabs)
        tabs.fit()
        self.switch_source(target)

    def action_language(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)

        def done(code: str | None) -> None:
            if code and code != app.wiki_language:
                app.wiki_language = code
                if any(source in sources.WIKIS for source in self.members):
                    self.query_one(BookList).set_books([])
                    self.refresh_results()

        app.push_screen(LanguageScreen(app.wiki_language), done)

    def descend(self, search: str, source: str = "") -> None:
        """List what is inside an entry; backspace leads back.

        In a category the search stays with the entry's source: in:github owner/name.
        """
        box = self.query_one("#query", Input)
        self._trail.append(box.value)
        if len(self.members) > 1 and source in self.members:
            search = f"in:{source_tabs.alias(source)} {search}"
        with self.prevent(Input.Changed):
            box.value = search
        self.refresh_results()

    def action_ascend(self) -> None:
        if not self._trail:
            return
        box = self.query_one("#query", Input)
        with self.prevent(Input.Changed):
            box.value = self._trail.pop()
        self.refresh_results()

    def leave_search_box(self) -> bool:
        if not self.query_one(Input).has_focus:
            return False
        self.query_one(BookList).focus()
        return True

    def on_key(self, event) -> None:
        box = self.query_one(Input)
        if event.key == "escape" and box.has_focus:
            self.query_one(BookList).focus()
            event.stop()
        elif (
            not box.has_focus and event.is_printable and not self._hinted
            and event.key not in self.active_bindings and event.key != "space"
        ):  # a letter that does nothing on the list: say where searching is, once
            self._hinted = True
            self.app.notify("/ searches · keys on the list are commands (F1 lists them)", timeout=4)

    @on(OptionList.OptionSelected)
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_open()

    def action_random(self) -> None:
        """A few random texts of this tab's index."""
        app = self.app
        assert isinstance(app, LecternApp)
        self._request += 1
        within = images.usable(source_tabs.narrow(self.query_one("#query", Input).value, self.members)[0])
        if not within:
            return
        self._within = within
        name = self._search_label(within)
        dice = "🎲 " if symbols.emoji() else ""
        if within == (sources.GUTENBERG,):
            self._mix = []
            books = randoms.random_gutenberg(app.catalog)
            self._show_online(self._request, books, f"{name} · {dice}{len(books)} at random (ctrl+r more)")
            return
        mixing = source_tabs.mixes_gutenberg(self.query_one("#query", Input).value, self.members)
        self._mix = randoms.random_gutenberg(app.catalog, MIX_GUTENBERG // 2) if mixing else []
        self.sub_title = f"{name} · {dice}{symbols.busy()} picking at random"
        self.query_one(BookList).show_message(f"Picking from {name} at random…")
        self.load_random(self._request, self._key_of(within), app.wiki_language, app.feeds.list(), name)

    @work(thread=True, exclusive=True, group="search")
    def load_random(self, request: int, source: str | tuple[str, ...], language: str, subscriptions: list[feeds.Feed], name: str) -> None:
        worker = get_current_worker()

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        def warn(message: str) -> None:
            self.app.call_from_thread(self.app.notify, message, severity="warning", timeout=8)

        within = source if isinstance(source, tuple) else (source,)
        each = max(3, 10 // len(within))
        dice = "🎲 " if symbols.emoji() else ""
        try:
            with self.app.activities.run(f"Picking from {name}"):  # type: ignore[attr-defined]
                found, failed = gather(within, lambda one: randoms.random_books(one, each, language, tick, subscriptions, warn), tick)
        except net.Cancelled:
            return
        if not found:
            error = net.describe(next(iter(failed.values()))) if failed else "nothing"
            self.app.call_from_thread(self._show_online, request, [], f"{name} · ✗ random failed: {error}")
            return
        books = source_tabs.mix(found, within)
        self.app.call_from_thread(self._show_online, request, books, f"{name} · {dice}{len(books)} at random (ctrl+r more)")

    def action_search(self) -> None:
        inp = self.query_one(Input)
        inp.focus()
        inp.select_all()

    def on_paste(self, event: events.Paste) -> None:
        """A paste on the list or the image grid: an address, DOI, arXiv number or file opens;
        other words go into the search box and are searched for."""
        box = self.query_one(Input)
        text = event.text.strip()
        if box.has_focus or not text:
            return  # the search box takes it itself
        event.stop()
        if is_location(text):
            self.app.open_location(text)  # type: ignore[attr-defined]
            return
        box.value = " ".join(text.split())
        box.focus()
        self.refresh_results()

    def action_browse(self) -> None:
        self.app.push_screen(BrowseScreen())

    def action_shelf(self) -> None:
        self.app.action_open_shelf()  # type: ignore[attr-defined]

    def action_refresh(self) -> None:
        """r: the tab again, fresh from its sources (nothing kept in memory or on disk is shown);
        where Gutenberg is searched, its catalogue is downloaded again too, in the background."""
        app = self.app
        assert isinstance(app, LecternApp)
        app.found.clear()
        app.start_reasons.clear()
        social.clear_cache()
        self._fresh = True
        self._stop_timer()
        self.refresh_results()
        if sources.GUTENBERG in self.members or source_tabs.mixes_gutenberg("", self.members):
            app.background_refresh()
            app.notify("Refreshing this tab and the Gutenberg catalogue", timeout=2)
        else:
            app.notify("Refreshing this tab", timeout=2)


class BrowseScreen(BookActions):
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
        yield Header(show_clock=True)
        with Horizontal():
            with TabbedContent():
                with TabPane("Bookshelves", id="shelves"):
                    yield OptionList(id="categories-shelves")
                with TabPane("Languages", id="langs"):
                    yield OptionList(id="categories-langs")
            yield BookList(id="results")
        yield ActivityBar()
        yield Footer()

    def on_mount(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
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
        assert isinstance(app, LecternApp)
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


class ShelfScreen(BookActions):
    TITLE = "My shelf"

    BINDINGS = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("d", "delete", "Remove"),
    ]

    DEFAULT_CSS = """
    ShelfScreen .with-preview { height: 1fr; }
    ShelfScreen BookList { width: 1fr; height: 1fr; margin: 0 1; }
    ShelfScreen .empty { padding: 2 4; color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(classes="with-preview"):
            yield BookList(id="results")
            yield PreviewPane()
        yield Static("Your shelf is empty. Press a on a book to add it.", classes="empty", id="empty")
        yield ActivityBar()
        yield Footer()

    def on_mount(self) -> None:
        self.reload()
        self.query_one(BookList).focus()

    def on_screen_resume(self) -> None:
        self.reload()

    def reload(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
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
        assert isinstance(app, LecternApp)
        book = self.current_book()
        if not book:
            return
        app.shelf.remove(book.id)
        paths.book_path(book.id).unlink(missing_ok=True)
        app.notify(f"Removed “{book.short_title}” from shelf")
        self.reload()


class ReaderScreen(Screen):
    BINDINGS = [
        Binding("escape", "escape", "Back"),
        Binding("q", "back", "Back", show=False),
        Binding("slash", "search", "Search in book"),
        Binding("n", "next_match", "Next", show=False),
        Binding("N", "previous_match", "Previous", show=False),
        Binding("v", "select", "Select"),
        Binding("s", "flash", "Jump", show=False),
        Binding("o", "outline", "Outline"),
        Binding("R", "toggle_aids", "Reading aids", show=False),
        Binding("P", "pacer", "Pacer", show=False),
        Binding("L", "toggle_ruler", "Reading ruler", show=False),
        Binding("K", "lookup", "Look up", show=False),
        Binding("A", "read_aloud", "Read aloud, pause, go on", show=False),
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
        Binding("ctrl+f,pagedown", "page_down", "Page down", show=False),
        Binding("b,ctrl+b,pageup", "page_up", "Page up", show=False),
        Binding("ctrl+d", "half_page(1)", "Half page down", show=False),
        Binding("ctrl+u", "half_page(-1)", "Half page up", show=False),
        Binding("ctrl+l", "focus_panel", "To the notes", show=False),
        Binding("ctrl+h", "focus_text", "To the text", show=False),
        Binding("alt+h", "resize_panel(4)", "Wider notes", show=False),
        Binding("alt+l", "resize_panel(-4)", "Narrower notes", show=False),
        Binding("g", "top", "Top", show=False),
        Binding("G", "bottom", "Bottom", show=False),
    ]

    DEFAULT_CSS = """
    ReaderScreen #body { height: 1fr; }
    ReaderScreen #page { width: 1fr; height: 1fr; align-horizontal: center; }
    ReaderScreen #page.left { align-horizontal: left; }
    ReaderScreen #progress { height: 1; width: 1fr; display: none; padding: 0 1; }
    ReaderScreen #progress.shown { display: block; }
    ReaderScreen #search { display: none; }
    ReaderScreen #search.visible { display: block; }
    ReaderScreen LoadingIndicator { height: 2fr; }
    ReaderScreen #loading-detail { height: 1fr; width: 100%; text-align: center; color: $text-muted; }
    """

    def __init__(self, book: Book, paragraph: int | None = None) -> None:
        super().__init__()
        self.book = book
        self.start_paragraph = paragraph
        self.title = book.short_title
        self.loaded = False
        self.view = BookView(id="view")
        self.highlights: list[Annotation] = []
        self.formulas: dict[int, str] = {}
        self._leaving = False
        self._watcher: Timer | None = None
        self.language = ""  # of program text
        self._note_stamp: float | None = None  # when the file in the side editor last changed
        self._note_path: Path | None = None
        self._editor_server: Path | None = None  # where the Neovim beside the text listens
        self.page_images: list[pageimages.PageImage] = []
        self._image_index: int | None = None
        self._image_pinned = False
        self._image_timer: Timer | None = None
        self._busy: activity.Activity | None = None
        self._busy_timer: Timer | None = None
        self.speed = aids.SpeedMeter()  # how fast this reader reads
        self.clock = time.monotonic
        self.speaker = None  # reads aloud; a lookup.Speaker once wanted
        self._spoken: list[tuple[int, int]] = []  # where the words being read aloud start
        self._following = True  # the page goes along with the voice, until the reader scrolls away
        self._speed_saved: float | None = None
        self._chapters: list[int] | None = None  # paragraphs that start chapters

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            with Vertical(id="page"):
                yield LoadingIndicator(id="loading")
                yield Static("", id="loading-detail", markup=False)
                yield self.view
                yield Static("", id="progress", markup=False)
            yield NotesPanel(id="panel")
            yield TerminalPane(id="terminal")
        yield Input(placeholder="Search in book… (enter: find, esc: close)", id="search")
        yield ActivityBar()
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(BookView).display = False
        self.load()

    @work(thread=True, exclusive=True)
    def load(self, force: bool = False) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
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
                name = sources.NAMES.get(self.book.source, self.book.source)
                with app.activities.run(f"Getting “{self.book.short_title}” from {name}") as busy:
                    app.call_from_thread(self._set_busy, busy)
                    sources.fetch(self.book, path, progress)
                    busy.detail = "preparing the text"
            raw = gutenberg.read_book(path)
        except net.Cancelled:
            return
        except net.BookNotAvailable:
            app.call_from_thread(self._fail, f"“{self.book.short_title}” has no plain-text edition")
            return
        except Exception as exc:
            app.call_from_thread(self._fail, f"Could not load “{self.book.short_title}”: {net.describe(exc)}")
            return
        self.language = code.language(raw) or ""
        paras, formulas = text.paragraphs_with_formulas(text.strip_boilerplate(raw))
        app.call_from_thread(self._show, paras, formulas)

    def _set_subtitle(self, value: str) -> None:
        self.sub_title = value

    def _set_busy(self, busy: activity.Activity) -> None:
        self._busy = busy
        self._show_busy()
        if not self._busy_timer:
            self._busy_timer = self.set_interval(0.1, self._show_busy)

    def _show_busy(self) -> None:
        if self.loaded or self._busy is None:
            if self._busy_timer:
                self._busy_timer.stop()
                self._busy_timer = None
            return
        self.query_one("#loading-detail", Static).update(f"{self._busy.line()}\n\nesc cancels")

    def _fail(self, message: str) -> None:
        self.app.notify(message, severity="error", timeout=8)
        if self.loaded:  # downloading again failed: keep what we have
            self._update_status()
        elif self.is_current:  # the user may have left already
            self.app.close_tab(self)  # type: ignore[attr-defined]

    def _show(self, paras: list[str], formulas: dict[int, str] | None = None) -> None:
        if not self.is_attached:
            return
        app = self.app
        assert isinstance(app, LecternApp)
        view = self.query_one(BookView)
        self.query_one(LoadingIndicator).display = False
        self.query_one("#loading-detail").display = False
        view.display = True
        if self.loaded:
            top = view.top_paragraph
        elif self.start_paragraph is not None:
            top = self.start_paragraph
        else:
            top = app.shelf.get_position(self.book.id) or app.history.get_position(self.book.id)
        app.history.opened(self.book)
        self.formulas = formulas or {}
        view.pictures = {}
        language = self.language
        view.formula_paras = set(self.formulas)
        self._chapters = None
        self._place_page()
        view.set_aids(self._aids())
        styler = code.Styler(language, paras, code.palette(app.get_css_variables())) if language else None
        view.set_paragraphs(paras, top, styler)
        if view.needle:
            view.matches = text.find(paras, view.needle)
            view.match_index = -1
        view.focus()
        if not self.loaded:
            self.loaded = True
            self.set_interval(2.0, self._save_position)
            try:
                stored = float(app.catalog.get_meta("reading_speed", "")) or None
            except ValueError:
                stored = None
            self.speed = aids.SpeedMeter(stored)  # remembered from earlier reading: already learned
            self._speed_saved = stored
        self._pull_notes()
        self._update_status()
        self.find_page_images()
        self.draw_formulas()

    # -- reading aids ------------------------------------------------------

    def _aids(self) -> aids.Aids:
        app = self.app
        assert isinstance(app, LecternApp)
        return aids.Aids(app.reading, app.get_css_variables(), self.book.language)

    def apply_aids(self) -> None:
        if self.loaded:
            self._place_page()
            self.view.set_aids(self._aids())
            self._update_status()

    def _place_page(self) -> None:
        """The column to the left or in the middle; a progress bar below it if wanted."""
        app = self.app
        assert isinstance(app, LecternApp)
        settings = app.reading
        self.query_one("#page").set_class(settings.align == "left", "left")
        self.query_one("#progress").set_class(settings.progress == "bar", "shown")

    def action_toggle_ruler(self) -> None:
        """The band behind the line being read; j and k move it."""
        app = self.app
        assert isinstance(app, LecternApp)
        app.set_reading(app.reading.step("ruler", 1))
        self.notify("Reading ruler: j k move it, L hides it" if app.reading.ruler else "Reading ruler off", timeout=2)

    # -- looking up and reading aloud -----------------------------------------

    def _word_here(self) -> str:
        """The selection, the word at the cursor or the pacer, the search, or the first word on the page."""
        view = self.view
        found = view.selected_word() or (view.selected_word_at(view.pacing) if view.pacing else "") or view.needle
        if not found and view.lines:
            y = view.ruler if view.ruler is not None else view._nonblank(int(view.scroll_offset.y), 1)
            if y is not None:
                found = view.selected_word_at((view.lines[y][0], view.starts[y]))
        return found.strip()

    def action_lookup(self, word: str = "") -> None:
        from lectern.lookupview import LookupScreen

        word = word or self._word_here()
        if not word:
            self.notify("Select a word to look up: v, then K")
            return
        view = self.view
        place = view.cursor or view.pacing
        near = view.cell_of(place) if place else None
        self.app.push_screen(LookupScreen(word, aids.language_code(self.book.language), near))

    @on(BookView.LookUp)
    def _on_look_up(self, event: BookView.LookUp) -> None:
        self.action_lookup(event.word)

    def action_read_aloud(self) -> None:
        """A: read from the top of the page, or the selection, the pacer's mark following the voice.

        While reading, A pauses; when paused, A reads on; after scrolling away, A first
        brings the page back to the voice. esc stops.
        """
        from lectern import lookup

        app = self.app
        assert isinstance(app, LecternApp)
        if not self.loaded or not self.view.lines:
            return
        if self.speaker and (self.speaker.speaking or self.speaker.paused):
            if self.view.selecting:
                self.stop_reading()  # a new passage chosen: read that instead
            elif self.speaker.speaking and not self._following:
                self.action_follow_voice()
                return
            else:
                self.action_pause_reading()
                if self.speaker.speaking:
                    self.action_follow_voice()
                return
        if self.speaker is None:
            self.speaker = lookup.Speaker(
                lambda index: app.call_from_thread(self._spoken_word, index), lambda: app.call_from_thread(self._spoken_all)
            )
        if not self.speaker.available():
            self.notify("Reading aloud needs a speech program: install espeak-ng (or speech-dispatcher's spd-say); macOS has say", severity="warning", timeout=8)
            return
        view = self.view
        selection = view.selection
        if selection:
            start = selection[0]
            view.stop_selecting()
        else:
            y = view.ruler if view.ruler is not None else view._nonblank(int(view.scroll_offset.y), 1) or 0
            start = (view.lines[y][0], view.starts[y])
        words = view.words_from(start)
        if view._pacer:
            view.stop_pacer()
        self._spoken = [position for position, _ in words]
        self._following = True
        self.speaker.speak([word for _, word in words], 0, app.reading.pace)
        view.follow(self._spoken[0] if self._spoken else None)
        self.notify("Reading aloud: A pauses, esc stops", timeout=3)

    def action_pause_reading(self) -> None:
        if not self.speaker:
            return
        if self.speaker.paused:
            self.speaker.resume()
            self.notify("Reading on", timeout=1)
        elif self.speaker.speaking:
            self.speaker.pause()
            self.notify("Paused; A reads on, esc stops", timeout=2)
        self._update_status()

    def action_stop_reading(self) -> None:
        self.stop_reading()

    def stop_reading(self) -> None:
        if self.speaker:
            self.speaker.stop()
        self.view.follow(None)
        self._update_status()

    def _spoken_word(self, index: int) -> None:
        if not (self.speaker and self.speaker.speaking and 0 <= index < len(self._spoken) and self.is_attached):
            return
        view = self.view
        if self._following and view.pacing and not view._visible(view._line_of(view.pacing)):
            self._following = False  # the reader scrolled away: leave the page where it is
        if self._following:
            view.follow(self._spoken[index])
        else:
            view.pacing = self._spoken[index]
            view.refresh()
        self._update_status()

    def action_follow_voice(self) -> None:
        """Back to the word being read aloud, and keep up with it."""
        if self.speaker and (self.speaker.speaking or self.speaker.paused):
            self._following = True
            self.view.follow(self.view.pacing)
            self._update_status()

    def _spoken_all(self) -> None:
        if self.speaker and self.speaker.error:
            self.notify(f"Reading aloud stopped: {self.speaker.error}", severity="error", timeout=6)
        if self.is_attached:
            self.view.follow(None)
            self._update_status()

    def action_toggle_aids(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        app.set_reading(app.reading.step("enabled", 1))
        self.notify("Reading aids on; space r changes them" if app.reading.enabled else "Reading aids off", timeout=2)

    def action_pacer(self) -> None:
        if self.loaded:
            self.view.focus()
            self.view.toggle_pacer()
            self._update_status()

    # -- formulas ----------------------------------------------------------

    def draw_formulas(self) -> None:
        """Show displayed formulas as pictures, if the terminal can."""
        app = self.app
        assert isinstance(app, LecternApp)
        if self.formulas and app.formula_pictures:
            cell = graphics.cell_size(app.size.width, app.size.height)
            colour = app.get_css_variables()["foreground"]
            self._draw_formulas(self.formulas, cell, colour)
        else:
            self.view.set_pictures({})

    @work(thread=True, exclusive=True, group="formulas")
    def _draw_formulas(self, formulas: dict[int, str], cell: tuple[int, int], colour: str) -> None:
        with self.app.activities.run(f"Drawing {len(formulas)} formulas", quiet=True):  # type: ignore[attr-defined]
            pictures = graphics.formulas(formulas, cell, colour)
        self.app.call_from_thread(self._formulas_drawn, formulas, pictures)

    def _formulas_drawn(self, formulas: dict[int, str], pictures: dict[int, graphics.Picture]) -> None:
        if self.is_attached and formulas is self.formulas:
            self.view.set_pictures(pictures)

    @on(BookView.PicturesPlaced)
    def _on_pictures(self, event: BookView.PicturesPlaced) -> None:
        self.app.send_pictures(event.pictures)  # type: ignore[attr-defined]

    def action_toggle_formulas(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        if not graphics.supported():
            self.notify("This terminal cannot show formulas as pictures")
            return
        app.catalog.set_meta("formulas", "text" if app.formula_pictures else "pictures")
        self.draw_formulas()

    # -- images of the page as the background ------------------------------

    def find_page_images(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        if not self.loaded or app.background_mode != "page":
            return
        if self.page_images:
            self._image_index = None
            self._choose_image()
        else:
            app.show_page_image(None)
            self._look_for_images()

    @work(thread=True, exclusive=True, group="page-images")
    def _look_for_images(self) -> None:
        try:
            with self.app.activities.run("Looking for images", quiet=True):  # type: ignore[attr-defined]
                images = pageimages.find(self.book)
        except Exception:  # the images are a bonus
            images = []
        self.app.call_from_thread(self._images_found, images)

    def _images_found(self, images: list[pageimages.PageImage]) -> None:
        if not self.is_attached:
            return
        self.page_images = images
        if images:
            self._choose_image()
        else:
            self.notify("This page has no images for the background", timeout=3)

    def _choose_image(self) -> None:
        self._image_timer = None
        if not self._image_pinned:
            self._use_image(pageimages.at(self.page_images, self.view.percent / 100))

    def _use_image(self, index: int | None) -> None:
        if index is not None and index != self._image_index:
            self._image_index = index
            self._load_image(index)

    @work(thread=True, exclusive=True, group="page-image")
    def _load_image(self, index: int) -> None:
        # if an image is unusable, the next one may do
        worker = get_current_worker()
        for image in self.page_images[index:] + self.page_images[:index]:
            if worker.is_cancelled:
                return
            try:
                with self.app.activities.run("Loading an image", quiet=True):  # type: ignore[attr-defined]
                    path = pageimages.download(image)
            except OSError:
                continue
            if path:
                self.app.call_from_thread(self._image_loaded, path)
                return

    def _image_loaded(self, path: Path) -> None:
        if self.is_attached:
            self.app.show_page_image(path)  # type: ignore[attr-defined]

    def action_next_page_image(self) -> None:
        if self.page_images:
            self._image_pinned = True
            self._use_image(((self._image_index or 0) + 1) % len(self.page_images))
        else:
            self.notify("No images; turn them on with space b p")

    def _update_status(self) -> None:
        view = self.query_one(BookView)
        app = self.app
        assert isinstance(app, LecternApp)
        progress = app.reading.progress if self.loaded and view.lines else "off"
        left = self._time_left() if progress != "off" else ""
        if progress == "bar":
            self._draw_progress(left)
        if view.flash is not None:
            self.sub_title = "JUMP — " + ("type its label" if len(view.flash) == 2 else f"type two characters: {view.flash}")
            return
        if self.speaker and (self.speaker.speaking or self.speaker.paused):
            if self.speaker.paused:
                state = "paused, A reads on"
            elif not self._following:
                state = "A follows the voice again"
            else:
                state = "A pauses"
            self.sub_title = f"{view.percent}% — reading aloud  {state}  esc stops"
            return
        if view.pacing:
            self.sub_title = f"{view.percent}% — pacer, {view.pace} words a minute  + - speed  esc stop"
            return
        if view.selecting:
            what = "passage" if view.anchor else "sentence"
            self.sub_title = f"SELECT {what} — v: anchor  enter/1-4: highlight  c: note  y: copy  esc: cancel"
            return
        status = f"{view.percent}%"
        if view.paged and view.lines:
            first, last, total = view.pages
            status = f"p. {first} of {total}" if first == last else f"pp. {first}–{last} of {total}"
        if progress == "status":
            status += f" · {left}"
        if view.needle:
            if view.matches:
                status += f"  match {view.match_index + 1}/{len(view.matches)} for “{view.needle}”"
            else:
                status += f"  no matches for “{view.needle}”"
        target = app.quote_target()
        if target:
            status += f"  → {target}"
        self.sub_title = status

    def _chapter_starts(self) -> list[int]:
        if self._chapters is None:
            self._chapters = [] if self.language else text.headings(self.view.paras)
        return self._chapters

    def _time_left(self) -> str:
        """Minutes left in the chapter and in the text, at the reader's own speed."""
        from bisect import bisect_right

        app = self.app
        assert isinstance(app, LecternApp)
        view = self.view
        paras = view.paras
        words = view.words_at()
        chapters = self._chapter_starts()
        para = view.lines[min(int(view.scroll_offset.y), len(view.lines) - 1)][0]
        following = bisect_right(chapters, para)
        chapter_end = chapters[following] if following < len(chapters) else len(paras)
        total = view.words_before_paragraph(len(paras))
        if not self.speed.learned:
            return "learning your speed…"
        wpm = self.speed.wpm or app.reading.pace
        return aids.time_left(view.words_before_paragraph(chapter_end) - words, total - words, wpm)

    def _draw_progress(self, left: str) -> None:
        """A thin bar under the text: how far, and how long is left."""
        app = self.app
        assert isinstance(app, LecternApp)
        view = self.view
        widget = self.query_one("#progress", Static)
        width = view.outer_size.width
        if width and widget.styles.width != width:
            widget.styles.width = width
        total = view.words_before_paragraph(len(view.paras))
        fraction = 1.0 if view.percent >= 100 else view.words_at() / total if total else 0.0
        info = f" {round(fraction * 100)}% · {left}"
        done, rest = aids.bar(fraction, max(4, width - 2 - len(info)))
        colours = app.get_css_variables()
        widget.update(Text.assemble((done, colours.get("accent", "")), (rest, "dim"), (info, "dim")))

    @on(BookView.Scrolled)
    def _on_scrolled(self) -> None:
        if self.loaded and self.view.lines:
            self.speed.observe(self.clock(), self.view.words_at())
        self._update_status()
        if self.page_images and not self._image_timer:
            self._image_timer = self.set_timer(0.6, self._choose_image)

    def _save_position(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        if self.loaded and self.view.lines:
            app.shelf.set_position(self.book.id, self.view.top_paragraph)
            app.history.set_position(self.book.id, self.view.top_paragraph)
        if self.speed.wpm and self.speed.wpm != self._speed_saved:
            app.catalog.set_meta("reading_speed", f"{self.speed.wpm:.1f}")
            self._speed_saved = self.speed.wpm

    def on_screen_suspend(self) -> None:
        self._save_position()

    def on_unmount(self) -> None:
        if self.speaker:
            self.speaker.stop()
        self._save_position()
        self.app.show_page_image(None)  # type: ignore[attr-defined]

    # -- highlights and notes ----------------------------------------------

    @property
    def panel(self) -> NotesPanel:
        return self.query_one(NotesPanel)

    def _refresh_notes(self, select: int | None = None) -> None:
        """Show the annotations, finding their place again if the text changed."""
        app = self.app
        assert isinstance(app, LecternApp)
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
        assert isinstance(app, LecternApp)
        try:
            app.notes.pull(self.book)
        except (OSError, UnicodeDecodeError) as exc:
            app.notify(f"Could not read the note file: {exc}", severity="error", timeout=8)
        self._refresh_notes()

    def _change_notes(self, change: Callable[[Annotations], int | None]) -> int | None:
        """Change the annotations and the note file with them."""
        app = self.app
        assert isinstance(app, LecternApp)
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

    def _annotate(self, start, end, quote: str, colour: str = "") -> Annotation:
        app = self.app
        assert isinstance(app, LecternApp)
        app.keep(self.book)

        def change(store: Annotations) -> int:
            for item in self.highlights:
                same = (item.paragraph, item.start) == start and (item.end_paragraph, item.end) == end
                if quote and same:  # marked before: change that
                    if colour:
                        store.set_colour(item.id, colour)
                    return item.id
            return store.add(self.book.id, start, end, quote, colour or COLOURS[0])

        new = self._change_notes(change)
        return next(item for item in app.annotations.list(self.book.id) if item.id == new)

    @on(BookView.SelectionChanged)
    def _on_selection(self) -> None:
        if self.speaker and (self.speaker.speaking or self.speaker.paused) and self.view.pacing is None:
            self.speaker.stop()  # esc stopped the mark
        self._update_status()

    @on(BookView.Marked)
    def _on_marked(self, event: BookView.Marked) -> None:
        if event.action == "copy":
            self.app.copy_to_clipboard(event.quote)
            self.notify(f"Copied {len(event.quote):,} characters")
            return
        if event.action == "notebook":
            self.quote_to_notebook(self._annotate(event.start, event.end, event.quote))
            return
        if event.action == "chat":
            app = self.app
            assert isinstance(app, LecternApp)
            from lectern import assistantscreen

            if not assistantscreen.target(app):
                self.notify("No chat is open: space k p starts or resumes one")
                return
            if app.quote_to_chat(self.book, self._annotate(event.start, event.end, event.quote)):
                self.notify("Quoted into the chat; press enter there to send")
            return
        item = self._annotate(event.start, event.end, event.quote, event.colour if event.action == "highlight" else "")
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

    def action_flash(self) -> None:
        if self.loaded:
            self.view.focus()
            self.view.start_flash()

    def action_outline(self) -> None:
        paras = self.view.paras
        items = []
        for index in text.headings(paras):
            line = " ".join(paras[index].split())
            items.append(Item(Text(line), line, index))
        if not items:
            self.notify("No headings found in this text")
            return

        def done(index: int | None) -> None:
            if index is not None:
                self.view.scroll_to_paragraph(index)

        self.app.push_screen(PickerScreen("Outline", fuzzy(items), lambda i: "\n\n".join(paras[i : i + 12])), done)

    def action_half_page(self, direction: int) -> None:
        self.view.half_turn(direction)

    def action_focus_panel(self) -> None:
        if self.terminal.running:
            self.terminal.focus()
        else:
            self.panel.show()

    def action_focus_text(self) -> None:
        self.view.focus()

    def action_resize_panel(self, amount: int) -> None:
        if self.panel.shown:
            self.panel.styles.width = min(max(self.panel.outer_size.width + amount, 24), self.size.width // 2)

    def word(self) -> str:
        """The selected passage, or the word at the cursor, or the search."""
        selection = self.view.selection
        if selection and self.view.cursor:
            if self.view.anchor:
                return " ".join(span_text(self.view.paras, *selection).split())
            para, offset = self.view.cursor
            match = re.search(r"\w+", self.view.paras[para][offset:])
            return match.group(0) if match else ""
        return self.view.needle

    def action_comment(self) -> None:
        """Write a note about the paragraph at the top of the page."""
        if self.loaded and self.view.paras:
            top = (self.view.top_paragraph, 0)
            self.panel.edit(self._annotate(top, top, ""))

    def action_notes(self) -> None:
        if self.terminal.running:
            self.terminal.focus()
        elif not self.panel.shown:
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
        assert isinstance(app, LecternApp)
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
        if self.terminal.running:
            self.terminal.focus()
            return
        path = self._note_file()
        if path:
            self._edit(path)

    def action_edit_text(self) -> None:
        if not self.loaded:
            return
        if self.terminal.running:
            self.notify("The editor is already open")
            return
        path = paths.book_path(self.book.id)
        top = self.view.top_paragraph
        raw = gutenberg.read_book(path)
        line = editor.line_of_paragraph(raw, self.view.paras[top], top / len(self.view.paras)) if self.view.paras else 1
        self._edit(path, line, readonly=True)

    # -- the editor beside the text ----------------------------------------

    @property
    def terminal(self) -> TerminalPane:
        return self.query_one(TerminalPane)

    def _edit(self, path: Path, line: int | None = None, readonly: bool = False) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        if not app.edit_outside(path):
            self.panel.hide()
            self._editor_server = None if readonly else editor.server_path()
            try:
                self.terminal.run(editor.command(path, line, readonly, self._editor_server))
            except (OSError, ValueError) as exc:
                self.notify(f"Could not open the editor: {exc}", severity="error", timeout=8)
                return
            self.terminal.focus()
            self.notify("alt+h or ctrl+w h: back to the text, at the quote under the cursor; e: to the editor", timeout=4)
        if not readonly:
            self._note_path, self._note_stamp = path, self._stamp(path)
            if self._watcher is None:
                self._watcher = self.set_interval(1.0, self._watch_notes)

    @staticmethod
    def _stamp(path: Path) -> float | None:
        try:
            return path.stat().st_mtime
        except OSError:
            return None

    def _watch_notes(self) -> None:
        """Take over notes as soon as the editor saves them."""
        if self._note_path is None or self.panel.editing:
            return
        stamp = self._stamp(self._note_path)
        if stamp is not None and stamp != self._note_stamp:
            self._note_stamp = stamp
            self._pull_notes()

    @on(TerminalPane.Exited)
    def _on_editor_exited(self) -> None:
        self._note_path = None
        self.view.focus()
        self._pull_notes()

    @on(TerminalPane.FocusTextRequested)
    def _on_focus_text(self) -> None:
        self.view.focus()
        self._jump_to_cursor_quote()

    def _jump_to_cursor_quote(self) -> None:
        """Show the passage whose quote the editor's cursor is in."""
        path, server = self._note_path, self._editor_server
        if path is None or server is None:
            return
        line = editor.cursor_line(server, path)
        if line is None:
            return
        try:
            found = notes.annotation_at(path.read_text(encoding="utf-8"), line)
        except OSError:
            return
        self._pull_notes()  # the editor may have saved just now
        item = next((item for item in self.highlights if item.id == found), None)
        if item is not None:
            self.view.scroll_to_position((item.paragraph, item.start))

    # -- the notebook ------------------------------------------------------

    def quote_to_notebook(self, item: Annotation) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        note_file = self._note_file()  # the highlight is in it now, with its block id
        app.quote_to_notebook(self.book, item, note_file)

    def action_quote_paragraph(self) -> None:
        """Quote the selection, else the paragraph at the top of the page, into the notebook."""
        if not self.loaded or not self.view.paras:
            return
        selection = self.view.selection if self.view.anchor else None
        if selection:
            start, end = selection
            self.view.stop_selecting()
        else:
            para = self.view.top_paragraph
            start, end = (para, 0), (para, len(self.view.paras[para]))
        quote = span_text(self.view.paras, start, end)
        if quote.strip():
            self.quote_to_notebook(self._annotate(start, end, quote))

    def action_cite_text(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        app.cite_books([self.book], f"BibTeX for “{self.book.short_title}”")

    def action_zotero_text(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        app.send_to_zotero([self.book])

    def on_book_view_open_link(self, message: BookView.OpenLink) -> None:
        """A link in the text: an image is shown, anything else is read here."""
        app = self.app
        assert isinstance(app, LecternApp)
        app.open_location(message.url)

    def on_book_view_reference_action(self, message: BookView.ReferenceAction) -> None:
        """An entry of the references: open it, show its BibTeX, send it to Zotero, or find it online."""
        from lectern import bibliography

        entry = self.view.paras[message.paragraph]
        self._reference_action(bibliography.from_entry(entry), message.action, entry)

    def _reference_action(self, reference: citation.Reference, action: str, entry: str, found: str = "") -> None:
        from lectern import bibliography

        app = self.app
        assert isinstance(app, LecternApp)
        if action == "menu":
            def chosen(choice: str | None) -> None:
                if choice:
                    self._reference_action(reference, choice, entry, found)

            app.push_screen(ReferenceMenu(reference, found), chosen)
            return
        if action == "find":
            self._find_reference(reference, entry)
            return
        if action == "add":
            try:
                key, new = notebook.add_reference(notebook.directory(app.notes), reference)
            except OSError as exc:
                app.notify(f"Could not write references.bib: {exc}", severity="error", timeout=8)
                return
            app.copy_to_clipboard(f"[@{key}]")
            app.notify(f"❝ [@{key}] {'added to' if new else 'already in'} references.bib · key copied")
            return
        if action == "open":
            target = bibliography.target(reference)
            if target:
                app.open_location(target)
            else:
                app.notify("No DOI, arXiv number or address: searching for it")
                self._find_reference(reference, entry)
        elif action == "bibtex":
            text = citation.bibtex(reference)
            app.copy_to_clipboard(text)
            app.push_screen(BibtexScreen(f"BibTeX for “{reference.title[:60]}”", text))
        elif action == "zotero":

            def send() -> None:
                try:
                    zotero.save([reference])
                except Exception as exc:
                    app.call_from_thread(app.notify, f"Zotero: {net.describe(exc)}", severity="error", timeout=8)
                else:
                    app.call_from_thread(app.notify, f"Added “{reference.title[:60]}” to Zotero")

            app.run_worker(send, thread=True)

    def _find_reference(self, reference: citation.Reference, entry: str) -> None:
        """Search Crossref and arXiv for an entry; the reference found replaces it in the menu."""
        from lectern import refsearch

        app = self.app
        assert isinstance(app, LecternApp)
        app.notify(f"🔎 Searching for “{reference.title[:60]}”…", timeout=4)

        def show(matches: list) -> None:
            def take(match) -> None:
                self._reference_action(refsearch.merge(reference, match.reference), "menu", entry, match.source)

            if not matches:
                app.notify(f"Found nothing like “{reference.title[:60]}”", timeout=6)
            elif sure := refsearch.sure(matches):
                take(sure)
            else:
                app.push_screen(FoundReferences(reference.title, matches), lambda index: index is not None and take(matches[index]))

        def search() -> None:
            try:
                with net.client() as http:
                    matches = refsearch.find(http, reference, entry)
            except Exception as exc:
                app.call_from_thread(app.notify, f"Search failed: {net.describe(exc)}", severity="error", timeout=8)
                return
            app.call_from_thread(show, matches)

        app.run_worker(search, thread=True, group="refsearch")

    def action_obsidian(self) -> None:
        app = self.app
        assert isinstance(app, LecternApp)
        if not self.loaded:
            return
        if app.notes.vault is None:
            app.notify("Choose an Obsidian vault first, then press O again")
            app.action_settings("notes")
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

    def action_escape(self) -> None:
        if self.view.needle and not self.query_one("#search", Input).has_focus:
            self.view.clear_search()  # like :nohlsearch
            self._update_status()
        else:
            self.action_back()

    def action_back(self) -> None:
        search = self.query_one("#search", Input)
        if search.has_focus:
            self._hide_search()
        else:
            if self.terminal.running and not self._leaving:
                self._leaving = True
                self.notify("The editor is still open; press again to close it without saving", severity="warning")
                return
            unsaved = self.panel.unsaved()
            if unsaved:
                self._save_note(*unsaved)
            self.app.close_tab(self)  # type: ignore[attr-defined]  # to the previous tab, else the lists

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
        self.query_one(BookView).line_step(1)

    def action_line_up(self) -> None:
        self.query_one(BookView).line_step(-1)

    def action_page_down(self) -> None:
        self.query_one(BookView).turn(1)

    def action_page_up(self) -> None:
        self.query_one(BookView).turn(-1)

    def action_top(self) -> None:
        self.query_one(BookView).to_end(False)

    def action_bottom(self) -> None:
        self.query_one(BookView).to_end(True)


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------


class LecternApp(FeedActions, WorkspaceActions, BrowserActions, ImageActions, BlogActions, PlaygroundActions, MailActions, MediaActions, TrendsActions, Interface, App[None]):
    TITLE = "Lectern"
    CSS = """
    Screen { layers: base leader; }
    LecternApp.see-through BookList, LecternApp.see-through BookView, LecternApp.see-through #query,
    LecternApp.see-through BrowseScreen OptionList, LecternApp.see-through FeedsScreen OptionList,
    LecternApp.see-through NotesPanel OptionList, LecternApp.see-through NoteEditor { background: $background; }
    LecternApp.zen Header, LecternApp.zen Footer, LecternApp.zen ActivityBar, LecternApp.zen #progress { display: none; }
    """
    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", show=False, priority=True),
        Binding("space", "leader", "Menu"),
        Binding("f1", "keys", "Keys", priority=True),  # in the search box too (ctrl+p, the palette, is priority already)
        Binding("Z", "zen", "Zen mode", show=False),
        *workspace.BINDINGS,  # the tabs of open items
    ]

    def __init__(self, db_path: Path | None = None, location: str | None = None) -> None:
        super().__init__()
        self.db_path = db_path or paths.db_path()
        self.conn: sqlite3.Connection = connect(self.db_path)
        self.catalog = Catalog(self.conn)
        self.shelf = Shelf(self.conn)
        self.feeds = feeds.Feeds(self.conn)
        self.mail_accounts = mail.Accounts(self.conn)
        self.annotations = Annotations(self.conn)
        self.notes = notes.Notes(self.conn, self.annotations)
        self.location = location
        self.history = library.History(self.conn, self.catalog)
        self.activities = activity.Activities()
        self.found: dict[tuple, tuple[float, list[Book]]] = {}  # recent searches
        self._leader: leader.LeaderMenu | None = None
        self.see_through = backdrop.SeeThrough()
        self._backdrop_request = 0
        self._sent: dict[int, graphics.Picture] = {}  # pictures the terminal knows
        self._backdrop_file: Path | None = None
        self._backdrop_timer: Timer | None = None
        self._page_image: Path | None = None
        self._last_picker: tuple[Callable[[str], None], str] | None = None
        self.notebook_path: Path | None = None  # the note quotes go to
        self._pending_quote: tuple[Book, Annotation, Path | None] | None = None  # waiting for a note to go to
        self.start_reasons: dict[tuple, dict[int, str]] = {}  # why a start page lists a text

    def on_mount(self) -> None:
        readingthemes.register(self)
        starts.set_arxiv_categories(self.catalog.get_meta(starts.ARXIV_KEY, ""))
        symbols.set_mode(self.catalog.get_meta(symbols.META_KEY, "emoji"))
        self.set_class(self.catalog.get_meta("zen", "") == "on", "zen")
        self.configure_websearch()
        from lectern import newsdesk

        newsdesk.configure(self.catalog.get_meta)  # Settings › News; X joins News when it has a token
        images.configure(self.catalog.get_meta)  # Settings › Images: sources switched off, 4chan's boards, keys
        mediasources.configure()  # YouTube joins Music & video when yt-dlp is on the PATH
        fontpicker.on_start(self, self._write)
        self._apply_theme()
        self.push_screen(MainScreen())
        self.start_feed()  # the Feed, home, above the lists
        self.start_workspace()  # the tabs of open items, those of last time not loaded yet
        self.update_backdrop()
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
        if isinstance(main, MainScreen) and main.members == (sources.GUTENBERG,):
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
        with self.activities.run("Refreshing the Gutenberg catalogue") as busy:
            gutenberg.fetch_catalog(csv_path, progress)
            busy.detail = "indexing"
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
        """Titles may contain brackets, so messages are never markup.

        Warnings and errors carry a sign, so that colour is never the only one."""
        sign = {"warning": "! ", "error": "✗ "}.get(kwargs.get("severity", ""), "")
        super().notify(sign + message if isinstance(message, str) else message, markup=False, **kwargs)

    # -- book actions ------------------------------------------------------

    def open_book(self, book: Book, paragraph: int | None = None) -> None:
        if self.media_open(book, paragraph):  # music or video: played, not read
            return
        picture = images.result_of(book)
        if picture is not None:  # an image of the Images tab: the viewer, with its licence
            from lectern import imageview

            self.push_screen(imageview.ImageScreen(picture))
            return
        listing = github.listing(book.key) if book.source == "github" else None
        if book.source == "github" and book.key.startswith("repo:") and isinstance(self.screen, MainScreen):
            # the list shows what is inside; its README entry is the text
            if book.title != "README":
                listing = book.key.removeprefix("repo:")
        listing = listing or mediasources.listing(book)  # a podcast: its episodes
        if listing and isinstance(self.screen, MainScreen):
            self.screen.descend(listing, book.source)
            if book.source == mediasources.PODCASTS:
                self.notify("Episodes, newest first: enter plays, U queues, f subscribes, backspace goes back", timeout=5)
            return
        if self.show_open_text(book, paragraph):
            return  # its tab was open already
        self.push_screen(ReaderScreen(book, paragraph))

    @work(thread=True, exclusive=True, group="open")
    def open_location(self, value: str) -> None:
        worker = get_current_worker()

        def progress(done: int, total: int | None) -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        from lectern import imageview, media

        if media.track_for(value):  # music or video: played
            self.call_from_thread(self.media_location, value)
            return
        if imageview.looks_like_image(value):
            self.call_from_thread(self.push_screen, imageview.ImageScreen(value.strip()))
            return
        try:
            with self.activities.run(f"Opening {value}"):
                book = sources.open_location(value, paths.book_path, progress)
        except net.Cancelled:
            return
        except Exception as exc:
            if value.startswith(("http://", "https://")) and imageview.is_image_response(value):  # an image without an image's name
                self.call_from_thread(self.push_screen, imageview.ImageScreen(value.strip()))
                return
            if isinstance(exc, net.BookNotAvailable):
                message = f"No readable text at {value}"
            elif isinstance(exc, documents.IsFeed):
                message = "That is a feed: press f in the list, then a, to subscribe"
            else:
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
        """Everything known of a text: its links, notes and reading, each line to act on."""
        self.push_screen(InfoScreen(book))

    @on(events.AppFocus)
    def _regained_focus(self) -> None:
        if isinstance(self.screen, ReaderScreen):
            self.screen.app_focused()
        self._apply_theme()
        self.update_reading_log(quiet=True)

    def _apply_theme(self) -> None:
        """Wear the chosen theme; by default the terminal's colours if it is a kitty with modes."""
        built = theme.build()
        changed = bool(built and built != self.available_themes.get(theme.NAME))
        if changed:
            self.register_theme(built)
            if self.theme == theme.NAME:
                self.refresh_css(animate=False)
        self.wear_theme(self.catalog.get_meta("theme", themepicker.AUTOMATIC), force=changed)

    def wear_theme(self, name: str, force: bool = False) -> None:
        """Put on a theme by name; the automatic choice is kitty's colours if there are any."""
        if name == themepicker.AUTOMATIC:
            name = theme.NAME if theme.NAME in self.available_themes else "textual-dark"
        if name not in self.available_themes or (name == self.theme and not force):
            return
        self.theme = name
        self._write(readingthemes.terminal_background(name))
        self.update_backdrop()
        for screen in self.screen_stack:
            if isinstance(screen, ReaderScreen) and screen.loaded:
                screen.draw_formulas()
                screen.apply_aids()

    def action_choose_theme(self) -> None:
        # ANSI themes leave colours to the terminal: no contrast to compute the aids and backdrop from
        names = sorted(name for name in self.available_themes if "ansi" not in name)
        current = self.catalog.get_meta("theme", themepicker.AUTOMATIC)

        def keep(name: str | None) -> None:
            if name is not None:
                self.catalog.set_meta("theme", name)
                self.notify(f"Theme: {themepicker.label(name)}")

        self.push_screen(themepicker.ThemeScreen(names, current, self.wear_theme), keep)

    # -- backdrop ----------------------------------------------------------

    def get_line_filters(self):
        filters = list(super().get_line_filters())
        # last, as another filter gives the default background a colour
        return [*filters, self.see_through] if self.see_through.enabled else filters

    @property
    def background_mode(self) -> str:
        mode = self.catalog.get_meta("background", "off")
        return mode if mode in backdrop.MODES else "off"

    @property
    def background_dim(self) -> int:
        value = self.catalog.get_meta("background_dim", "")
        return int(value) if value.isdecimal() else backdrop.DEFAULT_DIM

    def set_background(self, mode: str) -> None:
        self.catalog.set_meta("background", mode)
        self.update_backdrop()
        if isinstance(self.screen, ReaderScreen):
            self.screen.find_page_images()

    def update_backdrop(self) -> None:
        """Draw the background the settings ask for, in a moment."""
        if self._backdrop_timer:
            self._backdrop_timer.stop()
        self._backdrop_timer = self.set_timer(0.1, self._update_backdrop)

    def _update_backdrop(self) -> None:
        self._backdrop_timer = None
        mode = self.background_mode
        self._backdrop_request += 1
        self.see_through.enabled = mode != "off"
        self.see_through.background = backdrop.rgb(self.get_css_variables()["background"])
        self.set_class(mode != "off", "see-through")
        image: Path | None = None
        if mode == "image":
            configured = self.catalog.get_meta("background_image", "")
            image = Path(configured).expanduser() if configured else None
        elif mode == "page" and any(isinstance(screen, ReaderScreen) for screen in self.screen_stack):
            image = self._page_image
        if image is None:
            self._clear_backdrop()
            self._redraw()
            return
        variables = self.get_css_variables()
        colours = variables["background"], variables["foreground"]
        self._prepare_backdrop(self._backdrop_request, image, *colours, self.background_dim, self.size.width, self.size.height)

    @work(thread=True, exclusive=True, group="backdrop")
    def _prepare_backdrop(
        self, request: int, image: Path, background: str, foreground: str, dim: int, columns: int, rows: int
    ) -> None:
        try:
            opened = backdrop.open_image(image.read_bytes())
            if backdrop.kitty_supported():
                size = backdrop.pixel_size(columns, rows)
                prepared = backdrop.prepare(opened, size, background, foreground, dim)
                file, cells = backdrop.save(prepared, image, size, background, foreground, dim), None
            else:
                prepared = backdrop.prepare(opened, (columns * 2, rows * 4), background, foreground, dim)
                file, cells = None, backdrop.cell_colours(prepared, columns, rows)
        except (OSError, ValueError) as exc:
            self.call_from_thread(self._backdrop_failed, request, f"Background image: {exc}")
            return
        self.call_from_thread(self._show_backdrop, request, file, cells)

    def _backdrop_failed(self, request: int, message: str) -> None:
        if request == self._backdrop_request:
            self._clear_backdrop()
            self._redraw()
            self.notify(message, severity="warning")

    def _show_backdrop(self, request: int, file: Path | None, cells: list[list[str]] | None) -> None:
        if request != self._backdrop_request:
            return
        self._backdrop_file = file
        for screen in self.screen_stack:
            if isinstance(screen, ReaderScreen):
                screen.view.backdrop = cells
        if file:
            self._write(backdrop.place(file, self.size.width, self.size.height))
        self._redraw()

    def _clear_backdrop(self) -> None:
        if self._backdrop_file:
            self._write(backdrop.remove())
        self._backdrop_file = None
        for screen in self.screen_stack:
            if isinstance(screen, ReaderScreen):
                screen.view.backdrop = None

    def _write(self, sequence: str) -> None:
        if self._driver is not None and not self.is_headless:
            self._driver.write(sequence)
            self._driver.flush()

    def _redraw(self) -> None:
        for screen in self.screen_stack:
            screen.refresh(layout=True)
            for widget in screen.walk_children():
                widget.refresh()

    def forget_backdrop(self) -> None:
        """Free the images in the terminal, after the app has ended."""
        sequence = (backdrop.remove() if self._backdrop_file else "") + graphics.forget(list(self._sent.values()))
        sequence += font.leaving() + readingthemes.leaving()  # kitty's own text size and background
        if sequence and sys.__stdout__ is not None and sys.__stdout__.isatty():
            sys.__stdout__.write(sequence)
            sys.__stdout__.flush()

    @property
    def formula_pictures(self) -> bool:
        return graphics.supported() and self.catalog.get_meta("formulas", "pictures") == "pictures"

    def send_pictures(self, pictures: list[graphics.Picture]) -> None:
        """Make the terminal know pictures it does not know in this size."""
        new = [picture for picture in pictures if self._sent.get(picture.id) != picture]
        for picture in new:
            if self._sent.get(picture.id) is not None:
                self._write(graphics.forget([self._sent[picture.id]]))
            self._sent[picture.id] = picture
        if new:
            self._write("".join(map(graphics.send, new)))
            self._redraw()

    def forget_pictures(self, pictures: list[graphics.Picture]) -> None:
        """Let the terminal free pictures no longer on the screen (they are sent again when they come back)."""
        gone = list({picture.id: picture for picture in pictures if self._sent.get(picture.id) == picture}.values())
        for picture in gone:
            self._sent.pop(picture.id, None)
        if gone:
            self._write(graphics.forget(gone))

    def show_page_image(self, path: Path | None) -> None:
        self._page_image = path
        if self.background_mode == "page":
            self.update_backdrop()

    def on_resize(self) -> None:
        if self.background_mode in ("image", "page"):
            self.update_backdrop()

    def action_background_off(self) -> None:
        self.set_background("off")

    def action_background_transparent(self) -> None:
        self.set_background("transparent")

    def action_background_image(self) -> None:
        def done(value: str | None) -> None:
            if not value:
                return
            path = Path(value.strip().strip("'\"")).expanduser()
            try:
                backdrop.open_image(path.read_bytes())
            except (OSError, ValueError) as exc:
                self.notify(f"{path}: {exc}", severity="error")
                return
            self.catalog.set_meta("background_image", str(path))
            self.set_background("image")

        current = self.catalog.get_meta("background_image", "")
        self.push_screen(OpenScreen("Background image (a file on this computer)", "~/Pictures/…", current), done)

    def action_background_page(self) -> None:
        self.set_background("page")
        if not isinstance(self.screen, ReaderScreen):
            self.notify("Texts are now shown on the images of their page")

    def _change_dim(self, amount: int) -> None:
        dim = min(95, max(30, self.background_dim + amount))
        self.catalog.set_meta("background_dim", str(dim))
        self.notify(f"Background tint {dim}% (more where the text needs it)", timeout=2)
        self.update_backdrop()

    def action_background_stronger(self) -> None:
        self._change_dim(-5)

    def action_background_fainter(self) -> None:
        self._change_dim(5)

    # -- reading aids ------------------------------------------------------

    @property
    def reading(self) -> aids.Settings:
        return aids.Settings.load(self.catalog.get_meta("reading_aids", "{}"))

    def set_reading(self, settings: aids.Settings) -> None:
        self.catalog.set_meta("reading_aids", settings.dump())
        self._apply_aids()

    def _apply_aids(self) -> None:
        for screen in self.screen_stack:
            if isinstance(screen, ReaderScreen):
                screen.apply_aids()

    def action_zen(self) -> None:
        """Zen mode: only the text and the lists, no header, footer or status lines. Z again leaves it."""
        zen = not self.has_class("zen")
        self.set_class(zen, "zen")
        self.catalog.set_meta("zen", "on" if zen else "")
        self.notify("Zen mode: Z (or space a z) brings the rest back" if zen else "Zen mode off", timeout=2)

    def action_reading(self) -> None:
        self.push_screen(ReadingScreen())

    @work(thread=True, exclusive=True, group="font")
    def switch_font(self) -> None:
        """Between OpenDyslexic and the font used before."""
        try:
            with self.activities.run("Changing the font"):
                before = font.current()
                if before == font.DYSLEXIC:
                    font.use(self.catalog.get_meta("font_before", ""))
                else:
                    self.catalog.set_meta("font_before", before)
                    font.use(font.DYSLEXIC)
        except (OSError, subprocess.SubprocessError) as exc:
            self.call_from_thread(self.notify, f"Could not change the font: {exc}", severity="error", timeout=8)
            return
        self.call_from_thread(self._font_switched)

    def _font_switched(self) -> None:
        self._write(font.RELOAD)
        if isinstance(self.screen, ReadingScreen):
            self.screen._fill()

    def action_choose_font(self) -> None:
        fontpicker.choose(self, self._write)

    def action_font_bigger(self) -> None:
        fontpicker.step_size(self, 1, self._write)

    def action_font_smaller(self) -> None:
        fontpicker.step_size(self, -1, self._write)

    def action_font_size_reset(self) -> None:
        fontpicker.step_size(self, 0, self._write)

    # -- leader menu and pickers -------------------------------------------

    async def on_event(self, event: events.Event) -> None:
        if isinstance(event, events.Key):
            if event.key == "down" and isinstance(self.screen, MainScreen) and self.screen.leave_search_box():
                return  # at once, so that the next key goes to the list
            if self.workspace_key(event):
                return  # alt+1…9 (over a program too), g t, g T
            if isinstance(self.focused, TerminalPane) and self._leader is None:
                self.focused.press(event.key, event.character)
                return  # every key is the program's
            if self._leader_key(event.key):
                return
        await super().on_event(event)

    def _leader_key(self, key: str) -> bool:
        """Handle a key for the leader menu; False if it is not for it."""
        if self._leader is None:
            if key != "space" or not self._leader_allowed():
                return False
            self.action_leader()
            return True
        menu = self._leader
        done, name = menu.press(key)
        if done:
            self._leader = None
            menu.remove()
            if name:
                self._run_by_name(name)
        return True

    def _leader_allowed(self) -> bool:
        focused = self.focused
        if isinstance(self.screen, ModalScreen) or isinstance(focused, (Input, TextArea)):
            return False
        return not (isinstance(focused, BookView) and (focused.selecting or focused.flash is not None))

    def action_leader(self) -> None:
        if self._leader is None:
            reading, main, holders = isinstance(self.screen, ReaderScreen), isinstance(self.screen, MainScreen), (self, self.screen)
            self._leader = leader.LeaderMenu(
                leader.menu_for(reading, main, holders), self.size.width, leader.aliases_for(reading, main, holders)
            )
            self.screen.mount(self._leader)

    def _run_by_name(self, name: str) -> None:
        if "(" in name:  # an app action with arguments, such as source('arxiv')
            self.call_later(self.run_action, name)
            return
        for target in (self.screen, self):
            action = getattr(target, f"action_{name}", None)
            if action:
                self.call_later(action)
                return
        self.notify("That is not available here")

    def _pick(self, opener: Callable[[str], None], title: str, finder, show, chosen, initial: str, hint: str = "") -> None:
        """Open a picker and remember it for "resume"."""

        def remember(prompt: str) -> None:
            self._last_picker = (opener, prompt)

        def done(value) -> None:
            if value is None:
                self._pending_quote = None  # no note chosen: the quote waits no longer
                self._pending_image = None
            else:
                chosen(value)

        self.push_screen(PickerScreen(title, finder, show, initial=initial, remember=remember, hint=hint), done)

    def _pick_book(self, opener: Callable[[str], None], title: str, books: list[Book], initial: str) -> None:
        items = [
            Item(Text.assemble(book.short_title, (f" — {book.authors}" if book.authors else "", "dim")), book.label(), book)
            for book in books
        ]
        self._pick(opener, title, fuzzy(items), preview.render, self.open_book, initial)

    def action_find_texts(self, initial: str = "") -> None:
        self._pick_book(self.action_find_texts, "Saved texts", library.saved(self.catalog), initial)

    def action_find_recent(self, initial: str = "") -> None:
        self._pick_book(self.action_find_recent, "Recent", self.history.recent(), initial)

    def action_grep(self, initial: str = "") -> None:
        books = library.saved(self.catalog)

        def find(prompt: str, tick) -> list[Item]:
            if len(prompt.strip()) < 2:
                return []
            return [
                Item(Text.assemble(hit.line, (f"  {hit.book.short_title}", "dim")), hit.line, hit)
                for hit in library.grep(books, prompt.strip(), tick)
            ]

        def show(hit: library.Hit) -> Text:
            paras = text.paragraphs(text.strip_boilerplate(gutenberg.read_book(paths.book_path(hit.book.id))))
            body = "\n\n".join(paras[max(0, hit.paragraph - 1) : hit.paragraph + 4])
            out = Text.assemble((hit.book.short_title, "bold"), f"  ¶{hit.paragraph + 1}\n\n", body)
            self.highlight_words(out)
            return out

        self._pick(
            self.action_grep, f"Grep {len(books)} saved texts", find, show,
            lambda hit: self.open_book(hit.book, hit.paragraph), initial, "words, or \"a phrase\"; capitals make it case-sensitive",
        )

    def highlight_words(self, out: Text) -> None:
        prompt = self._last_picker[1] if self._last_picker else ""
        words = [prompt[1:-1]] if len(prompt) > 2 and prompt[0] == prompt[-1] == '"' else prompt.split()
        for word in (word for word in words if len(word) > 1):
            out.highlight_regex(("" if queries.smartcase(prompt) else "(?i)") + re.escape(word), "black on #f2d86b")

    def action_grep_word(self) -> None:
        word = self.screen.word() if isinstance(self.screen, ReaderScreen) else ""
        self.action_grep(f'"{word}"' if " " in word else word)

    def action_find_notes(self, initial: str = "") -> None:
        items = []
        for hit in library.all_notes(self.annotations, self.catalog):
            quote, note = " ".join(hit.item.quote.split()), " ".join(hit.item.note.split())
            label = Text.assemble((quote[:80], ""), (f"  {note[:80]}" if note else "", "italic"), (f"  {hit.book.short_title}", "dim"))
            items.append(Item(label, f"{quote} {note} {hit.book.short_title} {hit.item.created_at[:10]}", hit))

        def show(hit: library.NoteHit) -> Text:
            return Text.assemble(
                (hit.book.short_title, "bold"), f"\n{hit.item.created_at[:10]} · {hit.item.colour}\n\n",
                (hit.item.quote, "italic"), f"\n\n{hit.item.note}",
            )

        self._pick(
            self.action_find_notes, "Notes and highlights", fuzzy(items), show,
            lambda hit: self.open_book(hit.book, hit.item.paragraph), initial,
        )

    def action_find_todos(self) -> None:
        self.action_find_notes("'TODO")

    def action_resume(self) -> None:
        if self._last_picker:
            opener, prompt = self._last_picker
            opener(prompt)
        else:
            self.notify("No search to resume yet")

    def action_restore(self) -> None:
        recent = self.history.recent(1)
        if recent:
            self.open_book(recent[0])
        else:
            self.notify("Nothing has been read yet")

    def action_calendar(self) -> None:
        if not isinstance(self.screen, CalendarScreen):
            self.push_screen(CalendarScreen())

    def action_daily_note(self) -> None:
        """Today's daily note of the vault, in the notebook's editor."""
        if self.notes.vault is None:
            self.notify("Choose an Obsidian vault first (,): daily notes live there")
            return
        try:
            self.open_notebook(diary.daily_note(self.notes.vault, datetime.now().date()))
        except OSError as exc:
            self.notify(f"Could not make the daily note: {exc}", severity="error", timeout=8)

    def action_open_shelf(self) -> None:
        """The shelf, listed in the Library tab (kind:shelf); on a screen of its own if that tab is hidden."""
        main = self._main()
        if main is None or sources.LIBRARY not in self.visible_tabs():
            self.push_screen(ShelfScreen())
            return
        self.action_home()
        main.show_query(sources.LIBRARY, f"kind:{SHELF_KIND} ")

    def action_open_anything(self) -> None:
        self.push_screen(
            OpenScreen("Read a web page, PDF, EPUB, DOI or arXiv number"),
            lambda value: self.open_location(value) if value else None,
        )

    def action_settings(self, section: str = "") -> None:
        """The one settings screen; on the Library tab it opens at the Library's section."""
        from lectern.ui.settings import SettingsScreen

        if not section and isinstance(self.screen, MainScreen) and self.screen.source == sources.LIBRARY:
            section = "library"
        if not section and isinstance(self.screen, MainScreen) and all(images.handles(m) for m in self.screen.members):
            section = "images"
        if not section and isinstance(self.screen, MainScreen) and all(mediasources.handles(m) for m in self.screen.members):
            section = "media"
        self.push_screen(SettingsScreen(section), self._after_settings)

    def _after_settings(self, changed: bool | None = None) -> None:
        main = self._main()
        if main is not None:
            main.sync_tabs()

    def action_library_settings(self) -> None:
        self.action_settings("library")

    def visible_tabs(self) -> list[str]:
        """The tabs shown, categories and sources, in order (Settings › Tabs)."""
        return source_tabs.visible(self.catalog.get_meta, bool(self.mail_accounts.list()))

    def set_symbols(self, mode: str) -> None:
        """Emoji or plain words in the tabs, rows, status lines and menu."""
        symbols.set_mode(mode)
        self.catalog.set_meta(symbols.META_KEY, symbols.mode)
        main = self._main()
        if main is not None:
            main.sync_tabs()
            main.refresh_results()

    def action_toggle_symbols(self) -> None:
        self.set_symbols("plain" if symbols.emoji() else "emoji")
        self.notify(f"Symbols: {symbols.mode}" + (" 📄 💻 📰" if symbols.emoji() else ""))

    def action_library(self) -> None:
        """Go to the Library tab, leaving the text that is open."""
        while not isinstance(self.screen, MainScreen) and len(self.screen_stack) > 1:
            self.pop_screen()
        if isinstance(self.screen, MainScreen):
            self.screen.query_one("#sources", Tabs).active = sources.LIBRARY

    def action_web_search(self) -> None:
        """Go to the Web search tab, to type a query."""
        while not isinstance(self.screen, MainScreen) and len(self.screen_stack) > 1:
            self.pop_screen()
        if not isinstance(self.screen, MainScreen):
            return
        tab = source_tabs.tab_for(sources.WEBSEARCH, self.visible_tabs())
        if tab:
            self.screen.query_one("#sources", Tabs).active = tab
            self.screen.action_search()
        else:
            self.notify("The Web search tab is hidden: switch it on in Settings (,) › Tabs")

    def edit_outside(self, path: Path) -> bool:
        """Open a file in the Neovim around us or an editor with a window.

        False if the editor needs a terminal of its own.
        """
        parent = editor.parent_command(path)
        try:
            if parent:
                subprocess.run(parent, stdin=subprocess.DEVNULL, check=True, capture_output=True, timeout=10)
                return True
            if editor.has_own_window(path):
                subprocess.Popen(editor.command(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.notify(f"Could not open the editor: {exc}", severity="error", timeout=8)
            return True
        return False

    # -- the notebook ------------------------------------------------------

    def _notebook_screen(self) -> NotebookScreen | None:
        try:
            screen = self.get_screen("notebook")
        except KeyError:
            return None
        return screen if isinstance(screen, NotebookScreen) else None

    def _notebook_folder(self) -> Path | None:
        try:
            return notebook.directory(self.notes)
        except OSError as exc:
            self.notify(f"Could not use the notebook folder: {exc}", severity="error", timeout=8)
            return None

    def action_notebook(self) -> None:
        """Back to the note being edited, else choose one."""
        screen = self._notebook_screen()
        if screen is None:
            self.action_notebook_pick()
        elif self.screen is not screen:
            self.push_screen("notebook")

    def action_notebook_pick(self, initial: str = "") -> None:
        """Choose a rabbit hole or a note in one, or start a rabbit hole."""
        folder = self._notebook_folder()
        if folder is None:
            return
        holes = notebook.holes(folder)
        items = []
        for hole in holes:
            inside = notebook.notes_in(hole)
            items.append(Item(Text.assemble(("▸ ", "bold"), (hole.name, "bold"), (f"  {len(inside)} notes", "dim")), hole.name, ("hole", hole)))
            items += [
                Item(Text.assemble((f"  {hole.name} › ", "dim"), note.stem), f"{hole.name} {note.stem}", note) for note in inside
            ]
        items += [Item(Text.assemble(note.stem, ("  loose", "dim")), note.stem, note) for note in notebook.loose(folder)]

        def find(prompt: str, tick) -> list[Item]:
            found = fuzzy(items)(prompt, tick)
            name = prompt.strip()
            if name and not any(hole.name.lower() == name.lower() for hole in holes):
                found.append(Item(Text.assemble(("+ new rabbit hole: ", "bold"), name), name, ("new-hole", name)))
            return found

        self._pick(
            self.action_notebook_pick, f"Rabbit holes · {folder}", find, self._notebook_preview, self._notebook_chosen, initial,
            "a rabbit hole or a note; a new name starts a rabbit hole",
        )

    def _notebook_preview(self, value) -> Text:
        if isinstance(value, tuple):
            kind, target = value[0], value[-1]
            if kind == "hole":
                inside = notebook.notes_in(target)
                return Text("\n".join([target.name, "", *(note.stem for note in inside)] or ["(no notes yet)"]))
            return Text(f"Start “{target}”" if kind == "new-hole" else f"A new note “{target}”", style="dim")
        try:
            return Text(value.read_text(encoding="utf-8")[:20_000])
        except OSError as exc:
            return Text(str(exc))

    def _notebook_chosen(self, value) -> None:
        folder = self._notebook_folder()
        if folder is None:
            return
        try:
            if isinstance(value, Path):
                self.open_notebook(value)
            elif value[0] == "new-hole":
                self.pick_in_hole(notebook.create_hole(folder, value[1], self.notes.vault))
            elif value[0] == "hole":
                notebook.refresh_index(value[1], self.notes.vault)  # notes made in Obsidian meanwhile
                self.pick_in_hole(value[1])
            elif value[0] == "new-note":
                self.open_notebook(notebook.create(folder, value[2], value[1], self.notes.vault))
        except OSError as exc:
            self.notify(f"Could not use the notebook: {exc}", severity="error", timeout=8)

    def action_notebook_hole(self) -> None:
        """The notes of the rabbit hole of the note being edited."""
        folder = self._notebook_folder()
        hole = notebook.hole_of(folder, self.notebook_path) if folder and self.notebook_path else None
        if hole is None:
            self.action_notebook_pick()
        else:
            self.pick_in_hole(hole)

    def pick_in_hole(self, hole: Path, initial: str = "") -> None:
        """Choose a note of a rabbit hole, its index, or name a new note."""
        inside = notebook.notes_in(hole)
        items = [Item(Text.assemble(("Index", "bold"), ("  the map of this rabbit hole", "dim")), f"index {hole.name}", notebook.index(hole))]
        items += [Item(Text(note.relative_to(hole).with_suffix("").as_posix()), note.stem, note) for note in inside]

        def find(prompt: str, tick) -> list[Item]:
            found = fuzzy(items)(prompt, tick)
            title = prompt.strip()
            if title and not any(note.stem.lower() == title.lower() for note in inside):
                found.append(Item(Text.assemble(("+ new note: ", "bold"), title), title, ("new-note", hole, title)))
            return found

        self._pick(
            lambda prompt: self.pick_in_hole(hole, prompt), f"Rabbit hole · {hole.name}", find, self._notebook_preview,
            self._notebook_chosen, initial, "a note, or a title for a new one",
        )

    def open_notebook(self, value: Path | str, line: int | None = None) -> None:
        folder = self._notebook_folder()
        if folder is None:
            return
        try:
            path = notebook.create(folder, value) if isinstance(value, str) else value
        except OSError as exc:
            self.notify(f"Could not make the note: {exc}", severity="error", timeout=8)
            return
        if self._pending_quote is not None:  # the note was chosen for a quote: finish it, stay reading
            pending, self._pending_quote = self._pending_quote, None
            self.notebook_path = path
            self.quote_to_notebook(*pending)
            return
        if self._pending_image is not None:  # the same for an image
            self.notebook_path = path
            self.insert_pending_image()
            return
        screen = self._notebook_screen()
        if screen is not None and screen.terminal.running:
            if screen.path != path and not screen.open(path):
                self.notify("The notebook's editor is busy; save or close its note first", severity="warning")
                return
            if line:
                editor.goto_line(screen.server, line)
        else:
            if screen is not None:
                self.uninstall_screen("notebook")
            if self.edit_outside(path):  # the Neovim around the app, or a windowed editor
                self.notebook_path = path
                return
            screen = NotebookScreen(path, line)
            self.install_screen(screen, "notebook")
        self.notebook_path = path
        if self.screen is not screen:
            self.push_screen("notebook")

    def close_notebook(self) -> None:
        screen = self._notebook_screen()
        if screen is None:
            return
        if self.screen is screen:
            self.pop_screen()
        if screen not in self.screen_stack:
            self.uninstall_screen("notebook")

    def quote_to_notebook(self, book: Book, item: Annotation, note_file: Path | None) -> None:
        """Add a quote to the note last opened in the notebook.

        Without one yet, the notebook's picker asks where it goes, and the quote
        goes there once a note is chosen or made.
        """
        path = self.notebook_path
        if path is None or not path.exists():
            self._pending_quote = (book, item, note_file)
            self.notify("Choose the note this quote goes to (or name a new one)")
            self.action_notebook_pick()
            return
        folder = self._notebook_folder()
        if folder is None:
            return
        try:
            key = notebook.cite(folder, book, datetime.now(UTC).date().isoformat())
        except (OSError, NotImplementedError) as exc:
            self.notify(f"No citation: {exc}", severity="warning")
            key = ""
        source = notebook.link(note_file, self.notes.vault, f"gt-{item.id}", book.short_title) if note_file else book.short_title
        lines = notebook.quote_block(item.quote, source, item.paragraph, key)
        screen = self._notebook_screen()
        try:
            if not (screen and screen.terminal.running and screen.path == path and editor.append_lines(screen.server, path, lines)):
                notebook.append(path, lines)
        except OSError as exc:
            self.notify(f"Could not add the quote: {exc}", severity="error", timeout=8)
            return
        self.notify(f"Quoted in “{path.stem}”")
        self.tab_quoted(book.id, path)  # the text's tab joins the note's rabbit hole
        if isinstance(self.screen, ReaderScreen):
            self.screen._update_status()

    def quote_target(self) -> str:
        """Where quotes go, for the reader's status: "RSI › Gödel machines"."""
        path = self.notebook_path
        if path is None:
            return ""
        cached = getattr(self, "_quote_target", None)
        if cached and cached[0] == path:
            return cached[1]
        try:
            folder = notebook.directory(self.notes)
            hole = notebook.hole_of(folder, path)
        except (OSError, ValueError):
            hole = None
        target = f"{hole.name} › {path.stem}" if hole is not None and hole.name != path.stem else path.stem
        self._quote_target = (path, target)
        return target

    # -- quick notes, the reading log and the vault ------------------------

    def _vault(self) -> Path | None:
        vault = self.notes.vault
        if vault is None or not vault.is_dir():
            self.notify("Choose an Obsidian vault first (,)")
            return None
        return vault

    def _reading_here(self) -> tuple[Book, int] | None:
        """The text being read and the paragraph at the top of its page."""
        screen = self.screen
        if isinstance(screen, ReaderScreen) and screen.loaded and screen.view.paras:
            return screen.book, screen.view.top_paragraph
        return None

    def _place_link(self, book: Book, paragraph: int) -> str:
        """A link to a paragraph of a text: its highlight there, else its note file."""
        label = f"{book.short_title} ¶{paragraph + 1}"
        try:
            self.notes.pull(book)
            path = self.notes.push(book, create=True)
        except (OSError, UnicodeDecodeError):
            return label
        if path is None:
            return label
        here = [item for item in self.annotations.list(book.id) if item.paragraph == paragraph]
        return vaults.wiki_link(self.notes.vault, path, label, f"#^gt-{here[0].id}" if here else "")

    def action_quick_note(self, inbox: bool = False) -> None:
        """A fleeting note for today's daily note (or the inbox), from anywhere."""
        vault = self._vault()
        if vault is None:
            return
        here = self._reading_here()

        def save(result: tuple[str, bool] | None) -> None:
            if not result:
                return
            words, to_inbox = result
            link = self._place_link(*here) if here else ""
            target = vault / self.catalog.get_meta("inbox_note", diary.INBOX) if to_inbox else None
            try:
                path = diary.capture(vault, words, datetime.now(), link, target)
            except OSError as exc:
                self.notify(f"Could not save the note: {exc}", severity="error", timeout=8)
                return
            self.notify(f"Noted in “{path.stem}”")

        self.push_screen(quicknote.QuickNoteScreen(inbox, here[0].short_title if here else ""), save)

    def action_quick_inbox(self) -> None:
        self.action_quick_note(inbox=True)

    def action_capture(self) -> None:
        self.action_quick_note()

    def action_chat(self) -> None:
        """Back to the running chat (Claude Code or OpenCode), else choose one."""
        from lectern import assistantscreen

        assistantscreen.back(self)

    def action_chat_pick(self, initial: str = "") -> None:
        """Rabbit holes and their chats: resume one, or start one."""
        from lectern import assistantscreen

        assistantscreen.pick(self, initial)

    def action_ask_claude(self) -> None:
        """A chat with Claude Code, with lectern's MCP tools and what is being read."""
        from lectern import assistantscreen

        assistantscreen.ask(self, "claude")

    def action_ask_opencode(self) -> None:
        """A chat with OpenCode, with lectern's MCP tools and what is being read."""
        from lectern import assistantscreen

        assistantscreen.ask(self, "opencode")

    def quote_to_chat(self, book: Book, item: Annotation) -> bool:
        """Paste a passage with its citation into the running chat's prompt, unsent."""
        from lectern import assistantscreen

        quoted = assistantscreen.quote(self, book, item)
        if quoted:
            self.tab_quoted_into_chat(book.id)  # the text's tab joins the chat's rabbit hole
        return quoted

    def action_agenda(self) -> None:
        """The calendar's week, with the tasks due."""
        screen = self.screen if isinstance(self.screen, CalendarScreen) else CalendarScreen()
        screen.agenda = True
        if screen is self.screen:
            screen._draw()
        else:
            self.push_screen(screen)

    def update_reading_log(self, quiet: bool = False, day=None) -> Path | None:
        """Write what was read and highlighted on a day (today) into its daily note."""
        vault = self.notes.vault
        if vault is None or not vault.is_dir():
            if not quiet:
                self.notify("Choose an Obsidian vault first (,): daily notes live there")
            return None
        day = day or datetime.now().date()

        def note_of(book_id: int) -> Path | None:
            book = self.catalog.find(book_id)
            try:
                return self.notes.find(book) if book else None
            except OSError:
                return None

        try:
            path = diary.write_log(vault, self.conn, day, note_of)
        except (OSError, UnicodeDecodeError, sqlite3.Error) as exc:
            if not quiet:
                self.notify(f"Could not write the reading log: {exc}", severity="error", timeout=8)
            return None
        if not quiet:
            self.notify(f"Reading log in “{path.stem}”" if path else "Nothing read or highlighted that day")
        return path

    def action_reading_log(self) -> None:
        self.update_reading_log()

    _quit_asked = 0.0  # when q last asked "again to quit?"

    async def action_quit_twice(self) -> None:
        """q on the lists and the Feed: quit when pressed again within QUIT_AGAIN seconds."""
        now = time.monotonic()
        if now - self._quit_asked < QUIT_AGAIN:
            await self.action_quit()
            return
        self._quit_asked = now
        self.notify("Press q again to quit (esc on the Feed goes back to the lists)", timeout=QUIT_AGAIN)

    async def action_quit(self) -> None:
        self.update_reading_log(quiet=True)
        self.workspace.save()  # the open tabs, with their places, for next time
        self.stop_media()  # no player is left playing
        await super().action_quit()

    def _current_note(self) -> Path | None:
        """The note of the text being read, else the note last opened in the notebook."""
        if isinstance(self.screen, ReaderScreen):
            try:
                return self.notes.find(self.screen.book)
            except OSError:
                return None
        return self.notebook_path if self.notebook_path and self.notebook_path.exists() else None

    def _vault_preview(self, value) -> Text:
        if isinstance(value, tuple) and value and value[0] == "tag":
            return Text("\n".join(path.stem for path in value[2]))
        if isinstance(value, tuple) and value and value[0] == "link":
            value = (value[3], None) if value[3] else None
            if value is None:
                return Text("Not in the vault yet: enter makes the note in the notebook", style="dim")
        path, line = value if isinstance(value, tuple) else (value, None)
        content = path.read_text(encoding="utf-8", errors="replace")
        lines = content.split("\n")
        start = max(0, (line or 1) - 6)
        out = Text.assemble((path.stem, "bold"), (f"  {line and f'line {line}' or ''}\n\n", "dim"))
        for number, row in enumerate(lines[start : start + 400], start + 1):
            out.append(row + "\n", style="reverse" if number == line else "")
        self.highlight_words(out)
        return out

    def _vault_chosen(self, value) -> None:
        vault = self.notes.vault
        if isinstance(value, tuple) and value and value[0] == "obsidian":
            target = value[1]
            if isinstance(target, tuple) and target and target[0] == "tag":
                return
            if isinstance(target, tuple) and target and target[0] == "link":
                target = (target[3], None)
            path = target[0] if isinstance(target, tuple) else target
            if path is None:
                return
            try:
                notes.open_url(notes.obsidian_url(path))
            except (OSError, subprocess.SubprocessError) as exc:
                self.notify(f"Could not open Obsidian: {exc}", severity="error", timeout=8)
            return
        if isinstance(value, tuple) and value and value[0] == "tag":
            self.pick_paths(f"#{value[1]}", value[2])
        elif isinstance(value, tuple) and value and value[0] == "link":
            self.follow_link(value[1], value[2], value[3])
        elif vault is not None:
            path, line = value if isinstance(value, tuple) else (value, None)
            self.open_notebook(path, line)

    def _pick_vault(self, opener: Callable[[str], None], title: str, finder, initial: str, hint: str = "") -> None:
        def remember(prompt: str) -> None:
            self._last_picker = (opener, prompt)

        self.push_screen(
            vaultpicker.VaultPicker(f"{title} · enter edits, ctrl+o opens in Obsidian", finder, self._vault_preview,
                                    initial=initial, remember=remember, hint=hint),
            lambda value: self._vault_chosen(value) if value is not None else None,
        )

    def _note_item(self, vault: Path, path: Path) -> Item:
        folder = path.parent.relative_to(vault).as_posix() if path.parent != vault else ""
        return Item(Text.assemble(path.stem, (f"  {folder}" if folder else "", "dim")), path.relative_to(vault).with_suffix("").as_posix(), (path, None))

    def action_vault_search(self, initial: str = "") -> None:
        """Every note of the vault by title, and every line that has the words."""
        vault = self._vault()
        if vault is None:
            return

        def find(prompt: str, tick) -> list[Item]:
            paths_ = sorted(vaults.notes(vault), key=lambda path: path.stat().st_mtime, reverse=True)
            found = fuzzy([self._note_item(vault, path) for path in paths_])(prompt, tick)
            words = " ".join(word.strip("'^$") for word in prompt.split() if not word.startswith("!"))
            if len(words) >= 3:
                for path, line, text_ in vaults.grep(paths_, words, tick, 500, vault):
                    found.append(Item(Text.assemble((f"{path.stem}:{line}  ", "dim"), text_[:200]), text_, (path, line)))
            return found

        self._pick_vault(self.action_vault_search, f"Vault · {vault.name}", find, initial, "a title, or words in the notes")

    def pick_paths(self, title: str, paths_: list[Path], initial: str = "") -> None:
        vault = self.notes.vault
        if vault is None:
            return
        paths_ = sorted(paths_, key=lambda path: path.stat().st_mtime if path.exists() else 0, reverse=True)
        self._pick_vault(lambda prompt: self.pick_paths(title, paths_, prompt), title, fuzzy([self._note_item(vault, path) for path in paths_]), initial)

    def action_vault_tags(self, initial: str = "") -> None:
        """The tags of the vault; one lists its notes."""
        vault = self._vault()
        if vault is None:
            return

        def find(prompt: str, tick) -> list[Item]:
            items = [
                Item(Text.assemble((f"#{name}", "bold"), (f"  {len(paths_)}", "dim")), name, ("tag", name, paths_))
                for name, paths_ in vaults.tags(vaults.scan(vault)).items()
            ]
            return fuzzy(items)(prompt.lstrip("#"), tick)

        self._pick_vault(self.action_vault_tags, f"Tags · {vault.name}", find, initial)

    def action_backlinks(self, initial: str = "") -> None:
        """The notes that link to this text's note, or to the note of the notebook."""
        vault = self._vault()
        if vault is None:
            return
        target = self._current_note()
        if target is None or not target.is_relative_to(vault):
            self.notify("No note of the vault here: open a text with notes, or a note of the notebook")
            return

        def find(prompt: str, tick) -> list[Item]:
            items = []
            for note, link in vaults.backlinks(vault, target, vaults.scan(vault)):
                try:
                    row = note.path.read_text(encoding="utf-8", errors="replace").split("\n")[link.line - 1].strip()
                except (OSError, IndexError):
                    row = ""
                items.append(Item(Text.assemble((note.path.stem, "bold"), (f":{link.line}  ", "dim"), row[:200]), f"{note.path.stem} {row}", (note.path, link.line)))
            return fuzzy(items)(prompt, tick)

        self._pick_vault(lambda prompt: self.action_backlinks(prompt), f"Backlinks of “{target.stem}”", find, initial)

    def action_follow_link(self, initial: str = "") -> None:
        """The wiki links of the note (the one under Neovim's cursor first); one opens where it leads."""
        vault = self._vault()
        if vault is None:
            return
        source = self._current_note()
        if source is None:
            self.notify("No note here: open one in the notebook (space n o) or a daily note (space D)")
            return
        try:
            parsed = vaults.parse(source, source.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            self.notify(f"Could not read the note: {exc}", severity="error", timeout=8)
            return
        screen = self._notebook_screen()
        cursor = editor.cursor_line(screen.server, source) if screen and screen.terminal.running and screen.path == source else None
        links = sorted(parsed.links, key=lambda link: (link.line != cursor, link.line))
        if not links:
            self.notify(f"“{source.stem}” has no links")
            return
        scanned = vaults.scan(vault)
        if cursor is not None and sum(link.line == cursor for link in links) == 1:
            self.follow_link(source, links[0], vaults.resolve(vault, links[0].target, source, scanned))
            return
        items = []
        for link in links:
            path = vaults.resolve(vault, link.target, source, scanned)
            shown = link.target + link.anchor
            items.append(Item(
                Text.assemble(shown, (f"  {link.label}" if link.label else "", "italic"), (f"  line {link.line}", "dim"), ("" if path else "  (new)", "yellow")),
                f"{shown} {link.label}", ("link", source, link, path),
            ))
        self._pick_vault(self.action_follow_link, f"Links in “{source.stem}”", fuzzy(items), initial)

    def follow_link(self, source: Path, link: vaults.Link, path: Path | None) -> None:
        """Go where a wiki link leads: a highlight opens its text, a note the editor; a new name makes a note."""
        if path is None:
            folder = self._notebook_folder()
            if folder is None:
                return
            try:
                path = notebook.create(folder, Path(link.target).name)
            except OSError as exc:
                self.notify(f"Could not make the note: {exc}", severity="error", timeout=8)
                return
        block = re.fullmatch(r"#\^gt-(\d+)", link.anchor)
        book_id = notes.file_id(path)
        if block and book_id is not None:
            row = self.conn.execute("SELECT paragraph FROM annotations WHERE id = ? AND book_id = ?", (int(block.group(1)), book_id)).fetchone()
            book = self.catalog.find(book_id)
            if row and book:
                self.open_book(book, row["paragraph"])
                return
        try:
            line = vaults.anchor_line(path.read_text(encoding="utf-8", errors="replace"), link.anchor)
        except OSError:
            line = None
        self.open_notebook(path, line)

    def action_obsidian_note(self) -> None:
        """Open the current note in Obsidian."""
        path = self._current_note()
        if path is None:
            self.notify("No note here")
            return
        try:
            notes.open_url(notes.obsidian_url(path))
        except (OSError, subprocess.SubprocessError) as exc:
            self.notify(f"Could not open Obsidian: {exc}", severity="error", timeout=8)

    # -- citations and Zotero ----------------------------------------------

    def _references(self, books: list[Book]) -> list[citation.Reference]:
        return [citation.from_book(book) for book in books]

    def cite_books(self, books: list[Book], title: str) -> None:
        """Show BibTeX for texts, copy it, and offer to save it."""
        try:
            text_ = citation.bibliography(self._references(books))
        except Exception as exc:
            self.notify(f"Could not make BibTeX: {exc}", severity="error", timeout=8)
            return
        self.copy_to_clipboard(text_)
        self.push_screen(BibtexScreen(title, text_))

    def _all_books(self) -> list[Book]:
        """Every text on the shelf, read, or with notes, once each."""
        seen: dict[int, Book] = {}
        for book in [*[entry.book for entry in self.shelf.list()], *self.history.recent(10_000)]:
            seen.setdefault(book.id, book)
        for hit in library.all_notes(self.annotations, self.catalog):
            seen.setdefault(hit.book.id, hit.book)
        return list(seen.values())

    def action_cite_all(self) -> None:
        self.cite_books(self._all_books(), "BibTeX for every text on the shelf, read or annotated")

    def action_cite_shelf(self) -> None:
        self.cite_books([entry.book for entry in self.shelf.list()], "BibTeX for the shelf")

    def action_zotero_all(self) -> None:
        self.send_to_zotero([entry.book for entry in self.shelf.list()])

    @work(thread=True, group="zotero")
    def send_to_zotero(self, books: list[Book]) -> None:
        if not books:
            self.call_from_thread(self.notify, "Nothing to send")
            return
        try:
            with self.activities.run(f"Sending {len(books)} to Zotero"):
                if not zotero.running():
                    self.call_from_thread(
                        self.notify, "Zotero is not running (or its connector is off): start Zotero desktop", severity="warning", timeout=8,
                    )
                    return
                zotero.save(self._references(books))
        except Exception as exc:
            self.call_from_thread(self.notify, f"Zotero: {net.describe(exc)}", severity="error", timeout=8)
            return
        self.call_from_thread(self.notify, f"Added {len(books)} to Zotero" if len(books) > 1 else f"Added “{books[0].short_title}” to Zotero")

    def action_zotero_search(self, initial: str = "") -> None:
        """Find an item of the Zotero library and read it."""

        def find(prompt: str, tick) -> list[Item]:
            if len(prompt.strip()) < 2:
                return []
            return [
                Item(Text.assemble(ref.title, (f" — {'; '.join(ref.authors[:3])} {ref.year}", "dim")), ref.title, ref)
                for ref in zotero.search(prompt.strip())
            ]

        def show(ref: citation.Reference) -> Text:
            return Text.assemble((ref.title, "bold"), f"\n{'; '.join(ref.authors)}\n{ref.year}\n\n{ref.doi or ref.url}")

        def chosen(ref: citation.Reference) -> None:
            where = ref.arxiv or ref.doi or ref.url
            if where:
                self.open_location(where)
            else:
                self.notify("That item has no DOI, arXiv number or URL to read")

        self._pick(self.action_zotero_search, "Zotero library", find, show, chosen, initial, "words of title, author, year…")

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
            with self.activities.run(f"Downloading “{book.short_title}”"):
                sources.fetch(book, paths.book_path(book.id), progress)
        except net.Cancelled:
            return
        except net.BookNotAvailable:
            self.call_from_thread(self.notify, f"“{book.short_title}” has no plain-text edition; kept on shelf without a file", severity="warning", timeout=8)
        except Exception as exc:
            self.call_from_thread(self.notify, f"Download of “{book.short_title}” failed: {net.describe(exc)}", severity="error", timeout=8)
        else:
            self.call_from_thread(self.notify, f"Saved “{book.short_title}” locally")
