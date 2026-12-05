import httpx
import pytest

from lectern import net, papers, remote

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
    for expected in ("On E. coli", "Jo Doe", "ABSTRACT", "METHODS", "We used H2O [1].", "\\[a=b\\]", "Detail", "Figure 1", "A picture.", "Doe J. Nature"):
        assert expected in content
    assert "documentclass" not in content


PAPER = {
    "doi": "10.48550/arxiv.1706.03762", "titles": [{"title": "Attention in $K^{2}$\n Is All"}], "publicationYear": 2017,
    "creators": [{"name": "Vaswani, A"}, {"name": "B"}], "subjects": [{"subject": "Machine Learning (cs.LG)"}, {"subject": "FOS: x"}],
    "dates": [{"date": "2017-06-19", "dateType": "Submitted"}, {"date": "2017-06-12", "dateType": "Submitted"}, {"date": "2016", "dateType": "Issued"}],
    "descriptions": [{"description": "We  propose.", "descriptionType": "Abstract"}],
}


def test_arxiv_search():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [{"attributes": PAPER}]})

    (book,) = papers.search_arxiv(client(handler), 'attention "is:')
    assert (book.key, book.title, book.authors, book.issued) == ("1706.03762", "Attention in K² Is All", "Vaswani, A; B", "2017-06-12")
    assert book.summary == "We propose." and book.subjects == "Machine Learning (cs.LG)"
    assert seen[0].url.host == "api.datacite.org" and seen[0].url.params["client-id"] == "arxiv.content"
    (book,) = papers.search_arxiv(client(handler), "1706.03762v5")
    assert book.key == "1706.03762v5" and seen[1].url.params["query"] == 'doi:"10.48550/arxiv.1706.03762"'
    assert papers.search_arxiv(client(handler), "date:2018") == []  # an update that year does not count
    assert papers.search_arxiv(client(handler), "date:2017")
    assert papers.search_arxiv(client(handler), "-quantum") == []


def test_arxiv_dates():
    def clause(text):
        return papers.arxiv_query(papers.queries.parse(text))

    assert clause("date:2024-12") == "(suffix:arxiv.2412* OR suffix:arxiv.2501*)"
    assert clause("date:1995..1996") == "publicationYear:[1995 TO 1996]"
    assert clause("date:2010..2020") == "publicationYear:[2010 TO 2020]"
    assert clause("after:2010").startswith("publicationYear:[2010 TO 20")
    assert clause("date:7d").startswith("(suffix:arxiv.")


def test_arxiv_categories_stay_whole():
    assert papers.arxiv_query(papers.queries.parse("subject:physics.chem-ph")) == '(subjects.subject:"physics.chem-ph")'
    assert '"a b"' in papers.arxiv_query(papers.queries.parse('subject:"a b"'))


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


def test_document_size_limit():
    with pytest.raises(net.TooLarge):
        net.get_document("https://x.example", http=client(lambda r: httpx.Response(200, content=b"x" * 100)), max_bytes=50)


def test_make_book_is_one_clean_line():
    assert remote.make_book("web", "k", "a\x1b]0;t\x07\n b").title == "a]0;t b"
