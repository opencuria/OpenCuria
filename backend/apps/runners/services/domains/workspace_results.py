"""Apply runner results of workspace lifecycle tasks."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import structlog

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.enums import TaskStatus, TaskType
from apps.runners.repositories.lifecycle import LIFECYCLE_TYPES
from apps.runners.repositories.workspace_operations import WorkspaceOperationRepository
from apps.runners.services.recreate import RecreateService
from common.generated import realtime_frontend as frontend_events
from common.workspace_lifecycle import WorkspaceStatus

if TYPE_CHECKING:
    from apps.runners.models.workspaces import Task
    from apps.runners.repositories.lifecycle import TaskRepository
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.infra.frontend_bus import FrontendBusService
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.infra.session_store import SessionStoreService

    from .credential_sync import CredentialSyncService
    from .process_state import ProcessStateService

logger = structlog.get_logger(__name__)


class WorkspaceResultService:
    """Apply runner results of workspace lifecycle tasks to workspace state."""

    def __init__(
        self,
        *,
        tasks: type[TaskRepository],
        workspaces: type[WorkspaceRepository],
        credential_sync: CredentialSyncService,
        frontend_bus: FrontendBusService,
        ownership: OwnershipService,
        process_state: ProcessStateService,
        session_store: SessionStoreService,
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.tasks = tasks
        self.workspaces = workspaces
        self.credential_sync = credential_sync
        self.frontend_bus = frontend_bus
        self.ownership = ownership
        self.process_state = process_state
        self.session_store = session_store

    def _pending_result_task(
        self,
        event: str,
        task_id: str,
        workspace_id: str,
        task_types: set[str],
        runner_id: str | None,
    ) -> Task | None:
        """Return the open task a workspace result settles, or None to ignore it."""
        task = self.tasks.get_by_id(uuid.UUID(task_id))
        if task is None:
            logger.warning(
                "workspace_result_unknown_task", event_name=event, task_id=task_id
            )
            return None
        if (
            task.type not in task_types
            or str(task.workspace_id) != workspace_id
            or task.status not in {TaskStatus.PENDING, TaskStatus.IN_PROGRESS}
            or (
                task.workspace
                and task.workspace.current_task_id
                and task.workspace.current_task_id != task.id
            )
        ):
            return None
        if not self.ownership.validate_task_runner(task, runner_id):
            return None
        return task

    def handle_workspace_created(
        self,
        task_id: str,
        workspace_id: str,
        status: str,
        credentials_present: bool | None = None,
        runner_id: str | None = None,
        windows_activation_result: dict | None = None,
    ) -> None:
        """Handle workspace:created event from a runner (create and clone)."""
        task = self._pending_result_task(
            "workspace:created",
            task_id,
            workspace_id,
            {"create_workspace", "create_workspace_from_image_instance"},
            runner_id,
        )
        if task is None:
            return

        workspace = task.workspace
        if workspace is None:
            logger.warning("workspace_result_without_workspace", task_id=task_id)
            return

        self.workspaces.update_status(workspace, WorkspaceStatus.RUNNING)
        self.workspaces.update_active_operation(workspace, None)
        if credentials_present is not None:
            self.workspaces.update_credentials_present(
                workspace, present=bool(credentials_present)
            )
        if windows_activation_result is not None:
            WindowsLicenseAdmission().record_activation(
                workspace.id, windows_activation_result
            )
        self.tasks.complete(task)
        logger.info("workspace_created", workspace_id=workspace_id)

        self.frontend_bus.forward_workspace_status(workspace, task_id=task_id)
        self.frontend_bus.forward_workspace_operation(workspace_id, None)

    def handle_workspace_stopped(
        self,
        task_id: str,
        workspace_id: str,
        runner_id: str | None = None,
        credentials_present: bool | None = None,
    ) -> None:
        """Handle workspace:stopped event from a runner."""
        task = self._pending_result_task(
            "workspace:stopped", task_id, workspace_id, {"stop_workspace"}, runner_id
        )
        if task is None:
            return

        workspace = task.workspace
        if workspace:
            self.workspaces.update_status(workspace, WorkspaceStatus.STOPPED)
            self.workspaces.update_active_operation(workspace, None)
            if credentials_present is False:
                self.workspaces.update_credentials_present(workspace, present=False)
            self.credential_sync.pending_inject.discard(
                (str(workspace.runner_id), str(workspace.id))
            )
            self.process_state.mark_processes_killed(
                str(workspace.id), reason="workspace_stopped"
            )
        self.session_store.cleanup_desktop_state(workspace_id)
        self.tasks.complete(task)
        logger.info("workspace_stopped", workspace_id=workspace_id)

        if workspace:
            self.frontend_bus.forward_workspace_status(workspace, task_id=task_id)
        self.frontend_bus.forward_workspace_operation(workspace_id, None)

    def handle_workspace_resumed(
        self,
        task_id: str,
        workspace_id: str,
        runner_id: str | None = None,
        credentials_present: bool | None = None,
        windows_activation_result: dict | None = None,
    ) -> None:
        """Handle workspace:resumed event from a runner."""
        task = self._pending_result_task(
            "workspace:resumed", task_id, workspace_id, {"resume_workspace"}, runner_id
        )
        if task is None:
            return

        workspace = task.workspace
        if workspace:
            self.workspaces.update_status(workspace, WorkspaceStatus.RUNNING)
            self.workspaces.update_active_operation(workspace, None)
            if credentials_present is not None:
                self.workspaces.update_credentials_present(
                    workspace, present=credentials_present
                )
            if windows_activation_result is not None:
                WindowsLicenseAdmission().record_activation(
                    workspace.id, windows_activation_result
                )
        self.tasks.complete(task)
        logger.info("workspace_resumed", workspace_id=workspace_id)

        if workspace:
            self.frontend_bus.forward_workspace_status(workspace, task_id=task_id)
        self.frontend_bus.forward_workspace_operation(workspace_id, None)

    def handle_workspace_updated(
        self, task_id: str, workspace_id: str, runner_id: str | None = None
    ) -> None:
        """Handle workspace:updated event from a runner."""
        task = self._pending_result_task(
            "workspace:updated", task_id, workspace_id, {"update_workspace"}, runner_id
        )
        if task is None:
            return

        workspace = task.workspace
        if workspace:
            self.workspaces.update_active_operation(workspace, None)
        self.tasks.complete(task)
        logger.info("workspace_updated", workspace_id=workspace_id)
        self.frontend_bus.forward_workspace_operation(workspace_id, None)

    def handle_workspace_rpc_error(
        self,
        task_id: str,
        error: str,
        runner_id: str | None = None,
    ) -> None:
        """Fail an RPC task; lifecycle errors require a bound operation result."""
        task = self.tasks.get_by_id(uuid.UUID(task_id))
        if task is None or task.type in LIFECYCLE_TYPES:
            return
        self.handle_workspace_error(task_id=task_id, error=error, runner_id=runner_id)

    def handle_workspace_error(
        self,
        task_id: str,
        error: str,
        runner_id: str | None = None,
        observed_status: str | None = None,
        credentials_present: bool | None = None,
    ) -> None:
        """Handle workspace:error event from a runner."""
        task = self.tasks.get_by_id(uuid.UUID(task_id))
        if task is None:
            logger.warning("workspace_error_unknown_task", task_id=task_id)
            return

        if task.status not in {TaskStatus.PENDING, TaskStatus.IN_PROGRESS}:
            return
        if (
            task.workspace
            and task.workspace.current_task_id
            and task.workspace.current_task_id != task.id
        ):
            return
        if not self.ownership.validate_task_runner(task, runner_id):
            return

        # If this was a workspace lifecycle creation task, mark workspace failed.
        workspace = task.workspace
        workspace_id = str(workspace.id) if workspace else None
        if workspace:
            self.workspaces.update_active_operation(workspace, None)
            self.credential_sync.pending_inject.discard(
                (str(workspace.runner_id), str(workspace.id))
            )
        recreating = WorkspaceOperationRepository.owns_recreate_child(task.id)
        if workspace and task.type in {
            TaskType.CREATE_WORKSPACE,
            TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
        }:
            self.workspaces.update_status(workspace, WorkspaceStatus.FAILED)
        elif workspace and task.type == TaskType.REMOVE_WORKSPACE and not recreating:
            self.workspaces.mark_delete_failed(workspace.id, error=error)

        if workspace and task.type in {
            TaskType.RESUME_WORKSPACE,
            TaskType.STOP_WORKSPACE,
            TaskType.INJECT_CREDENTIALS,
        }:
            status = {
                "running": WorkspaceStatus.RUNNING,
                "exited": WorkspaceStatus.STOPPED,
                "stopped": WorkspaceStatus.STOPPED,
            }.get(observed_status)
            if status is not None:
                self.workspaces.update_status(workspace, status)
            if isinstance(credentials_present, bool):
                self.workspaces.update_credentials_present(
                    workspace, present=credentials_present
                )

        self.tasks.fail(task, error)
        logger.error("workspace_error", task_id=task_id, error=error)

        if workspace_id:
            if workspace and observed_status is not None:
                self.frontend_bus.forward_workspace_status(workspace, task_id=task_id)
            if workspace and task.type == TaskType.REMOVE_WORKSPACE and not recreating:
                self.frontend_bus.forward_to_frontend(
                    frontend_events.WORKSPACE_STATUS_CHANGED,
                    {
                        "workspace_id": workspace_id,
                        "status": WorkspaceStatus.DELETE_FAILED,
                        "task_id": task_id,
                    },
                    workspace_id,
                )
            self.frontend_bus.forward_workspace_operation(workspace_id, None)
            self.frontend_bus.forward_to_frontend(
                frontend_events.WORKSPACE_ERROR,
                {"workspace_id": workspace_id, "task_id": task_id, "error": error},
                workspace_id,
            )

    def handle_workspace_removed(
        self,
        task_id: str,
        workspace_id: str,
        runner_id: str | None = None,
        result: str = "deleted",
        already_absent: bool = False,
    ) -> None:
        """Handle workspace:removed event from a runner."""
        task = self._pending_result_task(
            "workspace:removed", task_id, workspace_id, {"remove_workspace"}, runner_id
        )
        if task is None:
            return

        recreating = WorkspaceOperationRepository.owns_recreate_child(task.id)
        delete_result = result or ("already_absent" if already_absent else "deleted")
        if delete_result not in {"deleted", "already_absent"}:
            error = f"Workspace delete was not confirmed: {delete_result}"
            if task.workspace and not recreating:
                self.workspaces.mark_delete_failed(task.workspace.id, error=error)
            self.tasks.fail(task, error)
            logger.warning(
                "workspace_delete_unconfirmed",
                workspace_id=workspace_id,
                result=delete_result,
            )
            return

        workspace = task.workspace
        if workspace:
            if recreating:
                RecreateService.removed(workspace)
            else:
                self.workspaces.mark_deleted(workspace.id)
            self.process_state.mark_processes_killed(
                str(workspace.id), reason="workspace_removed"
            )
        self.session_store.cleanup_desktop_state(workspace_id)

        self.tasks.complete(task)
        logger.info(
            "workspace_removed",
            workspace_id=workspace_id,
            result=delete_result,
            already_absent=already_absent,
            recreating=recreating,
        )

        if recreating:
            self.frontend_bus.forward_to_frontend(
                frontend_events.WORKSPACE_STATUS_CHANGED,
                {
                    "workspace_id": workspace_id,
                    "status": WorkspaceStatus.CREATING,
                    "task_id": task_id,
                },
                workspace_id,
            )
            self.frontend_bus.forward_workspace_operation(workspace_id, None)
            return

        self.frontend_bus.forward_to_frontend(
            frontend_events.WORKSPACE_STATUS_CHANGED,
            {
                "workspace_id": workspace_id,
                "status": "deleted",
                "task_id": task_id,
            },
            workspace_id,
        )
        self.frontend_bus.forward_workspace_operation(workspace_id, None)
