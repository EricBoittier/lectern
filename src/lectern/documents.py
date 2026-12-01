"""Turn downloaded documents (web pages, EPUB, PDF, plain text) into text."""

from __future__ import annotations

import io
import re
import statistics
import warnings
import zipfile
from dataclasses import dataclass
from posixpath import dirname, join, normpath
from urllib.parse import unquote, urljoin

from lxml import etree
from lxml import html as lxml_html

from lectern import htmltext, text
from lectern.net import BookNotAvailable, Document
from lectern.remote import Tick, no_tick

MAX_UNPACKED = 100_000_000
FEED_ROOTS = {"rss", "feed", "RDF"}


class IsFeed(Exception):
    """The document is an RSS or Atom feed, not something to read."""


@dataclass
class Extracted:
    title: str
    content: str


def local(element) -> str:
    """An XML element's name without its namespace; '' for comments etc."""
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def parse_xml(data: bytes):
    """Parse XML leniently, without touching external entities."""
    parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.fromstring(data, parser)
    if root is None:
        raise ValueError("not an XML document")
    return root


def is_feed(data: bytes) -> bool:
    head = re.sub(rb"<!--.*?-->|<\?.*?\?>", b"", data[:4000], flags=re.S).lstrip(b"\xef\xbb\xbf \t\r\n")
    match = re.match(rb"<(?:\w+:)?(\w+)", head)
    return bool(match) and match.group(1).decode() in FEED_ROOTS


def extract(document: Document, tick: Tick = no_tick) -> Extracted:
    """Title and text of any supported document."""
    data = document.data
    kind = document.content_type
    if data[:1024].find(b"%PDF-") >= 0:
        return pdf(data, tick)
    if data[:4] == b"PK\x03\x04":
        return epub(data, tick)
    if is_feed(data):
        raise IsFeed(document.url)
    looks_html = re.search(rb"<(!doctype html|html|body|article)\b", data[:4000], re.I)
    if looks_html or "html" in kind:
        return web_page(data, document.url, document.charset)
    if kind.startswith("text/") or kind in ("", "application/json", "application/octet-stream"):
        if b"\0" in data[:4000]:
            raise BookNotAvailable(document.url)
        content = decode(data, document.charset)
        if kind == "text/markdown" or re.search(r"\.(md|markdown)$", document.url.partition("?")[0], re.I):
            return Extracted("", markdown(content))
        return Extracted("", content)
    raise BookNotAvailable(document.url)


def decode(data: bytes, charset: str = "") -> str:
    for encoding in filter(None, (charset, "utf-8-sig")):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("cp1252", errors="replace")


# -- HTML ------------------------------------------------------------------


def _html_tree(data: bytes, charset: str = ""):
    parser = lxml_html.HTMLParser(encoding=charset or None)
    try:
        return lxml_html.document_fromstring(data, parser=parser)
    except (etree.LxmlError, LookupError, ValueError) as exc:
        raise BookNotAvailable("empty page") from exc


def _unwrap_layout_tables(tree) -> None:
    """Tables with a single cell per row are layout: make them plain blocks."""
    for table in reversed(list(tree.iter("table"))):
        rows = [[c for c in row if c.tag in ("td", "th") and c.text_content().strip()] for row in table.iter("tr")]
        if all(len(row) <= 1 for row in rows):
            for element in [table, *table.iter("tbody", "thead", "tr", "td", "th")]:
                element.tag = "div"


def tree_text(tree, figures: bool = False) -> str:
    _unwrap_layout_tables(tree)
    return htmltext.convert(lxml_html.tostring(tree, encoding="unicode"), figures=figures)[0]


def fragment_text(markup: str) -> str:
    """Text of an HTML snippet, as found in feeds and comments."""
    if not markup.strip():
        return ""
    return tree_text(lxml_html.fragment_fromstring(text.strip_controls(markup), create_parent="div"))


def web_page(data: bytes, url: str = "", charset: str = "") -> Extracted:
    """The main content of a web page, without navigation and the like."""
    if b"html" not in data[:4000].lower() and not data.strip():
        raise BookNotAvailable(url)
    tree = _html_tree(data, charset)
    title = tree.findtext(".//title") or ""
    for meta in tree.iter("meta"):
        if meta.get("property") == "og:title" and meta.get("content"):
            title = meta.get("content")
            break
    content = ""
    with warnings.catch_warnings():  # stderr belongs to the terminal UI
        warnings.simplefilter("ignore")
        import trafilatura

        cleaned = trafilatura.extract(
            lxml_html.tostring(tree, encoding="unicode"), url=url or None, output_format="html",
            include_comments=False, include_tables=True, include_formatting=True,
        )
    if cleaned:
        body = lxml_html.document_fromstring(cleaned)
        for pre in list(body.iter("pre")):  # trafilatura also uses it for inline code
            inline = pre.getparent().tag not in ("body", "div", "section", "article", "blockquote", "html")
            if inline and "\n" not in pre.text_content().strip():
                pre.tag = "code"
        content = tree_text(body)
    one_block = len(content) > 3000 and len(text.paragraphs(content)) <= 2
    if len(content) < 200 or one_block:  # nothing article-like: show the whole page
        whole = tree_text(tree.find("body") if tree.find("body") is not None else tree)
        if one_block or len(whole) > len(content):
            content = whole
    if not content.strip():
        raise BookNotAvailable(url)
    return Extracted(" ".join(title.split()), content)


def feed_links(data: bytes, url: str) -> list[str]:
    """Feeds a web page announces."""
    tree = _html_tree(data)
    return [
        urljoin(url, link.get("href"))
        for link in tree.iter("link")
        if "alternate" in (link.get("rel") or "").lower().split()
        and (link.get("type") or "").lower() in ("application/rss+xml", "application/atom+xml")
        and link.get("href")
    ]


# -- EPUB ------------------------------------------------------------------


def epub(data: bytes, tick: Tick = no_tick) -> Extracted:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _epub(archive, tick)
    except (zipfile.BadZipFile, KeyError, ValueError, StopIteration, RuntimeError) as exc:
        raise BookNotAvailable("not a readable EPUB") from exc


def _epub(archive: zipfile.ZipFile, tick: Tick) -> Extracted:
    budget = MAX_UNPACKED

    def read(name: str) -> bytes:
        nonlocal budget
        info = archive.getinfo(name)
        budget -= info.file_size
        if budget < 0:
            raise ValueError("EPUB is too large")
        return archive.read(info)

    container = parse_xml(read("META-INF/container.xml"))
    package_path = next(e.get("full-path") for e in container.iter() if local(e) == "rootfile")
    package = parse_xml(read(package_path))
    title = next(("".join(e.itertext()) for e in package.iter() if local(e) == "title"), "")
    manifest = {e.get("id"): e for e in package.iter() if local(e) == "item"}
    parts = []
    for ref in package.iter():
        item = manifest.get(ref.get("idref")) if local(ref) == "itemref" else None
        if item is None or "html" not in (item.get("media-type") or ""):
            continue
        if "nav" in (item.get("properties") or "").split():
            continue
        tick()
        name = normpath(join(dirname(package_path), unquote(item.get("href", ""))))
        try:
            chapter = read(name)
        except KeyError:
            continue
        part, _ = htmltext.convert(re.sub(r"<\?xml.*?\?>", "", decode(chapter), count=1))
        if part.strip():
            parts.append(part)
    if not parts:
        raise BookNotAvailable("the EPUB has no readable text")
    return Extracted(" ".join(title.split()), "\n\n".join(parts))


# -- PDF -------------------------------------------------------------------


def pdf(data: bytes, tick: Tick = no_tick) -> Extracted:
    import logging

    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise BookNotAvailable("the PDF is password protected")
        title = str((reader.metadata.title if reader.metadata else "") or "")
        pages = []
        for page in reader.pages:
            tick()
            try:
                pages.append(page.extract_text())
            except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError):
                pages.append("[A page could not be read.]")
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise BookNotAvailable("the PDF could not be read") from exc
    content = reflow_pdf("\n".join(pages))
    if not re.search(r"\w{3}", content.replace("[A page could not be read.]", "")):
        raise BookNotAvailable("the PDF contains no text, only images")
    return Extracted(" ".join(title.split()), content)


def reflow_pdf(content: str) -> str:
    """Find paragraph breaks: PDF text has line breaks but no blank lines."""
    content = re.sub(r"(?<=\w)[-\u00ad][ \t]*\n[ \t]*(?=[a-zà-ÿ])", "", content)
    lines = [" ".join(line.split()) for line in content.split("\n")]
    long_lines = [len(line) for line in lines if len(line) > 20]
    usual = statistics.median(long_lines) if long_lines else 0
    out: list[str] = []
    for line in lines:
        if not line:
            out.append("")
            continue
        out.append(line)
        ends_sentence = line.endswith((".", "?", "!", ":", ".”", '."'))
        if len(line) < 0.5 * usual or (ends_sentence and len(line) < 0.85 * usual):
            out.append("")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"


# -- Markdown --------------------------------------------------------------


def markdown(source: str) -> str:
    """Text of a Markdown document, without its front matter."""
    from markdown_it import MarkdownIt

    source = re.sub(r"\A---\r?\n.*?\r?\n---[ \t]*\r?\n", "", source, flags=re.S)
    return fragment_text(MarkdownIt("commonmark", {"html": True}).enable("table").render(source))
