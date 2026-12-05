"""App-wide commands of the interface, mixed into LecternApp.

They make every feature reachable from the leader menu and the command
palette, whichever screen is in front.
"""

from __future__ import annotations

from textual.app import App

from lectern.ui import commands, welcome


class Interface:
    """Mixed into LecternApp (before App)."""

    COMMANDS = App.COMMANDS | {commands.LecternCommands}

    def on_mount(self) -> None:
        if welcome.should_show(self) and not getattr(self, "location", None):
            self.push_screen(welcome.WelcomeScreen())  # type: ignore[attr-defined]

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        from lectern.picker import PickerScreen
        from lectern.terminal import TerminalPane

        # Pickers use ctrl+p to move up, as in Telescope.
        if action == "command_palette" and isinstance(self.screen, PickerScreen):  # type: ignore[attr-defined]
            return False
        # In an editor or a chat, ctrl+p and F1 are the program's (the app passes it every key anyway).
        if action in ("command_palette", "keys") and isinstance(self.focused, TerminalPane):  # type: ignore[attr-defined]
            return False
        return super().check_action(action, parameters)  # type: ignore[misc]

    # -- help ------------------------------------------------------------------

    def action_keys(self, branch: str = "") -> None:
        """Every key; a leader branch ("space f ") shows only its own."""
        commands.show_keys(self, branch=branch)

    def action_search_help(self) -> None:
        from lectern.app import SearchHelpScreen

        self.push_screen(SearchHelpScreen())  # type: ignore[attr-defined]

    def action_welcome(self) -> None:
        self.push_screen(welcome.WelcomeScreen())  # type: ignore[attr-defined]

    # -- places ----------------------------------------------------------------

    def _main(self):
        from lectern.app import MainScreen

        return next((s for s in self.screen_stack if isinstance(s, MainScreen)), None)  # type: ignore[attr-defined]

    def action_home(self) -> None:
        """Back to the lists, closing what is above them."""
        main = self._main()
        if main is None:
            return
        while self.screen is not main and len(self.screen_stack) > 1:  # type: ignore[attr-defined]
            self.pop_screen()  # type: ignore[attr-defined]

    def action_source(self, source: str) -> None:
        """The lists, on a tab: a category, or a source (its category's tab, if it has one)."""
        from lectern.ui import tabs

        main = self._main()
        if main is None:
            return
        tab = tabs.tab_for(source, self.visible_tabs())  # type: ignore[attr-defined]
        if tab is None:
            self.notify(f"The {tabs.name(source)} tab is hidden; show it in Settings › Tabs (,)")  # type: ignore[attr-defined]
            return
        self.action_home()
        from textual.widgets import Tabs

        main.query_one("#sources", Tabs).active = tab

    def action_tab_number(self, number: int) -> None:
        """The lists' n-th source tab, counted from 1."""
        main = self._main()
        if main is None or self.screen is not main:  # type: ignore[attr-defined]
            return
        from textual.widgets import Tab, Tabs

        tabs = list(main.query_one("#sources", Tabs).query(Tab))
        if 0 < number <= len(tabs) and tabs[number - 1].id:
            main.query_one("#sources", Tabs).active = tabs[number - 1].id

    def action_browse(self) -> None:
        from lectern.app import BrowseScreen

        self.push_screen(BrowseScreen())  # type: ignore[attr-defined]

    def action_feeds(self) -> None:
        from lectern.app import FeedsScreen

        self.push_screen(FeedsScreen())  # type: ignore[attr-defined]

    def action_language(self) -> None:
        main = self._main()
        if main is not None:
            main.action_language()

    def action_refresh(self) -> None:
        from lectern.app import CatalogScreen

        self.push_screen(CatalogScreen(), self._after_catalog)  # type: ignore[attr-defined]

    def action_random(self) -> None:
        self.notify("Random texts come from the tab in front: go to the lists first (space g h), then ctrl+r")  # type: ignore[attr-defined]
