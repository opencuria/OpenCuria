"""URL configuration for opencuria backend."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TypeVar

import structlog
from django.contrib import admin
from django.db import InterfaceError, OperationalError
from django.http import HttpRequest, HttpResponse
from django.urls import path

from apps.accounts.api import auth_router
from apps.accounts.api_auth import APIKeyBearer, APIKeyInHeader, JWTAuth
from apps.credentials.api.credentials import (
    credential_router,
    credential_service_router,
    org_credential_service_router,
)
from apps.credentials.api.oauth import (
    callback as mcp_oauth_callback,
)
from apps.credentials.api.oauth import credential_oauth_router, service_oauth_router
from apps.harness.api.commit_messages import commit_message_router
from apps.harness.api.conversations import conversation_router
from apps.harness.api.engines import engines_router
from apps.harness.api.logins import login_router
from apps.harness.api.provider_accounts import provider_accounts_router
from apps.harness.api.scheduled_messages import scheduled_message_router
from apps.harness.api.sessions import session_router
from apps.harness.api.settings import settings_router
from apps.harness.api.voice import voice_router, voice_settings_router
from apps.instance.api import instance_router
from apps.licensing.api import licensing_router
from apps.mobile_apps.api import app_router
from apps.notifications.api import notification_router
from apps.oauth_server import endpoints as oauth_endpoints
from apps.oauth_server import views as oauth_views
from apps.oauth_server.api import connected_apps_router, oauth_router
from apps.organizations.api.invitations import invitation_router
from apps.organizations.api.member_profile import member_profile_router
from apps.organizations.api.members import member_router
from apps.organizations.api.organizations import org_router
from apps.plugins.api import plugin_router, skill_router
from apps.previews.api import preview_router
from apps.runners.api.git import git_router
from apps.runners.api.image_definitions import image_definition_router
from apps.runners.api.images import (
    captured_image_router,
    image_instance_router,
    workspace_image_instance_router,
)
from apps.runners.api.interactive_sessions import interactive_session_router
from apps.runners.api.processes import process_router
from apps.runners.api.runners import runner_router
from apps.runners.api.workspace_plugins import workspace_plugin_router
from apps.runners.api.workspaces import workspace_router
from apps.scheduled_tasks.api import scheduled_task_router
from apps.workspace_files.api import workspace_file_router
from common.database_outages import AWAY_DETAIL, AWAY_RETRY_AFTER, DATABASE_AWAY
from common.exceptions import InvalidRequestError, ServiceUnavailableError
from common.schemas import HealthOut, VersionOut
from common.versions import installed_version
from config.openapi import ContractNinjaAPI

log = structlog.get_logger(__name__)

_Answer = TypeVar("_Answer")

api = ContractNinjaAPI(
    title="opencuria API",
    version="1.0.0",
    urls_namespace="api",
    auth=[JWTAuth(), APIKeyBearer(), APIKeyInHeader()],
)


@api.exception_handler(ServiceUnavailableError)
def service_unavailable(
    request: HttpRequest, exc: ServiceUnavailableError
) -> HttpResponse:
    """Report an unreachable backend process as retryable on every endpoint."""
    return api.create_response(
        request, {"detail": exc.message, "code": exc.code}, status=503
    )


@api.exception_handler(OperationalError)
@api.exception_handler(InterfaceError)
def database_away(request: HttpRequest, exc: Exception) -> HttpResponse:
    """Answer like a gateway whose server is away.

    The connection broke or the database is down: what the request did is as
    uncertain as without an answer. Clients repeat what may arrive twice. A code
    would mark a refusal of the server, after which they do not repeat reads.
    """
    log.error("api_database_away", exc_info=exc, secret_safe=True)
    response = api.create_response(request, {"detail": AWAY_DETAIL}, status=503)
    response["Retry-After"] = str(AWAY_RETRY_AFTER)
    return response


_View = Callable[[HttpRequest], HttpResponse]


def _or_database_away(view: _View) -> _View:
    """Return a view outside the API that answers an outage as the API does."""

    @functools.wraps(view)
    def answered(request: HttpRequest) -> HttpResponse:
        try:
            return view(request)
        except DATABASE_AWAY as exc:
            return database_away(request, exc)

    return answered


@api.exception_handler(InvalidRequestError)
def invalid_request(request: HttpRequest, exc: InvalidRequestError) -> HttpResponse:
    """Report missing or malformed request context as a client error."""
    return api.create_response(
        request, {"detail": exc.message, "code": exc.code}, status=400
    )


# ---------------------------------------------------------------------------
# Health check and version (unauthenticated)
# ---------------------------------------------------------------------------


def _to_anyone(answer: Callable[[], _Answer]) -> Callable[[HttpRequest], _Answer]:
    """Return the view of an endpoint that answers every request the same."""

    @functools.wraps(answer)
    def view(request: HttpRequest) -> _Answer:  # noqa: ARG001 -- Ninja view
        return answer()

    return view


@api.get("/health/", auth=None, tags=["health"], response=HealthOut)
@_to_anyone
def health_check() -> HealthOut:
    """Answer load balancers and monitoring that the API is up."""
    return HealthOut(status="ok")


@api.get("/version/", auth=None, tags=["health"], response=VersionOut)
@_to_anyone
def version() -> VersionOut:
    """Tell clients and installers which version answers them."""
    installed = installed_version()
    return VersionOut(version=str(installed), major=installed.major)


api.add_router("/auth/", auth_router)
api.add_router("/notifications/", notification_router)
api.add_router("/auth/", member_profile_router)
api.add_router("/auth/", connected_apps_router)
api.add_router("/oauth/", oauth_router)
api.add_router("/organizations/", org_router)
api.add_router("/organizations/", member_router)
api.add_router("/invitations/", invitation_router)
api.add_router("/licensing/", licensing_router)
api.add_router("/instance/", instance_router)
api.add_router("/runners/", runner_router)
api.add_router("/workspaces/", workspace_router)
api.add_router("/workspaces/", workspace_plugin_router)
api.add_router("/workspaces/", interactive_session_router)
api.add_router("/workspaces/", process_router)
api.add_router("/workspaces/", workspace_image_instance_router)
api.add_router("/workspaces/", git_router)
api.add_router("/workspaces/", commit_message_router)
api.add_router("/workspaces/", voice_router)
api.add_router("/workspaces/", login_router)
api.add_router("/workspaces/", workspace_file_router)
api.add_router("/voice/", voice_settings_router)
api.add_router("/image-instances/", image_instance_router)
api.add_router("/captured-images/", captured_image_router)
api.add_router("/credential-services/", credential_service_router)
api.add_router("/credential-services/", service_oauth_router)
api.add_router("/credentials/", credential_router)
api.add_router("/credentials/", credential_oauth_router)
api.add_router("/skills/", skill_router)
api.add_router("/", session_router)
api.add_router("/", scheduled_message_router)
api.add_router("/", conversation_router)
api.add_router("/", settings_router)
api.add_router("/", provider_accounts_router)
api.add_router("/", engines_router)
api.add_router("/", scheduled_task_router)
api.add_router("/org-credential-services/", org_credential_service_router)
api.add_router("/image-definitions/", image_definition_router)
api.add_router("/plugins/", plugin_router)
api.add_router("/apps/", app_router)
api.add_router("/previews/", preview_router)


def _route(public_path: str) -> str:
    """Return a Django URL pattern for an absolute path."""
    return public_path.lstrip("/")


#: The OAuth server's protocol endpoints and discovery documents (RFC 8414,
#: RFC 9728), outside the REST API's contract.
oauth_patterns = [
    path(
        _route(oauth_endpoints.AUTHORIZATION_SERVER_PATH),
        oauth_views.authorization_server_metadata,
    ),
    path(
        _route(oauth_endpoints.PROTECTED_RESOURCE_PATH),
        oauth_views.protected_resource_metadata,
    ),
    path(
        _route(oauth_endpoints.PROTECTED_RESOURCE_PATH + oauth_endpoints.MCP_PATH),
        oauth_views.protected_resource_metadata,
    ),
    path(
        _route(oauth_endpoints.AUTHORIZE_PATH), _or_database_away(oauth_views.authorize)
    ),
    path(_route(oauth_endpoints.EXCHANGE_PATH), _or_database_away(oauth_views.token)),
    path(
        _route(oauth_endpoints.REGISTER_PATH), _or_database_away(oauth_views.register)
    ),
    path(_route(oauth_endpoints.REVOKE_PATH), _or_database_away(oauth_views.revoke)),
]

urlpatterns = [
    *oauth_patterns,
    path("api/v1/mcp-oauth/callback/", mcp_oauth_callback, name="mcp_oauth_callback"),
    path("admin/", admin.site.urls),
    path("api/v1/", api.urls),
]
