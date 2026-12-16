"""Capacity is reserved by transactions, including during delayed VM results."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Barrier

import pytest
from django.db import connections

from apps.runners.enums import TaskType
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
    Workspace,
)
from apps.runners.repositories.capacity import WorkspaceCapacityRepository
from apps.runners.repositories.lifecycle import (
    NewTask,
    OperationRepository,
    TaskRepository,
)
from apps.runners.repositories.workspaces import NewWorkspace
from apps.runners.services.capture import CaptureService
from apps.runners.services.recreate import RecreateService
from apps.runners.services.workspace_capacity import WorkspaceCapacityService
from apps.runners.services.workspace_configuration import (
    WorkspaceChanges,
    WorkspaceConfigurationService,
    WorkspaceSelection,
)
from common.exceptions import ConflictError
from tests.apps.runners.factories import create_image, create_workspace, owner_of
from tests.apps.runners.support.workflows import has_busy_agent

pytestmark = pytest.mark.django_db(transaction=True)


def create(runner, user, **resources):
    workspace_id = uuid.uuid4()
    defaults = {
        f"qemu_{name}": getattr(runner, f"qemu_default_{name}")
        for name in ("vcpus", "memory_mb", "disk_size_gb")
    }
    return WorkspaceConfigurationService().create(
        NewWorkspace(
            workspace_id=workspace_id,
            runner=runner,
            organization_id=owner_of(runner).id,
            name="Capacity admission",
            created_by=user,
            base_image_instance=create_image(runner, user),
            **{**defaults, **resources},
        ),
        WorkspaceSelection(
            organization_id=runner.organization_id, credentials=[], plugin_ids=[]
        ),
        task_id=uuid.uuid4(),
        operation_payload={"workspace_id": str(workspace_id)},
    )


def limit_to_one(runner, *dimensions: str) -> None:
    """Allow exactly one default-sized active workspace in ``dimensions``."""
    for name in dimensions or ("vcpus", "memory_mb", "disk_size_gb"):
        default = getattr(runner, f"qemu_default_{name}")
        setattr(runner, f"qemu_max_active_{name}", default)
    runner.save()


def race(left, right):
    """Use independent real DB transactions on SQLite and PostgreSQL."""
    barrier = Barrier(2)

    def attempt(action):
        connections.close_all()
        try:
            barrier.wait(timeout=10)
            try:
                action()
            except ConflictError:
                return False
            return True
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt, action) for action in (left, right)]
        return [future.result(timeout=30) for future in futures]


@pytest.mark.parametrize("dimension", ["vcpus", "memory_mb", "disk_size_gb"])
@pytest.mark.parametrize("operation", ["create", "resume", "update", "mixed"])
def test_parallel_admission_reserves_capacity(runner, user, dimension, operation):
    """Only one contender can consume the final available resource slot."""
    default = getattr(runner, f"qemu_default_{dimension}")
    setattr(runner, f"qemu_max_active_{dimension}", default)
    runner.save()
    before = 0
    if operation == "create":
        actions = [lambda: create(runner, user)] * 2
    elif operation in {"resume", "mixed"}:
        stopped = [
            create_workspace(runner=runner, created_by=user, status="stopped")
            for _ in range(2 if operation == "resume" else 1)
        ]
        before = len(stopped)
        actions: list[Callable[[], object]] = [
            partial(WorkspaceCapacityService.resume, ws.id, uuid.uuid4())
            for ws in stopped
        ]
        if operation == "mixed":
            actions.append(lambda: create(runner, user))
    else:
        setattr(runner, f"qemu_max_active_{dimension}", default * 3)
        runner.save()
        running = [
            create_workspace(runner=runner, created_by=user, status="running")
            for _ in range(2)
        ]
        before = 2
        values = [
            runner.qemu_default_vcpus,
            runner.qemu_default_memory_mb,
            runner.qemu_default_disk_size_gb,
        ]
        values[["vcpus", "memory_mb", "disk_size_gb"].index(dimension)] *= 2
        actions = [
            lambda ws=ws: WorkspaceConfigurationService().update(
                ws.id,
                WorkspaceChanges(qemu_values=(values[0], values[1], values[2])),
                user=user,
                organization_id=runner.organization_id,
            )
            for ws in running
        ]

    # Both stopped disks already exceed a subsequently lowered allocated-disk
    # limit. Neither resume can create a valid reservation until disk is freed.
    overallocated = operation == "resume" and dimension == "disk_size_gb"
    assert sorted(race(*actions)) == (
        [False, False] if overallocated else [False, True]
    )
    assert Task.objects.filter(status="pending").count() == (0 if overallocated else 1)
    assert len(WorkspaceCapacityRepository.list_reserved_qemu_by_runner(runner.id)) == (
        0 if overallocated else (2 if operation == "update" else 1)
    )
    assert (
        Workspace.objects.count()
        == before + Workspace.objects.filter(status="creating").count()
    )


def test_unknown_create_outcome_keeps_capacity_until_resolved(runner, user):
    limit_to_one(runner, "vcpus")
    workspace, task = create(runner, user)
    OperationRepository.intervene(task, "Runner vanished; intervention required")
    workspace.refresh_from_db()
    assert workspace.status == "failed"
    assert workspace.current_task_id == task.id
    with pytest.raises(ConflictError, match="vCPU limit exceeded"):
        create(runner, user)
    assert Workspace.objects.count() == 1

    from apps.runners.services.composition import RunnerService
    from apps.runners.services.disposition import DispositionService
    from tests.apps.runners.support.workflows import evidence

    assert DispositionService.recover_inspection(
        RunnerService(),
        str(runner.id),
        runner.sid,
        evidence(LifecycleCommand.objects.get(task=task), "absent"),
    )
    create(runner, user)
    assert Workspace.objects.count() == 2


def test_capture_keeps_capacity_between_child_tasks(runner, workspace):
    limit_to_one(runner, "vcpus")
    _, child = CaptureService.allocate(
        workspace.id, "Capture reservation", has_busy_agent=has_busy_agent
    )
    workspace.status = "stopped"
    workspace.save(update_fields=["status"])
    TaskRepository.complete(child)
    workspace.refresh_from_db()
    assert workspace.current_task_id is None
    assert CaptureRequest.objects.get(workspace=workspace).phase == "stop"
    with pytest.raises(ConflictError, match="vCPU limit exceeded"):
        create(runner, workspace.created_by)


@pytest.mark.parametrize("workflow", ["capture", "recreate"])
def test_stopped_workflow_checks_capacity_before_any_destructive_child(
    runner, workspace, stopped_workspace, user, workflow
):
    limit_to_one(runner, "vcpus")
    base = create_image(runner, user)
    stopped_workspace.base_image_instance = base
    stopped_workspace.save()
    attempt = (
        partial(CaptureService.allocate, stopped_workspace.id, "No capacity")
        if workflow == "capture"
        else partial(RecreateService.allocate, stopped_workspace.id, base.id)
    )
    with pytest.raises(ConflictError, match="vCPU limit exceeded"):
        attempt(has_busy_agent=has_busy_agent)
    assert not Task.objects.exists()
    assert not CaptureRequest.objects.exists()
    stopped_workspace.refresh_from_db()
    assert stopped_workspace.pending_base_image_instance_id is None
    assert stopped_workspace.current_task_id is None
    assert stopped_workspace.status == "stopped"


@pytest.mark.parametrize("outcome", ["pending", "failed", "intervention", "completed"])
def test_downsize_releases_capacity_only_after_successful_confirmation(
    runner, workspace, user, outcome
):
    """Saving a smaller desired configuration does not shrink a delayed VM."""
    runner.qemu_max_active_vcpus = 4
    runner.save()
    workspace.qemu_vcpus = 4
    workspace.save()
    _, task = WorkspaceConfigurationService().update(
        workspace.id,
        WorkspaceChanges(
            qemu_values=(
                2,
                runner.qemu_default_memory_mb,
                runner.qemu_default_disk_size_gb,
            )
        ),
        user=user,
        organization_id=runner.organization_id,
    )
    assert task is not None
    command = LifecycleCommand.objects.get(task=task)
    previous = command.payload["_previous_qemu_resources"]
    assert isinstance(previous, dict)
    assert previous["vcpus"] == 4
    # Backend bookkeeping (previous sizes, observations) never reaches runners.
    delivered = OperationRepository.delivery_payload(command)
    assert not any(key.startswith("_") for key in delivered)
    if outcome == "failed":
        TaskRepository.fail(task, "Guest update failed before resizing")
    elif outcome == "intervention":
        OperationRepository.intervene(task, "Runner vanished; intervention required")
    elif outcome == "completed":
        TaskRepository.complete(task)
    if outcome == "completed":
        create(runner, user, qemu_vcpus=2)
        assert Workspace.objects.count() == 2
    else:
        with pytest.raises(ConflictError, match="vCPU limit exceeded"):
            create(runner, user, qemu_vcpus=2)
        assert Workspace.objects.count() == 1


def test_second_update_preserves_previous_failed_resource_floor(
    runner, workspace, user
):
    runner.qemu_max_active_vcpus = 8
    runner.save()
    workspace.qemu_vcpus = 8
    workspace.save()
    service = WorkspaceConfigurationService()
    for desired in [4, 2]:
        _, task = service.update(
            workspace.id,
            WorkspaceChanges(qemu_values=(desired, 4096, 50)),
            user=user,
            organization_id=runner.organization_id,
        )
        assert task is not None
        command = LifecycleCommand.objects.get(task=task)
        previous = command.payload["_previous_qemu_resources"]
        assert isinstance(previous, dict)
        assert previous["vcpus"] == 8
        TaskRepository.fail(task, "Update failed")
    with pytest.raises(ConflictError, match="vCPU limit exceeded"):
        create(runner, user, qemu_vcpus=1)


@pytest.mark.parametrize("dimension", ["vcpus", "memory_mb", "disk_size_gb"])
def test_create_uses_current_runner_resource_limits_under_lock(runner, user, dimension):
    maximum = getattr(runner, f"qemu_max_{dimension}")
    stale = type(runner).objects.get(pk=runner.id)
    setattr(runner, f"qemu_max_{dimension}", maximum - 1)
    runner.save()
    with pytest.raises(ConflictError, match="value must be between"):
        create(stale, user, **{f"qemu_{dimension}": maximum})
    assert not Workspace.objects.exists()
    assert not Task.objects.exists()


@pytest.mark.parametrize("observed", ["running", "stopped", "unknown", "absent"])
@pytest.mark.parametrize("dimension", ["vcpus", "memory_mb", "disk_size_gb"])
def test_failed_guest_resource_reservation(runner, user, observed, dimension):
    """Workflow failure does not imply that its preserved VM bytes disappeared."""
    from apps.runners.services.composition import RunnerService
    from apps.runners.services.disposition import DispositionService
    from tests.apps.runners.support.workflows import evidence

    workspace, task = create(runner, user)
    command = LifecycleCommand.objects.get(task=task)
    assert DispositionService.recover_inspection(
        RunnerService(),
        str(runner.id),
        runner.sid,
        evidence(command, observed),
    )
    workspace.refresh_from_db()
    assert workspace.status == "failed"
    assert workspace.current_task_id is None
    limit_to_one(runner, dimension)
    reserved = observed in {"running", "unknown"} or (
        observed == "stopped" and dimension == "disk_size_gb"
    )
    if not reserved:
        create(runner, user)
        return
    label = {"vcpus": "vCPU", "memory_mb": "RAM", "disk_size_gb": "disk"}[dimension]
    expected = f"{label} limit exceeded"
    with pytest.raises(ConflictError, match=expected):
        create(runner, user)
    assert Workspace.objects.count() == 1


def test_stopped_workspace_retains_disk_capacity(runner, stopped_workspace, user):
    runner.qemu_max_active_disk_size_gb = runner.qemu_default_disk_size_gb
    runner.save()
    with pytest.raises(ConflictError, match="disk limit exceeded"):
        create(runner, user)
    runner.qemu_max_active_disk_size_gb = None
    runner.qemu_max_active_vcpus = runner.qemu_default_vcpus
    runner.qemu_max_active_memory_mb = runner.qemu_default_memory_mb
    runner.save()
    create(runner, user)


@pytest.mark.parametrize("deleted", [False, True])
def test_unissued_failure_or_deletion_releases_all_capacity(runner, user, deleted):
    workspace, task = create(runner, user)
    OperationRepository.fail_unissued(task, "Local payload preparation failed")
    if deleted:
        LifecycleCommand.objects.filter(task=task).update(
            payload={"_observed_workspace_status": "running"}
        )
        Workspace.objects.filter(pk=workspace.id).update(status="deleted")
    limit_to_one(runner)

    create(runner, user)

    workspace.refresh_from_db()
    assert workspace.current_task_id is None


def test_delete_failed_retains_resource_capacity(runner, workspace, user):
    Workspace.objects.filter(pk=workspace.id).update(status="delete_failed")
    limit_to_one(runner, "vcpus")
    with pytest.raises(ConflictError, match="vCPU limit exceeded"):
        create(runner, user)


def test_new_attempt_does_not_inherit_absence_proof(runner, workspace, user):
    first = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    OperationRepository.fail_unissued(first, "Never delivered")
    second = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.RESUME_WORKSPACE,
        )
    )
    TaskRepository.fail(second, "Known attempt failed without runtime observation")
    Workspace.objects.filter(pk=workspace.id).update(status="failed")
    limit_to_one(runner, "vcpus")
    with pytest.raises(ConflictError, match="vCPU limit exceeded"):
        create(runner, user)


@pytest.mark.parametrize(
    ("kind", "event", "details", "expected"),
    [
        ("create_workspace", "workspace:created", {"status": "created"}, "running"),
        ("resume_workspace", "workspace:resumed", {}, "running"),
        ("update_workspace", "workspace:updated", {}, "running"),
        ("stop_workspace", "workspace:stopped", {}, "stopped"),
        ("remove_workspace", "workspace:removed", {"result": "deleted"}, "absent"),
        ("remove_workspace", "workspace:removed", {"result": "unconfirmed"}, "unknown"),
        (
            "stop_workspace",
            "workspace:error",
            {
                "error": "Credential scrub failed after stopping VM",
                "observed_status": "stopped",
                "outcome_known": True,
            },
            "stopped",
        ),
    ],
)
def test_terminal_result_records_runtime_evidence(
    runner, workspace, user, kind, event, details, expected
):
    from apps.runners.services.composition import RunnerService
    from apps.runners.services.operation_results import apply_result

    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=kind,
        )
    )
    command = LifecycleCommand.objects.get(task=task)
    data = OperationRepository.envelope(
        command,
        {
            "task_id": str(task.id),
            "workspace_id": str(workspace.id),
            "execution_finished": True,
            **details,
        },
    )
    assert apply_result(
        RunnerService(),
        str(runner.id),
        event,
        data,
    )
    command.refresh_from_db()
    assert command.payload["_observed_workspace_status"] == expected


@pytest.mark.parametrize("dimension", ["vcpus", "memory_mb", "disk_size_gb"])
def test_stopped_settings_reserve_disk_without_compute(
    runner, workspace, stopped_workspace, user, dimension
):
    limit_to_one(runner)
    runner.qemu_max_active_disk_size_gb *= 2
    runner.save()
    values = [
        runner.qemu_default_vcpus,
        runner.qemu_default_memory_mb,
        runner.qemu_default_disk_size_gb,
    ]
    values[["vcpus", "memory_mb", "disk_size_gb"].index(dimension)] *= 2
    vcpus, memory_mb, disk_size_gb = values

    def update() -> tuple[Workspace, Task | None]:
        return WorkspaceConfigurationService().update(
            stopped_workspace.id,
            WorkspaceChanges(qemu_values=(vcpus, memory_mb, disk_size_gb)),
            user=user,
            organization_id=runner.organization_id,
        )

    if dimension == "disk_size_gb":
        with pytest.raises(ConflictError, match="disk limit exceeded"):
            update()
        stopped_workspace.refresh_from_db()
        assert stopped_workspace.qemu_disk_size_gb == runner.qemu_default_disk_size_gb
    else:
        updated, _ = update()
        assert (
            getattr(updated, f"qemu_{dimension}")
            == values[["vcpus", "memory_mb", "disk_size_gb"].index(dimension)]
        )
    assert not Task.objects.exists()


@pytest.mark.parametrize(
    "kind",
    [
        "stop_workspace",
        "resume_workspace",
        "update_workspace",
        "remove_workspace",
        "create_image_instance",
        "create_workspace",
        "create_workspace_from_image_instance",
    ],
)
@pytest.mark.parametrize("status", ["running", "stopped"])
def test_unissued_existing_guest_never_claims_absence(runner, workspace, kind, status):
    Workspace.objects.filter(pk=workspace.id).update(status=status)
    workspace.refresh_from_db()
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=kind,
            operation_payload={},
        )
    )
    OperationRepository.fail_unissued(task, "Payload preparation failed locally")
    command = LifecycleCommand.objects.get(task=task)
    assert command.payload.get("_observed_workspace_status") != "absent"
    reserved = WorkspaceCapacityRepository.list_reserved_qemu_by_runner(
        runner.id, include_retained_disk=True
    )
    assert {row.id for row in reserved} == {workspace.id}
    workspace.refresh_from_db()
    assert workspace.current_task_id is None


@pytest.mark.parametrize("status", ["running", "stopped"])
def test_disk_settings_cannot_shrink_retained_volume(runner, workspace, user, status):
    Workspace.objects.filter(pk=workspace.id).update(
        status=status, qemu_disk_size_gb=50
    )
    with pytest.raises(ConflictError, match="cannot be reduced"):
        WorkspaceConfigurationService().update(
            workspace.id,
            WorkspaceChanges(qemu_values=(2, 4096, 20)),
            user=user,
            organization_id=runner.organization_id,
        )
    workspace.refresh_from_db()
    assert workspace.qemu_disk_size_gb == 50
    assert not Task.objects.exists()


def test_unissued_remove_is_failed_and_retryable(runner, workspace):
    Workspace.objects.filter(pk=workspace.id).update(status="deleting")
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.REMOVE_WORKSPACE,
        )
    )
    OperationRepository.fail_unissued(task, "Preparation failed before delivery")
    workspace.refresh_from_db()
    assert workspace.status == "delete_failed"
    assert workspace.current_task_id is None
    retry = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.REMOVE_WORKSPACE,
        )
    )
    assert retry.id != task.id


@pytest.mark.parametrize(
    "recorded",
    [
        {"_previous_qemu_resources": {"vcpus": "64", "memory_mb": 1.5e6}},
        {"_previous_qemu_resources": ["vcpus", 64]},
        {"qemu_disk_size_gb": "500"},
        {"qemu_disk_size_gb": 500.0},
    ],
)
def test_non_integer_recorded_sizes_reserve_nothing_extra(runner, workspace, recorded):
    """Regression (BE-4 1a8bc3499): malformed sizes never inflate a reservation."""
    TaskRepository.create(
        NewTask(
            runner=runner,
            workspace=workspace,
            task_type=TaskType.UPDATE_WORKSPACE,
            operation_payload=recorded,
        )
    )
    LifecycleCommand.objects.filter(task__workspace=workspace).update(payload=recorded)
    configured = {
        "vcpus": workspace.qemu_vcpus,
        "memory_mb": workspace.qemu_memory_mb,
        "disk_size_gb": workspace.qemu_disk_size_gb,
    }

    assert WorkspaceCapacityService.previous_resources(workspace) == configured
    [reserved] = WorkspaceCapacityRepository.list_reserved_qemu_by_runner(runner.id)
    assert reserved.command_payload == recorded


def test_integer_recorded_sizes_keep_the_larger_reservation(runner, workspace):
    """The integer counterpart: an unconfirmed update keeps the old floor."""
    previous = {"vcpus": workspace.qemu_vcpus + 3}
    TaskRepository.create(
        NewTask(
            runner=runner,
            workspace=workspace,
            task_type=TaskType.UPDATE_WORKSPACE,
            operation_payload={"_previous_qemu_resources": previous},
        )
    )
    LifecycleCommand.objects.filter(task__workspace=workspace).update(
        payload={"_previous_qemu_resources": previous}
    )

    assert WorkspaceCapacityService.previous_resources(workspace)["vcpus"] == (
        workspace.qemu_vcpus + 3
    )


def test_capacity_of_an_unknown_runner_is_not_found():
    """Regression (BE-4 1a8bc3499): NotFoundError instead of AttributeError."""
    from common.exceptions import NotFoundError

    with pytest.raises(NotFoundError, match="Runner"):
        WorkspaceCapacityService.ensure(uuid.uuid4(), (1, 1024, 10))
