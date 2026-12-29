"""Desktop tools on Windows guests: no Computer Use, Edge Playwright, no X11."""

from unittest.mock import AsyncMock
from uuid import uuid4

from apps.harness.access.guest import WINDOWS_GUEST
from apps.harness.computer_use.desktop import AgentDesktop
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.desktop import DesktopTool
from apps.plugins.services.runtime_snapshot import (
    DesktopResourceSnapshot,
    EffectivePluginSnapshot,
    PluginMcpServerSnapshot,
    PluginResourcesSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from tests.apps.harness.computer_use.desktop_fixtures import PLUGIN_ID, SERVER_ID
from tests.apps.harness.computer_use.lease_fixtures import DesktopWorld, LedgerAccessor


def _windows_accessor(world: DesktopWorld) -> LedgerAccessor:
    """The fixture's runner ledger, addressed as a Windows workspace."""
    return LedgerAccessor(world.runner, guest=WINDOWS_GUEST)


def _playwright_args(*, windows: bool) -> list[str]:
    from apps.plugins.services.catalog import CATALOG, PLAYWRIGHT_PLUGIN_ID

    entry = next(item for item in CATALOG if item.id == PLAYWRIGHT_PLUGIN_ID)
    extra = entry.windows_args or () if windows else entry.args
    return ["-y", f"@playwright/mcp@{entry.version}", *extra]


def _guest_aware_plugins() -> tuple[EffectivePluginSnapshot, ...]:
    from apps.plugins.services.catalog import guest_overrides

    servers = {
        "computer-use": ("cua_repl", ["--stdio"]),
        "playwright": ("playwright", _playwright_args(windows=False)),
    }
    return tuple(
        EffectivePluginSnapshot(
            id=uuid4(),
            name=plugin,
            slug=plugin,
            description="",
            organization_id=None,
            is_global=True,
            mcp_servers=(
                PluginMcpServerSnapshot(
                    id=uuid4(),
                    name=plugin,
                    slug=server,
                    transport="stdio",
                    command="npx",
                    args=tuple(args),
                    resources=PluginResourcesSnapshot(
                        desktop=DesktopResourceSnapshot(activation="first_tool")
                    ),
                    guest_overrides=dict(guest_overrides()[(plugin, server)]),
                ),
            ),
        )
        for plugin, (server, args) in servers.items()
    )


async def test_windows_runtime_skips_computer_use_and_runs_edge_playwright(
    desktop_workspace, monkeypatch
):
    """Windows: no Computer Use, Edge Playwright, no X11 env, working leases."""
    world = desktop_workspace
    accessor = _windows_accessor(world)
    opened = []

    async def open_connection(conn, accessor):
        opened.append(conn)
        conn._accessor = accessor
        conn._session = AsyncMock()
        return []

    monkeypatch.setattr(McpServerConnection, "open", open_connection)
    prepared = PreparedPluginRuntime(
        WorkspacePluginSnapshot(
            workspace_id=world.workspace,
            organization_id=uuid4(),
            plugins=_guest_aware_plugins(),
        )
    )
    runtime = McpRuntime()
    try:
        await runtime.setup(prepared=prepared, accessor=accessor)
        assert runtime.skipped == [
            {
                "plugin": "computer-use",
                "server": "cua_repl",
                "error": "McpServerUnavailableError: skipped (Computer Use is "
                "not available for Windows workspaces)",
                "error_type": "McpServerUnavailableError",
            }
        ]
        assert [conn.plugin_slug for conn in opened] == ["playwright"]
        assert opened[0].command == ["npx", *_playwright_args(windows=True)]
        assert "--no-sandbox" not in opened[0].command
        assert "--executable-path" not in opened[0].command
        assert runtime.desktop is not None
        assert runtime.desktop.kind == "mcp"
        assert runtime.desktop.environment == {}
        status = await runtime.desktop.action("start")
        assert status["own_claim"]
        assert "DISPLAY" not in status
        assert DesktopTool.name not in runtime.register_tools(ToolRegistry())
        execution = await runtime.execution_accessor(accessor)
        assert execution._environment == {}
    finally:
        await runtime.aclose()
    assert not world.runner.unfinished()


async def test_windows_desktop_server_connection_gets_no_x11_env(
    desktop_workspace, monkeypatch
):
    """A desktop MCP server in a Windows guest keeps only its declared env."""
    world = desktop_workspace
    accessor = _windows_accessor(world)
    desktop = AgentDesktop(accessor, str(uuid4()), kind="mcp")
    await desktop.prepare()
    conn = McpServerConnection(
        plugin_id=PLUGIN_ID,
        plugin_slug="playwright",
        plugin_name="playwright",
        server_id=SERVER_ID,
        server_slug="playwright",
        server_name="s",
        transport="stdio",
        command=["npx"],
        cwd="/workspace",
        env={"FOO": "bar"},
        agent_desktop=desktop,
        desktop_lease=desktop.lease,
        desktop_activation="first_tool",
    )

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(McpServerConnection, "_open_transport", nothing)
    monkeypatch.setattr(McpServerConnection, "_open_session", nothing)
    monkeypatch.setattr(McpServerConnection, "_discover", nothing)
    try:
        await conn.open(accessor)
        assert conn.env == {"FOO": "bar"}
    finally:
        await conn.aclose()
        await desktop.aclose()
