"""The tab bar of the lists: categories of sources, every tab in view.

A tab is a *category* that searches several sources at once (💻 Code is
GitHub and Hugging Face) or a single source (📚 Library, 📧 Mail, and the
Gutenberg, Wikisource, Wikibooks and Internet Archive tabs, hidden at first).
``in:hn`` (or ``kind:hn``) in the search box narrows a category to one source;
``in:music`` and ``in:video`` keep the audio or video sources of 🎵 Music & video.

Which tabs are shown, and in what order, is a setting (Settings › Tabs),
kept in the catalogue's meta table as ``tabs``: the tabs in order, those
hidden marked with a leading ``-`` ("library papers code … -archive").
A category can be split back into its sources (``tabs_split``: "code news").
Layouts saved before categories existed, a list of sources, still load:
each source stands for its category.
"""

from __future__ import annotations

import re
from typing import Callable

from rich.cells import cell_len
from textual import events
from textual.widgets import Tabs

from lectern import mediasources
from lectern.images import NAMES as IMAGE_SOURCES
from lectern.ui import symbols

# Category: its name and its sources, the first one first in merged lists.
CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "papers": ("Papers", ("arxiv", "epmc")),
    "code": ("Code", ("github", "hf")),
    "news": ("News", ("feeds", "hn", "reddit", "lobsters", "bsky", "mastodon", "lemmy", "devto", "frontpages")),
    "reference": ("Reference", ("wikipedia", "docs")),
    "images": ("Images", tuple(IMAGE_SOURCES)),
    mediasources.CATEGORY: ("Music & video", tuple(mediasources.NAMES)),  # YouTube joins it with yt-dlp
    "web": ("Web", ("websearch", "browser")),
}
# Shorter names, used when the full ones do not fit (in plain mode; emoji mode keeps the emoji alone).
SHORT = {
    "gutenberg": "Gutenberg", "wikipedia": "Wiki", "wikisource": "WSrc", "wikibooks": "WBooks", "archive": "Archive",
    "arxiv": "arXiv", "epmc": "PMC", "hn": "HN", "github": "GitHub", "hf": "HF", "feeds": "Feeds", "docs": "Docs",
    "mail": "Mail", "library": "Library", "websearch": "Web", "browser": "Browser",
    "reddit": "Reddit", "lobsters": "Lobsters", "bsky": "Bsky", "mastodon": "Masto", "lemmy": "Lemmy", "devto": "dev.to",
    "frontpages": "Front", "x": "X",
    "papers": "Papers", "code": "Code", "news": "News", "reference": "Ref", "web": "Web", "images": "Img",
    "commons": "Commons", "openverse": "OV", "nasa": "NASA", "met": "Met", "cleveland": "CMA", "smithsonian": "SI",
    "europeana": "EU", "iaimages": "IA img", "chan": "4ch", "deviantart": "DA", "danbooru": "Dan", "safebooru": "Safe",
    "unsplash": "Unspl", "pexels": "Pexels", "braveimages": "Brave", "flickr": "Flickr",
    "media": "Media", "iaaudio": "IA audio", "iavideo": "IA films", "ovaudio": "OV audio", "commonsav": "Commons",
    "peertube": "PeerTube", "podcasts": "Pods", "youtube": "YT",
}
TAB_PADDING = 2  # a space each side

META_KEY = "tabs"
SPLIT_KEY = "tabs_split"  # the categories shown as their sources
LAST_KEY = "last_tab"  # the tab in front when the app last ended
# The tabs shown, in order, until the reader chooses otherwise; Mail only once an account exists.
DEFAULT_ORDER = ("library", "papers", "code", "news", "reference", "images", "media", "web", "mail")
# Shown only when switched on in Settings › Tabs.
DEFAULT_HIDDEN = ("gutenberg", "wikisource", "wikibooks", "archive")
# Names in the tab bar that differ from the source's own.
LABELS = {
    "wikipedia": "Wiki", "websearch": "Web", "iaimages": "Archive images", "braveimages": "Brave images",
    "iaaudio": "Archive audio", "iavideo": "Archive films", "commonsav": "Commons media",
}
NEEDS_ACCOUNT = "mail"
# What in: (or kind:) takes to narrow a tab to one source.
ALIASES = {
    "arxiv": "arxiv", "pmc": "epmc", "epmc": "epmc", "europepmc": "epmc",
    "github": "github", "gh": "github", "hf": "hf", "huggingface": "hf",
    "hn": "hn", "hackernews": "hn", "feeds": "feeds", "feed": "feeds", "rss": "feeds",
    "wiki": "wikipedia", "wikipedia": "wikipedia", "docs": "docs", "doc": "docs",
    "gutenberg": "gutenberg", "pg": "gutenberg",
    "web": "websearch", "websearch": "websearch", "browser": "browser",
    "reddit": "reddit", "bsky": "bsky", "bluesky": "bsky", "mastodon": "mastodon", "masto": "mastodon",
    "lobsters": "lobsters", "lemmy": "lemmy", "devto": "devto", "dev.to": "devto",
    "frontpages": "frontpages", "front": "frontpages", "x": "x", "twitter": "x",
    "commons": "commons", "openverse": "openverse", "ov": "openverse", "nasa": "nasa", "met": "met",
    "cleveland": "cleveland", "cma": "cleveland", "smithsonian": "smithsonian", "si": "smithsonian", "europeana": "europeana",
    "iaimages": "iaimages", "iaimg": "iaimages", "4chan": "chan", "chan": "chan", "deviantart": "deviantart", "da": "deviantart",
    "danbooru": "danbooru", "safebooru": "safebooru", "unsplash": "unsplash", "pexels": "pexels",
    "braveimages": "braveimages", "flickr": "flickr",
    "iaaudio": "iaaudio", "iaa": "iaaudio", "librivox": "iaaudio", "etree": "iaaudio",
    "iavideo": "iavideo", "iav": "iavideo", "iafilms": "iavideo", "ovaudio": "ovaudio", "ova": "ovaudio",
    "commonsav": "commonsav", "commonsmedia": "commonsav", "peertube": "peertube", "pt": "peertube", "sepia": "peertube",
    "podcast": "podcasts", "podcasts": "podcasts", "pod": "podcasts", "itunes": "podcasts", "youtube": "youtube", "yt": "youtube",
}
# Where a word names a source of the Images tab, its namesake of Music & video, there.
ALSO = {"commons": "commonsav", "openverse": "ovaudio", "ov": "ovaudio"}
# Words of in: (or kind:) that keep several sources of a tab: (the kind they are then told, if any; the sources).
GROUPS = {
    "audio": ("audio", mediasources.AUDIO_SOURCES), "sound": ("audio", mediasources.AUDIO_SOURCES),
    "music": ("audio", mediasources.MUSIC_SOURCES),
    **{word: ("video", mediasources.VIDEO_SOURCES) for word in ("video", "videos", "film", "films", "movies")},
    "archive": ("", (mediasources.IA_AUDIO, mediasources.IA_VIDEO)), "ia": ("", (mediasources.IA_AUDIO, mediasources.IA_VIDEO)),
}
_NARROW = re.compile(r"(?<!\S)(in|kind):(\S+)", re.I)


def category_of(source: str) -> str | None:
    return next((name for name, (_, members) in CATEGORIES.items() if source in members), None)


def members(tab: str) -> tuple[str, ...]:
    """The sources a tab searches."""
    return CATEGORIES[tab][1] if tab in CATEGORIES else (tab,)


def name(tab: str) -> str:
    """A tab's name, without its emoji: "Code", "Wiki"."""
    from lectern import sources

    if tab in CATEGORIES:
        return CATEGORIES[tab][0]
    return LABELS.get(tab, sources.NAMES.get(tab, tab))


def label(tab: str) -> str:
    """A tab's label: its emoji and name ("💻 Code"), or the name alone in plain mode."""
    mark = symbols.icon(tab)
    return f"{mark} {name(tab)}" if mark else name(tab)


def short_label(tab: str) -> str:
    """The label when space is short: the emoji alone, or a short name."""
    return symbols.icon(tab) or SHORT.get(tab, name(tab))


def alias(source: str) -> str:
    """The shortest in: that names a source: "hn", "pmc", "wiki"."""
    return next((word for word, target in ALIASES.items() if target == source), source)


def narrow(text: str, within: tuple[str, ...]) -> tuple[tuple[str, ...], str, str]:
    """The sources a search goes to, the search without ``in:``, and an in: that names none of them.

    ``in:hn`` keeps one source of a category; ``kind:hn`` does too, when it names
    one (other kinds, such as kind:pr, are the source's own). Gutenberg counts
    as a member wherever Wikipedia is: the Wiki tab mixes its books in.
    ``in:music`` or ``kind:video`` keep the tab's sources of a GROUPS, which are
    told the kind (kind:audio, kind:video) to narrow their own searches.
    """
    allowed = set(within) | ({"gutenberg"} if "wikipedia" in within else set())
    for match in _NARROW.finditer(text):
        word, value = match.group(1).lower(), match.group(2).lower()
        kind, group = GROUPS.get(value, ("", ()))
        kept = tuple(source for source in within if source in group)
        if kept:
            return kept, (text[: match.start()] + (f"kind:{kind}" if kind else "") + text[match.end() :]).strip(), ""
        target = ALIASES.get(value)
        if target not in allowed and ALSO.get(value) in allowed:
            target = ALSO[value]
        if word == "kind" and target not in allowed:
            continue
        rest = (text[: match.start()] + text[match.end() :]).strip()
        if target in allowed:
            return (target,), rest, ""
        return within, rest, value
    return within, text, ""


def mixes_gutenberg(text: str, within: tuple[str, ...]) -> bool:
    """Whether Gutenberg's books join a search: a tab with Wikipedia, not narrowed (kind:wiki keeps Wikipedia alone)."""
    narrowed, rest, stray = narrow(text, within)
    return "wikipedia" in within and (rest == text or bool(stray))


def mix(found: dict[str, list], order: tuple[str, ...]) -> list:
    """Lists of several sources as one: the first of each, then the second of each…"""
    lists = [found.get(source, []) for source in order]
    out, seen = [], set()
    for row in range(max((len(books) for books in lists), default=0)):
        for books in lists:
            if row < len(books) and books[row].id not in seen:
                seen.add(books[row].id)
                out.append(books[row])
    return out


# -- the layout ----------------------------------------------------------------


def split_categories(get_meta: Callable[[str, str], str]) -> set[str]:
    return {word for word in get_meta(SPLIT_KEY, "").split() if word in CATEGORIES}


def _tabs_for(word: str, split: set[str]) -> list[str]:
    """The tabs a saved word stands for: a category, its sources once split, or a source."""
    if word in CATEGORIES:
        return list(CATEGORIES[word][1]) if word in split else [word]
    category = category_of(word)
    return [category] if category and category not in split else [word]


def all_tabs(get_meta: Callable[[str, str], str] = lambda key, default="": default) -> list[str]:
    return [tab for tab, _ in layout(get_meta)]


def layout(get_meta: Callable[[str, str], str]) -> list[tuple[str, bool]]:
    """Every tab in order, and whether it is shown."""
    from lectern import sources

    split = split_categories(get_meta)
    out: list[tuple[str, bool]] = []
    seen: set[str] = set()

    def add(word: str, shown: bool) -> None:
        for tab in _tabs_for(word, split):
            if tab not in seen:
                seen.add(tab)
                out.append((tab, shown))

    for word in get_meta(META_KEY, "").split():
        name_ = word.lstrip("-")
        if name_ in sources.SEARCHABLE or name_ in CATEGORIES:
            add(name_, not word.startswith("-"))
    for word in (*DEFAULT_ORDER, *DEFAULT_HIDDEN, *CATEGORIES, *sources.SEARCHABLE):  # tabs new since it was saved
        add(word, word not in DEFAULT_HIDDEN)  # a tab new to the app is shown, last
    return out


def save_layout(set_meta: Callable[[str, str], None], tabs: list[tuple[str, bool]]) -> None:
    set_meta(META_KEY, " ".join(tab if shown else f"-{tab}" for tab, shown in tabs))


def set_split(get_meta: Callable[[str, str], str], set_meta: Callable[[str, str], None], category: str, split: bool) -> None:
    """Show a category as its sources, or join them again, where it stands in the bar."""
    tabs = layout(get_meta)
    done = split_categories(get_meta)
    done = done | {category} if split else done - {category}
    set_meta(SPLIT_KEY, " ".join(sorted(done)))
    save_layout(set_meta, tabs)  # the words stay; layout() reads them the new way


def visible(get_meta: Callable[[str, str], str], has_mail: bool) -> list[str]:
    """The tabs in the bar, in order: those shown, Mail only with an account."""
    out = [tab for tab, shown in layout(get_meta) if shown and (tab != NEEDS_ACCOUNT or has_mail)]
    return out or ["library"]  # never no tab at all


def tab_for(source: str, shown: list[str]) -> str | None:
    """The tab among ``shown`` that searches a source (or is that tab)."""
    if source in shown:
        return source
    category = category_of(source)
    if category in shown:
        return category
    if source in CATEGORIES:  # a category split into its sources: the first shown
        return next((tab for tab in CATEGORIES[source][1] if tab in shown), None)
    return None


def start_tab(get_meta: Callable[[str, str], str], shown: list[str]) -> str:
    """The tab to start on: the last one, if it is still shown, else the first."""
    last = tab_for(get_meta(LAST_KEY, ""), shown) if get_meta(LAST_KEY, "") else None
    return last or (shown[0] if shown else "gutenberg")


def tooltip(tab: str, number: int) -> str:
    from lectern import sources

    inside = " + ".join(sources.NAMES.get(source, source) for source in CATEGORIES[tab][1]) if tab in CATEGORIES else ""
    out = name(tab) + (f": {inside}" if inside else "")
    return out + (f" · key {number} in the list" if number <= 9 else "")


class SourceTabs(Tabs):
    """Tabs that shorten their labels rather than scroll out of sight."""

    DEFAULT_CSS = """
    SourceTabs { height: 2; }
    SourceTabs Tab { padding: 0 1; }
    SourceTabs Tab:hover { text-style: underline; }
    """

    def on_mount(self) -> None:
        self._full: dict[str, str] = {}
        self.call_after_refresh(self.fit)

    def on_resize(self, event: events.Resize) -> None:
        self.fit()

    def relabel(self) -> None:
        """Labels made again, after the symbols setting changed."""
        self._full = {}
        for tab in self.query("Tab"):
            if tab.id:
                tab.label = label(tab.id)
        self.fit()

    def labels(self, width: int) -> dict[str, str]:
        """The label of each tab for a width: full names if they all fit."""
        full = {tab.id: self._full.get(tab.id) or tab.label_text for tab in self.query("Tab") if tab.id}
        self._full = full

        def room(names: dict[str, str]) -> int:
            return sum(cell_len(text) + TAB_PADDING for text in names.values())

        labels = dict(full)
        # shorten the names that gain most first, until all fit (cells, not characters: emoji are two)
        for tab_id in sorted(full, key=lambda t: cell_len(short_label(t)) - cell_len(full[t])):
            if room(labels) <= width:
                break
            labels[tab_id] = short_label(tab_id)
        # the number keys of the first nine, when there is room for them
        numbered = {tab_id: f"{index} {text}" if index <= 9 else text for index, (tab_id, text) in enumerate(labels.items(), 1)}
        return numbered if room(numbered) <= width else labels

    def fit(self) -> None:
        if not self.is_mounted or not self.size.width:
            return
        changed = False
        for tab_id, text in self.labels(self.size.width).items():
            tab = self.query_one(f"#{tab_id}")
            if tab.label_text != text:
                tab.label = text
                tab.tooltip = tooltip(tab_id, list(self._full).index(tab_id) + 1)
                changed = True
        if changed:  # the underline follows the tab's new width
            self.call_after_refresh(self._highlight_active, False)
