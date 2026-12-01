import pytest
from rich.style import Style

from lectern import aids, backdrop, font, paths, theme
from lectern.aids import Aids, Settings
from lectern.app import LecternApp, ReaderScreen, ReadingScreen
from lectern.bookview import BookView

COLOURS = {"background": "#241413", "foreground": "#f0dcb8", "accent": "#f0a030", "secondary": "#e0788a", "primary": "#8aa0a8"}
TEXT = "The universally acknowledged neighbourhood. Another sentence follows here, and it goes on for long enough to wrap around the page at least once or twice.\n\n" + "\n\n".join(f"Filler paragraph number {i} of the text." for i in range(60))


def marked(settings, para, pick):
    found = Aids(settings, COLOURS)
    return [para[a:b] for a, b, style in found.spans(para) if pick(found, style)]


def test_word_starts():
    assert [aids.start_length(w, "medium") for w in ("a", "the", "word", "reading", "universally")] == [1, 1, 2, 4, 6]
    assert marked(Settings(enabled=True), "A single man, don’t 1813!", lambda a, s: s.bold) == ["A", "sin", "m", "do"]
    assert marked(Settings(), "A single man", lambda a, s: True) == []


def test_styles():
    assert Aids(Settings(enabled=True, style="weight"), COLOURS).emphasis == Style(bold=True)
    colour = Aids(Settings(enabled=True, style="colour"), COLOURS).emphasis
    assert colour.color and not colour.bold
    assert Aids(Settings(enabled=True, style="both"), COLOURS).emphasis.bold


def test_syllables_by_language():
    settings = Settings(enabled=True, starts="off", syllables=True)
    assert marked(settings, "neighbourhood", lambda a, s: s == a.syllable) == ["bour"]
    french = Aids(settings, COLOURS, "fr")
    assert french.spans("constitution") and Aids(settings, COLOURS, "xx").spans("constitution") == []


def test_small_words_step_back_and_are_not_emphasised():
    settings = Settings(enabled=True, function_words="faint")
    assert marked(settings, "The end of the affair", lambda a, s: s == a.faint) == ["The", "of", "the"]
    assert marked(settings, "The end of the affair", lambda a, s: s.bold) == ["e", "aff"]
    french = Aids(settings, COLOURS, "fr")
    assert [("le chat et la souris")[a:b] for a, b, s in french.spans("le chat et la souris") if s == french.faint] == ["le", "et", "la"]
    assert Aids(settings, COLOURS, "xx").spans("le chat")


def test_sentences():
    para = "Mr. Bennet came. “Why?” she asked! J. Smith left"
    assert [para[a:b].strip() for a, b in aids.sentences(para)] == ["Mr. Bennet came.", "“Why?”", "she asked!", "J. Smith left"]
    assert aids.sentences("") == []


@pytest.mark.parametrize("bg, fg", [("#241413", "#f0dcb8"), ("#eff1f5", "#4c4f69"), ("#ffffff", "#000000")])
def test_every_colour_stays_readable(bg, fg):
    made = Aids(Settings(enabled=True), COLOURS | {"background": bg, "foreground": fg})
    for style in (made.accent, made.faint, made.syllable, made.sentence):
        assert backdrop.contrast(backdrop.rgb(style.color.name), backdrop.rgb(bg)) >= 4.5


def test_settings_survive_storage_and_nonsense():
    settings = Settings(enabled=True, starts="strong", width=65)
    assert Settings.load(settings.dump()) == settings
    for stored in ("", "[]", "{", '{"starts": "huge", "width": 1000, "unknown": 1, "style": ["x"]}'):
        assert Settings.load(stored) == Settings()
    for name, (_, choices, _) in aids.CHOICES.items():
        stepped = settings
        for _ in choices:
            stepped = stepped.step(name, 1)
        assert stepped == settings


def test_languages():
    assert [aids.language_code(x) for x in ("en", "eng", "French", "pt-BR", "de; en", "", "simple")] == ["en", "en", "fr", "pt", "de", "en", "en"]


def test_pacing():
    assert aids.reading_time("end.", 200) > aids.reading_time("comma,", 200) > aids.reading_time("word", 200) > aids.reading_time("word", 400)


def test_font_needs_kitty_and_kfont(tmp_path, monkeypatch):
    monkeypatch.setenv("KITTY_CONFIG_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("KITTY_WINDOW_ID", "1")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    assert not font.available() and font.current() == ""
    script = tmp_path / "kfont"
    script.write_text('#!/bin/sh\nif [ "$1" = reset ]; then rm -f "$KITTY_CONFIG_DIRECTORY/current-font.conf"; else echo "font_family $1" > "$KITTY_CONFIG_DIRECTORY/current-font.conf"; fi\n')
    script.chmod(0o755)
    assert font.available()
    font.use(font.DYSLEXIC)
    assert font.current() == font.DYSLEXIC
    font.use("")
    assert font.current() == ""
    script.write_text("#!/bin/sh\necho no such font >&2\nexit 1\n")
    with pytest.raises(OSError, match="no such font"):
        font.use("x")


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    monkeypatch.delenv("KITTY_WINDOW_ID", raising=False)
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def reader(app, pilot):
    app.open_book(app.catalog.get(84))
    await pilot.pause(0.5)
    assert isinstance(app.screen, ReaderScreen)
    return app.screen.query_one(BookView)


def bold(view, y):
    return [s.text for s in view.render_line(y) if s.style and s.style.bold]


async def test_toggle_and_menu(app):
    async with app.run_test(size=(110, 36)) as pilot:
        view = await reader(app, pilot)
        plain = view.render_line(0).text
        assert bold(view, 0) == []
        await pilot.press("R")
        await pilot.pause(0.2)
        assert "unive" in bold(view, 0)[1] and view.render_line(0).text == plain
        await pilot.press("space", "r")
        await pilot.pause(0.3)
        assert isinstance(app.screen, ReadingScreen)
        await pilot.press("j", "l")  # word starts: medium -> strong
        await pilot.pause(0.1)
        assert app.reading.starts == "strong"
        await pilot.press("h", "h", "h", "h", "j")  # round to off ... strong -> medium -> light -> off -> strong
        for _ in range(6):
            await pilot.press("j")
        await pilot.press("h")
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert app.reading.width != 92 or app.reading.spacing == "double"
        await pilot.press("R")
        await pilot.pause(0.2)
        assert not app.reading.enabled and bold(view, 0) == []


async def test_choosing_an_aid_turns_them_on(app):
    async with app.run_test(size=(110, 36)) as pilot:
        await reader(app, pilot)
        await pilot.press("space", "r")
        await pilot.pause(0.2)
        await pilot.press("j", "j", "j", "enter")
        await pilot.pause(0.1)
        assert app.reading.syllables and app.reading.enabled


async def test_layout_and_focus(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        lines = len(view.lines)
        app.set_reading(Settings(enabled=True, spacing="double", width=45, focus="paragraph"))
        await pilot.pause(0.4)
        assert len(view.lines) > lines and view.size.width <= 45
        assert view.lines[1] == (0, "")  # between two lines of prose
        # positions still agree with the paragraphs
        for (para, line), start in zip(view.lines, view.starts):
            if line.strip():
                assert view.paras[para][start:].startswith(line.strip())
        faint = view.aids.faint.color
        shown = [[s.style.color == faint for s in view.render_line(y) if s.text.strip()] for y in range(view.size.height)]
        assert any(any(row) for row in shown) and any(row and not any(row) for row in shown)
        # highlights still work on top
        await pilot.press("v", "enter")
        await pilot.pause(0.2)
        assert app.annotations.list(84)[0].quote == "The universally acknowledged neighbourhood."


async def test_pacer(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        app.set_reading(Settings(enabled=False, pace=500))
        await pilot.pause(0.1)
        await pilot.press("P")
        await pilot.pause(0.8)
        assert view.pacing and view.pacing > (0, 0) and "pacer, 500" in app.screen.sub_title
        assert any(s.style.bgcolor and s.style == s.style and s.style.bold for s in view.render_line(0))
        await pilot.press("minus")
        await pilot.pause(0.1)
        assert view.pace == 475
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert view.pacing is None and isinstance(app.screen, ReaderScreen)


async def test_code_is_left_alone(app):
    from lectern import code

    paths.book_path(84).write_text(code.wrap("a.py\n\n  return value\n", "python"), encoding="utf-8")
    app.set_reading(Settings(enabled=True))
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        assert bold(view, 2) == []
