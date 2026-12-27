"""The installer gives the work to one of the living workers."""

from __future__ import annotations

import pytest
from django.core.management.base import CommandError

from tests.apps.harness.execution.commands_fixtures import present
from tests.config.management.commands.worker_fixtures import run_command, states

pytestmark = pytest.mark.django_db


def test_the_named_release_becomes_active_and_the_others_drain():
    present(release="old", state="draining")
    present(release="new")
    assert "(old) is active" in run_command("execution_activate", "old")
    assert states() == {"old": "active", "new": "draining"}


def test_a_worker_that_does_not_live_is_refused_and_nothing_changes():
    present(release="new")
    present(release="old", state="draining", age=3600)
    with pytest.raises(CommandError, match="No live execution worker matches 'old'"):
        run_command("execution_activate", "old")
    assert states() == {"new": "active", "old": "draining"}
