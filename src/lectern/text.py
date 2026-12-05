"""Pure text processing for Gutenberg plain-text books."""

from __future__ import annotations

import re
import textwrap
from typing import Callable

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


def wrap(
    paras: list[str], width: int, breaks: Callable[[str], tuple[int, ...]] | None = None, unbroken: frozenset[int] | set[int] = frozenset(),
) -> list[tuple[int, str]]:
    """Wrap paragraphs to ``width`` columns.

    Returns ``(paragraph_index, line)`` pairs. Paragraphs are separated by an
    empty line attributed to the preceding paragraph. With ``breaks`` (where a
    word may be hyphenated) long words of prose are split between lines; the
    lines hold no hyphen, but leave room for one to be shown; never those of the paragraphs
    in ``unbroken``.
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
        elif breaks is not None and index not in unbroken:
            out.extend((index, line) for line in _wrap_hyphenated(para, width, breaks))
        else:
            fast = _wrap_fast(para, width)
            out.extend((index, line) for line in (fast if fast is not None else textwrap.wrap(para, width)) or [""])
        out.append((index, ""))
    if out:
        out.pop()  # no trailing separator
    return out


_LETTERS = re.compile(r"[^\W\d_]{6,}")
_URL = re.compile(r"://|^www\.|@|\.(?:com|org|net|html?)\b")
_DASHES = "-‐–—/"


def _break_points(word: str, breaks: Callable[[str], tuple[int, ...]], syllables: bool = True) -> list[int]:
    """Where a word may be split: after its own hyphens, else (if ``syllables``) between syllables.

    Syllable breaks need a word of six letters or more, two of them before the break
    and three after; names (capitalised words), addresses and words that already have
    a hyphen are not broken at syllables.
    """
    if _URL.search(word):
        return []
    own = [at + 1 for at, char in enumerate(word[:-2]) if char in _DASHES and at > 0]
    if own or not syllables:
        return own
    places = []
    for match in _LETTERS.finditer(word):
        core = match.group(0)
        if core[0].isupper():
            continue
        places += [match.start() + place for place in breaks(core) if 2 <= place <= len(core) - 3]
    return sorted(set(places))


_ODD_HYPHEN = re.compile(r"(?<![^\W\d_]{2})-|-(?![^\W\d_]{2})")
_LONG_WORD: dict[int, re.Pattern] = {}
_LINE: dict[int, re.Pattern] = {}


def _wrap_fast(para: str, width: int) -> list[str] | None:
    """What ``textwrap.wrap`` gives for ordinary prose, a few times faster; None for the unusual.

    Breaks at spaces and after the hyphen of a compound word, as textwrap does; a
    paragraph with tabs, other spacing or a word longer than the line is left to textwrap.
    """
    if width not in _LINE:
        _LINE[width] = re.compile(rf"\S.{{0,{width - 1}}}(?:(?= |$)|(?<=[^\W\d_]{{2}}-)(?=[^\W\d_]{{2}}))")
        _LONG_WORD[width] = re.compile(rf"\S{{{width + 1},}}")
    if "\t" in para or "\n" in para or "\xa0" in para or "  " in para or _LONG_WORD[width].search(para):
        return None
    if "-" in para and _ODD_HYPHEN.search(para):  # textwrap's rules for these are intricate
        return None
    return _LINE[width].findall(para)


def _wrap_hyphenated(para: str, width: int, breaks: Callable[[str], tuple[int, ...]]) -> list[str]:
    """Greedy wrapping that splits a word which does not fit, leaving room for a hyphen.

    Lines are exact slices of the paragraph, so that offsets can be found again. No
    more than two lines in a row end in a hyphen of our own.
    """
    lines: list[str] = []
    start: int | None = None  # where the current line starts in the paragraph
    end = 0
    run = 0  # lines in a row that end in a syllable break
    for match in re.finditer(r"\S+", para):
        a, b = match.span()
        while True:
            if start is None:
                if b - a <= width:
                    start, end = a, b
                    break
                fits = [p for p in _break_points(para[a:b], breaks) if p + 1 <= width]
                cut = a + (fits[-1] if fits else width)
                lines.append(para[a:cut])
                a = cut
                continue
            if b - start <= width:
                end = b
                break
            room = width - (a - start) - 1  # letters before the hyphen
            fits = [p for p in _break_points(para[a:b], breaks, run < 2) if 2 <= p <= room and b - a - p >= 2]
            if fits:
                lines.append(para[start : a + fits[-1]])
                run = 0 if para[a + fits[-1] - 1] in _DASHES else run + 1
                start, a = None, a + fits[-1]
                continue
            lines.append(para[start:end])
            run = 0
            start = None
    if start is not None:
        lines.append(para[start:end])
    return lines or [""]


def justify_gaps(line: str, width: int, even: bool = True) -> dict[int, int]:
    """Spaces to add before words so that a line of prose fills ``width`` cells.

    Maps the index of a word's first character to the spaces added before it.
    The extra spaces go to the left gaps on even lines and to the right ones on
    odd lines, so that they do not line up into rivers. A line that would need
    more than three extra spaces a gap stays ragged.
    """
    from rich.cells import cell_len

    extra = width - cell_len(line)
    if extra <= 0:
        return {}
    places = [match.end() for match in re.finditer(r" +", line.rstrip()) if match.start() > 0]
    if not places or extra > 3 * len(places):
        return {}
    base, rest = divmod(extra, len(places))
    chosen = set(places[:rest] if even else places[len(places) - rest :])
    return {place: base + (place in chosen) for place in places if base + (place in chosen)}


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
