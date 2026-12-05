from PIL import Image

from lectern import imageview
from lectern.bookview import link_at


def test_image_addresses():
    assert imageview.looks_like_image("https://upload.wikimedia.org/x/Mirror.JPG")
    assert imageview.looks_like_image("https://example.org/a%20b.svg")
    assert imageview.looks_like_image("/tmp/figure.png")
    assert not imageview.looks_like_image("https://arxiv.org/abs/1706.03762")
    assert not imageview.looks_like_image("https://example.org/png")


def test_link_under_the_cursor():
    para = "See https://example.org/fig.png, and (https://example.org/page)."
    assert link_at(para, para.index("fig")) == "https://example.org/fig.png"
    assert link_at(para, para.index("page")) == "https://example.org/page"
    assert link_at(para, 1) is None


async def test_viewer_shows_a_local_image(tmp_path, monkeypatch):
    from textual.app import App

    from lectern import graphics

    monkeypatch.setattr(graphics, "supported", lambda: False)  # half blocks, as outside kitty
    path = tmp_path / "red.png"
    Image.new("RGB", (40, 20), (220, 20, 20)).save(path)

    class Viewer(App):
        def on_mount(self):
            self.push_screen(imageview.ImageScreen(str(path)))

    app = Viewer()
    async with app.run_test(size=(60, 20)) as pilot:
        await pilot.pause(0.3)
        picture = app.screen.query_one(imageview.Picture)
        assert picture._rows and any(segment.style and segment.style.bgcolor for segment in picture._rows[0])
        assert "40×20" in str(app.screen.query_one("#image-note").render())
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, imageview.ImageScreen)


async def test_web_images_open_in_the_viewer(catalog, tmp_path, monkeypatch):
    from lectern.app import LecternApp

    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    path = tmp_path / "pic.png"
    Image.new("RGB", (8, 8), (0, 0, 255)).save(path)
    monkeypatch.setattr(imageview, "fetch", lambda url, tick=None: path)
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(100, 30)) as pilot:
        app.open_location("https://example.org/pic.png")
        for _ in range(30):
            await pilot.pause(0.1)
            if isinstance(app.screen, imageview.ImageScreen):
                break
        assert isinstance(app.screen, imageview.ImageScreen)
