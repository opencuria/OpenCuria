"""OAuth protocol endpoints: discovery, authorize, token, register, revoke.

Plain Django views, not REST API routes: their requests and errors follow
the OAuth RFCs (form bodies, ``error``/``error_description``), apps outside
OpenCuria call them without a session, and the web app's API contract does
not list them. Every endpoint answers within a few seconds; only authorize
may fetch a client's metadata document (bounded, see :mod:`.client_metadata`).
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from typing import Any

import structlog
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    JsonResponse,
)
from django.views.decorators.csrf import csrf_exempt
from ninja.throttling import AnonRateThrottle
from pydantic import JsonValue

from . import endpoints
from .errors import OAuthError
from .services.authorization import AuthorizationService
from .services.clients import ClientService
from .services.tokens import TokenService

log = structlog.get_logger(__name__)

#: Requests per client address and endpoint.
_RATES = {"authorize": "30/m", "token": "60/m", "register": "20/h", "revoke": "60/m"}


class _EndpointThrottle(AnonRateThrottle):
    """Limit one OAuth endpoint per client address."""

    def __init__(self, endpoint: str) -> None:
        self.scope = f"oauth-{endpoint}"
        super().__init__(_RATES[endpoint])


def _json(body: dict[str, Any], status: int = 200) -> JsonResponse:
    """Return a JSON response no cache keeps (tokens, errors, metadata)."""
    response = JsonResponse(body, status=status)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


def _error(error: OAuthError) -> JsonResponse:
    response = _json(
        {"error": error.error, "error_description": error.description},
        status=error.status,
    )
    if error.status == 401:
        response["WWW-Authenticate"] = 'Basic realm="OpenCuria"'
    return response


def _throttled(endpoint: str, request: HttpRequest) -> JsonResponse | None:
    """Return the 429 response when *request* exceeds the endpoint's rate."""
    throttle = _EndpointThrottle(endpoint)
    if throttle.allow_request(request):
        return None
    response = _error(
        OAuthError("slow_down", "Too many requests; retry later", status=429)
    )
    wait = throttle.wait()
    if wait is not None:
        response["Retry-After"] = str(int(wait) + 1)
    return response


def _form(request: HttpRequest) -> dict[str, str]:
    """Return the form fields of a token or revocation request.

    Raises:
        OAuthError: For other bodies and for HTTP Basic client credentials,
            which public clients never have.
    """
    content_type = request.content_type or ""
    if content_type != "application/x-www-form-urlencoded":
        raise OAuthError(
            "invalid_request",
            "Send the parameters as application/x-www-form-urlencoded",
        )
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("basic "):
        raise _basic_refused(authorization)
    return {key: request.POST.get(key, "") for key in request.POST}


def _basic_refused(authorization: str) -> OAuthError:
    """Explain why HTTP Basic client authentication is refused."""
    try:
        base64.b64decode(authorization[6:], validate=True)
    except (binascii.Error, ValueError):
        return OAuthError("invalid_client", "Malformed Basic credentials", status=401)
    return OAuthError(
        "invalid_client",
        "Clients are public: send client_id in the body without a secret",
        status=401,
    )


def _metadata(
    build: Callable[[], dict[str, Any]],
) -> Callable[[HttpRequest], HttpResponse]:
    def view(request: HttpRequest) -> HttpResponse:
        if request.method not in ("GET", "HEAD"):
            return HttpResponseNotAllowed(["GET", "HEAD"])
        response = JsonResponse(build())
        response["Cache-Control"] = "public, max-age=300"
        return response

    return view


#: ``/.well-known/oauth-protected-resource`` (with and without the MCP path).
protected_resource_metadata = _metadata(endpoints.protected_resource_metadata)
#: ``/.well-known/oauth-authorization-server``.
authorization_server_metadata = _metadata(endpoints.authorization_server_metadata)


def authorize(request: HttpRequest) -> HttpResponse:
    """Check an authorization request and send the browser on (RFC 6749 4.1.1)."""
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    if (throttled := _throttled("authorize", request)) is not None:
        return throttled
    params = {key: request.GET.get(key, "") for key in request.GET}
    return HttpResponseRedirect(AuthorizationService().start(params))


@csrf_exempt
def token(request: HttpRequest) -> HttpResponse:
    """Exchange a code or refresh token for tokens (RFC 6749 section 3.2)."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if (throttled := _throttled("token", request)) is not None:
        return throttled
    service = TokenService()
    try:
        form = _form(request)
        grant_type = form.get("grant_type", "")
        if grant_type == "authorization_code":
            issued = service.exchange_code(form)
        elif grant_type == "refresh_token":
            issued = service.refresh(form)
        else:
            raise OAuthError(
                "unsupported_grant_type",
                "grant_type must be authorization_code or refresh_token",
            )
    except OAuthError as error:
        log.info("oauth_token_refused", error=error.error)
        return _error(error)
    return _json(issued.response())


@csrf_exempt
def register(request: HttpRequest) -> HttpResponse:
    """Register a public client dynamically (RFC 7591)."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if (throttled := _throttled("register", request)) is not None:
        return throttled
    try:
        metadata: JsonValue = json.loads(request.body or b"null")
    except (UnicodeDecodeError, json.JSONDecodeError):
        metadata = None
    if not isinstance(metadata, dict):
        return _error(
            OAuthError("invalid_client_metadata", "Send a JSON object of metadata")
        )
    try:
        registration = ClientService().register(metadata)
    except OAuthError as error:
        return _error(error)
    log.info("oauth_client_registered", client_name=registration["client_name"])
    return _json(registration, status=201)


@csrf_exempt
def revoke(request: HttpRequest) -> HttpResponse:
    """Revoke a token and with it its grant (RFC 7009)."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if (throttled := _throttled("revoke", request)) is not None:
        return throttled
    try:
        TokenService().revoke(_form(request))
    except OAuthError as error:
        return _error(error)
    return _json({})
