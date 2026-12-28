"""Tests for the places at which a turn of the Claude CLI rests."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from apps.harness.contracts.handover import PauseGate, PauseLevel, RunPausing
from apps.harness.engines.claude.safe_point import SafePoint


def _turn() -> tuple[PauseGate, SafePoint]:
    """Return the gate of a tree whose one run works, and its safe points."""
    gate = PauseGate()
    gate.begin()
    return gate, SafePoint(gate)


def _started(task: str, **fields: Any) -> dict[str, Any]:
    return {"type": "system", "subtype": "task_started", "task_id": task, **fields}


async def test_a_turn_leaves_where_its_only_call_waits_for_clearance():
    gate, point = _turn()
    gate.request(PauseLevel.SAFE_POINT)
    assert not point.leaving, "the CLI works"
    with pytest.raises(RunPausing), point.hook(main=True):
        await point.clearance()
    assert point.leaving


async def test_a_call_passes_while_nobody_asks():
    _gate, point = _turn()
    with point.hook(main=True):
        await point.clearance()
        point.begin_call("a")
    point.end_call("a")
    assert not point.leaving


async def test_a_call_that_runs_is_waited_for():
    """Two calls of one message: the first still runs, the second waits."""
    gate, point = _turn()
    with point.hook(main=True):
        point.begin_call("a")
    gate.request(PauseLevel.SAFE_POINT)

    async def second() -> None:
        with point.hook(main=True):
            await point.clearance()

    waiting = asyncio.create_task(second())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not waiting.done()
    assert not point.leaving
    point.end_call("a")
    with pytest.raises(RunPausing):
        await waiting


async def test_a_turn_never_leaves_while_a_subagent_is_in_its_hook():
    gate, point = _turn()
    with point.hook(main=True):
        gate.request(PauseLevel.ALWAYS)
        with point.hook(main=False):
            assert not point.leaving, "the subagent's call is decided here"
        assert not point.leaving, "the main agent's hook is still at work"
    assert not point.leaving, "the CLI works again"


async def test_a_call_the_hook_let_through_belongs_to_the_turn():
    """Between the hook's answer and the result nobody else counts the call."""
    gate, point = _turn()
    with point.hook(main=True):
        point.begin_call("a")
        gate.request(PauseLevel.SAFE_POINT)
    assert not point.leaving
    point.end_call("a")
    assert not point.leaving


@pytest.mark.parametrize(
    "end",
    [
        {"subtype": "task_notification", "task_id": "t"},
        {"subtype": "task_updated", "task_id": "t", "patch": {"status": "completed"}},
        {"subtype": "background_tasks_changed", "tasks": []},
    ],
)
async def test_a_background_task_keeps_the_turn_until_it_ends(end):
    gate, point = _turn()
    point.observe(_started("t"))
    gate.request(PauseLevel.ALWAYS)
    with point.hook(main=True):
        await point.clearance()  # The agent goes on; it may work for hours.

    async def asks() -> None:
        with point.hook(main=True):
            await gate.rest(asyncio.Event().wait(), for_user=True)

    waiting = asyncio.create_task(asks())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not point.leaving
    point.observe({"type": "system", **end})
    assert point.leaving, "nobody worked when the task ended"
    with pytest.raises(RunPausing):
        await waiting


async def test_what_is_no_background_task_does_not_keep_the_turn():
    gate, point = _turn()
    point.observe(_started("t", is_backgrounded=False))
    point.observe(_started(""))
    point.observe({"type": "assistant", "task_id": "t"})
    point.observe({"type": "system", "subtype": "init", "task_id": "t"})
    gate.request(PauseLevel.SAFE_POINT)
    with pytest.raises(RunPausing), point.hook(main=True):
        await point.clearance()


async def test_the_list_of_the_cli_counts():
    """It also names tasks whose start was not reported."""
    gate, point = _turn()
    point.observe(_started("gone"))
    point.observe(
        {
            "type": "system",
            "subtype": "background_tasks_changed",
            "tasks": [{"task_id": "t"}],
        }
    )
    point.observe(
        {
            "type": "system",
            "subtype": "task_updated",
            "task_id": "t",
            "patch": {"status": "running"},
        }
    )
    gate.request(PauseLevel.SAFE_POINT)
    with point.hook(main=True):
        await point.clearance()
    point.observe({"type": "system", "subtype": "task_notification", "task_id": "t"})
    with pytest.raises(RunPausing), point.hook(main=True):
        await point.clearance()


async def test_a_turn_that_stays_goes_on_until_it_ends():
    gate, point = _turn()
    gate.request(PauseLevel.ALWAYS)
    point.stay()
    with point.hook(main=True):
        await point.clearance()
        await gate.rest(asyncio.sleep(0), for_user=True)
    assert not point.leaving
    point.close()
    point.stay()
    gate.end()
    assert point.leaving, "the rest of the tree is not held"


async def test_a_turn_whose_cli_is_gone_rests_no_more():
    """Its run settles it here; hooks that end late change nothing."""
    gate, point = _turn()
    with point.hook(main=True):
        point.close()
        gate.request(PauseLevel.ALWAYS)
    assert not point.leaving
    gate.end()
    assert point.leaving, "every unit was given back"
