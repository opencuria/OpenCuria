"""Tests for the settings and evolving state of one native agent turn."""

from __future__ import annotations

import pytest

from apps.harness.agents.definitions import get_agent
from apps.harness.compaction import ModelLimits, usable
from apps.harness.contracts.engine import RunOptions
from apps.harness.native.turn import NativeTurn
from apps.harness.providers.base import Usage


def _turn(
    context_length: int = 0, max_output_tokens: int = 0, *, auto_compact: bool = True
) -> NativeTurn:
    return NativeTurn(
        agent=get_agent("build"),
        model="m",
        mode="build",
        opts=RunOptions(
            context_length=context_length,
            max_output_tokens=max_output_tokens,
            auto_compact=auto_compact,
        ),
        schemas=[],
    )


def test_limits_come_from_the_run_options() -> None:
    turn = _turn(context_length=100_000, max_output_tokens=8_000)
    assert turn.limits == ModelLimits(context_length=100_000, max_output_tokens=8_000)
    assert turn.cwd == "/workspace"
    assert (turn.depth, turn.messages, turn.scope) == (0, [], None)


@pytest.mark.parametrize(
    ("max_steps", "step", "expected"),
    [(None, 1000, False), (3, 2, False), (3, 3, True), (3, 4, True)],
)
def test_only_a_configured_last_step_is_last(max_steps, step, expected) -> None:
    turn = _turn()
    turn.max_steps = max_steps
    assert turn.is_last(step) is expected


def test_overflow_follows_the_usable_context() -> None:
    turn = _turn(context_length=100_000, max_output_tokens=8_000)
    limit = usable(turn.limits)
    below = Usage(prompt_tokens=limit - 1, completion_tokens=0, total_tokens=limit - 1)
    at = Usage(prompt_tokens=limit, completion_tokens=0, total_tokens=limit)
    assert turn.overflowing(below) is False
    assert turn.overflowing(at) is True


def test_overflow_needs_auto_compaction_and_a_known_context() -> None:
    huge = Usage(prompt_tokens=10**9, completion_tokens=0, total_tokens=10**9)
    assert _turn(context_length=100_000, auto_compact=False).overflowing(huge) is False
    assert _turn(context_length=0).overflowing(huge) is False


def test_a_reported_total_counts_over_its_parts() -> None:
    """Providers that report a total (e.g. with cache reads) are taken by it."""
    turn = _turn(context_length=100_000, max_output_tokens=8_000)
    limit = usable(turn.limits)
    usage = Usage(prompt_tokens=10, completion_tokens=10, total_tokens=limit)
    assert turn.overflowing(usage) is True
