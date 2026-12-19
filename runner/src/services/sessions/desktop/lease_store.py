"""Durable desktop ownership intents, independent of guest process caches."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias, TypeVar

from src.runtime.json_values import JsonObject

_T = TypeVar("_T")

#: One ledger row (lease or recording) with its column values.
LeaseRow: TypeAlias = JsonObject

_LEASE_KINDS = {"viewer", "computeruse", "mcp", "agent"}
_LIVE_STATES = {"reserved", "held"}


class DesktopInputBusyError(ValueError):
    """Another live lease owns the workspace input stream.

    ``user_control`` is set when that owner is a user's viewer.
    """

    def __init__(self, message: str, *, user_control: bool = False) -> None:
        super().__init__(message)
        self.user_control = user_control


@dataclass(frozen=True)
class InputState:
    """Who owns the workspace input and how often users took it over."""

    owner: str | None
    user_control: bool
    user_generation: int
    fence: int


@dataclass(frozen=True)
class LeaseIntent:
    """Identity and revision of one desktop ownership intent."""

    workspace_id: str
    instance_id: str
    lease_id: str
    kind: str
    owner_id: str
    epoch: str
    revision: int


@dataclass(frozen=True)
class InputClaim:
    """A lease's request to own (or give up) the workspace input stream."""

    workspace_id: str
    lease_id: str
    epoch: str
    revision: int
    activation_revision: int | None = None


def _check_revision(value: object, minimum: int, message: str) -> None:
    """Reject a revision (from an untrusted payload) below *minimum* or not an int."""
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < minimum
    ):
        raise ValueError(message)


def _check_intent(intent: LeaseIntent, ttl: float) -> None:
    """Validate a reservation before touching the ledger."""
    if intent.kind not in _LEASE_KINDS:
        raise ValueError("Invalid desktop lease kind")
    if not intent.lease_id or not intent.owner_id or not intent.epoch:
        raise ValueError("Desktop lease identity is required")
    _check_revision(intent.revision, 1, "revision must be a positive integer")
    if ttl <= 0:
        raise ValueError("ttl must be positive")


def _live(row: LeaseRow) -> bool:
    """Whether a lease is reserved or held and not expired."""
    return row["state"] in _LIVE_STATES and row["expires_at"] > time.time()


def _existing_reservation(old: LeaseRow, intent: LeaseIntent) -> LeaseRow | None:
    """Check a re-reservation; return the row if it is an idempotent repeat."""
    identity = (intent.workspace_id, intent.kind, intent.owner_id)
    if identity != tuple(old[k] for k in ("workspace_id", "kind", "owner_id")):
        raise ValueError("Desktop lease identity mismatch")
    viewer = intent.kind == "viewer"
    if old["instance_id"] != intent.instance_id and not (
        viewer
        and old["state"] in {"released", "expired"}
        and not old["activated"]
        and intent.revision > old["revision"]
    ):
        raise ValueError("Desktop lease instance transition requires ended viewer")
    if intent.revision < old["revision"]:
        raise ValueError("Stale desktop lease revision")
    if intent.revision == old["revision"]:
        if old["epoch"] != intent.epoch or old["state"] not in _LIVE_STATES:
            raise ValueError("Desktop lease ended or stale epoch")
        if old["expires_at"] <= time.time():
            raise ValueError("Desktop lease expired")
        return old
    if not viewer or old["state"] == "closing":
        raise ValueError("Desktop lease cannot advance revision")
    if old["activated"] and old["epoch"] != intent.epoch:
        raise ValueError("Previous epoch requires cleanup")
    return None


def _check_activation(
    row: LeaseRow | None,
    epoch: str,
    revision: int,
    activation_revision: int | None,
    *,
    active: bool,
) -> tuple[LeaseRow, int]:
    """Validate an (un)hold of a live lease; return it and the sequence."""
    if (
        not row
        or row["epoch"] != epoch
        or row["revision"] != revision
        or not _live(row)
    ):
        raise ValueError("Desktop lease ended or stale")
    if row["kind"] == "agent":
        raise ValueError("Agent desktop leases cannot be activated")
    _check_revision(activation_revision, 1, "Invalid desktop activation revision")
    sequence = activation_revision or 0
    if sequence < row["activation_revision"] or (
        sequence != 0
        and sequence == row["activation_revision"]
        and bool(row["activation_target"]) != active
    ):
        raise ValueError("Stale desktop activation revision")
    if not active and (
        row["kind"] not in {"computeruse", "mcp"} or activation_revision is None
    ):
        raise ValueError("Only managed agent claims support unhold")
    return row, sequence


class DesktopLeaseStore:
    """Single-writer SQLite ownership ledger. Only metadata is persisted."""

    def __init__(self, state_dir: str | Path) -> None:
        self.path = Path(state_dir).expanduser() / "desktop_leases.sqlite3"
        self._lock = threading.RLock()

    def _run(self, operation: Callable[[sqlite3.Connection], _T]) -> _T:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Precreate privately: SQLite inherits this file's mode for WAL/SHM.
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
            os.chmod(self.path, 0o600)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                _create_schema(db)
                db.execute("BEGIN IMMEDIATE")
                return operation(db)

    @staticmethod
    def _lease(db: sqlite3.Connection, lease_id: str) -> LeaseRow | None:
        """Read one lease row inside a transaction."""
        return _lease_by_id(db, lease_id)

    async def input_ownership(self, claim: InputClaim, *, acquire: bool) -> int:
        """Serialize input across desktop consumers under live lease fencing."""

        def operation(db: sqlite3.Connection) -> int:
            _check_revision(
                claim.activation_revision,
                0,
                "Invalid desktop input activation revision",
            )
            lease = self._lease(db, claim.lease_id)
            if (
                not lease
                or lease["workspace_id"] != claim.workspace_id
                or lease["epoch"] != claim.epoch
                or lease["revision"] != claim.revision
            ):
                raise ValueError("Unknown or stale desktop input owner")
            row: sqlite3.Row | None = db.execute(
                "SELECT * FROM desktop_input WHERE workspace_id=?",
                (claim.workspace_id,),
            ).fetchone()
            if acquire:
                return _acquire_input(db, claim, lease, row)
            return _release_input(db, claim, lease, row)

        return await asyncio.to_thread(self._run, operation)

    async def input_state(self, workspace_id: str) -> InputState:
        """Read the input owner; a user owns it through a live viewer lease."""

        def operation(db: sqlite3.Connection) -> InputState:
            row: sqlite3.Row | None = db.execute(
                "SELECT * FROM desktop_input WHERE workspace_id=?", (workspace_id,)
            ).fetchone()
            if row is None:
                return InputState(
                    owner=None, user_control=False, user_generation=0, fence=0
                )
            owner = self._lease(db, row["lease_id"]) if row["lease_id"] else None
            return InputState(
                owner=row["lease_id"],
                user_control=bool(owner and owner["kind"] == "viewer" and _live(owner)),
                user_generation=int(row["user_generation"]),
                fence=int(row["fence"]),
            )

        return await asyncio.to_thread(self._run, operation)

    async def get(self, lease_id: str) -> LeaseRow | None:
        """Read one intent, including durable ended tombstones."""
        return await asyncio.to_thread(self._run, lambda db: self._lease(db, lease_id))

    async def list_workspace(self, workspace_id: str) -> list[LeaseRow]:
        """Read all workspace ownership metadata."""
        return await asyncio.to_thread(
            self._run,
            lambda db: [
                _lease_row(r)
                for r in db.execute(
                    "SELECT * FROM desktop_leases WHERE workspace_id=?",
                    (str(workspace_id),),
                ).fetchall()
            ],
        )

    async def list_expired(self, workspace_id: str) -> list[LeaseRow]:
        """Return overdue/closing owners for one workspace."""
        return await asyncio.to_thread(
            self._run,
            lambda db: [
                _lease_row(r)
                for r in db.execute(
                    "SELECT * FROM desktop_leases WHERE workspace_id=? AND "
                    "(state='closing' OR "
                    "(state IN ('reserved','held') AND expires_at<=?))",
                    (str(workspace_id), time.time()),
                )
            ],
        )

    async def unfinished_workspace_ids(self) -> list[str]:
        """Enumerate maintenance targets without reading terminal history."""
        return await asyncio.to_thread(
            self._run,
            lambda db: [
                str(r[0])
                for r in db.execute(
                    "SELECT DISTINCT workspace_id FROM desktop_leases "
                    "WHERE state IN ('reserved','held','closing') UNION "
                    "SELECT DISTINCT workspace_id FROM desktop_recordings "
                    "WHERE state IN ('starting','closing')"
                )
            ],
        )

    async def reserve(self, intent: LeaseIntent, ttl: float) -> LeaseRow:
        """Reserve without activation; enforce identity/revision tombstones."""
        _check_intent(intent, ttl)

        def operation(db: sqlite3.Connection) -> LeaseRow:
            old = self._lease(db, intent.lease_id)
            if old:
                repeated = _existing_reservation(old, intent)
                if repeated is not None:
                    return repeated
            db.execute(
                "INSERT OR REPLACE INTO desktop_leases "
                "(lease_id,workspace_id,instance_id,kind,owner_id,epoch,revision,"
                "state,activated,expires_at,activation_revision,activation_target,"
                "input_ended_revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    intent.lease_id,
                    intent.workspace_id,
                    intent.instance_id,
                    intent.kind,
                    intent.owner_id,
                    intent.epoch,
                    intent.revision,
                    "reserved",
                    int(bool(old and old["activated"])),
                    time.time() + ttl,
                    old["activation_revision"] if old else 0,
                    old["activation_target"] if old else 0,
                    old["input_ended_revision"] if old else 0,
                ),
            )
            reserved = self._lease(db, intent.lease_id)
            if reserved is None:
                raise RuntimeError("Desktop lease reservation was not recorded")
            return reserved

        return await asyncio.to_thread(self._run, operation)

    async def renew(
        self, lease_id: str, epoch: str, revision: int, ttl: float
    ) -> LeaseRow:
        """Extend only live matching ownership, never resurrect or activate."""

        def operation(db: sqlite3.Connection) -> LeaseRow:
            row = self._lease(db, lease_id)
            if not row or row["epoch"] != epoch or row["revision"] != revision:
                raise ValueError("Unknown or stale desktop lease")
            if not _live(row):
                raise ValueError("Desktop lease ended")
            db.execute(
                "UPDATE desktop_leases SET expires_at=? WHERE lease_id=?",
                (time.time() + ttl, lease_id),
            )
            row["expires_at"] = time.time() + ttl
            return row

        return await asyncio.to_thread(self._run, operation)

    async def activate(
        self,
        lease_id: str,
        epoch: str,
        revision: int,
        activation_revision: int | None = None,
        *,
        active: bool = True,
    ) -> LeaseRow:
        """Record protective membership before starting guest side effects."""

        def operation(db: sqlite3.Connection) -> LeaseRow:
            row, sequence = _check_activation(
                self._lease(db, lease_id),
                epoch,
                revision,
                activation_revision,
                active=active,
            )
            if not active:
                _check_unhold_released(db, lease_id)
            db.execute(
                "UPDATE desktop_leases SET activation_revision=?,activation_target=? "
                "WHERE lease_id=?",
                (sequence, int(active), lease_id),
            )
            row.update(activation_revision=sequence, activation_target=int(active))
            if active:
                db.execute(
                    "UPDATE desktop_leases SET activated=1,state='held' "
                    "WHERE lease_id=?",
                    (lease_id,),
                )
                row.update(activated=True, state="held")
            return row

        return await asyncio.to_thread(self._run, operation)

    async def finish_unhold(self, lease_id: str, activation_revision: int) -> None:
        """Drop protective membership only after the physical stop is confirmed."""

        def operation(db: sqlite3.Connection) -> None:
            changed = db.execute(
                "UPDATE desktop_leases SET activated=0,state='reserved' "
                "WHERE lease_id=? AND activation_revision=? "
                "AND activation_target=0 AND state IN ('reserved','held')",
                (lease_id, activation_revision),
            )
            if changed.rowcount != 1:
                raise ValueError("Desktop unhold was superseded")

        await asyncio.to_thread(self._run, operation)

    async def mark_closing(self, lease_id: str) -> LeaseRow:
        """Fence new work while preserving protective activated membership."""

        def operation(db: sqlite3.Connection) -> LeaseRow:
            row = self._lease(db, lease_id)
            if row is None:
                raise ValueError("Unknown desktop lease")
            if row["state"] in {"reserved", "held"}:
                db.execute(
                    "UPDATE desktop_leases SET state='closing' WHERE lease_id=?",
                    (lease_id,),
                )
                row["state"] = "closing"
            return row

        return await asyncio.to_thread(self._run, operation)

    async def finish(self, lease_id: str, state: str = "released") -> None:
        """Persist an ended tombstone only after owner cleanup is confirmed."""
        if state not in {"released", "expired"}:
            raise ValueError("Invalid terminal lease state")

        def operation(db: sqlite3.Connection) -> None:
            if db.execute(
                "SELECT 1 FROM desktop_recordings WHERE lease_id=? AND state!='closed'",
                (lease_id,),
            ).fetchone():
                raise ValueError("Recording closure is unverified")
            changed = db.execute(
                "UPDATE desktop_leases SET state=?,activated=0 "
                "WHERE lease_id=? AND state='closing'",
                (state, lease_id),
            )
            if changed.rowcount:
                db.execute(
                    "UPDATE desktop_input SET lease_id=NULL WHERE lease_id=?",
                    (lease_id,),
                )

        await asyncio.to_thread(self._run, operation)

    async def reserve_recording(self, row: LeaseRow) -> LeaseRow:
        """Publish recovery identity atomically before a guest recording launch."""

        def operation(db: sqlite3.Connection) -> LeaseRow:
            lease = self._lease(db, row["lease_id"])
            if (
                not lease
                or lease["kind"] != "computeruse"
                or not _live(lease)
                or any(
                    lease[k] != row[k]
                    for k in ("workspace_id", "instance_id", "owner_id", "epoch")
                )
            ):
                raise ValueError("Recording owner is ended or mismatched")
            existing = db.execute(
                "SELECT * FROM desktop_recordings WHERE lease_id=? AND state!='closed'",
                (row["lease_id"],),
            ).fetchone()
            if existing:
                raise ValueError("Recording attempt already exists for lease")
            keys = (
                "recording_id",
                "lease_id",
                "workspace_id",
                "instance_id",
                "owner_id",
                "epoch",
                "control_path",
                "path",
                "state",
            )
            db.execute(
                "INSERT INTO desktop_recordings VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    *tuple(row[k] for k in keys),
                    json.dumps(row["guest_token"]) if row.get("guest_token") else None,
                ),
            )
            return row

        return await asyncio.to_thread(self._run, operation)

    async def recordings(self, lease_id: str) -> list[LeaseRow]:
        """Return one lease's recording metadata, including closed tombstones."""
        return await asyncio.to_thread(
            self._run,
            lambda db: [
                _recording_row(r)
                for r in db.execute(
                    "SELECT * FROM desktop_recordings WHERE lease_id=?", (lease_id,)
                )
            ],
        )

    async def recording_state(self, recording_id: str, state: str) -> None:
        """Move an attempt towards verified closure, never resurrect it."""
        if state not in {"closing", "closed"}:
            raise ValueError("Invalid recording state")
        await asyncio.to_thread(
            self._run,
            lambda db: db.execute(
                "UPDATE desktop_recordings SET state=? WHERE recording_id=? "
                "AND state!='closed'",
                (state, recording_id),
            ),
        )

    async def list_unfinished(self, workspace_id: str) -> list[LeaseRow]:
        """Read only owners requiring maintenance; terminal replay fences remain."""
        return await asyncio.to_thread(
            self._run,
            lambda db: [
                _lease_row(r)
                for r in db.execute(
                    "SELECT * FROM desktop_leases WHERE workspace_id=? "
                    "AND state IN ('reserved','held','closing')",
                    (str(workspace_id),),
                )
            ],
        )

    async def unfinished_recordings(self, workspace_id: str) -> list[LeaseRow]:
        """Read recovery attempts without scanning closed recording history."""
        return await asyncio.to_thread(
            self._run,
            lambda db: [
                _recording_row(r)
                for r in db.execute(
                    "SELECT * FROM desktop_recordings WHERE workspace_id=? "
                    "AND state IN ('starting','closing')",
                    (str(workspace_id),),
                )
            ],
        )


def _create_schema(db: sqlite3.Connection) -> None:
    """Create the ledger tables and indexes (idempotent)."""
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_leases (
        lease_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
        instance_id TEXT NOT NULL, kind TEXT NOT NULL,
        owner_id TEXT NOT NULL, epoch TEXT NOT NULL,
        revision INTEGER NOT NULL, state TEXT NOT NULL,
        activated INTEGER NOT NULL DEFAULT 0,
        expires_at REAL NOT NULL,
        activation_revision INTEGER NOT NULL DEFAULT 0,
        activation_target INTEGER NOT NULL DEFAULT 0,
        input_ended_revision INTEGER NOT NULL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_recordings (
        recording_id TEXT PRIMARY KEY, lease_id TEXT NOT NULL,
        workspace_id TEXT NOT NULL, instance_id TEXT NOT NULL,
        owner_id TEXT NOT NULL, epoch TEXT NOT NULL,
        control_path TEXT NOT NULL, path TEXT NOT NULL,
        state TEXT NOT NULL, guest_token TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS desktop_input (
        workspace_id TEXT PRIMARY KEY, lease_id TEXT,
        last_lease_id TEXT NOT NULL, fence INTEGER NOT NULL,
        user_generation INTEGER NOT NULL DEFAULT 0)""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(desktop_input)")}
    if "user_generation" not in columns:  # Ledgers of earlier runner versions.
        db.execute(
            "ALTER TABLE desktop_input "
            "ADD COLUMN user_generation INTEGER NOT NULL DEFAULT 0"
        )
    db.execute(
        "CREATE INDEX IF NOT EXISTS lease_workspace_state "
        "ON desktop_leases(workspace_id,state)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS lease_state_expiry "
        "ON desktop_leases(state,expires_at)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS recording_owner_state "
        "ON desktop_recordings(lease_id,state)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS recording_workspace_state "
        "ON desktop_recordings(workspace_id,state)"
    )


def _lease_by_id(db: sqlite3.Connection, lease_id: str) -> LeaseRow | None:
    """Read one lease row inside a transaction."""
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM desktop_leases WHERE lease_id=?", (lease_id,)
    ).fetchone()
    return None if row is None else _lease_row(row)


def _recording_row(row: sqlite3.Row) -> LeaseRow:
    """Return a recording row as a mapping of its columns."""
    return dict(zip(row.keys(), row, strict=True))


def _lease_row(row: sqlite3.Row) -> LeaseRow:
    """Return a lease row as a mapping, with ``activated`` as a bool."""
    result = _recording_row(row)
    result["activated"] = bool(result["activated"])
    return result


def _acquire_input(
    db: sqlite3.Connection,
    claim: InputClaim,
    lease: LeaseRow,
    row: sqlite3.Row | None,
) -> int:
    """Hand the workspace input to a live held lease; return the new fence.

    A user's viewer takes input over from an agent (it never waits); agents
    and other viewers wait while someone else owns it. A viewer whose lease
    lapsed no longer holds anyone off.
    """
    activation_revision = claim.activation_revision
    sequence_matches = (activation_revision or 0) == lease["activation_revision"]
    if (
        not sequence_matches
        or (lease["activation_revision"] and not lease["activation_target"])
        or (
            activation_revision and activation_revision <= lease["input_ended_revision"]
        )
    ):
        raise ValueError("Stale desktop input activation")
    if lease["state"] != "held" or lease["expires_at"] <= time.time():
        raise ValueError("Desktop input requires a live held lease")
    owner_id = row["lease_id"] if row else None
    viewer = lease["kind"] == "viewer"
    if owner_id not in (None, claim.lease_id):
        owner = _lease_by_id(db, owner_id)
        user_owned = bool(owner and owner["kind"] == "viewer")
        if user_owned and owner is not None and _live(owner):
            raise DesktopInputBusyError(
                "A user controls the desktop", user_control=True
            )
        if not viewer and not user_owned:
            raise DesktopInputBusyError("Workspace desktop is busy")
    fence: int = (row["fence"] if row else 0) + int(
        row is None or row["last_lease_id"] != claim.lease_id
    )
    user_generation = (int(row["user_generation"]) if row else 0) + int(
        viewer and owner_id != claim.lease_id
    )
    db.execute(
        "INSERT OR REPLACE INTO desktop_input VALUES (?,?,?,?,?)",
        (claim.workspace_id, claim.lease_id, claim.lease_id, fence, user_generation),
    )
    return fence


def _release_input(
    db: sqlite3.Connection,
    claim: InputClaim,
    lease: LeaseRow,
    row: sqlite3.Row | None,
) -> int:
    """Give up the workspace input; return the current fence."""
    activation_revision = claim.activation_revision
    if activation_revision and activation_revision <= lease["activation_revision"]:
        # Fence a delayed acquire even when release arrived first.
        db.execute(
            "UPDATE desktop_leases SET input_ended_revision="
            "MAX(input_ended_revision,?) WHERE lease_id=?",
            (activation_revision, claim.lease_id),
        )
    sequence_matches = (activation_revision or 0) == lease["activation_revision"]
    if row and row["lease_id"] == claim.lease_id and sequence_matches:
        db.execute(
            "UPDATE desktop_input SET lease_id=NULL WHERE workspace_id=?",
            (claim.workspace_id,),
        )
    return int(row["fence"]) if row else 0


def _check_unhold_released(db: sqlite3.Connection, lease_id: str) -> None:
    """Refuse an unhold while the lease still owns input or a recording."""
    if db.execute(
        "SELECT 1 FROM desktop_input WHERE lease_id=?", (lease_id,)
    ).fetchone():
        raise ValueError("Desktop input is still owned")
    if db.execute(
        "SELECT 1 FROM desktop_recordings WHERE lease_id=? AND state!='closed'",
        (lease_id,),
    ).fetchone():
        raise ValueError("Desktop recording is still active")
