"""Persisted permission requests and ``always`` grants.

``PermissionRequest`` stores ``session_id``/``workspace_id`` as plain UUIDs
plus ``organization_id`` for scoping, so the permission lifecycle stays
independent of the session tables. ``always`` approvals persist the approved
pattern in ``PermissionAllowlist`` (org + optional workspace scope).
"""

from __future__ import annotations

from django.db import models

from common.models import (
    blank_char,
    creation_timestamp,
    optional_timestamp,
    optional_uuid_reference,
    uuid_primary_key,
    uuid_reference,
)

#: Help text of the organization column (no FK, so permissions stay standalone).
_ORGANIZATION_HELP = "Owning organization (scoping, no FK to avoid cycles)."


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
    organization_id = uuid_reference(help_text=_ORGANIZATION_HELP)
    workspace_id = optional_uuid_reference(help_text="Workspace UUID.")
    session_id = uuid_reference(help_text="Harness session UUID.")
    message_id = optional_uuid_reference()
    call_id = blank_char(255)
    tool: models.CharField[str, str] = models.CharField(max_length=64)
    pattern: models.CharField[str, str] = models.CharField(
        max_length=1024,
        help_text="Action/pattern the user approves (path or command).",
    )
    title = blank_char(512)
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
    resolved_at = optional_timestamp()
    #: When the run that asked used the answer; an unused one survives a handover.
    consumed_at = optional_timestamp()

    class Meta:
        db_table = "harness_permission_request"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["session_id", "status", "created_at"],
                name="harness_perm_session_state_idx",
            ),
            # Every chat list asks for the few open requests among all history.
            models.Index(
                fields=["session_id"],
                name="harness_perm_pending_idx",
                condition=models.Q(status="pending"),
            ),
        ]

    def __str__(self) -> str:
        """Return the tool, pattern and status of the request."""
        return f"PermissionRequest({self.tool}:{self.pattern}={self.status})"


class PermissionAllowlist(models.Model):
    """Persisted ``always`` approvals: tool + pattern grants."""

    id = uuid_primary_key()
    organization_id = uuid_reference(help_text=_ORGANIZATION_HELP)
    workspace_id = optional_uuid_reference()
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
