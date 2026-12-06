"""The one settings screen, opened with `,` from anywhere.

A list of sections on the left, the section's fields on the right:
Notes & vault, Library, Tabs, Symbols, arXiv, Mail, Playground, Wiki language, News sources, Images,
Music & video, Trends.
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
from textual.widgets import Button, Checkbox, ContentSwitcher, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from lectern import mediasources, notebook, notes, sources, starts
from lectern.librarysettings import LibrarySettings
from lectern.mediascreen import MediaSettings
from lectern.ui import symbols
from lectern.ui import tabs as source_tabs

SECTIONS = {
    "notes": "Notes & vault",
    "library": "Library",
    "tabs": "Tabs",
    "symbols": "Symbols",
    "arxiv": "arXiv start page",
    "mail": "Mail accounts",
    "playground": "Playground",
    "language": "Wiki language",
    "news": "News sources",
    "images": "Images",
    "media": "Music & video",
    "trends": "Trends",
}
PLAYGROUND_KEY = "playground_folder"


class TabsEditor(OptionList):
    """The tabs in order: space shows or hides one, K and J move it, s splits a category or joins it again."""

    BINDINGS = [
        Binding("space,enter", "toggle", "Show/hide"),
        Binding("K,shift+up", "move(-1)", "Move up"),
        Binding("J,shift+down", "move(1)", "Move down"),
        Binding("s", "split", "Split/join"),
    ]

    def __init__(self, layout: list[tuple[str, bool]], **kwargs) -> None:
        super().__init__(**kwargs)
        self.tabs = layout

    def on_mount(self) -> None:
        self.draw(0)

    def draw(self, highlight: int | None = None) -> None:
        keep = self.highlighted if highlight is None else highlight
        self.clear_options()
        for tab, shown in self.tabs:
            label = Text.assemble(("[x] " if shown else "[ ] ", "bold" if shown else "dim"), source_tabs.label(tab))
            if tab in source_tabs.CATEGORIES:
                inside = " + ".join(sources.NAMES[source] for source in source_tabs.members(tab))
                label.append(f"  {inside}", style="dim")
            elif source_tabs.category_of(tab):
                label.append(f"  of {source_tabs.name(source_tabs.category_of(tab) or '')} (s joins)", style="dim italic")
            if tab == source_tabs.NEEDS_ACCOUNT:
                label.append("  once a mail account exists", style="dim italic")
            if tab == mediasources.CATEGORY and not mediasources.has_youtube():
                label.append("  (+ YouTube, with yt-dlp on the PATH)", style="dim italic")
            self.add_option(Option(label, id=tab))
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

    def action_split(self) -> None:
        """A category becomes its sources' own tabs, or a split source's category one tab again."""
        index = self.highlighted
        if index is None:
            return
        tab = self.tabs[index][0]
        category = tab if tab in source_tabs.CATEGORIES else source_tabs.category_of(tab)
        if category is None:
            self.app.notify(f"{source_tabs.name(tab)} is one source; nothing to split")
            return
        app = self.app
        source_tabs.set_split(app.catalog.get_meta, app.catalog.set_meta, category, tab == category)  # type: ignore[attr-defined]
        self.tabs = source_tabs.layout(app.catalog.get_meta)  # type: ignore[attr-defined]
        first = next(i for i, (t, _) in enumerate(self.tabs) if t == category or source_tabs.category_of(t) == category)
        self.draw(first)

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
                            "space or enter shows or hides a tab, K and J (or shift+↑ ↓) move it, "
                            "s splits a category into its sources (or joins them again). "
                            "A category searches its sources at once; in:hn in the search box keeps one. "
                            "Hidden tabs leave the tab bar, t and T, the number keys and space g t.",
                            classes="hint",
                        )
                    with VerticalScroll(id="symbols"):
                        yield Label("Symbols", classes="heading")
                        yield Label("Emoji in the tabs, rows, status line and menu, or plain words (for fonts without emoji)")
                        yield OptionList(
                            Option("emoji   📚 Library  📄 Papers  💻 Code  🐙 GitHub", id="emoji"),
                            Option("plain   Library  Papers  Code  GH GitHub", id="plain"),
                            id="symbols-choice",
                        )
                        yield Static("enter chooses; space a s switches from anywhere.", classes="hint")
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
                    with VerticalScroll(id="news"):
                        yield from self._news_fields()
                    with VerticalScroll(id="images"):
                        yield from self._image_fields()
                    with VerticalScroll(id="media"):
                        yield Label("Music & video", classes="heading")
                        yield MediaSettings()
                    with VerticalScroll(id="trends"):
                        from lectern import trendscreen

                        yield from trendscreen.settings_fields(get)

    def _news_fields(self) -> ComposeResult:
        from lectern import frontpages, social

        current = social.settings
        yield Label("News sources", classes="heading")
        yield Label("Subreddits of Reddit's front page (empty: r/popular)")
        yield Input(" ".join(current.subreddits), placeholder="python science", id="news-subreddits")
        yield Label("Mastodon instance (trends and hashtags)")
        yield Input(current.mastodon, placeholder=social.DEFAULT_MASTODON, id="news-mastodon")
        yield Label("Lemmy instance")
        yield Input(current.lemmy, placeholder=social.DEFAULT_LEMMY, id="news-lemmy")
        yield Label("Front pages (empty: the default ones)")
        yield Input(" ".join(current.frontpages or ()), placeholder=" ".join(frontpages.DEFAULT), id="news-frontpages")
        yield Static("Known: " + " ".join(frontpages.PRESETS), classes="hint")
        yield Checkbox("List posts marked NSFW or sensitive", current.nsfw, id="news-nsfw")
        yield Label("Reddit app keys, client_id:client_secret (optional: Reddit's API, when anonymous reading is refused)")
        yield Input(password=True, placeholder="kept in the keychain", id="news-reddit-keys")
        yield Label("X API bearer token (optional: X is read only through its API)")
        yield Input(password=True, placeholder="kept in the keychain", id="news-x-token")
        yield Static("enter in a field saves. r/name in the search box keeps one subreddit.", classes="hint")

    def _image_fields(self) -> ComposeResult:
        from lectern import images

        current = images.settings
        yield Label("Images: the sources of the 🖼 Images tab", classes="heading")
        for source, name in images.NAMES.items():
            label = f"{symbols.badge(source)} {name}"
            if source in images.KEYS:
                label += "  (key ✓)" if source in current.keyed else "  (needs a key, below)"
            elif source in images.FAN_ART:
                label += "  (fan art: © the artists)"
            yield Checkbox(label, source not in current.off, id=f"img-src-{source}")
        yield Label("4chan boards (worksafe boards only; others are never asked for)")
        yield Input(" ".join(current.boards), placeholder=" ".join(images.DEFAULT_BOARDS), id="img-boards")
        for source, (account, env, where) in {**images.KEYS, **images.OPTIONAL_KEYS}.items():
            if not account:
                continue
            yield Label(f"{images.NAMES[source]}: {where}" + (f" (or ${env})" if env else ""))
            yield Input(password=True, placeholder="kept in the keychain", id=f"img-key-{source}")
        yield Static("Brave images use web search's Brave key. enter in a field saves; space switches a source.", classes="hint")

    def save_images(self, field: str = "") -> None:
        from lectern import images

        app = self.app
        if field.startswith("img-key-"):
            source = field.removeprefix("img-key-")
            box = self.query_one(f"#{field}", Input)
            if not box.value.strip():
                return
            try:
                where = images.set_key(source, box.value)
            except ValueError as exc:
                app.notify(str(exc), severity="error")
                return
            box.value = ""
            app.notify(f"{images.NAMES[source]}'s key is kept in {where}")
            return
        off = {source for source in images.NAMES if not self.query_one(f"#img-src-{source}", Checkbox).value}
        boards = images.parse_boards(self.query_one("#img-boards", Input).value)
        images.save_settings(app.catalog.set_meta, off, boards)  # type: ignore[attr-defined]
        images.configure(app.catalog.get_meta)  # type: ignore[attr-defined]
        found = getattr(app, "found", {})
        for key in [key for key in found if key and any(images.handles(s) for s in (key[0] if isinstance(key[0], tuple) else (key[0],)))]:
            del found[key]
        app.notify("Image sources saved")

    @on(Checkbox.Changed)
    def _on_image_source(self, event: Checkbox.Changed) -> None:
        if (event.checkbox.id or "").startswith("img-src-"):
            event.stop()
            self.save_images()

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

    @on(OptionList.OptionSelected, "#symbols-choice")
    def _on_symbols(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id:
            self.app.set_symbols(event.option.id)  # type: ignore[attr-defined]
            self.app.notify(f"Symbols: {event.option.id}")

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
        elif field.startswith("news-"):
            self.save_news(field)
        elif field.startswith("img-"):
            self.save_images(field)
        elif field.startswith("trends-"):
            self.save_trends()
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
        for key in [key for key in found if key and (key[0] == "arxiv" or isinstance(key[0], tuple) and "arxiv" in key[0])]:
            del found[key]  # the start page is made again
        self.query_one("#arxiv-categories", Input).value = " ".join(categories)
        self.app.notify(f"arXiv's start page: {', '.join(categories)}")

    def save_news(self, field: str = "") -> None:
        from lectern import frontpages, newsdesk, reddit, social, xapi

        app = self.app
        value = lambda name: self.query_one(f"#news-{name}", Input).value.strip()  # noqa: E731
        if field == "news-x-token" and value("x-token"):
            where = xapi.set_token(value("x-token"))
            self.query_one("#news-x-token", Input).value = ""
            newsdesk.register_x()
            app.notify(f"X's token is kept in {where}; X joins News when the app starts again")
            return
        if field == "news-reddit-keys" and value("reddit-keys"):
            if ":" not in value("reddit-keys"):
                app.notify("Reddit's keys are client_id:client_secret", severity="error")
                return
            where = social.set_secret(reddit.SERVICE, "app", value("reddit-keys"), "Lectern: Reddit app keys")
            self.query_one("#news-reddit-keys", Input).value = ""
            app.notify(f"Reddit's keys are kept in {where}")
            return
        pages = value("frontpages").replace(",", " ").split()
        bad = frontpages.unknown(pages)
        if bad:
            app.notify(f"Not front pages: {', '.join(bad)}", severity="error")
            return
        for name in ("mastodon", "lemmy"):
            if value(name) and not social.normalise_host(value(name)):
                app.notify(f"Not an instance: {value(name)}", severity="error")
                return
        set_meta = app.catalog.set_meta  # type: ignore[attr-defined]
        set_meta(social.SUBREDDITS_KEY, " ".join(social.parse_subreddits(value("subreddits"))))
        set_meta(social.MASTODON_KEY, social.normalise_host(value("mastodon")))
        set_meta(social.LEMMY_KEY, social.normalise_host(value("lemmy")))
        set_meta(social.FRONTPAGES_KEY, " ".join(pages))
        set_meta(social.NSFW_KEY, "on" if self.query_one("#news-nsfw", Checkbox).value else "")
        newsdesk.configure(app.catalog.get_meta)  # type: ignore[attr-defined]
        found = getattr(app, "found", {})
        for key in [key for key in found if key and any(source in newsdesk.SOURCES for source in (key[0] if isinstance(key[0], tuple) else (key[0],)))]:
            del found[key]  # listed again with the new settings
        app.notify("News sources saved")

    def save_trends(self) -> None:
        from lectern import trendscreen

        trendscreen.save_settings(self)

    @on(Checkbox.Changed, ".trends-source")
    def _on_trends_source(self, event: Checkbox.Changed) -> None:
        event.stop()
        self.save_trends()

    @on(Checkbox.Changed, "#news-nsfw")
    def _on_nsfw(self, event: Checkbox.Changed) -> None:
        event.stop()
        self.save_news()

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
            if main is not None and any(source in sources.WIKIS for source in main.members):
                main.refresh_results()
        app.notify(f"Wikis in {code}")
