import pytest
from textual import events
from textual.widgets import OptionList, TextArea

from lectern import notes, paths
from lectern.app import LecternApp, ReaderScreen
from lectern.bookview import BookView
from lectern.notespanel import NotesPanel

TEXT = "Alpha beta gamma. Delta epsilon zeta! Eta theta.\n\nSecond paragraph here.\n\n" + "\n\n".join(
    f"Filler paragraph {i}." for i in range(60)
)


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def open_reader(app, pilot):
    app.open_book(app.catalog.get(84))
    await pilot.pause(0.4)
    assert isinstance(app.screen, ReaderScreen)
    return app.screen.query_one(BookView)


async def test_highlight_sentence_then_passage(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await open_reader(app, pilot)
        await pilot.press("v", "l", "l", "l", "enter")  # no anchor: the sentence
        await pilot.pause(0.2)
        assert [i.quote for i in app.annotations.list(84)] == ["Delta epsilon zeta!"]
        assert app.shelf.contains(84)
        await pilot.press("v", "v", "right_curly_bracket", "l", "3")
        await pilot.pause(0.2)
        items = app.annotations.list(84)
        assert items[0].quote == view.paras[0] + "\n\nSecond paragraph" and items[0].colour == "blue"
        assert not view.selecting
        assert any(s.style and s.style.bgcolor for s in view.render_line(0))
        assert view.render_line(0).text.startswith("Alpha beta")


async def test_selection_keys_do_not_leak(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await open_reader(app, pilot)
        await pilot.press("v", "j", "G", "e", "i", "r", "k")  # reader keys: edit notes, details, download again
        await pilot.pause(0.1)
        assert isinstance(app.screen, ReaderScreen) and view.selecting
        assert not app.screen.terminal.running
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ReaderScreen) and not view.selecting


async def test_mouse_selects(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await open_reader(app, pilot)
        x, y = view.content_region.x, view.content_region.y
        await pilot.mouse_down(offset=(x + 7, y))
        await pilot.hover(offset=(x + 13, y))
        await pilot.mouse_up(offset=(x + 13, y))
        await pilot.pause(0.1)
        await pilot.press("y")
        await pilot.pause(0.1)
        assert app.clipboard == "beta gamma."


async def test_note_panel_and_file(app):
    async with app.run_test(size=(110, 30)) as pilot:
        await open_reader(app, pilot)
        await pilot.press("v", "c")
        await pilot.pause(0.2)
        assert isinstance(app.focused, TextArea)
        await pilot.press(*"q e!", "escape")
        await pilot.pause(0.2)
        (item,) = app.annotations.list(84)
        assert item.note == "q e!"
        path = app.notes.find(app.catalog.get(84))
        assert "q e!" in path.read_text()

        # an edit in the file shows up
        path.write_text(path.read_text().replace("q e!", "from nvim"))
        app.post_message(events.AppFocus())
        await pilot.pause(0.2)
        assert app.annotations.list(84)[0].note == "from nvim"

        # recolour, delete (asks once because there is a note)
        assert isinstance(app.focused, OptionList)
        await pilot.press("x")
        await pilot.pause(0.1)
        assert app.annotations.list(84)[0].colour == "green"
        await pilot.press("d")
        await pilot.pause(0.1)
        assert app.annotations.list(84)
        await pilot.press("d")
        await pilot.pause(0.1)
        assert app.annotations.list(84) == []
        assert "from nvim" not in path.read_text()
        await pilot.press("m")
        await pilot.pause(0.1)
        assert not app.screen.query_one(NotesPanel).shown


async def test_empty_paragraph_note_is_dropped_and_unsaved_note_is_kept(app):
    async with app.run_test(size=(110, 30)) as pilot:
        await open_reader(app, pilot)
        await pilot.press("c")
        await pilot.pause(0.2)
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert app.annotations.list(84) == []
        await pilot.press("c")
        await pilot.pause(0.2)
        await pilot.press(*"hi")
        app.screen.action_back()
        await pilot.pause(0.2)
        assert [i.note for i in app.annotations.list(84)] == ["hi"]


async def test_next_highlight(app):
    async with app.run_test(size=(110, 20)) as pilot:
        view = await open_reader(app, pilot)
        for para in (10, 30):
            app.annotations.add(84, (para, 0), (para, 6), "Filler")
        app.screen._refresh_notes()
        seen = []
        for key in ("right_square_bracket", "right_square_bracket", "right_square_bracket", "left_square_bracket"):
            await pilot.press(key)
            await pilot.pause(0.1)
            seen.append(view.lines[int(view.scroll_offset.y) + 3][0])
        assert seen == [10, 30, 30, 10]


async def test_editor_gets_the_note_file(app, monkeypatch):
    opened = []
    monkeypatch.setattr(ReaderScreen, "_edit", lambda self, path, line=None, readonly=False: opened.append((path, line, readonly)))
    async with app.run_test(size=(110, 30)) as pilot:
        await open_reader(app, pilot)
        await pilot.press("e", "E")
        await pilot.pause(0.2)
    assert opened[0][0].name.startswith("Frankenstein") and opened[0][0].exists()
    assert opened[1] == (paths.book_path(84), 1, True)


async def test_obsidian_needs_a_vault(app, monkeypatch, tmp_path):
    urls = []
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(notes, "open_url", urls.append)
    monkeypatch.setattr(notes, "detect_vaults", lambda: [vault])
    async with app.run_test(size=(110, 30)) as pilot:
        await open_reader(app, pilot)
        await pilot.press("O")
        await pilot.pause(0.2)
        assert urls == []
        await pilot.press("tab", "enter")  # take the detected vault
        await pilot.pause(0.1)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert app.notes.vault == vault.resolve()
        await pilot.press("O")
        await pilot.pause(0.2)
    assert len(urls) == 1 and "vault%2FReading%2FFrankenstein" in urls[0]


async def test_fast_typing_loses_no_keys(app):
    from textual import events as e

    async with app.run_test(size=(110, 30)) as pilot:
        await open_reader(app, pilot)
        for char in "vvl3":  # all at once, as from a fast typist
            app.post_message(e.Key(char, char))
        await pilot.pause(0.3)
        assert [(i.quote, i.colour) for i in app.annotations.list(84)] == [("Alpha beta", "blue")]
        for key in ("space", "f", "r"):
            app.post_message(e.Key(key, " " if key == "space" else key))
        await pilot.pause(0.5)
        assert type(app.screen).__name__ == "PickerScreen"


async def test_marking_a_passage_again_changes_it(app):
    async with app.run_test(size=(110, 30)) as pilot:
        await open_reader(app, pilot)
        await pilot.press("v", "enter", "v", "2")
        await pilot.pause(0.3)
        await pilot.press("v", "c")
        await pilot.pause(0.3)
        await pilot.press("x", "escape")
        await pilot.pause(0.3)
        (item,) = app.annotations.list(84)
        assert item.colour == "green" and item.note == "x"


async def test_dragging_copies_at_once(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await open_reader(app, pilot)
        x, y = view.content_region.x, view.content_region.y
        await pilot.mouse_down(offset=(x + 7, y))
        await pilot.hover(offset=(x + 13, y))
        await pilot.mouse_up(offset=(x + 13, y))
        await pilot.pause(0.1)
        assert app.clipboard == "beta gamma."  # no y needed
        assert view.selecting  # and the passage stays selected, to highlight or quote
