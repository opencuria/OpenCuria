"""The private API of the pinned Claude Agent SDK that the engine relies on.

The SDK has no public API for four things the engine needs: an MCP server
whose tool list changes mid-run (plugins enabled while an agent works), adding
such a server to a connected CLI, taking back a user message the CLI has not
read yet, and the project key of a Windows guest's native working directory.
These parts of the SDK are used here and nowhere else, against the version
pinned in ``catalog.CLAUDE_AGENT_SDK_VERSION`` (``session_files`` refuses any
other) and covered by real-CLI tests.
"""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import (
    ClaudeSDKClient,
    SdkMcpTool,
    _build_input_schema,  # pyright: ignore[reportPrivateUsage] -- the SDK's tool listing, no public equivalent
    _build_meta,  # pyright: ignore[reportPrivateUsage] -- the SDK's tool listing, no public equivalent
    _convert_tool_content,  # pyright: ignore[reportPrivateUsage] -- the SDK's tool result mapping, no public equivalent
    _tool_error_result,  # pyright: ignore[reportPrivateUsage] -- the SDK's tool error result, no public equivalent
)
from claude_agent_sdk._internal._mcp_compat import build_tool_server
from claude_agent_sdk._internal.query import Query
from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge
from claude_agent_sdk._internal.sessions import (
    _sanitize_path,  # pyright: ignore[reportPrivateUsage] -- the CLI's project key of a native cwd, no public equivalent
)
from mcp.server import Server
from mcp.types import CallToolResult

__all__ = [
    "add_sdk_server",
    "build_input_schema",
    "build_meta",
    "build_tool_server",
    "cancel_queued_message",
    "convert_tool_content",
    "sanitize_project_path",
    "set_mcp_servers",
    "tool_error_result",
]


def build_input_schema(tool: SdkMcpTool[Any]) -> dict[str, Any]:
    """Return the JSON schema the SDK lists for *tool*."""
    return _build_input_schema(tool)


def build_meta(tool: SdkMcpTool[Any]) -> dict[str, Any] | None:
    """Return the ``_meta`` the SDK lists for *tool*."""
    return _build_meta(tool)


def convert_tool_content(content: list[dict[str, Any]]) -> list[Any]:
    """Map a tool handler's content blocks like the SDK's own server."""
    return _convert_tool_content(content)


def tool_error_result(message: str) -> CallToolResult:
    """Return the SDK's error result for a failed tool call."""
    return _tool_error_result(message)


def sanitize_project_path(path: str) -> str:
    """Return the SDK's project-directory name of a native path."""
    return _sanitize_path(path)


def _connected_query(client: ClaudeSDKClient) -> Query:
    """Return the control protocol of a connected *client*."""
    query: Query | None = client._query  # pyright: ignore[reportPrivateUsage] -- the SDK keeps the connected control protocol private
    if query is None:
        raise RuntimeError("Claude client is not connected")
    return query


def add_sdk_server(
    client: ClaudeSDKClient, name: str, instance: Server[Any, Any]
) -> None:
    """Serve an in-process MCP server *instance* to a connected client's CLI."""
    query = _connected_query(client)
    query.sdk_mcp_servers[name] = instance
    query._sdk_mcp_bridges[name] = SdkMcpBridge(name, instance)  # pyright: ignore[reportPrivateUsage] -- no public API adds a server to a connected client


async def _control(client: ClaudeSDKClient, request: dict[str, Any]) -> dict[str, Any]:
    """Send the CLI a control request the SDK has no method for."""
    return await _connected_query(client)._send_control_request(  # pyright: ignore[reportPrivateUsage] -- no public API sends mcp_set_servers or cancel_async_message
        request
    )


async def set_mcp_servers(
    client: ClaudeSDKClient, servers: dict[str, dict[str, Any]]
) -> None:
    """Make the CLI (re)connect exactly *servers* (re-reading their tools)."""
    await _control(client, {"subtype": "mcp_set_servers", "servers": servers})


async def cancel_queued_message(client: ClaudeSDKClient, message_uuid: str) -> bool:
    """Take a user message back; False when the CLI has given it to the model."""
    response = await _control(
        client, {"subtype": "cancel_async_message", "message_uuid": message_uuid}
    )
    return response.get("cancelled") is True
