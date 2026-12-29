"""Request scoping and error mapping shared by the runners REST routers."""

from __future__ import annotations

import uuid
from typing import TypeVar

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Status

from apps.accounts.api_auth import authenticated_user
from apps.organizations.services.organizations import OrganizationService
from apps.runners.models.workspaces import Workspace
from apps.runners.services.composition import get_runner_service
from common.api_errors import error_status
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
)
from common.schemas import ErrorOut
from common.workspace_sharing import WorkspaceAccess

Body = TypeVar("Body")
#: A runners answer: the body, a service error or the missing API key scope.
Answer = Status[Body] | Status[ErrorOut] | Status[dict[str, str]]
#: Like ``Answer``, with a 200 body returned as is (the route's response
#: schema serializes it).
RawAnswer = Body | Status[ErrorOut] | Status[dict[str, str]]


#: The service errors routers answer with a status; each route catches its own.
RoutedError = AuthenticationError | NotFoundError | ConflictError
#: HTTP status of each routed error type (types are disjoint).
_ERROR_STATUS: tuple[tuple[type[ServiceError], int], ...] = (
    (AuthenticationError, 403),
    (NotFoundError, 404),
    (ConflictError, 409),
)


def service_error(exc: RoutedError) -> Status[ErrorOut]:
    """Answer a refused caller with 403, a missing resource with 404, a conflict 409."""
    status = next(code for kind, code in _ERROR_STATUS if isinstance(exc, kind))
    return error_status(status, exc)


def validation_error(exc: ValueError) -> Status[ErrorOut]:
    """Answer input a service refused with 400 and the refusal's message."""
    return Status(400, ErrorOut(detail=str(exc), code="validation_error"))


async def require_org_membership_async(request: HttpRequest, org_id: uuid.UUID) -> None:
    """Validate organization membership for async endpoints."""
    await sync_to_async(OrganizationService().require_membership)(
        authenticated_user(request), org_id
    )


def get_workspace_with(
    request: HttpRequest,
    org_id: uuid.UUID,
    workspace_id: uuid.UUID,
    access: WorkspaceAccess,
) -> Workspace:
    """Return a workspace of the active org the caller may reach with *access*."""
    try:
        return get_runner_service().workspace_access.get_workspace_for_user(
            workspace_id,
            user=authenticated_user(request),
            organization_id=org_id,
            access=access,
        )
    except NotFoundError:
        raise NotFoundError("Workspace", str(workspace_id)) from None


async def get_workspace_with_async(
    request: HttpRequest,
    org_id: uuid.UUID,
    workspace_id: uuid.UUID,
    access: WorkspaceAccess,
) -> Workspace:
    """Async wrapper around the access-scoped workspace lookup."""
    return await sync_to_async(get_workspace_with)(
        request, org_id, workspace_id, access
    )
