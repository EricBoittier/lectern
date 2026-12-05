"""The playground screen: the editor on one side, what the code does on the other.

Saving in the editor runs the project (or renders it) at once; the output
streams in with its colours, errors can be walked with ``]e`` ``[e`` and opened
in the editor with ``enter``, and pictures the program makes are drawn.

``PlaygroundActions`` is mixed into the app: the ``space y`` menu, and
``try_in_playground`` for "try this" from a page of documentation (see its
docstring).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from rich.console import Console
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.geometry import Size
from textual.message import Message
from textual.screen import Screen
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widgets import Header, Static

from lectern import code, editor, graphics, pictures, playground
from lectern.graphics import Picture
from lectern.playground import Diagnostic, Location, Project
from lectern.runner import Run
from lectern.terminal import TerminalPane

DEBOUNCE = 0.15  # seconds a save must settle before the run
WATCH = 0.25


@dataclass
class Entry:
    """A piece of the output: text, maybe pointing into the sources, or a picture."""

    text: Text | None = None
    where: Location | None = None
    level: str = ""  # "error", "warning" or ""
    picture: Picture | None = None  # with kitty's graphics
    cells: list[list[Segment]] | None = None  # drawn with characters
    lines: list[tuple[list[Segment], int]] = field(default_factory=list)


class OutputPane(ScrollView, can_focus=True):
    """Lines of output and pictures; a cursor line for walking errors."""

    DEFAULT_CSS = """
    OutputPane { width: 1fr; height: 1fr; border: round $panel; padding: 0 1; }
    OutputPane:focus { border: round $accent; }
    """

    class PicturesPlaced(Message):
        def __init__(self, pictures: list[Picture]) -> None:
            super().__init__()
            self.pictures = pictures

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.entries: list[Entry] = []
        self.lines: list[tuple[list[Segment], int]] = []  # segments, entry index
        self.cursor = 0
        self._width = 0
        self._bracket = ""  # "[" or "]" waiting for "e"

    # -- content -----------------------------------------------------------

    def clear(self) -> None:
        self.entries = []
        self.cursor = 0
        self._relayout()
        self.scroll_to(0, 0, animate=False)

    def add(self, entry: Entry, follow: bool = True) -> None:
        at_end = self.scroll_offset.y >= self.max_scroll_y - 1
        self.entries.append(entry)
        index = len(self.entries) - 1
        self._lay(entry, index, self._content_width())
        self.lines.extend((segments, index) for segments, _ in entry.lines)
        self.virtual_size = Size(self._content_width(), len(self.lines))
        self.refresh()
        if follow and at_end:
            self.scroll_end(animate=False)
        self._announce([entry])

    def set_entries(self, entries: list[Entry]) -> None:
        self.entries = entries
        self.cursor = min(self.cursor, max(0, len(entries) - 1))
        self._relayout()

    def text(self) -> str:
        return "\n".join(entry.text.plain for entry in self.entries if entry.text is not None)

    # -- layout ------------------------------------------------------------

    def _content_width(self) -> int:
        return max(10, self.scrollable_content_region.width or self.size.width or 80)

    def _lay(self, entry: Entry, index: int, width: int) -> None:
        if entry.picture is not None:
            fitted = entry.picture.fit(width)
            base = Style()
            entry.lines = [(fitted.row(row, base), index) for row in range(fitted.rows)]
        elif entry.cells is not None:
            entry.lines = [(row[:width], index) for row in entry.cells]
        else:
            console = self.app.console if self.is_attached else Console(width=width)
            text = entry.text or Text()
            wrapped = text.wrap(console, width) if text.plain else [Text("")]
            entry.lines = [(list(line.render(console)), index) for line in wrapped]

    def _relayout(self) -> None:
        width = self._content_width()
        self._width = width
        self.lines = []
        for index, entry in enumerate(self.entries):
            self._lay(entry, index, width)
            self.lines.extend(entry.lines)
        self.virtual_size = Size(width, len(self.lines))
        self.refresh()
        self._announce(self.entries)

    def _announce(self, entries: list[Entry]) -> None:
        shown = [entry.picture.fit(self._content_width()) for entry in entries if entry.picture is not None]
        if shown:
            self.post_message(self.PicturesPlaced(shown))

    def on_resize(self) -> None:
        if self._content_width() != self._width:
            self._relayout()

    def render_line(self, y: int) -> Strip:
        index = y + int(self.scroll_offset.y)
        width = self.scrollable_content_region.width or self.size.width
        base = self.rich_style
        if index >= len(self.lines):
            return Strip.blank(width, base)
        segments, entry = self.lines[index]
        strip = Strip(segments).apply_style(base).adjust_cell_length(width, base)
        if self.has_focus and index == self.cursor and self.entries[entry].picture is None:
            strip = strip.apply_style(Style(bgcolor="grey23"))
        return strip

    # -- moving ------------------------------------------------------------

    class Jump(Message):
        def __init__(self, where: Location) -> None:
            super().__init__()
            self.where = where

    def _move_to(self, line: int) -> None:
        self.cursor = max(0, min(line, len(self.lines) - 1))
        self.scroll_to_region_line(self.cursor)
        self.refresh()

    def scroll_to_region_line(self, line: int) -> None:
        top, height = int(self.scroll_offset.y), self.scrollable_content_region.height or self.size.height
        if line < top:
            self.scroll_to(y=line, animate=False)
        elif line >= top + height:
            self.scroll_to(y=line - height + 1, animate=False)

    def located(self) -> list[int]:
        """The first line of each entry that points into the sources, errors first if any."""
        firsts: dict[int, int] = {}
        for number, (_, entry) in enumerate(self.lines):
            firsts.setdefault(entry, number)
        pointing = [i for i, entry in enumerate(self.entries) if entry.where is not None]
        errors = [i for i in pointing if self.entries[i].level == "error"]
        return [firsts[i] for i in (errors or pointing) if i in firsts]

    def next_place(self, step: int) -> Location | None:
        """Move to the next (or previous) error and say where it points."""
        lines = self.located()
        if not lines:
            return None
        if step > 0:
            target = next((line for line in lines if line > self.cursor), lines[0])
        else:
            target = next((line for line in reversed(lines) if line < self.cursor), lines[-1])
        self._move_to(target)
        return self.entries[self.lines[target][1]].where

    def here(self) -> Location | None:
        if not self.lines:
            return None
        return self.entries[self.lines[self.cursor][1]].where

    def on_key(self, event) -> None:
        key = event.key
        if self._bracket:
            step, self._bracket = (1 if self._bracket == "]" else -1), ""
            if key == "e":
                event.stop()
                where = self.next_place(step)
                if where:
                    self.post_message(self.Jump(where))
                return
        moves = {"j": 1, "down": 1, "k": -1, "up": -1, "ctrl+d": 10, "ctrl+u": -10, "pagedown": 20, "pageup": -20}
        if key in ("right_square_bracket", "left_square_bracket"):
            self._bracket = "]" if key == "right_square_bracket" else "["
        elif key in moves:
            self._move_to(self.cursor + moves[key])
        elif key in ("g", "home"):
            self._move_to(0)
        elif key in ("G", "end"):
            self._move_to(len(self.lines) - 1)
        elif key == "enter":
            where = self.here()
            if where:
                self.post_message(self.Jump(where))
        else:
            return
        event.stop()

    def on_click(self, event) -> None:
        self.focus()
        offset = event.get_content_offset(self)
        if offset is not None:
            self._move_to(int(self.scroll_offset.y) + offset.y)


class PlaygroundScreen(Screen):
    """A project of the playground: the editor, and the output beside it."""

    BINDINGS = [
        Binding("r,ctrl+r", "run", "Run"),
        Binding("x", "stop", "Stop"),
        Binding("w", "toggle_watch", "Run on save"),
        Binding("e,i,tab", "focus_editor", "Editor"),
        Binding("s", "swap", "Swap sides"),
        Binding("z", "zoom", "Zoom"),
        Binding("plus,greater_than_sign", "grow(1)", "Wider output"),
        Binding("minus,less_than_sign", "grow(-1)", "Narrower output"),
        Binding("y", "copy", "Copy output"),
        Binding("n", "app.playground_new", "New"),
        Binding("o", "app.playground_open", "Projects"),
        Binding("escape,q", "leave", "Back"),
    ]

    DEFAULT_CSS = """
    PlaygroundScreen #play-panes { height: 1fr; }
    PlaygroundScreen TerminalPane { border: round $panel; }
    PlaygroundScreen TerminalPane:focus { border: round $accent; }
    PlaygroundScreen #play-status { height: 1; padding: 0 1; }
    PlaygroundScreen #play-hint { height: 1; color: $text-muted; padding: 0 1; }
    PlaygroundScreen .hidden { display: none; }
    """

    HINT = "alt+h or ctrl+w h: to the output · r run · ]e [e errors · enter jump · s swap · z zoom · +/- width · q back"

    def __init__(self, project: Project, run_now: bool = True, note: str = "") -> None:
        super().__init__()
        self.project = project
        self.server = editor.server_path()
        self.title = f"Playground · {project.kind.label} · {project.name}"
        self.allowed = run_now  # code from a page waits for r
        self.note = note
        self.watching = True
        self.share = 50  # percent of the width for the output
        self.zoom = 0  # 0 both, 1 output only, 2 editor only
        self._run: Run | None = None
        self._generation = 0
        self._stamp = playground.stamp(project.folder)
        self._changed_at: float | None = None
        self._partial = ""
        self._program = ""  # the program's own output, for the pictures in it
        self._diagnostics: list[Entry] = []
        self._started = 0.0
        self._wall = 0.0
        self._shown: list[Picture] = []
        self._type_note = ""

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="play-panes"):
            yield TerminalPane(id="play-editor")
            yield OutputPane(id="play-output")
        yield Static("", id="play-status", markup=False)
        yield Static(self.HINT, id="play-hint", markup=False)
        from lectern.app import ActivityBar  # the app module imports this one

        yield ActivityBar()

    @property
    def terminal(self) -> TerminalPane:
        return self.query_one(TerminalPane)

    @property
    def output(self) -> OutputPane:
        return self.query_one(OutputPane)

    def on_mount(self) -> None:
        self.terminal.leave_with_ctrl_w = True
        try:
            self.terminal.run(editor.command(self.project.entry, server=self.server))
            self.terminal.focus()
        except (OSError, ValueError) as exc:
            self.notify(f"Could not open the editor: {exc}; set $EDITOR", severity="error", timeout=8)
            self.output.focus()
        self._apply_layout()
        self.set_interval(WATCH, self._watch)
        problem = playground.missing(self.project.kind)
        if problem:
            self._empty(problem)
        elif self.allowed:
            self.call_after_refresh(self.action_run)
        else:
            self._status(f"Not run yet · {self.note or 'code from a page'} · press r (in the output) to run it")
            self.output.add(Entry(Text.assemble(("Not run yet. ", "bold"), self.note or "", "\nRead it first; r runs it, and from then on every save does.")))

    def on_screen_resume(self) -> None:
        self.terminal.focus() if self.terminal.running else self.output.focus()
        self._send(self._shown)

    def on_screen_suspend(self) -> None:
        self._forget()

    def on_unmount(self) -> None:
        if self._run:
            self._run.stop()
        self._forget()

    # -- layout ------------------------------------------------------------

    def _apply_layout(self) -> None:
        editor_pane, output = self.terminal, self.output
        editor_pane.styles.width = "1fr"
        output.styles.width = f"{self.share}%"
        editor_pane.set_class(self.zoom == 1, "hidden")
        output.set_class(self.zoom == 2, "hidden")

    def action_grow(self, step: int) -> None:
        self.share = max(20, min(80, self.share + 5 * step))
        self._apply_layout()

    def action_swap(self) -> None:
        panes = self.query_one("#play-panes")
        panes.move_child(self.output, before=self.terminal) if panes.children[0] is self.terminal else panes.move_child(self.terminal, before=self.output)

    def action_zoom(self) -> None:
        self.zoom = (self.zoom + 1) % 3
        self._apply_layout()
        (self.output if self.zoom == 1 else self.terminal).focus()

    def action_focus_editor(self) -> None:
        if self.zoom == 1:
            self.zoom = 0
            self._apply_layout()
        if not self.terminal.running:
            try:
                self.terminal.run(editor.command(self.project.entry, server=self.server))
            except (OSError, ValueError) as exc:
                self.notify(f"Could not open the editor: {exc}; set $EDITOR", severity="error", timeout=8)
                return
        self.terminal.focus()

    def action_leave(self) -> None:
        leave = getattr(self.app, "leave_tab", None)  # to the tab shown before (see workspace)
        leave(self) if leave else self.app.pop_screen()

    @on(TerminalPane.FocusTextRequested)
    def _to_output(self) -> None:
        if self.zoom == 2:
            self.zoom = 0
            self._apply_layout()
        self.output.focus()

    @on(TerminalPane.Exited)
    def _editor_ended(self) -> None:
        self.output.focus()
        self._status("The editor has ended · e opens it again · q back")
        self.terminal.add_class("visible")

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self.output.text())
        self.notify("Output copied")

    # -- watching ----------------------------------------------------------

    def _watch(self) -> None:
        if not self.watching:
            return
        stamp = playground.stamp(self.project.folder)
        now = time.monotonic()
        if stamp != self._stamp:
            self._stamp, self._changed_at = stamp, now
            return
        if self._changed_at is not None and now - self._changed_at >= DEBOUNCE:
            self._changed_at = None
            if self.allowed:
                self.action_run()

    def action_toggle_watch(self) -> None:
        self.watching = not self.watching
        self.notify("Runs on every save" if self.watching else "Saves no longer run; r runs")

    # -- running -----------------------------------------------------------

    def _status(self, message: str, style: str = "") -> None:
        self.query_one("#play-status", Static).update(Text(message, style=style))

    def _empty(self, problem: str) -> None:
        self.output.clear()
        self.output.add(Entry(Text.assemble(("Cannot run this yet\n\n", "bold"), problem, "\n\nThe editor works meanwhile; r tries again.")))
        self._status(f"✗ {problem}", "bold red")

    def action_stop(self) -> None:
        if self._run and self._run.running:
            self._run.stop()
            self._status("Stopped")

    def action_run(self) -> None:
        """Run the project, or render it, stopping the run before."""
        self.allowed = True
        project = self.project
        problem = playground.missing(project.kind)
        if problem:
            self._empty(problem)
            return
        if self._run:
            self._run.stop()
        self._generation += 1
        generation = self._generation
        self._forget()
        self._shown = []
        self.output.clear()
        self._partial, self._program, self._diagnostics, self._type_note = "", "", [], ""
        self._started, self._wall = time.monotonic(), time.time()
        if project.kind.id == "markdown":
            self._status("Rendering…")
            self._render_markdown(generation)
            return
        words = playground.command(project)
        assert words is not None
        playground.clear_renders(project)
        verb = "Compiling and running" if project.kind.id == "rust" else "Rendering" if project.kind.id in ("typst", "mermaid") else "Running"
        self._status(f"{verb} {' '.join(words[:2])}…")
        self._run = self._start(words, generation, lambda code, late: self._ended(generation, code, late), project.kind.timeout)

    def _start(self, words: list[str], generation: int, done, timeout: float) -> Run:
        app = self.app

        def output(text: str) -> None:
            app.call_from_thread(self._received, generation, text)

        def finished(code: int | None, timed_out: bool) -> None:
            app.call_from_thread(done, code, timed_out)

        return Run(
            words, self.project.folder, output, finished, playground.environment(self.project, self.app.current_theme.dark),
            timeout, playground.LIMIT,
        ).start()

    def _received(self, generation: int, text: str) -> None:
        if generation != self._generation:
            return
        lines = (self._partial + text).split("\n")
        self._partial = lines.pop()
        for line in lines:
            self._line(line)

    def _line(self, line: str) -> None:
        line = line.rsplit("\r", 1)[-1] if "\r" in line.rstrip("\r") else line.rstrip("\r")
        folder = self.project.folder
        if self.project.kind.id == "rust":
            found = playground.cargo_message(line, folder)
            if found is None:
                return
            if isinstance(found, Diagnostic):
                entry = Entry(Text.from_ansi(found.text), found.where, found.level)
                self._diagnostics.append(entry)
                self.output.add(entry)
                return
        if self.project.kind.id == "typescript" and playground.tsc_noise(line):
            return  # tsc without @types/node
        self._program += line + "\n"
        if "<svg" in self._program and "</svg>" not in line and self._program.count("<svg") > self._program.count("</svg>"):
            return  # an SVG being printed: drawn when complete
        if "</svg>" in line:
            return
        where = playground.location(line, folder) or playground.tsc_location(line, folder)
        self.output.add(Entry(Text.from_ansi(line), where, "error" if where and playground.is_error(line) else ""))

    def _ended(self, generation: int, code: int | None, timed_out: bool) -> None:
        if generation != self._generation:
            return
        if self._partial:
            self._line(self._partial)
            self._partial = ""
        seconds = time.monotonic() - self._started
        if code is None and not timed_out:
            return  # stopped for a newer run
        if timed_out:
            self.output.add(Entry(Text(f"Stopped after {self.project.kind.timeout:.0f} s: it took too long.", style="bold red")))
        errors = sum(entry.level == "error" for entry in self._diagnostics)
        warnings = sum(entry.level == "warning" for entry in self._diagnostics)
        if code not in (0, None) and not errors:
            errors = 1
        verb = {"rust": "built and ran", "typst": "compiled", "mermaid": "drew"}.get(self.project.kind.id, "ran")
        if self.project.kind.id == "rust" and any(entry.level == "error" for entry in self._diagnostics):
            verb = "built"
        note = "timed out" if timed_out else f"exit {code}" if code else ""
        if self.project.kind.id == "typescript" and code == 0 and playground.tsc_command(self.project) is None:
            note = (note + " · " if note else "") + "types not checked (npm i -g typescript)"
        self._summary = (code == 0 and not timed_out, seconds, errors, warnings, verb, note)
        self._show_summary()
        self._collect(generation, self._program, self._wall)
        tsc = playground.tsc_command(self.project)
        if tsc and code is not None:
            self._run = self._start(tsc, generation, lambda c, t: self._typed(generation, c), 30.0)

    def _show_summary(self) -> None:
        ok, seconds, errors, warnings, verb, note = self._summary
        style = "bold green" if ok and not errors else "bold red"
        self._status(playground.summary(ok, seconds, errors, warnings, verb, note), style)

    def _typed(self, generation: int, code: int | None) -> None:
        if generation != self._generation:
            return
        if self._partial:
            self._line(self._partial)
            self._partial = ""
        found = [entry for entry in self.output.entries if entry.level == "error" and entry.text and " TS" in entry.text.plain]
        _, seconds, errors, warnings, verb, note = self._summary
        if found:
            self._summary = (False, seconds, errors + len(found), warnings, verb, note)
        self._show_summary()

    @work(thread=True, exclusive=True, group="playground-renders")
    def _collect(self, generation: int, program: str, since: float) -> None:
        try:
            _, found = playground.renders(self.project, program, since)
        except OSError as exc:
            self.app.call_from_thread(self.notify, f"Could not read what the program made: {exc}", severity="error")
            return
        entries = [entry for render in found if (entry := self._picture_entry(render.path, render.kind))]
        self.app.call_from_thread(self._pictures_ready, generation, entries)

    def _picture_entry(self, path: Path, kind: str) -> Entry | None:
        if kind == "html":
            from lectern import documents

            try:
                return Entry(Text(documents.fragment_text(path.read_text(encoding="utf-8", errors="replace"))))
            except (OSError, ValueError) as exc:
                return Entry(Text(f"{path.name}: {exc}", style="red"))
        width = max(10, self.output._content_width())
        try:
            if graphics.supported():
                cell = graphics.cell_size(self.app.size.width, self.app.size.height)
                return Entry(Text(path.name), picture=pictures.picture(path, cell, width, max(8, self.output.size.height - 2)))
            return Entry(Text(path.name), cells=pictures.half_blocks(path, width, max(8, self.output.size.height - 2)))
        except (OSError, ValueError) as exc:
            return Entry(Text(f"{path.name}: {exc}", style="red"), level="error")

    def _pictures_ready(self, generation: int, entries: list[Entry]) -> None:
        if generation != self._generation or not entries:
            return
        self.output.add(Entry(Text("")))
        for entry in entries:
            if entry.picture is not None:
                self.output.add(Entry(Text(entry.text.plain if entry.text else "", style="dim")))
                entry.text = None
            elif entry.cells is not None and entry.text is not None:
                self.output.add(Entry(Text(entry.text.plain, style="dim")))
                entry.text = None
            self.output.add(entry, follow=False)
        if any(entry.picture or entry.cells for entry in entries):
            self.output.scroll_to(y=max(0, len(self.output.lines) - self.output.size.height), animate=False)

    # -- Markdown --------------------------------------------------------------

    @work(thread=True, exclusive=True, group="playground-markdown")
    def _render_markdown(self, generation: int) -> None:
        try:
            source = self.project.entry.read_text(encoding="utf-8")
            paras, formulas = playground.markdown(source)
        except (OSError, ValueError) as exc:
            self.app.call_from_thread(self._empty, f"Could not read {self.project.entry.name}: {exc}")
            return
        drawn: dict[int, Picture] = {}
        if formulas and graphics.supported():
            cell = graphics.cell_size(self.app.size.width, self.app.size.height)
            colour = self.app.get_css_variables().get("foreground", "#d8dee9")
            drawn = graphics.formulas(formulas, cell, colour)
        entries: list[Entry] = []
        for number, para in enumerate(paras):
            if number in drawn:
                entries.append(Entry(picture=drawn[number]))
            elif number in formulas or para.startswith("  "):
                entries.append(Entry(Text(para, style="italic" if number in formulas else "")))
            elif para.isupper() or (len(para) < 80 and para == para.upper() and any(c.isalpha() for c in para)):
                entries.append(Entry(Text(para, style="bold")))
            else:
                entries.append(Entry(Text(para)))
            entries.append(Entry(Text("")))
        seconds = time.monotonic() - self._started
        self.app.call_from_thread(self._markdown_ready, generation, entries, len(formulas), seconds)

    def _markdown_ready(self, generation: int, entries: list[Entry], formulas: int, seconds: float) -> None:
        if generation != self._generation:
            return
        self.output.set_entries(entries)
        self._shown = [entry.picture for entry in entries if entry.picture]
        self._status(f"✓ rendered {seconds:.1f} s · {formulas} formula{'' if formulas == 1 else 's'}", "bold green")

    # -- pictures and jumping ------------------------------------------------------

    @on(OutputPane.PicturesPlaced)
    def _placed(self, event: OutputPane.PicturesPlaced) -> None:
        known = {picture.id for picture in self._shown}
        self._shown = [*self._shown, *(picture for picture in event.pictures if picture.id not in known)]
        self._send(event.pictures)

    def _send(self, shown: list[Picture]) -> None:
        send = getattr(self.app, "send_pictures", None)
        if shown and send is not None:
            send(shown)

    def _forget(self) -> None:
        """Delete the pictures of the last run from the terminal."""
        sent = getattr(self.app, "_sent", None)
        write = getattr(self.app, "_write", None)
        if not self._shown or sent is None or write is None:
            return
        gone = [sent.pop(picture.id) for picture in self._shown if picture.id in sent]
        if gone:
            write(graphics.forget(gone))

    @on(OutputPane.Jump)
    def _jump(self, event: OutputPane.Jump) -> None:
        where = event.where
        if not self.terminal.running or not editor.goto_position(self.server, where.path, where.line, where.column):
            self.notify(f"{where}: the editor cannot be told to go there (it needs Neovim)", timeout=4)
            return
        if self.zoom == 1:
            self.zoom = 0
            self._apply_layout()
        self.terminal.focus()


class PlaygroundActions:
    """The playground's commands; mixed into the app class.

    ``try_in_playground(content, hint, title)`` is the entry point for "try this":
    it makes a new project of the right language from ``content`` and opens
    it without running it; ``r`` runs. ``action_try_this`` does that with the
    code nearest the top of the page of the screen in front, if it has a
    ``view`` with ``paras`` and ``top_paragraph`` (the reader) and a ``book``.
    """

    def _playground_root(self) -> Path | None:
        try:
            setting = self.catalog.get_meta("playground_folder", "")  # type: ignore[attr-defined]
            return playground.root(self.notes.vault, setting)  # type: ignore[attr-defined]
        except OSError as exc:
            self.notify(f"Could not use the playground folder: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
            return None

    def _playground_screen(self) -> PlaygroundScreen | None:
        try:
            screen = self.get_screen("playground")  # type: ignore[attr-defined]
        except KeyError:
            return None
        return screen if isinstance(screen, PlaygroundScreen) else None

    def action_playground(self) -> None:
        """Back to the project being edited, else choose one."""
        screen = self._playground_screen()
        if screen is None:
            self.action_playground_open()
        elif self.screen is not screen:  # type: ignore[attr-defined]
            self.push_screen("playground")  # type: ignore[attr-defined]

    def action_playground_run(self) -> None:
        screen = self._playground_screen()
        if screen is None:
            self.action_playground_open()
            return
        if self.screen is not screen:  # type: ignore[attr-defined]
            self.push_screen("playground")  # type: ignore[attr-defined]
        screen.action_run()

    def open_playground(self, project: Project, run_now: bool = True, note: str = "") -> None:
        screen = self._playground_screen()
        if screen is not None:
            if screen.project.folder == project.folder and screen.terminal.running:
                if self.screen is not screen:  # type: ignore[attr-defined]
                    self.push_screen("playground")  # type: ignore[attr-defined]
                return
            if screen in self.screen_stack:  # type: ignore[attr-defined]
                while self.screen is not screen:  # type: ignore[attr-defined]
                    self.pop_screen()  # type: ignore[attr-defined]
                self.pop_screen()  # type: ignore[attr-defined]
            self.uninstall_screen("playground")  # type: ignore[attr-defined]
        screen = PlaygroundScreen(project, run_now, note)
        self.install_screen(screen, "playground")  # type: ignore[attr-defined]
        self.push_screen("playground")  # type: ignore[attr-defined]

    def _new_project(self, template: str, name: str = "", content: str | None = None) -> Project | None:
        base = self._playground_root()
        if base is None:
            return None
        try:
            return playground.create(base, name or playground.default_name(template), template, content)
        except OSError as exc:
            self.notify(f"Could not make the project: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
            return None

    def action_playground_new(self, initial: str = "") -> None:
        """A new project from a template."""
        from lectern.picker import Item, fuzzy

        items = [
            Item(Text.assemble((template.label, "bold"), (f"  {playground.KINDS[template.kind].entry}", "dim")), template.label, template.id)
            for template in playground.TEMPLATES.values()
        ]

        def show(value: str) -> Text:
            template = playground.TEMPLATES[value]
            kind = playground.KINDS[template.kind]
            problem = playground.missing(kind)
            head = Text(f"⚠ {problem}\n\n", style="bold yellow") if problem else Text()
            return head + Text(template.files.get(kind.entry, ""))

        def chosen(value: str) -> None:
            project = self._new_project(value)
            if project:
                self.open_playground(project)

        self._pick(self.action_playground_new, "Playground · new from a template", fuzzy(items), show, chosen, initial)  # type: ignore[attr-defined]

    def action_playground_open(self, initial: str = "") -> None:
        """The projects; a new name starts one from a template."""
        from lectern.picker import Item, fuzzy

        base = self._playground_root()
        if base is None:
            return
        found = playground.projects(base)
        items = [
            Item(Text.assemble(project.name, (f"  {project.kind.label}", "dim")), f"{project.name} {project.kind.label}", project)
            for project in found
        ]

        def find(prompt: str, tick) -> list[Item]:
            out = fuzzy(items)(prompt, tick)
            name = prompt.strip()
            if name and not any(project.name == playground.slug(name) for project in found):
                out += [
                    Item(Text.assemble(("+ new ", "bold"), template.label, ": ", (name, "bold")), f"{name} {template.label}", (template.id, name))
                    for template in playground.TEMPLATES.values()
                ]
            elif not name:
                out += [Item(Text("+ new from a template…", style="bold"), "new", "templates")]
            return out

        def show(value) -> Text:
            if isinstance(value, Project):
                try:
                    return Text(value.entry.read_text(encoding="utf-8")[:20_000])
                except OSError as exc:
                    return Text(str(exc))
            if value == "templates":
                return Text("Choose a template", style="dim")
            return Text(f"A new project “{playground.slug(value[1])}” in {base}", style="dim")

        def chosen(value) -> None:
            if isinstance(value, Project):
                self.open_playground(value)
            elif value == "templates":
                self.action_playground_new()
            else:
                project = self._new_project(value[0], value[1])
                if project:
                    self.open_playground(project)

        self._pick(self.action_playground_open, f"Playground · {base}", find, show, chosen, initial, "a project, or a name for a new one")  # type: ignore[attr-defined]

    def try_in_playground(self, content: str, hint: str = "", title: str = "") -> Project | None:
        """Copy code into a new project of its language and open it, not yet run.

        ``hint`` helps tell the language (``"rust"``, ``"TypeScript · Handbook"``,
        a fence's info string); else it is guessed from the code. Running waits
        for ``r``, so that nobody runs code from a page they have not read.
        """
        language = playground.guess_language(content, hint)
        if language == "markdown" and not hint:
            language = "typescript"
        content = playground.prepare(content, language)
        template = playground.template_for(language)
        name = f"try-{playground.slug(title)[:30]}" if title else f"try-{language}"
        project = self._new_project(template, name, content)
        if project:
            self.open_playground(project, run_now=False, note=f"Code from “{title}”." if title else "Code from a page.")
        return project

    def action_try_this(self) -> None:
        """The code nearest the top of the page, in the playground."""
        screen = self.screen  # type: ignore[attr-defined]
        view, book = getattr(screen, "view", None), getattr(screen, "book", None)
        paras = getattr(view, "paras", None)
        if not paras:
            self.notify("Open a page with code first, such as one of the Docs tab")  # type: ignore[attr-defined]
            return
        content = playground.snippet(paras, getattr(view, "top_paragraph", 0))
        if content is None:
            self.notify("No code on this page")  # type: ignore[attr-defined]
            return
        hint = " ".join(filter(None, [getattr(book, "subjects", ""), getattr(book, "key", ""), code.language(getattr(screen, "raw", "") or "") or ""]))
        self.try_in_playground(content, hint, getattr(book, "short_title", ""))
