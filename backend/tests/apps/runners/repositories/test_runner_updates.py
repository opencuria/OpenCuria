"""A runner's update on its row: each change happens once, whoever makes it."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.db import connection
from django.utils import timezone

from apps.runners.domain.runner_update import (
    NO_UPDATE,
    NOT_RETURNED,
    REQUEST_LIFETIME,
    ReportedUpdate,
)
from apps.runners.models.runners import Runner
from apps.runners.repositories.runner_updates import RunnerUpdateRepository
from tests.apps.runners.factories import create_runner

pytestmark = pytest.mark.django_db
NOW = timezone.now()


def request(runner: Runner) -> bool:
    """Ask for an update at ``NOW``."""
    return RunnerUpdateRepository.request(
        runner.id, now=NOW, expired_before=NOW - REQUEST_LIFETIME
    )


def recorded(runner: Runner) -> ReportedUpdate:
    """Return what stands on the row."""
    runner.refresh_from_db()
    return ReportedUpdate(
        runner.update_state, runner.update_target, runner.update_reason
    )


def test_a_request_stands_until_it_expires(runner: Runner) -> None:
    assert request(runner)
    assert not request(runner)

    expired = NOW - REQUEST_LIFETIME - timedelta(seconds=1)
    Runner.objects.filter(pk=runner.pk).update(update_requested_at=expired)

    assert request(runner)


@pytest.mark.parametrize(
    ("state", "is_free"),
    [
        ("", True),
        ("done", True),
        ("failed", True),
        ("waiting", False),
        ("preparing", False),
        ("switching", False),
    ],
)
def test_a_report_ends_the_request_and_an_active_update_blocks_the_next(
    runner: Runner, state: str, is_free: bool
) -> None:
    assert request(runner)
    RunnerUpdateRepository.record(runner.id, ReportedUpdate(state, "1.44"))
    runner.refresh_from_db()
    assert runner.update_requested_at is None

    assert request(runner) is is_free


@pytest.mark.django_db(transaction=True)
def test_of_requests_at_once_one_counts(runner: Runner) -> None:
    together = Barrier(4)

    def ask() -> bool:
        try:
            together.wait(timeout=10)
            return request(runner)
        finally:
            connection.close()

    with ThreadPoolExecutor(4) as pool:
        asked = [pool.submit(ask) for _ in range(4)]
        results = [each.result(timeout=20) for each in asked]

    assert sorted(results) == [False, False, False, True]


def test_only_the_own_request_is_withdrawn(runner: Runner) -> None:
    """A late refusal does not take back a request that somebody made since."""
    assert request(runner)

    RunnerUpdateRepository.withdraw_request(runner.id, NOW - timedelta(seconds=5))
    assert not request(runner)

    RunnerUpdateRepository.withdraw_request(runner.id, NOW)
    assert request(runner)


def test_a_report_is_new_once(runner: Runner) -> None:
    update = ReportedUpdate("failed", "1.44", "The disk is full")

    assert not RunnerUpdateRepository.record(runner.id, NO_UPDATE)
    assert RunnerUpdateRepository.record(runner.id, update)
    assert not RunnerUpdateRepository.record(runner.id, update)
    assert recorded(runner) == update


def test_a_long_report_is_cut(runner: Runner) -> None:
    """A runner of a later release may say more than the row holds."""
    update = ReportedUpdate("failed", "1" * 70, "x" * 600)

    assert RunnerUpdateRepository.record(runner.id, update)
    assert not RunnerUpdateRepository.record(runner.id, update)
    assert recorded(runner) == ReportedUpdate("failed", "1" * 64, "x" * 500)


def test_the_automatic_update_changes_once(runner: Runner) -> None:
    assert not RunnerUpdateRepository.set_automatic(runner.id, enabled=False)
    assert RunnerUpdateRepository.set_automatic(runner.id, enabled=True)
    assert not RunnerUpdateRepository.set_automatic(runner.id, enabled=True)
    runner.refresh_from_db()
    assert runner.auto_update


def test_only_updates_of_silent_runners_fail(runner: Runner) -> None:
    silent, idle = create_runner(), create_runner()
    for each, state, heard_at in (
        (runner, "switching", NOW),
        (silent, "switching", NOW - timedelta(minutes=16)),
        (idle, "done", NOW - timedelta(minutes=16)),
    ):
        Runner.objects.filter(pk=each.pk).update(
            update_state=state, update_target="1.44", last_heartbeat_at=heard_at
        )
    silent_since = NOW - timedelta(minutes=15)

    assert RunnerUpdateRepository.fail_unreturned(silent_since) == [silent]
    assert RunnerUpdateRepository.fail_unreturned(silent_since) == []

    assert recorded(silent) == ReportedUpdate("failed", "1.44", NOT_RETURNED)
    assert recorded(runner).state == "switching"
    assert recorded(idle).state == "done"
