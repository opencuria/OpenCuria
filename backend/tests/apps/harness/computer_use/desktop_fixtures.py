"""Desktop MCP connections shared by the desktop claim tests."""

import uuid
from unittest.mock import AsyncMock

from mcp.types import CallToolResult, TextContent

from apps.harness.mcp_client.connection import McpServerConnection
from apps.plugins.bundled.computer_use import TOOL_POLICY

PLUGIN_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
SERVER_ID = uuid.UUID("00000000-0000-4000-8000-000000000002")


def connection(desktop, name="computer-use", *, recording=False):
    conn = McpServerConnection(
        plugin_id=PLUGIN_ID,
        plugin_slug=name,
        plugin_name=name,
        server_id=SERVER_ID,
        server_slug="cua_repl",
        server_name="s",
        transport="stdio",
        command=[],
        cwd="/workspace",
        agent_desktop=desktop,
        desktop_lease=desktop.lease,
        tool_policy=TOOL_POLICY
        if name == "computer-use"
        else {"exclusive_input": True},
        run_context={"enable_recording": recording},
    )
    conn._accessor = desktop.accessor
    conn._session = AsyncMock()
    conn._session.call_tool.return_value = CallToolResult(
        content=[TextContent(type="text", text="ok")]
    )
    desktop.before_stop.append(conn.stop_desktop_work)
    return conn
