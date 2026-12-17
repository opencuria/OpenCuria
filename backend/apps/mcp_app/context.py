"""Who calls the tools, and the organization one tool call acts in.

A :class:`Principal` is the caller: a user with the organizations they belong
to and, for workspace agents, the workspace, chat and mode they run in. Each
call acts in one organization with the user's role there: a
:class:`ToolContext`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from apps.accounts.models import User

from .errors import ToolError

#: Chat modes from loosest to strictest.
MODES = ("build", "plan")


class ContextError(Exception):
    """The workspace owner cannot act in the workspace's organization."""


@dataclass(frozen=True)
class OrganizationRole:
    """One organization of the caller and their role in it."""

    organization_id: uuid.UUID
    name: str
    slug: str
    role: str

    @property
    def is_admin(self) -> bool:
        """Whether the caller administers this organization."""
        return self.role == "admin"


@dataclass(frozen=True)
class ToolContext:
    """Identity and organization one tool call runs with.

    ``workspace_id`` is the workspace a workspace agent runs in (None for
    clients outside OpenCuria). ``session_id`` is the calling chat and
    ``mode`` its mode: tools never act on that chat's tree and never start or
    steer work in a looser mode.
    """

    user: User
    organization_id: uuid.UUID
    organization_name: str
    role: str
    workspace_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    mode: str = "build"

    @property
    def is_admin(self) -> bool:
        """Whether the user administers the call's organization."""
        return self.role == "admin"

    def require_admin(self, action: str) -> None:
        """Raise a ToolError unless the user is an organization admin."""
        if not self.is_admin:
            raise ToolError(
                f"Only organization admins can {action}. The user is a "
                f"'{self.role}' of '{self.organization_name}'."
            )

    def mode_for(self, requested: str | None) -> str:
        """Return the mode for new or steered work; never looser than ours.

        Without a request, work runs in the caller's mode.

        Raises:
            ToolError: If *requested* is looser than the caller's mode.
        """
        mode = requested or self.mode
        if MODES.index(mode) < MODES.index(self.mode):
            raise ToolError(
                f"This agent runs in {self.mode} mode and cannot start or "
                f"drive {mode}-mode work. Use mode '{self.mode}' or ask the "
                "user to do it."
            )
        return mode


@dataclass(frozen=True)
class Principal:
    """The caller of an MCP server and the organizations they may act in.

    Workspace agents act in their workspace's organization only, from their
    workspace, chat and mode. Clients outside OpenCuria (``workspace_id``
    None) act in every organization of the user, in build mode.
    ``credential`` names how the caller signed in, for logs only
    (``api_key:<id>`` or ``oauth_grant:<id>``).
    """

    user: User
    organizations: tuple[OrganizationRole, ...]
    workspace_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    mode: str = "build"
    credential: str = ""

    @property
    def is_admin_anywhere(self) -> bool:
        """Whether the user administers at least one of their organizations."""
        return any(organization.is_admin for organization in self.organizations)

    def context(self, organization: OrganizationRole) -> ToolContext:
        """Return the context of a call in *organization*."""
        return ToolContext(
            user=self.user,
            organization_id=organization.organization_id,
            organization_name=organization.name,
            role=organization.role,
            workspace_id=self.workspace_id,
            session_id=self.session_id,
            mode=self.mode,
        )
