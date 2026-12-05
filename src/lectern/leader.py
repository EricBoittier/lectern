"""The menu behind the space bar, in the manner of which-key."""

from __future__ import annotations

from rich.text import Text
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
        "f": ("formulas: pictures/text", "toggle_formulas"),
        "c": ("BibTeX of this text", "cite_text"),
        "z": ("add this text to Zotero", "zotero_text"),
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
    "n": ("notebook", {
        "n": ("back to the note", "notebook"),
        "o": ("rabbit holes and notes", "notebook_pick"),
        "h": ("this rabbit hole", "notebook_hole"),
        "q": ("quote selection or paragraph", "quote_paragraph"),
    }),
    "c": ("citations", {
        "t": ("BibTeX of this text", "cite_text"),
        "s": ("BibTeX of the shelf", "cite_shelf"),
        "a": ("BibTeX of everything", "cite_all"),
        "z": ("this text to Zotero", "zotero_text"),
        "Z": ("the shelf to Zotero", "zotero_all"),
        "f": ("find in Zotero and read", "zotero_search"),
    }),
    "d": ("calendar", "calendar"),
    "D": ("today's daily note", "daily_note"),
    "o": ("open URL, DOI or arXiv", "open_anything"),
    "r": ("reading aids", "reading"),
    "s": ("shelf", "open_shelf"),
    "p": ("toggle preview", "toggle_preview"),
    "b": ("background", {
        "o": ("off", "background_off"),
        "t": ("translucent", "background_transparent"),
        "i": ("image", "background_image"),
        "p": ("images of the page", "background_page"),
        "n": ("next image of the page", "next_page_image"),
        "plus": ("stronger image", "background_stronger"),
        "minus": ("fainter image", "background_fainter"),
    }),
    "w": ("session", {
        "r": ("restore last text", "restore"),
        "s": ("settings", "settings"),
    }),
    "q": ("quit", "quit"),
}
NAMES = {"slash": "/", "full_stop": ".", "plus": "+", "minus": "-", "question_mark": "?"}


class LeaderMenu(Static):
    """Shows the menu. The app feeds it keys directly, so that none get lost."""

    DEFAULT_CSS = """
    LeaderMenu {
        layer: leader; dock: bottom; width: 100%; height: auto;
        border: round $primary; background: $surface; padding: 0 1;
    }
    """

    def __init__(self, menu: Menu, width: int) -> None:
        super().__init__("", markup=False)
        self.menu = menu
        self.path = "space"
        self.columns = max(1, width // 34)
        self.update(self._render_menu())

    def _render_menu(self) -> Text:
        out = Text()
        out.append(self.path + "\n", style="dim")
        entries = list(self.menu.items())
        for index, (key, (label, target)) in enumerate(entries):
            group = isinstance(target, dict)
            cell = Text.assemble(
                (f"{NAMES.get(key, key):>2} ", "bold"), ("+" if group else " "), (label, "cyan" if group else "")
            )
            cell.truncate(32, pad=True)
            out.append_text(cell)
            if index % self.columns == self.columns - 1 and index < len(entries) - 1:
                out.append("\n")
        return out

    def press(self, key: str) -> tuple[bool, str | None]:
        """Handle a key. Returns whether the menu is done, and the action."""
        found = self.menu.get(key)
        if found is None:
            return True, None
        label, target = found
        if isinstance(target, str):
            return True, target
        self.menu = target
        self.path += f" › {label}"
        self.update(self._render_menu())
        return False, None
