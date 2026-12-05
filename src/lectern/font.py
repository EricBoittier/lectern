"""The terminal's font in kitty: OpenDyslexic, a readable face, and its size.

A terminal has one font for everything, so this changes all kitty windows. The choice
is kept through the ``kfont`` script in kitty's directory, which writes
``current-font.conf`` (included at the end of kitty.conf) and makes every kitty read
its configuration again. Trying faces and sizes goes faster: the app sends kitty
remote-control requests through the terminal itself (``load-config`` with an
override, ``set-font-size``), which needs ``allow_remote_control`` but no socket.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass

from lectern import theme

DYSLEXIC = "OpenDyslexicM Nerd Font Mono"
_VERSION = [0, 26, 0]
SMALLEST, LARGEST = 8.0, 40.0


def command(cmd: str, payload: dict | None = None) -> str:
    """A kitty remote-control request that asks for no answer, wrapped for tmux if inside it."""
    body = json.dumps({"cmd": cmd, "version": _VERSION, "no_response": True, "payload": payload or {}}, separators=(",", ":"))
    sequence = f"\x1bP@kitty-cmd{body}\x1b\\"
    if os.environ.get("TMUX"):
        return "\x1bPtmux;" + sequence.replace("\x1b", "\x1b\x1b") + "\x1b\\"
    return sequence


# Asks kitty to read its configuration again, and not to answer.
RELOAD = '\x1bP@kitty-cmd{"cmd":"load-config","version":[0,26,0],"no_response":true,"payload":{"paths":[]}}\x1b\\'


def preview(family: str) -> str:
    """The request that shows a family in this kitty at once, without keeping it; '' undoes previews."""
    if not family:
        return restore()
    return command("load-config", {"paths": [], "override": [f"font_family={family}"]})


def restore() -> str:
    """The request that reads the configuration again, forgetting the families tried."""
    return command("load-config", {"paths": [], "ignore_overrides": True})


def size_request(size: float) -> str:
    """The request that sets the font size of the app's kitty window, in points; 0 is kitty.conf's."""
    return command("set-font-size", {"size": size, "all": False})


_sized = False  # whether the app changed the size of its window


def sized(points: float) -> str:
    """The request for a size, remembering that the window's size was changed."""
    global _sized
    _sized = True
    return size_request(points)


def leaving() -> str:
    """What gives the window kitty's own size back, if the app changed it."""
    global _sized
    if not _sized:
        return ""
    _sized = False
    return size_request(0)


def remote_control() -> bool:
    """Whether kitty.conf lets programs in its windows send it requests through the terminal."""
    value = _settings(theme.kitty_dir() / "kitty.conf", ("allow_remote_control",)).get("allow_remote_control", "no")
    return value.lower() in ("yes", "y", "true")


REMOTE_CONTROL_HINT = "add `allow_remote_control yes` to kitty.conf and restart kitty"


def inside_kitty() -> bool:
    return "KITTY_WINDOW_ID" in os.environ and not os.environ.get("SSH_CONNECTION")


def available() -> bool:
    """Whether a font can be chosen and kept: inside kitty, with kfont."""
    script = theme.kitty_dir() / "kfont"
    return inside_kitty() and os.access(script, os.X_OK)


def _settings(path, names: tuple[str, ...] = ("font_family", "font_size")) -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*(\w+)\s+(.+?)\s*$", line)
            if match and match[1] in names:
                found[match[1]] = match[2]
    except (OSError, UnicodeDecodeError):
        pass
    return found


def current() -> str:
    """The font family chosen with kfont, or ''."""
    return _settings(theme.kitty_dir() / "current-font.conf").get("font_family", "")


def default_family() -> str:
    """The family set in kitty.conf, or ''."""
    return _settings(theme.kitty_dir() / "kitty.conf").get("font_family", "")


def saved_size() -> float | None:
    """The font size kept in current-font.conf, if any."""
    try:
        return float(_settings(theme.kitty_dir() / "current-font.conf")["font_size"])
    except (KeyError, ValueError):
        return None


def size() -> float:
    """The font size kitty starts with: the one kept, else kitty.conf's, else kitty's default."""
    kept = saved_size()
    if kept is not None:
        return kept
    try:
        return float(_settings(theme.kitty_dir() / "kitty.conf")["font_size"])
    except (KeyError, ValueError):
        return 11.0


def keep_size(points: float) -> float:
    """Write a size (within reason) to current-font.conf, keeping the family there; returns it."""
    points = round(min(LARGEST, max(SMALLEST, points)), 1)
    path = theme.kitty_dir() / "current-font.conf"
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if not re.match(r"\s*font_size\s", line)]
    except (OSError, UnicodeDecodeError):
        lines = []
    path.write_text("\n".join([*lines, f"font_size {points:g}"]) + "\n", encoding="utf-8")
    return points


def use(family: str) -> None:
    """Choose a font; '' goes back to the one in kitty.conf. Keeps a size kept before. Blocking."""
    kept = saved_size()
    # without kitty's variables and a terminal of its own, kfont cannot start a
    # conversation with kitty that the app would receive the answer to
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("KITTY_LISTEN", "KITTY_PID", "TMUX"))}
    arguments = [family] + ([f"{kept:g}"] if kept is not None else []) if family else ["reset"]
    result = subprocess.run(
        [str(theme.kitty_dir() / "kfont"), *arguments], env=environment, start_new_session=True, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode:
        raise OSError((result.stderr or result.stdout).strip().split("\n")[-1] or "kfont failed")
    if not family and kept is not None:
        keep_size(kept)


# -- faces ------------------------------------------------------------------


@dataclass(frozen=True)
class Face:
    name: str
    patterns: tuple[str, ...]  # starts of family names, lower case without spaces; Nerd Font names too
    cask: str  # Homebrew cask, '' when part of the system
    note: str = ""


FACES = (
    Face("Atkinson Hyperlegible Mono", ("atkinsonhyperlegiblemono",), "font-atkinson-hyperlegible-mono", "made for low vision"),
    Face("iA Writer Mono", ("iawritermono", "imwritingmono"), "font-ia-writer-mono", "calm, for prose"),
    Face("iA Writer Duo", ("iawriterduo", "imwritingduo"), "font-ia-writer-duo", "wider m and w"),
    Face("IBM Plex Mono", ("ibmplexmono", "blexmono"), "font-ibm-plex-mono", "open shapes"),
    Face("OpenDyslexic Mono", ("opendyslexicmono", "opendyslexicm"), "font-opendyslexic-nerd-font", "weighted bottoms"),
    Face("JetBrains Mono", ("jetbrainsmono",), "font-jetbrains-mono", "tall letters"),
    Face("Iosevka", ("iosevka",), "font-iosevka", "narrow"),
    Face("Fira Code", ("firacode", "firamono"), "font-fira-code"),
    Face("Source Code Pro", ("sourcecodepro", "saucecodepro"), "font-source-code-pro"),
    Face("Commit Mono", ("commitmono",), "font-commit-mono"),
    Face("SF Mono", ("sfmono",), "font-sf-mono"),
    Face("Menlo", ("menlo",), "", "part of macOS"),
)


def _key(family: str) -> str:
    return re.sub(r"[\s_-]", "", family).lower()


def match(face: Face, families: list[str]) -> str:
    """The installed family that is the face, or ''; monospace and short names first."""
    found = [family for family in families if _key(family).startswith(face.patterns)]
    # "X Nerd Font" and "X Nerd Font Propo" have wide icons; "X Nerd Font Mono" fits cells
    return min(found, key=lambda f: (f.endswith(("Nerd Font", "Nerd Font Propo")), len(f), f), default="")


def kitty_binary() -> str:
    return shutil.which("kitty") or "/Applications/kitty.app/Contents/MacOS/kitty"


_LIST = """
from kitty.fonts.common import all_fonts_map
print("\\n".join(sorted({f["family"] for fs in all_fonts_map(True)["family_map"].values() for f in fs})))
"""


def families() -> list[str]:
    """The monospace families kitty can use, or [] if it cannot be asked. Blocking."""
    try:
        result = subprocess.run(
            [kitty_binary(), "+runpy", _LIST], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


@dataclass
class Choices:
    readable: list[tuple[Face, str]]  # faces found, with their family
    others: list[str]  # other installed families
    missing: list[Face]  # faces to install


def choices(installed: list[str]) -> Choices:
    readable, missing = [], []
    for face in FACES:
        family = match(face, installed)
        if family:
            readable.append((face, family))
        else:
            missing.append(face)
    taken = {family for _, family in readable}
    others = [family for family in installed if family not in taken and not family.startswith("Symbols Nerd Font")]
    return Choices(readable, others, missing)


def install_hint(face: Face) -> str:
    return f"brew install --cask {face.cask}" if face.cask else face.note
