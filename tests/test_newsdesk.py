"""The news and social sources: Reddit, Bluesky, Mastodon, Lobsters, Lemmy, dev.to, front pages, X."""


import httpx
import pytest

from lectern import (
    bluesky,
    feeds,
    frontpages,
    net,
    newsdesk,
    reddit,
    social,
    sources,
    starts,
    xapi,
)
from lectern.ui import symbols, tabs


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    social.clear_cache()
    monkeypatch.setattr(social, "settings", social.Settings())
    monkeypatch.setattr(social, "pace", lambda host, tick=None, gap=0: None)
    monkeypatch.setattr(reddit, "_token", None)
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    monkeypatch.delenv("REDDIT_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("X_BEARER_TOKEN", raising=False)
    monkeypatch.setattr(social, "get_secret", lambda service, account, env="": None)
    monkeypatch.setattr(social, "has_secret", lambda service, account, env="": False)
    yield
    social.clear_cache()


@pytest.fixture
def serve(monkeypatch):
    """Answers by URL without its query; records every request."""
    seen: list[httpx.Request] = []

    def install(routes: dict):
        def handler(request: httpx.Request):
            seen.append(request)
            url = str(request.url.copy_with(query=None))
            answer = routes.get(url)
            if answer is None:
                return httpx.Response(404, text="missing")
            if isinstance(answer, httpx.Response):
                return answer
            if isinstance(answer, (dict, list)):
                return httpx.Response(200, json=answer)
            return httpx.Response(200, content=answer if isinstance(answer, bytes) else answer.encode())

        monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True))
        return seen

    return install


ARTICLE = b"<html><head><title>The Article</title></head><body><article><p>" + b"Body of the linked article. " * 40 + b"</p></article></body></html>"


def html_response(body=ARTICLE):
    return httpx.Response(200, content=body, headers={"Content-Type": "text/html; charset=utf-8"})


# -- Reddit ----------------------------------------------------------------------

REDDIT_POST = {
    "id": "abc123", "title": "A link post", "author": "alice", "subreddit": "python", "score": 42, "num_comments": 2,
    "is_self": False, "url": "https://blog.example/post", "created_utc": 1700000000, "over_18": False, "selftext": "",
}
REDDIT_LISTING = {"data": {"children": [
    {"kind": "t3", "data": REDDIT_POST},
    {"kind": "t3", "data": {**REDDIT_POST, "id": "nsfw01", "title": "Not safe", "over_18": True}},
]}}
REDDIT_THREAD = [
    {"data": {"children": [{"kind": "t3", "data": REDDIT_POST}]}},
    {"data": {"children": [
        {"kind": "t1", "data": {"author": "bob", "body": "Top comment", "score": 10, "replies": {"data": {"children": [
            {"kind": "t1", "data": {"author": "carol", "body": "A reply", "score": 3, "replies": ""}},
            {"kind": "more", "data": {}},
        ]}}}},
    ]}},
]


def test_reddit_front_page_leaves_out_nsfw_and_is_cached(serve):
    seen = serve({"https://www.reddit.com/r/popular/hot.json": REDDIT_LISTING})
    books = sources.search("reddit", "")
    assert [b.title for b in books] == ["A link post"]
    assert books[0].subjects == "r/python · 42 points, 2 comments" and books[0].authors == "u/alice"
    assert books[0].url == "https://www.reddit.com/comments/abc123"
    assert seen[0].url.params["raw_json"] == "1"
    sources.search("reddit", "")
    assert len(seen) == 1  # the front page is cached
    social.settings = social.Settings(nsfw=True)
    assert len(sources.search("reddit", "")) == 2


def test_reddit_subreddit_and_search(serve):
    seen = serve({
        "https://www.reddit.com/r/python+rust/hot.json": REDDIT_LISTING,
        "https://www.reddit.com/r/python/search.json": REDDIT_LISTING,
        "https://www.reddit.com/search.json": REDDIT_LISTING,
    })
    social.settings = social.Settings(subreddits=("python", "rust"))
    assert sources.search("reddit", "")
    sources.search("reddit", "r/python asyncio sort:new")
    assert seen[-1].url.path == "/r/python/search.json"
    assert seen[-1].url.params["q"] == "asyncio" and seen[-1].url.params["restrict_sr"] == "1" and seen[-1].url.params["sort"] == "new"
    sources.search("reddit", "asyncio")
    assert seen[-1].url.path == "/search.json"


def test_reddit_falls_back_to_old_reddit_and_explains_a_block(serve):
    serve({
        "https://www.reddit.com/r/popular/hot.json": httpx.Response(403, text="blocked"),
        "https://old.reddit.com/r/popular/hot.json": REDDIT_LISTING,
    })
    assert sources.search("reddit", "")
    social.clear_cache()
    serve({"https://www.reddit.com/r/popular/hot.json": httpx.Response(403, text="blocked")})
    with pytest.raises(RuntimeError, match="refuses anonymous"):
        sources.search("reddit", "")


def test_reddit_uses_its_api_with_keys(serve, monkeypatch):
    monkeypatch.setenv("REDDIT_CLIENT_ID", "id")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "secret")
    seen = serve({
        "https://www.reddit.com/api/v1/access_token": {"access_token": "T", "expires_in": 3600},
        "https://oauth.reddit.com/r/popular/hot": REDDIT_LISTING,
    })
    assert sources.search("reddit", "")
    assert seen[-1].headers["Authorization"] == "bearer T"


def test_reddit_post_with_article_and_threaded_comments(serve, tmp_path):
    serve({"https://www.reddit.com/comments/abc123.json": REDDIT_THREAD, "https://blog.example/post": html_response()})
    text = sources.fetch(sources.make_book("reddit", "abc123", "A link post"), tmp_path / "r.txt").read_text()
    assert text.startswith("A link post\n\nr/python · 42 points by u/alice")
    assert "ARTICLE" in text and "Body of the linked article" in text
    assert "REPLIES (2)" in text
    assert "  ▸ bob · 10 points\n  Top comment" in text and "    ▸ carol · 3 points\n    A reply" in text
    assert text.index("bob") < text.index("carol")


def test_reddit_recognises_its_addresses():
    assert sources.recognise("https://www.reddit.com/r/python/comments/abc123/a_title/") == ("reddit", "abc123")
    assert sources.recognise("https://old.reddit.com/comments/abc123") == ("reddit", "abc123")
    assert sources.recognise("https://redd.it/abc123") == ("reddit", "abc123")
    assert sources.recognise("https://www.reddit.com/r/python/") is None


# -- Bluesky ---------------------------------------------------------------------

BSKY_POST = {
    "uri": "at://did:plc:abc/app.bsky.feed.post/3k1", "author": {"handle": "ann.bsky.social", "displayName": "Ann"},
    "record": {"text": "Look at this\nsecond line", "createdAt": "2026-12-01T10:00:00Z"},
    "embed": {"$type": "app.bsky.embed.external#view", "external": {"uri": "https://news.example/a", "title": "News", "description": "D"}},
    "likeCount": 5, "repostCount": 1, "replyCount": 1, "labels": [],
}
BSKY_ADULT = {**BSKY_POST, "uri": "at://did:plc:abc/app.bsky.feed.post/3k2", "labels": [{"val": "porn"}]}


def test_bluesky_whats_hot_and_search(serve):
    seen = serve({
        "https://public.api.bsky.app/xrpc/app.bsky.feed.getFeed": {"feed": [{"post": BSKY_POST}, {"post": BSKY_ADULT}]},
        "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts": {"posts": [BSKY_POST]},
    })
    books = sources.search("bsky", "")
    assert [b.title for b in books] == ["Look at this"]
    assert books[0].authors == "Ann (@ann.bsky.social)" and books[0].issued == "2026-12-01"
    assert seen[0].url.params["feed"] == bluesky.WHATS_HOT
    assert books[0].url == "https://bsky.app/profile/did:plc:abc/post/3k1"
    sources.search("bsky", "rust sort:new")
    assert seen[-1].url.params["q"] == "rust" and seen[-1].url.params["sort"] == "latest"


def test_bluesky_thread(serve, tmp_path):
    reply = {**BSKY_POST, "uri": "at://did:plc:b/app.bsky.feed.post/r1", "author": {"handle": "bo.example"},
             "record": {"text": "Nice"}, "embed": None, "likeCount": 2}
    serve({
        "https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread": {"thread": {"post": BSKY_POST, "replies": [
            {"post": reply, "replies": [{"post": {**reply, "record": {"text": "Deeper"}}}]},
            {"$type": "app.bsky.feed.defs#blockedPost"},
        ]}},
        "https://news.example/a": html_response(),
    })
    text = sources.fetch(sources.make_book("bsky", BSKY_POST["uri"], "x"), tmp_path / "b.txt").read_text()
    assert "Ann (@ann.bsky.social) · 2026-12-01" in text and "Body of the linked article" in text
    assert "  ▸ @bo.example · 2 likes\n  Nice" in text and "    ▸ @bo.example" in text and "Deeper" in text


def test_bluesky_addresses_with_a_handle_are_resolved(serve, tmp_path):
    assert sources.recognise("https://bsky.app/profile/ann.bsky.social/post/3k1") == ("bsky", "at://ann.bsky.social/app.bsky.feed.post/3k1")
    seen = serve({
        "https://public.api.bsky.app/xrpc/com.atproto.identity.resolveHandle": {"did": "did:plc:abc"},
        "https://public.api.bsky.app/xrpc/app.bsky.feed.getPostThread": {"thread": {"post": {**BSKY_POST, "embed": None}}},
    })
    sources.fetch(sources.make_book("bsky", "at://ann.bsky.social/app.bsky.feed.post/3k1", "x"), tmp_path / "b.txt")
    assert seen[-1].url.params["uri"] == "at://did:plc:abc/app.bsky.feed.post/3k1"


# -- Mastodon --------------------------------------------------------------------

STATUS = {
    "id": "111", "created_at": "2026-12-02T09:00:00Z", "content": "<p>Hello <b>world</b></p>", "spoiler_text": "",
    "sensitive": False, "media_attachments": [], "account": {"acct": "eve@example.social", "display_name": "Eve"},
    "favourites_count": 7, "reblogs_count": 2, "replies_count": 1, "url": "https://example.social/@eve/111",
    "card": {"url": "https://news.example/m", "title": "Card"}, "in_reply_to_id": None,
}
LINK = {"url": "https://paper.example/story", "title": "A story", "provider_name": "Paper", "description": "What happened",
        "history": [{"uses": "3"}, {"uses": "4"}]}


def test_mastodon_trends_mix_posts_and_links(serve):
    serve({
        "https://mastodon.social/api/v1/trends/statuses": [STATUS, {**STATUS, "id": "112"}, {**STATUS, "id": "113", "sensitive": True, "media_attachments": [{}]}],
        "https://mastodon.social/api/v1/trends/links": [LINK],
    })
    books = sources.search("mastodon", "")
    assert [(b.source, b.title) for b in books] == [("mastodon", "Hello world"), ("mastodon", "Hello world"), ("web", "A story")]
    assert books[0].key == "mastodon.social:111" and books[0].authors == "Eve (@eve@example.social)"
    assert books[2].subjects == "shared 7 times this week"


def test_mastodon_words_read_a_hashtag(serve):
    seen = serve({"https://mastodon.social/api/v1/timelines/tag/opensource": [STATUS]})
    assert sources.search("mastodon", "open source")
    assert seen[-1].url.path == "/api/v1/timelines/tag/opensource"


def test_mastodon_thread(serve, tmp_path):
    reply = {**STATUS, "id": "120", "in_reply_to_id": "111", "content": "<p>First reply</p>", "account": {"acct": "fay"}}
    deeper = {**STATUS, "id": "121", "in_reply_to_id": "120", "content": "<p>Second</p>", "account": {"acct": "gus"}}
    serve({
        "https://mastodon.social/api/v1/statuses/111": STATUS,
        "https://mastodon.social/api/v1/statuses/111/context": {"ancestors": [], "descendants": [reply, deeper]},
        "https://news.example/m": html_response(),
    })
    text = sources.fetch(sources.make_book("mastodon", "mastodon.social:111", "x"), tmp_path / "m.txt").read_text()
    assert text.startswith("Hello world\n\n@eve@example.social")
    assert "  ▸ @fay" in text and "    ▸ @gus" in text and "Body of the linked article" in text
    assert sources.recognise("https://mastodon.social/@eve/111") == ("mastodon", "mastodon.social:111")


# -- Lobsters, Lemmy, dev.to -------------------------------------------------------

STORY = {"short_id": "xibh7v", "title": "Post-Quantum SSH", "url": "https://bauer.example/pq", "score": 93, "comment_count": 2,
         "submitter_user": "pm", "tags": ["security"], "created_at": "2026-12-04T14:34:00-06:00", "description": ""}


def test_lobsters_front_page_search_and_story(serve, tmp_path):
    search_page = """<ol><li id="story_mzkw9y" data-shortid="mzkw9y" class="story"><div class="details">
      <h2 class="link"><a class="u-url" href="https://video.example/v">Porting a Triemap to Rust</a></h2>
      <ul class="tags"><li><a class="tag">rust</a></li></ul>
      <div class="byline"><a class="u-author h-card" href="/~ohrv">ohrv</a> <time datetime="2025-11-03 09:40:13">x</time></div>
    </div></li></ol>"""
    comments = [
        {"short_id": "c1", "parent_comment": None, "comment_plain": "Clear advice", "commenting_user": "dr", "score": 4, "is_deleted": False},
        {"short_id": "c2", "parent_comment": "c1", "comment_plain": "Agreed", "commenting_user": "ed", "score": 1, "is_deleted": False},
    ]
    serve({
        "https://lobste.rs/hottest.json": [STORY],
        "https://lobste.rs/search": search_page,
        "https://lobste.rs/s/xibh7v.json": {**STORY, "comments": comments},
        "https://bauer.example/pq": html_response(),
    })
    books = sources.search("lobsters", "")
    assert books[0].title == "Post-Quantum SSH" and books[0].url == "https://lobste.rs/s/xibh7v"
    found = sources.search("lobsters", "triemap")
    assert [(b.key, b.title, b.authors, b.issued) for b in found] == [("mzkw9y", "Porting a Triemap to Rust", "ohrv", "2025-11-03")]
    text = sources.fetch(books[0], tmp_path / "l.txt").read_text()
    assert "93 points by pm · security" in text and "  ▸ dr · 4 points\n  Clear advice" in text and "    ▸ ed" in text
    assert sources.recognise("https://lobste.rs/s/xibh7v/post_quantum") == ("lobsters", "xibh7v")


def test_lemmy_hot_and_threaded_comments(serve, tmp_path):
    view = {"post": {"id": 5, "name": "A post", "url": "https://site.example/p", "published": "2026-12-05T15:00:00Z", "nsfw": False},
            "creator": {"name": "lu"}, "community": {"name": "tech", "actor_id": "https://lemmy.world/c/tech", "nsfw": False},
            "counts": {"score": 36, "comments": 2}}
    adult = {**view, "post": {**view["post"], "id": 6, "nsfw": True}}
    comments = [
        {"comment": {"id": 10, "path": "0.10", "content": "Top"}, "creator": {"name": "a"}, "counts": {"score": 3}},
        {"comment": {"id": 11, "path": "0.10.11", "content": "Under"}, "creator": {"name": "b"}, "counts": {"score": 1}},
    ]
    serve({
        "https://lemmy.world/api/v3/post/list": {"posts": [view, adult]},
        "https://lemmy.world/api/v3/post": {"post_view": view},
        "https://lemmy.world/api/v3/comment/list": {"comments": comments},
        "https://site.example/p": html_response(),
    })
    books = sources.search("lemmy", "")
    assert [b.key for b in books] == ["lemmy.world:5"] and books[0].subjects.startswith("!tech@lemmy.world")
    text = sources.fetch(books[0], tmp_path / "le.txt").read_text()
    assert "  ▸ a · 3 points\n  Top" in text and "    ▸ b · 1 points\n    Under" in text
    assert books[0].url == "https://lemmy.world/post/5"


def test_devto_top_tag_and_article(serve, tmp_path):
    article = {"id": 9, "path": "/jess/a-post-1abc", "title": "A post", "user": {"name": "Jess"}, "tag_list": ["rust"],
               "public_reactions_count": 5, "comments_count": 1, "published_at": "2026-12-04T00:00:00Z", "description": "D"}
    seen = serve({
        "https://dev.to/api/articles": [article],
        "https://dev.to/api/articles/jess/a-post-1abc": {**article, "body_html": "<p>The whole article.</p>", "reading_time_minutes": 3},
        "https://dev.to/api/comments": [{"body_html": "<p>Nice</p>", "user": {"name": "Kim"}, "children": [
            {"body_html": "<p>Thanks</p>", "user": {"name": "Jess"}, "children": []}]}],
    })
    books = sources.search("devto", "")
    assert books[0].key == "/jess/a-post-1abc" and books[0].url == "https://dev.to/jess/a-post-1abc"
    sources.search("devto", "Rust")
    assert seen[-1].url.params["tag"] == "rust"
    text = sources.fetch(books[0], tmp_path / "d.txt").read_text()
    assert "The whole article." in text and "  ▸ Kim\n  Nice" in text and "    ▸ Jess\n    Thanks" in text


# -- front pages ------------------------------------------------------------------

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>BBC News</title>
<item><title>Storm hits coast</title><link>https://www.bbc.co.uk/news/1</link><pubDate>Fri, 04 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Election result</title><link>https://www.bbc.co.uk/news/2</link><pubDate>Sat, 05 Dec 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_front_pages_read_the_chosen_presets(serve):
    feeds.full_content.clear()
    seen = serve({frontpages.PRESETS["bbc"][1]: RSS})
    social.settings = social.Settings(frontpages=("bbc", "nonsense"))
    books = sources.search("frontpages", "")
    assert [b.title for b in books] == ["Election result", "Storm hits coast"] and books[0].source == "web"
    assert [b.title for b in sources.search("frontpages", "storm")] == ["Storm hits coast"]
    assert len(seen) == 1  # the filter works on the cached page
    assert frontpages.unknown(["bbc", "nonsense"]) == ["nonsense"]
    social.settings = social.Settings()
    assert [feed.title for feed in frontpages.chosen()] == [frontpages.PRESETS[name][0] for name in frontpages.DEFAULT]


# -- X ------------------------------------------------------------------------------


def test_x_is_absent_without_a_token():
    assert "x" not in sources.SEARCHABLE
    assert sources.recognise("https://x.com/someone/status/123") is None


def test_x_searches_through_the_api_with_a_token(serve, monkeypatch, tmp_path):
    monkeypatch.setattr(social, "get_secret", lambda service, account, env="": "TOKEN" if service == xapi.SERVICE else None)
    data = {"data": [{"id": "1", "text": "Hello from X https://t.co/a", "author_id": "u1", "created_at": "2026-12-01T00:00:00Z",
                      "public_metrics": {"like_count": 3}, "entities": {"urls": [{"expanded_url": "https://blog.example/x"}]}}],
            "includes": {"users": [{"id": "u1", "username": "ann", "name": "Ann"}]}}
    seen = serve({
        "https://api.x.com/2/tweets/search/recent": data,
        "https://api.x.com/2/tweets/1": {"data": data["data"][0], "includes": data["includes"]},
        "https://blog.example/x": html_response(),
    })
    books = xapi.search(net.client(), "rust")
    assert books[0].authors == "Ann (@ann)" and seen[-1].headers["Authorization"] == "Bearer TOKEN"
    assert seen[-1].url.params["query"] == "rust -is:retweet"
    with net.client() as http:
        text = xapi.fetch_text(http, "1")
    assert "Body of the linked article" in text


# -- the app's view of them ----------------------------------------------------------


def test_news_sources_are_in_the_news_category_with_badges():
    news = tabs.members("news")
    for source in newsdesk.NAMES:
        assert source in sources.SEARCHABLE and source in sources.ALWAYS_LISTED
        assert source in news
        assert symbols.BADGES[source][0] and len(symbols.BADGES[source][1]) <= symbols.PLAIN_WIDTH
        assert source in starts.DEFAULT_REASONS
    assert tabs.narrow("in:reddit rust", news) == (("reddit",), "rust", "")


def test_settings_are_read_from_the_meta_table():
    meta = {social.SUBREDDITS_KEY: "r/python, rust bad!name", social.MASTODON_KEY: "https://fosstodon.org/",
            social.LEMMY_KEY: "not a host", social.NSFW_KEY: "on", social.FRONTPAGES_KEY: "bbc ars"}
    found = newsdesk.configure(lambda key, default="": meta.get(key, default))
    assert found.subreddits == ("python", "rust") and found.mastodon == "fosstodon.org"
    assert found.lemmy == social.DEFAULT_LEMMY and found.nsfw and found.frontpages == ("bbc", "ars")


def test_a_thread_is_depth_limited():
    deep = social.Reply("a", "0")
    node = deep
    for depth in range(1, 10):
        child = social.Reply("a", str(depth))
        node.replies.append(child)
        node = child
    assert len(social.thread_lines([deep], max_depth=3)) == 4


def test_a_failing_article_does_not_sink_the_post(serve, tmp_path):
    serve({"https://www.reddit.com/comments/abc123.json": REDDIT_THREAD, "https://blog.example/post": httpx.Response(500)})
    text = sources.fetch(sources.make_book("reddit", "abc123", "x"), tmp_path / "r.txt").read_text()
    assert "[The article could not be loaded: blog.example answered HTTP 500]" in text and "Top comment" in text


async def test_settings_save_the_news_sources(catalog, tmp_path, monkeypatch):
    from textual.widgets import Checkbox, Input

    from lectern.app import LecternApp
    from lectern.ui.settings import SettingsScreen

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(140, 40)) as pilot:
        app.push_screen(SettingsScreen("news"))
        await pilot.pause(0.2)
        screen = app.screen
        screen.query_one("#news-subreddits", Input).value = "r/python rust"
        screen.query_one("#news-mastodon", Input).value = "https://fosstodon.org"
        screen.query_one("#news-frontpages", Input).value = "bbc lwn"
        screen.query_one("#news-nsfw", Checkbox).value = True
        await pilot.pause(0.1)
        screen.save_news()
        await pilot.pause(0.1)
        assert app.catalog.get_meta(social.SUBREDDITS_KEY, "") == "python rust"
        assert app.catalog.get_meta(social.MASTODON_KEY, "") == "fosstodon.org"
        assert social.settings.frontpages == ("bbc", "lwn") and social.settings.nsfw
        screen.query_one("#news-frontpages", Input).value = "bbc nowhere"
        screen.save_news()
        assert social.settings.frontpages == ("bbc", "lwn")  # refused


def test_a_bluesky_post_of_a_dot_and_a_link_takes_the_link_title():
    from lectern import bluesky

    post = {
        "uri": "at://did:plc:x/app.bsky.feed.post/1", "author": {"handle": "someone.bsky.social"},
        "record": {"text": ".", "createdAt": "2026-12-05T10:00:00Z"},
        "embed": {"$type": "app.bsky.embed.external#view", "external": {"uri": "https://example.org/a", "title": "A report on emissions"}},
    }
    assert bluesky.post_book(post).title == "A report on emissions"
