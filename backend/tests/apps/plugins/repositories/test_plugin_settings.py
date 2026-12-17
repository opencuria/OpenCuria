"""Plugin setting definitions are replaced by key; values live on activations.

Replacing keeps the row of a key that stays, deletes removed keys and
creates new ones. Setting values are stored on the workspace activations of
enabled plugins only: values for a plugin the workspace has not enabled
are ignored.
"""

from __future__ import annotations

import pytest

from apps.plugins.models import Plugin, PluginSetting, WorkspacePluginActivation
from apps.plugins.repositories.plugin_settings import (
    PluginSettingRepository,
    WorkspaceSettingValueRepository,
)
from apps.runners.models.workspaces import Workspace
from tests.apps.runners.factories import create_runner, create_user, create_workspace

pytestmark = pytest.mark.django_db


def _plugin(slug: str) -> Plugin:
    return Plugin.objects.create(name=slug.title(), slug=f"settings-repo-{slug}")


def _setting(key: str, position: int, **fields: object) -> dict[str, object]:
    return {"key": key, "label": key.title(), "position": position, **fields}


@pytest.fixture
def workspace() -> Workspace:
    return create_workspace(runner=create_runner(), created_by=create_user())


def test_replace_for_plugin_matches_settings_by_key() -> None:
    plugin, other = _plugin("wiki"), _plugin("other")
    PluginSettingRepository.replace_for_plugin(other, [_setting("site", 0)])
    PluginSettingRepository.replace_for_plugin(
        plugin, [_setting("site", 0), _setting("region", 1, type="select")]
    )
    kept = PluginSetting.objects.get(plugin=plugin, key="site")

    PluginSettingRepository.replace_for_plugin(
        plugin,
        [
            _setting("token_hint", 0),
            _setting("site", 1, label="Site URL", type="url", required=True),
        ],
    )

    rows = PluginSettingRepository.list_for_plugins([plugin.id])
    assert [(row.key, row.position) for row in rows] == [("token_hint", 0), ("site", 1)]
    site = rows[1]
    assert (site.id, site.label, site.type, site.required) == (
        kept.id,
        "Site URL",
        "url",
        True,
    )
    assert [
        row.key for row in PluginSettingRepository.list_for_plugins([other.id])
    ] == ["site"]
    assert PluginSettingRepository.list_for_plugins([]) == []


def test_values_are_stored_on_enabled_plugins_only(workspace: Workspace) -> None:
    enabled, disabled = _plugin("enabled"), _plugin("disabled")
    activation = WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin=enabled, setting_values={"site": "old"}
    )
    before = activation.updated_at

    WorkspaceSettingValueRepository.set_values(
        workspace.id,
        {enabled.id: {"site": "acme", "region": "eu"}, disabled.id: {"site": "x"}},
    )

    assert WorkspaceSettingValueRepository.values_for_workspace(workspace.id) == {
        enabled.id: {"site": "acme", "region": "eu"}
    }
    activation.refresh_from_db()
    assert activation.updated_at > before
    assert not WorkspacePluginActivation.objects.filter(plugin=disabled).exists()


def test_values_for_workspace_reads_one_workspace(workspace: Workspace) -> None:
    plugin = _plugin("shared")
    other = create_workspace(runner=create_runner(), created_by=create_user())
    WorkspacePluginActivation.objects.create(workspace=workspace, plugin=plugin)
    WorkspacePluginActivation.objects.create(
        workspace=other, plugin=plugin, setting_values={"site": "theirs"}
    )

    assert WorkspaceSettingValueRepository.values_for_workspace(workspace.id) == {
        plugin.id: {}
    }
