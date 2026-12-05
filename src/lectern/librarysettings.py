"""Choosing what the Library tab indexes: folders, Calibre, Zotero, the vault."""

from __future__ import annotations

import json
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Checkbox, Input, Label, Static

from lectern import calibre, holdings, zoterofiles
from lectern.catalog import Catalog

SEPARATOR = ";"


def parse_folders(value: str) -> list[str]:
    """Folders typed in one line, separated by semicolons."""
    return list(dict.fromkeys(part.strip() for part in value.split(SEPARATOR) if part.strip()))


def check_folders(folders: list[str]) -> list[str]:
    """Problems with the folders, for the user."""
    problems = []
    for folder in folders:
        path = Path(folder).expanduser()
        if not path.is_absolute():
            problems.append(f"{folder}: give the whole path, such as ~/Books")
        elif not path.is_dir():
            problems.append(f"{folder} is not a folder")
    return problems


def save(catalog: Catalog, folders: list[str], calibre_value: str, zotero_value: str, vault: bool) -> None:
    catalog.set_meta(holdings.FOLDERS_KEY, json.dumps(folders))
    catalog.set_meta(holdings.CALIBRE_KEY, calibre_value.strip())
    catalog.set_meta(holdings.ZOTERO_KEY, zotero_value.strip())
    catalog.set_meta(holdings.VAULT_KEY, "" if vault else holdings.OFF)
    holdings.invalidate()


def status(catalog: Catalog) -> str:
    """What is found and indexed, in a few lines."""
    settings = holdings.load_settings(catalog.get_meta)
    try:
        counts = holdings.default_index().count()
    except Exception:  # noqa: BLE001 - only a summary
        counts = {}
    lines = [
        f"Calibre: {settings.calibre or 'none found'}" + (f" — {counts['calibre']:,} books" if counts.get("calibre") else ""),
        f"Zotero: {settings.zotero or 'none found'}" + (f" — {counts['zotero']:,} items with files" if counts.get("zotero") else ""),
        f"Files in folders: {counts.get('file', 0):,} · notes in the vault: {counts.get('vault', 0):,}",
    ]
    if holdings.indexing():
        lines.append(f"Indexing… {holdings.progress():,} files looked at")
    report = holdings.last_report()
    if report and report.problems:
        lines.append("Last time: " + "; ".join(report.problems))
    return "\n".join(lines)


class LibrarySettings(Vertical):
    """The fields of the Library's settings; enter in one saves them all and indexes again.

    Used by the Settings screen's Library section and by ``LibrarySettingsScreen``.
    """

    DEFAULT_CSS = """
    LibrarySettings { height: auto; }
    LibrarySettings .hint { color: $text-muted; }
    """

    class Saved(Message):
        """The settings were saved."""

    def __init__(self, catalog: Catalog, **kwargs) -> None:
        super().__init__(**kwargs)
        self.catalog = catalog

    def compose(self) -> ComposeResult:
        get = self.catalog.get_meta
        suggested = holdings.suggested_folders()
        yield Label("Folders to index (PDF, EPUB, Markdown, text, HTML), separated by ;")
        yield Input(f"{SEPARATOR} ".join(holdings.folder_list(get)), placeholder="~/Books; ~/Documents/Papers", id="folders")
        if suggested:
            yield Static(f"Suggested: {f'{SEPARATOR} '.join(suggested)}", classes="hint")
        yield Label("Calibre library (empty: find it; off: leave it out)")
        yield Input(get(holdings.CALIBRE_KEY, ""), placeholder=str(calibre.find_library() or "~/Calibre Library"), id="calibre")
        yield Label("Zotero data directory (empty: ~/Zotero; off: leave it out)")
        yield Input(get(holdings.ZOTERO_KEY, ""), placeholder=str(zoterofiles.default_directory()), id="zotero")
        yield Checkbox("Notes of the Obsidian vault (Settings › Notes & vault)", get(holdings.VAULT_KEY, "") != holdings.OFF, id="library-vault")
        yield Static(status(self.catalog), classes="hint", id="library-status", markup=False)
        yield Static("enter in a field saves and indexes again", classes="hint")

    def on_mount(self) -> None:
        self.set_interval(1.0, self._update_status)

    def _update_status(self) -> None:
        self.query_one("#library-status", Static).update(status(self.catalog))

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        folders = parse_folders(self.query_one("#folders", Input).value)
        problems = check_folders(folders)
        calibre_value = self.query_one("#calibre", Input).value.strip()
        zotero_value = self.query_one("#zotero", Input).value.strip()
        if calibre_value not in ("", holdings.OFF) and calibre.find_library(calibre_value) is None:
            problems.append(f"{calibre_value} has no Calibre metadata.db")
        if zotero_value not in ("", holdings.OFF) and zoterofiles.find_directory(zotero_value) is None:
            problems.append(f"{zotero_value} has no zotero.sqlite")
        if problems:
            self.app.notify("\n".join(problems), severity="error", timeout=8)
            return
        save(self.catalog, folders, calibre_value, zotero_value, self.query_one("#library-vault", Checkbox).value)
        holdings.refresh_in_background(force=True)
        self.app.notify("Indexing your library in the background")
        self.post_message(self.Saved())


class LibrarySettingsScreen(ModalScreen[bool]):
    """The folders and libraries that the Library tab searches, on their own."""

    BINDINGS = [Binding("escape", "dismiss(False)", "Cancel")]

    DEFAULT_CSS = """
    LibrarySettingsScreen { align: center middle; }
    LibrarySettingsScreen > Vertical {
        width: 90; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    """

    def __init__(self, catalog: Catalog) -> None:
        super().__init__()
        self.catalog = catalog

    def compose(self) -> ComposeResult:
        with Vertical():
            yield LibrarySettings(self.catalog)

    @on(LibrarySettings.Saved)
    def _saved(self) -> None:
        self.dismiss(True)
