import shutil
import sys

import pytest

from lectern import paths
from lectern.app import LecternApp, ReaderScreen
from lectern.bookview import BookView
from lectern.terminal import TerminalPane, key_bytes

TEXT = "Alpha beta gamma. Delta epsilon.\n\n" + "\n\n".join(f"Filler {i}." for i in range(60))


@pytest.mark.parametrize("key, character, expected", [
    ("a", "a", b"a"), ("A", "A", b"A"), ("colon", ":", b":"), ("enter", "\r", b"\r"), ("escape", "\x1b", b"\x1b"), ("ctrl+w", "\x17", b"\x17"),
    ("ctrl+q", None, b"\x11"), ("up", None, b"\x1b[A"), ("ctrl+right", None, b"\x1b[1;5C"), ("shift+tab", None, b"\x1b[Z"),
    ("alt+x", None, b"\x1bx"), ("backspace", "\x7f", b"\x7f"), ("é", "é", "é".encode()), ("space", " ", b" "), ("plus", "+", b"+"),
])
def test_keys(key, character, expected):
    assert key_bytes(key, character) == expected


def test_application_cursor_keys():
    assert key_bytes("up", None, application=True) == b"\x1bOA"


@pytest.mark.parametrize("key, expected", [("full_stop", b"."), ("comma", b","), ("exclamation_mark", b"!"), ("shift+question_mark", b"?")])
def test_punctuation_named_without_text_is_typed(key, expected):
    # kitty's keyboard protocol may send punctuation (dictation does) with no text
    assert key_bytes(key, None) == expected


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.delenv("VISUAL", raising=False)
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


def lines(pane):
    return [pane.render_line(y).text.rstrip() for y in range(pane.size.height)]


async def wait_for(pilot, condition, seconds=6.0):
    for _ in range(int(seconds / 0.1)):
        if condition():
            return True
        await pilot.pause(0.1)
    return False


async def reader(app, pilot):
    app.open_book(app.catalog.get(84))
    await pilot.pause(0.5)
    assert isinstance(app.screen, ReaderScreen)
    return app.screen.terminal


async def test_editor_runs_beside_the_text(app, tmp_path, monkeypatch):
    """A stand-in for an editor: echoes keys, appends to the file on s, ends on x."""
    script = tmp_path / "editor.py"
    script.write_text(
        "import sys,tty\ntty.setraw(0)\nprint('\\x1b[2J\\x1b[H\\x1b[31mEDIT\\x1b[0m', end='', flush=True)\n"
        "while True:\n c=sys.stdin.read(1)\n if c=='x': break\n if c=='s':\n"
        "  p=sys.argv[1]; t=open(p).read(); open(p,'w').write(t.replace('\\n%% lectern:end','\\nfrom the editor\\n%% lectern:end'))\n"
        " print(c, end='', flush=True)\n"
    )
    monkeypatch.setenv("EDITOR", f"{sys.executable} {script}")
    app.annotations.add(84, (0, 0), (0, 5), "Alpha")
    async with app.run_test(size=(120, 30)) as pilot:
        pane = await reader(app, pilot)
        view = app.screen.query_one(BookView)
        await pilot.press("e")
        assert await wait_for(pilot, lambda: "EDIT" in lines(pane)[0])
        assert pane.has_focus and view.display and view.size.width > 30  # the text is still there
        assert any(s.style.color and s.style.color.name == "#e06c75" for s in pane.render_line(0) if "EDIT" in s.text)
        await pilot.press("q", "space", "ctrl+t")  # no binding of the app may see these
        assert await wait_for(pilot, lambda: "EDITq" in lines(pane)[0])
        assert isinstance(app.screen, ReaderScreen)
        await pilot.press("s")  # "saves": the note arrives without leaving the editor
        assert await wait_for(pilot, lambda: app.annotations.list(84)[0].note == "from the editor")
        await pilot.press("alt+h")
        await pilot.pause(0.2)
        assert view.has_focus and pane.running
        await pilot.press("j", "e")
        await pilot.pause(0.2)
        assert pane.has_focus
        await pilot.press("x")
        assert await wait_for(pilot, lambda: not pane.running)
        await pilot.pause(0.2)
        assert not pane.has_class("visible") and view.has_focus


async def test_leaving_with_an_open_editor_asks_once(app, monkeypatch):
    monkeypatch.setenv("EDITOR", f"{sys.executable} -c 'import time; time.sleep(60)'")
    async with app.run_test(size=(120, 30)) as pilot:
        pane = await reader(app, pilot)
        await pilot.press("e")
        await wait_for(pilot, lambda: pane._process is not None)
        process = pane._process
        await pilot.press("alt+h")
        await pilot.pause(0.2)
        await pilot.press("q")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ReaderScreen)
        await pilot.press("q")
        await pilot.pause(1.0)
        assert not isinstance(app.screen, ReaderScreen) and process.poll() is not None


async def test_odd_output_is_not_shown(app):
    async with app.run_test(size=(120, 30)) as pilot:
        pane = await reader(app, pilot)
        for part in (b"\x1bP+q5463\x1b", b"\\A\x1b[>1u\x1b[?1", b"2h\x1b[>4;2m\x1b]11;?\x07B\x1b[2 q\x1b_Gi=1\x1b\\C\x1b[c"):
            pane.feed(part)
        assert pane._screen.display[0].rstrip() == "ABC"


@pytest.mark.skipif(not shutil.which("nvim"), reason="needs Neovim")
async def test_real_neovim(app, monkeypatch):
    monkeypatch.setenv("EDITOR", "nvim --clean")
    async with app.run_test(size=(120, 30)) as pilot:
        pane = await reader(app, pilot)
        await pilot.press("e")
        assert await wait_for(pilot, lambda: any("# Frankenstein" in line for line in lines(pane)))
        path = app.notes.find(app.catalog.get(84))
        for key in ("g", "g", "O"):
            await pilot.press(key)
        await pilot.press("escape", "G", "o")
        await pilot.press("m", "i", "n", "e", "escape", "colon", "w", "q", "enter")
        assert await wait_for(pilot, lambda: not pane.running)
        assert path.read_text().rstrip().endswith("mine")
