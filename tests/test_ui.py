"""The interface as a whole: menus, keys screen, command palette, tabs, welcome."""

import pytest
from rich.cells import cell_len
from textual.command import CommandPalette
from textual.widgets import Tabs

from lectern import leader, paths, sources
from lectern.app import BookList, LecternApp, MainScreen, ReaderScreen, ShelfScreen
from lectern.picker import PickerScreen
from lectern.ui import keys, welcome
from lectern.ui import tabs
from lectern.ui.tabs import SourceTabs

from test_app import BOOK


@pytest.fixture
def app(catalog, tmp_path, monkeypatch):
    from lectern import starts

    monkeypatch.setattr(starts, "first_page", lambda source, *a, **k: starts.Start())
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    paths.book_path(84).write_text(BOOK, encoding="utf-8")
    return LecternApp(db_path=tmp_path / "catalog.db")


def is_shelf(screen) -> bool:
    """The shelf, as the Library tab lists it."""
    from textual.widgets import Input

    return isinstance(screen, MainScreen) and screen.source == sources.LIBRARY and "kind:shelf" in screen.query_one("#query", Input).value


# -- the menus themselves ----------------------------------------------------


def _leaves(menu: leader.Menu):
    for key, (label, target) in menu.items():
        if isinstance(target, dict):
            yield from _leaves(target)
        else:
            yield key, label, target


def test_every_menu_entry_has_an_action_somewhere():
    import lectern.app as app_module

    holders = [LecternApp, *keys.binding_classes(), app_module.MainScreen, app_module.ReaderScreen]
    for _, menu in [*leader.CONTEXTS, *leader.ALIAS_CONTEXTS]:
        for key, label, target in _leaves(menu):
            if target in leader.OPTIONAL:
                continue  # shown only once it exists
            name = target.split("(")[0]
            assert any(hasattr(holder, f"action_{name}") for holder in holders), f"{label!r} ({key}) → {target}"


def test_no_screen_binds_a_key_twice():
    """Within a screen or widget, its own and inherited bindings included."""
    for cls in keys.binding_classes():
        seen = {}
        for binding in keys._own_bindings(cls):
            for key in (k.strip() for k in binding.key.split(",")):
                assert seen.setdefault(key, binding.action) == binding.action, f"{cls.__name__}: {key} is {seen[key]} and {binding.action}"


def test_leader_question_mark_shows_the_keys_of_the_branch():
    menu = leader.LeaderMenu.__new__(leader.LeaderMenu)  # no app needed for keys
    menu.menu, menu.hidden, menu.path, menu._keys = leader.COMMON["f"][1], {}, "space › find", ["f"]
    menu._trail = [(leader.COMMON, {}, "space")]
    assert menu.press("question_mark") == (True, "keys('space f ')")


def test_optional_places_appear_once_they_exist():
    class Holder:
        def action_agenda(self):
            pass

    go = leader.menu_for(False, True, (Holder(),))["g"][1]
    assert "a" in go and "p" not in go


def test_screen_menus_do_not_hide_common_keys():
    """{**READER, **COMMON} must not override anything: the reader's keys are its own."""
    assert not set(leader.READER) & set(leader.COMMON)
    assert not set(leader.main_go()) & set(leader.COMMON["g"][1])


def press_path(path: list[str], reading: bool = True, main: bool = False):
    """What a path of leader keys runs, through the drawn menu and the aliases."""
    import lectern.app as app_module

    holders = (LecternApp, app_module.ReaderScreen if reading else app_module.MainScreen)
    menu = leader.LeaderMenu.__new__(leader.LeaderMenu)  # no app needed for keys
    menu.menu = leader.menu_for(reading, main, holders)
    menu.hidden = leader.aliases_for(reading, main, holders)
    menu.path, menu._trail, menu._keys = "space", [], []
    menu._draw = lambda: None
    for key in path[:-1]:
        assert menu.press(key) == (False, None), path
    done, action = menu.press(path[-1])
    assert done, path
    return action


def test_documented_leader_keys_still_work():
    """The paths of the README, before and after the menu was regrouped."""
    old = (
        "f f", "f g", "f w", "f r", "f n", "f t", "f k", "f c", "b t", "b i", "b p", "b n", "b o", "x s", "w r", "w s", "w t",
        "w f", "w l", "w u", "n o", "n h", "n q", "n c", "n i", "c f", "v s", "v t", "v b", "v l", "v o", "v r", "v d", "v a",
        "M s", "M n", "M b", "M c", "M o", "M m", "M a", "d", "D", "j", "o o", "r", "s", "p", "q", "e", "E", "m", "slash", "l",
        "u", "a a", "a p", "x r", "x i", "x o", "x f", "x c", "x z", "g h", "g s", "g b", "g f", "g c", "g n", "g r",
    )
    new = (
        "f s", "f number_sign", "f b", "n n", "n d", "n r", "n l", "n O", "n m", "c t", "c s", "c a", "c z", "c Z", "c m",
        "x l", "x a a", "x a f", "x a s", "x u", "x e", "x E", "x m", "x p", "x n", "x h", "a t", "a f", "a plus", "a minus",
        "a 0", "a r", "a b t", "question_mark k", "question_mark p", "question_mark s", "question_mark w", "question_mark comma",
        "y y", "y o", "y n", "y r", "y t", "g p p", "g p o", "g p n", "g p t",
    )
    for path in (*old, *new):
        action = press_path(path.split())
        assert isinstance(action, str) and action, path
    assert press_path(["R"], reading=False, main=True) == "random"
    assert press_path(["t", "p"], reading=False, main=True) == "source('papers')"  # the tabs are categories
    assert press_path(["g", "t", "p"], reading=False, main=True) == "source('papers')"
    assert press_path(["v", "r"]) == "reading_log" and press_path(["n", "c"]) == "capture"
    # where an old path now means something new, the new meaning wins
    assert press_path(["n", "l"]) == "follow_link" and press_path(["a", "f"]) == "choose_font"
    assert press_path(["w", "l"]) == "language"


def test_old_and_new_paths_resolve_to_actions():
    """Every drawn entry and every alias runs an action_ of the app or of the screen it is for."""
    import lectern.app as app_module

    screens = {"Everywhere": (app_module.MainScreen, app_module.ReaderScreen), "Lists": (app_module.MainScreen,), "Reader": (app_module.ReaderScreen,)}
    for context, menu in [*leader.CONTEXTS, *leader.ALIAS_CONTEXTS]:
        for key, label, target in _leaves(menu):
            if target.startswith("source("):
                assert target[8:-2] in sources.SEARCHABLE or target[8:-2] in tabs.CATEGORIES, target
                continue
            if target in leader.OPTIONAL:
                continue  # drawn only once its action exists (pruned otherwise)
            name = target.split("(")[0]
            # common entries may be for one kind of screen (quote paragraph: the reader)
            assert hasattr(LecternApp, f"action_{name}") or any(hasattr(screen, f"action_{name}") for screen in screens[context]), (
                f"{context}: {label!r} → {target}"
            )


def test_leader_has_no_duplicate_keys():
    """A key written twice in one dict literal silently loses the first entry."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(leader))
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            seen = [k.value for k in node.keys if isinstance(k, ast.Constant)]
            doubled = {k for k in seen if seen.count(k) > 1}
            assert not doubled, f"line {node.lineno}: {doubled}"


def test_at_most_ten_entries_are_drawn_at_the_top():
    import lectern.app as app_module

    for reading, main in ((True, False), (False, True), (False, False)):
        menu = leader.menu_for(reading, main, (LecternApp, app_module.ReaderScreen if reading else app_module.MainScreen))
        assert len(menu) <= leader.MAX_TOP, (reading, main, list(menu))
    assert "x" in leader.menu_for(True) and "x" not in leader.menu_for(False, True)


def test_every_source_has_a_key_in_the_source_menu():
    targets = {target for _, _, target in _leaves(leader.main_go()["t"][1])}
    assert targets == {f"source({tab!r})" for tab in tabs.all_tabs()}  # every tab: categories and lone sources
    assert {source for tab in tabs.all_tabs() for source in tabs.members(tab)} == set(sources.SEARCHABLE)

    class App:
        def visible_tabs(self):
            return ["library", "arxiv"]

    assert {target for _, _, target in _leaves(leader.source_menu((App(),)))} == {"source('library')", "source('arxiv')"}


def test_no_key_means_two_things_in_lists_and_reader():
    """F1 lists keys per place; apart from moving about, a key does one thing everywhere."""
    import lectern.app as app_module

    lists = {}
    for entry in keys.binding_entries(app_module.MainScreen):
        for key in entry.keys.split(" / "):
            lists[key] = entry.action
    reader = {}
    for cls in (app_module.ReaderScreen, app_module.BookView):
        for entry in keys.binding_entries(cls):
            for key in entry.keys.split(" / "):
                reader.setdefault(key, entry.action)
    # q, esc, enter and moving about may differ: j k g G b, ctrl+f/b/d/u, pgup/pgdn, arrows, home/end,
    # s (jump to a place on the page), and the number keys (tabs; colours while selecting).
    moving = {"q", "esc", "enter", "j", "k", "h", "l", "g", "G", "b", "s", "up", "down", "left", "right", "home", "end",
              "pgup", "pgdn", "ctrl+f", "ctrl+b", "ctrl+d", "ctrl+u", "backspace", "tab", "shift+tab", *"123456789"}
    # r: download again — the catalogue in the lists, the text in the reader
    same = {("refresh", "reload")}
    for key in set(lists) & set(reader) - moving:
        a, b = lists[key], reader[key]
        assert a == b or (a, b) in same, f"{key}: {a} in the lists, {b} in the reader"
    assert reader["R"] == "toggle_aids" and lists["ctrl+r"] == "random" and "R" not in lists
    assert "p" not in reader and "f" not in reader and lists["p"] == "toggle_preview" and lists["f"] == "feeds"


def test_keys_come_from_the_bindings_and_menus():
    entries = keys.all_entries()
    found = {(e.context, e.keys): e for e in entries}
    assert found[("Lists", "ctrl+t / t")].action == "next_source"
    assert found[("Everywhere", "space f g")].description == "grep saved texts"
    assert found[("Reader", "/")].action == "search"
    assert found[("Everywhere", "space ? k")].action == "keys"
    assert found[("Everywhere", "f1")].action == "keys"
    assert keys.key_name("left_square_bracket") == "["
    assert keys.key_name("ctrl+full_stop") == "ctrl+."


async def test_leader_menu_layout_and_keys(app):
    async with app.run_test(size=(100, 30)):
        menu = leader.LeaderMenu(leader.COMMON, 100)
        groups = [k for k, v in leader.COMMON.items() if isinstance(v[1], dict)]
        assert menu._rows[0][0] == groups[0]  # groups first
        assert [] in menu._rows  # a blank line before the commands
        assert menu.key_at(0, 0) == groups[0]
        assert menu.key_at(menu._cell + 1, 0) == menu._rows[0][1]
        assert menu.key_at(0, 999) is None
        assert menu.press("f") == (False, None)
        assert menu.path == "space › find"
        assert menu.press("backspace") == (False, None)
        assert menu.path == "space"
        assert menu.press("backspace") == (True, None)


# -- in the app ---------------------------------------------------------------


async def test_leader_popup_shows_title_goes_back_and_is_clickable(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("down", "space")
        await pilot.pause()
        menu = app.screen.query_one(leader.LeaderMenu)
        assert menu.border_title == "space"
        await pilot.press("g")
        assert menu.border_title == "space › go to"
        await pilot.press("backspace")
        assert menu.border_title == "space"
        # a click on "go to", then one on "shelf"
        y, x = next((y, row.index("g")) for y, row in enumerate(menu._rows) if "g" in row)
        await pilot.click(menu, offset=(2 + x * menu._cell + 2, 1 + y))
        await pilot.pause()
        assert menu.border_title == "space › go to"
        y, x = next((y, row.index("s")) for y, row in enumerate(menu._rows) if "s" in row)
        await pilot.click(menu, offset=(2 + x * menu._cell + 2, 1 + y))
        await pilot.pause(0.2)
        assert is_shelf(app.screen)
        assert app._leader is None
        # home again from the menu
        await pilot.press("space", "g", "h")
        await pilot.pause(0.2)
        assert isinstance(app.screen, MainScreen)


async def test_source_tabs_are_clickable_and_reachable_from_the_menu(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause()
        main = app.screen
        await pilot.click("#sources #news")
        await pilot.pause(0.8)
        assert main.source == "news" and {"feeds", "hn"} <= set(main.members)
        await pilot.press("down", "space", "t", "p")
        await pilot.pause(0.8)
        assert main.source == "papers"
        assert main.query_one(Tabs).active == "papers"


async def test_source_tabs_shorten_rather_than_hide(app):
    async with app.run_test(size=(60, 30)) as pilot:
        await pilot.pause(0.2)
        tabs = app.screen.query_one(SourceTabs)
        labels = {tab.id: tab.label_text for tab in tabs.query("Tab")}
        assert "💻" in labels["code"] and "📰" in labels["news"]  # shortened, the emoji kept
        assert sum(cell_len(label) + 2 for label in labels.values()) <= 60
    wide = LecternApp(db_path=app.db_path)
    async with wide.run_test(size=(240, 30)) as pilot:
        await pilot.pause(0.2)
        tabs = wide.screen.query_one(SourceTabs)
        assert tabs.query_one("#reference").label_text.endswith("📖 Reference")
        assert tabs.query_one("#gutenberg").label_text == "1 📗 Gutenberg"  # its number key
        assert "Gutenberg" in str(tabs.query_one("#gutenberg").tooltip)


async def test_keys_screen_finds_and_runs_a_command(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("down", "f1")
        await pilot.pause(0.3)
        picker = app.screen
        assert isinstance(picker, PickerScreen) and picker.picker_title.startswith("Keys and commands")
        assert picker.items and picker.items[0].value.context in ("Lists", "Everywhere")
        await pilot.press(*"go shelf")
        await pilot.pause(0.4)
        assert picker.items[0].value.action == "open_shelf"
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert is_shelf(app.screen)


async def test_number_keys_switch_tabs(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("down", "3")
        await pilot.pause(0.8)
        assert app.screen.source == app.visible_tabs()[2] == "papers"


async def test_keys_screen_for_one_menu_branch(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("down", "space", "f", "question_mark")
        await pilot.pause(0.4)
        picker = app.screen
        assert isinstance(picker, PickerScreen)
        assert picker.items and all(item.value.keys.startswith("space f ") for item in picker.items)


async def test_keys_screen_says_where_a_key_works(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("down", "f1")
        await pilot.pause(0.3)
        await pilot.press(*"'Reading 'ruler")
        await pilot.pause(0.4)
        assert app.screen.items[0].value.context == "Reader"
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert isinstance(app.screen, MainScreen)  # not run here; a note says where


async def test_command_palette_lists_menu_commands_with_keys(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("down", "ctrl+p")
        await pilot.pause(0.3)
        assert isinstance(app.screen, CommandPalette)
        await pilot.press(*"go to shelf")
        await pilot.pause(0.6)
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert is_shelf(app.screen)


async def test_ctrl_p_moves_in_pickers_instead_of_opening_the_palette(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("down", "f1")
        await pilot.pause(0.3)
        picker = app.screen
        await pilot.press("ctrl+p")
        await pilot.pause()
        assert app.screen is picker
        assert picker.query_one("#choices").highlighted == len(picker.items) - 1


async def test_list_items_open_with_a_click(app):
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.press("slash", *"frank")
        await pilot.pause(0.4)
        results = app.screen.query_one(BookList)
        await pilot.click(results, offset=(4, 1))
        await pilot.pause(0.6)
        assert isinstance(app.screen, ReaderScreen)


async def test_welcome_once(app, monkeypatch):
    monkeypatch.setattr(welcome, "ENABLED", True)
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, welcome.WelcomeScreen)
        await pilot.press("x")
        await pilot.pause()
        assert isinstance(app.screen, MainScreen)
        assert app.catalog.get_meta(welcome.META_KEY, "") == "1"
        await pilot.press("down", "space", "question_mark", "w")
        await pilot.pause()
        assert isinstance(app.screen, welcome.WelcomeScreen)  # on demand, too
    again = LecternApp(db_path=app.db_path)
    async with again.run_test(size=(110, 32)) as pilot:
        await pilot.pause()
        assert isinstance(again.screen, MainScreen)


async def test_idle_activity_line_points_to_help(app):
    from lectern.app import IDLE_HINT, ActivityBar

    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause(0.3)
        bar = app.screen.query_one(ActivityBar)
        assert bar.has_class("idle")
        assert "F1" in IDLE_HINT


def test_room_for_chats_and_the_web():
    """k (AI chats) and o (open / web) fill in as the actions arrive; the rest stay hidden."""

    class App:
        def action_open_anything(self): ...
        def action_chat(self): ...
        def action_web_search(self): ...

    class Reader:
        def action_quote_to_chat(self): ...

    lists = leader.menu_for(False, True, (App(),))
    assert set(lists["k"][1]) == {"k"} and set(lists["o"][1]) == {"o", "w"}
    assert set(leader.menu_for(True, False, (App(), Reader()))["k"][1]) == {"k", "q"}
    assert "k" not in leader.menu_for(False, True, ())  # no chats yet: not drawn
    assert "y" not in leader.COMMON and leader.COMMON["g"][1]["p"][1] is leader.PLAYGROUND


async def test_a_paste_on_the_list_opens_an_address_or_searches_words(app, monkeypatch):
    from textual import events
    from textual.widgets import Input

    from lectern.app import is_location

    assert is_location("https://example.org/a") and is_location("arXiv:1706.03762") and is_location("10.1038/nature14539")
    assert not is_location("pride and prejudice") and not is_location("austen")
    opened = []
    monkeypatch.setattr(app, "open_location", opened.append)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, MainScreen) and not screen.query_one("#query", Input).has_focus
        screen.post_message(events.Paste(" https://example.org/page \n"))
        await pilot.pause()
        assert opened == ["https://example.org/page"]
        screen.post_message(events.Paste("pride\nand  prejudice"))
        await pilot.pause()
        box = screen.query_one("#query", Input)
        assert box.value == "pride and prejudice" and box.has_focus and opened == ["https://example.org/page"]
