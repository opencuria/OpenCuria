"""Synthetic Claude SDK event normalization and lifecycle tests."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from claude_agent_sdk import ResultMessage
from claude_agent_sdk._internal.message_parser import parse_message

from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.events import (
    ClaudeEventNormalizer,
    StepState,
)
from apps.harness.providers.base import Usage
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolRegistry


class FakeAccessor:
    """Minimal accessor for engine event tests."""

    workspace_id = "workspace"


@pytest.fixture
async def engine_events() -> tuple[ClaudeEngine, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    engine = ClaudeEngine(tools=ToolRegistry(), accessor=FakeAccessor(), emit=emit)
    engine._step_states = {"": StepState()}
    return engine, events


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
        await engine._message_projector.handle_task_notification(
            SimpleNamespace(
                task_id="task-1",
                tool_use_id="parent-call",
                status=status,
                summary="done",
            )
        )
    else:
        await engine._message_projector.handle_task_updated(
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
    await engine._message_projector.handle_task_notification(
        SimpleNamespace(
            task_id="task-1",
            tool_use_id="parent-call",
            status="stopped",
            summary="stopped",
        )
    )
    await engine._message_projector.handle_task_updated(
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


def _stream_event(event: dict[str, Any], *, parent: str | None = None):
    """Parse a real SDK StreamEvent from its wire-format envelope."""
    return parse_message(
        {
            "type": "stream_event",
            "uuid": "sdk-session-message",
            "session_id": "sdk-session",
            "parent_tool_use_id": parent,
            "event": event,
        }
    )


def _assistant_message(
    message_id: str,
    content: list[dict[str, Any]],
    *,
    parent: str | None = None,
    usage: dict[str, Any] | None = None,
):
    """Parse a real SDK AssistantMessage with the API message ID intact."""
    return parse_message(
        {
            "type": "assistant",
            "uuid": f"sdk-envelope-{message_id}",
            "session_id": "sdk-session",
            "parent_tool_use_id": parent,
            "message": {
                "id": message_id,
                "model": "claude-test",
                "content": content,
                "usage": usage or {},
                "stop_reason": "end_turn",
            },
        }
    )


@pytest.mark.parametrize("slot", ["text", "thinking"])
@pytest.mark.parametrize("final_text", ["Hello", "Other"])
async def test_final_sdk_blocks_reconcile_partial_text(
    engine_events, slot: str, final_text: str
) -> None:
    engine, events = engine_events
    await engine._emit_partial(
        _stream_event({"type": "message_start", "message": {"id": "api-prefix"}})
    )
    for delta in (
        {"type": f"{slot}_delta", slot: "Hel"},
        {"type": "input_json_delta", "partial_json": "{}"},
    ):
        await engine._emit_partial(
            _stream_event({"type": "content_block_delta", "index": 0, "delta": delta})
        )
    final = _assistant_message(
        "api-prefix", [{"type": slot, slot: final_text, "signature": "sig"}]
    )
    await engine._emit_assistant(final)
    await engine._emit_assistant(final)

    field = "text" if slot == "text" else "reasoning"
    assert [event["delta"] for event in events if event["type"] == "part_updated"] == [
        {field: "Hel"},
        {field: "lo" if final_text == "Hello" else "Other"},
    ]
    assert [event["type"] for event in events].count("step_start") == 1


async def test_api_message_ids_dedupe_final_messages_not_sdk_session_ids(
    engine_events,
) -> None:
    engine, events = engine_events
    for message_id in ("api-1", "api-2"):
        await engine._emit_partial(
            _stream_event(
                {
                    "type": "message_start",
                    "message": {
                        "id": message_id,
                        "content": [],
                        "usage": {"input_tokens": 2, "cache_read_input_tokens": 1},
                    },
                }
            )
        )
        await engine._emit_partial(
            _stream_event(
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                }
            )
        )
        await engine._emit_partial(
            _stream_event(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "Same output."},
                }
            )
        )
        await engine._emit_partial(
            _stream_event({"type": "content_block_stop", "index": 0})
        )
        if message_id == "api-2":
            await engine._emit_partial(
                _stream_event({"type": "message_delta", "usage": {"output_tokens": 4}})
            )
        final = _assistant_message(
            message_id,
            [{"type": "text", "text": "Same output."}],
            usage=(
                {"input_tokens": 2, "cache_read_input_tokens": 1, "output_tokens": 4}
                if message_id == "api-1"
                else {}
            ),
        )
        await engine._emit_assistant(final)
        await engine._emit_assistant(final)

    text = [
        event["delta"]["text"]
        for event in events
        if event.get("type") == "part_updated" and "text" in event.get("delta", {})
    ]
    assert "".join(text) == "Same output.Same output."
    assert engine._step_states[""].current_message_id == "api-2"
    finishes = [event for event in events if event.get("type") == "step_finish"]
    assert [event["step"] for event in finishes] == [1]
    assert finishes[0]["tokens"] == {
        "prompt_tokens": 3,
        "completion_tokens": 4,
        "total_tokens": 7,
    }
    await engine._flush_open_steps(
        Usage(prompt_tokens=8, completion_tokens=9, total_tokens=17, cost=0.3)
    )
    finishes = [event for event in events if event.get("type") == "step_finish"]
    assert [event["step"] for event in finishes] == [1, 2]
    assert finishes[-1]["tokens"] == {
        "prompt_tokens": 5,
        "completion_tokens": 5,
        "total_tokens": 10,
    }
    assert sum(event["tokens"]["total_tokens"] for event in finishes) == 17
    assert sum(event["cost"] for event in finishes) == pytest.approx(0.3)
    assert engine._step_states[""].finished_usage == Usage(
        prompt_tokens=8, completion_tokens=9, total_tokens=17, cost=0.3
    )
    before = len(finishes)
    await engine._flush_open_steps(
        Usage(prompt_tokens=8, completion_tokens=9, total_tokens=17, cost=0.3)
    )
    assert (
        len([event for event in events if event.get("type") == "step_finish"]) == before
    )


async def test_cancel_cleanup_flushes_redactor_and_finishes_inactive_step(
    engine_events,
) -> None:
    engine, events = engine_events
    await engine._emit_partial(
        _stream_event(
            {
                "type": "message_start",
                "message": {"id": "cancelled-message", "usage": {}},
            }
        )
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }
        )
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "A safe cancellation tail."},
            }
        )
    )

    class Client:
        interrupted = False

        async def interrupt(self) -> None:
            self.interrupted = True

    client = Client()
    await engine._shield_cancelled_cleanup(client)

    assert client.interrupted
    assert [event["type"] for event in events].count("step_finish") == 1
    assert {"type": "aborted", "reason": "cancelled"} in events
    text = [
        event["delta"]["text"]
        for event in events
        if event["type"] == "part_updated" and "text" in event["delta"]
    ]
    assert "".join(text) == "A safe cancellation tail."
    assert not engine._step_states[""].started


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
    from apps.harness.engines.base import RunOptions
    from apps.harness.engines.claude.message_projector import ClaudeMessageProjector
    from apps.harness.engines.claude.permissionbridge import PermissionBridge
    from apps.harness.permissions.evaluator import PermissionEvaluator

    engine, events = engine_events
    call_id = "task-call"
    task_id = "sdk-child-id"
    engine._tool_events[call_id] = {
        "source_tool": "Agent",
        "depth": 2,
        "step": 1,
        "event_arguments": (
            {"subagent_type": requested_type} if requested_type else {}
        ),
    }
    engine._pending_task_tool_ids.add(call_id)
    if hook_type:
        canonical_hook_type = canonical_subagent_type(hook_type)
        engine._agent_type_raw[task_id] = canonical_hook_type
        engine._agent_kind[task_id] = canonical_hook_type
    options = RunOptions(session_id="task-started", depth=0, max_depth=5)
    engine._options = options
    engine._agent = get_agent("build")
    engine._bridge = PermissionBridge(
        tools=engine.tools,
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
        options=options,
        agent=engine._agent,
        mode="build",
        max_depth=5,
        engine=engine,
    )
    projector = ClaudeMessageProjector(engine, cli_version="", sdk_version="")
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

    await projector.handle_message(message)

    if expected:
        assert engine._agent_type_raw[task_id] == expected
        assert engine._agent_kind[task_id] == expected
        parent, child, depth = engine._bridge.scope(engine, {"agent_id": task_id})
        assert parent == call_id
        assert child.name == expected
        assert depth == 3
        assert [event["agent"] for event in events] == [expected]
    else:
        assert task_id not in engine._agent_type_raw
        assert events == []
        assert not engine._subtask_by_tool
        assert not engine._agent_parent_tool
        assert call_id in engine._pending_task_tool_ids
        with pytest.raises(ValueError, match="Unknown Claude subagent identity"):
            engine._bridge.scope(engine, {"agent_id": task_id})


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
    outcome = await engine._message_projector.handle_message(message)
    assert outcome is not None
    assert outcome[1] == "partial result"
    assert outcome[2] == Usage(prompt_tokens=4, completion_tokens=2, total_tokens=6)


def test_result_usage_ignores_resumed_cumulative_model_usage() -> None:
    # After ``--resume`` the CLI restores ``modelUsage`` for the whole
    # conversation while ``usage`` still covers only the current run.
    result = parse_message(
        {
            "type": "result",
            "subtype": "success",
            "duration_ms": 0,
            "duration_api_ms": 0,
            "is_error": False,
            "num_turns": 1,
            "session_id": "session",
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 1000,
                "cache_creation_input_tokens": 5,
                "output_tokens": 5,
            },
            "modelUsage": {
                "claude-sonnet-4-5": {
                    "inputTokens": 30,
                    "cacheReadInputTokens": 3000,
                    "cacheCreationInputTokens": 15,
                    "outputTokens": 15,
                }
            },
            "total_cost_usd": 0.5,
        }
    )
    assert ClaudeEventNormalizer.result_usage(result) == Usage(
        prompt_tokens=1015, completion_tokens=5, total_tokens=1020, cost=0.5
    )


async def test_stream_block_order_tracks_reasoning_text_and_tool_indices(
    engine_events,
) -> None:
    engine, events = engine_events
    engine.tools = ToolRegistry()
    engine.tools.register(default_tool_registry().get("read"))
    await engine._emit_partial(
        _stream_event(
            {"type": "message_start", "message": {"id": "api-blocks", "content": []}}
        )
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            }
        )
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "Reasoning."},
            }
        )
    )
    await engine._emit_partial(
        _stream_event({"type": "content_block_stop", "index": 0})
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            }
        )
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "Answer."},
            }
        )
    )
    await engine._emit_partial(
        _stream_event({"type": "content_block_stop", "index": 1})
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {
                    "type": "tool_use",
                    "id": "tool-stream",
                    "name": "Read",
                    "input": {},
                },
            }
        )
    )
    await engine._emit_partial(
        _stream_event({"type": "content_block_stop", "index": 2})
    )

    await engine._emit_assistant(
        _assistant_message(
            "api-blocks",
            [
                {"type": "thinking", "thinking": "Reasoning.", "signature": "sig"},
                {"type": "text", "text": "Answer."},
                {
                    "type": "tool_use",
                    "id": "tool-stream",
                    "name": "Read",
                    "input": {"file_path": "/workspace/a"},
                },
            ],
        )
    )
    parts = [event for event in events if event.get("type") == "part_updated"]
    assert [event["delta"] for event in parts] == [
        {"reasoning": "Reasoning."},
        {"text": "Answer."},
    ]
    queued = [event for event in events if event.get("type") == "tool_queued"]
    assert len(queued) == 1
    assert queued[0]["call_id"] == "tool-stream"
    assert queued[0]["arguments"] == ""
    assert events.index(queued[0]) > events.index(parts[-1])


async def test_final_message_flushes_cross_delta_redaction_without_duplicate_prefix(
    engine_events,
) -> None:
    engine, events = engine_events
    engine.auth_env = {"API_TOKEN": "fixture-secret-token"}
    await engine._emit_partial(
        _stream_event(
            {"type": "message_start", "message": {"id": "api-secret", "content": []}}
        )
    )
    await engine._emit_partial(
        _stream_event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }
        )
    )
    for chunk in ("before fixture-secret-", "token after"):
        await engine._emit_partial(
            _stream_event(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": chunk},
                }
            )
        )
    final = _assistant_message(
        "api-secret", [{"type": "text", "text": "before fixture-secret-token after"}]
    )
    await engine._emit_assistant(final)
    await engine._emit_assistant(final)

    text = [
        event["delta"]["text"]
        for event in events
        if event.get("type") == "part_updated" and "text" in event.get("delta", {})
    ]
    assert "fixture-secret-token" not in "".join(text)
    assert "".join(text) == "before [redacted] after"


def _policy_engine(
    accessor: Any, rules: dict[str, str], on_permission: Any = None
) -> tuple[ClaudeEngine, list[dict[str, Any]]]:
    """Build an engine with the per-run permission bridge but no SDK process."""
    from apps.harness.agents.definitions import get_agent
    from apps.harness.engines.base import RunOptions
    from apps.harness.engines.claude.permissionbridge import PermissionBridge
    from apps.harness.permissions.evaluator import PermissionEvaluator

    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    engine = ClaudeEngine(
        tools=default_tool_registry(),
        accessor=accessor,
        emit=emit,
        evaluator=PermissionEvaluator(global_rules=rules),
    )
    options = RunOptions(
        session_id="policy-hook",
        workspace_id=accessor.workspace_id,
        on_permission=on_permission,
    )
    engine._options = options
    engine._agent = get_agent("build")
    engine._bridge = PermissionBridge(
        tools=engine.tools,
        evaluator=engine.evaluator,
        options=options,
        agent=get_agent("build"),
        mode="build",
        max_depth=2,
        engine=engine,
    )
    engine._wire_to_registry = {"Read": "read"}
    return engine, events


async def test_early_tool_queue_is_updated_by_policy_hook_without_duplicate_queue(
    fake_accessor,
) -> None:
    from claude_agent_sdk import PermissionResultAllow, ToolPermissionContext

    approvals: list[str] = []

    async def approve(**kwargs: Any) -> str:
        approvals.append(str(kwargs["call_id"]))
        return "once"

    engine, events = _policy_engine(fake_accessor, {"read": "ask"}, approve)
    await engine._emit_partial(
        _stream_event(
            {"type": "message_start", "message": {"id": "api-tool", "content": []}}
        )
    )
    await engine._emit_partial(
        _stream_event(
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
    hook = engine._bridge.hooks(engine)["PreToolUse"][0].hooks[0]
    result = await hook(
        {"tool_name": "Read", "tool_input": {"file_path": "/workspace/doc.md"}},
        "early-read",
        None,
    )

    queued = [event for event in events if event.get("type") == "tool_queued"]
    assert len(queued) == 1
    assert queued[0]["call_id"] == "early-read"
    assert queued[0]["arguments"] == ""
    assert engine._tool_events["early-read"]["event_arguments"] == {
        "path": "/workspace/doc.md"
    }
    assert result["hookSpecificOutput"]["permissionDecision"] == "ask"
    approval = await engine._bridge.can_use_tool(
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
    engine, events = _policy_engine(fake_accessor, {"read": "allow"})
    chunks = ["The frontend opens a block per part_id th", "e backend sends."]

    async def stream(event: dict[str, Any]) -> None:
        await engine._emit_partial(_stream_event(event))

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
    hook = engine._bridge.hooks(engine)["PreToolUse"][0].hooks[0]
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

    assert result["hookSpecificOutput"]["permissionDecision"] == "allow"
    kinds = [
        "reasoning" if event["type"] == "part_updated" else event["type"]
        for event in events
        if event["type"] in {"part_updated", "tool_queued", "tool_started"}
    ]
    assert kinds == ["reasoning", "reasoning", "tool_queued", "tool_started"]
    reasoning = [e["delta"]["reasoning"] for e in events if e["type"] == "part_updated"]
    assert "".join(reasoning) == "".join(chunks)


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
    from apps.harness.engines.base import RunOptions
    from apps.harness.engines.claude.permissionbridge import PermissionBridge
    from apps.harness.permissions.evaluator import PermissionEvaluator

    engine, events = engine_events
    bridge = PermissionBridge(
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
        options=RunOptions(),
        agent=get_agent("build"),
        mode="build",
        max_depth=2,
        engine=engine,
    )
    hooks = bridge.hooks(engine)
    await hooks["PreToolUse"][0].hooks[0](
        {
            "tool_name": source,
            "tool_input": {"subagent_type": "explore", "prompt": "read"},
        },
        "parent-call",
        None,
    )

    async def hook() -> None:
        await hooks["SubagentStart"][0].hooks[0](
            {"agent_id": "child-task", "agent_type": "explorer"}, None, None
        )

    async def message() -> None:
        await engine._message_projector.handle_message(
            _task_message(
                "task_started", task_type="local_agent", description="inspect"
            )
        )

    await (hook() if hook_first else message())
    await (message() if hook_first else hook())
    await engine._finish_tool_completed("parent-call", "backgrounded", parent_id=None)
    await message()
    assert bridge.scope(engine, {"agent_id": "child-task"})[1].name == "explore"
    await engine._message_projector.handle_message(
        _task_message(
            "task_progress",
            tool_use_id=None,
            description="reading",
            usage={},
            last_tool_name="Read",
        )
    )
    # An unrelated task must not settle the known agent merely by sharing a tool ID.
    await engine._message_projector.handle_message(
        _task_message(
            "task_notification",
            task_id="unregistered",
            status="completed",
            summary="not an agent",
            output_file="",
        )
    )
    await engine._message_projector.handle_message(
        _task_message(
            "task_notification",
            tool_use_id=None,
            status="completed",
            summary="done",
            output_file="",
        )
    )
    # Identity must survive normal cleanup for a later authoritative abort.
    await engine._message_projector.handle_message(
        _task_message("task_updated", tool_use_id=None, patch={"status": "killed"})
    )
    await engine._message_projector.handle_message(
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
    assert engine._step_states["parent-call"].active_calls == set()
    assert [event["summary"] for event in subtask_events if "summary" in event] == [
        "done",
        "done",
    ]


@pytest.mark.parametrize("agent_type", ["unknown", ""])
async def test_unknown_hook_identity_cannot_fall_back_to_requested_general(
    engine_events, agent_type: str
) -> None:
    engine, events = engine_events
    engine._tool_events["parent-call"] = {
        "source_tool": "Agent",
        "step": 1,
        "event_arguments": {"subagent_type": "general"},
    }
    await engine._message_projector.start_subtask(
        "child-task", "parent-call", "inspect", agent_type=agent_type
    )
    await engine._message_projector.handle_message(
        _task_message("task_started", task_type="local_agent", description="inspect")
    )
    assert events == []
    assert not engine._agent_parent_tool
