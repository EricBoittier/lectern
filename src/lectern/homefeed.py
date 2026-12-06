"""The Feed: one ranked stream of what is new around the reader's interests.

Each interest (interests.py) is searched for on a few sources, its
subreddits are read, and the front pages (Hacker News, the news sites, the
reader's own RSS feeds) are fetched once and matched against every interest;
what matches none still comes, as the news.

An item's score is its relevance to the interest it matched, times its
freshness (halved every HALF_LIFE), times the weight of its source. The
stream is then mixed so that no interest and no source holds more than CAP of
any WINDOW items in a row.

The feed is kept on disk, so that it shows at once, and refreshed in the
background; what was scrolled past or opened is remembered as seen.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from lectern import feeds, net, paths, sources, starts
from lectern.catalog import Book
from lectern.interests import HOLE, Interest
from lectern.remote import Tick, no_tick

NEWS = "news"  # the interest of what matches none
HALF_LIFE = 36 * 3600.0  # seconds in which an item's freshness halves
UNKNOWN_AGE = 12 * 3600.0  # the age of an item without a date, when found
GENERAL_RELEVANCE = 0.35  # the news, matching no interest
FOUND_RELEVANCE = 0.6  # at least, for what a search for the interest found
READ_RELEVANCE = 0.8  # at least, for what an interest's subreddit lists
# How much a source counts; others count 1.
SOURCE_WEIGHTS = {sources.FEEDS: 1.2, "frontpages": 0.8, "epmc": 0.8, "reddit": 0.9, "bsky": 0.7, "mastodon": 0.7, "x": 0.7}
# Posts of social sites are many and mostly chatter: one is listed when it links somewhere
# and SOCIAL_LINKED people liked or shared it, or SOCIAL_ALONE did.
SOCIAL = ("bsky", "mastodon", "x")
SOCIAL_LINKED, SOCIAL_ALONE = 10, 100
CAP, WINDOW = 2, 10  # at most CAP items of an interest or a source in any WINDOW in a row
SEARCH_DAYS = 14  # searches look this far back
MAX_PER_SOURCE = 6  # searches of one source per refresh
SLOW_PER_SOURCE = starts.SLOW_TOPICS  # the same for arXiv and Europe PMC
DEADLINE = 90.0  # seconds a refresh may take; what is late is left out
STALE = 30 * 60  # a kept feed older than this is refreshed when shown
KEEP = 4 * 86400  # items of earlier refreshes stay this long
MAX_ITEMS = 400
SEEN_DAYS = 30  # how long seen items are remembered
# Front pages read once and matched against every interest.
GENERAL = ("hn", "frontpages", sources.FEEDS)
_STOP = frozenset(["a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into", "is", "it", "of", "on", "or", "the", "to", "with"])


# -- items ------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    book: Book
    interest: str  # the name of the interest it matched, or NEWS
    origin: str  # the source that found it: "hn", "frontpages", "feeds", "arxiv"…
    relevance: float
    found: float  # when it was first found (epoch seconds)
    hole: bool = False  # the interest is a rabbit hole
    score: float = field(default=0.0, compare=False)

    @property
    def source_name(self) -> str:
        """Where it is from, as the row says: "Hacker News", or the feed's own name."""
        if self.book.source == sources.WEB and self.book.authors:
            return self.book.authors
        return sources.NAMES.get(self.book.source, self.book.source)

    def published(self) -> float | None:
        """When it appeared (epoch seconds), if its date is known."""
        value = self.book.issued.strip()
        if not re.match(r"\d{4}-\d{2}-\d{2}", value):
            return None
        try:
            moment = datetime.fromisoformat(value if len(value) > 10 else value + "T12:00:00")
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.timestamp()

    def age(self, now: float) -> float:
        """Seconds since it appeared, or since it was found plus UNKNOWN_AGE."""
        when = self.published()
        if when is None:
            return max(0.0, now - self.found) + UNKNOWN_AGE
        return max(0.0, now - when)


def age_label(seconds: float) -> str:
    """"now", "5m", "3h", "2d", "6w"."""
    for unit, size in (("w", 7 * 86400), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return "now"


# -- relevance --------------------------------------------------------------------


def _pattern(term: str) -> re.Pattern | None:
    words = [word for word in re.findall(r"\w+", term.lower()) if word not in _STOP or len(term.split()) == 1]
    if not words:
        return None
    return re.compile(r"\b" + r"\W+".join(re.escape(word) for word in words), re.IGNORECASE)


def _words(term: str) -> list[re.Pattern]:
    return [re.compile(r"\b" + re.escape(word), re.IGNORECASE) for word in re.findall(r"\w+", term.lower()) if word not in _STOP and len(word) > 2]


def excluded(book: Book, interest: Interest) -> bool:
    """Whether a text mentions a word the interest keeps out."""
    everything = f"{book.title}\n{book.authors} {book.subjects}\n{book.summary[:2000]}"
    return any(re.search(r"\b" + re.escape(word), everything, re.IGNORECASE) for word in interest.excluded)


def relevance(book: Book, interest: Interest) -> float:
    """How well a text matches an interest: 0 for not at all, about 1 for its title naming it."""
    title, by, summary = book.title, f"{book.authors} {book.subjects}", book.summary[:2000]
    everything = f"{title}\n{by}\n{summary}"
    if excluded(book, interest):
        return 0.0
    if any(person in book.authors.lower() for person in interest.people):
        return 1.0
    hits = []
    for term in interest.terms:
        phrase = _pattern(term)
        if phrase is None:
            continue
        for place, weight in ((title, 1.0), (by, 0.6), (summary, 0.4)):
            if phrase.search(place):
                hits.append(weight)
                break
        else:  # every word of a phrase, not side by side
            words = _words(term)
            if len(words) > 1 and all(word.search(everything) for word in words):
                hits.append(0.3)
    if not hits:
        return 0.0
    hits.sort(reverse=True)
    return min(1.5, hits[0] + 0.15 * (len(hits) - 1))


def best_match(book: Book, interests: list[Interest]) -> tuple[Interest | None, float]:
    best, score = None, 0.0
    for interest in interests:
        value = relevance(book, interest)
        if value > score:
            best, score = interest, value
    return best, score


# -- ranking ----------------------------------------------------------------------


@dataclass(frozen=True)
class Weights:
    """What the reader's reading says of interests and sources; 1 is neutral."""

    interests: dict[str, float] = field(default_factory=dict)
    sources: dict[str, float] = field(default_factory=dict)

    def of(self, item: Item) -> float:
        return self.interests.get(item.interest, 1.0) * self.sources.get(item.origin, 1.0)


def learned_weights() -> Weights:
    """Weights learned from what was read and skipped. Not learned yet: all neutral."""
    return Weights()


def freshness(age: float) -> float:
    return 0.5 ** (age / HALF_LIFE)


def score(item: Item, now: float, weights: Weights | None = None) -> float:
    weights = weights or Weights()
    return item.relevance * freshness(item.age(now)) * SOURCE_WEIGHTS.get(item.origin, 1.0) * weights.of(item)


def rank(items: list[Item], now: float | None = None, weights: Weights | None = None) -> list[Item]:
    """Best first, then mixed so that no interest or source crowds the others out."""
    now = time.time() if now is None else now
    weights = weights or learned_weights()
    scored = [replace(item, score=score(item, now, weights)) for item in items]
    scored.sort(key=lambda item: item.score, reverse=True)
    return diversify(scored)


def diversify(items: list[Item], cap: int = CAP, window: int = WINDOW) -> list[Item]:
    """The items in order, each pushed back while CAP of its interest or source are among the WINDOW - 1 before it.

    When nothing fits (too few interests or sources), the least crowded goes next, the
    better one first among equals: the mix stays as even as the items allow.
    """
    pending = list(items)
    out: list[Item] = []
    while pending:
        recent = out[-(window - 1):] if window > 1 else []
        interests = [item.interest for item in recent]
        names = [item.source_name for item in recent]

        def crowding(index: int, interests: list[str] = interests, names: list[str] = names) -> tuple[int, int, int]:
            item = pending[index]
            over = max(interests.count(item.interest) - cap + 1, 0) + max(names.count(item.source_name) - cap + 1, 0)
            if not over:
                return 0, 0, index
            last = max((n for n, name in enumerate(interests) if name == item.interest), default=-1)
            return over, last, index  # among the crowded, the interest seen longest ago

        out.append(pending.pop(min(range(len(pending)), key=crowding)))
    return out


# -- gathering --------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    source: str
    query: str = ""  # empty: the source's front page
    interest: Interest | None = None
    floor: float = 0.0  # the least relevance of what it finds to its interest


def query_for(interest: Interest, source: str) -> str:
    """A search for an interest: its words, recent ones first where the source can."""
    words = starts._plain(interest.name)
    supported = sources.SUPPORTED.get(source, ())
    if "dates" in supported:
        return f"{words} date:{SEARCH_DAYS}d"
    if "sort" in supported:
        return f"{words} sort:new"
    return words


def plan(found: list[Interest], subscriptions: list[feeds.Feed]) -> list[Job]:
    """The requests of a refresh: the front pages, then each interest's searches and subreddits."""
    jobs = [Job(source) for source in GENERAL if source != sources.FEEDS or subscriptions]
    per_source: dict[str, int] = {}
    for interest in found:
        for subreddit in interest.subreddits:
            jobs.append(Job("reddit", f"r/{subreddit}", interest, READ_RELEVANCE))
        if not starts._plain(interest.name) or interest.name.startswith(("r/", "@")):
            continue
        for source in interest.searched:
            if source in GENERAL and source != "hn":  # matched in what the front pages list
                continue
            limit = SLOW_PER_SOURCE if source in starts.SLOW else MAX_PER_SOURCE
            if per_source.get(source, 0) >= limit and source not in interest.sources:
                continue
            per_source[source] = per_source.get(source, 0) + 1
            jobs.append(Job(source, query_for(interest, source), interest, FOUND_RELEVANCE))
    return jobs


def run(job: Job, tick: Tick, subscriptions: list[feeds.Feed], warn: Callable[[str], None]) -> list[Book]:
    if not job.query:
        return [book for book, _ in starts._popular(job.source, "en", tick, subscriptions, warn)]
    return sources.search(job.source, job.query, "en", tick, subscriptions, warn)


def liked(book: Book) -> int:
    """Likes, reposts, boosts… of a post, from its "12 likes, 3 reposts, 4 replies"."""
    return sum(int(number) for number, word in re.findall(r"(\d+) (\w+)", book.subjects or "") if word not in ("replies", "comments"))


def worth_listing(book: Book) -> bool:
    """Everything but the chatter of social sites (see SOCIAL_LINKED)."""
    if book.source not in SOCIAL:
        return True
    linked = "http" in (book.summary or "")
    return liked(book) >= (SOCIAL_LINKED if linked else SOCIAL_ALONE)


def items_of(job: Job, books: list[Book], found: list[Interest], now: float) -> list[Item]:
    """What a request found, each with the interest it matches best; social chatter left out."""
    out = []
    for book in books:
        if not worth_listing(book):
            continue
        interest, value = best_match(book, found)
        if job.interest is not None and (interest is None or value < job.floor):
            if excluded(book, job.interest):
                continue
            interest, value = job.interest, max(job.floor, relevance(book, job.interest))
        if interest is None:
            out.append(Item(book, NEWS, job.source, GENERAL_RELEVANCE, now))
        else:
            out.append(Item(book, interest.name, job.source, value, now, hole=interest.origin == HOLE))
    return out


def merge(*lists: list[Item]) -> list[Item]:
    """One item per text: the most relevant, first found the earliest."""
    best: dict[int, Item] = {}
    for items in lists:
        for item in items:
            kept = best.get(item.book.id)
            if kept is None:
                best[item.book.id] = item
                continue
            found = min(kept.found, item.found)
            better = item if item.relevance > kept.relevance else kept
            best[item.book.id] = replace(better, found=found)
    return list(best.values())


def collect(
    found: list[Interest],
    subscriptions: list[feeds.Feed],
    tick: Tick = no_tick,
    partial: Callable[[list[Item]], None] = lambda items: None,
    deadline: float = DEADLINE,
    now: float | None = None,
) -> tuple[list[Item], list[str]]:
    """Every request of a refresh, a few at a time; the items found, and what failed.

    Blocking. ``tick`` may raise to abandon it; ``partial`` hears of the items so far.
    """
    now = time.time() if now is None else now
    jobs = plan(found, subscriptions)
    failures: list[str] = []
    messages: list[str] = []
    results: list[list[Item]] = []
    pool = ThreadPoolExecutor(starts.WORKERS)
    try:
        futures: dict[Future, Job] = {pool.submit(run, job, tick, subscriptions, messages.append): job for job in jobs}
        pending = set(futures)
        until = time.monotonic() + deadline
        while pending:
            tick()
            if time.monotonic() > until:
                failures.append(f"{len(pending)} requests were too slow")
                break
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in done:
                job = futures[future]
                try:
                    results.append(items_of(job, future.result(), found, now))
                except net.Cancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 - one source must not sink the feed
                    failures.append(f"{sources.NAMES.get(job.source, job.source)}: {net.describe(exc)}")
            if done and pending:
                partial(merge(*results))
        tick()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return merge(*results), list(dict.fromkeys(failures))


# -- kept on disk -----------------------------------------------------------------


def _folder() -> Path:
    folder = paths.data_dir() / "feed"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def cache_file() -> Path:
    return _folder() / "items.json"


def load() -> tuple[list[Item], float]:
    """The feed kept from the last refresh, and when it was made (0: never)."""
    try:
        data = json.loads(cache_file().read_text(encoding="utf-8"))
        items = [
            Item(Book(**entry["book"]), entry["interest"], entry["origin"], float(entry["relevance"]), float(entry["found"]), bool(entry.get("hole")))
            for entry in data["items"]
        ]
        return items, float(data.get("saved", 0.0))
    except (OSError, ValueError, KeyError, TypeError):
        return [], 0.0


def save(items: list[Item], when: float | None = None) -> None:
    entries = []
    for item in items:
        entry = asdict(item)
        entry.pop("score", None)
        entries.append(entry)
    data = {"saved": time.time() if when is None else when, "items": entries}
    net.write_atomic(cache_file(), json.dumps(data).encode("utf-8"))


def combine(fresh: list[Item], kept: list[Item], now: float | None = None) -> list[Item]:
    """A refresh's items, then those kept from before that are not too old; the best MAX_ITEMS.

    What a refresh finds again counts as it does now, but keeps when it was first found.
    """
    now = time.time() if now is None else now
    before = {item.book.id: item for item in kept if now - item.found < KEEP}
    out = []
    for item in merge(fresh):
        earlier = before.pop(item.book.id, None)
        out.append(replace(item, found=earlier.found) if earlier else item)
    out += before.values()
    out.sort(key=lambda item: score(item, now), reverse=True)
    return out[:MAX_ITEMS]


class Seen:
    """The items read (opened), by text id, with when; kept in a JSON file.

    (seen.json, before, also held what was only scrolled past: read.json starts afresh.)"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or _folder() / "read.json"
        self.when: dict[int, float] = {}
        self.dirty = False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.when = {int(key): float(value) for key, value in data.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            self.when = {}

    def __contains__(self, book_id: int) -> bool:
        return book_id in self.when

    def mark(self, book_ids, now: float | None = None) -> bool:
        """Mark texts read; whether any was new."""
        now = time.time() if now is None else now
        new = [book_id for book_id in book_ids if book_id not in self.when]
        for book_id in new:
            self.when[book_id] = now
        self.dirty = self.dirty or bool(new)
        return bool(new)

    def save(self, now: float | None = None) -> None:
        if not self.dirty:
            return
        now = time.time() if now is None else now
        self.when = {key: value for key, value in self.when.items() if now - value < SEEN_DAYS * 86400}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        net.write_atomic(self.path, json.dumps({str(key): value for key, value in self.when.items()}).encode("utf-8"))
        self.dirty = False
