"""REST adapter for provider-account management and device OAuth.

Services own account policy and mutations. This adapter only checks transport
permissions, resolves organization context and maps results to HTTP schemas.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TypeVar

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.provider_accounts.management import ProviderAccountManagementService
from apps.harness.provider_accounts.oauth import ProviderOAuthService
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.base import ProviderError
from apps.harness.schemas import (
    ChatGPTOAuthCancelIn,
    ChatGPTOAuthStartIn,
    ChatGPTOAuthStartOut,
    ChatGPTOAuthStatusOut,
    ProviderAccountIn,
    ProviderAccountOut,
    ProviderSelectionIn,
)
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, NotFoundError
from common.request_context import get_organization_id

from . import common
from .common import Answer, ErrorBody

provider_accounts_router = Router(tags=["harness"])

_Body = TypeVar("_Body")

_PROVIDERS = APIKeyPermission.HARNESS_PROVIDERS

#: Errors account changes answer (403, 404, 400); deletes and selections
#: answer only ValueError as 400, OAuth flows ValueError and TypeError.
_ACCOUNT_ERRORS = (AuthenticationError, NotFoundError, ValueError, TypeError, KeyError)
_CHOICE_ERRORS = (AuthenticationError, NotFoundError, ValueError)
_OAUTH_ERRORS = (AuthenticationError, NotFoundError, ValueError, TypeError)


def _provider_failed() -> Status[ErrorBody]:
    """Answer an upstream OAuth failure without its (secret-bearing) details."""
    return Status(
        502,
        {"detail": "ChatGPT OAuth provider request failed", "code": "provider_error"},
    )


def _as_member(
    request: HttpRequest,
    act: Callable[[common.Member], Status[_Body]],
    errors: tuple[type[Exception], ...],
) -> Answer[_Body]:
    """Run an account action for an active member, answering *errors*."""
    try:
        return act(common.member(request))
    except errors as exc:
        return common.error_answer(exc)


@provider_accounts_router.get(
    "/provider-config/accounts/",
    response={200: list[ProviderAccountOut], 401: dict, 403: dict, 404: dict},
    summary="List visible connected provider accounts",
)
def list_provider_accounts(request: HttpRequest) -> Answer[list[ProviderAccountOut]]:
    """List connected private/shared accounts visible to the current user."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)

    def act(caller: common.Member) -> Status[list[ProviderAccountOut]]:
        rows = ProviderAccountManagementService().list_connected_accounts(
            caller.org_id, int(caller.user.id)
        )
        return Status(200, [ProviderAccountOut(**row) for row in rows])

    return _as_member(request, act, (AuthenticationError, NotFoundError))


@provider_accounts_router.post(
    "/provider-config/accounts/{provider}/",
    response={201: ProviderAccountOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Create a named provider account",
)
def create_provider_account(
    request: HttpRequest, provider: str, payload: ProviderAccountIn
) -> Answer[ProviderAccountOut]:
    """Create one private account or an admin-created org-shared account."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)

    def act(caller: common.Member) -> Status[ProviderAccountOut]:
        row = ProviderAccountManagementService().create_account(
            organization_id=caller.org_id,
            user=caller.user,
            provider=provider,
            payload=payload.model_dump(exclude_unset=True),
        )
        return Status(201, ProviderAccountOut(**row))

    return _as_member(request, act, _ACCOUNT_ERRORS)


@provider_accounts_router.put(
    "/provider-config/accounts/{provider}/{account_id}/",
    response={200: ProviderAccountOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Update a named provider account",
)
def update_provider_account(
    request: HttpRequest,
    provider: str,
    account_id: uuid.UUID,
    payload: ProviderAccountIn,
) -> Answer[ProviderAccountOut]:
    """Update an exact visible account after verifying its provider."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)

    def act(caller: common.Member) -> Status[ProviderAccountOut]:
        row = ProviderAccountManagementService().update_account(
            organization_id=caller.org_id,
            user=caller.user,
            provider=provider,
            payload=payload.model_dump(exclude_unset=True),
            account_id=account_id,
        )
        return Status(200, ProviderAccountOut(**row))

    return _as_member(request, act, _ACCOUNT_ERRORS)


@provider_accounts_router.delete(
    "/provider-config/accounts/{provider}/{account_id}/",
    response={204: None, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Delete a named provider account",
)
def delete_provider_account(
    request: HttpRequest, provider: str, account_id: uuid.UUID
) -> Answer[None]:
    """Delete only the exact account when visible and manageable."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)

    def act(caller: common.Member) -> Status[None]:
        ProviderAccountManagementService().delete_account(
            caller.org_id, int(caller.user.id), provider, account_id
        )
        return Status(204, None)

    return _as_member(request, act, _CHOICE_ERRORS)


@provider_accounts_router.put(
    "/provider-config/selection/{provider}/",
    response={204: None, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Select the active provider account for this user and organization",
)
def select_provider_account(
    request: HttpRequest, provider: str, payload: ProviderSelectionIn
) -> Answer[None]:
    """Select one visible account or explicitly select no account."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)

    def act(caller: common.Member) -> Status[None]:
        ProviderAccountService().select_account(
            caller.org_id, int(caller.user.id), provider, payload.account_id
        )
        return Status(204, None)

    return _as_member(request, act, _CHOICE_ERRORS)


@provider_accounts_router.post(
    "/provider-config/providers/chatgpt/oauth/start/",
    response={
        200: ChatGPTOAuthStartOut,
        400: dict,
        401: dict,
        403: dict,
        404: dict,
        502: dict,
    },
    summary="Start ChatGPT device OAuth flow",
)
async def start_chatgpt_oauth(
    request: HttpRequest, payload: ChatGPTOAuthStartIn
) -> Answer[ChatGPTOAuthStartOut]:
    """Start an isolated durable ChatGPT flow for the current user."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)
    try:
        result = await ProviderOAuthService().start(
            organization_id=get_organization_id(request),
            user=authenticated_user(request),
            label=payload.label,
            shared=payload.shared,
            account_id=payload.account_id,
        )
        return Status(200, ChatGPTOAuthStartOut(**result))
    except _OAUTH_ERRORS as exc:
        return common.error_answer(exc)
    except ProviderError:
        return _provider_failed()


def _status_answer(result: dict[str, str]) -> Answer[ChatGPTOAuthStatusOut]:
    """Answer a polled flow: 404 without a flow, 410 once expired."""
    if result["status"] == "no_flow":
        return Status(
            404,
            {**result, "detail": "No pending ChatGPT OAuth flow", "code": "no_flow"},
        )
    if result["status"] == "expired":
        return Status(410, result)
    return Status(200, ChatGPTOAuthStatusOut.model_validate(result))


@provider_accounts_router.get(
    "/provider-config/providers/chatgpt/oauth/status/",
    response={
        200: ChatGPTOAuthStatusOut,
        400: dict,
        401: dict,
        403: dict,
        404: dict,
        410: dict,
        502: dict,
    },
    summary="Poll ChatGPT device OAuth status (single attempt)",
)
async def poll_chatgpt_oauth_status(
    request: HttpRequest, flow_id: uuid.UUID
) -> Answer[ChatGPTOAuthStatusOut]:
    """Poll one user's flow once; flow IDs are private to their creator."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)
    try:
        result = await ProviderOAuthService().status(
            organization_id=get_organization_id(request),
            user=authenticated_user(request),
            flow_id=flow_id,
        )
        return _status_answer(result)
    except _OAUTH_ERRORS as exc:
        return common.error_answer(exc)
    except ProviderError:
        return _provider_failed()


@provider_accounts_router.post(
    "/provider-config/providers/chatgpt/oauth/cancel/",
    response={204: None, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Cancel one pending ChatGPT OAuth flow",
)
async def cancel_chatgpt_oauth(
    request: HttpRequest, payload: ChatGPTOAuthCancelIn
) -> Answer[None]:
    """Cancel the caller's explicitly identified OAuth flow."""
    if not check_api_key_permission(request, _PROVIDERS):
        return api_key_permission_denied(_PROVIDERS.value)
    try:
        cancelled = await sync_to_async(ProviderOAuthService().cancel)(
            organization_id=get_organization_id(request),
            user=authenticated_user(request),
            flow_id=payload.flow_id,
        )
    except _OAUTH_ERRORS as exc:
        return common.error_answer(exc)
    if not cancelled:
        return Status(404, {"detail": "No pending OAuth flow", "code": "no_flow"})
    return Status(204, None)
