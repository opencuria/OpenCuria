"""Plugin API and plugin credentials: services, removal guards, org safety."""

from __future__ import annotations

import json
import uuid

import pytest
from django.test import Client

from apps.credentials.api import credentials as credentials_api
from apps.credentials.models import (
    Credential,
    CredentialService,
)
from apps.credentials.services.credentials import CredentialSvc
from apps.plugins import api as plugins_api
from apps.plugins.models import Plugin
from apps.runners.api import workspaces as workspaces_api
from apps.runners.models.runners import Runner
from common.utils import hash_token
from tests.apps.plugins.api_fixtures import (
    api_context,
    org_credential,
    plugin_with_secret,
    put_json,
    workspace_for,
)
from tests.apps.runners.factories import create_workspace
from tests.support.routes import served_by

served = served_by(plugins_api, credentials_api, workspaces_api)


@pytest.mark.django_db
def test_plugin_delete_keeps_its_credential_services(client: Client):
    """Services and credentials of a deleted plugin stay independent."""
    ctx = api_context()
    plugin = plugin_with_secret(client, ctx, "Scoped-Del", active=False)
    CredentialSvc().create_personal_credential(
        service_id=uuid.UUID(plugin["service_id"]),
        name="personal token",
        value="secret",
        user=ctx["user"],
        org_id=ctx["org"].id,
    )
    response = client.delete(f"/api/v1/plugins/{plugin['id']}/", headers=ctx["headers"])
    assert response.status_code == 204, response.content[:500]
    assert Credential.objects.filter(service_id=plugin["service_id"]).exists()
    assert CredentialService.objects.filter(id=plugin["service_id"]).exists()
    assert not Plugin.objects.filter(id=plugin["id"]).exists()


@pytest.mark.django_db
def test_credential_delete_blocked_while_plugin_active(client: Client):
    ctx = api_context()
    plugin = plugin_with_secret(client, ctx, "DelGuard")
    workspace = workspace_for(ctx)
    credential = org_credential(ctx, plugin["service_id"])
    workspace.credentials.add(credential)
    path = f"/api/v1/workspaces/{workspace.id}/"
    assert (
        put_json(
            client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]}
        ).status_code
        == 200
    )
    credential_path = f"/api/v1/credentials/{credential.id}/"

    response = client.delete(credential_path, headers=ctx["headers"])
    assert response.status_code == 409, response.content[:500]
    assert response.json()["code"] == "plugin_credentials_in_use"
    assert f"{workspace.id}:{plugin['id']}:token" in response.json()["detail"]
    assert Credential.objects.filter(id=credential.id).exists()

    # Rotating the value keeps the attachment and never conflicts.
    rotated = client.patch(
        credential_path,
        data=json.dumps({"value": "rotated-secret"}),
        content_type="application/json",
        headers=ctx["headers"],
    )
    assert rotated.status_code == 200, rotated.content[:500]
    assert workspace.credentials.filter(id=credential.id).exists()

    assert put_json(client, path, ctx["headers"], {"plugin_ids": []}).status_code == 200
    assert client.delete(credential_path, headers=ctx["headers"]).status_code == 204


@pytest.mark.django_db
def test_credential_removal_guard_on_workspace_update(client: Client):
    ctx = api_context()
    plugin = plugin_with_secret(client, ctx, "Guarded")
    workspace = workspace_for(ctx)
    workspace.credentials.add(org_credential(ctx, plugin["service_id"]))
    path = f"/api/v1/workspaces/{workspace.id}/"
    assert (
        put_json(
            client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]}
        ).status_code
        == 200
    )
    response = put_json(client, path, ctx["headers"], {"credential_ids": []})
    assert response.status_code == 409, response.content[:500]


@pytest.mark.django_db
def test_credential_service_list_is_org_safe(client: Client):
    ctx_a, ctx_b = api_context(), api_context()
    service_id = plugin_with_secret(client, ctx_a, "Scoped", active=False)["service_id"]
    listed_a = client.get(
        "/api/v1/credential-services/", headers=ctx_a["headers"]
    ).json()
    listed_b = client.get(
        "/api/v1/credential-services/", headers=ctx_b["headers"]
    ).json()
    assert any(s["id"] == service_id for s in listed_a)
    assert all(s["id"] != service_id for s in listed_b)
    assert any(s["organization_id"] is None for s in listed_b)


@pytest.mark.django_db
def test_personal_credential_delete_cross_org_fanout(client: Client):
    """The delete guard checks each attached workspace in its own organization."""
    ctx_a, ctx_b = api_context(), api_context()
    plugin = plugin_with_secret(client, ctx_a, "CrossOrg")
    ws_a = workspace_for(ctx_a)
    runner_b = Runner.objects.create(
        name="rb",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=ctx_b["org"],
    )
    ws_b = create_workspace(runner=runner_b, name="wb", created_by=ctx_a["user"])
    credential = CredentialSvc().create_personal_credential(
        service_id=uuid.UUID(plugin["service_id"]),
        name="shared personal",
        value="secret",
        user=ctx_a["user"],
        org_id=ctx_a["org"].id,
    )
    ws_a.credentials.add(credential)
    ws_b.credentials.add(credential)
    path = f"/api/v1/workspaces/{ws_a.id}/"
    assert (
        put_json(
            client, path, ctx_a["headers"], {"plugin_ids": [plugin["id"]]}
        ).status_code
        == 200
    )
    response = client.delete(
        f"/api/v1/credentials/{credential.id}/", headers=ctx_a["headers"]
    )
    assert response.status_code == 409, response.content[:500]
    assert str(ws_a.id) in response.json()["detail"]
