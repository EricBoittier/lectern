"""References for the texts: BibTeX, and what Zotero needs.

``Reference`` is the one description of a text that both the BibTeX export and
the Zotero integration use.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from lectern.catalog import Book


@dataclass(frozen=True)
class Reference:
    """A text as a bibliography sees it."""

    kind: str  # "book", "article", "preprint", "webpage", "software", "dataset", "encyclopedia", "forum"
    title: str
    authors: tuple[str, ...] = ()  # "Family, Given" where the order is known, else as given
    year: str = ""  # four digits, or ""
    date: str = ""  # ISO 8601 as far as known
    url: str = ""
    doi: str = ""
    arxiv: str = ""  # e.g. "1706.03762"
    publisher: str = ""  # or the site: "Project Gutenberg", "Wikipedia", "GitHub"
    language: str = ""
    keywords: tuple[str, ...] = ()
    note: str = ""
    accessed: str = field(default="", compare=False)  # ISO date the text was opened
    lectern_id: int = 0
    container: str = ""  # the journal of an article, the repository of an issue or commit
    arxiv_class: str = ""  # the primary arXiv category, e.g. "cs.CL"


# -- from a book -------------------------------------------------------------

_DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>?#]+")
_ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?")
_ARXIV_CLASS = re.compile(r"\(([a-z-]+(?:\.[A-Za-z-]+)?)\)\s*$")
_WIKIS = {"wikipedia": "Wikipedia", "wikisource": "Wikisource", "wikibooks": "Wikibooks"}
_NOBODY = {"various", "anonymous", "unknown", "anon", "anon."}
_LIFE_DATES = re.compile(r"(?:[\d?\s.\-–]|BCE|CE|B\.C\.|A\.D\.|active|approximately|fl|ca|century|cent|st|nd|rd|th)+")


def _find_doi(value: str) -> str:
    match = _DOI.search(unquote(value))
    return match.group(0).rstrip(".,;)") if match else ""


def _date(issued: str) -> str:
    match = re.match(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", issued.strip())
    return match.group(0) if match else ""


def _year(issued: str) -> str:
    match = re.search(r"(?<!\d)\d{4}(?!\d)", issued)
    return match.group(0) if match else ""


def _split(value: str, separator: str = ";") -> list[str]:
    return [part.strip() for part in value.split(separator) if part.strip()]


def _catalogue_name(name: str) -> str:
    """'Austen, Jane, 1775-1817 [Editor]' as 'Austen, Jane'."""
    name = re.sub(r"\s*\[[^\]]*\]", "", name).strip()
    parts = [part.strip() for part in name.split(",")]
    while len(parts) > 1 and re.search(r"\d", parts[-1]) and _LIFE_DATES.fullmatch(parts[-1]):
        parts.pop()
    parts = [re.sub(r"\s*\([^)]*\)", "", part).strip() for part in parts]
    return ", ".join(part for part in parts if part)


def _catalogue_names(authors: str) -> tuple[str, ...]:
    """The authors of a library catalogue, without illustrators and the like when there are authors."""
    entries = _split(authors)
    plain = [entry for entry in entries if "[" not in entry] or entries
    names = [_catalogue_name(entry) for entry in plain]
    return tuple(name for name in names if name and name.lower() not in _NOBODY)


def _epmc_names(authors: str) -> tuple[str, ...]:
    """'Smith J, Doe AB, et al.' as ('Smith, J.', 'Doe, A. B.')."""
    names = []
    for entry in _split(authors.strip().rstrip("."), ","):
        if entry.lower().rstrip(".") == "et al":
            continue
        family, _, initials = entry.rpartition(" ")
        if family and re.fullmatch(r"[A-Z]{1,4}", initials):
            names.append(f"{family}, {' '.join(letter + '.' for letter in initials)}")
        else:
            names.append(entry)
    return tuple(names)


def _title(book: Book) -> str:
    lines = [" ".join(line.split()) for line in book.title.splitlines() if line.strip()]
    title = ": ".join(lines) if lines else book.key
    return re.sub(r"^[▸▾►]\s*", "", title).rstrip("/") or title


def from_book(book: Book, accessed: str = "") -> Reference:
    """The reference for a text of any source."""
    common = {
        "title": _title(book), "year": _year(book.issued), "date": _date(book.issued), "url": book.url,
        "language": book.language, "accessed": accessed, "lectern_id": book.id,
    }
    source, key = book.source, book.key
    if source == "gutenberg":
        return Reference(
            "book", authors=_catalogue_names(book.authors), publisher="Project Gutenberg",
            keywords=tuple(_split(book.subjects)), note=f"Project Gutenberg EBook {book.id}", **common,
        )
    if source == "archive":
        return Reference(
            "book", authors=_catalogue_names(book.authors), publisher="Internet Archive",
            keywords=tuple(_split(book.subjects)), **common,
        )
    if source == "arxiv":
        keywords = tuple(k for k in _split(book.subjects) if k != "Hugging Face paper")
        primary = next((m.group(1) for k in keywords if (m := _ARXIV_CLASS.search(k))), "")
        bare = re.sub(r"v\d+$", "", key)
        return Reference(
            "preprint", authors=tuple(_split(book.authors)), doi=f"10.48550/arXiv.{bare}", arxiv=key,
            publisher="arXiv", keywords=keywords, arxiv_class=primary, **common,
        )
    if source == "epmc":
        return Reference(
            "article", authors=_epmc_names(book.authors), container=book.subjects, note=f"PMCID: {key}", **common,
        )
    if source == "openalex":
        return Reference("article", authors=tuple(_split(book.authors)), doi=_find_doi(key), container=book.subjects, **common)
    if source == "hn":
        return Reference("forum", authors=(book.authors,) if book.authors else (), publisher="Hacker News", **common)
    if source in _WIKIS:
        kind = "encyclopedia" if source == "wikipedia" else "webpage"
        return Reference(kind, publisher=_WIKIS[source], language=book.language or key.partition(":")[0],
                         **{name: value for name, value in common.items() if name != "language"})
    if source == "github":
        return _github(book, common)
    if source == "hf":
        kind, _, identifier = key.partition(":")
        owner = identifier.partition("/")[0] if "/" in identifier else ""
        return Reference(
            "dataset" if kind == "dataset" else "software", authors=(owner,) if owner else (), publisher="Hugging Face",
            note={"model": "Model", "space": "Space"}.get(kind, ""), **common,
        )
    # The web, feeds and anything else: the authors field holds the site or the feed.
    url = book.url if source == "web" else (key if key.startswith(("http://", "https://")) else book.url)
    common["url"] = url
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    arxiv = re.match(rf"/(?:abs|pdf|html)/({_ARXIV_ID.pattern})", urlsplit(url).path) if host.endswith("arxiv.org") else None
    if arxiv:
        bare = re.sub(r"v\d+$", "", arxiv.group(1))
        return Reference("preprint", doi=f"10.48550/arXiv.{bare}", arxiv=arxiv.group(1), publisher="arXiv", **common)
    doi = _find_doi(url)
    return Reference("article" if doi else "webpage", doi=doi, publisher=book.authors or host, **common)


def _github(book: Book, common: dict) -> Reference:
    kind, _, rest = book.key.partition(":")
    repo = re.match(r"[\w.-]+/[\w.-]+", rest)
    repo_name = repo.group(0) if repo else book.bookshelves
    owner = repo_name.partition("/")[0]
    if kind == "user":
        return Reference("webpage", authors=(rest,), publisher="GitHub", **common)
    if kind in ("pr", "issue"):
        authors = (book.authors,) if book.authors else ()
        return Reference("forum", authors=authors, publisher="GitHub", container=repo_name, **common)
    if kind in ("commit", "compare", "release"):
        authors = (book.authors,) if kind == "commit" and book.authors else ((owner,) if owner else ())
        note = f"Release {rest.rpartition(':')[2]}" if kind == "release" else ""
        return Reference("software", authors=authors, publisher="GitHub", container=repo_name, note=note, **common)
    # A repository (whose authors field holds its description), a file or a folder in one.
    note = book.authors if kind == "repo" else ""
    return Reference(
        "software", authors=(owner,) if owner else (), publisher="GitHub",
        container=repo_name if kind != "repo" else "", note=note, **common,
    )


# -- BibTeX ------------------------------------------------------------------

_STOP_WORDS = {
    "a", "an", "the", "on", "of", "in", "and", "or", "for", "to", "at", "by", "with", "from", "as", "is", "are",
    "be", "into", "via", "its", "der", "die", "das", "le", "la", "les", "el", "los", "un", "une", "de", "du", "des",
}
_SPECIALS = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
    "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
}
_SPECIAL = re.compile("|".join(map(re.escape, _SPECIALS)))
_LIGATURES = {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
_KINDS = {
    "book": "book", "article": "article", "preprint": "misc", "software": "software", "dataset": "dataset",
    "webpage": "misc", "encyclopedia": "misc", "forum": "misc",
}


def _ascii(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.lower())
    folded = "".join(_LIGATURES.get(char, char) for char in decomposed if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]", "", folded)


def _family(name: str) -> str:
    if "," in name:
        return name.split(",", 1)[0]
    words = name.split()
    return words[-1] if words else ""


def bibtex_key(reference: Reference, taken: set[str] | None = None) -> str:
    """A citation key such as ``vaswani2017attention``, unique within ``taken``.

    The key is added to ``taken``. Without authors the publisher stands in, then "anon".
    """
    who = next((_ascii(_family(name)) for name in reference.authors if _ascii(_family(name))), "")
    who = who or _ascii(reference.publisher.split()[0] if reference.publisher.split() else "") or "anon"
    words = [_ascii(word) for word in re.split(r"[\s\-–—/:.,;]+", reference.title)]
    word = next((w for w in words if w and w not in _STOP_WORDS), "")
    base = f"{who}{reference.year}{word}"
    if taken is None:
        return base
    key, suffixes = base, _suffixes()
    while key in taken:
        key = base + next(suffixes)
    taken.add(key)
    return key


def _suffixes():
    letters = "abcdefghijklmnopqrstuvwxyz"
    yield from letters
    for first in letters:
        for second in letters:
            yield first + second


def _escape(value: str) -> str:
    return _SPECIAL.sub(lambda match: _SPECIALS[match.group(0)], " ".join(value.split()))


def _url(value: str) -> str:
    """A URL or DOI as is, but with braces percent-encoded to keep the entry balanced."""
    return value.replace("{", "%7B").replace("}", "%7D").replace(" ", "%20")


def _author(name: str) -> str:
    name = " ".join(name.split())
    single = "," not in name and len(name.split()) == 1
    if single or re.search(r"\band\b", name, re.IGNORECASE):
        return "{" + _escape(name) + "}"
    return _escape(name)


def bibtex(reference: Reference, key: str | None = None) -> str:
    """One BibTeX entry."""
    entry_type = _KINDS.get(reference.kind, "misc")
    fields: list[tuple[str, str]] = []
    if reference.authors:
        fields.append(("author", " and ".join(_author(name) for name in reference.authors)))
    fields.append(("title", "{" + _escape(reference.title) + "}"))
    if reference.kind == "article":
        if reference.container:
            fields.append(("journal", _escape(reference.container)))
    elif reference.kind == "book":
        if reference.publisher:
            fields.append(("publisher", _escape(reference.publisher)))
    elif entry_type == "misc":
        site = reference.publisher
        if reference.container and reference.kind == "forum":
            site = f"{reference.container}, {site}" if site else reference.container
        if site and reference.kind != "preprint":
            fields.append(("howpublished", _escape(site)))
    else:  # software, dataset
        if reference.publisher:
            fields.append(("publisher", _escape(reference.publisher)))
    if reference.year:
        fields.append(("year", reference.year))
    if reference.doi:
        fields.append(("doi", _url(reference.doi)))
    if reference.arxiv:
        fields += [("eprint", _url(reference.arxiv)), ("archiveprefix", "arXiv")]
        if reference.arxiv_class:
            fields.append(("primaryclass", reference.arxiv_class))
    if reference.url:
        fields.append(("url", _url(reference.url)))
    if reference.accessed:
        fields.append(("urldate", _escape(reference.accessed)))
    notes = [reference.note] if reference.note else []
    if reference.container and reference.kind in ("software",):
        notes.insert(0, reference.container)
    if notes:
        fields.append(("note", _escape(". ".join(notes))))
    if reference.keywords:
        fields.append(("keywords", _escape(", ".join(reference.keywords))))
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields)
    return f"@{entry_type}{{{key or bibtex_key(reference)},\n{body}\n}}\n"


def bibliography(references: list[Reference]) -> str:
    """Many entries, with unique keys."""
    taken: set[str] = set()
    return "\n".join(bibtex(reference, bibtex_key(reference, taken)) for reference in references)
