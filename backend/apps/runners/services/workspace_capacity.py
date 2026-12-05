"""Capacity admission shared by workspace creation and lifecycle workflows."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.enums import TaskType
from apps.runners.exceptions import RunnerOfflineError, WorkspaceStateError
from apps.runners.repositories.capacity import WorkspaceCapacityRepository
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from apps.runners.repositories.runners import RunnerRepository
from apps.runners.repositories.workspace_configuration import (
    WorkspaceConfigurationRepository,
)
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.windows_activation import LicensedWorkspaceView
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus

from .qemu_resources import resolve_qemu_resources

if TYPE_CHECKING:
    from apps.runners.models.workspaces import Task, Workspace


class WorkspaceCapacityService:
    """Reserve resources until runtime outcomes and parent workflows are known."""

    @staticmethod
    def previous_resources(workspace: Workspace) -> dict[str, int]:
        """Keep pre-update sizing until the runner confirms a new configuration."""
        command = WorkspaceCapacityRepository.last_resource_command(workspace.id)
        return {
            name: WorkspaceCapacityService._reserved_value(
                workspace,
                name,
                command.get("payload", {}),
                command.get("task__status"),
            )
            for name in ("vcpus", "memory_mb", "disk_size_gb")
        }

    @staticmethod
    def _reserved_value(
        workspace: Workspace,
        name: str,
        payload: dict,
        status: str | None,
    ) -> int:
        """Retain physical disk bounds and unresolved pre-update resource sizes."""
        previous = (
            payload.get("_previous_qemu_resources", {}) if status != "completed" else {}
        )
        return max(
            getattr(workspace, f"qemu_{name}"),
            previous.get(name, 0),
            (payload.get("qemu_disk_size_gb") or 0) if name == "disk_size_gb" else 0,
        )

    @staticmethod
    def ensure(
        runner_id: uuid.UUID,
        *,
        vcpus: int | None,
        memory_mb: int | None,
        disk_size_gb: int | None,
        exclude_workspace_id: uuid.UUID | None = None,
        reserve_compute: bool = True,
    ) -> None:
        """Check committed reservations; allocation callers hold the runner lock.

        A preflight may also call this method, but only the check inside the
        allocation transaction authorizes consuming additional capacity.
        """
        runner = RunnerRepository.get_by_id(runner_id)
        vcpus, memory_mb, disk_size_gb = resolve_qemu_resources(
            runner=runner,
            qemu_vcpus=vcpus,
            qemu_memory_mb=memory_mb,
            qemu_disk_size_gb=disk_size_gb,
        )
        dimensions = (
            ("vcpus", vcpus, "vCPU", ""),
            ("memory_mb", memory_mb, "RAM", " MiB"),
            ("disk_size_gb", disk_size_gb, "disk", " GiB"),
        )
        if all(
            getattr(runner, f"qemu_max_active_{name}") is None
            for name, *_ in dimensions
        ):
            return
        for name, requested, label, unit in dimensions:
            if not reserve_compute and name != "disk_size_gb":
                continue
            limit = getattr(runner, f"qemu_max_active_{name}")
            if limit is None:
                continue
            workspaces = WorkspaceCapacityRepository.list_reserved_qemu_by_runner(
                runner_id, include_retained_disk=name == "disk_size_gb"
            )
            total = requested + sum(
                WorkspaceCapacityService._reserved_value(
                    workspace,
                    name,
                    workspace.capacity_payload or {},
                    workspace.capacity_status,
                )
                for workspace in workspaces
                if workspace.id != exclude_workspace_id
            )
            if total > limit:
                raise ConflictError(
                    f"Runner active {label} limit exceeded ({total}/{limit}{unit})"
                )

    @staticmethod
    def resume(workspace_id: uuid.UUID, task_id: uuid.UUID) -> tuple[Workspace, Task]:
        """Recheck capacity and stopped state while reserving the resume task."""
        with WorkspaceConfigurationRepository.updating(workspace_id) as workspace:
            if workspace.current_task_id or workspace.active_operation:
                raise ConflictError("Workspace has an unresolved lifecycle operation")
            if workspace.status != WorkspaceStatus.STOPPED:
                raise WorkspaceStateError("Workspace must be stopped to resume")
            if not workspace.runner.is_online:
                raise RunnerOfflineError(str(workspace.runner_id))
            effective = WorkspaceCapacityService.previous_resources(workspace)
            vcpus, memory_mb, disk_size_gb = resolve_qemu_resources(
                runner=workspace.runner,
                qemu_vcpus=None,
                qemu_memory_mb=None,
                qemu_disk_size_gb=None,
                current=(
                    effective["vcpus"],
                    effective["memory_mb"],
                    effective["disk_size_gb"],
                ),
                guest_os=workspace.guest_os,
            )
            WorkspaceCapacityService.ensure(
                workspace.runner_id,
                vcpus=vcpus,
                memory_mb=memory_mb,
                disk_size_gb=disk_size_gb,
                exclude_workspace_id=workspace.id,
            )
            WindowsLicenseAdmission().admit(LicensedWorkspaceView(workspace))
            workspace = WorkspaceRepository.update_qemu_resources(
                workspace,
                qemu_vcpus=vcpus,
                qemu_memory_mb=memory_mb,
                qemu_disk_size_gb=disk_size_gb,
            )
            task = TaskRepository.create(
                NewTask(
                    task_id=task_id,
                    runner=workspace.runner,
                    workspace=workspace,
                    task_type=TaskType.RESUME_WORKSPACE,
                )
            )
            return workspace, task
