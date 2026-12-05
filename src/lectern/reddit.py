"""Reddit: front pages of subreddits, search, and posts with their comments.

Without keys Reddit is read through its public JSON (www.reddit.com, then
old.reddit.com); Reddit refuses that to many networks. With the keys of a
Reddit "script" or "installed" app (Reddit's own, free route for clients), it
uses the official API: REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET in the
environment, or "id:secret" in the keychain under the service lectern-reddit.

The query: ``r/python`` keeps one subreddit (``r/python+rust`` several);
words search, in it or everywhere; ``sort:new`` lists the newest.
Posts marked NSFW are left out unless Settings › News allows them.
"""

from __future__ import annotations

import re
import time

import httpx

from lectern import net, remote, social
from lectern import query as queries
from lectern.catalog import Book
from lectern.net import BookNotAvailable, Progress
from lectern.query import Query
from lectern.remote import MAX_SEARCH_WAIT, SEARCH_LIMIT, Tick, make_book, no_tick

SOURCE = "reddit"
NAME = "Reddit"
WWW = "https://www.reddit.com"
OLD = "https://old.reddit.com"
OAUTH = "https://oauth.reddit.com"
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
SERVICE = "lectern-reddit"  # keychain: account "app", password "client_id:client_secret"
GAP = 2.0  # seconds between requests: Reddit allows anonymous clients few
MAX_COMMENTS = 300
COMMENT_DEPTH = 6

_SUB = re.compile(r"(?<!\S)/?r/([A-Za-z0-9_+]{2,200})/?(?!\S)")
_ID = re.compile(r"[a-z0-9]{4,10}")

_token: tuple[str, float] | None = None  # access token, when it expires


class Blocked(Exception):
    """Reddit refuses anonymous requests from here."""


def credentials() -> tuple[str, str] | None:
    import os

    if os.environ.get("REDDIT_CLIENT_ID", "").strip() and os.environ.get("REDDIT_CLIENT_SECRET", "").strip():
        return os.environ["REDDIT_CLIENT_ID"].strip(), os.environ["REDDIT_CLIENT_SECRET"].strip()
    stored = social.get_secret(SERVICE, "app")
    if stored and ":" in stored:
        client, _, secret = stored.partition(":")
        return client, secret
    return None


def _bearer(http: httpx.Client, tick: Tick) -> str | None:
    """An application-only OAuth token, when there are keys."""
    global _token
    if _token and _token[1] > time.time() + 60:
        return _token[0]
    keys = credentials()
    if not keys:
        return None
    social.pace("www.reddit.com", tick, GAP)
    response = http.post(TOKEN_URL, data={"grant_type": "client_credentials"}, auth=keys)
    response.raise_for_status()
    data = response.json()
    if "access_token" not in data:
        raise RuntimeError(f"Reddit did not give a token: {data.get('error', 'no reason given')}")
    _token = (data["access_token"], time.time() + float(data.get("expires_in", 3600)))
    return _token[0]


def _get(http: httpx.Client, path: str, params: dict, tick: Tick, max_wait: float = MAX_SEARCH_WAIT):
    """JSON of a Reddit path, through the API with keys, else www then old.reddit."""
    params = {**params, "raw_json": "1"}
    token = _bearer(http, tick)
    if token:
        for attempt in range(3):
            social.pace("oauth.reddit.com", tick, 1.0)
            response = http.get(f"{OAUTH}{path}", params=params, headers={"Authorization": f"bearer {token}"})
            if response.status_code != 429:
                break
            delay = max(net.retry_after(response) or 10.0 * (attempt + 1), 1.0)
            if delay > max_wait:
                break
            remote.wait(delay, tick)  # as Reddit asks
        response.raise_for_status()
        return response.json()
    last: httpx.HTTPStatusError | None = None
    for base in (WWW, OLD):
        try:
            return social.get_json(http, f"{base}{path.rstrip('/')}.json", params, tick, GAP, max_wait=max_wait)
        except httpx.HTTPStatusError as exc:
            if base == WWW and exc.response.status_code not in (401, 403):
                raise
            last = exc  # refused, or old.reddit wants a login
        except ValueError:  # a login page rather than JSON
            continue
    raise Blocked(
        "Reddit refuses anonymous reading from this network"
        + (f" ({last.response.status_code})" if last is not None else "")
        + "; give Lectern the keys of a Reddit app (see the README) to use its API"
    )


def _listing_path(subs: str, words: str, sort: str) -> tuple[str, dict]:
    if words:
        params = {"q": words, "limit": str(SEARCH_LIMIT), "sort": {"new": "new"}.get(sort, "relevance"), "type": "link"}
        if subs:
            return f"/r/{subs}/search", params | {"restrict_sr": "1"}
        return "/search", params
    return f"/r/{subs or 'popular'}/{'new' if sort == 'new' else 'hot'}", {"limit": str(SEARCH_LIMIT)}


def search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    """The front page of the chosen subreddits (r/popular by default), or a search."""
    query = queries.parse(query)
    named = [match.group(1) for match in _SUB.finditer(query.raw)]
    subs = "+".join(named) or ("+".join(social.settings.subreddits) if not query.words else "")
    words = " ".join(
        ("-" if term.negated else "") + (f'"{term.text}"' if term.phrase else term.text)
        for term in query.terms
        if not _SUB.fullmatch(term.raw or term.text) and not term.text.startswith("r/")
    )
    path, params = _listing_path(subs, words, query.sort)

    def load() -> list[Book]:
        data = _get(http, path, params, tick)
        return [post_book(child["data"]) for child in data.get("data", {}).get("children", []) if child.get("kind") == "t3"]

    books = social.cached((SOURCE, path, tuple(sorted(params.items()))), load) if not words else load()
    return [book for book in books if social.settings.nsfw or "NSFW" not in book.bookshelves]


def post_book(post: dict) -> Book:
    note = social.counts(points=post.get("score"), comments=post.get("num_comments"))
    link = "" if post.get("is_self") else post.get("url_overridden_by_dest") or post.get("url") or ""
    issued = time.strftime("%Y-%m-%d", time.gmtime(post["created_utc"])) if post.get("created_utc") else ""
    return make_book(
        SOURCE, post["id"], post.get("title") or "(untitled)",
        authors=f"u/{post.get('author') or '[deleted]'}", subjects=f"r/{post.get('subreddit', '?')} · {note}",
        bookshelves="NSFW" if post.get("over_18") else "", issued=issued,
        summary="\n\n".join(filter(None, [link, (post.get("selftext") or "")[:4000]])),
    )


def _replies(children: list[dict], depth: int = 0) -> list[social.Reply]:
    out = []
    for child in children:
        if child.get("kind") != "t1":
            continue  # "more": the rest of a long thread
        data = child["data"]
        nested = data.get("replies")
        kids = nested.get("data", {}).get("children", []) if isinstance(nested, dict) and depth < COMMENT_DEPTH else []
        out.append(social.Reply(
            data.get("author") or "[deleted]", data.get("body") or "", _replies(kids, depth + 1),
            f"{data.get('score')} points" if data.get("score") is not None else "",
        ))
    return out


def fetch_text(http: httpx.Client, identifier: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    if not _ID.fullmatch(identifier):
        raise BookNotAvailable(identifier)
    try:
        data = _get(
            http, f"/comments/{identifier}",
            {"limit": str(MAX_COMMENTS), "depth": str(COMMENT_DEPTH), "sort": "top"}, tick, max_wait=60.0,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise BookNotAvailable(identifier) from exc
        raise
    try:
        post = data[0]["data"]["children"][0]["data"]
    except (KeyError, IndexError, TypeError) as exc:
        raise BookNotAvailable(identifier) from exc
    comments = data[1]["data"]["children"] if len(data) > 1 else []
    link = "" if post.get("is_self") else post.get("url_overridden_by_dest") or post.get("url") or ""
    byline = f"r/{post.get('subreddit')} · {post.get('score', 0)} points by u/{post.get('author')}"
    if post.get("over_18"):
        byline += " · NSFW"
    return social.compose(
        post.get("title") or "(untitled)", byline, post.get("selftext") or "", link, _replies(comments),
        http, progress, tick, own_hosts=("reddit.com", "redd.it"), source_url=web_url(identifier),
    )


def web_url(identifier: str) -> str:
    return f"{WWW}/comments/{identifier}"


def recognise(host: str, path: str) -> str | None:
    """The id of a post at a reddit.com or redd.it address."""
    if host == "redd.it":
        match = re.fullmatch(r"/([a-z0-9]{4,10})/?", path)
        return match.group(1) if match else None
    if host == "reddit.com" or host.endswith(".reddit.com"):
        match = re.search(r"/comments/([a-z0-9]{4,10})(?:/|$)", path)
        return match.group(1) if match else None
    return None
