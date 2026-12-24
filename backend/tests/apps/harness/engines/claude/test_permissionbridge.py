"""Focused tests for the Claude SDK/OpenCuria permission bridge at the native hook boundary."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest
from claude_agent_sdk import (
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
)

from apps.harness.agents.definitions import get_agent
from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.engines.claude.policy import ToolScope, native_tools_for_claude
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.scopes import permission_scope_matches
from tests.apps.harness.engines.claude.bridge_fixtures import (
    bridge_case,
    permission_decision,
    post_hook,
    pre_hook,
)
from tests.apps.harness.support.fakes import FakeAccessor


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
    assert permission_decision(unknown_native) == "deny"
    assert permission_decision(unknown_server) == "deny"
    assert permission_decision(unknown_registered) == "deny"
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
    assert permission_decision(native_question) == "deny"
    assert permission_decision(mcp_question) == "allow"
    assert "question" in {
        schema["name"] for schema in engine._schemas(get_agent("build"), "build", 0, 2)
    }
    schemas = engine._schemas(get_agent("build"), "build", 0, 2)
    assert not {"read", "edit", "bash", "glob", "grep", "todowrite"} & {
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


class _PlanCase:
    """A plan-mode bridge with an explore child and a child at max depth."""

    def __init__(self, accessor: FakeAccessor) -> None:
        self.native_approvals: list[dict[str, Any]] = []
        self.engine, self.bridge, self.options, _events = bridge_case(
            accessor,
            agent="plan",
            mode="plan",
            evaluator=PermissionEvaluator(),
            on_permission=self.approve_native,
        )
        engine = self.engine
        engine.agent_parent_tool["explore-child"] = "parent-task-call"
        engine.agent_type_raw["explore-child"] = "explore"
        engine.agent_depth["explore-child"] = 1
        engine.tool_events["parent-task-call"] = {"tool": "task"}
        engine.agent_parent_tool["max-depth-child"] = "parent-task-call"
        engine.agent_type_raw["max-depth-child"] = "build"
        engine.agent_depth["max-depth-child"] = self.options.max_depth

    async def approve_native(self, **kwargs: Any) -> str:
        self.native_approvals.append(dict(kwargs))
        return "once"

    async def decide(
        self, tool: str, tool_input: dict[str, Any], call_id: str, agent: str = ""
    ) -> object:
        """Return the PreToolUse decision of one native call."""
        payload: dict[str, Any] = {"tool_name": tool, "tool_input": tool_input}
        if agent:
            payload["agent_id"] = agent
        result = await pre_hook(self.bridge, self.engine)(payload, call_id, None)
        return permission_decision(result)

    async def host_allows(
        self, tool: str, tool_input: dict[str, Any], call_id: str
    ) -> bool:
        """Return whether the host approval callback allows the asked call."""
        result = await self.bridge.can_use_tool(
            self.engine, tool, tool_input, ToolPermissionContext(tool_use_id=call_id)
        )
        return isinstance(result, PermissionResultAllow)

    def native_names(self, agent: str, depth: int) -> list[str]:
        return native_tools_for_claude(
            ToolScope(
                tools=self.engine.tools,
                agent=get_agent(agent),
                evaluator=self.engine.evaluator,
                mode="plan",
                depth=depth,
                max_depth=self.options.max_depth,
                selected_skills=["selected-skill"],
            )
        )


async def test_plan_native_reads_and_writes_ask_the_host_once(fake_accessor) -> None:
    case = _PlanCase(fake_accessor)
    read = {"file_path": "/workspace/a.txt"}
    write = {"file_path": "/workspace/plan.txt", "content": "x"}
    # Route Plan's native allow to the host callback.
    assert await case.decide("Read", read, "plan-read") == "ask"
    assert case.engine.tool_events["plan-read"]["permission_decision"] == "allow"
    assert await case.host_allows("Read", read, "plan-read")
    # Plan's explicit agent-level edit permission still asks, but the bridge
    # adds no separate unconditional plan-mode edit gate.
    assert await case.decide("Write", write, "plan-write") == "ask"
    assert await case.host_allows("Write", write, "plan-write")
    assert case.native_approvals == [
        {
            "tool": "write",
            "action": "/workspace/plan.txt",
            "title": "Write /workspace/plan.txt",
            "call_id": "plan-write",
            "key": "permission",
        }
    ]


async def test_plan_bash_asks_without_a_second_approval(fake_accessor) -> None:
    case = _PlanCase(fake_accessor)
    mutation = {"command": "git branch -D fixture"}
    assert (
        await case.decide("Bash", {"command": "git status"}, "plan-bash-read") == "ask"
    )
    assert await case.decide("Bash", mutation, "plan-bash-mutation") == "ask"
    events = case.engine.tool_events
    assert events["plan-bash-mutation"]["permission_decision"] == "allow"
    assert await case.host_allows("Bash", mutation, "plan-bash-mutation")
    assert case.native_approvals == []


async def test_explore_child_is_read_only_and_asks_for_web_tools(fake_accessor) -> None:
    case = _PlanCase(fake_accessor)
    write = {"file_path": "/workspace/child.txt", "content": "x"}
    python_write = {"command": 'env python -c \'open("x", "w").write("x")\''}
    child = "explore-child"
    assert await case.decide("Write", write, "explore-write", child) == "deny"
    assert await case.decide("Bash", python_write, "explore-bash", child) == "deny"
    assert get_agent("explore").permissions["mcp_*"] == "deny"
    assert "WebFetch" not in get_agent("explore").system_prompt
    assert "WebSearch" not in get_agent("explore").system_prompt
    fetch = {"url": "https://example.test"}
    search = {"query": "OpenCuria policy"}
    assert await case.decide("WebFetch", fetch, "explore-webfetch", child) == "ask"
    assert await case.decide("WebSearch", search, "explore-websearch", child) == "ask"


async def test_plan_skills_and_tasks_follow_selection_and_depth(fake_accessor) -> None:
    case = _PlanCase(fake_accessor)
    selected = {"skill": "selected-skill"}
    unselected = {"skill": "not-managed"}
    task = {"description": "nested task"}
    assert await case.decide("Skill", selected, "selected-skill") == "ask"
    assert await case.decide("Skill", unselected, "unselected-skill") == "deny"
    assert (
        await case.decide("Task", task, "max-depth-task", "max-depth-child") == "deny"
    )


async def test_plan_tool_surfaces_by_agent_and_depth(fake_accessor) -> None:
    case = _PlanCase(fake_accessor)
    engine, max_depth = case.engine, case.options.max_depth
    assert max_depth == 2
    schemas = engine._schemas(get_agent("plan"), "plan", 0, max_depth)
    names = {schema["name"] for schema in schemas}
    assert "question" in names
    assert not {"read", "edit", "bash", "glob", "grep", "todowrite"} & names
    # Claude's own TodoWrite keeps the list; subagents have none.
    assert "TodoWrite" in case.native_names("build", 0)
    assert "TodoWrite" in case.native_names("plan", 0)
    assert "TodoWrite" not in case.native_names("general", 1)
    write = {"todos": [{"content": "a", "status": "pending", "activeForm": "a"}]}
    assert await case.decide("TodoWrite", write, "root-todos") == "ask"
    assert await case.host_allows("TodoWrite", write, "root-todos")
    assert case.native_approvals == []
    for child in ("explore-child", "max-depth-child"):
        assert await case.decide("TodoWrite", write, child, child) == "deny"
    assert "Task" in case.native_names("plan", 0)
    assert "Task" not in case.native_names("build", max_depth)
    explore_native_names = case.native_names("explore", 1)
    assert "Task" not in explore_native_names
    assert {"WebFetch", "WebSearch"}.issubset(explore_native_names)
    assert "mcp_web_search" not in engine.tools
    explore_schemas = engine._schemas(get_agent("explore"), "plan", 1, max_depth)
    assert all(not schema["name"].startswith("mcp_") for schema in explore_schemas)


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
        assert permission_decision(hook_result) == "ask"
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
        assert secret not in repr(engine.tool_events)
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
    assert permission_decision(hook_result) == "ask"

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
    assert engine.tool_events["cancelled-write"]["started"] is False
    assert not any(event["type"] == "tool_started" for event in events)
    # The active run's abandonment cleanup owns final state disposal.
    await engine._finalize_abandoned_tools("Run cancelled")
    assert "cancelled-write" not in engine.tool_events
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
    assert permission_decision(deny_result) == "deny"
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
    assert permission_decision(hook_result) == "allow"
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
