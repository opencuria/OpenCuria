"""Integrity rules for OAuth endpoints, registrations and persisted grant metadata.

Callers supply loaded records. Protocol workflows and locked persistence share
these rules without importing each other or reaching the database here.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import SplitResult, urlparse, urlsplit

from cryptography.fernet import InvalidToken
from django.utils import timezone
from pydantic import JsonValue

from common.utils import decrypt_value

if TYPE_CHECKING:
    from apps.credentials.models import Credential, McpOAuthClientRegistration

#: RFC 6749 scope-token characters.
_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+")


def _is_clean_https(url: str, parsed: SplitResult) -> bool:
    """Whether *url* is printable HTTPS with a host, no userinfo, query or fragment."""
    if any(ord(char) < 0x21 for char in url) or parsed.scheme.lower() != "https":
        return False
    if not parsed.hostname or not parsed.netloc:
        return False
    if parsed.username or parsed.password or "@" in parsed.netloc:
        return False
    return not (parsed.query or parsed.fragment or "?" in url or "#" in url)


def validate_oauth_server_url(value: object) -> str:
    """Validate a fixed public HTTPS MCP URL without plugin dependencies.

    *value* is untrusted configuration; anything but such a URL raises
    ``ValueError``.
    """
    url = value.strip() if isinstance(value, str) else ""
    parsed = urlsplit(url)
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("OAuth MCP endpoint has an invalid port") from None
    if (
        not url
        or not _is_clean_https(url, parsed)
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError(
            "OAuth MCP endpoint must be an HTTPS URL without query, "
            "userinfo, or fragment"
        )
    return url


def is_safe_registration_url(value: str) -> bool:
    """Check persisted registration URLs without DNS or network access."""
    try:
        parsed = urlparse(value)
        port = parsed.port
        return bool(
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.netloc
            and not parsed.username
            and not parsed.password
            and "@" not in parsed.netloc
            and not parsed.query
            and not parsed.fragment
            and (port is None or 1 <= port <= 65535)
        )
    except (AttributeError, TypeError, ValueError):
        return False


def registration_metadata_safe(
    registration: McpOAuthClientRegistration,
    *,
    expected_url: str,
    expected_issuer: str | None = None,
    expected_callback: str | None = None,
) -> bool:
    """Validate persisted provider endpoints and token authentication metadata."""
    try:
        method = registration.token_endpoint_auth_method
        secret = registration.encrypted_client_secret
        return bool(
            registration.server_url == expected_url
            and (
                expected_callback is None
                or registration.callback_url == expected_callback
            )
            and isinstance(registration.issuer, str)
            and (expected_issuer is None or registration.issuer == expected_issuer)
            and is_safe_registration_url(registration.issuer)
            and is_safe_registration_url(registration.authorization_endpoint)
            and is_safe_registration_url(registration.token_endpoint)
            and (
                not registration.registration_endpoint
                or is_safe_registration_url(registration.registration_endpoint)
            )
            and isinstance(registration.client_id, str)
            and registration.client_id
            and method in {"none", "client_secret_basic", "client_secret_post"}
            and isinstance(secret, str)
            and (
                (method == "none" and not secret) or (method != "none" and bool(secret))
            )
            and isinstance(registration.scopes_supported, list)
        )
    except (AttributeError, TypeError, ValueError):
        return False


def registration_fingerprint(registration: McpOAuthClientRegistration) -> str:
    """Hash security-sensitive registration metadata for callback integrity."""
    values = [
        registration.server_url,
        registration.issuer,
        registration.client_id,
        registration.authorization_endpoint,
        registration.token_endpoint,
        registration.registration_endpoint,
        registration.token_endpoint_auth_method,
        registration.encrypted_client_secret,
    ]
    return hashlib.sha256("\0".join(values).encode()).hexdigest()


def _grant_resource_matches(endpoint: str, resource: str) -> bool:
    """Check a persisted grant resource against its configured MCP endpoint."""
    if not is_safe_registration_url(endpoint) or not is_safe_registration_url(resource):
        return False
    root, candidate = urlsplit(endpoint), urlsplit(resource)
    if (root.hostname or "").lower() != (candidate.hostname or "").lower() or (
        root.port or 443
    ) != (candidate.port or 443):
        return False
    root_path = (root.path or "/").rstrip("/") or "/"
    resource_path = (candidate.path or "/").rstrip("/") or "/"
    return root_path == resource_path or root_path.startswith(
        resource_path.rstrip("/") + "/"
    )


@dataclass(frozen=True)
class GrantMetadata:
    """A validated grant: the stored JSON payload and the fields callers use.

    ``expires_at`` is timezone-aware, or None when the provider named no expiry.
    """

    payload: dict[str, JsonValue]
    access_token: str
    refresh_token: str
    scope: str
    identity: dict[str, str]
    expires_at: datetime | None


def _bound_endpoint(credential: Credential, expected_url: str | None) -> str | None:
    """Return the credential's MCP endpoint if its registration is intact."""
    endpoint = credential.service.oauth_server_url
    registration = credential.oauth_registration
    if not isinstance(endpoint, str) or not endpoint or registration is None:
        return None
    if credential.oauth_server_url != endpoint or expected_url not in (None, endpoint):
        return None
    if not registration_metadata_safe(registration, expected_url=endpoint):
        return None
    return endpoint


def _decrypted_grant(credential: Credential) -> dict[str, JsonValue] | None:
    """Return the decrypted grant object, or None when it is unreadable."""
    try:
        grant: JsonValue = json.loads(decrypt_value(credential.encrypted_value))
    except (InvalidToken, TypeError, ValueError):
        return None
    return grant if isinstance(grant, dict) else None


def _identity(value: JsonValue) -> dict[str, str] | None:
    """Return a grant's identity claims when every claim is a string."""
    if not isinstance(value, dict):
        return None
    claims = {key: item for key, item in value.items() if isinstance(item, str)}
    return claims if len(claims) == len(value) else None


def _valid_scope(value: JsonValue) -> str | None:
    """Return a bounded scope of RFC 6749 scope tokens, else None."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    if any(not _SCOPE_TOKEN.fullmatch(part) for part in value.split()):
        return None
    return value


def _is_bound(
    grant: dict[str, JsonValue], credential: Credential, endpoint: str
) -> bool:
    """Whether the grant names this credential's endpoint, service and client."""
    resource = grant.get("resource")
    registration = credential.oauth_registration
    if not isinstance(resource, str) or registration is None:
        return False
    if grant.get("server_url") != endpoint or resource != credential.oauth_resource:
        return False
    return (
        _grant_resource_matches(endpoint, resource)
        and grant.get("service_id") == str(credential.service_id)
        and grant.get("registration_id") == str(registration.id)
    )


def _expiry(value: str) -> datetime | None:
    """Parse a stored expiry; naive timestamps use the configured timezone."""
    expiry = datetime.fromisoformat(value) if value else None
    if expiry is not None and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.get_current_timezone())
    return expiry


def _parsed_grant(grant: dict[str, JsonValue]) -> GrantMetadata | None:
    """Validate the bearer fields of a grant envelope."""
    access, refresh = grant.get("access_token"), grant.get("refresh_token", "")
    expiry_text = grant.get("expires_at", "")
    token_type = grant.get("token_type", "Bearer")
    identity = _identity(grant.get("identity", {}))
    scope = _valid_scope(grant.get("scope", ""))
    if not isinstance(access, str) or not access or not isinstance(refresh, str):
        return None
    if not isinstance(token_type, str) or token_type.lower() != "bearer":
        return None
    if not isinstance(expiry_text, str) or identity is None or scope is None:
        return None
    try:
        expiry = _expiry(expiry_text)
    except ValueError:
        return None
    if expiry is not None and expiry <= timezone.now() and not refresh:
        return None
    return GrantMetadata(grant, access, refresh, scope, identity, expiry)


def grant_metadata(
    credential: Credential, *, expected_url: str | None = None
) -> GrantMetadata | None:
    """Validate registration and grant envelope; keep grant material internal.

    Unreadable or differently bound grants fail closed (None).
    """
    endpoint = _bound_endpoint(credential, expected_url)
    grant = None if endpoint is None else _decrypted_grant(credential)
    if endpoint is None or grant is None or not _is_bound(grant, credential, endpoint):
        return None
    return _parsed_grant(grant)
