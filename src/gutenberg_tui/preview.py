"""What the preview pane says about a text."""

from __future__ import annotations

from rich.text import Text

from gutenberg_tui import gutenberg, net, paths, remote, sources, text
from gutenberg_tui.catalog import Book

PARAGRAPHS = 60
_intros: dict[int, str] = {}


def details(book: Book) -> Text:
    out = Text()
    out.append(book.short_title + "\n", style="bold")
    if book.authors:
        out.append(book.authors + "\n")
    facts = [sources.NAMES.get(book.source, book.source), book.language, book.issued]
    out.append(" · ".join(fact for fact in facts if fact) + "\n", style="dim")
    if book.subjects and book.subjects != book.summary:
        out.append(book.subjects + "\n", style="italic dim")
    return out


def opening(book: Book) -> str | None:
    """The beginning of a saved text."""
    path = paths.book_path(book.id)
    if not path.exists():
        return None
    paras = text.paragraphs(text.strip_boilerplate(gutenberg.read_book(path)))
    return "\n\n".join(paras[:PARAGRAPHS])


def intro(book: Book) -> str:
    """A summary, fetched if the source offers one cheaply. Blocking."""
    if book.summary:
        return book.summary
    if book.source not in sources.WIKIS:
        return ""
    if book.id not in _intros:
        language, _, title = book.key.partition(":")
        with net.client() as http:
            data = remote.get_json(
                http, sources.wiki_api(book.source, language),
                {
                    "action": "query", "format": "json", "formatversion": "2", "prop": "extracts", "exintro": "1",
                    "explaintext": "1", "redirects": "1", "titles": title,
                },
                max_wait=0,  # a preview is not worth waiting for
            )
        pages = data.get("query", {}).get("pages", [{}])
        _intros[book.id] = text.strip_controls(pages[0].get("extract") or "")
    return _intros[book.id]


def needs_network(book: Book) -> bool:
    return (
        book.source in sources.WIKIS and not book.summary and book.id not in _intros
        and not paths.book_path(book.id).exists()
    )


def render(book: Book, extra: str = "") -> Text:
    """The whole preview. ``extra`` replaces the summary if it is given."""
    out = details(book)
    body = opening(book)
    label = "saved on this computer"
    if body is None:
        body, label = extra or book.summary or _intros.get(book.id, ""), ""
    out.append("\n")
    if label:
        out.append(label + "\n\n", style="green")
    out.append(body or "No preview; press enter to read.", style="" if body else "dim")
    return out
