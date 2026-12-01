import httpx
import pytest

from gutenberg_tui import feeds, net, news, sources, standardebooks
from gutenberg_tui.feeds import Feed, Feeds

RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<title>Blog &amp; Co</title>
<item><title>Old [1999]</title><link>https://b.example/old</link><pubDate>Fri, 01 Jan 1999 10:00:00 +0100</pubDate></item>
<item><title>New</title><link>/new</link><pubDate>Mon, 02 Jan 2023 10:00:00 GMT</pubDate><content:encoded>&lt;p&gt;LONG&lt;/p&gt;</content:encoded></item>
<item><title>Bad</title><link>javascript:alert(1)</link></item></channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom</title><entry><title type="html">A &lt;b&gt;bold&lt;/b&gt;</title>
<link rel="self" href="https://a.example/self"/><link href="https://a.example/1"/><updated>2023-06-01T00:00:00Z</updated></entry></feed>"""


@pytest.fixture
def serve(monkeypatch):
    feeds.full_content.clear()

    def install(pages):
        def handler(request):
            body = pages.get(str(request.url))
            return httpx.Response(404) if body is None else httpx.Response(200, content=body)

        monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True))

    return install


def test_parse_rss_and_atom():
    title, items = feeds.parse(RSS, "https://b.example/rss")
    assert title == "Blog & Co"
    assert [(b.title, b.key, b.issued) for _, b in items] == [
        ("Old [1999]", "https://b.example/old", "1999-01-01"), ("New", "https://b.example/new", "2023-01-02"),
    ]
    title, items = feeds.parse(ATOM, "https://a.example/")
    assert [(b.title, b.key) for _, b in items] == [("A bold", "https://a.example/1")]


def test_latest_is_sorted_filtered_and_tolerates_broken_feeds(serve):
    serve({"https://b.example/rss": RSS, "https://a.example/": ATOM})
    subs = [Feed("https://b.example/rss", "B"), Feed("https://a.example/", "A"), Feed("https://gone.example/", "Gone")]
    warnings = []
    books = sources.search("feeds", "", subscriptions=subs, warn=warnings.append)
    assert [b.title for b in books] == ["A bold", "New", "Old [1999]"]
    assert len(warnings) == 1 and "Gone" in warnings[0]
    assert [b.title for b in feeds.latest(subs, "blog new")] == ["New"]
    with pytest.raises(net.ServiceUnavailable):
        feeds.latest(subs[2:])


def test_subscribe_discovers_the_feed(serve):
    serve({
        "https://b.example/": b'<html><head><link rel="alternate" type="application/rss+xml" href="/rss"></head></html>',
        "https://b.example/rss": RSS, "https://plain.example/": b"<html><body>no</body></html>",
    })
    assert feeds.subscribe("https://b.example/") == Feed("https://b.example/rss", "Blog & Co")
    with pytest.raises(ValueError):
        feeds.subscribe("https://plain.example/")


def test_subscriptions(conn):
    store = Feeds(conn)
    store.add(Feed("u", "b"))
    store.add(Feed("v", "A"))
    assert [f.title for f in store.list()] == ["A", "b"]
    store.remove("u")
    assert [f.url for f in store.list()] == ["v"]


def test_full_feed_content_needs_no_request(serve, tmp_path):
    serve({})
    feeds.full_content["https://b.example/x"] = "<p>" + "text " * 600 + "</p>"
    path = sources.fetch(sources.make_book("web", "https://b.example/x", "X"), tmp_path / "x.txt")
    assert path.read_text().startswith("X\n\ntext")


def test_hacker_news_article_and_comments(serve, tmp_path):
    item = {
        "title": "Story", "points": 3, "author": "ann", "url": "https://s.example/a", "children": [
            {"author": "bob", "text": "<p>First<p>more", "children": [{"author": "cy", "text": "Reply &gt; x", "children": []}]},
            {"author": None, "text": None, "children": []},
        ],
    }
    import json

    serve({"https://hn.algolia.com/api/v1/items/7": json.dumps(item).encode()})
    content = sources.fetch(sources.make_book("hn", "7", "Story"), tmp_path / "7.txt").read_text()
    assert "could not be loaded" in content  # the article, not the discussion
    assert "COMMENTS (2)" in content
    assert "  ▸ bob\n" in content and "    ▸ cy\n    Reply > x" in content
    with pytest.raises(net.BookNotAvailable):
        news.get_item(net.client(), "../x")


def test_standard_ebooks_parsing():
    results = b"""<ol><li typeof="schema:Book" about="/ebooks/bram-stoker/dracula"><p><a><span property="schema:name">Dracula</span></a></p>
    <p class="author"><a><span property="schema:name">Bram Stoker</span></a></p></li></ol>"""
    books = standardebooks.parse_results(results)
    assert [(b.key, b.title, b.authors) for b in books] == [("bram-stoker/dracula", "Dracula", "Bram Stoker")]
    page = b"""<html><head><title>t</title></head><body><section id="titlepage"><p>no</p></section><section id="imprint"><p>no</p></section>
    <section id="chapter-1"><h2>I</h2><p>Text \xe2\x81\xa0here.</p></section><section id="colophon"><p>no</p></section></body></html>"""
    assert standardebooks.page_text(page) == "I\n\nText here.\n"


@pytest.mark.parametrize("value, expected", [
    ("1706.03762", ("arxiv", "1706.03762")),
    ("arXiv:hep-th/9711200", ("arxiv", "hep-th/9711200")),
    ("https://arxiv.org/pdf/1207.7214v2", ("arxiv", "1207.7214v2")),
    ("https://doi.org/10.1038/nature12373", ("openalex", "10.1038/nature12373")),
    ("doi:10.1038/nature12373", ("openalex", "10.1038/nature12373")),
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC42/", ("epmc", "PMC42")),
    ("https://news.ycombinator.com/item?id=8863", ("hn", "8863")),
    ("archive.org/details/foo", ("archive", "foo")),
    ("https://standardebooks.org/ebooks/bram-stoker/dracula", ("standard", "bram-stoker/dracula")),
    ("https://www.gutenberg.org/ebooks/84", ("gutenberg", "84")),
    ("https://fr.wikipedia.org/wiki/Tortue_%28reptile%29", ("wikipedia", "fr:Tortue (reptile)")),
    ("https://example.org/10.1000/x", None),
    ("https://evilarxiv.example/abs/1706.03762", None),
])
def test_recognise(value, expected):
    assert sources.recognise(value) == expected


def test_only_web_addresses_are_opened():
    assert sources.normalise_url("example.org/x") == "https://example.org/x"
    for bad in ("file:///etc/passwd", "ftp://x.org", "hello", "two words.org", ""):
        with pytest.raises(ValueError):
            sources.normalise_url(bad)
