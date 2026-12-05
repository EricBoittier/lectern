from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest

from lectern import feeds, github, net, randoms
from lectern.remote import make_book


@pytest.fixture
def serve(monkeypatch):
    """Answer requests with ``handler(request)``; returns the requests made."""
    seen: list[httpx.Request] = []

    def install(handler):
        def record(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(record)))
        return seen

    return install


def params(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.url.query.decode())


# -- Gutenberg -----------------------------------------------------------------


def test_random_gutenberg_returns_distinct_books(catalog):
    books = randoms.random_gutenberg(catalog, 10)
    assert sorted(book.id for book in books) == [84, 1342, 2000]
    assert all(book.source == "gutenberg" for book in books)


def test_random_gutenberg_keeps_to_a_language(catalog):
    assert [book.id for book in randoms.random_gutenberg(catalog, 10, "es")] == [2000]
    assert len(randoms.random_gutenberg(catalog, 1, "en")) == 1
    assert randoms.random_gutenberg(catalog, 5, "zz") == []


def test_random_books_needs_the_catalogue_for_gutenberg(catalog):
    with pytest.raises(ValueError):
        randoms.random_books("gutenberg")
    assert len(randoms.random_books("gutenberg", 2, language="", catalog=catalog)) == 2
    with pytest.raises(randoms.NothingFound):
        randoms.random_books("gutenberg", 2, language="zz", catalog=catalog)


def test_unknown_source():
    with pytest.raises(ValueError):
        randoms.random_books("nowhere")


# -- wikis ---------------------------------------------------------------------


def _wiki_answer(titles):
    pages = [{"title": title, "description": "a thing", "touched": "2026-01-02T00:00:00Z"} for title in titles]
    return httpx.Response(200, json={"query": {"pages": pages}})


def test_wikipedia_uses_the_random_generator(serve):
    seen = serve(lambda request: _wiki_answer(["Alpha", "Beta"]))
    books = randoms.random_books("wikipedia", 2, language="fr")
    assert seen[0].url.host == "fr.wikipedia.org"
    query = params(seen[0])
    assert query["generator"] == ["random"] and query["grnnamespace"] == ["0"] and query["grnlimit"] == ["2"]
    assert [book.id for book in books] == [make_book("wikipedia", key, "").id for key in ("fr:Alpha", "fr:Beta")]
    assert [book.key for book in books] == ["fr:Alpha", "fr:Beta"]
    assert books[0].subjects == "a thing" and books[0].issued == "2026-01-02" and books[0].language == "fr"


def test_wikisource_prefers_whole_works(serve):
    answers = iter([["Work A", "Big/Chapter 1", "Big/Chapter 2"], ["Work B", "Other/Part"], ["Work C"]])
    seen = serve(lambda request: _wiki_answer(next(answers)))
    books = randoms.random_books("wikisource", 3)
    assert [book.key for book in books] == ["en:Work A", "en:Work B", "en:Work C"]
    assert len(seen) == 3


def test_wikisource_fills_up_with_subpages(serve):
    serve(lambda request: _wiki_answer(["Work A", "Big/Chapter 1"]))
    books = randoms.random_books("wikisource", 2)
    assert [book.key for book in books] == ["en:Work A", "en:Big/Chapter 1"]


def test_wiki_rejects_a_bad_language(serve):
    serve(lambda request: _wiki_answer([]))
    with pytest.raises(ValueError):
        randoms.random_books("wikipedia", language="../evil")


def test_a_failing_wiki_raises(serve):
    serve(lambda request: httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        randoms.random_books("wikipedia")


def test_a_later_failure_only_warns(serve):
    answers = iter([_wiki_answer(["Work A", "X/1"]), httpx.Response(500)])
    serve(lambda request: next(answers))
    warnings = []
    books = randoms.random_books("wikibooks", 2, warn=warnings.append)
    assert [book.key for book in books] == ["en:Work A", "en:X/1"]
    assert warnings and "500" in warnings[0]


# -- Internet Archive ----------------------------------------------------------


def test_archive_sorts_randomly_within_the_paging_limit(serve):
    docs = [{"identifier": f"item{n}", "title": f"Item {n}", "creator": ["A", "B"], "date": "1901-01-01T00:00:00Z"} for n in range(30)]
    seen = serve(lambda request: httpx.Response(200, json={"response": {"docs": docs}}))
    books = randoms.random_books("archive", 5)
    query = params(seen[0])
    assert query["sort[]"] == ["random"]
    assert 1 <= int(query["page"][0]) * int(query["rows"][0]) <= randoms.ARCHIVE_DEEPEST
    assert "mediatype:texts" in query["q"][0] and "NOT access-restricted-item:true" in query["q"][0]
    assert "comics" in query["q"][0] and "downloads:[" in query["q"][0]
    assert len(books) == 5 and len({book.key for book in books}) == 5
    book = books[0]
    assert book.source == "archive" and book.id == make_book("archive", book.key, book.title).id
    assert book.authors == "A; B" and book.issued == "1901-01-01"


def test_archive_errors_are_shown(serve):
    serve(lambda request: httpx.Response(200, json={"error": "[DEEP_PAGING] too deep"}))
    with pytest.raises(RuntimeError, match="DEEP_PAGING"):
        randoms.random_books("archive")


# -- papers, news ----------------------------------------------------------------


def _datacite(request: httpx.Request) -> httpx.Response:
    query = params(request)["query"][0]
    month = query.split("suffix:arxiv.")[1][:4]
    items = [
        {
            "attributes": {
                "doi": f"10.48550/arXiv.{month}.{n:05d}", "titles": [{"title": f"Paper {n}"}],
                "creators": [{"name": "Doe, Jane"}], "subjects": [{"subject": "Machine Learning (cs.LG)"}],
                "dates": [{"date": f"20{month[:2]}-{month[2:]}-15", "dateType": "Submitted"}], "descriptions": [],
            }
        }
        for n in range(20)
    ]
    return httpx.Response(200, json={"data": items})


def test_arxiv_samples_a_random_category_and_month(serve):
    seen = serve(_datacite)
    books = randoms.random_books("arxiv", 4)
    query = params(seen[0])["query"][0]
    assert "subjects.subject:" in query and "suffix:arxiv." in query
    assert len(books) == 4 and all(book.source == "arxiv" for book in books)
    assert books[0].id == make_book("arxiv", books[0].key, "").id


def test_epmc_searches_a_random_day(serve):
    result = [{"pmcid": f"PMC{n}", "title": f"Article {n}", "firstPublicationDate": "2015-03-04"} for n in range(10)]
    seen = serve(lambda request: httpx.Response(200, json={"resultList": {"result": result}}))
    books = randoms.random_books("epmc", 3)
    assert "FIRST_PDATE:[" in params(seen[0])["query"][0] and "OPEN_ACCESS:y" in params(seen[0])["query"][0]
    assert len(books) == 3 and all(book.key.startswith("PMC") for book in books)


def test_hn_tries_other_days_when_one_is_empty(serve):
    hits = [{"objectID": "17", "title": "A story", "author": "pg", "points": 99, "created_at": "2015-01-01T10:00:00Z"}]
    answers = iter([{"hits": []}, {"hits": hits}])
    seen = serve(lambda request: httpx.Response(200, json=next(answers)))
    ticks = []
    books = randoms.random_books("hn", 1, tick=lambda: ticks.append(1))
    assert [book.key for book in books] == ["17"] and books[0].source == "hn"
    assert len(seen) == 2 and "numericFilters" in params(seen[0])
    assert ticks


def test_nothing_found_after_every_attempt(serve):
    seen = serve(lambda request: httpx.Response(200, json={"hits": []}))
    with pytest.raises(randoms.NothingFound):
        randoms.random_books("hn")
    assert len(seen) == randoms.ATTEMPTS


def test_one_failed_day_only_warns(serve):
    hits = [{"objectID": str(n), "title": f"Story {n}", "points": 1} for n in range(5)]
    answers = iter([httpx.Response(503), httpx.Response(200, json={"hits": hits})])
    serve(lambda request: next(answers))
    warnings = []
    # A 503 would be retried after a wait; make retrying impossible.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("lectern.remote.MAX_RETRIES", 0)
        books = randoms.random_books("hn", 5, warn=warnings.append)
    assert len(books) == 5 and warnings


# -- GitHub, Hugging Face, feeds -------------------------------------------------


def test_github_searches_repositories_created_on_a_random_day(monkeypatch):
    calls = []

    def fake(path, accept="", tick=None, **fields):
        calls.append((path, fields))
        return {"items": [{"full_name": f"me/repo{n}", "stargazers_count": 60, "description": "d"} for n in range(9)]}

    monkeypatch.setattr(github, "_json", fake)
    books = randoms.random_books("github", 3)
    path, fields = calls[0]
    assert path == "search/repositories" and fields["q"].startswith("created:") and "stars:>50" in fields["q"]
    assert len(books) == 3 and all(book.key.startswith("repo:me/repo") for book in books)
    assert books[0].id == make_book("github", books[0].key, "").id


def test_github_failure_is_raised(monkeypatch):
    def fail(*args, **kwargs):
        raise github.GitHubError("not logged in: run gh auth login")

    monkeypatch.setattr(github, "_json", fail)
    with pytest.raises(github.GitHubError, match="gh auth login"):
        randoms.random_books("github")


def test_hugging_face_mixes_and_survives_a_failure(serve):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/models":
            assert params(request)["sort"] == ["likes"] and "skip" in params(request)
            return httpx.Response(200, json=[{"id": "org/model", "likes": 3}])
        if request.url.path == "/api/datasets":
            return httpx.Response(500)
        return httpx.Response(200, json=[{"paper": {"id": "2401.00001", "title": "A paper"}}])

    serve(handler)
    warnings = []
    books = randoms.random_books("hf", 5, warn=warnings.append)
    assert sorted(book.key for book in books) == ["2401.00001", "model:org/model"]
    assert {book.source for book in books} == {"hf", "arxiv"}
    assert warnings and "datasets" in warnings[0]


def test_hugging_face_all_failing_raises(serve):
    serve(lambda request: httpx.Response(500))
    with pytest.raises(net.ServiceUnavailable):
        randoms.random_books("hf")


def test_feeds_need_subscriptions():
    with pytest.raises(randoms.NothingFound, match="subscribe"):
        randoms.random_books("feeds", subscriptions=[])


def test_feeds_sample_the_latest_items(monkeypatch):
    items = [make_book("web", f"https://example.com/{n}", f"Post {n}") for n in range(20)]
    monkeypatch.setattr(feeds, "latest", lambda subscriptions, query, tick, warn: items)
    books = randoms.random_books("feeds", 4, subscriptions=[feeds.Feed("https://example.com/feed", "Example")])
    assert len(books) == 4 and set(books) <= set(items)
