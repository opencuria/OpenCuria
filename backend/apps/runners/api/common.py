"""Request scoping and error mapping shared by the runners REST routers."""

from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async
from django.http import HttpRequest

from apps.organizations.services import OrganizationService
from apps.runners.models.workspaces import Workspace
from apps.runners.services.composition import get_runner_service
from common.exceptions import NotFoundError


async def require_org_membership_async(request: HttpRequest, org_id: uuid.UUID) -> None:
    """Validate organization membership for async endpoints."""
    await sync_to_async(OrganizationService().require_membership)(request.user, org_id)


def get_owned_workspace(
    request: HttpRequest, org_id: uuid.UUID, workspace_id: uuid.UUID
) -> Workspace:
    """Return a workspace only when it belongs to the active org and owner."""
    try:
        return get_runner_service().workspace_access.get_workspace_for_user(
            workspace_id,
            user=request.user,
            organization_id=org_id,
        )
    except NotFoundError:
        raise NotFoundError("Workspace", str(workspace_id))


async def get_owned_workspace_async(
    request: HttpRequest,
    org_id: uuid.UUID,
    workspace_id: uuid.UUID,
) -> Workspace:
    """Async wrapper around the owner-scoped workspace lookup."""
    return await sync_to_async(get_owned_workspace)(request, org_id, workspace_id)
