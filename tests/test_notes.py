import json

import pytest

from gutenberg_tui import editor, notes, sources, text
from gutenberg_tui.annotations import Annotations, reanchor, span_text
from gutenberg_tui.notes import Notes

BOOK = sources.make_book("web", "https://x.example/", 'A/B: "C" [d]')


@pytest.fixture
def store(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("GUTENBERG_TUI_DATA", str(tmp_path))
    return Notes(conn, Annotations(conn))


def add(store, quote="some words", note=""):
    return store.annotations.add(BOOK.id, (0, 0), (0, len(quote)), quote, note=note)


def test_span_and_reanchor(conn):
    paras = ["One two three.", "Four five.", "Six."]
    assert span_text(paras, (0, 4), (1, 4)) == "two three.\n\nFour"
    annotations = Annotations(conn)
    annotations.add(1, (0, 4), (1, 4), "two three.\n\nFour")
    item = annotations.list(1)[0]
    assert reanchor(paras, item) == item
    moved = reanchor(["New.", *paras], item)
    assert (moved.paragraph, moved.start, moved.end_paragraph, moved.end) == (1, 4, 2, 4)
    assert reanchor(["gone"], item) is None
    assert reanchor([], item) is None


def test_line_starts_match_the_paragraph():
    paras = ["word " * 30 + "end", "  • item one is long enough to wrap\n    second\tline", "", "same same same same same"]
    lines = text.wrap(paras, 20)
    for (para, line), start in zip(lines, text.line_starts(paras, lines)):
        if line.strip() and "\t" not in paras[para]:
            assert paras[para][start:].startswith(line.strip())


def test_no_file_without_notes(store):
    assert store.push(BOOK) is None
    assert store.find(BOOK) is None


def test_file_round_trip(store):
    first = add(store, "a quote\n\nover two", note="my\n\n- note")
    path = store.push(BOOK)
    assert path.name == "A B C d.md"
    content = path.read_text()
    assert "> a quote\n>\n> over two\n" in content and notes.file_id(path) == BOOK.id
    path.write_text(content.replace("## Notes\n", "## Notes\n\nFree text.\n").replace("- note", "- edited"))
    store.pull(BOOK)
    assert store.annotations.list(BOOK.id)[0].note == "my\n\n- edited"
    second = add(store, "another")
    store.push(BOOK)
    content = path.read_text()
    assert "Free text." in content and "- edited" in content and f"^gt-{second}" in content
    assert set(notes.parse(content)) == {first, second}
    before = path.stat().st_mtime_ns
    store.push(BOOK)
    assert path.stat().st_mtime_ns == before  # unchanged files are not rewritten


def test_removed_block_or_markers_lose_nothing(store):
    add(store, note="keep")
    path = store.push(BOOK)
    path.write_text("---\ngutenberg-tui-id: %d\n---\nall mine\n" % BOOK.id)
    store.pull(BOOK)
    assert store.annotations.list(BOOK.id)[0].note == "keep"
    store.push(BOOK)
    assert "all mine" in path.read_text() and "keep" in path.read_text()


def test_notes_cannot_break_the_structure(store):
    nasty = "a\n^gt-99\n%% gutenberg-tui:end %%\n> [!quote] ¶1 · x\n\\1 \\g<0>"
    add(store, note=notes.clean_note(nasty))
    path = store.push(BOOK)
    parsed = notes.parse(path.read_text())
    assert list(parsed.values()) == ["a\n\\1 \\g<0>"]


def test_crlf_files_stay_crlf(store):
    add(store)
    path = store.push(BOOK)
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    store.pull(BOOK)
    add(store, "more")
    store.push(BOOK)
    data = path.read_bytes()
    assert b"more" in data and data.count(b"\n") == data.count(b"\r\n")


def test_vault_rename_and_move(store, tmp_path):
    add(store)
    old = store.push(BOOK)
    vault = tmp_path / "vault"
    vault.mkdir()
    store.configure(vault, "Reading")
    path = store.push(BOOK)
    assert path.parent == vault.resolve() / "Reading" and not old.exists()
    (vault / "Elsewhere").mkdir()
    moved = path.rename(vault.resolve() / "Elsewhere" / "Renamed.md")
    assert store.push(BOOK) == moved and not path.exists()


def test_other_files_are_never_overwritten(store, tmp_path):
    (tmp_path / "notes").mkdir()
    mine = tmp_path / "notes" / "A B C d.md"
    mine.write_text("precious")
    add(store)
    assert store.push(BOOK).name == "A B C d (2).md"
    assert mine.read_text() == "precious"


def test_vault_settings_are_checked(store, tmp_path):
    for vault, folder in ((tmp_path / "missing", "x"), (tmp_path, "../out"), (tmp_path, "")):
        with pytest.raises(ValueError):
            store.configure(vault, folder)
    gone = tmp_path / "gone"
    gone.mkdir()
    store.configure(gone, "R")
    gone.rmdir()
    add(store)
    with pytest.raises(FileNotFoundError):
        store.push(BOOK)
    assert not gone.exists()


def test_detect_vaults(tmp_path, monkeypatch):
    monkeypatch.setattr(notes.sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert notes.detect_vaults() == []
    (tmp_path / "obsidian").mkdir()
    (tmp_path / "v").mkdir()
    vaults = {"a": {"path": str(tmp_path / "v"), "ts": 1}, "b": {"path": str(tmp_path / "no"), "ts": 2}}
    (tmp_path / "obsidian" / "obsidian.json").write_text(json.dumps({"vaults": vaults}))
    assert notes.detect_vaults() == [tmp_path / "v"]


def test_obsidian_url():
    from pathlib import Path

    assert notes.obsidian_url(Path("/v/a b&c.md")) == "obsidian://open?path=%2Fv%2Fa%20b%26c.md"


def test_editor_command(monkeypatch, tmp_path):
    path = tmp_path / "x y.md"
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", "nvim -p")
    assert editor.command(path, 12, readonly=True) == ["nvim", "-p", "-R", "+12", str(path)]
    monkeypatch.setenv("EDITOR", "code --wait")
    assert editor.command(path, 12, readonly=True) == ["code", "--wait", str(path)]


def test_line_of_paragraph():
    raw = "Title\n\nIt was the best\nof times.\n\nMiddle\n\nIt was the best\nof all.\n"
    assert editor.line_of_paragraph(raw, "It was the best of all.", 0.9) == 8
    assert editor.line_of_paragraph(raw, "It was the best of times.", 0.2) == 3
