"""Operator views of lifecycle commands: disposition state and sanitized activity."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.runners.enums import TaskType
from apps.runners.models.images import ImageBuildJob, ImageInstance
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.locking import lock_runner
from common.generated import realtime_runner as runner_events

from .deletion import DeletionRepository, DeletionRequestView
from .images import ImageAssignmentRepository
from .lifecycle import NewTask, OperationRepository, TaskRepository


@dataclass(frozen=True)
class DispositionState:
    """Operation snapshot with an eagerly loaded runner for transport calls."""

    operation_id: uuid.UUID
    runner: Runner
    identity: runner_events.OperationIdentity
    task_type: str
    status: str
    phase: str
    diagnostic: str
    retry_count: int
    workspace_id: uuid.UUID | None
    workspace_owner_id: int | None
    workspace_status: str | None
    current_task_id: uuid.UUID | None


def _retry_count(command: LifecycleCommand) -> int:
    """Return the retries spent on the operation (stored by ``create_retry``)."""
    count = command.payload.get("_retry_count", 0)
    return count if isinstance(count, int) else 0


def _snapshot(command: LifecycleCommand) -> DispositionState:
    """Copy loaded operation/workspace fields without exposing lazy relations."""
    task = command.task
    workspace = task.workspace if task.workspace_id else None
    return DispositionState(
        operation_id=task.id,
        runner=task.runner,
        identity=OperationRepository.identity(command),
        task_type=task.type,
        status=task.status,
        phase=command.phase,
        diagnostic=task.error,
        retry_count=_retry_count(command),
        workspace_id=task.workspace_id,
        workspace_owner_id=workspace.created_by_id if workspace else None,
        workspace_status=workspace.status if workspace else None,
        current_task_id=workspace.current_task_id if workspace else None,
    )


class DispositionRepository:
    """Hold runner → workspace → task locks and persist service-selected changes."""

    def __init__(self, command: LifecycleCommand) -> None:
        self._command = command
        self._task = command.task
        self._workspace = self._task.workspace if self._task.workspace_id else None

    @staticmethod
    def get(
        organization_id: uuid.UUID, operation_id: uuid.UUID, *, instance: bool = False
    ) -> DispositionState | None:
        """Read a fully loaded operation in the requested organization.

        A workspace's operations belong to its organization, the others to the
        runner's. With *instance*, operations of instance runners that no
        workspace owns are read too.
        """
        scope = Q(task__workspace__organization_id=organization_id) | Q(
            task__workspace__isnull=True, task__runner__organization_id=organization_id
        )
        if instance:
            scope |= Q(
                task__workspace__isnull=True, task__runner__organization__isnull=True
            )
        row = (
            LifecycleCommand.objects.select_related("task__runner", "task__workspace")
            .filter(scope, task_id=operation_id)
            .first()
        )
        return _snapshot(row) if row is not None else None

    @staticmethod
    def for_runner(runner_id: str, operation_id: str) -> DispositionState | None:
        """Load an authenticated runner's operation without user authorization."""
        try:
            operation_uuid = uuid.UUID(str(operation_id))
            runner_uuid = uuid.UUID(str(runner_id))
            row = (
                LifecycleCommand.objects.select_related(
                    "task__runner", "task__workspace"
                )
                .filter(task_id=operation_uuid, task__runner_id=runner_uuid)
                .first()
            )
        except (ValueError, TypeError):
            return None
        return _snapshot(row) if row is not None else None

    @staticmethod
    @contextmanager
    def locked(state: DispositionState) -> Generator[DispositionRepository, None, None]:
        """Keep the existing allocation/callback lock order through all writes.

        Policy validation and retry allocation run inside this transaction so
        stale state is rechecked and failures roll back the whole disposition.
        """
        with transaction.atomic():
            runner = lock_runner(state.runner.id)
            workspace = None
            if state.workspace_id:
                workspace = Workspace.objects.select_for_update().get(
                    pk=state.workspace_id
                )
            list(
                ImageBuildJob.objects.select_for_update().filter(
                    build_task_id=state.operation_id
                )
            )
            list(
                ImageInstance.objects.select_for_update().filter(
                    Q(creating_task_id=state.operation_id)
                    | Q(deleting_task_id=state.operation_id)
                )
            )
            task = Task.objects.select_for_update().get(pk=state.operation_id)
            command = LifecycleCommand.objects.select_for_update().get(pk=task.id)
            task.runner = runner
            task.workspace = workspace
            command.task = task
            yield DispositionRepository(command)

    def state(self) -> DispositionState:
        """Read the current locked operation and workspace fence."""
        return _snapshot(self._command)

    def workspace(self) -> Workspace | None:
        """Return the locked workspace of the operation, if any."""
        return self._workspace

    def fail_task(self, error: str) -> None:
        """Persist the terminal task outcome selected by the service."""
        task = self._task
        task.status = "failed"
        task.error = error
        task.completed_at = timezone.now()
        task.save(update_fields=["status", "error", "completed_at"])

    def interrupt_children(
        self, capture_diagnostic: str, recreate_diagnostic: str
    ) -> None:
        """Close child reservations while retaining finished/deleting images."""
        task = self._task
        captures = CaptureRequest.objects.filter(child=task)
        capture_image_ids = list(captures.values_list("image_id", flat=True))
        captures.update(
            phase="failed",
            resume_suppressed=True,
            diagnostic=capture_diagnostic,
        )
        WorkspaceRecreateRequest.objects.filter(child=task).exclude(
            phase__in=["completed", "failed"]
        ).update(phase="failed", diagnostic=recreate_diagnostic)
        # The reservation precedes the capture task: an interrupted stop
        # still owns an unfinished image with no creating_task yet.
        ImageInstance.objects.filter(
            Q(creating_task=task) | Q(pk__in=capture_image_ids, status="capturing")
        ).exclude(
            status__in=[
                "ready",
                "retired",
                "deleted",
                "pending_deletion",
                "deleting",
                "delete_failed",
            ]
        ).update(status="failed", updated_at=timezone.now())
        ImageInstance.objects.filter(deleting_task=task, status="deleting").update(
            status="delete_failed",
            delete_last_error=task.error,
            updated_at=timezone.now(),
        )
        for job in ImageBuildJob.objects.select_for_update().filter(build_task=task):
            ImageAssignmentRepository.reconcile(job)

    def has_recreate_request(self) -> bool:
        """Read whether the locked child belongs to a workspace reset."""
        return WorkspaceRecreateRequest.objects.filter(child=self._task).exists()

    def release(
        self,
        workspace_status: str | None,
        *,
        credentials_present: bool | None = None,
        observed_status: str | None = None,
    ) -> None:
        """Mark the command disposed and release its workspace reservation.

        The workspace keeps its status when *workspace_status* is ``None``.
        """
        self._command.phase = "disposed"
        self._command.payload = {
            **self._command.payload,
            "_observed_workspace_status": observed_status or "unknown",
        }
        self._command.save(update_fields=["phase", "payload"])
        if self._workspace is not None:
            workspace = self._workspace
            workspace.current_task = None
            workspace.active_operation = None
            if workspace_status is not None:
                workspace.status = workspace_status
            # Keep the disposed operation's reason visible after release.
            workspace.lifecycle_error = (
                self._task.error if self._task.status == "failed" else ""
            )
            fields = ["current_task", "active_operation", "status", "lifecycle_error"]
            if isinstance(credentials_present, bool):
                workspace.credentials_present = credentials_present
                fields.append("credentials_present")
            workspace.save(update_fields=fields)

    def create_retry(self, retry_count: int) -> uuid.UUID:
        """Allocate a new task identity inside the disposition transaction."""
        new = TaskRepository.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=self._task.runner,
                task_type=TaskType(self._task.type),
                workspace=self._workspace,
                operation_payload={
                    **self._command.payload,
                    "_retry_count": retry_count,
                },
            )
        )
        return new.id


@dataclass(frozen=True)
class OperationRecord:
    """An unfinished lifecycle command with its task facts (no command inputs)."""

    task_id: uuid.UUID
    task_type: str
    task_status: str
    task_error: str
    workspace_id: uuid.UUID | None
    workspace_name: str | None
    workspace_current_task_id: uuid.UUID | None
    phase: str
    target: str
    heartbeat_at: datetime | None
    deadline_at: datetime
    deliveries: int
    created_at: datetime


@dataclass(frozen=True)
class CaptureRequestRecord:
    """A workspace capture and the image version it publishes."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    workspace_name: str
    image_id: uuid.UUID
    image_name: str
    phase: str
    child_id: uuid.UUID | None
    image_creating_task_id: uuid.UUID | None
    prior_running: bool
    resume_suppressed: bool
    diagnostic: str
    created_at: datetime


@dataclass(frozen=True)
class RecreateRequestRecord:
    """A workspace recreation (reset, update or a capture's replacement)."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    workspace_name: str
    phase: str
    reason: str
    child_id: uuid.UUID | None
    diagnostic: str
    created_at: datetime


@dataclass(frozen=True)
class ActivityRecords:
    """Execution facts of one runner and the workflows that enclose them."""

    operations: list[OperationRecord]
    capture_requests: list[CaptureRequestRecord]
    recreate_requests: list[RecreateRequestRecord]
    deletions: list[DeletionRequestView]


class ActivityRepository:
    """Read workflow relationships without exposing command inputs or secrets."""

    @staticmethod
    def records(runner: Runner) -> ActivityRecords:
        """Return execution facts and their enclosing workflows for one runner."""
        return ActivityRecords(
            operations=[
                OperationRecord(**row)
                for row in LifecycleCommand.objects.filter(task__runner=runner)
                .exclude(task__status="completed")
                .order_by("-created_at")
                .values(
                    "task_id",
                    "phase",
                    "target",
                    "heartbeat_at",
                    "deadline_at",
                    "deliveries",
                    "created_at",
                    task_type=F("task__type"),
                    task_status=F("task__status"),
                    task_error=F("task__error"),
                    workspace_id=F("task__workspace_id"),
                    workspace_name=F("task__workspace__name"),
                    workspace_current_task_id=F("task__workspace__current_task_id"),
                )
            ],
            capture_requests=[
                CaptureRequestRecord(**row)
                for row in CaptureRequest.objects.filter(workspace__runner=runner)
                .order_by("-created_at")
                .values(
                    "id",
                    "workspace_id",
                    "image_id",
                    "phase",
                    "child_id",
                    "prior_running",
                    "resume_suppressed",
                    "diagnostic",
                    "created_at",
                    workspace_name=F("workspace__name"),
                    image_name=F("image__name"),
                    image_creating_task_id=F("image__creating_task_id"),
                )
            ],
            recreate_requests=[
                RecreateRequestRecord(**row)
                for row in WorkspaceRecreateRequest.objects.filter(
                    workspace__runner=runner
                ).values(
                    "id",
                    "workspace_id",
                    "phase",
                    "reason",
                    "child_id",
                    "diagnostic",
                    "created_at",
                    workspace_name=F("workspace__name"),
                )
            ],
            deletions=DeletionRepository.list_for_runner(runner.id),
        )
