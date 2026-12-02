"""Claude permission bridge approvals and dispatch of MCP tool calls."""

from __future__ import annotations

import asyncio
from typing import Any

from claude_agent_sdk import (
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
    create_sdk_mcp_server,
)

from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tests.engines.claude.support import (
    PersistNoteTool,
    bridge_case,
    call_sdk_handler,
    post_hook,
    pre_hook,
)
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolRegistry


async def test_mcp_ask_uses_registry_identity_raw_args_and_exact_concurrent_call_ids(
    fake_accessor,
) -> None:
    tool = PersistNoteTool()
    registry = ToolRegistry()
    registry.register(tool)
    approvals: list[dict[str, Any]] = []

    async def approve(**kwargs: Any) -> str:
        approvals.append(dict(kwargs))
        return "once"

    engine, bridge, _options, events = bridge_case(
        fake_accessor,
        evaluator=PermissionEvaluator(global_rules={tool.permission_key: "ask"}),
        on_permission=approve,
        registry=registry,
    )
    sdk_tools = engine._sdk_tools(
        [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters_schema(),
            }
        ]
    )
    assert [definition.name for definition in sdk_tools] == [tool.original_name]
    server = create_sdk_mcp_server("opencuria", tools=sdk_tools)
    assert server["name"] == "opencuria"
    handler = sdk_tools[0].handler
    wire = f"mcp__opencuria__{tool.original_name}"
    arguments = {"text": "fixture-secret-token"}
    pre_tool = pre_hook(bridge, engine)
    permission_context = ToolPermissionContext

    for call_id in ("persist-call-1", "persist-call-2"):
        hook_result = await pre_tool(
            {"tool_name": wire, "tool_input": arguments}, call_id, None
        )
        assert hook_result["hookSpecificOutput"]["permissionDecision"] == "ask"
        assert engine._tool_arguments[call_id] == arguments
        result = await bridge.can_use_tool(
            engine,
            wire,
            arguments,
            permission_context(tool_use_id=call_id),
        )
        assert isinstance(result, PermissionResultAllow)

    assert len(approvals) == 2
    assert all(item["tool"] == tool.name for item in approvals)
    assert all(item["action"] == tool.original_name for item in approvals)
    assert {item["call_id"] for item in approvals} == {
        "persist-call-1",
        "persist-call-2",
    }
    queued = [event for event in events if event["type"] == "tool_queued"]
    assert len(queued) == 2
    assert all("fixture-secret-token" not in event["arguments"] for event in queued)

    # A valid metadata ID does not excuse altered arguments: the unmatched
    # attempt fails closed without consuming the approved original invocation.
    mismatch = await call_sdk_handler(
        handler,
        tool.original_name,
        {"text": "different raw arguments"},
        "persist-call-1",
    )
    assert mismatch["is_error"] is True
    assert tool.calls == []

    # Identical calls are independently claimed by their SDK metadata, even
    # while handlers overlap; each registry execution receives its own call ID.
    results = await asyncio.gather(
        call_sdk_handler(handler, tool.original_name, arguments, "persist-call-1"),
        call_sdk_handler(
            handler,
            tool.original_name,
            arguments,
            "persist-call-2",
            nested_meta=True,
        ),
    )
    assert all(not result["is_error"] for result in results)
    assert tool.calls == [
        ("fixture-secret-token", "persist-call-1"),
        ("fixture-secret-token", "persist-call-2"),
    ]

    # The consumed IDs cannot dispatch a second time. PostToolUse then retires
    # each lifecycle exactly once.
    duplicate_dispatch = await call_sdk_handler(
        handler, tool.original_name, arguments, "persist-call-1"
    )
    assert duplicate_dispatch["is_error"] is True
    post_tool = post_hook(bridge, engine)
    await post_tool({}, "persist-call-1", None)
    await post_tool({}, "persist-call-2", None)
    assert len(tool.calls) == 2
    assert len([event for event in events if event["type"] == "tool_started"]) == 2
    assert len([event for event in events if event["type"] == "tool_completed"]) == 2


async def test_default_allowed_tools_skip_callbacks_and_registered_mcp_dispatches(
    fake_accessor,
) -> None:
    """Default policy allows tools directly without manufacturing an approval."""
    tool = PersistNoteTool()
    registry = default_tool_registry()
    registry.register(tool)
    callbacks: list[dict[str, Any]] = []

    async def should_not_ask(**kwargs: Any) -> str:
        callbacks.append(kwargs)
        return "reject"

    engine, bridge, _options, _events = bridge_case(
        fake_accessor,
        agent="plan",
        mode="plan",
        evaluator=PermissionEvaluator(),
        on_permission=should_not_ask,
        registry=registry,
    )
    wire = "mcp__opencuria__persist_note"
    args = {"text": "default allowed"}
    sdk_tool = engine._sdk_tools(
        [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters_schema(),
            }
        ]
    )[0]
    engine._wire_to_registry[tool.original_name] = tool.name
    hook = pre_hook(bridge, engine)
    allowed = await hook({"tool_name": wire, "tool_input": args}, "default-mcp", None)
    assert allowed["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert callbacks == []
    native_read = await hook(
        {"tool_name": "Read", "tool_input": {"file_path": "/workspace/a.txt"}},
        "default-read",
        None,
    )
    assert native_read["hookSpecificOutput"]["permissionDecision"] == "ask"
    native_read_permission = await bridge.can_use_tool(
        engine,
        "Read",
        {"file_path": "/workspace/a.txt"},
        ToolPermissionContext(tool_use_id="default-read"),
    )
    assert isinstance(native_read_permission, PermissionResultAllow)
    assert callbacks == []
    response = await call_sdk_handler(
        sdk_tool.handler, tool.original_name, args, "default-mcp"
    )
    assert response["is_error"] is False
    assert tool.calls == [("default allowed", "default-mcp")]
    assert callbacks == []


async def test_rejected_mcp_approval_never_dispatches(fake_accessor) -> None:
    tool = PersistNoteTool()
    registry = default_tool_registry()
    registry.register(tool)

    async def reject(**_kwargs: Any) -> str:
        return "reject"

    engine, bridge, _options, events = bridge_case(
        fake_accessor,
        evaluator=PermissionEvaluator(global_rules={tool.permission_key: "ask"}),
        on_permission=reject,
        registry=registry,
    )
    sdk_tool = engine._sdk_tools(
        [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters_schema(),
            }
        ]
    )[0]
    args = {"text": "do not persist"}
    call_id = "rejected-mcp"
    hooked = await pre_hook(bridge, engine)(
        {"tool_name": "mcp__opencuria__persist_note", "tool_input": args},
        call_id,
        None,
    )
    assert hooked["hookSpecificOutput"]["permissionDecision"] == "ask"
    result = await bridge.can_use_tool(
        engine,
        "mcp__opencuria__persist_note",
        args,
        ToolPermissionContext(tool_use_id=call_id),
    )
    assert isinstance(result, PermissionResultDeny)
    assert not any(
        event["type"] == "tool_started" and event["call_id"] == call_id
        for event in events
    )
    assert any(
        event["type"] == "tool_error" and event["call_id"] == call_id
        for event in events
    )
    response = await call_sdk_handler(
        sdk_tool.handler, tool.original_name, args, call_id
    )
    assert response["is_error"] is True
    assert tool.calls == []
