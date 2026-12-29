"""The setting values of a workspace's enabled plugins, read and stored.

Only plugins enabled in the workspace that declare settings are listed,
with resolved values (defaults filled in) and the labels of required
settings still missing. Storing validates the values against the plugin's
definitions and refuses plugins the workspace has not enabled, including
plugins enabled in another workspace.
"""

from __future__ import annotations

import pytest

from apps.plugins.models import Plugin, PluginSetting, WorkspacePluginActivation
from apps.plugins.services.setting_values import SettingValueError
from apps.plugins.services.workspace_settings import WorkspaceSettingsService
from apps.runners.models.workspaces import Workspace
from common.exceptions import NotFoundError
from tests.apps.runners.factories import create_runner, create_user, create_workspace

pytestmark = pytest.mark.django_db


def _workspace() -> Workspace:
    return create_workspace(runner=create_runner(), created_by=create_user())


def _plugin(name: str, *settings: tuple[str, str, bool, str]) -> Plugin:
    plugin = Plugin.objects.create(name=name, slug=f"ws-settings-{name.lower()}")
    for position, (key, kind, required, default) in enumerate(settings):
        PluginSetting.objects.create(
            plugin=plugin,
            key=key,
            label=key.title(),
            type=kind,
            required=required,
            default=default,
            options=["eu", "us"] if kind == "select" else [],
            position=position,
        )
    return plugin


def _enable(
    workspace: Workspace, plugin: Plugin, values: dict[str, str] | None = None
) -> WorkspacePluginActivation:
    return WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin=plugin, setting_values=values or {}
    )


@pytest.fixture
def workspace() -> Workspace:
    return _workspace()


@pytest.fixture
def wiki() -> Plugin:
    return _plugin(
        "Wiki",
        ("site", "url", True, ""),
        ("region", "select", False, "eu"),
        ("verbose", "boolean", False, "false"),
    )


def test_list_shows_enabled_plugins_with_settings(
    workspace: Workspace, wiki: Plugin
) -> None:
    tracker = _plugin("tracker", ("project", "text", True, "main"))
    plain = _plugin("Plain")
    disabled = _plugin("Disabled", ("token_hint", "text", False, ""))
    _enable(workspace, wiki, {"region": "us", "gone": "x"})
    _enable(workspace, tracker)
    _enable(workspace, plain)
    _enable(_workspace(), disabled)

    items = WorkspaceSettingsService().list(workspace.id)

    assert [item["plugin_name"] for item in items] == ["tracker", "Wiki"]
    tracker_item, wiki_item = items
    assert (tracker_item["values"], tracker_item["missing"]) == (
        {"project": "main"},
        [],
    )
    assert wiki_item["plugin_id"] == wiki.id
    assert wiki_item["values"] == {"site": "", "region": "us", "verbose": "false"}
    assert wiki_item["missing"] == ["Site"]
    assert [setting["key"] for setting in wiki_item["settings"]] == [
        "site",
        "region",
        "verbose",
    ]
    assert wiki_item["settings"][1]["options"] == ["eu", "us"]


def test_update_stores_cleaned_values(workspace: Workspace, wiki: Plugin) -> None:
    activation = _enable(workspace, wiki, {"region": "us"})

    item = WorkspaceSettingsService().update(
        workspace.id,
        wiki.id,
        {"site": " https://wiki.test ", "region": "", "verbose": "yes"},
    )

    activation.refresh_from_db()
    assert activation.setting_values == {"site": "https://wiki.test", "verbose": "true"}
    assert item["values"] == {
        "site": "https://wiki.test",
        "region": "eu",
        "verbose": "true",
    }
    assert item["missing"] == []


def test_update_refuses_plugins_the_workspace_has_not_enabled(
    workspace: Workspace, wiki: Plugin
) -> None:
    elsewhere = _enable(_workspace(), wiki, {"site": "https://theirs.test"})

    with pytest.raises(NotFoundError):
        WorkspaceSettingsService().update(
            workspace.id, wiki.id, {"site": "https://mine.test"}
        )
    elsewhere.refresh_from_db()
    assert elsewhere.setting_values == {"site": "https://theirs.test"}
    assert not WorkspacePluginActivation.objects.filter(workspace=workspace).exists()


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"site": "http://wiki.test"}, "must be an HTTPS URL"),
        ({"site": "https://wiki.test", "region": "ap"}, "one of the options"),
        ({"site": "https://wiki.test", "token": "x"}, "Unknown setting: token"),
        ({"region": "us"}, "Missing setting: Site"),
    ],
)
def test_update_refuses_invalid_values(
    workspace: Workspace, wiki: Plugin, values: dict[str, object], message: str
) -> None:
    activation = _enable(workspace, wiki, {"site": "https://old.test"})

    with pytest.raises(SettingValueError, match=message):
        WorkspaceSettingsService().update(workspace.id, wiki.id, values)
    activation.refresh_from_db()
    assert activation.setting_values == {"site": "https://old.test"}
