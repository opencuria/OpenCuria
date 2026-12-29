"""The JSON the installer reads (``installer/worker.sh``)."""

from __future__ import annotations

import pytest

from tests.apps.harness.execution.commands_fixtures import present
from tests.config.management.commands.worker_fixtures import status

pytestmark = pytest.mark.django_db


def test_without_a_worker_there_is_none():
    assert status() == {"workers": [], "unowned_runs": 0}


def test_each_worker_tells_what_the_installer_waits_for():
    old = present(release="r1", version="1.0", state="draining", age=3)
    new = present(release="r2", version="1.1")
    keys = ("owner_id", "release", "version", "state", "alive", "paused", "runs")
    assert [tuple(worker[key] for key in keys) for worker in status()["workers"]] == [
        (str(old), "r1", "1.0", "draining", True, False, 0),
        (str(new), "r2", "1.1", "active", True, False, 0),
    ]
