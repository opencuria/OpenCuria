"""Tokens: exchange codes, rotate refresh tokens, revoke and authenticate.

Access tokens live an hour and are valid for the MCP endpoint only. Every
refresh replaces the refresh token; presenting a replaced one again means it
leaked, so the whole grant is revoked (OAuth 2.1 section 4.3.1). Clients are
public: they prove the code is theirs with the PKCE verifier.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.oauth_server import endpoints
from apps.oauth_server.errors import OAuthError
from apps.oauth_server.models import (
    AuthorizationCode,
    OAuthClient,
    OAuthGrant,
    TokenKind,
)
from apps.oauth_server.repositories import (
    Authorization,
    AuthorizationRepository,
    GrantRepository,
    TokenRepository,
)
from apps.oauth_server.services.clients import ClientService
from common.utils import generate_api_token, hash_token

#: Prefixes that tell OpenCuria's tokens apart from API keys and JWTs.
ACCESS_PREFIX = "oca_"
REFRESH_PREFIX = "ocr_"
#: A PKCE code verifier (RFC 7636 section 4.1).
_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
#: How stale a grant's "last used" may get before a request records its use.
TOUCH_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True)
class IssuedTokens:
    """A token response (RFC 6749 section 5.1)."""

    access_token: str
    refresh_token: str
    scope: str
    expires_in: int = endpoints.ACCESS_TOKEN_SECONDS

    def response(self) -> dict[str, str | int]:
        """Return the JSON body of the token response."""
        return {
            "access_token": self.access_token,
            "token_type": "Bearer",
            "expires_in": self.expires_in,
            "refresh_token": self.refresh_token,
            "scope": self.scope,
        }


@dataclass(frozen=True)
class AccessGrant:
    """Who an access token signs in, and through which grant."""

    user: User
    grant_id: uuid.UUID
    scope: str


def _invalid_grant(description: str) -> OAuthError:
    return OAuthError("invalid_grant", description)


def _verified(challenge: str, verifier: str) -> bool:
    """Whether *verifier* is the PKCE S256 verifier of *challenge*."""
    if not _VERIFIER.match(verifier):
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(expected, challenge)


def _resource(form: Mapping[str, str]) -> None:
    """Refuse a token request for another resource than the MCP endpoint."""
    resource = form.get("resource", "")
    if resource and not endpoints.is_mcp_resource(resource):
        raise OAuthError(
            "invalid_target", "resource must be the OpenCuria MCP endpoint"
        )


class TokenService:
    """Issue, refresh, revoke and authenticate tokens."""

    def __init__(self) -> None:
        self.codes = AuthorizationRepository
        self.grants = GrantRepository
        self.tokens = TokenRepository
        self.clients = ClientService()

    def _client(self, form: Mapping[str, str]) -> OAuthClient:
        client = self.clients.get(form.get("client_id", ""))
        if client is None:
            raise OAuthError("invalid_client", "Unknown client", status=401)
        return client

    def _issue(self, grant: OAuthGrant, now: datetime) -> IssuedTokens:
        access = f"{ACCESS_PREFIX}{generate_api_token()}"
        refresh = f"{REFRESH_PREFIX}{generate_api_token()}"
        self.tokens.create(
            grant,
            TokenKind.ACCESS,
            hash_token(access),
            now + timedelta(seconds=endpoints.ACCESS_TOKEN_SECONDS),
        )
        self.tokens.create(
            grant,
            TokenKind.REFRESH,
            hash_token(refresh),
            now + timedelta(seconds=endpoints.REFRESH_TOKEN_SECONDS),
        )
        return IssuedTokens(
            access_token=access, refresh_token=refresh, scope=grant.scope
        )

    def exchange_code(self, form: Mapping[str, str]) -> IssuedTokens:
        """Exchange an authorization code (grant_type ``authorization_code``).

        Using a code twice revokes the grant its first use created.

        Raises:
            OAuthError: For unknown clients and invalid or reused codes.
        """
        client = self._client(form)
        _resource(form)
        now = timezone.now()
        issued: IssuedTokens | None = None
        with transaction.atomic():
            code = self._usable_code(form, client, now)
            if code.used_at is None:
                grant = self.grants.create(
                    Authorization(
                        client=client,
                        redirect_uri=code.redirect_uri,
                        code_challenge=code.code_challenge,
                        scope=code.scope,
                        resource=code.resource,
                    ),
                    code.user,
                )
                self.codes.mark_code_used(code, grant, now)
                issued = self._issue(grant, now)
            elif code.grant_id is not None:
                self.grants.revoke(code.grant_id, now)
        if issued is None:
            raise _invalid_grant("The authorization code was already used")
        return issued

    def _usable_code(
        self, form: Mapping[str, str], client: OAuthClient, now: datetime
    ) -> AuthorizationCode:
        """Return the locked code of this request after checking it.

        A used code is returned as is: the caller revokes what it created.
        """
        raw = form.get("code", "")
        code = self.codes.lock_code(hash_token(raw)) if raw else None
        if code is None or code.expires_at <= now or code.client_id != client.id:
            raise _invalid_grant("The authorization code is invalid or expired")
        if code.used_at is not None:
            return code
        if form.get("redirect_uri", code.redirect_uri) != code.redirect_uri:
            raise _invalid_grant("redirect_uri differs from the authorization request")
        if not _verified(code.code_challenge, form.get("code_verifier", "")):
            raise _invalid_grant("The PKCE code_verifier does not match")
        if not code.user.is_active:
            raise _invalid_grant("The account is disabled")
        return code

    def refresh(self, form: Mapping[str, str]) -> IssuedTokens:
        """Rotate a refresh token (grant_type ``refresh_token``).

        Raises:
            OAuthError: ``invalid_grant`` for unknown, expired, revoked or
                replaced refresh tokens; a replaced one revokes its grant.
        """
        client = self._client(form)
        _resource(form)
        raw = form.get("refresh_token", "")
        now = timezone.now()
        issued: IssuedTokens | None = None
        with transaction.atomic():
            token = self.tokens.lock(hash_token(raw)) if raw else None
            if token is None or token.kind != TokenKind.REFRESH.value:
                raise _invalid_grant("The refresh token is invalid")
            grant = token.grant
            if grant.client_id != client.id:
                raise _invalid_grant("The refresh token belongs to another client")
            if token.rotated_at is not None:
                self.grants.revoke(grant.id, now)
            elif (
                grant.revoked_at is None
                and token.expires_at > now
                and grant.user.is_active
            ):
                self.tokens.mark_rotated(token, now)
                self.grants.touch(grant, now)
                issued = self._issue(grant, now)
        if issued is None:
            raise _invalid_grant("The refresh token is expired or revoked")
        return issued

    def revoke(self, form: Mapping[str, str]) -> None:
        """Revoke the grant of an access or refresh token (RFC 7009).

        Unknown tokens and tokens of other clients are ignored, as the RFC
        asks: the response never tells whether a token existed.
        """
        raw = form.get("token", "")
        token = self.tokens.get(hash_token(raw)) if raw else None
        if token is None or token.grant.client.client_id != form.get("client_id"):
            return
        self.grants.revoke(token.grant_id, timezone.now())

    def authenticate(self, raw: str) -> AccessGrant | None:
        """Return who a valid access token for the MCP endpoint signs in.

        None for unknown, expired or revoked tokens, tokens of disabled
        accounts and tokens for another resource.
        """
        if not raw.startswith(ACCESS_PREFIX):
            return None
        token = self.tokens.get(hash_token(raw))
        now = timezone.now()
        if (
            token is None
            or token.kind != TokenKind.ACCESS.value
            or token.expires_at <= now
        ):
            return None
        grant = token.grant
        if (
            grant.revoked_at is not None
            or not grant.user.is_active
            or not endpoints.is_mcp_resource(grant.resource)
        ):
            return None
        if grant.last_used_at is None or now - grant.last_used_at > TOUCH_INTERVAL:
            self.grants.touch(grant, now)
        return AccessGrant(user=grant.user, grant_id=grant.id, scope=grant.scope)
