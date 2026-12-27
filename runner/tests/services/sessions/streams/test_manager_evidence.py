"""What proves the end of a stream, and what is left when nothing does."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import structlog.testing

from src.models import WorkspaceInfo
from src.runtime.base import RuntimeStatus
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.services.sessions.streams.stream_fixtures import (
    ManagedStreamRuntime,
    OwnerLeaseStore,
)

WORKSPACE = uuid.UUID("00000000-0000-0000-0000-000000000001")
OWNER = {"lease_id": "lease", "epoch": "epoch"}


async def _managed_stream(tmp_path) -> tuple[StreamManager, ManagedStreamRuntime]:
    runtime = ManagedStreamRuntime()
    info = WorkspaceInfo(WORKSPACE, "guest", "running")
    manager = StreamManager(
        WorkspaceTargets(lambda _: info, lambda _: runtime),
        state_dir=tmp_path,
        lease_store=OwnerLeaseStore("mcp"),
        epoch="epoch",
    )
    await manager.stream_start_process(WORKSPACE, "c1", ["mcp"], owner=OWNER)
    return manager, runtime


async def test_failing_probes_are_logged_and_keep_the_stream_closing(tmp_path) -> None:
    """PY-runner-2: the probes log their failure; the outcome stays "no evidence"."""
    manager, runtime = await _managed_stream(tmp_path)
    runtime.close_managed_process = AsyncMock(side_effect=OSError("ssh refused"))
    runtime.get_workspace_status = AsyncMock(side_effect=OSError("libvirt down"))
    runtime.workspace_exists = AsyncMock(side_effect=OSError("libvirt down"))
    with structlog.testing.capture_logs() as logs:
        assert await manager.stream_close("c1") == {
            "connection_id": "c1",
            "closed": False,
        }
    assert [(e["event"], e["log_level"], e["exc_info"]) for e in logs] == [
        ("managed_stream_fence_failed", "warning", True),
        ("stream_instance_status_unknown", "debug", True),
        ("stream_instance_existence_unknown", "debug", True),
    ]
    row = await manager._intents().get("c1")
    assert row is not None
    assert row["state"] == "closing"
    assert await manager.confirm_workspace_ended(WORKSPACE, "guest") is False


async def test_explicit_absence_is_evidence_after_a_failing_status(tmp_path) -> None:
    manager, runtime = await _managed_stream(tmp_path)
    runtime.close_managed_process = AsyncMock(side_effect=OSError("ssh refused"))
    runtime.get_workspace_status = AsyncMock(side_effect=OSError("libvirt down"))
    runtime.workspace_exists = AsyncMock(return_value=False)
    assert (await manager.stream_close("c1"))["closed"] is True
    row = await manager._intents().get("c1")
    assert row is not None
    assert row["state"] == "closed"


async def test_a_stopped_old_incarnation_proves_the_end(tmp_path) -> None:
    manager, runtime = await _managed_stream(tmp_path)
    runtime.close_managed_process = AsyncMock(side_effect=OSError("ssh refused"))
    runtime.get_workspace_status = AsyncMock(
        return_value=RuntimeStatus("guest", "exited")
    )
    assert (await manager.stream_close("c1"))["closed"] is True


async def test_a_transport_that_does_not_close_keeps_the_stream_closing(
    tmp_path,
) -> None:
    manager, runtime = await _managed_stream(tmp_path)
    runtime.closed.side_effect = OSError("transport gone")
    assert (await manager.stream_close("c1"))["closed"] is False
    row = await manager._intents().get("c1")
    assert row is not None
    assert row["state"] == "closing"

    runtime.closed.side_effect = None
    assert (await manager.stream_close("c1"))["closed"] is True
    row = await manager._intents().get("c1")
    assert row is not None
    assert row["state"] == "closed"


async def test_a_stream_of_a_workspace_nobody_knows_is_not_signalled(tmp_path) -> None:
    """Another guest may have the old one's place: only evidence counts."""
    manager, runtime = await _managed_stream(tmp_path)

    def unknown(_: uuid.UUID) -> WorkspaceInfo:
        raise ValueError("Unknown workspace")

    manager._targets = WorkspaceTargets(unknown, lambda _: runtime)
    runtime.close_managed_process = AsyncMock()
    runtime.get_workspace_status = AsyncMock(
        return_value=RuntimeStatus("guest", "exited")
    )
    assert (await manager.stream_close("c1"))["closed"] is True
    runtime.close_managed_process.assert_not_awaited()


async def test_a_stopped_workspace_lets_go_of_its_streams(tmp_path) -> None:
    manager, runtime = await _managed_stream(tmp_path)
    runtime.process_detach = AsyncMock()
    runtime.get_workspace_status = AsyncMock(
        return_value=RuntimeStatus("guest", "exited")
    )
    assert await manager.confirm_workspace_ended(WORKSPACE, "guest") is True
    runtime.process_detach.assert_awaited_once()
    assert manager.find_stream("c1") is None
    row = await manager._intents().get("c1")
    assert row is not None
    assert row["state"] == "closed"


async def test_streams_that_cannot_be_let_go_stay_known(tmp_path) -> None:
    """The end of the workspace is confirmed again later, with the same streams."""
    manager, runtime = await _managed_stream(tmp_path)
    runtime.process_detach = AsyncMock(side_effect=[OSError("transport gone"), None])
    runtime.get_workspace_status = AsyncMock(
        return_value=RuntimeStatus("guest", "exited")
    )
    assert await manager.confirm_workspace_ended(WORKSPACE, "guest") is False
    assert manager.find_stream("c1") is not None
    assert await manager.confirm_workspace_ended(WORKSPACE, "guest") is True
    assert manager.find_stream("c1") is None


async def test_closing_a_workspace_counts_only_proven_ends(tmp_path) -> None:
    manager, runtime = await _managed_stream(tmp_path)
    runtime.closed.return_value = None
    assert await manager.close_workspace_streams(WORKSPACE, reason="stop") == 0
    runtime.closed.return_value = True
    assert await manager.close_workspace_streams(WORKSPACE, reason="stop") == 1


async def test_a_stop_leaves_every_stream_also_when_one_fails(tmp_path) -> None:
    manager, runtime = await _managed_stream(tmp_path)
    await manager.stream_start_process(WORKSPACE, "c2", ["mcp"], owner=OWNER)
    runtime.process_detach = AsyncMock(side_effect=[OSError("transport gone"), None])
    with structlog.testing.capture_logs() as logs:
        await manager.detach_all()
    assert runtime.process_detach.await_count == 2
    assert [e["event"] for e in logs] == ["stream_detach_failed", "streams_detached"]
    runtime.closed.assert_not_awaited()
    states = [row["state"] for row in await manager._intents().list_unfinished()]
    assert len(states) == 2
    assert "closing" not in states
