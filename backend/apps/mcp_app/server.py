"""In-process MCP server bound to one workspace owner and organization.

``tools/call`` validates arguments against the tool's JSON Schema, runs the
handler and turns every expected failure into an ``isError`` result whose
text tells the model how to recover; the public server (:mod:`.public`)
shares this dispatch.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Sequence
from dataclasses import replace
from typing import Any

import jsonschema
import structlog
from asgiref.sync import sync_to_async
from mcp.server.lowlevel import Server
from mcp.types import CallToolResult, TextContent, Tool

from apps.harness.permissions.approvals import Approval
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
)

from .context import ToolContext
from .errors import ToolError
from .registry import ToolSpec, exactly
from .results import dump, json_safe_object
from .tools import TOOLS

log = structlog.get_logger(__name__)

SERVER_NAME = "opencuria"

INSTRUCTIONS = """\
OpenCuria runs AI coding agents in isolated workspaces (VMs). A chat is a \
conversation with an agent inside one workspace; the agent works \
asynchronously.
- Start with opencuria_context to see the organization, the user's role and \
which engines are connected.
- Refer to workspaces, plugins, skills and scheduled tasks by ID or exact name.
- To delegate work: chat_start (or chat_send), then chat_read with \
wait_seconds until the agent is idle; answer its questions with chat_respond.
- Plugins bundle skills (Markdown instructions) and MCP servers (tools) and \
are enabled per workspace. To give yourself a new tool, create a plugin with \
plugin_create: it is enabled in your workspace and its tools arrive with your \
next step. Skills can also be selected per chat or scheduled task.
"""


def error_result(message: str) -> CallToolResult:
    """Return an MCP tool execution error the model can act on."""
    return CallToolResult(
        content=[TextContent(type="text", text=f"Error: {message}")],
        isError=True,
    )


def success_result(result: dict[str, Any]) -> CallToolResult:
    """Return the handler result as JSON text plus structured content."""
    payload = json_safe_object(result)
    return CallToolResult(
        content=[TextContent(type="text", text=dump(payload))],
        structuredContent=payload,
        isError=False,
    )


def invalid_arguments(spec: ToolSpec, args: dict[str, Any]) -> CallToolResult | None:
    """Return the error result for arguments *spec*'s schema rejects, or None."""
    try:
        jsonschema.validate(args, spec.input_schema)
    except jsonschema.ValidationError as error:
        path = ".".join(str(part) for part in error.absolute_path)
        where = f" (argument '{path}')" if path else ""
        return error_result(
            f"Invalid arguments for {spec.name}{where}: {error.message}. "
            "Check the tool's input schema and retry."
        )
    return None


def _gap_hint(gaps: list[dict[str, Any]] | None) -> str:
    """Name the credentials a plugin selection is missing, if any."""
    if not gaps:
        return ""
    missing = ", ".join(
        f"{gap.get('service_name') or gap.get('key')} (for plugin "
        f"{gap.get('plugin_name') or gap.get('plugin_id')})"
        for gap in gaps
    )
    return (
        f" Missing credentials: {missing}. Give the plugin the value with "
        "plugin_update (the server's secrets) or attach a matching credential "
        "with workspace_update (credentials), then retry."
    )


def tools_for(ctx: ToolContext) -> list[ToolSpec]:
    """Return the tool contracts *ctx* may see and call.

    Members get no admin-only tools or arguments; handlers still enforce
    the admin role themselves.
    """
    return [spec for tool in TOOLS if (spec := tool.for_role(admin=ctx.is_admin))]


async def required_approval(
    ctx: ToolContext, name: str, arguments: dict[str, Any] | None
) -> Approval | None:
    """Return what *ctx*'s user must approve before this call, or None.

    The approval holds for this user alone: a workspace's members share its
    remembered approvals, but not what each may do. Unknown tools and invalid
    arguments need none: the call fails.
    """
    spec = next((tool for tool in tools_for(ctx) if tool.name == name), None)
    if spec is None or spec.approval is None:
        return None
    args = dict(arguments or {})
    try:
        jsonschema.validate(args, spec.input_schema)
    except jsonschema.ValidationError:
        return None
    approval = await sync_to_async(spec.approval)(ctx, args)
    if approval is None:
        return None
    call = [str(ctx.organization_id), name, approval.subject or exactly(args)]
    return replace(approval, subject=json.dumps([ctx.user.id, *call]))


#: Failures a handler raises on purpose or on bad input; they become tool
#: errors the model can act on.
_EXPECTED = (
    ToolError,
    NotFoundError,
    AuthenticationError,
    ConflictError,
    ServiceError,
    ValueError,
    KeyError,
)


def _failure(exc: Exception) -> str:
    """Return the model-facing message of an expected failure."""
    if isinstance(exc, ToolError):
        return exc.message
    if isinstance(exc, NotFoundError):
        return f"{exc.message}. It may have been deleted or is not yours."
    if isinstance(exc, AuthenticationError):
        return f"Not allowed: {exc.message}"
    if isinstance(exc, (ConflictError, ServiceError)):
        return exc.message + _gap_hint(getattr(exc, "gaps", None))
    return f"Invalid input: {exc}"


async def outcome(
    name: str, call: Awaitable[dict[str, Any]], **log_fields: object
) -> CallToolResult:
    """Await a tool handler and return its result or the model-facing error.

    Unexpected failures are logged with *log_fields* (never secrets).
    """
    try:
        result = await call
    except _EXPECTED as exc:
        return error_result(_failure(exc))
    except Exception:
        log.exception("mcp_tool_failed", tool=name, secret_safe=True, **log_fields)
        return error_result(
            f"{name} failed unexpectedly. The error was logged on the server; "
            "retry once, then report the problem to the user."
        )
    return success_result(result)


async def call_tool(
    ctx: ToolContext,
    name: str,
    arguments: dict[str, Any] | None,
    *,
    tools: Sequence[ToolSpec] | None = None,
) -> CallToolResult:
    """Validate and run one tool call within the owner's scope."""
    available = tools_for(ctx) if tools is None else tools
    spec = next((tool for tool in available if tool.name == name), None)
    if spec is None:
        return error_result(f"Unknown tool '{name}'.")
    args = dict(arguments or {})
    invalid = invalid_arguments(spec, args)
    if invalid is not None:
        return invalid
    return await outcome(
        name,
        spec.handler(ctx, args),
        organization_id=str(ctx.organization_id),
        user_id=ctx.user.id,
    )


def create_mcp_server(ctx: ToolContext) -> Server:
    """Create an MCP server instance bound to *ctx*."""
    server: Server = Server(SERVER_NAME, instructions=INSTRUCTIONS)

    @server.list_tools()
    async def _list_tools() -> list[Tool]:
        return [spec.to_mcp() for spec in tools_for(ctx)]

    @server.call_tool(validate_input=False)
    async def _call_tool(name: str, arguments: dict[str, Any] | None) -> CallToolResult:
        return await call_tool(ctx, name, arguments)

    return server
