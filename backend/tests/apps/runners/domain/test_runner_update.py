"""Which update a runner gets: versions, progress, limits and unknowns."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from apps.runners.domain.runner_update import (
    NO_UPDATE,
    REQUEST_LIFETIME,
    ReportedUpdate,
    RunnerFacts,
    RunnerUpdateStatus,
    update_status,
)
from common.versions import Version

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
RUNNER = RunnerFacts(
    version="1.43",
    has_registered=True,
    updates_itself=True,
    auto_update=False,
    reported=NO_UPDATE,
    requested_at=None,
)


def status(backend: str = "1.44", **facts: object) -> RunnerUpdateStatus:
    return update_status(replace(RUNNER, **facts), Version.parse(backend), now=NOW)


@pytest.mark.parametrize(
    ("runner", "backend", "available", "too_old"),
    [
        ("1.43", "1.44", "1.44", False),
        ("1.44", "1.44", None, False),
        ("1.45", "1.44", None, False),
        ("1.44-dev.3", "1.44-dev.5", "1.44-dev.5", False),
        ("1.44-dev.3", "1.44", "1.44", False),
        ("1.43", "2.0", "2.0", True),
        ("2.0", "1.44", None, False),
        # Development versions neither get nor offer an update.
        ("0.0-local", "1.44", None, False),
        ("1.43", "0.0-local", None, False),
        ("1.43", "", None, False),
        # LEGACY(runner-without-capabilities): it does not know its version.
        ("", "1.0-dev.1", "1.0-dev.1", True),
        ("", "0.0-local", None, False),
    ],
)
def test_older_runners_get_exactly_the_version_of_the_backend(
    runner, backend, available, too_old
) -> None:
    offer = status(backend, version=runner)
    assert (offer.available, offer.too_old) == (available, too_old)
    assert offer.can_update == (available is not None)


def test_a_runner_that_never_registered_is_not_called_old() -> None:
    offer = status(version="", has_registered=False)
    assert (offer.available, offer.too_old, offer.can_update) == (None, False, False)


def test_a_runner_that_is_away_or_cannot_do_it_gets_no_button() -> None:
    offer = status(updates_itself=False)
    assert (offer.available, offer.can_update) == ("1.44", False)


@pytest.mark.parametrize("state", ["waiting", "preparing", "switching"])
def test_an_update_under_way_is_not_begun_again(state) -> None:
    offer = status(auto_update=True, reported=ReportedUpdate(state, "1.44"))
    assert (offer.state, offer.target, offer.is_active) == (state, "1.44", True)
    assert not offer.can_update
    assert not offer.is_due


def test_a_failed_update_tells_why_and_can_be_repeated_by_hand() -> None:
    failed = ReportedUpdate("failed", "1.44", "The disk is full")
    offer = status(auto_update=True, reported=failed)
    assert (offer.state, offer.reason) == ("failed", "The disk is full")
    assert offer.can_update
    assert not offer.is_active
    # By itself it only goes on with the next version.
    assert not offer.is_due
    assert status("1.45", auto_update=True, reported=failed).is_due


def test_only_runners_that_shall_update_by_themselves_are_due() -> None:
    assert status(auto_update=True).is_due
    assert not status().is_due
    assert not status(auto_update=True, updates_itself=False).is_due
    assert not status(auto_update=True, version="1.44").is_due


def test_a_request_shows_until_the_runner_reports_or_it_expires() -> None:
    before = ReportedUpdate("failed", "1.43", "Broken")
    asked = status(reported=before, requested_at=NOW - timedelta(seconds=30))
    assert (asked.state, asked.target, asked.reason) == ("preparing", "1.44", None)
    assert not asked.can_update
    expired = status(reported=before, requested_at=NOW - REQUEST_LIFETIME)
    assert (expired.state, expired.target, expired.reason) == (
        "failed",
        "1.43",
        "Broken",
    )
    assert expired.can_update
