from datetime import UTC, datetime

import httpx
import pytest

from lectern import net, remote, sources, starts
from lectern.catalog import Book
from lectern.remote import make_book

OPDS = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>https://www.gutenberg.org/ebooks/1342.opds</id><title>Pride and Prejudice</title>
<content type="text">Jane Austen</content></entry>
<entry><id>https://www.gutenberg.org/ebooks/84.opds</id><title>Frankenstein</title>
<content type="text">Mary Wollstonecraft Shelley</content></entry>
</feed>"""

NO_RECORDS = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>https://www.gutenberg.org/ebooks.opds/</id><title>No records found.</title></entry>
</feed>"""


@pytest.fixture
def serve(monkeypatch):
    monkeypatch.setattr(remote, "wait", lambda seconds, tick: tick())

    def install(handler):
        monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True))

    return install


def book(name: str, source: str = "hn") -> Book:
    return make_book(source, name, name.upper())


def test_parse_opds_keeps_real_books():
    books = starts.parse_opds(OPDS)
    assert [(b.id, b.title, b.authors, b.source) for b in books] == [
        (1342, "Pride and Prejudice", "Jane Austen", "gutenberg"),
        (84, "Frankenstein", "Mary Wollstonecraft Shelley", "gutenberg"),
    ]
    assert starts.parse_opds(NO_RECORDS) == []


def test_gutenberg_suggestions_then_most_downloaded(serve):
    seen = []

    def handler(request):
        assert request.url.host == "www.gutenberg.org" and request.url.path == "/ebooks/search.opds/"
        params = dict(request.url.params)
        seen.append(params)
        if params.get("query") == "Theories of learning":
            return httpx.Response(200, content=OPDS.replace(b"1342", b"5500").replace(b"/84.", b"/1342."))
        if params.get("sort_order") == "downloads":
            return httpx.Response(200, content=OPDS if "start_index" not in params else NO_RECORDS)
        return httpx.Response(200, content=NO_RECORDS)

    serve(handler)
    start = starts.first_page("gutenberg", ["Theories of learning", "self-improvement"])
    assert [b.id for b in start.books] == [5500, 1342, 84]  # 1342 only once
    assert start.reasons == {5500: "rabbit hole: Theories of learning", 1342: "rabbit hole: Theories of learning", 84: "most downloaded"}
    assert {"query": "self improvement"} in seen  # no filter syntax leaks through


def test_topics_are_interleaved_capped_and_deduplicated(monkeypatch):
    results = {
        "a": [book(f"a{i}") for i in range(6)],
        "b": [book("a0"), book("b1"), book("b2")],
        "": [book("top"), book("a1")],
    }
    calls = []

    def search(source, query, language, tick, subscriptions, warn):
        calls.append(query)
        return results[query]

    monkeypatch.setattr(sources, "search", search)
    start = starts.first_page("hn", ["a", "b", "A", "  "])
    assert [b.key for b in start.books] == ["a0", "b1", "a1", "b2", "a2", "a3", "top"]
    assert start.reasons[book("b1").id] == "rabbit hole: b" and start.reasons[book("top").id] == "front page"
    assert sorted(calls) == ["", "a", "b"]


def test_a_failing_topic_warns_once_and_the_rest_stays(monkeypatch):
    def search(source, query, language, tick, subscriptions, warn):
        if query.startswith("bad"):
            raise httpx.ConnectError("down")
        return [book(query or "top")]

    monkeypatch.setattr(sources, "search", search)
    warnings = []
    start = starts.first_page("hn", ["good", "bad one", "bad two"], warn=warnings.append)
    assert [b.key for b in start.books] == ["good", "top"]
    assert len(warnings) == 1 and "bad one" in warnings[0] and "1 more" in warnings[0]


def test_popular_failure_leaves_the_suggestions(monkeypatch):
    def search(source, query, language, tick, subscriptions, warn):
        if not query:
            raise RuntimeError("no front page")
        warn("partial")
        return [book(query)]

    monkeypatch.setattr(sources, "search", search)
    warnings = []
    start = starts.first_page("hn", ["x", "y"], warn=warnings.append)
    assert [b.key for b in start.books] == ["x", "y"]
    assert warnings[0] == "partial" and len(warnings) == 2 and "Hacker News" in warnings[1]


def test_tick_can_cancel(monkeypatch):
    class Stop(Exception):
        pass

    def tick():
        raise Stop

    monkeypatch.setattr(sources, "search", lambda *args: [])
    with pytest.raises(Stop):
        starts.first_page("hn", ["x"], tick=tick)


def test_feeds_and_github_pass_their_arguments(monkeypatch):
    got = []

    def search(source, query, language, tick, subscriptions, warn):
        got.append((source, query, subscriptions))
        return []

    monkeypatch.setattr(sources, "search", search)
    subs = ["feed"]
    assert starts.first_page("feeds", ["x"], subscriptions=subs).books == []
    assert sorted(got) == [("feeds", "", subs), ("feeds", "x", subs)]


def test_wikipedia_featured_and_most_read():
    def handler(request):
        if request.url.path.startswith("/api/rest_v1/feed/featured/2026/12/05"):
            return httpx.Response(404)
        if request.url.path == "/api/rest_v1/feed/featured/2026/12/04":
            assert request.url.host == "fr.wikipedia.org"
            return httpx.Response(200, json={
                "tfa": {"title": "Sachertorte", "titles": {"normalized": "Sachertorte"}, "description": "cake", "extract": "Sweet."},
                "mostread": {"articles": [
                    {"title": "Main_Page", "namespace": {"id": 0}},
                    {"title": "Special:Search", "namespace": {"id": -1}},
                    {"title": "Warren_Buffett", "normalizedtitle": "Warren Buffett", "namespace": {"id": 0}},
                ]},
            })
        raise AssertionError(request.url)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        items = starts.wiki_featured(http, "wikipedia", "fr", today=datetime(2026, 12, 5, tzinfo=UTC))
    assert [(b.title, b.key, reason) for b, reason in items] == [
        ("Sachertorte", "fr:Sachertorte", "featured today"), ("Warren Buffett", "fr:Warren Buffett", "most read"),
    ]
    first = items[0][0]
    assert first.source == "wikipedia" and first.subjects == "cake" and first.url == "https://fr.wikipedia.org/wiki/Sachertorte"
    assert first.id == sources.make_book("wikipedia", "fr:Sachertorte", "Sachertorte").id


def test_wikisource_featured_works_alternate_with_whole_most_read_works(serve):
    def handler(request):
        if request.url.path == "/w/api.php":
            assert request.url.params["cmtitle"] == "Category:Featured texts"
            return httpx.Response(200, json={"query": {"categorymembers": [{"title": "Hunger (Hamsun)"}, {"title": "Dracula"}]}})
        return httpx.Response(200, json={"mostread": {"articles": [
            {"title": "End_Poem", "namespace": {"id": 0}},
            {"title": "A_Christmas_Carol/Stave_1", "namespace": {"id": 0}},
        ]}})

    serve(handler)
    start = starts.first_page("wikisource", [])
    assert [(b.title, start.reasons[b.id]) for b in start.books] == [
        ("Hunger (Hamsun)", "featured"), ("End Poem", "most read"), ("Dracula", "featured"),
    ]


def test_wiki_rejects_bad_language():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as http, pytest.raises(ValueError):
        starts.wiki_featured(http, "wikipedia", "evil.com/")


def test_archive_most_downloaded(serve):
    def handler(request):
        assert "downloads desc" in request.url.params.get_list("sort[]")
        assert "mediatype:texts" in request.url.params["q"]
        return httpx.Response(200, json={"response": {"docs": [{"identifier": "rlbook2018", "title": "Reinforcement Learning"}]}})

    serve(handler)
    start = starts.first_page("archive", [])
    assert [b.key for b in start.books] == ["rlbook2018"]
    assert start.reasons[start.books[0].id] == "most downloaded"


def test_arxiv_newest_in_categories(serve, monkeypatch):
    monkeypatch.setattr(starts, "ARXIV_CATEGORIES", ("cs.LG", "cs.AI"))  # Settings › arXiv
    queries = []

    def handler(request):
        queries.append((request.url.params["query"], request.url.params["sort"]))
        category = "lg" if "cs.LG" in request.url.params["query"] else "ai"
        items = [{"attributes": {"doi": f"10.48550/arxiv.2612.0{category}{i}", "titles": [{"title": f"{category}{i}"}]}} for i in range(2)]
        return httpx.Response(200, json={"data": items})

    serve(handler)
    start = starts.first_page("arxiv", [])
    assert [b.title for b in start.books] == ["lg0", "ai0", "lg1", "ai1"]
    assert start.reasons[start.books[1].id] == "new in cs.AI"
    assert all(sort == "-created" for _, sort in queries)


def test_epmc_newest_open_access(serve):
    def handler(request):
        assert "OPEN_ACCESS:y" in request.url.params["query"] and request.url.params["sort"] == "FIRST_PDATE_D desc"
        return httpx.Response(200, json={"resultList": {"result": [{"pmcid": "PMC1", "title": "Fresh"}]}})

    serve(handler)
    start = starts.first_page("epmc", [])
    assert [b.key for b in start.books] == ["PMC1"]


def test_popular_is_capped(monkeypatch):
    monkeypatch.setattr(sources, "search", lambda *args: [book(f"p{i}") for i in range(100)])
    assert len(starts.first_page("hf", []).books) == starts.MAX_POPULAR


def test_arxiv_categories_are_a_setting(monkeypatch):
    assert starts.parse_categories("") == ("cs.LG", "cs.AI")
    assert starts.parse_categories("cs.LG, hep-th  cs.LG") == ("cs.LG", "hep-th")
    assert starts.bad_categories(("cs.LG", "cs LG", "q-bio.NC")) == ["cs LG"]
    monkeypatch.setattr(starts, "ARXIV_CATEGORIES", starts.ARXIV_CATEGORIES)
    starts.set_arxiv_categories("math.AG")
    assert starts.ARXIV_CATEGORIES == ("math.AG",)


def test_a_late_part_is_left_out_and_the_page_kept_for_next_time(tmp_path, monkeypatch):
    import threading
    import time as clock

    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    gate = threading.Event()
    quick = make_book("hn", "1", "Quick")
    slow = make_book("hn", "2", "Slow")
    monkeypatch.setattr(starts, "_popular", lambda *a: [(quick, "front page")])

    def topic_search(source, topic, *a):
        gate.wait(5)
        return [slow]

    monkeypatch.setattr(starts, "_topic_search", topic_search)
    monkeypatch.setattr(starts, "DEADLINE", 0.3)
    started = clock.monotonic()
    page = starts.cached_page("arxiv", ["Reasoning"])
    assert clock.monotonic() - started < 2  # the late topic did not hold the page up
    assert [book.title for book in page.books] == ["Quick"] and not page.complete
    gate.set()  # the background run now finishes the whole page and keeps it
    for _ in range(50):
        again = starts.cached_page("arxiv", ["Reasoning"])
        if len(again.books) == 2:
            break
        clock.sleep(0.1)
    assert {book.title for book in again.books} == {"Quick", "Slow"}
    assert again.reasons[slow.id] == "rabbit hole: Reasoning"


def test_slow_sources_search_fewer_topics(monkeypatch):
    asked = []
    monkeypatch.setattr(starts, "_popular", lambda *a: [])
    monkeypatch.setattr(starts, "_topic_search", lambda source, topic, *a: asked.append(topic) or [])
    starts.first_page("epmc", ["a", "b", "c", "d", "e"])
    assert asked and len(asked) == starts.SLOW_TOPICS


def test_fresh_start_page_passes_over_the_kept_one(monkeypatch, tmp_path):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setattr(starts, "_topic_search", lambda *a: [])
    old, new = make_book("hn", "1", "Old"), make_book("hn", "2", "New")
    monkeypatch.setattr(starts, "_popular", lambda *a: [(old, "front page")])
    assert [b.title for b in starts.cached_page("hn", []).books] == ["Old"]
    monkeypatch.setattr(starts, "_popular", lambda *a: [(new, "front page")])
    idle = type("Idle", (), {"start": lambda self: None})
    monkeypatch.setattr(starts, "threading", type("NoThreads", (), {"Thread": staticmethod(lambda **k: idle())}))
    assert [b.title for b in starts.cached_page("hn", []).books] == ["Old"]  # kept, shown at once
    assert [b.title for b in starts.cached_page("hn", [], fresh=True).books] == ["New"]  # r: fetched again
