"""Synthetic Claude SDK stream and result normalization tests."""

from __future__ import annotations

from claude_agent_sdk import ResultMessage
from claude_agent_sdk._internal.message_parser import parse_message

from apps.harness.engines.claude.events import ClaudeEventNormalizer
from apps.harness.providers.base import Usage
from tests.apps.harness.engines.claude.events_fixtures import stream_event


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
