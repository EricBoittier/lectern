"""Where texts come from: Gutenberg, MediaWiki sites and the Internet Archive.

Gutenberg is searched in the local catalogue; every other source is searched
online. ``fetch`` downloads the text of a book from whichever source it has.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx

from lectern import activity, browsers, docs, documents, feeds, github, gutenberg, holdings, htmltext, huggingface, images, mail, mediasources, net, news, newsdesk, papers, remote, websearch
from lectern import query as queries
from lectern.catalog import Book
from lectern.net import BookNotAvailable, Progress
from lectern.query import Query
from lectern.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

MAX_SUBPAGES = 200
MAX_ARCHIVE_BYTES = 10_000_000
# Collections of the Internet Archive that consist of pictures more than text.
PICTURE_COLLECTIONS = (
    "comics", "comics_inbox", "manga_library", "magazine_rack", "strategyguides", "folkscanomy_games", "gamebooks",
    "manuals", "deemphasize", "softwarelibrary", "newspapers", "image", "tvnews",
)
SECTION_PAUSE = 1.0  # seconds between requests for the sections of one work

GUTENBERG = "gutenberg"
ARCHIVE = "archive"
WIKIS = {"wikipedia": "Wikipedia", "wikisource": "Wikisource", "wikibooks": "Wikibooks"}
FEEDS = "feeds"
MAIL = mail.SOURCE
LIBRARY = holdings.LIBRARY
WEB = "web"
WEBSEARCH = websearch.SOURCE
BROWSER = browsers.SOURCE
# The sources that can be searched, in the order of the tabs.
SEARCHABLE = {
    GUTENBERG: "Gutenberg", **WIKIS, ARCHIVE: "Internet Archive",
    "arxiv": "arXiv", "epmc": "Europe PMC", "hn": "Hacker News", **newsdesk.NAMES, "github": "GitHub",
    "hf": "Hugging Face", FEEDS: "Feeds", MAIL: "Mail", "docs": "Docs", LIBRARY: holdings.NAME,
    WEBSEARCH: websearch.NAME, BROWSER: browsers.NAME, **images.NAMES, **mediasources.NAMES,
}
# YouTube is searchable only with yt-dlp on the PATH (mediasources.configure), but always has a name.
NAMES = {**SEARCHABLE, WEB: "Web", mediasources.YOUTUBE: mediasources.YOUTUBE_NAME}
# The filters each source understands; see query.unsupported.
SUPPORTED = {
    **{wiki: ("sort", "fields", "exclusion") for wiki in WIKIS},
    ARCHIVE: ("dates", "lang", "sort", "fields", "exclusion"),
    "arxiv": ("dates", "sort", "fields", "exclusion"),
    "epmc": ("dates", "lang", "sort", "fields", "exclusion"),
    "hn": ("dates", "sort", "fields", "exclusion"),
    "github": ("dates", "lang", "sort", "fields", "exclusion"),
    "hf": ("sort", "fields"),
    FEEDS: ("dates", "sort", "fields", "exclusion"),
    "docs": ("lang", "exclusion"),
    MAIL: ("dates", "sort", "fields", "exclusion"),
    LIBRARY: ("dates", "lang", "sort", "fields", "exclusion"),
    WEBSEARCH: ("exclusion",),
    BROWSER: ("dates", "sort", "fields", "exclusion"),
    **newsdesk.SUPPORTED,
    **{source: ("exclusion",) for source in images.NAMES},
    **mediasources.SUPPORTED,
}
# Sources that have something to show without a query.
ALWAYS_LISTED = {GUTENBERG, "hn", "github", "hf", FEEDS, "docs", MAIL, LIBRARY, BROWSER, *newsdesk.NAMES, *images.NAMES, *mediasources.NAMES}
# Sources whose long works are split into subpages (Dracula/Chapter 1, ...).
SPLIT_WORKS = {"wikisource", "wikibooks"}

_LANGUAGE = re.compile(r"[a-z]{2,3}(-[a-z]{2,10})*")


def valid_language(code: str) -> bool:
    """Whether ``code`` is safe to use as a wiki subdomain, such as ``en``."""
    return code == "simple" or _LANGUAGE.fullmatch(code) is not None


# -- search ----------------------------------------------------------------


def search(
    source: str,
    query: str | Query,
    language: str = "en",
    tick: Tick = no_tick,
    subscriptions: list[feeds.Feed] | None = None,
    warn: Callable[[str], None] = lambda message: None,
) -> list[Book]:
    """Search an online source. Blocking; raises on network errors.

    ``tick`` is called while waiting and may raise to abandon the search.
    ``warn`` is told about partial failures.
    """
    query = queries.parse(query)
    ignored = queries.unsupported(query, *SUPPORTED.get(source, ()))
    if ignored:
        warn(f"{NAMES[source]} cannot filter by {', '.join(ignored)}; ignored")
    if source == MAIL:
        return mail.search(None, query, tick, warn)
    if source == FEEDS:
        return feeds.latest(subscriptions or [], query, tick, warn)
    if source == LIBRARY:
        return holdings.search(query, tick, warn)
    if source == BROWSER:
        return browsers.search(query, tick, warn)
    if source == WEBSEARCH:
        return websearch.search(query.raw, tick)
    if images.handles(source):
        return images.search(source, " ".join(query.words), tick, warn)
    if mediasources.handles(source):  # without words, what each features
        with net.client() as http:
            return mediasources.search(http, source, query, tick, warn)
    if not query.words and not (source in ("arxiv", "epmc", ARCHIVE) and not query.empty) and source not in ALWAYS_LISTED:
        return []
    if source == "github":
        return github.search(query, tick)
    if source == "docs":
        with net.client() as http:
            return docs.search(http, query, tick, warn)
    if newsdesk.handles(source):
        with net.client() as http:
            return newsdesk.search(http, source, query, tick, warn)
    with net.client() as http:
        if source in WIKIS:
            return _search_wiki(http, source, query, language, tick)
        if source == ARCHIVE:
            return _search_archive(http, query, tick)
        searches = {
            "arxiv": papers.search_arxiv, "epmc": papers.search_epmc, "hn": news.search, "hf": huggingface.search,
        }
        if source in searches:
            return searches[source](http, query, tick)
    raise ValueError(f"unknown source {source!r}")


def wiki_api(source: str, language: str) -> str:
    if not valid_language(language):
        raise ValueError(f"invalid language code {language!r}")
    return f"https://{language}.{source}.org/w/api.php"


def _wiki_query(query: Query) -> str:
    """The query in CirrusSearch syntax."""
    out = []
    for term in query.terms:
        content = f'"{term.text}"' if term.phrase or term.exact or len(term.words) > 1 else term.text
        out.append(("-" if term.negated else "") + ("intitle:" if term.field == "title" else "") + content)
    return " ".join(out)


def _search_wiki(http: httpx.Client, source: str, query: Query, language: str, tick: Tick) -> list[Book]:
    data = remote.get_json(
        http,
        wiki_api(source, language),
        {
            "action": "query", "format": "json", "formatversion": "2",
            "generator": "search", "gsrsearch": _wiki_query(query), "gsrlimit": str(SEARCH_LIMIT),
            "gsrsort": {"new": "last_edit_desc", "old": "last_edit_asc"}.get(query.sort, "relevance"),
            "gsrnamespace": "0", "prop": "description|info",
        },
        tick, MAX_SEARCH_WAIT,
    )
    if "error" in data:
        raise RuntimeError(data["error"].get("info", "search failed"))
    pages = data.get("query", {}).get("pages", [])
    pages.sort(key=lambda page: page.get("index", 0))
    return [
        make_book(
            source, f"{language}:{page['title']}", page["title"],
            subjects=page.get("description", ""), language=language,
            issued=page.get("touched", "")[:10],
        )
        for page in pages
    ]


# kind:audio and kind:video search the Archive's recordings and films, to play (see media).
ARCHIVE_MEDIA = {"audio": "audio OR etree", "music": "audio OR etree", "video": "movies", "movies": "movies", "film": "movies"}


def archive_query(query: str | Query) -> str:
    """Every word must occur in the title, creator or subject."""
    query = queries.parse(query)
    terms = []
    for term in query.terms:
        for value in [term.text] if term.phrase else term.words:
            names = [{"title": "title", "author": "creator", "subject": "subject"}[term.field]] if term.field else ("title", "creator", "subject")
            terms.append(("NOT " if term.negated else "") + "(" + " OR ".join(f'{name}:"{value}"' for name in names) + ")")
    if query.dated:
        first, last = query.span
        terms.append(f"date:[{first.isoformat()} TO {last.isoformat()}]")
    if query.language:
        terms.append(f"language:({query.language})")
    playing = ARCHIVE_MEDIA.get(query.kind)
    terms += [
        f"mediatype:({playing})" if playing else "mediatype:texts",
        *([] if playing else ["(format:DjVuTXT OR collection:gutenberg)"]),  # with a text to read
        "NOT access-restricted-item:true",  # lending library, not downloadable
        "NOT item_size:[2000000000 TO 99999999999999]",  # dumps of whole collections
    ]
    if query.kind != "any" and not playing:
        terms.append(f"NOT collection:({' OR '.join(PICTURE_COLLECTIONS)})")
    return " AND ".join(terms)


def _rank_archive(books: list[Book], query: Query) -> list[Book]:
    """Matches in the title first, then the author; popular ones first in each."""
    words = [word.lower() for word in query.words]

    def rank(book: Book) -> int:
        if all(word in book.title.lower() for word in words):
            return 0
        return 1 if all(word in f"{book.title} {book.authors}".lower() for word in words) else 2

    return sorted(books, key=rank)


def _joined(value) -> str:
    return "; ".join(map(str, value)) if isinstance(value, list) else str(value or "")


def _playing(mediatype) -> str:
    """The mediatype of an Archive item that plays (audio, etree, movies), kept in its bookshelves; else ""."""
    value = _joined(mediatype)
    return value if value in ("audio", "etree", "movies") else ""


def _search_archive(http: httpx.Client, query: Query, tick: Tick) -> list[Book]:
    order = {"new": "date desc", "old": "date asc", "title": "titleSorter asc"}.get(query.sort, "downloads desc")
    data = remote.get_json(
        http,
        "https://archive.org/advancedsearch.php",
        [("q", archive_query(query))]
        + [("fl[]", f) for f in ("identifier", "title", "creator", "language", "date", "subject", "description", "mediatype")]
        + [("sort[]", order), ("rows", str(2 * SEARCH_LIMIT)), ("output", "json")],
        tick, MAX_SEARCH_WAIT,
    )
    books = [
        make_book(
            ARCHIVE, doc["identifier"], _joined(doc.get("title")) or doc["identifier"],
            authors=_joined(doc.get("creator")), language=_joined(doc.get("language")),
            subjects=_joined(doc.get("subject")), issued=_joined(doc.get("date"))[:10],
            summary=documents.fragment_text(_joined(doc.get("description")))[:4000],
            bookshelves=_playing(doc.get("mediatype")),
        )
        for doc in data.get("response", {}).get("docs", [])
    ]
    return (_rank_archive(books, query) if query.sort == "relevance" else books)[:SEARCH_LIMIT]


# -- fetch -----------------------------------------------------------------


def fetch(book: Book, dest: Path, progress: Progress | None = None) -> Path:
    """Download the text of ``book`` to ``dest``."""
    if book.source == GUTENBERG:
        return gutenberg.fetch_book(book.id, dest, progress)

    def tick() -> None:
        if progress:
            progress(0, None)  # lets the caller cancel

    if book.source == MAIL:
        return mail.save(book.key, dest, tick)
    picture = images.result_of(book)
    if picture is not None:  # an image read as a text: what is known of it
        return net.write_atomic(dest, images.describe(picture).plain.encode("utf-8", "replace"))
    if mediasources.handles(book.source):  # music or video read as a text: what is known of it
        return net.write_atomic(dest, mediasources.text_of(book).encode("utf-8", "replace"))
    if book.source == LIBRARY:
        content = holdings.fetch_text(book.key, tick)
        if not content.strip():
            raise BookNotAvailable(book.title)
        return net.write_atomic(dest, content.encode("utf-8", "replace"))
    with net.client() as http:
        if book.source in WIKIS:
            content = _wiki_text(http, book, progress)
        elif book.source == ARCHIVE:
            content = _archive_text(http, book.key, progress)
        elif book.source == "arxiv":
            content = f"{book.title}\n\n{papers.arxiv_text(http, book.key, progress, tick)}"
        elif book.source == "epmc":
            content = papers.epmc_text(http, book.key, tick)
        elif book.source == "hn":
            content = news.fetch_text(http, book.key, progress, tick)
        elif book.source == "github":
            content = github.fetch_text(book.key, tick)
        elif book.source == "hf":
            content = huggingface.fetch_text(http, book.key, tick)
        elif book.source == "docs":
            content = docs.fetch_text(http, book.key, tick, progress)
        elif newsdesk.handles(book.source):
            content = newsdesk.fetch_text(http, book.source, book.key, progress, tick)
        elif book.source == WEB:
            content = _web_text(http, book, progress, tick)
        else:
            raise ValueError(f"unknown source {book.source!r}")
    if not content.strip():
        raise BookNotAvailable(book.url)
    return net.write_atomic(dest, content.encode("utf-8", "replace"))


def _wiki_page(http: httpx.Client, api: str, title: str, tick: Tick = no_tick) -> tuple[str, str, list[str]]:
    """The title (after redirects), text and links of a wiki page."""
    data = remote.get_json(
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
    content, links = htmltext.convert(page["text"], figures=True)
    return page["title"], content, links


def _wiki_text(http: httpx.Client, book: Book, progress: Progress | None) -> str:
    language, _, name = book.key.partition(":")
    api = wiki_api(book.source, language)
    title, content, links = _wiki_page(http, api, name)
    parts = [f"{title}\n\n{content}"]
    if book.source in SPLIT_WORKS:
        chapters = htmltext.subpages(links, title)
        for number, chapter in enumerate(chapters[:MAX_SUBPAGES]):

            def tick(done: int = number) -> None:
                if progress:
                    progress(done, min(len(chapters), MAX_SUBPAGES))

            activity.report(f"section {number + 1} of {min(len(chapters), MAX_SUBPAGES)}: {chapter[len(title) + 1:]}")
            remote.wait(SECTION_PAUSE, tick)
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
    data = remote.get_json(http, f"https://archive.org/metadata/{quote(identifier, safe='')}/files")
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


# -- the web ---------------------------------------------------------------


def _web_text(http: httpx.Client, book: Book, progress: Progress | None, tick: Tick) -> str:
    inline = feeds.full_content.get(book.key)
    if inline is not None:
        content = documents.fragment_text(inline)
        if len(content) >= feeds.MIN_FULL_CONTENT:
            return f"{book.title}\n\n{content}"
    extracted = documents.extract(net.get_document(book.key, progress, http), tick)
    return _with_title(extracted.title or book.title, extracted.content)


def _with_title(title: str, content: str) -> str:
    if title and not content.lstrip().lower().startswith(title.lower()):
        return f"{title}\n\n{content}"
    return content


def normalise_url(value: str) -> str:
    """Add a missing scheme; refuse anything but http and https."""
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in value):
        raise ValueError("that is not a web address")
    if "." not in parts.hostname and parts.hostname != "localhost":
        raise ValueError("that is not a web address, DOI or arXiv number")
    return value


def _doi(doi: str) -> tuple[str, str]:
    match = re.fullmatch(rf"(?i)10\.48550/arxiv\.({papers.ARXIV_ID.pattern})", doi)
    return ("arxiv", match.group(1)) if match else ("doi", doi)


def recognise(value: str) -> tuple[str, str] | None:
    """The (source, key) of an address that a source handles better than the web."""
    value = value.strip()
    arxiv = re.fullmatch(rf"(?i:arxiv:)?\s*({papers.ARXIV_ID.pattern})", value)
    if arxiv:
        return "arxiv", arxiv.group(1)
    bare_doi = re.sub(r"(?i)^doi:\s*", "", value)
    if bare_doi.startswith("10.") and papers.find_doi(bare_doi):
        return _doi(papers.find_doi(bare_doi) or "")
    if re.fullmatch(r"(?i)pmc\d+", value):
        return "epmc", value.upper()
    try:
        parts = urlsplit(normalise_url(value))
        manual = docs.recognise(normalise_url(value)) if "://" in value or "." in value else None
    except ValueError:
        return None
    if manual:
        return "docs", manual
    host = (parts.hostname or "").removeprefix("www.")
    path = unquote(parts.path)
    if host in ("doi.org", "dx.doi.org"):
        doi = papers.find_doi(path)
        return _doi(doi) if doi else None
    if host == "arxiv.org" or host.endswith(".arxiv.org"):
        match = re.match(rf"/(?:abs|pdf|html)/({papers.ARXIV_ID.pattern})", path)
        return ("arxiv", match.group(1)) if match else None
    if host in ("pmc.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov", "europepmc.org"):
        match = re.search(r"(PMC\d+)", path)
        return ("epmc", match.group(1)) if match else None
    if host == "github.com":
        key = github.recognise(path)
        return ("github", key) if key else None
    if host in ("huggingface.co", "hf.co"):
        return huggingface.recognise(path)
    social = newsdesk.recognise(host, path)
    if social:
        return social
    if host == "news.ycombinator.com":
        identifier = parse_qs(parts.query).get("id", [""])[0]
        return ("hn", identifier) if identifier.isdecimal() else None
    if host == "archive.org":
        match = re.match(r"/details/([^/]+)", path)
        return (ARCHIVE, match.group(1)) if match else None
    if host == "gutenberg.org":
        match = re.match(r"/ebooks/(\d+)", path)
        return (GUTENBERG, match.group(1)) if match else None
    wiki = re.fullmatch(r"([a-z-]+)(?:\.m)?\.(wikipedia|wikisource|wikibooks)\.org", host)
    if wiki and valid_language(wiki.group(1)) and path.startswith("/wiki/"):
        return wiki.group(2), f"{wiki.group(1)}:{path[len('/wiki/'):].replace('_', ' ')}"
    return None


def open_location(value: str, dest_for: Callable[[int], Path], progress: Progress | None = None) -> Book:
    """The text at a URL, DOI or arXiv number. Blocking.

    Web pages are saved to ``dest_for(book.id)``, as they have to be downloaded
    to learn their title. Gutenberg books carry only their number.
    """
    known = recognise(value)

    def tick() -> None:
        if progress:
            progress(0, None)

    if known:
        source, key = known
        if source == GUTENBERG:
            return Book(int(key), f"Gutenberg book {key}", "", "", "", "", "")
        if source in WIKIS:
            return make_book(source, key, key.partition(":")[2], language=key.partition(":")[0])
        if source in ("github", "hf"):
            return make_book(source, key, key.partition(":")[2])
        if source == "docs":
            return docs.book_for(key)
        if newsdesk.handles(source):
            return newsdesk.book_for(source, key)
        with net.client() as http:
            if source == "doi":
                found = papers.lookup_doi(http, key, tick)
                if found:
                    return found
                value = f"https://doi.org/{key}"  # the publisher's page, then
            elif source == "hn":
                return news.story_book(news.get_item(http, key, tick), key)
            elif source == ARCHIVE:
                meta = remote.get_json(http, f"https://archive.org/metadata/{quote(key, safe='')}/metadata", tick=tick)
                meta = meta.get("result") or {}
                return make_book(
                    ARCHIVE, key, _joined(meta.get("title")) or key, authors=_joined(meta.get("creator")), bookshelves=_playing(meta.get("mediatype")),
                )
            else:
                books = {"arxiv": papers.search_arxiv, "epmc": papers.search_epmc}[source](http, key, tick)
                if not books and source == "arxiv":  # too new to be registered; the paper itself may be there
                    return make_book(source, key, f"arXiv:{key}")
                if not books:
                    raise BookNotAvailable(key)
                return books[0]
    url = normalise_url(value)
    document = net.get_document(url, progress)
    extracted = documents.extract(document, tick)
    title = extracted.title or unquote(urlsplit(url).path.rstrip("/").rpartition("/")[2]) or url
    book = make_book(WEB, url, title, authors=urlsplit(document.url).hostname or "")
    net.write_atomic(dest_for(book.id), _with_title(book.title, extracted.content).encode("utf-8", "replace"))
    return book


def lookup(http: httpx.Client, source: str, key: str) -> Book | None:
    """One paper by its number, with its abstract."""
    found = {"arxiv": papers.search_arxiv, "epmc": papers.search_epmc}[source](http, key)
    return found[0] if found else None
