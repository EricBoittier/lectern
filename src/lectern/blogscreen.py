"""The blog from inside the app: posts, adding to them, and the export; mixed into the app class.

Under space n b: a new post, the posts, back to the current post; quote the
paragraph (or the selection, or the highlight at the top of the page) with
where it is from, insert the highlighted image of the Images tab, an audio or
video file or address, or a link to the open text; preview the post, export
the site, open it in the browser, and the blog's settings.

The current post is the one last opened from here, or the one the notebook's
editor shows if it is a post.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Checkbox, Input, Label, Static

from lectern import blog, net, notebook


class BlogSettingsScreen(ModalScreen[bool]):
    """The blog's settings: enter in a field saves, esc closes."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "dismiss(False)", "Close")]

    DEFAULT_CSS = """
    BlogSettingsScreen { align: center middle; }
    BlogSettingsScreen > Vertical {
        width: 90; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
        border-title-color: $accent; border-title-style: bold;
    }
    BlogSettingsScreen .hint { color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        current = blog.settings(self.app.catalog.get_meta)  # type: ignore[attr-defined]
        with Vertical() as box:
            box.border_title = "Blog settings"
            yield Label("Site title")
            yield Input(current.title, id="blog-title")
            yield Label("Author (shown in the footer and the feed; may stay empty)")
            yield Input(current.author, id="blog-author")
            yield Label("Base URL where the site is published (for the feed; may stay empty)")
            yield Input(current.base_url, placeholder="https://example.org/blog/", id="blog-base-url")
            yield Label("Folder the site is exported to")
            yield Input(current.output, placeholder=str(blog.Settings().output_dir), id="blog-output")
            yield Checkbox("Download remote images into the site", current.download_remote, id="blog-download")
            yield Checkbox("Videos as links instead of embedded players", current.link_cards, id="blog-link-cards")
            yield Static("enter in a field saves · esc closes", classes="hint")

    def on_mount(self) -> None:
        self.query_one("#blog-title", Input).focus()

    def _save(self) -> None:
        value = blog.Settings(
            title=self.query_one("#blog-title", Input).value,
            author=self.query_one("#blog-author", Input).value,
            base_url=self.query_one("#blog-base-url", Input).value,
            output=self.query_one("#blog-output", Input).value,
            download_remote=self.query_one("#blog-download", Checkbox).value,
            link_cards=self.query_one("#blog-link-cards", Checkbox).value,
        )
        blog.save_settings(self.app.catalog.set_meta, value)  # type: ignore[attr-defined]

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._save()
        self.app.notify("Blog settings saved")
        self.dismiss(True)

    @on(Checkbox.Changed)
    def _on_checkbox(self, event: Checkbox.Changed) -> None:
        event.stop()
        self._save()


class MediaScreen(ModalScreen[tuple[str, str] | None]):
    """Asks for a media file or address and its caption."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "dismiss(None)", "Cancel")]

    DEFAULT_CSS = """
    MediaScreen { align: center middle; }
    MediaScreen > Vertical {
        width: 90; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    MediaScreen .hint { color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Audio or video: a file, or an address (YouTube, Vimeo, PeerTube, a .mp3 …)")
            yield Input(placeholder="~/Music/talk.mp3 or https://…", id="media-source")
            yield Label("Caption (optional)")
            yield Input(id="media-caption")
            yield Static("enter in the caption inserts · esc cancels", classes="hint")

    @on(Input.Submitted, "#media-source")
    def _on_source(self, event: Input.Submitted) -> None:
        event.stop()
        self.query_one("#media-caption", Input).focus()

    @on(Input.Submitted, "#media-caption")
    def _on_caption(self, event: Input.Submitted) -> None:
        event.stop()
        source = self.query_one("#media-source", Input).value.strip()
        self.dismiss((source, event.value.strip()) if source else None)


def _authors(names: tuple[str, ...]) -> str:
    """Catalogue names ("Family, Given") as they are written."""
    shown = [" ".join(reversed([part.strip() for part in name.split(",", 1)])) if "," in name else name for name in names]
    if len(shown) > 3:
        return f"{shown[0]} et al."
    return " and ".join(shown)


class BlogActions:
    """The blog's actions; mixed into the app class."""

    _blog_pending: Callable[[Path], None] | None = None  # waiting for a post to go to

    # -- where posts are -------------------------------------------------------

    def _blog_folder(self) -> Path | None:
        vault = self.notes.vault  # type: ignore[attr-defined]
        try:
            return blog.directory(vault if vault is not None and vault.is_dir() else None)
        except OSError as exc:
            self.notify(f"Could not use the blog folder: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
            return None

    def _blog_settings(self) -> blog.Settings:
        return blog.settings(self.catalog.get_meta)  # type: ignore[attr-defined]

    def blog_current(self) -> Path | None:
        """The post the editor shows, else the one last opened from the blog's menu."""
        folder = self._blog_folder()
        if folder is None:
            return None
        screen = self._notebook_screen()  # type: ignore[attr-defined]
        if screen is not None and blog.is_post(folder, screen.path) and screen.path.exists():
            return screen.path
        last = self.catalog.get_meta(blog.LAST_POST_KEY, "")  # type: ignore[attr-defined]
        path = Path(last) if last else None
        return path if path is not None and path.exists() and blog.is_post(folder, path) else None

    def _blog_remember(self, path: Path) -> None:
        self.catalog.set_meta(blog.LAST_POST_KEY, str(path))  # type: ignore[attr-defined]

    def _blog_open(self, path: Path) -> None:
        """A post in the editor, without changing where the notebook's quotes go."""
        self._blog_remember(path)
        before = self.notebook_path  # type: ignore[attr-defined]
        self.open_notebook(path)  # type: ignore[attr-defined]
        if before is not None:
            self.notebook_path = before

    # -- posts -----------------------------------------------------------------

    def action_blog_new(self) -> None:
        from lectern.app import OpenScreen

        def made(title: str | None) -> None:
            folder = self._blog_folder()
            if not title or folder is None:
                return
            try:
                path = blog.create(folder, title)
            except OSError as exc:
                self.notify(f"Could not make the post: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
                return
            self._blog_open(path)

        self.push_screen(OpenScreen("Title of the new post", "A title"), made)  # type: ignore[attr-defined]

    def action_blog_pick(self, then: Callable[[Path], None] | None = None) -> None:
        """Choose a post, or name a new one; ``then`` gets it instead of the editor."""
        from lectern.picker import Item, PickerScreen, fuzzy

        folder = self._blog_folder()
        if folder is None:
            return
        found = blog.posts(folder, drafts=True)
        items = [
            Item(
                Text.assemble(post.title, (f"  {post.date.date().isoformat()}", "dim"), ("  draft" if post.draft else "", "yellow")),
                f"{post.title} {' '.join(post.tags)}", post.path,
            )
            for post in found
        ]

        def find(prompt: str, tick) -> list:
            shown = fuzzy(items)(prompt, tick)
            title = prompt.strip()
            if title and not any(post.title.lower() == title.lower() for post in found):
                shown.append(Item(Text.assemble(("+ new post: ", "bold"), title), title, ("new", title)))
            return shown

        def show(value) -> Text:
            if isinstance(value, tuple):
                return Text(f"A new post “{value[1]}” (a draft until its frontmatter says draft: false)", style="dim")
            try:
                return Text(value.read_text(encoding="utf-8")[:20_000])
            except OSError as exc:
                return Text(str(exc))

        def chosen(value) -> None:
            if value is None:
                return
            try:
                path = blog.create(folder, value[1]) if isinstance(value, tuple) else value
            except OSError as exc:
                self.notify(f"Could not make the post: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
                return
            if then is None:
                self._blog_open(path)
            else:
                self._blog_remember(path)
                then(path)

        title = f"Blog posts · {folder}" if then is None else "The post this goes to (or a title for a new one)"
        self.push_screen(PickerScreen(title, find, show, hint="a post, or a title for a new one"), chosen)  # type: ignore[attr-defined]

    def action_blog_post(self) -> None:
        """Back to the current post, else choose one."""
        path = self.blog_current()
        if path is None:
            self.action_blog_pick()
        else:
            self._blog_open(path)

    # -- adding to the post ----------------------------------------------------

    def _blog_add(self, lines: list[str] | Callable[[Path], list[str]], what: str) -> None:
        """Append to the current post (asking for one if there is none yet)."""

        def add(path: Path) -> None:
            from lectern import editor

            body = lines(path) if callable(lines) else lines
            screen = self._notebook_screen()  # type: ignore[attr-defined]
            try:
                if not (screen and screen.terminal.running and screen.path == path and editor.append_lines(screen.server, path, body)):
                    notebook.append(path, body)
            except OSError as exc:
                self.notify(f"Could not add to the post: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
                return
            self.notify(f"{what} → “{path.stem}”")  # type: ignore[attr-defined]

        path = self.blog_current()
        if path is None:
            self.notify("Choose the post this goes to (or name a new one)")  # type: ignore[attr-defined]
            self.action_blog_pick(then=add)
        else:
            add(path)

    def _blog_reader(self):
        """The reader screen, if a text is open."""
        screen = self.screen  # type: ignore[attr-defined]
        if getattr(screen, "loaded", False) and getattr(screen, "view", None) is not None and getattr(screen, "book", None):
            return screen
        return None

    def action_blog_quote(self) -> None:
        """The selection, else the highlight at the top of the page, else its paragraph, with where it is from."""
        from lectern import citation
        from lectern.annotations import span_text

        screen = self._blog_reader()
        if screen is None or not screen.view.paras:
            self.notify("Open a text to quote from")  # type: ignore[attr-defined]
            return
        view = screen.view
        paragraph = view.top_paragraph
        if view.anchor and view.selection:
            start, end = view.selection
            quote = span_text(view.paras, start, end)
            paragraph = start[0]
            view.stop_selecting()
        else:
            here = [item for item in getattr(screen, "highlights", []) if item.paragraph == paragraph and item.quote.strip()]
            quote = here[0].quote if here else view.paras[paragraph]
        if not quote.strip():
            return
        book = screen.book
        reference = citation.from_book(book)
        url = reference.url or book.url or (f"https://doi.org/{reference.doi}" if reference.doi else "")
        lines = blog.quote_lines(quote, book.short_title, url, _authors(reference.authors), f"¶{paragraph + 1}")
        self._blog_add(lines, "❝ quoted")

    def action_blog_link(self) -> None:
        """A link to the open text (or the one highlighted in a list)."""
        from lectern import citation

        screen = self._blog_reader()
        book = screen.book if screen is not None else None
        if book is None:
            current = getattr(self.screen, "current_book", None)  # type: ignore[attr-defined]
            book = current() if callable(current) else None
        if book is None:
            self.notify("Open or highlight a text to link to")  # type: ignore[attr-defined]
            return
        reference = citation.from_book(book)
        self._blog_add(blog.link_lines(book.short_title, reference.url or book.url, _authors(reference.authors)), "🔗 linked")

    def action_blog_image(self) -> None:
        """The highlighted image, saved into the blog's media folder, with its alt text and credit."""
        from lectern import images

        result = self.current_image()  # type: ignore[attr-defined]
        folder = self._blog_folder()
        if result is None:
            self.notify("No image here: highlight one in the 🖼 Images tab")  # type: ignore[attr-defined]
            return
        if folder is None:
            return

        def run() -> None:
            try:
                with self.activities.run(f"Saving “{result.title}”"):  # type: ignore[attr-defined]
                    saved = images.save(result, folder / blog.MEDIA)
            except Exception as exc:  # noqa: BLE001 - told to the reader
                why = str(exc) if isinstance(exc, ValueError) else net.describe(exc)
                self.call_from_thread(self.notify, f"Could not save the image: {why}", severity="error", timeout=8)  # type: ignore[attr-defined]
                return

            def lines(post: Path) -> list[str]:
                return blog.image_lines(Path(os.path.relpath(saved, post.parent)).as_posix(), result.title, images.attribution(result))

            self.call_from_thread(self._blog_add, lines, "🖼 inserted")  # type: ignore[attr-defined]

        self.run_worker(run, thread=True, group="blog-image", exclusive=False)  # type: ignore[attr-defined]

    def action_blog_media(self) -> None:
        """Audio or video: a file (copied into the blog's media folder) or an address."""
        folder = self._blog_folder()
        if folder is None:
            return

        def given(answer: tuple[str, str] | None) -> None:
            if not answer:
                return
            source, caption = answer
            if blog.media_kind(source) == "link" and "://" not in source and not Path(source).expanduser().is_file():
                self.notify(f"No such file: {source}", severity="error")  # type: ignore[attr-defined]
                return
            if "://" in source:
                self._blog_add(blog.media_lines(source, caption), "▶ embedded")
                return
            self._blog_copy_media(folder, Path(source).expanduser(), caption)

        self.push_screen(MediaScreen(), given)  # type: ignore[attr-defined]

    def _blog_copy_media(self, folder: Path, source: Path, caption: str) -> None:
        def run() -> None:
            target = source
            if not source.resolve().is_relative_to(folder.resolve()):
                target = folder / blog.MEDIA / source.name
                try:
                    with self.activities.run(f"Copying {source.name}"):  # type: ignore[attr-defined]
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if not (target.exists() and target.stat().st_size == source.stat().st_size):
                            shutil.copy2(source, target)
                except OSError as exc:
                    self.call_from_thread(self.notify, f"Could not copy it: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
                    return

            def lines(post: Path) -> list[str]:
                return blog.media_lines(Path(os.path.relpath(target, post.parent)).as_posix(), caption)

            self.call_from_thread(self._blog_add, lines, "▶ inserted")  # type: ignore[attr-defined]

        self.run_worker(run, thread=True, group="blog-media", exclusive=False)  # type: ignore[attr-defined]

    # -- the site --------------------------------------------------------------

    def _blog_site(self, job: Callable[[Path, blog.Settings, Path | None], Path | None], doing: str) -> None:
        """Run an export job in a thread; open the page it returns in the browser."""
        from lectern import notes

        folder = self._blog_folder()
        if folder is None:
            return
        config = self._blog_settings()
        vault = self.notes.vault  # type: ignore[attr-defined]
        vault = vault if vault is not None and vault.is_dir() else None

        def run() -> None:
            try:
                with self.activities.run(doing):  # type: ignore[attr-defined]
                    page = job(folder, config, vault)
                if page is not None:
                    notes.open_url(page.as_uri())
            except Exception as exc:  # noqa: BLE001 - told to the reader
                why = str(exc) if isinstance(exc, (ValueError, OSError)) else net.describe(exc)
                self.call_from_thread(self.notify, f"Blog: {why}", severity="error", timeout=10)  # type: ignore[attr-defined]

        self.run_worker(run, thread=True, group="blog-site", exclusive=True)  # type: ignore[attr-defined]

    def action_blog_export(self) -> None:
        def job(folder: Path, config: blog.Settings, vault: Path | None) -> None:
            report = blog.export(folder, config, vault)
            self.call_from_thread(self.notify, f"Blog exported to {report.out}: {report.describe()}", timeout=8)  # type: ignore[attr-defined]

        self._blog_site(job, "Exporting the blog")

    def action_blog_open_site(self) -> None:
        def job(folder: Path, config: blog.Settings, vault: Path | None) -> Path:
            index = config.output_dir / "index.html"
            if not index.exists():
                blog.export(folder, config, vault)
            return index

        self._blog_site(job, "Opening the blog")

    def action_blog_preview(self) -> None:
        path = self.blog_current()
        if path is None:
            self.notify("No post yet: space n b n starts one, space n b l lists them")  # type: ignore[attr-defined]
            return
        self._blog_site(lambda folder, config, vault: blog.preview(folder, path, config, vault), f"Previewing “{path.stem}”")

    def action_blog_settings(self) -> None:
        self.push_screen(BlogSettingsScreen())  # type: ignore[attr-defined]
