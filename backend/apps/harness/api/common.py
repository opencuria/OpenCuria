"""Shared request helpers for the harness REST endpoints.

Endpoints resolve services through these functions at call time, so tests
can replace a service on this module.
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Status

from apps.organizations.services import OrganizationService
from apps.runners.services.composition import get_runner_service
from common.exceptions import NotFoundError


def runner_service():  # type: ignore[no-untyped-def]
    """Return the runners service (owner scoping lives there)."""
    return get_runner_service()


def resolve_harness_service():  # type: ignore[no-untyped-def]
    """Resolve persisted command submission for the API process."""
    from apps.harness.execution.service import get_harness_service

    return get_harness_service()


def scheduled_message_service():  # type: ignore[no-untyped-def]
    """Resolve the scheduled-message service (tests inject fakes)."""
    from apps.harness.scheduled_messages.service import ScheduledMessageService

    return ScheduledMessageService()


def non_empty(value: str) -> str | None:
    """Return the stripped string or None when blank (edit no-op)."""
    stripped = (value or "").strip()
    return stripped or None


def owned_workspace(request: HttpRequest, org_id: uuid.UUID, workspace_id: uuid.UUID):  # type: ignore[no-untyped-def]
    """Return a workspace only to its owner as an active member (404 otherwise)."""
    service = runner_service()
    try:
        return service.workspace_access.get_workspace_for_user(
            workspace_id,
            user=request.user,
            organization_id=org_id,
        )
    except NotFoundError:
        raise NotFoundError("Workspace", str(workspace_id))


def org_admin_denied(request: HttpRequest, org_id: uuid.UUID) -> Status[dict] | None:
    """Return a 403 response unless the user administers the organization.

    Organization-wide harness settings apply to every member's runs, so only
    admins may change them; members keep read access for their own runs.
    """
    organizations = OrganizationService()
    organizations.require_membership(request.user, org_id)
    if organizations.get_user_role(request.user, org_id) != "admin":
        return Status(403, {"detail": "Admin role required", "code": "forbidden"})
    return None
