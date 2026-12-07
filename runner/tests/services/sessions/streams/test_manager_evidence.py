"""Failing fence, status and existence probes are logged and prove nothing."""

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
