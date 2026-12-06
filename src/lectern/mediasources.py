"""The sources of the 🎵 Music & video tab, one function each, all read-only.

    💿 Archive audio    archive.org's advancedsearch, mediatype audio and etree: LibriVox, live music
    📼 Archive films    the same, mediatype movies
    🔊 Openverse audio  api.openverse.org/v1/audio (anonymous, rate-limited)
    🎼 Commons media    the MediaWiki API of Wikimedia Commons, filetype:audio|video
    📺 PeerTube         SepiaSearch, the federated index of PeerTube's instances
    🎧 Podcasts         the iTunes Search API; a show opens as the episodes of its feed
    🎬 YouTube          yt-dlp's ytsearch, only when yt-dlp is on the PATH

A result is a Book that plays (see media.of_book). The Archive's are the
Archive's own items, played as albums. The others carry what plays in their
key, the address first, then the page it is described on after a space, and
in their bookshelves whether they are audio, video or a podcast's show.
"""

from __future__ import annotations

import json
import random as chance
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx

from lectern import documents, feeds, media, net, social
from lectern import query as queries
from lectern.catalog import Book
from lectern.images import clean_url, licence_from_url, number, plain
from lectern.imagesources import COMMONS_API, WIKI_GAP, openverse_licence
from lectern.media import Track
from lectern.player import clock
from lectern.query import Query
from lectern.remote import MAX_SEARCH_WAIT, Tick, make_book, no_tick

Warn = Callable[[str], None]
Labelled = list[tuple[Book, str]]

CATEGORY = "media"
IA_AUDIO, IA_VIDEO, OPENVERSE, COMMONS = "iaaudio", "iavideo", "ovaudio", "commonsav"
PEERTUBE, PODCASTS, YOUTUBE = "peertube", "podcasts", "youtube"
# Every source of the tab but YouTube, which joins it when yt-dlp is found (see configure).
NAMES = {
    IA_AUDIO: "Internet Archive audio", IA_VIDEO: "Internet Archive films", OPENVERSE: "Openverse audio",
    COMMONS: "Wikimedia Commons media", PEERTUBE: "PeerTube", PODCASTS: "Podcasts",
}
YOUTUBE_NAME = "YouTube"
SOURCES = (*NAMES, YOUTUBE)
# The filters each understands (see query.unsupported); exclusion is done here where a site cannot.
SUPPORTED = {
    IA_AUDIO: ("dates", "lang", "sort", "fields", "exclusion"),
    IA_VIDEO: ("dates", "lang", "sort", "fields", "exclusion"),
    OPENVERSE: ("exclusion",),
    COMMONS: ("sort", "fields", "exclusion"),
    PEERTUBE: ("dates", "lang", "sort", "exclusion"),
    PODCASTS: ("dates", "sort", "exclusion"),
}
YOUTUBE_SUPPORTED = ("sort", "exclusion")
# The sources that in:audio, in:music and in:video (or kind:) keep.
AUDIO_SOURCES = (IA_AUDIO, OPENVERSE, COMMONS, PODCASTS)
MUSIC_SOURCES = (IA_AUDIO, OPENVERSE, COMMONS)
VIDEO_SOURCES = (IA_VIDEO, COMMONS, PEERTUBE, YOUTUBE)
# What a result is, in its bookshelves.
AUDIO, VIDEO, SHOW = "audio", "video", "podcast"

PER_SOURCE = 24  # results asked of each source
MAX_EPISODES = 200
YOUTUBE_COUNT = 15
YTDLP_TIMEOUT = 30.0  # seconds yt-dlp may take for a search

ARCHIVE_SEARCH = "https://archive.org/advancedsearch.php"
ARCHIVE_FIELDS = (
    "identifier", "title", "creator", "language", "date", "subject", "description", "mediatype", "downloads", "licenseurl", "runtime",
)
# The start page keeps to collections people look after: LibriVox, live music, old radio, 78s, netlabels; films.
ARCHIVE_CHOSEN = {
    "audio": "collection:(librivoxaudio OR etree OR oldtimeradio OR georgeblood OR netlabels OR audio_music)",
    "video": "collection:(feature_films OR silent_films OR prelinger OR classic_tv OR animationandcartoons OR film_noir)",
}
OPENVERSE_AUDIO = "https://api.openverse.org/v1/audio/"
SEPIASEARCH = "https://sepiasearch.org/api/v1/search/videos"
ITUNES_SEARCH = "https://itunes.apple.com/search"
ITUNES_LOOKUP = "https://itunes.apple.com/lookup"
TOP_PODCASTS = (
    "https://rss.applemarketingtools.com/api/v2/us/podcasts/top/25/podcasts.json",  # Apple's chart of shows
    "https://itunes.apple.com/us/rss/toppodcasts/limit=25/json",  # its older feed, for when the first is down
)
_COMMONS_META = "ImageDescription|Artist|LicenseShortName|LicenseUrl|DateTimeOriginal|ObjectName"
_UNPLAYABLE = ("audio/midi", "audio/x-midi")  # MIDI needs a synthesizer mpv does not have
_URL = re.compile(r"https?://\S+")


def _quiet(message: str) -> None:
    pass


def handles(source: str) -> bool:
    return source in SOURCES


# -- what a result plays ---------------------------------------------------------


def media_key(play: str, page: str = "") -> str:
    """A result's key: the address it plays, then the page it is described on (URLs hold no spaces)."""
    play, page = play.strip().replace(" ", "%20"), page.strip().replace(" ", "%20")
    return f"{play} {page}" if page and page != play else play


def addresses(key: str) -> tuple[str, str]:
    """(what plays, its page) of a result's key."""
    play, _, page = key.partition(" ")
    return play, page or play


def web_url(key: str) -> str:
    return addresses(key)[1]


def track_of(book: Book) -> Track | None:
    """What a result plays; None for a podcast's show, which lists its episodes instead."""
    if book.bookshelves == SHOW:
        return None
    play = addresses(book.key)[0]
    if not play.startswith(("http://", "https://")):
        return None
    return Track(play, book.title, book.bookshelves == VIDEO, web=book.source in (PEERTUBE, YOUTUBE))


def listing(book: Book) -> str | None:
    """The search that lists what a result holds: a podcast's episodes, by its feed's address."""
    if book.source == PODCASTS and book.bookshelves == SHOW:
        return addresses(book.key)[0]
    return None


def feed_in(text: str) -> str:
    """The address in a search, such as the feed of a podcast listed: "in:podcast https://…"."""
    match = _URL.search(text)
    return match.group().rstrip(".,;)") if match else ""


def text_of(book: Book) -> str:
    """What is known of a result, as a short text: it plays rather than reads."""
    play, page = addresses(book.key)
    head = [book.title, book.authors, " · ".join(part for part in (book.subjects, book.issued) if part)]
    parts = ["\n".join(line for line in head if line)]
    if book.summary:
        parts.append(book.summary)
    parts.append(f"Plays: {play}" + (f"\nPage: {page}" if page != play else ""))
    return "\n\n".join(parts) + "\n"


def _length(seconds) -> str:
    value = number(seconds)
    return clock(value) if value else ""


def _count(value, noun: str) -> str:
    amount = number(value)
    return f"{amount:,} {noun}{'' if amount == 1 else 's'}" if amount else ""


def _facts(*parts: str) -> str:
    return " · ".join(part for part in parts if part)


def _of_kind(books: list[Book], kind: str) -> list[Book]:
    """Those that kind:audio or kind:video keep (Commons has both)."""
    if kind == AUDIO:
        return [book for book in books if book.bookshelves not in (VIDEO, "movies")]
    if kind == VIDEO:
        return [book for book in books if book.bookshelves in (VIDEO, "movies")]
    return books


def _without(books: list[Book], query: Query) -> list[Book]:
    """The results without those that have a word the search excludes."""
    unwanted = [word.lower() for term in query.negative for word in term.words]
    if not unwanted:
        return books
    return [book for book in books if not any(word in f"{book.title} {book.authors} {book.subjects}".lower() for word in unwanted)]


# -- searching --------------------------------------------------------------------


def search(http: httpx.Client, source: str, query: Query, tick: Tick = no_tick, warn: Warn = _quiet) -> list[Book]:
    """Results of ``source``; without words, what it features (a podcast's feed: its episodes). Blocking."""
    if source == PODCASTS and feed_in(query.raw):
        return episodes(http, feed_in(query.raw), query, tick)
    filtered = query.dated or query.language or query.sort != "relevance"
    if not query.words and not (source in (IA_AUDIO, IA_VIDEO) and filtered):
        return _of_kind([book for book, _ in featured(http, source, tick, warn)], query.kind)
    if source == YOUTUBE:
        found = youtube_search(query, tick)
    else:
        found = _SEARCH[source](http, query, tick)
    return _without(found, query)


def featured(http: httpx.Client, source: str, tick: Tick = no_tick, warn: Warn = _quiet) -> Labelled:
    """What a source shows before a search, each with why; kept a few minutes (r forgets it)."""
    load = _FEATURED.get(source)
    if load is None:  # YouTube: only what is searched for
        return []
    return social.cached((CATEGORY, source), lambda: load(http, tick))


RANDOM_WORDS = (
    "jazz", "rain", "piano", "birds", "ocean", "lecture", "folk", "guitar", "space", "city", "night", "train",
    "choir", "storm", "dance", "history", "poetry", "blues", "violin", "forest", "radio drama", "organ", "harbour",
)


def random(http: httpx.Client, source: str, count: int = 10, tick: Tick = no_tick, warn: Warn = _quiet) -> list[Book]:
    """A few results of a random word."""
    found = search(http, source, queries.parse(chance.choice(RANDOM_WORDS)), tick, warn)
    return chance.sample(found, min(count, len(found)))


# -- the Internet Archive ---------------------------------------------------------


def archive_book(doc: dict) -> Book:
    """An Archive item of a search, as the Archive's own (so that it plays as an album)."""
    from lectern import sources

    joined = sources._joined
    facts = _facts(
        _duration(joined(doc.get("runtime"))) or joined(doc.get("runtime")), _count(doc.get("downloads"), "download"),
        licence_from_url(joined(doc.get("licenseurl"))), joined(doc.get("subject")),
    )
    return make_book(
        sources.ARCHIVE, doc["identifier"], joined(doc.get("title")) or doc["identifier"],
        authors=joined(doc.get("creator")), language=joined(doc.get("language")), subjects=facts,
        issued=joined(doc.get("date"))[:10], summary=documents.fragment_text(joined(doc.get("description")))[:4000],
        bookshelves=sources._playing(doc.get("mediatype")),
    )


def archive_search(
    http: httpx.Client, query: Query, kind: str, tick: Tick = no_tick, order: str = "", within: str = "",
) -> list[Book]:
    """Recordings (kind "audio") or films ("video") of the Archive, downloadable ones only; ``within`` narrows further."""
    from lectern import sources

    query = replace(query, kind=kind)
    order = order or {"new": "date desc", "old": "date asc", "title": "titleSorter asc"}.get(query.sort, "downloads desc")
    wanted = sources.archive_query(query) + (f" AND {within}" if within else "")
    params = [("q", wanted)] + [("fl[]", name) for name in ARCHIVE_FIELDS]
    params += [("sort[]", order), ("rows", str(PER_SOURCE)), ("output", "json")]
    data = social.get_json(http, ARCHIVE_SEARCH, params, tick, max_wait=MAX_SEARCH_WAIT)
    books = [archive_book(doc) for doc in data.get("response", {}).get("docs", []) if doc.get("identifier")]
    return sources._rank_archive(books, query) if query.sort == "relevance" and query.words else books


def _archive_week(kind: str) -> Callable[[httpx.Client, Tick], Labelled]:
    def load(http: httpx.Client, tick: Tick) -> Labelled:
        found = archive_search(http, queries.parse(""), kind, tick, order="week desc", within=ARCHIVE_CHOSEN[kind])
        return [(book, "most downloaded this week") for book in found]

    return load


# -- Openverse --------------------------------------------------------------------


def openverse_item(item: dict) -> Book | None:
    if item.get("mature") or not str(item.get("url") or "").startswith(("http://", "https://")):
        return None
    licence, _ = openverse_licence(item)
    provider = item.get("source") or item.get("provider") or ""
    tags = ", ".join(str(tag.get("name")) for tag in item.get("tags") or [] if isinstance(tag, dict) and tag.get("name"))
    notes = [str(item.get("attribution") or ""), f"Tags: {tags[:300]}" if tags else ""]
    return make_book(
        OPENVERSE, media_key(clean_url(item["url"]), clean_url(item.get("foreign_landing_url") or "")),
        plain(item.get("title") or "untitled", 200), authors=plain(item.get("creator") or "", 120),
        subjects=_facts(_length(number(item.get("duration")) / 1000), licence, f"via {provider}" if provider else ""),
        summary="\n\n".join(note for note in notes if note), bookshelves=AUDIO,
    )


def _openverse(http: httpx.Client, params: dict, tick: Tick) -> list[Book]:
    data = social.get_json(http, OPENVERSE_AUDIO, {"page_size": "20", "mature": "false", **params}, tick, max_wait=MAX_SEARCH_WAIT)
    return [found for item in data.get("results", []) if (found := openverse_item(item))]


def openverse_search(http: httpx.Client, query: Query, tick: Tick = no_tick) -> list[Book]:
    return _openverse(http, {"q": " ".join(query.words)}, tick)


def openverse_music(http: httpx.Client, tick: Tick = no_tick) -> Labelled:
    return [(book, "open music") for book in _openverse(http, {"category": "music"}, tick)]


# -- Wikimedia Commons ------------------------------------------------------------


def _commons_params(**extra: str) -> dict:
    return {
        "action": "query", "format": "json", "formatversion": "2", "prop": "imageinfo",
        "iiprop": "url|mime|size|mediatype|extmetadata", "iiextmetadatafilter": _COMMONS_META, **extra,
    }


def commons_page(page: dict) -> Book | None:
    """A sound or a film of a File page with its imageinfo."""
    info = (page.get("imageinfo") or [{}])[0]
    kind = str(info.get("mediatype", "")).lower()
    url = clean_url(info.get("url", ""))
    if kind not in (AUDIO, VIDEO) or not url or str(info.get("mime", "")) in _UNPLAYABLE:
        return None
    meta = info.get("extmetadata") or {}

    def value(name: str, limit: int = 0) -> str:
        return plain(str((meta.get(name) or {}).get("value", "")), limit)

    name = page.get("title", "").removeprefix("File:")
    licence = value("LicenseShortName")
    return make_book(
        COMMONS, media_key(url, clean_url(info.get("descriptionurl", ""))),
        value("ObjectName", 200) or re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name), authors=value("Artist", 120),
        subjects=_facts(_length(info.get("duration")), licence), issued=value("DateTimeOriginal")[:10],
        summary=value("ImageDescription", 1200), bookshelves=kind,
    )


def _commons_pages(data: dict) -> list[Book]:
    if "error" in data:
        raise RuntimeError(data["error"].get("info", "Commons refused the search"))
    pages = sorted(data.get("query", {}).get("pages", []), key=lambda page: page.get("index", 0))
    return [found for page in pages if (found := commons_page(page))]


def commons_search(http: httpx.Client, query: Query, tick: Tick = no_tick, filetype: str = "") -> list[Book]:
    from lectern import sources

    filetype = filetype or {"audio": "audio", "music": "audio", "video": "video"}.get(query.kind, "audio|video")
    params = _commons_params(
        generator="search", gsrsearch=f"{sources._wiki_query(query)} filetype:{filetype}".strip(), gsrnamespace="6",
        gsrlimit=str(PER_SOURCE),
    )
    if query.sort in ("new", "old"):
        params["gsrsort"] = f"create_timestamp_{'desc' if query.sort == 'new' else 'asc'}"
    return _commons_pages(social.get_json(http, COMMONS_API, params, tick, WIKI_GAP, max_wait=MAX_SEARCH_WAIT))


def commons_featured(http: httpx.Client, tick: Tick = no_tick) -> Labelled:
    """The newest sounds and films with an assessment: featured, quality or valued."""
    from lectern.starts import _interleave

    lists = []
    for filetype in (AUDIO, VIDEO):
        params = _commons_params(
            generator="search", gsrsearch=f"hastemplate:Assessments filetype:{filetype}", gsrnamespace="6",
            gsrlimit="12", gsrsort="create_timestamp_desc",
        )
        found = _commons_pages(social.get_json(http, COMMONS_API, params, tick, WIKI_GAP, max_wait=MAX_SEARCH_WAIT))
        lists.append([(book, "featured or quality") for book in found])
    return _interleave(lists, PER_SOURCE)


# -- PeerTube ---------------------------------------------------------------------


def peertube_video(video: dict) -> Book | None:
    url = str(video.get("url") or "")
    if video.get("nsfw") or not url.startswith("https://"):
        return None
    owner = video.get("channel") or video.get("account") or {}
    host = owner.get("host") or urlsplit(url).hostname or ""
    who = owner.get("displayName") or owner.get("name") or ""
    licence = (video.get("licence") or {}).get("label") or ""
    category = (video.get("category") or {}).get("label") or ""
    return make_book(
        PEERTUBE, url, plain(video.get("name") or url, 300), authors=f"{who} @ {host}" if who else host,
        subjects=_facts(
            "live" if video.get("isLive") else _length(video.get("duration")), _count(video.get("views"), "view"),
            licence if licence != "Unknown" else "", category if category != "Unknown" else "",
        ),
        issued=str(video.get("publishedAt") or "")[:10], language=str((video.get("language") or {}).get("id") or ""),
        summary=str(video.get("description") or "")[:4000], bookshelves=VIDEO,
    )


def _sepia(http: httpx.Client, params: dict, tick: Tick) -> list[Book]:
    data = social.get_json(http, SEPIASEARCH, {"count": str(PER_SOURCE), "nsfw": "false", **params}, tick, max_wait=MAX_SEARCH_WAIT)
    return [found for video in data.get("data", []) if (found := peertube_video(video))]


def peertube_search(http: httpx.Client, query: Query, tick: Tick = no_tick) -> list[Book]:
    params = {"search": " ".join(query.words), "sort": {"new": "-publishedAt", "old": "publishedAt"}.get(query.sort, "-match")}
    if query.after:
        params["startDate"] = f"{query.after.isoformat()}T00:00:00Z"
    if query.before:
        params["endDate"] = f"{query.before.isoformat()}T23:59:59Z"
    if query.language:
        params["languageOneOf"] = query.language
    return _sepia(http, params, tick)


def peertube_week(http: httpx.Client, tick: Tick = no_tick, today: datetime | None = None) -> Labelled:
    since = (today or datetime.now(UTC)) - timedelta(days=7)
    found = _sepia(http, {"sort": "-views", "isLive": "false", "startDate": since.strftime("%Y-%m-%dT00:00:00Z")}, tick)
    return [(book, "most viewed this week") for book in found]


# -- podcasts ---------------------------------------------------------------------


def podcast_show(item: dict) -> Book | None:
    """A show of the iTunes directory: its feed (to list its episodes) and its page."""
    feed = str(item.get("feedUrl") or "")
    if not feed.startswith(("http://", "https://")):
        return None
    return make_book(
        PODCASTS, media_key(feed, clean_url(item.get("collectionViewUrl") or "")),
        item.get("collectionName") or item.get("trackName") or feed, authors=item.get("artistName") or "",
        subjects=_facts(item.get("primaryGenreName") or "", _count(item.get("trackCount"), "episode")),
        issued=str(item.get("releaseDate") or "")[:10], summary="A podcast: enter lists its episodes, newest first.",
        bookshelves=SHOW,
    )


def podcast_search(http: httpx.Client, query: Query, tick: Tick = no_tick) -> list[Book]:
    data = social.get_json(
        http, ITUNES_SEARCH, {"media": "podcast", "entity": "podcast", "term": " ".join(query.words), "limit": "25"}, tick,
        max_wait=MAX_SEARCH_WAIT,
    )
    shows = [found for item in data.get("results", []) if (found := podcast_show(item))]
    return _dated(shows, query)


def chart_ids(data: dict) -> list[str]:
    """The shows of either of Apple's charts, by their iTunes ids."""
    feed = data.get("feed") or {}
    entries = feed.get("results") or feed.get("entry") or []
    ids = []
    for entry in entries if isinstance(entries, list) else [entries]:
        value = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(value, dict):  # the older feed: {"attributes": {"im:id": "…"}}
            value = (value.get("attributes") or {}).get("im:id")
        if str(value or "").isdigit():
            ids.append(str(value))
    return ids


def top_podcasts(http: httpx.Client, tick: Tick = no_tick) -> Labelled:
    """Apple's chart of shows, with their feeds looked up (one request for them all)."""
    ids: list[str] = []
    failure: Exception | None = None
    for url in TOP_PODCASTS:
        try:
            ids = chart_ids(social.get_json(http, url, None, tick, max_wait=MAX_SEARCH_WAIT))
        except (httpx.HTTPStatusError, httpx.TransportError, ValueError) as exc:  # down now and then: the other
            failure = exc
            continue
        if ids:
            break
    if not ids:
        if failure is not None:
            raise failure
        return []
    data = social.get_json(http, ITUNES_LOOKUP, {"id": ",".join(ids), "entity": "podcast"}, tick, max_wait=MAX_SEARCH_WAIT)
    shows = {str(item.get("collectionId")): item for item in data.get("results", [])}
    return [(book, "top podcast") for one in ids if one in shows and (book := podcast_show(shows[one]))]


def _duration(value: str) -> str:
    """itunes:duration as h:mm:ss: given in seconds ("3723") or as a clock ("01:02:03")."""
    value = value.strip()
    if value.isdigit():
        return _length(value)
    parts = value.split(":")
    if 2 <= len(parts) <= 3 and all(part.isdigit() for part in parts):
        seconds = 0
        for part in parts:
            seconds = seconds * 60 + int(part)
        return _length(seconds)
    return ""


def durations(data: bytes, base: str) -> dict[str, str]:
    """Each episode's length (itunes:duration), by the address of what it plays."""
    try:
        root = documents.parse_xml(data)
    except ValueError:
        return {}
    out = {}
    for entry in root.iter():
        if documents.local(entry) not in ("item", "entry"):
            continue
        enclosure = feeds.enclosure_of(entry, base)
        length = next(("".join(child.itertext()) for child in entry if documents.local(child) == "duration"), "")
        if enclosure and _duration(length):
            out[enclosure[0]] = _duration(length)
    return out


def episode_books(data: bytes, url: str) -> list[tuple[str, Book]]:
    """The episodes of a podcast's feed that play, as (timestamp, book), in the feed's order."""
    show, items = feeds.parse(data, url)
    lengths = durations(data, url)
    out = []
    for when, item in items:
        enclosure = media.enclosures.get(item.key)
        play, mime, page = (enclosure[0], enclosure[1], item.key) if enclosure else (item.key, "", "")
        kind = media.kind_of_type(mime) or media.kind_of_name(urlsplit(play).path)
        if not kind:  # an item with nothing to play
            continue
        out.append((when, make_book(
            PODCASTS, media_key(play, page), item.title, authors=show, issued=item.issued,
            subjects=_facts(lengths.get(play, ""), "episode"), summary=item.summary, bookshelves=kind,
        )))
    return out


def episodes(http: httpx.Client, feed: str, query: Query, tick: Tick = no_tick) -> list[Book]:
    """The episodes of the podcast at ``feed``, newest first; the rest of the search filters them."""
    document = net.get_document(feed, lambda done, total: tick(), http)
    found = episode_books(document.data, document.url)
    rest = queries.parse(query.raw.replace(feed, " "))
    if rest.sort == "old":
        found.sort(key=lambda item: item[0])
    elif rest.sort == "title":
        found.sort(key=lambda item: item[1].title.lower())
    else:
        found.sort(key=lambda item: item[0], reverse=True)
    books = [book for _, book in found]
    wanted = [word.lower() for word in rest.words]
    books = [book for book in books if all(word in f"{book.title} {book.summary}".lower() for word in wanted)]
    return _dated(_without(books, rest), rest)[:MAX_EPISODES]


def _dated(books: list[Book], query: Query) -> list[Book]:
    """Those dated within the search's dates; sort:new puts the newest first."""
    if query.dated:
        first, last = query.span
        books = [book for book in books if book.issued and first.isoformat() <= book.issued[:10] <= last.isoformat()]
    if query.sort == "new":
        books = sorted(books, key=lambda book: book.issued, reverse=True)
    return books


# -- YouTube, through yt-dlp ------------------------------------------------------

_which: Callable[[str], str | None] = shutil.which  # tests replace these two
_popen: Callable[..., subprocess.Popen] = subprocess.Popen
_VIDEO_ID = re.compile(r"[\w-]{11}")


def ytdlp() -> str | None:
    return _which("yt-dlp")


def run_ytdlp(arguments: list[str], tick: Tick = no_tick, timeout: float = YTDLP_TIMEOUT) -> bytes:
    """yt-dlp's output; it never touches the terminal (no input, its messages go nowhere). Blocking."""
    program = ytdlp()
    if not program:
        raise RuntimeError("YouTube needs yt-dlp on the PATH")
    options: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, "close_fds": True}
    if sys.platform != "win32":
        options["start_new_session"] = True
    process = _popen([program, *arguments], **options)
    until = time.monotonic() + timeout
    try:
        while True:
            try:
                out, _ = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                tick()
                if time.monotonic() > until:
                    raise TimeoutError("yt-dlp took too long") from None
    except BaseException:
        process.kill()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        raise
    if process.returncode and not out:
        raise RuntimeError(f"yt-dlp failed ({process.returncode}); it may need updating")
    return out or b""


def youtube_entries(data: dict) -> list[Book]:
    """The videos of yt-dlp's flat playlist of a search."""
    out = []
    for entry in data.get("entries") or []:
        video = str(entry.get("id") or "") if isinstance(entry, dict) else ""
        if not _VIDEO_ID.fullmatch(video) or entry.get("ie_key", "Youtube") != "Youtube":  # channels and playlists too
            continue
        live = entry.get("live_status") == "is_live"
        out.append(make_book(
            YOUTUBE, f"https://www.youtube.com/watch?v={video}", str(entry.get("title") or video),
            authors=str(entry.get("channel") or entry.get("uploader") or ""),
            subjects=_facts("live" if live else _length(entry.get("duration")), _count(entry.get("view_count"), "view")),
            summary=str(entry.get("description") or "")[:4000], bookshelves=VIDEO,
        ))
    return out


def youtube_search(query: Query, tick: Tick = no_tick) -> list[Book]:
    words = " ".join(("-" if term.negated else "") + (f'"{term.text}"' if term.phrase else term.text) for term in query.terms)
    prefix = "ytsearchdate" if query.sort == "new" else "ytsearch"
    out = run_ytdlp(["--flat-playlist", "-J", "--no-warnings", f"{prefix}{YOUTUBE_COUNT}:{words}"], tick)
    try:
        data = json.loads(out.decode("utf-8", "replace"))
    except ValueError as exc:
        raise RuntimeError("yt-dlp gave no list") from exc
    return youtube_entries(data if isinstance(data, dict) else {})


def configure() -> bool:
    """YouTube joins the tab when yt-dlp is on the PATH, and leaves it when it is not."""
    found = bool(ytdlp())
    register_youtube(found)
    return found


def register_youtube(on: bool = True) -> None:
    from lectern import sources

    if on:
        sources.SEARCHABLE[YOUTUBE] = YOUTUBE_NAME
        sources.SUPPORTED[YOUTUBE] = YOUTUBE_SUPPORTED
    else:
        sources.SEARCHABLE.pop(YOUTUBE, None)
        sources.SUPPORTED.pop(YOUTUBE, None)
    try:
        from lectern.ui import tabs
    except ImportError:  # pragma: no cover - the UI is not loaded
        return
    if CATEGORY in tabs.CATEGORIES:
        title, members = tabs.CATEGORIES[CATEGORY]
        tabs.CATEGORIES[CATEGORY] = (title, (*(member for member in members if member != YOUTUBE), *((YOUTUBE,) if on else ())))


def has_youtube() -> bool:
    from lectern import sources

    return YOUTUBE in sources.SEARCHABLE


_SEARCH: dict[str, Callable[[httpx.Client, Query, Tick], list[Book]]] = {
    IA_AUDIO: lambda http, query, tick: archive_search(http, query, AUDIO, tick),
    IA_VIDEO: lambda http, query, tick: archive_search(http, query, VIDEO, tick),
    OPENVERSE: openverse_search,
    COMMONS: commons_search,
    PEERTUBE: peertube_search,
    PODCASTS: podcast_search,
}
_FEATURED: dict[str, Callable[[httpx.Client, Tick], Labelled]] = {
    IA_AUDIO: _archive_week(AUDIO),
    IA_VIDEO: _archive_week(VIDEO),
    OPENVERSE: openverse_music,
    COMMONS: commons_featured,
    PEERTUBE: peertube_week,
    PODCASTS: top_podcasts,
}
