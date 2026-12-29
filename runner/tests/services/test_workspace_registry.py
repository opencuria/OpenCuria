"""The workspace cache: reservations, lifecycle fences, inventory, heartbeats, metrics."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Coroutine
from typing import TypeAlias
from unittest.mock import AsyncMock

import pytest
import structlog.testing

from src.models import DesktopSession, WorkspaceInfo
from src.runtime.base import RuntimeWorkspaceInfo
from src.runtime.diagnostics import WORKSPACE_EXISTS, OperationRejectedError
from src.services import workspace_registry
from src.services.workspace_registry import LifecycleMark, WorkspaceRegistry
from tests.support.runtime import FakeRuntime, runtime_with

Usage: TypeAlias = (
    dict[str, int] | Exception | Coroutine[object, object, dict[str, int]] | None
)


class UsageRuntime(FakeRuntime):
    """Runtime double that reports one prepared usage answer per instance."""

    def __init__(self, usage_by_instance: dict[str, Usage]) -> None:
        self.usage_by_instance = usage_by_instance

    async def get_workspace_usage(self, instance_id: str) -> dict[str, int] | None:
        result = self.usage_by_instance[instance_id]
        if isinstance(result, Exception):
            raise result
        if asyncio.iscoroutine(result):
            return await result
        return result


def _registry(
    usage_by_instance: dict[str, Usage],
) -> tuple[WorkspaceRegistry, dict[str, uuid.UUID]]:
    registry = WorkspaceRegistry(runtime=UsageRuntime(usage_by_instance))
    ids: dict[str, uuid.UUID] = {}
    for instance_id in usage_by_instance:
        workspace_id = uuid.uuid4()
        ids[instance_id] = workspace_id
        registry._cache[workspace_id] = WorkspaceInfo(
            workspace_id=workspace_id, instance_id=instance_id, status="running"
        )
    return registry, ids


async def test_vm_metrics_skip_failed_and_unknown_workspaces() -> None:
    registry, ids = _registry(
        {
            "ok": {"disk_used_bytes": 1},
            "missing": None,
            "broken": RuntimeError("libvirt gone"),
        }
    )

    metrics = await registry.get_vm_metrics()

    assert metrics == {str(ids["ok"]): {"disk_used_bytes": 1}}


async def test_vm_metrics_collect_workspaces_concurrently() -> None:
    release = asyncio.Event()
    started: list[str] = []

    async def blocked(name: str) -> dict[str, int]:
        started.append(name)
        if len(started) == 2:
            release.set()
        await release.wait()
        return {"disk_used_bytes": len(name)}

    registry, ids = _registry({"a": blocked("a"), "bb": blocked("bb")})

    metrics = await asyncio.wait_for(registry.get_vm_metrics(), timeout=1)

    assert metrics == {
        str(ids["a"]): {"disk_used_bytes": 1},
        str(ids["bb"]): {"disk_used_bytes": 2},
    }


async def test_sync_skips_image_guests_quietly_and_warns_on_foreign_ids():
    """Image build guests show up every 15 s while building; no warning spam."""
    ws_id = uuid.uuid4()
    listed = [
        RuntimeWorkspaceInfo(str(ws_id), str(ws_id), "running"),
        RuntimeWorkspaceInfo(f"image-build-{uuid.uuid4()}", "b", "running"),
        RuntimeWorkspaceInfo(f"image-capture-{uuid.uuid4()}", "c", "running"),
        RuntimeWorkspaceInfo("not-a-workspace", "x", "running"),
    ]
    registry = WorkspaceRegistry(
        runtime=runtime_with(list_workspaces=AsyncMock(return_value=listed))
    )

    with structlog.testing.capture_logs() as logs:
        await registry.sync_from_runtime()

    assert registry.get_cached(ws_id).status == "running"
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert [(entry["event"], entry["raw_id"]) for entry in warnings] == [
        ("skipping_invalid_workspace_id", "not-a-workspace")
    ]


WORKSPACE = uuid.UUID(int=41)
OTHER = uuid.UUID(int=42)


def _listed(*entries: tuple[uuid.UUID, str, str]) -> AsyncMock:
    """A runtime inventory answering the given (workspace, instance, status) rows."""
    return AsyncMock(
        return_value=[RuntimeWorkspaceInfo(str(w), i, s) for w, i, s in entries]
    )


def test_a_reservation_never_replaces_an_existing_incarnation() -> None:
    registry = WorkspaceRegistry()
    first = WorkspaceInfo(WORKSPACE, "guest-1", "creating")
    registry.register_new_workspace(first)
    with pytest.raises(OperationRejectedError) as refused:
        registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest-2", "creating"))
    assert refused.value.code == WORKSPACE_EXISTS
    assert registry.get_cached(WORKSPACE) is first
    # Only the refused creation's own reservation may be discarded.
    registry.discard_reservation(WorkspaceInfo(WORKSPACE, "guest-1", "creating"))
    assert registry.find_cached(WORKSPACE) is first
    registry.discard_reservation(first)
    assert registry.find_cached(WORKSPACE) is None
    assert not registry.workspace_exists(WORKSPACE)


def test_lookups_and_a_copy_of_the_cache() -> None:
    registry = WorkspaceRegistry(runtime=FakeRuntime())
    with pytest.raises(ValueError, match="not found"):
        registry.get_cached(WORKSPACE)
    with pytest.raises(ValueError, match="not found"):
        registry.get_runtime(WORKSPACE)
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    snapshot = registry.cached_workspaces()
    registry.evict(WORKSPACE)
    registry.evict(WORKSPACE)
    assert list(snapshot) == [WORKSPACE]
    assert registry.cached_workspaces() == {}
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    without_runtime = WorkspaceRegistry()
    without_runtime.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    with pytest.raises(RuntimeError, match="runtime is unavailable"):
        without_runtime.get_runtime(WORKSPACE)


async def test_a_lifecycle_advances_the_fence_even_when_it_fails() -> None:
    registry = WorkspaceRegistry()
    before = registry.lifecycle_mark(WORKSPACE)
    assert before == LifecycleMark()
    assert registry.lifecycle_marks() == {}
    seen: list[LifecycleMark] = []

    async def failing_operation() -> None:
        async with registry.lifecycle(WORKSPACE):
            seen.append(registry.lifecycle_mark(WORKSPACE))
            assert registry.lifecycle_marks() == {WORKSPACE: seen[0]}
            assert not registry.observation_current(WORKSPACE, before)
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await failing_operation()
    [during] = seen
    assert during == LifecycleMark(1, True, 1)
    after = registry.lifecycle_mark(WORKSPACE)
    assert after == LifecycleMark(2, False, 2)
    assert registry.guest_changed(WORKSPACE, before)
    assert not registry.observation_current(WORKSPACE, during)
    assert registry.observation_current(WORKSPACE, after)
    assert registry.observation_current(OTHER, LifecycleMark())


async def test_lifecycles_serialize_one_workspace_only() -> None:
    registry = WorkspaceRegistry()
    entered, release = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with registry.lifecycle(WORKSPACE):
            entered.set()
            await release.wait()

    holder = asyncio.create_task(hold())
    await entered.wait()
    async with registry.lifecycle(OTHER):
        assert registry.lifecycle_mark(WORKSPACE).active
    second = asyncio.create_task(hold())
    await asyncio.sleep(0)
    assert registry.lifecycle_mark(WORKSPACE).epoch == 1
    release.set()
    await asyncio.gather(holder, second)
    assert registry.lifecycle_mark(WORKSPACE) == LifecycleMark(4, False, 4)


async def test_live_work_waiting_out_a_lifecycle_is_rejected() -> None:
    registry = WorkspaceRegistry()
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    async with registry.live_boundary(WORKSPACE):
        pass
    entered, release = asyncio.Event(), asyncio.Event()

    async def remove() -> None:
        async with registry.lifecycle(WORKSPACE):
            entered.set()
            await release.wait()
            registry.evict(WORKSPACE)

    async def stop() -> None:
        async with registry.lifecycle(WORKSPACE):
            entered.set()
            await release.wait()

    for operation, error, message in (
        (stop, RuntimeError, "lifecycle changed while waiting"),
        (remove, ValueError, "not found"),
    ):
        entered.clear()
        release.clear()
        running = asyncio.create_task(operation())
        await entered.wait()
        admitted = False

        async def admit() -> None:
            nonlocal admitted
            async with registry.live_boundary(WORKSPACE):
                admitted = True

        waiter = asyncio.create_task(admit())
        await asyncio.sleep(0)
        release.set()
        await running
        with pytest.raises(error, match=message):
            await waiter
        assert not admitted


async def test_live_work_goes_on_after_an_operation_that_keeps_the_guest() -> None:
    """It waits for the end; an inventory of the time before is stale all the same."""
    registry = WorkspaceRegistry()
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    before = registry.lifecycle_mark(WORKSPACE)
    admitted: list[str] = []

    async def admit() -> None:
        async with registry.live_boundary(WORKSPACE):
            admitted.append("live work")

    async with registry.lifecycle(WORKSPACE, keeps_guest=True):
        waiter = asyncio.create_task(admit())
        await asyncio.sleep(0)
        assert not admitted
    await waiter
    assert admitted == ["live work"]
    assert not registry.guest_changed(WORKSPACE, before)
    assert not registry.observation_current(WORKSPACE, before)


async def test_inventory_needs_a_runtime_and_a_complete_listing() -> None:
    with pytest.raises(RuntimeError, match="runtime is unavailable"):
        await WorkspaceRegistry().sync_from_runtime()
    failing = runtime_with(list_workspaces=AsyncMock(side_effect=OSError("libvirt")))
    registry = WorkspaceRegistry(runtime=failing)
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    with pytest.raises(OSError, match="libvirt"):
        await registry.sync_from_runtime()
    assert registry.workspace_exists(WORKSPACE)


async def test_inventory_merges_status_and_replaces_other_incarnations() -> None:
    third = uuid.UUID(int=43)
    creating = uuid.UUID(int=44)
    listing = _listed(
        (WORKSPACE, "guest", "stopped"),
        (OTHER, "guest-new", "running"),
        (third, "guest-3", "running"),
    )
    registry = WorkspaceRegistry(runtime=runtime_with(list_workspaces=listing))
    same = WorkspaceInfo(WORKSPACE, "guest", "running", credentials_present=True)
    old = WorkspaceInfo(OTHER, "guest-old", "running", credentials_present=True)
    vanished = WorkspaceInfo(uuid.UUID(int=45), "gone", "running")
    for info in (same, old, vanished, WorkspaceInfo(creating, "new", "creating")):
        registry.register_new_workspace(info)
    await registry.sync_from_runtime()
    # The same incarnation keeps its object (and lifecycle-owned fields).
    assert registry.get_cached(WORKSPACE) is same
    assert (same.status, same.credentials_present) == ("stopped", True)
    replaced = registry.get_cached(OTHER)
    assert (replaced.instance_id, replaced.credentials_present) == ("guest-new", None)
    assert registry.get_cached(third).instance_id == "guest-3"
    assert not registry.workspace_exists(vanished.workspace_id)
    assert registry.get_cached(creating).status == "creating"


async def test_only_a_changed_workspace_count_is_logged_as_information() -> None:
    """The sync runs with every heartbeat and must not fill the log."""
    listing = _listed((WORKSPACE, "guest", "running"))
    registry = WorkspaceRegistry(runtime=runtime_with(list_workspaces=listing))
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            await registry.sync_from_runtime()
        listing.return_value = []
        await registry.sync_from_runtime()
    assert [(entry["log_level"], entry["workspace_count"]) for entry in logs] == [
        ("info", 1),
        ("debug", 1),
        ("debug", 1),
        ("info", 0),
    ]


async def test_inventory_never_touches_workspaces_in_a_lifecycle() -> None:
    registry = WorkspaceRegistry()
    owned = WorkspaceInfo(WORKSPACE, "guest", "starting")
    registry.register_new_workspace(owned)
    listed = asyncio.Event()

    async def list_during_lifecycle() -> list[RuntimeWorkspaceInfo]:
        listed.set()
        return [RuntimeWorkspaceInfo(str(OTHER), "late", "running")]

    registry._runtime = runtime_with(list_workspaces=list_during_lifecycle)
    async with registry.lifecycle(WORKSPACE):
        await registry.sync_from_runtime()
        assert registry.get_cached(WORKSPACE) is owned
    # A lifecycle that started and ended during the listing also wins.
    entered = asyncio.Event()

    async def slow_listing() -> list[RuntimeWorkspaceInfo]:
        entered.set()
        await asyncio.sleep(0.01)
        return [RuntimeWorkspaceInfo(str(OTHER), "late", "running")]

    registry._runtime = runtime_with(list_workspaces=slow_listing)
    sync = asyncio.create_task(registry.sync_from_runtime())
    await entered.wait()
    async with registry.lifecycle(WORKSPACE):
        pass
    await sync
    assert registry.get_cached(WORKSPACE) is owned
    assert registry.get_cached(OTHER).instance_id == "late"


class Desktop:
    """A desktop heartbeat source answering one prepared reconciliation."""

    epoch = "desktop-epoch"

    def __init__(self) -> None:
        self.session = DesktopSession(WORKSPACE, "guest")
        self.reconcile = AsyncMock(return_value=({"port": 6901}, True, 3))

    def get_desktop_session(self, workspace_id: uuid.UUID) -> DesktopSession | None:
        return self.session if workspace_id == WORKSPACE else None

    def get_desktop_generation(self, workspace_id: uuid.UUID) -> int:
        return 7 if workspace_id == WORKSPACE else 0

    async def reconcile_heartbeat_session(
        self, workspace_id, expected_session, *, workspace_running, liveness_probe=None
    ):
        return await self.reconcile(
            workspace_id,
            expected_session,
            workspace_running=workspace_running,
            liveness_probe=liveness_probe,
        )


async def test_heartbeats_without_hooks_report_no_desktop_or_processes() -> None:
    registry = WorkspaceRegistry()
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    assert await registry.get_workspace_heartbeat_statuses() == [
        {
            "workspace_id": str(WORKSPACE),
            "status": "running",
            "desktop_session_tracked": False,
            "desktop": None,
            "processes": [],
        }
    ]


async def test_a_guest_that_never_answers_keeps_no_other_one_from_reporting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One workspace's desktop hangs; its state is unknown, the others' is not."""
    monkeypatch.setattr(workspace_registry, "OBSERVATION_TIMEOUT", 0.05)
    registry = WorkspaceRegistry()
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    registry.register_new_workspace(WorkspaceInfo(OTHER, "guest-2", "running"))
    desktop = Desktop()

    async def reconcile(workspace_id, _session, **_options):
        if workspace_id == WORKSPACE:
            await asyncio.Event().wait()
        return {"port": 6901}, True, 3

    desktop.reconcile.side_effect = reconcile
    registry.desktop_manager = desktop

    silent, healthy = await asyncio.wait_for(
        registry.get_workspace_heartbeat_statuses(), 5
    )

    # As after a failed probe: still tracked, so the backend keeps what it has.
    assert (silent["desktop"], silent["desktop_session_tracked"]) == (None, True)
    assert silent["desktop_generation"] == 7
    assert healthy["desktop"] == {"port": 6901}
    assert healthy["desktop_generation"] == 3


async def test_heartbeats_ask_the_hooks_of_running_workspaces_only() -> None:
    registry = WorkspaceRegistry()
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    registry.register_new_workspace(WorkspaceInfo(OTHER, "guest-2", "stopped"))
    desktop = Desktop()
    registry.desktop_manager = desktop
    registry.desktop_live = AsyncMock(return_value=True)
    registry.process_heartbeat = AsyncMock(return_value=[{"process_id": "p1"}])
    running, stopped = await registry.get_workspace_heartbeat_statuses()
    assert running == {
        "workspace_id": str(WORKSPACE),
        "status": "running",
        "desktop_epoch": "desktop-epoch",
        "desktop_generation": 3,
        "desktop_session_tracked": True,
        "desktop": {"port": 6901},
        "processes": [{"process_id": "p1"}],
    }
    assert stopped["processes"] == []
    first, second = desktop.reconcile.await_args_list
    assert first.args == (WORKSPACE, desktop.session)
    assert first.kwargs == {
        "workspace_running": True,
        "liveness_probe": registry.desktop_live,
    }
    assert (second.args[1], second.kwargs["workspace_running"]) == (None, False)
    registry.process_heartbeat.assert_awaited_once()


async def test_vm_metrics_need_a_usage_reporting_runtime() -> None:
    registry = WorkspaceRegistry(runtime=FakeRuntime())
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "guest", "running"))
    with structlog.testing.capture_logs() as logs:
        assert await registry.get_vm_metrics() == {}
    assert logs == []  # not a failure of every sample
