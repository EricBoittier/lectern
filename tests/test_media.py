import json
import subprocess
from pathlib import Path

import pytest

from lectern import feeds, leader, media, paths, player, sources
from lectern.media import Track
from lectern.player import Player
from lectern.remote import make_book

# -- what plays ------------------------------------------------------------


def test_media_files_and_addresses_are_recognised(tmp_path):
    song = tmp_path / "Song One.mp3"
    song.write_bytes(b"ID3")
    film = tmp_path / "film.mkv"
    film.write_bytes(b"")
    assert media.track_for(str(song)) == Track(str(song), "Song One", False)
    assert media.track_for(f"file://{film}").video
    assert media.track_for(str(tmp_path / "missing.mp3")) is None
    assert media.track_for(str(tmp_path)) is None
    assert media.track_for("https://cdn.example/ep%2012.mp3?x=1") == Track("https://cdn.example/ep%2012.mp3?x=1", "ep 12", False)
    assert media.track_for("https://cdn.example/a.mp4").video
    assert media.track_for("https://cdn.example/stream", mime="audio/mpeg") is not None
    assert media.track_for("https://example.org/article.html") is None
    assert media.track_for("1706.03762") is None


def test_video_sites_need_yt_dlp():
    youtube = media.track_for("https://www.youtube.com/watch?v=abc", "Talk")
    assert youtube == Track("https://www.youtube.com/watch?v=abc", "Talk", True, web=True)
    assert media.track_for("https://youtu.be/abc").web
    assert media.track_for("https://v.redd.it/xyz").video
    assert not media.track_for("https://artist.bandcamp.com/album/first").video
    assert not media.track_for("https://soundcloud.com/someone/a-song").video
    assert media.track_for("https://www.youtube.com/") is None  # the front page is not a video
    assert media.track_for("https://www.youtube.com/@channel/about") is None


def test_how_texts_play():
    page = make_book("web", "https://www.youtube.com/watch?v=abc", "A talk")
    assert media.of_book(page)[0] == "own"
    post = make_book("reddit", "t3_x", "Look", summary="https://v.redd.it/xyz\n\nsome text")
    assert media.of_book(post) == ("linked", Track("https://v.redd.it/xyz", "Look", True, web=True))
    story = make_book("hn", "123", "Article", summary="https://example.org/post")
    assert media.of_book(story) == ("", None)
    album = make_book("archive", "some_concert", "Concert", bookshelves="etree")
    assert media.of_book(album) == ("archive", None)
    assert not media.playable(make_book("archive", "a_book", "Book"))


def test_feed_enclosures_play_besides_the_show_notes():
    media.enclosures.clear()
    rss = b"""<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>Cast</title>
<item><title>Episode 1</title><link>https://cast.example/1</link><enclosure url="https://cdn.example/1.mp3" type="audio/mpeg" length="1"/></item>
<item><title>Episode 2</title><enclosure url="https://cdn.example/2.mp3" type="audio/mpeg"/></item>
<item><title>Clip</title><link>https://cast.example/clip</link><media:content url="https://cdn.example/clip" medium="video"/></item>
<item><title>Text</title><link>https://cast.example/text</link></item></channel></rss>"""
    _, items = feeds.parse(rss, "https://cast.example/feed")
    books = {book.title: book for _, book in items}
    assert media.of_book(books["Episode 1"]) == ("linked", Track("https://cdn.example/1.mp3", "Episode 1", False))
    assert books["Episode 2"].key == "https://cdn.example/2.mp3"  # no page: the episode is the item
    assert media.of_book(books["Episode 2"])[0] == "own"
    assert media.of_book(books["Clip"])[1].video
    assert media.of_book(books["Text"]) == ("", None)


# -- the Internet Archive --------------------------------------------------

FILES = [
    {"name": "02 Second.mp3", "format": "VBR MP3", "track": "2", "title": "Second"},
    {"name": "01 First.mp3", "format": "VBR MP3", "track": "01/12", "title": "First"},
    {"name": "01 First.flac", "format": "Flac", "track": "1"},
    {"name": "secret.mp3", "format": "VBR MP3", "private": "true"},
    {"name": "cover.jpg", "format": "JPEG"},
]


def test_archive_albums_play_in_track_order_in_one_format():
    assert [f["name"] for f in media.archive_choice(FILES, video=False)] == ["01 First.mp3", "02 Second.mp3"]
    films = [{"name": "film.ogv", "format": "Ogg Video"}, {"name": "film.mp4", "format": "h.264"}]
    assert [f["name"] for f in media.archive_choice(films, video=True)] == ["film.mp4"]
    odd = [{"name": "take.opus", "format": "Something"}]
    assert [f["name"] for f in media.archive_choice(odd, video=False)] == ["take.opus"]  # by its name


def test_archive_tracks_from_the_metadata():
    asked = []

    def get_json(url):
        asked.append(url)
        return {"metadata": {"mediatype": "audio", "title": "Live"}, "files": FILES}

    tracks = media.archive_tracks("gd 1977", get_json=get_json)
    assert asked == ["https://archive.org/metadata/gd%201977"]
    assert tracks[0] == Track("https://archive.org/download/gd%201977/01%20First.mp3", "First", False)
    assert len(tracks) == 2


def test_archive_searches_recordings_and_films():
    assert "mediatype:(audio OR etree)" in sources.archive_query("dead kind:audio")
    assert "DjVuTXT" not in sources.archive_query("dead kind:audio")
    assert "mediatype:(movies)" in sources.archive_query("chaplin kind:video")
    assert "mediatype:texts" in sources.archive_query("chaplin")
    assert sources._playing("movies") == "movies" and sources._playing("texts") == ""


# -- the player ------------------------------------------------------------


class FakeProcess:
    def __init__(self, command, **options):
        self.command, self.options = command, options
        self.returncode = None
        self.signals = []

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode

    def send_signal(self, signal):
        self.signals.append(signal)


class Fake:
    """Programs found, processes started, IPC commands sent."""

    def __init__(self, programs=("mpv", "yt-dlp", "ffplay")):
        self.programs = set(programs)
        self.started: list[FakeProcess] = []
        self.sent: list[list] = []
        self.opened: list[str] = []
        self.answers: dict[str, object] = {}

    def which(self, name):
        return f"/bin/{name}" if name in self.programs else None

    def popen(self, command, **options):
        self.started.append(FakeProcess(command, **options))
        return self.started[-1]

    def send(self, path, command, request_id=1, timeout=0):
        self.sent.append(command)
        if command[0] == "get_property":
            return {"error": "success", "data": self.answers.get(command[1]), "request_id": request_id}
        return {"error": "success", "request_id": request_id}

    def player(self, **options):
        return Player(which=self.which, popen=self.popen, send=self.send, opener=self.opened.append, kitty=lambda: False, **options)


SONG = Track("/music/a.mp3", "A")
SONG2 = Track("/music/b.mp3", "B")
CLIP = Track("https://www.youtube.com/watch?v=x", "Clip", True, web=True)


def test_mpv_plays_the_queue_detached_and_controlled_over_its_socket():
    fake = Fake()
    play = fake.player(socket_dir=Path("/data"))
    assert play.play([SONG, SONG2]) == "Playing: A (+1 queued)"
    process = fake.started[0]
    command = process.command
    assert command[0] == "/bin/mpv" and command[-3:] == ["--", "/music/a.mp3", "/music/b.mp3"]
    assert "--input-ipc-server=/data/mpv-" in " ".join(command)
    assert {"--no-video", "--no-terminal", "--no-input-terminal", "--playlist-start=0"} <= set(command)
    assert process.options["stdin"] is subprocess.DEVNULL and process.options["stdout"] is subprocess.DEVNULL
    assert process.options["stderr"] is subprocess.DEVNULL and process.options["start_new_session"]
    assert play.toggle_pause() == "Paused" and fake.sent[-1] == ["cycle", "pause"]
    play.seek(10)
    play.volume(-5)
    assert ["seek", 10, "relative"] in fake.sent and ["add", "volume", -5] in fake.sent
    assert play.jump(1) == "Playing: B" and fake.sent[-1] == ["playlist-play-index", 1]
    assert play.jump(1) == "End of the queue"
    assert play.enqueue([SONG]).startswith("Queued: A") and fake.sent[-1] == ["loadfile", "/music/a.mp3", "append"]
    assert play.stop() == "Stopped" and ["quit"] in fake.sent and process.returncode is not None


def test_video_opens_a_window_and_web_pages_go_through_yt_dlp():
    fake = Fake()
    play = fake.player()
    play.play([CLIP])
    command = fake.started[0].command
    assert "--force-window=immediate" in command and "--no-video" not in command and command[-1] == CLIP.url


def test_video_in_kitty_is_launched_in_a_kitty_window(monkeypatch):
    monkeypatch.setenv("KITTY_LISTEN_ON", "unix:/tmp/kitty")
    fake = Fake()
    play = Player(which=fake.which, popen=fake.popen, send=fake.send, kitty=lambda: True, video_in_terminal=True)
    play.play([CLIP])
    command = fake.started[0].command
    assert command[:6] == ["kitty", "@", "--to", "unix:/tmp/kitty", "launch", "--type=overlay"]
    assert "--vo=kitty" in command and "--no-terminal" not in command


def test_poll_follows_mpv(tmp_path):
    fake = Fake()
    play = fake.player()
    play.play([SONG, SONG2])
    fake.answers.update({"playlist-pos": 1, "pause": False, "time-pos": 83.4, "duration": 296.0, "media-title": "b"})
    play.poll()
    assert play.index == 1 and play.line() == "▶ B  1:23 / 4:56  · 2 of 2  · space m"
    fake.started[0].returncode = 0  # the end of the playlist
    play.poll()
    assert play.line() == "" and play.backend == ""


def test_without_mpv_ffplay_plays_files_and_moves_on():
    fake = Fake(programs=("ffplay",))
    play = fake.player()
    message = play.play([SONG, SONG2])
    assert "ffplay" in message and "brew install mpv" in message
    first = fake.started[0]
    assert first.command == ["/bin/ffplay", "-hide_banner", "-loglevel", "quiet", "-autoexit", "-nodisp", "/music/a.mp3"]
    assert first.options["stdin"] is subprocess.DEVNULL
    assert play.toggle_pause() == "Paused" and first.signals
    assert "needs mpv" in play.seek(10)
    play.toggle_pause()
    first.returncode = 0  # the song ended
    play.poll()
    assert play.index == 1 and fake.started[1].command[-1] == "/music/b.mp3"


def test_video_sites_without_mpv_and_yt_dlp_open_on_the_desktop():
    fake = Fake(programs=("ffplay", "mpv"))  # mpv, but no yt-dlp
    play = fake.player()
    message = play.play([CLIP])
    assert fake.opened == [CLIP.url] and not fake.started
    assert "yt-dlp" in message
    nothing = Fake(programs=()).player()
    assert "brew install mpv" in nothing.play([SONG])


def test_enqueue_starts_when_nothing_plays_and_shutdown_leaves_nothing():
    fake = Fake()
    play = fake.player()
    play.enqueue([SONG])
    assert len(fake.started) == 1 and play.index == 0
    play.shutdown()
    assert fake.started[0].returncode is not None and play.backend == ""


def test_queue_editing():
    fake = Fake()
    play = fake.player()
    play.play([SONG, SONG2, CLIP], start=1)
    assert "--playlist-start=1" in fake.started[0].command
    play.remove(0)
    assert play.queue == [SONG2, CLIP] and play.index == 0 and fake.sent[-1] == ["playlist-remove", 0]
    play.remove(0)  # what plays stays
    assert play.queue == [SONG2, CLIP]
    play.clear()
    assert play.queue == [] and play.index == -1


def test_ipc_messages():
    assert json.loads(player.ipc_message(["seek", 10, "relative"], 7)) == {"command": ["seek", 10, "relative"], "request_id": 7}
    assert player.ipc_message(["cycle", "pause"]).endswith(b"\n")
    lines = b'{"event":"pause"}\n{"data":null,"error":"success","request_id":3}\n'
    assert player.ipc_answer(lines, 3) == {"data": None, "error": "success", "request_id": 3}
    assert player.ipc_answer(lines, 4) is None
    assert player.ipc_answer(b"not json\n", 1) is None


def test_ipc_send_over_a_socket(monkeypatch):
    class FakeSocket:
        def __init__(self, *args):
            self.sent = b""
            self.replies = [b'{"event":"idle"}\n', b'{"data":42,"error":"success","request_id":1}\n']

        def settimeout(self, value):
            pass

        def connect(self, path):
            if path == "/missing":
                raise FileNotFoundError(path)

        def sendall(self, data):
            self.sent += data

        def recv(self, size):
            return self.replies.pop(0) if self.replies else b""

        def close(self):
            pass

    monkeypatch.setattr(player.socket, "socket", FakeSocket)
    assert player.ipc_send("/sock", ["get_property", "volume"]) == {"data": 42, "error": "success", "request_id": 1}
    assert player.ipc_send("/missing", ["quit"]) is None


def test_socket_path_is_short():
    assert player.socket_path(Path("/data")).startswith("/data/mpv-")
    assert "lectern-mpv-" in player.socket_path(Path("/data") / ("x" * 120))
    assert player.clock(83.4) == "1:23" and player.clock(3725) == "1:02:05" and player.clock(None) == ""


def test_media_menu_is_under_space_m():
    assert leader.menu_for(False, True)["m"][1]["m"][1] == "media_toggle"
    assert "m" not in leader.menu_for(True)  # ten entries already
    assert leader.menu_for(True)["x"][1]["v"][1]["q"][1] == "media_queue"
    assert leader.aliases_for(True)["m"][1] == "notes"  # as before


# -- in the app --------------------------------------------------------------


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import starts
    from lectern.app import LecternApp

    monkeypatch.setattr(starts, "first_page", lambda source, *args, **kwargs: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    return LecternApp(db_path=tmp_path / "catalog.db")


async def test_opening_media_asks_then_plays_and_shows_what_plays(app, tmp_path):
    from lectern.app import ActivityBar, MainScreen

    fake = Fake()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app._player = fake.player(socket_dir=tmp_path)
        app.open_book(make_book("web", "https://www.youtube.com/watch?v=abc", "A talk"))
        await pilot.pause(0.2)
        assert type(app.screen).__name__ == "PlayPrompt" and not fake.started  # nothing plays unasked
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert isinstance(app.screen, MainScreen) and not fake.started
        app.open_book(make_book("web", "https://www.youtube.com/watch?v=abc", "A talk"))
        await pilot.pause(0.2)
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause(0.2)
        assert isinstance(app.screen, MainScreen)  # played, not read
        assert fake.started and fake.started[0].command[-1] == "https://www.youtube.com/watch?v=abc"
        assert "A talk" in app.now_playing()
        await pilot.pause(0.3)
        assert "A talk" in str(app.screen.query_one(ActivityBar).render())
        await pilot.press("space", "m", "m")
        await app.workers.wait_for_complete()
        assert ["cycle", "pause"] in fake.sent
        await pilot.press("space", "m", "q")
        await pilot.pause()
        assert type(app.screen).__name__ == "QueueScreen"
        await pilot.press("escape")
        app.stop_media()
        assert fake.started[0].returncode is not None


async def test_a_post_that_links_to_a_video_opens_as_text_and_plays_nothing(app, tmp_path):
    from lectern.app import ReaderScreen

    fake = Fake()
    post = make_book("hn", "42", "A talk worth watching", summary="https://www.youtube.com/watch?v=xyz\n\nWhat people said")
    paths.book_path(post.id).write_text("A talk worth watching\n\nWhat people said", encoding="utf-8")
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        app._player = fake.player(socket_dir=tmp_path)
        app.open_book(post)
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen) and not fake.started
