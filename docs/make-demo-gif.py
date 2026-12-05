"""Make docs/demo.gif and docs/screenshots/*.png: drive the app without a terminal and film it.

Usage: uv run python docs/make-demo-gif.py <data-dir> <path to pg_catalog.csv>

The data directory is made from scratch (use one of its own: it is reset), with a
throwaway Obsidian vault inside it, so nothing of yours shows. Gutenberg book 1342
and the Wikipedia article "Dirac equation" are downloaded into it. Needs network,
node (for the playground) and nvim (the notebook's editor, run without your config).
"""

import asyncio
import io
import json
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path

DATA = Path(sys.argv[1]).resolve()
CSV = Path(sys.argv[2])
shutil.rmtree(DATA, ignore_errors=True)
DATA.mkdir(parents=True)
VAULT = DATA / "vault"
(VAULT / ".obsidian").mkdir(parents=True)
os.environ.update(
    LECTERN_DATA=str(DATA), LECTERN_GRAPHICS="cells", KITTY_CONFIG_DIRECTORY="/nonexistent",
    EDITOR="nvim -u NONE -i NONE -n", VISUAL="",
)
os.environ.pop("NVIM", None)

import resvg_py  # noqa: E402
from PIL import Image  # noqa: E402

from lectern import aids, browsers, holdings, notebook, paths, sources, websearch  # noqa: E402

# Nothing of the person filming may show: no browser data, no files, Calibre or Zotero.
browsers.HOME = DATA / "browser-home"
browsers.is_running = lambda browser: False
websearch.get_key = lambda engine: None
from lectern.app import LecternApp, ReaderScreen  # noqa: E402

DOCS = Path(__file__).parent
OUT = DOCS / "demo.gif"
SHOTS = DOCS / "screenshots"
SHOTS.mkdir(exist_ok=True)
WIDTH = 1240
FONT = os.environ.get("DEMO_FONT", "Menlo")

app = LecternApp(db_path=DATA / "catalog.db")
shutil.copy(CSV, DATA / "pg_catalog.csv")
app.catalog.import_csv(DATA / "pg_catalog.csv")
app.catalog.set_meta("welcomed", "1")
for key, value in (("library_folders", json.dumps([str(DATA / "files")])), ("library_calibre", "off"), ("library_zotero", "off")):
    app.catalog.set_meta(key, value)
(DATA / "files").mkdir()
app.notes.configure(VAULT, "Reading")
novel = app.catalog.get(1342)
article = sources.make_book("wikipedia", "en:Dirac equation", "Dirac equation", language="en", subjects="Relativistic wave equation")
for book in (novel, article):
    if not paths.book_path(book.id).exists():
        sources.fetch(book, paths.book_path(book.id))

frames: list[tuple[Image.Image, int]] = []


def snap(seconds: float, name: str = "") -> None:
    svg = app.export_screenshot(title="booky").replace("Fira Code", FONT).replace("<text ", '<text xml:space="preserve" ')
    png = bytes(resvg_py.svg_to_bytes(svg_string=svg, width=WIDTH, monospace_family=FONT, font_family=FONT))
    image = Image.open(io.BytesIO(png)).convert("RGB")
    frames.append((image, int(seconds * 1000)))
    if name:
        image.save(SHOTS / f"{name}.png")


async def film() -> None:
    async with app.run_test(size=(132, 36)) as pilot:
        await pilot.pause(1)
        await pilot.press("5")  # 📖 Reference: Wikipedia with Gutenberg inside
        await pilot.pause(6)
        snap(2.5, "01-reference-start")
        await pilot.press("slash", *"pride prejudice", "enter")
        await pilot.pause(5)
        snap(2.5, "02-search")

        app.open_book(novel)
        await pilot.pause(2)
        snap(2, "03-reader")
        app.set_reading(replace(app.reading, layout="two pages", justify=True, hyphens=True, ruler=True, progress="status"))
        await pilot.pause(1)
        await pilot.press("ctrl+f", "ctrl+f")
        await pilot.pause(0.5)
        snap(3, "04-two-pages-ruler")
        await pilot.press("v", "V", "enter")
        await pilot.pause(0.5)
        snap(2, "05-highlight")

        hole = notebook.create_hole(notebook.directory(app.notes), "Theories of learning", VAULT)
        note = notebook.create(notebook.directory(app.notes), "Courtship as inference", hole, VAULT)
        app.notebook_path = note
        reader = app.screen
        assert isinstance(reader, ReaderScreen)
        reader.action_quote_paragraph()
        await pilot.pause(1)
        app.open_notebook(note)
        await pilot.pause(2.5)
        snap(3, "06-notebook-quote")
        await pilot.press("alt+h")
        await pilot.pause(0.5)

        app.set_reading(replace(app.reading, layout="one column", ruler=False))
        app.open_book(article)
        await pilot.pause(2)
        await pilot.press("G")
        await pilot.pause(0.5)
        for _ in range(6):
            await pilot.press("ctrl+u")
        await pilot.pause(0.5)
        snap(3, "07-wiki-references-tabs")

        app.wear_theme("lectern-paper")
        await pilot.pause(1)
        snap(2.5, "08-paper-theme")
        app.wear_theme("lectern-night")
        await pilot.pause(1)
        snap(2, "09-night-theme")
        app.wear_theme("textual-dark")

        await pilot.press("space")
        await pilot.pause(0.5)
        snap(2.5, "10-space-menu")
        await pilot.press("escape")

        app.action_calendar()
        await pilot.pause(1)
        snap(2.5, "11-calendar")
        await pilot.press("escape")

        project = app._new_project("ts-svg", "chart")
        if project is not None:
            app.open_playground(project, run_now=True)
            await pilot.pause(6)
            snap(3.5, "12-playground-typescript")


asyncio.run(film())
first, *rest = [image for image, _ in frames]
first.save(OUT, save_all=True, append_images=rest, duration=[ms for _, ms in frames], loop=0, optimize=True)
print(f"{OUT}: {len(frames)} frames; screenshots in {SHOTS}")
