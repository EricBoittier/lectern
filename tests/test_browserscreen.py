"""The app's browser actions, with the browsers faked."""

import pytest

from lectern import browsers, browserscreen, paths, websearch
from lectern.app import BookList, LecternApp, ReaderScreen
from lectern.picker import PickerScreen


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import starts

    monkeypatch.setattr(starts, "first_page", lambda *args, **kwargs: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text("Letter 1\n\nSee https://example.org/frank and (https://example.com/x).\n", encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(browsers, "send_to_browser", lambda url, browser=None: calls.append((url, browser)) or "Fake")
    return calls


def test_links_in():
    text = "a https://example.org/a. b (https://example.org/b) https://example.org/a again http://x"
    assert browserscreen.links_in(text) == ["https://example.org/a", "https://example.org/b"]


async def test_open_in_browser_sends_the_highlighted_text(app, sent):
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"frank")
        await pilot.pause(0.3)
        assert app.screen.query_one(BookList).current.id == 84
        app.action_open_in_browser()
        assert sent == [("https://www.gutenberg.org/ebooks/84", None)]


async def test_search_in_browser_sends_the_query(app, sent, monkeypatch):
    monkeypatch.setattr(websearch, "settings", websearch.Settings())
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"zzz")
        await pilot.pause(0.3)
        app.action_search_in_browser()
        assert sent == [("https://duckduckgo.com/?q=zzz", None)]


async def test_find_browser_picker_opens_a_link(app, monkeypatch):
    link = browsers.Link("https://example.org/tab", "A tab", 1.0, "tab", ("Safari tab",), kinds=frozenset({"tab"}))
    monkeypatch.setattr(browsers, "everything", lambda warn, tick: [link])
    opened = []
    monkeypatch.setattr(app, "open_book", lambda book, paragraph=None: opened.append(book))
    async with app.run_test(size=(100, 30)) as pilot:
        app.action_find_browser()
        await pilot.pause(0.5)
        assert isinstance(app.screen, PickerScreen)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert [book.url for book in opened] == ["https://example.org/tab"]


async def test_browser_links_of_the_text(app, sent):
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.press("slash", *"frank")
        await pilot.pause(0.3)
        await pilot.press("enter", "enter")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        app.action_browser_links()
        await pilot.pause(0.5)
        assert isinstance(app.screen, PickerScreen)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert sent == [("https://www.gutenberg.org/ebooks/84", None)]


async def test_choosing_an_engine_saves_it(app, monkeypatch):
    monkeypatch.setattr(websearch, "settings", websearch.Settings())
    async with app.run_test(size=(100, 30)) as pilot:
        app._choose_engine("startpage")
        await pilot.pause(0.1)
        assert app.catalog.get_meta(websearch.ENGINE_KEY, "") == "startpage"
        assert websearch.settings.engine == "startpage"
