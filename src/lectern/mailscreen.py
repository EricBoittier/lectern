"""The screens for mail accounts, and the app's "email this" actions."""

from __future__ import annotations

import subprocess
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import Footer, Header, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from lectern import citation, mail
from lectern.annotations import span_text
from lectern.catalog import Book


def _store(app) -> mail.Accounts:
    store = getattr(app, "mail_accounts", None)
    if store is None:
        store = app.mail_accounts = mail.Accounts(app.conn)
    return store


class AccountScreen(ModalScreen["tuple[mail.Account, str] | None"]):
    """Asks for the settings of an account and its password."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    DEFAULT_CSS = """
    AccountScreen { align: center middle; }
    AccountScreen > Vertical {
        width: 84; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    AccountScreen .hint { color: $text-muted; }
    """

    def __init__(self, account: mail.Account | None = None) -> None:
        super().__init__()
        self.account = account

    def compose(self) -> ComposeResult:
        account = self.account
        with Vertical():
            yield Label("IMAP server")
            yield Input(account.host if account else "", placeholder="imap.gmail.com  or  imap.example.org", id="host")
            yield Label("Port (993: TLS; 143: STARTTLS)")
            yield Input(str(account.port) if account else "993", id="port", type="integer")
            yield Label("User name")
            yield Input(account.user if account else "", placeholder="you@gmail.com", id="user")
            yield Label("Folders or Gmail labels to show, separated by commas")
            yield Input(", ".join(account.folders) if account else "INBOX", placeholder="INBOX, Newsletters", id="folders")
            yield Label("Name (optional)")
            yield Input(account.name if account else "", id="name")
            yield Label(f"Password (kept in {mail.KEYCHAIN_NAMES[mail.keychain()]}; empty: keep the one known)")
            yield Input("", password=True, id="password")
            yield Static(mail.APP_PASSWORD_HINT, classes="hint")
            yield Static(
                "Gmail: name labels (INBOX, Newsletters); “[Gmail]/All Mail” repeats every labelled message. "
                "Reading is read-only: nothing is marked as read, moved or deleted.", classes="hint",
            )
            yield Static("enter saves and tests the connection, esc cancels", classes="hint")

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        value = {field.id: field.value.strip() for field in self.query(Input) if field.id}
        if not value["host"] or not value["user"]:
            self.notify("The server and the user name are needed", severity="error")
            return
        try:
            port = int(value["port"] or 993)
        except ValueError:
            port = 0
        if not 0 < port < 65536:
            self.notify("That is not a port number", severity="error")
            return
        host = value["host"].removeprefix("imaps://").removeprefix("imap://").strip("/")
        account = mail.Account(host, value["user"], port, mail.parse_folders(value["folders"]), value["name"])
        self.dismiss((account, self.query_one("#password", Input).value))


class PasswordScreen(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    DEFAULT_CSS = """
    PasswordScreen { align: center middle; }
    PasswordScreen > Vertical {
        width: 80; max-width: 95%; height: auto; border: round $primary; background: $surface; padding: 1 2;
    }
    PasswordScreen .hint { color: $text-muted; }
    """

    def __init__(self, account: mail.Account) -> None:
        super().__init__()
        self.account = account

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(f"Password for {self.account.label}")
            yield Input("", password=True, id="password")
            yield Static(f"Kept in {mail.KEYCHAIN_NAMES[mail.keychain()]}. {mail.APP_PASSWORD_HINT}", classes="hint")

    @on(Input.Submitted)
    def _on_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value or None)


class MailScreen(Screen):
    """Manages the mail accounts read in the Mail tab."""

    TITLE = "Mail accounts"

    BINDINGS = [
        Binding("escape,q", "close", "Back"),
        Binding("a", "add", "Add account"),
        Binding("e", "edit", "Edit"),
        Binding("p", "password", "Password"),
        Binding("t", "test", "Test, list folders"),
        Binding("c", "composer", "Send with…"),
        Binding("d", "delete", "Remove"),
    ]

    DEFAULT_CSS = """
    MailScreen OptionList { height: 1fr; margin: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }
    MailScreen #mail-hint { height: auto; margin: 0 2; color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        from lectern.app import ActivityBar  # the app module imports this one

        yield Header(show_clock=True)
        yield OptionList(id="accounts")
        yield Static("", id="mail-hint")
        yield ActivityBar()
        yield Footer()

    def on_mount(self) -> None:
        self.reload()
        self.query_one(OptionList).focus()

    @property
    def store(self) -> mail.Accounts:
        return _store(self.app)

    def reload(self) -> None:
        self.accounts = self.store.list()
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options([
            Option(Text.assemble(a.label, (f"  {a.host}:{a.port}  {', '.join(a.folders)}", "dim"))) for a in self.accounts
        ])
        if self.accounts:
            options.highlighted = 0
        composer = mail.COMPOSERS.get(self.store.get_meta("mail_composer", "auto"), "automatic")
        self.query_one("#mail-hint", Static).update(
            f"{mail.APP_PASSWORD_HINT}\nEmails go out through: {composer} (c changes it). Passwords: {mail.KEYCHAIN_NAMES[mail.keychain()]}."
        )
        self.sub_title = f"{len(self.accounts)} accounts" if self.accounts else "press a to add an account"

    def _current(self) -> mail.Account | None:
        index = self.query_one(OptionList).highlighted
        return self.accounts[index] if index is not None and 0 <= index < len(self.accounts) else None

    def _changed(self) -> None:
        """Forget mail searches made with the old settings."""
        found = getattr(self.app, "found", {})
        for key in [key for key in found if key and key[0] == mail.SOURCE]:
            del found[key]
        mail.close_all()
        self.reload()

    def action_close(self) -> None:
        self.app.pop_screen()
        main = self.app.screen
        if getattr(main, "source", None) == mail.SOURCE and hasattr(main, "refresh_results"):
            main.refresh_results()

    def action_add(self, account: mail.Account | None = None) -> None:
        def done(result: tuple[mail.Account, str] | None) -> None:
            if not result:
                return
            new, password = result
            if account and account.id != new.id:
                self.store.remove(account.id)
                if not password:
                    password = mail.get_password(account.id) or ""
                mail.forget_password(account.id)
            self.store.add(new)
            if password:
                self.notify(f"Password kept in {mail.set_password(new.id, password)}")
            self._changed()
            self.test(new)

        self.app.push_screen(AccountScreen(account), done)

    def action_edit(self) -> None:
        account = self._current()
        if account:
            self.action_add(account)

    def action_password(self) -> None:
        account = self._current()
        if account is None:
            return

        def done(password: str | None) -> None:
            if password:
                self.notify(f"Password kept in {mail.set_password(account.id, password)}")
                self._changed()

        self.app.push_screen(PasswordScreen(account), done)

    def action_test(self) -> None:
        account = self._current()
        if account:
            self.test(account)

    @work(thread=True, exclusive=True, group="mail-test")
    def test(self, account: mail.Account) -> None:
        self.app.call_from_thread(setattr, self, "sub_title", f"connecting to {account.host}…")
        try:
            folders = mail.list_folders(account)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.app.call_from_thread(self.notify, f"{account.label}: {exc}", severity="error", timeout=10)
            self.app.call_from_thread(setattr, self, "sub_title", "the connection failed")
            return
        missing = [folder for folder in account.folders if folder not in folders]
        shown = ", ".join(folders[:40]) + (" …" if len(folders) > 40 else "")
        message = f"{account.label} works. Folders: {shown}"
        if missing:
            message += f"\nNot found: {', '.join(missing)}"
        self.app.call_from_thread(self.notify, message, severity="warning" if missing else "information", timeout=15)
        self.app.call_from_thread(setattr, self, "sub_title", f"{account.label}: connected")

    def action_composer(self) -> None:
        names = list(mail.COMPOSERS)
        current = self.store.get_meta("mail_composer", "auto")
        chosen = names[(names.index(current) + 1) % len(names) if current in names else 0]
        self.store.set_meta("mail_composer", chosen)
        self.reload()

    def action_delete(self) -> None:
        account = self._current()
        if account:
            self.store.remove(account.id)
            mail.forget_password(account.id)
            self.notify(f"Removed {account.label} and its password")
            self._changed()


class MailActions:
    """The app's "email this" actions; mixed into the app class."""

    def action_mail_accounts(self) -> None:
        self.push_screen(MailScreen())  # type: ignore[attr-defined]

    def action_mail(self) -> None:
        """Go to the Mail tab of the search screen."""
        from textual.widgets import Tabs

        stack = list(self.screen_stack)  # type: ignore[attr-defined]
        main = next((screen for screen in stack if screen.query(Tabs) and hasattr(screen, "refresh_results")), None)
        if main is None:
            return
        if not main.query(f"#sources #{mail.SOURCE}"):  # no account yet, or the tab hidden in Settings
            self.notify("The Mail tab appears once there is an account: add one here")  # type: ignore[attr-defined]
            self.action_mail_accounts()
            return
        while self.screen is not main:  # type: ignore[attr-defined]
            self.pop_screen()  # type: ignore[attr-defined]
        main.query_one("#sources", Tabs).active = mail.SOURCE

    def action_mail_open_html(self) -> None:
        """Open the HTML version of the message being read in the browser."""
        from lectern import notes, paths

        book = self._listed_book()
        if book is None or book.source != mail.SOURCE:
            self.notify("Open a message of the Mail tab first")  # type: ignore[attr-defined]
            return
        path = mail.html_path(paths.book_path(book.id))
        if not path.is_file():
            self.notify("This message has no HTML version (r in the reader downloads it again)")  # type: ignore[attr-defined]
            return
        try:
            notes.open_url(path.resolve().as_uri())
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.notify(f"Could not open the browser: {exc}", severity="error")  # type: ignore[attr-defined]

    def _reading(self) -> tuple[object, Book] | None:
        screen = self.screen  # type: ignore[attr-defined]
        book = getattr(screen, "book", None)
        if isinstance(book, Book) and hasattr(screen, "view"):
            return screen, book
        return None

    def _listed_book(self) -> Book | None:
        reading = self._reading()
        if reading:
            return reading[1]
        current = getattr(self.screen, "current_book", None)  # type: ignore[attr-defined]
        return current() if callable(current) else None

    def send_mail(self, subject: str, body: str, to: str = "") -> None:
        """Open a message in the mail program; the user checks it and sends."""
        store = _store(self)
        via = store.get_meta("mail_composer", "auto")
        if len(body) > mail.MAILTO_LIMIT:
            self.copy_to_clipboard(body)  # type: ignore[attr-defined]
        self._compose(subject, body, to, via)

    @work(thread=True, group="mail-compose")
    def _compose(self, subject: str, body: str, to: str, via: str) -> None:
        try:
            used = mail.compose(subject, body, to, via)
        except OSError as exc:
            self.call_from_thread(self.notify, f"Could not start an email: {exc}", severity="error", timeout=8)  # type: ignore[attr-defined]
            return
        where = "Mail" if used == "Mail.app" else "your mail program"
        self.call_from_thread(self.notify, f"A new message is open in {where}: check it and press send")  # type: ignore[attr-defined]

    @staticmethod
    def _signature(book: Book) -> str:
        who = f", {book.authors}" if book.authors else ""
        url = f"\n{book.url}" if book.source != mail.SOURCE else ""
        return f"— {book.short_title}{who}{url}"

    def action_mail_selection(self) -> None:
        """Email the selection, else the paragraph at the top, else the listed text."""
        reading = self._reading()
        if reading is None:
            book = self._listed_book()
            if book is None:
                self.notify("Open or choose a text first")  # type: ignore[attr-defined]
                return
            summary = f"\n\n{book.summary}" if book.summary and book.source != mail.SOURCE else ""
            self.send_mail(book.short_title, f"{book.label()}\n{book.url}{summary}\n")
            return
        screen, book = reading
        view = screen.view  # type: ignore[attr-defined]
        paras = getattr(view, "paras", None)
        if not paras:
            self.notify("The text is not loaded yet")  # type: ignore[attr-defined]
            return
        selection = view.selection if getattr(view, "anchor", None) else None
        if selection:
            quote = span_text(paras, *selection)
        else:
            para = view.top_paragraph
            quote = paras[para]
        quote = " ".join(quote.split())
        if not quote:
            return
        self.send_mail(f"From “{book.short_title}”", f"“{quote}”\n\n{self._signature(book)}\n")

    def action_mail_notes(self) -> None:
        """Email the highlights and notes of the text being read."""
        book = self._listed_book()
        if book is None:
            self.notify("Open or choose a text first")  # type: ignore[attr-defined]
            return
        notes_ = self.notes  # type: ignore[attr-defined]
        try:
            path = notes_.push(book)
            content = path.read_text(encoding="utf-8") if path else ""
        except OSError as exc:
            self.notify(f"Could not read the notes: {exc}", severity="error")  # type: ignore[attr-defined]
            return
        if not content.strip():
            self.notify("This text has no notes or highlights yet")  # type: ignore[attr-defined]
            return
        self.send_mail(f"Notes on “{book.short_title}”", f"{_without_front_matter(content)}\n\n{self._signature(book)}\n")

    def action_mail_notebook(self) -> None:
        """Email the notebook note that quotes go to."""
        path: Path | None = getattr(self, "notebook_path", None)
        if path is None or not path.is_file():
            self.notify("No notebook note is open: space n o chooses one")  # type: ignore[attr-defined]
            return
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as exc:
            self.notify(f"Could not read the note: {exc}", severity="error")  # type: ignore[attr-defined]
            return
        self.send_mail(path.stem, _without_front_matter(content) + "\n")

    def action_mail_bibtex(self) -> None:
        """Email the BibTeX of the text being read or chosen."""
        book = self._listed_book()
        if book is None:
            self.notify("Open or choose a text first")  # type: ignore[attr-defined]
            return
        try:
            entry = citation.bibliography([citation.from_book(book)])
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.notify(f"Could not make BibTeX: {exc}", severity="error")  # type: ignore[attr-defined]
            return
        self.send_mail(f"BibTeX: {book.short_title}", entry)


def _without_front_matter(content: str) -> str:
    if content.startswith("---\n"):
        end = content.find("\n---", 4)
        if end >= 0:
            return content[end + 4:].lstrip("\n")
    return content
