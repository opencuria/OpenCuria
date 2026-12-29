"""State files survive an update, and the way back from one.

LEGACY(runner-state-columns): the files of the last version without versions open.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from src.application import RunnerApplication
from src.config import RunnerSettings
from src.service import WorkspaceService
from src.services.request_store import CommandRecord
from src.services.sessions.desktop.lease_store import (
    DesktopLeaseStore,
    InputClaim,
    LeaseIntent,
)
from src.services.sessions.terminals.store import TerminalRecord
from src.services.update_state import read_update_state, write_update_state
from tests.support.earlier_state import EPOCH, WORKSPACE, write_earlier_state
from tests.support.interface import command
from tests.support.runtime import FakeRuntime


class _Process:
    """One runner process on a state directory."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        settings = RunnerSettings(state_dir=str(state_dir))
        self.service = WorkspaceService(FakeRuntime(), settings)
        self.application = RunnerApplication(self.service, settings)
        self.journal = self.application.journal

    @property
    def leases(self) -> DesktopLeaseStore:
        store = self.service.streams.lease_store
        assert isinstance(store, DesktopLeaseStore)
        return store

    async def use(self, name: str) -> dict[str, Any]:
        """Let every store add something; return what all of them hold then."""
        await self._add(name)
        assert self.service.requests is not None
        assert self.service.terminal_manager.store is not None
        assert self.service.streams.intent_store is not None
        workspace = uuid.UUID(WORKSPACE)
        return {
            "operations": {data["operation_id"] for _, data in self.journal.pending()},
            "commands": {
                record.request_id for record in await self.service.requests.commands()
            },
            "terminals": {
                record.terminal_id
                for record in await self.service.terminal_manager.store.records()
            },
            "leases": {
                row["lease_id"] for row in await self.leases.list_workspace(WORKSPACE)
            },
            "recordings": {
                row["recording_id"]
                for row in await self.leases.unfinished_recordings(WORKSPACE)
            },
            "streams": {
                row["connection_id"]
                for row in await self.service.streams.intent_store.owner_rows(name)
            },
            "proof": self.journal.proof(str(workspace), {"domain": name}),
            "update": read_update_state(self.state_dir),
        }

    async def _add(self, name: str) -> None:
        payload = command(f"{name}-operation", f"{name}-target")
        assert self.journal.begin("task:stop_workspace", payload)
        self.journal.finish(
            payload["operation_id"],
            "workspace:stopped",
            {**payload, "execution_finished": True},
        )
        self.journal.checkpoint(WORKSPACE, {"domain": name}, {"state": "running"})
        workspace, now = uuid.UUID(WORKSPACE), time.time()
        assert self.service.requests is not None
        assert await self.service.requests.accept(
            name, CommandRecord(name, workspace, "instance", {}, "/run/c", now + 60)
        )
        assert self.service.terminal_manager.store is not None
        await self.service.terminal_manager.store.add(
            TerminalRecord(name, workspace, "instance", "/run/t", "user", now, now)
        )
        await self._add_desktop(name)
        assert self.service.streams.intent_store is not None
        await self.service.streams.intent_store.reserve(
            {
                "connection_id": name,
                "workspace_id": WORKSPACE,
                "instance_id": "instance",
                "lease_id": name,
                "epoch": EPOCH,
                "control_path": "/run/s",
                "state": "starting",
            }
        )
        write_update_state(
            self.state_dir, {"state": "done", "target": "1.44"}, installed="1.43"
        )

    async def _add_desktop(self, name: str) -> None:
        intent = LeaseIntent(
            WORKSPACE, "instance", name, "computeruse", name, EPOCH, revision=1
        )
        await self.leases.reserve(intent, 60)
        await self.leases.activate(name, EPOCH, 1, 1)
        await self.leases.reserve_recording(
            {
                "recording_id": name,
                "lease_id": name,
                "workspace_id": WORKSPACE,
                "instance_id": "instance",
                "owner_id": name,
                "epoch": EPOCH,
                "control_path": "/run/r",
                "path": "/run/r.mp4",
                "state": "starting",
            }
        )


@pytest.fixture
def start(tmp_path: Path) -> Callable[[], _Process]:
    return lambda: _Process(tmp_path / "state")


def _databases(state_dir: Path) -> dict[str, int]:
    """Return the version of every database in the directory."""
    versions = {}
    for path in sorted(state_dir.glob("*.sqlite3")):
        with closing(sqlite3.connect(path)) as db:
            versions[path.stem] = db.execute("PRAGMA user_version").fetchone()[0]
    return versions


async def test_the_state_of_the_last_version_without_versions_opens(
    start: Callable[[], _Process], tmp_path: Path
) -> None:
    write_earlier_state(tmp_path / "state")
    assert set(_databases(tmp_path / "state").values()) == {0}
    process = start()

    assert [data["operation_id"] for _, data in process.journal.pending()] == ["untold"]
    assert [op_id for op_id, _ in process.journal.unfinished()] == ["interrupted"]
    proof = process.journal.proof(WORKSPACE, {"domain_uuid": "d"})
    assert proof is not None
    assert proof["credentials_present"] is True
    viewer = await process.leases.get("viewer")
    assert viewer is not None
    assert (viewer["state"], viewer["activated"], viewer["guest_token"]) == (
        "held",
        True,
        None,
    )
    assert (await process.leases.input_state(WORKSPACE)).owner == "viewer"
    [recording] = await process.leases.recordings("agent")
    assert json.loads(recording["guest_token"])["boot_id"] == "b"
    assert process.service.streams.intent_store is not None
    [stream] = await process.service.streams.intent_store.owner_rows("run:1")
    assert (stream["connection_id"], stream["end"]) == ("active", None)

    held = await process.use("new")
    assert held["operations"] == {"untold", "new-operation"}
    assert held["leases"] == {"viewer", "agent", "new"}
    assert held["recordings"] == {"recording", "new"}
    assert set(_databases(tmp_path / "state").values()) == {1}


def _add_what_a_later_version_may_add(state_dir: Path) -> None:
    for path in state_dir.glob("*.sqlite3"):
        with closing(sqlite3.connect(path)) as db, db:
            tables = db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            for (table,) in tables:
                # First what a row has to have, then what it may have.
                db.execute(f"ALTER TABLE {table} ADD later INTEGER NOT NULL DEFAULT 7")
                db.execute(f"ALTER TABLE {table} ADD more TEXT")
                db.execute(f"CREATE INDEX later_{table} ON {table}(later)")
            db.execute("CREATE TABLE later (name TEXT)")
            db.execute("PRAGMA user_version=99")
    for path in (
        state_dir / "runner-identity.json",
        state_dir / "clock.json",
        state_dir / "control" / "update.json",
    ):
        document = json.loads(path.read_text())
        path.write_text(json.dumps({**document, "schema": 99, "later": {"a": 1}}))


@pytest.mark.parametrize("damage", [b"no database at all", None])
async def test_damaged_state_keeps_the_runner_from_nothing(
    start: Callable[[], _Process], tmp_path: Path, damage: bytes | None
) -> None:
    """The host lost its power: every file is full of something else."""
    await start().use("before")
    state_dir = tmp_path / "damaged"
    state_dir.mkdir()
    for path in (tmp_path / "state").glob("*.sqlite3"):
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        content = damage or path.read_bytes()[:3000] + os.urandom(5000)
        (state_dir / path.name).write_bytes(content)
    damaged = sorted(state_dir.iterdir())
    assert len(damaged) == 5

    second = _Process(state_dir)

    held = await second.use("after")
    assert held["operations"] == {"after-operation"}
    assert held["leases"] == {"after"}
    for path in damaged:
        aside = path.with_name(f"{path.name}.damaged")
        assert aside.stat().st_mode & 0o777 == 0o600
        assert aside.stat().st_size > 0
    second.journal.close()
    assert (await _Process(state_dir).use("again"))["leases"] == {"after", "again"}


async def test_the_state_of_a_later_version_is_used_after_the_way_back(
    start: Callable[[], _Process], tmp_path: Path
) -> None:
    first = start()
    await first.use("before")
    epoch = first.service.streams.epoch
    first.journal.close()
    _add_what_a_later_version_may_add(tmp_path / "state")

    second = start()
    assert read_update_state(tmp_path / "state") == {"state": "done", "target": "1.44"}
    # What the guests hold is still recognized as the runner's own.
    assert second.service.streams.epoch == epoch
    held = await second.use("after")
    assert held == {
        "operations": {"before-operation", "after-operation"},
        "commands": {"before", "after"},
        "terminals": {"before", "after"},
        "leases": {"before", "after"},
        "recordings": {"before", "after"},
        "streams": {"after"},
        "proof": {"state": "running"},
        "update": {"state": "done", "target": "1.44"},
    }
    claim = InputClaim(WORKSPACE, "after", EPOCH, 1, 1)
    assert await second.leases.input_ownership(claim, acquire=True) == 1
    # The later version finds its own state again when it comes back. A state file
    # that is new belongs into this test.
    assert _databases(tmp_path / "state") == dict.fromkeys(
        ["desktop_leases", "operations", "requests", "stream_intents", "terminals"], 99
    )
