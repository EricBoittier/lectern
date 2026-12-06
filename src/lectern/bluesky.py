"""Bluesky, through its public AppView: no account needed.

The front page is the "What's Hot" feed of bsky.app; words search posts
(``sort:new`` the latest first). A post opens with the page it links to and
its thread of replies.
"""

from __future__ import annotations

import re
from urllib.parse import quote

import httpx

from lectern import query as queries
from lectern import social
from lectern.catalog import Book
from lectern.net import BookNotAvailable, Progress
from lectern.query import Query
from lectern.remote import SEARCH_LIMIT, Tick, make_book, no_tick

SOURCE = "bsky"
NAME = "Bluesky"
PUBLIC = "https://public.api.bsky.app/xrpc"  # cached reads, no account
SEARCH = "https://api.bsky.app/xrpc"  # searchPosts is refused on the public host
WHATS_HOT = "at://did:plc:z72i7hdynmk6r22z27h6tvur/app.bsky.feed.generator/whats-hot"
THREAD_DEPTH = 6
ADULT = {"porn", "sexual", "nudity", "graphic-media", "gore"}

# A post: at://<did or handle>/app.bsky.feed.post/<record key>
_URI = re.compile(r"at://((?:did:[a-z0-9]+:)?[A-Za-z0-9._:%-]+)/app\.bsky\.feed\.post/([A-Za-z0-9]+)")


def search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    words = " ".join(("-" if term.negated else "") + (f'"{term.text}"' if term.phrase else term.text) for term in query.terms)
    if words:
        params = {"q": words, "limit": str(SEARCH_LIMIT), "sort": "latest" if query.sort == "new" else "top"}
        if query.after:
            params["since"] = f"{query.after.isoformat()}T00:00:00Z"
        if query.before:
            params["until"] = f"{query.before.isoformat()}T23:59:59Z"
        posts = social.get_json(http, f"{SEARCH}/app.bsky.feed.searchPosts", params, tick).get("posts", [])
    else:
        posts = social.cached((SOURCE, "hot"), lambda: [
            item["post"] for item in social.get_json(
                http, f"{PUBLIC}/app.bsky.feed.getFeed", {"feed": WHATS_HOT, "limit": str(SEARCH_LIMIT)}, tick
            ).get("feed", []) if "post" in item
        ])
    return [post_book(post) for post in posts if social.settings.nsfw or not adult(post)]


def adult(post: dict) -> bool:
    labels = (post.get("labels") or []) + ((post.get("author") or {}).get("labels") or [])
    return any(label.get("val") in ADULT for label in labels)


def _external(post: dict) -> dict:
    """The link card of a post: {uri, title, description}, or {}."""
    embed = post.get("embed") or {}
    if "media" in embed:  # recordWithMedia
        embed = embed["media"] or {}
    return embed.get("external") or {}


def _quoted(post: dict) -> str:
    embed = post.get("embed") or {}
    record = (embed.get("record") or {})
    record = record.get("record", record)  # recordWithMedia nests it once more
    value = record.get("value") or {}
    if not value.get("text"):
        return ""
    who = (record.get("author") or {}).get("handle", "?")
    return f"❝ @{who}: {value['text']}"


def _who(author: dict) -> str:
    handle = author.get("handle", "?")
    name = (author.get("displayName") or "").strip()
    return f"{name} (@{handle})" if name else f"@{handle}"


def post_book(post: dict) -> Book:
    text = (post.get("record") or {}).get("text", "")
    card = _external(post)
    first = text.split("\n", 1)[0][:140]
    title = (first if len(first.strip(" .…-–—")) >= 3 else "") or card.get("title") or first or "(a post without text)"
    note = social.counts(likes=post.get("likeCount"), reposts=post.get("repostCount"), replies=post.get("replyCount"))
    return make_book(
        SOURCE, post["uri"], title, authors=_who(post.get("author") or {}), subjects=note,
        bookshelves="NSFW" if adult(post) else "",
        issued=((post.get("record") or {}).get("createdAt") or post.get("indexedAt") or "")[:10],
        summary="\n\n".join(filter(None, [text, card.get("uri", ""), card.get("title", ""), _quoted(post)])),
    )


def _replies(nodes: list[dict]) -> list[social.Reply]:
    out = []
    for node in nodes:
        post = node.get("post")
        if not post:
            continue  # blocked or not found
        if not social.settings.nsfw and adult(post):
            continue
        text = (post.get("record") or {}).get("text", "")
        link = _external(post).get("uri", "")
        out.append(social.Reply(
            _who(post.get("author") or {}), "\n".join(filter(None, [text, link])), _replies(node.get("replies") or []),
            f"{post.get('likeCount', 0)} likes",
        ))
    return out


def fetch_text(http: httpx.Client, uri: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    match = _URI.fullmatch(uri)
    if not match:
        raise BookNotAvailable(uri)
    if not match.group(1).startswith("did:"):  # from a bsky.app address with a handle
        did = social.get_json(http, f"{PUBLIC}/com.atproto.identity.resolveHandle", {"handle": match.group(1)}, tick).get("did", "")
        if not did.startswith("did:"):
            raise BookNotAvailable(uri)
        uri = f"at://{did}/app.bsky.feed.post/{match.group(2)}"
    try:
        data = social.get_json(
            http, f"{PUBLIC}/app.bsky.feed.getPostThread", {"uri": uri, "depth": str(THREAD_DEPTH), "parentHeight": "0"},
            tick, max_wait=60.0,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (400, 404):
            raise BookNotAvailable(uri) from exc
        raise
    thread = data.get("thread") or {}
    post = thread.get("post")
    if not post:
        raise BookNotAvailable(uri)
    record = post.get("record") or {}
    card = _external(post)
    body = "\n\n".join(filter(None, [record.get("text", ""), card.get("title", ""), card.get("description", ""), _quoted(post)]))
    byline = f"{_who(post.get('author') or {})} · {(record.get('createdAt') or '')[:10]} · " + social.counts(
        likes=post.get("likeCount"), reposts=post.get("repostCount")
    )
    title = record.get("text", "").split("\n", 1)[0][:140] or card.get("title") or "Bluesky post"
    replies = sorted(thread.get("replies") or [], key=lambda n: -((n.get("post") or {}).get("likeCount") or 0))
    return social.compose(
        title, byline, body, card.get("uri", ""), _replies(replies), http, progress, tick,
        own_hosts=("bsky.app",), source_url=web_url(uri),
    )


def web_url(uri: str) -> str:
    match = _URI.fullmatch(uri)
    if not match:
        return "https://bsky.app/"
    return f"https://bsky.app/profile/{quote(match.group(1), safe=':')}/post/{match.group(2)}"


def recognise(host: str, path: str) -> str | None:
    """The at:// URI of a post at a bsky.app address (with a handle or a DID)."""
    if host != "bsky.app":
        return None
    match = re.fullmatch(r"/profile/([^/]+)/post/([A-Za-z0-9]+)/?", path)
    if not match:
        return None
    uri = f"at://{match.group(1)}/app.bsky.feed.post/{match.group(2)}"
    return uri if _URI.fullmatch(uri) else None
