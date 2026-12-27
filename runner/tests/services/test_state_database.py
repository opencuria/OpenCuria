"""Private SQLite files: transactions, privacy and files of earlier versions."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest
import structlog.testing

from src.services.state_database import StateDatabase

_SCHEMA = "CREATE TABLE IF NOT EXISTS things (name TEXT PRIMARY KEY);"


def _open(path: Path) -> StateDatabase:
    return StateDatabase(path, _SCHEMA, version=1)


def _version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def _names(db: sqlite3.Connection) -> list[str]:
    return [row["name"] for row in db.execute("SELECT name FROM things ORDER BY name")]


def _add(name: str):
    def operation(db: sqlite3.Connection) -> None:
        db.execute("INSERT INTO things (name) VALUES (?)", (name,))

    return operation


async def test_what_an_operation_wrote_is_there_for_the_next_process(tmp_path) -> None:
    database = _open(tmp_path / "things.sqlite3")
    await database.call(_add("a"))
    # Another connection sees it although this one is still open.
    assert _open(database.path).run(_names) == ["a"]


async def test_a_failed_operation_leaves_no_trace(tmp_path) -> None:
    database = _open(tmp_path / "things.sqlite3")

    def half(db: sqlite3.Connection) -> None:
        _add("half")(db)
        raise ValueError("no")

    with pytest.raises(ValueError, match="no"):
        await database.call(half)
    await database.call(_add("whole"))
    assert database.run(_names) == ["whole"]


async def test_concurrent_operations_take_turns(tmp_path) -> None:
    database = _open(tmp_path / "things.sqlite3")
    await asyncio.gather(*(database.call(_add(f"{n:02}")) for n in range(20)))
    assert len(database.run(_names)) == 20


def test_the_file_and_its_directory_are_private(tmp_path: Path) -> None:
    before = os.umask(0o022)
    try:
        database = _open(tmp_path / "nested" / "things.sqlite3")
        database.run(_add("a"))
    finally:
        os.umask(before)
    assert stat.S_IMODE(database.path.parent.stat().st_mode) == 0o700
    files = list(database.path.parent.iterdir())
    assert {file.suffix for file in files} >= {".sqlite3", ".sqlite3-wal"}
    assert {stat.S_IMODE(file.stat().st_mode) for file in files} == {0o600}


def test_files_of_earlier_versions_gain_columns_and_keep_their_rows(
    tmp_path: Path,
) -> None:
    path = tmp_path / "things.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(_SCHEMA)
        db.execute("INSERT INTO things VALUES ('old')")
    added = {"things": {"weight": "INTEGER NOT NULL DEFAULT 1"}}

    for _start in range(2):
        database = StateDatabase(path, _SCHEMA, added, version=2)
        rows = database.run(lambda db: db.execute("SELECT * FROM things").fetchall())
        assert [tuple(row) for row in rows] == [("old", 1)]
        assert _version(path) == 2

    # The earlier version goes on with the file: its inserts name their columns.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO things (name) VALUES ('older again')")


async def test_the_file_of_a_later_version_is_used_and_stays_one(
    tmp_path: Path,
) -> None:
    path = tmp_path / "things.sqlite3"
    later = StateDatabase(
        path, _SCHEMA, {"things": {"weight": "INTEGER NOT NULL DEFAULT 1"}}, version=2
    )
    later.run(_add("later"))

    # After an update that was taken back, and then done again.
    earlier = _open(path)
    await earlier.call(_add("earlier"))
    assert earlier.run(_names) == ["earlier", "later"]
    assert _version(path) == 2


def test_a_damaged_file_is_set_aside_and_said_so(tmp_path: Path) -> None:
    path = tmp_path / "things.sqlite3"
    path.write_bytes(b"what a disk without power left" * 500)
    path.with_name("things.sqlite3.damaged-wal").write_bytes(b"of an earlier one")

    with structlog.testing.capture_logs() as logs:
        database = _open(path)

    assert database.run(_names) == []
    assert path.with_name("things.sqlite3.damaged").read_bytes().startswith(b"what a")
    assert not path.with_name("things.sqlite3.damaged-wal").exists()
    [entry] = [log for log in logs if log["event"] == "state_file_damaged"]
    assert (entry["file"], entry["log_level"]) == ("things.sqlite3", "error")


def test_damage_inside_a_file_that_opens_is_found_at_once(tmp_path: Path) -> None:
    """Otherwise single operations would fail for ever after."""
    path = tmp_path / "things.sqlite3"
    database = _open(path)
    database.run(
        lambda db: db.executemany(
            "INSERT INTO things VALUES (?)", [(f"{n:0500}",) for n in range(200)]
        )
    )
    database.run(lambda _db: None)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    del database
    content = bytearray(path.read_bytes())
    content[8192:40960] = bytes(32768)
    path.write_bytes(content)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)

    assert _open(path).run(_names) == []
    assert path.with_name("things.sqlite3.damaged").exists()


def test_a_file_that_cannot_be_opened_is_no_damaged_one(tmp_path: Path) -> None:
    """It may be full of what the next start needs."""
    path = tmp_path / "things.sqlite3"
    _open(path).run(_add("kept"))
    full = sqlite3.OperationalError("disk I/O error")
    with (
        patch.object(sqlite3, "connect", side_effect=full),
        pytest.raises(sqlite3.OperationalError),
    ):
        _open(path)
    assert _open(path).run(_names) == ["kept"]
