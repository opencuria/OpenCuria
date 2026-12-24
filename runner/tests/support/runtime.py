"""Runtime fakes: the runtime contract with every unfaked operation failing."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterable, Callable
from typing import NoReturn

from typing_extensions import override

from src.models import WorkspaceInfo
from src.runtime.base import (
    GuestCommand,
    PtyHandle,
    PtyLaunch,
    RuntimeBackend,
    RuntimeStatus,
    RuntimeWorkspaceInfo,
    WorkspaceConfig,
)


def _unexpected(operation: str) -> NoReturn:
    raise AssertionError(f"Unexpected runtime call: {operation}")


class FakeRuntime(RuntimeBackend):
    """A runtime for tests: operations a fake does not override fail the test."""

    @override
    async def create_workspace(self, config: WorkspaceConfig) -> str:
        _unexpected("create_workspace")

    @override
    async def stop_workspace(self, instance_id: str) -> None:
        _unexpected("stop_workspace")

    @override
    async def start_workspace(self, instance_id: str) -> None:
        _unexpected("start_workspace")

    @override
    async def remove_workspace(self, instance_id: str) -> None:
        _unexpected("remove_workspace")

    @override
    async def workspace_exists(self, instance_id: str) -> bool:
        _unexpected("workspace_exists")

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        _unexpected("get_workspace_status")

    @override
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        _unexpected("list_workspaces")

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        _unexpected(f"run {command.argv!r}")

    @override
    async def put_archive(
        self, instance_id: str, path: str, data: bytes | AsyncIterable[bytes]
    ) -> None:
        if not isinstance(data, bytes):
            data = b"".join([block async for block in data])
        await self._extract_archive(instance_id, path, data)

    async def _extract_archive(self, instance_id: str, path: str, data: bytes) -> None:
        """Take one complete uploaded archive."""
        _unexpected("put_archive")

    @override
    async def exec_pty(
        self, instance_id: str, launch: PtyLaunch | None = None
    ) -> PtyHandle:
        _unexpected("exec_pty")

    @override
    async def pty_read(self, handle: PtyHandle, size: int = 4096) -> bytes:
        _unexpected("pty_read")

    @override
    async def pty_write(self, handle: PtyHandle, data: bytes) -> None:
        _unexpected("pty_write")

    @override
    async def pty_resize(self, handle: PtyHandle, cols: int, rows: int) -> None:
        _unexpected("pty_resize")

    @override
    async def pty_close(self, handle: PtyHandle) -> None:
        _unexpected("pty_close")


def running(instance_id: str = "instance") -> Callable[[uuid.UUID], WorkspaceInfo]:
    """Return a workspace lookup that reports a running guest *instance_id*."""
    return lambda workspace_id: WorkspaceInfo(workspace_id, instance_id, "running")


def runtime_of(runtime: RuntimeBackend) -> Callable[[uuid.UUID], RuntimeBackend]:
    """Return a runtime lookup that serves *runtime* for every workspace."""
    return lambda _workspace_id: runtime


def no_workspace(workspace_id: uuid.UUID) -> WorkspaceInfo:
    """Workspace lookup for services whose tested path never needs one."""
    _unexpected(f"workspace lookup {workspace_id}")


def no_runtime(workspace_id: uuid.UUID) -> RuntimeBackend:
    """Runtime lookup for services whose tested path never needs one."""
    _unexpected(f"runtime lookup {workspace_id}")


def runtime_with(**capabilities: object) -> FakeRuntime:
    """Return a FakeRuntime that also has the given capability attributes.

    Runtime capabilities are runtime-checkable protocols, so the double has
    exactly the capabilities a test names (usually ``AsyncMock`` methods).
    """
    runtime = FakeRuntime()
    add_capabilities(runtime, **capabilities)
    return runtime


def add_capabilities(runtime: RuntimeBackend, **capabilities: object) -> None:
    """Give *runtime* the named capability attributes (see :func:`runtime_with`)."""
    for name, value in capabilities.items():
        setattr(runtime, name, value)
