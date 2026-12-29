"""Terminal sessions are bounded by the runner, never by client goodwill."""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import structlog.testing

from src.models import WorkspaceInfo
from src.runtime.base import PtyHandle, PtyLaunch
from src.runtime.managed_process import (
    ProcessGoneError,
    ProcessOutput,
    ProcessState,
)
from src.services.sessions.terminals import manager as manager_module
from src.services.sessions.terminals.manager import TerminalManager, TerminalPolicy
from src.services.sessions.terminals.session import TerminalGoneError
from src.services.sessions.terminals.store import TerminalRecord, TerminalStore
from src.services.workspace_targets import WorkspaceTargets
from tests.support.pty import PtyRuntime


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


Closed = list[tuple[str, uuid.UUID, str]]


class _Terminals:
    """Managers of one state directory and one guest, one after the other."""

    def __init__(self, state_dir: Path, *workspace_ids: uuid.UUID) -> None:
        self.runtime = PtyRuntime()
        self.clock = _Clock()
        self.store = TerminalStore(state_dir)
        self.evicted: list[uuid.UUID] = []
        self._cache = {
            workspace_id: WorkspaceInfo(workspace_id, "guest", "running")
            for workspace_id in workspace_ids
        }

    def _cached(self, workspace_id: uuid.UUID) -> WorkspaceInfo:
        info = self._cache.get(workspace_id)
        if info is None:
            raise ValueError("unknown workspace")
        return info

    def _runtime_of(self, workspace_id: uuid.UUID) -> PtyRuntime:
        self._cached(workspace_id)
        return self.runtime

    def manager(
        self, *, idle_timeout: float = 3600, max_per_workspace: int = 4
    ) -> tuple[TerminalManager, Closed]:
        """Return a manager and what it says about closed terminals."""
        manager = TerminalManager(
            WorkspaceTargets(self._cached, self._runtime_of),
            self.evicted.append,
            policy=TerminalPolicy(
                detached_timeout=90,
                idle_timeout=idle_timeout,
                max_per_workspace=max_per_workspace,
                clock=self.clock,
            ),
        )
        manager.store = self.store
        closed: Closed = []

        async def on_closed(
            terminal_id: str, workspace_id: uuid.UUID, reason: str
        ) -> None:
            closed.append((terminal_id, workspace_id, reason))

        manager.on_closed = on_closed
        return manager, closed


async def _open(
    manager: TerminalManager, workspace_id: uuid.UUID, owner: str | None = None
) -> str:
    """Open a terminal under a new id, and return that."""
    terminal_id = str(uuid.uuid4())
    await manager.start_terminal(workspace_id, terminal_id, owner=owner)
    return terminal_id


@pytest.fixture
def ws() -> uuid.UUID:
    """Return the workspace of the test."""
    return uuid.uuid4()


@pytest.fixture
def terminals(tmp_path: Path, ws: uuid.UUID) -> _Terminals:
    """Return the terminals of one workspace."""
    return _Terminals(tmp_path, ws)


async def test_unrenewed_terminal_closes_as_detached(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    """A client that vanished without closing never keeps its PTY."""
    manager, closed = terminals.manager()
    terminal_id = await _open(manager, ws)

    terminals.clock.now += 89
    await manager.expire_terminals()
    assert closed == []

    terminals.clock.now += 1
    await manager.expire_terminals()
    assert closed == [(terminal_id, ws, "detached")]
    assert [event for event, _ in terminals.runtime.events] == ["open", "close"]
    assert not manager.belongs_to(terminal_id, ws)


async def test_renewal_keeps_attached_terminals_and_reports_unknown(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    manager, closed = terminals.manager()
    terminal_id = await _open(manager, ws)
    foreign = uuid.uuid4()

    terminals.clock.now += 80
    unknown = manager.renew_terminals(
        [(terminal_id, ws), (terminal_id, foreign), ("gone", ws)]
    )
    assert unknown == [(terminal_id, foreign), ("gone", ws)]

    terminals.clock.now += 80
    await manager.expire_terminals()
    assert closed == []
    assert manager.belongs_to(terminal_id, ws)


async def test_unused_terminal_closes_as_idle_despite_renewals(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    """An attached but forgotten shell is closed after the idle timeout."""
    manager, closed = terminals.manager(idle_timeout=600)
    used = await _open(manager, ws)
    unused = await _open(manager, ws)

    for _ in range(4):
        terminals.clock.now += 150
        manager.renew_terminals([(used, ws), (unused, ws)])
        await manager.write_terminal(used, b"ls\n")
        await manager.expire_terminals()

    assert closed == [(unused, ws, "idle")]
    assert manager.belongs_to(used, ws)


async def test_output_counts_as_use(terminals: _Terminals, ws: uuid.UUID) -> None:
    manager, closed = terminals.manager(idle_timeout=600)
    terminal_id = await _open(manager, ws)
    reader = manager.read_terminal(terminal_id)

    terminals.clock.now += 599
    await terminals.runtime.output.put(b"build step\n")
    assert await anext(reader) == ProcessOutput(0, b"build step\n")
    terminals.clock.now += 599
    manager.renew_terminals([(terminal_id, ws)])
    await manager.expire_terminals()

    assert closed == []
    assert isinstance(reader, AsyncGenerator)
    await reader.aclose()


async def test_zero_idle_timeout_disables_idle_expiry(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    manager, closed = terminals.manager(idle_timeout=0)
    terminal_id = await _open(manager, ws)

    terminals.clock.now += 86_400
    manager.renew_terminals([(terminal_id, ws)])
    await manager.expire_terminals()

    assert closed == []


async def test_cap_closes_least_recently_used_terminal_before_opening(
    tmp_path: Path, ws: uuid.UUID
) -> None:
    """The new PTY never needs a guest session beyond the per-workspace cap."""
    other_ws = uuid.uuid4()
    terminals = _Terminals(tmp_path, ws, other_ws)
    manager, closed = terminals.manager(max_per_workspace=2)
    first = await _open(manager, ws)
    terminals.clock.now += 1
    second = await _open(manager, ws)
    other = await _open(manager, other_ws)
    terminals.clock.now += 1
    await manager.resize_terminal(first, 100, 30)

    terminals.clock.now += 1
    third = await _open(manager, ws)

    assert closed == [(second, ws, "evicted")]
    second_handle = terminals.runtime.events[1][1]
    assert terminals.runtime.events[-2:] == [
        ("close", second_handle),
        terminals.runtime.events[-1],
    ]
    assert terminals.runtime.events[-1][0] == "open"
    assert manager.belongs_to(first, ws)
    assert manager.belongs_to(third, ws)
    assert manager.belongs_to(other, other_ws)


async def test_close_releases_once_and_notifies_once(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    manager, closed = terminals.manager()
    terminal_id = await _open(manager, ws)

    assert await manager.close_terminal(terminal_id, "closed") is True
    assert await manager.close_terminal(terminal_id, "exited") is False
    terminals.clock.now += 1000
    await manager.expire_terminals()

    assert closed == [(terminal_id, ws, "closed")]
    assert [event for event, _ in terminals.runtime.events] == ["open", "close"]


async def test_a_terminal_is_closed_even_if_nobody_can_be_told(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    manager, _ = terminals.manager()
    terminal_id = await _open(manager, ws)
    manager.on_closed = AsyncMock(side_effect=ConnectionError("away"))

    with structlog.testing.capture_logs() as logs:
        assert await manager.close_terminal(terminal_id) is True

    assert not manager.belongs_to(terminal_id, ws)
    assert [entry["event"] for entry in logs] == [
        "terminal_closed",
        "terminal_closed_notification_failed",
    ]


# --- What the guest does not confirm --------------------------------------------------


async def test_an_unanswered_hang_up_does_not_stall_the_close(
    terminals: _Terminals, ws: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, closed = terminals.manager()
    terminal_id = await _open(manager, ws)

    async def never_acknowledged(handle: PtyHandle) -> bool:
        await asyncio.Event().wait()
        return True

    monkeypatch.setattr(terminals.runtime, "pty_close", never_acknowledged)
    monkeypatch.setattr(manager_module, "_CLOSE_TIMEOUT", 0.01)

    assert await asyncio.wait_for(manager.close_terminal(terminal_id), 1) is True
    assert closed == [(terminal_id, ws, "closed")]
    assert [each.terminal_id for each in await terminals.store.records()] == [
        terminal_id
    ]
    await manager.detach()


async def test_an_end_without_proof_is_asked_for_until_it_is_proven(
    terminals: _Terminals, ws: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, _ = terminals.manager()
    terminal_id = await _open(manager, ws)
    close = AsyncMock(side_effect=[ConnectionError("away"), True])
    monkeypatch.setattr(terminals.runtime, "pty_close", AsyncMock(return_value=False))
    monkeypatch.setattr(terminals.runtime, "close_managed_process", close)
    status = AsyncMock(side_effect=RuntimeError("away"))
    monkeypatch.setattr(terminals.runtime, "get_workspace_status", status)

    assert await manager.close_terminal(terminal_id) is True

    [launch] = terminals.runtime.launches
    close.assert_awaited_with("guest", launch.control_path)
    assert close.await_count == 2
    assert await terminals.store.records() == []


async def test_a_full_disk_does_not_keep_a_terminal_open(
    terminals: _Terminals, ws: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, closed = terminals.manager()
    terminal_id = await _open(manager, ws)
    close = AsyncMock(return_value=True)
    monkeypatch.setattr(terminals.runtime, "pty_close", AsyncMock(return_value=False))
    monkeypatch.setattr(terminals.runtime, "close_managed_process", close)
    full = AsyncMock(side_effect=sqlite3.OperationalError("disk is full"))

    with (
        patch.object(terminals.store, "close", full),
        patch.object(terminals.store, "forget", full),
        structlog.testing.capture_logs() as logs,
    ):
        assert await manager.close_terminal(terminal_id) is True

    close.assert_awaited_once()
    assert closed == [(terminal_id, ws, "closed")]
    assert [entry["event"] for entry in logs] == [
        "guest_process_ending_not_recorded",
        "guest_process_ending_failed",
        "terminal_closed",
    ]


async def test_a_terminal_that_could_not_be_opened_is_ended(
    terminals: _Terminals, ws: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest may have opened it although nobody heard of it."""
    manager, closed = terminals.manager()
    close = AsyncMock(return_value=True)
    monkeypatch.setattr(terminals.runtime, "close_managed_process", close)
    asked: list[PtyLaunch] = []

    async def fail(instance_id: str, launch: PtyLaunch) -> PtyHandle:
        asked.append(launch)
        [record] = await terminals.store.records()
        assert record.control_path == launch.control_path
        raise ConnectionError("lost at the worst moment")

    monkeypatch.setattr(terminals.runtime, "exec_pty", fail)

    with pytest.raises(ConnectionError, match="worst moment"):
        await manager.start_terminal(ws, "t1")
    await asyncio.gather(*manager._endings._tasks)

    close.assert_awaited_once_with("guest", asked[0].control_path)
    assert await terminals.store.records() == []
    assert closed == []


async def test_an_id_whose_terminal_has_yet_to_end_opens_no_second_one(
    terminals: _Terminals, ws: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, _ = terminals.manager()
    reachable = asyncio.Event()

    async def end(_: str, __: str) -> bool:
        await reachable.wait()
        return True

    monkeypatch.setattr(terminals.runtime, "pty_close", AsyncMock(return_value=False))
    monkeypatch.setattr(terminals.runtime, "close_managed_process", end)
    monkeypatch.setattr(manager_module, "_CLOSE_TIMEOUT", 0.01)
    await manager.start_terminal(ws, "t1")
    await manager.close_terminal("t1")

    with pytest.raises(TerminalGoneError):
        await manager.start_terminal(ws, "t1")

    reachable.set()
    await asyncio.gather(*manager._endings._tasks)
    assert await terminals.store.records() == []
    await manager.start_terminal(ws, "t1")
    assert manager.belongs_to("t1", ws)


async def test_a_guest_that_is_gone_opens_no_terminal(
    terminals: _Terminals, ws: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, _ = terminals.manager()
    monkeypatch.setattr(
        terminals.runtime, "workspace_exists", AsyncMock(return_value=False)
    )
    with pytest.raises(RuntimeError, match="no longer exists"):
        await manager.start_terminal(ws, "t1")
    assert terminals.evicted == [ws]
    assert await terminals.store.records() == []


async def test_without_its_records_no_terminal_opens(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    manager, _ = terminals.manager()
    manager.store = None
    with pytest.raises(RuntimeError, match="not configured"):
        await manager.start_terminal(ws, "t1")
    assert terminals.runtime.events == []


# --- Owners ---------------------------------------------------------------------------


@pytest.mark.parametrize("owner", [None, "alice"])
async def test_only_its_owner_attaches_to_a_terminal(
    terminals: _Terminals, ws: uuid.UUID, owner: str | None
) -> None:
    manager, _ = terminals.manager()
    terminal_id = await _open(manager, ws, owner=owner)

    for asked in (
        (ws, terminal_id, "mallory"),
        (ws, terminal_id, ""),
        (uuid.uuid4(), terminal_id, "alice"),
        (ws, "unknown", "alice"),
    ):
        with pytest.raises(TerminalGoneError):
            await manager.attach_terminal(*asked)
    assert [event for event, _ in terminals.runtime.events] == ["open"]


@pytest.mark.parametrize("answers", [False, True])
async def test_a_client_that_could_not_be_attached_is_told_whether_to_come_back(
    terminals: _Terminals,
    ws: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    *,
    answers: bool,
) -> None:
    """A guest that does not answer is asked again until its output goes on."""
    manager, _ = terminals.manager()
    terminal_id = await _open(manager, ws, owner="alice")
    failure = ProcessGoneError(ProcessState("ended")) if answers else ConnectionError()
    again = PtyHandle("guest", object(), 7)
    attach = AsyncMock(side_effect=[failure, again])
    monkeypatch.setattr(terminals.runtime, "attach_pty", attach)

    with pytest.raises(TerminalGoneError if answers else ConnectionError):
        await manager.attach_terminal(ws, terminal_id, "alice", 3)
    if answers:
        assert [each async for each in manager.read_terminal(terminal_id)] == []
        assert attach.await_count == 1
        return
    await terminals.runtime.output.put(b"more")
    output = await asyncio.wait_for(anext(manager.read_terminal(terminal_id)), 5)
    assert output.data == b"more"
    assert attach.await_count == 2
    await manager.detach()


# --- The next process -----------------------------------------------------------------


def _record(ws: uuid.UUID, terminal_id: str, **changes: Any) -> TerminalRecord:
    now = _Clock().now
    path = f"/control/{terminal_id}"
    record = TerminalRecord(terminal_id, ws, "guest", path, "alice", now, now)
    return dataclasses.replace(record, **changes)


async def test_only_terminals_that_may_go_on_are_taken_over(
    terminals: _Terminals, ws: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = terminals.clock.now
    for record in (
        _record(ws, "open", attached_at=now - 60, used_at=now - 500),
        _record(ws, "detached", attached_at=now - 91),
        _record(ws, "idle", used_at=now - 601),
        _record(ws, "foreign", instance_id="its-predecessor"),
        _record(uuid.uuid4(), "homeless"),
        _record(ws, "ahead", attached_at=now + 1000, used_at=now + 1000),
        _record(ws, "closing"),
    ):
        await terminals.store.add(record)
    await terminals.store.close("closing")
    ended: list[tuple[str, str]] = []

    async def close(instance_id: str, control_path: str) -> bool:
        ended.append((instance_id, control_path))
        return True

    monkeypatch.setattr(terminals.runtime, "close_managed_process", close)
    monkeypatch.setattr(
        terminals.runtime,
        "attach_pty",
        AsyncMock(return_value=PtyHandle("guest", object(), 7)),
    )
    manager, closed = terminals.manager(idle_timeout=600)

    assert sorted(await manager.adopt_terminals()) == [("ahead", ws), ("open", ws)]
    await asyncio.gather(*manager._endings._tasks)

    assert sorted(ended) == [
        ("guest", "/control/closing"),
        ("guest", "/control/detached"),
        ("guest", "/control/idle"),
        ("its-predecessor", "/control/foreign"),
    ]
    assert {each.terminal_id for each in await terminals.store.records()} == {
        "ahead",
        "open",
    }
    # The time without a client goes on where it was.
    terminals.clock.now += 31
    await manager.expire_terminals()
    assert closed == [("open", ws, "detached")]


async def test_times_are_recorded_when_they_changed_and_at_the_end(
    terminals: _Terminals, ws: uuid.UUID
) -> None:
    manager, _ = terminals.manager()
    terminal_id = await _open(manager, ws)
    [opened] = await terminals.store.records()

    async def recorded() -> tuple[float, float]:
        [record] = await terminals.store.records()
        return record.attached_at - opened.attached_at, record.used_at - opened.used_at

    terminals.clock.now += 50
    manager.renew_terminals([(terminal_id, ws)])
    await manager.expire_terminals()
    assert await recorded() == (0, 0)

    terminals.clock.now += 20
    manager.renew_terminals([(terminal_id, ws)])
    await manager.expire_terminals()
    assert await recorded() == (70, 0)

    terminals.clock.now += 5
    await manager.write_terminal(terminal_id, b"ls\n")
    await manager.detach()
    assert await recorded() == (70, 75)
    assert [event for event, _ in terminals.runtime.events] == ["open", "detach"]
