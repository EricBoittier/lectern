"""The search language shared by all sources.

    pride prejudice            every word
    "pride and prejudice"      a phrase
    'pride                     the exact word, not a prefix
    -zombies  !zombies         not this word
    author:austen title:emma subject:gothic lang:fr
    date:1850..1900  date:2024-05  date:1890s  date:30d
    after:2020  before:2024-06
    era:1800..1850             the author was alive then (Gutenberg only)
    sort:new  sort:old  sort:title
    kind:any                   Internet Archive: magazines, comics etc. too
    kind:audio  kind:video     Internet Archive: recordings or films, to play;
                               Music & video: its audio or video sources (in:music too)
    in:podcast  in:peertube  in:yt  in:librivox   Music & video: one of its sources
    kind:pr issue commit user  GitHub; kind:model dataset space paper  Hugging Face
    kind:shelf  kind:pdf epub zotero calibre notes   Library: the shelf, or one kind
    kind:gutenberg  kind:wiki  the Wiki tab: only Gutenberg's books, or only Wikipedia
    in:hn  in:github  in:pmc   a category tab (News, Code, Papers…): one of its sources
    owner/name  owner/name/folder  owner/name kind:pr   browse a GitHub repository
"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta

FIELDS = ("title", "author", "subject")
SORTS = ("relevance", "new", "old", "title")
_KEYS = "|".join((*FIELDS, "lang", "date", "year", "after", "before", "era", "sort", "kind"))
_TOKEN = re.compile(rf"(?P<neg>[-!](?=\S))?(?:(?P<key>{_KEYS}):)?(?:\"(?P<phrase>[^\"]*)\"|(?P<word>\S+))", re.I)
_AGO = {"d": 1, "w": 7, "m": 30, "y": 365}


class QueryError(ValueError):
    """The query cannot be understood."""


@dataclass(frozen=True)
class Term:
    words: tuple[str, ...]
    field: str = ""  # one of FIELDS, or empty for anywhere
    phrase: bool = False
    exact: bool = False
    negated: bool = False
    raw: str = ""  # as typed, for names such as physics.chem-ph

    @property
    def text(self) -> str:
        return " ".join(self.words)


@dataclass(frozen=True)
class Query:
    raw: str
    terms: tuple[Term, ...] = ()
    after: date | None = None  # inclusive
    before: date | None = None  # inclusive
    era: tuple[int, int] | None = None
    language: str = ""
    sort: str = "relevance"
    kind: str = ""

    @property
    def positive(self) -> list[Term]:
        return [term for term in self.terms if not term.negated]

    @property
    def negative(self) -> list[Term]:
        return [term for term in self.terms if term.negated]

    @property
    def words(self) -> list[str]:
        return [word for term in self.positive for word in term.words]

    @property
    def dated(self) -> bool:
        return self.after is not None or self.before is not None

    @property
    def empty(self) -> bool:
        return not (self.positive or self.negative or self.dated or self.era or self.language or self.sort != "relevance" or self.kind)

    @property
    def span(self) -> tuple[date, date]:
        return self.after or date(1, 1, 1), self.before or date(9999, 12, 31)


def _one_date(value: str, today: date) -> tuple[date, date]:
    """The first and last day a date expression stands for."""
    value = value.strip().lower()
    if value == "today":
        return today, today
    if value == "yesterday":
        return today - timedelta(1), today - timedelta(1)
    match = re.fullmatch(r"(\d{1,4})([dwmy])", value)
    if match:
        return today - timedelta(int(match.group(1)) * _AGO[match.group(2)]), today
    match = re.fullmatch(r"(\d{3,4})s", value)
    if match and match.group(1).endswith("0"):
        year = int(match.group(1))
        return date(year, 1, 1), date(year + 9, 12, 31)
    match = re.fullmatch(r"(\d{3,4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", value)
    try:
        if not match:
            raise ValueError
        year, month, day = (int(part) if part else None for part in match.groups())
        assert year is not None
        if month is None:
            return date(year, 1, 1), date(year, 12, 31)
        if day is None:
            return date(year, month, 1), date(year, month, monthrange(year, month)[1])
        return date(year, month, day), date(year, month, day)
    except (ValueError, OverflowError):
        raise QueryError(f"“{value}” is not a date (try 1850, 1850..1900, 2024-05, 1890s or 30d)") from None


def parse_dates(value: str, today: date | None = None) -> tuple[date | None, date | None]:
    """A date or a range ``a..b`` with either end open."""
    today = today or date.today()
    try:
        if ".." in value:
            first, _, last = value.partition("..")
            start = _one_date(first, today)[0] if first else None
            end = _one_date(last, today)[1] if last else None
            if start and end and start > end:
                raise QueryError(f"“{value}” ends before it starts")
            return start, end
        return _one_date(value, today)
    except OverflowError:
        raise QueryError(f"“{value}” is out of range") from None


def _era(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(-?\d{1,4})(?:\.\.(-?\d{1,4}))?", value)
    if not match:
        raise QueryError(f"“{value}” is not a span of years (try era:1800..1850)")
    first = int(match.group(1))
    last = int(match.group(2)) if match.group(2) else first
    return min(first, last), max(first, last)


def parse(raw: str | Query, today: date | None = None) -> Query:
    """Parse a search. Raises ``QueryError`` for impossible filters."""
    if isinstance(raw, Query):
        return raw
    today = today or date.today()
    terms: list[Term] = []
    after = before = None
    era = None
    language, sort, kind = "", "relevance", ""
    for match in _TOKEN.finditer(raw):
        if re.fullmatch(rf"(?:{_KEYS}):", match.group(0), re.I):
            continue  # a filter still being typed
        key = (match.group("key") or "").lower()
        value = match.group("phrase") if match.group("phrase") is not None else match.group("word")
        if key in ("", *FIELDS):
            exact = match.group("phrase") is None and value.startswith("'")
            words = tuple(re.findall(r"\w+", value))
            if words:
                terms.append(Term(words, key, match.group("phrase") is not None, exact, bool(match.group("neg")), value))
        elif not value.strip():
            continue
        elif key in ("date", "year"):
            after, before = parse_dates(value, today)
        elif key == "after":
            after = _one_date(value, today)[0]
        elif key == "before":
            try:
                before = _one_date(value, today)[0] - timedelta(1)
            except OverflowError:
                raise QueryError(f"“{value}” is out of range") from None
        elif key == "era":
            era = _era(value)
        elif key == "kind":
            kind = value.lower()
        elif key == "lang":
            language = re.sub(r"[^a-z-]", "", value.lower())
        elif key == "sort":
            if value.lower() not in SORTS:
                raise QueryError(f"sort: takes {', '.join(SORTS)}")
            sort = value.lower()
    if after and before and after > before:
        raise QueryError("the dates exclude everything")
    return Query(raw, tuple(terms), after, before, era, language, sort, kind)


def unsupported(query: Query, *supported: str) -> list[str]:
    """The filters used that a source does not have, for a warning."""
    used = {
        "dates": query.dated, "era": query.era is not None, "lang": bool(query.language),
        "sort": query.sort != "relevance", "fields": any(term.field for term in query.terms),
        "exclusion": bool(query.negative),
    }
    return [name for name, present in used.items() if present and name not in supported]


def alive(authors: str | None, first: int, last: int) -> bool:
    """Whether the first author with known dates lived between two years."""
    match = re.search(r"(\d{1,4})\??( BCE?)?-(?:(\d{1,4})\??( BCE?)?)?", authors or "")
    if not match:
        return False
    born = int(match.group(1)) * (-1 if match.group(2) or match.group(4) else 1)
    if match.group(3):
        died = int(match.group(3)) * (-1 if match.group(4) else 1)
    else:
        died = born + 90
    return born <= last and died >= first


# -- fuzzy matching, with fzf's syntax --------------------------------------


@dataclass(frozen=True)
class _Atom:
    text: str
    kind: str  # fuzzy, exact, prefix, suffix
    negated: bool
    sensitive: bool = field(default=False)


def _atoms(pattern: str) -> list[_Atom]:
    atoms = []
    for word in pattern.split():
        negated = word.startswith("!") and len(word) > 1
        word = word[1:] if negated else word
        kind = "exact" if negated else "fuzzy"
        if word.startswith("'") and len(word) > 1:
            kind, word = "exact", word[1:]
        elif word.startswith("^") and len(word) > 1:
            kind, word = "prefix", word[1:]
        elif word.endswith("$") and len(word) > 1:
            kind, word = "suffix", word[:-1]
        atoms.append(_Atom(word, kind, negated, smartcase(word)))
    return atoms


def smartcase(value: str) -> bool:
    """Whether a search is case-sensitive: only if it has capitals."""
    return value != value.lower()


def _fuzzy(text: str, needle: str) -> int | None:
    """Score of a subsequence match, or None. Higher is better."""
    at = text.find(needle)
    if at >= 0:
        boundary = at == 0 or not text[at - 1].isalnum()
        return 1000 + 200 * boundary - min(at, 100)
    score, position, previous = 0, 0, -2
    for char in needle:
        found = text.find(char, position)
        if found < 0:
            return None
        if found == previous + 1:
            score += 15
        elif found == 0 or not text[found - 1].isalnum():
            score += 10
        score -= min(found - position, 10)
        previous, position = found, found + 1
    return score


def fuzzy_score(text: str, pattern: str) -> int | None:
    """How well ``text`` matches an fzf pattern: 'exact ^prefix suffix$ !not."""
    total = 0
    lower = text.lower()
    for atom in _atoms(pattern):
        hay = text if atom.sensitive else lower
        if atom.kind == "fuzzy":
            score = _fuzzy(hay, atom.text)
        else:
            hit = {"exact": atom.text in hay, "prefix": hay.startswith(atom.text), "suffix": hay.endswith(atom.text)}
            score = 1000 if hit[atom.kind] else None
        if atom.negated:
            if score is not None:
                return None
        elif score is None:
            return None
        else:
            total += score
    return total
