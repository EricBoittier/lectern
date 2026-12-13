"""A terminal inside the app: the editor beside the text."""

from __future__ import annotations

import asyncio
import fcntl
import os
import pty
import re
import signal
import struct
import subprocess
import sys
import termios
import unicodedata
from typing import Callable

import pyte
from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget

# Sequences pyte would print or misread: strings (DCS, APC, PM), key protocols,
# and queries with private markers.
_UNKNOWN = re.compile(
    rb"\x1b[P_^X].*?(?:\x1b\\|\x9c)|\x1b\[[<>=][0-9;:]*[ -/]*[@-~]|\x1b\[\?[0-9;]*\$p|\x1b\[[0-9;]* q|\x1b\[[?]u", re.S
)
_UNFINISHED = re.compile(rb"\x1b(?:[P_^X\]][^\x07\x1b]*(?:\x1b)?|\[[0-?]*[ -/]*)?$", re.S)
_MAX_UNFINISHED = 100_000
_COLOURS = {
    "black": "#3b4252", "red": "#e06c75", "green": "#98c379", "brown": "#e5c07b", "blue": "#61afef", "magenta": "#c678dd",
    "cyan": "#56b6c2", "white": "#d8dee9", "brightblack": "#6b7280", "brightred": "#ff7b86", "brightgreen": "#b5e890",
    "brightbrown": "#ffd68a", "brightyellow": "#ffd68a", "brightblue": "#86c5ff", "brightmagenta": "#e2a1f2",
    "brightcyan": "#7fe0ea", "brightwhite": "#ffffff", "bfightmagenta": "#e2a1f2",
}
_KEYS = {
    "enter": "\r", "tab": "\t", "escape": "\x1b", "backspace": "\x7f", "delete": "\x1b[3~", "insert": "\x1b[2~",
    "shift+tab": "\x1b[Z", "pageup": "\x1b[5~", "pagedown": "\x1b[6~", "space": " ", "ctrl+space": "\x00", "ctrl+@": "\x00",
    "f1": "\x1bOP", "f2": "\x1bOQ", "f3": "\x1bOR", "f4": "\x1bOS", "f5": "\x1b[15~", "f6": "\x1b[17~", "f7": "\x1b[18~",
    "f8": "\x1b[19~", "f9": "\x1b[20~", "f10": "\x1b[21~", "f11": "\x1b[23~", "f12": "\x1b[24~", "shift+enter": "\r",
    "ctrl+left_square_bracket": "\x1b", "ctrl+right_square_bracket": "\x1d", "ctrl+backslash": "\x1c", "ctrl+underscore": "\x1f",
}
# Keys that leave the editor for the text.
LEAVE = {"alt+h", "alt+left"}
LEAVE_AFTER_CTRL_W = {"h", "ctrl+h", "left", "backspace"}  # terminals send ctrl+h as backspace
_CURSOR = {"up": "A", "down": "B", "right": "C", "left": "D", "home": "H", "end": "F"}
_MODIFIERS = {"shift": 1, "alt": 2, "ctrl": 4}
_APPLICATION_CURSOR = 1 << 5  # how pyte stores private mode 1
_BRACKETED_PASTE = 2004 << 5
# The child must make the terminal its own before it becomes the editor.
_LAUNCHER = "import fcntl,os,sys,termios;fcntl.ioctl(0,termios.TIOCSCTTY,0);os.execvp(sys.argv[1],sys.argv[1:])"


def key_bytes(key: str, character: str | None, application: bool = False) -> bytes:
    """What a terminal would send for a key press."""
    *modifiers, name = key.split("+") if key != "+" else ["+"]
    if key in _KEYS:
        return _KEYS[key].encode()
    if name in _CURSOR:
        if modifiers:
            code = 1 + sum(_MODIFIERS.get(modifier, 0) for modifier in modifiers)
            return f"\x1b[1;{code}{_CURSOR[name]}".encode()
        return f"\x1b{'O' if application else '['}{_CURSOR[name]}".encode()
    if modifiers == ["ctrl"] and len(name) == 1 and "a" <= name.lower() <= "z":
        return bytes([ord(name.lower()) & 0x1F])
    if "alt" in modifiers:
        rest = key.replace("alt+", "", 1)
        return b"\x1b" + key_bytes(rest, rest if len(rest) == 1 else None, application)
    if character:
        return character.encode()
    if len(name) == 1:
        return name.encode()
    # Punctuation can arrive as a key name alone (kitty's keyboard protocol
    # omits the text, as dictation does): "full_stop" is ".", "comma" is ","
    try:
        return unicodedata.lookup(name.replace("_", " ").upper()).encode()
    except KeyError:
        return b""


class _Screen(pyte.Screen):
    """Answers queries through the pane."""

    reply: Callable[[str], None] = staticmethod(lambda data: None)  # type: ignore[assignment]

    def write_process_input(self, data: str) -> None:
        self.reply(data)

    def report_device_attributes(self, mode: int = 0, **kwargs) -> None:
        if not kwargs.get("private"):
            super().report_device_attributes(mode)

    def select_graphic_rendition(self, *attrs, **kwargs) -> None:
        super().select_graphic_rendition(*attrs)


class TerminalPane(Widget, can_focus=True):
    """Runs a program and shows its screen."""

    DEFAULT_CSS = """
    TerminalPane { width: 1fr; height: 1fr; border-left: solid $primary; display: none; }
    TerminalPane.visible { display: block; }
    TerminalPane:focus { border-left: thick $accent; }
    """

    class Exited(Message):
        """The program has ended."""

    class FocusTextRequested(Message):
        """The user wants back to the text."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.leave_with_ctrl_w = True
        self._window_key = False  # ctrl+w was pressed
        self._outbox = bytearray()  # input the program has not taken yet
        self._writing = False  # waiting for the terminal to take more
        self._drag: tuple[int, int] | None = None  # where a mouse drag began
        self._selected: tuple[tuple[int, int], tuple[int, int]] | None = None
        self._process: subprocess.Popen | None = None
        self._fd: int | None = None
        self._screen = _Screen(80, 24)
        self._stream = pyte.ByteStream(self._screen)
        self._pending = b""
        self._styles: dict[tuple, Style] = {}
        self._waiting: list[str] | None = None  # a command to run once there is a size

    # -- process -----------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._process is not None or self._waiting is not None

    def run(self, command: list[str]) -> None:
        """Start a program, when the pane has been laid out."""
        self.add_class("visible")
        self._waiting = command
        self.call_after_refresh(self._start)

    def _start(self) -> None:
        if self._waiting is None or self._process is not None or self.size.width < 2 or self.size.height < 2:
            return
        command, self._waiting = self._waiting, None
        columns, rows = self._columns_rows()
        self._screen = _Screen(columns, rows)
        self._screen.reply = lambda data: self.write(data.encode())  # type: ignore[method-assign]
        self._stream = pyte.ByteStream(self._screen)
        self._pending = b""
        outer, inner = pty.openpty()
        self._fd = outer
        self._set_size(columns, rows)
        environment = {
            name: value for name, value in os.environ.items()
            # what belongs to the terminal outside would mislead the program
            if not name.startswith(("KITTY", "TMUX", "GHOSTTY", "WEZTERM")) and name not in ("NVIM", "TERMINFO", "TERM_PROGRAM", "LINES", "COLUMNS")
        }
        environment |= {"TERM": "xterm-256color", "COLORTERM": "truecolor"}
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-I", "-c", _LAUNCHER, *command],
                stdin=inner, stdout=inner, stderr=inner, env=environment, start_new_session=True, close_fds=True,
            )
        finally:
            os.close(inner)
        os.set_blocking(outer, False)
        asyncio.get_running_loop().add_reader(outer, self._read)

    def _read(self) -> None:
        if self._fd is None:
            return
        try:
            data = os.read(self._fd, 65536)
        except BlockingIOError:
            return
        except OSError:  # how Linux says that the other side is closed
            data = b""
        if not data:
            self._ended()
            return
        self.feed(data)

    def feed(self, data: bytes) -> None:
        """Interpret output of the program."""
        data = _UNKNOWN.sub(b"", self._pending + data)
        self._pending = b""
        tail = _UNFINISHED.search(data)
        if tail and len(tail.group(0)) < _MAX_UNFINISHED:
            self._pending = tail.group(0)
            data = data[: tail.start()]
        self._stream.feed(data)
        self.refresh()

    def _ended(self) -> None:
        self.stop()
        self.remove_class("visible")
        self.post_message(self.Exited())

    def stop(self) -> None:
        """End the program, if it runs."""
        self._waiting = None
        fd, process = self._fd, self._process
        self._fd = self._process = None
        self._outbox.clear()
        if fd is not None:
            try:
                loop = asyncio.get_running_loop()
                loop.remove_reader(fd)
                if self._writing:
                    loop.remove_writer(fd)
            except RuntimeError:
                pass
            self._writing = False
            os.close(fd)
        if process is not None:
            try:
                process.wait(0.3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGHUP)
                    process.wait(1)
                except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
                    process.kill()

    def on_unmount(self) -> None:
        self.stop()

    def write(self, data: bytes) -> None:
        """Send bytes to the program, all of them and in order.

        A terminal's input buffer is small (about 1 kB on macOS): what does not
        fit now waits and goes when the program has read some. Dropping it would
        lose, say, the end of a bracketed paste, and the editor would then take
        every key after it, esc too, as pasted text.
        """
        if self._fd is None or not data:
            return
        self._outbox += data
        self._flush()

    def _flush(self) -> None:
        fd = self._fd
        if fd is None:
            self._outbox.clear()
            return
        while self._outbox:
            try:
                sent = os.write(fd, self._outbox)
            except BlockingIOError:
                break
            except OSError:  # the program has gone
                self._outbox.clear()
                break
            del self._outbox[:sent]
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._outbox and not self._writing:
            loop.add_writer(fd, self._flush)
            self._writing = True
        elif not self._outbox and self._writing:
            loop.remove_writer(fd)
            self._writing = False

    # -- size --------------------------------------------------------------

    def _columns_rows(self) -> tuple[int, int]:
        return max(2, self.size.width), max(2, self.size.height)

    def _set_size(self, columns: int, rows: int) -> None:
        if self._fd is not None:
            fcntl.ioctl(self._fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))

    def on_resize(self) -> None:
        if self._waiting is not None:
            self._start()
        elif self._process is not None:
            columns, rows = self._columns_rows()
            if (columns, rows) != (self._screen.columns, self._screen.lines):
                self._screen.resize(rows, columns)
                self._set_size(columns, rows)
                try:
                    os.killpg(self._process.pid, signal.SIGWINCH)
                except (ProcessLookupError, PermissionError):
                    pass
            self.refresh()

    # -- input -------------------------------------------------------------

    def press(self, key: str, character: str | None) -> None:
        """Handle a key. The app calls this directly, so that no binding sees it.

        ``alt+h`` (``˙`` when macOS's option key types characters) and Vim's
        ``ctrl+w h`` go back to the text; ``ctrl+w`` before any other key is
        passed on, so that the editor's own window commands still work.
        """
        application = _APPLICATION_CURSOR in self._screen.mode
        if self._window_key:
            self._window_key = False
            if key in LEAVE_AFTER_CTRL_W:
                self.post_message(self.FocusTextRequested())
                return
            self.write(key_bytes("ctrl+w", None))
        elif key == "ctrl+w" and self.leave_with_ctrl_w:
            self._window_key = True
            return
        if key in LEAVE or character == "˙":
            self.post_message(self.FocusTextRequested())
            return
        self.write(key_bytes(key, character, application))

    def on_paste(self, event: events.Paste) -> None:
        event.stop()
        content = event.text.replace("\x1b", "")
        if _BRACKETED_PASTE in self._screen.mode:
            content = f"\x1b[200~{content}\x1b[201~"
        self.write(content.encode())

    def on_click(self) -> None:
        self.focus()

    # -- selecting with the mouse: copied at once, as terminal assistants do --

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1 and self._process is not None:
            self._drag = (event.x, event.y)
            self._selected = None
            self.capture_mouse()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._drag is not None and (event.x, event.y) != self._drag:
            self._selected = (self._drag, (event.x, event.y))
            self.refresh()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._drag is None:
            return
        self.release_mouse()
        self._drag = None
        copied = self.selected_text()
        if copied.strip():
            self.app.copy_to_clipboard(copied)
            self.notify(f"📋 copied {len(copied):,} characters", timeout=1.5)
        self._selected = None
        self.refresh()

    def _span(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self._selected is None:
            return None
        (x0, y0), (x1, y1) = self._selected
        return ((y0, x0), (y1, x1)) if (y0, x0) <= (y1, x1) else ((y1, x1), (y0, x0))

    def _in_selection(self, x: int, y: int) -> bool:
        span = self._span()
        return span is not None and span[0] <= (y, x) <= span[1]

    def selected_text(self) -> str:
        """The characters between the ends of the drag, lines without trailing spaces."""
        span = self._span()
        if span is None:
            return ""
        (y0, x0), (y1, x1) = span
        lines = []
        for y in range(max(0, y0), min(y1, self._screen.lines - 1) + 1):
            row = self._screen.buffer[y]
            start = x0 if y == y0 else 0
            end = x1 if y == y1 else self._screen.columns - 1
            lines.append("".join(row[x].data for x in range(start, min(end, self._screen.columns - 1) + 1)).rstrip())
        return "\n".join(lines)

    # -- rendering ---------------------------------------------------------

    def _style(self, char: pyte.screens.Char, cursor: bool) -> Style:
        key = (char.fg, char.bg, char.bold, char.italics, char.underscore, char.reverse, char.strikethrough, cursor)
        style = self._styles.get(key)
        if style is None:
            style = self._styles[key] = Style(
                color=self._colour(char.fg), bgcolor=self._colour(char.bg), bold=char.bold or None, italic=char.italics or None,
                underline=char.underscore or None, strike=char.strikethrough or None, reverse=(char.reverse != cursor) or None,
            )
        return style

    @staticmethod
    def _colour(name: str) -> str | None:
        if name == "default":
            return None
        if re.fullmatch(r"[0-9a-fA-F]{6}", name):
            return "#" + name
        return _COLOURS.get(name)

    def render_line(self, y: int) -> Strip:
        base = self.rich_style
        width = self.size.width
        if y >= self._screen.lines or self._process is None:
            return Strip.blank(width, base)
        row = self._screen.buffer[y]
        cursor = self._screen.cursor
        show_cursor = self.has_focus and not cursor.hidden and cursor.y == y
        segments: list[Segment] = []
        for x in range(self._screen.columns):
            char = row[x]
            if not char.data:  # the second half of a wide character
                continue
            style = base + self._style(char, show_cursor and x == min(cursor.x, self._screen.columns - 1))
            if self._selected is not None and self._in_selection(x, y):
                style += Style(reverse=True)
            segments.append(Segment(char.data if char.data.isprintable() else " ", style))
        return Strip(Segment.simplify(segments)).adjust_cell_length(width, base)
