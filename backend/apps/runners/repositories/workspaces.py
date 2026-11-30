"""Workspace rows: lookups, status, credentials, sizes and deletion marks."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, NamedTuple

from django.db import connection, transaction
from django.db.models import F, OuterRef, Q, QuerySet, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.licensing.repositories import WindowsWorkspaceLicenseRepository

from ..desktop import DEFAULT_DESKTOP_HEIGHT, DEFAULT_DESKTOP_WIDTH
from ..disk_usage import WorkspaceDiskUsage
from ..enums import (
    RunnerStatus,
    TaskStatus,
    TaskType,
    WorkspaceOperation,
    WorkspaceStatus,
)
from ..locking import lock_runner
from ..models.images import ImageInstance
from ..models.runners import Runner
from ..models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    Task,
    Workspace,
    WorkspaceRecreateRequest,
)
from .workspace_operations import WorkspaceOperationRepository


class WorkspaceLaunchState(NamedTuple):
    """Committed lifecycle facts checked before unattended work starts.

    Every field keeps its default when the workspace no longer exists.
    """

    status: str | None = None
    active_operation: str | None = None
    runner_status: str | None = None
    owner_is_active: bool = False
    current_task_id: uuid.UUID | None = None


class WorkspaceRepository:
    """Data access for Workspace records."""

    @staticmethod
    def get_by_id(workspace_id: uuid.UUID, *, lock: bool = False) -> Workspace | None:
        """Fetch a workspace by ID, optionally acquiring a row lock."""
        queryset = Workspace.objects.filter(id=workspace_id)
        if lock:
            # Keep the workspace row locked without locking nullable related
            # rows pulled in by select_related (e.g. created_by).
            if connection.features.has_select_for_update_of:
                queryset = queryset.select_for_update(of=("self",))
            else:
                queryset = queryset.select_for_update()
        return (
            queryset.select_related(
                "runner",
                "runner__organization",
                "created_by",
                "base_image_instance",
                "base_image_instance__origin_definition",
            )
            .prefetch_related("credentials__service")
            .first()
        )

    @staticmethod
    def get_runner_id(workspace_id: uuid.UUID) -> uuid.UUID | None:
        """Return the owning runner id, or None when the workspace is missing.

        Lightweight lookup for harness reply authorization — avoids the
        related-object graph loaded by :meth:`get_by_id`.
        """
        return (
            Workspace.objects.filter(id=workspace_id)
            .values_list("runner_id", flat=True)
            .first()
        )

    @staticmethod
    def get_launch_state(workspace_id: uuid.UUID) -> WorkspaceLaunchState:
        """Return the committed lifecycle facts in one lightweight read."""
        row = (
            Workspace.objects.filter(id=workspace_id)
            .values_list(
                "status",
                "active_operation",
                "runner__status",
                "created_by__is_active",
                "current_task_id",
            )
            .first()
        )
        return WorkspaceLaunchState(*row) if row else WorkspaceLaunchState()

    @staticmethod
    def is_created_by(
        workspace_id: uuid.UUID, *, user_id: int, organization_id: uuid.UUID
    ) -> bool:
        """Return whether *user_id* created the workspace in *organization_id*."""
        return Workspace.objects.filter(
            id=workspace_id,
            runner__organization_id=organization_id,
            created_by_id=user_id,
        ).exists()

    @staticmethod
    def list_all() -> QuerySet[Workspace]:
        """Return all workspaces."""
        return Workspace.objects.select_related(
            "runner",
            "runner__organization",
            "base_image_instance",
            "base_image_instance__origin_definition",
        ).prefetch_related("credentials__service")

    @staticmethod
    def list_by_runner(runner_id: uuid.UUID) -> QuerySet[Workspace]:
        """Return all workspaces for a specific runner."""
        return (
            Workspace.objects.filter(runner_id=runner_id)
            .select_related(
                "runner",
                "runner__organization",
                "base_image_instance",
                "base_image_instance__origin_definition",
            )
            .prefetch_related("credentials__service")
        )

    @staticmethod
    def ids_for_runner(runner_id: uuid.UUID) -> set[str]:
        """Return the IDs of all workspaces hosted by a runner."""
        return {
            str(workspace_id)
            for workspace_id in Workspace.objects.filter(
                runner_id=runner_id
            ).values_list("id", flat=True)
        }

    @staticmethod
    def list_for_scope(
        *,
        runner_id: uuid.UUID | None = None,
        organization_id: uuid.UUID | None = None,
        user: Any = None,
        exclude_statuses: tuple[str, ...] = (),
    ) -> list[Workspace]:
        """Read workspaces with optional owner/status filters, newest first.

        Runner and organization scopes apply together. Materialize the
        complete query here so callers do not need queryset operations.
        """
        if runner_id:
            query = WorkspaceRepository.list_by_runner(runner_id)
            if organization_id:
                query = query.filter(runner__organization_id=organization_id)
        elif organization_id:
            query = WorkspaceRepository.list_by_organization(organization_id)
        else:
            query = WorkspaceRepository.list_all()
        if user is not None:
            query = query.filter(created_by=user)
        if exclude_statuses:
            query = query.exclude(status__in=exclude_statuses)
        return list(query)

    @staticmethod
    def create(
        *,
        workspace_id: uuid.UUID,
        runner: Runner,
        name: str,
        base_image_instance: ImageInstance,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
        desktop_width: int | None = None,
        desktop_height: int | None = None,
        repos: list[str] | None = None,
        created_by=None,
    ) -> Workspace:
        """Create a new workspace record."""

        workspace = Workspace.objects.create(
            id=workspace_id,
            runner=runner,
            name=name,
            qemu_vcpus=qemu_vcpus,
            qemu_memory_mb=qemu_memory_mb,
            qemu_disk_size_gb=qemu_disk_size_gb,
            desktop_width=(
                DEFAULT_DESKTOP_WIDTH if desktop_width is None else desktop_width
            ),
            desktop_height=(
                DEFAULT_DESKTOP_HEIGHT if desktop_height is None else desktop_height
            ),
            base_image_instance=base_image_instance,
            repos=list(repos or []),
            status=WorkspaceStatus.CREATING,
            active_operation=WorkspaceOperation.CREATING,
            created_by=created_by,
        )
        workspace.last_activity_at = workspace.created_at
        workspace.save(update_fields=["last_activity_at"])
        return workspace

    @staticmethod
    def list_attached_credentials(workspace_id: uuid.UUID) -> list[Any]:
        """Return workspace credential rows with their service metadata."""
        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            return []
        return list(workspace.credentials.all().select_related("service"))

    @staticmethod
    def set_credentials(workspace: Workspace, credentials: list) -> Workspace:
        """Replace the attachment relation without claiming on-disk state."""
        workspace.credentials.set(credentials)
        workspace.save(update_fields=["updated_at"])
        cache = getattr(workspace, "_prefetched_objects_cache", None)
        if cache is not None:
            cache.pop("credentials", None)
        return workspace

    @staticmethod
    def replace_configuration(
        workspace: Workspace,
        *,
        name: str | None,
        credentials: list | None,
        qemu_values: tuple | None = None,
        desktop_values: tuple | None = None,
    ) -> None:
        """Write workspace-owned configuration after service validation."""
        if name is not None:
            workspace.name = name
            workspace.save(update_fields=["name", "updated_at"])
        if credentials is not None:
            workspace.credentials.set(credentials)
        if qemu_values is not None:
            (
                workspace.qemu_vcpus,
                workspace.qemu_memory_mb,
                workspace.qemu_disk_size_gb,
            ) = qemu_values
            workspace.save(
                update_fields=[
                    "qemu_vcpus",
                    "qemu_memory_mb",
                    "qemu_disk_size_gb",
                    "updated_at",
                ]
            )
        if desktop_values is not None:
            workspace.desktop_width, workspace.desktop_height = desktop_values
            workspace.save(
                update_fields=["desktop_width", "desktop_height", "updated_at"]
            )

    @staticmethod
    def mark_configuration_updated(workspace: Workspace) -> None:
        """Touch configuration metadata and invalidate cached credential relations."""
        workspace.save(update_fields=["updated_at"])
        cache = getattr(workspace, "_prefetched_objects_cache", None)
        if cache is not None:
            cache.pop("credentials", None)

    @staticmethod
    def touch_activity(
        workspace: Workspace,
        *,
        at=None,
    ) -> Workspace:
        """Update the workspace activity timestamp without changing its status."""
        activity_at = at or timezone.now()
        workspace.last_activity_at = activity_at
        workspace.updated_at = activity_at
        workspace.save(update_fields=["last_activity_at", "updated_at"])
        return workspace

    @staticmethod
    def list_by_organization(organization_id: uuid.UUID) -> QuerySet[Workspace]:
        """Return all workspaces for runners in a specific organization."""
        return (
            Workspace.objects.filter(runner__organization_id=organization_id)
            .select_related(
                "runner",
                "runner__organization",
                "base_image_instance",
                "base_image_instance__origin_definition",
            )
            .prefetch_related("credentials__service")
        )

    @staticmethod
    def list_ids_for_credential(
        credential_id: uuid.UUID,
    ) -> list[uuid.UUID]:
        """Return workspace IDs with *credential_id* attached (org-agnostic)."""
        return list(
            Workspace.objects.filter(credentials__id=credential_id).values_list(
                "id", flat=True
            )
        )

    @staticmethod
    def list_by_user(user_id: int) -> QuerySet[Workspace]:
        """Return all workspaces created by a specific user."""
        return (
            Workspace.objects.filter(created_by_id=user_id)
            .select_related(
                "runner",
                "runner__organization",
                "base_image_instance",
                "base_image_instance__origin_definition",
            )
            .prefetch_related("credentials__service")
        )

    @staticmethod
    def update_status(
        workspace: Workspace,
        status: WorkspaceStatus,
    ) -> Workspace:
        """Update a workspace's status."""
        workspace.status = status
        workspace.save(update_fields=["status", "updated_at"])
        return workspace

    @staticmethod
    def reconcile_heartbeat_status(
        workspace: Workspace, status: str, *, runner_sid: str
    ) -> bool:
        """Apply an observation only while its workspace snapshot is still idle.

        Lifecycle results and deletion can commit after the heartbeat's list
        query. Compare both state and version so that even a stop/resume cycle
        returning to the same status cannot be overwritten by that old scan.
        """
        now = timezone.now()
        with transaction.atomic():
            changed = Workspace.objects.filter(
                pk=workspace.id,
                status=workspace.status,
                updated_at=workspace.updated_at,
                current_task_id__isnull=True,
                active_operation__isnull=True,
                runner_id__in=Runner.objects.filter(
                    pk=workspace.runner_id, sid=runner_sid
                ).values("pk"),
            ).update(status=status, updated_at=now)
            if changed and status == WorkspaceStatus.DELETED:
                # The runner observed the VM gone: its Windows license is free.
                WindowsWorkspaceLicenseRepository.release(workspace.id)
        if changed:
            workspace.status = status
            workspace.updated_at = now
        return bool(changed)

    @staticmethod
    def list_provisioned_ids(workspace_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Return workspaces whose latest create or remove was a completed create.

        A failed create, reset or removal can leave a partial guest behind, so
        only a successful latest provisioning makes an observed guest usable.
        """
        if not workspace_ids:
            return set()
        creates = [
            TaskType.CREATE_WORKSPACE,
            TaskType.CREATE_WORKSPACE_FROM_IMAGE_ARTIFACT,
        ]
        latest = Task.objects.filter(
            workspace_id=OuterRef("pk"),
            type__in=[*creates, TaskType.REMOVE_WORKSPACE],
        ).order_by("-created_at", "-id")
        return set(
            Workspace.objects.filter(pk__in=workspace_ids)
            .annotate(
                provisioning_type=Subquery(latest.values("type")[:1]),
                provisioning_status=Subquery(latest.values("status")[:1]),
            )
            .filter(
                provisioning_type__in=creates,
                provisioning_status=TaskStatus.COMPLETED,
            )
            .values_list("pk", flat=True)
        )

    @staticmethod
    def update_credentials_present(
        workspace: Workspace,
        credentials_present: bool,
    ) -> Workspace:
        """Persist whether credential material is currently on workspace disk."""
        workspace.credentials_present = credentials_present
        workspace.save(update_fields=["credentials_present", "updated_at"])
        return workspace

    @staticmethod
    def update_active_operation(
        workspace: Workspace,
        active_operation: WorkspaceOperation | None,
    ) -> Workspace:
        """Update the currently active blocking operation for a workspace."""
        workspace.active_operation = WorkspaceOperationRepository.project(
            workspace.id, active_operation
        )
        workspace.save(update_fields=["active_operation", "updated_at"])
        return workspace

    @staticmethod
    def claim_auto_stop(
        workspace_id: uuid.UUID,
        *,
        idle_before: datetime,
        expected_timeout_minutes: int,
        has_busy_agent: Callable[[uuid.UUID], bool],
    ) -> Workspace | None:
        """Atomically claim an idle workspace for an inactivity stop.

        The service supplies the policy-derived cutoff and the harness busy
        check. Under the same row lock used by scheduled admission, verify the
        workspace is still running/idle and the configured timeout has not
        changed, then claim STOPPING. Returning None means state changed
        before the claim.
        """
        with transaction.atomic():
            identity = (
                Workspace.objects.filter(pk=workspace_id).values("runner_id").first()
            )
            if identity is None:
                return None
            lock_runner(identity["runner_id"])
            workspace = (
                Workspace.objects.select_for_update().filter(id=workspace_id).first()
            )
            if workspace is None:
                return None
            timeout = (
                Workspace.objects.filter(id=workspace_id)
                .values_list(
                    "runner__organization__workspace_auto_stop_timeout_minutes",
                    flat=True,
                )
                .first()
            )
            runner_status = (
                Workspace.objects.filter(id=workspace_id)
                .values_list("runner__status", flat=True)
                .first()
            )
            has_busy_session = has_busy_agent(workspace_id)
            if (
                workspace.status != WorkspaceStatus.RUNNING
                or workspace.active_operation is not None
                or workspace.current_task_id is not None
                or has_busy_session
                or runner_status != RunnerStatus.ONLINE
                or workspace.last_activity_at is None
                or workspace.last_activity_at > idle_before
                or timeout != expected_timeout_minutes
                or timeout is None
                or timeout <= 0
            ):
                return None
            workspace.active_operation = WorkspaceOperation.STOPPING
            workspace.save(update_fields=["active_operation", "updated_at"])
            return WorkspaceRepository.get_by_id(workspace_id)

    @staticmethod
    def clear_auto_stop_claim(workspace_id: uuid.UUID) -> None:
        """Clear an auto-stop claim after task creation/dispatch failure."""
        Workspace.objects.filter(
            id=workspace_id,
            active_operation=WorkspaceOperation.STOPPING,
        ).update(active_operation=None, updated_at=timezone.now())

    @staticmethod
    def update_qemu_resources(
        workspace: Workspace,
        *,
        qemu_vcpus: int,
        qemu_memory_mb: int,
        qemu_disk_size_gb: int,
    ) -> Workspace:
        """Persist QEMU workspace resource settings."""
        workspace.qemu_vcpus = qemu_vcpus
        workspace.qemu_memory_mb = qemu_memory_mb
        workspace.qemu_disk_size_gb = qemu_disk_size_gb
        workspace.save(
            update_fields=[
                "qemu_vcpus",
                "qemu_memory_mb",
                "qemu_disk_size_gb",
                "updated_at",
            ]
        )
        return workspace

    @staticmethod
    def update_disk_usage(
        runner_id: uuid.UUID,
        usages: Mapping[uuid.UUID, WorkspaceDiskUsage],
    ) -> list[uuid.UUID]:
        """Persist observed filesystem usage for workspaces of *runner_id*.

        Reports for workspaces owned by other runners are ignored. Returns
        the IDs of the updated workspaces.
        """
        workspaces = list(
            Workspace.objects.filter(runner_id=runner_id, id__in=usages).only("id")
        )
        for workspace in workspaces:
            usage = usages[workspace.id]
            workspace.disk_used_bytes = usage.used_bytes
            workspace.disk_free_bytes = usage.free_bytes
            workspace.disk_total_bytes = usage.total_bytes
            workspace.disk_usage_observed_at = usage.observed_at
        Workspace.objects.bulk_update(
            workspaces,
            [
                "disk_used_bytes",
                "disk_free_bytes",
                "disk_total_bytes",
                "disk_usage_observed_at",
            ],
        )
        return [workspace.id for workspace in workspaces]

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
                    WorkspaceRepository._resource_commands()
                    .filter(task__workspace_id=OuterRef("pk"))
                    .values("payload")[:1]
                ),
                capacity_status=Subquery(
                    WorkspaceRepository._resource_commands()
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
                    TaskType.CREATE_WORKSPACE_FROM_IMAGE_ARTIFACT,
                    TaskType.RESUME_WORKSPACE,
                ],
                task__status=TaskStatus.COMPLETED,
            )
        ).order_by("-task__created_at", "-task_id")

    @staticmethod
    def last_resource_command(workspace_id: uuid.UUID) -> dict:
        """Read the latest sizing reservation or confirmed startup for a guest."""
        return (
            WorkspaceRepository._resource_commands()
            .filter(task__workspace_id=workspace_id)
            .values("payload", "task__status")
            .first()
            or {}
        )

    @staticmethod
    def mark_pending_deletion(workspace_id: uuid.UUID) -> None:
        """Mark workspace as pending deletion (runner offline)."""
        requested_at = timezone.now()
        Workspace.objects.filter(id=workspace_id).update(
            status=WorkspaceStatus.PENDING_DELETION,
            active_operation=None,
            delete_requested_at=Coalesce("delete_requested_at", Value(requested_at)),
            delete_last_error="",
        )

    @staticmethod
    def mark_deleting(workspace_id: uuid.UUID) -> None:
        """Mark workspace as actively being deleted by runner."""
        now = timezone.now()
        Workspace.objects.filter(id=workspace_id).update(
            status=WorkspaceStatus.DELETING,
            active_operation=WorkspaceOperation.REMOVING,
            delete_requested_at=Coalesce("delete_requested_at", Value(now)),
            delete_started_at=now,
            delete_last_error="",
            delete_attempt_count=F("delete_attempt_count") + 1,
        )

    @staticmethod
    def mark_deleted(workspace_id: uuid.UUID) -> None:
        """Mark workspace as fully deleted after runner confirmation.

        The confirmed deletion also frees the workspace's Windows license.
        """
        with transaction.atomic():
            Workspace.objects.filter(id=workspace_id).update(
                status=WorkspaceStatus.DELETED,
                active_operation=None,
                delete_confirmed_at=timezone.now(),
            )
            WindowsWorkspaceLicenseRepository.release(workspace_id)

    @staticmethod
    def mark_delete_failed(workspace_id: uuid.UUID, *, error: str = "") -> None:
        """Mark workspace deletion as failed."""
        Workspace.objects.filter(id=workspace_id).update(
            status=WorkspaceStatus.DELETE_FAILED,
            active_operation=None,
            delete_last_error=error,
        )
