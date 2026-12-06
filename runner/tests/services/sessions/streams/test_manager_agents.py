"""Agent and MCP process ownership have identical managed stream constraints."""

from __future__ import annotations

import time
import uuid
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle
from src.runtime.json_values import JsonObject
from src.runtime.managed_process import ProcessLaunch
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.support.runtime import FakeRuntime


class Runtime(FakeRuntime):
    def __init__(self) -> None:
        self.spawned = AsyncMock(return_value=ProcessHandle("guest", object()))
        self.closed = AsyncMock(return_value=True)

    @property
    @override
    def supports_managed_process(self) -> bool:
        return True

    @override
    async def probe_managed_token(self, instance_id: str) -> dict[str, str]:
        return {"boot_id": "boot", "init_starttime": "1"}

    @override
    async def spawn_process(
        self, instance_id: str, launch: ProcessLaunch
    ) -> ProcessHandle:
        return await self.spawned(instance_id, launch)

    @override
    async def close_managed_process(self, instance_id: str, control_path: str) -> bool:
        return True

    @override
    async def process_close(self, handle: ProcessHandle) -> bool | None:
        return await self.closed(handle)


class LeaseStore:
    def __init__(self, kind: str) -> None:
        self.lease: JsonObject = {
            "kind": kind,
            "epoch": "epoch",
            "expires_at": time.time() + 180,
            "state": "reserved",
            "workspace_id": "00000000-0000-0000-0000-000000000001",
            "instance_id": "guest",
        }

    async def get(self, lease_id: str) -> JsonObject:
        return dict(self.lease)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["mcp", "agent"])
async def test_managed_stream_accepts_mcp_and_agent_leases(tmp_path, kind):
    workspace = uuid.UUID("00000000-0000-0000-0000-000000000001")
    runtime = Runtime()
    info = WorkspaceInfo(workspace, "guest", "running")
    manager = StreamManager(
        WorkspaceTargets(lambda _: info, lambda _: runtime),
        state_dir=tmp_path,
        lease_store=LeaseStore(kind),
        epoch="epoch",
    )

    session = await manager.stream_start_process(
        workspace,
        "agent-stream",
        ["/opt/opencuria/runtimes/claude-agent/2.1.321/claude", "--version"],
        owner={"lease_id": "lease", "epoch": "epoch"},
    )

    assert session.owner == {"lease_id": "lease", "epoch": "epoch"}
    runtime.spawned.assert_awaited_once()
    await manager.close_all_streams()
