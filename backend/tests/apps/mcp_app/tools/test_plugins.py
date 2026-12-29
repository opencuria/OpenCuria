"""Plugin management tools."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace

import pytest
from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.credentials.models import CredentialService
from apps.mcp_app.tools import plugins as plugins_tools
from apps.mcp_app.tools import workspaces as workspaces_tools
from apps.organizations.models import Membership, MembershipRole
from apps.plugins.models import OrgPluginActivation, Plugin
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.accounts.factories import create_user
from tests.apps.mcp_app.conftest import (
    fails,
    ok,
    principal_of,
    public_fails,
    public_ok,
    tools_of,
)
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db(transaction=True)

# The workspace detail shows what plugin_set_active enabled.
served = tools_of(plugins_tools, workspaces_tools)


def _token_service(world):
    return CredentialService.objects.create(
        organization=world.org,
        name="Acme token",
        slug=f"acme-token-{uuid.uuid4().hex[:6]}",
        credential_type="env",
        env_var_name="ACME_TOKEN",
    )


async def test_admin_creates_releases_and_edits_an_organization_plugin(world):
    await sync_to_async(_token_service)(world)
    admin = world.ctx(role="admin")

    created = await ok(
        admin,
        "plugin_create",
        name="Acme tools",
        scope="organization",
        description="Acme API helpers.",
        skills=[{"name": "Acme usage", "body": "Prefer the v2 API."}],
        mcp_servers=[
            {
                "name": "Acme",
                "transport": "streamable_http",
                "url": "https://mcp.acme.test/mcp",
                "headers": {"Authorization": "Bearer {{credential.ACME_TOKEN}}"},
            }
        ],
        credential_requirements=[{"key": "ACME_TOKEN", "service": "Acme token"}],
        enable=False,
    )

    assert created["scope"] == "organization"
    assert created["active_in_organization"] is True  # auto-released
    assert created["editable"] is True
    assert "workspace" not in created
    assert created["credential_requirements"][0]["service"] == "Acme token"
    assert created["mcp_servers"][0]["headers"] == {
        "Authorization": "Bearer {{credential.ACME_TOKEN}}"
    }
    skill_id = created["skills"][0]["skill_id"]

    catalog = await ok(world.ctx(), "plugin_list", query="acme")
    assert catalog["plugins"][0]["required_credentials"] == ["Acme token"]
    assert catalog["plugins"][0]["scope"] == "organization"
    assert catalog["plugins"][0]["enabled_here"] is False
    assert "editable" not in catalog["plugins"][0]

    updated = await ok(
        admin,
        "plugin_update",
        plugin="acme-tools",
        skills=[{"name": "Acme usage", "body": "Use v3."}],
    )
    # The skill keeps its ID (and thereby chat selections) across edits.
    assert updated["skills"] == [
        {
            "skill_id": skill_id,
            "name": "Acme usage",
            "description": "Use v3.",
            "body": "Use v3.",
        }
    ]
    assert len(updated["mcp_servers"]) == 1  # untouched lists stay

    # Members cannot change or delete organization plugins.
    for tool, extra in (("plugin_update", {"name": "Mine"}), ("plugin_delete", {})):
        error = await fails(world.ctx(), tool, plugin="Acme tools", **extra)
        assert "Create a personal plugin instead" in error
    assert (await ok(admin, "plugin_delete", plugin="Acme tools"))["deleted"] is True


async def test_builtin_plugins_are_read_only(world):
    def released_builtin() -> None:
        plugin = Plugin.objects.create(
            name="Browser", slug=f"browser-{uuid.uuid4().hex[:6]}", description="Global"
        )
        OrgPluginActivation.objects.create(organization=world.org, plugin=plugin)

    await sync_to_async(released_builtin)()

    for role in ("admin", "member"):
        error = await fails(
            world.ctx(role=role), "plugin_update", plugin="Browser", name="Mine"
        )
        assert "integration OpenCuria ships" in error
    admin_error = await fails(
        world.ctx(role="admin"), "plugin_delete", plugin="Browser"
    )
    assert "integration OpenCuria ships" in admin_error


async def test_member_creates_a_personal_plugin_enabled_in_the_workspace(world):
    ctx = world.ctx()

    created = await ok(
        ctx,
        "plugin_create",
        name="Acme",
        skills=[{"name": "Acme usage", "body": "Prefer the v2 API."}],
        mcp_servers=[
            {
                "name": "Acme",
                "command": "npx -y @acme/mcp --flag 'a b'",
                "secrets": {"ACME_API_KEY": "sk-member-secret"},
            }
        ],
    )

    assert created["scope"] == "personal"
    assert created["editable"] is True
    assert "active_in_organization" not in created
    server = created["mcp_servers"][0]
    assert server["command"] == "npx -y @acme/mcp --flag 'a b'"
    assert server["secrets"] == {"ACME_API_KEY": "credential 'Acme: ACME_API_KEY'"}
    assert "env" not in server
    assert "sk-member-secret" not in json.dumps(created)
    assert created["workspace"]["enabled"] is True
    assert created["workspace"]["current_workspace"] is True
    assert created["workspace"]["note"]

    def stored() -> tuple[
        int | None, uuid.UUID | None, list[uuid.UUID], str, list[str]
    ]:
        plugin = Plugin.objects.get(id=created["plugin_id"])
        mcp = plugin.mcp_servers.get()
        return (
            plugin.owner_id,
            plugin.organization_id,
            list(
                world.workspace.plugin_activations.values_list("plugin_id", flat=True)
            ),
            mcp.command,
            mcp.args,
        )

    owner_id, org_id, enabled, command, args = await sync_to_async(stored)()
    assert (owner_id, org_id) == (world.user.id, None)
    assert [str(value) for value in enabled] == [created["plugin_id"]]
    assert (command, args) == ("npx", ["-y", "@acme/mcp", "--flag", "a b"])

    listed = await ok(ctx, "plugin_list", query="acme")
    assert listed["plugins"][0]["scope"] == "personal"
    assert listed["plugins"][0]["enabled_here"] is True

    # Updating with the same server name keeps the saved secret (null).
    updated = await ok(
        ctx,
        "plugin_update",
        plugin="Acme",
        mcp_servers=[
            {
                "name": "Acme",
                "command": "npx -y @acme/mcp@2",
                "secrets": {"ACME_API_KEY": None},
            }
        ],
    )
    assert updated["mcp_servers"][0]["secrets"] == server["secrets"]
    assert updated["mcp_servers"][0]["command"] == "npx -y @acme/mcp@2"

    def secret() -> tuple[str, str, int]:
        from apps.credentials.models import Credential
        from common.utils import decrypt_value

        requirement = (
            Plugin.objects.get(id=created["plugin_id"])
            .credential_requirements.select_related("credential")
            .get()
        )
        assert requirement.credential is not None
        return (
            requirement.credential.name,
            decrypt_value(requirement.credential.encrypted_value),
            Credential.objects.filter(created_by=world.user).count(),
        )

    assert await sync_to_async(secret)() == (
        "Acme: ACME_API_KEY",
        "sk-member-secret",
        1,
    )

    # A new value is stored as a new credential (existing values never change);
    # a credential can be named instead.
    await ok(
        ctx,
        "plugin_update",
        plugin="Acme",
        mcp_servers=[
            {
                "name": "Acme",
                "command": "npx -y @acme/mcp@2",
                "secrets": {"ACME_API_KEY": "sk-rotated"},
            }
        ],
    )
    assert (await sync_to_async(secret)())[1:] == ("sk-rotated", 2)
    per_user = await ok(
        ctx,
        "plugin_update",
        plugin="Acme",
        mcp_servers=[
            {
                "name": "Acme",
                "command": "npx -y @acme/mcp@2",
                "secrets": {"ACME_API_KEY": {"per_user": True}},
            }
        ],
    )
    assert "each workspace" in per_user["mcp_servers"][0]["secrets"]["ACME_API_KEY"]
    assert (await ok(ctx, "plugin_delete", plugin="Acme"))["deleted"] is True


async def test_personal_plugins_are_private_to_their_owner(world):
    await ok(
        world.ctx(),
        "plugin_create",
        name="Private",
        skills=[{"name": "Notes", "body": "Mine."}],
        enable=False,
    )

    def make_member(role: str) -> User:
        user = create_user(f"{role}-{uuid.uuid4().hex[:8]}@x.com")
        Membership.objects.create(user=user, organization=world.org, role=role)
        return user

    stranger = world.ctx(user=await sync_to_async(make_member)(MembershipRole.MEMBER))
    admin = world.ctx(
        user=await sync_to_async(make_member)(MembershipRole.ADMIN), role="admin"
    )
    for other in (stranger, admin):
        assert (await ok(other, "plugin_list", query="private"))["plugins"] == []
        for tool in ("plugin_get", "plugin_update", "plugin_delete"):
            error = await fails(other, tool, plugin="Private")
            assert "No plugin 'Private' found" in error

    # Personal plugins are never released organization-wide.
    owner_as_admin = world.ctx(role="admin")
    error = await fails(
        owner_as_admin,
        "plugin_set_active",
        plugin="Private",
        active=True,
        organization_wide=True,
    )
    assert "Personal plugins" in error


async def test_enable_plugin_in_a_workspace(world):
    admin = world.ctx(role="admin")
    await ok(
        admin,
        "plugin_create",
        name="Docs helper",
        scope="organization",
        skills=[{"name": "Docs", "body": "Write docs."}],
        enable=False,
    )
    withdrawn = await ok(
        admin,
        "plugin_set_active",
        plugin="Docs helper",
        active=False,
        organization_wide=True,
    )
    assert withdrawn["active_in_organization"] is False
    ctx = world.ctx()

    # Members only see organization plugins released for the organization.
    not_active = await fails(
        ctx,
        "plugin_set_active",
        plugin="Docs helper",
        active=True,
        workspace="billing-api",
    )
    assert "No plugin 'Docs helper' found" in not_active
    assert (await ok(ctx, "plugin_list", query="docs"))["plugins"] == []
    member_release = await fails(
        ctx,
        "plugin_set_active",
        plugin="Docs helper",
        active=True,
        organization_wide=True,
    )
    assert "'organization_wide' was unexpected" in member_release

    await ok(
        admin,
        "plugin_set_active",
        plugin="Docs helper",
        active=True,
        organization_wide=True,
    )
    enabled = await ok(
        ctx,
        "plugin_set_active",
        plugin="Docs helper",
        active=True,
        workspace="billing-api",
    )
    listed = await ok(ctx, "plugin_list", workspace="billing-api", query="docs")
    detail = await ok(ctx, "workspace_get", workspace="billing-api")

    assert enabled["enabled"] is True
    assert enabled["ready"] is True
    assert listed["plugins"][0]["enabled"] is True
    assert listed["plugins"][0]["scope"] == "organization"
    assert [p["name"] for p in detail["plugins"] if p["enabled"]] == ["Docs helper"]

    # Without a workspace the current workspace is used.
    disabled = await ok(ctx, "plugin_set_active", plugin="Docs helper", active=False)
    assert disabled["enabled"] is False
    assert disabled["current_workspace"] is True


def _manager(world) -> User:
    """A member who manages the world's workspace, shared with them."""
    Workspace.objects.filter(id=world.workspace.id).update(
        sharing=WorkspaceSharing.MANAGE
    )
    return create_member(world.org)


async def test_a_shared_workspaces_plugins_stay_its_owners_choice(world):
    member = world.ctx(user=await sync_to_async(_manager)(world))

    refused = await fails(member, "plugin_create", name="Mine", enable=True)
    # A refused enable leaves no plugin behind.
    assert not await sync_to_async(Plugin.objects.filter(name="Mine").exists)()
    kept = await ok(member, "plugin_create", name="Mine", enable=False)
    listed = await fails(member, "plugin_list", workspace="billing-api")
    toggled = await fails(
        member, "plugin_set_active", plugin="Mine", active=True, workspace="billing-api"
    )

    assert "workspace" not in kept
    for error in (refused, listed, toggled):
        assert "shares it with you for management" in error
        assert error.endswith("this needs its owner.")
    detail = await ok(world.ctx(), "workspace_get", workspace="billing-api")
    assert "Mine" not in [plugin["name"] for plugin in detail["plugins"]]


async def test_clients_outside_opencuria_name_the_workspace_for_plugins(world):
    principal = await sync_to_async(principal_of)(world)

    created = await public_ok(
        principal,
        "plugin_create",
        name="Notes",
        skills=[{"name": "Notes", "body": "Take notes."}],
        workspace="billing-api",
    )
    only_created = await public_ok(
        principal,
        "plugin_create",
        name="Drafts",
        skills=[{"name": "Drafts", "body": "Draft."}],
    )
    listed = await public_ok(principal, "plugin_list", query="notes")
    needs_workspace = await public_fails(
        principal, "plugin_set_active", plugin="Notes", active=False
    )
    disabled = await public_ok(
        principal,
        "plugin_set_active",
        plugin="Notes",
        active=False,
        workspace="billing-api",
    )

    state = created["workspace"]
    assert (state["workspace"], state["enabled"]) == ("billing-api", True)
    assert "current_workspace" not in state
    assert state["note"] == (
        "Agents in the workspace get its skills and MCP tools with their next step."
    )
    assert "workspace" not in only_created
    [notes] = listed["plugins"]
    assert "enabled_here" not in notes
    assert notes["organization"]["name"] == "MCP Org"
    assert "'workspace' is a required property" in needs_workspace
    assert disabled["enabled"] is False
    # Handlers refuse a missing workspace themselves, too.
    outside = replace(world.ctx(), workspace_id=None)
    refused = await fails(outside, "plugin_set_active", plugin="Notes", active=True)
    assert "Pass workspace" in refused
