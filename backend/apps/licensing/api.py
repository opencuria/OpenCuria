"""Admin-only REST endpoints for Windows licensing, mounted at ``/licensing/``.

Every endpoint checks the API-key scope (organizations read/write) and the
organization admin role; members get 403.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import asdict
from typing import TypeVar

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.licensing.services.administration import (
    KeyChanges,
    LicensingValidationError,
    PolicyChanges,
    WindowsLicenseService,
    WindowsLicensingView,
)
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.schemas import ErrorOut

from .schemas import (
    WindowsLicensingOut,
    WindowsLicensingUpdateIn,
    WindowsProductKeyCreateIn,
    WindowsProductKeyOut,
    WindowsProductKeyUpdateIn,
)

licensing_router = Router(tags=["licensing"])

_ERRORS = {400: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut}

_Body = TypeVar("_Body")
#: A licensing answer: the body, an error, or the missing API key scope.
Answer = Status[_Body] | Status[ErrorOut] | Status[dict[str, str]]


def _handle(call: Callable[[], Status[_Body]]) -> Status[_Body] | Status[ErrorOut]:
    """Run a service call and map its errors to ``{detail, code}`` responses."""
    try:
        return call()
    except LicensingValidationError as exc:
        return error_status(400, exc)
    except AuthenticationError as exc:
        return error_status(403, exc)
    except NotFoundError as exc:
        return error_status(404, exc)
    except ConflictError as exc:
        return error_status(409, exc)


def _licensing(view: WindowsLicensingView) -> Status[WindowsLicensingOut]:
    return Status(200, WindowsLicensingOut(**asdict(view)))


def _policy_changes(payload: WindowsLicensingUpdateIn) -> PolicyChanges:
    """Return the policy fields the client sent (``kms_host``/``max_running`` clear)."""
    sent = payload.model_fields_set
    changes = PolicyChanges(
        mode=payload.mode, user_license_seats=payload.user_license_seats
    )
    if "kms_host" in sent:
        changes["kms_host"] = payload.kms_host
    if "max_running" in sent:
        changes["max_running"] = payload.max_running
    return changes


@licensing_router.get(
    "/organizations/{org_id}/windows/",
    response={200: WindowsLicensingOut, **_ERRORS},
    summary="Get Windows licensing",
)
def get_windows_licensing(
    request: HttpRequest, org_id: uuid.UUID
) -> Answer[WindowsLicensingOut]:
    """Return the license model, product keys, licensed members and usage."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_READ):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_READ.value)
    return _handle(
        lambda: _licensing(
            WindowsLicenseService().licensing(
                org_id=org_id, user=authenticated_user(request)
            )
        )
    )


@licensing_router.patch(
    "/organizations/{org_id}/windows/",
    response={200: WindowsLicensingOut, **_ERRORS},
    summary="Update Windows licensing",
)
def update_windows_licensing(
    request: HttpRequest, org_id: uuid.UUID, payload: WindowsLicensingUpdateIn
) -> Answer[WindowsLicensingOut]:
    """Change the license model, KMS host, user license seats or running cap."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)
    return _handle(
        lambda: _licensing(
            WindowsLicenseService().update_policy(
                org_id=org_id,
                user=authenticated_user(request),
                changes=_policy_changes(payload),
            )
        )
    )


@licensing_router.post(
    "/organizations/{org_id}/windows/keys/",
    response={201: WindowsProductKeyOut, **_ERRORS},
    summary="Add a Windows product key",
)
def add_windows_product_key(
    request: HttpRequest, org_id: uuid.UUID, payload: WindowsProductKeyCreateIn
) -> Answer[WindowsProductKeyOut]:
    """Add a Retail or MAK key; it is encrypted and never returned."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)
    return _handle(
        lambda: Status(
            201,
            WindowsProductKeyOut(
                **asdict(
                    WindowsLicenseService().add_key(
                        org_id=org_id,
                        user=authenticated_user(request),
                        product_key=payload.product_key.get_secret_value(),
                        label=payload.label,
                        seats=payload.seats,
                    )
                )
            ),
        )
    )


@licensing_router.patch(
    "/organizations/{org_id}/windows/keys/{key_id}/",
    response={200: WindowsProductKeyOut, **_ERRORS},
    summary="Update a Windows product key",
)
def update_windows_product_key(
    request: HttpRequest,
    org_id: uuid.UUID,
    key_id: uuid.UUID,
    payload: WindowsProductKeyUpdateIn,
) -> Answer[WindowsProductKeyOut]:
    """Change a key's label or seats; seats cannot drop below used seats."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)
    return _handle(
        lambda: Status(
            200,
            WindowsProductKeyOut(
                **asdict(
                    WindowsLicenseService().update_key(
                        org_id=org_id,
                        user=authenticated_user(request),
                        key_id=key_id,
                        changes=KeyChanges(label=payload.label, seats=payload.seats),
                    )
                )
            ),
        )
    )


@licensing_router.delete(
    "/organizations/{org_id}/windows/keys/{key_id}/",
    response={204: None, **_ERRORS},
    summary="Delete a Windows product key",
)
def delete_windows_product_key(
    request: HttpRequest, org_id: uuid.UUID, key_id: uuid.UUID
) -> Answer[None]:
    """Delete a key that no workspace uses."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)

    def delete() -> Status[None]:
        WindowsLicenseService().delete_key(
            org_id=org_id, user=authenticated_user(request), key_id=key_id
        )
        return Status(204, None)

    return _handle(delete)


@licensing_router.put(
    "/organizations/{org_id}/windows/users/{user_id}/",
    response={200: WindowsLicensingOut, **_ERRORS},
    summary="License a member for Windows",
)
def grant_windows_user_license(
    request: HttpRequest, org_id: uuid.UUID, user_id: int
) -> Answer[WindowsLicensingOut]:
    """Grant a Windows user license to an active member."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)
    return _handle(
        lambda: _licensing(
            WindowsLicenseService().grant_user(
                org_id=org_id, user=authenticated_user(request), user_id=user_id
            )
        )
    )


@licensing_router.delete(
    "/organizations/{org_id}/windows/users/{user_id}/",
    response={200: WindowsLicensingOut, **_ERRORS},
    summary="Revoke a Windows user license",
)
def revoke_windows_user_license(
    request: HttpRequest, org_id: uuid.UUID, user_id: int
) -> Answer[WindowsLicensingOut]:
    """Revoke a user license; running workspaces keep running."""
    if not check_api_key_permission(request, APIKeyPermission.ORGANIZATIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.ORGANIZATIONS_WRITE.value)
    return _handle(
        lambda: _licensing(
            WindowsLicenseService().revoke_user(
                org_id=org_id, user=authenticated_user(request), user_id=user_id
            )
        )
    )
