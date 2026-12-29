"""Which organizations a public call acts in: chosen, located or all."""

from __future__ import annotations

import uuid

import pytest
from asgiref.sync import sync_to_async

from apps.harness.models.sessions import HarnessSession
from apps.mcp_app import tenancy
from apps.mcp_app.context import Principal
from apps.mcp_app.errors import ToolError
from apps.mcp_app.registry import ToolSpec
from apps.mcp_app.tools import TOOLS

from .conftest import World, add_organization, principal_of


def _spec(name: str) -> ToolSpec:
    return next(tool for tool in TOOLS if tool.name == name)


def _targets(principal, name: str, chosen: str | None = None, **args):
    return sync_to_async(tenancy.targets)(principal, _spec(name), args, chosen)


async def _names(principal, name: str, chosen: str | None = None, **args) -> list[str]:
    found = await _targets(principal, name, chosen, **args)
    return [organization.name for organization in found.organizations]


async def test_organization_picks_by_id_slug_or_name(world: World) -> None:
    acme = await sync_to_async(add_organization)(world, name="Acme")
    principal = await sync_to_async(principal_of)(world, acme)

    for ref in (str(acme.org.id), acme.org.slug, "acme"):
        assert await _names(principal, "workspace_create", ref) == ["Acme"]
    with pytest.raises(ToolError, match="No organization 'Globex'"):
        await _targets(principal, "workspace_create", "Globex")


async def test_ids_and_unique_names_name_their_organization(world: World) -> None:
    acme = await sync_to_async(add_organization)(
        world, name="Acme", workspace="acme-api"
    )
    principal = await sync_to_async(principal_of)(world, acme)

    assert await _names(principal, "workspace_get", workspace="acme-api") == ["Acme"]
    assert await _names(
        principal, "workspace_get", workspace=str(world.workspace.id)
    ) == ["MCP Org"]


async def test_names_in_several_organizations_need_organization(world: World) -> None:
    acme = await sync_to_async(add_organization)(world, name="Acme")
    principal = await sync_to_async(principal_of)(world, acme)

    with pytest.raises(ToolError) as ambiguous:
        await _targets(principal, "workspace_get", workspace="billing-api")

    message = ambiguous.value.message
    assert "2 workspaces match 'billing-api' in several organizations" in message
    assert f"({world.workspace.id}) in 'MCP Org'" in message
    assert f"({acme.workspace.id}) in 'Acme'" in message
    assert "Pass organization" in message
    assert await _names(
        principal, "workspace_get", "Acme", workspace="billing-api"
    ) == ["Acme"]


async def test_unknown_names_list_similar_ones_of_every_organization(
    world: World,
) -> None:
    acme = await sync_to_async(add_organization)(
        world, name="Acme", workspace="acme-api"
    )
    principal = await sync_to_async(principal_of)(world, acme)

    with pytest.raises(ToolError) as missing:
        await _targets(principal, "workspace_get", workspace="api")

    assert "No workspace 'api' found. Did you mean" in missing.value.message
    assert "in 'Acme'" in missing.value.message
    assert "in 'MCP Org'" in missing.value.message
    assert "workspace_list" in missing.value.message


async def test_the_first_present_reference_decides(world: World) -> None:
    acme = await sync_to_async(add_organization)(
        world, name="Acme", workspace="acme-api"
    )
    principal = await sync_to_async(principal_of)(world, acme)

    # plugin_set_active: the workspace outranks the plugin.
    assert await _names(
        principal, "plugin_set_active", workspace="acme-api", plugin="anything"
    ) == ["Acme"]


async def test_chats_act_in_their_workspace_organization(world: World) -> None:
    acme = await sync_to_async(add_organization)(
        world, name="Acme", workspace="acme-api"
    )
    principal = await sync_to_async(principal_of)(world, acme)
    session = await HarnessSession.objects.acreate(
        workspace_id=acme.workspace.id,
        organization_id=acme.org.id,
        created_by=world.user,
        title="In Acme",
    )

    assert await _names(principal, "chat_read", chat_id=str(session.id)) == ["Acme"]
    with pytest.raises(ToolError, match="not a chat ID"):
        await _targets(principal, "chat_read", chat_id="yesterday's chat")
    with pytest.raises(ToolError, match="not found"):
        await _targets(principal, "chat_read", chat_id=str(uuid.uuid4()))
    # Without that organization the chat is not found.
    alone = await sync_to_async(principal_of)(world)
    with pytest.raises(ToolError, match="not found"):
        await sync_to_async(tenancy.LOCATORS["chat_id"])(alone, str(session.id))


async def test_lists_and_tools_without_objects_cover_every_organization(
    world: World,
) -> None:
    acme = await sync_to_async(add_organization)(world, name="Acme")
    principal = await sync_to_async(principal_of)(world, acme)

    spread = await _targets(principal, "workspace_list")
    grouped = await _targets(principal, "model_list")
    scoped = await _targets(principal, "chat_list", workspace=str(acme.workspace.id))

    assert spread.spread is grouped.spread is True
    assert len(spread.organizations) == len(grouped.organizations) == 2
    assert scoped.spread is False
    assert [org.name for org in scoped.organizations] == ["Acme"]


async def test_creating_needs_organization_only_with_several(world: World) -> None:
    alone = await sync_to_async(principal_of)(world)
    assert await _names(alone, "workspace_create") == ["MCP Org"]
    # One organization: references go to the handler, which reports them.
    assert await _names(alone, "workspace_get", workspace="nope") == ["MCP Org"]

    acme = await sync_to_async(add_organization)(world, name="Acme")
    both = await sync_to_async(principal_of)(world, acme)
    with pytest.raises(ToolError, match=r"several organizations \('MCP Org', 'Acme'\)"):
        await _targets(both, "workspace_create")
    # A workspace names it for chat_start and scheduled_task_create.
    assert await _names(both, "chat_start", workspace=str(acme.workspace.id)) == [
        "Acme"
    ]


async def test_users_without_organizations_are_told_to_create_one(world: World) -> None:
    nobody = Principal(user=world.user, organizations=())

    with pytest.raises(ToolError, match="no organization yet"):
        await _targets(nobody, "workspace_create")
    assert (await _targets(nobody, "workspace_list")).organizations == ()
