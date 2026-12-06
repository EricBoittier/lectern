"""📈 Trends: what is hot now, and the history of a word, from free sources.

HOT NOW, ``hot(geo, language)``, merges what these list today:

    Google Trends  the "Trending now" RSS of a country (undocumented: it may change, some countries are refused)
    Wikipedia      the most read articles of the day (the featured feed that starts.py reads)
    Mastodon       trending tags and links of an instance (Settings › Trends; the News one by default)
    Bluesky        trending topics of the public AppView
    Headlines      names repeated in the titles of Hacker News and the front pages

Names are normalised (case, accents, punctuation, #CamelCase) and loosely
matched, so that Wikipedia's "Nina Chuba" and Google's "nina chuba" are one
topic. Topics rank by how many sources list them, how high, and how recently;
each keeps every source's evidence: traffic, rank, links and news.

WORD HISTORY, ``history(term, span, language)``, gives a Series per source:

    Wikipedia      daily or monthly views of the article the term finds (the wiki language and English)
    GDELT          how many news articles mention it (the DOC 2.0 API; one request in five seconds)
    Google Books   the Ngram frequency, yearly, up to the corpus's last year (unofficial)
    Google Trends  a slot (``PROVIDERS``) left empty until its official API opens

over one of ``SPANS`` (1d 7d 30d 1y 5y all). A series' ``ratio`` is its spike:
the last value over the median of the values before it.

For the Feed (both block: call them in a worker):

    hot(geo, language) -> list[Topic]       topic.title, .sources, .news, .url, .ratio
    spikes(terms, language) -> list[Spike]  str(spike): "Nina Chuba: 15× usual Wikipedia views yesterday"

What the sources answer is kept on disk (data directory, trends/) for some
minutes, so that asking again soon costs nothing; a failing source is left
out with a warning.
"""

from __future__ import annotations

import hashlib
import json
import locale
import math
import os
import re
import statistics
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import httpx
from lxml import etree

from lectern import net, paths, remote, social
from lectern.remote import MAX_SEARCH_WAIT, Tick, no_tick

# -- settings ------------------------------------------------------------------

# In the catalogue's meta table.
GEO_KEY = "trends_geo"  # "CH"; empty: from the locale
MASTODON_KEY = "trends_mastodon"  # an instance; empty: the one of Settings › News
OFF_KEY = "trends_off"  # sources switched off, separated by spaces

# Every source, hot or historical; "google" and "wikipedia" serve both.
NAMES = {
    "google": "Google Trends", "wikipedia": "Wikipedia", "mastodon": "Mastodon", "bsky": "Bluesky",
    "headlines": "Headlines", "gdelt": "GDELT", "ngram": "Google Books",
}
HOT_SOURCES = ("google", "wikipedia", "mastodon", "bsky", "headlines")
HISTORY_SOURCES = ("wikipedia", "gdelt", "ngram", "google")
DEFAULT_GEO = "US"
_GEO = re.compile(r"[A-Z]{2}(-[A-Z0-9]{1,3})?")


def default_geo() -> str:
    """The country of the locale (de_CH gives CH), else US."""
    for value in (os.environ.get(name, "") for name in ("LC_ALL", "LC_CTYPE", "LANG")):
        match = re.match(r"[a-z]{2,3}_([A-Z]{2})", value)
        if match:
            return match.group(1)
    try:
        found = locale.getlocale()[0] or ""
    except ValueError:
        found = ""
    match = re.match(r"[a-z]{2,3}_([A-Z]{2})", found)
    return match.group(1) if match else DEFAULT_GEO


def parse_geo(value: str) -> str:
    """A country code typed in any case ("ch", "US-CA"); "" if it is none."""
    value = value.strip().upper()
    return value if _GEO.fullmatch(value) else ""


@dataclass(frozen=True)
class Settings:
    geo: str = ""  # empty: from the locale
    mastodon: str = ""  # empty: the News instance
    off: frozenset[str] = frozenset()

    @property
    def country(self) -> str:
        return self.geo or default_geo()

    @property
    def instance(self) -> str:
        return self.mastodon or social.settings.mastodon

    def on(self, source: str) -> bool:
        return source not in self.off


settings = Settings()


def configure(get_meta: Callable[[str, str], str]) -> Settings:
    """Read Settings › Trends from the catalogue's meta table."""
    global settings
    settings = Settings(
        geo=parse_geo(get_meta(GEO_KEY, "")),
        mastodon=social.normalise_host(get_meta(MASTODON_KEY, "")),
        off=frozenset(word for word in get_meta(OFF_KEY, "").split() if word in NAMES),
    )
    return settings


def save(set_meta: Callable[[str, str], None], geo: str, mastodon: str, off: set[str]) -> None:
    set_meta(GEO_KEY, parse_geo(geo))
    set_meta(MASTODON_KEY, social.normalise_host(mastodon))
    set_meta(OFF_KEY, " ".join(sorted(source for source in off if source in NAMES)))


# -- what the sources say --------------------------------------------------------


@dataclass(frozen=True)
class News:
    title: str
    url: str
    source: str = ""  # the publisher
    picture: str = ""


@dataclass
class Evidence:
    """What one source says of a topic."""

    source: str  # a key of NAMES
    title: str  # as the source names it
    rank: int  # 1: the first of its list
    traffic: str = ""  # "200+ searches", "153,528 views"
    amount: float = 0.0
    url: str = ""  # the source's own page of it
    when: str = ""  # ISO 8601
    description: str = ""
    ratio: float | None = None  # today over the usual days, where the source tells
    news: list[News] = field(default_factory=list)
    article: str = ""  # a Wikipedia article: "de:Nina Chuba"

    @property
    def moment(self) -> datetime | None:
        try:
            found = datetime.fromisoformat(self.when)
        except ValueError:
            return None
        return found if found.tzinfo else found.replace(tzinfo=UTC)


@dataclass
class Topic:
    """One topic, as several sources may list it."""

    title: str
    key: str  # normalised
    evidence: list[Evidence]
    score: float = 0.0

    @property
    def sources(self) -> list[str]:
        return list(dict.fromkeys(item.source for item in self.evidence))

    @property
    def news(self) -> list[News]:
        found = {item.url: item for evidence in self.evidence for item in evidence.news if item.url}
        return list(found.values())

    @property
    def latest(self) -> datetime | None:
        moments = [moment for moment in (item.moment for item in self.evidence) if moment]
        return max(moments) if moments else None

    @property
    def article(self) -> str:
        return next((item.article for item in self.evidence if item.article), "")

    @property
    def ratio(self) -> float | None:
        ratios = [item.ratio for item in self.evidence if item.ratio is not None]
        return max(ratios) if ratios else None

    @property
    def url(self) -> str:
        """Where to read of it: the first news, else a source's page."""
        news = self.news
        if news:
            return news[0].url
        return next((item.url for item in self.evidence if item.url), "")


# -- names -----------------------------------------------------------------------


def normalise(name: str) -> str:
    """A name for comparing: "#SilentSunday" is "silent sunday", "Zürich (Stadt)" is "zurich"."""
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.strip().lstrip("#"))  # CamelCase hashtags
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name.replace("_", " "))  # Mercury (planet)
    name = unicodedata.normalize("NFKD", name.casefold())
    name = "".join(char for char in name if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^\w\s]|_", " ", name).split())


def same(a: str, b: str) -> bool:
    """Whether two normalised names are loosely one topic: equal without spaces, or
    the words of the shorter (two at least) all in the longer, which has few more."""
    if not a or not b:
        return False
    if a == b or a.replace(" ", "") == b.replace(" ", ""):
        return True
    short, long = sorted((a.split(), b.split()), key=len)
    return len(short) >= 2 and set(short) <= set(long) and len(long) - len(short) <= 2


# Whose spelling of a merged topic is shown: Google writes in lower case.
TITLE_ORDER = ("wikipedia", "bsky", "headlines", "mastodon", "google")
WEIGHTS = {"google": 1.0, "wikipedia": 0.8, "bsky": 0.8, "mastodon": 0.6, "headlines": 0.6}
SEVERAL = 0.75  # added for each source after the first
HALF_LIFE = 48.0  # hours after which a topic counts half


def merge(evidence: list[Evidence], now: datetime | None = None) -> list[Topic]:
    """Evidence of the same topic together, ranked."""
    groups: list[tuple[list[str], list[Evidence]]] = []
    for item in evidence:
        key = normalise(item.title)
        if not key:
            continue
        group = next((group for group in groups if any(same(key, other) for other in group[0])), None)
        if group is None:
            groups.append(([key], [item]))
        else:
            group[0].append(key)
            group[1].append(item)
    topics = []
    for keys, items in groups:
        named = min(items, key=lambda item: (TITLE_ORDER.index(item.source) if item.source in TITLE_ORDER else 9, item.rank))
        topics.append(Topic(named.title.replace("_", " "), keys[0], items))
    return rank(topics, now)


def score(topic: Topic, now: datetime) -> float:
    """Higher for a topic many sources list, high in their lists, lately; a spike adds a little."""
    best: dict[str, Evidence] = {}
    for item in topic.evidence:
        if item.source not in best or item.rank < best[item.source].rank:
            best[item.source] = item
    value = sum(WEIGHTS.get(source, 0.5) / (1 + (item.rank - 1) / 10) for source, item in best.items())
    value += SEVERAL * (len(best) - 1)
    ratio = topic.ratio
    if ratio and ratio > 1:
        value += 0.25 if math.isinf(ratio) else 0.25 * min(math.log10(ratio), 2.0)
    moment = topic.latest
    if moment is not None:
        hours = max(0.0, (now - moment).total_seconds() / 3600)
        value /= 1 + hours / HALF_LIFE
    return value


def rank(topics: list[Topic], now: datetime | None = None) -> list[Topic]:
    now = now or datetime.now(UTC)
    for topic in topics:
        topic.score = score(topic, now)
    return sorted(topics, key=lambda topic: -topic.score)


# -- numbers ---------------------------------------------------------------------

BASELINE = 28  # values before the last that make "the usual"


def spike_ratio(values: list[float], window: int = BASELINE) -> float | None:
    """The last value over the median of up to ``window`` values before it.

    None without enough values; infinite when it rises from nothing.
    """
    if len(values) < 3:
        return None
    usual = statistics.median(values[-1 - window : -1])
    last = values[-1]
    if usual <= 0:
        return math.inf if last > 0 else None
    return last / usual


def ratio_text(ratio: float | None) -> str:
    """"15×", "1.8×", "new" (from nothing), or ""."""
    if ratio is None:
        return ""
    if math.isinf(ratio):
        return "new"
    return f"{ratio:.0f}×" if ratio >= 10 else f"{ratio:.1f}×"


def human(value: float) -> str:
    """A number in few characters: 153528 is "154k", 0.0412 is "0.041"."""
    size = abs(value)
    if size >= 1e9:
        return f"{value / 1e9:.1f}G"
    if size >= 1e6:
        return f"{value / 1e6:.1f}M"
    if size >= 1e4:
        return f"{value / 1e3:.0f}k"
    if size >= 1e3:
        return f"{value / 1e3:.1f}k"
    if size >= 100 or value == int(value):
        return f"{value:.0f}"
    if size >= 1:
        return f"{value:.1f}"
    return f"{value:.2g}"


def amount(traffic: str) -> float:
    """The number in "200+", "2K+" or "1,000,000+"."""
    match = re.search(r"([\d.,]+)\s*([KkMm]?)", traffic)
    if not match:
        return 0.0
    try:
        number = float(match.group(1).replace(",", ""))
    except ValueError:
        return 0.0
    return number * {"k": 1e3, "m": 1e6}.get(match.group(2).lower(), 1)


BLOCKS = "▁▂▃▄▅▆▇█"


def sparkline(values: list[float], width: int | None = None) -> str:
    """Values as a line of block characters, from the lowest to the highest.

    More values than ``width`` are joined (the largest of each share, so that a
    spike stays seen); fewer are widened.
    """
    if not values:
        return ""
    if width and len(values) > width:
        size = len(values) / width
        values = [max(values[int(i * size) : max(int(i * size) + 1, int((i + 1) * size))]) for i in range(width)]
    elif width and len(values) * 2 <= width:
        values = [value for value in values for _ in range(width // len(values))]
    low, high = min(values), max(values)
    if high == low:
        return (BLOCKS[0] if high == 0 else BLOCKS[3]) * len(values)
    return "".join(BLOCKS[round((value - low) / (high - low) * (len(BLOCKS) - 1))] for value in values)


# -- kept on disk ----------------------------------------------------------------

HOT_SECONDS = 600.0
HISTORY_SECONDS = {"1d": 900.0, "7d": 1800.0}
HISTORY_DEFAULT_SECONDS = 6 * 3600.0


def _cache_path(name: str) -> Path:
    digest = hashlib.sha1(name.encode()).hexdigest()[:12]
    return paths.data_dir() / "trends" / f"{re.sub(r'[^A-Za-z0-9.-]+', '_', name)[:60]}-{digest}.json"


def _kept[T](
    name: str, seconds: float, load: Callable[[], list[T]], dump: Callable[[T], dict], undump: Callable[[dict], T], fresh: bool = False
) -> list[T]:
    """``load()``, or what it gave less than ``seconds`` ago (kept on disk) unless ``fresh``. Failures are not kept."""
    path = _cache_path(name)
    try:
        if not fresh and time.time() - path.stat().st_mtime < seconds:
            return [undump(item) for item in json.loads(path.read_text(encoding="utf-8"))]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    value = load()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        net.write_atomic(path, json.dumps([dump(item) for item in value]).encode("utf-8"))
    except OSError:
        pass
    return value


KEEP_SECONDS = 8 * 86400.0  # files of the cache older than this are removed


def prune(now: float | None = None) -> None:
    """Remove what the cache kept long ago (answers and charts)."""
    folder = paths.data_dir() / "trends"
    now = now or time.time()
    for path in [*folder.glob("*.json"), *folder.glob("charts/*.png")]:
        try:
            if now - path.stat().st_mtime > KEEP_SECONDS:
                path.unlink()
        except OSError:
            pass


def _evidence_from(data: dict) -> Evidence:
    news = [News(**item) for item in data.pop("news", [])]
    return Evidence(**data, news=news)


def _series_dump(series: Series) -> dict:
    data = asdict(series)
    data["points"] = [[moment.isoformat(), value] for moment, value in series.points]
    return data


def _series_from(data: dict) -> Series:
    points = [(datetime.fromisoformat(moment), float(value)) for moment, value in data.pop("points", [])]
    return Series(**data, points=points)


# -- hot now: Google Trends ------------------------------------------------------

GOOGLE_RSS = "https://trends.google.com/trending/rss"
_HT = "{https://trends.google.com/trending/rss}"


def _when(value: str | None) -> str:
    """An RSS date (RFC 822) as ISO 8601, or ""."""
    try:
        return parsedate_to_datetime(value or "").astimezone(UTC).isoformat()
    except (TypeError, ValueError, IndexError):
        return ""


def parse_google(data: bytes, geo: str = "") -> list[Evidence]:
    """The topics of Google Trends' "Trending now" RSS."""
    root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True, recover=True))
    if root is None:
        return []
    out: list[Evidence] = []
    for item in root.iter("item"):
        title = " ".join((item.findtext("title") or "").split())
        if not title:
            continue
        traffic = (item.findtext(f"{_HT}approx_traffic") or "").strip()

        def text(node, name: str) -> str:
            return " ".join((node.findtext(f"{_HT}{name}") or "").split())

        news = [
            News(text(node, "news_item_title"), text(node, "news_item_url"), text(node, "news_item_source"), text(node, "news_item_picture"))
            for node in item.iter(f"{_HT}news_item")
        ]
        out.append(Evidence(
            "google", title, len(out) + 1, f"{traffic} searches" if traffic else "", amount(traffic),
            f"https://trends.google.com/trends/explore?date=now%201-d&geo={quote(geo)}&q={quote(title)}",
            _when(item.findtext("pubDate")),
            news=[entry for entry in news if entry.url.startswith(("http://", "https://")) and entry.title],
        ))
    return _by_amount(out)


def _by_amount(items: list[Evidence]) -> list[Evidence]:
    """The most searched or used first (the order of the list where equal), ranked again."""
    ordered = sorted(items, key=lambda item: -item.amount)
    return [replace(item, rank=number) for number, item in enumerate(ordered, 1)]


def google_hot(http: httpx.Client, geo: str, tick: Tick = no_tick) -> list[Evidence]:
    try:
        response = _get(http, GOOGLE_RSS, {"geo": geo}, tick)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (400, 404):
            raise ValueError(f"Google Trends has no trends for “{geo}”") from exc
        raise
    return parse_google(response.content, geo)


# -- hot now: Wikipedia ----------------------------------------------------------

WIKIMEDIA = "https://wikimedia.org/api/rest_v1/metrics/pageviews"
_NAMESPACE = re.compile(r"[^\s:_]+:\S")  # Special:Search, Wikipedia:Hauptseite


def _article_url(language: str, title: str) -> str:
    return f"https://{language}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"


def parse_most_read(feed: dict, language: str) -> list[Evidence]:
    """The most read articles of the featured feed, with their spike over the days before."""
    mostread = feed.get("mostread") or {}
    day = str(mostread.get("date", ""))[:10]
    out: list[Evidence] = []
    for page in mostread.get("articles") or []:
        raw = page.get("title", "")
        if (page.get("namespace") or {}).get("id", 0) != 0 or raw in ("Main_Page", "-", ""):
            continue
        title = (page.get("titles") or {}).get("normalized") or page.get("normalizedtitle") or raw.replace("_", " ")
        history = [float(entry.get("views") or 0) for entry in page.get("view_history") or []]
        views = int(page.get("views") or 0)
        url = ((page.get("content_urls") or {}).get("desktop") or {}).get("page") or _article_url(language, title)
        out.append(Evidence(
            "wikipedia", title, len(out) + 1, f"{views:,} views", views, url,
            f"{day}T23:59:00+00:00" if day else "", page.get("description") or "",
            spike_ratio(history), article=f"{language}:{title}",
        ))
    return out


def parse_top(data: dict, language: str) -> list[Evidence]:
    """The most viewed articles of a day, from the pageviews "top" endpoint (wikis without a featured feed)."""
    items = data.get("items") or [{}]
    day = "-".join(str(items[0].get(part, "")) for part in ("year", "month", "day"))
    out: list[Evidence] = []
    for page in items[0].get("articles") or []:
        raw = str(page.get("article", ""))
        if raw in ("Main_Page", "-", "") or _NAMESPACE.match(raw):
            continue
        title = raw.replace("_", " ")
        views = int(page.get("views") or 0)
        out.append(Evidence(
            "wikipedia", title, len(out) + 1, f"{views:,} views", views, _article_url(language, title),
            f"{day}T23:59:00+00:00" if day.count("-") == 2 and len(day) == 10 else "", article=f"{language}:{title}",
        ))
        if len(out) >= 50:
            break
    return out


def wikipedia_hot(http: httpx.Client, language: str, tick: Tick = no_tick, today: datetime | None = None) -> list[Evidence]:
    from lectern import sources, starts

    sources.wiki_api("wikipedia", language)  # checks the language
    today = today or datetime.now(UTC)
    feed = starts._featured_feed(http, "wikipedia", language, tick, today)
    found = parse_most_read(feed, language)
    if found:
        return found
    day = today - timedelta(1)
    data = _get(http, f"{WIKIMEDIA}/top/{language}.wikipedia/all-access/{day:%Y/%m/%d}", None, tick).json()
    return parse_top(data, language)


# -- hot now: Mastodon -----------------------------------------------------------

MASTODON_TAGS = 20
MASTODON_LINKS = 10
MIN_USES = 20  # fewer posts today make no spike worth telling


def parse_mastodon_tags(tags: list[dict], instance: str, now: datetime | None = None) -> list[Evidence]:
    """Trending tags: their uses today and the spike over the week."""
    out: list[Evidence] = []
    for tag in tags:
        name = str(tag.get("name") or "")
        if not name:
            continue
        history = tag.get("history") or []  # today first
        uses = [int(day.get("uses") or 0) for day in history]
        people = int(history[0].get("accounts") or 0) if history else 0
        traffic = f"{uses[0]} posts by {people} people today" if uses else ""
        out.append(Evidence(
            "mastodon", f"#{name}", len(out) + 1, traffic, uses[0] if uses else 0,
            tag.get("url") or f"https://{instance}/tags/{quote(name)}", (now or datetime.now(UTC)).isoformat(),
            ratio=spike_ratio([float(value) for value in reversed(uses)]) if uses and uses[0] >= MIN_USES else None,
        ))
    return _by_amount(out)


def parse_mastodon_links(links: list[dict], first: int = 1) -> list[Evidence]:
    """Trending links: each is a news item of its own."""
    out: list[Evidence] = []
    for link in links:
        url, title = str(link.get("url") or ""), " ".join(str(link.get("title") or "").split())
        if not url.startswith(("http://", "https://")) or not title:
            continue
        uses = sum(int(day.get("uses") or 0) for day in link.get("history") or [])
        provider = link.get("provider_name") or ""
        out.append(Evidence(
            "mastodon", title, first + len(out), f"shared {uses} times this week" if uses else "trending link", uses, url,
            link.get("published_at") or "", link.get("description") or "",
            news=[News(title, url, provider, link.get("image") or "")],
        ))
    return out


def mastodon_hot(http: httpx.Client, instance: str, tick: Tick = no_tick) -> list[Evidence]:
    api = f"https://{instance}/api/v1/trends"
    tags = social.get_json(http, f"{api}/tags", {"limit": str(MASTODON_TAGS)}, tick)
    links = social.get_json(http, f"{api}/links", {"limit": str(MASTODON_LINKS)}, tick)
    found = parse_mastodon_tags(tags if isinstance(tags, list) else [], instance)
    return found + parse_mastodon_links(links if isinstance(links, list) else [], len(found) + 1)


# -- hot now: Bluesky ------------------------------------------------------------


def parse_bluesky(data: dict) -> list[Evidence]:
    """Trending topics, from getTrends (with post counts) or getTrendingTopics."""
    out: list[Evidence] = []
    for item in data.get("trends") or data.get("topics") or []:
        name = " ".join(str(item.get("displayName") or item.get("topic") or "").split())
        if not name:
            continue
        link = str(item.get("link") or "")
        posts = int(item.get("postCount") or 0)
        traffic = " · ".join(filter(None, [f"{posts:,} posts" if posts else "", str(item.get("status") or "")]))
        out.append(Evidence(
            "bsky", name, len(out) + 1, traffic, posts, f"https://bsky.app{link}" if link.startswith("/") else link,
            str(item.get("startedAt") or ""), str(item.get("description") or ""),
        ))
    return out


def bluesky_hot(http: httpx.Client, tick: Tick = no_tick) -> list[Evidence]:
    from lectern import bluesky

    try:
        return parse_bluesky(social.get_json(http, f"{bluesky.PUBLIC}/app.bsky.unspecced.getTrends", {"limit": "20"}, tick))
    except httpx.HTTPStatusError:  # unspecced: the older call, then
        return parse_bluesky(social.get_json(http, f"{bluesky.PUBLIC}/app.bsky.unspecced.getTrendingTopics", {"limit": "20"}, tick))


# -- hot now: headlines ----------------------------------------------------------

# Capitalised words in a row: "Jensen Huang", "European Central Bank".
_NAME = re.compile(r"(?:[A-Z][\w'’&.-]*[\w])(?:\s+(?:of|de|von|van|der|la|le|du|del|da)?\s*[A-Z][\w'’&.-]*[\w])*")
_STOP = set(re.findall(r"\w+", """
a an the and or but of in on at to for from by with as is are was were be been it its this that these those
how why what when where who which whose i you we they he she my your our their his her new show ask tell hn launch
after before over under into about not no yes can will may says said more most best top first last now just
"""))
MIN_HEADLINES = 2


def rising_names(titles: list[tuple[str, str, str]]) -> list[Evidence]:
    """Names found in two titles or more: (title, url, publisher) in, most frequent first."""
    seen: dict[str, tuple[str, list[News]]] = {}
    for title, url, publisher in titles:
        found: set[str] = set()
        for match in _NAME.finditer(title):
            words = match.group(0).split()
            while words and words[0].lower() in _STOP:
                words.pop(0)
            while words and words[-1].lower() in _STOP:
                words.pop()
            name = " ".join(words)
            key = normalise(name)
            if len(key) < 3 or key in found or all(word in _STOP for word in key.split()):
                continue
            found.add(key)
            entry = seen.setdefault(key, (name, []))
            entry[1].append(News(title, url, publisher))
    rising = sorted(((name, news) for name, news in seen.values() if len(news) >= MIN_HEADLINES), key=lambda pair: -len(pair[1]))
    return [
        Evidence("headlines", name, index, f"in {len(news)} headlines", len(news), news[0].url, news=news[:8])
        for index, (name, news) in enumerate(rising, 1)
    ]


def headlines_hot(http: httpx.Client, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None) -> list[Evidence]:
    from lectern import frontpages, news

    titles: list[tuple[str, str, str]] = []
    try:
        for book in news.search(http, "", tick):
            first = book.summary.split("\n", 1)[0]
            titles.append((book.title, first if first.startswith(("http://", "https://")) else book.url, "Hacker News"))
    except (httpx.HTTPError, ValueError) as exc:
        warn(f"Hacker News: {net.describe(exc)}")
    for book in frontpages.search("", tick, warn):
        titles.append((book.title, book.url, book.authors))
    now = datetime.now(UTC).isoformat()
    return [replace(item, when=now) for item in rising_names(titles)]


# -- hot now: together -------------------------------------------------------------

DEADLINE = 20.0  # seconds before the topics are shown without the slow sources


def _get(http: httpx.Client, url: str, params=None, tick: Tick = no_tick, gap: float = social.DEFAULT_GAP) -> httpx.Response:
    social.pace(httpx.URL(url).host, tick, gap)
    return remote.get(http, url, params, tick, MAX_SEARCH_WAIT)


def _hot_source(source: str, geo: str, language: str, tick: Tick, warn: Callable[[str], None], fresh: bool = False) -> list[Evidence]:
    """One source's evidence, kept on disk for a few minutes."""
    instance = settings.instance

    def load() -> list[Evidence]:
        with net.client() as http:
            if source == "google":
                return google_hot(http, geo, tick)
            if source == "wikipedia":
                return wikipedia_hot(http, language, tick)
            if source == "mastodon":
                return mastodon_hot(http, instance, tick)
            if source == "bsky":
                return bluesky_hot(http, tick)
            if source == "headlines":
                return headlines_hot(http, tick, warn)
        raise ValueError(f"unknown source {source!r}")

    where = {"google": geo, "wikipedia": language, "mastodon": instance}.get(source, "")
    return _kept(f"hot-{source}-{where}", HOT_SECONDS, load, asdict, _evidence_from, fresh)


def hot(
    geo: str = "",
    language: str = "en",
    tick: Tick = no_tick,
    warn: Callable[[str], None] = lambda message: None,
    partial: Callable[[list[Topic]], None] | None = None,
    deadline: float | None = DEADLINE,
    fresh: bool = False,
) -> list[Topic]:
    """What is hot now in a country (``geo``, such as "CH") and a wiki language, ranked.

    Blocking. Each enabled source is asked at once; one that fails is told to
    ``warn`` and left out, one late by ``deadline`` seconds is left out
    quietly. ``partial`` hears of the topics so far as sources answer;
    ``fresh`` asks again what was asked a few minutes ago.
    """
    geo = parse_geo(geo) or settings.country
    wanted = [source for source in HOT_SOURCES if settings.on(source)]
    if not wanted:
        return []
    prune()
    messages: list[str] = []
    evidence: list[Evidence] = []
    pool = ThreadPoolExecutor(len(wanted))
    try:
        futures: dict[Future, str] = {
            pool.submit(_hot_source, source, geo, language, tick, messages.append, fresh): source for source in wanted
        }
        pending = set(futures)
        until = time.monotonic() + deadline if deadline else None
        while pending:
            tick()
            if until is not None and time.monotonic() > until:
                break
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in done:
                try:
                    evidence += future.result()
                except net.Cancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 - one source must not sink the others
                    messages.append(f"{NAMES[futures[future]]}: {_describe(exc)}")
            if done and pending and partial is not None:
                partial(merge(list(evidence)))
        tick()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    for message in dict.fromkeys(messages):
        warn(message)
    return merge(evidence)


def _describe(exc: Exception) -> str:
    return str(exc) if isinstance(exc, (ValueError, LookupError, NotAvailable)) else net.describe(exc)


# -- word history ----------------------------------------------------------------


@dataclass
class Series:
    """How often a term was seen by one source over time."""

    source: str  # a key of NAMES
    label: str  # "Wikipedia de · Nina Chuba"
    unit: str  # "views/day"
    points: list[tuple[datetime, float]] = field(default_factory=list)
    ratio: float | None = None  # the spike: the last value over the usual ones
    url: str = ""
    note: str = ""  # said instead of, or beside, the line
    failed: bool = False

    @property
    def values(self) -> list[float]:
        return [value for _, value in self.points]

    @property
    def last(self) -> float | None:
        return self.points[-1][1] if self.points else None


class NotAvailable(Exception):
    """A source that cannot be asked (yet)."""


SPANS = {"1d": 1, "7d": 7, "30d": 30, "1y": 365, "5y": 5 * 365, "all": None}
DAILY_SPANS = ("1d", "7d", "30d", "1y")
MIN_DAYS_SHOWN = 7  # a daily line shows a week at least

# Provider(http, term, span, language, geo, tick): the series of one source.
Provider = Callable[[httpx.Client, str, str, str, str, Tick], list[Series]]


def _since(span: str, now: datetime) -> datetime | None:
    days = SPANS[span]
    return None if days is None else now - timedelta(days=days)


def _clip(points: list[tuple[datetime, float]], start: datetime | None) -> list[tuple[datetime, float]]:
    return points if start is None else [point for point in points if point[0] >= start]


# Wikipedia's page views


FIRST_VIEWS = date(2015, 7, 1)  # the pageviews API begins here


def parse_pageviews(data: dict) -> list[tuple[datetime, float]]:
    """(day or month, views) from the per-article endpoint."""
    out = []
    for item in data.get("items") or []:
        stamp = str(item.get("timestamp") or "")
        try:
            moment = datetime.strptime(stamp[:8], "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            continue
        out.append((moment, float(item.get("views") or 0)))
    return out


ARTICLE_SECONDS = 7 * 86400.0  # how long the article a term finds is remembered
WIKI_GAP = 1.0  # seconds between searches of a wiki: Wikimedia answers 429 to clients in a hurry


def resolve_article(term: str, language: str, tick: Tick = no_tick) -> str:
    """The Wikipedia article a term finds (its own title first), or ""."""
    from lectern import sources

    def load() -> list[str]:
        social.pace(f"{language}.wikipedia.org", tick, WIKI_GAP)
        books = sources.search("wikipedia", term, language, tick)
        wanted = normalise(term)
        chosen = next((book for book in books if normalise(book.title) == wanted), books[0] if books else None)
        return [chosen.title] if chosen else []

    found = _kept(f"article-{language}-{term}", ARTICLE_SECONDS, load, lambda title: {"title": title}, lambda data: data["title"])
    return found[0] if found else ""


def pageviews(http: httpx.Client, language: str, article: str, span: str, tick: Tick = no_tick, now: datetime | None = None) -> Series:
    """The views of one article over a span: daily up to a year, monthly beyond."""
    now = now or datetime.now(UTC)
    daily = span in DAILY_SPANS
    days = SPANS[span]
    end = now.date()
    if daily:
        start = end - timedelta(days=max(days or 0, BASELINE + 2))
    else:
        start = max(FIRST_VIEWS, end - timedelta(days=days) if days else FIRST_VIEWS).replace(day=1)
        end = end.replace(day=1) - timedelta(1)  # whole months: this one is not over
    url = (
        f"{WIKIMEDIA}/per-article/{language}.wikipedia/all-access/user/{quote(article.replace(' ', '_'), safe='')}/"
        f"{'daily' if daily else 'monthly'}/{start:%Y%m%d}/{end:%Y%m%d}"
    )
    label = f"Wikipedia {language} · {article}"
    unit = "views/day" if daily else "views/month"
    try:
        points = parse_pageviews(_get(http, url, None, tick, gap=0.5).json())
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
        points = []
    if not points:
        return Series("wikipedia", label, unit, [], url=_article_url(language, article), note="no views recorded")
    ratio = spike_ratio([value for _, value in points])
    shown = _clip(points, now - timedelta(days=max(days or 0, MIN_DAYS_SHOWN))) if daily else points
    return Series("wikipedia", label, unit, shown, ratio, _article_url(language, article))


def wikipedia_views(http: httpx.Client, term: str, span: str, language: str, geo: str, tick: Tick = no_tick) -> list[Series]:
    """The views of the article the term finds, in the wiki language and in English."""
    out = []
    for wiki in dict.fromkeys([language, "en"]):
        article = resolve_article(term, wiki, tick)
        if article:
            out.append(pageviews(http, wiki, article, span, tick))
    if not out:
        raise LookupError("no article found")
    return out


# GDELT: news volume

GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
GDELT_GAP = 6.0  # GDELT asks for one request in five seconds
GDELT_FIRST = datetime(2017, 1, 1, tzinfo=UTC)  # how far back its timelines go


def parse_gdelt(data: dict) -> tuple[list[tuple[datetime, float]], str]:
    """(moment, articles) of a timelinevolraw answer, and its resolution ("day", "hour"…)."""
    timeline = data.get("timeline") or []
    points = []
    for entry in (timeline[0].get("data") or []) if timeline else []:
        try:
            moment = datetime.strptime(str(entry.get("date")), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        except ValueError:
            continue
        points.append((moment, float(entry.get("value") or 0)))
    resolution = str((data.get("query_details") or {}).get("date_resolution") or "")
    return points, resolution


def gdelt_query(term: str) -> str:
    term = " ".join(term.replace('"', " ").split())
    return f'"{term}"' if " " in term else term


def gdelt_volume(http: httpx.Client, term: str, span: str, language: str, geo: str, tick: Tick = no_tick) -> list[Series]:
    """How many news articles GDELT found with the term, over the span."""
    now = datetime.now(UTC)
    params = {"query": gdelt_query(term), "mode": "timelinevolraw", "format": "json"}
    if span in DAILY_SPANS:
        params["timespan"] = span
    else:
        start = max(GDELT_FIRST, _since(span, now) or GDELT_FIRST)
        params |= {"startdatetime": f"{start:%Y%m%d%H%M%S}", "enddatetime": f"{now:%Y%m%d%H%M%S}"}
    response = _get(http, GDELT, params, tick, gap=GDELT_GAP)
    try:
        data = response.json()
    except ValueError as exc:  # its errors come as a line of text
        raise ValueError(" ".join(response.text.split())[:120] or "no answer") from exc
    points, resolution = parse_gdelt(data)
    points = points[:-1]  # the last day (or hour) is still being counted
    url = f"https://api.gdeltproject.org/api/v2/doc/doc?query={quote(params['query'])}&mode=artlist&format=html&sort=datedesc"
    unit = f"articles/{resolution}" if resolution else "articles"
    if not points:
        return [Series("gdelt", "GDELT news", unit, [], url=url, note="no articles found")]
    return [Series("gdelt", "GDELT news", unit, points, spike_ratio([value for _, value in points]), url)]


# Google Books Ngram

NGRAM = "https://books.google.com/ngrams/json"
NGRAM_START = 1800
NGRAM_CORPORA = {"en": "en", "de": "de", "fr": "fr", "es": "es", "it": "it", "ru": "ru", "zh": "zh", "he": "he"}


def parse_ngram(data: list, start: int = NGRAM_START) -> list[tuple[datetime, float]]:
    """(year, occurrences per million words) of the first ngram of an answer."""
    if not isinstance(data, list) or not data:
        return []
    series = data[0].get("timeseries") or []
    return [(datetime(start + index, 1, 1, tzinfo=UTC), float(value) * 1e6) for index, value in enumerate(series)]


def ngram_frequency(http: httpx.Client, term: str, span: str, language: str, geo: str, tick: Tick = no_tick) -> list[Series]:
    """How often the term is printed in books, yearly; the corpus ends some years ago."""
    corpus = NGRAM_CORPORA.get(language, "en")
    label = f"Google Books ({corpus})"
    url = f"https://books.google.com/ngrams/graph?content={quote(term)}&corpus={corpus}&smoothing=3"
    if span in DAILY_SPANS:
        return [Series("ngram", label, "per million words", [], url=url, note="yearly only: see 5y or all")]
    params = {
        "content": term, "year_start": str(NGRAM_START), "year_end": str(datetime.now(UTC).year),
        "corpus": corpus, "smoothing": "3",
    }
    points = parse_ngram(_get(http, NGRAM, params, tick).json())
    if not any(value for _, value in points):
        return [Series("ngram", label, "per million words", [], url=url, note="not found in books (it is case-sensitive)")]
    while points and not points[-1][1]:  # the years not counted yet
        points.pop()
    shown = points[-5:] if span == "5y" else points
    return [Series("ngram", label, "per million words", shown, spike_ratio([value for _, value in points]), url)]


# Google Trends: interest over time


def google_interest(http: httpx.Client, term: str, span: str, language: str, geo: str, tick: Tick = no_tick) -> list[Series]:
    """Interest over time from Google Trends: waiting for its official API (in alpha,
    by invitation). A provider of the same shape can take this place."""
    raise NotAvailable("not available: the official API is in alpha")


PROVIDERS: dict[str, Provider] = {
    "wikipedia": wikipedia_views, "gdelt": gdelt_volume, "ngram": ngram_frequency, "google": google_interest,
}


def history_of(source: str, term: str, span: str, language: str, geo: str = "", tick: Tick = no_tick, fresh: bool = False) -> list[Series]:
    """One source's series, kept on disk for a while; a failure is a series that says why."""
    try:
        with net.client() as http:
            return _kept(
                f"history-{source}-{span}-{language}-{geo}-{term}",
                HISTORY_SECONDS.get(span, HISTORY_DEFAULT_SECONDS),
                lambda: PROVIDERS[source](http, term, span, language, geo, tick),
                _series_dump, _series_from, fresh,
            )
    except net.Cancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - said in its row
        return [Series(source, NAMES[source], "", [], note=_describe(exc), failed=True)]


def history(
    term: str,
    span: str = "30d",
    language: str = "en",
    geo: str = "",
    tick: Tick = no_tick,
    partial: Callable[[list[Series]], None] | None = None,
    fresh: bool = False,
) -> list[Series]:
    """The history of a term over a span (a key of SPANS) from each enabled source.

    Blocking; the sources are asked at once and ``partial`` hears of the series
    so far as they come. A source that fails gives a series with a note.
    """
    if span not in SPANS:
        raise ValueError(f"unknown span {span!r}")
    term = " ".join(term.split())
    wanted = [source for source in HISTORY_SOURCES if settings.on(source)]
    if not term or not wanted:
        return []
    geo = parse_geo(geo) or settings.country
    found: dict[str, list[Series]] = {}
    pool = ThreadPoolExecutor(len(wanted))
    try:
        futures = {pool.submit(history_of, source, term, span, language, geo, tick, fresh): source for source in wanted}
        pending = set(futures)
        while pending:
            tick()
            done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            for future in done:
                found[futures[future]] = future.result()
            if done and pending and partial is not None:
                partial([series for source in wanted for series in found.get(source, [])])
        tick()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return [series for source in wanted for series in found.get(source, [])]


# -- spikes, for the Feed ------------------------------------------------------------

SPIKE_UNITS = {"wikipedia": "Wikipedia views", "gdelt": "news articles"}


@dataclass(frozen=True)
class Spike:
    term: str
    source: str
    ratio: float  # the last value over the usual ones (math.inf: from nothing)
    value: float
    url: str = ""
    day: str = ""  # ISO date of the value

    def __str__(self) -> str:
        today = datetime.now(UTC).date()
        when = {today.isoformat(): "today", (today - timedelta(1)).isoformat(): "yesterday"}.get(self.day, f"on {self.day}" if self.day else "")
        how = "out of nowhere" if math.isinf(self.ratio) else f"{ratio_text(self.ratio)} usual"
        return " ".join(filter(None, [f"{self.term}: {how} {SPIKE_UNITS.get(self.source, NAMES.get(self.source, self.source))}", when]))


def spikes(
    terms: list[str],
    language: str = "en",
    tick: Tick = no_tick,
    sources: tuple[str, ...] = ("wikipedia",),
    min_ratio: float = 0.0,
    warn: Callable[[str], None] = lambda message: None,
) -> list[Spike]:
    """How far above the usual each term is today, highest first.

    Wikipedia's daily views of the term's article (in ``language``) by
    default; "gdelt" adds news volume (slow: one request in five seconds).
    Terms without an article or a usual level are left out.
    """
    out: list[Spike] = []
    for term in dict.fromkeys(" ".join(term.split()) for term in terms if term.strip()):
        for source in sources:
            tick()
            try:
                if source == "wikipedia":
                    article = resolve_article(term, language, tick)
                    if not article:
                        continue
                    with net.client() as http:
                        found = [pageviews(http, language, article, "30d", tick)]
                else:
                    found = history_of(source, term, "30d", language, "", tick)
            except net.Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - one term must not sink the others
                warn(f"{term}: {_describe(exc)}")
                continue
            for series in found:
                if series.ratio is None or not series.points or series.ratio < min_ratio:
                    continue
                moment, value = series.points[-1]
                out.append(Spike(term, source, series.ratio, value, series.url, moment.date().isoformat()))
    return sorted(out, key=lambda spike: -spike.ratio)
