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
    """Split text into paragraphs; formulas become readable text."""
    return paragraphs_with_formulas(text)[0]


def paragraphs_with_formulas(text: str) -> tuple[list[str], dict[int, str]]:
    """Paragraphs, and the LaTeX of those that are displayed formulas."""
    from lectern import code, mathtext

    if code.language(text) is not None:
        return _paragraphs(code.strip(text)), {}
    paras = _paragraphs(text)
    return mathtext.split(paras) if mathtext.has_math(text) else (paras, {})


def _paragraphs(text: str) -> list[str]:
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
    """Indices of paragraphs containing ``needle``; capitals make it case-sensitive."""
    needle = needle.strip()
    if not needle:
        return []
    if needle != needle.lower():  # smartcase: capitals make it case-sensitive
        return [i for i, para in enumerate(paras) if needle in para]
    return [i for i, para in enumerate(paras) if needle in para.lower()]


_HEADING = re.compile(
    r"(?:(?i:chapter|book|part|section|letter|act|scene|volume|canto|preface|introduction|prologue|epilogue|appendix|"
    r"abstract|contents|references|conclusions?|chapitre|livre|partie|kapitel|teil)\b|\d+(?:\.\d+)*\.?\s+[A-ZÀ-Þ]|"
    r"[IVXLC]+\.?(?:\s|$))"
)


def headings(paras: list[str]) -> list[int]:
    """Indices of paragraphs that look like headings."""
    found = []
    for index, para in enumerate(paras):
        if para.startswith("■ "):  # a file in a diff
            found.append(index)
            continue
        line = " ".join(para.split())
        if not line or len(line) > 80 or para.count("\n") > 2 or "|" in line or "•" in line:
            continue
        if not any(char.isalnum() for char in line) or line.endswith((",", ";", ":")):
            continue
        capitals = line == line.upper() and sum(char.isalpha() for char in line) >= 3
        marked = bool(_HEADING.match(line)) and not line.endswith((".”", "?", "!")) and len(line) <= 60
        following = paras[index + 1] if index + 1 < len(paras) else ""
        # wiki subheadings: a short line without a full stop before real prose
        bare = (
            line[0].isupper() and len(line) <= 60 and not line.endswith((".", "!", "?", "”", '"', ")"))
            and not para.startswith(" ") and len(following) > 120 and "\n" not in following
        )
        if capitals or marked or bare:
            found.append(index)
    return found
