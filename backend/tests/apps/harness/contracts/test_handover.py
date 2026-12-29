"""The gate decides in one instant that a whole run tree leaves its worker."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from apps.harness.contracts.handover import (
    HandoverFailedError,
    PauseGate,
    PauseLevel,
    RunPausing,
)


@contextmanager
def _working(gate: PauseGate) -> Generator[None]:
    """Work for the tree of *gate* as a run does."""
    gate.begin()
    try:
        yield
    finally:
        gate.end()


async def _settle() -> None:
    """Let every ready task run."""
    for _ in range(10):
        await asyncio.sleep(0)


async def test_without_a_request_nothing_holds_or_leaves() -> None:
    gate = PauseGate()
    with _working(gate):
        await gate.clearance()
        assert await gate.rest(asyncio.sleep(0, "answer"), for_user=True) == "answer"
    assert not gate.leaving


async def test_a_waiting_tree_leaves_at_once_and_its_waits_end_unanswered() -> None:
    gate = PauseGate()
    answered = asyncio.Event()

    async def ask() -> None:
        with _working(gate):
            await gate.rest(answered.wait(), for_user=True)

    waits = [asyncio.create_task(ask()) for _ in range(2)]
    await _settle()
    gate.request(PauseLevel.WAITING)
    assert gate.leaving
    # An answer that arrives now must be found by the next worker.
    answered.set()
    results = await asyncio.gather(*waits, return_exceptions=True)
    assert [type(result) for result in results] == [RunPausing, RunPausing]


async def test_a_working_sibling_keeps_a_waiting_tree_until_it_is_done() -> None:
    gate = PauseGate()
    gate.begin()
    ask = asyncio.create_task(gate.rest(asyncio.Event().wait(), for_user=True))
    gate.begin()
    await _settle()
    gate.request(PauseLevel.WAITING)
    assert not gate.leaving
    gate.end()
    assert gate.leaving
    with pytest.raises(RunPausing):
        await ask


async def test_waiting_level_needs_someone_who_waits_for_the_user() -> None:
    gate = PauseGate()
    gate.request(PauseLevel.WAITING)
    with _working(gate):
        await gate.clearance()
        with gate.resting():
            assert not gate.leaving
    assert not gate.leaving


async def test_a_tree_whose_runs_are_yet_to_come_does_not_leave() -> None:
    """It may begin in a worker that is stopping already."""
    gate = PauseGate()
    gate.request(PauseLevel.ALWAYS)
    assert not gate.leaving
    gate.begin()
    assert not gate.leaving
    gate.end()
    assert gate.leaving


async def test_safe_point_holds_new_work_until_the_rest_is_done() -> None:
    gate = PauseGate()
    gate.begin()
    gate.begin()
    held = asyncio.create_task(gate.clearance())
    gate.request(PauseLevel.SAFE_POINT)
    await _settle()
    assert not held.done()
    assert not gate.leaving
    gate.end()
    assert gate.leaving
    with pytest.raises(RunPausing):
        await held


async def test_a_withdrawn_request_lets_held_work_go_on() -> None:
    gate = PauseGate()
    gate.begin()
    gate.begin()
    held = asyncio.create_task(gate.clearance())
    gate.request(PauseLevel.SAFE_POINT)
    await _settle()
    gate.request(PauseLevel.STAY)
    await asyncio.wait_for(held, 1)
    gate.end()
    assert not gate.leaving


async def test_a_more_urgent_request_keeps_holding() -> None:
    gate = PauseGate()
    gate.begin()
    gate.begin()
    held = asyncio.create_task(gate.clearance())
    gate.request(PauseLevel.SAFE_POINT)
    await _settle()
    gate.request(PauseLevel.ALWAYS)
    await _settle()
    assert not held.done()
    gate.end()
    with pytest.raises(RunPausing):
        await held


async def test_an_anchored_tree_only_leaves_when_it_has_to() -> None:
    gate = PauseGate()
    anchored = False
    gate.anchor(lambda: anchored)
    gate.begin()
    gate.begin()
    held = asyncio.create_task(gate.clearance())
    gate.request(PauseLevel.SAFE_POINT)
    await _settle()
    assert not held.done()
    anchored = True
    gate.end()
    await asyncio.wait_for(held, 1)
    await gate.clearance()
    assert not gate.leaving
    gate.request(PauseLevel.ALWAYS)
    with pytest.raises(RunPausing):
        await gate.clearance()


async def test_a_firm_anchor_holds_until_it_lets_go() -> None:
    """What still acts on its own cannot be left behind, however urgent it is."""
    gate = PauseGate()
    acting = True
    gate.anchor(lambda: acting, firm=True)
    gate.begin()
    gate.request(PauseLevel.ALWAYS)
    await gate.clearance()
    ask = asyncio.create_task(gate.rest(asyncio.Event().wait(), for_user=True))
    await _settle()
    assert not gate.leaving
    acting = False
    assert not gate.leaving
    # Nobody works who would notice it: the one that let go says so.
    gate.reconsider()
    assert gate.leaving
    with pytest.raises(RunPausing):
        await ask


async def test_looking_again_changes_nothing_for_a_tree_that_works() -> None:
    gate = PauseGate()
    gate.begin()
    gate.request(PauseLevel.ALWAYS)
    gate.reconsider()
    assert not gate.leaving


def test_a_failed_move_says_why_and_how_to_go_on() -> None:
    text = str(HandoverFailedError("its state could not be stored"))
    assert "its state could not be stored" in text
    assert "Send another message to continue." in text


async def test_cancelled_rest_cancels_its_work_and_keeps_counting() -> None:
    gate = PauseGate()
    ended = asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()

    gate.begin()
    rest = asyncio.create_task(gate.rest(work()))
    await _settle()
    rest.cancel()
    with pytest.raises(asyncio.CancelledError):
        await rest
    assert ended.is_set()
    # The cancelled strand still works (it cleans up), so the tree stays.
    gate.request(PauseLevel.ALWAYS)
    assert not gate.leaving
    gate.end()
    assert gate.leaving


async def test_failing_work_raises_its_own_error() -> None:
    gate = PauseGate()

    async def work() -> None:
        raise ValueError("refused")

    gate.begin()
    with pytest.raises(ValueError, match="refused"):
        await gate.rest(work())


async def test_a_tree_waits_for_its_user_only_while_nobody_works() -> None:
    gate = PauseGate()
    gate.begin()
    assert not gate.idle
    ask = asyncio.create_task(gate.rest(asyncio.Event().wait(), for_user=True))
    await _settle()
    assert gate.idle
    assert gate.asking
    with _working(gate):
        assert not gate.asking, "a call beside the question still runs"
    assert gate.asking
    ask.cancel()
    await asyncio.gather(ask, return_exceptions=True)
    assert not gate.asking


async def test_an_engine_is_only_pressed_when_its_own_anchor_is_left() -> None:
    """Otherwise it would bring its turn to rest in vain."""
    gate = PauseGate()
    held = True

    def own() -> bool:
        return True

    gate.anchor(own, firm=True)
    gate.anchor(lambda: held)
    gate.begin()
    gate.request(PauseLevel.SAFE_POINT)
    assert gate.pressing(own) is PauseLevel.STAY
    gate.request(PauseLevel.ALWAYS)
    assert gate.pressing(own) is PauseLevel.ALWAYS
    gate.request(PauseLevel.SAFE_POINT)
    held = False
    assert gate.pressing(own) is PauseLevel.SAFE_POINT


async def test_a_tree_that_does_not_ask_is_not_pressed_by_a_drain() -> None:
    gate = PauseGate()

    def own() -> bool:
        return True

    gate.anchor(own, firm=True)
    gate.begin()
    gate.request(PauseLevel.WAITING)
    assert gate.pressing(own) is PauseLevel.STAY
    ask = asyncio.create_task(gate.rest(asyncio.Event().wait(), for_user=True))
    await _settle()
    assert gate.pressing(own) is PauseLevel.WAITING
    assert not gate.leaving
    ask.cancel()
    await asyncio.gather(ask, return_exceptions=True)


async def test_a_watcher_learns_of_requests_work_and_anchors() -> None:
    gate = PauseGate()
    seen: list[tuple[bool, bool]] = []
    gate.watch(lambda: seen.append((gate.idle, gate.asking)))
    gate.begin()
    assert seen == [(False, False)]
    with gate.resting(for_user=True):
        assert seen[-1] == (True, True)
    assert seen[-1] == (False, False)
    count = len(seen)
    gate.request(PauseLevel.SAFE_POINT)
    gate.reconsider()
    assert len(seen) == count + 2


async def test_nothing_begins_once_a_waiting_tree_leaves() -> None:
    """A drain only takes those who wait; what they wait beside ends with them."""
    gate = PauseGate()
    gate.begin()
    ask = asyncio.create_task(gate.rest(asyncio.Event().wait(), for_user=True))
    await _settle()
    gate.request(PauseLevel.WAITING)
    assert gate.leaving
    with pytest.raises(RunPausing):
        await ask
    with pytest.raises(RunPausing):
        await gate.clearance()
