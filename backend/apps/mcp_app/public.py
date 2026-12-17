"""The MCP server for clients outside OpenCuria (Claude, Claude Code, Cursor).

It offers the workspace agents' tools for a user in all of their
organizations: every tool takes an optional ``organization`` argument, calls
act in the organization the arguments name (:mod:`.tenancy`), list tools
merge all organizations and tools without an object answer per
organization. Contracts lose what only fits an agent in its own workspace
(``ToolContract.public``). The client asks its user before each call, so
OpenCuria's approval rules do not apply; admin rights count per organization.
One stateless server serves every caller: the HTTP layer (:mod:`.http`)
authenticates the request and puts the :class:`Principal` into the request
scope, where the handlers read it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast

import structlog
from asgiref.sync import sync_to_async
from mcp.server.lowlevel import Server
from mcp.types import CallToolResult, Tool
from pydantic import JsonValue

from . import tenancy
from .context import OrganizationRole, Principal, ToolContext
from .errors import ToolError
from .registry import Merge, ToolArgs, ToolResult, ToolSpec
from .schema import ORGANIZATION, JsonSchema
from .server import SERVER_NAME, error_result, invalid_arguments, outcome
from .tools import TOOLS

log = structlog.get_logger(__name__)

#: ASGI scope key under which the HTTP layer hands over the caller.
PRINCIPAL_SCOPE_KEY = "opencuria.mcp_principal"

INSTRUCTIONS = """\
OpenCuria runs AI coding agents in isolated workspaces (VMs). A chat is a \
conversation with an agent inside one workspace; the agent works \
asynchronously.
- Start with opencuria_context to see the user's organizations, their role \
in each and which engines are connected.
- Refer to workspaces, plugins, skills and scheduled tasks by ID or exact \
name; their organization follows from them. Lists cover every organization \
and name each item's organization. Pass organization only when a name exists \
in several organizations or to create something when the user belongs to \
several.
- To delegate work: chat_start (or chat_send), then chat_read with \
wait_seconds until the agent is idle; answer its questions with chat_respond.
- Plugins bundle skills (Markdown instructions) and MCP servers (tools) and \
are enabled per workspace: agents in a workspace get them with their next \
step. Skills can also be selected per chat or scheduled task.
"""

#: Paging keys of list results, recomputed after merging organizations.
_PAGE_KEYS = frozenset({"total", "returned", "has_more", "next_offset"})


def _with_organization(schema: JsonSchema) -> JsonSchema:
    """Return *schema* with the optional ``organization`` argument."""
    properties = schema.get("properties")
    merged: dict[str, JsonValue] = {
        **(properties if isinstance(properties, dict) else {}),
        "organization": ORGANIZATION,
    }
    return {**schema, "properties": merged}


def public_tools(principal: Principal) -> list[ToolSpec]:
    """Return the public contracts *principal* sees, with ``organization``.

    Users who administer any organization see admin contracts; calls check
    the role in the organization they act in.
    """
    admin = principal.is_admin_anywhere
    return [
        replace(spec, input_schema=_with_organization(spec.input_schema))
        for tool in TOOLS
        if (spec := tool.for_public(admin=admin))
    ]


def _label(organization: OrganizationRole, *, role: bool = False) -> dict[str, Any]:
    label: dict[str, Any] = {
        "organization_id": organization.organization_id,
        "name": organization.name,
    }
    if role:
        label["role"] = organization.role
    return label


def _require_role(spec: ToolSpec, ctx: ToolContext, args: ToolArgs) -> None:
    """Refuse admin tools and arguments where the user is no admin."""
    if ctx.is_admin:
        return
    if spec.admin_only:
        ctx.require_admin(f"use {spec.name}")
    passed = sorted(spec.admin_arguments() & set(args))
    if passed:
        ctx.require_admin(f"pass {', '.join(passed)} to {spec.name}")


async def _run(
    principal: Principal,
    spec: ToolSpec,
    organization: OrganizationRole,
    args: ToolArgs,
) -> ToolResult:
    """Run the handler in *organization* after checking the user's role there."""
    ctx = principal.context(organization)
    _require_role(spec, ctx, args)
    log.info(
        "mcp_public_tool_call",
        tool=spec.name,
        user_id=principal.user.id,
        credential=principal.credential,
        organization_id=str(organization.organization_id),
    )
    return await spec.handler(ctx, dict(args))


def _order_key(value: object, *, descending: bool) -> tuple[bool, object]:
    """Sort key of a merged list item: strings case-insensitively, gaps last."""
    present = value is not None
    folded = value.casefold() if isinstance(value, str) else value
    return (present if descending else not present), folded if present else 0


async def _merged(
    principal: Principal,
    spec: ToolSpec,
    merge: Merge,
    organizations: tuple[OrganizationRole, ...],
    args: ToolArgs,
) -> ToolResult:
    """List the items of every organization as one list, paged after merging.

    Each organization yields its first ``offset + limit`` items, enough for
    the requested page of the merged list; every item names its organization.
    """
    properties = spec.input_schema.get("properties")
    limit_schema = properties.get("limit") if isinstance(properties, dict) else None
    default = limit_schema.get("default") if isinstance(limit_schema, dict) else None
    limit = int(args.get("limit", default if isinstance(default, int) else 50))
    offset = int(args.get("offset", 0))
    window = {**args, "limit": offset + limit, "offset": 0}
    rows: list[dict[str, Any]] = []
    total = 0
    extras: dict[str, Any] = {}
    for organization in organizations:
        result = await _run(principal, spec, organization, window)
        total += int(result.get("total", 0))
        rows.extend(
            {**row, "organization": _label(organization)} for row in result[merge.field]
        )
        for key, value in result.items():
            if key != merge.field and key not in _PAGE_KEYS:
                extras.setdefault(key, value)
    if merge.sort_key:
        rows.sort(
            key=lambda row: _order_key(
                row.get(merge.sort_key), descending=merge.descending
            ),
            reverse=merge.descending,
        )
    page = rows[offset : offset + limit]
    has_more = offset + len(page) < total
    meta: dict[str, Any] = {"total": total, "returned": len(page), "has_more": has_more}
    if has_more:
        meta["next_offset"] = offset + len(page)
    return {merge.field: page, **meta, **extras}


async def _grouped(
    principal: Principal,
    spec: ToolSpec,
    organizations: tuple[OrganizationRole, ...],
    args: ToolArgs,
) -> ToolResult:
    """Answer per organization; ``Tenancy.shared`` keys appear once."""
    shared: dict[str, Any] = {}
    groups: list[dict[str, Any]] = []
    for organization in organizations:
        result = await _run(principal, spec, organization, args)
        for key in spec.tenancy.shared:
            if key in result:
                shared.setdefault(key, result.pop(key))
        groups.append({**result, "organization": _label(organization, role=True)})
    data: dict[str, Any] = {**shared, "organizations": groups}
    if not groups:
        data["note"] = (
            "The user belongs to no organization yet; they create one in OpenCuria."
        )
    return data


async def _dispatch(
    principal: Principal, spec: ToolSpec, args: ToolArgs, chosen: str | None
) -> ToolResult:
    """Run one call in the organizations it acts in and shape the result."""
    found = await sync_to_async(tenancy.targets)(principal, spec, args, chosen)
    merge = spec.tenancy.merge
    if merge is not None:
        return await _merged(principal, spec, merge, found.organizations, args)
    if spec.tenancy.grouped and found.spread:
        return await _grouped(principal, spec, found.organizations, args)
    (organization,) = found.organizations
    result = await _run(principal, spec, organization, args)
    if spec.tenancy.grouped:
        result["organization"] = _label(organization, role=True)
    return result


async def call_public_tool(
    principal: Principal, name: str, arguments: dict[str, Any] | None
) -> CallToolResult:
    """Validate and run one call of a client outside OpenCuria."""
    spec = next((tool for tool in public_tools(principal) if tool.name == name), None)
    if spec is None:
        return error_result(f"Unknown tool '{name}'.")
    args = dict(arguments or {})
    invalid = invalid_arguments(spec, args)
    if invalid is not None:
        return invalid
    chosen = args.pop("organization", None)
    return await outcome(
        name,
        _dispatch(principal, spec, args, chosen),
        user_id=principal.user.id,
        credential=principal.credential,
    )


def principal_of(server: Server) -> Principal:
    """Return the caller of the request *server* handles now.

    Raises:
        ToolError: Outside an authenticated HTTP request (never in practice:
            the HTTP layer refuses those before the server runs).
    """
    request = server.request_context.request
    scope: object = getattr(request, "scope", None)
    principal = (
        cast("Mapping[str, object]", scope).get(PRINCIPAL_SCOPE_KEY)
        if isinstance(scope, Mapping)
        else None
    )
    if not isinstance(principal, Principal):
        raise ToolError("The request is not authenticated.")
    return principal


def create_public_server() -> Server:
    """Create the stateless server every public HTTP request runs on."""
    server: Server = Server(SERVER_NAME, instructions=INSTRUCTIONS)

    @server.list_tools()
    async def _list_tools() -> list[Tool]:
        return [spec.to_mcp() for spec in public_tools(principal_of(server))]

    @server.call_tool(validate_input=False)
    async def _call_tool(name: str, arguments: dict[str, Any] | None) -> CallToolResult:
        return await call_public_tool(principal_of(server), name, arguments)

    return server
