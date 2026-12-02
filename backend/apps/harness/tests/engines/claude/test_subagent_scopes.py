"""Claude subagent and workflow scopes enforced at the permission bridge."""

from __future__ import annotations

from typing import Any

import pytest
from claude_agent_sdk import (
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
)

from apps.harness.agents.definitions import get_agent
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.engines.claude.permissionbridge import PermissionBridge
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tests.engines.claude.support import (
    bridge_case,
    pre_hook,
)


async def test_scope_rejects_finished_child_when_parent_tool_is_gone(
    fake_accessor,
) -> None:
    _engine, bridge, _options, _events = bridge_case(fake_accessor)
    engine = bridge.engine
    assert engine is not None
    engine._agent_parent_tool["finished-child"] = "completed-task-call"
    engine._agent_type_raw["finished-child"] = "general"
    engine._agent_depth["finished-child"] = 1
    engine._started_subtasks.add("finished-child")
    engine._finished_subtasks.add("finished-child")
    engine._agent_parent_tool["unstarted-child"] = "missing-task-call"
    engine._agent_type_raw["unstarted-child"] = "general"
    engine._agent_depth["unstarted-child"] = 1

    with pytest.raises(ValueError, match="Claude subagent parent call is unavailable"):
        bridge.scope(engine, {"agent_id": "finished-child"})
    with pytest.raises(ValueError, match="Claude subagent parent call is unavailable"):
        bridge.scope(engine, {"agent_id": "unstarted-child"})
    with pytest.raises(ValueError, match="Unknown Claude subagent identity"):
        bridge.scope(engine, {"agent_id": "invented-child"})


async def test_ambiguous_subagent_parent_correlation_fails_closed(
    fake_accessor,
) -> None:
    engine, bridge, _options, _events = bridge_case(fake_accessor)
    engine._pending_task_tool_ids.update({"task-one", "task-two"})
    engine._tool_events.update(
        {
            "task-one": {
                "tool": "task",
                "step": 0,
                "parent_tool_use_id": None,
            },
            "task-two": {
                "tool": "task",
                "step": 0,
                "parent_tool_use_id": None,
            },
        }
    )
    start = ClaudeToolHooks(bridge, engine).matchers()["SubagentStart"][0].hooks[0]

    await start({"agent_id": "ambiguous-child", "agent_type": "general"}, None, None)

    assert not engine._pending_task_tool_ids
    assert "ambiguous-child" not in engine._agent_parent_tool
    assert {event["call_id"] for event in _events if event["type"] == "tool_error"} == {
        "task-one",
        "task-two",
    }


async def test_subagent_stop_waits_for_terminal_task_notification(
    fake_accessor,
) -> None:
    engine, bridge, _options, events = bridge_case(fake_accessor)
    engine._subtask_by_tool["parent-task-call"] = "child-task"
    engine._agent_kind["child-task"] = "explore"
    engine._agent_parent_tool["child-task"] = "parent-task-call"
    engine._agent_type_raw["child-task"] = "explore"
    engine._tool_events["parent-task-call"] = {"tool": "task"}
    stop_hook = ClaudeToolHooks(bridge, engine).matchers()["SubagentStop"][0].hooks[0]

    await stop_hook({"agent_id": "child-task"}, None, None)
    assert "child-task" in engine._stopped_subagents
    assert not [event for event in events if event["type"] == "subtask_finished"]

    await engine.handle_task_notification(
        type(
            "TaskNotification",
            (),
            {
                "task_id": "child-task",
                "tool_use_id": "parent-task-call",
                "status": "killed",
                "summary": "Completed the first file before cancellation.",
            },
        )()
    )
    finished = [event for event in events if event["type"] == "subtask_finished"]
    assert len(finished) == 1
    assert finished[0]["status"] == "aborted"
    assert finished[0]["summary"] == "Completed the first file before cancellation."
    assert "child-task" not in engine._stopped_subagents


async def test_general_child_can_write_in_plan_mode_without_approval(
    fake_accessor,
) -> None:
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
    )
    engine._agent_parent_tool["general-child"] = "parent-task-call"
    engine._agent_type_raw["general-child"] = "general"
    engine._agent_depth["general-child"] = 1
    engine._tool_events["parent-task-call"] = {"tool": "task"}
    args = {"file_path": "/workspace/child.txt", "content": "child output"}
    result = await pre_hook(bridge, engine)(
        {"tool_name": "Write", "tool_input": args, "agent_id": "general-child"},
        "general-child-write",
        None,
    )
    assert result["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert engine._tool_events["general-child-write"]["permission_decision"] == "allow"
    assert "general-child-write" not in engine._native_file_snapshots
    permission = await bridge.can_use_tool(
        engine,
        "Write",
        args,
        ToolPermissionContext(tool_use_id="general-child-write"),
    )
    assert isinstance(permission, PermissionResultAllow)
    assert "general-child-write" in engine._native_file_snapshots
    assert callbacks == []


@pytest.mark.parametrize("agent_type", ["", "unknown", None])
async def test_unknown_subagent_hook_type_never_uses_requested_general(
    fake_accessor, agent_type: str | None
) -> None:
    from claude_agent_sdk._internal.message_parser import parse_message

    engine, bridge, _options, events = bridge_case(fake_accessor)
    await pre_hook(bridge, engine)(
        {
            "tool_name": "Agent",
            "tool_input": {"subagent_type": "general", "prompt": "inspect"},
        },
        "parent-call",
        None,
    )
    await (
        ClaudeToolHooks(bridge, engine)
        .matchers()["SubagentStart"][0]
        .hooks[0](
            {"agent_id": "unknown-child", "agent_type": agent_type}, "parent-call", None
        )
    )
    await engine.handle_message(
        parse_message(
            {
                "type": "system",
                "subtype": "task_started",
                "task_id": "unknown-child",
                "task_type": "local_agent",
                "tool_use_id": "parent-call",
                "description": "inspect",
                "uuid": "start-frame",
                "session_id": "fixture-session",
            }
        )
    )
    assert not [event for event in events if event["type"].startswith("subtask_")]
    assert not engine._agent_parent_tool
    with pytest.raises(ValueError, match="Unknown Claude subagent identity"):
        bridge.scope(engine, {"agent_id": "unknown-child"})


@pytest.mark.parametrize("source_name", ["Task", "Agent", "Monitor", "TaskCreate"])
async def test_new_unscoped_features_never_start_or_reach_approval(
    fake_accessor, source_name: str
) -> None:
    """Even auto-approval cannot authorize unscoped forks or absent built-ins."""
    engine, bridge, _options, events = bridge_case(fake_accessor, auto_approve=True)
    arguments = {"subagent_type": "fork", "prompt": "Inherit the parent tools"}
    result = await pre_hook(bridge, engine)(
        {"tool_name": source_name, "tool_input": arguments}, "unscoped", None
    )
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "unscoped" not in engine._pending_task_tool_ids
    assert not any(event["type"] == "tool_started" for event in events)
    response = await bridge.can_use_tool(
        engine,
        source_name,
        arguments,
        ToolPermissionContext(tool_use_id="unscoped"),
    )
    assert isinstance(response, PermissionResultDeny)


async def _start_authorized_workflow(engine: ClaudeEngine, call_id: str) -> None:
    """Mirror the root Workflow call state an allowed PreToolUse installs."""
    engine._tool_events[call_id] = {
        "tool": "task",
        "source_tool": "Workflow",
        "title": "Workflow: audit",
        "event_arguments": {"name": "audit"},
        "step": 1,
        "parent_tool_use_id": None,
        "depth": 0,
        "started": False,
    }
    engine._tool_arguments[call_id] = {"name": "audit"}
    await engine._start_tool(call_id, parent_id=None)


def _workflow_agent_start(bridge: PermissionBridge, engine: ClaudeEngine):
    return ClaudeToolHooks(bridge, engine).matchers()["SubagentStart"][0].hooks[0]


async def test_workflow_agent_without_authorized_workflow_fails_closed(
    fake_accessor,
) -> None:
    engine, bridge, _options, events = bridge_case(fake_accessor)
    start = _workflow_agent_start(bridge, engine)

    await start(
        {"agent_id": "stray-agent", "agent_type": "workflow-subagent"}, "random", None
    )
    denied = await pre_hook(bridge, engine)(
        {
            "tool_name": "Read",
            "tool_input": {"file_path": "/workspace/a.txt"},
            "agent_id": "stray-agent",
            "agent_type": "workflow-subagent",
        },
        "stray-read",
        None,
    )

    assert "stray-agent" not in engine._agent_parent_tool
    assert not [event for event in events if event["type"] == "subtask_started"]
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"


async def test_workflow_agents_get_own_general_scope_until_the_run_ends(
    fake_accessor,
) -> None:
    engine, bridge, options, events = bridge_case(fake_accessor)
    await _start_authorized_workflow(engine, "workflow-call")
    start = _workflow_agent_start(bridge, engine)
    for agent_id in ("agent-one", "agent-two"):
        await start(
            {"agent_id": agent_id, "agent_type": "workflow-subagent"}, "random", None
        )

    started = [event for event in events if event["type"] == "subtask_started"]
    assert [event["description"] for event in started] == [
        "audit · agent 1",
        "audit · agent 2",
    ]
    # Each agent routes its own child transcript; none shares the call id.
    assert [event["parent_tool_use_id"] for event in started] == [
        "agent-one",
        "agent-two",
    ]
    assert bridge.scope(engine, {"agent_id": "agent-one"}) == (
        "agent-one",
        get_agent("general"),
        options.depth + 1,
    )
    allowed = await pre_hook(bridge, engine)(
        {
            "tool_name": "Read",
            "tool_input": {"file_path": "/workspace/a.txt"},
            "agent_id": "agent-one",
            "agent_type": "workflow-subagent",
        },
        "agent-read",
        None,
    )
    assert allowed["hookSpecificOutput"]["permissionDecision"] == "allow"

    progress = type(
        "TaskProgress",
        (),
        {
            "task_id": "workflow-task",
            "tool_use_id": "workflow-call",
            "data": {
                "workflow_progress": [
                    {"type": "workflow_phase", "index": 1},
                    {
                        "type": "workflow_agent",
                        "agentId": "agent-one",
                        "state": "done",
                        "resultPreview": "a.txt has 2 lines",
                    },
                    {
                        "type": "workflow_agent",
                        "agentId": "agent-two",
                        "state": "start",
                    },
                ]
            },
        },
    )()
    await engine.handle_task_progress(progress)
    await engine.handle_task_notification(
        type(
            "TaskNotification",
            (),
            {
                "task_id": "workflow-task",
                "tool_use_id": "workflow-call",
                "status": "killed",
                "summary": "Workflow stopped",
            },
        )()
    )

    finished = {
        event["subtask_id"]: (event["status"], event["summary"])
        for event in events
        if event["type"] == "subtask_finished"
    }
    assert finished == {
        "agent-one": ("completed", "a.txt has 2 lines"),
        "agent-two": ("aborted", "Workflow stopped"),
    }
    assert "workflow-call" not in engine._workflow_runs
    with pytest.raises(ValueError):
        bridge.scope(engine, {"agent_id": "agent-two"})


async def test_failed_workflow_call_admits_no_agents(fake_accessor) -> None:
    engine, bridge, _options, _events = bridge_case(fake_accessor)
    await _start_authorized_workflow(engine, "workflow-call")
    await engine._finish_tool_error(
        "workflow-call", "Script has a syntax error", parent_id=None
    )
    await _workflow_agent_start(bridge, engine)(
        {"agent_id": "late-agent", "agent_type": "workflow-subagent"}, "random", None
    )

    assert not engine._workflow_runs
    assert "late-agent" not in engine._agent_parent_tool


async def test_workflow_hook_gate_follows_run_ultracode_and_root_scope(
    fake_accessor,
) -> None:
    engine, bridge, _options, _events = bridge_case(fake_accessor)
    pre_tool = pre_hook(bridge, engine)
    call = {"tool_name": "Workflow", "tool_input": {"name": "audit"}}

    denied = await pre_tool(call, "workflow-off", None)
    engine._ultracode = True
    allowed = await pre_tool(call, "workflow-on", None)
    engine._agent_parent_tool["child"] = "task-call"
    engine._agent_type_raw["child"] = "general"
    engine._agent_depth["child"] = 1
    engine._started_subtasks.add("child")
    child = await pre_tool({**call, "agent_id": "child"}, "workflow-child", None)

    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert allowed["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert child["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "workflow-on" in engine._workflow_runs
