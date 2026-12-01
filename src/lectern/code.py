"""Program text and diffs: how they are stored and coloured.

A stored text that is code starts with an invisible marker naming its language,
so that it is never taken for prose or searched for formulas.
"""

from __future__ import annotations

import re
from functools import lru_cache

from rich.style import Style

MARK = "⁣code:"
FILE = "■ "  # starts the heading of a file in a diff
_HEADER = re.compile(rf"{MARK}([\w+#.-]*)\n")

Span = tuple[int, int, Style]


def wrap(content: str, language: str) -> str:
    return f"{MARK}{re.sub(r'[^\w+#.-]', '', language)}\n{content}"


def language(raw: str) -> str | None:
    """The language of a stored text; None for prose."""
    match = _HEADER.match(raw)
    return match.group(1) if match else None


def strip(raw: str) -> str:
    return _HEADER.sub("", raw, count=1)


def indent(content: str) -> str:
    """Keep the lines of program text: indented blocks are never reflowed."""
    return "\n".join("  " + line if line.strip() else "" for line in content.expandtabs(4).split("\n"))


def language_of(name: str) -> str:
    from pygments.lexers import get_lexer_for_filename
    from pygments.util import ClassNotFound

    try:
        return get_lexer_for_filename(name).aliases[0]
    except (ClassNotFound, IndexError):
        return "text"


def format_diff(diff: str) -> str:
    """A unified diff with one heading per file."""
    out: list[str] = []
    files = re.split(r"^diff --git ", diff, flags=re.M)
    for part in files[1:]:
        lines = part.rstrip("\n").split("\n")
        match = re.match(r'"?a/(.*?)"? "?b/(.*?)"?$', lines[0])
        name = match.group(2) if match else lines[0]
        body_at = next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines))
        head, body = lines[1:body_at], lines[body_at:]
        added = sum(line.startswith("+") for line in body)
        removed = sum(line.startswith("-") for line in body)
        notes = [line for line in head if re.match(r"(new file|deleted file|rename|similarity|Binary)", line)]
        out.append(f"{FILE}{name}  (+{added} −{removed})")
        if notes:
            out.append("  " + "; ".join(notes))
        if body:
            out.append(indent("\n".join(body)))
    return "\n\n".join(out)


def diff_summary(diff: str) -> str:
    names = re.findall(r'^diff --git "?a/.*? "?b/(.*?)"?$', diff, re.M)
    added = len(re.findall(r"^\+(?!\+\+ )", diff, re.M))
    removed = len(re.findall(r"^-(?!-- )", diff, re.M))
    return f"{len(names)} file{'s' * (len(names) != 1)} changed, +{added} −{removed}"


class Styler:
    """Colours the paragraphs of a text."""

    def __init__(self, language: str, paras: list[str], colours: dict[str, str]) -> None:
        self.language = language
        self.paras = paras
        self.styles = {name: Style(color=colour) for name, colour in colours.items()}
        self.first_file = next((i for i, para in enumerate(paras) if para.startswith(FILE)), len(paras))
        self._cache: dict[int, list[Span]] = {}

    def spans(self, index: int) -> list[Span]:
        if index not in self._cache:
            self._cache[index] = self._diff(index) if self.language == "diff" else self._program(self.paras[index])
        return self._cache[index]

    def _diff(self, index: int) -> list[Span]:
        if index < self.first_file:
            return []
        para = self.paras[index]
        if para.startswith(FILE):
            return [(0, len(para), self.styles["heading"] + Style(bold=True))]
        spans: list[Span] = []
        position = 0
        for line in para.split("\n"):
            mark = line[2:3]
            kind = {"+": "added", "-": "removed", "@": "hunk", "\\": "comment"}.get(mark)
            if kind:
                spans.append((position, position + len(line), self.styles[kind]))
            position += len(line) + 1
        return spans

    def _program(self, para: str) -> list[Span]:
        lexer = _lexer(self.language)
        if lexer is None or not para.startswith(" "):
            return []
        spans = []
        for start, token, value in lexer.get_tokens_unprocessed(para):
            kind = _kind(str(token))
            if kind and value.strip():
                spans.append((start, start + len(value), self.styles[kind]))
        return spans


@lru_cache(maxsize=32)
def _lexer(name: str):
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound

    try:
        return get_lexer_by_name(name) if name not in ("text", "") else None
    except ClassNotFound:
        return None


def _kind(token: str) -> str | None:
    for prefix, kind in (
        ("Token.Comment", "comment"), ("Token.Literal.String", "string"), ("Token.Literal.Number", "number"),
        ("Token.Keyword", "keyword"), ("Token.Name.Function", "function"), ("Token.Name.Class", "function"),
        ("Token.Name.Decorator", "hunk"), ("Token.Name.Tag", "keyword"), ("Token.Operator.Word", "keyword"),
        ("Token.Generic.Heading", "heading"),
    ):
        if token.startswith(prefix):
            return kind
    return None


def palette(variables: dict[str, str]) -> dict[str, str]:
    """Colours from a theme's variables."""
    return {
        "added": variables["success"], "removed": variables["error"], "hunk": variables["secondary"],
        "comment": variables.get("text-disabled-hex", variables["primary"]), "string": variables["success"],
        "number": variables["warning"], "keyword": variables["secondary"], "function": variables["accent"],
        "heading": variables["accent"],
    }
