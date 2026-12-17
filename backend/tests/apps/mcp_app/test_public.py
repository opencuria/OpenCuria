"""The public server: every organization of the user, one contract for clients."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any, ClassVar, cast

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone
from mcp.server.lowlevel.server import request_ctx
from mcp.server.session import ServerSession
from mcp.shared.context import RequestContext

from apps.accounts.models import User
from apps.mcp_app import public
from apps.mcp_app.context import Principal
from apps.mcp_app.errors import ToolError
from apps.mcp_app.public import public_tools
from apps.runners.models.workspaces import Workspace

from .conftest import World, add_organization, principal_of, public_fails, public_ok


def _contracts(principal: Principal) -> dict[str, Any]:
    return {spec.name: spec for spec in public_tools(principal)}


async def test_every_public_tool_takes_organization(world: World) -> None:
    principal = await sync_to_async(principal_of)(world)

    contracts = _contracts(principal)

    assert len(contracts) == 31
    for spec in contracts.values():
        assert "organization" in spec.input_schema["properties"], spec.name
        assert "current workspace" not in spec.description, spec.name
        assert "your next step" not in spec.description, spec.name
        assert "admin" not in (spec.description + str(spec.input_schema)).lower()
    assert "current_workspace_id" not in contracts["opencuria_context"].description
    create = contracts["plugin_create"].input_schema["properties"]
    assert "workspace" in create
    assert "enable" not in create
    assert "scope" not in create
    activation = contracts["plugin_set_active"].input_schema
    assert "organization_wide" not in activation["properties"]
    assert "workspace" in activation["required"]
    publish = contracts["app_publish"].input_schema
    assert publish["required"] == ["workspace", "project_path"]
    assert "Default: build" in str(contracts["chat_start"].input_schema)


async def test_admins_of_any_organization_get_admin_contracts(world: World) -> None:
    acme = await sync_to_async(add_organization)(world, name="Acme", role="admin")
    principal = await sync_to_async(principal_of)(world, acme)

    contracts = _contracts(principal)

    assert "scope" in contracts["plugin_create"].input_schema["properties"]
    activation = contracts["plugin_set_active"].input_schema
    assert "organization_wide" in activation["properties"]
    assert "workspace" not in activation["required"]


async def test_lists_merge_every_organization_and_page_after_merging(
    world: World,
) -> None:
    acme = await sync_to_async(add_organization)(
        world, name="Acme", workspace="acme-api"
    )
    principal = await sync_to_async(principal_of)(world, acme)
    # The world's workspace is the older one.
    await Workspace.objects.filter(id=world.workspace.id).aupdate(
        created_at=timezone.now() - timedelta(days=1)
    )

    everything = await public_ok(principal, "workspace_list")
    first = await public_ok(principal, "workspace_list", limit=1)
    second = await public_ok(principal, "workspace_list", limit=1, offset=1)
    only_acme = await public_ok(principal, "workspace_list", organization="Acme")

    assert [
        (w["name"], w["organization"]["name"]) for w in everything["workspaces"]
    ] == [
        ("acme-api", "Acme"),
        ("billing-api", "MCP Org"),
    ]
    assert everything["total"] == 2
    assert (first["returned"], first["has_more"], first["next_offset"]) == (1, True, 1)
    assert first["workspaces"][0]["name"] == "acme-api"
    assert second["workspaces"][0]["name"] == "billing-api"
    assert second["has_more"] is False
    assert [w["name"] for w in only_acme["workspaces"]] == ["acme-api"]
    assert only_acme["workspaces"][0]["organization"] == {
        "organization_id": str(acme.org.id),
        "name": "Acme",
    }


async def test_tools_without_objects_answer_per_organization(world: World) -> None:
    acme = await sync_to_async(add_organization)(world, name="Acme", role="admin")
    principal = await sync_to_async(principal_of)(world, acme)

    context = await public_ok(principal, "opencuria_context")
    one = await public_ok(principal, "opencuria_context", organization="Acme")

    assert context["user"]["email"] == world.user.email
    assert [
        (group["organization"]["name"], group["organization"]["role"])
        for group in context["organizations"]
    ] == [("MCP Org", "member"), ("Acme", "admin")]
    assert all("user" not in group for group in context["organizations"])
    assert all(
        "current_workspace_id" not in group for group in context["organizations"]
    )
    assert context["organizations"][1]["counts"]["workspaces"] == 1
    assert one["organization"]["name"] == "Acme"
    assert "organizations" not in one


async def test_calls_act_in_the_organization_their_objects_name(world: World) -> None:
    acme = await sync_to_async(add_organization)(
        world, name="Acme", workspace="acme-api"
    )
    globex = await sync_to_async(add_organization)(world, name="Globex")
    principal = await sync_to_async(principal_of)(world, acme, globex)

    found = await public_ok(principal, "workspace_get", workspace="acme-api")
    ambiguous = await public_fails(principal, "workspace_get", workspace="billing-api")
    unknown = await public_fails(
        principal, "workspace_get", workspace="nope", organization="Acme"
    )

    assert found["workspace_id"] == str(acme.workspace.id)
    assert "several organizations" in ambiguous
    assert "No workspace 'nope' found" in unknown


async def test_admin_arguments_count_only_where_the_user_is_admin(world: World) -> None:
    acme = await sync_to_async(add_organization)(world, name="Acme", role="admin")
    principal = await sync_to_async(principal_of)(world, acme)

    refused = await public_fails(
        principal,
        "plugin_create",
        name="Team tools",
        scope="organization",
        organization="MCP Org",
    )
    release = await public_fails(
        principal,
        "plugin_set_active",
        plugin="anything",
        active=True,
        organization_wide=True,
        organization="MCP Org",
    )
    created = await public_ok(
        principal,
        "plugin_create",
        name="Team tools",
        scope="organization",
        organization="Acme",
    )

    assert "Only organization admins can pass scope to plugin_create" in refused
    assert "'member' of 'MCP Org'" in refused
    assert "Only organization admins can pass organization_wide" in release
    assert created["scope"] == "organization"


async def test_unknown_tools_and_invalid_arguments_fail(world: World) -> None:
    principal = await sync_to_async(principal_of)(world)

    assert "Unknown tool 'nope'" in await public_fails(principal, "nope")
    assert "argument 'organization'" in await public_fails(
        principal, "workspace_list", organization=3
    )


async def test_admin_only_tools_need_the_role_in_their_organization(
    world: World, monkeypatch
) -> None:
    principal = await sync_to_async(principal_of)(world)
    probe = next(tool for tool in public.TOOLS if tool.name == "workspace_options")
    monkeypatch.setattr(
        public, "TOOLS", [replace(probe, admin_only=True, member_description=None)]
    )

    admin = await sync_to_async(principal_of)(world, role="admin")
    assert await public_ok(admin, "workspace_options", organization="MCP Org")
    member = Principal(
        user=principal.user,
        organizations=tuple(
            replace(org, role="member") for org in principal.organizations
        ),
    )
    assert "Unknown tool" in await public_fails(member, "workspace_options")
    # Admins elsewhere see the tool but use it only where they administer.
    acme = await sync_to_async(add_organization)(world, name="Acme", role="admin")
    mixed = await sync_to_async(principal_of)(world, acme)
    refused = await public_fails(mixed, "workspace_options", organization="MCP Org")
    assert "Only organization admins can use workspace_options" in refused


def test_the_server_reads_its_caller_from_the_request_scope() -> None:
    server = public.create_public_server()
    principal = Principal(user=User(email="client@example.com"), organizations=())

    def caller(request: object) -> Principal:
        token = request_ctx.set(
            RequestContext(
                request_id=1,
                meta=None,
                session=cast("ServerSession", None),
                lifespan_context=None,
                request=request,
            )
        )
        try:
            return public.principal_of(server)
        finally:
            request_ctx.reset(token)

    class Request:
        scope: ClassVar = {public.PRINCIPAL_SCOPE_KEY: principal}

    assert caller(Request()) is principal
    with pytest.raises(ToolError, match="not authenticated"):
        caller(object())


async def test_merged_lists_keep_their_extra_fields(world: World) -> None:
    acme = await sync_to_async(add_organization)(world, name="Acme")
    principal = await sync_to_async(principal_of)(world, acme)

    apps = await public_ok(principal, "app_list")

    assert apps["apps"] == []
    assert apps["total"] == 0
    assert apps["runtime"]["expo_sdk"]


async def test_users_without_organizations_are_told_so(world: World) -> None:
    nobody = Principal(user=world.user, organizations=())

    context = await public_ok(nobody, "opencuria_context")

    assert context["organizations"] == []
    assert "no organization yet" in context["note"]
