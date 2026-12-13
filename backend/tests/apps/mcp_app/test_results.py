"""Tests for shaping MCP tool results: JSON safety, paging and clipping."""

from __future__ import annotations

import datetime
import json
import uuid
from decimal import Decimal

import pytest

from apps.mcp_app.results import (
    clip,
    compact,
    dump,
    json_safe,
    paginate,
    preview,
    timestamp,
)


def test_json_safe_converts_ids_dates_and_decimals_recursively() -> None:
    """Nested mappings, lists, tuples and sets become JSON values."""
    item_id = uuid.UUID("12345678-1234-5678-1234-567812345678")
    when = datetime.datetime(2026, 1, 2, 3, 4, 5, 678, tzinfo=datetime.UTC)

    assert json_safe(
        {
            1: item_id,
            "when": when,
            "day": datetime.date(2026, 1, 2),
            "at": datetime.time(9, 30),
            "cost": Decimal("1.25"),
            "items": (None, True, 3, [item_id]),
            "set": {"only"},
        }
    ) == {
        "1": str(item_id),
        "when": "2026-01-02T03:04:05+00:00",
        "day": "2026-01-02",
        "at": "09:30:00",
        "cost": 1.25,
        "items": [None, True, 3, [str(item_id)]],
        "set": ["only"],
    }


def test_values_json_cannot_represent_are_refused() -> None:
    """Like json.dumps, unknown objects raise TypeError."""
    with pytest.raises(TypeError, match="object is not JSON serializable"):
        json_safe({"bad": object()})


def test_dump_is_compact_and_keeps_non_ascii() -> None:
    """Readable output for the model."""
    assert dump({"name": "café", "n": [1, 2]}) == '{"name": "café","n": [1,2]}'
    assert json.loads(dump({"id": uuid.UUID(int=0)})) == {"id": str(uuid.UUID(int=0))}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            datetime.datetime(2026, 1, 2, 3, 4, 5, 999999, tzinfo=datetime.UTC),
            "2026-01-02T03:04:05+00:00",
        ),
        ("2026-01-02T03:04:05.123Z", "2026-01-02T03:04:05+00:00"),
        ("not a date", "not a date"),
        (None, None),
    ],
)
def test_timestamps_are_normalized_to_seconds(
    value: datetime.datetime | str | None, expected: str | None
) -> None:
    """Datetimes and ISO strings lose sub-second noise; garbage passes through."""
    assert timestamp(value) == expected


def test_compact_drops_only_empty_values() -> None:
    """False and 0 are meaningful and stay."""
    assert compact(
        {"a": None, "b": "", "c": [], "d": {}, "e": False, "f": 0, "g": "x"}
    ) == {"e": False, "f": 0, "g": "x"}


def test_paginate_reports_the_next_offset_while_more_remain() -> None:
    """Pages and metadata."""
    items = list(range(5))

    assert paginate(items, limit=2, offset=0) == (
        [0, 1],
        {"total": 5, "returned": 2, "has_more": True, "next_offset": 2},
    )
    assert paginate(items, limit=2, offset=4) == (
        [4],
        {"total": 5, "returned": 1, "has_more": False},
    )
    assert paginate(items, limit=2, offset=9) == (
        [],
        {"total": 5, "returned": 0, "has_more": False},
    )


def test_clip_marks_what_it_truncated() -> None:
    """The model learns how much it did not see."""
    assert clip("abcdef", 6) == "abcdef"
    assert clip("abcdef", 4) == "abcd\n… [truncated 2 more characters]"
    assert clip(None, 4) == ""


def test_preview_is_one_bounded_line() -> None:
    """Whitespace collapses; long text ends with an ellipsis."""
    assert preview("  a\n b\t c ") == "a b c"
    assert preview("x" * 10, limit=5) == "xxxx…"
    assert preview(None) == ""
