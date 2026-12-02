"""
API tests for the plugins domain.

Covers RBAC/API-key permissions, cross-org 404s, nested creation,
activation inheritance, workspace activation credential gating,
the credential removal guard, and the global Playwright seed exposure via the API.
"""

from __future__ import annotations

import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.credentials.models import (
    Credential,
    CredentialService,
    OrgCredentialServiceActivation,
)
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.models import Plugin, WorkspacePluginActivation
from apps.plugins.services.catalog import OPENCURIA_PLUGIN_ID
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.tests.factories import create_image, create_workspace
from common.utils import generate_api_token, hash_token


@pytest.fixture
def client() -> Client:
    return Client()


def _ctx(*, role: str = MembershipRole.ADMIN, permissions: list[str] | None = None):
    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"plugin-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    org = Organization.objects.create(
        name=f"Org {uuid.uuid4().hex[:6]}",
        slug=f"org-{uuid.uuid4().hex[:10]}",
    )
    Membership.objects.create(user=user, organization=org, role=role)
    perms = (
        permissions
        if permissions is not None
        else [
            APIKeyPermission.PLUGINS_READ.value,
            APIKeyPermission.PLUGINS_WRITE.value,
            APIKeyPermission.CREDENTIALS_READ.value,
            APIKeyPermission.CREDENTIALS_WRITE.value,
            APIKeyPermission.ORG_CREDENTIAL_SERVICES_READ.value,
            APIKeyPermission.ORG_CREDENTIAL_SERVICES_WRITE.value,
            APIKeyPermission.WORKSPACES_UPDATE.value,
        ]
    )
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name="plugin-test-key",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=perms,
    )
    return {
        "user": user,
        "org": org,
        "headers": {
            "HTTP_X_API_KEY": token,
            "HTTP_X_ORGANIZATION_ID": str(org.id),
        },
    }


def _prepare_plugin_dependencies(body: dict, headers: dict) -> dict:
    """Adapt concise test fixtures to the top-level service_id API contract."""
    if "credential_requirements" not in body:
        return body
    from apps.credentials.services.service_definitions import (
        CredentialServiceSvc,
        OrgCredentialServiceActivationSvc,
    )

    org_id = uuid.UUID(headers["HTTP_X_ORGANIZATION_ID"])
    servers = {
        server.get("oauth_requirement_key"): server
        for server in body.get("mcp_servers", [])
    }
    requirements = []
    for raw in body["credential_requirements"]:
        item = dict(raw)
        nested = item.get("credential_service") or {}
        service_id = item.get("service_id") or nested.get("service_id")
        if service_id is None:
            credential_type = nested.get("credential_type", "env")
            endpoint = (
                servers[item["key"]]["url"] if credential_type == "mcp_oauth" else ""
            )
            service = CredentialServiceSvc().create_service(
                name=nested.get("name") or item["key"],
                slug=nested.get("slug") or nested.get("name") or item["key"],
                description=nested.get("description", ""),
                credential_type=credential_type,
                env_var_name=nested.get("env_var_name", ""),
                target_path=nested.get("target_path", ""),
                label=nested.get("label", ""),
                organization_id=org_id,
                oauth_server_url=endpoint,
            )
            OrgCredentialServiceActivationSvc().set_activation(
                org_id=org_id, service=service, active=True
            )
            service_id = service.id
        requirements.append(
            {
                "key": item["key"],
                "description": item.get("description", ""),
                "required": item.get("required", True),
                "service_id": str(service_id),
            }
        )
    return {**body, "credential_requirements": requirements}


def _post(client: Client, path: str, headers: dict, body: dict):
    if path == "/api/v1/plugins/":
        body = _prepare_plugin_dependencies(body, headers)
    return client.post(
        path,
        data=json.dumps(body),
        content_type="application/json",
        **headers,
    )


def _patch(client: Client, path: str, headers: dict, body: dict):
    if "credential_requirements" in body:
        body = _prepare_plugin_dependencies(body, headers)
    return client.patch(
        path,
        data=json.dumps(body),
        content_type="application/json",
        **headers,
    )


def _put(client: Client, path: str, headers: dict, body: dict):
    return client.patch(
        path,
        data=json.dumps(body),
        content_type="application/json",
        **headers,
    )


def _create_workspace(ctx) -> Workspace:
    runner = Runner.objects.create(
        name="r",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=ctx["org"],
    )
    return create_workspace(runner=runner, name="w", created_by=ctx["user"])


def _minimal_plugin_body(
    name: str = "My Plugin", *, scope: str = "organization"
) -> dict:
    return {
        "name": name,
        "scope": scope,
        "skills": [
            {"name": "Guide", "body": "# guide", "position": 0},
        ],
        "mcp_servers": [
            {
                "name": "Tools",
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "thing"],
            },
        ],
    }


def _plugin_with_secret(client: Client, ctx: dict, name: str, *, active=True) -> dict:
    """Create an organization plugin requiring one new env service."""
    body = _minimal_plugin_body(name)
    body["credential_requirements"] = [
        {
            "key": "token",
            "credential_service": {
                "name": f"{name} Service",
                "credential_type": "env",
                "env_var_name": "TOKEN",
            },
        }
    ]
    created = _post(client, "/api/v1/plugins/", ctx["headers"], body).json()
    if active:
        path = f"/api/v1/plugins/{created['id']}/activation/"
        _post(client, path, ctx["headers"], {"active": True})
    created["service_id"] = created["credential_requirements"][0]["service_id"]
    return created


def _org_credential(ctx: dict, service_id: str):
    return CredentialSvc().create_org_credential(
        organization_id=ctx["org"].id,
        service_id=uuid.UUID(service_id),
        name="token",
        value="secret",
        user=ctx["user"],
    )


@pytest.mark.django_db
def test_member_creates_personal_but_not_organization_plugins(client: Client):
    ctx = _ctx(role=MembershipRole.MEMBER)
    response = client.get("/api/v1/plugins/", **ctx["headers"])
    assert response.status_code == 200

    response = _post(client, "/api/v1/plugins/", ctx["headers"], _minimal_plugin_body())
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
    assert not Plugin.objects.filter(organization=ctx["org"]).exists()

    body = _minimal_plugin_body()
    del body["scope"]
    response = _post(client, "/api/v1/plugins/", ctx["headers"], body)
    assert response.status_code == 201, response.content[:500]
    payload = response.json()
    assert payload["scope"] == "personal"
    assert payload["organization_id"] is None
    assert payload["available"] is True
    assert payload["editable"] is True
    assert Plugin.objects.get(id=payload["id"]).owner_id == ctx["user"].id


@pytest.mark.django_db
def test_api_key_permission_enforced(client: Client):
    ctx = _ctx(
        permissions=[APIKeyPermission.PLUGINS_READ.value],
    )
    response = client.get("/api/v1/plugins/", **ctx["headers"])
    assert response.status_code == 200

    response = _post(client, "/api/v1/plugins/", ctx["headers"], _minimal_plugin_body())
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


@pytest.mark.django_db
def test_cross_org_plugin_is_404(client: Client):
    ctx_a = _ctx()
    ctx_b = _ctx()
    created = _post(
        client, "/api/v1/plugins/", ctx_a["headers"], _minimal_plugin_body()
    )
    assert created.status_code == 201
    plugin_id = created.json()["id"]

    visible = client.get("/api/v1/plugins/", **ctx_b["headers"])
    assert plugin_id not in {plugin["id"] for plugin in visible.json()}

    response = _patch(
        client, f"/api/v1/plugins/{plugin_id}/", ctx_b["headers"], {"name": "X"}
    )
    assert response.status_code == 404

    response = client.delete(f"/api/v1/plugins/{plugin_id}/", **ctx_b["headers"])
    assert response.status_code == 404


@pytest.mark.django_db
def test_oauth_plugin_references_existing_service_endpoint(client: Client):
    ctx = _ctx()
    from apps.credentials.services.service_definitions import CredentialServiceSvc

    service = CredentialServiceSvc().create_service(
        name="Reusable MCP",
        slug="reusable-mcp",
        description="",
        credential_type="mcp_oauth",
        env_var_name="",
        target_path="",
        label="Connect",
        organization_id=ctx["org"].id,
        oauth_server_url="https://mcp.example/mcp",
    )
    OrgCredentialServiceActivation.objects.create(
        organization=ctx["org"], credential_service=service
    )
    body = {
        "name": "OAuth plugin",
        "slug": "oauth-plugin",
        "scope": "organization",
        "mcp_servers": [
            {
                "name": "MCP",
                "transport": "streamable_http",
                "url": service.oauth_server_url,
                "auth_type": "oauth",
                "oauth_requirement_key": "connect",
            }
        ],
        "credential_requirements": [{"key": "connect", "service_id": str(service.id)}],
    }
    response = _post(client, "/api/v1/plugins/", ctx["headers"], body)
    assert response.status_code == 201, response.content
    assert response.json()["credential_requirements"][0]["service_id"] == str(
        service.id
    )
    assert not hasattr(service, "plugin_owned")

    mismatched = {
        **body,
        "slug": "bad-endpoint",
        "mcp_servers": [{**body["mcp_servers"][0], "url": "https://other.example/mcp"}],
    }
    invalid = _post(client, "/api/v1/plugins/", ctx["headers"], mismatched)
    assert invalid.status_code == 400


@pytest.mark.django_db
def test_plugin_rejects_oauth_endpoint_change(client: Client):
    """OAuth plugin endpoints cannot diverge from their service endpoint."""
    ctx = _ctx()
    from apps.credentials.services.service_definitions import CredentialServiceSvc

    service = CredentialServiceSvc().create_service(
        name="Connect One",
        slug="connect-one",
        description="",
        credential_type="mcp_oauth",
        env_var_name="",
        target_path="",
        label="Connect",
        organization_id=ctx["org"].id,
        oauth_server_url="https://one.example/mcp",
    )
    OrgCredentialServiceActivation.objects.create(
        organization=ctx["org"], credential_service=service
    )
    body = {
        "name": "OAuth Rename",
        "slug": "oauth-rename",
        "scope": "organization",
        "skills": [{"name": "Guide", "slug": "guide", "body": "# Guide"}],
        "mcp_servers": [
            {
                "name": "One",
                "slug": "one",
                "transport": "streamable_http",
                "url": service.oauth_server_url,
                "auth_type": "oauth",
                "oauth_requirement_key": "one_auth",
            }
        ],
        "credential_requirements": [{"key": "one_auth", "service_id": str(service.id)}],
    }
    created = _post(client, "/api/v1/plugins/", ctx["headers"], body)
    assert created.status_code == 201, created.content
    plugin_id = created.json()["id"]
    server = created.json()["mcp_servers"][0]
    changed_server = {**server, "url": "https://one-new.example/mcp"}
    response = _patch(
        client,
        f"/api/v1/plugins/{plugin_id}/",
        ctx["headers"],
        {
            "mcp_servers": [changed_server],
            "credential_requirements": [
                {"key": "one_auth", "service_id": str(service.id)}
            ],
        },
    )
    assert response.status_code == 400
    refreshed = next(
        plugin
        for plugin in client.get("/api/v1/plugins/", **ctx["headers"]).json()
        if plugin["id"] == plugin_id
    )
    assert refreshed["mcp_servers"][0]["url"] == service.oauth_server_url


@pytest.mark.django_db
def test_oauth_server_urls_require_clean_https_urls(client: Client):
    from apps.plugins.services.validation import normalize_mcp_payload

    base = {
        "name": "OAuth MCP",
        "transport": "streamable_http",
        "auth_type": "oauth",
        "oauth_requirement_key": "connect",
        "url": "https://mcp.example/mcp",
    }
    assert normalize_mcp_payload(base)["url"] == base["url"]
    for url in (
        "http://mcp.example/mcp",
        "https://user:pass@mcp.example/mcp",
        "https://mcp.example/mcp?token=secret",
        "https://mcp.example/mcp#fragment",
        "https://mcp.example/mcp?",
        "https://mcp.example/mcp#",
    ):
        with pytest.raises(ValueError, match="HTTPS URL"):
            normalize_mcp_payload({**base, "url": url})


@pytest.mark.django_db
def test_global_plugin_readable_but_not_editable_via_rest(client: Client):
    ctx = _ctx()
    response = client.get("/api/v1/plugins/", **ctx["headers"])
    assert response.status_code == 200
    payload = response.json()
    global_plugins = [p for p in payload if p["is_global"]]
    assert global_plugins, "expected the seeded global Playwright plugin"
    playwright = next(p for p in payload if p["slug"] == "playwright")
    assert playwright["mcp_servers"][0]["command"] == "npx"

    response = _patch(
        client,
        f"/api/v1/plugins/{playwright['id']}/",
        ctx["headers"],
        {"name": "Hacked"},
    )
    assert response.status_code == 403
    response = client.delete(f"/api/v1/plugins/{playwright['id']}/", **ctx["headers"])
    assert response.status_code == 403


@pytest.mark.django_db
def test_builtin_transport_is_reserved(client: Client):
    ctx = _ctx()
    body = {
        "name": "Impostor",
        "mcp_servers": [{"name": "Server", "transport": "builtin"}],
    }
    for scope in ("personal", "organization"):
        response = _post(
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
    request.user = get_user_model().objects.create_superuser(
        email=f"staff-{uuid.uuid4().hex[:8]}@example.com", password="secret"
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
    ctx = _ctx()
    created = _post(client, "/api/v1/plugins/", ctx["headers"], _minimal_plugin_body())
    plugin_id = created.json()["id"]
    assert len(created.json()["skills"]) == 1

    response = _patch(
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
    bad = _patch(
        client,
        f"/api/v1/plugins/{plugin_id}/",
        ctx["headers"],
        {"mcp_servers": [{"name": "Bad", "transport": "stdio"}]},
    )
    assert bad.status_code == 400
    current = next(
        plugin
        for plugin in client.get("/api/v1/plugins/", **ctx["headers"]).json()
        if plugin["id"] == plugin_id
    )
    assert len(current["skills"]) == 2


@pytest.mark.django_db
def test_activation_inheritance_and_workspace_flow(client: Client):
    ctx = _ctx()
    plugin = _plugin_with_secret(client, ctx, "Flow")
    assert plugin["id"] in {
        p["id"]
        for p in client.get("/api/v1/plugins/", **ctx["headers"]).json()
        if p["org_enabled"]
    }
    workspace = _create_workspace(ctx)
    path = f"/api/v1/workspaces/{workspace.id}/"

    blocked = _put(client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]})
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "missing_plugin_credentials"
    assert blocked.json()["gaps"][0]["service_id"] == plugin["service_id"]
    assert not workspace.plugin_activations.exists()

    workspace.credentials.add(_org_credential(ctx, plugin["service_id"]))
    ok = _put(client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]})
    assert ok.status_code == 200, ok.content[:500]
    assert ok.json()["plugin_ids"] == [plugin["id"]]
    row = WorkspacePluginActivation.objects.get(
        workspace=workspace, plugin_id=plugin["id"]
    )
    assert row.enabled_by_id == ctx["user"].id


@pytest.mark.django_db
def test_workspace_selection_create_validation_is_atomic(client: Client):
    """Missing requirements prevent a workspace/task row from being created."""
    from apps.plugins.services.workspace_selection import PluginSelectionError
    from apps.runners.models.workspaces import Task
    from apps.runners.services.workspace_configuration import (
        WorkspaceConfigurationService,
    )

    ctx = _ctx()
    plugin = _plugin_with_secret(client, ctx, "Atomic Workspace")
    runner = Runner.objects.create(
        name="atomic-runner",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=ctx["org"],
    )
    base = create_image(runner, ctx["user"])
    counts = (Workspace.objects.count(), Task.objects.count())
    with pytest.raises(PluginSelectionError) as error:
        WorkspaceConfigurationService().create(
            workspace_fields={"base_image_instance": base},
            runner=runner,
            user=ctx["user"],
            organization_id=ctx["org"].id,
            credentials=[],
            plugin_ids=[uuid.UUID(plugin["id"])],
            task_id=uuid.uuid4(),
        )
    assert error.value.gaps[0]["service_id"] == plugin["service_id"]
    assert (Workspace.objects.count(), Task.objects.count()) == counts


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("permissions", "field", "expected"),
    [
        ([APIKeyPermission.WORKSPACES_UPDATE.value], "plugin_ids", "plugins:write"),
        (
            [APIKeyPermission.WORKSPACES_UPDATE.value],
            "credential_ids",
            "credentials:read",
        ),
    ],
)
def test_workspace_configuration_requires_selection_permissions(
    client: Client, permissions, field, expected
):
    ctx = _ctx(permissions=permissions)
    workspace = _create_workspace(ctx)
    response = _put(
        client,
        f"/api/v1/workspaces/{workspace.id}/",
        ctx["headers"],
        {field: []},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"
    assert expected in response.json()["detail"]


@pytest.mark.django_db
def test_org_activation_requires_effective_plugin(client: Client):
    ctx = _ctx()
    created = _post(
        client, "/api/v1/plugins/", ctx["headers"], _minimal_plugin_body("Gated")
    )
    plugin_path = f"/api/v1/plugins/{created.json()['id']}/"
    activation = f"{plugin_path}activation/"
    for change in ({"published": False}, {"published": True, "enabled": False}):
        assert _patch(client, plugin_path, ctx["headers"], change).status_code == 200
        blocked = _post(client, activation, ctx["headers"], {"active": True})
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "plugin_not_available"
    _patch(client, plugin_path, ctx["headers"], {"enabled": True})
    for active in (True, False, False):
        response = _post(client, activation, ctx["headers"], {"active": active})
        assert response.status_code == 200
        assert response.json()["org_enabled"] is active


@pytest.mark.django_db
def test_workspace_activation_rejects_unpublished_plugin(client: Client):
    ctx = _ctx()
    created = _post(
        client, "/api/v1/plugins/", ctx["headers"], _minimal_plugin_body("WPGated")
    ).json()
    plugin_id = created["id"]
    workspace = _create_workspace(ctx)
    _post(
        client,
        f"/api/v1/plugins/{plugin_id}/activation/",
        ctx["headers"],
        {"active": True},
    )
    # Unpublish after org activation: workspace activation now 409s with
    # a machine-readable code (org toggle stays as-is).
    _patch(
        client, f"/api/v1/plugins/{plugin_id}/", ctx["headers"], {"published": False}
    )
    blocked = _put(
        client,
        f"/api/v1/workspaces/{workspace.id}/",
        ctx["headers"],
        {"plugin_ids": [plugin_id]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "plugin_not_available"


@pytest.mark.django_db
def test_plugin_delete_keeps_its_credential_services(client: Client):
    """Services and credentials of a deleted plugin stay independent."""
    ctx = _ctx()
    plugin = _plugin_with_secret(client, ctx, "Scoped-Del", active=False)
    CredentialSvc().create_personal_credential(
        service_id=uuid.UUID(plugin["service_id"]),
        name="personal token",
        value="secret",
        user=ctx["user"],
        org_id=ctx["org"].id,
    )
    response = client.delete(f"/api/v1/plugins/{plugin['id']}/", **ctx["headers"])
    assert response.status_code == 204, response.content[:500]
    assert Credential.objects.filter(service_id=plugin["service_id"]).exists()
    assert CredentialService.objects.filter(id=plugin["service_id"]).exists()
    assert not Plugin.objects.filter(id=plugin["id"]).exists()


@pytest.mark.django_db
def test_credential_delete_blocked_while_plugin_active(client: Client):
    ctx = _ctx()
    plugin = _plugin_with_secret(client, ctx, "DelGuard")
    workspace = _create_workspace(ctx)
    credential = _org_credential(ctx, plugin["service_id"])
    workspace.credentials.add(credential)
    path = f"/api/v1/workspaces/{workspace.id}/"
    assert (
        _put(client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]}).status_code
        == 200
    )
    credential_path = f"/api/v1/credentials/{credential.id}/"

    response = client.delete(credential_path, **ctx["headers"])
    assert response.status_code == 409, response.content[:500]
    assert response.json()["code"] == "plugin_credentials_in_use"
    assert f"{workspace.id}:{plugin['id']}:token" in response.json()["detail"]
    assert Credential.objects.filter(id=credential.id).exists()

    # Rotating the value keeps the attachment and never conflicts.
    rotated = client.patch(
        credential_path,
        data=json.dumps({"value": "rotated-secret"}),
        content_type="application/json",
        **ctx["headers"],
    )
    assert rotated.status_code == 200, rotated.content[:500]
    assert workspace.credentials.filter(id=credential.id).exists()

    assert _put(client, path, ctx["headers"], {"plugin_ids": []}).status_code == 200
    assert client.delete(credential_path, **ctx["headers"]).status_code == 204


@pytest.mark.django_db
def test_credential_removal_guard_on_workspace_update(client: Client):
    ctx = _ctx()
    plugin = _plugin_with_secret(client, ctx, "Guarded")
    workspace = _create_workspace(ctx)
    workspace.credentials.add(_org_credential(ctx, plugin["service_id"]))
    path = f"/api/v1/workspaces/{workspace.id}/"
    assert (
        _put(client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]}).status_code
        == 200
    )
    response = _put(client, path, ctx["headers"], {"credential_ids": []})
    assert response.status_code == 409, response.content[:500]


@pytest.mark.django_db
def test_credential_service_list_is_org_safe(client: Client):
    ctx_a, ctx_b = _ctx(), _ctx()
    service_id = _plugin_with_secret(client, ctx_a, "Scoped", active=False)[
        "service_id"
    ]
    listed_a = client.get("/api/v1/credential-services/", **ctx_a["headers"]).json()
    listed_b = client.get("/api/v1/credential-services/", **ctx_b["headers"]).json()
    assert any(s["id"] == service_id for s in listed_a)
    assert all(s["id"] != service_id for s in listed_b)
    assert any(s["organization_id"] is None for s in listed_b)


@pytest.mark.django_db
def test_personal_credential_delete_cross_org_fanout(client: Client):
    """The delete guard checks each attached workspace in its own organization."""
    ctx_a, ctx_b = _ctx(), _ctx()
    plugin = _plugin_with_secret(client, ctx_a, "CrossOrg")
    ws_a = _create_workspace(ctx_a)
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
        _put(client, path, ctx_a["headers"], {"plugin_ids": [plugin["id"]]}).status_code
        == 200
    )
    response = client.delete(
        f"/api/v1/credentials/{credential.id}/", **ctx_a["headers"]
    )
    assert response.status_code == 409, response.content[:500]
    assert str(ws_a.id) in response.json()["detail"]


@pytest.mark.django_db
def test_managed_desktop_roundtrip_and_conflicts(client):
    ctx = _ctx()
    headers = ctx["headers"]
    body = {
        "name": "Desktop tools",
        "mcp_servers": [
            {
                "name": "Tools",
                "command": "npx",
                "resources": {"desktop": {}},
            }
        ],
    }
    response = _post(client, "/api/v1/plugins/", headers, body)
    assert response.status_code == 201, response.content
    plugin = response.json()
    assert plugin["mcp_servers"][0]["resources"] == {
        "desktop": {"activation": "server_start"}
    }
    response = _patch(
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
        assert _post(client, "/api/v1/plugins/", headers, body).status_code == 400
    body["name"] = "HTTP conflict"
    body["mcp_servers"][0].update(
        env={}, transport="sse", command="", url="https://example.com/mcp"
    )
    assert _post(client, "/api/v1/plugins/", headers, body).status_code == 400
    body["mcp_servers"][0]["resources"] = {"desktop": {"activation": "invalid"}}
    assert _post(client, "/api/v1/plugins/", headers, body).status_code == 422
