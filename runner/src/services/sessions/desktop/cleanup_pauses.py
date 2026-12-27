"""When owners that could not be ended are asked to end again: ever less often."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from src.services.steady_clock import CLOCK

#: Seconds until the second attempt; every further one waits twice as long.
_FIRST_PAUSE = 15.0
_LONGEST_PAUSE = 120.0


@dataclass(frozen=True)
class _Attempt:
    """The last attempt to end an owner."""

    pause: float
    next_at: float


class CleanupPauses:
    """The attempts to end the owners of one workspace."""

    def __init__(self) -> None:
        self._attempts: dict[str, _Attempt] = {}

    def due(self, owners: Collection[str]) -> list[str]:
        """Return whom to ask now, who waits longest first; forget all others."""
        self._attempts = {
            owner: attempt
            for owner, attempt in self._attempts.items()
            if owner in owners
        }
        waiting = sorted((self._next_at(owner), owner) for owner in owners)
        now = CLOCK.now()
        return [owner for next_at, owner in waiting if next_at <= now]

    def begin(self, owner: str) -> None:
        """Note an attempt before it starts: one that is cut off counts as well."""
        last = self._attempts.get(owner)
        pause = min(2 * last.pause, _LONGEST_PAUSE) if last else _FIRST_PAUSE
        self._attempts[owner] = _Attempt(pause, CLOCK.now() + pause)

    def _next_at(self, owner: str) -> float:
        attempt = self._attempts.get(owner)
        return attempt.next_at if attempt else 0.0
