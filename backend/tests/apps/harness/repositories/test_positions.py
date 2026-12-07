"""Ordered harness rows: the next position and whole-transaction retries."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.positions import atomic_with_retries, next_position

pytestmark = pytest.mark.django_db


def test_positions_continue_after_the_highest_even_with_gaps(
    harness_session: HarnessSession,
):
    rows = HarnessMessage.objects.filter(session=harness_session)
    assert next_position(rows) == 0
    HarnessMessage.objects.create(session=harness_session, role="user", position=4)
    HarnessMessage.objects.create(session=harness_session, role="user", position=1)
    assert next_position(rows) == 5


def test_a_lost_race_reruns_the_whole_operation():
    attempts: list[bool] = []

    def operation() -> str:
        attempts.append(transaction.get_connection().in_atomic_block)
        if len(attempts) < 3:
            raise IntegrityError("position taken")
        return "inserted"

    assert atomic_with_retries(operation) == "inserted"
    assert attempts == [True, True, True]


def test_the_last_failure_propagates_after_the_attempts():
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        raise IntegrityError("always taken")

    with pytest.raises(IntegrityError, match="always taken"):
        atomic_with_retries(operation, attempts=2)
    assert len(calls) == 2


def test_other_errors_are_not_retried():
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="bad input"):
        atomic_with_retries(operation)
    assert calls == [1]
