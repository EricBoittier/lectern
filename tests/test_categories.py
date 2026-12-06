"""Tabs that group sources, emoji in place of words, and where keys go on the lists."""

import pytest
from rich.cells import cell_len
from textual.command import CommandPalette
from textual.widgets import Input, Tab

from lectern import leader, paths, sources, starts
from lectern.app import BookList, LecternApp, MainScreen, counts, gather
from lectern.picker import PickerScreen
from lectern.ui import symbols, tabs
from lectern.ui.settings import SettingsScreen, TabsEditor

from test_app import BOOK


@pytest.fixture(autouse=True)
def emoji_mode():
    symbols.set_mode("emoji")
    yield
    symbols.set_mode("emoji")


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(BOOK, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


def shown(app) -> list[str]:
    return [tab.id for tab in app.screen.query_one("#sources").query(Tab)]


def book(source: str, key: str, title: str):
    return sources.make_book(source, key, title)


# -- the layout ---------------------------------------------------------------


def test_categories_group_sources_and_old_layouts_still_load():
    meta: dict[str, str] = {}
    get = lambda key, default="": meta.get(key, default)  # noqa: E731
    assert [tab for tab, on in tabs.layout(get) if on and tab != "gutenberg"][:8] == [
        "library", "papers", "code", "news", "reference", "images", "media", "web",
    ]
    every = {source for tab in tabs.all_tabs(get) for source in tabs.members(tab)}
    assert every == set(sources.SEARCHABLE)  # every source is reachable from some tab
    # a layout saved before categories: each source stands for its category, where it stood
    meta[tabs.META_KEY] = "hn arxiv library -gutenberg"
    assert [tab for tab, _ in tabs.layout(get)][:3] == ["news", "papers", "library"]
    assert tabs.start_tab(get, ["news", "papers"]) == "news"
    meta[tabs.LAST_KEY] = "github"
    assert tabs.start_tab(get, ["news", "code"]) == "code"


def test_a_category_splits_into_its_sources_and_joins_again():
    meta: dict[str, str] = {}
    get = lambda key, default="": meta.get(key, default)  # noqa: E731
    tabs.save_layout(meta.__setitem__, tabs.layout(get))
    tabs.set_split(get, meta.__setitem__, "code", True)
    order = tabs.all_tabs(get)
    before = tabs.all_tabs(lambda key, default="": default).index("code")
    assert "code" not in order and order.index("github") + 1 == order.index("hf") and order.index("github") == before
    assert tabs.tab_for("code", order) == "github" and tabs.tab_for("hn", order) == "news"
    tabs.set_split(get, meta.__setitem__, "code", False)
    assert tabs.all_tabs(get)[before] == "code"


def test_in_narrows_a_category_to_one_source():
    assert tabs.narrow("in:hn rust", ("feeds", "hn")) == (("hn",), "rust", "")
    assert tabs.narrow("rust kind:gh", ("github", "hf")) == (("github",), "rust", "")
    assert tabs.narrow("kind:pr rust", ("github", "hf")) == (("github", "hf"), "kind:pr rust", "")  # GitHub's own kind
    assert tabs.narrow("in:arxiv x", ("github", "hf")) == (("github", "hf"), "x", "arxiv")  # not here: said, and dropped
    assert tabs.narrow("kind:gutenberg frank", ("wikipedia", "docs"))[0] == ("gutenberg",)  # mixed into the Wiki


def test_mix_takes_turns_and_drops_repeats():
    a, b, c = book("github", "repo:a/a", "A"), book("hf", "model:b", "B"), book("github", "repo:c/c", "C")
    assert tabs.mix({"github": [a, c], "hf": [b, a]}, ("github", "hf")) == [a, b, c]


def test_gather_runs_sources_at_once_and_keeps_going_past_a_failure():
    heard = []

    def run(source):
        if source == "hf":
            raise RuntimeError("down")
        return [book(source, "repo:x/y", "X")]

    found, failed = gather(("github", "hf"), run, lambda: None, heard.append)
    assert list(found) == ["github"] and list(failed) == ["hf"]
    assert counts(("github", "hf"), found) == "🐙 1"


# -- symbols and widths --------------------------------------------------------


def test_every_emoji_is_two_cells_wide():
    import unicodedata

    for symbol in [*symbols.CATEGORY_ICONS.values(), *(e for e, _ in symbols.BADGES.values()), *symbols.MENU_ICONS.values()]:
        assert cell_len(symbols.cell(symbol)) == 2, symbol
        if cell_len(symbol) == 2:  # wide everywhere, not by a variation selector
            assert all(unicodedata.east_asian_width(c) == "W" for c in symbol), symbol
    widths = {cell_len(symbols.badge(source)) for source in sources.SEARCHABLE}
    symbols.set_mode("plain")
    plain = {cell_len(symbols.badge(source)) for source in sources.SEARCHABLE}
    assert widths == {2} and plain == {symbols.PLAIN_WIDTH}
    assert tabs.label("code") == "Code" and symbols.menu_icon("find") == ""


async def test_leader_columns_line_up_with_emoji(app):
    async with app.run_test(size=(120, 32)):
        menu = leader.LeaderMenu(leader.menu_for(False, True), 120)
        lines = menu._render_menu().split("\n")
        cells = [cell_len(line.plain) for line in lines if line.plain]
        assert all(width % menu._cell == 0 for width in cells)  # every cell the same width, emoji or not
        assert "🔍" in menu._render_menu().plain


async def test_tab_bar_fits_with_emoji_and_narrows_to_emoji_alone(app):
    async with app.run_test(size=(160, 30)) as pilot:
        await pilot.pause(0.2)
        bar = app.screen.query_one("#sources")
        labels = {tab.id: tab.label_text for tab in bar.query(Tab)}
        number = shown(app).index("code") + 1
        assert labels["code"] == f"{number} 💻 Code" and labels["news"] == f"{number + 1} 📰 News"
        assert "GitHub + Hugging Face" in str(bar.query_one("#code").tooltip)
    narrow = LecternApp(db_path=app.db_path)
    async with narrow.run_test(size=(38, 30)) as pilot:  # nine tabs of an emoji each (four cells) and a little room
        await pilot.pause(0.2)
        bar = narrow.screen.query_one("#sources")
        labels = {tab.id: tab.label_text for tab in bar.query(Tab)}
        assert sum(cell_len(text) + tabs.TAB_PADDING for text in labels.values()) <= 38
        assert labels["code"].endswith("💻"), labels
        for tab in bar.query(Tab):  # the widget is as wide as the cells of its label
            assert tab.outer_size.width == cell_len(tab.label_text) + tabs.TAB_PADDING


async def test_symbols_setting_switches_to_plain_words(app):
    async with app.run_test(size=(160, 34)) as pilot:
        await pilot.pause(0.2)
        app.action_settings("symbols")
        await pilot.pause(0.3)
        assert isinstance(app.screen, SettingsScreen)
        choice = app.screen.query_one("#symbols-choice")
        choice.focus()
        choice.highlighted = 1
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert symbols.mode == "plain" and app.catalog.get_meta(symbols.META_KEY, "") == "plain"
        await pilot.press("escape")
        await pilot.pause(0.4)
        assert app.screen.query_one("#sources").query_one("#code").label_text.endswith("Code")
        assert "💻" not in app.screen.query_one("#sources").query_one("#code").label_text


# -- searching a category ------------------------------------------------------


@pytest.mark.parametrize("tab", ["library", *tabs.CATEGORIES, "gutenberg"])
async def test_the_app_starts_on_every_tab(app, tab, monkeypatch):
    monkeypatch.setattr(sources, "search", lambda source, *a, **k: [])
    app.catalog.set_meta(tabs.LAST_KEY, tab)
    app.catalog.set_meta(tabs.META_KEY, " ".join([tab, *(t for t in tabs.DEFAULT_ORDER if t != tab)]))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause(0.5)
        main = app.screen
        assert isinstance(main, MainScreen) and main.source == tab
        assert main.sub_title  # refresh_results ran to the end
        await pilot.press("ctrl+r")  # random texts mix the members too
        await pilot.pause(0.5)
        assert isinstance(app.screen, MainScreen)


async def test_a_category_searches_its_sources_with_badges_and_in_keeps_one(app, monkeypatch):
    asked = []
    found = {"github": [book("github", "repo:a/rust", "rust-lang/rust")], "hf": [book("hf", "model:x/rust", "x/rust-model")]}

    def search(source, query, *args):
        asked.append((source, query.raw))
        return found[source]

    monkeypatch.setattr(sources, "search", search)
    async with app.run_test(size=(140, 32)) as pilot:
        app.action_source("github")  # a source goes to its category's tab
        await pilot.pause(0.3)
        main = app.screen
        assert main.source == "code" and "in:github in:hf" in main.query_one("#query", Input).placeholder
        await pilot.press("slash", *"rust", "enter")
        await pilot.pause(0.6)
        assert sorted(asked) == [("github", "rust"), ("hf", "rust")]
        results = main.query_one(BookList)
        assert [b.source for b in results.books] == ["github", "hf"]
        assert str(results.get_option_at_index(0).prompt).startswith("🐙 ") and str(results.get_option_at_index(1).prompt).startswith("🤗 ")
        assert "💻 Code" in main.sub_title and "🐙 1 · 🤗 1" in main.sub_title
        assert results.has_focus  # enter searched, then went to the list
        asked.clear()
        main.query_one("#query", Input).value = "in:hf rust"
        await pilot.press("slash", "enter")
        await pilot.pause(0.6)
        assert asked == [("hf", "rust")] and [b.source for b in results.books] == ["hf"]
        assert main.sub_title.startswith("🤗 Hugging Face")


async def test_settings_split_a_category_into_tabs(app):
    async with app.run_test(size=(160, 34)) as pilot:
        await pilot.pause(0.2)
        app.action_settings("tabs")
        await pilot.pause(0.3)
        editor = app.screen.query_one(TabsEditor)
        editor.focus()
        editor.highlighted = [tab for tab, _ in editor.tabs].index("news")
        await pilot.press("s")
        await pilot.pause()
        assert "news" not in [tab for tab, _ in editor.tabs] and "hn" in [tab for tab, _ in editor.tabs]
        await pilot.press("escape")
        await pilot.pause(0.5)
        assert "hn" in shown(app) and "feeds" in shown(app) and "news" not in shown(app)


# -- where keys go --------------------------------------------------------------


async def test_the_list_has_the_keys_and_slash_goes_to_the_search_box(app):
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause(0.2)
        main = app.screen
        box, results = main.query_one("#query", Input), main.query_one(BookList)
        assert results.has_focus and not box.has_focus  # not the search box at the start
        await pilot.press("space")  # the menu, never a space typed
        await pilot.pause()
        assert app._leader is not None and box.value == ""
        await pilot.press("escape")
        await pilot.press("slash")
        assert box.has_focus
        await pilot.press(*"frank")
        await pilot.press("escape")  # back to the list, the search kept
        assert results.has_focus and box.value == "frank"
        await pilot.press("x")  # a letter that does nothing on the list types nothing
        await pilot.pause()
        assert box.value == "frank"


async def test_palette_and_keys_open_from_the_search_box(app):
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause(0.2)
        await pilot.press("slash", *"ab")
        await pilot.press("ctrl+p")
        await pilot.pause(0.3)
        assert isinstance(app.screen, CommandPalette)
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert app.screen.query_one("#query", Input).value == "ab"
        app.screen.query_one("#query", Input).focus()
        await pilot.press("f1")
        await pilot.pause(0.3)
        assert isinstance(app.screen, PickerScreen) and app.screen.picker_title.startswith("Keys")


async def test_enter_in_the_search_box_searches_then_goes_to_the_list(app):
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause(0.2)
        await pilot.press("slash", *"frankenstein", "enter")
        await pilot.pause(0.3)
        main = app.screen
        assert main.query_one(BookList).has_focus
        assert [b.id for b in main.query_one(BookList).books] == [84]


async def test_ctrl_p_and_f1_belong_to_a_terminal_pane(app):
    from lectern.terminal import TerminalPane

    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause(0.2)
        pane = TerminalPane()
        pressed = []
        pane.press = lambda key, character=None: pressed.append(key)  # type: ignore[method-assign]
        await app.screen.mount(pane)
        pane.can_focus = True
        pane.focus()
        await pilot.pause()
        await pilot.press("ctrl+p", "f1")
        await pilot.pause(0.2)
        assert pressed == ["ctrl+p", "f1"] and isinstance(app.screen, MainScreen)
