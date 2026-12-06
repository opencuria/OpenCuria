"""OAuth state, discovery, flow, callback and token rotation regression tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from asgiref.sync import async_to_sync
from django.conf import settings
from django.utils import timezone

from apps.credentials.enums import CredentialType
from apps.credentials.exceptions import McpOAuthUnauthorizedError, OAuthError
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
)
from apps.credentials.oauth import discovery, flow, tokens, transport
from apps.credentials.oauth.discovery import _post_registration, discover
from apps.credentials.oauth.flow import FlowTarget, start_flow
from apps.credentials.oauth.repositories import McpOAuthRepository
from apps.credentials.oauth.tokens import McpOAuthHTTPAuth
from apps.credentials.services.credentials import CredentialSvc
from common import public_egress
from common.exceptions import ConflictError
from common.utils import decrypt_value, encrypt_value
from tests.apps.credentials.mcp_oauth_support import create_registration


@pytest.mark.django_db(transaction=True)
def test_consume_oauth_state_locks_only_state_row_with_nullable_credential(context):
    """PostgreSQL can consume state when its optional credential is NULL."""
    from django.db import connection, transaction

    if connection.vendor != "postgresql":
        pytest.skip("Regression covers PostgreSQL nullable-join row locking")

    user, org, service, _, server, _ = context
    registration = create_registration(server)
    state = McpOAuthAuthorizationState.objects.create(
        state_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        browser_binding_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        encrypted_code_verifier=encrypt_value("verifier"),
        user=user,
        organization=org,
        service=service,
        credential=None,
        organization_credential=False,
        server_url=server.url,
        resource=server.url,
        issuer=registration.issuer,
        registration=registration,
        redirect_uri=settings.MCP_OAUTH_CALLBACK_URL,
        expires_at=timezone.now() + timedelta(minutes=5),
    )

    with transaction.atomic():
        consumed, matched = McpOAuthRepository.consume_state_and_match_binding(
            state_hash=state.state_hash,
            binding_hash=state.browser_binding_hash,
            now=timezone.now(),
        )

    assert matched is True
    assert consumed is not None
    assert consumed.pk == state.pk
    consumed.refresh_from_db()
    assert consumed.consumed_at is not None


@pytest.mark.django_db
def test_oauth_service_crud_is_prohibited_and_resolution_filters_tokens(context):
    user, org, service, _, _, workspace = context
    with pytest.raises(ValueError, match="OAuth connect"):
        CredentialSvc().create_personal_credential(
            service_id=service.id,
            name="manual",
            value="plaintext",
            user=user,
            org_id=org.id,
        )
    registration = create_registration(context[4])
    token_data = {
        "access_token": "secret",
        "refresh_token": "refresh",
        "token_type": "Bearer",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "resource": "https://mcp.example/mcp",
        "server_url": context[4].url,
        "service_id": str(service.id),
        "registration_id": str(registration.id),
    }
    credential = Credential.objects.create(
        user=user,
        service=service,
        name="OAuth",
        encrypted_value=encrypt_value(json.dumps(token_data)),
        created_by=user,
        oauth_server_url=context[4].url,
        oauth_resource=token_data["resource"],
        oauth_registration=registration,
        oauth_status="connected",
    )
    ordinary_service = CredentialService.objects.create(
        name="Ordinary token",
        slug=f"ordinary-{uuid.uuid4().hex[:8]}",
        credential_type=CredentialType.ENV,
        env_var_name="ORDINARY_TOKEN",
    )
    from apps.credentials.models import OrgCredentialServiceActivation

    OrgCredentialServiceActivation.objects.create(
        organization=org, credential_service=ordinary_service
    )
    ordinary_credential = CredentialSvc().create_personal_credential(
        service_id=ordinary_service.id,
        name="Ordinary token",
        value="ordinary-secret",
        user=user,
        org_id=org.id,
    )
    resolved = CredentialSvc().resolve_credentials(
        [credential.id, ordinary_credential.id], org_id=org.id, user=user
    )
    assert set(resolved.credentials) == {credential, ordinary_credential}
    assert resolved.oauth_credentials == [credential.id]
    assert resolved.env_vars == {"ORDINARY_TOKEN": "ordinary-secret"}
    assert resolved.files == []
    assert resolved.ssh_keys == []
    workspace.credentials.add(credential, ordinary_credential)
    workspace_resolved = CredentialSvc().resolve_workspace_credentials(workspace)
    assert workspace_resolved.oauth_credentials == [credential.id]
    assert workspace_resolved.env_vars == {"ORDINARY_TOKEN": "ordinary-secret"}
    assert workspace_resolved.files == []
    assert workspace_resolved.ssh_keys == []

    credential.oauth_server_url = "https://attacker.example/mcp"
    credential.save(update_fields=["oauth_server_url"])
    with pytest.raises(ConflictError, match="MCP OAuth credential"):
        CredentialSvc().resolve_credentials([credential.id], org_id=org.id, user=user)


@pytest.mark.django_db
def test_dcr_is_json_and_discovery_requires_prm_matching_resource_and_s256(
    monkeypatch,
):

    monkeypatch.setattr(
        transport,
        "validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update(method=method, url=url, **kwargs)
        return 201, {}, {"client_id": "registered"}

    monkeypatch.setattr(transport, "request", fake_request)
    assert _post_registration(
        "https://auth.example/register", {"redirect_uris": ["https://back/cb"]}
    ) == {"client_id": "registered"}
    assert seen["method"] == "POST"
    assert seen["json_body"] == {"redirect_uris": ["https://back/cb"]}

    prm = {
        "resource": "https://mcp.example",
        "authorization_servers": ["https://auth.example/tenant"],
        "scopes_supported": ["mcp:read"],
    }
    metadata = {
        "issuer": "https://auth.example/tenant",
        "authorization_endpoint": "https://auth.example/tenant/authorize",
        "token_endpoint": "https://auth.example/tenant/token",
        "code_challenge_methods_supported": ["S256"],
    }
    monkeypatch.setattr(
        transport,
        "request",
        lambda method, url, **kwargs: (
            401,
            {
                "www-authenticate": 'Bearer realm="mcp", scope="mcp:read mcp:write"',
            },
            None,
        ),
    )
    monkeypatch.setattr(
        discovery,
        "_get_json",
        lambda url: prm if "protected-resource" in url else metadata,
    )
    discovered = discover("https://mcp.example/mcp")
    assert discovered[2] == "https://mcp.example"
    assert discovered[0]["_challenge_scope"] == "mcp:read mcp:write"
    prm["resource"] = "https://evil.example/mcp"
    with pytest.raises(OAuthError, match="unavailable or mismatched"):
        discover("https://mcp.example/mcp")
    prm["resource"] = "https://mcp.example"
    metadata["code_challenge_methods_supported"] = []
    with pytest.raises(OAuthError, match="PKCE S256"):
        discover("https://mcp.example/mcp")


@pytest.mark.django_db
def test_ssrf_rejects_private_dns_and_callback_urls_are_fixed(monkeypatch, settings):

    settings.MCP_OAUTH_CALLBACK_URL = "http://127.0.0.1:8000/api/v1/mcp-oauth/callback/"

    monkeypatch.setattr(
        public_egress.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(OAuthError, match="private or local"):
        transport.validate_endpoint("https://evil.example/token")
    for url in (
        "http://mcp.example/mcp",
        "https://user:pass@mcp.example/mcp",
        "https://mcp.example/mcp?token=secret",
        "https://mcp.example/mcp#fragment",
    ):
        with pytest.raises(OAuthError):
            discovery.discover(url)
    settings.MCP_OAUTH_CALLBACK_URL = "https://attacker.example/redirect"
    with pytest.raises(OAuthError, match="fixed valid callback"):
        flow.callback_url()
    settings.MCP_OAUTH_CALLBACK_URL = "https://app.example/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://app.example/?settings=credentials"
    assert flow.frontend_return_url() == "https://app.example/?settings=credentials"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://attacker.example/path"
    with pytest.raises(OAuthError, match="fixed safe"):
        flow.frontend_return_url()
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://app.example/?settings=plugins"
    with pytest.raises(OAuthError, match="settings=credentials"):
        flow.frontend_return_url()

    settings.MCP_OAUTH_CALLBACK_URL = "https://api.example/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://app.example/?settings=credentials"
    with pytest.raises(OAuthError, match="same hostname and scheme"):
        flow._validate_browser_flow_origins()


@pytest.mark.django_db
def test_start_flow_persists_hashed_state_verifier_and_scoped_cookie(
    context, monkeypatch
):
    user, org, service, _, server, _ = context
    settings.MCP_OAUTH_CALLBACK_URL = "https://web.example/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://web.example/?settings=credentials"
    registration = create_registration(server)
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.discover",
        lambda url: (
            {"_challenge_scope": "mcp:read mcp:write"},
            {"issuer": registration.issuer},
            "https://mcp.example",
        ),
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.register_client", lambda *args: registration
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.transport.validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
    auth_url, binding, cookie_name = start_flow(
        FlowTarget(
            user=user,
            organization=org,
            service=service,
            organization_credential=False,
        )
    )
    params = parse_qs(urlparse(auth_url).query)
    row = McpOAuthAuthorizationState.objects.get()
    assert params["code_challenge_method"] == ["S256"]
    assert params["scope"] == ["mcp:read mcp:write"]
    assert params["resource"] == [row.resource]
    assert row.state_hash == hashlib.sha256(params["state"][0].encode()).hexdigest()
    assert decrypt_value(row.encrypted_code_verifier)
    assert cookie_name.startswith("mcp_oauth_")
    assert binding not in row.browser_binding_hash


@pytest.mark.django_db
def test_start_flow_revalidates_cached_authorization_endpoint(context, monkeypatch):

    user, org, service, _, server, _ = context
    settings.MCP_OAUTH_CALLBACK_URL = "https://web.example/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://web.example/?settings=credentials"
    registration = create_registration(server)
    registration.authorization_endpoint = "http://127.0.0.1/authorize"
    registration.save(update_fields=["authorization_endpoint"])
    monkeypatch.setattr(
        flow,
        "discover",
        lambda url: (
            {"_challenge_scope": ""},
            {"issuer": registration.issuer},
            "https://mcp.example",
        ),
    )
    monkeypatch.setattr(flow, "register_client", lambda *args: registration)

    with pytest.raises(OAuthError, match="valid HTTPS"):
        start_flow(
            FlowTarget(
                user=user,
                organization=org,
                service=service,
                organization_credential=False,
            )
        )
    assert not McpOAuthAuthorizationState.objects.exists()


@pytest.mark.django_db
def test_callback_consumes_mismatch_and_failure_and_stores_bound_token(
    context, monkeypatch, settings
):
    user, org, service, _, server, _ = context
    settings.MCP_OAUTH_CALLBACK_URL = "https://web.example/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://web.example/?settings=credentials"
    registration = create_registration(server)
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.discover",
        lambda url: (
            {"scopes_supported": []},
            {"issuer": registration.issuer},
            "https://mcp.example",
        ),
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.register_client", lambda *args: registration
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.transport.validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
    from apps.credentials.oauth.service import CredentialOAuthSvc

    oauth = CredentialOAuthSvc()
    auth_url, binding, _cookie_name = start_flow(
        FlowTarget(
            user=user,
            organization=org,
            service=service,
            organization_credential=False,
        )
    )
    state = parse_qs(urlparse(auth_url).query)["state"][0]
    with pytest.raises(OAuthError):
        oauth.complete_authorization(raw_state=state, binding="wrong", code="code")
    with pytest.raises(OAuthError):
        oauth.complete_authorization(raw_state=state, binding=binding, code="code")

    auth_url, binding, _cookie_name = start_flow(
        FlowTarget(
            user=user,
            organization=org,
            service=service,
            organization_credential=False,
        )
    )
    state = parse_qs(urlparse(auth_url).query)["state"][0]
    monkeypatch.setattr(
        "apps.credentials.oauth.tokens.post_token",
        lambda *args, **kwargs: {
            "access_token": "access-secret",
            "refresh_token": "refresh-secret",
            "expires_in": 3600,
            "id_token": "notion-id-token",
            "account_id": "notion-account",
            "user_id": "notion-user",
            "workspace_id": "notion-workspace",
            "workspace_name": "My Notion",
            "email_domain": "example.org",
        },
    )
    assert oauth.complete_authorization(raw_state=state, binding=binding, code="code")
    cred = Credential.objects.get(user=user, service=service)
    assert cred.oauth_server_url == server.url
    assert cred.oauth_resource == "https://mcp.example"
    stored = json.loads(decrypt_value(cred.encrypted_value))
    assert stored["identity"] == {
        "id_token": "notion-id-token",
        "account_id": "notion-account",
        "user_id": "notion-user",
        "workspace_id": "notion-workspace",
        "workspace_name": "My Notion",
        "email_domain": "example.org",
    }
    assert "access-secret" not in cred.encrypted_value
    assert parse_qs(urlparse(settings.MCP_OAUTH_FRONTEND_RETURN_URL).query) == {
        "settings": ["credentials"]
    }
    with pytest.raises(OAuthError):
        oauth.complete_authorization(raw_state=state, binding=binding, code="code")


@pytest.mark.django_db
def test_request_auth_refreshes_each_call_rotates_and_invalid_grant_reconnects(
    context, monkeypatch
):
    user, _org, service, _, server, _ = context
    registration = create_registration(server)
    data = {
        "access_token": "old",
        "refresh_token": "r0",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "resource": "https://mcp.example/mcp",
        "server_url": server.url,
        "service_id": str(service.id),
        "registration_id": str(registration.id),
        "identity": {"workspace_id": "w1"},
    }
    credential = Credential.objects.create(
        user=user,
        service=service,
        name="OAuth",
        encrypted_value=encrypt_value(json.dumps(data)),
        created_by=user,
        oauth_server_url=server.url,
        oauth_resource="https://mcp.example/mcp",
        oauth_status="connected",
        oauth_registration=registration,
    )
    refreshes = []

    def refresh(*args, **kwargs):
        refreshes.append(args)
        return {
            "access_token": "new",
            "refresh_token": "r1",
            "expires_in": 3600,
            "email_domain": "new.example",
        }

    resolve_token = async_to_sync(tokens.resolve_access_token)

    monkeypatch.setattr("apps.credentials.oauth.tokens.post_token", refresh)
    assert resolve_token(credential.id, service.id, server.url) == "old"
    assert not refreshes
    stored = json.loads(
        decrypt_value(Credential.objects.get(pk=credential.pk).encrypted_value)
    )
    assert stored["refresh_token"] == "r0"
    assert stored["identity"]["workspace_id"] == "w1"

    data["expires_at"] = "2000-01-01T00:00:00+00:00"
    credential.encrypted_value = encrypt_value(json.dumps(data))
    credential.save(update_fields=["encrypted_value"])
    assert resolve_token(credential.id, service.id, server.url) == "new"
    assert len(refreshes) == 1
    stored = json.loads(
        decrypt_value(Credential.objects.get(pk=credential.pk).encrypted_value)
    )
    assert stored["refresh_token"] == "r1"
    assert stored["identity"]["workspace_id"] == "w1"
    assert stored["identity"]["email_domain"] == "new.example"
    assert resolve_token(credential.id, service.id, server.url) == "new"
    assert len(refreshes) == 1
    monkeypatch.setattr(
        "apps.credentials.oauth.tokens.post_token",
        lambda *args, **kwargs: {"error": "invalid_grant"},
    )
    stored["expires_at"] = "2000-01-01T00:00:00+00:00"
    credential.encrypted_value = encrypt_value(json.dumps(stored))
    credential.save(update_fields=["encrypted_value"])
    assert resolve_token(credential.id, service.id, server.url) is None
    credential.refresh_from_db()
    assert credential.oauth_status == "reconnect_required"
    assert credential.encrypted_value == ""
    assert credential.encrypted_value == ""


@pytest.mark.django_db
def test_auth_handler_resolves_each_request_and_never_leaks_on_redirect(
    context, monkeypatch
):
    _user, _org, service, _, server, _ = context

    async def resolve(credential_id, server_id, url):
        return f"token-{credential_id}"

    monkeypatch.setattr(
        "apps.credentials.oauth.tokens.sync_to_async",
        lambda func, thread_sensitive=True: (
            lambda *args: asyncio.sleep(0, result=func(*args))
        ),
    )
    monkeypatch.setattr("apps.credentials.oauth.tokens.resolve_access_token", resolve)
    auth = McpOAuthHTTPAuth(uuid.uuid4(), service.id, server.url)

    async def run_flow():
        request = httpx.Request("POST", server.url)
        flow = auth.async_auth_flow(request)
        prepared = await flow.__anext__()
        assert prepared.headers["Authorization"].startswith("Bearer token-")
        response = httpx.Response(
            307,
            request=prepared,
            headers={"Location": "https://attacker.example/collect"},
        )
        with pytest.raises(StopAsyncIteration):
            await flow.asend(response)
        escaped = httpx.Request("POST", "https://attacker.example/collect")
        with pytest.raises(McpOAuthUnauthorizedError, match="escaped its pinned"):
            await auth.async_auth_flow(escaped).__anext__()

    asyncio.run(run_flow())
