"""What the preview pane says about a text.

Always the known facts; then a summary if the source has one; then the opening
of the text, from the saved file or a sample fetched for the purpose.
"""

from __future__ import annotations

import re

import httpx
from rich.text import Text

from lectern import activity, code, documents, github, gutenberg, htmltext, huggingface, media, mediasources, net, news, paths, remote, sources, text
from lectern.catalog import Book

PARAGRAPHS = 40
SAMPLE_BYTES = 40_000
MAX_CHARS = 6000
MAX_PAGE = 5_000_000
CLIP = " […]"

_FRONT = re.compile(
    r"^\W*(?:\[?illustration|produced by|transcribe|copyright|all rights|contents\b|printed (?:by|in)|published by|"
    r"digitized by|google|this is a digital copy|project gutenberg|the project gutenberg|e-?text|note:|title:|author:|"
    r"release date|language:|credits:|illustrated by|list of illustrations|university of|presented (?:to|by))",
    re.I,
)


def prose_start(paras: list[str]) -> int:
    """Where the text proper begins, past title pages and notices."""
    for index, para in enumerate(paras[:250]):
        words = para.split()
        readable = sum(word.strip(".,;:!?\"'“”‘’()").isalpha() for word in words)
        if len(para) >= 220 and not para.startswith(" ") and readable >= 0.75 * len(words) and not _FRONT.match(para):
            # with the heading just above
            above = paras[index - 1] if index else ""
            return index - 1 if 0 < len(above) < 80 and not _FRONT.match(above) else index
    return 0


def excerpt(raw: str) -> str:
    """The opening of a text, for reading rather than for the record."""
    if code.language(raw) is not None:
        return excerpt_plain(raw)[:MAX_CHARS]
    paras = text.paragraphs(text.strip_boilerplate(raw))
    paras = [para for para in paras if not re.match(r"\s*\[(?:illustration|_?copyright)", para, re.I)]
    chosen = paras[prose_start(paras) :][:PARAGRAPHS]
    body = "\n\n".join(chosen).strip()
    if len(body) > MAX_CHARS:
        body = body[:MAX_CHARS].rsplit(" ", 1)[0] + CLIP
    return body


def details(book: Book) -> Text:
    out = Text()
    out.append(book.short_title + "\n", style="bold")
    if book.authors:
        out.append(book.authors + "\n")
    facts = [sources.NAMES.get(book.source, book.source), book.language, book.issued]
    out.append(" · ".join(fact for fact in facts if fact) + "\n", style="dim")
    if book.subjects and book.subjects != book.summary:
        out.append(book.subjects + "\n", style="italic dim")
    if book.bookshelves:
        out.append(book.bookshelves + "\n", style="dim")
    return out


def opening(book: Book) -> str | None:
    """The beginning of a saved text."""
    path = paths.book_path(book.id)
    return excerpt(gutenberg.read_book(path)) if path.exists() else None


# -- samples ---------------------------------------------------------------


def _sample_path(book: Book):
    directory = paths.data_dir() / "previews"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{book.id}.txt"


def stored(book: Book) -> str | None:
    """A sample fetched earlier; '' if there was nothing to show."""
    try:
        return _sample_path(book).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def needs_network(book: Book) -> bool:
    if paths.book_path(book.id).exists() or stored(book) is not None:
        return False
    if media.archive_kind(book) or mediasources.handles(book.source):  # it plays: its details are all there is
        return False
    # an abstract says it all; a wiki's one-line description does not
    return not (book.source in ("arxiv", "epmc") and len(book.summary) > 200)


def sample(book: Book) -> str:
    """A bit of the text or a summary, fetched as cheaply as the source allows.

    Blocking; raises on network errors. Remembered on disk.
    """
    known = stored(book)
    if known is not None:
        return known
    with net.client() as http:
        found = text.strip_controls(_fetch(http, book)).strip()
    if len(found) > MAX_CHARS:
        found = found[:MAX_CHARS].rsplit(" ", 1)[0] + CLIP
    net.write_atomic(_sample_path(book), found.encode("utf-8", "replace"))
    return found


def _fetch(http: httpx.Client, book: Book) -> str:
    if book.source == sources.GUTENBERG:
        return excerpt(gutenberg.fetch_start(book.id, SAMPLE_BYTES))
    if book.source in sources.WIKIS:
        return _wiki_intro(http, book)
    if book.source == sources.ARCHIVE:
        return _archive_sample(http, book.key)
    if book.source == "arxiv" or book.source == "epmc":
        found = sources.lookup(http, book.source, book.key)
        return found.summary if found else ""
    if book.source == "hn":
        return _story(http, book.key)
    if book.source == "github":
        return _github(book.key)
    if book.source == "hf":
        return excerpt_plain(huggingface.fetch_text(http, book.key, brief=True))
    if book.source == sources.WEB:
        return _page(http, book.key)
    return ""


def excerpt_plain(content: str) -> str:
    return "\n\n".join(text.paragraphs(content)[: 3 * PARAGRAPHS])


def _github(key: str) -> str:
    if github.listing(key):
        return "Press enter to look inside."
    return excerpt_plain(github.fetch_text(key, brief=True))


def _wiki_intro(http: httpx.Client, book: Book) -> str:
    language, _, title = book.key.partition(":")
    api = sources.wiki_api(book.source, language)
    common = {"format": "json", "formatversion": "2", "redirects": "1"}
    if book.source == "wikipedia":
        data = remote.get_json(
            http, api, common | {"action": "query", "prop": "extracts", "exintro": "1", "explaintext": "1", "titles": title},
            max_wait=10,
        )
        extract = (data.get("query", {}).get("pages") or [{}])[0].get("extract") or ""
        if len(extract) > 200:
            return extract
    # Other wikis keep their text in templates, which extracts leave out.
    data = remote.get_json(http, api, common | {"action": "parse", "prop": "text", "page": title}, max_wait=10)
    content, links = htmltext.convert(data.get("parse", {}).get("text", ""))
    body = excerpt(content)
    chapters = htmltext.subpages(links, title)
    if chapters and len(body) < MAX_CHARS // 2:
        names = "\n".join(f"  • {chapter[len(title) + 1 :]}" for chapter in chapters[:60])
        body += f"\n\n{len(chapters)} sections:\n\n{names}"
    return body


def _archive_sample(http: httpx.Client, identifier: str) -> str:
    raw = net.get_start(f"https://archive.org/download/{identifier}/{identifier}_djvu.txt", SAMPLE_BYTES, http)
    if raw is None:  # named otherwise: ask which texts there are
        data = remote.get_json(http, f"https://archive.org/metadata/{identifier}/files", max_wait=10)
        names = sources.archive_files(data.get("result") or [])
        if names:
            raw = net.get_start(f"https://archive.org/download/{identifier}/{httpx.URL('/' + names[0]).raw_path.decode()[1:]}", SAMPLE_BYTES, http)
    return excerpt(sources.clean_ocr(raw.decode("utf-8", "ignore"))) if raw else ""


def _page(http: httpx.Client, url: str) -> str:
    document = net.get_document(url, http=http, max_bytes=MAX_PAGE)
    if document.data[:5] == b"%PDF-":
        return excerpt(documents.extract(document).content)
    return excerpt(documents.extract(document).content) or ""


def _story(http: httpx.Client, identifier: str) -> str:
    item = news.get_item(http, identifier)
    parts = []
    if item.get("text"):
        parts.append(documents.fragment_text(item["text"]).strip())
    if item.get("url"):
        parts.append(item["url"])
        try:
            parts.append(_page(http, item["url"])[: MAX_CHARS // 2])
        except (httpx.HTTPError, httpx.InvalidURL, net.TooLarge, net.BookNotAvailable, documents.IsFeed):
            parts.append("[The article cannot be previewed.]")
    comments = [c for c in item.get("children") or [] if c.get("text")][:4]
    if comments:
        parts.append("COMMENTS")
        for comment in comments:
            body = documents.fragment_text(comment["text"]).strip()
            parts.append(f"▸ {comment.get('author') or '?'}: {body[:500]}" + (CLIP if len(body) > 500 else ""))
    return "\n\n".join(part for part in parts if part)


# -- rendering -------------------------------------------------------------


def render(book: Book, sampled: str | None = None, note: str = "") -> Text:
    """The whole preview. ``note`` says why there is no more, or what is loading."""
    out = details(book)
    body = opening(book)
    local = body is not None
    if body is None:
        body = sampled if sampled is not None else stored(book) or ""
    summary = book.summary.strip()
    if summary and summary[:80] not in body:
        out.append("\n" + summary + "\n")
    if body:
        label = "saved on this computer" if local else "from the beginning"
        out.append(f"\n{label}\n\n", style="green" if local else "dim")
        out.append(body + "\n")
    if note:
        out.append(f"\n{note}\n", style="italic dim")
    elif not body and not summary and (sampled is not None or stored(book) is not None):
        out.append("\nThis source offers nothing to preview; press enter to read.\n", style="italic dim")
    return out


def fetch_and_render(book: Book) -> Text:
    """The preview with a sample; failures are explained in it. Blocking."""
    try:
        activity.report("fetching a sample")
        return render(book, sample(book))
    except net.BookNotAvailable:
        return render(book, "")
    except Exception as exc:  # whatever goes wrong, the pane should say so
        return render(book, note=f"No sample: {net.describe(exc)}")
