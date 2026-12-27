"""The installer lets the workers admit nothing for a while."""

from __future__ import annotations

import pytest
from django.core.management.base import CommandError
from django.utils import timezone

from apps.harness.models.commands import HarnessExecutionHeartbeat
from tests.apps.harness.execution.commands_fixtures import present
from tests.config.management.commands.worker_fixtures import run_command, status

pytestmark = pytest.mark.django_db


def test_a_pause_ends_by_itself_after_the_given_time():
    owner_id = present()
    before = timezone.now()
    assert "at most 90 seconds" in run_command("execution_pause", "--seconds", "90")
    row = HarnessExecutionHeartbeat.objects.get(owner_id=owner_id)
    assert row.paused_until is not None
    assert 90 <= (row.paused_until - before).total_seconds() < 100
    assert status()["workers"][0]["paused"]


def test_a_pause_without_a_worker_does_nothing():
    run_command("execution_pause")
    assert status()["workers"] == []


@pytest.mark.parametrize("seconds", ["0", "-5"])
def test_a_pause_needs_a_time(seconds):
    owner_id = present()
    with pytest.raises(CommandError, match="must be positive"):
        run_command("execution_pause", f"--seconds={seconds}")
    row = HarnessExecutionHeartbeat.objects.get(owner_id=owner_id)
    assert row.paused_until is None
