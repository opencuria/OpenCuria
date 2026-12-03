"""Browser authorization flow: start with PKCE, bind the browser, consume state."""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import ParseResult, urlencode, urlparse

from django.conf import settings
from django.utils import timezone

from apps.accounts.models import User
from apps.credentials.exceptions import OAuthError
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
)
from apps.organizations.models import Organization
from common.utils import encrypt_value

from . import transport
from .discovery import (
    JsonObject,
    discover,
    metadata_text,
    register_client,
    validated_scope,
)
from .metadata import (
    is_safe_registration_url,
    registration_fingerprint,
    registration_metadata_safe,
    validate_oauth_server_url,
)
from .repositories import AuthorizationStateValues, McpOAuthRepository

STATE_TTL = timedelta(minutes=10)
CALLBACK_PATH = "/api/v1/mcp-oauth/callback/"


@dataclass(frozen=True)
class FlowTarget:
    """Who authorizes which OAuth service, and the credential a reconnect renews."""

    user: User
    organization: Organization
    service: CredentialService
    organization_credential: bool
    credential: Credential | None = None
    credential_name: str = ""


def validate_browser_request_origin(*, request_scheme: str, request_host: str) -> None:
    """Require the browser API request to share configured callback origin."""
    callback = urlparse(callback_url())
    host = urlparse(f"//{request_host}")
    if (
        request_scheme != callback.scheme
        or (host.hostname or "").lower() != (callback.hostname or "").lower()
    ):
        raise OAuthError(
            "OAuth browser API requests must use the configured callback "
            "hostname and scheme"
        )


def _is_fixed_app_url(parsed: ParseResult, *, path: str, query: str) -> bool:
    """Whether *parsed* is HTTPS (HTTP on loopback in DEBUG) with *path*/*query*."""
    if not parsed.hostname or not parsed.netloc:
        return False
    loopback = parsed.hostname in {"localhost", "127.0.0.1"}
    if parsed.scheme != "https" and not (
        settings.DEBUG and loopback and parsed.scheme == "http"
    ):
        return False
    if parsed.username or parsed.password or parsed.fragment:
        return False
    return parsed.path == path and parsed.query == query


def callback_url() -> str:
    """Return the configured fixed callback URL or raise."""
    value: str = getattr(settings, "MCP_OAUTH_CALLBACK_URL", "")
    if not _is_fixed_app_url(urlparse(value), path=CALLBACK_PATH, query=""):
        raise OAuthError("MCP_OAUTH_CALLBACK_URL must be a fixed valid callback")
    return value


def frontend_return_url() -> str:
    """Return the configured fixed frontend return URL or raise."""
    value: str = getattr(settings, "MCP_OAUTH_FRONTEND_RETURN_URL", "")
    if not _is_fixed_app_url(urlparse(value), path="/", query="settings=credentials"):
        raise OAuthError(
            "MCP_OAUTH_FRONTEND_RETURN_URL must be a fixed safe "
            "'/?settings=credentials' URL"
        )
    return value


def _validate_browser_flow_origins() -> str:
    """Require the frontend and callback to share a cookie-compatible host."""
    callback_url_value = callback_url()
    callback = urlparse(callback_url_value)
    frontend = urlparse(frontend_return_url())
    if (
        callback.scheme != frontend.scheme
        or not callback.hostname
        or callback.hostname.lower().rstrip(".")
        != (frontend.hostname or "").lower().rstrip(".")
    ):
        raise OAuthError(
            "MCP OAuth frontend and callback must use the same hostname and "
            "scheme so the browser-binding cookie is sent"
        )
    return callback_url_value


def state_cookie_name(state: str) -> str:
    """Return the browser-binding cookie name of one authorization state."""
    return "mcp_oauth_" + hashlib.sha256(state.encode()).hexdigest()[:24]


def _flow_endpoint(service: CredentialService) -> str:
    """Return the normalized MCP endpoint of an OAuth service, else raise."""
    if service.credential_type != "mcp_oauth":
        raise OAuthError("Credential service does not support OAuth")
    try:
        endpoint = validate_oauth_server_url(service.oauth_server_url)
    except ValueError:
        raise OAuthError("OAuth service endpoint is invalid") from None
    if endpoint != service.oauth_server_url:
        raise OAuthError("OAuth service endpoint is not normalized")
    return endpoint


def _check_registration(
    registration: McpOAuthClientRegistration,
    *,
    endpoint: str,
    issuer: str,
    callback: str,
) -> None:
    """Require HTTPS endpoints and intact metadata of the client registration."""
    endpoints = (registration.authorization_endpoint, registration.token_endpoint)
    if not all(
        isinstance(url, str) and is_safe_registration_url(url) for url in endpoints
    ):
        raise OAuthError("OAuth registration endpoint must use valid HTTPS")
    if not registration_metadata_safe(
        registration,
        expected_url=endpoint,
        expected_issuer=issuer,
        expected_callback=callback,
    ):
        raise OAuthError("OAuth registration metadata is invalid")
    try:
        transport.validate_endpoint(registration.authorization_endpoint)
        transport.validate_endpoint(registration.token_endpoint)
        if registration.registration_endpoint:
            transport.validate_endpoint(registration.registration_endpoint)
    except OAuthError:
        raise OAuthError("OAuth registration endpoint must use valid HTTPS") from None


def _flow_scope(protected: JsonObject) -> str:
    """Return the scope to request: the 401 challenge's, else the advertised one."""
    scope = protected.get("_challenge_scope", "")
    if isinstance(scope, str) and scope:
        return scope
    advertised = protected.get("scopes_supported") or []
    if not advertised:
        return ""
    if not isinstance(advertised, list) or any(
        not isinstance(item, str) for item in advertised
    ):
        raise OAuthError("MCP OAuth scopes_supported metadata is invalid")
    return validated_scope(" ".join(str(item) for item in advertised))


def _code_challenge(verifier: str) -> str:
    """Return the PKCE S256 challenge of *verifier*."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def start_flow(target: FlowTarget) -> tuple[str, str, str]:
    """Discover provider metadata and persist a pending service-bound state.

    Returns the authorization URL, the browser binding and its cookie name.
    """
    endpoint = _flow_endpoint(target.service)
    callback = _validate_browser_flow_origins()
    with transport.flow_deadline():
        protected, metadata, resource = discover(endpoint)
        registration = register_client(endpoint, callback, metadata)
    issuer = metadata_text(metadata, "issuer")
    _check_registration(
        registration, endpoint=endpoint, issuer=issuer, callback=callback
    )
    state, binding, verifier = (
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(64),
    )
    scope = _flow_scope(protected)
    credential = target.credential
    # Each flow leaves one row; expired and consumed rows go when flows start.
    McpOAuthRepository.purge_finished_states(now=timezone.now())
    McpOAuthRepository.create_state(
        AuthorizationStateValues(
            state_hash=hashlib.sha256(state.encode()).hexdigest(),
            browser_binding_hash=hashlib.sha256(binding.encode()).hexdigest(),
            encrypted_code_verifier=encrypt_value(verifier),
            user=target.user,
            organization=target.organization,
            service=target.service,
            credential=credential,
            credential_name=target.credential_name.strip()[:255],
            credential_server_url_snapshot=(
                credential.oauth_server_url if credential else ""
            ),
            reconnect_existing=credential is not None,
            registration_fingerprint=registration_fingerprint(registration),
            server_url=endpoint,
            resource=resource,
            issuer=issuer,
            registration=registration,
            organization_credential=target.organization_credential,
            redirect_uri=callback,
            scope=scope,
            expires_at=timezone.now() + STATE_TTL,
        )
    )
    params = {
        "response_type": "code",
        "client_id": registration.client_id,
        "redirect_uri": callback,
        "state": state,
        "code_challenge": _code_challenge(verifier),
        "code_challenge_method": "S256",
        "resource": resource,
    }
    if scope:
        params["scope"] = scope
    authorization_url = (
        registration.authorization_endpoint
        + ("&" if "?" in registration.authorization_endpoint else "?")
        + urlencode(params)
    )
    return authorization_url, binding, state_cookie_name(state)


def consume_callback_state(raw_state: str, binding: str) -> McpOAuthAuthorizationState:
    """Consume state once and accept only the supplied matching cookie hash."""
    if not raw_state or not binding:
        raise OAuthError("OAuth state is invalid or expired")
    row, matches = McpOAuthRepository.consume_state_and_match_binding(
        state_hash=hashlib.sha256(raw_state.encode()).hexdigest(),
        binding_hash=hashlib.sha256(binding.encode()).hexdigest(),
        now=timezone.now(),
    )
    if row is None or not matches:
        raise OAuthError("OAuth state is invalid or expired")
    return row
