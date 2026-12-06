"""What the app services need from the runners and from a workspace.

Narrow ports instead of the whole runner service and workspace accessor:
the services depend only on the calls they make, and tests substitute
small doubles. The runner service and ``WorkspaceAccessor`` satisfy them.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from operator import attrgetter
from typing import Protocol

from apps.harness.access.base import ExecResult, WorkspaceByteStream
from apps.harness.access.file_types import FileContent
from apps.mobile_apps.services.export import ExportFiles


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


class BuildFiles(GuestCommands, Protocol):
    """Reads an Expo build out of the workspace (``WorkspaceExportReader``)."""

    def read_file(
        self, path: str, max_size: int | None = None
    ) -> Awaitable[FileContent]:
        """Transfer one file of the workspace."""
        ...


class GatewayShell(GuestCommands, Protocol):
    """Probes listening ports and opens TCP streams (``AppBackendService``)."""

    def open_tcp(
        self, host: str, port: int, *, timeout: float | None = None
    ) -> Awaitable[WorkspaceByteStream]:
        """Open a byte stream to *host*:*port* inside the workspace."""
        ...


class LaunchState(Protocol):
    """A workspace's lifecycle state as the gateway reads it."""

    @property
    def status(self) -> str | None:
        """Lifecycle status (``WorkspaceStatus`` value); None when gone."""
        ...

    @property
    def active_operation(self) -> str | None:
        """Lifecycle operation in flight, if any."""
        ...

    @property
    def runner_status(self) -> str | None:
        """Status of the workspace's runner."""
        ...


class WorkspaceOwners(Protocol):
    """Who may use a workspace."""

    def is_active_workspace_owner(
        self, user_id: int, workspace_id: uuid.UUID, /, *, organization_id: uuid.UUID
    ) -> bool:
        """Whether *user_id* owns the workspace and is an active member."""
        ...


class WorkspaceLaunches(Protocol):
    """Starting a workspace on demand and counting gateway traffic as activity."""

    def get_workspace_launch_state(self, workspace_id: uuid.UUID, /) -> LaunchState:
        """Return the workspace's lifecycle state."""
        ...

    async def resume_workspace(self, workspace_id: uuid.UUID, /) -> object:
        """Start a stopped workspace."""
        ...

    async def touch_workspace_activity(self, workspace_id: uuid.UUID, /) -> None:
        """Record activity so the workspace does not auto-stop."""
        ...


class WorkspaceAvailability(Protocol):
    """Whether a workspace can serve now (no other operation owns it)."""

    def is_workspace_available(self, workspace_id: uuid.UUID, /) -> bool:
        """Whether the workspace is free for traffic."""
        ...


@dataclass(frozen=True)
class ProcessView:
    """A workspace process record as the app services read it."""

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
    """Copy the fields the app services read from a runner process record.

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


class GatewayRunners(ProcessRunners, Protocol):
    """The runner services the app backend gateway calls."""

    @property
    def workspace_access(self) -> WorkspaceOwners:
        """Workspace ownership checks."""
        ...

    @property
    def workspace_lifecycle(self) -> WorkspaceLaunches:
        """Workspace start and activity."""
        ...

    @property
    def ownership(self) -> WorkspaceAvailability:
        """Workspace operation ownership."""
        ...


class ExportSource(Protocol):
    """Collects an Expo build from a workspace (``WorkspaceExportReader``)."""

    async def read(
        self, workspace_id: uuid.UUID, project_path: str, output_dir: str = "dist"
    ) -> tuple[ExportFiles, bytes | None]:
        """Return the build and the raw package.json of *project_path*."""
        ...


#: Opens the build files of a workspace by id.
BuildFilesFactory = Callable[[str], Awaitable[BuildFiles]]
#: Opens the gateway's shell into a workspace by id.
GatewayShellFactory = Callable[[str], Awaitable[GatewayShell]]
