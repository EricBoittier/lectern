from lectern import paths, themepicker
from lectern.app import LecternApp


async def test_themes_are_tried_live_and_kept_or_undone(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    app = LecternApp(db_path=tmp_path / "catalog.db")
    async with app.run_test(size=(100, 30)) as pilot:
        before = app.theme
        app.action_choose_theme()
        await pilot.pause()
        assert isinstance(app.screen, themepicker.ThemeScreen)
        await pilot.press("down", "down")
        await pilot.pause()
        tried = app.theme
        assert tried != before  # the screen behind wears it already
        await pilot.press("escape")
        await pilot.pause()
        assert app.theme == before and app.catalog.get_meta("theme", "") == ""

        app.action_choose_theme()
        await pilot.pause()
        await pilot.press("down", "down", "enter")
        await pilot.pause()
        assert app.theme == tried and app.catalog.get_meta("theme", "") == tried
    again = LecternApp(db_path=tmp_path / "catalog.db")
    async with again.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert again.theme == tried  # remembered
