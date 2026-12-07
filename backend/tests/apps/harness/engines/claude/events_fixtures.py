"""Builders for synthetic Claude SDK events shared by the event tests."""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import (
    Message,
    StreamEvent,
    TaskNotificationMessage,
    TaskProgressMessage,
)
from claude_agent_sdk._internal.message_parser import parse_message

from tests.apps.harness.support.fakes import FakeAccessor as WorkspaceFake


class FakeAccessor(WorkspaceFake):
    """Minimal accessor for engine event tests."""

    def __init__(self) -> None:
        super().__init__("workspace")


def stream_event(event: dict[str, Any], *, parent: str | None = None) -> StreamEvent:
    """Parse a real SDK StreamEvent from its wire-format envelope."""
    message = parse_message(
        {
            "type": "stream_event",
            "uuid": "sdk-session-message",
            "session_id": "sdk-session",
            "parent_tool_use_id": parent,
            "event": event,
        }
    )
    assert isinstance(message, StreamEvent)
    return message


def sdk_message(raw: dict[str, Any]) -> Message:
    """Parse one real SDK message from its wire format."""
    message = parse_message(raw)
    assert message is not None
    return message


def task_notification(
    task_id: str, tool_use_id: str, status: str, summary: str
) -> TaskNotificationMessage:
    """Parse the CLI's terminal notification of a task (raw CLI status)."""
    message = sdk_message(
        {
            "type": "system",
            "subtype": "task_notification",
            "task_id": task_id,
            "tool_use_id": tool_use_id,
            "status": status,
            "output_file": "",
            "summary": summary,
            "uuid": f"sdk-notification-{task_id}",
            "session_id": "sdk-session",
        }
    )
    assert isinstance(message, TaskNotificationMessage)
    return message


def task_progress(
    task_id: str, tool_use_id: str, **payload: object
) -> TaskProgressMessage:
    """Parse the CLI's progress report of a task with extra *payload* fields."""
    message = sdk_message(
        {
            "type": "system",
            "subtype": "task_progress",
            "task_id": task_id,
            "tool_use_id": tool_use_id,
            "description": "",
            "usage": {"total_tokens": 0, "tool_uses": 0, "duration_ms": 0},
            "uuid": f"sdk-progress-{task_id}",
            "session_id": "sdk-session",
            **payload,
        }
    )
    assert isinstance(message, TaskProgressMessage)
    return message
