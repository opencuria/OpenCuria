"""Helpers shared by the MCP OAuth tests."""

from __future__ import annotations

import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.credentials.models import (
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
)
from common.utils import encrypt_value


def create_registration(server, **kwargs):
    defaults = {
        "client_id": "client",
        "authorization_endpoint": "https://auth.example/tenant/authorize",
        "token_endpoint": "https://auth.example/tenant/token",
        **kwargs,
    }
    registration, _ = McpOAuthClientRegistration.objects.get_or_create(
        server_url=server.url,
        callback_url=settings.MCP_OAUTH_CALLBACK_URL,
        issuer="https://auth.example/tenant",
        defaults=defaults,
    )
    return registration


def create_state(context, **values) -> McpOAuthAuthorizationState:
    """A pending authorization state of the context's user, org and server."""
    user, org, service, _, server, _ = context
    registration = create_registration(server)
    fields = {
        "state_hash": uuid.uuid4().hex + uuid.uuid4().hex,
        "browser_binding_hash": uuid.uuid4().hex + uuid.uuid4().hex,
        "encrypted_code_verifier": encrypt_value("verifier"),
        "user": user,
        "organization": org,
        "service": service,
        "credential": None,
        "organization_credential": False,
        "server_url": server.url,
        "resource": server.url,
        "issuer": registration.issuer,
        "registration": registration,
        "redirect_uri": settings.MCP_OAUTH_CALLBACK_URL,
        "expires_at": timezone.now() + timedelta(minutes=5),
        **values,
    }
    return McpOAuthAuthorizationState.objects.create(**fields)


def use_local_callback(settings):
    """Serve the OAuth callback and frontend over loopback HTTP (DEBUG)."""
    settings.DEBUG = True
    settings.MCP_OAUTH_CALLBACK_URL = "http://127.0.0.1:8000/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = (
        "http://127.0.0.1:8080/?settings=credentials"
    )


def fake_provider(
    monkeypatch, registration, *, resource="https://mcp.example", challenge_scope=""
):
    """Skip discovery, client registration and DNS; flows use *registration*."""
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.discover",
        lambda url: (
            {"_challenge_scope": challenge_scope},
            {"issuer": registration.issuer},
            resource,
        ),
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.register_client", lambda *args: registration
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.transport.validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
