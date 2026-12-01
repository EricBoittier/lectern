"""What the app is busy with, for the user to see."""

from __future__ import annotations

import itertools
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator

_current = threading.local()
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


@dataclass
class Activity:
    label: str
    started: float = field(default_factory=time.monotonic)
    detail: str = ""
    quiet: bool = False  # background work that is not worth a line at once

    def line(self) -> str:
        seconds = time.monotonic() - self.started
        spin = SPINNER[int(seconds * 10) % len(SPINNER)]
        detail = f" — {self.detail}" if self.detail else ""
        return f"{spin} {self.label}{detail}" + (f"  {seconds:.0f} s" if seconds >= 1 else "")


class Activities:
    """The running activities. Safe to use from any thread."""

    def __init__(self) -> None:
        self._items: dict[int, Activity] = {}
        self._numbers = itertools.count()

    @contextmanager
    def run(self, label: str, quiet: bool = False) -> Iterator[Activity]:
        """Show an activity while the block runs; reports of this thread go to it."""
        number, item = next(self._numbers), Activity(label, quiet=quiet)
        self._items[number] = item
        outer = getattr(_current, "item", None)
        _current.item = item
        try:
            yield item
        finally:
            _current.item = outer
            self._items.pop(number, None)

    def list(self) -> list[Activity]:
        return list(self._items.values())

    def line(self) -> str:
        """One line about the most important activity, or ''."""
        now = time.monotonic()
        items = [item for item in self.list() if not item.quiet or now - item.started > 1.5]
        if not items:
            return ""
        items.sort(key=lambda item: (item.quiet, item.started))
        more = f"   (+{len(items) - 1} more)" if len(items) > 1 else ""
        return items[0].line() + more


def report(detail: str) -> None:
    """Say what the current thread is doing, if anyone is watching."""
    item = getattr(_current, "item", None)
    if item is not None:
        item.detail = detail


def size(count: int) -> str:
    return f"{count / 1_000_000:.1f} MB" if count >= 1_000_000 else f"{count / 1000:.0f} kB"
