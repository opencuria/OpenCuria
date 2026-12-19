"""Website logins attached to a workspace, for the harness's ``browser_login``.

Workspaces own their credential attachments: this service loads the
workspace (owner and organization) and lets the credentials context check
and list its website logins, so the harness never reads workspace
persistence itself.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from apps.credentials.models import Credential
from apps.credentials.services.credentials import CredentialSvc
from apps.runners.repositories.workspaces import WorkspaceRepository
from common.exceptions import NotFoundError


@dataclass(frozen=True)
class WorkspaceLogins:
    """A workspace's name and the website logins its owner may use there."""

    workspace_name: str
    logins: list[Credential]


class WorkspaceLoginService:
    """Read the website logins attached to a workspace."""

    def __init__(self, *, workspaces: type[WorkspaceRepository] | None = None) -> None:
        """Inject the workspace repository."""
        self.workspaces = workspaces or WorkspaceRepository

    def logins(self, workspace_id: uuid.UUID) -> WorkspaceLogins:
        """Return the workspace's usable website logins, oldest first.

        Raises:
            NotFoundError: The workspace does not exist.
            ConflictError: An attachment is outside the owner's credentials.
        """
        workspace = self.workspaces.get_by_id(workspace_id)
        if workspace is None:
            raise NotFoundError("Workspace", str(workspace_id))
        return WorkspaceLogins(
            workspace_name=workspace.name,
            logins=CredentialSvc().workspace_website_logins(workspace),
        )

    def has_logins(self, workspace_id: uuid.UUID) -> bool:
        """Whether any website login is attached to the workspace."""
        try:
            return bool(self.logins(workspace_id).logins)
        except NotFoundError:
            return False
