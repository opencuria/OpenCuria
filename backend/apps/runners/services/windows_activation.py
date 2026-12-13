"""Windows licensing of runner workspaces.

Licensing admission reads a workspace through its ``LicensedWorkspace`` port;
:class:`LicensedWorkspaceView` adapts the runners model to it. Secret Windows
activation input is, like credentials, added only to the in-flight delivery
and resolved again for every redelivery; ``OperationRepository.prepare``
never persists it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.repositories.lifecycle import WINDOWS_ACTIVATION_KEY

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Workspace


@dataclass(frozen=True)
class LicensedWorkspaceView:
    """A workspace as Windows licensing admission reads it."""

    workspace: Workspace

    @property
    def id(self) -> uuid.UUID:
        """The workspace id (the license row's key)."""
        return self.workspace.id

    @property
    def runner(self) -> Runner:
        """The runner whose organization licenses the workspace."""
        return self.workspace.runner

    @property
    def created_by_id(self) -> int | None:
        """The owner, whose user license the per-user mode checks."""
        return self.workspace.created_by_id

    @property
    def status(self) -> str:
        """The lifecycle status."""
        return self.workspace.status

    @property
    def guest_os(self) -> str:
        """The guest OS of the workspace image (raises without an image)."""
        return self.workspace.guest_os


def windows_activation_payload(workspace: Workspace) -> dict[str, dict[str, str]]:
    """Return ``{"windows_activation": ...}`` for Windows guests, else nothing."""
    activation = WindowsLicenseAdmission().activation_payload(
        LicensedWorkspaceView(workspace)
    )
    return {} if activation is None else {WINDOWS_ACTIVATION_KEY: activation}
