"""Convert rendered wiki HTML to plain text for the reader.

The output follows the conventions of ``text.paragraphs``: blocks separated by
blank lines, and blocks whose line breaks matter (lists, verse, tables, code)
indented on every line.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import unquote

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SKIP_TAGS = {
    "audio", "button", "canvas", "figure", "form", "iframe", "nav", "noscript", "object", "script",
    "select", "style", "svg", "template", "textarea", "title", "video",
}
SKIP_CLASSES = {
    "ambox", "catlinks", "hatnote", "infobox", "ltx_note_mark", "ltx_tag_note", "metadata", "mw-editsection", "mw-empty-elt",
    "mw-references-wrap", "navbox", "navigation-not-searchable", "noprint", "reference",
    "references", "reflist", "shortdescription", "sidebar", "sistersitebox", "thumb", "toc",
    "ws-noexport", "ws-pagenum", "pagenum",
}
BLOCKS = {
    "address", "article", "aside", "blockquote", "center", "dd", "div", "dl", "dt", "figcaption", "figure", "footer",
    "header", "hr", "main", "ol", "p", "section", "table", "ul",
}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


class _Converter(HTMLParser):
    def __init__(self, figures: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_tags = SKIP_TAGS - {"figure"} if figures else SKIP_TAGS
        self.blocks: list[tuple[bool, str]] = []  # (keep lines, text)
        self.links: list[str] = []
        self.buf: list[str] = []
        self.skip: list[str] = []  # open tags inside a skipped element
        self.math: str | None = None
        self.in_annotation = False
        self.pre = 0
        self.lists: list[list] = []  # [tag, counter]
        self.prefix = ""
        self.row: list[str] | None = None

    # -- output ------------------------------------------------------------

    def flush(self, keep: bool = False) -> None:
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
            if tag == "annotation":
                self.in_annotation = True
            return
        if tag == "math":
            self.math = attr.get("alttext") or ""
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
        if tag == "br":
            self.buf.append(" " if self.row is not None else "\n")
        elif self.row is not None and tag in ("td", "th"):
            self.row.append("")
            self._cell()
        elif tag == "tr":
            self.flush()
            self.row = []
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
        self.row = None
        if cells:
            line = " | ".join(cells)
            # A lone cell is usually layout, not data.
            self.blocks.append((False, line) if len(cells) == 1 else (True, "  " + line))

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag in self.skip:
                while self.skip.pop() != tag:
                    pass
            return
        if self.math is not None:
            if tag == "annotation":
                self.in_annotation = False
            elif tag == "math":
                self.buf.append(_clean_math(self.math))
                self.math = None
            return
        if tag in ("tr", "table") and self.row is not None:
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
            return
        # Source line breaks are only spaces; real ones come from <br>.
        self.buf.append(data if self.pre else re.sub(r"\s+", " ", data))

    def result(self) -> str:
        self.close()
        if self.row is not None:
            self._end_row()
        self.flush()
        out = ""
        previous_kept = False
        for kept, block in self.blocks:
            if out:
                out += "\n" if kept and previous_kept else "\n\n"
            out += block
            previous_kept = kept
        return out + "\n" if out else ""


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
