"""Native run lifecycle: admission, persistence, errors and status events."""

from __future__ import annotations

import asyncio
import os
import uuid
from typing import Any

import pytest
import structlog.testing
from asgiref.sync import sync_to_async
from django.core.exceptions import SynchronousOnlyOperation

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.models import PermissionAllowlist, PermissionRequest
from apps.harness.permissions.service import PermissionService
from apps.harness.providers.base import (
    Delta,
    ProviderAuthError,
    Usage,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.events import FRONTEND_EVENT_STATUS, assistant_run_finished
from apps.harness.runs.execution import RunExecution
from apps.harness.services import HarnessService
from common.exceptions import ConflictError
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    text_step,
    tool_step,
)
from tests.apps.harness.support.helpers import (
    acreate_session,
    finish_run,
    make_service,
    parts_for_session,
    record_calls,
)


@pytest.mark.django_db(transaction=True)
async def test_native_run_reuses_persisted_always_allowlist(
    harness_workspace,
) -> None:
    """Native ask decisions consult the same persistent org/workspace grant."""
    path = "/workspace/docs/guide.md"
    permissions = PermissionService(
        evaluator=PermissionEvaluator(global_rules={"read": "ask"})
    )
    from tests.apps.harness.support.fakes import FakeAccessor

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
        StartRunOptions(
            organization_id=session.organization_id,
            workspace_id=str(session.workspace_id),
        ),
    )
    await finish_run(service, session.id)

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
    harness_workspace, monkeypatch
) -> None:
    """Run start persists user+assistant messages and streams parts to DB."""
    executed = record_calls(RunExecution, "execute", monkeypatch)
    service, _fake, events = make_service()
    session = await acreate_session(harness_workspace)
    history_before = HarnessMessageRepository.list_for_session(session.id)
    assert history_before == []

    assistant = await service.start_run(
        session,
        "do the thing",
        StartRunOptions(
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await finish_run(service, session.id)

    stored = HarnessMessageRepository.list_for_session(session.id)
    assert [m.role for m in stored] == ["user", "assistant"]
    assert stored[0].content == "do the thing"
    assert [(turn["session"].id, turn["assistant"].id) for _, turn in executed] == [
        (session.id, assistant.id)
    ]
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

    def failing(sender, message_id, **kwargs):
        raise RuntimeError("subscriber failed")

    def recording(sender, message_id, **kwargs):
        received.append(message_id)

    assistant_run_finished.connect(failing)
    assistant_run_finished.connect(recording)
    try:
        service, _, events = make_service()
        session = await acreate_session(harness_workspace)
        assistant = await service.start_run(
            session,
            "hello",
            StartRunOptions(
                organization_id=harness_workspace.runner.organization_id,
                workspace_id=str(harness_workspace.id),
            ),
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
        async def chat_stream(self, model, messages, tools, opts=None):
            started.set()
            await gate.wait()
            yield Delta(text="slow", usage=Usage(1, 1, 2))

    slow = SlowProvider([text_step("slow")])
    service, _, _ = make_service(provider=slow)
    session = await acreate_session(harness_workspace)
    assistant_first = await service.start_run(
        session,
        "slow run",
        StartRunOptions(
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await started.wait()
    with pytest.raises(ConflictError, match="active run"):
        await service.start_run(
            session,
            "second run",
            StartRunOptions(
                organization_id=harness_workspace.runner.organization_id,
                workspace_id=str(harness_workspace.id),
            ),
        )
    gate.set()
    await finish_run(service, session.id)
    assert assistant_first.id is not None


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
        StartRunOptions(
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await finish_run(service, session.id)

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
    harness_workspace, monkeypatch
) -> None:
    """A provider crash completes thoughts and fails leftover tools."""
    executed = record_calls(RunExecution, "execute", monkeypatch)

    class FailingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            yield Delta(reasoning="almost there")
            raise RuntimeError("provider exploded")

    service, _, _events = make_service(provider=FailingProvider([]))
    session = await acreate_session(harness_workspace)
    await service.start_run(
        session,
        "will fail",
        StartRunOptions(
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await finish_run(service, session.id)

    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = next(m for m in stored if m.role == "assistant")
    assert assistant.finish == "error"
    assert "provider exploded" in (assistant.error or "")
    assert [turn["prompt"] for _, turn in executed] == ["will fail"]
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
        async def chat_stream(self, model, messages, tools, opts=None):
            raise error
            yield Delta(text="unused")  # pragma: no cover -- async generator marker

    service, _, _events = make_service(provider=FailingProvider([]))
    session = await acreate_session(harness_workspace)
    with structlog.testing.capture_logs() as logs:
        await service.start_run(
            session,
            "will fail",
            StartRunOptions(
                organization_id=harness_workspace.runner.organization_id,
                workspace_id=str(harness_workspace.id),
            ),
        )
        await finish_run(service, session.id)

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
        await service.spawn_background(probe())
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
    from apps.harness.agent_settings.service import ProviderConfigService
    from apps.harness.providers.models_catalog import ProviderModel
    from apps.harness.providers.openrouter import OpenRouterAdapter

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

    async def _scripted_stream(self, model, messages, tools, opts=None):
        yield Delta(text="hello", usage=Usage(1, 1, 2))

    monkeypatch.setattr(OpenRouterAdapter, "chat_stream", _scripted_stream)

    def _fake_list(self, organization_id, *, user_id, account_ids=None):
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
            StartRunOptions(
                organization_id=org_id,
                workspace_id=str(harness_workspace.id),
                user_id=harness_workspace.created_by_id,
            ),
        )
        await finish_run(service, session.id)
    except SynchronousOnlyOperation:
        pytest.fail("execute_run called Django ORM from an async context")
    finally:
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = next(m for m in stored if m.role == "assistant")
    assert assistant.finish == "stop"
    assert assistant.content == "hello"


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
    with pytest.raises(ValueError, match=r"^No model selected"):
        await service.start_run(
            session,
            "needs config",
            StartRunOptions(
                organization_id=harness_workspace.runner.organization_id,
                workspace_id=str(harness_workspace.id),
            ),
        )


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
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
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
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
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
