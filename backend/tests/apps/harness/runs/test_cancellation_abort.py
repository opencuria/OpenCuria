"""Aborting native runs: parts, pending gates, child sessions and stubborn work."""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Any
from unittest.mock import Mock

import pytest
from asgiref.sync import sync_to_async
from django.core.exceptions import SynchronousOnlyOperation

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.interactions.service import (
    FRONTEND_EVENT_PERMISSION,
    FRONTEND_EVENT_QUESTION,
)
from apps.harness.models.interactions import QuestionRequest
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.providers.base import (
    Delta,
    Usage,
)
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.cancellation import RunCancellation, RunCancellationPorts
from apps.harness.runs.state import RunRegistry
from apps.harness.runs.timeline import FRONTEND_EVENT_PART
from apps.harness.services import HarnessService
from common.generated.realtime_frontend import ServerEvent
from tests.apps.harness.support.fakes import FakeAccessor, FakeProvider, tool_step
from tests.apps.harness.support.helpers import (
    acreate_session,
    make_service,
    parts_for_session,
    record_calls,
    wait_for_part,
)
from tests.support.rendered_logs import SECRET, rendered_logs


@pytest.mark.django_db(transaction=True)
async def test_abort_marks_message_and_parts(harness_workspace, monkeypatch) -> None:
    """Abort cancels the task and keeps streamed reasoning content."""
    trees = record_calls(RunCancellation, "abort_run_tree", monkeypatch)
    gate = asyncio.Event()
    streamed = asyncio.Event()

    class HangingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            yield Delta(reasoning="considering the layout")
            streamed.set()
            await gate.wait()
            yield Delta(text="never", usage=Usage(1, 1, 2))

    hanging = HangingProvider([])
    service, _, events = make_service(provider=hanging)
    session = await acreate_session(harness_workspace)
    await service.start_run(
        session,
        "hanging run",
        StartRunOptions(
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await asyncio.wait_for(streamed.wait(), timeout=2)
    await wait_for_part(session.id, part_type="reasoning")
    assert service.is_running(session.id)
    aborted = await service.abort_run(session.id)
    assert aborted.status == "idle"
    assert not service.is_running(session.id)
    assert [root.id for (root,), _ in trees] == [session.id]

    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = next(m for m in stored if m.role == "assistant")
    assert assistant.finish == "aborted"
    assert assistant.error == "aborted by user"
    parts = parts_for_session(session.id)
    reasoning = [p for p in parts if p.type == "reasoning"]
    assert reasoning
    assert reasoning[0].state == "completed"
    assert reasoning[0].output == "considering the layout"
    idle_events = [e for e in events if e["event"] == "harness.session_status"]
    assert idle_events
    assert idle_events[-1]["status"] == "idle"


class _CancellationSwallowingProvider(FakeProvider):
    """A provider that swallows the cancellation at one *boundary* of a step."""

    def __init__(self, boundary: str) -> None:
        super().__init__([])
        self.boundary = boundary
        self.stream_calls = 0
        self.entered = asyncio.Event()
        self.continued = asyncio.Event()

    async def chat_stream(self, model, messages, tools, opts=None):
        self.stream_calls += 1
        if self.boundary in {"provider", "completion"}:
            self.entered.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
        if self.boundary == "tool":
            for delta in tool_step("bash", {"command": "must not execute"}):
                yield delta
        elif self.boundary != "completion":
            yield Delta(text="streamed text")
            self.continued.set()
        yield Delta(usage=Usage(1, 1, 2))


def _swallow_cancelled_emit(
    service: HarnessService, boundary: str, entered: asyncio.Event
) -> None:
    """Make the frontend emit of the first text or tool start swallow its cancellation."""
    original_emit = service._emit
    assert original_emit is not None
    key = "tool_started" if boundary == "tool" else "text"

    async def swallow_cancel(event: ServerEvent[Any], data: dict[str, Any]) -> None:
        if event == FRONTEND_EVENT_PART and data.get("delta", {}).get(key):
            entered.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
        await original_emit(event, data)

    service._emit = swallow_cancel


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("boundary", ["provider", "event", "tool", "completion"])
async def test_abort_stops_progress_when_dependency_swallows_cancellation(
    harness_workspace: Any, boundary: str
) -> None:
    """A swallowed cancellation must not allow another model or tool step."""
    provider = _CancellationSwallowingProvider(boundary)
    service, _, events = make_service(provider=provider)
    if boundary in {"event", "tool"}:
        _swallow_cancelled_emit(service, boundary, provider.entered)
    accessor = FakeAccessor()

    async def get_accessor(_workspace_id: str) -> FakeAccessor:
        return accessor

    if boundary == "tool":
        service.accessor_factory = get_accessor
    session = await acreate_session(harness_workspace)
    assistant = await service.start_run(
        session,
        "stop this run",
        StartRunOptions(
            organization_id=session.organization_id,
            workspace_id=str(session.workspace_id),
        ),
    )
    await asyncio.wait_for(provider.entered.wait(), timeout=2)
    await asyncio.wait_for(service.abort_run(session.id), timeout=2)

    assistant.refresh_from_db()
    assert assistant.finish == "aborted"
    assert assistant.error == "aborted by user"
    assert not provider.continued.is_set()
    assert provider.stream_calls == 1
    assert accessor.exec_calls == []
    assert not service.is_running(session.id)
    assert events[-2]["status"] == "idle"


@pytest.mark.django_db(transaction=True)
async def test_abort_rejects_pending_permission_and_question(
    harness_workspace,
) -> None:
    """Abort marks leftover user gates rejected and notifies the frontend."""
    service, _, events = make_service()
    session = await acreate_session(harness_workspace)
    permission = await sync_to_async(PermissionRequestRepository.create)(
        organization_id=harness_workspace.runner.organization_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        tool="bash",
        pattern="reboot",
        title="$ reboot",
    )
    question = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=harness_workspace.runner.organization_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        questions=[{"question": "Continue?"}],
    )
    await service.abort_run(session.id)

    stored_permission = await sync_to_async(PermissionRequest.objects.get)(
        id=permission.id
    )
    stored_question = await sync_to_async(QuestionRequest.objects.get)(id=question.id)
    assert stored_permission.status == "rejected"
    assert stored_question.status == "rejected"
    assert any(
        event["event"] == FRONTEND_EVENT_PERMISSION
        and event.get("request_id") == str(permission.id)
        and event.get("decision") == "reject"
        and event.get("root_session_id") == str(session.id)
        for event in events
    )
    assert any(
        event["event"] == FRONTEND_EVENT_QUESTION
        and event.get("request_id") == str(question.id)
        and event.get("status") == "rejected"
        and event.get("root_session_id") == str(session.id)
        for event in events
    )


@pytest.mark.django_db(transaction=True)
async def test_abort_run_child_session_pending_gates_without_sync_orm(
    harness_workspace, monkeypatch
) -> None:
    """Aborting a child with pending gates must keep ORM calls off the event loop."""
    trees = record_calls(RunCancellation, "abort_run_tree", monkeypatch)
    service, _, events = make_service()
    parent = await acreate_session(harness_workspace)
    child = await acreate_session(
        harness_workspace, title="child", agent_name="general", parent_id=parent.id
    )
    permission = await sync_to_async(PermissionRequestRepository.create)(
        organization_id=harness_workspace.runner.organization_id,
        session_id=child.id,
        workspace_id=harness_workspace.id,
        tool="bash",
        pattern="reboot",
        title="$ reboot",
    )
    question = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=harness_workspace.runner.organization_id,
        session_id=child.id,
        workspace_id=harness_workspace.id,
        questions=[{"question": "Continue?"}],
    )
    monkeypatch.delenv("DJANGO_ALLOW_ASYNC_UNSAFE", raising=False)
    try:
        aborted = await service.abort_run(child.id)
    except SynchronousOnlyOperation:
        pytest.fail("abort_run called Django ORM from an async context")
    finally:
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    assert aborted.status == "idle"
    # A native child owns its run tree; only externally projected children
    # are stopped through their root.
    assert [root.id for (root,), _ in trees] == [child.id]
    stored_permission = await sync_to_async(PermissionRequest.objects.get)(
        id=permission.id
    )
    stored_question = await sync_to_async(QuestionRequest.objects.get)(id=question.id)
    assert stored_permission.status == "rejected"
    assert stored_question.status == "rejected"
    assert any(
        event["event"] == FRONTEND_EVENT_PERMISSION
        and event.get("request_id") == str(permission.id)
        and event.get("root_session_id") == str(parent.id)
        for event in events
    )
    assert any(
        event["event"] == FRONTEND_EVENT_QUESTION
        and event.get("request_id") == str(question.id)
        and event.get("root_session_id") == str(parent.id)
        for event in events
    )


@pytest.mark.django_db(transaction=True)
async def test_abort_run_cancels_child_session_task(
    harness_workspace,
) -> None:
    """Aborting a parent also cancels in-flight child session tasks."""
    service, _, _ = make_service()
    parent = await acreate_session(harness_workspace)
    child = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=parent.workspace_id,
        organization_id=parent.organization_id,
        title="child",
        parent_id=parent.id,
        agent_name="explore",
        mode="build",
        model="fake-model",
    )
    hang = asyncio.Event()

    async def never() -> None:
        await hang.wait()

    child_task = asyncio.create_task(never())
    service.run_registry.start_execution(str(child.id), child_task)
    await service.abort_run(parent.id)
    assert child_task.done()


@pytest.mark.django_db(transaction=True)
async def test_abort_busy_computeruse_leaves_parent_running(
    harness_workspace,
) -> None:
    """Take-control aborts computer-use children without aborting the parent."""
    service, _, _ = make_service()
    parent = await acreate_session(harness_workspace)
    computeruse = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=parent.workspace_id,
        organization_id=parent.organization_id,
        title="cu",
        parent_id=parent.id,
        agent_name="computeruse",
        mode="build",
        model="fake-model",
    )
    explore = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=parent.workspace_id,
        organization_id=parent.organization_id,
        title="explore",
        parent_id=parent.id,
        agent_name="explore",
        mode="build",
        model="fake-model",
    )
    hang = asyncio.Event()

    async def never() -> None:
        await hang.wait()

    parent_task = asyncio.create_task(never())
    cu_task = asyncio.create_task(never())
    explore_task = asyncio.create_task(never())
    service.run_registry.start_execution(str(parent.id), parent_task)
    service.run_registry.start_execution(str(computeruse.id), cu_task)
    service.run_registry.start_execution(str(explore.id), explore_task)
    await sync_to_async(HarnessSessionRepository.mark_status)(parent, "busy")
    await sync_to_async(HarnessSessionRepository.mark_status)(computeruse, "busy")
    await sync_to_async(HarnessSessionRepository.mark_status)(explore, "busy")

    aborted = await service.abort_busy_computeruse_for_workspace(parent.workspace_id)

    assert [session.id for session in aborted] == [computeruse.id]
    assert cu_task.done()
    assert not parent_task.done()
    assert not explore_task.done()
    hang.set()
    parent_task.cancel()
    explore_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await parent_task
    with pytest.raises(asyncio.CancelledError):
        await explore_task


def _cancellation(registry: RunRegistry) -> RunCancellation:
    return RunCancellation(
        RunCancellationPorts(
            close_steering=Mock(),
            emit_empty_steer_queue=Mock(),
            ensure_external_attempt_reconciled=Mock(),
            run_service_for_engine=Mock(),
            spawn_background=Mock(),
            conversations=Mock(),
            interactions=Mock(),
            run_registry=registry,
            sessions=HarnessSessionRepository,
        )
    )


async def _blocked_tool_admission(registry: RunRegistry) -> asyncio.Task[Any]:
    """A parent tool task waiting in start_run before the run task exists."""
    admission = asyncio.create_task(asyncio.Event().wait(), name="harness-tool-1")
    registry.begin_admission("child", admission)
    await asyncio.sleep(0)
    return admission


async def test_stopping_a_run_without_a_task_cancels_its_waiting_admission() -> None:
    registry = RunRegistry()
    admission = await _blocked_tool_admission(registry)

    _cancellation(registry).cancel_owned_task("child")

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(admission, 1)


async def test_a_finalizing_run_keeps_its_waiting_admission() -> None:
    registry = RunRegistry()
    admission = await _blocked_tool_admission(registry)
    registry.ensure("child").begin_finalization()

    _cancellation(registry).cancel_owned_task("child")
    await asyncio.sleep(0)

    assert not admission.done()
    admission.cancel()
    await asyncio.gather(admission, return_exceptions=True)


async def test_a_failed_run_task_logs_its_error_without_the_text() -> None:
    async def failing() -> None:
        raise RuntimeError(f"provider said {SECRET}")

    task = asyncio.create_task(failing())
    await asyncio.gather(task, return_exceptions=True)

    with rendered_logs() as logs:
        _cancellation(RunRegistry()).on_run_task_done(task, "session-1")

    logs.assert_secret_safe("harness_background_task_failed")
    assert logs.event("harness_background_task_failed")["error_type"] == "RuntimeError"
