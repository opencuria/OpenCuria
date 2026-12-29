"""Persistence of plugin settings and their values in workspaces."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence

from django.utils import timezone

from apps.plugins.models import Plugin, PluginSetting, WorkspacePluginActivation


class PluginSettingRepository:
    """Data access for PluginSetting records."""

    @staticmethod
    def list_for_plugins(plugin_ids: Sequence[uuid.UUID]) -> list[PluginSetting]:
        """Return the settings of *plugin_ids*, by plugin and position."""
        if not plugin_ids:
            return []
        return list(
            PluginSetting.objects.filter(plugin_id__in=list(plugin_ids)).order_by(
                "plugin_id", "position", "key"
            )
        )

    @staticmethod
    def replace_for_plugin(
        plugin: Plugin,
        settings: Sequence[Mapping[str, object]],
        *,
        using: str = "default",
    ) -> None:
        """Make the plugin's settings exactly *settings*, matched by key."""
        rows = PluginSetting.objects.using(using)
        keys = [str(item["key"]) for item in settings]
        rows.filter(plugin=plugin).exclude(key__in=keys).delete()
        for item in settings:
            values = {name: value for name, value in item.items() if name != "key"}
            rows.update_or_create(plugin=plugin, key=item["key"], defaults=values)


class WorkspaceSettingValueRepository:
    """The setting values stored on workspace plugin activations."""

    @staticmethod
    def values_for_workspace(
        workspace_id: uuid.UUID,
    ) -> dict[uuid.UUID, dict[str, str]]:
        """Return the stored values of every enabled plugin, by plugin."""
        return {
            plugin_id: dict(values or {})
            for plugin_id, values in WorkspacePluginActivation.objects.filter(
                workspace_id=workspace_id
            ).values_list("plugin_id", "setting_values")
        }

    @staticmethod
    def set_values(
        workspace_id: uuid.UUID, values: Mapping[uuid.UUID, Mapping[str, str]]
    ) -> None:
        """Store the values of enabled plugins (others are ignored)."""
        for plugin_id, plugin_values in values.items():
            WorkspacePluginActivation.objects.filter(
                workspace_id=workspace_id, plugin_id=plugin_id
            ).update(setting_values=dict(plugin_values), updated_at=timezone.now())
