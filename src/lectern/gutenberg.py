"""HTTP access to Project Gutenberg, falling back to its official mirrors."""

from __future__ import annotations

import gzip
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from lectern import net
from lectern.net import BookNotAvailable, Progress, ServiceUnavailable

__all__ = ["BookNotAvailable", "fetch_book", "fetch_catalog", "read_book"]

MAIN = "https://www.gutenberg.org"
MIRRORS = ("https://gutenberg.pglaf.org", "https://aleph.pglaf.org")
CATALOG_PATH = "/cache/epub/feeds/pg_catalog.csv.gz"
DEFAULT_BACKOFF = 600.0

_down_until: dict[str, float] = {}  # host -> monotonic time


def book_text_urls(book_id: int) -> list[str]:
    path = f"/cache/epub/{book_id}/pg{book_id}.txt"
    return [f"{MAIN}/ebooks/{book_id}.txt.utf-8"] + [mirror + path for mirror in MIRRORS]


def catalog_urls() -> list[str]:
    return [base + CATALOG_PATH for base in (MAIN, *MIRRORS)]


def _mark_down(host: str, response: httpx.Response | None = None) -> None:
    """Do not ask ``host`` again for a while, as told by Retry-After."""
    asked = net.retry_after(response) if response is not None else None
    delay = DEFAULT_BACKOFF if asked is None else asked
    _down_until[host] = time.monotonic() + delay


def _get_first(urls: list[str], progress: Progress | None = None) -> bytes:
    """GET the first URL that works.

    A 404 from gutenberg.org itself is final; mirrors may merely be behind.
    """
    hosts = {url: urlsplit(url).hostname or "" for url in urls}
    now = time.monotonic()
    usable = [url for url in urls if _down_until.get(hosts[url], 0) <= now]
    errors: list[str] = []
    missing = False
    for url in usable or urls:  # everything marked down: try anyway
        host = hosts[url]
        try:
            data = net.get_bytes(url, progress)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 410):
                if url.startswith(MAIN):
                    raise BookNotAvailable(url) from exc
                missing = True
                continue
            _mark_down(host, exc.response)
            errors.append(net.describe(exc))
        except httpx.TransportError as exc:
            _mark_down(host)
            errors.append(f"{host}: {net.describe(exc)}")
        else:
            return data
    if missing and not errors and usable == urls:
        raise BookNotAvailable(urls[0])
    if missing:
        errors.append("not found on the mirrors")
    raise ServiceUnavailable("; ".join(errors))


def fetch_catalog(dest: Path, progress: Progress | None = None) -> Path:
    data = _get_first(catalog_urls(), progress)
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    if not data.lstrip(b"\xef\xbb\xbf").startswith(b"Text#"):
        raise ServiceUnavailable("the server did not return the catalogue")
    return net.write_atomic(dest, data)


def fetch_book(book_id: int, dest: Path, progress: Progress | None = None) -> Path:
    return net.write_atomic(dest, _get_first(book_text_urls(book_id), progress))


def fetch_start(book_id: int, count: int) -> str:
    """The beginning of a book, from the first server that has it."""
    now = time.monotonic()
    urls = [url for url in book_text_urls(book_id) if _down_until.get(urlsplit(url).hostname or "", 0) <= now]
    with net.client() as http:
        for url in urls or book_text_urls(book_id):
            try:
                data = net.get_start(url, count, http)
            except httpx.HTTPStatusError as exc:
                _mark_down(urlsplit(url).hostname or "", exc.response)
                continue
            except httpx.TransportError:
                _mark_down(urlsplit(url).hostname or "")
                continue
            if data is not None:
                return data.decode("utf-8-sig", "ignore")
    raise BookNotAvailable(str(book_id))


def read_book(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")
