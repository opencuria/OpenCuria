"""Personal and organization plugin scopes, their permissions and their workspaces.

Covers plugin scopes and their permissions over REST and the service and the
workspace availability of personal plugins.
"""

from __future__ import annotations

import uuid

import pytest
from django.test import Client

from apps.credentials.models import (
    CredentialService,
    OrgCredentialServiceActivation,
)
from apps.credentials.services.credentials import CredentialSvc
from apps.organizations.models import MembershipRole
from apps.plugins.models import (
    OrgPluginActivation,
    Plugin,
    WorkspacePluginActivation,
)
from apps.plugins.services import runtime as plugin_runtime
from apps.plugins.services.plugins import (
    PluginChanges,
    PluginComponents,
    PluginEditor,
    PluginPermissionError,
    PluginService,
)
from apps.plugins.services.skill_documents import SkillPackage
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.services.workspace_configuration import (
    WorkspaceChanges,
    WorkspaceConfigurationService,
)
from common.exceptions import ConflictError, NotFoundError
from tests.apps.plugins.personal_fixtures import (
    PLUGINS,
    create_plugin,
    make_caller,
    make_org,
    make_workspace,
    plugin_body,
)

# ---------------------------------------------------------------------------
# Scopes and permissions
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_member_manages_own_personal_plugin_via_rest(client: Client):
    member = make_caller(make_org())

    created = member.post(client, PLUGINS, plugin_body())
    assert created.status_code == 201, created.content[:500]
    plugin = created.json()
    assert plugin["scope"] == "personal"
    assert plugin["organization_id"] is None
    assert plugin["is_global"] is False
    assert (plugin["available"], plugin["editable"]) == (True, True)
    assert plugin["org_enabled"] is False
    assert plugin["skills"][0]["description"] == "Guide"
    assert Plugin.objects.get(id=plugin["id"]).owner_id == member.user.id
    skill_id = plugin["skills"][0]["id"]
    path = f"{PLUGINS}{plugin['id']}/"

    renamed = member.patch(
        client,
        path,
        {
            "name": "Acme v2",
            "skills": [{"id": skill_id, "name": "Handbook", "body": "Read it."}],
        },
    )
    assert renamed.status_code == 200, renamed.content[:500]
    assert renamed.json()["name"] == "Acme v2"
    skill = renamed.json()["skills"][0]
    assert (skill["id"], skill["name"], skill["slug"]) == (
        skill_id,
        "Handbook",
        "handbook",
    )

    listed = {row["id"]: row for row in member.get(client, PLUGINS).json()}
    # Owners see their personal plugins in full.
    assert listed[plugin["id"]]["mcp_servers"][0]["command"] == "npx"

    assert member.delete(client, path).status_code == 204
    assert not Plugin.objects.filter(id=plugin["id"]).exists()


@pytest.mark.django_db
def test_personal_plugin_is_private_to_its_owner(client: Client):
    org = make_org()
    owner = make_caller(org)
    plugin = owner.post(client, PLUGINS, plugin_body()).json()
    path = f"{PLUGINS}{plugin['id']}/"

    for other in (make_caller(org), make_caller(org, role=MembershipRole.ADMIN)):
        listed = other.get(client, PLUGINS).json()
        assert plugin["id"] not in {row["id"] for row in listed}
        assert other.patch(client, path, {"name": "Taken"}).status_code == 404
        assert other.delete(client, path).status_code == 404
        skills = other.get(client, "/api/v1/skills/").json()
        assert plugin["skills"][0]["id"] not in {row["id"] for row in skills}
    assert Plugin.objects.get(id=plugin["id"]).name == "Acme"

    # Personal plugins follow their owner into every organization.
    elsewhere = make_caller(make_org("Second"), user=owner.user)
    assert plugin["id"] in {row["id"] for row in elsewhere.get(client, PLUGINS).json()}


@pytest.mark.django_db
def test_admin_cannot_change_another_users_personal_plugin():
    org = make_org()
    owner = make_caller(org)
    admin = make_caller(org, role=MembershipRole.ADMIN)
    plugin = create_plugin(owner.user, org)
    service = PluginService()
    model = Plugin.objects.get(id=plugin["id"])

    assert service.can_edit(model, user_id=admin.user.id, admin=True) is False
    assert service.can_edit(model, user_id=owner.user.id, admin=False) is True
    with pytest.raises(NotFoundError):
        service.update_plugin(
            plugin["id"],
            PluginEditor(org.id, admin.user, admin=True),
            PluginChanges(name="Mine"),
        )
    with pytest.raises(NotFoundError):
        service.delete_plugin(plugin["id"], org_id=org.id, user=admin.user, admin=True)
    assert Plugin.objects.get(id=plugin["id"]).name == "Personal"


@pytest.mark.django_db
def test_members_cannot_create_or_change_organization_plugins(client: Client):
    org = make_org()
    member = make_caller(org)
    admin = make_caller(org, role=MembershipRole.ADMIN)

    denied = member.post(client, PLUGINS, plugin_body(scope="organization"))
    assert denied.status_code == 403
    assert denied.json()["code"] == "forbidden"
    assert not Plugin.objects.filter(organization=org).exists()
    with pytest.raises(PluginPermissionError):
        create_plugin(member.user, org, scope="organization", admin=False)
    with pytest.raises(ValueError, match="scope"):
        create_plugin(admin.user, org, scope="global", admin=True)

    shared = admin.post(
        client, PLUGINS, plugin_body("Team", scope="organization")
    ).json()
    assert (shared["scope"], shared["editable"]) == ("organization", True)
    path = f"{PLUGINS}{shared['id']}/"
    activation = admin.post(client, f"{path}activation/", {"active": True})
    assert activation.status_code == 200

    seen = next(
        row for row in member.get(client, PLUGINS).json() if row["id"] == shared["id"]
    )
    # Members use released plugins without seeing their server configuration.
    assert seen["editable"] is False
    assert seen["mcp_servers"][0]["command"] == ""
    for response in (
        member.patch(client, path, {"name": "Mine"}),
        member.delete(client, path),
    ):
        assert response.status_code == 403
        assert response.json()["code"] == "forbidden"
    member_release = member.post(client, f"{path}activation/", {"active": False})
    assert member_release.status_code == 403
    assert Plugin.objects.get(id=shared["id"]).name == "Team"


@pytest.mark.django_db
def test_personal_plugins_cannot_be_released_for_the_organization(client: Client):
    admin = make_caller(make_org(), role=MembershipRole.ADMIN)
    plugin = admin.post(client, PLUGINS, plugin_body()).json()

    response = admin.post(
        client, f"{PLUGINS}{plugin['id']}/activation/", {"active": True}
    )

    assert response.status_code == 409
    assert response.json()["code"] == "personal_plugin"
    assert not OrgPluginActivation.objects.filter(plugin_id=plugin["id"]).exists()
    with pytest.raises(ConflictError) as error:
        PluginService().set_org_activation(
            plugin["id"], org_id=admin.org.id, user=admin.user, active=False
        )
    assert error.value.code == "personal_plugin"


# ---------------------------------------------------------------------------
# Workspaces and runtime
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_personal_plugin_runs_in_owner_workspace_without_release(client: Client):
    org = make_org()
    owner = make_caller(org)
    plugin = owner.post(
        client,
        PLUGINS,
        plugin_body(
            skills=[
                {
                    "name": "Guide",
                    "description": 'Use for "Acme" API calls.',
                    "body": "# Guide\n\nUse the v2 API.",
                }
            ]
        ),
    ).json()
    workspace = make_workspace(owner)

    enabled = owner.patch(
        client, f"/api/v1/workspaces/{workspace.id}/", {"plugin_ids": [plugin["id"]]}
    )

    assert enabled.status_code == 200, enabled.content[:500]
    assert enabled.json()["plugin_ids"] == [plugin["id"]]
    rows = WorkspacePluginService().list_workspace_plugins(
        workspace=workspace, org_id=org.id
    )
    row = next(row for row in rows if str(row["id"]) == plugin["id"])
    assert (row["scope"], row["workspace_enabled"], row["ready"]) == (
        "personal",
        True,
        True,
    )
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=workspace, org_id=org.id
    )
    assert [(str(p.id), p.scope) for p in snapshot.plugins] == [
        (plugin["id"], "personal")
    ]
    assert snapshot.plugin_skills == [
        SkillPackage(
            "---\n"
            "name: guide\n"
            'description: "Use for \\"Acme\\" API calls."\n'
            "---\n\n"
            "# Guide\n\nUse the v2 API.\n"
        )
    ]
    assert [entry.identifier for entry in snapshot.skill_entries] == ["guide"]


@pytest.mark.django_db
def test_personal_plugin_is_not_available_in_other_users_workspaces(client: Client):
    org = make_org()
    owner = make_caller(org)
    other = make_caller(org)
    plugin = owner.post(client, PLUGINS, plugin_body()).json()
    workspace = make_workspace(other)

    response = other.patch(
        client, f"/api/v1/workspaces/{workspace.id}/", {"plugin_ids": [plugin["id"]]}
    )

    assert response.status_code == 404, response.content[:500]
    assert not WorkspacePluginActivation.objects.filter(workspace=workspace).exists()
    # A stale or forged selection row stays ineffective.
    WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin_id=plugin["id"]
    )
    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=workspace, org_id=org.id
    )
    assert snapshot.plugins == ()
    rows = WorkspacePluginService().list_workspace_plugins(
        workspace=workspace, org_id=org.id
    )
    assert plugin["id"] not in {str(row["id"]) for row in rows}


@pytest.mark.django_db
def test_personal_plugin_credentials_guard_uses_the_workspace_owner():
    org = make_org()
    owner = make_caller(org)
    service = CredentialService.objects.create(
        name="Acme token",
        slug=f"acme-{uuid.uuid4().hex[:6]}",
        organization=org,
        credential_type="env",
        env_var_name="ACME_TOKEN",
    )
    OrgCredentialServiceActivation.objects.create(
        organization=org, credential_service=service
    )
    plugin = create_plugin(
        owner.user,
        org,
        mcp_servers=[
            {
                "name": "Tools",
                "command": "npx",
                "env": {"TOKEN": "{{credential.token}}"},
            }
        ],
        credential_requirements=[{"key": "token", "service_id": str(service.id)}],
    )
    credential = CredentialSvc().create_personal_credential(
        service_id=service.id,
        name="Mine",
        value="personal-secret",
        user=owner.user,
        org_id=org.id,
    )
    workspace = make_workspace(owner)
    WorkspaceConfigurationService().update(
        workspace.id,
        WorkspaceChanges(credentials=[credential], plugin_ids=[plugin["id"]]),
        user=owner.user,
        organization_id=org.id,
    )

    plugins = WorkspacePluginService()
    gaps = plugins.credential_removal_gaps(
        credential, workspace_id=workspace.id, org_id=org.id, owner_id=owner.user.id
    )
    assert [(gap["plugin_id"], gap["key"]) for gap in gaps] == [
        (str(plugin["id"]), "token")
    ]
    # Without the owner, personal plugins are not effective anywhere.
    assert (
        plugins.credential_removal_gaps(
            credential, workspace_id=workspace.id, org_id=org.id
        )
        == []
    )
    with pytest.raises(ConflictError) as error:
        CredentialSvc().delete_credential(
            credential.id, org_id=org.id, user=owner.user, is_admin=False
        )
    assert error.value.code == "plugin_credentials_in_use"


@pytest.mark.django_db
def test_workspace_fingerprint_changes_when_a_personal_plugin_changes():
    org = make_org()
    owner = make_caller(org)
    plugin = create_plugin(owner.user, org, skills=[{"name": "Guide", "body": "One."}])
    workspace = make_workspace(owner)
    WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin_id=plugin["id"]
    )
    before = plugin_runtime.workspace_plugin_fingerprint(workspace_id=workspace.id)

    PluginService().update_plugin(
        plugin["id"],
        PluginEditor(org.id, owner.user),
        PluginChanges(),
        PluginComponents(skills=[{"name": "Guide", "body": "Two."}]),
    )

    after = plugin_runtime.workspace_plugin_fingerprint(workspace_id=workspace.id)
    assert before
    assert after != before


@pytest.mark.django_db
def test_personal_plugin_never_inherits_builtin_guest_overrides():
    org = make_org()
    owner = make_caller(org)
    plugin = create_plugin(
        owner.user,
        org,
        name="Playwright",
        slug="playwright",
        mcp_servers=[{"name": "Playwright", "slug": "playwright", "command": "npx"}],
    )
    workspace = make_workspace(owner)
    WorkspacePluginActivation.objects.create(
        workspace=workspace, plugin_id=plugin["id"]
    )

    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=workspace, org_id=org.id
    )

    assert snapshot.plugins[0].mcp_servers[0].guest_overrides == {}


@pytest.mark.django_db
def test_skill_identifiers_are_prefixed_when_slugs_collide():
    org = make_org()
    owner = make_caller(org)
    personal = create_plugin(
        owner.user, org, name="Mine", skills=[{"name": "Review", "body": "Mine."}]
    )
    shared = create_plugin(
        owner.user,
        org,
        name="Team",
        scope="organization",
        admin=True,
        skills=[{"name": "Review", "body": "Team."}],
    )
    OrgPluginActivation.objects.create(organization=org, plugin_id=shared["id"])
    workspace = make_workspace(owner)
    for plugin in (personal, shared):
        WorkspacePluginActivation.objects.create(
            workspace=workspace, plugin_id=plugin["id"]
        )

    snapshot = plugin_runtime.build_workspace_plugin_snapshot(
        workspace=workspace, org_id=org.id
    )

    assert sorted(entry.identifier for entry in snapshot.skill_entries) == [
        "mine-review",
        "team-review",
    ]


@pytest.mark.django_db
def test_members_cannot_probe_unreleased_organization_plugins(client: Client):
    """A plugin hidden from the member list answers 404 to edits, not 403."""
    org = make_org()
    admin = make_caller(org, role=MembershipRole.ADMIN)
    member = make_caller(org)
    hidden = create_plugin(admin.user, org, scope="organization", admin=True)
    path = f"/api/v1/plugins/{hidden['id']}/"
    assert member.patch(client, path, {"name": "Mine"}).status_code == 404
    assert member.delete(client, path).status_code == 404
    PluginService().set_org_activation(
        hidden["id"], org_id=org.id, user=admin.user, active=True
    )
    # Released: visible, but still not the member's to change.
    assert member.patch(client, path, {"name": "Mine"}).status_code == 403
