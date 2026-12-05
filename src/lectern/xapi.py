"""X (Twitter), through its official v2 API only; it is never scraped.

The source exists only once there is a bearer token: X_BEARER_TOKEN in the
environment, or in the keychain under the service lectern-x, account
"bearer" (``set_token`` puts it there through ``security -i`` on stdin).
Words search the last seven days (search/recent). Without words, a token
of a user (OAuth 2.0 user context) lists that user's home timeline; an
app-only token has no home, and the tab says so.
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
from lectern.remote import Tick, make_book, no_tick

SOURCE = "x"
NAME = "X"
API = "https://api.x.com/2"
SERVICE = "lectern-x"
ACCOUNT = "bearer"
ENV = "X_BEARER_TOKEN"
MAX_RESULTS = 50  # search/recent takes 10–100
TWEET_FIELDS = "created_at,public_metrics,author_id,conversation_id,entities,in_reply_to_user_id,referenced_tweets"
EXPANSIONS = "author_id"
USER_FIELDS = "username,name"

_ID = re.compile(r"\d{1,25}")


class NoToken(Exception):
    """There is no bearer token for X."""


def configured() -> bool:
    """Whether a token exists (the keychain is asked without reading the secret)."""
    return social.has_secret(SERVICE, ACCOUNT, ENV)


def set_token(token: str) -> str:
    """Keep the bearer token; returns where it went."""
    return social.set_secret(SERVICE, ACCOUNT, token, "Lectern: X API bearer token")


def _get(http: httpx.Client, path: str, params: dict | None, tick: Tick, max_wait: float = 20.0) -> dict:
    token = social.get_secret(SERVICE, ACCOUNT, ENV)
    if not token:
        raise NoToken("X needs an API bearer token (see the README); it is never scraped")
    for attempt in range(3):
        social.pace("api.x.com", tick, 1.0)
        response = http.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {token}"})
        if response.status_code != 429:
            break
        reset = response.headers.get("x-rate-limit-reset", "")
        delay = net.retry_after(response) or (max(float(reset) - time.time(), 1.0) if reset.isdecimal() else 15.0 * (attempt + 1))
        if delay > max_wait:
            break
        remote.wait(delay, tick)
    response.raise_for_status()
    return response.json()


def _fields() -> dict:
    return {"tweet.fields": TWEET_FIELDS, "expansions": EXPANSIONS, "user.fields": USER_FIELDS}


def _users(data: dict) -> dict[str, dict]:
    return {user["id"]: user for user in (data.get("includes") or {}).get("users", [])}


def search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    words = " ".join(("-" if term.negated else "") + (f'"{term.text}"' if term.phrase else term.text) for term in query.terms)
    if words:
        data = _get(http, "/tweets/search/recent", {"query": f"{words} -is:retweet", "max_results": str(MAX_RESULTS),
                                                      "sort_order": "recency" if query.sort == "new" else "relevancy", **_fields()}, tick)
    else:
        def home() -> dict:
            try:
                me = _get(http, "/users/me", None, tick)["data"]["id"]
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 403:
                    raise NoToken("an app-only X token has no home timeline: search with words, or use a user token") from exc
                raise
            return _get(http, f"/users/{me}/timelines/reverse_chronological", {"max_results": str(MAX_RESULTS), **_fields()}, tick)

        data = social.cached((SOURCE, "home"), home)
    users = _users(data)
    return [tweet_book(tweet, users) for tweet in data.get("data") or []]


def _who(user: dict | None) -> str:
    return f"{user.get('name', '')} (@{user.get('username', '?')})" if user else "?"


def _link(tweet: dict) -> str:
    for url in ((tweet.get("entities") or {}).get("urls") or []):
        expanded = url.get("unwound_url") or url.get("expanded_url") or ""
        if expanded and not re.match(r"https?://(www\.)?(x|twitter)\.com/", expanded):
            return expanded
    return ""


def tweet_book(tweet: dict, users: dict[str, dict]) -> Book:
    metrics = tweet.get("public_metrics") or {}
    text = tweet.get("text", "")
    return make_book(
        SOURCE, tweet["id"], text.split("\n", 1)[0][:140] or tweet["id"], authors=_who(users.get(tweet.get("author_id", ""))),
        subjects=social.counts(likes=metrics.get("like_count"), reposts=metrics.get("retweet_count"), replies=metrics.get("reply_count")),
        issued=(tweet.get("created_at") or "")[:10], summary="\n\n".join(filter(None, [text, _link(tweet)])),
    )


def fetch_text(http: httpx.Client, identifier: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    if not _ID.fullmatch(identifier):
        raise BookNotAvailable(identifier)
    try:
        data = _get(http, f"/tweets/{identifier}", _fields(), tick, 60.0)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise BookNotAvailable(identifier) from exc
        raise
    tweet = data.get("data")
    if not tweet:
        raise BookNotAvailable(identifier)
    users = _users(data)
    replies: list[social.Reply] = []
    try:  # replies of the last seven days, as far as search/recent reaches
        found = _get(http, "/tweets/search/recent", {"query": f"conversation_id:{tweet.get('conversation_id', identifier)}",
                                                      "max_results": "100", **_fields()}, tick)
        users |= _users(found)
        by_parent: dict[str, list[dict]] = {}
        for reply in found.get("data") or []:
            parent = next((ref["id"] for ref in reply.get("referenced_tweets") or [] if ref.get("type") == "replied_to"), identifier)
            by_parent.setdefault(parent, []).append(reply)

        def build(parent: str, depth: int) -> list[social.Reply]:
            return [
                social.Reply(_who(users.get(item.get("author_id", ""))), item.get("text", ""),
                             build(item["id"], depth + 1) if depth < social.MAX_DEPTH else [])
                for item in reversed(by_parent.get(parent, []))
            ]

        replies = build(identifier, 0)
    except httpx.HTTPStatusError:
        pass  # the tweet still reads
    metrics = tweet.get("public_metrics") or {}
    byline = f"{_who(users.get(tweet.get('author_id', '')))} · {(tweet.get('created_at') or '')[:10]} · " + social.counts(
        likes=metrics.get("like_count"), reposts=metrics.get("retweet_count")
    )
    text = tweet.get("text", "")
    return social.compose(
        text.split("\n", 1)[0][:140] or "Post on X", byline, text, _link(tweet), replies, http, progress, tick,
        own_hosts=("x.com", "twitter.com", "t.co"), source_url=web_url(identifier),
    )


def web_url(identifier: str) -> str:
    return f"https://x.com/i/status/{identifier}"


def recognise(host: str, path: str) -> str | None:
    if host not in ("x.com", "twitter.com", "mobile.twitter.com", "mobile.x.com"):
        return None
    match = re.fullmatch(r"/[^/]+/status/(\d{1,25})(?:/.*)?", path)
    return match.group(1) if match else None
