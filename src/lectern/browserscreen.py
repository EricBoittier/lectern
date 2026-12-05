"""The app's actions for browsers and web search; mixed into the app class.

- ``find_browser``: a picker of open tabs, reading lists, bookmarks and history
- ``browser_tabs``: the same, open tabs only
- ``open_in_browser``: the text being read (or the one highlighted) in the default browser
- ``open_in_browser_choose``: the same, in a browser chosen from a list
- ``browser_links``: the links of the text being read, to open one in the browser
- ``search_in_browser``: what is typed in the search box, on the engine's own page
- ``websearch_engine``: choose the search engine (and give what it needs)
- ``websearch_key``: give or change the API key of the engine in use
"""

from __future__ import annotations

import re
from collections.abc import Callable

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, Static

from lectern import browsers, websearch
from lectern.catalog import Book
from lectern.picker import Item, fuzzy

_URL = re.compile(r"https?://[^\s<>\"'()\[\]{}|\\^`]+")


class AskScreen(ModalScreen[str | None]):
    """Asks for one line: an address, an ID or (hidden) a key."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    DEFAULT_CSS = """
    AskScreen { align: center middle; }
    AskScreen > Vertical {
        width: 80; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    AskScreen .hint { color: $text-muted; }
    """

    def __init__(self, prompt: str, hint: str = "", value: str = "", password: bool = False, placeholder: str = "") -> None:
        super().__init__()
        self.prompt, self.hint, self.value, self.password, self.placeholder = prompt, hint, value, password, placeholder

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.prompt)
            yield Input(self.value, password=self.password, placeholder=self.placeholder, id="answer")
            if self.hint:
                yield Static(self.hint, classes="hint")

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value.strip() or None)


def links_in(content: str) -> list[str]:
    """The web addresses in a text, in order, each once."""
    found = (match.group(0).rstrip(".,;:!?*_") for match in _URL.finditer(content))
    return list(dict.fromkeys(url for url in found if len(url) > len("https://x.y")))


class BrowserActions:
    """Browsers and web search; mixed into the app class."""

    # -- what is being read ----------------------------------------------

    def _browser_book(self) -> Book | None:
        screen = self.screen  # type: ignore[attr-defined]
        book = getattr(screen, "book", None)
        if isinstance(book, Book):
            return book
        current = getattr(screen, "current_book", None)
        return current() if callable(current) else None

    def _typed_query(self) -> str:
        try:
            from lectern.ui import tabs

            typed = self.screen.query_one("#query", Input).value  # type: ignore[attr-defined]
            return tabs.narrow(typed, self.screen.members)[1].strip()  # type: ignore[attr-defined]  # without in:hn
        except Exception:  # noqa: BLE001 - not the search screen
            return ""

    def _send_url(self, url: str, browser: str | None = None) -> None:
        try:
            used = browsers.send_to_browser(url, browser)
        except (OSError, ValueError) as exc:
            self.notify(f"Could not open the browser: {exc}", severity="error")  # type: ignore[attr-defined]
            return
        self.notify(f"Opened in {used}", timeout=3)  # type: ignore[attr-defined]

    def _current_url(self) -> str | None:
        book = self._browser_book()
        if book is not None:
            url = book.url
            return url if url.startswith(("http://", "https://")) else None
        typed = self._typed_query()
        return websearch.search_page(typed) if typed else None

    # -- send to a browser -------------------------------------------------

    def action_open_in_browser(self) -> None:
        """The text being read, or highlighted, in the default browser."""
        url = self._current_url()
        if url is None:
            self.notify("Nothing here has a web address")  # type: ignore[attr-defined]
            return
        self._send_url(url)

    def action_open_in_browser_choose(self, url: str | None = None) -> None:
        """The same, in a browser chosen from those installed."""
        url = url or self._current_url()
        if url is None:
            self.notify("Nothing here has a web address")  # type: ignore[attr-defined]
            return
        running = {browser.id for browser in browsers.running()}
        items = [Item(Text("Default browser"), "default", None)] + [
            Item(Text.assemble(browser.name, ("  running" if browser.id in running else "", "dim")), browser.name, browser.id)
            for browser in browsers.installed()
        ]
        self._pick(  # type: ignore[attr-defined]
            lambda prompt: self.action_open_in_browser_choose(url), "Open in…", fuzzy(items),
            lambda value: url, lambda value: self._send_url(url, value), "",
        )

    def action_search_in_browser(self) -> None:
        """What is typed in the search box, on the search engine's own page."""
        typed = self._typed_query()
        if not typed:
            word = getattr(self.screen, "word", None)  # type: ignore[attr-defined]
            typed = word() if callable(word) else ""
        if not typed:
            self.notify("Type something to search for first")  # type: ignore[attr-defined]
            return
        self._send_url(websearch.search_page(typed))

    def _open_link(self, url: str) -> None:
        from lectern import imageview

        if imageview.looks_like_image(url):
            self.push_screen(imageview.ImageScreen(url))  # type: ignore[attr-defined]
        else:
            self._send_url(url)

    def action_browser_links(self, initial: str = "") -> None:
        """The links of the text being read; enter opens one in the browser."""
        from lectern import paths

        book = self._browser_book()
        if book is None:
            self.notify("Open a text first")  # type: ignore[attr-defined]
            return
        path = paths.book_path(book.id)
        try:
            content = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        except OSError:
            content = ""
        urls = links_in(content)
        if book.url.startswith(("http://", "https://")) and book.url not in urls:
            urls.insert(0, book.url)
        if not urls:
            self.notify("This text has no links")  # type: ignore[attr-defined]
            return
        items = [Item(Text(url), url, url) for url in urls]
        self._pick(  # type: ignore[attr-defined]
            self.action_browser_links, f"Links in “{book.short_title}”", fuzzy(items), lambda url: url, self._open_link, initial,
            "enter: an image is shown here, any other link opens in the default browser",
        )

    # -- tabs, bookmarks, history -----------------------------------------

    def action_find_browser(self, initial: str = "", kinds: tuple[str, ...] = ()) -> None:
        """Open tabs, reading lists, bookmarks and history of every browser."""
        loaded: list[list[Item]] = []

        def notify(message: str) -> None:
            self.call_from_thread(self.notify, message, severity="warning", timeout=10)  # type: ignore[attr-defined]

        def find(prompt: str, tick: Callable[[], None]) -> list[Item]:
            if not loaded:
                messages: list[str] = []
                links = browsers.everything(messages.append, tick)
                if kinds:
                    links = [link for link in links if link.kinds & set(kinds)]
                for message in dict.fromkeys(messages):
                    notify(message)
                if not links:
                    notify(browsers.EMPTY_HELP)
                loaded.append([
                    Item(
                        Text.assemble(link.title[:100], (f"  {link.label()}", "dim"), (f"  {link.folder}" if link.folder else "", "italic dim")),
                        f"{link.title} {link.url} {link.label()} {link.folder}", link,
                    )
                    for link in links
                ])
            return fuzzy(loaded[0])(prompt, tick)

        title = "Open tabs" if kinds == ("tab",) else "Tabs, bookmarks and history"
        opener = (lambda prompt: self.action_find_browser(prompt, kinds))
        self._pick(  # type: ignore[attr-defined]
            opener, title, find, browsers.describe, lambda link: self.open_book(browsers.to_book(link)), initial,  # type: ignore[attr-defined]
            "enter reads it here; open_in_browser sends it to a browser",
        )

    def action_browser_bookmarks(self) -> None:
        """Bookmarks, reading list, history and tabs of every browser, in one picker."""
        self.action_find_browser()

    def action_browser_tabs(self, initial: str = "") -> None:
        self.action_find_browser(initial, ("tab", "pinned"))

    # -- the search engine ---------------------------------------------------

    def configure_websearch(self) -> None:
        websearch.configure(self.catalog.get_meta)  # type: ignore[attr-defined]

    def action_websearch_engine(self, initial: str = "") -> None:
        """Choose the search engine of the Web search tab."""
        self.configure_websearch()
        items = []
        for engine in websearch.ENGINES.values():
            needs = "needs a key" if engine.needs_key else "no key"
            if engine.id == "searxng":
                needs = websearch.settings.searxng or "needs an instance"
            current = "  ● in use" if engine.id == websearch.settings.engine else ""
            prefixes = " ".join(f"!{prefix}" for prefix in engine.prefixes)
            items.append(Item(Text.assemble(engine.name, (f"  {prefixes} · {needs}{current}", "dim")), f"{engine.name} {prefixes}", engine.id))

        def show(engine_id: str) -> str:
            engine = websearch.ENGINES[engine_id]
            lines = [engine.name, "", f"For one search: {' '.join('!' + p for p in engine.prefixes)} words"]
            if engine.needs_key:
                lines.append(f"Needs {engine.key_help}.")
            if engine.id == "google":
                lines.append("Google is only used through its official API; its pages are never scraped.")
            if engine.id == "searxng":
                lines.append("Needs an instance that answers in JSON (search.formats: [html, json]).")
            return "\n".join(lines)

        self._pick(self.action_websearch_engine, "Search engine", fuzzy(items), show, self._choose_engine, initial)  # type: ignore[attr-defined]

    def _choose_engine(self, engine_id: str) -> None:
        set_meta = self.catalog.set_meta  # type: ignore[attr-defined]
        websearch.save(set_meta, engine=engine_id)
        name = websearch.ENGINES[engine_id].name

        def then_key() -> None:
            if websearch.ENGINES[engine_id].needs_key and not _has_key(engine_id):
                self.action_websearch_key(engine_id)
            else:
                self.notify(f"Web search uses {name}")  # type: ignore[attr-defined]

        if engine_id == "searxng":

            def got(value: str | None) -> None:
                if value:
                    try:
                        websearch.save(set_meta, searxng=value)
                    except ValueError as exc:
                        self.notify(str(exc), severity="error")  # type: ignore[attr-defined]
                        return
                self.notify(f"Web search uses {name}" + ("" if websearch.settings.searxng else " once it has an instance"))  # type: ignore[attr-defined]

            self.push_screen(  # type: ignore[attr-defined]
                AskScreen("Address of the SearXNG instance", "It must allow format=json.", websearch.settings.searxng, placeholder="https://searx.example.org"),
                got,
            )
        elif engine_id == "google":

            def got_cx(value: str | None) -> None:
                if value:
                    websearch.save(set_meta, google_cx=value)
                then_key()

            self.push_screen(  # type: ignore[attr-defined]
                AskScreen("Programmable Search Engine ID (cx)", "From programmablesearchengine.google.com; the API key comes next.", websearch.settings.google_cx),
                got_cx,
            )
        else:
            then_key()

    def action_websearch_key(self, engine_id: str = "") -> None:
        """Give the API key of a search engine (the one in use, by default)."""
        engine = websearch.ENGINES.get(engine_id or websearch.settings.engine)
        if engine is None or not engine.needs_key:
            self.notify(f"{engine.name if engine else 'That engine'} needs no key")  # type: ignore[attr-defined]
            return
        from lectern import mail

        def got(value: str | None) -> None:
            if not value:
                return
            try:
                where = websearch.set_key(engine.id, value)
            except ValueError as exc:
                self.notify(str(exc), severity="error")  # type: ignore[attr-defined]
                return
            self.notify(f"{engine.name}'s key is kept in {where}")  # type: ignore[attr-defined]

        self.push_screen(  # type: ignore[attr-defined]
            AskScreen(
                f"API key for {engine.name}", f"{engine.key_help[0].upper()}{engine.key_help[1:]}. Kept in {mail.KEYCHAIN_NAMES[mail.keychain()]}, never in a file.",
                password=True,
            ),
            got,
        )


def _has_key(engine_id: str) -> bool:
    try:
        return bool(websearch.get_key(engine_id))
    except websearch.SearchError:
        return False
