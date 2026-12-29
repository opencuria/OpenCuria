"""Tests for the run lifecycle events the harness publishes to its consumers."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.harness.models.sessions import HarnessSession
from apps.harness.runs import events
from apps.harness.runs.events import (
    assistant_run_finished,
    publish_assistant_run_finished,
    publish_session_activity,
    session_activity_changed,
    session_status_payload,
)
from common.generated import realtime_frontend as frontend_events


@pytest.fixture
def received():
    calls: list[dict[str, Any]] = []

    def ok(sender: object, signal: object, **kwargs: Any) -> None:
        calls.append(kwargs)

    def broken(sender: object, signal: object, **kwargs: Any) -> None:
        raise RuntimeError("consumer down")

    for signal in (session_activity_changed, assistant_run_finished):
        signal.connect(ok, weak=False, dispatch_uid=f"test-ok-{id(signal)}")
        signal.connect(broken, weak=False, dispatch_uid=f"test-broken-{id(signal)}")
    yield calls
    for signal in (session_activity_changed, assistant_run_finished):
        signal.disconnect(dispatch_uid=f"test-ok-{id(signal)}")
        signal.disconnect(dispatch_uid=f"test-broken-{id(signal)}")


@pytest.mark.parametrize(
    "event",
    [
        frontend_events.HARNESS_SESSION_STATUS,
        frontend_events.HARNESS_PERMISSION_REQUIRED,
        frontend_events.HARNESS_QUESTION_REQUIRED,
        frontend_events.HARNESS_TODO_UPDATED,
    ],
)
async def test_lifecycle_events_reach_every_consumer(received, event, monkeypatch):
    logged: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        events.log, "error", lambda name, **kw: logged.append((name, kw))
    )
    await publish_session_activity(event, {"session_id": "s1"})
    assert received == [{"event": event, "data": {"session_id": "s1"}}]
    failures = [kw for _, kw in logged if "broken" in kw["receiver"]]
    assert failures == [{"session_id": "s1", "receiver": failures[0]["receiver"]}]
    assert {name for name, _ in logged} == {"session_activity_receiver_failed"}
    assert not [kw for _, kw in logged if kw["receiver"].endswith(".ok")]


async def test_hot_path_events_are_not_published(received) -> None:
    await publish_session_activity(frontend_events.HARNESS_PART_UPDATED, {})
    assert received == []


async def test_finished_runs_notify_consumers_despite_failures(
    received, monkeypatch
) -> None:
    logged: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        events.log, "error", lambda name, **kw: logged.append((name, kw))
    )
    message_id = uuid.uuid4()
    await publish_assistant_run_finished(message_id, session_id="s1")
    assert received == [{"message_id": message_id}]
    failures = [kw for _, kw in logged if "broken" in kw["receiver"]]
    assert len(failures) == 1
    assert failures[0]["session_id"] == "s1"
    assert isinstance(failures[0]["exc_info"], RuntimeError)
    assert {name for name, _ in logged} == {"assistant_run_finished_receiver_failed"}
    assert not [kw for _, kw in logged if kw["receiver"].endswith(".ok")]


def _session(**fields: Any) -> HarnessSession:
    values: dict[str, Any] = {
        "id": uuid.UUID(int=1),
        "workspace_id": uuid.UUID(int=2),
        "model": "anthropic/sonnet",
        "reasoning_effort": "high",
    }
    values.update(fields)
    return HarnessSession(**values)


def test_status_payloads_name_their_turn() -> None:
    payload = session_status_payload(
        _session(),
        "running",
        model=" openai/gpt ",
        assistant_id="a1",
        user_message_id="u1",
    )
    assert payload == {
        "workspace_id": str(uuid.UUID(int=2)),
        "session_id": str(uuid.UUID(int=1)),
        "status": "running",
        "model": "openai/gpt",
        "reasoning_effort": "high",
        "message_id": "a1",
        "user_message_id": "u1",
    }


def test_missing_ids_come_from_the_run_context() -> None:
    context = {"message_id": "a2", "user_message_id": "u2"}
    payload = session_status_payload(_session(), "idle", context=context)
    assert (payload["message_id"], payload["user_message_id"]) == ("a2", "u2")
    assert payload["model"] == "anthropic/sonnet"
    bare = session_status_payload(_session(model="", reasoning_effort=""), "idle")
    assert "message_id" not in bare
    assert "user_message_id" not in bare
    assert (bare["model"], bare["reasoning_effort"]) == ("", "")
