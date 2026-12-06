"""The details of a text (i): its links, notes and reading, each line to act on."""

import pytest
from textual.widgets import OptionList

from lectern import infoscreen, notebook, notes, paths, sources
from lectern.annotations import Annotations
from lectern.app import LecternApp, ReaderScreen
from lectern.infoscreen import InfoScreen
from lectern.library import History
from lectern.shelf import Shelf

BOOK = """*** START OF THE PROJECT GUTENBERG EBOOK FRANKENSTEIN ***

Letter 1

You will rejoice to hear that no disaster has accompanied the commencement of an
enterprise (see https://example.org/monster for the rest).

""" + "\n\n".join(f"Paragraph number {i} of filler text so that the book scrolls." for i in range(80)) + """

*** END OF THE PROJECT GUTENBERG EBOOK FRANKENSTEIN ***
Licence at https://www.gutenberg.org/license
"""


def test_tags_leave_out_the_apps_own_markers():
    book = sources.make_book("archive", "talk", "A talk", subjects="Lectures; Science", bookshelves="audio")
    assert infoscreen.tags(book) == ["Lectures", "Science"]
    post = sources.make_book("reddit", "t3_x", "A post", subjects="r/books", bookshelves="NSFW")
    assert infoscreen.tags(post) == ["r/books"]


def test_gathers_links_notes_and_reading(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    conn = catalog.conn
    book = catalog.get(84)
    paths.book_path(84).write_text(BOOK, encoding="utf-8")
    Shelf(conn).add(84)
    History(conn, catalog).opened(book)
    marks = Annotations(conn)
    marks.add(84, (5, 0), (5, 9), "Paragraph", "green", "worth a second look")
    marks.add(84, (2, 4), (2, 8), "will", "yellow")

    vault = tmp_path / "vault"
    note = vault / "Reading" / f"{notes.file_name(book.short_title)}.md"
    note.parent.mkdir(parents=True)
    note.write_text(notes.new_file(book), encoding="utf-8")
    folder = vault / "Notebook"
    hole = folder / "Monsters"
    (hole / "Chats").mkdir(parents=True)
    (folder / notebook.BIB).write_text("% lectern-id: 84\n@book{shelley1993frankenstein,\n  title = {Frankenstein},\n}\n")
    (hole / "Creatures.md").write_text(
        "# Creatures\n\nMade, not born.\n> It was on a dreary night\n"
        f"> — [[Reading/{note.stem}#^gt-1|{book.short_title}]], ¶6 [@shelley1993frankenstein]\n"
    )
    (hole / "Chats" / "Ask.md").write_text("> a quote\n(lectern text id 84, paragraph 6)\n")
    (hole / "Unrelated.md").write_text("Frankenstein's monster, and https://www.gutenberg.org/ebooks/842\n")
    posts = vault / "Blog"
    posts.mkdir()
    (posts / "On monsters.md").write_text(
        '---\ntitle: "On monsters"\ndate: 2026-11-01\n---\n\nRead [Frankenstein](https://www.gutenberg.org/ebooks/84) again.\n'
    )
    (posts / "Other.md").write_text("---\ntitle: Other\n---\n\nNothing here.\n")

    facts = infoscreen.recorded(conn, book)
    assert facts.on_shelf and facts.opened and [item.quote for item in facts.highlights] == ["will", "Paragraph"]
    found = infoscreen.look(facts, note, folder, posts, vault)
    rows = {section.title: section.rows for section in infoscreen.sections(found)}
    assert list(rows) == ["Links", "Notes", "Reading"]

    links = rows["Links"]
    assert links[0].kind == "read" and links[0].target == "https://www.gutenberg.org/ebooks/84"
    assert any(row.label == "saved copy" and row.target == str(paths.book_path(84)) for row in links)
    outbound = [row.target for row in links if row.label == "in the text"]
    assert outbound == ["https://example.org/monster"]  # not the licence's, outside the text

    mine = rows["Notes"]
    assert mine[0].kind == "note" and mine[0].value == f"Reading/{note.name}"
    assert mine[1].kind == "highlights" and mine[1].value == "1 yellow · 1 green" and mine[1].detail == "1 with notes"
    marked = [row for row in mine if row.kind == "highlight"]
    assert [(row.label, row.target, row.paragraph, row.colour) for row in marked] == [
        ("¶3", "will", 2, "yellow"), ("¶6", "Paragraph", 5, "green"),
    ]
    assert marked[1].detail == "worth a second look"
    mentions = [(row.kind, row.value, row.target, row.line) for row in mine if row.kind in ("notebook", "chat", "blog")]
    assert mentions == [
        ("notebook", "Monsters › Creatures", str(hole / "Creatures.md"), 5),
        ("chat", "Monsters › Ask", str(hole / "Chats" / "Ask.md"), 2),
        ("blog", "On monsters", str(posts / "On monsters.md"), 6),
    ]

    reading = {row.label: row for row in rows["Reading"]}
    assert reading["shelf"].value.startswith("on your shelf since")
    assert reading["place"].value == "¶1 of 82 · 1 %"
    assert reading["cite"].value == "[@shelley1993frankenstein]" and reading["cite"].detail == "in references.bib"


def test_sections_without_anything_are_left_out(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    book = sources.make_book("web", "", "A page without an address")
    titles = [section.title for section in infoscreen.sections(infoscreen.look(infoscreen.recorded(catalog.conn, book)))]
    assert titles == ["Notes", "Reading"]


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import starts

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setattr(notebook, "zotero_key", lambda book, directory=None: "")  # not the developer's Zotero
    paths.book_path(84).write_text(BOOK, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


def _index(screen: InfoScreen, kind: str) -> int:
    return next(index for index, row in enumerate(screen.rows) if row is not None and row.kind == kind)


async def test_info_lists_the_rows_copies_and_jumps_to_a_highlight(app):
    app.annotations.add(84, (30, 0), (30, 9), "Paragraph", "blue")
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("slash", *"frank")
        await pilot.pause(0.3)
        await pilot.press("enter", "i")
        await pilot.pause(0.5)
        screen = app.screen
        assert isinstance(screen, InfoScreen) and screen.facts.looked
        kinds = [row.kind if row else None for row in screen.rows]
        assert kinds[0] is None and "highlight" in kinds and "shelf" in kinds  # headings, then rows

        listing = screen.query_one(OptionList)
        listing.highlighted = _index(screen, "highlight")
        await pilot.press("y")
        assert app.clipboard == "Paragraph"

        await pilot.press("a")  # onto the shelf, and the line says so
        await pilot.pause(0.2)
        assert app.shelf.contains(84) and screen.facts.on_shelf
        assert screen.current is not None and screen.current.kind == "highlight"  # the cursor stays

        await pilot.press("enter")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        assert app.screen.start_paragraph == 30 and app.screen.view.top_paragraph == 30

        await pilot.press("i")  # in the reader too
        await pilot.pause(0.3)
        assert isinstance(app.screen, InfoScreen)
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ReaderScreen)


def test_files_of_the_data_folder_are_shown_relative_to_it(tmp_path, monkeypatch):
    from lectern import infoscreen

    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    assert infoscreen._where(tmp_path / "books" / "1342.txt") == "data folder › books/1342.txt"
    assert infoscreen._where(tmp_path / "vault" / "Reading" / "A.md", tmp_path / "vault") == "Reading/A.md"
