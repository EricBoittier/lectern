"""A picker of vault notes that can also hand the note to Obsidian."""

from __future__ import annotations

from textual.binding import Binding
from textual.widgets import OptionList

from lectern.picker import PickerScreen


class VaultPicker(PickerScreen):
    """Like any picker; ``ctrl+o`` returns ``("obsidian", value)`` instead of the value."""

    BINDINGS = [Binding("ctrl+o", "obsidian", "Open in Obsidian", priority=True)]

    def action_obsidian(self) -> None:
        index = self.query_one(OptionList).highlighted
        if index is not None and index < len(self.items):
            self.dismiss(("obsidian", self.items[index].value))
