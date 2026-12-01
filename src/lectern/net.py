"""Shared HTTP helpers: plain GETs, safe downloads and readable errors."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from lectern import activity

USER_AGENT = "terminal-text-reader/1.0"
MAX_DOCUMENT = 60_000_000
TIMEOUT = httpx.Timeout(60.0, connect=10.0)

Progress = Callable[[int, int | None], None]


class BookNotAvailable(Exception):
    """There is no readable plain-text edition."""


class TooLarge(Exception):
    """A document exceeds the size limit."""


@dataclass(frozen=True)
class Document:
    data: bytes
    content_type: str  # without parameters
    charset: str
    url: str  # after redirects


class Cancelled(Exception):
    """Raised by a progress callback to abandon a download."""


class ServiceUnavailable(Exception):
    """A site (and all its mirrors, if any) could not be reached."""


def client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})


def retry_after(response: httpx.Response) -> float | None:
    """Seconds from the Retry-After header, if it gives a number."""
    value = response.headers.get("Retry-After", "").strip()
    return float(value) if value.isdecimal() else None


def describe(exc: Exception) -> str:
    """A one-line, human-readable description of a failure."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        host = exc.request.url.host
        if code == 503:
            return f"{host} is temporarily unavailable (503)"
        if code == 429:
            wait = retry_after(exc.response)
            when = f"in {wait:.0f} s" if wait else "in a minute"
            return f"{host} asks us to slow down (429); try again {when}"
        return f"{host} answered HTTP {code}"
    if isinstance(exc, httpx.TimeoutException):
        return "the connection timed out"
    if isinstance(exc, httpx.TransportError):
        return f"connection problem ({exc or type(exc).__name__})"
    return str(exc) or type(exc).__name__


def write_atomic(dest: Path, data: bytes) -> Path:
    """Write ``data`` to ``dest`` so that a partial file is never visible."""
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=dest.name, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(name, dest)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return dest


def get_bytes(url: str, progress: Progress | None = None, http: httpx.Client | None = None) -> bytes:
    """GET a URL. Raises ``httpx.HTTPError`` on any failure."""
    return get_document(url, progress, http, max_bytes=None).data


def get_start(url: str, count: int, http: httpx.Client) -> bytes | None:
    """The first bytes of a file, or None if it does not exist."""
    activity.report(f"waiting for {httpx.URL(url).host}")
    with http.stream("GET", url, headers={"Range": f"bytes=0-{count - 1}"}) as response:
        if response.status_code in (401, 403, 404, 410):
            return None
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_bytes(8192):
            data += chunk
            if len(data) >= count:  # the server may ignore the range
                break
    return bytes(data[:count])


def get_document(
    url: str,
    progress: Progress | None = None,
    http: httpx.Client | None = None,
    max_bytes: int | None = MAX_DOCUMENT,
) -> Document:
    """GET a URL with its content type. Raises ``httpx.HTTPError`` or ``TooLarge``."""
    if http is None:
        with client() as http:
            return get_document(url, progress, http, max_bytes)
    host = httpx.URL(url).host
    activity.report(f"waiting for {host}")
    with http.stream("GET", url) as response:
        response.raise_for_status()
        length = response.headers.get("Content-Length")
        # Content-Length counts compressed bytes when the transfer is encoded.
        encoded = response.headers.get("Content-Encoding")
        total = int(length) if length and not encoded else None
        chunks = bytearray()
        for chunk in response.iter_bytes(65536):
            chunks += chunk
            of = f" of {activity.size(total)}" if total else ""
            activity.report(f"{host}: {activity.size(len(chunks))}{of}")
            if max_bytes is not None and len(chunks) > max_bytes:
                raise TooLarge(f"the document is larger than {max_bytes // 1_000_000} MB")
            if progress:
                progress(len(chunks), total)
    kind = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    return Document(bytes(chunks), kind, response.charset_encoding or "", str(response.url))
