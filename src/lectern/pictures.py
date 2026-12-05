"""Pictures that programs make (SVG, PNG), ready for the terminal.

With kitty's graphics (see graphics.py) a picture becomes a ``Picture`` laid
out in whole cells; elsewhere it is drawn with half blocks, two pixels a cell.
SVG is turned into PNG by resvg.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from PIL import Image
from rich.color import Color
from rich.segment import Segment
from rich.style import Style

from lectern import net, paths
from lectern.graphics import MAX_ROWS, Picture


def _png_of_svg(path: Path, most_pixels: int) -> Image.Image:
    import resvg_py

    source = path.read_text(encoding="utf-8", errors="replace")
    try:
        image = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=source))))
        if image.width < most_pixels * 0.6:  # small drawings are drawn again, sharper
            zoom = min(4.0, most_pixels / max(1, image.width))
            image = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=source, zoom=zoom))))
    except Exception as exc:  # any SVG may break the renderer
        raise ValueError(f"cannot draw {path.name}: {exc}") from exc
    return image


def load(path: Path, most_pixels: int = 1600) -> Image.Image:
    """A picture file as an RGBA image; raises ValueError if it cannot be."""
    try:
        image = _png_of_svg(path, most_pixels) if path.suffix.lower() == ".svg" else Image.open(path)
        image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"cannot open {path.name}: {exc}") from exc
    return image.convert("RGBA")


def picture(path: Path, cell: tuple[int, int], columns: int, rows: int = MAX_ROWS) -> Picture:
    """``path`` in at most ``columns`` × ``rows`` cells, as kitty can show it."""
    width, height = cell
    columns, rows = max(1, columns), max(1, min(rows, MAX_ROWS))
    stat = path.stat()
    key = hashlib.sha256(repr((str(path), stat.st_mtime_ns, stat.st_size, cell, columns, rows, 1)).encode()).digest()
    directory = paths.data_dir() / "playground-pictures"
    out = directory / (key[:12].hex() + ".png")
    identifier = 0x010000 + int.from_bytes(key[12:15], "big") % 0xFE0000
    if not out.exists():
        image = load(path, columns * width)
        scale = min(1.0, columns * width / image.width, rows * height / image.height)
        if scale < 1:
            image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), Image.LANCZOS)
        across, down = -(-image.width // width), -(-image.height // height)
        canvas = Image.new("RGBA", (across * width, down * height), (0, 0, 0, 0))
        canvas.paste(image, (0, 0))
        buffer = io.BytesIO()
        canvas.save(buffer, "PNG")
        directory.mkdir(parents=True, exist_ok=True)
        net.write_atomic(out, buffer.getvalue())
    with Image.open(out) as image:
        across, down = image.width // width, image.height // height
    return Picture(identifier, out, max(1, across), max(1, down))


def half_blocks(path: Path, columns: int, rows: int = 40, cell_ratio: float = 2.0) -> list[list[Segment]]:
    """The picture in characters: each cell an upper half block, its colour the
    upper pixel and its background the lower one."""
    image = load(path, columns * 10)
    columns = max(1, min(columns, image.width))
    height = max(2, round(image.height / image.width * columns * 2 / cell_ratio))
    height = min(height, rows * 2)
    small = image.resize((columns, height - height % 2), Image.LANCZOS)
    pixels = small.load()
    lines = []
    for y in range(0, small.height, 2):
        line = []
        for x in range(columns):
            top, bottom = pixels[x, y], pixels[x, y + 1]
            line.append(Segment("▀", Style(color=_colour(top), bgcolor=_colour(bottom))))
        lines.append(line)
    return lines


def _colour(pixel: tuple[int, int, int, int]) -> Color | None:
    red, green, blue, alpha = pixel
    if alpha < 40:
        return None
    return Color.from_rgb(red, green, blue)
