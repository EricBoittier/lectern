"""Finding anything by name: the command palette and the keys screen."""

from __future__ import annotations

from functools import partial

from rich.text import Text
from textual.command import DiscoveryHit, Hit, Hits, Provider

from lectern.picker import Item, PickerScreen, fuzzy
from lectern.ui import keys

KIND_STYLE = {"menu": "cyan", "key": "bold"}


RECENT = 20


def recent(app) -> list[tuple[str, str]]:
    """The commands run lately from the palette or keys screen, newest first."""
    if not hasattr(app, "_recent_commands"):
        app._recent_commands = []
    return app._recent_commands


def remember(app, entry: keys.Entry) -> None:
    done = recent(app)
    key = (entry.kind, entry.action)
    if key in done:
        done.remove(key)
    done.insert(0, key)
    del done[RECENT:]


def run(entry: keys.Entry, app, screen) -> None:
    """Do what an entry does, as if its keys had been pressed on ``screen``."""
    remember(app, entry)
    if entry.kind == "menu":
        app._run_by_name(entry.action)
    elif entry.context == "Everywhere":
        app.call_later(app.run_action, entry.action)
    else:
        app.call_later(screen.run_action, entry.action)


class LecternCommands(Provider):
    """Every key and menu command of the screen the palette was opened on."""

    def _entries(self) -> list[tuple[keys.Entry, str, str]]:
        """Each command once: the entry, all its keys, and the words to match."""
        found: dict[tuple[str, str], tuple[keys.Entry, list[str], list[str]]] = {}
        for entry in keys.available(self.app, self.screen):
            if entry.action == "command_palette":
                continue
            first, all_keys, words = found.setdefault((entry.kind, entry.action), (entry, [], []))
            all_keys.append(entry.keys)
            words.append(self._display(entry))
        out = [(entry, " / ".join(all_keys), " ".join(words)) for entry, all_keys, words in found.values()]
        lately = recent(self.app)
        rank = {key: index for index, key in enumerate(lately)}
        out.sort(key=lambda item: rank.get((item[0].kind, item[0].action), len(lately)))  # recently used first
        return out

    @staticmethod
    def _display(entry: keys.Entry) -> str:
        return f"{entry.group} › {entry.description}" if entry.group else entry.description

    def _run(self, entry: keys.Entry) -> None:
        run(entry, self.app, self.screen)

    async def discover(self) -> Hits:
        for entry, all_keys, _ in self._entries():
            yield DiscoveryHit(self._display(entry), partial(self._run, entry), help=all_keys)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for entry, all_keys, words in self._entries():
            name = self._display(entry)
            score = max(matcher.match(name), matcher.match(words) * 0.9, matcher.match(f"{name} {all_keys}") * 0.8)
            if score > 0:
                if (entry.kind, entry.action) in recent(self.app):
                    score *= 1.2
                yield Hit(score, matcher.highlight(name), partial(self._run, entry), help=all_keys)


def entry_label(entry: keys.Entry) -> Text:
    return Text.assemble(
        (f"{entry.keys:<16}", KIND_STYLE.get(entry.kind, "bold")),
        (f"{entry.group} › " if entry.group else "", "cyan"),
        entry.description,
        (f"  {entry.context}", "dim"),
    )


def entry_preview(entry: keys.Entry, here: bool) -> Text:
    out = Text.assemble((entry.description, "bold"), "\n\n")
    out.append("Keys     ", style="dim")
    out.append(entry.keys + "\n", style="bold")
    if entry.group:
        out.append("Menu     ", style="dim")
        out.append(f"space › {entry.group}\n")
    out.append("Where    ", style="dim")
    out.append(entry.context + "\n")
    out.append("Action   ", style="dim")
    out.append(entry.action + "\n\n")
    out.append("Mouse: click lists, tabs and menu entries; shift-drag (option-drag in iTerm) selects text natively.\n\n", style="dim")
    out.append("enter runs it here" if here else f"Works in: {entry.context}", style="italic green" if here else "italic dim")
    return out


def show_keys(app, initial: str = "", branch: str = "") -> None:
    """A picker of every key and command; enter runs one if it works here.

    ``branch`` ("space f ") keeps only the commands of one leader menu.
    """
    screen = app.screen
    here = {(e.kind, e.action) for e in keys.available(app, screen)}
    entries = [e for e in keys.all_entries() if e.keys.startswith(branch)]
    # the screen's own keys first, then the rest
    entries.sort(key=lambda e: (e.kind, e.action) not in here)
    items = [Item(entry_label(e), e.search_text, e) for e in entries]

    def chosen(entry: keys.Entry) -> None:
        if (entry.kind, entry.action) in here:
            run(entry, app, screen)
        else:
            app.notify(f"“{entry.description}” works in: {entry.context}")

    app.push_screen(
        PickerScreen(
            f"Keys and commands{' · ' + branch.strip() if branch else ''} · {len(entries)}", fuzzy(items), lambda e: entry_preview(e, (e.kind, e.action) in here),
            initial=initial, hint="a key, a command, or where: 'reader notes",
        ),
        lambda value: chosen(value) if value is not None else None,
    )
