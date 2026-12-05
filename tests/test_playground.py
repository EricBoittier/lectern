import json
import subprocess
import sys
import time

import pytest

from lectern import playground, runner
from lectern.playground import KINDS, Location


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path / "data"))


# -- projects and templates -------------------------------------------------------


def test_root_is_in_the_vault_or_the_data_directory(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    assert playground.root(vault) == vault / "Playground"
    assert playground.root(None) == tmp_path / "data" / "playground"
    assert playground.root(vault, "Code/Scratch") == vault / "Code" / "Scratch"


def test_templates_make_projects_of_their_kind(tmp_path):
    for template in playground.TEMPLATES.values():
        project = playground.create(tmp_path, template.label, template)
        assert project.kind.id == template.kind
        assert project.entry.is_file()
        assert playground.project(project.folder).kind == project.kind
    rust = playground.create(tmp_path, "Rust: hello", "rust")
    assert rust.name == "rust-hello-2"
    assert 'name = "rust_hello_2"' in (rust.folder / "Cargo.toml").read_text()
    assert {p.name for p in playground.projects(tmp_path)} >= {"rust-hello", "typescript-svg-chart"}


def test_sources_leave_out_builds_and_outputs(tmp_path):
    project = playground.create(tmp_path, "x", "rust-svg")
    (project.folder / "target" / "debug").mkdir(parents=True)
    (project.folder / "target" / "debug" / "x").write_text("binary")
    (project.folder / "out.svg").write_text("<svg/>")
    (project.folder / ".render").mkdir()
    (project.folder / ".render" / "page-1.png").write_text("")
    names = {path.relative_to(project.folder).as_posix() for path in playground.sources(project.folder)}
    assert names == {"Cargo.toml", "src/main.rs"}


def test_commands_and_missing_tools(tmp_path, monkeypatch):
    ts = playground.create(tmp_path, "t", "ts")
    monkeypatch.setattr(playground, "_version", lambda tool: (26, 1))
    assert playground.command(ts) == ["node", "main.ts"]
    monkeypatch.setattr(playground, "_version", lambda tool: (22, 12))
    assert playground.command(ts)[:2] == ["node", "--experimental-strip-types"]
    monkeypatch.setattr(playground, "_version", lambda tool: (20, 1))
    monkeypatch.setattr(playground.shutil, "which", lambda name: f"/bin/{name}")
    assert "cannot run TypeScript" in playground.missing(KINDS["typescript"])
    monkeypatch.setattr(playground.shutil, "which", lambda name: None)
    assert "cargo was not found" in playground.missing(KINDS["rust"])
    assert "rustup" in playground.missing(KINDS["rust"])
    assert playground.missing(KINDS["markdown"]) is None
    assert playground.missing(KINDS["python"]) is None
    rust = playground.create(tmp_path, "r", "rust")
    assert "--message-format=json-diagnostic-rendered-ansi" in playground.command(rust)
    env = playground.environment(rust, dark=False)
    assert env["PLAYGROUND_THEME"] == "light" and "playground-target" in env["CARGO_TARGET_DIR"]
    typst = playground.create(tmp_path, "d", "typst")
    assert playground.command(typst)[-1] == ".render/page-{0p}.png"


# -- reading output --------------------------------------------------------------------


def test_locations_in_output(tmp_path):
    project = playground.create(tmp_path, "p", "ts")
    folder = project.folder
    entry = (folder / "main.ts").resolve()
    node = f"    at Object.<anonymous> (file://{entry}:2:1)"
    assert playground.location(node, folder) == Location(entry, 2, 1)
    assert playground.location(f"file://{entry}:7", folder) == Location(entry, 7, 0)
    assert playground.location("    at Module._compile (node:internal/modules/cjs/loader:1968:14)", folder) is None
    assert playground.location('  File "/usr/lib/python3/json/__init__.py", line 3', folder) is None
    assert playground.location(f'  File "{entry}", line 4, in <module>', folder) == Location(entry, 4, 0)
    assert playground.location("\x1b[31m  ┌─ main.ts:3:8\x1b[0m", folder) == Location(entry, 3, 8)
    assert playground.tsc_location("main.ts(5,9): error TS2322: Type 'string' is not assignable", folder) == Location(entry, 5, 9)
    assert playground.tsc_noise("main.ts(1,1): error TS2580: Cannot find name 'process'")


def test_cargo_json_messages(tmp_path):
    project = playground.create(tmp_path, "r", "rust")
    error = {
        "reason": "compiler-message",
        "message": {
            "level": "error", "message": "cannot find value `y`", "rendered": "\x1b[31merror[E0425]\x1b[0m: cannot find value `y`\n",
            "spans": [{"file_name": "src/main.rs", "line_start": 2, "column_start": 20, "is_primary": True}],
        },
    }
    found = playground.cargo_message(json.dumps(error), project.folder)
    assert found.level == "error" and found.where == Location((project.folder / "src/main.rs").resolve(), 2, 20)
    assert playground.cargo_message('{"reason":"build-finished","success":false}', project.folder) is None
    assert playground.cargo_message("Hello from Rust!", project.folder) == "Hello from Rust!"
    aborting = {"reason": "compiler-message", "message": {"level": "error", "rendered": "error: aborting due to 1 previous error", "spans": []}}
    assert playground.cargo_message(json.dumps(aborting), project.folder) is None


def test_summary_line():
    assert playground.summary(True, 0.84, 0, 2) == "✓ ran 0.8 s · 0 errors · 2 warnings"
    assert playground.summary(False, 3.0, 1, 1, "built and ran", "exit 101") == "✗ built and ran 3.0 s · 1 error · 1 warning · exit 101"


# -- renders -------------------------------------------------------------------------------


SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><rect width="40" height="20" fill="red"/></svg>'


def test_svg_printed_or_written_is_found(tmp_path):
    project = playground.create(tmp_path, "p", "ts")
    since = time.time()
    text, found = playground.renders(project, f"before\n{SVG}\nafter\n", since)
    assert "before" in text and "after" in text and "<svg" not in text
    assert [r.kind for r in found] == ["svg"] and found[0].path.read_text() == SVG
    (project.folder / "out.png").write_bytes(b"")
    _, found = playground.renders(project, "no pictures", since)
    assert [r.path.name for r in found] == ["out.png"]
    _, found = playground.renders(project, "no pictures", since + 3600)  # an old out.png
    assert found == []


def test_pictures_for_kitty_and_for_any_terminal(tmp_path):
    from lectern import pictures

    path = tmp_path / "a.svg"
    path.write_text(SVG)
    picture = pictures.picture(path, (10, 20), 30)
    assert 1 <= picture.columns <= 30 and picture.rows >= 1 and picture.path.exists()
    cells = pictures.half_blocks(path, 20)
    assert len(cells[0]) == 20 and cells[0][0].text == "▀"
    assert cells[0][0].style.color.triplet == (255, 0, 0)


def test_markdown_keeps_formulas():
    paras, formulas = playground.markdown(playground.TEMPLATES["markdown"].files["doc.md"])
    assert any("NOTES WITH FORMULAS" in para for para in paras)
    assert len(formulas) == 2 and any("\\sqrt{\\pi}" in tex for tex in formulas.values())
    assert any("π" in para and "=" in para for para in paras)  # the inline one, as text
    assert any("Math.PI" in para for para in paras)


# -- "try this" -------------------------------------------------------------------------------


def test_snippet_nearest_the_top():
    paras = ["Intro", "  fn first() {}", "Text", "  let x = 1;", "", "  println!(\"{x}\");", "More"]
    assert playground.snippet(paras, 0) == "fn first() {}\n"
    assert playground.snippet(paras, 2) == 'let x = 1;\n\nprintln!("{x}");\n'
    assert playground.snippet(paras, 6) == 'let x = 1;\n\nprintln!("{x}");\n'  # the last one before
    assert playground.snippet(["no code"], 0) is None


def test_language_guess_and_preparing():
    assert playground.guess_language("anything", "Rust · The Rust Programming Language") == "rust"
    assert playground.guess_language("let s: string = 'a';", "") == "typescript"
    assert playground.guess_language("const a = [1].map(x => x);") == "javascript"
    assert playground.guess_language("def f(x):\n    return x\nprint(f(1))") == "python"
    assert playground.guess_language('let mut v = Vec::new();\nprintln!("{:?}", v);') == "rust"
    wrapped = playground.prepare('let v = vec![1];\nprintln!("{:?}", v);', "rust")
    assert wrapped.startswith("fn main() {\n    let v")
    assert playground.prepare("struct A;\n", "rust").endswith("fn main() {\n}\n")
    assert playground.prepare(">>> print(1)\n", "python") == "print(1)\n"


# -- running ------------------------------------------------------------------------------------


def _run(words, cwd, timeout=10.0, limit=1_000_000):
    out, done = [], []
    run = runner.Run(words, cwd, out.append, lambda code, late: done.append((code, late)), timeout=timeout, limit=limit).start()
    run.wait(15)
    return "".join(out), done


def test_runner_streams_output_and_exit_code(tmp_path):
    text, done = _run([sys.executable, "-c", "import sys; print('hi'); sys.exit(3)"], tmp_path)
    assert text == "hi\n" and done == [(3, False)]


def test_runner_stdin_is_not_the_terminal(tmp_path):
    text, done = _run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], tmp_path)
    assert text.strip() == "''" and done == [(0, False)]


def test_runner_times_out_and_caps_output(tmp_path):
    started = time.monotonic()
    text, done = _run([sys.executable, "-c", "import time; print('a', flush=True); time.sleep(30)"], tmp_path, timeout=0.5)
    assert done[0][1] is True and time.monotonic() - started < 5 and "a" in text
    text, _ = _run([sys.executable, "-c", "print('x' * 5000)"], tmp_path, limit=100)
    assert text.startswith("x" * 100) and "cut at 100" in text


def test_runner_stop_ends_the_process_group(tmp_path):
    out, done = [], []
    run = runner.Run(
        [sys.executable, "-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); time.sleep(30)"],
        tmp_path, out.append, lambda code, late: done.append(code),
    ).start()
    time.sleep(0.5)
    run.stop()
    run.wait(5)
    assert done == [None] and not run.running


def test_runner_reports_a_missing_program(tmp_path):
    text, done = _run(["no-such-program-here"], tmp_path)
    assert "Could not start" in text and done == [(None, False)]


def test_runner_is_given_the_command(monkeypatch, tmp_path):
    seen = {}

    class Fake:
        def __init__(self, words, **kwargs):
            seen.update(kwargs, words=words)
            import io

            self.stdout = io.BytesIO(b"fake output\n")
            self.pid = 0

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(runner.subprocess, "Popen", Fake)
    project = playground.create(tmp_path, "p", "rust")
    text, done = _run(playground.command(project), project.folder)
    assert text == "fake output\n" and done == [(0, False)]
    assert seen["stdin"] is subprocess.DEVNULL and seen["start_new_session"] and seen["words"][:2] == ["cargo", "run"]


# -- the screen ---------------------------------------------------------------------------------


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import starts
    from lectern.app import LecternApp

    monkeypatch.setattr(starts, "first_page", lambda source, *args, **kwargs: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setenv("EDITOR", "tail -f")  # stays running, like an editor
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("LECTERN_GRAPHICS", "cells")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def _until(pilot, condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        await pilot.pause(0.1)
        if condition():
            return True
    return False


async def test_playground_runs_on_save_and_walks_errors(app, monkeypatch):
    from lectern.playgroundscreen import PlaygroundScreen

    async with app.run_test(size=(120, 36)) as pilot:
        app.action_playground_new()
        await pilot.pause(0.3)
        await pilot.press(*"Python: hello")
        await pilot.pause(0.4)
        await pilot.press("enter")
        await pilot.pause(0.3)
        screen = app.screen
        assert isinstance(screen, PlaygroundScreen) and screen.terminal.running
        assert await _until(pilot, lambda: "the" in screen.output.text())
        assert "✓ ran" in str(screen.query_one("#play-status").render())

        jumps = []
        monkeypatch.setattr("lectern.editor.goto_position", lambda server, path, line, column=0: jumps.append((path.name, line)) or True)
        screen.project.entry.write_text("print('ok')\nraise ValueError('boom')\n")
        assert await _until(pilot, lambda: "boom" in screen.output.text())
        assert await _until(pilot, lambda: "✗" in str(screen.query_one("#play-status").render()))
        await pilot.press("alt+h")  # from the editor to the output
        assert screen.output.has_focus
        await pilot.press("right_square_bracket", "e")
        assert jumps == [("main.py", 2)]
        assert screen.terminal.has_focus

        await pilot.press("alt+h", "q")
        assert not isinstance(app.screen, PlaygroundScreen)
        app.action_playground()  # back, the editor still running
        await pilot.pause(0.2)
        assert app.screen is screen and screen.terminal.running


async def test_svg_from_a_program_is_drawn(app):
    from lectern.playgroundscreen import PlaygroundScreen

    async with app.run_test(size=(120, 36)) as pilot:
        base = app._playground_root()
        project = playground.create(base, "draw", "python", f"print('drawing')\nprint('''{SVG}''')\n")
        app.open_playground(project)
        await pilot.pause(0.3)
        screen = app.screen
        assert isinstance(screen, PlaygroundScreen)
        assert await _until(pilot, lambda: any(entry.cells for entry in screen.output.entries))
        assert "drawing" in screen.output.text() and "<svg" not in screen.output.text()


async def test_try_this_waits_for_r(app):
    async with app.run_test(size=(120, 36)) as pilot:
        project = app.try_in_playground("print('tried')", "Python · docs", "str.split")
        await pilot.pause(0.6)
        screen = app.screen
        assert project.kind.id == "python" and project.name.startswith("try-str-split")
        assert "tried" not in screen.output.text() and "Not run yet" in screen.output.text()
        screen.action_run()
        assert await _until(pilot, lambda: "tried" in screen.output.text())


async def test_markdown_renders_without_running(app):
    async with app.run_test(size=(120, 36)) as pilot:
        project = playground.create(app._playground_root(), "notes", "markdown")
        app.open_playground(project)
        assert await _until(pilot, lambda: "NOTES WITH FORMULAS" in app.screen.output.text())
        assert "formulas" in str(app.screen.query_one("#play-status").render())
