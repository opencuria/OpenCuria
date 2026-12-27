"""What the runner keeps of requests, for how long and how much of it."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from unittest.mock import patch

import pytest

from src.generated import realtime_runner as protocol
from src.interfaces.websocket import request_ledger
from src.interfaces.websocket.request_ledger import Reply, RequestLedger


@pytest.fixture
def ledger() -> RequestLedger:
    return RequestLedger()


@pytest.fixture
def clock() -> Iterator[list[float]]:
    now = [1000.0]
    with patch.object(request_ledger.time, "monotonic", lambda: now[0]):
        yield now


def _reply(request_id: str) -> Reply[protocol.FilesListResult]:
    return Reply(
        protocol.FILES_LIST_RESULT,
        {"workspace_id": "w", "request_id": request_id, "path": "/", "entries": []},
    )


async def test_a_running_request_is_known_until_its_task_is_done(
    ledger: RequestLedger,
) -> None:
    release = asyncio.Event()

    async def run() -> None:
        await release.wait()

    task = asyncio.create_task(run())
    ledger.begin("r1", task)
    assert ledger.knows("r1")
    assert ledger.reply("r1") is None
    assert ledger.running() == {"r1": task}
    release.set()
    await task
    await asyncio.sleep(0)
    # It ended without an answer, so a copy of it is taken up.
    assert not ledger.knows("r1")


def test_a_reply_is_kept_until_the_backend_confirms_it(ledger: RequestLedger) -> None:
    replies = [_reply("r1"), _reply("r2")]
    for reply in replies:
        assert ledger.finish(reply.payload["request_id"], reply, 10) == []
    assert ledger.replies() == replies
    assert ledger.reply("r1") is replies[0]

    assert ledger.acknowledge(["r1", "unknown", "r1x"]) == [replies[0]]
    assert ledger.replies() == [replies[1]]
    # A copy that is still under way must not start it again.
    assert ledger.knows("r1")
    assert ledger.reply("r1") is None
    assert not ledger.knows("unknown")
    assert ledger.acknowledge(["r1"]) == []


def test_the_oldest_replies_make_room(ledger: RequestLedger) -> None:
    half = request_ledger.KEPT_BYTES // 2
    first, second, third = (_reply(each) for each in ("r1", "r2", "r3"))
    assert ledger.finish("r1", first, half) == []
    assert ledger.finish("r2", second, half) == []
    assert ledger.finish("r3", third, half) == [first]
    assert ledger.replies() == [second, third]
    # Nothing fits beside a reply that is too large for the ledger by itself.
    huge = _reply("r4")
    dropped = ledger.finish("r4", huge, request_ledger.KEPT_BYTES + 1)
    assert dropped == [second, third, huge]
    assert ledger.replies() == []
    assert not ledger.knows("r4")
    assert ledger.finish("r5", first, 2 * half) == []


def test_replies_nobody_confirms_expire(
    ledger: RequestLedger, clock: list[float]
) -> None:
    old, new = _reply("r1"), _reply("r2")
    ledger.finish("r1", old, 10)
    clock[0] += request_ledger.KEPT_SECONDS
    ledger.finish("r2", new, 10)
    assert ledger.expire() == []
    clock[0] += 1
    assert ledger.expire() == [old]
    assert ledger.replies() == [new]
    assert not ledger.knows("r1")


def test_confirmed_requests_are_forgotten_in_time_and_number(
    ledger: RequestLedger, clock: list[float]
) -> None:
    with patch.object(request_ledger, "KNOWN_REQUESTS", 2):
        for request_id in ("r1", "r2", "r3"):
            ledger.finish(request_id, _reply(request_id), 1)
            ledger.acknowledge([request_id])
    assert [ledger.knows(each) for each in ("r1", "r2", "r3")] == [False, True, True]
    clock[0] += request_ledger.KEPT_SECONDS + 1
    assert ledger.expire() == []
    assert not ledger.knows("r3")


async def test_a_cancelled_request_stays_over(ledger: RequestLedger) -> None:
    task = asyncio.create_task(asyncio.sleep(60))
    ledger.begin("r1", task)
    ledger.finish("r2", _reply("r2"), 10)
    for request_id in ("r1", "r2", "never-seen"):
        ledger.cancel(request_id)
        assert ledger.knows(request_id)
    await asyncio.wait({task})
    assert task.cancelled()
    assert ledger.replies() == []
