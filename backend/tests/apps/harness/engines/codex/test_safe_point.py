"""When a running Codex turn rests, as its hold and its notifications tell."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from apps.harness.contracts.handover import PauseGate, PauseLevel
from apps.harness.engines.codex import safe_point
from apps.harness.engines.codex.activity import TurnActivity
from apps.harness.engines.codex.hold import CALL, EVERYTHING, NOTHING, REQUEST, REQUESTS
from apps.harness.engines.codex.protocol import CodexProtocolError
from apps.harness.engines.codex.safe_point import SafePoint
from apps.harness.engines.codex.session_store import OpenCalls
from tests.apps.harness.engines.codex.handover_fixtures import HeldHome


class _Turn:
    """A turn whose app-server the test plays; everything else is real."""

    def __init__(self, root: Path) -> None:
        self.gate = PauseGate()
        self.gate.begin()
        self.home = HeldHome(root)
        self.hold = self.home.hold
        self.received = 0
        self.found = OpenCalls(calls={}, scripts=0, carried_out=[], fits=True)
        self.looks = 0
        #: Runs during every look, as whatever happens meanwhile.
        self.meanwhile: Callable[[], None] = lambda: None
        self.agents: dict[str, dict[str, Any]] = {}
        self.activity = TurnActivity(
            "root",
            "turn",
            agents=lambda: self.agents,
            is_managed=lambda item: item["type"] == "dynamicToolCall",
        )
        self.point = SafePoint(self.gate, self.hold, self.activity, self, self._look)
        self.task = asyncio.create_task(self.point.reach())

    async def _look(self) -> OpenCalls:
        self.looks += 1
        found, meanwhile = self.found, self.meanwhile
        self.meanwhile = lambda: None
        meanwhile()
        return found

    def notify(self, method: str, **params: Any) -> None:
        self.received += 1
        self.point.observe(method, {"threadId": "root", "turnId": "turn", **params})

    def item(self, phase: str, kind: str, key: str) -> None:
        item = {"type": kind, "id": key, "status": "completed", "command": key}
        self.notify(f"item/{phase}", item=item)

    def end_round(self) -> None:
        self.notify("thread/tokenUsage/updated")

    def wait_at(self, kind: str, run: str = "run") -> None:
        """Report that a step stands in front of the hold."""
        self.notify(
            "hook/started",
            run={
                "id": run,
                "eventName": kind[0].lower() + kind[1:],
                "statusMessage": self.home.server.token,
            },
        )

    async def placed(self, steps: frozenset[str]) -> None:
        """Wait until exactly *steps* are held."""
        async with asyncio.timeout(10):
            while self.hold.placed != steps or bool(self.home.markers()) != bool(steps):
                await _moment()

    async def left(self) -> OpenCalls | None:
        return await asyncio.wait_for(self.task, 10)


async def _moment() -> None:
    await asyncio.sleep(0.02)


@asynccontextmanager
async def _asking(gate: PauseGate) -> AsyncGenerator[None]:
    """Let a call of the turn wait for the user."""
    gate.begin()
    asked = asyncio.create_task(gate.rest(asyncio.Event().wait(), for_user=True))
    await _moment()
    try:
        yield
    finally:
        asked.cancel()
        await asyncio.gather(asked, return_exceptions=True)


@pytest.fixture
async def turn(tmp_path: Path) -> AsyncGenerator[_Turn]:
    """A turn nobody asked to leave yet."""
    turn = _Turn(tmp_path)
    try:
        yield turn
    finally:
        turn.point.close()
        await asyncio.gather(turn.task, return_exceptions=True)


async def test_a_turn_nobody_asks_to_leave_gets_no_hold(turn):
    turn.item("started", "commandExecution", "a")
    turn.end_round()
    await _moment()
    assert (turn.hold.placed, turn.looks) == (NOTHING, 0)
    assert "hooks" not in turn.home.server.settings


async def test_a_turn_leaves_in_front_of_its_next_request(turn):
    turn.item("started", "commandExecution", "a")
    turn.gate.request(PauseLevel.SAFE_POINT)
    await turn.placed(REQUESTS)
    turn.item("completed", "commandExecution", "a")
    turn.end_round()
    await _moment()
    assert not turn.gate.leaving, "its next request may be on its way"
    turn.wait_at(REQUEST)
    assert await turn.left() == turn.found
    assert turn.gate.leaving
    assert turn.home.markers(), "the hold stays until Codex is gone"


async def test_a_request_that_is_withdrawn_lifts_the_hold(turn):
    turn.gate.request(PauseLevel.SAFE_POINT)
    await turn.placed(REQUESTS)
    turn.gate.request(PauseLevel.STAY)
    await turn.placed(NOTHING)
    assert not turn.gate.leaving


async def test_a_turn_that_waits_for_its_user_leaves_when_all_is_reported(
    turn, monkeypatch
):
    """A call may have passed before the hold; Codex reports it a moment later."""
    monkeypatch.setattr(safe_point, "SETTLE_SECONDS", 0.5)
    turn.item("started", "dynamicToolCall", "question")
    turn.found = OpenCalls(
        calls={"question": "question", "late": "exec_command"},
        scripts=0,
        carried_out=[],
        fits=True,
    )
    async with _asking(turn.gate):
        turn.gate.request(PauseLevel.WAITING)
        await turn.placed(EVERYTHING)
        await _moment()
        assert not turn.gate.leaving
        assert await turn.left() == turn.found
    assert turn.hold.age >= 0.5


async def test_calls_that_are_accounted_for_need_no_settling(turn, monkeypatch):
    monkeypatch.setattr(safe_point, "SETTLE_SECONDS", 60)
    turn.item("started", "dynamicToolCall", "question")
    turn.found = OpenCalls(
        calls={"question": "question", "held": "exec_command", "s": "wait"},
        scripts=0,
        carried_out=[],
        fits=True,
    )
    async with _asking(turn.gate):
        turn.gate.request(PauseLevel.WAITING)
        await turn.placed(EVERYTHING)
        await _moment()
        assert not turn.gate.leaving
        turn.wait_at(CALL, "pre-tool-use:held")
        await turn.left()
    assert turn.gate.leaving


async def test_a_command_beside_the_question_ends_first(turn):
    turn.item("started", "commandExecution", "a")
    async with _asking(turn.gate):
        turn.gate.request(PauseLevel.WAITING)
        await _moment()
        assert turn.hold.placed == NOTHING
        turn.item("completed", "commandExecution", "a")
        await turn.left()


async def test_a_script_is_not_cut_off_between_two_requests(turn):
    """What it would still do is lost with the process, so the round goes on."""
    turn.gate.request(PauseLevel.SAFE_POINT)
    await turn.placed(REQUESTS)
    turn.found = OpenCalls(calls={}, scripts=1, carried_out=[], fits=True)
    turn.end_round()
    turn.wait_at(REQUEST)
    await turn.placed(NOTHING)
    assert not turn.gate.leaving
    turn.found = OpenCalls(calls={}, scripts=0, carried_out=[], fits=True)
    turn.end_round()
    await turn.placed(REQUESTS)
    turn.wait_at(REQUEST)
    assert await turn.left() == turn.found


async def test_something_that_waits_behind_the_hold_passes(turn):
    turn.gate.request(PauseLevel.SAFE_POINT)
    await turn.placed(REQUESTS)
    turn.item("started", "contextCompaction", "c")
    turn.wait_at(REQUEST)
    await turn.placed(NOTHING)
    turn.item("completed", "contextCompaction", "c")
    await _moment()
    assert turn.hold.placed == NOTHING, "the round it was held in passes"
    turn.end_round()
    await turn.placed(REQUESTS)


async def test_what_happens_during_the_look_counts(turn):
    turn.gate.request(PauseLevel.SAFE_POINT)
    await turn.placed(REQUESTS)
    turn.meanwhile = turn.gate.begin
    turn.wait_at(REQUEST)
    await _moment()
    await _moment()
    assert not turn.gate.leaving
    turn.gate.end()
    await turn.left()
    assert turn.looks == 2


async def test_background_work_keeps_the_turn_without_a_hold(turn):
    turn.agents["child"] = {"finished": False, "description": "Helper"}
    turn.gate.request(PauseLevel.ALWAYS)
    await _moment()
    assert (turn.hold.placed, turn.gate.leaving) == (NOTHING, False)
    turn.agents["child"]["finished"] = True
    turn.end_round()
    await turn.placed(REQUESTS)


async def test_a_conversation_too_large_to_store_stays(turn):
    turn.gate.request(PauseLevel.ALWAYS)
    await turn.placed(REQUESTS)
    turn.found = OpenCalls(calls={}, scripts=0, carried_out=[], fits=False)
    turn.wait_at(REQUEST)
    await turn.placed(NOTHING)
    turn.end_round()
    await _moment()
    assert (turn.hold.placed, turn.gate.leaving, turn.looks) == (NOTHING, False, 1)


async def test_a_guest_without_hooks_keeps_the_turn(turn):
    turn.home.server.refuses = True
    turn.gate.request(PauseLevel.ALWAYS)
    async with asyncio.timeout(5):
        while not turn.hold.refused:
            await _moment()
    await _moment()
    assert (turn.hold.placed, turn.gate.leaving) == (NOTHING, False)


async def test_a_look_that_fails_is_repeated(turn, monkeypatch):
    monkeypatch.setattr(safe_point, "RETRY_SECONDS", 0.05)

    def away() -> None:
        raise ConnectionError("The runner is away")

    turn.meanwhile = away
    turn.gate.request(PauseLevel.SAFE_POINT)
    await turn.placed(REQUESTS)
    turn.wait_at(REQUEST)
    await turn.left()
    assert turn.looks == 2


async def test_a_turn_goes_on_when_its_calls_cannot_be_read(turn, monkeypatch):
    """It would stand still behind its hold for ever."""
    monkeypatch.setattr(safe_point, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(safe_point, "PATIENCE_SECONDS", 0.2)
    looks = 0

    async def broken() -> OpenCalls:
        nonlocal looks
        looks += 1
        raise RuntimeError("The guest program failed")

    monkeypatch.setattr(turn.point, "_look", broken)
    turn.gate.request(PauseLevel.ALWAYS)
    await turn.placed(REQUESTS)
    turn.wait_at(REQUEST)
    await turn.placed(NOTHING)
    seen = looks
    assert seen > 1, "a workspace that is away for a moment is no reason"
    turn.end_round()
    await _moment()
    assert (turn.hold.placed, turn.gate.leaving, looks) == (NOTHING, False, seen)


async def test_a_closed_turn_works_again_and_does_not_leave(turn):
    assert turn.gate.idle
    turn.gate.request(PauseLevel.SAFE_POINT)
    await turn.placed(REQUESTS)
    turn.point.close()
    turn.point.close()
    assert not turn.gate.idle
    turn.wait_at(REQUEST)
    assert await turn.left() is None
    assert not turn.gate.leaving


async def test_an_app_server_that_is_gone_ends_the_wait(turn):
    async def gone(_method: str, _params: dict[str, Any]) -> dict[str, Any]:
        raise CodexProtocolError("gone")

    turn.home.server.request = gone
    turn.gate.request(PauseLevel.SAFE_POINT)
    with pytest.raises(CodexProtocolError):
        await turn.left()
    assert not turn.gate.leaving
