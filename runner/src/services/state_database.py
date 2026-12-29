"""Private SQLite files in the runner's state directory.

After an update that does not work, the version before it comes back to the same
files. So a version only ever adds to them: every file says how many additions it
has seen (``user_version``, in JSON files ``schema``), a version makes the missing
ones, ignores what it does not know and never lowers the number. Statements name
their columns. What cannot be an addition gets a file of another name.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TypeVar

import structlog

logger = structlog.get_logger(__name__)

_T = TypeVar("_T")


def raise_version(db: sqlite3.Connection, version: int) -> None:
    """Note that *db* has the additions of *version*, unless it has more."""
    if db.execute("PRAGMA user_version").fetchone()[0] < version:
        db.execute(f"PRAGMA user_version={version}")


def open_state_file(path: Path, *, autocommit: bool = False) -> sqlite3.Connection:
    """Open the private database *path*, for one thread at a time.

    With *autocommit* only an explicit ``BEGIN`` starts a transaction.

    A damaged one is set aside as ``<name>.damaged`` for an empty one. The runner
    then knows less, but it works: the backend asks for what it misses, guests end
    processes nobody comes back to, and unknown operations count as interrupted.
    """
    try:
        return _open(path, autocommit=autocommit)
    except sqlite3.DatabaseError as exc:
        # Subclasses tell of a full disk, missing rights or our own mistakes.
        if type(exc) is not sqlite3.DatabaseError:
            raise
        logger.exception("state_file_damaged", file=path.name)
    for part in ("-wal", "-shm", ""):
        source = path.with_name(path.name + part)
        target = path.with_name(f"{path.name}.damaged{part}")
        target.unlink(missing_ok=True)
        if source.exists():
            source.replace(target)
    return _open(path, autocommit=autocommit)


def _open(path: Path, *, autocommit: bool) -> sqlite3.Connection:
    # Created privately first: SQLite gives its WAL files the same mode.
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.fchmod(descriptor, 0o600)
    os.close(descriptor)
    isolation = None if autocommit else "DEFERRED"
    db = sqlite3.connect(path, check_same_thread=False, isolation_level=isolation)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        finding = db.execute("PRAGMA quick_check(1)").fetchone()[0]
        if finding != "ok":
            raise sqlite3.DatabaseError(finding)
    except BaseException:
        db.close()
        raise
    return db


class StateDatabase:
    """One database of the runner; what it returned from is on the disk.

    ``schema`` creates missing tables and indexes. ``added_columns`` (table to
    column and its type) names what later versions added: files of earlier ones
    get it, and earlier ones read the file without it. Either one counts
    ``version`` up.
    """

    def __init__(
        self,
        path: Path,
        schema: str,
        added_columns: Mapping[str, Mapping[str, str]] | None = None,
        *,
        version: int,
    ) -> None:
        self.path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)
        # The worker threads take turns under the lock.
        db = open_state_file(path, autocommit=True)
        weakref.finalize(self, db.close)
        self._db = db
        db.row_factory = sqlite3.Row
        db.executescript(schema)
        for table, columns in (added_columns or {}).items():
            present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in present:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        raise_version(db, version)

    def run(self, operation: Callable[[sqlite3.Connection], _T]) -> _T:
        """Run *operation* as one transaction; its errors leave no trace."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                result = operation(self._db)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return result

    async def call(self, operation: Callable[[sqlite3.Connection], _T]) -> _T:
        """Run *operation* like :meth:`run` without blocking the event loop."""
        return await asyncio.to_thread(self.run, operation)
