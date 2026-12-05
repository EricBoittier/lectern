"""The news and social sources, as sources.py sees them.

    👽 Reddit       reddit.py      🦋 Bluesky   bluesky.py   🐘 Mastodon  mastodon.py
    🦞 Lobsters     forums.py      🐭 Lemmy     forums.py    🔧 dev.to    forums.py
    🌍 Front pages  frontpages.py  (BBC, Guardian, Ars Technica… and Tildes, Slashdot, Techmeme)
    🐦 X            xapi.py        only with an API token of the user's own

Each lists its front page without a query (cached for a few minutes) and
searches where the site allows it; an item opens as text: the post, the
article it links to, then the replies, threaded.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx

from lectern import bluesky, forums, frontpages, mastodon, reddit, social, xapi
from lectern.catalog import Book
from lectern.net import Progress
from lectern.query import Query
from lectern.remote import Tick, make_book, no_tick

NAMES = {
    reddit.SOURCE: reddit.NAME, bluesky.SOURCE: bluesky.NAME, mastodon.SOURCE: mastodon.NAME,
    forums.LOBSTERS: "Lobsters", forums.LEMMY: "Lemmy", forums.DEVTO: "dev.to", frontpages.SOURCE: frontpages.NAME,
}
# The filters each understands (see query.unsupported).
SUPPORTED = {
    reddit.SOURCE: ("sort", "exclusion"),
    bluesky.SOURCE: ("dates", "sort", "exclusion"),
    mastodon.SOURCE: (),
    forums.LOBSTERS: ("sort",),
    forums.LEMMY: ("sort",),
    forums.DEVTO: ("sort",),
    frontpages.SOURCE: ("dates", "sort", "fields", "exclusion"),
}
X_SUPPORTED = ("sort", "exclusion")
# Beside what a source lists without a query (starts.DEFAULT_REASONS).
REASONS = {
    reddit.SOURCE: "hot", bluesky.SOURCE: "what's hot", mastodon.SOURCE: "trending", forums.LOBSTERS: "hottest",
    forums.LEMMY: "hot", forums.DEVTO: "top today", frontpages.SOURCE: "front pages", xapi.SOURCE: "home",
}
SOURCES = (*NAMES, xapi.SOURCE)  # every source of this module, X included

_SEARCH = {
    reddit.SOURCE: reddit.search, bluesky.SOURCE: bluesky.search, mastodon.SOURCE: mastodon.search,
    forums.LOBSTERS: forums.lobsters_search, forums.LEMMY: forums.lemmy_search, forums.DEVTO: forums.devto_search,
    xapi.SOURCE: xapi.search,
}
_FETCH = {
    reddit.SOURCE: reddit.fetch_text, bluesky.SOURCE: bluesky.fetch_text, mastodon.SOURCE: mastodon.fetch_text,
    forums.LOBSTERS: forums.lobsters_text, forums.LEMMY: forums.lemmy_text, forums.DEVTO: forums.devto_text,
    xapi.SOURCE: xapi.fetch_text,
}


def handles(source: str) -> bool:
    return source in SOURCES


def search(
    http: httpx.Client, source: str, query: Query, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None
) -> list[Book]:
    if source == frontpages.SOURCE:
        return frontpages.search(query, tick, warn)
    try:
        return _SEARCH[source](http, query, tick)
    except (reddit.Blocked, xapi.NoToken) as exc:
        raise RuntimeError(str(exc)) from exc


def fetch_text(http: httpx.Client, source: str, key: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    try:
        return _FETCH[source](http, key, progress, tick)
    except (reddit.Blocked, xapi.NoToken) as exc:
        raise RuntimeError(str(exc)) from exc


def web_url(source: str, key: str) -> str:
    if source == reddit.SOURCE:
        return reddit.web_url(key)
    if source == bluesky.SOURCE:
        return bluesky.web_url(key)
    if source == mastodon.SOURCE:
        return mastodon.web_url(key)
    if source == xapi.SOURCE:
        return xapi.web_url(key)
    return forums.web_url(source, key)


def recognise(host: str, path: str) -> tuple[str, str] | None:
    """The (source, key) of a post at an address of one of these sites."""
    for source, find in ((reddit.SOURCE, reddit.recognise), (bluesky.SOURCE, bluesky.recognise), (mastodon.SOURCE, mastodon.recognise)):
        key = find(host, path)
        if key:
            return source, key
    found = forums.recognise(host, path)
    if found:
        return found
    key = xapi.recognise(host, path)
    if key and xapi.SOURCE in _registered:
        return xapi.SOURCE, key
    return None


def book_for(source: str, key: str) -> Book:
    """A post found by its address; its title comes with its text."""
    return make_book(source, key, f"{NAMES.get(source, source)} post", summary=web_url(source, key))


# -- settings and X ------------------------------------------------------------------

_registered: set[str] = set()


def configure(get_meta: Callable[[str, str], str]) -> social.Settings:
    """Read Settings › News, and add X to the sources when it has a token."""
    found = social.configure(get_meta)
    if xapi.configured():
        register_x()
    return found


def register_x() -> None:
    """X joins the sources, and the News category if there is one."""
    from lectern import sources

    if xapi.SOURCE in _registered:
        return
    _registered.add(xapi.SOURCE)
    sources.SEARCHABLE[xapi.SOURCE] = xapi.NAME
    sources.NAMES[xapi.SOURCE] = xapi.NAME
    sources.SUPPORTED[xapi.SOURCE] = X_SUPPORTED
    sources.ALWAYS_LISTED.add(xapi.SOURCE)
    try:
        from lectern.ui import tabs
    except ImportError:  # pragma: no cover - the UI is not loaded
        return
    if "news" in tabs.CATEGORIES and xapi.SOURCE not in tabs.CATEGORIES["news"][1]:
        title, members = tabs.CATEGORIES["news"]
        tabs.CATEGORIES["news"] = (title, (*members, xapi.SOURCE))
