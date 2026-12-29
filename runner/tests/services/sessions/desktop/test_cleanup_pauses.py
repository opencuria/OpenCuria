"""Pauses between the attempts to end an owner that does not end."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import patch

import pytest

from src.services.sessions.desktop.cleanup_pauses import CleanupPauses
from src.services.steady_clock import CLOCK


class _Time:
    """A clock the test sets."""

    def __init__(self) -> None:
        self.seconds = 1000.0


@pytest.fixture
def time() -> Iterator[_Time]:
    clock = _Time()
    with patch.object(CLOCK, "now", side_effect=lambda: clock.seconds):
        yield clock


def test_the_pauses_grow_up_to_two_minutes(time: _Time) -> None:
    pauses = CleanupPauses()
    waited = []
    for _ in range(6):
        assert pauses.due({"one"}) == ["one"]
        pauses.begin("one")
        begun = time.seconds
        while not pauses.due({"one"}):
            time.seconds += 1
        waited.append(time.seconds - begun)
    assert waited == [15, 30, 60, 120, 120, 120]


def test_who_waits_longest_is_asked_first(time: _Time) -> None:
    pauses = CleanupPauses()
    pauses.begin("a")
    time.seconds += 1
    pauses.begin("b")
    time.seconds += 60
    pauses.begin("a")
    time.seconds += 60
    assert pauses.due({"a", "b", "new"}) == ["new", "b", "a"]


def test_an_owner_that_ended_begins_anew(time: _Time) -> None:
    pauses = CleanupPauses()
    pauses.begin("one")
    pauses.begin("one")
    assert pauses.due(set()) == []
    assert pauses.due({"one"}) == ["one"]
    pauses.begin("one")
    time.seconds += 15
    assert pauses.due({"one"}) == ["one"]
