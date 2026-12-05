"""Link aggregators and community sites with open APIs: Lobsters, Lemmy, dev.to.

Each lists its front page without a query (cached for a few minutes) and
opens a story with its linked article and threaded comments.

    Lobsters  hottest.json; words search (sort:new the newest)
    Lemmy     the Hot posts of one instance (Settings › News; lemmy.world)
    dev.to    the top articles of the day; a word lists a tag (rust, python)
"""

from __future__ import annotations

import re
from urllib.parse import quote

import httpx
from lxml import html as lxml_html

from lectern import documents, remote, social
from lectern import query as queries
from lectern.catalog import Book
from lectern.net import BookNotAvailable, Progress
from lectern.query import Query
from lectern.remote import SEARCH_LIMIT, Tick, make_book, no_tick

LOBSTERS = "lobsters"
LEMMY = "lemmy"
DEVTO = "devto"
NAMES = {LOBSTERS: "Lobsters", LEMMY: "Lemmy", DEVTO: "dev.to"}

LOBSTERS_SITE = "https://lobste.rs"
DEVTO_API = "https://dev.to/api"

_LOBSTERS_ID = re.compile(r"[a-z0-9]{4,10}")
_LEMMY_KEY = re.compile(r"([a-z0-9.-]+):(\d{1,15})")
_DEVTO_PATH = re.compile(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def _words(query: Query) -> str:
    return " ".join(("-" if term.negated else "") + (f'"{term.text}"' if term.phrase else term.text) for term in query.terms)


# -- Lobsters ------------------------------------------------------------------


def lobsters_search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    words = _words(query)
    if not words:
        page = "newest" if query.sort == "new" else "hottest"
        stories = social.cached((LOBSTERS, page), lambda: social.get_json(http, f"{LOBSTERS_SITE}/{page}.json", None, tick))
        return [lobsters_book(story) for story in stories]
    # Search has no JSON; its page is read instead.
    params = {"q": words, "what": "stories", "order": "newest" if query.sort == "new" else "relevance"}
    social.pace("lobste.rs", tick)
    return parse_lobsters_search(remote.get(http, f"{LOBSTERS_SITE}/search", params, tick).text)


def lobsters_book(story: dict) -> Book:
    return make_book(
        LOBSTERS, story["short_id"], story.get("title") or story["short_id"],
        authors=story.get("submitter_user") if isinstance(story.get("submitter_user"), str) else (story.get("submitter_user") or {}).get("username", ""),
        subjects=" ".join(story.get("tags") or []) + " · " + social.counts(points=story.get("score"), comments=story.get("comment_count")),
        issued=(story.get("created_at") or "")[:10],
        summary="\n\n".join(filter(None, [story.get("url", ""), story.get("description_plain") or social.html_text(story.get("description") or "")])),
    )


def parse_lobsters_search(page: str) -> list[Book]:
    root = lxml_html.fromstring(page)
    books = []
    for item in root.xpath('//li[@data-shortid]'):
        link = item.xpath('.//a[contains(concat(" ", @class, " "), " u-url ")]')
        if not link:
            continue
        author = item.xpath('.//a[contains(concat(" ", @class, " "), " u-author ")]/text()')
        when = item.xpath(".//time/@datetime")
        tags = item.xpath('.//ul[@class="tags"]//a/text()')
        href = link[0].get("href", "")
        books.append(make_book(
            LOBSTERS, item.get("data-shortid"), link[0].text_content().strip(),
            authors=author[0].strip() if author else "", subjects=" ".join(tags), issued=when[0][:10] if when else "",
            summary=href if href.startswith("http") else "",
        ))
    return books[:SEARCH_LIMIT]


def lobsters_text(http: httpx.Client, identifier: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    if not _LOBSTERS_ID.fullmatch(identifier):
        raise BookNotAvailable(identifier)
    story = _json_or_missing(http, f"{LOBSTERS_SITE}/s/{identifier}.json", None, tick, identifier)
    by_parent: dict[str | None, list[dict]] = {}
    for comment in story.get("comments") or []:
        by_parent.setdefault(comment.get("parent_comment"), []).append(comment)

    def build(parent: str | None, depth: int) -> list[social.Reply]:
        return [
            social.Reply(
                comment.get("commenting_user") if isinstance(comment.get("commenting_user"), str) else (comment.get("commenting_user") or {}).get("username", "?"),
                "" if comment.get("is_deleted") else comment.get("comment_plain") or social.html_text(comment.get("comment") or ""),
                build(comment["short_id"], depth + 1) if depth < social.MAX_DEPTH else [],
                f"{comment.get('score', 0)} points",
            )
            for comment in by_parent.get(parent, [])
        ]

    user = story.get("submitter_user")
    user = user if isinstance(user, str) else (user or {}).get("username", "?")
    byline = f"{story.get('score', 0)} points by {user} · {' '.join(story.get('tags') or [])}"
    return social.compose(
        story.get("title") or identifier, byline, story.get("description_plain") or social.html_text(story.get("description") or ""),
        story.get("url") or "", build(None, 0), http, progress, tick, own_hosts=("lobste.rs",),
        source_url=f"{LOBSTERS_SITE}/s/{identifier}",
    )


# -- Lemmy ---------------------------------------------------------------------


def lemmy_search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    instance = social.settings.lemmy
    api = f"https://{instance}/api/v3"
    words = _words(query)
    sort = "New" if query.sort == "new" else ("Hot" if not words else "TopAll")
    if words:
        params = {"q": words, "type_": "Posts", "sort": sort, "listing_type": "All", "limit": str(SEARCH_LIMIT)}
        posts = social.get_json(http, f"{api}/search", params, tick).get("posts", [])
    else:
        params = {"sort": sort, "type_": "All", "limit": str(SEARCH_LIMIT)}
        posts = social.cached((LEMMY, instance, sort), lambda: social.get_json(http, f"{api}/post/list", params, tick).get("posts", []))
    return [lemmy_book(view, instance) for view in posts if social.settings.nsfw or not _lemmy_nsfw(view)]


def _lemmy_nsfw(view: dict) -> bool:
    return bool((view.get("post") or {}).get("nsfw") or (view.get("community") or {}).get("nsfw"))


def _community(view: dict) -> str:
    community = view.get("community") or {}
    host = re.sub(r"^https?://([^/]+).*", r"\1", community.get("actor_id", ""))
    return f"!{community.get('name', '?')}@{host}" if host else f"!{community.get('name', '?')}"


def lemmy_book(view: dict, instance: str) -> Book:
    post = view["post"]
    counts = view.get("counts") or {}
    return make_book(
        LEMMY, f"{instance}:{post['id']}", post.get("name") or str(post["id"]),
        authors=(view.get("creator") or {}).get("name", ""),
        subjects=f"{_community(view)} · " + social.counts(points=counts.get("score"), comments=counts.get("comments")),
        bookshelves="NSFW" if _lemmy_nsfw(view) else "", issued=(post.get("published") or "")[:10],
        summary="\n\n".join(filter(None, [post.get("url", ""), (post.get("body") or "")[:4000]])),
    )


def lemmy_text(http: httpx.Client, key: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    match = _LEMMY_KEY.fullmatch(key)
    instance = social.normalise_host(match.group(1)) if match else ""
    if not match or not instance:
        raise BookNotAvailable(key)
    api = f"https://{instance}/api/v3"
    view = _json_or_missing(http, f"{api}/post", {"id": match.group(2)}, tick, key).get("post_view") or {}
    post = view.get("post")
    if not post:
        raise BookNotAvailable(key)
    comments = social.get_json(
        http, f"{api}/comment/list",
        {"post_id": match.group(2), "sort": "Top", "type_": "All", "max_depth": str(social.MAX_DEPTH), "limit": "50"},
        tick, max_wait=60.0,
    ).get("comments", [])
    by_parent: dict[str, list[dict]] = {}
    for item in comments:
        path = (item.get("comment") or {}).get("path", "0").split(".")
        by_parent.setdefault(path[-2] if len(path) > 1 else "0", []).append(item)

    def build(parent: str) -> list[social.Reply]:
        out = []
        for item in by_parent.get(parent, []):
            comment = item["comment"]
            gone = comment.get("deleted") or comment.get("removed")
            out.append(social.Reply(
                (item.get("creator") or {}).get("name", "?"), "" if gone else comment.get("content", ""),
                build(str(comment["id"])), f"{(item.get('counts') or {}).get('score', 0)} points",
            ))
        return out

    counts = view.get("counts") or {}
    byline = f"{_community(view)} · {counts.get('score', 0)} points by {(view.get('creator') or {}).get('name', '?')}"
    return social.compose(
        post.get("name") or key, byline, post.get("body") or "", post.get("url") or "", build("0"),
        http, progress, tick, own_hosts=(instance,), source_url=post.get("ap_id") or lemmy_url(key),
    )


def lemmy_url(key: str) -> str:
    match = _LEMMY_KEY.fullmatch(key)
    return f"https://{match.group(1)}/post/{match.group(2)}" if match else "https://join-lemmy.org/"


# -- dev.to --------------------------------------------------------------------


def devto_search(http: httpx.Client, query: str | Query, tick: Tick = no_tick) -> list[Book]:
    query = queries.parse(query)
    tag = "".join(re.findall(r"\w+", " ".join(query.words))).lower()
    params = {"per_page": str(SEARCH_LIMIT)}
    if tag:
        params["tag"] = tag
        if query.sort != "new":
            params["top"] = "30"
        articles = social.get_json(http, f"{DEVTO_API}/articles", params, tick)
    else:
        params["top"] = "1"
        articles = social.cached((DEVTO, "top"), lambda: social.get_json(http, f"{DEVTO_API}/articles", params, tick))
    return [devto_book(article) for article in articles if _DEVTO_PATH.fullmatch(article.get("path") or "")]


def devto_book(article: dict) -> Book:
    tags = article.get("tag_list")
    tags = " ".join(tags) if isinstance(tags, list) else str(tags or "")
    return make_book(
        DEVTO, article["path"], article.get("title") or article["path"],
        authors=(article.get("user") or {}).get("name", ""),
        subjects=f"{tags} · " + social.counts(reactions=article.get("public_reactions_count"), comments=article.get("comments_count")),
        issued=(article.get("published_at") or "")[:10], summary=article.get("description") or "",
    )


def devto_text(http: httpx.Client, path: str, progress: Progress | None = None, tick: Tick = no_tick) -> str:
    if not _DEVTO_PATH.fullmatch(path):
        raise BookNotAvailable(path)
    article = _json_or_missing(http, f"{DEVTO_API}/articles{path}", None, tick, path)
    comments = social.get_json(http, f"{DEVTO_API}/comments", {"a_id": str(article["id"])}, tick, max_wait=60.0)

    def build(items: list[dict]) -> list[social.Reply]:
        return [
            social.Reply((item.get("user") or {}).get("name", "?"), social.html_text(item.get("body_html") or ""), build(item.get("children") or []))
            for item in items
        ]

    byline = f"{(article.get('user') or {}).get('name', '?')} · {(article.get('published_at') or '')[:10]} · {article.get('reading_time_minutes', '?')} min read"
    body = documents.fragment_text(article.get("body_html") or "") or article.get("body_markdown") or ""
    return social.compose(
        article.get("title") or path, byline, body, "", build(comments), source_url=f"https://dev.to{path}",
    )


# -- shared ----------------------------------------------------------------------


def _json_or_missing(http: httpx.Client, url: str, params, tick: Tick, key: str):
    try:
        return social.get_json(http, url, params, tick, max_wait=60.0)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (400, 404, 410):
            raise BookNotAvailable(key) from exc
        raise


def web_url(source: str, key: str) -> str:
    if source == LOBSTERS:
        return f"{LOBSTERS_SITE}/s/{quote(key)}"
    if source == LEMMY:
        return lemmy_url(key)
    return f"https://dev.to{key}"


def recognise(host: str, path: str) -> tuple[str, str] | None:
    if host == "lobste.rs":
        match = re.match(r"/s/([a-z0-9]{4,10})(?:/|$)", path)
        return (LOBSTERS, match.group(1)) if match else None
    if host == "dev.to" and _DEVTO_PATH.fullmatch(path.rstrip("/")) and not path.startswith(("/t/", "/search", "/settings", "/api/")):
        return DEVTO, path.rstrip("/")
    if host == social.settings.lemmy:
        match = re.fullmatch(r"/post/(\d{1,15})/?", path)
        return (LEMMY, f"{host}:{match.group(1)}") if match else None
    return None
