"""Opening files in the user's editor, Neovim by default."""

from __future__ import annotations

import os
import shlex
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

VI_FAMILY = {"nvim", "vim", "vi", "view", "gvim"}
PLUS_LINE = VI_FAMILY | {"nano", "emacs", "emacsclient", "kak", "micro"}


def command(path: Path, line: int | None = None, readonly: bool = False, server: Path | None = None) -> list[str]:
    """The command line that edits ``path``.

    With ``server``, Neovim listens there, so that the app can ask it where its
    cursor is (see ``cursor_line``).
    """
    setting = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    words = shlex.split(setting) if setting else [next((e for e in ("nvim", "vim") if shutil.which(e)), "vi")]
    name = Path(words[0]).name
    if readonly and name in VI_FAMILY:
        words.append("-R")
    if line and name in PLUS_LINE:
        words.append(f"+{line}")
    if server is not None and name == "nvim":
        words += ["--listen", str(server)]
    return [*words, str(path)]


def server_path() -> Path:
    """A fresh socket path for a Neovim the app starts; short enough for macOS."""
    global _servers
    _servers += 1
    return Path(tempfile.gettempdir()) / f"lectern-{os.getpid()}-{_servers}.sock"


_servers = 0


def _remote(server: Path, expression: str) -> str | None:
    if not server.exists() or not shutil.which("nvim"):
        return None
    try:
        # Not our stdin: Neovim would make the terminal non-blocking for the app too.
        done = subprocess.run(
            ["nvim", "--server", str(server), "--remote-expr", expression],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=2, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip()


def cursor_line(server: Path, path: Path) -> int | None:
    """The line of the cursor in the Neovim at ``server``, if it shows ``path``."""
    name = str(path.resolve()).replace("'", "''")
    answer = _remote(server, f"resolve(expand('%:p')) ==# '{name}' ? line('.') : 0")
    return int(answer) if answer and answer.isdecimal() and int(answer) > 0 else None


def append_lines(server: Path, path: Path, lines: list[str]) -> bool:
    """Append to ``path``'s buffer in the Neovim at ``server``.

    The buffer is written if it had no unsaved changes before; else it keeps
    them, now with the new lines. False if Neovim does not have the file open.
    """
    data = json.dumps({"path": str(path.resolve()), "lines": lines})
    lua = (
        "local a = vim.json.decode(_A)\n"
        "local b = vim.fn.bufnr(a.path)\n"
        "if b < 0 or not vim.api.nvim_buf_is_loaded(b) then return 0 end\n"
        "local clean = not vim.bo[b].modified\n"
        "vim.api.nvim_buf_set_lines(b, -1, -1, false, a.lines)\n"
        "if clean then vim.api.nvim_buf_call(b, function() vim.cmd('silent! noautocmd write') end) end\n"
        "vim.schedule(function() vim.cmd('redraw') end)\n"
        "return 1"
    )
    expression = f"luaeval({_vim_string('(function(_A) ' + lua + ' end)(_A)')}, {_vim_string(data)})"
    return _remote(server, expression) == "1"


def edit_file(server: Path, path: Path) -> bool:
    """Have the Neovim at ``server`` edit ``path``, keeping unsaved buffers."""
    name = _vim_string(str(path.resolve()))
    return _remote(server, f"execute('confirm edit ' . fnameescape({name}))") is not None


def _vim_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


WINDOWED = {"code", "cursor", "zed", "subl", "mate", "gvim", "mvim", "open", "bbedit"}


def has_own_window(path: Path) -> bool:
    """Whether the editor opens a window instead of using the terminal."""
    return Path(command(path)[0]).name in WINDOWED


def parent_command(path: Path) -> list[str] | None:
    """When running inside Neovim's terminal: open a split in that Neovim."""
    server = os.environ.get("NVIM")
    if not server or not shutil.which("nvim"):
        return None
    name = str(path).replace("\\", "\\\\").replace('"', '\\"')
    lua = f'vim.schedule(function() vim.cmd("stopinsert"); vim.cmd.vsplit({{ args = {{ "{name}" }} }}) end)'
    return ["nvim", "--server", server, "--remote-expr", "luaeval('" + lua.replace("'", "''") + "')"]


def run(words: list[str]) -> None:
    subprocess.run(words, check=False)


def line_of_paragraph(raw: str, para: str, fraction: float) -> int:
    """The line of the raw text where a paragraph starts (1-based)."""
    lines = raw.splitlines()
    first = " ".join(para.split("\n", 1)[0].split())
    guess = fraction * len(lines)
    matches = [
        number
        for number, line in enumerate(lines, 1)
        if (words := " ".join(line.split())) and first.startswith(words) and (len(words) > 10 or words == first)
    ]
    return min(matches, key=lambda number: abs(number - guess)) if matches else max(1, int(guess))


def goto_line(server: Path, line: int) -> bool:
    """Move the cursor of the Neovim at ``server`` to a line."""
    return _remote(server, f"execute('normal! {int(line)}Gzz')") is not None


def goto_position(server: Path, path: Path, line: int, column: int = 0) -> bool:
    """Have the Neovim at ``server`` show ``path`` with the cursor at a line and column."""
    name = _vim_string(str(path.resolve()))
    here = f"resolve(expand('%:p')) ==# {name}"
    switch = f"({here} ? '' : execute('confirm edit ' . fnameescape({name})))"
    move = f"cursor({int(line)}, {max(1, int(column))})"
    return _remote(server, f"[{switch}, {move}, execute('normal! zz')]") is not None
