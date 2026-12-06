"""Emoji and symbols that stand in for words, or plain words for fonts without emoji.

A setting (Settings › Symbols, or space a s) kept in the catalogue's meta
table as ``symbols``: ``emoji`` (the default) or ``plain``.

Every emoji here is East Asian "wide", two cells in every terminal; the
narrow symbols (❝ ➜) are padded to two cells, so that columns stay straight.
"""

from __future__ import annotations

from rich.cells import cell_len

META_KEY = "symbols"
MODES = ("emoji", "plain")
mode = "emoji"

# A badge per source, for rows that mix sources: (emoji, plain).
BADGES = {
    "library": ("📚", "Lib"), "gutenberg": ("📗", "PG"), "wikipedia": ("W", "W"), "wikisource": ("📜", "WS"),
    "wikibooks": ("📙", "WB"), "archive": ("🏺", "IA"), "arxiv": ("📑", "arX"), "epmc": ("🧬", "PMC"),
    "hn": ("🟧", "HN"), "github": ("🐙", "GH"), "hf": ("🤗", "HF"), "feeds": ("📡", "RSS"), "mail": ("📧", "@"),
    "docs": ("📘", "Doc"), "websearch": ("🔎", "Web"), "browser": ("🧭", "Brw"), "web": ("🔗", "URL"),
    "reddit": ("👽", "Rdt"), "bsky": ("🦋", "Bsk"), "mastodon": ("🐘", "Mst"), "lobsters": ("🦞", "Lob"),
    "lemmy": ("🐭", "Lmy"), "devto": ("🔧", "Dev"), "frontpages": ("🌍", "FP"), "x": ("🐦", "X"),
    # images
    "commons": ("📷", "Com"), "openverse": ("🔓", "OV"), "nasa": ("🚀", "NAS"), "met": ("🗽", "Met"),
    "cleveland": ("🎭", "CMA"), "smithsonian": ("🦕", "SI"), "europeana": ("🏰", "EU"), "iaimages": ("🏺", "IAi"),
    "chan": ("🍀", "4ch"), "deviantart": ("🎨", "DA"), "danbooru": ("🖌", "Dan"), "safebooru": ("🖌", "Sfb"),
    "unsplash": ("📸", "Uns"), "pexels": ("🌅", "Pex"), "braveimages": ("🦁", "Brv"), "flickr": ("🌸", "Flk"),
    # music and video (the Archive's own items keep 🏺 in rows)
    "iaaudio": ("💿", "IAa"), "iavideo": ("📼", "IAv"), "ovaudio": ("🔊", "OVa"), "commonsav": ("🎼", "CoM"),
    "peertube": ("📺", "PeT"), "podcasts": ("🎧", "Pod"), "youtube": ("🎬", "YT"),
}
# The tabs that group sources.
CATEGORY_ICONS = {"papers": "📄", "code": "💻", "news": "📰", "reference": "📖", "images": "🖼", "media": "🎵", "web": "🌐"}
# The top of the leader menu, by label.
MENU_ICONS = {
    "find": "🔍", "jot a quick note": "📝", "notes": "📓", "cite": "❝", "open / web": "🌐", "AI chats": "🤖",
    "go to": "➜", "appearance": "🎨", "help": "?", "this text": "📖",
    "music & video": "🎵",
}
PLAIN_WIDTH = 3  # the widest plain badge


def set_mode(value: str) -> None:
    global mode
    mode = value if value in MODES else "emoji"


def emoji() -> bool:
    return mode == "emoji"


def cell(symbol: str, width: int = 2) -> str:
    """A symbol padded to ``width`` cells."""
    return symbol + " " * max(0, width - cell_len(symbol))


def icon(name: str) -> str:
    """The emoji of a tab (a category or a source), or "" in plain mode."""
    if not emoji():
        return ""
    if name in CATEGORY_ICONS:
        return CATEGORY_ICONS[name]
    return BADGES.get(name, ("", ""))[0]


def badge(source: str) -> str:
    """A source's badge, padded to the same width as the others."""
    pair = BADGES.get(source, ("·", source[:PLAIN_WIDTH]))
    return cell(pair[0]) if emoji() else cell(pair[1], PLAIN_WIDTH)


def menu_icon(label: str) -> str:
    """The two cells before a top-level entry of the leader menu ("" in plain mode)."""
    return cell(MENU_ICONS.get(label, "")) if emoji() else ""


# Words of the status line, short.
def busy() -> str:
    return "⏳" if emoji() else "…"


def enter_to_search() -> str:
    return "⏎ to search" if emoji() else "enter to search"
