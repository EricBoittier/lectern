"""Open items as tabs, like a browser's or Vim's tab line.

Every text, notebook note, AI chat, playground project and the calendar
that is opened becomes a *tab*; a one-row strip at the top of those screens
(``ui/doctabs.py``) shows them. The lists of the main screen are not a tab:
the strip's 🏠 goes back to them (``space g h``, ``alt+0``).

The model:

* A ``Tab`` is a kind and a reference (a text's id, a note's or chat's path,
  a project's folder), a title, a group, a pin and, for texts, a position.
* Texts and the calendar keep a screen each, *installed* in the app under a
  name of their own, so that switching away keeps the place, the selection,
  the notes panel. A tab restored from a session has no screen yet: it is
  made when the tab is first shown (lazily).
* Notes, chats and projects run a program in the app's single installed
  notebook, chat and playground screens. Several note tabs share the one
  editor (showing a note tab opens its file there; Neovim keeps the other
  buffers); only one chat and one project run at a time: showing another
  chat or project tab ends the running one (after a second press), and the
  tab stays, to be resumed.
* Tabs are grouped by rabbit hole: a note's or chat's own, and for a text
  the hole it was last quoted into or opened from ("send to group" chooses
  one by hand). Pinned tabs come first, then the groups in the order they
  first appear.

The open tabs (with each text's position) are saved in ``tabs.json`` in the
data folder and come back, lazily, at the next start; named tab sets live in
the same file.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual.binding import Binding

KINDS = ("text", "note", "chat", "playground", "calendar")
EMOJI = {"text": "📖", "note": "🗒️", "chat": "🤖", "playground": "🧪", "calendar": "📅"}
PLAIN = {"text": "T", "note": "N", "chat": "AI", "playground": "P", "calendar": "Cal"}
HOME, PIN, HOLE = "🏠", "📌", "🐇"
FILE = "tabs.json"
CHORD_SECONDS = 1.0  # g then t within this
TITLE_WIDTH = 22  # the longest title in the strip, in cells

# The keys of the tabs; alt+ keys also work while a program in a terminal has the keys.
BINDINGS = [
    *(Binding(f"alt+{n}", f"app.tab_go({n})", f"Tab {n}", show=False) for n in range(1, 10)),
    Binding("alt+0", "app.tab_home", "The lists (home)", show=False),
    Binding("alt+full_stop", "app.tab_next(1)", "Next tab", show=False),
    Binding("alt+comma", "app.tab_next(-1)", "Previous tab", show=False),
    Binding("greater_than_sign", "app.tab_move(1)", "Move tab right", show=False),
    Binding("less_than_sign", "app.tab_move(-1)", "Move tab left", show=False),
]
# What macOS types for option+key when the option key is not alt.
OPTION_KEYS = {
    "¡": "tab_go(1)", "™": "tab_go(2)", "£": "tab_go(3)", "¢": "tab_go(4)", "∞": "tab_go(5)", "§": "tab_go(6)",
    "¶": "tab_go(7)", "•": "tab_go(8)", "ª": "tab_go(9)", "º": "tab_home", "≥": "tab_next(1)", "≤": "tab_next(-1)",
}


# -- the model ------------------------------------------------------------------------


@dataclass(eq=False)
class Tab:
    kind: str
    ref: str  # a text's id, a note's or chat's path, a project's folder; "" for the calendar
    title: str
    group: str = ""  # the rabbit hole's name
    pinned: bool = False
    position: int | None = None  # a text's paragraph
    chosen_group: bool = False  # sent to its group by hand
    screen: Any = field(default=None, repr=False)  # the screen showing it, while there is one

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.ref}"

    def to_json(self) -> dict:
        out: dict = {"kind": self.kind, "ref": self.ref, "title": self.title}
        if self.group:
            out["group"] = self.group
        if self.chosen_group:
            out["chosen_group"] = True
        if self.pinned:
            out["pinned"] = True
        if self.position is not None:
            out["position"] = self.position
        return out

    @classmethod
    def from_json(cls, data: dict) -> Tab | None:
        try:
            kind = str(data["kind"])
            if kind not in KINDS:
                return None
            position = data.get("position")
            return cls(
                kind, str(data.get("ref", "")), str(data.get("title", "")) or kind, str(data.get("group", "")),
                bool(data.get("pinned")), int(position) if position is not None else None, bool(data.get("chosen_group")),
            )
        except (KeyError, TypeError, ValueError):
            return None


def sections(tabs: list[Tab]) -> list[tuple[str | None, list[Tab]]]:
    """Pinned tabs (``None``), then each group in the order it first appears ("" is no group)."""
    pinned = [tab for tab in tabs if tab.pinned]
    groups: dict[str, list[Tab]] = {}
    for tab in tabs:
        if not tab.pinned:
            groups.setdefault(tab.group, []).append(tab)
    out: list[tuple[str | None, list[Tab]]] = [(None, pinned)] if pinned else []
    return out + list(groups.items())


def ordered(tabs: list[Tab]) -> list[Tab]:
    return [tab for _, members in sections(tabs) for tab in members]


def move(tabs: list[Tab], tab: Tab, step: int) -> list[Tab]:
    """The tabs with one moved a place left (-1) or right (1) among its section.

    At the edge of its group the whole group moves past the next one; pinned
    tabs stay first.
    """
    parts = [(name, list(members)) for name, members in sections(tabs)]
    for index, (name, members) in enumerate(parts):
        if tab not in members:
            continue
        at = members.index(tab)
        to = at + step
        if 0 <= to < len(members):
            members[at], members[to] = members[to], members[at]
        elif name is not None:
            other = index + step
            if 0 <= other < len(parts) and parts[other][0] is not None:
                parts[index], parts[other] = parts[other], parts[index]
        break
    return [t for _, members in parts for t in members]


def mark(kind: str) -> str:
    if _emoji():
        return EMOJI.get(kind, "•")
    return PLAIN.get(kind, "?")


def _emoji() -> bool:
    try:
        from lectern.ui import symbols

        return symbols.emoji()
    except Exception:  # noqa: BLE001 - the symbols setting is a nicety
        return True


def _cut(title: str, width: int) -> str:
    if cell_len(title) <= width:
        return title
    out = ""
    for char in title:
        if cell_len(out + char) >= width:
            break
        out += char
    return out.rstrip() + "…"


def strip(tabs: list[Tab], active: Tab | None, width: int) -> tuple[Text, list[tuple[int, int, str]]]:
    """The strip's line, and where each target is: (start, end, "home" or a tab's key)."""
    shown = ordered(tabs)
    numbers = {tab.key: n for n, tab in enumerate(shown, 1)}
    emoji = _emoji()
    home = f" {HOME} " if emoji else " ⌂ "
    for title_width in (TITLE_WIDTH, 16, 12, 8, 5, 3):
        pieces: list[tuple[str, str, str | None]] = []  # text, style, target
        for name, members in sections(tabs):
            pieces.append((" │ ", "dim", None))
            if name is None:
                pieces.append(((PIN if emoji else "pinned") + " ", "dim", None))
            elif name:
                pieces.append((f"{HOLE if emoji else '~'} {_cut(name, max(4, title_width - 4))}: ", "bold dim", None))
            for tab in members:
                number = numbers[tab.key]
                label = f" {number if number <= 9 else ''}{mark(tab.kind)} {_cut(tab.title, title_width)} "
                lazy = tab.screen is None and tab.kind in ("text", "calendar")
                style = "bold reverse" if tab is active else ("italic" if lazy else "")
                pieces.append((label, style, tab.key))
        if sum(cell_len(text) for text, _, _ in pieces) + cell_len(home) <= width:
            break
    # still too wide: leave out tabs on the left until the active one is in view
    total = sum(cell_len(text) for text, _, _ in pieces)
    if total + cell_len(home) > width and active is not None:
        try:
            last = max(i for i, piece in enumerate(pieces) if piece[2] == active.key)
        except ValueError:
            last = len(pieces) - 1
        while len(pieces) > 1 and sum(cell_len(t) for t, _, _ in pieces[: last + 1]) + cell_len(home) + 1 > width:
            pieces.pop(0)
            last -= 1
        pieces.insert(0, ("…", "dim", None))
    out = Text(no_wrap=True, overflow="crop")
    spans: list[tuple[int, int, str]] = []
    out.append(home, "bold")
    spans.append((0, cell_len(home), "home"))
    x = cell_len(home)
    for text, style, target in pieces:
        out.append(text, style)
        if target:
            spans.append((x, x + cell_len(text), target))
        x += cell_len(text)
    return out, spans


class Workspace:
    """The open tabs, which one is in front, the recent ones, and their saved form."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.tabs: list[Tab] = []
        self.active: Tab | None = None
        self.recent: list[Tab] = []  # most recently shown first
        self.text_groups: dict[str, str] = {}  # a text's id: the rabbit hole it last went to
        self.sets: dict[str, list[dict]] = {}

    # -- tabs --------------------------------------------------------------

    def find(self, kind: str, ref: str) -> Tab | None:
        return next((tab for tab in self.tabs if tab.kind == kind and tab.ref == ref), None)

    def by_key(self, key: str) -> Tab | None:
        return next((tab for tab in self.tabs if tab.key == key), None)

    def add(self, tab: Tab, after: Tab | None = None) -> Tab:
        """A new tab, just after ``after`` (the tab in front) if given, else at the end."""
        if after is not None and after in self.tabs:
            self.tabs.insert(self.tabs.index(after) + 1, tab)
        else:
            self.tabs.append(tab)
        self.tabs = ordered(self.tabs)
        return tab

    def remove(self, tab: Tab) -> None:
        if tab in self.tabs:
            self.tabs.remove(tab)
        self.recent = [other for other in self.recent if other is not tab]
        if self.active is tab:
            self.active = None

    def show(self, tab: Tab | None) -> bool:
        """Mark a tab as in front; whether that changed."""
        if tab is self.active:
            return False
        self.active = tab
        if tab is not None:
            self.recent = [tab, *(other for other in self.recent if other is not tab)]
        return True

    def previous(self, besides: Tab | None = None) -> Tab | None:
        """The tab shown most recently before ``besides`` (the one in front)."""
        besides = besides or self.active
        return next((tab for tab in self.recent if tab is not besides and tab in self.tabs), None)

    def neighbour(self, step: int) -> Tab | None:
        shown = ordered(self.tabs)
        if not shown:
            return None
        if self.active not in shown:
            return shown[0 if step > 0 else -1]
        return shown[(shown.index(self.active) + step) % len(shown)]

    def number(self, n: int) -> Tab | None:
        shown = ordered(self.tabs)
        return shown[n - 1] if 1 <= n <= len(shown) else None

    def move(self, tab: Tab, step: int) -> None:
        self.tabs = move(self.tabs, tab, step)

    def pin(self, tab: Tab) -> None:
        tab.pinned = not tab.pinned
        self.tabs = ordered(self.tabs)

    def send(self, tab: Tab, group: str) -> None:
        tab.group = group
        tab.chosen_group = True
        if tab.kind == "text":
            self.text_groups[tab.ref] = group
        self.tabs = ordered(self.tabs)

    def groups(self) -> list[str]:
        return [name for name, _ in sections(self.tabs) if name]

    # -- saving ------------------------------------------------------------

    def snapshot(self) -> list[dict]:
        out = []
        for tab in ordered(self.tabs):
            screen = tab.screen
            if tab.kind == "text" and screen is not None and getattr(screen, "loaded", False):
                try:
                    tab.position = screen.view.top_paragraph
                except Exception:  # noqa: BLE001 - keep the last known place
                    pass
            out.append(tab.to_json())
        return out

    def save(self) -> None:
        if self.path is None:
            return
        data = {
            "tabs": self.snapshot(),
            "active": self.active.key if self.active else "",
            "text_groups": self.text_groups,
            "sets": self.sets,
            "saved": time.time(),
        }
        try:
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            temporary.replace(self.path)
        except OSError:
            pass  # tabs are a convenience: never stop the app for them

    def load(self) -> list[Tab]:
        """The saved tabs (without screens), and the sets and groups kept with them."""
        if self.path is None or not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, dict):
            return []
        groups = data.get("text_groups")
        self.text_groups = {str(k): str(v) for k, v in groups.items()} if isinstance(groups, dict) else {}
        sets = data.get("sets")
        self.sets = {str(k): v for k, v in sets.items() if isinstance(v, list)} if isinstance(sets, dict) else {}
        return self.parse(data.get("tabs"))

    @staticmethod
    def parse(items) -> list[Tab]:
        if not isinstance(items, list):
            return []
        found = [Tab.from_json(item) for item in items if isinstance(item, dict)]
        out: list[Tab] = []
        for tab in found:
            if tab is not None and not any(other.key == tab.key for other in out):
                out.append(tab)
        return out

    def restore(self, tabs: list[Tab]) -> list[Tab]:
        """Add tabs not open yet; the ones added."""
        added = []
        for tab in tabs:
            if self.find(tab.kind, tab.ref) is None:
                self.tabs.append(tab)
                added.append(tab)
        self.tabs = ordered(self.tabs)
        return added


# -- the app's side ---------------------------------------------------------------------


def identify(app, screen) -> tuple[str, str, str, str] | None:
    """The tab a screen shows: kind, reference, title and natural group; None for other screens."""
    from lectern.app import CalendarScreen, NotebookScreen, ReaderScreen
    from lectern.assistantscreen import ChatScreen
    from lectern.playgroundscreen import PlaygroundScreen

    if isinstance(screen, ReaderScreen):
        return "text", str(screen.book.id), screen.book.short_title, ""
    if isinstance(screen, NotebookScreen):
        return "note", str(screen.path), screen.path.stem, _hole_name(app, screen.path)
    if isinstance(screen, ChatScreen):
        return "chat", str(screen.chat.path), screen.chat.title, screen.chat.hole.name
    if isinstance(screen, PlaygroundScreen):
        return "playground", str(screen.project.folder), screen.project.name, ""
    if isinstance(screen, CalendarScreen):
        return "calendar", "", "Calendar", ""
    return None


def _hole_name(app, path: Path) -> str:
    from lectern import notebook

    try:
        hole = notebook.hole_of(notebook.directory(app.notes), path)
    except (OSError, AttributeError):
        return ""
    return hole.name if hole else ""


class WorkspaceActions:
    """Tabs of open items; mixed into the app class.

    The app calls ``start_workspace`` once mounted, ``workspace_key`` for every
    key before anything else sees it, and ``close_tab`` / ``leave_tab`` where a
    screen closes or is left.
    """

    _workspace: Workspace | None = None
    _tab_chord: tuple[float, Any, Any] | None = None  # g pressed: when, where, the place before
    _tab_closing: list = []
    _tab_shown_from: Any = None  # the screen in front before the current one
    _tab_confirm: str = ""  # a tab whose showing ends a running program, pressed once

    @property
    def workspace(self) -> Workspace:
        if self._workspace is None:
            from lectern import paths

            try:
                path = paths.data_dir() / FILE
            except OSError:
                path = None
            self._workspace = Workspace(path)
            self._tab_closing = []
        return self._workspace

    def start_workspace(self) -> None:
        """Follow the screens, and bring back the tabs of the last session, not loaded yet."""
        restored = self.workspace.restore(self.workspace.load())
        self.screen_change_signal.subscribe(self, self._tab_screen_changed)  # type: ignore[attr-defined]
        self.set_interval(0.5, self.sync_tabs)  # type: ignore[attr-defined]
        if restored:
            self.notify(f"{len(restored)} tabs from last time: alt+1…9 or space g g")  # type: ignore[attr-defined]

    # -- following the screens --------------------------------------------

    def _tab_screen_changed(self, screen) -> None:
        self.sync_tabs(screen)

    def _is_tab_screen(self, screen) -> bool:
        return identify(self, screen) is not None

    def sync_tabs(self, screen=None) -> None:
        """Make the screen in front a tab (and the strip show it); forget screens that ended."""
        from textual.screen import ModalScreen

        ws = self.workspace
        screen = screen if screen is not None else self.screen  # type: ignore[attr-defined]
        changed = self._sweep_tabs()
        if isinstance(screen, ModalScreen):
            return
        found = identify(self, screen)
        before = self._tab_shown_from
        if screen is not before:
            self._tab_shown_from = screen
        if found is None:
            if changed:
                ws.save()
            return
        kind, ref, title, group = found
        tab = ws.find(kind, ref)
        if tab is None:
            for other in ws.tabs:  # one screen, another note (or chat) now
                if other.screen is screen:
                    other.screen = None
            if kind == "text" and not group:
                group = ws.text_groups.get(ref, "")
                came_from = identify(self, before) if before is not None and before is not screen else None
                if not group and came_from and came_from[0] in ("note", "chat"):
                    group = came_from[3]  # opened from a rabbit hole's note or chat
                if group:
                    ws.text_groups[ref] = group
            tab = ws.add(Tab(kind, ref, title, group), after=ws.active)
            changed = True
        else:
            if tab.title != title:
                tab.title, changed = title, True
            if group and not tab.chosen_group and tab.group != group:
                tab.group, changed = group, True
                ws.tabs = ordered(ws.tabs)
        if tab.screen is not screen:
            for other in ws.tabs:
                if other is not tab and other.screen is screen:
                    other.screen = None
            old = tab.screen
            tab.screen = screen
            if old is not None and kind in ("text", "calendar"):
                self._tab_closing.append(old)
            changed = True
        if kind in ("text", "calendar") and not self.is_screen_installed(screen):  # type: ignore[attr-defined]
            self.install_screen(screen, f"tab-{kind}-{id(screen)}")  # type: ignore[attr-defined]
        changed = ws.show(tab) or changed
        self._tab_strip(screen)
        if changed:
            ws.save()

    def _sweep_tabs(self) -> bool:
        """Forget tabs whose screen ended; remove the screens of closed tabs once off the stack."""
        ws = self.workspace
        stack = self.screen_stack  # type: ignore[attr-defined]
        changed = False
        for tab in list(ws.tabs):
            screen = tab.screen
            if screen is None:
                continue
            alive = self.is_screen_installed(screen) or screen in stack  # type: ignore[attr-defined]
            if not alive:
                ws.remove(tab)  # its program ended, or the screen was closed elsewhere
                changed = True
            elif tab.kind in ("note", "chat", "playground"):
                current = identify(self, screen)
                if current is None or (current[0], current[1]) != (tab.kind, tab.ref):
                    tab.screen = None  # the screen shows another note now
        for screen in list(self._tab_closing):
            if screen in stack:
                continue
            self._tab_closing.remove(screen)
            if self.is_screen_installed(screen):  # type: ignore[attr-defined]
                self.uninstall_screen(screen)  # type: ignore[attr-defined]
            self.call_after_refresh(self._tab_remove_screen, screen)  # type: ignore[attr-defined]
        return changed

    def _tab_remove_screen(self, screen) -> None:
        """A closed tab's screen, if nothing removed it on leaving the stack."""
        if screen.is_attached and screen not in self.screen_stack and not self.is_screen_installed(screen):  # type: ignore[attr-defined]
            screen.remove()

    def _tab_strip(self, screen) -> None:
        from lectern.ui.doctabs import DocTabs

        def place() -> None:
            if not screen.is_attached:
                return
            strips = screen.query(DocTabs)
            if strips:
                strips.first().refresh()
                return
            children = list(screen.children)
            screen.mount(DocTabs(), before=children[0] if children else None)

        if screen.is_mounted:
            place()
        else:
            self.call_after_refresh(place)  # type: ignore[attr-defined]

    # -- showing a tab -------------------------------------------------------

    def _tab_show_screen(self, screen) -> None:
        """Bring a screen to the front: back down the stack to it, else in place of the tab in front."""
        if screen is self.screen:  # type: ignore[attr-defined]
            return
        stack = self.screen_stack  # type: ignore[attr-defined]
        if screen in stack:
            while self.screen is not screen and len(self.screen_stack) > 1:  # type: ignore[attr-defined]
                self.pop_screen()  # type: ignore[attr-defined]
        elif self._is_tab_screen(self.screen) and len(stack) > 1:  # type: ignore[attr-defined]
            self.switch_screen(screen)  # type: ignore[attr-defined]
        else:
            self.push_screen(screen)  # type: ignore[attr-defined]
        theme = getattr(self, "theme", None)
        if getattr(screen, "loaded", False) and getattr(screen, "_tab_theme", theme) != theme:
            screen.apply_aids()  # the colours changed while it was away
            screen.draw_formulas()
        if hasattr(screen, "loaded"):
            screen._tab_theme = theme

    def show_tab(self, tab: Tab) -> None:
        """Show a tab, making its screen if it has none (a tab restored from a session)."""
        from lectern.app import CalendarScreen, ReaderScreen

        if tab.screen is not None and (self.is_screen_installed(tab.screen) or tab.screen in self.screen_stack):  # type: ignore[attr-defined]
            if tab.kind not in ("note", "chat", "playground") or self._still_shows(tab):
                self._tab_show_screen(tab.screen)
                return
        if tab.kind == "text":
            try:
                book = self.catalog.find(int(tab.ref))  # type: ignore[attr-defined]
            except ValueError:
                book = None
            if book is None:
                self.notify("That text is no longer known; its tab is closed", severity="warning")  # type: ignore[attr-defined]
                self.workspace.remove(tab)
                self.workspace.save()
                return
            screen = ReaderScreen(book, tab.position)
        elif tab.kind == "calendar":
            screen = CalendarScreen()
        else:
            self._show_program_tab(tab)
            return
        tab.screen = screen
        self.install_screen(screen, f"tab-{tab.kind}-{id(screen)}")  # type: ignore[attr-defined]
        self._tab_show_screen(screen)

    def show_open_text(self, book, paragraph: int | None = None) -> bool:
        """Show a text's tab if it is open already, at ``paragraph`` if given; whether it was."""
        tab = self.workspace.find("text", str(book.id))
        if tab is None:
            return False
        screen = tab.screen
        if paragraph is not None:
            if screen is None:
                tab.position = paragraph
            elif not getattr(screen, "loaded", False):
                screen.start_paragraph = paragraph
        self.show_tab(tab)
        screen = tab.screen
        if paragraph is not None and screen is not None and getattr(screen, "loaded", False):
            screen.view.scroll_to_paragraph(paragraph)
        return True

    def _still_shows(self, tab: Tab) -> bool:
        found = identify(self, tab.screen)
        return found is not None and (found[0], found[1]) == (tab.kind, tab.ref)

    def _show_program_tab(self, tab: Tab) -> None:
        """A note, chat or project: opened in the app's one editor, chat or playground."""
        path = Path(tab.ref)
        if tab.kind == "note":
            if not path.exists():
                self.notify(f"The note “{tab.title}” is gone; its tab is closed", severity="warning")  # type: ignore[attr-defined]
                self.workspace.remove(tab)
                return
            self.open_notebook(path)  # type: ignore[attr-defined]
            return
        if tab.kind == "chat":
            from lectern import assistantscreen

            running = assistantscreen.installed(self)
            if running is not None and running.terminal.running and running.chat.path != path:
                if not self._tab_confirmed(tab, f"the chat “{running.chat.title}”"):
                    return
                self._tab_detach(running)
            assistantscreen.open_chat(self, path)
            return
        from lectern import playground

        project = playground.project(path) if path.is_dir() else None
        if project is None:
            self.notify(f"The project “{tab.title}” is gone; its tab is closed", severity="warning")  # type: ignore[attr-defined]
            self.workspace.remove(tab)
            return
        running = self._playground_screen()  # type: ignore[attr-defined]
        if running is not None and running.terminal.running and running.project.folder != project.folder:
            if not self._tab_confirmed(tab, f"the project “{running.project.name}”"):
                return
            self._tab_detach(running)
        self.open_playground(project)  # type: ignore[attr-defined]

    def _tab_confirmed(self, tab: Tab, running: str) -> bool:
        if self._tab_confirm == tab.key:
            self._tab_confirm = ""
            return True
        self._tab_confirm = tab.key
        self.notify(f"Only one runs at a time: showing “{tab.title}” ends {running} (its tab stays). Again to go on", severity="warning")  # type: ignore[attr-defined]
        return False

    def _tab_detach(self, screen) -> None:
        """Keep the tab of a screen about to be replaced, to be opened again later."""
        for tab in self.workspace.tabs:
            if tab.screen is screen:
                tab.screen = None

    # -- closing and leaving ------------------------------------------------

    def _tab_of(self, screen) -> Tab | None:
        found = identify(self, screen)
        return self.workspace.find(found[0], found[1]) if found else None

    def close_tab(self, screen=None) -> None:
        """Close the tab in front (or a screen's): back to the previous tab, else to what is below."""
        screen = screen if screen is not None else self.screen  # type: ignore[attr-defined]
        ws = self.workspace
        tab = self._tab_of(screen)
        if tab is not None and tab.pinned:
            self.notify(f"{PIN} “{tab.title}” is pinned: space g P unpins it", severity="warning")  # type: ignore[attr-defined]
            return
        previous = ws.previous(tab) if tab is not None else None
        if tab is not None:
            ws.remove(tab)
        if screen is self.screen:  # type: ignore[attr-defined]
            if previous is not None:
                self.show_tab(previous)
            if self.screen is screen and len(self.screen_stack) > 1:  # type: ignore[attr-defined]
                self.pop_screen()  # type: ignore[attr-defined]
        if tab is None or tab.kind in ("text", "calendar"):
            if screen not in self._tab_closing and self.is_screen_installed(screen):  # type: ignore[attr-defined]
                self._tab_closing.append(screen)
        else:
            tab.screen = None
        self._sweep_tabs()
        ws.save()

    def leave_tab(self, screen=None) -> None:
        """Leave a screen open: to the tab shown before it, else to what is below it."""
        screen = screen if screen is not None else self.screen  # type: ignore[attr-defined]
        tab = self._tab_of(screen)
        previous = self.workspace.previous(tab)
        if previous is not None and screen is self.screen:  # type: ignore[attr-defined]
            self.show_tab(previous)
            if self.screen is not screen:  # type: ignore[attr-defined]
                return
        if screen is self.screen and len(self.screen_stack) > 1:  # type: ignore[attr-defined]
            self.pop_screen()  # type: ignore[attr-defined]

    # -- keys ------------------------------------------------------------------

    def workspace_key(self, event) -> bool:
        """Tab keys before anything else sees them: alt+ keys over a terminal, and g t / g T."""
        from textual.screen import ModalScreen
        from textual.widgets import Input, TextArea

        from lectern.bookview import BookView
        from lectern.terminal import TerminalPane

        if getattr(self, "_leader", None) is not None or isinstance(self.screen, ModalScreen):  # type: ignore[attr-defined]
            self._tab_chord = None
            return False
        key, focused = event.key, self.focused  # type: ignore[attr-defined]
        typing = isinstance(focused, (Input, TextArea))
        if isinstance(focused, TerminalPane):
            action = next((b.action for b in BINDINGS if b.key == key and b.key.startswith("alt+")), None)
            if action:
                self.call_later(self.run_action, action)  # type: ignore[attr-defined]
                return True
            return False
        if typing:
            return False
        if event.character in OPTION_KEYS and not key.startswith("ctrl+"):
            self.call_later(self.run_action, OPTION_KEYS[event.character])  # type: ignore[attr-defined]
            return True
        if isinstance(focused, BookView) and (focused.selecting or focused.flash is not None):
            return False
        if not self._is_tab_screen(self.screen):  # type: ignore[attr-defined]
            self._tab_chord = None
            return False
        chord, self._tab_chord = self._tab_chord, None
        if key == "g":
            place = None
            if isinstance(focused, BookView):
                place = ("paragraph", focused.top_paragraph) if focused.lines else None
            elif focused is not None and hasattr(focused, "scroll_offset"):
                place = ("y", focused.scroll_offset.y)
            self._tab_chord = (time.monotonic(), focused, place)
            return False
        if key in ("t", "T") and chord and time.monotonic() - chord[0] <= CHORD_SECONDS:
            widget, place = chord[1], chord[2]
            if widget is not None and place is not None:  # g went to the top: back to where it was
                if place[0] == "paragraph":
                    widget.scroll_to_paragraph(place[1])
                else:
                    widget.scroll_to(y=place[1], animate=False)
            self.action_tab_next(1 if key == "t" else -1)
            return True
        return False

    # -- actions ---------------------------------------------------------------

    def action_tab_go(self, number: int) -> None:
        """The tab of a number, as the strip numbers them."""
        tab = self.workspace.number(number)
        if tab is None:
            self.notify(f"No tab {number}" if self.workspace.tabs else "No tabs open: open a text, a note or a chat")  # type: ignore[attr-defined]
            return
        self.show_tab(tab)

    def action_tab_next(self, step: int = 1) -> None:
        ws = self.workspace
        if not ws.tabs:
            self.notify("No tabs open")  # type: ignore[attr-defined]
            return
        on_tab = self._is_tab_screen(self.screen)  # type: ignore[attr-defined]
        tab = ws.neighbour(step) if on_tab else (ws.active if ws.active in ws.tabs else ws.number(1))
        if tab is not None:
            self.show_tab(tab)

    def action_tab_home(self) -> None:
        """The lists; the tabs stay open."""
        action = getattr(self, "action_home", None)
        if action:
            action()

    def action_tab_close(self) -> None:
        if not self._is_tab_screen(self.screen):  # type: ignore[attr-defined]
            self.notify("The lists are not a tab: nothing to close here")  # type: ignore[attr-defined]
            return
        tab = self._tab_of(self.screen)  # type: ignore[attr-defined]
        if tab is not None and tab.kind == "text" and not tab.pinned:
            back = getattr(self.screen, "action_back", None)  # type: ignore[attr-defined]
            if back:  # as q does: an open editor beside the text is asked about first
                back()
                return
        self.close_tab()

    def action_tab_move(self, step: int) -> None:
        tab = self._tab_of(self.screen)  # type: ignore[attr-defined]
        if tab is None:
            return
        self.workspace.move(tab, step)
        self.workspace.save()
        self._tab_strip(self.screen)  # type: ignore[attr-defined]

    def action_tab_pin(self) -> None:
        tab = self._tab_of(self.screen)  # type: ignore[attr-defined]
        if tab is None:
            self.notify("Pin works on a tab: a text, a note, a chat, a project or the calendar")  # type: ignore[attr-defined]
            return
        self.workspace.pin(tab)
        self.workspace.save()
        self._tab_strip(self.screen)  # type: ignore[attr-defined]
        self.notify(f"{PIN} Pinned “{tab.title}”: first, and kept from closing" if tab.pinned else f"Unpinned “{tab.title}”")  # type: ignore[attr-defined]

    def _tab_preview(self, value) -> Text:
        if value == "home":
            return Text("The lists of sources: search and open texts", style="dim")
        tab = self.workspace.by_key(value)
        if tab is None:
            return Text("")
        head = Text.assemble((f"{mark(tab.kind)} {tab.title}", "bold"), (f"   {HOLE} {tab.group}" if tab.group else "", "dim"), "\n\n")
        if tab.kind == "text":
            view = getattr(tab.screen, "view", None)
            paras = getattr(view, "paras", None) if getattr(tab.screen, "loaded", False) else None
            if paras:
                top = view.top_paragraph
                return head + Text("\n\n".join(paras[top : top + 12]))
            where = f"¶{tab.position + 1}" if tab.position is not None else "where it was left"
            return head + Text(f"Not loaded yet: opens at {where}", style="dim")
        if tab.kind == "calendar":
            return head + Text("The calendar: days, what was read, tasks", style="dim")
        path = Path(tab.ref)
        if tab.kind == "playground":
            from lectern import playground

            project = playground.project(path) if path.is_dir() else None
            path = project.entry if project else path
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            return head + Text(str(exc), style="dim")
        return head + Text(content[-20_000:] if tab.kind == "chat" else content[:20_000])

    def action_tab_pick(self, initial: str = "") -> None:
        """Every tab, by group; the preview shows where each is."""
        from lectern.picker import Item, fuzzy

        ws = self.workspace
        items = [Item(Text.assemble((f"{HOME} " if _emoji() else "⌂ ", "bold"), "The lists (home)"), "home lists", "home")]
        for number, tab in enumerate(ordered(ws.tabs), 1):
            label = Text.assemble(
                (f"{number:>2} ", "dim"), (PIN + " " if tab.pinned else ""), f"{mark(tab.kind)} ", (tab.title, "bold" if tab is ws.active else ""),
                (f"  {HOLE} {tab.group}" if tab.group else "", "dim"),
            )
            items.append(Item(label, f"{tab.title} {tab.group} {tab.kind}", tab.key))

        def chosen(value) -> None:
            if value == "home":
                self.action_tab_home()
                return
            tab = ws.by_key(value)
            if tab is not None:
                self.show_tab(tab)

        self._pick(self.action_tab_pick, "Tabs", fuzzy(items), self._tab_preview, chosen, initial, "a tab to show")  # type: ignore[attr-defined]

    def action_tab_group(self, initial: str = "") -> None:
        """Send the tab in front to a rabbit hole's group, or to none."""
        from lectern import notebook
        from lectern.picker import Item, fuzzy

        tab = self._tab_of(self.screen)  # type: ignore[attr-defined]
        if tab is None:
            self.notify("Send to group works on a tab")  # type: ignore[attr-defined]
            return
        names = list(self.workspace.groups())
        try:
            names += [hole.name for hole in notebook.holes(notebook.directory(self.notes))]  # type: ignore[attr-defined]
        except OSError:
            pass
        names = list(dict.fromkeys(names))
        items = [Item(Text.assemble(f"{HOLE} " if _emoji() else "~ ", name), name, name) for name in names]
        items.append(Item(Text("no group", style="italic"), "no group none", ""))

        def find(prompt: str, tick) -> list[Item]:
            found = fuzzy(items)(prompt, tick)
            name = prompt.strip()
            if name and name not in names:
                found.append(Item(Text.assemble(("+ new group: ", "bold"), name), name, name))
            return found

        def chosen(value) -> None:
            if value is None:
                return
            self.workspace.send(tab, value)
            self.workspace.save()
            self._tab_strip(self.screen)  # type: ignore[attr-defined]

        def show(value) -> Text:
            inside = [other.title for other in self.workspace.tabs if other.group == value]
            return Text("\n".join(inside) or "(no tabs in it yet)")

        self._pick(self.action_tab_group, f"Send “{tab.title}” to a group", find, show, chosen, initial, "a rabbit hole; a new name makes a group")  # type: ignore[attr-defined]

    def action_tab_save_set(self) -> None:
        """Keep the open tabs under a name."""
        from lectern.app import OpenScreen

        ws = self.workspace
        if not ws.tabs:
            self.notify("No tabs open to save")  # type: ignore[attr-defined]
            return
        group = ws.active.group if ws.active else ""

        def done(name: str | None) -> None:
            if not name:
                return
            ws.sets[name] = ws.snapshot()
            ws.save()
            self.notify(f"Saved {len(ws.sets[name])} tabs as “{name}”: space g o opens them")  # type: ignore[attr-defined]

        self.push_screen(OpenScreen("Name of this tab set", "a name", group), done)  # type: ignore[attr-defined]

    def action_tab_open_set(self, initial: str = "") -> None:
        """Open a saved tab set beside the open tabs, lazily."""
        from lectern.picker import Item, fuzzy

        ws = self.workspace
        if not ws.sets:
            self.notify("No tab sets yet: space g S saves the open tabs as one")  # type: ignore[attr-defined]
            return
        items = []
        for name, tabs in ws.sets.items():
            items.append(Item(Text.assemble((name, "bold"), (f"  {len(tabs)} tabs", "dim")), name, ("open", name)))
            items.append(Item(Text.assemble(("  forget ", "dim"), name), f"forget {name}", ("forget", name)))

        def show(value) -> Text:
            what, name = value
            if what == "forget":
                return Text(f"Forget the set “{name}” (its notes and texts stay)", style="dim")
            return Text("\n".join(
                f"{PIN + ' ' if tab.pinned else ''}{mark(tab.kind)} {tab.title}{f'   {HOLE} {tab.group}' if tab.group else ''}"
                for tab in ws.parse(ws.sets.get(name))
            ))

        def chosen(value) -> None:
            what, name = value
            if what == "forget":
                ws.sets.pop(name, None)
                ws.save()
                self.notify(f"Forgot the tab set “{name}”")  # type: ignore[attr-defined]
                return
            wanted = ws.parse(ws.sets.get(name))
            added = ws.restore(wanted)
            ws.save()
            self.notify(f"“{name}”: {len(added)} tabs opened, {len(wanted) - len(added)} were open already")  # type: ignore[attr-defined]
            first = wanted and ws.find(wanted[0].kind, wanted[0].ref)
            if first:
                self.show_tab(first)

        self._pick(self.action_tab_open_set, "Tab sets", fuzzy(items), show, chosen, initial, "a set opens beside the tabs open now")  # type: ignore[attr-defined]

    def tab_quoted(self, book_id: int, note: Path | None) -> None:
        """A text was quoted into a note: it joins that note's rabbit hole."""
        group = _hole_name(self, note) if note else ""
        self._tab_join(str(book_id), group)

    def tab_quoted_into_chat(self, book_id: int) -> None:
        from lectern import assistantscreen

        screen = assistantscreen.installed(self)
        if screen is not None:
            self._tab_join(str(book_id), screen.chat.hole.name)

    def _tab_join(self, ref: str, group: str) -> None:
        if not group:
            return
        ws = self.workspace
        ws.text_groups[ref] = group
        tab = ws.find("text", ref)
        if tab is not None and not tab.chosen_group and tab.group != group:
            tab.group = group
            ws.tabs = ordered(ws.tabs)
            if tab.screen is not None and tab.screen.is_attached:
                self._tab_strip(tab.screen)
        ws.save()
