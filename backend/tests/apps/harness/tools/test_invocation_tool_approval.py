"""Calls a tool marks for approval ask the user in every engine."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from claude_agent_sdk import PermissionResultAllow, ToolPermissionContext
from pydantic import BaseModel

from apps.harness.access.base import MissingAccessor
from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex.tools import ManagedToolInvoker
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.permissions.approvals import Approval
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.scopes import (
    is_permission_scope,
    permission_scope_matches,
)
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import Tool, ToolContext, ToolResult
from apps.harness.tools.invocation import (
    AuthorizedToolDispatcher,
    DispatchScope,
    PendingToolCall,
)
from tests.apps.harness.engines.claude.bridge_fixtures import (
    bridge_case,
    permission_decision,
    pre_hook,
)

REASON = "attach credentials 'Org deploy key' to workspace 'api'"


class AttachArgs(BaseModel):
    credentials: list[str] = []


class AttachTool(Tool[AttachArgs]):
    """Stands in for a built-in MCP tool with an approval rule."""

    name = "mcp_opencuria_mcp_workspace_update"
    original_name = "workspace_update"
    permission_key = "mcp_opencuria_mcp_workspace_update"
    description = "Attach credentials."
    args_schema = AttachArgs

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        #: Who acts, and on what: what the reason does not tell.
        self.subject = ""

    def title(self, args: AttachArgs, /) -> str:
        return "OpenCuria / workspace_update"

    async def approval(self, args: dict[str, Any]) -> Approval | None:
        return Approval(REASON, self.subject) if args.get("credentials") else None

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        self.calls.append(list(self.coerce_args(args).credentials))
        return ToolResult(output="ok")


def _registry(tool: AttachTool):
    registry = default_tool_registry()
    registry.register(tool)
    return registry


async def _dispatch(
    dispatcher: AuthorizedToolDispatcher, arguments: dict[str, Any], opts: RunOptions
):
    return await dispatcher._dispatch_tool_call(
        PendingToolCall("c1", AttachTool.name, arguments),
        DispatchScope(
            ctx=ToolContext(
                session_id="s",
                workspace_id="w",
                accessor=MissingAccessor("w"),
                agent_name="build",
                registry=dispatcher.tools,
            ),
            agent=get_agent("build"),
            mode="build",
            opts=opts,
            depth=0,
            max_depth=1,
        ),
        step=1,
    )


@pytest.mark.parametrize("engine", ["native", "codex"])
async def test_approval_turns_an_allowed_call_into_an_ask(engine: str) -> None:
    tool = AttachTool()
    asked: list[dict[str, Any]] = []
    answer = "reject"

    async def permission(**kwargs: Any) -> str:
        asked.append(kwargs)
        return answer

    async def drop(_event: dict[str, Any]) -> None:
        return None

    dispatcher = (
        AuthorizedToolDispatcher(tools=_registry(tool), accessor=MissingAccessor("w"))
        if engine == "native"
        else ManagedToolInvoker(_registry(tool), MissingAccessor("w"), drop)
    )
    opts = RunOptions(session_id="s", workspace_id="w", on_permission=permission)

    await _dispatch(dispatcher, {"credentials": []}, opts)
    assert asked == []
    assert tool.calls == [[]]

    await _dispatch(dispatcher, {"credentials": ["Org deploy key"]}, opts)
    assert tool.calls == [[]]
    assert asked[0]["action"] == f"workspace_update: {REASON}"
    assert asked[0]["title"].endswith(REASON)

    answer = "once"
    await _dispatch(dispatcher, {"credentials": ["Org deploy key"]}, opts)
    assert tool.calls == [[], ["Org deploy key"]]


@pytest.mark.parametrize("engine", ["native", "codex"])
async def test_an_answer_covers_only_what_was_approved(engine: str) -> None:
    """The text alone does not tell who acts, or arguments it leaves out."""
    tool = AttachTool()
    asked: list[dict[str, Any]] = []

    async def permission(**kwargs: Any) -> str:
        asked.append(kwargs)
        return "once"

    async def drop(_event: dict[str, Any]) -> None:
        return None

    dispatcher = (
        AuthorizedToolDispatcher(tools=_registry(tool), accessor=MissingAccessor("w"))
        if engine == "native"
        else ManagedToolInvoker(_registry(tool), MissingAccessor("w"), drop)
    )
    opts = RunOptions(session_id="s", workspace_id="w", on_permission=permission)
    for subject in ("member", "member", "admin"):
        tool.subject = subject
        await _dispatch(dispatcher, {"credentials": ["key"]}, opts)

    assert len(tool.calls) == 3
    first, second = asked
    assert first["action"] == second["action"] == f"workspace_update: {REASON}"
    scopes = [first["permission_action"], second["permission_action"]]
    assert all(is_permission_scope(scope) for scope in scopes)
    assert not permission_scope_matches(*scopes)
    assert "admin" not in str(asked)


async def test_deny_rules_still_win_over_approval() -> None:
    tool = AttachTool()
    asked: list[dict[str, Any]] = []

    async def permission(**kwargs: Any) -> str:
        asked.append(kwargs)
        return "once"

    dispatcher = AuthorizedToolDispatcher(
        tools=_registry(tool),
        accessor=None,
        evaluator=PermissionEvaluator(global_rules={tool.permission_key: "deny"}),
    )
    await _dispatch(
        dispatcher,
        {"credentials": ["Org deploy key"]},
        RunOptions(on_permission=permission),
    )
    assert asked == []
    assert tool.calls == []


async def test_claude_bridge_asks_for_approval_and_dispatches_once_approved(
    fake_accessor,
) -> None:
    tool = AttachTool()
    asked: list[dict[str, Any]] = []

    async def approve(**kwargs: Any) -> str:
        asked.append(kwargs)
        return "once"

    engine, bridge, _options, _events = bridge_case(
        fake_accessor, on_permission=approve, registry=_registry(tool)
    )
    engine._sdk_tools(
        [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters_schema(),
            }
        ]
    )
    wire = f"mcp__opencuria__{tool.original_name}"
    args = {"credentials": ["Org deploy key"]}

    hooked = await pre_hook(bridge, engine)(
        {"tool_name": wire, "tool_input": args}, "approval-call", None
    )
    assert permission_decision(hooked) == "ask"

    result = bridge.can_use_tool(
        engine, wire, args, ToolPermissionContext(tool_use_id="approval-call")
    )
    assert isinstance(result, PermissionResultAllow)
    assert asked[0]["action"] == f"workspace_update: {REASON}"
    assert REASON in asked[0]["title"]

    tool.subject = "someone else"
    await pre_hook(bridge, engine)(
        {"tool_name": wire, "tool_input": args}, "other-call", None
    )
    assert asked[1]["action"] == asked[0]["action"]
    assert is_permission_scope(asked[1]["permission_action"])
    assert "someone else" not in str(asked[1])

    plain = await pre_hook(bridge, engine)(
        {"tool_name": wire, "tool_input": {"credentials": []}}, "plain-call", None
    )
    assert permission_decision(plain) == "allow"
    assert len(asked) == 2


async def test_connection_approval_comes_from_the_builtin_server_and_fails_closed():
    connection = McpServerConnection(
        plugin_id=uuid.uuid4(),
        plugin_slug="opencuria",
        plugin_name="OpenCuria",
        server_id=uuid.uuid4(),
        server_slug="mcp",
        server_name="OpenCuria",
        transport="builtin",
        command=[],
        cwd="/workspace",
    )
    assert await connection.approval("workspace_update", {}) is None

    async def check(name: str, arguments: dict[str, Any]) -> Approval | None:
        return Approval(f"{name}: {sorted(arguments)}")

    connection._approval_check = check
    assert await connection.approval("plugin_create", {"name": "x"}) == (
        Approval("plugin_create: ['name']")
    )

    async def broken(name: str, arguments: dict[str, Any]) -> Approval | None:
        raise RuntimeError("database unavailable")

    connection._approval_check = broken
    failed = await connection.approval("plugin_create", {})
    assert failed is not None
    assert failed.reason == "OpenCuria could not check this call"
