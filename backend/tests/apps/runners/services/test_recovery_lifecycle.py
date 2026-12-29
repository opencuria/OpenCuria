"""DB intent, atomic busy fences, terminal replay and worker recovery."""

import asyncio
import uuid
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.runners.domain.runner_presence import RESUMING_CAPABILITIES
from apps.runners.enums import TaskType
from apps.runners.models.images import ImageDefinition
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Task,
)
from apps.runners.repositories.deletion_progress import DeletionProgressRepository
from apps.runners.repositories.lifecycle import (
    NewTask,
    OperationRepository,
    TaskRepository,
)
from apps.runners.repositories.runners import RunnerRepository
from apps.runners.services.operation_results import apply_result
from apps.runners.services.recovery import RecoveryService
from common.exceptions import ConflictError

pytestmark = pytest.mark.django_db


def allocate(runner, workspace, kind=TaskType.STOP_WORKSPACE):
    return TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(), runner=runner, workspace=workspace, task_type=kind
        )
    )


def test_atomic_busy_conflict(runner, workspace):
    task = allocate(runner, workspace)
    with pytest.raises(ConflictError):
        allocate(runner, workspace, TaskType.RESUME_WORKSPACE)
    workspace.refresh_from_db()
    assert workspace.current_task_id == task.id
    assert Task.objects.filter(workspace=workspace).count() == 1
    assert LifecycleCommand.objects.filter(task=task).exists()


def test_callback_binding_replay_and_credentials_proof(service, runner, workspace):
    workspace.credentials_present = True
    workspace.save()
    task = allocate(runner, workspace)
    row = OperationRepository.prepare(
        str(task.id),
        "task:stop_workspace",
        {"task_id": str(task.id), "workspace_id": str(workspace.id)},
    )
    data = OperationRepository.envelope(
        row, {"task_id": str(task.id), "workspace_id": str(workspace.id)}
    )
    for mismatch in [
        {"attempt": 2},
        {"target": "wrong"},
        {"runner_id": "wrong"},
        {"workspace_id": str(uuid.uuid4())},
    ]:
        assert not apply_result(
            service, str(runner.id), "workspace:stopped", {**data, **mismatch}
        )
    assert not apply_result(service, str(runner.id), "workspace:created", data)
    assert apply_result(service, str(runner.id), "workspace:stopped", data)
    workspace.refresh_from_db()
    assert workspace.credentials_present is True  # stopped is not scrub proof
    assert workspace.current_task_id is None
    new = allocate(runner, workspace, TaskType.RESUME_WORKSPACE)
    assert apply_result(service, str(runner.id), "workspace:stopped", data)
    workspace.refresh_from_db()
    assert workspace.current_task_id == new.id


def test_unprepared_intent_and_lost_lease_bounded(runner, workspace):
    task = allocate(runner, workspace, TaskType.CREATE_WORKSPACE)
    LifecycleCommand.objects.filter(task=task).update(
        created_at=timezone.now() - timedelta(minutes=2)
    )
    OperationRepository.candidates(
        delivery_allowed=DeletionProgressRepository.delivery_allowed
    )
    task.refresh_from_db()
    workspace.refresh_from_db()
    assert task.status == "failed"
    assert "before delivery" in task.error
    assert workspace.current_task_id is None
    assert workspace.active_operation is None


def test_sanitized_outbox_and_offline_expiry(runner, workspace):
    task = allocate(runner, workspace)
    row = OperationRepository.prepare(
        str(task.id),
        "task:stop_workspace",
        {
            "task_id": str(task.id),
            "workspace_id": str(workspace.id),
            "env_vars": {"SECRET": "value"},
            "files": [{"content": "secret"}],
        },
    )
    assert "env_vars" not in row.payload
    assert "files" not in row.payload
    runner.status = "offline"
    runner.save()
    assert (
        OperationRepository.candidates(
            delivery_allowed=DeletionProgressRepository.delivery_allowed
        )
        == []
    )
    workspace.refresh_from_db()
    assert workspace.status == "running"
    LifecycleCommand.objects.filter(task=task).update(
        deadline_at=timezone.now() - timedelta(seconds=1)
    )
    OperationRepository.candidates(
        delivery_allowed=DeletionProgressRepository.delivery_allowed
    )
    task.refresh_from_db()
    assert task.status == "pending"  # unissued offline work remains queued


@pytest.mark.django_db(transaction=True)
async def test_work_outlives_an_outage_of_the_database(service, runner, settings):
    """No heartbeat of an hour reached the row: the runner is there all the same."""
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300
    runner.capabilities = sorted(RESUMING_CAPABILITIES)
    runner.process_epoch = "process-1"
    runner.last_heartbeat_at = timezone.now()
    await runner.asave()
    link = service.runner_links.link(runner)
    assert link.connected
    runner.last_heartbeat_at = timezone.now() - timedelta(hours=1)
    await runner.asave()

    await RecoveryService().tick(AsyncMock())

    await runner.arefresh_from_db()
    assert runner.status == "offline"
    link.observe(runner)
    waiting = asyncio.create_task(link.ready())
    await asyncio.sleep(0.1)
    assert not waiting.done()
    await sync_to_async(RunnerRepository.update_heartbeat)(runner)
    service.runner_links.refresh()
    await asyncio.wait_for(waiting, 5)
    assert link.connected


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_old_session_heartbeat_callback_fenced(runner):
    """Only the current session may report; an offline one only its health."""
    from apps.runners.models.runners import Runner
    from apps.runners.realtime.sio_server import _require_runner_id

    transport = AsyncMock()
    transport.get_session.return_value = {"runner_id": str(runner.id)}
    assert await _require_runner_id(transport, runner.sid, "operation:result") == str(
        runner.id
    )
    assert await _require_runner_id(transport, "old-sid", "runner:heartbeat") is None
    assert await _require_runner_id(transport, "old-sid", "operation:result") is None

    runner.status = "offline"
    await sync_to_async(runner.save)()
    assert await _require_runner_id(transport, runner.sid, "runner:heartbeat") == str(
        runner.id
    )
    assert await _require_runner_id(transport, runner.sid, "runner:inventory") is None

    stale = await Runner.objects.aget(pk=runner.pk)
    await sync_to_async(RunnerRepository.update_heartbeat)(stale)
    await sync_to_async(runner.refresh_from_db)()
    assert runner.status == "online"
    await Runner.objects.filter(pk=runner.pk).aupdate(
        sid="replacement-session", status="offline"
    )
    await sync_to_async(RunnerRepository.update_heartbeat)(stale)
    await sync_to_async(runner.refresh_from_db)()
    assert (runner.status, runner.sid) == ("offline", "replacement-session")


def test_fresh_execution_heartbeat_suppresses_duplicate_delivery(runner, workspace):
    runner.last_heartbeat_at = timezone.now()
    runner.save()
    task = allocate(runner, workspace)
    OperationRepository.prepare(
        str(task.id),
        "task:stop_workspace",
        {"task_id": str(task.id), "workspace_id": str(workspace.id)},
    )
    LifecycleCommand.objects.filter(task=task).update(
        heartbeat_at=timezone.now(), deliveries=12
    )
    assert (
        OperationRepository.candidates(
            delivery_allowed=DeletionProgressRepository.delivery_allowed
        )
        == []
    )
    task.refresh_from_db()
    assert task.status == "pending"
    LifecycleCommand.objects.filter(task=task).update(
        deadline_at=timezone.now() - timedelta(seconds=1)
    )
    OperationRepository.candidates(
        delivery_allowed=DeletionProgressRepository.delivery_allowed
    )
    task.refresh_from_db()
    assert task.status == "pending"  # a live operation may legitimately take hours
    LifecycleCommand.objects.filter(task=task).update(
        deadline_at=timezone.now() - timedelta(seconds=1),
        heartbeat_at=timezone.now() - timedelta(minutes=5),
    )
    OperationRepository.candidates(
        delivery_allowed=DeletionProgressRepository.delivery_allowed
    )
    task.refresh_from_db()
    assert task.status == "failed"


def test_late_journal_success_resolves_backend_deadline(service, runner, workspace):
    task = allocate(runner, workspace)
    row = OperationRepository.prepare(
        str(task.id),
        "task:stop_workspace",
        {"task_id": str(task.id), "workspace_id": str(workspace.id)},
    )
    OperationRepository.intervene(task, "Backend deadline; outcome unknown")
    data = OperationRepository.envelope(
        row,
        {
            "task_id": str(task.id),
            "workspace_id": str(workspace.id),
            "credentials_present": False,
        },
    )
    assert apply_result(service, str(runner.id), "workspace:stopped", data)
    workspace.refresh_from_db()
    task.refresh_from_db()
    assert task.status == "completed"
    assert workspace.current_task_id is None
    assert workspace.credentials_present is False


@pytest.mark.parametrize(
    ("initial", "acknowledged"),
    [(True, False), (False, True), (True, None), (False, None)],
)
def test_resume_envelope_applies_exact_credential_acknowledgement(
    service, runner, workspace, monkeypatch, initial, acknowledged
):
    """Completion and frontend state agree immediately, before any heartbeat."""
    workspace.credentials_present = initial
    workspace.status = "stopped"
    workspace.save()
    task = allocate(runner, workspace, TaskType.RESUME_WORKSPACE)
    row = OperationRepository.prepare(
        str(task.id),
        "task:resume_workspace",
        {"task_id": str(task.id), "workspace_id": str(workspace.id)},
    )
    data = OperationRepository.envelope(
        row,
        {
            "task_id": str(task.id),
            "workspace_id": str(workspace.id),
            "credentials_present": acknowledged,
        },
    )
    forwarded = []
    monkeypatch.setattr(
        service.frontend_bus,
        "forward_to_frontend",
        lambda *args, **_kwargs: forwarded.append(args),
    )
    for mismatch in [
        {"task_id": str(uuid.uuid4())},
        {"workspace_id": str(uuid.uuid4())},
        {"attempt": row.attempt + 1},
        {"runner_id": str(uuid.uuid4())},
    ]:
        assert not apply_result(
            service, str(runner.id), "workspace:resumed", {**data, **mismatch}
        )
        workspace.refresh_from_db()
        assert workspace.credentials_present is initial
        assert workspace.current_task_id == task.id
    assert not forwarded
    assert apply_result(service, str(runner.id), "workspace:resumed", data)
    workspace.refresh_from_db()
    task.refresh_from_db()
    expected = initial if acknowledged is None else acknowledged
    assert workspace.status == "running"
    assert workspace.credentials_present is expected
    assert workspace.current_task_id is None
    assert workspace.active_operation is None
    assert task.status == "completed"
    payload = next(
        args[1] for args in forwarded if args[0] == "workspace:status_changed"
    )
    assert payload["credentials_present"] is expected
    new = allocate(runner, workspace, TaskType.STOP_WORKSPACE)
    count = len(forwarded)
    # A late terminal replay is ACKable, but cannot rewrite state or the new fence.
    assert apply_result(
        service,
        str(runner.id),
        "workspace:resumed",
        {**data, "credentials_present": not expected},
    )
    workspace.refresh_from_db()
    assert workspace.credentials_present is expected
    assert workspace.current_task_id == new.id
    assert len(forwarded) == count


async def _queue_offline_intent(service, runner, workspace, user, kind):
    """Queue a build or removal while the runner is offline.

    Returns the task, and for builds the build job and its rendered input.
    """
    if kind != "build_image":
        task = await service.workspace_lifecycle.remove_workspace(workspace.id)
        return task, None, None
    definition = ImageDefinition.objects.create(
        organization=runner.organization,
        name="Offline recipe",
    )
    build = await service.image_lifecycle.trigger_build_job(
        image_definition=definition, runner=runner, created_by=user
    )
    rendered = dict(build.pending_generation.revision.rendered_input)
    # Recovery must use the queued revision, not subsequently edited input.
    definition.packages = ["curl"]
    definition.save(update_fields=["packages"])
    return build.build_task, build, rendered


def _delivered_result(payload, workspace, build, rendered):
    """Check the delivered intent and return the runner's matching result."""
    if build is None:
        assert payload["workspace_id"] == str(workspace.id)
        return "workspace:removed", {**payload, "result": "deleted"}
    image = build.pending_generation
    assert payload["image_instance_id"] == str(image.id)
    assert payload["image_path"] == image.runner_ref
    assert payload["init_script"] == rendered["init_script"]
    return "image:built", payload


def _assert_intent_applied(workspace, build) -> None:
    """The build published its generation, or the workspace was removed."""
    if build is None:
        workspace.refresh_from_db()
        assert workspace.status == "deleted"
        assert workspace.current_task_id is None
        return
    image = build.pending_generation
    build.refresh_from_db()
    image.refresh_from_db()
    assert build.current_generation_id == image.id
    assert build.pending_generation_id is None
    assert image.status == "ready"
    assert build.generations.count() == 1


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["build_image", "remove_workspace"])
async def test_worker_recovers_offline_intent_after_registration(
    service, sio_mock, runner, workspace, user, kind
):
    """Reconnect updates presence; the worker delivers the original durable intent."""
    runner.status, runner.sid = "offline", ""
    runner.save(update_fields=["status", "sid"])
    task, build, rendered = await _queue_offline_intent(
        service, runner, workspace, user, kind
    )
    command = LifecycleCommand.objects.get(task=task)
    assert command.event == f"task:{kind}"
    sio_mock.emit.assert_not_awaited()

    transport = AsyncMock()
    await RecoveryService().tick(transport)
    transport.emit.assert_not_awaited()
    service.runner_lifecycle.connect_runner(runner, sid="reconnected")
    sio_mock.emit.assert_not_awaited()

    await RecoveryService().tick(transport)
    transport.emit.assert_awaited_once()
    event, payload = transport.emit.await_args.args
    assert event == command.event
    assert transport.emit.await_args.kwargs == {"room": "reconnected"}
    assert payload["task_id"] == payload["operation_id"] == str(task.id)
    assert payload["attempt"] == command.attempt
    assert payload["target"] == command.target
    assert payload["runner_id"] == str(runner.id)
    result_event, result = _delivered_result(payload, workspace, build, rendered)
    await RecoveryService().tick(transport)
    transport.emit.assert_awaited_once()  # Delivery is leased, not reallocated.
    assert Task.objects.count() == LifecycleCommand.objects.count() == 1
    assert not apply_result(
        service,
        str(runner.id),
        result_event,
        {**result, "attempt": command.attempt + 1},
    )
    assert apply_result(service, str(runner.id), result_event, result)
    # Terminal replay is acknowledged without reallocating or rewriting state.
    assert apply_result(service, str(runner.id), result_event, result)
    task.refresh_from_db()
    assert task.status == "completed"
    _assert_intent_applied(workspace, build)
    await RecoveryService().tick(transport)
    transport.emit.assert_awaited_once()
