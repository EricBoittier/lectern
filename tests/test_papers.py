import httpx
import pytest

from gutenberg_tui import net, papers, remote

JATS = b"""<?xml version="1.0"?><article><front><article-meta>
<title-group><article-title>On <italic>E. coli</italic></article-title></title-group>
<contrib-group><contrib><name><surname>Doe</surname><given-names>Jo</given-names></name></contrib></contrib-group>
<abstract><p>Short.</p></abstract></article-meta></front>
<body><sec><title>Methods</title><p>We used H<sub>2</sub>O <xref>[1]</xref>.</p>
<disp-formula><tex-math>\\documentclass{x}\\begin{document}$$a=b$$\\end{document}</tex-math></disp-formula>
<sec><title>Detail</title><list><list-item><p>one</p></list-item></list></sec>
<fig><label>Figure 1</label><caption><p>A picture.</p></caption><graphic/></fig></sec></body>
<back><ref-list><ref><label>1</label><mixed-citation>Doe J. <source>Nature</source></mixed-citation></ref></ref-list></back>
</article>"""


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_jats():
    content = papers.jats_text(JATS)
    for expected in ("On E. coli", "Jo Doe", "ABSTRACT", "METHODS", "We used H2O [1].", "a=b", "Detail", "Figure 1", "A picture.", "Doe J. Nature"):
        assert expected in content
    assert "documentclass" not in content


def test_arxiv_search():
    feed = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1706.03762v7</id>
    <title>Attention\n Is All</title><published>2017-06-12T00:00:00Z</published><author><name>A</name></author>
    <author><name>B</name></author></entry><entry><id>http://arxiv.org/api/errors#x</id><title>Error</title></entry></feed>"""
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=feed)

    books = papers.search_arxiv(client(handler), 'attention "is:')
    assert [(b.key, b.title, b.authors, b.issued) for b in books] == [("1706.03762v7", "Attention Is All", "A; B", "2017-06-12")]
    papers.search_arxiv(client(handler), "1706.03762")
    assert seen[0]["search_query"] == 'all:"attention" AND all:"is"' and seen[1] == {"id_list": "1706.03762"}


def test_arxiv_without_html_falls_back_to_pdf(monkeypatch):
    def handler(request):
        if "/html/" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=b"%PDF-1.4", headers={"Content-Type": "application/pdf"})

    monkeypatch.setattr(papers.documents, "pdf", lambda data, tick: papers.documents.Extracted("", "from pdf"))
    assert papers.arxiv_text(client(handler), "1234.56789") == "from pdf"


def test_find_doi():
    assert papers.find_doi("see https://doi.org/10.1038/nature12373.") == "10.1038/nature12373"
    assert papers.find_doi("10.1/x") is None


WORK = {
    "id": "https://openalex.org/W1", "doi": "https://doi.org/10.1000/x", "title": "T",
    "ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/42", "arxiv": "https://arxiv.org/abs/1304.1068"},
    "best_oa_location": {"is_oa": True, "pdf_url": "https://repo.example/x.pdf", "landing_page_url": "https://repo.example/x"},
    "locations": [{"is_oa": False, "pdf_url": "https://paywall.example/x.pdf"}],
    "abstract_inverted_index": {"world": [1], "Hello": [0]},
}


def test_copies_are_free_ones_best_first():
    assert papers.copies(WORK) == [
        ("epmc", "PMC42"), ("arxiv", "1304.1068"), ("web", "https://repo.example/x.pdf"), ("web", "https://repo.example/x"),
    ]


def test_openalex_tries_copies_in_turn():
    def handler(request):
        if request.url.host == "api.openalex.org":
            return httpx.Response(200, json=WORK)
        if request.url.host == "repo.example":
            return httpx.Response(200, text="word " * 3000, headers={"Content-Type": "text/plain"})
        return httpx.Response(403 if "arxiv" in request.url.host else 404)

    content = papers.openalex_text(client(handler), "10.1000/x")
    assert content.startswith("word") and "repo.example/x.pdf" in content


def test_openalex_falls_back_to_the_abstract():
    def handler(request):
        return httpx.Response(200, json=WORK) if request.url.host == "api.openalex.org" else httpx.Response(403)

    content = papers.openalex_text(client(handler), "10.1000/x")
    assert "Hello world" in content and "No free full text" in content and "403" in content


def test_openalex_key_is_optional(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.url.params.get("api_key"))
        return httpx.Response(200, json={"results": [WORK]})

    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    assert papers.search_openalex(client(handler), "x")[0].url == "https://doi.org/10.1000/x"
    monkeypatch.setenv("OPENALEX_API_KEY", "k")
    papers.search_openalex(client(handler), "x")
    assert seen == [None, "k"]


def test_document_size_limit():
    with pytest.raises(net.TooLarge):
        net.get_document("https://x.example", http=client(lambda r: httpx.Response(200, content=b"x" * 100)), max_bytes=50)


def test_make_book_is_one_clean_line():
    assert remote.make_book("web", "k", "a\x1b]0;t\x07\n b").title == "a]0;t b"
