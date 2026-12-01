"""Native run lifecycle: admission, scheduled runs, abort and session settings."""

from __future__ import annotations

import asyncio
import os
import uuid
from typing import Any

import pytest
import structlog.testing
from asgiref.sync import sync_to_async
from django.core.exceptions import SynchronousOnlyOperation

from apps.harness.harness_service import HarnessService
from apps.harness.interactions.models import QuestionRequest
from apps.harness.interactions.repositories import QuestionRequestRepository
from apps.harness.interactions.service import (
    FRONTEND_EVENT_PERMISSION,
    FRONTEND_EVENT_QUESTION,
)
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.models import PermissionAllowlist, PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.permissions.service import PermissionService
from apps.harness.providers.base import (
    Delta,
    ProviderAuthError,
    Usage,
)
from apps.harness.runs.events import FRONTEND_EVENT_STATUS, assistant_run_finished
from apps.harness.runs.timeline import FRONTEND_EVENT_PART
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.message_repository import HarnessMessageRepository
from apps.harness.sessions.session_repository import HarnessSessionRepository
from apps.harness.tests.fakes import FakeAccessor, FakeProvider, text_step, tool_step
from apps.harness.tests.helpers import (
    acreate_session,
    make_service,
    parts_for_session,
    wait_for_part,
)
from common.exceptions import ConflictError


@pytest.mark.django_db(transaction=True)
async def test_native_run_reuses_persisted_always_allowlist(
    harness_workspace,
) -> None:
    """Native ask decisions consult the same persistent org/workspace grant."""
    path = "/workspace/docs/guide.md"
    permissions = PermissionService(
        evaluator=PermissionEvaluator(global_rules={"read": "ask"})
    )
    from apps.harness.tests.fakes import FakeAccessor

    async def _accessor(_workspace_id: str) -> FakeAccessor:
        return FakeAccessor(files={path: b"guide"})

    service = HarnessService(
        permissions=permissions,
        provider_factory=lambda _org: FakeProvider(
            [tool_step("read", {"path": path}), text_step("done")]
        ),
        accessor_factory=_accessor,
    )
    session = await acreate_session(harness_workspace)
    await sync_to_async(PermissionAllowlist.objects.create)(
        organization_id=session.organization_id,
        workspace_id=session.workspace_id,
        tool="read",
        pattern=path,
    )

    await service.start_run(
        session,
        "read the guide",
        organization_id=session.organization_id,
        workspace_id=str(session.workspace_id),
    )
    await service.run_registry.get_task(str(session.id))

    messages = await sync_to_async(HarnessMessageRepository.list_for_session)(
        session.id
    )
    assistant = next(message for message in messages if message.role == "assistant")
    assert assistant.finish == "stop"
    assert not await sync_to_async(
        PermissionRequest.objects.filter(session_id=session.id).exists
    )()


@pytest.mark.django_db(transaction=True)
async def test_start_run_persists_messages_parts_and_history(
    harness_workspace,
) -> None:
    """Run start persists user+assistant messages and streams parts to DB."""
    service, _fake, events = make_service()
    session = await acreate_session(harness_workspace)
    history_before = HarnessMessageRepository.list_for_session(session.id)
    assert history_before == []

    assistant = await service.start_run(
        session,
        "do the thing",
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
    )
    await service.run_registry.get_task(str(session.id))

    stored = HarnessMessageRepository.list_for_session(session.id)
    assert [m.role for m in stored] == ["user", "assistant"]
    assert stored[0].content == "do the thing"
    assistant.refresh_from_db()
    assert assistant.content == "hello"
    assert assistant.finish == "stop"
    assert assistant.tokens.get("total") == 2
    assert assistant.tokens.get("prompt") == 1
    assert assistant.tokens.get("completion") == 1

    parts = parts_for_session(session.id)
    assert any(p.type == "text" and "hello" in (p.output or "") for p in parts)
    assert any(p.type == "step-finish" for p in parts)

    session.refresh_from_db()
    assert session.status == "idle"
    assert session.tokens.get("total") == 2
    assert session.tokens.get("total") == assistant.tokens.get("total")

    emitted = [e["event"] for e in events]
    assert "harness.part_updated" in emitted
    assert "harness.session_status" in emitted
    # The run ends idle; the status event is last apart from the trailing
    # conversation-feed invalidation for root sessions.
    idle_events = [e for e in events if e["event"] == "harness.session_status"]
    assert idle_events[-1]["status"] == "idle"
    assert events[-2]["event"] == "harness.session_status"
    assert events[-2]["status"] == "idle"


@pytest.mark.django_db(transaction=True)
async def test_finished_run_publishes_event_and_isolates_receivers(
    harness_workspace,
) -> None:
    """Each settled run notifies subscribers once; failures never block idle."""
    received: list[uuid.UUID] = []

    def failing(sender, message_id, **kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("subscriber failed")

    def recording(sender, message_id, **kwargs):  # type: ignore[no-untyped-def]
        received.append(message_id)

    assistant_run_finished.connect(failing)
    assistant_run_finished.connect(recording)
    try:
        service, _, events = make_service()
        session = await acreate_session(harness_workspace)
        assistant = await service.start_run(
            session,
            "hello",
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        )
        background = service.run_registry.get_task(str(session.id))
        if background is not None:
            await background
    finally:
        assistant_run_finished.disconnect(failing)
        assistant_run_finished.disconnect(recording)

    assert received == [assistant.id]
    assert not service.is_running(session.id)
    assert service.run_registry.get(str(session.id)) is None
    statuses = [e for e in events if e["event"] == FRONTEND_EVENT_STATUS]
    assert statuses[-1]["status"] == "idle"


@pytest.mark.django_db(transaction=True)
async def test_double_run_rejected_with_conflict(harness_workspace) -> None:
    """A second start while a run is active raises ConflictError (409)."""
    gate = asyncio.Event()
    started = asyncio.Event()

    class SlowProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):  # type: ignore[no-untyped-def]
            started.set()
            await gate.wait()
            yield Delta(text="slow", usage=Usage(1, 1, 2))

    slow = SlowProvider([text_step("slow")])
    service, _, _ = make_service(provider=slow)
    session = await acreate_session(harness_workspace)
    assistant_first = await service.start_run(
        session,
        "slow run",
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
    )
    await started.wait()
    with pytest.raises(ConflictError, match="active run"):
        await service.start_run(
            session,
            "second run",
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        )
    gate.set()
    await service.run_registry.get_task(str(session.id))
    assert assistant_first.id is not None


@pytest.mark.django_db(transaction=True)
async def test_abort_marks_message_and_parts(harness_workspace) -> None:
    """Abort cancels the task and keeps streamed reasoning content."""
    gate = asyncio.Event()
    streamed = asyncio.Event()

    class HangingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):  # type: ignore[no-untyped-def]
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
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
    )
    await asyncio.wait_for(streamed.wait(), timeout=2)
    await wait_for_part(session.id, part_type="reasoning")
    assert service.is_running(session.id)
    aborted = await service.abort_run(session.id)
    assert aborted.status == "idle"
    assert not service.is_running(session.id)

    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = [m for m in stored if m.role == "assistant"][0]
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


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("boundary", ["provider", "event", "tool", "completion"])
async def test_abort_stops_progress_when_dependency_swallows_cancellation(
    harness_workspace: Any, boundary: str
) -> None:
    """A swallowed cancellation must not allow another model or tool step."""
    entered = asyncio.Event()
    continued = asyncio.Event()
    provider_calls = 0

    class CancellationSwallowingProvider(FakeProvider):
        async def chat_stream(  # type: ignore[no-untyped-def]
            self, model, messages, tools, opts=None
        ):
            nonlocal provider_calls
            provider_calls += 1
            if boundary in {"provider", "completion"}:
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    pass
            if boundary == "tool":
                for delta in tool_step("bash", {"command": "must not execute"}):
                    yield delta
            elif boundary != "completion":
                yield Delta(text="streamed text")
                continued.set()
            yield Delta(usage=Usage(1, 1, 2))

    provider = CancellationSwallowingProvider([])
    service, _, events = make_service(provider=provider)
    if boundary in {"event", "tool"}:
        original_emit = service._emit
        assert original_emit is not None

        async def swallow_cancel(event: str, data: dict[str, Any]) -> None:
            key = "tool_started" if boundary == "tool" else "text"
            if event == FRONTEND_EVENT_PART and data.get("delta", {}).get(key):
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    pass
            await original_emit(event, data)

        service._emit = swallow_cancel
    if boundary == "tool":
        from apps.harness.tests.fakes import FakeAccessor

        accessor = FakeAccessor()

        async def get_accessor(_workspace_id: str) -> FakeAccessor:
            return accessor

        service._accessor_factory = get_accessor
    session = await acreate_session(harness_workspace)
    assistant = await service.start_run(
        session,
        "stop this run",
        organization_id=session.organization_id,
        workspace_id=str(session.workspace_id),
    )
    await asyncio.wait_for(entered.wait(), timeout=2)
    await asyncio.wait_for(service.abort_run(session.id), timeout=2)

    assistant.refresh_from_db()
    assert assistant.finish == "aborted"
    assert assistant.error == "aborted by user"
    assert not continued.is_set()
    assert provider_calls == 1
    if boundary == "tool":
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
async def test_start_run_settles_open_text_and_reasoning_parts(
    harness_workspace,
) -> None:
    """A finished run persists leftover text/reasoning parts as completed."""
    provider = FakeProvider(
        [
            [
                Delta(reasoning="planning the change"),
                Delta(text="hello", usage=Usage(1, 1, 2)),
            ]
        ]
    )
    service, _, _events = make_service(provider=provider)
    session = await acreate_session(harness_workspace)
    await service.start_run(
        session,
        "do the thing",
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
    )
    await service.run_registry.get_task(str(session.id))

    parts = parts_for_session(session.id)
    reasoning = [p for p in parts if p.type == "reasoning"]
    text = [p for p in parts if p.type == "text"]
    assert reasoning
    assert reasoning[0].state == "completed"
    assert reasoning[0].output == "planning the change"
    assert text
    assert text[0].state == "completed"
    assert "hello" in (text[0].output or "")


@pytest.mark.django_db(transaction=True)
async def test_run_error_preserves_stream_content_and_fails_tools(
    harness_workspace,
) -> None:
    """A provider crash completes thoughts and fails leftover tools."""

    class FailingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):  # type: ignore[no-untyped-def]
            yield Delta(reasoning="almost there")
            raise RuntimeError("provider exploded")

    service, _, _events = make_service(provider=FailingProvider([]))
    session = await acreate_session(harness_workspace)
    await service.start_run(
        session,
        "will fail",
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
    )
    await service.run_registry.get_task(str(session.id))

    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = [m for m in stored if m.role == "assistant"][0]
    assert assistant.finish == "error"
    assert "provider exploded" in (assistant.error or "")
    parts = parts_for_session(session.id)
    reasoning = [p for p in parts if p.type == "reasoning"]
    assert reasoning
    assert reasoning[0].state == "completed"
    assert reasoning[0].output == "almost there"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("error", "level", "event"),
    [
        (ProviderAuthError("rejected", provider="openai"), "warning", "provider"),
        (RuntimeError("bug"), "error", "harness_run_failed"),
    ],
)
async def test_provider_failures_log_without_a_traceback(
    harness_workspace, error, level, event
) -> None:
    """A rejected key is user configuration; only unexpected crashes are errors."""

    class FailingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):  # type: ignore[no-untyped-def]
            raise error
            yield Delta(text="unused")  # pragma: no cover

    service, _, _events = make_service(provider=FailingProvider([]))
    session = await acreate_session(harness_workspace)
    with structlog.testing.capture_logs() as logs:
        await service.start_run(
            session,
            "will fail",
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        )
        await service.run_registry.get_task(str(session.id))

    failures = [entry for entry in logs if entry["log_level"] in {"warning", "error"}]
    assert [entry["log_level"] for entry in failures] == [level], failures
    assert event in failures[0]["event"]
    assert ("exc_info" in failures[0]) is (level == "error")


async def test_spawn_background_detaches_asgiref_executor() -> None:
    """Background tasks must not inherit the HTTP request executor."""
    from asgiref.sync import AsyncToSync

    seen: dict[str, Any] = {}

    async def probe() -> None:
        seen["executor"] = getattr(AsyncToSync.executors, "current", None)

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
    )
    sentinel = object()
    AsyncToSync.executors.current = sentinel
    try:
        await service._spawn_background(probe())
    finally:
        if getattr(AsyncToSync.executors, "current", None) is sentinel:
            del AsyncToSync.executors.current

    assert "executor" in seen
    assert seen["executor"] is not sentinel


@pytest.mark.django_db(transaction=True)
async def test_execute_run_loads_selected_provider_without_sync_orm(
    harness_workspace, provider_account_factory, monkeypatch
) -> None:
    """Production path (no provider_factory) must not hit ORM from asyncio."""
    from apps.harness.providers.models_catalog import ProviderModel
    from apps.harness.providers.openrouter import OpenRouterAdapter
    from apps.harness.services import ProviderConfigService

    org_id = harness_workspace.runner.organization_id
    account = provider_account_factory("openrouter")
    session = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="orm-safe run",
        agent_name="build",
        mode="build",
        model="openrouter/fake-model",
    )

    async def _scripted_stream(self, model, messages, tools, opts=None):  # type: ignore[no-untyped-def]
        yield Delta(text="hello", usage=Usage(1, 1, 2))

    monkeypatch.setattr(OpenRouterAdapter, "chat_stream", _scripted_stream)

    def _fake_list(self, organization_id, *, user_id, account_ids=None):  # type: ignore[no-untyped-def]
        assert user_id == harness_workspace.created_by_id
        assert account_ids == {"openrouter": str(account.id)}
        assert organization_id == org_id
        return [
            ProviderModel(
                id="openrouter/fake-model",
                name="Fake",
                reasoning_efforts=("high",),
                default_effort="high",
                supports_tools=True,
                context_length=128_000,
                max_output_tokens=8_192,
            )
        ]

    monkeypatch.setattr(ProviderConfigService, "list_models", _fake_list)

    collected: list[dict[str, Any]] = []

    async def _emit(event: str, data: dict[str, Any]) -> None:
        collected.append({"event": event, **data})

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=_emit,
    )
    monkeypatch.delenv("DJANGO_ALLOW_ASYNC_UNSAFE", raising=False)
    try:
        await service.start_run(
            session,
            "say hello",
            organization_id=org_id,
            workspace_id=str(harness_workspace.id),
            user_id=harness_workspace.created_by_id,
        )
        await service.run_registry.get_task(str(session.id))
    except SynchronousOnlyOperation:
        pytest.fail("_execute_run called Django ORM from an async context")
    finally:
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = [m for m in stored if m.role == "assistant"][0]
    assert assistant.finish == "stop"
    assert assistant.content == "hello"


@pytest.mark.django_db(transaction=True)
def test_session_access_rejects_user_prompts_to_child(harness_workspace) -> None:
    """Users cannot prompt subagent child sessions; root sessions stay open."""
    service, _, _ = make_service()
    parent = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        prompt="parent",
    )
    child = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        prompt="child",
        parent_id=parent.id,
    )
    SessionAccessService.require_user_promptable(parent.parent_id)
    with pytest.raises(ValueError, match="subagent"):
        SessionAccessService.require_user_promptable(child.parent_id)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("hidden_agent", ("title", "compaction"))
def test_create_session_child_rejects_hidden_agent(
    harness_workspace, hidden_agent: str
) -> None:
    """Hidden agents cannot be spawned as subagent child sessions."""
    service, _, _ = make_service()
    parent = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        prompt="parent",
    )
    with pytest.raises(ValueError, match="subagent child"):
        service.create_session(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            prompt="child",
            parent_id=parent.id,
            agent_name=hidden_agent,
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("agent", "requested_effort", "expected_effort"),
    [("build", "", "high"), ("plan", "", "low"), ("build", "low", "low")],
)
def test_create_session_uses_agent_effort_unless_explicit(
    harness_workspace, agent, requested_effort, expected_effort
) -> None:
    """Agent-specific defaults apply without a ProviderConfig row."""
    from apps.harness.services import AgentConfigService

    org_id = harness_workspace.runner.organization_id
    AgentConfigService().save_configs(
        org_id,
        [
            {"agent": "build", "model": "build-model", "effort": "high"},
            {"agent": "plan", "model": "plan-model", "effort": "low"},
        ],
    )
    service, _, _ = make_service()
    session = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        prompt="think hard",
        mode=agent,
        reasoning_effort=requested_effort,
    )
    assert session.reasoning_effort == expected_effort


@pytest.mark.django_db(transaction=True)
async def test_set_mode_aligns_agent_name(harness_workspace) -> None:
    """set_mode(plan) also sets agent_name to plan."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace)
    assert session.agent_name == "build"
    updated = await sync_to_async(service.session_settings.set_mode)(session.id, "plan")
    assert updated.mode == "plan"
    assert updated.agent_name == "plan"


@pytest.mark.django_db(transaction=True)
async def test_missing_provider_config_raises(harness_workspace) -> None:
    """start_run without a model or agent default is refused before a task runs."""
    collected: list[dict[str, Any]] = []

    async def _emit(event: str, data: dict[str, Any]) -> None:
        collected.append({"event": event, **data})

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=_emit,
    )
    session = await acreate_session(harness_workspace)
    session.model = ""
    await sync_to_async(HarnessSessionRepository.set_model)(session, "")
    with pytest.raises(ValueError, match="^No model selected"):
        await service.start_run(
            session,
            "needs config",
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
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


# ---------------------------------------------------------------------------
# Reliable chat timeline regression tests (positions, live ids, boundaries)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
async def test_status_busy_and_idle_carry_current_assistant_message_id(
    harness_workspace,
) -> None:
    """Follow-up turns emit busy/idle with the fresh assistant message id."""
    service, _, events = make_service()
    session = await acreate_session(harness_workspace)
    org_id = harness_workspace.runner.organization_id
    first = await service.start_run(
        session,
        "first",
        organization_id=org_id,
        workspace_id=str(harness_workspace.id),
    )
    await service.run_registry.get_task(str(session.id))
    busy_first = [
        e
        for e in events
        if e.get("event") == FRONTEND_EVENT_STATUS and e.get("status") == "busy"
    ]
    idle_first = [
        e
        for e in events
        if e.get("event") == FRONTEND_EVENT_STATUS and e.get("status") == "idle"
    ]
    assert busy_first
    assert busy_first[-1]["message_id"] == str(first.id)
    assert idle_first
    assert idle_first[-1]["message_id"] == str(first.id)
    events.clear()
    session.refresh_from_db()
    second = await service.start_run(
        session,
        "second",
        organization_id=org_id,
        workspace_id=str(harness_workspace.id),
    )
    await service.run_registry.get_task(str(session.id))
    assert str(second.id) != str(first.id)
    busy_second = [
        e
        for e in events
        if e.get("event") == FRONTEND_EVENT_STATUS and e.get("status") == "busy"
    ]
    idle_second = [
        e
        for e in events
        if e.get("event") == FRONTEND_EVENT_STATUS and e.get("status") == "idle"
    ]
    assert busy_second
    assert busy_second[-1]["message_id"] == str(second.id)
    assert idle_second
    assert idle_second[-1]["message_id"] == str(second.id)
    stored = HarnessMessageRepository.list_for_session(session.id)
    assert [m.position for m in stored] == [0, 1, 2, 3]
