"""Looked-up values are reused for a while and renewed in the background."""

from __future__ import annotations

import asyncio
import contextvars

import pytest

from apps.gateway.services.lookups import Lookups

REQUEST = contextvars.ContextVar("request", default="none")


class Source:
    """A slow lookup: answers with the value at its end, or fails."""

    def __init__(self) -> None:
        self.value: str | None = "old"
        self.count = 0
        self.gate = asyncio.Event()
        self.gate.set()

    async def __call__(self) -> str:
        self.count += 1
        await self.gate.wait()
        if self.value is None:
            raise LookupError("nothing there")
        return self.value


@pytest.fixture
def now() -> list[float]:
    return [100.0]


@pytest.fixture
def known(now) -> Lookups[str, str]:
    return Lookups(lambda: now[0], max_age=15, refresh_age=10)


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_everyone_waits_for_the_same_lookup(known):
    source = Source()
    source.gate.clear()
    waiting = [asyncio.create_task(known.get("a", source)) for _ in range(5)]
    await settle()
    # One that gives up leaves the lookup to the others.
    waiting[0].cancel()
    await settle()
    source.gate.set()
    assert await asyncio.gather(*waiting[1:]) == ["old"] * 4
    assert await known.get("a", source) == "old"
    assert source.count == 1
    assert await known.get("b", source) == "old"
    assert source.count == 2


async def test_lookups_do_not_depend_on_the_request_that_started_them(known):
    async def look_up() -> str:
        return REQUEST.get()

    REQUEST.set("first")
    assert await known.get("a", look_up) == "none"


async def test_values_are_renewed_while_requests_go_on(known, now):
    source = Source()
    await known.get("a", source)
    source.value = "new"
    now[0] += 9
    assert await known.get("a", source) == "old"
    assert source.count == 1
    now[0] += 1
    source.gate.clear()
    # Nobody waits for the renewal, and only one runs.
    assert [await known.get("a", source) for _ in range(3)] == ["old"] * 3
    await settle()
    assert source.count == 2
    source.gate.set()
    await settle()
    assert await known.get("a", source) == "new"
    assert source.count == 2


async def test_values_end_with_their_age(known, now):
    source = Source()
    await known.get("a", source)
    source.value = "new"
    now[0] += 2
    assert await known.get("a", source, max_age=1) == "new"
    source.value = "newest"
    now[0] += 15
    assert await known.get("a", source) == "newest"
    await known.get("b", source)
    now[0] += 15
    await known.get("c", source)
    assert set(known._known) == {"c"}


async def test_a_failed_renewal_leaves_the_known_value_until_it_ends(known, now):
    source = Source()
    await known.get("a", source)
    source.value = None
    now[0] += 12
    assert await known.get("a", source) == "old"
    await settle()
    assert await known.get("a", source) == "old"
    now[0] += 3
    with pytest.raises(LookupError):
        await known.get("a", source)
    assert not known._running


async def test_a_forgotten_lookup_answers_only_those_already_waiting(known):
    source = Source()
    source.gate.clear()
    waiting = asyncio.create_task(known.get("a", source))
    await settle()
    known.forget("a")
    fresh = Source()
    fresh.value = "new"
    assert await known.get("a", fresh) == "new"
    source.gate.set()
    assert await waiting == "old"
    assert await known.get("a", fresh) == "new"
    assert (source.count, fresh.count) == (1, 1)
    known.forget("a")
    known.forget("unknown")
    assert await known.get("a", fresh) == "new"
    assert fresh.count == 2
