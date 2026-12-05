import threading

import pytest

from lectern import activity, net, paths, sources
from lectern.app import ActivityBar, BookList, LecternApp, ReaderScreen
from textual.widgets import Static


def test_reports_go_to_the_activity_of_their_thread():
    activities = activity.Activities()
    with activities.run("One") as one:
        activity.report("here")
        thread = threading.Thread(target=activity.report, args=("elsewhere",))
        thread.start()
        thread.join()
        with activities.run("Two", quiet=True):
            activity.report("inner")
        assert one.detail == "here" and "One — here" in activities.line()
    activity.report("nobody listens")
    assert activities.line() == "" and activities.list() == []


def test_an_error_ends_the_activity():
    activities = activity.Activities()
    with pytest.raises(ValueError):
        with activities.run("x"):
            raise ValueError
    assert activities.list() == []


def test_quiet_work_shows_only_if_slow():
    activities = activity.Activities()
    with activities.run("Preview", quiet=True) as item:
        assert activities.line() == ""
        item.started -= 5
        assert "Preview" in activities.line() and "5 s" in activities.line()


def test_archive_ranks_titles_first_and_skips_picture_collections():
    books = [sources.make_book("archive", k, t, authors=a) for k, t, a in (("1", "Zelda guide", "X"), ("2", "Life", "Turtle, T."), ("3", "The turtle", "Y"))]
    ranked = sources._rank_archive(books, sources.queries.parse("turtle"))
    assert [b.key for b in ranked] == ["3", "2", "1"]
    assert "NOT collection:(comics" in sources.archive_query("turtle")
    assert "NOT collection" not in sources.archive_query("turtle kind:any")


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    return LecternApp(db_path=tmp_path / "catalog.db")


async def test_search_shows_what_it_waits_for_and_is_cached(app, monkeypatch):
    release, calls = threading.Event(), []

    def search(source, query, *args):
        calls.append(query.raw)
        activity.report("waiting for example.org")
        release.wait(5)
        return [sources.make_book("wikipedia", "en:T", "T")]

    monkeypatch.setattr(sources, "search", search)
    async with app.run_test(size=(100, 30)) as pilot:
        app.action_source("wikipedia")
        await pilot.pause()
        app.screen.query_one("#query").focus()
        await pilot.press(*"kind:wiki t", "enter")  # Wikipedia alone: the Wiki tab also reads Gutenberg
        await pilot.pause(0.4)
        results = app.screen.query_one(BookList)
        assert results.option_count == 1 and not results.books and results.has_focus
        assert "Searching Wikipedia (en) — waiting for example.org" in app.screen.query_one(ActivityBar)._shown
        release.set()
        await pilot.pause(0.5)
        assert results.has_focus and results.current.title == "T"
        assert app.screen.query_one(ActivityBar)._shown == ""
        app.screen.refresh_results()
        await pilot.pause(0.2)
        assert calls == ["kind:wiki t"] and len(results.books) == 1


async def test_reader_shows_progress_and_esc_cancels(app, monkeypatch):
    release = threading.Event()
    cancelled = []

    def fetch(book, dest, progress=None):
        activity.report("example.org: 1.2 MB of 3.4 MB")
        release.wait(5)
        try:
            progress(1, 2)
        except net.Cancelled:
            cancelled.append(True)
            raise

    monkeypatch.setattr(sources, "fetch", fetch)
    async with app.run_test(size=(100, 30)) as pilot:
        app.open_book(app.catalog.get(1342))
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        shown = str(app.screen.query_one("#loading-detail", Static).content)
        assert "from Gutenberg — example.org: 1.2 MB of 3.4 MB" in shown and "esc cancels" in shown
        await pilot.press("escape")
        release.set()
        await pilot.pause(0.5)
        assert cancelled and not app.activities.list() and not paths.book_path(1342).exists()
