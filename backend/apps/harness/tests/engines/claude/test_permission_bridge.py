"""Focused tests for the Claude SDK/OpenCuria permission bridge."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest
from claude_agent_sdk import (
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
    create_sdk_mcp_server,
)

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.engines.claude.permissionbridge import PermissionBridge
from apps.harness.engines.claude.policy import native_tools_for_claude
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.scopes import permission_scope_matches
from apps.harness.tests.engines.claude.support import (
    PersistNoteTool,
    bridge_case,
    call_sdk_handler,
    post_hook,
    pre_hook,
)
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolRegistry


async def test_native_and_mcp_hook_gates_fail_closed_and_keep_question_on_mcp(
    fake_accessor,
) -> None:
    """Native allowlists and the configured MCP server both require policy."""
    callbacks: list[dict[str, Any]] = []

    async def approve(**kwargs: Any) -> str:
        callbacks.append(kwargs)
        return "once"

    engine, bridge, _options, events = bridge_case(
        fake_accessor,
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
        on_permission=approve,
    )
    pre_tool = pre_hook(bridge, engine)

    unknown_native = await pre_tool(
        {"tool_name": "NotAClaudeTool", "tool_input": {}}, "unknown-native", None
    )
    unknown_server = await pre_tool(
        {"tool_name": "mcp__other__question", "tool_input": {"questions": []}},
        "unknown-server",
        None,
    )
    unknown_registered = await pre_tool(
        {"tool_name": "mcp__opencuria__not_registered", "tool_input": {}},
        "unknown-mcp",
        None,
    )
    assert unknown_native["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert unknown_server["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert unknown_registered["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert callbacks == []

    # Claude's built-in question UI is intentionally disabled; the registered
    # OpenCuria question tool remains available via the managed MCP server.
    native_question = await pre_tool(
        {"tool_name": "AskUserQuestion", "tool_input": {}}, "native-question", None
    )
    mcp_question = await pre_tool(
        {
            "tool_name": "mcp__opencuria__question",
            "tool_input": {"questions": [{"question": "Continue?"}]},
        },
        "mcp-question",
        None,
    )
    assert native_question["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert mcp_question["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "question" in {
        schema["name"] for schema in engine._schemas(get_agent("build"), "build", 0, 2)
    }
    schemas = engine._schemas(get_agent("build"), "build", 0, 2)
    assert {"question", "todowrite"}.issubset({schema["name"] for schema in schemas})
    assert not {"read", "edit", "bash", "glob", "grep"} & {
        schema["name"] for schema in schemas
    }

    # A can_use_tool permission request without the matching hook state cannot
    # bypass the gate, even when the evaluator has a permissive catch-all.
    unpaired = await bridge.can_use_tool(
        engine,
        "mcp__opencuria__question",
        {"questions": [{"question": "No hook"}]},
        ToolPermissionContext(tool_use_id="no-hook"),
    )
    assert isinstance(unpaired, PermissionResultDeny)
    assert callbacks == []
    assert {event["call_id"] for event in events if event["type"] == "tool_error"} == {
        "unknown-native",
        "unknown-server",
        "unknown-mcp",
        "native-question",
    }


async def test_plan_and_child_native_tool_policy_is_applied_at_hook_boundary(
    fake_accessor,
) -> None:
    native_approvals: list[dict[str, Any]] = []

    async def approve_native(**kwargs: Any) -> str:
        native_approvals.append(dict(kwargs))
        return "once"

    engine, bridge, options, _events = bridge_case(
        fake_accessor,
        agent="plan",
        mode="plan",
        evaluator=PermissionEvaluator(),
        on_permission=approve_native,
    )
    engine._agent_parent_tool["explore-child"] = "parent-task-call"
    engine._agent_type_raw["explore-child"] = "explore"
    engine._agent_depth["explore-child"] = 1
    engine._tool_events["parent-task-call"] = {"tool": "task"}
    engine._agent_parent_tool["max-depth-child"] = "parent-task-call"
    engine._agent_type_raw["max-depth-child"] = "build"
    engine._agent_depth["max-depth-child"] = options.max_depth
    pre_tool = pre_hook(bridge, engine)

    read = await pre_tool(
        {
            "tool_name": "Read",
            "tool_input": {"file_path": "/workspace/a.txt"},
        },
        "plan-read",
        None,
    )
    plan_write = await pre_tool(
        {
            "tool_name": "Write",
            "tool_input": {"file_path": "/workspace/plan.txt", "content": "x"},
        },
        "plan-write",
        None,
    )
    bash_read_only = await pre_tool(
        {"tool_name": "Bash", "tool_input": {"command": "git status"}},
        "plan-bash-read",
        None,
    )
    bash_mutation = await pre_tool(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "git branch -D fixture"},
        },
        "plan-bash-mutation",
        None,
    )
    explore_write = await pre_tool(
        {
            "tool_name": "Write",
            "tool_input": {"file_path": "/workspace/child.txt", "content": "x"},
            "agent_id": "explore-child",
        },
        "explore-write",
        None,
    )
    explore_bash = await pre_tool(
        {
            "tool_name": "Bash",
            "tool_input": {"command": 'env python -c \'open("x", "w").write("x")\''},
            "agent_id": "explore-child",
        },
        "explore-bash",
        None,
    )
    selected_skill = await pre_tool(
        {"tool_name": "Skill", "tool_input": {"skill": "selected-skill"}},
        "selected-skill",
        None,
    )
    unselected_skill = await pre_tool(
        {"tool_name": "Skill", "tool_input": {"skill": "not-managed"}},
        "unselected-skill",
        None,
    )
    max_depth_task = await pre_tool(
        {
            "tool_name": "Task",
            "tool_input": {"description": "nested task"},
            "agent_id": "max-depth-child",
        },
        "max-depth-task",
        None,
    )

    def decision(result: dict[str, Any]) -> str:
        return result["hookSpecificOutput"]["permissionDecision"]

    assert decision(read) == "ask"  # Route Plan's native allow to the host callback.
    assert engine._tool_events["plan-read"]["permission_decision"] == "allow"
    native_read_result = await bridge.can_use_tool(
        engine,
        "Read",
        {"file_path": "/workspace/a.txt"},
        ToolPermissionContext(tool_use_id="plan-read"),
    )
    assert isinstance(native_read_result, PermissionResultAllow)
    # Plan's explicit agent-level edit permission still asks, but the bridge
    # adds no separate unconditional plan-mode edit gate.
    assert decision(plan_write) == "ask"
    plan_write_result = await bridge.can_use_tool(
        engine,
        "Write",
        {"file_path": "/workspace/plan.txt", "content": "x"},
        ToolPermissionContext(tool_use_id="plan-write"),
    )
    assert isinstance(plan_write_result, PermissionResultAllow)
    assert native_approvals == [
        {
            "tool": "write",
            "action": "/workspace/plan.txt",
            "title": "Write /workspace/plan.txt",
            "call_id": "plan-write",
            "key": "permission",
        }
    ]
    assert decision(bash_read_only) == "ask"
    assert decision(bash_mutation) == "ask"
    assert engine._tool_events["plan-bash-mutation"]["permission_decision"] == "allow"
    mutation_result = await bridge.can_use_tool(
        engine,
        "Bash",
        {"command": "git branch -D fixture"},
        ToolPermissionContext(tool_use_id="plan-bash-mutation"),
    )
    assert isinstance(mutation_result, PermissionResultAllow)
    assert len(native_approvals) == 1
    assert decision(explore_write) == "deny"
    assert decision(explore_bash) == "deny"
    assert get_agent("explore").permissions["mcp_*"] == "deny"
    assert "WebFetch" not in get_agent("explore").system_prompt
    assert "WebSearch" not in get_agent("explore").system_prompt
    explore_webfetch = await pre_tool(
        {
            "tool_name": "WebFetch",
            "tool_input": {"url": "https://example.test"},
            "agent_id": "explore-child",
        },
        "explore-webfetch",
        None,
    )
    explore_websearch = await pre_tool(
        {
            "tool_name": "WebSearch",
            "tool_input": {"query": "OpenCuria policy"},
            "agent_id": "explore-child",
        },
        "explore-websearch",
        None,
    )
    assert decision(explore_webfetch) == "ask"
    assert decision(explore_websearch) == "ask"
    assert decision(selected_skill) == "ask"
    assert decision(unselected_skill) == "deny"
    assert decision(max_depth_task) == "deny"
    schemas = engine._schemas(get_agent("plan"), "plan", 0, options.max_depth)
    assert {"question", "todowrite"}.issubset({schema["name"] for schema in schemas})
    assert not {"read", "edit", "bash", "glob", "grep"} & {
        schema["name"] for schema in schemas
    }
    root_native_names = native_tools_for_claude(
        tools=engine.tools,
        agent=get_agent("plan"),
        evaluator=engine.evaluator,
        mode="plan",
        depth=0,
        max_depth=options.max_depth,
        selected_skills=["selected-skill"],
    )
    assert "Task" in root_native_names
    max_depth_native_names = native_tools_for_claude(
        tools=engine.tools,
        agent=get_agent("build"),
        evaluator=engine.evaluator,
        mode="plan",
        depth=options.max_depth,
        max_depth=options.max_depth,
        selected_skills=["selected-skill"],
    )
    assert "Task" not in max_depth_native_names
    explore_native_names = native_tools_for_claude(
        tools=engine.tools,
        agent=get_agent("explore"),
        evaluator=engine.evaluator,
        mode="plan",
        depth=1,
        max_depth=options.max_depth,
        selected_skills=["selected-skill"],
    )
    assert "Task" not in explore_native_names
    assert {"WebFetch", "WebSearch"}.issubset(explore_native_names)
    assert "mcp_web_search" not in engine.tools
    explore_engine_schemas = engine._schemas(
        get_agent("explore"), "plan", 1, options.max_depth
    )
    assert all(
        not schema["name"].startswith("mcp_") for schema in explore_engine_schemas
    )
    assert options.max_depth == 2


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


async def test_redacted_native_once_scope_separates_secret_actions(
    fake_accessor,
) -> None:
    secret_one = "fixture-secret-action-one"
    secret_two = "fixture-secret-action-two"
    approvals: list[dict[str, Any]] = []

    async def approve(**kwargs: Any) -> str:
        approvals.append(dict(kwargs))
        return "once"

    engine, bridge, options, events = bridge_case(
        fake_accessor,
        evaluator=PermissionEvaluator(global_rules={"bash": "ask"}),
        on_permission=approve,
    )
    engine.auth_env["BASH_SECRET_ONE"] = secret_one
    engine.auth_env["BASH_SECRET_TWO"] = secret_two
    pre_tool = pre_hook(bridge, engine)

    async def invoke(command: str, call_id: str) -> None:
        hook_result = await pre_tool(
            {"tool_name": "Bash", "tool_input": {"command": command}},
            call_id,
            None,
        )
        assert hook_result["hookSpecificOutput"]["permissionDecision"] == "ask"
        result = await bridge.can_use_tool(
            engine,
            "Bash",
            {"command": command},
            ToolPermissionContext(tool_use_id=call_id),
        )
        assert isinstance(result, PermissionResultAllow)

    command_one = f"echo {secret_one}"
    command_two = f"echo {secret_two}"
    await invoke(command_one, "secret-once-one")
    assert len(approvals) == 1
    assert approvals[0]["action"] == "echo [redacted]"
    scope_one = approvals[0]["permission_action"]
    assert permission_scope_matches(scope_one, scope_one)

    # Same safe display, but a distinct raw secret action, must ask again.
    await invoke(command_two, "secret-once-two")
    assert len(approvals) == 2
    assert approvals[1]["action"] == approvals[0]["action"]
    scope_two = approvals[1]["permission_action"]
    assert not permission_scope_matches(scope_one, scope_two)

    # A repeated identical secret action consumes only its own once grant.
    await invoke(command_two, "secret-once-two-repeat")
    assert len(approvals) == 2
    for secret in (secret_one, secret_two):
        assert secret not in repr(approvals)
        assert secret not in repr(options.once_approved)
        assert secret not in repr(engine._tool_events)
        assert secret not in repr(events)


async def test_permission_wait_cancellation_does_not_approve_or_dispatch(
    fake_accessor,
) -> None:
    entered = asyncio.Event()
    never_approve = asyncio.Event()
    callbacks: list[str] = []

    async def wait_for_user(**kwargs: Any) -> str:
        callbacks.append(str(kwargs["call_id"]))
        entered.set()
        await never_approve.wait()
        return "once"

    engine, bridge, _options, events = bridge_case(
        fake_accessor,
        evaluator=PermissionEvaluator(global_rules={"edit": "ask"}),
        on_permission=wait_for_user,
    )
    pre_tool = pre_hook(bridge, engine)
    hook_result = await pre_tool(
        {
            "tool_name": "Write",
            "tool_input": {
                "file_path": "/workspace/a.txt",
                "content": "updated",
            },
        },
        "cancelled-write",
        None,
    )
    assert hook_result["hookSpecificOutput"]["permissionDecision"] == "ask"

    pending = asyncio.create_task(
        bridge.can_use_tool(
            engine,
            "Write",
            {"file_path": "/workspace/a.txt", "content": "updated"},
            ToolPermissionContext(tool_use_id="cancelled-write"),
        )
    )
    await entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    assert callbacks == ["cancelled-write"]
    assert engine._tool_events["cancelled-write"]["started"] is False
    assert not any(event["type"] == "tool_started" for event in events)
    # The active run's abandonment cleanup owns final state disposal.
    await engine._finalize_abandoned_tools("Run cancelled")
    assert "cancelled-write" not in engine._tool_events
    assert any(
        event["type"] == "tool_error" and event["call_id"] == "cancelled-write"
        for event in events
    )


def test_only_the_pre_tool_use_gate_blocks_on_callback_failure(fake_accessor) -> None:
    engine, bridge, _options, _events = bridge_case(fake_accessor)
    hooks = ClaudeToolHooks(bridge, engine).matchers()

    assert hooks["PreToolUse"][0].on_failure == "block"
    assert all(
        matcher.on_failure is None
        for event, matchers in hooks.items()
        if event != "PreToolUse"
        for matcher in matchers
    )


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


async def test_explicit_deny_survives_auto_approve(fake_accessor) -> None:
    engine, bridge, _options, events = bridge_case(
        fake_accessor,
        evaluator=PermissionEvaluator(global_rules={"edit": "deny"}),
        auto_approve=True,
    )
    deny_result = await pre_hook(bridge, engine)(
        {
            "tool_name": "Write",
            "tool_input": {"file_path": "/workspace/denied.txt", "content": "x"},
        },
        "explicit-deny",
        None,
    )
    assert deny_result["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert any(
        event["type"] == "tool_error" and event["call_id"] == "explicit-deny"
        for event in events
    )
    assert isinstance(
        await bridge.can_use_tool(
            engine,
            "Write",
            {"file_path": "/workspace/denied.txt", "content": "x"},
            ToolPermissionContext(tool_use_id="explicit-deny"),
        ),
        PermissionResultDeny,
    )


@pytest.mark.parametrize(
    ("agent_name", "mode", "global_rules", "mode_rules", "tool", "action", "expected"),
    [
        ("plan", "plan", {}, {}, "Bash", "git status", "allow"),
        ("plan", "plan", {}, {}, "Bash", "git branch -D fixture", "allow"),
        ("build", "plan", {}, {}, "Bash", "git branch -D fixture", "allow"),
        ("general", "plan", {}, {}, "Bash", "git branch -D fixture", "allow"),
        ("plan", "plan", {}, {}, "Edit", "/workspace/a.txt", "ask"),
        ("build", "plan", {}, {}, "Edit", "/workspace/a.txt", "allow"),
        ("general", "plan", {}, {}, "Edit", "/workspace/a.txt", "allow"),
        ("plan", "plan", {}, {}, "Write", "/workspace/a.txt", "ask"),
        ("build", "plan", {}, {}, "Write", "/workspace/a.txt", "allow"),
        ("general", "plan", {}, {}, "Write", "/workspace/a.txt", "allow"),
        ("plan", "build", {}, {}, "Edit", "/workspace/a.txt", "ask"),
        ("plan", "plan", {"bash": "ask"}, {}, "Bash", "echo hi", "ask"),
        ("build", "build", {"bash": "deny"}, {}, "Bash", "echo hi", "deny"),
        (
            "general",
            "plan",
            {},
            {"plan": {"bash": "deny"}},
            "Bash",
            "echo hi",
            "deny",
        ),
        (
            "plan",
            "build",
            {},
            {"build": {"edit": "ask"}},
            "Write",
            "/workspace/a.txt",
            "ask",
        ),
        (
            "general",
            "build",
            {},
            {"build": {"edit": "ask"}},
            "edit",
            "/workspace/a.txt",
            "ask",
        ),
        (
            "build",
            "build",
            {"external_directory": "ask"},
            {},
            "bash",
            "cat /etc/hosts",
            "ask",
        ),
        (
            "plan",
            "plan",
            {"external_directory": "deny"},
            {},
            "process_start",
            "cat /etc/hosts",
            "deny",
        ),
        ("general", "build", {}, {}, "process_start", "echo ok", "allow"),
        ("plan", "plan", {}, {}, "process_start", "rm -rf /workspace/tmp", "allow"),
        ("plan", "plan", {}, {}, "mcp_fixture_persist", "persist_note", "allow"),
        (
            "build",
            "build",
            {"fixture.persist_note": "ask"},
            {},
            "mcp_fixture_persist",
            "persist_note",
            "ask",
        ),
    ],
)
def test_native_harness_and_claude_bridge_permission_decision_parity(
    fake_accessor,
    agent_name: str,
    mode: str,
    global_rules: dict[str, Any],
    mode_rules: dict[str, dict[str, Any]],
    tool: str,
    action: str,
    expected: str,
) -> None:
    """Both engines merge native policy layers identically for each scope."""
    from apps.harness.tools.shell import detect_external_directory

    evaluator = PermissionEvaluator(
        global_rules=global_rules,
        mode_rules=mode_rules,
    )
    registry = default_tool_registry()
    if tool == "mcp_fixture_persist":
        registry.register(PersistNoteTool())
    native = object.__new__(HarnessRunner)
    native.tools = registry
    native.evaluator = evaluator
    agent = get_agent(agent_name)
    harness_tool = {"Bash": "bash", "Write": "write", "Edit": "edit"}.get(tool, tool)
    external = harness_tool in {"bash", "process_start"} and detect_external_directory(
        action
    )
    native_decision = native._decide(
        agent, harness_tool, action, mode, external_directory=external
    )
    claude_decision = PermissionBridge(
        tools=registry,
        evaluator=evaluator,
        options=RunOptions(),
        agent=agent,
        mode=mode,
        max_depth=2,
    ).decide(
        tool,
        (
            {"command": action}
            if tool in {"Bash", "bash", "process", "process_start"}
            else {"text": action}
            if tool == "mcp_fixture_persist"
            else {"file_path": action}
            if tool in {"Write", "Edit"}
            else {"path": action}
        ),
    )[0]
    assert native_decision == expected
    assert claude_decision == expected


async def test_native_read_image_completes_with_attachment_not_base64_output(
    fake_accessor,
) -> None:
    """Claude's native Read image becomes a tool attachment, not output text."""
    engine, bridge, _options, events = bridge_case(
        fake_accessor,
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
        auto_approve=True,
    )
    hook_result = await pre_hook(bridge, engine)(
        {"tool_name": "Read", "tool_input": {"file_path": "/workspace/cat.png"}},
        "read-image-1",
        None,
    )
    assert hook_result["hookSpecificOutput"]["permissionDecision"] == "allow"
    encoded = base64.b64encode(b"\x89PNG\r\n\x1a\nfixture").decode()

    await post_hook(bridge, engine)(
        {
            "tool_response": {
                "type": "image",
                "file": {"base64": encoded, "type": "image/png", "originalSize": 9},
            }
        },
        "read-image-1",
        None,
    )

    completed = next(event for event in events if event["type"] == "tool_completed")
    assert completed["output"] == "Image read successfully"
    assert completed["attachments"] == [
        {
            "type": "file",
            "mime": "image/png",
            "url": f"data:image/png;base64,{encoded}",
            "filename": "",
        }
    ]
