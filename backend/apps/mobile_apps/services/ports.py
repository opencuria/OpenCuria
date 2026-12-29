"""What the app services need from a workspace beyond the gateway's ports.

Narrow ports instead of the whole workspace accessor: the services depend
only on the calls they make, and tests substitute small doubles.
``WorkspaceAccessor`` and ``WorkspaceExportReader`` satisfy them.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Protocol

from apps.gateway.services.ports import GuestCommands
from apps.harness.access.file_types import FileContent
from apps.mobile_apps.services.export import ExportFiles


class BuildFiles(GuestCommands, Protocol):
    """Reads an Expo build out of the workspace (``WorkspaceExportReader``)."""

    def read_file(
        self, path: str, max_size: int | None = None
    ) -> Awaitable[FileContent]:
        """Transfer one file of the workspace."""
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
