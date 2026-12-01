"""The panel beside the text that lists highlights and edits notes."""

from __future__ import annotations

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import OptionList, Static, TextArea
from textual.widgets.option_list import Option

from gutenberg_tui.annotations import Annotation
from gutenberg_tui.bookview import HIGHLIGHT_STYLES


class NoteEditor(TextArea):
    BINDINGS = [
        Binding("ctrl+s", "save", "Save note", priority=True),
        Binding("escape", "save", "Save note", priority=True),
        Binding("ctrl+g", "cancel", "Cancel", priority=True),
    ]

    class Done(Message):
        def __init__(self, save: bool) -> None:
            super().__init__()
            self.save = save

    def action_save(self) -> None:
        self.post_message(self.Done(True))

    def action_cancel(self) -> None:
        self.post_message(self.Done(False))


class NotesPanel(Vertical):
    BINDINGS = [
        Binding("escape,q", "leave", "To the text"),
        Binding("e", "edit", "Edit note"),
        Binding("d", "delete", "Delete"),
        Binding("x", "recolour", "Colour"),
    ]

    DEFAULT_CSS = """
    NotesPanel { width: 44; max-width: 50%; border-left: solid $primary; padding: 0 1; display: none; }
    NotesPanel.visible { display: block; }
    NotesPanel #notes-title { text-style: bold; }
    NotesPanel OptionList { height: 1fr; border: none; padding: 0; }
    NotesPanel NoteEditor { height: 12; display: none; }
    NotesPanel NoteEditor.visible { display: block; }
    NotesPanel #notes-hint { color: $text-muted; }
    """

    class Jump(Message):
        def __init__(self, item: Annotation) -> None:
            super().__init__()
            self.item = item

    class NoteChanged(Message):
        def __init__(self, item: Annotation, note: str) -> None:
            super().__init__()
            self.item = item
            self.note = note

    class DeleteRequested(Message):
        def __init__(self, item: Annotation) -> None:
            super().__init__()
            self.item = item

    class RecolourRequested(DeleteRequested):
        pass

    class Left(Message):
        pass

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.items: list[Annotation] = []
        self.editing: Annotation | None = None
        self._deleting: int | None = None

    def compose(self) -> ComposeResult:
        yield Static("Notes", id="notes-title")
        yield OptionList(id="notes")
        yield NoteEditor(id="note-editor", soft_wrap=True)
        yield Static("", id="notes-hint")

    @property
    def shown(self) -> bool:
        return self.has_class("visible")

    def show(self, focus: bool = True) -> None:
        self.add_class("visible")
        self._hint()
        if focus:
            self.query_one(OptionList).focus()

    def hide(self) -> None:
        self.remove_class("visible")

    def set_items(self, items: list[Annotation], lost: set[int] = frozenset(), select: int | None = None) -> None:  # type: ignore[assignment]
        options = self.query_one(OptionList)
        current = self.current
        wanted = select if select is not None else (current.id if current else None)
        self.items = items
        options.clear_options()
        for item in items:
            line = Text("  ", style=HIGHLIGHT_STYLES.get(item.colour, "") if item.quote else "")
            quote = " ".join(item.quote.split())
            line = Text.assemble(line, " ", (quote[:160] or f"note at ¶{item.paragraph + 1}", "" if quote else "italic"))
            if item.id in lost:
                line.append("  (no longer in the text)", style="dim red")
            if item.note:
                line.append("\n   " + " ".join(item.note.split())[:200], style="italic dim")
            options.add_option(Option(line, id=str(item.id)))
        if items:
            index = next((i for i, item in enumerate(items) if item.id == wanted), 0)
            options.highlighted = index
        self.query_one("#notes-title", Static).update(f"Notes ({len(items)})")
        self._hint()

    def _hint(self) -> None:
        if self.editing:
            hint = "esc or ctrl+s saves, ctrl+g cancels"
        elif self.items:
            hint = "enter goes to the passage"
        else:
            hint = "In the text: v selects a passage, c writes a note"
        self.query_one("#notes-hint", Static).update(hint)

    @property
    def current(self) -> Annotation | None:
        index = self.query_one(OptionList).highlighted
        return self.items[index] if index is not None and index < len(self.items) else None

    def edit(self, item: Annotation) -> None:
        """Start editing the note of an annotation."""
        self.show(focus=False)
        self.editing = item
        editor = self.query_one(NoteEditor)
        editor.load_text(item.note)
        editor.add_class("visible")
        editor.move_cursor(editor.document.end)
        editor.focus()
        self._hint()

    @on(NoteEditor.Done)
    def _on_done(self, event: NoteEditor.Done) -> None:
        event.stop()
        editor = self.query_one(NoteEditor)
        item, self.editing = self.editing, None
        editor.remove_class("visible")
        self.query_one(OptionList).focus()
        self._hint()
        if item and event.save:
            self.post_message(self.NoteChanged(item, editor.text))

    def unsaved(self) -> tuple[Annotation, str] | None:
        """The note being edited, if any."""
        return (self.editing, self.query_one(NoteEditor).text) if self.editing else None

    @on(OptionList.OptionSelected)
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if self.current:
            self.post_message(self.Jump(self.current))

    @on(OptionList.OptionHighlighted)
    def _on_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        if event.option.id != str(self._deleting):
            self._deleting = None

    def action_edit(self) -> None:
        if self.current:
            self.edit(self.current)

    def action_recolour(self) -> None:
        if self.current and self.current.quote:
            self.post_message(self.RecolourRequested(self.current))

    def action_delete(self) -> None:
        item = self.current
        if not item:
            return
        if item.note and self._deleting != item.id:
            self._deleting = item.id
            self.query_one("#notes-hint", Static).update("press d again to delete this note")
            return
        self._deleting = None
        self.post_message(self.DeleteRequested(item))

    def action_leave(self) -> None:
        self.post_message(self.Left())
