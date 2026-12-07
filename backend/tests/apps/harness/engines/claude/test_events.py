"""Synthetic Claude SDK stream and result normalization tests."""

from __future__ import annotations

from typing import Any

import pytest
from claude_agent_sdk import ResultMessage
from claude_agent_sdk._internal.message_parser import parse_message

from apps.harness.engines.claude.events import ClaudeEventNormalizer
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


async def test_cancel_cleanup_flushes_redactor_and_finishes_inactive_step(
    engine_events,
) -> None:
    engine, events = engine_events
    await engine._emit_partial(
        stream_event(
            {
                "type": "message_start",
                "message": {"id": "cancelled-message", "usage": {}},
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
    assert not engine.step_states[""].started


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
    assert isinstance(result, ResultMessage)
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
