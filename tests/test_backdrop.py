import io

import pytest
from PIL import Image
from rich.segment import Segment
from rich.style import Style
from textual.color import Color

from lectern import backdrop, net, pageimages, paths, sources
from lectern.app import LecternApp
from lectern.bookview import BookView

TEXT = "\n\n".join(f"Paragraph {i} of the text." for i in range(80))


def picture(colour="white", size=(400, 300), kind="PNG", mode="RGB"):
    buffer = io.BytesIO()
    Image.new(mode, size, colour).save(buffer, kind)
    return buffer.getvalue()


def checkerboard():
    image = Image.new("RGB", (400, 400), "white")
    for x in range(0, 400, 100):
        image.paste((0, 0, 0), (x, 0, x + 50, 400))
    return image


@pytest.mark.parametrize("bg, fg", [("#241413", "#f0dcb8"), ("#121212", "#e0e0e0"), ("#ffffff", "#202020"), ("#fbf1c7", "#3c3836")])
@pytest.mark.parametrize("dim", [0, 50, 90])
def test_text_stays_readable_on_any_image(bg, fg, dim):
    wanted = min(backdrop.MIN_CONTRAST, backdrop.contrast(backdrop.rgb(bg), backdrop.rgb(fg)))
    for image in (checkerboard(), Image.new("RGB", (10, 900), "red"), Image.new("RGBA", (50, 50), (255, 255, 255, 0))):
        prepared = backdrop.prepare(image, (80, 60), bg, fg, dim)
        assert prepared.size == (80, 60)
        for colour in {prepared.getpixel((x, y)) for x in range(0, 80, 3) for y in range(0, 60, 3)}:
            assert backdrop.contrast(colour, backdrop.rgb(fg)) >= wanted - 0.01


def test_low_contrast_theme_ends_at_the_plain_background():
    prepared = backdrop.prepare(checkerboard(), (20, 20), "#777777", "#888888", 10)
    assert prepared.size == (20, 20)


def test_bad_images():
    for data in (b"", b"not an image", picture()[:60]):
        with pytest.raises(ValueError):
            backdrop.open_image(data)


def test_see_through_only_clears_the_background():
    bg = Color.parse("#123456")
    see_through = backdrop.SeeThrough()
    see_through.background = (0x12, 0x34, 0x56)
    clear, kept, plain = see_through.apply(
        [Segment("a", Style(color="red", bgcolor="#123456")), Segment("b", Style(bgcolor="#654321")), Segment("c", None)], bg
    )
    assert clear.style.bgcolor.is_default and clear.style.color.name == "red"
    assert kept.style.bgcolor.name == "#654321" and plain.style is None


def test_kitty_sequences(tmp_path, monkeypatch):
    path = tmp_path / "x.png"
    path.write_bytes(picture(size=(3, 3)) * 100)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    sequence = backdrop.place(path, 80, 24)
    assert "c=80,r=24" in sequence and "t=f" in sequence and sequence.startswith("\x1b7") and sequence.endswith("\x1b8")
    monkeypatch.setenv("SSH_CONNECTION", "1")
    assert "t=d,m=1" in backdrop.place(path, 80, 24)
    for name, value, expected in (("TMUX", "x", False), ("LECTERN_GRAPHICS", "kitty", True)):
        monkeypatch.setenv(name, value)
        assert backdrop.kitty_supported() is expected


def test_images_in_html():
    page = b"""<html><head><meta property="og:image" content="/top.jpg"></head><body><img src="/logo.png">
    <img src="tiny.jpg" width="20"><p>""" + b"word " * 100 + b"""</p><img src="//upload.wikimedia.org/w/thumb/a/ab/F.jpg/220px-F.jpg?utm_source=x" width="220">
    <p>""" + b"word " * 100 + b"""</p><img data-src="late.jpg" src="data:x"><img src="javascript:x"></body></html>"""
    images = pageimages.in_html(page, "https://x.example/a/")
    assert [i.urls[0] for i in images] == [
        "https://x.example/top.jpg", "https://upload.wikimedia.org/w/thumb/a/ab/F.jpg/960px-F.jpg", "https://x.example/a/late.jpg",
    ]
    assert images[0].position == 0 and 0.4 < images[1].position < 0.6 and images[2].position > 0.9
    assert [pageimages.at(images, p) for p in (0, 0.3, 0.7, 1)] == [0, 0, 1, 2]
    assert pageimages.at([], 0.5) is None and pageimages.in_html(b"", "x") == []


def test_download_skips_small_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    files = {"https://x/small": picture(size=(20, 20)), "https://x/good": picture()}
    monkeypatch.setattr(net, "get_document", lambda url, **kwargs: net.Document(files[url], "", "", url))
    path = pageimages.download(pageimages.PageImage(0, ("https://x/small", "https://x/good")))
    assert path.read_bytes() == files["https://x/good"]
    assert pageimages.download(pageimages.PageImage(0, ("https://x/small",))) is None


def test_old_data_directory_is_kept(tmp_path, monkeypatch):
    monkeypatch.delenv("LECTERN_DATA", raising=False)
    monkeypatch.delenv("GUTENBERG_TUI_DATA", raising=False)
    monkeypatch.setattr(paths, "user_data_dir", lambda name: str(tmp_path / name))
    (tmp_path / "gutenberg-tui").mkdir()
    assert paths.data_dir() == tmp_path / "gutenberg-tui"
    (tmp_path / "lectern").mkdir()
    assert paths.data_dir() == tmp_path / "lectern"


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setenv("LECTERN_GRAPHICS", "cells")
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def test_image_mode_colours_the_cells(app, tmp_path):
    file = tmp_path / "my image.png"
    file.write_bytes(picture("red"))
    async with app.run_test(size=(110, 30)) as pilot:
        app.open_book(app.catalog.get(84))
        await pilot.pause(0.4)
        await pilot.press("space", "b", "i")
        await pilot.pause(0.1)
        await pilot.press(*str(file), "enter")
        await pilot.pause(0.8)
        view = app.screen.query_one(BookView)
        assert app.background_mode == "image" and view.backdrop
        colours = {s.style.bgcolor.name for s in view.render_line(0) if s.text.strip()}
        assert colours and all(int(c[1:3], 16) > int(c[3:5], 16) for c in colours)  # reddish
        assert view.render_line(0).text.startswith("Paragraph 0")
        await pilot.press("space", "b", "o")
        await pilot.pause(0.4)
        assert view.backdrop is None and not app.see_through.enabled


async def test_page_mode_follows_the_reading(app, monkeypatch, tmp_path):
    red, blue = tmp_path / "red", tmp_path / "blue"
    red.write_bytes(picture("red"))
    blue.write_bytes(picture("blue"))
    images = [pageimages.PageImage(0, ("r",)), pageimages.PageImage(0.5, ("b",))]
    monkeypatch.setattr(pageimages, "find", lambda book: images)
    monkeypatch.setattr(pageimages, "download", lambda image: red if image.urls == ("r",) else blue)
    async with app.run_test(size=(110, 30)) as pilot:
        app.set_background("page")
        app.open_book(app.catalog.get(84))
        await pilot.pause(1.0)
        assert app._page_image == red
        await pilot.press("G")
        await pilot.pause(1.2)
        assert app._page_image == blue
        await pilot.press("q")
        await pilot.pause(0.4)
        assert app._page_image is None


async def test_missing_image_is_reported_not_fatal(app):
    app.catalog.set_meta("background", "image")
    app.catalog.set_meta("background_image", "/nonexistent.png")
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.pause(0.5)
        assert app.see_through.enabled  # still translucent
