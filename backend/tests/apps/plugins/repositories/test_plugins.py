"""Plugin repositories: visibility, component replacement and activations."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    PluginMcpServer,
    PluginSkill,
)
from apps.plugins.repositories.plugins import (
    NewPlugin,
    OrgPluginActivationRepository,
    PluginCredentialRequirementRepository,
    PluginMcpServerRepository,
    PluginRepository,
    PluginSkillRepository,
    WorkspacePluginActivationRepository,
)
from tests.apps.plugins.personal_fixtures import make_caller, make_org, make_workspace

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    Plugin.objects.all().delete()
    org, other_org = make_org(), make_org("Other")
    member, stranger = make_caller(org), make_caller(org)
    plugins = {
        "builtin": Plugin.objects.create(name="B builtin", slug="builtin"),
        "org": Plugin.objects.create(organization=org, name="C org", slug="shared"),
        "foreign": Plugin.objects.create(
            organization=other_org, name="D foreign", slug="shared"
        ),
        "mine": Plugin.objects.create(owner=member.user, name="A mine", slug="mine"),
        "theirs": Plugin.objects.create(
            owner=stranger.user, name="E theirs", slug="mine"
        ),
    }
    return org, member, stranger, plugins


def names(plugins) -> list[str]:
    return [plugin.name for plugin in plugins]


# -- Plugins --------------------------------------------------------------


def test_members_see_shared_plugins_and_only_their_own_personal_ones(world):
    org, member, _, plugins = world
    assert names(PluginRepository.list_visible(org.id, member.user.id)) == [
        "A mine",
        "B builtin",
        "C org",
    ]
    assert names(PluginRepository.list_visible(org.id, None)) == ["B builtin", "C org"]
    visible = PluginRepository.get_visible_by_id
    assert visible(plugins["mine"].id, org.id, member.user.id) == plugins["mine"]
    assert visible(plugins["theirs"].id, org.id, member.user.id) is None
    assert visible(plugins["foreign"].id, org.id, member.user.id) is None
    assert visible(plugins["mine"].id, org.id, None) is None


def test_slug_lookups_stay_in_their_scope(world):
    org, member, stranger, plugins = world
    assert (
        PluginRepository.get_personal_by_slug("mine", member.user.id) == plugins["mine"]
    )
    assert (
        PluginRepository.get_personal_by_slug("mine", stranger.user.id)
        == plugins["theirs"]
    )
    assert PluginRepository.get_personal_by_slug("shared", member.user.id) is None
    assert PluginRepository.get_org_by_slug("shared", org.id) == plugins["org"]
    assert PluginRepository.get_org_by_slug("mine", org.id) is None
    assert PluginRepository.get_by_id(plugins["foreign"].id) == plugins["foreign"]
    assert PluginRepository.get_by_id(uuid.uuid4()) is None


def test_plugins_are_created_updated_and_deleted(world):
    org, member, _, _ = world
    personal = PluginRepository.create(
        NewPlugin(
            name="New",
            slug="new",
            description="d",
            organization_id=None,
            created_by=member.user,
            owner=member.user,
            published=False,
        )
    )
    assert (personal.scope, personal.enabled, personal.published) == (
        "personal",
        True,
        False,
    )
    before = personal.updated_at
    updated = PluginRepository.update(personal, name="Renamed")
    updated.refresh_from_db()
    assert (updated.name, updated.description) == ("Renamed", "d")
    assert updated.updated_at >= before
    shared = PluginRepository.create(
        NewPlugin(
            name="Org",
            slug="org-new",
            description="",
            organization_id=org.id,
            created_by=member.user,
        )
    )
    assert shared.scope == "organization"
    assert PluginRepository.delete(shared.id) == 1
    assert PluginRepository.delete(shared.id) == 0


# -- Skills and servers ---------------------------------------------------


def skill(plugin: Plugin, slug: str, position: int = 0, **fields: Any) -> PluginSkill:
    return PluginSkill.objects.create(
        plugin=plugin,
        name=fields.pop("name", slug),
        slug=slug,
        body="b",
        position=position,
        **fields,
    )


def test_usable_skills_are_personal_or_released_shared_ones(world):
    org, member, _, plugins = world
    for key in plugins:
        skill(plugins[key], f"{key}-skill")
    Plugin.objects.filter(id=plugins["org"].id).update(published=False)
    released = {plugins["builtin"].id, plugins["org"].id, plugins["foreign"].id}
    usable = PluginSkillRepository.list_usable(
        org.id, member.user.id, activated_ids=released
    )
    assert [item.slug for item in usable] == ["mine-skill", "builtin-skill"]
    Plugin.objects.filter(id=plugins["org"].id).update(published=True)
    assert [
        item.slug
        for item in PluginSkillRepository.list_usable(
            org.id, member.user.id, activated_ids=set()
        )
    ] == ["mine-skill"]
    assert [
        item.slug
        for item in PluginSkillRepository.list_usable(
            org.id, member.user.id, activated_ids=released
        )
    ] == ["mine-skill", "builtin-skill", "org-skill"]


def test_skills_are_listed_by_position_then_name(world):
    _, _, _, plugins = world
    plugin = plugins["org"]
    skill(plugin, "zulu", 1)
    skill(plugin, "beta", 0)
    skill(plugin, "alpha", 1)
    assert [item.slug for item in PluginSkillRepository.list_for_plugin(plugin.id)] == [
        "beta",
        "alpha",
        "zulu",
    ]
    other = plugins["builtin"]
    skill(other, "only")
    grouped = PluginSkillRepository.list_for_plugins([plugin.id, other.id])
    assert {item.slug for item in grouped} == {"beta", "alpha", "zulu", "only"}


def test_replacing_skills_keeps_ids_by_id_then_slug(world):
    _, _, _, plugins = world
    plugin = plugins["org"]
    renamed, by_slug, stale = skill(plugin, "a"), skill(plugin, "b"), skill(plugin, "c")
    untouched = skill(plugin, "d")
    stamp = untouched.updated_at
    rows = PluginSkillRepository.replace_for_plugin(
        plugin,
        [
            {
                "id": str(renamed.id),
                "name": "A2",
                "slug": "a2",
                "body": "b",
                "position": 0,
            },
            {
                "id": str(renamed.id),
                "name": "B",
                "slug": "b",
                "body": "new",
                "position": 1,
            },
            {"name": "d", "slug": "d", "body": "b", "position": 0},
            {"name": "E", "slug": "e", "body": "b", "position": 2},
        ],
    )
    by_slug_now = {row.slug: row for row in rows}
    assert set(by_slug_now) == {"a2", "b", "d", "e"}
    assert by_slug_now["a2"].id == renamed.id
    assert (by_slug_now["b"].id, by_slug_now["b"].body) == (by_slug.id, "new")
    assert by_slug_now["d"].id == untouched.id
    assert by_slug_now["d"].updated_at == stamp
    assert not PluginSkill.objects.filter(id=stale.id).exists()


def test_two_entries_never_claim_the_same_row(world):
    _, _, _, plugins = world
    plugin = plugins["org"]
    original = skill(plugin, "a")
    rows = PluginSkillRepository.replace_for_plugin(
        plugin,
        [
            {
                "id": str(original.id),
                "name": "a",
                "slug": "a",
                "body": "b",
                "position": 0,
            },
            {
                "id": str(original.id),
                "name": "copy",
                "slug": "a-copy",
                "body": "b",
                "position": 1,
            },
        ],
    )
    assert len(rows) == 2
    assert {row.id for row in rows} - {original.id}
    # The first entry renames the row; a new entry with its old slug is new.
    rows = PluginSkillRepository.replace_for_plugin(
        plugin,
        [
            {"id": str(original.id), "name": "z", "slug": "z", "body": "b"},
            {"name": "a", "slug": "a", "body": "b"},
        ],
    )
    assert {row.slug: row.id == original.id for row in rows} == {"z": True, "a": False}


def test_servers_are_replaced_and_oauth_bindings_listed(world):
    _, _, _, plugins = world
    plugin = plugins["org"]
    kept = PluginMcpServer.objects.create(
        plugin=plugin, name="Tools", slug="tools", command="t"
    )
    rows = PluginMcpServerRepository.replace_for_plugin(
        plugin,
        [
            {"slug": "tools", "name": "Tools", "command": "t2", "args": ["-y"]},
            {
                "slug": "remote",
                "name": "Remote",
                "transport": "streamable_http",
                "url": "https://mcp.example/mcp",
                "auth_type": "oauth",
                "oauth_requirement_key": "connect",
            },
        ],
    )
    assert {row.slug: row.id == kept.id for row in rows} == {
        "tools": True,
        "remote": False,
    }
    assert [
        row.command
        for row in PluginMcpServerRepository.list_existing(plugin.id)
        if row.slug == "tools"
    ] == ["t2"]
    (oauth,) = PluginMcpServerRepository.list_oauth_for_plugins([plugin.id])
    assert (oauth.oauth_requirement_key, oauth.url) == (
        "connect",
        "https://mcp.example/mcp",
    )
    assert [
        row.name for row in PluginMcpServerRepository.list_for_plugin(plugin.id)
    ] == [
        "Remote",
        "Tools",
    ]


def test_empty_requirement_lists_write_nothing(world):
    _, _, _, plugins = world
    PluginCredentialRequirementRepository.bulk_create_for_plugin(plugins["org"], [])
    assert (
        PluginCredentialRequirementRepository.list_for_plugin(plugins["org"].id).count()
        == 0
    )
    assert (
        PluginCredentialRequirementRepository.delete_for_plugin(plugins["org"].id) == 0
    )


# -- Activations ----------------------------------------------------------


def test_org_activations_toggle_idempotently(world):
    org, member, _, plugins = world
    set_enabled = OrgPluginActivationRepository.set_enabled
    for _ in range(2):
        assert set_enabled(
            org_id=org.id, plugin=plugins["org"], enabled_by=member.user, active=True
        )
    assert OrgPluginActivation.objects.filter(organization=org).count() == 1
    set_enabled(org_id=org.id, plugin=plugins["builtin"], enabled_by=None, active=True)
    enabled = OrgPluginActivationRepository.enabled_plugin_ids
    assert enabled(org.id) == {plugins["org"].id, plugins["builtin"].id}
    assert enabled(org.id, plugin_ids=[plugins["builtin"].id]) == {
        plugins["builtin"].id
    }
    assert enabled(org.id, plugin_ids=[]) == set()
    assert not set_enabled(
        org_id=org.id, plugin=plugins["org"], enabled_by=None, active=False
    )
    assert enabled(org.id) == {plugins["builtin"].id}


def test_workspace_selections_are_replaced_and_grouped(world):
    _, member, _, plugins = world
    workspace, other = make_workspace(member), make_workspace(member)
    repository = WorkspacePluginActivationRepository
    repository.replace_for_workspace(
        workspace.id, [plugins["org"].id, plugins["mine"].id], enabled_by=member.user
    )
    repository.replace_for_workspace(other.id, [plugins["builtin"].id], enabled_by=None)
    assert repository.enabled_plugin_ids(workspace.id) == {
        plugins["org"].id,
        plugins["mine"].id,
    }
    grouped = repository.list_plugin_ids_many([workspace.id, other.id])
    assert grouped[other.id] == [plugins["builtin"].id]
    assert set(grouped[workspace.id]) == {plugins["org"].id, plugins["mine"].id}
    assert repository.list_plugin_ids_many([]) == {}
    repository.replace_for_workspace(workspace.id, [], enabled_by=None)
    assert repository.list_plugin_ids(workspace.id) == []


def test_selection_fingerprints_change_with_edits_and_releases(world):
    org, member, _, plugins = world
    workspace = make_workspace(member)
    repository = WorkspacePluginActivationRepository
    empty = repository.selection_fingerprint(workspace.id)
    assert empty == ""
    repository.replace_for_workspace(workspace.id, [plugins["org"].id], enabled_by=None)
    selected = repository.selection_fingerprint(workspace.id)
    assert selected.startswith(f"{plugins['org'].id}@")
    OrgPluginActivationRepository.set_enabled(
        org_id=org.id, plugin=plugins["org"], enabled_by=None, active=True
    )
    released = repository.selection_fingerprint(workspace.id)
    assert f"{org.id}:{plugins['org'].id}" in released.split("|")
    # Setting values change what a selected plugin offers.
    assert released.split("|")[-1].startswith(f"values:{plugins['org'].id}@")
    PluginRepository.update(Plugin.objects.get(id=plugins["org"].id), name="Edited")
    assert repository.selection_fingerprint(workspace.id) not in {selected, released}
