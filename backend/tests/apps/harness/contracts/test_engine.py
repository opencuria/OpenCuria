"""Tests for what every engine gets with a turn and says about it."""

from __future__ import annotations

import asyncio

from apps.harness.contracts.engine import EventNotStoredError, RunOptions
from apps.harness.contracts.handover import PauseLevel


async def test_a_turn_nobody_moves_never_pauses():
    """Whoever starts a turn without a gate of its own gets one that stays."""
    opts, other = RunOptions(), RunOptions()
    other.pause.request(PauseLevel.ALWAYS)
    opts.pause.begin()
    await opts.pause.clearance()
    answer = asyncio.sleep(0, result="yes")
    assert await opts.pause.rest(answer, for_user=True) == "yes"
    assert not opts.pause.leaving
    assert opts.resume is None


def test_an_event_that_was_not_stored_tells_the_user_what_to_do():
    error = str(EventNotStoredError("tool_completed"))
    assert "Send another message to continue." in error
    assert "tool_completed" in error
