"""What can be done with an image of the Images tab; mixed into the app class.

In the grid and in the image viewer (and from the command palette, F1 and the
space menu), for the highlighted or shown image:

- ``image_save`` (w): download it into the vault's attachment folder
  (Obsidian's attachmentFolderPath, else <vault>/Attachments)
- ``image_insert`` (n): the same, then ``![[file]]`` and its attribution at
  the end of the notebook's note (through the running Neovim if it has the note open)
- ``image_copy_url`` (y), ``image_copy_attribution`` (Y)
- ``image_source_page`` (o): its page in the browser
- ``image_cite`` (c): a @misc entry in the notebook's references.bib
- ``image_settings``: Settings › Images (sources, 4chan boards, keys)
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from lectern import images, net, notebook
from lectern.images import ImageResult


class ImageActions:
    """Using images; mixed into the app class."""

    _pending_image: ImageResult | None = None  # waiting for a note to go to

    def current_image(self) -> ImageResult | None:
        """The image shown, or highlighted in the Images tab."""
        screen = self.screen  # type: ignore[attr-defined]
        result = getattr(screen, "result", None)
        if isinstance(result, ImageResult):
            return result
        current = getattr(screen, "current_book", None)
        return images.result_of(current()) if callable(current) else None

    def _image(self) -> ImageResult | None:
        result = self.current_image()
        if result is None:
            self.notify("No image here: highlight one in the 🖼 Images tab")  # type: ignore[attr-defined]
        return result

    def action_image_copy_url(self) -> None:
        result = self._image()
        if result:
            self.copy_to_clipboard(result.image_url or result.shown_url or result.page_url)  # type: ignore[attr-defined]
            self.notify("📋 image address copied", timeout=1.5)  # type: ignore[attr-defined]

    def action_image_copy_attribution(self) -> None:
        result = self._image()
        if result:
            self.copy_to_clipboard(images.attribution(result))  # type: ignore[attr-defined]
            self.notify("📋 attribution copied", timeout=1.5)  # type: ignore[attr-defined]

    def action_image_source_page(self) -> None:
        from lectern import notes

        result = self._image()
        if not result:
            return
        try:
            notes.open_url(result.page_url or result.image_url)
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Could not open it: {exc}", severity="error")  # type: ignore[attr-defined]

    def action_image_settings(self) -> None:
        self.action_settings("images")  # type: ignore[attr-defined]

    # -- into the vault and the notebook ---------------------------------------------

    def _attachments(self, note: Path | None = None) -> Path | None:
        """Where saved images go: the vault's attachment folder, or the notebook's own."""
        vault = self.notes.vault  # type: ignore[attr-defined]
        if vault is not None and vault.is_dir():
            return images.attachment_folder(vault, note)
        folder = self._notebook_folder()  # type: ignore[attr-defined]
        return folder / "Attachments" if folder is not None else None

    def action_image_save(self) -> None:
        result = self._image()
        if result is None:
            return
        folder = self._attachments(self.notebook_path)  # type: ignore[attr-defined]
        if folder is None:
            return
        if result.status != images.FREE:
            self.notify(f"{images.mark(result)[0]} {images.mark(result)[1]}: kept for your own use", severity="warning", timeout=6)  # type: ignore[attr-defined]
        self._save_image(result, folder, None)

    def action_image_insert(self) -> None:
        result = self._image()
        if result is None:
            return
        path = self.notebook_path  # type: ignore[attr-defined]
        if path is None or not path.exists():
            self._pending_image = result
            self.notify("Choose the note this image goes to (or name a new one)")  # type: ignore[attr-defined]
            self.action_notebook_pick()  # type: ignore[attr-defined]
            return
        folder = self._attachments(path)
        if folder is not None:
            self._save_image(result, folder, path)

    def insert_pending_image(self) -> bool:
        """After a note was chosen for an image: put it there."""
        result, self._pending_image = self._pending_image, None
        if result is None:
            return False
        path = self.notebook_path  # type: ignore[attr-defined]
        folder = self._attachments(path)
        if folder is not None and path is not None:
            self._save_image(result, folder, path)
        return True

    def _save_image(self, result: ImageResult, folder: Path, note: Path | None) -> None:
        def run() -> None:
            try:
                with self.activities.run(f"Saving “{result.title}”"):  # type: ignore[attr-defined]
                    saved = images.save(result, folder)
            except Exception as exc:  # noqa: BLE001 - told to the reader
                why = str(exc) if isinstance(exc, ValueError) else net.describe(exc)
                self.call_from_thread(self.notify, f"Could not save the image: {why}", severity="error", timeout=8)  # type: ignore[attr-defined]
                return
            self.call_from_thread(self._image_saved, result, saved, note)  # type: ignore[attr-defined]

        self.run_worker(run, thread=True, group="image-save", exclusive=False)  # type: ignore[attr-defined]

    def _image_saved(self, result: ImageResult, saved: Path, note: Path | None) -> None:
        vault = self.notes.vault  # type: ignore[attr-defined]
        shown = saved.relative_to(vault).as_posix() if vault is not None and saved.is_relative_to(vault) else str(saved)
        if note is None:
            self.notify(f"Saved to {shown}")  # type: ignore[attr-defined]
            return
        from lectern import editor

        lines = images.note_lines(result, saved.name)
        screen = self._notebook_screen()  # type: ignore[attr-defined]
        try:
            if not (screen and screen.terminal.running and screen.path == note and editor.append_lines(screen.server, note, lines)):
                notebook.append(note, lines)
        except OSError as exc:
            self.notify(f"Could not add the image: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
            return
        self.notify(f"🖼 into “{note.stem}” ({shown})")  # type: ignore[attr-defined]

    def action_image_cite(self) -> None:
        result = self._image()
        if result is None:
            return
        folder = self._notebook_folder()  # type: ignore[attr-defined]
        if folder is None:
            return
        try:
            key, new = notebook.add_reference(folder, images.reference(result, datetime.now(UTC).date().isoformat()))
        except OSError as exc:
            self.notify(f"Could not add the reference: {exc}", severity="error")  # type: ignore[attr-defined]
            return
        self.copy_to_clipboard(f"[@{key}]")  # type: ignore[attr-defined]
        self.notify(f"@{key} {'added to' if new else 'already in'} {notebook.BIB} (📋 [@{key}])")  # type: ignore[attr-defined]
