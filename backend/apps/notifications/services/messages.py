"""What a device decrypts: alert and Live Activity plaintext.

Messages carry bounded conversation metadata only, never prompts, responses
or tool output, and always fit their padded ciphertext size.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from django.utils.crypto import salted_hmac
from pydantic import JsonValue

from apps.harness.sessions.activity import (
    ActivityRow,
    ConversationActivity,
    ConversationActivityService,
)
from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    ACTIVITY_READ_LINGER,
    ACTIVITY_STALE,
    activity_cutoff,
    activity_expiry,
)

#: Phases that raise an alert, with its title.
ALERT_LABELS = {
    "completed": "Agent finished",
    "error": "Agent run failed",
    "waiting_for_approval": "Approval needed",
    "waiting_for_input": "Agent needs your input",
}
ATTENTION_PHASES = frozenset({"waiting_for_approval", "waiting_for_input"})
#: Rows a Live Activity shows: running and waiting runs, attention first, then
#: finished runs, most recent first. The counts cover the rows left out.
MAX_ACTIVITY_ROWS = 3
_ROW_PRIORITY = {"waiting_for_approval": 0, "waiting_for_input": 1, "running": 2}
#: Finished rows always carry ``finished_at``; this orders a missing one last.
_NEVER = datetime.min.replace(tzinfo=UTC)

#: A message or outbox payload as JSON.
JsonObject = dict[str, JsonValue]


def _label(value: str, limit: int, fallback: str) -> str:
    """Return *value* printable, single-spaced and at most *limit* characters.

    At most two bytes per character on average, so that the message size is
    bounded in every script.
    """
    printable = "".join(char for char in value if char.isprintable() or char.isspace())
    text = " ".join(printable.split())[:limit]
    return text.encode()[: 2 * limit].decode(errors="ignore").strip() or fallback


def _timestamp(value: datetime | None) -> str | None:
    """Return UTC to the second, the shortest ISO 8601 form the app parses."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


@dataclass(frozen=True)
class ActivityState:
    """The runs a device's Live Activity shows, as read at *read_at*."""

    read_at: datetime
    active: list[ActivityRow]
    finished: list[ActivityRow]

    @property
    def is_empty(self) -> bool:
        """Whether there is nothing to show."""
        return not self.active and not self.finished

    @property
    def expiries(self) -> list[datetime]:
        """When each finished run leaves, including those without a row."""
        return [
            activity_expiry(row.finished_at, row.read_at)
            for row in self.finished
            if row.finished_at
        ]

    @property
    def stale_at(self) -> datetime | None:
        """When the state is too old to trust unless another one arrives."""
        if self.active:
            return self.read_at + ACTIVITY_STALE
        return max(self.expiries, default=None)


def read_state(
    activity: ConversationActivityService,
    device: MobileDevice,
    now: datetime,
    *,
    linger: bool = False,
) -> ActivityState:
    """Read the device's running, waiting and checked-off runs.

    With *linger*, the run read last stands in for a moment when nothing else
    is left.
    Android's ongoing notification is for runs that are going; there an alert
    tells that one finished.
    """
    org_id, user_id = device.organization_id, device.user_id
    active = activity.active_rows(org_id, user_id)
    if device.platform == "android":
        return ActivityState(now, active, [])
    since = activity_cutoff(now)
    finished = activity.finished_rows(org_id, user_id, since=since)
    if linger and not active and not finished:
        just_read = activity.finished_rows(
            org_id, user_id, since=since, read_since=now - ACTIVITY_READ_LINGER
        )
        finished = sorted(just_read, key=lambda row: row.read_at or _NEVER)[-1:]
    return ActivityState(now, active, finished)


def activity_row(row: ActivityRow) -> JsonObject:
    """Return one conversation as the app's widget shows it."""
    # Bounded so three rows always fit the padded Live Activity ciphertext.
    conversation = row.conversation
    return {
        "sessionId": str(conversation.id),
        "workspaceId": str(conversation.workspace_id),
        "title": _label(conversation.title, 60, "Conversation"),
        "workspaceName": _label(conversation.workspace_name, 40, "Workspace"),
        "phase": row.phase,
        "startedAt": _timestamp(row.started_at),
        "finishedAt": _timestamp(row.finished_at),
        "stepsDone": row.steps.done if row.steps else None,
        "stepsTotal": row.steps.total if row.steps else None,
    }


def activity_snapshot(
    device: MobileDevice, state: ActivityState, stale_at: datetime | None
) -> JsonObject:
    """Return the Live Activity state as the app's widget reads it."""
    rows = [
        *sorted(state.active, key=lambda row: _ROW_PRIORITY.get(row.phase, 2)),
        *sorted(
            state.finished, key=lambda row: row.finished_at or _NEVER, reverse=True
        ),
    ]
    return {
        "organizationId": str(device.organization_id),
        "deviceId": str(device.id),
        "activeCount": len(state.active),
        "finishedCount": len(state.finished),
        "activities": [activity_row(row) for row in rows[:MAX_ACTIVITY_ROWS]],
        "updatedAt": state.read_at.isoformat(),
        "staleAt": _timestamp(stale_at),
        "dismissedAt": _timestamp(device.activity_dismissed_at),
    }


def alert_row(session: ConversationActivity) -> JsonObject:
    """Return what an alert says about its conversation."""
    return {
        "title": _label(session.title, 60, "Conversation"),
        "workspaceName": _label(session.workspace_name, 40, "Workspace"),
    }


def collapse_id(device_id: uuid.UUID, session_id: str) -> str:
    """Opaque to the proxy; a chat's newest alert replaces its last one."""
    key = f"{device_id}:{session_id}"
    return salted_hmac("opencuria.push.collapse", key).hexdigest()[:32]


def _text(payload: JsonObject, key: str) -> str:
    """Return a text field of a payload the outbox wrote."""
    value = payload[key]
    if not isinstance(value, str):
        raise TypeError(f"Outbox payload field {key} is not text")
    return value


def alert(device: MobileDevice, payload: JsonObject, tag: str) -> JsonObject:
    """Return the alert for an outbox payload written by the notification outbox."""
    phase = _text(payload, "phase")
    row = payload["row"]
    if not isinstance(row, dict):
        raise TypeError("Outbox payload row is not an object")
    session_id = _text(payload, "session_id")
    return {
        "title": ALERT_LABELS[phase],
        "body": f"{_text(row, 'title')} · {_text(row, 'workspaceName')}",
        "thread": session_id,
        "tag": tag,
        "data": {
            "type": "opencuria.agent-activity",
            "deviceId": str(device.id),
            "organizationId": str(device.organization_id),
            "workspaceId": _text(payload, "workspace_id"),
            "sessionId": session_id,
            "phase": phase,
        },
    }


def encode(message: JsonObject) -> bytes:
    """Return compact UTF-8 JSON, the plaintext format the app decrypts."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
