"""Hugging Face: models, datasets, spaces and papers."""

from __future__ import annotations

import re
from urllib.parse import quote

import httpx

from lectern import documents, net, remote
from lectern import query as queries
from lectern.catalog import Book
from lectern.net import BookNotAvailable
from lectern.query import Query
from lectern.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

SITE = "https://huggingface.co"
KINDS = {"model": "models", "dataset": "datasets", "space": "spaces"}
ID = r"[\w.-]+(?:/[\w.-]+)?"


def search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    """Models, datasets, spaces and papers; kind: picks one. Without words, what is popular."""
    query = queries.parse(query)
    words = " ".join(query.words)
    kind = query.kind.rstrip("s")
    if not words and kind in ("", "any"):
        return _unique(_daily(http, tick) + _trending(http, tick))
    author = next((term.text for term in query.positive if term.field == "author"), "")
    if author:
        words = " ".join(word for term in query.positive if term.field != "author" for word in term.words)
    if kind == "paper":
        return _papers(http, words, tick) if words else _daily(http, tick)
    if kind in KINDS:
        return _hub(http, kind, words, author, query.sort, SEARCH_LIMIT, tick)
    found = _hub(http, "model", words, author, query.sort, 25, tick) + _hub(http, "dataset", words, author, query.sort, 15, tick)
    if words and not author:
        found += _papers(http, words, tick)[:15]
    return _unique(found + _hub(http, "space", words, author, query.sort, 10, tick))


def _unique(books: list[Book]) -> list[Book]:
    return list({book.id: book for book in books}.values())


def _get(http: httpx.Client, path: str, params: dict, tick: Tick):
    return remote.get_json(http, f"{SITE}/api/{path}", params, tick, MAX_SEARCH_WAIT)


def _hub(http: httpx.Client, kind: str, words: str, author: str, sort: str, limit: int, tick: Tick) -> list[Book]:
    params = {"limit": str(limit), "sort": {"new": "lastModified", "old": "createdAt"}.get(sort, "likes" if words else "trendingScore")}
    if words:
        params["search"] = words
    if author:
        params["author"] = author
    return [hub_book(kind, item) for item in _get(http, KINDS[kind], params, tick)]


def hub_book(kind: str, item: dict) -> Book:
    downloads = item.get("downloads")
    facts = [kind, item.get("pipeline_tag") or "", f"♥ {item.get('likes', 0):,}", f"↓ {downloads:,}" if downloads else ""]
    return make_book(
        "hf", f"{kind}:{item['id']}", item["id"], subjects=" · ".join(filter(None, facts)),
        issued=(item.get("lastModified") or item.get("createdAt") or "")[:10], summary=(item.get("description") or "").strip()[:3000],
    )


def _trending(http: httpx.Client, tick: Tick) -> list[Book]:
    items = _get(http, "trending", {"limit": "20"}, tick).get("recentlyTrending", [])
    return [hub_book(item["repoType"], item["repoData"]) for item in items if item.get("repoType") in KINDS]


def _paper_book(paper: dict) -> Book:
    return make_book(
        "arxiv", paper["id"], paper.get("title") or paper["id"], authors="; ".join(a.get("name", "") for a in paper.get("authors") or []),
        issued=(paper.get("publishedAt") or "")[:10], summary=paper.get("summary") or "", subjects="Hugging Face paper",
    )


def _daily(http: httpx.Client, tick: Tick) -> list[Book]:
    return [_paper_book(item["paper"]) for item in _get(http, "daily_papers", {"limit": "30"}, tick) if item.get("paper")]


def _papers(http: httpx.Client, words: str, tick: Tick) -> list[Book]:
    return [_paper_book(item["paper"]) for item in _get(http, "papers/search", {"q": words}, tick)[:SEARCH_LIMIT] if item.get("paper")]


def _path(kind: str, identifier: str) -> str:
    return identifier if kind == "model" else f"{KINDS[kind]}/{identifier}"


def fetch_text(http: httpx.Client, key: str, tick: Tick = no_tick, brief: bool = False) -> str:
    """The card of a model, dataset or space, with its files."""
    kind, _, identifier = key.partition(":")
    if kind not in KINDS or not re.fullmatch(ID, identifier):
        raise BookNotAvailable(key)
    try:
        info = remote.get_json(http, f"{SITE}/api/{KINDS[kind]}/{quote(identifier)}", tick=tick)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 404):
            raise BookNotAvailable(key) from exc
        raise
    facts = [kind, info.get("pipeline_tag"), f"♥ {info.get('likes', 0):,}", f"{info.get('downloads') or 0:,} downloads", (info.get("lastModified") or "")[:10]]
    parts = [identifier, " · ".join(str(fact) for fact in facts if fact)]
    tags = [tag for tag in info.get("tags") or [] if ":" not in tag or tag.startswith(("license:", "arxiv:", "base_model:"))]
    if tags:
        parts.append(", ".join(tags[:40]))
    try:
        card = net.get_document(f"{SITE}/{_path(kind, identifier)}/raw/main/README.md", http=http)
        parts.append(documents.markdown(documents.decode(card.data)))
    except httpx.HTTPStatusError as exc:
        parts.append("[The card is only for people with access.]" if exc.response.status_code in (401, 403) else "[There is no card.]")
    files = [item["rfilename"] for item in info.get("siblings") or []]
    if files and not brief:
        parts.append(f"FILES ({len(files)})\n\n" + "\n".join(f"  {name}" for name in files[:300]))
    return "\n\n".join(part.strip("\n") for part in parts if part.strip()) + "\n"


def web_url(key: str) -> str:
    kind, _, identifier = key.partition(":")
    return f"{SITE}/{_path(kind, quote(identifier)) if kind in KINDS else ''}"


def recognise(path: str) -> tuple[str, str] | None:
    """The (source, key) of a huggingface.co address."""
    paper = re.match(r"/papers/(\d{4}\.\d{4,5})", path)
    if paper:
        return "arxiv", paper.group(1)
    match = re.match(r"/(datasets|spaces)/([\w.-]+/[\w.-]+)", path)
    if match:
        return "hf", f"{match.group(1)[:-1]}:{match.group(2)}"
    match = re.match(r"/([\w.-]+/[\w.-]+)/?(?:$|tree/|blob/)", path)
    if match and match.group(1).split("/")[0] not in ("docs", "blog", "papers", "collections", "api", "learn", "models", "posts"):
        return "hf", f"model:{match.group(1)}"
    return None
