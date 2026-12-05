"""Durable managed stream associations, excluding argv and environment secrets."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TypedDict


class StreamIntent(TypedDict):
    """One managed stream bound to its workspace instance and owner lease."""

    connection_id: str
    workspace_id: str
    instance_id: str
    lease_id: str
    epoch: str
    control_path: str
    state: str


class StreamIntentRow(StreamIntent):
    """A persisted intent; ``guest_token`` is the probed token as JSON text."""

    guest_token: str | None


def _intent_row(row: sqlite3.Row) -> StreamIntentRow:
    """Return one ``intents`` row (every column is text, the token nullable)."""
    return {
        "connection_id": row["connection_id"],
        "workspace_id": row["workspace_id"],
        "instance_id": row["instance_id"],
        "lease_id": row["lease_id"],
        "epoch": row["epoch"],
        "control_path": row["control_path"],
        "state": row["state"],
        "guest_token": row["guest_token"],
    }


class StreamIntentStore:
    """Single-writer SQLite intents and owner tombstones survive runner crashes."""

    def __init__(self, state_dir: str | Path) -> None:
        Path(state_dir).mkdir(parents=True, mode=0o700, exist_ok=True)
        Path(state_dir).chmod(0o700)
        self.path = Path(state_dir) / "stream_intents.sqlite3"
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.fchmod(fd, 0o600)
        os.close(fd)
        self.lock = threading.Lock()
        with self._db() as db:
            db.executescript("""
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
            """)

    @contextmanager
    def _db(self) -> Generator[sqlite3.Connection, None, None]:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    async def reserve(
        self, intent: StreamIntent, guest_token: dict[str, str] | None = None
    ) -> None:
        """Commit an association before any guest-side launch effect."""

        def run() -> None:
            with self.lock, self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute(
                    "SELECT 1 FROM ended_owners WHERE lease_id=?", (intent["lease_id"],)
                ).fetchone():
                    raise ValueError("Stream owner has ended")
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
                        json.dumps(guest_token) if guest_token else None,
                    ),
                )

        await asyncio.to_thread(run)

    async def get(self, connection_id: str) -> StreamIntentRow | None:
        """Read even a closed tombstone (required for workspace authorization)."""

        def run() -> StreamIntentRow | None:
            with self.lock, self._db() as db:
                row = db.execute(
                    "SELECT * FROM intents WHERE connection_id=?", (connection_id,)
                ).fetchone()
                return _intent_row(row) if row else None

        return await asyncio.to_thread(run)

    async def owner_rows(self, lease_id: str) -> list[StreamIntentRow]:
        """Atomically fence new reservations and list every owner's intent."""

        def run() -> list[StreamIntentRow]:
            with self.lock, self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT OR IGNORE INTO ended_owners VALUES (?)", (lease_id,))
                return [
                    _intent_row(r)
                    for r in db.execute(
                        "SELECT * FROM intents WHERE lease_id=?", (lease_id,)
                    )
                ]

        return await asyncio.to_thread(run)

    async def set_state(self, connection_id: str, state: str) -> None:
        """Persist closing/closed without deleting the durable authorization."""

        def run() -> None:
            with self.lock, self._db() as db:
                db.execute(
                    "UPDATE intents SET state=? WHERE connection_id=? "
                    "AND state != 'closed'",
                    (state, connection_id),
                )

        await asyncio.to_thread(run)

    async def list_unfinished(
        self, workspace_id: str | None = None, instance_id: str | None = None
    ) -> list[StreamIntentRow]:
        """List recovery intents, retaining terminal rows indefinitely.

        ``None`` leaves the workspace or instance unfiltered.
        """

        def run() -> list[StreamIntentRow]:
            with self.lock, self._db() as db:
                return [
                    _intent_row(r)
                    for r in db.execute(
                        "SELECT * FROM intents WHERE state != 'closed' "
                        "AND (:workspace_id IS NULL OR workspace_id=:workspace_id) "
                        "AND (:instance_id IS NULL OR instance_id=:instance_id)",
                        {"workspace_id": workspace_id, "instance_id": instance_id},
                    )
                ]

        return await asyncio.to_thread(run)

    async def finish_workspace(self, workspace_id: str, instance_id: str) -> None:
        """End proven-dead bindings and owners atomically; never age-prune.

        Only StreamManager's trusted lifecycle confirmation may call this.
        """

        def run() -> None:
            with self.lock, self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "INSERT OR IGNORE INTO ended_owners SELECT lease_id FROM intents "
                    "WHERE workspace_id=? AND instance_id=?",
                    (str(workspace_id), instance_id),
                )
                db.execute(
                    "UPDATE intents SET state='closed' "
                    "WHERE workspace_id=? AND instance_id=?",
                    (str(workspace_id), instance_id),
                )

        await asyncio.to_thread(run)
