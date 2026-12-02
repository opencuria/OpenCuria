"""Runner capacity reservations of workspaces and their lifecycle commands."""

from __future__ import annotations

import uuid

from django.db.models import OuterRef, Q, QuerySet, Subquery

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Workspace,
    WorkspaceRecreateRequest,
)
from common.workspace_lifecycle import WorkspaceStatus


class WorkspaceCapacityRepository:
    """Read the resources each workspace reserves on its runner."""

    @staticmethod
    def list_reserved_qemu_by_runner(
        runner_id: uuid.UUID, *, include_retained_disk: bool = False
    ) -> list[Workspace]:
        """Read active capacity and reservations, including ambiguous outcomes.

        Parent workflows retain their reservation between children. Runtime
        observations distinguish an absent failed guest from preserved resources.
        Stopped guests release compute but retain their physical disk reservation.
        """
        captures = CaptureRequest.objects.exclude(
            phase__in=["completed", "failed"]
        ).values("workspace_id")
        recreates = WorkspaceRecreateRequest.objects.exclude(
            phase__in=["completed", "failed"]
        ).values("workspace_id")
        retained = [WorkspaceStatus.FAILED, WorkspaceStatus.DELETE_FAILED]
        if include_retained_disk:
            retained.extend(
                [
                    WorkspaceStatus.STOPPED,
                    WorkspaceStatus.PENDING_DELETION,
                    WorkspaceStatus.DELETING,
                ]
            )
        rows = list(
            Workspace.objects.filter(runner_id=runner_id)
            .filter(
                Q(
                    status__in=[
                        WorkspaceStatus.RUNNING,
                        WorkspaceStatus.CREATING,
                        *retained,
                    ]
                )
                | Q(current_task_id__isnull=False)
                | Q(pk__in=captures)
                | Q(pk__in=recreates)
            )
            .exclude(status=WorkspaceStatus.DELETED)
            .annotate(
                capacity_observation=Subquery(
                    LifecycleCommand.objects.filter(
                        task__workspace_id=OuterRef("pk"),
                    )
                    .order_by("-task__created_at", "-task_id")
                    .values("payload___observed_workspace_status")[:1]
                ),
                capacity_payload=Subquery(
                    WorkspaceCapacityRepository._resource_commands()
                    .filter(task__workspace_id=OuterRef("pk"))
                    .values("payload")[:1]
                ),
                capacity_status=Subquery(
                    WorkspaceCapacityRepository._resource_commands()
                    .filter(task__workspace_id=OuterRef("pk"))
                    .values("task__status")[:1]
                ),
            )
            .only(
                "id",
                "status",
                "current_task_id",
                "active_operation",
                "qemu_vcpus",
                "qemu_memory_mb",
                "qemu_disk_size_gb",
            )
        )
        return [
            row
            for row in rows
            if row.status not in {WorkspaceStatus.FAILED, WorkspaceStatus.DELETE_FAILED}
            or row.current_task_id
            or row.active_operation
            or row.capacity_observation
            not in (
                {"absent"} if include_retained_disk else {"absent", "stopped", "exited"}
            )
        ]

    @staticmethod
    def _resource_commands() -> QuerySet:
        """Read sizing changes that reserve or confirm actual guest resources."""
        return LifecycleCommand.objects.filter(
            Q(task__type=TaskType.UPDATE_WORKSPACE)
            | Q(
                task__type__in=[
                    TaskType.CREATE_WORKSPACE,
                    TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
                    TaskType.RESUME_WORKSPACE,
                ],
                task__status=TaskStatus.COMPLETED,
            )
        ).order_by("-task__created_at", "-task_id")

    @staticmethod
    def last_resource_command(workspace_id: uuid.UUID) -> dict:
        """Read the latest sizing reservation or confirmed startup for a guest."""
        return (
            WorkspaceCapacityRepository._resource_commands()
            .filter(task__workspace_id=workspace_id)
            .values("payload", "task__status")
            .first()
            or {}
        )
