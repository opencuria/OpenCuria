"""Runtime snapshot selection, freshness and bounded database work."""

from __future__ import annotations

import pytest

from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginCredentialRequirement,
    PluginMcpServer,
    PluginSkill,
    WorkspacePluginActivation,
)
from apps.plugins.services.runtime import (
    build_workspace_plugin_snapshot,
)
from tests.apps.plugins.factories import (
    RuntimeCatalogue,
    create_runtime_catalogue,
    create_runtime_plugin,
)


@pytest.fixture
def runtime_catalogue(db: None) -> RuntimeCatalogue:
    return create_runtime_catalogue()


def test_snapshot_preserves_selection_order_and_bindings(runtime_catalogue) -> None:
    """Batching must preserve visibility, activation, ordering and OAuth binding."""
    org, foreign, workspace, services = runtime_catalogue
    global_plugin = create_runtime_plugin(workspace, services, 2)
    owned = create_runtime_plugin(workspace, services, 1, org=org)
    create_runtime_plugin(workspace, services, 0, org=foreign)
    for index, field in [(3, "enabled"), (4, "published")]:
        plugin = create_runtime_plugin(workspace, services, index)
        Plugin.objects.filter(pk=plugin.id).update(**{field: False})
    inactive = create_runtime_plugin(workspace, services, 5)
    OrgPluginActivation.objects.filter(plugin=inactive, organization=org).delete()
    OrgPluginActivation.objects.create(plugin=inactive, organization=foreign)
    unselected = create_runtime_plugin(workspace, services, 6)
    WorkspacePluginActivation.objects.filter(plugin=unselected).delete()
    empty = Plugin.objects.create(name="Empty", slug="empty", organization=org)
    OrgPluginActivation.objects.create(plugin=empty, organization=org)
    WorkspacePluginActivation.objects.create(plugin=empty, workspace=workspace)

    snapshot = build_workspace_plugin_snapshot(workspace=workspace, org_id=org.id)

    assert [p.id for p in snapshot.plugins] == [empty.id, owned.id, global_plugin.id]
    assert snapshot.plugins[0].skills == snapshot.plugins[0].mcp_servers == ()
    assert snapshot.plugins[0].requirements == ()
    for plugin in snapshot.plugins[1:]:
        assert plugin.is_global == (plugin.id == global_plugin.id)
        assert [s.name for s in plugin.skills] == ["Alpha", "Zulu", "Middle"]
        assert all(plugin.slug in s.body for s in plugin.skills)
        assert [s.name for s in plugin.mcp_servers] == ["Alpha", "Zulu"]
        oauth, stdio = plugin.mcp_servers
        assert oauth.oauth_service_id == services[1].id
        assert oauth.headers == {"X-Example": plugin.slug}
        assert oauth.auth_type == "oauth"
        assert oauth.url == services[1].oauth_server_url
        assert stdio.oauth_service_id is None
        assert stdio.env == {"TOKEN": "{{credential.api_key}}"}
        assert stdio.args == ("--example",)
        assert stdio.cwd == "/workspace/tools"
        assert stdio.resources.desktop is not None
        assert stdio.resources.desktop.activation == "first_tool"
        assert (stdio.startup_timeout_seconds, stdio.request_timeout_seconds) == (
            45,
            90,
        )
        assert [r.key for r in plugin.requirements] == ["api_key", "oauth"]
        assert [r.service_id for r in plugin.requirements] == [s.id for s in services]
        assert [r.required for r in plugin.requirements] == [True, False]
        assert all(plugin.slug in r.description for r in plugin.requirements)


def test_snapshot_refreshes_edits_and_revoked_activation(runtime_catalogue) -> None:
    """Later calls see edits without changing previously returned snapshots."""
    org, _, workspace, services = runtime_catalogue
    plugin = create_runtime_plugin(workspace, services, 0)
    before = build_workspace_plugin_snapshot(workspace=workspace, org_id=org.id)
    PluginSkill.objects.filter(plugin=plugin).update(body="Changed instructions")
    PluginMcpServer.objects.filter(plugin=plugin).delete()
    PluginCredentialRequirement.objects.filter(plugin=plugin).delete()
    after = build_workspace_plugin_snapshot(workspace=workspace, org_id=org.id)
    assert all(s.body == "Changed instructions" for s in after.plugins[0].skills)
    assert after.plugins[0].mcp_servers == after.plugins[0].requirements == ()
    assert len(before.plugins[0].mcp_servers) == 2
    assert len(before.plugins[0].requirements) == 2
    OrgPluginActivation.objects.filter(plugin=plugin, organization=org).delete()
    assert not build_workspace_plugin_snapshot(
        workspace=workspace, org_id=org.id
    ).plugins


@pytest.mark.parametrize("count", [1, 5, 15, 50])
def test_snapshot_queries_are_bounded(
    runtime_catalogue, count: int, django_assert_num_queries
) -> None:
    """One query per component kind, independent of effective plugin count.

    Plugins, releases, core opt-outs, workspace selection, the three
    component kinds, skill files and setting definitions.
    """
    org, _, workspace, services = runtime_catalogue
    for index in range(count):
        create_runtime_plugin(workspace, services, index)
    with django_assert_num_queries(9):
        snapshot = build_workspace_plugin_snapshot(workspace=workspace, org_id=org.id)
    assert len(snapshot.plugins) == count
