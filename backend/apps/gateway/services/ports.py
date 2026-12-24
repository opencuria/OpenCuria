"""What the gateway needs from the runners and from a workspace.

Narrow ports instead of the whole runner service and workspace accessor:
the gateway depends only on the calls it makes, and tests substitute small
doubles. The runner service and ``WorkspaceAccessor`` satisfy them.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from operator import attrgetter
from typing import Protocol

from apps.harness.access.base import ExecResult, WorkspaceByteStream
from common.workspace_lifecycle import WorkspaceLaunches
from common.workspace_sharing import WorkspaceAccessChecks


class GuestCommands(Protocol):
    """Runs a command in the workspace and returns its buffered result."""

    def exec_wait(
        self,
        command: list[str],
        *,
        workdir: str = ...,
        timeout: float | None = None,
    ) -> Awaitable[ExecResult]:
        """Run *command*; the timeout is the runner-side deadline."""
        ...


class GatewayShell(GuestCommands, Protocol):
    """Probes listening ports and opens TCP streams (``WorkspaceBackendService``)."""

    def open_tcp(
        self, host: str, port: int, *, timeout: float | None = None
    ) -> Awaitable[WorkspaceByteStream]:
        """Open a byte stream to *host*:*port* inside the workspace."""
        ...


@dataclass(frozen=True)
class ProcessView:
    """A workspace process record as the gateway reads it."""

    id: uuid.UUID
    name: str
    kind: str
    status: str
    pid: int | None
    exit_code: int | None
    log_path: str


_PROCESS_FIELDS = attrgetter(
    "id", "name", "kind", "status", "pid", "exit_code", "log_path"
)


def process_view(record: object) -> ProcessView:
    """Copy the fields the gateway reads from a runner process record.

    Runner models stay inside the runners app; the record is read by name.
    """
    return ProcessView(*_PROCESS_FIELDS(record))


class WorkspaceProcesses(Protocol):
    """The workspace's background processes (records read by field name)."""

    async def list_processes(
        self,
        workspace_id: uuid.UUID,
        /,
        *,
        kinds: tuple[str, ...] | None = None,
        live: bool = True,
    ) -> Sequence[object]:
        """Return the workspace's process records."""
        ...

    async def get_process(
        self, workspace_id: uuid.UUID, id_or_name: uuid.UUID | str, /
    ) -> object:
        """Return one process record."""
        ...

    async def restart_process(
        self, workspace_id: uuid.UUID, id_or_name: uuid.UUID | str, /
    ) -> object:
        """Restart a process and return its record."""
        ...


class ProcessRunners(Protocol):
    """The runner services that list a workspace's processes."""

    @property
    def process_manager(self) -> WorkspaceProcesses:
        """Workspace processes."""
        ...


class GatewayProcesses(WorkspaceProcesses, Protocol):
    """The workspace's processes, with the read every request makes."""

    def stored_processes(
        self, workspace_id: uuid.UUID, /, *, kinds: tuple[str, ...]
    ) -> Sequence[object]:
        """Return the workspace's process records of *kinds* as stored (sync)."""
        ...


class GatewayRunners(Protocol):
    """The runner services the gateway calls."""

    @property
    def process_manager(self) -> GatewayProcesses:
        """Workspace processes."""
        ...

    @property
    def workspace_access(self) -> WorkspaceAccessChecks:
        """Workspace access checks."""
        ...

    @property
    def workspace_lifecycle(self) -> WorkspaceLaunches:
        """Workspace start and activity."""
        ...


#: Opens the gateway's shell into a workspace by id.
GatewayShellFactory = Callable[[str], Awaitable[GatewayShell]]
