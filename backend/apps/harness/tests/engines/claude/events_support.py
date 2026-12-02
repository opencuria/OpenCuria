"""Builders for synthetic Claude SDK events shared by the event tests."""

from __future__ import annotations

from typing import Any

from claude_agent_sdk._internal.message_parser import parse_message


class FakeAccessor:
    """Minimal accessor for engine event tests."""

    workspace_id = "workspace"


def stream_event(event: dict[str, Any], *, parent: str | None = None):
    """Parse a real SDK StreamEvent from its wire-format envelope."""
    return parse_message(
        {
            "type": "stream_event",
            "uuid": "sdk-session-message",
            "session_id": "sdk-session",
            "parent_tool_use_id": parent,
            "event": event,
        }
    )
