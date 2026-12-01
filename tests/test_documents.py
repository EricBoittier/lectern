import io
import zipfile

import pytest

from gutenberg_tui import documents, text
from gutenberg_tui.net import BookNotAvailable, Document


def doc(data, kind="", url="https://example.org/x", charset=""):
    return Document(data, kind, charset, url)


ARTICLE = "<p>" + "</p><p>".join(f"Sentence number {i} of a perfectly ordinary article about tea." for i in range(12)) + "</p>"


def test_web_page_keeps_the_article():
    page = f"""<!doctype html><html><head><title>Tea | Site</title><meta property="og:title" content="Tea"></head>
    <body><nav><a href="/">Home</a></nav><article><h1>Tea</h1>{ARTICLE}</article><footer>Cookies</footer></body></html>"""
    result = documents.extract(doc(page.encode(), "text/html"))
    assert result.title == "Tea"
    assert "Sentence number 11" in result.content
    assert "Home" not in result.content and "Cookies" not in result.content


def test_short_page_is_shown_whole():
    result = documents.extract(doc(b"<html><body><p>Just this.</p></body></html>", "text/html"))
    assert result.content.strip() == "Just this."


def test_plain_text_and_charset():
    assert documents.extract(doc("café".encode("latin-1"), "text/plain", charset="latin-1")).content == "café"
    assert documents.extract(doc("café".encode(), "text/plain")).content == "café"


def test_binary_is_refused():
    for data, kind in ((b"\x89PNG\0\0", "image/png"), (b"ab\0cd", "application/octet-stream")):
        with pytest.raises(BookNotAvailable):
            documents.extract(doc(data, kind))


def test_feed_is_recognised():
    for data in (b'<?xml version="1.0"?>\n<!-- hi --><rss version="2.0"></rss>', b"<feed xmlns='x'/>", b"<rdf:RDF/>"):
        assert documents.is_feed(data)
        with pytest.raises(documents.IsFeed):
            documents.extract(doc(data, "text/xml"))
    assert not documents.is_feed(b"<!doctype html><html><rss></rss>")


def make_epub(chapters):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("META-INF/container.xml", '<container xmlns="c"><rootfiles><rootfile full-path="OPS/p.opf"/></rootfiles></container>')
        items = "".join(f'<item id="c{i}" href="t/c%20{i}.xhtml" media-type="application/xhtml+xml"/>' for i in range(len(chapters)))
        refs = "".join(f'<itemref idref="c{i}"/>' for i in reversed(range(len(chapters))))
        z.writestr("OPS/p.opf", f'<package xmlns="o" xmlns:dc="d"><metadata><dc:title>My Book</dc:title></metadata><manifest>{items}</manifest><spine>{refs}</spine></package>')
        for i, chapter in enumerate(chapters):
            z.writestr(f"OPS/t/c {i}.xhtml", f'<?xml version="1.0"?><html><head><title>no</title></head><body><p>{chapter}</p></body></html>')
    return buffer.getvalue()


def test_epub_follows_the_spine():
    result = documents.extract(doc(make_epub(["second", "first"])))
    assert result.title == "My Book"
    assert text.paragraphs(result.content) == ["first", "second"]


def test_bad_or_huge_epub(monkeypatch):
    with pytest.raises(BookNotAvailable):
        documents.extract(doc(b"PK\x03\x04 not a zip"))
    monkeypatch.setattr(documents, "MAX_UNPACKED", 10)
    with pytest.raises(BookNotAvailable):
        documents.extract(doc(make_epub(["x"])))


def test_bad_pdf():
    with pytest.raises(BookNotAvailable):
        documents.extract(doc(b"%PDF-1.4 rubbish"))


def test_reflow_pdf_finds_paragraphs():
    line = "words words words words words words words words words words"
    content = documents.reflow_pdf(f"{line}\n{line}\nshort end.\n{line} hyphen-\nated\n{line}")
    paras = text.paragraphs(content)
    assert paras[0].endswith("short end.") and "hyphenated" in paras[1]


def test_xml_entities_are_not_expanded(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("SECRET")
    root = documents.parse_xml(f'<!DOCTYPE a [<!ENTITY x SYSTEM "file://{secret}">]><a>&x;</a>'.encode())
    assert "SECRET" not in "".join(root.itertext())


def test_controls_never_reach_the_terminal():
    assert text.paragraphs("a\x1b[31mb\x9b0m\n\nc\x0cd") == ["a[31mb0m", "c", "d"]
