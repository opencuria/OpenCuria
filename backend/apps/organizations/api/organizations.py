"""
REST API endpoints for organizations.

All endpoints require authentication (global JWT auth on NinjaAPI).
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.organizations.models import Organization
from apps.organizations.schemas import (
    OrganizationCreateIn,
    OrganizationOut,
    OrganizationWorkspacePolicyUpdateIn,
)
from apps.organizations.services.organizations import UNSET, OrganizationService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError

org_router = Router(tags=["organizations"])

#: Error responses carry a message and a machine-readable code.
ErrorBody = dict[str, str]


def _get_service() -> OrganizationService:
    return OrganizationService()


def _organization_out(org: Organization, role: str) -> OrganizationOut:
    return OrganizationOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        role=role,
        workspace_auto_stop_timeout_minutes=org.workspace_auto_stop_timeout_minutes,
        image_versions_to_keep=org.image_versions_to_keep,
        created_at=org.created_at,
    )


@org_router.post(
    "/",
    response={201: OrganizationOut, 403: dict, 409: dict},
    summary="Create an organization",
)
def create_organization(
    request: HttpRequest, payload: OrganizationCreateIn
) -> Status[OrganizationOut] | Status[ErrorBody]:
    """Create a new organization. The current user becomes admin."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)
    service = _get_service()
    try:
        org = service.create_organization(
            name=payload.name,
            user=authenticated_user(request),
        )
    except ConflictError as e:
        return Status(409, {"detail": e.message, "code": e.code})

    return Status(201, _organization_out(org, "admin"))


@org_router.get(
    "/{org_id}/",
    response={200: OrganizationOut, 403: dict, 404: dict},
    summary="Get organization detail",
)
def get_organization(
    request: HttpRequest, org_id: uuid.UUID
) -> Status[OrganizationOut] | Status[ErrorBody]:
    """Return an organization by ID. User must be a member."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_READ):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_READ.value)
    service = _get_service()
    user = authenticated_user(request)
    try:
        org = service.get_organization(org_id, user)
        role = service.get_user_role(user, org_id) or "member"
    except NotFoundError as e:
        return Status(404, {"detail": e.message, "code": e.code})

    return Status(200, _organization_out(org, role))


@org_router.patch(
    "/{org_id}/workspace-policy/",
    response={200: OrganizationOut, 400: dict, 403: dict, 404: dict},
    summary="Update organization workspace policy",
)
def update_workspace_policy(
    request: HttpRequest,
    org_id: uuid.UUID,
    payload: OrganizationWorkspacePolicyUpdateIn,
) -> Status[OrganizationOut] | Status[ErrorBody]:
    """Update org-wide workspace inactivity settings."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)

    service = _get_service()
    user = authenticated_user(request)
    timeout_given = "workspace_auto_stop_timeout_minutes" in payload.model_fields_set
    keep = payload.image_versions_to_keep
    try:
        org = service.update_workspace_policy(
            org_id=org_id,
            user=user,
            workspace_auto_stop_timeout_minutes=(
                payload.workspace_auto_stop_timeout_minutes if timeout_given else UNSET
            ),
            image_versions_to_keep=UNSET if keep is None else keep,
        )
        role = service.get_user_role(user, org_id) or "member"
    except NotFoundError as e:
        return Status(404, {"detail": e.message, "code": e.code})
    except ValueError as e:
        return Status(400, {"detail": str(e), "code": "validation_error"})
    except AuthenticationError as e:
        return Status(403, {"detail": e.message, "code": e.code})

    return Status(200, _organization_out(org, role))
