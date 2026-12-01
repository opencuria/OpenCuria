"""Browser authorization flow: start with PKCE, bind the browser, consume state."""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode, urlparse

from django.conf import settings
from django.utils import timezone

from apps.credentials.exceptions import OAuthError
from apps.credentials.models import McpOAuthAuthorizationState
from common.utils import encrypt_value

from . import transport
from .discovery import discover, register_client, validated_scope
from .metadata import (
    is_safe_registration_url,
    registration_fingerprint,
    registration_metadata_safe,
    validate_oauth_server_url,
)
from .repositories import McpOAuthRepository

STATE_TTL = timedelta(minutes=10)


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


def callback_url() -> str:
    """Return the configured fixed callback URL or raise."""
    value = getattr(settings, "MCP_OAUTH_CALLBACK_URL", "")
    parsed = urlparse(value)
    loopback = parsed.hostname in {"localhost", "127.0.0.1"}
    if (
        not parsed.hostname
        or not parsed.netloc
        or (
            parsed.scheme != "https"
            and not (settings.DEBUG and loopback and parsed.scheme == "http")
        )
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path != "/api/v1/mcp-oauth/callback/"
    ):
        raise OAuthError("MCP_OAUTH_CALLBACK_URL must be a fixed valid callback")
    return value


def frontend_return_url() -> str:
    """Return the configured fixed frontend return URL or raise."""
    value = getattr(settings, "MCP_OAUTH_FRONTEND_RETURN_URL", "")
    parsed = urlparse(value)
    loopback = parsed.hostname in {"localhost", "127.0.0.1"}
    if (
        not parsed.hostname
        or not parsed.netloc
        or (
            parsed.scheme != "https"
            and not (settings.DEBUG and loopback and parsed.scheme == "http")
        )
        or parsed.username
        or parsed.password
        or parsed.query != "settings=credentials"
        or parsed.fragment
        or parsed.path != "/"
    ):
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


def start_flow(
    *,
    user,
    organization,
    service,
    organization_credential: bool,
    credential=None,
    credential_name: str = "",
) -> tuple[str, str, str]:
    """Discover provider metadata and persist a pending service-bound state."""
    if service.credential_type != "mcp_oauth":
        raise OAuthError("Credential service does not support OAuth")
    try:
        endpoint = validate_oauth_server_url(service.oauth_server_url)
    except ValueError:
        raise OAuthError("OAuth service endpoint is invalid") from None
    if endpoint != service.oauth_server_url:
        raise OAuthError("OAuth service endpoint is not normalized")
    callback = _validate_browser_flow_origins()
    with transport.flow_deadline():
        protected, metadata, resource = discover(endpoint)
        registration = register_client(endpoint, callback, protected, metadata)
    if (
        not isinstance(registration.authorization_endpoint, str)
        or not isinstance(registration.token_endpoint, str)
        or not is_safe_registration_url(registration.authorization_endpoint)
        or not is_safe_registration_url(registration.token_endpoint)
    ):
        raise OAuthError("OAuth registration endpoint must use valid HTTPS")
    if not registration_metadata_safe(
        registration,
        expected_url=endpoint,
        expected_issuer=metadata["issuer"],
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
    state, binding, verifier = (
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(64),
    )
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    scope = protected.get("_challenge_scope", "")
    if not scope:
        advertised = protected.get("scopes_supported") or []
        if advertised:
            if not isinstance(advertised, list) or any(
                not isinstance(item, str) for item in advertised
            ):
                raise OAuthError("MCP OAuth scopes_supported metadata is invalid")
            scope = validated_scope(" ".join(advertised))
    # Each flow leaves one row; expired and consumed rows go when flows start.
    McpOAuthRepository.purge_finished_states(now=timezone.now())
    McpOAuthRepository.create_state(
        state_hash=hashlib.sha256(state.encode()).hexdigest(),
        browser_binding_hash=hashlib.sha256(binding.encode()).hexdigest(),
        encrypted_code_verifier=encrypt_value(verifier),
        user=user,
        organization=organization,
        service=service,
        credential=credential,
        credential_name=(credential_name or "").strip()[:255],
        credential_server_url_snapshot=(
            credential.oauth_server_url if credential else ""
        ),
        reconnect_existing=credential is not None,
        registration_fingerprint=registration_fingerprint(registration),
        server_url=endpoint,
        resource=resource,
        issuer=metadata["issuer"],
        registration=registration,
        organization_credential=organization_credential,
        redirect_uri=callback,
        scope=scope,
        expires_at=timezone.now() + STATE_TTL,
    )
    params = {
        "response_type": "code",
        "client_id": registration.client_id,
        "redirect_uri": callback,
        "state": state,
        "code_challenge": challenge,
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
    if (
        not isinstance(raw_state, str)
        or not raw_state
        or not isinstance(binding, str)
        or not binding
    ):
        raise OAuthError("OAuth state is invalid or expired")
    row, matches = McpOAuthRepository.consume_state_and_match_binding(
        state_hash=hashlib.sha256(raw_state.encode()).hexdigest(),
        binding_hash=hashlib.sha256(binding.encode()).hexdigest(),
        now=timezone.now(),
    )
    if row is None or not matches:
        raise OAuthError("OAuth state is invalid or expired")
    return row
