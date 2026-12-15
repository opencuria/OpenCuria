"""Desktop claims and MCP scopes of native child agents."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.types import CallToolResult, TextContent

from apps.harness.computer_use.desktop import AgentDesktop
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.runtime import McpRuntime, RunScope
from apps.harness.tools.base import ToolContext, ToolRegistry
from apps.harness.tools.desktop import DesktopTool
from apps.plugins.services.runtime_snapshot import (
    DesktopResourceSnapshot,
    EffectivePluginSnapshot,
    PluginMcpServerSnapshot,
    PluginRequirementSnapshot,
    PluginResourcesSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)


def desktop(runtime: McpRuntime) -> AgentDesktop:
    """The run's desktop whose claims the root and its child agents share."""
    assert runtime.desktop is not None
    return runtime.desktop


@pytest.fixture
def scoped_desktop_prepared(desktop_workspace):
    world = desktop_workspace
    plugins = tuple(
        EffectivePluginSnapshot(
            id=uuid4(),
            name=slug,
            slug=slug,
            description="",
            organization_id=None,
            is_global=True,
            mcp_servers=(
                PluginMcpServerSnapshot(
                    id=uuid4(),
                    name=slug,
                    slug="cua_repl" if slug == "computer-use" else "browser",
                    transport="stdio",
                    command="server",
                    tool_policy={"exclusive_input": True},
                    resources=PluginResourcesSnapshot(
                        desktop=DesktopResourceSnapshot(activation="first_tool")
                    ),
                ),
            ),
        )
        for slug in ("computer-use", "playwright")
    )
    return PreparedPluginRuntime(
        WorkspacePluginSnapshot(
            workspace_id=world.workspace,
            organization_id=uuid4(),
            plugins=plugins,
        )
    )


@pytest.fixture
async def scoped_desktop_runtime(
    desktop_workspace, scoped_desktop_prepared, monkeypatch
):
    from apps.harness.mcp_client.discovery import DiscoveredMcpTool
    from apps.harness.tool_names import mcp_tool_name

    world = desktop_workspace

    async def open_connection(conn, accessor):
        conn._accessor = accessor
        conn._session = AsyncMock()
        conn._session.call_tool.return_value = CallToolResult(
            content=[TextContent(type="text", text="ok")]
        )
        conn.tools = [
            DiscoveredMcpTool(
                "operate",
                mcp_tool_name(conn.plugin_slug, conn.server_slug, "operate"),
                "Desktop operation",
                {"type": "object"},
                "Operate",
            )
        ]
        return conn.tools

    monkeypatch.setattr(McpServerConnection, "open", open_connection)
    runtime = McpRuntime()
    await runtime.setup(prepared=scoped_desktop_prepared, accessor=world.accessor)
    registry = ToolRegistry()
    runtime.register_tools(registry)
    yield runtime, registry
    await runtime.aclose()


async def test_native_child_agents_have_independent_claims_and_lifetimes(
    desktop_workspace, scoped_desktop_runtime
):
    from apps.harness.mcp_client.scopes import close_desktop_agent_scope

    runtime, registry = scoped_desktop_runtime
    tool = registry.get(DesktopTool.name)
    contexts = [
        ToolContext(
            session_id="root",
            workspace_id=str(desktop_workspace.workspace),
            accessor=desktop_workspace.accessor,
            agent_scope=scope,
        )
        for scope in ("codex:child:turn-1", "claude:child-call")
    ]
    await asyncio.gather(*(tool.execute({"action": "start"}, ctx) for ctx in contexts))
    root = await desktop(runtime).action("status")
    assert root["active"]
    assert not root["own_claim"]
    assert root["other_claim_count"] == 2
    for ctx in contexts:
        child_tools = await runtime.agent_scopes.tools(ctx.agent_scope)
        # Headed Playwright and the action use this child's one claim.
        await child_tools.get("mcp_playwright_browser_operate").execute({}, ctx)
    root = await desktop(runtime).action("status")
    assert root["other_claim_count"] == 2
    await close_desktop_agent_scope(registry, contexts[0].agent_scope)
    status = json.loads((await tool.execute({"action": "status"}, contexts[1])).output)
    assert status["own_claim"]
    assert status["other_claim_count"] == 0
    with pytest.raises(Exception, match="ended"):
        await tool.execute({"action": "start"}, contexts[0])
    await close_desktop_agent_scope(registry, contexts[1].agent_scope)
    assert not (await desktop(runtime).action("status"))["active"]
    assert (await desktop(runtime).action("start"))["own_claim"]


def _scripted_computer_use(world, *, tool_policy=None):
    """Serve Computer Use through real SDK stdio sessions on scripted processes."""
    from tests.apps.harness.mcp_client.mcp_fixtures import ScriptedProcess

    opened, closed = [], []

    class Process(ScriptedProcess):
        async def send(self, data):
            request = json.loads(data)
            if request["method"] == "tools/call":
                await self.replies.put(
                    (
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": request["id"],
                                "result": {"content": [{"type": "text", "text": "ok"}]},
                            }
                        )
                        + "\n"
                    ).encode()
                )
            else:
                await super().send(data)

    async def open_process(launch):
        owner = launch.owner
        process = Process(owner["lease_id"], None, closed)
        opened.append(process)
        return process

    world.accessor.opener = open_process
    plugin = EffectivePluginSnapshot(
        id=uuid4(),
        name="Computer Use",
        slug="computer-use",
        description="",
        organization_id=None,
        is_global=True,
        mcp_servers=(
            PluginMcpServerSnapshot(
                id=uuid4(),
                name="CUA",
                slug="cua_repl",
                transport="stdio",
                command="fixture",
                tool_policy=dict(tool_policy or {}),
                resources=PluginResourcesSnapshot(
                    desktop=DesktopResourceSnapshot(activation="first_tool")
                ),
            ),
        ),
    )
    prepared = PreparedPluginRuntime(
        WorkspacePluginSnapshot(
            workspace_id=world.workspace,
            organization_id=uuid4(),
            plugins=(plugin,),
        )
    )
    return prepared, opened, closed


def _close_failures(logs):
    """Teardown warnings, e.g. from cancel scopes exited out of order."""
    return [entry for entry in logs if entry["event"].endswith("_close_failed")]


async def test_cancelled_scope_actor_finalizes_then_unwinds_its_sdk_scopes(
    desktop_workspace,
):
    """Cancellation keeps the recording and leaves no scope over the SDK unwind."""
    import anyio
    from structlog.testing import capture_logs

    from apps.harness.mcp_client.runtime import (
        _DesktopScopeRequest,
        _open_desktop_scope,
    )

    world = desktop_workspace
    prepared, opened, closed = _scripted_computer_use(
        world, tool_policy={"desktop_kind": "computeruse"}
    )
    ctx = ToolContext(
        session_id="root",
        workspace_id=str(world.workspace),
        accessor=world.accessor,
    )
    resources = None
    with capture_logs() as logs:
        # Cancels the SDK scopes entered inside it, as a failing SDK task would.
        with anyio.CancelScope() as cancelled:
            async with _open_desktop_scope(
                _DesktopScopeRequest(
                    prepared,
                    world.accessor,
                    RunScope(
                        turn_id="turn", runtime_options={"enable_recording": True}
                    ),
                    None,
                )
            ) as resources:
                await resources.tools.get(DesktopTool.name).execute(
                    {"action": "start"}, ctx
                )
                await resources.tools.get("mcp_computer-use_cua_repl_echo").execute(
                    {}, ctx
                )
                cancelled.cancel()
                await anyio.sleep_forever()
    assert cancelled.cancelled_caught
    assert resources is not None
    assert len(resources.recordings) == 1
    assert len(opened) == len(closed) == 1
    assert opened[0].close_count == 1
    assert not world.runner.unfinished()
    assert world.runner.actions("record_stop")
    assert not _close_failures(logs)


async def test_child_scope_opens_only_desktop_servers_with_frozen_config(
    desktop_workspace, scoped_desktop_prepared, scoped_desktop_runtime, monkeypatch
):
    original_open = McpServerConnection.open
    opened = []

    async def track_open(connection, accessor):
        opened.append(connection)
        return await original_open(connection, accessor)

    monkeypatch.setattr(McpServerConnection, "open", track_open)
    desktop_plugin = scoped_desktop_prepared.snapshot.plugins[1]
    desktop_server = replace(
        desktop_plugin.mcp_servers[0], env={"TOKEN": "{{credential.token}}"}
    )
    ordinary_server = replace(
        desktop_server, id=uuid4(), slug="ordinary", resources=PluginResourcesSnapshot()
    )
    mixed_plugin = replace(
        desktop_plugin,
        mcp_servers=(desktop_server, ordinary_server),
        requirements=(
            PluginRequirementSnapshot(
                id=uuid4(),
                key="token",
                required=True,
                description="",
                service_id=uuid4(),
                service_slug="token",
            ),
        ),
    )
    ordinary_plugin = replace(
        mixed_plugin, id=uuid4(), slug="ordinary", mcp_servers=(ordinary_server,)
    )
    prepared = replace(
        scoped_desktop_prepared,
        snapshot=replace(
            scoped_desktop_prepared.snapshot, plugins=(mixed_plugin, ordinary_plugin)
        ),
        plaintexts={
            mixed_plugin.id: {"token": "frozen-token"},
            ordinary_plugin.id: {"token": "frozen-token"},
        },
    )
    runtime = McpRuntime()
    try:
        await runtime.setup(
            prepared,
            desktop_workspace.accessor,
            RunScope(
                session_id="session",
                turn_id="turn",
                runtime_options={"option": "value"},
                mode="plan",
                user_id="42",
            ),
        )
        assert len(opened) == 3
        opened.clear()
        scopes = runtime.agent_scopes
        assert scopes is not None
        first = await scopes.tools("child-one")
        assert await scopes.tools("child-one") is first
        second = await scopes.tools("child-two")
        assert first is not second
        assert first.names() == second.names() == ["mcp_playwright_browser_operate"]
        assert len(opened) == 2
        assert len({conn.agent_desktop.lease.owner_id for conn in opened}) == 2
        for conn in opened:
            assert conn.env == {"TOKEN": "frozen-token"}
            assert conn.run_context == {
                "session_id": "session",
                "turn_id": "turn",
                "option": "value",
                "mode": "plan",
                # Child agents act for the member who started the run.
                "user_id": "42",
            }
        assert prepared.snapshot.plugins == (mixed_plugin, ordinary_plugin)
    finally:
        await runtime.aclose()
    assert all(conn._closed for conn in opened)


async def test_failed_child_registration_closes_resources_and_preserves_parent(
    scoped_desktop_runtime, monkeypatch
):
    runtime, registry = scoped_desktop_runtime
    original_register = McpRuntime.register_tools
    child_connections = []

    def fail_registration(child, tools):
        child_connections.extend(child.connections)
        original_register(child, tools)
        raise RuntimeError("registration failed")

    monkeypatch.setattr(McpRuntime, "register_tools", fail_registration)
    with pytest.raises(RuntimeError, match="registration failed"):
        await runtime.agent_scopes.tools("failed-child")
    with pytest.raises(RuntimeError, match="registration failed"):
        await runtime.agent_scopes.close("failed-child")
    assert len(child_connections) == 2
    assert all(connection._closed for connection in child_connections)
    assert all(not connection._closed for connection in runtime.connections)
    assert registry.get(DesktopTool.name)
    assert (await desktop(runtime).action("start"))["own_claim"]
