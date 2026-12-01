"""Hacker News: stories with the linked article and the discussion."""

from __future__ import annotations

import re
import textwrap
from datetime import UTC, datetime, time

import httpx

from gutenberg_tui import documents, net, remote
from gutenberg_tui import query as queries
from gutenberg_tui.catalog import Book
from gutenberg_tui.net import BookNotAvailable, Progress
from gutenberg_tui.query import Query
from gutenberg_tui.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

API = "https://hn.algolia.com/api/v1"
MAX_COMMENTS = 1500
MAX_INDENT = 12


def search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    """Stories matching the query, or the front page if it is empty."""
    query = queries.parse(query)
    params = {"hitsPerPage": str(SEARCH_LIMIT), "tags": "front_page" if query.empty else "story"}
    words = []
    for term in query.terms:
        if term.field == "author" and not term.negated:
            params["tags"] += f",author_{term.words[0]}"
        else:
            content = f'"{term.text}"' if term.phrase or term.negated else term.text
            words.append(("-" if term.negated else "") + content)
            if term.field == "title":
                params["restrictSearchableAttributes"] = "title"
    if words:
        params |= {"query": " ".join(words), "advancedSyntax": "true"}
    bounds = []
    if query.after:
        bounds.append(f"created_at_i>={_timestamp(query.after, time.min)}")
    if query.before:
        bounds.append(f"created_at_i<={_timestamp(query.before, time.max)}")
    if bounds:
        params["numericFilters"] = ",".join(bounds)
    path = "search_by_date" if query.sort == "new" else "search"
    data = remote.get_json(http, f"{API}/{path}", params, tick, MAX_SEARCH_WAIT)
    books = [story_book(hit, hit["objectID"]) for hit in data.get("hits", [])]
    return sorted(books, key=lambda book: book.issued) if query.sort == "old" else books


def _timestamp(day, moment: time) -> int:
    return int(datetime.combine(day, moment, UTC).timestamp())


def story_book(item: dict, identifier: str) -> Book:
    counts = f"{item.get('points') or 0} points"
    if item.get("num_comments") is not None:
        counts += f", {item['num_comments']} comments"
    return make_book(
        "hn", identifier, item.get("title") or f"Comment by {item.get('author')}",
        authors=item.get("author") or "", subjects=counts, issued=(item.get("created_at") or "")[:10],
        summary="\n\n".join(filter(None, [item.get("url"), documents.fragment_text(item.get("story_text") or "")])),
    )


def get_item(http: httpx.Client, identifier: str, tick: Tick = no_tick) -> dict:
    if not re.fullmatch(r"\d+", identifier):
        raise BookNotAvailable(identifier)
    try:
        return remote.get_json(http, f"{API}/items/{identifier}", tick=tick)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise BookNotAvailable(identifier) from exc
        raise


def fetch_text(http: httpx.Client, identifier: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    item = get_item(http, identifier, tick)
    parts = [item.get("title") or "Comment", f"{item.get('points') or 0} points by {item.get('author')}"]
    if item.get("text"):
        parts.append(documents.fragment_text(item["text"]))
    url = item.get("url")
    if url:
        parts.append(url)
        try:
            parts.append("ARTICLE\n\n" + documents.extract(net.get_document(url, progress, http), tick).content)
        except (httpx.HTTPError, httpx.InvalidURL, net.TooLarge, BookNotAvailable, documents.IsFeed) as exc:
            reason = net.describe(exc) if isinstance(exc, (httpx.HTTPError, net.TooLarge)) else "no readable text"
            parts.append(f"[The article could not be loaded: {reason}]")
    comments = list(_comments(item))
    parts.append(f"COMMENTS ({len(comments)})" if comments else "No comments yet.")
    parts += comments[:MAX_COMMENTS]
    if len(comments) > MAX_COMMENTS:
        parts.append(f"[{len(comments) - MAX_COMMENTS} more comments were left out.]")
    return "\n\n".join(part.strip("\n") for part in parts) + "\n"


def _comments(item: dict):
    """Comments in reading order, indented by depth."""
    stack = [(child, 0) for child in reversed(item.get("children") or [])]
    while stack:
        comment, depth = stack.pop()
        stack += [(child, depth + 1) for child in reversed(comment.get("children") or [])]
        if not comment.get("text"):
            continue  # deleted
        body = re.sub(r"\n{2,}", "\n", documents.fragment_text(comment["text"])).strip("\n")
        indent = " " * min(2 + 2 * depth, MAX_INDENT)
        yield textwrap.indent(f"▸ {comment.get('author') or '?'}\n{textwrap.dedent(body)}", indent)
