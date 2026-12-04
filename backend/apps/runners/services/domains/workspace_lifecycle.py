"""Admit and dispatch lifecycle operations of existing workspaces."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.domain.desktop import validate_desktop_geometry
from apps.runners.domain.provisioning import disk_size_for
from apps.runners.enums import TaskType
from apps.runners.exceptions import (
    RunnerOfflineError,
    WorkspaceNotFoundError,
    WorkspaceStateError,
)
from apps.runners.repositories.lifecycle import NewTask
from apps.runners.services.qemu_resources import (
    resolve_qemu_resources,
    validate_runner_qemu_limits,
)
from apps.runners.services.recreate import RecreateService
from apps.runners.services.windows_activation import windows_activation_payload
from apps.runners.services.workspace_capacity import WorkspaceCapacityService
from apps.runners.services.workspace_configuration import (
    WorkspaceChanges,
    WorkspaceConfigurationService,
)
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events
from common.utils import generate_uuid
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus

if TYPE_CHECKING:
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.repositories.images import ImageInstanceRepository
    from apps.runners.repositories.lifecycle import TaskRepository
    from apps.runners.repositories.workspaces import (
        WorkspaceLaunchState,
        WorkspaceRepository,
    )
    from apps.runners.services.infra.frontend_bus import FrontendBusService
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.infra.task_dispatch import TaskDispatchService
    from apps.runners.services.ports import HarnessGateway, RunnerTransport

    from .credential_sync import CredentialSyncService
    from .process_state import ProcessStateService

logger = structlog.get_logger(__name__)


def task_workspace_operation(task_type: TaskType) -> WorkspaceOperation | None:
    """Map a task type to a generic blocking workspace operation."""
    return {
        TaskType.CREATE_WORKSPACE: WorkspaceOperation.CREATING,
        TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE: WorkspaceOperation.CREATING,
        TaskType.UPDATE_WORKSPACE: WorkspaceOperation.RESTARTING,
        TaskType.STOP_WORKSPACE: WorkspaceOperation.STOPPING,
        TaskType.RESUME_WORKSPACE: WorkspaceOperation.STARTING,
        TaskType.REMOVE_WORKSPACE: WorkspaceOperation.REMOVING,
        TaskType.CREATE_IMAGE_INSTANCE: WorkspaceOperation.CAPTURING_IMAGE,
    }.get(task_type)


def workspace_operation_label(operation: str | None) -> str:
    """Return a readable operation label for conflict messages."""
    if not operation:
        return "busy"
    return operation.replace("_", " ")


class WorkspaceLifecycleService:
    """Settings, stop, resume, recreate and removal of existing workspaces."""

    def __init__(
        self,
        *,
        image_instances: type[ImageInstanceRepository],
        tasks: type[TaskRepository],
        workspaces: type[WorkspaceRepository],
        credential_sync: CredentialSyncService,
        frontend_bus: FrontendBusService,
        harness: Callable[[], HarnessGateway],
        ownership: OwnershipService,
        process_state: ProcessStateService,
        runner_transport: RunnerTransport,
        task_dispatch: TaskDispatchService,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.image_instances = image_instances
        self.tasks = tasks
        self.workspaces = workspaces
        self.credential_sync = credential_sync
        self.frontend_bus = frontend_bus
        self.harness = harness
        self.ownership = ownership
        self.process_state = process_state
        self.runner_transport = runner_transport
        self.task_dispatch = task_dispatch

    async def touch_workspace_activity(
        self,
        workspace_id: uuid.UUID,
        *,
        at: datetime | None = None,
    ) -> None:
        """Update the workspace last-activity timestamp."""
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            return
        await sync_to_async(self.workspaces.touch_activity)(workspace, at=at)

    def get_workspace_launch_state(
        self, workspace_id: uuid.UUID
    ) -> WorkspaceLaunchState:
        """Return committed lifecycle facts for unattended launch decisions."""
        return self.workspaces.get_launch_state(workspace_id)

    async def update_workspace(
        self,
        workspace_id: uuid.UUID,
        *,
        name: str | None = None,
        credential_ids: list[uuid.UUID] | None = None,
        qemu_vcpus: int | None = None,
        qemu_memory_mb: int | None = None,
        qemu_disk_size_gb: int | None = None,
        desktop_width: int | None = None,
        desktop_height: int | None = None,
        plugin_ids: list[uuid.UUID] | None = None,
        user=None,
        organization_id: uuid.UUID | None = None,
    ) -> Workspace:
        """Validate and atomically persist final workspace configuration.

        ``credential_ids`` replaces the attached credentials (``None`` keeps
        them); they are resolved for ``user`` (default: the workspace owner)
        before anything changes.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        if user is None:
            user = workspace.created_by
        if organization_id is None:
            organization_id = workspace.runner.organization_id
        resolved = (
            await self.credential_sync.resolve_credential_selection(
                credential_ids, user=user, organization_id=organization_id
            )
            if credential_ids is not None
            else None
        )
        self.ownership.ensure_workspace_available(workspace)
        acknowledged_credentials_present = bool(workspace.credentials_present)

        trimmed_name = None
        if name is not None:
            trimmed_name = name.strip()
            if not trimmed_name:
                raise ValueError("Workspace name must not be empty")

        credential_records = resolved.credentials if resolved is not None else None
        needs_disk_sync = False
        if resolved is not None:
            material_changed = await self.credential_sync.material_selection_changed(
                workspace.id, resolved
            )
            needs_disk_sync = workspace.status == WorkspaceStatus.RUNNING and (
                material_changed
                or bool(workspace.credentials_present) != resolved.has_material
            )

        qemu_fields_requested = any(
            value is not None
            for value in (qemu_vcpus, qemu_memory_mb, qemu_disk_size_gb)
        )
        qemu_values = None
        qemu_changed = False
        if qemu_fields_requested:
            if workspace.status not in (
                WorkspaceStatus.RUNNING,
                WorkspaceStatus.STOPPED,
            ):
                raise WorkspaceStateError(
                    f"Workspace '{workspace_id}' is '{workspace.status}', "
                    "must be running or stopped to reconfigure resources"
                )
            runner = workspace.runner
            validate_runner_qemu_limits(runner)
            current = (
                workspace.qemu_vcpus,
                workspace.qemu_memory_mb,
                workspace.qemu_disk_size_gb,
            )
            qemu_values = resolve_qemu_resources(
                runner=runner,
                qemu_vcpus=qemu_vcpus,
                qemu_memory_mb=qemu_memory_mb,
                qemu_disk_size_gb=qemu_disk_size_gb,
                current=current,
                guest_os=workspace.guest_os,
            )
            qemu_changed = current != qemu_values
            if qemu_changed and workspace.status == WorkspaceStatus.RUNNING:
                if not workspace.runner.is_online:
                    raise RunnerOfflineError(str(workspace.runner_id))
                await sync_to_async(WorkspaceCapacityService.ensure)(
                    runner.id,
                    vcpus=qemu_values[0],
                    memory_mb=qemu_values[1],
                    disk_size_gb=qemu_values[2],
                    exclude_workspace_id=workspace.id,
                )

        desktop_values = None
        if desktop_width is not None or desktop_height is not None:
            desktop_values = validate_desktop_geometry(
                workspace.desktop_width if desktop_width is None else desktop_width,
                workspace.desktop_height if desktop_height is None else desktop_height,
            )

        workspace, task = await sync_to_async(
            WorkspaceConfigurationService().update, thread_sensitive=True
        )(
            workspace_id,
            WorkspaceChanges(
                name=trimmed_name,
                credentials=credential_records,
                plugin_ids=plugin_ids,
                qemu_values=qemu_values if qemu_changed else None,
                desktop_values=desktop_values,
            ),
            user=user,
            organization_id=organization_id,
        )

        # Side effects occur only after the final DB configuration is committed.
        if task is not None and qemu_values is not None:
            await sync_to_async(self.process_state.mark_processes_killed)(
                str(workspace_id), reason="workspace_reconfigured"
            )
            task_id = task.id
            await self.task_dispatch.dispatch_workspace_task(
                runner=workspace.runner,
                event=runner_events.TASK_UPDATE_WORKSPACE,
                task=task,
                workspace=workspace,
                operation=task_workspace_operation(TaskType.UPDATE_WORKSPACE),
                payload={
                    "task_id": str(task_id),
                    "workspace_id": str(workspace_id),
                    "qemu_vcpus": qemu_values[0],
                    "qemu_memory_mb": qemu_values[1],
                    "qemu_disk_size_gb": qemu_values[2],
                },
            )

        workspace.credentials_present = acknowledged_credentials_present
        workspace.credential_sync_status = "not_required"
        workspace.credential_sync_detail = None
        if credential_records is not None and needs_disk_sync:
            if not workspace.runner.is_online:
                workspace.credential_sync_status = "pending"
                workspace.credential_sync_detail = (
                    "Configuration saved; credential sync awaits runner availability."
                )
            else:
                try:
                    acknowledged_presence = (
                        await self.credential_sync.dispatch_credential_inject(
                            workspace, resolved=resolved, wait=True
                        )
                    )
                    workspace = await sync_to_async(self.workspaces.get_by_id)(
                        workspace_id
                    )
                    if isinstance(acknowledged_presence, bool):
                        workspace.credentials_present = acknowledged_presence
                        workspace.credential_sync_status = "synced"
                    else:
                        workspace.credentials_present = acknowledged_credentials_present
                        workspace.credential_sync_status = "pending"
                        workspace.credential_sync_detail = (
                            "Configuration saved; "
                            "runner disk-state acknowledgement pending."
                        )
                except Exception:
                    logger.exception(
                        "credential_sync_failed", workspace_id=workspace_id
                    )
                    workspace = await sync_to_async(self.workspaces.get_by_id)(
                        workspace_id
                    )
                    workspace.credentials_present = acknowledged_credentials_present
                    workspace.credential_sync_status = "failed"
                    workspace.credential_sync_detail = (
                        "Configuration saved; runner sync failed; retry pending."
                    )
        return workspace

    async def stop_workspace(
        self,
        workspace_id: uuid.UUID,
        *,
        auto_stop: bool = False,
    ) -> Task:
        """Stop a running workspace; auto-stop uses a fresh atomic busy guard."""
        if auto_stop:
            workspace = await sync_to_async(
                self.workspaces.get_by_id, thread_sensitive=True
            )(workspace_id)
            if workspace is None:
                raise ConflictError(
                    f"Workspace '{workspace_id}' is no longer eligible for auto-stop"
                )
            timeout_minutes = (
                workspace.runner.organization.workspace_auto_stop_timeout_minutes
            )
            if timeout_minutes is None or timeout_minutes <= 0:
                raise ConflictError(
                    f"Workspace '{workspace_id}' is no longer eligible for auto-stop"
                )
            idle_before = timezone.now() - timedelta(minutes=timeout_minutes)
            workspace = await sync_to_async(
                self.workspaces.claim_auto_stop, thread_sensitive=True
            )(
                workspace_id,
                idle_before=idle_before,
                expected_timeout_minutes=timeout_minutes,
                has_busy_agent=self.harness().has_busy_session,
            )
            if workspace is None:
                raise ConflictError(
                    f"Workspace '{workspace_id}' is no longer eligible for auto-stop"
                )
        else:
            workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
            if workspace is None:
                raise WorkspaceNotFoundError(str(workspace_id))
            self.ownership.ensure_workspace_available(workspace)

        try:
            if workspace.status != WorkspaceStatus.RUNNING:
                raise WorkspaceStateError(
                    f"Workspace '{workspace_id}' is '{workspace.status}', "
                    f"must be '{WorkspaceStatus.RUNNING}' to stop"
                )

            runner = workspace.runner
            if not runner.is_online:
                raise RunnerOfflineError(str(runner.id))

            task_id = generate_uuid()
            task = await sync_to_async(self.tasks.create)(
                NewTask(
                    task_id=task_id,
                    runner=runner,
                    task_type=TaskType.STOP_WORKSPACE,
                    workspace=workspace,
                )
            )

            await self.task_dispatch.dispatch_workspace_task(
                runner=runner,
                event=runner_events.TASK_STOP_WORKSPACE,
                task=task,
                workspace=workspace,
                operation=task_workspace_operation(TaskType.STOP_WORKSPACE),
                payload={
                    "task_id": str(task_id),
                    "workspace_id": str(workspace_id),
                },
            )
            return task
        except Exception:
            if auto_stop:
                await sync_to_async(self.workspaces.clear_auto_stop_claim)(workspace_id)
            raise

    async def resume_workspace(self, workspace_id: uuid.UUID) -> Task:
        """Resume a stopped workspace."""
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))

        self.ownership.ensure_workspace_available(workspace)

        if workspace.status != WorkspaceStatus.STOPPED:
            raise WorkspaceStateError(
                f"Workspace '{workspace_id}' is '{workspace.status}', "
                f"must be '{WorkspaceStatus.STOPPED}' to resume"
            )

        runner = workspace.runner
        if not runner.is_online:
            raise RunnerOfflineError(str(runner.id))

        effective = await sync_to_async(WorkspaceCapacityService.previous_resources)(
            workspace
        )
        validate_runner_qemu_limits(runner)
        (
            qemu_vcpus,
            qemu_memory_mb,
            qemu_disk_size_gb,
        ) = resolve_qemu_resources(
            runner=runner,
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
        await sync_to_async(WorkspaceCapacityService.ensure)(
            runner.id,
            vcpus=qemu_vcpus,
            memory_mb=qemu_memory_mb,
            disk_size_gb=qemu_disk_size_gb,
            exclude_workspace_id=workspace.id,
        )
        await sync_to_async(WindowsLicenseAdmission().preflight_workspace)(workspace)

        task_id = generate_uuid()
        workspace, task = await sync_to_async(WorkspaceCapacityService.resume)(
            workspace_id, task_id
        )

        # Phase-4 port: prefer the injected credential_resolver.
        resolve_call = self.credential_sync.credential_resolve_call(workspace)
        workspace_credentials = await sync_to_async(resolve_call)(workspace)

        await self.task_dispatch.dispatch_workspace_task(
            runner=runner,
            event=runner_events.TASK_RESUME_WORKSPACE,
            task=task,
            workspace=workspace,
            operation=task_workspace_operation(TaskType.RESUME_WORKSPACE),
            payload={
                "task_id": str(task_id),
                "workspace_id": str(workspace_id),
                "qemu_vcpus": qemu_vcpus,
                "qemu_memory_mb": qemu_memory_mb,
                "qemu_disk_size_gb": qemu_disk_size_gb,
                "guest_os": workspace.guest_os,
                **self.credential_sync.resolved_credentials_payload(
                    workspace_credentials
                ),
                **await sync_to_async(windows_activation_payload)(workspace),
            },
        )
        return task

    async def recreate_workspace(
        self,
        workspace_id: uuid.UUID,
        image_id: uuid.UUID,
        *,
        user=None,
        organization_id: uuid.UUID | None = None,
    ) -> tuple[Workspace, Task]:
        """Reset (same version) or update (latest version) a workspace in place.

        Every precondition is checked before the runtime is destroyed. The
        workspace keeps its id, chats, credentials, plugins and schedules;
        all data stored only inside the workspace is permanently lost.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None or (
            organization_id and workspace.runner.organization_id != organization_id
        ):
            raise WorkspaceNotFoundError(str(workspace_id))
        runner = workspace.runner
        if not runner.is_online:
            raise RunnerOfflineError(str(runner.id))
        target = await sync_to_async(self.image_instances.get_by_id)(image_id)
        if target is None or target.runner_id != runner.id:
            raise NotFoundError("Image version", str(image_id))

        disk_size_gb = disk_size_for(workspace.qemu_disk_size_gb, target)
        vcpus, memory_mb, disk_size_gb = resolve_qemu_resources(
            runner=runner,
            qemu_vcpus=None,
            qemu_memory_mb=None,
            qemu_disk_size_gb=None,
            current=(workspace.qemu_vcpus, workspace.qemu_memory_mb, disk_size_gb),
            guest_os=target.guest_os,
        )
        if workspace.status != WorkspaceStatus.RUNNING:
            await sync_to_async(WorkspaceCapacityService.ensure)(
                runner.id,
                vcpus=vcpus,
                memory_mb=memory_mb,
                disk_size_gb=disk_size_gb,
                exclude_workspace_id=workspace.id,
            )
            # The recreate boots a workspace that is not running.
            await sync_to_async(WindowsLicenseAdmission().preflight_recreate)(workspace)

        try:
            await sync_to_async(
                self.credential_sync.credential_resolve_call(workspace)
            )(workspace)
        except Exception as exc:
            raise ConflictError(
                "Workspace credentials cannot be resolved. Fix or detach them "
                "before resetting."
            ) from exc

        workspace, task, _ = await sync_to_async(
            RecreateService.allocate, thread_sensitive=True
        )(
            workspace_id,
            image_id,
            has_busy_agent=self.harness().has_busy_session,
            requested_by=user,
            qemu_disk_size_gb=disk_size_gb,
            qemu_vcpus=vcpus,
            qemu_memory_mb=memory_mb,
        )
        await sync_to_async(self.frontend_bus.forward_workspace_operation)(
            str(workspace_id), workspace.active_operation
        )
        logger.info(
            "recreate_requested",
            workspace_id=workspace_id,
            image_id=image_id,
            task_id=str(task.id),
        )
        return workspace, task

    async def remove_workspace(self, workspace_id: uuid.UUID) -> Task:
        """Remove a workspace and its container.

        If the runner is online, dispatches the delete command immediately and
        sets status to ``deleting``.  If the runner is offline, sets status to
        ``pending_deletion`` — the job will be delivered on reconnect.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))

        if workspace.status in (
            WorkspaceStatus.PENDING_DELETION,
            WorkspaceStatus.DELETING,
            WorkspaceStatus.DELETED,
        ):
            raise ConflictError(
                f"Workspace '{workspace.id}' is already in deletion state "
                f"'{workspace.status}'"
            )

        if (
            workspace.active_operation
            and workspace.active_operation != WorkspaceOperation.REMOVING
        ):
            raise ConflictError(
                f"Workspace '{workspace.id}' is currently "
                f"{workspace_operation_label(workspace.active_operation)}"
            )

        runner = workspace.runner
        task_id = generate_uuid()
        task = await sync_to_async(self.tasks.create)(
            NewTask(
                task_id=task_id,
                runner=runner,
                task_type=TaskType.REMOVE_WORKSPACE,
                workspace=workspace,
            )
        )

        if runner.is_online:
            previous_status = workspace.status
            await sync_to_async(self.workspaces.mark_deleting)(workspace_id)
            try:
                await self.task_dispatch.dispatch_workspace_task(
                    runner=runner,
                    event=runner_events.TASK_REMOVE_WORKSPACE,
                    task=task,
                    workspace=workspace,
                    operation=task_workspace_operation(TaskType.REMOVE_WORKSPACE),
                    payload={
                        "task_id": str(task_id),
                        "workspace_id": str(workspace_id),
                    },
                )
            except Exception:
                await sync_to_async(self.workspaces.update_status)(
                    workspace,
                    previous_status,
                )
                raise
        else:
            await sync_to_async(self.workspaces.mark_pending_deletion)(workspace_id)
            await self.runner_transport.emit_to_runner(
                runner,
                runner_events.TASK_REMOVE_WORKSPACE,
                {
                    "task_id": str(task.id),
                    "workspace_id": str(workspace_id),
                },
            )

        self.frontend_bus.forward_to_frontend(
            frontend_events.WORKSPACE_STATUS_CHANGED,
            {
                "workspace_id": str(workspace_id),
                "status": WorkspaceStatus.DELETING
                if runner.is_online
                else WorkspaceStatus.PENDING_DELETION,
                "task_id": str(task_id),
            },
            str(workspace_id),
        )

        return task
