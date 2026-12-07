"""Scheduled runs: admission against manual chats, workspace lifecycle and failures."""

import asyncio
import uuid

import pytest

from apps.harness.models.sessions import HarnessSessionStatus
from apps.harness.providers.base import (
    Delta,
    Usage,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.events import FRONTEND_EVENT_STATUS
from apps.harness.services import HarnessService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation
from tests.apps.harness.support.fakes import FakeProvider
from tests.apps.harness.support.helpers import (
    acreate_session,
    finish_run,
    make_service,
)

pytestmark = pytest.mark.django_db(transaction=True)


def test_scheduled_run_admission_rejects_active_workspace_lifecycle_operation(
    harness_workspace,
):
    workspace = harness_workspace
    session = HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.runner.organization_id,
    )
    workspace.active_operation = WorkspaceOperation.STOPPING
    workspace.save(update_fields=["active_operation"])

    reserved = HarnessService().reserve_run(session, scheduled=True)
    assert not reserved
    session.refresh_from_db()
    assert session.status == HarnessSessionStatus.IDLE


def test_scheduled_run_admission_accepts_idle_running_workspace(harness_workspace):
    workspace = harness_workspace
    session = HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.runner.organization_id,
    )

    assert HarnessService().reserve_run(session, scheduled=True)
    session.refresh_from_db()
    assert session.status == HarnessSessionStatus.BUSY


async def test_manual_chat_can_start_while_scheduled_run_is_active(
    harness_workspace, monkeypatch
) -> None:
    """Scheduled admission gates launches, not later manual conversations."""
    scheduled_gate = asyncio.Event()
    manual_gate = asyncio.Event()
    scheduled_started = asyncio.Event()
    manual_started = asyncio.Event()

    class SlowProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            prompt = messages[-1].content
            if prompt == "scheduled run":
                scheduled_started.set()
                await scheduled_gate.wait()
            else:
                manual_started.set()
                await manual_gate.wait()
            yield Delta(text="finished", usage=Usage(1, 1, 2))

    reservations: list[tuple[uuid.UUID, bool]] = []
    original_reserve = HarnessSessionRepository.reserve_run

    def record_reservation(session_id: uuid.UUID, *, scheduled: bool = False) -> bool:
        reservations.append((session_id, scheduled))
        return original_reserve(session_id, scheduled=scheduled)

    monkeypatch.setattr(HarnessSessionRepository, "reserve_run", record_reservation)
    service, _, _ = make_service(provider=SlowProvider([]))
    scheduled_session = await acreate_session(harness_workspace)
    manual_session = await acreate_session(harness_workspace)

    await service.start_run(
        scheduled_session,
        "scheduled run",
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
        scheduled=True,
    )
    await asyncio.wait_for(scheduled_started.wait(), timeout=2)

    await service.start_run(
        manual_session,
        "manual chat",
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
    )
    await asyncio.wait_for(manual_started.wait(), timeout=2)
    assert service.is_running(scheduled_session.id)
    assert service.is_running(manual_session.id)
    assert reservations == [
        (scheduled_session.id, True),
        (manual_session.id, False),
    ]

    # Both turns are concurrently active above. Finish deterministically to
    # avoid unrelated simultaneous-write locks in SQLite's shared-memory DB.
    scheduled_background = service.run_registry.get_task(str(scheduled_session.id))
    manual_background = service.run_registry.get_task(str(manual_session.id))
    assert scheduled_background is not None
    assert manual_background is not None
    scheduled_gate.set()
    await scheduled_background
    manual_gate.set()
    await manual_background


async def test_scheduled_run_rejected_after_manual_root_reservation(
    harness_workspace,
) -> None:
    """A user start admitted first makes a competing schedule skip cleanly."""
    gate = asyncio.Event()
    started = asyncio.Event()

    class SlowProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            started.set()
            await gate.wait()
            yield Delta(text="manual", usage=Usage(1, 1, 2))

    service, _, _ = make_service(provider=SlowProvider([]))
    manual_session = await acreate_session(harness_workspace)
    scheduled_session = await acreate_session(harness_workspace)

    await service.start_run(
        manual_session,
        "manual first",
        organization_id=harness_workspace.runner.organization_id,
        workspace_id=str(harness_workspace.id),
    )
    await asyncio.wait_for(started.wait(), timeout=2)

    with pytest.raises(ConflictError, match="already active in this workspace"):
        await service.start_run(
            scheduled_session,
            "scheduled second",
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
            scheduled=True,
        )
    assert HarnessMessageRepository.list_for_session(scheduled_session.id) == []

    gate.set()
    await finish_run(service, manual_session.id)


async def test_scheduled_admission_error_returns_session_to_idle(
    harness_workspace, monkeypatch
) -> None:
    """Failures before spawning complete the shell and release the reservation."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace)

    async def fail_history(*args, **kwargs):
        raise RuntimeError("history unavailable")

    monkeypatch.setattr(service.history, "build", fail_history)
    with pytest.raises(RuntimeError, match="history unavailable"):
        await service.start_run(
            session,
            "scheduled failure",
            organization_id=harness_workspace.runner.organization_id,
            workspace_id=str(harness_workspace.id),
            scheduled=True,
        )

    session.refresh_from_db()
    messages = HarnessMessageRepository.list_for_session(session.id)
    assert session.status == "idle"
    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[-1].finish == "error"
    assert "Run admission failed" in messages[-1].error


def _require_plugin_credential(workspace, credential_type: str) -> None:
    """Activate a plugin whose MCP server needs a credential the workspace lacks."""
    from apps.credentials.models import CredentialService
    from apps.plugins.models import (
        OrgPluginActivation,
        Plugin,
        PluginCredentialRequirement,
        PluginMcpServer,
        WorkspacePluginActivation,
    )

    oauth = credential_type == "mcp_oauth"
    credential_service = CredentialService.objects.create(
        organization=workspace.runner.organization,
        name="Required account",
        slug=f"required-{uuid.uuid4().hex}",
        credential_type=credential_type,
        env_var_name="" if oauth else "PLUGIN_TOKEN",
        oauth_server_url="https://mcp.example.com/mcp" if oauth else "",
    )
    plugin = Plugin.objects.create(
        organization=workspace.runner.organization,
        name="Required plugin",
        slug="required-plugin",
    )
    PluginCredentialRequirement.objects.create(
        plugin=plugin, key="account", credential_service=credential_service
    )
    PluginMcpServer.objects.create(
        plugin=plugin,
        name="Tools",
        slug="tools",
        transport="streamable_http" if oauth else "stdio",
        url="https://mcp.example.com/mcp" if oauth else "",
        command="" if oauth else "tools",
        env={} if oauth else {"TOKEN": "{{credential.account}}"},
        auth_type="oauth" if oauth else "none",
        oauth_requirement_key="account" if oauth else "",
    )
    OrgPluginActivation.objects.create(
        organization=workspace.runner.organization, plugin=plugin
    )
    WorkspacePluginActivation.objects.create(workspace=workspace, plugin=plugin)


@pytest.mark.parametrize("credential_type", ["mcp_oauth", "env"])
async def test_scheduled_plugin_credential_failure_finishes_run(
    harness_workspace, credential_type, monkeypatch
) -> None:
    """Live requirements fail closed and release the scheduled run ledger."""
    from datetime import time, timedelta

    from django.utils import timezone

    from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
    from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
    from apps.scheduled_tasks.services.launcher import (
        RunConfiguration,
        ScheduledRunLauncher,
    )

    org = harness_workspace.runner.organization
    task = ScheduledTask.objects.create(
        organization=org,
        owner=harness_workspace.created_by,
        workspace=harness_workspace,
        name="Credential failure",
        prompt="Check workspace",
        model="fake-model",
        local_time=time(9),
        timezone_name="UTC",
        next_run_at=timezone.now() + timedelta(days=1),
    )
    ledger = ScheduledTaskRepository.create_manual_run(task, timezone.now())
    # Change the live workspace after the occurrence snapshot was captured.
    _require_plugin_credential(harness_workspace, credential_type)
    provider_calls = []

    def forbidden_provider(_organization_id):
        provider_calls.append("called")
        raise AssertionError("Plugin validation must precede provider construction")

    service, _, events = make_service()
    service.provider_factory = forbidden_provider
    monkeypatch.setattr(
        service.metadata, "generate_title", lambda **kw: asyncio.sleep(0)
    )
    scheduler = ScheduledRunLauncher(harness=service)
    configuration = RunConfiguration.of(task, ledger.configuration_snapshot)
    run = await scheduler._create_and_start_run(configuration, ledger, service)
    session, assistant = run.session, run.assistant_message
    assert session is not None
    assert assistant is not None
    background = service.run_registry.get_task(str(session.id))
    if background is not None:
        await background
    await scheduler.reconcile_runs()

    run.refresh_from_db()
    session.refresh_from_db()
    assistant.refresh_from_db()
    assert run.status == ScheduledTaskRun.Status.ERROR
    assert assistant.finish == "error"
    assert assistant.completed_at is not None
    assert "required" in run.error.lower()
    assert session.status == "idle"
    assert not service.is_running(session.id)
    assert service.run_registry.get(str(session.id)) is None
    assert provider_calls == []
    statuses = [e for e in events if e["event"] == FRONTEND_EVENT_STATUS]
    assert statuses[-1]["status"] == "idle"
