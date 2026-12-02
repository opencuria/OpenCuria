"""OAuth connect, status and disconnect API authorization regression tests."""

from __future__ import annotations

import asyncio
import json
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import APIKeyPermission
from apps.credentials.models import Credential
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.tests.mcp_oauth_support import create_registration
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.services.plugins import PluginService
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.services.composition import RunnerService
from apps.runners.tests.factories import api_headers
from common.exceptions import AuthenticationError, NotFoundError
from common.utils import encrypt_value


def _connect_url(plugin, server):
    service_id = plugin.credential_requirements.get(
        key=server.oauth_requirement_key
    ).credential_service_id
    return f"/api/v1/credential-services/{service_id}/oauth/connect/"


def _jwt_client(client, user):
    token = DjangoJWTBackend().generate_tokens(user).access_token
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    return token


@pytest.mark.django_db
def test_api_requires_real_jwt_and_status_disconnect_permissions(
    context, monkeypatch, settings
):
    user, org, service, plugin, server, _workspace = context
    settings.DEBUG = True
    settings.MCP_OAUTH_CALLBACK_URL = "http://127.0.0.1:8000/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = (
        "http://127.0.0.1:8080/?settings=credentials"
    )
    client = Client()
    response = client.get("/api/v1/credentials/", HTTP_X_ORGANIZATION_ID=str(org.id))
    assert response.status_code == 401
    access_token = _jwt_client(client, user)
    response = client.get("/api/v1/credentials/", HTTP_X_ORGANIZATION_ID=str(org.id))
    assert response.status_code == 200
    assert response.json() == []
    registration = create_registration(server)
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.discover",
        lambda url: (
            {"_challenge_scope": ""},
            {"issuer": registration.issuer},
            "https://mcp.example",
        ),
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.register_client",
        lambda *args: registration,
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.transport.validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
    response = client.post(
        _connect_url(plugin, server),
        data=json.dumps({"name": "OAuth"}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {access_token}",
        HTTP_X_ORGANIZATION_ID=str(org.id),
        HTTP_HOST="127.0.0.1:8000",
    )
    assert response.status_code == 200, response.content
    assert "access_token" not in response.content.decode()
    cookies = [name for name in response.cookies if name.startswith("mcp_oauth_")]
    assert len(cookies) == 1
    cookie_name = cookies[0]
    assert response.cookies[cookie_name]["httponly"]
    assert response.cookies[cookie_name]["samesite"] == "Lax"
    assert response.cookies[cookie_name]["path"] == "/api/v1/mcp-oauth/callback/"

    auth_query = parse_qs(urlparse(response.json()["authorization_url"]).query)
    callback = client.get(
        f"/api/v1/mcp-oauth/callback/?code=one-time-provider-code&state={auth_query['state'][0]}",
        HTTP_COOKIE=f"{cookie_name}={response.cookies[cookie_name].value}",
        HTTP_HOST="127.0.0.1:8000",
    )
    assert callback.status_code == 302
    callback_target = callback["Location"]
    assert callback_target == (
        "http://127.0.0.1:8080/?settings=credentials&oauth_result=error"
    )
    assert "one-time-provider-code" not in callback_target
    assert "code=" not in callback_target
    assert "state=" not in callback_target
    assert not Credential.objects.filter(user=user, service=service).exists()
    assert callback.cookies[cookie_name].value == ""
    assert callback.cookies[cookie_name]["max-age"] == 0
    org_user = get_user_model().objects.create_user(
        email="member@test.local", password="secret"
    )
    Membership.objects.create(
        user=org_user, organization=org, role=MembershipRole.MEMBER
    )
    other_client = Client()
    member_token = _jwt_client(other_client, org_user)
    response = other_client.post(
        _connect_url(plugin, server),
        data=json.dumps({"name": "Shared OAuth", "organization_credential": True}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {member_token}",
        HTTP_X_ORGANIZATION_ID=str(org.id),
    )
    assert response.status_code == 403
    cross_org = Organization.objects.create(
        name="Other", slug=f"cross-{uuid.uuid4().hex[:8]}"
    )
    Membership.objects.create(
        user=org_user, organization=cross_org, role=MembershipRole.ADMIN
    )
    response = other_client.post(
        _connect_url(plugin, server),
        data=json.dumps({"name": "Cross org"}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {member_token}",
        HTTP_X_ORGANIZATION_ID=str(cross_org.id),
        HTTP_HOST="127.0.0.1:8000",
    )
    assert response.status_code == 404

    registration = create_registration(server)
    shared_token = {
        "access_token": "shared-secret",
        "refresh_token": "shared-refresh",
        "token_type": "Bearer",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "resource": "https://mcp.example/mcp",
        "server_url": server.url,
        "service_id": str(service.id),
        "registration_id": str(registration.id),
    }
    organization_credential = Credential.objects.create(
        organization=org,
        service=service,
        name="Shared OAuth",
        encrypted_value=encrypt_value(json.dumps(shared_token)),
        created_by=user,
        oauth_server_url=server.url,
        oauth_resource=shared_token["resource"],
        oauth_registration=registration,
        oauth_status="connected",
    )
    member_status = other_client.get(
        "/api/v1/credentials/",
        HTTP_AUTHORIZATION=f"Bearer {member_token}",
        HTTP_X_ORGANIZATION_ID=str(org.id),
    )
    assert member_status.status_code == 200
    assert str(organization_credential.id) in {
        item["id"] for item in member_status.json()
    }
    assert "shared-secret" not in member_status.content.decode()
    admin_status = client.get(
        "/api/v1/credentials/",
        HTTP_AUTHORIZATION=f"Bearer {access_token}",
        HTTP_X_ORGANIZATION_ID=str(org.id),
    )
    assert str(organization_credential.id) in {
        item["id"] for item in admin_status.json()
    }


@pytest.mark.django_db
def test_api_keys_never_connect_and_need_write_scope_to_disconnect(context):
    user, org, _, plugin, server, _ = context
    credential_id = uuid.uuid4()
    disconnect = f"/api/v1/credentials/{credential_id}/oauth/disconnect/"
    read_only = Client(**api_headers(user, org, [APIKeyPermission.CREDENTIALS_READ]))

    for url in (
        _connect_url(plugin, server),
        f"/api/v1/credentials/{credential_id}/oauth/reconnect/",
    ):
        response = Client(**api_headers(user, org)).post(
            url, data="{}", content_type="application/json"
        )
        assert response.status_code == 401
    response = read_only.delete(disconnect)
    assert response.status_code == 403
    assert response.json()["detail"] == "API key lacks permission: credentials:write"
    writer = Client(**api_headers(user, org, [APIKeyPermission.CREDENTIALS_WRITE]))
    assert writer.delete(disconnect).status_code == 404


@pytest.mark.django_db
def test_generic_delete_requires_oauth_disconnect_and_checks_ownership_first(context):
    user, org, service, _, server, workspace = context
    registration = create_registration(server)
    credential = Credential.objects.create(
        user=user,
        service=service,
        name="OAuth",
        encrypted_value="",
        created_by=user,
        oauth_server_url=server.url,
        oauth_resource="https://mcp.example/mcp",
        oauth_registration=registration,
        oauth_status="disconnected",
    )
    workspace.credentials.add(credential)
    svc = CredentialSvc()

    svc.delete_credential(credential.id, org_id=org.id, user=user, is_admin=True)
    assert not Credential.objects.filter(pk=credential.id).exists()

    client = Client()
    access_token = _jwt_client(client, user)
    response = client.delete(
        f"/api/v1/credentials/{credential.id}/",
        HTTP_AUTHORIZATION=f"Bearer {access_token}",
        HTTP_X_ORGANIZATION_ID=str(org.id),
    )
    assert response.status_code == 404

    other_user = get_user_model().objects.create_user(
        email=f"other-{uuid.uuid4().hex[:8]}@test.local", password="secret"
    )
    with pytest.raises(NotFoundError):
        svc.delete_credential(
            credential.id, org_id=org.id, user=other_user, is_admin=True
        )

    org_credential = Credential.objects.create(
        organization=org,
        service=service,
        name="Shared OAuth",
        encrypted_value="",
        created_by=user,
        oauth_server_url=server.url,
        oauth_resource="https://mcp.example/mcp",
        oauth_registration=registration,
        oauth_status="disconnected",
    )
    with pytest.raises(AuthenticationError):
        svc.delete_credential(
            org_credential.id, org_id=org.id, user=other_user, is_admin=False
        )
    assert Credential.objects.filter(pk=org_credential.id).exists()


@pytest.mark.django_db(transaction=True)
def test_disconnect_preserves_attachment_and_allows_workspace_detach(context):
    user, org, service, plugin, server, workspace = context
    PluginService().set_org_activation(plugin.id, org_id=org.id, user=user, active=True)
    registration = create_registration(server)
    token_data = {
        "access_token": "access",
        "refresh_token": "refresh",
        "token_type": "Bearer",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "resource": "https://mcp.example/mcp",
        "server_url": server.url,
        "service_id": str(service.id),
        "registration_id": str(registration.id),
    }
    credential = Credential.objects.create(
        user=user,
        service=service,
        name="OAuth",
        encrypted_value=encrypt_value(json.dumps(token_data)),
        created_by=user,
        oauth_server_url=server.url,
        oauth_resource="https://mcp.example/mcp",
        oauth_status="connected",
        oauth_registration=registration,
    )
    workspace.credentials.add(credential)
    from apps.runners.services.workspace_configuration import (
        WorkspaceConfigurationService,
    )

    WorkspaceConfigurationService().update(
        workspace_id=workspace.id,
        user=user,
        organization_id=org.id,
        credentials=[credential],
        plugin_ids=[plugin.id],
    )
    from apps.credentials.oauth.tokens import disconnect_credential
    from apps.credentials.services.deletion_guards import collect_deletion_blockers

    assert disconnect_credential(credential.id)
    credential.refresh_from_db()
    assert credential.encrypted_value == ""
    assert credential.oauth_status == "disconnected"
    assert workspace.credentials.filter(pk=credential.pk).exists()
    gaps = collect_deletion_blockers(credential, org_id=org.id)
    assert gaps
    asyncio.run(
        RunnerService().workspace_lifecycle.update_workspace(
            workspace.id,
            credential_ids=[],
            plugin_ids=[],
            user=user,
            organization_id=org.id,
        )
    )
    assert not workspace.credentials.filter(pk=credential.pk).exists()
    readiness = WorkspacePluginService().list_workspace_plugins(
        workspace=workspace, org_id=org.id
    )[0]
    assert readiness["ready"] is False
