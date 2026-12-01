import httpx
import pytest

from lectern import gutenberg, net, paths, preview, sources
from lectern.app import LecternApp, PreviewPane
from lectern.catalog import Catalog

PROSE = "It was a bright cold day in April and the clocks were striking; " * 5
FRONT = "[Illustration]\n\nCopyright 1900 by Somebody\n\nCONTENTS\n\nChapter I. 3\n\nCHAPTER I\n\n"


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    gutenberg._down_until.clear()
    yield tmp_path
    gutenberg._down_until.clear()


@pytest.fixture
def serve(data, monkeypatch):
    def install(handler):
        seen = []

        def record(request):
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(record), follow_redirects=True))
        return seen

    return install


def test_excerpt_skips_the_front_matter():
    assert preview.excerpt(FRONT + PROSE).startswith("CHAPTER I\n\nIt was a bright")
    assert preview.excerpt("Short poem\n\nby me") == "Short poem\n\nby me"
    assert preview.excerpt(PROSE * 100).endswith(preview.CLIP)


def test_gutenberg_sample_reads_only_the_start_and_uses_mirrors(serve, catalog):
    def handler(request):
        if request.url.host == "www.gutenberg.org":
            return httpx.Response(503)
        return httpx.Response(200, text=FRONT + PROSE * 5000)

    seen = serve(handler)
    book = catalog.get(84)
    assert preview.needs_network(book)
    assert "bright cold day" in preview.fetch_and_render(book).plain
    assert seen[-1].headers["Range"] == f"bytes=0-{preview.SAMPLE_BYTES - 1}"
    count = len(seen)
    assert not preview.needs_network(book) and "bright cold day" in preview.render(book).plain
    preview.sample(book)
    assert len(seen) == count  # remembered


def test_archive_sample_finds_oddly_named_files(serve):
    def handler(request):
        if request.url.path.startswith("/metadata/"):
            return httpx.Response(200, json={"result": [{"name": "a b_djvu.txt", "format": "DjVuTXT"}]})
        if request.url.path == "/download/item/a b_djvu.txt":
            return httpx.Response(206, text=PROSE)
        return httpx.Response(404)

    serve(handler)
    book = sources.make_book("archive", "item", "T", summary="A description.")
    plain = preview.fetch_and_render(book).plain
    assert "A description." in plain and "bright cold day" in plain


def test_wikisource_shows_text_and_sections(serve):
    page = f'<p>{PROSE}</p><a href="/wiki/W/One">1</a><a href="/wiki/W/Two">2</a>'
    serve(lambda request: httpx.Response(200, json={"parse": {"text": page}}))
    plain = preview.fetch_and_render(sources.make_book("wikisource", "en:W", "W")).plain
    assert "bright cold day" in plain and "2 sections" in plain and "• Two" in plain


def test_wikipedia_falls_back_to_the_page(serve):
    def handler(request):
        if request.url.params["action"] == "query":
            return httpx.Response(200, json={"query": {"pages": [{"extract": ""}]}})
        return httpx.Response(200, json={"parse": {"text": f"<p>{PROSE}</p>"}})

    serve(handler)
    assert "bright cold day" in preview.sample(sources.make_book("wikipedia", "en:X", "X"))


def test_story_shows_article_and_comments(serve):
    item = {"url": "https://x.example/a", "children": [{"author": "bob", "text": "<p>Nice"}, {"text": None}]}

    def handler(request):
        if request.url.host == "hn.algolia.com":
            return httpx.Response(200, json=item)
        return httpx.Response(200, text=f"<html><body><article><p>{PROSE}</p></article></body></html>", headers={"Content-Type": "text/html"})

    serve(handler)
    found = preview.sample(sources.make_book("hn", "1", "S"))
    assert "bright cold day" in found and "▸ bob: Nice" in found


def test_failures_are_explained_and_not_remembered(serve, catalog):
    serve(lambda request: httpx.Response(500))
    book = sources.make_book("web", "https://x.example/", "X")
    assert "No sample: x.example answered HTTP 500" in preview.fetch_and_render(book).plain
    assert preview.needs_network(book)
    serve(lambda request: httpx.Response(404))
    assert "nothing to preview" in preview.fetch_and_render(catalog.get(84)).plain


def test_summaries_are_kept_with_shelved_books(catalog):
    book = sources.make_book("arxiv", "1", "T", summary="Abstract.")
    catalog.save_remote(book)
    catalog.save_remote(sources.make_book("arxiv", "1", "T"))  # opened from elsewhere, without one
    assert catalog.find(book.id).summary == "Abstract."


def test_old_databases_gain_the_summary_column(tmp_path):
    from lectern.catalog import connect

    conn = connect(tmp_path / "old.db")
    conn.execute("ALTER TABLE remote_books DROP COLUMN summary")
    conn.commit()
    conn.close()
    Catalog(connect(tmp_path / "old.db")).save_remote(sources.make_book("web", "k", "T", summary="s"))


async def test_pane_says_that_it_is_loading(catalog, data, monkeypatch):
    import threading

    release = threading.Event()

    def sample(book):
        release.wait(5)
        return "The sample."

    monkeypatch.setattr(preview, "sample", sample)
    app = LecternApp(db_path=data / "catalog.db")
    async with app.run_test(size=(140, 30)) as pilot:
        pane = app.screen.query_one(PreviewPane)
        await pilot.pause(1.2)
        assert "loading a sample…" in str(pane.query_one("#preview-text").content)
        release.set()
        await pilot.pause(0.5)
        assert "The sample." in str(pane.query_one("#preview-text").content)
