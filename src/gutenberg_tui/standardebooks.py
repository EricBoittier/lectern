"""Standard Ebooks: carefully produced public-domain books."""

from __future__ import annotations

import re

import httpx
from lxml import html as lxml_html

from gutenberg_tui import documents, net, remote
from gutenberg_tui import query as queries
from gutenberg_tui.catalog import Book
from gutenberg_tui.net import BookNotAvailable, Progress
from gutenberg_tui.query import Query
from gutenberg_tui.remote import MAX_SEARCH_WAIT, Tick, make_book, no_tick

SITE = "https://standardebooks.org"
KEY = re.compile(r"[a-z0-9-]+(?:/[a-z0-9_-]+)+")
FRONT_AND_BACK_MATTER = ("titlepage", "imprint", "colophon", "uncopyright", "copyright-page", "halftitlepage", "loi")


def search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    page = remote.get(http, f"{SITE}/ebooks", {"query": " ".join(queries.parse(query).words), "per-page": "48"}, tick, MAX_SEARCH_WAIT)
    return parse_results(page.content)


def parse_results(data: bytes) -> list[Book]:
    tree = lxml_html.document_fromstring(data, parser=lxml_html.HTMLParser(encoding="utf-8"))
    books = []
    for item in tree.xpath("//li[@typeof='schema:Book']"):
        key = (item.get("about") or "").removeprefix("/ebooks/")
        titles = item.xpath(".//span[@property='schema:name']/text()")
        authors = item.xpath(".//p[contains(@class, 'author')]//span[@property='schema:name']/text()")
        if KEY.fullmatch(key) and titles:
            books.append(make_book("standard", key, titles[0], authors="; ".join(authors), language="en"))
    return books


def fetch_text(http: httpx.Client, key: str, progress: Progress | None = None) -> str:
    if not KEY.fullmatch(key):
        raise BookNotAvailable(key)
    try:
        page = net.get_document(f"{SITE}/ebooks/{key}/text/single-page", progress, http)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise BookNotAvailable(key) from exc
        raise
    return page_text(page.data)


def page_text(data: bytes) -> str:
    tree = lxml_html.document_fromstring(data, parser=lxml_html.HTMLParser(encoding="utf-8"))
    for section in tree.xpath("//section[@id]"):
        if section.get("id") in FRONT_AND_BACK_MATTER and section.getparent() is not None:
            section.drop_tree()
    for nav in tree.xpath("//nav | //head"):
        if nav.getparent() is not None:
            nav.drop_tree()
    return documents.tree_text(tree)
