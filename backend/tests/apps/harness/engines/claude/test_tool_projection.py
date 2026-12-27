"""Tests for projecting Claude tool calls into balanced tool lifecycle events."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest

from apps.harness.engines.claude import tool_projection
from apps.harness.engines.claude.deferred_calls import DeferredCall, DeferredCalls
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.events import QueuedCall, StepState
from tests.apps.harness.engines.claude.bridge_fixtures import bridge_case
from tests.apps.harness.support.fakes import TINY_PNG, FakeAccessor
from tests.support.rendered_logs import rendered_logs

SECRET = "fixture-secret-token"


def _engine() -> tuple[ClaudeEngine, list[dict[str, Any]]]:
    engine, _, _, events = bridge_case(FakeAccessor())
    return engine, events


def _call(
    engine: ClaudeEngine, call_id: str, tool: str = "bash", **extra: Any
) -> dict[str, Any]:
    state = {
        "step": 1,
        "tool": tool,
        "title": f"Run {tool}",
        "event_arguments": {"command": "ls"},
        "source_tool": "Bash",
        "parent_tool_use_id": None,
        **extra,
    }
    engine.tool_events[call_id] = state
    return state


async def test_a_known_call_starts_once() -> None:
    engine, events = _engine()
    await engine.start_tool("unknown", parent_id=None)
    assert events == []
    _call(engine, "c1")
    await engine.start_tool("c1", parent_id=None)
    await engine.start_tool("c1", parent_id=None)
    assert events == [
        {
            "type": "tool_started",
            "step": 1,
            "call_id": "c1",
            "tool": "bash",
            "title": "Run bash",
            "arguments": '{"command": "ls"}',
        }
    ]
    assert engine.step_states[""].active_calls == {"c1"}


async def test_a_root_workflow_call_admits_its_agents() -> None:
    engine, _ = _engine()
    _call(engine, "w1", tool="task", source_tool="Workflow")
    engine.tool_arguments["w1"] = {"description": f"Audit with {SECRET}"}
    await engine.start_tool("w1", parent_id=None)
    run = engine._workflow_runs["w1"]
    assert SECRET not in run.label
    _call(engine, "w2", tool="task", source_tool="Workflow")
    await engine.start_tool("w2", parent_id="parent")
    assert "w2" not in engine._workflow_runs


async def test_completions_are_redacted_bounded_and_sanitized() -> None:
    engine, events = _engine()
    await engine.finish_tool_completed("unknown", "x", parent_id=None)
    assert events == []
    _call(engine, "c1")
    engine.step_states[""] = StepState(step=1, started=True, active_calls={"c1"})
    png = {
        "mime": "image/png",
        "url": "data:image/png;base64," + base64.b64encode(TINY_PNG).decode(),
    }
    await engine.finish_tool_completed(
        "c1",
        f"{SECRET} " + "x" * 200_000,
        parent_id=None,
        attachments=[png, {"mime": "text/html", "url": "data:text/html;base64,PA=="}],
    )
    (completed,) = events
    assert completed["type"] == "tool_completed"
    assert completed["output"].startswith("[redacted] ")
    assert len(completed["output"]) == 100_000
    assert [a["mime"] for a in completed["attachments"]] == ["image/png"]
    assert "c1" not in engine.tool_events
    assert engine.step_states[""].awaiting_next_step is True


async def test_edits_with_a_diff_publish_a_patch() -> None:
    engine, events = _engine()
    diff = "--- a/f\n+++ b/f\n" + "+x\n" * 70_000
    _call(
        engine,
        "e1",
        tool="edit",
        source_tool="mcp__opencuria__edit",
        tool_result_metadata={"unified_diff": diff, "path": "/workspace/f"},
    )
    await engine.finish_tool_completed("e1", "ok", parent_id=None)
    patch = events[-1]
    assert patch["type"] == "patch"
    assert (patch["path"], patch["title"]) == ("/workspace/f", "Patch /workspace/f")
    assert patch["unified_diff"] == diff[: 128 * 1024]
    _call(engine, "e2", tool="edit", source_tool="mcp__opencuria__edit")
    await engine.finish_tool_completed("e2", "ok", parent_id=None)
    assert events[-1]["type"] == "tool_completed"
    empty = {"unified_diff": "", "path": "/workspace/f"}
    _call(engine, "e3", tool="write", source_tool="x", tool_result_metadata=empty)
    await engine.finish_tool_completed("e3", "ok", parent_id=None)
    assert events[-1]["type"] == "tool_completed"


async def test_errors_are_redacted_and_bounded() -> None:
    engine, events = _engine()
    await engine.finish_tool_error("unknown", "x", parent_id=None)
    assert events == []
    _call(engine, "c1")
    await engine.finish_tool_error("c1", f"{SECRET} " + "e" * 5000, parent_id=None)
    (error,) = events
    assert error["type"] == "tool_error"
    assert error["error"].startswith("[redacted] ")
    assert len(error["error"]) == 4000


async def test_a_failed_workflow_without_agents_is_forgotten() -> None:
    engine, _ = _engine()
    _call(engine, "w1", tool="task", source_tool="Workflow")
    await engine.start_tool("w1", parent_id=None)
    await engine.finish_tool_error("w1", "refused", parent_id=None)
    assert "w1" not in engine._workflow_runs
    _call(engine, "w2", tool="task", source_tool="Workflow")
    await engine.start_tool("w2", parent_id=None)
    engine._workflow_runs["w2"].agents.append("agent-1")
    await engine.finish_tool_error("w2", "partly failed", parent_id=None)
    assert "w2" in engine._workflow_runs


async def test_a_todo_write_publishes_the_list_of_its_call() -> None:
    engine, events = _engine()
    todos = [
        {"content": "Read", "status": "completed", "activeForm": "Reading"},
        {"content": "Edit", "status": "in_progress", "activeForm": "Editing"},
        "not an entry",
    ]
    call = _call(engine, "t1", "todowrite", step=3, event_arguments={"todos": todos})
    await engine.send_todos(call)
    await engine.send_todos({**call, "event_arguments": {"todos": []}})
    assert events == [
        {
            "type": "todo_updated",
            "step": 3,
            "native": True,
            "todos": [
                {"content": "Read", "status": "completed"},
                {"content": "Edit", "status": "in_progress"},
                {},
            ],
        },
        {"type": "todo_updated", "step": 3, "native": True, "todos": []},
    ]


@pytest.mark.parametrize("arguments", [{}, {"todos": None}, {"todos": "Read"}])
async def test_a_todo_write_without_a_list_publishes_nothing(arguments) -> None:
    engine, events = _engine()
    call = _call(engine, "t1", "todowrite", event_arguments=arguments)
    with rendered_logs() as logs:
        await engine.send_todos(call)
    assert events == []
    assert logs.event("claude_todos_missing")


async def test_hooks_wait_for_the_projection_of_streamed_calls(monkeypatch) -> None:
    engine, _ = _engine()
    await engine.await_tool_projection("c1", None)
    # Scopes without partial stream events never wait for a projection.
    engine.step_states[""] = StepState(streams_partials=False)
    await asyncio.wait_for(engine.await_tool_projection("c0", None), 0.5)
    engine.step_states[""] = StepState(streams_partials=True)
    engine._mark_tool_projected("c1")
    await engine.await_tool_projection("c1", None)
    monkeypatch.setattr(tool_projection, "TOOL_PROJECTION_TIMEOUT_S", 0.05)
    waiting = asyncio.create_task(engine.await_tool_projection("c2", None))
    await asyncio.sleep(0)
    assert not waiting.done()
    engine._mark_tool_projected("c2")
    await asyncio.wait_for(waiting, 1)
    loop = asyncio.get_running_loop()
    started = loop.time()
    await engine.await_tool_projection("never", None)
    assert loop.time() - started >= 0.05


async def test_native_calls_queue_at_their_stream_position() -> None:
    engine, events = _engine()
    await engine._queue_stream_tool(parent="", call_id="r1", source_name="Read")
    await engine._queue_stream_tool(parent="", call_id="r1", source_name="Read")
    await engine._queue_stream_tool(
        parent="", call_id="m1", source_name="mcp__opencuria__note"
    )
    queued = [event for event in events if event["type"] == "tool_queued"]
    assert queued == [
        {
            "type": "tool_queued",
            "step": queued[0]["step"],
            "call_id": "r1",
            "tool": "read",
            "title": "Read",
            "arguments": "",
            "metadata": {"source_tool": "Read", "registry_tool": "read"},
        }
    ]
    assert engine.early_queued_calls == {
        "r1": QueuedCall("read", queued[0]["step"], "")
    }


async def test_abandoned_calls_and_workflows_are_closed(monkeypatch) -> None:
    engine, events = _engine()
    finished: list[tuple[str, str, str]] = []

    async def finish(task_id: str, call_id: str, status: str, output: str) -> None:
        finished.append((task_id, call_id, status))

    monkeypatch.setattr(engine, "finish_sdk_subtask", finish)
    _call(engine, "c1")
    _call(engine, "t1", tool="task", source_tool="Task")
    engine._subtask_by_tool["t1"] = "task-1"
    await engine._finalize_abandoned_tools("Claude run failed")
    errors = [event for event in events if event["type"] == "tool_error"]
    assert {e["call_id"] for e in errors} == {"c1", "t1"}
    assert {e["error"] for e in errors} == {"Claude run failed"}
    assert finished == [("task-1", "t1", "error")]
    assert engine.tool_events == {}


@pytest.mark.parametrize("parent", [None, "parent-call"])
async def test_last_finished_call_awaits_the_next_step(parent) -> None:
    engine, _ = _engine()
    scope = parent or ""
    engine.step_states[scope] = StepState(step=2, started=True, active_calls={"a", "b"})
    _call(engine, "a", parent_tool_use_id=parent)
    _call(engine, "b", parent_tool_use_id=parent)
    await engine.finish_tool_completed("a", "ok", parent_id=parent)
    assert engine.step_states[scope].awaiting_next_step is False
    await engine.finish_tool_error("b", "no", parent_id=parent)
    assert engine.step_states[scope].awaiting_next_step is True


async def test_a_call_that_ran_when_its_turn_moved_is_waited_for_again() -> None:
    """The chat knows that it started; the step has to wait for its end."""
    engine, events = _engine()
    _call(engine, "c1", started=True)
    await engine.start_tool("c1", parent_id=None)
    assert events == []
    assert engine.step_states[""].active_calls == {"c1"}


async def test_a_call_of_a_message_that_is_asked_again_is_not_shown_twice() -> None:
    engine, events = _engine()
    call = DeferredCall("b", "b", "Read", "identity", "read", 1, queued=True)
    engine.deferred = DeferredCalls([call])
    await engine._queue_stream_tool(parent="", call_id="r2", source_name="Read")
    assert events == []
    await engine._queue_stream_tool(parent="task", call_id="r3", source_name="Read")
    assert "r3" in engine.early_queued_calls, "a subagent's calls are its own"


async def test_a_subagent_is_waited_for_until_the_chat_has_a_place_for_it() -> None:
    engine, _ = _engine()
    await asyncio.wait_for(engine.await_subagent("unknown"), 0.5)
    engine.pending_task_tool_ids.add("t1")
    waiting = asyncio.create_task(engine.await_subagent("agent"))
    await asyncio.sleep(0)
    assert not waiting.done()
    engine.agent_parent_tool["agent"] = "t1"
    engine._mark_tool_projected("agent")
    await asyncio.wait_for(waiting, 1)
    await asyncio.wait_for(engine.await_subagent("agent"), 0.5)
