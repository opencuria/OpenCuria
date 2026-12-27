"""Durable records of the terminals the guests hold for the runner."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from src.services.state_database import StateDatabase

_SCHEMA = """
    CREATE TABLE IF NOT EXISTS terminals (
        terminal_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
        instance_id TEXT NOT NULL, control_path TEXT NOT NULL, owner TEXT,
        attached_at REAL NOT NULL, used_at REAL NOT NULL,
        closing INTEGER NOT NULL DEFAULT 0);
"""


@dataclass(frozen=True)
class TerminalRecord:
    """A terminal in a guest and whom it belongs to; its times are the clock's."""

    terminal_id: str
    workspace_id: uuid.UUID
    instance_id: str
    control_path: str
    #: Opaque id of the user who opened it. Nobody else may attach to it.
    owner: str | None
    #: When a client was last known to be attached.
    attached_at: float
    #: When it last got input or showed new output.
    used_at: float
    #: Whether it has to end.
    closing: bool = False


class TerminalStore:
    """Terminals the runner has to attach to or to end after a restart."""

    def __init__(self, state_dir: str | Path) -> None:
        self._db = StateDatabase(
            Path(state_dir) / "terminals.sqlite3", _SCHEMA, version=1
        )

    async def add(self, record: TerminalRecord) -> bool:
        """Record a terminal before it is opened; False if its id is taken."""
        values = (
            record.terminal_id,
            str(record.workspace_id),
            record.instance_id,
            record.control_path,
            record.owner,
            record.attached_at,
            record.used_at,
        )
        added = await self._db.call(
            lambda db: (
                db.execute(
                    "INSERT INTO terminals (terminal_id,workspace_id,instance_id,"
                    "control_path,owner,attached_at,used_at) VALUES (?,?,?,?,?,?,?)"
                    " ON CONFLICT (terminal_id) DO NOTHING",
                    values,
                ).rowcount
            )
        )
        return added == 1

    async def records(self) -> list[TerminalRecord]:
        """Return every terminal whose end is not proven."""

        def run(db: sqlite3.Connection) -> list[TerminalRecord]:
            rows = db.execute("SELECT * FROM terminals ORDER BY used_at")
            return [_record(row) for row in rows]

        return await self._db.call(run)

    async def save_times(self, times: Iterable[tuple[str, float, float]]) -> None:
        """Note when terminals were last attached and used, in this order."""
        rows = [(attached, used, terminal_id) for terminal_id, attached, used in times]
        await self._db.call(
            lambda db: db.executemany(
                "UPDATE terminals SET attached_at=?,used_at=? WHERE terminal_id=?",
                rows,
            )
        )

    async def close(self, terminal_id: str) -> None:
        """Note that a terminal has to end."""
        await self._db.call(
            lambda db: db.execute(
                "UPDATE terminals SET closing=1 WHERE terminal_id=?", (terminal_id,)
            )
        )

    async def forget(self, terminal_id: str) -> None:
        """Drop a terminal that has ended."""
        await self._db.call(
            lambda db: db.execute(
                "DELETE FROM terminals WHERE terminal_id=?", (terminal_id,)
            )
        )


def _record(row: sqlite3.Row) -> TerminalRecord:
    return TerminalRecord(
        terminal_id=row["terminal_id"],
        workspace_id=uuid.UUID(row["workspace_id"]),
        instance_id=row["instance_id"],
        control_path=row["control_path"],
        owner=row["owner"],
        attached_at=row["attached_at"],
        used_at=row["used_at"],
        closing=bool(row["closing"]),
    )
