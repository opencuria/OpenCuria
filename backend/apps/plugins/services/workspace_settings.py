"""The values of plugin settings in a workspace, as its owner gives them."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import TypedDict

from apps.plugins.repositories.plugin_settings import (
    PluginSettingRepository,
    WorkspaceSettingValueRepository,
)
from apps.plugins.repositories.plugins import PluginRepository
from apps.plugins.schemas import SettingPayload
from apps.plugins.services.serialization import (
    LoadedComponents,
    setting_payload,
    setting_specs,
)
from apps.plugins.services.setting_values import (
    missing_values,
    resolve_values,
    validate_values,
)
from common.exceptions import NotFoundError


class WorkspacePluginSettings(TypedDict):
    """An enabled plugin's settings and their values in one workspace."""

    plugin_id: uuid.UUID
    plugin_name: str
    settings: list[SettingPayload]
    values: dict[str, str]
    missing: list[str]


class WorkspaceSettingsService:
    """Read and store the setting values of a workspace's enabled plugins."""

    def list(self, workspace_id: uuid.UUID) -> list[WorkspacePluginSettings]:
        """Return every enabled plugin that has settings, with its values."""
        stored = WorkspaceSettingValueRepository.values_for_workspace(workspace_id)
        loaded: dict[uuid.UUID, LoadedComponents] = {}
        for setting in PluginSettingRepository.list_for_plugins(list(stored)):
            loaded.setdefault(setting.plugin_id, LoadedComponents()).settings.append(
                setting
            )
        names = {
            plugin.id: plugin.name
            for plugin in PluginRepository.list_by_ids(list(loaded))
        }
        result: list[WorkspacePluginSettings] = []
        for plugin_id, components in loaded.items():
            specs = setting_specs(components)
            result.append(
                WorkspacePluginSettings(
                    plugin_id=plugin_id,
                    plugin_name=names.get(plugin_id, ""),
                    settings=[
                        setting_payload(setting) for setting in components.settings
                    ],
                    values=resolve_values(specs, stored.get(plugin_id)),
                    missing=missing_values(specs, stored.get(plugin_id)),
                )
            )
        return sorted(result, key=lambda item: item["plugin_name"].lower())

    def update(
        self,
        workspace_id: uuid.UUID,
        plugin_id: uuid.UUID,
        values: Mapping[str, object],
    ) -> WorkspacePluginSettings:
        """Validate and store the values of one enabled plugin.

        Raises:
            NotFoundError: When the plugin is not enabled in the workspace.
            ValueError: For unknown settings, wrong types or missing values.
        """
        stored = WorkspaceSettingValueRepository.values_for_workspace(workspace_id)
        if plugin_id not in stored:
            raise NotFoundError("Plugin", str(plugin_id))
        components = LoadedComponents(
            settings=PluginSettingRepository.list_for_plugins([plugin_id])
        )
        cleaned = validate_values(setting_specs(components), values)
        WorkspaceSettingValueRepository.set_values(workspace_id, {plugin_id: cleaned})
        return next(
            item for item in self.list(workspace_id) if item["plugin_id"] == plugin_id
        )
