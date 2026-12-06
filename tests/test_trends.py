"""📈 Trends: parsing each source, merging and ranking, spikes, sparklines, the screens."""

import math
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from lectern import leader, net, remote, social, starts, trends, trendscreen

RSS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<rss xmlns:atom="http://www.w3.org/2005/Atom" xmlns:ht="https://trends.google.com/trending/rss" version="2.0">
  <channel>
    <title>Daily Search Trends</title>
    <item>
      <title>william, prinz von wales</title>
      <ht:approx_traffic>200+</ht:approx_traffic>
      <description/>
      <link>https://trends.google.com/trending/rss?geo=CH</link>
      <pubDate>Sun, 6 Dec 2026 02:50:00 -0800</pubDate>
      <ht:picture>https://example.org/pic1.jpg</ht:picture>
      <ht:picture_source>GALA.de</ht:picture_source>
      <ht:news_item>
        <ht:news_item_title>Prinzessin Charlotte: George eilt zur Hilfe</ht:news_item_title>
        <ht:news_item_snippet/>
        <ht:news_item_url>https://www.gala.de/royals/charlotte.html</ht:news_item_url>
        <ht:news_item_picture>https://example.org/pic1.jpg</ht:news_item_picture>
        <ht:news_item_source>GALA.de</ht:news_item_source>
      </ht:news_item>
      <ht:news_item>
        <ht:news_item_title>Idris Elba spricht übers Älterwerden</ht:news_item_title>
        <ht:news_item_url>https://www.spiegel.de/kultur/elba</ht:news_item_url>
        <ht:news_item_source>Spiegel</ht:news_item_source>
      </ht:news_item>
    </item>
    <item>
      <title>Nina Chuba</title>
      <ht:approx_traffic>5000+</ht:approx_traffic>
      <pubDate>Sun, 6 Dec 2026 03:10:00 -0800</pubDate>
      <ht:news_item>
        <ht:news_item_title>Nina Chuba bei „Wetten, dass..?“</ht:news_item_title>
        <ht:news_item_url>https://www.srf.ch/kultur/chuba</ht:news_item_url>
        <ht:news_item_source>SRF</ht:news_item_source>
      </ht:news_item>
      <ht:news_item>
        <ht:news_item_title>No address</ht:news_item_title>
        <ht:news_item_url>javascript:void(0)</ht:news_item_url>
      </ht:news_item>
    </item>
    <item><title> </title><ht:approx_traffic>100+</ht:approx_traffic></item>
  </channel>
</rss>"""

FEATURED = {
    "mostread": {
        "date": "2026-12-05Z",
        "articles": [
            {"title": "Wikipedia:Hauptseite", "namespace": {"id": 4}, "views": 700000, "rank": 1},
            {
                "title": "Nina_Chuba", "namespace": {"id": 0}, "views": 153528, "rank": 2,
                "titles": {"normalized": "Nina Chuba"}, "description": "deutsche Sängerin",
                "view_history": [{"views": 1286}, {"views": 1079}, {"views": 1405}, {"views": 2106}, {"views": 153528}],
                "content_urls": {"desktop": {"page": "https://de.wikipedia.org/wiki/Nina_Chuba"}},
            },
            {"title": "Ralph_Siegel", "namespace": {"id": 0}, "views": 100533, "normalizedtitle": "Ralph Siegel"},
        ],
    }
}
TOP = {"items": [{"year": "2026", "month": "12", "day": "05", "articles": [
    {"article": "Main_Page", "views": 900}, {"article": "Special:Search", "views": 800},
    {"article": "Star_Wars:_Episode_IV", "views": 700}, {"article": "Nina_Chuba", "views": 600},
]}]}
TAGS = [
    {"name": "SilentSunday", "url": "https://mastodon.social/tags/silentsunday", "history": [
        {"day": "1796515200", "accounts": "254", "uses": "287"}, {"day": "1796428800", "accounts": "17", "uses": "30"},
        {"day": "1796342400", "accounts": "3", "uses": "4"}, {"day": "1796256000", "accounts": "4", "uses": "6"},
    ]},
    {"name": "WettenDass", "history": [{"day": "1796515200", "accounts": "52", "uses": "600"}, {"day": "1796428800", "uses": "2"}]},
    {"name": "tiny", "history": [{"day": "1796515200", "accounts": "3", "uses": "6"}, {"uses": "0"}, {"uses": "0"}]},
]
LINKS = [
    {"url": "https://news.example/waltz", "title": "Waltz named press secretary", "provider_name": "The Post",
     "published_at": "2026-12-05T04:43:50.554Z", "history": [{"uses": "3"}, {"uses": "195"}]},
    {"url": "not a link", "title": "skipped"},
]
BSKY_TRENDS = {"trends": [
    {"topic": "7e62", "displayName": "Schumer to retire in 2028", "description": "He won't run again.",
     "link": "/profile/did:plc:abc/feed/7e62", "startedAt": "2026-12-06T10:14:21.864446+00:00", "postCount": 138, "status": "trending"},
    {"displayName": "Nina Chuba", "link": "/profile/did:plc:abc/feed/1", "postCount": 40},
]}
BSKY_TOPICS = {"topics": [{"topic": "Bird photography", "displayName": "Bird photography", "link": "/profile/x/feed/2"}]}
PAGEVIEWS = {"items": [
    {"timestamp": f"202611{day:02d}00", "views": 1000 + day} for day in range(1, 29)
] + [{"timestamp": "2026112900", "views": 15000}]}
GDELT = {"query_details": {"title": "climate", "date_resolution": "day"}, "timeline": [{"series": "Article Count", "data": [
    {"date": "20251207T000000Z", "value": 3835, "norm": 140932},
    {"date": "20251208T000000Z", "value": 5056, "norm": 181068},
    {"date": "20251209T000000Z", "value": 9000, "norm": 159244},
    {"date": "20251210T000000Z", "value": 12, "norm": 159244},
]}]}
NGRAM = [{"ngram": "Bahnhof", "parent": "", "type": "NGRAM", "timeseries": [0.0, 1e-7, 2e-7, 4e-7, 0.0]}]


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    social.clear_cache()
    monkeypatch.setattr(social, "settings", social.Settings())
    monkeypatch.setattr(social, "pace", lambda host, tick=None, gap=0: None)
    monkeypatch.setattr(remote, "wait", lambda seconds, tick: tick())
    monkeypatch.setattr(trends, "settings", trends.Settings(geo="CH"))
    yield
    social.clear_cache()


@pytest.fixture
def serve(monkeypatch):
    """Answers by URL without its query; records every request."""
    seen: list[httpx.Request] = []

    def install(routes: dict):
        def handler(request: httpx.Request):
            seen.append(request)
            answer = routes.get(str(request.url.copy_with(query=None)))
            if answer is None:
                return httpx.Response(404, text="missing")
            if isinstance(answer, httpx.Response):
                return answer
            if isinstance(answer, (dict, list)):
                return httpx.Response(200, json=answer)
            return httpx.Response(200, content=answer.encode() if isinstance(answer, str) else answer)

        monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True))
        return seen

    return install


# -- parsing ------------------------------------------------------------------------


def test_google_trends_rss_is_read_and_ranked_by_traffic():
    found = trends.parse_google(RSS.encode(), "CH")
    assert [item.title for item in found] == ["Nina Chuba", "william, prinz von wales"]
    chuba, william = found
    assert (chuba.rank, chuba.traffic, chuba.amount) == (1, "5000+ searches", 5000)
    assert [news.source for news in chuba.news] == ["SRF"]  # the item without an address is left out
    assert [(news.title, news.source) for news in william.news][1] == ("Idris Elba spricht übers Älterwerden", "Spiegel")
    assert william.news[0].picture == "https://example.org/pic1.jpg"
    assert william.moment == datetime(2026, 12, 6, 10, 50, tzinfo=UTC)
    assert "geo=CH" in william.url and "q=william" in william.url


def test_broken_rss_gives_nothing_rather_than_an_error():
    assert trends.parse_google(b"<html>Error 400</html>") == []
    assert trends.amount("2K+") == 2000 and trends.amount("1,000,000+") == 1e6 and trends.amount("") == 0


def test_wikipedia_most_read_from_the_featured_feed():
    found = trends.parse_most_read(FEATURED, "de")
    assert [item.title for item in found] == ["Nina Chuba", "Ralph Siegel"]
    chuba = found[0]
    assert chuba.rank == 1 and chuba.article == "de:Nina Chuba" and chuba.traffic == "153,528 views"
    assert chuba.ratio == pytest.approx(153528 / statistics_median([1286, 1079, 1405, 2106]))
    assert chuba.description == "deutsche Sängerin" and chuba.when.startswith("2026-12-05")
    assert found[1].url == "https://de.wikipedia.org/wiki/Ralph_Siegel" and found[1].ratio is None


def statistics_median(values):
    import statistics

    return statistics.median(values)


def test_wikipedia_top_without_namespaces():
    found = trends.parse_top(TOP, "en")
    assert [item.title for item in found] == ["Star Wars: Episode IV", "Nina Chuba"]
    assert found[1].article == "en:Nina Chuba" and found[1].when.startswith("2026-12-05")


def test_wikipedia_falls_back_to_the_top_list(serve):
    today = datetime(2026, 12, 6, tzinfo=UTC)
    serve({"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/xx.wikipedia/all-access/2026/12/05": TOP})
    with net.client() as http:
        found = trends.wikipedia_hot(http, "xx", today=today)
    assert [item.title for item in found] == ["Star Wars: Episode IV", "Nina Chuba"]


def test_mastodon_tags_and_links():
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    tags = trends.parse_mastodon_tags(TAGS, "mastodon.social", now)
    assert [item.title for item in tags] == ["#WettenDass", "#SilentSunday", "#tiny"]  # by posts today
    silent = tags[1]
    assert silent.traffic == "287 posts by 254 people today" and silent.ratio == pytest.approx(287 / 6)
    assert tags[0].url == "https://mastodon.social/tags/WettenDass"
    assert tags[2].ratio is None  # six posts make no spike
    links = trends.parse_mastodon_links(LINKS, 4)
    assert len(links) == 1 and links[0].rank == 4 and links[0].traffic == "shared 198 times this week"
    assert links[0].news[0].source == "The Post"


def test_bluesky_trends_and_topics():
    found = trends.parse_bluesky(BSKY_TRENDS)
    assert found[0].title == "Schumer to retire in 2028" and found[0].traffic == "138 posts · trending"
    assert found[0].url == "https://bsky.app/profile/did:plc:abc/feed/7e62" and found[0].moment.year == 2026
    assert trends.parse_bluesky(BSKY_TOPICS)[0].title == "Bird photography"


def test_bluesky_falls_back_to_trending_topics(serve):
    seen = serve({"https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrendingTopics": BSKY_TOPICS})
    with net.client() as http:
        assert [item.title for item in trends.bluesky_hot(http)] == ["Bird photography"]
    assert seen[0].url.path.endswith("getTrends")


def test_names_repeated_in_headlines_rise():
    titles = [
        ("Jensen Huang says chips are back", "https://a.example/1", "Ars"),
        ("Why Jensen Huang wears leather", "https://b.example/2", "Verge"),
        ("The European Central Bank holds rates", "https://c.example/3", "BBC"),
        ("How The Rates Work", "https://d.example/4", "HN"),
        ("European Central Bank: what next", "https://e.example/5", "Guardian"),
        ("Show HN: The thing", "https://f.example/6", "HN"),
        ("Ask HN: The thing", "https://g.example/7", "HN"),
    ]
    found = trends.rising_names(titles)
    names = {item.title: item for item in found}
    assert set(names) >= {"Jensen Huang", "European Central Bank"}
    assert "The" not in names and "HN" not in names and "Show" not in names
    assert names["Jensen Huang"].traffic == "in 2 headlines" and len(names["Jensen Huang"].news) == 2


# -- merging and ranking ----------------------------------------------------------------


def test_names_are_normalised_and_loosely_the_same():
    assert trends.normalise("#SilentSunday") == "silent sunday"
    assert trends.normalise("Zürich (Stadt)") == "zurich"
    assert trends.normalise("Wetten, dass..?") == "wetten dass"
    assert trends.same("silent sunday", "silentsunday")
    assert trends.same("fort hood", "2009 fort hood shooting")
    assert not trends.same("police", "police chief resigns over budget")  # one word is not enough
    assert not trends.same("bill kaulitz", "tom kaulitz")


def test_merging_keeps_every_source_and_ranks_several_sources_first():
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    evidence = [
        *trends.parse_google(RSS.encode(), "CH"),
        *trends.parse_most_read(FEATURED, "de"),
        *trends.parse_mastodon_tags(TAGS, "mastodon.social", now),
        *trends.parse_bluesky(BSKY_TRENDS),
    ]
    topics = trends.merge(evidence, now)
    first = topics[0]
    assert first.title == "Nina Chuba" and first.sources == ["google", "wikipedia", "bsky"]
    assert first.article == "de:Nina Chuba" and first.url == "https://www.srf.ch/kultur/chuba"
    assert first.ratio == pytest.approx(153528 / 1345.5)
    assert len({topic.key for topic in topics}) == len(topics)
    assert [topic.score for topic in topics] == sorted((topic.score for topic in topics), reverse=True)
    assert sum(len(topic.evidence) for topic in topics) == len(evidence)


def test_recent_topics_outrank_old_ones():
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    old = trends.Evidence("bsky", "Old news", 1, when=(now - timedelta(days=10)).isoformat())
    new = trends.Evidence("bsky", "New news", 2, when=(now - timedelta(hours=1)).isoformat())
    assert [topic.title for topic in trends.merge([old, new], now)] == ["New news", "Old news"]


# -- numbers ------------------------------------------------------------------------------


def test_spike_is_the_last_value_over_the_usual_median():
    assert trends.spike_ratio([10, 10, 12, 8, 150]) == pytest.approx(15.0)
    assert trends.spike_ratio([1, 2]) is None
    assert math.isinf(trends.spike_ratio([0, 0, 0, 5]))
    assert trends.spike_ratio([0, 0, 0, 0]) is None
    assert trends.spike_ratio([100] * 40 + [1, 1, 1] * 10 + [3], window=28) == pytest.approx(3.0)  # only the last 28 count
    assert trends.ratio_text(15.2) == "15×" and trends.ratio_text(1.84) == "1.8×" and trends.ratio_text(math.inf) == "new"
    assert trends.human(153528) == "154k" and trends.human(2106) == "2.1k" and trends.human(0.0412) == "0.041"


def test_sparklines():
    assert trends.sparkline([]) == ""
    assert trends.sparkline([0, 1, 2, 3, 4, 5, 6, 7]) == "▁▂▃▄▅▆▇█"
    assert trends.sparkline([5, 5, 5]) == "▄▄▄" and trends.sparkline([0, 0]) == "▁▁"
    squeezed = trends.sparkline([1] * 99 + [50] + [1] * 100, 20)
    assert len(squeezed) == 20 and "█" in squeezed  # the spike survives the squeeze
    assert len(trends.sparkline([1, 2, 3], 30)) == 30


# -- word history ---------------------------------------------------------------------


def test_history_answers_are_parsed():
    points = trends.parse_pageviews(PAGEVIEWS)
    assert points[0] == (datetime(2026, 11, 1, tzinfo=UTC), 1001.0) and len(points) == 29
    timeline, resolution = trends.parse_gdelt(GDELT)
    assert resolution == "day" and timeline[2] == (datetime(2025, 12, 9, tzinfo=UTC), 9000.0)
    assert trends.parse_gdelt({}) == ([], "")
    years = trends.parse_ngram(NGRAM)
    assert years[1] == (datetime(1801, 1, 1, tzinfo=UTC), pytest.approx(0.1)) and trends.parse_ngram([]) == []


def test_pageviews_daily_and_monthly(serve):
    now = datetime(2026, 12, 6, tzinfo=UTC)
    seen = serve({})
    with net.client() as http:
        missing = trends.pageviews(http, "de", "Nobody Here", "30d", now=now)
    assert missing.note == "no views recorded" and not missing.points
    assert "/daily/20261106/20261206" in str(seen[-1].url)
    base = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/de.wikipedia/all-access/user/Nina_Chuba"
    serve({f"{base}/daily/20261106/20261206": PAGEVIEWS, f"{base}/monthly/20211201/20261130": PAGEVIEWS})
    with net.client() as http:
        week = trends.pageviews(http, "de", "Nina Chuba", "7d", now=now)
        years = trends.pageviews(http, "de", "Nina Chuba", "5y", now=now)  # whole months only
    assert week.unit == "views/day" and week.points[-1][1] == 15000 and week.points[0][0] >= now - timedelta(days=7)
    assert week.ratio == pytest.approx(15000 / 1014.5) and week.url == "https://de.wikipedia.org/wiki/Nina_Chuba"
    assert years.unit == "views/month" and len(years.points) == 29


def test_gdelt_drops_the_unfinished_day_and_says_its_errors(serve):
    serve({trends.GDELT: GDELT})
    with net.client() as http:
        (series,) = trends.gdelt_volume(http, "climate", "1y", "en", "")
    assert series.unit == "articles/day" and series.values == [3835, 5056, 9000]
    assert series.ratio == pytest.approx(9000 / 4445.5)
    serve({trends.GDELT: "The specified phrase is too short."})
    with net.client() as http, pytest.raises(ValueError, match="too short"):
        trends.gdelt_volume(http, "ai", "7d", "en", "")
    assert trends.gdelt_query('Nina "Chuba"') == '"Nina Chuba"' and trends.gdelt_query("climate") == "climate"


def test_ngram_is_yearly_and_trimmed(serve):
    seen = serve({trends.NGRAM: NGRAM})
    with net.client() as http:
        (short,) = trends.ngram_frequency(http, "Bahnhof", "30d", "de", "")
        assert not seen and short.note.startswith("yearly only")  # nothing asked
        (every,) = trends.ngram_frequency(http, "Bahnhof", "all", "de", "")
    assert every.label == "Google Books (de)" and len(every.points) == 4  # the empty last year left out
    assert seen[0].url.params["corpus"] == "de"


def test_history_gathers_the_sources_and_explains_failures(monkeypatch):
    calls = []

    def views(http, term, span, language, geo, tick):
        calls.append((term, span, language, geo))
        return [trends.Series("wikipedia", f"Wikipedia {language} · {term}", "views/day", [(datetime(2026, 12, 5, tzinfo=UTC), 5.0)])]

    def broken(http, term, span, language, geo, tick):
        raise httpx.ConnectError("down")

    monkeypatch.setitem(trends.PROVIDERS, "wikipedia", views)
    monkeypatch.setitem(trends.PROVIDERS, "gdelt", broken)
    monkeypatch.setattr(trends, "settings", trends.Settings(geo="CH", off=frozenset({"ngram"})))
    found = trends.history(" Nina  Chuba ", "7d", "de")
    assert [series.source for series in found] == ["wikipedia", "gdelt", "google"]
    assert found[1].failed and "connection problem" in found[1].note
    assert found[2].failed and found[2].note == "not available: the official API is in alpha"
    assert calls == [("Nina Chuba", "7d", "de", "CH")]
    trends.history("Nina Chuba", "7d", "de")
    assert len(calls) == 1  # kept on disk
    trends.history("Nina Chuba", "7d", "de", fresh=True)
    assert len(calls) == 2
    with pytest.raises(ValueError):
        trends.history("x", "2w")


# -- hot now, together --------------------------------------------------------------------


def test_hot_merges_every_source_and_keeps_them_for_a_while(serve, monkeypatch):
    monkeypatch.setattr(starts, "_featured_feed", lambda http, source, language, tick, today: FEATURED)
    monkeypatch.setattr(trends, "headlines_hot", lambda http, tick, warn: trends.rising_names([
        ("Nina Chuba sings", "https://x.example/1", "BBC"), ("Nina Chuba again", "https://x.example/2", "NPR"),
    ]))
    seen = serve({
        trends.GOOGLE_RSS: RSS,
        "https://mastodon.social/api/v1/trends/tags": TAGS,
        "https://mastodon.social/api/v1/trends/links": LINKS,
        "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends": BSKY_TRENDS,
    })
    warnings, partials = [], []
    topics = trends.hot("ch", "de", warn=warnings.append, partial=partials.append)
    assert not warnings and topics[0].title == "Nina Chuba"
    assert set(topics[0].sources) == {"google", "wikipedia", "bsky", "headlines"}
    assert next(request for request in seen if request.url.host == "trends.google.com").url.params["geo"] == "CH"
    asked = len(seen)
    assert [topic.title for topic in trends.hot("CH", "de")] == [topic.title for topic in topics]
    assert len(seen) == asked  # kept on disk for a few minutes


def test_old_answers_are_pruned(tmp_path):
    import os

    folder = tmp_path / "trends"
    (folder / "charts").mkdir(parents=True)
    old, new, chart = folder / "hot-google-CH-1.json", folder / "hot-google-DE-2.json", folder / "charts" / "c.png"
    for path in (old, new, chart):
        path.write_text("[]")
    week_ago = datetime.now(UTC).timestamp() - trends.KEEP_SECONDS - 10
    os.utime(old, (week_ago, week_ago))
    os.utime(chart, (week_ago, week_ago))
    trends.prune()
    assert not old.exists() and not chart.exists() and new.exists()


def test_a_failing_source_is_told_and_left_out(serve, monkeypatch):
    monkeypatch.setattr(trends, "settings", trends.Settings(geo="XX", off=frozenset({"wikipedia", "headlines", "mastodon"})))
    serve({
        trends.GOOGLE_RSS: httpx.Response(400, text="Bad Request"),
        "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrends": BSKY_TRENDS,
    })
    warnings = []
    topics = trends.hot("", "en", warn=warnings.append)
    assert [topic.sources for topic in topics] == [["bsky"], ["bsky"]]
    assert warnings == ["Google Trends: Google Trends has no trends for “XX”"]


def test_cancelling_stops_hot(monkeypatch):
    def slow(*args, **kwargs):
        import time

        time.sleep(0.5)
        return []

    monkeypatch.setattr(trends, "_hot_source", slow)

    def tick():
        raise net.Cancelled

    with pytest.raises(net.Cancelled):
        trends.hot("CH", "de", tick)


# -- spikes for the Feed -----------------------------------------------------------------


def test_spikes_say_how_far_above_the_usual(serve, monkeypatch):
    monkeypatch.setattr(trends, "resolve_article", lambda term, language, tick=None: {"Nina Chuba": "Nina Chuba"}.get(term, ""))
    yesterday = datetime.now(UTC) - timedelta(1)
    days = [yesterday - timedelta(days=n) for n in range(29, -1, -1)]
    data = {"items": [{"timestamp": f"{day:%Y%m%d}00", "views": 1000 if day != yesterday else 15000} for day in days]}
    end = datetime.now(UTC).date()
    start = end - timedelta(days=trends.BASELINE + 2)
    base = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/de.wikipedia/all-access/user/Nina_Chuba"
    serve({f"{base}/daily/{start:%Y%m%d}/{end:%Y%m%d}": data})
    found = trends.spikes(["Nina Chuba", "zzqqxx", "nina chuba "], "de")
    assert len(found) == 1
    spike = found[0]
    assert (spike.term, spike.source, spike.value) == ("Nina Chuba", "wikipedia", 15000)
    assert spike.ratio == pytest.approx(15.0) and spike.url == "https://de.wikipedia.org/wiki/Nina_Chuba"
    assert str(spike) == "Nina Chuba: 15× usual Wikipedia views yesterday"
    assert trends.spikes(["Nina Chuba"], "de", min_ratio=20) == []


# -- settings ------------------------------------------------------------------------------


def test_settings_read_and_saved(monkeypatch):
    meta = {}
    trends.save(meta.__setitem__, "ch", "https://fosstodon.org/", {"gdelt", "nonsense"})
    assert meta == {trends.GEO_KEY: "CH", trends.MASTODON_KEY: "fosstodon.org", trends.OFF_KEY: "gdelt"}
    found = trends.configure(lambda key, default="": meta.get(key, default))
    assert found.country == "CH" and found.instance == "fosstodon.org" and not found.on("gdelt") and found.on("ngram")
    assert trends.parse_geo("us-ca") == "US-CA" and trends.parse_geo("Switzerland") == ""
    monkeypatch.setenv("LC_ALL", "")
    monkeypatch.setenv("LC_CTYPE", "")
    monkeypatch.setenv("LANG", "de_CH.UTF-8")
    assert trends.default_geo() == "CH" and trends.Settings().country == "CH"
    assert trends.Settings().instance == social.settings.mastodon


# -- the screens ------------------------------------------------------------------------------


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern.app import LecternApp

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    return LecternApp(db_path=tmp_path / "catalog.db")


def _topics():
    now = datetime.now(UTC)
    return trends.merge([
        *trends.parse_google(RSS.encode(), "CH"), *trends.parse_most_read(FEATURED, "de"), *trends.parse_bluesky(BSKY_TRENDS),
    ], now)


def test_trends_has_a_place_in_the_menus():
    from lectern.app import LecternApp, MainScreen, ReaderScreen

    lists = leader.menu_for(False, True, (LecternApp, MainScreen))
    assert lists["g"][1]["T"][1] == "trends"
    reader = leader.menu_for(True, False, (LecternApp, ReaderScreen))
    assert reader["x"][1]["w"][1] == "word_history"


def test_topic_rows_have_two_lines_with_badges_traffic_and_age():
    topic = _topics()[0]
    prompt = trendscreen.topic_prompt(topic, 1, datetime(2026, 12, 6, 14, tzinfo=UTC)).plain
    first, second = prompt.split("\n")
    assert first == "  1. Nina Chuba"
    assert "5000+ searches" in second and "153,528 views" in second and "usual" in second and "h ago" in second
    details = trendscreen.topic_details(topic).plain
    assert "deutsche Sängerin" in details and "NEWS (1)" in details and "SRF" in details
    assert [book.source for _, book in trendscreen.readable(topic)] == ["wikipedia", "web"]


def test_series_rows_show_sparklines_numbers_and_notes():
    points = [(datetime(2026, 11, day, tzinfo=UTC), float(value)) for day, value in zip(range(1, 6), [10, 10, 12, 8, 150])]
    rows = trendscreen.series_rows([
        trends.Series("wikipedia", "Wikipedia de · Nina Chuba", "views/day", points, 15.0),
        trends.Series("google", "Google Trends", "", [], note="not available: the official API is in alpha", failed=True),
    ], 40).plain
    assert "Wikipedia de · Nina Chuba  views/day · 2026-11-01 – 2026-11-05" in rows
    assert "█" in rows and "min 8 · max 150 · last 150 · 15× usual" in rows
    assert "✗ not available: the official API is in alpha" in rows
    years = [(datetime(1800 + n, 1, 1, tzinfo=UTC), float(n)) for n in range(10)]
    rows = trendscreen.series_rows([trends.Series("ngram", "Google Books (de)", "per million words", years)], 40, ("gdelt",)).plain
    assert "per million words · 1800 – 1809" in rows and rows.endswith("GDELT\n  ⏳ asking…")


def test_a_chart_is_drawn_with_pillow(tmp_path):
    points = [(datetime(2026, 11, day, tzinfo=UTC), float(day * day)) for day in range(1, 11)]
    path = trendscreen.chart([trends.Series("gdelt", "GDELT news", "articles/day", points)], tmp_path / "c.png", 300, 80)
    from PIL import Image

    with Image.open(path) as image:
        assert image.size == (300, 80)
    assert trendscreen.chart([trends.Series("gdelt", "GDELT news", "", [])], tmp_path / "d.png") is None


async def test_the_trends_screen_lists_reads_and_shows_word_history(app, monkeypatch):
    from textual.widgets import Input, Static

    from lectern.picker import PickerScreen

    asked = []

    def fake_hot(geo, language, tick, warn, partial, fresh=False):
        asked.append((geo, language, fresh))
        partial(_topics()[:1])
        return _topics()

    def fake_history(term, span, language, geo, tick, partial, fresh=False):
        asked.append((term, span))
        points = [(datetime(2026, 11, day, tzinfo=UTC), float(day)) for day in range(1, 29)]
        return [trends.Series("wikipedia", f"Wikipedia {language} · {term}", "views/day", points, 1.5, "https://de.wikipedia.org/wiki/Nina_Chuba")]

    monkeypatch.setattr(trends, "hot", fake_hot)
    monkeypatch.setattr(trends, "history", fake_history)
    opened = []
    monkeypatch.setattr(app, "open_book", lambda book, paragraph=None: opened.append(book))
    async with app.run_test(size=(140, 40)) as pilot:
        app.catalog.set_meta(trends.GEO_KEY, "CH")
        app.wiki_language = "de"
        app.action_trends()
        await pilot.pause(0.3)
        screen = app.screen
        assert isinstance(screen, trendscreen.TrendsScreen)
        listing = screen.query_one(trendscreen.TopicList)
        assert listing.topics[0].title == "Nina Chuba" and len(listing.topics) > 1
        assert asked[0] == ("CH", "de", False)
        assert "Google Trends CH" in str(screen.query_one("#trends-bar", Static).render())
        assert "deutsche Sängerin" in str(screen.query_one("#topic-text", Static).render())
        await pilot.press("enter")  # an article and a news item: which one?
        await pilot.pause(0.2)
        assert isinstance(app.screen, PickerScreen)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert opened and opened[0].source == "wikipedia" and opened[0].key == "de:Nina Chuba"
        assert app.screen is screen
        await pilot.press("h")
        await pilot.pause(0.3)
        history = app.screen
        assert isinstance(history, trendscreen.WordHistoryScreen) and history.term == "Nina Chuba"
        text = str(history.query_one("#history-text", Static).render())
        assert "Wikipedia de · Nina Chuba" in text and "1.5× usual" in text
        await pilot.press("4")
        await pilot.pause(0.3)
        assert asked[-1] == ("Nina Chuba", "1y") and history.span == "1y"
        await pilot.press("slash")
        history.query_one("#history-term", Input).value = "Ralph Siegel"
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert asked[-1] == ("Ralph Siegel", "1y")
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert app.screen is screen
        await pilot.press("r")
        await pilot.pause(0.3)
        assert asked[-1] == ("CH", "de", True)
        app.catalog.set_meta(trends.GEO_KEY, "DE")  # as Settings › Trends does
        trends.configure(app.catalog.get_meta)
        screen.on_screen_resume()
        await pilot.pause(0.3)
        assert asked[-1] == ("DE", "de", False)


def test_word_history_of_the_word_in_the_reader(catalog):
    class Reading:
        def _word_here(self):
            return "Bahnhof"

    class Holder(trendscreen.TrendsActions):
        def __init__(self):
            self.catalog, self.screen, self.pushed = catalog, Reading(), []

        def push_screen(self, screen):
            self.pushed.append(screen)

    holder = Holder()
    holder.action_word_history()
    assert isinstance(holder.pushed[0], trendscreen.WordHistoryScreen) and holder.pushed[0].term == "Bahnhof"


async def test_settings_have_a_trends_section(app):
    from textual.widgets import Checkbox, Input

    from lectern.ui.settings import SettingsScreen

    async with app.run_test(size=(140, 40)) as pilot:
        app.push_screen(SettingsScreen("trends"))
        await pilot.pause(0.2)
        screen = app.screen
        screen.query_one("#trends-geo", Input).value = "de"
        screen.query_one("#trends-mastodon", Input).value = "fosstodon.org"
        screen.save_trends()
        assert app.catalog.get_meta(trends.GEO_KEY, "") == "DE" and trends.settings.instance == "fosstodon.org"
        screen.query_one("#trends-src-gdelt", Checkbox).value = False
        await pilot.pause(0.1)
        assert app.catalog.get_meta(trends.OFF_KEY, "") == "gdelt" and not trends.settings.on("gdelt")
        screen.query_one("#trends-geo", Input).value = "Switzerland"
        screen.save_trends()
        assert app.catalog.get_meta(trends.GEO_KEY, "") == "DE"  # refused
