"""Choosing a colour theme, seen at once on the screen behind the list."""

from __future__ import annotations

from typing import Callable

from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, OptionList, Static
from textual.widgets.option_list import Option

from lectern import aids, readingthemes, theme
from lectern.annotations import COLOURS
from lectern.bookview import HIGHLIGHT_STYLES

AUTOMATIC = ""  # the terminal's colours when kitty has modes, else Textual's default
SAMPLE = (
    "It is a truth universally acknowledged, that a single man in possession of a good fortune must be in want of a wife."
)


def label(name: str) -> str:
    if name == AUTOMATIC:
        return "Automatic (the terminal's colours if kitty has modes)"
    if name == theme.NAME:
        return "kitty (the terminal's colours)"
    return readingthemes.label(name) or name


def groups(names: list[str]) -> list[tuple[str, list[str]]]:
    """The themes in the order shown: made for reading, the terminal's, Textual's."""
    reading = [name for name in readingthemes.NAMES if name in names]
    terminal = [name for name in names if name == theme.NAME]
    rest = sorted(name for name in names if name not in reading and name not in terminal)
    return [(title, members) for title, members in (("Reading", reading), ("Terminal", terminal), ("Textual", rest)) if members]


def sample(variables: dict[str, str]) -> Text:
    """A page in little: heading, body, the ruler, a highlight of each colour, a link, faint text and code."""
    fg, bg = variables.get("foreground", "#000000"), variables.get("background", "#ffffff")
    primary = variables.get("primary", fg)
    out = Text.assemble(("Chapter I\n", Style(bold=True, color=primary)), "\n", SAMPLE, "\n")
    # a line under the reading ruler, as the reading aids draw it
    out.append("However little known the feelings…", Style(color=fg, bgcolor=aids.tint(fg, bg, fg, 0.14)))
    out.append("\n\n")
    for colour in COLOURS:
        out.append(f" {colour} ", HIGHLIGHT_STYLES[colour])
        out.append(" ")
    out.append("\n")
    out.append("a link", Style(underline=True, color=primary))
    out.append("  ")
    out.append("a faint aside", Style(color=theme.blend(fg, bg, 0.6)))
    out.append("  ")
    out.append("print(code)", Style(color=fg, bgcolor=variables.get("panel", bg)))
    return out


class ThemeScreen(ModalScreen[str | None]):
    """Lists the themes; the one highlighted is worn at once.

    ``apply`` puts a theme on; esc goes back to the one worn before.
    """

    BINDINGS = [
        Binding("escape,q", "cancel", "Cancel"),
        Binding("j", "move(1)", "Down", show=False),
        Binding("k", "move(-1)", "Up", show=False),
    ]

    DEFAULT_CSS = """
    ThemeScreen { align: right top; background: transparent; }
    ThemeScreen > Vertical {
        width: 50; height: 100%; border-left: thick $primary; background: $surface; padding: 0 1;
    }
    ThemeScreen OptionList { height: 1fr; border: none; }
    ThemeScreen #theme-sample { height: auto; padding: 1 1; background: $background; color: $foreground; margin-bottom: 1; }
    ThemeScreen .hint { color: $text-muted; }
    """

    def __init__(self, names: list[str], current: str, apply: Callable[[str], None]) -> None:
        super().__init__()
        self.before = current
        self.apply = apply
        # one entry per option; None for the headings of groups
        self.entries: list[str | None] = [AUTOMATIC]
        for title, members in groups(names):
            self.entries += [None, *members]
        self.names = [entry for entry in self.entries if entry is not None]
        self._titles = [title for title, _ in groups(names)]

    def compose(self) -> ComposeResult:
        titles = iter(self._titles)
        options = []
        for entry in self.entries:
            if entry is None:
                options.append(Option(Text(next(titles), style="bold"), disabled=True))
            else:
                options.append(Option(Text("  " + label(entry))))
        with Vertical():
            yield Label("Colour theme")
            yield Static(id="theme-sample")
            yield OptionList(*options, id="themes")
            yield Static("↑ ↓ j k try · enter keep · esc back", classes="hint", markup=False)

    def _show_sample(self) -> None:
        self.query_one("#theme-sample", Static).update(sample(self.app.get_css_variables()))

    def on_mount(self) -> None:
        options = self.query_one(OptionList)
        options.highlighted = self.entries.index(self.before) if self.before in self.names else 0
        options.focus()
        self._show_sample()

    @on(OptionList.OptionHighlighted)
    def _try(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        name = self.entries[event.option_index]
        if name is not None:
            self.apply(name)
            self._show_sample()

    @on(OptionList.OptionSelected)
    def _keep(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        name = self.entries[event.option_index]
        if name is not None:
            self.dismiss(name)

    def action_move(self, step: int) -> None:
        options = self.query_one(OptionList)
        options.action_cursor_down() if step > 0 else options.action_cursor_up()

    def action_cancel(self) -> None:
        self.apply(self.before)
        self.dismiss(None)
