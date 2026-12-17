"""Core plugins run in every workspace unless the organization switches them off."""

from __future__ import annotations

import uuid

import pytest

from apps.organizations.models import Organization
from apps.plugins.bundled import apps as bundled_apps
from apps.plugins.bundled import computer_use
from apps.plugins.models import Plugin
from apps.plugins.services.plugins import PluginService
from apps.plugins.services.runtime import (
    build_workspace_plugin_snapshot,
    workspace_plugin_fingerprint,
)
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from common.exceptions import NotFoundError
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace

pytestmark = pytest.mark.django_db


@pytest.fixture
def workspace() -> Workspace:
    org = Organization.objects.create(name="Core", slug=f"core-{uuid.uuid4().hex[:8]}")
    owner = create_user(email=f"core-{uuid.uuid4().hex[:8]}@example.test")
    runner = Runner.objects.create(organization=org, api_token_hash=uuid.uuid4().hex)
    return create_workspace(runner=runner, created_by=owner)


def slugs(workspace: Workspace) -> list[str]:
    snapshot = build_workspace_plugin_snapshot(
        workspace=workspace, org_id=workspace.organization_id
    )
    return [plugin.slug for plugin in snapshot.plugins]


def test_core_plugins_need_no_release_or_selection(workspace: Workspace):
    assert slugs(workspace) == ["apps", "computer-use"]


def test_switching_a_core_plugin_off_takes_it_out_and_shows_in_the_fingerprint(
    workspace: Workspace,
):
    before = workspace_plugin_fingerprint(workspace_id=workspace.id)

    PluginService().set_core_enabled(
        computer_use.PLUGIN_ID,
        org_id=workspace.organization_id,
        user=workspace.created_by,
        enabled=False,
    )

    assert slugs(workspace) == ["apps"]
    assert workspace_plugin_fingerprint(workspace_id=workspace.id) != before
    other = Organization.objects.create(name="Other", slug="other-core")
    assert {
        item.name: item.enabled for item in PluginService().list_core(org_id=other.id)
    } == {
        "Apps": True,
        "Computer Use": True,
    }


def test_edits_of_core_plugins_reach_running_agents(workspace: Workspace):
    before = workspace_plugin_fingerprint(workspace_id=workspace.id)
    Plugin.objects.get(id=bundled_apps.PLUGIN_ID).save()
    assert workspace_plugin_fingerprint(workspace_id=workspace.id) != before


def test_core_plugins_are_no_choice_in_workspaces(workspace: Workspace):
    service = WorkspacePluginService()
    listed = service.list_workspace_plugins(
        workspace=workspace, org_id=workspace.organization_id
    )

    assert computer_use.PLUGIN_ID not in {item["id"] for item in listed}
    with pytest.raises(NotFoundError):
        service.validate_workspace_plugin_selection(
            plugin_ids=[computer_use.PLUGIN_ID],
            credentials=[],
            owner=workspace.created_by,
            org_id=workspace.organization_id,
        )


def test_only_core_plugins_can_be_switched(workspace: Workspace):
    with pytest.raises(NotFoundError, match="Core capability"):
        PluginService().set_core_enabled(
            uuid.uuid4(),
            org_id=workspace.organization_id,
            user=workspace.created_by,
            enabled=False,
        )
    assert all(
        item.enabled
        for item in PluginService().list_core(org_id=workspace.organization_id)
    )
