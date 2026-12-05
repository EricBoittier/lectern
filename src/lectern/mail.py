"""Email: newsletters and messages read over IMAP, and sending things out.

Reading is strictly read-only: folders are opened with EXAMINE (``readonly``)
and bodies fetched with ``BODY.PEEK``, so nothing is marked as read. Passwords
live in the macOS Keychain or the Secret Service (``secret-tool``), else only
in memory for the session; never in the database or a file.

Sending needs no password at all: ``compose`` opens a new message in the
desktop's mail program (a ``mailto:`` URL, or Mail.app on macOS) and the user
presses send.
"""

from __future__ import annotations

import atexit
import base64
import imaplib
import json
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesHeaderParser, BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote

from lectern import activity, htmltext
from lectern import query as queries
from lectern.catalog import Book
from lectern.net import BookNotAvailable
from lectern.query import Query
from lectern.remote import Tick, make_book, no_tick

SOURCE = "mail"
SERVICE = "lectern-mail"  # the name of the passwords in the keychain
TIMEOUT = 20.0  # seconds for each IMAP connection
PER_FOLDER = 60  # newest messages listed from each folder
MAX_LISTED = 200
MAX_MESSAGE = 25_000_000  # larger messages are read only in part
PARTIAL = 2_000_000
MAILTO_LIMIT = 2000  # mail programs cut longer mailto: bodies; those go to Mail.app or get cut
KEYCHAIN_WAIT = 30  # seconds; the first use may wait for a macOS approval dialog
HEADERS = "FROM SUBJECT DATE TO LIST-ID LIST-UNSUBSCRIBE MESSAGE-ID"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

APP_PASSWORD_HINT = (
    "Gmail and iCloud need an app password (Google account › Security › App passwords), not your usual one. "
    "Other IMAP servers take the normal password, e.g. imap.example.org, port 993, user = your login name."
)


class MailError(Exception):
    """The mail server refused or could not be reached."""


class NeedPassword(MailError):
    """No password is known for an account."""


class KeychainWaiting(MailError):
    """The keychain is waiting for the user to allow access."""


KEYCHAIN_DIALOG = "macOS asks whether Lectern may use the Keychain: approve the dialog, then try again"


# -- accounts --------------------------------------------------------------


@dataclass(frozen=True)
class Account:
    host: str
    user: str
    port: int = 993
    folders: tuple[str, ...] = ("INBOX",)
    name: str = ""

    @property
    def id(self) -> str:
        """How the account is known in the keychain and in message keys."""
        return f"{self.user}@{self.host}:{self.port}"

    @property
    def label(self) -> str:
        return self.name or f"{self.user}@{self.host}"


def parse_folders(value: str) -> tuple[str, ...]:
    """Folders separated by commas; INBOX if none."""
    folders = tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
    return folders or ("INBOX",)


_current: Accounts | None = None


class Accounts:
    """The configured accounts, kept in the meta table without passwords."""

    KEY = "mail_accounts"

    def __init__(self, conn: sqlite3.Connection) -> None:
        global _current
        self.conn = conn
        _current = self

    def list(self) -> list[Account]:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (self.KEY,)).fetchone()
        try:
            items = json.loads(row[0]) if row else []
        except ValueError:
            return []
        accounts = []
        for item in items:
            try:
                accounts.append(Account(
                    str(item["host"]), str(item["user"]), int(item.get("port", 993)),
                    tuple(item.get("folders") or ("INBOX",)), str(item.get("name", "")),
                ))
            except (KeyError, TypeError, ValueError):
                continue
        return accounts

    def _save(self, accounts: list[Account]) -> None:
        value = json.dumps([{**asdict(account), "folders": list(account.folders)} for account in accounts])
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (self.KEY, value))

    def add(self, account: Account) -> None:
        """Add an account, or replace the one with the same id."""
        accounts = [a for a in self.list() if a.id != account.id]
        self._save([*accounts, account])

    def remove(self, account_id: str) -> None:
        self._save([a for a in self.list() if a.id != account_id])

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


def configured() -> list[Account]:
    """The accounts of the running app (the last ``Accounts`` made)."""
    return _current.list() if _current is not None else []


# -- passwords -------------------------------------------------------------

_session: dict[str, str] = {}  # passwords typed this session, when there is no keychain


def keychain() -> str:
    """Where passwords are kept: 'macos', 'secret-tool' or 'session'."""
    if sys.platform == "darwin" and shutil.which("security"):
        return "macos"
    if shutil.which("secret-tool"):
        return "secret-tool"
    return "session"


KEYCHAIN_NAMES = {"macos": "the macOS Keychain", "secret-tool": "the keyring", "session": "memory, for this session only"}


def _run(command: list[str], input_: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        command, input=input_, stdin=None if input_ is not None else subprocess.DEVNULL,
        capture_output=True, text=True, timeout=KEYCHAIN_WAIT, check=False,
    )


def _security_quote(value: str) -> str:
    """A double-quoted word for `security -i`, which reads backslash escapes."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def get_password(account_id: str) -> str | None:
    if account_id in _session:
        return _session[account_id]
    kind = keychain()
    try:
        if kind == "macos":
            done = _run(["security", "find-generic-password", "-s", SERVICE, "-a", account_id, "-w"])
        elif kind == "secret-tool":
            done = _run(["secret-tool", "lookup", "service", SERVICE, "account", account_id])
        else:
            return None
    except subprocess.TimeoutExpired as exc:
        raise KeychainWaiting(KEYCHAIN_DIALOG if kind == "macos" else "the keyring did not answer: unlock it, then try again") from exc
    except (OSError, subprocess.SubprocessError):
        return None
    password = done.stdout.rstrip("\n") if done.returncode == 0 else ""
    return password or None


def set_password(account_id: str, password: str) -> str:
    """Keep a password; returns where it went.

    If the keychain does not answer in time (an approval dialog is open), the
    password is kept for this session.
    """
    close_all()  # connections made with the old password
    kind = keychain()
    try:
        if kind == "macos":
            if "\n" in password or "\r" in password:
                raise ValueError("a password with a line break cannot go through security -i")
            # Through stdin in interactive mode: an argument would show in ps.
            command = " ".join([
                "add-generic-password", "-U", "-s", _security_quote(SERVICE), "-a", _security_quote(account_id),
                "-l", _security_quote(f"Lectern mail ({account_id})"), "-w", _security_quote(password),
            ])
            done = _run(["security", "-i"], command + "\n")
        elif kind == "secret-tool":
            done = _run(["secret-tool", "store", f"--label=Lectern mail ({account_id})", "service", SERVICE, "account", account_id], password)
        else:
            done = None
    except (OSError, subprocess.SubprocessError, ValueError):
        done = None
    if done is not None and done.returncode == 0:
        _session.pop(account_id, None)
        return KEYCHAIN_NAMES[kind]
    _session[account_id] = password
    return KEYCHAIN_NAMES["session"]


def forget_password(account_id: str) -> None:
    close_all()
    _session.pop(account_id, None)
    kind = keychain()
    try:
        if kind == "macos":
            _run(["security", "delete-generic-password", "-s", SERVICE, "-a", account_id])
        elif kind == "secret-tool":
            _run(["secret-tool", "clear", "service", SERVICE, "account", account_id])
    except (OSError, subprocess.SubprocessError):
        pass


# -- IMAP ------------------------------------------------------------------


def imap_utf7(name: str) -> str:
    """A folder name in IMAP's modified UTF-7 (RFC 3501, 5.1.3)."""
    out: list[str] = []
    pending: list[str] = []

    def flush() -> None:
        if pending:
            data = "".join(pending).encode("utf-16-be")
            out.append("&" + base64.b64encode(data).decode().rstrip("=").replace("/", ",") + "-")
            pending.clear()

    for char in name:
        if 0x20 <= ord(char) <= 0x7E:
            flush()
            out.append("&-" if char == "&" else char)
        else:
            pending.append(char)
    flush()
    return "".join(out)


def quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def connect(account: Account, password: str | None = None) -> imaplib.IMAP4:
    """A logged-in connection. Raises ``MailError`` and ``NeedPassword``."""
    password = password if password is not None else get_password(account.id)
    if not password:
        raise NeedPassword(f"no password for {account.label}: press M in the list (Mail accounts) and p to enter it")
    activity.report(f"connecting to {account.host}")
    try:
        if account.port == 143:
            conn: imaplib.IMAP4 = imaplib.IMAP4(account.host, account.port, timeout=TIMEOUT)
            conn.starttls(ssl.create_default_context())
        else:
            conn = imaplib.IMAP4_SSL(account.host, account.port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailError(f"could not reach {account.host}:{account.port} ({exc or type(exc).__name__})") from exc
    try:
        conn.login(account.user, password)
    except imaplib.IMAP4.error as exc:
        _logout(conn)
        hint = " (Gmail needs an app password)" if "gmail" in account.host or "google" in account.host else ""
        raise MailError(f"{account.host} refused the login of {account.user}{hint}: {_text(exc)}") from exc
    except OSError as exc:
        _logout(conn)
        raise MailError(f"connection to {account.host} failed ({exc})") from exc
    return conn


_pool: dict[str, imaplib.IMAP4] = {}  # one idle connection per account, kept between searches
_pool_lock = threading.Lock()


def _borrow(account: Account) -> imaplib.IMAP4:
    """The account's idle connection if it is still alive, else a new one."""
    with _pool_lock:
        conn = _pool.pop(account.id, None)
    if conn is not None:
        try:
            if conn.noop()[0] == "OK":
                return conn
        except (OSError, imaplib.IMAP4.error, EOFError):
            pass
        _logout(conn)
    return connect(account)


def _give_back(account: Account, conn: imaplib.IMAP4, healthy: bool = True) -> None:
    if not healthy:
        _logout(conn)
        return
    with _pool_lock:
        old = _pool.pop(account.id, None)
        _pool[account.id] = conn
    if old is not None:
        _logout(old)


def close_all() -> None:
    """Log out of every idle connection."""
    with _pool_lock:
        idle = list(_pool.values())
        _pool.clear()
    for conn in idle:
        _logout(conn)


atexit.register(close_all)


def _logout(conn: imaplib.IMAP4) -> None:
    try:
        conn.logout()
    except (OSError, imaplib.IMAP4.error, EOFError):
        pass


def _text(value) -> str:
    if isinstance(value, imaplib.IMAP4.error) and value.args:
        value = value.args[0]
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _examine(conn: imaplib.IMAP4, folder: str) -> int:
    """Open a folder read-only; its UIDVALIDITY."""
    typ, data = conn.select(quoted(imap_utf7(folder)), readonly=True)
    if typ != "OK":
        raise MailError(f"no folder “{folder}” ({_text(data[0]) if data else typ})")
    _, validity = conn.response("UIDVALIDITY")
    try:
        return int(validity[0]) if validity and validity[0] else 0
    except (TypeError, ValueError):
        return 0


def list_folders(account: Account, password: str | None = None) -> list[str]:
    """The folders of an account, to check the settings and to choose from."""
    conn = connect(account, password)
    try:
        _, data = conn.list()
    finally:
        _logout(conn)
    names = []
    for line in data or []:
        if not isinstance(line, bytes):
            continue
        match = re.search(rb'\(([^)]*)\) (?:"[^"]*"|NIL) (.+)$', line)
        if not match or b"\\Noselect" in match.group(1):
            continue
        name = match.group(2).strip()
        if name.startswith(b'"') and name.endswith(b'"'):
            name = name[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
        names.append(_from_utf7(name.decode("ascii", "replace")))
    return names


def _from_utf7(name: str) -> str:
    def decode(match: re.Match) -> str:
        chunk = match.group(1)
        if not chunk:
            return "&"
        data = chunk.replace(",", "/")
        data += "=" * (-len(data) % 4)
        try:
            return base64.b64decode(data).decode("utf-16-be")
        except (ValueError, UnicodeDecodeError):
            return match.group(0)

    return re.sub(r"&([A-Za-z0-9+,]*)-", decode, name)


# -- search ----------------------------------------------------------------


def _imap_date(day: date) -> str:
    return f"{day.day}-{_MONTHS[day.month - 1]}-{day.year}"


def criteria(query: Query) -> tuple[list[str], list[queries.Term]]:
    """IMAP SEARCH keys for a query, and the terms to check here instead.

    Words that are not ASCII are matched locally against subject and sender,
    as servers differ in their support of ``CHARSET UTF-8``.
    """
    keys: list[str] = []
    local: list[queries.Term] = []
    for term in query.terms:
        if not term.text.isascii():
            local.append(term)
            continue
        name = {"author": "FROM", "title": "SUBJECT"}.get(term.field, "TEXT")
        parts = [f"{name} {quoted(value)}" for value in ([term.text] if term.phrase else term.words)]
        if not parts:
            continue
        joined = parts[0] if len(parts) == 1 else f"({' '.join(parts)})"
        keys.append(f"NOT {joined}" if term.negated else joined)
    if query.after:
        keys.append(f"SINCE {_imap_date(query.after)}")
    if query.before:
        keys.append(f"BEFORE {_imap_date(query.before + timedelta(1))}")
    return keys or ["ALL"], local


def _matches(book: Book, terms: list[queries.Term]) -> bool:
    for term in terms:
        hay = {"author": book.authors, "title": book.title}.get(term.field, f"{book.title} {book.authors} {book.summary}").lower()
        found = all(part.lower() in hay for part in ([term.text] if term.phrase else term.words))
        if found == term.negated:
            return False
    return True


def message_key(account: Account, folder: str, validity: int, uid: int) -> str:
    """An IMAP URL (RFC 5092) for a message."""
    return f"imap://{quote(account.user, safe='')}@{account.host}:{account.port}/{quote(folder, safe='')};UIDVALIDITY={validity}/;UID={uid}"


_KEY = re.compile(r"imap://([^@/]+)@([^:/]+):(\d+)/([^;]*);UIDVALIDITY=(\d+)/;UID=(\d+)")


def parse_key(key: str) -> tuple[Account, str, int, int]:
    match = _KEY.fullmatch(key)
    if not match:
        raise ValueError(f"not a message address: {key}")
    user, host, port = unquote(match.group(1)), match.group(2), int(match.group(3))
    known = next((a for a in configured() if (a.user, a.host, a.port) == (user, host, port)), None)
    return known or Account(host, user, port), unquote(match.group(4)), int(match.group(5)), int(match.group(6))


def _sender(value: str) -> str:
    pairs = getaddresses([value]) if value else []
    return "; ".join(name or address for name, address in pairs if name or address) or value


def _when(header: str, internal: bytes | None) -> datetime | None:
    try:
        moment = parsedate_to_datetime(header) if header else None
    except (TypeError, ValueError, IndexError):
        moment = None
    if moment is None and internal:
        parts = imaplib.Internaldate2tuple(internal)
        if parts:
            moment = datetime(*parts[:6], tzinfo=UTC)
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment


def _headers(conn: imaplib.IMAP4, uids: list[int]) -> list[tuple[int, int, bytes | None, EmailMessage]]:
    """(uid, size, internal date, headers) of messages."""
    if not uids:
        return []
    typ, data = conn.uid("FETCH", ",".join(map(str, uids)), f"(UID INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({HEADERS})])")
    if typ != "OK":
        raise MailError(f"could not read the messages ({_text(data[0]) if data else typ})")
    parser = BytesHeaderParser(policy=policy.default)
    found = []
    for item in data or []:
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        meta = item[0]
        uid = re.search(rb"UID (\d+)", meta)
        if not uid:
            continue
        size = re.search(rb"RFC822\.SIZE (\d+)", meta)
        internal = re.search(rb'INTERNALDATE "[^"]+"', meta)
        found.append((int(uid.group(1)), int(size.group(1)) if size else 0, internal.group(0) if internal else None, parser.parsebytes(item[1])))
    return found


def is_newsletter(headers) -> bool:
    return bool(headers.get("List-Id") or headers.get("List-Unsubscribe"))


def _folder_books(
    conn: imaplib.IMAP4, account: Account, folder: str, keys: list[str], sort: str, tick: Tick = no_tick,
) -> list[tuple[str, str, bool, Book]]:
    """(timestamp, Message-ID, newsletter?, book) of the newest matches in a folder."""
    validity = _examine(conn, folder)
    typ, data = conn.uid("SEARCH", *keys)
    if typ != "OK":
        raise MailError(f"the search in {folder} failed ({_text(data[0]) if data else typ})")
    uids = sorted(int(n) for n in b" ".join(d for d in data if isinstance(d, bytes)).split() if n.isdigit())
    uids = uids[:PER_FOLDER] if sort == "old" else uids[-PER_FOLDER:]
    tick()
    books = []
    for uid, size, internal, headers in _headers(conn, uids):
        moment = _when(str(headers.get("Date", "") or ""), internal)
        stamp = moment.astimezone(UTC).isoformat() if moment else ""
        sender = str(headers.get("From", "") or "")
        subject = " ".join(str(headers.get("Subject", "") or "").split()) or "(no subject)"
        listed = str(headers.get("List-Id", "") or "")
        newsletter = is_newsletter(headers)
        local_time = moment.astimezone().strftime("%Y-%m-%d %H:%M") if moment else "?"
        column = " · ".join(filter(None, [local_time, _size(size) if size else "", folder, "newsletter" if newsletter else ""]))
        summary = "\n".join(filter(None, [
            f"From: {sender}", f"To: {headers.get('To', '')}" if headers.get("To") else "",
            f"Date: {local_time}",
            f"Folder: {folder} — {account.label}", f"List: {listed}" if listed else "",
            f"Size: {max(size // 1024, 1)} kB" if size else "",
        ]))
        book = make_book(
            SOURCE, message_key(account, folder, validity, uid), subject,
            authors=_sender(sender), issued=stamp[:10], subjects=column, bookshelves=account.label, summary=summary,
        )
        message_id = str(headers.get("Message-ID", "") or "").strip() or book.key
        books.append((stamp, message_id, newsletter, book))
    return books


def search(
    accounts: list[Account] | None, query: str | Query = "", tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None,
) -> list[Book]:
    """The newest messages of the accounts' folders that match ``query``.

    Blocking. Raises if every account fails; reports partial failures to ``warn``.
    """
    accounts = configured() if accounts is None else accounts
    if not accounts:
        raise MailError("No mail accounts — M to add one")
    query = queries.parse(query)
    keys, local = criteria(query)
    found: dict[str, tuple[str, bool, Book]] = {}  # by Message-ID: Gmail labels repeat messages
    failures: list[str] = []
    worked = False  # some folder could be read
    for account in accounts:
        tick()
        try:
            conn = _borrow(account)
        except MailError as exc:
            failures.append(str(exc))
            continue
        healthy = True
        try:
            for folder in account.folders:
                tick()
                activity.report(f"reading {folder} on {account.host}")
                try:
                    for stamp, message_id, newsletter, book in _folder_books(conn, account, folder, keys, query.sort, tick):
                        if _matches(book, local) and message_id not in found:
                            found[message_id] = (stamp, newsletter, book)
                    worked = True
                except MailError as exc:
                    failures.append(f"{account.label}: {exc}")
                except (OSError, imaplib.IMAP4.error) as exc:
                    failures.append(f"{account.label}/{folder}: {_text(exc) or type(exc).__name__}")
                    healthy = False
                    break
        except BaseException:
            healthy = False  # cancelled half-way: the connection may be mid-command
            raise
        finally:
            _give_back(account, conn, healthy)
    if failures and not worked:
        raise MailError("; ".join(failures))
    if failures:
        warn("Mail — " + "; ".join(failures))
    ordered = sorted(found.values(), key=lambda item: item[0], reverse=query.sort != "old")
    if query.sort == "title":
        ordered.sort(key=lambda item: item[2].title.lower())
    elif query.sort == "relevance":  # newsletters first, each part newest first
        ordered.sort(key=lambda item: not item[1])
    return [book for _, _, book in ordered[:MAX_LISTED]]


# -- reading ---------------------------------------------------------------


def fetch_raw(key: str, tick: Tick = no_tick) -> tuple[bytes, bool]:
    """The message's bytes, and whether they were cut short."""
    account, folder, validity, uid = parse_key(key)
    tick()
    conn = _borrow(account)
    healthy = False
    try:
        current = _examine(conn, folder)
        if validity and current and current != validity:
            raise BookNotAvailable(f"{folder} was renumbered on the server; search for the message again")
        typ, data = conn.uid("FETCH", str(uid), "(RFC822.SIZE)")
        size_match = re.search(rb"RFC822\.SIZE (\d+)", b" ".join(d for d in data or [] if isinstance(d, bytes))) if typ == "OK" else None
        if typ != "OK" or not size_match:
            raise BookNotAvailable("the message is no longer in the folder")
        partial = int(size_match.group(1)) > MAX_MESSAGE
        tick()
        activity.report(f"downloading a message from {account.host}")
        typ, data = conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{PARTIAL}>)" if partial else "(BODY.PEEK[])")
        healthy = True
    except (OSError, imaplib.IMAP4.error) as exc:
        raise MailError(f"could not read the message ({_text(exc)})") from exc
    finally:
        _give_back(account, conn, healthy)
    body = next((item[1] for item in data or [] if isinstance(item, tuple) and len(item) > 1), None)
    if typ != "OK" or not body:
        raise BookNotAvailable("the message is no longer in the folder")
    return body, partial


def _layout_tables(html: str) -> str:
    """Newsletters lay out with tables; read them as plain blocks."""
    if html.lower().count("<table") > 1 or re.search(r"role\s*=\s*[\"']?presentation", html, re.I):
        html = re.sub(r"<(/?)(?:table|tbody|thead|tfoot|tr|td|th)\b[^>]*>", r"<\1div>", html, flags=re.I)
    return html


_ANCHOR = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*(["'])\s*((?:https?|mailto):[^"']*)\1[^>]*>(.*?)</a\s*>""", re.I | re.S)


def _number_links(html: str) -> tuple[str, list[str]]:
    """Mark each link with its number in the list at the end: ``text [3]``."""
    import html as entities

    links: dict[str, int] = {}

    def mark(match: re.Match) -> str:
        url = entities.unescape(match.group(2)).strip()
        number = links.setdefault(url, len(links) + 1)
        return f"{match.group(0)} [{number}]"

    return _ANCHOR.sub(mark, html), list(links)


def _part_text(part: EmailMessage) -> str:
    try:
        return part.get_content()
    except (LookupError, ValueError, AssertionError):
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)


def _plain(content: str) -> str:
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    content = re.sub(r"[ \t]+$", "", content, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", content).strip() + "\n"


_URL = re.compile(r"https?://[^\s<>\"')\]]+")


def _size(count: int) -> str:
    return f"{count / 1_000_000:.1f} MB" if count >= 1_000_000 else f"{max(count // 1024, 1)} kB"


def render(raw: bytes, partial: bool = False) -> str:
    """A message as readable text: headers, body, links and attachments."""
    message = BytesParser(policy=policy.default).parsebytes(raw)
    subject = " ".join(str(message.get("Subject", "") or "").split()) or "(no subject)"
    head = []
    for name in ("From", "To", "Cc", "Date", "List-Id"):
        value = " ".join(str(message.get(name, "") or "").split())
        if value:
            head.append(f"  {name}: {value}")
    unsubscribe = _URL.search(str(message.get("List-Unsubscribe", "") or ""))
    if unsubscribe:
        head.append(f"  Unsubscribe: {unsubscribe.group(0)}")
    parts = [subject, "\n".join(head)]
    links: list[str] = []
    body = message.get_body(preferencelist=("html", "plain"))
    if body is None:
        parts.append("[This message has no text.]")
    elif body.get_content_subtype() == "html":
        marked, links = _number_links(_layout_tables(_part_text(body)))
        content, _ = htmltext.convert(marked)
        parts.append(content.strip() or "[The message is empty.]")
    else:
        content = _plain(_part_text(body))
        parts.append(content.strip() or "[The message is empty.]")
        links = _URL.findall(content)
    links = list(dict.fromkeys(link.strip() for link in links))
    if links:
        parts.append("LINKS")
        parts.append("\n".join(f"  {number}. {link}" for number, link in enumerate(links, 1)))
    attachments = []
    for part in message.iter_attachments():
        payload = part.get_payload(decode=True)
        name = part.get_filename() or "(unnamed)"
        attachments.append(f"  • {name} — {part.get_content_type()}, {_size(len(payload) if isinstance(payload, bytes) else 0)}")
    if attachments:
        parts.append("ATTACHMENTS")
        parts.append("\n".join(attachments))
    if partial:
        parts.append(f"[The message is larger than {_size(MAX_MESSAGE)}; only its first {_size(PARTIAL)} were read.]")
    return "\n\n".join(part for part in parts if part.strip()) + "\n"


def fetch_text(key: str, tick: Tick = no_tick) -> str:
    """The readable text of the message at ``key``. Blocking."""
    raw, partial = fetch_raw(key, tick)
    return render(raw, partial)


def html_part(raw: bytes) -> str | None:
    """The HTML version of a message, without scripts, or None."""
    message = BytesParser(policy=policy.default).parsebytes(raw)
    body = message.get_body(preferencelist=("html",))
    if body is None:
        return None
    html = _part_text(body)
    return re.sub(r"<script\b.*?</script\s*>", "", html, flags=re.I | re.S)


def html_path(text_path: Path) -> Path:
    """Where the HTML version is kept beside the text of a message."""
    return text_path.with_name(text_path.stem + ".mail.html")


def save(key: str, dest: Path, tick: Tick = no_tick) -> Path:
    """Download a message: its text to ``dest``, its HTML beside it."""
    from lectern import net

    raw, partial = fetch_raw(key, tick)
    html = html_part(raw)
    if html:
        net.write_atomic(html_path(dest), html.encode("utf-8", "replace"))
    return net.write_atomic(dest, render(raw, partial).encode("utf-8", "replace"))


# -- sending out -----------------------------------------------------------

COMPOSERS = {"auto": "automatic", "mailto": "default mail program (mailto:)", "mailapp": "Mail.app"}

_MAIL_SCRIPT = """
on run argv
    tell application "Mail"
        set theMessage to make new outgoing message with properties {subject:item 1 of argv, content:item 2 of argv, visible:true}
        if item 3 of argv is not "" then
            tell theMessage to make new to recipient at end of to recipients with properties {address:item 3 of argv}
        end if
        activate
    end tell
end run
"""


def mailto_url(subject: str, body: str, to: str = "") -> str:
    """A ``mailto:`` URL; long bodies are cut, as mail programs refuse huge URLs."""
    if len(body) > MAILTO_LIMIT:
        body = body[:MAILTO_LIMIT].rstrip() + "\n\n[…cut; the rest is on the clipboard]"
    body = body.replace("\r\n", "\n").replace("\n", "\r\n")
    return f"mailto:{quote(to, safe='@,')}?subject={quote(subject, safe='')}&body={quote(body, safe='')}"


def has_mail_app() -> bool:
    return sys.platform == "darwin" and shutil.which("osascript") is not None and (
        Path("/System/Applications/Mail.app").exists() or Path("/Applications/Mail.app").exists()
    )


def _open_url(url: str) -> None:
    from lectern import notes

    notes.open_url(url)


def compose(subject: str, body: str, to: str = "", via: str = "auto") -> str:
    """Open a new message for the user to check and send. Blocking.

    ``via`` is 'mailapp' (macOS Mail, which takes bodies of any length),
    'mailto' (the desktop's mail program) or 'auto' (Mail.app where there is
    one). A body too long for a ``mailto:`` URL goes to Mail.app where there
    is one. Nothing is ever sent: the user presses send. The texts reach
    AppleScript as arguments, so quotes and backslashes need no escaping.
    Returns what was used; raises ``OSError`` if nothing worked.
    """
    too_long = len(body) > MAILTO_LIMIT and has_mail_app()
    if via == "mailapp" or (via == "auto" and has_mail_app()) or too_long:
        try:
            done = subprocess.run(
                ["osascript", "-e", _MAIL_SCRIPT, subject, body, to],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False,
            )
            if done.returncode == 0:
                return "Mail.app"
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        _open_url(mailto_url(subject, body, to))
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"could not open the mail program ({exc})") from exc
    return "mailto"
