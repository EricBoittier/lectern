import json

import httpx
import pytest

from lectern import zotero
from lectern.citation import Reference

PAPER = Reference(
    kind="preprint",
    title="Attention Is All You Need",
    authors=("Vaswani, Ashish", "Shazeer, Noam", "OpenAI"),
    year="2017",
    date="2017-06-12",
    url="https://arxiv.org/abs/1706.03762",
    doi="10.48550/arXiv.1706.03762",
    arxiv="1706.03762",
    language="en",
    keywords=("transformers", "lectern"),
    accessed="2026-12-01T10:00:00",
    lectern_id=42,
)
BOOK = Reference(
    kind="book", title="Pride and Prejudice", authors=("Austen, Jane",), year="1813",
    url="https://www.gutenberg.org/ebooks/1342", doi="10.1000/x", publisher="Project Gutenberg", lectern_id=7,
)


def mock(handler):
    """A client whose requests ``handler`` answers; records them."""
    asked = []

    def answer(request):
        asked.append(request)
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(answer), base_url=zotero.LOCAL), asked


def test_item_preprint():
    data = zotero.item(PAPER)
    assert data["itemType"] == "preprint"
    assert data["creators"] == [
        {"creatorType": "author", "firstName": "Ashish", "lastName": "Vaswani"},
        {"creatorType": "author", "firstName": "Noam", "lastName": "Shazeer"},
        {"creatorType": "author", "name": "OpenAI"},
    ]
    assert data["DOI"] == "10.48550/arXiv.1706.03762"
    assert data["archiveID"] == "arXiv:1706.03762"
    assert data["repository"] == "arXiv"
    assert data["date"] == "2017-06-12" and data["accessDate"] == "2026-12-01"
    assert data["tags"] == [{"tag": "transformers"}, {"tag": "lectern"}]
    assert data["extra"] == "lectern-id: 42"


def test_item_book_keeps_doi_in_extra():
    data = zotero.item(BOOK)
    assert data["itemType"] == "book" and "DOI" not in data
    assert data["publisher"] == "Project Gutenberg"
    assert data["extra"].splitlines() == ["DOI: 10.1000/x", "lectern-id: 7"]
    assert data["date"] == "1813"


@pytest.mark.parametrize(
    "kind, itemtype, site",
    [("webpage", "webpage", "websiteTitle"), ("software", "computerProgram", "company"),
     ("encyclopedia", "encyclopediaArticle", "encyclopediaTitle"), ("forum", "forumPost", "forumTitle"),
     ("article", "journalArticle", "publicationTitle"), ("dataset", "dataset", "repository")],
)
def test_item_types(kind, itemtype, site):
    data = zotero.item(Reference(kind=kind, title="T", authors=("Doe, J",), publisher="P", language="en", arxiv="1"))
    assert data["itemType"] == itemtype and data[site] == "P"
    assert "publisher" not in data
    assert ("language" in data) == (itemtype != "computerProgram")
    assert data["creators"][0]["creatorType"] == ("programmer" if kind == "software" else "author")
    assert "arXiv: 1" in data["extra"]


def test_round_trip():
    for reference in (PAPER, BOOK):
        back = zotero.from_item({"key": "K", "data": zotero.item(reference)})
        assert back.title == reference.title and back.authors == reference.authors
        assert back.doi == reference.doi and back.arxiv == reference.arxiv
        assert back.lectern_id == reference.lectern_id and back.year == reference.year
        assert back.kind == reference.kind
    assert zotero.from_item(zotero.item(PAPER)).keywords == ("transformers",)


def test_from_item_other_types():
    ref = zotero.from_item({"itemType": "conferencePaper", "title": "X", "date": "March 2020",
                            "proceedingsTitle": "NeurIPS", "extra": "Some note\narXiv: 2001.1"})
    assert (ref.kind, ref.year, ref.publisher, ref.arxiv, ref.note) == ("article", "2020", "NeurIPS", "2001.1", "Some note")


def test_running():
    http, asked = mock(lambda r: httpx.Response(200, text="Zotero is running"))
    assert zotero.running(http)
    assert asked[0].url.path == "/connector/ping"

    def down(request):
        raise httpx.ConnectError("refused")

    assert not zotero.running(mock(down)[0])


def test_save_to_collection():
    def handler(request):
        if request.url.path == "/connector/getSelectedCollection":
            return httpx.Response(200, json={"targets": [{"id": "L1", "name": "My Library"}, {"id": "C5", "name": "Reading"}]})
        return httpx.Response(201, json={})

    http, asked = mock(handler)
    assert zotero.save([PAPER, BOOK], collection="reading", http=http) == 2
    paths = [r.url.path for r in asked]
    assert paths == ["/connector/getSelectedCollection", "/connector/saveItems", "/connector/updateSession"]
    body = json.loads(asked[1].content)
    assert [i["title"] for i in body["items"]] == [PAPER.title, BOOK.title]
    assert all(i["id"] for i in body["items"]) and body["uri"] == PAPER.url
    update = json.loads(asked[2].content)
    assert update == {"sessionID": body["sessionID"], "target": "C5"}


def test_save_errors():
    http, _ = mock(lambda r: httpx.Response(200, json={"targets": []}))
    with pytest.raises(zotero.ZoteroError, match="no collection"):
        zotero.save([PAPER], collection="Nope", http=http)

    def down(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(zotero.ZoteroError, match="not running"):
        zotero.save([PAPER], http=mock(down)[0])
    assert zotero.save([], http=mock(down)[0]) == 0


def test_local_search_and_collections():
    def handler(request):
        if request.url.path == "/api/users/0/items/top":
            assert request.url.params["q"] == "attention"
            return httpx.Response(200, json=[{"key": "A", "data": zotero.item(PAPER)},
                                             {"key": "B", "data": {"itemType": "note", "note": "x"}}])
        start = int(request.url.params["start"])
        page = [{"key": f"K{i}", "data": {"key": f"K{i}", "name": f"c{i}", "parentCollection": False}}
                for i in range(start, min(start + zotero.PAGE, 130))]
        return httpx.Response(200, json=page, headers={"Total-Results": "130"})

    http, asked = mock(handler)
    assert [r.title for r in zotero.search("attention", http=http)] == [PAPER.title]
    found = zotero.collections(http)
    assert len(found) == 130 and found[0] == zotero.Collection("K0", "c0", "")


def test_local_api_off():
    http, _ = mock(lambda r: httpx.Response(403, text="Local API is not enabled"))
    with pytest.raises(zotero.ZoteroError, match="local API is off"):
        zotero.search("x", http=http)


def test_export_bibtex_local():
    http, asked = mock(lambda r: httpx.Response(200, text="@book{austen1813,\n title={P}\n}\n"))
    assert zotero.export_bibtex_local("ABC", http=http).startswith("@book{austen1813")
    assert asked[0].url.path == "/api/users/0/collections/ABC/items/top"
    assert asked[0].url.params["format"] == "bibtex"


def test_web_client():
    seen = []

    def handler(request):
        seen.append(request)
        if request.method == "POST":
            batch = json.loads(request.content)
            return httpx.Response(200, json={"success": {str(i): f"N{len(seen)}-{i}" for i in range(len(batch))},
                                             "failed": {}})
        if request.url.path.endswith("/collections"):
            return httpx.Response(200, json=[{"key": "C1", "data": {"key": "C1", "name": "Reading", "parentCollection": "P"}}])
        return httpx.Response(200, json=[{"key": "A", "data": zotero.item(BOOK)}])

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url=zotero.WEB)
    client = zotero.WebClient(123, "SECRET", http=http)
    assert "SECRET" not in repr(client)
    keys = client.save([BOOK] * 120, collection_key="C1")
    assert len(keys) == 120 and [len(json.loads(r.content)) for r in seen] == [50, 50, 20]
    assert seen[0].url.path == "/users/123/items" and seen[0].headers["Zotero-API-Key"] == "SECRET"
    assert json.loads(seen[0].content)[0]["collections"] == ["C1"]
    assert client.search("austen")[0].title == BOOK.title
    assert client.collections() == [zotero.Collection("C1", "Reading", "P")]


def test_web_client_failures():
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"success": {}, "failed": {"0": {"code": 400, "message": "bad field"}}})
        return httpx.Response(403, text="Forbidden")

    client = zotero.WebClient(1, "SECRET", http=httpx.Client(transport=httpx.MockTransport(handler), base_url=zotero.WEB))
    with pytest.raises(zotero.ZoteroError, match="bad field"):
        client.save([BOOK])
    with pytest.raises(zotero.ZoteroError, match="refused the API key") as error:
        client.search("x")
    assert "SECRET" not in str(error.value)
