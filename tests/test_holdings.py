"""The Library tab: folders, Calibre, Zotero's files and the vault, indexed locally."""

from __future__ import annotations

import json
import os
import sqlite3
import zipfile
from pathlib import Path

import pytest

from lectern import (
    calibre,
    filemeta,
    holdings,
    localdb,
    randoms,
    sources,
    starts,
    zoterofiles,
)
from lectern.catalog import Book
from lectern.librarysettings import check_folders, parse_folders, save
from lectern.net import BookNotAvailable


@pytest.fixture(autouse=True)
def quiet(tmp_path, monkeypatch):
    """No background indexing left over from another test, no real data directory."""
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(holdings, "_fresh_at", 0.0)
    monkeypatch.setattr(holdings, "_worker", None)


def make_epub(path: Path, title: str = "The Tiny Book", author: str = "Ann Author", isbn: str = "") -> Path:
    ident = f'<dc:identifier opf:scheme="ISBN">{isbn}</dc:identifier>' if isbn else ""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
        )
        archive.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"'
            ' xmlns:opf="http://www.idpf.org/2007/opf">'
            f"<metadata><dc:title>{title}</dc:title><dc:creator opf:role=\"aut\">{author}</dc:creator>"
            f"<dc:creator opf:role=\"edt\">An Editor</dc:creator><dc:date>1999-04-01</dc:date><dc:language>en</dc:language>{ident}</metadata>"
            '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        archive.writestr("OEBPS/c1.xhtml", "<html><body><p>It was a dark and stormy night in the tiny book.</p></body></html>")
    return path


def make_pdf(path: Path, title: str = "", author: str = "") -> Path:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    if title or author:
        writer.add_metadata({"/Title": title, "/Author": author, "/CreationDate": "D:20210315120000"})
    with open(path, "wb") as handle:
        writer.write(handle)
    return path


def index_at(tmp_path: Path, forgotten: list[str] | None = None) -> holdings.Index:
    return holdings.Index(tmp_path / "library.db", forget=(forgotten.append if forgotten is not None else lambda key: None))


# -- file metadata ---------------------------------------------------------


def test_epub_metadata(tmp_path):
    meta = filemeta.describe(make_epub(tmp_path / "x.epub", isbn="0-306-40615-2"))
    assert (meta.title, meta.authors, meta.issued, meta.language) == ("The Tiny Book", "Ann Author", "1999-04-01", "en")
    assert meta.ident == "isbn:9780306406157"


def test_pdf_metadata_and_junk_titles(tmp_path):
    meta = filemeta.describe(make_pdf(tmp_path / "paper.pdf", "On Things", "B. Writer"))
    assert (meta.title, meta.authors, meta.issued) == ("On Things", "B. Writer", "2021-03-15")
    junk = filemeta.describe(make_pdf(tmp_path / "graph_neural_nets.pdf", "Microsoft Word - draft.docx", "Administrator"))
    assert (junk.title, junk.authors) == ("graph neural nets", "")


def test_markdown_and_names(tmp_path):
    note = tmp_path / "n.md"
    note.write_text("---\ntitle: Front Title\nauthor: Me\ndate: 2024-02-03\ntags: [a, b]\n---\n# Heading\n", encoding="utf-8")
    assert filemeta.describe(note) == filemeta.Meta("Front Title", "Me", "2024-02-03", "", "a; b")
    plain = tmp_path / "plain.md"
    plain.write_text("Some words\n\n# The Heading\n", encoding="utf-8")
    assert filemeta.describe(plain).title == "The Heading"
    broken = tmp_path / "broken-book.epub"
    broken.write_bytes(b"not a zip")
    assert filemeta.describe(broken).title == "broken book"
    assert filemeta.date_prefix("2019-00-00 2019") == "2019"
    assert filemeta.identifier("https://doi.org/10.1000/ABC.") == "doi:10.1000/abc"


# -- folders and the vault -------------------------------------------------


def test_folders_are_indexed_incrementally(tmp_path, monkeypatch):
    books = tmp_path / "Books"
    (books / "novels").mkdir(parents=True)
    (books / ".hidden").mkdir()
    (books / "node_modules").mkdir()
    make_epub(books / "novels" / "tiny.epub")
    make_pdf(books / "paper.pdf", "On Things", "B. Writer")
    (books / "readme.txt").write_text("hello", encoding="utf-8")
    (books / "image.png").write_bytes(b"png")
    (books / ".hidden" / "secret.txt").write_text("no", encoding="utf-8")
    (books / "node_modules" / "x.md").write_text("# no", encoding="utf-8")
    forgotten: list[str] = []
    index = index_at(tmp_path, forgotten)
    settings = holdings.Settings(folders=(books,))
    report = index.refresh(settings)
    assert report.changed == 3
    assert {item.title for item in index.search("")} == {"The Tiny Book", "On Things", "readme"}
    assert [item.title for item in index.search("author:writer")] == ["On Things"]
    assert [item.title for item in index.search("novels")] == ["The Tiny Book"]  # a folder name
    assert [item.title for item in index.search("kind:pdf")] == ["On Things"]
    assert [item.title for item in index.search("tiny -dark")] == ["The Tiny Book"]
    assert index.search("date:1999")[0].title == "The Tiny Book"
    epub = index.search("tiny")[0]
    assert epub.key == f"file:{(books / 'novels' / 'tiny.epub').resolve()}" and epub.shelf == "novels"

    described = []
    real = filemeta.describe
    monkeypatch.setattr(filemeta, "describe", lambda path, read_content=True: described.append(path) or real(path, read_content))
    assert index.refresh(settings).changed == 0 and not described  # nothing changed, nothing read
    readme = books / "readme.txt"
    readme.write_text("hello again", encoding="utf-8")
    os.utime(readme, (1, 1))
    (books / "paper.pdf").unlink()
    assert index.refresh(settings).changed == 1
    assert forgotten == [f"file:{readme.resolve()}"]  # its old text is stale
    assert {item.title for item in index.search("")} == {"The Tiny Book", "readme"}


def test_unmounted_folder_keeps_its_items(tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    (disk / "a.txt").write_text("a", encoding="utf-8")
    index = index_at(tmp_path)
    index.refresh(holdings.Settings(folders=(disk,)))
    (disk / "a.txt").rename(tmp_path / "a.txt")
    disk.rmdir()
    index.refresh(holdings.Settings(folders=(disk,)))
    assert len(index.search("")) == 1
    index.refresh(holdings.Settings(folders=()))  # no longer chosen
    assert index.search("") == []


def test_icloud_placeholders(tmp_path):
    folder = tmp_path / "Docs"
    folder.mkdir()
    (folder / ".Far Away.pdf.icloud").write_bytes(b"bplist")
    index = index_at(tmp_path)
    index.refresh(holdings.Settings(folders=(folder,)))
    [item] = index.search("far")
    assert item.path == str(folder.resolve() / "Far Away.pdf") and item.note == holdings.IN_CLOUD
    assert holdings.IN_CLOUD in item.book().summary
    with pytest.raises(BookNotAvailable, match="iCloud"):
        holdings.fetch_text(item.key, index=index, settings=holdings.Settings())


def test_vault_notes(tmp_path):
    vault = tmp_path / "vault"
    (vault / "ideas").mkdir(parents=True)
    (vault / "private").mkdir()
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "app.json").write_text(json.dumps({"userIgnoreFilters": ["private/"]}), encoding="utf-8")
    (vault / "ideas" / "Rabbits.md").write_text("# Rabbits\n\nThey **multiply**.\n", encoding="utf-8")
    (vault / "private" / "diary.md").write_text("# Diary\n", encoding="utf-8")
    docs = tmp_path / "docs"
    docs.mkdir()
    index = index_at(tmp_path)
    settings = holdings.Settings(folders=(tmp_path,), vault=vault)  # the vault is inside a folder: listed once
    index.refresh(settings)
    [item] = index.search("rabbits")
    assert (item.key, item.origin, item.shelf) == ("vault:ideas/Rabbits.md", "vault", "ideas")
    assert holdings.fetch_text(item.key, index=index, settings=settings) == "RABBITS\n\nThey multiply.\n"  # the heading is the title
    index.get = lambda key: None  # not indexed: found in the vault all the same
    assert holdings.locate("vault:ideas/Rabbits.md", index, settings).path == str((vault / "ideas" / "Rabbits.md").resolve())
    with pytest.raises(BookNotAvailable):
        holdings.locate("vault:../outside.md", index, settings)


# -- Calibre ---------------------------------------------------------------


def make_calibre(library: Path) -> Path:
    library.mkdir(parents=True)
    conn = sqlite3.connect(library / "metadata.db")
    conn.executescript(
        """
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, path TEXT, timestamp TEXT, pubdate TEXT, series_index REAL);
        CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INTEGER, author INTEGER);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_tags_link (id INTEGER PRIMARY KEY, book INTEGER, tag INTEGER);
        CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_series_link (id INTEGER PRIMARY KEY, book INTEGER, series INTEGER);
        CREATE TABLE data (id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT);
        CREATE TABLE identifiers (id INTEGER PRIMARY KEY, book INTEGER, type TEXT, val TEXT);
        INSERT INTO books VALUES (1, 'Dune', 'Frank Herbert/Dune (1)', '2023-05-01 10:00:00+00:00', '1965-08-01 00:00:00+00:00', 1.0);
        INSERT INTO books VALUES (2, 'Only Kindle', 'X/Only Kindle (2)', '2023-05-02 10:00:00+00:00', '0101-01-01 00:00:00+00:00', 1.0);
        INSERT INTO authors VALUES (1, 'Frank Herbert');
        INSERT INTO books_authors_link VALUES (1, 1, 1);
        INSERT INTO tags VALUES (1, 'Science Fiction');
        INSERT INTO books_tags_link VALUES (1, 1, 1);
        INSERT INTO series VALUES (1, 'Dune Chronicles');
        INSERT INTO books_series_link VALUES (1, 1, 1);
        INSERT INTO data VALUES (1, 1, 'PDF', 'Dune - Frank Herbert'), (2, 1, 'EPUB', 'Dune - Frank Herbert'), (3, 2, 'AZW3', 'Only');
        INSERT INTO identifiers VALUES (1, 1, 'isbn', '0-306-40615-2');
        """
    )
    conn.commit()
    conn.close()
    folder = library / "Frank Herbert" / "Dune (1)"
    folder.mkdir(parents=True)
    make_epub(folder / "Dune - Frank Herbert.epub", "Dune", "Frank Herbert")
    make_pdf(folder / "Dune - Frank Herbert.pdf")
    return library


def test_calibre_library(tmp_path, monkeypatch):
    library = make_calibre(tmp_path / "Calibre Library")
    [dune] = calibre.entries(library)  # the Kindle-only book cannot be read
    assert (dune.key, dune.title, dune.authors, dune.subjects, dune.shelf) == (
        "calibre:1", "Dune", "Frank Herbert", "Science Fiction", "Dune Chronicles 1"
    )
    assert dune.format == "EPUB" and dune.path.endswith("Dune - Frank Herbert.epub") and dune.issued == "1965-08-01"
    assert dune.ident == "isbn:9780306406157"
    prefs = tmp_path / "global.py.json"
    prefs.write_text(json.dumps({"library_path": str(library)}), encoding="utf-8")
    monkeypatch.setattr(calibre, "preference_files", lambda: [prefs])
    assert calibre.find_library() == library
    assert calibre.find_library(str(tmp_path / "nowhere")) is None
    index = index_at(tmp_path)
    index.refresh(holdings.Settings(calibre=library))
    [item] = index.search("author:herbert")
    assert item.badge == "EPUB · Calibre"
    assert "dark and stormy" in holdings.fetch_text(item.key, index=index)


# -- Zotero ----------------------------------------------------------------


def make_zotero(directory: Path) -> Path:
    directory.mkdir(parents=True)
    conn = sqlite3.connect(directory / "zotero.sqlite")
    conn.executescript(
        """
        CREATE TABLE items (itemID INTEGER PRIMARY KEY, libraryID INT, key TEXT, dateAdded TEXT);
        CREATE TABLE itemAttachments (itemID INTEGER PRIMARY KEY, parentItemID INT, linkMode INT, contentType TEXT, path TEXT);
        CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
        CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value);
        CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
        CREATE TABLE creators (creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT);
        CREATE TABLE itemCreators (itemID INT, creatorID INT, creatorTypeID INT, orderIndex INT);
        CREATE TABLE tags (tagID INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE itemTags (itemID INT, tagID INT);
        CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT);
        CREATE TABLE collectionItems (collectionID INT, itemID INT);
        CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
        INSERT INTO items VALUES (1, 1, 'PAPERKEY', '2024-01-02 03:04:05'), (2, 1, 'PDFKEY', '2024-01-02 03:04:06'),
            (3, 1, 'SNAPKEY', '2024-01-02 03:04:07'), (4, 1, 'GONEKEY', '2024-01-03 00:00:00'), (5, 1, 'GONEATT', '2024-01-03 00:00:00'),
            (6, 1, 'LONEPDF', '2024-02-01 00:00:00');
        INSERT INTO itemAttachments VALUES (2, 1, 0, 'application/pdf', 'storage:paper.pdf'),
            (3, 1, 1, 'text/html', 'storage:snapshot.html'), (5, 4, 0, 'application/pdf', 'storage:gone.pdf'),
            (6, NULL, 2, 'application/pdf', '/somewhere/else/lone.pdf');
        INSERT INTO fields VALUES (1, 'title'), (2, 'date'), (3, 'DOI');
        INSERT INTO itemDataValues VALUES (1, 'Attention Is All You Need'), (2, '2017-06-00 June 2017'), (3, '10.5555/ATTN'), (4, 'Deleted');
        INSERT INTO itemData VALUES (1, 1, 1), (1, 2, 2), (1, 3, 3), (4, 1, 4);
        INSERT INTO creators VALUES (1, 'Ashish', 'Vaswani'), (2, '', 'Google');
        INSERT INTO itemCreators VALUES (1, 2, 1, 1), (1, 1, 1, 0);
        INSERT INTO tags VALUES (1, 'transformers');
        INSERT INTO itemTags VALUES (1, 1);
        INSERT INTO collections VALUES (1, 'Deep Learning');
        INSERT INTO collectionItems VALUES (1, 1);
        INSERT INTO deletedItems VALUES (4);
        """
    )
    conn.commit()
    conn.close()
    (directory / "storage" / "PDFKEY").mkdir(parents=True)
    (directory / "storage" / "SNAPKEY").mkdir(parents=True)
    (directory / "storage" / "SNAPKEY" / "snapshot.html").write_text("<html><title>Snap</title><body><p>snap</p></body></html>", encoding="utf-8")
    make_pdf(directory / "storage" / "PDFKEY" / "paper.pdf")
    return directory


def test_zotero_files(tmp_path):
    directory = make_zotero(tmp_path / "Zotero")
    assert zoterofiles.find_directory(str(directory)) == directory
    items = {item.key: item for item in zoterofiles.entries(directory)}
    assert set(items) == {"zotero:PAPERKEY", "zotero:LONEPDF"}  # the deleted item is left out
    paper = items["zotero:PAPERKEY"]
    assert paper.title == "Attention Is All You Need" and paper.authors == "Vaswani, Ashish; Google"
    assert paper.path == str(directory / "storage" / "PDFKEY" / "paper.pdf")  # the PDF, not the snapshot
    assert (paper.issued, paper.subjects, paper.shelf, paper.ident) == ("2017-06", "transformers", "Deep Learning", "doi:10.5555/attn")
    assert items["zotero:LONEPDF"].title == "lone"
    assert zoterofiles.select_url("PAPERKEY") == "zotero://select/library/items/PAPERKEY"
    index = index_at(tmp_path)
    index.refresh(holdings.Settings(zotero=directory))
    assert index.get("zotero:LONEPDF").note == holdings.MISSING
    assert Book(1, "", "", "", "", "", "", source="library", key="zotero:PAPERKEY").url == "zotero://select/library/items/PAPERKEY"


def test_locked_database_is_copied(tmp_path):
    db = make_zotero(tmp_path / "Zotero") / "zotero.sqlite"
    locker = sqlite3.connect(db)
    locker.execute("PRAGMA locking_mode=EXCLUSIVE")
    locker.execute("BEGIN EXCLUSIVE")
    try:
        with localdb.read_only(db) as conn:
            assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 6
    finally:
        locker.rollback()
        locker.close()


def test_duplicates_are_merged_with_badges(tmp_path):
    library = make_calibre(tmp_path / "Calibre Library")
    zotero = make_zotero(tmp_path / "Zotero")
    folder = tmp_path / "Papers"
    folder.mkdir()
    (folder / "copy.pdf").write_bytes((zotero / "storage" / "PDFKEY" / "paper.pdf").read_bytes())
    make_epub(folder / "dune-copy.epub", "Dune again", isbn="9780306406157")
    index = index_at(tmp_path)
    index.refresh(holdings.Settings(folders=(folder,), calibre=library, zotero=zotero))
    everything = index.recent()
    badges = sorted(item.badge for item in everything)
    assert len(everything) == 3  # Dune once, the paper once, the lone PDF
    assert "EPUB · folder · Calibre" in badges or "EPUB · Calibre · folder" in badges
    assert any(badge.startswith("PDF") and "Zotero" in badge and "folder" in badge for badge in badges)


# -- the source ------------------------------------------------------------


def test_source_search_fetch_random_and_start(tmp_path, monkeypatch):
    folder = tmp_path / "Books"
    folder.mkdir()
    make_epub(folder / "tiny.epub")
    (folder / "notes.md").write_text("# Plans\n\nRead *more*.\n", encoding="utf-8")
    index = index_at(tmp_path)
    settings = holdings.Settings(folders=(folder,))
    monkeypatch.setattr(holdings, "default_index", lambda: index)
    monkeypatch.setattr(holdings, "current_settings", lambda: settings)
    assert sources.LIBRARY in sources.SEARCHABLE and sources.LIBRARY in sources.ALWAYS_LISTED
    books = sources.search(sources.LIBRARY, "tiny")  # waits for the first indexing
    assert [book.title for book in books] == ["The Tiny Book"]
    book = books[0]
    assert book.id < 0 and book.id == holdings.book_id(f"file:{(folder / 'tiny.epub').resolve()}")
    assert holdings.badge(book) == "EPUB"
    dest = tmp_path / "out.txt"
    sources.fetch(book, dest)
    assert dest.read_text(encoding="utf-8").startswith("The Tiny Book\n\nIt was a dark and stormy night")
    assert book.url == (folder / "tiny.epub").resolve().as_uri()
    assert {b.title for b in randoms.random_books(sources.LIBRARY, 5)} == {"The Tiny Book", "Plans"}
    start = starts.first_page(sources.LIBRARY, [])
    assert {b.title for b in start.books} == {"The Tiny Book", "Plans"}
    assert set(start.reasons.values()) == {"recent"}


def test_empty_library_says_how_to_add_folders(tmp_path, monkeypatch):
    index = index_at(tmp_path)
    warnings = []
    assert holdings.search("", warn=warnings.append, index=index, settings=holdings.Settings()) == []
    assert any("Add a folder" in warning for warning in warnings)


def test_ids_do_not_clash():
    keys = ["file:/a/b.pdf", "calibre:1", "zotero:ABC", "vault:ideas/a.md"]
    ids = {holdings.book_id(key) for key in keys}
    assert len(ids) == 4 and all(i < 0 for i in ids)
    assert holdings.book_id("calibre:1") == holdings.book_id("calibre:1")


# -- settings --------------------------------------------------------------


def test_settings_roundtrip(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Books").mkdir()
    assert holdings.folder_list(catalog.get_meta) == ["~/Books"]  # the suggestion until chosen
    assert parse_folders(" ~/a ; ~/b;;~/a ") == ["~/a", "~/b"]
    assert check_folders(["relative/path", str(tmp_path / "missing")]) != []
    library = make_calibre(tmp_path / "Calibre Library")
    save(catalog, [str(tmp_path / "Books")], "", holdings.OFF, vault=False)
    catalog.set_meta("obsidian_vault", str(tmp_path))
    settings = holdings.load_settings(catalog.get_meta)
    assert settings.folders == (tmp_path / "Books",)
    assert settings.calibre == library  # found in its default place
    assert settings.zotero is None and settings.vault is None
    save(catalog, [], holdings.OFF, "", vault=True)
    settings = holdings.load_settings(catalog.get_meta)
    assert settings.folders == () and settings.calibre is None and settings.vault == tmp_path


async def test_library_tab_in_the_app(catalog, tmp_path, monkeypatch):
    from textual.widgets import Tabs

    from lectern.app import BookList, LecternApp, MainScreen, ReaderScreen
    from lectern.ui.settings import SettingsScreen

    folder = tmp_path / "Books"
    folder.mkdir()
    make_epub(folder / "tiny.epub")
    index = index_at(tmp_path)
    monkeypatch.setattr(holdings, "default_index", lambda: index)
    monkeypatch.setattr(holdings, "current_settings", lambda: holdings.Settings(folders=(folder,)))
    monkeypatch.setattr(starts, "first_page", lambda source, *args, **kwargs: starts.Start(sources.search(source, "")))
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(120, 30)) as pilot:
        app.action_library()
        screen = app.screen
        for _ in range(50):  # the tab waits a moment, then indexes in a thread
            await pilot.pause(0.1)
            if screen.query_one(BookList).books:
                break
        assert isinstance(screen, MainScreen) and screen.source == sources.LIBRARY
        assert screen.query_one("#sources", Tabs).active == sources.LIBRARY
        assert [book.title for book in screen.query_one(BookList).books] == ["The Tiny Book"], (screen.sub_title, app.screen_stack)
        screen.query_one(BookList).focus()
        await pilot.press("comma")
        await pilot.pause()
        assert isinstance(app.screen, SettingsScreen) and app.screen.section == "library"  # the one settings screen
        await pilot.press("escape")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause(1.0)
        assert isinstance(app.screen, ReaderScreen)
