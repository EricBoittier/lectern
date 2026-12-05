"""Front pages: the RSS feeds of news sites, ready to use without subscribing.

Which ones are read is a setting (Settings › News, kept as ``news_frontpages``:
their names, separated by spaces); ``DEFAULT`` until then. Their items mix,
newest first, and open as web pages; words filter them as in the Feeds tab.
Every address here was checked to answer with a feed. AP and Reuters are not
here: neither offers a public RSS feed any more.
"""

from __future__ import annotations

from collections.abc import Callable

from lectern import feeds, social
from lectern import query as queries
from lectern.catalog import Book
from lectern.query import Query
from lectern.remote import Tick, no_tick

SOURCE = "frontpages"
NAME = "Front pages"

# name: (title, feed)
PRESETS: dict[str, tuple[str, str]] = {
    "bbc": ("BBC News", "https://feeds.bbci.co.uk/news/rss.xml"),
    "bbc-world": ("BBC News — World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    "guardian": ("The Guardian — International", "https://www.theguardian.com/international/rss"),
    "npr": ("NPR News", "https://feeds.npr.org/1001/rss.xml"),
    "nyt": ("The New York Times", "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml"),
    "aljazeera": ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
    "dw": ("Deutsche Welle", "https://rss.dw.com/rdf/rss-en-all"),
    "france24": ("France 24", "https://www.france24.com/en/rss"),
    "lemonde": ("Le Monde in English", "https://www.lemonde.fr/en/rss/une.xml"),
    "economist": ("The Economist — latest", "https://www.economist.com/latest/rss.xml"),
    "ft": ("Financial Times", "https://www.ft.com/rss/home"),
    "ars": ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
    "verge": ("The Verge", "https://www.theverge.com/rss/index.xml"),
    "wired": ("Wired", "https://www.wired.com/feed/rss"),
    "lwn": ("LWN.net", "https://lwn.net/headlines/rss"),
    "techmeme": ("Techmeme", "https://www.techmeme.com/feed.xml"),
    "slashdot": ("Slashdot", "https://rss.slashdot.org/Slashdot/slashdotMain"),
    "tildes": ("Tildes", "https://tildes.net/topics.rss"),
    "nature": ("Nature", "https://www.nature.com/nature.rss"),
    "science": ("Science — news", "https://www.science.org/rss/news_current.xml"),
    "newscientist": ("New Scientist", "https://www.newscientist.com/feed/home/"),
    "quanta": ("Quanta Magazine", "https://api.quantamagazine.org/feed/"),
}
DEFAULT = ("bbc", "guardian", "npr", "ars", "verge", "techmeme", "quanta", "nature")


def chosen(names: tuple[str, ...] | None = None) -> list[feeds.Feed]:
    """The feeds read: those named that exist, else the default ones."""
    names = social.settings.frontpages if names is None else names
    picked = [name for name in (names if names is not None else DEFAULT) if name in PRESETS]
    return [feeds.Feed(PRESETS[name][1], PRESETS[name][0]) for name in picked]


def unknown(names: list[str]) -> list[str]:
    return [name for name in names if name not in PRESETS]


def search(
    query: str | Query, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None
) -> list[Book]:
    """The newest items of the chosen front pages, filtered by the query."""
    query = queries.parse(query)
    subscriptions = chosen()
    if not subscriptions:
        return []
    everything = social.cached(
        (SOURCE, tuple(feed.url for feed in subscriptions)), lambda: feeds.latest(subscriptions, "", tick, warn)
    )
    if query.empty:
        return everything
    return _matching(everything, query)  # the Feeds tab's filter, over what was fetched


def _matching(books: list[Book], query: Query) -> list[Book]:
    fields_of = lambda book: {"title": book.title, "author": book.authors, "subject": book.summary}
    out = []
    for book in books:
        fields = fields_of(book)
        everything = " ".join(fields.values()).lower()
        keep = True
        for term in query.terms:
            hay = fields[term.field].lower() if term.field else everything
            parts = [term.text] if term.phrase else term.words
            if all(part.lower() in hay for part in parts) == term.negated:
                keep = False
                break
        first, last = query.span
        if keep and (not query.dated or first.isoformat() <= book.issued <= last.isoformat()):
            out.append(book)
    if query.sort == "old":
        out.reverse()
    elif query.sort == "title":
        out.sort(key=lambda book: book.title.lower())
    return out
