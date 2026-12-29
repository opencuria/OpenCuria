"""Authorize workspace access: the owner's, and what sharing grants members.

A workspace is private to the member who created it until they share it with
the active members of its organization (``common.workspace_sharing``). Every
caller names the access it needs; anything less looks like a missing
workspace, so nobody learns of workspaces they may not reach.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from apps.organizations.services.organizations import OrganizationService
from apps.runners.exceptions import WorkspaceNotFoundError
from common.workspace_sharing import WorkspaceAccess, access_level

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.organizations.models import Membership
    from apps.runners.models.workspaces import Workspace
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.domains.runner_lifecycle import RunnerLifecycleService


def workspace_access_of(workspace: Workspace, user_id: int) -> WorkspaceAccess | None:
    """Return what an active member of the workspace's org may do in it."""
    return access_level(
        sharing=workspace.sharing, owner_id=workspace.created_by_id, user_id=user_id
    )


def workspace_allows(
    workspace: Workspace, user_id: int, access: WorkspaceAccess
) -> bool:
    """Whether an active member of the workspace's org may reach it with *access*."""
    level = workspace_access_of(workspace, user_id)
    return level is not None and level.allows(access)


class WorkspaceAccessService:
    """Workspace authorization rules with explicitly supplied collaborators."""

    def __init__(
        self,
        *,
        workspaces: type[WorkspaceRepository],
        runner_lifecycle: RunnerLifecycleService,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.workspaces = workspaces
        self.runner_lifecycle = runner_lifecycle

    def get_workspace_for_user(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        access: WorkspaceAccess,
    ) -> Workspace:
        """Return a workspace the active member may reach with *access*.

        This is the single access rule of REST, desktop, files, Git, processes
        and previews. Authorization is independent of runner availability.

        Raises:
            WorkspaceNotFoundError: For other organizations' workspaces and
                for workspaces the user may not reach with *access*.
        """
        membership = OrganizationService().get_active_membership(
            user.id, organization_id
        )
        if membership is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        workspace = self.runner_lifecycle.get_workspace(workspace_id)
        if workspace.organization_id != organization_id:
            raise WorkspaceNotFoundError(str(workspace_id))
        level = workspace_access_of(workspace, user.id)
        if level is None or not level.allows(access):
            raise WorkspaceNotFoundError(str(workspace_id))
        return workspace

    def user_access(
        self, user_id: int | str, workspace_id: str
    ) -> WorkspaceAccess | None:
        """Return the access of an active member of the workspace's org, else None."""
        found = self._workspace_membership(user_id, workspace_id)
        if found is None:
            return None
        workspace, membership = found
        return workspace_access_of(workspace, membership.user_id)

    def can_user_access_workspace(
        self, user_id: int | str, workspace_id: str, *, access: WorkspaceAccess
    ) -> bool:
        """Return whether an active member of the org may reach it with *access*."""
        level = self.user_access(user_id, workspace_id)
        return level is not None and level.allows(access)

    def has_active_access(
        self,
        user_id: int,
        workspace_id: uuid.UUID,
        /,
        *,
        organization_id: uuid.UUID,
        access: WorkspaceAccess,
    ) -> bool:
        """Return whether an active member of the org still has *access*.

        Unattended work, gateways and signed links re-check this before each
        step, so revoking a share or a membership takes effect at once.
        """
        facts = self.workspaces.sharing_facts(
            workspace_id, organization_id=organization_id, member_id=user_id
        )
        if facts is None:
            return False
        owner_id, sharing = facts
        level = access_level(sharing=sharing, owner_id=owner_id, user_id=user_id)
        return level is not None and level.allows(access)

    def reachable_workspace_ids(
        self, user_id: int, *, organization_id: uuid.UUID, access: WorkspaceAccess
    ) -> list[uuid.UUID]:
        """Return the workspaces of the org an active member may reach with *access*.

        The caller checks the membership.
        """
        return [
            workspace_id
            for workspace_id, owner_id, sharing in self.workspaces.list_sharing_facts(
                organization_id
            )
            if (
                level := access_level(
                    sharing=sharing, owner_id=owner_id, user_id=user_id
                )
            )
            is not None
            and level.allows(access)
        ]

    def resolve_desktop_viewer(
        self, user_id: int | str, workspace_id: str
    ) -> tuple[User, uuid.UUID]:
        """Return the viewer user and organization a desktop tunnel renews for.

        Raises WorkspaceNotFoundError when the workspace is gone, the user is
        no longer a member of its organization or may no longer use it.
        """
        found = self._workspace_membership(user_id, workspace_id)
        if found is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        workspace, membership = found
        level = workspace_access_of(workspace, membership.user_id)
        if level is None or not level.allows(WorkspaceAccess.USE):
            raise WorkspaceNotFoundError(str(workspace_id))
        return membership.user, workspace.organization_id

    def _workspace_membership(
        self, user_id: int | str, workspace_id: str
    ) -> tuple[Workspace, Membership] | None:
        """Return the workspace and the active user's membership in its org.

        Long-lived sockets and desktop cookies re-check this on every use, so
        deactivating a user or revoking a share ends their live access too.
        """
        try:
            workspace_uuid = uuid.UUID(str(workspace_id))
            member_id = int(user_id)
        except (TypeError, ValueError):
            return None
        workspace = self.workspaces.get_by_id(workspace_uuid)
        if workspace is None:
            return None
        membership = OrganizationService().get_active_membership(
            member_id, workspace.organization_id
        )
        if membership is None:
            return None
        return workspace, membership
