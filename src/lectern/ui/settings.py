"""The one settings screen, opened with `,` from anywhere.

A list of sections on the left, the section's fields on the right:
Notes & vault, Library, Tabs, arXiv, Mail, Playground, Wiki language.
``↑`` ``↓`` choose a section, ``enter`` or ``tab`` goes into it, ``enter`` in a
field saves its section, ``esc`` closes.
"""

from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, ContentSwitcher, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from lectern import notebook, notes, sources, starts
from lectern.librarysettings import LibrarySettings
from lectern.ui import tabs as source_tabs

SECTIONS = {
    "notes": "Notes & vault",
    "library": "Library",
    "tabs": "Tabs",
    "arxiv": "arXiv start page",
    "mail": "Mail accounts",
    "playground": "Playground",
    "language": "Wiki language",
}
PLAYGROUND_KEY = "playground_folder"


class TabsEditor(OptionList):
    """The source tabs in order: space shows or hides one, K and J move it."""

    BINDINGS = [
        Binding("space,enter", "toggle", "Show/hide"),
        Binding("K,shift+up", "move(-1)", "Move up"),
        Binding("J,shift+down", "move(1)", "Move down"),
    ]

    def __init__(self, layout: list[tuple[str, bool]], **kwargs) -> None:
        super().__init__(**kwargs)
        self.tabs = layout

    def on_mount(self) -> None:
        self.draw(0)

    def draw(self, highlight: int | None = None) -> None:
        keep = self.highlighted if highlight is None else highlight
        self.clear_options()
        for source, shown in self.tabs:
            label = Text.assemble(("[x] " if shown else "[ ] ", "bold" if shown else "dim"), sources.NAMES[source])
            if source == source_tabs.NEEDS_ACCOUNT:
                label.append("  once a mail account exists", style="dim italic")
            self.add_option(Option(label, id=source))
        if keep is not None and self.tabs:
            self.highlighted = max(0, min(keep, len(self.tabs) - 1))

    def _save(self) -> None:
        source_tabs.save_layout(self.app.catalog.set_meta, self.tabs)  # type: ignore[attr-defined]

    def action_toggle(self) -> None:
        index = self.highlighted
        if index is None:
            return
        source, shown = self.tabs[index]
        if shown and sum(1 for _, on in self.tabs if on) == 1:
            self.app.notify("One tab at least stays shown")
            return
        self.tabs[index] = (source, not shown)
        self._save()
        self.draw()

    def action_move(self, step: int) -> None:
        index = self.highlighted
        if index is None or not 0 <= index + step < len(self.tabs):
            return
        self.tabs[index], self.tabs[index + step] = self.tabs[index + step], self.tabs[index]
        self._save()
        self.draw(index + step)


class SettingsScreen(ModalScreen[bool]):
    """Every setting of the app, in sections."""

    BINDINGS = [Binding("escape", "dismiss(True)", "Close")]

    DEFAULT_CSS = """
    SettingsScreen { align: center middle; }
    SettingsScreen > Vertical {
        width: 110; max-width: 98%; height: 30; max-height: 95%; border: round $primary; background: $surface; padding: 0 1;
        border-title-color: $accent; border-title-style: bold; border-subtitle-color: $text-muted;
    }
    SettingsScreen #sections { width: 22; height: 1fr; margin-right: 1; }
    SettingsScreen ContentSwitcher { width: 1fr; height: 1fr; }
    SettingsScreen ContentSwitcher > VerticalScroll { height: 1fr; padding: 0 1; }
    SettingsScreen #vaults { height: auto; max-height: 6; }
    SettingsScreen TabsEditor { height: auto; max-height: 16; }
    SettingsScreen .hint { color: $text-muted; }
    SettingsScreen .heading { text-style: bold; margin-bottom: 1; }
    """

    def __init__(self, section: str = "") -> None:
        super().__init__()
        self.section = section if section in SECTIONS else "notes"
        self.asked = section in SECTIONS  # opened for one thing: it starts in its fields, saving closes it

    def compose(self) -> ComposeResult:
        app = self.app
        get = app.catalog.get_meta  # type: ignore[attr-defined]
        self.vaults = notes.detect_vaults()
        vault = app.notes.vault  # type: ignore[attr-defined]
        with Vertical() as box:
            box.border_title = "Settings"
            box.border_subtitle = "↑↓ section · enter/tab into it · enter in a field saves · esc closes"
            with Horizontal():
                yield OptionList(*(Option(name, id=key) for key, name in SECTIONS.items()), id="sections")
                with ContentSwitcher(initial=self.section):
                    with VerticalScroll(id="notes"):
                        yield Label("Notes & vault", classes="heading")
                        yield Label("Obsidian vault for notes (empty: keep them in the data directory)")
                        yield Input(str(vault or ""), placeholder="~/path/to/vault", id="vault")
                        if self.vaults:
                            yield Label("Found on this computer (enter to fill in):", classes="hint")
                            yield OptionList(*(Option(Text(str(path))) for path in self.vaults), id="vaults")
                        yield Label("Folder inside the vault, for the notes of texts")
                        yield Input(app.notes.folder, id="folder")  # type: ignore[attr-defined]
                        yield Label("Folder of the notebook (topic notes, space n)")
                        yield Input(notebook.folder_name(app.notes), id="notebook-folder")  # type: ignore[attr-defined]
                    with VerticalScroll(id="library"):
                        yield Label("Library: what the Library tab indexes", classes="heading")
                        yield LibrarySettings(app.catalog)  # type: ignore[attr-defined]
                    with VerticalScroll(id="tabs"):
                        yield Label("Tabs of the lists", classes="heading")
                        yield TabsEditor(source_tabs.layout(get), id="tabs-editor")
                        yield Static(
                            "space or enter shows or hides a tab, K and J (or shift+↑ ↓) move it. "
                            "Hidden tabs leave the tab bar, t and T, the number keys and space g t.",
                            classes="hint",
                        )
                    with VerticalScroll(id="arxiv"):
                        yield Label("arXiv start page", classes="heading")
                        yield Label("Categories whose newest papers the arXiv tab shows before a search")
                        yield Input(" ".join(starts.ARXIV_CATEGORIES), placeholder=starts.DEFAULT_ARXIV, id="arxiv-categories")
                        yield Static("Separated by spaces, such as cs.LG stat.ML; empty for the default.", classes="hint")
                    with VerticalScroll(id="mail"):
                        yield Label("Mail accounts", classes="heading")
                        yield Static(
                            "Newsletters and messages over IMAP, read-only. The Mail tab appears once an account exists.",
                            classes="hint",
                        )
                        yield Button("Mail accounts…", id="mail-accounts")
                    with VerticalScroll(id="playground"):
                        yield Label("Playground", classes="heading")
                        yield Label("Folder of the playground's projects (empty: Playground in the vault)")
                        yield Input(get(PLAYGROUND_KEY, ""), placeholder="<vault>/Playground", id="playground-folder")
                    with VerticalScroll(id="language"):
                        yield Label("Wiki language", classes="heading")
                        yield Label("Language of Wikipedia, Wikisource and Wikibooks (en, fr, de, simple…)")
                        yield Input(app.wiki_language, id="wiki-language")  # type: ignore[attr-defined]

    def on_mount(self) -> None:
        sections = self.query_one("#sections", OptionList)
        sections.highlighted = list(SECTIONS).index(self.section)
        sections.focus()
        if self.asked:
            self.call_after_refresh(self.focus_section)

    @on(OptionList.OptionHighlighted, "#sections")
    def _on_section(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        if event.option.id:
            self.section = event.option.id
            self.query_one(ContentSwitcher).current = event.option.id

    @on(OptionList.OptionSelected, "#sections")
    def _into_section(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.focus_section()

    def focus_section(self) -> None:
        pane = self.query_one(f"#{self.section}")
        for widget in pane.query("Input, OptionList, Button, Checkbox"):
            if widget.focusable:
                widget.focus()
                return

    @on(OptionList.OptionSelected, "#vaults")
    def _on_vault(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.query_one("#vault", Input).value = str(self.vaults[event.option_index])
        self.query_one("#folder", Input).focus()

    @on(Button.Pressed, "#mail-accounts")
    def _mail_accounts(self, event: Button.Pressed) -> None:
        event.stop()
        self.app.action_mail_accounts()  # type: ignore[attr-defined]

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        field = event.input.id or ""
        if field in ("vault", "folder", "notebook-folder"):
            self.save_notes()
        elif field == "arxiv-categories":
            self.save_arxiv(event.value)
        elif field == "playground-folder":
            self.save_playground(event.value)
        elif field == "wiki-language":
            self.save_language(event.value)

    def save_notes(self) -> None:
        app = self.app
        vault = self.query_one("#vault", Input).value.strip()
        try:
            app.notes.configure(Path(vault) if vault else None, self.query_one("#folder", Input).value)  # type: ignore[attr-defined]
            folder = self.query_one("#notebook-folder", Input).value.strip()
            if vault and not (Path(vault).expanduser().resolve() / folder).resolve().is_relative_to(Path(vault).expanduser().resolve()):
                raise ValueError("the notebook folder must be inside the vault")
            app.catalog.set_meta("notebook_folder", folder or notebook.DEFAULT_FOLDER)  # type: ignore[attr-defined]
        except (ValueError, OSError) as exc:
            app.notify(str(exc), severity="error")
            return
        app.notify(f"Notes are kept in {vault or 'the data directory'}")
        if self.asked:
            self.dismiss(True)

    def save_arxiv(self, value: str) -> None:
        categories = starts.parse_categories(value)
        bad = starts.bad_categories(categories)
        if bad:
            self.app.notify(f"Not arXiv categories: {', '.join(bad)}", severity="error")
            return
        self.app.catalog.set_meta(starts.ARXIV_KEY, " ".join(categories))  # type: ignore[attr-defined]
        starts.set_arxiv_categories(" ".join(categories))
        found = getattr(self.app, "found", {})
        for key in [key for key in found if key and key[0] == "arxiv"]:
            del found[key]  # the start page is made again
        self.query_one("#arxiv-categories", Input).value = " ".join(categories)
        self.app.notify(f"arXiv's start page: {', '.join(categories)}")

    def save_playground(self, value: str) -> None:
        self.app.catalog.set_meta(PLAYGROUND_KEY, value.strip())  # type: ignore[attr-defined]
        self.app.notify(f"Playground projects go to {value.strip() or 'Playground in the vault'}")

    def save_language(self, value: str) -> None:
        code = value.strip().lower()
        if not sources.valid_language(code):
            self.app.notify(f"Not a language code: {value}", severity="error")
            return
        app = self.app
        if code != app.wiki_language:  # type: ignore[attr-defined]
            app.wiki_language = code  # type: ignore[attr-defined]
            main = app._main()  # type: ignore[attr-defined]
            if main is not None and main.source in sources.WIKIS:
                main.refresh_results()
        app.notify(f"Wikis in {code}")
