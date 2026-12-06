"""REST API for harness engine availability and model catalogs."""

from __future__ import annotations

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.engines.schemas import EngineModelOut, HarnessEngineOut
from apps.harness.engines.service import EngineCatalogService
from apps.harness.presenters import engine_model_to_out
from apps.harness.providers.base import (
    ProviderAuthError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, NotFoundError

from . import common
from .common import Answer, ErrorBody

engines_router = Router(tags=["harness-engines"])


_READ = APIKeyPermission.HARNESS_READ


def _catalog_unavailable() -> Status[ErrorBody]:
    """Answer an upstream catalog failure without its details.

    Provider responses can echo credential-bearing request context.
    """
    return Status(
        502,
        {
            "detail": "Engine model catalog is temporarily unavailable",
            "code": "provider_error",
        },
    )


@engines_router.get(
    "/harness/engines/",
    response={200: list[HarnessEngineOut], 401: dict, 403: dict, 404: dict},
    summary="List harness engines and personal connection status",
)
def list_harness_engines(request: HttpRequest) -> Answer[list[HarnessEngineOut]]:
    """Return available harnesses for the active organization and user."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)
    try:
        caller = common.member(request)
        rows = EngineCatalogService().list_engines(caller.org_id, caller.user.id)
        return Status(200, [HarnessEngineOut(**row) for row in rows])
    except (AuthenticationError, NotFoundError) as exc:
        return common.error_answer(exc, auth_status=401)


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
def list_engine_models(
    request: HttpRequest, engine_id: str
) -> Answer[list[EngineModelOut]]:
    """Return the selected-account-scoped engine catalog (also used by MCP)."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)
    try:
        caller = common.member(request)
        models = EngineCatalogService().list_models(
            engine_id, caller.org_id, caller.user.id
        )
        return Status(200, [engine_model_to_out(model) for model in models])
    except (AuthenticationError, NotFoundError, ValueError) as exc:
        return common.error_answer(exc, auth_status=401)
    except (ProviderAuthError, ProviderResponseError, ProviderTimeoutError):
        return _catalog_unavailable()
