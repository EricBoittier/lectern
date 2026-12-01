"""The images of a text's page, for the backdrop that follows the reading."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import httpx
from lxml import etree
from lxml import html as lxml_html

from lectern import backdrop, gutenberg, net, news, paths, remote, sources
from lectern.catalog import Book

MAX_IMAGES = 24
MAX_BYTES = 12_000_000
MIN_SIZE = (200, 140)
_UNLIKELY = re.compile(r"icon|logo|sprite|avatar|badge|button|pixel|spacer|emoji|\.svg|\.gif|^data:", re.I)
_WIKI_THUMB = re.compile(r"(//(?:upload|thumb)\.wikimedia\.org/.+/thumb/.+/)\d+(px-[^/?]+)(?:\?.*)?$")


@dataclass(frozen=True)
class PageImage:
    position: float  # where in the text, from 0 to 1
    urls: tuple[str, ...]  # alternatives, the best first


def _directory() -> Path:
    path = paths.data_dir() / "images"
    path.mkdir(parents=True, exist_ok=True)
    return path


def in_html(data: bytes, url: str) -> list[PageImage]:
    """The larger images of a page with their place in its text."""
    try:
        tree = lxml_html.document_fromstring(data, parser=lxml_html.HTMLParser(encoding="utf-8"))
    except (etree.LxmlError, ValueError):
        return []
    found: list[tuple[int, str]] = []
    for meta in tree.iter("meta"):
        if meta.get("property") == "og:image" and meta.get("content"):
            found.append((0, meta.get("content")))
            break
    length = 0
    for event, element in etree.iterwalk(tree, events=("start", "end")):
        if not isinstance(element.tag, str):
            continue
        if event == "end":
            length += len(element.tail or "")
            continue
        if element.tag not in ("script", "style"):
            length += len(element.text or "")
        if element.tag == "img":
            source = element.get("data-src") or element.get("src") or ""
            sizes = [element.get(name, "") for name in ("width", "height")]
            small = any(size.isdecimal() and int(size) < 120 for size in sizes)
            if source and not small:
                found.append((length, source))
    images: dict[str, PageImage] = {}
    for place, source in found:
        address = urljoin(url, source.strip())
        if urlsplit(address).scheme not in ("http", "https") or _UNLIKELY.search(source):
            continue
        larger = _WIKI_THUMB.sub(r"\g<1>960\g<2>", address)
        urls = (larger, address) if larger != address else (address,)
        images.setdefault(address, PageImage(place / max(length, 1), urls))
    return list(images.values())[:MAX_IMAGES]


def _look_up(book: Book) -> list[PageImage]:
    with net.client() as http:
        if book.source == sources.GUTENBERG:
            path = f"/cache/epub/{book.id}/pg{book.id}.cover.medium.jpg"
            return [PageImage(0, tuple(base + path for base in (gutenberg.MAIN, *gutenberg.MIRRORS)))]
        if book.source == sources.ARCHIVE:
            return [PageImage(0, (f"https://archive.org/services/img/{quote(book.key, safe='')}",))]
        if book.source in sources.WIKIS:
            language, _, title = book.key.partition(":")
            data = remote.get_json(
                http, sources.wiki_api(book.source, language),
                {"action": "parse", "format": "json", "formatversion": "2", "page": title, "prop": "text", "redirects": "1"},
            )
            return in_html(data.get("parse", {}).get("text", "").encode(), book.url)
        url = book.key if book.source == sources.WEB else None
        if book.source == "arxiv":
            url = f"https://arxiv.org/html/{quote(book.key)}"
        elif book.source == "hn":
            url = news.get_item(http, book.key).get("url")
        if not url:
            return []
        document = net.get_document(url, http=http)
        return in_html(document.data, document.url) if "html" in document.content_type else []


def find(book: Book) -> list[PageImage]:
    """The images of a text; remembered, so that the page is asked for once. Blocking."""
    path = _directory() / f"{book.id}.json"
    try:
        return [PageImage(position, tuple(urls)) for position, urls in json.loads(path.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        pass
    images = _look_up(book)
    net.write_atomic(path, json.dumps([[image.position, image.urls] for image in images]).encode())
    return images


def download(image: PageImage) -> Path | None:
    """The image's file, or None if it cannot be used. Blocking."""
    for url in image.urls:
        path = _directory() / hashlib.sha256(url.encode()).hexdigest()[:32]
        if not path.exists():
            try:
                document = net.get_document(url, max_bytes=MAX_BYTES)
            except (httpx.HTTPError, httpx.InvalidURL, net.TooLarge):
                continue
            net.write_atomic(path, document.data)
        try:
            opened = backdrop.open_image(path.read_bytes())
        except ValueError:
            continue
        if opened.width >= MIN_SIZE[0] and opened.height >= MIN_SIZE[1] or max(opened.size) >= 400:
            return path
    return None


def at(images: list[PageImage], position: float) -> int | None:
    """The index of the image to show at a place in the text."""
    if not images:
        return None
    passed = [index for index, image in enumerate(images) if image.position <= position]
    return max(passed, key=lambda index: images[index].position) if passed else 0
