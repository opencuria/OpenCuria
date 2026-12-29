"""Remember looked-up values for a while without making requests wait for them."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable
from typing import Generic, NamedTuple, TypeVar

from common.shared_reads import start_shared

KeyT = TypeVar("KeyT", bound=Hashable)
ValueT = TypeVar("ValueT")


class _Known(NamedTuple, Generic[ValueT]):
    value: ValueT
    #: When the lookup ended.
    since: float


class Lookups(Generic[KeyT, ValueT]):
    """Values per key, reused for *max_age* seconds after their lookup.

    One lookup per key runs at a time and whoever needs its value waits for
    it. From *refresh_age* on, a request still gets the known value but starts
    the next lookup in the background: while requests keep coming, only the
    first one waits. A failed lookup reaches those waiting for it; a value
    known meanwhile stays usable until it is too old.
    """

    def __init__(
        self, clock: Callable[[], float], *, max_age: float, refresh_age: float
    ) -> None:
        """Remember values for *max_age* seconds of *clock*."""
        self._clock = clock
        self._max_age = max_age
        self._refresh_age = refresh_age
        self._known: dict[KeyT, _Known[ValueT]] = {}
        self._running: dict[
            tuple[asyncio.AbstractEventLoop, KeyT], asyncio.Task[ValueT]
        ] = {}

    async def get(
        self,
        key: KeyT,
        lookup: Callable[[], Awaitable[ValueT]],
        *,
        max_age: float | None = None,
    ) -> ValueT:
        """Return the value of *key*, at most *max_age* seconds old.

        Raises:
            Exception: What *lookup* raised when no known value is young enough.
        """
        known = self._known.get(key)
        age = float("inf") if known is None else self._clock() - known.since
        fresh = known is not None and age < (
            self._max_age if max_age is None else max_age
        )
        if known is not None and fresh:
            if age >= self._refresh_age:
                self._join(key, lookup)
            return known.value
        # A caller that gives up must not take the lookup away from the others.
        return await asyncio.shield(self._join(key, lookup))

    def forget(self, key: KeyT) -> None:
        """Look *key* up again on the next request.

        A lookup under way may have seen what is wrong now: it only answers
        those already waiting for it.
        """
        self._known.pop(key, None)
        for slot in [slot for slot in self._running if slot[1] == key]:
            del self._running[slot]

    def _join(
        self, key: KeyT, lookup: Callable[[], Awaitable[ValueT]]
    ) -> asyncio.Task[ValueT]:
        """Return the running lookup of *key*, started if there is none."""
        slot = (asyncio.get_running_loop(), key)
        running = self._running.get(slot)
        if running is None:
            running = start_shared(self._look_up(slot, lookup))
            self._running[slot] = running
        return running

    async def _look_up(
        self,
        slot: tuple[asyncio.AbstractEventLoop, KeyT],
        lookup: Callable[[], Awaitable[ValueT]],
    ) -> ValueT:
        current = False
        try:
            value = await lookup()
        finally:
            current = self._running.get(slot) is asyncio.current_task()
            if current:
                del self._running[slot]
        if not current:
            return value  # Forgotten meanwhile.
        now = self._clock()
        self._known = {
            key: known
            for key, known in self._known.items()
            if now - known.since < self._max_age
        }
        self._known[slot[1]] = _Known(value, now)
        return value
