"""Clients, PKCE pairs and approved authorizations for the OAuth server tests."""

from __future__ import annotations

import base64
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from django.utils import timezone

from apps.accounts.models import User
from apps.oauth_server import endpoints, redirects
from apps.oauth_server.models import ClientKind, OAuthClient
from apps.oauth_server.services.authorization import AuthorizationService
from apps.oauth_server.services.tokens import TokenService

#: Claude Code's Client ID Metadata Document.
CLAUDE_CODE = "https://claude.ai/oauth/claude-code-client-metadata"
#: The redirect URI of the hosted Claude apps.
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"


@dataclass(frozen=True)
class Pkce:
    """A PKCE verifier and its S256 challenge."""

    verifier: str
    challenge: str


def pkce() -> Pkce:
    """Return a fresh PKCE pair."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return Pkce(verifier=verifier, challenge=challenge)


def document_client(
    client_id: str = CLAUDE_CODE,
    redirect_uris: tuple[str, ...] = (
        "http://localhost/callback",
        "http://127.0.0.1/callback",
    ),
    name: str = "Claude Code",
) -> OAuthClient:
    """Store a client whose metadata document is fresh for an hour."""
    return OAuthClient.objects.create(
        client_id=client_id,
        kind=ClientKind.METADATA_DOCUMENT,
        name=name,
        redirect_uris=list(redirect_uris),
        metadata_expires_at=timezone.now() + timedelta(hours=1),
    )


def registered_client(
    redirect_uris: tuple[str, ...] = (CLAUDE_CALLBACK,), name: str = "Claude"
) -> OAuthClient:
    """Store a dynamically registered client."""
    return OAuthClient.objects.create(
        client_id=f"ocdcr_{secrets.token_urlsafe(8)}",
        kind=ClientKind.REGISTERED,
        name=name,
        redirect_uris=list(redirect_uris),
    )


def authorize_params(
    client: OAuthClient, redirect_uri: str, challenge: str, **extra: str
) -> dict[str, str]:
    """Return the query of a valid authorization request."""
    return {
        "response_type": "code",
        "client_id": client.client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "client-state",
        "scope": "mcp offline_access",
        "resource": endpoints.mcp_resource(),
        **extra,
    }


def query_of(url: str) -> dict[str, str]:
    """Return the query parameters of *url* (one value each)."""
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def approved_code(
    user: User,
    client: OAuthClient,
    redirect_uri: str | None = None,
    pair: Pkce | None = None,
) -> tuple[str, Pkce]:
    """Run an authorization the user approves; return its code and PKCE pair.

    The client returns to its first redirect URI (on port 4242 for loopback).
    """
    first = client.redirect_uris[0]
    redirect_uri = redirect_uri or (
        "http://localhost:4242/callback" if redirects.is_loopback(first) else first
    )
    pair = pair or pkce()
    service = AuthorizationService()
    consent_url = service.start(authorize_params(client, redirect_uri, pair.challenge))
    request_id = uuid.UUID(query_of(consent_url)["request"])
    back = service.decide(request_id, user, approve=True)
    return query_of(back)["code"], pair


def connect_app(user: User, client: OAuthClient) -> str:
    """Connect *client* for *user*; return its access token."""
    code, pair = approved_code(user, client)
    return (
        TokenService()
        .exchange_code(
            {
                "client_id": client.client_id,
                "code": code,
                "code_verifier": pair.verifier,
            }
        )
        .access_token
    )
