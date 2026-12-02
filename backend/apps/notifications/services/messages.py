"""What a device decrypts: alert and Live Activity plaintext.

Messages carry bounded conversation metadata only, never prompts, responses
or tool output, and always fit their padded ciphertext size.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.harness.sessions.activity import (
    ActivityRow,
    ConversationActivity,
    ConversationActivityService,
)
from apps.notifications.models import MobileDevice
from apps.notifications.policy import activity_cutoff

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


def _label(value: str, limit: int, fallback: str) -> str:
    """Printable, single-spaced and at most *limit* characters."""
    printable = "".join(char for char in value if char.isprintable() or char.isspace())
    return " ".join(printable.split())[:limit] or fallback


def _timestamp(value: datetime | None) -> str | None:
    """UTC to the second: the shortest ISO 8601 form the app parses."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def activity_row(
    session: ConversationActivity, phase: str, finished_at: datetime | None = None
) -> dict[str, str | None]:
    """One conversation as the app's widget shows it."""
    # Bounded so three rows always fit the padded Live Activity ciphertext.
    return {
        "sessionId": str(session.id),
        "workspaceId": str(session.workspace_id),
        "title": _label(session.title, 60, "Conversation"),
        "workspaceName": _label(session.workspace_name, 40, "Workspace"),
        "phase": phase,
        "finishedAt": _timestamp(finished_at),
    }


def activity_snapshot(
    device: MobileDevice,
    active: Sequence[ActivityRow],
    finished: Sequence[ActivityRow],
) -> dict[str, Any]:
    """The Live Activity state: running, waiting and checked-off runs."""
    rows = [
        *sorted(active, key=lambda row: _ROW_PRIORITY.get(row.phase, 2)),
        *sorted(finished, key=lambda row: row.finished_at, reverse=True),
    ]
    return {
        "organizationId": str(device.organization_id),
        "deviceId": str(device.id),
        "activeCount": len(active),
        "finishedCount": len(finished),
        "activities": [
            activity_row(row.conversation, row.phase, row.finished_at)
            for row in rows[:MAX_ACTIVITY_ROWS]
        ],
        "updatedAt": timezone.now().isoformat(),
    }


def current_rows(
    activity: ConversationActivityService, device: MobileDevice
) -> tuple[list[ActivityRow], list[ActivityRow]]:
    """The device's running and waiting rows and its checked-off rows, read now."""
    org_id, user_id = device.organization_id, device.user_id
    return (
        activity.active_rows(org_id, user_id),
        activity.finished_rows(org_id, user_id, since=activity_cutoff()),
    )


def current_snapshot(
    activity: ConversationActivityService, device: MobileDevice
) -> dict[str, Any]:
    """The device's Live Activity state, read now."""
    return activity_snapshot(device, *current_rows(activity, device))


def collapse_id(event_key: str) -> str:
    """Opaque to the proxy; a repeated delivery of one event replaces the first."""
    return salted_hmac("opencuria.push.collapse", event_key).hexdigest()[:32]


def alert(device: MobileDevice, payload: dict[str, Any], tag: str) -> dict[str, Any]:
    """The alert for an outbox payload written by the notification outbox."""
    phase = payload["phase"]
    row = payload["row"]
    return {
        "title": ALERT_LABELS[phase],
        "body": f"{row['title']} · {row['workspaceName']}",
        "thread": payload["session_id"],
        "tag": tag,
        "data": {
            "type": "opencuria.agent-activity",
            "deviceId": str(device.id),
            "organizationId": str(device.organization_id),
            "workspaceId": payload["workspace_id"],
            "sessionId": payload["session_id"],
            "phase": phase,
        },
    }


def encode(message: dict[str, Any]) -> bytes:
    """Compact UTF-8 JSON, the plaintext format the app decrypts."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
