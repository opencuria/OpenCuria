"""What is told about the execution workers and their runs."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.harness.execution.administration import (
    WorkerStatus,
    execution_status,
    finishing_runs,
)
from apps.harness.models.commands import EXECUTION_DEAD_AFTER_SECONDS
from apps.harness.repositories.execution_workers import ExecutionWorkerRepository
from tests.apps.harness.execution.commands_fixtures import present, running
from tests.apps.harness.support.helpers import create_session

pytestmark = pytest.mark.django_db


def _only_worker() -> WorkerStatus:
    (worker,) = execution_status()["workers"]
    return worker


@pytest.mark.parametrize(
    ("age", "alive"),
    [(0, True), (EXECUTION_DEAD_AFTER_SECONDS + 1, False)],
)
def test_a_silent_worker_is_listed_but_not_alive(age, alive):
    present(age=age)
    assert _only_worker()["alive"] is alive


def test_a_worker_of_the_previous_release_is_listed():
    """LEGACY(worker-without-ownership): it only knows its owner and its beat."""
    present(started_at=None)
    worker = _only_worker()
    assert (worker["state"], worker["release"], worker["started_at"]) == (
        "active",
        "",
        None,
    )


@pytest.mark.parametrize(("ends_in", "paused"), [(60, True), (-1, False)])
def test_a_pause_that_ended_is_none(ends_in, paused):
    present(paused_until=timezone.now() + timedelta(seconds=ends_in))
    assert _only_worker()["paused"] is paused


def test_only_live_runs_count_and_every_one_exactly_once(harness_workspace):
    """The installer waits for zero: finished runs must not hold it up."""
    owner_id, gone = present(), present(state="draining", age=1)
    statuses = ("starting", "running", "closing", "completed", "interrupted")
    for run_status in statuses:
        running(create_session(harness_workspace), owner_id, status=run_status)
    status = execution_status()
    assert {worker["owner_id"]: worker["runs"] for worker in status["workers"]} == {
        str(owner_id): 3,
        str(gone): 0,
    }
    assert status["unowned_runs"] == 0


def test_runs_of_a_worker_that_is_gone_belong_to_nobody(harness_workspace):
    """Handed over or left behind: some worker has to pick them up."""
    gone = present(age=9)
    running(create_session(harness_workspace), gone)
    ExecutionWorkerRepository.leave(gone)
    assert execution_status() == {"workers": [], "unowned_runs": 1}


def test_replaced_workers_that_live_finish_their_runs(harness_workspace):
    """Instance admins see after an update how much the release before still does."""
    silent = EXECUTION_DEAD_AFTER_SECONDS + 1
    active, draining, dead = (
        present(),
        present(state="draining"),
        present(state="draining", age=silent),
    )
    assert finishing_runs() == 0

    for owner_id in (active, draining, draining, dead):
        running(create_session(harness_workspace), owner_id)

    assert finishing_runs() == 2
