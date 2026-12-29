"""The installer ends the pause it asked for."""

from __future__ import annotations

import pytest

from tests.apps.harness.execution.commands_fixtures import present
from tests.config.management.commands.worker_fixtures import run_command, status

pytestmark = pytest.mark.django_db


def test_every_worker_goes_on():
    present(release="old", state="draining")
    present(release="new")
    run_command("execution_pause")
    assert [worker["paused"] for worker in status()["workers"]] == [True, True]
    run_command("execution_resume")
    assert [worker["paused"] for worker in status()["workers"]] == [False, False]


def test_resuming_without_a_pause_changes_nothing():
    present()
    before = status()["workers"][0]
    run_command("execution_resume")
    assert status()["workers"][0] == before
