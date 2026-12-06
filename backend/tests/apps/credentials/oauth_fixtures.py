"""Helpers shared by the MCP OAuth tests."""

from __future__ import annotations

from django.conf import settings

from apps.credentials.models import McpOAuthClientRegistration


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
