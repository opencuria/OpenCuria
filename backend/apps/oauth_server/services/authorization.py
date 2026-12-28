"""Authorization requests: check them, ask the user, issue codes.

The authorize endpoint checks a client's request and sends the browser to
the web app's consent page; the user's decision sends it back to the client
with a single-use code (or ``access_denied``). Requests whose client or
redirect URI cannot be trusted never go back to the client: the consent
page shows the error instead.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlsplit

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.oauth_server import endpoints, redirects
from apps.oauth_server.errors import ClientError
from apps.oauth_server.models import AuthorizationRequest, ClientKind, OAuthClient
from apps.oauth_server.repositories import Authorization, AuthorizationRepository
from apps.oauth_server.services.clients import ClientService
from apps.oauth_server.services.housekeeping import purge
from common.exceptions import NotFoundError
from common.utils import generate_api_token, hash_token

#: A PKCE S256 challenge: base64url of a SHA-256 digest, without padding.
_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")


class _RefusedError(Exception):
    """An authorization request the client gets an error redirect for."""

    def __init__(self, error: str, description: str) -> None:
        self.error = error
        self.description = description
        super().__init__(description)


@dataclass(frozen=True)
class Consent:
    """What the consent page shows about a pending request."""

    request_id: uuid.UUID
    client_name: str
    #: The host of a metadata document's URL: who vouches for the name.
    client_host: str | None
    redirect_host: str
    #: Every redirect URI of the client is on the user's device.
    loopback_only: bool
    scopes: list[str]
    expires_at: datetime


def granted_scope(requested: str) -> str:
    """Return the scope a grant gets: MCP access, plus offline access if asked.

    Unknown scopes are left out (RFC 6749 section 3.3).
    """
    wanted = requested.split()
    scopes = [endpoints.MCP_SCOPE]
    if endpoints.OFFLINE_ACCESS in wanted:
        scopes.append(endpoints.OFFLINE_ACCESS)
    return " ".join(scopes)


def consent_error_url(description: str) -> str:
    """Return the consent page showing why an authorization cannot start."""
    query = urlencode({"error": description})
    return endpoints.public_url(f"{endpoints.CONSENT_PATH}?{query}")


def _redirect_uri(client: OAuthClient, requested: str) -> str:
    """Return the requested redirect URI if the client registered it.

    Without one, a client with a single redirect URI uses that one.

    Raises:
        ClientError: When the URI is missing or not the client's.
    """
    if not requested:
        if len(client.redirect_uris) == 1:
            return client.redirect_uris[0]
        raise ClientError("The app sent no redirect_uri.")
    if not any(redirects.matches(uri, requested) for uri in client.redirect_uris):
        raise ClientError(
            f"The app asked to return to {redirects.host_of(requested) or requested}, "
            "which it did not register."
        )
    return requested


def _checked(
    params: Mapping[str, str], client: OAuthClient, redirect_uri: str
) -> Authorization:
    """Check the protocol parameters of a request from a trusted client.

    Raises:
        _RefusedError: With the error the client is sent back with.
    """
    if params.get("response_type") != "code":
        raise _RefusedError("unsupported_response_type", "response_type must be code")
    if params.get("code_challenge_method") != "S256":
        raise _RefusedError(
            "invalid_request", "PKCE with code_challenge_method S256 is required"
        )
    challenge = params.get("code_challenge", "")
    if not _CHALLENGE.match(challenge):
        raise _RefusedError(
            "invalid_request", "code_challenge is not an S256 challenge"
        )
    resource = params.get("resource", "")
    if resource and not endpoints.is_mcp_resource(resource):
        raise _RefusedError(
            "invalid_target", "resource must be the OpenCuria MCP endpoint"
        )
    return Authorization(
        client=client,
        redirect_uri=redirect_uri,
        code_challenge=challenge,
        scope=granted_scope(params.get("scope", "")),
        resource=endpoints.mcp_resource(),
    )


def _back_to_client(redirect_uri: str, state: str, params: dict[str, str]) -> str:
    """Return the client's redirect URI with *params*, its state and our issuer."""
    if state:
        params = {**params, "state": state}
    return redirects.with_params(redirect_uri, {**params, "iss": endpoints.issuer()})


class AuthorizationService:
    """Start authorizations, show them to the user and issue codes."""

    def __init__(self) -> None:
        self.requests = AuthorizationRepository
        self.clients = ClientService()

    def start(self, params: Mapping[str, str]) -> str:
        """Check an authorization request; return where the browser goes next.

        That is the consent page for a valid request, the client's redirect
        URI with an error for a bad request from a trusted client, and the
        consent page with the error otherwise.
        """
        now = timezone.now()
        purge(now)
        try:
            client = self.clients.for_authorization(params.get("client_id", ""))
            redirect_uri = _redirect_uri(client, params.get("redirect_uri", ""))
        except ClientError as exc:
            return consent_error_url(exc.message)
        state = params.get("state", "")
        try:
            authorization = _checked(params, client, redirect_uri)
        except _RefusedError as refused:
            return _back_to_client(
                redirect_uri,
                state,
                {"error": refused.error, "error_description": refused.description},
            )
        request = self.requests.create_request(
            authorization,
            state=state,
            expires_at=now + timedelta(seconds=endpoints.REQUEST_SECONDS),
        )
        query = urlencode({"request": str(request.id)})
        return endpoints.public_url(f"{endpoints.CONSENT_PATH}?{query}")

    def _pending(self, request_id: uuid.UUID) -> AuthorizationRequest:
        request = self.requests.get_live_request(request_id, timezone.now())
        if request is None:
            raise NotFoundError("Authorization request")
        return request

    def consent(self, request_id: uuid.UUID) -> Consent:
        """Return what the user is asked to approve.

        Raises:
            NotFoundError: When the request is unknown or expired.
        """
        request = self._pending(request_id)
        client = request.client
        return Consent(
            request_id=request.id,
            client_name=client.name,
            client_host=urlsplit(client.client_id).hostname
            if client.kind == ClientKind.METADATA_DOCUMENT.value
            else None,
            redirect_host=redirects.host_of(request.redirect_uri),
            loopback_only=all(
                redirects.is_loopback(uri) for uri in client.redirect_uris
            ),
            scopes=request.scope.split(),
            expires_at=request.expires_at,
        )

    def decide(self, request_id: uuid.UUID, user: User, *, approve: bool) -> str:
        """Record the user's decision; return the client URL to send them to.

        Raises:
            NotFoundError: When the request is unknown, expired or decided.
        """
        with transaction.atomic():
            request = self._pending(request_id)
            if not self.requests.delete_request(request):
                raise NotFoundError("Authorization request")
            if not approve:
                return _back_to_client(
                    request.redirect_uri,
                    request.state,
                    {
                        "error": "access_denied",
                        "error_description": "The user denied access",
                    },
                )
            code = generate_api_token()
            self.requests.create_code(
                Authorization(
                    client=request.client,
                    redirect_uri=request.redirect_uri,
                    code_challenge=request.code_challenge,
                    scope=request.scope,
                    resource=request.resource,
                ),
                user=user,
                code_hash=hash_token(code),
                expires_at=timezone.now() + timedelta(seconds=endpoints.CODE_SECONDS),
            )
        return _back_to_client(request.redirect_uri, request.state, {"code": code})
