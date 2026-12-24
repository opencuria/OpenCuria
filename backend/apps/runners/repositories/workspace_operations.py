"""Workspace operation claims and interaction admission fences."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from django.db import transaction
from django.db.models import F, Q

from apps.runners.models.images import ImageDeletionRequest
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.locking import lock_runner
from common.exceptions import ConflictError

REQUEST_TERMINAL_PHASES = ["completed", "failed"]


OPERATION_BY_REASON: dict[str, str] = {
    WorkspaceRecreateRequest.Reason.CAPTURE.value: "capturing_image",
    WorkspaceRecreateRequest.Reason.RESET.value: "resetting",
    WorkspaceRecreateRequest.Reason.UPDATE.value: "updating",
}


class WorkspaceOperationRepository:
    """Read reservation ownership and the committed blocking operation."""

    @staticmethod
    def release_workspace(task: Task) -> None:
        """Release only this child, preserving its enclosing durable workflow.

        A failed child's reason stays on the workspace after its fence is gone.
        """
        operation = (
            WorkspaceOperationRepository.project(task.workspace_id, None)
            if task.workspace_id
            else None
        )
        outcome = Task.objects.filter(pk=task.pk).values("status", "error").first()
        failed = outcome is not None and outcome["status"] == "failed"
        Workspace.objects.filter(current_task=task).update(
            current_task=None,
            active_operation=operation,
            lifecycle_error=outcome["error"] if outcome is not None and failed else "",
        )

    @staticmethod
    def reserved_by_forced_deletion(
        organization_id: uuid.UUID, workspace_id: uuid.UUID
    ) -> bool:
        """Whether a live forced image deletion approved removing the workspace.

        Deletions of the workspace's organization and of the instance count.
        """
        approvals = (
            ImageDeletionRequest.objects.filter(
                Q(organization_id=organization_id) | Q(organization__isnull=True),
                mode="force",
            )
            .exclude(phase__in=["completed", "cancelled"])
            .values_list("approval", flat=True)
        )
        return any(
            str(workspace_id) in [item["id"] for item in approval.get("workspaces", [])]
            for approval in approvals
        )

    @staticmethod
    def credentials_synchronizing(workspace_id: uuid.UUID) -> bool:
        """Whether credential injection is pending or executing."""
        return Task.objects.filter(
            workspace_id=workspace_id,
            type="inject_credentials",
            status__in=["pending", "in_progress"],
        ).exists()

    @staticmethod
    def live_capture(workspace_id: uuid.UUID | str) -> CaptureRequest | None:
        """Return the unfinished capture reservation, if any."""
        return (
            CaptureRequest.objects.filter(workspace_id=workspace_id)
            .exclude(phase__in=REQUEST_TERMINAL_PHASES)
            .first()
        )

    @staticmethod
    def capture_active(workspace_id: uuid.UUID | str) -> bool:
        """Whether a capture owns the workspace, including between children."""
        return (
            CaptureRequest.objects.filter(workspace_id=workspace_id)
            .exclude(phase__in=REQUEST_TERMINAL_PHASES)
            .exists()
        )

    @staticmethod
    def live_recreate(workspace_id: uuid.UUID | str) -> WorkspaceRecreateRequest | None:
        """Return the unfinished recreate reservation, if any."""
        return (
            WorkspaceRecreateRequest.objects.filter(workspace_id=workspace_id)
            .exclude(phase__in=REQUEST_TERMINAL_PHASES)
            .first()
        )

    @staticmethod
    def recreate_active(workspace_id: uuid.UUID | str) -> bool:
        """Whether a recreate owns the workspace, including between children."""
        return WorkspaceOperationRepository.live_recreate(workspace_id) is not None

    @staticmethod
    def owns_recreate_child(task_id: uuid.UUID | str) -> bool:
        """Whether the exact task is a child of an unfinished recreate."""
        return (
            WorkspaceRecreateRequest.objects.filter(child_id=task_id)
            .exclude(phase__in=REQUEST_TERMINAL_PHASES)
            .exists()
        )

    @staticmethod
    def project(workspace_id: uuid.UUID | str, fallback: str | None) -> str | None:
        """Project parent operations while retaining current-child interventions.

        A capture takes precedence over a recreate. Without a durable parent,
        the caller's fallback applies even if an old child needs intervention.
        """
        recreate = WorkspaceOperationRepository.live_recreate(workspace_id)
        operation = fallback
        if recreate is not None:
            operation = (
                None
                if WorkspaceOperationRepository._has_intervening_child(workspace_id)
                else OPERATION_BY_REASON[recreate.reason]
            )
        if not WorkspaceOperationRepository.capture_active(workspace_id):
            return operation
        if WorkspaceOperationRepository._has_intervening_child(workspace_id):
            return None
        return "capturing_image"

    @staticmethod
    def _has_intervening_child(workspace_id: uuid.UUID | str) -> bool:
        """Only the workspace's current child can fence its parent operation."""
        return LifecycleCommand.objects.filter(
            task__workspace_id=workspace_id,
            task_id=Workspace.objects.filter(pk=workspace_id).values("current_task_id")[
                :1
            ],
            phase__in={"intervention", "attention_required"},
        ).exists()


def _raise_if_interactions_blocked(workspace: Workspace) -> None:
    """Raise ConflictError while persisted lifecycle state blocks live work."""
    if workspace.active_operation == "capturing_image":
        raise ConflictError("Workspace is currently capturing image")
    if workspace.active_operation in {"resetting", "updating"}:
        raise ConflictError(f"Workspace is currently {workspace.active_operation}")
    if workspace.current_task_id and not workspace.active_operation:
        raise ConflictError(
            "Workspace recovery is waiting for the runner to verify its state"
        )
    if workspace.status == "failed":
        raise ConflictError(
            "Workspace runtime is unavailable; reset or delete the workspace"
        )


class WorkspaceAdmissionRepository:
    """Lock-ordered admission checks on persisted workspace lifecycle state."""

    @staticmethod
    def ensure_interactions_available(workspace_id: uuid.UUID) -> None:
        """Guard live chat access using persisted state, not cached relations.

        Saved history readers deliberately do not call this guard.
        """
        _raise_if_interactions_blocked(Workspace.objects.get(id=workspace_id))

    @staticmethod
    def interaction_target(
        workspace_id: uuid.UUID, *, fenced: bool = True
    ) -> Workspace | None:
        """Read a workspace with its runner and apply the live interaction fence.

        One query serves the fence, the routing target of a live runner call
        and the guest OS of the workspace image. ``fenced=False`` skips only
        the fence. Returns None when the workspace is gone.

        Every live call reads this, so it loads no other fields: they would
        cost a query of their own, which async callers cannot make.
        """
        workspace = (
            Workspace.objects.select_related("runner", "base_image_instance")
            .only(
                "status",
                "active_operation",
                "current_task",
                "desktop_width",
                "desktop_height",
                "runner__sid",
                "runner__status",
                "base_image_instance__guest_os",
            )
            .filter(id=workspace_id)
            .first()
        )
        if workspace is not None and fenced:
            _raise_if_interactions_blocked(workspace)
        return workspace

    @staticmethod
    def admit_run(
        workspace_id: uuid.UUID,
        *,
        scheduled: bool,
        reserve: Callable[[], bool],
    ) -> bool:
        """Run *reserve* under runner then workspace write locks.

        The workspace row serializes the short admission transaction. A
        scheduled launch also requires a running workspace without a lifecycle
        operation and returns False otherwise. The interaction fence raises
        ConflictError before *reserve* runs.
        """
        with transaction.atomic():
            # Acquire the workspace write lock before reading eligibility. This
            # serializes scheduled/manual launch admission across all sessions,
            # including on SQLite where select_for_update() is unavailable.
            runner_id = Workspace.objects.values_list("runner_id", flat=True).get(
                id=workspace_id
            )
            lock_runner(runner_id)
            workspace_query = Workspace.objects.filter(id=workspace_id)
            if scheduled:
                workspace_query = workspace_query.filter(
                    status="running",
                    active_operation__isnull=True,
                )
            reserved_workspace = workspace_query.update(updated_at=F("updated_at"))
            if not reserved_workspace:
                return False
            WorkspaceAdmissionRepository.ensure_interactions_available(workspace_id)
            return reserve()

    @staticmethod
    def run_locked(workspace_id: uuid.UUID, action: Callable[[], bool]) -> bool:
        """Run *action* under runner then workspace row locks.

        Shares admission's serialization without applying the interaction
        fence. Returns False without calling *action* when the workspace is
        missing.
        """
        runner_id = (
            Workspace.objects.filter(pk=workspace_id)
            .values_list("runner_id", flat=True)
            .first()
        )
        if runner_id is None:
            return False
        with transaction.atomic():
            lock_runner(runner_id)
            Workspace.objects.select_for_update().get(pk=workspace_id)
            return action()
