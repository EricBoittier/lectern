from datetime import date

import httpx
import pytest

from gutenberg_tui import news, papers, sources
from gutenberg_tui.query import QueryError, alive, fuzzy_score, parse, parse_dates, unsupported

TODAY = date(2026, 12, 1)


@pytest.mark.parametrize("value, expected", [
    ("1850", (date(1850, 1, 1), date(1850, 12, 31))),
    ("2024-02", (date(2024, 2, 1), date(2024, 2, 29))),
    ("1890s", (date(1890, 1, 1), date(1899, 12, 31))),
    ("1800..1850", (date(1800, 1, 1), date(1850, 12, 31))),
    ("..2020-05-03", (None, date(2020, 5, 3))),
    ("2020..", (date(2020, 1, 1), None)),
    ("7d", (date(2026, 11, 24), TODAY)),
])
def test_dates(value, expected):
    assert parse_dates(value, TODAY) == expected


@pytest.mark.parametrize("bad", ["date:soon", "date:2024-13", "date:1900..1800", "after:2024 before:2020", "era:x", "sort:up", "date:9999999y", "before:0001", "date:0000"])
def test_impossible_filters(bad):
    with pytest.raises(QueryError):
        parse(bad, TODAY)


def test_terms():
    q = parse('author:austen -zombies "pride and prejudice" well-known \'exact foo:bar lang:FR sort:new')
    assert [(t.text, t.field, t.phrase, t.exact, t.negated) for t in q.terms] == [
        ("austen", "author", False, False, False), ("zombies", "", False, False, True),
        ("pride and prejudice", "", True, False, False), ("well known", "", False, False, False),
        ("exact", "", False, True, False), ("foo bar", "", False, False, False),
    ]
    assert q.language == "fr" and q.sort == "new" and not q.empty
    assert parse(' "" date: - ').empty


def test_unsupported():
    assert unsupported(parse("x date:1900 -y"), "dates") == ["exclusion"]


def test_alive():
    assert alive("Austen, Jane, 1775-1817", 1800, 1850)
    assert not alive("Austen, Jane, 1775-1817", 1820, 1850)
    assert alive("Homer, 751? BCE-651? BCE", -700, -600)
    assert alive("Living, A., 1950-", 2000, 2001)
    assert not alive("Anonymous", 1, 2000) and not alive(None, 1, 2)


def test_fuzzy():
    assert fuzzy_score("Pride and Prejudice", "prprej") is not None
    assert fuzzy_score("Pride and Prejudice", "xyz") is None
    assert fuzzy_score("Pride and Prejudice", "^pride prejudice$ !zombies") is not None
    assert fuzzy_score("Pride and Prejudice", "!pride") is None
    assert fuzzy_score("pride", "Pride") is None  # smartcase
    assert fuzzy_score("a pride", "pride") > fuzzy_score("p r i d e", "pride")


def test_catalogue_search(catalog):
    def ids(query):
        return [book.id for book in catalog.search(query)]

    assert ids("author:austen") == [1342] and ids("title:austen") == []
    assert ids('"modern prometheus"') == [84] and ids('"prometheus modern"') == []
    assert ids("fiction -horror") == [1342, 2000] or ids("fiction -horror") == [2000, 1342]
    assert ids("-horror sort:title") == [2000, 1342]
    assert ids("date:1990..1995") == [84] and ids("after:1998 sort:old") == [1342, 2000]
    assert ids("era:1820..1840") == [84] and ids("lang:es") == [2000]
    assert ids("'prej") == [] and ids("prej") == [1342]
    assert ids('foo" OR * NEAR(') == []  # no FTS syntax leaks through


def test_spelling(catalog):
    assert catalog.suggest("frankenstien") == "frankenstein"
    assert catalog.suggest("author:shelly date:1993") is None or "shelley" in catalog.suggest("author:shelly date:1993")
    assert catalog.suggest("frank") is None and catalog.suggest("qqqqqq") is None


def captured(search, query, reply):
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        seen["path"] = request.url.path
        return httpx.Response(200, content=reply) if isinstance(reply, bytes) else httpx.Response(200, json=reply)

    search(httpx.Client(transport=httpx.MockTransport(handler)), query)
    return seen


def test_filters_reach_the_sources():
    q = 'author:hinton "deep learning" -vision date:2012..2013 sort:new'
    arxiv = captured(papers.search_arxiv, q, b"<feed/>")
    assert arxiv["search_query"] == (
        'au:"hinton" AND all:"deep learning" AND submittedDate:[201201010000 TO 201312312359] ANDNOT all:"vision"'
    )
    assert arxiv["sortBy"] == "submittedDate"
    epmc = captured(papers.search_epmc, q, {})
    assert 'AUTH:"hinton"' in epmc["query"] and "FIRST_PDATE:[2012-01-01 TO 2013-12-31]" in epmc["query"]
    assert epmc["query"].endswith('NOT "vision"')
    openalex = captured(papers.search_openalex, q, {})
    assert "from_publication_date:2012-01-01" in openalex["filter"] and openalex["search"] == '"deep learning" NOT vision'
    hn = captured(news.search, "author:pg date:2007-04 lisp", {})
    assert hn["tags"] == "story,author_pg" and hn["numericFilters"] == "created_at_i>=1175385600,created_at_i<=1177977599"
    assert "date:[1800-01-01 TO 1850-12-31]" in sources.archive_query("x date:1800..1850")


def test_warning_for_unsupported_filter(monkeypatch):
    monkeypatch.setattr(sources, "_search_wiki", lambda *args: [])
    warnings = []
    sources.search("wikipedia", "x date:1900", warn=warnings.append)
    assert warnings == ["Wikipedia cannot filter by dates; ignored"]
