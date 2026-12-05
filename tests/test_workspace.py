"""Tabs of open items: open, switch, close, pin, groups, sessions."""

import json

import pytest

from lectern import paths, workspace
from lectern.app import BookView, LecternApp, MainScreen, ReaderScreen
from lectern.ui.doctabs import DocTabs
from lectern.workspace import Tab, Workspace

BOOK = "*** START OF THE PROJECT GUTENBERG EBOOK X ***\n\nLetter 1\n\n" + "\n\n".join(
    f"Paragraph number {i} of filler text so that the book scrolls." for i in range(200)
) + "\n\n*** END OF THE PROJECT GUTENBERG EBOOK X ***\n"


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import sources, starts

    def first_page(source, topics, language="en", tick=None, subscriptions=None, warn=None, deadline=None):
        return starts.Start()

    monkeypatch.setattr(starts, "first_page", first_page)
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    for book_id in (84, 1342):
        paths.book_path(book_id).write_text(BOOK, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


# -- the model ------------------------------------------------------------------------


def test_sections_pin_first_then_groups_in_order():
    a, b, c, d = Tab("text", "1", "A", "Holes"), Tab("text", "2", "B"), Tab("note", "/n", "N", "Holes"), Tab("text", "3", "C", pinned=True)
    assert [t.title for t in workspace.ordered([a, b, c, d])] == ["C", "A", "N", "B"]
    assert [name for name, _ in workspace.sections([a, b, c, d])] == [None, "Holes", ""]


def test_move_within_a_group_then_the_group():
    a, b, c = Tab("text", "1", "A", "G"), Tab("text", "2", "B", "G"), Tab("text", "3", "C", "H")
    tabs = workspace.move([a, b, c], b, -1)
    assert [t.title for t in tabs] == ["B", "A", "C"]
    tabs = workspace.move(tabs, c, -1)  # at its group's edge: the group moves
    assert [t.title for t in tabs] == ["C", "B", "A"]


def test_strip_marks_and_spans():
    a, b = Tab("text", "1", "Frankenstein"), Tab("chat", "/c", "Ideas", "Holes")
    line, spans = workspace.strip([a, b], a, 100)
    assert "📖 Frankenstein" in line.plain and "🤖 Ideas" in line.plain and "Holes" in line.plain
    assert spans[0][2] == "home" and [s[2] for s in spans[1:]] == ["text:1", "chat:/c"]
    narrow, _ = workspace.strip([a, b], b, 20)
    assert "Ideas"[:2] in narrow.plain


def test_session_round_trip(tmp_path):
    ws = Workspace(tmp_path / "tabs.json")
    ws.add(Tab("text", "84", "F", "G", pinned=True, position=7))
    ws.sets["work"] = ws.snapshot()
    ws.save()
    again = Workspace(tmp_path / "tabs.json")
    tabs = again.load()
    assert [(t.key, t.position, t.pinned, t.group) for t in tabs] == [("text:84", 7, True, "G")]
    assert "work" in again.sets


# -- in the app ---------------------------------------------------------------------------


async def test_two_texts_are_tabs_that_keep_their_place(app):
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        first = app.screen
        first.view.scroll_to_paragraph(40)
        await pilot.pause()
        place = first.view.top_paragraph
        assert first.query(DocTabs)
        app.action_home()
        await pilot.pause()
        app.open_book(app.catalog.get(1342))
        await pilot.pause(0.5)
        second = app.screen
        assert isinstance(second, ReaderScreen) and second is not first
        assert [t.ref for t in app.workspace.tabs] == ["84", "1342"]
        strip = second.query_one(DocTabs)
        await pilot.pause()
        assert "Frankenstein"[:8] in strip.render().plain

        await pilot.press("alt+1")
        await pilot.pause()
        assert app.screen is first and first.view.top_paragraph == place
        await pilot.press("g", "t")  # next tab; g's jump to the top is undone
        await pilot.pause()
        assert app.screen is second
        await pilot.press("g", "T")
        await pilot.pause()
        assert app.screen is first and first.view.top_paragraph == place

        await pilot.press("q")  # closes the tab: back to the previous one
        await pilot.pause()
        assert app.screen is second and [t.ref for t in app.workspace.tabs] == ["1342"]
        await pilot.press("q")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen) and not app.workspace.tabs


async def test_opening_an_open_text_shows_its_tab(app):
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        reader = app.screen
        app.action_home()
        await pilot.pause()
        app.open_book(app.catalog.get(84), 100)
        await pilot.pause(0.3)
        assert app.screen is reader and len(app.workspace.tabs) == 1
        assert reader.view.top_paragraph >= 90


async def test_pin_keeps_a_tab_from_closing_and_first(app):
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        app.open_book(app.catalog.get(1342))
        await pilot.pause(0.5)
        app.action_tab_pin()
        await pilot.pause()
        assert [t.ref for t in app.workspace.tabs] == ["1342", "84"] and app.workspace.tabs[0].pinned
        app.action_tab_close()
        await pilot.pause()
        assert isinstance(app.screen, ReaderScreen) and len(app.workspace.tabs) == 2


async def test_move_tab_and_send_to_group(app):
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        app.open_book(app.catalog.get(1342))
        await pilot.pause(0.5)
        await pilot.press("less_than_sign")
        await pilot.pause()
        assert [t.ref for t in app.workspace.tabs] == ["1342", "84"]
        app.workspace.send(app.workspace.active, "Courtship")
        assert app.workspace.text_groups["1342"] == "Courtship"
        assert [name for name, _ in workspace.sections(app.workspace.tabs)] == ["Courtship", ""]


async def test_tabs_come_back_lazily_after_a_restart(app, tmp_path, catalog):
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        app.screen.view.scroll_to_paragraph(50)
        await pilot.pause()
        place = app.screen.view.top_paragraph
        app.action_calendar()
        await pilot.pause(0.3)
        app.workspace.save()
    saved = json.loads((tmp_path / "tabs.json").read_text())
    assert [t["kind"] for t in saved["tabs"]] == ["text", "calendar"]

    again = LecternApp(db_path=tmp_path / "catalog.db")
    async with again.run_test(size=(110, 30)) as pilot:
        await pilot.pause(0.3)
        assert isinstance(again.screen, MainScreen)
        assert [t.kind for t in again.workspace.tabs] == ["text", "calendar"]
        assert all(t.screen is None for t in again.workspace.tabs)  # nothing loaded yet
        await pilot.press("alt+1")
        await pilot.pause(0.5)
        assert isinstance(again.screen, ReaderScreen) and again.screen.view.top_paragraph == place
        assert again.workspace.tabs[1].screen is None


async def test_calendar_tab_closes_to_the_previous_tab(app):
    from lectern.app import CalendarScreen

    async with app.run_test(size=(110, 32)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        reader = app.screen
        app.action_calendar()
        await pilot.pause(0.3)
        assert isinstance(app.screen, CalendarScreen)
        assert [t.kind for t in app.workspace.tabs] == ["text", "calendar"]
        await pilot.press("q")
        await pilot.pause()
        assert app.screen is reader and [t.kind for t in app.workspace.tabs] == ["text"]


async def test_alt_number_works_over_a_running_editor(app, monkeypatch):
    from lectern.app import NotebookScreen

    monkeypatch.setenv("EDITOR", "tail -f")
    monkeypatch.delenv("VISUAL", raising=False)
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.5)
        reader = app.screen
        app.open_notebook("Theories of learning")
        await pilot.pause(0.3)
        notebook_screen = app.screen
        assert isinstance(notebook_screen, NotebookScreen)
        assert [t.kind for t in app.workspace.tabs] == ["text", "note"]
        await pilot.press("alt+1")
        await pilot.pause()
        assert app.screen is reader and notebook_screen.terminal.running
        await pilot.press("alt+2")
        await pilot.pause()
        assert app.screen is notebook_screen
        await pilot.press("alt+h")  # leaving goes to the tab shown before
        await pilot.pause()
        assert app.screen is reader
        assert isinstance(reader.query_one(BookView), BookView)
