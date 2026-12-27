"""Capture admission: new work is refused, active calls drain, stale waits fail."""

from __future__ import annotations

import asyncio
import uuid

import pytest

from src.models import WorkspaceInfo
from src.services.capture_fence import CaptureFence
from src.services.workspace_registry import WorkspaceRegistry

WORKSPACE = uuid.UUID(int=51)
OTHER = uuid.UUID(int=52)


@pytest.fixture
def registry() -> WorkspaceRegistry:
    registry = WorkspaceRegistry()
    registry.register_new_workspace(WorkspaceInfo(WORKSPACE, "instance", "running"))
    return registry


async def test_cancel_capture_while_draining_releases_fence():
    fence = CaptureFence()
    ws = uuid.uuid4()
    async with fence.interaction(ws):

        async def capture():
            async with fence.capture(ws):
                await fence.drain(ws)
                pytest.fail("Must drain admission first")

        task = asyncio.create_task(capture())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with fence.interaction(ws):
        pass


async def test_second_capture_is_rejected_and_does_not_release_first():
    fence = CaptureFence()
    ws = uuid.uuid4()
    async with fence.capture(ws):
        with pytest.raises(RuntimeError, match="capturing image"):
            async with fence.capture(ws):
                pass
        with pytest.raises(RuntimeError, match="capturing image"):
            async with fence.interaction(ws):
                pass


async def test_calls_admitted_before_a_capture_may_continue_and_nest():
    fence = CaptureFence()
    async with fence.interaction(WORKSPACE), fence.capture(WORKSPACE):
        fence.check_available(WORKSPACE)
        async with fence.interaction(WORKSPACE):
            fence.check_available(WORKSPACE)
        # Another task is new work: refused while the capture runs.
        with pytest.raises(RuntimeError, match="capturing image"):
            await asyncio.create_task(_admit(fence, WORKSPACE))


async def _admit(fence: CaptureFence, workspace_id: uuid.UUID) -> None:
    async with fence.interaction(workspace_id):
        pass


async def test_a_capture_fences_only_its_own_workspace():
    fence = CaptureFence()
    async with fence.capture(WORKSPACE):
        await _admit(fence, OTHER)
        fence.check_available(OTHER)
        with pytest.raises(RuntimeError, match="capturing image"):
            fence.check_available(WORKSPACE)
    fence.check_available(WORKSPACE)


async def test_drain_waits_for_active_calls_of_the_captured_workspace_only():
    fence = CaptureFence()
    release = asyncio.Event()
    entered = asyncio.Event()

    async def call(workspace_id: uuid.UUID) -> None:
        async with fence.interaction(workspace_id):
            entered.set()
            await release.wait()

    other = asyncio.create_task(call(OTHER))
    await entered.wait()
    await asyncio.wait_for(fence.drain(WORKSPACE), 1)

    entered.clear()
    active = asyncio.create_task(call(WORKSPACE))
    await entered.wait()
    draining = asyncio.create_task(fence.drain(WORKSPACE))
    await asyncio.sleep(0)
    assert not draining.done()
    release.set()
    await asyncio.wait_for(draining, 1)
    await asyncio.gather(active, other)


async def test_admission_waits_for_a_running_lifecycle_and_rejects_stale_work(
    registry,
):
    fence = CaptureFence(registry)
    async with registry.lifecycle(WORKSPACE):
        queued = asyncio.create_task(_admit(fence, WORKSPACE))
        await asyncio.sleep(0)
        assert not queued.done()
    with pytest.raises(RuntimeError, match="lifecycle changed while waiting"):
        await asyncio.wait_for(queued, 1)
    await _admit(fence, WORKSPACE)


async def test_coordinated_callers_skip_the_boundary_they_already_hold(registry):
    """Inside the lifecycle it holds, only a coordinated caller is admitted at once."""
    fence = CaptureFence(registry)
    entered: list[bool] = []

    async def coordinated() -> None:
        async with fence.interaction(WORKSPACE, coordinated=True):
            fence.check_current(WORKSPACE)
            entered.append(True)

    async with registry.lifecycle(WORKSPACE):
        # Waiting for the boundary here would wait for this lifecycle forever.
        await asyncio.wait_for(coordinated(), 1)
        assert entered == [True]
        queued = asyncio.create_task(_admit(fence, WORKSPACE))
        await asyncio.sleep(0)
        assert not queued.done()
    with pytest.raises(RuntimeError, match="lifecycle changed while waiting"):
        await asyncio.wait_for(queued, 1)


async def test_a_lifecycle_cleanup_inside_admitted_work_is_not_stale(registry):
    """The task that runs the lifecycle may close its own admitted streams."""
    fence = CaptureFence(registry)
    async with (
        fence.interaction(WORKSPACE),
        registry.lifecycle(WORKSPACE),
        fence.interaction(WORKSPACE, coordinated=True),
    ):
        fence.check_current(WORKSPACE)
    # Once the task's admissions end, its next admission is judged afresh.
    async with fence.interaction(WORKSPACE):
        fence.check_current(WORKSPACE)
        async with registry.lifecycle(WORKSPACE):
            pass
        with pytest.raises(RuntimeError, match="lifecycle changed while waiting"):
            fence.check_current(WORKSPACE)


async def test_admitted_work_made_stale_by_a_lifecycle_is_rejected(registry):
    fence = CaptureFence(registry)
    async with fence.interaction(WORKSPACE):
        fence.check_current(WORKSPACE)
        async with registry.lifecycle(WORKSPACE):
            pass
        with pytest.raises(RuntimeError, match="lifecycle changed while waiting"):
            fence.check_current(WORKSPACE)
    # A new admission records a fresh mark.
    async with fence.interaction(WORKSPACE):
        fence.check_current(WORKSPACE)


async def test_work_stays_valid_through_an_operation_that_keeps_the_guest(registry):
    fence = CaptureFence(registry)
    async with fence.interaction(WORKSPACE):
        async with registry.lifecycle(WORKSPACE, keeps_guest=True):
            queued = asyncio.create_task(_admit(fence, WORKSPACE))
            await asyncio.sleep(0)
            assert not queued.done()
        fence.check_current(WORKSPACE)
    await asyncio.wait_for(queued, 1)


async def test_stale_work_on_a_removed_workspace_reports_it_missing(registry):
    fence = CaptureFence(registry)
    async with fence.interaction(WORKSPACE):
        async with registry.lifecycle(WORKSPACE):
            registry.evict(WORKSPACE)
        with pytest.raises(ValueError, match="not found"):
            fence.check_current(WORKSPACE)


async def test_without_a_registry_admission_never_goes_stale():
    fence = CaptureFence()
    async with fence.interaction(WORKSPACE):
        fence.check_current(WORKSPACE)
