"""The plan for a device's Live Activity, at the edges of each waiting time."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apps.harness.sessions.activity import ActivityRow, ConversationActivity
from apps.notifications import policy
from apps.notifications.models import MobileDevice
from apps.notifications.services.activity_plan import (
    ActivityPlan,
    is_known,
    is_shown,
    plan_activity,
    start_may_arrive,
)
from apps.notifications.services.messages import ActivityState

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECOND = timedelta(seconds=1)
CHAT = ConversationActivity(
    id=uuid.uuid4(),
    organization_id=uuid.uuid4(),
    workspace_id=uuid.uuid4(),
    recipient_id=1,
    party_ids=frozenset({1}),
    workspace_name="Workspace",
    title="Build feature",
    status="busy",
)


def device(**fields: Any) -> MobileDevice:
    values: dict[str, Any] = {
        "platform": "ios",
        "last_seen_at": NOW - timedelta(days=1),
        **fields,
    }
    return MobileDevice(id=uuid.uuid4(), organization_id=uuid.uuid4(), **values)


def shown(**fields: Any) -> MobileDevice:
    return device(
        **{
            "encrypted_activity_handle": "activity",
            "activity_started_at": NOW - timedelta(hours=1),
            **fields,
        }
    )


def running(at: datetime, began: datetime = NOW - timedelta(hours=1)) -> ActivityState:
    return ActivityState(at, [ActivityRow(CHAT, "running", began)], [])


def finished(at: datetime, finished_at: datetime) -> ActivityState:
    row = ActivityRow(CHAT, "completed", None, finished_at)
    return ActivityState(at, [], [row])


def pushed(plan: ActivityPlan, at: datetime, target: MobileDevice) -> None:
    """Record on the device that *plan* was sent *at* that time."""
    target.activity_state_digest = plan.state_digest
    target.activity_phases_digest = plan.phases_digest
    target.activity_timestamp = int(at.timestamp())


def test_a_state_is_sent_once_and_confirmed_while_a_run_goes_on() -> None:
    phone = shown()
    first = plan_activity(phone, running(NOW))
    assert (first.push, first.urgent) == ("update", True)
    assert first.due_at == NOW + policy.ACTIVITY_HEARTBEAT
    pushed(first, NOW, phone)

    beat = NOW + policy.ACTIVITY_HEARTBEAT
    assert plan_activity(phone, running(beat - SECOND)) == ActivityPlan(due_at=beat)
    again = plan_activity(phone, running(beat))
    assert (again.push, again.urgent) == ("update", False)


def test_a_finished_run_needs_no_confirmation() -> None:
    phone = shown()
    first = plan_activity(phone, finished(NOW, NOW))
    leaves_at = NOW + policy.ACTIVITY_RETENTION
    assert (first.push, first.due_at) == ("update", leaves_at)
    pushed(first, NOW, phone)
    later = plan_activity(phone, finished(leaves_at - SECOND, NOW))
    assert later == ActivityPlan(due_at=leaves_at)


@pytest.mark.parametrize("platform", ["ios", "android"])
def test_only_what_the_user_waits_for_skips_the_queue(platform: str) -> None:
    phone = shown(platform=platform)
    pushed(plan_activity(phone, running(NOW)), NOW, phone)
    slot = NOW + policy.ACTIVITY_SPACING[platform]
    phone.activity_state_digest = "the title changed"

    assert plan_activity(phone, running(slot - SECOND)) == ActivityPlan(due_at=slot)
    due = plan_activity(phone, running(slot))
    assert (due.push, due.urgent) == ("update", False)
    at_once = plan_activity(phone, finished(NOW + SECOND, NOW))
    assert (at_once.push, at_once.urgent) == ("update", True)


def test_nothing_to_show_ends_the_activity() -> None:
    empty = ActivityState(NOW, [], [])
    assert plan_activity(shown(), empty) == ActivityPlan("end")
    assert plan_activity(device(), empty) == ActivityPlan()
    assert plan_activity(device(), finished(NOW, NOW)) == ActivityPlan()


def test_a_run_just_sent_may_reach_the_server_after_its_activity() -> None:
    phone = shown(activity_started_at=NOW)
    settled_at = NOW + policy.ACTIVITY_SETTLE
    early = ActivityState(settled_at - SECOND, [], [])
    assert plan_activity(phone, early) == ActivityPlan(due_at=settled_at)
    assert plan_activity(phone, ActivityState(settled_at, [], [])).push == "end"
    # Started by an earlier version, which did not say when.
    unknown = shown(activity_started_at=None)
    assert plan_activity(unknown, early).push == "end"


def test_an_old_activity_makes_way_on_ios_only() -> None:
    began = NOW - policy.ACTIVITY_MAX_AGE
    old = shown(activity_started_at=began)
    assert plan_activity(old, running(NOW)) == ActivityPlan("end", NOW)
    younger = shown(activity_started_at=began + SECOND)
    assert plan_activity(younger, running(NOW)).push == "update"
    assert plan_activity(younger, running(NOW)).due_at == NOW + SECOND
    android = device(platform="android", activity_started_at=began)
    assert plan_activity(android, running(NOW)).push == "update"


@pytest.mark.parametrize(
    ("fields", "began", "start_at"),
    [
        # The run began long ago; the app was open until a moment ago.
        ({"last_seen_at": NOW}, NOW - timedelta(hours=1), NOW),
        # The app has been closed; the run has just begun.
        ({}, NOW, NOW),
        # A start nobody answered blocks the next one for a while ...
        (
            {"activity_started_at": NOW - timedelta(minutes=30)},
            NOW - timedelta(minutes=10),
            NOW + timedelta(minutes=30) - policy.ACTIVITY_START_GRACE,
        ),
        # ... and its own run for good, like a swipe does.
        ({"activity_started_at": NOW}, NOW, None),
        ({"activity_dismissed_at": NOW}, NOW, None),
        ({"activity_dismissed_at": NOW - SECOND}, NOW, NOW),
        # The app took its activity away and showed none for this run.
        ({"activity_hidden_at": NOW}, NOW, None),
        ({"activity_hidden_at": NOW - SECOND}, NOW, NOW),
    ],
)
def test_when_a_push_may_start_an_activity(
    fields: dict[str, Any], began: datetime, start_at: datetime | None
) -> None:
    phone = device(encrypted_activity_start_handle="start", **fields)
    if start_at is None:
        later = NOW + timedelta(days=1)
        assert plan_activity(phone, running(later, began)) == ActivityPlan()
        return
    due_at = start_at + policy.ACTIVITY_START_GRACE
    assert plan_activity(phone, running(due_at - SECOND, began)) == ActivityPlan(
        due_at=due_at
    )
    plan = plan_activity(phone, running(due_at, began))
    assert (plan.push, plan.due_at) == (
        "start",
        due_at + policy.ACTIVITY_START_PATIENCE,
    )


def test_a_push_starts_nothing_without_a_token() -> None:
    assert plan_activity(device(), running(NOW)) == ActivityPlan()
    android = device(platform="android")
    assert plan_activity(android, running(NOW)) == ActivityPlan()
    android.encrypted_push_handle = "push"
    assert plan_activity(android, running(NOW)).push == "start"


def test_what_the_server_knows_about_the_screen() -> None:
    assert not is_known(device())
    waiting = device(activity_started_at=NOW)
    assert is_known(waiting)
    assert not is_shown(waiting)
    until = NOW + policy.ACTIVITY_START_LIFETIME
    assert start_may_arrive(waiting, until - SECOND)
    assert not start_may_arrive(waiting, until)
    assert not start_may_arrive(shown(activity_started_at=NOW), NOW)
    assert is_shown(device(platform="android", activity_started_at=NOW))
