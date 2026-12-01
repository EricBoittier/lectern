"""Shared HTTP helpers: plain GETs, safe downloads and readable errors."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Callable

import httpx

USER_AGENT = "terminal-text-reader/1.0"
TIMEOUT = httpx.Timeout(60.0, connect=10.0)

Progress = Callable[[int, int | None], None]


class BookNotAvailable(Exception):
    """There is no readable plain-text edition."""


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
    if http is None:
        with client() as http:
            return get_bytes(url, progress, http)
    with http.stream("GET", url) as response:
        response.raise_for_status()
        length = response.headers.get("Content-Length")
        # Content-Length counts compressed bytes when the transfer is encoded.
        encoded = response.headers.get("Content-Encoding")
        total = int(length) if length and not encoded else None
        chunks = bytearray()
        for chunk in response.iter_bytes(65536):
            chunks += chunk
            if progress:
                progress(len(chunks), total)
    return bytes(chunks)
