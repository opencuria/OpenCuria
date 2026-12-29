"""What a device decrypts: bounded rows in the order the Live Activity shows them."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from apps.harness.sessions.activity import (
    ActivityRow,
    ConversationActivity,
    RunSteps,
)
from apps.notifications import policy
from apps.notifications.encryption import ACTIVITY_PADDED_SIZE
from apps.notifications.models import MobileDevice
from apps.notifications.services.messages import (
    MAX_ACTIVITY_ROWS,
    ActivityState,
    JsonObject,
    activity_row,
    activity_snapshot,
    collapse_id,
    encode,
)

NOW = datetime(2026, 12, 1, 12, 0, 30, 123456, tzinfo=UTC)


def conversation(
    title: str = "Build feature", workspace_name: str = "Workspace"
) -> ConversationActivity:
    return ConversationActivity(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        recipient_id=1,
        party_ids=frozenset({1}),
        workspace_name=workspace_name,
        title=title,
        status="busy",
    )


def installation(**fields: Any) -> MobileDevice:
    return MobileDevice(id=uuid.uuid4(), organization_id=uuid.uuid4(), **fields)


def finished(title: str, at: datetime, phase: str = "completed") -> ActivityRow:
    return ActivityRow(conversation(title), phase, finished_at=at)


def rows_of(snapshot: JsonObject) -> list[JsonObject]:
    rows = snapshot["activities"]
    assert isinstance(rows, list)
    return [row for row in rows if isinstance(row, dict)]


def phases(snapshot: JsonObject) -> list[tuple[object, object]]:
    return [(row["title"], row["phase"]) for row in rows_of(snapshot)]


def test_rows_show_attention_then_running_then_most_recently_finished():
    state = ActivityState(
        NOW,
        [
            ActivityRow(conversation("Running"), "running"),
            ActivityRow(conversation("Question"), "waiting_for_input"),
        ],
        [
            finished("Earlier", NOW - timedelta(minutes=9), "error"),
            finished("Latest", NOW),
        ],
    )

    snapshot = activity_snapshot(installation(), state)

    assert (snapshot["activeCount"], snapshot["finishedCount"]) == (2, 2)
    assert len(rows_of(snapshot)) == MAX_ACTIVITY_ROWS
    assert phases(snapshot) == [
        ("Question", "waiting_for_input"),
        ("Running", "running"),
        ("Latest", "completed"),
    ]


def test_a_row_tells_times_and_steps_of_its_turn():
    row = ActivityRow(
        conversation("  Two \n lines\x00 "),
        "running",
        started_at=NOW,
        steps=RunSteps(2, 5),
    )

    shown = activity_row(row)

    assert shown["title"] == "Two lines"
    assert (shown["startedAt"], shown["finishedAt"]) == ("2026-12-01T12:00:30Z", None)
    assert (shown["stepsDone"], shown["stepsTotal"]) == (2, 5)
    without_steps = activity_row(ActivityRow(conversation(""), "completed"))
    assert without_steps["title"] == "Conversation"
    assert without_steps["stepsTotal"] is None


def test_the_largest_snapshot_fits_the_padded_activity_ciphertext():
    for character in ("😀", "漢", "ß", '"', "\\"):
        widest = ActivityRow(
            conversation(character * 255, character * 255),
            "waiting_for_approval",
            started_at=NOW,
            finished_at=NOW,
            steps=RunSteps(9999, 9999),
        )
        rows = [widest] * 99999
        snapshot = activity_snapshot(
            installation(activity_dismissed_at=NOW),
            ActivityState(NOW, rows, rows),
        )
        assert len(rows_of(snapshot)) == MAX_ACTIVITY_ROWS
        assert len(encode(snapshot)) <= ACTIVITY_PADDED_SIZE, character


def test_only_android_takes_an_outdated_state_off():
    """A Live Activity shows the last state until the next one."""
    going = ActivityState(NOW, [ActivityRow(conversation(), "running")], [])
    android = installation(platform="android")
    assert activity_snapshot(android, going)["staleAt"] == "2026-12-01T13:00:30Z"
    assert activity_snapshot(android, ActivityState(NOW, [], []))["staleAt"] is None
    assert activity_snapshot(installation(), going)["staleAt"] is None


def test_finished_runs_leave_at_a_known_time():
    going = ActivityState(NOW, [ActivityRow(conversation(), "running")], [])
    assert going.expiries == []
    first, last = NOW - timedelta(minutes=9), NOW
    done = ActivityState(NOW, [], [finished("a", last), finished("b", first)])
    assert sorted(done.expiries) == [
        first + policy.ACTIVITY_RETENTION,
        last + policy.ACTIVITY_RETENTION,
    ]
    assert ActivityState(NOW, [], []).is_empty


def test_alerts_of_a_chat_share_an_opaque_id_on_one_device():
    device_id, session_id = uuid.uuid4(), str(uuid.uuid4())

    collapse = collapse_id(device_id, session_id)

    assert collapse == collapse_id(device_id, session_id)
    assert collapse != collapse_id(uuid.uuid4(), session_id)
    assert collapse != collapse_id(device_id, str(uuid.uuid4()))
    assert len(collapse) == 32
    assert session_id not in collapse
