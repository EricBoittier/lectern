"""Opening files in the user's editor, Neovim by default."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

VI_FAMILY = {"nvim", "vim", "vi", "view", "gvim"}
PLUS_LINE = VI_FAMILY | {"nano", "emacs", "emacsclient", "kak", "micro"}


def command(path: Path, line: int | None = None, readonly: bool = False) -> list[str]:
    """The command line that edits ``path``."""
    setting = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    words = shlex.split(setting) if setting else [next((e for e in ("nvim", "vim") if shutil.which(e)), "vi")]
    name = Path(words[0]).name
    if readonly and name in VI_FAMILY:
        words.append("-R")
    if line and name in PLUS_LINE:
        words.append(f"+{line}")
    return [*words, str(path)]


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
