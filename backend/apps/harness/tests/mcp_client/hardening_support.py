"""Fakes shared by the MCP hardening tests."""

from __future__ import annotations

import uuid

from apps.harness.mcp_client.connection import McpServerConnection


def server_connection(
    plugin: str = "plug",
    server: str = "srv",
    *,
    transport: str = "stdio",
    url: str = "",
) -> McpServerConnection:
    return McpServerConnection(
        plugin_id=uuid.uuid4(),
        plugin_slug=plugin,
        plugin_name="Plug",
        server_id=uuid.uuid4(),
        server_slug=server,
        server_name="Srv",
        transport=transport,
        command=["fake"],
        cwd="/workspace",
        env={},
        url=url,
        headers={},
        startup_timeout_seconds=5.0,
        request_timeout_seconds=5.0,
    )
