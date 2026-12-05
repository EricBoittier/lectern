"""The tab bar of sources: every tab in view, the current one marked.

Which tabs are shown, and in what order, is a setting (Settings › Tabs),
kept in the catalogue's meta table as ``tabs``: the sources in order, those
hidden marked with a leading ``-`` ("library arxiv … -wikisource").
"""

from __future__ import annotations

from typing import Callable

from textual import events
from textual.widgets import Tabs

# Shorter names, used when the full ones do not fit.
SHORT = {
    "gutenberg": "Gutenberg", "wikipedia": "Wiki", "wikisource": "WSrc", "wikibooks": "WBooks", "archive": "Archive",
    "arxiv": "arXiv", "epmc": "PMC", "hn": "HN", "github": "GitHub", "hf": "HF", "feeds": "Feeds", "docs": "Docs",
    "mail": "Mail", "library": "Library", "websearch": "Web", "browser": "Browser",
}
TAB_PADDING = 2  # a space each side

META_KEY = "tabs"
LAST_KEY = "last_tab"  # the tab in front when the app last ended
# The tabs shown, in order, until the reader chooses otherwise; Mail only once an account exists.
DEFAULT_ORDER = ("library", "arxiv", "hf", "github", "docs", "wikipedia", "websearch", "feeds", "hn", "mail")
# Shown only when switched on in Settings › Tabs.
DEFAULT_HIDDEN = ("gutenberg", "wikisource", "wikibooks", "archive", "epmc", "browser")  # browser: space o b
# Names in the tab bar that differ from the source's own.
LABELS = {"wikipedia": "Wiki", "websearch": "Web"}


def label(source: str) -> str:
    from lectern import sources

    return LABELS.get(source, sources.NAMES.get(source, source))
NEEDS_ACCOUNT = "mail"


def layout(get_meta: Callable[[str, str], str]) -> list[tuple[str, bool]]:
    """Every source in tab order, and whether its tab is shown."""
    from lectern import sources

    out: list[tuple[str, bool]] = []
    for word in get_meta(META_KEY, "").split():
        source = word.lstrip("-")
        if source in sources.SEARCHABLE and source not in (s for s, _ in out):
            out.append((source, not word.startswith("-")))
    seen = {source for source, _ in out}
    for source in (*DEFAULT_ORDER, *DEFAULT_HIDDEN, *sources.SEARCHABLE):  # sources new since it was saved
        if source not in seen:
            seen.add(source)
            out.append((source, source not in DEFAULT_HIDDEN))  # a source new to the app is shown, last
    return out


def save_layout(set_meta: Callable[[str, str], None], tabs: list[tuple[str, bool]]) -> None:
    set_meta(META_KEY, " ".join(source if shown else f"-{source}" for source, shown in tabs))


def visible(get_meta: Callable[[str, str], str], has_mail: bool) -> list[str]:
    """The tabs in the bar, in order: those shown, Mail only with an account."""
    out = [source for source, shown in layout(get_meta) if shown and (source != NEEDS_ACCOUNT or has_mail)]
    return out or ["library"]  # never no tab at all


def start_tab(get_meta: Callable[[str, str], str], shown: list[str]) -> str:
    """The tab to start on: the last one, if it is still shown, else the first."""
    last = get_meta(LAST_KEY, "")
    return last if last in shown else (shown[0] if shown else "gutenberg")


class SourceTabs(Tabs):
    """Tabs that shorten their labels rather than scroll out of sight."""

    DEFAULT_CSS = """
    SourceTabs { height: 2; }
    SourceTabs Tab { padding: 0 1; }
    SourceTabs Tab:hover { text-style: underline; }
    """

    def on_mount(self) -> None:
        self._full: dict[str, str] = {}
        self.call_after_refresh(self.fit)

    def on_resize(self, event: events.Resize) -> None:
        self.fit()

    def labels(self, width: int) -> dict[str, str]:
        """The label of each tab for a width: full names if they all fit."""
        full = {tab.id: self._full.get(tab.id) or tab.label_text for tab in self.query("Tab") if tab.id}
        self._full = full
        labels = dict(full)
        # shorten the names that gain most first, until all fit
        for tab_id in sorted(full, key=lambda t: len(SHORT.get(t, full[t])) - len(full[t])):
            if sum(len(name) + TAB_PADDING for name in labels.values()) <= width:
                break
            labels[tab_id] = SHORT.get(tab_id, full[tab_id])
        # the number keys of the first nine, when there is room for them
        numbered = {tab_id: f"{index} {label}" if index <= 9 else label for index, (tab_id, label) in enumerate(labels.items(), 1)}
        if sum(len(name) + TAB_PADDING for name in numbered.values()) <= width:
            return numbered
        return labels

    def fit(self) -> None:
        if not self.is_mounted or not self.size.width:
            return
        changed = False
        for tab_id, label in self.labels(self.size.width).items():
            tab = self.query_one(f"#{tab_id}")
            if tab.label_text != label:
                tab.label = label
                number = list(self._full).index(tab_id) + 1
                tab.tooltip = self._full[tab_id] + (f" · key {number} in the list" if number <= 9 else "")
                changed = True
        if changed:  # the underline follows the tab's new width
            self.call_after_refresh(self._highlight_active, False)
