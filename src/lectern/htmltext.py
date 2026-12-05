"""Convert rendered wiki HTML to plain text for the reader.

The output follows the conventions of ``text.paragraphs``: blocks separated by
blank lines, and blocks whose line breaks matter (lists, verse, tables, code)
indented on every line.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import unquote

from lectern import mathml, tables

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SKIP_TAGS = {
    "audio", "button", "canvas", "figure", "form", "iframe", "nav", "noscript", "object", "script",
    "select", "style", "svg", "template", "textarea", "title", "video",
}
SKIP_CLASSES = {
    "ambox", "catlinks", "hatnote", "infobox", "ltx_note_mark", "ltx_tag_note", "metadata", "mw-editsection", "mw-empty-elt",
    "mw-cite-backlink", "navbox", "navigation-not-searchable", "noprint",
    "shortdescription", "sidebar", "sistersitebox", "thumb", "toc",
    "ws-noexport", "ws-pagenum", "pagenum",
}
BLOCKS = {
    "address", "article", "aside", "blockquote", "center", "dd", "div", "dl", "dt", "figcaption", "figure", "footer",
    "header", "hr", "main", "ol", "p", "section", "table", "ul",
}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


_SPAN = re.compile(r"\\\((.+?)\\\)", re.S)
_LABEL = re.compile(
    r"(?P<kind>Figure|Fig\.|Table|Tab\.|Algorithm|Listing|Scheme|Box|Chart|Plate)\s*(?P<number>(?:[A-Z]?\d+[\w.]*|[IVX]+)(?<!\.))?\s*[:.|]?\s+",
)
# Kinds of block: kept lines, prose, a table, a caption.
KEPT, PROSE, TABLE, CAPTION = True, False, "table", "caption"


def caption(content: str, kind: str = "Figure") -> str:
    """A caption as ``[Figure 3] Text``: its label in brackets, then the text."""
    content = " ".join(content.split())
    match = _LABEL.match(content + " ")
    if match:
        label = match.group("kind")
        label = {"Fig.": "Figure", "Tab.": "Table"}.get(label, label)
        number = match.group("number")
        rest = content[match.end():].strip() if match.end() <= len(content) else ""
        return f"[{label} {number}] {rest}".rstrip() if number else f"[{label}] {rest}".rstrip()
    return f"[{kind}] {content}".rstrip()


class _Converter(HTMLParser):
    def __init__(self, figures: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_tags = SKIP_TAGS - {"figure"} if figures else SKIP_TAGS
        self.blocks: list[tuple[bool, str]] = []  # (keep lines, text)
        self.links: list[str] = []
        self.buf: list[str] = []
        self.skip: list[str] = []  # open tags inside a skipped element
        self.math: str | None = None
        self.math_nodes: list[mathml.Node] = []  # open MathML elements
        self.math_display = False
        self.row_equation = False  # the table row holds a displayed formula
        self.in_annotation = False
        self.pre = 0
        self.lists: list[list] = []  # [tag, counter]
        self.prefix = ""
        self.row: list[str] | None = None
        self.cells: list[tuple[bool, int, int]] = []  # header?, colspan, rowspan of each cell of the row
        self.table_rows: list[tuple[bool, list[tuple[str, int, int]]]] = []
        self.tables = 0  # open tables; only the outermost one's rows are rows
        self.caption: list[str] = []  # tags whose text is a caption
        self.caption_kind = "Figure"
        self._figure_class = ""
        self.figures: list[int] = []  # where the blocks of each open figure start
        self.reflists: list[list] = []  # [tag, numbered?, counter] of open lists of references

    # -- output ------------------------------------------------------------

    def flush(self, keep: bool = False) -> None:
        if self.caption:
            return  # a caption is one block, made at its end
        raw = re.sub("[\u00ad\u200b\u2060\ufeff]", "", "".join(self.buf))
        self.buf = []
        if self.pre:
            lines = [line.rstrip() for line in raw.strip("\n").split("\n")]
        else:
            lines = [re.sub(r"\s+", " ", line).strip() for line in raw.split("\n")]
        lines = [line for line in lines if line]
        if not lines:
            return
        if self.prefix:
            lines[0] = self.prefix + lines[0]
            self.prefix = ""
            keep = True
        elif self.lists:
            lines[0] = "  " * len(self.lists) + lines[0]
            keep = True
        if keep or len(lines) > 1 or self.pre:
            lines = [line if line.startswith(" ") and not self.pre else "  " + line for line in lines]
            self.blocks.append((True, "\n".join(lines)))
        else:
            self.blocks.append((False, lines[0]))

    # -- parser events -----------------------------------------------------

    def handle_starttag(self, tag: str, attrs) -> None:
        if self.skip:
            if tag not in VOID:
                self.skip.append(tag)
            return
        attr = dict(attrs)
        if self.math is not None:
            if tag == "annotation" and "tex" in (attr.get("encoding") or "tex"):
                self.in_annotation = True
            if tag not in VOID:
                node = mathml.Node(tag, {name: value or "" for name, value in attrs})
                self.math_nodes[-1].children.append(node)
                self.math_nodes.append(node)
            return
        if tag == "math":
            self.math = attr.get("alttext") or ""
            self.math_nodes = [mathml.Node("math")]
            self.math_display = attr.get("display") == "block" or "mwe-math-element-block" in (attr.get("class") or "")
            if self.row is not None and self.row_equation:
                self.math_display = True
            return
        classes = set((attr.get("class") or "").split())
        style = re.sub(r"\s+", "", attr.get("style") or "").lower()
        hidden = "display:none" in style and not any(c.startswith("mwe-math") for c in classes)
        if tag in self.skip_tags or classes & SKIP_CLASSES or hidden:
            if tag not in VOID:
                self.skip.append(tag)
            return
        if tag == "a" and attr.get("href"):
            self.links.append(attr["href"])
        if tag == "table":
            self.tables += 1
            if self.tables == 1:
                self.flush()
                self.table_rows = []
            return
        if self.tables > 1:
            if tag in ("td", "th", "tr", "br") or tag in BLOCKS or tag == "li":
                self.buf.append(" ")
            return
        caption = tag in ("figcaption", "caption") or classes & {"thumbcaption", "ltx_caption"}
        if caption and not self.caption and self.row is None:
            self.flush()
            self.caption_kind = "Table" if tag == "caption" or "ltx_table" in self._figure_class else "Figure"
            self.caption.append(tag)
            return
        if self.caption:
            if tag not in VOID:
                self.caption.append(tag)
            if tag == "br" or tag in BLOCKS:
                self.buf.append(" ")
            return
        if tag == "figure":
            self.flush()
            self.figures.append(len(self.blocks))
            self._figure_class = " ".join(classes)
        if tag in ("ol", "ul") and classes & {"references", "ltx_biblist"}:
            self.flush()
            self.reflists.append([tag, "references" in classes, 0])
            return
        if tag == "li" and self.reflists and not self.lists:
            self.flush()
            self.reflists[-1][2] += 1
            if self.reflists[-1][1]:
                self.buf.append(f"[{self.reflists[-1][2]}] ")
            return
        if tag == "br":
            self.buf.append(" " if self.row is not None else "\n")
        elif self.row is not None and tag in ("td", "th"):
            self.row.append("")
            self._cell()
            self.cells.append((tag == "th", _span(attr.get("colspan")), _span(attr.get("rowspan"))))
        elif tag == "tr":
            self.flush()
            self.row = []
            self.cells = []
            self.row_equation = "ltx_equation" in classes or "ltx_eqn_row" in classes
        elif self.row is not None:
            if tag in BLOCKS or tag == "li":
                self.buf.append(" ")
        elif tag == "pre":
            self.flush()
            self.pre += 1
        elif tag in HEADINGS or tag in BLOCKS:
            self.flush()
            if tag in ("ul", "ol"):
                self.lists.append([tag, 0])
        elif tag == "li":
            self.flush()
            level = max(len(self.lists), 1)
            marker = "• "
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                marker = f"{self.lists[-1][1]}. "
            self.prefix = "  " * level + marker

    def _cell(self) -> None:
        """Move text collected so far into the previous cell of the row."""
        content = " ".join("".join(self.buf).split())
        self.buf = []
        assert self.row is not None
        if len(self.row) >= 2:
            self.row[-2] += content

    def _end_row(self) -> None:
        assert self.row is not None
        self.row.append("")
        self._cell()
        cells = [cell for cell in self.row if cell]
        if cells and self.row_equation:
            # the parts of one formula, and perhaps its number
            formula = " ".join(part for cell in cells for part in _SPAN.findall(cell))
            number = next((cell for cell in cells if re.fullmatch(r"\([\w.]+\)", cell)), "")
            if formula:
                formula = formula.replace("\\displaystyle", "").strip()
                self.blocks.append((False, f"\\[{formula}" + (f"\\qquad{number}" if number else "") + "\\]"))
                self.row = None
                return
        texts = [" ".join(cell.split()) for cell in self.row[:-1]] if self.row is not None else []
        self.row = None
        if cells:
            spans = self.cells + [(False, 1, 1)] * (len(texts) - len(self.cells))
            head = all(spans[i][0] for i, text in enumerate(texts) if text) and any(s[0] for s in spans)
            self.table_rows.append((head, [(text, spans[i][1], spans[i][2]) for i, text in enumerate(texts)]))

    def _end_table(self) -> None:
        rows, self.table_rows = self.table_rows, []
        if not rows:
            return
        if all(sum(bool(text) for text, _, _ in cells) <= 1 for _, cells in rows):
            for _, cells in rows:  # a lone cell is usually layout, not data
                text = " ".join(text for text, _, _ in cells if text)
                if text:
                    self.blocks.append((PROSE, text))
            return
        self.blocks.append((TABLE, tables.encode(tables.grid(rows))))

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag in self.skip:
                while self.skip.pop() != tag:
                    pass
            return
        if self.math is not None:
            if tag == "annotation":
                self.in_annotation = False
            if tag != "math":
                if any(node.tag == tag for node in self.math_nodes[1:]):
                    while self.math_nodes.pop().tag != tag:
                        pass
            else:
                tex = _clean_math(self.math) or mathml.to_tex(self.math_nodes[0])
                self.math = None
                if not tex:
                    pass
                elif self.math_display and self.row is None:
                    prefix = "".join(self.buf).strip()
                    if prefix:
                        self.flush()
                    self.blocks.append((False, f"\\[{tex}\\]"))
                else:
                    self.buf.append(f"\\({tex}\\)")
            return
        if tag == "table" and self.tables:
            self.tables -= 1
            if self.tables == 0:
                if self.row is not None:
                    self._end_row()
                self._end_table()
            return
        if self.tables > 1:
            return
        if self.caption:
            if tag in self.caption:
                while self.caption.pop() != tag:
                    pass
            if not self.caption:
                content = " ".join("".join(self.buf).split())
                self.buf = []
                if content:
                    self.blocks.append((CAPTION, caption(content, self.caption_kind)))
            return
        if tag == "figure" and self.figures:
            self.flush()
            start = self.figures.pop()
            mine = self.blocks[start:]
            # captions above what they describe
            self.blocks[start:] = [b for b in mine if b[0] == CAPTION] + [b for b in mine if b[0] != CAPTION]
            return
        if tag in ("ol", "ul") and self.reflists and self.reflists[-1][0] == tag and not self.lists:
            self.flush()
            self.reflists.pop()
            return
        if tag == "li" and self.reflists and not self.lists:
            self.flush()
            return
        if tag == "tr" and self.row is not None:
            self._end_row()
        elif self.row is not None:
            if tag in BLOCKS or tag == "li":
                self.buf.append(" ")
        elif tag == "pre" and self.pre:
            self.flush(keep=True)
            self.pre -= 1
        elif tag in HEADINGS:
            self.buf = [" ".join("".join(self.buf).split())]
            if tag in ("h1", "h2"):
                self.buf = [self.buf[0].upper()]
            self.flush()
        elif tag in BLOCKS or tag == "li":
            self.flush()
            if tag in ("ul", "ol") and self.lists:
                self.lists.pop()
            if tag == "li":
                self.prefix = ""

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        if self.math is not None:
            if self.in_annotation and not self.math:
                self.math = data
            self.math_nodes[-1].text += data
            return
        # Source line breaks are only spaces; real ones come from <br>.
        self.buf.append(data if self.pre else re.sub(r"\s+", " ", data))

    def result(self) -> str:
        self.close()
        if self.row is not None:
            self._end_row()
        if self.table_rows:
            self._end_table()
        self.flush()
        out = ""
        previous_kept = False
        for kept, block in self.blocks:
            if out:
                out += "\n" if kept is True and previous_kept is True else "\n\n"
            out += block
            previous_kept = kept
        return out + "\n" if out else ""


def _span(value: str | None) -> int:
    try:
        return max(1, int((value or "1").strip()))
    except ValueError:
        return 1


def _clean_math(tex: str) -> str:
    tex = " ".join(tex.split())
    match = re.fullmatch(r"\{\\displaystyle (.*)\}", tex)
    return match.group(1).strip() if match else tex


def convert(html: str, figures: bool = False) -> tuple[str, list[str]]:
    """Return the plain text and the link targets, in document order.

    With ``figures``, figure captions are kept.
    """
    converter = _Converter(figures)
    converter.feed(html)
    return converter.result(), converter.links


def subpages(links: list[str], title: str) -> list[str]:
    """Titles among ``links`` that are subpages of ``title``, without repeats."""
    found: dict[str, None] = {}
    for link in links:
        if not link.startswith("/wiki/"):
            continue
        name = unquote(link[len("/wiki/"):].split("#", 1)[0]).replace("_", " ")
        if name.startswith(title + "/"):
            found[name] = None
    return list(found)
