"""Provider stream assembly: tool calls queue in observed order with stable ids."""

from __future__ import annotations

from typing import Any

from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    Delta,
)
from apps.harness.tools import default_tool_registry
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
)
from tests.apps.harness.support.helpers import make_runner


async def _provider_calls(step_deltas: list[Delta], *, step: int = 0) -> list[Any]:
    """Run one ``_provider_step`` with canned deltas and return its calls."""
    provider = FakeProvider([step_deltas])
    runner, _ = make_runner(provider, [])
    outcome = await runner._provider_step(model="m", messages=[], schemas=[], step=step)
    return outcome.calls


async def _provider_step_events(
    step_deltas: list[Delta], *, step: int = 0
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Run one ``_provider_step`` and return (calls, emitted events)."""
    events: list[dict[str, Any]] = []

    async def emit(event: dict[str, Any]) -> None:
        events.append(event)

    provider = FakeProvider([step_deltas])
    runner = HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        accessor=FakeAccessor(files={}),
        emit=emit,
    )
    outcome = await runner._provider_step(model="m", messages=[], schemas=[], step=step)
    return outcome.calls, events


def _queued(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return tool_queued events in emission order."""
    return [event for event in events if event.get("type") == "tool_queued"]


async def test_provider_step_text_tool_text_tool_observed_order() -> None:
    """text/tool/text/tool streams queue tools in observed provider order."""
    calls, events = await _provider_step_events(
        [
            Delta(text="t0 "),
            Delta(
                tool_calls=(
                    {
                        "index": "item-b",
                        "id": "call-b",
                        "name": "read",
                        "arguments": '{"path":"b"}',
                    },
                )
            ),
            Delta(text="t1 "),
            Delta(
                tool_calls=(
                    {
                        "index": "item-a",
                        "id": "call-a",
                        "name": "bash",
                        "arguments": '{"command":"ls"}',
                    },
                )
            ),
        ],
        step=2,
    )
    assert [(call.call_id, call.name) for call in calls] == [
        ("call-b", "read"),
        ("call-a", "bash"),
    ]
    queued = _queued(events)
    assert [event["call_id"] for event in queued] == ["call-b", "call-a"]
    # Each queued event precedes the next text delta after its position.
    kinds = [event["type"] for event in events]
    assert kinds == [
        "part_updated",
        "tool_queued",
        "part_updated",
        "tool_queued",
    ]


async def test_provider_step_string_keys_keep_observed_order_not_sorted() -> None:
    """String stream keys never reorder lexicographically (item-10 vs item-2)."""
    calls, events = await _provider_step_events(
        [
            Delta(
                tool_calls=(
                    {
                        "index": "item-10",
                        "id": "call-10",
                        "name": "read",
                        "arguments": '{"path":"a"}',
                    },
                )
            ),
            Delta(
                tool_calls=(
                    {
                        "index": "item-2",
                        "id": "call-2",
                        "name": "read",
                        "arguments": '{"path":"b"}',
                    },
                )
            ),
        ],
        step=3,
    )
    assert [call.call_id for call in calls] == ["call-10", "call-2"]
    assert [event["call_id"] for event in _queued(events)] == ["call-10", "call-2"]


async def test_provider_step_provisional_id_rebound_when_real_id_arrives() -> None:
    """A slot queued without an id is rebound when the real id arrives later."""
    part_a = '{"path'
    part_b = '":"a"}'
    calls, events = await _provider_step_events(
        [
            Delta(tool_calls=({"index": 0, "name": "read", "arguments": part_a},)),
            Delta(tool_calls=({"index": 0, "id": "real-1", "arguments": part_b},)),
        ],
        step=5,
    )
    assert len(calls) == 1
    assert calls[0].call_id == "real-1"
    assert calls[0].arguments == {"path": "a"}
    queued = _queued(events)
    assert len(queued) == 1
    # First fragment had no id: the queued event carries the unique
    # provisional id; the service rebinds it on tool_started.
    assert queued[0]["call_id"] == "call-5-0"
    assert queued[0]["tool"] == "read"


async def test_provider_step_same_index_different_ids_split() -> None:
    """A reused stream index never glues two call IDs into one string."""
    calls = await _provider_calls(
        [
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "a1",
                        "name": "read",
                        "arguments": '{"path":"',
                    },
                )
            ),
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "b2",
                        "name": "read",
                        "arguments": '{"path":"b"}',
                    },
                )
            ),
        ]
    )
    assert len(calls) == 2
    assert calls[0].call_id == "a1"
    assert calls[0].raw_arguments == '{"path":"'
    assert calls[1].call_id == "b2"
    assert calls[1].arguments == {"path": "b"}


async def test_provider_step_fragmented_args_same_key_concatenated() -> None:
    """Fragments sharing one stream key concatenate into a single call."""
    calls = await _provider_calls(
        [
            Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "a1",
                        "name": "read",
                        "arguments": '{"path":"a',
                    },
                )
            ),
            Delta(tool_calls=({"index": 0, "arguments": '.txt"}'},)),
            Delta(
                tool_calls=(
                    {
                        "index": "item-y",
                        "id": "b2",
                        "name": "read",
                        "arguments": '{"path":"y"}',
                    },
                )
            ),
        ]
    )
    assert len(calls) == 2
    assert calls[0].call_id == "a1"
    assert calls[0].arguments == {"path": "a.txt"}
    assert calls[1].call_id == "b2"
    assert calls[1].arguments == {"path": "y"}
