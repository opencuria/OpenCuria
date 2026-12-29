"""The installer reads the versions of all runners before a new major version."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command

from apps.runners.enums import RunnerStatus
from tests.apps.runners.factories import create_runner

pytestmark = pytest.mark.django_db


def _printed() -> str:
    out = StringIO()
    call_command("runner_versions", stdout=out)
    return out.getvalue()


def test_every_runner_is_listed_with_its_version() -> None:
    """The ones of organizations and of the instance, online or not."""
    current = create_runner(name="Zürich", version="1.43")
    old = create_runner(instance=True, name="paris", status=RunnerStatus.OFFLINE)

    report = json.loads(_printed())

    assert report["schema"] == 1
    assert sorted(report["runners"], key=lambda runner: runner["name"]) == [
        {"id": str(current.id), "name": "Zürich", "version": "1.43", "online": True},
        {"id": str(old.id), "name": "paris", "version": None, "online": False},
    ]


def test_the_installer_shows_names_as_they_are() -> None:
    """It reads one line and knows no JSON escapes of letters."""
    create_runner(name="Zürich")

    printed = _printed()

    assert '"name": "Zürich"' in printed
    assert printed.count("\n") == 1


def test_an_installation_without_runners_has_an_empty_list() -> None:
    assert json.loads(_printed()) == {"schema": 1, "runners": []}
