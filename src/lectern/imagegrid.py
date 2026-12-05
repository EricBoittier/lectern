"""The thumbnails of the Images tab, in a grid.

Each cell holds a thumbnail and two lines of caption (the source's badge and
the title; the licence mark and the creator). In kitty and Ghostty a
thumbnail is a picture drawn by Unicode placeholders (one picture per cell,
sent with ``app.send_pictures`` and forgotten once it leaves the screen);
elsewhere it is drawn in half blocks.

Thumbnails are loaded by a few threads (``images.THUMB_WORKERS``), those in
view first; the interface never waits for one.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.message import Message
from textual.strip import Strip
from textual.timer import Timer
from textual.widget import Widget

from lectern import graphics, images, pictures
from lectern.catalog import Book
from lectern.ui import symbols

CELL_WIDTH = 26
THUMB_ROWS = 7
CELL_HEIGHT = THUMB_ROWS + 3  # two lines of caption and a gap
SEND_DELAY = 0.05  # pictures that arrive together are sent together

_pool: ThreadPoolExecutor | None = None


def pool() -> ThreadPoolExecutor:
    """The threads that download thumbnails, shared by the grid and the preview."""
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(images.THUMB_WORKERS, thread_name_prefix="thumbs")
    return _pool


@dataclass
class Thumb:
    size: tuple  # what it was drawn for: (kitty, cell pixels, columns, rows)
    picture: graphics.Picture | None = None
    rows: list[list[Segment]] | None = None
    failed: str = ""


def draw(path: Path, kitty: bool, cell: tuple[int, int], columns: int, rows: int) -> Thumb:
    """A thumbnail as kitty's picture or as half blocks. Blocking (resizes the image)."""
    size = (kitty, cell, columns, rows)
    try:
        if kitty:
            return Thumb(size, picture=pictures.picture(path, cell, columns, rows))
        return Thumb(size, rows=pictures.half_blocks(path, columns, rows))
    except ValueError as exc:
        return Thumb(size, failed=str(exc))


class ImageGrid(Widget, can_focus=True):
    """Images in cells: hjkl or the arrows move, enter opens."""

    BINDINGS = [
        Binding("h,left", "move(-1, 0)", "Left", show=False),
        Binding("l,right", "move(1, 0)", "Right", show=False),
        Binding("k,up", "move(0, -1)", "Up", show=False),
        Binding("j,down", "move(0, 1)", "Down", show=False),
        Binding("pageup,ctrl+u", "page(-1)", "Page up", show=False),
        Binding("pagedown,ctrl+d", "page(1)", "Page down", show=False),
        Binding("home,g", "ends(-1)", "First", show=False),
        Binding("end,G", "ends(1)", "Last", show=False),
        Binding("enter", "choose", "Open", show=False),
        Binding("w", "app.image_save", "Save to vault"),
        Binding("n", "app.image_insert", "Into the note"),
        Binding("y", "app.image_copy_url", "Copy URL", show=False),
        Binding("Y", "app.image_copy_attribution", "Copy attribution", show=False),
        Binding("o", "app.image_source_page", "Source page", show=False),
        Binding("c", "app.image_cite", "Cite", show=False),
    ]
    DEFAULT_CSS = """
    ImageGrid { width: 1fr; height: 1fr; margin: 0 1; }
    """

    class Highlighted(Message):
        def __init__(self, book: Book | None) -> None:
            super().__init__()
            self.book = book

    class Selected(Message):
        def __init__(self, book: Book) -> None:
            super().__init__()
            self.book = book

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.books: list[Book] = []
        self.extra: dict[int, str] = {}
        self.cursor = 0
        self.top = 0  # the first grid row in view
        self.message = ""
        self.thumbs: dict[int, Thumb] = {}
        self._loading: dict[int, Future] = {}
        self._shown: dict[int, graphics.Picture] = {}  # pictures on the screen, by book id
        self._send_timer: Timer | None = None

    # -- the books -----------------------------------------------------------

    def set_books(self, books: list[Book], extra: dict[int, str] | None = None, keep: bool = False) -> None:
        before = self.current if keep else None
        self.books = list({book.id: book for book in books}.values())
        self.extra = dict(extra or {})
        self.message = ""
        ids = [book.id for book in self.books]
        self.cursor = ids.index(before.id) if before is not None and before.id in ids else 0
        if not keep:
            self.top = 0
        self._follow()
        self.refresh()
        self.schedule()
        self.post_message(self.Highlighted(self.current))

    def show_message(self, message: str) -> None:
        self.books, self.cursor, self.top, self.message = [], 0, 0, message
        self.refresh()
        self.schedule()

    @property
    def current(self) -> Book | None:
        return self.books[self.cursor] if self.books and 0 <= self.cursor < len(self.books) else None

    def clear(self) -> None:
        """Forget what the terminal was shown (the grid is hidden)."""
        self._forget(list(self._shown))

    # -- geometry ------------------------------------------------------------

    @property
    def columns(self) -> int:
        return max(1, self.size.width // CELL_WIDTH)

    @property
    def visible_rows(self) -> int:
        return max(1, self.size.height // CELL_HEIGHT)

    def _follow(self) -> None:
        """Scroll so that the cursor's row is in view."""
        row = self.cursor // self.columns
        if row < self.top:
            self.top = row
        elif row >= self.top + self.visible_rows:
            self.top = row - self.visible_rows + 1
        self.top = max(0, self.top)

    def in_view(self) -> range:
        first = self.top * self.columns
        return range(first, min(len(self.books), first + self.visible_rows * self.columns))

    def index_at(self, x: int, y: int) -> int | None:
        left = max(0, (self.size.width - self.columns * CELL_WIDTH) // 2)
        column, row = (x - left) // CELL_WIDTH, self.top + y // CELL_HEIGHT
        if x < left or column >= self.columns:
            return None
        index = row * self.columns + column
        return index if 0 <= index < len(self.books) else None

    def on_resize(self) -> None:
        self._follow()
        self.schedule()

    def on_unmount(self) -> None:
        for future in self._loading.values():
            future.cancel()
        self.clear()

    # -- moving --------------------------------------------------------------

    def _moved(self, index: int) -> None:
        if not self.books:
            return
        index = max(0, min(len(self.books) - 1, index))
        if index == self.cursor:
            return
        self.cursor = index
        before = self.top
        self._follow()
        self.refresh()
        if self.top != before:
            self.schedule()
        self.post_message(self.Highlighted(self.current))

    def action_move(self, across: int, down: int) -> None:
        self._moved(self.cursor + across + down * self.columns)

    def action_page(self, direction: int) -> None:
        self._moved(self.cursor + direction * self.visible_rows * self.columns)

    def action_ends(self, direction: int) -> None:
        self._moved(0 if direction < 0 else len(self.books) - 1)

    def action_choose(self) -> None:
        if self.current is not None:
            self.post_message(self.Selected(self.current))

    def on_click(self, event: events.Click) -> None:
        index = self.index_at(event.x, event.y)
        if index is None:
            return
        self._moved(index)
        if event.chain >= 2:
            self.action_choose()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        self._scroll(1)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        self._scroll(-1)

    def _scroll(self, rows: int) -> None:
        last = max(0, -(-len(self.books) // self.columns) - self.visible_rows)
        top = max(0, min(last, self.top + rows))
        if top != self.top:
            self.top = top
            first, end = self.in_view().start, self.in_view().stop
            if not first <= self.cursor < end and end > first:
                self.cursor = min(max(self.cursor, first), end - 1)
                self.post_message(self.Highlighted(self.current))
            self.refresh()
            self.schedule()

    # -- thumbnails ------------------------------------------------------------

    def _drawn_size(self) -> tuple:
        kitty = graphics.supported()
        cell = graphics.cell_size(self.app.size.width, self.app.size.height) if kitty else (0, 0)
        return (kitty, cell, CELL_WIDTH - 2, THUMB_ROWS)

    def schedule(self) -> None:
        """Load the thumbnails in view first, then those of the next page; send or forget pictures."""
        if not self.is_attached or not self.size.width:
            return
        size = self._drawn_size()
        shown = list(self.in_view())
        after = range(shown[-1] + 1 if shown else 0, min(len(self.books), (shown[-1] + 1 if shown else 0) + self.visible_rows * self.columns))
        wanted = [self.books[i] for i in [*shown, *after]]
        wanted_ids = {book.id for book in wanted}
        for book_id, future in list(self._loading.items()):
            if book_id not in wanted_ids and future.cancel():
                del self._loading[book_id]
        for book in wanted:
            thumb = self.thumbs.get(book.id)
            if (thumb is not None and thumb.size == size) or book.id in self._loading:
                continue
            result = images.result_of(book)
            if result is None:
                continue
            self._loading[book.id] = pool().submit(self._load, book.id, result, size)
        self._sync_pictures()

    def _load(self, book_id: int, result: images.ImageResult, size: tuple) -> None:
        """In a thread of the pool: download and draw one thumbnail."""
        try:
            path = images.thumbnail(result)
            thumb = draw(path, size[0], size[1], size[2], size[3])
        except Exception as exc:  # noqa: BLE001 - shown in the cell
            from lectern import net

            thumb = Thumb(size, failed=net.describe(exc))
        try:
            self.app.call_from_thread(self._ready, book_id, thumb)
        except Exception:  # noqa: BLE001 - the app has ended
            pass

    def _ready(self, book_id: int, thumb: Thumb) -> None:
        self._loading.pop(book_id, None)
        self.thumbs[book_id] = thumb
        while len(self.thumbs) > 600:
            del self.thumbs[next(iter(self.thumbs))]
        if self._send_timer is None:
            self._send_timer = self.set_timer(SEND_DELAY, self._sync_pictures)
        self.refresh()

    def _sync_pictures(self) -> None:
        """Make the terminal know the pictures in view, and forget the others."""
        self._send_timer = None
        if not self.is_attached:
            return
        in_view: dict[int, graphics.Picture] = {}
        if self.display:
            for index in self.in_view():
                thumb = self.thumbs.get(self.books[index].id)
                if thumb is not None and thumb.picture is not None:
                    in_view[self.books[index].id] = thumb.picture
        self._forget([book_id for book_id in self._shown if book_id not in in_view or self._shown[book_id] != in_view[book_id]])
        new = list({picture.id: picture for book_id, picture in in_view.items() if book_id not in self._shown}.values())
        self._shown.update(in_view)
        send = getattr(self.app, "send_pictures", None)
        if new and send is not None:
            send(new)

    def _forget(self, book_ids: list[int]) -> None:
        gone = {picture.id: picture for picture in (self._shown.pop(book_id) for book_id in book_ids if book_id in self._shown)}
        for picture in self._shown.values():  # the same picture in another cell still in view
            gone.pop(picture.id, None)
        forget = getattr(self.app, "forget_pictures", None)
        if gone and forget is not None:
            forget(list(gone.values()))

    # -- drawing ----------------------------------------------------------------

    def render_line(self, y: int) -> Strip:
        width, base = self.size.width, self.rich_style
        if not self.books:
            if y == 1 and self.message:
                return Strip([Segment(self.message[:width], base + Style(italic=True, dim=True))]).adjust_cell_length(width, base)
            return Strip.blank(width, base)
        row, line = self.top + y // CELL_HEIGHT, y % CELL_HEIGHT
        left = max(0, (width - self.columns * CELL_WIDTH) // 2)
        segments = [Segment(" " * left, base)]
        for column in range(self.columns):
            index = row * self.columns + column
            if index >= len(self.books):
                break
            segments += self._cell_line(index, line, base)
        return Strip(segments).adjust_cell_length(width, base)

    def _cell_line(self, index: int, line: int, base: Style) -> list[Segment]:
        book = self.books[index]
        result = images.result_of(book)
        chosen = index == self.cursor
        inner = CELL_WIDTH - 2
        accent = Style(color="cyan" if self.has_focus else "grey50", bold=True)
        edge = [Segment("▌" if chosen else " ", base + accent)]
        end = [Segment("▐" if chosen and line < CELL_HEIGHT - 1 else " ", base + accent)]
        if line == CELL_HEIGHT - 1:
            return [Segment(" " * CELL_WIDTH, base)]
        if chosen and line == CELL_HEIGHT - 2:
            edge, end = [Segment("▌", base + accent)], [Segment("▐", base + accent)]
        if line < THUMB_ROWS:
            body = self._thumb_line(book.id, line, inner, base)
        else:
            body = self._caption(book, result, line - THUMB_ROWS, inner, base, chosen)
        return [*edge, *body, *end]

    def _thumb_line(self, book_id: int, line: int, inner: int, base: Style) -> list[Segment]:
        thumb = self.thumbs.get(book_id)
        if thumb is None or thumb.failed:
            if line == THUMB_ROWS // 2:
                words = ("✗ " + thumb.failed) if thumb is not None else symbols.busy()
                text = Text(words[:inner], style="dim")
                text.align("center", inner)
                return [Segment(text.plain, base + Style(dim=True))]
            return [Segment(" " * inner, base)]
        if thumb.picture is not None:
            picture = thumb.picture
            if line >= picture.rows:
                return [Segment(" " * inner, base)]
            pad = max(0, (inner - picture.columns) // 2)
            cells = picture.row(line, base)[:inner]
            return [Segment(" " * pad, base), *cells, Segment(" " * max(0, inner - pad - len(cells)), base)]
        rows = thumb.rows or []
        top = max(0, (THUMB_ROWS - len(rows)) // 2)
        if not top <= line < top + len(rows):
            return [Segment(" " * inner, base)]
        cells = rows[line - top][:inner]
        pad = max(0, (inner - len(cells)) // 2)
        return [Segment(" " * pad, base), *cells, Segment(" " * max(0, inner - pad - len(cells)), base)]

    def _caption(self, book: Book, result: images.ImageResult | None, line: int, inner: int, base: Style, chosen: bool) -> list[Segment]:
        if line == 0:
            text = Text(symbols.badge(book.source) + " ", style="cyan")
            text.append(book.short_title, style="bold reverse" if chosen and self.has_focus else "bold" if chosen else "")
        else:
            symbol, _, colour = images.mark(result) if result else ("?", "", "yellow")
            text = Text(f"{symbol} ", style=colour)
            reason = self.extra.get(book.id, "")
            text.append(book.authors or reason or (result.source_name if result else ""), style="dim")
        text.truncate(inner, overflow="ellipsis", pad=True)
        segments = list(text.render(self.app.console))
        return [Segment(segment.text, base + segment.style if segment.style else base) for segment in segments if segment.text and segment.text != "\n"]
