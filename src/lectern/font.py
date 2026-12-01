"""OpenDyslexic in kitty, through the ``kfont`` script in its directory.

A terminal has one font for everything, so this changes all kitty windows.
"""

from __future__ import annotations

import os
import subprocess

from lectern import theme

DYSLEXIC = "OpenDyslexicM Nerd Font Mono"
# Asks kitty to read its configuration again, and not to answer.
RELOAD = '\x1bP@kitty-cmd{"cmd":"load-config","version":[0,26,0],"no_response":true,"payload":{"paths":[]}}\x1b\\'


def available() -> bool:
    script = theme.kitty_dir() / "kfont"
    inside = "KITTY_WINDOW_ID" in os.environ and not os.environ.get("SSH_CONNECTION")
    return inside and os.access(script, os.X_OK)


def current() -> str:
    """The font family chosen with kfont, or ''."""
    try:
        for line in (theme.kitty_dir() / "current-font.conf").read_text(encoding="utf-8").splitlines():
            if line.startswith("font_family "):
                return line.removeprefix("font_family ").strip()
    except (OSError, UnicodeDecodeError):
        pass
    return ""


def use(family: str) -> None:
    """Choose a font; '' goes back to the one in kitty.conf. Blocking."""
    # without kitty's variables and a terminal of its own, kfont cannot start a
    # conversation with kitty that the app would receive the answer to
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("KITTY_LISTEN", "KITTY_PID", "TMUX"))}
    result = subprocess.run(
        [str(theme.kitty_dir() / "kfont"), family or "reset"], env=environment, start_new_session=True, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode:
        raise OSError((result.stderr or result.stdout).strip().split("\n")[-1] or "kfont failed")
