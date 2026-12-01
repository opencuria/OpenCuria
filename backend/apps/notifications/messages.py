"""What a device decrypts: alert and Live Activity plaintext.

Messages carry bounded conversation metadata only, never prompts, responses
or tool output, and always fit their padded ciphertext size.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.harness.sessions.activity import ConversationActivity

from .models import MobileDevice

#: Phases that raise an alert, with its title.
ALERT_LABELS = {
    "completed": "Agent finished",
    "error": "Agent run failed",
    "waiting_for_approval": "Approval needed",
    "waiting_for_input": "Agent needs your input",
}
ATTENTION_PHASES = frozenset({"waiting_for_approval", "waiting_for_input"})
#: Rows a Live Activity shows, most urgent first.
MAX_ACTIVITY_ROWS = 3
_ROW_PRIORITY = {"waiting_for_approval": 0, "waiting_for_input": 1, "running": 2}


def _label(value: str, limit: int, fallback: str) -> str:
    """Printable, single-spaced and at most *limit* characters."""
    printable = "".join(char for char in value if char.isprintable() or char.isspace())
    return " ".join(printable.split())[:limit] or fallback


def activity_row(session: ConversationActivity, phase: str) -> dict[str, str]:
    """One conversation as the app's widget shows it."""
    # Bounded so three rows always fit the padded Live Activity ciphertext.
    return {
        "sessionId": str(session.id),
        "workspaceId": str(session.workspace_id),
        "title": _label(session.title, 60, "Conversation"),
        "workspaceName": _label(session.workspace_name, 40, "Workspace"),
        "phase": phase,
    }


def activity_snapshot(
    device: MobileDevice,
    rows: Sequence[tuple[ConversationActivity, str]],
    fallback: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The Live Activity state; *fallback* shows the outcome of an ended run."""
    ordered = sorted(rows, key=lambda row: _ROW_PRIORITY.get(row[1], 2))
    activities = [
        activity_row(session, phase) for session, phase in ordered[:MAX_ACTIVITY_ROWS]
    ]
    if not activities and fallback:
        activities = [fallback]
    return {
        "organizationId": str(device.organization_id),
        "deviceId": str(device.id),
        "activeCount": len(rows),
        "activities": activities,
        "updatedAt": timezone.now().isoformat(),
    }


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
