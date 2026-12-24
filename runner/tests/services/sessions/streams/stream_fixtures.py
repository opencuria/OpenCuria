"""Stream transport doubles, owner leases and stream services built on them."""

from __future__ import annotations

import time
import uuid
from unittest.mock import AsyncMock

from typing_extensions import override

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle
from src.runtime.json_values import JsonObject
from src.runtime.managed_process import ProcessLaunch
from src.service import WorkspaceService
from tests.support.runtime import FakeRuntime


class FakeStreamRuntime(FakeRuntime):
    """Stream transport double: records launches and closes; streams are empty.

    With *connections* the guest opens TCP connections itself; otherwise its
    transport refuses them, as :class:`RuntimeBackend` does.
    """

    def __init__(self, *, connections: bool = False) -> None:
        self.connections = connections
        self.connected: list[tuple[str, str, int]] = []
        self.spawned: list[ProcessLaunch] = []
        self.closed: list[ProcessHandle] = []
        self.written: list[bytes] = []
        self.fail_spawn = False

    @override
    async def spawn_process(
        self, instance_id: str, launch: ProcessLaunch
    ) -> ProcessHandle:
        if self.fail_spawn:
            raise FileNotFoundError("python3 missing")
        self.spawned.append(launch)
        return ProcessHandle(instance_id=instance_id, handle=object())

    @override
    async def open_tcp(self, instance_id: str, host: str, port: int) -> ProcessHandle:
        if not self.connections:
            return await super().open_tcp(instance_id, host, port)
        self.connected.append((instance_id, host, port))
        return ProcessHandle(instance_id=instance_id, handle=object())

    @override
    async def process_read(
        self, handle: ProcessHandle, stream: str = "stdout", size: int = 65536
    ) -> bytes:
        return b""

    @override
    async def process_write(self, handle: ProcessHandle, data: bytes) -> None:
        self.written.append(bytes(data))

    @override
    async def process_write_eof(self, handle: ProcessHandle) -> None:
        return None

    @override
    async def process_wait(self, handle: ProcessHandle) -> int | None:
        return 0

    @override
    async def process_close(self, handle: ProcessHandle) -> bool | None:
        handle.closed = True
        self.closed.append(handle)
        return None

    @override
    async def workspace_exists(self, instance_id: str) -> bool:
        return True


def stream_service(
    runtime: FakeStreamRuntime | None = None,
) -> tuple[WorkspaceService, FakeStreamRuntime, uuid.UUID]:
    runtime = runtime or FakeStreamRuntime()
    service = WorkspaceService(runtime=runtime, settings=RunnerSettings())
    workspace_id = uuid.uuid4()
    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )
    return service, runtime, workspace_id


class ManagedStreamRuntime(FakeRuntime):
    """A runtime with managed processes: a fixed guest token, recorded spawns."""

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


class OwnerLeaseStore:
    """One owner lease of *kind* for workspace 1 on guest ``guest``."""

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
