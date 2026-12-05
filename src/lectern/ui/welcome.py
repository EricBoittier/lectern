"""A word of welcome on the first start: the three keys worth knowing."""

from __future__ import annotations

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

ENABLED = True  # the tests switch it off
META_KEY = "welcomed"

KEYS = [
    ("space", "the menu: find, jot, notes, cite, open, go, appearance… (space ? for help)"),
    ("ctrl+p", "every command by name, with its keys"),
    ("?", "help for the screen you are on; F1 lists every key; , the settings"),
]


def should_show(app) -> bool:
    return ENABLED and not app.catalog.get_meta(META_KEY, "")


def body() -> Text:
    out = Text()
    out.append("Welcome to Lectern\n", style="bold")
    out.append("A reading desk for the terminal. Three keys get you everywhere:\n\n", style="dim")
    for key, what in KEYS:
        out.append(f"  {key:>7}  ", style="bold")
        out.append(f"{what}\n")
    out.append("\n/ searches, enter reads, q goes back; vim keys work in lists and texts.\n\n", style="dim")
    out.append("Press any key to begin.", style="italic")
    return out


class WelcomeScreen(ModalScreen[None]):
    """Shown once; any key or click lets it go."""

    DEFAULT_CSS = """
    WelcomeScreen { align: center middle; }
    WelcomeScreen > Vertical {
        width: auto; max-width: 90%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    WelcomeScreen Static { width: auto; }
    """

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(body(), id="welcome")

    def on_mount(self) -> None:
        self.app.catalog.set_meta(META_KEY, "1")  # type: ignore[attr-defined]

    def on_key(self, event: events.Key) -> None:
        event.stop()
        event.prevent_default()
        self.dismiss()

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.dismiss()
