"""The strip of open tabs at the top of a text, a note, a chat, a project or the calendar.

One row: 🏠 (the lists), then the tabs, pinned first, grouped by rabbit hole;
the tab in front highlighted, those not loaded yet in italics. A click shows
a tab. The tabs themselves are kept by the app (see ``lectern.workspace``);
the strip only draws them.
"""

from __future__ import annotations

from rich.text import Text
from textual import events
from textual.widget import Widget

from lectern import workspace


class DocTabs(Widget):
    SCOPED_CSS = False
    DEFAULT_CSS = """
    DocTabs { height: 1; width: 100%; background: $panel; color: $text; }
    LecternApp.zen DocTabs { display: none; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._spans: list[tuple[int, int, str]] = []

    def render(self) -> Text:
        app = self.app
        ws = getattr(app, "workspace", None)
        if ws is None:
            return Text("")
        line, self._spans = workspace.strip(ws.tabs, ws.active, self.size.width or app.size.width)
        return line

    def target_at(self, x: int) -> str | None:
        return next((target for start, end, target in self._spans if start <= x < end), None)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        target = self.target_at(event.x)
        app = self.app
        if target == "home":
            app.action_tab_home()  # type: ignore[attr-defined]
        elif target:
            tab = app.workspace.by_key(target)  # type: ignore[attr-defined]
            if tab is not None:
                app.show_tab(tab)  # type: ignore[attr-defined]
