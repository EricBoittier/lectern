"""Looking a word up and reading aloud from the reader."""

import threading

import pytest

from lectern import lookup, paths
from lectern.app import LecternApp, ReaderScreen
from lectern.bookview import BookView
from lectern.lookupview import LookupScreen

TEXT = "Alpha beta gamma. Delta epsilon zeta!\n\nSecond paragraph here.\n\n" + "\n\n".join(f"Filler paragraph {i}." for i in range(60))


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def reader(app, pilot):
    app.open_book(app.catalog.get(84))
    await pilot.pause(0.4)
    assert isinstance(app.screen, ReaderScreen)
    return app.screen.query_one(BookView)


def text_of(screen):
    return str(screen.query_one("#lookup-body").render())


async def test_look_up_the_word_at_the_cursor(app, monkeypatch):
    asked = []

    def define(http, word, language="en", tick=None):
        asked.append((word, language))
        if word == "gamma":
            raise lookup.httpx.ConnectError("offline")
        return lookup.Definition(word, (lookup.Entry(word, "Noun", "English", (lookup.Sense("the first letter"),)),), "https://x")

    monkeypatch.setattr(lookup, "define", define)
    async with app.run_test(size=(110, 30)) as pilot:
        await reader(app, pilot)
        await pilot.press("v", "l", "K")  # in selection mode: the word at the cursor
        await pilot.pause(0.3)
        assert isinstance(app.screen, LookupScreen) and asked == [("beta", "en")]
        assert "the first letter" in text_of(app.screen)
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert isinstance(app.screen, ReaderScreen) and app.screen.view.selecting
        await pilot.press("l", "K")
        await pilot.pause(0.3)
        assert "could not be reached" in text_of(app.screen)  # kindly
        await pilot.press("escape", "escape")
        await pilot.press("K")  # no selection: the first word on the page
        await pilot.pause(0.3)
        assert asked[-1] == ("Alpha", "en")


class FakeSpeaker:
    made = []

    def __init__(self, on_word, on_done, **kwargs):
        self.on_word, self.on_done = on_word, on_done
        self.speaking = self.paused = False
        self.error = ""
        self.words = []
        FakeSpeaker.made.append(self)

    def available(self):
        return True

    def speak(self, words, start_index=0, rate=None):
        self.words, self.rate, self.speaking = words, rate, True

    def stop(self):
        self.speaking = self.paused = False

    def pause(self):
        self.speaking, self.paused = False, True

    def resume(self):
        self.speaking, self.paused = True, False


async def test_read_aloud_follows_the_words(app, monkeypatch):
    monkeypatch.setattr(lookup, "Speaker", FakeSpeaker)
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        await pilot.press("A")
        await pilot.pause(0.1)
        speaker = FakeSpeaker.made[-1]
        assert speaker.words[:3] == ["Alpha", "beta", "gamma."] and speaker.rate == app.reading.pace
        threading.Thread(target=speaker.on_word, args=(4,), daemon=True).start()  # as the speaker's worker does
        await pilot.pause(0.3)
        assert view.pacing == (0, 24)  # "epsilon"
        assert "reading aloud" in app.screen.sub_title
        await pilot.press("A")  # A pauses and reads on; p is the preview elsewhere
        assert speaker.paused and "A reads on" in app.screen.sub_title
        await pilot.press("A")
        assert speaker.speaking
        await pilot.press("escape")  # stops the mark and the voice
        await pilot.pause(0.1)
        assert not speaker.speaking and view.pacing is None and isinstance(app.screen, ReaderScreen)
        await pilot.press("v", "j", "A")  # from the selection
        await pilot.pause(0.1)
        assert FakeSpeaker.made[-1].words[0] == "Second"
        speaker = FakeSpeaker.made[-1]
        await pilot.press("A")
        await pilot.pause(0.1)
        assert speaker.paused
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not speaker.speaking and not speaker.paused and view.pacing is None


async def test_read_aloud_without_a_voice(app, monkeypatch):
    class Mute(FakeSpeaker):
        def available(self):
            return False

    monkeypatch.setattr(lookup, "Speaker", Mute)
    async with app.run_test(size=(110, 30)) as pilot:
        await reader(app, pilot)
        await pilot.press("A")
        await pilot.pause(0.1)
        assert any("espeak-ng" in str(n.message) for n in app._notifications)


async def test_scrolling_away_stops_following_the_voice(app, monkeypatch):
    monkeypatch.setattr(lookup, "Speaker", FakeSpeaker)
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        await pilot.press("A")
        await pilot.pause(0.1)
        speaker = FakeSpeaker.made[-1]
        await pilot.press("G")  # the reader goes elsewhere
        await pilot.pause(0.1)
        top = int(view.scroll_offset.y)
        threading.Thread(target=speaker.on_word, args=(5,), daemon=True).start()
        await pilot.pause(0.3)
        assert int(view.scroll_offset.y) == top and view.pacing == (0, 32)  # the page stays
        assert "A follows the voice again" in app.screen.sub_title
        await pilot.press("A")  # back to the voice, still reading
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == 0 and "follows" not in app.screen.sub_title and speaker.speaking
        await pilot.press("A")
        assert speaker.paused


async def test_lookup_popup_sits_by_the_word_and_has_leader_keys(app, monkeypatch):
    from lectern import leader

    monkeypatch.setattr(lookup, "define", lambda http, word, language="en", tick=None: None)
    text = leader.READER["x"][1]
    assert text["l"][1] == "lookup" and text["u"][1] == "toggle_ruler"
    assert {"read_aloud", "stop_reading", "follow_voice"} <= {action for _, action in text["a"][1].values()}
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        await pilot.press("v", "j", "K")
        await pilot.pause(0.3)
        x, y = view.cell_of(view.cursor)
        box = app.screen.query_one("VerticalScroll")
        assert box.region.y == y + 1 and abs(box.region.x - x) <= 3
        assert "No entry" in text_of(app.screen)
        await pilot.press("escape", "escape")
        await pilot.press("space", "l")  # the leader's way
        await pilot.pause(0.3)
        assert isinstance(app.screen, LookupScreen)
