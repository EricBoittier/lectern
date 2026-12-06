"""A few random texts from a source, like Wikipedia's Special:Random.

Each source is asked in its own way: MediaWiki has a random generator and the
Internet Archive a random sort; for the others a random day (or offset) is
searched and a few of the results are kept. The books open like search results.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Callable

import httpx

from lectern import docs, documents, feeds, github, holdings, huggingface, images, mediasources, net, news, newsdesk, papers, remote, sources
from lectern.catalog import _COLUMNS, Book, Catalog, _row_to_book
from lectern.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

ATTEMPTS = 3  # random days to try before giving up on a source
WIKI_BATCH = 50  # random pages asked for at once
# arXiv categories to draw from: broad enough to cover every archive.
ARXIV_CATEGORIES = (
    "cs.LG", "cs.AI", "cs.CL", "cs.CV", "cs.CR", "cs.DS", "cs.HC", "cs.RO", "cs.SE", "stat.ML", "stat.ME",
    "math.NT", "math.AG", "math.PR", "math.CO", "math.AP", "math.HO", "physics.optics", "physics.hist-ph",
    "physics.soc-ph", "quant-ph", "gr-qc", "hep-th", "cond-mat.str-el", "astro-ph.GA", "astro-ph.EP",
    "q-bio.NC", "q-bio.PE", "q-fin.GN", "econ.GN", "eess.SP", "nlin.CD",
)
ARCHIVE_MIN_DOWNLOADS = 100  # leaves out most never-read scans
ARCHIVE_DEEPEST = 10_000  # advancedsearch refuses to page past this many results
HF_MAX_SKIP = {"model": 5000, "dataset": 3000}


class NothingFound(Exception):
    """A source gave no random texts; the message is for the user."""


def random_gutenberg(catalog: Catalog, count: int = 10, language: str | None = None) -> list[Book]:
    """Random books of the local catalogue, in one language if given."""
    where, values = ("WHERE language = ?", (language,)) if language else ("", ())
    rows = catalog.conn.execute(
        f"SELECT {_COLUMNS} FROM books {where} ORDER BY random() LIMIT ?", (*values, max(count, 0))
    ).fetchall()
    return [_row_to_book(row) for row in rows]


def random_books(
    source: str,
    count: int = 10,
    language: str = "en",
    tick: Tick = no_tick,
    subscriptions: list[feeds.Feed] | None = None,
    warn: Callable[[str], None] = lambda message: None,
    catalog: Catalog | None = None,
) -> list[Book]:
    """About ``count`` random texts of ``source``. Blocking.

    Raises ``NothingFound`` when there are none, ``ValueError`` for an unknown
    source and network errors as ``search`` does. ``warn`` hears of partial
    failures; ``tick`` may raise to abandon the request.
    """
    count = max(1, min(count, SEARCH_LIMIT))
    name = sources.NAMES.get(source, source)
    if source == sources.GUTENBERG:
        if catalog is None:
            raise ValueError("the Gutenberg catalogue is needed for random books")
        books = random_gutenberg(catalog, count, language or None)
    elif source == sources.FEEDS:
        if not subscriptions:
            raise NothingFound("you have no feeds yet: subscribe to one first")
        books = _sample(feeds.latest(subscriptions, "", tick, warn), count)
    elif source == sources.MAIL:
        books = _sample(sources.search(source, "", language, tick, subscriptions, warn), count)
    elif source == "docs":
        with net.client() as http:
            picked = {}
            for _ in range(count * 2):
                book = docs.random_page(http, tick)
                picked.setdefault(book.id, book)
                if len(picked) >= count:
                    break
        books = list(picked.values())
    elif source == "github":
        books = _by_day(_github, date(2012, 1, 1), 60, count, tick, warn, name)
    elif source == sources.LIBRARY:
        books = holdings.random_books(count, tick, warn)
    elif source == sources.BROWSER:  # pages kept or visited long ago, found again
        books = _sample(sources.search(source, "kind:bookmark", language, tick, subscriptions, warn), count)
    elif newsdesk.handles(source):  # a few of what is on its front page now
        books = _sample(sources.search(source, "", language, tick, subscriptions, warn), count)
    elif images.handles(source):
        books = images.random(source, count, tick, warn)
    elif mediasources.handles(source):  # a random word's
        with net.client() as http:
            books = mediasources.random(http, source, count, tick, warn)
    elif source == sources.WEBSEARCH:
        raise NothingFound("a search engine has no random pages; try the Browser tab or Wikipedia")
    elif source in sources.SEARCHABLE:
        with net.client() as http:
            if source in sources.WIKIS:
                books = _wiki(http, source, language, count, tick, warn)
            elif source == sources.ARCHIVE:
                books = _archive(http, count, tick)
            elif source == "hf":
                books = _hugging_face(http, count, tick, warn)
            else:
                search, first, margin = {
                    "arxiv": (lambda day, tick: _arxiv(http, day, tick), date(2008, 1, 1), 30),
                    "epmc": (lambda day, tick: papers.search_epmc(http, f"date:{day.isoformat()}", tick), date(2010, 1, 1), 30),
                    "hn": (lambda day, tick: news.search(http, f"date:{day.isoformat()}", tick), date(2010, 1, 1), 1),
                }[source]
                books = _by_day(search, first, margin, count, tick, warn, name)
    else:
        raise ValueError(f"unknown source {source!r}")
    if not books:
        raise NothingFound(f"{name} gave no random texts; try again")
    return books


def _sample(books: list[Book], count: int) -> list[Book]:
    unique = list({book.id: book for book in books}.values())
    return random.sample(unique, min(count, len(unique)))


def _random_day(first: date, last: date) -> date:
    return first + timedelta(days=random.randint(0, max((last - first).days, 0)))


def _by_day(
    search: Callable[[date, Tick], list[Book]], first: date, margin: int, count: int, tick: Tick,
    warn: Callable[[str], None], name: str,
) -> list[Book]:
    """Results of random days until there are ``count``; ``margin`` days before today are left out."""
    last = date.today() - timedelta(days=margin)
    found: list[Book] = []
    failure: Exception | None = None
    for _ in range(ATTEMPTS):
        tick()
        try:
            found += search(_random_day(first, last), tick)
        except (httpx.HTTPError, github.GitHubError, RuntimeError) as exc:
            failure = exc
            continue
        if len({book.id for book in found}) >= count:
            break
    if failure is not None:
        if not found:
            raise failure
        warn(f"{name}: some requests failed ({net.describe(failure)})")
    return _sample(found, count)


# -- the sources -------------------------------------------------------------


def _wiki(http: httpx.Client, source: str, language: str, count: int, tick: Tick, warn: Callable[[str], None]) -> list[Book]:
    """Random articles; for split works, whole works rather than their chapters if possible."""
    whole: list[Book] = []
    parts: list[Book] = []
    rounds = ATTEMPTS if source in sources.SPLIT_WORKS else 1
    for number in range(rounds):
        try:
            pages = _random_pages(http, source, language, WIKI_BATCH if rounds > 1 else count, tick)
        except httpx.HTTPError as exc:
            if number == 0:
                raise
            warn(f"{sources.NAMES[source]}: {net.describe(exc)}")
            break
        for page in pages:
            book = make_book(
                source, f"{language}:{page['title']}", page["title"], subjects=page.get("description", ""),
                language=language, issued=page.get("touched", "")[:10],
            )
            (parts if rounds > 1 and "/" in page["title"] else whole).append(book)
        if len(whole) >= count:
            break
    books = list({book.id: book for book in whole}.values())[:count]
    return books + _sample(parts, count - len(books))


def _random_pages(http: httpx.Client, source: str, language: str, limit: int, tick: Tick) -> list[dict]:
    data = remote.get_json(
        http,
        sources.wiki_api(source, language),
        {
            "action": "query", "format": "json", "formatversion": "2", "generator": "random",
            "grnnamespace": "0", "grnlimit": str(limit), "prop": "description|info",
        },
        tick, MAX_SEARCH_WAIT,
    )
    if "error" in data:
        raise RuntimeError(data["error"].get("info", "the wiki gave no random pages"))
    return data.get("query", {}).get("pages", [])


def _archive(http: httpx.Client, count: int, tick: Tick) -> list[Book]:
    """Downloadable texts in random order, from a random page of them (answers are cached)."""
    rows = max(3 * count, 30)
    query = f"{sources.archive_query('')} AND downloads:[{ARCHIVE_MIN_DOWNLOADS} TO 999999999999]"
    data = remote.get_json(
        http,
        "https://archive.org/advancedsearch.php",
        [("q", query)]
        + [("fl[]", f) for f in ("identifier", "title", "creator", "language", "date", "subject", "description")]
        + [("sort[]", "random"), ("rows", str(rows)), ("page", str(random.randint(1, ARCHIVE_DEEPEST // rows))), ("output", "json")],
        tick, MAX_SEARCH_WAIT,
    )
    if "error" in data:
        raise RuntimeError(f"archive.org: {data['error']}")
    joined = sources._joined
    books = [
        make_book(
            sources.ARCHIVE, doc["identifier"], joined(doc.get("title")) or doc["identifier"],
            authors=joined(doc.get("creator")), language=joined(doc.get("language")),
            subjects=joined(doc.get("subject")), issued=joined(doc.get("date"))[:10],
            summary=documents.fragment_text(joined(doc.get("description")))[:4000],
        )
        for doc in data.get("response", {}).get("docs", [])
    ]
    return _sample(books, count)


def _arxiv(http: httpx.Client, day: date, tick: Tick) -> list[Book]:
    """Papers of a random category submitted in the month of ``day``."""
    return papers.search_arxiv(http, f"subject:{random.choice(ARXIV_CATEGORIES)} date:{day:%Y-%m}", tick)


def _github(day: date, tick: Tick) -> list[Book]:
    """Repositories created on ``day`` that some people starred."""
    items = github._json("search/repositories", tick=tick, q=f"created:{day.isoformat()} stars:>50", per_page=str(SEARCH_LIMIT))
    return [github._repo_book(item) for item in items.get("items", [])]


def _hugging_face(http: httpx.Client, count: int, tick: Tick, warn: Callable[[str], None]) -> list[Book]:
    """Models and datasets from a random place in the list by likes, and a random day's papers."""

    def hub(kind: str) -> list[Book]:
        params = {"limit": str(count), "sort": "likes", "skip": str(random.randint(0, HF_MAX_SKIP[kind]))}
        return [huggingface.hub_book(kind, item) for item in huggingface._get(http, huggingface.KINDS[kind], params, tick)]

    def daily() -> list[Book]:
        day = _random_day(date(2023, 6, 1), date.today() - timedelta(days=1))
        items = huggingface._get(http, "daily_papers", {"date": day.isoformat(), "limit": str(count)}, tick)
        return [huggingface._paper_book(item["paper"]) for item in items if item.get("paper")]

    found: list[Book] = []
    failures: list[str] = []
    for what, load in (("models", lambda: hub("model")), ("datasets", lambda: hub("dataset")), ("papers", daily)):
        tick()
        try:
            found += load()
        except httpx.HTTPError as exc:
            failures.append(f"{what}: {net.describe(exc)}")
    if failures and not found:
        raise net.ServiceUnavailable("Hugging Face — " + "; ".join(failures))
    if failures:
        warn("Hugging Face — " + "; ".join(failures))
    return _sample(found, count)
