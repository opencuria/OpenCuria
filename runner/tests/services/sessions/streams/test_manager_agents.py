"""Agent and MCP process ownership have identical managed stream constraints."""

from __future__ import annotations

import uuid

import pytest

from src.models import WorkspaceInfo
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.services.sessions.streams.stream_fixtures import (
    ManagedStreamRuntime,
    OwnerLeaseStore,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mcp", "agent"])
async def test_managed_stream_accepts_mcp_and_agent_leases(tmp_path, kind):
    workspace = uuid.UUID("00000000-0000-0000-0000-000000000001")
    runtime = ManagedStreamRuntime()
    info = WorkspaceInfo(workspace, "guest", "running")
    manager = StreamManager(
        WorkspaceTargets(lambda _: info, lambda _: runtime),
        state_dir=tmp_path,
        lease_store=OwnerLeaseStore(kind),
        epoch="epoch",
    )

    session = await manager.stream_start_process(
        workspace,
        "agent-stream",
        ["/opt/opencuria/runtimes/claude-agent/2.1.354/claude", "--version"],
        owner={"lease_id": "lease", "epoch": "epoch"},
    )

    assert session.owner == {"lease_id": "lease", "epoch": "epoch"}
    runtime.spawned.assert_awaited_once()
    await manager.stream_close("agent-stream")
