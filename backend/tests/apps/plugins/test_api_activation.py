"""Plugin API activation: organization release, inheritance and workspace selection."""

from __future__ import annotations

import uuid

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.plugins import api as plugins_api
from apps.plugins.models import WorkspacePluginActivation
from apps.runners.api import workspaces as workspaces_api
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.repositories.workspaces import NewWorkspace
from common.utils import hash_token
from tests.apps.plugins.api_fixtures import (
    api_context,
    minimal_plugin_body,
    org_credential,
    patch_json,
    plugin_with_secret,
    post_json,
    put_json,
    workspace_for,
)
from tests.apps.runners.factories import create_image, owner_of
from tests.support.routes import served_by

served = served_by(plugins_api, workspaces_api)


@pytest.mark.django_db
def test_activation_inheritance_and_workspace_flow(client: Client):
    ctx = api_context()
    plugin = plugin_with_secret(client, ctx, "Flow")
    assert plugin["id"] in {
        p["id"]
        for p in client.get("/api/v1/plugins/", headers=ctx["headers"]).json()
        if p["org_enabled"]
    }
    workspace = workspace_for(ctx)
    path = f"/api/v1/workspaces/{workspace.id}/"

    blocked = put_json(client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]})
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "missing_plugin_credentials"
    assert blocked.json()["gaps"][0]["service_id"] == plugin["service_id"]
    assert not WorkspacePluginActivation.objects.filter(workspace=workspace).exists()

    workspace.credentials.add(org_credential(ctx, plugin["service_id"]))
    ok = put_json(client, path, ctx["headers"], {"plugin_ids": [plugin["id"]]})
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
        WorkspaceSelection,
    )

    ctx = api_context()
    plugin = plugin_with_secret(client, ctx, "Atomic Workspace")
    runner = Runner.objects.create(
        name="atomic-runner",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=ctx["org"],
    )
    base = create_image(runner, ctx["user"])
    counts = (Workspace.objects.count(), Task.objects.count())
    with pytest.raises(PluginSelectionError) as error:
        WorkspaceConfigurationService().create(
            NewWorkspace(
                base_image_instance=base,
                workspace_id=uuid.uuid4(),
                runner=runner,
                organization_id=owner_of(runner).id,
                name="Workspace",
                created_by=ctx["user"],
                qemu_vcpus=runner.qemu_default_vcpus,
                qemu_memory_mb=runner.qemu_default_memory_mb,
                qemu_disk_size_gb=runner.qemu_default_disk_size_gb,
            ),
            WorkspaceSelection(
                organization_id=ctx["org"].id,
                credentials=[],
                plugin_ids=[uuid.UUID(plugin["id"])],
            ),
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
    ctx = api_context(permissions=permissions)
    workspace = workspace_for(ctx)
    response = put_json(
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
    ctx = api_context()
    created = post_json(
        client, "/api/v1/plugins/", ctx["headers"], minimal_plugin_body("Gated")
    )
    plugin_path = f"/api/v1/plugins/{created.json()['id']}/"
    activation = f"{plugin_path}activation/"
    for change in ({"published": False}, {"published": True, "enabled": False}):
        assert (
            patch_json(client, plugin_path, ctx["headers"], change).status_code == 200
        )
        blocked = post_json(client, activation, ctx["headers"], {"active": True})
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "plugin_not_available"
    patch_json(client, plugin_path, ctx["headers"], {"enabled": True})
    for active in (True, False, False):
        response = post_json(client, activation, ctx["headers"], {"active": active})
        assert response.status_code == 200
        assert response.json()["org_enabled"] is active


@pytest.mark.django_db
def test_workspace_activation_rejects_unpublished_plugin(client: Client):
    ctx = api_context()
    created = post_json(
        client, "/api/v1/plugins/", ctx["headers"], minimal_plugin_body("WPGated")
    ).json()
    plugin_id = created["id"]
    workspace = workspace_for(ctx)
    post_json(
        client,
        f"/api/v1/plugins/{plugin_id}/activation/",
        ctx["headers"],
        {"active": True},
    )
    # Unpublish after org activation: workspace activation now 409s with
    # a machine-readable code (org toggle stays as-is).
    patch_json(
        client, f"/api/v1/plugins/{plugin_id}/", ctx["headers"], {"published": False}
    )
    blocked = put_json(
        client,
        f"/api/v1/workspaces/{workspace.id}/",
        ctx["headers"],
        {"plugin_ids": [plugin_id]},
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "plugin_not_available"
