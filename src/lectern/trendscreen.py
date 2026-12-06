"""The 📈 Trends screens: what is hot now, and the history of a word.

``TrendsScreen`` (space g T) ranks the topics of trends.hot: two lines each,
the sources' badges, traffic and age, and beside them what every source said
and the news it links to. ``enter`` reads a topic's Wikipedia article or news
(as texts of the app), ``h`` shows its word history, ``/`` that of any word,
``g`` changes the country, ``r`` asks the sources again, ``o`` opens it in
the browser.

``WordHistoryScreen`` (``space x w`` in the reader: the word or selection)
draws one row per source: a sparkline with its lowest, highest and last value
and the spike over the usual level. ``1``–``6`` choose the span (1d 7d 30d
1y 5y all); ``c`` adds a chart drawn by kitty where the terminal shows pictures.

``TrendsActions`` is mixed into the app; ``settings_fields`` and
``save_settings`` make Settings › Trends.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Checkbox, Footer, Header, Input, Label, OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from lectern import graphics, net, paths, social, trends
from lectern.catalog import Book
from lectern.remote import make_book
from lectern.ui import symbols

# A badge per trends source: (emoji, plain).
BADGES = {
    "google": ("🔍", "G"), "wikipedia": ("W", "W"), "mastodon": ("🐘", "Mst"), "bsky": ("🦋", "Bsk"),
    "headlines": ("📰", "Hdl"), "gdelt": ("🌍", "GD"), "ngram": ("📚", "Bk"),
}
# What each source adds, in Settings › Trends.
ABOUT = {
    "google": "trending searches of the country; interest over time once its API opens",
    "wikipedia": "most read articles; page views of a word's article",
    "mastodon": "trending tags and links of the instance",
    "bsky": "trending topics",
    "headlines": "names repeated in Hacker News and the front pages",
    "gdelt": "news articles over time (one request in five seconds)",
    "ngram": "how often books printed a word, yearly",
}
CHART_KEY = "trends_chart"  # "on": word histories come with a chart, where kitty draws pictures


def badge(source: str) -> str:
    pair = BADGES.get(source, ("·", source[:3]))
    return symbols.cell(pair[0]) if symbols.emoji() else pair[1]


def age(moment: datetime | None, now: datetime | None = None) -> str:
    """"now", "5 min ago", "12 h ago", "3 d ago", or ""."""
    if moment is None:
        return ""
    seconds = max(0.0, ((now or datetime.now(UTC)) - moment).total_seconds())
    if seconds < 120:
        return "now"
    if seconds < 3600:
        return f"{seconds / 60:.0f} min ago"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.0f} h ago"
    return f"{seconds / 86400:.0f} d ago"


def usual(ratio: float | None) -> str:
    """"15× usual", "new" (from nothing), or ""."""
    if ratio is None:
        return ""
    return "new" if math.isinf(ratio) else f"{trends.ratio_text(ratio)} usual"


def topic_prompt(topic: trends.Topic, number: int, now: datetime | None = None) -> Text:
    """Two lines: the title; the sources' badges, traffic and age."""
    line = Text.assemble((f"{number:>3}. ", "dim"), (topic.title, "bold"))
    best: dict[str, trends.Evidence] = {}
    for item in topic.evidence:
        best.setdefault(item.source, item)
    details = [item.traffic for item in best.values() if item.traffic][:2]
    if topic.ratio is not None and topic.ratio >= 2:
        details.append(usual(topic.ratio))
    when = age(topic.latest, now)
    if when:
        details.append(when)
    line.append("\n     ")
    line.append(" ".join(badge(source) for source in best), style="cyan")
    if details:
        line.append("  " + " · ".join(details), style="dim")
    return line


def topic_details(topic: trends.Topic | None) -> Text:
    """What every source said of a topic, and its news."""
    if topic is None:
        return Text("")
    out = Text(topic.title + "\n", style="bold")
    out.append(" ".join(badge(source) for source in topic.sources), style="cyan")
    when = age(topic.latest)
    out.append(f"  {when}\n" if when else "\n", style="dim")
    for item in topic.evidence:
        out.append(f"\n{badge(item.source)} {trends.NAMES.get(item.source, item.source)}", style="bold cyan")
        facts = [f"#{item.rank}", item.traffic]
        facts.append(usual(item.ratio))
        out.append("  " + " · ".join(fact for fact in facts if fact) + "\n", style="dim")
        if item.title != topic.title:
            out.append(f"  {item.title}\n")
        if item.description:
            out.append(f"  {item.description}\n", style="italic")
        if item.url:
            out.append(f"  {item.url}\n", style="dim underline")
    news = topic.news
    if news:
        out.append(f"\nNEWS ({len(news)})\n", style="bold")
        for entry in news[:12]:
            out.append(f"• {entry.title}")
            out.append(f" — {entry.source}\n" if entry.source else "\n", style="dim")
    out.append("\nenter read · h word history · o browser", style="dim italic")
    return out


def readable(topic: trends.Topic) -> list[tuple[str, Book]]:
    """What a topic can be read as in the app: its Wikipedia article, then its news."""
    out: list[tuple[str, Book]] = []
    if topic.article:
        language, _, title = topic.article.partition(":")
        out.append((f"📖 Wikipedia: {title}", make_book("wikipedia", topic.article, title, language=language)))
    for entry in topic.news:
        label = f"{entry.title} — {entry.source}" if entry.source else entry.title
        out.append((label, make_book("web", entry.url, entry.title, authors=entry.source)))
    return out


class TopicList(OptionList):
    """The ranked topics, two lines each."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
    ]
    DEFAULT_CSS = "TopicList { width: 1fr; height: 1fr; }"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.topics: list[trends.Topic] = []

    def set_topics(self, topics: list[trends.Topic]) -> None:
        keep = self.current.key if self.current and self.highlighted else None  # the first stays the first
        self.topics = topics
        self.clear_options()
        now = datetime.now(UTC)
        self.add_options([Option(topic_prompt(topic, number, now), id=f"t{number}") for number, topic in enumerate(topics, 1)])
        if topics:
            keys = [topic.key for topic in topics]
            self.highlighted = keys.index(keep) if keep in keys else 0

    def show_message(self, message: str) -> None:
        self.topics = []
        self.clear_options()
        self.add_option(Option(Text(message, style="italic dim"), disabled=True))

    @property
    def current(self) -> trends.Topic | None:
        if self.highlighted is None or not self.topics or self.highlighted >= len(self.topics):
            return None
        return self.topics[self.highlighted]


class TrendsScreen(Screen):
    """What is hot now: the topics ranked, the evidence of the highlighted one beside them."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("enter", "read", "Read", show=False),
        Binding("h", "history", "Word history"),
        Binding("slash", "history_of_word", "Any word"),
        Binding("g", "country", "Country"),
        Binding("r", "renew", "Renew"),
        Binding("o", "browser", "Browser"),
        Binding("comma", "app.settings('trends')", "Settings", show=False),
    ]
    DEFAULT_CSS = """
    TrendsScreen #trends-bar { height: 1; padding: 0 1; color: $text-muted; }
    TrendsScreen #topic-pane { width: 45%; height: 1fr; border-left: solid $primary; padding: 0 1; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.title = "📈 Trends" if symbols.emoji() else "Trends"
        self.sub_title = "hot now"

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("", id="trends-bar", markup=False)
        with Horizontal():
            yield TopicList(id="topics")
            with VerticalScroll(id="topic-pane"):
                yield Static("", id="topic-text", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(TopicList).show_message("⏳ asking the sources…")
        self.query_one(TopicList).focus()
        self._describe_sources()
        self._asked = self._wanted()
        self.load()

    def _wanted(self) -> tuple:
        current = trends.settings
        return current.country, current.instance, current.off, self.language

    def on_screen_resume(self) -> None:
        """Back from Settings or the wiki language: asked again if they changed."""
        if getattr(self, "_asked", None) not in (None, self._wanted()):
            self._asked = self._wanted()
            self._describe_sources()
            self.query_one(TopicList).show_message("⏳ asking the sources…")
            self.load()

    @property
    def language(self) -> str:
        return getattr(self.app, "wiki_language", "en")

    def _describe_sources(self) -> None:
        current = trends.settings
        parts = []
        for source in trends.HOT_SOURCES:
            if not current.on(source):
                continue
            where = {"google": current.country, "wikipedia": self.language, "mastodon": current.instance}.get(source, "")
            parts.append(f"{badge(source)} {trends.NAMES[source]}" + (f" {where}" if where else ""))
        self.query_one("#trends-bar", Static).update(" · ".join(parts) or "every source is switched off (, settings)")

    @work(thread=True, exclusive=True, group="trends-hot")
    def load(self, fresh: bool = False) -> None:
        worker = get_current_worker()

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        def warn(message: str) -> None:
            self.app.call_from_thread(self.app.notify, message, severity="warning", timeout=8)

        def partial(topics: list[trends.Topic]) -> None:
            self.app.call_from_thread(self._show, topics, True)

        try:
            topics = trends.hot(trends.settings.country, self.language, tick, warn, partial, fresh=fresh)
        except net.Cancelled:
            return
        except Exception as exc:  # noqa: BLE001 - said in the list
            self.app.call_from_thread(self._failed, net.describe(exc))
            return
        self.app.call_from_thread(self._show, topics, False)

    def _show(self, topics: list[trends.Topic], partial: bool) -> None:
        if not self.is_attached:
            return
        listing = self.query_one(TopicList)
        if topics:
            listing.set_topics(topics)
            self._update_pane()
        elif not partial:
            listing.show_message("Nothing found: every source failed or is switched off (, settings)")
        self.sub_title = f"hot now · {len(topics)} topics" + (" · more coming…" if partial else "")

    def _failed(self, why: str) -> None:
        if self.is_attached:
            self.query_one(TopicList).show_message(f"✗ {why}")

    @on(OptionList.OptionHighlighted, "#topics")
    def _on_highlight(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self._update_pane()

    def _update_pane(self) -> None:
        self.query_one("#topic-text", Static).update(topic_details(self.query_one(TopicList).current))
        self.query_one("#topic-pane", VerticalScroll).scroll_home(animate=False)

    @on(OptionList.OptionSelected, "#topics")
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.action_read()

    def current_title(self) -> str:
        topic = self.query_one(TopicList).current
        if topic is None:
            return ""
        article = topic.article.partition(":")[2]
        return article or topic.title.lstrip("#")

    def action_read(self) -> None:
        """The topic's Wikipedia article or one of its news, read in the app."""
        topic = self.query_one(TopicList).current
        if topic is None:
            return
        choices = readable(topic)
        app = self.app
        if not choices:
            app.notify("No article or news to read here: o opens its page in the browser, h its word history")
            return
        if len(choices) == 1:
            app.open_book(choices[0][1])  # type: ignore[attr-defined]
            return
        from lectern.picker import Item, fuzzy

        items = [Item(Text(label), label, book) for label, book in choices]
        app._pick(  # type: ignore[attr-defined]
            lambda prompt: self.action_read(), f"Read about “{topic.title}”", fuzzy(items),
            lambda book: f"{book.title}\n\n{book.authors}\n{book.url}", app.open_book, "",  # type: ignore[attr-defined]
            "enter reads it here",
        )

    def action_history(self) -> None:
        self.app.push_screen(WordHistoryScreen(self.current_title()))

    def action_history_of_word(self) -> None:
        self.app.push_screen(WordHistoryScreen(""))

    def action_browser(self) -> None:
        topic = self.query_one(TopicList).current
        if topic is None or not topic.url:
            return
        send = getattr(self.app, "_send_url", None)
        if send is not None:
            send(topic.url)

    def action_renew(self) -> None:
        self.query_one(TopicList).show_message("⏳ asking the sources again…")
        self.load(True)

    def action_country(self) -> None:
        from lectern.browserscreen import AskScreen

        def got(value: str | None) -> None:
            if value is None:
                return
            geo = trends.parse_geo(value)
            if value.strip() and not geo:
                self.app.notify(f"Not a country code: {value}", severity="error")
                return
            app = self.app
            current = trends.settings
            trends.save(app.catalog.set_meta, geo, current.mastodon, set(current.off))  # type: ignore[attr-defined]
            trends.configure(app.catalog.get_meta)  # type: ignore[attr-defined]
            self._describe_sources()
            self._asked = self._wanted()
            self.query_one(TopicList).show_message(f"⏳ asking for {trends.settings.country}…")
            self.load()

        self.app.push_screen(
            AskScreen(
                "Country of Google Trends", f"Two letters, such as CH, DE or US; empty: from the locale ({trends.default_geo()}).",
                trends.settings.geo, placeholder=trends.default_geo(),
            ),
            got,
        )


# -- word history ------------------------------------------------------------------


def _stamp(points: list[tuple[datetime, float]]) -> str:
    """How finely the dates of a series are told: by the step between its points."""
    step = (points[-1][0] - points[0][0]) / max(1, len(points) - 1)
    if step.days < 1:
        return "%Y-%m-%d %H:%M"
    if step.days < 28:
        return "%Y-%m-%d"
    return "%Y-%m" if step.days < 365 else "%Y"


def series_rows(series: list[trends.Series], width: int, waiting: tuple[str, ...] = ()) -> Text:
    """One block per source: its name and unit, a sparkline, the numbers; then the sources still asked."""
    out = Text()
    spark = max(10, width - 4)
    for index, item in enumerate(series):
        if index:
            out.append("\n\n")
        out.append(f"{badge(item.source)} {item.label}", style="bold cyan")
        if item.points:
            first, last = item.points[0][0], item.points[-1][0]
            stamp = _stamp(item.points)
            out.append(f"  {item.unit} · {first:{stamp}} – {last:{stamp}}", style="dim")
            values = item.values
            out.append("\n  ")
            out.append(trends.sparkline(values, spark), style="green")
            facts = [f"min {trends.human(min(values))}", f"max {trends.human(max(values))}", f"last {trends.human(values[-1])}"]
            out.append("\n  " + " · ".join(facts), style="dim")
            if item.ratio is not None:
                out.append(f" · {usual(item.ratio)}", style="bold red" if item.ratio >= 3 else "bold")
        if item.note:
            out.append(f"\n  {'✗ ' if item.failed else ''}{item.note}", style="italic dim")
    for source in waiting:
        out.append(f"\n\n{badge(source)} {trends.NAMES[source]}", style="bold cyan")
        out.append("\n  ⏳ asking…", style="italic dim")
    return out


def chart(series: list[trends.Series], path: Path, width: int = 900, row: int = 110) -> Path | None:
    """The series as small line charts, one under another, in a PNG; None if none has points."""
    from PIL import Image, ImageDraw

    drawn = [item for item in series if len(item.points) >= 2]
    if not drawn:
        return None
    image = Image.new("RGBA", (width, row * len(drawn)), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    for index, item in enumerate(drawn):
        top = index * row
        values = item.values
        low, high = min(values), max(values)
        span = (high - low) or 1.0
        left, right, upper, lower = 8, width - 8, top + 22, top + row - 10
        pen.text((left, top + 4), f"{item.label} · {item.unit} · max {trends.human(high)}", fill=(170, 170, 170, 255))
        points = [
            (left + (right - left) * n / (len(values) - 1), lower - (lower - upper) * (value - low) / span)
            for n, value in enumerate(values)
        ]
        pen.polygon([(left, lower), *points, (right, lower)], fill=(78, 161, 255, 60))
        pen.line(points, fill=(78, 161, 255, 255), width=2)
        pen.line([(left, lower), (right, lower)], fill=(120, 120, 120, 255), width=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return path


class WordHistoryScreen(Screen):
    """A term over time, one row per source."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,q", "back", "Back"),
        Binding("1", "span('1d')", "1 day", show=False),
        Binding("2", "span('7d')", "7 days", show=False),
        Binding("3", "span('30d')", "30 days", show=False),
        Binding("4", "span('1y')", "1 year", show=False),
        Binding("5", "span('5y')", "5 years", show=False),
        Binding("6", "span('all')", "Everything", show=False),
        Binding("left,h", "step(-1)", "Shorter span", show=False),
        Binding("right,l", "step(1)", "Longer span", show=False),
        Binding("slash", "edit", "Another word"),
        Binding("c", "chart", "Chart"),
        Binding("w", "wikipedia", "Read on Wikipedia"),
        Binding("r", "renew", "Renew"),
    ]
    DEFAULT_CSS = """
    WordHistoryScreen #history-term { margin: 0 1; }
    WordHistoryScreen #history-spans { height: 1; padding: 0 2; }
    WordHistoryScreen #history-rows { height: 1fr; padding: 0 1; }
    WordHistoryScreen #history-chart { height: 24; display: none; }
    WordHistoryScreen.charted #history-chart { display: block; }
    """

    def __init__(self, term: str = "", span: str = "30d") -> None:
        super().__init__()
        self.term = " ".join(term.split())
        self.span = span if span in trends.SPANS else "30d"
        self.series: list[trends.Series] = []
        self.partial = False  # sources are still being asked
        self.title = "📈 Word history" if symbols.emoji() else "Word history"

    def compose(self) -> ComposeResult:
        from lectern.imageview import Picture

        yield Header(show_clock=True)
        yield Input(self.term, placeholder="a word or a name, then enter", id="history-term")
        yield Static("", id="history-spans", markup=False)
        with VerticalScroll(id="history-rows"):
            yield Static("", id="history-text", markup=False)
            yield Picture(id="history-chart")
        yield Footer()

    def on_mount(self) -> None:
        self._draw_spans()
        if self.term:
            self.query_one("#history-rows").focus()
            self.load()
        else:
            self.query_one("#history-text", Static).update(Text("Type a word or a name and press enter.", style="italic dim"))
            self.query_one("#history-term", Input).focus()

    @property
    def charted(self) -> bool:
        get = getattr(self.app, "catalog", None)
        return graphics.supported() and get is not None and get.get_meta(CHART_KEY, "") == "on"

    def _draw_spans(self) -> None:
        line = Text()
        for number, span in enumerate(trends.SPANS, 1):
            if number > 1:
                line.append(" · ", style="dim")
            line.append(f"{number} ", style="dim")
            line.append(span, style="bold reverse" if span == self.span else "")
        line.append("   ← → shorter or longer · / another word · c chart · w Wikipedia · esc back", style="dim")
        self.query_one("#history-spans", Static).update(line)

    @on(Input.Submitted, "#history-term")
    def _on_term(self, event: Input.Submitted) -> None:
        event.stop()
        term = " ".join(event.value.split())
        if not term:
            return
        self.term = term
        self.query_one("#history-rows").focus()
        self.load()

    def action_back(self) -> None:
        if self.focused is self.query_one("#history-term", Input) and self.term:
            self.query_one("#history-rows").focus()
            return
        self.app.pop_screen()

    def action_edit(self) -> None:
        self.query_one("#history-term", Input).focus()

    def action_span(self, span: str) -> None:
        if span == self.span or span not in trends.SPANS:
            return
        self.span = span
        self._draw_spans()
        if self.term:
            self.load()

    def action_step(self, step: int) -> None:
        names = list(trends.SPANS)
        index = min(max(names.index(self.span) + step, 0), len(names) - 1)
        self.action_span(names[index])

    def action_renew(self) -> None:
        if self.term:
            self.load(True)

    def action_chart(self) -> None:
        if not graphics.supported():
            self.app.notify("Charts need a terminal that shows pictures (kitty, Ghostty); the sparklines say the same")
            return
        catalog = self.app.catalog  # type: ignore[attr-defined]
        catalog.set_meta(CHART_KEY, "" if self.charted else "on")
        self._draw_chart()

    def action_wikipedia(self) -> None:
        """The article of the Wikipedia row, read in the app."""
        found = next((item for item in self.series if item.source == "wikipedia" and item.url), None)
        if found is None:
            self.app.notify("No Wikipedia article for this word")
            return
        language, title = found.label.removeprefix("Wikipedia ").split(" · ", 1)
        self.app.open_book(make_book("wikipedia", f"{language}:{title}", title, language=language))  # type: ignore[attr-defined]

    @work(thread=True, exclusive=True, group="trends-history")
    def load(self, fresh: bool = False) -> None:
        worker = get_current_worker()
        term, span = self.term, self.span

        def tick() -> None:
            if worker.is_cancelled:
                raise net.Cancelled

        def partial(series: list[trends.Series]) -> None:
            self.app.call_from_thread(self._show, term, span, series, True)

        self.app.call_from_thread(self._waiting, term, span)
        language = getattr(self.app, "wiki_language", "en")
        try:
            series = trends.history(term, span, language, trends.settings.country, tick, partial, fresh=fresh)
        except net.Cancelled:
            return
        self.app.call_from_thread(self._show, term, span, series, False)

    def _waiting(self, term: str, span: str) -> None:
        if self.is_attached and not self.series:
            self.query_one("#history-text", Static).update(Text(f"⏳ “{term}” over {span}…", style="italic dim"))
        self.sub_title = f"{term} · {span} · asking…"

    def _show(self, term: str, span: str, series: list[trends.Series], partial: bool) -> None:
        if not self.is_attached or (term, span) != (self.term, self.span):
            return
        self.series = series
        self.partial = partial
        self.sub_title = f"{term} · {span}" + (" · more coming…" if partial else "")
        self._draw_rows()
        if not partial:
            self._draw_chart()

    def _draw_rows(self) -> None:
        text = self.query_one("#history-text", Static)
        if not self.series:
            text.update(Text("Every source is switched off (Settings › Trends).", style="italic dim"))
            return
        width = self.query_one("#history-rows").content_region.width or self.app.size.width
        answered = {item.source for item in self.series}
        waiting = tuple(s for s in trends.HISTORY_SOURCES if trends.settings.on(s) and s not in answered) if self.partial else ()
        text.update(series_rows(self.series, width, waiting))

    def on_resize(self) -> None:
        if self.series:
            self._draw_rows()

    def _draw_chart(self) -> None:
        self.set_class(False, "charted")
        if self.charted and self.series:
            self.make_chart(list(self.series))

    @work(thread=True, exclusive=True, group="trends-chart")
    def make_chart(self, series: list[trends.Series]) -> None:
        name = hashlib.sha1(repr([(item.label, item.points[-1:] if item.points else []) for item in series]).encode()).hexdigest()[:16]
        try:
            path = chart(series, paths.data_dir() / "trends" / "charts" / f"{name}.png")
        except (OSError, ValueError):
            return
        if path is not None:
            self.app.call_from_thread(self._chart_ready, path)

    def _chart_ready(self, path: Path) -> None:
        from lectern.imageview import Picture

        if self.is_attached and self.charted:
            self.set_class(True, "charted")
            self.query_one("#history-chart", Picture).show(path)


# -- Settings › Trends -------------------------------------------------------------


def settings_fields(get_meta: Callable[[str, str], str] | None = None) -> ComposeResult:
    """The fields of Settings › Trends, as kept in the meta table."""
    current = trends.configure(get_meta) if get_meta is not None else trends.settings
    yield Label("Trends: what is hot now, and word histories (space g T)", classes="heading")
    yield Label(f"Country of Google Trends (two letters; empty: from the locale, {trends.default_geo()})")
    yield Input(current.geo, placeholder=trends.default_geo(), id="trends-geo")
    yield Label("Mastodon instance whose trends are read (empty: the one of News sources)")
    yield Input(current.mastodon, placeholder=social.settings.mastodon, id="trends-mastodon")
    yield Label("Sources")
    for source, name in trends.NAMES.items():
        yield Checkbox(f"{badge(source)} {name}: {ABOUT[source]}", current.on(source), id=f"trends-src-{source}", classes="trends-source")
    yield Static("enter in a field saves; space switches a source. Wikipedia's language is the wiki language.", classes="hint")


def save_settings(screen: Screen) -> None:
    """Keep what Settings › Trends shows."""
    app = screen.app
    geo = screen.query_one("#trends-geo", Input).value
    mastodon = screen.query_one("#trends-mastodon", Input).value
    if geo.strip() and not trends.parse_geo(geo):
        app.notify(f"Not a country code: {geo}", severity="error")
        return
    if mastodon.strip() and not social.normalise_host(mastodon):
        app.notify(f"Not an instance: {mastodon}", severity="error")
        return
    off = {source for source in trends.NAMES if not screen.query_one(f"#trends-src-{source}", Checkbox).value}
    trends.save(app.catalog.set_meta, geo, mastodon, off)  # type: ignore[attr-defined]
    trends.configure(app.catalog.get_meta)  # type: ignore[attr-defined]
    app.notify("Trends saved")


# -- the app's actions -------------------------------------------------------------


class TrendsActions:
    """Trends; mixed into the app class."""

    def action_trends(self) -> None:
        """What is hot now: Google Trends, Wikipedia, Mastodon, Bluesky and the headlines, merged."""
        trends.configure(self.catalog.get_meta)  # type: ignore[attr-defined]
        if isinstance(self.screen, TrendsScreen):  # type: ignore[attr-defined]
            return
        self.push_screen(TrendsScreen())  # type: ignore[attr-defined]

    def action_word_history(self, term: str = "") -> None:
        """A word over time: the selection or the word here, the highlighted topic, or one typed."""
        trends.configure(self.catalog.get_meta)  # type: ignore[attr-defined]
        screen = self.screen  # type: ignore[attr-defined]
        if not term:
            here = getattr(screen, "current_title", None) or getattr(screen, "_word_here", None)
            term = here() if callable(here) else ""
        self.push_screen(WordHistoryScreen(term))  # type: ignore[attr-defined]
