"""Workspace sharing: how far an owner shares a workspace, what a member may do.

A workspace is private to the member who created it unless they share it with
every active member of its organization. Each sharing level includes the
levels below it. The runners app stores the level and authorizes every access
with it; the values live here so the contexts that check access (previews,
gateway, scheduled tasks, notifications) share one definition.
"""

from __future__ import annotations

import uuid
from typing import Protocol

from django.db import models


class WorkspaceSharing(models.TextChoices):
    """How far the owner shares a workspace with its organization's members."""

    PRIVATE = "private", "Private"
    #: Members see the workspace and open its web previews.
    PREVIEWS = "previews", "Previews"
    #: Members also work in it: chats, Git, desktop, terminal, files, apps.
    USE = "use", "Use"
    #: Members also manage it: start, stop, rename, resize, reset and delete.
    MANAGE = "manage", "Manage"


class WorkspaceAccess(models.TextChoices):
    """What one user may do in a workspace; each level includes the ones before.

    The owner alone shares the workspace, chooses its credentials and plugins
    (their own secrets) and captures images from it (images they own).
    """

    PREVIEWS = "previews", "Previews"
    USE = "use", "Use"
    MANAGE = "manage", "Manage"
    OWNER = "owner", "Owner"

    def allows(self, required: WorkspaceAccess) -> bool:
        """Whether this access includes *required*."""
        return _ORDER.index(self) >= _ORDER.index(required)


_ORDER = (
    WorkspaceAccess.PREVIEWS,
    WorkspaceAccess.USE,
    WorkspaceAccess.MANAGE,
    WorkspaceAccess.OWNER,
)
#: The sharing levels that grant members something, named like their access.
_SHARED_LEVELS = frozenset(
    {
        WorkspaceSharing.PREVIEWS.value,
        WorkspaceSharing.USE.value,
        WorkspaceSharing.MANAGE.value,
    }
)


def access_level(
    *, sharing: str, owner_id: object, user_id: object
) -> WorkspaceAccess | None:
    """Return what *user_id* may do in a workspace, or None for nothing.

    The caller has checked that the user is an active member of the
    workspace's organization.
    """
    if owner_id is not None and str(owner_id) == str(user_id):
        return WorkspaceAccess.OWNER
    if sharing not in _SHARED_LEVELS:
        return None
    return WorkspaceAccess(sharing)


def shared_with_members(sharing: str, required: WorkspaceAccess) -> bool:
    """Whether a workspace shared at *sharing* grants every member *required*."""
    level = access_level(sharing=sharing, owner_id=None, user_id=None)
    return level is not None and level.allows(required)


class WorkspaceAccessChecks(Protocol):
    """Whether a user may still reach a workspace at a given access."""

    def has_active_access(
        self,
        user_id: int,
        workspace_id: uuid.UUID,
        /,
        *,
        organization_id: uuid.UUID,
        access: WorkspaceAccess,
    ) -> bool:
        """Whether *user_id* is an active member with *access* to the workspace."""
        ...


def chat_recipient(*, starter_id: int | None, owner_id: int, sharing: str) -> int:
    """Return who hears about a chat: its starter while they may use it.

    Chats someone started in a workspace shared with them notify that member;
    every other chat, and theirs once the share no longer covers use, notifies
    the workspace owner.
    """
    if starter_id is None:
        return owner_id
    level = access_level(sharing=sharing, owner_id=owner_id, user_id=starter_id)
    if level is not None and level.allows(WorkspaceAccess.USE):
        return starter_id
    return owner_id
