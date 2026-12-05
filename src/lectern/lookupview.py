"""The popup that shows what a word means."""

from __future__ import annotations

import httpx
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from lectern import lookup, net


class LookupScreen(ModalScreen[None]):
    """A word's entry in Wiktionary, fetched in the background."""

    BINDINGS = [
        Binding("escape,q,K", "dismiss", "Close"),
        Binding("j,down", "scroll(1)", "Down", show=False),
        Binding("k,up", "scroll(-1)", "Up", show=False),
    ]

    DEFAULT_CSS = """
    LookupScreen { align: center middle; }
    LookupScreen > VerticalScroll {
        width: 76; max-width: 95%; height: auto; max-height: 80%; border: round $primary; background: $surface; padding: 1 2;
    }
    LookupScreen #lookup-body { height: auto; }
    """

    def __init__(self, word: str, language: str = "en", near: tuple[int, int] | None = None) -> None:
        super().__init__()
        self.word = word
        self.language = language
        self.near = near  # the word's cell on the screen: the popup goes beside it

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(Text.assemble((self.word, "bold"), ("  looking it up…", "dim")), id="lookup-body")

    def on_mount(self) -> None:
        if self.near:
            self._place(*self.near)
        self.fetch()

    def _place(self, x: int, y: int) -> None:
        """Below the word, or above it in the lower half of the screen."""
        box = self.query_one(VerticalScroll)
        width, height = self.app.size
        wide = min(76, width - 2)
        below = y < height // 2
        tall = max(5, min(18, (height - y - 2) if below else (y - 1)))
        self.styles.align = ("left", "top")
        box.styles.width = wide
        box.styles.height = tall
        box.styles.max_height = None
        box.styles.offset = (max(0, min(x - 2, width - wide)), y + 1 if below else max(0, y - tall))

    @work(thread=True, exclusive=True)
    def fetch(self) -> None:
        try:
            with net.client() as http:
                found = lookup.define(http, self.word, self.language)
        except httpx.HTTPError as exc:
            message = Text.assemble((self.word, "bold"), "\n\nWiktionary could not be reached: ", (net.describe(exc), "dim"))
            self.app.call_from_thread(self._show, message)
            return
        if found is None:
            content = Text.assemble((self.word, "bold"), "\n\nNo entry in Wiktionary", ("  (esc closes)", "dim"))
        else:
            content = lookup.render(found)
        self.app.call_from_thread(self._show, content)

    def _show(self, content: Text) -> None:
        if self.is_attached:
            self.query_one("#lookup-body", Static).update(content)

    def action_scroll(self, step: int) -> None:
        self.query_one(VerticalScroll).scroll_relative(y=step * 2, animate=False)
