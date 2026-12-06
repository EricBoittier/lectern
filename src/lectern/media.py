"""What can be played: media files, media addresses, video sites, podcasts, the Internet Archive.

A ``Track`` is one thing to play. ``of_book`` tells how a text of the lists
plays: instead of its text (a video page, an audio file, an Archive album) or
besides it (a podcast episode's enclosure, a Reddit or HN post's video link).
"""

from __future__ import annotations

import mimetypes
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from urllib.request import url2pathname

from lectern.catalog import Book

AUDIO = {
    ".mp3", ".m4a", ".m4b", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav", ".aif", ".aiff", ".wma", ".mka", ".alac",
    ".m3u", ".pls",  # radio playlists
}
VIDEO = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ogv", ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".m3u8", ".3gp"}

# Sites whose pages are a video or a song, for mpv's yt-dlp hook. host -> (pattern of the path, video?)
SITES: dict[str, tuple[str, bool]] = {
    "youtube.com": (r"/(watch|shorts/|live/|embed/|playlist)", True),
    "youtu.be": (r"/.+", True),
    "youtube-nocookie.com": (r"/embed/", True),
    "music.youtube.com": (r"/(watch|playlist)", False),
    "vimeo.com": (r"/(\d+|video/\d+)", True),
    "player.vimeo.com": (r"/video/\d+", True),
    "v.redd.it": (r"/.+", True),
    "streamable.com": (r"/\w+", True),
    "dailymotion.com": (r"/video/", True),
    "dai.ly": (r"/.+", True),
    "twitch.tv": (r"/(videos/\d+|[\w-]+/clip/)", True),
    "clips.twitch.tv": (r"/.+", True),
    "ted.com": (r"/talks/", True),
    "rumble.com": (r"/v\w+", True),
    "odysee.com": (r"/@", True),
    "bilibili.com": (r"/video/", True),
    "tiktok.com": (r"/@[^/]+/video/", True),
    "soundcloud.com": (r"/[^/]+/[^/]+", False),
    "bandcamp.com": (r"/(track|album)/", False),
    "mixcloud.com": (r"/[^/]+/[^/]+", False),
}
# PeerTube's watch pages, on whichever instance: /videos/watch/<uuid> or /w/<short uuid>.
PEERTUBE_PATH = re.compile(r"/(?:videos/watch/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|w/[1-9A-HJ-NP-Za-km-z]{22})/?")
# Internet Archive item kinds that play rather than read.
ARCHIVE_KINDS = {"audio": False, "etree": False, "movies": True}
ARCHIVE_AUDIO = ["VBR MP3", "128Kbps MP3", "MP3", "64Kbps MP3", "Ogg Vorbis", "Opus", "Flac", "Apple Lossless Audio", "WAVE"]
ARCHIVE_VIDEO = ["h.264", "h.264 IA", "MPEG4", "512Kb MPEG4", "WebM", "Ogg Video", "Matroska", "QuickTime"]
MAX_ARCHIVE_TRACKS = 200


@dataclass(frozen=True)
class Track:
    """One thing to play: a file's path or an address."""

    url: str
    title: str
    video: bool = False
    web: bool = False  # a page of a video site: needs mpv with yt-dlp

    @property
    def local(self) -> bool:
        return not self.url.startswith(("http://", "https://"))


def kind_of_name(name: str) -> str | None:
    """'audio' or 'video' for a file name or an address's path, else None."""
    suffix = Path(unquote(name)).suffix.lower()
    if suffix in AUDIO:
        return "audio"
    if suffix in VIDEO:
        return "video"
    guessed = mimetypes.guess_type(f"x{suffix}")[0] if suffix else None
    if guessed and guessed.split("/")[0] in ("audio", "video"):
        return guessed.split("/")[0]
    return None


def kind_of_type(mime: str) -> str | None:
    """'audio' or 'video' for a MIME type such as audio/mpeg."""
    major = mime.split("/")[0].strip().lower()
    return major if major in ("audio", "video") else None


def site_kind(url: str) -> str | None:
    """'audio' or 'video' when the address is a page of a known video or music site."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    for prefix in ("www.", "m."):
        host = host.removeprefix(prefix)
    found = SITES.get(host)
    if found is None and host.endswith(".bandcamp.com"):
        found = SITES["bandcamp.com"]
    if found is None:
        return "video" if PEERTUBE_PATH.fullmatch(parts.path or "") else None
    pattern, video = found
    return ("video" if video else "audio") if re.match(pattern, parts.path or "/") else None


def _title_from(location: str) -> str:
    name = Path(unquote(urlsplit(location).path) if "://" in location else location).name
    return Path(name).stem or location


def track_for(location: str, title: str = "", mime: str = "") -> Track | None:
    """A track for a path or an address, if it plays; ``mime`` is a type given with it (an enclosure's)."""
    location = location.strip()
    if not location:
        return None
    if location.startswith(("http://", "https://")):
        kind = kind_of_type(mime) or kind_of_name(urlsplit(location).path)
        if kind:
            return Track(location, title or _title_from(location), kind == "video")
        kind = site_kind(location)
        return Track(location, title or location, kind == "video", web=True) if kind else None
    if location.startswith("file://"):
        location = url2pathname(urlsplit(location).path)
    if "://" in location:
        return None
    path = Path(location).expanduser()
    kind = kind_of_name(path.name)
    try:
        exists = kind is not None and path.is_file()
    except OSError:
        exists = False
    return Track(str(path), title or path.stem, kind == "video") if exists else None


# -- texts of the lists ----------------------------------------------------

# Feed items' enclosures (podcast episodes), by the item's address. Kept in memory only.
enclosures: dict[str, tuple[str, str]] = {}


def archive_kind(book: Book) -> str | None:
    """The Archive's mediatype of an item that plays (audio, etree, movies)."""
    return book.bookshelves if book.source == "archive" and book.bookshelves in ARCHIVE_KINDS else None


def _linked(book: Book) -> str:
    """The address a post links to: Reddit and HN put it first in the summary."""
    first = book.summary.split("\n", 1)[0].strip() if book.summary else ""
    return first if first.startswith(("http://", "https://")) and " " not in first else ""


def of_book(book: Book) -> tuple[str, Track | None]:
    """How a text plays.

    ("archive", None): an Internet Archive album or film, its files listed later;
    ("own", track): the text is the media itself, played instead;
    ("linked", track): media that goes with the text, played besides it;
    ("", None): nothing to play.
    """
    if archive_kind(book):
        return "archive", None
    from lectern import mediasources

    if mediasources.handles(book.source):  # a result of the 🎵 Music & video tab (a podcast's show plays nothing)
        own = mediasources.track_of(book)
        return ("own", own) if own else ("", None)
    if book.source == "web":
        own = track_for(book.key, book.title) if book.key else None
        if own:
            return "own", own
    enclosure = enclosures.get(book.key) if book.source == "web" else None
    if enclosure:
        track = track_for(enclosure[0], book.title, enclosure[1])
        if track:
            return "linked", track
    link = _linked(book)
    if link:
        track = track_for(link, book.title)
        if track:
            return "linked", track
    return "", None


def playable(book: Book) -> bool:
    return of_book(book)[0] != ""


# -- the Internet Archive --------------------------------------------------


def archive_choice(files: list[dict], video: bool) -> list[dict]:
    """The files of an item to play, in order: one format, the first of the preferred that it has."""
    public = [f for f in files if f.get("private") != "true" and f.get("name")]
    wanted = ARCHIVE_VIDEO if video else ARCHIVE_AUDIO
    chosen: list[dict] = []
    for name in wanted:
        chosen = [f for f in public if f.get("format") == name]
        if chosen:
            break
    else:
        kind = "video" if video else "audio"
        chosen = [f for f in public if kind_of_name(f["name"]) == kind and f.get("source") != "metadata"]

    def order(entry: dict) -> tuple:
        number = re.match(r"\d+", str(entry.get("track") or ""))
        return (int(number.group()) if number else 1 << 30, entry["name"])

    return sorted(chosen, key=order)[:MAX_ARCHIVE_TRACKS]


def archive_tracks(identifier: str, mediatype: str = "", get_json: Callable[[str], dict] | None = None) -> list[Track]:
    """The tracks of an Internet Archive item. Blocking; ``get_json`` fetches (for tests)."""
    if get_json is None:
        from lectern import net, remote

        def get_json(url: str) -> dict:
            with net.client() as http:
                return remote.get_json(http, url)

    data = get_json(f"https://archive.org/metadata/{quote(identifier, safe='')}")
    mediatype = mediatype or str((data.get("metadata") or {}).get("mediatype") or "")
    video = ARCHIVE_KINDS.get(mediatype, False)
    files = data.get("files") or []
    chosen = archive_choice(files, video) or archive_choice(files, not video)
    album = str((data.get("metadata") or {}).get("title") or identifier)
    out = []
    for entry in chosen:
        name = entry["name"]
        url = f"https://archive.org/download/{quote(identifier, safe='')}/{quote(name)}"
        title = str(entry.get("title") or Path(name).stem)
        out.append(Track(url, title if len(chosen) > 1 else (entry.get("title") or album), kind_of_name(name) == "video"))
    return out
