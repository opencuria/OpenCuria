"""Tests for the events the notification outbox subscribes to."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.accounts.events import login_sessions_ended
from apps.accounts.models import LoginSession
from apps.harness.models.sessions import HarnessMessage
from apps.harness.runs.events import assistant_run_finished, session_activity_changed
from apps.harness.sessions.events import (
    conversation_deleted,
    conversation_read,
    conversation_renamed,
)
from apps.notifications import signals
from apps.notifications.services.outbox import NotificationOutbox

pytestmark = pytest.mark.django_db


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    """Replace the outbox writes with recorders."""
    calls: list[tuple[str, tuple[Any, ...]]] = []
    for name in (
        "record_finished",
        "record_activity",
        "record_changed",
        "record_deleted",
        "record_signed_out",
    ):

        def record(self: object, *args: Any, _name: str = name) -> None:
            calls.append((_name, args))

        monkeypatch.setattr(NotificationOutbox, name, record)
    return calls


def test_events_reach_the_outbox(
    recorded: list[tuple[str, tuple[Any, ...]]],
) -> None:
    """The app subscribes every receiver at startup."""
    message_id, session_id, org_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    assistant_run_finished.send(sender=HarnessMessage, message_id=message_id)
    session_activity_changed.send(
        sender=HarnessMessage, event="harness.session_status", data={"status": "busy"}
    )
    conversation_read.send(sender=HarnessMessage, session_id=session_id)
    conversation_renamed.send(sender=HarnessMessage, session_id=session_id)
    conversation_deleted.send(
        sender=HarnessMessage,
        session_id=session_id,
        organization_id=org_id,
        recipient_id=7,
    )
    login_sessions_ended.send(sender=LoginSession, session_ids=[session_id])

    assert recorded == [
        ("record_finished", (message_id,)),
        ("record_activity", ("harness.session_status", {"status": "busy"})),
        ("record_changed", (session_id,)),
        ("record_changed", (session_id,)),
        ("record_deleted", (org_id, 7)),
        ("record_signed_out", ([session_id],)),
    ]


def test_connecting_twice_subscribes_once(
    recorded: list[tuple[str, tuple[Any, ...]]],
) -> None:
    """A repeated connect never records an event twice."""
    signals.connect()

    assistant_run_finished.send(sender=HarnessMessage, message_id=uuid.uuid4())

    assert [name for name, _ in recorded] == ["record_finished"]
