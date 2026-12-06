"""The Feed, the screen the app opens on: what is new around the reader's interests.

It sits above the lists (the Search screen): / or a tab's number goes down to
them, F there comes back. The feed kept from last time shows at once and is
refreshed in the background (homefeed.py does the fetching and the ranking).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import Footer, Header, OptionList
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from lectern import homefeed, interests, net, notebook, social, starts
from lectern.catalog import Book
from lectern.homefeed import Item
from lectern.ui import symbols

ENABLED = True  # the tests switch it off, so that they start on the lists
HOME_KEY = "feed_home"  # "on": booky opens on the Feed and home goes to it; else the lists, as before
SCREEN = "feed"  # the name it is installed under
SAVE_DELAY = 1.0  # seconds before what was seen is written down


class FeedList(OptionList):
    """The items of the feed, two lines each: the title, then where, when and why."""

    DEFAULT_CSS = """
    FeedList { width: 1fr; height: 1fr; margin: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.items: list[Item] = []

    def row(self, item: Item, seen: bool, now: float) -> Text:
        book = item.book
        line = Text(f"{symbols.badge(book.source)} ", style="dim" if seen else "cyan")
        line.append(book.short_title, style="dim" if seen else "bold")
        why = item.interest
        if item.interest == homefeed.NEWS:
            why = "news"
        elif item.hole:
            why = f"🐇 {why}" if symbols.emoji() else f"rabbit hole: {why}"
        line.append(f"\n   {item.source_name} · {homefeed.age_label(item.age(now))} · ", style="dim")
        line.append(why, style="dim" if seen else "green")
        return line

    def show(self, items: list[Item], seen: homefeed.Seen, keep: bool = False) -> None:
        """List ``items``; ``keep`` the highlighted one where it is."""
        before = self.current if keep else None
        now = time.time()
        self.items = items
        self.clear_options()
        self.add_options([Option(self.row(item, item.book.id in seen, now), id=str(item.book.id)) for item in items])
        if items:
            ids = [item.book.id for item in items]
            self.highlighted = ids.index(before.book.id) if before is not None and before.book.id in ids else 0

    def dim(self, index: int, seen: homefeed.Seen) -> None:
        if 0 <= index < len(self.items):
            self.replace_option_prompt_at_index(index, self.row(self.items[index], self.items[index].book.id in seen, time.time()))

    def message(self, text: str) -> None:
        self.items = []
        self.clear_options()
        self.add_option(Option(Text(text, style="italic dim"), disabled=True))

    @property
    def current(self) -> Item | None:
        if self.highlighted is None or not self.items:
            return None
        return self.items[self.highlighted]


class FeedScreen(Screen):
    """One ranked stream: the rabbit holes, the interests note, and the news."""

    BINDINGS: ClassVar = [
        Binding("enter", "open", "Read"),
        Binding("slash", "app.search_pillar", "Search"),
        Binding("r", "refresh", "Refresh"),
        Binding("u", "toggle_unseen", "Unread/all"),
        Binding("e", "app.interests", "Interests"),
        Binding("H", "app.toggle_feed_home", "Open here", show=False),
        Binding("a", "shelve", "Add to shelf", show=False),
        Binding("i", "info", "Info", show=False),
        Binding("p", "toggle_preview", "Preview", show=False),
        Binding("j", "cursor(1)", "Down", show=False),
        Binding("k", "cursor(-1)", "Up", show=False),
        Binding("comma", "app.settings", "Settings", show=False),
        *(Binding(str(n), f"app.search_pillar({n})", f"Search, tab {n}", show=False) for n in range(1, 10)),
        Binding("escape,F", "app.lists", "Lists"),
        Binding("q", "app.quit_twice", "Quit (qq)"),
    ]

    DEFAULT_CSS = """
    FeedScreen .with-preview { height: 1fr; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.title = "Feed"
        self.items: list[Item] = []  # ranked, all of them
        self.saved = 0.0  # when the kept feed was made
        self.seen = homefeed.Seen()
        self.all = False  # show seen items too
        self.since = time.time()  # items seen after this stay listed until the next refresh
        self.refreshing = False
        self.failures: list[str] = []
        self._save_timer: Timer | None = None

    def compose(self) -> ComposeResult:
        # the app module imports this one
        from lectern.app import ActivityBar, PreviewPane

        yield Header(show_clock=True)
        with Horizontal(classes="with-preview"):
            yield FeedList(id="feed-list")
            yield PreviewPane()
        yield ActivityBar()
        yield Footer()

    @property
    def listing(self) -> FeedList:
        return self.query_one(FeedList)

    def on_mount(self) -> None:
        kept, self.saved = homefeed.load()
        self.items = homefeed.rank(kept)
        self.show()
        self.listing.focus()
        if not kept or time.time() - self.saved > homefeed.STALE:
            self.refresh_feed()

    def on_screen_resume(self) -> None:
        self.show(keep=True)
        if not self.refreshing and time.time() - self.saved > homefeed.STALE:
            self.refresh_feed()

    def on_screen_suspend(self) -> None:
        self._save_seen()

    def on_unmount(self) -> None:
        self._save_seen()

    def on_resize(self) -> None:
        from lectern.app import PreviewPane

        for pane in self.query(PreviewPane):
            pane.adapt()

    # -- the list --------------------------------------------------------------

    def shown(self) -> list[Item]:
        """The items listed: the unread ones, and those read since the last refresh; or all."""
        if self.all:
            return self.items
        return [item for item in self.items if self.seen.when.get(item.book.id, self.since) >= self.since]

    def show(self, keep: bool = False) -> None:
        listing = self.listing
        items = self.shown()
        if items:
            with self.prevent(OptionList.OptionHighlighted):  # listing again is not scrolling past
                listing.show(items, self.seen, keep)
        elif self.refreshing:
            listing.message(f"{symbols.busy()} gathering the feed…")
        elif self.items:
            listing.message("All read. u lists what was read too; r looks for more.")
        else:
            listing.message("Nothing yet. r looks again; e says what you are interested in.")
        self._status()
        self._preview()

    def _status(self) -> None:
        unread = sum(1 for item in self.items if item.book.id not in self.seen)
        parts = [f"{unread} unread" if not self.all else f"all {len(self.items)}"]
        if self.saved:
            parts.append(f"updated {homefeed.age_label(time.time() - self.saved)} ago".replace("now ago", "just now"))
        if self.refreshing:
            parts.append(f"{symbols.busy()} refreshing")
        elif self.failures:
            parts.append(f"! {len(self.failures)} failed: {self.failures[0]}")
        self.sub_title = " · ".join(parts)

    def current_book(self) -> Book | None:
        item = self.listing.current
        return item.book if item else None

    def _preview(self) -> None:
        from lectern.app import PreviewPane

        for pane in self.query(PreviewPane):
            pane.show(self.current_book())

    @on(OptionList.OptionHighlighted, "#feed-list")
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._preview()  # moving past an item does not make it read: only opening it does

    @on(OptionList.OptionSelected, "#feed-list")
    def _selected(self) -> None:
        self.action_open()

    def _schedule_save(self) -> None:
        if self._save_timer is None:
            self._save_timer = self.set_timer(SAVE_DELAY, self._save_seen)

    def _save_seen(self) -> None:
        self._save_timer = None
        try:
            self.seen.save()
        except OSError:
            pass  # only remembered for this session then

    # -- actions ---------------------------------------------------------------

    def action_open(self) -> None:
        listing = self.listing
        item = listing.current
        if item is None:
            return
        if self.seen.mark([item.book.id]):
            listing.dim(listing.highlighted or 0, self.seen)
            self._status()
            self._schedule_save()
        self.app.open_book(item.book)  # type: ignore[attr-defined]

    def action_shelve(self) -> None:
        book = self.current_book()
        if book:
            self.app.add_to_shelf(book)  # type: ignore[attr-defined]

    def action_info(self) -> None:
        book = self.current_book()
        if book:
            self.app.show_info(book)  # type: ignore[attr-defined]

    def action_toggle_preview(self) -> None:
        from lectern.app import PreviewPane

        for pane in self.query(PreviewPane):
            self.app.catalog.set_meta("preview", "off" if pane.has_class("visible") else "on")  # type: ignore[attr-defined]
            pane.adapt()
            pane.show(self.current_book())

    def action_cursor(self, step: int) -> None:
        listing = self.listing
        if listing.items:
            listing.highlighted = max(0, min(len(listing.items) - 1, (listing.highlighted or 0) + step))

    def action_toggle_unseen(self) -> None:
        self.all = not self.all
        self.show(keep=True)
        self.app.notify("Showing everything, read too" if self.all else "Showing what is unread", timeout=3)

    def action_refresh(self) -> None:
        """Fetch everything again, past every cache; what was seen leaves the list."""
        social.clear_cache()
        self.since = time.time()
        self.refresh_feed(force=True)

    # -- refreshing ------------------------------------------------------------

    def refresh_feed(self, force: bool = False) -> None:
        """Look again in the background; the list changes once the answers are in."""
        app = self.app
        try:
            folder = notebook.directory(app.notes)  # type: ignore[attr-defined]
            holes = notebook.topics(folder, starts.MAX_TOPICS)
        except OSError:
            folder, holes = None, []
        found = interests.gather(folder, holes) if folder is not None else []
        subscriptions = app.feeds.list()  # type: ignore[attr-defined]
        self.refreshing = True
        self.show(keep=True)
        self.gather(found, subscriptions, force)

    @work(thread=True, exclusive=True, group="feed")
    def gather(self, found: list[interests.Interest], subscriptions: list, force: bool) -> None:
        worker = get_current_worker()

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        def partial(items: list[Item]) -> None:
            if not self.items:  # nothing kept to show meanwhile: show what came
                self.app.call_from_thread(self._partial, items)

        try:
            with self.app.activities.run("Refreshing the feed"):  # type: ignore[attr-defined]
                fresh, failures = homefeed.collect(found, subscriptions, tick, partial)
        except net.Cancelled:
            return
        kept, _ = homefeed.load()
        if not fresh and not force:
            self.app.call_from_thread(self._done, None, failures)
            return
        items = homefeed.combine(fresh, kept)
        try:
            homefeed.save(items)
        except OSError as exc:
            failures.append(f"could not keep the feed: {exc}")
        self.app.call_from_thread(self._done, items, failures)

    def _partial(self, items: list[Item]) -> None:
        if not self.is_attached or not self.refreshing:
            return
        self.items = homefeed.rank(items)
        self.show(keep=True)

    def _done(self, items: list[Item] | None, failures: list[str]) -> None:
        self.refreshing = False
        self.failures = failures
        if items is not None:
            self.items = homefeed.rank(items)
            self.saved = time.time()
        if self.is_attached:
            self.show(keep=True)


class FeedActions:
    """The app's way to the Feed and back; the Feed is home once H on it says so."""

    def feed_is_home(self) -> bool:
        return ENABLED and self.catalog.get_meta(HOME_KEY, "") == "on"  # type: ignore[attr-defined]

    def start_feed(self) -> None:
        """Open on the Feed, above the lists, when it is home; else on the lists (F goes to it)."""
        if self.feed_is_home():
            self.action_feed()

    def action_toggle_feed_home(self) -> None:
        """H on the Feed: open booky on it (and make it home), or on the lists again."""
        on = not self.feed_is_home()
        self.catalog.set_meta(HOME_KEY, "on" if on else "")  # type: ignore[attr-defined]
        self.notify("booky opens on the Feed now" if on else "booky opens on the lists again; F shows the Feed", timeout=3)  # type: ignore[attr-defined]

    def _feed_screen(self) -> FeedScreen | None:
        try:
            screen = self.get_screen(SCREEN)  # type: ignore[attr-defined]
        except KeyError:
            return None
        return screen if isinstance(screen, FeedScreen) else None

    def _down_to_lists(self) -> None:
        main = self._main()  # type: ignore[attr-defined]
        while main is not None and self.screen is not main and len(self.screen_stack) > 1:  # type: ignore[attr-defined]
            self.pop_screen()  # type: ignore[attr-defined]

    def action_feed(self) -> None:
        """The Feed: down the screens to it, else onto the lists."""
        screen = self._feed_screen()
        if screen is None:
            screen = FeedScreen()
            self.install_screen(screen, SCREEN)  # type: ignore[attr-defined]
        if screen in self.screen_stack:  # type: ignore[attr-defined]
            while self.screen is not screen and len(self.screen_stack) > 1:  # type: ignore[attr-defined]
                self.pop_screen()  # type: ignore[attr-defined]
            return
        self._down_to_lists()
        self.push_screen(SCREEN)  # type: ignore[attr-defined]

    def action_home(self) -> None:
        """Home: the Feed when it is home, else the lists."""
        if self.feed_is_home():
            self.action_feed()
        else:
            super().action_home()  # type: ignore[misc]

    def action_lists(self) -> None:
        """esc or F on the Feed: back down to the lists, as they were."""
        self._down_to_lists()

    def action_search_pillar(self, tab: int = 0) -> None:
        """Down to the lists (Search): on the tab of that number, else into the search box."""
        self._down_to_lists()
        main = self._main()  # type: ignore[attr-defined]
        if main is None or self.screen is not main:  # type: ignore[attr-defined]
            return
        if tab:
            self.action_tab_number(tab)  # type: ignore[attr-defined]
        else:
            main.action_search()

    def action_interests(self) -> None:
        """The interests note, made from a template the first time, in the editor."""
        try:
            path: Path = interests.ensure(notebook.directory(self.notes))  # type: ignore[attr-defined]
        except OSError as exc:
            self.notify(f"Could not make the interests note: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
            return
        self.open_notebook(path)  # type: ignore[attr-defined]
