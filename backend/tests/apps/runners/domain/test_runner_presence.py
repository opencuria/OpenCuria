"""Tests for the presence of a runner."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apps.runners.domain.runner_presence import (
    RunnerPresence,
    RunnerSession,
    presence,
    resumes_work,
)

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
CONNECTED, AWAY, GONE = RunnerPresence


def _ago(seconds: float) -> datetime:
    return NOW - timedelta(seconds=seconds)


def _presence(**changes: Any) -> RunnerPresence:
    fields: dict[str, Any] = {
        "connected": True,
        "resumes": True,
        "process_epoch": "process",
        "connected_at": _ago(1000),
        "disconnected_at": None,
        "last_heartbeat_at": _ago(10),
    }
    return presence(RunnerSession(**{**fields, **changes}), now=NOW)


@pytest.fixture(autouse=True)
def grace(settings):
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


def test_only_both_capabilities_let_work_outlive_a_connection():
    assert not resumes_work([])
    assert not resumes_work(["streams.resume"])
    assert not resumes_work(["requests.replay", "terminals.attach"])
    assert resumes_work(["requests.replay", "streams.resume", "runner.update"])


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, CONNECTED),
        ({"connected": False, "disconnected_at": _ago(299)}, AWAY),
        ({"connected": False, "disconnected_at": _ago(300)}, GONE),
        ({"connected": False, "disconnected_at": None}, GONE),
        # Connected, but its registration is still under way.
        ({"process_epoch": "", "connected_at": _ago(1)}, AWAY),
        ({"process_epoch": "", "connected_at": _ago(301)}, GONE),
        # The API server that held the connection died and recorded nothing.
        ({"last_heartbeat_at": _ago(60)}, CONNECTED),
        ({"last_heartbeat_at": _ago(61)}, AWAY),
        ({"last_heartbeat_at": None}, AWAY),
        # The clock jumped, or the database was away: nobody found it disconnected.
        ({"last_heartbeat_at": _ago(3600)}, AWAY),
    ],
)
def test_a_resuming_runner_is_away_for_the_grace(changes, expected):
    assert _presence(**changes) is expected


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, CONNECTED),
        ({"process_epoch": "", "last_heartbeat_at": _ago(900)}, CONNECTED),
        ({"connected": False, "disconnected_at": _ago(0)}, GONE),
    ],
)
def test_a_runner_before_1_0_is_connected_or_gone(changes, expected):
    assert _presence(resumes=False, **changes) is expected
