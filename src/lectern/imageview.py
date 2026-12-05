"""Seeing an image: a link to one opens it on the screen, as kitty draws it.

Elsewhere the picture is drawn in coloured half blocks.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from rich.segment import Segment
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Footer, Header, Static

from lectern import graphics, net, paths, pictures, remote

SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".tif", ".tiff")
MAX_BYTES = 40_000_000


def looks_like_image(value: str) -> bool:
    """A web address or a file whose name says it is an image."""
    value = value.strip()
    if not value:
        return False
    if value.startswith(("http://", "https://")):
        name = unquote(urlsplit(value).path)
    else:
        name = value
    return name.lower().endswith(SUFFIXES)


def local_file(value: str) -> Path | None:
    value = value.strip().removeprefix("file://")
    path = Path(unquote(value)).expanduser()
    return path if path.is_absolute() and path.is_file() else None


def fetch(url: str, tick=remote.no_tick) -> Path:
    """The image at ``url``, downloaded once into the data directory."""
    folder = paths.data_dir() / "images"
    suffix = next((s for s in SUFFIXES if unquote(urlsplit(url).path).lower().endswith(s)), "")
    target = folder / (hashlib.sha256(url.encode()).hexdigest()[:20] + suffix)
    if target.exists():
        return target
    with net.client() as http:
        response = remote.get(http, url, None, tick, remote.MAX_SEARCH_WAIT)
    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if not kind.startswith("image/"):
        raise ValueError(f"not an image ({kind or 'unknown type'})")
    if len(response.content) > MAX_BYTES:
        raise ValueError("the image is too large")
    if not suffix:
        suffix = "." + (re.sub(r"[^a-z0-9]", "", kind.split("/", 1)[1].split("+")[0]) or "img")
        target = target.with_suffix(suffix)
    folder.mkdir(parents=True, exist_ok=True)
    return net.write_atomic(target, response.content)


def is_image_response(url: str) -> bool:
    """Whether a web address without an image name serves an image."""
    try:
        with net.client() as http:
            response = http.head(url, follow_redirects=True, timeout=8)
            kind = response.headers.get("content-type", "") if response.status_code < 400 else ""
            if not kind:  # some servers answer only GET: read the headers, not the body
                with http.stream("GET", url, follow_redirects=True, timeout=8) as streamed:
                    kind = streamed.headers.get("content-type", "")
    except Exception:  # noqa: BLE001 - then it is not one we can show
        return False
    return kind.lower().startswith("image/")


class Picture(Widget):
    """An image fitted to the widget: kitty's placeholders, or half blocks."""

    DEFAULT_CSS = "Picture { width: 1fr; height: 1fr; }"

    def __init__(self, path: Path | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.path = path
        self._rows: list[list[Segment]] = []
        self._picture: graphics.Picture | None = None

    def show(self, path: Path) -> None:
        self.path = path
        self._layout()

    def on_resize(self) -> None:
        self._layout()

    def _layout(self) -> None:
        if self.path is None or self.size.width < 2 or self.size.height < 2:
            return
        columns, rows = self.size.width, self.size.height
        try:
            if graphics.supported():
                cell = graphics.cell_size(self.app.size.width, self.app.size.height)
                picture = pictures.picture(self.path, cell, columns, rows)
                send = getattr(self.app, "send_pictures", None)
                if send:
                    send([picture])
                self._picture, self._rows = picture, []
            else:
                self._picture, self._rows = None, pictures.half_blocks(self.path, columns, rows)
        except ValueError as exc:
            self._picture, self._rows = None, [[Segment(str(exc))]]
        self.refresh()

    def render_line(self, y: int) -> Strip:
        width = self.size.width
        base = self.rich_style
        if self._picture is not None:
            if y >= self._picture.rows:
                return Strip.blank(width, base)
            pad = max(0, (width - self._picture.columns) // 2)
            return Strip([Segment(" " * pad, base), *self._picture.row(y, base)]).adjust_cell_length(width, base)
        if y >= len(self._rows):
            return Strip.blank(width, base)
        pad = max(0, (width - sum(len(s.text) for s in self._rows[y])) // 2)
        return Strip([Segment(" " * pad, base), *self._rows[y]]).adjust_cell_length(width, base)


class ImageScreen(Screen):
    """One image over the whole screen."""

    BINDINGS = [
        Binding("escape,q", "app.pop_screen", "Back"),
        Binding("o", "browser", "Open in the browser"),
        Binding("y", "copy", "Copy address"),
    ]
    DEFAULT_CSS = """
    ImageScreen #image-note { height: 1; color: $text-muted; padding: 0 1; }
    """

    def __init__(self, location: str) -> None:
        super().__init__()
        self.location = location
        self.title = "🖼 " + (unquote(urlsplit(location).path).rsplit("/", 1)[-1] or location)[:80]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Picture(id="image")
        yield Static("⏳ loading…", id="image-note", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        path = local_file(self.location)
        if path is not None:
            self._loaded(path)
        else:
            self.load()

    @work(thread=True, exclusive=True)
    def load(self) -> None:
        try:
            path = fetch(self.location)
        except Exception as exc:  # noqa: BLE001 - shown on the screen
            self.app.call_from_thread(self._failed, net.describe(exc) if not isinstance(exc, ValueError) else str(exc))
            return
        self.app.call_from_thread(self._loaded, path)

    def _loaded(self, path: Path) -> None:
        self.query_one(Picture).show(path)
        try:
            with pictures.load(path, 4000) as image:
                size = f"{image.width}×{image.height}"
        except (ValueError, AttributeError):
            size = ""
        note = "" if graphics.supported() else " · drawn in characters (kitty shows the picture itself)"
        self.query_one("#image-note", Static).update(Text(f"{size}{note} · o browser · y copy address · esc back"))

    def _failed(self, why: str) -> None:
        self.query_one("#image-note", Static).update(Text(f"✗ could not show the image: {why}"))

    def action_browser(self) -> None:
        from lectern import notes

        target = self.location if "://" in self.location else Path(self.location).expanduser().as_uri()
        try:
            notes.open_url(target)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(f"Could not open it: {exc}", severity="error")

    def action_copy(self) -> None:
        self.app.copy_to_clipboard(self.location)
        self.app.notify("📋 address copied", timeout=1.5)
