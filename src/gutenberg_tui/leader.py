"""The menu behind the space bar, in the manner of which-key."""

from __future__ import annotations

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widgets import Static

Menu = dict[str, tuple[str, "str | Menu"]]

READER: Menu = {
    "e": ("notes in editor", "edit_notes"),
    "E": ("text in editor", "edit_text"),
    "m": ("notes panel", "notes"),
    "slash": ("search in text", "search"),
    "x": ("text", {
        "s": ("outline", "outline"),
        "r": ("download again", "reload"),
        "i": ("details", "info"),
        "o": ("open in Obsidian", "obsidian"),
    }),
}
COMMON: Menu = {
    "f": ("find", {
        "f": ("saved texts", "find_texts"),
        "g": ("grep saved texts", "grep"),
        "w": ("grep word or selection", "grep_word"),
        "r": ("recent", "find_recent"),
        "n": ("notes and highlights", "find_notes"),
        "t": ("TODOs in notes", "find_todos"),
        "k": ("keys", "show_help_panel"),
        "full_stop": ("resume last search", "resume"),
    }),
    "o": ("open URL, DOI or arXiv", "open_anything"),
    "s": ("shelf", "open_shelf"),
    "p": ("toggle preview", "toggle_preview"),
    "w": ("session", {
        "r": ("restore last text", "restore"),
        "s": ("settings", "settings"),
    }),
    "q": ("quit", "quit"),
}
NAMES = {"slash": "/", "full_stop": ".", "question_mark": "?"}


class LeaderScreen(ModalScreen[str | None]):
    DEFAULT_CSS = """
    LeaderScreen { align: center bottom; background: transparent; }
    LeaderScreen > Static {
        width: 100%; height: auto; border: round $primary; background: $surface; padding: 0 1;
    }
    """

    def __init__(self, menu: Menu, title: str = "space") -> None:
        super().__init__()
        self.menu = menu
        self.path = title

    def compose(self) -> ComposeResult:
        yield Static(self._render_menu(), markup=False)

    def _render_menu(self) -> Text:
        out = Text()
        out.append(self.path + "\n", style="dim")
        entries = list(self.menu.items())
        columns = max(1, self.app.size.width // 34)
        for index, (key, (label, target)) in enumerate(entries):
            group = isinstance(target, dict)
            cell = Text.assemble(
                (f"{NAMES.get(key, key):>2} ", "bold"), ("+" if group else " "), (label, "cyan" if group else "")
            )
            cell.truncate(32, pad=True)
            out.append_text(cell)
            if index % columns == columns - 1 and index < len(entries) - 1:
                out.append("\n")
        return out

    def on_key(self, event: events.Key) -> None:
        event.stop()
        event.prevent_default()
        found = self.menu.get(event.key)
        if found is None:
            self.dismiss(None)
            return
        label, target = found
        if isinstance(target, dict):
            self.menu = target
            self.path += f" › {label}"
            self.query_one(Static).update(self._render_menu())
        else:
            self.dismiss(target)
