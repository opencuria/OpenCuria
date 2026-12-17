"""Built-in OpenCuria plugin: workspace agents use the MCP server in-process."""

from __future__ import annotations

import dataclasses
import json
import uuid

import pytest
from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.harness.access.base import MissingAccessor
from apps.harness.mcp_client.runtime import McpRuntime, RunScope
from apps.harness.tools.base import ToolRegistry
from apps.mcp_app.context import ContextError
from apps.mcp_app.inprocess import agent_context
from apps.mcp_app.tools import TOOLS
from apps.organizations.models import Membership
from apps.plugins.bundled import apps as bundled_apps
from apps.plugins.bundled import control
from apps.plugins.models import (
    OrgPluginActivation,
    OrgPluginOptOut,
    WorkspacePluginActivation,
)
from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime
from apps.runners.models.workspaces import Workspace
from apps.runners.services.workspace_plugin_runtime import (
    WorkspacePluginRuntimeService,
)
from common.workspace_sharing import WorkspaceSharing
from tests.apps.accounts.factories import create_user
from tests.apps.plugins.factories import without_core_plugins
from tests.apps.runners.factories import create_member

from .conftest import World


def _enable_plugin(world: World) -> None:
    """Switch OpenCuria Control on, the core plugins off (flushes re-seed them)."""
    without_core_plugins(world.org)
    OrgPluginActivation.objects.create(
        organization=world.org, plugin_id=control.PLUGIN_ID
    )
    WorkspacePluginActivation.objects.create(
        workspace=world.workspace, plugin_id=control.PLUGIN_ID
    )


def _prepare_run(world: World) -> PreparedPluginRuntime:
    """Build the plugin runtime exactly like a harness run does."""
    return WorkspacePluginRuntimeService().prepare(world.workspace.id, world.org.id)


async def test_agent_acts_as_workspace_owner(world):
    ctx = await sync_to_async(agent_context)(world.workspace.id, world.org.id)

    assert ctx.user.id == world.user.id
    assert ctx.role == "member"
    assert ctx.organization_id == world.org.id
    assert ctx.workspace_id == world.workspace.id


async def test_agent_context_fails_closed(world):
    with pytest.raises(ContextError):
        await sync_to_async(agent_context)(world.workspace.id, uuid.uuid4())
    with pytest.raises(ContextError):
        await sync_to_async(agent_context)(uuid.uuid4(), world.org.id)

    await sync_to_async(Membership.objects.filter(user=world.user).delete)()
    with pytest.raises(ContextError):
        await sync_to_async(agent_context)(world.workspace.id, world.org.id)


def _member(world: World, sharing: WorkspaceSharing) -> User:
    """Another member, with the world's workspace shared at *sharing*."""
    Workspace.objects.filter(id=world.workspace.id).update(sharing=sharing)
    return create_member(world.org)


@pytest.mark.parametrize("sharing", [WorkspaceSharing.USE, WorkspaceSharing.MANAGE])
async def test_agent_acts_for_the_member_who_started_the_run(world, sharing):
    member = await sync_to_async(_member)(world, sharing)

    ctx = await sync_to_async(agent_context)(
        world.workspace.id, world.org.id, user_id=str(member.id)
    )

    assert ctx.user.id == member.id
    assert (ctx.role, ctx.organization_name) == ("member", world.org.name)
    assert ctx.workspace_id == world.workspace.id


async def test_agent_without_a_run_user_acts_for_the_owner(world):
    await sync_to_async(_member)(world, WorkspaceSharing.USE)

    ctx = await sync_to_async(agent_context)(
        world.workspace.id, world.org.id, user_id=""
    )

    assert ctx.user.id == world.user.id


@pytest.mark.parametrize(
    "sharing", [WorkspaceSharing.PRIVATE, WorkspaceSharing.PREVIEWS]
)
async def test_agent_refuses_members_who_may_not_use_the_workspace(world, sharing):
    member = await sync_to_async(_member)(world, sharing)

    with pytest.raises(ContextError, match="may no longer use this workspace"):
        await sync_to_async(agent_context)(
            world.workspace.id, world.org.id, user_id=str(member.id)
        )


async def test_agent_refuses_unknown_inactive_and_malformed_run_users(world):
    member = await sync_to_async(_member)(world, WorkspaceSharing.USE)
    outsider = await sync_to_async(create_user)(f"out-{uuid.uuid4().hex[:8]}@x.test")

    with pytest.raises(ContextError, match="no valid user"):
        await sync_to_async(agent_context)(
            world.workspace.id, world.org.id, user_id="not-a-number"
        )
    with pytest.raises(ContextError, match="may no longer use"):
        await sync_to_async(agent_context)(
            world.workspace.id, world.org.id, user_id=str(outsider.id)
        )
    await sync_to_async(User.objects.filter(id=member.id).update)(is_active=False)
    with pytest.raises(ContextError, match="may no longer use"):
        await sync_to_async(agent_context)(
            world.workspace.id, world.org.id, user_id=str(member.id)
        )


async def test_the_runs_member_reaches_the_server_and_loses_it_with_the_share(world):
    await sync_to_async(_enable_plugin)(world)
    member = await sync_to_async(_member)(world, WorkspaceSharing.USE)
    scope = RunScope(session_id="", mode="build", user_id=str(member.id))
    prepared = await sync_to_async(_prepare_run)(world)
    runtime = McpRuntime()
    try:
        await runtime.setup(prepared, MissingAccessor(str(world.workspace.id)), scope)
        context = json.loads(
            (await runtime.connections[0].call_tool("opencuria_context", {})).output
        )
        assert context["user"]["email"] == member.email
        assert context["counts"]["workspaces"] == 1
    finally:
        await runtime.aclose()

    await sync_to_async(_member)(world, WorkspaceSharing.PREVIEWS)
    prepared = await sync_to_async(_prepare_run)(world)
    runtime = McpRuntime()
    try:
        await runtime.setup(prepared, MissingAccessor(str(world.workspace.id)), scope)
        assert runtime.connections == []
        assert [s["plugin"] for s in runtime.skipped] == ["opencuria"]
    finally:
        await runtime.aclose()


async def test_enabled_plugin_gives_the_agent_every_mcp_tool(world):
    await sync_to_async(_enable_plugin)(world)
    prepared = await sync_to_async(_prepare_run)(world)
    runtime = McpRuntime()
    try:
        await runtime.setup(prepared, MissingAccessor(str(world.workspace.id)))
        names = runtime.register_tools(ToolRegistry())

        assert runtime.skipped == []
        # The workspace owner is a member: every tool except admin-only ones
        # and the app tools of the Apps core plugin; members manage their
        # personal plugins themselves.
        assert len(names) == len(
            [
                tool
                for tool in TOOLS
                if not tool.admin_only and tool.name not in bundled_apps.TOOLS
            ]
        )
        assert "mcp_opencuria_mcp_workspace_list" in names
        assert "mcp_opencuria_mcp_plugin_create" in names
        assert "mcp_opencuria_mcp_app_publish" not in names
        connection = runtime.connections[0]
        context = json.loads(
            (await connection.call_tool("opencuria_context", {})).output
        )
        assert context["current_workspace_id"] == str(world.workspace.id)
        assert context["organization"]["role"] == "member"
        listed = json.loads((await connection.call_tool("workspace_list", {})).output)
        assert [w["name"] for w in listed["workspaces"]] == ["billing-api"]
    finally:
        await runtime.aclose()


async def test_plugin_is_switched_per_organization_and_workspace(world):
    await sync_to_async(_enable_plugin)(world)
    assert (await sync_to_async(_prepare_run)(world)).snapshot.plugins

    await sync_to_async(
        WorkspacePluginActivation.objects.filter(workspace=world.workspace).delete
    )()
    assert not (await sync_to_async(_prepare_run)(world)).snapshot.plugins

    await sync_to_async(WorkspacePluginActivation.objects.create)(
        workspace=world.workspace, plugin_id=control.PLUGIN_ID
    )
    await sync_to_async(
        OrgPluginActivation.objects.filter(organization=world.org).delete
    )()
    assert not (await sync_to_async(_prepare_run)(world)).snapshot.plugins


async def test_unbound_server_is_skipped_without_failing_the_run(world):
    await sync_to_async(_enable_plugin)(world)
    prepared = await sync_to_async(_prepare_run)(world)
    foreign = dataclasses.replace(prepared.snapshot, organization_id=uuid.uuid4())
    runtime = McpRuntime()
    try:
        await runtime.setup(
            PreparedPluginRuntime(snapshot=foreign),
            MissingAccessor(str(world.workspace.id)),
        )

        assert runtime.connections == []
        assert [s["plugin"] for s in runtime.skipped] == ["opencuria"]
    finally:
        await runtime.aclose()


def _core_apps_only(world: World) -> None:
    """Keep Apps on and Computer Use off (its stdio server needs a workspace)."""
    without_core_plugins(world.org)
    OrgPluginOptOut.objects.filter(
        organization=world.org, plugin_id=bundled_apps.PLUGIN_ID
    ).delete()


async def test_apps_is_on_without_any_activation_and_shows_only_app_tools(world):
    await sync_to_async(_core_apps_only)(world)
    prepared = await sync_to_async(_prepare_run)(world)
    runtime = McpRuntime()
    try:
        await runtime.setup(prepared, MissingAccessor(str(world.workspace.id)))
        names = runtime.register_tools(ToolRegistry())
    finally:
        await runtime.aclose()

    assert sorted(names) == ["mcp_apps_mcp_app_list", "mcp_apps_mcp_app_publish"]


async def test_switching_apps_off_keeps_the_app_tools_out_of_control(world):
    await sync_to_async(_enable_plugin)(world)
    prepared = await sync_to_async(_prepare_run)(world)
    runtime = McpRuntime()
    try:
        await runtime.setup(prepared, MissingAccessor(str(world.workspace.id)))
        names = runtime.register_tools(ToolRegistry())
    finally:
        await runtime.aclose()

    assert not [name for name in names if "app_publish" in name or "app_list" in name]
