"""Every key and command of the app, gathered from the real bindings and menus.

Nothing here is written by hand: the lists follow the ``BINDINGS`` of the
screens and widgets and the trees of the leader menu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from textual.binding import Binding
from textual.dom import DOMNode

from lectern import leader

# Friendlier names for where keys work; others come from the class name.
CONTEXT_NAMES = {
    "LecternApp": "Everywhere",
    "MainScreen": "Lists",
    "FeedScreen": "Feed",
    "ReaderScreen": "Reader",
    "BrowseScreen": "Browse Gutenberg",
    "ShelfScreen": "Shelf",
    "FeedsScreen": "Feeds",
    "CalendarScreen": "Calendar",
    "PickerScreen": "Pickers",
    "NotesPanel": "Notes panel",
    "BookView": "Text",
    "ReadingScreen": "Reading aids",
    "BibtexScreen": "BibTeX",
    "InfoScreen": "Details",
    "NotebookScreen": "Notebook",
}
KEY_NAMES = {
    **leader.NAMES,
    "backspace": "backspace",
    "full_stop": ".", "comma": ",", "enter": "enter", "escape": "esc", "pagedown": "pgdn", "pageup": "pgup",
    "left_square_bracket": "[", "right_square_bracket": "]", "question_mark": "?", "exclamation_mark": "!",
    "colon": ":", "semicolon": ";", "apostrophe": "'", "quotation_mark": '"', "number_sign": "#",
    "asterisk": "*", "equals_sign": "=", "underscore": "_", "tilde": "~", "grave_accent": "`",
}


@dataclass(frozen=True)
class Entry:
    keys: str  # as typed: "space f g", "ctrl+t t"
    description: str
    context: str  # where it works: "Everywhere", "Lists", "Reader"…
    action: str  # a leader action name, or a binding's action
    kind: str  # "menu" or "key"
    group: str = ""  # the menus above a leader entry: "find"

    @property
    def search_text(self) -> str:
        return f"{self.description} {self.group} {self.keys} {self.context}"


def key_name(key: str) -> str:
    """How a key reads: "left_square_bracket" is "[", "ctrl+t" stays."""
    if "+" in key and key not in ("plus",):
        *mods, last = key.split("+")
        return "+".join([*mods, KEY_NAMES.get(last, last)])
    return KEY_NAMES.get(key, key)


def humanise(action: str) -> str:
    """A description for an action without one: "app.pop_screen" is "pop screen"."""
    name = re.sub(r"\(.*\)$", "", action.split(".")[-1])
    return name.replace("_", " ")


def context_name(cls: type) -> str:
    if cls.__name__ in CONTEXT_NAMES:
        return CONTEXT_NAMES[cls.__name__]
    name = re.sub(r"(Screen|Widget|Pane)$", "", cls.__name__) or cls.__name__
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)


def menu_entries(menu: leader.Menu, context: str, prefix: tuple[str, ...] = ("space",), group: tuple[str, ...] = ()) -> list[Entry]:
    """The commands of a leader menu, its groups flattened."""
    out = []
    for key, (label, target) in menu.items():
        keys = (*prefix, key_name(key))
        if isinstance(target, dict):
            out += menu_entries(target, context, keys, (*group, label))
        else:
            out.append(Entry(" ".join(keys), label, context, target, "menu", " › ".join(group)))
    return out


def _own_bindings(cls: type) -> list[Binding]:
    """The bindings a class and its Lectern ancestors declare, nearest first."""
    out: list[Binding] = []
    for base in cls.__mro__:
        if base.__module__.startswith("lectern") and "BINDINGS" in base.__dict__:
            for binding in base.__dict__["BINDINGS"]:
                out.append(binding if isinstance(binding, Binding) else Binding(*binding))
    return out


def binding_entries(cls: type, context: str | None = None) -> list[Entry]:
    """One entry per binding of a class, keys that share an action together."""
    context = context or context_name(cls)
    found: dict[str, tuple[list[str], str]] = {}  # action: keys, description
    taken: set[str] = set()
    for binding in _own_bindings(cls):
        for key in (key.strip() for key in binding.key.split(",")):
            if key in taken:
                continue  # the subclass's binding replaces the one it inherits
            taken.add(key)
            keys, description = found.setdefault(binding.action, ([], binding.description or humanise(binding.action)))
            keys.append(key_name(key))
    return [Entry(" / ".join(keys), description, context, action, "key") for action, (keys, description) in found.items()]


def _subclasses(cls: type) -> list[type]:
    found = []
    for sub in cls.__subclasses__():
        found.append(sub)
        found += _subclasses(sub)
    return found


def binding_classes() -> list[type]:
    """Lectern's screens and widgets that have keys, without abstract bases."""
    from lectern import app, feedscreen  # noqa: F401 - they define the screens

    classes = [c for c in dict.fromkeys(_subclasses(DOMNode)) if c.__module__.startswith("lectern") and _own_bindings(c)]
    # A base whose keys every subclass repeats (BookActions) is not a place of its own.
    leaves = [c for c in classes if not any(other is not c and issubclass(other, c) for other in classes)]
    return sorted(leaves, key=lambda c: (c.__name__ != "LecternApp", c.__name__ != "MainScreen", c.__name__ != "ReaderScreen", context_name(c)))


def palette_entry(app_class: type) -> Entry:
    key = getattr(app_class, "COMMAND_PALETTE_BINDING", "ctrl+p")
    return Entry(key_name(key), "command palette: every command by name", "Everywhere", "command_palette", "key")


def all_entries() -> list[Entry]:
    """Every key and menu command, for the keys screen."""
    out: list[Entry] = []
    classes = binding_classes()
    for cls in classes:
        # "esc closes" goes without saying in every dialog
        out += [e for e in binding_entries(cls) if not e.action.startswith(("dismiss", "app.pop_screen"))]
        if cls.__name__ == "LecternApp":
            out.append(palette_entry(cls))
    from lectern.app import LecternApp, MainScreen, ReaderScreen

    holders = (LecternApp, MainScreen, ReaderScreen)
    for context, menu in leader.CONTEXTS:
        out += menu_entries(leader.prune(menu, holders), context)
    for context, menu in leader.ALIAS_CONTEXTS:
        out += alias_entries(leader.prune(menu, holders), context, out)
    return out


# Old leader paths whose action has another name today.
SAME_AS = {"capture": "quick_note", "mail": "source('mail')"}


def alias_entries(menu: leader.Menu, context: str, known: list[Entry]) -> list[Entry]:
    """The old leader paths of actions found nowhere else, so that none is lost from sight."""
    have = {e.action for e in known}
    out = []
    for entry in menu_entries(menu, context):
        if entry.action in have or SAME_AS.get(entry.action) in have:
            continue
        have.add(entry.action)
        out.append(Entry(entry.keys, entry.description, context, entry.action, "menu", entry.group))
    return out


def leader_menu_for(screen) -> leader.Menu:
    from lectern.app import MainScreen, ReaderScreen

    return leader.menu_for(isinstance(screen, ReaderScreen), isinstance(screen, MainScreen), (screen.app, screen))


def leader_aliases_for(screen) -> leader.Menu:
    from lectern.app import MainScreen, ReaderScreen

    return leader.aliases_for(isinstance(screen, ReaderScreen), isinstance(screen, MainScreen), (screen.app, screen))


def available(app, screen) -> list[Entry]:
    """What can run on a screen: its keys, the app's, and its leader menu."""
    out = binding_entries(type(screen))
    out += [e for e in binding_entries(type(app)) if e.action != "leader"]
    out.append(palette_entry(type(app)))
    context = "Reader" if "Reader" in type(screen).__name__ else "Lists" if type(screen).__name__ == "MainScreen" else "Everywhere"
    out += menu_entries(leader_menu_for(screen), context)
    out += alias_entries(leader_aliases_for(screen), context, out)
    return out


def runnable_here(entry: Entry, app, screen) -> bool:
    return any(e.action == entry.action and e.kind == entry.kind for e in available(app, screen))
