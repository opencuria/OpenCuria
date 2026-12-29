"""A database call is repeated while the database is away, and only then."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, InterfaceError, OperationalError

from common.database_outages import outlast_outage, outlast_outage_sync


class Call:
    """Fails with each of *failures* before it succeeds."""

    def __init__(self, *failures: Exception) -> None:
        self.failures = list(failures)
        self.attempts = 0

    async def __call__(self) -> str:
        self.attempts += 1
        if self.failures:
            raise self.failures.pop(0)
        return "stored"


async def test_an_outage_only_delays_the_call() -> None:
    call = Call(
        OperationalError("server closed the connection unexpectedly"),
        InterfaceError("connection already closed"),
    )
    assert await outlast_outage(call, interval=0.001) == "stored"
    assert call.attempts == 3


async def test_a_database_that_stays_away_is_given_up() -> None:
    call = Call(*[OperationalError("connection refused")] * 1000)
    with pytest.raises(OperationalError):
        await outlast_outage(call, seconds=0.02, interval=0.005)
    assert 1 < call.attempts < 20


async def test_every_other_failure_is_final() -> None:
    call = Call(IntegrityError("duplicate key"))
    with pytest.raises(IntegrityError):
        await outlast_outage(call, interval=0.001)
    assert call.attempts == 1


async def test_a_blocking_call_is_repeated_with_its_arguments(monkeypatch) -> None:
    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    seen: list[tuple[str, int]] = []

    def store(name: str, number: int) -> str:
        seen.append((name, number))
        if len(seen) < 3:
            raise OperationalError("the database system is shutting down")
        return name * number

    assert await outlast_outage_sync(store, "ab", 2) == "abab"
    assert seen == [("ab", 2)] * 3
