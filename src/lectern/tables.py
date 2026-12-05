"""Tables: how they are stored in a text, and how they are laid out to a width.

A table is one paragraph. Every line is a row: indented, then a mark that says
whether it is a header row, then its cells separated by `` | ``::

      ⁢Name | Height
      ⁤Burj Khalifa | 828

The marks are invisible characters, never shown: the reader draws the table
afresh for each column width (``layout``), so its lines are not slices of the
paragraph. Each drawn character knows the offset in the paragraph it shows, so
that search, selection and highlights work as in prose.

Texts saved before tables had marks hold rows like ``  Name | Height``; those
are recognised too (``parse``), their first row taken for the header.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rich.cells import cell_len

HEAD = "⁢"  # starts a header row
BODY = "⁤"  # starts any other row
UP = "⁡"  # a cell taken by the one above (rowspan)
LEFT = "⁣"  # a cell taken by the one to the left (colspan)
SEP = " | "
MARKS = HEAD + BODY + UP + LEFT
INDENT = 2
GAP = 2  # spaces between columns
RULE = "─"
MIN_COLUMN = 4  # narrower columns, and the table is shown as records
_NUMBER = re.compile(
    r"[-+−±~≈<>≤≥]?\s?[$€£¥]?\s?(?:\d[\d,.   ]*|\.\d+)(?:\s?[%‰]|\s?[kKMBG]\b)?(?:\s?±\s?[\d.]+)?"
    r"(?:\s?[×x]\s?10\S*)?(?:\s?\[[^\]]{1,8}\])*\*?"
)
_WORD = re.compile(rf"[^\s{MARKS}]+")


@dataclass(frozen=True)
class Cell:
    start: int  # offset of the text in the paragraph
    end: int
    text: str
    kind: str = ""  # "", "up" or "left"


@dataclass(frozen=True)
class Row:
    head: bool
    cells: tuple[Cell, ...]


@dataclass(frozen=True)
class Table:
    rows: tuple[Row, ...]
    columns: int


@dataclass
class Line:
    """One drawn line: its text and, for each character, the paragraph offset it shows (-1: none)."""

    text: str
    offsets: list[int]
    style: str = ""  # "head", "rule", "alt" (every other row), "title" (of a record)
    labels: list[tuple[int, int]] = field(default_factory=list)  # header names of a record
    first: int = -1  # the smallest offset of the row's own text on this line
    chunks: list[tuple[int, int, int]] = field(default_factory=list)  # (x, offset, length) runs

    def __post_init__(self) -> None:
        runs: list[tuple[int, int, int]] = []
        for x, offset in enumerate(self.offsets):
            if offset < 0:
                continue
            if runs and runs[-1][0] + runs[-1][2] == x and runs[-1][1] + runs[-1][2] == offset:
                runs[-1] = (runs[-1][0], runs[-1][1], runs[-1][2] + 1)
            else:
                runs.append((x, offset, 1))
        self.chunks = runs

    def ranges(self, start: int, end: int) -> list[tuple[int, int]]:
        """Where on the line the paragraph's text from ``start`` to ``end`` is shown."""
        out = []
        for x, offset, length in self.chunks:
            a, b = max(start, offset), min(end, offset + length)
            if a < b:
                out.append((x + a - offset, x + b - offset))
        return out

    def x_of(self, offset: int) -> int | None:
        """The column that shows an offset, or the nearest one before it."""
        best = None
        for x, start, length in self.chunks:
            if start <= offset < start + length:
                return x + offset - start
            if start <= offset:
                best = x + length - 1 if best is None or start + length - 1 > best else best
        return best

    def offset_at(self, x: int) -> int | None:
        """The paragraph offset shown at a column, or the nearest one."""
        if not self.chunks:
            return None
        before = [chunk for chunk in self.chunks if chunk[0] <= x]
        if not before:
            return self.chunks[0][1]
        cx, offset, length = before[-1]
        return offset + min(x - cx, length - 1)


# -- storing -----------------------------------------------------------------


def _clean(cell: str) -> str:
    cell = " ".join(cell.replace(SEP, " ¦ ").split())
    if cell.startswith("| "):
        cell = "¦" + cell[1:]
    if cell.endswith(" |") or cell == "|":
        cell = cell[:-1] + "¦"
    return "".join(char for char in cell if char not in MARKS)


def encode(rows: list[tuple[bool, list[str]]]) -> str:
    """The paragraph of a table: rows of (header?, cells); cells may be UP or LEFT."""
    lines = []
    for head, cells in rows:
        cells = [cell if cell in (UP, LEFT) else _clean(cell) for cell in cells]
        while cells and not cells[-1]:
            cells.pop()
        if cells:
            lines.append(" " * INDENT + (HEAD if head else BODY) + SEP.join(cells))
    return "\n".join(lines)


def grid(rows: list[tuple[bool, list[tuple[str, int, int]]]]) -> list[tuple[bool, list[str]]]:
    """Rows of (text, colspan, rowspan) cells as rows of cells, merged ones marked UP and LEFT."""
    out: list[tuple[bool, list[str]]] = []
    pending: dict[int, int] = {}  # column -> rows still taken from above
    for head, cells in rows:
        row: list[str] = []
        column = 0
        queue = list(cells)
        while queue or any(c >= column and n > 0 for c, n in pending.items()):
            if pending.get(column, 0) > 0:
                pending[column] -= 1
                row.append(UP)
                column += 1
                continue
            if not queue:
                row.append("")
                column += 1
                continue
            text, colspan, rowspan = queue.pop(0)
            colspan, rowspan = max(1, min(colspan, 50)), max(1, min(rowspan, 500))
            row.append(text)
            row.extend([LEFT] * (colspan - 1))
            if rowspan > 1:
                for c in range(column, column + colspan):
                    pending[c] = rowspan - 1
            column += colspan
        out.append((head, row))
    return out


# -- reading -----------------------------------------------------------------


def is_table(para: str) -> bool:
    return para[INDENT : INDENT + 1] in (HEAD, BODY) and para.startswith(" " * INDENT) or _old_table(para)


def _old_table(para: str) -> bool:
    lines = para.split("\n")
    if len(lines) < 2 or not para.startswith("  "):
        return False
    return all(
        line.startswith("  ") and SEP in line and not re.match(r"\s*(?:•|\d+\.) ", line) for line in lines
    )


def parse(para: str) -> Table | None:
    """The table a paragraph holds, or None."""
    if not is_table(para):
        return None
    marked = para[INDENT : INDENT + 1] in (HEAD, BODY)
    rows: list[Row] = []
    position = 0
    for number, line in enumerate(para.split("\n")):
        start = position
        position += len(line) + 1
        body = line.lstrip(" ")
        at = start + len(line) - len(body)
        head = number == 0 if not marked else body.startswith(HEAD)
        if marked and body[:1] in (HEAD, BODY):
            body, at = body[1:], at + 1
        cells = []
        for piece in body.split(SEP):
            stripped = piece.strip(" ")
            lead = len(piece) - len(piece.lstrip(" "))
            kind = "up" if stripped == UP else "left" if stripped == LEFT else ""
            cells.append(Cell(at + lead, at + lead + len(stripped), "" if kind else stripped, kind))
            at += len(piece) + len(SEP)
        rows.append(Row(head, tuple(cells)))
    columns = max((len(row.cells) for row in rows), default=0)
    if columns < 1:
        return None
    return Table(tuple(rows), columns)


def words(para: str) -> list[tuple[int, int]]:
    """The words of a table paragraph, without separators and marks."""
    return [match.span() for match in _WORD.finditer(para) if match.group(0) != "|"]


def cell_at(table: Table, offset: int) -> tuple[int, int] | None:
    for row in table.rows:
        for cell in row.cells:
            if cell.start <= offset <= cell.end and cell.text:
                return cell.start, cell.end
    return None


# -- drawing -----------------------------------------------------------------


Text = tuple[str, list[int]]  # characters and their offsets


def _text(cell: Cell) -> Text:
    return cell.text, list(range(cell.start, cell.end))


def _wrap(text: Text, width: int) -> list[Text]:
    """Greedy wrapping that keeps each character's offset; long words are cut."""
    content, offsets = text
    width = max(width, 1)
    lines: list[Text] = []
    line_chars: list[str] = []
    line_offsets: list[int] = []
    for match in re.finditer(r"\S+", content):
        a, b = match.span()
        word, places = content[a:b], offsets[a:b]
        while word:
            room = width - (len(line_chars) + (1 if line_chars else 0))
            if cell_len(word) <= room:
                if line_chars:
                    line_chars.append(" ")
                    line_offsets.append(offsets[a - 1] if a and content[a - 1] == " " else -1)
                line_chars.extend(word)
                line_offsets.extend(places)
                break
            if line_chars and cell_len(word) <= width:
                lines.append(("".join(line_chars), line_offsets))
                line_chars, line_offsets = [], []
                continue
            if line_chars:
                lines.append(("".join(line_chars), line_offsets))
                line_chars, line_offsets = [], []
            cut = _fit(word, width)
            lines.append((word[:cut], places[:cut]))
            word, places, a = word[cut:], places[cut:], a + cut
    if line_chars:
        lines.append(("".join(line_chars), line_offsets))
    return lines or [("", [])]


def _fit(word: str, width: int) -> int:
    """How many characters of a word fill ``width`` cells (at least one)."""
    cells = 0
    for index, char in enumerate(word):
        cells += cell_len(char)
        if cells > width:
            return max(index, 1)
    return len(word)


def _pad(text: Text, width: int, right: bool) -> Text:
    content, offsets = text
    gap = max(0, width - cell_len(content))
    # wide characters take two cells: the offset list follows characters, not cells
    if right:
        return " " * gap + content, [-1] * gap + offsets
    return content + " " * gap, offsets + [-1] * gap


def _numeric(table: Table) -> list[bool]:
    out = []
    for column in range(table.columns):
        values = [
            row.cells[column].text for row in table.rows
            if not row.head and column < len(row.cells) and row.cells[column].text and row.cells[column].text not in "–—-"
        ]
        numbers = sum(bool(_NUMBER.fullmatch(value)) for value in values)
        out.append(bool(values) and numbers * 3 >= len(values) * 2)
    return out


def _spans(row: Row, columns: int) -> list[tuple[int, int, Cell | None]]:
    """(first column, columns taken, cell) for each cell that starts in a row."""
    cells = list(row.cells) + [None] * (columns - len(row.cells))
    out: list[tuple[int, int, Cell | None]] = []
    for column, cell in enumerate(cells):
        if cell is not None and cell.kind == "left" and out:
            first, taken, owner = out[-1]
            out[-1] = (first, taken + 1, owner)
        else:
            out.append((column, 1, cell))
    return out


def _widths(table: Table, available: int) -> list[int] | None:
    """Widths of the columns that fit ``available`` cells, or None if they cannot."""
    natural = [1] * table.columns
    least = [1] * table.columns
    for row in table.rows:
        for column, taken, cell in _spans(row, table.columns):
            if cell is None or taken != 1 or not cell.text:
                continue
            natural[column] = max(natural[column], cell_len(cell.text))
            longest = max((cell_len(word) for word in cell.text.split()), default=1)
            least[column] = max(least[column], min(longest, 14))
    least = [min(n, max(m, MIN_COLUMN)) for n, m in zip(natural, least)]
    gaps = GAP * (table.columns - 1)
    if sum(natural) + gaps <= available:
        return natural
    if sum(least) + gaps > available:
        return None
    widths = list(least)
    room = available - gaps - sum(widths)
    while room > 0:  # give a cell at a time to the column that wants the most, relatively
        wanting = [(natural[c] - widths[c]) / natural[c] for c in range(table.columns) if widths[c] < natural[c]]
        if not wanting:
            break
        column = max((c for c in range(table.columns) if widths[c] < natural[c]), key=lambda c: (natural[c] - widths[c]) / natural[c])
        widths[column] += 1
        room -= 1
    return widths


def layout(table: Table, width: int) -> list[Line]:
    """The table drawn ``width`` cells wide: as a grid if it fits, else one record per row."""
    available = width - INDENT
    widths = _widths(table, available) if table.columns > 1 else None
    if widths is None:
        return _records(table, available)
    return _grid(table, widths)


def _own_first(offsets: list[int]) -> int:
    return min((offset for offset in offsets if offset >= 0), default=-1)


def _grid(table: Table, widths: list[int]) -> list[Line]:
    numeric = _numeric(table)
    lines: list[Line] = []
    head_done = not table.rows[0].head if table.rows else True
    body_number = 0
    total = sum(widths) + GAP * (len(widths) - 1)
    for row in table.rows:
        if not row.head and not head_done:
            head_done = True
            rule = (" " * GAP).join(RULE * w for w in widths)
            lines.append(Line(" " * INDENT + rule, [-1] * (INDENT + len(rule)), "rule"))
        pieces = []
        for column, taken, cell in _spans(row, table.columns):
            span_width = sum(widths[column : column + taken]) + GAP * (taken - 1)
            right = numeric[column] and taken == 1
            if cell is None or not cell.text:
                pieces.append((span_width, right, [("", [])]))
            else:
                pieces.append((span_width, right, _wrap(_text(cell), span_width)))
        height = max(len(wrapped) for _, _, wrapped in pieces)
        style = "head" if row.head else ("alt" if body_number % 2 else "")
        if not row.head:
            body_number += 1
        for index in range(height):
            chars, offsets = " " * INDENT, [-1] * INDENT
            for number, (span_width, right, wrapped) in enumerate(pieces):
                if number:
                    chars += " " * GAP
                    offsets += [-1] * GAP
                content, places = _pad(wrapped[index] if index < len(wrapped) else ("", []), span_width, right)
                chars += content
                offsets += places
            if style != "alt":
                cut = len(chars.rstrip())
                chars, offsets = chars[:cut], offsets[:cut]
            else:
                chars, offsets = chars[: INDENT + total], offsets[: INDENT + total]
            lines.append(Line(chars, offsets, style, first=_own_first(offsets)))
    return lines


def _labels(table: Table) -> list[Text]:
    """The name of each column, from all header rows."""
    names: list[list[Text]] = [[] for _ in range(table.columns)]
    for row in table.rows:
        if not row.head:
            continue
        for column, taken, cell in _spans(row, table.columns):
            if cell is None or not cell.text:
                continue
            for c in range(column, column + taken):
                if not names[c] or names[c][-1][0] != cell.text:
                    names[c].append(_text(cell))
    out = []
    for parts in names:
        content, offsets = "", []
        for text, places in parts:
            if content:
                content, offsets = content + " ", offsets + [-1]
            content, offsets = content + text, offsets + places
        out.append((content, offsets))
    return out


def _records(table: Table, available: int) -> list[Line]:
    labels = _labels(table)
    label_width = min(max((cell_len(text) for text, _ in labels), default=0), max(8, available // 3))
    value_width = max(available - (label_width + GAP if label_width else 0), 8)
    above: dict[int, Cell] = {}  # the last cell with text in each column, for merged ones
    lines: list[Line] = []
    for row in table.rows:
        if row.head:
            continue
        if lines:
            lines.append(Line("", []))
        title_done = False
        for column, taken, cell in _spans(row, table.columns):
            if cell is not None and cell.kind == "up" and column in above:
                value, own = _text(above[column]), False
            elif cell is None or not cell.text:
                continue
            else:
                value, own = _text(cell), True
                for c in range(column, column + taken):
                    above[c] = cell
            label = labels[column] if column < len(labels) else ("", [])
            label_lines = _wrap(label, label_width) if label_width and label[0] else [("", [])]
            value_lines = _wrap(value, value_width)
            for index in range(max(len(label_lines), len(value_lines))):
                chars, offsets = " " * INDENT, [-1] * INDENT
                spans = []
                if label_width:
                    content, places = _pad(label_lines[index] if index < len(label_lines) else ("", []), label_width, False)
                    if content.strip():
                        spans.append((INDENT, INDENT + len(content.rstrip())))
                    chars, offsets = chars + content + " " * GAP, offsets + places + [-1] * GAP
                content, places = value_lines[index] if index < len(value_lines) else ("", [])
                chars, offsets = chars + content, offsets + places
                cut = len(chars.rstrip())
                own_places = places if own else []
                style = "title" if not title_done else ""
                lines.append(Line(chars[:cut], offsets[:cut], style, spans, _own_first(own_places)))
            title_done = True
    return lines
