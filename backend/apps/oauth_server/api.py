"""REST endpoints of the web app: the consent page and connected apps.

JWT sessions only: neither API keys nor OAuth tokens may approve apps or
manage them. The OAuth protocol endpoints themselves are in :mod:`.views`.
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router
from ninja.responses import Status

from apps.accounts.api_auth import JWTAuth, authenticated_user
from common.exceptions import NotFoundError

from . import endpoints
from .schemas import (
    ConnectedAppOut,
    ConnectedAppsOut,
    ConsentDecisionIn,
    ConsentDecisionOut,
    ConsentOut,
)
from .services.authorization import AuthorizationService
from .services.connected_apps import ConnectedAppService

oauth_router = Router(tags=["oauth"])
connected_apps_router = Router(tags=["auth"])

#: Error responses carry a message and a machine-readable code.
ErrorBody = dict[str, str]

_EXPIRED: ErrorBody = {
    "detail": "This sign-in request expired or was answered. Start it again in "
    "the app.",
    "code": "not_found",
}


@oauth_router.get(
    "/requests/{request_id}/",
    response={200: ConsentOut, 404: dict},
    auth=JWTAuth(),
    summary="Show an authorization request",
)
def get_consent(
    request: HttpRequest, request_id: uuid.UUID
) -> Status[ConsentOut] | Status[ErrorBody]:
    """Return what an app asks the signed-in user to approve."""
    authenticated_user(request)
    try:
        consent = AuthorizationService().consent(request_id)
    except NotFoundError:
        return Status(404, _EXPIRED)
    return Status(
        200,
        ConsentOut(
            request_id=consent.request_id,
            client_name=consent.client_name,
            client_host=consent.client_host,
            redirect_host=consent.redirect_host,
            loopback_only=consent.loopback_only,
            scopes=consent.scopes,
            expires_at=consent.expires_at,
        ),
    )


@oauth_router.post(
    "/requests/{request_id}/decision/",
    response={200: ConsentDecisionOut, 404: dict},
    auth=JWTAuth(),
    summary="Approve or deny an authorization request",
)
def decide_consent(
    request: HttpRequest, request_id: uuid.UUID, payload: ConsentDecisionIn
) -> Status[ConsentDecisionOut] | Status[ErrorBody]:
    """Record the user's decision and return the app's URL to continue at."""
    user = authenticated_user(request)
    try:
        url = AuthorizationService().decide(request_id, user, approve=payload.approve)
    except NotFoundError:
        return Status(404, _EXPIRED)
    return Status(200, ConsentDecisionOut(redirect_url=url))


@connected_apps_router.get(
    "/connected-apps/",
    response=ConnectedAppsOut,
    auth=JWTAuth(),
    summary="List connected apps",
)
def list_connected_apps(request: HttpRequest) -> ConnectedAppsOut:
    """Return the MCP endpoint's URL and the apps connected to the account."""
    apps = ConnectedAppService().list(authenticated_user(request))
    return ConnectedAppsOut(
        mcp_url=endpoints.mcp_resource(),
        apps=[
            ConnectedAppOut(
                id=app.id,
                name=app.name,
                host=app.host,
                created_at=app.created_at,
                last_used_at=app.last_used_at,
            )
            for app in apps
        ],
    )


@connected_apps_router.delete(
    "/connected-apps/{grant_id}/",
    response={204: None, 404: dict},
    auth=JWTAuth(),
    summary="Disconnect an app",
)
def revoke_connected_app(
    request: HttpRequest, grant_id: uuid.UUID
) -> Status[None] | Status[ErrorBody]:
    """End an app's access to the account at once."""
    try:
        ConnectedAppService().revoke(authenticated_user(request), grant_id)
    except NotFoundError:
        return Status(404, {"detail": "Connected app not found.", "code": "not_found"})
    return Status(204, None)
