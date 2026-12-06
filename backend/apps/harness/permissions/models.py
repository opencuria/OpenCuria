"""Persisted permission requests and ``always`` grants.

``PermissionRequest`` stores ``session_id``/``workspace_id`` as plain UUIDs
plus ``organization_id`` for scoping, so the permission lifecycle stays
independent of the session tables. ``always`` approvals persist the approved
pattern in ``PermissionAllowlist`` (org + optional workspace scope).
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.db import models

from common.models import creation_timestamp, uuid_primary_key

if TYPE_CHECKING:
    from datetime import datetime


class PermissionRequestStatus(models.TextChoices):
    """Lifecycle states of a permission request."""

    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


class PermissionRemember(models.TextChoices):
    """How the resolution should be remembered."""

    ONCE = "once", "Once"
    ALWAYS = "always", "Always"


class PermissionRequest(models.Model):
    """A tool invocation waiting for (or resolved by) user approval."""

    id = uuid_primary_key()
    organization_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        help_text="Owning organization (scoping, no FK to avoid cycles).",
    )
    workspace_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(
            null=True,
            blank=True,
            help_text="Workspace UUID.",
        )
    )
    session_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        help_text="Harness session UUID.",
    )
    message_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = models.UUIDField(
        null=True, blank=True
    )
    call_id: models.CharField[str, str] = models.CharField(
        max_length=255, blank=True, default=""
    )
    tool: models.CharField[str, str] = models.CharField(max_length=64)
    pattern: models.CharField[str, str] = models.CharField(
        max_length=1024,
        help_text="Action/pattern the user approves (path or command).",
    )
    title: models.CharField[str, str] = models.CharField(
        max_length=512, blank=True, default=""
    )
    status: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=PermissionRequestStatus.choices,
        default=PermissionRequestStatus.PENDING,
    )
    remember: models.CharField[str, str] = models.CharField(
        max_length=16,
        choices=PermissionRemember.choices,
        default=PermissionRemember.ONCE,
    )
    created_at = creation_timestamp()
    resolved_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )

    class Meta:
        db_table = "harness_permission_request"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["session_id", "status", "created_at"],
                name="harness_perm_session_state_idx",
            ),
        ]

    def __str__(self) -> str:
        """Return the tool, pattern and status of the request."""
        return f"PermissionRequest({self.tool}:{self.pattern}={self.status})"


class PermissionAllowlist(models.Model):
    """Persisted ``always`` approvals: tool + pattern grants."""

    id = uuid_primary_key()
    organization_id: models.UUIDField[uuid.UUID, uuid.UUID] = models.UUIDField(
        help_text="Owning organization (scoping, no FK to avoid cycles).",
    )
    workspace_id: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    tool: models.CharField[str, str] = models.CharField(max_length=64)
    pattern: models.CharField[str, str] = models.CharField(max_length=1024)
    created_at = creation_timestamp()

    class Meta:
        db_table = "harness_permission_allowlist"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization_id", "workspace_id", "tool", "pattern"],
                name="uniq_allowlist_scope_tool_pattern",
            )
        ]

    def __str__(self) -> str:
        """Return the tool and pattern of the grant."""
        return f"Allowlist({self.tool}:{self.pattern})"
