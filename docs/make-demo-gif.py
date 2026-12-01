"""Make docs/demo.gif: drive the app without a terminal and film it.

Usage: uv run python docs/make-demo-gif.py <data-dir>

The data directory needs a catalogue. Gutenberg book 1342 and the Wikipedia
article "Dirac equation" are downloaded into it if they are missing. Use a
directory of its own: its shelf, history and notes are reset.
"""

import asyncio
import io
import os
import sys
import tempfile
from pathlib import Path

DATA = Path(sys.argv[1])
os.environ.update(LECTERN_DATA=str(DATA), LECTERN_GRAPHICS="cells", KITTY_CONFIG_DIRECTORY="/nonexistent")

import resvg_py  # noqa: E402
from PIL import Image  # noqa: E402

from lectern import gutenberg, paths, sources, text  # noqa: E402
from lectern.app import LecternApp  # noqa: E402

OUT = Path(__file__).with_name("demo.gif")
WIDTH = 1000
FONT = os.environ.get("DEMO_FONT", "Menlo")

app = LecternApp(db_path=DATA / "catalog.db")
for table in ("annotations", "note_files", "history", "shelf"):
    app.conn.execute(f"DELETE FROM {table}")
app.conn.execute("DELETE FROM meta WHERE key LIKE 'background%' OR key IN ('preview', 'obsidian_vault')")
app.conn.execute("UPDATE meta SET value = datetime('now') || '+00:00' WHERE key = 'catalog_updated_at'")
app.conn.commit()
novel = app.catalog.get(1342)
article = sources.make_book("wikipedia", "en:Dirac equation", "Dirac equation", language="en", subjects="Relativistic quantum mechanical wave equation")
for book in (novel, article):
    if not paths.book_path(book.id).exists():
        sources.fetch(book, paths.book_path(book.id))

backdrop_file = Path(tempfile.mkdtemp()) / "dusk.png"
dusk = Image.new("RGB", (400, 260))
dusk.putdata([
    (int(40 + 190 * y / 260), int(30 + 90 * (y / 260) ** 2 + 25 * x / 400), int(110 + 60 * x / 400 - 70 * y / 260))
    for y in range(260) for x in range(400)
])
dusk.save(backdrop_file)

frames: list[tuple[Image.Image, int]] = []


def snap(seconds: float) -> None:
    svg = app.export_screenshot(title="lectern").replace("Fira Code", FONT).replace("<text ", '<text xml:space="preserve" ')
    png = bytes(resvg_py.svg_to_bytes(svg_string=svg, width=WIDTH, monospace_family=FONT, font_family=FONT))
    frames.append((Image.open(io.BytesIO(png)).convert("RGB"), int(seconds * 1000)))


async def film() -> None:
    async with app.run_test(size=(124, 32)) as pilot:
        app.theme = "tokyo-night"

        async def keys(*names: str, hold: float = 0.6, wait: float = 0.3) -> None:
            await pilot.press(*names)
            await pilot.pause(wait)
            snap(hold)

        async def typed(content: str) -> None:
            for index, char in enumerate(content):
                await pilot.press({" ": "space", ":": "colon", ".": "full_stop"}.get(char, char))
                await pilot.pause(0.06)
                if index % 3 == 2:
                    snap(0.15)
            await pilot.pause(0.4)
            snap(0.8)

        await pilot.pause(0.6)
        snap(1.0)
        await typed("author:austen era:1800..1820")
        await keys("down", hold=0.4)
        rows = [book.id for book in app.screen.query_one("BookList").books]
        app.screen.query_one("BookList").highlighted = rows.index(1342)
        await pilot.pause(0.4)
        snap(1.6)
        app.open_book(novel, 139)
        await pilot.pause(1.2)
        snap(1.2)
        await keys("v", hold=0.9)
        await keys("enter", hold=1.0)
        await keys("v", "j", "j", "j", hold=0.5)
        await keys("3", hold=0.9)
        await keys("v", "c", hold=0.7)
        await typed("a neighbourly theory of property")
        await keys("escape", hold=1.6)
        await keys("escape", hold=0.4)
        await keys("space", hold=1.3)
        await keys("f", hold=1.1)
        await keys("g", hold=0.5)
        await typed("single man")
        await pilot.pause(0.6)
        snap(1.6)
        await keys("escape", hold=0.3)
        app.catalog.set_meta("background_image", str(backdrop_file))
        app.set_background("image")
        await pilot.pause(1.2)
        snap(2.0)
        app.set_background("off")
        await keys("q", hold=0.3, wait=0.6)
        paras, formulas = text.paragraphs_with_formulas(gutenberg.read_book(paths.book_path(article.id)))
        app.open_book(article, list(formulas)[2] - 1)
        await pilot.pause(1.0)
        snap(2.2)
        await keys("ctrl+d", hold=1.8)
        await keys("o", hold=1.8)


asyncio.run(film())
palette = [image.quantize(128, dither=Image.Dither.NONE) for image, _ in frames]
palette[0].save(OUT, save_all=True, append_images=palette[1:], duration=[hold for _, hold in frames], loop=0, optimize=True)
print(len(frames), "frames", OUT.stat().st_size // 1000, "kB")
for index in (0, len(frames) // 2, len(frames) - 2):
    frames[index][0].save(Path(tempfile.gettempdir()) / f"lectern-frame-{index}.png")
