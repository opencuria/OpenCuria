"""OAuth connect, status and disconnect API authorization regression tests."""

from __future__ import annotations

import asyncio
import json
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from django.test import Client

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import APIKeyPermission
from apps.credentials.api import credentials as credentials_api
from apps.credentials.api import oauth as oauth_api
from apps.credentials.models import Credential
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.services.plugins import PluginService
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.workspace_lifecycle import WorkspaceEdit
from common.exceptions import AuthenticationError, NotFoundError
from common.utils import encrypt_value
from tests.apps.accounts.factories import create_user
from tests.apps.credentials.oauth_fixtures import (
    create_registration,
    fake_provider,
    use_local_callback,
)
from tests.apps.runners.factories import api_client
from tests.support.routes import served_by

served = served_by(oauth_api, credentials_api)


def _connect_url(plugin, server):
    service_id = plugin.credential_requirements.get(
        key=server.oauth_requirement_key
    ).credential_service_id
    return f"/api/v1/credential-services/{service_id}/oauth/connect/"


def _jwt_client(client, user):
    token = DjangoJWTBackend().generate_tokens(user).access_token
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    return token


def _member_client(org):
    """A JWT client of a new plain member of *org*, with its user and token."""
    member = create_user(email="member@test.local", password="secret")
    Membership.objects.create(user=member, organization=org, role=MembershipRole.MEMBER)
    client = Client()
    return client, _jwt_client(client, member), member


def _post_connect(client, url, token, org_id, body, **headers):
    return client.post(
        url,
        data=json.dumps(body),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        HTTP_X_ORGANIZATION_ID=str(org_id),
        **headers,
    )


@pytest.mark.django_db
def test_credentials_api_requires_a_real_jwt(context):
    user, org, *_ = context
    client = Client()
    response = client.get("/api/v1/credentials/", HTTP_X_ORGANIZATION_ID=str(org.id))
    assert response.status_code == 401
    _jwt_client(client, user)
    response = client.get("/api/v1/credentials/", HTTP_X_ORGANIZATION_ID=str(org.id))
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.django_db
def test_connect_binds_the_browser_and_failed_callbacks_hide_the_code(
    context, monkeypatch, settings
):
    user, org, service, plugin, server, _workspace = context
    use_local_callback(settings)
    fake_provider(monkeypatch, create_registration(server))
    client = Client()
    access_token = _jwt_client(client, user)
    response = _post_connect(
        client,
        _connect_url(plugin, server),
        access_token,
        org.id,
        {"name": "OAuth"},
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


@pytest.mark.django_db
def test_members_cannot_connect_organization_or_foreign_credentials(
    context, monkeypatch, settings
):
    _user, org, _service, plugin, server, _workspace = context
    use_local_callback(settings)
    fake_provider(monkeypatch, create_registration(server))
    member_client, member_token, member = _member_client(org)
    response = _post_connect(
        member_client,
        _connect_url(plugin, server),
        member_token,
        org.id,
        {"name": "Shared OAuth", "organization_credential": True},
    )
    assert response.status_code == 403
    cross_org = Organization.objects.create(
        name="Other", slug=f"cross-{uuid.uuid4().hex[:8]}"
    )
    Membership.objects.create(
        user=member, organization=cross_org, role=MembershipRole.ADMIN
    )
    response = _post_connect(
        member_client,
        _connect_url(plugin, server),
        member_token,
        cross_org.id,
        {"name": "Cross org"},
        HTTP_HOST="127.0.0.1:8000",
    )
    assert response.status_code == 404


@pytest.mark.django_db
def test_members_see_organization_oauth_status_without_the_secret(context):
    user, org, service, _plugin, server, _workspace = context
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
    member_client, member_token, _member = _member_client(org)
    admin_client = Client()
    for client, token in (
        (member_client, member_token),
        (admin_client, _jwt_client(admin_client, user)),
    ):
        status = client.get(
            "/api/v1/credentials/",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_ORGANIZATION_ID=str(org.id),
        )
        assert status.status_code == 200
        assert str(organization_credential.id) in {item["id"] for item in status.json()}
        assert "shared-secret" not in status.content.decode()


@pytest.mark.django_db
def test_api_keys_never_connect_and_need_write_scope_to_disconnect(context):
    user, org, _, plugin, server, _ = context
    credential_id = uuid.uuid4()
    disconnect = f"/api/v1/credentials/{credential_id}/oauth/disconnect/"
    read_only = api_client(user, org, [APIKeyPermission.CREDENTIALS_READ])

    for url in (
        _connect_url(plugin, server),
        f"/api/v1/credentials/{credential_id}/oauth/reconnect/",
    ):
        response = api_client(user, org).post(
            url, data="{}", content_type="application/json"
        )
        assert response.status_code == 401
    response = read_only.delete(disconnect)
    assert response.status_code == 403
    assert response.json()["detail"] == "API key lacks permission: credentials:write"
    writer = api_client(user, org, [APIKeyPermission.CREDENTIALS_WRITE])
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

    other_user = create_user(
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
        WorkspaceChanges,
        WorkspaceConfigurationService,
    )

    WorkspaceConfigurationService().update(
        workspace.id,
        WorkspaceChanges(credentials=[credential], plugin_ids=[plugin.id]),
        user=user,
        organization_id=org.id,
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
            WorkspaceEdit(credential_ids=[], plugin_ids=[]),
            user=user,
            organization_id=org.id,
        )
    )
    assert not workspace.credentials.filter(pk=credential.pk).exists()
    readiness = WorkspacePluginService().list_workspace_plugins(
        workspace=workspace, org_id=org.id
    )[0]
    assert readiness["ready"] is False
