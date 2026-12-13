"""Tests for the scheduled task models."""

from __future__ import annotations

import datetime

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.scheduled_tasks.models import (
    ScheduledTask,
    ScheduledTaskRun,
    ScheduledTaskSchedulerLease,
)

pytestmark = pytest.mark.django_db


def test_run_settings_are_the_json_snapshot_of_a_task(scheduled_run_setup) -> None:
    """Every run keeps these values; lists are copies and the time is HH:MM."""
    task: ScheduledTask = scheduled_run_setup[4]
    ScheduledTask.objects.filter(pk=task.pk).update(
        recurrence="weekly",
        weekdays=["mon", "fri"],
        skill_ids=["skill-1"],
        local_time=datetime.time(7, 5),
        timezone_name="Europe/Berlin",
    )
    task.refresh_from_db()

    settings = task.run_settings()

    assert settings == {
        "prompt": "Review this workspace",
        "mode": task.mode,
        "model": "openrouter/openai/gpt-test",
        "reasoning_effort": "high",
        "harness_id": task.harness_id,
        "skill_ids": ["skill-1"],
        "recurrence": "weekly",
        "weekdays": ["mon", "fri"],
        "cron_expression": task.cron_expression,
        "local_time": "07:05",
        "timezone_name": "Europe/Berlin",
    }
    weekdays = settings["weekdays"]
    assert isinstance(weekdays, list)
    weekdays.append("sun")
    assert task.weekdays == ["mon", "fri"]


def test_one_run_per_task_and_occurrence(scheduled_run_setup) -> None:
    """A scheduled occurrence is dispatched at most once."""
    task = scheduled_run_setup[4]
    occurrence = timezone.now()
    run = ScheduledTaskRun.objects.create(scheduled_task=task, scheduled_for=occurrence)

    with pytest.raises(IntegrityError), transaction.atomic():
        ScheduledTaskRun.objects.create(scheduled_task=task, scheduled_for=occurrence)
    assert str(run) == f"run {run.id} ({run.status})"


def test_string_forms_name_the_task_and_the_lease(scheduled_run_setup) -> None:
    """Admin labels."""
    expires = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)

    assert str(scheduled_run_setup[4]) == "Integration run"
    assert str(ScheduledTaskSchedulerLease(expires_at=expires)) == (
        "scheduler lease until 2030-01-01T00:00:00+00:00"
    )
