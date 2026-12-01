import httpx
import pytest

from gutenberg_tui import net, sources
from gutenberg_tui.catalog import Book, Catalog
from gutenberg_tui.shelf import Shelf


@pytest.fixture
def serve(monkeypatch):
    monkeypatch.setattr(sources, "SECTION_PAUSE", 0)
    monkeypatch.setattr(sources, "_wait", lambda seconds, tick: tick())

    def install(handler):
        monkeypatch.setattr(
            net, "client", lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
        )

    return install


def wiki_handler(pages):
    def handler(request):
        title = request.url.params["page"]
        if title not in pages:
            return httpx.Response(200, json={"error": {"code": "missingtitle", "info": "?"}})
        return httpx.Response(200, json={"parse": {"title": title, "text": pages[title]}})

    return handler


def test_wiki_search_is_ordered(serve):
    def handler(request):
        assert request.url.host == "fr.wikipedia.org"
        pages = [{"title": "B", "index": 2}, {"title": "A b", "index": 1, "description": "first"}]
        return httpx.Response(200, json={"query": {"pages": pages}})

    serve(handler)
    books = sources.search("wikipedia", "x", "fr")
    assert [b.title for b in books] == ["A b", "B"]
    assert books[0].subjects == "first" and books[0].id < 0
    assert books[0].url == "https://fr.wikipedia.org/wiki/A_b"


def test_language_cannot_redirect_to_another_host():
    for bad in ("evil.com/", "en.evil", "", "en#", "EN", "a" * 30):
        assert not sources.valid_language(bad)
        with pytest.raises(ValueError):
            sources._wiki_api("wikipedia", bad)
    assert all(map(sources.valid_language, ("en", "simple", "zh-yue")))


def test_wikisource_collects_chapters(serve, tmp_path):
    serve(wiki_handler({
        "Work": '<p>Intro</p><a href="/wiki/Work/One">1</a><a href="/wiki/Work/Gone">x</a><a href="/wiki/Work/Two">2</a>',
        "Work/One": "<p>First.</p>",
        "Work/Two": "<p>Second.</p>",
    }))
    book = sources._remote_book("wikisource", "en:Work", "Work")
    seen = []
    content = sources.fetch(book, tmp_path / "w.txt", lambda d, t: seen.append((d, t))).read_text()
    assert content.index("Intro") < content.index("First.") < content.index("Second.")
    assert (2, 3) in seen


def test_missing_wiki_page(serve, tmp_path):
    serve(wiki_handler({}))
    with pytest.raises(net.BookNotAvailable):
        sources.fetch(sources._remote_book("wikipedia", "en:No", "No"), tmp_path / "n.txt")


def test_rate_limit_is_waited_out(serve, tmp_path):
    answers = [httpx.Response(429, headers={"Retry-After": "7"})]
    page = wiki_handler({"T": "<p>ok</p>"})
    serve(lambda request: answers.pop() if answers else page(request))
    path = sources.fetch(sources._remote_book("wikipedia", "en:T", "T"), tmp_path / "t.txt")
    assert "ok" in path.read_text()


def test_long_rate_limit_is_reported(serve, tmp_path):
    serve(lambda request: httpx.Response(429, headers={"Retry-After": "3600"}))
    with pytest.raises(httpx.HTTPStatusError) as info:
        sources.search("wikipedia", "x")
    assert "3600 s" in net.describe(info.value)


def test_download_can_be_cancelled(serve, tmp_path):
    serve(wiki_handler({"W": '<a href="/wiki/W/1">1</a>', "W/1": "<p>x</p>"}))

    def cancel(done, total):
        raise net.Cancelled

    with pytest.raises(net.Cancelled):
        sources.fetch(sources._remote_book("wikisource", "en:W", "W"), tmp_path / "w.txt", cancel)
    assert list(tmp_path.iterdir()) == []


def test_archive_query_escapes_lucene_syntax():
    query = sources.archive_query('AND foo:("bar*')
    assert query.startswith('(title:"AND" OR creator:"AND" OR subject:"AND") AND (title:"foo"')
    assert "access-restricted-item" in query


def test_archive_picks_public_text_files():
    files = [
        {"name": "b_djvu.txt", "format": "DjVuTXT"},
        {"name": "a_djvu.txt", "format": "DjVuTXT"},
        {"name": "p_djvu.txt", "format": "DjVuTXT", "private": "true"},
        {"name": "n.txt", "format": "Text"},
    ]
    assert sources.archive_files(files) == ["a_djvu.txt", "b_djvu.txt"]
    assert sources.archive_files(files[2:]) == ["n.txt"]
    assert sources.archive_files([{"name": "x.pdf", "format": "Text PDF"}]) == []


def test_archive_fetch(serve, tmp_path):
    def handler(request):
        if request.url.path.startswith("/metadata/"):
            return httpx.Response(200, json={"result": [{"name": "x_djvu.txt", "format": "DjVuTXT"}]})
        return httpx.Response(200, content="many  flor- \nists grow".encode())

    serve(handler)
    path = sources.fetch(sources._remote_book("archive", "x", "X"), tmp_path / "x.txt")
    assert path.read_text() == "many florists grow"


def test_remote_book_on_shelf_survives_catalogue_refresh(catalog, csv_path):
    shelf = Shelf(catalog.conn)
    book = sources._remote_book("archive", "x", "X", authors="Y")
    catalog.save_remote(book)
    assert shelf.add(book.id) and shelf.add(84)
    Catalog(catalog.conn).import_csv(csv_path)
    by_id = {entry.book.id: entry.book for entry in shelf.list()}
    assert by_id[book.id] == book
    assert isinstance(by_id[84], Book) and by_id[84].source == "gutenberg"
    shelf.remove(book.id)
    assert [entry.book.id for entry in shelf.list()] == [84]
