"""Tests for settling scheduled-task history when harness runs finish."""

from __future__ import annotations

import pytest
from django.utils import timezone

from apps.harness.models.sessions import HarnessMessage
from apps.harness.runs.events import assistant_run_finished
from apps.scheduled_tasks import signals
from apps.scheduled_tasks.models import ScheduledTaskRun

pytestmark = pytest.mark.django_db


def test_a_finished_run_settles_its_history_through_the_signal(
    completed_run: ScheduledTaskRun,
) -> None:
    """The app subscribes at startup; no scheduler is needed."""
    assistant_run_finished.send(
        sender=HarnessMessage, message_id=completed_run.assistant_message_id
    )

    completed_run.refresh_from_db()
    assert completed_run.status == ScheduledTaskRun.Status.SUCCEEDED


def test_runs_of_other_messages_are_left_alone(completed_run: ScheduledTaskRun) -> None:
    """Only the run linked to the finished assistant settles."""
    other = HarnessMessage.objects.create(
        session=completed_run.session,
        role="assistant",
        completed_at=timezone.now(),
        position=99,
    )

    signals.settle_scheduled_task_runs(message_id=other.id, extra="ignored")

    completed_run.refresh_from_db()
    assert completed_run.status == ScheduledTaskRun.Status.RUNNING


def test_connecting_twice_subscribes_once() -> None:
    """A repeated connect adds no second receiver."""
    before = len(assistant_run_finished.receivers)

    signals.connect()

    assert len(assistant_run_finished.receivers) == before
