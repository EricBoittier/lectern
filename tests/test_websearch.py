"""Web search: engines faked with httpx.MockTransport, keys with a fake `security`."""

import subprocess

import httpx
import pytest

from lectern import mail, net, sources, websearch

REAL_GET_KEY = websearch.get_key  # conftest replaces it in every test

DDG_PAGE = """<html><body>
<div class="result results_links results_links_deep web-result result--ad">
  <a class="result__a" href="https://ads.example.com/">An advert</a>
</div>
<div class="result results_links results_links_deep web-result">
  <h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fpage%3Fa%3D1&amp;rut=x">Example <b>page</b></a></h2>
  <a class="result__snippet" href="#">A snippet about the page.</a>
</div>
<div class="result results_links web-result">
  <h2><a class="result__a" href="https://arxiv.org/abs/1706.03762">Attention Is All You Need</a></h2>
</div>
</body></html>"""

STARTPAGE_PAGE = """<html><body>
<div class="w-gl__result result">
  <a class="w-gl__result-title result-link" href="https://example.org/sp"><h2 class="wgl-title">Startpage hit</h2></a>
  <p class="w-gl__description description">Its description.</p>
</div></body></html>"""


@pytest.fixture
def server(monkeypatch):
    """A fake web; records the requests."""
    requests: list[httpx.Request] = []
    answers: dict[str, httpx.Response] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        for host, response in answers.items():
            if request.url.host == host:
                return response
        return httpx.Response(404)

    monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": net.USER_AGENT}))
    monkeypatch.setattr(websearch, "settings", websearch.Settings())
    return requests, answers


def test_split_engine_takes_prefixes_and_leaves_lectern_filters_out():
    assert websearch.split_engine("rust borrow checker", "ddg") == ("ddg", "rust borrow checker")
    assert websearch.split_engine("!brave rust borrow", "ddg") == ("brave", "rust borrow")
    assert websearch.split_engine("rust !kagi", "ddg") == ("kagi", "rust")
    assert websearch.split_engine("!sx rust sort:new date:2024 title:book !zombies", "ddg") == ("searxng", "rust book -zombies")
    assert websearch.split_engine('"exact phrase" site:example.org', "ddg") == ("ddg", '"exact phrase" site:example.org')


def test_duckduckgo(server):
    requests, answers = server
    answers["html.duckduckgo.com"] = httpx.Response(200, text=DDG_PAGE)
    books = sources.search(websearch.SOURCE, "!ddg attention")
    assert [book.url for book in books] == ["https://example.org/page?a=1", "https://arxiv.org/abs/1706.03762"]
    assert books[0].source == sources.WEB and books[0].title == "Example page" and books[0].authors == "example.org"
    assert "A snippet about the page." in books[0].summary
    assert books[1].source == "arxiv" and books[1].key == "1706.03762"  # opens from arXiv
    assert requests[0].url.params["q"] == "attention"
    assert requests[0].headers["User-Agent"] == net.USER_AGENT


def test_duckduckgo_check_page_is_explained(server):
    _, answers = server
    answers["html.duckduckgo.com"] = httpx.Response(200, text="<html><body><form id='challenge-form' action='/anomaly.js'></form></body></html>")
    with pytest.raises(websearch.SearchError, match="check"):
        websearch.search("anything", engine="ddg")


def test_startpage(server):
    _, answers = server
    answers["www.startpage.com"] = httpx.Response(200, text=STARTPAGE_PAGE)
    books = websearch.search("!sp something")
    assert [(book.url, book.title) for book in books] == [("https://example.org/sp", "Startpage hit")]


def test_brave_needs_a_key_and_sends_it_as_a_header(server, monkeypatch):
    requests, answers = server
    with pytest.raises(websearch.SearchError, match="key"):
        websearch.search("!brave x")
    assert requests == []
    monkeypatch.setattr(websearch, "get_key", lambda engine: "secret-brave")
    answers["api.search.brave.com"] = httpx.Response(200, json={"web": {"results": [
        {"url": "https://example.org/b", "title": "Brave <strong>hit</strong>", "description": "about", "page_age": "2025-03-04T10:00:00"},
    ]}})
    books = websearch.search("!brave x")
    assert [(book.url, book.title, book.issued) for book in books] == [("https://example.org/b", "Brave hit", "2025-03-04")]
    assert requests[0].headers["X-Subscription-Token"] == "secret-brave"
    assert "secret-brave" not in str(requests[0].url)


def test_brave_refusing_the_key(server, monkeypatch):
    _, answers = server
    monkeypatch.setattr(websearch, "get_key", lambda engine: "wrong")
    answers["api.search.brave.com"] = httpx.Response(401, json={})
    with pytest.raises(websearch.SearchError, match="refused the key"):
        websearch.search("!brave x")


def test_kagi(server, monkeypatch):
    requests, answers = server
    monkeypatch.setattr(websearch, "get_key", lambda engine: "tok")
    answers["kagi.com"] = httpx.Response(200, json={"data": [
        {"t": 0, "url": "https://example.org/k", "title": "Kagi hit", "snippet": "s", "published": "2024-01-02T00:00:00Z"},
        {"t": 1, "list": ["related"]},
    ]})
    books = websearch.search("!kagi x")
    assert [(book.url, book.issued) for book in books] == [("https://example.org/k", "2024-01-02")]
    assert requests[0].headers["Authorization"] == "Bot tok"


def test_google_only_through_its_api(server, monkeypatch):
    requests, answers = server
    with pytest.raises(websearch.SearchError, match="never scraped"):
        websearch.search("!g x")
    websearch.settings.google_cx = "cx123"
    with pytest.raises(websearch.SearchError, match="key"):
        websearch.search("!g x")
    assert requests == []
    monkeypatch.setattr(websearch, "get_key", lambda engine: "gkey")
    answers["www.googleapis.com"] = httpx.Response(200, json={"items": [{"link": "https://example.org/g", "title": "G", "snippet": "s"}]})
    assert [book.url for book in websearch.search("!google x")] == ["https://example.org/g"]
    assert requests[0].url.path == "/customsearch/v1" and requests[0].url.params["cx"] == "cx123"


def test_searxng(server):
    requests, answers = server
    with pytest.raises(websearch.SearchError, match="instance"):
        websearch.search("!sx x")
    websearch.settings.searxng = "https://searx.example.org"
    answers["searx.example.org"] = httpx.Response(200, json={"results": [
        {"url": "https://en.wikipedia.org/wiki/Alan_Turing", "title": "Alan Turing - Wikipedia", "content": "c"},
        {"url": "ftp://example.org/no", "title": "not the web"},
    ]})
    books = websearch.search("!sx turing")
    assert [(book.source, book.key) for book in books] == [("wikipedia", "en:Alan Turing")]
    assert requests[0].url.params["format"] == "json"
    answers["searx.example.org"] = httpx.Response(403)
    with pytest.raises(websearch.SearchError, match="JSON"):
        websearch.search("!sx other")


def test_settings_are_kept_in_meta(monkeypatch):
    monkeypatch.setattr(websearch, "settings", websearch.Settings())
    meta = {}
    websearch.save(meta.__setitem__, engine="kagi", searxng="searx.example.org/", google_cx=" cx ")
    assert meta == {"websearch_engine": "kagi", "websearch_searxng": "https://searx.example.org", "websearch_google_cx": "cx"}
    websearch.settings.engine = "ddg"
    websearch.configure(lambda key, default: meta.get(key, default))
    assert websearch.settings.engine == "kagi"
    with pytest.raises(ValueError):
        websearch.save(meta.__setitem__, engine="altavista")
    with pytest.raises(ValueError):
        websearch.normalise_instance("javascript:alert(1)")


def test_search_page_for_the_browser(monkeypatch):
    monkeypatch.setattr(websearch, "settings", websearch.Settings())
    assert websearch.search_page("a b") == "https://duckduckgo.com/?q=a+b"
    assert websearch.search_page("!brave a&b") == "https://search.brave.com/search?q=a%26b"


def test_keys_go_through_stdin_never_arguments(monkeypatch):
    calls = []
    monkeypatch.setattr(mail, "keychain", lambda: "macos")

    def run(command, input_=None):
        calls.append((command, input_))
        if command[1] == "find-generic-password":
            return subprocess.CompletedProcess(command, 0, "the-key\n", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(mail, "_run", run)
    monkeypatch.delenv("KAGI_API_KEY", raising=False)
    assert websearch.set_key("kagi", 'se"cret') == mail.KEYCHAIN_NAMES["macos"]
    command, given = calls[0]
    assert command == ["security", "-i"] and 'se\\"cret' in given and "lectern-websearch" in given
    assert REAL_GET_KEY("kagi") == "the-key"
    assert calls[1][0] == ["security", "find-generic-password", "-s", "lectern-websearch", "-a", "kagi", "-w"]
    monkeypatch.setenv("KAGI_API_KEY", "from-env")
    assert REAL_GET_KEY("kagi") == "from-env"
    with pytest.raises(ValueError):
        websearch.set_key("kagi", "two\nlines")


def test_empty_query_asks_nothing(server):
    requests, _ = server
    assert sources.search(websearch.SOURCE, "") == []
    assert sources.search(websearch.SOURCE, "!brave") == []
    assert requests == []
