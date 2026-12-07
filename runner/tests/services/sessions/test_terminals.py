"""Terminal sessions are bounded by the runner, never by client goodwill."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator

from src.models import WorkspaceInfo
from src.runtime.base import PtyHandle
from src.services.sessions import terminals as terminals_module
from src.services.sessions.terminals import TerminalManager, TerminalPolicy
from tests.support.pty import PtyRuntime
from tests.support.runtime import runtime_of


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _manager(
    runtime: PtyRuntime,
    clock: _Clock,
    *workspace_ids: uuid.UUID,
    idle_timeout: float = 3600,
    max_per_workspace: int = 4,
) -> tuple[TerminalManager, list[tuple[str, uuid.UUID | None, str]]]:
    cache = {
        workspace_id: WorkspaceInfo(
            workspace_id=workspace_id, instance_id="guest", status="running"
        )
        for workspace_id in workspace_ids
    }
    manager = TerminalManager(
        cache.__getitem__,
        runtime_of(runtime),
        policy=TerminalPolicy(
            lease_timeout=90,
            idle_timeout=idle_timeout,
            max_per_workspace=max_per_workspace,
            clock=clock,
        ),
    )
    closed: list[tuple[str, uuid.UUID | None, str]] = []

    async def on_closed(terminal_id, workspace_id, reason) -> None:
        closed.append((terminal_id, workspace_id, reason))

    manager.on_closed = on_closed
    return manager, closed


async def test_unrenewed_terminal_closes_as_detached() -> None:
    """A client that vanished without closing never keeps its PTY."""
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws)
    terminal_id = await manager.start_terminal(ws)

    clock.now += 89
    await manager.expire_terminals()
    assert closed == []

    clock.now += 1
    await manager.expire_terminals()
    assert closed == [(terminal_id, ws, "detached")]
    assert [event for event, _ in runtime.events] == ["open", "close"]
    assert not manager.belongs_to(terminal_id, ws)


async def test_renewal_keeps_attached_terminals_and_reports_unknown() -> None:
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws)
    terminal_id = await manager.start_terminal(ws)
    foreign = uuid.uuid4()

    clock.now += 80
    unknown = manager.renew_terminals(
        [(terminal_id, ws), (terminal_id, foreign), ("gone", ws)]
    )
    assert unknown == [(terminal_id, foreign), ("gone", ws)]

    clock.now += 80
    await manager.expire_terminals()
    assert closed == []
    assert manager.belongs_to(terminal_id, ws)


async def test_unused_terminal_closes_as_idle_despite_renewals() -> None:
    """An attached but forgotten shell is closed after the idle timeout."""
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws, idle_timeout=600)
    used = await manager.start_terminal(ws)
    unused = await manager.start_terminal(ws)

    for _ in range(4):
        clock.now += 150
        manager.renew_terminals([(used, ws), (unused, ws)])
        await manager.write_terminal(used, b"ls\n")
        await manager.expire_terminals()

    assert closed == [(unused, ws, "idle")]
    assert manager.belongs_to(used, ws)


async def test_output_counts_as_use() -> None:
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws, idle_timeout=600)
    terminal_id = await manager.start_terminal(ws)
    reader = manager.read_terminal(terminal_id)

    clock.now += 599
    await runtime.output.put(b"build step\n")
    assert await anext(reader) == b"build step\n"
    clock.now += 599
    manager.renew_terminals([(terminal_id, ws)])
    await manager.expire_terminals()

    assert closed == []
    assert isinstance(reader, AsyncGenerator)
    await reader.aclose()


async def test_zero_idle_timeout_disables_idle_expiry() -> None:
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws, idle_timeout=0)
    terminal_id = await manager.start_terminal(ws)

    clock.now += 86_400
    manager.renew_terminals([(terminal_id, ws)])
    await manager.expire_terminals()

    assert closed == []


async def test_cap_closes_least_recently_used_terminal_before_opening() -> None:
    """The new PTY never needs a guest session beyond the per-workspace cap."""
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    other_ws = uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws, other_ws, max_per_workspace=2)
    first = await manager.start_terminal(ws)
    clock.now += 1
    second = await manager.start_terminal(ws)
    other = await manager.start_terminal(other_ws)
    clock.now += 1
    await manager.resize_terminal(first, 100, 30)

    clock.now += 1
    third = await manager.start_terminal(ws)

    assert closed == [(second, ws, "evicted")]
    second_handle = runtime.events[1][1]
    assert runtime.events[-2:] == [("close", second_handle), runtime.events[-1]]
    assert runtime.events[-1][0] == "open"
    assert manager.belongs_to(first, ws)
    assert manager.belongs_to(third, ws)
    assert manager.belongs_to(other, other_ws)


async def test_close_releases_once_and_notifies_once() -> None:
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws)
    terminal_id = await manager.start_terminal(ws)

    assert await manager.close_terminal(terminal_id, "closed") is True
    assert await manager.close_terminal(terminal_id, "exited") is False
    clock.now += 1000
    await manager.expire_terminals()

    assert closed == [(terminal_id, ws, "closed")]
    assert [event for event, _ in runtime.events] == ["open", "close"]


async def test_unacknowledged_pty_close_does_not_stall(monkeypatch) -> None:
    runtime, clock, ws = PtyRuntime(), _Clock(), uuid.uuid4()
    manager, closed = _manager(runtime, clock, ws)
    terminal_id = await manager.start_terminal(ws)
    hung = asyncio.Event()

    async def never_acknowledged(handle: PtyHandle) -> None:
        await hung.wait()

    runtime.pty_close = never_acknowledged
    monkeypatch.setattr(terminals_module, "_PTY_CLOSE_TIMEOUT", 0.01)

    assert await asyncio.wait_for(manager.close_terminal(terminal_id), 1) is True
    assert closed == [(terminal_id, ws, "closed")]
