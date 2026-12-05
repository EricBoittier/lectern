import threading

import pytest

from lectern import feeds, net, paths, sources
from lectern.app import BookList, BookView, LecternApp, InfoScreen, MainScreen, ReaderScreen, ShelfScreen
from lectern.text import strip_boilerplate

BOOK = """*** START OF THE PROJECT GUTENBERG EBOOK FRANKENSTEIN ***

Letter 1

You will rejoice to hear that no disaster has accompanied the
commencement of an enterprise which you have regarded with such evil
forebodings.

""" + "\n\n".join(f"Paragraph number {i} of filler text so that the book scrolls." for i in range(200)) + """

The needle is in this haystack paragraph.

*** END OF THE PROJECT GUTENBERG EBOOK FRANKENSTEIN ***
"""


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import starts

    # start pages come from the network; the Gutenberg tab keeps its local list
    def first_page(source, topics, language="en", tick=None, subscriptions=None, warn=None, deadline=None):
        if source == sources.GUTENBERG:
            return starts.Start()
        return starts.Start(sources.search(source, "", language, tick, subscriptions, warn))

    monkeypatch.setattr(starts, "first_page", first_page)
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(BOOK, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def test_search_lists_results(app):
    async with app.run_test(size=(100, 30)) as pilot:
        assert isinstance(app.screen, MainScreen)
        await pilot.press("slash", *"frank")
        await pilot.pause(0.3)
        results = app.screen.query_one(BookList)
        assert [b.id for b in results.books] == [84]
        assert results.current is not None and results.current.id == 84


async def test_open_reader_search_and_shelf(app):
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"frank")
        await pilot.pause(0.3)
        await pilot.press("enter")  # focus results
        await pilot.press("enter")  # open reader
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        view = app.screen.query_one(BookView)
        assert view.paras[0] == "Letter 1"
        assert "Letter 1" in view.render_line(0).text

        # search inside the book
        await pilot.press("slash")
        await pilot.press(*"haystack")
        await pilot.press("enter")
        await pilot.pause()
        assert view.matches == [view.paras.index("The needle is in this haystack paragraph.")]
        assert "match 1/1" in app.screen.sub_title
        visible = [view.render_line(y).text for y in range(view.size.height)]
        assert any("haystack" in line for line in visible)

        # add to shelf and remember position
        await pilot.press("a")
        await pilot.pause()
        assert app.shelf.contains(84)
        await pilot.press("escape")  # clears the search first
        await pilot.pause()
        assert isinstance(app.screen, ReaderScreen) and not view.needle
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        assert app.shelf.get_position(84) == view.top_paragraph > 0

        await pilot.press("s")  # the shelf: the Library tab, kind:shelf
        await pilot.pause(0.3)
        assert isinstance(app.screen, MainScreen) and app.screen.source == sources.LIBRARY
        assert [b.id for b in app.screen.query_one(BookList).books] == [84]
        assert app.screen.sub_title.startswith("Shelf")
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        assert app.screen.query_one(BookView).top_paragraph == app.shelf.get_position(84)


async def test_online_source_search_read_and_shelve(app, monkeypatch):
    book = sources.make_book("wikipedia", "en:Turtle", "Turtle", subjects="Reptile")
    queries = []

    def search(source, query, language="en", *args):
        queries.append((source, query.raw, language))
        return [book]

    def fetch(book, dest, progress=None):
        progress(1, 2)
        dest.write_text("Turtle\n\nTurtles are reptiles.")

    monkeypatch.setattr(sources, "search", search)
    monkeypatch.setattr(sources, "fetch", fetch)
    async with app.run_test(size=(100, 30)) as pilot:
        app.action_source("wikipedia")
        await pilot.pause()
        app.screen.query_one("#query").focus()
        await pilot.press(*"turtle")
        await pilot.pause(0.3)
        assert app.screen.source == "reference" and queries == []  # waits for enter
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert sorted(queries) == [("docs", "turtle", "en"), ("wikipedia", "turtle", "en")]  # the Reference tab: both at once
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert app.screen.query_one(BookView).paras == ["Turtle", "Turtles are reptiles."]
        await pilot.press("a", "escape", "s")
        await pilot.pause(0.3)
        assert app.screen.query_one(BookList).books == [book]


async def test_failed_load_returns_to_the_list(app, monkeypatch):
    def fetch(book, dest, progress=None):
        raise net.ServiceUnavailable("all down")

    monkeypatch.setattr(sources, "fetch", fetch)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"quijote")
        await pilot.pause(0.3)
        await pilot.press("enter", "enter")
        await pilot.pause(0.5)
        assert isinstance(app.screen, MainScreen)


async def test_failed_load_after_leaving_keeps_the_screen(app, monkeypatch):
    release = threading.Event()

    def fetch(book, dest, progress=None):
        release.wait(5)
        raise net.ServiceUnavailable("all down")

    monkeypatch.setattr(sources, "fetch", fetch)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"quijote")
        await pilot.pause(0.3)
        await pilot.press("enter", "enter")
        await pilot.pause(0.2)
        await pilot.press("escape")
        release.set()
        await pilot.pause(0.5)
        assert isinstance(app.screen, MainScreen)


async def test_wiki_language(app):
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("down", "l")
        await pilot.pause()
        await pilot.press("end", "backspace", "backspace", *"fr", "enter")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        assert app.wiki_language == "fr"


async def test_open_location_and_reload(app, monkeypatch):
    def open_location(value, dest_for, progress=None):
        book = sources.make_book("web", value, "Page [draft]")
        dest_for(book.id).write_text("one")
        return book

    monkeypatch.setattr(sources, "open_location", open_location)
    monkeypatch.setattr(sources, "fetch", lambda book, dest, progress=None: dest.write_text("two"))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("ctrl+o")
        await pilot.pause()
        await pilot.press("ctrl+o")  # must not stack a second dialog
        await pilot.press(*"x.org", "enter")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        assert app.screen.query_one(BookView).paras == ["one"]
        await pilot.press("r")
        await pilot.pause(0.3)
        assert app.screen.query_one(BookView).paras == ["two"]
        await pilot.press("i")  # a title with brackets is not markup
        await pilot.pause()
        await pilot.press("escape", "a")
        await pilot.pause(0.2)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)


async def test_failed_reload_keeps_the_text(app, monkeypatch):
    def fetch(book, dest, progress=None):
        raise net.ServiceUnavailable("down [x]")

    monkeypatch.setattr(sources, "fetch", fetch)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"frank")
        await pilot.pause(0.3)
        await pilot.press("enter", "enter")
        await pilot.pause(0.4)
        await pilot.press("r")
        await pilot.pause(0.3)
        assert isinstance(app.screen, ReaderScreen)
        assert app.screen.query_one(BookView).paras[0] == "Letter 1"


async def test_subscribe_and_list_feed(app, monkeypatch):
    feed = feeds.Feed("https://b.example/rss", "Blog [x]")
    item = sources.make_book("web", "https://b.example/1", "Post", authors="Blog")
    monkeypatch.setattr(feeds, "subscribe", lambda url: feed)
    monkeypatch.setattr(sources, "search", lambda source, query, language, tick, subs, warn: [item] if subs == [feed] else [])
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("down", "T")
        await pilot.pause(0.2)
        while app.screen.source != "news":
            await pilot.press("t")
            await pilot.pause(0.1)
        await pilot.press("f", "a")
        await pilot.pause()
        await pilot.press(*"b.example", "enter")
        await pilot.pause(0.3)
        assert app.feeds.list() == [feed]
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert app.screen.query_one(BookList).books == [item]


async def test_list_keys_work(app):
    """a and i come from the base class of the list screens."""
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"frank")
        await pilot.pause(0.3)
        await pilot.press("enter", "a")
        await pilot.pause(0.2)
        assert app.shelf.contains(84)
        await pilot.press("i")
        await pilot.pause(0.1)
        assert isinstance(app.screen, InfoScreen)


async def test_notebook_keeps_its_editor_and_collects_quotes(app, monkeypatch):
    from lectern.app import NotebookScreen

    monkeypatch.setenv("EDITOR", "tail -f")  # stays running, like an editor
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("NVIM", raising=False)
    async with app.run_test(size=(100, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        reader = app.screen
        assert isinstance(reader, ReaderScreen)
        app.open_notebook("Theories of learning")
        await pilot.pause(0.3)
        notebook_screen = app.screen
        assert isinstance(notebook_screen, NotebookScreen) and notebook_screen.terminal.running
        await pilot.press("ctrl+w", "h")  # back to the text; the editor stays
        await pilot.pause()
        assert app.screen is reader and notebook_screen.terminal.running

        reader.action_quote_paragraph()
        await pilot.pause()
        content = app.notebook_path.read_text()
        assert "> Letter 1" in content and "[@" in content
        assert (app.notebook_path.parent / "references.bib").read_text().count("% lectern-id: 84") == 1

        app.action_notebook()
        await pilot.pause()
        assert app.screen is notebook_screen
        await pilot.press("alt+h")
        await pilot.pause()
        assert app.screen is reader


async def test_rabbit_hole_then_note_from_the_picker(app, monkeypatch):
    from lectern.app import NotebookScreen

    monkeypatch.setenv("EDITOR", "tail -f")
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("NVIM", raising=False)
    async with app.run_test(size=(100, 30)) as pilot:
        app.action_notebook_pick()
        await pilot.pause(0.3)
        await pilot.press(*"Learning theories")
        await pilot.pause(0.4)
        await pilot.press("enter")  # + new rabbit hole
        await pilot.pause(0.4)
        await pilot.press(*"Constructivism")
        await pilot.pause(0.4)
        await pilot.press("enter")  # + new note
        await pilot.pause(0.4)
        assert isinstance(app.screen, NotebookScreen)
        assert app.notebook_path.parent.name == "Learning theories"
        assert app.notebook_path.name == "Constructivism.md"
        assert "|Constructivism]]" in (app.notebook_path.parent / "Learning theories.md").read_text()
        assert "Learning theories › Constructivism" in app.screen.title


async def test_random_texts_of_the_gutenberg_tab(app):
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("down")  # into the list
        await pilot.press("ctrl+r")  # R is the reading aids in the reader
        await pilot.pause(0.2)
        books = app.screen.query_one(BookList).books
        assert sorted(book.id for book in books) == [84, 1342, 2000]
        assert "at random" in app.screen.sub_title


async def test_calendar_shows_the_day_and_opens_what_was_read(app):
    from lectern.app import CalendarScreen

    app.history.opened(app.catalog.get(84))
    async with app.run_test(size=(110, 32)) as pilot:
        app.action_calendar()
        await pilot.pause(0.2)
        assert isinstance(app.screen, CalendarScreen)
        assert app.screen.query_one("#day-list").option_count == 1
        await pilot.press("l", "h", "right_square_bracket", "left_square_bracket", "t")
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen) and app.screen.book.id == 84


async def test_quote_into_chat_without_a_chat_leaves_no_highlight(app):
    async with app.run_test(size=(100, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        reader = app.screen
        assert isinstance(reader, ReaderScreen)
        await pilot.press("v", "a")
        await pilot.pause()
        assert app.annotations.list(84) == []
        assert any("No chat is open" in str(n.message) for n in app._notifications)


async def test_space_o_w_goes_to_web_search(app):
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        app.action_web_search()
        await pilot.pause(0.2)
        assert app.screen.source == "web"  # the Web category: web search and the browser
        assert app.screen.query_one("#query").has_focus
