"""Where texts come from: Gutenberg, MediaWiki sites and the Internet Archive.

Gutenberg is searched in the local catalogue; every other source is searched
online. ``fetch`` downloads the text of a book from whichever source it has.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Callable
from urllib.parse import quote

import httpx

from gutenberg_tui import gutenberg, htmltext, net
from gutenberg_tui.catalog import Book
from gutenberg_tui.net import BookNotAvailable, Progress

SEARCH_LIMIT = 50
MAX_SUBPAGES = 200
MAX_ARCHIVE_BYTES = 25_000_000
SECTION_PAUSE = 1.0  # seconds between requests for the sections of one work
MAX_WAIT = 90.0  # longest Retry-After to sit out during a download
MAX_SEARCH_WAIT = 20.0  # the same during a search
MAX_RETRIES = 4

GUTENBERG = "gutenberg"
ARCHIVE = "archive"
WIKIS = {"wikipedia": "Wikipedia", "wikisource": "Wikisource", "wikibooks": "Wikibooks"}
NAMES = {GUTENBERG: "Gutenberg", **WIKIS, ARCHIVE: "Internet Archive"}
# Sources whose long works are split into subpages (Dracula/Chapter 1, ...).
SPLIT_WORKS = {"wikisource", "wikibooks"}

_LANGUAGE = re.compile(r"[a-z]{2,3}(-[a-z]{2,10})*")


Tick = Callable[[], None]


def _no_tick() -> None:
    pass


def valid_language(code: str) -> bool:
    """Whether ``code`` is safe to use as a wiki subdomain, such as ``en``."""
    return code == "simple" or _LANGUAGE.fullmatch(code) is not None


def remote_id(source: str, key: str) -> int:
    """A stable id for a text without a Gutenberg number: always negative."""
    digest = hashlib.sha256(f"{source}\0{key}".encode()).digest()
    return -1 - int.from_bytes(digest[:6], "big")


def _remote_book(source: str, key: str, title: str, **fields: str) -> Book:
    values = dict(authors="", language="", subjects="", bookshelves="", issued="")
    values.update(fields)
    return Book(id=remote_id(source, key), title=title, source=source, key=key, **values)


# -- search ----------------------------------------------------------------


def search(source: str, query: str, language: str = "en", tick: Tick = _no_tick) -> list[Book]:
    """Search an online source. Blocking; raises on network errors.

    ``tick`` is called while waiting and may raise to abandon the search.
    """
    if not query.strip():
        return []
    with net.client() as http:
        if source in WIKIS:
            return _search_wiki(http, source, query, language, tick)
        if source == ARCHIVE:
            return _search_archive(http, query, tick)
    raise ValueError(f"unknown source {source!r}")


def _wiki_api(source: str, language: str) -> str:
    if not valid_language(language):
        raise ValueError(f"invalid language code {language!r}")
    return f"https://{language}.{source}.org/w/api.php"


def _get_json(http: httpx.Client, url: str, params=None) -> dict:
    response = http.get(url, params=params)
    response.raise_for_status()
    return response.json()


def _search_wiki(http: httpx.Client, source: str, query: str, language: str, tick: Tick) -> list[Book]:
    data = _get_json_patiently(
        http,
        _wiki_api(source, language),
        {
            "action": "query", "format": "json", "formatversion": "2",
            "generator": "search", "gsrsearch": query.strip(), "gsrlimit": str(SEARCH_LIMIT),
            "gsrnamespace": "0", "prop": "description|info",
        },
        tick, MAX_SEARCH_WAIT,
    )
    if "error" in data:
        raise RuntimeError(data["error"].get("info", "search failed"))
    pages = data.get("query", {}).get("pages", [])
    pages.sort(key=lambda page: page.get("index", 0))
    return [
        _remote_book(
            source, f"{language}:{page['title']}", page["title"],
            subjects=page.get("description", ""), language=language,
            issued=page.get("touched", "")[:10],
        )
        for page in pages
    ]


def archive_query(query: str) -> str:
    """Every word must occur in the title, creator or subject."""
    words = [f'"{word}"' for word in re.findall(r"\w+", query)]
    terms = [f"(title:{w} OR creator:{w} OR subject:{w})" for w in words]
    terms += [
        "mediatype:texts",
        "(format:DjVuTXT OR format:Text)",
        "NOT access-restricted-item:true",  # lending library, not downloadable
    ]
    return " AND ".join(terms)


def _joined(value) -> str:
    return "; ".join(map(str, value)) if isinstance(value, list) else str(value or "")


def _search_archive(http: httpx.Client, query: str, tick: Tick) -> list[Book]:
    if not re.search(r"\w", query):
        return []
    data = _get_json_patiently(
        http,
        "https://archive.org/advancedsearch.php",
        [("q", archive_query(query))]
        + [("fl[]", f) for f in ("identifier", "title", "creator", "language", "date", "subject")]
        + [("sort[]", "downloads desc"), ("rows", str(SEARCH_LIMIT)), ("output", "json")],
        tick, MAX_SEARCH_WAIT,
    )
    return [
        _remote_book(
            ARCHIVE, doc["identifier"], _joined(doc.get("title")) or doc["identifier"],
            authors=_joined(doc.get("creator")), language=_joined(doc.get("language")),
            subjects=_joined(doc.get("subject")), issued=_joined(doc.get("date"))[:10],
        )
        for doc in data.get("response", {}).get("docs", [])
    ]


def _wait(seconds: float, tick: Tick) -> None:
    """Sleep, calling ``tick`` regularly so that it can cancel the download."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        tick()
        time.sleep(min(left, 0.25))


def _get_json_patiently(
    http: httpx.Client, url: str, params=None, tick: Tick = _no_tick, max_wait: float = MAX_WAIT
) -> dict:
    """Like ``_get_json``, but wait when told to slow down."""
    for attempt in range(MAX_RETRIES + 1):
        tick()
        try:
            return _get_json(http, url, params)
        except httpx.HTTPStatusError as exc:
            asked = net.retry_after(exc.response)
            delay = 5.0 * 2**attempt if asked is None else max(asked, 1.0)
            if exc.response.status_code not in (429, 503) or attempt == MAX_RETRIES or delay > max_wait:
                raise
        _wait(delay, tick)
    raise AssertionError("unreachable")


# -- fetch -----------------------------------------------------------------


def fetch(book: Book, dest: Path, progress: Progress | None = None) -> Path:
    """Download the text of ``book`` to ``dest``."""
    if book.source == GUTENBERG:
        return gutenberg.fetch_book(book.id, dest, progress)
    with net.client() as http:
        if book.source in WIKIS:
            content = _wiki_text(http, book, progress)
        elif book.source == ARCHIVE:
            content = _archive_text(http, book.key, progress)
        else:
            raise ValueError(f"unknown source {book.source!r}")
    if not content.strip():
        raise BookNotAvailable(book.url)
    return net.write_atomic(dest, content.encode("utf-8"))


def _wiki_page(http: httpx.Client, api: str, title: str, tick: Tick = _no_tick) -> tuple[str, str, list[str]]:
    """The title (after redirects), text and links of a wiki page."""
    data = _get_json_patiently(
        http, api,
        {
            "action": "parse", "format": "json", "formatversion": "2", "page": title,
            "prop": "text", "redirects": "1", "disablelimitreport": "1", "disableeditsection": "1",
        },
        tick,
    )
    if "error" in data:
        error = data["error"]
        if error.get("code") in ("missingtitle", "invalidtitle", "pagecannotexist"):
            raise BookNotAvailable(title)
        raise RuntimeError(error.get("info", "could not load the page"))
    page = data["parse"]
    content, links = htmltext.convert(page["text"])
    return page["title"], content, links


def _wiki_text(http: httpx.Client, book: Book, progress: Progress | None) -> str:
    language, _, name = book.key.partition(":")
    api = _wiki_api(book.source, language)
    title, content, links = _wiki_page(http, api, name)
    parts = [f"{title}\n\n{content}"]
    if book.source in SPLIT_WORKS:
        chapters = htmltext.subpages(links, title)
        for number, chapter in enumerate(chapters[:MAX_SUBPAGES]):

            def tick(done: int = number) -> None:
                if progress:
                    progress(done, min(len(chapters), MAX_SUBPAGES))

            _wait(SECTION_PAUSE, tick)
            try:
                _, chapter_text, _ = _wiki_page(http, api, chapter, tick)
            except BookNotAvailable:
                continue  # a red link in the table of contents
            parts.append(f"{chapter[len(title) + 1:].upper()}\n\n{chapter_text}")
        if len(chapters) > MAX_SUBPAGES:
            parts.append(f"[Only the first {MAX_SUBPAGES} of {len(chapters)} sections were downloaded.]")
    return "\n\n".join(parts) + f"\n\n[Source: {book.url}]\n"


def archive_files(files: list[dict]) -> list[str]:
    """The public text files of an item: scans' OCR text, else plain text."""
    public = [f for f in files if f.get("private") != "true" and "name" in f]
    for wanted in ("DjVuTXT", "Text"):
        names = [f["name"] for f in public if f.get("format") == wanted]
        if names:
            return sorted(names)
    return []


def clean_ocr(content: str) -> str:
    """Undo OCR spacing and join words hyphenated across lines."""
    content = content.replace("\r\n", "\n")
    content = re.sub(r"(?<=\w)[-¬][ \t]*\n[ \t]*(?=[a-zà-ÿ])", "", content)
    content = re.sub(r"(?<=\S)[ \t]{2,}", " ", content)
    return re.sub(r"[ \t]+$", "", content, flags=re.M)


def _archive_text(http: httpx.Client, identifier: str, progress: Progress | None) -> str:
    data = _get_json(http, f"https://archive.org/metadata/{quote(identifier, safe='')}/files")
    names = archive_files(data.get("result") or [])
    if not names:
        raise BookNotAvailable(identifier)
    parts: list[str] = []
    size = 0
    for number, name in enumerate(names):
        if size > MAX_ARCHIVE_BYTES:
            parts.append(f"[Stopped after {number} of {len(names)} files: the item is too large.]")
            break
        url = f"https://archive.org/download/{quote(identifier, safe='')}/{quote(name)}"
        try:
            raw = net.get_bytes(url, progress, http)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403, 404):
                continue  # restricted after all
            raise
        size += len(raw)
        content = raw.decode("utf-8", errors="replace")
        if name.endswith("_djvu.txt"):
            content = clean_ocr(content)
        if content.strip():
            parts.append(f"{name}\n\n{content}" if len(names) > 1 else content)
    return "\n\n".join(parts)
