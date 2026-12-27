"""Durable ids of accepted requests, so none of them takes effect twice.

Rows name requests and guest processes, never commands, environments or output.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path

from .state_database import StateDatabase
from .steady_clock import CLOCK

#: Seconds a request stays known; the backend gave up on it long before.
_KNOWN_SECONDS = 60 * 60

_SCHEMA = """
    CREATE TABLE IF NOT EXISTS requests (
        request_id TEXT PRIMARY KEY, accepted_at REAL NOT NULL,
        state TEXT NOT NULL,
        workspace_id TEXT, instance_id TEXT, guest_token TEXT,
        control_path TEXT, deadline REAL);
    CREATE INDEX IF NOT EXISTS requests_age ON requests(accepted_at);
"""


@dataclass(frozen=True)
class CommandRecord:
    """A command in a guest that goes on without this process."""

    request_id: str
    workspace_id: uuid.UUID
    instance_id: str
    #: The guest boot that got it.
    guest_token: dict[str, str]
    control_path: str
    #: When the command has to be over.
    deadline: float
    #: Whether nobody waits for its result and it has to end.
    ending: bool = False


class RequestStore:
    """Requests that must not run again after a restart of the runner."""

    def __init__(self, state_dir: str | Path) -> None:
        self._db = StateDatabase(
            Path(state_dir) / "requests.sqlite3", _SCHEMA, version=1
        )

    async def accept(
        self, request_id: str, command: CommandRecord | None = None
    ) -> bool:
        """Record a request before it takes effect; False: it was there before."""

        def run(db: sqlite3.Connection) -> bool:
            now = CLOCK.now()
            db.execute(
                "DELETE FROM requests WHERE accepted_at<? "
                "AND state NOT IN ('running','ending')",
                (now - _KNOWN_SECONDS,),
            )
            target = (None, None, None, None, None)
            if command is not None:
                target = (
                    str(command.workspace_id),
                    command.instance_id,
                    json.dumps(command.guest_token),
                    command.control_path,
                    command.deadline,
                )
            inserted = db.execute(
                "INSERT OR IGNORE INTO requests (request_id,accepted_at,state,"
                "workspace_id,instance_id,guest_token,control_path,deadline) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (request_id, now, "running" if command else "accepted", *target),
            )
            return inserted.rowcount == 1

        return await self._db.call(run)

    async def commands(self) -> list[CommandRecord]:
        """Return the commands whose end nobody has seen to yet."""

        def run(db: sqlite3.Connection) -> list[CommandRecord]:
            rows = db.execute(
                "SELECT * FROM requests WHERE state IN ('running','ending') "
                "ORDER BY accepted_at"
            )
            return [_command(row) for row in rows]

        return await self._db.call(run)

    async def end_command(self, request_id: str) -> CommandRecord | None:
        """Note that a running command has to end; None if it does not run."""

        def run(db: sqlite3.Connection) -> CommandRecord | None:
            changed = db.execute(
                "UPDATE requests SET state='ending' "
                "WHERE request_id=? AND state='running'",
                (request_id,),
            )
            if changed.rowcount == 0:
                return None
            return _command(
                db.execute(
                    "SELECT * FROM requests WHERE request_id=?", (request_id,)
                ).fetchone()
            )

        return await self._db.call(run)

    async def settle_command(self, request_id: str) -> None:
        """Note that nothing is left to do for a command."""
        await self._change(
            "UPDATE requests SET state='settled' WHERE request_id=?", request_id
        )

    async def forget(self, request_id: str) -> None:
        """Drop a request that took no effect: it may be sent again."""
        await self._change("DELETE FROM requests WHERE request_id=?", request_id)

    async def _change(self, statement: str, request_id: str) -> None:
        await self._db.call(lambda db: db.execute(statement, (request_id,)))


def _command(row: sqlite3.Row) -> CommandRecord:
    return CommandRecord(
        request_id=row["request_id"],
        workspace_id=uuid.UUID(row["workspace_id"]),
        instance_id=row["instance_id"],
        guest_token=json.loads(row["guest_token"]),
        control_path=row["control_path"],
        deadline=row["deadline"],
        ending=row["state"] == "ending",
    )


def configured(store: RequestStore | None) -> RequestStore:
    """Return the store; the composition root sets it before the first request."""
    if store is None:
        raise RuntimeError("Request persistence is not configured")
    return store
