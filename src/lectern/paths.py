"""Filesystem locations for local data."""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "lectern"
LEGACY_NAME = "gutenberg-tui"


def data_dir() -> Path:
    override = os.environ.get("LECTERN_DATA") or os.environ.get("GUTENBERG_TUI_DATA")
    path = Path(override) if override else Path(user_data_dir(APP_NAME))
    legacy = Path(user_data_dir(LEGACY_NAME))
    if not override and not path.exists() and legacy.exists():
        path = legacy  # from before the app was renamed; left where it is
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "catalog.db"


def books_dir() -> Path:
    path = data_dir() / "books"
    path.mkdir(parents=True, exist_ok=True)
    return path


def book_path(book_id: int) -> Path:
    """Texts from other sources than Gutenberg have negative ids."""
    name = f"{book_id}.txt" if book_id >= 0 else f"remote-{-book_id}.txt"
    return books_dir() / name
