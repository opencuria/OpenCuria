"""Request scoping and error mapping shared by the runners REST routers."""

from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Status

from apps.organizations.services import OrganizationService
from common.exceptions import ConflictError, NotFoundError, ServiceError
from common.schemas import ErrorOut

from ..exceptions import RunnerOfflineError, RunnerTimeoutError, WorkspaceStateError
from ..models.workspaces import Workspace
from ..services import get_runner_service


def error_status(status: int, exc: ServiceError) -> Status[ErrorOut]:
    """Return a service error as ``ErrorOut`` with the given HTTP status."""
    return Status(
        status,
        ErrorOut(detail=exc.message, code=exc.code, gaps=getattr(exc, "gaps", None)),
    )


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


def git_error_to_response(exc: Exception) -> Status[ErrorOut]:
    """Map runner RPC errors of Git, editor and voice calls to ``ErrorOut``."""
    if isinstance(exc, NotFoundError):
        return Status(404, ErrorOut(detail=exc.message, code=exc.code))
    if isinstance(exc, RunnerTimeoutError):
        return Status(504, ErrorOut(detail=exc.message, code="runner_timeout"))
    if isinstance(exc, RunnerOfflineError):
        return Status(409, ErrorOut(detail=str(exc), code="runner_offline"))
    if isinstance(exc, WorkspaceStateError):
        return Status(409, ErrorOut(detail=str(exc), code="workspace_conflict"))
    if isinstance(exc, ConflictError):
        return Status(409, ErrorOut(detail=exc.message, code=exc.code))
    if isinstance(exc, ValueError):
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    if isinstance(exc, RuntimeError):
        message = str(exc)
        lowered = message.lower()
        if any(marker in lowered for marker in ("timed out", "timeout")):
            return Status(504, ErrorOut(detail=message, code="runner_timeout"))
        return Status(502, ErrorOut(detail=message, code="runner_call_failed"))
    return Status(502, ErrorOut(detail=str(exc), code="runner_call_failed"))
