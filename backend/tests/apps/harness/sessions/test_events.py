"""Tests for conversation feed invalidations and the read/deleted signals."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from django.dispatch import Signal

from apps.harness.sessions import events
from apps.harness.sessions.events import (
    FRONTEND_EVENT_CONVERSATIONS_CHANGED,
    ConversationEvents,
    conversation_deleted,
    conversation_read,
    conversation_renamed,
)

WORKSPACE = uuid.UUID(int=3)
SIGNALS = {
    conversation_read: "read",
    conversation_renamed: "renamed",
    conversation_deleted: "deleted",
}


class Recorder:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any], str]] = []
        self.error = error

    async def __call__(self, event: Any, data: dict[str, Any], room: str) -> None:
        self.calls.append((str(event), data, room))
        if self.error is not None:
            raise self.error


async def test_an_invalidation_names_the_workspace() -> None:
    emit = Recorder()
    await ConversationEvents(emit=emit).emit(WORKSPACE)
    assert emit.calls == [
        (
            str(FRONTEND_EVENT_CONVERSATIONS_CHANGED),
            {"workspace_id": str(WORKSPACE)},
            str(WORKSPACE),
        )
    ]


async def test_frontend_fan_out_is_the_default(monkeypatch) -> None:
    sent: list[tuple[str, dict[str, Any], str]] = []

    async def emit_to_frontend(event: Any, data: dict[str, Any], room: str) -> None:
        sent.append((str(event), dict(data), room))

    monkeypatch.setattr(events.realtime, "emit_to_frontend", emit_to_frontend)
    await ConversationEvents().emit(str(WORKSPACE))
    assert sent == [
        (
            str(FRONTEND_EVENT_CONVERSATIONS_CHANGED),
            {"workspace_id": str(WORKSPACE)},
            str(WORKSPACE),
        )
    ]


async def test_a_failed_invalidation_never_fails_the_change(monkeypatch) -> None:
    warned: list[str] = []
    monkeypatch.setattr(events.log, "warning", lambda name, **kw: warned.append(name))
    await ConversationEvents(emit=Recorder(OSError("socket down"))).emit(WORKSPACE)
    assert warned == ["harness_frontend_emit_failed"]


def test_sync_callers_publish_immediately() -> None:
    emit = Recorder()
    ConversationEvents(emit=emit).emit_sync(WORKSPACE)
    assert len(emit.calls) == 1


async def test_callers_on_a_loop_schedule_a_kept_task() -> None:
    emit = Recorder()
    ConversationEvents(emit=emit).emit_sync(WORKSPACE)
    assert emit.calls == []
    assert len(events._pending_emits) == 1
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(emit.calls) == 1
    assert events._pending_emits == set()


@pytest.fixture
def signals():
    received: list[tuple[str, dict[str, Any]]] = []

    def ok(sender: object, signal: Signal, **kwargs: Any) -> None:
        received.append((SIGNALS[signal], kwargs))

    def broken(sender: object, signal: object, **kwargs: Any) -> None:
        raise RuntimeError("consumer down")

    for signal in SIGNALS:
        signal.connect(ok, weak=False, dispatch_uid=f"test-ok-{id(signal)}")
        signal.connect(broken, weak=False, dispatch_uid=f"test-broken-{id(signal)}")
    yield received
    for signal in SIGNALS:
        signal.disconnect(dispatch_uid=f"test-ok-{id(signal)}")
        signal.disconnect(dispatch_uid=f"test-broken-{id(signal)}")


def test_conversation_changes_reach_consumers_despite_failures(
    signals, monkeypatch
) -> None:
    logged: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        events.log, "error", lambda name, **kw: logged.append((name, kw))
    )
    session, organization = uuid.UUID(int=4), uuid.UUID(int=5)
    service = ConversationEvents()
    service.read(session)
    service.renamed(session)
    service.deleted(session, organization_id=organization, recipient_id=7)
    assert signals == [
        ("read", {"session_id": session}),
        ("renamed", {"session_id": session}),
        (
            "deleted",
            {"session_id": session, "organization_id": organization, "recipient_id": 7},
        ),
    ]
    mine = [(name, kw) for name, kw in logged if "broken" in kw["receiver"]]
    assert [name for name, _ in mine] == [
        "conversation_read_receiver_failed",
        "conversation_renamed_receiver_failed",
        "conversation_deleted_receiver_failed",
    ]
    assert all(kw["session_id"] == str(session) for _, kw in mine)
    assert not [kw for _, kw in logged if kw["receiver"].endswith(".ok")]
