"""Browsers: tabs, bookmarks, reading list and history, from fake profiles only."""

import json
import plistlib
import sqlite3
import struct
import subprocess
from datetime import UTC, datetime

import pytest

from lectern import browsers, sources

SUPPORT = "Library/Application Support"
NOW = datetime(2026, 11, 1, tzinfo=UTC).timestamp()


def webkit(unix: float) -> int:
    return int((unix + 11644473600) * 1_000_000)


def lz4_literals(data: bytes) -> bytes:
    """An LZ4 block of literals only, as a minimal encoder would write it."""
    length = len(data)
    if length < 15:
        return bytes([length << 4]) + data
    rest, extra = length - 15, bytearray()
    while rest >= 255:
        extra.append(255)
        rest -= 255
    extra.append(rest)
    return bytes([0xF0]) + bytes(extra) + data


def mozlz4(data: bytes) -> bytes:
    return browsers.MOZLZ4_MAGIC + struct.pack("<I", len(data)) + lz4_literals(data)


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "home"
    monkeypatch.setattr(browsers, "HOME", root)
    monkeypatch.setattr(browsers, "PLATFORM", "darwin")
    return root


def make_safari(home):
    folder = home / "Library/Safari"
    folder.mkdir(parents=True)
    plist = {
        "WebBookmarkType": "WebBookmarkTypeList", "Title": "",
        "Children": [
            {"WebBookmarkType": "WebBookmarkTypeList", "Title": "BookmarksBar", "Children": [
                {"WebBookmarkType": "WebBookmarkTypeLeaf", "URLString": "https://example.org/a", "URIDictionary": {"title": "Page A"}},
                {"WebBookmarkType": "WebBookmarkTypeList", "Title": "Papers", "Children": [
                    {"WebBookmarkType": "WebBookmarkTypeLeaf", "URLString": "https://arxiv.org/abs/1706.03762", "URIDictionary": {"title": "Attention"}},
                ]},
                {"WebBookmarkType": "WebBookmarkTypeLeaf", "URLString": "javascript:alert(1)", "URIDictionary": {"title": "bookmarklet"}},
            ]},
            {"WebBookmarkType": "WebBookmarkTypeList", "Title": "com.apple.ReadingList", "Children": [
                {"WebBookmarkType": "WebBookmarkTypeLeaf", "URLString": "https://example.org/later", "URIDictionary": {"title": "Read later"},
                 "ReadingList": {"DateAdded": datetime(2026, 10, 30, 12, 0), "PreviewText": "A preview"}},  # noqa: DTZ001 - plists hold UTC without a zone
            ]},
        ],
    }
    (folder / "Bookmarks.plist").write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_BINARY))
    conn = sqlite3.connect(folder / "History.db")
    conn.executescript("""
        CREATE TABLE history_items (id INTEGER PRIMARY KEY, url TEXT, visit_count INTEGER);
        CREATE TABLE history_visits (id INTEGER PRIMARY KEY, history_item INTEGER, visit_time REAL, title TEXT);
    """)
    conn.execute("INSERT INTO history_items VALUES (1, 'https://example.org/a', 2)")
    conn.execute("INSERT INTO history_visits VALUES (1, 1, ?, 'Old title')", (NOW - 978307200 - 100,))
    conn.execute("INSERT INTO history_visits VALUES (2, 1, ?, 'Page A again')", (NOW - 978307200,))
    conn.commit()
    conn.close()
    return folder


def make_chrome(home):
    base = home / SUPPORT / "Google/Chrome"
    profile = base / "Default"
    profile.mkdir(parents=True)
    (base / "Local State").write_text(json.dumps({"profile": {"info_cache": {"Default": {"name": "Me"}}}}))
    bookmarks = {"roots": {
        "bookmark_bar": {"type": "folder", "name": "Bookmarks bar", "children": [
            {"type": "folder", "name": "Reading", "children": [
                {"type": "url", "name": "Chrome page", "url": "https://example.com/chrome", "date_added": str(webkit(NOW - 5000))},
            ]},
            {"type": "url", "name": "Page A in Chrome", "url": "https://example.org/a/", "date_added": str(webkit(NOW - 9000))},
        ]},
        "other": {"type": "folder", "name": "Other bookmarks", "children": []},
    }}
    (profile / "Bookmarks").write_text(json.dumps(bookmarks))
    conn = sqlite3.connect(profile / "History")
    conn.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER, hidden INTEGER)")
    conn.execute("INSERT INTO urls VALUES (1, 'https://example.net/visited', 'Visited', 1, ?, 0)", (webkit(NOW - 60),))
    conn.execute("INSERT INTO urls VALUES (2, 'https://example.net/hidden', 'Hidden', 1, ?, 1)", (webkit(NOW),))
    conn.commit()
    conn.close()
    return profile


def make_firefox(home, session=None):
    profile = home / SUPPORT / "Firefox/Profiles/abc.default-release"
    profile.mkdir(parents=True)
    conn = sqlite3.connect(profile / "places.sqlite")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT, title TEXT, last_visit_date INTEGER, hidden INTEGER DEFAULT 0);
        CREATE TABLE moz_bookmarks (id INTEGER PRIMARY KEY, type INTEGER, fk INTEGER, parent INTEGER, title TEXT, dateAdded INTEGER);
    """)
    conn.execute("INSERT INTO moz_places VALUES (1, 'https://example.edu/fx', 'Fx page', ?, 0)", (int((NOW - 30) * 1e6),))
    conn.execute("INSERT INTO moz_places VALUES (2, 'place:sort=8', 'Recent tags', NULL, 0)")
    conn.executemany("INSERT INTO moz_bookmarks VALUES (?, ?, ?, ?, ?, ?)", [
        (1, 2, None, 0, "", 0), (2, 2, None, 1, "toolbar", 0), (3, 2, None, 2, "Science", 0),
        (4, 1, 1, 3, "Fx bookmark", int((NOW - 7000) * 1e6)), (5, 1, 2, 2, "query", 0),
        (6, 2, None, 1, "tags", 0), (7, 2, None, 6, "physics", 0), (8, 1, 1, 7, None, 0),
    ])
    conn.commit()  # left in the WAL: the copy must bring it along
    if session is not None:
        backups = profile / "sessionstore-backups"
        backups.mkdir()
        (backups / "recovery.jsonlz4").write_bytes(mozlz4(json.dumps(session).encode()))
    return profile, conn


# -- decompression -------------------------------------------------------------


def test_lz4_block_with_literals_and_overlapping_matches():
    # "abcabcabcabcX": 3 literals, a match of 9 at offset 3 (overlapping), then 1 literal
    block = bytes([0x35]) + b"abc" + struct.pack("<H", 3) + bytes([0x10]) + b"X"
    assert browsers.lz4_block(block) == b"abcabcabcabcX"
    long = b"x" * 300
    assert browsers.lz4_block(lz4_literals(long)) == long


def test_lz4_block_refuses_bad_offsets():
    with pytest.raises(ValueError):
        browsers.lz4_block(bytes([0x10]) + b"a" + struct.pack("<H", 9) + bytes([0x00]))


def test_read_mozlz4():
    assert browsers.read_mozlz4(mozlz4(b'{"windows": []}')) == b'{"windows": []}'
    with pytest.raises(ValueError):
        browsers.read_mozlz4(b"not lz4 at all")


# -- stored links ----------------------------------------------------------------


def test_safari_bookmarks_and_reading_list(home):
    entries = browsers.safari_bookmarks(make_safari(home))
    by_url = {entry.url: entry for entry in entries}
    assert set(by_url) == {"https://example.org/a", "https://arxiv.org/abs/1706.03762", "https://example.org/later"}
    assert by_url["https://arxiv.org/abs/1706.03762"].folder == "Favourites › Papers"
    later = by_url["https://example.org/later"]
    assert later.kind == "reading" and later.note == "A preview" and later.when > 0


def test_everything_merged_newest_first(home):
    make_safari(home)
    make_chrome(home)
    _, conn = make_firefox(home)
    try:
        warnings = []
        links = browsers.everything(warnings.append)
    finally:
        conn.close()
    assert warnings == []
    urls = [link.url for link in links]
    assert "https://example.net/hidden" not in urls and "place:sort=8" not in urls
    assert len(urls) == len(set(urls))
    # Safari's bookmark and history and Chrome's bookmark (with a slash) are one link
    page = next(link for link in links if link.url.rstrip("/") == "https://example.org/a")
    assert set(page.places) == {"Safari bookmark", "Safari history", "Chrome bookmark"}
    assert page.title == "Page A in Chrome" or page.title == "Page A"
    assert page.folder in ("Favourites", "Bookmarks bar")
    fx = next(link for link in links if link.url == "https://example.edu/fx")
    assert fx.folder == "Bookmarks Toolbar › Science"  # not the tag folder
    assert {"bookmark", "history"} <= fx.kinds
    whens = [link.when for link in links]
    assert whens == sorted(whens, reverse=True)


def test_reading_leaves_the_files_alone(home):
    folder = make_safari(home)
    profile = make_chrome(home)
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in [*folder.iterdir(), *profile.iterdir()]}
    browsers.everything()
    after = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in [*folder.iterdir(), *profile.iterdir()]}
    assert before == after


def test_full_disk_access_is_explained(home, monkeypatch):
    make_safari(home)

    def denied(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(browsers, "safari_bookmarks", denied)
    monkeypatch.setattr(browsers.shutil, "copyfile", denied)
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    warnings = []
    assert browsers.stored(warnings.append) == []
    assert len(warnings) == 2
    assert all("Full Disk Access for Terminal" in warning for warning in warnings)


def test_arc_sidebar(home):
    (home / SUPPORT / "Arc/User Data").mkdir(parents=True)
    sidebar = {"sidebar": {"containers": [{"items": ["id1", {"id": "id1", "data": {"tab": {"savedURL": "https://example.io/pin", "savedTitle": "Pinned"}}}]}]}}
    (home / SUPPORT / "Arc/StorableSidebar.json").write_text(json.dumps(sidebar))
    links = browsers.everything()
    assert [(link.url, link.kind, link.places) for link in links] == [("https://example.io/pin", "pinned", ("Arc pinned",))]


# -- open tabs ---------------------------------------------------------------------


def test_open_tabs_only_asks_running_browsers(home, monkeypatch):
    asked = []
    monkeypatch.setattr(browsers, "is_running", lambda browser: browser.id in ("safari", "chrome"))

    def run(command, timeout):
        asked.append(command)
        assert command[:3] == ["osascript", "-l", "JavaScript"]
        rows = [["https://example.org/t1", "Tab one"]] if command[-2] == "Safari" else [["https://example.org/t2", ""]]
        return subprocess.CompletedProcess(command, 0, json.dumps(rows), "")

    monkeypatch.setattr(browsers, "_run", run)
    tabs = browsers.open_tabs()
    assert [command[-2:] for command in asked] == [["Safari", "name"], ["Google Chrome", "title"]]
    assert [(tab.url, tab.title, tab.browser, tab.kind) for tab in tabs] == [
        ("https://example.org/t1", "Tab one", "Safari", "tab"), ("https://example.org/t2", "https://example.org/t2", "Chrome", "tab"),
    ]


def test_open_tabs_explain_automation_permission(home, monkeypatch):
    monkeypatch.setattr(browsers, "is_running", lambda browser: browser.id in ("safari", "brave"))

    def run(command, timeout):
        if command[-2] == "Safari":
            return subprocess.CompletedProcess(command, 1, "", "execution error: Not authorized to send Apple events to Safari. (-1743)")
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(browsers, "_run", run)
    warnings = []
    assert browsers.open_tabs(warnings.append) == []
    assert len(warnings) == 2 and all("Automation" in warning for warning in warnings)
    assert "control Safari" in warnings[0] and "control Brave" in warnings[1]


def test_firefox_tabs_from_its_session(home, monkeypatch):
    session = {"windows": [{"tabs": [
        {"entries": [{"url": "https://example.org/back", "title": "Back"}, {"url": "https://example.org/now", "title": "Now"}], "index": 2},
        {"entries": []},
    ]}]}
    _, conn = make_firefox(home, session)
    conn.close()
    monkeypatch.setattr(browsers, "is_running", lambda browser: browser.id == "firefox")
    monkeypatch.setattr(browsers, "_run", lambda *args: pytest.fail("Firefox is not asked through osascript"))
    tabs = browsers.open_tabs()
    assert [(tab.url, tab.title, tab.browser) for tab in tabs] == [("https://example.org/now", "Now", "Firefox")]


# -- searching ---------------------------------------------------------------------


def test_find_by_kind_browser_words_and_dates(home, monkeypatch):
    make_safari(home)
    make_chrome(home)
    links = browsers.everything()
    assert {link.url for link in browsers.find("kind:reading", links)} == {"https://example.org/later"}
    assert {link.url for link in browsers.find("kind:chrome", links)} == {"https://example.com/chrome", "https://example.org/a/", "https://example.net/visited"}
    assert {link.url for link in browsers.find("subject:papers", links)} == {"https://arxiv.org/abs/1706.03762"}
    assert "https://example.org/later" not in {link.url for link in browsers.find("example -later", links)}
    assert {link.url for link in browsers.find("date:2026-10-30", links)} == {"https://example.org/later"}
    titles = [link.title for link in browsers.find("sort:title", links)]
    assert titles == sorted(titles, key=str.lower)


def test_browser_tab_lists_books(home):
    make_safari(home)
    books = sources.search(sources.BROWSER, "")
    by_url = {book.url: book for book in books}
    assert by_url["https://example.org/later"].source == sources.WEB
    attention = next(book for book in books if book.source == "arxiv")
    assert attention.key == "1706.03762" and attention.title == "Attention"
    assert "Safari" in by_url["https://example.org/later"].authors
    assert sources.search(sources.BROWSER, "kind:history")[0].url == "https://example.org/a"


# -- sending -------------------------------------------------------------------------


def test_send_to_browser_on_macos(home, monkeypatch):
    commands = []
    monkeypatch.setattr(browsers, "_run", lambda command, timeout: commands.append(command) or subprocess.CompletedProcess(command, 0, "", ""))
    assert browsers.send_to_browser("https://example.org/x") == "the default browser"
    assert browsers.send_to_browser("https://example.org/x", "brave") == "Brave"
    assert browsers.send_to_browser("https://example.org/x", "Safari") == "Safari"
    assert commands == [
        ["open", "https://example.org/x"], ["open", "-a", "Brave Browser", "https://example.org/x"], ["open", "-a", "Safari", "https://example.org/x"],
    ]
    with pytest.raises(ValueError):
        browsers.send_to_browser("javascript:alert(1)")
    with pytest.raises(ValueError):
        browsers.send_to_browser("https://example.org", "netscape")


def test_send_to_browser_on_linux(home, monkeypatch):
    monkeypatch.setattr(browsers, "PLATFORM", "linux")
    monkeypatch.setattr(browsers.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "firefox" else None)
    started = []

    class Popen:
        def __init__(self, command, **kwargs):
            assert kwargs["stdin"] is subprocess.DEVNULL
            started.append(command)

    monkeypatch.setattr(browsers.subprocess, "Popen", Popen)
    browsers.send_to_browser("https://example.org", "firefox")
    browsers.send_to_browser("https://example.org")
    assert started == [["/usr/bin/firefox", "https://example.org"], ["xdg-open", "https://example.org"]]
    with pytest.raises(OSError):
        browsers.send_to_browser("https://example.org", "chrome")


def test_child_processes_get_no_stdin(monkeypatch):
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(browsers.subprocess, "run", run)
    browsers._run(["true"], 1)
    assert seen["stdin"] is subprocess.DEVNULL
