from datetime import date, datetime
from pathlib import Path

import pytest

from lectern import notes, paths, sources
from lectern.app import CalendarScreen, LecternApp, NotebookScreen, ReaderScreen
from lectern.quicknote import QuickNoteScreen
from lectern.vaultpicker import VaultPicker

BOOK = "*** START OF THE PROJECT GUTENBERG EBOOK X ***\n\n" + "\n\n".join(f"Paragraph {i} of the text." for i in range(60)) + "\n\n*** END OF THE PROJECT GUTENBERG EBOOK X ***\n"


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import starts

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.setenv("EDITOR", "tail -f")
    monkeypatch.delenv("VISUAL", raising=False)
    paths.book_path(84).write_text(BOOK, encoding="utf-8")
    vault = tmp_path / "vault"
    vault.mkdir()
    lectern = LecternApp(db_path=tmp_path / "catalog.db")
    lectern.notes.configure(vault, "Reading")
    return lectern


async def test_quick_note_from_a_text_links_its_paragraph(app):
    vault = app.notes.vault
    async with app.run_test(size=(110, 32)) as pilot:
        app.open_book(app.catalog.find(84))
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        await pilot.press("space", "j")
        await pilot.pause(0.2)
        assert isinstance(app.screen, QuickNoteScreen)
        await pilot.press(*"first line", "ctrl+j", *"second", "enter")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ReaderScreen)
        daily = vault / f"{datetime.now():%Y-%m-%d}.md"
        content = daily.read_text()
        assert "## Notes\n\n- " in content and " first line\n  second\n  — [[Reading/Frankenstein" in content and "¶1]]" in content
        app.update_reading_log()
        assert "%% lectern:log-begin" in daily.read_text() and "- [[Reading/Frankenstein" in daily.read_text().split("log-begin")[1]
        await pilot.press("space", "n", "i")
        await pilot.pause(0.2)
        await pilot.press("ctrl+t", *"for later", "enter")  # ctrl+t: back to the daily note
        await pilot.pause(0.2)
        assert "for later" in daily.read_text() and not (vault / "Inbox.md").exists()


async def test_calendar_shows_vault_tasks_and_opens_them(app):
    vault = app.notes.vault
    today = datetime.now().date()
    (vault / "Plans.md").write_text(f"# Plans\n\n- [ ] send the draft 📅 {today.isoformat()}\n")
    async with app.run_test(size=(120, 34)) as pilot:
        app.action_calendar()
        await pilot.pause(0.2)
        screen = app.screen
        assert isinstance(screen, CalendarScreen)
        kinds = [entry.kind for entry in screen.listed if entry]
        assert kinds[0] == "task" and "vault" in kinds
        await pilot.press("w")
        assert screen.agenda and screen.listed[0] is None  # a heading
        assert any(entry and entry.kind == "task" for entry in screen.listed)
        await pilot.press("w")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, NotebookScreen) and app.screen.path == vault / "Plans.md" and app.screen.line == 3


async def test_vault_search_tags_backlinks_and_links(app):
    vault = app.notes.vault
    (vault / ".hidden").mkdir()
    (vault / ".hidden" / "Secret.md").write_text("needle")
    (vault / "Ideas.md").write_text("A needle here #topic\nSee [[Plans#Steps]]\n")
    (vault / "Plans.md").write_text("# Plans\n\n## Steps\n\none\n")
    async with app.run_test(size=(120, 34)) as pilot:
        app.action_vault_search()
        await pilot.pause(0.2)
        await pilot.press(*"needle")
        await pilot.pause(0.5)
        picker = app.screen
        assert isinstance(picker, VaultPicker)
        values = [item.value for item in picker.items]
        assert (vault / "Ideas.md", 1) in values and all(".hidden" not in str(value[0]) for value in values)
        await pilot.press("escape")
        app.action_vault_tags()
        await pilot.pause(0.3)
        assert [item.match for item in app.screen.items] == ["topic"]
        await pilot.press("escape")
        app.notebook_path = vault / "Plans.md"
        app.action_backlinks()
        await pilot.pause(0.3)
        assert [item.value for item in app.screen.items] == [(vault / "Ideas.md", 2)]
        await pilot.press("escape")
        app.notebook_path = vault / "Ideas.md"
        app.action_follow_link()
        await pilot.pause(0.3)
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert isinstance(app.screen, NotebookScreen) and app.screen.path == vault / "Plans.md" and app.screen.line == 3


async def test_blog_quote_and_link_go_into_the_post(app):
    from lectern import blog

    vault = app.notes.vault
    post = blog.create(blog.directory(vault), "Reading Frankenstein")
    app.catalog.set_meta(blog.LAST_POST_KEY, str(post))
    async with app.run_test(size=(110, 32)) as pilot:
        app.open_book(app.catalog.find(84))
        await pilot.pause(0.5)
        assert isinstance(app.screen, ReaderScreen)
        await pilot.press("space", "n", "b", "q")
        await pilot.pause(0.2)
        app.action_blog_link()
        await pilot.pause(0.1)
    content = post.read_text()
    assert "\n> Paragraph 0 of the text.\n>\n> — Mary Wollstonecraft Shelley, [Frankenstein" in content
    assert "(https://www.gutenberg.org/ebooks/84), ¶1\n" in content
    assert "\n[Frankenstein; Or, The Modern Prometheus](https://www.gutenberg.org/ebooks/84)" in content
    assert app.notebook_path is None  # the notebook's quotes still go where they went


async def test_blog_add_without_a_post_asks_for_one(app):
    from lectern import blog
    from lectern.picker import PickerScreen

    async with app.run_test(size=(110, 32)) as pilot:
        app.open_book(app.catalog.find(84))
        await pilot.pause(0.5)
        app.action_blog_quote()
        await pilot.pause(0.2)
        assert isinstance(app.screen, PickerScreen)
        await pilot.press(*"New one")
        await pilot.pause(0.4)
        await pilot.press("end", "enter")
        await pilot.pause(0.3)
    post = blog.directory(app.notes.vault) / "New one.md"
    assert post.exists() and "> Paragraph 0 of the text." in post.read_text()
    assert app.catalog.get_meta(blog.LAST_POST_KEY, "") == str(post)
