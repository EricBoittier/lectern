"""Helpers shared by the online sources."""

from __future__ import annotations

import hashlib
import time
from typing import Callable

import httpx

from lectern import activity, net, text
from lectern.catalog import Book

SEARCH_LIMIT = 50
MAX_WAIT = 90.0  # longest Retry-After to sit out during a download
MAX_SEARCH_WAIT = 20.0  # the same during a search
MAX_RETRIES = 4

Tick = Callable[[], None]


def no_tick() -> None:
    pass


def remote_id(source: str, key: str) -> int:
    """A stable id for a text without a Gutenberg number: always negative."""
    digest = hashlib.sha256(f"{source}\0{key}".encode()).digest()
    return -1 - int.from_bytes(digest[:6], "big")


def make_book(source: str, key: str, title: str, **fields: str) -> Book:
    summary = text.strip_controls(fields.pop("summary", "")).strip()
    values = dict(authors="", language="", subjects="", bookshelves="", issued="")
    values.update(fields)
    values = {name: _one_line(value) for name, value in values.items()}
    return Book(id=remote_id(source, key), title=_one_line(title) or key, source=source, key=key, summary=summary, **values)


def _one_line(value: str) -> str:
    return " ".join(text.strip_controls(value).split())


def wait(seconds: float, tick: Tick) -> None:
    """Sleep, calling ``tick`` regularly so that it can cancel the download."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        tick()
        time.sleep(min(left, 0.25))


def get(http: httpx.Client, url: str, params=None, tick: Tick = no_tick, max_wait: float = MAX_WAIT) -> httpx.Response:
    """GET, waiting when told to slow down. Raises ``httpx.HTTPError``."""
    for attempt in range(MAX_RETRIES + 1):
        tick()
        activity.report(f"waiting for {httpx.URL(url).host}")
        response = http.get(url, params=params)
        if response.status_code not in (429, 503):
            break
        asked = net.retry_after(response)
        delay = 5.0 * 2**attempt if asked is None else max(asked, 1.0)
        if attempt == MAX_RETRIES or delay > max_wait:
            break
        activity.report(f"{httpx.URL(url).host} asks us to wait {delay:.0f} s")
        wait(delay, tick)
    response.raise_for_status()
    return response


def get_json(http: httpx.Client, url: str, params=None, tick: Tick = no_tick, max_wait: float = MAX_WAIT) -> dict:
    return get(http, url, params, tick, max_wait).json()
