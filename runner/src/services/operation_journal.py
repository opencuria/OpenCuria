"""Crash-safe operation and checkpoint records without secret persistence."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import threading
import uuid
from collections.abc import Awaitable, Callable
from functools import wraps
from pathlib import Path
from typing import Concatenate, ParamSpec, Protocol, TypeAlias, TypeVar

from src.runtime.diagnostics import CODES, INTERRUPTED, failure_code
from src.runtime.json_values import JsonObject

from .state_database import open_state_file, raise_version

_P = ParamSpec("_P")
_T = TypeVar("_T")


class CheckpointHook(Protocol):
    """Persist readiness/scrub evidence for a workspace at a lifecycle boundary."""

    async def __call__(
        self, workspace_id: uuid.UUID, event: str, *, credentials_present: bool | None
    ) -> None:
        """Checkpoint *event* with the credential presence it leaves behind."""
        ...


#: Prove that a stopped workspace's disk was scrubbed of credentials.
ScrubProofHook = Callable[[uuid.UUID], Awaitable[bool]]
#: One journal record: identity, terminal event and terminal result.
OperationRecord: TypeAlias = tuple[JsonObject, "str | None", "JsonObject | None"]

#: Payload fields that carry secrets or recipe contents. They are resolved anew
#: at delivery and never written to the journal.
SECRET_FIELDS = frozenset(
    {"env_vars", "files", "ssh_keys", "init_script", "windows_activation"}
)


#: Additions to the file so far (see ``state_database``).
_VERSION = 1


def serialized(
    method: Callable[Concatenate[Journal, _P], _T],
) -> Callable[Concatenate[Journal, _P], _T]:
    """Keep synchronous callers and the journal worker on one transaction owner."""

    @wraps(method)
    def wrapped(self: Journal, /, *args: _P.args, **kwargs: _P.kwargs) -> _T:
        with self.mutex:
            return method(self, *args, **kwargs)

    return wrapped


async def _wait_shielded(work: asyncio.Task[_T]) -> bool:
    """Wait for *work* without cancelling it; return whether we were cancelled.

    The worker's own failure ends the wait as well: the caller reads it from
    the finished task.
    """
    try:
        await asyncio.shield(work)
    except asyncio.CancelledError:
        return True
    except BaseException:  # noqa: BLE001 -- drain worker before unlock
        return False
    return False


def _running_identity(value: JsonObject) -> JsonObject:
    """Return a runtime identity without the disk fields normal writes change."""
    identity: JsonObject = json.loads(json.dumps(value))
    for disk in identity.get("metadata", {}).get("disks", []):
        for key in ("size", "mtime_ns", "ctime_ns"):
            disk.pop(key, None)
    return identity


class Journal:
    """SQLite FULL sync; acknowledged tombstones are retained indefinitely."""

    def __init__(self, state_dir: str, *, defer_recovery: bool = False) -> None:
        self.mutex = threading.RLock()
        self._io_lock = asyncio.Lock()
        path = Path(state_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        # A journal that fails to open (another writer holds the lock) keeps
        # neither the lock file nor the database open.
        with contextlib.ExitStack() as opened:
            self._lock_file = opened.enter_context((path / "operations.lock").open("a"))
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db = open_state_file(path / "operations.sqlite3")
            opened.callback(self.db.close)
            self.instance_id = str(uuid.uuid4())
            self._create_schema()
            if not defer_recovery:
                self.interrupt_unproven()
            opened.pop_all()

    def _create_schema(self) -> None:
        """Create the tables once."""
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS operations "
            "(id TEXT PRIMARY KEY, fingerprint TEXT, identity TEXT, "
            "event TEXT, result TEXT, ack INTEGER DEFAULT 0)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS checkpoints "
            "(workspace_id TEXT PRIMARY KEY, incarnation TEXT, proof TEXT)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS operations_pending "
            "ON operations(ack) WHERE result IS NOT NULL"
        )
        raise_version(self.db, _VERSION)

    async def call(
        self, method: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs
    ) -> _T:
        """Run serialized disk IO off the event loop, joining it on cancellation.

        Queue before starting a thread, so slow storage consumes at most one
        worker. A cancelled caller must not release a lifecycle fence while its
        uninterruptible SQLite transaction can still commit.
        """
        async with self._io_lock:
            work = asyncio.create_task(asyncio.to_thread(method, *args, **kwargs))
            cancelled = False
            while not work.done():
                cancelled = await _wait_shielded(work) or cancelled
            if cancelled:
                # Consume a worker exception but preserve cancellation authority.
                if not work.cancelled():
                    work.exception()
                raise asyncio.CancelledError
            return work.result()

    @serialized
    def lookup(self, op_id: str | None) -> OperationRecord | None:
        """Read a complete operation record under the transaction mutex."""
        row = self.db.execute(
            "SELECT identity,event,result FROM operations WHERE id=?", (op_id,)
        ).fetchone()
        if row is None:
            return None
        return json.loads(row[0]), row[1], json.loads(row[2]) if row[2] else None

    @serialized
    def seal(self, identity: JsonObject) -> None:
        """Permanently reject delayed execution of an inspected missing identity."""
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO operations"
                "(id,fingerprint,identity,event,result) VALUES(?,?,?,?,?)",
                (
                    identity["operation_id"],
                    "recovery-sealed",
                    json.dumps(identity),
                    "workspace:error",
                    json.dumps(
                        {
                            **identity,
                            "task_id": identity["operation_id"],
                            "diagnostic_code": "interrupted",
                            "outcome_known": False,
                            "execution_finished": True,
                            "error": (
                                "Operation interrupted; resources preserved for retry"
                            ),
                        }
                    ),
                ),
            )

    @serialized
    def unfinished(self) -> list[tuple[str, JsonObject]]:
        """Read identities only; no execution recipes or credentials are persisted."""
        return [
            (op, json.loads(identity))
            for op, identity in self.db.execute(
                "SELECT id,identity FROM operations WHERE result IS NULL"
            ).fetchall()
        ]

    @serialized
    def owns_workspace_allocation(self, workspace_id: str) -> bool:
        """Retain newest allocation lineage, revoked by a completed removal.

        A create refused before any effect allocated nothing and is skipped.
        """
        for encoded, event, result in self.db.execute(
            "SELECT identity,event,result FROM operations ORDER BY rowid DESC"
        ):
            identity = json.loads(encoded)
            if (
                identity.get("workspace_id") != workspace_id
                or identity.get("target") != workspace_id
            ):
                continue
            if event == "workspace:removed":
                return False
            if identity.get("command") in {
                "task:create_workspace",
                "task:create_workspace_from_image_instance",
            }:
                terminal = json.loads(result) if result else None
                if (
                    terminal is None
                    or event == "workspace:created"
                    or terminal.get("outcome_known") is False
                ):
                    return True
        return False

    @serialized
    def interrupt_unproven(self) -> None:
        """Fence effects with no terminal publication evidence; never rerun them."""
        for op_id, identity in self.unfinished():
            event = identity.pop("failure_event")
            self.finish(
                op_id,
                event,
                {
                    **identity,
                    "error": "Operation interrupted; resources preserved for retry",
                    "diagnostic_code": "interrupted",
                    "outcome_known": False,
                    "execution_finished": True,
                },
            )

    @serialized
    def close(self) -> None:
        """Release storage after executor has drained all handlers."""
        self.db.close()
        self._lock_file.close()

    @serialized
    def begin(self, event: str, data: JsonObject) -> bool:
        """Reserve identity before any runtime effect; reject payload collisions."""
        identity = {
            k: data[k]
            for k in (
                "task_id",
                "operation_id",
                "attempt",
                "target",
                "runner_id",
                "workspace_id",
                "build_job_id",
                "image_instance_id",
                "image_ref",
                "image_path",
            )
            if k in data
        }
        failure = (
            "image:build_failed"
            if event == "task:build_image"
            else "image_instance:delete_failed"
            if event == "task:delete_image_instance"
            else "image_instance:failed"
            if event == "task:create_image_instance"
            else "workspace:error"
        )
        identity["failure_event"] = failure
        identity["command"] = event
        # Credentials are resolved anew at delivery. Exclude all secret-bearing
        # fields and recipe contents from persistent hash/material.
        safe = {k: v for k, v in data.items() if k not in SECRET_FIELDS}
        fingerprint = hashlib.sha256(
            json.dumps([event, safe], sort_keys=True).encode()
        ).hexdigest()
        op_id = data["operation_id"]
        row = self.db.execute(
            "SELECT fingerprint FROM operations WHERE id=?", (op_id,)
        ).fetchone()
        if row:
            if row[0] != fingerprint:
                raise ValueError("Operation identity collision")
            return False
        with self.db:
            self.db.execute(
                "INSERT INTO operations(id,fingerprint,identity) VALUES(?,?,?)",
                (op_id, fingerprint, json.dumps(identity)),
            )
        return True

    @serialized
    def withdraw(self, op_id: str) -> None:
        """Forget an operation without a result: its next delivery is executed."""
        with self.db:
            self.db.execute(
                "DELETE FROM operations WHERE id=? AND result IS NULL", (op_id,)
            )

    @serialized
    def finish(self, op_id: str, event: str, data: JsonObject) -> None:
        """Persist terminal evidence before emitting, with sanitized errors.

        Raw messages may contain paths or secrets: only a generic text and a
        stable ``diagnostic_code`` leave the runner; the backend words it.
        """
        clean = {k: v for k, v in data.items() if k not in SECRET_FIELDS}
        if "error" in clean:
            interrupted = (
                clean.get("diagnostic_code") == INTERRUPTED
                or clean.get("outcome_known") is False
            )
            clean["error"] = (
                "Operation interrupted; resources preserved for retry"
                if interrupted
                else "Operation failed; execution finished"
            )
            if clean.get("diagnostic_code") not in CODES:
                clean["diagnostic_code"] = failure_code(str(data.get("error", "")))
            clean.setdefault("outcome_known", not interrupted)
        with self.db:
            self.db.execute(
                "UPDATE operations SET event=?,result=? WHERE id=? AND result IS NULL",
                (event, json.dumps(clean), op_id),
            )

    @serialized
    def invalidate_checkpoint(self, workspace_id: str) -> None:
        """Revoke scrub proof before any injection, even when runtime scan fails."""
        with self.db:
            self.db.execute(
                "DELETE FROM checkpoints WHERE workspace_id=?", (workspace_id,)
            )

    @serialized
    def checkpoint(
        self, workspace_id: str, incarnation: JsonObject, proof: JsonObject
    ) -> None:
        """Persist only runtime identity and scrub/readiness evidence, never secrets."""
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO checkpoints"
                "(workspace_id,incarnation,proof) VALUES(?,?,?)",
                (
                    workspace_id,
                    json.dumps(incarnation, sort_keys=True),
                    json.dumps(proof),
                ),
            )

    @serialized
    def observe_workspace(self, workspace_id: str, state: str) -> None:
        """Permanently revoke stopped scrub evidence on an observed boot."""
        row = self.db.execute(
            "SELECT proof FROM checkpoints WHERE workspace_id=?", (workspace_id,)
        ).fetchone()
        if (
            row
            and state not in {"exited", "stopped"}
            and json.loads(row[0]).get("state") in {"exited", "stopped"}
        ):
            self.invalidate_checkpoint(workspace_id)

    @serialized
    def has_checkpoint(self, workspace_id: str) -> bool:
        """Whether any evidence is kept for the workspace, whatever it proves."""
        row = self.db.execute(
            "SELECT 1 FROM checkpoints WHERE workspace_id=?", (workspace_id,)
        ).fetchone()
        return row is not None

    @serialized
    def proof(self, workspace_id: str, incarnation: JsonObject) -> JsonObject | None:
        """Trust a checkpoint only for an exact unchanged runtime incarnation."""
        row = self.db.execute(
            "SELECT incarnation,proof FROM checkpoints WHERE workspace_id=?",
            (workspace_id,),
        ).fetchone()
        if row is None:
            return None
        saved: JsonObject = json.loads(row[0])
        proof: JsonObject = json.loads(row[1])
        # Running readiness is identity-bound: normal writes are expected.
        if proof.get("state") == "running" and proof.get("initialized"):
            matches = _running_identity(saved) == _running_identity(incarnation)
        else:
            matches = saved == incarnation
        return proof if matches else None

    @serialized
    def pending(self, op_id: str | None = None) -> list[tuple[str, JsonObject]]:
        """Read terminal replay records, optionally including acknowledged result."""
        sql = "SELECT event,result FROM operations WHERE result IS NOT NULL"
        sql += " AND id=?" if op_id else " AND ack=0"
        return [
            (event, json.loads(data))
            for event, data in self.db.execute(sql, (op_id,) if op_id else ())
        ]

    @serialized
    def acknowledge(self, data: JsonObject) -> None:
        """ACK requires the same attempt/target, not merely an operation UUID."""
        row = self.db.execute(
            "SELECT identity FROM operations WHERE id=?", (data.get("operation_id"),)
        ).fetchone()
        if not row:
            return
        identity = json.loads(row[0])
        if any(
            identity.get(k) != data.get(k) for k in ("attempt", "target", "runner_id")
        ):
            return
        with self.db:
            self.db.execute(
                "UPDATE operations SET ack=1 WHERE id=? AND result IS NOT NULL",
                (data["operation_id"],),
            )
