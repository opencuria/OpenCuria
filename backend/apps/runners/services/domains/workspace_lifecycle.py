"""Admit and dispatch lifecycle operations of existing workspaces."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

import structlog
from asgiref.sync import sync_to_async
from django.db import InterfaceError, OperationalError
from django.utils import timezone

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.domain.desktop import validate_desktop_geometry
from apps.runners.domain.provisioning import disk_size_for
from apps.runners.enums import TaskType
from apps.runners.exceptions import (
    WorkspaceNotFoundError,
    WorkspaceOwnerRequiredError,
    WorkspaceStateError,
)
from apps.runners.repositories.lifecycle import NewTask
from apps.runners.services.infra.task_dispatch import WorkspaceDispatch
from apps.runners.services.qemu_resources import (
    NO_REQUEST,
    ResourceRequest,
    resolve_qemu_resources,
    validate_runner_qemu_limits,
)
from apps.runners.services.recreate import RecreateResources, RecreateService
from apps.runners.services.runner_access import reachable
from apps.runners.services.windows_activation import (
    LicensedWorkspaceView,
    windows_activation_payload,
)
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
from common.workspace_sharing import WorkspaceSharing

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.credentials.services.credentials import ResolvedCredentials
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.repositories.workspaces import (
        DesktopGeometry,
        QemuResources,
        WorkspaceLaunchState,
    )
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.infra.task_dispatch import TaskDispatchService
    from apps.runners.services.ports import RunnerRepositories

    from .credential_sync import CredentialSyncService
    from .process_state import ProcessStateService

logger = structlog.get_logger(__name__)

#: How the credentials of an updated workspace reached its guest disk.
CredentialSyncStatus = Literal["synced", "pending", "failed", "not_required"]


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


@dataclass(frozen=True)
class WorkspaceEdit:
    """Settings a user changes on an existing workspace; None keeps a value."""

    name: str | None = None
    credential_ids: list[uuid.UUID] | None = None
    plugin_ids: list[uuid.UUID] | None = None
    #: vCPUs, memory (MiB) and disk (GiB) to change.
    resources: ResourceRequest = NO_REQUEST
    #: Desktop framebuffer width and height to change.
    desktop: tuple[int | None, int | None] = (None, None)
    #: How far to share the workspace with the organization's members.
    sharing: WorkspaceSharing | None = None

    @property
    def requests_resources(self) -> bool:
        """Tell whether any QEMU resource is requested."""
        return any(value is not None for value in self.resources)

    @property
    def owner_only(self) -> bool:
        """Whether the edit touches what only the workspace owner may change."""
        return (
            self.credential_ids is not None
            or self.plugin_ids is not None
            or self.sharing is not None
        )


@dataclass(frozen=True)
class WorkspaceUpdate:
    """The updated workspace and how its credential delivery went."""

    workspace: Workspace
    credential_sync_status: CredentialSyncStatus = "not_required"
    credential_sync_detail: str | None = None


def _trimmed_name(name: str | None) -> str | None:
    """Trim a new name; None keeps the current one, blank is refused."""
    if name is None:
        return None
    trimmed = name.strip()
    if not trimmed:
        raise ValueError("Workspace name must not be empty")
    return trimmed


def _desktop_change(
    workspace: Workspace, edit: WorkspaceEdit
) -> DesktopGeometry | None:
    """Validate a new desktop size; one given side keeps the other."""
    width, height = edit.desktop
    if width is None and height is None:
        return None
    return validate_desktop_geometry(
        workspace.desktop_width if width is None else width,
        workspace.desktop_height if height is None else height,
    )


class WorkspaceLifecycleService:
    """Settings, stop, resume, recreate and removal of existing workspaces."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        infra: RunnerInfra,
        *,
        credential_sync: CredentialSyncService,
        process_state: ProcessStateService,
        task_dispatch: TaskDispatchService,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.image_instances = repositories.image_instances
        self.tasks = repositories.tasks
        self.workspaces = repositories.workspaces
        self.credential_sync = credential_sync
        self.frontend_bus = infra.frontend_bus
        self.harness = infra.harness
        self.ownership = infra.ownership
        self.process_state = process_state
        self.runner_transport = infra.runner_transport
        self.task_dispatch = task_dispatch

    async def touch_workspace_activity(
        self,
        workspace_id: uuid.UUID,
        *,
        at: datetime | None = None,
    ) -> None:
        """Update the workspace last-activity timestamp, best effort.

        The work it follows is done: a database that is away for a moment must
        not turn it into a failure.
        """
        try:
            workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
            if workspace is not None:
                await sync_to_async(self.workspaces.touch_activity)(workspace, at=at)
        except (OperationalError, InterfaceError) as exc:
            logger.warning(
                "workspace_activity_not_recorded",
                workspace_id=str(workspace_id),
                error=type(exc).__name__,
            )

    def get_workspace_launch_state(
        self, workspace_id: uuid.UUID
    ) -> WorkspaceLaunchState:
        """Return committed lifecycle facts for unattended launch decisions."""
        return self.workspaces.get_launch_state(workspace_id)

    async def update_workspace(
        self,
        workspace_id: uuid.UUID,
        edit: WorkspaceEdit,
        *,
        user: User | None = None,
        organization_id: uuid.UUID | None = None,
    ) -> WorkspaceUpdate:
        """Validate and atomically persist final workspace configuration.

        ``edit.credential_ids`` replaces the attached credentials (``None``
        keeps them); they are resolved for ``user`` (default: the workspace
        owner) before anything changes. Only the owner changes credentials,
        plugins and sharing; members who lose the use of a workspace leave
        its live events at once.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        actor: User = workspace.created_by if user is None else user
        if edit.owner_only and actor.id != workspace.created_by_id:
            raise WorkspaceOwnerRequiredError()
        previous_sharing = workspace.sharing
        org_id: uuid.UUID = (
            workspace.organization_id if organization_id is None else organization_id
        )
        resolved = (
            await self.credential_sync.resolve_credential_selection(
                edit.credential_ids, user=actor, organization_id=org_id
            )
            if edit.credential_ids is not None
            else None
        )
        self.ownership.ensure_workspace_available(workspace)
        acknowledged_credentials_present = bool(workspace.credentials_present)
        name = _trimmed_name(edit.name)
        needs_disk_sync = await self._needs_disk_sync(workspace, resolved)
        qemu_values = await self._changed_resources(workspace, edit)
        desktop_values = _desktop_change(workspace, edit)

        workspace, task = await sync_to_async(
            WorkspaceConfigurationService().update, thread_sensitive=True
        )(
            workspace_id,
            WorkspaceChanges(
                name=name,
                credentials=resolved.credentials if resolved is not None else None,
                plugin_ids=edit.plugin_ids,
                qemu_values=qemu_values,
                desktop_values=desktop_values,
                sharing=edit.sharing,
            ),
            user=actor,
            organization_id=org_id,
        )

        # Side effects occur only after the final DB configuration is committed.
        if task is not None and qemu_values is not None:
            await self._dispatch_resource_update(workspace, task, qemu_values)
        if workspace.sharing != previous_sharing:
            await self.frontend_bus.announce_sharing(workspace, previous_sharing)

        workspace.credentials_present = acknowledged_credentials_present
        if resolved is None or not needs_disk_sync:
            return WorkspaceUpdate(workspace)
        return await self._sync_selected_credentials(
            workspace, resolved, acknowledged=acknowledged_credentials_present
        )

    async def _needs_disk_sync(
        self, workspace: Workspace, resolved: ResolvedCredentials | None
    ) -> bool:
        """Tell whether a new selection must reach a running guest's disk."""
        if resolved is None:
            return False
        material_changed = await self.credential_sync.material_selection_changed(
            workspace.id, resolved
        )
        return workspace.status == WorkspaceStatus.RUNNING.value and (
            material_changed
            or bool(workspace.credentials_present) != resolved.has_material
        )

    async def _changed_resources(
        self, workspace: Workspace, edit: WorkspaceEdit
    ) -> QemuResources | None:
        """Resolve requested resources; None when nothing changes.

        A running guest needs its runner online and room for the new size.
        """
        if not edit.requests_resources:
            return None
        if workspace.status not in (WorkspaceStatus.RUNNING, WorkspaceStatus.STOPPED):
            raise WorkspaceStateError(
                f"Workspace '{workspace.id}' is '{workspace.status}', "
                "must be running or stopped to reconfigure resources"
            )
        runner = workspace.runner
        validate_runner_qemu_limits(runner)
        current = (
            workspace.qemu_vcpus,
            workspace.qemu_memory_mb,
            workspace.qemu_disk_size_gb,
        )
        values = resolve_qemu_resources(
            runner=runner,
            requested=edit.resources,
            current=current,
            guest_os=workspace.guest_os,
        )
        if current == values:
            return None
        if workspace.status == WorkspaceStatus.RUNNING:
            reachable(runner)
            await sync_to_async(WorkspaceCapacityService.ensure)(
                runner.id,
                values,
                exclude_workspace_id=workspace.id,
            )
        return values

    async def _dispatch_resource_update(
        self, workspace: Workspace, task: Task, values: QemuResources
    ) -> None:
        """Restart a running guest with its new resources."""
        await sync_to_async(self.process_state.mark_processes_killed)(
            str(workspace.id), reason="workspace_reconfigured"
        )
        await self.task_dispatch.dispatch_workspace_task(
            WorkspaceDispatch(
                runner=workspace.runner,
                event=runner_events.TASK_UPDATE_WORKSPACE,
                task=task,
                workspace=workspace,
                operation=task_workspace_operation(TaskType.UPDATE_WORKSPACE),
                payload={
                    "task_id": str(task.id),
                    "workspace_id": str(workspace.id),
                    "qemu_vcpus": values[0],
                    "qemu_memory_mb": values[1],
                    "qemu_disk_size_gb": values[2],
                },
            )
        )

    async def _sync_selected_credentials(
        self,
        workspace: Workspace,
        resolved: ResolvedCredentials,
        *,
        acknowledged: bool,
    ) -> WorkspaceUpdate:
        """Deliver a saved selection to the guest disk and report how it went.

        The configuration is already committed: a failed delivery is reported
        and retried later, never raised.
        """
        workspace_id = workspace.id
        if not workspace.runner.is_online:
            return WorkspaceUpdate(
                workspace,
                "pending",
                "Configuration saved; credential sync awaits runner availability.",
            )
        try:
            presence = await self.credential_sync.dispatch_credential_inject(
                workspace, resolved=resolved, wait=True
            )
        except Exception:
            logger.exception(
                "credential_sync_failed", workspace_id=workspace_id, secret_safe=True
            )
            workspace = await self._reload(workspace_id)
            workspace.credentials_present = acknowledged
            return WorkspaceUpdate(
                workspace,
                "failed",
                "Configuration saved; runner sync failed; retry pending.",
            )
        workspace = await self._reload(workspace_id)
        if isinstance(presence, bool):
            workspace.credentials_present = presence
            return WorkspaceUpdate(workspace, "synced")
        workspace.credentials_present = acknowledged
        return WorkspaceUpdate(
            workspace,
            "pending",
            "Configuration saved; runner disk-state acknowledgement pending.",
        )

    async def _reload(self, workspace_id: uuid.UUID) -> Workspace:
        """Read a workspace again after a runner round trip."""
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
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
            timeout_minutes = workspace.organization.workspace_auto_stop_timeout_minutes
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
            runner = self.ownership.running_runner(workspace, "to stop")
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
                WorkspaceDispatch(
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
            )
        except Exception:
            if auto_stop:
                await sync_to_async(self.workspaces.clear_auto_stop_claim)(workspace_id)
            raise
        return task

    async def resume_workspace(self, workspace_id: uuid.UUID) -> Task:
        """Resume a stopped workspace."""
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))

        self.ownership.ensure_workspace_available(workspace)

        if workspace.status != WorkspaceStatus.STOPPED.value:
            raise WorkspaceStateError(
                f"Workspace '{workspace_id}' is '{workspace.status}', "
                f"must be '{WorkspaceStatus.STOPPED}' to resume"
            )

        runner = reachable(workspace.runner)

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
            current=(
                effective["vcpus"],
                effective["memory_mb"],
                effective["disk_size_gb"],
            ),
            guest_os=workspace.guest_os,
        )
        await sync_to_async(WorkspaceCapacityService.ensure)(
            runner.id,
            (qemu_vcpus, qemu_memory_mb, qemu_disk_size_gb),
            exclude_workspace_id=workspace.id,
        )
        await sync_to_async(WindowsLicenseAdmission().preflight_workspace)(
            LicensedWorkspaceView(workspace)
        )

        task_id = generate_uuid()
        workspace, task = await sync_to_async(WorkspaceCapacityService.resume)(
            workspace_id, task_id
        )

        # Phase-4 port: prefer the injected credential_resolver.
        resolve_call = self.credential_sync.credential_resolve_call()
        workspace_credentials = await sync_to_async(resolve_call)(workspace)

        await self.task_dispatch.dispatch_workspace_task(
            WorkspaceDispatch(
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
        )
        return task

    async def recreate_workspace(
        self,
        workspace_id: uuid.UUID,
        image_id: uuid.UUID,
        *,
        user: User | None = None,
        organization_id: uuid.UUID | None = None,
    ) -> tuple[Workspace, Task]:
        """Reset (same version) or update (latest version) a workspace in place.

        Every precondition is checked before the runtime is destroyed. The
        workspace keeps its id, chats, credentials, plugins and schedules;
        all data stored only inside the workspace is permanently lost.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None or (
            organization_id and workspace.organization_id != organization_id
        ):
            raise WorkspaceNotFoundError(str(workspace_id))
        runner = reachable(workspace.runner)
        target = await sync_to_async(self.image_instances.get_by_id)(image_id)
        if target is None or target.runner_id != runner.id:
            raise NotFoundError("Image version", str(image_id))

        disk_size_gb = disk_size_for(workspace.qemu_disk_size_gb, target)
        vcpus, memory_mb, disk_size_gb = resolve_qemu_resources(
            runner=runner,
            current=(workspace.qemu_vcpus, workspace.qemu_memory_mb, disk_size_gb),
            guest_os=target.guest_os,
        )
        if workspace.status != WorkspaceStatus.RUNNING.value:
            await sync_to_async(WorkspaceCapacityService.ensure)(
                runner.id,
                (vcpus, memory_mb, disk_size_gb),
                exclude_workspace_id=workspace.id,
            )
            # The recreate boots a workspace that is not running.
            await sync_to_async(WindowsLicenseAdmission().preflight_recreate)(
                LicensedWorkspaceView(workspace)
            )

        try:
            await sync_to_async(self.credential_sync.credential_resolve_call())(
                workspace
            )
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
            resources=RecreateResources(
                qemu_disk_size_gb=disk_size_gb,
                qemu_vcpus=vcpus,
                qemu_memory_mb=memory_mb,
            ),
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
            and workspace.active_operation != WorkspaceOperation.REMOVING.value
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
            previous_status = WorkspaceStatus(workspace.status)
            await sync_to_async(self.workspaces.mark_deleting)(workspace_id)
            try:
                await self.task_dispatch.dispatch_workspace_task(
                    WorkspaceDispatch(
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
                "status": "deleting" if runner.is_online else "pending_deletion",
                "task_id": str(task_id),
            },
            str(workspace_id),
        )

        return task
