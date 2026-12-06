"""The 🎵 Music & video tab: its sources (faked servers, a faked yt-dlp), the tab, its start page, and playing."""

import json

import httpx
import pytest
from test_media import Fake
from textual.widgets import Input

from lectern import catalog, media, mediasources, net, paths, social, sources, starts
from lectern import query as queries
from lectern.media import Track
from lectern.remote import make_book
from lectern.ui import symbols, tabs


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """No pauses between requests, nothing remembered from another test, emoji."""
    monkeypatch.setattr(social, "pace", lambda host, tick=None, gap=1.0: None)
    social.clear_cache()
    symbols.set_mode("emoji")
    yield
    social.clear_cache()


def serve(monkeypatch, routes: dict) -> list[httpx.Request]:
    """net.client answers by the start of the URL (without its query); every request is kept."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        url = str(request.url.copy_with(query=None))
        for start, answer in routes.items():
            if url.startswith(start):
                if callable(answer):
                    return answer(request)
                if isinstance(answer, httpx.Response):
                    return answer
                if isinstance(answer, bytes):
                    return httpx.Response(200, content=answer, headers={"Content-Type": "application/rss+xml"})
                return httpx.Response(200, json=answer)
        return httpx.Response(404)

    monkeypatch.setattr(net, "client", lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True))
    return seen


def q(text: str) -> queries.Query:
    return queries.parse(text)


# -- the shapes the sites answer with (trimmed from real answers) -------------------------------

ARCHIVE = {"response": {"docs": [
    {
        "identifier": "botanicgarden2_2610_librivox", "title": "The Botanic Garden, a Poem in Two Parts. Part 2",
        "creator": "Erasmus Darwin", "mediatype": "audio", "downloads": 40447, "runtime": "05:57:25",
        "licenseurl": "http://creativecommons.org/publicdomain/mark/1.0/", "subject": ["librivox", "audiobook"],
        "collection": ["librivoxaudio", "audio_bookspoetry"],
    },
    {"identifier": "gd1977-05-08", "title": "Grateful Dead Live at Barton Hall", "creator": "Grateful Dead", "mediatype": "etree"},
]}}
OPENVERSE = {"result_count": 240, "page_count": 12, "page_size": 20, "page": 1, "results": [
    {
        "id": "304468d2-bc8f-4f3a-a313-3b5c7d063e5d", "title": "Jazzy Vibes #81 - Jazz Piano Medley",
        "foreign_landing_url": "https://freesound.org/people/Tri-Tachyon/sounds/541689",
        "url": "https://cdn.freesound.org/previews/541/541689_3492460-hq.mp3", "creator": "Tri-Tachyon",
        "license": "by", "license_version": "4.0", "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "provider": "freesound", "source": "freesound", "category": None, "filetype": "mp3", "duration": 62608,
        "tags": [{"name": "Jazz", "accuracy": None}, {"name": "Piano", "accuracy": None}],
        "attribution": "\"Jazzy Vibes #81\" by Tri-Tachyon is licensed under CC BY 4.0.", "mature": False,
    },
    {
        "id": "9e54779c", "title": "Uplifting", "foreign_landing_url": "https://www.jamendo.com/track/1193995",
        "url": "https://prod-1.storage.jamendo.com/?trackid=1193995&format=mp32", "creator": "StereoResonance",
        "license": "by-nc-nd", "license_version": "3.0", "source": "jamendo", "duration": 119000, "mature": False,
    },
    {"id": "adult", "title": "Not here", "url": "https://x.example/a.mp3", "mature": True},
]}


def commons_file(title: str, kind: str, mime: str, duration: float = 121.96) -> dict:
    return {
        "ns": 6, "title": f"File:{title}", "index": 1,
        "imageinfo": [{
            "size": 1478996, "duration": duration, "mime": mime, "mediatype": kind,
            "url": f"https://upload.wikimedia.org/wikipedia/commons/2/21/{title}?utm_source=commons.wikimedia.org&utm_campaign=imageinfo",
            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{title}",
            "extmetadata": {
                "ImageDescription": {"value": "A <b>live</b> recording.", "source": "commons-desc-page"},
                "Artist": {"value": "<a href=\"//commons.wikimedia.org/wiki/User:Han\">Jason M. C., Han</a>"},
                "LicenseShortName": {"value": "CC BY-SA 4.0"}, "DateTimeOriginal": {"value": "2020-03-06"},
            },
        }],
    }


COMMONS = {"batchcomplete": True, "query": {"pages": [
    commons_file("Sinfonia No.11 - Bach.ogg", "AUDIO", "application/ogg"),
    commons_file("Tour of the Moon in 4K.webm", "VIDEO", "video/webm", 300.0),
    commons_file("Invention.mid", "AUDIO", "audio/midi"),
    commons_file("Moon.jpg", "BITMAP", "image/jpeg", 0),
]}}
SEPIA = {"total": 10000, "data": [
    {
        "uuid": "da5463ca-fbc7-4311-948a-356594d5c70a", "shortUUID": "sXGnj113k5GYzdzzYmr4cY",
        "publishedAt": "2025-05-11T20:43:40.247Z", "name": "Installing Linux Doesn't Need to Change",
        "category": {"id": 15, "label": "Science & Technology"}, "licence": {"id": None, "label": "Unknown"},
        "language": {"id": "en", "label": "English"}, "description": "People online complain…", "duration": 639,
        "url": "https://spectra.video/videos/watch/da5463ca-fbc7-4311-948a-356594d5c70a", "views": 1086,
        "isLive": False, "nsfw": False,
        "channel": {"name": "trafotin", "displayName": "Trafotin", "host": "spectra.video"},
    },
    {"name": "Not this", "url": "https://x.example/videos/watch/1", "nsfw": True},
]}
ITUNES = {"resultCount": 1, "results": [{
    "wrapperType": "track", "kind": "podcast", "collectionId": 1291579828, "artistName": "Prof. Greg Jackson",
    "collectionName": "History That Doesn't Suck",
    "collectionViewUrl": "https://podcasts.apple.com/us/podcast/history-that-doesnt-suck/id1291579828?uo=4",
    "feedUrl": "https://rss.example.net/v2/feed/history", "releaseDate": "2026-11-30T04:00:00Z", "trackCount": 239,
    "primaryGenreName": "History",
}]}
CHART = {"feed": {"title": "Top Shows", "results": [
    {"artistName": "The New York Times", "id": "1200361736", "name": "The Daily", "kind": "podcasts"},
    {"artistName": "Prof. Greg Jackson", "id": "1291579828", "name": "History That Doesn't Suck", "kind": "podcasts"},
]}}
OLD_CHART = {"feed": {"entry": [{"im:name": {"label": "The Daily"}, "id": {"label": "https://…/id1200361736", "attributes": {"im:id": "1200361736"}}}]}}
LOOKUP = {"resultCount": 2, "results": [
    {"collectionId": 1200361736, "collectionName": "The Daily", "artistName": "The New York Times",
     "feedUrl": "https://feeds.example.com/the-daily", "collectionViewUrl": "https://podcasts.apple.com/us/podcast/the-daily/id1200361736"},
    {**ITUNES["results"][0]},
]}
FEED = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>History That Doesn't Suck</title>
<item><title>Ep 1: The Founding</title><link>https://show.example/1</link><pubDate>Mon, 01 Jan 2024 08:00:00 GMT</pubDate>
<description>&lt;p&gt;How it began.&lt;/p&gt;</description><itunes:duration>3723</itunes:duration>
<enclosure url="https://cdn.example/ep1.mp3" type="audio/mpeg" length="1"/></item>
<item><title>Ep 2: The Trailer</title><pubDate>Mon, 01 Jul 2024 08:00:00 GMT</pubDate><itunes:duration>01:02</itunes:duration>
<enclosure url="https://cdn.example/ep2.mp3" type="audio/mpeg"/></item>
<item><title>Ep 3: On film</title><link>https://show.example/3</link><pubDate>Mon, 02 Dec 2024 08:00:00 GMT</pubDate>
<enclosure url="https://cdn.example/ep3.mp4" type="video/mp4"/></item>
<item><title>A note, nothing to play</title><link>https://show.example/note</link><pubDate>Tue, 03 Dec 2024 08:00:00 GMT</pubDate></item>
</channel></rss>"""
YTDLP = {
    "id": "bach", "title": "bach", "_type": "playlist", "extractor": "youtube:search", "webpage_url": "ytsearch15:bach",
    "entries": [
        {
            "_type": "url", "ie_key": "Youtube", "id": "6JQm5aSjX6g", "url": "https://www.youtube.com/watch?v=6JQm5aSjX6g",
            "title": "Bach - Cello Suite No.1", "description": None, "duration": 152.0, "channel": "Yo-Yo Ma",
            "uploader": "Yo-Yo Ma", "view_count": 12345678, "live_status": None, "thumbnails": [],
        },
        {"_type": "url", "ie_key": "YoutubeTab", "id": "UCxyz", "url": "https://www.youtube.com/channel/UCxyz", "title": "A channel"},
    ],
}


# -- each source ---------------------------------------------------------------------------------


def test_archive_audio_and_films_are_the_archives_own_items(monkeypatch):
    seen = serve(monkeypatch, {"https://archive.org/advancedsearch.php": ARCHIVE})
    with net.client() as http:
        found = mediasources.search(http, mediasources.IA_AUDIO, q("darwin -dead"))
    asked = dict(seen[0].url.params)
    assert "mediatype:(audio OR etree)" in asked["q"] and "DjVuTXT" not in asked["q"] and asked["sort[]"] == "downloads desc"
    first = found[0]
    assert first.source == "archive" and first.bookshelves == "audio" and media.of_book(first) == ("archive", None)
    assert first.subjects.startswith("5:57:25 · 40,447 downloads · Public Domain Mark")
    assert first.url == "https://archive.org/details/botanicgarden2_2610_librivox"
    assert [book.key for book in found] == ["botanicgarden2_2610_librivox"]  # -dead: left out here too
    with net.client() as http:
        mediasources.search(http, mediasources.IA_VIDEO, q("chaplin sort:new"))
    assert "mediatype:(movies)" in dict(seen[1].url.params)["q"] and dict(seen[1].url.params)["sort[]"] == "date desc"


def test_archive_start_page_is_this_weeks_most_downloaded_of_chosen_collections(monkeypatch):
    seen = serve(monkeypatch, {"https://archive.org/advancedsearch.php": ARCHIVE})
    with net.client() as http:
        page = mediasources.featured(http, mediasources.IA_AUDIO)
    asked = dict(seen[0].url.params)
    assert asked["sort[]"] == "week desc" and "librivoxaudio" in asked["q"]
    assert page[0][1] == "most downloaded this week"


def test_openverse_audio_plays_its_file_even_without_a_suffix(monkeypatch):
    seen = serve(monkeypatch, {"https://api.openverse.org/v1/audio/": OPENVERSE})
    with net.client() as http:
        found = mediasources.search(http, mediasources.OPENVERSE, q("jazz piano"))
    assert dict(seen[0].url.params)["q"] == "jazz piano"
    assert [book.title for book in found] == ["Jazzy Vibes #81 - Jazz Piano Medley", "Uplifting"]  # not the mature one
    jazz, jamendo = found
    assert jazz.subjects == "1:02 · CC BY 4.0 · via freesound" and jazz.authors == "Tri-Tachyon"
    assert jazz.url == "https://freesound.org/people/Tri-Tachyon/sounds/541689" and "Tags: Jazz, Piano" in jazz.summary
    assert media.of_book(jamendo) == ("own", Track("https://prod-1.storage.jamendo.com/?trackid=1193995&format=mp32", "Uplifting"))
    with net.client() as http:
        page = mediasources.featured(http, mediasources.OPENVERSE)
    assert dict(seen[1].url.params)["category"] == "music" and page[0][1] == "open music"


def test_commons_sounds_and_films_with_their_licence(monkeypatch):
    seen = serve(monkeypatch, {"https://commons.wikimedia.org/w/api.php": COMMONS})
    with net.client() as http:
        found = mediasources.search(http, mediasources.COMMONS, q("bach -organ sort:new"))
    asked = dict(seen[0].url.params)
    assert asked["gsrsearch"] == "bach -organ filetype:audio|video" and asked["gsrnamespace"] == "6"
    assert asked["gsrsort"] == "create_timestamp_desc"
    sound, film = found  # not the MIDI file, nor the picture
    assert sound.bookshelves == "audio" and film.bookshelves == "video"
    assert sound.subjects == "2:01 · CC BY-SA 4.0" and sound.authors == "Jason M. C., Han" and sound.issued == "2020-03-06"
    assert sound.summary == "A live recording." and sound.url == "https://commons.wikimedia.org/wiki/File:Sinfonia%20No.11%20-%20Bach.ogg"  # URLs hold no spaces
    how, track = media.of_book(film)
    assert how == "own" and track.video and not track.web and "utm_" not in track.url
    with net.client() as http:
        mediasources.search(http, mediasources.COMMONS, q("moon kind:video"))
    assert dict(seen[1].url.params)["gsrsearch"] == "moon filetype:video"


def test_commons_start_page_is_its_assessed_media(monkeypatch):
    seen = serve(monkeypatch, {"https://commons.wikimedia.org/w/api.php": COMMONS})
    with net.client() as http:
        page = mediasources.featured(http, mediasources.COMMONS)
    assert [dict(request.url.params)["gsrsearch"] for request in seen] == [
        "hastemplate:Assessments filetype:audio", "hastemplate:Assessments filetype:video",
    ]
    assert page[0][1] == "featured or quality" and len({book.id for book, _ in page}) == 2


def test_peertube_videos_from_sepiasearch_play_as_pages(monkeypatch):
    seen = serve(monkeypatch, {"https://sepiasearch.org/api/v1/search/videos": SEPIA})
    with net.client() as http:
        found = mediasources.search(http, mediasources.PEERTUBE, q("linux date:2025 lang:en sort:new"))
    asked = dict(seen[0].url.params)
    assert asked["search"] == "linux" and asked["sort"] == "-publishedAt" and asked["languageOneOf"] == "en"
    assert asked["startDate"].startswith("2025-01-01") and asked["endDate"].startswith("2025-12-31") and asked["nsfw"] == "false"
    [video] = found  # not the NSFW one
    assert video.authors == "Trafotin @ spectra.video" and video.subjects == "10:39 · 1,086 views · Science & Technology"
    assert video.issued == "2025-05-11" and video.language == "en"
    assert media.of_book(video) == ("own", Track(video.key, video.title, True, web=True))  # mpv with yt-dlp
    with net.client() as http:
        page = mediasources.featured(http, mediasources.PEERTUBE)
    assert dict(seen[1].url.params)["sort"] == "-views" and page[0][1] == "most viewed this week"


def test_peertube_addresses_are_known_as_video_pages():
    assert media.site_kind("https://framatube.org/w/sXGnj113k5GYzdzzYmr4cY") == "video"
    assert media.site_kind("https://spectra.video/videos/watch/da5463ca-fbc7-4311-948a-356594d5c70a") == "video"
    assert media.site_kind("https://en.wikipedia.org/w/index.php") is None


def test_podcasts_are_shows_that_list_their_episodes(monkeypatch):
    seen = serve(monkeypatch, {"https://itunes.apple.com/search": ITUNES})
    with net.client() as http:
        [show] = mediasources.search(http, mediasources.PODCASTS, q("history"))
    assert dict(seen[0].url.params)["media"] == "podcast" and dict(seen[0].url.params)["term"] == "history"
    assert show.bookshelves == "podcast" and show.subjects == "History · 239 episodes" and show.authors == "Prof. Greg Jackson"
    assert media.of_book(show) == ("", None)  # a show does not play: it lists
    assert mediasources.listing(show) == "https://rss.example.net/v2/feed/history"
    assert show.url.startswith("https://podcasts.apple.com/us/podcast/history-that-doesnt-suck/")


def test_a_podcasts_feed_gives_its_episodes_newest_first(monkeypatch):
    serve(monkeypatch, {"https://rss.example.net/v2/feed/history": FEED})
    feed = "https://rss.example.net/v2/feed/history"
    with net.client() as http:
        found = mediasources.search(http, mediasources.PODCASTS, q(feed))
        oldest = mediasources.search(http, mediasources.PODCASTS, q(f"{feed} sort:old -trailer"))
    assert [book.title for book in found] == ["Ep 3: On film", "Ep 2: The Trailer", "Ep 1: The Founding"]  # nothing to play: left out
    film, trailer, first = found
    assert first.subjects == "1:02:03 · episode" and trailer.subjects == "1:02 · episode" and first.authors == "History That Doesn't Suck"
    assert media.of_book(first) == ("own", Track("https://cdn.example/ep1.mp3", "Ep 1: The Founding"))
    assert first.url == "https://show.example/1" and trailer.url == "https://cdn.example/ep2.mp3"
    assert media.of_book(film)[1].video and first.summary == "How it began."
    assert [book.title for book in oldest] == ["Ep 1: The Founding", "Ep 3: On film"]


def test_top_podcasts_with_their_feeds_and_the_older_chart_when_the_first_is_down(monkeypatch):
    seen = serve(monkeypatch, {
        "https://rss.applemarketingtools.com/": CHART, "https://itunes.apple.com/lookup": LOOKUP,
        "https://itunes.apple.com/us/rss/toppodcasts": OLD_CHART,
    })
    with net.client() as http:
        page = mediasources.featured(http, mediasources.PODCASTS)
    assert [book.title for book, _ in page] == ["The Daily", "History That Doesn't Suck"] and page[0][1] == "top podcast"
    assert dict(seen[1].url.params)["id"] == "1200361736,1291579828"  # one lookup for them all
    social.clear_cache()
    serve(monkeypatch, {
        "https://rss.applemarketingtools.com/": httpx.Response(504), "https://itunes.apple.com/lookup": LOOKUP,
        "https://itunes.apple.com/us/rss/toppodcasts": OLD_CHART,
    })
    with net.client() as http:
        assert [book.title for book, _ in mediasources.featured(http, mediasources.PODCASTS)] == ["The Daily"]


class FakeYtdlp:
    """subprocess.Popen for yt-dlp: what it was run with, and its answer."""

    def __init__(self, output: bytes, returncode: int = 0):
        self.output, self.returncode = output, returncode
        self.calls: list[tuple[list[str], dict]] = []
        self.killed = False

    def __call__(self, command, **options):
        self.calls.append((command, options))
        return self

    def communicate(self, timeout=None):
        return self.output, None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return self.returncode


def test_youtube_searches_through_yt_dlp_without_the_terminal(monkeypatch):
    fake = FakeYtdlp(json.dumps(YTDLP).encode())
    monkeypatch.setattr(mediasources, "_which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(mediasources, "_popen", fake)
    with net.client() as http:
        found = mediasources.search(http, mediasources.YOUTUBE, q('bach "cello suite" -live sort:new'))
    command, options = fake.calls[0]
    assert command == ["/bin/yt-dlp", "--flat-playlist", "-J", "--no-warnings", 'ytsearchdate15:bach "cello suite" -live']
    assert options["stdin"] == options["stderr"] == mediasources.subprocess.DEVNULL and options["stdout"] == mediasources.subprocess.PIPE
    [video] = found  # not the channel
    assert video.key == "https://www.youtube.com/watch?v=6JQm5aSjX6g" and video.subjects == "2:32 · 12,345,678 views"
    assert media.of_book(video) == ("own", Track(video.key, "Bach - Cello Suite No.1", True, web=True))
    with net.client() as http:
        assert mediasources.featured(http, mediasources.YOUTUBE) == []  # only what is searched for


def test_yt_dlp_failing_or_absent_says_so(monkeypatch):
    monkeypatch.setattr(mediasources, "_which", lambda name: "/bin/yt-dlp")
    monkeypatch.setattr(mediasources, "_popen", FakeYtdlp(b"", returncode=1))
    with pytest.raises(RuntimeError, match="yt-dlp failed"):
        mediasources.youtube_search(q("bach"))
    monkeypatch.setattr(mediasources, "_which", lambda name: None)
    with pytest.raises(RuntimeError, match="needs yt-dlp"):
        mediasources.youtube_search(q("bach"))


def test_a_cancelled_yt_dlp_is_killed(monkeypatch):
    class Slow(FakeYtdlp):
        def communicate(self, timeout=None):
            raise mediasources.subprocess.TimeoutExpired("yt-dlp", timeout)

    slow = Slow(b"")
    monkeypatch.setattr(mediasources, "_which", lambda name: "/bin/yt-dlp")
    monkeypatch.setattr(mediasources, "_popen", slow)

    def cancel():
        raise net.Cancelled

    with pytest.raises(net.Cancelled):
        mediasources.run_ytdlp(["x"], cancel)
    assert slow.killed


# -- the tab ---------------------------------------------------------------------------------------


def test_the_tab_its_members_aliases_and_badges():
    assert tabs.members("media") == ("iaaudio", "iavideo", "ovaudio", "commonsav", "peertube", "podcasts")
    assert tabs.label("media") == "🎵 Music & video" and tabs.DEFAULT_ORDER.index("media") == tabs.DEFAULT_ORDER.index("images") + 1
    assert [symbols.badge(source).strip() for source in tabs.members("media")] == ["💿", "📼", "🔊", "🎼", "📺", "🎧"]
    assert {tabs.alias(source) for source in tabs.members("media")} == {"iaaudio", "iavideo", "ovaudio", "commonsav", "peertube", "podcast"}
    within = tabs.members("media")
    assert tabs.narrow("in:podcast history", within) == (("podcasts",), "history", "")
    assert tabs.narrow("kind:librivox darwin", within) == (("iaaudio",), "darwin", "")
    assert tabs.narrow("in:commons bach", within) == (("commonsav",), "bach", "")  # Commons' sounds here, its pictures in Images
    assert tabs.narrow("in:commons moon", tabs.members("images"))[0] == ("commons",)
    assert tabs.narrow("in:music bach", within) == (("iaaudio", "ovaudio", "commonsav"), "kind:audio bach", "")
    assert tabs.narrow("bach kind:film", within) == (("iavideo", "commonsav", "peertube"), "bach kind:video", "")
    assert tabs.narrow("in:archive moon", within) == (("iaaudio", "iavideo"), "moon", "")
    assert tabs.narrow("kind:audio dead", ("archive",)) == (("archive",), "kind:audio dead", "")  # the Archive tab's own kind
    assert tabs.narrow("in:hn x", within)[2] == "hn"


def test_yt_dlp_absent_means_no_youtube(monkeypatch):
    assert not mediasources.configure()
    assert "youtube" not in tabs.members("media") and "youtube" not in sources.SEARCHABLE
    monkeypatch.setattr(mediasources, "_which", lambda name: "/usr/bin/yt-dlp" if name == "yt-dlp" else None)
    assert mediasources.configure()
    assert tabs.members("media")[-1] == "youtube" and sources.SEARCHABLE["youtube"] == "YouTube"
    assert tabs.narrow("in:yt bach", tabs.members("media"))[0] == ("youtube",)
    assert "youtube" in tabs.narrow("kind:video bach", tabs.members("media"))[0]
    assert {source for tab in tabs.all_tabs() for source in tabs.members(tab)} == set(sources.SEARCHABLE)
    monkeypatch.setattr(mediasources, "_which", lambda name: None)
    mediasources.configure()
    assert "youtube" not in tabs.members("media")


def test_a_result_reads_as_its_details_and_has_its_page(tmp_path):
    book = make_book(
        mediasources.OPENVERSE, mediasources.media_key("https://cdn.example/a.mp3", "https://freesound.org/s/1"), "A sound",
        authors="Ann", subjects="0:12 · CC0 1.0", summary="Rain on a roof.", bookshelves="audio",
    )
    assert book.url == "https://freesound.org/s/1" and catalog.Book.url.fget(book) == book.url
    sources.fetch(book, tmp_path / "a.txt")
    content = (tmp_path / "a.txt").read_text()
    assert content.startswith("A sound\nAnn\n0:12 · CC0 1.0") and "Rain on a roof." in content and "Plays: https://cdn.example/a.mp3" in content


def test_sources_search_lists_what_each_features_without_words(monkeypatch):
    seen = serve(monkeypatch, {"https://api.openverse.org/v1/audio/": OPENVERSE})
    found = sources.search(mediasources.OPENVERSE, "")
    assert len(found) == 2 and dict(seen[0].url.params)["category"] == "music"
    serve(monkeypatch, {"https://commons.wikimedia.org/w/api.php": COMMONS})
    social.clear_cache()
    assert {book.bookshelves for book in sources.search(mediasources.COMMONS, "kind:audio")} == {"audio"}  # in:music keeps sounds


def test_the_start_page_is_what_each_source_features_without_rabbit_holes(monkeypatch):
    seen = serve(monkeypatch, {"https://api.openverse.org/v1/audio/": OPENVERSE})
    page = starts.first_page(mediasources.OPENVERSE, ["rain", "jazz"])
    assert len(seen) == 1  # no searches for the rabbit holes
    assert [page.reasons[book.id] for book in page.books] == ["open music", "open music"]
    starts.first_page(mediasources.OPENVERSE, [])
    assert len(seen) == 1  # kept a few minutes…
    social.clear_cache()  # …until r
    starts.first_page(mediasources.OPENVERSE, [])
    assert len(seen) == 2


# -- in the app ------------------------------------------------------------------------------------


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern.app import LecternApp

    monkeypatch.setattr(starts, "first_page", lambda source, *args, **kwargs: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.data_dir().mkdir(parents=True, exist_ok=True)
    made = LecternApp(db_path=tmp_path / "catalog.db")
    made.catalog.set_meta(tabs.LAST_KEY, "media")
    return made


SOUND = make_book(
    mediasources.OPENVERSE, mediasources.media_key("https://cdn.example/rain.mp3", "https://freesound.org/s/1"), "Rain",
    authors="Ann", subjects="0:12 · CC0 1.0", bookshelves="audio",
)
SHOW = make_book(
    mediasources.PODCASTS, mediasources.media_key("https://rss.example.net/feed", "https://podcasts.apple.com/x"), "History",
    authors="Greg", subjects="History · 2 episodes", bookshelves="podcast",
)
EPISODE = make_book(
    mediasources.PODCASTS, mediasources.media_key("https://cdn.example/ep1.mp3", "https://show.example/1"), "Ep 1",
    authors="History", bookshelves="audio",
)


async def test_enter_on_a_result_plays_it(app, monkeypatch, tmp_path):
    from lectern.app import BookList, MainScreen

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start([SOUND], {SOUND.id: "open music"}))
    fake = Fake()
    async with app.run_test(size=(140, 32)) as pilot:
        app._player = fake.player(socket_dir=tmp_path)
        await pilot.pause(0.6)
        main = app.screen
        assert isinstance(main, MainScreen) and main.source == "media"
        results = main.query_one(BookList)
        assert results.books == [SOUND] and "0:12 · CC0 1.0" in str(results.get_option_at_index(0).prompt)
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert type(app.screen).__name__ == "PlayPrompt" and not fake.started  # asked, not played
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        assert isinstance(app.screen, MainScreen)  # played, not read
        assert fake.started and fake.started[0].command[-1] == "https://cdn.example/rain.mp3" and "--no-video" in fake.started[0].command
        await pilot.press("U")  # and queued
        await app.workers.wait_for_complete()
        assert [track.url for track in app.player.queue] == ["https://cdn.example/rain.mp3"] * 2
        app.stop_media()


async def test_a_podcast_opens_as_its_episodes_and_f_offers_its_feed(app, monkeypatch, tmp_path):
    from lectern.app import BookList, FeedsScreen, MainScreen, OpenScreen

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start([SHOW], {SHOW.id: "top podcast"}))
    asked = []

    def search(source, query, *args, **kwargs):
        asked.append((source, query.raw))
        return [EPISODE] if source == "podcasts" else []

    monkeypatch.setattr(sources, "search", search)
    fake = Fake()
    async with app.run_test(size=(140, 32)) as pilot:
        app._player = fake.player(socket_dir=tmp_path)
        await pilot.pause(0.6)
        main = app.screen
        await pilot.press("enter")  # the show: its episodes
        await pilot.pause(0.6)
        assert main.query_one("#query", Input).value == "in:podcast https://rss.example.net/feed"
        assert asked == [("podcasts", "https://rss.example.net/feed")]
        assert main.query_one(BookList).books == [EPISODE]
        await pilot.press("enter", "enter")  # an episode: asked, then played
        await app.workers.wait_for_complete()
        assert fake.started[0].command[-1] == "https://cdn.example/ep1.mp3"
        await pilot.press("f")
        await pilot.pause(0.3)
        assert isinstance(app.screen, OpenScreen) and app.screen.value == "https://rss.example.net/feed"
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert isinstance(app.screen, FeedsScreen)
        await pilot.press("escape")
        await pilot.pause(0.1)
        await pilot.press("backspace")  # back to the shows
        await pilot.pause(0.3)
        assert isinstance(app.screen, MainScreen) and main.query_one("#query", Input).value == ""
        app.stop_media()


async def test_settings_say_youtube_waits_for_yt_dlp(app):
    from lectern.ui.settings import TabsEditor

    async with app.run_test(size=(140, 34)) as pilot:
        await pilot.pause(0.2)
        app.action_settings()  # on the tab: its own section
        await pilot.pause(0.3)
        assert app.screen.query_one("#sections").highlighted_option.id == "media"
        editor = app.screen.query_one(TabsEditor)
        line = str(editor.get_option("media").prompt)
        assert "🎵 Music & video" in line and "YouTube, with yt-dlp on the PATH" in line
