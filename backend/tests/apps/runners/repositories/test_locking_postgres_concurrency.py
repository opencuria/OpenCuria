"""Real independent PostgreSQL sessions, synchronized at the runner lock.

SQLite cannot establish row-lock semantics and intentionally skips this suite.
"""

import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from queue import Queue
from unittest.mock import AsyncMock

import pytest
from django.db import connection, connections, transaction
from django.utils import timezone

from apps.runners.domain.deletion import DeletionTarget
from apps.runners.domain.image_results import BuildResult
from apps.runners.enums import TaskType
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
    ImageInstance,
)
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Task,
    Workspace,
)
from apps.runners.repositories.deletion import DeletionRepository
from apps.runners.repositories.deletion_progress import DeletionProgressRepository
from apps.runners.repositories.image_generations import (
    ImageGenerationRepository as Generations,
)
from apps.runners.repositories.lifecycle import (
    NewTask,
    OperationRepository,
    TaskRepository,
)
from apps.runners.repositories.workspace_operations import WorkspaceOperationRepository
from apps.runners.repositories.workspaces import NewWorkspace, WorkspaceRepository
from apps.runners.services.composition import RunnerService
from apps.runners.services.operation_results import apply_result
from apps.runners.services.workspace_configuration import (
    WorkspaceChanges,
    WorkspaceConfigurationService,
    WorkspaceSelection,
)
from common.exceptions import ConflictError
from tests.apps.runners.factories import owner_of
from tests.apps.runners.support.workflows import (
    has_busy_agent,
    published_image,
    race,
    request_deletion,
    required,
)

pytestmark = pytest.mark.django_db(transaction=True)


def _admitted(action: Callable[[], object]) -> bool:
    """Run *action*; tell whether it was admitted rather than refused."""
    try:
        action()
    except ConflictError:
        return False
    return True


def test_selection_vs_retirement(runner, user):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL only")
    base = published_image(runner, user)

    def select():
        try:
            workspace, _ = WorkspaceConfigurationService().create(
                NewWorkspace(
                    workspace_id=uuid.uuid4(),
                    runner=runner,
                    organization_id=owner_of(runner).id,
                    name="Selected",
                    base_image_instance=base,
                    qemu_vcpus=runner.qemu_default_vcpus,
                    qemu_memory_mb=runner.qemu_default_memory_mb,
                    qemu_disk_size_gb=runner.qemu_default_disk_size_gb,
                    created_by=user,
                ),
                WorkspaceSelection(organization_id=runner.organization_id),
                task_id=uuid.uuid4(),
            )
        except ConflictError:
            return None
        return workspace.id

    selected, plan = race(runner, select, lambda: request_deletion(runner, user, base))
    base.refresh_from_db()
    assert base.status == "pending_deletion"
    assert isinstance(plan, dict)
    assert plan["id"]
    assert Workspace.objects.filter(base_image_instance=base).count() == (
        1 if selected else 0
    )
    assert not Task.objects.filter(type="delete_image").exists()


def test_duplicate_operation_claim(runner, workspace):
    runner.last_heartbeat_at = timezone.now()
    runner.save()
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    OperationRepository.prepare(
        str(task.id),
        "task:stop_workspace",
        {"task_id": str(task.id), "workspace_id": str(workspace.id)},
    )
    claim = partial(
        OperationRepository.candidates,
        delivery_allowed=DeletionProgressRepository.delivery_allowed,
    )
    results = race(runner, claim, claim)
    assert sorted(len(r) for r in results) == [0, 1]
    assert LifecycleCommand.objects.get(task=task).deliveries == 1


def test_duplicate_callbacks(runner, workspace):
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    row = OperationRepository.prepare(
        str(task.id),
        "task:stop_workspace",
        {"task_id": str(task.id), "workspace_id": str(workspace.id)},
    )
    data = OperationRepository.envelope(
        row, {"task_id": str(task.id), "workspace_id": str(workspace.id)}
    )

    def callback():
        return apply_result(
            RunnerService(sio_server=AsyncMock()),
            str(runner.id),
            "workspace:stopped",
            data,
        )

    assert race(runner, callback, callback) == [True, True]  # terminal replay ACK
    workspace.refresh_from_db()
    task.refresh_from_db()
    assert task.status == "completed"
    assert workspace.current_task_id is None
    assert workspace.status == "stopped"
    assert Task.objects.filter(workspace=workspace).count() == 1


def test_current_generation_promotion(runner, user):
    definition = ImageDefinition.objects.create(
        name="Concurrent builds", organization=runner.organization
    )

    def allocate():
        return Generations.request(
            definition=definition,
            runner=runner,
            created_by=user,
            rendered_input={"init_script": "#!/bin/bash\n"},
        )

    builds = race(runner, allocate, allocate)
    assert sorted(required(b[1].generation) for b in builds) == [1, 2]
    callbacks = [
        lambda b=b: Generations.finish(
            BuildResult(
                task_id=str(b[2].id),
                build_job_id=str(b[0].id),
                runner_id=str(runner.id),
                runner_ref=b[1].runner_ref,
            )
        )
        for b in builds
    ]
    assert race(runner, *callbacks) == [True, True]
    latest = max(builds, key=lambda b: required(b[1].generation))[1]
    job = ImageBuildJob.objects.get(pk=builds[0][0].id)
    assert job.current_generation_id == latest.id
    assert job.pending_generation_id is None
    assert ImageInstance.objects.filter(build_job=job, status="ready").count() == 2


def test_cancel_and_build_completion_reconcile_under_runner_lock(runner, user):

    definition = ImageDefinition.objects.create(
        name="Cancel concurrent build", organization=runner.organization
    )
    job, image, task = Generations.request(
        definition=definition, runner=runner, created_by=user, rendered_input={}
    )
    plan = DeletionRepository.request(
        DeletionTarget(runner.organization_id, "assignment", job.id), user
    )
    results = race(
        runner,
        lambda: DeletionRepository.cancel(runner.organization_id, plan["id"]),
        lambda: Generations.finish(
            BuildResult(
                task_id=task.id,
                build_job_id=job.id,
                runner_id=runner.id,
                runner_ref=image.runner_ref,
            )
        ),
    )
    cancelled, finished = results
    assert isinstance(cancelled, dict)
    assert cancelled["phase"] == "cancelled"
    assert finished is True
    job.refresh_from_db()
    image.refresh_from_db()
    assert job.status == "active"
    assert image.status == "ready"
    assert job.current_generation_id == image.id
    assert job.pending_generation_id is None


@pytest.mark.parametrize("launch", ["manual", "scheduled", "child"])
def test_capture_allocation_vs_harness_admission(runner, workspace, launch):
    """Capture and every harness admission contend on real PostgreSQL locks."""
    from apps.harness.models.sessions import HarnessSession
    from apps.harness.services import HarnessService
    from apps.runners.models.workspaces import CaptureRequest
    from apps.runners.services.capture import CaptureService as Capture

    if connection.vendor != "postgresql":
        pytest.skip("requires real PostgreSQL row locks")
    parent = None
    if launch == "child":
        parent = HarnessSession.objects.create(
            workspace=workspace, organization_id=runner.organization_id, status="idle"
        )
    session = HarnessSession.objects.create(
        workspace=workspace,
        organization_id=runner.organization_id,
        parent=parent,
        status="idle",
    )

    def allocate():
        return _admitted(
            partial(
                Capture.allocate,
                workspace.id,
                "Concurrent capture",
                has_busy_agent=has_busy_agent,
            )
        )

    def admit():
        try:
            return HarnessService().reserve_run(
                session, scheduled=launch == "scheduled"
            )
        except ConflictError:
            return False

    captured, admitted = race(runner, allocate, admit)
    assert captured != admitted  # Exactly one winner, not merely at most one.
    session.refresh_from_db()
    workspace.refresh_from_db()
    assert (session.status == "busy") == admitted
    assert CaptureRequest.objects.filter(workspace=workspace).count() == int(captured)
    assert Task.objects.filter(workspace=workspace).count() == int(captured)
    assert ImageInstance.objects.filter(origin_workspace=workspace).count() == int(
        captured
    )
    assert LifecycleCommand.objects.filter(task__workspace=workspace).count() == int(
        captured
    )
    assert (workspace.active_operation == "capturing_image") == captured
    assert (workspace.current_task_id is not None) == captured
    assert not (
        HarnessSession.objects.filter(workspace=workspace, status="busy").exists()
        and WorkspaceOperationRepository.capture_active(workspace.id)
    )


@pytest.mark.parametrize("selection", ["name", "credentials", "plugins"])
def test_stale_configuration_vs_inter_child_capture(
    runner, workspace, user, monkeypatch, selection
):
    """A stale preflight cannot overwrite the durable inter-child parent hold."""
    from unittest.mock import Mock

    from apps.runners.models.workspaces import CaptureRequest
    from apps.runners.services.capture import CaptureService as Capture
    from tests.apps.runners.support.workflows import result

    if connection.vendor != "postgresql":
        pytest.skip("requires real PostgreSQL row locks")
    configuration = WorkspaceConfigurationService()
    stale = configuration.workspaces.get_by_id(workspace.id)
    assert stale is not None
    real_get = configuration.workspaces.get_by_id
    _, stop = Capture.allocate(
        workspace.id, "Inter-child capture", has_busy_agent=has_busy_agent
    )
    service = RunnerService(sio_server=AsyncMock())
    assert result(service, runner, stop, "workspace:stopped", credentials_present=False)
    workspace.refresh_from_db()
    assert workspace.current_task_id is None
    assert workspace.active_operation == "capturing_image"
    request = CaptureRequest.objects.get(workspace=workspace)

    # Only the unlocked preflight is stale; authoritative reads and both
    # contenders' locks are the real production PostgreSQL implementation.
    def stale_preflight(workspace_id, **kwargs):
        return real_get(workspace_id, **kwargs) if kwargs.get("lock") else stale

    monkeypatch.setattr(configuration.workspaces, "get_by_id", stale_preflight)
    resolve = Mock(side_effect=AssertionError("capture must reject selections"))
    monkeypatch.setattr(configuration, "_resolve_final_credentials", resolve)
    changes = {
        "name": WorkspaceChanges(name="Forbidden change"),
        "credentials": WorkspaceChanges(credentials=[]),
        "plugins": WorkspaceChanges(plugin_ids=[]),
    }[selection]

    def update():
        with pytest.raises(ConflictError, match="lifecycle outcome unresolved"):
            configuration.update(
                workspace.id,
                changes,
                user=user,
                organization_id=runner.organization_id,
            )
        return "rejected"

    assert race(runner, update, lambda: Capture.advance(request.id)) == [
        "rejected",
        None,
    ]
    resolve.assert_not_called()
    workspace.refresh_from_db()
    request.refresh_from_db()
    assert workspace.name == stale.name
    assert list(workspace.credentials.all()) == []
    assert request.phase == "capture"
    assert request.child_id != stop.id
    assert workspace.current_task_id == request.child_id
    assert workspace.active_operation == "capturing_image"
    assert Task.objects.filter(workspace=workspace).count() == 2


@pytest.mark.parametrize("progress", ["callback", "tick", "advance"])
@pytest.mark.parametrize("failed", [False, True])
def test_duplicate_capture_completion_finishes_parent_once(
    runner, stopped_workspace, progress, failed
):
    """Queued advances and duplicate ACKs finish or hand off exactly once."""
    from apps.runners.models.workspaces import (
        CaptureRequest,
        WorkspaceRecreateRequest,
    )
    from apps.runners.services.capture import CaptureService as Capture
    from tests.apps.runners.support.workflows import result

    if connection.vendor != "postgresql":
        pytest.skip("requires real PostgreSQL row locks")
    workspace = stopped_workspace
    _, child = Capture.allocate(
        workspace.id, "Concurrent completion", has_busy_agent=has_busy_agent
    )
    request = CaptureRequest.objects.get(workspace=workspace)
    service = RunnerService(sio_server=AsyncMock())
    event = "image_instance:failed" if failed else "image_instance:created"
    extra = (
        {"error": "safe refusal"}
        if failed
        else {
            "image_ref": "/concurrent.qcow2",
            "name": "Concurrent completion",
            "size_bytes": 123,
        }
    )
    assert result(service, runner, child, event, **extra)
    workspace.refresh_from_db()
    assert workspace.current_task_id is None
    assert workspace.active_operation == "capturing_image"

    def finish():
        if progress == "callback":
            assert result(service, runner, child, event, **extra)  # Replay ACK.
        if progress == "tick":
            return Capture.tick()
        terminal = Capture.advance(request.id)
        return [terminal] if terminal else []

    outcomes = race(runner, finish, finish)
    notifications = [item for outcome in outcomes for item in outcome]
    request.refresh_from_db()
    workspace.refresh_from_db()
    child.refresh_from_db()
    expected = "failed" if failed else "completed"
    assert request.phase == expected
    assert child.status == expected
    assert workspace.status == "stopped"
    if failed:
        assert notifications == [
            {
                "workspace_id": str(workspace.id),
                "phase": expected,
                "diagnostic": request.diagnostic,
            }
        ]
        assert workspace.active_operation is None
        assert workspace.current_task_id is None
        assert not WorkspaceRecreateRequest.objects.filter(workspace=workspace).exists()
    else:
        assert notifications == []
        replacement = WorkspaceRecreateRequest.objects.get(workspace=workspace)
        assert replacement.phase == "remove"
        assert not replacement.final_running
        assert workspace.active_operation == "capturing_image"
        assert workspace.current_task_id == replacement.child_id
        assert workspace.pending_base_image_instance_id == request.image_id
    count = 1 if failed else 2
    assert Task.objects.filter(workspace=workspace).count() == count
    assert LifecycleCommand.objects.filter(task__workspace=workspace).count() == count
    assert Capture.advance(request.id) is None
    assert Capture.tick() == []


def test_credential_injection_admission_vs_capture(runner, workspace):
    """Credential synchronization and capture admit exactly one lock winner."""
    from apps.runners.models.workspaces import CaptureRequest
    from apps.runners.services.capture import CaptureService as Capture

    if connection.vendor != "postgresql":
        pytest.skip("requires real PostgreSQL row locks")
    injection_id = uuid.uuid4()

    def inject():
        return _admitted(
            partial(
                TaskRepository.create,
                NewTask(
                    task_id=injection_id,
                    runner=runner,
                    workspace=workspace,
                    task_type=TaskType.INJECT_CREDENTIALS,
                ),
            )
        )

    def capture():
        return _admitted(
            partial(
                Capture.allocate,
                workspace.id,
                "Admission race",
                has_busy_agent=has_busy_agent,
            )
        )

    injected, captured = race(runner, inject, capture)
    assert injected != captured
    assert Task.objects.filter(pk=injection_id).exists() == injected
    assert CaptureRequest.objects.filter(workspace=workspace).count() == int(captured)
    assert ImageInstance.objects.filter(origin_workspace=workspace).count() == int(
        captured
    )
    assert Task.objects.filter(workspace=workspace).count() == 1
    workspace.refresh_from_db()
    assert (workspace.active_operation == "capturing_image") == captured
    if injected:
        task = Task.objects.get(pk=injection_id)
        for status in ["pending", "in_progress"]:
            task.refresh_from_db()
            assert task.status == status
            with pytest.raises(
                ConflictError, match="unresolved capture/lifecycle operation"
            ):
                Capture.allocate(
                    workspace.id,
                    "Must wait for injection",
                    has_busy_agent=has_busy_agent,
                )
            assert not WorkspaceOperationRepository.capture_active(workspace.id)
            assert not ImageInstance.objects.filter(origin_workspace=workspace).exists()
            if status == "pending":
                TaskRepository.mark_in_progress(task)
        TaskRepository.complete(task)
        task.refresh_from_db()
        assert task.status == "completed"
        Capture.allocate(
            workspace.id, "After terminal injection", has_busy_agent=has_busy_agent
        )
        assert WorkspaceOperationRepository.capture_active(workspace.id)
    else:
        assert not inject()
        assert not Task.objects.filter(
            workspace=workspace, type="inject_credentials"
        ).exists()
        assert WorkspaceOperationRepository.capture_active(workspace.id)


def test_heartbeat_cas_rechecks_after_waiting_for_newer_workspace_commit(
    runner, workspace
):
    """A blocked observation must recheck state after the lifecycle writer wins."""
    from threading import Event

    if connection.vendor != "postgresql":
        pytest.skip("requires PostgreSQL UPDATE predicate recheck")
    stale = WorkspaceRepository.get_by_id(workspace.id)
    assert stale is not None
    pids = Queue()

    def heartbeat():
        connections.close_all()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            return WorkspaceRepository.reconcile_heartbeat_status(
                stale, "stopped", runner_sid=runner.sid
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Workspace.objects.select_for_update().get(pk=workspace.id)
            future = pool.submit(heartbeat)
            pid = pids.get(timeout=5)
            deadline = time.monotonic() + 5
            while True:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                        [pid],
                    )
                    if cursor.fetchone()[0] == "Lock":
                        break
                assert time.monotonic() < deadline
                Event().wait(0.01)
            Workspace.objects.filter(pk=workspace.id).update(
                status="deleted", updated_at=timezone.now()
            )
        assert future.result(timeout=10) is False
    workspace.refresh_from_db()
    assert workspace.status == "deleted"
