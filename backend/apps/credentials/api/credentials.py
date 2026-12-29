"""
REST API endpoints for the credentials app.

Three routers:
- credential_service_router     -> /api/v1/credential-services/
- credential_router             -> /api/v1/credentials/
- org_credential_service_router -> /api/v1/org-credential-services/
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import TypeVar

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission, User
from apps.credentials.domain import ServiceDefinition, WebsiteLoginInput
from apps.credentials.enums import CredentialType, CredentialUsageResult
from apps.credentials.models import Credential, CredentialService, CredentialUsage
from apps.credentials.oauth.tokens import OAuthCredentialStatus, oauth_credential_status
from apps.credentials.schemas import (
    CredentialCreateIn,
    CredentialOut,
    CredentialServiceActivationToggleIn,
    CredentialServiceCreateIn,
    CredentialServiceWithActivationOut,
    CredentialUpdateIn,
    CredentialUsageOut,
    PublicKeyOut,
    WebsiteLoginIn,
)
from apps.credentials.services.credentials import CredentialChange, CredentialSvc
from apps.credentials.services.service_definitions import (
    CredentialServiceSvc,
    OrgCredentialServiceActivationSvc,
)
from apps.credentials.services.website_logins import WebsiteLoginSvc
from apps.organizations.services.organizations import OrganizationService
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

_Body = TypeVar("_Body")
#: A credentials answer: the body, an error, or the missing API key scope.
Answer = Status[_Body] | Status[ErrorOut] | Status[dict[str, str]]


@dataclass
class _Member:
    """The authenticated member of the request's active organization."""

    user: User
    org_id: uuid.UUID

    @cached_property
    def is_admin(self) -> bool:
        """Whether the member administers the organization (one lookup)."""
        return OrganizationService().get_user_role(self.user, self.org_id) == "admin"


def _member(request: HttpRequest) -> _Member:
    """Return the caller after requiring membership of the active organization."""
    user = authenticated_user(request)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(user, org_id)
    return _Member(user, org_id)


def _org_admin(
    request: HttpRequest, permission: APIKeyPermission
) -> _Member | Status[ErrorOut] | Status[dict[str, str]]:
    """Return the caller if the key has *permission* and the member is an admin."""
    if not check_api_key_permission(request, permission):
        return api_key_permission_denied(permission.value)
    member = _member(request)
    if not member.is_admin:
        return Status(403, ErrorOut(detail="Admin role required", code="forbidden"))
    return member


def _guarded(
    call: Callable[[], Status[_Body]], *, invalid_code: str | None = None
) -> Status[_Body] | Status[ErrorOut]:
    """Run a service call and map its errors to ``{detail, code}`` responses.

    ``ValueError`` becomes a 400 with *invalid_code* where the endpoint
    validates input, and propagates otherwise.
    """
    try:
        return call()
    except NotFoundError as exc:
        return error_status(404, exc)
    except AuthenticationError as exc:
        return error_status(403, exc)
    except ConflictError as exc:
        return error_status(409, exc)
    except ValueError as exc:
        if invalid_code is None:
            raise
        return Status(400, ErrorOut(detail=str(exc), code=invalid_code))


def _service_not_found() -> Status[ErrorOut]:
    return Status(
        404, ErrorOut(detail="Credential service not found", code="not_found")
    )


def _visible_service_or_none(
    service_id: uuid.UUID, org_id: uuid.UUID, user: User | None = None
) -> CredentialService | None:
    """Return the credential service visible in the org (and to *user*), or None."""
    try:
        return CredentialServiceSvc().get_service(service_id, org_id=org_id, user=user)
    except NotFoundError:
        return None


def _oauth_safe_status(cred: Credential) -> OAuthCredentialStatus:
    """Return validated OAuth metadata while keeping decryption failures private."""
    if cred.service.credential_type != "mcp_oauth":
        return OAuthCredentialStatus(
            connected=False, status="", reconnect_required=False
        )
    return oauth_credential_status(cred)


def _credential_to_out(cred: Credential) -> CredentialOut:
    """Map a Credential model instance to its output schema."""
    svc = cred.service
    if svc.credential_type == "provider_secret":
        raise NotFoundError("Credential", str(cred.id))
    oauth_status = _oauth_safe_status(cred)
    return CredentialOut(
        id=cred.id,
        name=cred.name,
        scope="personal" if cred.user_id is not None else "organization",
        service_id=svc.id,
        service_name=svc.name,
        service_slug=svc.slug,
        credential_type=CredentialType(svc.credential_type),
        env_var_name=svc.env_var_name,
        target_path=svc.target_path,
        has_public_key=bool(cred.public_key),
        created_by_id=cred.created_by_id,
        created_at=cred.created_at,
        updated_at=cred.updated_at,
        oauth_connected=oauth_status.connected,
        oauth_status=oauth_status.status,
        oauth_reconnect_required=oauth_status.reconnect_required,
        oauth_expires_at=oauth_status.expires_at,
        username=cred.username,
        allowed_origins=list(cred.allowed_origins),
    )


def _website_login(payload: WebsiteLoginIn | None) -> WebsiteLoginInput | None:
    if payload is None:
        return None
    return WebsiteLoginInput(
        username=payload.username,
        password=payload.password,
        totp_seed=payload.totp_seed,
        allowed_origins=(
            None if payload.allowed_origins is None else tuple(payload.allowed_origins)
        ),
    )


def _value(payload: CredentialCreateIn) -> str | WebsiteLoginInput | None:
    """Return the plaintext of a new credential, or its website login."""
    login = _website_login(payload.website_login)
    if login is not None and payload.value is not None:
        raise ValueError("Send either value or website_login")
    return payload.value if login is None else login


def _usage_out(usage: CredentialUsage) -> CredentialUsageOut:
    user = usage.user
    label = ""
    if user is not None:
        label = user.get_full_name().strip() or user.email
    return CredentialUsageOut(
        id=usage.id,
        created_at=usage.created_at,
        user_label=label,
        workspace_name=usage.workspace_name,
        origin=usage.origin,
        result=CredentialUsageResult(usage.result),
    )


def _service_out(
    service: CredentialService, *, is_active: bool
) -> CredentialServiceWithActivationOut:
    return CredentialServiceWithActivationOut(
        id=service.id,
        name=service.name,
        slug=service.slug,
        description=service.description,
        credential_type=CredentialType(service.credential_type),
        env_var_name=service.env_var_name,
        target_path=service.target_path,
        label=service.label,
        organization_id=service.organization_id,
        oauth_server_url=service.oauth_server_url,
        is_active=is_active,
    )


# ===========================================================================
# Credential Service Router
# ===========================================================================

credential_service_router = Router(tags=["credential-services"])


@credential_service_router.get(
    "/",
    response={200: list[CredentialServiceWithActivationOut], 403: ErrorOut},
    summary="List credential services",
)
def list_credential_services(
    request: HttpRequest,
) -> Answer[list[CredentialServiceWithActivationOut]]:
    """Return global and organization-owned services with activation state."""
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_READ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_READ.value)
    member = _member(request)
    services = CredentialServiceSvc().list_services(
        org_id=member.org_id, user=member.user
    )
    active_ids = OrgCredentialServiceActivationSvc().activated_service_ids(
        member.org_id
    )
    return Status(
        200,
        [
            _service_out(
                service,
                is_active=service.id in active_ids or service.owner_id is not None,
            )
            for service in services
        ],
    )


# ===========================================================================
# Credential Router
# ===========================================================================

credential_router = Router(tags=["credentials"])


@credential_router.get(
    "/",
    response={200: list[CredentialOut], 403: ErrorOut},
    summary="List credentials",
)
def list_credentials(request: HttpRequest) -> Answer[list[CredentialOut]]:
    """Return all credentials visible to the user in the active organization.

    Includes personal credentials (owned by the user) and org credentials.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_READ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_READ.value)
    member = _member(request)
    creds = CredentialSvc().list_credentials(member.user, member.org_id)
    return Status(200, [_credential_to_out(c) for c in creds])


def _create(member: _Member, payload: CredentialCreateIn) -> Status[CredentialOut]:
    svc = CredentialSvc()
    if payload.organization_credential:
        cred = svc.create_org_credential(
            organization_id=member.org_id,
            service_id=payload.service_id,
            name=payload.name or None,
            value=_value(payload),
            user=member.user,
        )
    else:
        cred = svc.create_personal_credential(
            service_id=payload.service_id,
            name=payload.name or None,
            value=_value(payload),
            user=member.user,
            org_id=member.org_id,
        )
    return Status(201, _credential_to_out(cred))


@credential_router.post(
    "/",
    response={201: CredentialOut, 400: ErrorOut, 403: ErrorOut, 404: ErrorOut},
    summary="Create a credential",
)
def create_credential(
    request: HttpRequest, payload: CredentialCreateIn
) -> Answer[CredentialOut]:
    """Create a personal or organization credential.

    Organization credentials require admin role. New credentials require an
    active service.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_WRITE.value)
    member = _member(request)
    service = _visible_service_or_none(payload.service_id, member.org_id, member.user)
    if (
        service is None
        or service.credential_type == "mcp_oauth"
        or service.organization_id not in {None, member.org_id}
    ):
        return _service_not_found()
    if payload.organization_credential and not member.is_admin:
        return Status(
            403,
            ErrorOut(
                detail="Only org admins can create organization credentials",
                code="forbidden",
            ),
        )
    return _guarded(lambda: _create(member, payload), invalid_code="validation_error")


@credential_router.get(
    "/{credential_id}/public-key/",
    response={200: PublicKeyOut, 403: ErrorOut, 404: ErrorOut},
    summary="Get SSH public key",
)
def get_public_key(
    request: HttpRequest, credential_id: uuid.UUID
) -> Answer[PublicKeyOut]:
    """Return the SSH public key for a credential."""
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_READ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_READ.value)
    member = _member(request)
    return _guarded(
        lambda: Status(
            200,
            PublicKeyOut(
                public_key=CredentialSvc().get_public_key(
                    credential_id, org_id=member.org_id, user=member.user
                )
            ),
        )
    )


@credential_router.get(
    "/{credential_id}/usage/",
    response={200: list[CredentialUsageOut], 403: ErrorOut, 404: ErrorOut},
    summary="List the uses of a website login",
)
def list_credential_usage(
    request: HttpRequest, credential_id: uuid.UUID
) -> Answer[list[CredentialUsageOut]]:
    """Return the newest uses of a credential, never its values.

    Owners of personal credentials and admins of organization credentials see
    every use; other members see their own.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_READ):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_READ.value)
    member = _member(request)

    def usage() -> Status[list[CredentialUsageOut]]:
        cred = CredentialSvc().get_visible_credential(
            credential_id, user=member.user, org_id=member.org_id
        )
        uses = WebsiteLoginSvc().usage(
            cred,
            user=member.user,
            can_see_all=cred.user_id is not None or member.is_admin,
        )
        return Status(200, [_usage_out(use) for use in uses])

    return _guarded(usage)


@credential_router.patch(
    "/{credential_id}/",
    response={200: CredentialOut, 400: ErrorOut, 403: ErrorOut, 404: ErrorOut},
    summary="Update a credential",
)
def update_credential(
    request: HttpRequest,
    credential_id: uuid.UUID,
    payload: CredentialUpdateIn,
) -> Answer[CredentialOut]:
    """Update a credential's name and/or value.

    Personal credentials: only owner may edit.
    Org credentials: only org admins may edit.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_WRITE.value)
    member = _member(request)
    is_admin = member.is_admin
    return _guarded(
        lambda: Status(
            200,
            _credential_to_out(
                CredentialSvc().update_credential(
                    credential_id,
                    CredentialChange(
                        name=payload.name,
                        value=payload.value,
                        website_login=_website_login(payload.website_login),
                    ),
                    org_id=member.org_id,
                    user=member.user,
                    is_admin=is_admin,
                )
            ),
        ),
        invalid_code="oauth_flow_required",
    )


@credential_router.delete(
    "/{credential_id}/",
    response={204: None, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Delete a credential",
)
def delete_credential(request: HttpRequest, credential_id: uuid.UUID) -> Answer[None]:
    """Delete a credential.

    Personal credentials: only owner may delete.
    Org credentials: only org admins may delete.
    Deletion is blocked only when an attached workspace would lose a required
    credential.
    """
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_WRITE.value)
    member = _member(request)
    is_admin = member.is_admin

    def delete() -> Status[None]:
        CredentialSvc().delete_credential(
            credential_id, org_id=member.org_id, user=member.user, is_admin=is_admin
        )
        return Status(204, None)

    return _guarded(delete)


# ===========================================================================
# Org Credential Service Activation Router — /api/v1/org-credential-services/
# ===========================================================================

org_credential_service_router = Router(tags=["org-credential-services"])


@org_credential_service_router.get(
    "/",
    response={200: list[CredentialServiceWithActivationOut], 403: ErrorOut},
    summary="List all credential services with activation status (admin only)",
)
def list_org_credential_services(
    request: HttpRequest,
) -> Answer[list[CredentialServiceWithActivationOut]]:
    """Return visible credential services with activation status for the org."""
    member = _org_admin(request, APIKeyPermission.ORG_CREDENTIAL_SERVICES_READ)
    if isinstance(member, Status):
        return member
    activated_ids = OrgCredentialServiceActivationSvc().activated_service_ids(
        member.org_id
    )
    services = CredentialServiceSvc().list_services(org_id=member.org_id)
    return Status(
        200,
        [_service_out(s, is_active=s.id in activated_ids) for s in services],
    )


@org_credential_service_router.post(
    "/",
    response={201: CredentialServiceWithActivationOut, 400: ErrorOut, 403: ErrorOut},
    summary="Create a credential service for organization settings",
)
def create_org_credential_service(
    request: HttpRequest, payload: CredentialServiceCreateIn
) -> Answer[CredentialServiceWithActivationOut]:
    """Create a new credential service and activate it for the current organization."""
    member = _org_admin(request, APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE)
    if isinstance(member, Status):
        return member

    def create() -> Status[CredentialServiceWithActivationOut]:
        service = CredentialServiceSvc().create_service(
            ServiceDefinition(
                name=payload.name,
                slug=payload.slug,
                description=payload.description,
                credential_type=payload.credential_type,
                env_var_name=payload.env_var_name,
                target_path=payload.target_path,
                label=payload.label,
                oauth_server_url=payload.oauth_server_url,
            ),
            organization_id=member.org_id,
        )
        OrgCredentialServiceActivationSvc().set_activation(
            org_id=member.org_id, service=service, active=True
        )
        return Status(201, _service_out(service, is_active=True))

    return _guarded(create, invalid_code="validation_error")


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
) -> Answer[CredentialServiceWithActivationOut]:
    """Activate or deactivate a visible credential service for the org.

    Credential service activation is independent of plugin activation.
    """
    member = _org_admin(request, APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE)
    if isinstance(member, Status):
        return member
    svc = _visible_service_or_none(service_id, member.org_id)
    if svc is None:
        return _service_not_found()
    return _guarded(
        lambda: Status(
            200,
            _service_out(
                svc,
                is_active=OrgCredentialServiceActivationSvc().set_activation(
                    org_id=member.org_id, service=svc, active=payload.active
                ),
            ),
        )
    )
