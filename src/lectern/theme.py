"""Follow the colours of the kitty terminal, including ``kmode`` modes."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from textual.theme import Theme

NAME = "kitty"


def kitty_dir() -> Path:
    override = os.environ.get("KITTY_CONFIG_DIRECTORY")
    if override:
        return Path(override)
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kitty"


def _mode() -> str:
    try:
        mode = (kitty_dir() / ".kmode").read_text(encoding="utf-8").split("\n", 1)[0].strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if mode == "auto":
        if sys.platform != "darwin":
            return "dark"
        result = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True, check=False)
        return "dark" if "Dark" in result.stdout else "light"
    return mode if re.fullmatch(r"[\w-]+", mode) else ""


def palette() -> dict[str, str] | None:
    """The colours of the current mode, or None without a mode."""
    mode = _mode()
    if not mode:
        return None
    try:
        content = (kitty_dir() / "modes" / f"{mode}.conf").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    colours = dict(re.findall(r"^\s*(\w+)\s+(#[0-9a-fA-F]{6})\b", content, re.M))
    needed = {"background", "foreground", "color1", "color2", "color3", "color4", "color5"}
    return colours if needed <= colours.keys() else None


def blend(a: str, b: str, amount: float) -> str:
    """Mix ``amount`` of colour a into b."""
    channels = [(int(a[i : i + 2], 16), int(b[i : i + 2], 16)) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x * amount + y * (1 - amount)):02x}" for x, y in channels)


def build() -> Theme | None:
    colours = palette()
    if colours is None:
        return None
    bg, fg = colours["background"], colours["foreground"]
    luminance = sum(int(bg[i : i + 2], 16) for i in (1, 3, 5)) / 3
    return Theme(
        name=NAME,
        primary=colours["color4"],
        secondary=colours["color5"],
        accent=colours["color3"],
        warning=colours["color3"],
        error=colours["color1"],
        success=colours["color2"],
        foreground=fg,
        background=bg,
        surface=blend(fg, bg, 0.06),
        panel=blend(fg, bg, 0.12),
        dark=luminance < 128,
    )
