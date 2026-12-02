"""MCP tool discovery, schema validation and the harness tool adapter."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

import mcp.types as types
from mcp.client.session import ClientSession
from pydantic import BaseModel, ConfigDict

from apps.harness.tool_names import TOOL_NAME_RE, mcp_tool_name
from apps.harness.tools.base import Tool, ToolContext, ToolError, ToolResult

#: Discovery caps (fail-closed, bounded memory).
MAX_DISCOVERY_PAGES = 1000


MAX_TOOLS_PER_SERVER = 256


MAX_SCHEMA_SERIALIZED_BYTES = 256 * 1024


class McpServerHealthError(RuntimeError):
    """Raised when a server cannot be discovered/used (skipped, not fatal)."""


class McpToolConnection(Protocol):
    """The server connection an :class:`McpTool` proxies its calls to."""

    async def approval_reason(
        self, tool: str, arguments: dict[str, Any]
    ) -> str | None: ...

    async def call_tool(
        self, original_name: str, args: dict[str, Any]
    ) -> ToolResult: ...


class _AllowExtraArgs(BaseModel):
    """Container validating raw MCP args without lossy type mapping."""

    model_config = ConfigDict(extra="allow")


def validate_mcp_args(input_schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Validate *args* against the original MCP input schema.

    Uses ``jsonschema`` (an explicit backend dependency) without
    translating the schema into Pydantic types, so no constraint is
    lost. Raises :class:`ToolError` on violations.
    """
    import jsonschema

    try:
        jsonschema.validate(instance=args, schema=input_schema or {"type": "object"})
    except (
        jsonschema.ValidationError,
        jsonschema.SchemaError,
    ) as exc:
        raise ToolError(f"Invalid arguments: {exc.message}", tool="") from exc


@dataclass
class DiscoveredMcpTool:
    """One discovered MCP tool with its original schema."""

    name: str  # original MCP tool name (for call_tool)
    namespaced_name: str  # provider-facing name (permission_key)
    description: str
    input_schema: dict[str, Any]
    title: str
    annotations: dict[str, Any] | None = None


class McpTool(Tool):
    """Harness tool proxying one MCP server tool.

    The provider-facing schema is the *original* MCP ``inputSchema``
    (never a lossy Pydantic translation); ``args_schema`` stays an
    ``extra='allow'`` container so registry dispatch still validates.
    """

    def __init__(
        self,
        *,
        namespaced_name: str,
        original_name: str,
        description: str,
        input_schema: dict[str, Any],
        connection: McpToolConnection,
        title_text: str,
        annotations: dict[str, Any] | None = None,
    ) -> None:
        self.name = namespaced_name
        self.description = description or f"MCP tool {original_name}"
        self.args_schema = _AllowExtraArgs
        self.permission_key = namespaced_name
        self.truncate_direction = "head"
        self.original_name = original_name
        self.input_schema = dict(input_schema or {"type": "object"})
        self.annotations = annotations
        self._connection = connection
        self._title_text = title_text
        self.omit_tools_from = tuple(
            getattr(connection, "tool_policy", {}).get("omit_tools_from", [])
        )
        self.native_mcp_server = (
            "opencuria_"
            + getattr(connection, "plugin_slug", "managed").replace("-", "_")
            + "_"
            + getattr(connection, "server_slug", "tools").replace("-", "_")
        )
        self.execution_tool = original_name in getattr(
            connection, "tool_policy", {}
        ).get("execution_tools", [])

    async def approval_reason(self, args: dict[str, Any]) -> str | None:
        """Ask the server whether this call needs the user's approval."""
        return await self._connection.approval_reason(self.original_name, args)

    def title(self, args: BaseModel) -> str:
        """Return the Plugin / Server / Tool title for permission UI."""
        if self.execution_tool:
            value = getattr(args, "title", "")
            if isinstance(value, str) and value.strip():
                return value.strip()[:80]
        return self._title_text

    def parameters_schema(self) -> dict[str, Any]:
        """Return the original MCP input schema for provider payloads."""
        return dict(self.input_schema)

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """Validate raw args and proxy the call to the MCP server."""
        if isinstance(args, BaseModel):
            raw = dict(args.model_dump())
        elif isinstance(args, dict):
            raw = dict(args)
        else:
            raise ToolError(f"Invalid arguments for tool '{self.name}'", tool=self.name)
        validate_mcp_args(self.input_schema, raw)
        try:
            return await self._connection.call_tool(self.original_name, raw)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                f"MCP tool '{self.original_name}' failed", tool=self.name
            ) from exc


def build_mcp_tool_title(plugin_name: str, server_name: str, tool_name: str) -> str:
    """Return the human title ``Plugin / Server / Tool``."""
    return f"{plugin_name} / {server_name} / {tool_name}"


def check_name_collisions(
    namespaced: list[str], *, existing: list[str] | None = None
) -> None:
    """Fail closed on duplicate or core-overwriting namespaced names.

    The run-scoped :class:`McpRuntime` supplies names already claimed by
    core tools and earlier servers; a collision skips the current server
    instead of failing the whole run.
    """
    seen: set[str] = set()
    core = {name.strip().lower() for name in (existing or [])}
    for name in namespaced:
        lowered = name.strip().lower()
        if lowered in seen:
            raise McpServerHealthError(f"Duplicate MCP tool name: {name}")
        if lowered in core:
            raise McpServerHealthError(f"MCP tool name overwrites a core tool: {name}")
        seen.add(lowered)


def check_input_schema(schema: dict[str, Any]) -> None:
    """Validate an MCP ``inputSchema`` at discovery (fail-closed).

    An invalid schema skips the whole server (see ``open``): never fall
    back to a permissive object schema, which would widen the tool.
    """
    import jsonschema

    try:
        jsonschema.validators.validator_for(schema).check_schema(schema)
    except (jsonschema.SchemaError, jsonschema.ValidationError) as exc:
        raise McpServerHealthError("MCP tool schema is invalid") from exc
    if not isinstance(schema, dict) or schema.get("type", "object") != "object":
        raise McpServerHealthError("MCP tool schema must be an object schema")


async def discover_tools(
    session: ClientSession, *, server_desc: str = ""
) -> list[types.Tool]:
    """Paginate ``list_tools`` with cursor + duplicate guards and caps."""
    collected: list[types.Tool] = []
    seen_cursors: set[str] = set()
    cursor: str | None = None
    for _ in range(MAX_DISCOVERY_PAGES):
        try:
            page = await session.list_tools(cursor=cursor)
        except Exception as exc:
            # Secret-free on purpose: the chained exception (``from
            # exc``) keeps the traceback for debugging, but the health
            # message itself only carries the exception *type* — remote
            # error text may echo request data.
            raise McpServerHealthError(
                "MCP discovery failed for "
                f"{server_desc or 'server'}: {type(exc).__name__}"
            ) from exc
        tools = list(page.tools or [])
        for tool in tools:
            try:
                serialized = json.dumps(tool.inputSchema or {}).encode("utf-8")
            except Exception:  # pragma: no cover -- defensive
                serialized = b"{}"
            if len(serialized) > MAX_SCHEMA_SERIALIZED_BYTES:
                raise McpServerHealthError(
                    f"MCP tool '{tool.name}' schema exceeds "
                    f"{MAX_SCHEMA_SERIALIZED_BYTES} bytes"
                )
            collected.append(tool)
            if len(collected) > MAX_TOOLS_PER_SERVER:
                raise McpServerHealthError(
                    f"MCP server {server_desc or ''} exposes more than "
                    f"{MAX_TOOLS_PER_SERVER} tools"
                )
        cursor = getattr(page, "nextCursor", None)
        if not cursor:
            return collected
        if cursor in seen_cursors:
            raise McpServerHealthError(
                f"MCP discovery cursor repeated for {server_desc or 'server'}"
            )
        seen_cursors.add(cursor)
    raise McpServerHealthError(
        f"MCP discovery exceeded {MAX_DISCOVERY_PAGES} pages "
        f"for {server_desc or 'server'}"
    )


def describe_tools(
    raw_tools: list[types.Tool],
    *,
    plugin_slug: str,
    plugin_name: str,
    server_slug: str,
    server_name: str,
) -> list[DiscoveredMcpTool]:
    """Validate discovered tools and namespace them for one server."""
    discovered: list[DiscoveredMcpTool] = []
    for tool in raw_tools:
        try:
            schema = dict(tool.inputSchema or {"type": "object"})
        except Exception as exc:
            raise McpServerHealthError(
                f"MCP tool '{tool.name}' has an invalid schema"
            ) from exc
        check_input_schema(schema)
        namespaced = mcp_tool_name(plugin_slug, server_slug, tool.name)
        if not TOOL_NAME_RE.match(namespaced):
            raise McpServerHealthError(
                f"MCP tool name out of range after namespacing: {namespaced}"
            )
        discovered.append(
            DiscoveredMcpTool(
                name=tool.name,
                namespaced_name=namespaced,
                description=tool.description or "",
                input_schema=schema,
                title=build_mcp_tool_title(plugin_name, server_name, tool.name),
                annotations=(
                    tool.annotations.model_dump(exclude_none=True)
                    if tool.annotations is not None
                    else None
                ),
            )
        )
    return discovered
