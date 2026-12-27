"""Tests for projecting Claude SDK stream output into ordered steps and text."""

from __future__ import annotations

from typing import Any

import pytest
from claude_agent_sdk._internal.message_parser import parse_message

from apps.harness.contracts.handover import SKIPPED_CALL_OUTPUT
from apps.harness.engines.claude.deferred_calls import DeferredCall, DeferredCalls
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.engines.claude.runtime_state import CLI_TOTAL_COST_KEY
from apps.harness.providers.base import Usage
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.claude.events_fixtures import stream_event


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
        stream_event({"type": "message_start", "message": {"id": "api-prefix"}})
    )
    for delta in (
        {"type": f"{slot}_delta", slot: "Hel"},
        {"type": "input_json_delta", "partial_json": "{}"},
    ):
        await engine._emit_partial(
            stream_event({"type": "content_block_delta", "index": 0, "delta": delta})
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
            stream_event(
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
            stream_event(
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                }
            )
        )
        await engine._emit_partial(
            stream_event(
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "Same output."},
                }
            )
        )
        await engine._emit_partial(
            stream_event({"type": "content_block_stop", "index": 0})
        )
        if message_id == "api-2":
            await engine._emit_partial(
                stream_event({"type": "message_delta", "usage": {"output_tokens": 4}})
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
    assert engine.step_states[""].current_message_id == "api-2"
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
    assert engine.step_states[""].finished_usage == Usage(
        prompt_tokens=8, completion_tokens=9, total_tokens=17, cost=0.3
    )
    before = len(finishes)
    await engine._flush_open_steps(
        Usage(prompt_tokens=8, completion_tokens=9, total_tokens=17, cost=0.3)
    )
    assert (
        len([event for event in events if event.get("type") == "step_finish"]) == before
    )


async def test_stream_block_order_tracks_reasoning_text_and_tool_indices(
    engine_events,
) -> None:
    engine, events = engine_events
    engine.tools = ToolRegistry()
    engine.tools.register(default_tool_registry().get("read"))
    await engine._emit_partial(
        stream_event(
            {"type": "message_start", "message": {"id": "api-blocks", "content": []}}
        )
    )
    await engine._emit_partial(
        stream_event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            }
        )
    )
    await engine._emit_partial(
        stream_event(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "Reasoning."},
            }
        )
    )
    await engine._emit_partial(stream_event({"type": "content_block_stop", "index": 0}))
    await engine._emit_partial(
        stream_event(
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            }
        )
    )
    await engine._emit_partial(
        stream_event(
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "Answer."},
            }
        )
    )
    await engine._emit_partial(stream_event({"type": "content_block_stop", "index": 1}))
    await engine._emit_partial(
        stream_event(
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
    await engine._emit_partial(stream_event({"type": "content_block_stop", "index": 2}))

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
        stream_event(
            {"type": "message_start", "message": {"id": "api-secret", "content": []}}
        )
    )
    await engine._emit_partial(
        stream_event(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }
        )
    )
    for chunk in ("before fixture-secret-", "token after"):
        await engine._emit_partial(
            stream_event(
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


async def test_a_step_stays_open_until_its_calls_settle(engine_events) -> None:
    engine, events = engine_events
    assert await engine.start_new_step() == 1
    state = engine.step_states[""]
    state.active_calls.add("call")
    state.awaiting_next_step = True
    assert await engine.start_new_step() == 1
    state.active_calls.clear()
    state.awaiting_next_step = False
    assert await engine.start_new_step() == 1
    state.awaiting_next_step = True
    assert await engine.start_new_step() == 2
    assert [e["type"] for e in events] == ["step_start", "step_finish", "step_start"]
    assert engine._steps == 2


async def test_an_open_api_message_keeps_its_step(engine_events) -> None:
    engine, events = engine_events
    await engine.start_new_step()
    state = engine.step_states[""]
    state.current_message_id = "api-1"
    state.awaiting_next_step = True
    assert await engine.start_new_step() == 1
    assert [e["type"] for e in events] == ["step_start"]


async def test_child_scopes_publish_to_their_parent(engine_events) -> None:
    engine, events = engine_events
    child_events: list[tuple[str, dict[str, Any]]] = []

    async def on_child(parent: str, event: dict[str, Any]) -> None:
        child_events.append((parent, event))

    engine.on_child_event = on_child
    assert await engine.start_new_step("task-call") == 1
    assert events == []
    assert child_events == [("task-call", {"type": "step_start", "step": 1})]
    assert engine._steps == 0


async def test_finishing_reports_the_message_usage_once(engine_events) -> None:
    engine, events = engine_events
    await engine._finish_step("")
    assert events == []
    await engine.start_new_step()
    state = engine.step_states[""]
    state.current_message_id = "api-1"
    engine._record_message_usage(
        state, "api-1", {"input_tokens": 5, "output_tokens": 1}
    )
    engine._record_message_usage(
        state, "api-1", {"input_tokens": 3, "output_tokens": 4}
    )
    await engine._finish_step("")
    await engine._finish_step("")
    finishes = [e for e in events if e["type"] == "step_finish"]
    assert finishes == [
        {
            "type": "step_finish",
            "step": 1,
            "tokens": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
            "cost": 0.0,
        }
    ]
    assert state.finished_usage.total_tokens == 9


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (None, 0.0),
        ({}, 0.0),
        ({CLI_TOTAL_COST_KEY: 1.25}, 1.25),
        ({CLI_TOTAL_COST_KEY: 2}, 2.0),
        ({CLI_TOTAL_COST_KEY: True}, 0.0),
        ({CLI_TOTAL_COST_KEY: "1.5"}, 0.0),
        ({CLI_TOTAL_COST_KEY: -1.0}, 0.0),
        ({CLI_TOTAL_COST_KEY: float("inf")}, 0.0),
        ({CLI_TOTAL_COST_KEY: float("nan")}, 0.0),
    ],
)
def test_the_stored_cost_baseline_ignores_malformed_values(stored, expected) -> None:
    assert ClaudeEngine._stored_cost_baseline(stored) == expected


@pytest.mark.parametrize(
    ("baseline", "total", "expected"),
    [
        (0.0, 0.4, 0.4),
        (1.0, 1.25, 0.25),
        (1.0, 0.3, 0.3),
        (0.0, float("nan"), 0.0),
        (0.0, float("inf"), 0.0),
    ],
)
def test_run_usage_is_the_cost_beyond_the_restored_total(
    engine_events, baseline, total, expected
) -> None:
    engine, _ = engine_events
    engine._cost_baseline = baseline
    usage = Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2, cost=total)
    run = engine._per_run_usage(usage)
    assert run.cost == pytest.approx(expected)
    assert run.total_tokens == 2


async def test_open_child_scopes_finish_before_the_root(engine_events) -> None:
    engine, events = engine_events
    child: list[dict[str, Any]] = []

    async def on_child(parent: str, event: dict[str, Any]) -> None:
        child.append(event)

    engine.on_child_event = on_child
    await engine.start_new_step("task-call")
    engine.step_states["task-call"].finished_usage = Usage()
    await engine._flush_open_steps(Usage(prompt_tokens=2, total_tokens=2))
    assert [e["type"] for e in child] == ["step_start", "step_finish"]
    root = engine.step_states[""]
    # A closed root step is not reopened; result usage is reconciled into it.
    assert [e["type"] for e in events] == []
    assert root.finished_usage.prompt_tokens == 2


async def test_finished_blocks_flush_their_held_tail_in_order(engine_events) -> None:
    """With credentials to protect, a block's held tail ends with its block."""
    engine, events = engine_events
    engine.auth_env = {"API_TOKEN": "fixture-secret-token"}
    await engine._emit_partial(
        stream_event({"type": "message_start", "message": {"id": "api-tail"}})
    )
    for index, (slot, text) in enumerate([("thinking", "Thought."), ("text", "Done.")]):
        await engine._emit_partial(
            stream_event(
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": {"type": slot, slot: ""},
                }
            )
        )
        await engine._emit_partial(
            stream_event(
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": f"{slot}_delta", slot: text},
                }
            )
        )
        await engine._emit_partial(
            stream_event({"type": "content_block_stop", "index": index})
        )
    parts = [e["delta"] for e in events if e["type"] == "part_updated"]
    fields = [next(iter(delta)) for delta in parts]
    assert fields == sorted(fields, key=lambda f: f == "text")
    assert "".join(d.get("reasoning", "") for d in parts) == "Thought."
    assert "".join(d.get("text", "") for d in parts) == "Done."


async def test_a_message_of_the_model_closes_the_calls_it_passed_over(
    engine_events,
) -> None:
    """The model asks again with its next message, if at all."""
    engine, events = engine_events
    engine._turns = 4
    call = DeferredCall("b", "b", "Bash", "identity", "bash", 1, queued=True)
    engine.deferred = DeferredCalls([call])
    for number in (1, 2):
        assert engine.deferred.expects("Bash")
        await engine._emit_partial(
            stream_event({"type": "message_start", "message": {"id": f"m-{number}"}})
        )
    assert engine._turns == 6
    (closed,) = [event for event in events if event["type"] == "tool_completed"]
    assert (closed["call_id"], closed["step"]) == ("b", 1)
    assert closed["output"] == SKIPPED_CALL_OUTPUT


async def test_a_moved_turn_counts_what_it_used_before(engine_events) -> None:
    engine, _ = engine_events
    engine._cost_baseline = 0.75
    engine._usage_before = Usage(10, 20, 30, 0.5)
    total = engine._per_run_usage(Usage(1, 2, 3, 0.85))
    assert (total.prompt_tokens, total.completion_tokens) == (11, 22)
    assert (total.total_tokens, total.cost) == (33, pytest.approx(0.6))
