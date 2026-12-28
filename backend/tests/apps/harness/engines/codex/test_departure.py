"""The last steps of a Codex turn in a worker it leaves."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest

from apps.harness.engines.codex import departure
from apps.harness.engines.codex.departure import TurnDeparture
from apps.harness.engines.codex.protocol import CodexProtocol, CodexProtocolError
from apps.harness.engines.codex.safe_point import SafePoint
from apps.harness.engines.codex.session_store import OpenCalls

FOUND = OpenCalls(calls={}, scripts=0, carried_out=[], fits=True)
TURN = {"threadId": "thread", "turnId": "turn"}


class _Point:
    """A safe point that is reached when the test says so."""

    def __init__(self) -> None:
        self.reached: asyncio.Future[OpenCalls | None] = asyncio.Future()

    async def reach(self) -> OpenCalls | None:
        return await self.reached

    def close(self) -> None:
        if not self.reached.done():
            self.reached.set_result(None)


class _Rpc:
    def __init__(self, failure: Exception | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.failures: list[BaseException] = []
        self.failed = asyncio.Event()
        self._failure = failure

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, params))
        if self._failure:
            raise self._failure
        return {}

    def fail(self, exc: BaseException) -> None:
        self.failures.append(exc)
        self.failed.set()


def _leave(
    rpc: _Rpc, prepare: Callable[[OpenCalls], Awaitable[None]]
) -> tuple[_Point, TurnDeparture]:
    point = _Point()
    return point, TurnDeparture(
        cast("SafePoint", point), cast("CodexProtocol", rpc), TURN, prepare
    )


async def test_the_turn_is_prepared_before_it_is_interrupted():
    rpc = _Rpc()
    seen: list[object] = []

    async def prepare(found: OpenCalls) -> None:
        seen.extend([found, list(rpc.calls)])

    point, leaving = _leave(rpc, prepare)
    point.reached.set_result(FOUND)
    await leaving.finish()
    assert seen == [FOUND, []]
    assert rpc.calls == [("turn/interrupt", TURN)]
    assert rpc.failures == []


async def test_a_turn_that_stays_is_not_interrupted():
    rpc = _Rpc()

    async def prepare(_found: OpenCalls) -> None:
        raise AssertionError("nothing leaves")

    _point, leaving = _leave(rpc, prepare)
    await leaving.stop()
    await leaving.stop()
    assert rpc.calls == []


async def test_a_turn_that_cannot_be_prepared_does_not_go_on():
    """Its calls were put off already, so it must not wait for them for ever."""
    rpc = _Rpc()

    async def prepare(_found: OpenCalls) -> None:
        raise RuntimeError("no")

    point, leaving = _leave(rpc, prepare)
    point.reached.set_result(FOUND)
    with pytest.raises(RuntimeError, match="no"):
        await leaving.finish()
    assert rpc.calls == []
    assert len(rpc.failures) == 1


@pytest.mark.parametrize("refusal", [CodexProtocolError("gone"), TimeoutError()])
async def test_an_interrupt_that_fails_ends_with_the_process(monkeypatch, refusal):
    """Nothing runs any more, so closing it is as good."""
    monkeypatch.setattr(departure, "_END_SECONDS", 0.05)
    rpc = _Rpc(refusal)

    async def prepare(_found: OpenCalls) -> None:
        pass

    point, leaving = _leave(rpc, prepare)
    point.reached.set_result(FOUND)
    await asyncio.wait_for(rpc.failed.wait(), 5)
    await leaving.finish()
    assert isinstance(rpc.failures[0], CodexProtocolError)


async def test_a_protocol_that_ends_before_is_left_to_the_turn():
    async def prepare(_found: OpenCalls) -> None:
        raise AssertionError("nothing leaves")

    point, leaving = _leave(_Rpc(), prepare)
    point.reached.set_exception(CodexProtocolError("gone"))
    await leaving.finish()
