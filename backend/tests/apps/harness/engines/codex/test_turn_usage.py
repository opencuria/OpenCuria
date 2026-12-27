"""Codex context occupancy stays separate from cumulative turn accounting."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.engines.codex.engine import CodexEngine
from apps.harness.engines.codex.turn import CodexSession
from apps.harness.providers.base import Usage
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.engines.codex.codex_fixtures import auth, codex_engine

EngineEvents = tuple[CodexEngine, list[dict[str, Any]]]


def notification(**params: Any) -> dict[str, Any]:
    """Build the pinned runtime's thread-scoped token notification."""
    return {
        "method": "thread/tokenUsage/updated",
        "params": {
            "threadId": "thread",
            "turnId": "turn",
            "tokenUsage": {
                "total": {
                    "inputTokens": 1200,
                    "outputTokens": 300,
                    "totalTokens": 1500,
                },
                "last": {"inputTokens": 400, "outputTokens": 100, "totalTokens": 500},
                "modelContextWindow": 258400,
            },
            **params,
        },
    }


@pytest.fixture
def engine() -> EngineEvents:
    """Start at a resumed baseline without requiring a workspace process."""
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    runtime = codex_engine(ToolRegistry(), session=CodexSession(auth=auth()), emit=emit)
    runtime.thread_id, runtime.turn_id = "thread", "turn"
    runtime.stream.usage_baseline = Usage(1000, 200, 1200)
    return runtime, events


async def test_usage_streams_current_context_without_counting_history_twice(
    engine: EngineEvents,
) -> None:
    runtime, events = engine
    for _ in range(2):
        await runtime._notification(notification())
    assert runtime.stream.usage == Usage(200, 100, 300)
    assert runtime.stream.usage_total["totalTokens"] == 1500
    context = {
        "prompt_tokens": 400,
        "completion_tokens": 100,
        "total_tokens": 500,
        "context_length": 258400,
    }
    assert runtime.stream.context_usage == context
    assert events[-1] == {
        "type": "part_updated",
        "step": 1,
        "delta": {"context": context},
    }


@pytest.mark.parametrize(
    ("params", "terminal"),
    [({"threadId": "unrelated"}, False), ({"turnId": "old"}, False), ({}, True)],
)
async def test_usage_ignores_other_threads_stale_turns_and_terminal_updates(
    engine: EngineEvents, params: dict[str, str], terminal: bool
) -> None:
    runtime, events = engine
    if terminal:
        runtime.terminal.set()
    await runtime._notification(notification(**params))
    assert runtime.stream.usage == Usage()
    assert runtime.stream.context_usage == {}
    assert events == []


async def test_usage_starts_from_the_total_codex_resumed_with(
    engine: EngineEvents,
) -> None:
    """Codex tells it for the turn before, ahead of this one."""
    runtime, events = engine
    await runtime._notification(notification(turnId="old"))
    assert (runtime.stream.usage, events) == (Usage(), [])
    total = {"inputTokens": 1300, "outputTokens": 350, "totalTokens": 1650}
    await runtime._notification(notification(tokenUsage={"total": total}))
    assert runtime.stream.usage == Usage(100, 50, 150)


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        [],
        "invalid",
        {},
        {"inputTokens": True},
        {"inputTokens": -1, "outputTokens": 2, "totalTokens": 1},
    ],
)
async def test_invalid_usage_does_not_clear_previous_snapshots(
    engine: EngineEvents, invalid: Any
) -> None:
    runtime, events = engine
    await runtime._notification(notification())
    stream = runtime.stream
    previous = stream.usage, stream.usage_total, stream.context_usage
    events.clear()
    await runtime._notification(
        notification(tokenUsage={"total": invalid, "last": invalid})
    )
    assert (stream.usage, stream.usage_total, stream.context_usage) == previous
    assert events == []
