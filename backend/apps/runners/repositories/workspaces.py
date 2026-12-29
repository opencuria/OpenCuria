"""Workspace rows: lookups, status, credentials, sizes and deletion marks."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, NamedTuple

from django.db import transaction
from django.db.models import F, OuterRef, Q, QuerySet, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.licensing.repositories import WindowsWorkspaceLicenseRepository
from apps.runners.domain.desktop import DEFAULT_DESKTOP_HEIGHT, DEFAULT_DESKTOP_WIDTH
from apps.runners.enums import RunnerStatus, TaskStatus, TaskType
from apps.runners.models.images import ImageInstance
from apps.runners.models.runners import RUNNER_PRESENCE_FIELDS, Runner
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.disk_usage import WorkspaceDiskUsage
from apps.runners.repositories.locking import lock_runner
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing

from .workspace_operations import WorkspaceOperationRepository

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.credentials.models import Credential

#: QEMU resources of a workspace: vCPUs, memory (MiB) and disk size (GiB).
QemuResources = tuple[int, int, int]
#: Desktop framebuffer geometry: width and height in pixels.
DesktopGeometry = tuple[int, int]


@dataclass(frozen=True)
class NewWorkspace:
    """A workspace row to create on a runner from one image version."""

    workspace_id: uuid.UUID
    runner: Runner
    organization_id: uuid.UUID
    name: str
    base_image_instance: ImageInstance
    qemu_vcpus: int
    qemu_memory_mb: int
    qemu_disk_size_gb: int
    desktop_width: int = DEFAULT_DESKTOP_WIDTH
    desktop_height: int = DEFAULT_DESKTOP_HEIGHT
    created_by: User | None = None


class WorkspaceLaunchState(NamedTuple):
    """Committed lifecycle facts checked before unattended work starts.

    Every field keeps its default when the workspace no longer exists.
    """

    status: str | None = None
    active_operation: str | None = None
    runner_available: bool = False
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
            queryset = queryset.select_for_update(of=("self",))
        return (
            queryset.select_related(
                "runner",
                "organization",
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
        workspace = (
            Workspace.objects.select_related("runner", "created_by")
            .only(
                "status",
                "active_operation",
                "current_task",
                "created_by__is_active",
                *RUNNER_PRESENCE_FIELDS,
            )
            .filter(id=workspace_id)
            .first()
        )
        if workspace is None:
            return WorkspaceLaunchState()
        return WorkspaceLaunchState(
            status=workspace.status,
            active_operation=workspace.active_operation,
            runner_available=workspace.runner.takes_work(now=timezone.now()),
            owner_is_active=workspace.created_by.is_active,
            current_task_id=workspace.current_task_id,
        )

    @staticmethod
    def sharing_facts(
        workspace_id: uuid.UUID, *, organization_id: uuid.UUID, member_id: int
    ) -> tuple[int, str] | None:
        """Return the owner and sharing level of a workspace in the organization.

        None also when *member_id* is no active member of the organization.
        """
        return (
            Workspace.objects.filter(
                id=workspace_id,
                organization_id=organization_id,
                organization__memberships__user_id=member_id,
                organization__memberships__user__is_active=True,
            )
            .values_list("created_by_id", "sharing")
            .first()
        )

    @staticmethod
    def list_sharing_facts(
        organization_id: uuid.UUID,
    ) -> list[tuple[uuid.UUID, int | None, str]]:
        """Return the id, owner and sharing level of the organization's workspaces."""
        return list(
            Workspace.objects.filter(organization_id=organization_id)
            .order_by()
            .values_list("id", "created_by_id", "sharing")
        )

    @staticmethod
    def set_sharing(workspace: Workspace, sharing: str) -> Workspace:
        """Store how far the owner shares the workspace."""
        workspace.sharing = sharing
        workspace.save(update_fields=["sharing", "updated_at"])
        return workspace

    @staticmethod
    def list_all() -> QuerySet[Workspace]:
        """Return all workspaces."""
        return Workspace.objects.select_related(
            "runner",
            "organization",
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
                "organization",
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
        visible_to: User | None = None,
        exclude_statuses: tuple[str, ...] = (),
    ) -> list[Workspace]:
        """Read workspaces with optional viewer/status filters, newest first.

        *visible_to* keeps the user's own workspaces and those shared with the
        members of their organization (the caller checks the membership).
        Runner and organization scopes apply together. Materialize the
        complete query here so callers do not need queryset operations.
        """
        if runner_id:
            query = WorkspaceRepository.list_by_runner(runner_id)
            if organization_id:
                query = query.filter(organization_id=organization_id)
        elif organization_id:
            query = WorkspaceRepository.list_by_organization(organization_id)
        else:
            query = WorkspaceRepository.list_all()
        if visible_to is not None:
            query = query.filter(
                Q(created_by=visible_to) | ~Q(sharing=WorkspaceSharing.PRIVATE)
            ).select_related("created_by")
        if exclude_statuses:
            query = query.exclude(status__in=exclude_statuses)
        return list(query)

    @staticmethod
    def create(new: NewWorkspace) -> Workspace:
        """Create a new workspace record."""
        workspace = Workspace.objects.create(
            id=new.workspace_id,
            runner=new.runner,
            organization_id=new.organization_id,
            name=new.name,
            qemu_vcpus=new.qemu_vcpus,
            qemu_memory_mb=new.qemu_memory_mb,
            qemu_disk_size_gb=new.qemu_disk_size_gb,
            desktop_width=new.desktop_width,
            desktop_height=new.desktop_height,
            base_image_instance=new.base_image_instance,
            status=WorkspaceStatus.CREATING,
            active_operation=WorkspaceOperation.CREATING,
            created_by=new.created_by,
        )
        workspace.last_activity_at = workspace.created_at
        workspace.save(update_fields=["last_activity_at"])
        return workspace

    @staticmethod
    def list_attached_credentials(workspace_id: uuid.UUID) -> list[Credential]:
        """Return workspace credential rows with their service metadata."""
        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            return []
        return list(workspace.credentials.all().select_related("service"))

    @staticmethod
    def set_credentials(
        workspace: Workspace, credentials: list[Credential]
    ) -> Workspace:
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
        credentials: list[Credential] | None,
        qemu_values: QemuResources | None = None,
        desktop_values: DesktopGeometry | None = None,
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
        at: datetime | None = None,
    ) -> Workspace:
        """Update the workspace activity timestamp without changing its status."""
        activity_at = at or timezone.now()
        workspace.last_activity_at = activity_at
        workspace.updated_at = activity_at
        workspace.save(update_fields=["last_activity_at", "updated_at"])
        return workspace

    @staticmethod
    def list_by_organization(organization_id: uuid.UUID) -> QuerySet[Workspace]:
        """Return all workspaces of an organization, on whichever runner."""
        return (
            Workspace.objects.filter(organization_id=organization_id)
            .select_related(
                "runner",
                "organization",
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
                "organization",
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
            if changed and status == WorkspaceStatus.DELETED.value:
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
            TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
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
    def update_credentials_present(workspace: Workspace, *, present: bool) -> Workspace:
        """Persist whether credential material is currently on workspace disk."""
        workspace.credentials_present = present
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
                    "organization__workspace_auto_stop_timeout_minutes",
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
            if not _idle_since(workspace, idle_before) or has_busy_session:
                return None
            if runner_status != RunnerStatus.ONLINE:
                return None
            if timeout is None or timeout <= 0 or timeout != expected_timeout_minutes:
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


def _idle_since(workspace: Workspace, idle_before: datetime) -> bool:
    """Tell whether a running workspace has been idle and unclaimed since a time."""
    return (
        workspace.status == WorkspaceStatus.RUNNING.value
        and workspace.active_operation is None
        and workspace.current_task_id is None
        and workspace.last_activity_at <= idle_before
    )
