"""Project workspace and process changes onto the frontend event bus."""

from __future__ import annotations

import asyncio
import copy
import uuid
from collections.abc import Callable, Collection, Coroutine
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, TypeVar

import structlog
from asgiref.sync import async_to_sync, sync_to_async
from django.db import transaction

from apps.organizations.services.organizations import OrganizationService
from apps.runners.domain.lifecycle_values import (
    realtime_operation,
    realtime_sharing,
    realtime_status,
)
from apps.runners.repositories.workspace_operations import WorkspaceOperationRepository
from common import realtime
from common.generated import realtime_frontend as events
from common.session_watch import announce_changed_sharing
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess, shared_with_members

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Workspace
    from apps.runners.repositories.workspaces import WorkspaceRepository

P = TypeVar("P")

logger = structlog.get_logger(__name__)

#: Background process states the frontend shows.
_PROCESS_STATUSES = ("running", "exited", "killed", "failed")


@dataclass(frozen=True)
class ProcessStatusUpdate:
    """A background process status change, as subscribed frontends receive it."""

    workspace_id: str
    process_id: str
    status: str
    exit_code: int | None = None
    pid: int | None = None
    log_path: str | None = None
    run_count: int | None = None


class FrontendBusService:
    """Frontend event fan-out with explicitly supplied collaborators."""

    def __init__(
        self,
        *,
        workspaces: type[WorkspaceRepository],
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.workspaces = workspaces
        # The loop keeps only weak references to tasks: hold every scheduled
        # delivery until it finished.
        self._deliveries: set[asyncio.Task[None]] = set()

    def _schedule(
        self, loop: asyncio.AbstractEventLoop, delivery: Coroutine[object, object, None]
    ) -> None:
        """Run a delivery on *loop* and keep it referenced until it finished."""
        task = loop.create_task(delivery)
        self._deliveries.add(task)
        task.add_done_callback(self._deliveries.discard)

    def forward_to_frontend(
        self,
        event: events.ServerEvent[P],
        data: P,
        workspace_id: str,
        *,
        user_ids: tuple[str, ...] = (),
    ) -> None:
        """
        Schedule a Socket.IO emit to subscribed frontend clients.

        Every client of the users in *user_ids* receives it too. Since service
        methods are called synchronously (via sync_to_async), this schedules
        the async emit on the running event loop.
        """
        recipients = {"user_ids": user_ids} if user_ids else {}
        self._deliver(
            event,
            partial(
                realtime.emit_to_frontend,
                event,
                copy.copy(data),
                workspace_id,
                **recipients,
            ),
            workspace_id=workspace_id,
        )

    def forward_to_users(
        self, event: events.ServerEvent[P], data: P, user_ids: Collection[str]
    ) -> None:
        """Schedule an emit to every client of these users, and nobody else."""
        rooms = [realtime.user_room(user_id) for user_id in user_ids]
        self._deliver(
            event, partial(realtime.emit_to_rooms, event, copy.copy(data), rooms)
        )

    def _deliver(
        self,
        event: str,
        emit: Callable[[], Coroutine[object, object, None]],
        **context: str,
    ) -> None:
        """Emit an event, only after its originating transaction committed."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            transaction.on_commit(lambda: self._emit(event, emit, context))
        else:
            self._emit(event, emit, context)

    def _emit(
        self,
        event: str,
        emit: Callable[[], Coroutine[object, object, None]],
        context: dict[str, str],
    ) -> None:
        """Emit an event now, on the running event loop if there is one."""
        try:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                async_to_sync(emit)()
            else:
                self._schedule(loop, emit())
        except Exception:
            logger.exception(
                "frontend_forward_failed",
                event_name=str(event),
                secret_safe=True,
                **context,
            )

    def forward_runner_status_to_frontend(
        self,
        runner: Runner,
        status: str,
    ) -> None:
        """Emit runner status change events for all workspaces of this runner.

        Sends a ``runner:offline`` or ``runner:online`` event for every
        workspace managed by the runner so subscribed frontend clients can
        update their display without a full page refresh.
        """
        workspaces = self.workspaces.list_for_scope(
            runner_id=runner.id,
            exclude_statuses=(WorkspaceStatus.DELETED, WorkspaceStatus.FAILED),
        )
        event = events.RUNNER_OFFLINE if status == "offline" else events.RUNNER_ONLINE
        for ws in workspaces:
            ws_id = str(ws.id)
            self.forward_to_frontend(
                event, {"workspace_id": ws_id, "runner_id": str(runner.id)}, ws_id
            )

    def forward_workspace_operation(
        self,
        workspace_id: str,
        active_operation: str | None,
    ) -> None:
        """Forward workspace operation changes to subscribed frontend clients."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:

            def publish() -> None:
                payload = self._project_workspace_operation(
                    workspace_id, active_operation
                )
                self.forward_to_frontend(
                    events.WORKSPACE_OPERATION_CHANGED, payload, workspace_id
                )

            transaction.on_commit(publish)
        else:
            # Only projection crosses the sync boundary. Delivery must stay on
            # this loop, not bounce back from the executor via async_to_sync.
            self._schedule(
                loop,
                self._forward_workspace_operation_async(workspace_id, active_operation),
            )

    def _project_workspace_operation(
        self, workspace_id: str, active_operation: str | None
    ) -> events.WorkspaceOperationChanged:
        """Read the committed operation and lifecycle projection synchronously."""
        workspace = self.workspaces.get_by_id(uuid.UUID(workspace_id))
        operation = WorkspaceOperationRepository.project(workspace_id, active_operation)
        payload: events.WorkspaceOperationChanged = {
            "workspace_id": workspace_id,
            "active_operation": realtime_operation(operation),
        }
        if workspace is not None:
            payload["intervention_required"] = workspace.intervention_required
            payload["lifecycle_diagnostic"] = workspace.lifecycle_diagnostic
        return payload

    async def _forward_workspace_operation_async(
        self, workspace_id: str, active_operation: str | None
    ) -> None:
        """Project off-loop, then schedule delivery on the originating loop."""
        try:
            payload = await sync_to_async(self._project_workspace_operation)(
                workspace_id, active_operation
            )
            self.forward_to_frontend(
                events.WORKSPACE_OPERATION_CHANGED, payload, workspace_id
            )
        except Exception:
            logger.exception(
                "workspace_operation_forward_failed",
                workspace_id=workspace_id,
                secret_safe=True,
            )

    def forward_workspace_status(
        self,
        workspace: Workspace,
        *,
        task_id: str | None = None,
        status: str | None = None,
    ) -> None:
        """Forward workspace status and credential presence to the frontend.

        Everyone who sees the workspace receives it even without a
        subscription, so their workspace lists pick up workspaces created or
        changed elsewhere.
        """
        payload: events.WorkspaceStatusChanged = {
            "workspace_id": str(workspace.id),
            "status": realtime_status(status or workspace.status),
            "credentials_present": bool(workspace.credentials_present),
        }
        if task_id:
            payload["task_id"] = task_id
        self.forward_to_frontend(
            events.WORKSPACE_STATUS_CHANGED,
            payload,
            str(workspace.id),
            user_ids=self._viewers(workspace, workspace.sharing),
        )

    async def announce_sharing(self, workspace: Workspace, previous: str) -> None:
        """Apply a committed sharing change to live clients.

        Members who may no longer use the workspace leave its events on every
        server process at once, and open desktops, previews and apps check their
        access; everyone who saw or now sees it reloads it. Terminals and links
        re-check access on their next use.
        """
        await asyncio.to_thread(announce_changed_sharing, str(workspace.id))
        if shared_with_members(
            previous, WorkspaceAccess.USE
        ) and not shared_with_members(workspace.sharing, WorkspaceAccess.USE):
            await realtime.close_shared_workspace_room(
                str(workspace.id), owner_id=str(workspace.created_by_id)
            )
        await sync_to_async(self.forward_sharing_change)(workspace, previous)

    def forward_sharing_change(self, workspace: Workspace, previous: str) -> None:
        """Tell everyone who saw or now sees the workspace that its sharing changed.

        Their clients reload the workspace and their access to it.
        """
        payload: events.WorkspaceSharingChanged = {
            "workspace_id": str(workspace.id),
            "sharing": realtime_sharing(workspace.sharing),
        }
        viewers = self._viewers(workspace, previous) + self._viewers(
            workspace, workspace.sharing
        )
        self.forward_to_frontend(
            events.WORKSPACE_SHARING_CHANGED,
            payload,
            str(workspace.id),
            user_ids=tuple(dict.fromkeys(viewers)),
        )

    @staticmethod
    def _viewers(workspace: Workspace, sharing: str) -> tuple[str, ...]:
        """Return the owner and, when shared at *sharing*, every active member.

        Private workspaces need no query: new workspaces are reported from
        async code.
        """
        owner = str(workspace.created_by_id)
        if not shared_with_members(sharing, WorkspaceAccess.PREVIEWS):
            return (owner,)
        members = OrganizationService().list_active_members(workspace.organization_id)
        ids = (str(member.user_id) for member in members)
        return (owner, *(user_id for user_id in ids if user_id != owner))

    def push_process_status(self, update: ProcessStatusUpdate) -> None:
        """Forward a background-process status change to the frontend."""
        if update.status not in _PROCESS_STATUSES:
            raise ValueError(f"Unknown background process status {update.status!r}")
        payload: events.ProcessStatusChanged = {
            "workspace_id": update.workspace_id,
            "process_id": update.process_id,
            "status": update.status,
            "exit_code": update.exit_code,
            "pid": update.pid,
        }
        if update.log_path is not None:
            payload["log_path"] = update.log_path
        if update.run_count is not None:
            payload["run_count"] = update.run_count
        self.forward_to_frontend(
            events.PROCESS_STATUS_CHANGED, payload, update.workspace_id
        )

    def push_process_removed(
        self,
        *,
        workspace_id: str,
        process_id: str,
    ) -> None:
        """Forward a background-process removal to the frontend."""
        self.forward_to_frontend(
            events.PROCESS_REMOVED,
            {"workspace_id": workspace_id, "process_id": process_id},
            workspace_id,
        )
