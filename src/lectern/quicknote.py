"""A popup for a fleeting note, written to the daily note or the inbox."""

from __future__ import annotations

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Label, Static, TextArea


class NoteArea(TextArea):
    """``enter`` sends the note; ``shift+enter``, ``alt+enter`` or ``ctrl+j`` start a new line."""

    class Send(Message):
        pass

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Send())
            return
        if event.key in ("shift+enter", "alt+enter", "ctrl+j"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        await super()._on_key(event)


class QuickNoteScreen(ModalScreen["tuple[str, bool] | None"]):
    """Returns the words and whether they go to the inbox, or None."""

    BINDINGS = [
        Binding("escape", "dismiss(None)", "Cancel"),
        Binding("ctrl+t", "toggle_target", "Daily note / inbox", priority=True),
        Binding("ctrl+s", "send", "Save", priority=True),
    ]

    DEFAULT_CSS = """
    QuickNoteScreen { align: center middle; }
    QuickNoteScreen > Vertical {
        width: 80; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 0 1;
    }
    QuickNoteScreen NoteArea { height: auto; min-height: 3; max-height: 12; }
    QuickNoteScreen .hint { color: $text-muted; }
    """

    def __init__(self, inbox: bool = False, where: str = "") -> None:
        super().__init__()
        self.inbox = inbox
        self.where = where  # the text the note is written in, if any

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self._heading(), id="quick-heading")
            yield NoteArea(id="quick-note", soft_wrap=True, show_line_numbers=False)
            yield Static(
                "enter saves · shift+enter, alt+enter or ctrl+j new line · ctrl+t daily note/inbox · esc cancel",
                classes="hint", markup=False,
            )

    def _heading(self) -> str:
        target = "the inbox" if self.inbox else "today's daily note"
        return f"Quick note to {target}" + (f" · linked to {self.where}" if self.where else "")

    def on_mount(self) -> None:
        self.query_one(NoteArea).focus()

    def action_toggle_target(self) -> None:
        self.inbox = not self.inbox
        self.query_one("#quick-heading", Label).update(self._heading())

    def on_note_area_send(self, event: NoteArea.Send) -> None:
        event.stop()
        self.action_send()

    def action_send(self) -> None:
        words = self.query_one(NoteArea).text.strip()
        self.dismiss((words, self.inbox) if words else None)
