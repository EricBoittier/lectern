"""The app's actions for music and video; mixed into the app class.

- ``media_toggle``: play or pause; ``media_stop`` stops
- ``media_next`` and ``media_previous``: along the queue
- ``media_forward`` and ``media_back``: seek ten seconds; ``media_louder`` and ``media_quieter``
- ``media_queue``: the queue, to jump in it or take tracks out
- ``media_play``: play what is highlighted or read; ``media_enqueue`` adds it to the queue

``media_open`` is how ``open_book`` plays a text that is music or video.
"""

from __future__ import annotations

import shutil
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Checkbox, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from lectern import media, net, paths
from lectern.catalog import Book
from lectern.media import Track
from lectern.player import SEEK, VOLUME_STEP, Player

COMMAND_KEY = "media_player"  # mpv's command, with options
TERMINAL_KEY = "media_video_terminal"  # "on": video in a kitty window (--vo=kitty)


class MediaActions:
    """Music and video; mixed into the app class."""

    _player: Player | None = None
    _media_timer = None

    @property
    def player(self) -> Player:
        if self._player is None:
            get = self.catalog.get_meta  # type: ignore[attr-defined]
            self._player = Player(get(COMMAND_KEY, ""), get(TERMINAL_KEY, "") == "on", paths.data_dir())
        return self._player

    def configure_player(self) -> None:
        """Take up changed settings."""
        get = self.catalog.get_meta  # type: ignore[attr-defined]
        self.player.command = get(COMMAND_KEY, "")
        self.player.video_in_terminal = get(TERMINAL_KEY, "") == "on"

    def now_playing(self) -> str:
        """The now-playing line, or empty."""
        return self._player.line() if self._player is not None else ""

    def stop_media(self) -> None:
        """Stop the player for good: at the app's exit."""
        if self._player is not None:
            self._player.shutdown()

    # -- running ---------------------------------------------------------

    def _media(self, step, *args) -> None:
        """Run a player step in a thread, then say what it did."""

        def run() -> None:
            try:
                message = step(*args)
            except OSError as exc:
                message = f"Could not play: {exc}"
            if message:
                self.call_from_thread(self.notify, message, timeout=4)  # type: ignore[attr-defined]

        self.run_worker(run, thread=True, group="media")  # type: ignore[attr-defined]
        self._follow()

    def _follow(self) -> None:
        if self._media_timer is None:
            self._media_timer = self.set_interval(1.0, self._media_tick)  # type: ignore[attr-defined]

    def _media_tick(self) -> None:
        if self._player is not None and self._player.backend:
            self.run_worker(self._player.poll, thread=True, group="media-poll", exclusive=True)  # type: ignore[attr-defined]

    def play_tracks(self, tracks: list[Track], queue: bool = False) -> None:
        self._media(self.player.enqueue if queue else self.player.play, tracks)

    def play_book(self, book: Book, queue: bool = False) -> bool:
        """Play (or queue) what a text plays; False if it plays nothing."""
        how, track = media.of_book(book)
        if how == "archive":
            self._media(self._archive, book, queue)
            return True
        if track is None:
            return False
        self.play_tracks([track], queue)
        return True

    def _archive(self, book: Book, queue: bool) -> str:
        try:
            tracks = media.archive_tracks(book.key, media.archive_kind(book) or "")
        except Exception as exc:  # noqa: BLE001 - told to the user
            return f"Could not list {book.short_title}: {net.describe(exc)}"
        if not tracks:
            return f"Nothing to play in {book.short_title}"
        return self.player.enqueue(tracks) if queue else self.player.play(tracks)

    def media_open(self, book: Book, paragraph: int | None = None) -> bool:
        """A text that is music or video: asked about (PlayPrompt), not read. True if so.

        Nothing plays by being opened. Media that goes with a text (a podcast
        episode, a post's video) waits for W, space m o, or the play row of i.
        """
        how, track = media.of_book(book)
        if how in ("archive", "own"):
            self.ask_to_play(book=book, track=track)
            return True
        return False

    def media_location(self, value: str) -> bool:
        """A path or an address opened (or pasted) that is music or video: asked about. True if so."""
        track = media.track_for(value)
        if track is None:
            return False
        self.ask_to_play(track=track)
        return True

    def ask_to_play(self, book: Book | None = None, track: Track | None = None) -> None:
        """The PlayPrompt: enter plays, u queues, i shows the details, esc lets it be."""

        def chosen(choice: str | None) -> None:
            if choice in ("play", "queue"):
                if book is not None:
                    self.play_book(book, queue=choice == "queue")
                elif track is not None:
                    self.play_tracks([track], queue=choice == "queue")
            elif choice == "details" and book is not None:
                self.show_info(book)  # type: ignore[attr-defined]

        self.push_screen(PlayPrompt(book, track), chosen)  # type: ignore[attr-defined]

    # -- what the action is about -------------------------------------------

    def _media_book(self) -> Book | None:
        screen = self.screen  # type: ignore[attr-defined]
        current = getattr(screen, "current_book", None)
        if callable(current):
            try:
                return current()
            except Exception:  # noqa: BLE001 - not a list
                return None
        book = getattr(screen, "book", None)
        return book if isinstance(book, Book) else None

    def _media_selected(self, queue: bool) -> None:
        book = self._media_book()
        if book is None:
            self.notify("Nothing highlighted to play")  # type: ignore[attr-defined]
        elif not self.play_book(book, queue):
            self.notify(f"Nothing to play in {book.short_title}")  # type: ignore[attr-defined]

    # -- actions -----------------------------------------------------------

    def action_media_play(self) -> None:
        self._media_selected(False)

    def action_media_enqueue(self) -> None:
        self._media_selected(True)

    def action_media_toggle(self) -> None:
        self._media(self.player.toggle_pause)

    def action_media_stop(self) -> None:
        self._media(self.player.stop)

    def action_media_next(self) -> None:
        self._media(self.player.jump, 1)

    def action_media_previous(self) -> None:
        self._media(self.player.jump, -1)

    def action_media_forward(self) -> None:
        self._media(self.player.seek, SEEK)

    def action_media_back(self) -> None:
        self._media(self.player.seek, -SEEK)

    def action_media_louder(self) -> None:
        self._media(self.player.volume, VOLUME_STEP)

    def action_media_quieter(self) -> None:
        self._media(self.player.volume, -VOLUME_STEP)

    def action_media_clear(self) -> None:
        self._media(lambda: (self.player.clear(), "Queue cleared")[1])

    def action_media_queue(self) -> None:
        self.push_screen(QueueScreen())  # type: ignore[attr-defined]

    def action_media_settings(self) -> None:
        from lectern.ui.settings import SettingsScreen

        self.push_screen(SettingsScreen("media"))  # type: ignore[attr-defined]


class PlayPrompt(ModalScreen[str | None]):
    """Music or video was opened: play it, queue it, or not. Playing is always asked for."""

    BINDINGS: ClassVar = [
        Binding("enter,p", "choose('play')", "Play"),
        Binding("u", "choose('queue')", "Add to queue"),
        Binding("i", "choose('details')", "Details"),
        Binding("escape,q", "choose('')", "Cancel"),
    ]

    DEFAULT_CSS = """
    PlayPrompt { align: center middle; }
    PlayPrompt > Vertical {
        width: 72; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
        border-title-color: $accent; border-title-style: bold; border-subtitle-color: $text-muted;
    }
    PlayPrompt .title { text-style: bold; }
    PlayPrompt .about { color: $text-muted; }
    """

    def __init__(self, book: Book | None = None, track: Track | None = None) -> None:
        super().__init__()
        self.book = book
        self.track = track

    def _video(self) -> bool:
        if self.track is not None:
            return self.track.video
        return self.book is not None and media.archive_kind(self.book) == "movies"

    def compose(self) -> ComposeResult:
        from lectern import sources

        book, track = self.book, self.track
        title = book.title if book is not None else (track.title if track is not None else "")
        about = []
        if book is not None:
            about += [sources.NAMES.get(book.source, book.source), book.authors, book.subjects]
        elif track is not None:
            about.append(track.url)
        if track is not None and track.web:
            about.append("a video site's page: mpv with yt-dlp plays it")
        with Vertical() as box:
            box.border_title = "🎬 Play this video?" if self._video() else "♪ Play this?"
            keys = "enter play · u add to queue · " + ("i details · " if book is not None else "") + "esc not now"
            box.border_subtitle = keys
            yield Static(title or "(untitled)", classes="title", markup=False)
            yield Static(" · ".join(part for part in about if part), classes="about", markup=False)

    def action_choose(self, choice: str) -> None:
        if choice == "details" and self.book is None:
            return
        self.dismiss(choice or None)


class QueueScreen(ModalScreen[None]):
    """The queue: enter plays a track, d takes it out, c clears it all."""

    BINDINGS: ClassVar = [
        Binding("escape,q", "dismiss", "Close"),
        Binding("d,delete", "remove", "Take out"),
        Binding("c", "clear", "Clear"),
        Binding("space", "app.media_toggle", "Play/pause"),
    ]

    DEFAULT_CSS = """
    QueueScreen { align: center middle; }
    QueueScreen > Vertical {
        width: 90; max-width: 95%; height: 70%; border: round $primary; background: $surface; padding: 0 1;
        border-title-color: $accent; border-title-style: bold; border-subtitle-color: $text-muted;
    }
    QueueScreen OptionList { height: 1fr; border: none; text-wrap: nowrap; text-overflow: ellipsis; }
    QueueScreen #queue-now { color: $text-muted; height: 1; }
    """

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Queue"
            box.border_subtitle = "enter plays · d takes out · c clears · space pauses · esc closes"
            yield Static("", id="queue-now", markup=False)
            yield OptionList(id="queue")

    def on_mount(self) -> None:
        self._shown: tuple = ()
        self._draw()
        self.set_interval(1.0, self._draw)
        self.query_one(OptionList).focus()

    def _draw(self) -> None:
        player: Player = self.app.player  # type: ignore[attr-defined]
        self.query_one("#queue-now", Static).update(player.line() or "Nothing plays")
        state = (tuple(player.queue), player.index)
        if state == self._shown:
            return
        self._shown = state
        listing = self.query_one(OptionList)
        keep = listing.highlighted
        listing.clear_options()
        for number, track in enumerate(player.queue):
            mark = "▶ " if number == player.index else "  "
            label = Text.assemble(mark, ("🎬 " if track.video else "♪ ", "dim"), track.title)
            if track.web:
                label.append("  (site)", style="dim")
            listing.add_option(Option(label))
        if not player.queue:
            listing.add_option(Option(Text("Empty: U in a list, or space m a, adds what is highlighted", style="italic dim"), disabled=True))
        elif player.queue:
            listing.highlighted = keep if keep is not None and keep < len(player.queue) else max(player.index, 0)

    @on(OptionList.OptionSelected)
    def _play(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.app._media(self.app.player.play_index, event.option_index)  # type: ignore[attr-defined]

    def action_remove(self) -> None:
        index = self.query_one(OptionList).highlighted
        if index is not None:
            self.app.player.remove(index)  # type: ignore[attr-defined]
            self._draw()

    def action_clear(self) -> None:
        self.app.action_media_clear()  # type: ignore[attr-defined]


def found_players(which=shutil.which) -> str:
    """Which players are on this computer, in a line."""
    names = {"mpv": "mpv", "yt-dlp": "yt-dlp (video sites)", "ffplay": "ffplay (fallback)"}
    return " · ".join(f"{label} {'✓' if which(name) else '✗'}" for name, label in names.items())


class MediaSettings(Vertical):
    """Settings › Music & video: the player and where video shows."""

    DEFAULT_CSS = """
    MediaSettings { height: auto; }
    MediaSettings .hint { color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        get = self.app.catalog.get_meta  # type: ignore[attr-defined]
        yield Label("mpv's command, with options (empty: mpv on the PATH)")
        yield Input(get(COMMAND_KEY, ""), placeholder="mpv  or  /path/to/mpv --volume=70", id="media-player")
        yield Checkbox("Video inside the terminal (kitty with remote control: mpv --vo=kitty)", get(TERMINAL_KEY, "") == "on", id="media-terminal")
        yield Static(found_players(), classes="hint", markup=False)
        yield Static(
            "Without mpv, ffplay plays files and media addresses, else the desktop opens them. "
            "Video sites need mpv with yt-dlp: brew install mpv yt-dlp (or apt install mpv yt-dlp). "
            "With yt-dlp on the PATH, YouTube joins the 🎵 Music & video tab (at the next start). "
            "enter saves.",
            classes="hint",
        )

    @on(Input.Submitted, "#media-player")
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save()

    @on(Checkbox.Changed, "#media-terminal")
    def _on_terminal(self, event: Checkbox.Changed) -> None:
        event.stop()
        self._save()

    def _save(self) -> None:
        app = self.app
        app.catalog.set_meta(COMMAND_KEY, self.query_one("#media-player", Input).value.strip())  # type: ignore[attr-defined]
        app.catalog.set_meta(TERMINAL_KEY, "on" if self.query_one("#media-terminal", Checkbox).value else "")  # type: ignore[attr-defined]
        configure = getattr(app, "configure_player", None)
        if callable(configure):
            configure()
        app.notify("Music & video settings saved")
