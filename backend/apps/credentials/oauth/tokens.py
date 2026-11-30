"""Token endpoint calls, grant payloads and refresh-on-use of MCP OAuth grants."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import quote_plus, urlparse

import httpx
from asgiref.sync import sync_to_async
from django.utils import timezone

from common.utils import decrypt_value, encrypt_value

from ..exceptions import McpOAuthUnauthorizedError, OAuthError
from ..models import Credential, McpOAuthAuthorizationState
from . import transport
from .discovery import validated_scope
from .metadata import grant_metadata
from .repositories import McpOAuthRepository

#: Refresh this long before expiry so requests never carry an expiring token.
REFRESH_MARGIN = timedelta(seconds=60)
#: How long one worker owns a token refresh before another may take over.
REFRESH_LEASE = timedelta(seconds=transport.REQUEST_SECONDS + 5)
#: How long a request waits for another worker's refresh of an expired token.
REFRESH_WAIT_SECONDS = REFRESH_LEASE.total_seconds()
REFRESH_POLL_SECONDS = 0.25
#: Grant field naming the end of a running refresh (never a secret).
_LEASE_FIELD = "refresh_lease_until"


def _request_basic_token(url, data, auth):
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
) -> dict:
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


def token_auth(registration, secret: str) -> tuple[tuple[str, str] | None, str]:
    if registration.token_endpoint_auth_method == "none":
        return None, ""
    if registration.token_endpoint_auth_method == "client_secret_basic" and secret:
        return (registration.client_id, secret), ""
    if registration.token_endpoint_auth_method == "client_secret_post" and secret:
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


def _validated_token_scope(token: dict, fallback: str = "") -> str:
    """Return a bounded scope from token response or the prior grant."""
    if "scope" not in token:
        return fallback
    if not isinstance(token["scope"], str):
        raise OAuthError("OAuth token scope is invalid")
    return validated_scope(token["scope"])


def _validated_token_fields(
    token: dict,
    *,
    default_refresh: str = "",
    default_scope: str = "",
) -> tuple[str, str, int | None, str]:
    """Validate common bearer-token fields used by callback and refresh."""
    if not isinstance(token, dict) or token.get("error"):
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
    try:
        lifetime = (
            int(token["expires_in"]) if token.get("expires_in") is not None else None
        )
    except (TypeError, ValueError):
        raise OAuthError("OAuth token lifetime is invalid") from None
    return access, refresh, lifetime, _validated_token_scope(token, default_scope)


def _token_expiry(lifetime: int | None) -> str:
    """Return a normalized expiry timestamp or an empty unknown expiry."""
    return (
        (timezone.now() + timedelta(seconds=max(1, lifetime))).isoformat()
        if lifetime is not None
        else ""
    )


def authorization_grant_payload(state: McpOAuthAuthorizationState, token: dict) -> dict:
    """Validate a callback token and build its service-bound grant payload."""
    access, refresh, lifetime, scope = _validated_token_fields(
        token, default_scope=state.scope
    )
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
        "identity": {
            key: token[key]
            for key in _TOKEN_IDENTITY_FIELDS
            if key in token and isinstance(token[key], str)
        },
    }


def _mark_reconnect(credential_id: uuid.UUID) -> None:
    McpOAuthRepository.update_oauth(
        credential_id, oauth_status="reconnect_required", encrypted_value=""
    )


def oauth_credential_status(credential: Credential) -> dict:
    """Return validated nonsecret OAuth metadata for API and readiness consumers."""
    current = getattr(credential, "oauth_status", "") or "disconnected"
    result = {
        "connected": False,
        "status": current,
        "reconnect_required": current == "reconnect_required",
        "expires_at": None,
    }
    if (
        current != "connected"
        or not isinstance(credential.encrypted_value, str)
        or not credential.encrypted_value
    ):
        return result
    grant = grant_metadata(credential)
    if grant is None:
        result.update(status="reconnect_required", reconnect_required=True)
        return result
    expiry = grant.pop("_expires_at", None)
    result.update(
        connected=True, status="connected", reconnect_required=False, expires_at=expiry
    )
    return result


@dataclass(frozen=True)
class _RefreshClaim:
    """A token refresh this caller owns: the claimed grant and its exchange."""

    credential_id: uuid.UUID
    claimed_value: str = field(repr=False)
    previous_value: str = field(repr=False)
    grant: dict = field(repr=False)
    access: str = field(repr=False)
    expiry: datetime | None
    token_endpoint: str
    form: dict[str, str] = field(repr=False)
    auth: tuple[str, str] | None = field(repr=False)
    post_secret: str = field(repr=False)


class _Busy:
    """Another worker refreshes the grant and its access token has expired."""


_BUSY = _Busy()


def _lease_until(grant: dict) -> datetime | None:
    """Return when another worker's refresh lease ends, if the grant has one."""
    value = grant.get(_LEASE_FIELD)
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


def _prepare_access(
    credential_id: uuid.UUID, service_id: uuid.UUID, server_url: str
) -> str | None | _Busy | _RefreshClaim:
    """Return a valid access token, or claim its refresh; no lock, no HTTP.

    The claim is a compare-and-swap that stores a lease in the grant, so one
    worker refreshes a rotating refresh token at a time without holding a
    database lock while the token endpoint answers.
    """
    credential = McpOAuthRepository.get_credential(credential_id)
    if credential is None or (
        credential.service_id != service_id
        or credential.oauth_status != "connected"
        or credential.oauth_server_url != server_url
        or credential.service.oauth_server_url != server_url
    ):
        return None
    current = credential.encrypted_value
    grant = grant_metadata(credential, expected_url=server_url)
    if grant is None:
        _require_reconnect(credential_id, current)
        return None
    expiry = grant.pop("_expires_at", None)
    access = grant["access_token"]
    now = timezone.now()
    if expiry is None or expiry > now + REFRESH_MARGIN:
        return access
    lease = _lease_until(grant)
    if lease is not None and lease > now:
        return access if expiry > now else _BUSY
    refresh = grant["refresh_token"]
    if not refresh:
        _require_reconnect(credential_id, current)
        return None
    registration = credential.oauth_registration
    secret = (
        decrypt_value(registration.encrypted_client_secret)
        if registration.encrypted_client_secret
        else ""
    )
    try:
        auth, post_secret = token_auth(registration, secret)
    except OAuthError:
        return None
    claimed = {**grant, _LEASE_FIELD: (now + REFRESH_LEASE).isoformat()}
    claimed_value = encrypt_value(json.dumps(claimed))
    if not McpOAuthRepository.replace_grant(
        credential_id, expected=current, encrypted_value=claimed_value
    ):
        # Another worker changed the grant first; it refreshed or reconnected.
        return access if expiry > now else _BUSY
    return _RefreshClaim(
        credential_id=credential_id,
        claimed_value=claimed_value,
        previous_value=current,
        grant=grant,
        access=access,
        expiry=expiry,
        token_endpoint=registration.token_endpoint,
        form={
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": registration.client_id,
            "resource": credential.oauth_resource,
        },
        auth=auth,
        post_secret=post_secret,
    )


def _exchange_refresh(claim: _RefreshClaim) -> dict | None:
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


def _finish_refresh(claim: _RefreshClaim, token: dict | None) -> str | None:
    """Store a refreshed grant only if the claimed grant is still current."""
    if isinstance(token, dict) and token.get("error") == "invalid_grant":
        _require_reconnect(claim.credential_id, claim.claimed_value)
        return None
    try:
        if token is None:
            raise OAuthError("OAuth token refresh failed")
        new_access, new_refresh, lifetime, scope = _validated_token_fields(
            token,
            default_refresh=claim.form["refresh_token"],
            default_scope=str(claim.grant.get("scope", "")),
        )
    except OAuthError:
        # Release the lease; the old token stays usable until it expires.
        McpOAuthRepository.replace_grant(
            claim.credential_id,
            expected=claim.claimed_value,
            encrypted_value=claim.previous_value,
        )
        expiry = claim.expiry
        return claim.access if expiry is not None and expiry > timezone.now() else None
    identity = dict(claim.grant.get("identity", {}))
    identity.pop("_expires_at", None)
    identity.update(
        {
            key: token[key]
            for key in _TOKEN_IDENTITY_FIELDS
            if key in token and isinstance(token[key], str)
        }
    )
    updated = {key: value for key, value in claim.grant.items() if key != _LEASE_FIELD}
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
    if not McpOAuthRepository.replace_grant(
        claim.credential_id,
        expected=claim.claimed_value,
        encrypted_value=encrypt_value(json.dumps(updated)),
    ):
        # Disconnected or reconnected meanwhile: never overwrite that grant.
        return None
    return new_access


def access_token_for_request(
    credential_id: uuid.UUID, service_id: uuid.UUID, server_url: str
) -> str | None:
    """Resolve a validated bearer token, refreshing it when needed.

    Synchronous variant of :func:`resolve_access_token` that does not wait
    for another worker's refresh.
    """
    step = _prepare_access(credential_id, service_id, server_url)
    if not isinstance(step, _RefreshClaim):
        return None if step is _BUSY else step
    return _finish_refresh(step, _exchange_refresh(step))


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
        if step is _BUSY:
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

    def __init__(self, credential_id, service_id, server_url):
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

    async def async_auth_flow(self, request):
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
