"""Colour themes made for long reading.

Body text is at least 7:1 against the background (WCAG AAA) in every theme, and the
colours that become text (primary, secondary, accent, warning, error, success) at
least 4.5:1, so that the reading aids need not move them. The background stays
distinct from the four highlight colours of annotations, which are drawn as black
text on pastel bands.
"""

from __future__ import annotations

import os

from textual.theme import Theme

from lectern.theme import blend

PREFIX = "lectern-"


def _theme(name: str, *, bg: str, fg: str, primary: str, secondary: str, accent: str,
           warning: str, error: str, success: str, dark: bool, surface: float = 0.05, panel: float = 0.1,
           variables: dict[str, str] | None = None) -> Theme:
    return Theme(
        name=PREFIX + name,
        primary=primary,
        secondary=secondary,
        accent=accent,
        warning=warning,
        error=error,
        success=success,
        foreground=fg,
        background=bg,
        surface=blend(fg, bg, surface),
        panel=blend(fg, bg, panel),
        dark=dark,
        # Textual's selection is half the primary colour, too strong under body text
        variables={"screen-selection-background": blend(primary, bg, 0.3), **(variables or {})},
    )


THEMES: tuple[Theme, ...] = (
    _theme(
        "paper", bg="#f7f3ea", fg="#2b2925", primary="#2f5b86", secondary="#74467f", accent="#8a4f0e",
        warning="#7d5200", error="#9e2f27", success="#356329", dark=False,
    ),
    _theme(
        "sepia", bg="#f1e5cb", fg="#3d2f1f", primary="#6d4219", secondary="#6a4566", accent="#86361a",
        warning="#6f4e00", error="#922a1d", success="#47612a", dark=False,
    ),
    _theme(
        "solarized-light", bg="#fdf6e3", fg="#073642", primary="#1d6aa1", secondary="#8c3a8c", accent="#8a6400",
        warning="#8a6400", error="#b52a27", success="#5c6b00", dark=False,
    ),
    _theme(
        "solarized-dark", bg="#002b36", fg="#eee8d5", primary="#5aaee6", secondary="#a9a5e8", accent="#c9a227",
        warning="#c9a227", error="#ef6b67", success="#a3b23a", dark=True,
    ),
    _theme(
        "e-ink", bg="#f2f2ef", fg="#111111", primary="#333333", secondary="#4a4a4a", accent="#222222",
        warning="#3a3a3a", error="#1a1a1a", success="#2e2e2e", dark=False, surface=0.06, panel=0.12,
    ),
    _theme(
        "night", bg="#110b05", fg="#e8a85a", primary="#c98a3c", secondary="#b98552", accent="#f0b45e",
        warning="#e8b04a", error="#e0704a", success="#a9a23f", dark=True, surface=0.07, panel=0.13,
    ),
    _theme(
        "dusk", bg="#25222c", fg="#e8dfcf", primary="#9fb4e0", secondary="#d6a6c6", accent="#e7c27d",
        warning="#e7c27d", error="#f28f84", success="#a8d1a1", dark=True,
    ),
    _theme(
        "high-contrast", bg="#000000", fg="#ffffff", primary="#59c8ff", secondary="#ffa3e6", accent="#ffd800",
        warning="#ffd800", error="#ff7070", success="#5cff8c", dark=True, surface=0.1, panel=0.18,
        variables={"text-muted": "auto 70%"},
    ),
)

LABELS = {
    "paper": "Paper (warm off-white)",
    "sepia": "Sepia",
    "solarized-light": "Solarized light, for reading",
    "solarized-dark": "Solarized dark, for reading",
    "e-ink": "E-ink (greyscale, high contrast)",
    "night": "Night (amber on black, little blue)",
    "dusk": "Dusk (soft dark)",
    "high-contrast": "High contrast (WCAG AAA)",
}
NAMES = tuple(theme.name for theme in THEMES)


def label(name: str) -> str | None:
    """A reading theme's label, or None for other themes."""
    return LABELS.get(name.removeprefix(PREFIX)) if name.startswith(PREFIX) else None


def register(app) -> None:
    """Make the reading themes available to an app."""
    for theme in THEMES:
        app.register_theme(theme)


_painted = False  # whether the terminal's background was set to a theme's


def terminal_background(name: str) -> str:
    """The OSC 11 sequence giving the terminal a reading theme's background, so that
    margins and translucent windows do not show another colour; OSC 111 gives back the
    terminal's own when leaving the reading themes. '' when there is nothing to do."""
    global _painted
    if os.environ.get("TMUX"):
        return ""
    worn = next((theme for theme in THEMES if theme.name == name), None)
    if worn is not None:
        _painted = True
        return f"\x1b]11;{worn.background}\x1b\\"
    return leaving()


def leaving() -> str:
    """What gives the terminal its own background back, if it was changed."""
    global _painted
    if not _painted:
        return ""
    _painted = False
    return "\x1b]111\x1b\\"
