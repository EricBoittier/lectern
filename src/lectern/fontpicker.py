"""Choosing kitty's typeface and size, tried at once on the whole terminal."""

from __future__ import annotations

import os
import subprocess
from typing import Callable

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Label, OptionList, Static
from textual.widgets.option_list import Option

from lectern import font

OWN = ""  # the family in kitty.conf
SAMPLE = "Il1| O0o rn m cl d — “Call me Ishmael.” Some years ago, never mind how long precisely…"


class FontScreen(ModalScreen[str | None]):
    """Lists the faces; the one highlighted is worn by kitty at once.

    ``send`` writes a kitty request to the terminal; esc undoes what was tried.
    """

    BINDINGS = [
        Binding("escape,q", "cancel", "Cancel"),
        Binding("j", "move(1)", "Down", show=False),
        Binding("k", "move(-1)", "Up", show=False),
        Binding("plus,equals_sign", "size(1)", "Bigger"),
        Binding("minus", "size(-1)", "Smaller"),
        Binding("0", "size(0)", "kitty's size"),
    ]

    DEFAULT_CSS = """
    FontScreen { align: right top; background: transparent; }
    FontScreen > Vertical {
        width: 60; height: 100%; border-left: thick $primary; background: $surface; padding: 0 1;
    }
    FontScreen OptionList { height: 1fr; border: none; }
    FontScreen #font-sample { height: auto; padding: 1 1; background: $background; color: $foreground; margin-bottom: 1; }
    FontScreen .hint { color: $text-muted; }
    """

    def __init__(
        self, installed: list[str], current: str, send: Callable[[str], None], resize: Callable[[int], float | None], live: bool = True,
    ) -> None:
        super().__init__()
        self.live = live  # whether kitty takes requests through the terminal
        self.before = current
        self.send = send
        self.resize = resize
        self._timer: Timer | None = None
        found = font.choices(installed)
        own = font.default_family()
        self.entries: list[str | None] = [OWN]
        rows: list[Option] = [Option(Text(f"Terminal's own ({own})" if own else "Terminal's own (kitty.conf)"))]

        def heading(title: str) -> None:
            self.entries.append(None)
            rows.append(Option(Text(title, style="bold"), disabled=True))

        if found.readable:
            heading("Readable")
            for face, family in found.readable:
                self.entries.append(family)
                rows.append(Option(Text.assemble(f"  {face.name}", (f"  {face.note}" if face.note else "", "dim"))))
        if found.others:
            heading("Installed")
            for family in found.others:
                self.entries.append(family)
                rows.append(Option(Text(f"  {family}")))
        if found.missing:
            heading("Not installed")
            for face in found.missing:
                self.entries.append(None)
                rows.append(Option(Text.assemble(f"  {face.name}", (f"  {font.install_hint(face)}", "dim")), disabled=True))
        self.rows = rows

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Typeface (all kitty windows)")
            yield Static(SAMPLE, id="font-sample", markup=False)
            yield OptionList(*self.rows, id="fonts")
            if self.live:
                yield Static("↑ ↓ j k try · + - 0 size · enter keep · esc back", classes="hint", markup=False)
            else:
                yield Static(f"enter keeps a face; to try them first, {font.REMOTE_CONTROL_HINT}", classes="hint", markup=False)

    def on_mount(self) -> None:
        options = self.query_one(OptionList)
        options.highlighted = self.entries.index(self.before) if self.before in self.entries else 0
        options.focus()

    def _show(self, family: str) -> None:
        self._timer = None
        self.send(font.preview(family or font.default_family()))

    @on(OptionList.OptionHighlighted)
    def _try(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        family = self.entries[event.option_index]
        if family is None or not self.live:
            return
        if self._timer is not None:
            self._timer.stop()
        # kitty loads a font for each request: wait until the cursor rests
        self._timer = self.set_timer(0.2, lambda: self._show(family))

    @on(OptionList.OptionSelected)
    def _keep(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        family = self.entries[event.option_index]
        if family is not None:
            if self._timer is not None and self.live:
                self._timer.stop()
                self._show(family)
            self.dismiss(family)

    def action_move(self, step: int) -> None:
        options = self.query_one(OptionList)
        options.action_cursor_down() if step > 0 else options.action_cursor_up()

    def action_size(self, step: int) -> None:
        points = self.resize(step)
        if points is not None:
            self.notify(f"Font size {points:g}", timeout=2)

    def action_cancel(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        if self.live:
            self.send(font.restore())
        self.dismiss(None)


# -- glue for the app ---------------------------------------------------------------


def _not_kitty(app: App) -> bool:
    if font.inside_kitty():
        return False
    if os.environ.get("TERM_PROGRAM", "").lower() == "ghostty":
        app.notify("Ghostty: set font-family and font-size in its config, then reload it (cmd+shift+,)", severity="warning")
    else:
        app.notify("Typefaces and sizes can be changed in kitty only, on this machine (not over ssh)", severity="warning")
    return True


def _deaf(app: App) -> bool:
    """Whether kitty ignores the app's requests, saying how to change that."""
    if font.remote_control():
        return False
    app.notify(f"kitty ignores the app's requests: {font.REMOTE_CONTROL_HINT}", severity="warning", timeout=8)
    return True


def relayout(app: App) -> None:
    """After the cells changed size: pictures again, in the new size."""
    app.update_backdrop()  # type: ignore[attr-defined]
    for screen in app.screen_stack:
        if getattr(screen, "loaded", False) and hasattr(screen, "draw_formulas"):
            screen.draw_formulas()
    app.refresh(layout=True)


def step_size(app: App, step: int, send: Callable[[str], None]) -> float | None:
    """Make the text of the app's kitty window bigger or smaller by a point; remembered,
    and given back to kitty's own size when the app ends. 0 goes back to kitty's size."""
    if _not_kitty(app) or _deaf(app):
        return None
    catalog = app.catalog  # type: ignore[attr-defined]
    if step == 0:
        catalog.set_meta("font_size", "")
        send(font.leaving() or font.size_request(0))
        app.set_timer(0.5, lambda: relayout(app))
        return font.size()
    stored = catalog.get_meta("font_size", "")
    points = round(min(font.LARGEST, max(font.SMALLEST, (float(stored) if stored else font.size()) + step)), 1)
    catalog.set_meta("font_size", f"{points:g}")
    send(font.sized(points))
    app.set_timer(0.5, lambda: relayout(app))
    return points


def on_start(app: App, send: Callable[[str], None]) -> None:
    """Wear the size remembered, if any."""
    stored = app.catalog.get_meta("font_size", "")  # type: ignore[attr-defined]
    if stored and font.inside_kitty() and font.remote_control():
        send(font.sized(float(stored)))


def choose(app: App, send: Callable[[str], None]) -> None:
    """List the faces kitty has (asking it takes a moment), then show the chooser."""
    if _not_kitty(app):
        return

    def kept(family: str | None) -> None:
        if family is None:
            return
        name = family or "the terminal's own font"
        if not font.available():
            if font.remote_control():
                app.notify(f"Font: {name}, until kitty restarts (kfont in kitty's directory would keep it)")
            else:
                app.notify(f"Could not change the font: {font.REMOTE_CONTROL_HINT}", severity="error", timeout=8)
            return
        app.run_worker(lambda: _keep(app, family, send, name), thread=True, exclusive=True, group="font")

    def listed() -> None:
        installed = font.families()
        screen = FontScreen(installed, font.current(), send, lambda step: step_size(app, step, send), live=font.remote_control())
        app.call_from_thread(app.push_screen, screen, kept)

    app.run_worker(listed, thread=True, exclusive=True, group="font-list")


def _keep(app: App, family: str, send: Callable[[str], None], name: str) -> None:
    try:
        font.use(family)
    except (OSError, subprocess.SubprocessError) as exc:
        app.call_from_thread(app.notify, f"Could not keep the font: {exc}", severity="error", timeout=8)
        app.call_from_thread(send, font.restore())
        return
    app.call_from_thread(send, font.restore())  # the kept file, without the font tried
    app.call_from_thread(app.notify, f"Font: {name}")
    app.call_from_thread(app.set_timer, 0.5, lambda: relayout(app))
