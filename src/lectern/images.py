"""Pictures from open collections: what a result is, its licence, its thumbnail.

The 🖼 Images tab searches museums, archives and image sites (see
imagesources.py for each one). A result is an ``ImageResult``; to travel
through the lists, caches and start pages like any text it becomes a ``Book``
whose ``bookshelves`` field carries the image's details as JSON (``img:{…}``).

Licences are sorted into four kinds, shown on every result: free (public
domain, CC0, CC BY, CC BY-SA), restricted (NC or ND, the Unsplash and Pexels
licences), reserved (© the artist: fan art, DeviantArt, 4chan) and unknown.

Thumbnails are kept in ``data_dir()/thumbs``, at most ``THUMBS_MAX`` bytes;
the least recently used go first. Keys of the sources that need one live in
the keychain (service ``lectern-images``), never in a file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import asdict, dataclass, fields, replace
from functools import lru_cache
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import httpx

from lectern import net, paths, remote, text
from lectern.catalog import Book
from lectern.remote import MAX_SEARCH_WAIT, Tick, make_book, no_tick

CATEGORY = "images"
SERVICE = "lectern-images"  # the keychain's name for the keys
PREFIX = "img:"  # bookshelves of a Book that is an image
# Every image source, in the order of the tab.
NAMES = {
    "commons": "Wikimedia Commons", "openverse": "Openverse", "nasa": "NASA Images", "met": "The Met",
    "cleveland": "Cleveland Museum of Art", "smithsonian": "Smithsonian", "europeana": "Europeana",
    "iaimages": "Internet Archive images", "chan": "4chan", "deviantart": "DeviantArt", "danbooru": "Danbooru",
    "safebooru": "Safebooru", "unsplash": "Unsplash", "pexels": "Pexels", "braveimages": "Brave images",
    "flickr": "Flickr Commons",
}
ORDER = tuple(NAMES)
# Sources that work only with a key of the reader's: (keychain account, environment variable, where to get one).
KEYS = {
    "unsplash": ("unsplash", "UNSPLASH_ACCESS_KEY", "an Access Key of an app at unsplash.com/developers"),
    "pexels": ("pexels", "PEXELS_API_KEY", "an API key from pexels.com/api"),
    "flickr": ("flickr", "FLICKR_API_KEY", "an API key from flickr.com/services/apps/create"),
    "braveimages": ("", "BRAVE_API_KEY", "the Brave Search key of web search (websearch_key brave)"),
}
# Keys that make a source better but are not needed.
OPTIONAL_KEYS = {
    "smithsonian": ("smithsonian", "DATA_GOV_API_KEY", "an api.data.gov key (else DEMO_KEY: 30 searches an hour)"),
    "europeana": ("europeana", "EUROPEANA_API_KEY", "a Europeana API key (else the public demo key)"),
    "deviantart": ("deviantart", "DEVIANTART_KEYS", "client_id:client_secret of a DeviantArt app (else its RSS)"),
}
FAN_ART = ("chan", "deviantart", "danbooru", "safebooru")

THUMBS_MAX = 200_000_000  # bytes of thumbnails kept
THUMB_MAX_BYTES = 8_000_000  # a thumbnail larger than this is refused
THUMB_WORKERS = 4  # downloads at once

# -- settings (Settings › Images, in the catalogue's meta table) ------------------

OFF_KEY = "images_off"  # sources switched off, separated by spaces
BOARDS_KEY = "images_boards"  # 4chan boards (only worksafe ones are ever used)
DEFAULT_BOARDS = ("p", "w", "a", "c")


@dataclass
class Settings:
    off: frozenset[str] = frozenset()
    boards: tuple[str, ...] = DEFAULT_BOARDS
    keyed: frozenset[str] = frozenset()  # sources whose key exists


settings = Settings()


def parse_boards(value: str) -> tuple[str, ...]:
    found = tuple(dict.fromkeys(word.strip("/").lower() for word in re.split(r"[\s,]+", value) if word.strip("/")))
    return tuple(board for board in found if re.fullmatch(r"[a-z0-9]{1,10}", board)) or DEFAULT_BOARDS


def configure(get_meta: Callable[[str, str], str]) -> Settings:
    """Read the settings, and which keys exist (without reading them)."""
    global settings
    off = frozenset(get_meta(OFF_KEY, "").split()) & set(NAMES)
    boards = parse_boards(get_meta(BOARDS_KEY, ""))
    keyed = frozenset(source for source in KEYS if has_key(source))
    settings = Settings(off, boards, keyed)
    return settings


def save_settings(set_meta: Callable[[str, str], None], off: set[str], boards: tuple[str, ...]) -> None:
    set_meta(OFF_KEY, " ".join(sorted(off & set(NAMES))))
    set_meta(BOARDS_KEY, " ".join(boards))


def handles(source: str) -> bool:
    return source in NAMES


def usable(within: tuple[str, ...]) -> tuple[str, ...]:
    """The sources of ``within`` that can be searched: switched on, and with their key if they need one."""
    return tuple(
        source for source in within
        if not handles(source) or (source not in settings.off and (source not in KEYS or source in settings.keyed))
    )


def has_key(source: str) -> bool:
    from lectern import social

    if source == "braveimages":
        from lectern import websearch

        return bool(os.environ.get("BRAVE_API_KEY", "").strip()) or social.has_secret(websearch.SERVICE, "brave")
    account, env, _ = KEYS.get(source) or OPTIONAL_KEYS.get(source) or ("", "", "")
    return bool(account) and social.has_secret(SERVICE, account, env)


def get_key(source: str) -> str | None:
    from lectern import social

    if source == "braveimages":
        from lectern import websearch

        try:
            return websearch.get_key("brave")
        except websearch.SearchError:
            return None
    account, env, _ = KEYS.get(source) or OPTIONAL_KEYS.get(source) or ("", "", "")
    return social.get_secret(SERVICE, account, env) if account else None


def set_key(source: str, value: str) -> str:
    """Keep a source's key; returns where it went."""
    from lectern import social

    if source == "braveimages":
        from lectern import websearch

        where = websearch.set_key("brave", value)
    else:
        account = (KEYS.get(source) or OPTIONAL_KEYS.get(source) or ("", "", ""))[0]
        if not account:
            raise ValueError(f"{NAMES.get(source, source)} needs no key")
        if source == "deviantart" and ":" not in value:
            raise ValueError("DeviantArt's keys are client_id:client_secret")
        where = social.set_secret(SERVICE, account, value, f"Lectern images ({NAMES[source]})")
    global settings
    settings = replace(settings, keyed=settings.keyed | {source})
    return where


# -- a result -------------------------------------------------------------------

FREE, RESTRICTED, RESERVED, UNKNOWN = "free", "restricted", "reserved", "unknown"


@dataclass(frozen=True)
class ImageResult:
    source: str
    key: str  # unique within the source
    title: str
    creator: str = ""
    page_url: str = ""  # where the image is described
    image_url: str = ""  # the full image ("" until resolved, for the Internet Archive)
    thumb_url: str = ""
    view_url: str = ""  # a large rendition to look at, if the full image is huge
    width: int = 0
    height: int = 0
    licence: str = ""  # its name, such as "CC BY-SA 4.0"
    licence_url: str = ""
    status: str = UNKNOWN  # FREE, RESTRICTED, RESERVED or UNKNOWN
    date: str = ""
    description: str = ""
    credit: str = ""  # such as the museum's credit line, or the original source of fan art
    creator_url: str = ""
    extra: str = ""  # what a source needs later (Unsplash: the address to tell of a download)

    @property
    def shown_url(self) -> str:
        return self.view_url or self.image_url

    @property
    def source_name(self) -> str:
        return NAMES.get(self.source, self.source)


_PUBLIC = re.compile(r"public ?domain|publicdomain|\bpdm\b|\bcc0\b|cc-?zero|no known copyright|no restrictions|/mark/1\.0", re.I)
_RESTRICTED = re.compile(r"\bnc\b|\bnd\b|-nc\b|-nd\b|by-nc|by-nd|non-?commercial|no-?deriv|unsplash licen|pexels licen", re.I)
_FREE = re.compile(r"\bcc[ -]?by\b|creativecommons\.org/licenses/by(-sa)?/|\bgfdl\b|free art licen|\bcc-by|attribution(-share ?alike)?\b", re.I)
_RESERVED = re.compile(r"all rights reserved|©|\(c\)|copyright", re.I)


def licence_status(name: str, url: str = "") -> str:
    """FREE, RESTRICTED, RESERVED or UNKNOWN, from a licence's name and address."""
    words = f"{name} {url}"
    if _PUBLIC.search(words):
        return FREE
    if _RESTRICTED.search(words):
        return RESTRICTED
    if _FREE.search(words):
        return FREE
    if _RESERVED.search(words):
        return RESERVED
    return UNKNOWN


def licence_from_url(url: str) -> str:
    """A licence's name from its address: "CC BY-SA 3.0", "CC0 1.0", "Public Domain Mark"."""
    match = re.search(r"creativecommons\.org/licenses/([a-z-]+)/([\d.]+)", url, re.I)
    if match:
        return f"CC {match.group(1).upper()} {match.group(2)}"
    if re.search(r"publicdomain/zero", url, re.I):
        return "CC0 1.0"
    if re.search(r"publicdomain/mark", url, re.I):
        return "Public Domain Mark"
    match = re.search(r"rightsstatements\.org/vocab/([A-Za-z-]+)", url)
    if match:
        return {"NoC-US": "No copyright (US)", "NKC": "No known copyright", "InC": "In copyright"}.get(match.group(1), f"rights: {match.group(1)}")
    return ""


def mark(result: ImageResult) -> tuple[str, str, str]:
    """(symbol, words, style) that say how free the image is."""
    if result.status == FREE:
        return "✓", f"free: {result.licence or 'public domain'}", "green"
    if result.status == RESTRICTED:
        return "⚠", f"restricted: {result.licence or 'conditions apply'}", "bold yellow"
    if result.status == RESERVED:
        return "©", f"© {result.creator or 'the artist'}, all rights reserved", "bold red"
    return "?", f"licence unknown{': ' + result.licence if result.licence else ''} — assume all rights reserved", "bold yellow"


def attribution(result: ImageResult) -> str:
    """One line to put under the image wherever it is used."""
    out = f"“{result.title}”"
    if result.creator:
        out += f" by {result.creator}"
    out += f", {result.source_name}"
    if result.status == RESERVED:
        out += f". © {result.creator or 'the artist'}, all rights reserved"
    elif result.licence:
        out += f". {result.licence}" + (f" ({result.licence_url})" if result.licence_url else "")
    else:
        out += ". Licence unknown"
    if result.credit and result.credit not in out:
        out += f". {result.credit}"
    if result.page_url:
        out += f". {result.page_url}"
    return out


def clean_url(url: str) -> str:
    """An address without tracking parameters (utm_…); "" for anything but http(s)."""
    url = (url or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return ""
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith("utm_")]
    return urlunsplit(parts._replace(query=urlencode(query)))


def plain(markup: str, limit: int = 0) -> str:
    """Text of an HTML snippet, on one line."""
    from lectern import documents

    value = documents.fragment_text(markup) if ("<" in markup or "&" in markup) else markup
    value = " ".join(text.strip_controls(value).split())
    return value[:limit].rstrip() + "…" if limit and len(value) > limit else value


def number(value) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


# -- as a Book --------------------------------------------------------------------


def to_book(result: ImageResult) -> Book:
    data = {f.name: getattr(result, f.name) for f in fields(result) if getattr(result, f.name) and f.name not in ("source", "key")}
    return make_book(
        result.source, result.key, result.title or result.key, authors=result.creator,
        subjects=mark(result)[1], issued=result.date[:10], summary=result.description,
        bookshelves=PREFIX + json.dumps(data, ensure_ascii=False, separators=(",", ":")),
    )


def to_books(results: list[ImageResult]) -> list[Book]:
    return [to_book(result) for result in results if result.thumb_url or result.image_url]


@lru_cache(maxsize=2048)
def _decode(source: str, key: str, data: str) -> ImageResult | None:
    try:
        values = json.loads(data)
        known = {f.name for f in fields(ImageResult)}
        return ImageResult(source=source, key=key, **{name: value for name, value in values.items() if name in known})
    except (ValueError, TypeError):
        return None


def result_of(book: Book | None) -> ImageResult | None:
    """The image a Book stands for, or None if it is not one."""
    if book is None or not book.bookshelves.startswith(PREFIX):
        return None
    return _decode(book.source, book.key, book.bookshelves[len(PREFIX):])


def is_image_book(book: Book | None) -> bool:
    return result_of(book) is not None


# -- thumbnails --------------------------------------------------------------------

_thumb_lock = threading.Lock()
_since_prune = 0


def thumbs_dir() -> Path:
    path = paths.data_dir() / "thumbs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _suffix(url: str, kind: str = "") -> str:
    name = unquote(urlsplit(url).path).lower()
    for suffix in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        if name.endswith(suffix):
            return suffix
    sub = kind.partition("/")[2].split("+")[0]
    return "." + (re.sub(r"[^a-z0-9]", "", sub) or "img")


def cached_thumbnail(result: ImageResult) -> Path | None:
    url = result.thumb_url or result.shown_url
    if not url:
        return None
    stem = hashlib.sha256(url.encode()).hexdigest()[:24]
    for path in thumbs_dir().glob(stem + ".*"):
        try:
            os.utime(path)  # recently used
        except OSError:
            pass
        return path
    return None


def thumbnail(result: ImageResult, tick: Tick = no_tick, http: httpx.Client | None = None) -> Path:
    """The thumbnail of an image on disk, downloaded once. Raises on failure."""
    found = cached_thumbnail(result)
    if found is not None:
        return found
    url = result.thumb_url or result.shown_url
    if not url:
        raise ValueError("no thumbnail")
    own = http is None
    http = http or net.client()
    try:
        response = remote.get(http, url, None, tick, MAX_SEARCH_WAIT)
    finally:
        if own:
            http.close()
    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if not kind.startswith("image/"):
        raise ValueError(f"not an image ({kind or 'unknown type'})")
    if len(response.content) > THUMB_MAX_BYTES:
        raise ValueError("the thumbnail is too large")
    path = thumbs_dir() / (hashlib.sha256(url.encode()).hexdigest()[:24] + _suffix(url, kind))
    net.write_atomic(path, response.content)
    global _since_prune
    with _thumb_lock:
        _since_prune += 1
        due = _since_prune >= 25
        if due:
            _since_prune = 0
    if due:
        prune_thumbs()
    return path


def prune_thumbs(limit: int = THUMBS_MAX) -> int:
    """Remove the least recently used thumbnails until they fit in ``limit`` bytes; how many went."""
    entries = []
    for path in thumbs_dir().iterdir():
        try:
            info = path.stat()
        except OSError:
            continue
        entries.append((max(info.st_mtime, info.st_atime), info.st_size, path))
    total = sum(size for _, size, _ in entries)
    removed = 0
    if total <= limit:
        return 0
    for _, size, path in sorted(entries, key=lambda entry: entry[0]):
        if total <= limit * 0.8:  # some room, so that pruning is not needed after every download
            break
        path.unlink(missing_ok=True)
        total -= size
        removed += 1
    return removed


# -- searching (each source in imagesources.py) --------------------------------------


def search(source: str, words: str, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None) -> list[Book]:
    """Images of ``source`` for ``words``; without words, what it features. Blocking."""
    from lectern import imagesources

    if source not in usable((source,)):
        return []
    with net.client() as http:
        found = imagesources.search(http, source, words.strip(), tick, warn) if words.strip() else imagesources.featured(http, source, tick, warn)
    return to_books(found)


def featured(source: str, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None) -> list[Book]:
    return search(source, "", tick, warn)


RANDOM_WORDS = (
    "sea", "moon", "flower", "bird", "mountain", "river", "tree", "horse", "star", "garden", "bridge", "lighthouse",
    "cat", "forest", "harbour", "snow", "autumn", "portrait", "map", "ship", "butterfly", "castle", "rain", "city",
)


def random(source: str, count: int = 10, tick: Tick = no_tick, warn: Callable[[str], None] = lambda message: None) -> list[Book]:
    """A few images of ``source`` at random: its own random pick where it has one, else a random word's."""
    import random as chance

    from lectern import imagesources

    if source not in usable((source,)):
        return []
    with net.client() as http:
        found = imagesources.random_pick(http, source, count, tick, warn)
        if found is None:
            found = imagesources.search(http, source, chance.choice(RANDOM_WORDS), tick, warn)
    books = to_books(found)
    return chance.sample(books, min(count, len(books)))


def resolve(result: ImageResult, tick: Tick = no_tick) -> ImageResult:
    """The result with its full image's address, asked for if it was not known yet."""
    if result.image_url:
        return result
    from lectern import imagesources

    with net.client() as http:
        return imagesources.resolve(http, result, tick)


# -- using an image ---------------------------------------------------------------------


def attachment_folder(vault: Path, note: Path | None = None) -> Path:
    """Where Obsidian puts attachments: its attachmentFolderPath, else <vault>/Attachments."""
    from lectern import vault as vaults

    setting = str(vaults._app_settings(vault).get("attachmentFolderPath", "") or "").strip()
    if not setting:
        return vault / "Attachments"
    if setting == "/":
        return vault
    if setting.startswith("./"):
        base = note.parent if note is not None else vault
        rest = setting[2:].strip("/")
        return base / rest if rest else base
    folder = (vault / setting.strip("/")).resolve()
    return folder if folder.is_relative_to(vault.resolve()) else vault / "Attachments"


def file_name(result: ImageResult, suffix: str) -> str:
    """A file name for a saved image: its title, its source and key, and the suffix."""
    stem = re.sub(r"[^\w\- ]+", "", result.title, flags=re.UNICODE).strip()
    stem = re.sub(r"\s+", " ", stem)[:60].strip() or "image"
    tag = hashlib.sha1(f"{result.source}:{result.key}".encode()).hexdigest()[:6]
    return f"{stem} ({result.source} {tag}){suffix}"


def save(result: ImageResult, folder: Path, tick: Tick = no_tick) -> Path:
    """Download the image into ``folder``; the same image twice is kept once. Blocking."""
    from lectern import imageview

    result = resolve(result, tick)
    errors = []
    for url in dict.fromkeys(u for u in (result.image_url, result.view_url, result.thumb_url) if u):
        try:
            downloaded = imageview.fetch(url, tick)
            break
        except (ValueError, httpx.HTTPError) as exc:
            errors.append(exc)
    else:
        raise errors[0] if errors else ValueError("the image has no address")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / file_name(result, downloaded.suffix or ".jpg")
    data = downloaded.read_bytes()
    if not (target.exists() and target.read_bytes() == data):
        net.write_atomic(target, data)
    if result.source == "unsplash":  # Unsplash's terms: tell it when a photo is downloaded
        from lectern import imagesources

        imagesources.unsplash_downloaded(result)
    return target


def note_lines(result: ImageResult, embedded: str) -> list[str]:
    """What inserting an image adds to a note: the embed and the attribution."""
    symbol, words, _ = mark(result)
    lines = ["", f"![[{embedded}]]", f"*{attribution(result)}*"]
    if result.status != FREE:
        lines.append(f"*{words}*" if words.startswith(symbol) else f"*{symbol} {words}*")
    return lines


def reference(result: ImageResult, accessed: str = ""):
    """The image as a @misc entry of references.bib."""
    from lectern import citation

    year = re.search(r"(?<!\d)(\d{4})(?!\d)", result.date or "")
    _, words, _ = mark(result)
    return citation.Reference(
        kind="image", title=result.title, authors=(result.creator,) if result.creator else (),
        year=year.group(1) if year else "", date=result.date[:10], url=result.page_url or result.image_url,
        publisher=result.source_name, note=f"Image. {words}" + (f" ({result.licence_url})" if result.licence_url else ""),
        accessed=accessed,
    )


def describe(result: ImageResult):
    """The details of an image for the preview and the viewer."""
    from rich.text import Text

    out = Text()
    out.append(result.title + "\n", style="bold")
    if result.creator:
        out.append(f"{result.creator}\n", style="italic")
    symbol, words, style = mark(result)
    out.append(f"{symbol} {words}\n", style=style)
    if result.licence_url:
        out.append(f"  {result.licence_url}\n", style="dim")
    facts = [result.source_name]
    if result.date:
        facts.append(result.date[:10])
    if result.width and result.height:
        facts.append(f"{result.width}×{result.height}")
    out.append(" · ".join(facts) + "\n", style="cyan")
    if result.credit:
        out.append(f"{result.credit}\n", style="dim")
    if result.description:
        out.append("\n" + result.description[:1200] + "\n")
    if result.page_url:
        out.append(f"\n{result.page_url}\n", style="dim underline")
    out.append(f"\n{attribution(result)}\n", style="dim italic")
    return out


def as_dict(result: ImageResult) -> dict:
    return asdict(result)
