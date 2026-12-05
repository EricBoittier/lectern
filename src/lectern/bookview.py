"""The widget that shows a text: wrapping, search, highlights and selection."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right

from rich.cells import cell_len
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.geometry import Size
from textual.message import Message
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.timer import Timer

from lectern import text
from lectern.aids import Aids, reading_time
from lectern.annotations import COLOURS, Annotation, Position, span_text
from lectern.code import Styler
from lectern.graphics import PLACEHOLDER, Picture
from lectern.query import smartcase

# Black on a pastel reads well on dark and light terminals alike.
HIGHLIGHT_STYLES = {
    "yellow": Style(color="black", bgcolor="#f2d86b"),
    "green": Style(color="black", bgcolor="#9bd68a"),
    "blue": Style(color="black", bgcolor="#8fc4ee"),
    "pink": Style(color="black", bgcolor="#f0a6c8"),
}
_SENTENCE_END = re.compile(r"[.!?]+[\"'”’)\]»]*(?=\s)")


class BookView(ScrollView):
    """Renders a book's paragraphs, wrapped to the widget width."""

    can_focus = True

    DEFAULT_CSS = """
    BookView {
        width: 1fr;
        height: 1fr;
        max-width: 92;
        padding: 0 1;
    }
    """

    class Scrolled(Message):
        pass

    class PicturesPlaced(Message):
        """The terminal must know these pictures in these sizes."""

        def __init__(self, pictures: list[Picture]) -> None:
            super().__init__()
            self.pictures = pictures

    class SelectionChanged(Message):
        """Selecting started, changed or ended."""

    class Marked(Message):
        """The user wants to do something with a passage."""

        def __init__(self, action: str, start: Position, end: Position, quote: str, colour: str = COLOURS[0]) -> None:
            super().__init__()
            self.action = action  # "highlight", "note", "copy" or "notebook"
            self.start = start
            self.end = end
            self.quote = quote
            self.colour = colour

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.paras: list[str] = []
        self.lines: list[tuple[int, str]] = []
        self.starts: list[int] = []  # offset of each line's text in its paragraph
        self.needle = ""
        self.matches: list[int] = []
        self.match_index = -1
        self.cursor: Position | None = None  # start of a word; None: not selecting
        self.anchor: Position | None = None  # where the selection began
        self.flash: str | None = None  # characters typed for a jump
        self._targets: dict[str, Position] = {}  # label -> position
        self.backdrop: list[list[str]] | None = None  # colours of the screen's cells
        self.pictures: dict[int, Picture] = {}  # displayed formulas, by paragraph
        self._picture_rows: dict[int, tuple[Picture, int]] = {}  # line -> row of a picture
        self.styler: Styler | None = None  # colours for program text
        self.aids: Aids | None = None  # weight and colour for prose
        self.pacing: Position | None = None  # the word the pacer is at
        self.pace = 200
        self._pacer: Timer | None = None
        self._highlights: dict[int, list[tuple[int, int, Style]]] = {}
        self._mouse_from: Position | None = None
        self._dragged = False
        self._wrap_width = 0
        self._pending_top: int | None = None

    # -- content -----------------------------------------------------------

    def set_paragraphs(self, paras: list[str], top_paragraph: int = 0) -> None:
        self.paras = paras
        self.styler = None
        self.cursor = self.anchor = self._mouse_from = self.flash = None
        self._targets = {}
        if self._pacer:
            self.stop_pacer()
        self._pending_top = top_paragraph
        self._rewrap()

    def _rewrap(self) -> None:
        """Wrap to the current width, keeping the top paragraph in place.

        Does nothing until the widget has been laid out with a real width;
        ``on_resize`` calls back once it has.
        """
        width = self._text_width()
        if width <= 0:
            return
        top = self._pending_top if self._pending_top is not None else self.top_paragraph
        self._pending_top = None
        self._wrap_width = width
        self.lines = self._spaced(text.wrap(self.paras, width))
        self._place_pictures(width)
        self.starts = text.line_starts(self.paras, self.lines)
        self.virtual_size = Size(width, len(self.lines))
        self.scroll_to_paragraph(top)
        self.refresh()
        self.post_message(self.Scrolled())

    def _spaced(self, lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
        """With a blank line between the lines of prose, if that is wanted."""
        if not self.aids or not self.aids.settings.enabled or self.aids.settings.spacing != "double" or self.styler:
            return lines
        out: list[tuple[int, str]] = []
        for index, (para, line) in enumerate(lines):
            out.append((para, line))
            following = lines[index + 1] if index + 1 < len(lines) else None
            if following and following[0] == para and following[1].strip() and line.strip() and "\n" not in self.paras[para]:
                out.append((para, ""))
            elif following and following[0] != para and not line.strip():
                out.append((para, ""))  # paragraphs stay further apart than lines
        return out

    # -- reading aids ------------------------------------------------------

    def set_aids(self, aids: Aids | None) -> None:
        """Change the reading aids, keeping the place."""
        on = aids is not None and aids.settings.enabled
        before = self._layout_key()
        self.aids = aids
        self.styles.max_width = aids.settings.width if on and aids else 92
        if aids:
            self.pace = aids.settings.pace
        if self.paras and self._layout_key() != before:
            self._rewrap()
        self.refresh()

    def _layout_key(self) -> tuple:
        settings = self.aids.settings if self.aids else None
        return (settings.enabled and settings.spacing == "double") if settings else False,

    def _in_focus(self, y: int) -> bool:
        """Whether a line is the one, or in the paragraph, to concentrate on."""
        assert self.aids is not None
        focus = self.aids.settings.focus
        if self.pacing:
            centre = self._line_of(self.pacing)
        elif self.cursor:
            centre = self._line_of(self.cursor)
        else:
            centre = int(self.scroll_offset.y) + min(self.size.height // 3, max(len(self.lines) - 1, 0))
            while centre > 0 and (centre >= len(self.lines) or not self.lines[centre][1].strip()):
                centre -= 1
        if focus == "line":
            return y == centre
        return self.lines[y][0] == self.lines[centre][0] if centre < len(self.lines) else True

    def toggle_pacer(self) -> None:
        if self._pacer:
            self.stop_pacer()
            return
        y = int(self.scroll_offset.y)
        while y < len(self.lines) and not self.lines[y][1].strip():
            y += 1
        if y < len(self.lines):
            self.pacing = self._word_start((self.lines[y][0], self.starts[y]))
            self._pace_on()

    def stop_pacer(self) -> None:
        if self._pacer:
            self._pacer.stop()
        self._pacer, self.pacing = None, None
        self.refresh()
        self.post_message(self.SelectionChanged())

    def _pace_on(self) -> None:
        if self.pacing is None:
            return
        para, start = self.pacing
        word = self.paras[para][start : self._word_end(self.pacing)]
        y, top, height = self._line_of(self.pacing), int(self.scroll_offset.y), self.size.height
        if y >= top + height * 3 // 4 or y < top:
            self.scroll_to(y=max(0, y - height // 4), animate=False, force=True)
        self.refresh()
        self._pacer = self.set_timer(reading_time(word, self.pace), self._pace_next)

    def _pace_next(self) -> None:
        following = self._next_word(self.pacing, 1) if self.pacing else None
        if following is None:
            self.stop_pacer()
            return
        self.pacing = following
        self._pace_on()

    def change_pace(self, amount: int) -> None:
        self.pace = min(800, max(60, self.pace + amount))
        self.post_message(self.SelectionChanged())

    def _place_pictures(self, width: int) -> None:
        """Put the rows of a picture in place of a formula's text."""
        self._picture_rows = {}
        if not self.pictures:
            return
        lines: list[tuple[int, str]] = []
        index = 0
        while index < len(self.lines):
            para = self.lines[index][0]
            end = index
            while end < len(self.lines) and self.lines[end][0] == para:
                end += 1
            picture = self.pictures.get(para)
            if picture is None:
                lines += self.lines[index:end]
            else:
                fitted = picture.fit(width - 4)
                for row in range(fitted.rows):
                    self._picture_rows[len(lines)] = (fitted, row)
                    lines.append((para, ""))
                lines.append((para, ""))
            index = end
        self.lines = lines
        self.resend_pictures()

    def resend_pictures(self) -> None:
        placed = [picture for picture, row in self._picture_rows.values() if row == 0]
        if placed:
            self.post_message(self.PicturesPlaced(placed))

    def set_pictures(self, pictures: dict[int, Picture]) -> None:
        if pictures != self.pictures:
            self.pictures = pictures
            if self.paras:
                self._rewrap()

    def _text_width(self) -> int:
        # Books always scroll, so reserve room for the vertical scrollbar.
        return self.size.width - self.styles.scrollbar_size_vertical

    def on_resize(self) -> None:
        if self.paras and self._text_width() != self._wrap_width:
            self._rewrap()

    # -- position ----------------------------------------------------------

    @property
    def top_paragraph(self) -> int:
        if not self.lines:
            return 0
        y = min(int(self.scroll_offset.y), len(self.lines) - 1)
        return self.lines[y][0]

    @property
    def percent(self) -> int:
        if not self.lines:
            return 0
        span = len(self.lines) - self.size.height
        if span <= 0:
            return 100
        return min(100, round(100 * self.scroll_offset.y / span))

    def scroll_to_paragraph(self, index: int) -> None:
        y = bisect_left(self.lines, index, key=lambda line: line[0])
        if y < len(self.lines):
            self.scroll_to(y=y, animate=False, force=True)
        else:
            self.scroll_end(animate=False)

    def scroll_to_position(self, position: Position) -> None:
        """Bring a position into view, with some context above it."""
        if self.lines:
            self.scroll_to(y=max(0, self._line_of(position) - 3), animate=False, force=True)

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self.post_message(self.Scrolled())

    def _line_of(self, position: Position) -> int:
        """The index of the line that shows a position."""
        keys = [(para, start) for (para, _), start in zip(self.lines, self.starts)]
        y = max(0, bisect_right(keys, position) - 1)
        while y > 0 and not self.lines[y][1].strip() and self.lines[y - 1][0] == self.lines[y][0]:
            y -= 1  # not the blank line after a paragraph
        return y

    def _position_at(self, y: int, column: int) -> Position | None:
        """The position shown at a terminal column of line ``y``."""
        if not 0 <= y < len(self.lines):
            return None
        para, line = self.lines[y]
        index, cells = 0, 0
        for index, char in enumerate(line):
            cells += cell_len(char)
            if cells > column:
                break
        else:
            index = len(line)
        indent = len(line) - len(line.lstrip())
        return para, self.starts[y] + max(0, index - indent)

    # -- search ------------------------------------------------------------

    def set_needle(self, needle: str) -> int:
        self.needle = needle.strip()
        self.matches = text.find(self.paras, self.needle)
        self.match_index = -1
        self.refresh()
        if self.matches:
            # jump to the first match at or after the current position
            top = self.top_paragraph
            index = next((i for i, p in enumerate(self.matches) if p >= top), 0)
            self.goto_match(index)
        return len(self.matches)

    def goto_match(self, index: int) -> None:
        if not self.matches:
            return
        self.match_index = index % len(self.matches)
        para = self.matches[self.match_index]
        fold = str if smartcase(self.needle) else str.lower
        offset = max(0, fold(self.paras[para]).find(fold(self.needle)))
        self.centre((para, offset))
        self.refresh()

    def centre(self, position: Position) -> None:
        """Scroll a position to the middle of the page."""
        if self.lines:
            y = self._line_of(position) - self.size.height // 2
            self.scroll_to(y=max(0, y), animate=False, force=True)

    def clear_search(self) -> None:
        self.needle, self.matches, self.match_index = "", [], -1
        self.refresh()

    def next_match(self) -> None:
        self.goto_match(self.match_index + 1)

    def previous_match(self) -> None:
        self.goto_match(self.match_index - 1)

    # -- highlights --------------------------------------------------------

    def set_highlights(self, items: list[Annotation]) -> None:
        self._highlights = {}
        for item in items:
            if not item.quote:
                continue
            style = HIGHLIGHT_STYLES.get(item.colour, HIGHLIGHT_STYLES[COLOURS[0]])
            if item.note:
                style += Style(underline=True)
            for para in range(item.paragraph, min(item.end_paragraph, len(self.paras) - 1) + 1):
                start = item.start if para == item.paragraph else 0
                end = item.end if para == item.end_paragraph else len(self.paras[para])
                self._highlights.setdefault(para, []).append((start, end, style))
        self.refresh()

    # -- selection ---------------------------------------------------------

    @property
    def selecting(self) -> bool:
        return self.cursor is not None

    @property
    def selection(self) -> tuple[Position, Position] | None:
        """The selected range; without an anchor, the sentence at the cursor."""
        if self.cursor is None:
            return None
        if self.anchor is None:
            return self._sentence(self.cursor)
        first, last = sorted((self.anchor, self.cursor))
        return first, (last[0], self._word_end(last))

    def start_selecting(self) -> None:
        y = int(self.scroll_offset.y)
        while y < len(self.lines) and not self.lines[y][1].strip():
            y += 1
        if y >= len(self.lines):
            return
        self.anchor = None
        self._set_cursor((self.lines[y][0], self.starts[y]))

    def stop_selecting(self) -> None:
        self.cursor = self.anchor = self._mouse_from = None
        self.refresh()
        self.post_message(self.SelectionChanged())

    def _set_cursor(self, position: Position, scroll: bool = True) -> None:
        self.cursor = self._word_start(position)
        if scroll:
            y, top, height = self._line_of(self.cursor), int(self.scroll_offset.y), self.size.height
            if y < top:
                self.scroll_to(y=y, animate=False, force=True)
            elif y >= top + height:
                self.scroll_to(y=y - height + 1, animate=False, force=True)
        self.refresh()
        self.post_message(self.SelectionChanged())

    def _words(self, para: int) -> list[tuple[int, int]]:
        return [match.span() for match in re.finditer(r"\S+", self.paras[para])]

    def _word_start(self, position: Position) -> Position:
        para, offset = position
        words = self._words(para)
        index = bisect_right([start for start, _ in words], offset) - 1
        return para, words[max(index, 0)][0] if words else 0

    def _word_end(self, position: Position) -> int:
        para, offset = position
        match = re.compile(r"\S*").match(self.paras[para], offset)
        return match.end() if match else offset

    def _sentence(self, position: Position) -> tuple[Position, Position]:
        para, offset = position
        content = self.paras[para]
        ends = [match.end() for match in _SENTENCE_END.finditer(content)] + [len(content)]
        index = bisect_right(ends, offset)
        start = ends[index - 1] if index else 0
        start += len(content[start:]) - len(content[start:].lstrip())
        return (para, start), (para, len(content[: ends[min(index, len(ends) - 1)]].rstrip()))

    def _move_word(self, step: int) -> None:
        assert self.cursor is not None
        found = self._next_word(self.cursor, step)
        if found:
            self._set_cursor(found)

    def _next_word(self, position: Position, step: int) -> Position | None:
        para, offset = position
        words = [start for start, _ in self._words(para)]
        index = bisect_right(words, offset) - 1 + step
        while not 0 <= index < len(words):
            para += 1 if step > 0 else -1
            if not 0 <= para < len(self.paras):
                return None
            words = [start for start, _ in self._words(para)]
            index = 0 if step > 0 else len(words) - 1
        return para, words[index]

    def _move_line(self, step: int) -> None:
        assert self.cursor is not None
        y = self._line_of(self.cursor)
        column = self.cursor[1] - self.starts[y]
        y += step
        while 0 <= y < len(self.lines) and not self.lines[y][1].strip():
            y += step
        if 0 <= y < len(self.lines):
            para, line = self.lines[y]
            self._set_cursor((para, self.starts[y] + min(column, max(len(line.strip()) - 1, 0))))

    def _move_paragraph(self, step: int) -> None:
        assert self.cursor is not None
        para = self.cursor[0] + step
        if 0 <= para < len(self.paras):
            self._set_cursor((para, 0))

    # -- flash jumps -------------------------------------------------------

    def start_flash(self) -> None:
        """Jump: type two characters, then the label of a match."""
        self.flash = ""
        self._targets = {}
        self.refresh()
        self.post_message(self.SelectionChanged())

    def _stop_flash(self) -> None:
        self.flash = None
        self._targets = {}
        self.refresh()
        self.post_message(self.SelectionChanged())

    def _flash_key(self, event: events.Key) -> None:
        assert self.flash is not None
        char = event.character or ""
        if event.key == "escape" or not char.isprintable() or not char:
            self._stop_flash()
        elif len(self.flash) < 2:
            self.flash += char
            if len(self.flash) == 2:
                self._targets = self._flash_targets(self.flash)
                if len(self._targets) <= 1:
                    target = next(iter(self._targets.values()), None)
                    self._stop_flash()
                    self._land(target)
            self.refresh()
            self.post_message(self.SelectionChanged())
        else:
            target = self._targets.get(char)
            self._stop_flash()
            self._land(target)

    def _land(self, target: Position | None) -> None:
        if target:
            self._set_cursor(target)

    def _flash_targets(self, needle: str) -> dict[str, Position]:
        fold = str if smartcase(needle) else str.lower
        top = int(self.scroll_offset.y)
        found: list[Position] = []
        for y in range(top, min(top + self.size.height, len(self.lines))):
            para, line = self.lines[y]
            hay = fold(line)
            indent = len(line) - len(line.lstrip())
            at = hay.find(needle)
            while at >= 0:
                found.append((para, self.starts[y] + at - indent))
                at = hay.find(needle, at + 1)
        return dict(zip("asdfghjklqwertyuiopzxcvbnmASDFGHJKLQWERTYUIOPZXCVBNM", found))

    def on_key(self, event: events.Key) -> None:
        if self.flash is not None:
            self._flash_key(event)
            event.stop()
            event.prevent_default()
            return
        if self.pacing is not None and event.key in ("escape", "plus", "minus", "equals_sign"):
            if event.key == "escape":
                self.stop_pacer()
            else:
                self.change_pace(-25 if event.key == "minus" else 25)
            event.stop()
            event.prevent_default()
            return
        if not self.selecting:
            # Also bindings of the screen, but those run later: keys typed
            # quickly after them would get lost.
            if event.key in ("v", "s") and self.lines:
                (self.start_selecting if event.key == "v" else self.start_flash)()
                event.stop()
                event.prevent_default()
            return
        assert self.cursor is not None
        key = event.key
        if key in ("escape", "q"):
            self.stop_selecting()
        elif key == "s":
            self.start_flash()
        elif key in ("h", "left"):
            self._move_word(-1)
        elif key in ("l", "right", "w"):
            self._move_word(1)
        elif key in ("j", "down"):
            self._move_line(1)
        elif key in ("k", "up"):
            self._move_line(-1)
        elif key in ("left_curly_bracket", "right_curly_bracket"):
            self._move_paragraph(1 if key.startswith("right") else -1)
        elif key in ("v", "space"):
            self.anchor = None if self.anchor else self.cursor
            self.refresh()
            self.post_message(self.SelectionChanged())
        elif key == "V":
            para = self.cursor[0]
            words = self._words(para)
            if words:
                self.anchor = (para, words[0][0])
                self._set_cursor((para, words[-1][0]), scroll=False)
        elif key == "o":
            if self.anchor:
                self.anchor, cursor = self.cursor, self.anchor
                self._set_cursor(cursor)
        elif key == "enter":
            self._mark("highlight")
        elif key in ("1", "2", "3", "4"):
            self._mark("highlight", COLOURS[int(key) - 1])
        elif key == "c":
            self._mark("note")
        elif key == "y":
            self._mark("copy")
        elif key == "n":
            self._mark("notebook")
        elif key in ("tab", "shift+tab") or key.startswith("ctrl+"):
            return
        event.stop()
        event.prevent_default()

    def _mark(self, action: str, colour: str = COLOURS[0]) -> None:
        selection = self.selection
        assert selection is not None
        quote = span_text(self.paras, *selection)
        self.stop_selecting()
        if quote.strip():
            self.post_message(self.Marked(action, *selection, quote, colour))

    # -- mouse -------------------------------------------------------------

    def _mouse_position(self, event: events.MouseEvent) -> Position | None:
        offset = event.get_content_offset(self)
        if offset is None:
            return None
        return self._position_at(offset.y + int(self.scroll_offset.y), offset.x)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button != 1:
            return
        self._mouse_from = self._mouse_position(event)
        self._dragged = False
        if self._mouse_from:
            self.capture_mouse()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._mouse_from is None:
            return
        position = self._mouse_position(event)
        if position is None or (not self._dragged and position == self._mouse_from):
            return
        self._dragged = True
        self.anchor = self._word_start(self._mouse_from)
        self._set_cursor(position)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._mouse_from is not None:
            self.release_mouse()
            self._mouse_from = None
            if not self._dragged and self.selecting:  # a plain click cancels
                self.stop_selecting()

    # -- rendering ---------------------------------------------------------

    def render_line(self, y: int) -> Strip:
        _, scroll_y = self.scroll_offset
        index = y + int(scroll_y)
        width = self.scrollable_content_region.width
        base = self.rich_style
        if index >= len(self.lines):
            strip = Strip.blank(width, base)
        elif index in self._picture_rows:
            strip = self._picture_strip(index, base).adjust_cell_length(width, base)
        else:
            strip = Strip(self._segments(index, base)).adjust_cell_length(width, base)
        return self._on_backdrop(strip, y, base) if self.backdrop else strip

    def _picture_strip(self, index: int, base: Style) -> Strip:
        picture, row = self._picture_rows[index]
        para = self.lines[index][0]
        # no style may change the foreground colour: it names the picture
        back = base
        selection = self.selection
        marks = self._highlights.get(para)
        if selection and selection[0][0] <= para <= selection[1][0]:
            back = base + Style(bgcolor="#808080")
        elif marks:
            back = base + Style(bgcolor=Color.parse(marks[-1][2].bgcolor.name if marks[-1][2].bgcolor else "default"))
        return Strip([Segment("  ", base), *picture.row(row, back)])

    def _on_backdrop(self, strip: Strip, y: int, base: Style) -> Strip:
        """Colour the cells that have no colour of their own."""
        assert self.backdrop is not None
        region = self.content_region
        row = region.y + y
        if not 0 <= row < len(self.backdrop):
            return strip
        colours = self.backdrop[row]
        x = region.x
        out: list[Segment] = []
        for segment in strip:
            style = segment.style or base
            if style.reverse or (style.bgcolor is not None and style.bgcolor != base.bgcolor):
                out.append(segment)
                x += segment.cell_length
                continue
            if segment.text.startswith(PLACEHOLDER):  # a cell with diacritics: keep it whole
                out.append(Segment(segment.text, style + Style(bgcolor=colours[min(x, len(colours) - 1)])))
                x += 1
                continue
            for char in segment.text:
                colour = colours[min(x, len(colours) - 1)]
                out.append(Segment(char, style + Style(bgcolor=colour)))
                x += cell_len(char)
        return Strip(out, strip.cell_length)

    def _segments(self, index: int, base: Style) -> list[Segment]:
        para, line = self.lines[index]
        indent = len(line) - len(line.lstrip())
        shift = indent - self.starts[index]  # paragraph offset -> index in the line
        if self.styler:
            base_spans = self.styler.spans(para)
        elif self.aids and para not in self.pictures:
            base_spans = self.aids.spans(self.paras[para])
        else:
            base_spans = []
        layers: list[tuple[int, int, Style]] = [(start + shift, end + shift, style) for start, end, style in base_spans]
        aids = self.aids if self.aids and self.aids.settings.enabled else None
        if aids and aids.settings.focus != "off" and not self._in_focus(index):
            layers.append((0, len(line), aids.faint + Style(bold=False)))
        layers += [
            (start + shift, end + shift, style) for start, end, style in self._highlights.get(para, ())
        ]
        if self.needle and para in self.matches:
            current = self.match_index >= 0 and self.matches[self.match_index] == para
            mark = Style(reverse=True, bold=current)
            fold = str if smartcase(self.needle) else str.lower
            needle, lower = fold(self.needle), fold(line)
            hit = lower.find(needle)
            while hit >= 0:
                layers.append((hit, hit + len(needle), mark))
                hit = lower.find(needle, hit + len(needle))
        selection = self.selection
        if selection and self.cursor:
            (first, a), (last, b) = selection
            if first <= para <= last:
                start = a + shift if para == first else 0
                end = b + shift if para == last else len(line)
                style = Style(reverse=True) if self.anchor else Style(underline=True)
                layers.append((start, end, style))
            if para == self.cursor[0]:
                layers.append((self.cursor[1] + shift, self._word_end(self.cursor) + shift, Style(reverse=True, bold=True)))
        if self.pacing and para == self.pacing[0] and self.aids:
            layers.append((self.pacing[1] + shift, self._word_end(self.pacing) + shift, self.aids.pacer))
        labels = {
            target[1] + shift + 2: label
            for label, target in self._targets.items()
            if target[0] == para and indent <= target[1] + shift <= len(line) - 2
            and self.starts[index] <= target[1] < self.starts[index] + len(line)
        }
        if labels:
            chars = list(line.ljust(max(labels) + 1))
            for at, label in labels.items():
                chars[at] = label
                layers.append((at - 2, at, Style(bold=True, underline=True)))
                layers.append((at, at + 1, Style(color="black", bgcolor="#ff5fd7", bold=True)))
            line = "".join(chars)
        layers = [(max(a, indent), min(b, len(line)), style) for a, b, style in layers]
        layers = [layer for layer in layers if layer[0] < layer[1]]
        if not layers:
            return [Segment(line, base)]
        cuts = sorted({0, len(line), *(a for a, _, _ in layers), *(b for _, b, _ in layers)})
        segments = []
        for a, b in zip(cuts, cuts[1:]):
            style = base
            for start, end, layer in layers:
                if start <= a and b <= end:
                    style += layer
            segments.append(Segment(line[a:b], style))
        return segments
