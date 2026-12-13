"""Page layouts and reading helpers: columns, pages, margins, justification, ruler, progress."""

import random

import pytest
from rich.style import Style

from lectern import aids, backdrop, paths, text
from lectern.aids import Aids, Settings
from lectern.app import LecternApp, ReaderScreen, ReadingScreen
from lectern.bookview import HYPHEN, BookView, columns

COLOURS = {"background": "#241413", "foreground": "#f0dcb8", "accent": "#f0a030", "secondary": "#e0788a", "primary": "#8aa0a8"}
random.seed(3)
_WORDS = (
    "it is a truth universally acknowledged that single man in possession of good fortune must be want wife however little "
    "known feelings views such may on his first entering neighbourhood this so well fixed minds surrounding families considered "
    "rightful property some other their daughters extraordinary incomprehensible circumstances notwithstanding"
).split()
PARAS = ["CHAPTER I"] + [
    " ".join(random.choice(_WORDS) for _ in range(random.randint(8, 70))).capitalize() + "." for _ in range(60)
] + ["CHAPTER II"] + [" ".join(random.choice(_WORDS) for _ in range(40)) + "." for _ in range(60)]
TEXT = "\n\n".join(PARAS)


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(TEXT, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


async def reader(app, pilot, settings=None):
    if settings is not None:
        app.set_reading(settings)
    app.open_book(app.catalog.get(84))
    await pilot.pause(0.5)
    assert isinstance(app.screen, ReaderScreen)
    return app.screen.query_one(BookView)


def cells(strip):
    out = []
    for segment in strip:
        out += [(char, segment.style) for char in segment.text]
    return out


def shown(view, row):
    return "".join(char for char, _ in cells(view.render_line(row)))


# -- pure parts ----------------------------------------------------------------


def test_columns_shrink_and_fall_back():
    assert columns(200, 2, 65) == (2, 65)
    assert columns(100, 2, 65) == (2, 48)  # narrower pages
    assert columns(50, 2, 65) == (1, 50)  # too narrow for two
    assert columns(220, 3, 65) == (3, 65)
    assert columns(100, 3, 65) == (3, 30)
    assert columns(70, 3, 65) == (2, 33)
    assert columns(40, 3, 65) == (1, 40)


def test_hyphenated_wrapping_keeps_offsets():
    breaks = aids.hyphenation("en")
    lines = text.wrap(PARAS, 30, breaks)
    starts = text.line_starts(PARAS, lines)
    assert any(PARAS[p][s + len(line)].isalpha() for (p, line), s in zip(lines, starts) if line and s + len(line) < len(PARAS[p]))
    for (para, line), start in zip(lines, starts):
        assert len(line) <= 30
        assert PARAS[para][start : start + len(line)] == line  # lines are slices of their paragraph
    # nothing is lost: the lines of a paragraph cover it
    for index, para in enumerate(PARAS):
        rebuilt = "".join(PARAS[index][s : s + len(line)] + " " for (p, line), s in zip(lines, starts) if p == index and line)
        assert rebuilt.replace(" ", "") == para.replace(" ", "")
    # a word broken at a syllable leaves room for its hyphen
    for (para, line), start in zip(lines, starts):
        end = start + len(line)
        if line and end < len(PARAS[para]) and PARAS[para][end].isalpha():
            assert len(line) <= 29
    assert text.wrap(["verse\n  kept as it is"], 30, breaks) == [(0, "verse"), (0, "  kept as it is")]
    assert aids.hyphenation("xx") is None


def test_justify_gaps():
    assert text.justify_gaps("a bb ccc d", 13) == {2: 1, 5: 1, 9: 1}
    assert text.justify_gaps("a bb ccc d", 14) == {2: 2, 5: 1, 9: 1}
    assert text.justify_gaps("a bb ccc d", 14, even=False) == {2: 1, 5: 1, 9: 2}
    assert text.justify_gaps("word", 20) == {} and text.justify_gaps("a b", 3) == {}
    assert text.justify_gaps("a b", 30) == {}  # too far apart: stays ragged


@pytest.mark.parametrize("bg, fg", [("#241413", "#f0dcb8"), ("#eff1f5", "#4c4f69"), ("#ffffff", "#000000"), ("#1e1e2e", "#a6adc8")])
def test_bands_keep_text_readable(bg, fg):
    variables = COLOURS | {"background": bg, "foreground": fg}
    made = Aids(Settings(enabled=True, style="background", syllables=True, ruler=True, sentences=True, function_words="faint"), variables)
    bands = [made.ruler.bgcolor.name, made.start_band.bgcolor.name, made.syllable_band.bgcolor.name]
    assert all(band != bg for band in bands)
    for band in [bg, *bands]:
        for colour in (fg, made.accent.color.name, made.faint.color.name, made.syllable.color.name, made.sentence.color.name):
            assert backdrop.contrast(backdrop.rgb(colour), backdrop.rgb(band)) >= 4.5, (colour, band)
    # the pacer's band: the background's colour on the accent
    assert backdrop.contrast(backdrop.rgb(made.pacer.color.name), backdrop.rgb(made.pacer.bgcolor.name)) >= 4.5
    # word starts and syllables as tints behind the letters
    spans = made.spans("Possession universally")
    assert made.emphasis == made.start_band and any(style == made.start_band for _, _, style in spans)
    assert any(style == made.syllable_band for _, _, style in spans)
    # without bands the colours are as they always were
    assert Aids(Settings(enabled=True), variables).accent == Aids(Settings(enabled=True, style="colour"), variables).accent


def test_speed_meter_and_time_left():
    meter = aids.SpeedMeter()
    assert not meter.observe(0, 0)
    assert not meter.observe(10, 30)  # too soon to tell
    assert meter.observe(60, 250) and meter.wpm == pytest.approx(250)  # a page read in a minute
    assert not meter.observe(70, 5000)  # a jump
    assert not meter.observe(100, 4000)  # going back
    assert not meter.observe(1000, 4100)  # a long pause
    assert meter.observe(1060, 4400) and 250 < meter.wpm < 300  # smoothed
    assert aids.duration(0.2) == "1 min" and aids.duration(59.6) == "1 h" and aids.duration(125) == "2 h 5 min"
    assert aids.time_left(500, 20000, 250) == "2 min left in chapter · 1 h 20 min in book"
    assert aids.time_left(500, 500, 250) == "2 min left in book"
    assert not aids.SpeedMeter().learned and aids.SpeedMeter(230).learned
    assert aids.time_left(0, 0, 250) == "at the end"
    assert aids.bar(0.25, 8) == ("━━", "──────")


def test_new_settings_default_to_the_old_behaviour():
    settings = Settings()
    assert (settings.layout, settings.paging, settings.margins, settings.align) == ("one column", "scroll", "narrow", "centred")
    assert not (settings.justify or settings.hyphens or settings.ruler) and settings.progress == "status"  # progress in the header by default
    assert Settings.load('{"layout": "two pages", "paging": "pages", "ruler": true}') == Settings(layout="two pages", paging="pages", ruler=True)


# -- in the reader -------------------------------------------------------------


async def test_defaults_draw_one_plain_column(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        assert view._cols == 1 and not view._x0 and not any(view._flags) and view.ruler is None
        assert view.virtual_size.height == len(view.lines) and view.styles.max_width.value == 92
        assert shown(view, 0).rstrip() == "CHAPTER I"
        assert not app.screen.query_one("#progress").display


async def test_screen_cells_map_to_the_text(app):
    settings = Settings(layout="two pages", width=45, justify=True, hyphens=True, margins="wide", paging="pages")
    async with app.run_test(size=(120, 30)) as pilot:
        view = await reader(app, pilot, settings)
        assert view._cols == 2 and view._colw == 45 and view.styles.padding.left == 4
        await pilot.press("ctrl+f")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == view.page_lines
        justified = hyphens = checked = 0
        for row in range(view.rows):
            line = cells(view.render_line(row))
            assert len(line) == view.scrollable_content_region.width
            for x, (char, _) in enumerate(line):
                if char == " ":
                    continue
                para, offset = view.position_at_cell(x, row)
                if char == "-" and view.paras[para][offset] != "-":
                    y = view._cell(x, row)[0]
                    assert view._flags[y] & HYPHEN  # the hyphen of a broken word
                    hyphens += 1
                    continue
                assert view.paras[para][offset] == char, (x, row)
                checked += 1
            for column in range(2):
                y = view._cell(view._x0 + column * (view._colw + 4), row)[0]
                if view._gaps(y):
                    justified += 1
                    start = view._x0 + column * (view._colw + 4)
                    # a justified line fills its column exactly
                    assert line[start + view._colw - 1][0] != " "
        assert checked > 1000 and justified > 10 and hyphens > 0


async def test_search_selection_and_jumps_in_columns(app):
    settings = Settings(layout="three columns", width=45, justify=True, hyphens=True, margins="none")
    async with app.run_test(size=(120, 30)) as pilot:
        view = await reader(app, pilot, settings)
        assert view._cols == 3
        # search: the marked cells hold the word, wherever the spaces went
        view.set_needle("possession")
        await pilot.pause(0.1)
        found = []
        for row in range(view.rows):
            line = cells(view.render_line(row))
            run = ""
            for char, style in line + [(" ", Style())]:
                if style and style.reverse:
                    run += char
                elif run:
                    found.append(run)
                    run = ""
        assert found and all(word.lower() in ("possession", "pos", "session", "posses", "sion", "pos-", "posses-") or word.lower().rstrip("-") in "possession" for word in found)
        view.clear_search()
        # the mouse selects in the third column
        region = view.content_region
        x0 = view._x0 + 2 * (view._colw + 4)
        row = next(r for r in range(view.rows) if len(shown(view, r)[x0:].split()) >= 3)
        words = shown(view, row)[x0:].split()
        first = shown(view, row).index(words[0], x0)
        last = shown(view, row).index(words[2], first + len(words[0]))
        await pilot.mouse_down(offset=(region.x + first, region.y + row))
        await pilot.hover(offset=(region.x + last + 1, region.y + row))
        await pilot.mouse_up(offset=(region.x + last + 1, region.y + row))
        await pilot.pause(0.1)
        await pilot.press("y")
        await pilot.pause(0.1)
        assert app.clipboard.split() == words[:3]
        # jump labels sit two cells into their word, in any column
        await pilot.press("s", "t", "h")
        await pilot.pause(0.1)
        targets = dict(view._targets)
        assert len(targets) > 3
        seen = 0
        for row in range(view.rows):
            for x, (char, style) in enumerate(cells(view.render_line(row))):
                if style and style.bgcolor and style.bgcolor.name == "#ff5fd7":
                    assert targets[char] in (view.position_at_cell(x - 2, row), view.position_at_cell(x - 1, row))
                    seen += 1
        assert seen == len(targets)
        await pilot.press(next(iter(targets)))
        await pilot.pause(0.1)
        assert view.cursor == next(iter(targets.values()))


async def test_pages_turn_and_are_numbered(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot, Settings(paging="pages"))
        rows = view.rows
        assert app.screen.sub_title.startswith(f"p. 1 of {(len(view.lines) - 1) // rows + 1}")
        await pilot.press("j")  # without a ruler, j turns the page
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == rows and app.screen.sub_title.startswith("p. 2 of")
        await pilot.press("ctrl+d", "ctrl+f")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == 3 * rows
        await pilot.press("k", "b")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == rows
        view.scroll_relative(y=3, animate=False)  # the wheel turns whole pages too
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == 2 * rows
        await pilot.press("G")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) % rows == 0 and int(view.scroll_offset.y) + rows >= len(view.lines)
        # going back to the saved paragraph finds the same page
        await pilot.press("g")
        for _ in range(4):
            await pilot.press("j")
        await pilot.pause(0.1)
        top = int(view.scroll_offset.y)
        view.scroll_to_paragraph(view.top_paragraph)
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == top
        # search lands on the page of the match
        view.set_needle("CHAPTER II")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) % rows == 0 and any("CHAPTER II" in shown(view, r) for r in range(rows))


async def test_two_page_spread_turns_together(app):
    async with app.run_test(size=(130, 30)) as pilot:
        view = await reader(app, pilot, Settings(layout="two pages", width=55, paging="pages"))
        assert view._cols == 2 and app.screen.sub_title.startswith("pp. 1–2 of")
        right = view.lines[view.rows][1]
        assert shown(view, 0)[view._x0 + 59 :].startswith(right) or not right
        await pilot.press("ctrl+f")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == 2 * view.rows and app.screen.sub_title.startswith("pp. 3–4 of")
        app.set_reading(Settings(layout="two pages", width=55))  # scrolling: a line at a time
        await pilot.pause(0.2)
        before = int(view.scroll_offset.y)
        await pilot.press("j")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == before + 1
        await pilot.press("ctrl+f")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == before + 1 + 2 * view.rows


async def test_narrow_window_falls_back_to_one_column(app):
    async with app.run_test(size=(50, 30)) as pilot:
        view = await reader(app, pilot, Settings(layout="three columns", width=45))
        assert view._cols == 1 and view._colw <= 45


async def test_left_column_and_margins(app):
    async with app.run_test(size=(130, 30)) as pilot:
        view = await reader(app, pilot, Settings(align="left", margins="none"))
        await pilot.pause(0.2)
        assert view.content_region.x == 0 and view.styles.padding.left == 0
        app.set_reading(Settings(margins="wide"))
        await pilot.pause(0.3)
        assert view.content_region.x - view.region.x == 4 and view.styles.padding.left == 4


async def test_ruler(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot)
        await pilot.press("L")
        await pilot.pause(0.2)
        assert app.reading.ruler and not app.reading.enabled and view.ruler == 0
        band = view.aids.ruler.bgcolor
        assert all(style.bgcolor == band for _, style in cells(view.render_line(0)))  # the whole width
        await pilot.press("j", "j")
        await pilot.pause(0.1)
        assert view.ruler == 3 and int(view.scroll_offset.y) == 0  # blank lines are skipped
        faint = view.aids.faint.color
        assert all(style.color == faint for char, style in cells(view.render_line(0)) if char.strip())
        assert all(style.bgcolor == band for _, style in cells(view.render_line(3)))
        for _ in range(40):
            await pilot.press("j")
        await pilot.pause(0.1)
        assert view._visible(view.ruler) and int(view.scroll_offset.y) > 0  # the text follows the ruler
        await pilot.press("ctrl+f")
        await pilot.pause(0.1)
        assert view._visible(view.ruler)
        region = view.content_region
        row = next(r for r in range(5, 15) if shown(view, r).strip())
        await pilot.click(offset=(region.x + 3, region.y + row))
        await pilot.pause(0.1)
        assert view.ruler == int(view.scroll_offset.y) + row
        await pilot.press("L")
        await pilot.pause(0.1)
        assert view.ruler is None and not app.reading.ruler


async def test_ruler_turns_pages(app):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot, Settings(paging="pages", ruler=True))
        rows = view.rows
        for _ in range(rows):
            await pilot.press("j")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == rows and view._visible(view.ruler)
        await pilot.press("b")
        await pilot.pause(0.1)
        assert int(view.scroll_offset.y) == 0 and view.ruler == 0


async def test_progress_and_reading_speed(app, monkeypatch):
    clock = [1000.0]
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot, Settings(progress="status", pace=250))
        screen = app.screen
        screen.clock = lambda: clock[0]
        assert screen.sub_title.endswith("learning your speed…")
        # reading a page a minute measures the speed
        for _ in range(4):
            clock[0] += 60
            await pilot.press("ctrl+f")
            await pilot.pause(0.05)
        assert screen.speed.learned and 50 < screen.speed.wpm < 1500
        chapter_two = view.paras.index("CHAPTER II")
        words = view.words_at()
        expected = aids.time_left(view.words_before_paragraph(chapter_two) - words, view.words_before_paragraph(len(view.paras)) - words, screen.speed.wpm)
        assert "left in chapter" in expected and screen.sub_title.endswith(expected)
        screen._save_position()
        assert float(app.catalog.get_meta("reading_speed", "0")) == pytest.approx(screen.speed.wpm, abs=0.1)
        app.set_reading(Settings(progress="bar"))
        await pilot.pause(0.3)
        bar = screen.query_one("#progress")
        assert bar.display and "in book" in str(bar.render()) and "━" in str(bar.render())


async def test_no_wrapping_again_for_keys(app, monkeypatch):
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot, Settings(justify=True, hyphens=True, ruler=True, paging="pages", layout="two pages", width=45))
        calls = []
        wrap = text.wrap
        monkeypatch.setattr(text, "wrap", lambda *a, **k: calls.append(1) or wrap(*a, **k))
        await pilot.press("j", "j", "ctrl+f", "k", "b", "G", "g", "L", "L")
        app.set_reading(Settings(justify=False, hyphens=True, ruler=True, paging="scroll", layout="two pages", width=45))
        await pilot.pause(0.2)
        assert calls == [] and view.lines


async def test_code_is_neither_justified_nor_hyphenated(app):
    from lectern import code

    source = "\n\n".join(f"def function_number_{i}(argument_one, argument_two, argument_three, argument_four):\n    return argument_one" for i in range(30))
    paths.book_path(84).write_text(code.wrap(source, "python"), encoding="utf-8")
    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot, Settings(justify=True, hyphens=True))
        assert view.styler and not any(view._flags)


async def test_menu_changes_layout_without_the_aids(app):
    async with app.run_test(size=(110, 36)) as pilot:
        await reader(app, pilot)
        await pilot.press("space", "r")
        await pilot.pause(0.3)
        assert isinstance(app.screen, ReadingScreen)
        names = app.screen.names
        for _ in range(names.index("layout")):
            await pilot.press("j")
        await pilot.press("l")
        await pilot.pause(0.2)
        assert app.reading.layout == "two pages" and not app.reading.enabled
        sample = app.screen.query_one("#sample-view", BookView)
        assert sample._cols == 2 or sample._colw < 30
        await pilot.press("j", "j", "j", "j", "l")  # justify
        await pilot.pause(0.2)
        assert app.reading.justify and not any(sample._flags)  # columns this narrow stay ragged
        await pilot.press("j", "j", "l")  # ruler
        await pilot.pause(0.2)
        assert sample.ruler is not None
        await pilot.press("j", "l", "h")  # progress: bar, then back to the status line
        await pilot.pause(0.2)
        assert "in book" in str(app.screen.query_one("#sample-progress").render())


def test_hyphenation_rules():
    breaks = aids.hyphenation("en")
    points = lambda word: text._break_points(word, breaks)
    assert points("universally") and all(2 <= p <= len("universally") - 3 for p in points("universally"))
    assert points("Netherfield") == [] and points("https://example.org/neighbourhood") == []
    assert points("short") == []  # fewer than six letters
    assert points("well-acknowledged") == [5]  # only at its own hyphen
    para = " ".join(["incomprehensibilities"] * 30)
    lines = text.wrap([para], 30, breaks)
    starts = text.line_starts([para], lines)
    broken = [para[s + len(line)].isalpha() for (_, line), s in zip(lines, starts) if s + len(line) < len(para)]
    assert any(broken)
    assert all(not (a and b and c) for a, b, c in zip(broken, broken[1:], broken[2:]))  # never three in a row


async def test_cycling_layouts_keeps_the_place(app):
    async with app.run_test(size=(140, 30)) as pilot:
        view = await reader(app, pilot)
        view.scroll_to_paragraph(70)
        await pilot.pause(0.1)
        view.scroll_relative(y=2, animate=False)  # inside a paragraph
        await pilot.pause(0.1)
        para, offset = view.lines[int(view.scroll_offset.y)][0], view.starts[int(view.scroll_offset.y)]
        marker = view.paras[para][offset : offset + 12]
        layouts = [Settings(layout="two pages", width=55), Settings(layout="three columns", width=45, paging="pages"),
                   Settings(hyphens=True, justify=True, margins="wide"), Settings(layout="two pages", width=45, spacing="double", enabled=True),
                   Settings(align="left", paging="pages"), Settings()]
        for settings in layouts + layouts[::-1]:
            app.set_reading(settings)
            await pilot.pause(0.3)
            screen = "".join(shown(view, row) for row in range(view.rows))
            assert marker in screen.replace("  ", " ") or marker.split()[0] in screen, settings


async def test_justify_needs_a_wide_column(app):
    async with app.run_test(size=(140, 30)) as pilot:
        view = await reader(app, pilot, Settings(justify=True, layout="two pages", width=45))
        assert view._colw == 45 and any(f & 1 for f in view._flags)
        app.set_reading(Settings(justify=True, layout="three columns", width=45))
        await pilot.pause(0.3)
        assert view._cols == 3 and view._colw < 45 and not any(view._flags)


@pytest.mark.parametrize("name", [theme.name for theme in __import__("lectern.readingthemes", fromlist=["THEMES"]).THEMES])
def test_reading_themes_keep_bands_and_highlights_readable(name):
    from lectern import readingthemes
    from lectern.bookview import HIGHLIGHT_STYLES

    theme = next(t for t in readingthemes.THEMES if t.name == name)
    variables = {"background": theme.background, "foreground": theme.foreground, "accent": theme.accent,
                 "secondary": theme.secondary, "primary": theme.primary}
    made = Aids(Settings(enabled=True, style="background", syllables=True, ruler=True, sentences=True, function_words="faint"), variables)
    grounds = [theme.background, made.ruler.bgcolor.name, made.start_band.bgcolor.name, made.syllable_band.bgcolor.name]
    for band in grounds:
        for colour in (theme.foreground, made.accent.color.name, made.faint.color.name, made.syllable.color.name, made.sentence.color.name):
            assert backdrop.contrast(backdrop.rgb(colour), backdrop.rgb(band)) >= 4.5, (colour, band)
    for style in HIGHLIGHT_STYLES.values():
        assert backdrop.contrast(backdrop.rgb("#000000"), backdrop.rgb(style.bgcolor.name)) >= 4.5


async def test_highlights_are_continuous_across_justified_spaces(app):
    from lectern.annotations import Annotation

    async with app.run_test(size=(110, 30)) as pilot:
        view = await reader(app, pilot, Settings(justify=True))
        y = next(i for i, flag in enumerate(view._flags) if flag and view._gaps(i))
        para = view.lines[y][0]
        view.set_highlights([Annotation(id=1, book_id=84, paragraph=para, start=0, end_paragraph=para, end=len(view.paras[para]), quote="x", note="", colour="yellow", created_at="")])
        view.scroll_to(y=y, animate=False, force=True)
        await pilot.pause(0.1)
        row = y - int(view.scroll_offset.y)
        line = cells(view.render_line(row))
        text_cells = line[: view._colw]
        assert all(style.bgcolor for _, style in text_cells)  # no holes in the band
        last = next(i for i in range(y, len(view.lines)) if view.lines[i + 1][1] == "")
        tail = cells(view.render_line(last - int(view.scroll_offset.y)))[len(view.lines[last][1]) + 1 :]
        assert tail and all(style.bgcolor != text_cells[0][1].bgcolor for _, style in tail)  # not the padding


async def test_a_wrapped_link_is_whole_on_every_line(app):
    url = "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a1/" + "Long_name_" * 12 + ".jpg"
    paths.book_path(84).write_text(f"A picture at {url}, and more words after it.\n\n" + TEXT, encoding="utf-8")
    async with app.run_test(size=(60, 30)) as pilot:
        view = await reader(app, pilot, Settings(justify=True, hyphens=True))
        rows = [y for y, (para, _) in enumerate(view.lines) if para == 0]
        linked = [y for y in rows if any(style and style.link for _, style in cells(view.render_line(y)))]
        assert len(linked) > 2  # wrapped over several lines
        for y in linked:  # the terminal opens the whole address from any of them
            assert {style.link for _, style in cells(view.render_line(y)) if style and style.link} == {url}
            assert not view._flags[y] & HYPHEN  # no hyphen drawn into it
