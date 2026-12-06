import time

import pytest

from lectern import feeds, feedscreen, homefeed, interests, paths, sources, starts
from lectern.homefeed import Item, Job
from lectern.interests import Interest
from lectern.remote import make_book

NOTE = """---
tags: [feed]
---
# Interests

Some words about this note, which are not an interest.

<!-- ## Commented out
- nor this -->

- Rust: borrow checker, async  in:lobsters r/rust
  - tokio
- Climate policy -coal
- r/MachineLearning

## Protein folding
alphafold, structure prediction
in:arxiv in:hn r/bioinformatics @someone.bsky.social
- cryo-em

## Everything newsy in:news
"""

DAY = 86400.0
NOW = 1_800_000_000.0


def story(key: str, title: str, source: str = "hn", issued: str = "", summary: str = "", authors: str = ""):
    return make_book(source, key, title, issued=issued, summary=summary, authors=authors)


def item(key: str, interest: str = "a", source: str = "hn", relevance: float = 1.0, age: float = 0.0, authors: str = "") -> Item:
    return Item(story(key, key.upper(), source, authors=authors), interest, source, relevance, NOW - age)


# -- the interests note ------------------------------------------------------------


def test_interests_note_is_read_leniently():
    found = {interest.name: interest for interest in interests.parse(NOTE)}
    assert list(found) == ["Rust", "Climate policy", "r/MachineLearning", "Protein folding", "Everything newsy"]
    rust = found["Rust"]
    assert rust.keywords == ("borrow checker", "async", "tokio")
    assert rust.sources == ("lobsters",) and rust.subreddits == ("rust",)
    assert found["Climate policy"].excluded == ("coal",) and found["Climate policy"].searched == interests.DEFAULT_SOURCES
    assert found["r/MachineLearning"].subreddits == ("MachineLearning",)
    folding = found["Protein folding"]
    assert folding.keywords == ("alphafold", "structure prediction", "cryo-em")
    assert folding.sources == ("arxiv", "hn") and folding.people == ("someone.bsky.social",)
    assert "frontpages" in found["Everything newsy"].sources and "mail" not in found["Everything newsy"].sources


def test_template_is_made_once_and_declares_nothing(tmp_path):
    path = interests.ensure(tmp_path)
    assert path.name == "Interests.md" and interests.read(tmp_path) == []
    path.write_text("- Birds\n", encoding="utf-8")
    interests.ensure(tmp_path)
    assert [i.name for i in interests.read(tmp_path)] == ["Birds"]


def test_rabbit_holes_join_the_declared_interests(tmp_path):
    (tmp_path / "Interests.md").write_text("- Birds\n", encoding="utf-8")
    found = interests.gather(tmp_path, ["birds", "Moths"])
    assert [(i.name, i.origin) for i in found] == [("Birds", interests.DECLARED), ("Moths", interests.HOLE)]
    assert interests.gather(tmp_path / "missing", ["Moths"])[0].name == "Moths"


# -- relevance and ranking ---------------------------------------------------------------


def test_relevance_prefers_the_title_and_honours_exclusions_and_people():
    rust = Interest("Rust", keywords=("borrow checker",), excluded=("game",), people=("graydon",))
    assert homefeed.relevance(story("1", "Rust 2.0 is out"), rust) == pytest.approx(1.0)
    assert 0 < homefeed.relevance(story("2", "News", summary="about the borrow checker"), rust) < 1.0
    assert homefeed.relevance(story("3", "Rust the game"), rust) == 0.0
    assert homefeed.relevance(story("4", "Trusting nobody"), rust) == 0.0  # a word, not a part of one
    assert homefeed.relevance(story("5", "Hello", authors="Graydon"), rust) == 1.0
    assert homefeed.relevance(story("6", "Structure of a predicted fold"), Interest("Structure prediction")) == 0.0
    assert homefeed.relevance(story("7", "A prediction of the structure"), Interest("Structure prediction")) > 0.0


def test_fresher_items_rank_higher():
    old, new = item("old", age=3 * DAY), item("new", interest="b", source="lobsters", age=0)
    assert [i.book.key for i in homefeed.rank([old, new], NOW)] == ["new", "old"]
    assert homefeed.freshness(homefeed.HALF_LIFE) == pytest.approx(0.5)
    assert homefeed.age_label(30) == "now" and homefeed.age_label(3 * 3600) == "3h" and homefeed.age_label(2 * DAY) == "2d"


def test_items_with_a_date_age_from_it():
    dated = Item(story("x", "X", issued="2020-01-02"), "a", "hn", 1.0, NOW)
    assert dated.age(NOW) > 365 * DAY


def test_no_interest_or_source_crowds_the_others_out():
    items = [item(f"a{n}", "a", "hn", relevance=2.0) for n in range(6)]
    items += [item(f"b{n}", "b", "lobsters") for n in range(6)]
    items += [item(f"c{n}", "c", "reddit") for n in range(6)]
    items += [item(f"d{n}", "d", "arxiv") for n in range(6)]
    items += [item(f"e{n}", "e", "epmc") for n in range(6)]
    ranked = homefeed.rank(items, NOW)
    assert ranked[0].interest == "a" and len(ranked) == len(items)
    for start in range(len(ranked) - homefeed.WINDOW):
        window = ranked[start:start + homefeed.WINDOW]
        assert max(sum(1 for i in window if i.interest == name) for name in "abcde") <= homefeed.CAP


def test_too_few_interests_still_keep_every_item():
    items = [item(f"a{n}", "a") for n in range(5)]
    assert len(homefeed.diversify(items)) == 5


def test_too_few_interests_still_take_turns():
    # four interests cannot fill a window of ten at two each: the mix stays as even as it can
    items = [item(f"a{n}", "a", "hn", relevance=3.0) for n in range(8)]
    items += [item(f"{name}{n}", name, source) for name, source in (("b", "lobsters"), ("c", "reddit"), ("d", "arxiv")) for n in range(8)]
    ranked = homefeed.diversify(homefeed.rank(items, NOW))
    for start in range(len(ranked) - 4):
        window = ranked[start:start + 4]
        assert max(sum(1 for i in window if i.interest == name) for name in "abcd") <= 2, [i.interest for i in window]


def test_weights_are_neutral_until_learned():
    assert homefeed.learned_weights().of(item("x")) == 1.0


# -- gathering ---------------------------------------------------------------------------


def test_plan_reads_front_pages_once_and_searches_each_interest():
    found = [
        Interest("Rust", sources=("lobsters", "frontpages"), subreddits=("rust",)),
        *(Interest(f"Topic {n}") for n in range(5)),
    ]
    jobs = homefeed.plan(found, [])
    assert jobs[:2] == [Job("hn"), Job("frontpages")]  # no feeds without subscriptions
    assert Job("reddit", "r/rust", found[0], homefeed.READ_RELEVANCE) in jobs
    assert ("lobsters", "Rust sort:new") in [(job.source, job.query) for job in jobs]
    assert not any(job.source == "frontpages" and job.query for job in jobs)  # matched, not searched
    assert sum(1 for job in jobs if job.source == "arxiv") == homefeed.SLOW_PER_SOURCE
    assert ("hn", "Topic 0 date:14d") in [(job.source, job.query) for job in jobs]
    assert homefeed.plan([], [feeds.Feed("https://example.org/rss", "Example")])[-1] == Job(sources.FEEDS)


def test_collect_labels_items_with_the_interest_they_match(monkeypatch):
    def popular(source, language, tick, subscriptions, warn):
        if source == "frontpages":
            raise RuntimeError("down")
        return [(story("h1", "Rust in the kernel"), "front page"), (story("h2", "Elections today"), "front page")]

    def search(source, query, language, tick, subscriptions, warn):
        assert query == "Birds date:14d"
        return [story("s1", "A heron", "hn"), story("s2", "Rust coal birds")]

    monkeypatch.setattr(starts, "_popular", popular)
    monkeypatch.setattr(sources, "search", search)
    found = [Interest("Rust", sources=("lobsters",)), Interest("Birds", sources=("hn",), excluded=("coal",))]
    monkeypatch.setattr(homefeed, "plan", lambda found, subscriptions: [Job("hn"), Job("frontpages"), Job("hn", "Birds date:14d", found[1], 0.6)])
    items, failures = homefeed.collect(found, [], now=NOW)
    labels = {i.book.key: (i.interest, i.relevance) for i in items}
    assert labels["h1"] == ("Rust", 1.0)
    assert labels["h2"] == (homefeed.NEWS, homefeed.GENERAL_RELEVANCE)
    assert labels["s1"] == ("Birds", 0.6)  # found by the search, though its title does not say so
    assert labels["s2"][0] == "Rust"  # it matches Rust; for Birds it says a word kept out
    assert failures == ["Front pages: down"]


def test_kept_items_merge_with_fresh_ones_and_age_out(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    kept = [item("old"), item("again", relevance=0.2), Item(story("stale", "S"), "a", "hn", 1.0, NOW - 10 * DAY)]
    fresh = [Item(story("again", "AGAIN"), "b", "hn", 0.9, NOW)]
    combined = homefeed.combine(fresh, kept, NOW)
    assert {i.book.key for i in combined} == {"old", "again"}
    again = next(i for i in combined if i.book.key == "again")
    assert again.interest == "b" and again.found == kept[1].found  # counts as now, found as before
    homefeed.save(combined, NOW)
    loaded, saved = homefeed.load()
    assert saved == NOW and {i.book.key for i in loaded} == {"old", "again"}


def test_seen_is_remembered(tmp_path):
    seen = homefeed.Seen(tmp_path / "seen.json")
    assert seen.mark([1, 2], NOW) and not seen.mark([2], NOW)
    seen.save(NOW)
    again = homefeed.Seen(tmp_path / "seen.json")
    assert 1 in again and 3 not in again


# -- the screen --------------------------------------------------------------------------


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern.app import LecternApp

    monkeypatch.setattr(starts, "first_page", lambda *args, **kwargs: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setattr(feedscreen, "ENABLED", True)
    app = LecternApp(db_path=tmp_path / "catalog.db")
    app.catalog.set_meta(feedscreen.HOME_KEY, "on")
    return app


def kept_feed():
    now = time.time()
    items = [Item(story(f"k{n}", f"Kept story {n}"), f"topic {n % 3}", "hn", 1.0, now - n * 60) for n in range(6)]
    homefeed.save(items, now)
    return items


async def test_app_opens_on_the_kept_feed_and_goes_to_search_and_back(app, monkeypatch):
    from lectern.app import MainScreen

    kept_feed()
    calls = []
    monkeypatch.setattr(homefeed, "collect", lambda *args, **kwargs: calls.append(args) or ([], []))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, feedscreen.FeedScreen)
        listing = screen.query_one(feedscreen.FeedList)
        assert len(listing.items) == 6 and not calls  # kept and fresh: no fetching
        assert "6 unread" in screen.sub_title
        await pilot.press("slash")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen) and app.screen.query_one("#query").has_focus
        await pilot.press("escape", "F")
        await pilot.pause()
        assert app.screen is screen
        await pilot.press("2")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        app.action_home()
        await pilot.pause()
        assert app.screen is screen


async def test_only_opening_marks_an_item_read(app, monkeypatch):
    kept_feed()
    monkeypatch.setattr(homefeed, "collect", lambda *args, **kwargs: ([], []))
    opened = []
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        monkeypatch.setattr(app, "open_book", opened.append)
        screen = app.screen
        listing = screen.query_one(feedscreen.FeedList)
        first, second = listing.items[0].book, listing.items[1].book
        await pilot.press("j", "j")
        await pilot.pause()
        assert first.id not in screen.seen and second.id not in screen.seen  # scrolled past: not read
        await pilot.press("enter")
        await pilot.pause()
        assert opened and opened[0].id in screen.seen
        assert "5 unread" in screen.sub_title
        await pilot.press("k", "enter")
        await pilot.pause()
        assert second.id in screen.seen and first.id not in screen.seen and "4 unread" in screen.sub_title
        screen._save_seen()
        assert homefeed.Seen().when.keys() == {opened[0].id, second.id}
        await pilot.press("r")  # a fresh look: what was read leaves the list
        await pilot.pause(0.3)
        assert len(listing.items) == 4
        await pilot.press("u")
        await pilot.pause()
        assert len(listing.items) == 6


async def test_an_empty_feed_is_gathered_in_the_background(app, monkeypatch):
    def collect(found, subscriptions, tick, partial):
        partial([Item(story("p", "Partial"), homefeed.NEWS, "hn", 0.35, time.time())])
        return [Item(story("f", "Fresh"), homefeed.NEWS, "hn", 0.35, time.time())], ["Front pages: down"]

    monkeypatch.setattr(homefeed, "collect", collect)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause(0.5)
        screen = app.screen
        assert [i.book.key for i in screen.query_one(feedscreen.FeedList).items] == ["f"]
        assert "1 failed" in screen.sub_title
        assert [i.book.key for i in homefeed.load()[0]] == ["f"]


async def test_interests_key_makes_the_note_and_opens_it(app, monkeypatch):
    kept_feed()
    monkeypatch.setattr(homefeed, "collect", lambda *args, **kwargs: ([], []))
    opened = []
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        monkeypatch.setattr(app, "open_notebook", opened.append)
        await pilot.press("e")
        await pilot.pause()
        assert opened and opened[0].name == "Interests.md" and opened[0].exists()
        assert opened[0].parent == paths.data_dir() / "notebook"


async def test_booky_opens_on_the_lists_until_the_feed_is_made_home(app, monkeypatch):
    from lectern.app import MainScreen

    app.catalog.set_meta(feedscreen.HOME_KEY, "")
    kept_feed()
    monkeypatch.setattr(homefeed, "collect", lambda *args, **kwargs: ([], []))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        await pilot.press("F")
        await pilot.pause()
        assert isinstance(app.screen, feedscreen.FeedScreen)
        app.action_home()
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)  # home stays the lists
        await pilot.press("F", "H")
        await pilot.pause()
        assert app.catalog.get_meta(feedscreen.HOME_KEY, "") == "on"
        await pilot.press("slash")
        await pilot.pause()
        app.action_home()
        await pilot.pause()
        assert isinstance(app.screen, feedscreen.FeedScreen)


def test_social_chatter_is_left_out():
    from lectern.remote import make_book

    def post(key, likes, text):
        return make_book("bsky", key, text, subjects=f"{likes} likes, 0 reposts, 40 replies", summary=text)

    rant = post("1", 30, "a rant about climate policy")
    linked = post("2", 30, "climate policy explained https://example.org/report")
    popular = post("3", 500, "a thread on climate policy")
    assert not homefeed.worth_listing(rant)  # replies do not count, and it links nowhere
    assert homefeed.worth_listing(linked) and homefeed.worth_listing(popular)
    assert homefeed.worth_listing(story("4", "No likes, but not social"))
    job = homefeed.Job("bsky", "climate policy", Interest("Climate policy"))
    kept = homefeed.items_of(job, [rant, linked, popular], [Interest("Climate policy")], NOW)
    assert [i.book.key for i in kept] == ["2", "3"]


async def test_esc_leaves_the_feed_and_q_quits_only_when_pressed_twice(app, monkeypatch):
    from lectern.app import MainScreen

    kept_feed()
    monkeypatch.setattr(homefeed, "collect", lambda *args, **kwargs: ([], []))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, feedscreen.FeedScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen) and app.is_running
        await pilot.press("F", "q")
        await pilot.pause()
        assert isinstance(app.screen, feedscreen.FeedScreen) and app.is_running  # one q only asks
        await pilot.press("q")
        await pilot.pause()
        assert not app.is_running
