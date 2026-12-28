"""Durable managed stream associations, excluding argv and environment secrets."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from src.services.state_database import StateDatabase
from src.services.steady_clock import CLOCK

#: Seconds an ended owner and its streams stay known: no request comes so late.
_KNOWN_SECONDS = 30 * 24 * 60 * 60
_SCHEMA = """
    CREATE TABLE IF NOT EXISTS intents (
        connection_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
        instance_id TEXT NOT NULL,
        lease_id TEXT NOT NULL, epoch TEXT NOT NULL,
        control_path TEXT NOT NULL, state TEXT NOT NULL,
        guest_token TEXT);
    CREATE INDEX IF NOT EXISTS intents_owner ON intents(lease_id);
    CREATE INDEX IF NOT EXISTS intents_workspace
        ON intents(workspace_id, instance_id, state);
    CREATE TABLE IF NOT EXISTS ended_owners (
        lease_id TEXT PRIMARY KEY);
"""
#: LEGACY(runner-state-columns): files of earlier versions gain them when opened.
_ADDED_COLUMNS = {
    "intents": {
        "exit_code": "INTEGER",
        "end_error": "TEXT",
        "undelivered": "INTEGER NOT NULL DEFAULT 0",
    },
    "ended_owners": {"ended_at": "REAL"},
}


class StreamIntent(TypedDict):
    """One managed stream bound to its workspace instance and owner lease."""

    connection_id: str
    workspace_id: str
    instance_id: str
    lease_id: str
    epoch: str
    control_path: str
    state: str


@dataclass(frozen=True)
class RecordedEnd:
    """How a stream ended: with an exit code or with an error."""

    exit_code: int | None
    error: str | None
    #: Whether the backend does not know it yet.
    undelivered: bool


class StreamIntentRow(StreamIntent):
    """A persisted intent; ``guest_token`` is the probed token as JSON text."""

    guest_token: str | None
    end: RecordedEnd | None


def _intent_row(row: sqlite3.Row) -> StreamIntentRow:
    """Return one ``intents`` row."""
    end = RecordedEnd(row["exit_code"], row["end_error"], bool(row["undelivered"]))
    return {
        "connection_id": row["connection_id"],
        "workspace_id": row["workspace_id"],
        "instance_id": row["instance_id"],
        "lease_id": row["lease_id"],
        "epoch": row["epoch"],
        "control_path": row["control_path"],
        "state": row["state"],
        "guest_token": row["guest_token"],
        "end": None if end.exit_code is None and end.error is None else end,
    }


def _forget_long_ended(db: sqlite3.Connection) -> None:
    """Delete owners that ended long ago, with what is settled of their streams."""
    now = CLOCK.now()
    # Earlier versions do not note when.
    db.execute("UPDATE ended_owners SET ended_at=? WHERE ended_at IS NULL", (now,))
    limit = (now - _KNOWN_SECONDS,)
    db.execute(
        "DELETE FROM intents WHERE state='closed' AND NOT undelivered AND lease_id "
        "IN (SELECT lease_id FROM ended_owners WHERE ended_at<?)",
        limit,
    )
    db.execute(
        "DELETE FROM ended_owners WHERE ended_at<? "
        "AND lease_id NOT IN (SELECT lease_id FROM intents)",
        limit,
    )


class StreamIntentStore:
    """Single-writer SQLite intents and owner tombstones survive runner crashes."""

    def __init__(self, state_dir: str | Path) -> None:
        self._db = StateDatabase(
            Path(state_dir) / "stream_intents.sqlite3",
            _SCHEMA,
            _ADDED_COLUMNS,
            version=1,
        )
        self.path = self._db.path

    async def reserve(
        self, intent: StreamIntent, guest_token: dict[str, str] | None = None
    ) -> None:
        """Commit an association before any guest-side launch effect.

        A start that a crash interrupted finds its own association again.
        """
        token = json.dumps(guest_token) if guest_token else None

        def run(db: sqlite3.Connection) -> None:
            if db.execute(
                "SELECT 1 FROM ended_owners WHERE lease_id=?", (intent["lease_id"],)
            ).fetchone():
                raise ValueError("Stream owner has ended")
            known = db.execute(
                "SELECT * FROM intents WHERE connection_id=?",
                (intent["connection_id"],),
            ).fetchone()
            if known and all(known[name] == value for name, value in intent.items()):
                db.execute(
                    "UPDATE intents SET guest_token=? WHERE connection_id=?",
                    (token, intent["connection_id"]),
                )
                return
            db.execute(
                "INSERT INTO intents (connection_id,workspace_id,instance_id,"
                "lease_id,epoch,control_path,state,guest_token) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    intent["connection_id"],
                    intent["workspace_id"],
                    intent["instance_id"],
                    intent["lease_id"],
                    intent["epoch"],
                    intent["control_path"],
                    intent["state"],
                    token,
                ),
            )

        await self._db.call(run)

    async def get(self, connection_id: str) -> StreamIntentRow | None:
        """Read even a closed tombstone (required for workspace authorization)."""

        def run(db: sqlite3.Connection) -> StreamIntentRow | None:
            row = db.execute(
                "SELECT * FROM intents WHERE connection_id=?", (connection_id,)
            ).fetchone()
            return _intent_row(row) if row else None

        return await self._db.call(run)

    async def owner_rows(self, lease_id: str) -> list[StreamIntentRow]:
        """Atomically fence new reservations and list every owner's intent."""

        def run(db: sqlite3.Connection) -> list[StreamIntentRow]:
            db.execute(
                "INSERT OR IGNORE INTO ended_owners (lease_id,ended_at) VALUES (?,?)",
                (lease_id, CLOCK.now()),
            )
            _forget_long_ended(db)
            return [
                _intent_row(r)
                for r in db.execute(
                    "SELECT * FROM intents WHERE lease_id=?", (lease_id,)
                )
            ]

        return await self._db.call(run)

    async def set_state(self, connection_id: str, state: str) -> None:
        """Persist closing/closed without deleting the durable authorization."""

        def run(db: sqlite3.Connection) -> None:
            db.execute(
                "UPDATE intents SET state=? WHERE connection_id=? "
                "AND state != 'closed'",
                (state, connection_id),
            )

        await self._db.call(run)

    async def record_end(
        self, connection_id: str, exit_code: int | None, error: str | None
    ) -> None:
        """Persist how a stream ended until the backend confirmed that."""

        def run(db: sqlite3.Connection) -> None:
            db.execute(
                "UPDATE intents SET exit_code=?, end_error=?, undelivered=1 "
                "WHERE connection_id=?",
                (exit_code, error, connection_id),
            )

        await self._db.call(run)

    async def end_delivered(self, connection_id: str) -> None:
        """Note that the stream's end need not be told any more."""

        def run(db: sqlite3.Connection) -> None:
            db.execute(
                "UPDATE intents SET undelivered=0 WHERE connection_id=?",
                (connection_id,),
            )

        await self._db.call(run)

    async def list_recoverable(self) -> list[StreamIntentRow]:
        """List what a new runner process has to take up or to finish."""

        def run(db: sqlite3.Connection) -> list[StreamIntentRow]:
            return [
                _intent_row(r)
                for r in db.execute(
                    "SELECT * FROM intents WHERE state != 'closed' OR undelivered"
                )
            ]

        return await self._db.call(run)

    async def list_unfinished(
        self, workspace_id: str | None = None, instance_id: str | None = None
    ) -> list[StreamIntentRow]:
        """List recovery intents without the closed ones.

        ``None`` leaves the workspace or instance unfiltered.
        """

        def run(db: sqlite3.Connection) -> list[StreamIntentRow]:
            return [
                _intent_row(r)
                for r in db.execute(
                    "SELECT * FROM intents WHERE state != 'closed' "
                    "AND (:workspace_id IS NULL OR workspace_id=:workspace_id) "
                    "AND (:instance_id IS NULL OR instance_id=:instance_id)",
                    {"workspace_id": workspace_id, "instance_id": instance_id},
                )
            ]

        return await self._db.call(run)

    async def finish_workspace(self, workspace_id: str, instance_id: str) -> None:
        """End proven-dead bindings and owners atomically.

        Only StreamManager's trusted lifecycle confirmation may call this.
        """

        def run(db: sqlite3.Connection) -> None:
            db.execute(
                "INSERT OR IGNORE INTO ended_owners (lease_id,ended_at) "
                "SELECT lease_id,? FROM intents "
                "WHERE workspace_id=? AND instance_id=?",
                (CLOCK.now(), str(workspace_id), instance_id),
            )
            db.execute(
                "UPDATE intents SET state='closed' "
                "WHERE workspace_id=? AND instance_id=?",
                (str(workspace_id), instance_id),
            )

        await self._db.call(run)
