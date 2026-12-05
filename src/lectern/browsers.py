"""The reader's web browsers: open tabs, bookmarks, reading list and history.

Strictly read-only. Profiles are never written to: SQLite databases are
copied to a temporary folder first (browsers keep them locked while they
run), JSON and property lists are only read. Open tabs are asked of browsers
that are running already, through AppleScript (JXA); nothing is launched.
Firefox's open tabs are read from its session file (mozlz4).

macOS first; the Chromium browsers and Firefox are found on Linux too.

Permissions on macOS: Safari's files need Full Disk Access for the terminal,
and asking a browser for its tabs needs Automation permission, which macOS
asks for the first time.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from lectern import query as queries
from lectern.catalog import Book
from lectern.query import Query
from lectern.remote import Tick, no_tick

SOURCE = "browser"
NAME = "Browser"
HISTORY_LIMIT = 3000  # visits read from each browser's history
LIST_LIMIT = 400  # links listed in the tab
OSASCRIPT_WAIT = 20.0  # seconds; longer means a permission dialog is open
CACHE_SECONDS = 30.0

# Overridable in tests.
HOME: Path | None = None
PLATFORM = sys.platform

KINDS = ("tab", "pinned", "reading", "bookmark", "history")  # in order of precedence
KIND_NAMES = {"tab": "tab", "pinned": "pinned", "reading": "reading list", "bookmark": "bookmark", "history": "history"}
_KIND_WORDS = {
    "tab": "tab", "tabs": "tab", "open": "tab", "pinned": "pinned", "pin": "pinned", "sidebar": "pinned",
    "reading": "reading", "readinglist": "reading", "later": "reading",
    "bookmark": "bookmark", "bookmarks": "bookmark", "favourites": "bookmark", "favorites": "bookmark",
    "history": "history", "visited": "history",
}

_WEBKIT_EPOCH = 11644473600  # seconds from 1601 to 1970 (Chromium's times)
_MAC_EPOCH = 978307200  # seconds from 1970 to 2001 (Core Data, Safari's history)


@dataclass(frozen=True)
class Browser:
    id: str
    name: str
    app: str  # the macOS application, for `open -a` and AppleScript
    process: str  # its process name, to see whether it runs
    kind: str  # safari, chromium or firefox
    mac_dir: str = ""  # its data, relative to the home folder
    linux_dirs: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()  # on Linux
    title_property: str = "title"  # of a tab, in AppleScript


BROWSERS = {
    browser.id: browser
    for browser in (
        Browser("safari", "Safari", "Safari", "Safari", "safari", "Library/Safari", title_property="name"),
        Browser(
            "chrome", "Chrome", "Google Chrome", "Google Chrome", "chromium", "Library/Application Support/Google/Chrome",
            (".config/google-chrome",), ("google-chrome", "google-chrome-stable"),
        ),
        Browser("arc", "Arc", "Arc", "Arc", "chromium", "Library/Application Support/Arc/User Data"),
        Browser(
            "brave", "Brave", "Brave Browser", "Brave Browser", "chromium", "Library/Application Support/BraveSoftware/Brave-Browser",
            (".config/BraveSoftware/Brave-Browser",), ("brave-browser", "brave"),
        ),
        Browser(
            "edge", "Edge", "Microsoft Edge", "Microsoft Edge", "chromium", "Library/Application Support/Microsoft Edge",
            (".config/microsoft-edge",), ("microsoft-edge", "microsoft-edge-stable"),
        ),
        Browser(
            "chromium", "Chromium", "Chromium", "Chromium", "chromium", "Library/Application Support/Chromium",
            (".config/chromium",), ("chromium", "chromium-browser"),
        ),
        Browser(
            "firefox", "Firefox", "Firefox", "firefox", "firefox", "Library/Application Support/Firefox",
            (".mozilla/firefox", "snap/firefox/common/.mozilla/firefox", ".var/app/org.mozilla.firefox/.mozilla/firefox"),
            ("firefox",),
        ),
    )
}


@dataclass(frozen=True)
class Entry:
    """One link as one browser keeps it."""

    url: str
    title: str
    browser: str  # its name, with the profile when there are several
    kind: str  # one of KINDS
    folder: str = ""
    when: float = 0.0  # Unix time: visited, added or (tabs) now
    note: str = ""  # a reading list's preview text


@dataclass(frozen=True)
class Link:
    """A link with every place it was found, after merging by address."""

    url: str
    title: str
    when: float
    kind: str  # the first of KINDS among its places
    places: tuple[str, ...]  # "Safari tab", "Chrome bookmark", ...
    folder: str = ""
    note: str = ""
    kinds: frozenset[str] = field(default_factory=frozenset)
    browsers: frozenset[str] = field(default_factory=frozenset)

    @property
    def date(self) -> str:
        return datetime.fromtimestamp(self.when, UTC).strftime("%Y-%m-%d") if self.when > 0 else ""

    def label(self) -> str:
        return " · ".join(self.places)


def home() -> Path:
    return HOME or Path.home()


def terminal_name() -> str:
    """The terminal app the reader uses, to name it in permission hints."""
    program = os.environ.get("TERM_PROGRAM", "")
    if program and program != "tmux":
        return {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "WezTerm": "WezTerm", "ghostty": "Ghostty"}.get(program, program)
    if os.environ.get("KITTY_WINDOW_ID"):
        return "kitty"
    if os.environ.get("GHOSTTY_RESOURCES_DIR"):
        return "Ghostty"
    return "your terminal app"


def full_disk_hint(what: str) -> str:
    return (
        f"reading {what} needs Full Disk Access for {terminal_name()}: System Settings › Privacy & Security › "
        f"Full Disk Access, switch it on for {terminal_name()}, then restart it"
    )


def automation_hint(browser: str) -> str:
    return (
        f"to list {browser}'s tabs, macOS must allow {terminal_name()} to control {browser}: answer the dialog, or "
        f"switch it on in System Settings › Privacy & Security › Automation, then refresh"
    )


# -- which browsers ----------------------------------------------------------


def data_dirs(browser: Browser) -> list[Path]:
    if PLATFORM == "darwin":
        return [home() / browser.mac_dir] if browser.mac_dir else []
    return [home() / folder for folder in browser.linux_dirs]


def installed() -> list[Browser]:
    """The browsers there are here, by application or by their data."""
    out = []
    for browser in BROWSERS.values():
        if PLATFORM == "darwin":
            apps = [Path("/Applications"), home() / "Applications", Path("/System/Applications"), Path("/System/Volumes/Preboot/Cryptexes/App/System/Applications")]
            found = any((folder / f"{browser.app}.app").exists() for folder in apps)
        else:
            found = any(shutil.which(command) for command in browser.commands)
        if found or any(folder.is_dir() for folder in data_dirs(browser)):
            out.append(browser)
    return out


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)


def is_running(browser: Browser) -> bool:
    """Whether the browser runs; asked of pgrep, which starts nothing."""
    try:
        return _run(["pgrep", "-x", browser.process], 5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def running() -> list[Browser]:
    return [browser for browser in BROWSERS.values() if is_running(browser)]


# -- sending -----------------------------------------------------------------


def send_to_browser(url: str, browser: str | None = None) -> str:
    """Open ``url`` in a browser (by id or name; None: the default one). Returns its name.

    Raises ``ValueError`` for an address that is not http(s) or file, and
    ``OSError`` when the browser could not be started.
    """
    scheme = urlsplit(url.strip()).scheme.lower()
    if scheme not in ("http", "https", "file") or any(char.isspace() for char in url.strip()):
        raise ValueError(f"not a web address: {url!r}")
    url = url.strip()
    chosen = _find(browser) if browser else None
    if browser and chosen is None:
        raise ValueError(f"unknown browser {browser!r}")
    if PLATFORM == "darwin":
        command = ["open", "-a", chosen.app, url] if chosen else ["open", url]
        try:
            done = _run(command, 15)
        except (OSError, subprocess.SubprocessError) as exc:
            raise OSError(f"could not start the browser ({exc})") from exc
        if done.returncode != 0:
            raise OSError((done.stderr or "").strip() or f"could not open {chosen.name if chosen else 'the browser'}")
        return chosen.name if chosen else "the default browser"
    if chosen:
        program = next((path for command in chosen.commands if (path := shutil.which(command))), None)
        if program is None:
            raise OSError(f"{chosen.name} is not installed")
        command = [program, url]
    else:
        command = ["xdg-open", url]
    try:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise OSError(f"could not start the browser ({exc})") from exc
    return chosen.name if chosen else "the default browser"


def _find(name: str) -> Browser | None:
    wanted = name.strip().lower()
    for browser in BROWSERS.values():
        if wanted in (browser.id, browser.name.lower(), browser.app.lower()):
            return browser
    return None


# -- open tabs ---------------------------------------------------------------

# JXA: the address and title of every tab, as JSON. `running()` launches
# nothing; the caller has checked with pgrep as well.
_TABS_SCRIPT = """
function run(argv) {
  var app = Application(argv[0]);
  if (!app.running()) return "[]";
  var prop = argv[1];
  var out = [];
  try {
    var urls = app.windows.tabs.url();
    var titles = app.windows.tabs[prop]();
    for (var i = 0; i < urls.length; i++)
      for (var j = 0; j < urls[i].length; j++) out.push([urls[i][j], titles[i][j]]);
  } catch (e) {
    out = [];
    var wins = app.windows();
    for (var i = 0; i < wins.length; i++) {
      var tabs = wins[i].tabs();
      for (var j = 0; j < tabs.length; j++) {
        try { out.push([tabs[j].url(), tabs[j][prop]()]); } catch (e2) {}
      }
    }
  }
  return JSON.stringify(out);
}
"""


def _osascript_tabs(browser: Browser) -> list[tuple[str, str]]:
    """The tabs of a running browser. Raises ``PermissionError`` or ``OSError``."""
    try:
        done = _run(["osascript", "-l", "JavaScript", "-e", _TABS_SCRIPT, browser.app, browser.title_property], OSASCRIPT_WAIT)
    except subprocess.TimeoutExpired as exc:
        raise PermissionError(automation_hint(browser.name)) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"osascript failed for {browser.name}: {exc}") from exc
    if done.returncode != 0:
        error = (done.stderr or "").strip()
        if "-1743" in error or "Not authorized" in error or "not allowed" in error.lower():
            raise PermissionError(automation_hint(browser.name))
        raise OSError(f"{browser.name} did not list its tabs: {error[-200:] or 'osascript failed'}")
    try:
        rows = json.loads(done.stdout.strip() or "[]")
    except ValueError as exc:
        raise OSError(f"{browser.name} answered something unexpected") from exc
    return [(str(row[0] or ""), str(row[1] or "")) for row in rows if isinstance(row, list) and len(row) == 2]


def open_tabs(warn: Callable[[str], None] = lambda message: None, tick: Tick = no_tick) -> list[Entry]:
    """The tabs open now in the running browsers."""
    out: list[Entry] = []
    now = time.time()
    for browser in BROWSERS.values():
        tick()
        if not is_running(browser):
            continue
        try:
            if browser.kind == "firefox":
                pairs = firefox_tabs()
            elif PLATFORM == "darwin":
                pairs = _osascript_tabs(browser)
            else:
                continue  # no AppleScript; the Chromium browsers keep their tabs to themselves
        except (OSError, ValueError) as exc:
            warn(str(exc))
            continue
        out += [Entry(url, title or url, browser.name, "tab", when=now) for url, title in pairs]
    return out


# -- Firefox's session (mozlz4) ---------------------------------------------

MOZLZ4_MAGIC = b"mozLz40\0"


def lz4_block(source: bytes, size: int | None = None) -> bytes:
    """Decompress an LZ4 block (no frame), in plain Python."""
    out = bytearray()
    i, end = 0, len(source)
    while i < end:
        token = source[i]
        i += 1
        length = token >> 4
        if length == 15:
            while True:
                extra = source[i]
                i += 1
                length += extra
                if extra != 255:
                    break
        out += source[i : i + length]
        i += length
        if i >= end:
            break  # the last sequence has only literals
        offset = source[i] | (source[i + 1] << 8)
        i += 2
        if offset == 0 or offset > len(out):
            raise ValueError("corrupt LZ4 data")
        length = token & 15
        if length == 15:
            while True:
                extra = source[i]
                i += 1
                length += extra
                if extra != 255:
                    break
        length += 4
        start = len(out) - offset
        if offset >= length:
            out += out[start : start + length]
        else:  # the match overlaps what it writes: a repeated pattern
            pattern = bytes(out[start:])
            out += (pattern * (length // offset + 1))[:length]
        if size is not None and len(out) > size:
            raise ValueError("corrupt LZ4 data")
    return bytes(out)


def read_mozlz4(data: bytes) -> bytes:
    """The contents of a Firefox .jsonlz4 / .mozlz4 file."""
    if not data.startswith(MOZLZ4_MAGIC) or len(data) < 12:
        raise ValueError("not a mozlz4 file")
    size = struct.unpack("<I", data[8:12])[0]
    try:
        import lz4.block  # type: ignore[import-not-found]

        return lz4.block.decompress(data[12:], uncompressed_size=size)
    except ImportError:
        return lz4_block(data[12:], size)


def firefox_profiles() -> list[Path]:
    """Profile folders with data, the most recently used first."""
    found: list[Path] = []
    for base in data_dirs(BROWSERS["firefox"]):
        root = base / "Profiles" if (base / "Profiles").is_dir() else base
        if not root.is_dir():
            continue
        found += [path for path in root.iterdir() if path.is_dir() and ((path / "places.sqlite").exists() or (path / "sessionstore-backups").is_dir())]
    return sorted(found, key=lambda path: _mtime(path / "places.sqlite"), reverse=True)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def firefox_tabs() -> list[tuple[str, str]]:
    """The tabs of the running Firefox, from its session file."""
    pairs: list[tuple[str, str]] = []
    for profile in firefox_profiles():
        path = profile / "sessionstore-backups" / "recovery.jsonlz4"
        if not path.exists():
            continue
        pairs += session_tabs(json.loads(read_mozlz4(path.read_bytes())))
    return pairs


def session_tabs(session: dict) -> list[tuple[str, str]]:
    out = []
    for window in session.get("windows", []):
        for tab in window.get("tabs", []):
            entries = tab.get("entries") or []
            if not entries:
                continue
            index = min(max(int(tab.get("index") or len(entries)), 1), len(entries)) - 1
            entry = entries[index]
            out.append((entry.get("url", ""), entry.get("title", "")))
    return out


# -- files, read-only --------------------------------------------------------


@contextmanager
def snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    """A private copy of a browser's database (with its WAL), opened read-only.

    Raises ``PermissionError`` when macOS denies access (Full Disk Access).
    """
    with tempfile.TemporaryDirectory(prefix="lectern-browser-") as folder:
        copy = Path(folder) / "copy.sqlite"
        try:
            shutil.copyfile(path, copy)
            wal = path.with_name(path.name + "-wal")
            if wal.exists():
                shutil.copyfile(wal, copy.with_name(copy.name + "-wal"))
        except PermissionError:
            raise
        except OSError:
            # cannot copy: read the file itself, never writing to it
            conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        else:
            conn = sqlite3.connect(copy)  # our own copy; the WAL is applied to it
        try:
            yield conn
        finally:
            conn.close()


_cache: dict[tuple, tuple[float, list[Entry]]] = {}
_cache_lock = threading.Lock()


def _cached(key: tuple, path: Path, load: Callable[[], list[Entry]]) -> list[Entry]:
    stamp = (*key, str(path), _mtime(path))
    with _cache_lock:
        hit = _cache.get(stamp)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
    entries = load()
    with _cache_lock:
        _cache[stamp] = (time.monotonic(), entries)
    return entries


def _web(url: str) -> bool:
    return url.startswith(("http://", "https://"))


# -- Safari ------------------------------------------------------------------


def safari_bookmarks(folder: Path) -> list[Entry]:
    """Bookmarks and the reading list from Bookmarks.plist."""
    with (folder / "Bookmarks.plist").open("rb") as handle:
        root = plistlib.load(handle)
    out: list[Entry] = []

    def walk(node: dict, path: list[str], reading: bool) -> None:
        kind = node.get("WebBookmarkType")
        if kind == "WebBookmarkTypeList":
            title = node.get("Title", "")
            if title == "com.apple.ReadingList":
                reading, title = True, ""
            name = {"BookmarksBar": "Favourites", "BookmarksMenu": "Bookmarks Menu"}.get(title, title)
            for child in node.get("Children", []):
                walk(child, path + [name] if name else path, reading)
        elif kind == "WebBookmarkTypeLeaf":
            url = node.get("URLString", "")
            if not _web(url):
                return
            title = (node.get("URIDictionary") or {}).get("title") or url
            if reading:
                info = node.get("ReadingList") or {}
                added = info.get("DateAdded") or info.get("DateLastViewed")
                when = added.replace(tzinfo=added.tzinfo or UTC).timestamp() if isinstance(added, datetime) else 0.0
                out.append(Entry(url, title, "Safari", "reading", "Reading List", when, str(info.get("PreviewText", ""))))
            else:
                out.append(Entry(url, title, "Safari", "bookmark", " › ".join(path)))

    walk(root, [], False)
    return out


def safari_history(folder: Path, limit: int = HISTORY_LIMIT) -> list[Entry]:
    with snapshot(folder / "History.db") as conn:
        rows = conn.execute(
            "SELECT i.url, v.title, MAX(v.visit_time) FROM history_items i JOIN history_visits v ON v.history_item = i.id "
            "GROUP BY i.id ORDER BY MAX(v.visit_time) DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [Entry(url, title or url, "Safari", "history", when=(stamp or 0) + _MAC_EPOCH) for url, title, stamp in rows if _web(url or "")]


# -- Chromium ----------------------------------------------------------------


def chromium_time(value) -> float:
    try:
        value = int(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return value / 1_000_000 - _WEBKIT_EPOCH if value > 0 else 0.0


def chromium_profiles(base: Path) -> list[tuple[Path, str]]:
    """Profile folders and their names (from Local State)."""
    folders = sorted(path for path in base.glob("*") if path.is_dir() and (path.name == "Default" or path.name.startswith("Profile ")))
    names: dict[str, str] = {}
    try:
        state = json.loads((base / "Local State").read_text(encoding="utf-8"))
        names = {key: value.get("name", "") for key, value in state.get("profile", {}).get("info_cache", {}).items()}
    except (OSError, ValueError, AttributeError):
        pass
    return [(folder, names.get(folder.name, "") or folder.name) for folder in folders]


def chromium_bookmarks(path: Path, browser: str) -> list[Entry]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[Entry] = []

    def walk(node: dict, trail: list[str]) -> None:
        if node.get("type") == "url":
            url = node.get("url", "")
            if _web(url):
                out.append(Entry(url, node.get("name") or url, browser, "bookmark", " › ".join(trail), chromium_time(node.get("date_added"))))
            return
        for child in node.get("children", []):
            walk(child, trail + [child.get("name", "")] if child.get("type") == "folder" else trail)

    for root in (data.get("roots") or {}).values():
        if isinstance(root, dict) and "children" in root:
            walk(root, [root.get("name", "")])
    return out


def chromium_history(path: Path, browser: str, limit: int = HISTORY_LIMIT) -> list[Entry]:
    with snapshot(path) as conn:
        rows = conn.execute(
            "SELECT url, title, last_visit_time FROM urls WHERE hidden = 0 ORDER BY last_visit_time DESC LIMIT ?", (limit,)
        ).fetchall()
    return [Entry(url, title or url, browser, "history", when=chromium_time(stamp)) for url, title, stamp in rows if _web(url or "")]


def arc_sidebar(path: Path) -> list[Entry]:
    """Arc's pinned and favourite tabs, from StorableSidebar.json."""
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[Entry] = []
    seen: set[str] = set()

    def walk(value) -> None:
        if isinstance(value, dict):
            url = value.get("savedURL")
            if isinstance(url, str) and _web(url) and url not in seen:
                seen.add(url)
                out.append(Entry(url, value.get("savedTitle") or url, "Arc", "pinned", "Sidebar"))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(data)
    return out


# -- Firefox -----------------------------------------------------------------

_FIREFOX_ROOTS = {"menu": "Bookmarks Menu", "toolbar": "Bookmarks Toolbar", "unfiled": "Other Bookmarks", "mobile": "Mobile Bookmarks"}


def firefox_places(path: Path, browser: str = "Firefox", limit: int = HISTORY_LIMIT) -> list[Entry]:
    """Bookmarks and history from places.sqlite."""
    with snapshot(path) as conn:
        marks = conn.execute(
            "SELECT b.id, b.parent, b.type, b.title, p.url, p.title, b.dateAdded FROM moz_bookmarks b LEFT JOIN moz_places p ON p.id = b.fk"
        ).fetchall()
        visits = conn.execute(
            "SELECT url, title, last_visit_date FROM moz_places WHERE last_visit_date IS NOT NULL AND hidden = 0 "
            "ORDER BY last_visit_date DESC LIMIT ?",
            (limit,),
        ).fetchall()
    folders = {row[0]: (row[1], row[3] or "") for row in marks if row[2] == 2}

    def trail(parent: int) -> str:
        names: list[str] = []
        while parent in folders and len(names) < 32:
            grand, title = folders[parent]
            if title:
                names.append(_FIREFOX_ROOTS.get(title, title))
            parent = grand
        return " › ".join(reversed(names))

    out = [
        Entry(url, title or place_title or url, browser, "bookmark", folder, (added or 0) / 1_000_000)
        for _, parent, kind, title, url, place_title, added in marks
        if kind == 1 and _web(url or "") and (folder := trail(parent)).partition(" › ")[0] != "tags"  # tags repeat bookmarks
    ]
    out += [Entry(url, title or url, browser, "history", when=(stamp or 0) / 1_000_000) for url, title, stamp in visits if _web(url or "")]
    return out


# -- everything ----------------------------------------------------------------


def stored(warn: Callable[[str], None] = lambda message: None, tick: Tick = no_tick, history: bool = True) -> list[Entry]:
    """Bookmarks, reading lists, pinned tabs and (with ``history``) history of every browser."""
    out: list[Entry] = []

    def attempt(what: str, path: Path, load: Callable[[], list[Entry]], key: tuple) -> None:
        tick()
        if not path.exists():
            return
        try:
            out.extend(_cached(key, path, load))
        except PermissionError:
            warn(full_disk_hint(what) if PLATFORM == "darwin" else f"{what}: permission denied")
        except (OSError, ValueError, sqlite3.Error, plistlib.InvalidFileException, KeyError, TypeError) as exc:
            warn(f"could not read {what}: {exc}")

    for browser in BROWSERS.values():
        for base in data_dirs(browser):
            if not base.is_dir():
                continue
            if browser.kind == "safari":
                attempt("Safari's bookmarks", base / "Bookmarks.plist", lambda base=base: safari_bookmarks(base), ("safari-bookmarks",))
                if history:
                    attempt("Safari's history", base / "History.db", lambda base=base: safari_history(base), ("safari-history",))
            elif browser.kind == "chromium":
                profiles = chromium_profiles(base)
                for folder, profile in profiles:
                    name = f"{browser.name} ({profile})" if len(profiles) > 1 else browser.name
                    attempt(f"{name}'s bookmarks", folder / "Bookmarks", lambda f=folder, n=name: chromium_bookmarks(f / "Bookmarks", n), ("bookmarks", name))
                    if history:
                        attempt(f"{name}'s history", folder / "History", lambda f=folder, n=name: chromium_history(f / "History", n), ("history", name))
                if browser.id == "arc":
                    sidebar = base.parent / "StorableSidebar.json"
                    attempt("Arc's sidebar", sidebar, lambda s=sidebar: arc_sidebar(s), ("arc",))
            elif browser.kind == "firefox":
                pass  # below, once for all its folders
    profiles = [profile for profile in firefox_profiles() if (profile / "places.sqlite").exists()]
    for profile in profiles:
        name = f"Firefox ({profile.name.partition('.')[2] or profile.name})" if len(profiles) > 1 else "Firefox"

        def load(p: Path = profile, n: str = name) -> list[Entry]:
            found = firefox_places(p / "places.sqlite", n)
            return found if history else [entry for entry in found if entry.kind != "history"]

        attempt(f"{name}'s bookmarks and history", profile / "places.sqlite", load, ("firefox", name, history))
    return out


def merge(entries: list[Entry]) -> list[Link]:
    """One link per address, newest first; open tabs count as now."""
    groups: dict[str, list[Entry]] = {}
    for entry in entries:
        groups.setdefault(_same(entry.url), []).append(entry)
    links = []
    for group in groups.values():
        group.sort(key=lambda entry: (KINDS.index(entry.kind), -entry.when))
        best = group[0]
        places = tuple(dict.fromkeys(f"{entry.browser} {KIND_NAMES[entry.kind]}" for entry in group))
        folder = next((entry.folder for entry in group if entry.folder and entry.kind in ("bookmark", "reading", "pinned")), "")
        title = next((entry.title for entry in group if entry.title and entry.title != entry.url), best.title)
        links.append(Link(
            best.url, title, max(entry.when for entry in group), best.kind, places, folder,
            next((entry.note for entry in group if entry.note), ""),
            frozenset(entry.kind for entry in group), frozenset(entry.browser.partition(" (")[0].lower() for entry in group),
        ))
    links.sort(key=lambda link: -link.when)
    return links


def _same(url: str) -> str:
    """The address, for deduplication: without a trailing slash or empty fragment."""
    return url.rstrip("#").rstrip("/")


def everything(warn: Callable[[str], None] = lambda message: None, tick: Tick = no_tick, tabs: bool = True, history: bool = True) -> list[Link]:
    entries = (open_tabs(warn, tick) if tabs else []) + stored(warn, tick, history)
    return merge(entries)


# -- searching ---------------------------------------------------------------


def matches(link: Link, query: Query) -> bool:
    kind = query.kind
    if kind and kind != "any":
        wanted = _KIND_WORDS.get(kind)
        if wanted is not None:
            if wanted not in link.kinds:
                return False
        elif kind not in link.browsers and not any(kind == browser.id and browser.name.lower() in link.browsers for browser in BROWSERS.values()):
            return False
    if query.dated:
        first, last = query.span
        day = link.date
        if not day or not (first.isoformat() <= day <= last.isoformat()):
            return False
    everything_text = f"{link.title} {link.url} {link.folder} {link.label()} {link.note}".lower()
    for term in query.terms:
        haystack = {
            "title": link.title.lower(), "author": link.label().lower(), "subject": link.folder.lower(),
        }.get(term.field or "", everything_text)
        if term.phrase:
            found = term.text.lower() in haystack
        else:
            found = all(word.lower() in haystack for word in term.words)
        if found == term.negated:
            return False
    return True


def find(query: str | Query, links: list[Link]) -> list[Link]:
    query = queries.parse(query)
    found = [link for link in links if matches(link, query)]
    if query.sort == "old":
        found.sort(key=lambda link: link.when)
    elif query.sort == "title":
        found.sort(key=lambda link: link.title.lower())
    return found


def to_book(link: Link) -> Book:
    from lectern.websearch import link_book

    host = (urlsplit(link.url).hostname or "").removeprefix("www.")
    summary = "\n".join(part for part in (link.note, link.url, f"In: {link.label()}", f"Folder: {link.folder}" if link.folder else "") if part)
    return link_book(link.url, link.title, authors=link.label(), subjects=link.folder or host, issued=link.date, summary=summary)


def search(query: str | Query, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None) -> list[Book]:
    """The Browser tab: open tabs, reading list, bookmarks and history matching ``query``."""
    parsed = queries.parse(query)
    messages: list[str] = []
    links = everything(messages.append, tick)
    for message in dict.fromkeys(messages):
        warn(message)
    return [to_book(link) for link in find(parsed, links)[:LIST_LIMIT]]


EMPTY_HELP = (
    "Nothing from the browsers yet. Open tabs are asked of browsers that are running (macOS asks once whether "
    "the terminal may control each one: System Settings › Privacy & Security › Automation). Safari's bookmarks, "
    "reading list and history need Full Disk Access for the terminal. "
    "kind:tab, kind:bookmark, kind:reading, kind:history or kind:safari / chrome / firefox narrow the list."
)


def describe(link: Link) -> str:
    """A few lines about a link, for a preview."""
    lines = [link.title, link.url, link.label()]
    if link.folder:
        lines.append(f"Folder: {link.folder}")
    if link.date:
        lines.append(f"{'Visited' if link.kind == 'history' else 'Date'}: {link.date}")
    if link.note:
        lines += ["", link.note]
    return "\n".join(lines)
