"""Service-owned MCP OAuth API and fixed public callback endpoint."""

from __future__ import annotations

import json
import uuid
from typing import Literal
from urllib.parse import urlencode, urlparse

import structlog
from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from ninja import Router, Schema, Status

from apps.accounts.api_auth import (
    JWTAuth,
    authenticated_user,
    check_api_key_permission,
)
from apps.accounts.models import APIKeyPermission
from apps.credentials.exceptions import OAuthError
from apps.credentials.oauth.flow import frontend_return_url, state_cookie_name
from apps.credentials.oauth.service import ConnectionRequest, CredentialOAuthSvc
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id

log = structlog.get_logger(__name__)


class OAuthConnectIn(Schema):
    """Start an independent OAuth account or reconnect a credential."""

    name: str = ""
    organization_credential: bool = False


class OAuthConnectOut(Schema):
    """Where the browser authorizes a started MCP OAuth flow."""

    authorization_url: str
    status: Literal["pending"] = "pending"


class OAuthErrorOut(Schema):
    """Why an OAuth request was refused (``{detail, code}``)."""

    detail: str
    code: str


#: A refused start, or the missing API key scope.
Refusal = Status[OAuthErrorOut] | Status[dict[str, str]]


service_oauth_router = Router(tags=["credential-oauth"])
credential_oauth_router = Router(tags=["credential-oauth"])


def _start_response(
    authorization_url: str, binding: str, cookie_name: str
) -> HttpResponse:
    response = HttpResponse(
        json.dumps({"authorization_url": authorization_url, "status": "pending"}),
        content_type="application/json",
    )
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    response["Referrer-Policy"] = "no-referrer"
    callback_url: str = settings.MCP_OAUTH_CALLBACK_URL
    debug: bool = settings.DEBUG
    response.set_cookie(
        cookie_name,
        binding,
        max_age=600,
        httponly=True,
        secure=(not debug) or urlparse(callback_url).scheme == "https",
        samesite="Lax",
        path="/api/v1/mcp-oauth/callback/",
    )
    return response


def _begin(
    request: HttpRequest,
    payload: OAuthConnectIn,
    *,
    service_id: uuid.UUID | None = None,
    credential_id: uuid.UUID | None = None,
) -> HttpResponse | Status[OAuthErrorOut]:
    """Start the authorization and answer with its URL, or the refusal."""
    try:
        authorization_url, binding, cookie_name = CredentialOAuthSvc().start_connection(
            ConnectionRequest(
                user=authenticated_user(request),
                organization_id=get_organization_id(request),
                organization_credential=payload.organization_credential,
                service_id=service_id,
                credential_id=credential_id,
                name=payload.name,
                request_scheme="https" if request.is_secure() else "http",
                request_host=request.get_host(),
            )
        )
    except AuthenticationError as exc:
        return Status(403, OAuthErrorOut(detail=exc.message, code=exc.code))
    except NotFoundError as exc:
        return Status(404, OAuthErrorOut(detail=exc.message, code=exc.code))
    except ConflictError as exc:
        return Status(409, OAuthErrorOut(detail=exc.message, code=exc.code))
    except OAuthError as exc:
        return Status(400, OAuthErrorOut(detail=str(exc), code="oauth_error"))
    except Exception:
        # Interactive boundary: an unexpected failure is a refused start, and
        # its details stay in the server log.
        log.exception(
            "mcp_oauth_start_failed", service_id=str(service_id), secret_safe=True
        )
        detail = (
            "OAuth connection could not be started"
            if credential_id is None
            else "OAuth reconnection could not be started"
        )
        return Status(400, OAuthErrorOut(detail=detail, code="oauth_error"))
    return _start_response(authorization_url, binding, cookie_name)


# Connect and reconnect are interactive: API keys never start an authorization.
@service_oauth_router.post(
    "/{service_id}/oauth/connect/",
    auth=JWTAuth(),
    response={
        200: OAuthConnectOut,
        400: OAuthErrorOut,
        403: OAuthErrorOut,
        404: OAuthErrorOut,
        409: OAuthErrorOut,
    },
)
def connect(
    request: HttpRequest, service_id: uuid.UUID, payload: OAuthConnectIn
) -> HttpResponse | Status[OAuthErrorOut]:
    """Start a fresh service-scoped OAuth authorization transaction."""
    return _begin(request, payload, service_id=service_id)


@credential_oauth_router.post(
    "/{credential_id}/oauth/reconnect/",
    auth=JWTAuth(),
    response={
        200: OAuthConnectOut,
        400: OAuthErrorOut,
        403: OAuthErrorOut,
        404: OAuthErrorOut,
        409: OAuthErrorOut,
    },
)
def reconnect(
    request: HttpRequest, credential_id: uuid.UUID, payload: OAuthConnectIn
) -> HttpResponse | Status[OAuthErrorOut]:
    """Reconnect one explicit personal or organization credential row."""
    return _begin(request, payload, credential_id=credential_id)


@credential_oauth_router.delete(
    "/{credential_id}/oauth/disconnect/",
    response={
        204: None,
        403: OAuthErrorOut,
        404: OAuthErrorOut,
        409: OAuthErrorOut,
    },
)
def disconnect(
    request: HttpRequest, credential_id: uuid.UUID
) -> Status[None] | Refusal:
    """Clear OAuth grant material while preserving workspace attachments."""
    if not check_api_key_permission(request, APIKeyPermission.CREDENTIALS_WRITE):
        return api_key_permission_denied(APIKeyPermission.CREDENTIALS_WRITE.value)
    try:
        org_id = get_organization_id(request)
        CredentialOAuthSvc().disconnect(
            credential_id=credential_id,
            user=authenticated_user(request),
            organization_id=org_id,
        )
        return Status(204, None)
    except AuthenticationError as exc:
        return Status(403, OAuthErrorOut(detail=exc.message, code=exc.code))
    except NotFoundError:
        return Status(
            404, OAuthErrorOut(detail="OAuth credential not found", code="not_found")
        )


def callback(request: HttpRequest) -> HttpResponse:
    """Complete a one-use callback and redirect only to the fixed frontend."""
    try:
        target = frontend_return_url()
    except OAuthError:
        return HttpResponse("OAuth callback is not configured", status=500)
    raw_state = request.GET.get("state", "")
    cookie_name = state_cookie_name(raw_state) if raw_state else ""
    binding = request.COOKIES.get(cookie_name, "") if cookie_name else ""
    outcome, credential_id = "error", ""
    try:
        credential_id = str(
            CredentialOAuthSvc().complete_authorization(
                raw_state=raw_state,
                binding=binding,
                code=request.GET.get("code", ""),
                error=request.GET.get("error", ""),
            )
        )
        outcome = "connected"
    except Exception:
        # Public callback boundary: every failure redirects with an error and
        # its details stay in the server log.
        log.warning("mcp_oauth_callback_failed", exc_info=True, secret_safe=True)
        outcome = "error"
    params = {"oauth_result": outcome}
    if credential_id and outcome == "connected":
        params["credential_id"] = credential_id
    response = HttpResponseRedirect(
        target + ("&" if "?" in target else "?") + urlencode(params)
    )
    if cookie_name:
        response.delete_cookie(cookie_name, path="/api/v1/mcp-oauth/callback/")
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    return response
