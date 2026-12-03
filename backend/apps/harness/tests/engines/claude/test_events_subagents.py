"""Synthetic Claude SDK task and subagent lifecycle events."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from claude_agent_sdk._internal.message_parser import parse_message

from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.tools import default_tool_registry


@pytest.mark.parametrize(
    ("subtype", "status", "expected"),
    [
        ("task_notification", "completed", "completed"),
        ("task_notification", "failed", "error"),
        ("task_notification", "stopped", "aborted"),
        ("task_updated", "killed", "aborted"),
        ("task_updated", "failed", "error"),
    ],
)
async def test_subtask_terminal_status_mapping(
    engine_events, subtype, status, expected
) -> None:
    engine, events = engine_events
    engine._subtask_by_tool["parent-call"] = "task-1"
    engine._agent_kind["task-1"] = "general"
    if subtype == "task_notification":
        await engine.handle_task_notification(
            SimpleNamespace(
                task_id="task-1",
                tool_use_id="parent-call",
                status=status,
                summary="done",
            )
        )
    else:
        await engine.handle_task_updated(
            SimpleNamespace(
                subtype="task_updated",
                data={
                    "task_id": "task-1",
                    "tool_use_id": "parent-call",
                    "patch": {"status": status, "result": "done"},
                },
            )
        )
    finished = [event for event in events if event.get("type") == "subtask_finished"]
    assert len(finished) == 1
    assert finished[0]["status"] == expected


async def test_task_notification_and_later_task_update_are_idempotent(
    engine_events,
) -> None:
    engine, events = engine_events
    engine._subtask_by_tool["parent-call"] = "task-1"
    await engine.handle_task_notification(
        SimpleNamespace(
            task_id="task-1",
            tool_use_id="parent-call",
            status="stopped",
            summary="stopped",
        )
    )
    await engine.handle_task_updated(
        SimpleNamespace(
            subtype="task_updated",
            data={
                "task_id": "task-1",
                "tool_use_id": "parent-call",
                "patch": {"status": "killed"},
            },
        )
    )
    assert [
        event["status"] for event in events if event.get("type") == "subtask_finished"
    ] == ["aborted"]


@pytest.mark.parametrize(
    ("hook_type", "task_type", "requested_type", "expected"),
    [
        ("general-purpose", "local_agent", "explore", "general"),
        ("", "local_agent", "explore", "explore"),
        ("", "local", "", ""),
        ("", "local_bash", "general", ""),
        ("", "local_agent", "unknown", ""),
        ("", "explorer", "", "explore"),
        ("", "", "general-purpose", "general"),
    ],
)
async def test_task_started_keeps_only_strictly_canonical_child_identity(
    engine_events, hook_type, task_type, requested_type, expected
) -> None:
    from apps.harness.agents.definitions import canonical_subagent_type, get_agent
    from apps.harness.contracts.engine import RunOptions
    from apps.harness.engines.claude.permissionbridge import (
        PermissionBridge,
        ToolPolicy,
    )
    from apps.harness.permissions.evaluator import PermissionEvaluator

    engine, events = engine_events
    call_id = "task-call"
    task_id = "sdk-child-id"
    engine.tool_events[call_id] = {
        "source_tool": "Agent",
        "depth": 2,
        "step": 1,
        "event_arguments": (
            {"subagent_type": requested_type} if requested_type else {}
        ),
    }
    engine.pending_task_tool_ids.add(call_id)
    if hook_type:
        canonical_hook_type = canonical_subagent_type(hook_type)
        engine.agent_type_raw[task_id] = canonical_hook_type
        engine._agent_kind[task_id] = canonical_hook_type
    options = RunOptions(session_id="task-started", depth=0, max_depth=5)
    engine._options = options
    engine._agent = get_agent("build")
    engine._bridge = PermissionBridge(
        ToolPolicy(
            tools=engine.tools,
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            agent=engine._agent,
            mode="build",
            max_depth=5,
        ),
        options=options,
        engine=engine,
    )
    message = parse_message(
        {
            "type": "system",
            "subtype": "task_started",
            "task_id": task_id,
            "description": "fixture child",
            "task_type": task_type,
            "tool_use_id": call_id,
            "uuid": "task-started-message",
            "session_id": "sdk-session",
        }
    )

    await engine.handle_message(message)

    if expected:
        assert engine.agent_type_raw[task_id] == expected
        assert engine._agent_kind[task_id] == expected
        parent, child, depth = engine._bridge.scope(engine, {"agent_id": task_id})
        assert parent == call_id
        assert child.name == expected
        assert depth == 3
        assert [event["agent"] for event in events] == [expected]
    else:
        assert task_id not in engine.agent_type_raw
        assert events == []
        assert not engine._subtask_by_tool
        assert not engine.agent_parent_tool
        assert call_id in engine.pending_task_tool_ids
        with pytest.raises(ValueError, match="Unknown Claude subagent identity"):
            engine._bridge.scope(engine, {"agent_id": task_id})


def _task_message(subtype: str, **data: Any) -> Any:
    """Parse task lifecycle envelopes through the actual SDK parser."""
    return parse_message(
        {
            "type": "system",
            "subtype": subtype,
            "task_id": "child-task",
            "tool_use_id": "parent-call",
            "uuid": "fixture-frame",
            "session_id": "fixture-session",
            **data,
        }
    )


@pytest.mark.parametrize("hook_first", [True, False])
@pytest.mark.parametrize("source", ["Task", "Agent"])
async def test_verified_subagent_lifecycle_is_idempotent_after_parent_completes(
    engine_events, hook_first: bool, source: str
) -> None:
    from apps.harness.agents.definitions import get_agent
    from apps.harness.contracts.engine import RunOptions
    from apps.harness.engines.claude.permissionbridge import (
        PermissionBridge,
        ToolPolicy,
    )
    from apps.harness.permissions.evaluator import PermissionEvaluator

    engine, events = engine_events
    bridge = PermissionBridge(
        ToolPolicy(
            tools=default_tool_registry(),
            evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
            agent=get_agent("build"),
            mode="build",
            max_depth=2,
        ),
        options=RunOptions(),
        engine=engine,
    )
    hooks = ClaudeToolHooks(bridge, engine)
    await hooks.pre_tool_use(
        {
            "tool_name": source,
            "tool_input": {"subagent_type": "explore", "prompt": "read"},
        },
        "parent-call",
        None,
    )

    async def hook() -> None:
        await hooks.subagent_start(
            {"agent_id": "child-task", "agent_type": "explorer"}, None, None
        )

    async def message() -> None:
        await engine.handle_message(
            _task_message(
                "task_started", task_type="local_agent", description="inspect"
            )
        )

    await (hook() if hook_first else message())
    await (message() if hook_first else hook())
    await engine.finish_tool_completed("parent-call", "backgrounded", parent_id=None)
    await message()
    assert bridge.scope(engine, {"agent_id": "child-task"})[1].name == "explore"
    await engine.handle_message(
        _task_message(
            "task_progress",
            tool_use_id=None,
            description="reading",
            usage={},
            last_tool_name="Read",
        )
    )
    # An unrelated task must not settle the known agent merely by sharing a tool ID.
    await engine.handle_message(
        _task_message(
            "task_notification",
            task_id="unregistered",
            status="completed",
            summary="not an agent",
            output_file="",
        )
    )
    await engine.handle_message(
        _task_message(
            "task_notification",
            tool_use_id=None,
            status="completed",
            summary="done",
            output_file="",
        )
    )
    # Identity must survive normal cleanup for a later authoritative abort.
    await engine.handle_message(
        _task_message("task_updated", tool_use_id=None, patch={"status": "killed"})
    )
    await engine.handle_message(
        _task_message("task_updated", patch={"status": "killed"})
    )
    await message()
    await hook()
    subtask_events = [event for event in events if event["type"].startswith("subtask_")]
    assert [event["type"] for event in subtask_events] == [
        "subtask_started",
        "subtask_updated",
        "subtask_finished",
        "subtask_finished",
    ]
    assert {event["agent"] for event in subtask_events} == {"explore"}
    assert [event["status"] for event in subtask_events if "status" in event] == [
        "completed",
        "aborted",
    ]
    assert engine.step_states["parent-call"].active_calls == set()
    assert [event["summary"] for event in subtask_events if "summary" in event] == [
        "done",
        "done",
    ]


@pytest.mark.parametrize("agent_type", ["unknown", ""])
async def test_unknown_hook_identity_cannot_fall_back_to_requested_general(
    engine_events, agent_type: str
) -> None:
    engine, events = engine_events
    engine.tool_events["parent-call"] = {
        "source_tool": "Agent",
        "step": 1,
        "event_arguments": {"subagent_type": "general"},
    }
    await engine.start_subtask(
        "child-task", "parent-call", "inspect", agent_type=agent_type
    )
    await engine.handle_message(
        _task_message("task_started", task_type="local_agent", description="inspect")
    )
    assert events == []
    assert not engine.agent_parent_tool
