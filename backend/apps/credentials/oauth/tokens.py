"""Token endpoint calls, grant payloads and refresh-on-use of MCP OAuth grants."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import quote_plus, urlparse

import httpx
import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone
from pydantic import JsonValue
from typing_extensions import override

from apps.credentials.exceptions import McpOAuthUnauthorizedError, OAuthError
from apps.credentials.models import (
    Credential,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
)
from common.utils import decrypt_value, encrypt_value

from . import transport
from .discovery import validated_scope
from .metadata import GrantMetadata, grant_metadata
from .repositories import McpOAuthRepository

log = structlog.get_logger(__name__)

#: A token endpoint's JSON answer.
TokenResponse = dict[str, JsonValue]

#: Refresh this long before expiry so requests never carry an expiring token.
REFRESH_MARGIN = timedelta(seconds=60)
#: How long one worker owns a token refresh before another may take over.
REFRESH_LEASE = timedelta(seconds=transport.REQUEST_SECONDS + 5)
#: How long a request waits for another worker's refresh of an expired token.
REFRESH_WAIT_SECONDS = REFRESH_LEASE.total_seconds()
REFRESH_POLL_SECONDS = 0.25
#: Grant field naming the end of a running refresh (never a secret).
_LEASE_FIELD = "refresh_lease_until"


def _request_basic_token(
    url: str, data: dict[str, str], auth: tuple[str, str]
) -> tuple[int, dict[str, str], JsonValue]:
    # RFC 6749 section 2.3.1 applies application/x-www-form-urlencoded
    # encoding to each credential separately before joining with a colon.
    pair = f"{quote_plus(auth[0], safe='')}:{quote_plus(auth[1], safe='')}"
    encoded = base64.b64encode(pair.encode()).decode("ascii")
    return transport.request(
        "POST",
        url,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {encoded}",
        },
    )


def post_token(
    url: str,
    form: dict[str, str],
    *,
    auth: tuple[str, str] | None = None,
    post_client_secret: str = "",
) -> TokenResponse:
    """POST to a token endpoint; an ``invalid_grant`` error is returned."""
    data = dict(form)
    if post_client_secret:
        data["client_secret"] = post_client_secret
    if auth is not None:
        status, _, result = _request_basic_token(url, data, auth)
    else:
        status, _, result = transport.request(
            "POST",
            url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    if status >= 400:
        if isinstance(result, dict) and result.get("error") == "invalid_grant":
            return result
        raise OAuthError("OAuth token request failed")
    if not isinstance(result, dict):
        raise OAuthError("OAuth token response is invalid")
    return result


def client_auth(
    registration: McpOAuthClientRegistration,
) -> tuple[tuple[str, str] | None, str]:
    """Return HTTP Basic credentials or a POSTed secret for the token endpoint."""
    method = registration.token_endpoint_auth_method
    secret = (
        decrypt_value(registration.encrypted_client_secret)
        if registration.encrypted_client_secret
        else ""
    )
    if method == "none":
        return None, ""
    if method == "client_secret_basic" and secret:
        return (registration.client_id, secret), ""
    if method == "client_secret_post" and secret:
        return None, secret
    raise OAuthError("OAuth client credentials are unavailable")


_TOKEN_IDENTITY_FIELDS = (
    "id_token",
    "account_id",
    "user_id",
    "workspace_id",
    "workspace_name",
    "email_domain",
)


def _token_identity(token: TokenResponse) -> dict[str, str]:
    """Return the identity claims a token response names as strings."""
    identity: dict[str, str] = {}
    for key in _TOKEN_IDENTITY_FIELDS:
        value = token.get(key)
        if isinstance(value, str):
            identity[key] = value
    return identity


def _validated_token_scope(token: TokenResponse, fallback: str = "") -> str:
    """Return a bounded scope from token response or the prior grant."""
    if "scope" not in token:
        return fallback
    scope = token["scope"]
    if not isinstance(scope, str):
        raise OAuthError("OAuth token scope is invalid")
    return validated_scope(scope)


def _token_lifetime(value: JsonValue) -> int | None:
    """Return the ``expires_in`` seconds of a token response, if any."""
    if value is None:
        return None
    if not isinstance(value, int | float | str):
        raise OAuthError("OAuth token lifetime is invalid")
    try:
        return int(value)
    except ValueError:
        raise OAuthError("OAuth token lifetime is invalid") from None


def _validated_token_fields(
    token: TokenResponse,
    *,
    default_refresh: str = "",
    default_scope: str = "",
) -> tuple[str, str, int | None, str]:
    """Validate common bearer-token fields used by callback and refresh."""
    if token.get("error"):
        raise OAuthError("OAuth token response is invalid")
    access = token.get("access_token")
    refresh = token.get("refresh_token", default_refresh)
    if (
        not isinstance(access, str)
        or not access
        or not isinstance(refresh, str)
        or str(token.get("token_type", "Bearer")).lower() != "bearer"
    ):
        raise OAuthError("OAuth token response is invalid")
    lifetime = _token_lifetime(token.get("expires_in"))
    return access, refresh, lifetime, _validated_token_scope(token, default_scope)


def _token_expiry(lifetime: int | None) -> str:
    """Return a normalized expiry timestamp or an empty unknown expiry."""
    return (
        (timezone.now() + timedelta(seconds=max(1, lifetime))).isoformat()
        if lifetime is not None
        else ""
    )


def authorization_grant_payload(
    state: McpOAuthAuthorizationState, token: TokenResponse
) -> dict[str, JsonValue]:
    """Validate a callback token and build its service-bound grant payload."""
    access, refresh, lifetime, scope = _validated_token_fields(
        token, default_scope=state.scope
    )
    identity: dict[str, JsonValue] = dict(_token_identity(token))
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_at": _token_expiry(lifetime),
        "scope": scope or state.scope,
        "service_id": str(state.service_id),
        "server_url": state.server_url,
        "resource": state.resource,
        "registration_id": str(state.registration_id),
        "identity": identity,
    }


def _mark_reconnect(credential_id: uuid.UUID) -> None:
    McpOAuthRepository.update_oauth(
        credential_id, oauth_status="reconnect_required", encrypted_value=""
    )


#: The stored grant state of an MCP OAuth credential.
OAuthStatus = Literal["connected", "reconnect_required", "disconnected"]


@dataclass(frozen=True)
class OAuthCredentialStatus:
    """Nonsecret OAuth state of a credential for API and readiness consumers.

    ``status`` is empty for credentials that are not MCP OAuth credentials.
    """

    connected: bool
    status: OAuthStatus | Literal[""]
    reconnect_required: bool
    expires_at: datetime | None = None


def _stored_status(value: str) -> OAuthStatus:
    """Return a credential's stored OAuth state; unknown states are disconnected."""
    if value in ("connected", "reconnect_required"):
        return value
    return "disconnected"


def oauth_credential_status(credential: Credential) -> OAuthCredentialStatus:
    """Return validated nonsecret OAuth metadata for API and readiness consumers."""
    current = _stored_status(credential.oauth_status)
    if current != "connected" or not credential.encrypted_value:
        return OAuthCredentialStatus(
            connected=False,
            status=current,
            reconnect_required=current == "reconnect_required",
        )
    grant = grant_metadata(credential)
    if grant is None:
        return OAuthCredentialStatus(
            connected=False, status="reconnect_required", reconnect_required=True
        )
    return OAuthCredentialStatus(
        connected=True,
        status="connected",
        reconnect_required=False,
        expires_at=grant.expires_at,
    )


@dataclass(frozen=True)
class _RefreshClaim:
    """A token refresh this caller owns: the claimed grant and its exchange."""

    credential_id: uuid.UUID
    claimed_value: str = field(repr=False)
    previous_value: str = field(repr=False)
    grant: GrantMetadata = field(repr=False)
    token_endpoint: str
    form: dict[str, str] = field(repr=False)
    auth: tuple[str, str] | None = field(repr=False)
    post_secret: str = field(repr=False)


class _Busy:
    """Another worker refreshes the grant and its access token has expired."""


_BUSY = _Busy()


def _lease_until(payload: dict[str, JsonValue]) -> datetime | None:
    """Return when another worker's refresh lease ends, if the grant has one."""
    value = payload.get(_LEASE_FIELD)
    try:
        lease = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if lease is not None and lease.tzinfo is None:
        lease = lease.replace(tzinfo=timezone.get_current_timezone())
    return lease


def _require_reconnect(credential_id: uuid.UUID, expected: str) -> None:
    """Drop an unusable grant unless another worker replaced it meanwhile."""
    McpOAuthRepository.replace_grant(
        credential_id,
        expected=expected,
        oauth_status="reconnect_required",
        encrypted_value="",
    )


def _connected_credential(
    credential_id: uuid.UUID, service_id: uuid.UUID, server_url: str
) -> Credential | None:
    """Return the credential while it is connected to *server_url* for the service."""
    credential = McpOAuthRepository.get_credential(credential_id)
    if credential is None or credential.service_id != service_id:
        return None
    if credential.oauth_status != "connected":
        return None
    if (
        credential.oauth_server_url != server_url
        or credential.service.oauth_server_url != server_url
    ):
        return None
    return credential


def _access_or_busy(grant: GrantMetadata, now: datetime) -> str | _Busy:
    """Return the access token while it lasts, else wait for the other refresh."""
    expiry = grant.expires_at
    return grant.access_token if expiry is not None and expiry > now else _BUSY


def _claim_refresh(
    credential: Credential, grant: GrantMetadata, now: datetime
) -> str | _Busy | _RefreshClaim | None:
    """Store a refresh lease in the grant (compare-and-swap) and claim the refresh."""
    current = credential.encrypted_value
    registration = credential.oauth_registration
    if not grant.refresh_token or registration is None:
        _require_reconnect(credential.id, current)
        return None
    try:
        auth, post_secret = client_auth(registration)
    except OAuthError:
        return None
    claimed = {**grant.payload, _LEASE_FIELD: (now + REFRESH_LEASE).isoformat()}
    claimed_value = encrypt_value(json.dumps(claimed))
    if not McpOAuthRepository.replace_grant(
        credential.id, expected=current, encrypted_value=claimed_value
    ):
        # Another worker changed the grant first; it refreshed or reconnected.
        return _access_or_busy(grant, now)
    return _RefreshClaim(
        credential_id=credential.id,
        claimed_value=claimed_value,
        previous_value=current,
        grant=grant,
        token_endpoint=registration.token_endpoint,
        form={
            "grant_type": "refresh_token",
            "refresh_token": grant.refresh_token,
            "client_id": registration.client_id,
            "resource": credential.oauth_resource,
        },
        auth=auth,
        post_secret=post_secret,
    )


def _prepare_access(
    credential_id: uuid.UUID, service_id: uuid.UUID, server_url: str
) -> str | _Busy | _RefreshClaim | None:
    """Return a valid access token, or claim its refresh; no lock, no HTTP.

    The claim is a compare-and-swap that stores a lease in the grant, so one
    worker refreshes a rotating refresh token at a time without holding a
    database lock while the token endpoint answers.
    """
    credential = _connected_credential(credential_id, service_id, server_url)
    if credential is None:
        return None
    grant = grant_metadata(credential, expected_url=server_url)
    if grant is None:
        _require_reconnect(credential_id, credential.encrypted_value)
        return None
    now = timezone.now()
    if grant.expires_at is None or grant.expires_at > now + REFRESH_MARGIN:
        return grant.access_token
    lease = _lease_until(grant.payload)
    if lease is not None and lease > now:
        return _access_or_busy(grant, now)
    return _claim_refresh(credential, grant, now)


def _exchange_refresh(claim: _RefreshClaim) -> TokenResponse | None:
    """Call the token endpoint for a claimed refresh; no database access."""
    try:
        return post_token(
            claim.token_endpoint,
            claim.form,
            auth=claim.auth,
            post_client_secret=claim.post_secret,
        )
    except OAuthError:
        return None


def _refreshed_payload(
    claim: _RefreshClaim, token: TokenResponse
) -> tuple[str, dict[str, JsonValue]]:
    """Validate a refresh answer; return the new access token and grant payload."""
    new_access, new_refresh, lifetime, scope = _validated_token_fields(
        token,
        default_refresh=claim.form["refresh_token"],
        default_scope=claim.grant.scope,
    )
    identity: dict[str, JsonValue] = {
        **claim.grant.identity,
        **_token_identity(token),
    }
    updated = {
        key: value for key, value in claim.grant.payload.items() if key != _LEASE_FIELD
    }
    updated.update(
        {
            "access_token": new_access,
            "refresh_token": new_refresh,
            "token_type": "Bearer",
            "expires_at": _token_expiry(lifetime),
            "scope": scope,
            "identity": identity,
        }
    )
    return new_access, updated


def _finish_refresh(claim: _RefreshClaim, token: TokenResponse | None) -> str | None:
    """Store a refreshed grant only if the claimed grant is still current."""
    if token is not None and token.get("error") == "invalid_grant":
        _require_reconnect(claim.credential_id, claim.claimed_value)
        return None
    try:
        if token is None:
            raise OAuthError("OAuth token refresh failed")
        new_access, updated = _refreshed_payload(claim, token)
    except OAuthError:
        # Release the lease; the old token stays usable until it expires.
        McpOAuthRepository.replace_grant(
            claim.credential_id,
            expected=claim.claimed_value,
            encrypted_value=claim.previous_value,
        )
        expiry = claim.grant.expires_at
        return (
            claim.grant.access_token
            if expiry is not None and expiry > timezone.now()
            else None
        )
    if not McpOAuthRepository.replace_grant(
        claim.credential_id,
        expected=claim.claimed_value,
        encrypted_value=encrypt_value(json.dumps(updated)),
    ):
        # Disconnected or reconnected meanwhile: never overwrite that grant.
        return None
    return new_access


async def resolve_access_token(
    credential_id: uuid.UUID, service_id: uuid.UUID, server_url: str
) -> str | None:
    """Resolve a validated bearer token for one MCP request.

    Database steps run on the ORM thread; the token request runs on a worker
    thread, so a slow token endpoint never blocks other database work. A
    request whose token expired waits for another worker's running refresh.
    """
    give_up = time.monotonic() + REFRESH_WAIT_SECONDS
    while True:
        step = await sync_to_async(_prepare_access)(
            credential_id, service_id, server_url
        )
        if isinstance(step, _Busy):
            if time.monotonic() >= give_up:
                return None
            await asyncio.sleep(REFRESH_POLL_SECONDS)
            continue
        if not isinstance(step, _RefreshClaim):
            return step
        token = await sync_to_async(_exchange_refresh, thread_sensitive=False)(step)
        return await sync_to_async(_finish_refresh)(step, token)


def disconnect_credential(credential_id: uuid.UUID) -> bool:
    """Drop a credential's grant; attachments stay."""
    return bool(
        McpOAuthRepository.update_oauth(
            credential_id, oauth_status="disconnected", encrypted_value=""
        )
    )


class McpOAuthHTTPAuth(httpx.Auth):
    """Attach a fresh bearer token to requests on the pinned MCP origin only."""

    requires_response_body = True

    def __init__(
        self, credential_id: uuid.UUID, service_id: uuid.UUID, server_url: str
    ) -> None:
        """Bind the auth to one credential, its service and pinned MCP URL."""
        self.credential_id, self.service_id, self.server_url = (
            credential_id,
            service_id,
            server_url,
        )
        parsed = urlparse(server_url)
        self.origin = (
            parsed.scheme.lower(),
            (parsed.hostname or "").lower(),
            parsed.port or 443,
        )

    @override
    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        """Add the bearer token; a rejected token requires a reconnect."""
        url = request.url
        if (
            url.scheme.lower(),
            (url.host or "").lower(),
            url.port or 443,
        ) != self.origin:
            raise McpOAuthUnauthorizedError(
                "MCP OAuth request escaped its pinned origin"
            )
        try:
            token = await resolve_access_token(
                self.credential_id, self.service_id, self.server_url
            )
        except Exception:
            # Boundary of the MCP request: report any lookup failure as an
            # unusable credential, without its details reaching the client.
            log.warning(
                "mcp_oauth_token_lookup_failed",
                credential_id=str(self.credential_id),
                exc_info=True,
                secret_safe=True,
            )
            raise McpOAuthUnauthorizedError(
                "MCP OAuth credential lookup failed"
            ) from None
        if not token:
            raise McpOAuthUnauthorizedError("MCP OAuth credential requires reconnect")
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:
            try:
                await sync_to_async(_mark_reconnect, thread_sensitive=True)(
                    self.credential_id
                )
            finally:
                await response.aclose()
            raise McpOAuthUnauthorizedError(
                "MCP OAuth authorization was rejected; reconnect required"
            )
