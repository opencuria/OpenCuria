"""MCP tool discovery, schema validation and the harness tool adapter."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import jsonschema
import mcp.types as types
from jsonschema.validators import validator_for
from mcp.client.session import ClientSession
from pydantic import BaseModel, ConfigDict
from typing_extensions import override

from apps.harness.json_types import is_array
from apps.harness.permissions.approvals import Approval
from apps.harness.tool_names import TOOL_NAME_RE, mcp_tool_name
from apps.harness.tools.base import Tool, ToolContext, ToolError, ToolResult

#: Discovery caps (fail-closed, bounded memory).
MAX_DISCOVERY_PAGES = 1000


MAX_TOOLS_PER_SERVER = 256


MAX_SCHEMA_SERIALIZED_BYTES = 256 * 1024


class McpServerHealthError(RuntimeError):
    """Raised when a server cannot be discovered/used (skipped, not fatal)."""


def _names(value: object) -> tuple[str, ...] | None:
    """Return the names of a policy list, or None when it is not a list."""
    if not is_array(value):
        return None
    return tuple(str(item) for item in value)


@dataclass(frozen=True)
class ToolPolicy:
    """Typed view of a server's ``tool_policy`` (validated by the plugins app).

    ``exposed_tools``/``desktop_tools`` of None mean "all tools";
    ``hidden_tools`` are never exposed, whether discovered or not.
    """

    exposed_tools: tuple[str, ...] | None = None
    hidden_tools: tuple[str, ...] = ()
    internal_tools: tuple[str, ...] = ()
    desktop_tools: tuple[str, ...] | None = None
    execution_tools: tuple[str, ...] = ()
    omit_tools_from: tuple[str, ...] = ()
    on_run_end: str = ""
    desktop_kind: str = "mcp"
    exclusive_input: bool = False
    #: The server drives the workspace's shared browser (started on demand).
    shared_browser: bool = False

    @classmethod
    def of(cls, raw: Mapping[str, object]) -> ToolPolicy:
        """Read *raw* (the stored policy dict); unknown shapes count as unset."""
        on_run_end = raw.get("on_run_end")
        desktop_kind = raw.get("desktop_kind")
        return cls(
            exposed_tools=_names(raw.get("exposed_tools")),
            hidden_tools=_names(raw.get("hidden_tools")) or (),
            internal_tools=_names(raw.get("internal_tools")) or (),
            desktop_tools=_names(raw.get("desktop_tools")),
            execution_tools=_names(raw.get("execution_tools")) or (),
            omit_tools_from=_names(raw.get("omit_tools_from")) or (),
            on_run_end=on_run_end if isinstance(on_run_end, str) else "",
            desktop_kind=desktop_kind if isinstance(desktop_kind, str) else "mcp",
            exclusive_input=bool(raw.get("exclusive_input")),
            shared_browser=bool(raw.get("shared_browser")),
        )


class McpToolConnection(Protocol):
    """The server connection an :class:`McpTool` proxies its calls to."""

    @property
    def plugin_slug(self) -> str:
        """Slug of the server's plugin."""
        ...

    @property
    def server_slug(self) -> str:
        """Slug of the server."""
        ...

    @property
    def tool_policy(self) -> Mapping[str, object]:
        """The server's stored tool policy."""
        ...

    async def approval(self, tool: str, arguments: dict[str, Any]) -> Approval | None:
        """Return what the user must approve before *tool* gets *arguments*."""
        ...

    async def call_tool(self, original_name: str, args: dict[str, Any]) -> ToolResult:
        """Call the server tool *original_name*."""
        ...


class _AllowExtraArgs(BaseModel):
    """Container validating raw MCP args without lossy type mapping."""

    model_config = ConfigDict(extra="allow")


def validate_mcp_args(input_schema: dict[str, Any], args: dict[str, Any]) -> None:
    """Validate *args* against the original MCP input schema.

    Uses ``jsonschema`` (an explicit backend dependency) without
    translating the schema into Pydantic types, so no constraint is
    lost. Raises :class:`ToolError` on violations.
    """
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


class McpTool(Tool[_AllowExtraArgs]):
    """Harness tool proxying one MCP server tool.

    The provider-facing schema is the *original* MCP ``inputSchema``
    (never a lossy Pydantic translation); ``args_schema`` stays an
    ``extra='allow'`` container so registry dispatch still validates.
    """

    args_schema = _AllowExtraArgs

    def __init__(self, tool: DiscoveredMcpTool, connection: McpToolConnection) -> None:
        policy = ToolPolicy.of(connection.tool_policy)
        self.name = tool.namespaced_name
        self.description = tool.description or f"MCP tool {tool.name}"
        self.permission_key = tool.namespaced_name
        self.truncate_direction = "head"
        self.original_name = tool.name
        self.input_schema = dict(tool.input_schema or {"type": "object"})
        self.annotations = tool.annotations
        self._connection = connection
        self._title_text = tool.title
        self.omit_tools_from = policy.omit_tools_from
        self.native_mcp_server = (
            "opencuria_"
            + connection.plugin_slug.replace("-", "_")
            + "_"
            + connection.server_slug.replace("-", "_")
        )
        self.execution_tool = tool.name in policy.execution_tools

    @override
    async def approval(self, args: dict[str, Any]) -> Approval | None:
        """Ask the server whether this call needs the user's approval."""
        return await self._connection.approval(self.original_name, args)

    @override
    def title(self, args: _AllowExtraArgs, /) -> str:
        """Return the Plugin / Server / Tool title for permission UI."""
        if self.execution_tool:
            value = getattr(args, "title", "")
            if isinstance(value, str) and value.strip():
                return value.strip()[:80]
        return self._title_text

    @override
    def parameters_schema(self) -> dict[str, Any]:
        """Return the original MCP input schema for provider payloads."""
        return dict(self.input_schema)

    @override
    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """Validate raw args and proxy the call to the MCP server."""
        raw = args.model_dump() if isinstance(args, BaseModel) else dict(args)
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
    try:
        validator_for(schema).check_schema(schema)
    except (jsonschema.SchemaError, jsonschema.ValidationError) as exc:
        raise McpServerHealthError("MCP tool schema is invalid") from exc
    if schema.get("type", "object") != "object":
        raise McpServerHealthError("MCP tool schema must be an object schema")


async def _list_page(
    session: ClientSession, cursor: str | None, server_desc: str
) -> types.ListToolsResult:
    """Fetch one ``tools/list`` page (the first one without params)."""
    params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
    try:
        return await session.list_tools(params=params)
    except Exception as exc:
        # Secret-free on purpose: the chained exception (``from exc``) keeps
        # the traceback for debugging, but the health message itself only
        # carries the exception *type* — remote error text may echo request
        # data.
        raise McpServerHealthError(
            f"MCP discovery failed for {server_desc or 'server'}: {type(exc).__name__}"
        ) from exc


def _check_tool(tool: types.Tool, collected: int, server_desc: str) -> None:
    """Enforce the schema size and tool count caps for one more tool."""
    serialized = json.dumps(tool.inputSchema or {}).encode("utf-8")
    if len(serialized) > MAX_SCHEMA_SERIALIZED_BYTES:
        raise McpServerHealthError(
            f"MCP tool '{tool.name}' schema exceeds {MAX_SCHEMA_SERIALIZED_BYTES} bytes"
        )
    if collected + 1 > MAX_TOOLS_PER_SERVER:
        raise McpServerHealthError(
            f"MCP server {server_desc} exposes more than {MAX_TOOLS_PER_SERVER} tools"
        )


async def discover_tools(
    session: ClientSession, *, server_desc: str = ""
) -> list[types.Tool]:
    """Paginate ``list_tools`` with cursor + duplicate guards and caps."""
    collected: list[types.Tool] = []
    seen_cursors: set[str] = set()
    cursor: str | None = None
    for _ in range(MAX_DISCOVERY_PAGES):
        page = await _list_page(session, cursor, server_desc)
        for tool in page.tools:
            _check_tool(tool, len(collected), server_desc)
            collected.append(tool)
        cursor = page.nextCursor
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
        schema = dict(tool.inputSchema or {"type": "object"})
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
