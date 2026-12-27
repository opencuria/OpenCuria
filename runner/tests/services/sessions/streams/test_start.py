"""Starting process and TCP relay streams: reservations, spawns and managed admission."""

from __future__ import annotations

import asyncio
import sqlite3
import unittest
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
import structlog
from structlog.typing import EventDict

from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle, RuntimeBackend
from src.runtime.managed_process import ProcessLaunch
from src.services.sessions.streams.manager import StreamManager
from src.services.sessions.streams.session import (
    STREAM_MAX_CONNECTIONS_PER_WORKSPACE,
    STREAM_MAX_PER_WORKSPACE,
    StreamSession,
)
from src.services.sessions.streams.start import ProcessStreamOptions
from src.services.workspace_targets import WorkspaceTargets
from tests.services.sessions.streams.stream_fixtures import (
    FakeStreamRuntime,
    ManagedStreamRuntime,
    OwnerLeaseStore,
    stream_service,
)


class StreamStartTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_does_not_source_credentials(self) -> None:
        service, runtime, ws_id = stream_service()
        await service.streams.stream_start_process(
            ws_id, "c1", ["my-mcp"], workdir="/workspace", env={"A": "b"}
        )
        spawned = runtime.spawned[0]
        assert spawned.env == {"A": "b"}
        assert ".opencuria-env.sh" not in " ".join(spawned.command[:4])

    async def test_duplicate_connection_id_rejected(self) -> None:
        service, _rt, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "dup", ["echo", "hi"])
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await service.streams.stream_start_process(ws_id, "dup", ["echo", "hi"])

    async def test_concurrent_duplicate_start_single_winner(self) -> None:
        """Concurrent starts with the same id: exactly one wins, no leak."""
        service, runtime, ws_id = stream_service()
        started = asyncio.Event()
        release = asyncio.Event()
        orig_spawn = runtime.spawn_process

        async def _gated_spawn(
            instance_id: str, launch: ProcessLaunch
        ) -> ProcessHandle:
            started.set()
            await release.wait()
            return await orig_spawn(instance_id, launch)

        runtime.spawn_process = _gated_spawn
        first = asyncio.ensure_future(
            service.streams.stream_start_process(ws_id, "race", ["echo", "a"])
        )
        await started.wait()
        # Second start races while the first spawn is in flight: the slot
        # is already reserved, so it fails fast without spawning.
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await service.streams.stream_start_process(ws_id, "race", ["echo", "b"])
        release.set()
        won = await first
        assert won.connection_id == "race"
        assert len(runtime.spawned) == 1
        assert len(runtime.closed) == 0
        live = service.streams.find_stream("race")
        assert live is won
        assert won.handle is not None

    async def test_failed_spawn_rolls_back_reservation(self) -> None:
        service, runtime, ws_id = stream_service()
        runtime.fail_spawn = True
        with pytest.raises(FileNotFoundError):
            await service.streams.stream_start_process(ws_id, "gone", ["x"])
        assert "gone" not in service.streams._streams
        # A retry after the failure can reuse the id.
        runtime.fail_spawn = False
        await service.streams.stream_start_process(ws_id, "gone", ["x"])
        assert service.streams.find_stream("gone") is not None

    async def test_per_workspace_limit(self) -> None:
        service, _rt, ws_id = stream_service()
        for i in range(STREAM_MAX_PER_WORKSPACE):
            await service.streams.stream_start_process(ws_id, f"c{i}", ["sleep", "1"])
        with pytest.raises(ValueError, match="too many streams for workspace"):
            await service.streams.stream_start_process(
                ws_id, "overflow", ["sleep", "1"]
            )

    async def test_tcp_tls_flag_and_sni(self) -> None:
        service, runtime, ws_id = stream_service()
        await service.streams.stream_start_tcp(
            ws_id, "t2", "example.com", 443, tls=True, server_hostname="sni.test"
        )
        cmd = runtime.spawned[0].command
        assert cmd[5:] == ["--", "example.com", "443", "1", "sni.test"]

    async def test_tcp_python3_missing_clear_error(self) -> None:
        service, runtime, ws_id = stream_service()
        runtime.fail_spawn = True
        with pytest.raises(RuntimeError) as ctx:
            await service.streams.stream_start_tcp(ws_id, "t9", "localhost", 80)
        assert "python3" in str(ctx.value)
        assert str(ctx.value).startswith(
            "workspace python3 relay unavailable: python3 missing."
        )
        # The failed relay gives its slot back.
        assert "t9" not in service.streams._streams


class StreamReservationRaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_during_spawn_rolls_back_without_closing_none(self) -> None:
        """A close racing an in-flight spawn never calls process_close(None)."""
        service, runtime, ws_id = stream_service()
        started = asyncio.Event()
        release = asyncio.Event()
        orig_spawn = runtime.spawn_process
        seen_handles: list[object] = []
        orig_close = runtime.process_close

        async def _gated_spawn(
            instance_id: str, launch: ProcessLaunch
        ) -> ProcessHandle:
            started.set()
            await release.wait()
            return await orig_spawn(instance_id, launch)

        async def _tracking_close(handle: ProcessHandle) -> bool | None:
            seen_handles.append(handle)
            assert handle is not None, "process_close must never see None"
            return await orig_close(handle)

        runtime.spawn_process = _gated_spawn
        runtime.process_close = _tracking_close
        first = asyncio.ensure_future(
            service.streams.stream_start_process(ws_id, "racing", ["echo", "a"])
        )
        await started.wait()
        # Close while the spawn is still reserved (handle is None): the
        # reservation is dropped without touching the runtime.
        closed = await service.streams.stream_close("racing")
        assert closed["closed"]
        release.set()
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await first
        # The late spawn committed to a handle that nobody owns anymore:
        # it must have been closed exactly once (no leak), and never None.
        assert len(runtime.spawned) == 1
        assert len(runtime.closed) == 1
        assert all(h is not None for h in seen_handles)
        assert "racing" not in service.streams._streams


WORKSPACE = uuid.UUID("00000000-0000-0000-0000-000000000001")
OWNER = {"lease_id": "lease", "epoch": "epoch"}


def _manager(
    runtime: RuntimeBackend, leases: OwnerLeaseStore, **options: Any
) -> StreamManager:
    """A stream manager on *runtime* with durable stores and *leases*."""
    info = WorkspaceInfo(WORKSPACE, "guest", "running")
    return StreamManager(
        WorkspaceTargets(lambda _: info, lambda _: runtime),
        lease_store=leases,
        epoch="epoch",
        **options,
    )


def _managed(
    tmp_path, kind: str = "mcp", **options: Any
) -> tuple[StreamManager, ManagedStreamRuntime, OwnerLeaseStore]:
    """A manager with managed processes and one owner lease of *kind*."""
    runtime, leases = ManagedStreamRuntime(), OwnerLeaseStore(kind)
    options.setdefault("state_dir", tmp_path)
    return _manager(runtime, leases, **options), runtime, leases


def _launch_of(runtime: ManagedStreamRuntime) -> ProcessLaunch:
    [call] = runtime.spawned.await_args_list
    return call.args[1]


async def test_managed_streams_need_durable_stores(tmp_path) -> None:
    manager, runtime, _ = _managed(tmp_path, state_dir=None)
    probe = AsyncMock(return_value={"boot_id": "boot", "init_starttime": "1"})
    runtime.probe_managed_token = probe
    with pytest.raises(RuntimeError, match="durable lease and intent stores"):
        await manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=OWNER)
    probe.assert_not_awaited()
    runtime.spawned.assert_not_awaited()


async def test_a_refused_intent_leaves_no_reservation(tmp_path) -> None:
    manager, runtime, _ = _managed(tmp_path)
    await manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=OWNER)
    await manager.stream_close("c1")
    # The closed intent is a tombstone: the same connection id never reopens.
    with pytest.raises(sqlite3.IntegrityError):
        await manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=OWNER)
    assert "c1" not in manager._streams
    assert runtime.spawned.await_count == 1


@pytest.mark.parametrize(
    "lease",
    [
        {"epoch": "old"},
        {"expires_at": 0},
        {"state": "released"},
        {"instance_id": "replacement"},
    ],
)
async def test_a_managed_stream_needs_an_admitting_owner_lease(tmp_path, lease) -> None:
    manager, runtime, leases = _managed(tmp_path)
    leases.lease.update(lease)
    owner = {**OWNER, "epoch": "old"} if lease.get("epoch") else OWNER
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=owner)
    runtime.spawned.assert_not_awaited()
    assert manager._streams == {}


async def test_a_runtime_without_managed_processes_admits_no_owner(tmp_path) -> None:
    manager = _manager(FakeStreamRuntime(), OwnerLeaseStore("mcp"), state_dir=tmp_path)
    with pytest.raises(ValueError, match="Invalid or ended stream lease"):
        await manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=OWNER)


async def test_a_managed_launch_is_fenced_and_committed_before_the_spawn(
    tmp_path,
) -> None:
    manager, runtime, _ = _managed(tmp_path)
    intents_at_spawn: list[object] = []

    async def spawn(instance_id: str, launch: ProcessLaunch) -> ProcessHandle:
        intents_at_spawn.append(await manager._intents().get("c1"))
        return ProcessHandle(instance_id, object())

    runtime.spawned.side_effect = spawn
    session = await manager.stream_start_process(
        WORKSPACE, "c1", ["mcp", "serve"], workdir="app", env={"A": "b"}, owner=OWNER
    )
    launch = _launch_of(runtime)
    assert (launch.command, launch.workdir, launch.env) == (
        ["mcp", "serve"],
        "/workspace/app",
        {"A": "b"},
    )
    assert launch.expected_token == {"boot_id": "boot", "init_starttime": "1"}
    assert launch.control_path is not None
    assert (launch.process_profile, launch.isolated_home) == (None, None)
    [row] = intents_at_spawn
    assert isinstance(row, dict)
    assert (row["state"], row["control_path"]) == ("starting", launch.control_path)
    assert session.owner == OWNER
    await manager.stream_close("c1")


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"owner": OWNER, "env": {"A": "b"}}, "agent"),
        ({"owner": OWNER, "process_profile": "helper"}, "helper"),
    ],
)
async def test_agent_streams_run_isolated(
    tmp_path, options: ProcessStreamOptions, expected: str
) -> None:
    manager, runtime, _ = _managed(tmp_path, kind="agent")
    await manager.stream_start_process(WORKSPACE, "c1", ["agent"], **options)
    launch = _launch_of(runtime)
    assert launch.process_profile == expected
    assert launch.isolated_home is not None
    assert "opencuria-agent-home-" in launch.isolated_home
    await manager.stream_close("c1")


async def test_a_process_profile_needs_an_agent_lease(tmp_path) -> None:
    manager, runtime, _ = _managed(tmp_path, kind="mcp")
    with pytest.raises(ValueError, match="Process profiles require an agent lease"):
        await manager.stream_start_process(
            WORKSPACE, "c1", ["agent"], owner=OWNER, process_profile="agent"
        )
    runtime.spawned.assert_not_awaited()
    assert manager._streams == {}


async def test_a_lease_ending_during_the_token_probe_refuses_the_stream(
    tmp_path,
) -> None:
    manager, runtime, leases = _managed(tmp_path)
    probe = runtime.probe_managed_token

    async def probe_then_release(instance_id: str) -> dict[str, str]:
        leases.lease["state"] = "released"
        return await probe(instance_id)

    runtime.probe_managed_token = probe_then_release
    with pytest.raises(ValueError, match="Stream lease ended during guest probe"):
        await manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=OWNER)
    runtime.spawned.assert_not_awaited()


async def test_a_cancelled_plain_start_releases_its_slot() -> None:
    service, runtime, workspace_id = stream_service()
    entered = asyncio.Event()

    async def hanging_spawn(instance_id: str, launch: ProcessLaunch) -> ProcessHandle:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    runtime.spawn_process = hanging_spawn
    start = asyncio.ensure_future(
        service.streams.stream_start_process(workspace_id, "c1", ["cat"])
    )
    await entered.wait()
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    assert "c1" not in service.streams._streams


class _GuestAbort(BaseException):
    """An ending outside ``Exception`` (a KeyboardInterrupt would escape the loop)."""


async def _abandon_managed_spawn(
    tmp_path, ending: type[BaseException] | None
) -> tuple[StreamManager, StreamSession, asyncio.Task[None], asyncio.Event]:
    """Cancel a managed start while its spawn is in flight.

    Once the returned event is set the spawn returns a handle, or raises
    *ending*. Returns the manager, the reservation and its settle task.
    """
    manager, runtime, _ = _managed(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_spawn(instance_id: str, launch: ProcessLaunch) -> ProcessHandle:
        entered.set()
        await release.wait()
        if ending is not None:
            raise ending()
        return ProcessHandle(instance_id, object())

    runtime.spawned.side_effect = slow_spawn
    start = asyncio.ensure_future(
        manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=OWNER)
    )
    await entered.wait()
    reserved = manager._streams["c1"]
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start
    # The transport is still in flight: the reservation waits for it.
    assert manager._streams["c1"] is reserved
    assert not reserved.spawn_settled.is_set()
    [settle] = manager._settling
    return manager, reserved, settle, release


def _abandoned_logs(logs: list[EventDict]) -> list[tuple[object, object]]:
    return [
        (e["log_level"], e["exc_info"])
        for e in logs
        if e["event"] == "managed_stream_spawn_abandoned"
    ]


@pytest.mark.parametrize(
    "ending",
    [None, RuntimeError, asyncio.CancelledError],
    ids=["spawned", "failed", "cancelled"],
)
async def test_an_abandoned_managed_spawn_settles_then_closes(tmp_path, ending) -> None:
    """PY-runner-2: a failed or cancelled spawn settles too (with a warning)."""
    manager, reserved, settle, release = await _abandon_managed_spawn(tmp_path, ending)
    with structlog.testing.capture_logs() as logs:
        release.set()
        await settle
    assert reserved.spawn_settled.is_set()
    assert "c1" not in manager._streams
    assert _abandoned_logs(logs) == ([] if ending is None else [("warning", True)])
    row = await manager._intents().get("c1")
    assert row is not None
    assert row["state"] == "closed"


async def test_an_abandoned_spawn_ending_outside_exception_propagates(
    tmp_path,
) -> None:
    """PY-runner-2: the settle task no longer swallows non-``Exception`` endings."""
    manager, reserved, settle, release = await _abandon_managed_spawn(
        tmp_path, _GuestAbort
    )
    with structlog.testing.capture_logs() as logs:
        release.set()
        with pytest.raises(_GuestAbort):
            await settle
    assert _abandoned_logs(logs) == []
    # Settled but not closed: the reservation and its intent stay, and a
    # later close never waits out the settle timeout.
    assert reserved.spawn_settled.is_set()
    assert manager._streams["c1"] is reserved
    row = await manager._intents().get("c1")
    assert row is not None
    assert row["state"] == "starting"
    closed = await asyncio.wait_for(manager.stream_close("c1"), 1)
    assert closed == {"connection_id": "c1", "closed": True}
    assert "c1" not in manager._streams


async def test_a_relay_spawns_without_environment_and_names_the_host() -> None:
    service, runtime, workspace_id = stream_service()
    await service.streams.stream_start_tcp(workspace_id, "t1", "db", 5432)
    await service.streams.stream_start_tcp(
        workspace_id, "t2", "db", "5433", tls=True, server_hostname="  "
    )
    plain, tls = runtime.spawned
    assert plain.command[-4:] == ["db", "5432", "0", "db"]
    assert tls.command[-4:] == ["db", "5433", "1", "db"]
    assert (plain.workdir, plain.env) == ("/workspace", {})


@pytest.mark.parametrize("sni", ["x" * 256, "bad\x00name", "bad\nname"])
async def test_an_invalid_server_name_is_refused_before_a_slot(sni) -> None:
    service, runtime, workspace_id = stream_service()
    with pytest.raises(ValueError, match="Invalid server_hostname"):
        await service.streams.stream_start_tcp(
            workspace_id, "t1", "db", 443, tls=True, server_hostname=sni
        )
    assert runtime.spawned == []
    assert service.streams._streams == {}
    await service.streams.stream_start_tcp(
        workspace_id, "t1", "db", 443, tls=True, server_hostname="x" * 255
    )


async def test_a_losing_relay_is_closed_and_a_failed_close_is_logged() -> None:
    """PY-runner-2: the close failure of a relay that lost its slot is logged."""
    service, runtime, workspace_id = stream_service()
    entered, release = asyncio.Event(), asyncio.Event()
    spawn = runtime.spawn_process

    async def gated_spawn(instance_id: str, launch: ProcessLaunch) -> ProcessHandle:
        entered.set()
        await release.wait()
        return await spawn(instance_id, launch)

    async def failing_close(handle: ProcessHandle) -> bool | None:
        runtime.closed.append(handle)
        raise OSError("channel already gone")

    runtime.spawn_process = gated_spawn
    runtime.process_close = failing_close
    start = asyncio.ensure_future(
        service.streams.stream_start_tcp(workspace_id, "t1", "db", 5432)
    )
    await entered.wait()
    assert (await service.streams.stream_close("t1"))["closed"]
    with structlog.testing.capture_logs() as logs:
        release.set()
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await start
    assert len(runtime.closed) == 1
    [failure] = [e for e in logs if e["event"] == "stream_relay_close_failed"]
    assert (failure["log_level"], failure["connection_id"]) == ("warning", "t1")
    assert failure["exc_info"] is True


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "10.0.0.7", "::1"])
async def test_the_guest_connects_without_a_relay_process(host: str) -> None:
    service, runtime, workspace_id = stream_service(FakeStreamRuntime(connections=True))
    session = await service.streams.stream_start_tcp(workspace_id, "t1", host, "5432")
    assert session.direct
    assert runtime.connected == [("instance-1", host, 5432)]
    assert runtime.spawned == []
    assert (await service.streams.stream_close("t1"))["closed"]
    assert len(runtime.closed) == 1


async def test_guests_without_forwarding_and_tls_use_the_relay() -> None:
    service, runtime, workspace_id = stream_service()
    refused = await service.streams.stream_start_tcp(
        workspace_id, "t1", "localhost", 80
    )
    runtime.connections = True
    tls = await service.streams.stream_start_tcp(
        workspace_id, "t2", "localhost", 80, tls=True
    )
    assert (refused.direct, tls.direct) == (False, False)
    assert runtime.connected == []
    assert len(runtime.spawned) == 2


async def test_names_are_looked_up_by_a_relay() -> None:
    """The guest's SSH server would stop everything else while it asks DNS."""
    service, runtime, workspace_id = stream_service(FakeStreamRuntime(connections=True))
    session = await service.streams.stream_start_tcp(
        workspace_id, "t1", "tools.example.com", 80
    )
    assert not session.direct
    assert runtime.connected == []
    assert runtime.spawned[0].command[-4:-1] == ["tools.example.com", "80", "0"]


async def test_a_failed_connection_starts_no_relay_and_releases_its_slot() -> None:
    service, runtime, workspace_id = stream_service()
    runtime.open_tcp = AsyncMock(
        side_effect=RuntimeError("connect to localhost:80 failed")
    )
    with pytest.raises(RuntimeError, match="connect to localhost:80 failed"):
        await service.streams.stream_start_tcp(workspace_id, "t1", "localhost", 80)
    assert runtime.spawned == []
    assert service.streams._streams == {}


async def test_connections_and_processes_have_limits_of_their_own() -> None:
    service, runtime, workspace_id = stream_service(FakeStreamRuntime(connections=True))
    streams = service.streams
    for i in range(STREAM_MAX_CONNECTIONS_PER_WORKSPACE):
        await streams.stream_start_tcp(workspace_id, f"t{i}", "localhost", 80)
    with pytest.raises(ValueError, match="too many streams for workspace"):
        await streams.stream_start_tcp(workspace_id, "overflow", "localhost", 80)
    for i in range(STREAM_MAX_PER_WORKSPACE):
        await streams.stream_start_process(workspace_id, f"p{i}", ["cat"])
    # A connection that turns out to need a relay counts as a process.
    await streams.stream_close("t0")
    runtime.connections = False
    with pytest.raises(ValueError, match="too many streams for workspace"):
        await streams.stream_start_tcp(workspace_id, "overflow", "localhost", 80)
    assert "overflow" not in streams._streams
    assert len(runtime.spawned) == STREAM_MAX_PER_WORKSPACE


@pytest.mark.parametrize("cancel", [False, True], ids=["closed", "cancelled"])
async def test_a_connection_nobody_waits_for_is_released(cancel: bool) -> None:
    service, runtime, workspace_id = stream_service(FakeStreamRuntime(connections=True))
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_connect(instance_id: str, host: str, port: int) -> ProcessHandle:
        entered.set()
        await release.wait()
        return ProcessHandle(instance_id, object())

    runtime.open_tcp = slow_connect
    start = asyncio.ensure_future(
        service.streams.stream_start_tcp(workspace_id, "t1", "localhost", 80)
    )
    await entered.wait()
    if cancel:
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await start
        assert runtime.closed == []
    else:
        assert (await service.streams.stream_close("t1"))["closed"]
        release.set()
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await start
        assert len(runtime.closed) == 1
    assert service.streams._streams == {}
