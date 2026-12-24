"""Decide what a device's Live Activity needs next.

Pure functions of the stored device and the runs just read: the worker looks
at a device whenever something changed or time passed, and does what the
difference calls for. A look that was lost, failed or came twice is therefore
harmless; the next one puts the activity right.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    ACTIVITY_HEARTBEAT,
    ACTIVITY_MAX_AGE,
    ACTIVITY_SETTLE,
    ACTIVITY_SPACING,
    ACTIVITY_START_GRACE,
    ACTIVITY_START_LIFETIME,
    ACTIVITY_START_PATIENCE,
)
from apps.notifications.services.messages import (
    ActivityState,
    JsonObject,
    activity_snapshot,
    encode,
)

#: State fields that change without the activity looking different.
_TIMES = frozenset({"updatedAt", "staleAt", "dismissedAt"})


@dataclass(frozen=True)
class ActivityPlan:
    """The push to send now, if any, and when to look at the device again."""

    push: Literal["start", "update", "end"] | None = None
    due_at: datetime | None = None
    #: The user waits for this one: a run began, finished or needs them.
    urgent: bool = False
    state_digest: str = ""
    phases_digest: str = ""


def is_shown(device: MobileDevice) -> bool:
    """Whether the device shows an activity this server can update."""
    if device.platform == "android":
        return device.activity_started_at is not None
    return bool(device.encrypted_activity_handle)


def plan_activity(device: MobileDevice, state: ActivityState) -> ActivityPlan:
    """Compare what *device* shows with *state*."""
    if not is_shown(device):
        return _plan_start(device, state)
    now = state.read_at
    if state.is_empty:
        started_at = device.activity_started_at
        if started_at and now < started_at + ACTIVITY_SETTLE:
            return ActivityPlan(due_at=started_at + ACTIVITY_SETTLE)
        return ActivityPlan("end")
    ends_at = _ends_at(device)
    if ends_at is not None and ends_at <= now:
        # The look right after decides whether another activity starts.
        return ActivityPlan("end", now)
    return _plan_update(device, state, ends_at)


def _ends_at(device: MobileDevice) -> datetime | None:
    """When the shown activity makes way for a new one; Android has no limit."""
    if device.platform == "android" or device.activity_started_at is None:
        return None
    return device.activity_started_at + ACTIVITY_MAX_AGE


def _plan_update(
    device: MobileDevice,
    state: ActivityState,
    ends_at: datetime | None,
    *,
    push: Literal["start", "update"] = "update",
) -> ActivityPlan:
    now = state.read_at
    pushed_at = datetime.fromtimestamp(device.activity_timestamp, UTC)
    state_digest, phases_digest = _digests(activity_snapshot(device, state, None))
    expiries = state.expiries if ends_at is None else [*state.expiries, ends_at]
    if state_digest == device.activity_state_digest:
        heartbeat = pushed_at + ACTIVITY_HEARTBEAT
        if not state.active or now < heartbeat:
            waits = [*expiries, heartbeat] if state.active else expiries
            return ActivityPlan(due_at=min(waits, default=None))
    urgent = phases_digest != device.activity_phases_digest
    next_slot = pushed_at + ACTIVITY_SPACING[device.platform]
    if not urgent and now < next_slot:
        return ActivityPlan(due_at=min([next_slot, *expiries]))
    waits = [*expiries, now + ACTIVITY_HEARTBEAT] if state.active else expiries
    return ActivityPlan(
        push,
        min(waits, default=None),
        urgent=urgent,
        state_digest=state_digest,
        phases_digest=phases_digest,
    )


def _plan_start(device: MobileDevice, state: ActivityState) -> ActivityPlan:
    """Start an activity for a going run, where the server may do that."""
    if not state.active:
        return ActivityPlan()
    if device.platform == "android":
        # Silent; the app itself leaves out runs that were swiped away.
        can_start = bool(device.encrypted_push_handle)
        return (
            _plan_update(device, state, None, push="start")
            if can_start
            else ActivityPlan()
        )
    if not device.encrypted_activity_start_handle:
        return ActivityPlan()
    now = state.read_at
    start_at = _start_at(device, state)
    if start_at is None or now < start_at:
        return ActivityPlan(due_at=start_at)
    return ActivityPlan("start", now + ACTIVITY_START_PATIENCE)


def _start_at(device: MobileDevice, state: ActivityState) -> datetime | None:
    """When to start an activity by push, which makes an iPhone vibrate.

    A run causes one start at most, and none after its activity left the
    screen.
    """
    unanswered = device.activity_started_at
    earlier = [
        at
        for at in (unanswered, device.activity_dismissed_at, device.activity_hidden_at)
        if at
    ]
    began = [
        run.started_at
        for run in state.active
        if run.started_at and all(run.started_at > at for at in earlier)
    ]
    if not began:
        return None
    # An app that was open a moment ago starts it silently.
    start_at = max(min(began), device.last_seen_at) + ACTIVITY_START_GRACE
    if unanswered is None:
        return start_at
    return max(start_at, unanswered + ACTIVITY_START_PATIENCE)


def is_known(device: MobileDevice) -> bool:
    """Whether the server started an activity or was told about one."""
    return is_shown(device) or device.activity_started_at is not None


def start_may_arrive(device: MobileDevice, now: datetime) -> bool:
    """Whether a push-to-start may still put an activity on the screen."""
    started_at = device.activity_started_at
    return (
        started_at is not None
        and not device.encrypted_activity_handle
        and now - started_at < ACTIVITY_START_LIFETIME
    )


def _digests(snapshot: JsonObject) -> tuple[str, str]:
    """Return digests of what a state shows, and of its phases alone."""
    shown: JsonObject = {
        key: value for key, value in snapshot.items() if key not in _TIMES
    }
    rows = snapshot["activities"]
    phases: JsonObject = {
        "counts": [snapshot["activeCount"], snapshot["finishedCount"]],
        "rows": [
            [row["sessionId"], row["phase"], row["startedAt"]]
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict)
        ],
    }
    return _digest(shown), _digest(phases)


def _digest(value: JsonObject) -> str:
    return hashlib.sha256(encode(value)).hexdigest()
