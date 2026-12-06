"""Fewer, clearer entry points: tabs, the shelf in the Library, one settings screen, quotes."""

import pytest
from textual.widgets import Input, Tab

from lectern import leader, mail, paths, sources, starts
from lectern.app import ActivityBar, BookList, LecternApp, MainScreen, ReaderScreen
from lectern.picker import PickerScreen
from lectern.ui import tabs
from lectern.ui.settings import SettingsScreen, TabsEditor

from test_app import BOOK


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(BOOK, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


def shown(app) -> list[str]:
    return [tab.id for tab in app.screen.query_one("#sources").query(Tab)]


# -- tabs ---------------------------------------------------------------------


def test_default_tabs_and_the_hidden_ones(monkeypatch):
    monkeypatch.setattr(tabs, "DEFAULT_ORDER", ("library", "papers", "code", "news", "reference", "images", "web", "mail"))
    monkeypatch.setattr(tabs, "DEFAULT_HIDDEN", ("gutenberg", "wikisource", "wikibooks", "archive"))
    meta: dict[str, str] = {}

    def get(key, default=""):
        return meta.get(key, default)

    assert tabs.visible(get, has_mail=False)[:7] == ["library", "papers", "code", "news", "reference", "images", "web"]
    assert tabs.label("reference") == "📖 Reference" and tabs.name("wikipedia") == "Wiki"
    assert "mail" in tabs.visible(get, has_mail=True)
    hidden = [tab for tab, on in tabs.layout(get) if not on]
    assert set(hidden) == {"gutenberg", "wikisource", "wikibooks", "archive"}
    assert {source for tab, _ in tabs.layout(get) for source in tabs.members(tab)} == set(sources.SEARCHABLE)
    assert tabs.start_tab(get, tabs.visible(get, False)) == "library"  # Gutenberg is not first
    tabs.save_layout(meta.__setitem__, [("archive", True), ("library", False)])
    assert tabs.visible(get, False)[:2] == ["archive", "papers"] and "library" not in tabs.visible(get, False)
    meta[tabs.LAST_KEY] = "hn"  # a source: its category
    assert tabs.start_tab(get, tabs.visible(get, False)) == "news"
    assert tabs.SHORT["mail"] == "Mail" and tabs.SHORT["library"] == "Library"


async def test_hidden_tabs_leave_the_bar_the_keys_and_the_menu(app):
    async with app.run_test(size=(140, 32)) as pilot:
        await pilot.pause(0.2)
        assert "archive" not in shown(app) and "mail" not in shown(app)  # no mail account yet
        menu = leader.menu_for(False, True, (app, app.screen))
        assert "source('archive')" not in {t for _, t in menu["g"][1]["t"][1].values()}
        app.action_source("archive")
        await pilot.pause()
        assert app.screen.source == "gutenberg"
        await pilot.press("down", "T")  # cycles over the tabs shown only
        await pilot.pause(0.1)
        assert app.screen.source == shown(app)[-1]


async def test_tabs_setting_shows_hides_and_orders(app):
    async with app.run_test(size=(140, 34)) as pilot:
        await pilot.press("down", "comma")
        await pilot.pause(0.2)
        settings = app.screen
        assert isinstance(settings, SettingsScreen)
        settings.query_one("#sections").highlighted = list(settings.query_one("#sections")._options).index(
            next(o for o in settings.query_one("#sections")._options if o.id == "tabs")
        )
        await pilot.pause()
        editor = settings.query_one(TabsEditor)
        editor.focus()
        archive = [source for source, _ in editor.tabs].index("archive")
        editor.highlighted = archive
        await pilot.press("space")  # show it
        await pilot.press("K")  # and move it up one
        await pilot.pause()
        assert ("archive", True) in editor.tabs and [s for s, _ in editor.tabs].index("archive") == archive - 1
        await pilot.press("escape")
        await pilot.pause(0.4)
        assert "archive" in shown(app) and shown(app) == app.visible_tabs()


async def test_last_tab_is_where_the_next_start_begins(app):
    async with app.run_test(size=(140, 32)) as pilot:
        await pilot.press("down", "3")
        await pilot.pause(0.3)
        third = app.screen.source
        assert third == shown(app)[2]
    again = LecternApp(db_path=app.db_path)
    async with again.run_test(size=(140, 32)) as pilot:
        await pilot.pause(0.2)
        assert again.screen.source == third and again.screen.query_one("#sources").active == third


async def test_mail_tab_once_there_is_an_account(app):
    async with app.run_test(size=(140, 32)) as pilot:
        await pilot.pause(0.2)
        assert "mail" not in shown(app)
        app.mail_accounts.add(mail.Account("imap.example.org", "me"))
        app.screen.sync_tabs()
        await pilot.pause(0.4)
        assert "mail" in shown(app)


# -- the shelf, in the Library ------------------------------------------------


async def test_shelf_is_the_library_filtered(app):
    remote = sources.make_book("arxiv", "2401.1", "A remote paper", authors="Doe")
    app.catalog.save_remote(remote)
    app.shelf.add(84)
    app.shelf.add(remote.id)
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.press("down", "s")
        await pilot.pause(0.3)
        main = app.screen
        assert isinstance(main, MainScreen) and main.source == sources.LIBRARY
        assert main.query_one("#query", Input).value.startswith("kind:shelf")
        assert {b.id for b in main.query_one(BookList).books} == {84, remote.id}  # Gutenberg and remote alike
        main.query_one("#query", Input).value = "kind:shelf frankenstein"
        await pilot.pause(0.4)
        assert [b.id for b in main.query_one(BookList).books] == [84]
        main.query_one(BookList).focus()
        await pilot.press("d")
        await pilot.pause(0.2)
        assert not app.shelf.contains(84) and main.query_one(BookList).books == []


# -- one settings screen ------------------------------------------------------


async def test_comma_always_opens_the_one_settings_screen(app):
    async with app.run_test(size=(140, 34)) as pilot:
        await pilot.press("down", "comma")
        await pilot.pause(0.2)
        settings = app.screen
        assert isinstance(settings, SettingsScreen)
        names = [o.id for o in settings.query_one("#sections")._options]
        assert names == ["notes", "library", "tabs", "symbols", "arxiv", "mail", "playground", "language", "news", "images", "media", "trends"]
        field = settings.query_one("#arxiv-categories", Input)
        field.value = "cs.LG q-bio.NC"
        field.focus()
        await pilot.press("enter")
        await pilot.pause()
        assert app.catalog.get_meta(starts.ARXIV_KEY, "") == "cs.LG q-bio.NC" and starts.ARXIV_CATEGORIES == ("cs.LG", "q-bio.NC")
        language = settings.query_one("#wiki-language", Input)
        language.value = "fr"
        language.focus()
        await pilot.press("enter")
        await pilot.pause()
        assert app.wiki_language == "fr"
        await pilot.press("escape")
        await pilot.pause()
        app.action_source(sources.LIBRARY)
        await pilot.pause(0.2)
        app.screen.query_one(BookList).focus()
        await pilot.press("comma")
        await pilot.pause(0.2)
        assert isinstance(app.screen, SettingsScreen) and app.screen.section == "library"  # the same screen, at its section
    starts.set_arxiv_categories("")


async def test_mail_and_playground_screens_look_like_the_others(app):
    from textual.widgets import Header

    from lectern.mailscreen import MailScreen

    async with app.run_test(size=(120, 32)) as pilot:
        app.action_mail_accounts()
        await pilot.pause(0.2)
        assert isinstance(app.screen, MailScreen)
        assert app.screen.query_one(Header)._show_clock and app.screen.query(ActivityBar)
    from lectern.playgroundscreen import PlaygroundScreen

    assert "ActivityBar" in PlaygroundScreen.compose.__code__.co_names


# -- quotes -------------------------------------------------------------------


async def test_a_quote_waits_for_its_note(app, monkeypatch):
    monkeypatch.setattr(app, "edit_outside", lambda path: True)  # no editor in tests
    async with app.run_test(size=(120, 32)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        reader = app.screen
        assert isinstance(reader, ReaderScreen) and app.notebook_path is None
        reader.action_quote_paragraph()
        await pilot.pause(0.3)
        assert isinstance(app.screen, PickerScreen)  # where should it go?
        await pilot.press(*"RSI")
        await pilot.pause(0.4)
        await pilot.press("enter")  # + new rabbit hole
        await pilot.pause(0.4)
        await pilot.press(*"Gödel machines")
        await pilot.pause(0.4)
        await pilot.press("enter")  # + new note: the quote goes there
        await pilot.pause(0.4)
        assert app.screen is reader
        assert app.notebook_path.name == "Gödel machines.md"
        assert "> Letter 1" in app.notebook_path.read_text()
        reader._update_status()
        assert "→ RSI › Gödel machines" in reader.sub_title


async def test_a_cancelled_choice_drops_the_quote(app, monkeypatch):
    monkeypatch.setattr(app, "edit_outside", lambda path: True)
    async with app.run_test(size=(120, 32)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        app.screen.action_quote_paragraph()
        await pilot.pause(0.3)
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert app._pending_quote is None


def test_leader_labels_are_honest():
    """The leader cannot be opened while selecting, so its quote takes the paragraph."""
    assert leader.COMMON["n"][1]["q"][0] == "quote paragraph into the note"
    assert leader.READER["x"][1]["p"][0] == "email this paragraph"


# -- Gutenberg inside the Wiki tab -----------------------------------------------


async def test_wiki_tab_reads_gutenberg_and_wikipedia(app, monkeypatch):
    from lectern import randoms

    turtle = sources.make_book("wikipedia", "en:Frankenstein", "Frankenstein (novel)")
    asked = []

    def search(source, query, *args):
        asked.append((source, query.raw if hasattr(query, "raw") else query, getattr(query, "kind", "")))
        return [turtle]

    monkeypatch.setattr(sources, "search", search)
    monkeypatch.setattr(randoms, "random_books", lambda source, count=10, *a, **k: [turtle])
    async with app.run_test(size=(120, 32)) as pilot:
        app.action_source("wikipedia")
        await pilot.pause(0.2)
        assert app.screen.query_one("#sources").query_one("#reference").label_text.endswith("Reference")  # Wiki + Docs
        box = app.screen.query_one("#query", Input)
        box.focus()
        await pilot.press(*"frank")
        await pilot.pause(0.4)
        results = app.screen.query_one(BookList)
        assert [b.id for b in results.books] == [84] and asked == []  # Gutenberg at once, Wikipedia waits
        assert app.screen.sub_title.startswith("Gutenberg")
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert [b.id for b in results.books] == [84, turtle.id] and {a[0] for a in asked} == {"wikipedia", "docs"}
        assert "📗 1 Gutenberg" in app.screen.sub_title
        asked.clear()
        box.value = "kind:wiki frank"
        box.focus()
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert [b.id for b in results.books] == [turtle.id] and asked == [("wikipedia", "frank", "")]  # the kind is the tab's
        box.value = "kind:gutenberg frank"
        box.focus()
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert [b.id for b in results.books] == [84]
        box.value = ""  # kind:gutenberg would keep random texts to Gutenberg too
        await pilot.pause(0.3)
        results.focus()
        await pilot.press("ctrl+r")
        await pilot.pause(0.4)
        sources_seen = {b.source for b in results.books}
        assert sources_seen == {"gutenberg", "wikipedia"}


def test_wiki_start_page_mixes_gutenberg(monkeypatch):
    featured = [(sources.make_book("wikipedia", f"en:F{i}", f"F{i}"), "featured") for i in range(3)]
    downloaded = [sources.make_book("gutenberg", str(i), f"G{i}") for i in range(3)]
    monkeypatch.setattr(starts, "wiki_featured", lambda *a, **k: featured)
    monkeypatch.setattr(starts, "gutenberg_search", lambda *a, **k: downloaded)
    popular = starts._popular("wikipedia", "en", lambda: None, None, lambda m: None)
    assert [book.title for book, _ in popular][:4] == ["F0", "G0", "F1", "G1"]
    assert popular[1][1] == "Gutenberg: most downloaded"

    def fails(*a, **k):
        raise OSError("down")

    warned = []
    monkeypatch.setattr(starts, "gutenberg_search", fails)
    assert len(starts._popular("wikipedia", "en", lambda: None, None, warned.append)) == 3 and warned


async def test_zen_mode_hides_all_but_the_text(app):
    from textual.widgets import Footer, Header

    async with app.run_test(size=(120, 32)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        reader = app.screen
        await pilot.press("Z")
        await pilot.pause()
        assert app.has_class("zen")
        assert not reader.query_one(Header).display and not reader.query_one(Footer).display and not reader.query_one(ActivityBar).display
        assert reader.query_one("#view").display
        await pilot.press("space", "a", "z")  # the menu's way back
        await pilot.pause(0.2)
        assert not app.has_class("zen") and reader.query_one(Header).display
        await pilot.press("Z")
        await pilot.pause()
    again = LecternApp(db_path=app.db_path)
    async with again.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        assert again.has_class("zen")  # remembered
