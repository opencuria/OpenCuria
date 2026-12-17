"""Effective plugins of a workspace, its system and the organization check."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from apps.credentials.domain import WorkspaceScope
from apps.plugins.models import (
    OrgPluginActivation,
    OrgPluginOptOut,
    Plugin,
    WorkspacePluginActivation,
)
from apps.plugins.services.effective import (
    PluginCredentialConfigError,
    WorkspaceSystem,
    effective_plugins,
    verify_workspace_org,
)
from apps.runners.models.workspaces import Workspace
from tests.apps.plugins.personal_fixtures import make_caller, make_org, make_workspace


def _plugin(name: str, **fields: object) -> Plugin:
    return Plugin.objects.create(
        name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}", **fields
    )


def _enable(workspace: Workspace, *plugins: Plugin) -> None:
    for plugin in plugins:
        WorkspacePluginActivation.objects.create(workspace=workspace, plugin=plugin)


def _release(workspace: Workspace, *plugins: Plugin) -> None:
    for plugin in plugins:
        OrgPluginActivation.objects.create(
            organization_id=workspace.organization_id, plugin=plugin
        )


@pytest.mark.django_db
def test_the_workspace_scope_must_belong_to_the_organization():
    org = make_org()
    workspace = make_workspace(make_caller(org))

    scope = verify_workspace_org(workspace, org.id)

    assert (scope.id, scope.organization_id) == (workspace.id, org.id)
    assert scope.owner_id == workspace.created_by_id
    with pytest.raises(PluginCredentialConfigError, match="organization mismatch"):
        verify_workspace_org(workspace, make_org("Other").id)
    with pytest.raises(PluginCredentialConfigError):
        verify_workspace_org(object(), org.id)
    without_org = SimpleNamespace(id=uuid.uuid4(), created_by_id=1)
    with pytest.raises(PluginCredentialConfigError):
        verify_workspace_org(without_org, org.id)


@pytest.mark.django_db
def test_the_system_of_a_workspace_is_its_guest_and_image():
    workspace = make_workspace(make_caller(make_org()))

    system = WorkspaceSystem.of(workspace)

    assert system == WorkspaceSystem(
        guest_os="linux", image_id=str(workspace.base_image_instance_id)
    )
    windows = SimpleNamespace(guest_os="windows", base_image_instance_id=7)
    assert WorkspaceSystem.of(windows) == WorkspaceSystem("windows", "7")
    # Without a known OS or image a workspace reads as Linux without an image.
    assert WorkspaceSystem.of(object()) == WorkspaceSystem("linux", "")


@pytest.mark.django_db
def test_effective_plugins_need_a_release_and_a_workspace_opt_in():
    org = make_org()
    owner = make_caller(org)
    workspace = make_workspace(owner)
    scope = WorkspaceScope.of(workspace)
    assert scope is not None
    core = _plugin("Core", origin="core")
    switched_off = _plugin("Off", origin="core")
    OrgPluginOptOut.objects.create(organization=org, plugin=switched_off)
    released = _plugin("Released")
    unreleased = _plugin("Unreleased")
    not_enabled = _plugin("Idle")
    unpublished = _plugin("Draft", published=False)
    mine = _plugin("Mine", owner=owner.user)
    theirs = _plugin("Theirs", owner=make_caller(org).user)
    team = _plugin("Team", organization=org)
    _enable(workspace, released, unreleased, unpublished, mine, theirs, team)
    _release(workspace, released, not_enabled, unpublished, team)
    created = {
        p.id: p.name
        for p in (
            core,
            switched_off,
            released,
            unreleased,
            not_enabled,
            unpublished,
            mine,
            theirs,
            team,
        )
    }

    effective = effective_plugins(scope, org.id)

    assert sorted(created[p.id] for p in effective if p.id in created) == [
        "Core",
        "Mine",
        "Released",
        "Team",
    ]


@pytest.mark.django_db
def test_a_workspace_without_visible_plugins_has_none():
    org = make_org()
    workspace = make_workspace(make_caller(org))
    scope = WorkspaceScope.of(workspace)
    assert scope is not None
    Plugin.objects.all().delete()

    assert effective_plugins(scope, org.id) == []
