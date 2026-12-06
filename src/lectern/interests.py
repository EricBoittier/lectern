"""What the feed looks for: the reader's interests.

They come from two places: the rabbit holes of the notebook, and a note the
reader keeps by hand, ``Interests.md`` at the top of the notebook folder.
That note is read leniently:

    ## Protein folding                    a heading of level 2 or more is an interest;
    alphafold, cryo-em                    the lines below it add words that match it
    in:arxiv in:hn r/bioinformatics       and where to look: sources, subreddits,
    @someone                              people (matched against authors)

    - Rust: borrow checker, async  in:lobsters
                                          a bullet outside such a heading is an interest too;
                                          words after a colon match it, indented bullets add more

``-word`` keeps out what mentions the word. A level-1 heading is only a
title, and anything inside ``<!-- -->`` or ``%% %%`` is a comment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from lectern import images, mediasources, net, sources
from lectern.ui import tabs

FILE = "Interests.md"
MAX_INTERESTS = 12
DECLARED, HOLE = "interest", "rabbit hole"
# Where an interest is looked for when it names no source: quick and fresh.
DEFAULT_SOURCES = ("hn", "arxiv")
# Sources with nothing fresh to search, or only the reader's own things.
UNSUITABLE = {sources.MAIL, sources.LIBRARY, sources.BROWSER, sources.GUTENBERG, "docs", *images.NAMES, *mediasources.SOURCES}

TEMPLATE = """\
# Interests

<!--
What the Feed looks for, besides your rabbit holes. One interest per heading
(## and deeper) or per bullet. Lectern rereads this note whenever the Feed
refreshes (r in the Feed).

Below a heading, or after a colon on a bullet line:
  words, phrases           what matches it, separated by commas
  in:arxiv in:hn           where to search for it (any in: of the search box;
                           without one: Hacker News and arXiv)
  r/python                 a subreddit to read for it
  @name                    a person: their posts match wherever they appear
  -word                    leave out what mentions this word

For example:

## Protein folding
alphafold, structure prediction, cryo-em
in:arxiv in:hn r/bioinformatics

- Rust: borrow checker, async  in:lobsters r/rust
- Climate policy
-->
"""

_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)|%%.*?(?:%%|\Z)", re.DOTALL)
_FRONT = re.compile(r"\A---\n.*?\n---[ \t]*(?:\n|\Z)", re.DOTALL)
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*)$")
_TOKEN = re.compile(r"(?<!\S)(?:in|kind):(\S+)|(?<!\S)/?r/([A-Za-z0-9_]{2,21})\b|(?<![\w@])@([\w.-]+\w)|(?<!\S)-(\w[\w-]*)", re.IGNORECASE)


@dataclass(frozen=True)
class Interest:
    name: str
    keywords: tuple[str, ...] = ()  # matched in titles and summaries; the name's own words come first
    sources: tuple[str, ...] = ()  # where it is searched; DEFAULT_SOURCES when empty
    subreddits: tuple[str, ...] = ()
    people: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    origin: str = DECLARED  # or HOLE

    @property
    def terms(self) -> tuple[str, ...]:
        """What matches it: its name, then its keywords."""
        return tuple(dict.fromkeys(term for term in (self.name, *self.keywords) if term))

    @property
    def searched(self) -> tuple[str, ...]:
        return self.sources or DEFAULT_SOURCES


@dataclass
class _Draft:
    name: str
    details: list[str] = field(default_factory=list)


def path(folder: Path) -> Path:
    return folder / FILE


def ensure(folder: Path) -> Path:
    """The interests note, made from the template if there is none."""
    target = path(folder)
    if not target.exists():
        folder.mkdir(parents=True, exist_ok=True)
        net.write_atomic(target, TEMPLATE.encode("utf-8"))
    return target


def parse(text: str) -> list[Interest]:
    """The interests a note declares; lines that make no sense are skipped."""
    text = _COMMENT.sub("", _FRONT.sub("", text.replace("\r\n", "\n")))
    drafts: list[_Draft] = []
    heading: _Draft | None = None  # a ## heading collects the lines below it
    bullet: _Draft | None = None  # a bullet outside one collects its indented bullets
    for line in text.split("\n"):
        if not line.strip():
            continue
        if match := _HEADING.match(line.strip()):
            bullet = None
            if len(match.group(1)) == 1:  # the note's title
                heading = None
                continue
            heading = _Draft(match.group(2))
            drafts.append(heading)
            continue
        match = _BULLET.match(line)
        if heading is not None:
            heading.details.append(match.group(2) if match else line)
        elif match and (not match.group(1) or bullet is None):
            name, _, rest = match.group(2).partition(":")
            bullet = _Draft(name, [rest])
            drafts.append(bullet)
        elif bullet is not None and (match or line[:1].isspace()):  # indented: more about the bullet above
            bullet.details.append(match.group(2) if match else line)
    found = [_interest(draft) for draft in drafts]
    return _distinct([interest for interest in found if interest.name])[:MAX_INTERESTS]


def _interest(draft: _Draft) -> Interest:
    """An interest from its line and the lines that describe it."""
    name, name_tokens = _tokens(draft.name)
    keywords: list[str] = []
    collected = {"sources": [], "subreddits": [], "people": [], "excluded": []}
    for kind, values in name_tokens.items():
        collected[kind] += values
    for detail in draft.details:
        detail = re.sub(r"^\s*(?:keywords?|words|terms|sources?)\s*:", "", detail, flags=re.IGNORECASE)
        rest, tokens = _tokens(detail)
        for kind, values in tokens.items():
            collected[kind] += values
        keywords += [" ".join(part.split()) for part in re.split(r"[,;|]", rest)]
    name = " ".join(re.sub(r"[*_`\[\]]", "", name).split()).strip(" -—–:")
    if not name:  # only a subreddit or a person: named after it
        name = next((f"r/{one}" for one in collected["subreddits"]), "") or next((f"@{one}" for one in collected["people"]), "")
    return Interest(
        name=name,
        keywords=tuple(dict.fromkeys(word for word in keywords if word and word.casefold() != name.casefold())),
        **{kind: tuple(dict.fromkeys(values)) for kind, values in collected.items()},
    )


def _tokens(line: str) -> tuple[str, dict[str, list[str]]]:
    """The line without its in:, r/, @ and -word tokens, and those tokens by kind."""
    found: dict[str, list[str]] = {"sources": [], "subreddits": [], "people": [], "excluded": []}

    def take(match: re.Match) -> str:
        source, subreddit, person, excluded = match.groups()
        if source:
            for one in source.lower().split(","):
                target = tabs.ALIASES.get(one, one)
                if target in tabs.CATEGORIES:
                    found["sources"] += [m for m in tabs.CATEGORIES[target][1] if m not in UNSUITABLE]
                elif target in sources.SEARCHABLE and target not in UNSUITABLE:
                    found["sources"].append(target)
        elif subreddit:
            found["subreddits"].append(subreddit)
        elif person:
            found["people"].append(person.lower())
        elif excluded:
            found["excluded"].append(excluded.lower())
        return " "

    return _TOKEN.sub(take, line), found


def _distinct(found: list[Interest]) -> list[Interest]:
    seen: set[str] = set()
    out = []
    for interest in found:
        if interest.name.casefold() not in seen:
            seen.add(interest.name.casefold())
            out.append(interest)
    return out


def read(folder: Path) -> list[Interest]:
    """The declared interests; none if the note is missing or unreadable."""
    try:
        return parse(path(folder).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []


def gather(folder: Path, holes: list[str]) -> list[Interest]:
    """Declared interests first, then rabbit holes not already declared."""
    declared = read(folder)
    names = {interest.name.casefold() for interest in declared}
    from_holes = [Interest(name, origin=HOLE) for name in holes if name.casefold() not in names]
    return _distinct([*declared, *from_holes])[:MAX_INTERESTS]
