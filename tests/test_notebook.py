from pathlib import Path

from lectern import notebook, notes
from lectern.annotations import Annotation
from lectern.catalog import Book
from lectern.terminal import TerminalPane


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
