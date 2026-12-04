"""Authorized desktop viewer sessions: leases, tickets, start/stop and clipboard."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal, TypedDict

import structlog
from asgiref.sync import sync_to_async
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.runners.enums import TaskType
from apps.runners.exceptions import (
    HarnessActionError,
    RunnerOfflineError,
    WorkspaceStateError,
)
from apps.runners.repositories.lifecycle import NewTask
from apps.runners.services.desktop_tickets import issue_desktop_ticket
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events
from common.workspace_lifecycle import WorkspaceStatus

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.repositories.lifecycle import TaskRepository
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.infra.session_store import SessionStoreService
    from apps.runners.services.ports import HarnessGateway, RunnerTransport
    from apps.runners.services.session_state import InteractiveSessionState

    from .workspace_access import WorkspaceAccessService

logger = structlog.get_logger(__name__)


class ViewerIdentity(TypedDict):
    """Backend-derived identity of one viewer lease (never client-provided)."""

    lease_id: str
    owner_id: str
    kind: Literal["viewer"]


class DesktopSessionsService:
    """Desktop viewer leases, tickets, start/stop and clipboard."""

    def __init__(
        self,
        *,
        tasks: type[TaskRepository],
        workspaces: type[WorkspaceRepository],
        state: InteractiveSessionState,
        desktop_action: Callable[[str, str, dict], Awaitable[dict]],
        harness: Callable[[], HarnessGateway],
        ownership: OwnershipService,
        runner_transport: RunnerTransport,
        session_store: SessionStoreService,
        workspace_access: WorkspaceAccessService,
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.tasks = tasks
        self.workspaces = workspaces
        self.state = state
        self.desktop_action = desktop_action
        self.harness = harness
        self.ownership = ownership
        self.runner_transport = runner_transport
        self.session_store = session_store
        self.workspace_access = workspace_access

    @staticmethod
    def viewer_identity(
        workspace_id: uuid.UUID, user_id: uuid.UUID, viewer_client_id: uuid.UUID
    ) -> ViewerIdentity:
        """Derive a viewer identity; caller-provided owner IDs are never accepted."""
        client = uuid.UUID(str(viewer_client_id))
        return {
            "lease_id": str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"opencuria:viewer:{workspace_id}:{user_id}:{client}",
                )
            ),
            "owner_id": str(user_id),
            "kind": "viewer",
        }

    async def _viewer_workspace(
        self, workspace_id: uuid.UUID, *, user, organization_id: uuid.UUID
    ) -> Workspace:
        """Apply shared REST and proxy workspace authorization."""
        workspace = await sync_to_async(self.workspace_access.get_workspace_for_user)(
            workspace_id, user=user, organization_id=organization_id
        )
        self.ownership.ensure_workspace_available(workspace)
        if not workspace.runner.is_online:
            raise RunnerOfflineError(str(workspace.runner.id))
        return workspace

    async def _viewer_rpc(
        self, workspace_id: uuid.UUID, action: str, args: dict
    ) -> dict:
        """Use the existing correlated desktop_action transport."""
        try:
            return await self.desktop_action(str(workspace_id), action, args)
        except (HarnessActionError, TimeoutError) as exc:
            raise ConflictError(
                "Viewer desktop operation could not be confirmed"
            ) from exc

    async def take_desktop_control(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> list[uuid.UUID]:
        """Abort busy computer-use sessions so a viewer can drive the desktop.

        Returns the ids of the aborted agent sessions.
        """
        workspace = await sync_to_async(self.workspace_access.get_workspace_for_user)(
            workspace_id, user=user, organization_id=organization_id
        )
        await sync_to_async(self.ownership.ensure_workspace_available)(workspace)
        return await self.harness().abort_busy_computeruse(workspace.id)

    async def viewer_desktop_status(
        self,
        workspace_id: uuid.UUID,
        *,
        user,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID | None = None,
    ) -> dict:
        """Return global summaries and only the authenticated client's intent."""
        await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        info = self.session_store.get_desktop_info(str(workspace_id)) or {}
        result = {
            "active": bool(info),
            "proxy_url": f"/ws/desktop/{workspace_id}/" if info else None,
            "viewer_held": bool(info.get("viewer")),
            "computer_use_active": bool(info.get("computer_use")),
            "mcp_active": bool(info.get("mcp")),
            "holder_count": int(info.get("holder_count", 0)),
            "viewer_lease_state": "unknown",
            "revision": None,
            "epoch": None,
        }
        if viewer_client_id is not None:
            identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
            own = await self._viewer_rpc(
                workspace_id, "lease_status", {"lease_id": identity["lease_id"]}
            )
            result.update(
                viewer_lease_state=own.get("lease_state", "unknown"),
                revision=own.get("revision"),
                epoch=own.get("epoch"),
            )
        return result

    async def issue_desktop_ticket(
        self,
        workspace_id: uuid.UUID,
        *,
        user,
        organization_id: uuid.UUID,
    ) -> str:
        """Return a single-use ticket that opens the desktop viewer for *user*.

        The ticket replaces access tokens in viewer URLs; the proxy re-checks
        workspace access when redeeming it and on every later request.
        """
        await sync_to_async(self.workspace_access.get_workspace_for_user)(
            workspace_id, user=user, organization_id=organization_id
        )
        return issue_desktop_ticket(workspace_id, user.id)

    def get_desktop_proxy_target(self, workspace_id: str) -> dict | None:
        """Return the connected runner serving the workspace's active desktop."""
        desktop_info = self.session_store.get_desktop_info(workspace_id)
        if desktop_info is None:
            return None
        workspace = self.workspaces.get_by_id(uuid.UUID(workspace_id))
        if workspace is None or not workspace.runner.sid:
            return None
        return {
            "runner_id": str(workspace.runner_id),
            "runner_sid": workspace.runner.sid,
            "desktop_info": desktop_info,
            "guest_os": workspace.guest_os,
        }

    async def renew_desktop(
        self,
        workspace_id: uuid.UUID,
        *,
        user,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        intent_revision: int,
    ) -> dict:
        """Extend an existing intent, never reserve or restart a desktop."""
        await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
        own = await self._viewer_rpc(
            workspace_id, "lease_status", {"lease_id": identity["lease_id"]}
        )
        if own.get("lease_state") != "held" or own.get("revision") != intent_revision:
            raise ConflictError("Viewer lease is not held at this revision")
        response = await self._viewer_rpc(
            workspace_id,
            "renew",
            {
                "lease_id": identity["lease_id"],
                "epoch": own["epoch"],
                "revision": intent_revision,
            },
        )
        return {
            "viewer_lease_state": response.get("lease_state", "unknown"),
            "revision": response.get("revision", intent_revision),
            "epoch": response.get("epoch"),
        }

    async def start_desktop(
        self,
        workspace_id: uuid.UUID,
        *,
        user,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        intent_revision: int,
    ) -> Task:
        """Dispatch a start_desktop task to the runner."""
        workspace = await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        runner = workspace.runner
        if intent_revision < 1:
            raise ValueError("intent_revision must be positive")
        identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
        binding = await self._viewer_rpc(workspace_id, "binding", {})

        if workspace.status != WorkspaceStatus.RUNNING:
            raise WorkspaceStateError("Workspace must be running")

        from common.utils import generate_uuid

        task_id = generate_uuid()
        task = await sync_to_async(self.tasks.create)(
            NewTask(
                task_id=task_id,
                runner=runner,
                task_type=TaskType.START_DESKTOP,
                workspace=workspace,
            )
        )

        await self.runner_transport.emit_to_runner(
            runner,
            runner_events.TASK_START_DESKTOP,
            {
                "task_id": str(task_id),
                "workspace_id": str(workspace_id),
                **identity,
                "revision": intent_revision,
                "epoch": binding["epoch"],
                "desktop_width": workspace.desktop_width,
                "desktop_height": workspace.desktop_height,
            },
        )

        await sync_to_async(self.tasks.mark_in_progress)(task)
        logger.info(
            "start_desktop_dispatched",
            runner_id=str(runner.id),
            workspace_id=workspace_id,
            task_id=task_id,
        )
        await sync_to_async(self.workspaces.touch_activity)(workspace)
        return task

    async def stop_desktop(
        self,
        workspace_id: uuid.UUID,
        *,
        user,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        intent_revision: int,
    ) -> Task:
        """Dispatch a stop_desktop task to the runner."""
        workspace = await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        runner = workspace.runner
        if intent_revision < 1:
            raise ValueError("intent_revision must be positive")
        identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
        binding = await self._viewer_rpc(workspace_id, "binding", {})

        from common.utils import generate_uuid

        task_id = generate_uuid()
        task = await sync_to_async(self.tasks.create)(
            NewTask(
                task_id=task_id,
                runner=runner,
                task_type=TaskType.STOP_DESKTOP,
                workspace=workspace,
            )
        )

        await self.runner_transport.emit_to_runner(
            runner,
            runner_events.TASK_STOP_DESKTOP,
            {
                "task_id": str(task_id),
                "workspace_id": str(workspace_id),
                **identity,
                "revision": intent_revision,
                "epoch": binding["epoch"],
            },
        )

        await sync_to_async(self.tasks.mark_in_progress)(task)
        logger.info(
            "stop_desktop_dispatched",
            runner_id=str(runner.id),
            workspace_id=workspace_id,
            task_id=task_id,
        )
        return task

    async def write_desktop_clipboard(
        self,
        workspace_id: uuid.UUID,
        text: str,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> None:
        """Write plain text into a running desktop session clipboard."""
        workspace = await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        runner = workspace.runner

        if not self.session_store.is_desktop_active(str(workspace_id)):
            raise ConflictError(
                "Desktop session is not active. Start the desktop first."
            )

        response = await self.runner_transport.call_runner(
            runner,
            runner_events.DESKTOP_CLIPBOARD_WRITE,
            {
                "workspace_id": str(workspace_id),
                "text": text,
            },
            ack_timeout=120,
        )
        if response.get("ok") is False:
            raise RuntimeError(str(response.get("error") or "Clipboard write failed"))
        await sync_to_async(self.workspaces.touch_activity)(workspace)

    async def read_desktop_clipboard(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        copy_selection: bool = False,
        shift: bool = False,
    ) -> str:
        """Read clipboard text, optionally copying the current desktop selection."""
        if type(copy_selection) is not bool:
            raise ValueError("copy_selection must be a boolean")
        if type(shift) is not bool:
            raise ValueError("shift must be a boolean")
        if shift and not copy_selection:
            raise ValueError("shift requires copy_selection")

        async def _read() -> str:
            workspace = await self._viewer_workspace(
                workspace_id, user=user, organization_id=organization_id
            )
            runner = workspace.runner

            if not self.session_store.is_desktop_active(str(workspace_id)):
                raise ConflictError(
                    "Desktop session is not active. Start the desktop first."
                )

            if copy_selection:
                info = self.session_store.get_desktop_info(str(workspace_id)) or {}
                if info.get("computer_use"):
                    raise ConflictError(
                        "Unable to copy the desktop selection. Try again."
                    )
                busy = await sync_to_async(self.harness().has_busy_computeruse_session)(
                    workspace_id
                )
                if busy:
                    raise ConflictError(
                        "Unable to copy the desktop selection. Try again."
                    )

            args: runner_events.DesktopClipboardRead = {
                "workspace_id": str(workspace_id)
            }
            if copy_selection:
                args["copy_selection"] = True
                if shift:
                    args["shift"] = True
            response = await self.runner_transport.call_runner(
                runner,
                runner_events.DESKTOP_CLIPBOARD_READ,
                args,
                ack_timeout=3.5 if copy_selection else 120,
            )
            await sync_to_async(self.workspaces.touch_activity)(workspace)
            if copy_selection:
                if response.get("ok") is not True or not isinstance(
                    response.get("text"), str
                ):
                    raise RuntimeError("Unable to copy the desktop selection")
                return response["text"]

            if response.get("ok") is False:
                raise RuntimeError(
                    str(response.get("error") or "Clipboard read failed")
                )
            value = response.get("text", "")
            return value if isinstance(value, str) else str(value)

        if not copy_selection:
            return await _read()

        try:
            async with asyncio.timeout(4):
                return await _read()
        except (RuntimeError, TimeoutError, SocketIOTimeoutError):
            raise ConflictError(
                "Unable to copy the desktop selection. Try again."
            ) from None
