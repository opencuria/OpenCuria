"""API connect and public callback redirect integration contract."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import Client

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.credentials.api import oauth as oauth_api
from apps.credentials.enums import CredentialType
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
)
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.models import Plugin, PluginCredentialRequirement, PluginMcpServer
from common.utils import decrypt_value
from tests.apps.accounts.factories import create_user
from tests.apps.credentials.oauth_fixtures import use_local_callback
from tests.support.routes import served_by

served = served_by(oauth_api)


def _oauth_plugin_service(organization: Organization) -> CredentialService:
    """An activated MCP OAuth service an organization plugin requires."""
    plugin = Plugin.objects.create(
        name="OAuth callback plugin",
        slug="oauth-callback-plugin",
        organization=organization,
    )
    service = CredentialService.objects.create(
        name="MCP OAuth",
        slug="oauth-callback-service",
        organization=organization,
        credential_type=CredentialType.MCP_OAUTH,
        oauth_server_url="https://mcp.example/mcp",
    )
    from apps.credentials.models import OrgCredentialServiceActivation

    OrgCredentialServiceActivation.objects.create(
        organization=organization, credential_service=service
    )
    PluginMcpServer.objects.create(
        plugin=plugin,
        name="MCP",
        slug="mcp",
        transport="streamable_http",
        url="https://mcp.example/mcp",
        auth_type="oauth",
        oauth_requirement_key="mcp",
    )
    PluginCredentialRequirement.objects.create(
        plugin=plugin,
        key="mcp",
        credential_service=service,
        required=True,
    )
    return service


def _fake_provider_registering_clients(monkeypatch) -> None:
    """Skip discovery and DNS; the flow registers a real client row."""
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.discover",
        lambda _url: (
            {"_challenge_scope": ""},
            {
                "issuer": "https://auth.example/tenant",
                "authorization_endpoint": "https://auth.example/authorize",
                "token_endpoint": "https://auth.example/token",
            },
            "https://mcp.example/mcp",
        ),
    )

    def registration(_server_url, callback, metadata):
        from apps.credentials.models import McpOAuthClientRegistration

        return McpOAuthClientRegistration.objects.create(
            server_url=_server_url,
            callback_url=callback,
            issuer=metadata["issuer"],
            client_id="test-client",
            authorization_endpoint=metadata["authorization_endpoint"],
            token_endpoint=metadata["token_endpoint"],
            token_endpoint_auth_method="none",
        )

    monkeypatch.setattr("apps.credentials.oauth.flow.register_client", registration)
    monkeypatch.setattr(
        "apps.credentials.oauth.transport.validate_endpoint",
        lambda url, **_kwargs: (url, ("93.184.216.34",)),
    )


def _connect(client, user, organization, service) -> tuple[str, str, str]:
    """Start the flow; return the binding cookie's name and value and the state."""
    token = DjangoJWTBackend().generate_tokens(user).access_token
    response = client.post(
        f"/api/v1/credential-services/{service.id}/oauth/connect/",
        data=json.dumps({"name": "OAuth"}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_X_ORGANIZATION_ID=str(organization.id),
        HTTP_HOST="127.0.0.1:8000",
    )
    assert response.status_code == 200, response.content
    oauth_cookies = [name for name in response.cookies if name.startswith("mcp_oauth_")]
    assert len(oauth_cookies) == 1
    cookie = response.cookies[oauth_cookies[0]]
    assert cookie["httponly"] is True
    assert cookie["samesite"] == "Lax"
    assert cookie["path"] == "/api/v1/mcp-oauth/callback/"
    raw_state = parse_qs(urlparse(response.json()["authorization_url"]).query)["state"][
        0
    ]
    assert raw_state not in McpOAuthAuthorizationState.objects.get().state_hash
    return oauth_cookies[0], cookie.value, raw_state


@pytest.mark.django_db
def test_connect_sets_binding_cookie_then_callback_redirects_only_to_frontend_result(
    settings, monkeypatch
):
    frontend = "http://127.0.0.1:8080/?settings=credentials"
    use_local_callback(settings)
    user = create_user(email="oauth-callback@test.local", password="secret")
    organization = Organization.objects.create(
        name="OAuth callback org", slug="oauth-callback-org"
    )
    Membership.objects.create(
        user=user, organization=organization, role=MembershipRole.ADMIN
    )
    service = _oauth_plugin_service(organization)

    _fake_provider_registering_clients(monkeypatch)
    token_exchange_calls = []

    def exchange_token(*_args, **_kwargs):
        token_exchange_calls.append(True)
        return {
            "access_token": "mock-access-token",
            "refresh_token": "mock-refresh-token",
            "expires_in": 3600,
        }

    monkeypatch.setattr("apps.credentials.oauth.tokens.post_token", exchange_token)

    client = Client()
    cookie_name, binding, raw_state = _connect(client, user, organization, service)
    callback_response = client.get(
        f"/api/v1/mcp-oauth/callback/?code=provider-secret-code&state={raw_state}",
        HTTP_COOKIE=f"{cookie_name}={binding}",
        HTTP_HOST="127.0.0.1:8000",
    )
    assert callback_response.status_code == 302
    assert len(token_exchange_calls) == 1
    assert callback_response["Location"].startswith(
        frontend + "&oauth_result=connected&credential_id="
    )
    target = urlparse(callback_response["Location"])
    target_params = parse_qs(target.query)
    assert target_params["settings"] == ["credentials"]
    assert target_params["oauth_result"] == ["connected"]
    assert target_params["credential_id"] == [
        str(Credential.objects.get(user=user, service=service).id)
    ]
    assert "provider-secret-code" not in callback_response["Location"]
    assert "code" not in target_params
    assert "state" not in target_params
    assert callback_response["Cache-Control"] == "no-store"
    assert callback_response.cookies[cookie_name]["max-age"] == 0

    credential = Credential.objects.get(user=user, service=service)
    decrypted = decrypt_value(credential.encrypted_value)
    assert "mock-access-token" in decrypted
    assert "mock-access-token" not in callback_response["Location"]


def test_cross_site_or_hostname_browser_flow_mismatch_is_explicit(settings):
    from apps.credentials.exceptions import OAuthError
    from apps.credentials.oauth.flow import _validate_browser_flow_origins

    settings.DEBUG = True
    settings.MCP_OAUTH_CALLBACK_URL = "http://localhost:8000/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = (
        "http://127.0.0.1:8080/?settings=credentials"
    )
    with pytest.raises(OAuthError, match="same hostname and scheme"):
        _validate_browser_flow_origins()
