"""API tests for the plugins domain.

Covers RBAC/API-key permissions, cross-org 404s, nested creation, built-in
plugins, atomic component updates and the managed desktop resource.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.organizations.models import MembershipRole
from apps.plugins import api as plugins_api
from apps.plugins.models import Plugin
from apps.plugins.services.catalog import OPENCURIA_PLUGIN_ID
from tests.apps.accounts.factories import create_user
from tests.apps.plugins.api_fixtures import (
    api_context,
    minimal_plugin_body,
    patch_json,
    post_json,
)
from tests.support.routes import served_by

served = served_by(plugins_api)


@pytest.mark.django_db
def test_member_creates_personal_but_not_organization_plugins(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    response = client.get("/api/v1/plugins/", headers=ctx["headers"])
    assert response.status_code == 200

    response = post_json(
        client, "/api/v1/plugins/", ctx["headers"], minimal_plugin_body()
    )
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
    assert not Plugin.objects.filter(organization=ctx["org"]).exists()

    body = minimal_plugin_body()
    del body["scope"]
    response = post_json(client, "/api/v1/plugins/", ctx["headers"], body)
    assert response.status_code == 201, response.content[:500]
    payload = response.json()
    assert payload["scope"] == "personal"
    assert payload["organization_id"] is None
    assert payload["available"] is True
    assert payload["editable"] is True
    assert Plugin.objects.get(id=payload["id"]).owner_id == ctx["user"].id


@pytest.mark.django_db
def test_api_key_permission_enforced(client: Client):
    ctx = api_context(
        permissions=[APIKeyPermission.PLUGINS_READ.value],
    )
    response = client.get("/api/v1/plugins/", headers=ctx["headers"])
    assert response.status_code == 200

    response = post_json(
        client, "/api/v1/plugins/", ctx["headers"], minimal_plugin_body()
    )
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


@pytest.mark.django_db
def test_cross_org_plugin_is_404(client: Client):
    ctx_a = api_context()
    ctx_b = api_context()
    created = post_json(
        client, "/api/v1/plugins/", ctx_a["headers"], minimal_plugin_body()
    )
    assert created.status_code == 201
    plugin_id = created.json()["id"]

    visible = client.get("/api/v1/plugins/", headers=ctx_b["headers"])
    assert plugin_id not in {plugin["id"] for plugin in visible.json()}

    response = patch_json(
        client, f"/api/v1/plugins/{plugin_id}/", ctx_b["headers"], {"name": "X"}
    )
    assert response.status_code == 404

    response = client.delete(f"/api/v1/plugins/{plugin_id}/", headers=ctx_b["headers"])
    assert response.status_code == 404


@pytest.mark.django_db
def test_global_plugin_readable_but_not_editable_via_rest(client: Client):
    ctx = api_context()
    response = client.get("/api/v1/plugins/", headers=ctx["headers"])
    assert response.status_code == 200
    payload = response.json()
    global_plugins = [p for p in payload if p["is_global"]]
    assert global_plugins, "expected the seeded global Playwright plugin"
    playwright = next(p for p in payload if p["slug"] == "playwright")
    assert playwright["mcp_servers"][0]["command"] == "npx"

    response = patch_json(
        client,
        f"/api/v1/plugins/{playwright['id']}/",
        ctx["headers"],
        {"name": "Hacked"},
    )
    assert response.status_code == 403
    response = client.delete(
        f"/api/v1/plugins/{playwright['id']}/", headers=ctx["headers"]
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_builtin_transport_is_reserved(client: Client):
    ctx = api_context()
    body = {
        "name": "Impostor",
        "mcp_servers": [{"name": "Server", "transport": "builtin"}],
    }
    for scope in ("personal", "organization"):
        response = post_json(
            client, "/api/v1/plugins/", ctx["headers"], {**body, "scope": scope}
        )
        assert response.status_code == 400
        assert "builtin" not in response.json()["detail"]
    assert not Plugin.objects.filter(organization=ctx["org"]).exists()
    assert not Plugin.objects.filter(owner=ctx["user"]).exists()


@pytest.mark.django_db
def test_admin_cannot_delete_builtin_opencuria_plugin(rf):
    from django.contrib.admin.sites import site

    from apps.plugins.models import PluginMcpServer

    request = rf.get("/")
    request.user = create_user(
        f"staff-{uuid.uuid4().hex[:8]}@example.com",
        "secret",
        is_staff=True,
        is_superuser=True,
    )
    plugin = Plugin.objects.get(id=OPENCURIA_PLUGIN_ID)
    server = plugin.mcp_servers.get()
    plugin_admin = site._registry[Plugin]
    server_admin = site._registry[PluginMcpServer]
    assert plugin_admin.has_delete_permission(request, plugin) is False
    assert server_admin.has_delete_permission(request, server) is False
    server_inline = next(
        inline
        for inline in plugin_admin.get_inline_instances(request, plugin)
        if inline.model is PluginMcpServer
    )
    assert server_inline.has_delete_permission(request, plugin) is False

    # Bulk "delete selected" skips the built-in plugin and its server.
    plugin_admin.delete_queryset(request, Plugin.objects.filter(id=plugin.id))
    server_admin.delete_queryset(request, PluginMcpServer.objects.filter(id=server.id))
    assert Plugin.objects.filter(id=plugin.id).exists()
    assert PluginMcpServer.objects.filter(id=server.id).exists()
    playwright = Plugin.objects.get(slug="playwright", organization__isnull=True)
    assert plugin_admin.has_delete_permission(request, playwright) is True


@pytest.mark.django_db
def test_patch_replaces_components_atomically(client: Client):
    ctx = api_context()
    created = post_json(
        client, "/api/v1/plugins/", ctx["headers"], minimal_plugin_body()
    )
    plugin_id = created.json()["id"]
    assert len(created.json()["skills"]) == 1

    response = patch_json(
        client,
        f"/api/v1/plugins/{plugin_id}/",
        ctx["headers"],
        {
            "name": "Renamed",
            "skills": [
                {"name": "One", "body": "b1"},
                {"name": "Two", "body": "b2"},
            ],
            "mcp_servers": [],
        },
    )
    assert response.status_code == 200, response.content[:500]
    payload = response.json()
    assert payload["name"] == "Renamed"
    assert len(payload["skills"]) == 2
    assert payload["mcp_servers"] == []

    # Invalid replacement leaves stored components untouched.
    bad = patch_json(
        client,
        f"/api/v1/plugins/{plugin_id}/",
        ctx["headers"],
        {"mcp_servers": [{"name": "Bad", "transport": "stdio"}]},
    )
    assert bad.status_code == 400
    current = next(
        plugin
        for plugin in client.get("/api/v1/plugins/", headers=ctx["headers"]).json()
        if plugin["id"] == plugin_id
    )
    assert len(current["skills"]) == 2


@pytest.mark.django_db
def test_managed_desktop_roundtrip_and_conflicts(client):
    ctx = api_context()
    headers = ctx["headers"]
    body: dict[str, Any] = {
        "name": "Desktop tools",
        "mcp_servers": [
            {
                "name": "Tools",
                "command": "npx",
                "resources": {"desktop": {}},
            }
        ],
    }
    response = post_json(client, "/api/v1/plugins/", headers, body)
    assert response.status_code == 201, response.content
    plugin = response.json()
    assert plugin["mcp_servers"][0]["resources"] == {
        "desktop": {"activation": "server_start"}
    }
    response = patch_json(
        client,
        f"/api/v1/plugins/{plugin['id']}/",
        headers,
        {"description": "Preserve resources"},
    )
    assert response.status_code == 200
    assert (
        response.json()["mcp_servers"][0]["resources"]
        == plugin["mcp_servers"][0]["resources"]
    )
    for key in ("DISPLAY", "XAUTHORITY"):
        body["name"] = f"Conflict {key}"
        body["mcp_servers"][0]["env"] = {key: "explicit"}
        assert post_json(client, "/api/v1/plugins/", headers, body).status_code == 400
    body["name"] = "HTTP conflict"
    body["mcp_servers"][0].update(
        env={}, transport="sse", command="", url="https://example.com/mcp"
    )
    assert post_json(client, "/api/v1/plugins/", headers, body).status_code == 400
    body["mcp_servers"][0]["resources"] = {"desktop": {"activation": "invalid"}}
    assert post_json(client, "/api/v1/plugins/", headers, body).status_code == 422
