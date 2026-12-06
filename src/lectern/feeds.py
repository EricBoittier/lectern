"""RSS and Atom feeds."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Callable
from urllib.parse import urljoin, urlsplit

from lectern import documents, media, net
from lectern import query as queries
from lectern.catalog import Book
from lectern.documents import local
from lectern.query import Query
from lectern.remote import Tick, make_book, no_tick

MAX_ITEMS = 300
MIN_FULL_CONTENT = 2000

# Feeds that carry whole articles save a second request. Kept in memory only.
full_content: dict[str, str] = {}


@dataclass(frozen=True)
class Feed:
    url: str
    title: str


class Feeds:
    """The user's subscriptions."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def list(self) -> list[Feed]:
        rows = self.conn.execute("SELECT url, title FROM feeds ORDER BY title COLLATE NOCASE").fetchall()
        return [Feed(row["url"], row["title"]) for row in rows]

    def add(self, feed: Feed) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO feeds (url, title) VALUES (?, ?)", (feed.url, feed.title))

    def remove(self, url: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM feeds WHERE url = ?", (url,))


def _date(value: str) -> str:
    """An ISO timestamp in UTC, or '' if the date is not understood."""
    value = value.strip()
    for parse in (datetime.fromisoformat, parsedate_to_datetime):
        try:
            moment = parse(value)
        except (ValueError, TypeError, IndexError):
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        try:
            return moment.astimezone(UTC).isoformat()
        except (OverflowError, ValueError):
            continue
    return ""


def parse(data: bytes, url: str) -> tuple[str, list[tuple[str, Book]]]:
    """The feed's title and its items as (timestamp, book)."""
    if not documents.is_feed(data):
        raise ValueError("not an RSS or Atom feed")
    root = documents.parse_xml(data)
    channel = next((e for e in root if local(e) == "channel"), root)

    def text_of(parent, *names: str) -> str:
        for name in names:
            for child in parent:
                if local(child) == name:
                    if child.get("type") == "xhtml":
                        return documents.etree.tostring(child, encoding="unicode", with_tail=False)
                    value = "".join(child.itertext()).strip()
                    if value:
                        return value
        return ""

    def plain(markup: str) -> str:
        return " ".join(documents.fragment_text(markup).split()) if "<" in markup or "&" in markup else markup

    feed_title = plain(text_of(channel, "title")) or urlsplit(url).hostname or url
    items = []
    for entry in (e for e in root.iter() if local(e) in ("item", "entry")):
        links = [c for c in entry if local(c) == "link"]
        # Atom puts the address in an attribute, RSS in the text.
        best = [c.get("href") for c in links if c.get("href") and c.get("rel", "alternate") == "alternate"]
        best += [(c.text or "").strip() for c in links]
        guid = next((c for c in entry if local(c) == "guid" and c.get("isPermaLink") != "false"), None)
        if guid is not None:
            best.append((guid.text or "").strip())
        link = next((urljoin(url, href) for href in best if href), "")
        enclosure = enclosure_of(entry, url)
        if enclosure and urlsplit(link).scheme not in ("http", "https"):
            link = enclosure[0]  # an episode without a page of its own
        if urlsplit(link).scheme not in ("http", "https"):
            continue
        if enclosure and enclosure[0] != link:
            media.enclosures[link] = enclosure
        body = text_of(entry, "encoded", "content", "description", "summary")
        if len(body) >= MIN_FULL_CONTENT:
            full_content[link] = body
        when = _date(text_of(entry, "pubDate", "published", "date", "updated"))
        title = plain(text_of(entry, "title")) or plain(body)[:80] or link
        items.append((when, make_book("web", link, title, authors=feed_title, issued=when[:10], summary=documents.fragment_text(body)[:4000])))
    return feed_title, items


def enclosure_of(entry, base: str) -> tuple[str, str] | None:
    """A podcast episode's audio or video: RSS's enclosure, Atom's link rel=enclosure, or media:content."""
    for child in entry:
        name = local(child)
        if name == "enclosure":
            address, mime = child.get("url") or "", child.get("type") or ""
        elif name == "link" and child.get("rel") == "enclosure":
            address, mime = child.get("href") or "", child.get("type") or ""
        elif name == "content" and child.get("url"):  # media:content; Atom's content has no url
            address, mime = child.get("url") or "", child.get("type") or child.get("medium", "") + "/"
        else:
            continue
        address = urljoin(base, address.strip())
        if address.startswith(("http://", "https://")) and media.track_for(address, mime=mime):
            return address, mime
    return None


def subscribe(url: str, progress: net.Progress | None = None) -> Feed:
    """Find the feed at ``url``, which may be a web page announcing one."""
    with net.client() as http:
        document = net.get_document(url, progress, http)
        if not documents.is_feed(document.data):
            links = documents.feed_links(document.data, document.url)
            if not links:
                raise ValueError("no RSS or Atom feed found there")
            document = net.get_document(links[0], progress, http)
            url = links[0]
        title, _ = parse(document.data, document.url)
        return Feed(url, " ".join(title.split()))


def latest(
    subscriptions: list[Feed], query: str | Query = "", tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None
) -> list[Book]:
    """Items of all feeds, newest first. Raises only if every feed fails."""

    def load(feed: Feed):
        try:
            document = net.get_document(feed.url, lambda done, total: tick())
            return parse(document.data, document.url)[1]
        except Exception as exc:  # one broken feed must not hide the others
            return exc

    query = queries.parse(query)

    def matches(book: Book) -> bool:
        fields = {"title": book.title, "author": book.authors, "subject": book.summary}
        everything = " ".join(fields.values())
        for term in query.terms:
            hay = (fields[term.field] if term.field else everything).lower()
            parts = [term.text] if term.phrase else term.words
            if all(part.lower() in hay for part in parts) == term.negated:
                return False
        first, last = query.span
        return not query.dated or first.isoformat() <= book.issued <= last.isoformat()

    items: dict[str, tuple[str, Book]] = {}
    failures = []
    with ThreadPoolExecutor(8) as pool:
        for feed, result in zip(subscriptions, pool.map(load, subscriptions)):
            if isinstance(result, net.Cancelled):
                raise result
            if isinstance(result, Exception):
                failures.append(f"{feed.title}: {net.describe(result)}")
                continue
            for when, book in result:
                if matches(book):
                    items[book.key] = (when, book)
    if failures and len(failures) == len(subscriptions):
        raise net.ServiceUnavailable("; ".join(failures))
    if failures:
        warn("Feeds that failed — " + "; ".join(failures))
    ordered = sorted(items.values(), key=lambda item: item[0], reverse=query.sort != "old")
    if query.sort == "title":
        ordered.sort(key=lambda item: item[1].title.lower())
    return [book for _, book in ordered[:MAX_ITEMS]]
