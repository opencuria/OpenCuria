"""
REST API endpoints for the credentials app.

Two routers:
- credential_service_router -> /api/v1/credential-services/
- credential_router         -> /api/v1/credentials/
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.organizations.services import OrganizationService
from common.api_errors import error_status
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .schemas import (
    CredentialCreateIn,
    CredentialOut,
    CredentialServiceActivationToggleIn,
    CredentialServiceCreateIn,
    CredentialServiceOut,
    CredentialServiceWithActivationOut,
    CredentialUpdateIn,
    PublicKeyOut,
)
from .services import CredentialServiceSvc, CredentialSvc


def _perm_denied(permission: APIKeyPermission):
    """Return a 403 error tuple for a denied API key permission."""
    return Status(
        403,
        ErrorOut(
            detail=f"API key lacks permission: {permission.value}",
            code="permission_denied",
        ),
    )


def _get_org_service() -> OrganizationService:
    return OrganizationService()


def _visible_service_or_none(service_id: uuid.UUID, org_id: uuid.UUID, user=None):
    """Return the credential service visible in the org (and to *user*), or None."""
    try:
        return CredentialServiceSvc().get_service(service_id, org_id=org_id, user=user)
    except NotFoundError:
        return None


def _oauth_safe_status(cred) -> dict:
    """Return validated OAuth metadata while keeping decryption failures private."""
    if cred.service.credential_type != "mcp_oauth":
        return {
            "connected": False,
            "status": "",
            "reconnect_required": False,
            "expires_at": None,
        }
    from .mcp_oauth import oauth_credential_status

    return oauth_credential_status(cred)


def _credential_to_out(cred) -> CredentialOut:
    """Map a Credential model instance to its output schema."""
    svc = cred.service
    if svc.credential_type == "provider_secret":
        raise NotFoundError("Credential", str(cred.id))
    scope = "personal" if cred.user_id is not None else "organization"
    oauth_status = _oauth_safe_status(cred)
    return CredentialOut(
        id=cred.id,
        name=cred.name,
        scope=scope,
        service_id=svc.id,
        service_name=svc.name,
        service_slug=svc.slug,
        credential_type=svc.credential_type,
        env_var_name=svc.env_var_name,
        target_path=svc.target_path,
        has_public_key=bool(cred.public_key),
        created_by_id=cred.created_by_id,
        created_at=cred.created_at,
        updated_at=cred.updated_at,
        oauth_connected=oauth_status["connected"],
        oauth_status=oauth_status["status"],
        oauth_reconnect_required=oauth_status["reconnect_required"],
        oauth_expires_at=oauth_status["expires_at"],
    )


def _credential_service_to_out(service, *, is_active: bool | None = None):
    payload = dict(
        id=service.id,
        name=service.name,
        slug=service.slug,
        description=service.description,
        credential_type=service.credential_type,
        env_var_name=service.env_var_name,
        target_path=service.target_path,
        label=service.label,
        organization_id=getattr(service, "organization_id", None),
        oauth_server_url=getattr(service, "oauth_server_url", ""),
    )
    if is_active is None:
        return CredentialServiceOut(**payload)
    return CredentialServiceWithActivationOut(**payload, is_active=is_active)


# ===========================================================================
# Credential Service Router
# ===========================================================================

credential_service_router = Router(tags=["credential-services"])


@credential_service_router.get(
    "/",
    response={200: list[CredentialServiceWithActivationOut], 403: ErrorOut},
    summary="List credential services",
)
def list_credential_services(request: HttpRequest):
    """Return global and organization-owned services with activation state."""
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_READ):
        return Status(
            403,
            ErrorOut(
                detail="API key lacks permission: credentials:read",
                code="permission_denied",
            ),
        )
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)

    svc = CredentialServiceSvc()
    from .services import OrgCredentialServiceActivationSvc

    services = list(svc.list_services(org_id=org_id, user=request.user))
    active_ids = OrgCredentialServiceActivationSvc().activated_service_ids(org_id)
    return [
        _credential_service_to_out(
            service, is_active=service.id in active_ids or service.owner_id is not None
        )
        for service in services
    ]


# ===========================================================================
# Credential Router
# ===========================================================================

credential_router = Router(tags=["credentials"])


@credential_router.get(
    "/",
    response={200: list[CredentialOut], 403: ErrorOut},
    summary="List credentials",
)
def list_credentials(request: HttpRequest):
    """Return all credentials visible to the user in the active organization.

    Includes personal credentials (owned by the user) and org credentials.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_READ):
        return Status(
            403,
            ErrorOut(
                detail="API key lacks permission: credentials:read",
                code="permission_denied",
            ),
        )
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)

    svc = CredentialSvc()
    creds = svc.list_credentials(request.user, org_id)
    return Status(200, [_credential_to_out(c) for c in creds])


@credential_router.post(
    "/",
    response={201: CredentialOut, 400: ErrorOut, 403: ErrorOut, 404: ErrorOut},
    summary="Create a credential",
)
def create_credential(request: HttpRequest, payload: CredentialCreateIn):
    """Create a personal or organization credential.

    Organization credentials require admin role. New credentials require an active service.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE):
        return Status(
            403,
            ErrorOut(
                detail="API key lacks permission: credentials:write",
                code="permission_denied",
            ),
        )
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)

    svc = CredentialSvc()
    try:
        service = _visible_service_or_none(payload.service_id, org_id, request.user)
        if service is None or service.credential_type == "mcp_oauth":
            return Status(
                404, ErrorOut(detail="Credential service not found", code="not_found")
            )
        if service.organization_id not in {None, org_id}:
            return Status(
                404, ErrorOut(detail="Credential service not found", code="not_found")
            )
        if payload.organization_credential:
            is_admin = org_service.get_user_role(request.user, org_id) == "admin"
            if not is_admin:
                return Status(
                    403,
                    ErrorOut(
                        detail="Only org admins can create organization credentials",
                        code="forbidden",
                    ),
                )
            cred = svc.create_org_credential(
                organization_id=org_id,
                service_id=payload.service_id,
                name=payload.name or None,
                value=payload.value,
                user=request.user,
            )
        else:
            cred = svc.create_personal_credential(
                service_id=payload.service_id,
                name=payload.name or None,
                value=payload.value,
                user=request.user,
                org_id=org_id,
            )
        return Status(201, _credential_to_out(cred))
    except NotFoundError as e:
        return error_status(404, e)
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="validation_error"))
    except ConflictError as e:
        return error_status(409, e)


@credential_router.get(
    "/{credential_id}/public-key/",
    response={200: PublicKeyOut, 403: ErrorOut, 404: ErrorOut},
    summary="Get SSH public key",
)
def get_public_key(request: HttpRequest, credential_id: uuid.UUID):
    """Return the SSH public key for a credential."""
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_READ):
        return Status(
            403,
            ErrorOut(
                detail="API key lacks permission: credentials:read",
                code="permission_denied",
            ),
        )
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)

    svc = CredentialSvc()
    try:
        public_key = svc.get_public_key(
            credential_id,
            org_id=org_id,
            user=request.user,
        )
        return Status(200, PublicKeyOut(public_key=public_key))
    except NotFoundError as e:
        return error_status(404, e)


@credential_router.patch(
    "/{credential_id}/",
    response={200: CredentialOut, 400: ErrorOut, 403: ErrorOut, 404: ErrorOut},
    summary="Update a credential",
)
def update_credential(
    request: HttpRequest,
    credential_id: uuid.UUID,
    payload: CredentialUpdateIn,
):
    """Update a credential's name and/or value.

    Personal credentials: only owner may edit.
    Org credentials: only org admins may edit.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE):
        return Status(
            403,
            ErrorOut(
                detail="API key lacks permission: credentials:write",
                code="permission_denied",
            ),
        )
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)
    is_admin = org_service.get_user_role(request.user, org_id) == "admin"

    svc = CredentialSvc()
    try:
        cred = svc.update_credential(
            credential_id=credential_id,
            org_id=org_id,
            user=request.user,
            is_admin=is_admin,
            name=payload.name,
            value=payload.value,
        )
        return Status(200, _credential_to_out(cred))
    except NotFoundError as e:
        return error_status(404, e)
    except AuthenticationError as e:
        return error_status(403, e)
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="oauth_flow_required"))


@credential_router.delete(
    "/{credential_id}/",
    response={204: None, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Delete a credential",
)
def delete_credential(request: HttpRequest, credential_id: uuid.UUID):
    """Delete a credential.

    Personal credentials: only owner may delete.
    Org credentials: only org admins may delete.
    Deletion is blocked only when an attached workspace would lose a required credential.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE):
        return Status(
            403,
            ErrorOut(
                detail="API key lacks permission: credentials:write",
                code="permission_denied",
            ),
        )
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)
    is_admin = org_service.get_user_role(request.user, org_id) == "admin"

    svc = CredentialSvc()
    try:
        svc.delete_credential(
            credential_id,
            org_id=org_id,
            user=request.user,
            is_admin=is_admin,
        )
        return Status(204, None)
    except NotFoundError as e:
        return error_status(404, e)
    except AuthenticationError as e:
        return error_status(403, e)
    except ConflictError as e:
        return error_status(409, e)


# ===========================================================================
# Org Credential Service Activation Router — /api/v1/org-credential-services/
# ===========================================================================

org_credential_service_router = Router(tags=["org-credential-services"])


@org_credential_service_router.get(
    "/",
    response={200: list[CredentialServiceWithActivationOut], 403: ErrorOut},
    summary="List all credential services with activation status (admin only)",
)
def list_org_credential_services(request: HttpRequest):
    """Return visible credential services with activation status for the org."""
    from .services import OrgCredentialServiceActivationSvc

    if not check_api_key_permission(
        request, APIKeyPermission.ORG_CREDENTIAL_SERVICES_READ
    ):
        return _perm_denied(APIKeyPermission.ORG_CREDENTIAL_SERVICES_READ)
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)
    if org_service.get_user_role(request.user, org_id) != "admin":
        return Status(403, ErrorOut(detail="Admin role required", code="forbidden"))

    activated_ids = OrgCredentialServiceActivationSvc().activated_service_ids(org_id)

    services = CredentialServiceSvc().list_services(org_id=org_id)
    return Status(
        200,
        [
            _credential_service_to_out(s, is_active=s.id in activated_ids)
            for s in services
        ],
    )


@org_credential_service_router.post(
    "/",
    response={201: CredentialServiceWithActivationOut, 400: ErrorOut, 403: ErrorOut},
    summary="Create a credential service for organization settings",
)
def create_org_credential_service(
    request: HttpRequest, payload: CredentialServiceCreateIn
):
    """Create a new credential service and activate it for the current organization."""
    from .services import OrgCredentialServiceActivationSvc

    if not check_api_key_permission(
        request, APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE
    ):
        return _perm_denied(APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE)
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)
    if org_service.get_user_role(request.user, org_id) != "admin":
        return Status(403, ErrorOut(detail="Admin role required", code="forbidden"))
    svc = CredentialServiceSvc()
    try:
        service = svc.create_service(
            name=payload.name,
            slug=payload.slug,
            description=payload.description,
            credential_type=payload.credential_type,
            env_var_name=payload.env_var_name,
            target_path=payload.target_path,
            label=payload.label,
            organization_id=org_id,
            oauth_server_url=payload.oauth_server_url,
        )
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="validation_error"))

    OrgCredentialServiceActivationSvc().set_activation(
        org_id=org_id, service=service, active=True
    )
    return Status(201, _credential_service_to_out(service, is_active=True))


@org_credential_service_router.post(
    "/{service_id}/activation/",
    response={
        200: CredentialServiceWithActivationOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Toggle activation of a credential service for the org",
)
def toggle_org_credential_service_activation(
    request: HttpRequest,
    service_id: uuid.UUID,
    payload: CredentialServiceActivationToggleIn,
):
    """Activate or deactivate a visible credential service for the org.

    Credential service activation is independent of plugin activation.
    """
    from .services import OrgCredentialServiceActivationSvc

    if not check_api_key_permission(
        request, APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE
    ):
        return _perm_denied(APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE)
    org_id = get_organization_id(request)
    org_service = _get_org_service()
    org_service.require_membership(request.user, org_id)
    if org_service.get_user_role(request.user, org_id) != "admin":
        return Status(403, ErrorOut(detail="Admin role required", code="forbidden"))
    svc = _visible_service_or_none(service_id, org_id)
    if svc is None:
        return Status(
            404, ErrorOut(detail="Credential service not found", code="not_found")
        )

    try:
        is_active = OrgCredentialServiceActivationSvc().set_activation(
            org_id=org_id, service=svc, active=payload.active
        )
    except ConflictError as e:
        return error_status(409, e)

    return Status(200, _credential_service_to_out(svc, is_active=is_active))
