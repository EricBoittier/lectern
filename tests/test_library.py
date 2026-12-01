import pytest
from textual.widgets import Input

from gutenberg_tui import gutenberg, library, paths, preview, sources, text, theme
from gutenberg_tui.app import BookList, GutenbergApp, MainScreen, PreviewPane, ReaderScreen
from gutenberg_tui.bookview import BookView
from gutenberg_tui.library import History
from gutenberg_tui.picker import PickerScreen

TEXT = "CHAPTER I\n\nThe monster spoke in the dark.\n\nCHAPTER II\n\n" + "\n\n".join(f"Filler {i} text." for i in range(60)) + "\n\nThe Monster returned at last."


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("GUTENBERG_TUI_DATA", str(tmp_path))
    paths.book_path(84).write_text(TEXT, encoding="utf-8")


@pytest.fixture
def app(catalog, data, tmp_path):
    return GutenbergApp(db_path=tmp_path / "catalog.db")


def test_grep(catalog, data):
    books = library.saved(catalog)
    assert [b.id for b in books] == [84]
    assert [h.paragraph for h in library.grep(books, "monster")] == [1, 63]
    assert [h.paragraph for h in library.grep(books, "Monster")] == [63]
    assert [h.paragraph for h in library.grep(books, '"monster spoke"')] == [1]
    assert list(library.grep(books, "absent")) == []
    for hit in library.grep(books, "monster"):
        assert "onster" in text.paragraphs(gutenberg.read_book(paths.book_path(84)))[hit.paragraph]


def test_history_survives_unshelving(catalog):
    history = History(catalog.conn, catalog)
    book = sources.make_book("web", "https://x.example", "X")
    history.opened(catalog.get(84))
    history.opened(book)
    history.set_position(book.id, 9)
    assert [b.id for b in history.recent()] == [book.id, 84] and history.get_position(book.id) == 9
    history.opened(catalog.get(84))
    assert [b.id for b in history.recent()] == [84, book.id]


def test_headings():
    paras = ["CHAPTER I", "It was a dark and stormy night; " * 6, "History", "Prose that goes on for long. " * 8, "“Yes,” he said.", "2.1 Methods", "x"]
    assert text.headings(paras) == [0, 2, 5]


def test_preview(catalog, data):
    assert "The monster spoke" in preview.render(catalog.get(84)).plain
    book = sources.make_book("arxiv", "1", "T [x]", summary="An abstract.")
    assert "An abstract." in preview.render(book).plain and not preview.needs_network(book)


def test_kitty_theme(tmp_path, monkeypatch):
    monkeypatch.setenv("KITTY_CONFIG_DIRECTORY", str(tmp_path))
    assert theme.build() is None
    (tmp_path / "modes").mkdir()
    (tmp_path / ".kmode").write_text("red\n")
    colours = "\n".join(f"color{i}   #0{i}0{i}0{i}" for i in range(1, 6))
    (tmp_path / "modes" / "red.conf").write_text(f"background #241413\nforeground   #f0dcb8\n{colours}\n# color1 #ffffff\n")
    built = theme.build()
    assert built.background == "#241413" and built.error == "#010101" and built.dark
    (tmp_path / ".kmode").write_text("../../etc/passwd")
    assert theme.build() is None


async def test_grep_picker_opens_at_the_passage(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await pilot.press("down", "space", "f", "g")
        await pilot.pause(0.2)
        assert isinstance(app.screen, PickerScreen)
        await pilot.press(*"Monster", "enter")  # enter before the list is ready
        await pilot.pause(0.8)
        assert isinstance(app.screen, ReaderScreen)
        view = app.screen.query_one(BookView)
        visible = [view.render_line(y).text for y in range(view.size.height)]
        assert any("The Monster returned" in line for line in visible)
        await pilot.press("q")
        await pilot.pause(0.2)
        await pilot.press("space", "f", "full_stop")
        await pilot.pause(0.4)
        assert isinstance(app.screen, PickerScreen) and app.screen.query_one(Input).value == "Monster"
        await pilot.press("escape")
        await pilot.press("space", "z")  # unknown keys close the menu
        await pilot.pause(0.1)
        assert isinstance(app.screen, MainScreen)


async def test_restore_and_outline(app):
    app.history.opened(app.catalog.get(84))
    async with app.run_test(size=(140, 20)) as pilot:
        await pilot.press("down", "space", "w", "r")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        await pilot.press("o")
        await pilot.pause(0.3)
        await pilot.press("ctrl+n", "enter")
        await pilot.pause(0.3)
        assert app.screen.query_one(BookView).top_paragraph == 2


async def test_notes_picker(app):
    app.annotations.add(84, (1, 4), (1, 11), "monster", note="TODO: think")
    async with app.run_test(size=(140, 30)) as pilot:
        await pilot.press("down", "space", "f", "t")
        await pilot.pause(0.4)
        assert len(app.screen.items) == 1
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert isinstance(app.screen, ReaderScreen)


async def test_flash_then_grep_word(app):
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.4)
        view = app.screen.query_one(BookView)
        await pilot.press("s", "m", "o")  # only one match on screen: no label needed
        await pilot.pause(0.1)
        assert view.cursor == (1, 4) and app.screen.word() == "monster"
        await pilot.press("escape", "s", "f", "i")
        await pilot.pause(0.1)
        label = list(view._targets)[2]
        assert any(label in view.render_line(y).text for y in range(view.size.height))
        await pilot.press(label)
        await pilot.pause(0.1)
        assert view.cursor == (5, 0)


async def test_preview_pane(app):
    async with app.run_test(size=(140, 30)) as pilot:
        pane = app.screen.query_one(PreviewPane)
        assert pane.has_class("visible")
        await pilot.press(*"frankenstien")  # misspelt
        await pilot.pause(0.6)
        assert [b.id for b in app.screen.query_one(BookList).books] == [84]
        assert "showing “frankenstein”" in app.screen.sub_title
        assert pane.book.id == 84
        await pilot.press("down", "p")
        await pilot.pause(0.1)
        assert not pane.has_class("visible")
        await pilot.press("question_mark")
        await pilot.pause(0.1)
        await pilot.press("escape")


async def test_half_typed_filter_is_harmless(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await pilot.press(*"date:20xx")
        await pilot.pause(0.4)
        assert "is not a date" in app.screen.sub_title


async def test_space_in_search_box_types_a_space(app):
    async with app.run_test(size=(140, 30)) as pilot:
        await pilot.press("a", "space", "b")
        assert app.screen.query_one("#query", Input).value == "a b"
