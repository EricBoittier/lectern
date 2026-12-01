"""Pure text processing for Gutenberg plain-text books."""

from __future__ import annotations

import re
import textwrap

_START = re.compile(r"^\*\*\* ?START OF (THE|THIS) PROJECT GUTENBERG EBOOK.*$", re.M)
_END = re.compile(r"^\*\*\* ?END OF (THE|THIS) PROJECT GUTENBERG EBOOK.*$", re.M)


# Terminal escape sequences start with control characters; keep tab and newline.
_CONTROLS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def strip_controls(value: str) -> str:
    """Remove characters that could control the terminal."""
    return _CONTROLS.sub("", value)


def strip_boilerplate(raw: str) -> str:
    """Remove the Gutenberg licence header and footer if the markers exist."""
    text = raw
    start = _START.search(text)
    if start:
        text = text[start.end():]
    end = _END.search(text)
    if end:
        text = text[: end.start()]
    return text.strip("\n")


def paragraphs(text: str) -> list[str]:
    """Split text into paragraphs.

    Prose paragraphs have their lines joined with single spaces. Paragraphs
    where every line is indented (verse, tables, preformatted blocks) are kept
    line for line.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n\n")
    text = strip_controls(text)
    result: list[str] = []
    for block in re.split(r"\n[ \t]*\n+", text):
        lines = [line.expandtabs().rstrip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        if all(line[0].isspace() for line in lines):
            result.append("\n".join(lines))
        else:
            result.append(" ".join(line.strip() for line in lines))
    return result


_BULLET = re.compile(r"\s*(?:•|\d+\.) ")


def _wrap_line(line: str, width: int) -> list[str]:
    """Wrap one preformatted line; continuation lines stay indented."""
    bullet = _BULLET.match(line)
    hang = bullet.end() if bullet else len(line) - len(line.lstrip())
    hang = " " * min(hang, width // 2)
    return textwrap.wrap(line, width, subsequent_indent=hang) or [""]


def wrap(paras: list[str], width: int) -> list[tuple[int, str]]:
    """Wrap paragraphs to ``width`` columns.

    Returns ``(paragraph_index, line)`` pairs. Paragraphs are separated by an
    empty line attributed to the preceding paragraph.
    """
    width = max(width, 10)
    out: list[tuple[int, str]] = []
    for index, para in enumerate(paras):
        if "\n" in para:
            lines = [line.expandtabs() for line in para.split("\n")]
            for line in lines:
                if len(line) <= width:
                    out.append((index, line))
                else:
                    out.extend((index, chunk) for chunk in _wrap_line(line, width))
        else:
            out.extend((index, line) for line in textwrap.wrap(para, width) or [""])
        out.append((index, ""))
    if out:
        out.pop()  # no trailing separator
    return out


def line_starts(paras: list[str], lines: list[tuple[int, str]]) -> list[int]:
    """Where the text of each wrapped line starts in its paragraph.

    Leading spaces of a line do not count, so that offsets survive rewrapping.
    """
    starts: list[int] = []
    current, position = -1, 0
    for para, line in lines:
        if para != current:
            current, position = para, 0
        stripped = line.strip()
        found = paras[para].find(stripped, position)
        if found >= 0:
            position = found
        starts.append(position)
        position += len(stripped)
    return starts


def find(paras: list[str], needle: str) -> list[int]:
    """Indices of paragraphs containing ``needle`` (case-insensitive)."""
    needle = needle.strip().lower()
    if not needle:
        return []
    return [i for i, para in enumerate(paras) if needle in para.lower()]
