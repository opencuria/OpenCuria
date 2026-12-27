"""Tests for projecting Claude SDK messages and the task lifecycle into events."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from claude_agent_sdk import ResultMessage
from claude_agent_sdk._internal.message_parser import parse_message
from structlog.testing import capture_logs

from apps.harness.engines.claude.events import QueuedCall, WorkflowRun
from apps.harness.engines.claude.message_projector import (
    CONTROL_CHANNEL_REFUSAL,
    UNHOOKED_REFUSAL_ERROR,
)
from apps.harness.engines.claude.runtime_state import CLI_TOTAL_COST_KEY
from apps.harness.providers.base import Usage
from apps.harness.tools.base import ToolResult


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


async def test_max_turns_result_preserves_partial_answer_and_usage(
    engine_events,
) -> None:
    engine, _events = engine_events
    message = ResultMessage(
        subtype="error_max_turns",
        duration_ms=0,
        duration_api_ms=0,
        is_error=True,
        num_turns=1,
        session_id="session",
        errors=["turn limit reached"],
        result="partial result",
        usage={"input_tokens": 4, "output_tokens": 2},
    )
    outcome = await engine.handle_message(message)
    assert outcome is not None
    assert outcome[1] == "partial result"
    assert outcome[2] == Usage(prompt_tokens=4, completion_tokens=2, total_tokens=6)


SECRET = "fixture-secret-token"
SESSION = "44444444-4444-4444-4444-444444444444"


def _result(**fields: Any) -> ResultMessage:
    values: dict[str, Any] = {
        "subtype": "success",
        "duration_ms": 0,
        "duration_api_ms": 0,
        "is_error": False,
        "num_turns": 1,
        "session_id": "",
        "result": "answer",
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    values.update(fields)
    return ResultMessage(**values)


async def test_a_successful_result_ends_the_run(engine_events) -> None:
    engine, _ = engine_events
    message = _result()
    outcome = await engine.handle_message(message)
    assert outcome is not None
    assert outcome[0] is message
    assert outcome[1] == "answer"


async def test_failed_results_raise_their_redacted_errors(engine_events) -> None:
    engine, _ = engine_events
    engine.auth_env = {"API_TOKEN": SECRET}
    failed = _result(is_error=True, subtype="error_during_execution")
    with pytest.raises(RuntimeError) as raised:
        await engine.handle_message(
            _result(
                is_error=True,
                subtype="error_during_execution",
                errors=[f"auth {SECRET} rejected", "retry later"],
            )
        )
    assert SECRET not in str(raised.value)
    assert "rejected; retry later" in str(raised.value)
    with pytest.raises(RuntimeError, match="answer"):
        await engine.handle_message(failed)


class Bindings:
    def __init__(self, engine) -> None:
        self.bound: list[tuple[str, dict[str, Any]]] = []

        async def bind(external_id: str, state: dict[str, Any]) -> None:
            self.bound.append((external_id, state))

        engine.on_binding = bind


async def test_results_and_session_frames_bind_the_transcript_once(
    engine_events,
) -> None:
    engine, _ = engine_events
    bindings = Bindings(engine)
    engine._cost_baseline = 0.75
    await engine.handle_message(_result(session_id=SESSION))
    await engine.handle_message(
        parse_message(
            {
                "type": "system",
                "subtype": "init",
                "session_id": SESSION,
                "data": {"session_id": SESSION},
            }
        )
    )
    assert [row[0] for row in bindings.bound] == [SESSION]
    state = bindings.bound[0][1]
    assert state["harness_id"] == "claude"
    assert state[CLI_TOTAL_COST_KEY] == 0.75


async def test_a_moved_turn_binds_the_cost_the_conversation_began_it_with(
    engine_events,
) -> None:
    """The next turn's baseline must not depend on how often this one moved."""
    engine, _ = engine_events
    bindings = Bindings(engine)
    engine._cost_baseline = 1.25
    engine._usage_before = Usage(1, 1, 2, 0.5)
    await engine.bind_external_session(SESSION)
    assert bindings.bound[0][1][CLI_TOTAL_COST_KEY] == 0.75


async def test_invalid_transcript_ids_are_never_bound(engine_events) -> None:
    engine, _ = engine_events
    await engine.bind_external_session(SESSION)
    bindings = Bindings(engine)
    await engine.bind_external_session("../not-a-uuid")
    assert bindings.bound == []
    await engine.bind_external_session(SESSION)
    assert CLI_TOTAL_COST_KEY not in bindings.bound[0][1]


async def test_a_failed_session_mirror_stops_the_run(engine_events) -> None:
    engine, _ = engine_events
    engine.auth_env = {"API_TOKEN": SECRET}
    with pytest.raises(RuntimeError, match="transcript mirror failed"):
        await engine.handle_task_updated(
            SimpleNamespace(subtype="mirror_error", data={"error": SECRET})
        )


async def test_lagging_hooks_are_completed_from_tool_results(engine_events) -> None:
    engine, events = engine_events
    for call_id in ("ok", "failed", "denied"):
        engine.tool_events[call_id] = {"tool": "read", "step": 1, "started": True}
    engine.tool_results["denied"] = ToolResult(output="", metadata={"is_error": True})
    message = parse_message(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "ok", "content": "text"},
                    {
                        "type": "tool_result",
                        "tool_use_id": "failed",
                        "content": "boom",
                        "is_error": True,
                    },
                    {"type": "tool_result", "tool_use_id": "denied", "content": ""},
                    {"type": "tool_result", "tool_use_id": "unknown", "content": "x"},
                ],
            },
        }
    )
    await engine.handle_message(message)
    outcomes = {
        e["call_id"]: (e["type"], e.get("output", e.get("error")))
        for e in events
        if e["type"] in {"tool_completed", "tool_error"}
    }
    assert outcomes == {
        "ok": ("tool_completed", "text"),
        "failed": ("tool_error", "boom"),
        "denied": ("tool_error", "OpenCuria tool execution failed"),
    }


@pytest.mark.parametrize(
    ("is_error", "expected"),
    [
        (False, [("todo_updated", [{"content": "Read", "status": "pending"}])]),
        (True, []),
    ],
    ids=["written", "refused"],
)
async def test_a_lagging_todo_write_publishes_its_list(
    engine_events, is_error: bool, expected: list[tuple[str, object]]
) -> None:
    engine, events = engine_events
    todos = [{"content": "Read", "status": "pending", "activeForm": "Reading"}]
    engine.tool_events["t1"] = {
        "tool": "todowrite",
        "step": 1,
        "started": True,
        "event_arguments": {"todos": todos},
    }
    result = {
        "type": "tool_result",
        "tool_use_id": "t1",
        "content": "done",
        "is_error": is_error,
    }
    message = parse_message(
        {"type": "user", "message": {"role": "user", "content": [result]}}
    )
    await engine.handle_message(message)
    updates = [(e["type"], e["todos"]) for e in events if e["type"] == "todo_updated"]
    assert updates == expected


async def test_workflow_agents_join_the_latest_workflow(engine_events) -> None:
    engine, events = engine_events
    await engine.start_workflow_agent("agent-0")
    assert events == []
    engine._workflow_runs["wf-1"] = WorkflowRun(label="Audit")
    await engine.start_workflow_agent("agent-1")
    await engine.start_workflow_agent("agent-1")
    await engine.start_workflow_agent("agent-2")
    started = [e for e in events if e["type"] == "subtask_started"]
    assert [e["description"] for e in started] == ["Audit · agent 1", "Audit · agent 2"]
    assert engine._workflow_runs["wf-1"].agents == ["agent-1", "agent-2"]


async def test_workflow_progress_and_close_settle_every_agent(engine_events) -> None:
    engine, events = engine_events
    engine._workflow_runs["wf-1"] = WorkflowRun(label="Audit", task_id="task-wf")
    for agent in ("agent-1", "agent-2", "agent-3"):
        await engine.start_workflow_agent(agent)
    await engine.handle_task_progress(
        SimpleNamespace(
            task_id="task-wf",
            tool_use_id="",
            data={
                "workflow_progress": [
                    {"type": "workflow_agent", "agentId": "agent-1", "state": "done"},
                    {"type": "workflow_agent", "agentId": "agent-2", "state": "error"},
                    {"type": "workflow_agent", "agentId": "agent-3", "state": "busy"},
                    {"type": "workflow_agent", "agentId": "stranger", "state": "done"},
                ]
            },
        )
    )
    finished = {
        e["subtask_id"]: e["status"] for e in events if e["type"] == "subtask_finished"
    }
    assert finished == {"agent-1": "completed", "agent-2": "error"}
    await engine.handle_task_notification(
        SimpleNamespace(task_id="task-wf", tool_use_id="", status="stopped", summary="")
    )
    finished = {
        e["subtask_id"]: e["status"] for e in events if e["type"] == "subtask_finished"
    }
    assert finished["agent-3"] == "aborted"
    assert "wf-1" not in engine._workflow_runs


async def test_task_progress_is_redacted_and_bounded(engine_events) -> None:
    engine, events = engine_events
    engine.auth_env = {"API_TOKEN": SECRET}
    engine._subtask_by_tool["parent-call"] = "task-1"
    await engine.handle_task_progress(
        SimpleNamespace(
            task_id="task-1",
            tool_use_id="parent-call",
            data={},
            description=f"{SECRET} " + "d" * 600,
            last_tool_name="Read",
            usage={"total_tokens": 3},
        )
    )
    (update,) = [e for e in events if e["type"] == "subtask_updated"]
    assert update["description"].startswith("[redacted] ")
    assert len(update["description"]) == 500
    assert (update["last_tool_name"], update["usage"]) == ("Read", {"total_tokens": 3})
    engine.finished_subtasks.add("task-1")
    await engine.handle_task_progress(
        SimpleNamespace(
            task_id="task-1",
            tool_use_id="parent-call",
            data={},
            description="late",
            last_tool_name="",
            usage={},
        )
    )
    assert len([e for e in events if e["type"] == "subtask_updated"]) == 1


async def test_only_aborts_revise_a_finished_subtask(engine_events) -> None:
    engine, events = engine_events
    engine._subtask_by_tool["parent-call"] = "task-1"
    await engine.revise_subtask_terminal_status("task-1", "parent-call", "error")
    assert events == []
    await engine.revise_subtask_terminal_status("task-1", "parent-call", "aborted")
    assert events[-1]["status"] == "aborted"
    assert engine._subtask_terminal_status["task-1"] == "aborted"


async def test_init_frames_bind_the_transcript(engine_events) -> None:
    engine, _ = engine_events
    bindings = Bindings(engine)
    init = {"type": "system", "subtype": "init", "data": {"session_id": SESSION}}
    await engine.handle_message(parse_message({**init, "session_id": SESSION}))
    assert [row[0] for row in bindings.bound] == [SESSION]


async def test_agents_belong_to_their_own_workflow(engine_events) -> None:
    engine, events = engine_events
    engine._workflow_runs["wf-1"] = WorkflowRun(label="First")
    await engine.start_workflow_agent("agent-1")
    engine._workflow_runs["wf-2"] = WorkflowRun(label="Second")
    await engine.start_workflow_agent("agent-9")
    assert engine._workflow_runs["wf-2"].agents == ["agent-9"]
    done = {"type": "workflow_agent", "agentId": "agent-9", "state": "done"}
    await engine.handle_workflow_progress("wf-1", [done])
    assert [e for e in events if e["type"] == "subtask_finished"] == []
    await engine.handle_workflow_progress("wf-2", [done])
    finished = [e["subtask_id"] for e in events if e["type"] == "subtask_finished"]
    assert finished == ["agent-9"]


def _task_frame(subtype: str, task: str, **data: Any) -> Any:
    """Parse one CLI task lifecycle frame like the SDK does."""
    return parse_message(
        {
            "type": "system",
            "subtype": subtype,
            "task_id": task,
            "description": task,
            "status": data.pop("status", "completed"),
            "output_file": "",
            "summary": "",
            "uuid": f"uuid-{task}",
            "session_id": SESSION,
            **data,
        }
    )


def _session_state(state: str) -> Any:
    return parse_message(
        {"type": "system", "subtype": "session_state_changed", "state": state}
    )


async def test_tasks_of_every_type_hold_the_input_until_they_end(
    engine_events,
) -> None:
    engine, _ = engine_events
    gate = engine._task_gate
    for task, task_type in (("sh", "local_bash"), ("agent", "local_agent")):
        await engine.handle_message(
            _task_frame("task_started", task, task_type=task_type)
        )
    await engine.handle_message(_task_frame("task_notification", "sh"))
    gate.turn_ended()
    assert not gate.released
    await engine.handle_message(_task_frame("task_notification", "agent"))
    # The idle from before the notifications is stale; only a fresh one counts.
    assert not gate.released
    gate.turn_ended()
    assert gate.released


@pytest.mark.parametrize("status", ["completed", "failed", "killed", "stopped"])
async def test_a_terminal_task_update_ends_a_task(engine_events, status) -> None:
    engine, _ = engine_events
    gate = engine._task_gate
    await engine.handle_message(
        _task_frame("task_started", "sh", task_type="local_bash")
    )
    await engine.handle_message(
        _task_frame("task_updated", "sh", patch={"status": "running"})
    )
    gate.turn_ended()
    assert not gate.released
    await engine.handle_message(
        _task_frame("task_updated", "sh", patch={"status": status})
    )
    gate.turn_ended()
    assert gate.released


async def test_a_fresh_idle_with_no_task_left_releases_the_input(
    engine_events,
) -> None:
    engine, _ = engine_events
    gate = engine._task_gate
    await engine.handle_message(
        _task_frame("task_started", "sh", task_type="local_bash")
    )
    gate.turn_ended()
    await engine.handle_message(_session_state("idle"))
    await engine.handle_message(
        _task_frame("task_notification", "sh", status="stopped")
    )
    await engine.handle_message(_session_state("running"))
    assert not gate.released
    await engine.handle_message(_session_state("idle"))
    assert gate.released


def _tool_result(call_id: str, content: str, *, is_error: bool = True) -> Any:
    return parse_message(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": content,
                        "is_error": is_error,
                    }
                ],
            },
        }
    )


async def test_a_refusal_of_a_call_that_never_reached_the_hook_is_a_system_error(
    engine_events,
) -> None:
    engine, events = engine_events
    engine.early_queued_calls["root"] = QueuedCall("bash", 3, "")
    engine.early_queued_calls["child"] = QueuedCall("read", 1, "task-call")
    children: list[tuple[str, dict[str, Any]]] = []

    async def on_child(parent: str, event: dict[str, Any]) -> None:
        children.append((parent, event))

    engine.on_child_event = on_child
    with capture_logs() as logs:
        await engine.handle_message(_tool_result("root", CONTROL_CHANNEL_REFUSAL))
        await engine.handle_message(_tool_result("child", CONTROL_CHANNEL_REFUSAL))
    assert [e for e in events if e["type"] == "tool_error"] == [
        {
            "type": "tool_error",
            "step": 3,
            "call_id": "root",
            "tool": "bash",
            "error": UNHOOKED_REFUSAL_ERROR,
        }
    ]
    assert children == [
        (
            "task-call",
            {
                "type": "tool_error",
                "step": 1,
                "call_id": "child",
                "tool": "read",
                "error": UNHOOKED_REFUSAL_ERROR,
            },
        )
    ]
    assert engine.early_queued_calls == {}
    refused = [
        log
        for log in logs
        if log["event"] == "claude_tool_refused_without_control_channel"
    ]
    assert [(log["call_id"], log["log_level"]) for log in refused] == [
        ("root", "error"),
        ("child", "error"),
    ]


@pytest.mark.parametrize(
    ("queued", "content", "is_error"),
    [
        # A call the hook handled: OpenCuria asked, so a refusal is real.
        (False, CONTROL_CHANNEL_REFUSAL, True),
        # Any other error of an unhooked call stays the CLI's own business.
        (True, "InputValidationError: command is required", True),
        (True, "The user doesn't want to proceed", False),
    ],
)
async def test_other_tool_results_are_not_system_errors(
    engine_events, queued, content, is_error
) -> None:
    engine, events = engine_events
    if queued:
        engine.early_queued_calls["call"] = QueuedCall("bash", 1, "")
    await engine.handle_message(_tool_result("call", content, is_error=is_error))
    assert events == []
    assert ("call" in engine.early_queued_calls) is queued
