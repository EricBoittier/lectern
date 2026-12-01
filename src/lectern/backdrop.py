"""Translucent and image backgrounds that keep the text readable.

In a terminal with kitty's graphics protocol the image lies beneath the text;
elsewhere the cells behind the text are coloured after the image.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import sys
import warnings
from pathlib import Path

from PIL import Image, ImageColor, ImageFilter, UnidentifiedImageError
from rich.color import Color, ColorType
from rich.segment import Segment
from rich.style import Style
from textual.color import Color as TextualColor
from textual.filter import LineFilter

from lectern import net, paths

MODES = ("off", "transparent", "image", "page")
DEFAULT_DIM = 78  # percent of the theme's background in the image
MIN_CONTRAST = 4.5  # WCAG AA; a theme's own contrast may be little more
MAX_PIXELS = 60_000_000
IMAGE_ID = 0x4C454354  # arbitrary, but ours
# Below this, kitty draws images even under coloured cell backgrounds.
Z_INDEX = -1_073_741_826

RGB = tuple[int, int, int]


class SeeThrough(LineFilter):
    """Leaves the terminal's own background where the app's would be drawn."""

    def __init__(self) -> None:
        super().__init__(enabled=False)
        self.background: RGB = (0, 0, 0)  # the theme's; dialogs have another and stay opaque
        self._cache: dict[Style, Style] = {}

    def apply(self, segments: list[Segment], background: TextualColor) -> list[Segment]:
        if len(self._cache) > 4000:
            self._cache.clear()
        wanted = self.background  # not the argument: that is each widget's own
        out = []
        for segment in segments:
            style = segment.style
            if style is None or style.bgcolor is None or style.bgcolor.triplet is None or tuple(style.bgcolor.triplet) != wanted:
                out.append(segment)
                continue
            key = style
            clear = self._cache.get(key)
            if clear is None:
                clear = self._cache[key] = style + Style.from_color(None, Color("default", ColorType.DEFAULT))
            out.append(Segment(segment.text, clear, segment.control))
        return out


# -- contrast --------------------------------------------------------------


def luminance(colour: RGB) -> float:
    def linear(value: int) -> float:
        share = value / 255
        return share / 12.92 if share <= 0.04045 else ((share + 0.055) / 1.055) ** 2.4

    red, green, blue = colour
    return 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue)


def contrast(a: RGB, b: RGB) -> float:
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def rgb(colour: str) -> RGB:
    return ImageColor.getrgb(colour)[:3]  # type: ignore[return-value]


# -- images ----------------------------------------------------------------


def open_image(data: bytes) -> Image.Image:
    """Decode an image. Raises ``ValueError`` for anything unusable."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            image = Image.open(io.BytesIO(data))
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("the image is too large")
            image.draft("RGB", (2400, 2400))
            image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("not a readable image") from exc
    return image


def prepare(image: Image.Image, size: tuple[int, int], background: str, foreground: str, dim: int) -> Image.Image:
    """Fill ``size`` with the image, tinted until the text is readable on it."""
    bg, fg = rgb(background), rgb(foreground)
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        ground = Image.new("RGBA", image.size, (*bg, 255))
        image = Image.alpha_composite(ground, image)
    image = image.convert("RGB")
    width, height = max(size[0], 1), max(size[1], 1)
    scale = max(width / image.width, height / image.height)
    resized = image.resize(
        (max(width, round(image.width * scale)), max(height, round(image.height * scale))), Image.Resampling.LANCZOS
    )
    left, top = (resized.width - width) // 2, (resized.height - height) // 3
    cropped = resized.crop((left, top, left + width, top + height))
    # fine detail competes with letters more than colour does
    cropped = cropped.filter(ImageFilter.GaussianBlur(max(width, height) / 500))
    ground = Image.new("RGB", cropped.size, bg)
    tint = min(max(dim, 0), 100) / 100
    while True:
        blended = Image.blend(cropped, ground, tint)
        extremes = blended.getextrema()
        # the worst colour any pixel could have
        worst = tuple(high if luminance(fg) > luminance(bg) else low for low, high in extremes)
        # the theme itself may not reach the wanted contrast
        if tint >= 1 or contrast(worst, fg) >= min(MIN_CONTRAST, contrast(bg, fg)):  # type: ignore[arg-type]
            return blended
        tint = min(1.0, tint + 0.02)


def cell_colours(image: Image.Image, columns: int, rows: int) -> list[list[str]]:
    """One colour per terminal cell."""
    small = image.resize((max(columns, 1), max(rows, 1)), Image.Resampling.BOX)
    data = small.tobytes()
    return [
        [
            "#{:02x}{:02x}{:02x}".format(*data[(y * small.width + x) * 3 : (y * small.width + x) * 3 + 3])
            for x in range(small.width)
        ]
        for y in range(small.height)
    ]


def save(image: Image.Image, *key) -> Path:
    """Store a prepared image, keeping only a few."""
    directory = paths.data_dir() / "backdrops"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(repr(key).encode()).hexdigest()[:24] + ".png")
    buffer = io.BytesIO()
    image.save(buffer, "PNG", compress_level=1)
    net.write_atomic(path, buffer.getvalue())
    old = sorted(directory.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[12:]
    for stale in old:
        stale.unlink(missing_ok=True)
    return path


# -- kitty graphics --------------------------------------------------------


def kitty_supported() -> bool:
    """Whether images can be laid beneath the text in this terminal.

    Inside tmux they would not follow the pane, so cells are used there.
    """
    if os.environ.get("LECTERN_GRAPHICS") in ("kitty", "cells"):
        return os.environ["LECTERN_GRAPHICS"] == "kitty"
    if os.environ.get("TMUX") or os.environ.get("STY") or os.environ.get("NVIM"):
        return False
    term, program = os.environ.get("TERM", ""), os.environ.get("TERM_PROGRAM", "")
    return "kitty" in term or "KITTY_WINDOW_ID" in os.environ or "ghostty" in (term + program).lower()


def place(path: Path, columns: int, rows: int) -> str:
    """The escape sequence that shows a PNG beneath the whole screen."""
    options = f"a=T,f=100,i={IMAGE_ID},p=1,c={columns},r={rows},z={Z_INDEX},C=1,q=2"
    if os.environ.get("SSH_CONNECTION"):  # the terminal cannot read our files
        payload = base64.b64encode(path.read_bytes()).decode()
        chunks = [payload[i : i + 4096] for i in range(0, len(payload), 4096)]
        parts = []
        for index, chunk in enumerate(chunks):
            more = int(index < len(chunks) - 1)
            head = f"{options},t=d,m={more}" if index == 0 else f"m={more},q=2"
            parts.append(f"\x1b_G{head};{chunk}\x1b\\")
        body = "".join(parts)
    else:
        body = f"\x1b_G{options},t=f;{base64.b64encode(str(path).encode()).decode()}\x1b\\"
    return f"\x1b7\x1b[H{remove()}{body}\x1b8"


def remove() -> str:
    return f"\x1b_Ga=d,d=I,i={IMAGE_ID},q=2\x1b\\"


def window_pixels() -> tuple[int, int]:
    """The terminal window's size in pixels, or zeros."""
    width, height = 0, 0
    try:
        import fcntl
        import struct
        import termios

        _, _, width, height = struct.unpack("HHHH", fcntl.ioctl(sys.__stdout__.fileno(), termios.TIOCGWINSZ, b"\0" * 8))  # type: ignore[union-attr]
    except (ImportError, OSError, AttributeError, ValueError):
        pass
    return width, height


def pixel_size(columns: int, rows: int) -> tuple[int, int]:
    """The screen's size in pixels, as far as known, kept moderate."""
    width, height = window_pixels()
    if width < columns or height < rows:
        width, height = columns * 10, rows * 20
    shrink = min(1.0, 1600 / max(width, height))
    return max(1, round(width * shrink)), max(1, round(height * shrink))
