import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lectern import notebook, notes, zoterofiles
from lectern.annotations import Annotation
from lectern.catalog import Book
from lectern.terminal import TerminalPane


@pytest.fixture(autouse=True)
def no_real_zotero(tmp_path, monkeypatch):
    """The developer's own settings and Zotero library stay out of the tests."""
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(zoterofiles, "default_directory", lambda: tmp_path / "no-zotero")
    zoterofiles._cached.clear()


def _item(id_, paragraph, quote, note=""):
    return Annotation(id=id_, book_id=1, paragraph=paragraph, start=0, end_paragraph=paragraph, end=5,
                      quote=quote, colour="yellow", note=note, created_at="2026-12-05T10:00:00")


def test_annotation_at_finds_the_quote_around_a_line():
    content = notes.update("# Title\n\nmine\n", [_item(3, 0, "first quote", "a note"), _item(7, 4, "second\nquote")])
    lines = content.split("\n")
    first = lines.index("> first quote") + 1
    note = lines.index("a note") + 1
    second = lines.index("> second") + 1
    assert notes.annotation_at(content, first) == 3
    assert notes.annotation_at(content, note) == 3
    assert notes.annotation_at(content, second) == 7
    assert notes.annotation_at(content, second + 1) == 7
    assert notes.annotation_at(content, 1) is None  # outside the markers
    assert notes.annotation_at(content, len(lines)) is None


def test_quote_block_and_link(tmp_path: Path):
    vault = tmp_path / "vault"
    target = vault / "Reading" / "Emma.md"
    assert notebook.link(target, vault, "gt-4", "Emma") == "[[Reading/Emma#^gt-4|Emma]]"
    assert notebook.link(target, None, "gt-4", "Emma") == "Emma"
    assert notebook.quote_block("one\ntwo", "[[x]]", 2, "austen1815emma") == [
        "", "> one", "> two", "> — [[x]], ¶3 [@austen1815emma]",
    ]


def test_cite_adds_each_text_once(tmp_path: Path):
    book = Book(id=158, title="Emma", authors="Austen, Jane, 1775-1817", language="en", subjects="", bookshelves="", issued="2004-01-01")
    key = notebook.cite(tmp_path, book)
    assert notebook.cite(tmp_path, book) == key
    content = (tmp_path / notebook.BIB).read_text()
    assert content.count("@book{") == 1 and "% lectern-id: 158" in content
    other = Book(id=-3, title="Emma", authors="Austen, Jane", language="en", subjects="", bookshelves="", issued="2004", source="archive", key="emma")
    assert notebook.cite(tmp_path, other) != key


def test_create_and_append(tmp_path: Path):
    path = notebook.create(tmp_path, "Theories of learning")
    assert path.name == "Theories of learning.md" and "# Theories of learning" in path.read_text()
    assert notebook.create(tmp_path, "Theories of learning") == path
    notebook.append(path, ["", "> quoted"])
    assert path.read_text().endswith("\n\n> quoted\n")
    assert notebook.listing(tmp_path) == [path]


def _pane():
    pane = TerminalPane()
    sent, left = [], []
    pane.write = sent.append
    pane.post_message = left.append
    return pane, sent, left


def test_ctrl_w_h_and_alt_h_leave_the_editor():
    for keys in (["ctrl+w", "h"], ["ctrl+w", "backspace"], ["alt+h"]):
        pane, sent, left = _pane()
        for key in keys:
            pane.press(key, None)
        assert sent == [] and len(left) == 1
    pane, sent, left = _pane()
    pane.press("unknown", "˙")
    assert left


def test_other_window_commands_pass_through():
    pane, sent, left = _pane()
    pane.press("ctrl+w", None)
    pane.press("l", "l")
    assert sent == [b"\x17", b"l"] and not left


def test_neovim_is_asked_without_our_terminal(tmp_path: Path, monkeypatch):
    """A Neovim client given the app's stdin makes it non-blocking, and the app's input crashes."""
    import subprocess

    from lectern import editor

    server = tmp_path / "s.sock"
    server.touch()
    seen = {}

    def run(words, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(words, 0, "3\n", "")

    monkeypatch.setattr(editor.shutil, "which", lambda name: "/usr/bin/nvim")
    monkeypatch.setattr(editor.subprocess, "run", run)
    assert editor.cursor_line(server, tmp_path / "n.md") == 3
    assert seen["stdin"] is subprocess.DEVNULL


def test_rabbit_holes_list_their_notes(tmp_path: Path):
    vault = tmp_path
    folder = vault / "Notebook"
    folder.mkdir()
    loose = notebook.create(folder, "Older note")
    hole = notebook.create_hole(folder, "Recursive self-improvement", vault)
    assert notebook.index(hole).name == "Recursive self-improvement.md"
    second = notebook.create(folder, "Seed AI", hole, vault)
    first = notebook.create(folder, "Goedel machines", hole, vault)
    assert "bibliography: ../references.bib" in first.read_text()
    assert 'rabbit-hole: "[[Recursive self-improvement]]"' in first.read_text()
    index = notebook.index(hole).read_text()
    goedel = index.index("[[Notebook/Recursive self-improvement/Goedel machines|Goedel machines]]")
    assert goedel < index.index("|Seed AI]]")
    # the user's own words in the index stay
    notebook.index(hole).write_text(index.replace("What this rabbit hole is about:", "Mine."))
    (hole / "Made in Obsidian.md").write_text("# x\n")
    notebook.refresh_index(hole, vault)
    index = notebook.index(hole).read_text()
    assert "Mine." in index and "|Made in Obsidian]]" in index and index.count("|Seed AI]]") == 1
    assert notebook.holes(folder) == [hole]
    assert notebook.loose(folder) == [loose]
    assert set(notebook.notes_in(hole)) == {first, second, hole / "Made in Obsidian.md"}
    assert notebook.hole_of(folder, first) == hole and notebook.hole_of(folder, loose) is None
    assert notebook.topics(folder)[0] == "Recursive self-improvement"


def test_an_indented_marker_still_finds_the_list(tmp_path: Path):
    """Editors indent the end marker under the last list item; the list is rewritten, not added again."""
    hole = notebook.create_hole(tmp_path, "Burrows")
    (hole / "One.md").write_text("# One\n")
    notebook.refresh_index(hole)
    index = notebook.index(hole)
    index.write_text(index.read_text().replace(f"\n{notebook.INDEX_END}", f"\n  {notebook.INDEX_END}"))
    (hole / "Two.md").write_text("# Two\n")
    notebook.refresh_index(hole)
    content = index.read_text()
    assert content.count("## Notes") == 1 and content.count(notebook.INDEX_BEGIN) == 1 and "|Two]]" in content


# -- citation keys from Zotero -------------------------------------------------

FIELDS = {1: "title", 2: "url", 3: "DOI", 4: "ISBN", 5: "extra", 6: "archiveID", 7: "citationKey"}


def make_zotero(directory: Path, items: list[tuple], deleted=(), bbt: list[tuple] | None = None) -> Path:
    """A zotero.sqlite with only what citation keys are read from.

    items: (itemID, libraryID, key, typeName, {fieldName: value}); bbt: (libraryID, itemKey, citationKey).
    """
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "zotero.sqlite")) as conn:
        conn.executescript("""
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, itemTypeID INT, libraryID INT, key TEXT);
            CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
            CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
            CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value UNIQUE);
            CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
            CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
        """)
        conn.executemany("INSERT INTO fields VALUES (?, ?)", FIELDS.items())
        types = {"journalArticle": 1, "preprint": 2, "book": 3, "attachment": 14}
        conn.executemany("INSERT INTO itemTypes VALUES (?, ?)", [(n, t) for t, n in types.items()])
        field_ids = {name: id_ for id_, name in FIELDS.items()}
        for item_id, library, key, kind, values in items:
            conn.execute("INSERT INTO items VALUES (?, ?, ?, ?)", (item_id, types[kind], library, key))
            for name, value in values.items():
                conn.execute("INSERT OR IGNORE INTO itemDataValues (value) VALUES (?)", (value,))
                (value_id,) = conn.execute("SELECT valueID FROM itemDataValues WHERE value = ?", (value,)).fetchone()
                conn.execute("INSERT INTO itemData VALUES (?, ?, ?)", (item_id, field_ids[name], value_id))
        conn.executemany("INSERT INTO deletedItems VALUES (?)", [(i,) for i in deleted])
        conn.commit()
    if bbt is not None:
        with closing(sqlite3.connect(directory / "better-bibtex.sqlite")) as conn:
            conn.execute("CREATE TABLE citationkey (itemID INT, itemKey TEXT, libraryID INT, citationKey TEXT, pinned INT)")
            conn.executemany("INSERT INTO citationkey VALUES (0, ?, ?, ?, 0)", [(k, lib, c) for lib, k, c in bbt])
            conn.commit()
    return directory


LIBRARY = [
    (1, 1, "VASWANI", "preprint", {"title": "Attention", "url": "http://arxiv.org/abs/1706.03762", "extra": "arXiv:1706.03762 [cs]", "citationKey": "vaswaniAttentionAllYou2017"}),
    (2, 1, "BRONSTEI", "journalArticle", {"DOI": "10.1109/MSP.2017.2693418", "citationKey": "bronsteinGeometricDeep2017"}),
    (3, 1, "KNUTHTAO", "book", {"ISBN": "0-201-03801-3 9780201038040", "citationKey": "knuthArtComputer1968"}),
    (4, 1, "BLOGPOST", "journalArticle", {"url": "https://www.example.org/post/", "citationKey": "doeBlogPost2020"}),
    (5, 1, "NOKEYYET", "journalArticle", {"DOI": "10.1000/nokey"}),
    (6, 1, "SNAPSHOT", "attachment", {"url": "https://example.com/page", "citationKey": "attachmentKey"}),
    (7, 1, "BINNED00", "journalArticle", {"DOI": "10.1000/binned", "citationKey": "binnedKey2020"}),
    (8, 2, "GROUPDUP", "journalArticle", {"DOI": "10.1109/msp.2017.2693418", "citationKey": "groupCopy2017"}),
]


def test_citation_keys_by_identifier(tmp_path: Path):
    keys = zoterofiles.citation_keys(make_zotero(tmp_path / "Zotero", LIBRARY, deleted=[7]))
    assert keys["arxiv:1706.03762"] == keys["url:arxiv.org/abs/1706.03762"] == "vaswaniAttentionAllYou2017"
    assert keys["doi:10.1109/msp.2017.2693418"] == "bronsteinGeometricDeep2017"  # the user's library before a group's
    assert keys["isbn:9780201038019"] == keys["isbn:9780201038040"] == "knuthArtComputer1968"
    assert keys["url:example.org/post"] == "doeBlogPost2020"
    assert keys["item:1/BLOGPOST"] == "doeBlogPost2020" and keys["item:2/GROUPDUP"] == "groupCopy2017"
    assert "doi:10.1000/nokey" not in keys  # no key in Zotero: lectern makes one
    assert "url:example.com/page" not in keys and "doi:10.1000/binned" not in keys


def test_better_bibtex_keys_come_first(tmp_path: Path):
    directory = make_zotero(tmp_path / "Zotero", LIBRARY, bbt=[(1, "VASWANI", "vaswani2017"), (1, "NOKEYYET", "smith2020")])
    keys = zoterofiles.citation_keys(directory)
    assert keys["arxiv:1706.03762"] == "vaswani2017"
    assert keys["doi:10.1000/nokey"] == "smith2020"
    assert keys["doi:10.1109/msp.2017.2693418"] == "bronsteinGeometricDeep2017"  # not in BBT: Zotero's own field


def test_citation_keys_are_cached_until_zotero_changes(tmp_path: Path, monkeypatch):
    directory = make_zotero(tmp_path / "Zotero", LIBRARY)
    cache = tmp_path / "keys.json"
    built = []
    real = zoterofiles.citation_keys
    monkeypatch.setattr(zoterofiles, "citation_keys", lambda d: built.append(d) or real(d))
    assert zoterofiles.citation_key(directory, ["doi:10.1000/none", "arxiv:1706.03762"], cache) == "vaswaniAttentionAllYou2017"
    assert zoterofiles.citation_key(directory, ["url:example.org/post"], cache) == "doeBlogPost2020"
    zoterofiles._cached.clear()
    assert zoterofiles.citation_key(directory, ["url:example.org/post"], cache) == "doeBlogPost2020"  # from disk
    assert len(built) == 1
    with closing(sqlite3.connect(directory / "zotero.sqlite")) as conn:
        conn.execute("UPDATE itemDataValues SET value = 'renamed2020' WHERE value = 'doeBlogPost2020'")
        conn.commit()
    database = directory / "zotero.sqlite"
    os.utime(database, ns=(database.stat().st_atime_ns, database.stat().st_mtime_ns + 10**9))
    assert zoterofiles.citation_key(directory, ["url:example.org/post"], cache) == "renamed2020"
    assert len(built) == 2


def test_quoting_a_zotero_text_uses_its_key_and_leaves_references_bib_alone(tmp_path: Path):
    directory = make_zotero(tmp_path / "Zotero", LIBRARY, bbt=[(1, "BLOGPOST", "doe2020blog")])
    folder = tmp_path / "Notebook"
    folder.mkdir()
    paper = Book(id=-5, title="Attention", authors="", language="en", subjects="", bookshelves="", issued="2017", source="arxiv", key="1706.03762v5")
    assert notebook.cite(folder, paper, zotero=directory) == "vaswaniAttentionAllYou2017"
    article = Book(id=-6, title="GDL", authors="", language="", subjects="", bookshelves="", issued="", source="openalex", key="10.1109/MSP.2017.2693418")
    assert notebook.cite(folder, article, zotero=directory) == "bronsteinGeometricDeep2017"
    page = Book(id=-7, title="Post", authors="", language="", subjects="", bookshelves="", issued="", source="web", key="http://example.org/post")
    assert notebook.cite(folder, page, zotero=directory) == "doe2020blog"
    held = Book(id=-8, title="Blog", authors="", language="", subjects="", bookshelves="", issued="", source="library", key="zotero:BLOGPOST")
    assert notebook.cite(folder, held, zotero=directory) == "doe2020blog"
    assert not (folder / notebook.BIB).exists()
    emma = Book(id=158, title="Emma", authors="Austen, Jane", language="en", subjects="", bookshelves="", issued="2004")
    assert notebook.cite(folder, emma, zotero=directory) == "austen2004emma"
    assert "% lectern-id: 158" in (folder / notebook.BIB).read_text()


def test_cite_follows_the_zotero_setting(tmp_path: Path, monkeypatch):
    directory = make_zotero(tmp_path / "Zotero", LIBRARY)
    paper = Book(id=-5, title="Attention", authors="", language="en", subjects="", bookshelves="", issued="2017", source="arxiv", key="1706.03762")
    monkeypatch.setattr(notebook, "_settings", lambda *keys: {"library_zotero": str(directory)})
    assert notebook.cite(tmp_path, paper) == "vaswaniAttentionAllYou2017"
    assert (tmp_path / "data" / zoterofiles.CACHE_NAME).exists()
    monkeypatch.setattr(notebook, "_settings", lambda *keys: {"library_zotero": "off"})
    assert notebook.cite(tmp_path, paper) == "arxiv2017attention"  # lectern's own


def test_new_notes_cite_the_users_own_bibliography(tmp_path: Path):
    hole = notebook.create_hole(tmp_path, "Attention")
    path = notebook.create(tmp_path, "Transformers", hole, bibliography="/Users/me/My Library.bib")
    assert 'bibliography: ["/Users/me/My Library.bib", "../references.bib"]' in path.read_text()
    loose = notebook.create(tmp_path, "Loose")
    assert "bibliography: references.bib\n" in loose.read_text()


def test_bibliography_file_setting(tmp_path: Path):
    with closing(sqlite3.connect(notebook.paths.db_path())) as conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO meta VALUES ('bibliography_file', '~/Zotero/My Library.bib')")
        conn.commit()
    assert notebook.bibliography_file() == str(Path.home() / "Zotero" / "My Library.bib")
    path = notebook.create(tmp_path, "Notes")
    assert f'bibliography: ["{Path.home()}/Zotero/My Library.bib", "references.bib"]' in path.read_text()


def test_terminal_pane_copies_what_the_mouse_selects():
    pane = TerminalPane()
    pane.feed(b"hello world\r\nsecond line")
    pane._selected = ((6, 0), (5, 1))  # from "world" to "second"
    assert pane.selected_text() == "world\nsecond"
    pane._selected = ((5, 1), (0, 0))  # dragged backwards
    assert pane.selected_text() == "hello world\nsecond"


async def test_a_long_paste_reaches_the_program_whole(tmp_path):
    """A paste bigger than the terminal's buffer used to lose its end, and the editor then took esc as text."""
    import sys

    from textual.app import App

    received = tmp_path / "received"
    child = (
        "import os, sys, tty; tty.setraw(0); data = b''\n"
        "while not data.endswith(b'\\x1b[201~'):\n"
        "    data += os.read(0, 65536)\n"
        f"open({str(received)!r}, 'wb').write(data)\n"
    )

    class Pane(App):
        def compose(self):
            yield TerminalPane()

    app = Pane()
    async with app.run_test(size=(80, 24)) as pilot:
        pane = app.query_one(TerminalPane)
        pane.run([sys.executable, "-c", child])
        await pilot.pause(0.5)
        text = "a mirror is a wave reflector. " * 1700  # about 50 kB
        pane.write(f"\x1b[200~{text}\x1b[201~".encode())
        for _ in range(100):
            if received.exists():
                break
            await pilot.pause(0.05)
        assert received.read_bytes() == f"\x1b[200~{text}\x1b[201~".encode()
