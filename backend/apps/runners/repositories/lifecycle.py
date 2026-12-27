"""Durable lifecycle commands and tasks; ``Task.status`` is the execution truth."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import NotRequired, TypedDict

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.images import ImageBuildJob, ImageInstance, ImageRevision
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.locking import lock_runner
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events
from common.workspace_lifecycle import WorkspaceOperation

from .images import ImageAssignmentRepository
from .workspace_operations import (
    OPERATION_BY_REASON,
    WorkspaceOperationRepository,
)

LIFECYCLE_TYPES = {
    "create_workspace",
    "create_workspace_from_image_instance",
    "stop_workspace",
    "resume_workspace",
    "update_workspace",
    "remove_workspace",
    "build_image",
    "create_image_instance",
    "delete_image",
    "inject_credentials",
}


OPERATIONS = {
    "create_workspace": WorkspaceOperation.CREATING,
    "create_workspace_from_image_instance": WorkspaceOperation.CREATING,
    "stop_workspace": WorkspaceOperation.STOPPING,
    "resume_workspace": WorkspaceOperation.STARTING,
    "update_workspace": WorkspaceOperation.RESTARTING,
    "remove_workspace": WorkspaceOperation.REMOVING,
    "create_image_instance": WorkspaceOperation.CAPTURING_IMAGE,
    "inject_credentials": WorkspaceOperation.SYNCHRONIZING_CREDENTIALS,
}


#: Persisted lifecycle event names, resolved back to their catalogue events.
LIFECYCLE_EVENTS = {
    str(event): event
    for event in runner_events.BACKEND_TO_RUNNER_CALLS
    if event.startswith("task:")
}


INSPECTION_PHASES = {"intervention", "attention_required"}


#: Resolved credential material of a delivery.
CREDENTIAL_PAYLOAD_KEYS = ("env_vars", "files", "ssh_keys")


#: Windows activation input (product key or KMS host) of a delivery.
WINDOWS_ACTIVATION_KEY = "windows_activation"


#: Secret delivery inputs: never persisted, resolved again for every delivery.
SECRET_PAYLOAD_KEYS = (*CREDENTIAL_PAYLOAD_KEYS, WINDOWS_ACTIVATION_KEY)

#: Marks a payload whose credentials nobody can resolve again: it is never sent.
UNREPRODUCIBLE_CREDENTIALS = "_unreproducible_credentials"
_NOT_RESTORED = "Credential inputs could not be restored. Attach the credentials."

#: Task states in which a command may still be delivered.
LIVE_TASK_STATUSES = ("pending", "in_progress")

#: Hold of an idle or live command before its delivery deadline expires.
DEADLINE = timedelta(hours=2)

#: How long a task without a command stays, for whoever looks into a failure.
REQUESTS_KEPT_FOR = timedelta(days=14)
_FORGOTTEN_AT_ONCE = 1000


class ChildFenceNotice(TypedDict):
    """Workspace notification of a fenced lifecycle child or a finished workflow."""

    workspace_id: str
    phase: str
    diagnostic: str
    #: The workspace status a finished recreation left, when it changed it.
    status: NotRequired[str]


@dataclass(frozen=True)
class NewTask:
    """A task to create, with the capture or reset request that may own it."""

    runner: Runner
    task_type: TaskType
    workspace: Workspace | None = None
    #: Operation inputs; workspace lifecycle commands always get a payload.
    operation_payload: Mapping[str, object] | None = None
    capture_request_id: uuid.UUID | None = None
    recreate_request_id: uuid.UUID | None = None
    #: Who asked for a terminal, and on which Socket.IO session.
    requested_by_id: int | None = None
    requesting_client: str = ""
    task_id: uuid.UUID = field(default_factory=uuid.uuid4)


class OperationRepository:
    """Lock allocation, sanitized outbox, leases and terminal reconciliation."""

    @staticmethod
    def allocate(
        task: Task,
        *,
        capture_request_id: uuid.UUID | None = None,
        recreate_request_id: uuid.UUID | None = None,
    ) -> None:
        """Allocate inside the task creation transaction."""
        if task.type not in LIFECYCLE_TYPES:
            return
        if task.workspace_id:
            ws = Workspace.objects.select_for_update().get(pk=task.workspace_id)
            if ws.current_task_id and ws.current_task_id != task.id:
                raise ConflictError("Workspace has an unresolved lifecycle operation")
            capture = WorkspaceOperationRepository.live_capture(ws.id)
            if capture and capture.id != capture_request_id:
                raise ConflictError("Workspace is capturing image")
            recreate = WorkspaceOperationRepository.live_recreate(ws.id)
            if recreate and recreate.id != recreate_request_id:
                raise ConflictError("Workspace is being reset")
            ws.current_task_id = task.id
            # A new attempt supersedes the previous lifecycle failure.
            ws.lifecycle_error = ""
            if capture:
                ws.active_operation = "capturing_image"
            elif recreate:
                ws.active_operation = OPERATION_BY_REASON[recreate.reason]
            else:
                ws.active_operation = OPERATIONS.get(task.type)
            ws.save(
                update_fields=["current_task", "active_operation", "lifecycle_error"]
            )
        LifecycleCommand.objects.get_or_create(
            task=task,
            defaults={"deadline_at": timezone.now() + DEADLINE},
        )

    @staticmethod
    def prepare(
        task_id: str, event: str, payload: Mapping[str, object]
    ) -> LifecycleCommand:
        """Persist reproducible inputs without resolved secret material."""
        with transaction.atomic():
            identity = Task.objects.values("runner_id", "workspace_id").get(pk=task_id)
            lock_runner(identity["runner_id"])
            if identity["workspace_id"]:
                Workspace.objects.select_for_update().get(pk=identity["workspace_id"])
            task = Task.objects.select_for_update().get(pk=task_id)
            if task.status in {"completed", "failed"}:
                raise ConflictError("Operation has already ended")
            if not LifecycleCommand.objects.filter(task=task).exists():
                OperationRepository.allocate(task)
            command = LifecycleCommand.objects.select_for_update().get(task_id=task_id)
            if command.event:
                return command
            clean = {
                k: v
                for k, v in payload.items()
                if k not in {*SECRET_PAYLOAD_KEYS, "init_script"}
            }
            # Recipes are rendered from catalog input, not credential material.
            # Windows activation is always re-resolved from the workspace license.
            needs_credentials = any(payload.get(k) for k in CREDENTIAL_PAYLOAD_KEYS)
            workspace = task.workspace if needs_credentials else None
            if workspace is not None and not workspace.credentials.exists():
                clean[UNREPRODUCIBLE_CREDENTIALS] = True
            if task.type == "build_image":
                image = ImageInstance.objects.get(creating_task=task)
                clean["_revision_id"] = str(image.revision_id)
            command.phase = "delivery"
            command.event = event
            command.payload = clean
            command.target = str(
                payload.get("workspace_id")
                or payload.get("image_instance_id")
                or payload.get("image_ref")
                or task_id
            )
            command.save()
            return command

    @staticmethod
    def delivery_payload(command: LifecycleCommand) -> dict[str, object]:
        """Rehydrate persisted immutable recipe inputs inside the repository."""
        payload = dict(command.payload)
        payload.pop("_previous_qemu_resources", None)
        payload.pop("_observed_workspace_status", None)
        revision_id = payload.pop("_revision_id", None)
        if revision_id:
            payload.update(
                ImageRevision.objects.get(pk=revision_id).rendered_input or {}
            )
        if payload.pop(UNREPRODUCIBLE_CREDENTIALS, False):
            OperationRepository.fail_unissued(
                command.task, f"{_NOT_RESTORED} Retry the action."
            )
            raise ConflictError("Unreproducible credential inputs")
        return payload

    @staticmethod
    def claim_direct_delivery(task_id: uuid.UUID) -> str | None:
        """Lease immediate dispatch before emitting, just like recovery delivery.

        Recording the issue boundary first makes zero deliveries reliable proof
        that an unprepared intent never reached a runner. The lease also prevents
        the worker racing a direct dispatch with another delivery.
        """
        with transaction.atomic():
            runner_id = Task.objects.values_list("runner_id", flat=True).get(pk=task_id)
            runner = lock_runner(runner_id)
            task = Task.objects.select_for_update().get(pk=task_id)
            row = LifecycleCommand.objects.select_for_update().get(task_id=task_id)
            now = timezone.now()
            if task.status not in LIVE_TASK_STATUSES or not row.event:
                return None
            if not runner.is_online or not runner.sid or not _due(row, now):
                return None
            row.deliveries += 1
            row.lease_until = now + timedelta(seconds=30)
            row.next_delivery_at = now + timedelta(seconds=min(300, 2**row.deliveries))
            row.save(update_fields=["deliveries", "lease_until", "next_delivery_at"])
            return runner.sid

    @staticmethod
    def identity(command: LifecycleCommand) -> runner_events.OperationIdentity:
        """Return the exact identity of the command's execution attempt."""
        return runner_events.OperationIdentity(
            operation_id=str(command.task_id),
            attempt=command.attempt,
            target=command.target,
            runner_id=str(command.task.runner_id),
        )

    @staticmethod
    def envelope(
        command: LifecycleCommand, payload: Mapping[str, object]
    ) -> dict[str, object]:
        """Bind the immutable execution attempt and exact identity."""
        return {**payload, **OperationRepository.identity(command)}

    @staticmethod
    def list_for_inspection() -> list[LifecycleCommand]:
        """Keep checking unresolved operations, including explicit repair blockers."""
        return list(
            LifecycleCommand.objects.filter(
                phase__in=INSPECTION_PHASES, task__runner__status="online"
            )
            .exclude(task__runner__sid="")
            .select_related("task__runner")
        )

    @staticmethod
    def require_attention(
        runner_id: str, sid: str, identity: Mapping[str, object], diagnostic: str
    ) -> bool:
        """Retain an exact current operation after a proven permanent blocker.

        Return whether the persisted diagnostic changed. Recheck the runner
        session and workspace reservation under the same locks as disposition;
        a delayed observation must never revive a completed or replaced command.
        """
        with transaction.atomic():
            runner = lock_runner(runner_id)
            if runner.sid != sid or not runner.is_online:
                return False
            task = Task.objects.filter(
                pk=identity["operation_id"], runner=runner
            ).first()
            if task is None:
                return False
            if task.workspace_id:
                workspace = Workspace.objects.select_for_update().get(
                    pk=task.workspace_id
                )
                if workspace.current_task_id != task.id:
                    return False
            command = LifecycleCommand.objects.filter(task=task).first()
            if command is None or not _needs_attention(
                task, command, identity, diagnostic
            ):
                return False
            OperationRepository.intervene(task, diagnostic)
            Task.objects.filter(pk=task.id).update(error=diagnostic)
            LifecycleCommand.objects.filter(task=task).update(
                phase="attention_required"
            )
            return True

    @staticmethod
    def candidates(
        *, delivery_allowed: Callable[[uuid.UUID], bool]
    ) -> list[LifecycleCommand]:
        """Claim due commands with bounded delivery; reclaim expired leases.

        The recovery service supplies domain approval. Evaluate it under the
        runner locks before expiring unissued commands and allocating leases.
        """
        now = timezone.now()
        due = LifecycleCommand.objects.filter(
            task__status__in=LIVE_TASK_STATUSES,
            next_delivery_at__lte=now,
            lease_until__lte=now,
        )
        # Idle polling only reads: no transaction and no row locks.
        # Repeat the predicate under the runner locks when there is work.
        if not due.exists():
            return []
        with transaction.atomic():
            for runner_id in Runner.objects.order_by("id").values_list("id", flat=True):
                lock_runner(runner_id)
            # Match allocation/results: runner -> workspace -> image -> task.
            # Graph approval and inventory writes serialize at runner boundary.
            due_ids = due.values_list("task_id", flat=True)
            list(Task.objects.select_for_update().filter(pk__in=due_ids).order_by("id"))
            rows = list(
                due.select_for_update(of=("self",))
                .select_related("task__runner", "task__workspace")
                .order_by("next_delivery_at", "task_id")[:100]
            )
            # Rotate every inspected row, including offline, withheld and live
            # work. Otherwise the same first 100 rows can occupy this bounded
            # batch forever and starve unrelated deliverable commands.
            LifecycleCommand.objects.filter(
                task_id__in=[row.task_id for row in rows]
            ).update(next_delivery_at=now)
            return [
                row
                for row in rows
                if _deliverable(row, now)
                and _claim(row, now, delivery_allowed=delivery_allowed)
            ]

    @staticmethod
    def fail_unissued(task: Task, reason: str) -> None:
        """Close local preparation failures only before the durable issue boundary."""
        with transaction.atomic():
            lock_runner(task.runner_id)
            command = LifecycleCommand.objects.select_for_update().get(task=task)
            if command.deliveries:
                OperationRepository.intervene(task, reason)
                return
            fresh_creation = (
                task.type
                in {"create_workspace", "create_workspace_from_image_instance"}
                and Workspace.objects.filter(
                    pk=task.workspace_id, status="creating"
                ).exists()
            )
            OperationRepository.intervene(task, reason)
            LifecycleCommand.objects.filter(task=task).update(
                phase="disposed",
                payload={
                    **command.payload,
                    "_observed_workspace_status": (
                        "absent" if fresh_creation else "unknown"
                    ),
                },
            )
            if task.type == "remove_workspace":
                Workspace.objects.filter(current_task=task).update(
                    status="delete_failed",
                    delete_last_error=reason,
                    updated_at=timezone.now(),
                )
            WorkspaceOperationRepository.release_workspace(task)

    @staticmethod
    def intervene(task: Task, reason: str) -> None:
        """Fence late results without guessing runtime effects or scrub proof."""
        with transaction.atomic():
            lock_runner(task.runner_id)
            if task.workspace_id:
                Workspace.objects.select_for_update().get(pk=task.workspace_id)

            jobs = list(
                ImageBuildJob.objects.select_for_update().filter(build_task=task)
            )
            list(
                ImageInstance.objects.select_for_update().filter(
                    Q(creating_task=task) | Q(deleting_task=task)
                )
            )
            Task.objects.select_for_update().get(pk=task.id)
            Task.objects.filter(pk=task.id, status__in=LIVE_TASK_STATUSES).update(
                status="failed", error=reason, completed_at=timezone.now()
            )
            LifecycleCommand.objects.filter(task=task).update(phase="intervention")
            # Keep the identity until fresh automatic inspection proves execution
            # has ended. GETs and ordinary heartbeats cannot clear this fence.
            Workspace.objects.filter(current_task=task).update(active_operation=None)
            if task.type in {
                "create_workspace",
                "create_workspace_from_image_instance",
            }:
                Workspace.objects.filter(current_task=task).update(status="failed")
            ImageInstance.objects.filter(
                creating_task=task, status__in=["creating", "building", "capturing"]
            ).update(status="failed")
            ImageInstance.objects.filter(deleting_task=task, status="deleting").update(
                status="delete_failed", delete_last_error=reason
            )
            for job in jobs:
                ImageAssignmentRepository.reconcile(job)

    @staticmethod
    def validate_result(runner_id: str, data: Mapping[str, object]) -> bool:
        """Check operation envelope before calling existing type-specific callbacks."""
        try:
            row = LifecycleCommand.objects.select_related("task__workspace").get(
                task_id=data["operation_id"]
            )
        except (LifecycleCommand.DoesNotExist, KeyError, ValueError):
            return False
        task = row.task
        workspace = task.workspace
        return (
            str(task.runner_id) == runner_id
            and data.get("task_id") == str(task.id)
            and data.get("attempt") == row.attempt
            and data.get("target") == row.target
            and (workspace is None or workspace.current_task_id == task.id)
        )

    @staticmethod
    def record_heartbeat(runner_id: str, data: Mapping[str, object]) -> None:
        """Mark the bound, still-open attempt as executing on its runner."""
        if OperationRepository.validate_result(runner_id, data):
            LifecycleCommand.objects.filter(
                task_id=data["task_id"], task__status__in=LIVE_TASK_STATUSES
            ).update(
                heartbeat_at=timezone.now(),
                deadline_at=timezone.now() + DEADLINE,
                phase="executing",
            )


class TaskRepository:
    """Data access for Task records."""

    @staticmethod
    def get_by_id(task_id: uuid.UUID) -> Task | None:
        """Fetch a task by its ID."""
        return (
            Task.objects.filter(id=task_id)
            .select_related("runner", "workspace")
            .first()
        )

    @staticmethod
    def create(new: NewTask) -> Task:
        """Create a new task record (and its lifecycle command)."""
        with transaction.atomic():
            lock_runner(new.runner.id)
            workspace = new.workspace
            if workspace is not None:
                workspace = Workspace.objects.select_for_update().get(pk=workspace.id)
                _admit_child(workspace, new)
            task = Task.objects.create(
                id=new.task_id,
                runner=new.runner,
                workspace=workspace,
                type=new.task_type,
                status=TaskStatus.PENDING,
                requested_by_id=new.requested_by_id,
                requesting_client=new.requesting_client,
            )
            OperationRepository.allocate(
                task,
                capture_request_id=new.capture_request_id,
                recreate_request_id=new.recreate_request_id,
            )
            if new.operation_payload is not None or new.task_type in {
                TaskType.STOP_WORKSPACE,
                TaskType.RESUME_WORKSPACE,
                TaskType.UPDATE_WORKSPACE,
                TaskType.REMOVE_WORKSPACE,
            }:
                OperationRepository.prepare(
                    str(task.id),
                    "task:" + str(new.task_type),
                    _operation_payload(task, workspace, new),
                )
                task.refresh_from_db()
            return task

    @staticmethod
    def mark_in_progress(task: Task) -> Task:
        """Mark a task as in progress."""
        Task.objects.filter(id=task.id, status=TaskStatus.PENDING).update(
            status=TaskStatus.IN_PROGRESS
        )
        task.refresh_from_db()
        return task

    @staticmethod
    def forget_requests() -> None:
        """Delete old tasks that have no command: they only match a runner's answer.

        Those are the terminals and desktops somebody opened.
        """
        old = Task.objects.exclude(type__in=LIFECYCLE_TYPES).filter(
            created_at__lt=timezone.now() - REQUESTS_KEPT_FOR
        )
        ids = list(old.order_by().values_list("pk", flat=True)[:_FORGOTTEN_AT_ONCE])
        Task.objects.filter(pk__in=ids).delete()

    @staticmethod
    def release_workspace(task: Task) -> None:
        """Release a child identity, never its enclosing capture/recreate request."""
        WorkspaceOperationRepository.release_workspace(task)

    @staticmethod
    def complete(task: Task) -> Task:
        """Mark a task as completed."""
        return TaskRepository._finish(task, TaskStatus.COMPLETED)

    @staticmethod
    def fail(task: Task, error: str) -> Task:
        """Mark a task as failed with an error message."""
        return TaskRepository._finish(task, TaskStatus.FAILED, error=error)

    @staticmethod
    def _finish(task: Task, status: TaskStatus, *, error: str | None = None) -> Task:
        """Close a task under the runner, workspace and task locks; free its hold."""
        with transaction.atomic():
            lock_runner(task.runner_id)
            if task.workspace_id:
                Workspace.objects.select_for_update().get(pk=task.workspace_id)
            Task.objects.select_for_update().get(pk=task.id)
            task.status = status
            task.completed_at = timezone.now()
            fields = ["status", "completed_at"]
            if error is not None:
                task.error = error
                fields.insert(1, "error")
            task.save(update_fields=fields)
            TaskRepository.release_workspace(task)
            return task


def lock_request_child(
    workspace_id: uuid.UUID, child_id: uuid.UUID | None, *related: str
) -> tuple[Workspace, Task, LifecycleCommand]:
    """Lock a multi-step request's workspace, then its current child task."""
    ws = (
        Workspace.objects.select_for_update(of=("self",))
        .select_related(*related)
        .get(pk=workspace_id)
    )
    child = Task.objects.select_for_update().get(pk=child_id)
    command = LifecycleCommand.objects.get(task=child)
    return ws, child, command


UNKNOWN_CHILD_DIAGNOSTIC = (
    "Unknown child outcome; exact journal reconciliation required"
)


def fence_unknown_child(
    request: CaptureRequest | WorkspaceRecreateRequest,
    ws: Workspace,
    child: Task,
    command: LifecycleCommand,
) -> tuple[bool, ChildFenceNotice | None]:
    """Fence an ambiguous child; return (fenced, notification-if-changed)."""
    if not (
        command.phase in {"intervention", "attention_required"} or ws.current_task_id
    ):
        return False, None
    if command.phase == "attention_required":
        # A coordinator tick cannot downgrade an explicit storage repair blocker
        # to generic uncertainty. Inspection still owns releasing this child.
        changed = request.diagnostic != child.error
        if changed:
            request.diagnostic = child.error
            request.save(update_fields=["diagnostic"])
        return True, (
            {
                "workspace_id": str(ws.id),
                "phase": "attention_required",
                "diagnostic": child.error,
            }
            if changed
            else None
        )
    changed = request.diagnostic != UNKNOWN_CHILD_DIAGNOSTIC
    OperationRepository.intervene(child, UNKNOWN_CHILD_DIAGNOSTIC)
    ws.current_task = child
    ws.active_operation = None
    ws.save(update_fields=["current_task", "active_operation"])
    request.diagnostic = UNKNOWN_CHILD_DIAGNOSTIC
    request.save(update_fields=["diagnostic"])
    if not changed:
        return True, None
    return True, {
        "workspace_id": str(ws.id),
        "phase": "intervention",
        "diagnostic": UNKNOWN_CHILD_DIAGNOSTIC,
    }


def _due(row: LifecycleCommand, now: datetime) -> bool:
    """Tell whether a command's lease and backoff allow a delivery now."""
    return row.lease_until <= now and row.next_delivery_at <= now


def _needs_attention(
    task: Task,
    command: LifecycleCommand,
    identity: Mapping[str, object],
    diagnostic: str,
) -> bool:
    """Tell whether a blocker observation applies to this exact open command."""
    expected = OperationRepository.identity(command)
    if any(identity.get(key) != value for key, value in expected.items()):
        return False
    if command.phase in {"disposed", "result"} or task.status == "completed":
        return False
    if task.status == "failed" and command.phase not in INSPECTION_PHASES:
        return False
    return not (command.phase == "attention_required" and task.error == diagnostic)


def _extend_deadline(row: LifecycleCommand, now: datetime) -> None:
    """Keep an idle or live command from reaching its delivery deadline."""
    row.deadline_at = now + DEADLINE
    row.save(update_fields=["deadline_at"])


def _deliverable(row: LifecycleCommand, now: datetime) -> bool:
    """Whether this version can deliver a command; fail one that nobody can."""
    foreign = bool(row.event) and row.event not in LIFECYCLE_EVENTS
    if not row.event and row.created_at < now - timedelta(seconds=60):
        reason = "Operation preparation was interrupted before delivery."
    elif row.payload.get(UNREPRODUCIBLE_CREDENTIALS):
        reason = _NOT_RESTORED
    elif foreign and row.deadline_at <= now:
        # Left behind by an update that was taken back.
        reason = f"This version does not know the operation {row.event!r}."
    else:
        # During an update the other release delivers what only it knows.
        return not foreign
    OperationRepository.fail_unissued(row.task, f"{reason} Retry the action.")
    return False


def _claim(
    row: LifecycleCommand,
    now: datetime,
    *,
    delivery_allowed: Callable[[uuid.UUID], bool],
) -> bool:
    """Lease one due command for delivery, or settle why it is not delivered."""
    if not row.deliveries and not delivery_allowed(row.task_id):
        # An explicitly withheld, never-executed approval is idle,
        # not an ambiguous runtime deadline failure.
        _extend_deadline(row, now)
        return False
    if row.heartbeat_at and row.heartbeat_at > now - timedelta(seconds=90):
        # A queue slot or slow but live execution is not a timeout.
        _extend_deadline(row, now)
        return False
    if not row.deliveries and row.deadline_at <= now:
        # Offline/withheld work has not executed and remains queued.
        _extend_deadline(row, now)
    if row.deadline_at <= now or row.deliveries >= 12:
        OperationRepository.intervene(
            row.task,
            "Connection to the operation was lost. Recovery will "
            "continue when the runner can verify its state.",
        )
        return False
    if (
        not row.event
        or not row.task.runner.is_online
        or not delivery_allowed(row.task_id)
    ):
        return False
    row.lease_until = now + timedelta(seconds=30)
    row.deliveries += 1
    row.next_delivery_at = now + timedelta(seconds=min(300, 2**row.deliveries))
    row.save(update_fields=["lease_until", "deliveries", "next_delivery_at"])
    return True


def _admit_child(workspace: Workspace, new: NewTask) -> None:
    """Refuse a workspace task while a capture or reset it does not belong to runs."""
    if new.capture_request_id is None and WorkspaceOperationRepository.capture_active(
        workspace.id
    ):
        raise ConflictError("Workspace is capturing image")
    if new.recreate_request_id is None and WorkspaceOperationRepository.recreate_active(
        workspace.id
    ):
        raise ConflictError("Workspace is being reset")


def _operation_payload(
    task: Task, workspace: Workspace | None, new: NewTask
) -> dict[str, object]:
    """Return a lifecycle command's inputs: workspace resources, then the caller's."""
    payload: dict[str, object] = {"task_id": str(task.id)}
    if workspace is not None:
        payload.update(
            workspace_id=str(workspace.id),
            qemu_vcpus=workspace.qemu_vcpus,
            qemu_memory_mb=workspace.qemu_memory_mb,
            qemu_disk_size_gb=workspace.qemu_disk_size_gb,
        )
        if new.task_type == TaskType.RESUME_WORKSPACE:
            payload["guest_os"] = workspace.guest_os
    payload.update(new.operation_payload or {})
    payload["task_id"] = str(task.id)
    return payload
