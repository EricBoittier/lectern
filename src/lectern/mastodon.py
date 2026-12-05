"""Mastodon: what is trending on one instance (Settings › News; mastodon.social
by default), posts and the links people share.

Unauthenticated search finds no posts on most instances, so words look up a
hashtag (``rust`` or ``#rust``; ``open source`` becomes #opensource). A post
opens with the page it links to and the replies the instance knows of.
Posts marked sensitive that carry media are left out unless NSFW is allowed.
"""

from __future__ import annotations

import re

import httpx

from lectern import query as queries
from lectern import social
from lectern.catalog import Book
from lectern.net import BookNotAvailable, Progress
from lectern.query import Query
from lectern.remote import SEARCH_LIMIT, Tick, make_book, no_tick

SOURCE = "mastodon"
NAME = "Mastodon"
MAX_TRENDS = 40  # the API's own limit
MAX_LINKS = 20

_KEY = re.compile(r"([a-z0-9.-]+):(\d{1,20})")


def _api(instance: str | None = None) -> str:
    return f"https://{instance or social.settings.mastodon}/api"


def search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    instance = social.settings.mastodon
    if query.words:
        tag = "".join(re.findall(r"\w+", " ".join(query.words)))
        if not tag:
            return []
        statuses = social.get_json(http, f"{_api()}/v1/timelines/tag/{tag}", {"limit": str(min(SEARCH_LIMIT, 40))}, tick)
        return [status_book(status, instance) for status in statuses if _shown(status)]

    def load() -> list[Book]:
        statuses = social.get_json(http, f"{_api()}/v1/trends/statuses", {"limit": str(MAX_TRENDS)}, tick)
        links = social.get_json(http, f"{_api()}/v1/trends/links", {"limit": str(MAX_LINKS)}, tick)
        posts = [status_book(status, instance) for status in statuses if _shown(status)]
        shared = [link_book(link) for link in links if str(link.get("url", "")).startswith(("http://", "https://"))]
        # posts, with a trending link after every second one
        out: list[Book] = []
        for index, book in enumerate(posts):
            out.append(book)
            if index % 2 == 1 and shared:
                out.append(shared.pop(0))
        return out + shared

    return social.cached((SOURCE, instance), load)


def _shown(status: dict) -> bool:
    status = status.get("reblog") or status
    return social.settings.nsfw or not (status.get("sensitive") and status.get("media_attachments"))


def _text(status: dict) -> str:
    text = social.html_text(status.get("content") or "")
    warning = status.get("spoiler_text") or ""
    return f"[CW: {warning}]\n{text}" if warning else text


def status_book(status: dict, instance: str) -> Book:
    status = status.get("reblog") or status
    account = status.get("account") or {}
    text = _text(status)
    card = status.get("card") or {}
    title = text.strip().split("\n", 1)[0][:140] or card.get("title") or "(a post without text)"
    note = social.counts(favourites=status.get("favourites_count"), boosts=status.get("reblogs_count"), replies=status.get("replies_count"))
    return make_book(
        SOURCE, f"{instance}:{status['id']}", title,
        authors=f"{account.get('display_name') or account.get('username', '?')} (@{account.get('acct', '?')})",
        subjects=note, issued=(status.get("created_at") or "")[:10],
        summary="\n\n".join(filter(None, [text, card.get("url", ""), card.get("title", ""), status.get("url") or ""])),
    )


def link_book(link: dict) -> Book:
    """A trending link: it opens as a web page."""
    uses = sum(int(day.get("uses", 0)) for day in link.get("history") or [])
    return make_book(
        "web", link["url"], link.get("title") or link["url"],
        authors=link.get("provider_name") or "", subjects=f"shared {uses} times this week" if uses else "trending link",
        issued=(link.get("published_at") or "")[:10], summary=link.get("description") or "",
    )


def _tree(root_id: str, descendants: list[dict]) -> list[social.Reply]:
    children: dict[str, list[dict]] = {}
    for status in descendants:
        children.setdefault(str(status.get("in_reply_to_id")), []).append(status)

    def build(parent: str, depth: int) -> list[social.Reply]:
        out = []
        for status in children.get(parent, []):
            if not _shown(status):
                continue
            account = status.get("account") or {}
            out.append(social.Reply(
                f"@{account.get('acct', '?')}", _text(status),
                build(str(status["id"]), depth + 1) if depth < social.MAX_DEPTH else [],
                f"{status.get('favourites_count', 0)} favourites",
            ))
        return out

    return build(str(root_id), 0)


def fetch_text(http: httpx.Client, key: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    match = _KEY.fullmatch(key)
    host = social.normalise_host(match.group(1)) if match else ""
    if not match or not host:
        raise BookNotAvailable(key)
    identifier = match.group(2)
    try:
        status = social.get_json(http, f"{_api(host)}/v1/statuses/{identifier}", None, tick, max_wait=60.0)
        context = social.get_json(http, f"{_api(host)}/v1/statuses/{identifier}/context", None, tick, max_wait=60.0)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403, 404):
            raise BookNotAvailable(key) from exc
        raise
    status = status.get("reblog") or status
    account = status.get("account") or {}
    card = status.get("card") or {}
    text = _text(status)
    body = "\n\n".join(filter(None, [text, card.get("title", ""), card.get("description", "")]))
    byline = f"@{account.get('acct', '?')} · {(status.get('created_at') or '')[:10]} · " + social.counts(
        favourites=status.get("favourites_count"), boosts=status.get("reblogs_count")
    )
    title = text.strip().split("\n", 1)[0][:140] or card.get("title") or "Mastodon post"
    return social.compose(
        title, byline, body, card.get("url", ""), _tree(str(status["id"]), context.get("descendants") or []),
        http, progress, tick, own_hosts=(host,), source_url=status.get("url") or web_url(key),
    )


def web_url(key: str) -> str:
    match = _KEY.fullmatch(key)
    return f"https://{match.group(1)}/statuses/{match.group(2)}" if match else "https://joinmastodon.org/"


def recognise(host: str, path: str) -> str | None:
    """The key of a post at an address of the chosen instance (or mastodon.social)."""
    if host not in (social.settings.mastodon, social.DEFAULT_MASTODON):
        return None
    match = re.fullmatch(r"/(?:@[^/]+|users/[^/]+/statuses|statuses|web/statuses)/(\d{1,20})/?", path)
    return f"{host}:{match.group(1)}" if match else None
