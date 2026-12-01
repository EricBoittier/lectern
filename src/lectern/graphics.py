"""Images that flow with the text, by kitty's Unicode placeholders.

The image is sent once; cells of the text then hold a special character whose
colour names the image and whose diacritics name the row and column. The
terminal draws the image there, wherever the text is scrolled to.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image
from rich.color import Color
from rich.segment import Segment
from rich.style import Style

from lectern import backdrop, mathtext, net, paths

PLACEHOLDER = "\U0010eeee"
MAX_COLUMNS = 200
MAX_ROWS = 60
# Row and column numbers; from kitty's rowcolumn-diacritics.txt
_HEX = """
0305 030D 030E 0310 0312 033D 033E 033F 0346 034A 034B 034C 0350 0351 0352 0357 035B 0363 0364 0365 0366 0367 0368 0369 036A
036B 036C 036D 036E 036F 0483 0484 0485 0486 0487 0592 0593 0594 0595 0597 0598 0599 059C 059D 059E 059F 05A0 05A1 05A8 05A9
05AB 05AC 05AF 05C4 0610 0611 0612 0613 0614 0615 0616 0617 0657 0658 0659 065A 065B 065D 065E 06D6 06D7 06D8 06D9 06DA 06DB
06DC 06DF 06E0 06E1 06E2 06E4 06E7 06E8 06EB 06EC 0730 0732 0733 0735 0736 073A 073D 073F 0740 0741 0743 0745 0747 0749 074A
07EB 07EC 07ED 07EE 07EF 07F0 07F1 07F3 0816 0817 0818 0819 081B 081C 081D 081E 081F 0820 0821 0822 0823 0825 0826 0827 0829
082A 082B 082C 082D 0951 0953 0954 0F82 0F83 0F86 0F87 135D 135E 135F 17DD 193A 1A17 1A75 1A76 1A77 1A78 1A79 1A7A 1A7B 1A7C
1B6B 1B6D 1B6E 1B6F 1B70 1B71 1B72 1B73 1CD0 1CD1 1CD2 1CDA 1CDB 1CE0 1DC0 1DC1 1DC3 1DC4 1DC5 1DC6 1DC7 1DC8 1DC9 1DCB 1DCC
1DD1 1DD2 1DD3 1DD4 1DD5 1DD6 1DD7 1DD8 1DD9 1DDA 1DDB 1DDC 1DDD 1DDE 1DDF 1DE0 1DE1 1DE2 1DE3 1DE4 1DE5 1DE6 1DFE 20D0 20D1
20D4 20D5 20D6 20D7 20DB 20DC 20E1 20E7 20E9 20F0
"""
DIACRITICS = [chr(int(code, 16)) for code in _HEX.split()]


@dataclass(frozen=True)
class Picture:
    """An image that takes a number of cells."""

    id: int
    path: Path
    columns: int
    rows: int

    def fit(self, width: int) -> Picture:
        """The same image in at most ``width`` columns."""
        width = max(1, min(width, MAX_COLUMNS))
        if self.columns <= width:
            return self
        rows = max(1, round(self.rows * width / self.columns))
        return Picture(self.id, self.path, width, rows)

    def row(self, number: int, base: Style) -> list[Segment]:
        """One row of cells. Each is a segment of its own, so that cropping
        a line never separates a placeholder from its diacritics."""
        style = base + Style.from_color(Color.from_rgb(self.id >> 16, self.id >> 8 & 255, self.id & 255))
        return [
            Segment(PLACEHOLDER + DIACRITICS[number] + DIACRITICS[column], style) for column in range(self.columns)
        ]


@lru_cache(maxsize=1)
def _tmux_passes() -> bool:
    try:
        result = subprocess.run(
            ["tmux", "show-options", "-Apv", "allow-passthrough"], capture_output=True, text=True, timeout=2, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.stdout.strip() in ("on", "all")


def supported() -> bool:
    """Whether the terminal can show placeholders."""
    setting = os.environ.get("LECTERN_GRAPHICS")
    if setting in ("kitty", "cells"):
        return setting == "kitty"
    if os.environ.get("NVIM") or os.environ.get("STY"):
        return False
    term, program = os.environ.get("TERM", ""), os.environ.get("TERM_PROGRAM", "").lower()
    if os.environ.get("TMUX"):
        return ("KITTY_WINDOW_ID" in os.environ or "GHOSTTY_RESOURCES_DIR" in os.environ) and _tmux_passes()
    return "kitty" in term or "KITTY_WINDOW_ID" in os.environ or "ghostty" in term or program == "ghostty"


def _wrap(sequence: str) -> str:
    if os.environ.get("TMUX"):
        return "\x1bPtmux;" + sequence.replace("\x1b", "\x1b\x1b") + "\x1b\\"
    return sequence


def send(picture: Picture) -> str:
    """The sequences that make the terminal know an image and its size."""
    options = f"a=T,U=1,f=100,i={picture.id},c={picture.columns},r={picture.rows},q=2"
    if not os.environ.get("SSH_CONNECTION"):
        name = base64.b64encode(str(picture.path).encode()).decode()
        return _wrap(f"\x1b_G{options},t=f;{name}\x1b\\")
    payload = base64.b64encode(picture.path.read_bytes()).decode()
    chunks = [payload[i : i + 4096] for i in range(0, len(payload), 4096)]
    out = ""
    for index, chunk in enumerate(chunks):
        more = int(index < len(chunks) - 1)
        head = f"{options},t=d,m={more}" if index == 0 else f"m={more},q=2"
        out += _wrap(f"\x1b_G{head};{chunk}\x1b\\")
    return out


def forget(pictures: list[Picture]) -> str:
    return "".join(_wrap(f"\x1b_Ga=d,d=I,i={picture.id},q=2\x1b\\") for picture in pictures)


def cell_size(columns: int, rows: int) -> tuple[int, int]:
    """A cell's size in pixels, as far as known."""
    width, height = backdrop.window_pixels()
    if columns and rows and width >= columns and height >= rows:
        return max(4, width // columns), max(8, height // rows)
    return 10, 20


def formula(tex: str, cell: tuple[int, int], colour: str) -> Picture | None:
    """A displayed formula as a picture, or None if it cannot be drawn."""
    width, height = cell
    key = hashlib.sha256(repr((tex, cell, colour, 2)).encode()).digest()
    directory = paths.data_dir() / "formulas"
    path = directory / (key[:12].hex() + ".png")
    # 24 bits fit a colour; at least 2**16 keeps it from being a palette index
    identifier = 0x010000 + int.from_bytes(key[12:15], "big") % 0xFE0000
    try:
        if not path.exists():
            directory.mkdir(parents=True, exist_ok=True)
            image = backdrop.open_image(mathtext.png(tex, height * 0.95, colour)).convert("RGBA")
            # whole cells, so that the terminal does not distort it
            columns, rows = -(-image.width // width), -(-image.height // height)
            canvas = Image.new("RGBA", (columns * width, rows * height), (0, 0, 0, 0))
            canvas.paste(image, (0, (canvas.height - image.height) // 2))
            buffer = io.BytesIO()
            canvas.save(buffer, "PNG")
            net.write_atomic(path, buffer.getvalue())
        with Image.open(path) as image:
            columns, rows = image.width // width, image.height // height
    except (OSError, ValueError):
        return None
    if not 0 < rows <= MAX_ROWS or columns < 1:
        return None
    return Picture(identifier, path, columns, rows)


def formulas(sources: dict[int, str], cell: tuple[int, int], colour: str) -> dict[int, Picture]:
    """The formulas of a text as pictures; those that fail are left out."""
    with ThreadPoolExecutor(4) as pool:
        drawn = pool.map(lambda tex: formula(tex, cell, colour), sources.values())
        return {index: picture for index, picture in zip(sources, drawn) if picture}
