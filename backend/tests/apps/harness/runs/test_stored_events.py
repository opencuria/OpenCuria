"""Tests for events that are stored exactly once, whatever they contain."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import OperationalError

from apps.harness.runs.stored_events import storable_event, store_event


class Records:
    """A database that is away for the first attempts."""

    def __init__(self, *failures: Exception) -> None:
        self.failures = list(failures)
        self.events: list[dict[str, Any]] = []

    async def __call__(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        if self.failures:
            raise self.failures.pop(0)


def test_no_value_of_a_tool_makes_its_event_unstorable():
    event = storable_event(
        {
            "type": "tool_completed",
            "call_id": "c" * 300,
            "title": "t" * 600,
            "output": "a\x00b\ud800",
            "input": {"pa\x00th": ["\x00", {"deep": "x\x00"}], "count": 3},
            "elapsed": 1.5,
            "error": None,
        }
    )
    assert len(event["call_id"]) == 255
    assert len(event["title"]) == 512
    text = str(event)
    assert "\x00" not in text
    event["output"].encode()
    assert event["input"]["count"] == 3
    assert (event["elapsed"], event["error"]) == (1.5, None)


async def test_an_event_is_repeated_under_one_name():
    """The first attempt may have been stored although nobody could tell."""
    records = Records(OperationalError("connection lost"))
    await store_event({"type": "tool_completed", "call_id": "1"}, records)
    assert len(records.events) == 2
    assert len({event["record_id"] for event in records.events}) == 1


async def test_an_event_that_cannot_be_stored_is_not_passed_over():
    records = Records(ValueError("refused"))
    with pytest.raises(ValueError, match="refused"):
        await store_event({"type": "tool_completed", "call_id": "1"}, records)
    assert len(records.events) == 1


async def test_streamed_text_passes_as_the_provider_split_it():
    records, event = Records(), {"type": "part_updated", "delta": "\ud83d"}
    await store_event(event, records)
    assert records.events == [event]


async def test_what_the_turn_does_not_depend_on_is_tried_once():
    records = Records(OperationalError("connection lost"))
    with pytest.raises(OperationalError):
        await store_event({"type": "notice", "text": "a\x00"}, records)
    assert "record_id" not in records.events[0]
