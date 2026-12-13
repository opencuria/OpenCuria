"""Tests for M6 harness socket payloads (fake frontend emit)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.interactions.service import FRONTEND_EVENT_PERMISSION
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.events import FRONTEND_EVENT_STATUS
from apps.harness.runs.timeline import (
    FRONTEND_EVENT_PART,
    FRONTEND_EVENT_SUBTASK_FINISHED,
    FRONTEND_EVENT_SUBTASK_STARTED,
    FRONTEND_EVENT_TODO,
)
from apps.harness.services import HarnessService
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.events import FRONTEND_EVENT_CONVERSATIONS_CHANGED
from tests.apps.harness.support.fakes import FakeProvider, text_step
from tests.apps.harness.support.helpers import (
    finish_run,
    parts_for_session,
    stored_session,
)

pytestmark = pytest.mark.django_db(transaction=True)


async def test_socket_event_payloads(harness_workspace) -> None:
    """Runner events persist to DB and forward shaped socket payloads."""
    emitted: list[dict[str, Any]] = []

    async def _emit(event: str, data: dict[str, Any]) -> None:
        emitted.append({"event": event, **data})

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=_emit,
        provider_factory=lambda _org: FakeProvider(final=text_step("socket-answer")),
    )
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="sockets",
        agent_name="build",
        mode="build",
        model="fake-model",
    )
    await service.start_run(
        session,
        "socket run",
        StartRunOptions(
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await finish_run(service, session.id)

    by_event: dict[str, list[dict[str, Any]]] = {}
    for item in emitted:
        by_event.setdefault(item["event"], []).append(item)
    assert FRONTEND_EVENT_STATUS in by_event
    assert by_event[FRONTEND_EVENT_STATUS][0]["status"] == "busy"
    assert by_event[FRONTEND_EVENT_STATUS][0]["model"] == "fake-model"
    assert by_event[FRONTEND_EVENT_STATUS][-1]["status"] == "idle"
    assert by_event[FRONTEND_EVENT_STATUS][-1]["model"] == "fake-model"
    part_events = by_event[FRONTEND_EVENT_PART]
    assert part_events
    assert all(
        e["workspace_id"] == str(harness_workspace.id)
        and e["session_id"] == str(session.id)
        for e in part_events
    )
    deltas = [e.get("delta", {}) for e in part_events]
    assert any("text" in d for d in deltas)
    assert any("step_finish" in d for d in deltas)
    changed = by_event[FRONTEND_EVENT_CONVERSATIONS_CHANGED]
    assert len(changed) == 1  # idle completion only; not once per streamed token
    assert changed[0] == {
        "event": FRONTEND_EVENT_CONVERSATIONS_CHANGED,
        "workspace_id": str(harness_workspace.id),
    }


async def test_conversation_changes_emit_for_lifecycle_mutations(
    harness_workspace,
) -> None:
    """Synchronous and async mutations notify only the affected workspace."""
    emitted: list[dict[str, Any]] = []

    async def _emit(event: str, data: dict[str, Any]) -> None:
        emitted.append({"event": event, **data})

    service = HarnessService(emit=_emit)
    session = await sync_to_async(service.create_session)(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            prompt="Create lifecycle session",
            title="initial title",
        ),
    )
    await sync_to_async(service.session_settings.update_title)(session.id, "Renamed")
    conversations = ConversationService(events=service.conversation_events)
    await sync_to_async(conversations.mark_session_read)(session.id)
    await sync_to_async(conversations.mark_session_unread)(session.id)
    forked = await conversations.fork_session(session.id)
    await service.delete_session(session.id)

    changed = [
        item
        for item in emitted
        if item["event"] == FRONTEND_EVENT_CONVERSATIONS_CHANGED
    ]
    assert len(changed) == 6
    assert all(
        item
        == {
            "event": FRONTEND_EVENT_CONVERSATIONS_CHANGED,
            "workspace_id": str(harness_workspace.id),
        }
        for item in changed
    )
    # Fork notifies once, and remains a root conversation in the same workspace.
    assert forked.parent_id is None


@pytest.mark.parametrize("is_child", [False, True], ids=["root", "child"])
@pytest.mark.parametrize("mode", ["plan", "build"])
async def test_mode_change_invalidates_only_root_conversations(
    harness_workspace, is_child: bool, mode: str
) -> None:
    """Persist normalized mode/agent before notifying the root workspace feed."""
    emitted: list[dict[str, Any]] = []

    async def _emit(event: str, data: dict[str, Any]) -> None:
        stored = await sync_to_async(stored_session)(session.id)
        assert stored.mode == mode
        assert stored.agent_name == mode
        emitted.append({"event": event, **data})

    service = HarnessService(emit=_emit)
    parent = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="parent",
    )
    session = HarnessSessionRepository.create(
        workspace_id=parent.workspace_id,
        organization_id=parent.organization_id,
        title="mode change",
        mode="build" if mode == "plan" else "plan",
        agent_name="build" if mode == "plan" else "plan",
        parent_id=parent.id if is_child else None,
    )

    updated = await sync_to_async(service.session_settings.set_mode)(
        session.id, f" {mode.upper()} "
    )
    stored = await sync_to_async(stored_session)(session.id)
    assert updated.mode == stored.mode == mode
    assert updated.agent_name == stored.agent_name == mode
    assert emitted == (
        []
        if is_child
        else [
            {
                "event": FRONTEND_EVENT_CONVERSATIONS_CHANGED,
                "workspace_id": str(harness_workspace.id),
            }
        ]
    )


async def test_conversation_change_emit_failure_is_best_effort(
    harness_workspace,
) -> None:
    """A failed socket emit cannot break a synchronous lifecycle mutation."""

    async def _broken_emit(_event: str, _data: dict[str, Any]) -> None:
        raise RuntimeError("socket unavailable")

    service = HarnessService(emit=_broken_emit)
    session = await sync_to_async(service.create_session)(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            prompt="Emit failure remains harmless",
        ),
    )
    renamed = await sync_to_async(service.session_settings.update_title)(
        session.id, "Still works"
    )
    assert renamed.title == "Still works"


async def test_todo_subtask_permission_socket_shapes(harness_workspace) -> None:
    """todo/subtask/permission events carry workspace+session ids."""
    emitted: list[dict[str, Any]] = []

    async def _emit(event: str, data: dict[str, Any]) -> None:
        emitted.append({"event": event, **data})

    service = HarnessService(emit=_emit)
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="shapes",
    )
    assistant = HarnessMessageRepository.create(session_id=session.id, role="assistant")
    await service.on_runner_event(
        session,
        assistant,
        {"type": "todo_updated", "step": 1, "todos": [{"content": "x"}]},
    )
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "subtask_started",
            "subtask_id": "sub-1",
            "agent": "explore",
            "description": "research",
            "model": "child-model",
            "reasoning_effort": "high",
        },
    )
    part = parts_for_session(session.id)
    assert any(p.type == "subtask" for p in part)
    await service.on_runner_event(
        session,
        assistant,
        {
            "type": "subtask_finished",
            "subtask_id": "sub-1",
            "agent": "explore",
            "status": "completed",
            "summary": "found it",
        },
    )

    by_event: dict[str, list[dict[str, Any]]] = {}
    for item in emitted:
        by_event.setdefault(item["event"], []).append(item)
    todo = by_event[FRONTEND_EVENT_TODO][0]
    assert todo["workspace_id"] == str(harness_workspace.id)
    assert todo["session_id"] == str(session.id)
    assert todo["todos"] == [{"content": "x"}]
    started = by_event[FRONTEND_EVENT_SUBTASK_STARTED][0]
    assert started["subtask_id"] == "sub-1"
    assert started["part_id"]
    assert started.get("child_session_id", "") == ""
    assert started["model"] == "child-model"
    assert started["reasoning_effort"] == "high"
    finished = by_event[FRONTEND_EVENT_SUBTASK_FINISHED][0]
    assert finished["status"] == "completed"


async def test_permission_event_emitted_once_with_request_id(
    harness_workspace,
) -> None:
    """Permission requests emit one event containing their request_id."""
    emitted: list[dict[str, Any]] = []

    async def _emit(event: str, data: dict[str, Any]) -> None:
        emitted.append({"event": event, **data})

    service = HarnessService(emit=_emit)
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="perm",
    )
    assistant = HarnessMessageRepository.create(session_id=session.id, role="assistant")
    permission_task = asyncio.create_task(
        service.interactions.request_permission(
            session,
            assistant,
            tool="bash",
            action="rm -rf /tmp/x",
            title="$ rm -rf /tmp/x",
            call_id="call-9",
        )
    )
    await asyncio.sleep(0.05)
    permission_events = [
        item for item in emitted if item["event"] == FRONTEND_EVENT_PERMISSION
    ]
    assert len(permission_events) == 1
    assert permission_events[0]["request_id"]
    assert permission_events[0]["tool"] == "bash"
    assert permission_events[0]["call_id"] == "call-9"
    assert permission_events[0]["agent_name"] == session.agent_name
    assert permission_events[0]["root_session_id"] == str(session.id)
    assert permission_events[0]["session_id"] == str(session.id)
    await service.interactions.resolve_permission(
        session=session,
        request_id=uuid.UUID(permission_events[0]["request_id"]),
        response="once",
    )
    decision = await permission_task
    assert decision == "once"
