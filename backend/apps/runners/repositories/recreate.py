"""Durable recreate requests: reset or update a workspace across child tasks."""

from __future__ import annotations

import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING

from django.db import transaction

from apps.runners.enums import TaskType
from apps.runners.models.images import CapturedImage, ImageInstance
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.locking import lock_runner, lock_workspace_on_runner

from .image_lines import (
    ImageLine,
    ImageLineRepository,
)
from .images import ImageInstanceRepository
from .lifecycle import (
    ChildFenceNotice,
    NewTask,
    TaskRepository,
    fence_unknown_child,
    lock_request_child,
)
from .workspace_operations import REQUEST_TERMINAL_PHASES

if TYPE_CHECKING:
    from apps.accounts.models import User


class RecreateRepository:
    """Lock recreate records and persist decisions made by RecreateService."""

    @staticmethod
    @contextmanager
    def lock_workspace(workspace_id: uuid.UUID) -> Generator[Workspace, None, None]:
        """Keep admission, target pinning and the first child in one transaction."""
        with transaction.atomic():
            yield lock_workspace_on_runner(workspace_id)

    @staticmethod
    @contextmanager
    def lock_request(
        request_id: uuid.UUID,
    ) -> Generator[WorkspaceRecreateRequest, None, None]:
        """Keep phase progression under the runner -> request lock order."""
        with transaction.atomic():
            runner_id = WorkspaceRecreateRequest.objects.values_list(
                "workspace__runner_id", flat=True
            ).get(pk=request_id)
            lock_runner(runner_id)
            yield WorkspaceRecreateRequest.objects.select_for_update(of=("self",)).get(
                pk=request_id
            )

    @staticmethod
    def lock_child(
        request: WorkspaceRecreateRequest,
    ) -> tuple[Workspace, Task, LifecycleCommand]:
        """Load progress in workspace -> child order within lock_request."""
        return lock_request_child(
            request.workspace_id, request.child_id, "runner", "base_image_instance"
        )

    @staticmethod
    def lock_image(runner_id: uuid.UUID, image_id: uuid.UUID) -> ImageInstance | None:
        """Lock a runner-scoped version and its captured-image line, if any."""
        image = (
            ImageInstance.objects.select_for_update(of=("self",))
            .select_related("captured_image", "build_job__image_definition")
            .filter(pk=image_id, runner_id=runner_id)
            .first()
        )
        if image is not None and image.captured_image_id:
            CapturedImage.objects.select_for_update().get(pk=image.captured_image_id)
        if image is not None:
            ImageInstanceRepository.populate_disk_floor(image)
        return image

    @staticmethod
    def source_line(ws: Workspace) -> ImageLine:
        """Load the pinned target's lineage, or the current base's when unpinned."""
        source = ws.pending_base_image_instance or ws.base_image_instance
        return ImageLineRepository.line_of(source)

    @staticmethod
    def create_request(
        ws: Workspace,
        *,
        reason: str,
        final_running: bool,
        requested_by: User | None = None,
    ) -> WorkspaceRecreateRequest:
        """Persist the initial reservation within the caller's transaction."""
        return WorkspaceRecreateRequest.objects.create(
            workspace=ws,
            reason=reason,
            phase="remove",
            final_running=final_running,
            requested_by=requested_by,
        )

    @staticmethod
    def create_child(
        request: WorkspaceRecreateRequest,
        ws: Workspace,
        phase: str,
        task_type: TaskType,
        operation_payload: Mapping[str, object] | None,
    ) -> Task:
        """Persist a service-selected child and its prepared lifecycle command."""
        task = TaskRepository.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=ws.runner,
                task_type=task_type,
                workspace=ws,
                operation_payload=operation_payload,
                recreate_request_id=request.id,
            )
        )
        request.child = task
        request.phase = phase
        request.save(update_fields=["child", "phase", "updated_at"])
        return task

    @staticmethod
    def pending_ids() -> list[uuid.UUID]:
        """Read unfinished reservations in their existing recovery order."""
        return list(
            WorkspaceRecreateRequest.objects.exclude(
                phase__in=REQUEST_TERMINAL_PHASES
            ).values_list("id", flat=True)
        )

    @staticmethod
    def fence_child(
        request: WorkspaceRecreateRequest,
        ws: Workspace,
        child: Task,
        command: LifecycleCommand,
    ) -> tuple[bool, ChildFenceNotice | None]:
        """Persist the shared lifecycle fence for an ambiguous child outcome."""
        return fence_unknown_child(request, ws, child, command)

    @staticmethod
    def save_request(request: WorkspaceRecreateRequest, fields: list[str]) -> None:
        """Persist service-selected reservation changes."""
        request.save(update_fields=fields)

    @staticmethod
    def save_workspace(ws: Workspace, fields: list[str]) -> None:
        """Persist service-selected workspace changes."""
        ws.save(update_fields=fields)

    @staticmethod
    def update_workspace(
        workspace_id: uuid.UUID, updates: Mapping[str, object]
    ) -> None:
        """Apply confirmed removal changes without mutating a caller's snapshot."""
        Workspace.objects.filter(pk=workspace_id).update(**updates)

    @staticmethod
    def refresh_workspace(ws: Workspace) -> None:
        """Reload changed fields and materialize inputs for command composition."""
        ws.refresh_from_db(
            from_queryset=Workspace.objects.select_related(
                "runner", "base_image_instance"
            )
        )
