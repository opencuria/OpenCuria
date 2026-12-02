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
