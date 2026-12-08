"""Find a reference online when its entry gives no DOI or arXiv number.

Crossref matches the whole text of an entry (``query.bibliographic``); arXiv is
asked for the title as a phrase, since Crossref holds no arXiv preprints. The
answers are ranked by how closely their titles, first authors and years agree
with the entry, and the ones that hardly agree are dropped.
"""

from __future__ import annotations

import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

import httpx
from lxml import etree

from lectern.citation import Reference

CROSSREF = "https://api.crossref.org/works"
ARXIV = "https://export.arxiv.org/api/query"
ROWS = 5
TIMEOUT = httpx.Timeout(25.0, connect=15.0)
SURE = 0.9  # a match this good, well ahead of the next, needs no choosing
FLOOR = 0.55  # below this an answer is not shown at all
_ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


@dataclass(frozen=True)
class Match:
    score: float  # 0..1
    reference: Reference
    source: str  # "Crossref" or "arXiv"


def _plain(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", value))


def _family(name: str) -> str:
    name = name.strip()
    if "," in name:
        return _plain(name.split(",")[0])
    words = _plain(name).split()
    # "Carlos WG" (family first, initials after) or "Ashish Vaswani"
    if len(words) >= 2 and len(words[-1]) <= 2 and name.split()[-1].isupper():
        return words[0]
    return words[-1] if words else ""


def score(wanted: Reference, found: Reference, entry: str = "") -> float:
    """How well an answer agrees with an entry: mostly the title, then first author and year.

    The answer's title found word for word in the entry counts as much as a
    matching title, for the entries whose title could not be told apart.
    """
    a, b = _plain(wanted.title), _plain(found.title)
    if not b:
        return 0.0
    title = SequenceMatcher(None, a, b).ratio() if a else 0.0
    if a and (a in b or b in a):  # a subtitle left out on one side
        title = max(title, 0.85 * min(len(a), len(b)) / max(len(a), len(b)) + 0.15)
    if len(b.split()) >= 3 and f" {b} " in f" {_plain(entry)} ":
        title = max(title, 0.97)
    bonus = 0.0
    if wanted.authors and found.authors:
        first = _family(wanted.authors[0])
        bonus += 0.08 if first and first in {_family(name) for name in found.authors[:3]} else -0.08
    if wanted.year and found.year:
        gap = abs(int(wanted.year) - int(found.year))
        bonus += 0.05 if gap <= 1 else -0.2
    return max(0.0, min(1.0, title * 0.9 + bonus + 0.05))


def _crossref_reference(item: dict) -> Reference:
    names = tuple(
        f"{person['family']}, {person['given']}" if person.get("given") else person["family"]
        for person in item.get("author") or [] if person.get("family")
    )
    parts = (item.get("issued") or {}).get("date-parts") or [[None]]
    year = str(parts[0][0]) if parts and parts[0] and parts[0][0] else ""
    kind = {"posted-content": "preprint", "book": "book", "monograph": "book", "dataset": "dataset"}.get(item.get("type", ""), "article")
    doi = item.get("DOI", "")
    return Reference(
        kind, title=" ".join(((item.get("title") or [""])[0]).split()), authors=names[:50], year=year,
        doi=doi, url=f"https://doi.org/{doi}" if doi else "", container=(item.get("container-title") or [""])[0],
        publisher=item.get("publisher", ""),
    )


def crossref(http: httpx.Client, entry: str) -> list[Reference]:
    params = {"query.bibliographic": entry[:600], "rows": str(ROWS), "select": "DOI,title,author,issued,container-title,type,publisher"}
    response = http.get(CROSSREF, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return [_crossref_reference(item) for item in response.json().get("message", {}).get("items", []) if item.get("title")]


def arxiv(http: httpx.Client, title: str) -> list[Reference]:
    words = _plain(title).split()
    if len(words) < 2:
        return []
    params = {"search_query": f'ti:"{" ".join(words[:20])}"', "max_results": str(ROWS)}
    response = http.get(ARXIV, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    found = []
    for entry in etree.fromstring(response.content).findall("a:entry", _ATOM):
        link = entry.findtext("a:id", "", _ATOM)
        number = re.sub(r"v\d+$", "", link.rsplit("/abs/", 1)[-1])
        if not number or "/abs/" not in link:
            continue
        primary = entry.find("arxiv:primary_category", _ATOM)
        found.append(Reference(
            "preprint", title=" ".join(entry.findtext("a:title", "", _ATOM).split()),
            authors=tuple(" ".join(name.split()) for name in entry.xpath("a:author/a:name/text()", namespaces=_ATOM))[:50],
            year=entry.findtext("a:published", "", _ATOM)[:4], arxiv=number, url=f"https://arxiv.org/abs/{number}",
            publisher="arXiv", arxiv_class=primary.get("term", "") if primary is not None else "",
        ))
    return found


def find(http: httpx.Client, wanted: Reference, entry: str) -> list[Match]:
    """Candidates for an entry, best first. Raises the first failure only if every source failed."""
    searches = {"Crossref": lambda: crossref(http, entry or wanted.title), "arXiv": lambda: arxiv(http, wanted.title)}
    matches: list[Match] = []
    failures: list[Exception] = []
    with ThreadPoolExecutor(len(searches)) as pool:
        futures = {source: pool.submit(search) for source, search in searches.items()}
        for source, future in futures.items():
            try:
                matches += [Match(score(wanted, found, entry), found, source) for found in future.result()]
            except (httpx.HTTPError, etree.XMLSyntaxError, ValueError) as exc:
                failures.append(exc)
    if failures and len(failures) == len(searches):
        raise failures[0]
    seen: set[str] = set()
    ranked = []
    for match in sorted(matches, key=lambda m: m.score, reverse=True):
        key = match.reference.doi.lower() or match.reference.arxiv
        if match.score >= FLOOR and key not in seen:
            seen.add(key)
            ranked.append(match)
    return ranked


def sure(matches: list[Match]) -> Match | None:
    """The one answer good enough to take without asking."""
    if matches and matches[0].score >= SURE and (len(matches) == 1 or matches[1].score < matches[0].score - 0.1):
        return matches[0]
    return None


def merge(entry: Reference, found: Reference) -> Reference:
    """The found reference, keeping what the entry knew and the answer did not."""
    fields = {name: getattr(entry, name) for name in ("authors", "year", "container", "publisher", "url") if not getattr(found, name)}
    return replace(found, **fields)
