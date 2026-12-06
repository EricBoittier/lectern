"""What a source shows before anything is searched for.

The start page mixes suggestions drawn from the reader's rabbit holes with
what is popular or featured on the source today.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from datetime import UTC, datetime, timedelta

import httpx
from lxml import etree

from lectern import docs, feeds, images, mediasources, net, newsdesk, papers, paths, remote, sources
from lectern import query as queries
from lectern.catalog import Book
from lectern.remote import MAX_SEARCH_WAIT, Tick, make_book, no_tick

MAX_TOPICS = 6
SLOW = ("arxiv", "epmc")  # each search takes seconds: fewer topics
SLOW_TOPICS = 3
DEADLINE = 10.0  # seconds a start page may take before showing what it has
CACHE_AGE = 12 * 3600  # a kept start page is shown at once for this long, and renewed meanwhile
PER_TOPIC = 4
MAX_POPULAR = 40
WORKERS = 3  # requests in flight at once, to stay polite
WIKI_WORKERS = 1  # Wikimedia answers 429 to anonymous clients in a hurry

GUTENBERG_OPDS = "https://www.gutenberg.org/ebooks/search.opds/"
_ATOM = "{http://www.w3.org/2005/Atom}"
_GUTENBERG_ID = re.compile(r"/ebooks/(\d+)\.opds$")
# Categories of hand-picked works, by wiki and language.
FEATURED_CATEGORIES = {
    ("wikisource", "en"): "Category:Featured texts",
    ("wikibooks", "en"): "Category:Featured books",
}
# The arXiv tab's start page: the newest papers of these categories (Settings › arXiv).
ARXIV_KEY = "arxiv_categories"  # in the catalogue's meta table, separated by spaces
DEFAULT_ARXIV = "cs.LG cs.AI"
ARXIV_CATEGORIES: tuple[str, ...] = tuple(DEFAULT_ARXIV.split())
_CATEGORY = re.compile(r"[a-z-]+(\.[A-Za-z-]+)?")


def parse_categories(value: str) -> tuple[str, ...]:
    """Categories typed with spaces or commas between them; empty gives the default."""
    found = tuple(dict.fromkeys(part for part in re.split(r"[\s,;]+", value) if part))
    return found or tuple(DEFAULT_ARXIV.split())


def bad_categories(categories: tuple[str, ...]) -> list[str]:
    """Those that cannot be arXiv categories, such as "cs LG"."""
    return [category for category in categories if not _CATEGORY.fullmatch(category)]


def set_arxiv_categories(value: str) -> None:
    """The categories the arXiv start page lists, from the stored setting."""
    global ARXIV_CATEGORIES
    ARXIV_CATEGORIES = parse_categories(value)
# The label beside what a source lists without a query.
DEFAULT_REASONS = {"hn": "front page", "github": "your feed", "hf": "daily papers", sources.FEEDS: "latest", sources.MAIL: "newest", sources.LIBRARY: "recent", sources.BROWSER: "tabs & recent", **newsdesk.REASONS}


# The label beside what an image source shows before a search.
IMAGE_REASONS = {
    "commons": "featured picture", "nasa": "recent", "met": "highlight", "cleveland": "highlight", "chan": "new threads",
    "deviantart": "popular", "danbooru": "popular", "safebooru": "latest",
}


@dataclass(frozen=True)
class Start:
    books: list[Book] = field(default_factory=list)  # suggestions first, then popular ones
    reasons: dict[int, str] = field(default_factory=dict)  # book id -> why it is listed
    complete: bool = True  # False if parts were left out for being late


Labelled = list[tuple[Book, str]]


def first_page(
    source: str,
    topics: list[str],
    language: str = "en",
    tick: Tick = no_tick,
    subscriptions: list[feeds.Feed] | None = None,
    warn: Callable[[str], None] = lambda message: None,
    deadline: float | None = None,
) -> Start:
    """Suggestions for ``topics`` on ``source``, then its popular texts.

    Blocking. ``tick`` is called while waiting and may raise to abandon the
    page. A failing part is reported to ``warn`` and left out; with a
    ``deadline`` (seconds), parts not back by then are left out quietly.
    """
    # no rabbit holes in the mailbox or the browsers; nor six searches at once to a search engine or a social site
    # nor of image sources, whose searches cost several requests each, nor of music and video
    quiet = (sources.MAIL, sources.WEBSEARCH, sources.BROWSER, *newsdesk.SOURCES, *images.NAMES, *mediasources.SOURCES)
    wanted = _topics(topics) if source not in quiet else []
    if source in SLOW:
        wanted = wanted[:SLOW_TOPICS]
    messages: list[str] = []  # collected from the workers, told in this thread
    pool = ThreadPoolExecutor(WIKI_WORKERS if source in sources.WIKIS else WORKERS)
    late: set[Future] = set()
    try:
        popular = pool.submit(_popular, source, language, tick, subscriptions, messages.append)
        found = [pool.submit(_topic_search, source, topic, language, tick, subscriptions, messages.append) for topic in wanted]
        pending: set[Future] = {popular, *found}
        until = time.monotonic() + deadline if deadline else None
        while pending:
            tick()
            if until is not None and time.monotonic() > until:
                late = pending
                break
            pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)[1]
        tick()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    results, failures = [], []
    for topic, future in zip(wanted, found):
        if future in late:
            continue
        try:
            results.append([(book, f"rabbit hole: {topic}") for book in future.result()])
        except Exception as exc:  # noqa: BLE001 - one topic must not sink the page
            failures.append((topic, exc))
    if failures:
        topic, exc = failures[0]
        more = f" and {len(failures) - 1} more" if len(failures) > 1 else ""
        messages.append(f"could not look up “{topic}”{more}: {net.describe(exc)}")
    featured = []
    if popular not in late:
        try:
            featured = popular.result()[:MAX_POPULAR]
        except Exception as exc:  # noqa: BLE001 - nor the popular part
            messages.append(f"could not list what is popular on {sources.NAMES.get(source, source)}: {net.describe(exc)}")
    for message in dict.fromkeys(messages):
        warn(message)
    page = _combine(_interleave(results, PER_TOPIC) + featured)
    return replace(page, complete=not late)


# -- kept on disk, so that a tab opens at once --------------------------------


def _cache_file(source: str, topics: list[str], language: str) -> Path:
    digest = hashlib.sha1(json.dumps([source, language, topics]).encode()).hexdigest()[:12]
    return paths.data_dir() / "starts" / f"{source}-{digest}.json"


def _save(path: Path, page: Start) -> None:
    data = {"books": [asdict(book) for book in page.books], "reasons": {str(k): v for k, v in page.reasons.items()}}
    path.parent.mkdir(parents=True, exist_ok=True)
    net.write_atomic(path, json.dumps(data).encode("utf-8"))


def _load(path: Path) -> Start | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Start([Book(**book) for book in data["books"]], {int(k): v for k, v in data["reasons"].items()})
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cached_page(
    source: str,
    topics: list[str],
    language: str = "en",
    tick: Tick = no_tick,
    subscriptions: list[feeds.Feed] | None = None,
    warn: Callable[[str], None] = lambda message: None,
    fresh: bool = False,
) -> Start:
    """The start page for a tab, quickly: the one kept from last time, if any, else one made
    within DEADLINE seconds. Either way a complete page is made in the background for next time.
    ``fresh`` (the r key) passes over the kept one."""
    path = _cache_file(source, topics, language)
    kept = _load(path) if not fresh and time.time() - _mtime(path) < CACHE_AGE else None

    def refresh() -> None:
        try:
            page = first_page(source, topics, language, no_tick, subscriptions)
        except Exception:  # noqa: BLE001 - only for next time
            return
        if page.books:
            _save(path, page)

    if kept is not None and kept.books:
        threading.Thread(target=refresh, daemon=True).start()
        return kept
    page = first_page(source, topics, language, tick, subscriptions, warn, deadline=DEADLINE)
    if page.books:
        _save(path, page)
    if not page.complete:
        threading.Thread(target=refresh, daemon=True).start()
    return page


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _topics(topics: list[str]) -> list[str]:
    """Distinct, non-empty topics, at most MAX_TOPICS."""
    seen: dict[str, str] = {}
    for topic in topics:
        topic = " ".join(topic.split())
        if topic and _plain(topic) and topic.casefold() not in seen:
            seen[topic.casefold()] = topic
    return list(seen.values())[:MAX_TOPICS]


def _plain(topic: str) -> str:
    """The words of a topic, so that nothing in it reads as a filter."""
    return " ".join(re.findall(r"\w+", topic))


def _interleave(lists: list[Labelled], each: int) -> Labelled:
    """Round-robin over ``lists``, up to ``each`` new books from each."""
    out: Labelled = []
    seen: set[int] = set()
    positions = [0] * len(lists)
    taken = [0] * len(lists)
    progress = True
    while progress:
        progress = False
        for index, items in enumerate(lists):
            while taken[index] < each and positions[index] < len(items):
                book, reason = items[positions[index]]
                positions[index] += 1
                if book.id not in seen:
                    seen.add(book.id)
                    out.append((book, reason))
                    taken[index] += 1
                    progress = True
                    break
    return out


def _combine(items: Labelled) -> Start:
    books: list[Book] = []
    reasons: dict[int, str] = {}
    for book, reason in items:
        if book.id not in reasons:
            books.append(book)
            reasons[book.id] = reason
    return Start(books, reasons)


# -- suggestions -----------------------------------------------------------


def _topic_search(
    source: str, topic: str, language: str, tick: Tick, subscriptions: list[feeds.Feed] | None, warn: Callable[[str], None]
) -> list[Book]:
    words = _plain(topic)
    if source == sources.GUTENBERG:
        with net.client() as http:
            return gutenberg_search(http, words, tick)
    return sources.search(source, words, language, tick, subscriptions, warn)


# -- popular and featured --------------------------------------------------


def _popular(
    source: str, language: str, tick: Tick, subscriptions: list[feeds.Feed] | None, warn: Callable[[str], None]
) -> Labelled:
    if images.handles(source):
        books = images.featured(source, tick, warn)
        reason = IMAGE_REASONS.get(source, "featured")
        return [(book, "picture of the day" if not index and source == "commons" and "Picture of the Day" in book.bookshelves else reason)
                for index, book in enumerate(books)]
    if source in DEFAULT_REASONS:
        return [(book, DEFAULT_REASONS[source]) for book in sources.search(source, "", language, tick, subscriptions, warn)]
    with net.client() as http:
        if mediasources.handles(source):  # the Archive's most downloaded this week, top podcasts…
            return mediasources.featured(http, source, tick, warn)
        if source == sources.GUTENBERG:
            return [(book, "most downloaded") for book in gutenberg_search(http, "", tick, pages=2)]
        if source == "wikipedia":  # the Wiki tab: free reading from Wikipedia and Gutenberg
            featured = wiki_featured(http, source, language, tick)
            try:
                downloaded = [(book, "Gutenberg: most downloaded") for book in gutenberg_search(http, "", tick)]
            except net.Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - Wikipedia's part still shows
                warn(f"Gutenberg's most downloaded: {net.describe(exc)}")
                downloaded = []
            return _interleave([featured, downloaded], MAX_POPULAR // 2)
        if source in sources.WIKIS:
            return wiki_featured(http, source, language, tick)
        if source == sources.ARCHIVE:
            return [(book, "most downloaded") for book in sources._search_archive(http, queries.parse(""), tick)]
        if source == "arxiv":
            lists = [
                [(book, f"new in {category}") for book in papers.search_arxiv(http, f"subject:{category} sort:new", tick)]
                for category in ARXIV_CATEGORIES
            ]
            return _interleave(lists, MAX_POPULAR)
        if source == "epmc":
            return [(book, "new, open access") for book in papers.search_epmc(http, "date:7d sort:new", tick)]
    if source == "docs":
        return [(book, "manual") for book in docs.listing()]
    return []


def gutenberg_search(http: httpx.Client, words: str, tick: Tick = no_tick, pages: int = 1) -> list[Book]:
    """Gutenberg's own search; without words, the most downloaded books."""
    params = {"query": words} if words else {"sort_order": "downloads"}
    books: list[Book] = []
    for page in range(pages):
        if page:
            params["start_index"] = str(len(books) + 1)
        found = parse_opds(remote.get(http, GUTENBERG_OPDS, params, tick, MAX_SEARCH_WAIT).content)
        books += found
        if not found:
            break
    return books


def parse_opds(data: bytes) -> list[Book]:
    """The books of a Gutenberg OPDS search page."""
    root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    books = []
    for entry in root.iter(f"{_ATOM}entry"):
        match = _GUTENBERG_ID.search(entry.findtext(f"{_ATOM}id") or "")
        if not match:  # such as "No records found."
            continue
        books.append(Book(
            id=int(match.group(1)), title=(entry.findtext(f"{_ATOM}title") or "").strip(),
            authors=(entry.findtext(f"{_ATOM}content") or "").strip(),
            language="", subjects="", bookshelves="", issued="",
        ))
    return books


def wiki_featured(http: httpx.Client, source: str, language: str, tick: Tick = no_tick, today: datetime | None = None) -> Labelled:
    """Today's featured article, featured works and the most read pages."""
    sources.wiki_api(source, language)  # checks the language
    out: Labelled = []
    category = FEATURED_CATEGORIES.get((source, language))
    if category:
        data = remote.get_json(
            http, sources.wiki_api(source, language),
            {
                "action": "query", "format": "json", "formatversion": "2", "list": "categorymembers",
                "cmtitle": category, "cmnamespace": "0", "cmsort": "timestamp", "cmdir": "desc", "cmlimit": "20",
            },
            tick, MAX_SEARCH_WAIT,
        )
        out += [(_wiki_book(source, language, page["title"]), "featured") for page in data.get("query", {}).get("categorymembers", [])]
    feed = _featured_feed(http, source, language, tick, today or datetime.now(UTC))
    if feed.get("tfa"):
        out.append((_wiki_page_book(source, language, feed["tfa"]), "featured today"))
    for page in feed.get("mostread", {}).get("articles", []):
        title = page.get("title", "")
        if (page.get("namespace") or {}).get("id", 0) != 0 or title in ("Main_Page", "-"):
            continue
        if source in sources.SPLIT_WORKS and "/" in title:  # a chapter; the work opens whole
            continue
        out.append((_wiki_page_book(source, language, page), "most read"))
    return _alternate(out)


def _alternate(items: Labelled) -> Labelled:
    """The featured article, then featured works and most read pages in turn."""
    head = [item for item in items if item[1] == "featured today"]
    groups = [[item for item in items if item[1] == label] for label in ("featured", "most read")]
    return head + _interleave(groups, MAX_POPULAR)


def _featured_feed(http: httpx.Client, source: str, language: str, tick: Tick, today: datetime) -> dict:
    """The REST feed for today, or yesterday if today's is not ready."""
    for day in (today, today - timedelta(1)):
        url = f"https://{language}.{source}.org/api/rest_v1/feed/featured/{day:%Y/%m/%d}"
        try:
            data = remote.get_json(http, url, None, tick, MAX_SEARCH_WAIT)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (400, 404, 501):
                raise
            continue
        if data.get("tfa") or data.get("mostread"):
            return data
    return {}


def _wiki_book(source: str, language: str, title: str, description: str = "", summary: str = "") -> Book:
    return make_book(source, f"{language}:{title}", title, subjects=description, language=language, summary=summary)


def _wiki_page_book(source: str, language: str, page: dict) -> Book:
    title = (page.get("titles") or {}).get("normalized") or page.get("normalizedtitle") or page.get("title", "").replace("_", " ")
    return _wiki_book(source, language, title, page.get("description", ""), page.get("extract", ""))
