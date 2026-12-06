"""The menu behind the space bar, in the manner of which-key.

Each screen draws at most ten top-level entries. Keys of earlier versions
live on in ``ALIASES``: they still run their action but are not drawn.
"""

from __future__ import annotations

from rich.text import Text
from textual.widgets import Static

Menu = dict[str, tuple[str, "str | Menu"]]

MAX_TOP = 10  # top-level entries drawn on any one screen

# The tabs of open items, under space g (space g s stays the shelf: tab sets are S and o).
TABS: Menu = {
    "g": ("tabs: pick one", "tab_pick"),
    "x": ("close this tab", "tab_close"),
    "P": ("pin or unpin this tab", "tab_pin"),
    "G": ("send this tab to a group", "tab_group"),
    "S": ("save the tabs as a set", "tab_save_set"),
    "o": ("open a tab set", "tab_open_set"),
}
PLAYGROUND: Menu = {
    "p": ("back to the playground", "playground"),
    "o": ("projects", "playground_open"),
    "n": ("new from a template", "playground_new"),
    "r": ("run", "playground_run"),
    "t": ("try the code on this page", "try_this"),
}
# Music and video, under space m (see mediascreen).
MEDIA: Menu = {
    "m": ("play or pause", "media_toggle"),
    "o": ("play the highlighted (W)", "media_play"),
    "a": ("add it to the queue (U)", "media_enqueue"),
    "n": ("next in the queue", "media_next"),
    "p": ("previous in the queue", "media_previous"),
    "f": ("forward 10 s", "media_forward"),
    "b": ("back 10 s", "media_back"),
    "plus": ("louder", "media_louder"),
    "minus": ("quieter", "media_quieter"),
    "q": ("the queue", "media_queue"),
    "s": ("stop", "media_stop"),
    "c": ("clear the queue", "media_clear"),
    "comma": ("player settings", "media_settings"),
}
# The blog (see blogscreen), under space n b.
BLOG: Menu = {
    "n": ("new post", "blog_new"),
    "l": ("posts: pick one or start one", "blog_pick"),
    "b": ("back to the post", "blog_post"),
    "q": ("quote paragraph into the post", "blog_quote"),
    "i": ("insert the highlighted image", "blog_image"),
    "m": ("insert audio or video", "blog_media"),
    "t": ("link to this text", "blog_link"),
    "p": ("preview this post", "blog_preview"),
    "e": ("export the site", "blog_export"),
    "o": ("open the site in the browser", "blog_open_site"),
    "comma": ("blog settings", "blog_settings"),
}
READER: Menu = {
    "x": ("this text", {
        "v": ("music & video", MEDIA),  # space m elsewhere; the reader has ten entries already
        "s": ("outline", "outline"),
        "l": ("look up word", "lookup"),
        "a": ("read aloud", {
            "a": ("start, pause or go on (A)", "read_aloud"),
            "f": ("follow the voice again", "follow_voice"),
            "s": ("stop (esc)", "stop_reading"),
        }),
        "u": ("reading ruler", "toggle_ruler"),
        "f": ("formulas: pictures/text", "toggle_formulas"),
        "e": ("notes in editor", "edit_notes"),
        "E": ("text in editor", "edit_text"),
        "m": ("notes panel", "notes"),
        "o": ("its note in Obsidian", "obsidian"),
        "i": ("details", "info"),
        "r": ("download again", "reload"),
        "p": ("email this paragraph", "mail_selection"),
        "n": ("email the notes of this text", "mail_notes"),
        "h": ("message as HTML in browser", "mail_open_html"),
        "w": ("word history (trends)", "word_history"),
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
        "full_stop": ("resume last search", "resume"),
        "s": ("vault: notes and their text", "vault_search"),
        "number_sign": ("vault: tags", "vault_tags"),
        "b": ("backlinks of this note or text", "backlinks"),
    }),
    "j": ("jot a quick note", "quick_note"),
    "n": ("notes", {
        "q": ("quote paragraph into the note", "quote_paragraph"),
        "o": ("notebook: rabbit holes and notes", "notebook_pick"),
        "h": ("this rabbit hole", "notebook_hole"),
        "n": ("back to the note", "notebook"),
        "d": ("today's daily note", "daily_note"),
        "r": ("reading log in the daily note", "reading_log"),
        "l": ("links in this note", "follow_link"),
        "O": ("open this note in Obsidian", "obsidian_note"),
        "m": ("email the notebook note", "mail_notebook"),
        "b": ("blog", BLOG),
    }),
    "c": ("cite", {
        "t": ("BibTeX of this text", "cite_text"),
        "s": ("BibTeX of the shelf", "cite_shelf"),
        "a": ("BibTeX of everything", "cite_all"),
        "z": ("this text to Zotero", "zotero_text"),
        "Z": ("the shelf to Zotero", "zotero_all"),
        "f": ("find in Zotero and read", "zotero_search"),
        "m": ("email BibTeX of this text", "mail_bibtex"),
    }),
    "o": ("open / web", {
        "o": ("open URL, DOI or arXiv", "open_anything"),
        # the browser's entries, shown once their actions exist
        "w": ("search the web", "web_search"),
        "b": ("browser bookmarks and history", "browser_bookmarks"),
        "t": ("open browser tabs", "browser_tabs"),
        "s": ("send this to the browser", "open_in_browser"),
        "i": ("🖼 this image", {
            "w": ("save to the vault", "image_save"),
            "n": ("into the note", "image_insert"),
            "y": ("copy its address", "image_copy_url"),
            "Y": ("copy its credit", "image_copy_attribution"),
            "o": ("its source page", "image_source_page"),
            "c": ("cite it", "image_cite"),
            "s": ("image sources and keys", "image_settings"),
        }),
    }),
    "k": ("AI chats", {
        # shown once the assistants exist
        "k": ("back to the chat", "chat"),
        "p": ("chats by rabbit hole", "chat_pick"),
        "q": ("quote paragraph into the chat", "quote_to_chat"),
    }),
    "g": ("go to", {
        "h": ("home: the feed, else the lists", "home"),
        "e": ("the feed", "feed"),
        "i": ("interests (the Feed's note)", "interests"),
        "s": ("shelf (in the Library)", "open_shelf"),
        "c": ("calendar", "calendar"),
        "f": ("feeds", "feeds"),
        "r": ("the last text", "restore"),
        # places other parts add; shown once their action or tab exists
        "l": ("library", "source('library')"),
        "m": ("mail", "source('mail')"),
        "a": ("agenda", "agenda"),
        "p": ("playground", PLAYGROUND),
        "T": ("trends: hot now, word history", "trends"),
        **TABS,  # the tabs of open items (see workspace)
    }),
    "a": ("appearance", {
        "t": ("colour theme", "choose_theme"),
        "f": ("typeface (kitty)", "choose_font"),
        "plus": ("bigger text (kitty)", "font_bigger"),
        "minus": ("smaller text (kitty)", "font_smaller"),
        "0": ("kitty's own text size", "font_size_reset"),
        "r": ("reading aids", "reading"),
        "z": ("zen mode (Z)", "zen"),
        "s": ("symbols: emoji or plain", "toggle_symbols"),
        "b": ("background", {
            "o": ("off", "background_off"),
            "t": ("translucent", "background_transparent"),
            "i": ("image", "background_image"),
            "p": ("images of the page", "background_page"),
            "n": ("next image of the page", "next_page_image"),
            "plus": ("stronger image", "background_stronger"),
            "minus": ("fainter image", "background_fainter"),
        }),
    }),
    "question_mark": ("help", {
        "k": ("keys and commands", "keys"),
        "p": ("command palette", "command_palette"),
        "s": ("search syntax", "search_help"),
        "w": ("welcome", "welcome"),
        "comma": ("settings", "settings"),
        "t": ("Textual's key panel", "show_help_panel"),
    }),
}

# Keys of earlier versions: they work as before but are not drawn. Where a
# path now means something else (space a f, space n l), the new meaning wins;
# space o is now a group, its old command is space o o.
ALIASES: Menu = {
    "f": ("find", {
        "k": ("keys and commands", "keys"),
        "c": ("commands by name", "command_palette"),
    }),
    "n": ("notes", {
        "c": ("capture a quick note", "capture"),
        "i": ("quick note to the inbox", "quick_inbox"),
    }),
    "g": ("go to", {
        "b": ("browse Gutenberg", "browse"),
        "n": ("notebook", "notebook"),
    }),
    "M": ("mail", {
        "s": ("email selection or paragraph", "mail_selection"),
        "n": ("email notes of this text", "mail_notes"),
        "b": ("email the notebook note", "mail_notebook"),
        "c": ("email BibTeX of this text", "mail_bibtex"),
        "o": ("message as HTML in browser", "mail_open_html"),
        "m": ("go to the Mail tab", "mail"),
        "a": ("mail accounts", "mail_accounts"),
    }),
    "d": ("calendar", "calendar"),
    "D": ("today's daily note", "daily_note"),
    "v": ("vault", {
        "s": ("search notes and their text", "vault_search"),
        "t": ("tags", "vault_tags"),
        "b": ("backlinks of this note or text", "backlinks"),
        "l": ("links in this note", "follow_link"),
        "o": ("open this note in Obsidian", "obsidian_note"),
        "r": ("reading log in the daily note", "reading_log"),
        "d": ("today's daily note", "daily_note"),
        "a": ("agenda: the week and tasks due", "agenda"),
    }),
    "r": ("reading aids", "reading"),
    "s": ("shelf", "open_shelf"),
    "p": ("toggle preview", "toggle_preview"),
    "b": ("background", COMMON["a"][1]["b"][1]),  # type: ignore[index]
    "w": ("session", {
        "r": ("restore last text", "restore"),
        "s": ("settings", "settings"),
        "t": ("colour theme", "choose_theme"),
        "f": ("typeface (kitty)", "choose_font"),
        "plus": ("bigger text (kitty)", "font_bigger"),
        "minus": ("smaller text (kitty)", "font_smaller"),
        "0": ("kitty's own text size", "font_size_reset"),
        "l": ("wiki language", "language"),
        "u": ("update the catalogue", "refresh"),
    }),
    "q": ("quit", "quit"),
    "y": ("playground", {**PLAYGROUND, "y": ("back to the playground", "playground")}),
}
READER_ALIASES: Menu = {
    "e": ("notes in editor", "edit_notes"),
    "E": ("text in editor", "edit_text"),
    "m": ("notes panel", "notes"),
    "slash": ("search in text", "search"),
    "l": ("look up word", "lookup"),
    "u": ("reading ruler", "toggle_ruler"),
    "a": ("read aloud", {
        "a": ("start, pause or go on", "read_aloud"),
        "p": ("pause or go on", "pause_reading"),
    }),
    "x": ("this text", {
        "c": ("BibTeX of this text", "cite_text"),
        "z": ("add this text to Zotero", "zotero_text"),
    }),
}
# Only in the lists of the main screen.
_SOURCE_KEYS = {
    "papers": "p", "code": "c", "news": "n", "reference": "r", "web": "o", "images": "i", "media": "v",
    "gutenberg": "g", "wikipedia": "w", "wikisource": "s", "wikibooks": "b", "archive": "a", "arxiv": "x",
    "epmc": "e", "hn": "h", "github": "G", "hf": "H", "feeds": "f", "docs": "d", "library": "l", "mail": "m",
    "websearch": "W", "browser": "B",
}


def _visible_tabs(holders: tuple = ()) -> list[str] | None:
    """The tabs shown by a running app among ``holders``, if there is one."""
    for holder in holders:
        visible = getattr(holder, "visible_tabs", None)
        if callable(visible) and not isinstance(holder, type):
            return visible()
    return None


def source_menu(holders: tuple = ()) -> Menu:
    """A key per tab that is shown (every tab, without a running app), mnemonic where possible."""
    from lectern.ui import tabs

    shown = _visible_tabs(holders)
    menu: Menu = {}
    for tab in shown if shown is not None else tabs.all_tabs():
        name = tabs.name(tab)
        key = _SOURCE_KEYS.get(tab, "")
        if not key or key in menu:
            key = next((c for c in name.lower() + name.upper() + "0123456789" if c.isalnum() and c not in menu), "")
        if key:
            menu[key] = (name, f"source({tab!r})")
    return menu


def main_go(holders: tuple = ()) -> Menu:
    """What the lists add to space g."""
    return {"t": ("source tab", source_menu(holders))}


MAIN_ALIASES: Menu = {
    "R": ("a few texts at random", "random"),
}
# Where each menu applies, for the lists of keys and commands.
CONTEXTS = [("Everywhere", COMMON), ("Lists", {"m": ("music & video", MEDIA), "g": ("go to", main_go())}), ("Reader", READER)]
ALIAS_CONTEXTS = [("Everywhere", ALIASES), ("Lists", {**MAIN_ALIASES, "t": ("source tab", source_menu())}), ("Reader", READER_ALIASES)]


# Entries that appear only when what they open exists (see prune).
OPTIONAL = {
    "source('library')", "source('mail')", "agenda", "playground", "playground_open", "playground_new", "playground_run", "try_this",
    # added by other parts of the app; drawn once their action exists
    "chat", "chat_pick", "quote_to_chat", "web_search", "browser_bookmarks", "browser_tabs", "open_in_browser",
    "image_save", "image_insert", "image_copy_url", "image_copy_attribution", "image_source_page", "image_cite", "image_settings",
}


def resolves(target: str, holders: tuple = ()) -> bool:
    """Whether an action can run: a source tab that is shown, or an action_ method."""
    from lectern import sources
    from lectern.ui import tabs

    if target.startswith("source("):
        shown = _visible_tabs(holders)
        wanted = target[8:-2]
        if shown is None:
            return wanted in sources.SEARCHABLE or wanted in tabs.CATEGORIES
        return tabs.tab_for(wanted, shown) is not None
    name = target.split("(")[0]
    return any(hasattr(holder, f"action_{name}") for holder in holders)


def prune(menu: Menu, holders: tuple) -> Menu:
    """The menu without optional entries that cannot run, nor groups left empty."""
    out: Menu = {}
    for key, (label, target) in menu.items():
        if isinstance(target, dict):
            inner = prune(target, holders)
            if inner:
                out[key] = (label, inner)
        elif target not in OPTIONAL or resolves(target, holders):
            out[key] = (label, target)
    return out


def merge(*menus: Menu) -> Menu:
    """Menus laid over each other: groups of the same key are merged, later commands win."""
    out: Menu = {}
    for menu in menus:
        for key, (label, target) in menu.items():
            mine = out.get(key)
            if mine and isinstance(mine[1], dict) and isinstance(target, dict):
                out[key] = (mine[0], merge(mine[1], target))
            else:
                out[key] = (label, target)
    return out


def menu_for(reading: bool, main: bool = False, holders: tuple = ()) -> Menu:
    """The menu a screen draws: the reader's or the lists' entries, then the common ones.

    ``holders`` (the app, the screen) decide which optional entries are shown.
    """
    parts = [READER] if reading else []
    parts.append(COMMON)
    if not reading:  # the reader has ten entries already: there it is space x v
        parts.append({"m": ("music & video", MEDIA)})
    if main:
        parts.append({"g": ("go to", main_go(holders))})
    return prune(merge(*parts), holders)


def aliases_for(reading: bool, main: bool = False, holders: tuple = ()) -> Menu:
    """The keys of earlier versions that still work on a screen, not drawn."""
    parts = [ALIASES]
    if reading:
        parts.append(READER_ALIASES)
    if main:
        parts.append({**MAIN_ALIASES, "t": ("source tab", source_menu(holders))})
    return prune(merge(*parts), holders)


NAMES = {
    "slash": "/", "full_stop": ".", "plus": "+", "minus": "-", "question_mark": "?", "comma": ",",
    "left_square_bracket": "[", "right_square_bracket": "]", "space": "space", "backspace": "⌫", "escape": "esc",
    "number_sign": "#",
}


class LeaderMenu(Static):
    """Shows the menu. The app feeds it keys directly, so that none get lost."""

    DEFAULT_CSS = """
    LeaderMenu {
        layer: leader; dock: bottom; width: 100%; height: auto;
        border: round $primary; background: $surface; padding: 0 1;
        border-title-color: $accent; border-title-style: bold;
        border-subtitle-color: $text-muted;
    }
    """
    CELL = 34  # widest cell, key and label
    HINT = "esc close · ⌫ back · ? keys of this menu · click works too"

    def __init__(self, menu: Menu, width: int, hidden: Menu | None = None) -> None:
        super().__init__("", markup=False)
        self.menu = menu
        self.hidden: Menu = hidden or {}  # aliases: they work here but are not drawn
        self.path = "space"
        self._trail: list[tuple[Menu, Menu, str]] = []  # the menus above, for backspace
        self._keys: list[str] = []  # the keys pressed so far
        self._width = width
        self._rows: list[list[str]] = []  # the keys shown on each line, for clicks
        self._cell = self.CELL
        self._draw()

    def _draw(self) -> None:
        self.border_title = self.path
        self.border_subtitle = self.HINT
        self.update(self._render_menu())

    def _render_menu(self) -> Text:
        """Groups first, then commands, in columns as wide as the longest entry."""
        from rich.cells import cell_len

        from lectern.ui import symbols

        groups = [(k, v) for k, v in self.menu.items() if isinstance(v[1], dict)]
        commands = [(k, v) for k, v in self.menu.items() if not isinstance(v[1], dict)]
        top = not self._trail  # the top level wears an emoji per entry
        icons = {label: symbols.menu_icon(label) if top else "" for label, _ in self.menu.values()}
        longest = max((len(NAMES.get(k, k)) + cell_len(icons[label] + label) for k, (label, _) in self.menu.items()), default=10)
        self._cell = min(self.CELL, longest + 6)
        columns = max(1, (self._width - 4) // self._cell)
        out = Text()
        self._rows = []
        for section in (groups, commands):
            if not section:
                continue
            if self._rows:
                out.append("\n")
            for start in range(0, len(section), columns):
                if self._rows:
                    out.append("\n")
                row = section[start : start + columns]
                self._rows.append([key for key, _ in row])
                for key, (label, target) in row:
                    group = isinstance(target, dict)
                    cell = Text.assemble(
                        (f"{NAMES.get(key, key):>3} ", "bold"),
                        ("+" if group else " ", "dim"),
                        icons[label],
                        (label, "bold cyan" if group else ""),
                    )
                    cell.truncate(self._cell, pad=True)
                    out.append_text(cell)
            if section is groups and commands:
                self._rows.append([])  # the blank line between them
        return out

    def key_at(self, x: int, y: int) -> str | None:
        """The key of the entry at a place in the content, if any."""
        if not 0 <= y < len(self._rows) or x < 0:
            return None
        row = self._rows[y]
        column = x // self._cell
        return row[column] if column < len(row) else None

    def on_click(self, event) -> None:
        event.stop()
        offset = event.get_content_offset(self)
        key = self.key_at(offset.x, offset.y) if offset else None
        if key is not None:
            self.app._leader_key(key)  # type: ignore[attr-defined]

    def press(self, key: str) -> tuple[bool, str | None]:
        """Handle a key. Returns whether the menu is done, and the action."""
        hidden = getattr(self, "hidden", {})
        if key == "backspace":
            if not self._trail:
                return True, None
            self.menu, self.hidden, self.path = self._trail.pop()
            self._keys.pop()
            self._draw()
            return False, None
        if key == "question_mark" and key not in self.menu:  # the keys of this branch
            return True, f"keys({' '.join(['space', *self._keys]) + ' '!r})"
        found = self.menu.get(key) or hidden.get(key)  # what is drawn wins over an alias
        if found is None:
            return True, None
        label, target = found
        if isinstance(target, str):
            return True, target
        alias = hidden.get(key)
        self._trail.append((self.menu, hidden, self.path))
        self._keys.append(NAMES.get(key, key))
        self.hidden = alias[1] if alias and isinstance(alias[1], dict) and alias[1] is not target else {}
        self.menu = target
        self.path += f" › {label}"
        self._draw()
        return False, None
