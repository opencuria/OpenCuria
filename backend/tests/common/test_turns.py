"""Turns: one after the other per key, and nothing without its beginning."""

from __future__ import annotations

import asyncio

from common.exceptions import ConflictError
from common.turns import Turns


async def test_work_of_a_key_runs_one_after_the_other_as_it_arrived() -> None:
    turns: Turns[str] = Turns()
    done: list[str] = []

    async def work(key: str, name: str, pauses: int) -> None:
        async with turns.turn(key):
            for _ in range(pauses):
                await asyncio.sleep(0)
            done.append(name)

    await asyncio.gather(
        work("a", "a1", 9), work("a", "a2", 0), work("b", "b1", 1), work("a", "a3", 3)
    )
    assert done == ["b1", "a1", "a2", "a3"]
    assert not turns._queues


async def test_a_conflict_gives_up_what_waits_behind_it_and_nothing_later() -> None:
    turns: Turns[str] = Turns()
    away = asyncio.Event()
    done: list[int] = []

    async def work(number: int) -> None:
        async with turns.turn("a"):
            await away.wait()
            if number == 2:
                raise ConflictError("offline")
            done.append(number)

    waiting = [asyncio.create_task(work(number)) for number in (1, 2, 3, 4)]
    await asyncio.sleep(0)
    away.set()
    results = await asyncio.gather(*waiting, return_exceptions=True)
    assert [type(result) for result in results] == [
        type(None),
        ConflictError,
        ConflictError,
        ConflictError,
    ]
    await work(5)
    assert done == [1, 5]


async def test_other_errors_and_cancelled_work_only_end_themselves() -> None:
    turns: Turns[str] = Turns()
    started = asyncio.Event()
    done: list[int] = []

    async def hang() -> None:
        async with turns.turn("a"):
            started.set()
            await asyncio.Event().wait()

    async def fail() -> None:
        async with turns.turn("a"):
            raise ValueError

    async def work() -> None:
        async with turns.turn("a"):
            done.append(1)

    hanging, given_up = asyncio.create_task(hang()), asyncio.create_task(work())
    rest = [asyncio.create_task(fail()), asyncio.create_task(work())]
    await started.wait()
    given_up.cancel()
    hanging.cancel()
    results = await asyncio.gather(hanging, given_up, *rest, return_exceptions=True)
    assert [type(result) for result in results] == [
        asyncio.CancelledError,
        asyncio.CancelledError,
        ValueError,
        type(None),
    ]
    assert done == [1]
    assert not turns._queues


async def test_pieces_that_wait_go_along_with_the_next_one() -> None:
    """A slow way costs one round trip for all that waits, not one per piece."""
    turns: Turns[str] = Turns()
    way = asyncio.Semaphore(0)
    sent: list[bytes] = []

    async def send(piece: bytes) -> None:
        async with turns.turn("a", piece) as pieces:
            if pieces:
                sent.append(pieces)
                await way.acquire()

    async def other() -> None:
        async with turns.turn("a") as pieces:
            sent.append(b"<" + pieces + b">")

    waiting = [asyncio.create_task(send(each)) for each in (b"a", b"b", b"c")]
    waiting += [asyncio.create_task(other()), asyncio.create_task(send(b"d"))]
    await asyncio.sleep(0)
    for _ in waiting:
        way.release()
    await asyncio.wait_for(asyncio.gather(*waiting), 5)

    # Never past work of another kind.
    assert sent == [b"a", b"bc", b"<>", b"d"]
    assert not turns._queues


async def test_whatever_goes_wrong_with_bytes_nothing_behind_them_arrives() -> None:
    """Nobody knows how much of them was sent, so nothing may follow or repeat."""
    turns: Turns[str] = Turns()
    outcome: dict[bytes, Exception] = {
        b"bc": ConflictError("offline"),
        b"yz": ValueError("odd"),
        b"m": ValueError("odd"),
    }
    sent: list[bytes] = []

    async def send(piece: bytes) -> None:
        async with turns.turn("a", piece) as pieces:
            await asyncio.sleep(0)
            if failure := outcome.get(pieces):
                raise failure
            sent.append(pieces)

    async def results(*pieces: bytes) -> list[object]:
        sending = [asyncio.create_task(send(piece)) for piece in pieces]
        return [
            type(each)
            for each in await asyncio.gather(*sending, return_exceptions=True)
        ]

    # Whether it arrived is told to everybody who sent a part of it.
    assert await results(b"a", b"b", b"c") == [
        type(None),
        ConflictError,
        ConflictError,
    ]
    assert await results(b"x", b"y", b"z") == [type(None), ValueError, ConflictError]
    # What did not go along is given up as well: it is work of another kind.
    assert await results(b"m", b"") == [ValueError, ConflictError]
    assert await results(b"n") == [type(None)]
    assert sent == [b"a", b"x", b"n"]


async def test_only_so_much_waits_and_the_rest_is_given_up() -> None:
    turns: Turns[str] = Turns(max_size=10)
    away = asyncio.Event()
    done: list[bytes] = []

    async def work(piece: bytes) -> None:
        async with turns.turn("a", piece) as pieces:
            await away.wait()
            done.append(pieces)

    # A single piece may be larger than what may wait.
    await asyncio.wait_for(asyncio.gather(work(b"x" * 11), _set(away)), 1)
    away.clear()
    begun = asyncio.create_task(work(b"aaaa"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    waiting = [asyncio.create_task(work(piece)) for piece in (b"bbbbb", b"cc", b"d")]
    await asyncio.sleep(0)
    away.set()
    results = await asyncio.gather(begun, *waiting, return_exceptions=True)
    # What no longer fits takes along what was waiting and has not begun.
    assert [type(result) for result in results] == [
        type(None),
        ConflictError,
        ConflictError,
        ConflictError,
    ]
    assert done == [b"x" * 11, b"aaaa"]


async def _set(event: asyncio.Event) -> None:
    event.set()
