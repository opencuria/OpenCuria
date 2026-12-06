"""Workspace lifecycle vocabulary: control-plane states and blocking operations.

The runners app owns the workspace lifecycle and decides every transition; the
values live here so contexts below it (Windows licensing counts running
workspaces) share one definition without importing the runners app.
"""

from __future__ import annotations

import uuid
from typing import Protocol

from django.db import models


class WorkspaceStatus(models.TextChoices):
    """Control-plane workspace state; separate from observed guest power state."""

    CREATING = "creating", "Creating"
    RUNNING = "running", "Running"
    STOPPED = "stopped", "Stopped"
    FAILED = "failed", "Failed"
    PENDING_DELETION = "pending_deletion", "Pending Deletion"
    DELETING = "deleting", "Deleting"
    DELETED = "deleted", "Deleted"
    DELETE_FAILED = "delete_failed", "Delete Failed"


class WorkspaceOperation(models.TextChoices):
    """Current blocking lifecycle operation running against a workspace."""

    CREATING = "creating", "Creating"
    STARTING = "starting", "Starting"
    STOPPING = "stopping", "Stopping"
    RESTARTING = "restarting", "Restarting"
    REMOVING = "removing", "Removing"
    CAPTURING_IMAGE = "capturing_image", "Capturing Image"
    RESETTING = "resetting", "Resetting"
    UPDATING = "updating", "Updating"
    SYNCHRONIZING_CREDENTIALS = "synchronizing_credentials", "Synchronizing credentials"


class LaunchFacts(Protocol):
    """A workspace's committed lifecycle facts, as the runners report them."""

    @property
    def status(self) -> str | None:
        """Control-plane status (``WorkspaceStatus`` value); None when gone."""
        ...

    @property
    def active_operation(self) -> str | None:
        """Blocking operation in flight (``WorkspaceOperation`` value)."""
        ...

    @property
    def runner_status(self) -> str | None:
        """Status of the workspace's runner."""
        ...

    @property
    def owner_is_active(self) -> bool:
        """Whether the owner is still an active member."""
        ...

    @property
    def current_task_id(self) -> uuid.UUID | None:
        """The task holding the lifecycle fence, if any."""
        ...


class WorkspaceLaunches(Protocol):
    """Starting a workspace on demand and recording activity in it."""

    def get_workspace_launch_state(self, workspace_id: uuid.UUID, /) -> LaunchFacts:
        """Return the workspace's lifecycle facts."""
        ...

    async def resume_workspace(self, workspace_id: uuid.UUID, /) -> object:
        """Start a stopped workspace."""
        ...

    async def touch_workspace_activity(self, workspace_id: uuid.UUID, /) -> None:
        """Record activity so the workspace does not auto-stop."""
        ...


class WorkspaceOwners(Protocol):
    """Whether a user may still use a workspace."""

    def is_active_workspace_owner(
        self, user_id: int, workspace_id: uuid.UUID, /, *, organization_id: uuid.UUID
    ) -> bool:
        """Whether *user_id* owns the workspace and is an active member."""
        ...
