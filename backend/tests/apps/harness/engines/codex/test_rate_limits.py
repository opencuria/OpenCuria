"""When an exhausted ChatGPT account is available again."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.harness.engines.codex.rate_limits import exhausted_until, limits_in

NOW = timezone.now().replace(microsecond=0)
SOON, LATER = (int((NOW + timedelta(hours=h)).timestamp()) for h in (2, 90))
PAST = int((NOW - timedelta(minutes=1)).timestamp())


def _window(used: Any, resets_at: Any) -> dict[str, Any]:
    return {"usedPercent": used, "windowDurationMins": 300, "resetsAt": resets_at}


def _moment(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        ({"primary": _window(100, SOON), "secondary": _window(40, LATER)}, SOON),
        ({"primary": _window(12, SOON), "secondary": _window(100, LATER)}, LATER),
        # Both must have reset before anything works again.
        ({"primary": _window(100, SOON), "secondary": _window(100.0, LATER)}, LATER),
        ({"primary": _window(105, SOON), "secondary": None}, SOON),
        (
            {
                "primary": _window(100, SOON),
                "spendControlReached": True,
                "individualLimit": {"resetsAt": LATER},
            },
            LATER,
        ),
    ],
)
def test_it_is_the_last_reset_of_what_is_used_up(limits, expected):
    assert exhausted_until(limits) == _moment(expected)


@pytest.mark.parametrize(
    "limits",
    [
        None,
        "soon",
        {},
        # What ChatGPT sends along with the refusal itself.
        {"limitId": "codex", "primary": None, "secondary": None},
        {"primary": _window(99, SOON), "secondary": _window(None, LATER)},
        {"primary": _window(100, None)},
        {"primary": _window(100, "tomorrow")},
        {"primary": _window(100, 10**30)},
        {"primary": _window(100, PAST)},
        # One of two that is not known leaves the whole unknown.
        {"primary": _window(100, SOON), "secondary": _window(100, None)},
        {"spendControlReached": False, "individualLimit": {"resetsAt": SOON}},
        {"spendControlReached": True, "individualLimit": None},
    ],
)
def test_it_is_never_a_guess(limits):
    assert exhausted_until(limits) is None


def test_the_limit_that_was_reached_is_looked_up_by_its_id():
    common, special = {"limitId": "codex"}, {"limitId": "codex_other"}
    answer = {"rateLimits": common, "rateLimitsByLimitId": {"codex_other": special}}
    assert limits_in(answer, "codex_other") is special
    assert limits_in(answer, "unheard of") is None
    assert limits_in(answer, None) is common
    assert limits_in({"rateLimits": common}, "codex_other") is common
