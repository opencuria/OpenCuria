"""Workspace owner, organization and calling chat for in-process MCP calls."""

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
class ToolContext:
    """Identity and organization every workspace agent tool call runs with.

    ``session_id`` is the calling chat and ``mode`` its mode: tools never act
    on that chat's tree and never start or steer work in a looser mode.
    """

    user: User
    organization_id: uuid.UUID
    organization_name: str
    role: str
    workspace_id: uuid.UUID
    session_id: uuid.UUID | None = None
    mode: str = "build"

    @property
    def is_admin(self) -> bool:
        """Whether the user administers the workspace's organization."""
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
