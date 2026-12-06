"""Run-local execution environment without mutating a shared workspace accessor."""

from __future__ import annotations

from typing import Any, Unpack

from typing_extensions import override

from . import file_types
from .base import (
    ExecResult,
    OpenProcessOptions,
    ProcessScope,
    WorkspaceAccessor,
    WorkspaceByteStream,
)
from .guest import HARNESS_WORKSPACE_ROOT, guest_of


class ExecutionEnvironmentAccessor(WorkspaceAccessor):
    """Delegate workspace access, adding defaults only to agent execution paths.

    MCP servers receive their declared environments via the original accessor.
    Isolated helper processes must retain their strictly empty environment.
    Caller-provided values override defaults, e.g. for an explicit Xvfb display.
    """

    def __init__(
        self, accessor: WorkspaceAccessor, environment: dict[str, str]
    ) -> None:
        super().__init__(accessor.workspace_id)
        self.guest = guest_of(accessor)
        self._accessor = accessor
        self._environment = dict(environment)

    def _with_binding(self, env: dict[str, str] | None) -> dict[str, str]:
        return {**self._environment, **(env or {})}

    @override
    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = HARNESS_WORKSPACE_ROOT,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        """Supply the binding to ordinary shell commands."""
        return await self._accessor.exec_wait(
            command, workdir=workdir, env=self._with_binding(env), timeout=timeout
        )

    @override
    async def process_start(
        self,
        command: str,
        workdir: str = HARNESS_WORKSPACE_ROOT,
        env: dict[str, str] | None = None,
        name: str = "",
        **scope: Unpack[ProcessScope],
    ) -> dict[str, Any]:
        """Persist the binding with background processes for subsequent restarts."""
        return await self._accessor.process_start(
            command, workdir=workdir, env=self._with_binding(env), name=name, **scope
        )

    @override
    async def open_process(
        self,
        command: list[str],
        workdir: str = HARNESS_WORKSPACE_ROOT,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        **options: Unpack[OpenProcessOptions],
    ) -> WorkspaceByteStream:
        """Set the environment before launching Codex/Claude and their shells."""
        environment = dict(env or {})
        if options.get("process_profile") != "helper" and (
            "CODEX_HOME" in environment or "CLAUDE_CONFIG_DIR" in environment
        ):
            environment = {**self._environment, **environment}
        return await self._accessor.open_process(
            command, workdir, environment, timeout=timeout, **options
        )

    # -- plain delegation ------------------------------------------------------

    @override
    async def read_file(
        self, path: str, max_size: int | None = None
    ) -> file_types.FileContent:
        """Read through the wrapped accessor."""
        return await self._accessor.read_file(path, max_size)

    @override
    async def read_file_no_follow(
        self, path: str, max_size: int | None = None
    ) -> file_types.FileContent:
        """Read without following symlinks through the wrapped accessor."""
        return await self._accessor.read_file_no_follow(path, max_size)

    @override
    async def write_file(self, path: str, content: bytes, mode: int = 0o644) -> None:
        """Write through the wrapped accessor."""
        await self._accessor.write_file(path, content, mode)

    @override
    async def list_dir(self, path: str) -> list[file_types.DirEntry]:
        """List through the wrapped accessor."""
        return await self._accessor.list_dir(path)

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Run a desktop action through the wrapped accessor."""
        return await self._accessor.desktop_action(action, args, timeout)

    @override
    async def process_list(
        self, *, session_id: str | None = None
    ) -> list[dict[str, Any]]:
        """List processes through the wrapped accessor."""
        return await self._accessor.process_list(session_id=session_id)

    @override
    async def process_get(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Return a process through the wrapped accessor."""
        return await self._accessor.process_get(process_id, session_id=session_id)

    @override
    async def process_stop(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Stop a process through the wrapped accessor."""
        return await self._accessor.process_stop(process_id, session_id=session_id)

    @override
    async def process_restart(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Restart a process through the wrapped accessor."""
        return await self._accessor.process_restart(process_id, session_id=session_id)

    @override
    async def process_delete(self, process_id: str) -> dict[str, Any]:
        """Delete a process through the wrapped accessor."""
        return await self._accessor.process_delete(process_id)

    @override
    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        """Provision a runtime artifact through the wrapped accessor."""
        return await self._accessor.ensure_runtime_artifact(artifact_id, version)

    @override
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        """Open a workspace TCP stream through the wrapped accessor."""
        return await self._accessor.open_tcp(
            host, port, tls=tls, server_hostname=server_hostname, timeout=timeout
        )
