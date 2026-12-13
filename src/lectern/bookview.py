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

from lectern import bibliography, tables, text
from lectern import aids as reading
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
JUSTIFY, HYPHEN = 1, 2  # how a line is drawn: spread to the full width, with a hyphen at its end
GUTTER = 4  # between columns
JUSTIFY_FROM = 45  # narrower columns stay ragged
NARROWEST = 24  # a column narrower than this is not worth having


def columns(available: int, wanted: int, width: int, gutter: int = GUTTER) -> tuple[int, int]:
    """How many columns of what width fit: fewer and narrower ones if the window is small."""
    for count in range(wanted, 1, -1):
        if count * width + (count - 1) * gutter <= available:
            return count, width
        narrower = (available - (count - 1) * gutter) // count
        if narrower >= NARROWEST:
            return count, narrower
    return 1, max(1, min(width, available))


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

    class LookUp(Message):
        """The user wants the meaning of a word."""

        def __init__(self, word: str) -> None:
            super().__init__()
            self.word = word

    class Marked(Message):
        """The user wants to do something with a passage."""

        def __init__(self, action: str, start: Position, end: Position, quote: str, colour: str = COLOURS[0]) -> None:
            super().__init__()
            self.action = action  # "highlight", "note", "copy", "notebook" or "chat"
            self.start = start
            self.end = end
            self.quote = quote
            self.colour = colour

    class OpenLink(Message):
        """The user wants the web address under the cursor opened (an image is shown)."""

        def __init__(self, url: str) -> None:
            super().__init__()
            self.url = url

    class ReferenceAction(Message):
        """The user wants to open, cite or send to Zotero the reference of an entry paragraph."""

        def __init__(self, paragraph: int, action: str) -> None:
            super().__init__()
            self.paragraph = paragraph
            self.action = action  # "open", "bibtex", "add", "zotero" or "menu"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.paras: list[str] = []
        self._tables: dict[int, tables.Table] = {}  # table paragraphs
        self._table_rows: dict[int, tables.Line] = {}  # drawn lines of tables, by line
        self.kinds: dict[int, str] = {}  # captions and entries of the references
        self._jumps: list[Position] = []  # where citations were followed from
        self._g = False  # g typed while selecting: d follows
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
        self.formula_paras: set[int] = set()  # displayed formulas shown as text: never justified
        self.ruler: int | None = None  # the line the reading ruler is on
        self._flags = bytearray()  # JUSTIFY and HYPHEN, by line
        self._keys: list[tuple[int, int]] = []  # (paragraph, offset) of each line, for bisecting
        self._wrap_key: tuple = ()
        self._cols, self._colw, self._x0 = 1, 0, 0  # columns, their width, and where the first starts
        self._words_before: list[int] | None = None  # words in the paragraphs before each
        self._labels: set[int] = set()  # where jump labels are in the line drawn last

    # -- layout ------------------------------------------------------------

    @property
    def settings(self) -> reading.Settings:
        return self.aids.settings if self.aids else reading.Settings()

    @property
    def paged(self) -> bool:
        return self.settings.paging == "pages"

    @property
    def _spread(self) -> bool:
        """Whether columns are placed by the view rather than by the screen's layout."""
        return self.settings.layout != "one column"

    @property
    def rows(self) -> int:
        return max(1, self.size.height)

    @property
    def page_lines(self) -> int:
        """Lines on the screen at once, in all columns."""
        return self._cols * self.rows

    def _arrange(self) -> None:
        """Choose the columns for the current width."""
        available = self._text_width()
        settings = self.settings
        if not self._spread:
            self._cols, self._colw, self._x0 = 1, available, 0
            return
        self._cols, self._colw = columns(available, reading.COLUMNS[settings.layout], settings.width)
        used = self._cols * self._colw + (self._cols - 1) * GUTTER
        self._x0 = max(0, (available - used) // 2) if settings.align == "centred" else 0

    def _max_top(self) -> int:
        count, page = len(self.lines), self.page_lines
        if self.paged:
            return (count - 1) // page * page if count else 0
        return max(0, count - page)

    def _update_virtual(self) -> None:
        if self._cols == 1 and not self.paged:
            height = len(self.lines)  # as a plain scrolling text always has
        else:
            height = self._max_top() + self.rows
        self.virtual_size = Size(max(self._text_width(), 1), height)

    def _go(self, line: int) -> None:
        """Scroll so that ``line`` is at the top, or to the page holding it."""
        line = max(0, min(line, self._max_top() if self.paged else line))
        if self.paged:
            line = line // self.page_lines * self.page_lines
        self.scroll_to(y=line, animate=False, force=True)

    def _visible(self, y: int) -> bool:
        top = int(self.scroll_offset.y)
        return top <= y < top + self.page_lines

    def _reveal(self, y: int, above: int = 0) -> None:
        """Bring line ``y`` into view; ``above``: lines to keep above it when scrolling."""
        if self.paged:
            if not self._visible(y):
                self._go(y)
            return
        top = int(self.scroll_offset.y)
        if y < top:
            self._go(max(0, y - above))
        elif y >= top + self.page_lines:
            self._go(y - self.page_lines + 1 + above)

    def line_step(self, step: int) -> None:
        """j and k: move the ruler, else scroll a line, or turn a page when paged."""
        if self.ruler is not None and self.lines:
            y = self._nonblank(self.ruler + step, step)
            if y is not None:
                self._reveal(y)
                self.ruler = y
                self.refresh()
            return
        if self.paged:
            self.turn(step)
        else:
            self.scroll_relative(y=step, animate=False)

    def turn(self, step: int) -> None:
        """A page, or a whole spread of columns, forwards or back."""
        if self.paged or self._cols > 1:
            self._go(int(self.scroll_offset.y) + step * self.page_lines)
        elif step > 0:
            self.scroll_page_down(animate=False)
        else:
            self.scroll_page_up(animate=False)
        self._ruler_to_top()

    def half_turn(self, step: int) -> None:
        if self.paged:
            self.turn(step)
        else:
            self.scroll_relative(y=step * max(1, self.page_lines // 2), animate=False)

    def to_end(self, end: bool) -> None:
        if end:
            self._go(self._max_top()) if self.paged or self._cols > 1 else self.scroll_end(animate=False)
        else:
            self.scroll_home(animate=False)
        self._ruler_to_top()

    def _nonblank(self, y: int, step: int) -> int | None:
        """The first line from ``y`` on, in direction ``step``, that has text."""
        step = 1 if step >= 0 else -1
        while 0 <= y < len(self.lines) and not self.lines[y][1].strip():
            y += step
        return y if 0 <= y < len(self.lines) else None

    def _ruler_to_top(self) -> None:
        if self.ruler is not None and self.lines:
            top = int(self.scroll_offset.y)
            self.ruler = self._nonblank(top, 1) or top
            self.refresh()

    def _keep_ruler(self, moved: int) -> None:
        """After scrolling, the ruler goes along and stays on the screen."""
        if self.ruler is None or not self.lines:
            return
        top = int(self.scroll_offset.y)
        y = self.ruler if self.paged else self.ruler + moved
        if y < top or y >= top + self.page_lines:
            y = top
        y = min(y, len(self.lines) - 1)
        found = self._nonblank(y, 1)
        self.ruler = found if found is not None and self._visible(found) else y

    def set_ruler(self, on: bool) -> None:
        if on and self.ruler is None:
            self.ruler = -1
            self._keep_ruler(0)
        elif not on:
            self.ruler = None
        self.refresh()

    # -- words and progress --------------------------------------------------

    def words_at(self, y: int | None = None) -> int:
        """Words of the text before line ``y`` (by default the top of the screen)."""
        if not self.lines:
            return 0
        if self._words_before is None:
            counts, total = [], 0
            for para in self.paras:
                counts.append(total)
                total += len(para.split())
            counts.append(total)
            self._words_before = counts
        y = min(int(self.scroll_offset.y) if y is None else y, len(self.lines) - 1)
        para = self.lines[y][0]
        length = len(self.paras[para]) or 1
        within = (self._words_before[para + 1] - self._words_before[para]) * min(1.0, self.starts[y] / length)
        return self._words_before[para] + round(within)

    def words_before_paragraph(self, para: int) -> int:
        self.words_at(0)
        assert self._words_before is not None
        return self._words_before[max(0, min(para, len(self.paras)))]

    @property
    def pages(self) -> tuple[int, int, int]:
        """The first and last page on the screen, and how many there are."""
        rows, count = self.rows, max(1, len(self.lines))
        first = int(self.scroll_offset.y) // rows + 1
        total = (count - 1) // rows + 1
        return first, min(total, first + self._cols - 1), total

    # -- content -----------------------------------------------------------

    def set_paragraphs(self, paras: list[str], top_paragraph: int = 0, styler: Styler | None = None) -> None:
        self.paras = paras
        self.styler = styler
        self._tables = {} if styler else {i: t for i, p in enumerate(paras) if p.startswith("  ") and (t := tables.parse(p))}
        self.kinds = {} if styler else bibliography.kinds(paras)
        self._jumps = []
        self.cursor = self.anchor = self._mouse_from = self.flash = None
        self._targets = {}
        self._words_before = None
        if self._pacer:
            self.stop_pacer()
        self._pending_top = top_paragraph
        self._rewrap()

    def _relayout(self) -> None:
        """Follow a change of size or settings, wrapping again only if the lines change."""
        if not self.paras or self._text_width() <= 0:
            return
        self._arrange()
        if self._layout_key() != self._wrap_key:
            self._rewrap()
            return
        top = int(self.scroll_offset.y)
        self._mark_lines()
        self._update_virtual()
        if self.paged and top % self.page_lines:
            self._go(top)
        self.refresh()

    def _rewrap(self) -> None:
        """Wrap to the current width, keeping the top paragraph in place.

        Does nothing until the widget has been laid out with a real width;
        ``on_resize`` calls back once it has.
        """
        if self._text_width() <= 0:
            return
        # the place to keep: the start of the top line, which rewrapping moves elsewhere
        if self._pending_top is not None or not self.lines:
            anchor: Position = (self._pending_top or 0, 0)
        else:
            y = min(int(self.scroll_offset.y), len(self.lines) - 1)
            anchor = (self.lines[y][0], self.starts[y])
        self._pending_top = None
        self._arrange()
        width = self._colw
        self._wrap_width = width
        self._wrap_key = self._layout_key()
        breaks = None
        if self.settings.hyphens and not self.styler and self.aids:
            breaks = reading.hyphenation(self.aids.language)
        entries = {i for i, kind in self.kinds.items() if kind == "entry"}
        self.lines = self._spaced(text.wrap(self.paras, width, breaks, entries))
        self._place_pictures(width)
        self.starts = text.line_starts(self.paras, self.lines)
        self._table_starts()
        self._keys = [(para, start) for (para, _), start in zip(self.lines, self.starts)]
        self._mark_lines()
        self._update_virtual()
        if anchor[1]:
            self._go(self._line_of(anchor))
            self._keep_ruler(0)
        else:
            self.scroll_to_paragraph(anchor[0])
        self.refresh()
        self.post_message(self.Scrolled())

    def _mark_lines(self) -> None:
        """Which lines are justified and which end in a hyphen: prose, never the last line."""
        settings = self.settings
        flags = bytearray(len(self.lines))
        justify = settings.justify and self._colw >= JUSTIFY_FROM  # narrow columns justify badly
        if (justify or settings.hyphens) and not self.styler:
            current, later, prose = -1, False, False
            for y in range(len(self.lines) - 1, -1, -1):
                para, line = self.lines[y]
                if para != current:
                    current, later = para, False
                    prose = (
                        "\n" not in self.paras[para] and para not in self.pictures and para not in self.formula_paras
                        and self.kinds.get(para) != "entry"
                    )
                if not line.strip():
                    continue
                if later and prose:
                    flag = JUSTIFY if justify else 0
                    end, content = self.starts[y] + len(line), self.paras[para]
                    if (
                        settings.hyphens and end < len(content) and not content[end].isspace()
                        and not line.endswith(("-", "‐", "–", "—", "/")) and not inside_link(content, end)
                    ):  # no hyphen drawn into a web address
                        flag |= HYPHEN
                    flags[y] = flag
                later = True
        self._flags = flags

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
        self.aids = aids
        settings = self.settings
        margin = reading.MARGINS[settings.margins]
        if self._spread:
            self.styles.max_width = "100%"  # the view places its columns itself
        else:
            self.styles.max_width = (settings.width if on else 92) + 2 * (margin - 1)
        self.styles.padding = (0, margin)
        if aids:
            self.pace = aids.settings.pace
        self.set_ruler(settings.ruler)
        self._relayout()
        self.refresh()

    def _layout_key(self) -> tuple:
        """What the wrapped lines depend on."""
        settings = self.settings
        double = settings.enabled and settings.spacing == "double"
        return self._colw, double, settings.hyphens, self.aids.language if self.aids else "", self.styler is not None

    def _in_focus(self, y: int) -> bool:
        """Whether a line is the one, or in the paragraph, to concentrate on."""
        assert self.aids is not None
        focus = self.aids.settings.focus
        if self.pacing:
            centre = self._line_of(self.pacing)
        elif self.ruler is not None:
            centre = self.ruler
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
        self._show_pacing()
        self._pacer = self.set_timer(reading_time(word, self.pace), self._pace_next)

    def follow(self, position: Position | None) -> None:
        """Put the pacer's mark on a word read aloud elsewhere, or take it away."""
        if self._pacer:
            self._pacer.stop()
            self._pacer = None
        self.pacing = position
        if position is None:
            self.refresh()
        else:
            self._show_pacing()

    def _show_pacing(self) -> None:
        """Keep the pacer's word on the screen, and the ruler on its line."""
        assert self.pacing is not None
        y, top, height = self._line_of(self.pacing), int(self.scroll_offset.y), self.size.height
        if self.paged or self._cols > 1:
            if not self._visible(y):
                self._go(y)
        elif y >= top + height * 3 // 4 or y < top:
            self.scroll_to(y=max(0, y - height // 4), animate=False, force=True)
        if self.ruler is not None:
            self.ruler = y
        self.refresh()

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
        self._table_rows = {}
        if not self.pictures and not self._tables:
            return
        lines: list[tuple[int, str]] = []
        index = 0
        while index < len(self.lines):
            para = self.lines[index][0]
            end = index
            while end < len(self.lines) and self.lines[end][0] == para:
                end += 1
            picture = self.pictures.get(para)
            table = self._tables.get(para)
            if table is not None and picture is None:
                blanks = 0
                while end - blanks - 1 > index and not self.lines[end - blanks - 1][1].strip():
                    blanks += 1
                for row in tables.layout(table, width):
                    self._table_rows[len(lines)] = row
                    lines.append((para, row.text))
                lines += self.lines[end - blanks : end]
            elif picture is None:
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

    def _table_starts(self) -> None:
        """Lines of a table start at the first offset of their own text: kept in order for bisecting."""
        if not self._table_rows:
            return
        previous = {}
        for y in range(len(self.lines)):
            para = self.lines[y][0]
            if para not in self._tables:
                continue
            row = self._table_rows.get(y)
            last = previous.get(para, 0)
            start = row.first if row is not None and row.first >= last else last
            self.starts[y] = previous[para] = start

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
        self._relayout()

    # -- position ----------------------------------------------------------

    @property
    def top_paragraph(self) -> int:
        if not self.lines:
            return 0
        y = min(int(self.scroll_offset.y), len(self.lines) - 1)
        if self.paged:
            # the first paragraph that starts on the page, so that going back to it finds this page
            for line in range(y, min(y + self.page_lines, len(self.lines))):
                if line == 0 or self.lines[line - 1][0] != self.lines[line][0]:
                    return self.lines[line][0]
        return self.lines[y][0]

    @property
    def percent(self) -> int:
        if not self.lines:
            return 0
        if self._cols == 1 and not self.paged:
            span = len(self.lines) - self.size.height
        else:
            span = self._max_top()
        if span <= 0:
            return 100
        return min(100, round(100 * self.scroll_offset.y / span))

    def scroll_to_paragraph(self, index: int) -> None:
        y = bisect_left(self.lines, index, key=lambda line: line[0])
        if y < len(self.lines):
            self._go(y)
        else:
            self.to_end(True)
        self._keep_ruler(0)

    def scroll_to_position(self, position: Position) -> None:
        """Bring a position into view, with some context above it."""
        if self.lines:
            self._go(self._line_of(position) - (0 if self.paged else 3))

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        if self.paged and self.lines and int(new_value) % self.page_lines:
            # the wheel and the scrollbar turn whole pages
            page = self.page_lines
            forward = new_value > old_value
            self._go((int(new_value) // page + forward) * page)
            return
        super().watch_scroll_y(old_value, new_value)
        self._keep_ruler(int(new_value) - int(old_value))
        self.post_message(self.Scrolled())

    def _line_of(self, position: Position) -> int:
        """The index of the line that shows a position."""
        if position[0] in self._tables and self._table_rows:
            found = self._table_place(position)
            if found:
                return found[0]
        keys = self._keys if len(self._keys) == len(self.lines) else [(para, start) for (para, _), start in zip(self.lines, self.starts)]
        y = max(0, bisect_right(keys, position) - 1)
        while y > 0 and not self.lines[y][1].strip() and self.lines[y - 1][0] == self.lines[y][0]:
            y -= 1  # not the blank line after a paragraph
        return y

    def _table_place(self, position: Position) -> tuple[int, int] | None:
        """The line and column where a table shows a position."""
        para, offset = position
        y = bisect_left(self.lines, para, key=lambda line: line[0])
        best = None
        while y < len(self.lines) and self.lines[y][0] == para:
            row = self._table_rows.get(y)
            if row is not None:
                x = row.x_of(offset)
                if x is not None and row.offsets[x] == offset:
                    return y, x
                if x is not None and best is None or (row.first >= 0 and row.first <= offset):
                    best = (y, x or tables.INDENT)
            y += 1
        return best

    def _position_at(self, y: int, column: int) -> Position | None:
        """The position shown at a terminal column of line ``y``."""
        if not 0 <= y < len(self.lines):
            return None
        para, line = self.lines[y]
        row = self._table_rows.get(y)
        if row is not None:
            offset = row.offset_at(column)
            return para, self.starts[y] if offset is None else offset
        gaps = self._gaps(y)
        index, cells = 0, 0
        for index, char in enumerate(line):
            cells += gaps.get(index, 0)
            if cells > column:  # in the spaces added to justify: the space before
                index -= 1
                break
            cells += cell_len(char)
            if cells > column:
                break
        else:
            index = len(line)
        indent = len(line) - len(line.lstrip())
        return para, self.starts[y] + max(0, index - indent)

    def _gaps(self, y: int) -> dict[int, int]:
        """Spaces added before characters of line ``y`` to justify it."""
        flag = self._flags[y] if y < len(self._flags) else 0
        if not flag & JUSTIFY:
            return {}
        return text.justify_gaps(self.lines[y][1], self._colw - (1 if flag & HYPHEN else 0), y % 2 == 0)

    def _cell(self, x: int, row: int) -> tuple[int, int]:
        """The line shown at a cell of the content region, and the column within that line."""
        top = int(self.scroll_offset.y)
        if self._cols == 1 and not self._x0:
            return top + row, x
        x -= self._x0
        if x < 0:
            return top + row, 0
        column = min(x // (self._colw + GUTTER), self._cols - 1)
        return top + column * self.rows + row, min(x - column * (self._colw + GUTTER), self._colw)

    def cell_of(self, position: Position) -> tuple[int, int] | None:
        """Where on the screen a position is shown (x, y), or None if it is not."""
        if not self.lines:
            return None
        y = self._line_of(position)
        if not self._visible(y):
            return None
        index = y - int(self.scroll_offset.y)
        column, row = divmod(index, self.rows)
        line = self.lines[y][1]
        if y in self._table_rows:
            found = self._table_place(position)
            x = cell_len(line[: found[1]]) if found else 0
            region = self.content_region
            return region.x + self._x0 + column * (self._colw + GUTTER) + x, region.y + row
        at = max(0, position[1] - self.starts[y]) + len(line) - len(line.lstrip())
        gaps = self._gaps(y)
        x = cell_len(line[:at]) + sum(extra for place, extra in gaps.items() if place <= at)
        region = self.content_region
        return region.x + self._x0 + column * (self._colw + GUTTER) + x, region.y + row

    def position_at_cell(self, x: int, row: int) -> Position | None:
        """The position shown at a cell of the content region."""
        return self._position_at(*self._cell(x, row))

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
            y = self._line_of(position)
            self._go(y if self.paged else max(0, y - self.page_lines // 2))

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
            self._reveal(self._line_of(self.cursor))
        self.refresh()
        self.post_message(self.SelectionChanged())

    def _words(self, para: int) -> list[tuple[int, int]]:
        if para in self._tables:
            return tables.words(self.paras[para])
        return [match.span() for match in re.finditer(r"\S+", self.paras[para])]

    def _word_start(self, position: Position) -> Position:
        para, offset = position
        words = self._words(para)
        index = bisect_right([start for start, _ in words], offset) - 1
        return para, words[max(index, 0)][0] if words else 0

    def _word_end(self, position: Position) -> int:
        para, offset = position
        if para in self._tables:
            return next((end for start, end in tables.words(self.paras[para]) if start <= offset < end), offset)
        match = re.compile(r"\S*").match(self.paras[para], offset)
        return match.end() if match else offset

    def _sentence(self, position: Position) -> tuple[Position, Position]:
        para, offset = position
        content = self.paras[para]
        if para in self._tables:
            cell = tables.cell_at(self._tables[para], offset)
            if cell:
                return (para, cell[0]), (para, cell[1])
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
        place = self._table_place(self.cursor) if self.cursor[0] in self._tables and self._table_rows else None
        x = place[1] if place else None  # in a table: keep the column
        y += step
        while 0 <= y < len(self.lines) and not self.lines[y][1].strip():
            y += step
        if 0 <= y < len(self.lines):
            para, line = self.lines[y]
            if y in self._table_rows or x is not None:
                indent = len(line) - len(line.lstrip())
                x = x if x is not None else indent + column
                found = self._position_at(y, x) if y in self._table_rows else (para, self.starts[y] + max(0, x - indent))
                if found:
                    self._set_cursor(found)
                return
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
        for y in range(top, min(top + self.page_lines, len(self.lines))):
            para, line = self.lines[y]
            hay = fold(line)
            indent = len(line) - len(line.lstrip())
            at = hay.find(needle)
            row = self._table_rows.get(y)
            while at >= 0:
                offset = row.offset_at(at) if row is not None else self.starts[y] + at - indent
                if offset is not None:
                    found.append((para, offset))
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
        typed_g, self._g = self._g, False
        self._g = typed_g and key == "d"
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
        elif key == "a":
            self._mark("chat")
        elif key == "K":
            self.post_message(self.LookUp(self.selected_word()))
        elif key == "f" or (key == "d" and self._g):
            self.follow_citation()
        elif key == "z" and self.kinds.get(self.cursor[0]) == "entry":
            self.post_message(self.ReferenceAction(self.cursor[0], "zotero"))
        elif key in ("plus", "+") and self.kinds.get(self.cursor[0]) == "entry":
            self.post_message(self.ReferenceAction(self.cursor[0], "add"))
        elif key == "B" and self.kinds.get(self.cursor[0]) == "entry":
            self.post_message(self.ReferenceAction(self.cursor[0], "bibtex"))
        elif key == "b" and self._jumps:
            self._set_cursor(self._jumps.pop())
        elif key == "g":
            self._g = True
            event.stop()
            event.prevent_default()
            return
        elif key in ("tab", "shift+tab", "A") or key.startswith("ctrl+"):
            return  # A: the screen reads aloud from the selection
        event.stop()
        event.prevent_default()

    def _click_reference(self, event: events.MouseUp) -> bool:
        """A click on a citation marker goes to its entry; on an entry, offers what to do with it."""
        position = self._mouse_position(event)
        if position is None:
            return False
        para, offset = position
        if self.kinds.get(para) == "entry":
            self.post_message(self.ReferenceAction(para, "menu"))
            return True
        if not bibliography.marker_at(self.paras[para], offset):
            url = link_at(self.paras[para], offset)
            if url:
                self.post_message(self.OpenLink(url))
                return True
            return False
        before, self.cursor = self.cursor, position
        if not self.follow_citation():
            self.cursor = before
        return True

    def follow_citation(self) -> bool:
        """At a citation marker: go to its entry. At an entry: ask for its reference to be opened."""
        if self.cursor is None:
            return False
        para, offset = self.cursor
        self._g = False
        if self.kinds.get(para) == "entry":
            self.post_message(self.ReferenceAction(para, "open"))
            return True
        label = bibliography.marker_at(self.paras[para], offset)
        target = bibliography.find_entry(self.paras, self.kinds, label, para) if label else None
        if target is None:
            url = link_at(self.paras[para], offset)
            if url:
                self.post_message(self.OpenLink(url))
                return True
            self.app.bell()
            return False
        self._jumps.append(self.cursor)
        self._set_cursor((target, 0), scroll=False)
        self.centre((target, 0))
        self.refresh()
        return True

    def selected_word(self) -> str:
        """The selected passage, or the word at the cursor."""
        selection = self.selection
        if selection is None or self.cursor is None:
            return ""
        if self.anchor:
            return " ".join(span_text(self.paras, *selection).split())
        return self.selected_word_at(self.cursor)

    def selected_word_at(self, position: Position) -> str:
        """The word at or just after a position, without its punctuation."""
        para, offset = position
        match = re.search(r"[^\W_]+(?:['’][^\W_]+)*", self.paras[para][offset:])
        return match.group(0) if match else ""

    def words_from(self, position: Position, limit: int = 20000) -> list[tuple[Position, str]]:
        """The words of the text from a position on, with where each starts."""
        para, offset = self._word_start(position)
        out: list[tuple[Position, str]] = []
        while para < len(self.paras) and len(out) < limit:
            for start, end in self._words(para):
                if start >= offset:
                    out.append(((para, start), self.paras[para][start:end]))
            para, offset = para + 1, 0
        return out[:limit]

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
        return self.position_at_cell(offset.x, offset.y)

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
            if self._dragged and self.selection:  # copied at once, as in terminal assistants; the selection stays
                copied = span_text(self.paras, *self.selection)
                if copied.strip():
                    self.app.copy_to_clipboard(copied)
                    self.notify(f"📋 copied {len(copied):,} characters", timeout=1.5)
            if not self._dragged and not self.selecting and self._click_reference(event):
                return
            if not self._dragged and self.selecting:  # a plain click cancels
                self.stop_selecting()
            elif not self._dragged and self.ruler is not None:  # a click moves the ruler
                offset = event.get_content_offset(self)
                if offset is not None:
                    y = self._cell(offset.x, offset.y)[0]
                    if 0 <= y < len(self.lines) and self.lines[y][1].strip():
                        self.ruler = y
                        self.refresh()

    # -- rendering ---------------------------------------------------------

    def render_line(self, y: int) -> Strip:
        _, scroll_y = self.scroll_offset
        index = y + int(scroll_y)
        width = self.scrollable_content_region.width
        base = self.rich_style
        if self._cols == 1 and not self._x0:
            strip = self._line_strip(index, base, width)
        else:
            segments = [Segment(" " * self._x0, base)] if self._x0 else []
            for column in range(self._cols):
                if column:
                    segments.append(Segment(" " * GUTTER, base))
                segments += list(self._line_strip(index + column * self.rows, base, self._colw))
            strip = Strip(segments).adjust_cell_length(width, base)
        return self._on_backdrop(strip, y, base) if self.backdrop else strip

    def _line_strip(self, index: int, base: Style, width: int) -> Strip:
        """Line ``index`` of the text, ``width`` cells wide."""
        if index >= len(self.lines):
            return Strip.blank(width, base)
        if index in self._picture_rows:
            return self._picture_strip(index, base).adjust_cell_length(width, base)
        if index == self.ruler and self.aids:
            base = base + self.aids.ruler
        return Strip(self._spread_out(self._segments(index, base), index, base)).adjust_cell_length(width, base)

    def _spread_out(self, segments: list[Segment], index: int, base: Style) -> list[Segment]:
        """Justify a line: widen its spaces; and show the hyphen of a word split at its end."""
        flag = self._flags[index] if index < len(self._flags) else 0
        if not flag:
            return segments
        gaps = self._gaps(index)
        out: list[Segment] = []
        position = 0
        for segment in segments:
            content, style = segment.text, segment.style
            end = position + len(content)
            done = 0
            for at in sorted(at for at in gaps if position < at <= end):
                out.append(Segment(content[done : at - position], style))
                plain = at - 1 in self._labels and base  # not the colour of a jump label
                out.append(Segment(" " * gaps[at], plain or style))  # like the space before it
                done = at - position
            out.append(Segment(content[done:], style))
            position = end
        if flag & HYPHEN and segments:
            labelled = len(self.lines[index][1]) - 1 in self._labels
            out.append(Segment("-", base if labelled else segments[-1].style))
        return [segment for segment in out if segment.text]

    def _faint(self) -> Style:
        return self.aids.faint if self.aids else Style(dim=True)

    def _apparatus(self, name: str) -> Style:
        """Styles of captions, citation markers and entries of references."""
        faint = self._faint()
        return {
            "caption": faint + Style(italic=True), "label": Style(bold=True, italic=False),
            "number": faint + Style(bold=True), "title": Style(italic=True), "id": faint, "marker": faint,
        }.get(name, Style())

    def _table_layers(self, row: tables.Line, length: int) -> list[tuple[int, int, Style]]:
        layers: list[tuple[int, int, Style]] = []
        if row.style == "head" or row.style == "title":
            layers.append((0, length, Style(bold=True)))
        elif row.style == "rule":
            layers.append((0, length, self._faint()))
        elif row.style == "alt" and self.aids:
            layers.append((tables.INDENT, length, self.aids.zebra))
        layers += [(a, b, self._faint()) for a, b in row.labels]
        return layers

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
        row = self._table_rows.get(index)

        def place(start: int, end: int) -> list[tuple[int, int]]:
            """Where paragraph offsets ``start`` to ``end`` are on the line."""
            return row.ranges(start, end) if row is not None else [(start + shift, end + shift)]

        layers: list[tuple[int, int, Style]] = []
        kind = self.kinds.get(para)
        if self.styler:
            base_spans = self.styler.spans(para)
        elif self.aids and para not in self.pictures and row is None and kind != "entry":
            base_spans = self.aids.spans(self.paras[para])
        else:
            base_spans = []
        if not self.styler and row is None:
            layers += [
                (a + shift, b + shift, self._apparatus(name))
                for a, b, name in bibliography.spans(self.paras[para], kind)
            ]
        if row is not None:
            layers += self._table_layers(row, len(line))
        layers += [(a, b, style) for start, end, style in base_spans for a, b in place(start, end)]
        # the whole address on every line it is wrapped over, so the terminal opens all of it
        layers += [(a, b, Style(link=url)) for start, end, url in link_spans(self.paras[para]) for a, b in place(start, end)]
        aids = self.aids if self.aids and self.aids.settings.enabled else None
        if self.ruler is not None and self.aids:
            if index != self.ruler:  # the ruler: everything else steps back
                layers.append((0, len(line), self.aids.faint + Style(bold=False)))
        elif aids and aids.settings.focus != "off" and not self._in_focus(index):
            layers.append((0, len(line), aids.faint + Style(bold=False)))
        layers += [
            (a, b, style) for start, end, style in self._highlights.get(para, ()) for a, b in place(start, end)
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
                style = Style(reverse=True) if self.anchor else Style(underline=True)
                if row is not None:
                    start = a if para == first else 0
                    end = b if para == last else len(self.paras[para])
                    layers += [(x, y, style) for x, y in place(start, end)]
                else:
                    start = a + shift if para == first else 0
                    end = b + shift if para == last else len(line)
                    layers.append((start, end, style))
            if para == self.cursor[0]:
                layers += [(x, y, Style(reverse=True, bold=True)) for x, y in place(self.cursor[1], self._word_end(self.cursor))]
        if self.pacing and para == self.pacing[0] and self.aids:
            layers += [(x, y, self.aids.pacer) for x, y in place(self.pacing[1], self._word_end(self.pacing))]
        # a label goes two cells into its match, or on its last letter at the end of a line
        labels = {}
        for label, target in self._targets.items():
            if target[0] != para:
                continue
            if row is not None:
                spots = place(target[1], target[1] + 1)
                if spots and spots[0][0] <= len(line) - 2:
                    x = spots[0][0]
                    labels[min(x + 2, len(line) - 1)] = (label, x)
            elif indent <= target[1] + shift <= len(line) - 2 and self.starts[index] <= target[1] < self.starts[index] + len(line):
                labels[min(target[1] + shift + 2, len(line) - 1)] = (label, target[1] + shift)
        self._labels = set(labels)
        if labels:
            chars = list(line)
            for at, (label, start) in labels.items():
                chars[at] = label
                layers.append((start, at, Style(bold=True, underline=True)))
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


_LINK = re.compile(r"https?://[^\s<>\"')\]]+")


def link_spans(para: str) -> list[tuple[int, int, str]]:
    """The web addresses of a paragraph and where each is, without trailing punctuation."""
    if "://" not in para:
        return []
    spans = []
    for match in _LINK.finditer(para):
        url = match.group(0).rstrip(".,;:!?")
        spans.append((match.start(), match.start() + len(url), url))
    return spans


def link_at(para: str, offset: int) -> str | None:
    """The web address that ``offset`` of a paragraph falls in, without trailing punctuation."""
    for start, end, url in link_spans(para):
        if start <= offset < end:
            return url
    return None


def inside_link(para: str, offset: int) -> bool:
    """Whether a line break at ``offset`` splits a web address."""
    return any(start < offset < end for start, end, _ in link_spans(para))
