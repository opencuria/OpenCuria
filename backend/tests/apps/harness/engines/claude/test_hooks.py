"""Tests for the Claude tool and subagent lifecycle hooks backed by OpenCuria policy."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest

from apps.harness.contracts.handover import PauseLevel, RunPausing
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.events import WORKFLOW_AGENT_TYPE
from apps.harness.engines.claude.hooks import ClaudeToolHooks
from apps.harness.engines.claude.permissionbridge import PermissionBridge, ToolPolicy
from apps.harness.engines.shared.observers import EngineObservers
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolResult
from tests.apps.harness.engines.claude.bridge_fixtures import (
    bridge_case,
    permission_decision,
)
from tests.apps.harness.engines.claude.events_fixtures import stream_event
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET as LOGGED_SECRET
from tests.support.rendered_logs import rendered_logs


def _policy_engine(
    accessor: Any, rules: dict[str, str], on_permission: Any = None
) -> tuple[ClaudeEngine, PermissionBridge, list[dict[str, Any]]]:
    """Build an engine with the per-run permission bridge but no SDK process."""
    from apps.harness.agents.definitions import get_agent
    from apps.harness.contracts.engine import RunOptions
    from apps.harness.permissions.evaluator import PermissionEvaluator

    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=accessor,
        observers=EngineObservers(emit=emit),
        evaluator=PermissionEvaluator(global_rules=rules),
    )
    options = RunOptions(
        session_id="policy-hook",
        workspace_id=accessor.workspace_id,
        on_permission=on_permission,
    )
    engine._options = options
    engine._agent = get_agent("build")
    bridge = PermissionBridge(
        ToolPolicy(
            tools=engine.tools,
            evaluator=engine.evaluator,
            agent=get_agent("build"),
            mode="build",
            max_depth=2,
        ),
        options=options,
        engine=engine,
    )
    engine._bridge = bridge
    engine.wire_to_registry = {"Read": "read"}
    return engine, bridge, events


async def test_early_tool_queue_is_updated_by_policy_hook_without_duplicate_queue(
    fake_accessor,
) -> None:
    from claude_agent_sdk import PermissionResultAllow, ToolPermissionContext

    approvals: list[str] = []

    async def approve(**kwargs: Any) -> str:
        approvals.append(str(kwargs["call_id"]))
        return "once"

    engine, bridge, events = _policy_engine(fake_accessor, {"read": "ask"}, approve)
    await engine._emit_partial(
        stream_event(
            {"type": "message_start", "message": {"id": "api-tool", "content": []}}
        )
    )
    await engine._emit_partial(
        stream_event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "early-read",
                    "name": "Read",
                    "input": {},
                },
            }
        )
    )
    hook = ClaudeToolHooks(bridge, engine).pre_tool_use
    result = await hook(
        {"tool_name": "Read", "tool_input": {"file_path": "/workspace/doc.md"}},
        "early-read",
        None,
    )

    queued = [event for event in events if event.get("type") == "tool_queued"]
    assert len(queued) == 1
    assert queued[0]["call_id"] == "early-read"
    assert queued[0]["arguments"] == ""
    assert engine.tool_events["early-read"]["event_arguments"] == {
        "path": "/workspace/doc.md"
    }
    assert permission_decision(result) == "ask"
    approval = bridge.can_use_tool(
        engine,
        "Read",
        {"file_path": "/workspace/doc.md"},
        ToolPermissionContext(tool_use_id="early-read"),
    )
    assert isinstance(approval, PermissionResultAllow)
    assert approvals == ["early-read"]
    started = [event for event in events if event.get("type") == "tool_started"]
    assert len(started) == 1
    assert started[0]["arguments"] == '{"path": "/workspace/doc.md"}'


async def test_tool_hook_waits_until_buffered_reasoning_is_projected(
    fake_accessor,
) -> None:
    """A hook overtaking buffered deltas must not split the thinking block."""
    engine, bridge, events = _policy_engine(fake_accessor, {"read": "allow"})
    chunks = ["The frontend opens a block per part_id th", "e backend sends."]

    async def stream(event: dict[str, Any]) -> None:
        await engine._emit_partial(stream_event(event))

    await stream({"type": "message_start", "message": {"id": "api-race"}})
    await stream(
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": ""},
        }
    )
    await stream(
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": chunks[0]},
        }
    )
    # The SDK dispatches the hook while later stream messages are still queued.
    hook = ClaudeToolHooks(bridge, engine).pre_tool_use
    pending = asyncio.create_task(
        hook(
            {"tool_name": "Read", "tool_input": {"file_path": "/workspace/a.txt"}},
            "race-read",
            None,
        )
    )
    for _ in range(5):
        await asyncio.sleep(0)
    assert not pending.done()
    assert not [e for e in events if e["type"] in {"tool_queued", "tool_started"}]

    await stream(
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": chunks[1]},
        }
    )
    await stream({"type": "content_block_stop", "index": 0})
    await stream(
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {
                "type": "tool_use",
                "id": "race-read",
                "name": "Read",
                "input": {},
            },
        }
    )
    result = await asyncio.wait_for(pending, 1)

    assert permission_decision(result) == "allow"
    kinds = [
        "reasoning" if event["type"] == "part_updated" else event["type"]
        for event in events
        if event["type"] in {"part_updated", "tool_queued", "tool_started"}
    ]
    assert kinds == ["reasoning", "reasoning", "tool_queued", "tool_started"]
    reasoning = [e["delta"]["reasoning"] for e in events if e["type"] == "part_updated"]
    assert "".join(reasoning) == "".join(chunks)


SECRET = "fixture-secret-token"
TASK = {"description": "d", "prompt": "p", "subagent_type": "general"}


def _hooks(
    agent: str = "build", mode: str = "build"
) -> tuple[ClaudeEngine, ClaudeToolHooks, list[dict[str, Any]]]:
    engine, bridge, _, events = bridge_case(
        FakeAccessor(),
        agent=agent,
        mode=mode,
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
    )
    return engine, ClaudeToolHooks(bridge, engine), events


async def _pre(hooks: ClaudeToolHooks, tool: str, args: dict[str, Any], call: str):
    return await hooks.pre_tool_use(
        {"tool_name": tool, "tool_input": args, "tool_use_id": call}, None, None
    )


async def test_calls_without_an_id_are_denied() -> None:
    engine, hooks, events = _hooks()
    result = await _pre(hooks, "Read", {"file_path": "/workspace/a"}, "")
    assert permission_decision(result) == "deny"
    assert events == []
    assert engine.tool_events == {}


async def test_unmapped_subagents_are_denied_and_closed() -> None:
    _, hooks, events = _hooks()
    result = await hooks.pre_tool_use(
        {
            "tool_name": "Read",
            "tool_input": {"file_path": "/workspace/a"},
            "tool_use_id": "c1",
            "agent_id": "unknown-agent",
        },
        None,
        None,
    )
    assert permission_decision(result) == "deny"
    assert [e["type"] for e in events] == []


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("AskUserQuestion", {"questions": []}),
        ("ExitPlanMode", {"plan": "x"}),
        ("Skill", {"skill": "not-selected"}),
    ],
)
async def test_host_ui_tools_and_unselected_skills_are_always_denied(
    tool, args
) -> None:
    _, hooks, events = _hooks()
    result = await _pre(hooks, tool, args, "c1")
    assert permission_decision(result) == "deny"
    assert events[-1]["type"] == "tool_error"
    assert events[-1]["error"] == "Denied by OpenCuria permissions"


async def test_selected_skills_and_allowed_calls_start() -> None:
    engine, hooks, events = _hooks()
    result = await _pre(hooks, "Skill", {"skill": "selected-skill"}, "s1")
    assert permission_decision(result) == "allow"
    assert [e["type"] for e in events] == ["step_start", "tool_queued", "tool_started"]
    assert engine.tool_events["s1"]["permission_decision"] == "allow"
    task = await _pre(hooks, "Task", TASK, "t1")
    assert permission_decision(task) == "allow"
    assert "t1" in engine.pending_task_tool_ids


async def test_explore_agents_get_their_own_refusal() -> None:
    _, hooks, events = _hooks(agent="explore")
    write = {"file_path": "/workspace/a", "content": "x"}
    assert permission_decision(await _pre(hooks, "Write", write, "w1")) == "deny"
    assert events[-1]["error"] == "Read-only explore agents cannot use this tool"
    unsafe = {"command": "rm -rf /workspace"}
    assert permission_decision(await _pre(hooks, "Bash", unsafe, "b1")) == "deny"
    safe = {"command": "ls /workspace"}
    assert permission_decision(await _pre(hooks, "Bash", safe, "b2")) == "allow"


async def test_queued_events_never_carry_secrets() -> None:
    engine, hooks, events = _hooks()
    await _pre(hooks, "Bash", {"command": f"echo {SECRET}"}, "b1")
    assert SECRET not in json.dumps(events)
    assert engine.tool_arguments["b1"] == {"command": f"echo {SECRET}"}


async def test_completions_follow_the_tool_result() -> None:
    engine, hooks, events = _hooks()
    assert await hooks.post_tool_use({"tool_use_id": "unknown"}, None, None) == {}
    await _pre(hooks, "Read", {"file_path": "/workspace/a"}, "r1")
    await hooks.post_tool_use(
        {"tool_use_id": "r1", "tool_response": "file text"}, None, None
    )
    assert events[-1]["type"] == "tool_completed"
    assert events[-1]["output"] == "file text"
    await _pre(hooks, "Read", {"file_path": "/workspace/b"}, "r2")
    engine.tool_results["r2"] = ToolResult(output="denied", metadata={"is_error": True})
    await hooks.post_tool_use({"tool_use_id": "r2"}, None, None)
    assert events[-1]["type"] == "tool_error"
    assert events[-1]["error"] == "denied"


async def test_todo_writes_send_the_todo_list(monkeypatch) -> None:
    engine, hooks, _ = _hooks()
    sent: list[Mapping[str, Any]] = []

    async def send_todos(call: Mapping[str, Any]) -> None:
        sent.append(call)

    monkeypatch.setattr(engine, "send_todos", send_todos)
    call = {"tool": "todowrite", "step": 1, "started": True}
    engine.tool_events["t1"] = call
    await hooks.post_tool_use({"tool_use_id": "t1", "tool_response": "ok"}, None, None)
    assert sent == [call]


async def test_failures_close_the_call_redacted() -> None:
    engine, hooks, events = _hooks()
    assert await hooks.post_tool_failure({"tool_use_id": "x"}, None, None) == {}
    await _pre(hooks, "Read", {"file_path": "/workspace/a"}, "r1")
    engine.pending_task_tool_ids.add("r1")
    await hooks.post_tool_failure(
        {"tool_use_id": "r1", "error": f"leaked {SECRET}"}, None, None
    )
    assert events[-1]["type"] == "tool_error"
    assert SECRET not in events[-1]["error"]
    assert "r1" not in engine.pending_task_tool_ids
    await _pre(hooks, "Read", {"file_path": "/workspace/b"}, "r2")
    await hooks.post_tool_failure({"tool_use_id": "r2"}, None, None)
    assert events[-1]["error"] == "Claude tool failed"


@pytest.mark.parametrize("agent", ["build", "plan", "general", "explore"])
async def test_a_structured_answer_needs_no_permission(agent: str) -> None:
    """The call is the answer; no other tool gets anything from that name."""
    engine, bridge, _, events = bridge_case(
        FakeAccessor(),
        agent=agent,
        mode="plan" if agent == "plan" else "build",
        evaluator=PermissionEvaluator(global_rules={"*": "deny"}),
    )
    hooks = ClaudeToolHooks(bridge, engine)
    answer = await _pre(hooks, "StructuredOutput", {"count": 7}, "s1")
    assert permission_decision(answer) == "allow"
    assert (events[-1]["type"], events[-1]["call_id"]) == ("tool_started", "s1")
    for name in ("mcp__opencuria__StructuredOutput", "mcp__notes__StructuredOutput"):
        assert permission_decision(await _pre(hooks, name, {}, name)) == "deny"


class SubagentRecorder:
    def __init__(self, engine: ClaudeEngine, monkeypatch) -> None:
        self.started: list[tuple[str, str, str, str]] = []
        self.workflow: list[str] = []

        async def start_subtask(agent_id, parent, description, *, agent_type=""):
            self.started.append((agent_id, parent, description, agent_type))

        async def start_workflow_agent(agent_id):
            self.workflow.append(agent_id)

        monkeypatch.setattr(engine, "start_subtask", start_subtask)
        monkeypatch.setattr(engine, "start_workflow_agent", start_workflow_agent)


async def test_subagents_start_under_their_task_call(monkeypatch) -> None:
    engine, hooks, _ = _hooks()
    recorder = SubagentRecorder(engine, monkeypatch)
    start = {"agent_id": "a1", "agent_type": "general", "description": "Fix"}
    await hooks.subagent_start(start, "task-call", None)
    workflow = {**start, "agent_id": "w1", "agent_type": WORKFLOW_AGENT_TYPE}
    await hooks.subagent_start(workflow, "task-call", None)
    engine.agent_parent_tool["a2"] = "known-task"
    await hooks.subagent_start({**start, "agent_id": "a2"}, None, None)
    assert recorder.started == [
        ("a1", "task-call", "Fix", "general"),
        ("a2", "known-task", "Fix", "general"),
    ]
    # Workflow agents have no Task call; the hook's call id is ignored.
    assert recorder.workflow == ["w1"]


async def test_a_single_pending_task_is_the_parent(monkeypatch) -> None:
    engine, hooks, _ = _hooks()
    recorder = SubagentRecorder(engine, monkeypatch)
    await _pre(hooks, "Task", TASK, "t1")
    await hooks.subagent_start({"agent_id": "a1"}, None, None)
    assert [row[:2] for row in recorder.started] == [("a1", "t1")]
    engine.pending_task_tool_ids.clear()
    # A pending call that already ended is no parent.
    engine.pending_task_tool_ids.add("gone")
    await hooks.subagent_start({"agent_id": "a2"}, None, None)
    assert recorder.started[-1][:2] == ("a2", "")
    assert engine.pending_task_tool_ids == set()


async def test_ambiguous_task_parents_are_retired(monkeypatch) -> None:
    engine, hooks, events = _hooks()
    recorder = SubagentRecorder(engine, monkeypatch)
    await _pre(hooks, "Task", TASK, "t1")
    await _pre(hooks, "Task", {**TASK, "description": "e"}, "t2")
    await hooks.subagent_start({"agent_id": "a1"}, None, None)
    assert recorder.started == []
    errors = [e for e in events if e["type"] == "tool_error"]
    assert {e["call_id"] for e in errors} == {"t1", "t2"}
    assert {e["error"] for e in errors} == {"Subagent task correlation is ambiguous"}
    assert engine.pending_task_tool_ids == set()


async def test_stops_are_remembered_for_the_task_update() -> None:
    engine, hooks, _ = _hooks()
    await hooks.subagent_stop({"agent_id": "a1"}, None, None)
    await hooks.subagent_stop({}, None, None)
    assert engine.stopped_subagents == {"a1"}


async def test_task_calls_awaiting_approval_are_no_subagent_parents() -> None:
    asked, answered = asyncio.Event(), asyncio.Event()

    async def answer_later(**_kwargs: Any) -> str:
        asked.set()
        await answered.wait()
        return "once"

    engine, bridge, _, _ = bridge_case(
        FakeAccessor(),
        evaluator=PermissionEvaluator(global_rules={"*": "allow", "task": "ask"}),
        on_permission=answer_later,
    )
    call = asyncio.create_task(
        _pre(ClaudeToolHooks(bridge, engine), "Task", TASK, "t1")
    )
    await asked.wait()
    assert engine.pending_task_tool_ids == set()
    answered.set()
    assert permission_decision(await call) == "ask"
    assert engine.pending_task_tool_ids == {"t1"}


def _leaving(engine: ClaudeEngine) -> None:
    """Send the engine's turn to another worker before its next call."""
    assert engine._options is not None
    engine._reset_run_state()
    pause = engine._options.pause
    pause.begin()
    pause.request(PauseLevel.SAFE_POINT)
    pause.end()
    assert engine.safe_point.leaving, "nobody works in this test"


async def test_a_turn_that_leaves_defers_its_calls_and_shows_them() -> None:
    engine, hooks, events = _hooks()
    _leaving(engine)
    engine.step_states[""].streams_partials = False
    engine.wire_to_registry = {"question": "question"}
    question = "mcp__opencuria__question"
    for tool, call in (("Bash", "b1"), (question, "q1")):
        result = await _pre(hooks, tool, {}, call)
        assert permission_decision(result) == "defer"
    shown = [
        (event["type"], event.get("call_id"), event.get("tool")) for event in events
    ]
    assert shown == [
        ("step_start", None, None),
        ("tool_queued", "b1", "bash"),
        ("tool_queued", "q1", "question"),
    ]
    assert [(call.id, call.queued) for call in engine.deferred] == [
        ("b1", True),
        ("q1", True),
    ]
    assert engine.tool_events == {}


async def test_a_subagents_call_is_never_deferred() -> None:
    """The CLI would end the subagent and take that for its result."""

    async def leaves(**_fields: Any) -> str:
        raise RunPausing

    engine, bridge, _, events = bridge_case(
        FakeAccessor(),
        evaluator=PermissionEvaluator(global_rules={"*": "ask"}),
        on_permission=leaves,
    )
    engine.agent_parent_tool["agent"] = "t1"
    engine.agent_type_raw["agent"] = engine._agent_kind["agent"] = "general"
    engine.agent_depth["agent"] = 1
    asked = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_use_id": "c1"}
    result = await ClaudeToolHooks(bridge, engine).pre_tool_use(
        {**asked, "agent_id": "agent"}, None, None
    )
    assert permission_decision(result) == "deny"
    assert "c1" not in engine.tool_events
    assert len(engine.deferred) == 0
    assert events == [], "the subagent's events go to its own chat"


async def test_a_call_that_runs_although_it_was_put_off_gets_its_result() -> None:
    """Its effect is there; asking for it again must not hide that."""
    engine, hooks, events = _hooks()
    _leaving(engine)
    engine.step_states[""].streams_partials = False
    await _pre(hooks, "Bash", {"command": "ls"}, "b1")
    with rendered_logs() as logs:
        await hooks.post_tool_use(
            {"tool_use_id": "b1", "tool_response": f"files {SECRET}"}, None, None
        )
    assert logs.event("claude_deferral_ignored")
    assert (events[-1]["type"], events[-1]["output"]) == (
        "tool_completed",
        "files [redacted]",
    )
    assert len(engine.deferred) == 0


async def test_a_call_that_cannot_be_decided_is_refused_and_logged() -> None:
    async def fails(**_fields: Any) -> str:
        raise RuntimeError(f"cannot ask {LOGGED_SECRET}")

    engine, bridge, _ = _policy_engine(FakeAccessor(), {"bash": "ask"}, fails)
    with rendered_logs() as logs, pytest.raises(RuntimeError):
        await _pre(ClaudeToolHooks(bridge, engine), "Bash", {"command": "ls"}, "b1")
    logs.assert_secret_safe("claude_tool_admission_failed")
    assert not engine.tool_events["b1"]["started"]


async def test_a_decision_may_take_the_user_days() -> None:
    _, hooks, _ = _hooks()
    (gate,) = hooks.matchers()["PreToolUse"]
    assert gate.timeout is not None
    assert timedelta(seconds=gate.timeout) > timedelta(days=20)
    assert gate.timeout * 1000 < 2**31, "the CLI's timers cannot count further"
