import imaplib
import re
import subprocess
from datetime import date
from email.message import EmailMessage

import pytest

from lectern import mail, notes, paths, query, sources


# -- a fake IMAP server ------------------------------------------------------


def message(
    uid: int, subject: str, sender: str, when: str, html: str = "", plain: str = "", attachment: bool = False, newsletter: bool = True,
) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = "me@example.org"
    msg["Date"] = when
    msg["Message-ID"] = f"<{subject.replace(' ', '.')}@example>"
    if newsletter:
        msg["List-Unsubscribe"] = "<https://news.example/unsubscribe?u=1>"
    if plain:
        msg.set_content(plain)
    if html:
        if plain:
            msg.add_alternative(html, subtype="html")
        else:
            msg.set_content(html, subtype="html")
    if attachment:
        msg.add_attachment(b"%PDF-1.4 data", maintype="application", subtype="pdf", filename="report.pdf")
    return msg.as_bytes()


NEWSLETTER = """<html><head><style>p{color:red}</style></head><body>
<span style="display:none">preheader you should not see</span>
<table role="presentation"><tr><td>
<h1>Weekly digest</h1>
<p>First story about <a href="https://example.com/one">language models</a>.</p>
<table><tr><td><p>Second story, in a nested table.</p></td><td><a href="https://example.com/two">Read more</a></td></tr></table>
</td></tr></table></body></html>"""

MAILBOX = {
    "INBOX": {
        3: message(3, "Lunch on Friday?", "Ada Lovelace <ada@example.org>", "Mon, 01 Dec 2026 12:00:00 +0000",
                   plain="Shall we?\nSee https://example.org/menu for the menu.\n", newsletter=False),
        7: message(7, "Weekly digest", "The Batch <news@example.com>", "Thu, 04 Dec 2026 08:30:00 +0000",
                   html=NEWSLETTER, plain="text version", attachment=True),
    },
    "Newsletters": {
        5: message(5, "Weekly digest", "The Batch <news@example.com>", "Thu, 04 Dec 2026 08:30:00 +0000", plain="labelled too"),
        2: message(2, "Older news", "Paper Digest <digest@example.com>", "Sat, 01 Nov 2026 08:00:00 +0000", plain="Old."),
    },
}


class FakeIMAP:
    instances: list["FakeIMAP"] = []
    password = "app-password"

    def __init__(self, host, port=993, ssl_context=None, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.commands: list[tuple] = []
        self.readonly = None
        self.folder = None
        self.logged_out = False
        self.noops = 0
        FakeIMAP.instances.append(self)

    def login(self, user, password):
        self.commands.append(("LOGIN", user))
        if password != self.password:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials")
        return "OK", [b"logged in"]

    def select(self, mailbox, readonly=False):
        self.commands.append(("SELECT", mailbox, readonly))
        name = mailbox.strip('"')
        if name not in MAILBOX:
            return "NO", [b"Mailbox does not exist"]
        self.folder, self.readonly = name, readonly
        return "OK", [str(len(MAILBOX[name])).encode()]

    def response(self, code):
        return code, [b"4242"]

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren) "/" "Newsletters"', b'(\\Noselect) "/" "[Gmail]"']

    def uid(self, command, *args):
        self.commands.append(("UID", command, *args))
        assert command in ("SEARCH", "FETCH"), "the reader must never change the mailbox"
        box = MAILBOX[self.folder]
        if command == "SEARCH":
            found = []
            text = " ".join(args)
            for uid, raw in box.items():
                head = raw.decode()
                ok = True
                for key, value in re.findall(r'(FROM|SUBJECT) "([^"]*)"', text):
                    line = re.search(rf"^{key.title()}: (.*)$", head, re.M).group(1)
                    ok &= value.lower() in line.lower()
                if ok:
                    found.append(uid)
            return "OK", [" ".join(map(str, sorted(found))).encode()]
        uids, what = args
        assert "PEEK" in what or what == "(RFC822.SIZE)", "bodies are fetched with BODY.PEEK only"
        data = []
        for uid in map(int, uids.split(",")):
            raw = box.get(uid)
            if raw is None:
                continue
            if what == "(RFC822.SIZE)":
                data.append(f"{uid} (UID {uid} RFC822.SIZE {len(raw)})".encode())
                continue
            body = raw.split(b"\n\n", 1)[0] + b"\n\n" if "HEADER.FIELDS" in what else raw
            meta = f'{uid} (UID {uid} INTERNALDATE "01-Dec-2026 12:00:00 +0000" RFC822.SIZE {len(raw)} BODY[] {{{len(body)}}}'
            data += [(meta.encode(), body), b")"]
        return "OK", data

    def noop(self):
        self.noops += 1
        return ("NO", [b"gone"]) if self.logged_out else ("OK", [b""])

    def __getattr__(self, name):
        # store, copy, move, expunge, append, delete…: anything that changes the mailbox
        def forbidden(*args, **kwargs):
            self.commands.append(("FORBIDDEN", name))
            raise AssertionError(f"the reader must never call {name}")

        return forbidden

    def logout(self):
        self.logged_out = True
        return "BYE", [b""]


@pytest.fixture
def imap(monkeypatch):
    FakeIMAP.instances = []
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(mail, "keychain", lambda: "session")
    mail._session.clear()
    mail.close_all()
    yield FakeIMAP
    mail.close_all()
    mail._session.clear()
    for server in FakeIMAP.instances:
        assert server.logged_out
        assert all(c[0] != "FORBIDDEN" for c in server.commands)
        assert all(c[1] in ("SEARCH", "FETCH") for c in server.commands if c[0] == "UID")


@pytest.fixture
def account(conn, imap):
    store = mail.Accounts(conn)
    account = mail.Account("imap.example.org", "me@example.org", 993, ("INBOX", "Newsletters"), "Work")
    store.add(account)
    mail.set_password(account.id, FakeIMAP.password)
    return account


# -- accounts and passwords ---------------------------------------------------


def test_accounts_are_stored_without_passwords(conn, imap):
    store = mail.Accounts(conn)
    first = mail.Account("imap.example.org", "reader", 993, mail.parse_folders("INBOX, Newsletters, INBOX"))
    store.add(first)
    store.add(mail.Account("imap.gmail.com", "me@gmail.com"))
    assert first.folders == ("INBOX", "Newsletters")
    assert [a.host for a in store.list()] == ["imap.example.org", "imap.gmail.com"]
    assert mail.set_password(first.id, "secret") == mail.KEYCHAIN_NAMES["session"]
    dump = "\n".join(str(tuple(row)) for row in conn.execute("SELECT * FROM meta"))
    assert "secret" not in dump
    store.remove(first.id)
    assert [a.host for a in mail.configured()] == ["imap.gmail.com"]


def test_macos_keychain(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        if command[1] != "-i":
            assert kwargs.get("stdin") == subprocess.DEVNULL
        output = "hunter2\n" if command[1] == "find-generic-password" else ""
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(mail, "keychain", lambda: "macos")
    monkeypatch.setattr(mail.subprocess, "run", run)
    mail._session.clear()
    assert mail.set_password("me@host:993", "hunter2") == "the macOS Keychain"
    assert mail.get_password("me@host:993") == "hunter2"
    mail.forget_password("me@host:993")
    assert [c[0][1] for c in calls] == ["-i", "find-generic-password", "delete-generic-password"]
    assert calls[0][0] == ["security", "-i"]
    assert calls[0][1]["input"].startswith('add-generic-password -U -s "lectern-mail" -a "me@host:993" ')
    assert not mail._session


def test_macos_keychain_password_never_in_argv(monkeypatch):
    password = 'pa ss"wo\\rd\'x'
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(mail, "keychain", lambda: "macos")
    monkeypatch.setattr(mail.subprocess, "run", run)
    mail._session.clear()
    assert mail.set_password("acct", password) == "the macOS Keychain"
    (command, kwargs), = calls
    assert not any(password in arg or "pa ss" in arg for arg in command)
    assert kwargs["input"].endswith(' -w "pa ss\\"wo\\\\rd\'x"\n')


def test_macos_keychain_refuses_a_line_break_on_stdin(monkeypatch):
    monkeypatch.setattr(mail, "keychain", lambda: "macos")
    monkeypatch.setattr(mail.subprocess, "run", lambda *a, **k: pytest.fail("ran security"))
    mail._session.clear()
    assert mail.set_password("acct", "a\nb") == mail.KEYCHAIN_NAMES["session"]


def test_secret_tool_gets_the_password_on_stdin(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "pw" if command[1] == "lookup" else "", "")

    monkeypatch.setattr(mail, "keychain", lambda: "secret-tool")
    monkeypatch.setattr(mail.subprocess, "run", run)
    mail._session.clear()
    mail.set_password("acct", "pw")
    assert "pw" not in calls[0][0] and calls[0][1]["input"] == "pw"
    assert mail.get_password("acct") == "pw"


def test_a_failing_keychain_keeps_the_password_for_the_session(monkeypatch):
    monkeypatch.setattr(mail, "keychain", lambda: "macos")
    monkeypatch.setattr(mail.subprocess, "run", lambda command, **kw: subprocess.CompletedProcess(command, 1, "", "denied"))
    mail._session.clear()
    assert mail.set_password("acct", "pw") == mail.KEYCHAIN_NAMES["session"]
    assert mail.get_password("acct") == "pw"
    mail._session.clear()


# -- searching ------------------------------------------------------------------


def test_criteria_follow_the_query_language():
    q = query.parse('author:ada title:"lunch plans" pasta -spam date:2026-11..2026-12', today=date(2026, 12, 5))
    keys, local = mail.criteria(q)
    assert keys == [
        'FROM "ada"', 'SUBJECT "lunch plans"', 'TEXT "pasta"', 'NOT TEXT "spam"', "SINCE 1-Nov-2026", "BEFORE 1-Jan-2027",
    ]
    assert not local
    keys, local = mail.criteria(query.parse("title:café"))
    assert keys == ["ALL"] and local[0].words == ("café",)


def test_folder_names_in_modified_utf7():
    assert mail.imap_utf7("INBOX") == "INBOX"
    assert mail.imap_utf7("Entwürfe") == "Entw&APw-rfe"
    assert mail.imap_utf7("A&B") == "A&-B"
    assert mail._from_utf7("Entw&APw-rfe") == "Entwürfe"


def test_newest_messages_read_only(account, imap):
    books = sources.search(sources.MAIL, "")
    # newsletters first; the copy of the digest under another label only once
    assert [b.title for b in books] == ["Weekly digest", "Older news", "Lunch on Friday?"]
    digest = books[0]
    assert digest.source == "mail" and digest.authors == "The Batch" and digest.issued == "2026-12-04"
    assert digest.url == digest.key == "imap://me%40example.org@imap.example.org:993/INBOX;UIDVALIDITY=4242/;UID=7"
    assert "Folder: INBOX — Work" in digest.summary
    assert digest.subjects.endswith("· INBOX · newsletter") and "kB" in digest.subjects
    assert len(imap.instances) == 1  # one connection per account, kept for the next search
    sources.search(sources.MAIL, "sort:new")
    assert len(imap.instances) == 1 and imap.instances[0].noops == 1
    assert [b.title for b in sources.search(sources.MAIL, "sort:new")][:2] == ["Weekly digest", "Lunch on Friday?"]
    for server in imap.instances:
        selects = [c for c in server.commands if c[0] == "SELECT"]
        assert selects and all(c[2] is True for c in selects)


def test_search_on_the_server(account, imap):
    books = sources.search(sources.MAIL, "author:ada")
    assert [b.title for b in books] == ["Lunch on Friday?"]
    assert ("UID", "SEARCH", 'FROM "ada"') in imap.instances[-1].commands


def test_a_wrong_password_is_reported(conn, imap):
    store = mail.Accounts(conn)
    bad = mail.Account("imap.gmail.com", "me@gmail.com")
    store.add(bad)
    mail.set_password(bad.id, "my usual password")
    with pytest.raises(mail.MailError, match="app password"):
        mail.search(None, "")


def test_no_password_asks_for_one(conn, imap):
    store = mail.Accounts(conn)
    store.add(mail.Account("imap.example.org", "nobody"))
    with pytest.raises(mail.MailError, match="no password"):
        mail.search(None, "")


def test_a_missing_folder_is_a_warning(conn, imap):
    store = mail.Accounts(conn)
    account = mail.Account("imap.example.org", "me", 993, ("INBOX", "Nope"))
    store.add(account)
    mail.set_password(account.id, FakeIMAP.password)
    warnings = []
    books = mail.search(None, "", warn=warnings.append)
    assert len(books) == 2 and "Nope" in warnings[0]


def test_never_changes_the_mailbox(account, imap):
    books = mail.search(None, "")
    for book in books:
        mail.fetch_text(book.key)
    commands = [c for server in imap.instances for c in server.commands]
    assert not [c for c in commands if c[0] == "FORBIDDEN"]
    verbs = {c[1] for c in commands if c[0] == "UID"}
    assert verbs <= {"SEARCH", "FETCH"}
    assert all(c[2] is True for c in commands if c[0] == "SELECT")  # EXAMINE
    for c in commands:
        assert not any(word in " ".join(map(str, c)).upper() for word in ("STORE", "COPY", "EXPUNGE", "APPEND", "\\SEEN"))


def test_a_dead_connection_is_replaced(account, imap):
    mail.search(None, "")
    imap.instances[0].logout()  # the server hung up while idle
    assert mail.search(None, "")
    assert len(imap.instances) == 2


def test_keychain_dialog_timeout_is_not_a_failed_login(monkeypatch):
    def run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(mail, "keychain", lambda: "macos")
    monkeypatch.setattr(mail.subprocess, "run", run)
    mail._session.clear()
    with pytest.raises(mail.KeychainWaiting, match="approve the dialog"):
        mail.get_password("acct")


def test_list_folders(account, imap):
    assert mail.list_folders(account) == ["INBOX", "Newsletters"]


# -- reading ------------------------------------------------------------------


def test_newsletter_reads_as_text_with_links_and_attachments(account, imap, tmp_path):
    book = sources.search(sources.MAIL, "title:weekly")[0]
    path = sources.fetch(book, tmp_path / "message.txt")
    content = path.read_text()
    assert content.startswith("Weekly digest\n\n  From: The Batch <news@example.com>")
    assert "Unsubscribe: https://news.example/unsubscribe?u=1" in content
    assert "First story about language models [1]." in content
    assert "Second story, in a nested table." in content
    assert "preheader" not in content and "color:red" not in content
    links = content.split("LINKS", 1)[1]
    assert "1. https://example.com/one" in links and "2. https://example.com/two" in links
    assert "report.pdf — application/pdf" in content
    html = mail.html_path(path).read_text()
    assert "Weekly digest" in html and "<table" in html
    fetches = [c for server in imap.instances for c in server.commands if c[:2] == ("UID", "FETCH")]
    assert all("PEEK" in c[3] or c[3] == "(RFC822.SIZE)" for c in fetches)


def test_plain_message_lists_its_links(account, imap):
    book = next(b for b in mail.search(None, "") if b.title.startswith("Lunch"))
    content = mail.fetch_text(book.key)
    assert "Shall we?" in content
    assert content.rstrip().endswith("1. https://example.org/menu")


def test_a_renumbered_folder_is_noticed(account, imap):
    key = mail.message_key(account, "INBOX", 1, 7)
    with pytest.raises(sources.BookNotAvailable, match="renumbered"):
        mail.fetch_text(key)


# -- sending out ---------------------------------------------------------------


def test_mailto_url():
    url = mail.mailto_url("Notes on “Emma”", "line one\nline two & more", "friend@example.org")
    assert url.startswith("mailto:friend@example.org?subject=Notes%20on%20%E2%80%9CEmma%E2%80%9D&body=")
    assert "line%20one%0D%0Aline%20two%20%26%20more" in url
    long = mail.mailto_url("x", "a" * (mail.MAILTO_LIMIT * 2))
    assert len(long) < mail.MAILTO_LIMIT + 200


def test_compose_with_mail_app(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["stdin"] == subprocess.DEVNULL
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(mail.subprocess, "run", run)
    assert mail.compose("Subject", "Body", "a@b.c", via="mailapp") == "Mail.app"
    assert calls[0][0] == "osascript" and calls[0][-3:] == ["Subject", "Body", "a@b.c"]
    assert "visible:true" in calls[0][2]


def test_long_bodies_go_to_mail_app(monkeypatch):
    calls = []
    monkeypatch.setattr(mail, "has_mail_app", lambda: True)
    monkeypatch.setattr(mail.subprocess, "run", lambda command, **kw: calls.append(command) or subprocess.CompletedProcess(command, 0, "", ""))
    monkeypatch.setattr(mail, "_open_url", lambda url: pytest.fail("mailto would cut the body"))
    body = 'He said "quoted" \\ and more. ' * 200
    assert mail.compose("S", body, via="mailto") == "Mail.app"
    assert calls[0][-2] == body  # an argument, not spliced into the script


def test_compose_falls_back_to_mailto(monkeypatch):
    opened = []
    monkeypatch.setattr(mail.subprocess, "run", lambda command, **kw: subprocess.CompletedProcess(command, 1, "", "no"))
    monkeypatch.setattr(mail, "_open_url", opened.append)
    assert mail.compose("S", "B", via="mailapp") == "mailto"
    assert mail.compose("S", "B", via="mailto") == "mailto"
    assert opened == ["mailto:?subject=S&body=B"] * 2


# -- in the app ----------------------------------------------------------------


@pytest.fixture
def app(catalog, tmp_path, monkeypatch, imap):
    from lectern import starts
    from lectern.app import LecternApp

    def first_page(source, topics, language="en", tick=None, subscriptions=None, warn=None, deadline=None):
        if source == sources.GUTENBERG:
            return starts.Start()
        return starts.Start(sources.search(source, "", language, tick, subscriptions, warn))

    monkeypatch.setattr(starts, "first_page", first_page)
    monkeypatch.setenv("LECTERN_DATA", str(tmp_path))
    return LecternApp(db_path=tmp_path / "catalog.db")


async def test_mail_tab_reads_and_emails_a_quote(app, monkeypatch):
    from lectern.app import BookList, ReaderScreen

    sent = []
    monkeypatch.setattr(mail, "compose", lambda subject, body, to="", via="auto": sent.append((subject, body)) or "mailto")
    async with app.run_test(size=(110, 30)) as pilot:
        account = mail.Account("imap.example.org", "me@example.org", 993, ("INBOX",))
        app.mail_accounts.add(account)
        mail.set_password(account.id, FakeIMAP.password)
        app.screen.sync_tabs()  # the Mail tab appears once there is an account
        await pilot.pause(0.3)
        for _ in range(20):
            if app.screen.source == sources.MAIL:
                break
            await pilot.press("ctrl+t")
        for _ in range(40):
            await pilot.pause(0.1)
            if app.screen.query_one(BookList).books:
                break
        assert [b.title for b in app.screen.query_one(BookList).books] == ["Weekly digest", "Lunch on Friday?"]
        app.screen.query_one(BookList).focus()
        await pilot.press("enter")
        for _ in range(40):
            await pilot.pause(0.1)
            if isinstance(app.screen, ReaderScreen) and app.screen.view.paras:
                break
        assert isinstance(app.screen, ReaderScreen)
        assert paths.book_path(app.screen.book.id).is_file()  # kept for reading offline
        app.action_mail_selection()
        await pilot.pause(0.3)
        assert sent and sent[0][0] == "From “Weekly digest”"
        opened = []
        monkeypatch.setattr(notes, "open_url", opened.append)
        app.action_mail_open_html()
        assert opened and opened[0].startswith("file://") and opened[0].endswith(".mail.html")
        app.action_mail()  # space M m: back to the Mail tab
        await pilot.pause(0.2)
        assert app.screen.source == sources.MAIL and not isinstance(app.screen, ReaderScreen)


async def test_mail_accounts_screen(app):
    from lectern.mailscreen import AccountScreen, MailScreen

    async with app.run_test(size=(110, 40)) as pilot:
        app.action_mail_accounts()
        await pilot.pause()
        assert isinstance(app.screen, MailScreen)
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, AccountScreen)
        screen = app.screen
        screen.query_one("#host").value = "imap.example.org"
        screen.query_one("#user").value = "me@example.org"
        screen.query_one("#folders").value = "INBOX, Newsletters"
        screen.query_one("#password").value = FakeIMAP.password
        screen.query_one("#password").focus()
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert isinstance(app.screen, MailScreen)
        assert app.mail_accounts.list() == [mail.Account("imap.example.org", "me@example.org", 993, ("INBOX", "Newsletters"))]
        assert mail.get_password("me@example.org@imap.example.org:993") == FakeIMAP.password
        await pilot.press("d")
        await pilot.pause()
        assert app.mail_accounts.list() == []
