"""Telescope-like pickers: a prompt, a list and a live preview."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Input, Label, OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from gutenberg_tui import net
from gutenberg_tui.query import fuzzy_score

MAX_SHOWN = 300


@dataclass(frozen=True)
class Item:
    label: Text
    match: str  # what fuzzy search looks at
    value: Any


# Finds the items for a prompt; called in a thread. The second argument may
# raise to abandon the search.
Finder = Callable[[str, Callable[[], None]], list[Item]]


def fuzzy(items: list[Item]) -> Finder:
    """A finder that filters a fixed list with fzf's syntax."""

    def find(prompt: str, tick: Callable[[], None]) -> list[Item]:
        if not prompt.strip():
            return items
        scored = [(fuzzy_score(item.match, prompt), item) for item in items]
        found = [(score, item) for score, item in scored if score is not None]
        found.sort(key=lambda pair: -pair[0])
        return [item for _, item in found]

    return find


class PickerScreen(ModalScreen[Any]):
    """Returns the chosen item's value, or None."""

    BINDINGS = [
        Binding("escape", "dismiss(None)", "Close"),
        Binding("down,ctrl+n,ctrl+j", "move(1)", "Next", priority=True),
        Binding("up,ctrl+p,ctrl+k", "move(-1)", "Previous", priority=True),
        Binding("ctrl+d,pagedown", "scroll_preview(1)", "Scroll preview", priority=True),
        Binding("ctrl+u,pageup", "scroll_preview(-1)", "Scroll preview", priority=True),
    ]

    DEFAULT_CSS = """
    PickerScreen { align: center middle; }
    PickerScreen > Vertical {
        width: 94%; height: 88%; border: round $primary; background: $surface; padding: 0 1;
    }
    PickerScreen Horizontal { height: 1fr; }
    PickerScreen OptionList { width: 1fr; height: 1fr; border: none; text-wrap: nowrap; text-overflow: ellipsis; }
    PickerScreen VerticalScroll { width: 1fr; height: 1fr; border-left: solid $primary; padding: 0 1; }
    PickerScreen.narrow VerticalScroll { display: none; }
    PickerScreen #picker-status { color: $text-muted; }
    """

    def __init__(
        self, title: str, finder: Finder, preview: Callable[[Any], Text | str], *,
        initial: str = "", remember: Callable[[str], None] = lambda prompt: None, hint: str = "",
    ) -> None:
        super().__init__()
        self.picker_title = title
        self.finder = finder
        self.preview = preview
        self.initial = initial
        self.remember = remember
        self.hint = hint
        self.items: list[Item] = []
        self._request = 0
        self._timer: Timer | None = None
        self._submit_when_ready = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.picker_title)
            yield Input(self.initial, placeholder=self.hint or "type to filter: 'exact ^prefix suffix$ !not", id="prompt")
            with Horizontal():
                yield OptionList(id="choices")
                with VerticalScroll(can_focus=False):
                    yield Static("", id="picker-preview", markup=False)
            yield Static("", id="picker-status", markup=False)

    def on_mount(self) -> None:
        self.query_one(OptionList).can_focus = False
        self.query_one(Input).focus()
        self.set_class(self.app.size.width < 100, "narrow")
        self._search()

    def on_resize(self) -> None:
        self.set_class(self.app.size.width < 100, "narrow")

    @on(Input.Changed)
    def _on_changed(self, event: Input.Changed) -> None:
        event.stop()
        if self._timer:
            self._timer.stop()
        self._request += 1
        self._timer = self.set_timer(0.12, self._search)

    def _search(self) -> None:
        self._timer = None
        self._request += 1
        prompt = self.query_one(Input).value
        self.remember(prompt)
        self.query_one("#picker-status", Static).update("searching…")
        self.find(self._request, prompt)

    @work(thread=True, exclusive=True, group="picker")
    def find(self, request: int, prompt: str) -> None:
        worker = get_current_worker()

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        try:
            items = self.finder(prompt, tick)
        except net.Cancelled:
            return
        except Exception as exc:
            self.app.call_from_thread(self._show, request, [], net.describe(exc))
            return
        status = f"{len(items):,} found" + (f", first {MAX_SHOWN} shown" if len(items) > MAX_SHOWN else "")
        self.app.call_from_thread(self._show, request, items, status)

    def _show(self, request: int, items: list[Item], status: str) -> None:
        if request != self._request or not self.is_attached:
            return
        self.items = items[:MAX_SHOWN]
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options([Option(item.label) for item in self.items])
        self.query_one("#picker-status", Static).update(f"{status} — enter opens, ctrl+d/u scrolls the preview")
        if self.items:
            options.highlighted = 0
        else:
            self.query_one("#picker-preview", Static).update("")
        if self._submit_when_ready:
            self._submit_when_ready = False
            self._choose()

    @on(OptionList.OptionHighlighted)
    def _on_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        if event.option_index < len(self.items):
            try:
                content = self.preview(self.items[event.option_index].value)
            except OSError as exc:
                content = f"No preview: {exc}"
            self.query_one("#picker-preview", Static).update(content)
            self.query_one(VerticalScroll).scroll_home(animate=False)

    @on(OptionList.OptionSelected)
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._choose()

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if self._timer:  # the list does not match the prompt yet
            self._timer.stop()
            self._submit_when_ready = True
            self._search()
        else:
            self._choose()

    def _choose(self) -> None:
        index = self.query_one(OptionList).highlighted
        if index is not None and index < len(self.items):
            self.dismiss(self.items[index].value)

    def action_move(self, step: int) -> None:
        options = self.query_one(OptionList)
        if self.items:
            options.highlighted = ((options.highlighted or 0) + step) % len(self.items)

    def action_scroll_preview(self, step: int) -> None:
        pane = self.query_one(VerticalScroll)
        pane.scroll_relative(y=step * max(1, pane.size.height // 2), animate=False)
