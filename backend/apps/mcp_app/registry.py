"""Declarative tool specifications and their registration decorator.

A tool serves two surfaces: workspace agents in-process and clients outside
OpenCuria over the public HTTP endpoint. ``public`` replaces what only fits
an agent in its own workspace; ``tenancy`` tells the public server which
organization a call acts in.
"""

from __future__ import annotations

import inspect
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import KW_ONLY, dataclass, field, fields, replace
from typing import Any

from mcp.types import Tool, ToolAnnotations
from pydantic import JsonValue

from apps.harness.permissions.approvals import Approval

from .context import ToolContext

#: A tool's JSON Schema (``schema`` builds them; registry and schema are
#: independent siblings, so both spell the type).
InputSchema = dict[str, JsonValue]

#: Tool arguments after validation against the tool's input schema: every
#: key and value type is the one the schema declares.
ToolArgs = dict[str, Any]

#: A JSON-serializable tool result (``results.json_safe`` converts UUIDs,
#: datetimes and decimals at the server boundary).
ToolResult = dict[str, Any]

#: Handlers receive the caller context and validated arguments and return a
#: JSON-serializable dict; expected failures raise ``ToolError``.
ToolHandler = Callable[[ToolContext, ToolArgs], Awaitable[ToolResult]]

#: Returns what the user must approve before a call, or None. Runs synchronously
#: (it may query the database) before the handler; the harness then asks the
#: user through its permission flow. Reasons name what the call does with
#: identifiers and plugin commands, never prompts or secret values. Without a
#: ``subject`` the answer covers calls with these exact arguments alone.
ApprovalRule = Callable[[ToolContext, ToolArgs], Approval | None]


def exactly(args: ToolArgs, *ids: uuid.UUID) -> str:
    """Return the subject of an approval for *args*, whose names mean *ids* today."""
    return json.dumps([args, *map(str, ids)], sort_keys=True)


@dataclass(frozen=True)
class Merge:
    """A list tool: without an organization it lists all of them as one list.

    ``field`` holds the items; ``sort_key`` names the item key they are
    sorted by ("" keeps the organizations' order, each one's items in their
    order) and ``descending`` its direction.
    """

    field: str
    sort_key: str = ""
    descending: bool = False


@dataclass(frozen=True)
class Tenancy:
    """How the public server finds the organization a call acts in.

    ``refs`` are the arguments naming an object (ID or name), by priority:
    the call acts in that object's organization. Without one, ``merge`` lists
    every organization's items as one list and ``grouped`` answers per
    organization, with the ``shared`` result keys once; other tools need the
    ``organization`` argument when the user belongs to several.
    """

    refs: tuple[str, ...] = ()
    merge: Merge | None = None
    grouped: bool = False
    shared: tuple[str, ...] = ()


@dataclass(frozen=True)
class PublicVariant:
    """What a tool says and takes on the public server, if that differs.

    Clients outside OpenCuria have no workspace of their own, no "next step"
    and nobody who approves calls for them. Unset fields keep the in-process
    contract; a tool with member variants sets both member fields when it
    sets the admin ones.
    """

    description: str | None = None
    member_description: str | None = None
    input_schema: InputSchema | None = None
    member_schema: InputSchema | None = None


@dataclass(frozen=True)
class ToolContract:
    """The model-facing contract of one MCP tool, declared with its handler.

    Members never see what only organization admins may do: ``admin_only``
    tools are hidden from them, and ``member_description`` /
    ``member_schema`` replace a contract that offers admin-only arguments.
    ``approval`` marks high-impact calls the user must approve: they move
    secrets or control out of the agent's workspace or chat. The public
    server asks no one: its clients ask their user before each call.
    ``destructive`` marks calls that delete, overwrite or interrupt;
    ``open_world`` calls that reach outside OpenCuria.
    """

    name: str
    _: KW_ONLY
    title: str
    description: str
    input_schema: InputSchema
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False
    admin_only: bool = False
    member_description: str | None = None
    member_schema: InputSchema | None = None
    approval: ApprovalRule | None = None
    tenancy: Tenancy = Tenancy()
    public: PublicVariant | None = None

    def bind(self, handler: ToolHandler) -> ToolSpec:
        """Return the registered tool: this contract (docs dedented) and *handler*."""
        declared = {item.name: getattr(self, item.name) for item in fields(self)}
        declared["description"] = inspect.cleandoc(self.description)
        if self.member_description:
            declared["member_description"] = inspect.cleandoc(self.member_description)
        if self.public is not None:
            declared["public"] = replace(
                self.public,
                description=_cleandoc(self.public.description),
                member_description=_cleandoc(self.public.member_description),
            )
        return ToolSpec(handler=handler, **declared)


def _cleandoc(text: str | None) -> str | None:
    return inspect.cleandoc(text) if text else text


@dataclass(frozen=True)
class ToolSpec(ToolContract):
    """One registered MCP tool: its contract and handler."""

    handler: ToolHandler = field(kw_only=True)

    def for_role(self, *, admin: bool) -> ToolSpec | None:
        """Return the contract a caller with this role gets, or None if hidden."""
        if admin:
            return self
        if self.admin_only:
            return None
        return replace(
            self,
            description=self.member_description or self.description,
            input_schema=self.member_schema or self.input_schema,
        )

    def for_public(self, *, admin: bool) -> ToolSpec | None:
        """Return the public server's contract for this role, or None if hidden.

        Admin descriptions and arguments show when the user administers any
        of their organizations; calls check the role in the call's one.
        """
        variant = self.public or PublicVariant()
        public = replace(
            self,
            description=variant.description or self.description,
            input_schema=variant.input_schema or self.input_schema,
            member_description=variant.member_description or self.member_description,
            member_schema=variant.member_schema or self.member_schema,
        )
        return public.for_role(admin=admin)

    def admin_arguments(self) -> frozenset[str]:
        """Return the arguments only organization admins may pass."""
        if self.member_schema is None:
            return frozenset()
        return frozenset(_properties(self.input_schema)) - frozenset(
            _properties(self.member_schema)
        )

    def to_mcp(self) -> Tool:
        """Return the ``tools/list`` entry including behavior annotations."""
        return Tool(
            name=self.name,
            title=self.title,
            description=self.description,
            inputSchema=self.input_schema,
            annotations=ToolAnnotations(
                title=self.title,
                readOnlyHint=self.read_only,
                destructiveHint=self.destructive,
                idempotentHint=self.idempotent or self.read_only,
                openWorldHint=self.open_world,
            ),
        )


def _properties(schema: InputSchema) -> list[str]:
    """Return the argument names of an object schema."""
    properties = schema.get("properties")
    return list(properties) if isinstance(properties, dict) else []


def registrar(
    target: list[ToolSpec],
) -> Callable[[ToolContract], Callable[[ToolHandler], ToolHandler]]:
    """Return a decorator that registers a handler under a contract in *target*."""

    def tool(contract: ToolContract) -> Callable[[ToolHandler], ToolHandler]:
        def decorate(handler: ToolHandler) -> ToolHandler:
            target.append(contract.bind(handler))
            return handler

        return decorate

    return tool
