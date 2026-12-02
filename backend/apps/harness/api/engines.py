"""REST API for harness engine availability and model catalogs."""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.engines.schemas import EngineModelOut, HarnessEngineOut
from apps.harness.engines.service import EngineCatalogService
from apps.harness.presenters import engine_model_to_out
from apps.organizations.services import OrganizationService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, NotFoundError
from common.request_context import get_organization_id

engines_router = Router(tags=["harness-engines"])


def _require_membership(request: HttpRequest) -> uuid.UUID:
    """Return the active organization ID after membership validation."""
    organization_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, organization_id)
    return organization_id


@engines_router.get(
    "/harness/engines/",
    response={200: list[HarnessEngineOut], 401: dict, 403: dict, 404: dict},
    summary="List harness engines and personal connection status",
)
def list_harness_engines(request: HttpRequest):
    """Return available harnesses for the active organization and user."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    try:
        organization_id = _require_membership(request)
        rows = EngineCatalogService().list_engines(organization_id, request.user.id)
        return Status(200, [HarnessEngineOut(**row) for row in rows])
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@engines_router.get(
    "/harness/engines/{engine_id}/models/",
    response={
        200: list[EngineModelOut],
        400: dict,
        401: dict,
        403: dict,
        404: dict,
        502: dict,
    },
    summary="List models supported by a harness engine",
)
def list_engine_models(request: HttpRequest, engine_id: str):
    """Return the selected-account-scoped engine catalog (also used by MCP)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    try:
        organization_id = _require_membership(request)
        models = EngineCatalogService().list_models(
            engine_id, organization_id, request.user.id
        )
        return Status(200, [engine_model_to_out(model) for model in models])
    except AuthenticationError as exc:
        return Status(401, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ValueError as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})
    except Exception as exc:
        from apps.harness.providers.base import (
            ProviderAuthError,
            ProviderResponseError,
            ProviderTimeoutError,
        )

        if isinstance(
            exc, (ProviderAuthError, ProviderResponseError, ProviderTimeoutError)
        ):
            # Provider responses can echo credential-bearing request context.
            return Status(
                502,
                {
                    "detail": "Engine model catalog is temporarily unavailable",
                    "code": "provider_error",
                },
            )
        raise
