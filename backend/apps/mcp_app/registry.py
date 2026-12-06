"""Declarative tool specifications and their registration decorator."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import KW_ONLY, dataclass, field, fields, replace
from typing import Any

from mcp.types import Tool, ToolAnnotations
from pydantic import JsonValue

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

#: Returns why a call needs the user's approval, or None. Runs synchronously
#: (it may query the database) before the handler; the harness then asks the
#: user through its permission flow. Reasons name what the call does with
#: identifiers and plugin commands, never prompts or secret values.
ApprovalRule = Callable[[ToolContext, ToolArgs], str | None]


@dataclass(frozen=True)
class ToolContract:
    """The model-facing contract of one MCP tool, declared with its handler.

    Members never see what only organization admins may do: ``admin_only``
    tools are hidden from them, and ``member_description`` /
    ``member_schema`` replace a contract that offers admin-only arguments.
    ``approval`` marks high-impact calls the user must approve: they move
    secrets or control out of the agent's workspace or chat.
    """

    name: str
    _: KW_ONLY
    title: str
    description: str
    input_schema: InputSchema
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    admin_only: bool = False
    member_description: str | None = None
    member_schema: InputSchema | None = None
    approval: ApprovalRule | None = None

    def bind(self, handler: ToolHandler) -> ToolSpec:
        """Return the registered tool: this contract (docs dedented) and *handler*."""
        declared = {item.name: getattr(self, item.name) for item in fields(self)}
        declared["description"] = inspect.cleandoc(self.description)
        if self.member_description:
            declared["member_description"] = inspect.cleandoc(self.member_description)
        return ToolSpec(handler=handler, **declared)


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
                openWorldHint=False,
            ),
        )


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
