"""Reading another application's sqlite database without disturbing it."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote


def _uri(path: Path, mode: str) -> str:
    return f"file:{quote(str(path.resolve()))}?{mode}"


@contextmanager
def read_only(path: Path) -> Iterator[sqlite3.Connection]:
    """A read-only connection to ``path``, which is never written to.

    The database is opened read-only; when its application holds a lock on
    it (Zotero does while running), a copy is read instead, with its
    write-ahead log so that the latest changes are there.
    """
    if not path.is_file():
        raise FileNotFoundError(path)
    conn = None
    try:
        conn = sqlite3.connect(_uri(path, "mode=ro"), uri=True, timeout=0.5)
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        conn = None
    if conn is not None:
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
        return
    with tempfile.TemporaryDirectory(prefix="lectern-") as folder:
        copy = Path(folder) / path.name
        shutil.copyfile(path, copy)
        wal = path.with_name(path.name + "-wal")
        if wal.is_file():
            shutil.copyfile(wal, copy.with_name(copy.name + "-wal"))
        conn = sqlite3.connect(str(copy))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
