"""Workspace lifecycle vocabulary: control-plane states and blocking operations.

The runners app owns the workspace lifecycle and decides every transition; the
values live here so contexts below it (Windows licensing counts running
workspaces) share one definition without importing the runners app.
"""

from __future__ import annotations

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
