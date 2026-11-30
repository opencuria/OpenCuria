"""Durable multi-step workspace requests: capture and recreate."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from django.db import transaction

from ..locking import lock_runner
from ..models import (
    CapturedImage,
    CaptureRequest,
    ImageInstance,
    LifecycleCommand,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from .image_lines import (
    ImageLine,
    ImageLineRepository,
)
from .images import ImageInstanceRepository
from .lifecycle import OperationRepository, TaskRepository
from .processes import WorkspaceProcessRepository
from .workspace_operations import REQUEST_TERMINAL_PHASES

UNKNOWN_CHILD_DIAGNOSTIC = (
    "Unknown child outcome; exact journal reconciliation required"
)


def fence_unknown_child(
    request, ws: Workspace, child: Task, command: LifecycleCommand
) -> tuple[bool, dict | None]:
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


class CaptureRepository:
    """Lock capture records and persist decisions made by the capture service."""

    @staticmethod
    @contextmanager
    def lock_workspace(workspace_id: uuid.UUID) -> Iterator[Workspace]:
        """Keep admission checks and the initial child in one transaction."""
        with transaction.atomic():
            runner_id = Workspace.objects.values_list("runner_id", flat=True).get(
                pk=workspace_id
            )
            lock_runner(runner_id)
            yield (
                Workspace.objects.select_for_update(of=("self",))
                .select_related("runner")
                .get(pk=workspace_id)
            )

    @staticmethod
    @contextmanager
    def lock_request(request_id: uuid.UUID) -> Iterator[CaptureRequest]:
        """Keep progression and replacement under the existing runner lock."""
        with transaction.atomic():
            runner_id = CaptureRequest.objects.values_list(
                "workspace__runner_id", flat=True
            ).get(pk=request_id)
            lock_runner(runner_id)
            yield (
                CaptureRequest.objects.select_for_update(of=("self",))
                .select_related("image", "workspace__runner")
                .get(pk=request_id)
            )

    @staticmethod
    def lock_child(request: CaptureRequest) -> tuple[Workspace, Task, LifecycleCommand]:
        """Load progress in workspace -> child order within lock_request."""
        ws = (
            Workspace.objects.select_for_update(of=("self",))
            .select_related("runner")
            .get(pk=request.workspace_id)
        )
        child = Task.objects.select_for_update().get(pk=request.child_id)
        command = LifecycleCommand.objects.get(task=child)
        return ws, child, command

    @staticmethod
    def image_unavailable(image_id: uuid.UUID) -> bool:
        """Whether an existing source image is no longer ready."""
        return (
            ImageInstance.objects.filter(pk=image_id).exclude(status="ready").exists()
        )

    @staticmethod
    def create_line(ws: Workspace, name: str) -> CapturedImage:
        """Persist a new captured-image line for the workspace owner."""
        return CapturedImage.objects.create(
            organization_id=ws.runner.organization_id,
            runner=ws.runner,
            created_by=ws.created_by,
            name=name,
        )

    @staticmethod
    def lock_line(
        line_id: uuid.UUID, organization_id: uuid.UUID
    ) -> CapturedImage | None:
        """Read an organization-scoped line under its version-allocation lock."""
        return (
            CapturedImage.objects.select_for_update()
            .filter(pk=line_id, organization_id=organization_id)
            .first()
        )

    @staticmethod
    def line_guest_os(line: CapturedImage) -> str | None:
        """Guest OS of a line's versions; ``None`` while it has no version."""
        return (
            ImageInstance.objects.filter(captured_image=line)
            .order_by("-generation")
            .values_list("guest_os", flat=True)
            .first()
        )

    @staticmethod
    def version_capturing(line: CapturedImage) -> bool:
        """Whether a line already has a capturing version."""
        return ImageInstance.objects.filter(
            captured_image=line, status="capturing"
        ).exists()

    @staticmethod
    def create_request(
        ws: Workspace,
        line: CapturedImage,
        *,
        phase: str,
        prior_running: bool,
        message: str,
    ) -> CaptureRequest:
        """Reserve an image version with an immutable process-definition snapshot."""
        image = ImageInstance.objects.create(
            runner=ws.runner,
            origin_type="workspace_capture",
            origin_workspace=ws,
            created_by=ws.created_by,
            name=line.name,
            captured_image=line,
            generation=ImageLineRepository.next_captured_version(line.id),
            message=message,
            min_disk_size_gb=ws.qemu_disk_size_gb,
            guest_os=ws.guest_os,
            process_definitions=WorkspaceProcessRepository.snapshot_definitions(ws.id),
            status="capturing",
        )
        return CaptureRequest.objects.create(
            workspace=ws, image=image, phase=phase, prior_running=prior_running
        )

    @staticmethod
    def create_child(
        request: CaptureRequest, ws: Workspace, phase: str, task_type: str
    ) -> Task:
        """Persist a correlated child and its prepared lifecycle command atomically."""
        task = TaskRepository.create(
            task_id=uuid.uuid4(),
            runner=ws.runner,
            task_type=task_type,
            workspace=ws,
            capture_request_id=request.id,
        )
        payload = {"task_id": str(task.id), "workspace_id": str(ws.id)}
        if phase == "capture":
            payload.update(
                image_instance_id=str(request.image_id), name=request.image.name
            )
            ImageInstance.objects.filter(pk=request.image_id).update(creating_task=task)
        OperationRepository.prepare(str(task.id), "task:" + task_type, payload)
        request.child = task
        request.phase = phase
        request.save(update_fields=["child", "phase"])
        return task

    @staticmethod
    def pending_ids() -> list[uuid.UUID]:
        """Read unfinished capture reservations for recovery."""
        return list(
            CaptureRequest.objects.exclude(
                phase__in=["completed", "failed"]
            ).values_list("id", flat=True)
        )

    @staticmethod
    def fence_child(
        request: CaptureRequest, ws: Workspace, child: Task, command: LifecycleCommand
    ) -> tuple[bool, dict | None]:
        """Persist the shared lifecycle fence for an ambiguous child outcome."""
        return fence_unknown_child(request, ws, child, command)

    @staticmethod
    def fail_image(image_id: uuid.UUID) -> None:
        """Persist failure of an unpublished captured version."""
        ImageInstance.objects.filter(pk=image_id).update(status="failed")

    @staticmethod
    def save_request(request: CaptureRequest, fields: list[str]) -> None:
        """Persist the service-selected phase and diagnostic changes."""
        request.save(update_fields=fields)

    @staticmethod
    def clear_operation(ws: Workspace) -> None:
        """Release the source's active capture operation."""
        ws.active_operation = None
        ws.save(update_fields=["active_operation", "updated_at"])

    @staticmethod
    def lock_image(image_id: uuid.UUID) -> ImageInstance:
        """Lock the published version before checking replacement eligibility."""
        return ImageInstance.objects.select_for_update().get(pk=image_id)

    @staticmethod
    def image(image_id: uuid.UUID) -> ImageInstance:
        """Reload a capture version for the replacement reservation."""
        return ImageInstance.objects.get(pk=image_id)

    @staticmethod
    def clear_repos(ws: Workspace) -> None:
        """Persist that cloned repositories now belong to the captured image."""
        ws.repos = []
        ws.save(update_fields=["repos", "updated_at"])

    @staticmethod
    def refresh_workspace(ws: Workspace) -> None:
        """Reload workspace fields changed by child allocation."""
        ws.refresh_from_db()


class RecreateRepository:
    """Lock recreate records and persist decisions made by RecreateService."""

    @staticmethod
    @contextmanager
    def lock_workspace(workspace_id: uuid.UUID) -> Iterator[Workspace]:
        """Keep admission, target pinning and the first child in one transaction."""
        with transaction.atomic():
            runner_id = Workspace.objects.values_list("runner_id", flat=True).get(
                pk=workspace_id
            )
            lock_runner(runner_id)
            yield (
                Workspace.objects.select_for_update(of=("self",))
                .select_related("runner")
                .get(pk=workspace_id)
            )

    @staticmethod
    @contextmanager
    def lock_request(request_id: uuid.UUID) -> Iterator[WorkspaceRecreateRequest]:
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
        ws = (
            Workspace.objects.select_for_update(of=("self",))
            .select_related("runner", "base_image_instance")
            .get(pk=request.workspace_id)
        )
        child = Task.objects.select_for_update().get(pk=request.child_id)
        command = LifecycleCommand.objects.get(task=child)
        return ws, child, command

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
        requested_by: object | None = None,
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
        task_type: str,
        operation_payload: dict | None,
    ) -> Task:
        """Persist a service-selected child and its prepared lifecycle command."""
        task = TaskRepository.create(
            task_id=uuid.uuid4(),
            runner=ws.runner,
            task_type=task_type,
            workspace=ws,
            operation_payload=operation_payload,
            recreate_request_id=request.id,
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
    ) -> tuple[bool, dict | None]:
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
    def update_workspace(workspace_id: uuid.UUID, updates: dict) -> None:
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
