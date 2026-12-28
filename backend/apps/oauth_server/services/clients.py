"""Clients: metadata documents (CIMD) and dynamic registration (RFC 7591).

Only public clients exist (no secrets): Claude, Claude Code and similar apps
prove possession of the authorization with PKCE.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from django.utils import timezone
from pydantic import JsonValue

from apps.oauth_server import client_metadata, redirects
from apps.oauth_server.errors import ClientError, OAuthError
from apps.oauth_server.models import ClientKind, OAuthClient
from apps.oauth_server.repositories import ClientRecord, ClientRepository
from apps.oauth_server.services.housekeeping import purge

#: Prefix of the client IDs dynamic registration hands out.
REGISTERED_PREFIX = "ocdcr_"
_MAX_NAME = 255
_PUBLIC = "none"


def _name(value: JsonValue, fallback: str) -> str:
    """Return a usable client name: a non-empty string, cut to the column."""
    if isinstance(value, str) and value.strip():
        return " ".join(value.split())[:_MAX_NAME]
    return fallback


def _redirect_uris(value: JsonValue) -> list[str]:
    """Return the allowed redirect URIs among the declared ones.

    Others (private URI schemes, plain HTTP outside loopback) are dropped;
    the client must declare at least one allowed one.
    """
    if not isinstance(value, list) or not value:
        raise ValueError("redirect_uris must be a non-empty list")
    if not all(isinstance(uri, str) for uri in value):
        raise ValueError("redirect_uris must be strings")
    allowed = [
        uri for uri in value if isinstance(uri, str) and redirects.is_allowed(uri)
    ]
    if not allowed:
        raise ValueError(
            "redirect_uris need an https:// URL or an http:// loopback address"
        )
    return list(dict.fromkeys(allowed))


def _code_flow(metadata: Mapping[str, JsonValue]) -> None:
    """Refuse metadata of clients that do not use the authorization code flow."""
    grant_types = metadata.get("grant_types")
    if grant_types is not None and (
        not isinstance(grant_types, list) or "authorization_code" not in grant_types
    ):
        raise ValueError("grant_types must include authorization_code")
    response_types = metadata.get("response_types")
    if response_types is not None and (
        not isinstance(response_types, list) or "code" not in response_types
    ):
        raise ValueError("response_types must include code")


class ClientService:
    """Find, fetch and register OAuth clients."""

    def __init__(self) -> None:
        self.clients = ClientRepository

    def get(self, client_id: str) -> OAuthClient | None:
        """Return a known client (token and revocation endpoints never fetch)."""
        return self.clients.get(client_id) if client_id else None

    def for_authorization(self, client_id: str) -> OAuthClient:
        """Return the client starting an authorization, fetching its document.

        Raises:
            ClientError: When the client is unknown or its document unusable.
        """
        if client_metadata.is_document_url(client_id):
            return self._document_client(client_id)
        client = self.get(client_id)
        if client is None or client.kind != ClientKind.REGISTERED.value:
            raise ClientError(
                "This app is unknown to OpenCuria. Add the connector again in the "
                "app so it registers anew."
            )
        return client

    def _document_client(self, url: str) -> OAuthClient:
        """Return the client of a metadata document, fetched when stale."""
        now = timezone.now()
        client = self.clients.get(url)
        expires = None if client is None else client.metadata_expires_at
        if client is not None and expires is not None and expires > now:
            return client
        host = urlsplit(url).hostname or url
        try:
            document = client_metadata.fetch(url)
        except client_metadata.ClientMetadataError as exc:
            raise ClientError(
                f"The app's description at {host} could not be loaded ({exc})."
            ) from exc
        body = document.body
        try:
            if body.get("client_id") != url:
                raise ValueError("its client_id differs from its URL")
            if "client_secret" in body:
                raise ValueError("it contains a client secret")
            if body.get("token_endpoint_auth_method", _PUBLIC) != _PUBLIC:
                raise ValueError(
                    "it is not a public client (token_endpoint_auth_method)"
                )
            _code_flow(body)
            record = ClientRecord(
                client_id=url,
                name=_name(body.get("client_name"), host),
                redirect_uris=_redirect_uris(body.get("redirect_uris")),
            )
        except ValueError as exc:
            raise ClientError(
                f"The app's description at {host} is invalid: {exc}."
            ) from exc
        expires_at = now + timedelta(seconds=document.cache_seconds)
        return self.clients.save_document(record, expires_at)

    def register(self, metadata: Mapping[str, JsonValue]) -> dict[str, Any]:
        """Register a public client and return its registration response.

        Requested redirect URIs that are not allowed are left out, and every
        client authenticates as a public client (RFC 7591 section 2 lets the
        server replace requested values).

        Raises:
            OAuthError: ``invalid_redirect_uri`` or ``invalid_client_metadata``.
        """
        try:
            uris = _redirect_uris(metadata.get("redirect_uris"))
        except ValueError as exc:
            raise OAuthError("invalid_redirect_uri", str(exc)) from exc
        try:
            _code_flow(metadata)
        except ValueError as exc:
            raise OAuthError("invalid_client_metadata", str(exc)) from exc
        purge(timezone.now())
        fallback = redirects.host_of(uris[0]) or "Unnamed app"
        client = self.clients.create_registered(
            ClientRecord(
                client_id=f"{REGISTERED_PREFIX}{secrets.token_urlsafe(24)}",
                name=_name(metadata.get("client_name"), fallback),
                redirect_uris=uris,
            )
        )
        return {
            "client_id": client.client_id,
            "client_id_issued_at": int(client.created_at.timestamp()),
            "client_name": client.name,
            "redirect_uris": client.redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": _PUBLIC,
        }
